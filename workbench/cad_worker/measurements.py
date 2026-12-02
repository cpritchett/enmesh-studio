"""Geometric checks on the saved, independently reopened final solid.

Probe checks measure material and bounded void intervals on a specified axis
line. The probe and its interval endpoints are retained as a witness, so a
matching number on an unrelated feature cannot silently satisfy a request.
"""

import math


AXES = {"x": 0, "y": 1, "z": 2, "width": 0, "depth": 1, "height": 2}
EPSILON = 1e-5


def _finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _material_intervals(shape, axis, origin):
    import FreeCAD as App
    import Part

    bounds = shape.BoundBox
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


def check_dimensions(shape, measurements, requests):
    """Return per-request measurements and geometric witnesses in millimeters."""
    answer = []
    box = shape.BoundBox
    lower = (box.XMin, box.YMin, box.ZMin)
    upper = (box.XMax, box.YMax, box.ZMax)
    for item in requests:
        name = str(item.get("name", "dimension"))[:100]
        kind, axis_name = item.get("kind"), item.get("axis")
        axis = AXES.get(axis_name)
        result = {"name": name, "kind": kind, "axis": axis_name, "unit": "mm", "passed": False}
        try:
            target, tolerance = item["target_mm"], item["tolerance_mm"]
            if (kind not in ("extent", "material_span", "void_span") or axis is None
                    or not _finite_number(target) or target < 0
                    or not _finite_number(tolerance) or not 0 < tolerance <= 5):
                raise ValueError("Invalid measurement request")
            result.update({"target_mm": target, "tolerance_mm": tolerance})
            if kind == "extent":
                measured = upper[axis] - lower[axis]
                witness = {"type": "bounding_box", "from_mm": lower[axis], "to_mm": upper[axis]}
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
                           "from_mm": low, "to_mm": high,
                           "material_intervals_mm": [[lo, hi] for lo, hi in intervals]}
            result.update({"measured_mm": round(measured, 4), "witness": witness,
                           "passed": abs(measured - target) <= tolerance})
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            result["reason"] = str(exc)[:160]
        answer.append(result)
    return answer
