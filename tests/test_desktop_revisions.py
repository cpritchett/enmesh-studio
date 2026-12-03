"""Keep FreeCAD desktop saves in the selected Enmesh project."""

import hashlib
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from workbench.projects import ProjectBusyError, ProjectRequestConflictError, ProjectStore


class Worker:
    def export_mesh(self, model, output):
        content = model.read_bytes()
        if content == b"invalid":
            raise ValueError("Unsupported model")
        output.write_bytes(b"solid " + content + b"\nendsolid\n")
        return {"measurements": {"diameter_mm": int(content[-2:])},
                "features": [{"name": "Bore", "diameter": int(content[-2:])}],
                "preview": {"points": [], "faces": []}, "checks": []}


class DesktopRevisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = ProjectStore(Path(self.temp.name), "freecad", worker=Worker())
        self.addCleanup(self.store.close)
        self.project = self.store.create()["id"]
        self.parent = self._first_revision()

    def _first_revision(self):
        folder = self.store._folder(self.project)
        revision_id = uuid.uuid4().hex
        model = folder / "revisions" / revision_id
        model.mkdir()
        (model / "model.FCStd").write_bytes(b"model 08")
        (model / "program.py").write_text("old_program()", encoding="utf-8")
        record = self.store.get(self.project)
        record["revisions"].append({"id": revision_id,
                                    "source_sha256": hashlib.sha256(b"model 08").hexdigest(),
                                    "program_sha256": hashlib.sha256(b"old_program()").hexdigest(),
                                    "features": [{"name": "Bore", "diameter": 8}],
                                    "report": {"measurements": {"diameter_mm": 8}},
                                    "run_id": uuid.uuid4().hex})
        (folder / "project.json").write_text(json.dumps(record))
        return revision_id

    def test_save_and_retry_preserve_parent_and_assistant_context(self):
        save_id = uuid.uuid4().hex
        revision = self.store.save_desktop_revision(self.project, self.parent, b"model 10", save_id,
                                                    expected_head=self.parent)
        self.assertEqual(revision["parent_id"], self.parent)
        self.assertEqual(revision["measurements"]["diameter_mm"], 10)
        self.assertEqual(revision["changed_features"]["Changed"], ["Bore"])
        self.assertEqual(self.store.model_bytes(self.project, revision["id"]), b"model 10")
        self.assertEqual(self.store.mesh_bytes(self.project, revision["id"]), b"solid model 10\nendsolid\n")
        self.assertFalse((self.store._folder(self.project) / "revisions" / revision["id"] / "program.py").exists())
        self.assertEqual(self.store.model_bytes(self.project, self.parent), b"model 08")
        self.assertEqual(self.store.save_desktop_revision(self.project, self.parent, b"model 10", save_id,
                                                          expected_head=self.parent), revision)
        self.assertEqual(len(self.store.get(self.project)["revisions"]), 2)
        with self.assertRaises(ProjectRequestConflictError):
            self.store.save_desktop_revision(self.project, self.parent, b"model 12", save_id,
                                             expected_head=self.parent)

        recorded = {}
        def design(*, message, history, parent_model, parent_context, output, worker, progress):
            recorded.update(parent_model=parent_model.read_bytes(), context=parent_context)
            output.joinpath("model.FCStd").write_bytes(b"model 12")
            output.joinpath("model.stl").write_bytes(b"solid model 12\nendsolid\n")
            program = "edit_based_on_parent()"
            return {"state": "ready", "message": "Revision ready", "program": program,
                    "program_sha256": hashlib.sha256(program.encode()).hexdigest(),
                    "report": {"measurements": {"diameter_mm": 12}, "features": [], "preview": {}, "checks": []}}
        self.store._design_fn = design
        run = self.store.start_run(self.project, "Change it again", None, uuid.uuid4().hex, wait=True)
        self.assertEqual(run["state"], "ready")
        self.assertEqual(recorded["parent_model"], b"model 10")
        self.assertIsNone(recorded["context"]["program"])

    def test_stale_head_and_running_design_reject_save(self):
        old = self.parent
        child = self.store.save_desktop_revision(self.project, old, b"model 10", uuid.uuid4().hex,
                                                 expected_head=old)
        with self.assertRaises(ProjectRequestConflictError):
            self.store.save_desktop_revision(self.project, old, b"model 12", uuid.uuid4().hex,
                                             expected_head=old)
        folder = self.store._folder(self.project)
        (folder / "runs" / (uuid.uuid4().hex + ".json")).write_text('{"state":"working"}')
        with self.assertRaises(ProjectBusyError):
            self.store.save_desktop_revision(self.project, old, b"model 12", uuid.uuid4().hex,
                                             expected_head=child["id"])

    def test_invalid_edit_keeps_project_and_removes_temporary_file(self):
        with self.assertRaises(ValueError):
            self.store.save_desktop_revision(self.project, self.parent, b"invalid", uuid.uuid4().hex,
                                             expected_head=self.parent)
        self.assertEqual(len(self.store.get(self.project)["revisions"]), 1)
        self.assertEqual(list((self.store._folder(self.project) / "revisions").glob(".desktop-*")), [])

    def test_restart_cleans_an_interrupted_desktop_save(self):
        folder = self.store._folder(self.project) / "revisions" / (".desktop-" + uuid.uuid4().hex)
        folder.mkdir()
        (folder / "model.FCStd").write_bytes(b"partial")
        reopened = ProjectStore(Path(self.temp.name), "freecad", worker=Worker())
        self.addCleanup(reopened.close)
        self.assertFalse(folder.exists())
        self.assertEqual(len(reopened.get(self.project)["revisions"]), 1)

    def test_failed_project_record_write_cleans_revision_and_retry_succeeds(self):
        save_id = uuid.uuid4().hex
        with patch("workbench.projects._save", side_effect=OSError("project write interrupted")):
            with self.assertRaises(OSError):
                self.store.save_desktop_revision(self.project, self.parent, b"model 10", save_id,
                                                 expected_head=self.parent)
        revisions = self.store._folder(self.project) / "revisions"
        self.assertEqual([path.name for path in revisions.iterdir()], [self.parent])
        result = self.store.save_desktop_revision(self.project, self.parent, b"model 10", save_id,
                                                  expected_head=self.parent)
        self.assertEqual(self.store.model_bytes(self.project, result["id"]), b"model 10")

    def test_restart_after_directory_rename_recovers_only_unpublished_edits(self):
        revisions = self.store._folder(self.project) / "revisions"
        orphan = revisions / uuid.uuid4().hex
        orphan.mkdir()
        (orphan / ".desktop-uncommitted").touch()
        (revisions / self.parent / ".desktop-uncommitted").touch()
        reopened = ProjectStore(Path(self.temp.name), "freecad", worker=Worker())
        self.addCleanup(reopened.close)
        self.assertFalse(orphan.exists())
        self.assertEqual(reopened.model_bytes(self.project, self.parent), b"model 08")
        self.assertFalse((revisions / self.parent / ".desktop-uncommitted").exists())

    def test_retry_after_record_write_returns_committed_revision(self):
        from workbench.projects import _save

        save_id = uuid.uuid4().hex
        def interrupted_after_write(path, record):
            _save(path, record)
            raise OSError("response interrupted after project commit")

        with patch("workbench.projects._save", side_effect=interrupted_after_write):
            with self.assertRaises(OSError):
                self.store.save_desktop_revision(self.project, self.parent, b"model 10", save_id,
                                                 expected_head=self.parent)
        result = self.store.save_desktop_revision(self.project, self.parent, b"model 10", save_id,
                                                  expected_head=self.parent)
        self.assertEqual(len(self.store.get(self.project)["revisions"]), 2)
        self.assertEqual(result["desktop_save_id"], save_id)


if __name__ == "__main__":
    unittest.main()
