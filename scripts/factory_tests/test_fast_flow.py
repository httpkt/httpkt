"""One command from a sentence to the final approval, with the model calls shown and said yes to first.

The real CLI runs here with fake agents and fake build checks. What is proved: which questions the owner
gets and in which order, that no model call starts without one of those answers, and that every local
step calls no model.
"""
import re
import unittest

import test_factory as legacy
import test_commit as committing

FAILED = [{"gate": "MAVEN-JAVA-21", "passed": False, "exit_code": 1, "tests": 2, "failures": 1, "errors": 0,
           "failure_details": [{"suite": "pkg.Other", "test": "redaction", "type": "org.opentest4j.AssertionFailedError",
                                "message": "expected: <a> but was: <b>"}]},
          {"gate": "MAVEN-JAVA-11", "passed": False, "reason": "MAVEN-JAVA-21 failed first"},
          {"gate": "CONSUMERS", "passed": False, "reason": "MAVEN-JAVA-21 did not pass"}]


class FastFlow(committing.Committing):
    def setUp(self):
        super().setUp()
        self.providers.detail.update(risk="low", pipeline="fast")
        self.look = "\n"  # Enter at the offer to look at the candidate first
        original, self.corrections = self.providers.invoke, 0

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "correct":  # the fake writer answers a correction with a change of its own
                self.corrections += 1
                result.data["changes"] = [{"path": legacy.PROD_PATH, "before": (cwd / legacy.PROD_PATH).read_text(),
                                           "after": f"corrected {self.corrections}\n"}]
            return result

        self.providers.invoke = invoke

    def stages(self):
        return [stage for stage, _, _ in self.providers.seen]

    def fail_the_first_build(self):
        passing, builds = self.gates.green, []

        def green(task, workspace, evidence, before, edited):
            builds.append(len(self.providers.seen))
            return [dict(record) for record in FAILED] if len(builds) == 1 else passing(task, workspace, evidence,
                                                                                       before, edited)
        self.gates.green = green
        return builds

    def registered(self):
        """A refined Fast task, made step by step as before."""
        self.ok("new", "bug", "Keep path encoding stable")
        self.ok("refine", "F001")
        self.providers.seen.clear()


class OneCommandTest(FastFlow):
    def test_one_command_and_three_answers_take_a_sentence_to_a_local_commit(self):
        self.terminal, self.answer = True, "commit"
        output = self.ok("new", "bug", "Keep path encoding stable")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review"])
        self.assertEqual([kind for kind, _ in self.model_questions], ["start"], "one question before the first call")
        self.assertEqual(self.offers, [("baseline", None), ("final", "factory/F001")])
        decisions = [question for question in self.questions if "Look at the candidate" not in question]
        self.assertEqual(len(decisions), 3, "the first model call, the scope with its calls, the result")
        self.assertEqual(len(self.questions), 4, "and the standing offer to look at the candidate first")
        self.assertTrue(self.git("rev-parse", "--verify", "refs/heads/factory/F001"))
        self.assertIn("Committed ", output)

        # Before the first call: which model, as which role, for what, and how many.
        start = self.model_questions[0][1]
        self.assertIn("[MODEL] 1 planned call", start)
        self.assertRegex(start, r"refine\s+refiner\s+codex/gpt-6.2-sol · effort high\s+turns your description into a specification")
        self.assertLess(output.index("F001 · registered"), output.index("[MODEL] F001 · refine · refiner"))

        # The scope approval names the group it also says yes to.
        scope = self.asked[0][2]
        self.assertIn("Approving also says yes to these 3 model calls, on your subscriptions:", scope)
        for line in (r"tests\s+test_writer\s+gemini/gemini-4-hydrogen-medium · model preset\s+writes the tests",
                     r"implement\s+developer\s+codex/gpt-6.2-sol · effort medium\s+writes the change",
                     r"final-review\s+code_reviewer\s+claude/claude-fable-5-2 · effort high\s+reviews the verified candidate "
                     "independently"):
            self.assertRegex(scope, line)
        self.assertIn("Any model call beyond these asks you first.", scope)
        self.assertEqual(self.state()["model_calls"],
                         {"planned": {"tests": 1, "implement": 1, "final-review": 1},
                          "started": {"tests": 1, "implement": 1, "final-review": 1}, "extra": 0})

        # After each call: the result and the existing Markdown report, as a path from the repository root.
        self.assertIn("Specification · .ai-factory/local/tasks/F001/SPEC.md", output)
        for stage, fact in (("refine", ""), ("tests", " · 1 file changed"), ("implement", " · 1 file changed"),
                            ("final-review", "")):
            verdict = "APPROVED" if stage == "final-review" else "DELIVERED"
            found = re.search(rf"\[MODEL\] {stage} · {verdict} · \d+ s{fact} · (\.ai-factory/local/F001/\S+/report\.md)",
                              output)
            self.assertIsNotNone(found, stage)
            self.assertTrue((self.root / found.group(1)).is_file(), "the report is where the line says")
        self.assertIn("Model use   4 calls so far (final-review 1, implement 1, refine 1, tests 1) · 4 in this run",
                      output)

    def test_no_to_the_first_question_calls_no_model(self):
        self.terminal, self.models["start"] = True, False
        output = self.ok("new", "bug", "Keep path encoding stable")
        self.assertEqual((self.stages(), self.flow().data["stage"]), ([], "BACKLOG"))
        self.assertIn("No model was called.", output)
        self.assertIn("Next: Refine the request against the repository (one model call).", output)
        self.assertEqual(self.asked, [], "and nothing was put up for approval")

    def test_without_a_terminal_new_registers_the_task_and_stops_as_before(self):
        output = self.ok("new", "bug", "Keep path encoding stable")
        self.assertEqual((self.stages(), self.model_questions, self.asked), ([], [], []))
        self.assertIn("F001 · registered", output)
        self.assertIn("./factory refine F001", output)

    def test_claude_is_authorized_on_the_command_and_its_absence_is_said_before_anything_runs(self):
        self.terminal, self.providers.claude = True, False
        output = self.ok("new", "bug", "Keep path encoding stable")
        self.assertEqual((self.stages(), self.model_questions), ([], []))
        self.assertIn("Claude is the model for code_reviewer", output)
        self.assertIn("./factory new bug 'Keep path encoding stable' --authorize-claude", output)

        self.terminal = False
        self.ok("refine", "F001")
        self.providers.seen.clear()
        code, _ = self.cli("run", "F001")
        self.assertEqual((code, self.asked, self.stages()), (1, [], []), "said before the scope is approved")
        self.assertIn("Nothing was approved and no model was called.", self.err.getvalue())
        self.assertNotIn("model_calls", self.state())


