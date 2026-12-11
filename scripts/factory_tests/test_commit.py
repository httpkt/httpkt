"""./factory commit: the approved candidate as one local commit on its own branch.

Every test runs in the synthetic repository of the other suites, a real Git repository in a temporary
folder, with fake agents and gates: no model, no Maven, no remote.
"""
import json
import os
import shutil
import subprocess
import tempfile
from unittest.mock import patch

import test_factory as legacy
import test_presentation as presentation
import factory
from factory_engine import commit, rules, worktree
from factory_engine.core import Blocked, FactoryError, State
from factory_engine.intake import validate_refinement

BRANCH = "factory/F001"


class Committing(presentation.Presentation):
    """The fixture leaves the owner's source uncommitted. Most tests start from a committed baseline instead."""

    committed = True

    def setUp(self):
        super().setUp()
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        if self.committed:
            self.git("add", "--", "shop-dsl", "consumer-tests")
            self.git("commit", "-qm", "the owner's own work")
        self.look = "y\n"  # the owner's answer to: create this branch and commit?

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def branches(self):
        return self.git("for-each-ref", "--format=%(refname) %(objectname)")

    def everything(self):
        """HEAD, the current branch, the index and every file on disk outside Git and the task state."""
        files = {path.relative_to(self.root).as_posix(): path.read_bytes() for path in sorted(self.root.rglob("*"))
                 if path.is_file() and ".git" not in path.parts and "local" not in path.parts}
        return (self.git("rev-parse", "HEAD"), self.git("symbolic-ref", "HEAD"), self.git("ls-files", "--stage"),
                self.git("status", "--porcelain", "--untracked-files=all"), files)

    def fail_to_commit(self, *argv):
        code, output = self.cli("commit", "F001", *argv)
        self.assertEqual(code, 1, output)
        return self.err.getvalue()


