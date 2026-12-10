"""Provider switching, the scope of the policy hash and recovery from a rejected RED.

Everything runs against a synthetic repository with fake providers and fake gates: no model, no Maven.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

import test_factory as legacy
import test_intake as phase3
import factory
from factory_engine import rules, views
from factory_engine.core import Blocked, State, load_config
from factory_engine.intake import load_tasks
from factory_engine.providers import ProcessFailure
from factory_engine.workflow import Workflow

SESSION_MODE = "".join(f'[pipelines.{name}]\nindependence="session"\n' for name in legacy.CFG["pipelines"])
RED_FAILURE = {"passed": False, "exit_code": 1, "tests": 3, "failures": 1, "errors": 0,
               "failure_details": [{"test": "added", "type": "org.opentest4j.AssertionFailedError",
                                    "message": "expected: <0> but was: <1>"}]}
NO_GAP = {"passed": False, "exit_code": 0, "tests": 3, "failures": 0, "errors": 0, "failure_details": []}


class SwitchableStages(phase3.FakeStages):
    """Fake agents that record provider and model per call and fail on request."""

    def __init__(self):
        super().__init__()
        self.failures = []  # (stage, provider, failure kind), each used once
        self.seen = []
        self.after_tests = None

    def invoke(self, role, model, prompt, cwd, schema):
        stage = json.loads(re.search(r"Echo these exact JSON identity fields: (.+)", prompt).group(1))["stage"]
        self.seen.append((stage, model["provider"], model["model"]))
        for index, (failed_stage, provider, kind) in enumerate(self.failures):
            if (failed_stage, provider) == (stage, model["provider"]):
                del self.failures[index]
                raise ProcessFailure(kind, role)
        result = super().invoke(role, model, prompt, cwd, schema)
        if stage == "tests" and self.after_tests:
            self.after_tests()
        return result

    def count(self, stage):
        return sum(seen[0] == stage for seen in self.seen)


class RedGates(phase3.Gates):
    def __init__(self, outcomes):
        super().__init__()
        self.outcomes = list(outcomes)

    def red(self, task, workspace, evidence):
        self.calls.append("red")
        outcome = self.outcomes.pop(0) if self.outcomes else {"passed": True}
        return [{"gate": "RED", **outcome}]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.base = phase3.PhaseThreeTest()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.root = self.base.root
        self.providers = self.base.providers = SwitchableStages()
        self.gates = self.base.gates

    def cli(self, *argv):
        """The real CLI, with fake agents and gates and an owner who approves every boundary."""
        self.providers.subscription = True
        build = lambda root, cfg, task, state, args: Workflow(root, cfg, task, state, self.providers, self.gates)
        out = StringIO()
        # The owner approves every boundary, says yes to model calls beyond the approved number, and
        # presses Enter at the offer to look at the candidate first.
        with patch("factory.flow_for", side_effect=build), patch("factory.terminal_confirm", return_value=True), \
                patch("factory.model_confirm", return_value=True), \
                patch("factory.terminal_answer", return_value="\n"), redirect_stdout(out), redirect_stderr(out):
            code = factory.main(list(argv), self.root)
        return code, out.getvalue()

    def state(self):
        return json.loads((self.root / ".ai-factory/local/F001/state.json").read_text())

    def session_mode(self):
        (self.root / ".ai-factory/factory.local.toml").write_text(SESSION_MODE)

    def run_until_codex_quota(self):
        """Register F001 and run it until Codex, the configured developer, runs out of quota."""
        self.providers.failures.append(("implement", "codex", "quota"))
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        self.assertEqual(self.cli("refine", "F001")[0], 0)
        code, output = self.cli("run", "F001")
        self.assertEqual(code, 1)
        self.assertEqual(self.state()["stage"], "BLOCKED")
        self.assertEqual(self.state()["resume_stage"], "IMPLEMENTATION")
        return output


class ProviderSwitchTest(Fixture):
    def test_claude_takes_over_the_interrupted_stage_and_the_choice_is_remembered(self):
        # Live regression: Codex ran out of quota mid-task and continuing meant editing role configuration.
        self.session_mode()
        output = self.run_until_codex_quota()
        self.assertIn("./factory resume F001 --provider claude", output)
        self.assertIn("nothing switches to paid usage", output)
        approvals = self.state()["approvals"]

        self.providers.failures.append(("implement", "claude", "timeout"))
        code, output = self.cli("resume", "F001", "--provider", "claude")
        self.assertEqual(code, 1, "the injected timeout interrupts the first attempt on Claude")
        self.assertIn("Remaining model stages use claude", output)
        self.assertEqual(self.state()["provider_override"], {"provider": "claude", "model": None})
        self.assertEqual(self.state()["approvals"], approvals, "a provider switch keeps the approvals")
        self.assertTrue(self.providers.claude, "--provider claude authorizes Claude for the task")

        self.providers.claude = False
        code, output = self.cli("resume", "F001", "--auto")
        self.assertEqual(code, factory.STOPPED, "a remembered provider is not a consent: nobody is asked under --auto")
        self.assertIn("[FACTORY] Factory setup required", output)
        self.assertIn("./factory resume F001 --auto", output)
        self.assertFalse(self.providers.claude)
        self.assertEqual(self.state()["provider_override"], {"provider": "claude", "model": None})
        code, _ = self.cli("resume", "F001")
        self.assertEqual(code, 0)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertTrue(self.providers.claude, "the owner's yes at the terminal authorized Claude for this command")
        default = legacy.CFG["providers"]["claude"]["default_model"]
        self.assertEqual([seen for seen in self.providers.seen if seen[0] == "implement"],
                         [("implement", "codex", "gpt-6.2-sol"), ("implement", "claude", default),
                          ("implement", "claude", default)])
        for stage, expected in (("refine", 1), ("plan", 1), ("review", 2), ("tests", 1), ("final-review", 1)):
            self.assertEqual(self.providers.count(stage), expected, f"{stage} ran exactly as often as needed")
        self.assertEqual(self.gates.calls, ["red", "green"])

    def test_explicit_model_applies_to_the_remaining_stages(self):
        self.session_mode()
        self.run_until_codex_quota()
        code, _ = self.cli("resume", "F001", "--provider", "claude", "--model", "claude-opus-5-5")
        self.assertEqual(code, 0)
        self.assertEqual(self.providers.seen[-2:], [("implement", "claude", "claude-opus-5-5"),
                                                    ("final-review", "claude", "claude-opus-5-5")])
        self.assertEqual(self.state()["provider_override"], {"provider": "claude", "model": "claude-opus-5-5"})

    def test_model_without_a_provider_is_refused(self):
        self.session_mode()
        self.run_until_codex_quota()
        calls = len(self.providers.seen)
        code, output = self.cli("resume", "F001", "--model", "claude-opus-5-5")
        self.assertEqual(code, 1)
        self.assertIn("--provider together with --model", output)
        self.assertEqual(len(self.providers.seen), calls)

    def test_cross_provider_pipeline_refuses_a_switch_before_any_model_call(self):
        self.run_until_codex_quota()  # public defaults: independence = "provider"
        before, calls = self.state(), len(self.providers.seen)
        code, output = self.cli("resume", "F001", "--provider", "claude")
        self.assertEqual(code, 1)
        self.assertIn("requires cross-provider review", output)
        self.assertIn('independence = "session"', output)
        self.assertEqual(len(self.providers.seen), calls)
        self.assertEqual(self.state(), before, "a refused switch leaves the checkpoint and approvals untouched")

    def test_source_drift_still_needs_a_new_approval_after_a_switch(self):
        self.session_mode()
        self.run_until_codex_quota()
        (self.root / legacy.PROD_PATH).write_text("changed while waiting for quota\n")
        calls = len(self.providers.seen)
        code, _ = self.cli("resume", "F001", "--provider", "claude")
        self.assertEqual(code, 1)
        self.assertEqual(self.state()["approvals"], {})
        self.assertEqual(len(self.providers.seen), calls)


class PolicyScopeTest(Fixture):
    def controller_copy(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        copy = Path(folder.name) / "factory_engine"
        shutil.copytree(rules.CONTROLLER, copy, ignore=shutil.ignore_patterns("__pycache__"))
        return copy

    def test_only_modules_that_enforce_approvals_and_gates_are_guarded(self):
        self.assertEqual(set(rules.GUARDED), {"core.py", "providers.py", "quality.py", "intake.py", "rules.py",
                                              "classification.py", "unittest_junit.py"})
        copy = self.controller_copy()
        before = rules.guarded_sources(copy)
        (copy / "workflow.py").write_text("# resequenced stages\n")
        self.assertEqual(rules.guarded_sources(copy), before)
        for name in rules.GUARDED:
            with self.subTest(module=name):
                original = (copy / name).read_text()
                (copy / name).write_text(original + "# relaxed check\n")
                self.assertNotEqual(rules.guarded_sources(copy), before)
                (copy / name).write_text(original)

    def test_controller_fix_keeps_approvals_and_a_gate_change_invalidates_them(self):
        # Live regression: every controller fix restarted F001, which is where five refinements came from.
        flow = self.base.approved_flow()
        approvals = dict(flow.data["approvals"])
        copy = self.controller_copy()
        with patch.object(rules, "CONTROLLER", copy), redirect_stdout(StringIO()):
            (copy / "workflow.py").write_text((copy / "workflow.py").read_text() + "# fixed a prompt\n")
            flow.prepare()
            self.assertEqual(flow.data["approvals"], approvals)
            (copy / "quality.py").write_text((copy / "quality.py").read_text() + "# accepts any RED\n")
            with self.assertRaisesRegex(Blocked, "drifted"):
                flow.prepare()
            self.assertEqual(flow.data["approvals"], {})

    def test_model_and_timeout_settings_keep_approvals_but_policy_and_review_mode_do_not(self):
        for change, drifts in (
                (lambda flow: flow.cfg["roles"]["developer"].update(provider="codex", model="another-model"), False),
                (lambda flow: flow.cfg["factory"].update(timeout_seconds=60, context_budget_bytes=4096), False),
                (lambda flow: flow.cfg["quality"].update(jdk_homes={"21": "/opt/jdk-21"}), False),
                (lambda flow: flow.cfg["pipelines"][flow.pipeline].update(independence="session"), True),
                (lambda flow: flow.cfg["factory"].update(max_correction_iterations=5), True),
                (lambda flow: flow.cfg["quality"].update(java_versions=[21]), True),
                (lambda flow: (self.root / ".ai-factory/policies/security.md").write_text("Relaxed.\n"), True)):
            with self.subTest(drifts=drifts):
                fixture = Fixture("setUp")
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                self.root = fixture.root
                with redirect_stdout(StringIO()):
                    flow = fixture.base.approved_flow()
                    approvals = dict(flow.data["approvals"])
                    change(flow)
                    if drifts:
                        with self.assertRaisesRegex(Blocked, "drifted"):
                            flow.prepare()
                        self.assertEqual(flow.data["approvals"], {})
                    else:
                        flow.prepare()
                        self.assertEqual(flow.data["approvals"], approvals)

    def test_new_approval_of_an_unchanged_task_reuses_the_deliverables(self):
        flow = self.base.flow(self.base.register())
        with redirect_stdout(StringIO()):
            flow.refine()
            flow.approve("baseline", self.base.fixture.confirm)
            flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        calls = len(self.providers.seen)
        (self.root / ".ai-factory/policies/quality.md").write_text("A stricter rule.\n")
        with redirect_stdout(StringIO()):
            with self.assertRaisesRegex(Blocked, "drifted"):
                flow.prepare()
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm))
            flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        self.assertEqual(len(self.providers.seen), calls, "plan and reviews come from the saved deliverables")
        self.assertEqual(self.providers.count("refine"), 1)


class RedRecoveryTest(Fixture):
    def approved(self, outcomes):
        self.gates = self.base.gates = RedGates(outcomes)
        with redirect_stdout(StringIO()):
            return self.base.approved_flow()

    def test_unexpected_red_returns_to_the_test_writer_with_the_evidence(self):
        # Live regression: F001's new tests failed without the marker in the message, and RED had no way back.
        flow = self.approved([RED_FAILURE])
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.providers.count("tests"), 2)
        self.assertEqual(self.providers.count("plan"), 1)
        self.assertEqual(self.gates.calls, ["red", "red", "green"])
        self.assertEqual(flow.data["red_corrections"], 1)
        self.assertNotIn("red_feedback", flow.data)
        correction = [prompt for prompt in self.providers.inputs if "previous test proposal was rejected" in prompt]
        self.assertEqual(len(correction), 1)
        self.assertIn("expected: <0> but was: <1>", correction[0])
        self.assertIn("[F001 regression]", correction[0])

    def test_test_corrections_are_bounded_and_never_reach_implementation(self):
        flow = self.approved([RED_FAILURE] * 10)
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "not demonstrated after 2 test correction"):
            flow.advance()
        self.assertEqual(flow.data["stage"], "RED_VERIFICATION")
        self.assertEqual(self.providers.count("tests"), 3)
        self.assertEqual(self.providers.count("implement"), 0)
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "not demonstrated"):
            flow.advance()
        self.assertEqual(self.providers.count("tests"), 3, "a resume does not buy more corrections")

    def test_passing_tests_get_one_correction_then_the_owner_decides(self):
        flow = self.approved([NO_GAP] * 10)
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "did not reproduce the behavior gap"):
            flow.advance()
        self.assertEqual(self.providers.count("tests"), 2)
        self.assertEqual(self.providers.count("implement"), 0)

    def test_proposal_rejected_before_maven_is_corrected_without_a_build(self):
        # Live regression: the marker sat in a comment. The saved proposal was replayed on every resume.
        flow = self.approved([])
        self.providers.marker_in_comment = True
        self.providers.after_tests = lambda: setattr(self.providers, "marker_in_comment", False)
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.providers.count("tests"), 2)
        self.assertEqual(self.gates.calls, ["red", "green"])
        self.assertIn("failure message, not in a comment", self.providers.inputs[-3])

    def test_build_environment_failure_is_not_sent_to_the_test_writer(self):
        flow = self.approved([{**RED_FAILURE, "environment_failure": True}])
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "RED could not run"):
            flow.advance()
        self.assertEqual(self.providers.count("tests"), 1)

    def test_new_baseline_resets_the_correction_budget(self):
        flow = self.approved([RED_FAILURE] * 3)
        with redirect_stdout(StringIO()), self.assertRaises(Blocked):
            flow.advance()
        self.assertEqual(flow.data["red_corrections"], 2)
        (self.root / "README.md").write_text("Unrelated documentation change\n")
        with redirect_stdout(StringIO()):
            with self.assertRaisesRegex(Blocked, "drifted"):
                flow.prepare()
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm))
        self.assertNotIn("red_corrections", flow.data)
        self.assertNotIn("red_feedback", flow.data)


class GreenOnlyTestsTest(Fixture):
    def prompt_to_the_test_writer(self, **detail):
        self.providers.detail.update(detail)
        with redirect_stdout(StringIO()):
            self.base.approved_flow().advance()
        prompts = [prompt for prompt in self.providers.inputs if '"stage": "tests"' in prompt]
        self.assertEqual(len(prompts), 1)
        return prompts[0]

    def test_tests_of_new_api_are_not_told_to_fail_before_the_implementation(self):
        # Live regression: F002 added a typealias. The RED rule forbade a compile error before the fix, so the
        # test writer never named the alias in source and checked compiler metadata by reflection instead.
        prompt = self.prompt_to_the_test_writer(verification="green", red_suite=None)
        self.assertEqual(self.gates.calls, ["green"])
        self.assertNotIn("Before the fix the new tests must fail", prompt)
        self.assertNotIn("not on an exception or compile error", prompt)
        self.assertNotIn("the RED gate reads it", prompt)
        self.assertIn("This task has no RED check", prompt)
        self.assertIn("name new declarations directly in source", prompt)
        self.assertIn("only adds lines", prompt, "existing tests stay protected")

    def test_a_behavior_gap_keeps_the_red_rule_word_for_word(self):
        prompt = self.prompt_to_the_test_writer()
        self.assertEqual(self.gates.calls, ["red", "green"])
        self.assertIn("Before the fix the new tests must fail on an assertion (a kotlin.test or JUnit assertion), not "
                      "on an exception or compile error and not because a test file cannot be loaded, and every "
                      "existing test must still pass. Put [F001 regression] in the failure message argument of every "
                      'assertion expected to fail before the fix, e.g. assertEquals(0, count, "[F001 regression] '
                      'reason"): the RED check reads it', prompt)
        self.assertNotIn("This task has no RED check", prompt)


REVIEW = "## Required change\nThe new test never names the new declaration in source.\n"


class TestCorrectionRouteTest(Fixture):
    """A final review that requires test changes returns them to the test writer, on either route."""

    def script(self, *, final=(), architect=()):
        """Fake agents that follow a script: (verdict, test changes required) per final review, in order,
        and the architect's verdict per plan review round. Every revision and correction differs from the last."""
        original, final, architect = self.providers.invoke, list(final), list(architect)
        self.schemas, self.production_seen_by_test_writer = {}, []

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            data, stage = result.data, result.data["stage"]
            self.schemas.setdefault(stage, json.loads(schema.read_text()))
            if stage == "final-review" and final:
                data["verdict"], required = final.pop(0)
                if data["verdict"] != "APPROVED":
                    data["report"] = REVIEW
                if "test_changes_required" in data:
                    data["test_changes_required"] = required
            elif stage == "tests":
                self.production_seen_by_test_writer.append((cwd / legacy.PROD_PATH).read_text())
                if "final review requires test changes" in prompt:
                    change = data["changes"][0]
                    change["after"] = change["after"].replace("redaction()", f"alias{self.providers.count('tests')}()")
            elif stage == "correct":
                data["changes"] = [{"path": legacy.PROD_PATH, "before": "implemented\n",
                                    "after": "implemented and corrected\n"}]
            elif stage == "consolidate":
                data["report"] = f"## Plan revision {self.providers.count('consolidate')}\n"
            elif stage in {"review", "rereview"} and role == "architect" and architect:
                data["verdict"] = architect.pop(0)
            return result

        self.providers.invoke = invoke

    def green_only(self):
        self.providers.detail.update(verification="green", red_suite=None)

    def approved(self):
        with redirect_stdout(StringIO()):
            return self.base.approved_flow()

    def moves(self, flow):
        return [(event["from"], event["to"]) for event in flow.data["events"]]

    def test_required_test_changes_return_to_the_test_writer_and_are_verified_again(self):
        # Live regression: F002's final review rejected the test. The correction went to the developer, who
        # may not edit tests, returned nothing, and the task blocked with no way forward.
        self.green_only()
        self.script(final=[("CHANGES_REQUIRED", True), ("APPROVED", False)])
        flow = self.approved()
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual([self.providers.count(stage) for stage in ("tests", "implement", "correct", "final-review")],
                         [2, 1, 0, 2], "one test correction, no implementation call, a new final review")
        self.assertEqual(self.gates.calls, ["green", "green"], "GREEN runs again on the corrected candidate")
        self.assertIn(("FINAL_REVIEW", "TEST_IMPLEMENTATION"), self.moves(flow))
        self.assertIn(("TEST_IMPLEMENTATION", "GREEN_VERIFICATION"), self.moves(flow))
        self.assertIn("alias2()", flow.data["edits"][legacy.TEST_PATH])
        self.assertNotIn("redaction()", flow.data["edits"][legacy.TEST_PATH], "the rejected test is replaced")
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented\n", "production changes are kept")
        self.assertEqual(self.production_seen_by_test_writer, ["dirty original\n", "implemented\n"])
        self.assertEqual(flow.data["corrections"], 1)
        self.assertNotIn("correction_reason", flow.data)
        correction = [prompt for prompt in self.providers.inputs if "final review requires test changes" in prompt]
        self.assertEqual(len(correction), 1)
        self.assertIn(REVIEW, correction[0])
        self.assertIn("+    fun redaction()", correction[0], "the writer sees the proposal that was rejected")
        self.assertIn("This task has no RED check", correction[0])
        with redirect_stdout(StringIO()):
            self.assertTrue(flow.approve("final", self.base.fixture.confirm))
        self.assertEqual(flow.data["stage"], "COMPLETED")

    def test_test_corrections_count_against_the_same_correction_limit(self):
        self.green_only()
        self.script(final=[("CHANGES_REQUIRED", True)] * 5)
        flow = self.approved()
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "Correction limit reached"):
            flow.advance()
        self.assertEqual(flow.data["corrections"], 2)
        self.assertEqual(self.providers.count("tests"), 3)
        self.assertEqual(self.providers.count("final-review"), 3)
        self.assertEqual(self.providers.count("implement"), 1)
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented\n")
        self.assertNotIn("final", flow.data["approvals"])

    def test_production_findings_still_go_to_the_implementation_writer(self):
        self.green_only()
        self.script(final=[("CHANGES_REQUIRED", False), ("APPROVED", False)])
        flow = self.approved()
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual([self.providers.count(stage) for stage in ("tests", "implement", "correct")], [1, 1, 1])
        self.assertNotIn(("FINAL_REVIEW", "TEST_IMPLEMENTATION"), self.moves(flow))
        self.assertIn("redaction()", flow.data["edits"][legacy.TEST_PATH], "tests stay frozen for the developer")
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented and corrected\n")

    def final_review_prompt(self):
        return next(p for p in self.providers.inputs if '"stage": "final-review"' in p)

    def test_the_final_reviewer_is_asked_whenever_the_task_has_tests(self):
        self.green_only()
        self.script()
        with redirect_stdout(StringIO()):
            self.approved().advance()
        self.assertIn("test_changes_required", self.schemas["final-review"]["required"])
        self.assertEqual(self.schemas["final-review"]["properties"]["test_changes_required"], {"type": "boolean"})
        self.assertNotIn("test_changes_required", self.schemas["review"]["required"])
        prompt = self.final_review_prompt()
        self.assertIn("test_changes_required", prompt)
        self.assertIn(legacy.TEST_PATH, prompt)
        self.assertNotIn("This task verifies with RED", prompt)

    def test_on_the_red_route_the_final_reviewer_is_told_that_changed_tests_must_fail_again(self):
        self.script()
        with redirect_stdout(StringIO()):
            self.approved().advance()
        self.assertIn("test_changes_required", self.schemas["final-review"]["required"])
        prompt = self.final_review_prompt()
        self.assertIn("Set test_changes_required to true only when", prompt)
        self.assertIn("This task verifies with RED: tests that return to their writer are built again without the "
                      "production changes and must fail there on an assertion, not on a compile error or a test file "
                      "that cannot be loaded.", prompt)

    def test_on_the_red_route_changed_tests_fail_again_without_the_production_changes(self):
        # Live regression: F012's final review accepted the production code and rejected only the test. On the
        # RED route the correction went to the developer, who may not edit tests and returned nothing: the task
        # blocked, and asking again could only give the same answer.
        self.script(final=[("CHANGES_REQUIRED", True), ("APPROVED", False)])
        flow = self.approved()
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual([self.providers.count(stage) for stage in ("tests", "implement", "correct", "final-review")],
                         [2, 1, 0, 2], "one test correction, no implementation call, a new final review")
        # The fake RED gate fails the test when the workspace it is given holds a production change.
        self.assertEqual(self.gates.calls, ["red", "green", "red", "green"], "the changed tests are shown to fail first")
        moves = self.moves(flow)
        self.assertIn(("FINAL_REVIEW", "TEST_IMPLEMENTATION"), moves)
        self.assertEqual(moves.count(("TEST_IMPLEMENTATION", "RED_VERIFICATION")), 2)
        self.assertIn(("RED_VERIFICATION", "GREEN_VERIFICATION"), moves)
        self.assertEqual(moves.count(("RED_VERIFICATION", "IMPLEMENTATION")), 1, "the implementation is not written again")
        self.assertIn("alias2()", flow.data["edits"][legacy.TEST_PATH])
        self.assertNotIn("redaction()", flow.data["edits"][legacy.TEST_PATH], "the rejected test is replaced")
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented\n", "production changes return unchanged")
        self.assertEqual(self.production_seen_by_test_writer, ["dirty original\n", "dirty original\n"],
                         "tests that must fail before the fix are written against the source without it")
        self.assertEqual(flow.data["corrections"], 1)
        for key in ("correction_reason", "set_aside", "red_feedback"):
            self.assertNotIn(key, flow.data)
        correction = [prompt for prompt in self.providers.inputs if "final review requires test changes" in prompt]
        self.assertEqual(len(correction), 1)
        self.assertIn(REVIEW, correction[0])
        self.assertIn("+    fun redaction()", correction[0], "the writer sees the proposal that was rejected")
        self.assertIn("Before the fix the new tests must fail", correction[0])
        with redirect_stdout(StringIO()):
            self.assertTrue(flow.approve("final", self.base.fixture.confirm))
        self.assertEqual(flow.data["stage"], "COMPLETED")

    def test_on_the_red_route_production_findings_still_go_to_the_implementation_writer(self):
        self.script(final=[("CHANGES_REQUIRED", False), ("APPROVED", False)])
        flow = self.approved()
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual([self.providers.count(stage) for stage in ("tests", "correct")], [1, 1])
        self.assertNotIn(("FINAL_REVIEW", "TEST_IMPLEMENTATION"), self.moves(flow))
        self.assertIn("redaction()", flow.data["edits"][legacy.TEST_PATH], "the demonstrated tests stay as they are")
        self.assertEqual(self.gates.calls, ["red", "green", "green"])

    def stopped_with_changed_tests_that_pass_before_the_fix(self):
        """A RED task whose final review sent the tests back, and whose changed tests never failed before the fix."""
        self.script(final=[("CHANGES_REQUIRED", True)])
        verdicts = iter([True])

        def red(task, workspace, evidence):
            self.gates.calls.append("red")
            return [{"gate": "RED", "passed": next(verdicts, False)}]

        self.gates.red = red
        flow = self.approved()
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "RED assertion was not demonstrated"):
            flow.advance()
        return flow

    def test_changed_tests_that_do_not_fail_before_the_fix_stop_the_task_and_keep_the_production_changes(self):
        flow = self.stopped_with_changed_tests_that_pass_before_the_fix()
        self.assertEqual(self.providers.count("final-review"), 1, "nothing unverified reaches a review")
        self.assertEqual(self.providers.count("correct"), 0)
        self.assertEqual(self.gates.calls.count("green"), 1)
        self.assertEqual(flow.data["set_aside"], {legacy.PROD_PATH: "implemented\n"})
        self.assertNotIn(legacy.PROD_PATH, flow.data["edits"])
        self.assertNotIn("final", flow.data["approvals"])

    def test_a_new_baseline_drops_the_production_changes_that_were_set_aside(self):
        flow = self.stopped_with_changed_tests_that_pass_before_the_fix()
        workflow = self.root / ".ai-factory/WORKFLOW.md"
        workflow.write_text(workflow.read_text() + "\nA changed rule.\n")
        with redirect_stdout(StringIO()):
            with self.assertRaisesRegex(Blocked, "drifted"):
                flow.prepare()
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm))
        self.assertNotIn("set_aside", flow.data, "they belong to the source that was replaced")
        self.assertEqual(flow.data["edits"], {})

    def test_a_rule_change_reuses_the_plan_and_all_three_review_rounds(self):
        # F002's shape: the architect required changes twice, so the plan went through three review rounds
        # and two consolidations. A changed factory rule needs a new baseline, not new model calls for those.
        self.green_only()
        self.script(architect=["CHANGES_REQUIRED", "CHANGES_REQUIRED"],
                    final=[("CHANGES_REQUIRED", True), ("APPROVED", False)])
        planning = ("plan", "review", "consolidate", "rereview")
        flow = self.approved()
        self.assertEqual([self.providers.count(stage) for stage in planning], [1, 2, 2, 4])
        self.assertEqual(flow.data["plan_revisions"], 2)
        plan = flow.data["plan"]["sha256"]
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        calls = len(self.providers.seen)
        workflow = self.root / ".ai-factory/WORKFLOW.md"
        workflow.write_text(workflow.read_text() + "\nA changed rule.\n")
        with redirect_stdout(StringIO()):
            with self.assertRaisesRegex(Blocked, "drifted"):
                flow.prepare()
            self.assertEqual(flow.data["approvals"], {})
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm))
            self.assertEqual(flow.data["edits"], {}, "the new baseline starts from the source, without a candidate")
            flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        self.assertEqual(len(self.providers.seen), calls, "plan, reviews and consolidations come from saved results")
        self.assertEqual(flow.data["plan"]["sha256"], plan, "the owner is asked to approve the same plan")
        self.assertEqual(flow.data["plan_revisions"], 2)
        self.assertEqual(sorted(stage for stage in flow.data["reused"] if stage in planning),
                         ["consolidate"] * 2 + ["plan"] + ["rereview"] * 4 + ["review"] * 2)
        with redirect_stdout(StringIO()):
            self.assertTrue(flow.approve("plan", self.base.fixture.confirm))
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual([self.providers.count(stage) for stage in planning], [1, 2, 2, 4])

    def test_consolidation_reads_the_reports_in_role_order_whoever_finishes_first(self):
        # Live finding: F002's second round finished tester first. The reports went into the prompt in
        # completion order, so the same inputs gave another prompt, and a replay missed the saved result.
        self.script(architect=["CHANGES_REQUIRED"])
        scripted = self.providers.invoke

        def slow_architect(role, model, prompt, cwd, schema):
            if role == "architect" and '"stage": "review"' in prompt:
                time.sleep(0.3)
            return scripted(role, model, prompt, cwd, schema)

        self.providers.invoke = slow_architect
        self.approved()
        prompt = next(p for p in self.providers.inputs if '"stage": "consolidate"' in p)
        self.assertLess(prompt.index("Independent report architect:"), prompt.index("Independent report tester:"))


