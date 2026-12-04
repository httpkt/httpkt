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
import unittest
from unittest.mock import patch

import test_factory as legacy
import test_intake as phase3
import factory
from httpkt_factory import rules
from httpkt_factory.core import Blocked, State
from httpkt_factory.providers import ProcessFailure
from httpkt_factory.workflow import Workflow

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
        with patch("factory.flow_for", side_effect=build), patch("factory.terminal_confirm", return_value=True), \
                redirect_stdout(out), redirect_stderr(out):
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
        code, _ = self.cli("resume", "F001")
        self.assertEqual(code, 0)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertTrue(self.providers.claude, "the remembered choice still authorizes Claude")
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
        copy = Path(folder.name) / "httpkt_factory"
        shutil.copytree(rules.CONTROLLER, copy, ignore=shutil.ignore_patterns("__pycache__"))
        return copy

    def test_only_modules_that_enforce_approvals_and_gates_are_guarded(self):
        self.assertEqual(set(rules.GUARDED), {"core.py", "providers.py", "quality.py", "intake.py", "rules.py"})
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


if __name__ == "__main__":
    unittest.main()
