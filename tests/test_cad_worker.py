"""Contract and passive-boundary checks without a Docker dependency."""

import base64
from io import BytesIO
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from workbench.cad_worker import CadWorker, CadWorkerError
from workbench.cad_worker.archive import screen_fcstd, UnsafeDocument
from workbench.cad_worker.audit import passive_reopen_guard
from workbench.cad_worker.supervisor import Supervisor


def document(xml=b'<Document><Objects><Object name="Box" type="Part::Box"/></Objects></Document>',
             extra=None):
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("Document.xml", xml)
        for name, value in (extra or {}).items():
            archive.writestr(name, value)
    return out.getvalue()


class ArchiveTests(unittest.TestCase):
    def test_scoped_audit_guard_blocks_dynamic_execution(self):
        with passive_reopen_guard():
            with self.assertRaises(RuntimeError):
                sys.audit("exec", None)
        sys.audit("exec", None)

    def test_native_box_is_passive(self):
        self.assertEqual(screen_fcstd(document())["types"], ["Part::Box"])

    def test_python_proxy_and_expression_rejected(self):
        for xml in (
            b'<Document><Object type="Part::FeaturePython"/></Document>',
            b'<Document><Object type="Part::Box"/><Property name="Proxy" type="App::PropertyPythonObject"/></Document>',
            b'<Document><Object type="Part::Box"/><ExpressionEngine/></Document>',
            b'<Document><Object type="Part::Box"/><Property name="File" value="file:///etc/passwd"/></Document>',
        ):
            with self.subTest(xml=xml), self.assertRaises(UnsafeDocument):
                screen_fcstd(document(xml))

    def test_unknown_native_extension_external_member_and_utf16_xml_rejected(self):
        for xml in (
            b'<Document><Object type="Part::Box"/><Extension type="Python::Custom"/></Document>',
            b'<Document><Object type="Part::Box"/><Part file="/etc/passwd"/></Document>',
            b'<Document><Object type="Part::Box"/><Part file="missing.Shape.brp"/></Document>',
            '<Document><Object type="Part::Box"/></Document>'.encode("utf-16"),
        ):
            with self.subTest(xml=xml[:60]), self.assertRaises(UnsafeDocument):
                screen_fcstd(document(xml))

    def test_archive_paths_active_files_and_expansion_rejected(self):
        for bad in ("../escape", "macro.py", "folder/../../escape"):
            with self.subTest(bad=bad), self.assertRaises(UnsafeDocument):
                screen_fcstd(document(extra={bad: b"x"}))
        with self.assertRaises(UnsafeDocument):
            screen_fcstd(document(extra={"huge.bin": b"x" * (32 * 1024 * 1024 + 1)}))


class ClientTests(unittest.TestCase):
    def test_missing_socket_is_bounded_error(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "parent.FCStd"
            source.write_bytes(document())
            with self.assertRaises(CadWorkerError):
                CadWorker("/definitely/not/a/socket").inspect(source)

    def test_client_writes_fixed_artifact_names(self):
        source = document()
        answer = {"ok": True, "report": {"measurements": {}},
                  "document": base64.b64encode(source).decode(),
                  "mesh": base64.b64encode(b"solid foo\nendsolid foo\n").decode()}
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with patch.object(CadWorker, "_request", return_value=answer):
                report = CadWorker(folder / "socket").build("doc.addObject('Part::Box','Box')", None,
                                                              folder / "out", [])
            self.assertEqual(report, answer["report"])
            self.assertEqual((folder / "out/model.FCStd").read_bytes(), source)
            self.assertTrue((folder / "out/model.stl").is_file())


class SupervisorTests(unittest.TestCase):
    def test_requires_pinned_image(self):
        with self.assertRaises(ValueError):
            Supervisor(Path("/tmp/cad.sock"), "ubuntu:latest")
        with patch("shutil.which", return_value="/usr/bin/docker"):
            Supervisor(Path("/tmp/cad.sock"), "sha256:" + "a" * 64)

    def test_parent_is_screened_before_worker_runs(self):
        with patch("shutil.which", return_value="/usr/bin/docker"):
            server = Supervisor(Path("/tmp/cad.sock"), "sha256:" + "a" * 64)
        called = []
        with patch.object(server, "_run", side_effect=lambda *args: called.append(args)):
            with self.assertRaises(UnsafeDocument):
                server.execute({"operation": "inspect", "parent": base64.b64encode(
                    document(b'<Document><Object type="Part::FeaturePython"/></Document>')).decode()})
        self.assertEqual(called, [])

    def test_fixed_container_profile(self):
        with patch("shutil.which", return_value="/usr/bin/docker"):
            server = Supervisor(Path("/tmp/cad.sock"), "sha256:" + "a" * 64)
        seen = []
        def runner(command, **kwargs):
            seen.append(command)
            payload = b""
            if command[1:3] == ["exec", command[2] if len(command) > 2 else ""]:
                if command[-1] == ".status":
                    payload = b"0\n"
                elif command[-1] == "inventory":
                    payload = b".status\0model.stl\0report.json\0"
                elif command[-1] == "report.json":
                    payload = b"{}"
                elif command[-1] == "model.stl":
                    payload = b"solid x\nendsolid x\n"
            return type("Result", (), {"returncode": 0, "stdout": payload})()
        with tempfile.TemporaryDirectory() as temp, patch("subprocess.run", side_effect=runner):
            server._run(Path(temp), Path(temp), "inspect")
        command = seen[0]
        for flag in ("--network=none", "--read-only", "--cap-drop=ALL",
                     "--security-opt=no-new-privileges", "--pids-limit=64",
                     "--memory=2048m", "--user", "--log-driver=none"):
            self.assertIn(flag, command)
        self.assertEqual(command[-1], "inspect")
        self.assertEqual(command[-4], "sha256:" + "a" * 64)

    def test_build_and_inspection_share_attempt_deadline(self):
        with patch("shutil.which", return_value="/usr/bin/docker"):
            server = Supervisor(Path("/tmp/cad.sock"), "sha256:" + "a" * 64)
        calls = []
        def fake_run(inputs, outputs, operation, **kwargs):
            calls.append(operation)
            if operation == "build":
                (outputs / "model.FCStd").write_bytes(document())
        with patch.object(server, "_run", side_effect=fake_run), \
             patch("workbench.cad_worker.supervisor.CONTAINER_SECONDS", 2), \
             patch("workbench.cad_worker.supervisor.time.monotonic",
                   side_effect=[100, 100, 103]):
            with self.assertRaisesRegex(ValueError, "attempt exceeded 2 seconds"):
                server.execute({"operation": "build", "parent": None,
                                "program": "pass", "checks": []})
        self.assertEqual(calls, ["build"])

    def test_malformed_diagnostic_is_generic(self):
        with patch("shutil.which", return_value="/usr/bin/docker"):
            server = Supervisor(Path("/tmp/cad.sock"), "sha256:" + "a" * 64)
        fake = type("Result", (), {"returncode": 0, "stdout": b"[]"})()
        with patch("subprocess.run", return_value=fake):
            self.assertEqual(str(server._failure("fixed-container", "build")),
                             "CAD build failed")


if __name__ == "__main__":
    unittest.main()
