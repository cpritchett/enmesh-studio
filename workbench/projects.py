"""Durable local conversations and immutable FreeCAD model revisions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

PROJECT_ID = re.compile(r"[0-9a-f]{32}\Z")
MAX_MESSAGE_CHARS = 4000


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _save(path: Path, record: dict) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


class ProjectStore:
    def __init__(self, data_dir: Path, freecad: str, *, advise_fn=None, build_fn=None):
        self.root = data_dir.expanduser().resolve() / "projects"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)
        self.freecad = freecad
        self._advise_fn = advise_fn
        self._build_fn = build_fn
        self._locks: dict[str, threading.RLock] = {}
        self._locks_lock = threading.Lock()

    def _lock(self, identifier: str) -> threading.RLock:
        with self._locks_lock:
            return self._locks.setdefault(identifier, threading.RLock())

    def _folder(self, identifier: str) -> Path:
        if not isinstance(identifier, str) or not PROJECT_ID.fullmatch(identifier):
            raise ValueError("Invalid project ID")
        folder = self.root / identifier
        if not folder.is_dir() or folder.is_symlink():
            raise FileNotFoundError("Project not found")
        return folder

    def create(self) -> dict:
        identifier = uuid.uuid4().hex
        folder = self.root / identifier
        folder.mkdir(mode=0o700)
        (folder / "revisions").mkdir(mode=0o700)
        record = {"id": identifier, "created_at": _now(), "updated_at": _now(), "messages": [], "revisions": []}
        _save(folder / "project.json", record)
        return record

    def get(self, identifier: str) -> dict:
        folder = self._folder(identifier)
        with self._lock(identifier):
            try:
                record = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise FileNotFoundError("Project record not found") from exc
            if record.get("id") != identifier:
                raise FileNotFoundError("Project record not found")
            return record

    def list(self) -> list[dict]:
        projects = []
        for folder in self.root.iterdir():
            if not PROJECT_ID.fullmatch(folder.name) or folder.is_symlink():
                continue
            try:
                record = self.get(folder.name)
            except FileNotFoundError:
                continue
            projects.append({"id": record["id"], "created_at": record["created_at"],
                             "updated_at": record["updated_at"],
                             "revision_count": len(record["revisions"]),
                             "preview": next((entry["content"][:120] for entry in record["messages"] if entry["role"] == "user"), "")})
        return sorted(projects, key=lambda item: item["updated_at"], reverse=True)

    def revision(self, identifier: str, revision_id: str) -> tuple[dict, Path]:
        if not isinstance(revision_id, str) or not PROJECT_ID.fullmatch(revision_id):
            raise ValueError("Invalid revision ID")
        record = self.get(identifier)
        revision = next((entry for entry in record["revisions"] if entry["id"] == revision_id), None)
        if revision is None:
            raise FileNotFoundError("Revision not found")
        model = self._folder(identifier) / "revisions" / revision_id / "model.FCStd"
        if model.is_symlink() or not model.is_file():
            raise FileNotFoundError("Revision model not found")
        return revision, model

    def model_bytes(self, identifier: str, revision_id: str) -> bytes:
        revision, model = self.revision(identifier, revision_id)
        content = model.read_bytes()
        if hashlib.sha256(content).hexdigest() != revision["source_sha256"]:
            raise ValueError("The saved model does not match its revision record")
        return content

    def add_message(self, identifier: str, message: str, revision_id: str | None = None) -> dict:
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_CHARS or "\x00" in message:
            raise ValueError("Enter a message of at most 4000 characters")
        if revision_id is not None and (not isinstance(revision_id, str) or not PROJECT_ID.fullmatch(revision_id)):
            raise ValueError("Invalid revision ID")
        folder = self._folder(identifier)
        with self._lock(identifier):
            record = self.get(identifier)
            if revision_id is None and record["revisions"]:
                revision_id = record["revisions"][-1]["id"]
            parent = next((r for r in record["revisions"] if r["id"] == revision_id), None)
            if revision_id is not None and parent is None:
                raise ValueError("Revision does not belong to this project")
            user_entry = {"role": "user", "content": message.strip()}
            dialogue = [{"role": entry["role"], "content": entry["content"]} for entry in record["messages"]]
            dialogue.append(user_entry)
            if self._advise_fn is None:
                from .adviser import advise
                adviser = advise
            else:
                adviser = self._advise_fn
            # Provider errors leave this request unrecorded so it can be retried unchanged.
            result = adviser(dialogue, parent)
            if not isinstance(result, dict) or result.get("kind") not in ("question", "unsupported", "build"):
                raise RuntimeError("The assistant returned an invalid response")
            reply = result.get("message")
            if not isinstance(reply, str) or not reply.strip() or len(reply) > MAX_MESSAGE_CHARS:
                raise RuntimeError("The assistant returned an invalid response")
            record["messages"].append(user_entry)
            if result["kind"] == "build":
                params = result.get("params")
                if not isinstance(params, dict):
                    raise RuntimeError("The assistant returned invalid model parameters")
                revision_id_new = uuid.uuid4().hex
                revision_root = folder / "revisions"
                temporary = revision_root / f".build-{revision_id_new}"
                temporary.mkdir(mode=0o700)
                try:
                    if self._build_fn is None:
                        from .design import build_revision
                        builder = build_revision
                    else:
                        builder = self._build_fn
                    measurements = builder(temporary, params, freecad=self.freecad)
                    model = temporary / "model.FCStd"
                    if not isinstance(measurements, dict) or not model.is_file() or model.is_symlink():
                        raise ValueError("No valid FreeCAD model was created")
                    if model.stat().st_size == 0 or model.stat().st_size > 32 * 1024 * 1024:
                        raise ValueError("The FreeCAD model is empty or too large")
                    digest = hashlib.sha256(model.read_bytes()).hexdigest()
                    final = revision_root / revision_id_new
                    os.replace(temporary, final)
                    record["revisions"].append({"id": revision_id_new, "parent_id": revision_id,
                                                "params": params, "measurements": measurements,
                                                "source_sha256": digest, "created_at": _now()})
                except (ValueError, OSError, RuntimeError) as exc:
                    detail = str(exc).strip() if isinstance(exc, ValueError) else "The model builder failed"
                    if detail.startswith("FreeCAD could not build"):
                        detail = "FreeCAD could not build the design"
                    reply = f"I could not build that revision: {detail[:240]}. Your previous model is still available."
                finally:
                    shutil.rmtree(temporary, ignore_errors=True)
            record["messages"].append({"role": "assistant", "content": reply})
            record["updated_at"] = _now()
            _save(folder / "project.json", record)
            return record
