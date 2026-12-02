"""Export the final FreeCAD solid and its bounded measured preview.

The mesh export was adapted from PermissionWest9850/hermes-kobra-s1
scripts/fcad_to_stl.py (MIT). See THIRD_PARTY_NOTICES.md.
"""

import json
import os
import sys

import FreeCAD as App
import Mesh
import MeshPart


def is_construction_input(obj, parent):
    if parent.TypeId == "PartDesign::Body":
        return True
    if parent.TypeId not in {"Part::Cut", "Part::Fuse", "Part::Common",
                             "Part::MultiFuse", "Part::Compound"}:
        return False
    for name in ("Base", "Tool", "Shapes", "Links"):
        value = getattr(parent, name, None)
        if value is obj or isinstance(value, (list, tuple)) and obj in value:
            return True
    return False


def printable_object(document):
    roots = []
    for obj in document.Objects:
        shape = getattr(obj, "Shape", None)
        if shape is None or shape.isNull() or not shape.Solids:
            continue
        if any(is_construction_input(obj, parent) for parent in obj.InList):
            continue
        # Headless FreeCAD can report construction inputs as visible.
        view = getattr(obj, "ViewObject", None)
        if view is not None and hasattr(view, "Visibility") and not view.Visibility:
            continue
        roots.append(obj)
    if not roots:
        raise ValueError("The FreeCAD document has no printable top-level solid")
    if len(roots) != 1 or len(roots[0].Shape.Solids) != 1:
        raise ValueError("This job needs one top-level solid. Select or combine the intended body first")
    if not roots[0].Shape.isValid():
        raise ValueError("The selected solid is invalid")
    return roots[0]


def preview(shape):
    box = shape.BoundBox
    measurements = {
        "width_mm": round(box.XLength, 3),
        "depth_mm": round(box.YLength, 3),
        "height_mm": round(box.ZLength, 3),
        "volume_mm3": round(shape.Volume, 3),
    }
    mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=0.8, AngularDeflection=0.45,
                                  Relative=False)
    if mesh.CountFacets > 2500:
        return {"measurements": measurements, "preview": None}
    points = []
    faces = []
    index = {}
    for facet in mesh.Facets:
        face = []
        for vector in facet.Points:
            value = tuple(round(float(coordinate), 3) for coordinate in vector)
            if value not in index:
                index[value] = len(points)
                points.append(list(value))
            face.append(index[value])
        faces.append(face)
    return {"measurements": measurements, "preview": {"points": points, "faces": faces}}


def main():
    input_file = os.environ.get("FCAD_INPUT")
    output_file = os.environ.get("STL_OUTPUT")
    preview_file = os.environ.get("PREVIEW_OUTPUT")
    if not input_file or not (output_file or preview_file):
        raise ValueError("FCAD_INPUT and an export output are required")
    if not os.path.isfile(input_file):
        raise FileNotFoundError(input_file)
    doc = App.openDocument(input_file)
    try:
        doc.recompute()
        selected = printable_object(doc)
        if preview_file:
            with open(preview_file, "w", encoding="utf-8") as stream:
                json.dump(preview(selected.Shape), stream)
        if output_file:
            os.makedirs(os.path.dirname(output_file), exist_ok=True)
            Mesh.export([selected], output_file)
    finally:
        App.closeDocument(doc.Name)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Export failed: {error}", file=sys.stderr)
        sys.exit(1)
