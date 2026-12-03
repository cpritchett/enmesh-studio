"""Exercise the native save exchange without starting the FreeCAD GUI."""

import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop" / "EnmeshDesktop"))
from bridge import DesktopBridge, ExchangeError, normalize


class DesktopCompanionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.exchange = self.root / "exchange"
        self.exchange.mkdir()
        self.session_id = "a" * 32
        self.session = self.exchange / self.session_id
        self.session.mkdir()
        self.source = self.session / "source.FCStd"
        self.document = object()
        self.events = []
        self.opened_paths = []
        self.bridge = DesktopBridge(self.exchange, self.root / "workspace", self._open, self._notify)

    def _open(self, path):
        self.opened_paths.append(path)
        return self.document

    def _notify(self, message, error=False):
        self.events.append((message, error))

    def _request(self):
        with ZipFile(self.source, "w") as archive:
            for name in ("Document.xml", "Body.Shape.brp", "GuiDocument.xml", "LineColorArray1"):
                archive.writestr(name, name.encode())
        (self.session / "request.json").write_text(json.dumps({
            "version": 1, "session_id": self.session_id,
            "source_sha256": hashlib.sha256(self.source.read_bytes()).hexdigest()}))

    def test_open_save_ack_and_next_session(self):
        self._request()
        self.bridge.scan_requests()
        self.assertEqual(len(self.opened_paths), 1)
        self.assertNotEqual(self.opened_paths[0], self.source)
        self.bridge.scan_requests()
        self.assertEqual(len(self.opened_paths), 1)
        self.bridge.saved(object(), str(self.opened_paths[0]))
        self.assertIsNone(self.bridge.pending)
        self.bridge.saved(self.document, str(self.opened_paths[0]))
        save_id = self.bridge.pending
        exported = self.session / "incoming" / (save_id + ".FCStd")
        self.assertTrue(exported.is_file())
        with ZipFile(exported) as archive:
            self.assertEqual(archive.namelist(), ["Document.xml", "Body.Shape.brp"])
        self.bridge.saved(self.document, str(self.opened_paths[0]))
        self.assertEqual(len(list((self.session / "incoming").iterdir())), 1)
        self.assertTrue((self.opened_paths[0].parent / "queued.FCStd").is_file())
        self.bridge.closed(self.document)
        ack = self.session / "acknowledgements"
        ack.mkdir()
        (ack / (save_id + ".json")).write_text(json.dumps({
            "status": "saved", "revision_id": "b" * 32, "message": "Saved"}))
        self.bridge.scan_acknowledgement()
        second = self.bridge.pending
        self.assertIsNotNone(second)
        self.assertNotEqual(second, save_id)
        self.assertTrue((self.session / "incoming" / (second + ".FCStd")).is_file())
        self.assertIsNotNone(self.bridge.current)
        (ack / (second + ".json")).write_text(json.dumps({
            "status": "saved", "revision_id": "c" * 32, "message": "Saved"}))
        self.bridge.scan_acknowledgement()
        self.assertIsNone(self.bridge.pending)
        self.assertIsNone(self.bridge.current)
        marker = json.loads((self.session / "closed.json").read_text())
        self.assertEqual(marker, {"version": 1, "session_id": self.session_id})
        restarted = DesktopBridge(self.exchange, self.root / "workspace", self._open, self._notify)
        restarted.scan_requests()
        self.assertEqual(len(self.opened_paths), 1)
        self.assertIn(("Enmesh saved the edit as a new revision.", False), self.events)

    def test_invalid_source_and_symlink_are_rejected(self):
        self._request()
        request = self.session / "request.json"
        request.write_text(json.dumps({"version": 1, "session_id": self.session_id,
                                       "source_sha256": "0" * 64}))
        self.bridge.scan_requests()
        self.assertFalse(self.opened_paths)
        self.assertTrue(self.events[-1][1])
        request.unlink()
        request.symlink_to(self.root / "elsewhere")
        self.bridge.scan_requests()
        self.assertFalse(self.opened_paths)
        self.assertTrue(self.events[-1][1])

    def test_queued_save_retries_after_a_transient_publish_error(self):
        self._request()
        self.bridge.scan_requests()
        working = str(self.opened_paths[0])
        self.bridge.saved(self.document, working)
        first = self.bridge.pending
        self.bridge.saved(self.document, working)
        self.bridge.closed(self.document)
        ack = self.session / "acknowledgements"
        ack.mkdir()
        (ack / (first + ".json")).write_text(json.dumps({
            "status": "saved", "revision_id": "b" * 32, "message": "Saved"}))
        with patch.object(self.bridge, "_publish_queued", side_effect=OSError("temporary")):
            self.bridge.scan_acknowledgement()
        self.assertIsNone(self.bridge.pending)
        self.assertIsNotNone(self.bridge.current)
        self.assertTrue((self.opened_paths[0].parent / "queued.FCStd").is_file())
        self.bridge.scan_acknowledgement()
        self.assertIsNotNone(self.bridge.pending)
        self.assertNotEqual(self.bridge.pending, first)

    def test_restart_keeps_the_edited_working_copy_and_pending_save(self):
        self._request()
        self.bridge.scan_requests()
        working = self.opened_paths[0]
        with ZipFile(working, "w") as archive:
            archive.writestr("Document.xml", b"edited model")
        edited = working.read_bytes()
        self.bridge.saved(self.document, str(working))
        pending = self.bridge.pending
        restarted = DesktopBridge(self.exchange, self.root / "workspace", self._open, self._notify)
        restarted.scan_requests()
        self.assertEqual(working.read_bytes(), edited)
        self.assertEqual(restarted.pending, pending)
        self.assertEqual(len(self.opened_paths), 2)

    def test_invalid_recovery_state_releases_session_without_opening(self):
        self._request()
        private = self.root / "workspace" / self.session_id
        private.mkdir()
        (private / "state.json").write_text(json.dumps({
            "version": 1, "session_id": self.session_id, "pending_id": "invalid"}))
        self.bridge.scan_requests()
        self.assertIsNone(self.bridge.current)
        self.assertFalse(self.opened_paths)
        self.assertEqual(json.loads((self.session / "closed.json").read_text()),
                         {"version": 1, "session_id": self.session_id})
        self.assertTrue(self.events[-1][1])

    def test_close_without_save_releases_session(self):
        self._request()
        self.bridge.scan_requests()
        self.bridge.closed(self.document)
        self.assertIsNone(self.bridge.current)
        self.assertTrue((self.session / "closed.json").exists())
        self.bridge.scan_requests()
        self.assertEqual(len(self.opened_paths), 1)

    def test_rejected_save_can_be_retried_without_reopening_document(self):
        self._request()
        self.bridge.scan_requests()
        self.bridge.saved(self.document, str(self.opened_paths[0]))
        first = self.bridge.pending
        directory = self.session / "acknowledgements"
        directory.mkdir()
        (directory / (first + ".json")).write_text(json.dumps({
            "status": "conflict", "revision_id": None, "message": "The parent revision changed"}))
        self.bridge.scan_acknowledgement()
        self.assertIsNone(self.bridge.pending)
        self.assertEqual(self.events[-1], ("The parent revision changed", True))
        self.bridge.saved(self.document, str(self.opened_paths[0]))
        self.assertNotEqual(self.bridge.pending, first)
        self.assertEqual(len(list((self.session / "incoming").glob("*.FCStd"))), 2)

    def test_broken_freecad_save_reports_error_without_stalling(self):
        self._request()
        self.bridge.scan_requests()
        self.opened_paths[0].write_bytes(b"broken FreeCAD archive")
        self.bridge.saved(self.document, str(self.opened_paths[0]))
        self.assertIsNone(self.bridge.pending)
        self.assertTrue(self.events[-1][1])
        self.assertIn("invalid", self.events[-1][0])

    def test_normalization_keeps_unknown_entry_for_server_screening(self):
        source = self.root / "gui.FCStd"
        target = self.root / "native.FCStd"
        with ZipFile(source, "w") as archive:
            archive.writestr("Document.xml", b"xml")
            archive.writestr("GuiDocument.xml", b"gui")
            archive.writestr("UnexpectedEntry", b"screen upstream")
        normalize(source, target)
        with ZipFile(target) as archive:
            self.assertEqual(archive.namelist(), ["Document.xml", "UnexpectedEntry"])
        with ZipFile(source) as archive:
            self.assertIn("GuiDocument.xml", archive.namelist())

