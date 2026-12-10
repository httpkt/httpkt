"""--auto: one command answers the approvals a person would give, and stops where a person is needed.

The real CLI runs here with fake agents and fake build checks, and with nobody at the terminal. What is
proved: that no question is asked, that every approval is stored as automatic with the command, that the
run ends in a local commit and never in a merge, and each case where it stops with nothing approved.
"""
import contextlib
import io
import json
import re
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_factory as legacy
import test_fast_flow as fast
import factory
from factory_engine.core import Blocked, load_config
from factory_engine.providers import SignInRequired
from factory_engine.rules import OWNER
import test_resilience as resilience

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

    def test_the_commit_message_says_the_final_approval_was_automatic(self):
        # Regression: the message said "Final approval by the owner" for an approval --auto gave.
        self.auto(*NEW)
        message = self.git("log", "-1", "--format=%B", "factory/F001")
        self.assertIn(f"Final approval by an automatic run ({TYPED}): ", " ".join(message.split()))
        self.assertNotIn("by the owner", message)

    def test_what_was_approved_is_printed_as_a_person_would_have_read_it(self):
        _, output = self.auto(*NEW)
        self.assertIn(f"[FACTORY] Automatic run · {TYPED}", output)
        self.assertIn("Stops for a person at:", output)
        self.assertIn("Scope approval · F001", output)
        self.assertIn("Approving also says yes to these 3 model calls", output)
        self.assertIn(f"Automatically, by {TYPED}", output)
        self.assertIn("risk deep", output)
        self.assertIn("a second round of model calls beyond the approved ones", output)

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

    def test_claude_needs_the_projects_consent_because_nobody_is_asked(self):
        self.providers.claude = False
        output = self.stopped(*NEW, stage="BACKLOG")
        self.assertEqual(self.stages(), [], "no model was called")
        self.assertIn("[FACTORY] Factory setup required", output)
        self.assertIn("Run:\n  ./factory setup", output)
        self.assertIn("No model call was started.", output)

    def test_a_run_says_the_same_before_the_scope_is_approved(self):
        self.registered()
        self.providers.claude = False
        output = self.stopped("run", "F001", "--auto")
        self.assertEqual(self.stages(), [])
        self.assertIn("Then:\n  ./factory run F001 --auto\n", output)

    def test_a_specification_that_is_not_ready(self):
        self.providers.detail.update(outcome="needs_clarification")
        output = self.stopped(*NEW)
        self.assertEqual(self.stages(), ["refine"])
        self.assertIn("the refinement says needs_clarification, not ready. Nothing was approved.", output)

    def test_risk_deep_is_approved_by_a_person(self):
        self.providers.detail.update(risk="deep", pipeline="standard")
        output = self.stopped(*NEW)
        self.assertEqual(self.stages(), ["refine"], "nothing was planned or written")
        self.assertIn("stopped before this approval: the task's risk is deep", output)
        self.assertIn("./factory approve F001", output)

    def test_risk_security_goes_by_itself_and_keeps_its_independent_security_reviews(self):
        # The owner's decision of 2026-12-10, after F001 stopped for nine minutes at its scope: only the
        # highest risk waits for a person. What a security task gets on top is unchanged: the security review
        # of the plan and of the candidate, each of which has to end in APPROVED.
        for terminal in (False, True):
            with self.subTest(terminal=terminal):
                self.setUp()
                self.terminal = terminal
                self.providers.detail.update(risk="security", pipeline="standard")
                code, output = self.auto(*NEW)
                self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
                self.assertEqual((self.asked, self.model_questions), ([], []), "nobody was asked")
                self.assertEqual(self.actors(), {kind: f"automatic · {TYPED}" for kind in ("baseline", "plan", "final")})
                state = self.state()
                self.assertEqual(state["reviews"]["review"]["security_reviewer"]["verdict"], "APPROVED")
                self.assertEqual(state["security_final_review"]["verdict"], "APPROVED")
                self.assertEqual(self.stages().count("review"), 3, "architect, tester and the security reviewer")
                self.assertEqual(self.stages().count("final-review"), 2, "the security review, then the code review")
                self.assertEqual(output.count(f"Automatically, by {TYPED} · risk security, with the independent "
                                              "security review of the plan and of the candidate"), 3)
                self.assertIn("Nothing was merged or pushed", output)
                self.tearDown()

    def test_the_owner_at_the_terminal_is_asked_at_the_risk_only_a_person_approves(self):
        self.terminal, self.answer = True, "commit"
        self.providers.detail.update(risk="deep", pipeline="standard")
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual([kind for kind, _, _ in self.asked], ["baseline", "plan", "final"],
                         "every approval of the task was the owner's answer")
        self.assertEqual(set(self.actors().values()), {OWNER}, "and is stored as the owner's, not as automatic")
        self.assertIn("the task's risk is deep, which a person approves. You are asked here", output)
        self.assertNotIn("Automatically, by", output)
        self.assertNotIn("stopped before this approval", output)

    def test_the_owners_no_at_that_question_approves_nothing(self):
        self.terminal, self.answer = True, False
        self.providers.detail.update(risk="deep", pipeline="standard")
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.actors(), self.stages()),
                         (factory.STOPPED, "REFINED", {}, ["refine"]), output)
        self.assertEqual([kind for kind, _, _ in self.asked], ["baseline"])
        self.assertIn("Not approved. Nothing was changed.", output)

    def test_without_an_owner_to_ask_the_risk_still_stops_the_run(self):
        self.providers.detail.update(risk="deep", pipeline="standard")
        self.registered()
        # No terminal, or a terminal with interactive use switched off in the owner's settings.
        for terminal, settings in ((False, None), (True, "[factory]\ninteractive = false\n")):
            with self.subTest(terminal=terminal):
                self.terminal = terminal
                if settings:
                    local = self.root / ".ai-factory/factory.local.toml"
                    local.write_text((local.read_text() if local.exists() else "") + "\n" + settings)
                code, output = self.auto("run", "F001", "--auto")
                self.assertEqual((code, self.asked, self.actors(), self.stages()), (factory.STOPPED, [], {}, []), output)
                self.assertIn("stopped before this approval: the task's risk is deep", output)
                self.assertIn("./factory approve F001", output)

    def test_the_question_replaces_only_the_risk_stop_and_never_an_ordinary_approval(self):
        # The call limit of the command holds with the owner there: the run stops, it does not ask.
        self.terminal = True
        self.providers.detail.update(risk="deep", pipeline="standard")
        code, output = self.auto(*NEW, "--max-calls", "2")
        self.assertEqual((code, self.asked, self.actors()), (factory.STOPPED, [], {}), output)
        self.assertIn("this command allows (--max-calls)", output)
        # A task of ordinary risk is approved by the rules of Auto, with or without the owner at the terminal.
        self.tearDown()
        self.setUp()
        self.terminal = True
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.asked), (0, []), output)
        self.assertEqual(self.actors(), {"baseline": f"automatic · {TYPED}", "final": f"automatic · {TYPED}"})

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


