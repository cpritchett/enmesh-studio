"""Create editable FreeCAD designs from bounded dimensions."""

from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

BUILD_SCRIPT = Path(__file__).with_name("build_plate.py")
DIMENSIONS = ("length_mm", "width_mm", "thickness_mm", "hole_diameter_mm", "hole_spacing_mm")
CUP_DIMENSIONS = ("outer_diameter_mm", "height_mm", "wall_thickness_mm", "base_thickness_mm")


class DesignError(ValueError):
    """The requested dimensions cannot produce a supported solid."""


def validate_parameters(params: dict[str, Any]) -> dict[str, float | int | str]:
    """Return canonical dimensions in millimeters after checking printable geometry."""
    if isinstance(params, dict) and params.get("shape") == "cup":
        if set(params) != set(CUP_DIMENSIONS) | {"shape"}:
            raise DesignError("Cup parameters need the four supported dimensions.")
        values = {"shape": "cup"}
        for key in CUP_DIMENSIONS:
            raw = params[key]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
                raise DesignError(f"{key} must be a finite number.")
            values[key] = float(raw)
        diameter, height, wall, base = (values[key] for key in CUP_DIMENSIONS)
        if not (5 <= diameter <= 300 and 5 <= height <= 300 and 1 <= wall <= 50
                and 1 <= base < height and 2 * wall <= diameter - 4):
            raise DesignError("Use a diameter and height of 5–300 mm, walls of 1–50 mm, and a floor of at least 1 mm below the rim. Leave an inner diameter of at least 4 mm.")
        return values
    if not isinstance(params, dict) or set(params) != set(DIMENSIONS) | {"hole_count"}:
        raise DesignError("Plate parameters must contain the six supported fields.")
    values: dict[str, float | int] = {}
    for key in DIMENSIONS:
        raw = params[key]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise DesignError(f"{key} must be a finite number.")
        values[key] = float(raw)
    count = params["hole_count"]
    if isinstance(count, bool) or not isinstance(count, int) or count not in (0, 2):
        raise DesignError("hole_count must be 0 or 2.")
    values["hole_count"] = count
    length, width, thickness = (values[key] for key in DIMENSIONS[:3])
    if not (5 <= length <= 300 and 5 <= width <= 300 and 1 <= thickness <= 50):
        raise DesignError("Plate dimensions must be 5–300 mm long and wide, and 1–50 mm thick.")
    diameter = values["hole_diameter_mm"]
    spacing = values["hole_spacing_mm"]
    if count == 0:
        if diameter != 0 or spacing != 0:
            raise DesignError("A plate without holes requires zero hole diameter and spacing.")
    else:
        if diameter < 1 or spacing <= 0:
            raise DesignError("Two holes require a diameter of at least 1 mm and positive spacing.")
        if spacing - diameter < 2:
            raise DesignError("Leave at least 2 mm of material between holes.")
        if (length - spacing - diameter) / 2 < 2 or (width - diameter) / 2 < 2:
            raise DesignError("Leave at least 2 mm of material around each hole.")
    return values


def build_revision(folder: Path, params: dict[str, Any], *, freecad: str) -> dict[str, Any]:
    """Write model.FCStd and return dimensions measured from its resulting solid.

    The document contains editable sketches and Part Design features.
    """
    values = validate_parameters(params)
    script = Path(__file__).with_name("build_cup.py") if values.get("shape") == "cup" else BUILD_SCRIPT
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "model.FCStd"
    if target.exists():
        raise DesignError("This revision already has a model.FCStd document.")
    program = Path(freecad).expanduser()
    env = os.environ.copy()
    env.pop("OPENAI_API_KEY", None)
    if "FreeCAD.app" in program.parts:
        index = program.parts.index("FreeCAD.app")
        resources = Path(*program.parts[: index + 1]) / "Contents" / "Resources"
        bundled_python = resources / "bin" / "python"
        if bundled_python.is_file():
            program = bundled_python
            env["PYTHONPATH"] = str(resources / "lib") + os.pathsep + env.get("PYTHONPATH", "")
    with tempfile.TemporaryDirectory(prefix="design-", dir=folder) as temporary:
        scratch = Path(temporary)
        request = scratch / "parameters.json"
        staged = scratch / "model.FCStd"
        result = scratch / "measurements.json"
        request.write_text(json.dumps(values), encoding="utf-8")
        try:
            process = subprocess.run(
                [str(program), str(script), str(request), str(staged), str(result)],
                env=env, capture_output=True, text=True, errors="replace", timeout=120, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise DesignError(f"FreeCAD could not build the design: {error}") from error
        if process.returncode or not staged.is_file() or not result.is_file():
            detail = (process.stderr or process.stdout).strip()[-1000:]
            raise DesignError(f"FreeCAD could not build the design: {detail}")
        measured = json.loads(result.read_text(encoding="utf-8"))
        if not staged.stat().st_size or not measured.get("valid_solid"):
            raise DesignError("FreeCAD did not produce a valid solid.")
        staged.replace(target)
        return measured
