"""Translate a design conversation into a bounded plate specification."""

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
SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["question", "unsupported", "build"]},
        "message": {"type": "string"},
        "params": {"anyOf": [PARAMETERS, {"type": "null"}]},
    },
    "required": ["kind", "message", "params"],
    "additionalProperties": False,
}
INSTRUCTIONS = """Help the user design one flat rectangular plate in millimeters. The local builder
supports solid plates and plates with two identical circular through holes. The pair is centered
along the length and on the width centerline. Ask for missing dimensions. Never guess the hole
diameter or center-to-center spacing. For example, "60 x 24 x 4 mm plate with two centered
4 mm holes" is incomplete. Ask "How far apart should the hole centers be?" and return null params.
The word centered locates the pair, not its spacing. Use zero for both on a solid plate. Read the conversation
to resolve a follow-up answer. For an edit, use the selected revision as the starting geometry
even when the conversation mentions another revision. Carry forward all unchanged dimensions.
Return kind question for missing information, unsupported for unsupported geometry, or build
with the full parameter set when ready. For question and unsupported return null params.
Describe the proposed change in plain English. A local CAD tool builds and measures each
revision after your reply. Never claim that you have run CAD, sliced, or printed the part."""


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
        "text": {"format": {"type": "json_schema", "strict": True, "name": "plate_decision", "schema": SCHEMA}},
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
            if not isinstance(params, dict) or set(params) != set(PARAMETERS["required"]):
                raise ValueError
            if params["hole_count"] == 2 and params["hole_spacing_mm"] == 0:
                return {"kind": "question", "message": "How far apart should the hole centers be in millimeters?", "params": None}
        elif params is not None:
            raise ValueError
        return {"kind": kind, "message": message, "params": params}
    except (KeyError, TypeError, StopIteration, ValueError):
        raise AdviserError("OpenAI did not return a complete plate specification or question.") from None