class OneRoundTest(AutoRun):
    """Without --max-calls an automatic run takes one round of extra model calls by itself, and no second one."""

    def test_a_plan_review_that_wants_changes_gets_one_revision_and_its_new_reviews(self):
        # F001's shape: risk security, three plan reviewers, one of them required a change. Four calls beyond
        # the approved ones, which the old limit of two more did not cover, so the run would have stopped here.
        self.providers.detail.update(risk="security", pipeline="standard")
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual((self.asked, self.model_questions), ([], []), "nobody was asked")
        self.assertEqual(sorted(self.stages()[1:9]), ["consolidate", "plan"] + ["rereview"] * 3 + ["review"] * 3)
        self.assertIn("4 model calls beyond the 8 approved · allowed as the one round an automatic run takes by "
                      "itself · why: the plan review by ", output)
        self.assertEqual(self.state()["model_calls"]["extra"], 4)

    def test_a_correction_after_a_plan_revision_is_a_second_round_and_waits(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.providers.forced_verdicts.update({"review": "CHANGES_REQUIRED", "final-review": "CHANGES_REQUIRED"})
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.committed()), (factory.STOPPED, False), output)
        self.assertEqual(self.stages().count("correct"), 0, "no model call was bought for the second round")
        self.assertIn("3 model calls beyond the 6 approved · allowed as the one round", output)
        self.assertIn("2 model calls beyond the 6 approved · not allowed: the task has had its one round, and "
                      "another waits for you · why: The final review requires changes.", output)
        self.assertEqual(self.state()["model_calls"]["extra"], 3)
        self.assertNotIn("final", self.state()["approvals"])

    def test_a_typed_limit_is_a_total_that_the_one_round_never_goes_past(self):
        # Four calls would be the round. With --max-calls the number decides, and no call starts past it.
        self.providers.detail.update(risk="security", pipeline="standard")
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        code, output = self.auto(*NEW, "--max-calls", "10")
        self.assertEqual((code, self.committed()), (factory.STOPPED, False), output)
        self.assertEqual(self.stages().count("consolidate"), 0, "a revision whose reviews do not fit is not bought")
        self.assertIn("4 model calls beyond the 8 approved · not allowed within the limit of 10", output)
        self.assertEqual(self.state()["model_calls"]["extra"], 0)
        self.assertLessEqual(len(self.stages()), 10)

    def test_a_failed_build_is_corrected_inside_the_default_limit(self):
        builds = self.fail_the_first_build()
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "correct", "final-review"])
        self.assertEqual(len(builds), 2)
        self.assertIn("1 model call beyond the 3 approved · allowed as the one round", output)
        self.assertEqual(self.state()["model_calls"]["extra"], 1)

    def test_a_review_that_wants_changes_gets_one_correction_and_its_review(self):
        self.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review", "correct", "final-review"])
        self.assertIn("2 model calls beyond the 3 approved · allowed as the one round", output)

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
        self.assertIn("not allowed: the task has had its one round", output)
        self.assertNotIn("final", self.state()["approvals"])


