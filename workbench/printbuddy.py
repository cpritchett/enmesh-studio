"""Stage a reviewed G-code artifact in a Printbuddy library."""

import hashlib
import json
import re
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class PrintbuddyError(RuntimeError):
    pass


class PrintbuddyPending(PrintbuddyError):
    pass


class PrintbuddyRejected(PrintbuddyError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def _origin(value: str, *, allow_loopback: bool = False) -> str:
    parsed = urlsplit(value)
    loopback = allow_loopback and parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")
    if (not (parsed.scheme == "https" or loopback) or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or value != f"{parsed.scheme}://{parsed.netloc}"):
        raise ValueError("Printbuddy needs an exact HTTPS origin or a local loopback origin.")
    return value


class Printbuddy:
    def __init__(self, origin: str, public_origin: str, token_file: str | None = None):
        self.origin = _origin(origin, allow_loopback=True)
        self.public_origin = _origin(public_origin, allow_loopback=True)
        self.token_file = Path(token_file) if token_file else None
        self.opener = build_opener(_NoRedirect())

    def _request(self, method: str, path: str, *, data: bytes | None = None,
                 headers: dict | None = None, limit: int = 8 * 1024 * 1024):
        headers = dict(headers or {})
        if self.token_file:
            try:
                token = self.token_file.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                raise PrintbuddyError("The Printbuddy credential is unavailable.") from None
            if not re.fullmatch(r"[A-Za-z0-9._~-]+", token):
                raise PrintbuddyError("The Printbuddy credential is invalid.")
            headers["X-API-Key"] = token
        request = Request(self.origin + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                if response.status not in (200, 201):
                    raise PrintbuddyError(f"Printbuddy returned HTTP {response.status}.")
                body = response.read(limit + 1)
                if len(body) > limit:
                    raise PrintbuddyError("Printbuddy's response exceeds the expected size.")
                return body
        except HTTPError as exc:
            exc.close()
            if 400 <= exc.code < 500:
                raise PrintbuddyRejected(f"Printbuddy returned HTTP {exc.code}.") from None
            raise PrintbuddyError(f"Printbuddy returned HTTP {exc.code}.") from None
        except (OSError, URLError):
            raise PrintbuddyError("Printbuddy did not respond.") from None

    def _existing(self, digest: str, filename: str, size: int) -> int | None:
        try:
            files = json.loads(self._request("GET", "/api/v1/library/files"))
        except (ValueError, TypeError):
            raise PrintbuddyError("Printbuddy returned an invalid library list.") from None
        if not isinstance(files, list):
            raise PrintbuddyError("Printbuddy returned an invalid library list.")
        matches = [row["id"] for row in files if isinstance(row, dict)
                   and row.get("filename") == filename
                   and isinstance(row.get("id"), int) and row["id"] > 0]
        for file_id in matches:
            self._verified(file_id, digest, size)
        return min(matches) if matches else None

    def _verified(self, file_id: int, digest: str, size: int) -> dict:
        content = self._request("GET", f"/api/v1/library/files/{file_id}/download", limit=size)
        if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
            raise PrintbuddyError("Printbuddy's saved file differs from the reviewed G-code.")
        return {"id": file_id,
                "url": f"{self.public_origin}/gcode-viewer?library_file={file_id}"}

    def verify(self, file_id: int, digest: str, size: int) -> dict:
        if not isinstance(file_id, int) or file_id <= 0:
            raise PrintbuddyError("The saved Printbuddy file ID is invalid.")
        return self._verified(file_id, digest, size)

    def save(self, filename: str, content: bytes, digest: str, mark_pending,
             mark_uploaded, mark_rejected, *, reconcile_only: bool = False) -> dict:
        if not re.fullmatch(r"enmesh-[A-Za-z0-9_-]{1,48}-[0-9a-f]{32}\.gcode", filename):
            raise PrintbuddyError("The G-code filename is invalid.")
        if not content or hashlib.sha256(content).hexdigest() != digest:
            raise PrintbuddyError("The reviewed G-code changed before upload.")
        existing = self._existing(digest, filename, len(content))
        if existing is not None:
            return {"id": existing, "url": f"{self.public_origin}/gcode-viewer?library_file={existing}"}
        if reconcile_only:
            raise PrintbuddyPending("Printbuddy has not shown the earlier upload yet. Check its library before retrying.")
        boundary = "enmesh" + uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
                "Content-Type: application/octet-stream\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
        mark_pending()
        try:
            response = self._request("POST", "/api/v1/library/files", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        except PrintbuddyRejected:
            mark_rejected()
            raise
        try:
            uploaded = json.loads(response)
        except (ValueError, TypeError):
            raise PrintbuddyError("Printbuddy returned an invalid upload receipt.") from None
        file_id = uploaded.get("id") if isinstance(uploaded, dict) else None
        if not isinstance(file_id, int) or file_id <= 0 or uploaded.get("filename") != filename:
            raise PrintbuddyError("Printbuddy returned an invalid upload receipt.")
        mark_uploaded(file_id)
        return self._verified(file_id, digest, len(content))
