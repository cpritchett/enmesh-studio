"""Run the fixed CAD profile behind a private Unix socket.

Run this as a separate service with Docker access. The web application gets
the socket only. Image, command, mounts and sandbox flags are owner selected.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import uuid

from . import MAX_DOCUMENT, MAX_PROGRAM, MAX_REPLY
from .archive import screen_fcstd, UnsafeDocument

MAX_REQUEST = 45 * 1024 * 1024
MAX_MESH = 32 * 1024 * 1024
CONTAINER_SECONDS = 120


def _pin(value: str) -> bool:
    return bool(re.fullmatch(r"(?:sha256:[0-9a-f]{64}|[a-z0-9._:/-]+@sha256:[0-9a-f]{64})", value))


class Supervisor:
    def __init__(self, socket_path: Path, image: str, *, docker: str = "docker"):
        self.socket_path = Path(socket_path)
        if not self.socket_path.is_absolute():
            raise ValueError("Socket path must be absolute")
        if not _pin(image):
            raise ValueError("Worker image must be an immutable digest or local image ID")
        if not shutil.which(docker):
            raise ValueError("Docker is unavailable")
        self.image, self.docker = image, docker
        self.poisoned = False

    def _failure(self, name: str, operation: str) -> ValueError:
        # Only the fixed no-follow collector can read this optional artifact.
        # Treat its content as untrusted data even though inside.py writes it.
        try:
            result = subprocess.run([self.docker, "exec", name, "/usr/bin/python3",
                                     "/opt/studio/workbench/cad_worker/collect.py",
                                     "error.json"], stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=10, check=False)
            if result.returncode or len(result.stdout) > 1024:
                return ValueError(f"CAD {operation} failed")
            data = json.loads(result.stdout)
            if not isinstance(data, dict):
                return ValueError(f"CAD {operation} failed")
            kind = data.get("type", "")
            message = data.get("message", "")
            line = data.get("program_line")
            if not isinstance(kind, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", kind):
                kind = "CADException"
            if not isinstance(message, str):
                message = "CAD operation failed"
            message = " ".join(message.split())[:400]
            message = re.sub(r"(?<![A-Za-z0-9])/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+",
                             "<path>", message)
            message = re.sub(r"[A-Za-z]:\\[^\s,;:]+", "<path>", message)
            message = re.sub(r"sk-[A-Za-z0-9_-]{8,}", "<secret>", message)
            location = f" (generated line {line})" if (operation == "build" and
                isinstance(line, int) and not isinstance(line, bool) and 1 <= line <= 10000) else ""
            return ValueError(f"CAD {operation} failed: {kind}{location}: {message}")
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            return ValueError(f"CAD {operation} failed")

    def _run(self, inputs: Path, outputs: Path, operation: str,
             *, deadline: float | None = None) -> None:
        name = "enmesh-cad-" + uuid.uuid4().hex[:20]
        command = [self.docker, "run", "-d", "--name", name,
                   "--network=none", "--read-only", "--cap-drop=ALL",
                   "--security-opt=no-new-privileges", "--pids-limit=64",
                   "--memory=2048m", "--memory-swap=2048m", "--cpus=2",
                   "--log-driver=none", "--ipc=none", "--no-healthcheck",
                   "--ulimit", "nofile=128:128", "--ulimit", "fsize=33554432:33554432",
                   "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=64m",
                   "--tmpfs", "/job:rw,nosuid,nodev,noexec,size=64m,nr_inodes=128,mode=1777",
                   "--user", "65534:65534",
                   "--env", "HOME=/tmp", "--env", "QT_QPA_PLATFORM=offscreen",
                   "--env", "PYTHONPATH=/opt/studio",
                   "--mount", f"type=bind,source={inputs},target=/input,readonly",
                   self.image, "/bin/sh",
                   "/opt/studio/workbench/cad_worker/launch.sh", operation]
        try:
            # No container logs are collected. The fixed wrapper reports only
            # the exit code in bounded tmpfs and keeps it mounted for collection.
            result = subprocess.run(command, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=15, check=False)
            if result.returncode:
                raise ValueError(f"CAD {operation} exited with code {result.returncode}")
            deadline = deadline if deadline is not None else time.monotonic() + CONTAINER_SECONDS
            status_data = None
            while time.monotonic() < deadline:
                status = subprocess.run([self.docker, "exec", name, "/usr/bin/python3",
                                         "/opt/studio/workbench/cad_worker/collect.py",
                                         ".status"], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, timeout=10, check=False)
                if status.returncode == 0:
                    status_data = status.stdout
                    break
                time.sleep(0.2)
            else:
                raise ValueError(f"CAD {operation} exceeded {CONTAINER_SECONDS} seconds")
            if status_data != b"0\n":
                raise self._failure(name, operation)
            expected = {".status", "model.FCStd"} if operation == "build" else {
                ".status", "report.json", "model.stl"}
            def inventory():
                listing = subprocess.run([self.docker, "exec", name, "/usr/bin/python3",
                                          "/opt/studio/workbench/cad_worker/collect.py",
                                          "inventory"], stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, timeout=10, check=False)
                if listing.returncode:
                    raise ValueError("CAD worker created unexpected files")
                if len(listing.stdout) > 65536:
                    raise ValueError("CAD output inventory exceeded limit")
                return {part.decode("utf-8") for part in listing.stdout.split(b"\0") if part}
            if inventory() != expected:
                raise ValueError("CAD worker created unexpected files")
            for filename in expected - {".status"}:
                data = subprocess.run([self.docker, "exec", name, "/usr/bin/python3",
                                       "/opt/studio/workbench/cad_worker/collect.py",
                                       filename], stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, timeout=15, check=False)
                if data.returncode or len(data.stdout) > 32 * 1024 * 1024:
                    raise ValueError("CAD output collection failed or exceeded limit")
                (outputs / filename).write_bytes(data.stdout)
            if inventory() != expected:
                raise ValueError("CAD worker changed output inventory")
        except subprocess.TimeoutExpired as error:
            raise ValueError(f"CAD {operation} command timed out") from error
        finally:
            # Also remove a still-running container after CLI timeout.
            try:
                removed = subprocess.run([self.docker, "rm", "-f", name],
                                         stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, timeout=10, check=False)
            except subprocess.TimeoutExpired as error:
                self.poisoned = True
                raise ValueError("CAD container cleanup could not be verified") from error
            if removed.returncode:
                self.poisoned = True
                raise ValueError("CAD container cleanup could not be verified")

    @staticmethod
    def _file(path: Path, maximum: int) -> bytes:
        if path.is_symlink() or not path.is_file():
            raise ValueError("CAD worker did not produce an ordinary artifact")
        if path.stat().st_size > maximum:
            raise ValueError("CAD worker artifact exceeds the limit")
        return path.read_bytes()

    @staticmethod
    def _decode(value: str | None) -> bytes | None:
        if value is None:
            return None
        if not isinstance(value, str) or len(value) > (MAX_DOCUMENT * 4 // 3 + 8):
            raise ValueError("Parent document exceeds the limit")
        try:
            data = base64.b64decode(value, validate=True)
        except ValueError as error:
            raise ValueError("Parent document encoding is invalid") from error
        screen_fcstd(data)
        return data

    def execute(self, request: dict) -> dict:
        if self.poisoned:
            raise ValueError("CAD supervisor needs operator cleanup before another job")
        if not isinstance(request, dict) or request.get("operation") not in {"build", "inspect"}:
            raise ValueError("Unsupported CAD operation")
        parent = self._decode(request.get("parent"))
        operation = request["operation"]
        if operation == "inspect" and parent is None:
            raise ValueError("Inspection needs a document")
        checks = request.get("checks", []) if operation == "build" else []
        if not isinstance(checks, list) or len(checks) > 32:
            raise ValueError("Dimension check limit exceeded")
        program = request.get("program") if operation == "build" else None
        if operation == "build" and (not isinstance(program, str) or
                                     not 0 < len(program.encode("utf-8")) <= MAX_PROGRAM):
            raise ValueError("CAD program limit exceeded")
        with tempfile.TemporaryDirectory(prefix="enmesh-cad-") as temp:
            deadline = time.monotonic() + CONTAINER_SECONDS
            root = Path(temp)
            build_in, build_out = root / "build-in", root / "build-out"
            inspect_in, inspect_out = root / "inspect-in", root / "inspect-out"
            for folder in (build_in, build_out, inspect_in, inspect_out):
                folder.mkdir(mode=0o755)
            # TemporaryDirectory root stays private (0700) on the host. The
            # daemon resolves the bind mount before the container drops UID.
            os.chmod(build_in, 0o755)
            os.chmod(inspect_in, 0o755)
            if operation == "build":
                (build_in / "program.py").write_text(program, encoding="utf-8")
                os.chmod(build_in / "program.py", 0o444)
                if parent is not None:
                    (build_in / "parent.FCStd").write_bytes(parent)
                    os.chmod(build_in / "parent.FCStd", 0o444)
                if time.monotonic() >= deadline:
                    raise ValueError(f"CAD attempt exceeded {CONTAINER_SECONDS} seconds")
                self._run(build_in, build_out, "build", deadline=deadline)
                candidate = self._file(build_out / "model.FCStd", MAX_DOCUMENT)
                screen_fcstd(candidate)
            else:
                candidate = parent
            (inspect_in / "model.FCStd").write_bytes(candidate)
            (inspect_in / "checks.json").write_text(json.dumps(checks), encoding="utf-8")
            os.chmod(inspect_in / "model.FCStd", 0o444)
            os.chmod(inspect_in / "checks.json", 0o444)
            if time.monotonic() >= deadline:
                raise ValueError(f"CAD attempt exceeded {CONTAINER_SECONDS} seconds")
            self._run(inspect_in, inspect_out, "inspect", deadline=deadline)
            report_bytes = self._file(inspect_out / "report.json", 1024 * 1024)
            report = json.loads(report_bytes)
            mesh = self._file(inspect_out / "model.stl", MAX_MESH)
            if {p.name for p in build_out.iterdir()} != ({"model.FCStd"} if operation == "build" else set()) or \
                    {p.name for p in inspect_out.iterdir()} != {"report.json", "model.stl"}:
                raise ValueError("CAD inspector created unexpected files")
            if not isinstance(report, dict) or report.get("measurements", {}).get("solid_count") != 1:
                raise ValueError("CAD inspector did not verify one solid")
            report["runtime"]["worker_image"] = self.image
            result = {"ok": True, "report": report}
            if operation == "build":
                result["document"] = base64.b64encode(candidate).decode("ascii")
            result["mesh"] = base64.b64encode(mesh).decode("ascii")
            return result

    def _connection(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(300)
            try:
                header = conn.recv(4)
                if len(header) != 4:
                    return
                length = struct.unpack("!I", header)[0]
                if length > MAX_REQUEST:
                    raise ValueError("CAD request exceeds the limit")
                data = bytearray()
                while len(data) < length:
                    chunk = conn.recv(min(65536, length - len(data)))
                    if not chunk:
                        raise ValueError("CAD request was incomplete")
                    data.extend(chunk)
                response = self.execute(json.loads(data))
            except Exception as error:
                response = {"ok": False, "error": str(error)[:1000]}
            encoded = json.dumps(response, separators=(",", ":"), allow_nan=False).encode()
            if len(encoded) > MAX_REPLY:
                encoded = b'{"ok":false,"error":"CAD result exceeds the limit"}'
            try:
                conn.sendall(struct.pack("!I", len(encoded)) + encoded)
            except OSError:
                pass

    def serve_forever(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists() or self.socket_path.is_symlink():
            raise ValueError("CAD socket already exists")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(self.socket_path))
            os.chmod(self.socket_path, 0o660)
            server.listen(8)
            try:
                while True:
                    conn, _ = server.accept()
                    # One admitted job at a time bounds containers, request
                    # buffers, CPU and memory for this small local service.
                    self._connection(conn)
            finally:
                self.socket_path.unlink(missing_ok=True)


if __name__ == "__main__":
    path = os.environ.get("STUDIO_CAD_SOCKET", "")
    image = os.environ.get("STUDIO_CAD_IMAGE", "")
    Supervisor(Path(path), image).serve_forever()
