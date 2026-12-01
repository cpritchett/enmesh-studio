"""FreeCAD subprocess: build and measure an editable plate document."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import FreeCAD as App
import Part
import Sketcher  # noqa: F401 - registers sketch objects in FreeCAD


def _measure(shape: object, requested_count: int) -> dict:
    if shape.isNull() or not shape.isValid() or len(shape.Solids) != 1:
        raise ValueError("The result must be one valid solid.")
    bounds = shape.BoundBox
    cylinders = []
    for face in shape.Faces:
        surface = face.Surface
        if isinstance(surface, Part.Cylinder):
            center = surface.Center
            cylinders.append((float(center.x), float(center.y), float(surface.Radius)))
    cylinders.sort()
    if len(cylinders) != requested_count:
        raise ValueError("The measured hole count differs from the request.")
    diameter = 2 * cylinders[0][2] if cylinders else 0.0
    if cylinders and any(abs(2 * item[2] - diameter) > 1e-6 for item in cylinders):
        raise ValueError("The measured hole diameters differ.")
    length = float(bounds.XLength)
    width = float(bounds.YLength)
    thickness = float(bounds.ZLength)
    spacing = cylinders[1][0] - cylinders[0][0] if len(cylinders) == 2 else 0.0
    expected_volume = length * width * thickness - requested_count * math.pi * (diameter / 2) ** 2 * thickness
    if abs(shape.Volume - expected_volume) > max(1e-5, expected_volume * 1e-7):
        raise ValueError("The holes are not through the complete plate.")
    return {
        "length_mm": length,
        "width_mm": width,
        "thickness_mm": thickness,
        "hole_count": len(cylinders),
        "hole_diameter_mm": diameter,
        "hole_spacing_mm": spacing,
        "centers_mm": [[x - bounds.XMin, y - bounds.YMin] for x, y, _ in cylinders],
        "volume_mm3": float(shape.Volume),
        "valid_solid": True,
    }


def build(parameters: dict, output: Path) -> dict:
    length = parameters["length_mm"]
    width = parameters["width_mm"]
    thickness = parameters["thickness_mm"]
    diameter = parameters["hole_diameter_mm"]
    spacing = parameters["hole_spacing_mm"]
    count = parameters["hole_count"]
    document = App.newDocument("Plate")
    try:
        body = document.addObject("PartDesign::Body", "PlateBody")
        body.Label = "Plate"
        outline = document.addObject("Sketcher::SketchObject", "PlateOutline")
        body.addObject(outline)
        outline.Label = "Plate outline (length and width)"
        corners = ((0, 0), (length, 0), (length, width), (0, width))
        for index, start in enumerate(corners):
            end = corners[(index + 1) % 4]
            outline.addGeometry(
                Part.LineSegment(App.Vector(start[0], start[1], 0), App.Vector(end[0], end[1], 0)), False
            )
        document.recompute()
        pad = body.newObject("PartDesign::Pad", "PlateThickness")
        pad.Label = "Plate thickness"
        pad.Profile = outline
        pad.Length = thickness
        document.recompute()
        if count == 2:
            circles = body.newObject("Sketcher::SketchObject", "HoleLayout")
            circles.Label = "Hole centers and diameter"
            circles.Placement.Base = App.Vector(0, 0, thickness)
            for x in ((length - spacing) / 2, (length + spacing) / 2):
                circles.addGeometry(
                    Part.Circle(App.Vector(x, width / 2, 0), App.Vector(0, 0, 1), diameter / 2), False
                )
            document.recompute()
            pocket = body.newObject("PartDesign::Pocket", "ThroughHoles")
            pocket.Label = "Through holes"
            pocket.Profile = circles
            pocket.Length = thickness
            document.recompute()
        measured = _measure(body.Shape, count)
        # Verify the measured geometry against the request before publishing it.
        for key in ("length_mm", "width_mm", "thickness_mm", "hole_diameter_mm", "hole_spacing_mm"):
            if abs(measured[key] - parameters[key]) > 1e-6:
                raise ValueError(f"The generated {key} differs from the request.")
        document.saveAs(str(output))
        return measured
    finally:
        App.closeDocument(document.Name)


if __name__ == "__main__":
    request, model, measurements = map(Path, sys.argv[1:4])
    evidence = build(json.loads(request.read_text(encoding="utf-8")), model)
    measurements.write_text(json.dumps(evidence, sort_keys=True), encoding="utf-8")
