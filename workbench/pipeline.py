"""Offline FreeCAD export, OrcaSlicer slicing, and executable G-code review.

The commands use local installations. No printer protocol is involved.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


EXPORT_SCRIPT = Path(__file__).resolve().parent / "export_model.py"
TOOL_COMMAND = re.compile(r"^T(\d{1,3})$", re.IGNORECASE)
MOTION_COMMAND = re.compile(r"^G0?[123]\b", re.IGNORECASE)
AXIS_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?=\s|$)"
EXTRUSION_AXIS = re.compile(r"(?:^|\s)E" + AXIS_NUMBER, re.IGNORECASE)
POSITION_AXIS = re.compile(r"(?:^|\s)[XYZ]" + AXIS_NUMBER, re.IGNORECASE)
TEMPERATURE_COMMAND = re.compile(r"^(M10[49]|M1[49]0)\b", re.IGNORECASE)
TEMPERATURE_VALUE = re.compile(r"(?:^|\s)S(-?\d+(?:\.\d+)?)\b", re.IGNORECASE)
FIRMWARE_TEMPERATURE = re.compile(r"\b(bedTemp|extruderTemp)=(-?\d+(?:\.\d+)?)\b", re.IGNORECASE)
MAX_REVIEW_BYTES = 256 * 1024 * 1024


class PipelineError(RuntimeError):
    """A job cannot produce a complete reviewed artifact."""


def _digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def _run(command: list[str], *, env: dict[str, str] | None = None, timeout: int) -> None:
    child_env = dict(os.environ if env is None else env)
    child_env.pop("OPENAI_API_KEY", None)
    try:
        completed = subprocess.run(
            command,
            env=child_env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as error:
        raise PipelineError(f"Required program was not found: {command[0]}") from error
    except subprocess.TimeoutExpired as error:
        raise PipelineError(f"The {Path(command[0]).name} step exceeded {timeout} seconds.") from error
    if completed.returncode:
        detail = (completed.stderr or completed.stdout).strip()[-1000:]
        raise PipelineError(f"{Path(command[0]).name} exited with status {completed.returncode}: {detail}")


def _freecad_launch(freecad: str, env: dict[str, str]) -> Path:
    program = Path(freecad)
    if "FreeCAD.app" in program.parts:
        index = program.parts.index("FreeCAD.app")
        resources = Path(*program.parts[:index + 1]) / "Contents" / "Resources"
        if (resources / "bin" / "python").is_file():
            program = resources / "bin" / "python"
            env["PYTHONPATH"] = str(resources / "lib") + os.pathsep + env.get("PYTHONPATH", "")
    return program


def inspect_model(source: Path, *, freecad: str) -> dict[str, Any]:
    """Measure an imported model and return a bounded CAD-derived mesh."""
    if not source.is_file() or not 0 < source.stat().st_size <= 32 * 1024 * 1024:
        raise PipelineError("The FreeCAD model is empty or too large.")
    with tempfile.TemporaryDirectory(prefix="model-preview-") as temporary:
        result = Path(temporary) / "preview.json"
        env = os.environ.copy()
        env["FCAD_INPUT"] = str(source)
        env.pop("STL_OUTPUT", None)
        env["PREVIEW_OUTPUT"] = str(result)
        program = _freecad_launch(freecad, env)
        _run([str(program), str(EXPORT_SCRIPT)], env=env, timeout=120)
        report = json.loads(result.read_text(encoding="utf-8"))
        report["source_sha256"] = _digest(source)
        return report


def inspect_gcode(path: Path) -> dict[str, Any]:
    """Read executable commands while keeping comments out of inferred tool use."""
    if not path.is_file() or path.stat().st_size == 0:
        raise PipelineError("The slicer did not produce a nonempty G-code file.")
    if path.stat().st_size > MAX_REVIEW_BYTES:
        raise PipelineError("The G-code exceeds the review size limit.")

    tools: dict[int, int] = {}
    temperatures: list[dict[str, Any]] = []
    command_count = 0
    motion_count = 0
    extrusion_move_count = 0
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for number, original in enumerate(stream, start=1):
            executable = original.partition(";")[0].strip()
            if not executable:
                continue
            command_count += 1
            if MOTION_COMMAND.match(executable):
                motion_count += 1
                if EXTRUSION_AXIS.search(executable) and POSITION_AXIS.search(executable):
                    extrusion_move_count += 1
            match = TOOL_COMMAND.fullmatch(executable)
            if match:
                tools.setdefault(int(match.group(1)), number)
            if TEMPERATURE_COMMAND.match(executable):
                value = TEMPERATURE_VALUE.search(executable)
                if value and len(temperatures) < 32:
                    temperatures.append(
                        {
                            "command": executable.split()[0].upper(),
                            "celsius": float(value.group(1)),
                            "line": number,
                        }
                    )
            elif executable.upper().startswith("G9111 ") and len(temperatures) < 32:
                for value in FIRMWARE_TEMPERATURE.finditer(executable):
                    temperatures.append(
                        {
                            "command": "G9111 " + value.group(1),
                            "celsius": float(value.group(2)),
                            "line": number,
                        }
                    )
    if not extrusion_move_count:
        raise PipelineError("The G-code has no coordinated move with an extrusion axis.")
    findings: list[dict[str, str]] = []
    if not tools:
        findings.append({"level": "unknown", "message": "No executable tool selection was found."})
    if not temperatures:
        findings.append({"level": "unknown", "message": "No recognized executable temperature command was found."})
    findings.append({"level": "unknown", "message": "Printer compatibility and material routing need device observations."})
    return {
        "command_count": command_count,
        "motion_count": motion_count,
        "extrusion_move_count": extrusion_move_count,
        "tools": [{"tool": tool, "first_line": line} for tool, line in sorted(tools.items())],
        "temperatures": temperatures,
        "findings": findings,
    }


def export_stl(source: Path, stl: Path, freecad: str) -> None:
    if not EXPORT_SCRIPT.is_file():
        raise PipelineError("The FreeCAD export script is missing.")
    env = os.environ.copy()
    env["FCAD_INPUT"] = str(source)
    env["STL_OUTPUT"] = str(stl)
    freecad_program = _freecad_launch(freecad, env)
    _run([str(freecad_program), str(EXPORT_SCRIPT)], env=env, timeout=180)
    if not stl.is_file() or stl.stat().st_size == 0:
        raise PipelineError("FreeCAD did not produce a nonempty mesh.")


def run_job(
    job_dir: Path,
    source: Path,
    profile: dict[str, Any],
    *,
    freecad: str,
    orca: str,
    inspected_mesh: Path | None = None,
    expected_mesh_sha256: str | None = None,
) -> dict[str, Any]:
    """Generate one reviewed G-code file from an FCStd document.

    The caller owns the job directory and source file. A failed attempt leaves
    the source untouched and publishes neither output.gcode nor review.json.
    """
    job_dir = Path(job_dir).resolve()
    source = Path(source).resolve()
    if source.suffix.lower() != ".fcstd" or not source.is_file():
        raise PipelineError("Select an existing FreeCAD .FCStd document.")
    if not source.is_relative_to(job_dir):
        raise PipelineError("The source must be inside the job directory.")
    job_dir.mkdir(parents=True, exist_ok=True)
    output = job_dir / "output.gcode"
    review_path = job_dir / "review.json"
    if output.exists() or review_path.exists():
        raise PipelineError("This job already contains a completed result.")
    for key in ("name", "machine", "process", "filament"):
        if not isinstance(profile.get(key), str) or not profile[key].strip():
            raise PipelineError(f"The profile needs a {key} value.")
    settings = [Path(profile[key]).expanduser().resolve() for key in ("machine", "process", "filament")]
    for setting in settings:
        if not setting.is_file() or setting.suffix.lower() != ".json" or ";" in str(setting):
            raise PipelineError(f"The selected Orca profile file is missing: {setting.name}")
        try:
            json.loads(setting.read_text(encoding="utf-8"))
        except (UnicodeError, ValueError) as error:
            raise PipelineError(f"The selected Orca profile is invalid JSON: {setting.name}") from error
    if inspected_mesh is None and not EXPORT_SCRIPT.is_file():
        raise PipelineError("The FreeCAD export script is missing.")
    if (inspected_mesh is None) != (expected_mesh_sha256 is None):
        raise PipelineError("The inspected mesh and digest must be supplied together.")

    source_before = _digest(source)
    with tempfile.TemporaryDirectory(prefix="slice-", dir=job_dir) as temporary:
        work = Path(temporary)
        stl = work / "model.stl"
        sliced = work / "orca"
        sliced.mkdir()
        if inspected_mesh is None:
            export_stl(source, stl, freecad)
        else:
            inspected_mesh = Path(inspected_mesh).resolve()
            if not inspected_mesh.is_relative_to(job_dir) or not inspected_mesh.is_file():
                raise PipelineError("The inspected mesh is missing from the job snapshot.")
            if _digest(inspected_mesh) != expected_mesh_sha256:
                raise PipelineError("The inspected mesh changed before slicing.")
            shutil.copyfile(inspected_mesh, stl)
        if not stl.is_file() or stl.stat().st_size == 0:
            raise PipelineError("FreeCAD did not produce a nonempty mesh.")
        command = [
            orca,
            str(stl),
            "--load-settings", f"{settings[0]};{settings[1]}",
            "--load-filaments", str(settings[2]),
        ]
        if profile.get("bed_type"):
            command.extend(["--curr-bed-type", str(profile["bed_type"])])
        command.extend(["--arrange", "1", "--slice", "0", "--outputdir", str(sliced)])
        _run(command, timeout=600)
        outputs = list(sliced.glob("*.gcode"))
        if len(outputs) != 1:
            raise PipelineError(f"The slicer produced {len(outputs)} G-code files. Select one plate explicitly.")
        generated = outputs[0]
        evidence = inspect_gcode(generated)
        if _digest(source) != source_before:
            raise PipelineError("The source changed during slicing. Start a new job.")
        if expected_mesh_sha256 is not None and (_digest(stl) != expected_mesh_sha256 or _digest(inspected_mesh) != expected_mesh_sha256):
            raise PipelineError("The inspected mesh changed during slicing.")
        report = {
            "status": "review_ready",
            "review_version": 1,
            "source": {"name": source.name, "size": source.stat().st_size, "sha256": source_before},
            "mesh": {"name": "source.stl", "sha256": expected_mesh_sha256} if expected_mesh_sha256 else {"name": "model.stl", "sha256": _digest(stl)},
            "artifact": {"name": "output.gcode", "size": generated.stat().st_size, "sha256": _digest(generated)},
            "profile": {
                "id": profile.get("id"),
                "name": profile["name"],
                "settings": {key: {"name": setting.name, "sha256": _digest(setting)} for key, setting in zip(("machine", "process", "filament"), settings)},
                "bed_type": profile.get("bed_type"),
            },
            "review": evidence,
        }
        if "provenance" in profile:
            report["profile"]["provenance"] = profile["provenance"]
        draft = work / "review.json"
        draft.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        shutil.copy2(generated, work / "output.gcode")
        try:
            os.replace(work / "output.gcode", output)
            os.replace(draft, review_path)
        except OSError:
            output.unlink(missing_ok=True)
            review_path.unlink(missing_ok=True)
            raise
    return report