if __name__ == "__main__":
    unittest.main()


LOCAL = ".ai-factory/factory.local.toml"
BOTH = "[factory]\nsubscription_confirmed = true\nclaude_authorized = true\n"
WITHOUT_CLAUDE = "".join(f'[roles.{role}]\nprovider = "codex"\nmodel = "gpt-6.2-sol"\n'
                         for role in ("architect", "security_reviewer", "code_reviewer"))


class Consenting(AutoRun):
    """The consents setup saves, as each command sees them: from its flags or from factory.local.toml, nothing else.

    The fake agents refuse a call the real ones would refuse, so a command that reached a model without the
    consent it needs fails here as it would at the CLI.
    """

    def setUp(self):
        super().setUp()
        self.refused = []
        accept = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            if not self.providers.subscription or (model["provider"] == "claude" and not self.providers.claude):
                self.refused.append(role)
                raise Blocked("the real provider refuses a call without consent")
            return accept(role, model, prompt, cwd, schema)

        self.providers.invoke = invoke

    def consented(self, cfg, args):
        self.providers.subscription, self.providers.claude = factory.permissions(cfg, args)
        return self.providers

    def local(self, text=None):
        path = self.root / LOCAL
        if text is not None:
            path.write_text(text + resilience.SESSION_MODE)
        return path.read_bytes() if path.exists() else None

    def stopped_for_setup(self, *argv, stage):
        code, output = self.auto(*argv)
        self.assertEqual((code, self.state()["stage"] if self.state_file().exists() else None),
                         (factory.STOPPED if "--auto" in argv else code, stage), output)
        self.assertIn("[FACTORY] Factory setup required", output)
        self.assertIn("Run:\n  ./factory setup\n", output)
        self.assertIn("No model call was started.", output)
        self.assertEqual((self.stages(), self.refused), ([], []))
        return output

    def refined(self):
        """A refined Fast task. Refinement runs on Codex, so the subscription flag is all it needs."""
        self.ok("new", "bug", "Keep path encoding stable")
        self.ok("refine", "F001", "--subscription-only")
        self.providers.seen.clear()

    def state_file(self):
        return self.root / ".ai-factory/local/F001/state.json"


