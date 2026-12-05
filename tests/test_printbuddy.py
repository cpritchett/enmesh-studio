"""The Printbuddy handoff verifies storage and survives a lost upload reply."""
import hashlib
import json
import unittest
from unittest.mock import Mock

from workbench.printbuddy import Printbuddy, PrintbuddyError


class PrintbuddyClientTests(unittest.TestCase):
    def test_upload_and_readback_then_recover_without_a_second_upload(self):
        client = Printbuddy("http://127.0.0.1:18080", "http://127.0.0.1:18080")
        content = b"; G-code\nG1 X1\n"
        digest = hashlib.sha256(content).hexdigest()
        filename = "enmesh-Fit-coupon-" + "a" * 32 + ".gcode"
        files = []
        def request(method, path, *, data=None, headers=None, limit=None):
            if method == "GET" and path == "/api/v1/library/files":
                return json.dumps(files).encode()
            if method == "POST":
                self.assertEqual(path, "/api/v1/library/files")
                self.assertIn(content, data)
                self.assertIn(filename.encode(), data)
                files.append({"id": 7, "filename": filename, "file_size": len(content)})
                return json.dumps({"id": 7, "filename": filename}).encode()
            if method == "GET" and path == "/api/v1/library/files/7/download":
                return content
            self.fail((method, path))
        client._request = Mock(side_effect=request)
        result = client.save(filename, content, digest, lambda: None)
        self.assertEqual(result, {"id": 7, "url": "http://127.0.0.1:18080/gcode-viewer?library_file=7"})
        recovered = client.save(filename, content, digest, lambda: self.fail("must reuse existing file"))
        self.assertEqual(recovered, result)
        self.assertEqual(sum(c.args[0] == "POST" for c in client._request.call_args_list), 1)

    def test_rejects_mismatched_readback_and_unsafe_origins(self):
        with self.assertRaises(ValueError):
            Printbuddy("http://printer.example", "https://printbuddy.example")
        client = Printbuddy("https://printbuddy.example", "https://printbuddy.example")
        client._request = Mock(side_effect=[b"[]", b'{"id":2,"filename":"enmesh-Fit-coupon-' + b"a"*32 + b'.gcode"}', b"changed"])
        content = b"G1 X1\n"
        with self.assertRaisesRegex(PrintbuddyError, "differs"):
            client.save("enmesh-Fit-coupon-" + "a"*32 + ".gcode", content, hashlib.sha256(content).hexdigest(), lambda: None)
