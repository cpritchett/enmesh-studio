"""A desktop edit enters one project once and stays bound to its maker."""

import hashlib
import json
import os
import shutil
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from workbench.desktop_exchange import DesktopExchange, RETENTION_SECONDS
from workbench.projects import ProjectBusyError, ProjectRequestConflictError


class Projects:
    def __init__(self, root):
        self.root = root / "projects"
        self.root.mkdir()
        self.parent = uuid.uuid4().hex
        self.head = self.parent
        self.source = b"editable parent"
        self.sources = {self.parent: self.source}
        self.calls = []
        self.saved = {}

    def revision(self, project, revision):
        if project != "project" or revision not in self.sources:
            raise FileNotFoundError("Revision not found")
        return {"source_sha256": hashlib.sha256(self.sources[revision]).hexdigest()}, None

    def model_bytes(self, project, revision):
        self.revision(project, revision)
        return self.sources[revision]

    def get(self, project):
        return {"revisions": [{"id": self.head}]}

    def save_desktop_revision(self, project, parent, source, save_id, *, expected_head):
        if save_id in self.saved:
            return self.saved[save_id]
        if expected_head != self.head:
            raise ProjectRequestConflictError("Project changed while FreeCAD was open")
        self.calls.append((project, parent, source, expected_head))
        revision = {"id": uuid.uuid4().hex}
        self.saved[save_id] = revision
        self.sources[revision["id"]] = source
        self.head = revision["id"]
        return revision


class DesktopExchangeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.projects = Projects(self.base)
        self.directory = self.base / "exchange"
        self.exchange = DesktopExchange(self.projects, self.directory)
        self.addCleanup(self.exchange.close)

    def _save(self, session, save_id=None, source=b"edited model"):
        identifier = save_id or uuid.uuid4().hex
        incoming = self.directory / session["id"] / "incoming"
        (incoming / f"{identifier}.FCStd").write_bytes(source)
        receipt = self.directory / session["id"] / "acknowledgements" / f"{identifier}.json"
        for _ in range(60):
            if receipt.exists():
                return json.loads(receipt.read_text())
            time.sleep(0.05)
        self.fail("Desktop edit was not acknowledged")

    def test_save_is_a_child_revision_and_retry_does_not_duplicate(self):
        opened = self.exchange.open("project", self.projects.parent, "maker")
        self.assertEqual(opened, self.exchange.open("project", self.projects.parent, "maker"))
        self.assertEqual((self.directory / opened["id"] / "source.FCStd").read_bytes(), self.projects.source)
        request = json.loads((self.directory / opened["id"] / "request.json").read_text())
        self.assertEqual(request["source_sha256"], hashlib.sha256(self.projects.source).hexdigest())
        first = self._save(opened)
        self.assertEqual(first["status"], "saved")
        self.assertEqual(self.projects.calls[0][1], self.projects.parent)
        self.assertEqual(self.exchange.status(opened["id"], "maker")["revision_id"], first["revision_id"])
        self.assertEqual(self.exchange.open("project", first["revision_id"], "maker")["id"], opened["id"])
        with self.assertRaises(FileNotFoundError):
            self.exchange.status(opened["id"], "other-maker")
        second = self._save(opened, source=b"another edit")
        self.assertEqual(second["status"], "saved")
        self.assertEqual(self.projects.calls[1][1], first["revision_id"])

    def test_restart_replays_missing_ack_without_duplicate_revision(self):
        opened = self.exchange.open("project", self.projects.parent, "maker")
        save_id = uuid.uuid4().hex
        first = self._save(opened, save_id)
        acknowledgement = self.directory / opened["id"] / "acknowledgements" / f"{save_id}.json"
        self.exchange.close()
        acknowledgement.unlink()
        resumed = DesktopExchange(self.projects, self.directory)
        self.addCleanup(resumed.close)
        for _ in range(60):
            if acknowledgement.exists():
                break
            time.sleep(0.05)
        self.assertEqual(json.loads(acknowledgement.read_text()), first)
        self.assertEqual(len(self.projects.calls), 1)

    def test_concurrent_project_change_is_reported_without_import(self):
        opened = self.exchange.open("project", self.projects.parent, "maker")
        self.projects.head = uuid.uuid4().hex
        response = self._save(opened)
        self.assertEqual(response["status"], "conflict")
        self.assertEqual(self.projects.calls, [])
        self.assertIsNone(self.exchange.status(opened["id"], "maker")["revision_id"])

    def test_close_frees_the_desktop_and_restart_skips_closed_request(self):
        opened = self.exchange.open("project", self.projects.parent, "maker")
        with self.assertRaises(ProjectBusyError):
            self.exchange.open("project", self.projects.parent, "other-maker")
        (self.directory / opened["id"] / "closed.json").write_text(
            json.dumps({"version": 1, "session_id": opened["id"]}))
        replacement = self.exchange.open("project", self.projects.parent, "maker")
        self.assertNotEqual(opened["id"], replacement["id"])
        self.assertEqual(self.exchange.status(opened["id"], "maker")["state"], "closed")
        self.assertFalse((self.directory / opened["id"] / "request.json").exists())
        self.exchange.close()
        resumed = DesktopExchange(self.projects, self.directory)
        self.addCleanup(resumed.close)
        self.assertEqual(resumed.status(opened["id"], "maker")["state"], "closed")
        self.assertEqual(resumed.open("project", self.projects.parent, "maker")["id"], replacement["id"])

    def test_startup_repairs_unpublished_request(self):
        opened = self.exchange.open("project", self.projects.parent, "maker")
        self.exchange.close()
        request = self.directory / opened["id"] / "request.json"
        request.unlink()
        resumed = DesktopExchange(self.projects, self.directory)
        self.addCleanup(resumed.close)
        self.assertEqual(json.loads(request.read_text())["session_id"], opened["id"])

    def test_symlink_model_is_not_opened(self):
        opened = self.exchange.open("project", self.projects.parent, "maker")
        attacker = self.base / "other"
        attacker.write_bytes(b"malicious model")
        save_id = uuid.uuid4().hex
        (self.directory / opened["id"] / "incoming" / f"{save_id}.FCStd").symlink_to(attacker)
        receipt = self.directory / opened["id"] / "acknowledgements" / f"{save_id}.json"
        for _ in range(60):
            if receipt.exists():
                break
            time.sleep(0.05)
        self.assertEqual(json.loads(receipt.read_text())["status"], "error")
        self.assertEqual(self.projects.calls, [])

    def test_swapped_incoming_directory_is_not_followed(self):
        opened = self.exchange.open("project", self.projects.parent, "maker")
        incoming = self.directory / opened["id"] / "incoming"
        incoming.rmdir()
        outside = self.base / "outside"
        outside.mkdir()
        incoming.symlink_to(outside)
        (outside / f"{uuid.uuid4().hex}.FCStd").write_bytes(b"untrusted")
        time.sleep(0.6)
        self.assertEqual(self.projects.calls, [])
        self.assertEqual(len(list(outside.iterdir())), 1)

    def test_missing_acknowledgements_releases_incoming_descriptor(self):
        opened = self.exchange.open("project", self.projects.parent, "maker")
        self.exchange.close()
        (self.directory / opened["id"] / "acknowledgements").rmdir()
        record = self.exchange._session(opened["id"])
        open_file = os.open
        incoming_descriptor = []

        def capture_open(path, *args, **kwargs):
            descriptor = open_file(path, *args, **kwargs)
            if path == "incoming":
                incoming_descriptor.append(descriptor)
            return descriptor

        with patch("workbench.desktop_exchange.os.open", side_effect=capture_open):
            with self.assertRaises(FileNotFoundError):
                self.exchange._process(record)
        self.assertEqual(len(incoming_descriptor), 1)
        with self.assertRaises(OSError):
            os.fstat(incoming_descriptor[0])

    def test_retention_cleanup_retries_after_partial_or_missing_session(self):
        opened = self.exchange.open("project", self.projects.parent, "maker")
        self.exchange.close()
        record_path = self.exchange._record_path(opened["id"])
        record = json.loads(record_path.read_text())
        record["created_at"] = time.time() - RETENTION_SECONDS - 1
        record_path.write_text(json.dumps(record))
        (self.directory / opened["id"] / "incoming").rmdir()
        resumed = DesktopExchange(self.projects, self.directory)
        self.addCleanup(resumed.close)
        self.assertFalse(record_path.exists())
        self.assertFalse((self.directory / opened["id"]).exists())

        replacement = resumed.open("project", self.projects.parent, "maker")
        resumed.close()
        replacement_path = resumed._record_path(replacement["id"])
        record = json.loads(replacement_path.read_text())
        record["created_at"] = time.time() - RETENTION_SECONDS - 1
        replacement_path.write_text(json.dumps(record))
        shutil.rmtree(self.directory / replacement["id"])
        restarted = DesktopExchange(self.projects, self.directory)
        self.addCleanup(restarted.close)
        self.assertFalse(replacement_path.exists())
