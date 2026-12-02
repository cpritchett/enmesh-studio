"""Client for the separately operated, fixed-profile CAD worker supervisor.

This module never launches a CAD interpreter or Docker. The web process needs
access only to the supervisor's private Unix socket, not to the Docker socket.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import socket
import struct

MAX_DOCUMENT = 32 * 1024 * 1024
MAX_PROGRAM = 64 * 1024
MAX_REPLY = 96 * 1024 * 1024
MAX_REQUEST = 45 * 1024 * 1024


class CadWorkerError(RuntimeError):
    """A bounded worker failure suitable for a maker-facing diagnostic."""


def _receive(sock: socket.socket, maximum: int) -> dict:
    header = bytearray()
    while len(header) < 4:
        part = sock.recv(4 - len(header))
        if not part:
            raise CadWorkerError("CAD supervisor closed the connection")
        header.extend(part)
    length = struct.unpack("!I", header)[0]
    if length > maximum:
        raise CadWorkerError("CAD supervisor response exceeds the limit")
    chunks = bytearray()
    while len(chunks) < length:
        part = sock.recv(min(65536, length - len(chunks)))
        if not part:
            raise CadWorkerError("CAD supervisor response was incomplete")
        chunks.extend(part)
    try:
        return json.loads(chunks)
    except (ValueError, UnicodeDecodeError) as error:
        raise CadWorkerError("CAD supervisor returned an invalid response") from error


class CadWorker:
    def __init__(self, socket_path: str | Path):
        self.socket_path = Path(socket_path)
        if not self.socket_path.is_absolute():
            raise CadWorkerError("STUDIO_CAD_SOCKET must be an absolute path")

    @classmethod
    def from_env(cls) -> "CadWorker":
        value = os.environ.get("STUDIO_CAD_SOCKET")
        if not value:
            raise CadWorkerError("Isolated CAD worker is not configured")
        return cls(value)

    def check_ready(self):
        if not self.socket_path.is_socket():
            raise CadWorkerError("Isolated CAD worker is unavailable")

    def _request(self, payload: dict) -> dict:
        data = json.dumps(payload, separators=(",", ":")).encode()
        if len(data) > MAX_REQUEST:
            raise CadWorkerError("CAD request exceeds the limit")
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(300)
                sock.connect(str(self.socket_path))
                sock.sendall(struct.pack("!I", len(data)) + data)
                answer = _receive(sock, MAX_REPLY)
        except (OSError, TimeoutError) as error:
            raise CadWorkerError("Isolated CAD worker is unavailable") from error
        if not answer.get("ok"):
            raise CadWorkerError(str(answer.get("error", "CAD worker failed"))[:1000])
        return answer

    @staticmethod
    def _parent(parent: Path | None) -> str | None:
        if parent is None:
            return None
        try:
            data = Path(parent).read_bytes()
        except OSError as error:
            raise CadWorkerError("Parent FreeCAD document is unavailable") from error
        if len(data) > MAX_DOCUMENT:
            raise CadWorkerError("Parent FreeCAD document exceeds 32 MiB")
        return base64.b64encode(data).decode("ascii")

    def inspect(self, parent: Path) -> dict:
        return self._request({"operation": "inspect", "parent": self._parent(parent)})["report"]

    def export_mesh(self, parent: Path, output: Path) -> dict:
        answer = self._request({"operation": "inspect", "parent": self._parent(parent)})
        try:
            mesh = base64.b64decode(answer["mesh"], validate=True)
        except (KeyError, ValueError) as error:
            raise CadWorkerError("CAD inspector returned an invalid mesh") from error
        if len(mesh) > MAX_DOCUMENT:
            raise CadWorkerError("CAD inspector mesh exceeds 32 MiB")
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            raise CadWorkerError("CAD mesh path is a symlink")
        target.write_bytes(mesh)
        return answer["report"]
    def build(self, program: str, parent: Path | None, output: Path, checks: list) -> dict:
        encoded = program.encode("utf-8")
        if not encoded or len(encoded) > MAX_PROGRAM:
            raise CadWorkerError("CAD program must be between 1 byte and 64 KiB")
        if not isinstance(checks, list) or len(checks) > 32:
            raise CadWorkerError("Too many dimension checks")
        answer = self._request({"operation": "build", "program": program,
                                "parent": self._parent(parent), "checks": checks})
        folder = Path(output)
        folder.mkdir(parents=True, exist_ok=True)
        for field, name in (("document", "model.FCStd"), ("mesh", "model.stl")):
            try:
                raw = base64.b64decode(answer[field], validate=True)
            except (KeyError, ValueError) as error:
                raise CadWorkerError("CAD worker returned an invalid artifact") from error
            if len(raw) > MAX_DOCUMENT:
                raise CadWorkerError("CAD worker artifact exceeds 32 MiB")
            target = folder / name
            if target.is_symlink():
                raise CadWorkerError("CAD output path is a symlink")
            target.write_bytes(raw)
        return answer["report"]
