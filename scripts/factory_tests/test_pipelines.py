"""Two pipelines for new work, and who runs a role kept apart from which steps run.

The real CLI runs here with fake agents and fake build checks. What is proved: what the owner is shown
about pipelines, models and effort, that a retired pipeline is refused by name with what to use instead,
and that security work in standard shows and runs its independent security reviews.
"""
import unittest

import test_fast_flow as fast
import test_presentation as presentation
from httpkt_factory import onboarding
from httpkt_factory.core import Blocked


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
        for retired in ("security ", "deep", "medium-implementation", "retired"):
            self.assertNotIn(retired, pipelines)

    def test_a_retired_pipeline_is_shown_as_retired_with_the_model_it_kept(self):
        output = self.ok("models", "--pipeline", "security")
        self.assertIn("Pipeline security is retired and keeps the model and effort it had.", output)
        self.assertRegex(output, r"developer\s+codex\s+gpt-6\.2-sol\s+high\s+security\n")
        self.assertRegex(output, r"security\s+approve specification → plan .* · retired, takes no new work\n")
        with self.assertRaisesRegex(Blocked, "Unknown pipeline: medium. There are: fast, standard"):
            self.cli("models", "--pipeline", "medium")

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


class RetiredTest(fast.FastFlow):
    def test_asking_for_a_retired_pipeline_is_refused_with_what_to_use(self):
        self.providers.detail.update(risk="security", pipeline="standard")
        self.ok("new", "bug", "Keep path encoding stable")
        code, output = self.cli("refine", "F001", "--pipeline", "security")
        self.assertEqual(code, 1)
        self.assertIn("Pipeline security is retired and takes no new work. Use fast or standard: security work gets "
                      "its security review from the task's risk.", output)
        self.assertNotIn("refinement", self.flow().data)
        self.ok("refine", "F001", "--pipeline", "standard")
        self.assertEqual(self.flow().data["pipeline"], "standard")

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