class CommitTest(Committing):
    def test_the_commit_is_the_baseline_plus_exactly_the_candidate_on_its_own_branch(self):
        self.completed()
        state = self.state()
        base, before, calls = state["baseline"]["commit"], self.everything(), list(self.providers.calls)
        output = self.ok("commit", "F001")
        made = self.git("rev-parse", BRANCH)
        self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), base, "the branch starts at the approved baseline")
        self.assertEqual(self.git("rev-list", "--count", f"{base}..{BRANCH}"), "1")
        self.assertEqual(sorted(self.git("diff", "--name-only", base, BRANCH).splitlines()), sorted(state["edits"]))
        for name, content in state["edits"].items():
            self.assertEqual(self.git("show", f"{BRANCH}:{name}") + "\n", content)
        self.assertEqual(self.everything(), before, "HEAD, the branch you are on, the index and every file are as before")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        self.assertEqual(self.git("remote"), "")
        self.assertEqual((self.providers.calls, self.gates.calls), (calls, ["red", "green"]), "no model, no build")
        self.assertEqual(self.state(), state, "the task and its approvals are untouched")
        self.assertIn(f"Committed {made[:10]} on {BRANCH}", output)
        self.assertIn("Nothing was merged or pushed", output)
        self.assertIn(f"git merge --ff-only {BRANCH}", output)

    def test_the_message_uses_the_refinement_title_and_names_the_candidate(self):
        self.completed()
        self.ok("commit", "F001")
        message = self.git("log", "-1", "--format=%B", BRANCH)
        self.assertEqual(message.splitlines()[0], "fix(dsl): Fix path encoding")
        self.assertIn("Factory task F001 (standard): Fix path encoding", message)
        self.assertIn("Final approval by the owner: ", message)
        self.assertEqual(self.git("log", "-1", "--format=%(trailers:key=Factory-Task,valueonly)", BRANCH), "F001")
        self.assertEqual(self.git("log", "-1", "--format=%(trailers:key=Factory-Candidate,valueonly)", BRANCH),
                         self.state()["approvals"]["final"]["binding"]["diff_hash"])
        self.assertEqual(self.git("log", "-1", "--format=%an <%ae>", BRANCH), "Owner <owner@example.invalid>")

    def test_the_first_line_can_be_given_and_the_rest_is_still_generated(self):
        self.completed()
        self.ok("commit", "F001", "--message", "fix(dsl): keep the path encoding stable")
        message = self.git("log", "-1", "--format=%B", BRANCH)
        self.assertEqual(message.splitlines()[0], "fix(dsl): keep the path encoding stable")
        self.assertIn("Factory-Candidate: ", message)
        self.git("branch", "-D", BRANCH)
        self.assertIn("one line", self.fail_to_commit("--message", "two\nlines"))

    def test_a_legacy_task_without_a_refinement_title_requires_a_message(self):
        self.completed()
        flow = self.flow()
        del flow.data["refinement"]["title"]
        flow.state.save()
        refs = self.branches()
        error = self.fail_to_commit()
        self.assertIn("no saved refinement title", error)
        self.assertIn("Pass --message", error)
        self.assertEqual(self.branches(), refs)
        self.ok("commit", "F001", "--message", "fix(dsl): preserve path encoding")
        self.assertEqual(self.git("log", "-1", "--format=%s", BRANCH), "fix(dsl): preserve path encoding")

    def test_the_first_line_follows_the_kind_of_task_and_the_one_module_it_changes(self):
        cases = [("bug", "Keep it", ["shop-dsl/src/main/A.kt", "CHANGELOG.md"], "fix(dsl): Keep it"),
                 ("feature", "Add HEAD support", ["shop-functions/src/main/A.kt"],
                  "feat(functions): Add HEAD support"),
                 ("security", "Redact headers", ["shop-dsl/a", "shop-functions/b"], "fix: Redact headers"),
                 ("docs", "Document HEAD", ["README.md"], "docs: Document HEAD"),
                 (None, "Update guide", ["docs/a.md"], "chore(docs): Update guide")]
        for kind, title, names, expected in cases:
            self.assertEqual(commit.header(kind, names, title, project="shop"), expected)
        long = commit.header("feature", ["shop-functions/a"], "Add " + "word " * 10 + "words", project="shop")
        self.assertLessEqual(len(long), 72)
        self.assertTrue(long.endswith("word…"), long)

    def test_unrelated_changes_in_the_working_tree_and_the_index_never_come_along(self):
        self.completed()
        (self.root / "AGENTS.md").write_text("the owner's unfinished note\n")
        self.git("add", "AGENTS.md")
        (self.root / legacy.PROD_PATH).write_text("something else entirely\n")
        (self.root / "shop-dsl/src/main/kotlin/New.kt").write_text("untracked\n")
        before = self.everything()
        self.ok("commit", "F001")
        base, edits = self.state()["baseline"]["commit"], self.state()["edits"]
        self.assertEqual(sorted(self.git("diff", "--name-only", base, BRANCH).splitlines()), sorted(edits))
        self.assertEqual(self.git("show", f"{BRANCH}:{legacy.PROD_PATH}") + "\n", edits[legacy.PROD_PATH])
        self.assertEqual(self.git("show", f"{BRANCH}:AGENTS.md"), "fixture")
        self.assertEqual(self.everything(), before, "the staged note and the unfinished files are still the owner's")

    def test_the_ide_worktree_is_never_what_gets_committed(self):
        place = worktree.location(self.root, "F001")
        self.addCleanup(shutil.rmtree, place.parent, ignore_errors=True)
        self.completed()
        self.ok("worktree", "F001",
                screen=presentation.Tools("idea").display({"diff_viewer": "intellij", "worktree": "on"}))
        (place / legacy.PROD_PATH).write_text("changed by hand in the IDE\n")
        self.ok("commit", "F001")
        self.assertEqual(self.git("show", f"{BRANCH}:{legacy.PROD_PATH}") + "\n", self.state()["edits"][legacy.PROD_PATH])
        self.assertEqual((place / legacy.PROD_PATH).read_text(), "changed by hand in the IDE\n")

    def test_a_second_commit_of_the_same_candidate_is_recognised_and_creates_nothing(self):
        self.completed()
        self.ok("commit", "F001")
        made, refs = self.git("rev-parse", BRANCH), self.branches()
        self.questions.clear()
        output = self.ok("commit", "F001")
        self.assertIn(f"already committed: {made[:10]} on {BRANCH}", output)
        self.assertEqual(self.branches(), refs)
        self.assertNotIn("Create this branch", "".join(map(str, self.questions)), "nothing left to confirm")
        # Merged and the branch deleted: the candidate is still recognised by its trailer.
        self.git("merge", "--quiet", "--ff-only", BRANCH)
        self.git("branch", "-D", BRANCH)
        error = self.fail_to_commit()
        self.assertIn(f"already committed as {made[:10]}", error)
        self.assertIn(self.git("symbolic-ref", "--short", "HEAD"), error)
        self.assertNotIn(BRANCH, self.branches())

    def test_a_branch_of_that_name_holding_something_else_is_left_as_it_is(self):
        self.completed()
        self.git("branch", BRANCH)
        refs = self.branches()
        self.assertIn(f"{BRANCH} already exists and is not exactly this candidate", self.fail_to_commit())
        self.assertEqual(self.branches(), refs)

    def test_a_baseline_that_head_has_moved_past_is_said_and_the_commit_still_starts_at_the_baseline(self):
        self.completed()
        base = self.state()["baseline"]["commit"]
        (self.root / "AGENTS.md").write_text("later\n")
        self.git("commit", "-qam", "later, elsewhere")
        self.look = "\n"
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 1)
        self.assertIn("HEAD is 1 commit past the approved baseline; none of them changes a file of the candidate", output)
        (self.root / legacy.PROD_PATH).write_text("later, in the same file\n")
        self.git("commit", "-qam", "later, in the candidate's file")
        self.look = "y\n"
        output = self.ok("commit", "F001")
        self.assertIn("HEAD is 2 commits past the approved baseline", output)
        self.assertIn(f"they change files the candidate changes: {legacy.PROD_PATH}", output)
        self.assertNotIn("--ff-only", output)
        self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), base)

    def test_a_baseline_commit_that_no_longer_exists_is_refused(self):
        self.completed()
        base = self.state()["baseline"]["commit"]
        self.git("commit", "-q", "--amend", "-m", "history rewritten")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.git("gc", "--quiet", "--prune=now")
        self.assertIn(f"baseline commit {base[:10]} is no longer in this repository", self.fail_to_commit())
        self.assertNotIn(BRANCH, self.branches())

    def test_a_candidate_that_is_not_the_approved_one_is_refused(self):
        self.completed()
        path = self.root / ".ai-factory/local/F001/state.json"
        approved = path.read_text()
        state = json.loads(approved)
        state["edits"][legacy.PROD_PATH] += "// slipped in after the approval\n"
        path.write_text(json.dumps(state))
        self.assertIn("Archived final approval differs from its candidate", self.fail_to_commit())
        state = json.loads(approved)
        state["baseline"]["manifest"][legacy.PROD_PATH]["sha256"] = "0" * 64  # the hashes still agree, the files do not
        path.write_text(json.dumps(state))
        self.assertIn("not the one the final approval names", self.fail_to_commit())
        self.assertNotIn(BRANCH, self.branches())

    def test_a_task_without_a_final_approval_is_refused(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertIn("has no final approval yet", self.fail_to_commit())
        self.assertNotIn(BRANCH, self.branches())

    def test_declining_creates_nothing(self):
        self.completed()
        self.look = "\n"
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 1)
        self.assertIn(f"Branch    {BRANCH}", output)
        self.assertIn("Nothing was created.", output)
        self.assertTrue(self.questions[-1].endswith("Create this branch and commit? y or yes creates it, "
                                                     "Enter or n declines: "))
        self.assertNotIn(BRANCH, self.branches())

    def test_status_names_the_command_and_the_module_is_outside_the_policy_hash(self):
        self.completed()
        self.assertIn("./factory commit F001", self.ok("status", "F001"))
        self.assertNotIn("commit.py", rules.GUARDED)