class ConsentTest(Consenting):
    def test_without_personal_settings_nothing_is_consented(self):
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        self.assertEqual(factory.permissions(cfg, object()), (False, False))
        output = self.stopped_for_setup(*NEW, stage=None)  # registered, with no task state yet
        self.assertIn(f"Then:\n  {TYPED}\n", output)

    def test_with_both_consents_saved_the_sentence_becomes_a_commit_without_flags(self):
        self.local(BOTH)
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertIn(("final-review", "claude"), [(stage, provider) for stage, provider, _ in self.providers.seen])
        self.assertEqual(self.refused, [])

    def test_saved_consents_serve_every_live_command(self):
        self.local(BOTH)
        for argv in (("new", "Support HTTP HEAD requests", "--auto", "--max-calls", "6"),
                     ("new", "feature", "Support HTTP OPTIONS requests", "--auto")):
            with self.subTest(argv=argv):
                code, output = self.auto(*argv)
                self.assertEqual(code, 0, output)
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.ok("new", "bug", "Keep query encoding stable")
        key = "F003"
        self.ok("refine", key)
        self.ok("approve", key)
        self.ok("plan", key)
        self.ok("review-plan", key)
        self.assertEqual(json.loads((self.root / f".ai-factory/local/{key}/state.json").read_text())["stage"],
                         "PLAN_APPROVAL_REQUIRED")
        self.assertIn(("review", "claude"), [(stage, provider) for stage, provider, _ in self.providers.seen])
        self.assertEqual(self.refused, [])

    def test_a_subscription_consent_alone_is_enough_where_no_role_runs_on_claude(self):
        self.local("[factory]\nsubscription_confirmed = true\n" + WITHOUT_CLAUDE)
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertNotIn("claude", {provider for _, provider, _ in self.providers.seen})
        self.assertFalse(self.providers.claude)

    def test_without_the_claude_consent_a_claude_call_is_never_started(self):
        self.local("[factory]\nsubscription_confirmed = true\n")
        self.refined()
        output = self.stopped_for_setup("run", "F001", "--auto", stage="REFINED")
        self.assertIn("Claude is configured for code_reviewer, but this project has no saved authorization", output)
        self.assertIn("Then:\n  ./factory run F001 --auto\n", output)
        self.assertEqual(self.state()["approvals"], {}, "the checkpoint is kept and nothing is approved")

    def test_a_task_taken_up_again_stops_before_its_claude_call(self):
        self.local("[factory]\nsubscription_confirmed = true\n")
        self.refined()
        self.providers.failures.append(("final-review", "claude", "quota"))
        self.auto("run", "F001", "--auto", "--authorize-claude")
        self.assertEqual((self.state()["stage"], self.state()["resume_stage"]), ("BLOCKED", "FINAL_REVIEW"))
        self.providers.seen.clear()
        output = self.stopped_for_setup("resume", "F001", "--auto", "--max-calls", "6", stage="FINAL_REVIEW")
        self.assertIn("Then:\n  ./factory resume F001 --auto --max-calls 6\n", output, "the limit still leaves room")
        self.assertEqual(sorted(self.state()["approvals"]), ["baseline"], "the approval is kept")

    def test_one_command_flags_still_work_and_are_never_saved(self):
        self.assertIsNone(self.local())
        code, output = self.auto(*NEW, "--subscription-only", "--authorize-claude")
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertIsNone(self.local(), "a flag is for one command: no personal file was written")
        saved = self.local("[factory]\ninteractive = true\n")
        self.auto("new", "Support HTTP HEAD requests", "--auto", "--subscription-only", "--authorize-claude")
        self.assertEqual(self.local(), saved)

    def test_the_shared_configuration_cannot_give_a_personal_consent(self):
        shared = self.root / ".ai-factory/factory.toml"
        for name in ("subscription_confirmed", "claude_authorized"):
            with self.subTest(name=name):
                original = shared.read_text()
                try:
                    shared.write_text(original.replace("[factory]\n", f"[factory]\n{name} = true\n", 1))
                    with self.assertRaisesRegex(Blocked, f"Remove {name} from factory.toml"):
                        load_config(shared)
                    with self.assertRaisesRegex(Blocked, "consent to use a subscription is personal"):
                        self.cli(*NEW)
                    self.assertEqual(self.stages(), [])
                finally:
                    shared.write_text(original)

    def test_a_consent_must_be_true_or_false(self):
        for text in ('[factory]\nclaude_authorized = "yes"\n', "[factory]\nsubscription_confirmed = 1\n"):
            with self.subTest(text=text):
                self.local(text)
                with self.assertRaises(Blocked):
                    load_config(self.root / ".ai-factory/factory.toml")

    def test_next_shows_setup_first_until_the_consents_are_saved(self):
        self.refined()
        self.ok("approve", "F001")
        self.assertIn("./factory setup\n              ./factory run F001\n", self.ok("status", "F001"))
        self.local(BOTH)
        status = self.ok("status", "F001")
        self.assertNotIn("./factory setup", status)
        self.assertNotIn("--subscription-only", status)
        self.assertNotIn("--authorize-claude", status)

    def test_saved_consents_never_approve_for_the_owner(self):
        self.local(BOTH)
        self.terminal, self.answer = True, False  # the owner says no at the scope approval
        self.cli("new", "bug", "Keep path encoding stable")
        self.assertEqual((self.state()["stage"], self.state()["approvals"]), ("REFINED", {}))
        self.assertEqual([kind for kind, _, _ in self.asked], ["baseline"], "the scope approval was still asked")
        self.assertEqual(self.stages(), ["refine"])

    def test_no_setting_turns_on_an_automatic_run(self):
        for text in ("[factory]\nauto = true\n", "[factory]\nautomatic = true\n"):
            with self.subTest(text=text):
                self.local(text)
                with self.assertRaisesRegex(Blocked, "Unsupported local factory options"):
                    load_config(self.root / ".ai-factory/factory.toml")
        self.local(BOTH)
        output = self.ok("new", "bug", "Keep path encoding stable")
        self.assertIn("F001 · registered", output)
        self.assertEqual((self.stages(), self.asked), ([], []), "without --auto nothing ran and nothing was approved")