class RejectedProposalTest(Fixture):
    """A proposal the controller refuses returns to its writer with the reason, a bounded number of times."""

    NO_OP = {"path": legacy.PROD_PATH, "before": "dirty original\n", "after": "dirty original\n"}
    NO_ANCHOR = {"path": legacy.PROD_PATH, "before": "no such text\n", "after": "implemented\n"}

    def developer_sends(self, change, *, times, alone=True):
        """The developer's first proposals carry this hunk, alone or after the real one."""
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "implement" and self.providers.count("implement") <= times:
                result.data["changes"] = ([] if alone else result.data["changes"]) + [dict(change)]
            return result

        self.providers.invoke = invoke

    def approved(self):
        with redirect_stdout(StringIO()):
            return self.base.approved_flow()

    def test_a_hunk_that_changes_nothing_is_dropped_and_the_rest_is_applied(self):
        # Live regression: F002's developer sent nine hunks, one with identical before and after. The whole
        # proposal was refused, the task blocked, and the saved proposal was replayed on every resume.
        self.developer_sends(self.NO_OP, times=1, alone=False)
        flow = self.approved()
        with redirect_stdout(StringIO()) as out:
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.providers.count("implement"), 1, "no model call is spent on a hunk without effect")
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented\n")
        self.assertIn("dropped 1 edit hunk that changes nothing", out.getvalue())

    def test_a_proposal_of_hunks_that_change_nothing_is_an_empty_proposal(self):
        self.developer_sends(self.NO_OP, times=10)
        flow = self.approved()
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "proposed no file changes"):
            flow.advance()
        self.assertNotIn(legacy.PROD_PATH, flow.data["edits"])

    def test_a_hunk_outside_the_scope_is_refused_even_when_it_changes_nothing(self):
        self.developer_sends({**self.NO_OP, "path": "pom.xml"}, times=10, alone=False)
        flow = self.approved()
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "out-of-scope"):
            flow.advance()
        self.assertNotIn(legacy.PROD_PATH, flow.data["edits"])

    def test_a_refused_implementation_proposal_goes_back_with_the_reason(self):
        self.developer_sends(self.NO_ANCHOR, times=1)
        flow = self.approved()
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.providers.count("implement"), 2)
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented\n")
        self.assertEqual(flow.data["corrections"], 0, "a refused proposal is not a review or gate correction")
        retry = [prompt for prompt in self.providers.inputs
                 if '"stage": "implement"' in prompt and "controller refused your previous proposal" in prompt]
        self.assertEqual(len(retry), 1)
        self.assertIn(f"Expected one exact anchor in {legacy.PROD_PATH}", retry[0])

    def test_refused_implementation_proposals_are_bounded_and_a_resume_buys_no_more(self):
        self.developer_sends(self.NO_ANCHOR, times=10)
        flow = self.approved()
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "refused 3 implementation proposals"):
            flow.advance()
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION")
        self.assertEqual(self.providers.count("implement"), 3)
        self.assertNotIn(legacy.PROD_PATH, flow.data["edits"])
        self.assertEqual(self.gates.calls, ["red"])
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "refused 3 implementation proposals"):
            flow.advance()
        self.assertEqual(self.providers.count("implement"), 3, "the saved proposals are replayed, not requested again")

    def test_a_test_proposal_refused_by_the_edit_contract_goes_back_to_the_test_writer(self):
        self.providers.invalid_anchor = True
        self.providers.after_tests = lambda: setattr(self.providers, "invalid_anchor", False)
        flow = self.approved()
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.providers.count("tests"), 2)
        self.assertEqual(flow.data["red_corrections"], 1)
        self.assertIn("Expected one exact anchor", self.providers.inputs[-3])


