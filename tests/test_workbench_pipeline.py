"""Focused checks for offline artifact identity and G-code evidence."""

import json
import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from workbench.pipeline import EXPORT_SCRIPT, PipelineError, inspect_gcode, inspect_model, run_job


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.job = self.root / "job"
        self.job.mkdir()
        self.source = self.job / "source.FCStd"
        self.source.write_bytes(b"FreeCAD input bytes")
        self.profile = {"id": "test", "name": "Test profile"}
        for name in ("machine", "process", "filament"):
            path = self.root / f"{name}.json"
            path.write_text("{}", encoding="utf-8")
            self.profile[name] = str(path)
        self.freecad = self.root / "freecad"
        self.freecad.write_text(
            "#!/usr/bin/env python3\nimport os\nfrom pathlib import Path\n"
            "Path(os.environ['STL_OUTPUT']).write_bytes(b'solid sample\\nendsolid sample\\n')\n",
            encoding="utf-8",
        )
        self.freecad.chmod(0o755)
        self.orca = self.root / "orca"
        self.orca.write_text(
            "#!/usr/bin/env python3\nimport sys\nfrom pathlib import Path\n"
            "dest=Path(sys.argv[sys.argv.index('--outputdir')+1])\n"
            "(dest/'plate.gcode').write_text('; T9 comment\\nT0\\nM104 S210\\nG1 X1 E0.2\\n',encoding='utf-8')\n",
            encoding="utf-8",
        )
        self.orca.chmod(0o755)

    def run_pipeline(self):
        return run_job(self.job, self.source, self.profile, freecad=str(self.freecad), orca=str(self.orca))

    def test_orca_fractional_axis_without_leading_zero(self):
        path = self.root / "fractional.gcode"
        path.write_text("G1 X-.5 Y1.2 E.00125\n", encoding="ascii")
        self.assertEqual(inspect_gcode(path)["extrusion_move_count"], 1)

    def test_complete_job_preserves_source_and_reports_executable_commands(self):
        original = self.source.read_bytes()
        self.profile["provenance"] = {"catalog_version": "test-release"}
        result = self.run_pipeline()
        self.assertEqual(result["profile"]["provenance"], self.profile["provenance"])
        self.assertEqual(original, self.source.read_bytes())
        self.assertEqual(result["status"], "review_ready")
        self.assertEqual(result["review"]["tools"], [{"tool": 0, "first_line": 2}])
        self.assertEqual(result["review"]["temperatures"][0]["celsius"], 210)
        self.assertEqual(result, json.loads((self.job / "review.json").read_text()))
        self.assertTrue((self.job / "output.gcode").is_file())
        with self.assertRaisesRegex(PipelineError, "completed result"):
            self.run_pipeline()

    def test_inspected_mesh_slices_without_reopening_generated_document(self):
        mesh = self.job / "source.stl"
        mesh.write_bytes(b"solid inspected\nendsolid inspected\n")
        self.freecad.unlink()
        digest = hashlib.sha256(mesh.read_bytes()).hexdigest()
        result = run_job(self.job, self.source, self.profile, freecad=str(self.freecad), orca=str(self.orca),
                         inspected_mesh=mesh, expected_mesh_sha256=digest)
        self.assertEqual(result["mesh"]["sha256"], digest)
        self.assertTrue((self.job / "output.gcode").is_file())

    def test_inspected_mesh_digest_mismatch_blocks_slice(self):
        mesh = self.job / "source.stl"
        mesh.write_bytes(b"different mesh")
        with self.assertRaisesRegex(PipelineError, "changed before slicing"):
            run_job(self.job, self.source, self.profile, freecad=str(self.freecad), orca=str(self.orca),
                    inspected_mesh=mesh, expected_mesh_sha256="0" * 64)
        self.assertFalse((self.job / "output.gcode").exists())

    def test_ambiguous_slicer_output_does_not_publish_result(self):
        self.orca.write_text(
            self.orca.read_text() + "(dest/'other.gcode').write_text('T1\\n')\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(PipelineError, "2 G-code files"):
            self.run_pipeline()
        self.assertFalse((self.job / "output.gcode").exists())
        self.assertFalse((self.job / "review.json").exists())

    def test_review_reports_unknown_tool_and_temperature(self):
        path = self.root / "plain.gcode"
        path.write_text(";T1\nG1 X1 E0.2\n", encoding="utf-8")
        review = inspect_gcode(path)
        self.assertEqual(review["tools"], [])
        self.assertEqual(review["temperatures"], [])
        self.assertEqual(review["findings"][0]["level"], "unknown")

    def test_non_printing_gcode_is_rejected(self):
        path = self.root / "nonprinting.gcode"
        path.write_text(";G1 X1 E1\nM104 S210\nT0\nG1 X1\n", encoding="utf-8")
        with self.assertRaisesRegex(PipelineError, "no coordinated move"):
            inspect_gcode(path)

    def test_firmware_specific_temperature_is_identified_from_command(self):
        path = self.root / "firmware.gcode"
        path.write_text("; G9111 bedTemp=999\nG9111 bedTemp=55 extruderTemp=215\nT2 ; select tool\nG1 X1 E0.2\n", encoding="utf-8")
        review = inspect_gcode(path)
        self.assertEqual([item["celsius"] for item in review["temperatures"]], [55, 215])
        self.assertEqual(review["tools"], [{"tool": 2, "first_line": 3}])

    def test_real_boolean_cup_selects_result_and_previews_cavity(self):
        freecad_python = os.environ.get("FREECAD_TEST_PYTHON")
        freecad_lib = os.environ.get("FREECAD_TEST_LIB")
        if not freecad_python or not freecad_lib:
            self.skipTest("Set FREECAD_TEST_PYTHON and FREECAD_TEST_LIB for FreeCAD integration")
        fixture = self.root / "cup_fixture.py"
        model = self.root / "cup.FCStd"
        fixture.write_text(
            "import FreeCAD as App, Part\n"
            "d=App.newDocument('Cup')\n"
            "outer=d.addObject('Part::Cylinder','Outer');outer.Radius=18;outer.Height=24\n"
            "inner=d.addObject('Part::Cylinder','Inner');inner.Radius=16;inner.Height=21\n"
            "inner.Placement.Base=App.Vector(0,0,3)\n"
            "cup=d.addObject('Part::Cut','Cup');cup.Base=outer;cup.Tool=inner\n"
            "d.recompute()\n"
            f"d.saveAs({str(model)!r})\n",
            encoding="utf-8",
        )
        env = {**os.environ, "PYTHONPATH": freecad_lib}
        subprocess.run([freecad_python, str(fixture)], env=env, check=True, capture_output=True, text=True)
        old = os.environ.get("PYTHONPATH")
        try:
            os.environ["PYTHONPATH"] = freecad_lib
            result = inspect_model(model, freecad=freecad_python)
        finally:
            if old is None:
                os.environ.pop("PYTHONPATH", None)
            else:
                os.environ["PYTHONPATH"] = old
        self.assertEqual(result["measurements"]["width_mm"], 36)
        self.assertEqual(result["measurements"]["height_mm"], 24)
        self.assertGreater(len(result["preview"]["faces"]), 0)
        self.assertEqual(len(result["source_sha256"]), 64)
        env.update(FCAD_INPUT=str(model), STL_OUTPUT=str(self.root / "cup.stl"))
        subprocess.run([freecad_python, str(EXPORT_SCRIPT)], env=env, check=True, capture_output=True, text=True)
        self.assertGreater((self.root / "cup.stl").stat().st_size, 1000)

    def test_complex_preview_keeps_measurements_and_independent_solid_fails(self):
        freecad_python = os.environ.get("FREECAD_TEST_PYTHON")
        freecad_lib = os.environ.get("FREECAD_TEST_LIB")
        if not freecad_python or not freecad_lib:
            self.skipTest("Set FreeCAD test paths for integration")
        source = """
from types import SimpleNamespace
from unittest.mock import patch
import FreeCAD as App
import Part
from workbench import export_model

doc = App.newDocument("Fixture")
first = doc.addObject("Part::Feature", "First")
first.Shape = Part.makeBox(3, 3, 3)
second = doc.addObject("Part::Feature", "Second")
second.Shape = Part.makeBox(2, 2, 2)
doc.recompute()
try:
    export_model.printable_object(doc)
except ValueError as error:
    assert "one top-level solid" in str(error)
else:
    raise AssertionError("Independent solids accepted")
with patch.object(export_model.MeshPart, "meshFromShape", return_value=SimpleNamespace(CountFacets=2501)):
    result = export_model.preview(first.Shape)
    assert result["preview"] is None
    assert result["measurements"]["width_mm"] == 3
"""
        env = {**os.environ, "PYTHONPATH": freecad_lib}
        result = subprocess.run([freecad_python, "-c", source], cwd=EXPORT_SCRIPT.parent.parent,
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_freecad_body_exports_only_finished_shape(self):
        freecad_python = os.environ.get("FREECAD_TEST_PYTHON")
        freecad_lib = os.environ.get("FREECAD_TEST_LIB")
        if not freecad_python or not freecad_lib:
            self.skipTest("Set FREECAD_TEST_PYTHON and FREECAD_TEST_LIB for the FreeCAD integration test")
        env = os.environ.copy()
        env["PYTHONPATH"] = freecad_lib
        create = self.root / "create.py"
        create.write_text(
            "import FreeCAD as App, Part, Sketcher\n"
            "from FreeCAD import Vector\n"
            "d=App.newDocument('BodyFixture')\n"
            "b=d.addObject('PartDesign::Body','Body')\n"
            "s=d.addObject('Sketcher::SketchObject','Sketch')\n"
            "b.addObject(s)\n"
            "p=[(0,0),(20,0),(20,20),(0,20)]\n"
            "for i in range(4):\n"
            " a,c=p[i],p[(i+1)%4]\n"
            " s.addGeometry(Part.LineSegment(Vector(a[0],a[1],0),Vector(c[0],c[1],0)),False)\n"
            "pad=b.newObject('PartDesign::Pad','Pad')\n"
            "pad.Profile=s\n"
            "pad.Length=10\n"
            "b.Tip=pad\n"
            "d.recompute()\n"
            f"d.saveAs({str(self.root / 'body.FCStd')!r})\n"
            "extra=d.addObject('Part::Feature','OtherSolid')\n"
            "extra.Shape=Part.makeBox(3,3,3)\n"
            "d.recompute()\n"
            f"d.saveAs({str(self.root / 'ambiguous.FCStd')!r})\n"
            "App.closeDocument(d.Name)\n",
            encoding="utf-8",
        )
        subprocess.run([freecad_python, str(create)], env=env, check=True, capture_output=True, text=True)
        env["FCAD_INPUT"] = str(self.root / "body.FCStd")
        env["STL_OUTPUT"] = str(self.root / "body.stl")
        subprocess.run([freecad_python, str(EXPORT_SCRIPT)], env=env, check=True, capture_output=True, text=True)
        mesh = subprocess.run(
            [freecad_python, "-c", "import FreeCAD,Mesh; m=Mesh.Mesh(" + repr(str(self.root / "body.stl")) + "); print(m.CountFacets,m.BoundBox.XLength,m.BoundBox.YLength,m.BoundBox.ZLength)"],
            env=env, check=True, capture_output=True, text=True,
        )
        self.assertEqual(mesh.stdout.strip(), "12 20.0 20.0 10.0")
        env["FCAD_INPUT"] = str(self.root / "ambiguous.FCStd")
        ambiguous = subprocess.run([freecad_python, str(EXPORT_SCRIPT)], env=env, capture_output=True, text=True)
        self.assertNotEqual(ambiguous.returncode, 0)
        self.assertIn("one top-level solid", ambiguous.stderr)


if __name__ == "__main__":
    unittest.main()