class UncommittedBaselineTest(Committing):
    committed = False

    def test_a_baseline_with_uncommitted_source_is_refused_and_the_files_are_named(self):
        self.completed()
        before = self.everything()
        error = self.fail_to_commit()
        self.assertIn("were not committed", error)
        self.assertIn(legacy.PROD_PATH, error)                    # modified, not committed
        self.assertIn("consumer-tests/src/fixture.kt", error)     # never tracked
        self.assertIn("git apply", error)
        self.assertNotIn(BRANCH, self.branches())
        self.assertEqual(self.everything(), before)

    def test_no_local_commit_is_offered_at_the_final_approval_and_the_reason_is_given(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        output = self.ok("approve", "F001")
        self.assertEqual(self.offers[-1], ("final", None))
        self.assertIn("No local commit is offered", output)
        self.assertEqual(self.state()["stage"], "COMPLETED")


class ApproveAndCommitTest(Committing):
    def awaiting_final_approval(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED")

    def test_one_answer_approves_and_commits_locally(self):
        self.awaiting_final_approval()
        self.answer = "commit"
        output = self.ok("approve", "F001")
        self.assertEqual(self.offers[-1], ("final", BRANCH))
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), self.state()["baseline"]["commit"])
        self.assertLess(output.index("Approved: final candidate"), output.index(f"on {BRANCH}"))
        self.assertNotIn("Create this branch", "".join(map(str, self.questions)), "the answer was the confirmation")

    def test_a_plain_yes_approves_as_before_and_commits_nothing(self):
        self.awaiting_final_approval()
        self.ok("approve", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertNotIn(BRANCH, self.branches())

    def test_only_the_final_approval_offers_it_and_only_c_or_commit_takes_it(self):
        self.refined()
        self.ok("approve", "F001")
        self.assertEqual(self.offers[-1], ("baseline", None))
        asked = []
        with patch("factory.terminal_answer", side_effect=lambda question: asked.append(question) or "C\n"):
            self.assertEqual(factory.terminal_confirm("final", {}, "Final approval · F001", commit=BRANCH), "commit")
            self.assertIs(factory.terminal_confirm("final", {}, "Final approval · F001"), False,
                          "c approves nothing where no commit was offered")
        self.assertTrue(asked[0].endswith(f"Approve? y or yes approves, c approves and commits it locally on {BRANCH}, "
                                          "Enter or n declines: "))
        self.assertTrue(asked[1].endswith("Approve? y or yes approves, Enter or n declines: "))
        for answer, expected in (("commit\n", "commit"), ("y\n", True), ("\n", False), ("cc\n", False)):
            with patch("factory.terminal_answer", return_value=answer):
                self.assertEqual(factory.terminal_confirm("final", {}, "x", commit=BRANCH), expected)

    def test_a_commit_that_fails_never_takes_the_approval_back(self):
        self.awaiting_final_approval()
        self.answer = "commit"
        with patch("factory_engine.commit.create", side_effect=FactoryError("no identity configured")):
            output = self.ok("approve", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertIn("Approved: final candidate", output)
        self.assertIn("Not committed: no identity configured", self.err.getvalue())
        self.assertIn("./factory commit F001", self.err.getvalue())
        self.assertNotIn(BRANCH, self.branches())


class ChangelogScopeTest(Committing):
    """A change to shipped code has CHANGELOG.md in its scope before the owner approves that scope."""

    def changelog(self):
        (self.root / "CHANGELOG.md").write_text("# Changelog\n\n## 1.2.0 (not released yet)\n")
        self.git("add", "CHANGELOG.md")
        self.git("commit", "-qm", "changelog")

    def test_the_controller_adds_the_changelog_to_the_scope_the_owner_approves(self):
        self.changelog()
        self.refined()
        files = self.state()["refinement"]["implementation_files"]
        self.assertEqual(files, [legacy.PROD_PATH, "CHANGELOG.md"])
        self.ok("approve", "F001")
        self.assertIn("CHANGELOG.md", self.asked[-1][2], "the owner sees it in the scope before approving")
        self.assertEqual(self.state()["approvals"]["baseline"]["binding"]["scope"]["implementation_files"], files)
        self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED", "a candidate that leaves the changelog alone still passes")

    def test_it_is_added_once_and_only_for_shipped_code_in_a_repository_that_has_one(self):
        self.refined()
        self.assertEqual(self.state()["refinement"]["implementation_files"], [legacy.PROD_PATH], "no changelog file")
        self.changelog()
        flow = self.flow()
        spec = flow.spec_path.read_text()
        detail = {**self.providers.detail, "pipeline": "standard"}
        once = validate_refinement(self.root, flow.cfg, flow.task, detail, spec)
        self.assertEqual(once["implementation_files"], [legacy.PROD_PATH, "CHANGELOG.md"])
        self.assertEqual(validate_refinement(self.root, flow.cfg, flow.task, once, spec), once)
        docs = {**detail, "implementation_files": ["README.md"], "test_files": [], "verification": "green",
                "red_suite": None}
        self.assertEqual(validate_refinement(self.root, flow.cfg, flow.task, docs, spec)["implementation_files"],
                         ["README.md"])


class WorktreeCleanupTest(Committing):
    """After the commit the IDE worktree has done its job: it goes, unless it holds something the owner made."""

    def setUp(self):
        super().setUp()
        self.place = worktree.location(self.root, "F001")
        self.addCleanup(shutil.rmtree, self.place.parent, ignore_errors=True)
        self.screen = presentation.Tools("idea").display({"diff_viewer": "intellij", "worktree": "on"})

    def with_a_worktree(self):
        self.completed()
        self.ok("worktree", "F001", screen=self.screen)
        self.assertTrue((self.place / legacy.PROD_PATH).is_file())

    def gone(self):
        return (not self.place.exists() and len(self.git("worktree", "list").splitlines()) == 1
                and not (self.root / ".ai-factory/local/F001" / worktree.RECORD).exists())

    def test_the_commit_removes_a_worktree_that_holds_only_the_candidate(self):
        self.with_a_worktree()
        output = self.ok("commit", "F001")
        self.assertTrue(self.gone())
        self.assertIn(f"[FACTORY] IDE worktree · removed: {self.place}", output)
        self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), self.state()["baseline"]["commit"])

    def test_without_a_worktree_nothing_is_said_about_one(self):
        self.completed()
        self.assertNotIn("IDE worktree", self.ok("commit", "F001"))

    def test_a_worktree_with_the_owners_own_file_is_kept_and_the_commit_stands(self):
        self.with_a_worktree()
        (self.place / "notes.txt").write_text("mine\n")
        output = self.ok("commit", "F001")
        self.assertIn("IDE worktree · kept, because the factory did not write these", output)
        self.assertIn("  notes.txt", output)
        self.assertEqual((self.place / "notes.txt").read_text(), "mine\n")
        made = self.git("rev-parse", BRANCH)
        # Moved away and asked again: the commit is recognised and the worktree goes now.
        (self.place / "notes.txt").unlink()
        output = self.ok("commit", "F001")
        self.assertIn(f"already committed: {made[:10]}", output)
        self.assertTrue(self.gone())

    def test_a_worktree_with_a_commit_made_there_is_kept_and_the_commit_stands(self):
        self.with_a_worktree()
        subprocess.check_call(["git", "-c", "user.name=Owner", "-c", "user.email=o@example.invalid", "commit", "-qam",
                               "made in the IDE"], cwd=self.place)
        output = self.ok("commit", "F001")
        self.assertIn("IDE worktree · not removed: a commit was made there", output)
        self.assertTrue(self.place.exists())
        self.assertIn(BRANCH, self.branches())

    def test_a_cleanup_that_fails_is_reported_and_never_undoes_the_commit(self):
        self.with_a_worktree()
        with patch("factory_engine.worktree.remove", side_effect=OSError("disk says no")):
            output = self.ok("commit", "F001")
        self.assertIn("IDE worktree · not removed: disk says no", output)
        self.assertIn(f"on {BRANCH}", output)
        self.assertIn(BRANCH, self.branches())

    def test_approving_and_committing_in_one_answer_removes_it_too_and_declining_the_commit_keeps_it(self):
        self.refined()
        self.ok("approve", "F001", screen=self.screen)
        self.ok("run", "F001", "--non-interactive", screen=self.screen)
        self.ok("approve", "F001", screen=self.screen)
        self.ok("run", "F001", "--non-interactive", screen=self.screen)
        self.assertTrue(self.place.exists())
        self.look = "\n"
        self.answer = "commit"
        output = self.ok("approve", "F001", screen=self.screen)
        self.assertIn(BRANCH, self.branches())
        self.assertIn("IDE worktree · removed", output)
        self.assertTrue(self.gone())

    def test_a_declined_commit_leaves_the_worktree_alone(self):
        self.with_a_worktree()
        self.look = "\n"
        self.assertEqual(self.cli("commit", "F001")[0], 1)
        self.assertTrue((self.place / legacy.PROD_PATH).is_file())


