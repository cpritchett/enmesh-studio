"""Project history, revision isolation, and slicing API checks."""

import base64
import hashlib
import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench.projects import ProjectStore
from workbench.web import JobStore, LocalServer, _load_profiles


class ProjectApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        files = {}
        for name in ("machine", "process", "filament"):
            file = self.root / f"{name}.json"
            file.write_text('{"name":"example"}')
            files[name] = str(file)
        profiles = self.root / "profiles.json"
        profiles.write_text(json.dumps([{"id": "example", "name": "Example", **files}]))
        self.store = JobStore(self.root / "jobs", _load_profiles(profiles), "freecad", "orca")
        self.server = LocalServer(("127.0.0.1", 0), self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.store.close)

    def request(self, method, path, payload=None, *, origin=True, content_type="application/json"):
        headers = {"Host": f"127.0.0.1:{self.server.server_port}"}
        if method == "POST":
            if origin:
                headers["Origin"] = f"http://127.0.0.1:{self.server.server_port}"
            headers["Content-Type"] = content_type
        body = json.dumps(payload).encode() if payload is not None else None
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        content = response.read()
        status = response.status
        conn.close()
        return status, json.loads(content) if response.getheader("Content-Type", "").startswith("application/json") else content

    def test_conversation_revisions_failure_and_slice_binding(self):
        def design(*, message, history, parent_model, parent_context, output, worker, progress):
            if message == "Need dimensions":
                return {"state": "needs_input", "message": "What size?"}
            if message == "Bad edit":
                return {"state": "failed", "message": "Width must be positive"}
            width = 20 if parent_model is None else 30
            (output / "model.FCStd").write_bytes(b"FCStd " + str(width).encode())
            (output / "model.stl").write_bytes(b"solid test\nendsolid test\n")
            program = f"make({width})"
            return {"state": "ready", "message": "Preview ready.", "program": program,
                    "program_sha256": hashlib.sha256(program.encode()).hexdigest(),
                    "report": {"measurements": {"width_mm": width}, "features": [{"name": "Box", "width": width}],
                               "preview": {"points": [], "faces": []}, "checks": []}}

        self.server.projects._design_fn = design
        self.server.projects._worker = object()
        status, project = self.request("POST", "/api/projects", {})
        self.assertEqual(status, 201)
        pid = project["id"]
        self.assertEqual(len(pid), 32)
        status, project = self.request("POST", f"/api/projects/{pid}/messages", {"message": "Need dimensions", "revision_id": None})
        self.assertEqual(status, 200)
        self.assertEqual(project["messages"][-1]["content"], "What size?")
        self.assertEqual(project["revisions"], [])
        status, project = self.request("POST", f"/api/projects/{pid}/messages", {"message": "Make a part", "revision_id": None})
        self.assertEqual(status, 200)
        first = project["revisions"][0]
        self.assertIsNone(first["parent_id"])
        self.assertEqual(first["source_sha256"], hashlib.sha256(b"FCStd 20").hexdigest())
        status, project = self.request("POST", f"/api/projects/{pid}/messages", {"message": "Bad edit", "revision_id": first["id"]})
        self.assertEqual(status, 502)
        self.assertEqual(len(self.request("GET", f"/api/projects/{pid}")[1]["revisions"]), 1)
        self.assertIn("Width must be positive", self.request("GET", f"/api/projects/{pid}/runs/latest")[1]["message"])
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/revisions/{first['id']}/model"), (200, b"FCStd 20"))
        status, project = self.request("POST", f"/api/projects/{pid}/messages", {"message": "Make wider", "revision_id": first["id"]})
        self.assertEqual(status, 200)
        self.assertEqual(project["revisions"][-1]["parent_id"], first["id"])
        self.assertEqual(self.request("GET", "/api/projects")[1][0]["revision_count"], 2)
        self.assertEqual(ProjectStore(self.root / "jobs", "freecad").get(pid)["messages"], project["messages"])

        def fake_run(job_dir, source, profile, *, freecad, orca, **kwargs):
            self.assertEqual(source.read_bytes(), b"FCStd 20")
            self.assertEqual(kwargs["expected_mesh_sha256"], first["mesh_sha256"])
            (job_dir / "output.gcode").write_bytes(b"G1 X1\n")
            return {"source": {"sha256": hashlib.sha256(source.read_bytes()).hexdigest()}, "review": {}}
        with patch("workbench.web.run_job", side_effect=fake_run):
            status, job = self.request("POST", f"/api/projects/{pid}/revisions/{first['id']}/slice", {"profile_id": "example"})
            self.assertEqual(status, 202)
            for _ in range(100):
                _, final = self.request("GET", f"/api/jobs/{job['id']}")
                if final["status"] == "ready":
                    break
                time.sleep(0.01)
            self.assertEqual(final["status"], "ready")
        self.assertEqual(job["source_revision"], {"project_id": pid, "revision_id": first["id"]})
        self.assertEqual(job["source_sha256"], first["source_sha256"])

    def test_review_image_and_design_brief_follow_selected_revision(self):
        image = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9R1ZsAAAAASUVORK5CYII=")
        seen_contexts = []
        seen_histories = []

        def design(*, message, history, parent_model, parent_context, output, worker, progress):
            seen_contexts.append(parent_context)
            seen_histories.append(history)
            (output / "model.FCStd").write_bytes(message.encode())
            (output / "model.stl").write_bytes(b"solid test\nendsolid test\n")
            if parent_model is None:
                (output / "visual-review.png").write_bytes(image)
            program = "model = 1"
            brief = "A changed design" if message == "Longer ears" else "A recognizable inflated animal with a narrow neck and clear ears"
            return {"state": "ready", "message": "Preview ready.", "program": program,
                    "program_sha256": hashlib.sha256(program.encode()).hexdigest(),
                    "design_brief": brief,
                    "report": {"measurements": {"width_mm": 30}, "features": [], "checks": []}}

        self.server.projects._design_fn = design
        self.server.projects._worker = object()
        pid = self.request("POST", "/api/projects", {})[1]["id"]
        first = self.request("POST", f"/api/projects/{pid}/messages",
                             {"message": "An inflated animal", "revision_id": None})[1]["revisions"][0]
        self.assertEqual(first["visual_review_sha256"], hashlib.sha256(image).hexdigest())
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/revisions/{first['id']}/visual-review"),
                         (200, image))
        second = self.request("POST", f"/api/projects/{pid}/messages",
                              {"message": "Longer ears", "revision_id": first["id"]})[1]["revisions"][-1]
        self.assertEqual(seen_contexts[1]["design_brief"], first["design_brief"])
        self.assertEqual(seen_contexts[1]["visual_review_sha256"], first["visual_review_sha256"])
        branched = self.request("POST", f"/api/projects/{pid}/messages",
                                {"message": "Shorter tail", "revision_id": first["id"]})[1]["revisions"][-1]
        self.assertEqual(branched["parent_id"], first["id"])
        self.assertEqual(seen_contexts[2]["design_brief"], first["design_brief"])
        self.assertNotEqual(second["design_brief"], seen_contexts[2]["design_brief"])
        self.assertIn("An inflated animal", [turn["content"] for turn in seen_histories[2]])
        self.assertNotIn("Longer ears", [turn["content"] for turn in seen_histories[2]])
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/revisions/{second['id']}/visual-review")[0], 404)
        image_path = self.root / "jobs" / "projects" / pid / "revisions" / first["id"] / "visual-review.png"
        image_path.write_bytes(b"tampered image")
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/revisions/{first['id']}/visual-review")[0], 409)

    def test_provider_failure_can_retry_and_requests_are_validated(self):
        status, project = self.request("POST", "/api/projects", {})
        self.assertEqual(status, 201)
        pid = project["id"]
        self.server.projects._worker = object()
        self.server.projects._design_fn = lambda **kwargs: (_ for _ in ()).throw(RuntimeError("provider offline"))
        status, response = self.request("POST", f"/api/projects/{pid}/messages", {"message": "A part", "revision_id": None})
        self.assertEqual(status, 502)
        self.assertEqual(self.request("GET", f"/api/projects/{pid}")[1]["messages"], [])
        self.server.projects._design_fn = lambda **kwargs: {"state": "needs_input", "message": "What dimensions?"}
        status, response = self.request("POST", f"/api/projects/{pid}/messages", {"message": "A part", "revision_id": None})
        self.assertEqual(status, 200)
        self.assertEqual(len(response["messages"]), 2)
        self.assertEqual(self.request("POST", "/api/projects", {}, origin=False)[0], 403)
        self.assertEqual(self.request("POST", f"/api/projects/{pid}/messages", {"message": "", "revision_id": None})[0], 400)
        self.assertEqual(self.request("POST", f"/api/projects/{pid}/messages", {"message": "x", "revision_id": "a" * 32})[0], 400)
        self.assertEqual(self.request("POST", f"/api/projects/{pid}/revisions/{'a' * 32}/slice", {"profile_id": "example"})[0], 404)
        self.assertEqual(self.request("GET", f"/api/projects/{'a' * 32}")[0], 404)
        self.assertEqual(self.request("GET", f"/api/projects/../{pid}")[0], 404)

    def test_async_run_replay_conflict_and_missing_worker(self):
        pid = self.request("POST", "/api/projects", {})[1]["id"]
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/runs/latest"), (200, None))
        with patch.dict("os.environ", {"STUDIO_CAD_SOCKET": ""}):
            self.assertEqual(self.request("POST", f"/api/projects/{pid}/runs", {"request_id": "unavailable", "message": "A bracket", "revision_id": None})[0], 503)
        self.server.projects._worker = object()
        histories = []
        def ask(**kwargs):
            histories.append(kwargs["history"])
            return {"state": "needs_input", "message": "How wide?"}
        self.server.projects._design_fn = ask
        payload = {"request_id": "phone-1", "message": "A bracket", "revision_id": None}
        status, run = self.request("POST", f"/api/projects/{pid}/runs", payload)
        self.assertEqual(status, 202)
        self.assertEqual(self.request("POST", f"/api/projects/{pid}/runs", payload)[1]["id"], run["id"])
        self.assertEqual(self.request("POST", f"/api/projects/{pid}/runs", {**payload, "message": "A hook"})[0], 409)
        for _ in range(100):
            final = self.request("GET", run["status_url"])[1]
            if final["state"] == "needs_input":
                break
            time.sleep(0.01)
        self.assertEqual(final["state"], "needs_input")
        self.assertEqual(self.request("GET", f"/api/projects/{pid}/runs/latest")[1]["id"], run["id"])
        status, answer = self.request("POST", f"/api/projects/{pid}/runs", {"request_id": "phone-2", "message": "20 mm wide", "revision_id": None})
        self.assertEqual(status, 202)
        self.assertEqual(answer["reply_to_run_id"], run["id"])
        for _ in range(100):
            if len(histories) >= 2:
                break
            time.sleep(0.01)
        self.assertEqual([turn["content"] for turn in histories[1]], ["A bracket", "How wide?"])


if __name__ == "__main__":
    unittest.main()
