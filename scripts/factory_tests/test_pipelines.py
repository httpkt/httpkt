"""Two pipelines, and who runs a role kept apart from which steps run.

The real CLI runs here with fake agents and fake build checks. What is proved: what the owner is shown
about pipelines, models and effort, and that security work in standard shows and runs its independent
security reviews.
"""
import re
import tempfile
import unittest
from pathlib import Path

import test_fast_flow as fast
import test_presentation as presentation
from factory_engine import onboarding, views
from factory_engine.core import Blocked, load_config
from factory_engine.providers import ADAPTERS, effort_of


class ShownApartTest(fast.FastFlow):
    def test_models_answers_who_runs_a_role_and_which_steps_a_pipeline_has(self):
        output = self.ok("models")
        roles, pipelines = output.split("[FACTORY] Pipelines · ")
        self.assertIn("[FACTORY] Models · who runs each role. Set per role, the same in every pipeline.", roles)
        self.assertRegex(roles, r"role\s+provider\s+model\s+effort\s+used in\n")
        self.assertRegex(roles, r"developer\s+codex\s+gpt-6\.2-sol\s+medium\s+fast, standard\n")
        self.assertRegex(roles, r"test_writer\s+gemini\s+gemini-4-hydrogen-medium\s+model preset\s+fast, standard\n")
        self.assertRegex(roles, r"planner\s+codex\s+gpt-6\.2-sol\s+high\s+standard\n")
        self.assertRegex(roles, r"security_reviewer\s+claude\s+claude-fable-5-2\s+high\s+"
                                r"standard · security or deep risk only\n")
        self.assertIn("model preset: the provider has no effort setting", roles)
        self.assertIn("the steps a task goes through. Chosen per task, never changes a model or its effort.", pipelines)
        self.assertRegex(pipelines, r"fast\s+approve specification → tests → change → build checks → final review → "
                                    r"approve result · low risk only\n")
        self.assertRegex(pipelines, r"standard\s+approve specification → plan → plan reviews → approve plan → tests")
        self.assertIn("--pipeline fast|standard decides", pipelines)
        for removed in ("security ", "deep", "medium-implementation"):
            self.assertNotIn(removed, pipelines)
        with self.assertRaisesRegex(Blocked, "Unknown pipeline: medium. There are: fast, standard"):
            self.cli("models", "--pipeline", "medium")

    def test_a_role_that_names_no_effort_is_shown_with_what_its_provider_is_sent(self):
        # Regression: a role moved to Claude without an effort was shown as "model preset" and run at high.
        self.ok("new", "bug", "Keep path encoding stable")
        cfg, flow = load_config(self.root / ".ai-factory/factory.toml"), self.flow()
        with tempfile.TemporaryDirectory() as folder:
            schema = Path(folder) / "schema.json"
            schema.write_text("{}")
            for provider, model, sent in (("claude", "claude-sonnet-5-5", "high"), ("codex", "gpt-6.2-sol", "high"),
                                          ("gemini", "gemini-4-carbon-medium", None)):
                with self.subTest(provider=provider):
                    role = {"provider": provider, "model": model, "instructions": "agents/tester.md"}
                    cfg["roles"]["test_writer"] = role
                    shown = sent or "model preset"
                    self.assertEqual(effort_of(role), sent)
                    self.assertRegex("\n".join(onboarding.models_text(cfg, ["fast", "standard"])),
                                     rf"test_writer\s+{provider}\s+{re.escape(model)}\s+{shown}\s+fast, standard\n")
                    call = flow.call("tests", "test_writer", role)
                    self.assertEqual(call["effort"], sent, "what the owner approves and what is recorded")
                    self.assertIn(f"{provider}/{model} · " + (f"effort {sent}" if sent else "model preset"),
                                  views.calls_text([call])[0])
                    argv = ADAPTERS[provider].command("tool", [], role, schema)
                    line = " ".join(argv)
                    if provider == "codex":
                        self.assertIn('model_reasoning_effort="high"', line)
                    elif provider == "claude":
                        self.assertEqual(argv[argv.index("--effort") + 1], "high")
                    else:
                        self.assertNotIn("--effort", argv, "nothing is sent, so nothing is claimed")
                    # An effort the role names is shown and sent as it is, on every provider.
                    named = {**role, "effort": "low"}
                    self.assertEqual((effort_of(named), flow.call("tests", "test_writer", named)["effort"]), ("low", "low"))
                    self.assertIn("low", " ".join(ADAPTERS[provider].command("tool", [], named, schema)))

    def test_status_config_and_doctor_name_effort_and_keep_it_apart_from_the_pipeline(self):
        self.ok("new", "bug", "Keep path encoding stable")
        status = self.ok("status", "F001")
        self.assertIn("Next model  refiner: codex / gpt-6.2-sol · effort high", status)
        config = self.ok("config")
        self.assertIn("pipelines    fast, standard · the steps a task goes through, chosen per task", config)
        self.assertIn("models       provider, model and effort per role, the same in every pipeline", config)
        self.assertIn("Choose a pipeline for a task: ./factory refine ID --pipeline fast|standard", config)
        doctor = onboarding.doctor_text(self.root, presentation.machine())
        self.assertIn("Pipelines, the steps a task goes through: fast, standard", doctor)
        self.assertIn("Models, who runs each role (provider, model, effort), the same in every pipeline", doctor)

    def test_a_run_names_effort_as_effort_on_every_model_line(self):
        self.registered()
        self.ok("approve", "F001")
        output = self.ok("run", "F001")
        self.assertIn("[MODEL] F001 · implement · developer · codex/gpt-6.2-sol · effort medium · writes the change", output)
        self.assertIn("[MODEL] F001 · final-review · code_reviewer · claude/claude-fable-5-2 · effort high · ", output)


class SecurityRiskPipelineTest(fast.FastFlow):
    def test_security_work_in_standard_shows_and_runs_both_security_reviews(self):
        self.providers.detail.update(risk="security", pipeline="standard")
        self.registered()
        self.ok("run", "F001")
        scope = self.asked[0][2]
        self.assertIn("Approving also says yes to these 8 model calls", scope)
        self.assertRegex(scope, r"review\s+security_reviewer\s+claude/claude-fable-5-2 · effort high")
        self.assertRegex(scope, r"final-review\s+security_reviewer\s+claude/claude-fable-5-2 · effort high")
        self.assertEqual(sorted(self.stages()), sorted(["plan", "review", "review", "review", "tests", "implement",
                                                        "final-review", "final-review"]))
        self.assertEqual(self.model_questions, [], "the security reviews were part of the approved group")
        self.assertEqual(self.state()["model_calls"]["extra"], 0)


if __name__ == "__main__":
    unittest.main()
