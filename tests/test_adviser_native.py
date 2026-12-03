import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench.adviser import AdviserError, _editable_report_error, _native_decision, _previous_draft, _recognize, _review_geometry, _worker_program, run_design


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
        image = patch("workbench.visual_views.render_views", return_value=b"rendered fixture")
        self.render = image.start()
        self.addCleanup(image.stop)
        assess = patch("workbench.adviser._review_geometry", return_value={"passed": True, "observation": "Clear outline."})
        self.review = assess.start()
        self.addCleanup(assess.stop)
        direction = patch("workbench.adviser._brief_for_planner", return_value=("Preserve the stepped shape.", "Use a second legible outline."))
        self.direct = direction.start()
        self.addCleanup(direction.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.check = {"name": "overall width", "kind": "extent", "axis": "x",
                      "feature_name": "",
                      "origin_mm": [0, 0, 0], "anchor_mm": 0,
                      "target_mm": 20, "tolerance_mm": 0.1}

    def run_it(self, worker, parent=None, parent_context=None, history=None):
        return run_design(message="Make a new bracket", history=history or [],
                          parent_model=parent, parent_context=parent_context,
                          output=self.output, worker=worker, progress=lambda _: None)

    @patch("workbench.adviser._native_decision")
    def test_clarification_uses_no_build(self, decide):
        decide.return_value = {"kind": "question", "design_brief": "", "message": "What width should it be?", "program": "", "checks": []}
        worker = FakeWorker()
        result = self.run_it(worker)
        self.assertEqual(result, {"state": "needs_input", "message": "What width should it be?"})
        self.assertEqual(worker.calls, [])

    @patch("workbench.adviser._native_decision")
    def test_native_feature_creation_and_private_program_digest(self, decide):
        program = "sketch = doc.addObject('Sketcher::SketchObject', 'Profile')\n"
        decide.return_value = {"kind": "edit", "design_brief": "A printable bracket.", "message": "Created an editable bracket.",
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
        first = {"kind": "edit", "design_brief": "A printable bracket.", "message": "First draft", "program": "bad()", "checks": [self.check]}
        second = {"kind": "edit", "design_brief": "A printable bracket.", "message": "Repaired draft", "program": "doc.recompute()", "checks": [self.check]}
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
        decide.return_value = {"kind": "edit", "design_brief": "A printable bracket.", "message": "Trying", "program": "doc.recompute()", "checks": []}
        worker = FakeWorker(fail_count=3)
        result = self.run_it(worker)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(len(worker.calls), 3)
        self.assertFalse((self.output / "model.FCStd").exists())
        self.assertIn("Last failure category: CAD build", result["message"])
        self.assertIn("retry the same brief", result["message"])
        self.assertNotIn("doc.recompute()", json.dumps(result))

    @patch("workbench.adviser._native_decision")
    def test_repair_receives_bounded_previous_draft_only_in_provider_context(self, decide):
        draft = "# private generated draft\n" + "a = 1\n" * 6000
        draft = draft[:30000]
        decide.side_effect = [
            {"kind": "edit", "design_brief": "A printable bracket.", "message": "Trying", "program": draft, "checks": []},
            {"kind": "question", "design_brief": "", "message": "Please clarify one size.", "program": "", "checks": []},
        ]
        worker = FakeWorker(fail_count=1)
        result = self.run_it(worker)
        context = decide.call_args.args[0]
        previous = context["previous_draft"]
        self.assertTrue(previous["truncated"])
        self.assertLessEqual(len(previous["program"]), 24100)
        self.assertEqual(previous["sha256"], hashlib.sha256(draft.encode()).hexdigest())
        self.assertIn("isolated worker error", context["worker_feedback"]["error"])
        self.assertNotIn("private generated draft", json.dumps(result))
        self.assertNotIn("previous_draft", json.dumps(result))

    @patch("workbench.adviser._provider_json", return_value={"recognition": "A fork."})
    def test_shape_reading_sees_only_the_candidate(self, provider):
        self.assertEqual(_recognize(b"sheet", 20), "A fork.")
        content = provider.call_args.args[0]["input"][0]["content"]
        self.assertEqual(len(content), 1)
        self.assertEqual(content[0]["type"], "input_image")
        self.assertNotIn("text", content[0])

    @patch("workbench.adviser._native_decision")
    def test_third_build_can_repair_its_first_visual_mismatch(self, decide):
        decide.return_value = {"kind": "edit", "design_brief": "Forked bracket", "message": "Bracket",
                               "program": "doc.recompute()", "checks": []}
        self.review.side_effect = [{"passed": False, "observation": "Tips merged."},
                                   {"passed": True, "observation": "Tips distinct."}]
        worker = FakeWorker(fail_count=2)
        result = self.run_it(worker)
        self.assertEqual(result["state"], "ready")
        self.assertEqual(len(worker.calls), 4)

    @patch("workbench.adviser._native_decision")
    def test_parent_image_must_match_selected_revision(self, decide):
        parent = self.output / "model.FCStd"
        parent.write_bytes(b"parent")
        (self.output / "visual-review.png").write_bytes(b"altered sheet")
        result = self.run_it(FakeWorker(), parent=parent, parent_context={"visual_review_sha256": "0"*64})
        self.assertEqual(result["state"], "failed")
        self.assertIn("parent preview changed", result["message"])
        decide.assert_not_called()

    def test_worker_program_keeps_the_editable_helpers_with_the_source(self):
        simple = "doc.recompute()"
        self.assertEqual(_worker_program(simple), simple)
        original = "part = loft_round('Stem','XY',[(0,0,0,2),(10,0,0,4)])"
        expanded = _worker_program(original)
        self.assertIn("def loft_round(", expanded)
        self.assertTrue(expanded.endswith(original))
        self.assertEqual(_worker_program(expanded), expanded)

    def test_private_repair_points_to_the_failing_statement(self):
        draft = _previous_draft("mount = 4\nprint(mounnt)", "NameError (generated line 2): name 'mounnt' is not defined")
        self.assertEqual(draft["similar_assignments"], ["mount"])
        self.assertEqual(draft["near_failure"][-1], "2: print(mounnt)")

    @patch("workbench.adviser._recognize", return_value="Stepped block")
    @patch("workbench.adviser._provider_json")
    def test_review_sends_rendered_images_and_brief_without_program_or_profile(self, provider, recognize):
        provider.return_value = {"passed": True, "repair": "none", "observation": "The stepped profile is visible."}
        context = {"request": "Raise the top", "conversation": [], "parent_brief": "Stepped block",
                   "selected_parent": {"program": "private-source"}, "profile": "private-profile"}
        _review_geometry(context, "Taller stepped block", b"new image", b"old image", 45)
        payload = provider.call_args.args[0]
        self.assertFalse(payload["store"])
        content = payload["input"][0]["content"]
        self.assertEqual([b["type"] for b in content], ["input_text", "input_text", "input_image", "input_text", "input_image"])
        self.assertEqual(content[2]["image_url"], "data:image/png;base64,b2xkIGltYWdl")
        self.assertEqual(content[4]["image_url"], "data:image/png;base64,bmV3IGltYWdl")
        self.assertNotIn("private-", json.dumps(payload))
        provider.return_value = {"passed": "yes", "observation": "Looks fine."}
        with self.assertRaises(AdviserError):
            _review_geometry(context, "Brief", b"sheet", None, 45)

    @patch("workbench.adviser._native_decision")
    def test_review_service_failure_does_not_rebuild_or_publish(self, decide):
        decide.return_value = {"kind": "edit", "design_brief": "Forked bracket", "message": "A bracket",
                               "program": "doc.recompute()", "checks": []}
        self.review.side_effect = AdviserError("The visual reviewer timed out while waiting for OpenAI.")
        result = self.run_it(FakeWorker())
        self.assertEqual(result["state"], "failed")
        self.assertIn("reviewer timed out", result["message"])
        self.assertEqual(decide.call_count, 1)
        self.assertFalse((self.output / "visual-review.png").exists())

    @patch("workbench.adviser._native_decision")
    def test_new_design_tries_an_alternative_and_only_publishes_accepted_sheet(self, decide):
        action = {"kind": "edit", "design_brief": "Forked bracket", "message": "A bracket",
                  "program": "doc.recompute()", "checks": []}
        decide.return_value = action
        self.render.side_effect = [b"first", b"revised"]
        self.review.side_effect = [{"passed": False, "observation": "The fork tips merge."},
                                   {"passed": True, "observation": "Distinct tips."}]
        result = self.run_it(FakeWorker())
        self.assertEqual(result["design_brief"], "Forked bracket")
        self.assertEqual(result["diagnostics"][0]["category"], "visual review")
        self.assertEqual(decide.call_args.args[0]["worker_feedback"]["error"], "The fork tips merge.")
        self.assertEqual(decide.call_args.args[0]["form_direction"], "Use a second legible outline.")
        self.assertEqual(decide.call_args.kwargs["views"], [("Rejected candidate", b"first")])
        self.assertEqual((self.output / "visual-review.png").read_bytes(), b"revised")

    @patch("workbench.adviser._native_decision")
    def test_local_visual_repair_replays_the_good_geometry_and_measurements(self, decide):
        base = {"kind": "edit", "design_brief": "Bracket", "message": "A bracket",
                "program": "base = doc.addObject('Part::Box','Base')", "checks": [self.check]}
        change = "doc.getObject('Base').Height = 7"
        decide.side_effect = [base, {**base, "program": change, "checks": []}]
        self.review.side_effect = [{"passed": False, "repair": "local", "observation": "Tip too short."},
                                   {"passed": True, "repair": "none", "observation": "Correct profile."}]
        worker = FakeWorker()
        result = self.run_it(worker)
        self.assertEqual(result["program"], base["program"] + "\n" + change)
        self.assertEqual(worker.calls[1][2], [self.check])
        self.assertEqual(decide.call_args.args[0]["working_draft"]["program"], base["program"])

    @patch("workbench.adviser._native_decision")
    def test_rejected_visual_design_never_returns_a_ready_revision(self, decide):
        decide.return_value = {"kind": "edit", "design_brief": "Forked bracket", "message": "A bracket",
                               "program": "doc.recompute()", "checks": []}
        self.review.return_value = {"passed": False, "observation": "The fork tips merge."}
        result = self.run_it(FakeWorker())
        self.assertEqual(result["state"], "failed")
        self.assertIn("The fork tips merge", result["message"])
        self.assertFalse((self.output / "visual-review.png").exists())

    def test_native_boolean_ancestry_is_editable(self):
        report = {"preview": {"points": [[0, 0, 0]], "faces": [[0, 0, 0]]},
                  "final_feature": "Cut", "final_tip": "Cut",
                  "features": [
                      {"name": "Cut", "type": "Part::Cut", "dependencies": ["Box", "Cylinder"]},
                      {"name": "Box", "type": "Part::Box", "dependencies": []},
                      {"name": "Cylinder", "type": "Part::Cylinder", "dependencies": []},
                      {"name": "Decoy", "type": "Part::Feature", "dependencies": []},
                  ]}
        self.assertIsNone(_editable_report_error(report))

    @patch("workbench.adviser._native_decision")
    def test_malformed_measurement_request_is_rejected_before_worker(self, decide):
        decide.return_value = {"kind": "edit", "design_brief": "A printable bracket.", "message": "Trying", "program": "doc.recompute()",
                               "checks": [{**self.check, "tolerance_mm": -1}]}
        worker = FakeWorker()
        result = self.run_it(worker)
        self.assertEqual(result["state"], "failed")
        self.assertIn("invalid measurement check", result["message"])
        self.assertEqual(worker.calls, [])

    @patch("workbench.adviser._native_decision")
    def test_feature_extent_requires_native_internal_name(self, decide):
        decide.return_value = {"kind": "edit", "design_brief": "A printable bracket.", "message": "Trying", "program": "doc.recompute()",
                               "checks": [{**self.check, "kind": "feature_extent", "feature_name": "component label with spaces"}]}
        worker = FakeWorker()
        result = self.run_it(worker)
        self.assertEqual(result["state"], "failed")
        self.assertIn("invalid measurement check", result["message"])
        self.assertEqual(worker.calls, [])

    @patch("workbench.adviser._native_decision")
    def test_provider_failure_keeps_repair_history_and_safe_message(self, decide):
        decide.side_effect = [
            {"kind": "edit", "design_brief": "A printable bracket.", "message": "Build", "program": "bad()", "checks": []},
            AdviserError("The CAD planner timed out while waiting for OpenAI.")]
        result = self.run_it(FakeWorker(fail_count=1))
        self.assertEqual(result["state"], "failed")
        self.assertIn("timed out", result["message"])
        self.assertEqual([d["phase"] for d in result["diagnostics"]], ["building", "repairing"])

    @patch("workbench.adviser._native_decision")
    def test_invalid_plan_retries_before_build(self, decide):
        decide.side_effect = [{}, {"kind": "edit", "design_brief": "A printable bracket.", "message": "Corrected plan",
                                   "program": "doc.recompute()", "checks": []}]
        worker = FakeWorker()
        self.assertEqual(self.run_it(worker)["state"], "ready")
        self.assertEqual(len(worker.calls), 1)
        self.assertEqual(decide.call_count, 2)

    @patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-key"})
    @patch("workbench.adviser.request.urlopen")
    def test_provider_output_limit_is_distinct_from_timeout(self, remote):
        remote.return_value = io.BytesIO(json.dumps({
            "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
        }).encode())
        with self.assertRaisesRegex(AdviserError, "response length limit"):
            _native_decision({})
        remote.side_effect = TimeoutError()
        with self.assertRaisesRegex(AdviserError, "timed out"):
            _native_decision({})

    @patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-key", "OPENAI_MODEL": "fixture-model"})
    @patch("workbench.adviser.request.urlopen")
    def test_provider_uses_byok_and_sends_only_bounded_context(self, remote):
        action = {"kind": "question", "design_brief": "", "message": "What size?", "program": "", "checks": []}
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
        decide.return_value = {"kind": "edit", "design_brief": "A printable bracket.", "message": "Done", "program": "doc.recompute()", "checks": []}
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
        decide.return_value = {"kind": "edit", "design_brief": "A printable bracket.", "message": "Done", "program": "doc.recompute()", "checks": []}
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
            {"kind": "edit", "design_brief": "A printable bracket.", "message": "First", "program": "doc.recompute()", "checks": [self.check]},
            {"kind": "question", "design_brief": "", "message": "Please confirm the width.", "program": "", "checks": []},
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

    @patch("workbench.adviser._native_decision")
    def test_exhausted_measurement_reports_last_numeric_difference(self, decide):
        decide.return_value = {"kind": "edit", "design_brief": "A printable bracket.", "message": "Trying", "program": "doc.recompute()", "checks": [self.check]}
        worker = FakeWorker()
        worker.report_override = {"checks": [{"name": "width", "passed": False,
                                              "target_mm": 20, "measured_mm": 19,
                                              "tolerance_mm": 0.1}],
                                  "preview": {"points": [[0, 0, 0]], "faces": [[0, 0, 0]]},
                                  "final_feature": "Box", "final_tip": "Box",
                                  "features": [{"name": "Box", "type": "Part::Box", "dependencies": []}]}
        result = self.run_it(worker)
        self.assertEqual(result["state"], "failed")
        self.assertIn("width measured 19 mm; target 20 ± 0.1 mm", result["message"])
        self.assertNotIn("doc.recompute()", json.dumps(result))

    @patch("workbench.adviser._native_decision")
    def test_exhausted_program_error_reports_type_and_line_without_code(self, decide):
        decide.return_value = {"kind": "edit", "design_brief": "A printable bracket.", "message": "Trying",
                               "program": "secret_draft = 42", "checks": []}

        class ProgramErrorWorker(FakeWorker):
            def build(self, program, parent, output, checks):
                self.calls.append((program, parent, checks))
                raise RuntimeError("CAD build failed: NameError (generated line 7): unknown name")

        result = self.run_it(ProgramErrorWorker())
        self.assertEqual(result["state"], "failed")
        self.assertIn("CAD program near generated line 7", result["message"])
        self.assertNotIn("secret_draft", json.dumps(result))

    @patch("workbench.adviser.time.monotonic", side_effect=[0, 600, 600])
    def test_turn_deadline_stops_before_next_attempt(self, _clock):
        worker = FakeWorker()
        result = self.run_it(worker)
        self.assertEqual(result["state"], "failed")
        self.assertIn("time limit", result["message"])
        self.assertEqual(worker.calls, [])


if __name__ == "__main__":
    unittest.main()
