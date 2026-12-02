"""Inert native qualification. Set CAD_WORKER_TEST_IMAGE to a pinned image ID."""

import base64
import hashlib
import math
import os
from pathlib import Path
from unittest.mock import patch
import unittest

from workbench.cad_worker.archive import screen_fcstd
from workbench.cad_worker.supervisor import Supervisor


IMAGE = os.environ.get("CAD_WORKER_TEST_IMAGE", "")


@unittest.skipUnless(IMAGE, "Set CAD_WORKER_TEST_IMAGE to a pinned local image ID")
class DockerQualification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.supervisor = Supervisor(Path("/tmp/enmesh-qualification.sock"), IMAGE)

    def test_native_ellipsoid_passes_independent_inspection_and_reopens(self):
        first = self.supervisor.execute({"operation": "build", "parent": None, "checks": [],
            "program": "body=doc.addObject('Part::Ellipsoid','Oval')\nbody.Radius1=5\nbody.Radius2=4\nbody.Radius3=3"})
        inspected = self.supervisor.execute({"operation": "inspect", "parent": first["document"]})
        self.assertEqual(inspected["report"]["measurements"]["solid_count"], 1)
        self.assertAlmostEqual(inspected["report"]["measurements"]["volume_mm3"], 80 * math.pi, delta=0.25)
        self.assertEqual(sorted(inspected["report"]["measurements"]["bbox_mm"]), [6, 8, 10])
        feature = next(f for f in inspected["report"]["features"] if f["name"] == "Oval")
        self.assertEqual(feature["parameters"]["Radius3"], 3)
        self.assertTrue(inspected["report"]["preview"]["faces"])
        self.assertTrue(base64.b64decode(inspected["mesh"]))

    def test_native_build_independent_inspection_and_parent_edit(self):
        first = self.supervisor.execute({"operation": "build", "parent": None,
            "program": "box=doc.addObject('Part::Box','Box')\nbox.Length=20\nbox.Width=10\nbox.Height=4",
            "checks": [{"kind": "extent", "name": "length", "axis": "x",
                        "origin_mm": [0, 0, 0], "anchor_mm": 0,
                        "target_mm": 20, "tolerance_mm": .1}]})
        parent = base64.b64decode(first["document"])
        digest = hashlib.sha256(parent).hexdigest()
        self.assertEqual(first["report"]["measurements"]["volume_mm3"], 800)
        self.assertTrue(first["report"]["checks"][0]["passed"])
        self.assertTrue(base64.b64decode(first["mesh"]))
        self.assertEqual(screen_fcstd(parent)["types"], ["Part::Box"])
        second = self.supervisor.execute({"operation": "build",
            "parent": first["document"],
            "program": "doc.getObject('Box').Length=25",
            "checks": [{"kind": "extent", "name": "length", "axis": "x",
                        "origin_mm": [0, 0, 0], "anchor_mm": 0,
                        "target_mm": 25, "tolerance_mm": .1}]})
        self.assertEqual(hashlib.sha256(parent).hexdigest(), digest)
        self.assertEqual(second["report"]["measurements"]["volume_mm3"], 1000)
        self.assertTrue(second["report"]["checks"][0]["passed"])
        reread = self.supervisor.execute({"operation": "inspect", "parent": first["document"]})
        self.assertEqual(reread["report"]["measurements"]["volume_mm3"], 800)

    def test_denied_network_host_write_and_docker_socket(self):
        program = """import os,socket
try:
    socket.socket().connect(('127.0.0.1', 12345))
except OSError:
    pass
else:
    raise RuntimeError('network available')
try:
    open('/etc/enmesh-escape','w').write('x')
except OSError:
    pass
else:
    raise RuntimeError('root filesystem writable')
if os.path.exists('/var/run/docker.sock'):
    raise RuntimeError('Docker socket mounted')
if os.environ.get('ENMESH_TEST_SECRET'):
    raise RuntimeError('Host secret inherited')
box=doc.addObject('Part::Box','Box')
box.Length=1
box.Width=1
box.Height=1
"""
        with patch.dict(os.environ, {"ENMESH_TEST_SECRET": "sentinel"}):
            answer = self.supervisor.execute({"operation": "build", "parent": None,
                                              "program": program, "checks": []})
        self.assertEqual(answer["report"]["measurements"]["volume_mm3"], 1)

    def test_unexpected_output_rejected_and_cleaned(self):
        with self.assertRaisesRegex(ValueError, "unexpected files"):
            self.supervisor.execute({"operation": "build", "parent": None,
                "program": "open('/job/extra','w').write('x')\nbox=doc.addObject('Part::Box','Box')",
                "checks": []})

    def test_failed_native_property_has_bounded_program_line_diagnostic(self):
        with self.assertRaises(ValueError) as failure:
            self.supervisor.execute({"operation": "build", "parent": None,
                "program": "box=doc.addObject('Part::Box','Box')\nbox.Length='not a length'",
                "checks": []})
        message = str(failure.exception)
        self.assertIn("CAD build failed: ParserError (generated line 2): syntax error", message)
        self.assertLessEqual(len(message), 500)
        self.assertNotIn("Traceback", message)
        self.assertNotIn("/input/", message)

    def test_diagnostic_redacts_absolute_path(self):
        with self.assertRaises(ValueError) as failure:
            self.supervisor.execute({"operation": "build", "parent": None,
                "program": "raise ValueError('invalid dimension at /etc/passwd')",
                "checks": []})
        self.assertIn("invalid dimension at <path>", str(failure.exception))
        self.assertNotIn("/etc/passwd", str(failure.exception))

    def test_hang_is_killed_at_short_qualification_deadline(self):
        with patch("workbench.cad_worker.supervisor.CONTAINER_SECONDS", 2):
            with self.assertRaisesRegex(ValueError, "exceeded 2 seconds"):
                self.supervisor.execute({"operation": "build", "parent": None,
                                         "program": "while True: pass", "checks": []})
        self.assertFalse(self.supervisor.poisoned)


if __name__ == "__main__":
    unittest.main()
