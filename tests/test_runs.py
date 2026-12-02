"""Durable native design admission and immutable slice inputs."""

import hashlib
import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path

from workbench.projects import ProjectBusyError, ProjectRequestConflictError, ProjectUnavailableError, ProjectStore


class RunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_idempotent_admission_busy_project_and_verified_mesh(self):
        entered = threading.Event()
        release = threading.Event()

        def design(*, message, history, parent_model, parent_context, output, worker, progress):
            entered.set()
            release.wait(2)
            progress({"phase": "building", "attempt": 1})
            (output / "model.FCStd").write_bytes(b"native document")
            (output / "model.stl").write_bytes(b"inspected mesh")
            program = "Part.makeBox(1, 1, 1)"
            return {"state": "ready", "message": "Preview ready", "program": program,
                    "program_sha256": hashlib.sha256(program.encode()).hexdigest(),
                    "report": {"measurements": {"width_mm": 1}, "features": [{"name": "Box"}],
                               "checks": [{"passed": True}], "preview": {"points": [], "faces": []}}}

        store = ProjectStore(self.root, "freecad", design_fn=design, worker=object())
        self.addCleanup(store.close)
        pid = store.create()["id"]
        self.assertIsNone(store.latest_run(pid))
        first = store.start_run(pid, "A cube", None, "phone-1")
        self.assertTrue(entered.wait(2))
        self.assertEqual(store.start_run(pid, "A cube", None, "phone-1")["id"], first["id"])
        with self.assertRaises(ProjectBusyError):
            store.start_run(pid, "Another cube", None, "phone-2")
        with self.assertRaises(ProjectRequestConflictError):
            store.start_run(pid, "Different prompt", None, "phone-1")
        release.set()
        store.close()
        final = store.run(pid, first["id"])
        self.assertEqual(store.start_run(pid, "A cube", None, "phone-1")["id"], first["id"])
        self.assertEqual(final["state"], "ready")
        self.assertEqual(final["phase"], "complete")
        revision = store.get(pid)["revisions"][0]
        self.assertEqual(revision["run_id"], first["id"])
        self.assertEqual(revision["features"], [{"name": "Box"}])
        self.assertEqual(store.mesh_bytes(pid, revision["id"]), b"inspected mesh")
        mesh = self.root / "projects" / pid / "revisions" / revision["id"] / "model.stl"
        mesh.write_bytes(b"changed mesh")
        with self.assertRaises(ValueError):
            store.mesh_bytes(pid, revision["id"])

    def test_failed_first_build_offers_retry_without_a_previous_revision(self):
        def unavailable(**kwargs):
            raise RuntimeError("unavailable")

        store = ProjectStore(self.root, "unused", design_fn=unavailable, worker=object())
        self.addCleanup(store.close)
        run = store.start_run(store.create()["id"], "Make a spacer", None, "first", wait=True)
        self.assertEqual(run["state"], "failed")
        self.assertIn("retry", run["message"])
        self.assertNotIn("previous revision", run["message"])

    def test_missing_worker_rejects_before_persisting_run(self):
        store = ProjectStore(self.root, "freecad", design_fn=lambda **kwargs: None)
        self.addCleanup(store.close)
        pid = store.create()["id"]
        with patch.dict("os.environ", {"STUDIO_CAD_SOCKET": ""}):
            with self.assertRaises(ProjectUnavailableError):
                store.start_run(pid, "A bracket", None, "r1")
        self.assertIsNone(store.latest_run(pid))

    def test_implicit_parent_replay_survives_a_new_revision(self):
        def design(**arguments):
            output = arguments["output"]
            (output / "model.FCStd").write_bytes(b"model")
            (output / "model.stl").write_bytes(b"mesh")
            return {"state": "ready", "message": "Ready", "program": "edit",
                    "program_sha256": hashlib.sha256(b"edit").hexdigest(),
                    "report": {"features": [], "preview": {}}}

        store = ProjectStore(self.root, "unused", design_fn=design, worker=object())
        self.addCleanup(store.close)
        pid = store.create()["id"]
        first = store.start_run(pid, "Start", None, "first", wait=True)
        second = store.start_run(pid, "Edit", None, "next", wait=True)
        self.assertEqual(second["parent_revision_id"], first["revision_id"])
        replay = store.start_run(pid, "Edit", None, "next")
        self.assertEqual(replay["id"], second["id"])
        self.assertEqual(len(store.get(pid)["revisions"]), 2)

    def test_restart_interrupts_incomplete_run_without_repeating_request(self):
        store = ProjectStore(self.root, "freecad", design_fn=lambda **kwargs: None, worker=object())
        pid = store.create()["id"]
        run_id = "a" * 32
        path = self.root / "projects" / pid / "runs" / f"{run_id}.json"
        path.write_text('{"id":"' + run_id + '","state":"working","request_id":"r1"}')
        store.close()
        reopened = ProjectStore(self.root, "freecad")
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.run(pid, run_id)["state"], "interrupted")


if __name__ == "__main__":
    unittest.main()