class SignInDuringATaskTest(Consenting):
    """A sign-in that ends while a task runs: the task stops where it is, keeps what it has, and says how to go on."""

    def signed_out_at(self, provider):
        """The provider's own check refuses: its CLI is no longer signed in. No inference starts."""
        def ready(model, cwd):
            if model["provider"] == provider:
                raise SignInRequired(provider)
        self.providers.ready = ready

    def test_an_expired_sign_in_stops_at_its_checkpoint_and_keeps_the_candidate(self):
        self.local(BOTH)
        self.providers.failures.append(("final-review", "claude", "authentication"))
        code, output = self.auto(*NEW)
        data = self.state()
        self.assertEqual((code, data["stage"], data["resume_stage"]), (factory.STOPPED, "BLOCKED", "FINAL_REVIEW"))
        for expected in ("[FACTORY] Authentication required", "  Provider   Claude", "  Task       F001",
                         "  Stage      Final review", "Run:\n  ./factory setup\n",
                         "Continue:\n  ./factory resume F001 --auto"):
            self.assertIn(expected, output)
        self.assertEqual(sorted(data["approvals"]), ["baseline"], "the scope approval is kept")
        self.assertTrue(data["edits"], "the candidate is kept")
        self.assertTrue(data["gates"], "the build results are kept")
        self.assertNotIn("codex", [provider for stage, provider, _ in self.providers.seen if stage == "final-review"],
                         "no other provider was tried")
        self.providers.seen.clear()
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(self.stages(), ["final-review"], "only the interrupted review ran again")

    def test_a_refused_precheck_is_not_a_model_call(self):
        self.local(BOTH)
        self.signed_out_at("claude")
        code, output = self.auto(*NEW)
        data = self.state()
        self.assertEqual((code, data["stage"], data["resume_stage"]), (factory.STOPPED, "BLOCKED", "FINAL_REVIEW"))
        self.assertEqual(data["model_calls"]["started"].get("final-review", 0), 0, "nothing was counted")
        self.assertNotIn("final-review", [run["stage"] for run in data.get("runs", [])])
        self.assertEqual(list((self.root / ".ai-factory/local/F001").glob("final-review-*")), [], "no run was recorded")
        self.assertIn("Claude sign-in required", output)
        self.assertIn("[FACTORY] Authentication required", output)

    def test_no_sign_in_is_started_by_a_live_command(self):
        self.local(BOTH)
        self.signed_out_at("claude")
        original = subprocess.run

        def run(argv, *args, **kwargs):  # Git and the build checks still run; a sign-in command never does
            self.assertFalse({"login", "auth"} & set(map(str, argv)), argv)
            return original(argv, *args, **kwargs)

        with patch("factory_engine.onboarding.offer_sign_in", side_effect=AssertionError("sign-in offered")), \
                patch("subprocess.run", side_effect=run):
            code, _ = self.auto(*NEW)
            self.assertEqual(code, factory.STOPPED)
            code, _ = self.auto("resume", "F001", "--auto")
            self.assertEqual(code, factory.STOPPED)
            self.assertEqual(self.ok("status", "F001").count("Authentication required"), 0)

    def test_status_and_json_still_say_where_the_task_is(self):
        self.local(BOTH)
        self.signed_out_at("claude")
        self.auto(*NEW)
        status = json.loads(self.ok("status", "F001", "--json"))["tasks"][0]
        self.assertEqual((status["stage"], status["resume_stage"]), ("BLOCKED", "FINAL_REVIEW"))
        self.assertEqual(status["next"]["commands"], ["./factory resume F001"])
        self.assertIn("Claude sign-in required", status["stopped"])

    def test_a_new_factory_process_uses_the_saved_consents(self):
        self.local(BOTH)
        probe = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import factory; "
                 "from factory_engine.core import load_config; "
                 "cfg = load_config(Path(sys.argv[2]) / '.ai-factory/factory.toml'); "
                 "print(factory.permissions(cfg, object()))")
        answer = subprocess.run([sys.executable, "-B", "-c", probe, str(legacy.SCRIPTS), str(self.root)],
                                capture_output=True, text=True, check=True, env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(answer.stdout.strip(), "(True, True)")


class ExplicitBudgetTest(SignInDuringATaskTest.__base__):
    """--max-calls N typed by the owner: every command that continues the run says N, and no call takes the task past it."""

    def continue_line(self, output):
        return output.split("Continue:\n  ")[1].splitlines()[0]

    def test_the_limit_is_repeated_while_it_still_leaves_room(self):
        self.local(BOTH)
        self.providers.failures.append(("final-review", "claude", "authentication"))
        _, output = self.auto(*NEW, "--max-calls", "6")
        self.assertEqual(self.continue_line(output), "./factory resume F001 --auto --max-calls 6")

    def test_the_limit_is_repeated_when_it_is_used_up(self):
        self.local(BOTH)
        self.providers.failures.append(("final-review", "claude", "authentication"))
        _, output = self.auto(*NEW, "--max-calls", "4")
        self.assertEqual(len(self.state()["runs"]), 4, "the failed review was a call")
        self.assertEqual(self.continue_line(output), "./factory resume F001 --auto --max-calls 4")

    def test_the_limit_is_repeated_when_made_and_planned_calls_reach_it(self):
        self.local(BOTH)
        SignInDuringATaskTest.signed_out_at(self, "claude")
        _, output = self.auto(*NEW, "--max-calls", "4")
        self.assertEqual(len(self.state()["runs"]), 3)
        self.assertEqual(self.continue_line(output), "./factory resume F001 --auto --max-calls 4")

    def test_resume_starts_no_call_past_the_limit_and_keeps_the_task(self):
        self.local(BOTH)
        SignInDuringATaskTest.signed_out_at(self, "claude")
        self.auto(*NEW)
        del self.providers.ready
        approvals, edits = self.state()["approvals"], self.state()["edits"]
        self.providers.seen.clear()
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "3")
        self.assertEqual((code, self.stages()), (factory.STOPPED, []), output)
        for expected in ("[FACTORY] Model call limit reached", "  Task         F001", "  Calls used   3",
                         "  Limit        3", "  Next step    Final review", "No additional model call was started.",
                         "To continue, explicitly increase --max-calls."):
            self.assertIn(expected, output)
        self.assertEqual((self.state()["approvals"], self.state()["edits"]), (approvals, edits))
        self.assertIn("./factory resume F001 --auto --max-calls 3", output, "never a higher or missing limit")
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "4")
        self.assertEqual((code, self.state()["stage"], self.stages()), (0, "COMPLETED", ["final-review"]), output)

    def test_a_used_up_limit_also_refuses_a_call_beyond_the_approved_ones(self):
        self.local(BOTH)
        self.providers.failures.append(("final-review", "claude", "authentication"))
        self.auto(*NEW, "--max-calls", "4")
        self.providers.seen.clear()
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "4")
        self.assertEqual((code, self.stages()), (factory.STOPPED, []), output)
        self.assertIn("./factory resume F001 --auto --max-calls 4", output)

    def test_without_a_typed_limit_nothing_changes(self):
        self.local(BOTH)
        self.providers.failures.append(("final-review", "claude", "authentication"))
        _, output = self.auto(*NEW)
        self.assertEqual(self.continue_line(output), "./factory resume F001 --auto")
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)

    def test_a_saved_result_is_reused_without_using_the_limit(self):
        self.local(BOTH)
        original, stopped = factory.Workflow.check_delivery, []

        def check_delivery(flow, payload, report, binding, stage, *args, cached=False, **kwargs):
            if stage == "final-review" and not cached and not stopped:
                stopped.append(stage)  # the review answered and its result was saved; the run stops after that
                raise Blocked("simulated stop after the review result was saved")
            return original(flow, payload, report, binding, stage, *args, cached=cached, **kwargs)

        with patch.object(factory.Workflow, "check_delivery", check_delivery):
            self.auto(*NEW, "--max-calls", "4")
            self.assertEqual(len(self.state()["runs"]), 4)
            self.providers.seen.clear()
            code, output = self.auto("resume", "F001", "--auto", "--max-calls", "4")
        self.assertEqual((code, self.state()["stage"], self.stages()), (0, "COMPLETED", []), output)

    def test_parallel_reviews_never_pass_the_limit_together(self):
        self.local(BOTH)
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.refined()
        self.ok("approve", "F001")
        self.ok("plan", "F001")
        self.assertEqual(len(self.state()["runs"]), 2)
        self.providers.seen.clear()
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "3")
        self.assertEqual((code, self.stages()), (factory.STOPPED, []), "one review fits, two do not: neither starts")
        self.assertIn("[FACTORY] Model call limit reached", output)
        self.assertEqual(len(self.state()["runs"]), 2)


