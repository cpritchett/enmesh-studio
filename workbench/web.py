"""Local web interface for turning a FreeCAD document into a reviewed slice."""

from __future__ import annotations

import fcntl
import hashlib
import ipaddress
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .adviser import AdviserError, configure_status
from .auth import FLOW_COOKIE, SESSION_COOKIE, SESSION_SECONDS, OIDCAuth, cookie_value, set_cookie
from .cad_worker import CadWorkerError
from .desktop_exchange import DesktopExchange
from .manyfold import Manyfold, ManyfoldError
from .pipeline import PipelineError, export_stl, run_job
from .printbuddy import Printbuddy, PrintbuddyError, PrintbuddyPending
from .profile_store import ProfileStore
from .projects import CadSettings, ProjectBusyError, ProjectRequestConflictError, ProjectUnavailableError, ProjectStore

APP_NAME = "Enmesh Studio"
MAX_UPLOAD_BYTES = 32 * 1024 * 1024
JOB_ID = re.compile(r"[0-9a-f]{32}\Z")
PROFILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
STATIC_HTML = Path(__file__).parent / "static" / "index.html"


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, value: dict) -> None:
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)


def _load_profiles(path: Path) -> dict[str, dict]:
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list) or not data:
        raise ValueError("Profiles must be a nonempty JSON list")
    profiles = {}
    for profile in data:
        if not isinstance(profile, dict):
            raise ValueError("Each profile must be an object")
        identifier = profile.get("id")
        name = profile.get("name")
        if not isinstance(identifier, str) or not PROFILE_ID.fullmatch(identifier):
            raise ValueError("Profile ID must use letters, digits, dot, dash or underscore")
        if identifier in profiles:
            raise ValueError(f"Duplicate profile ID: {identifier}")
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ValueError("Each profile needs a short name")
        for key in ("machine", "process", "filament"):
            value = profile.get(key)
            if not isinstance(value, str) or not Path(value).is_absolute():
                raise ValueError(f"Profile {identifier} needs an absolute {key} path")
            if not Path(value).is_file():
                raise ValueError(f"Profile {identifier} {key} file does not exist")
        bed_type = profile.get("bed_type")
        if bed_type is not None and (not isinstance(bed_type, str) or len(bed_type) > 120):
            raise ValueError(f"Profile {identifier} has an invalid bed type")
        profiles[identifier] = profile.copy()
    return profiles


