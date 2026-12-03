"""Native geometry helper checks with a real FreeCAD save and passive reopen."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from workbench.adviser import _editable_report_error
from workbench.cad_worker.archive import screen_fcstd
from workbench.cad_worker.modeling import MODELING_PRELUDE

ROOT = Path(__file__).resolve().parents[1]
MAC_FREECAD = Path("/Applications/FreeCAD.app/Contents/Resources")


class NativeModelingTests(unittest.TestCase):
    def test_helper_shapes_survive_screen_and_reopen(self):
        freecad_python = Path(os.environ.get("FREECAD_PYTHON", MAC_FREECAD / "bin/python"))
        freecad_lib = Path(os.environ.get("FREECAD_LIB", MAC_FREECAD / "lib"))
        if not freecad_python.is_file() or not freecad_lib.is_dir():
            self.skipTest("The FreeCAD Python runtime is unavailable")
        module_dir = freecad_lib.parent / "Mod"
        env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT), str(freecad_lib), str(module_dir)))}
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            build_script = folder / "build.py"
            build_script.write_text(
                "import FreeCAD as App, Part, Sketcher, PartDesign, math\n"
                + MODELING_PRELUDE
                + """
from pathlib import Path
folder = Path(__file__).parent
for plane in ('XY', 'XZ', 'YZ'):
    doc = App.newDocument('NativeLoft')
    body = loft_round('Stem', plane, [(0, 0, 0, 3), (7, 1, 0, 4), (15, 3, 1, 2)])
    assert body.TypeId == 'PartDesign::Body' and body.Shape.isValid()
    section = doc.getObject("StemSection")
    set_round_section_radius(section, 5.5)
    doc.recompute()
    assert section.Geometry[0].Radius == 5.5 and body.Shape.isValid()
    doc.saveAs(str(folder / ('loft_' + plane + '.FCStd')))
    App.closeDocument(doc.Name)
    doc = App.newDocument('NativePolygon')
    body = extrude_polygon('Foot', plane, [(0, 0), (10, 0), (10, 3), (5, 3), (5, 8), (0, 8)], 3)
    assert body.TypeId == 'PartDesign::Body' and body.Shape.isValid()
    doc.saveAs(str(folder / ('polygon_' + plane + '.FCStd')))
    App.closeDocument(doc.Name)
    doc = App.newDocument('NativePolygonLoft')
    body = loft_polygon('Hull', plane, [
        (0, [(-10, -5), (10, -5), (10, -1), (4, -1), (4, 5), (-10, 5)]),
        (6, [(-9, -4), (9, -4), (9, 0), (3, 0), (3, 4), (-9, 4)]),
        (12, [(-6, -3), (6, -3), (6, 1), (2, 1), (2, 3), (-6, 3)])])
    assert body.TypeId == 'PartDesign::Body' and body.Shape.isValid()
    doc.saveAs(str(folder / ('polygon_loft_' + plane + '.FCStd')))
    App.closeDocument(doc.Name)
doc = App.newDocument('SmoothLoft')
loft_round('Hull', 'XY', [(0, 0, 0, 3), (8, 0, 0, 3)], ruled=False)
doc.saveAs(str(folder / 'smooth.FCStd'))
App.closeDocument(doc.Name)
doc = App.newDocument('SmoothPolygonLoft')
loft_polygon('Hull', 'XY', [
    (0, [(-5, -4), (5, -4), (5, 4), (-5, 4)]),
    (8, [(-4, -3), (4, -3), (4, 3), (-4, 3)])], ruled=False)
doc.saveAs(str(folder / 'smooth_polygon.FCStd'))
App.closeDocument(doc.Name)
doc = App.newDocument('InvalidSections')
bad_sections = [
    [(0, [(0, 0), (4, 0), (0, 4)]), (5, [(0, 0), (4, 0), (4, 4), (0, 4)])],
    [(0, [(0, 0), (4, 0), (0, 4)]), (5, [(0, 0), (0, 4), (4, 0)])],
    [(0, [(0, 0), (4, 0), (0, 4)]), (0, [(0, 0), (4, 0), (0, 4)])],
]
for sections in bad_sections:
    try:
        loft_polygon('Invalid', 'XY', sections)
        raise AssertionError('The invalid loft was accepted')
    except ValueError:
        pass
assert not doc.Objects
App.closeDocument(doc.Name)
doc = App.newDocument('FusedBodies')
stem = loft_round('Stem', 'XY', [(0, 0, 0, 3), (8, 0, 0, 4)])
foot = extrude_polygon('Foot', 'XY', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 2)
fused = doc.addObject('Part::MultiFuse', 'Result')
fused.Shapes = [stem, foot]
doc.recompute()
assert fused.Shape.isValid() and len(fused.Shape.Solids) == 1
doc.saveAs(str(folder / 'fused.FCStd'))
App.closeDocument(doc.Name)
""", encoding="utf-8")
            built = subprocess.run([str(freecad_python), str(build_script)], env=env,
                                   capture_output=True, text=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stderr)
            files = sorted(folder.glob("*.FCStd"))
            self.assertEqual(len(files), 12)
            for path in files:
                with self.subTest(archive=path.name):
                    screen_fcstd(path.read_bytes())
            inspect_script = folder / "inspect.py"
            inspect_script.write_text("""