class AutomaticRefinementTest(SignInDuringATaskTest.__base__):
    """new --auto: a refinement stopped by a sign-in is continued by resume --auto as the same automatic run."""

    def signed_out(self):
        SignInDuringATaskTest.signed_out_at(self, "codex")

    def test_a_signed_out_refiner_stops_with_the_automatic_command_to_continue(self):
        self.local(BOTH)
        self.signed_out()
        code, output = self.auto(*NEW, "--max-calls", "4")
        self.assertEqual((code, self.state()["stage"], self.state()["resume_stage"]),
                         (factory.STOPPED, "BLOCKED", "REFINING"), output)
        for expected in ("  Provider   Codex", "  Stage      Refine",
                         "Continue:\n  ./factory resume F001 --auto --max-calls 4"):
            self.assertIn(expected, output)

    def test_a_sign_in_that_ends_during_the_refinement_says_the_same(self):
        self.local(BOTH)
        self.providers.failures.append(("refine", "codex", "authentication"))
        code, output = self.auto(*NEW, "--max-calls", "5")
        self.assertEqual(code, factory.STOPPED, output)
        self.assertIn("Continue:\n  ./factory resume F001 --auto --max-calls 5", output)

    def test_resume_after_setup_goes_on_to_a_commit_without_new_task_or_extra_call(self):
        self.local(BOTH)
        self.signed_out()
        self.auto(*NEW, "--max-calls", "4")
        del self.providers.ready
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "4")
        self.assertEqual((code, self.state()["stage"], self.committed()), (0, "COMPLETED", True), output)
        self.assertEqual(self.stages(), ["refine", "tests", "implement", "final-review"], "each call once")
        self.assertEqual(sorted((self.root / ".ai-factory/local").glob("F00*")), [self.root / ".ai-factory/local/F001"])

    def test_a_resume_without_auto_stays_manual(self):
        self.local(BOTH)
        self.signed_out()
        self.auto(*NEW)
        del self.providers.ready
        code, output = self.auto("resume", "F001")
        self.assertEqual((code, self.state()["stage"], self.state()["approvals"]), (0, "REFINED", {}), output)
        self.assertEqual(self.stages(), ["refine"])

    def test_a_refinement_that_needs_clarification_still_stops(self):
        self.local(BOTH)
        self.signed_out()
        self.auto(*NEW)
        del self.providers.ready
        self.providers.detail.update(outcome="needs_clarification")
        code, output = self.auto("resume", "F001", "--auto")
        self.assertEqual((code, self.state()["stage"], self.state()["approvals"]), (factory.STOPPED, "REFINED", {}))
        self.assertIn("the refinement says needs_clarification, not ready", output)