FAILED_TEST = {"suite": "pkg.T", "test": "redaction", "type": "org.opentest4j.AssertionFailedError",
               "message": "expected: <a> but was: <b>"}
GREEN_FAILURE = {"gate": "MAVEN-JAVA-21", "passed": False, "exit_code": 1, "tests": 3, "failures": 1, "errors": 0,
                 "command": ["mvn", "-B", "-ntp", "clean", "verify"], "failure_details": [FAILED_TEST]}
POINTS_AT_TEST = "No production change. The new test `redaction` compares two separate instances, so it cannot hold.\n"


class GreenGates(phase3.Gates):
    """GREEN follows a script: the Maven records of each run in order, and after that it passes."""

    def __init__(self, runs):
        super().__init__()
        self.runs = list(runs)

    def green(self, task, workspace, evidence, before, edited):
        self.calls.append("green")
        whitespace = {"gate": "DIFF-1", "passed": True, "command": ["git", "diff", "--check", str(workspace)]}
        return [whitespace, *(self.runs.pop(0) if self.runs else [{"gate": "MAVEN-JAVA-21", "passed": True}])]


class GreenFailureRouteTest(Fixture):
    """A Maven failure in the task's own tests returns them to the test writer once the developer says why."""

    def setUp(self):
        super().setUp()
        self.developer_report, self.developer_changes = POINTS_AT_TEST, []

    def approved(self, runs, *, green_only=True):
        if green_only:
            self.providers.detail.update(verification="green", red_suite=None)
        self.gates = self.base.gates = GreenGates(runs)
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            data, stage = result.data, result.data["stage"]
            if stage == "correct":
                data.update(report=self.developer_report, changes=[dict(change) for change in self.developer_changes])
            elif stage == "tests" and "must be replaced" in prompt:
                change = data["changes"][0]
                change["after"] = change["after"].replace("redaction()", f"alias{self.providers.count('tests')}()")
            return result

        self.providers.invoke = invoke
        with redirect_stdout(StringIO()):
            return self.base.approved_flow()

    def calls(self):
        return [self.providers.count(stage) for stage in ("tests", "implement", "correct", "final-review")]

    def prompts(self, stage):
        return [prompt for prompt in self.providers.inputs if f'"stage": "{stage}"' in prompt]

    def moves(self, flow):
        return [(event["from"], event["to"]) for event in flow.data["events"]]

    def test_the_developer_points_at_a_failing_test_and_the_test_writer_corrects_it(self):
        # Live regression: F002's new test compared two separately built configs and failed in Maven. The
        # developer may not edit tests and said so, the task blocked, and every resume replayed that answer.
        flow = self.approved([[GREEN_FAILURE]])
        with redirect_stdout(StringIO()) as out:
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.calls(), [2, 1, 1, 1], "one answer from the developer, one corrected test, one review")
        self.assertEqual(self.gates.calls, ["green", "green"], "Maven runs again on the corrected candidate")
        self.assertIn(("IMPLEMENTATION", "TEST_IMPLEMENTATION"), self.moves(flow))
        self.assertIn(("TEST_IMPLEMENTATION", "GREEN_VERIFICATION"), self.moves(flow))
        self.assertEqual(flow.data["corrections"], 1, "one Maven failure is one correction, whoever corrects it")
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented\n", "production changes are kept")
        self.assertIn("alias2()", flow.data["edits"][legacy.TEST_PATH])
        self.assertNotIn("redaction()", flow.data["edits"][legacy.TEST_PATH], "the failing test is replaced")
        self.assertNotIn("correction_reason", flow.data)
        self.assertNotIn("test_failures", flow.data)
        developer, = self.prompts("correct")
        self.assertIn("pkg.T · redaction", developer)
        self.assertIn("expected: <a> but was: <b>", developer)
        self.assertIn("Never change production to satisfy an incorrect test", developer)
        self.assertIn("Passed: DIFF-1.", developer)
        self.assertNotIn('"command"', developer, "gates that passed are named, their commands and paths left out")
        writer = self.prompts("tests")[1]
        self.assertIn(POINTS_AT_TEST.strip(), writer)
        self.assertIn("pkg.T · redaction", writer)
        self.assertIn("+    fun redaction()", writer, "the writer sees the proposal that failed")
        self.assertIn("never weaken or drop a check of an approved criterion", writer)
        self.assertIn("points at a test defect", out.getvalue())

    def test_a_saved_correction_can_name_a_kotlin_test_without_its_jvm_suffix(self):
        name = "head sends HEAD without body or Content-Type and returns status and headers"
        self.developer_report = f"The WireMock body matcher in `{name}` rejects a request with no body.\n"
        failure = {**FAILED_TEST, "test": name + "$httpkt_dsl"}
        flow = self.approved([[{**GREEN_FAILURE, "failure_details": [failure]}]])
        # Stop after the developer's answer is saved, then recover with the same answer.
        with patch.object(flow, "tests_back", side_effect=Blocked("interrupted before test hand-off")), \
                redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "interrupted before test hand-off"):
            flow.advance()
        with redirect_stdout(StringIO()):
            flow.advance()

        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.calls(), [2, 1, 1, 1], "the developer is called only once")
        self.assertIn("correct", flow.data["reused"])
        self.assertEqual(self.gates.calls, ["green", "green"])
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented\n")

    def test_hand_overs_to_the_test_writer_stay_inside_the_correction_limit(self):
        flow = self.approved([[GREEN_FAILURE]] * 5)
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "Correction limit reached"):
            flow.advance()
        self.assertEqual(flow.data["corrections"], 2)
        self.assertEqual(self.calls(), [3, 1, 2, 0])
        self.assertEqual(self.gates.calls, ["green"] * 3)
        self.assertNotIn("final", flow.data["approvals"])

    def test_a_production_defect_is_still_corrected_by_the_developer(self):
        self.developer_report = "Corrected the implementation.\n"
        self.developer_changes = [{"path": legacy.PROD_PATH, "before": "implemented\n",
                                   "after": "implemented and corrected\n"}]
        flow = self.approved([[GREEN_FAILURE]])
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.calls(), [1, 1, 1, 1])
        self.assertEqual(flow.data["edits"][legacy.PROD_PATH], "implemented and corrected\n")
        self.assertIn("redaction()", flow.data["edits"][legacy.TEST_PATH], "the tests stay as they were")
        self.assertNotIn(("IMPLEMENTATION", "TEST_IMPLEMENTATION"), self.moves(flow))

    def test_a_failure_outside_the_tasks_tests_stays_with_the_developer(self):
        flow = self.approved([[{**GREEN_FAILURE, "failure_details": [{**FAILED_TEST, "suite": "pkg.Other"}]}]])
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "proposed no file changes.*--retry-agent"):
            flow.advance()
        self.assertEqual(self.calls(), [1, 1, 1, 0])
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION")
        developer, = self.prompts("correct")
        self.assertIn("pkg.Other · redaction", developer, "the developer still sees which test failed")
        self.assertNotIn("returns to the test writer", developer)

    def test_an_answer_that_names_no_failing_test_is_not_a_hand_over(self):
        self.developer_report = "Nothing to change.\n"
        flow = self.approved([[GREEN_FAILURE]])
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "names none of the failing tests"):
            flow.advance()
        self.assertEqual(self.calls(), [1, 1, 1, 0])
        self.assertIn("redaction()", flow.data["edits"][legacy.TEST_PATH])

    def test_a_behavior_gap_keeps_its_demonstrated_tests_after_a_maven_failure(self):
        flow = self.approved([[GREEN_FAILURE]], green_only=False)
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "proposed no file changes"):
            flow.advance()
        self.assertEqual(self.calls(), [1, 1, 1, 0])
        self.assertEqual(self.gates.calls, ["red", "green"])
        self.assertNotIn("returns to the test writer", self.prompts("correct")[0])


