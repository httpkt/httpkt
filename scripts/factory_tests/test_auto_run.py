"""--auto: one command answers the approvals a person would give, and stops where a person is needed.

The real CLI runs here with fake agents and fake build checks, and with nobody at the terminal. What is
proved: that no question is asked, that every approval is stored as automatic with the command, that the
run ends in a local commit and never in a merge, and each case where it stops with nothing approved.
"""
import unittest

import test_factory as legacy
import test_fast_flow as fast
import factory
from httpkt_factory.core import Blocked

NEW = ("new", "bug", "Keep path encoding stable", "--auto")
TYPED = "./factory new bug 'Keep path encoding stable' --auto"


class AutoRun(fast.FastFlow):
    def auto(self, *argv):
        code, output = self.cli(*argv)
        return code, output + self.err.getvalue()

    def actors(self):
        return {kind: item["actor"] for kind, item in self.state()["approvals"].items()}

    def committed(self):
        return bool(self.git("for-each-ref", "refs/heads/factory/F001"))


class FromOneSentenceTest(AutoRun):
    def test_a_sentence_becomes_a_local_commit_with_no_question_asked(self):
        branch = self.git("rev-parse", "--abbrev-ref", "HEAD")  # main or master, as this Git names it
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review"])
        self.assertEqual((self.questions, self.model_questions, self.asked), ([], [], []), "nobody was asked")
        self.assertTrue(self.committed())
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD"), branch, "the owner's branch is not moved")
        self.assertIn("Automatic run finished: F001 is committed as ", output)
        self.assertIn("Nothing was merged or pushed", output)

    def test_every_approval_is_stored_as_automatic_with_the_command(self):
        self.auto(*NEW)
        self.assertEqual(self.actors(), {"baseline": f"automatic · {TYPED}", "final": f"automatic · {TYPED}"})
        notes = [event["note"] for event in self.state()["events"]]
        self.assertIn("Automatic run approved the verified candidate. The source checkout was not integrated.", notes)
        self.assertFalse([note for note in notes if note.startswith("Owner approved")])

    def test_what_was_approved_is_printed_as_a_person_would_have_read_it(self):
        _, output = self.auto(*NEW)
        self.assertIn(f"[FACTORY] Automatic run · {TYPED}", output)
        self.assertIn("Stops for a person at:", output)
        self.assertIn("Scope approval · F001", output)
        self.assertIn("Approving also says yes to these 3 model calls", output)
        self.assertIn(f"Automatically, by {TYPED}", output)
        self.assertIn("at most 6 model calls for F001 (4 made or planned, 2 more", output)

    def test_a_plan_is_approved_the_same_way_in_the_standard_pipeline(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(sorted(self.actors()), ["baseline", "final", "plan"])
        self.assertEqual(set(self.actors().values()), {f"automatic · {TYPED}"})
        self.assertEqual(self.questions, [])

    def test_a_refined_task_is_taken_on_with_run(self):
        self.registered()
        code, output = self.auto("run", "F001", "--auto")
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual(self.actors()["final"], "automatic · ./factory run F001 --auto")
        self.assertEqual(output.count("[FACTORY] Automatic run · ./factory run F001 --auto"), 1)

    def test_an_approval_a_person_gave_is_still_stored_as_theirs(self):
        self.terminal, self.answer = True, "commit"
        self.ok("new", "bug", "Keep path encoding stable")
        self.assertEqual(set(self.actors().values()), {"terminal owner"})


class StopsForAPersonTest(AutoRun):
    def stopped(self, *argv, stage="REFINED", approvals=()):
        code, output = self.auto(*argv)
        data = self.flow().data
        self.assertEqual((code, data["stage"], sorted(data["approvals"])),
                         (factory.STOPPED, stage, sorted(approvals)), output)
        self.assertFalse(self.committed())
        self.assertEqual(self.questions, [], "it stops; it does not ask")
        return output

    def test_claude_needs_the_flag_because_nobody_is_asked(self):
        self.providers.claude = False
        output = self.stopped(*NEW, stage="BACKLOG")
        self.assertEqual(self.stages(), [], "no model was called")
        self.assertIn("add --authorize-claude to the command", output)

    def test_a_run_says_the_same_before_the_scope_is_approved(self):
        self.registered()
        self.providers.claude = False
        output = self.stopped("run", "F001", "--auto")
        self.assertEqual(self.stages(), [])
        self.assertRegex(output, r"\./factory run F001 --auto .*--authorize-claude")

    def test_a_specification_that_is_not_ready(self):
        self.providers.detail.update(outcome="needs_clarification")
        output = self.stopped(*NEW)
        self.assertEqual(self.stages(), ["refine"])
        self.assertIn("the refinement says needs_clarification, not ready. Nothing was approved.", output)

    def test_risk_security_and_deep_are_approved_by_a_person(self):
        for risk in ("security", "deep"):
            with self.subTest(risk=risk):
                self.setUp()
                self.providers.detail.update(risk=risk, pipeline="standard")
                output = self.stopped(*NEW)
                self.assertEqual(self.stages(), ["refine"], "nothing was planned or written")
                self.assertIn(f"stopped before this approval: the task's risk is {risk}", output)
                self.assertIn("./factory approve F001", output)
                self.tearDown()

    def test_a_changed_source_is_not_given_a_new_baseline(self):
        self.registered()
        self.ok("approve", "F001")
        (self.root / legacy.PROD_PATH).write_text("the owner went on working\n")
        code, output = self.auto("run", "F001", "--auto")
        self.assertEqual((code, self.stages(), self.committed()), (factory.STOPPED, [], False), output)
        self.assertEqual(self.actors(), {}, "the change invalidated the approval, and no automatic one replaced it")
        self.assertIn("approve F001 --baseline", output)

    def test_a_final_review_that_wants_more_evidence(self):
        self.registered()
        self.providers.forced_verdicts["final-review"] = "BLOCKED"
        output = self.stopped("run", "F001", "--auto", stage="BLOCKED", approvals=["baseline"])
        self.assertIn("Automatic run stopped for you: Final review requires more evidence", output)

    def test_planned_calls_above_the_limit_stop_before_the_scope(self):
        output = self.stopped(*NEW, "--max-calls", "3")
        self.assertEqual(self.stages(), ["refine"])
        self.assertIn("the task would use 4 model calls, more than the 3 this command allows (--max-calls)", output)

    def test_a_correction_beyond_the_limit_is_not_bought(self):
        self.fail_the_first_build()
        output = self.stopped(*NEW, "--max-calls", "4", stage="PAUSED", approvals=["baseline"])
        self.assertEqual(self.stages(), ["refine", "tests", "implement"], "the build failed and no model was asked")
        self.assertIn("1 model call beyond the 3 approved · not allowed within the limit of 4", output)
        self.assertIn("Waiting for your yes to 1 model call beyond the 3 approved with the scope", output)
        self.assertEqual(self.state()["model_calls"]["extra"], 0)

    def test_the_limit_goes_with_auto_and_is_a_positive_number(self):
        for argv in (("run", "F001", "--max-calls", "3"), ("run", "F001", "--auto", "--max-calls", "0")):
            with self.subTest(argv=argv), self.assertRaisesRegex(Blocked, "--max-calls N goes with --auto"):
                self.cli(*argv)

    def test_auto_is_a_flag_and_no_settings_file_can_turn_it_on(self):
        local = self.root / ".ai-factory/factory.local.toml"
        local.write_text("[factory]\nauto = true\n")
        with self.assertRaises(Blocked):
            self.cli("status")
        local.unlink()
        self.registered()
        self.cli("run", "F001", "--non-interactive")
        self.assertEqual((self.state()["stage"], self.state()["approvals"]), ("REFINED", {}))


class WithinTheLimitTest(AutoRun):
    def test_a_failed_build_is_corrected_inside_the_default_limit(self):
        builds = self.fail_the_first_build()
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "correct", "final-review"])
        self.assertEqual(len(builds), 2)
        self.assertIn("1 model call beyond the 3 approved · allowed within the limit of 6", output)
        self.assertEqual(self.state()["model_calls"]["extra"], 1)

    def test_a_review_that_wants_changes_gets_one_correction_and_its_review(self):
        self.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review", "correct", "final-review"])
        self.assertIn("2 model calls beyond the 3 approved · allowed within the limit of 6", output)

    def test_a_second_round_of_changes_is_beyond_it(self):
        original, reviews = self.providers.invoke, []

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "final-review":
                reviews.append(1)
                result.data["verdict"] = "CHANGES_REQUIRED"
            return result

        self.providers.invoke = invoke
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.committed()), (factory.STOPPED, False), output)
        self.assertEqual(len(reviews), 2, "the first review and the one of the correction")
        self.assertIn("not allowed within the limit of 6", output)
        self.assertNotIn("final", self.state()["approvals"])


if __name__ == "__main__":
    unittest.main()