# A command the factory prints on a line of its own, or after "with", ": " or "· ", up to a full stop or the line end.
PRINTED = re.compile(r"(?:^[ \t]*|with |: |· )(\./factory(?: (?:[\w-]+|\"[^\"\n]*\"|'[^'\n]*'))*)", re.MULTILINE)


class GeneratedCommandTest(Consenting):
    """Every ./factory command a run prints is one the factory's own parser accepts. None of them is run here."""

    def parsed(self, output):
        printed = PRINTED.findall(output)
        self.assertTrue(printed, output)
        parser = factory.build_parser()
        for line in printed:
            words = shlex.split(line)
            with self.subTest(line):
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        parser.parse_args(words[1:])
                except SystemExit:
                    self.fail(f"the factory printed a command its parser refuses: {line}")
                self.assertLessEqual((words.count("--auto"), words.count("--max-calls")), (1, 1))
                if "--max-calls" in words:
                    self.assertIn("--auto", words)
        return printed

    def test_a_duplicate_task_keeps_the_typed_limit_and_starts_nothing(self):
        self.local(BOTH)
        self.refined()
        code, output = self.auto(*NEW, "--max-calls", "4")
        self.assertEqual((code, self.stages()), (factory.STOPPED, []), output)
        self.assertIn("duplicate of existing task", output)
        self.assertIn("Continue it with ./factory resume F001 --auto --max-calls 4\n", output)
        self.assertEqual(sorted(path.name for path in (self.root / ".ai-factory/local").iterdir()
                                if path.name.startswith("F")), ["F001"], "no second task")
        self.parsed(output)

    def test_a_duplicate_task_without_a_typed_limit_says_only_auto(self):
        self.local(BOTH)
        self.refined()
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.stages()), (factory.STOPPED, []), output)
        self.assertIn("Continue it with ./factory resume F001 --auto\n", output)

    def test_a_manual_duplicate_stays_manual(self):
        self.local(BOTH)
        self.refined()
        code, output = self.auto("new", "bug", "Keep path encoding stable")
        self.assertEqual((code, self.stages()), (0, []), output)
        self.assertNotIn("--auto", output)
        self.parsed(output)

    def test_a_refinement_that_needs_clarification_offers_show_and_a_plain_refine(self):
        self.local(BOTH)
        self.providers.detail.update(outcome="needs_clarification")
        code, output = self.auto(*NEW, "--max-calls", "4")
        self.assertEqual((code, self.stages()), (factory.STOPPED, ["refine"]), output)
        printed = self.parsed(output)
        self.assertIn("./factory show F001", printed)
        self.assertIn("./factory refine F001", printed)

    def test_an_automatic_run_on_a_backlog_task_names_a_plain_refine(self):
        self.local(BOTH)
        self.auto("new", "bug", "Keep path encoding stable")
        code, output = self.auto("run", "F001", "--auto", "--max-calls", "4")
        self.assertEqual((code, self.stages()), (factory.STOPPED, []), output)
        self.assertIn("it is not refined yet: ./factory refine F001.", output)
        self.parsed(output)

    def test_an_interrupted_refinement_continues_with_resume_auto_and_its_limit(self):
        self.local(BOTH)
        SignInDuringATaskTest.signed_out_at(self, "codex")
        _, output = self.auto(*NEW, "--max-calls", "4")
        self.assertIn("./factory resume F001 --auto --max-calls 4", self.parsed(output))

    def test_a_run_stopped_at_its_limit_prints_only_commands_that_parse(self):
        self.local(BOTH)
        SignInDuringATaskTest.signed_out_at(self, "claude")
        self.auto(*NEW)
        del self.providers.ready
        _, output = self.auto("resume", "F001", "--auto", "--max-calls", "3")
        self.assertIn("./factory resume F001 --auto --max-calls 3", self.parsed(output))

    def test_a_manual_task_gets_no_automatic_flags(self):
        self.local(BOTH)
        self.refined()
        for argv in (("status", "F001"), ("show", "F001")):
            with self.subTest(argv):
                _, output = self.auto(*argv)
                self.assertNotIn("--auto", output)
                self.parsed(output)


