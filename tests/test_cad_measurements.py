"""Hand-written saved-shape probes using a local FreeCAD Python runtime."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MAC_PYTHON = Path("/Applications/FreeCAD.app/Contents/Resources/bin/python")
MAC_LIB = Path("/Applications/FreeCAD.app/Contents/Resources/lib")


class GeometricMeasurementTests(unittest.TestCase):
    def test_saved_cup_and_bore_witnesses(self):
        python = Path(os.environ.get("FREECAD_TEST_PYTHON", str(MAC_PYTHON)))
        library = Path(os.environ.get("FREECAD_TEST_LIB", str(MAC_LIB)))
        if not python.is_file() or not library.is_dir():
            self.skipTest("Local FreeCAD Python and library are unavailable")
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "fixture.py"
            model = Path(folder) / "fixture.FCStd"
            bore_model = Path(folder) / "bore.FCStd"
            union_model = Path(folder) / "union.FCStd"
            source.write_text("""
import json
import FreeCAD as App
import Part
from workbench.cad_worker.measurements import check_dimensions
v = App.Vector
doc = App.newDocument('Fixture')
body = doc.addObject('PartDesign::Body', 'Body')
base = doc.addObject('PartDesign::Feature', 'HandBuiltCup')
body.addObject(base)
cup = Part.makeBox(20, 20, 10).cut(Part.makeBox(16, 16, 8, v(2, 2, 2)))
base.Shape = cup
doc.recompute()
doc.saveAs(__MODEL_PATH__)
App.closeDocument(doc.Name)
opened = App.openDocument(__MODEL_PATH__)
shape = opened.getObject('HandBuiltCup').Shape
def check(name, kind, axis, origin, anchor, target):
    return dict(name=name, kind=kind, axis=axis, origin_mm=origin,
                anchor_mm=anchor, target_mm=target, tolerance_mm=0.05)
requests = [
    check('outer width', 'extent', 'x', [0, 0, 0], 0, 20),
    check('floor', 'material_span', 'z', [10, 10, 1], 1, 2),
    check('left wall', 'material_span', 'x', [1, 10, 5], 1, 2),
    check('opening', 'void_span', 'x', [10, 10, 5], 10, 16),
    check('wrong face', 'void_span', 'x', [10, 1, 5], 10, 16),
]
cup_checks = check_dimensions(shape, {}, requests)
App.closeDocument(opened.Name)
bore_doc = App.newDocument('BoreFixture')
bore_body = bore_doc.addObject('PartDesign::Body', 'BoreBody')
bore = bore_doc.addObject('PartDesign::Feature', 'HandBuiltBore')
bore_body.addObject(bore)
bore.Shape = Part.makeBox(20, 20, 5).cut(Part.makeCylinder(3, 5, v(10, 10, 0)))
bore_doc.recompute()
bore_doc.saveAs(__BORE_PATH__)
App.closeDocument(bore_doc.Name)
reopened_bore = App.openDocument(__BORE_PATH__)
bore_shape = reopened_bore.getObject('HandBuiltBore').Shape
bore_checks = check_dimensions(bore_shape, {}, [
    check('bore diameter', 'void_span', 'x', [10, 10, 2.5], 10, 6),
    check('unrelated face', 'void_span', 'x', [10, 2, 2.5], 10, 6),
])
App.closeDocument(reopened_bore.Name)
union_doc = App.newDocument('UnionFixture')
plate = union_doc.addObject('Part::Box', 'Plate')
plate.Length, plate.Width, plate.Height = 20, 20, 2
riser = union_doc.addObject('Part::Box', 'Riser')
riser.Length, riser.Width, riser.Height = 4, 4, 6
riser.Placement.Base = v(8, 8, 2)
union = union_doc.addObject('Part::Fuse', 'Union')
union.Base, union.Tool = plate, riser
decoy = union_doc.addObject('Part::Box', 'Decoy')
decoy.Length, decoy.Width, decoy.Height = 20, 20, 2
decoy.Placement.Base = v(30, 0, 0)
union_doc.recompute()
union_doc.saveAs(__UNION_PATH__)
App.closeDocument(union_doc.Name)
reopened_union = App.openDocument(__UNION_PATH__)
union_shape = reopened_union.getObject('Union').Shape
def extent(name, kind, feature, target):
    return dict(name=name, kind=kind, axis='z', feature_name=feature,
                origin_mm=[0, 0, 0], anchor_mm=0, target_mm=target, tolerance_mm=0.05)
union_checks = check_dimensions(union_shape, {}, [
    extent('whole height', 'extent', '', 8),
    extent('plate thickness', 'feature_extent', 'Plate', 2),
    extent('riser height', 'feature_extent', 'Riser', 6),
    extent('unrelated object', 'feature_extent', 'Decoy', 2),
    extent('invalid name', 'feature_extent', 'NoSuchFeature', 2),
], doc=reopened_union, final_tip='Union')
App.closeDocument(reopened_union.Name)
print(json.dumps(cup_checks + bore_checks + union_checks))
""".replace("__MODEL_PATH__", repr(str(model)))
               .replace("__BORE_PATH__", repr(str(bore_model)))
               .replace("__UNION_PATH__", repr(str(union_model))), encoding="utf-8")
            env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(library), str(ROOT)))}
            result = subprocess.run([str(python), str(source)], env=env, text=True,
                                    capture_output=True, check=True, timeout=30)
            checks = json.loads(result.stdout.strip().splitlines()[-1])
            self.assertEqual([item["passed"] for item in checks],
                             [True, True, True, True, False, True, False, True, True, True, False, False])
            self.assertEqual(checks[1]["witness"]["from_mm"], 0)
            self.assertEqual(checks[3]["witness"]["material_intervals_mm"], [[0, 2], [18, 20]])
            self.assertIn("bounded void", checks[4]["reason"])
            self.assertEqual(checks[5]["measured_mm"], 6)
            self.assertEqual(checks[8]["scope"], "contributing_feature")
            self.assertEqual(checks[8]["witness"]["object_name"], "Plate")
            self.assertEqual(checks[8]["measured_mm"], 2)
            self.assertEqual(checks[7]["scope"], "final_solid")
            self.assertIn("does not contribute", checks[10]["reason"])


if __name__ == "__main__":
    unittest.main()
