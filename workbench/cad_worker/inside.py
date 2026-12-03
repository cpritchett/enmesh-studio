"""Fixed commands executed by the disposable FreeCAD container.

The build process is untrusted. The inspect command must run in a *different*
container after the supervisor passively screens the saved FCStd archive.
"""

import json
import math
import os
import re
import sys
import traceback
sys.path.insert(0, "/opt/studio")

import FreeCAD as App
import Mesh
import Part
import Sketcher  # noqa: F401 - register native sketch objects before open
import PartDesign  # noqa: F401 - register native PartDesign objects before open

from workbench.cad_worker.measurements import check_dimensions
from workbench.cad_worker.audit import passive_reopen_guard


def _selected(doc):
    candidates = []
    for obj in doc.Objects:
        shape = getattr(obj, "Shape", None)
        if shape is None or shape.isNull() or not shape.Solids:
            continue
        # Only final roots. Inputs to a body/Boolean are not independent solids.
        if any(parent.TypeId.startswith("PartDesign::") and parent.TypeId == "PartDesign::Body"
               or parent.TypeId in {"Part::Cut", "Part::Fuse", "Part::Common",
                                    "Part::MultiFuse", "Part::Compound"}
               for parent in obj.InList):
            continue
        view = getattr(obj, "ViewObject", None)
        if view is not None and hasattr(view, "Visibility") and not view.Visibility:
            continue
        candidates.append(obj)
    if len(candidates) != 1:
        names = ", ".join(obj.Name[:40] for obj in candidates[:6])
        raise ValueError(f"Expected one final object, found {len(candidates)}. Final objects: {names}")
    solids = candidates[0].Shape.Solids
    if len(solids) != 1:
        centers = [tuple(round(v, 1) for v in solid.CenterOfMass) for solid in solids[:6]]
        raise ValueError(f"{candidates[0].Name} has {len(solids)} disconnected solids. Centers in mm: {centers}")
    shape = candidates[0].Shape
    if not shape.isValid() or shape.Volume <= 0:
        raise ValueError("Final solid is invalid or empty")
    return candidates[0]


def _preview(shape):
    import MeshPart
    mesh = None
    for linear, angular in ((0.8, 0.45), (1.5, 0.65), (2.5, 0.9), (4.0, 1.2)):
        candidate = MeshPart.meshFromShape(Shape=shape, LinearDeflection=linear,
                                           AngularDeflection=angular, Relative=False)
        if candidate.CountFacets <= 2500:
            mesh = candidate
            break
    if mesh is None:
        raise ValueError("Solid preview exceeds the bounded mesh policy")
    points, faces, indexed = [], [], {}
    for facet in mesh.Facets:
        face = []
        for point in facet.Points:
            value = tuple(round(float(n), 3) for n in point)
            if value not in indexed:
                indexed[value] = len(points)
                points.append(list(value))
            face.append(indexed[value])
        faces.append(face)
    return {"points": points, "faces": faces}


def _features(doc):
    answer = []
    for obj in doc.Objects[:256]:
        item = {"name": str(obj.Name)[:100], "label": str(obj.Label)[:160],
                "type": str(obj.TypeId)[:100],
                "dependencies": [dep.Name for dep in obj.OutList[:32]]}
        params = {}
        for field in ("Length", "Width", "Height", "Radius", "Radius1", "Radius2", "Radius3",
                      "Angle", "Size", "Length2"):
            value = getattr(obj, field, None)
            if value is not None:
                try:
                    params[field] = round(float(value.Value if hasattr(value, "Value") else value), 4)
                except (TypeError, ValueError):
                    pass
        if params:
            item["parameters"] = params
        answer.append(item)
    return answer


