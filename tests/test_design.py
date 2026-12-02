"""Real FreeCAD checks for the editable plate generator."""

from __future__ import annotations

import math
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench.design import DesignError, build_revision, validate_parameters

FREECAD = os.environ.get("FREECAD_TEST_PYTHON", "")
FREECAD_LIB = os.environ.get("FREECAD_TEST_LIB", "")


def params(**changes: float) -> dict:
    values = {
        "length_mm": 60,
        "width_mm": 24,
        "thickness_mm": 4,
        "hole_count": 2,
        "hole_diameter_mm": 4,
        "hole_spacing_mm": 40,
    }
    values.update(changes)
    return values


def inspect_document(path: Path) -> None:
    env = os.environ.copy()
    env["PYTHONPATH"] = FREECAD_LIB + os.pathsep + env.get("PYTHONPATH", "")
    script = (
        "import FreeCAD as App, sys\n"
        "d=App.openDocument(sys.argv[1])\n"
        "assert d.PlateBody.TypeId == 'PartDesign::Body'\n"
        "assert d.PlateOutline.TypeId == 'Sketcher::SketchObject'\n"
        "assert d.PlateThickness.TypeId == 'PartDesign::Pad'\n"
        "assert d.PlateBody.Shape.isValid() and len(d.PlateBody.Shape.Solids)==1\n"
        "assert d.PlateBody.Shape.Volume > 0\n"
        "App.closeDocument(d.Name)\n"
    )
    process = subprocess.run([FREECAD, "-c", script, str(path)], env=env, capture_output=True, text=True, check=False)
    if process.returncode:
        raise AssertionError(process.stderr or process.stdout)


class PlateDesignTests(unittest.TestCase):
    def test_invalid_geometry(self) -> None:
        invalid = (
            {"length_mm": float("nan")},
            {"thickness_mm": 0},
            {"hole_count": 1},
            {"hole_count": True},
            {"hole_spacing_mm": 3},
            {"hole_spacing_mm": 55},
            {"hole_diameter_mm": 21},
            {"hole_count": 0},
        )
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(DesignError):
                validate_parameters(params(**changes))

    def test_builder_does_not_receive_provider_key(self) -> None:
        def inspect_run(*args: object, **kwargs: object) -> None:
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            raise OSError("intentionally stopped")

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {"OPENAI_API_KEY": "test-only-key"}),
            patch("workbench.design.subprocess.run", side_effect=inspect_run),
            self.assertRaisesRegex(DesignError, "intentionally stopped"),
        ):
            build_revision(Path(directory), params(), freecad="freecadcmd")

    @unittest.skipUnless(Path(FREECAD).is_file(), "FreeCAD is not installed")
    def test_real_freecad_two_hole_revision(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.dict(os.environ, {"PYTHONPATH": FREECAD_LIB}):
                measured = build_revision(folder, params(), freecad=FREECAD)
            self.assertTrue(measured["valid_solid"])
            self.assertEqual(measured["hole_count"], 2)
            self.assertEqual(measured["centers_mm"], [[10.0, 12.0], [50.0, 12.0]])
            self.assertEqual(measured["hole_diameter_mm"], 4)
            self.assertEqual(measured["hole_spacing_mm"], 40)
            self.assertAlmostEqual(measured["volume_mm3"], 60 * 24 * 4 - 2 * math.pi * 2**2 * 4)
            inspect_document(folder / "model.FCStd")

    @unittest.skipUnless(Path(FREECAD).is_file(), "FreeCAD is not installed")
    def test_real_freecad_no_holes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.dict(os.environ, {"PYTHONPATH": FREECAD_LIB}):
                measured = build_revision(
                    folder, params(hole_count=0, hole_diameter_mm=0, hole_spacing_mm=0), freecad=FREECAD
                )
            self.assertEqual(measured["centers_mm"], [])
            self.assertAlmostEqual(measured["volume_mm3"], 60 * 24 * 4)
            inspect_document(folder / "model.FCStd")


if __name__ == "__main__":
    unittest.main()


class CupDesignTests(unittest.TestCase):
    def test_cup_dimensions_reject_unprintable_geometry(self) -> None:
        cup = {"shape": "cup", "outer_diameter_mm": 36, "height_mm": 24,
               "wall_thickness_mm": 2, "base_thickness_mm": 3}
        for edit in ({"wall_thickness_mm": 17}, {"base_thickness_mm": 24},
                     {"height_mm": 0}, {"outer_diameter_mm": float("nan")}):
            with self.subTest(edit=edit), self.assertRaises(DesignError):
                validate_parameters({**cup, **edit})

    @unittest.skipUnless(Path(FREECAD).is_file(), "FreeCAD is not installed")
    def test_real_editable_cup_and_height_revision(self) -> None:
        for height in (24, 30):
            cup = {"shape": "cup", "outer_diameter_mm": 36, "height_mm": height,
                   "wall_thickness_mm": 2, "base_thickness_mm": 3}
            with tempfile.TemporaryDirectory() as directory:
                folder = Path(directory)
                with patch.dict(os.environ, {"PYTHONPATH": FREECAD_LIB}):
                    measured = build_revision(folder, cup, freecad=FREECAD)
                self.assertEqual(measured["inner_diameter_mm"], 32)
                self.assertEqual(measured["inner_depth_mm"], height - 3)
                self.assertAlmostEqual(measured["volume_mm3"],
                                       math.pi * (18**2 * height - 16**2 * (height - 3)))
                env = {**os.environ, "PYTHONPATH": FREECAD_LIB}
                script = """
import FreeCAD as App, sys
d=App.openDocument(sys.argv[1])
assert d.CupBody.TypeId=='PartDesign::Body'
assert d.OverallHeight.TypeId=='PartDesign::Pad'
assert d.OpenCavity.TypeId=='PartDesign::Pocket'
assert len(d.CupBody.Shape.Solids)==1
"""
                check = subprocess.run([FREECAD, "-c", script, str(folder / "model.FCStd")],
                                       env=env, capture_output=True, text=True)
                self.assertEqual(check.returncode, 0, check.stderr)
