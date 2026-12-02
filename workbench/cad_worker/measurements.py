"""Geometric checks on the saved, independently reopened final solid.

Probe checks measure material and bounded void intervals on a specified axis
line. The probe and its interval endpoints are retained as a witness, so a
matching number on an unrelated feature cannot silently satisfy a request.
"""

import math
import re


AXES = {"x": 0, "y": 1, "z": 2, "width": 0, "depth": 1, "height": 2}
EPSILON = 1e-5


def _finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _material_intervals(shape, axis, origin):
    import FreeCAD as App
    import Part

    bounds = shape.optimalBoundingBox(False, False)
    lower = [bounds.XMin, bounds.YMin, bounds.ZMin]
    upper = [bounds.XMax, bounds.YMax, bounds.ZMax]
    start = list(origin)
    end = list(origin)
    start[axis] = lower[axis] - 1.0
    end[axis] = upper[axis] + 1.0
    section = shape.common(Part.makeLine(App.Vector(*start), App.Vector(*end)))
    intervals = []
    for edge in section.Edges:
        if len(edge.Vertexes) < 2:
            continue
        values = [tuple(vertex.Point)[axis] for vertex in edge.Vertexes]
        low, high = min(values), max(values)
        if high - low > EPSILON:
            intervals.append((low, high))
    intervals.sort()
    merged = []
    for low, high in intervals:
        if merged and low <= merged[-1][1] + EPSILON:
            merged[-1] = (merged[-1][0], max(high, merged[-1][1]))
        else:
            merged.append((low, high))
    return merged


def _contributing_feature(doc, final_tip, name):
    """Resolve only objects in the actual printable tip's dependency ancestry."""
    if (doc is None or not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}", name)
            or not isinstance(final_tip, str)):
        raise ValueError("A contributing feature requires its internal object name")
    tip = doc.getObject(final_tip)
    if tip is None:
        raise ValueError("The final tip is absent from the reopened document")
    pending, seen = [tip], set()
    while pending and len(seen) < 256:
        obj = pending.pop()
        if obj.Name in seen:
            continue
        seen.add(obj.Name)
        if obj.Name == name:
            return obj
        pending.extend(obj.OutList)
    raise ValueError("Named feature does not contribute to the final solid")


def check_dimensions(shape, measurements, requests, *, doc=None, final_tip=None):
    """Return per-request measurements and geometric witnesses in millimeters."""
    answer = []
    box = shape.optimalBoundingBox(False, False)
    lower = (box.XMin, box.YMin, box.ZMin)
    upper = (box.XMax, box.YMax, box.ZMax)
    for item in requests:
        name = str(item.get("name", "dimension"))[:100]
        kind, axis_name = item.get("kind"), item.get("axis")
        axis = AXES.get(axis_name)
        result = {"name": name, "kind": kind, "axis": axis_name, "unit": "mm", "passed": False}
        try:
            target, tolerance = item["target_mm"], item["tolerance_mm"]
            if (kind not in ("extent", "feature_extent", "material_span", "void_span") or axis is None
                    or not _finite_number(target) or target < 0
                    or not _finite_number(tolerance) or not 0 < tolerance <= 5):
                raise ValueError("Invalid measurement request")
            result.update({"target_mm": target, "tolerance_mm": tolerance})
            if kind in ("extent", "feature_extent"):
                if kind == "feature_extent":
                    feature_name = item.get("feature_name")
                    feature = _contributing_feature(doc, final_tip, feature_name)
                    feature_shape = getattr(feature, "Shape", None)
                    if feature_shape is None or feature_shape.isNull() or not feature_shape.isValid():
                        raise ValueError("Named feature has no valid saved BREP")
                    feature_box = feature_shape.optimalBoundingBox(False, False)
                    low = (feature_box.XMin, feature_box.YMin, feature_box.ZMin)[axis]
                    high = (feature_box.XMax, feature_box.YMax, feature_box.ZMax)[axis]
                    scope = "contributing_feature"
                    witness = {"type": "bounding_box", "scope": scope,
                               "object_name": feature.Name, "object_type": feature.TypeId,
                               "from_mm": low, "to_mm": high}
                    result["feature_name"] = feature.Name
                else:
                    low, high = lower[axis], upper[axis]
                    scope = "final_solid"
                    witness = {"type": "bounding_box", "scope": scope,
                               "from_mm": low, "to_mm": high}
                measured = high - low
            else:
                origin, anchor = item.get("origin_mm"), item.get("anchor_mm")
                if (not isinstance(origin, list) or len(origin) != 3
                        or not all(_finite_number(n) for n in origin)
                        or not _finite_number(anchor)):
                    raise ValueError("Probe requires a finite origin and anchor")
                intervals = _material_intervals(shape, axis, origin)
                if kind == "material_span":
                    matches = [(lo, hi) for lo, hi in intervals if lo + EPSILON < anchor < hi - EPSILON]
                else:
                    matches = [(left[1], right[0]) for left, right in zip(intervals, intervals[1:])
                               if left[1] + EPSILON < anchor < right[0] - EPSILON]
                if len(matches) != 1:
                    raise ValueError("Probe anchor does not identify the requested material or bounded void")
                low, high = matches[0]
                measured = high - low
                witness = {"type": "axis_line", "origin_mm": origin, "anchor_mm": anchor,
                           "scope": "final_solid",
                           "from_mm": low, "to_mm": high,
                           "material_intervals_mm": [[lo, hi] for lo, hi in intervals]}
                scope = "final_solid"
            result.update({"scope": scope, "measured_mm": round(measured, 4), "witness": witness,
                           "passed": abs(measured - target) <= tolerance})
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            result["reason"] = str(exc)[:160]
        answer.append(result)
    return answer
