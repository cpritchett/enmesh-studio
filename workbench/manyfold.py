"""Publish an immutable revision to the configured Manyfold default library."""
import base64
import json
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


MEDIA_TYPE = "application/vnd.manyfold.v0+json"
MAX_FILE_BYTES = 32 * 1024 * 1024


class ManyfoldError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Manyfold:
    def __init__(self, origin: str, token_file: str):
        parsed = urlsplit(origin)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or origin != f"https://{parsed.netloc}":
            raise ValueError("Manyfold needs an exact HTTPS origin.")
        self.origin = origin
        self.token_file = Path(token_file)
        self.opener = build_opener(NoRedirect())

    def _request(self, token, method, path, status, *, headers=None, data=None):
        request = Request(self.origin + path, method=method, data=data,
                          headers={"Authorization": f"Bearer {token}", **(headers or {})})
        try:
            with self.opener.open(request, timeout=30) as response:
                if response.status == status:
                    return response.headers
        except HTTPError as error:
            error.close()
            raise ManyfoldError(f"Manyfold returned HTTP {error.code}.") from None
        except (OSError, URLError):
            raise ManyfoldError("Manyfold did not respond.") from None
        raise ManyfoldError("Manyfold returned an unexpected response.")

    def _location(self, headers, pattern):
        location = headers.get("Location", "").removeprefix(self.origin)
        if not re.fullmatch(pattern, location):
            raise ManyfoldError("Manyfold returned an invalid location.")
        return location

    def _upload(self, token, file):
        size = file.stat().st_size
        if not 0 < size <= MAX_FILE_BYTES:
            raise ManyfoldError("A model file is empty or exceeds 32 MiB.")
        metadata = base64.b64encode(file.name.encode()).decode()
        headers = self._request(token, "POST", "/upload", 201, headers={
            "Tus-Resumable": "1.0.0", "Upload-Length": str(size), "Upload-Metadata": f"filename {metadata}",
        }, data=b"")
        path = self._location(headers, r"/upload/[a-zA-Z0-9_-]+")
        headers = self._request(token, "PATCH", path, 204, headers={
            "Tus-Resumable": "1.0.0", "Upload-Offset": "0", "Content-Type": "application/offset+octet-stream",
        }, data=file.read_bytes())
        if headers.get("Upload-Offset") != str(size):
            raise ManyfoldError("Manyfold reported an incomplete upload.")
        return {"id": self.origin + path, "name": file.name}

    def save(self, name, files, mark_pending):
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            raise ManyfoldError("The Manyfold credential is unavailable.") from None
        if not re.fullmatch(r"[A-Za-z0-9._~-]+", token):
            raise ManyfoldError("The Manyfold credential is invalid.")
        uploads = [self._upload(token, file) for file in files]
        mark_pending()
        result = self._request(token, "POST", "/models", 201,
                               headers={"Accept": MEDIA_TYPE, "Content-Type": MEDIA_TYPE},
                               data=json.dumps({"name": name, "files": uploads}).encode())
        return self.origin + self._location(result, r"/models/[a-zA-Z0-9_-]+")