class FreeCADLoaderScopeTests(unittest.TestCase):
    def test_save_observer_keeps_its_bridge_when_freecad_uses_function_locals(self):
        """FreeCAD executes InitGui inside a loader function, then drops its locals."""
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        source = Path(__file__).resolve().parents[1] / "desktop/EnmeshDesktop/InitGui.py"
        observer = []
        app = SimpleNamespace(getUserAppDataDir=lambda: self.tempdir.name,
                              addDocumentObserver=observer.append, openDocument=Mock())
        gui = SimpleNamespace(getMainWindow=lambda: None)

        class Timer:
            def __init__(self):
                self.timeout = SimpleNamespace(connect=lambda callback: None)

            def start(self, interval):
                pass

        qt_core = SimpleNamespace(QTimer=Timer)
        qt_widgets = SimpleNamespace()
        with TemporaryDirectory() as directory:
            self.tempdir = SimpleNamespace(name=directory)
            modules = {"FreeCAD": app, "FreeCADGui": gui,
                       "PySide": SimpleNamespace(QtCore=qt_core, QtWidgets=qt_widgets)}
            with patch.dict(sys.modules, modules), patch.dict("os.environ", {"ENMESH_DESKTOP_EXCHANGE": directory}):
                def freecad_load():
                    exec(compile(source.read_text(), str(source), "exec"))
                freecad_load()
                bridge = app._enmesh_desktop_gui_state["bridge"]
                with patch.object(bridge, "saved") as saved:
                    document = object()
                    observer[0].slotFinishSaveDocument(document, "working.FCStd")
                    saved.assert_called_once_with(document, "working.FCStd")
                with patch.object(bridge, "closed") as closed:
                    observer[0].slotDeletedDocument(document)
                    closed.assert_called_once_with(document)
                bridge.open_document(Path("/tmp/edit.FCStd"))
                app.openDocument.assert_called_once_with("/tmp/edit.FCStd")
