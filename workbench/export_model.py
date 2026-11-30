"""Export solids from a FreeCAD document for slicing.

Adapted from PermissionWest9850/hermes-kobra-s1 scripts/fcad_to_stl.py.
The original repository licenses this code under MIT. See the repository LICENSE.
"""

import os
import sys

import FreeCAD as App
import Mesh


def main():
    input_file = os.environ.get("FCAD_INPUT")
    output_file = os.environ.get("STL_OUTPUT")
    if not input_file or not output_file:
        raise ValueError("FCAD_INPUT and STL_OUTPUT are required")
    if not os.path.isfile(input_file):
        raise FileNotFoundError(input_file)
    doc = App.openDocument(input_file)
    try:
        doc.recompute()
        solids = []
        for obj in doc.Objects:
            shape = getattr(obj, "Shape", None)
            if shape is None or shape.isNull() or not shape.Solids:
                continue
            if any(parent.TypeId == "PartDesign::Body" for parent in obj.InList):
                continue
            view = getattr(obj, "ViewObject", None)
            if view is not None and hasattr(view, "Visibility") and not view.Visibility:
                continue
            solids.append(obj)
        if not solids:
            raise ValueError("The FreeCAD document has no printable top-level solid")
        if len(solids) != 1 or len(solids[0].Shape.Solids) != 1:
            raise ValueError("This job needs one top-level solid. Select or combine the intended body first")
        if not solids[0].Shape.isValid():
            raise ValueError("The selected solid is invalid")
        os.makedirs(os.path.dirname(output_file), exist_ok=True)
        Mesh.export(solids, output_file)
    finally:
        App.closeDocument(doc.Name)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Export failed: {error}", file=sys.stderr)
        sys.exit(1)
