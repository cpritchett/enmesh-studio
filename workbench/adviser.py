"""Translate a design conversation into a bounded CAD specification."""

import json
import os
from urllib import error, request

DEFAULT_MODEL = "gpt-4.1-mini"
DIMENSIONS = ("length_mm", "width_mm", "thickness_mm", "hole_diameter_mm", "hole_spacing_mm")
PARAMETERS = {
    "type": "object",
    "properties": {**{key: {"type": "number"} for key in DIMENSIONS}, "hole_count": {"type": "integer", "enum": [0, 2]}},
    "required": [*DIMENSIONS, "hole_count"],
    "additionalProperties": False,
}
CUP_DIMENSIONS = ("outer_diameter_mm", "height_mm", "wall_thickness_mm", "base_thickness_mm")
CUP_PARAMETERS = {
    "type": "object",
    "properties": {"shape": {"type": "string", "enum": ["cup"]},
                   **{key: {"type": "number"} for key in CUP_DIMENSIONS}},
    "required": ["shape", *CUP_DIMENSIONS],
    "additionalProperties": False,
}
SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["question", "unsupported", "build"]},
        "message": {"type": "string"},
        "params": {"anyOf": [PARAMETERS, CUP_PARAMETERS, {"type": "null"}]},
    },
    "required": ["kind", "message", "params"],
    "additionalProperties": False,
}
INSTRUCTIONS = """Help the user design either a flat rectangular plate or an open cylindrical cup in millimeters.
A plate can be solid or have two identical through holes centered across its width. For a plate,
return length_mm, width_mm, thickness_mm, hole_count, hole_diameter_mm, and hole_spacing_mm.
The hole pair is centered along the length. Ask for missing dimensions, especially hole spacing.
Use zero hole diameter and spacing for a solid plate. Existing plate revisions have no shape field.

An open cup has a flat closed floor and straight vertical walls. Return shape "cup" with
outer_diameter_mm, height_mm, wall_thickness_mm, and base_thickness_mm. Ask for any missing
dimensions. The cup has no lid or handle. Read the selected revision as the starting geometry
for a change, even when the conversation mentions another revision. Carry forward every
unchanged dimension and shape. Return kind question for missing information, unsupported for
other geometry, or build with the full parameter set when ready. For question and unsupported,
return null params. Describe the proposed change in plain English. A local CAD tool builds
and measures each revision. Never claim that you have run CAD, sliced, or printed the part."""

class AdviserError(RuntimeError):
    """An assistant request failed before a revision was created."""


def configure_status():
    return {"configured": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
            "model": os.environ.get("OPENAI_MODEL") or DEFAULT_MODEL}


def advise(messages, revision):
    status = configure_status()
    if not status["configured"]:
        raise AdviserError("Set OPENAI_API_KEY on the server to use the assistant.")
    context = {
        "selected_revision": revision["params"] if revision else None,
        "conversation": [{"role": turn["role"], "content": turn["content"][:6000]} for turn in messages[-24:]],
    }
    payload = {
        "model": status["model"], "store": False, "max_output_tokens": 650,
        "instructions": INSTRUCTIONS, "input": json.dumps(context, allow_nan=False),
        "text": {"format": {"type": "json_schema", "strict": True, "name": "design_decision", "schema": SCHEMA}},
    }
    req = request.Request("https://api.openai.com/v1/responses", data=json.dumps(payload).encode(),
                          headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
                                   "Content-Type": "application/json"})
    try:
        with request.urlopen(req, timeout=45) as response:
            data = json.load(response)
    except error.HTTPError as exc:
        exc.close()
        if exc.code == 429:
            raise AdviserError("OpenAI rejected the request (429). Check the project quota and rate limit.") from None
        raise AdviserError(f"OpenAI rejected the request (HTTP {exc.code}).") from None
    except (OSError, ValueError):
        raise AdviserError("The server could not read the OpenAI response.") from None
    try:
        if data["status"] != "completed":
            raise ValueError
        content = next(block["text"] for item in data["output"] if item["type"] == "message"
                       for block in item["content"] if block["type"] == "output_text")
        decision = json.loads(content)
        kind, message, params = (decision[key] for key in ("kind", "message", "params"))
        if kind not in ("question", "unsupported", "build") or not isinstance(message, str) or not message.strip():
            raise ValueError
        if kind == "build":
            if not isinstance(params, dict) or set(params) not in (set(PARAMETERS["required"]), set(CUP_PARAMETERS["required"])):
                raise ValueError
            if "hole_count" in params and params["hole_count"] == 2 and params["hole_spacing_mm"] == 0:
                return {"kind": "question", "message": "How far apart should the hole centers be in millimeters?", "params": None}
        elif params is not None:
            raise ValueError
        return {"kind": kind, "message": message, "params": params}
    except (KeyError, TypeError, StopIteration, ValueError):
        raise AdviserError("OpenAI did not return a complete design specification or question.") from None
