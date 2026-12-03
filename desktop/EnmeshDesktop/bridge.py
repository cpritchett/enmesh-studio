"""Move FreeCAD edits through a local, owner-controlled exchange directory."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory
import uuid
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

ID = re.compile(r"[0-9a-f]{32}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
DISPLAY_RECORD = re.compile(r"(?:LineColorArray|PointColorArray|ShapeAppearance)[0-9]*\Z")
MAX_MODEL = 32 * 1024 * 1024
MAX_EXPANDED = 96 * 1024 * 1024


class ExchangeError(ValueError):
    pass


def read_regular(path: Path, limit: int) -> bytes:
    """Read one ordinary file, rejecting symlinks and oversized inputs."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    except OSError as error:
        raise ExchangeError(f"Invalid exchange file: {path.name}") from error
    with os.fdopen(descriptor, "rb") as stream:
        details = os.fstat(stream.fileno())
        if not stat.S_ISREG(details.st_mode) or details.st_size > limit:
            raise ExchangeError(f"Invalid exchange file: {path.name}")
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise ExchangeError(f"Invalid exchange file: {path.name}")
    return data


def normalize(source: Path, target: Path) -> None:
    """Keep native model records while removing known GUI display records."""
    if source.is_symlink() or not source.is_file() or source.stat().st_size > MAX_MODEL:
        raise ExchangeError("Invalid FreeCAD working document")
    try:
        archive = ZipFile(source)
    except BadZipFile as error:
        raise ExchangeError("FreeCAD working document is invalid") from error
    with archive, ZipFile(target, "w", ZIP_DEFLATED) as output:
        names = set()
        expanded = 0
        for entry in archive.infolist():
            expanded += entry.file_size
            if entry.file_size > MAX_MODEL or expanded > MAX_EXPANDED:
                raise ExchangeError("FreeCAD archive exceeds the input limit")
            name = entry.filename
            if name in names or entry.is_dir() or name.startswith("/") or ".." in Path(name).parts:
                raise ExchangeError("Invalid FreeCAD archive entry")
            names.add(name)
            if name in ("GuiDocument.xml", "thumbnails/Thumbnail.png") or DISPLAY_RECORD.fullmatch(name):
                continue
            with archive.open(entry) as old, output.open(name, "w") as new:
                shutil.copyfileobj(old, new)
    if "Document.xml" not in names or target.stat().st_size > MAX_MODEL:
        raise ExchangeError("Invalid FreeCAD document")