class JobStore:
    def __init__(self, data_dir: Path, profiles: dict[str, dict], freecad: str, orca: str,
                 catalog_root: Path | None = None, catalog_version: str = ""):
        self.data_dir = data_dir.expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.data_dir.chmod(0o700)
        self._lock_file = (self.data_dir / ".server.lock").open("a+b")
        try:
            fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._lock_file.close()
            raise RuntimeError("This job directory is already in use") from exc
        self.cad = CadSettings(self.data_dir)
        self.profiles = profiles
        try:
            self.profile_settings = ProfileStore(self.data_dir, self.profiles, catalog_root, catalog_version)
        except Exception:
            fcntl.flock(self._lock_file, fcntl.LOCK_UN)
            self._lock_file.close()
            raise
        self.freecad = freecad
        self.orca = orca
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="print-job")
        self.lock = threading.RLock()
        self.printbuddy_origin = None
        self.printbuddy_public_origin = None
        self._recover()

    def close(self) -> None:
        self.executor.shutdown(wait=True, cancel_futures=True)
        if not self._lock_file.closed:
            fcntl.flock(self._lock_file, fcntl.LOCK_UN)
            self._lock_file.close()

    def _recover(self) -> None:
        for metadata in self.data_dir.glob("*/job.json"):
            try:
                job = json.loads(metadata.read_text(encoding="utf-8"))
                if job.get("status") not in ("queued", "processing"):
                    continue
                artifact = metadata.parent / "output.gcode"
                report = metadata.parent / "review.json"
                job["status"] = "interrupted"
                if artifact.is_file() and report.is_file():
                    try:
                        review = json.loads(report.read_text(encoding="utf-8"))
                        with artifact.open("rb") as stream:
                            digest = hashlib.file_digest(stream, "sha256").hexdigest()
                        if review.get("artifact", {}).get("sha256") == digest:
                            job["status"] = "ready"
                            job["review"] = review
                    except (OSError, json.JSONDecodeError, TypeError, AttributeError):
                        pass
                if job["status"] == "interrupted":
                    job["error"] = "The service stopped before the slice finished. Retry this job."
                job["updated_at"] = _timestamp()
                _write_json(metadata, job)
            except (OSError, json.JSONDecodeError, TypeError):
                continue

    def job_path(self, identifier: str) -> Path:
        if not JOB_ID.fullmatch(identifier):
            raise ValueError("Invalid job ID")
        path = self.data_dir / identifier
        if not path.is_dir() or path.is_symlink():
            raise FileNotFoundError("Job not found")
        return path

    def get(self, identifier: str) -> dict:
        directory = self.job_path(identifier)
        path = directory / "job.json"
        with self.lock:
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
                receipt = directory / "printbuddy.json"
                if receipt.is_file() and self.printbuddy_origin and job.get("status") == "ready":
                    saved = json.loads(receipt.read_text(encoding="utf-8"))
                    if (saved.get("origin") == self.printbuddy_origin
                            and saved.get("sha256") == job.get("review", {}).get("artifact", {}).get("sha256")
                            and saved.get("pending") is not True
                            and isinstance(saved.get("id"), int) and saved["id"] > 0):
                        job["printbuddy"] = {"id": saved["id"],
                            "url": f"{self.printbuddy_public_origin}/gcode-viewer?library_file={saved['id']}"}
                return job
            except (OSError, json.JSONDecodeError) as exc:
                raise FileNotFoundError("Job record not found") from exc

    def list(self) -> list[dict]:
        jobs = []
        for path in self.data_dir.glob("*/job.json"):
            try:
                jobs.append(self.get(path.parent.name))
            except (ValueError, FileNotFoundError):
                pass
        return sorted(jobs, key=lambda item: item.get("created_at", ""), reverse=True)

    def create(self, file_name: str, source_bytes: bytes, profile_id: str, *, source_revision: dict | None = None, mesh_bytes: bytes | None = None) -> dict:
        if (
            not isinstance(file_name, str)
            or len(file_name) > 255
            or not file_name.lower().endswith(".fcstd")
            or any(character in file_name for character in "/\\\x00\r\n")
        ):
            raise ValueError("Upload a FreeCAD .FCStd document")
        if not source_bytes or len(source_bytes) > MAX_UPLOAD_BYTES:
            raise ValueError("The model is empty or exceeds 32 MiB")
        if mesh_bytes is not None and (not mesh_bytes or len(mesh_bytes) > 64 * 1024 * 1024):
            raise ValueError("The inspected mesh is empty or too large")
        identifier = uuid.uuid4().hex
        with self.profile_settings.lock:
            if profile_id not in self.profiles:
                raise ValueError("Unknown profile")
            path = self.data_dir / identifier
            path.mkdir(mode=0o700)
            source = path / "source.FCStd"
            try:
                source.write_bytes(source_bytes)
                if mesh_bytes is not None:
                    (path / "source.stl").write_bytes(mesh_bytes)
                snapshot = self.profiles[profile_id].copy()
                for key in ("machine", "process", "filament"):
                    destination = path / f"{key}.json"
                    shutil.copyfile(snapshot[key], destination)
                    snapshot[key] = str(destination)
                _write_json(path / "profile.json", snapshot)
                profile_name = self.profiles[profile_id]["name"]
            except OSError as exc:
                shutil.rmtree(path)
                raise ValueError("Could not save the model and profile snapshot") from exc
        job = {
            "cad_backend": self.cad.selected(),
            "id": identifier,
            "source_name": Path(file_name).name,
            "profile_id": profile_id,
            "profile_name": profile_name,
            "status": "queued",
            "created_at": _timestamp(),
            "updated_at": _timestamp(),
            "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        }
        if source_revision is not None:
            job["source_revision"] = source_revision
        if mesh_bytes is not None:
            job["mesh_sha256"] = hashlib.sha256(mesh_bytes).hexdigest()
        with self.lock:
            _write_json(path / "job.json", job)
        self.executor.submit(self._process, identifier)
        return job

    def retry(self, identifier: str) -> dict:
        with self.lock:
            job = self.get(identifier)
            if job["status"] not in ("failed", "interrupted"):
                raise ValueError("Only failed or interrupted jobs can be retried")
            path = self.job_path(identifier)
            if not (path / "source.FCStd").is_file() or not (path / "profile.json").is_file():
                raise ValueError("The source model or profile snapshot is missing")
            (path / "output.gcode").unlink(missing_ok=True)
            (path / "review.json").unlink(missing_ok=True)
            job["status"] = "queued"
            job.pop("error", None)
            job.pop("review", None)
            job["updated_at"] = _timestamp()
            _write_json(path / "job.json", job)
        self.executor.submit(self._process, identifier)
        return job

    def _process(self, identifier: str) -> None:
        try:
            job = self.get(identifier)
            path = self.job_path(identifier)
            with self.lock:
                job["status"] = "processing"
                job["updated_at"] = _timestamp()
                _write_json(path / "job.json", job)
            source = path / "source.FCStd"
            source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
            if job.get("source_sha256", source_digest) != source_digest:
                raise ValueError("The source no longer matches the submitted document.")
            mesh = path / "source.stl"
            if not job.get("mesh_sha256"):
                self.cad.worker(job.get("cad_backend", "local")).export_mesh(source, mesh)
                job["mesh_sha256"] = hashlib.sha256(mesh.read_bytes()).hexdigest()
                with self.lock:
                    _write_json(path / "job.json", job)
            review = run_job(
                path,
                path / "source.FCStd",
                json.loads((path / "profile.json").read_text(encoding="utf-8")),
                freecad=self.freecad,
                orca=self.orca,
                inspected_mesh=mesh, expected_mesh_sha256=job["mesh_sha256"],
            )
            if not isinstance(review, dict) or not (path / "output.gcode").is_file():
                raise RuntimeError("The slicer did not produce a reviewable G-code file")
            with self.lock:
                job = self.get(identifier)
                job["review"] = review
                job["status"] = "ready"
                job["updated_at"] = _timestamp()
                _write_json(path / "job.json", job)
        except Exception as exc:
            with self.lock:
                try:
                    job = self.get(identifier)
                    job["status"] = "failed"
                    job["error"] = str(exc)[:400]
                    job["updated_at"] = _timestamp()
                    _write_json(self.job_path(identifier) / "job.json", job)
                except (ValueError, FileNotFoundError):
                    pass


class LocalServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], store: JobStore, *, public_origin=None, trusted_proxy=None):
        if public_origin or trusted_proxy or not ipaddress.ip_address(address[0]).is_loopback:
            parsed = urlsplit(public_origin or "")
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                    or public_origin != f"https://{parsed.netloc}" or not trusted_proxy):
                raise ValueError("Proxy mode requires an exact HTTPS origin and a proxy IP address.")
            trusted_proxy = str(ipaddress.ip_address(trusted_proxy))
        self.public_origin = public_origin
        self.trusted_proxy = trusted_proxy
        oidc_keys = ("STUDIO_OIDC_ISSUER", "STUDIO_OIDC_CLIENT_ID", "STUDIO_OIDC_CLIENT_SECRET_FILE",
                     "STUDIO_OIDC_VIEWER_GROUP", "STUDIO_OIDC_MAKER_GROUP")
        configured = [bool(os.environ.get(key)) for key in oidc_keys]
        if any(configured) and (not all(configured) or not public_origin or not trusted_proxy):
            raise ValueError("OIDC needs all settings and an authenticated HTTPS proxy")
        self.auth = OIDCAuth(issuer=os.environ[oidc_keys[0]], client_id=os.environ[oidc_keys[1]],
                             client_secret_file=os.environ[oidc_keys[2]], viewer_group=os.environ[oidc_keys[3]],
                             maker_group=os.environ[oidc_keys[4]], origin=public_origin) if all(configured) else None
        manyfold_origin = os.environ.get("STUDIO_MANYFOLD_ORIGIN")
        manyfold_token = os.environ.get("STUDIO_MANYFOLD_TOKEN_FILE")
        if bool(manyfold_origin) != bool(manyfold_token):
            raise ValueError("Manyfold needs both its origin and token file.")
        self.manyfold = Manyfold(manyfold_origin, manyfold_token) if manyfold_origin and manyfold_token else None
        printbuddy_origin = os.environ.get("STUDIO_PRINTBUDDY_ORIGIN")
        printbuddy_public = os.environ.get("STUDIO_PRINTBUDDY_PUBLIC_ORIGIN")
        printbuddy_token = os.environ.get("STUDIO_PRINTBUDDY_TOKEN_FILE")
        if any((printbuddy_origin, printbuddy_public, printbuddy_token)) and not (printbuddy_origin and printbuddy_public):
            raise ValueError("Printbuddy needs an API origin and browser origin.")
        self.printbuddy = (Printbuddy(printbuddy_origin, printbuddy_public, printbuddy_token)
                           if printbuddy_origin and printbuddy_public else None)
        store.printbuddy_origin = self.printbuddy.origin if self.printbuddy else None
        store.printbuddy_public_origin = self.printbuddy.public_origin if self.printbuddy else None
        desktop_dir = os.environ.get("ENMESH_DESKTOP_EXCHANGE")
        self.desktop_url = os.environ.get("ENMESH_DESKTOP_URL")
        self.desktop_subject = os.environ.get("ENMESH_DESKTOP_SUBJECT")
        if desktop_dir or self.desktop_url or self.desktop_subject:
            parsed = urlsplit(self.desktop_url or "")
            if (not desktop_dir or not Path(desktop_dir).is_absolute() or parsed.scheme != "https"
                    or not parsed.hostname or parsed.username is not None or parsed.path not in ("", "/")
                    or parsed.query or parsed.fragment or any(c.isspace() or c == chr(92) for c in self.desktop_url)):
                raise ValueError("Desktop editing requires an absolute exchange directory and HTTPS desktop origin.")
            if public_origin and not (self.auth and self.desktop_subject):
                raise ValueError("A shared deployment must enroll one OIDC subject for its desktop.")
        super().__init__(address, LocalHandler)
        self.store = store
        self.preview_slot = threading.Lock()
        self.projects = ProjectStore(store.data_dir, store.freecad)
        self.desktop = DesktopExchange(self.projects, Path(desktop_dir)) if desktop_dir else None

    def server_close(self) -> None:
        if self.desktop:
            self.desktop.close()
        self.projects.close()
        super().server_close()


