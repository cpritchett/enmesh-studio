"""Persist selected Orca presets without changing legacy slicer profiles."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path

from .orca_catalog import OrcaCatalog, FORBIDDEN_IMPORT_KEYS

PROFILE_NAME = re.compile(r"[^\x00-\x1f\x7f]{1,120}\Z")
PROFILE_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
MAX_PRESET_BYTES = 128 * 1024


def _atomic_json(path: Path, value: dict) -> None:
    staging = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with staging.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


class ProfileStore:
    """Keep legacy paths readable and freeze each managed preset at save time."""

    def __init__(self, data_dir: Path, profiles: dict[str, dict], catalog_root: Path | None = None,
                 catalog_version: str = ""):
        self.directory = data_dir / "managed-profiles"
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        self.manifest_path = self.directory / "manifest.json"
        self.profiles = profiles
        self.catalog = OrcaCatalog(catalog_root)
        self.catalog_version = catalog_version
        self.lock = threading.RLock()
        self.sources = {identifier: "configured" for identifier in profiles}
        self.managed_items: dict[str, dict] = {}
        self.default_id = next(iter(profiles), "")
        if self.manifest_path.exists():
            manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict) or not isinstance(manifest.get("profiles"), list):
                raise ValueError("Managed profile index is invalid")
            for item in manifest["profiles"]:
                if not isinstance(item, dict) or not {"id", "name", "bed_type", "source", "provenance"} <= set(item):
                    raise ValueError("Managed profile index is invalid")
                identifier = item["id"]
                if not isinstance(identifier, str) or not PROFILE_IDENTIFIER.fullmatch(identifier):
                    raise ValueError("Managed profile ID is invalid")
                folder = self.directory / identifier
                if not folder.is_dir() or folder.is_symlink() or identifier in profiles:
                    raise ValueError("Managed profile files are missing or conflict with a configured profile")
                paths = {key: str(folder / f"{key}.json") for key in ("machine", "process", "filament")}
                if not all(Path(value).is_file() and not Path(value).is_symlink() for value in paths.values()):
                    raise ValueError("Managed profile files are missing")
                profiles[identifier] = {"id": identifier, "name": item["name"], **paths}
                if item["bed_type"]:
                    profiles[identifier]["bed_type"] = item["bed_type"]
                provenance = item["provenance"]
                if (not isinstance(provenance, dict)
                        or not isinstance(provenance.get("selections"), dict)
                        or not all(isinstance(provenance["selections"].get(key), str)
                                   for key in ("machine", "process", "filament"))):
                    raise ValueError("Managed profile provenance is invalid")
                profiles[identifier]["provenance"] = provenance
                self.managed_items[identifier] = item.copy()
                self.sources[identifier] = item["source"]
            selected = manifest.get("default_id")
            self.default_id = selected if selected in profiles else next(iter(profiles), "")

    def list(self) -> dict:
        with self.lock:
            rows = []
            for identifier, profile in self.profiles.items():
                row = {"id": identifier, "name": profile["name"], "source": self.sources[identifier]}
                if identifier in self.managed_items:
                    row["selections"] = self.managed_items[identifier]["provenance"]["selections"]
                rows.append(row)
            return {"profiles": rows,
                    "default_id": self.default_id, "catalog_available": bool(self.catalog.machines()),
                    "catalog_version": self.catalog_version}

    def machines(self) -> dict:
        return {"machines": self.catalog.machines()}

    def choices(self, machine: str) -> dict:
        return self.catalog.choices(machine)

    def _manifest(self, *, default_id: str | None = None, new_item: dict | None = None) -> dict:
        items = list(self.managed_items.values())
        if new_item is not None:
            items.append(new_item)
        return {"default_id": default_id if default_id is not None else self.default_id, "profiles": items}

    def set_default(self, identifier: str) -> dict:
        with self.lock:
            if identifier not in self.profiles:
                raise ValueError("Unknown profile")
            _atomic_json(self.manifest_path, self._manifest(default_id=identifier))
            self.default_id = identifier
            return {"default_id": identifier}

    def save(self, request: dict) -> dict:
        if set(request) - {"name", "machine", "process", "filament", "bed_type", "default"}:
            raise ValueError("The profile request contains unknown fields")
        name = request.get("name")
        if not isinstance(name, str) or not PROFILE_NAME.fullmatch(name) or not name.strip():
            raise ValueError("Enter a profile name of at most 120 characters")
        if not all(key in request for key in ("machine", "process", "filament")):
            raise ValueError("Select a machine, process, and filament")
        bed_type = request.get("bed_type", "")
        if not isinstance(bed_type, str) or len(bed_type) > 120 or any(ord(c) < 32 for c in bed_type):
            raise ValueError("The build plate name is invalid")
        make_default = request.get("default", False)
        if not isinstance(make_default, bool):
            raise ValueError("The default setting must be true or false")
        machine = request["machine"]
        machine_name = machine if isinstance(machine, str) else machine.get("name") if isinstance(machine, dict) else None
        if not isinstance(machine_name, str) or not machine_name or len(machine_name) > 200:
            raise ValueError("Choose a machine preset")
        machine_base = machine.get("inherits", machine_name) if isinstance(machine, dict) else machine_name
        if self.catalog.root is None and any(isinstance(request[key], str)
                                             for key in ("machine", "process", "filament")):
            raise ValueError("The installed Orca catalog is unavailable for stock presets")
        resolved = {}
        for kind in ("machine", "process", "filament"):
            value = request[kind]
            if isinstance(value, str):
                if not value or len(value) > 200:
                    raise ValueError(f"Choose a valid {kind} preset")
                selected_machine = machine_name if kind == "machine" else machine_base
                resolved[kind] = self.catalog.resolve(kind, value, selected_machine)
            elif isinstance(value, dict):
                size = len(json.dumps(value).encode("utf-8"))
                if size > MAX_PRESET_BYTES:
                    raise ValueError(f"The {kind} preset is too large")
                resolved[kind] = self.catalog.resolve_custom(kind, value,
                                                             machine_name if kind == "machine" else machine_base,
                                                             selected_machine=machine_name)
            else:
                raise ValueError(f"Choose a valid {kind} preset")
            if not isinstance(resolved[kind], dict):
                raise ValueError(f"The {kind} preset is invalid")
            if any(key.casefold() in FORBIDDEN_IMPORT_KEYS for key in resolved[kind]):
                raise ValueError(f"The {kind} preset contains unsupported postprocessing or connection fields")
        source = "OrcaSlicer" if all(isinstance(request[key], str) for key in resolved) else "custom"
        selections = {key: resolved[key]["name"] for key in resolved}
        provenance = {"source": source, "catalog_version": self.catalog_version,
                      "selections": selections}
        identifier = "preset-" + uuid.uuid4().hex
        folder = self.directory / identifier
        with self.lock:
            folder.mkdir(mode=0o700)
            try:
                for kind, payload in resolved.items():
                    _atomic_json(folder / f"{kind}.json", payload)
                item = {"id": identifier, "name": name.strip(), "bed_type": bed_type, "source": source,
                        "provenance": provenance}
                selected = identifier if make_default or not self.default_id else self.default_id
                _atomic_json(self.manifest_path, self._manifest(default_id=selected, new_item=item))
            except Exception:
                for child in folder.iterdir():
                    child.unlink()
                folder.rmdir()
                raise
            self.profiles[identifier] = {"id": identifier, "name": item["name"],
                                         **{key: str(folder / f"{key}.json") for key in resolved},
                                         "provenance": provenance}
            if bed_type:
                self.profiles[identifier]["bed_type"] = bed_type
            self.sources[identifier] = source
            self.managed_items[identifier] = item
            self.default_id = selected
            return {"id": identifier, "name": item["name"], "source": source,
                    "catalog_version": self.catalog_version, "default_id": selected}