MAVEN_21 = {"gate": "MAVEN-JAVA-21", "passed": True, "exit_code": 0, "tests": 412, "failures": 0, "errors": 0,
            "skipped": 0, "jdk": "21.0.5", "maven": "Apache Maven 3.9.9 (8e8579a9e76f7d015ee5ec7bfcdc97d260186937)",
            "reports": {"httpkt-core": {"tests": 400}, "httpkt-dsl": {"tests": 12}}}
CONSUMER_RUN = {"gate": "CONSUMERS", "passed": True, "exit_code": 0, "expected_output": True, "tests": 22,
                "reports": {"kotlin19": {"tests": 9}, "kotlin21": {"tests": 11}, "legacy-abi": {"tests": 2}}}
JAVA_11 = {"gate": "MAVEN-JAVA-11", "passed": True, "reason": "Java 11 unavailable", "missing": True}


class FinalReviewEvidenceTest(Fixture):
    """The final reviewer reads a summary of the exact verified candidate's checks, not the raw gate records."""

    def verified(self, java11=JAVA_11):
        self.gates = self.base.gates = GreenGates([[dict(MAVEN_21), dict(CONSUMER_RUN), dict(java11)]])
        def red(task, workspace, evidence):
            (evidence / "MAVEN-RED.stdout.log").write_text("marked failure evidence\n")
            return [
                {"gate": "MAVEN-RED", "passed": True, "exit_code": 1, "tests": 14, "failures": 2, "errors": 0,
                 "assertions": ["keeps a", "keeps b"]}]
        self.gates.red = red
        with redirect_stdout(StringIO()):
            flow = self.base.approved_flow()
            flow.advance(stop="FINAL_REVIEW")
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")
        return flow

    def summary(self):
        prompt, = [p for p in self.providers.inputs if '"stage": "final-review"' in p]
        return prompt.split("Quality results:\n", 1)[1]

    def test_the_summary_is_of_the_latest_passed_green_of_the_verified_candidate(self):
        flow = self.verified()
        candidate = flow.data["verified_candidate"]
        green = next(gate["evidence"] for gate in flow.data["gates"] if gate["gate"] == "CONSUMERS")
        stale = {**MAVEN_21, "tests": 98765, "candidate": "0" * 64, "evidence": "green-evidence-stale"}
        rejected = {"gate": "MAVEN-RED", "passed": False, "tests": 14, "failures": 0, "errors": 0,
                    "candidate": "1" * 64, "evidence": "red-evidence-rejected"}
        failed = {**GREEN_FAILURE, "tests": 55555, "candidate": candidate, "evidence": "green-evidence-failed"}
        flow.data["gates"] = [rejected, stale, *flow.data["gates"], failed]
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        summary = self.summary()
        self.assertIn(f"GREEN of the verified candidate {candidate[:12]}, full logs in {green}:", summary)
        self.assertIn("Diff checks (git diff --check per changed file): 1 passed", summary)
        self.assertIn("MAVEN-JAVA-21 · passed · JDK 21.0.5 · Apache Maven 3.9.9 · 412 tests, 0 failed · "
                      "httpkt-core 400 tests · httpkt-dsl 12 tests", summary)
        self.assertIn("CONSUMERS · passed · 22 tests, 0 failed · kotlin19 9 tests · kotlin21 11 tests · legacy-abi 2 tests", summary)
        self.assertIn("MAVEN-JAVA-11 · not run: Java 11 unavailable · allowed by policy", summary)
        self.assertIn("MAVEN-RED · expected failure verified · 14 tests · 2 failures · 0 errors · "
                      "failures carry [F001 regression] in pkg.T · failing: keeps a, keeps b", summary)
        for excluded in ("98765 tests", "55555 tests", "green-evidence-stale", "green-evidence-failed",
                         "red-evidence-rejected", '"command"'):
            self.assertNotIn(excluded, summary)
        self.assertLess(len(summary.encode()), 1200)

    def test_missing_or_inconsistent_evidence_blocks_the_final_review(self):
        flow = self.verified()
        gates = list(flow.data["gates"])
        folder = next(gate["evidence"] for gate in gates if gate["gate"] == "CONSUMERS")
        maven = next(gate for gate in gates if gate["gate"] == "MAVEN-JAVA-21")
        maven["failures"] = 1
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "MAVEN-JAVA-21 passed with missing or contradicting"):
            flow.advance()
        maven["failures"] = 0
        shutil.rmtree(flow.state.directory / folder)
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, f"GREEN evidence {folder} is missing"):
            flow.advance()
        # A RED that passed is never the GREEN of the candidate, even under its hash.
        flow.data["quality_checkpoints"] = {}
        flow.data["gates"] = [*(gate for gate in gates if gate["evidence"].startswith("red-evidence-")),
                              {"gate": "MAVEN-RED", "passed": True, "candidate": flow.data["verified_candidate"],
                               "evidence": "red-evidence-late"}]
        with redirect_stdout(StringIO()), self.assertRaisesRegex(Blocked, "needs the GREEN evidence"):
            flow.advance()
        self.assertEqual(self.providers.count("final-review"), 0)
        self.assertEqual(flow.data["stage"], "FINAL_REVIEW")

    def test_a_replayed_candidate_can_explain_cached_red_and_green_after_history_was_cleared(self):
        java11 = {**MAVEN_21, "gate": "MAVEN-JAVA-11", "jdk": "11.0.26"}
        flow = self.verified(java11)
        expected = flow.quality_summary()
        flow.data["gates"] = []
        self.assertEqual(flow.quality_summary(), expected)
        self.assertEqual(flow.data["gates"], [], "checkpoint reuse must not rewrite the gate history")
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.summary(), expected)

    def test_red_checkpoint_requires_the_current_test_inputs_and_red_route(self):
        java11 = {**MAVEN_21, "gate": "MAVEN-JAVA-11", "jdk": "11.0.26"}
        flow = self.verified(java11)
        checkpoints = flow.data["quality_checkpoints"]
        accepted = next(entry for entry in checkpoints.values() if entry["records"][0]["gate"] == "MAVEN-RED")
        old = {**accepted["records"][0], "candidate": "1" * 64, "evidence": "red-evidence-obsolete",
               "assertions": ["obsolete failure"]}
        checkpoints["old-red"] = {"records": [old], "evidence": {"missing-obsolete-log": "0" * 64}}
        flow.data["gates"] = []
        summary = flow.quality_summary()
        self.assertIn("failing: keeps a, keeps b", summary)
        self.assertNotIn("obsolete failure", summary)

        flow.task["verification"] = "green"
        self.assertIn("RED: not on this route", flow.quality_summary())
        flow.task["verification"] = "red"
        for path in accepted["evidence"]:
            (flow.state.directory / path).write_text("altered")
        with self.assertRaisesRegex(Blocked, "Cached verification evidence differs"):
            flow.quality_summary()


