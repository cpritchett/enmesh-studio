"""Read the Orca preset catalog installed beside the slicer.

This module contains original indexing and validation code. It does not bundle
OrcaSlicer presets. Operators provide the preset tree with their Orca install.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from pathlib import Path
from typing import Any


MAX_PRESET_BYTES = 2_000_000
FORBIDDEN_IMPORT_KEYS = {
    "post_process", "print_host", "print_host_webui", "printhost_apikey",
    "printhost_port", "printhost_cafile", "printhost_user", "printhost_password",
    "network_password", "access_code", "api_key", "password", "token",
    "bed_custom_model", "bed_custom_texture",
}


class OrcaCatalog:
    """Index vendor manifests from a local ``resources/profiles`` directory."""

    def __init__(self, root: Path | None):
        self.root = Path(root).resolve() if root is not None else None
        self._index: dict[str, dict[str, tuple[str, Path]]] = {
            "machine": {}, "process": {}, "filament": {}
        }
        self._vendor: dict[str, str] = {}
        self._paths: dict[tuple[str, str, str], Path] = {}
        self._documents: dict[Path, Any] = {}
        self._documents_lock = Lock()
        self._document_ids: set[int] = set()
        self._resolved: dict[int, dict[str, Any]] = {}
        self._machine_names: list[str] | None = None
        self._choices: dict[str, dict[str, Any]] = {}
        if self.root is None:
            return
        if not self.root.is_dir():
            raise ValueError("The installed Orca preset directory is missing")
        for manifest in sorted(self.root.glob("*.json")):
            raw = self._read_json(manifest)
            if not isinstance(raw, dict):
                continue
            vendor = manifest.stem
            for kind in self._index:
                for entry in raw.get(f"{kind}_list", []):
                    if not isinstance(entry, dict):
                        continue
                    name, sub_path = entry.get("name"), entry.get("sub_path")
                    if not isinstance(name, str) or not isinstance(sub_path, str):
                        continue
                    path = (self.root / vendor / sub_path).resolve()
                    if not path.is_relative_to(self.root / vendor) or path.suffix != ".json":
                        raise ValueError("Orca manifest contains a path outside its vendor directory")
                    if path.is_file():
                        self._index[kind].setdefault(name, (vendor, path))
                        self._paths[kind, vendor, name] = path
                        if kind == "machine":
                            self._vendor.setdefault(name, vendor)

    def _read_json(self, path: Path) -> Any:
        with self._documents_lock:
            cached = self._documents.get(path)
            if cached is not None:
                return cached
        if path.stat().st_size > MAX_PRESET_BYTES:
            raise ValueError("Orca preset exceeds the size limit")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise ValueError(f"Invalid Orca JSON: {path.name}") from error
        with self._documents_lock:
            canonical = self._documents.setdefault(path, data)
            self._document_ids.add(id(canonical))
            return canonical

    def _source(self, kind: str, name: str, vendor: str) -> dict[str, Any]:
        path = self._paths.get((kind, vendor, name))
        if path is None:
            raise ValueError(f"Unknown Orca {kind} preset: {name}")
        data = self._read_json(path)
        if not isinstance(data, dict):
            raise ValueError(f"Invalid Orca {kind} preset: {name}")
        return data

    @staticmethod
    def _merge(target: dict[str, Any], source: dict[str, Any]) -> None:
        target.update({key: value for key, value in source.items()
                       if key not in ("inherits", "include")})

    def _resolve(self, kind: str, data: dict[str, Any], vendor: str,
                 visited: set[tuple[str, str]]) -> dict[str, Any]:
        name = data.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("Orca preset needs a name")
        marker = (kind, name)
        if marker in visited:
            raise ValueError("Orca preset inheritance contains a cycle")
        if id(data) in self._resolved:
            return self._resolved[id(data)].copy()
        visited.add(marker)
        try:
            result: dict[str, Any] = {}
            parent = data.get("inherits")
            if parent:
                if not isinstance(parent, str):
                    raise ValueError("Invalid Orca inheritance")
                if (kind, parent) in visited:
                    raise ValueError("Orca preset inheritance contains a cycle")
                self._merge(result, self._resolve(kind, self._source(kind, parent, vendor), vendor, visited))
            includes = data.get("include", [])
            if not isinstance(includes, list) or any(not isinstance(x, str) for x in includes):
                raise ValueError("Invalid Orca includes")
            for included in includes:
                if (kind, included) in visited:
                    raise ValueError("Orca preset includes contain a cycle")
                self._merge(result, self._resolve(kind, self._source(kind, included, vendor), vendor, visited))
            self._merge(result, data)
            result["name"] = name
            result["type"] = kind
            if id(data) in self._document_ids:
                self._resolved[id(data)] = result.copy()
            return result
        finally:
            visited.remove(marker)

    def machines(self) -> list[str]:
        if self._machine_names is not None:
            return self._machine_names.copy()
        result = []
        for name, (vendor, _) in self._index["machine"].items():
            try:
                data = self._source("machine", name, vendor)
            except ValueError:
                continue
            if data.get("instantiation") == "true" and data.get("printer_model"):
                result.append(name)
        self._machine_names = sorted(result, key=str.casefold)
        return self._machine_names.copy()

    def choices(self, machine: str) -> dict[str, Any]:
        if machine not in self.machines():
            raise ValueError(f"Unknown selectable Orca machine: {machine}")
        if machine in self._choices:
            return self._choices[machine].copy()
        vendor = self._vendor[machine]
        machine_data = self._source("machine", machine, vendor)
        paths = [path for (kind, source_vendor, name), path in self._paths.items()
                 if kind in ("process", "filament") and
                 (source_vendor == vendor or (kind == "filament" and source_vendor == "OrcaFilamentLibrary"
                                              and name.endswith("@System")))]
        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(self._read_json, paths))
        selections: dict[str, Any] = {}
        for kind, plural, default_key in (
            ("process", "processes", "default_print_profile"),
            ("filament", "filaments", "default_filament_profile"),
        ):
            available = []
            for entry_kind, source_vendor, name in self._paths:
                if entry_kind != kind:
                    continue
                if source_vendor != vendor and not (kind == "filament" and source_vendor == "OrcaFilamentLibrary"
                                                    and name.endswith("@System")):
                    continue
                try:
                    data = self._source(kind, name, source_vendor)
                except ValueError:
                    continue
                if data.get("instantiation") != "true":
                    continue
                declared = data.get("compatible_printers")
                if isinstance(declared, list) and declared and machine not in declared:
                    continue
                if source_vendor == "OrcaFilamentLibrary" and declared != []:
                    continue
                try:
                    complete = self._resolve(kind, data, source_vendor, set())
                except ValueError:
                    continue
                compatible = complete.get("compatible_printers")
                if complete.get("compatible_printers_condition"):
                    continue
                if isinstance(compatible, list) and compatible and machine not in compatible:
                    continue
                if kind == "filament" and source_vendor == "OrcaFilamentLibrary" and compatible != []:
                    continue
                if compatible is None and kind == "filament":
                    continue
                available.append(name)
            default = machine_data.get(default_key, "")
            if isinstance(default, list):
                default = default[0] if default else ""
            selections[plural] = sorted(set(available), key=str.casefold)
            if kind == "filament" and not default and "Generic PLA @System" in available:
                default = "Generic PLA @System"
            selections[f"default_{kind}"] = default if default in available else ""
        self._choices[machine] = selections
        return selections.copy()

    def resolve(self, kind: str, name: str, machine: str) -> dict[str, Any]:
        if not all(isinstance(value, str) for value in (kind, name, machine)):
            raise ValueError("Orca preset selection must use names")
        if kind not in self._index:
            raise ValueError("Unknown Orca preset type")
        if machine not in self.machines():
            raise ValueError("Unknown selectable Orca machine")
        if kind != "machine" and name not in self.choices(machine)["processes" if kind == "process" else "filaments"]:
            raise ValueError("Orca preset is incompatible with the machine")
        if kind == "machine" and name != machine:
            raise ValueError("Select the machine being resolved")
        vendor = self._vendor[machine]
        source_vendor = vendor if (kind, vendor, name) in self._paths else "OrcaFilamentLibrary"
        return self._sanitize(self._resolve(kind, self._source(kind, name, source_vendor), source_vendor, set()))

    @staticmethod
    def _sanitize(data: dict[str, Any]) -> dict[str, Any]:
        data.pop("filename_format", None)
        data.pop("output_filename_format", None)
        for key in list(data):
            if key.lower() in FORBIDDEN_IMPORT_KEYS:
                if data[key] in (None, "", [], {}):
                    data.pop(key)
                else:
                    raise ValueError(f"Orca preset contains unsupported field: {key}")
        return data

    def resolve_custom(self, kind: str, data: dict[str, Any], machine: str, *,
                       selected_machine: str | None = None) -> dict[str, Any]:
        if not isinstance(kind, str) or kind not in self._index or not isinstance(data, dict):
            raise ValueError("Invalid custom Orca preset")
        if not isinstance(machine, str) or (selected_machine is not None and not isinstance(selected_machine, str)):
            raise ValueError("Custom Orca machine name must be text")
        parent = data.get("inherits")
        if parent is not None and not isinstance(parent, str):
            raise ValueError("Custom Orca inheritance must be a name")
        declared = data.get("compatible_printers")
        if declared is not None and (not isinstance(declared, list)
                                     or any(not isinstance(name, str) for name in declared)):
            raise ValueError("Custom Orca compatibility must list machine names")
        if data.get("type", kind) != kind:
            raise ValueError("Custom Orca preset type does not match")
        if len(json.dumps(data).encode("utf-8")) > MAX_PRESET_BYTES:
            raise ValueError("Custom Orca preset exceeds the size limit")
        for key in data:
            if key.lower() in FORBIDDEN_IMPORT_KEYS and data[key] not in (None, "", [], {}):
                raise ValueError(f"Custom Orca preset contains unsupported field: {key}")
        vendor = self._vendor.get(machine)
        if vendor is None and kind == "machine":
            vendor = self._vendor.get(parent)
        if vendor is None and (data.get("inherits") or data.get("include")):
            raise ValueError("Select an installed machine for inherited custom presets")
        result = self._resolve(kind, data, vendor or "", set())
        if result.get("compatible_printers_condition"):
            raise ValueError("Custom Orca compatibility conditions are unsupported")
        compatible = result.get("compatible_printers")
        if compatible is not None and (not isinstance(compatible, list)
                                      or any(not isinstance(name, str) for name in compatible)):
            raise ValueError("Resolved Orca compatibility must list machine names")
        if (kind != "machine" and isinstance(compatible, list) and compatible
                and machine not in compatible and selected_machine not in compatible):
            raise ValueError("Custom Orca preset is incompatible with the machine")
        if not data.get("inherits") and not data.get("include"):
            required = {
                "machine": ("printable_area", "nozzle_diameter"),
                "process": ("layer_height",),
                "filament": ("filament_type", "nozzle_temperature"),
            }[kind]
            if any(key not in result for key in required):
                raise ValueError(f"Standalone custom {kind} preset lacks required settings")
        if len(json.dumps(result).encode("utf-8")) > MAX_PRESET_BYTES:
            raise ValueError("Resolved Orca preset exceeds the size limit")
        return self._sanitize(result)