import json, sys
from pathlib import Path
import FreeCAD as App, Part, Sketcher, PartDesign, Mesh
from workbench.cad_worker.audit import passive_reopen_guard
from workbench.cad_worker.inside import _selected, _features, _preview
results = {}
for path in sys.argv[1:]:
    with passive_reopen_guard():
        doc = App.openDocument(path)
    doc.recompute()
    selected = _selected(doc)
    shape = selected.Shape
    results[path] = {'valid': shape.isValid(), 'solids': len(shape.Solids),
                     'bbox': [shape.BoundBox.XLength, shape.BoundBox.YLength, shape.BoundBox.ZLength],
                     'report': {'preview': _preview(shape), 'features': _features(doc),
                                'final_feature': selected.Name,
                                'final_tip': getattr(getattr(selected, 'Tip', None), 'Name', selected.Name)}}
    App.closeDocument(doc.Name)
Path(__file__).with_name('results.json').write_text(json.dumps(results))
""", encoding="utf-8")
            inspected = subprocess.run([str(freecad_python), str(inspect_script), *(str(path) for path in files)],
                                       env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(inspected.returncode, 0, inspected.stderr)
            results = json.loads((folder / "results.json").read_text())
            for path in files:
                with self.subTest(reopened=path.name):
                    observed = results[str(path)]
                    self.assertTrue(observed["valid"])
                    self.assertEqual(observed["solids"], 1)
                    self.assertIsNone(_editable_report_error(observed["report"]))
            for plane, axis in (("XY", 2), ("XZ", 1), ("YZ", 0)):
                self.assertAlmostEqual(results[str(folder / f"polygon_{plane}.FCStd")]["bbox"][axis], 3)
                self.assertAlmostEqual(results[str(folder / f"loft_{plane}.FCStd")]["bbox"][axis], 15)
                self.assertAlmostEqual(results[str(folder / f"polygon_loft_{plane}.FCStd")]["bbox"][axis], 12)

    def test_joint_probe_reports_overlap_and_one_closest_pair(self):
        freecad_python = Path(os.environ.get("FREECAD_PYTHON", MAC_FREECAD / "bin/python"))
        freecad_lib = Path(os.environ.get("FREECAD_LIB", MAC_FREECAD / "lib"))
        if not freecad_python.is_file() or not freecad_lib.is_dir():
            self.skipTest("The FreeCAD Python runtime is unavailable")
        env = {**os.environ, "PYTHONPATH": os.pathsep.join((
            str(ROOT), str(freecad_lib), str(freecad_lib.parent / "Mod")))}
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            script = folder / "joints.py"
            script.write_text(
                "import FreeCAD as App, Part, Sketcher, PartDesign, math, json\n"
                + MODELING_PRELUDE
                + """
from pathlib import Path
from workbench.cad_worker.audit import passive_reopen_guard
folder = Path(__file__).parent
doc = App.newDocument('Joints')
for name, x, radius in [('Fixed', 0, 5), ('Overlap', 7, 4), ('Tangent', 9, 4), ('Gap', 12, 4)]:
    sphere = doc.addObject('Part::Sphere', name)
    sphere.Radius = radius
    sphere.Placement.Base = App.Vector(x, 0, 0)
doc.recompute()
path = folder / 'joints.FCStd'
doc.saveAs(str(path))
App.closeDocument(doc.Name)
with passive_reopen_guard():
    doc = App.openDocument(str(path))
fixed = doc.getObject('Fixed')
results = {'overlap': require_joint(fixed, doc.getObject('Overlap'))}
for name in ('Tangent', 'Gap'):
    try:
        require_joint(fixed, doc.getObject(name))
        raise AssertionError('The disconnected joint was accepted')
    except ValueError as error:
        results[name] = str(error)
joined = fuse_parts("Grouped", [doc.getObject('Overlap'), fixed])
assert joined.TypeId == 'Part::MultiFuse' and len(joined.Shape.Solids) == 1
try:
    fuse_parts("Split", [doc.getObject('Gap'), fixed])
    raise AssertionError("Disconnected union was accepted")
except ValueError as e:
    results['group_gap'] = str(e)
(folder / 'joints.json').write_text(json.dumps(results))
App.closeDocument(doc.Name)
""", encoding="utf-8")
            result = subprocess.run([str(freecad_python), str(script)], env=env,
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            screen_fcstd((folder / "joints.FCStd").read_bytes())
            observed = json.loads((folder / "joints.json").read_text())
            self.assertGreater(observed["overlap"], 0)
            self.assertIn("2 solids", observed["group_gap"])
            self.assertIn("3.000 mm", observed["group_gap"])
            self.assertIn("Joint Fixed to Tangent", observed["Tangent"])
            self.assertIn("gap 0.000 mm", observed["Tangent"])
            self.assertIn("Joint Fixed to Gap", observed["Gap"])
            self.assertIn("gap 3.000 mm", observed["Gap"])
            for name in ("Tangent", "Gap"):
                self.assertEqual(observed[name].count("("), 2)
                self.assertLess(len(observed[name]), 200)


if __name__ == "__main__":
    unittest.main()
