import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from workbench.adviser import AdviserError, advise, configure_status


class AdviserTests(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    def test_missing_key(self):
        self.assertFalse(configure_status()["configured"])
        with self.assertRaisesRegex(AdviserError, "OPENAI_API_KEY"):
            advise([], None)

    @patch.dict(os.environ, {"OPENAI_API_KEY": "fixture", "OPENAI_MODEL": "example"})
    @patch("workbench.adviser.request.urlopen")
    def test_only_selected_parameters_and_recent_dialogue_leave_server(self, remote):
        reply = {"kind": "question", "message": "What width?", "params": None}
        response = {"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(reply)}]}]}
        remote.return_value = io.BytesIO(json.dumps(response).encode())
        turns = [{"role": "user", "content": str(i), "private": "omit"} for i in range(30)]
        result = advise(turns, {"id": "internal", "params": {"width_mm": 20}})
        self.assertEqual(result, reply)
        req = remote.call_args.args[0]
        payload = json.loads(req.data)
        context = json.loads(payload["input"])
        self.assertEqual(context["selected_revision"], {"width_mm": 20})
        self.assertEqual(context["conversation"][0], {"role": "user", "content": "6"})
        self.assertFalse(payload["store"])
        self.assertTrue(payload["text"]["format"]["strict"])
        self.assertEqual(payload["model"], "example")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"})
    @patch("workbench.adviser.request.urlopen")
    def test_incomplete_output_and_provider_errors(self, remote):
        remote.return_value = io.BytesIO(b'{"status":"incomplete","output":[]}')
        with self.assertRaisesRegex(AdviserError, "complete design"):
            advise([], None)
        remote.side_effect = HTTPError("local", 401, "private detail", {}, None)
        with self.assertRaisesRegex(AdviserError, r"^OpenAI rejected the request \(HTTP 401\)\.$"):
            advise([], None)


    @patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"})
    @patch("workbench.adviser.request.urlopen")
    def test_cup_decision_keeps_dimensions_and_shape(self, remote):
        params = {"shape": "cup", "outer_diameter_mm": 36, "height_mm": 24,
                  "wall_thickness_mm": 2, "base_thickness_mm": 3}
        reply = {"kind": "build", "message": "Build the screw cup.", "params": params}
        response = {"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(reply)}]}]}
        remote.return_value = io.BytesIO(json.dumps(response).encode())
        self.assertEqual(advise([{"role": "user", "content": "Build a screw cup"}], None), reply)
        payload = json.loads(remote.call_args.args[0].data)
        self.assertEqual(payload["text"]["format"]["schema"]["properties"]["params"]["anyOf"][1]["required"],
                         list(params))
