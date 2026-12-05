"""Integration checks for local upload, job persistence and origin checks."""

import hashlib
import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from workbench.web import JobStore, LocalHandler, LocalServer, _load_profiles


class WebMilestoneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.profile_files = {}
        for name in ("machine", "process", "filament"):
            path = self.root / f"{name}.json"
            path.write_text('{"name":"example"}', encoding="utf-8")
            self.profile_files[name] = str(path)
        self.profile_path = self.root / "profiles.json"
        profile = {"id": "example", "name": "Example printer", **self.profile_files}
        self.profile_path.write_text(json.dumps([profile]), encoding="utf-8")
        worker_patch = patch("workbench.cad_worker.CadWorker.from_env")
        self.worker = worker_patch.start().return_value
        self.addCleanup(worker_patch.stop)
        self.worker.export_mesh.side_effect = lambda source, mesh: mesh.write_bytes(b"inspected STL")
        self.store = JobStore(self.root / "jobs", _load_profiles(self.profile_path), "freecad", "orca")
        self.server = LocalServer(("127.0.0.1", 0), self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.store.close)

    def request(self, method, path, *, body=None, headers=None):
        headers = headers or {}
        headers.setdefault("Host", f"127.0.0.1:{self.server.server_port}")
        if method == "POST":
            headers.setdefault("Origin", f"http://127.0.0.1:{self.server.server_port}")
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request(method, path, body=body, headers=headers)
        result = connection.getresponse()
        payload = result.read()
        status = result.status
        connection.close()
        if result.getheader("Content-Type", "").startswith("application/json"):
            return status, json.loads(payload)
        return status, payload

    def wait_for_status(self, identifier, status):
        for _ in range(100):
            _, job = self.request("GET", f"/api/jobs/{identifier}")
            if job["status"] == status:
                return job
            time.sleep(0.01)
        self.fail(f"Job did not reach {status}")

    def test_import_preview_requires_maker_and_returns_measured_mesh(self):
        report = {"source_sha256": hashlib.sha256(b"cad").hexdigest(), "measurements": {"width_mm": 36},
                  "preview": {"points": [[0, 0, 0]], "faces": []}}
        with patch.object(self.worker, "inspect", return_value=report) as inspect:
            status, result = self.request("POST", "/api/models/preview", body=b"cad",
                                          headers={"Content-Type": "application/octet-stream",
                                                   "X-File-Name": "cup.FCStd"})
        self.assertEqual((status, result), (200, report))
        inspect.assert_called_once()
        status, _ = self.request("POST", "/api/models/preview", body=b"cad",
                                 headers={"Content-Type": "application/octet-stream",
                                          "X-File-Name": "../cup.FCStd"})
        self.assertEqual(status, 400)

    def test_upload_review_download_and_profile_snapshot(self):
        def fake_run(job_dir, source, profile, *, freecad, orca, inspected_mesh, expected_mesh_sha256):
            self.assertEqual(source.read_bytes(), b"model")
            self.assertEqual(Path(profile["machine"]).read_text(), '{"name":"example"}')
            (job_dir / "output.gcode").write_text("G1 X1\nT0\n", encoding="utf-8")
            return {
                "status": "review_ready",
                "source": {"sha256": "source-digest"},
                "artifact": {"size": 9, "sha256": "output-digest"},
                "review": {"tools": [{"tool": 0, "first_line": 2}], "temperatures": [], "findings": []},
            }
        with patch("workbench.web.run_job", side_effect=fake_run):
            status, submitted = self.request("POST", "/api/jobs", body=b"model", headers={
                "Content-Type": "application/octet-stream", "X-File-Name": "example.FCStd", "X-Profile-Id": "example",
            })
            self.assertEqual(status, 202)
            job = self.wait_for_status(submitted["id"], "ready")
        self.assertEqual(job["source_name"], "example.FCStd")
        self.assertEqual(job["review"]["review"]["tools"][0]["tool"], 0)
        self.assertEqual(self.request("GET", f"/api/jobs/{job['id']}/gcode"), (200, b"G1 X1\nT0\n"))
        self.assertEqual((self.root / "jobs" / job["id"] / "profile.json").is_file(), True)
        self.assertEqual(self.request("GET", "/api/jobs")[1][0]["id"], job["id"])

    def test_manyfold_save_reuses_revision_receipt(self):
        project_id, revision_id = "a" * 32, "b" * 32
        source = self.root / "model.FCStd"
        source.write_bytes(b"editable")
        self.server.projects = Mock()
        self.server.projects.revision.return_value = ({"id": revision_id}, source)
        self.server.projects.model_bytes.return_value = b"editable"
        self.server.projects.mesh_bytes.return_value = b"mesh"
        url = "https://models.example.test/models/result"

        def publish(name, files, mark_pending):
            self.assertEqual([item.read_bytes() for item in files], [b"editable", b"mesh"])
            mark_pending()
            self.assertTrue(json.loads(source.with_name("manyfold.json").read_text())["pending"])
            return url

        self.server.manyfold = Mock()
        self.server.manyfold.save.side_effect = publish
        route = f"/api/projects/{project_id}/revisions/{revision_id}/manyfold"
        with patch("workbench.web.export_stl", side_effect=AssertionError("Use the inspected mesh")):
            for _ in range(2):
                self.assertEqual(self.request("POST", route, body=b"{}", headers={"Content-Type": "application/json"}),
                                 (200, {"url": url}))
        self.server.manyfold.save.assert_called_once()

    def test_printbuddy_save_requires_maker_and_keeps_verified_receipt(self):
        identifier = "a" * 32
        folder = self.store.data_dir / identifier
        folder.mkdir()
        content = b"; G-code\nG1 X1\n"
        digest = hashlib.sha256(content).hexdigest()
        (folder / "output.gcode").write_bytes(content)
        (folder / "job.json").write_text(json.dumps({"id": identifier, "status": "ready", "source_name": "Fit coupon.FCStd",
            "review": {"artifact": {"size": len(content), "sha256": digest}}}))
        origin = "http://127.0.0.1:18080"
        result = {"id": 42, "url": origin + "/gcode-viewer?library_file=42"}
        self.store.printbuddy_origin = origin
        self.store.printbuddy_public_origin = origin
        self.server.printbuddy = Mock(origin=origin)
        def save(filename, data, sha, mark_pending, mark_uploaded, mark_rejected, *, reconcile_only):
            self.assertEqual((filename, data, sha), (f"enmesh-Fit-coupon-{identifier}.gcode", content, digest))
            self.assertFalse(reconcile_only)
            mark_pending()
            mark_uploaded(42)
            return result
        self.server.printbuddy.save.side_effect = save
        self.server.printbuddy.verify.return_value = result
        self.server.auth = Mock()
        self.server.auth.role.side_effect = lambda value: {"viewer": "viewer", "maker": "maker"}.get(value)
        route = f"/api/jobs/{identifier}/printbuddy"
        data = {"Content-Type": "application/json"}
        self.assertEqual(self.request("POST", route, body=b"{}", headers=data)[0], 401)
        viewer = {**data, "Cookie": "__Host-enmesh-session=viewer"}
        self.assertEqual(self.request("POST", route, body=b"{}", headers=viewer)[0], 403)
        maker = {**data, "Cookie": "__Host-enmesh-session=maker"}
        self.assertEqual(self.request("GET", "/api/session", headers=maker)[1]["printbuddy"], True)
        self.assertEqual(self.request("POST", route, body=b"{}", headers=maker), (200, result))
        self.assertEqual(self.request("GET", f"/api/jobs/{identifier}", headers=maker)[1]["printbuddy"], result)
        self.assertEqual(self.request("POST", route, body=b"{}", headers=maker), (200, result))
        self.server.printbuddy.save.assert_called_once()
        self.server.printbuddy.verify.assert_called_once_with(42, digest, len(content))
        (folder / "output.gcode").write_bytes(b"changed")
        self.assertEqual(self.request("POST", route, body=b"{}", headers=maker)[0], 409)

    def test_printbuddy_pending_id_is_verified_before_it_appears_in_job(self):
        identifier = "c" * 32
        folder = self.store.data_dir / identifier
        folder.mkdir()
        content = b"G1 X1\n"
        digest = hashlib.sha256(content).hexdigest()
        (folder / "output.gcode").write_bytes(content)
        (folder / "job.json").write_text(json.dumps({"id": identifier, "status": "ready",
            "review": {"artifact": {"size": len(content), "sha256": digest}}}))
        origin = "http://127.0.0.1:18080"
        self.store.printbuddy_origin = origin
        self.store.printbuddy_public_origin = origin
        (folder / "printbuddy.json").write_text(json.dumps({"origin": origin, "sha256": digest,
            "id": 19, "pending": True}))
        self.server.printbuddy = Mock(origin=origin)
        result = {"id": 19, "url": origin + "/gcode-viewer?library_file=19"}
        self.server.printbuddy.verify.return_value = result
        self.assertNotIn("printbuddy", self.request("GET", f"/api/jobs/{identifier}")[1])
        self.assertEqual(self.request("POST", f"/api/jobs/{identifier}/printbuddy", body=b"{}",
                                      headers={"Content-Type": "application/json"}), (200, result))
        self.assertEqual(self.request("GET", f"/api/jobs/{identifier}")[1]["printbuddy"], result)
        self.server.printbuddy.save.assert_not_called()

    def test_printbuddy_save_rejects_pending_job(self):
        identifier = "b" * 32
        folder = self.store.data_dir / identifier
        folder.mkdir()
        (folder / "job.json").write_text(json.dumps({"id": identifier, "status": "processing"}))
        self.server.printbuddy = Mock(origin="http://127.0.0.1:18080")
        self.assertEqual(self.request("POST", f"/api/jobs/{identifier}/printbuddy", body=b"{}",
                                      headers={"Content-Type": "application/json"})[0], 409)
        self.server.printbuddy.save.assert_not_called()

    def test_failed_job_can_retry_with_original_profile(self):
        attempts = [RuntimeError("temporary failure"), {"status": "review_ready", "review": {}}]
        def fake_run(job_dir, source, profile, *, freecad, orca, inspected_mesh, expected_mesh_sha256):
            outcome = attempts.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            self.assertEqual(Path(profile["machine"]).read_text(), '{"name":"example"}')
            (job_dir / "output.gcode").write_text("T0\n", encoding="utf-8")
            return outcome
        with patch("workbench.web.run_job", side_effect=fake_run):
            status, submitted = self.request("POST", "/api/jobs", body=b"model", headers={
                "Content-Type": "application/octet-stream", "X-File-Name": "example.FCStd", "X-Profile-Id": "example",
            })
            self.assertEqual(status, 202)
            self.wait_for_status(submitted["id"], "failed")
            Path(self.profile_files["machine"]).write_text('{"name":"changed"}', encoding="utf-8")
            self.assertEqual(self.request("POST", f"/api/jobs/{submitted['id']}/retry")[0], 202)
            self.wait_for_status(submitted["id"], "ready")
        self.assertEqual(self.request("POST", f"/api/jobs/{submitted['id']}/retry")[0], 409)

    def test_second_server_cannot_recover_an_active_job_directory(self):
        with self.assertRaisesRegex(RuntimeError, "already in use"):
            JobStore(self.root / "jobs", _load_profiles(self.profile_path), "freecad", "orca")

    def test_restart_recovers_published_slice_and_retries_partial_slice(self):
        import hashlib
        completed = self.root / "jobs" / ("a" * 32)
        completed.mkdir()
        output = b"T0\n"
        (completed / "output.gcode").write_bytes(output)
        review = {"artifact": {"sha256": hashlib.sha256(output).hexdigest()}, "review": {"tools": []}}
        (completed / "review.json").write_text(json.dumps(review))
        (completed / "job.json").write_text(json.dumps({"id": "a" * 32, "status": "processing", "created_at": "2026-01-01"}))
        partial = self.root / "jobs" / ("b" * 32)
        partial.mkdir()
        (partial / "output.gcode").write_bytes(b"partial")
        (partial / "source.FCStd").write_bytes(b"model")
        (partial / "profile.json").write_text(json.dumps({"id": "example", "name": "Example printer", **self.profile_files}))
        (partial / "job.json").write_text(json.dumps({"id": "b" * 32, "status": "processing", "created_at": "2026-01-01"}))
        corrupt = self.root / "jobs" / ("c" * 32)
        corrupt.mkdir()
        (corrupt / "output.gcode").write_bytes(b"partial")
        (corrupt / "review.json").write_text("{broken")
        (corrupt / "job.json").write_text(json.dumps({"id": "c" * 32, "status": "processing", "created_at": "2026-01-01"}))
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        recovered = JobStore(self.root / "jobs", _load_profiles(self.profile_path), "freecad", "orca")
        try:
            self.assertEqual(recovered.get("a" * 32)["status"], "ready")
            self.assertEqual(recovered.get("b" * 32)["status"], "interrupted")
            self.assertEqual(recovered.get("c" * 32)["status"], "interrupted")
            def repaired(job_dir, source, profile, **kwargs):
                (job_dir / "output.gcode").write_bytes(b"new")
                return {"review": {}}
            with patch("workbench.web.run_job", side_effect=repaired):
                recovered.retry("b" * 32)
                recovered.executor.shutdown(wait=True)
            self.assertEqual(recovered.get("b" * 32)["status"], "ready")
            self.assertEqual((partial / "output.gcode").read_bytes(), b"new")
        finally:
            recovered.close()

    def test_desktop_sessions_require_the_enrolled_maker(self):
        project, revision, edit = "1" * 32, "2" * 32, "3" * 32
        open_url = f"/api/projects/{project}/revisions/{revision}/desktop"
        status_url = f"/api/desktop-sessions/{edit}"
        self.server.desktop = Mock()
        self.server.desktop.open.return_value = {"id": edit}
        self.server.desktop.status.return_value = {"id": edit, "state": "open"}
        self.server.desktop_url = "https://cad.example"
        self.server.desktop_subject = "enrolled"
        self.server.auth = Mock()
        for role, subject, denied in ((None, None, 401), ("viewer", "enrolled", 403),
                                      ("maker", "other", 403)):
            self.server.auth.role.return_value = role
            self.server.auth.subject.return_value = subject
            self.assertEqual(self.request("POST", open_url, body=b"{}",
                                         headers={"Content-Type": "application/json"})[0], denied)
            self.assertEqual(self.request("GET", status_url)[0], denied)
            self.assertNotIn("desktop", self.request("GET", "/api/session")[1])
        self.server.desktop.open.assert_not_called()
        self.server.auth.role.return_value = "maker"
        self.server.auth.subject.return_value = "enrolled"
        self.assertEqual(self.request("GET", "/api/session")[1]["desktop"], "https://cad.example")
        self.assertEqual(self.request("POST", open_url, body=b"{}",
                                     headers={"Content-Type": "application/json"})[0], 201)
        self.server.desktop.open.assert_called_once_with(project, revision, "enrolled")
        self.assertEqual(self.request("GET", status_url)[1]["state"], "open")
        self.server.desktop.status.assert_called_once_with(edit, "enrolled")

    def test_proxy_requires_matching_peer_host_and_origin(self):
        self.server.public_origin = "https://studio.example"
        headers = {"Host": "studio.example", "Origin": "https://studio.example", "Content-Type": "application/json"}
        self.server.trusted_proxy = "192.0.2.1"
        self.assertEqual(self.request("GET", "/api/projects", headers=headers)[0], 403)
        self.server.trusted_proxy = "127.0.0.1"
        self.assertEqual(self.request("POST", "/api/projects", body=b"{}", headers=headers)[0], 201)
        self.assertEqual(self.request("POST", "/api/projects", body=b"{}", headers={**headers, "Origin": "https://other.example"})[0], 403)

    def test_origin_host_and_upload_limits(self):
        self.assertEqual(self.request("GET", "/api/profiles")[0], 200)
        self.assertEqual(self.request("GET", "/", headers={"Host": "external.example"})[0], 403)
        common = {"Content-Type": "application/octet-stream", "X-File-Name": "example.FCStd", "X-Profile-Id": "example"}
        self.assertEqual(self.request("POST", "/api/jobs", body=b"model", headers={**common, "Origin": "https://external.example"})[0], 403)
        self.assertEqual(self.request("POST", "/api/jobs", body=b"model", headers={**common, "X-File-Name": "../example.FCStd"})[0], 400)
        self.assertEqual(self.request("POST", "/api/jobs", body=b"model", headers={**common, "X-Profile-Id": "unknown"})[0], 400)

    def test_oidc_session_enforces_viewer_and_maker_roles(self):
        class Auth:
            def __init__(self):
                self.logged_out = []

            def role(self, session):
                return {"viewer": "viewer", "maker": "maker"}.get(session)

            def logout(self, session):
                self.logged_out.append(session)

        auth = Auth()
        self.server.auth = auth
        headers = {"Cookie": "__Host-enmesh-session=viewer"}
        self.assertEqual(self.request("GET", "/api/session")[0], 401)
        self.assertEqual(self.request("GET", "/api/profiles")[0], 401)
        self.assertEqual(self.request("GET", "/api/jobs")[0], 401)
        self.assertEqual(self.request("GET", "/api/projects")[0], 401)
        self.assertEqual(self.request("GET", "/api/assistant")[0], 401)
        self.assertEqual(self.request("GET", "/api/session", headers=headers),
                         (200, {"role": "viewer", "oidc": True}))
        self.assertEqual(self.request("GET", "/api/profiles", headers=headers)[0], 200)
        self.assertEqual(self.request("POST", "/api/projects", body=b"{}", headers={**headers, "Content-Type": "application/json"})[0], 403)
        maker = {"Cookie": "__Host-enmesh-session=maker", "Content-Type": "application/json"}
        self.assertEqual(self.request("POST", "/api/projects", body=b"{}", headers=maker)[0], 201)
        project_id = self.server.projects.create()["id"]
        runs = f"/api/projects/{project_id}/runs"
        self.assertEqual(self.request("GET", runs + "/latest")[0], 401)
        self.assertEqual(self.request("GET", runs + "/latest", headers=headers), (200, None))
        self.assertEqual(self.request("POST", runs, headers=headers, body=b"{}")[0], 403)
        self.assertEqual(self.request("POST", runs, headers=maker,
                         body=json.dumps({"request_id": "qa", "revision_id": None, "message": "A part"}).encode())[0], 503)
        self.assertEqual(self.request("POST", "/auth/logout", headers=maker), (200, {"ok": True}))
        self.assertEqual(auth.logged_out, ["maker"])

    def test_access_log_removes_callback_query(self):
        handler = object.__new__(LocalHandler)
        handler.command = "GET"
        handler.path = "/auth/callback?code=private-code&state=private-state"
        handler.log_message = Mock()
        handler.log_request(302)
        logged = str(handler.log_message.call_args)
        self.assertIn("/auth/callback", logged)
        self.assertNotIn("private-code", logged)
        self.assertNotIn("private-state", logged)


if __name__ == "__main__":
    unittest.main()