class FastPipelineTest(Fixture):
    """Fast has no plan stage: after the specification is approved, tests, implementation and final review."""

    def refined(self, **detail):
        self.providers.detail.update(risk="low", pipeline="fast", **detail)
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        return self.cli("refine", "F001")

    def stages(self):
        return [stage for stage, _, _ in self.providers.seen]

    def flow(self, key="F001"):
        """The task as a fresh process sees it."""
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        load_tasks(self.root, cfg)
        task = cfg["tasks"][key]
        return Workflow(self.root, cfg, task, State(self.root / ".ai-factory/local" / key, task),
                        self.providers, self.gates)

    def test_fast_makes_three_model_calls_after_the_specification_is_approved(self):
        self.assertEqual(self.refined()[0], 0)
        code, output = self.cli("run", "F001")
        self.assertEqual(code, 0, output)
        state = self.state()
        self.assertEqual(state["stage"], "COMPLETED")
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review"])
        self.assertEqual(self.gates.calls, ["red", "green"], "the same build checks as a planned pipeline")
        self.assertEqual(set(state["approvals"]), {"baseline", "final"})
        self.assertNotIn("plan", state)
        visited = {event["to"] for event in state["events"]}
        self.assertFalse(visited & {"PLANNING", "PLAN_REVIEW", "PLAN_APPROVAL_REQUIRED"})
        final = state["approvals"]["final"]["binding"]
        self.assertEqual((final["pipeline"], final["risk"]), ("fast", "low"))
        self.assertEqual(final["diff_hash"], final["tested"], "the approved candidate is the one the checks ran on")
        self.assertTrue(final["final_review"] and final["exported_diff"])
        tests, implement, review = self.providers.inputs[1:]
        for prompt in (tests, implement, review):
            self.assertIn("This pipeline has no plan stage", prompt)
            self.assertNotIn("Current plan:", prompt)
        self.assertNotIn("Independent test strategy", tests)

    def test_fast_is_never_used_above_low_risk_and_the_task_takes_the_plan_instead(self):
        # A recommendation of Fast for riskier work was a refusal the owner could only read and retry. The
        # rule is the same: nothing above low risk runs without a plan. The task now gets the plan.
        for number, risk in enumerate(("normal", "security", "deep"), start=1):
            with self.subTest(risk=risk):
                self.providers.detail.update(risk=risk, pipeline="fast")
                key = f"F00{number}"
                self.assertEqual(self.cli("new", "bug", f"Change with {risk} risk")[0], 0)
                code, output = self.cli("refine", key)
                self.assertEqual(code, 0, output)
                self.assertEqual(output.count(f"[FACTORY] Pipeline standard instead of the recommended fast: the "
                                              f"refinement rated this task {risk}, and fast takes low risk only."), 1)
                data = self.flow(key).data
                self.assertEqual((data["stage"], data["pipeline"], data["refinement"]["pipeline"],
                                  data["refinement"]["risk"]), ("REFINED", "standard", "standard", risk))
                self.assertEqual(data["approvals"], {}, "nothing is approved for the owner")

    def test_words_in_the_description_do_not_decide_the_risk(self):
        # Live regression (F010): a one-line KDoc fix quoted `authorization = Authorization.bearer(token)`. The
        # controller read those words in the title as a security task, refused Fast and gave no way forward.
        self.providers.detail.update(risk="low", pipeline="fast")
        self.assertEqual(self.cli("new", "In the doc: HttpClientDsl(url, authorization = Authorization.bearer(token)) "
                                         "should say HttpKt, credentials and redirects untouched")[0], 0)
        code, output = self.cli("refine", "F001")
        self.assertEqual(code, 0, output)
        data = self.flow().data
        self.assertEqual((data["stage"], data["refinement"]["risk"], data["pipeline"]), ("REFINED", "low", "fast"))

    def test_the_owner_and_the_refinement_still_make_a_task_security(self):
        self.providers.detail.update(risk="low", pipeline="standard")
        self.assertEqual(self.cli("new", "security", "Tighten the token handling")[0], 0)
        self.assertEqual(self.cli("refine", "F001")[0], 0)
        self.assertEqual(self.flow().data["refinement"]["risk"], "security", "registered as security by the owner")
        self.providers.detail.update(risk="security", pipeline="standard")
        self.assertEqual(self.cli("new", "bug", "Keep query encoding stable")[0], 0)
        self.assertEqual(self.cli("refine", "F002")[0], 0)
        self.assertEqual(self.flow("F002").data["refinement"]["risk"], "security", "rated security by the refinement")

    def test_fast_asked_for_by_name_above_low_risk_is_refused_with_the_reason_and_the_way_on(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        code, output = self.cli("refine", "F001", "--pipeline", "fast")
        self.assertEqual(code, 1)
        self.assertIn("Selected pipeline does not satisfy the task risk: fast has no plan stage and takes low risk "
                      "only, and the refinement rated this task normal.", output)
        self.assertIn("./factory refine F001 --pipeline standard", output)
        calls = len(self.providers.seen)
        code, output = self.cli("refine", "F001", "--pipeline", "standard")  # the command the message gives
        self.assertEqual((code, self.flow().data["stage"], self.flow().data["pipeline"]), (0, "REFINED", "standard"),
                         output)
        self.assertEqual(len(self.providers.seen), calls, "the saved answer is judged again: no second model call")

    def test_a_task_registered_as_security_takes_the_plan_whatever_was_recommended(self):
        self.providers.detail.update(risk="low", pipeline="fast")
        self.assertEqual(self.cli("new", "security", "Tighten the token handling")[0], 0)
        code, output = self.cli("refine", "F001")
        self.assertEqual((code, self.flow().data["pipeline"], self.flow().data["refinement"]["risk"]),
                         (0, "standard", "security"), output)
        self.assertIn("this task was registered as kind security, and fast takes low risk only.", output)

    def test_an_explicit_pipeline_choice_wins_over_the_recommendation(self):
        # The refiner recommends; the owner decides. The risk rule still applies to the owner's choice.
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        self.providers.detail.update(risk="low", pipeline="fast")
        self.assertEqual(self.cli("refine", "F001", "--pipeline", "standard")[0], 0)
        self.assertEqual(self.flow().data["pipeline"], "standard")
        self.assertEqual(self.cli("new", "bug", "Keep query encoding stable")[0], 0)
        self.providers.detail.update(risk="low", pipeline="standard")
        self.assertEqual(self.cli("refine", "F002", "--pipeline", "fast")[0], 0)
        self.assertEqual(self.flow("F002").data["pipeline"], "fast")
        self.assertEqual(self.cli("new", "bug", "Keep header encoding stable")[0], 0)
        self.providers.detail.update(risk="normal", pipeline="standard")
        code, output = self.cli("refine", "F003", "--pipeline", "fast")
        self.assertEqual(code, 1)
        self.assertIn("Selected pipeline does not satisfy the task risk", output)

    def test_an_explicit_pipeline_is_applied_before_the_recommendation_is_judged(self):
        # Review finding: the refiner recommended fast for normal risk, and the refinement was refused for that
        # although the owner had asked for standard, which normal risk allows.
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        self.providers.detail.update(risk="normal", pipeline="fast")
        code, output = self.cli("refine", "F001", "--pipeline", "standard")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.flow().data["pipeline"], "standard")
        self.assertEqual(self.flow().data["stage"], "REFINED")

    def test_the_final_approval_of_a_fast_task_rests_on_the_scope_approval(self):
        self.refined()
        self.assertEqual(self.cli("approve", "F001")[0], 0)
        self.assertEqual(self.cli("run", "F001", "--non-interactive")[0], 0)
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED")
        path = self.root / ".ai-factory/local/F001/state.json"
        state = json.loads(path.read_text())
        state["approvals"]["baseline"]["binding"]["risk"] = "normal"
        path.write_text(json.dumps(state))
        code, output = self.cli("approve", "F001")
        self.assertEqual(code, 1)
        self.assertIn("no longer applies", output)
        self.assertNotIn("final", self.state()["approvals"])

    def test_a_final_review_that_requires_changes_is_corrected_verified_and_reviewed_again(self):
        self.refined()
        self.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "correct":
                result.data["changes"] = [{"path": legacy.PROD_PATH, "before": "implemented\n", "after": "corrected\n"}]
            return result

        self.providers.invoke = invoke
        code, output = self.cli("run", "F001")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review", "correct", "final-review"])
        self.assertEqual(self.gates.calls, ["red", "green", "green"], "a corrected candidate is verified again")
        self.assertEqual((self.state()["stage"], self.state()["corrections"]), ("COMPLETED", 1))

    def test_plan_commands_say_what_to_run_and_leave_a_fast_task_where_it_is(self):
        self.refined()
        self.assertEqual(self.cli("approve", "F001")[0], 0)
        for command in ("plan", "review-plan"):
            code, output = self.cli(command, "F001")
            self.assertEqual(code, 1)
            self.assertIn("Pipeline fast has no plan stage. Use: ./factory run F001", output)
        self.assertEqual(self.state()["stage"], "REFINED")
        self.assertEqual(self.stages(), ["refine"])

    def test_status_and_scope_approval_describe_a_pipeline_without_a_plan(self):
        self.refined()
        info = json.loads(self.cli("status", "F001", "--json")[1])["tasks"][0]
        self.assertEqual((info["pipeline"], info["now"]), ("fast", "Scope approval"))
        self.assertEqual(info["left"], ["Tests", "RED check", "Implementation", "GREEN check", "Final review",
                                        "Final approval"])
        flow = self.flow()
        flow.prepare(write=False)
        summary = views.approval_summary(flow, "baseline", flow.approval_value("baseline"))
        self.assertIn("Pipeline fast has no plan stage", summary)
        self.assertIn("This is the only approval before you approve the verified result.", summary)
        self.assertEqual(self.cli("approve", "F001")[0], 0)
        info = json.loads(self.cli("status", "F001", "--json")[1])["tasks"][0]
        self.assertEqual((info["status"], info["now"]),
                         ("Specification approved, ready to write the tests and the change", "Tests"))
        self.assertEqual([model["role"] for model in info["models"]], ["test_writer"])
        self.assertIn("Specification approved, ready to write the tests and the change", self.cli("list")[1])

    def test_whether_a_pipeline_plans_is_shared_policy_and_not_a_personal_setting(self):
        self.refined()
        self.assertEqual(self.cli("approve", "F001")[0], 0)
        flow = self.flow()
        before = flow.policy_hash()
        flow.cfg["pipelines"]["fast"]["plan"] = True
        self.assertNotEqual(flow.policy_hash(), before, "an approval is bound to whether the pipeline plans")
        config = self.root / ".ai-factory/factory.toml"
        (config.parent / "factory.local.toml").write_text("[pipelines.standard]\nplan = false\n")
        with self.assertRaisesRegex(Blocked, "Invalid local pipeline override"):
            load_config(config)
        (config.parent / "factory.local.toml").unlink()
        config.write_text(config.read_text().replace("plan = false", 'plan = "no"'))
        with self.assertRaisesRegex(Blocked, "Invalid plan setting in fast"):
            load_config(config)

    def test_a_planned_pipeline_still_plans_reviews_and_asks_for_plan_approval(self):
        self.assertEqual(self.cli("new", "bug", "Keep path encoding stable")[0], 0)
        self.assertEqual(self.cli("refine", "F001")[0], 0)
        self.assertEqual(self.cli("run", "F001")[0], 0)
        self.assertEqual(self.stages(), ["refine", "plan", "review", "review", "tests", "implement", "final-review"])
        self.assertEqual(set(self.state()["approvals"]), {"baseline", "plan", "final"})


if __name__ == "__main__":
    unittest.main()
