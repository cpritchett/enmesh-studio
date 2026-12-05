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
        result = client.save(filename, content, digest, lambda: None, lambda _: None, lambda: None)
        self.assertEqual(result, {"id": 7, "url": "http://127.0.0.1:18080/gcode-viewer?library_file=7"})
        recovered = client.save(filename, content, digest, lambda: self.fail("must reuse existing file"),
                                lambda _: None, lambda: None, reconcile_only=True)
        self.assertEqual(recovered, result)
        self.assertEqual(sum(c.args[0] == "POST" for c in client._request.call_args_list), 1)

    def test_rejects_mismatched_readback_and_unsafe_origins(self):
        with self.assertRaises(ValueError):
            Printbuddy("http://printer.example", "https://printbuddy.example")
        client = Printbuddy("https://printbuddy.example", "https://printbuddy.example")
        client._request = Mock(side_effect=[b"[]", b'{"id":2,"filename":"enmesh-Fit-coupon-' + b"a"*32 + b'.gcode"}', b"changed"])
        content = b"G1 X1\n"
        with self.assertRaisesRegex(PrintbuddyError, "differs"):
            client.save("enmesh-Fit-coupon-" + "a"*32 + ".gcode", content,
                        hashlib.sha256(content).hexdigest(), lambda: None, lambda _: None, lambda: None)

    def test_lost_upload_reply_recovers_by_filename_and_downloaded_bytes(self):
        client = Printbuddy("http://127.0.0.1:18080", "http://127.0.0.1:18080")
        filename = "enmesh-Example-" + "b"*32 + ".gcode"
        content = b"G1 X1\n"
        digest = hashlib.sha256(content).hexdigest()
        stored = []
        def request(method, path, **kwargs):
            if method == "GET" and path == "/api/v1/library/files":
                return json.dumps(stored).encode()
            if method == "POST":
                stored.append({"id": 9, "filename": filename, "file_size": len(content)})
                raise PrintbuddyError("Printbuddy did not respond.")
            if method == "GET" and path == "/api/v1/library/files/9/download":
                return content
            self.fail((method, path))
        client._request = Mock(side_effect=request)
        with self.assertRaisesRegex(PrintbuddyError, "did not respond"):
            client.save(filename, content, digest, lambda: None, lambda _: None, lambda: None)
        result = client.save(filename, content, digest, lambda: self.fail("must reuse uploaded file"),
                             lambda _: None, lambda: None, reconcile_only=True)
        self.assertEqual(result["id"], 9)
        self.assertEqual(sum(c.args[0] == "POST" for c in client._request.call_args_list), 1)

    def test_pending_upload_does_not_race_delayed_first_insert(self):
        client = Printbuddy("http://127.0.0.1:18080", "http://127.0.0.1:18080")
        filename = "enmesh-Example-" + "c"*32 + ".gcode"
        content = b"G1 X1\n"
        digest = hashlib.sha256(content).hexdigest()
        files = []
        def request(method, path, **kwargs):
            if method == "GET" and path == "/api/v1/library/files":
                return json.dumps(files).encode()
            if method == "POST":
                raise PrintbuddyError("Printbuddy did not respond.")
            if method == "GET" and path == "/api/v1/library/files/11/download":
                return content
            self.fail((method, path))
        client._request = Mock(side_effect=request)
        with self.assertRaises(PrintbuddyError):
            client.save(filename, content, digest, lambda: None, lambda _: None, lambda: None)
        with self.assertRaisesRegex(PrintbuddyError, "earlier upload"):
            client.save(filename, content, digest, lambda: self.fail("must not upload"),
                        lambda _: None, lambda: None, reconcile_only=True)
        files.append({"id": 11, "filename": filename})
        self.assertEqual(client.save(filename, content, digest, lambda: self.fail("must not upload"),
                                     lambda _: None, lambda: None, reconcile_only=True)["id"], 11)
        self.assertEqual(sum(c.args[0] == "POST" for c in client._request.call_args_list), 1)

    def test_known_rejection_allows_a_fresh_upload(self):
        from workbench.printbuddy import PrintbuddyRejected
        client = Printbuddy("http://127.0.0.1:18080", "http://127.0.0.1:18080")
        filename = "enmesh-Example-" + "d"*32 + ".gcode"
        content = b"G1 X1\n"
        digest = hashlib.sha256(content).hexdigest()
        attempts = 0
        def request(method, path, **kwargs):
            nonlocal attempts
            if method == "GET" and path == "/api/v1/library/files":
                return b"[]"
            if method == "POST":
                attempts += 1
                if attempts == 1:
                    raise PrintbuddyRejected("Printbuddy returned HTTP 400.")
                return json.dumps({"id": 12, "filename": filename}).encode()
            if method == "GET" and path == "/api/v1/library/files/12/download":
                return content
            self.fail((method, path))
        client._request = Mock(side_effect=request)
        rejected = Mock()
        with self.assertRaises(PrintbuddyRejected):
            client.save(filename, content, digest, lambda: None, lambda _: None, rejected)
        rejected.assert_called_once()
        self.assertEqual(client.save(filename, content, digest, lambda: None,
                                     lambda _: None, lambda: None)["id"], 12)
        self.assertEqual(attempts, 2)