class DesktopBridge:
    def __init__(self, exchange: Path, workspace: Path, open_document, notify):
        self.exchange = Path(exchange)
        self.workspace = Path(workspace)
        self.open_document = open_document
        self.notify = notify
        self.current = None
        self.pending = None
        self.closed_document = False
        self.opened = set()
        self._last_fault = None
        self.workspace.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _state_path(self) -> Path:
        return self.current["path"].parent / "state.json"

    def _remember_pending(self, save_id: str | None) -> None:
        path = self._state_path()
        temporary = path.with_name("." + uuid.uuid4().hex + ".tmp")
        record = {"version": 1, "session_id": self.current["session_id"],
                  "pending_id": save_id, "closed": self.closed_document}
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(record, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _fault(self, message: str) -> None:
        if message != self._last_fault:
            self._last_fault = message
            self.notify(message, error=True)

    def _session(self, session_id: str) -> Path:
        if not ID.fullmatch(session_id):
            raise ExchangeError("Invalid edit session")
        directory = self.exchange / session_id
        if directory.is_symlink() or not directory.is_dir():
            raise ExchangeError("Invalid edit session directory")
        return directory

    def scan_requests(self) -> None:
        if self.current and self.closed_document and not self.pending:
            self._finish_close()
        if self.current:
            return
        if not self.exchange.is_dir() or self.exchange.is_symlink():
            self._fault("Enmesh exchange directory is unavailable.")
            return
        details = self.exchange.stat()
        if details.st_uid != os.getuid() or details.st_mode & 0o022:
            self._fault("Enmesh exchange directory is not private to this desktop account.")
            return
        self._last_fault = None
        for directory in sorted(self.exchange.iterdir(), key=lambda path: path.stat().st_mtime, reverse=True)[:256]:
            if not ID.fullmatch(directory.name) or directory.name in self.opened:
                continue
            request = directory / "request.json"
            if (directory / "closed.json").exists() or not request.exists():
                continue
            try:
                self._open_request(directory.name)
            except (ExchangeError, OSError, ValueError, json.JSONDecodeError) as error:
                self.opened.add(directory.name)
                self.notify(f"Enmesh could not open the edit: {error}", error=True)
                try:
                    self._publish_closed(directory.name)
                except (ExchangeError, OSError) as close_error:
                    self._fault(f"Enmesh could not release the failed edit: {close_error}")
            return

    def _open_request(self, session_id: str) -> None:
        directory = self._session(session_id)
        request = json.loads(read_regular(directory / "request.json", 4096))
        if (request.get("version") != 1 or request.get("session_id") != session_id
                or not isinstance(request.get("source_sha256"), str)
                or not DIGEST.fullmatch(request["source_sha256"])):
            raise ExchangeError("Invalid edit request")
        source = read_regular(directory / "source.FCStd", MAX_MODEL)
        if hashlib.sha256(source).hexdigest() != request["source_sha256"]:
            raise ExchangeError("Source model changed during transfer")
        private = self.workspace / session_id
        if private.is_symlink():
            raise ExchangeError("Invalid private workspace")
        private.mkdir(mode=0o700, exist_ok=True)
        working = private / "Enmesh-edit.FCStd"
        if working.exists():
            read_regular(working, MAX_MODEL)
        else:
            with TemporaryDirectory(dir=private) as temporary:
                staged = Path(temporary) / "model.FCStd"
                staged.write_bytes(source)
                os.replace(staged, working)
        pending = None
        closed = False
        state = private / "state.json"
        if state.exists():
            record = json.loads(read_regular(state, 4096))
            if record.get("version") != 1 or record.get("session_id") != session_id:
                raise ExchangeError("Invalid desktop edit state")
            pending = record.get("pending_id")
            if pending is not None and (not isinstance(pending, str) or not ID.fullmatch(pending)):
                raise ExchangeError("Invalid pending desktop save")
            closed = record.get("closed") is True
        document = self.open_document(working)
        self.current = {"session_id": session_id, "document": document, "path": working}
        self.pending = pending if pending and (directory / "incoming" / (pending + ".FCStd")).is_file() else None
        self.closed_document = closed
        if self.pending is None and (private / "queued.FCStd").exists():
            self._publish_queued()
        self.opened.add(session_id)
        self.notify("Enmesh model opened. Save in FreeCAD to create a revision.")

    def saved(self, document, filename: str) -> None:
        if not self.current or document is not self.current["document"]:
            return
        working = self.current["path"]
        if Path(filename).resolve() != working.resolve():
            return
        if self.pending:
            try:
                queued = working.parent / "queued.FCStd"
                with TemporaryDirectory(dir=working.parent) as temporary:
                    staged = Path(temporary) / "queued.FCStd"
                    normalize(working, staged)
                    os.replace(staged, queued)
                self.notify("Latest FreeCAD save queued for Enmesh review.")
            except (ExchangeError, OSError, ValueError) as error:
                self.notify(f"Enmesh could not queue the save: {error}", error=True)
            return
        try:
            self._publish(working, normalized=False)
        except (ExchangeError, OSError, ValueError) as error:
            self.notify(f"Enmesh could not send the save: {error}", error=True)

    def _publish(self, source: Path, *, normalized: bool) -> None:
        directory = self._session(self.current["session_id"])
        incoming = directory / "incoming"
        if incoming.is_symlink():
            raise ExchangeError("Invalid incoming directory")
        incoming.mkdir(mode=0o700, exist_ok=True)
        save_id = uuid.uuid4().hex
        destination = incoming / f"{save_id}.FCStd"
        with TemporaryDirectory(dir=incoming) as temporary:
            staged = Path(temporary) / "model.FCStd"
            if normalized:
                staged.write_bytes(read_regular(source, MAX_MODEL))
            else:
                try:
                    normalize(source, staged)
                except BadZipFile as error:
                    raise ExchangeError("FreeCAD working document is invalid") from error
            if destination.exists() or destination.is_symlink():
                raise ExchangeError("Edit ID already exists")
            self._remember_pending(save_id)
            os.replace(staged, destination)
        self.pending = save_id
        self.notify("Enmesh is reviewing the saved model.")

    def _publish_queued(self) -> None:
        queued = self.current["path"].parent / "queued.FCStd"
        self._publish(queued, normalized=True)
        queued.unlink()

    def _publish_closed(self, session_id: str) -> None:
        directory = self._session(session_id)
        marker = directory / "closed.json"
        if marker.is_symlink():
            raise ExchangeError("Invalid closed session marker")
        record = {"version": 1, "session_id": session_id}
        temporary = directory / ("." + uuid.uuid4().hex + ".tmp")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(record, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, marker)
        finally:
            temporary.unlink(missing_ok=True)

    def _finish_close(self) -> None:
        self._publish_closed(self.current["session_id"])
        self.current = None
        self.closed_document = False
        self.notify("Enmesh edit session closed.")

    def closed(self, document) -> None:
        if self.current and document is self.current["document"]:
            self.closed_document = True
            try:
                self._remember_pending(self.pending)
                if not self.pending and not (self.current["path"].parent / "queued.FCStd").exists():
                    self._finish_close()
            except (ExchangeError, OSError) as error:
                self.notify(f"Enmesh could not close the edit: {error}", error=True)

    def scan_acknowledgement(self) -> None:
        if not self.current:
            return
        if not self.pending:
            if (self.current["path"].parent / "queued.FCStd").exists():
                try:
                    self._publish_queued()
                except (ExchangeError, OSError, ValueError) as error:
                    self._fault(f"Enmesh could not send the queued save: {error}")
            return
        try:
            ack = self._session(self.current["session_id"]) / "acknowledgements" / f"{self.pending}.json"
            if not ack.exists():
                return
            result = json.loads(read_regular(ack, 4096))
            if result.get("status") not in ("saved", "conflict", "error"):
                raise ExchangeError("Invalid Enmesh save response")
            status = result["status"]
            if status == "saved":
                revision = result.get("revision_id")
                if not isinstance(revision, str) or not ID.fullmatch(revision):
                    raise ExchangeError("Invalid revision response")
                self.notify("Enmesh saved the edit as a new revision.")
            else:
                self.notify(result.get("message") or "Enmesh could not save the edit. Save again to retry.", error=True)
            self.pending = None
            self._remember_pending(None)
            if (self.current["path"].parent / "queued.FCStd").exists():
                self._publish_queued()
            elif self.closed_document:
                self._finish_close()
        except (ExchangeError, OSError, ValueError, json.JSONDecodeError) as error:
            self._fault(f"Enmesh save response failed: {error}")
