import base64
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from workbench.cad_worker import CadWorkerError
from workbench.cad_worker.mcp import HostedFreeCAD
from workbench.cad_worker.mcp_server import Handler
from workbench.projects import CadSettings


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL is needed for the TLS test")
class HostedCADTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cert, key = self.root / "cert", self.root / "key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                        "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.worker = Mock()
        server.authorization = b"Bearer " + b"a" * 32
        server.slots = threading.BoundedSemaphore(1)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.worker = server.worker
        secret = self.root / "token"
        secret.write_text("a" * 32)
        env = patch.dict(os.environ, STUDIO_CAD_MCP_URL=f"https://localhost:{server.server_port}/mcp",
                         STUDIO_CAD_MCP_TOKEN_FILE=str(secret), STUDIO_CAD_MCP_CA_FILE=str(cert))
        env.start()
        self.addCleanup(env.stop)

    def test_settings_persist_only_after_success_and_artifacts_round_trip(self):
        settings = CadSettings(self.root)
        self.assertEqual(settings.selected(), "local")
        settings.select("hosted")
        client = CadSettings(self.root).worker()
        self.assertIsInstance(client, HostedFreeCAD)
        self.assertEqual(json.loads(settings.path.read_text()), {"backend": "hosted"})
        b64 = lambda value: base64.b64encode(value).decode()
        self.worker._request.return_value = {"ok": True, "mesh": b64(b"mesh"), "document": b64(b"model"),
                                             "report": {"checks": []}}
        folder = self.root / "out"
        client.build("doc.recompute()", None, folder, [])
        self.assertEqual((folder / "model.FCStd").read_bytes(), b"model")
        self.assertEqual(client.inspect(folder / "model.FCStd"), {"checks": []})
        client.export_mesh(folder / "model.FCStd", self.root / "export.stl")
        self.assertEqual((self.root / "export.stl").read_bytes(), b"mesh")
        self.assertEqual(self.worker._request.call_args.args[0], {"operation": "inspect", "parent": b64(b"model")})

    def test_rejected_credential_keeps_previous_selection(self):
        (self.root / "token").write_text("z" * 32)
        settings = CadSettings(self.root)
        with self.assertRaisesRegex(CadWorkerError, "403"):
            settings.select("hosted")
        self.assertEqual(settings.selected(), "local")
        self.worker._request.assert_not_called()