class ReviewFindingsTest(Committing):
    """Found by an independent review of the first version: each of these went wrong, or was not tested."""

    def setUp(self):
        super().setUp()
        self.place = worktree.location(self.root, "F001")
        self.addCleanup(shutil.rmtree, self.place.parent, ignore_errors=True)
        self.screen = presentation.Tools("idea").display({"diff_viewer": "intellij", "worktree": "on"})

    def on_top(self, message="one more, made by hand"):
        """A commit on top of the task's branch, made without touching the working tree."""
        made = self.git("commit-tree", f"{BRANCH}^{{tree}}", "-p", BRANCH, "-m", message)
        self.git("update-ref", f"refs/heads/{BRANCH}", made)
        return made

    def test_c_during_a_run_removes_the_worktree_and_the_run_does_not_bring_it_back(self):
        self.refined()
        self.look = "\n"
        self.answer = "commit"
        output = self.ok("run", "F001", screen=self.screen)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertIn(BRANCH, self.branches())
        self.assertIn("IDE worktree · removed", output)
        self.assertFalse(self.place.exists(), "the run wrote it again after the commit had removed it")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        self.assertNotIn("The IDE worktree is still there", output)
        self.assertEqual([offer for offer in self.offers if offer[1]], [("final", BRANCH)], "offered once, at the end")

    def test_an_interrupt_after_the_approval_leaves_the_task_completed(self):
        for target in ("factory_engine.commit.create", "factory_engine.worktree.remove"):
            with self.subTest(interrupted=target):
                self.setUp()
                self.refined()
                for _ in range(2):
                    self.ok("approve", "F001", screen=self.screen)
                    self.ok("run", "F001", "--non-interactive", screen=self.screen)
                self.answer = "commit"
                with patch(target, side_effect=KeyboardInterrupt):
                    code, _ = self.cli("approve", "F001", screen=self.screen)
                self.assertEqual(code, 130)
                state = self.state()
                self.assertEqual(state["stage"], "COMPLETED", "an approved task was paused by Ctrl-C")
                self.assertNotIn("resume_stage", state)
                self.assertIn("final", state["approvals"])
                self.look = "y\n"
                self.ok("commit", "F001")
                self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), state["baseline"]["commit"])

    def test_a_branch_with_more_than_the_candidate_is_never_called_committed(self):
        self.completed()
        self.ok("worktree", "F001", screen=self.screen)
        self.ok("commit", "F001")
        self.ok("worktree", "F001", screen=self.screen)  # looked at again afterwards
        extra = self.on_top()
        error = self.fail_to_commit()
        self.assertIn(f"{BRANCH} already exists and is not exactly this candidate", error)
        self.assertNotIn("--ff-only", error)
        self.assertEqual(self.git("rev-parse", BRANCH), extra, "left as it is")
        self.assertTrue(self.place.exists(), "nothing was cleaned up on the strength of that branch")

    def test_a_branch_of_that_name_made_from_a_later_commit_is_never_called_committed(self):
        self.completed()
        self.ok("commit", "F001")
        self.git("merge", "--quiet", "--ff-only", BRANCH)
        self.git("commit", "--quiet", "--allow-empty", "-m", "later work")
        self.git("branch", "--force", BRANCH)
        self.assertIn("is not exactly this candidate", self.fail_to_commit())

    def test_the_same_commit_reworded_by_the_owner_is_still_the_candidate(self):
        self.completed()
        self.ok("commit", "F001")
        base = self.state()["baseline"]["commit"]
        reworded = self.git("commit-tree", f"{BRANCH}^{{tree}}", "-p", base, "-m", "fix(dsl): in the owner's words")
        self.git("update-ref", f"refs/heads/{BRANCH}", reworded)
        self.assertIn(f"already committed: {reworded[:10]} on {BRANCH}", self.ok("commit", "F001"))

    def test_status_stops_suggesting_the_commit_once_it_exists(self):
        self.refined()
        for _ in range(2):
            self.ok("approve", "F001")
            self.ok("run", "F001", "--non-interactive")
        self.answer = "commit"
        output = self.ok("approve", "F001")
        made = self.git("rev-parse", BRANCH)
        self.assertNotIn("./factory commit F001", output)
        status = self.ok("status", "F001")
        self.assertIn(f"Committed as {made[:10]}", status)
        self.assertIn(BRANCH, status)
        self.assertNotIn("./factory commit F001", status)

    def test_a_new_file_and_an_executable_file_keep_the_right_modes(self):
        script = self.root / "scripts/release.sh"
        script.parent.mkdir(exist_ok=True)
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        self.git("add", "scripts/release.sh")
        self.git("commit", "-qm", "an executable file")
        base = self.git("rev-parse", "HEAD")
        planned = {"base": base, "branch": "factory/modes", "message": "test\n",
                   "edits": {"scripts/release.sh": "#!/bin/sh\necho changed\n",
                             "shop-dsl/src/main/kotlin/Brand New.kt": "class New\n"}}
        made = commit.create(self.root, planned)
        listed = dict(line.split("\t")[::-1] for line in self.git("ls-tree", "-r", made).splitlines())
        self.assertTrue(listed["scripts/release.sh"].startswith("100755 blob"))
        self.assertTrue(listed["shop-dsl/src/main/kotlin/Brand New.kt"].startswith("100644 blob"))
        self.assertEqual(self.git("show", f"{made}:shop-dsl/src/main/kotlin/Brand New.kt"), "class New")
        self.assertEqual(self.git("status", "--porcelain", "--", "scripts", "shop-dsl"), "")

    def test_a_commit_never_runs_beside_another_controller_of_the_same_task(self):
        self.completed()
        task = self.flow().task
        with State(self.root / ".ai-factory/local/F001", task).lock():
            with self.assertRaisesRegex(Blocked, "Another controller owns this task"):
                self.cli("commit", "F001")
        self.assertNotIn(BRANCH, self.branches())

    def test_without_a_git_identity_nothing_is_created_and_the_task_is_untouched(self):
        self.completed()
        for key in ("user.name", "user.email"):
            self.git("config", "--unset", key)
        self.git("config", "user.useConfigOnly", "true")
        state = self.state()
        with tempfile.TemporaryDirectory() as home, \
                patch.dict(os.environ, {"HOME": home, "XDG_CONFIG_HOME": home, "GIT_CONFIG_NOSYSTEM": "1"}):
            error = self.fail_to_commit()
        self.assertIn("Not committed: git commit-tree failed", error)
        self.assertNotIn(BRANCH, self.branches())
        self.assertEqual(self.state(), state)

    def test_a_detached_head_and_a_signing_setting_do_not_stop_it_and_the_commit_is_unsigned(self):
        self.completed()
        self.git("config", "commit.gpgsign", "true")
        self.git("config", "gpg.program", "/nonexistent/gpg")
        self.git("checkout", "--quiet", "--detach")
        head = self.git("rev-parse", "HEAD")
        code, output = self.cli("commit", "F001")
        self.assertEqual(code, 0, output + self.err.getvalue())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("log", "-1", "--format=%G?", BRANCH), "N", "no signature, as the guide says")
