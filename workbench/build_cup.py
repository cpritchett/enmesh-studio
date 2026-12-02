"""FreeCAD subprocess for an editable open cylindrical cup."""

import json
import math
import sys
from pathlib import Path

import FreeCAD as App
import Part
import Sketcher  # noqa: F401 - registers sketch objects in FreeCAD


def build(parameters: dict, output: Path) -> dict:
    diameter = parameters["outer_diameter_mm"]
    height = parameters["height_mm"]
    wall = parameters["wall_thickness_mm"]
    base = parameters["base_thickness_mm"]
    outer_radius = diameter / 2
    inner_radius = outer_radius - wall
    document = App.newDocument("Cup")
    try:
        body = document.addObject("PartDesign::Body", "CupBody")
        outline = document.addObject("Sketcher::SketchObject", "OuterDiameter")
        body.addObject(outline)
        outline.addGeometry(Part.Circle(App.Vector(0, 0, 0), App.Vector(0, 0, 1), outer_radius), False)
        document.recompute()
        pad = body.newObject("PartDesign::Pad", "OverallHeight")
        pad.Profile = outline
        pad.Length = height
        document.recompute()
        cavity = body.newObject("Sketcher::SketchObject", "InnerDiameter")
        cavity.Placement.Base = App.Vector(0, 0, height)
        cavity.addGeometry(Part.Circle(App.Vector(0, 0, 0), App.Vector(0, 0, 1), inner_radius), False)
        document.recompute()
        pocket = body.newObject("PartDesign::Pocket", "OpenCavity")
        pocket.Profile = cavity
        pocket.Length = height - base
        document.recompute()
        shape = body.Shape
        bounds = shape.BoundBox
        expected_volume = math.pi * (outer_radius ** 2 * height - inner_radius ** 2 * (height - base))
        if (shape.isNull() or not shape.isValid() or len(shape.Solids) != 1
                or abs(shape.Volume - expected_volume) > max(1e-5, expected_volume * 1e-7)):
            raise ValueError("FreeCAD did not build the requested cup cavity.")
        walls = sorted((face for face in shape.Faces if isinstance(face.Surface, Part.Cylinder)),
                       key=lambda face: face.Surface.Radius)
        if len(walls) != 2:
            raise ValueError("FreeCAD did not measure both cup walls.")
        inner, outer = walls
        measured = {
            "shape": "cup",
            "outer_diameter_mm": 2 * outer.Surface.Radius,
            "height_mm": bounds.ZLength,
            "wall_thickness_mm": outer.Surface.Radius - inner.Surface.Radius,
            "base_thickness_mm": inner.BoundBox.ZMin - bounds.ZMin,
            "inner_diameter_mm": 2 * inner.Surface.Radius,
            "inner_depth_mm": inner.BoundBox.ZLength,
            "volume_mm3": shape.Volume,
            "valid_solid": True,
        }
        for key in ("outer_diameter_mm", "height_mm", "wall_thickness_mm", "base_thickness_mm"):
            if abs(measured[key] - parameters[key]) > 1e-6:
                raise ValueError("The measured cup dimensions differ from the request.")
        document.saveAs(str(output))
        return measured
    finally:
        App.closeDocument(document.Name)


if __name__ == "__main__":
    request, model, measurements = map(Path, sys.argv[1:4])
    evidence = build(json.loads(request.read_text(encoding="utf-8")), model)
    measurements.write_text(json.dumps(evidence, sort_keys=True), encoding="utf-8")