class LocalHandler(BaseHTTPRequestHandler):
    server: LocalServer

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        # Keep useful access logs without exposing authorization codes in callback queries.
        self.log_message('"%s %s" %s %s', self.command, urlsplit(self.path).path, code, size)

    def _allowed(self) -> bool:
        authority = self.headers.get("Host", "")
        permitted = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        peer = self.client_address[0]
        if peer == self.server.trusted_proxy and self.server.public_origin:
            origin_allowed = self.server.public_origin
            host_allowed = authority == urlsplit(origin_allowed).netloc
        else:
            origin_allowed = f"http://{authority}"
            host_allowed = ipaddress.ip_address(peer).is_loopback and authority in permitted
        if not host_allowed:
            self._error(403, "This host or connection is unavailable")
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin != origin_allowed:
            self._error(403, "Cross-site requests are unavailable")
            return False
        if self.command == "POST" and origin is None:
            self._error(403, "The request needs a local browser origin")
            return False
        return True

    def _response(self, status: int, content: bytes, content_type: str, *, cookie: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(content)

    def _redirect(self, location: str, *, cookie: str | None = None) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _role(self) -> str | None:
        if self.server.auth is None:
            return "maker"
        session = cookie_value(self.headers.get("Cookie", ""), SESSION_COOKIE)
        return self.server.auth.role(session)

    def _desktop_owner(self) -> str | None:
        if not self.server.desktop or self._role() != "maker":
            return None
        if not self.server.auth:
            return "local"
        cookie = cookie_value(self.headers.get("Cookie", ""), SESSION_COOKIE)
        subject = self.server.auth.subject(cookie)
        if subject and subject == self.server.desktop_subject:
            return subject
        return None

    def _require_role(self, *, maker: bool = False) -> bool:
        role = self._role()
        if role is None:
            self._error(401, "Sign in to Enmesh Studio")
            return False
        if maker and role != "maker":
            self._error(403, "This action requires the maker role")
            return False
        return True

    def _json(self, status: int, value: object) -> None:
        self._response(status, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _json_body(self, *, max_bytes: int = 32 * 1024) -> dict:
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise ValueError("Use a JSON request")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError as exc:
            raise ValueError("JSON request length is required") from exc
        if size < 2 or size > max_bytes:
            raise ValueError(f"JSON request must be between 2 bytes and {max_bytes // 1024} KiB")
        try:
            value = json.loads(self.rfile.read(size))
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise ValueError("Invalid JSON request") from exc
        if not isinstance(value, dict):
            raise ValueError("JSON request must be an object")
        return value

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(200, {"status": "ok"})
            return
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if self.server.auth is not None and path == "/auth/login":
            try:
                url, flow = self.server.auth.begin()
                self._redirect(url, cookie=set_cookie(FLOW_COOKIE, flow, 300))
            except Exception:
                self._error(503, "Sign-in is unavailable")
            return
        if self.server.auth is not None and path == "/auth/callback":
            query = parse_qs(urlsplit(self.path).query)
            try:
                session = self.server.auth.complete(
                    flow=cookie_value(self.headers.get("Cookie", ""), FLOW_COOKIE),
                    state=query.get("state", [None])[0], code=query.get("code", [None])[0])
                self._redirect("/", cookie=set_cookie(SESSION_COOKIE, session, SESSION_SECONDS))
            except Exception:
                self._error(401, "Sign-in did not complete")
            return
        if path == "/" and self._role() is None:
            self._redirect("/auth/login")
            return
        if not self._require_role():
            return
        if path == "/":
            html = STATIC_HTML.read_text(encoding="utf-8").replace("__APP_NAME__", APP_NAME)
            self._response(200, html.encode(), "text/html; charset=utf-8")
        elif path == "/api/session":
            session = {"role": self._role(), "oidc": self.server.auth is not None}
            if self._desktop_owner() is not None:
                session["desktop"] = self.server.desktop_url
            if self.server.manyfold is not None:
                session["manyfold"] = True
            if self.server.printbuddy is not None:
                session["printbuddy"] = True
            self._json(200, session)
        elif re.fullmatch(r"/api/desktop-sessions/[0-9a-f]{32}", path):
            owner = self._desktop_owner()
            if owner is None:
                self._error(403, "Desktop editing is unavailable for this account")
                return
            try:
                self._json(200, self.server.desktop.status(path.rsplit("/", 1)[1], owner))
            except FileNotFoundError:
                self._error(404, "Desktop edit session not found")
        elif path == "/api/profiles":
            self._json(200, [{"id": p["id"], "name": p["name"]}
                             for p in self.server.store.profile_settings.list()["profiles"]])
        elif path == "/api/settings/profiles":
            if self._require_role(maker=True):
                self._json(200, self.server.store.profile_settings.list())
        elif path == "/api/settings/presets":
            if not self._require_role(maker=True):
                return
            try:
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                if params and (set(params) != {"machine"} or len(params["machine"]) != 1):
                    raise ValueError("Choose one machine preset")
                result = (self.server.store.profile_settings.choices(params["machine"][0])
                          if params else self.server.store.profile_settings.machines())
                self._json(200, result)
            except ValueError as exc:
                self._error(400, str(exc))
        elif path == "/api/jobs":
            self._json(200, self.server.store.list())
        elif path == "/api/settings/cad":
            self._json(200, {"backend": self.server.store.cad.selected(),
                             "hosted_configured": bool(os.environ.get("STUDIO_CAD_MCP_URL"))})
        elif path == "/api/assistant":
            status = configure_status()
            try:
                self.server.store.cad.worker().check_ready()
                worker_ready = True
            except CadWorkerError as exc:
                worker_ready = False
                status["message"] = str(exc)
            if worker_ready and not status["configured"]:
                status["message"] = "Provider API key needed"
            status["configured"] = bool(status["configured"] and worker_ready)
            status["cad_worker_configured"] = worker_ready
            self._json(200, status)
        elif path == "/api/projects":
            self._json(200, self.server.projects.list())
        elif re.fullmatch(r"/api/projects/[0-9a-f]{32}", path):
            try:
                self._json(200, self.server.projects.get(path.rsplit("/", 1)[-1]))
            except FileNotFoundError:
                self._error(404, "Project not found")
        elif re.fullmatch(r"/api/projects/[0-9a-f]{32}/runs/latest", path):
            try:
                self._json(200, self.server.projects.latest_run(path.split("/")[3]))
            except FileNotFoundError:
                self._error(404, "Project not found")
        elif re.fullmatch(r"/api/projects/[0-9a-f]{32}/runs/[0-9a-f]{32}", path):
            parts = path.split("/")
            try:
                self._json(200, self.server.projects.run(parts[3], parts[5]))
            except FileNotFoundError:
                self._error(404, "Run not found")
        elif re.fullmatch(r"/api/projects/[0-9a-f]{32}/revisions/[0-9a-f]{32}/model", path):
            parts = path.split("/")
            try:
                content = self.server.projects.model_bytes(parts[3], parts[5])
            except FileNotFoundError:
                self._error(404, "Revision not found")
                return
            except ValueError as exc:
                self._error(409, str(exc))
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{parts[5]}.FCStd"')
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(content)
        elif re.fullmatch(r"/api/projects/[0-9a-f]{32}/revisions/[0-9a-f]{32}/visual-review", path):
            parts = path.split("/")
            try:
                content = self.server.projects.visual_review_bytes(parts[3], parts[5])
            except FileNotFoundError:
                self._error(404, "Visual review not found")
                return
            except ValueError as exc:
                self._error(409, str(exc))
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(content)
        else:
            match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})(/gcode)?", path)
            if match is None:
                self._error(404, "Page not found")
                return
            try:
                job = self.server.store.get(match.group(1))
                if match.group(2):
                    if job["status"] != "ready":
                        self._error(409, "The slice is not ready")
                        return
                    content = (self.server.store.job_path(match.group(1)) / "output.gcode").read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{match.group(1)}.gcode"')
                    self.send_header("Content-Length", str(len(content)))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(content)
                else:
                    self._json(200, job)
            except FileNotFoundError:
                self._error(404, "Job not found")

    def _save_manyfold(self, project_id: str, revision_id: str) -> dict:
        revision, source = self.server.projects.revision(project_id, revision_id)
        receipt = source.with_name("manyfold.json")
        with source.with_name("manyfold.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("This revision is already being saved.") from None
            if receipt.exists():
                previous = json.loads(receipt.read_text(encoding="utf-8"))
                if previous.get("url"):
                    return previous
                raise ValueError("Manyfold may already have this revision. Check the library before retrying.")
            content = self.server.projects.model_bytes(project_id, revision_id)
            with tempfile.TemporaryDirectory(prefix="manyfold-") as temporary:
                folder = Path(temporary)
                document = folder / "model.FCStd"
                mesh = folder / "model.stl"
                document.write_bytes(content)
                inspected_mesh = self.server.projects.mesh_bytes(project_id, revision_id)
                if inspected_mesh is None:
                    export_stl(document, mesh, self.server.store.freecad)
                else:
                    mesh.write_bytes(inspected_mesh)
                name = f"Enmesh model {revision['id'][:12]}"
                url = self.server.manyfold.save(name, [document, mesh],
                                                lambda: _write_json(receipt, {"pending": True}))
            result = {"url": url}
            _write_json(receipt, result)
            return result

    def _save_printbuddy(self, identifier: str) -> dict:
        job = self.server.store.get(identifier)
        if job["status"] != "ready":
            raise ValueError("The slice is not ready for Printbuddy.")
        path = self.server.store.job_path(identifier)
        artifact = path / "output.gcode"
        receipt = path / "printbuddy.json"
        expected = job.get("review", {}).get("artifact", {})
        with (path / "printbuddy.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("This slice is already being saved to Printbuddy.") from None
            content = artifact.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            if digest != expected.get("sha256") or len(content) != expected.get("size"):
                raise ValueError("The G-code no longer matches its review.")
            pending = receipt.exists()
            if pending:
                saved = json.loads(receipt.read_text(encoding="utf-8"))
                if saved.get("origin") != self.server.printbuddy.origin or saved.get("sha256") != digest:
                    raise ValueError("The Printbuddy destination or reviewed G-code changed.")
                if saved.get("id"):
                    result = self.server.printbuddy.verify(saved["id"], digest, len(content))
                    _write_json(receipt, {**result, "origin": self.server.printbuddy.origin,
                                          "sha256": digest})
                    return result
            source_stem = Path(job.get("source_name", "model.FCStd")).stem
            safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "-", source_stem).strip("-_")[:48] or "model"
            filename = f"enmesh-{safe_stem}-{identifier}.gcode"
            result = self.server.printbuddy.save(
                filename, content, digest,
                lambda: _write_json(receipt, {"origin": self.server.printbuddy.origin,
                                              "sha256": digest, "pending": True}),
                lambda file_id: _write_json(receipt, {"origin": self.server.printbuddy.origin,
                                                     "sha256": digest, "id": file_id, "pending": True}),
                lambda: receipt.unlink(missing_ok=True),
                reconcile_only=pending,
            )
            _write_json(receipt, {**result, "origin": self.server.printbuddy.origin, "sha256": digest})
            return result

    def do_POST(self) -> None:
        self.connection.settimeout(20)
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if path == "/auth/logout" and self.server.auth is not None:
            self.server.auth.logout(cookie_value(self.headers.get("Cookie", ""), SESSION_COOKIE))
            self._response(200, b'{"ok": true}', "application/json; charset=utf-8",
                           cookie=set_cookie(SESSION_COOKIE, "", 0))
            return
        if not self._require_role(maker=True):
            return
        if re.fullmatch(r"/api/projects/[0-9a-f]{32}/revisions/[0-9a-f]{32}/desktop", path):
            owner = self._desktop_owner()
            if owner is None:
                self._error(403, "Desktop editing is unavailable for this account")
                return
            try:
                if self._json_body():
                    raise ValueError("Open the revision with an empty JSON object")
                _, _, _, project, _, revision, _ = path.split("/")
                self._json(201, self.server.desktop.open(project, revision, owner))
            except FileNotFoundError:
                self._error(404, "Project or revision not found")
            except (ProjectBusyError, ProjectRequestConflictError) as exc:
                self._error(409, str(exc))
            except (OSError, ProjectUnavailableError):
                self._error(503, "FreeCAD desktop is unavailable")
            except ValueError as exc:
                self._error(400, str(exc))
            return
        if path == "/api/settings/cad":
            try:
                data = self._json_body()
                if set(data) != {"backend"}:
                    raise ValueError("Select a CAD backend.")
                self.server.store.cad.select(data["backend"])
                self._json(200, {"backend": data["backend"]})
            except ValueError as exc:
                self._error(400, str(exc))
            except CadWorkerError as exc:
                self._error(422, str(exc))
        elif path == "/api/settings/profiles":
            try:
                self._json(201, self.server.store.profile_settings.save(self._json_body(max_bytes=512 * 1024)))
            except ValueError as exc:
                self._error(400, str(exc))
            except OSError:
                self._error(503, "The profile could not be saved")
        elif path == "/api/settings/profiles/default":
            try:
                request = self._json_body()
                if set(request) != {"id"} or not isinstance(request["id"], str):
                    raise ValueError("Choose a profile ID")
                self._json(200, self.server.store.profile_settings.set_default(request["id"]))
            except ValueError as exc:
                self._error(400, str(exc))
            except OSError:
                self._error(503, "The default profile could not be saved")
        elif path == "/api/projects":
            try:
                request = self._json_body()
                if request:
                    raise ValueError("Create a project with an empty JSON object")
                self._json(201, self.server.projects.create())
            except ValueError as exc:
                self._error(400, str(exc))
        elif re.fullmatch(r"/api/projects/[0-9a-f]{32}/messages", path):
            identifier = path.split("/")[3]
            try:
                request = self._json_body()
                if set(request) != {"message", "revision_id"}:
                    raise ValueError("Provide message and revision_id")
                self._json(200, self.server.projects.add_message(identifier, request["message"], request["revision_id"]))
            except FileNotFoundError:
                self._error(404, "Project not found")
            except ProjectBusyError as exc:
                self._error(409, str(exc))
            except ProjectUnavailableError as exc:
                self._error(503, str(exc))
            except ValueError as exc:
                self._error(400, str(exc))
            except AdviserError as exc:
                self._error(502, str(exc))
            except Exception:
                self._error(502, "The assistant is unavailable. Please retry this message.")
        elif re.fullmatch(r"/api/projects/[0-9a-f]{32}/revisions/[0-9a-f]{32}/manyfold", path):
            if self.server.manyfold is None:
                self._error(404, "Manyfold is not configured")
                return
            parts = path.split("/")
            try:
                if self._json_body():
                    raise ValueError("Save a revision with an empty JSON object")
                self._json(200, self._save_manyfold(parts[3], parts[5]))
            except FileNotFoundError:
                self._error(404, "Revision not found")
            except ValueError as exc:
                self._error(409, str(exc))
            except ManyfoldError as exc:
                self._error(502, str(exc))
            except PipelineError:
                self._error(422, "FreeCAD could not export this revision for Manyfold.")
        elif re.fullmatch(r"/api/jobs/[0-9a-f]{32}/printbuddy", path):
            if self.server.printbuddy is None:
                self._error(404, "Printbuddy is not configured")
                return
            try:
                if self._json_body():
                    raise ValueError("Save a slice with an empty JSON object")
                self._json(200, self._save_printbuddy(path.split("/")[3]))
            except FileNotFoundError:
                self._error(404, "Job or G-code not found")
            except ValueError as exc:
                self._error(409, str(exc))
            except PrintbuddyPending as exc:
                self._error(409, str(exc))
            except PrintbuddyError as exc:
                self._error(502, str(exc))
        elif re.fullmatch(r"/api/projects/[0-9a-f]{32}/runs", path):
            identifier = path.split("/")[3]
            try:
                request = self._json_body()
                if set(request) != {"request_id", "message", "revision_id"}:
                    raise ValueError("Provide request_id, message and revision_id")
                run = self.server.projects.start_run(identifier, request["message"], request["revision_id"], request["request_id"])
                self._json(202, run)
            except FileNotFoundError:
                self._error(404, "Project not found")
            except ProjectBusyError as exc:
                self._error(409, str(exc))
            except ProjectRequestConflictError as exc:
                self._error(409, str(exc))
            except ProjectUnavailableError as exc:
                self._error(503, str(exc))
            except ValueError as exc:
                self._error(400, str(exc))
        elif re.fullmatch(r"/api/projects/[0-9a-f]{32}/revisions/[0-9a-f]{32}/slice", path):
            parts = path.split("/")
            try:
                request = self._json_body()
                if set(request) != {"profile_id"} or not isinstance(request["profile_id"], str):
                    raise ValueError("Provide a profile_id")
                content = self.server.projects.model_bytes(parts[3], parts[5])
                mesh = self.server.projects.mesh_bytes(parts[3], parts[5])
                job = self.server.store.create("model.FCStd", content, request["profile_id"],
                                               source_revision={"project_id": parts[3], "revision_id": parts[5]},
                                               mesh_bytes=mesh)
                self._json(202, job)
            except FileNotFoundError:
                self._error(404, "Revision not found")
            except ValueError as exc:
                self._error(400, str(exc))
        elif path == "/api/models/preview":
            if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/octet-stream":
                self._error(415, "Use a FreeCAD file upload")
                return
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                size = 0
            name = unquote(self.headers.get("X-File-Name", ""))
            if size <= 0 or size > MAX_UPLOAD_BYTES:
                self._error(413, "Upload is empty or exceeds 32 MiB")
                return
            if not name.lower().endswith(".fcstd") or "/" in name or "\\" in name:
                self._error(400, "Choose a FreeCAD .FCStd file")
                return
            if not self.server.preview_slot.acquire(blocking=False):
                self._error(503, "FreeCAD is preparing another preview. Try again shortly.")
                return
            try:
                with tempfile.TemporaryDirectory(prefix="enmesh-preview-") as temporary:
                    model = Path(temporary) / "model.FCStd"
                    content = self.rfile.read(size)
                    if len(content) != size:
                        self._error(400, "The model upload was incomplete.")
                        return
                    model.write_bytes(content)
                    report = self.server.store.cad.worker().inspect(model)
                    self._json(200, {**report, "source_sha256": hashlib.sha256(content).hexdigest()})
            except CadWorkerError as exc:
                self._error(422, str(exc))
            except (OSError, ValueError):
                self._error(422, "FreeCAD could not read or measure this document.")
            finally:
                self.server.preview_slot.release()
        elif path == "/api/jobs":
            if self.headers.get("Content-Type") != "application/octet-stream":
                self._error(415, "Use a FreeCAD file upload")
                return
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self._error(411, "Upload length is required")
                return
            if size <= 0 or size > MAX_UPLOAD_BYTES:
                self._error(413, "Upload is empty or exceeds 32 MiB")
                return
            name = unquote(self.headers.get("X-File-Name", ""))
            profile_id = self.headers.get("X-Profile-Id", "")
            try:
                job = self.server.store.create(name, self.rfile.read(size), profile_id)
            except ValueError as exc:
                self._error(400, str(exc))
                return
            self._json(202, job)
        else:
            match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/retry", path)
            if match is None:
                self._error(404, "Page not found")
                return
            try:
                self._json(202, self.server.store.retry(match.group(1)))
            except FileNotFoundError:
                self._error(404, "Job not found")
            except ValueError as exc:
                self._error(409, str(exc))


def serve(profiles_path: Path | None, data_dir: Path, freecad: str, orca: str, port: int = 8765, *,
          listen="127.0.0.1", public_origin=None, trusted_proxy=None,
          catalog_root: Path | None = None, catalog_version: str = "") -> None:
    if port < 0 or port > 65535:
        raise ValueError("Port must be between 0 and 65535")
    profiles = _load_profiles(profiles_path) if profiles_path is not None else {}
    store = JobStore(data_dir, profiles, freecad, orca, catalog_root, catalog_version)
    server = LocalServer((listen, port), store, public_origin=public_origin, trusted_proxy=trusted_proxy)
    print(f"{APP_NAME} listening on http://{listen}:{server.server_port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()