class ExtraCallsTest(FastFlow):
    def test_a_failed_build_asks_before_the_correction_and_no_means_no_call(self):
        self.registered()
        builds = self.fail_the_first_build()
        self.models["extra"] = False
        code, output = self.cli("run", "F001")
        self.assertEqual((code, self.state()["stage"], self.state()["resume_stage"]), (1, "PAUSED", "IMPLEMENTATION"))
        self.assertEqual(self.stages(), ["tests", "implement"], "the build failed and no model was asked about it")
        (kind, question), = self.model_questions
        self.assertEqual(kind, "extra")
        self.assertIn("[MODEL] 1 call beyond the 3 you approved for F001", question)
        self.assertIn("Why: Quality checks failed: MAVEN-JAVA-21. Not run: MAVEN-JAVA-11", question)
        self.assertRegex(question, r"correct\s+developer\s+codex/gpt-6.2-sol · effort medium\s+corrects the change")
        self.assertIn("Stopped     Waiting for your yes to 1 model call beyond the 3 approved with the scope: "
                      "correct by developer on codex/gpt-6.2-sol", output)
        self.assertIn("Waiting for approval · extra model calls", output)
        self.assertIn("./factory resume F001", output)

        self.models["extra"], self.answer = True, True
        self.ok("resume", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(self.stages(), ["tests", "implement", "correct", "final-review"])
        self.assertEqual([kind for kind, _ in self.model_questions], ["extra", "extra"],
                         "asked again on resume, and not about the final review that was approved with the scope")
        self.assertEqual(builds, [2, 3], "each build ran with no model call between it and its result")
        self.assertEqual(self.state()["model_calls"]["extra"], 1)
        self.assertIn("1 beyond the 3 approved with the scope, each with your yes", self.ok("status", "F001"))

    def test_a_review_that_wants_changes_asks_once_for_the_correction_and_the_new_review(self):
        self.registered()
        self.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
        self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(self.stages(), ["tests", "implement", "final-review", "correct", "final-review"])
        (kind, question), = self.model_questions
        self.assertIn("[MODEL] 2 calls beyond the 3 you approved for F001", question)
        self.assertIn("Why: The final review requires changes.", question)
        self.assertRegex(question, r"correct\s+developer")
        self.assertRegex(question, r"final-review\s+code_reviewer\s+claude/claude-fable-5-2")
        self.assertEqual(self.state()["model_calls"]["extra"], 2)

    def test_calls_beyond_the_scope_wait_when_there_is_nobody_to_ask(self):
        self.registered()
        self.ok("approve", "F001")
        self.fail_the_first_build()
        code, output = self.cli("run", "F001", "--non-interactive")
        self.assertEqual((code, self.state()["stage"]), (1, "PAUSED"))
        self.assertEqual((self.stages(), self.model_questions), (["tests", "implement"], []))
        self.assertIn("Waiting for your yes to 1 model call beyond the 3 approved with the scope", output)


class DisplayTest(FastFlow):
    def test_a_pipeline_with_a_plan_shows_and_counts_its_own_group(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.registered()
        output = self.ok("run", "F001")
        scope = self.asked[0][2]
        self.assertIn("Approving also says yes to these 6 model calls", scope)
        for stage, role in (("plan", "planner"), ("review", "architect"), ("review", "tester"),
                            ("tests", "test_writer"), ("implement", "developer"), ("final-review", "code_reviewer")):
            self.assertRegex(scope, rf"{stage}\s+{role}\s")
        calls = self.state()["model_calls"]
        self.assertEqual((calls["started"], calls["extra"]), (calls["planned"], 0), "the two reviews run side by side")
        self.assertEqual(self.model_questions, [])
        self.assertIn("· 6 in this run, 1 earlier", output)

    def test_sizes_and_token_counts_are_shown_only_when_asked_for(self):
        self.registered()
        self.ok("approve", "F001")
        quiet = self.ok("run", "F001")
        self.assertRegex(quiet, r"\[MODEL\] F001 · tests · test_writer · gemini/gemini-4-hydrogen-medium · model preset · "
                                r"writes the tests\n")
        self.assertNotIn("usage unreported", quiet)
        self.assertIsNone(re.search(r"\[MODEL\].* \d+ B\n", quiet))

    def test_verbose_adds_them(self):
        self.registered()
        self.ok("approve", "F001")
        loud = self.ok("run", "F001", "--verbose")
        self.assertRegex(loud, r"\[MODEL\] F001 · tests · .* · writes the tests · \d+ B\n")
        self.assertRegex(loud, r"\[MODEL\] tests · DELIVERED · \d+ s · 1 file changed · usage unreported · \.ai-factory/")


if __name__ == "__main__":
    unittest.main()