def _inspect():
    with open("/input/checks.json", encoding="utf-8") as stream:
        checks = json.load(stream)
    with passive_reopen_guard():
        doc = App.openDocument("/input/model.FCStd")
        doc.recompute()
    try:
        selected = _selected(doc)
        shape = selected.Shape
        box = shape.optimalBoundingBox(False, False)
        measurements = {"width_mm": round(box.XLength, 3),
                        "depth_mm": round(box.YLength, 3),
                        "height_mm": round(box.ZLength, 3),
                        "bbox_mm": [round(box.XLength, 3), round(box.YLength, 3),
                                    round(box.ZLength, 3)],
                        "volume_mm3": round(shape.Volume, 3), "solid_count": 1}
        Mesh.export([selected], "/job/model.stl")
        report = {"measurements": measurements, "preview": _preview(shape),
                  "final_feature": selected.Name,
                  "final_tip": getattr(getattr(selected, "Tip", None), "Name", selected.Name),
                  "features": _features(doc),
                  "checks": check_dimensions(shape, measurements, checks, doc=doc,
                                             final_tip=getattr(getattr(selected, "Tip", None), "Name", selected.Name)),
                  "runtime": {"freecad_version": ".".join(map(str, App.Version()[:3]))}}
        with open("/job/report.json", "w", encoding="utf-8") as stream:
            json.dump(report, stream, allow_nan=False)
    finally:
        App.closeDocument(doc.Name)


def _rounded_link(doc, name, start, end, radius):
    """Create a native ellipsoid whose interior includes both joint centers."""
    a, b = App.Vector(*start), App.Vector(*end)
    axis = b - a
    if axis.Length < 1e-6 or not math.isfinite(radius) or radius <= 0:
        raise ValueError("A rounded link needs two distinct points and a positive radius")
    obj = doc.addObject("Part::Ellipsoid", name)
    obj.Radius1 = axis.Length / 2 + radius
    obj.Radius2 = obj.Radius3 = radius
    obj.Placement = App.Placement((a + b) * 0.5, App.Rotation(App.Vector(0, 0, 1), axis))
    return obj


def _build():
    import os
    if os.path.isfile("/input/parent.FCStd"):
        doc = App.openDocument("/input/parent.FCStd")
    else:
        doc = App.newDocument("Model")
    try:
        with open("/input/program.py", encoding="utf-8") as stream:
            program = stream.read()
        namespace = {"doc": doc, "App": App, "Part": Part, "Sketcher": Sketcher,
                     "math": math, "__builtins__": __builtins__,
                     "rounded_link": lambda name, start, end, radius: _rounded_link(doc, name, start, end, radius)}
        exec(compile(program, "generated.py", "exec"), namespace)
        doc.recompute()
        _selected(doc)
        doc.saveAs("/job/model.FCStd")
    finally:
        App.closeDocument(doc.Name)


def _error_evidence(error):
    kind = type(error).__name__
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", kind):
        kind = "CADException"
    try:
        payload = error.args[0] if error.args else None
        message = (payload.get("sErrMsg") or payload.get("swhat") or str(error)) \
            if isinstance(payload, dict) else str(error)
    except BaseException:
        message = "CAD operation raised an exception"
    message = re.sub(r"(?<![A-Za-z0-9])/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+",
                     "<path>", message)
    message = re.sub(r"[A-Za-z]:\\[^\s,;:]+", "<path>", message)
    message = re.sub(r"sk-[A-Za-z0-9_-]{8,}", "<secret>", message)
    message = " ".join(message.split())[:400]
    line = getattr(error, "lineno", None) if isinstance(error, SyntaxError) else None
    for frame in traceback.walk_tb(error.__traceback__):
        if frame[0].f_code.co_filename == "generated.py":
            line = frame[1]
    return {"type": kind, "message": message or "CAD operation failed",
            "program_line": line if isinstance(line, int) and 1 <= line <= 10000 else None}


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["build"]:
            _build()
        elif sys.argv[1:] == ["inspect"]:
            _inspect()
        else:
            raise ValueError("Fixed build or inspect operation required")
    except BaseException as error:
        evidence = _error_evidence(error)
        encoded = json.dumps(evidence, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(encoded) <= 1024:
            try:
                fd = os.open("/job/error.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(encoded)
            except OSError:
                pass
        raise SystemExit(1)