class SavedReviewTest(SignInDuringATaskTest.__base__):
    """Parallel reviews whose results were saved before the run stopped: a saved result is reused, never paid for twice.

    The stop is simulated after the review-plan command: the task goes back to its review step with no review
    registered, as if the run had ended between saving the results and recording them. Nothing else changes.
    """

    def reviewed_then_stopped(self, *saved):
        self.local(BOTH)
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.refined()
        self.ok("approve", "F001")
        self.ok("plan", "F001")
        self.ok("review-plan", "F001")
        path = self.root / ".ai-factory/local/F001/state.json"
        data = json.loads(path.read_text())
        data.update(stage="PLAN_REVIEW", reviews={})
        path.write_text(json.dumps(data))
        for deliverable in (self.root / ".ai-factory/local/F001/deliverables").glob("*.json"):
            role = json.loads(deliverable.read_text())["artifact"]["path"].split("-")[1]
            if deliverable.read_text().count('"path": "review-') and role not in saved:
                deliverable.unlink()  # this reviewer's result was never saved
        self.assertEqual(len(self.state()["runs"]), 4)
        self.providers.seen.clear()

    def reviewed(self):
        return sorted(self.state()["reviews"].get("review", {}))

    def test_two_reviews_that_need_a_call_and_room_for_one_start_none(self):
        self.reviewed_then_stopped()
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "5")
        self.assertEqual((code, self.stages()), (factory.STOPPED, []), output)
        self.assertIn("  Calls used   4\n  Limit        5", output)

    def test_a_saved_review_needs_no_room_so_the_other_one_starts(self):
        self.reviewed_then_stopped("architect")
        # Only the saved call was counted as started, so the missing one is within the approved calls: what is
        # tested is the limit. A missing call that was counted already is an extra call, which Auto leaves to a person.
        path = self.root / ".ai-factory/local/F001/state.json"
        data = json.loads(path.read_text())
        data["model_calls"]["started"]["review"] = 1
        path.write_text(json.dumps(data))
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "5")
        self.assertEqual(self.stages(), ["review"], output)
        self.assertEqual(self.reviewed(), ["architect", "tester"])
        self.assertEqual(len(self.state()["runs"]), 5)

    def test_saved_reviews_are_reused_with_the_limit_used_up_and_their_providers_signed_out(self):
        self.reviewed_then_stopped("architect", "tester")
        SignInDuringATaskTest.signed_out_at(self, "claude")
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "4")
        self.assertEqual((code, self.stages(), self.reviewed()), (factory.STOPPED, [], ["architect", "tester"]), output)
        self.assertNotIn("Authentication required", output)
        self.assertIn("  Calls used   4\n  Limit        4", output, "it stops at the next call, after the reviews")

    def test_a_changed_saved_review_is_refused(self):
        self.reviewed_then_stopped("architect", "tester")
        for deliverable in (self.root / ".ai-factory/local/F001/deliverables").glob("*.json"):
            saved = json.loads(deliverable.read_text())
            if saved["artifact"]["path"].startswith("review-architect"):
                saved["result"]["verdict"] = "APPROVED" if saved["result"]["verdict"] != "APPROVED" else "BLOCKED"
                deliverable.write_text(json.dumps(saved))
        code, output = self.auto("resume", "F001", "--auto", "--max-calls", "6")
        self.assertNotEqual(code, 0)
        self.assertIn("Cached deliverable digest differs", output)
        self.assertEqual(self.stages(), [])
        self.assertNotIn("architect", self.reviewed(), "the changed result is never accepted; the intact one may be")
