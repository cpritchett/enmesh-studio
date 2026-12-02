import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench.adviser import AdviserError, _native_decision, run_design


class FakeWorker:
    def __init__(self, fail_count=0):
        self.fail_count = fail_count
        self.calls = []
        self.inspected = []
        self.report_override = None

    def inspect(self, parent):
        self.inspected.append(parent)
        return {"features": [{"name": "Body", "type": "PartDesign::Body"}]}

    def build(self, program, parent, output, checks):
        self.calls.append((program, parent, list(checks)))
        if len(self.calls) <= self.fail_count:
            raise RuntimeError("isolated worker error")
        output.mkdir(parents=True, exist_ok=True)
        (output / "model.FCStd").write_bytes(b"fixture")
        (output / "model.stl").write_bytes(b"fixture")
        if self.report_override is not None:
            return self.report_override
        return {"measurements": {"bbox_mm": [20, 20, 2]},
                "checks": [{"name": item["name"], "passed": True} for item in checks],
                "preview": {"points": [[0, 0, 0], [1, 0, 0], [0, 1, 0]], "faces": [[0, 1, 2]]},
                "final_feature": "Body", "final_tip": "Pad",
                "features": [
                    {"name": "Body", "type": "PartDesign::Body", "dependencies": ["Pad"]},
                    {"name": "Pad", "type": "PartDesign::Pad", "dependencies": ["Profile"]},
                    {"name": "Profile", "type": "Sketcher::SketchObject", "dependencies": []},
                ]}


class NativeAdviserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.check = {"name": "overall width", "kind": "extent", "axis": "x",
                      "origin_mm": [0, 0, 0], "anchor_mm": 0,
                      "target_mm": 20, "tolerance_mm": 0.1}

    def run_it(self, worker, parent=None, parent_context=None, history=None):
        return run_design(message="Make a new bracket", history=history or [],
                          parent_model=parent, parent_context=parent_context,
                          output=self.output, worker=worker, progress=lambda _: None)

    @patch("workbench.adviser._native_decision")
    def test_clarification_uses_no_build(self, decide):
        decide.return_value = {"kind": "question", "message": "What width should it be?", "program": "", "checks": []}
        worker = FakeWorker()
        result = self.run_it(worker)
        self.assertEqual(result, {"state": "needs_input", "message": "What width should it be?"})
        self.assertEqual(worker.calls, [])

    @patch("workbench.adviser._native_decision")
    def test_native_feature_creation_and_private_program_digest(self, decide):
        program = "sketch = doc.addObject('Sketcher::SketchObject', 'Profile')\n"
        decide.return_value = {"kind": "edit", "message": "Created an editable bracket.",
                               "program": program, "checks": [self.check]}
        worker = FakeWorker()
        result = self.run_it(worker)
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["program_sha256"], hashlib.sha256(program.encode()).hexdigest())
        self.assertEqual(worker.calls[0][2], [self.check])
        self.assertTrue((self.output / "model.FCStd").exists())

    @patch("workbench.adviser._native_decision")
    def test_repair_restarts_from_selected_older_parent(self, decide):
        parent = self.output / "older.FCStd"
        parent.write_bytes(b"old")
        first = {"kind": "edit", "message": "First draft", "program": "bad()", "checks": [self.check]}
        second = {"kind": "edit", "message": "Repaired draft", "program": "doc.recompute()", "checks": [self.check]}
        decide.side_effect = [first, second]
        worker = FakeWorker(fail_count=1)
        result = self.run_it(worker, parent=parent, history=[{"role": "assistant", "content": "newer revision", "secret": "omit"}])
        self.assertEqual(result["state"], "ready")
        self.assertEqual([call[1] for call in worker.calls], [parent, parent])
        self.assertEqual(worker.inspected, [parent])
        self.assertIn("isolated worker error", decide.call_args.args[0]["worker_feedback"]["error"])
        self.assertEqual(decide.call_args.args[0]["conversation"], [{"role": "assistant", "content": "newer revision"}])

    @patch("workbench.adviser._native_decision")
    def test_three_attempt_limit(self, decide):
        decide.return_value = {"kind": "edit", "message": "Trying", "program": "doc.recompute()", "checks": []}
        worker = FakeWorker(fail_count=3)
        result = self.run_it(worker)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(len(worker.calls), 3)
        self.assertFalse((self.output / "model.FCStd").exists())

    @patch("workbench.adviser._native_decision")
    def test_malformed_measurement_request_is_rejected_before_worker(self, decide):
        decide.return_value = {"kind": "edit", "message": "Trying", "program": "doc.recompute()",
                               "checks": [{**self.check, "tolerance_mm": -1}]}
        worker = FakeWorker()
        with self.assertRaisesRegex(AdviserError, "complete native design action"):
            self.run_it(worker)
        self.assertEqual(worker.calls, [])

    @patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-key", "OPENAI_MODEL": "fixture-model"})
    @patch("workbench.adviser.request.urlopen")
    def test_provider_uses_byok_and_sends_only_bounded_context(self, remote):
        action = {"kind": "question", "message": "What size?", "program": "", "checks": []}
        remote.return_value = io.BytesIO(json.dumps({"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(action)}]}]}).encode())
        self.assertEqual(_native_decision({"request": "A ring"}), action)
        req = remote.call_args.args[0]
        payload = json.loads(req.data)
        self.assertEqual(payload["model"], "fixture-model")
        self.assertFalse(payload["store"])
        self.assertEqual(json.loads(payload["input"]), {"request": "A ring"})
        self.assertNotIn("fixture-key", req.data.decode())
        self.assertTrue(payload["text"]["format"]["strict"])

    @patch("workbench.adviser._native_decision")
    def test_frozen_final_solid_is_rejected_despite_decoy_sketch(self, decide):
        decide.return_value = {"kind": "edit", "message": "Done", "program": "doc.recompute()", "checks": []}
        worker = FakeWorker()
        worker.report_override = {"checks": [], "preview": {"points": [[0, 0, 0]], "faces": [[0, 0, 0]]},
                                  "final_feature": "Body", "final_tip": "Frozen",
                                  "features": [
                                      {"name": "Body", "type": "PartDesign::Body", "dependencies": ["Frozen", "Decoy"]},
                                      {"name": "Frozen", "type": "PartDesign::Feature", "dependencies": []},
                                      {"name": "Decoy", "type": "Sketcher::SketchObject", "dependencies": []},
                                  ]}
        result = self.run_it(worker)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(len(worker.calls), 3)
        self.assertIn("no native parameterized feature ancestry", result["diagnostics"][0]["error"])

    @patch("workbench.adviser._native_decision")
    def test_missing_preview_is_rejected(self, decide):
        decide.return_value = {"kind": "edit", "message": "Done", "program": "doc.recompute()", "checks": []}
        worker = FakeWorker()
        worker.report_override = {"checks": [], "preview": None,
                                  "final_feature": "Box", "final_tip": "Box",
                                  "features": [{"name": "Box", "type": "Part::Box", "dependencies": []}]}
        result = self.run_it(worker)
        self.assertEqual(result["state"], "failed")
        self.assertIn("no usable preview", result["diagnostics"][0]["error"])

    @patch("workbench.adviser._native_decision")
    def test_failed_check_survives_large_preview_and_progress_is_timed(self, decide):
        decide.side_effect = [
            {"kind": "edit", "message": "First", "program": "doc.recompute()", "checks": [self.check]},
            {"kind": "question", "message": "Please confirm the width.", "program": "", "checks": []},
        ]
        worker = FakeWorker()
        worker.report_override = {"checks": [{"name": "width", "passed": False,
                                              "target_mm": 20, "measured_mm": 19,
                                              "tolerance_mm": 0.1}],
                                  "preview": {"points": [[0, 0, 0]] * 4000, "faces": [[0, 0, 0]]},
                                  "final_feature": "Box", "final_tip": "Box",
                                  "features": [{"name": "Box", "type": "Part::Box", "dependencies": []}]}
        events = []
        result = run_design(message="A box", history=[], parent_model=None, parent_context=None,
                            output=self.output, worker=worker, progress=events.append)
        self.assertEqual(result["state"], "needs_input")
        self.assertEqual(decide.call_args.args[0]["worker_feedback"]["failed_checks"][0]["measured_mm"], 19)
        self.assertEqual(result["diagnostics"][0]["failed_checks"][0]["target_mm"], 20)
        self.assertEqual([event["phase"] for event in events], ["planning", "building", "repairing"])
        self.assertTrue(all("elapsed_seconds" in event and "remaining_seconds" in event for event in events))

    @patch("workbench.adviser.time.monotonic", side_effect=[0, 600, 600])
    def test_turn_deadline_stops_before_next_attempt(self, _clock):
        worker = FakeWorker()
        result = self.run_it(worker)
        self.assertEqual(result["state"], "failed")
        self.assertIn("time limit", result["message"])
        self.assertEqual(worker.calls, [])


if __name__ == "__main__":
    unittest.main()
