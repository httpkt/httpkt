"""Human-readable output: optional display tools, plain fallback, approval summaries, clean JSON, setup.

Synthetic repository, fake providers and gates, fake Glow, Delta, Bat and Homebrew: no model, no Maven,
no real presentation command and nothing installed.
"""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import test_factory as legacy
import test_resilience as resilience
import factory
from factory_engine import metrics, onboarding, rules, views, worktree
from factory_engine.core import Blocked, FactoryError, State, identity, load_config
from factory_engine.intake import load_tasks
from factory_engine.display import Display, find_tool, install_hint, project_commands, settings, viewer_commands
from factory_engine.timing import TaskTimer, read_timing
from factory_engine.workflow import Workflow

HASH = re.compile(r"\b[0-9a-f]{64}\b")
MARKDOWN = "# Title\n\nSome text.\n"
PATCH = "--- a/x.kt\n+++ b/x.kt\n@@ -1,2 +1,3 @@\n-val x = 1\n+val x = 2\n+val z = 4\n val y = 3\n"


class Tools:
    """Stands in for the installed presentation tools: records every command instead of running it."""

    def __init__(self, *installed, code=0, error=None):
        self.installed, self.code, self.error = set(installed), code, error
        self.commands = []

    def which(self, name):
        return f"/tools/{name}" if name in self.installed else None

    def run(self, argv, **options):
        self.commands.append(list(argv))
        self.input = options.get("input")
        if self.error:
            raise self.error
        return subprocess.CompletedProcess(argv, self.code)

    def display(self, configured=None, *, tty=True, env=None, columns=None):
        return Display(configured, env=env or {}, which=self.which, run=self.run, tty=tty, columns=columns)


def captured(action):
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        result = action()
    return result, out.getvalue(), err.getvalue()


class DisplayTest(unittest.TestCase):
    def test_tools_are_detected_including_the_debian_name_for_bat(self):
        tools = Tools("glow", "batcat")
        self.assertEqual(find_tool("glow", tools.which), "/tools/glow")
        self.assertEqual(find_tool("bat", tools.which), "/tools/batcat")
        self.assertIsNone(find_tool("delta", tools.which))

    def test_markdown_goes_through_glow_with_the_configured_theme_and_width(self):
        tools = Tools("glow", "delta", "bat")
        used, out, err = captured(lambda: tools.display({"theme": "light", "width": 100}).markdown(MARKDOWN))
        self.assertEqual(used, "glow")
        self.assertEqual(tools.commands, [["/tools/glow", "--width", "100", "--style", "light", "-"]])
        self.assertEqual(tools.input, MARKDOWN)
        self.assertEqual((out, err), ("", ""), "the tool writes to the terminal, the factory adds nothing")

    def test_auto_leaves_the_theme_to_the_tool_and_fits_the_terminal(self):
        for columns, width in ((90, "90"), (240, "120"), (20, "40")):
            tools = Tools("glow")
            captured(lambda: tools.display(columns=columns).markdown(MARKDOWN))
            self.assertEqual(tools.commands, [["/tools/glow", "--width", width, "-"]])

    def test_theme_can_be_overridden_for_one_shell(self):
        tools = Tools("glow", "delta")
        screen = tools.display({"theme": "dark"}, env={"FACTORY_THEME": "light"}, columns=100)
        captured(lambda: (screen.markdown(MARKDOWN), screen.diff(PATCH)))
        self.assertEqual(tools.commands, [["/tools/glow", "--width", "100", "--style", "light", "-"],
                                          ["/tools/delta", "--paging=never", "--light"]])

    def test_diff_goes_through_delta_and_never_through_a_pager(self):
        tools = Tools("delta", "bat")
        used, out, _ = captured(lambda: tools.display({"theme": "dark", "width": 160}).diff(PATCH, side_by_side=True))
        self.assertEqual(used, "delta")
        self.assertEqual(tools.commands,
                         [["/tools/delta", "--paging=never", "--dark", "--width", "160", "--side-by-side"]])
        self.assertEqual(out, "")

    def test_bat_highlights_when_the_preferred_tool_is_missing(self):
        tools = Tools("bat")
        screen = tools.display({"theme": "light"})
        used, _, _ = captured(lambda: (screen.markdown(MARKDOWN), screen.diff(PATCH)))
        self.assertEqual(used, ("bat", "bat"))
        self.assertEqual(tools.commands,
                         [["/tools/bat", "--language=markdown", "--style=plain", "--paging=never", "--theme=light"],
                          ["/tools/bat", "--language=diff", "--style=plain", "--paging=never", "--theme=light"]])
        tools = Tools("bat")
        used, out, _ = captured(lambda: tools.display({"syntax_highlighting": "never"}).diff(PATCH))
        self.assertEqual((used, out, tools.commands), ("plain", PATCH, []))

    def test_without_tools_the_text_is_printed_unchanged_and_silently(self):
        tools = Tools()
        screen = tools.display()
        used, out, err = captured(lambda: (screen.markdown(MARKDOWN), screen.diff(PATCH)))
        self.assertEqual(used, ("plain", "plain"))
        self.assertEqual(out, MARKDOWN + PATCH)
        self.assertEqual(err, "", "a missing optional tool is not worth a warning")
        self.assertNotIn("\x1b", out)

    def test_a_failing_tool_falls_back_and_is_not_tried_or_mentioned_again(self):
        for tools in (Tools("glow", code=1), Tools("glow", error=OSError("cannot start")),
                      Tools("glow", error=subprocess.TimeoutExpired("glow", 60))):
            screen = tools.display()
            used, out, err = captured(lambda: (screen.markdown(MARKDOWN), screen.markdown(MARKDOWN)))
            self.assertEqual(used, ("plain", "plain"))
            self.assertEqual(out, MARKDOWN * 2)
            self.assertEqual(err, "")
            self.assertEqual(len(tools.commands), 1)

    def test_redirected_output_no_color_and_json_never_reach_a_tool(self):
        for screen_for in (lambda t: t.display(tty=False),
                           lambda t: t.display(env={"NO_COLOR": "1"}),
                           lambda t: t.display(env={"TERM": "dumb"}),
                           lambda t: Display(None, plain=True, env={}, which=t.which, run=t.run, tty=True),
                           lambda t: Display(None, env={}, which=t.which, run=t.run)):  # StringIO is no terminal
            tools = Tools("glow", "delta", "bat")
            screen = screen_for(tools)
            _, out, err = captured(lambda: (screen.markdown(MARKDOWN), screen.diff(PATCH, side_by_side=True)))
            self.assertEqual((out, err, tools.commands), (MARKDOWN + PATCH, "", []))

    def test_side_by_side_without_delta_says_so_once_and_shows_the_unified_diff(self):
        tools = Tools("brew")
        screen = tools.display()
        _, out, err = captured(lambda: (screen.diff(PATCH, side_by_side=True), screen.diff(PATCH, side_by_side=True)))
        self.assertEqual(out, PATCH * 2)
        self.assertEqual(err.count("Side-by-side needs delta (brew install git-delta)"), 1)

    def test_wrong_display_settings_fall_back_to_auto_and_are_reported(self):
        options, problems = settings({"theme": "solarized", "width": 5, "markdown": "plain", "colour": "yes"}, {})
        self.assertEqual(options, {"markdown": "plain", "diff": "auto", "syntax_highlighting": "auto",
                                   "theme": "auto", "width": "auto", "diff_viewer": "terminal",
                                   "diff_viewer_command": [], "worktree": "off"})
        self.assertEqual(len(problems), 3)
        self.assertEqual(settings(None, {}), (options | {"markdown": "auto"}, []))
        tools = Tools("glow")
        _, out, _ = captured(lambda: tools.display({"markdown": "plain"}).markdown(MARKDOWN))
        self.assertEqual((out, tools.commands), (MARKDOWN, []))

    def test_install_hint_matches_the_platform_and_only_names_what_is_missing(self):
        self.assertIsNone(install_hint([]))
        self.assertEqual(install_hint(["glow", "delta", "bat"], Tools("brew").which), "brew install glow git-delta bat")
        self.assertEqual(install_hint(["delta"], Tools("brew").which), "brew install git-delta")
        self.assertIn("https://brew.sh", install_hint(["glow"], Tools().which, "darwin"))
        self.assertEqual(install_hint(["glow", "bat"], Tools().which, "linux"),
                         "Install with your package manager: glow bat")

    def test_the_shared_configuration_has_a_display_section_with_automatic_defaults(self):
        self.assertEqual(settings(legacy.CFG.get("display"), {}),
                         ({"markdown": "auto", "diff": "auto", "syntax_highlighting": "auto",
                           "theme": "auto", "width": "auto", "diff_viewer": "terminal",
                           "diff_viewer_command": [], "worktree": "off"}, []))
        self.assertIn("display", legacy.CFG)

    def test_the_diff_viewer_is_optional_and_a_wrong_value_falls_back_to_the_terminal(self):
        self.assertEqual(settings({}, {})[0]["diff_viewer"], "terminal")
        options, problems = settings({"diff_viewer": "emacs", "diff_viewer_command": "meld"}, {})
        self.assertEqual((options["diff_viewer"], options["diff_viewer_command"]), ("terminal", []))
        self.assertEqual(len(problems), 2)
        options, problems = settings({"diff_viewer": "custom", "diff_viewer_command": ["meld"]}, {})
        self.assertEqual((options["diff_viewer"], options["diff_viewer_command"], problems), ("custom", ["meld"], []))

    def test_each_viewer_gets_the_two_folders_in_its_own_way_and_nothing_is_rendered_here(self):
        with tempfile.TemporaryDirectory() as temporary:
            before, after = Path(temporary) / "before", Path(temporary) / "after"
            for folder in (before, after):
                folder.mkdir()
                (folder / "a.kt").write_text("x")
            (after / "new.kt").write_text("y")
            names, b, a = ["a.kt", "new.kt"], str(before), str(after)
            self.assertEqual(viewer_commands("intellij", before, after, names, which=Tools("idea").which),
                             [["/tools/idea", "diff", b, a]], "IntelliJ compares the two folders itself")
            self.assertEqual(viewer_commands("intellij", before, after, names, which=Tools().which, platform="darwin"),
                             [["open", "-na", "IntelliJ IDEA.app", "--args", "diff", b, a]])
            self.assertEqual(viewer_commands("intellij", before, after, names, which=Tools().which, platform="linux"), [])
            self.assertEqual(viewer_commands("vscode", before, after, names, which=Tools("code").which),
                             [["/tools/code", "--diff", b + "/a.kt", a + "/a.kt"], ["/tools/code", a + "/new.kt"]])
            self.assertEqual(viewer_commands("vscode", before, after, names, which=Tools().which), [])
            self.assertEqual(viewer_commands("custom", before, after, names, ["meld"]), [["meld", b, a]])
            self.assertEqual(viewer_commands("custom", before, after, names,
                                             ["git", "difftool", "--no-index", "--dir-diff", "{before}", "{after}"]),
                             [["git", "difftool", "--no-index", "--dir-diff", b, a]])
            for choice in ("terminal", "manual", "custom"):
                self.assertEqual(viewer_commands(choice, before, after, names), [])


class Presentation(resilience.Fixture):
    """The real CLI with fake agents and gates, and an owner whose approval prompts are recorded."""

    def setUp(self):
        super().setUp()
        self.asked = []
        self.offers = []     # per approval: what was asked, and the branch a local commit was offered on, if any
        self.answer = True
        self.questions = []  # what the owner was asked besides the approvals, with everything asked in order
        self.look = "\n"     # the owner's answer to the offer to look at the candidate first: Enter
        self.terminal = False  # whether `new` finds an owner to ask, and so goes on by itself
        # The owner's answer to model calls: the first one of a new task, and those beyond the approved number.
        # "authorize" is the question about the Claude account alone; with nobody at the terminal it is a no.
        self.models = {"start": True, "extra": True, "authorize": False}
        self.model_questions = []

    def consented(self, cfg, args):
        """The fake agents with the consents this command has. Here: subscription use, as in most tests."""
        self.providers.subscription = True
        return self.providers

    def cli(self, *argv, screen=None):
        build = lambda root, cfg, task, state, args: Workflow(root, cfg, task, state, self.consented(cfg, args),
                                                              self.gates)

        def confirm(kind, binding, summary=None, commit=None):
            self.asked.append((kind, binding, summary))
            self.offers.append((kind, commit))
            self.questions.append(kind)
            # Like the terminal: "commit" is an answer only where a commit was offered, and a plain yes elsewhere.
            return self.answer if commit or self.answer != "commit" else True

        def answer(question, tty=None):
            self.questions.append(question)
            return self.look

        def models(text, kind, count=1):
            self.model_questions.append((kind, text))
            self.questions.append(text)
            return self.models[kind]

        self.err = StringIO()
        out = StringIO()
        patches = [patch("factory.flow_for", side_effect=build), patch("factory.terminal_confirm", side_effect=confirm)]
        if screen:
            patches.append(patch("factory.Display", return_value=screen))
        with patches[0], patches[1], patch("factory.terminal_answer", side_effect=answer), \
                patch("factory.model_confirm", side_effect=models), \
                patch("factory.at_terminal", side_effect=lambda: self.terminal), \
                redirect_stdout(out), redirect_stderr(self.err):
            if screen:
                with patches[2]:
                    code = factory.main(list(argv), self.root)
            else:
                code = factory.main(list(argv), self.root)
        return code, out.getvalue()

    def ok(self, *argv, **options):
        code, output = self.cli(*argv, **options)
        self.assertEqual(code, 0, output + self.err.getvalue())
        return output

    def flow(self, key="F001"):
        """The task as a fresh process sees it, for looking at what the CLI stored."""
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        load_tasks(self.root, cfg)
        task = cfg["tasks"][key]
        state = State(self.root / ".ai-factory/local" / key, task)
        return Workflow(self.root, cfg, task, state, self.providers, self.gates)

    def refined(self):
        self.ok("new", "bug", "Keep path encoding stable")
        self.ok("refine", "F001")

    def completed(self):
        self.refined()
        output = self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        return output

    def task_files(self):
        """Every byte the factory keeps for the tasks, to prove that looking changes nothing."""
        return {path.relative_to(self.root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted((self.root / ".ai-factory/local").rglob("*"))
                if path.is_file() and path.name not in {"lock", "intake.lock"}}

    def tree(self):
        return subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"], cwd=self.root)


class ApprovalTest(Presentation):
    def test_each_approval_says_what_and_why_and_stores_exactly_what_was_shown(self):
        output = self.completed()
        kinds = [kind for kind, _, _ in self.asked]
        self.assertEqual(kinds, ["baseline", "plan", "final"])
        stored = self.state()["approvals"]
        for kind, binding, summary in self.asked:
            with self.subTest(kind=kind):
                self.assertEqual(stored[kind]["binding"], binding, "the stored approval is the one that was explained")
                for heading in ("Why", "You approve", "Kept", "Then"):
                    self.assertIn(f"  {heading}", summary)
                self.assertIsNone(HASH.search(summary), "no raw hashes in the normal view")
                self.assertNotIn("{", summary)
        scope, plan, final = (summary for _, _, summary in self.asked)
        self.assertIn("Scope approval · F001 · Fix path encoding", scope)
        self.assertIn(f"Test files: {legacy.TEST_PATH}", scope)
        self.assertIn(f"Implementation files: {legacy.PROD_PATH}", scope)
        self.assertIn("Commit title: Fix path encoding", scope)
        self.assertIn("Risk normal · pipeline standard · reviews by separate providers", scope)
        self.assertIn("./factory show F001", scope)
        self.assertIn("No earlier approval is affected", scope)
        self.assertIn("Plan approval · F001", plan)
        self.assertIn("Reviews: architect APPROVED · tester APPROVED", plan)
        self.assertIn("./factory show F001 --plan", plan)
        self.assertIn("Your scope approval of", plan)
        self.assertIn("Final approval · F001", final)
        self.assertIn("The verified candidate: 2 files, +", final)
        self.assertIn(legacy.PROD_PATH, final)
        self.assertIn("  new tests failed before the fix (RED)\n", final)
        self.assertIn("  GREEN passed\n", final)
        self.assertIn("Final review: APPROVED", final)
        self.assertIn("./factory diff F001", final)
        self.assertIn("does not apply anything to your working tree", final)
        self.assertIn("Your scope and plan approvals", final)
        for confirmation in ("Approved: scope for F001 at ", "Approved: plan for F001 at ",
                             "Approved: final candidate for F001 at ", "Still valid: scope and plan approval."):
            self.assertIn(confirmation, output)
        self.assertIn("Completed, the candidate diff is ready for you to apply", output)

    def test_the_summary_is_built_from_the_binding_it_is_shown_with(self):
        self.refined()
        self.ok("approve", "F001")
        kind, binding, summary = self.asked[-1]
        flow = self.flow()
        flow.prepare(write=False)
        self.assertEqual(binding, flow.approval_value("baseline"))
        changed = {**binding, "risk": "security", "pipeline": "fast", "review_independence": "session",
                   "scope": {**binding["scope"], "implementation_files": ["httpkt-dsl/src/main/kotlin/Other.kt"]}}
        other = views.approval_summary(flow, kind, changed)
        self.assertIn("Implementation files: httpkt-dsl/src/main/kotlin/Other.kt", other)
        self.assertIn("Risk security · pipeline fast · reviews in separate sessions, not separate providers", other)

    def test_verbose_adds_the_exact_stored_identity(self):
        self.refined()
        self.ok("approve", "F001", "--verbose")
        _, binding, summary = self.asked[-1]
        self.assertIn("Exact identity stored with the approval:", summary)
        self.assertEqual(json.loads(summary.split("approval:\n", 1)[1]), binding)

    def test_a_declined_approval_says_so_and_stores_nothing(self):
        self.refined()
        self.answer = False
        code, output = self.cli("approve", "F001")
        self.assertEqual(code, 1)
        self.assertIn("Not approved. Nothing was changed.", output)
        self.assertNotIn("Approved:", output)
        self.assertEqual(self.state()["approvals"], {})
        self.assertEqual(self.state()["stage"], "REFINED")

    def test_y_yes_and_approve_in_any_case_approve_and_everything_else_declines(self):
        for answer in ("y\n", "Y\n", "yes\n", "YES\n", " Yes \n", "approve\n", "APPROVE\n", "Approve"):
            self.assertTrue(factory.affirmative(answer), answer)
        for answer in ("", "\n", "n\n", "N\n", "no\n", "yy\n", "ok\n", "approved\n", "y es\n"):
            self.assertFalse(factory.affirmative(answer), answer)
        asked = []
        with patch("factory.terminal_answer", side_effect=lambda question: asked.append(question) or "Yes\n"):
            self.assertTrue(factory.terminal_confirm("final", {}, "Final approval · F001"))
        with patch("factory.terminal_answer", return_value="\n"):
            self.assertFalse(factory.terminal_confirm("final", {}, "Final approval · F001"))
        self.assertIn("Final approval · F001", asked[0])
        self.assertTrue(asked[0].endswith("Approve? y or yes approves, Enter or n declines: "))

    def test_an_answer_typed_before_the_question_appeared_is_discarded(self):
        # A long run leaves time to press keys by habit: a y typed then must never approve what comes later.
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        os.write(master, b"y\n")
        result = {}

        def ask():
            try:
                result["answer"] = factory.terminal_answer("Approve? ", os.ttyname(slave))
            except Exception as error:  # reported by the test below instead of dying silently in the thread
                result["error"] = error

        owner = threading.Thread(daemon=True, target=ask)
        owner.start()
        shown = b""
        while b"Approve? " not in shown:
            # A terminal that never shows the question fails the test within ten seconds instead of hanging the suite.
            ready = select.select([master], [], [], 10)[0]
            self.assertNotIn("error", result, f"the question could not be asked: {result.get('error')!r}")
            self.assertTrue(ready, "the question never reached the terminal")
            shown += os.read(master, 1024)
        os.write(master, b"n\n")
        owner.join(10)
        self.assertFalse(owner.is_alive())
        self.assertNotIn("error", result)
        self.assertEqual(result["answer"].strip(), "n")
        self.assertFalse(factory.affirmative(result["answer"]))

    def test_only_the_owner_at_the_terminal_can_approve(self):
        self.refined()
        build = lambda root, cfg, task, state, args: Workflow(root, cfg, task, state, self.providers, self.gates)
        with patch("factory.flow_for", side_effect=build), patch("builtins.open", side_effect=OSError("no terminal")), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()) as err:
            self.assertEqual(factory.main(["approve", "F001"], self.root), 1)
        self.assertIn("Approval requires a human terminal", err.getvalue())
        self.assertEqual(self.state()["approvals"], {})

    def test_a_new_baseline_explains_what_changed_what_is_kept_and_what_is_reset(self):
        self.refined()
        self.ok("approve", "F001")
        (self.root / "README.md").write_text("Unrelated documentation change\n")
        (self.root / "AGENTS.md").write_text("fixture, edited\n")
        refines = self.providers.count("refine")
        status = self.ok("status", "F001")
        self.assertIn("Needs a new baseline approval", status)
        self.assertIn("changed after your approval", status)
        self.assertIn("./factory approve F001 --baseline", status)
        self.assertIn("baseline", self.state()["approvals"], "looking at the status does not clear an approval")
        output = self.ok("approve", "F001", "--baseline")
        kind, binding, summary = self.asked[-1]
        self.assertEqual(kind, "new source baseline")
        self.assertEqual(binding["source_fingerprint"], identity(self.root, self.flow().cfg)["fingerprint"])
        self.assertIn("New baseline approval · F001 · Fix path encoding", summary)
        self.assertIn("Source files in scope changed (2):", summary)
        self.assertIn("  M AGENTS.md", summary)
        self.assertIn("  A README.md", summary)
        self.assertNotIn("Factory rules changed", summary)
        self.assertNotIn("The specification changed", summary)
        self.assertIn("no new refine call", summary)
        self.assertIn("Earlier scope, plan and final approvals", summary)
        self.assertIsNone(HASH.search(summary))
        self.assertIn("Approved: new baseline for F001 at ", output)
        self.assertIn("./factory run F001", output)
        self.assertEqual(self.providers.count("refine"), refines)
        self.assertEqual(self.state()["approvals"]["baseline"]["binding"]["source_fingerprint"],
                         binding["source_fingerprint"])

    def test_a_rule_change_is_named_as_the_reason_for_a_new_baseline(self):
        self.refined()
        self.ok("approve", "F001")
        (self.root / ".ai-factory/policies/security.md").write_text("Changed policy.\n")
        self.ok("approve", "F001", "--baseline")
        summary = self.asked[-1][2]
        self.assertIn("Factory rules changed", summary)
        self.assertNotIn("Source files in scope changed", summary)

    def test_no_approval_is_offered_when_the_summary_no_longer_matches_the_source(self):
        self.refined()
        self.ok("approve", "F001")
        (self.root / "README.md").write_text("Unrelated documentation change\n")
        flow = self.flow()
        with self.assertRaisesRegex(Blocked, "drifted"):
            flow.prepare(write=False)
        current = identity(self.root, flow.cfg)
        stale = {"baseline_commit": current["commit"], "source_fingerprint": "0" * 64,
                 "task_hash": flow.data["task_hash"], "policy_hash": flow.data["policy_hash"]}
        self.assertIsNone(views.approval_summary(flow, "new source baseline", stale))


class ReviewTest(Presentation):
    """The candidate in the owner's own diff viewer: copies to look at, never a change to the candidate."""

    def awaiting_final_approval(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED")
        self.questions.clear()

    def copies(self):
        review = self.root / ".ai-factory/local/F001/review"
        return review / "before", review / "after"

    def test_the_viewer_gets_read_only_before_and_after_copies_and_nothing_else_changes(self):
        self.awaiting_final_approval()
        tree, production = self.tree(), (self.root / legacy.PROD_PATH).read_text()
        state = (self.root / ".ai-factory/local/F001/state.json").read_bytes()
        tools = Tools("idea")
        output = self.ok("diff", "F001", "--viewer", "intellij", screen=tools.display())
        before, after = self.copies()
        self.assertEqual(tools.commands, [["/tools/idea", "diff", str(before), str(after)]])
        changed = sorted(path.relative_to(after).as_posix() for path in after.rglob("*") if path.is_file())
        self.assertEqual(changed, [legacy.PROD_PATH, legacy.TEST_PATH], "only the files the candidate changes")
        self.assertEqual((before / legacy.PROD_PATH).read_text(), production)
        self.assertEqual((after / legacy.PROD_PATH).read_text(), "implemented\n")
        self.assertEqual((after / legacy.PROD_PATH).stat().st_mode & 0o777, 0o400)
        self.assertIn("Opened the candidate in IntelliJ IDEA:", output)
        self.assertIn("  after   .ai-factory/local/F001/review/after", output)
        self.assertIn("Editing them changes nothing", output)
        self.assertEqual((self.tree(), (self.root / legacy.PROD_PATH).read_text()), (tree, production))
        self.assertEqual((self.root / ".ai-factory/local/F001/state.json").read_bytes(), state)

    def test_an_edited_copy_changes_neither_the_candidate_nor_what_is_approved(self):
        self.awaiting_final_approval()
        self.ok("diff", "F001", "--viewer", "manual")
        flow = self.flow()
        verified, exported = flow.candidate_hash(), flow.data["exported_diff"]["sha256"]
        copy = self.copies()[1] / legacy.PROD_PATH
        copy.chmod(0o600)
        copy.write_text("something else\n")
        self.ok("approve", "F001")
        binding = self.state()["approvals"]["final"]["binding"]
        self.assertEqual((binding["diff_hash"], binding["tested"], binding["exported_diff"]),
                         (verified, verified, exported))
        self.assertEqual(self.state()["edits"][legacy.PROD_PATH], "implemented\n")

    def test_the_preferred_viewer_is_offered_once_before_the_final_approval_only(self):
        tools = Tools("idea")
        screen = tools.display({"diff_viewer": "intellij"})
        self.refined()
        self.look = "y\n"
        self.ok("run", "F001", screen=screen)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        offers = [question for question in self.questions if question not in {"baseline", "plan", "final"}]
        self.assertIn("Read the plan here before you decide?", offers.pop(0))  # the plan, before its own approval
        self.assertEqual(len(offers), 1)
        self.assertIn("Look at the candidate's changes in IntelliJ IDEA before you decide?", offers[0])
        self.assertTrue(offers[0].endswith("y or yes shows them, Enter or n skips: "))
        self.assertEqual(self.questions.index(offers[0]) + 1, self.questions.index("final"),
                         "the offer comes right before the final approval")
        before, after = self.copies()
        self.assertEqual(tools.commands, [["/tools/idea", "diff", str(before), str(after)]])
        self.assertEqual(self.state()["approvals"]["final"]["binding"]["diff_hash"], self.flow().candidate_hash())

    def test_declining_the_offer_opens_nothing_and_looking_is_not_approving(self):
        tools = Tools("idea")
        screen = tools.display({"diff_viewer": "intellij"})
        self.awaiting_final_approval()
        self.answer = False
        self.assertEqual(self.cli("approve", "F001", screen=screen)[0], 1)
        self.assertEqual(tools.commands, [])
        self.assertFalse(self.copies()[0].exists())
        self.look = "yes\n"
        code, output = self.cli("approve", "F001", screen=screen)
        self.assertEqual(code, 1, "the candidate was shown and the approval was still declined")
        self.assertEqual(len(tools.commands), 1)
        self.assertIn("Not approved. Nothing was changed.", output)
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertNotIn("final", self.state()["approvals"])

    def test_the_plan_is_offered_where_its_approval_is_asked_and_reading_it_is_not_approving(self):
        # Live finding, F001 in a new clone: the plan approval named `show --plan`, so reading the plan meant
        # declining, showing it and resuming. The final approval already offered its candidate in place.
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertEqual(self.state()["stage"], "PLAN_APPROVAL_REQUIRED")
        plan = (self.root / ".ai-factory/local/F001" / self.state()["plan"]["path"]).read_text()
        self.questions.clear()
        self.look, self.answer = "y\n", False
        code, output = self.cli("approve", "F001", screen=Tools().display())
        self.assertEqual(code, 1)
        self.assertIn("Read the plan here before you decide? y or yes shows it, Enter or n skips: ", self.questions[0])
        self.assertEqual(self.questions[1], "plan", "asked before the approval, not instead of it")
        self.assertIn(plan.strip(), output)
        self.assertNotIn("plan", self.state()["approvals"])
        self.look = "\n"
        self.assertNotIn(plan.strip(), self.cli("approve", "F001", screen=Tools().display())[1], "Enter skips")

    def test_a_refined_task_is_named_by_its_refined_title_not_by_the_cut_description(self):
        # Live finding, F001: every heading showed the typed description cut at 140 characters, while the
        # refinement's title was used for the commit only.
        self.ok("new", "feature", "Expose response headers on the exception " + "and keep every value out " * 6)
        self.assertIn("and keep every value out", self.ok("status", "F001").splitlines()[0])
        self.ok("refine", "F001")
        title = self.state()["refinement"]["title"]
        self.assertEqual(self.ok("status", "F001").splitlines()[0], f"F001 · {title}")
        self.assertIn(f"F001 · {title}", self.ok("approve", "F001") and self.asked[-1][2].splitlines()[0])
        self.assertRegex(self.ok("list"), rf"F001\s.*{title}")

    def test_the_terminal_stays_the_default_viewer_with_delta_and_a_plain_fallback(self):
        self.awaiting_final_approval()
        self.look = "y\n"
        self.answer = False
        saved = (self.root / ".ai-factory/local/F001/candidate.diff").read_text()
        tools = Tools("delta")
        self.cli("approve", "F001", screen=tools.display())
        self.assertIn("Look at the candidate's changes here before you decide?", self.questions[0])
        self.assertEqual(tools.commands, [["/tools/delta", "--paging=never"]])
        self.assertEqual(tools.input, saved)
        self.assertIn(saved, self.cli("approve", "F001", screen=Tools().display())[1], "without Delta: the plain patch")
        self.assertFalse(self.copies()[0].exists(), "the terminal needs no copies")

    def test_manual_names_the_folders_without_asking_and_a_missing_viewer_falls_back_to_them(self):
        self.awaiting_final_approval()
        self.answer = False
        output = self.cli("approve", "F001", screen=Tools().display({"diff_viewer": "manual"}))[1]
        self.assertEqual(self.questions, ["final"], "manual asks nothing before the approval")
        self.assertIn("Compare these two folders in the tool you prefer:", output)
        self.assertIn("  before  .ai-factory/local/F001/review/before", output)
        failing = Tools("idea", code=1)
        output = self.ok("diff", "F001", "--open", screen=failing.display({"diff_viewer": "intellij"}))
        self.assertIn("Could not start IntelliJ IDEA. Compare these two folders yourself", output)
        self.assertIn("./factory diff F001", output)
        missing = Tools()
        output = self.ok("diff", "F001", "--open", screen=missing.display({"diff_viewer": "vscode"}))
        self.assertEqual(missing.commands, [])
        self.assertIn("Could not start VS Code.", output)

    def test_the_viewer_is_a_personal_setting_that_touches_no_approval(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(resilience.SESSION_MODE)
        self.refined()
        self.ok("approve", "F001")
        self.assertIn("diff-viewer  terminal · this terminal", self.ok("config"))
        output = self.ok("config", "diff-viewer", "intellij")
        self.assertIn("Diff viewer: intellij · IntelliJ IDEA.", output)
        self.assertTrue(local.read_text().startswith(resilience.SESSION_MODE), "every existing line is kept")
        self.assertEqual(load_config(self.root / ".ai-factory/factory.toml")["display"]["diff_viewer"], "intellij")
        self.ok("config", "diff-viewer", "custom", "git", "difftool", "--no-index", "--dir-diff", "{before}", "{after}")
        display = load_config(self.root / ".ai-factory/factory.toml")["display"]
        self.assertEqual((display["diff_viewer"], display["diff_viewer_command"]),
                         ("custom", ["git", "difftool", "--no-index", "--dir-diff", "{before}", "{after}"]))
        self.assertEqual(local.read_text().count("diff_viewer ="), 1, "changing the setting replaces its line")
        self.assertIn("custom · your own diff tool · git difftool", self.ok("config"))
        text = local.read_text()
        for wrong in (("diff-viewer", "emacs"), ("diff-viewer", "custom"), ("diff-viewer", "intellij", "extra"),
                      ("pipeline", "fast"), ("diff-viewer",)):
            code, output = self.cli("config", *wrong)
            self.assertEqual(code, 1, wrong)
            self.assertIn("Nothing was changed.", output)
        self.assertEqual(local.read_text(), text)
        flow = self.flow()
        flow.prepare()
        self.assertTrue(flow.has_approval("baseline"), "a display setting never invalidates an approval")


class WorktreeTest(Presentation):
    """An optional Git worktree per task: the candidate as local changes in the owner's IDE, and only a view."""

    def setUp(self):
        super().setUp()
        self.place = worktree.location(self.root, "F001")
        self.addCleanup(shutil.rmtree, self.place.parent, ignore_errors=True)
        self.tools = Tools("idea")
        self.screen = self.tools.display({"diff_viewer": "intellij", "worktree": "on"})

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.place).decode()

    def local_changes(self):
        """What an IDE lists as local changes in the task's worktree."""
        return sorted(line[3:] for line in self.git("status", "--porcelain", "--untracked-files=all").splitlines())

    def awaiting_final_approval(self):
        self.refined()
        self.ok("approve", "F001", screen=self.screen)
        self.ok("run", "F001", "--non-interactive", screen=self.screen)
        self.ok("approve", "F001", screen=self.screen)
        output = self.ok("run", "F001", "--non-interactive", screen=self.screen)
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED")
        self.questions.clear()
        return output

    def test_nothing_is_created_unless_the_owner_turned_it_on(self):
        self.completed()
        self.assertFalse(self.place.parent.exists())
        self.assertEqual(len(self.git("worktree", "list", cwd=self.root).splitlines()), 1)
        self.assertFalse((self.root / ".ai-factory/local/F001" / worktree.RECORD).exists())

    def test_the_worktree_shows_exactly_the_candidate_and_the_owners_tree_is_untouched(self):
        self.refined()
        tree, branches = self.tree(), self.git("branch", "--all", cwd=self.root)
        self.ok("approve", "F001", screen=self.screen)
        output = self.ok("run", "F001", "--non-interactive", screen=self.screen)
        self.assertEqual(output.count(f"[FACTORY] IDE worktree · {self.place}"), 1,
                         "named once, when it is created at the start of the first run")
        self.assertEqual(self.local_changes(), [], "it exists before anything is written")
        self.ok("approve", "F001", screen=self.screen)
        self.assertNotIn("IDE worktree", self.ok("run", "F001", "--non-interactive", screen=self.screen))
        self.assertEqual(self.state()["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.local_changes(), sorted([legacy.PROD_PATH, legacy.TEST_PATH]))
        for name, content in self.state()["edits"].items():
            self.assertEqual((self.place / name).read_text(), content)
        # The owner's uncommitted and untracked source files are the starting point there, not a change.
        self.assertEqual(self.git("show", f"HEAD:{legacy.PROD_PATH}"), "dirty original\n")
        self.assertEqual(self.git("show", "HEAD:consumer-tests/src/fixture.kt"), "untracked original\n")
        self.assertEqual((self.tree(), (self.root / legacy.PROD_PATH).read_text()), (tree, "dirty original\n"))
        self.assertEqual(self.git("branch", "--all", cwd=self.root), branches, "the baseline commit is on no branch")
        self.assertFalse((self.place / ".ai-factory").exists(), "no local factory state or settings in the view")
        for prompt in self.providers.inputs:
            self.assertNotIn(str(self.place.parent), prompt, "no provider is told about the worktree")
        flow = self.flow()
        flow.prepare()
        verified = flow.candidate_hash()
        approval = self.ok("approve", "F001", screen=self.screen)
        self.assertIn(f"The IDE worktree shows exactly this candidate: {self.place}", approval)
        binding = self.state()["approvals"]["final"]["binding"]
        self.assertEqual((binding["diff_hash"], binding["tested"]), (verified, verified))

    def test_the_candidate_appears_stage_by_stage_while_the_factory_works(self):
        seen, real = [], worktree.sync

        def watching(*args):
            shown = real(*args)
            seen.append((self.state()["stage"], self.local_changes()))
            return shown

        with patch.object(worktree, "sync", side_effect=watching):
            self.awaiting_final_approval()
        during = dict(seen)
        self.assertEqual(during["TEST_IMPLEMENTATION"], [], "created before the first line is written")
        self.assertEqual(during["RED_VERIFICATION"], [legacy.TEST_PATH], "the tests are visible while RED runs")
        self.assertEqual(during["GREEN_VERIFICATION"], sorted([legacy.PROD_PATH, legacy.TEST_PATH]),
                         "the change is visible while GREEN runs")

    def test_a_file_changed_by_hand_there_is_kept_and_is_never_part_of_the_candidate(self):
        self.awaiting_final_approval()
        flow = self.flow()
        flow.prepare()
        verified = flow.candidate_hash()
        (self.place / legacy.PROD_PATH).write_text("mine\n")
        (self.place / "notes.txt").write_text("a note\n")
        output = self.ok("approve", "F001", screen=self.screen)
        self.assertIn(f"The IDE worktree differs from this candidate in: {legacy.PROD_PATH}, notes.txt.", output)
        self.assertIn("You approve the candidate; those files are not part of it.", output)
        self.assertEqual((self.place / legacy.PROD_PATH).read_text(), "mine\n", "never overwritten")
        state = self.state()
        self.assertEqual(state["edits"][legacy.PROD_PATH], "implemented\n")
        self.assertEqual(state["approvals"]["final"]["binding"]["diff_hash"], verified)

    def test_removal_keeps_a_worktree_that_holds_somebody_elses_work(self):
        self.awaiting_final_approval()
        state = (self.root / ".ai-factory/local/F001/state.json").read_bytes()
        (self.place / legacy.PROD_PATH).write_text("mine\n")
        code, output = self.cli("worktree", "F001", "--remove")
        self.assertEqual(code, 1)
        self.assertIn(f"Kept {self.place}.", output)
        self.assertIn("  " + legacy.PROD_PATH, output)
        self.assertEqual((self.place / legacy.PROD_PATH).read_text(), "mine\n")
        (self.place / legacy.PROD_PATH).write_text("implemented\n")
        self.assertIn("F001 has no IDE worktree now.", self.ok("worktree", "F001", "--remove"))
        self.assertFalse(self.place.parent.exists())
        self.assertEqual(len(self.git("worktree", "list", cwd=self.root).splitlines()), 1)
        self.assertEqual((self.root / ".ai-factory/local/F001/state.json").read_bytes(), state)
        self.assertIn("F001 has no IDE worktree now.", self.ok("worktree", "F001", "--remove"), "asking twice is fine")

    def test_a_new_baseline_gives_a_new_worktree_unless_it_holds_somebody_elses_work(self):
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        directory = self.root / ".ai-factory/local/F001"
        first = worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {legacy.TEST_PATH: "a test\n"})
        self.assertEqual((first["created"], self.local_changes()), (True, [legacy.TEST_PATH]))
        (self.root / legacy.PROD_PATH).write_text("the owner went on working\n")
        (self.place / "notes.txt").write_text("a note\n")
        kept = worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {})
        self.assertEqual((kept["outdated"], kept["foreign"], kept["created"]), (True, ["notes.txt"], False))
        self.assertEqual(self.git("show", f"HEAD:{legacy.PROD_PATH}"), "dirty original\n")
        (self.place / "notes.txt").unlink()
        again = worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {})
        self.assertEqual((again["created"], again["outdated"], self.local_changes()), (True, False, []))
        self.assertEqual(self.git("show", f"HEAD:{legacy.PROD_PATH}"), "the owner went on working\n")

    def ignore(self, *patterns):
        """Ignore rules as the worktree sees them, without touching the task's baseline."""
        exclude = self.root / ".git/info/exclude"
        exclude.parent.mkdir(exist_ok=True)
        with exclude.open("a") as rules:
            rules.write("\n".join(patterns) + "\n")

    def editor_output(self):
        """What an editor and a build leave in a folder they have had open."""
        for name in (".idea/workspace.xml", "httpkt-dsl/target/classes/A.class", "httpkt-dsl/httpkt-dsl.iml"):
            (self.place / name).parent.mkdir(parents=True, exist_ok=True)
            (self.place / name).write_text("generated\n")

    def test_removal_keeps_a_worktree_that_holds_a_file_git_ignores(self):
        self.awaiting_final_approval()
        self.ignore(".env", "scratch/", ".idea/", "target/", "*.iml")
        self.editor_output()
        (self.place / ".env").write_text("SYNTHETIC=not-a-secret\n")
        (self.place / "scratch").mkdir()
        (self.place / "scratch/notes.txt").write_text("a note\n")
        self.assertEqual(self.local_changes(), sorted([legacy.PROD_PATH, legacy.TEST_PATH]), "Git lists none of it")
        code, output = self.cli("worktree", "F001", "--remove")
        self.assertEqual(code, 1)
        self.assertIn(f"Kept {self.place}.", output)
        self.assertIn("  .env\n  scratch/\n", output)
        self.assertNotIn(".idea", output)
        self.assertNotIn("target", output)
        self.assertEqual((self.place / ".env").read_text(), "SYNTHETIC=not-a-secret\n")
        self.assertEqual((self.place / "scratch/notes.txt").read_text(), "a note\n")
        self.assertEqual((self.place / legacy.PROD_PATH).read_text(), "implemented\n", "the view is left whole")

    def test_removal_takes_a_worktree_with_only_the_candidate_and_what_an_editor_generated(self):
        self.awaiting_final_approval()
        state = (self.root / ".ai-factory/local/F001/state.json").read_bytes()
        self.ignore(".idea/", "target/", "*.iml")
        self.editor_output()
        self.assertIn("F001 has no IDE worktree now.", self.ok("worktree", "F001", "--remove"))
        self.assertFalse(self.place.parent.exists())
        self.assertEqual(len(self.git("worktree", "list", cwd=self.root).splitlines()), 1)
        self.assertEqual((self.root / ".ai-factory/local/F001/state.json").read_bytes(), state)

    def test_a_name_an_editor_would_generate_is_only_trusted_when_git_ignores_it(self):
        self.awaiting_final_approval()
        self.editor_output()  # nothing is ignored here, so these are somebody's untracked files
        code, output = self.cli("worktree", "F001", "--remove")
        self.assertEqual(code, 1)
        self.assertIn("  .idea/workspace.xml", output)
        self.assertTrue((self.place / ".idea/workspace.xml").is_file())

    def test_only_the_folders_the_project_lists_count_as_build_output(self):
        # A folder with Maven's name is somebody's file in a project whose build folder is called something else.
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        directory = self.root / ".ai-factory/local/F001"
        worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {legacy.TEST_PATH: "a test\n"}, ["build"])
        self.ignore("target/", "build/")
        for name in ("httpkt-dsl/target/notes.txt", "build/lib/a.py"):
            (self.place / name).parent.mkdir(parents=True, exist_ok=True)
            (self.place / name).write_text("left here\n")
        (self.root / legacy.PROD_PATH).write_text("the owner went on working\n")
        kept = worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {}, ["build"])
        self.assertEqual((kept["outdated"], kept["created"]), (True, False), "the worktree is kept, not replaced")
        self.assertEqual([name for name in kept["foreign"] if "target" in name], ["httpkt-dsl/target/"])
        self.assertFalse([name for name in kept["foreign"] if name.startswith("build")], "its own build output is not")
        self.assertEqual((self.place / "httpkt-dsl/target/notes.txt").read_text(), "left here\n")

    def test_a_new_baseline_keeps_a_worktree_that_holds_a_file_git_ignores(self):
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        directory = self.root / ".ai-factory/local/F001"
        build = cfg["quality"]["build_directories"]
        worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {legacy.TEST_PATH: "a test\n"}, build)
        self.ignore(".env", ".idea/", "target/", "*.iml")
        self.editor_output()
        (self.place / ".env").write_text("SYNTHETIC=not-a-secret\n")
        (self.root / legacy.PROD_PATH).write_text("the owner went on working\n")
        kept = worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {}, build)
        self.assertEqual((kept["outdated"], kept["foreign"], kept["created"]), (True, [".env"], False))
        self.assertEqual((self.place / ".env").read_text(), "SYNTHETIC=not-a-secret\n")
        self.assertEqual(self.git("show", f"HEAD:{legacy.PROD_PATH}"), "dirty original\n", "still the old view")
        (self.place / ".env").unlink()
        again = worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {}, build)
        self.assertEqual((again["created"], again["outdated"], self.local_changes()), (True, False, []))
        self.assertFalse((self.place / ".idea").exists(), "replaced, editor output and all")
        self.assertEqual(self.git("show", f"HEAD:{legacy.PROD_PATH}"), "the owner went on working\n")

    def commit_there(self, *names):
        """The owner commits in the worktree, as an IDE's commit button would."""
        self.git("add", "--", *names)
        self.git("-c", "user.name=Owner", "-c", "user.email=owner@localhost", "commit", "--quiet", "-m", "mine")

    def test_staged_files_or_a_commit_there_are_never_called_exactly_the_candidate(self):
        self.awaiting_final_approval()
        base = self.git("rev-parse", "HEAD").strip()
        self.answer = False  # look at what the approval screen says, without approving
        exact = f"The IDE worktree shows exactly this candidate: {self.place}"
        self.assertIn(exact, self.cli("approve", "F001", screen=self.screen)[1])
        self.git("add", "--", legacy.PROD_PATH, legacy.TEST_PATH)
        staged = self.cli("approve", "F001", screen=self.screen)[1]
        self.assertNotIn(exact, staged)
        self.assertIn("The IDE worktree does not show this candidate: files are staged there", staged)
        self.commit_there(legacy.PROD_PATH, legacy.TEST_PATH)
        self.assertEqual(self.local_changes(), [], "to Git and an IDE the candidate is no longer a local change")
        committed = self.cli("approve", "F001", screen=self.screen)[1]
        self.assertNotIn(exact, committed)
        self.assertIn("The IDE worktree does not show this candidate: a commit was made there", committed)
        self.assertIn(f"git -C {self.place} reset {base[:10]}", committed, "the one command that puts it back")
        self.git("reset", "--quiet", base)
        self.assertIn(exact, self.cli("approve", "F001", screen=self.screen)[1])
        self.assertEqual(self.local_changes(), sorted([legacy.PROD_PATH, legacy.TEST_PATH]))
        self.assertNotIn("final", self.state()["approvals"])

    def test_a_worktree_with_a_commit_made_there_is_neither_written_nor_replaced(self):
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        directory = self.root / ".ai-factory/local/F001"
        worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {legacy.TEST_PATH: "a test\n"})
        (self.place / "mine.txt").write_text("my own work\n")
        self.commit_there("mine.txt")
        self.assertEqual(self.local_changes(), [legacy.TEST_PATH], "Git no longer lists the committed file")
        shown = worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {legacy.TEST_PATH: "another\n"})
        self.assertEqual((self.place / legacy.TEST_PATH).read_text(), "a test\n", "not written while it is displaced")
        self.assertIn("a commit was made there", shown["moved"])
        (self.root / legacy.PROD_PATH).write_text("the owner went on working\n")
        replaced = worktree.sync(self.root, directory, "F001", identity(self.root, cfg), {})
        self.assertEqual((self.place / "mine.txt").read_text(), "my own work\n", "a new baseline does not take it")
        self.assertEqual((replaced["created"], bool(replaced["moved"])), (False, True))

    def test_removal_keeps_a_worktree_with_a_commit_made_there(self):
        self.awaiting_final_approval()
        (self.place / "mine.txt").write_text("my own work\n")
        self.commit_there("mine.txt")
        code, _ = self.cli("worktree", "F001", "--remove")
        self.assertEqual(code, 1)
        self.assertEqual((self.place / "mine.txt").read_text(), "my own work\n")
        self.assertIn("IDE worktree · not removed: a commit was made there", self.err.getvalue())

    def with_a_worktree(self):
        self.refined()
        self.ok("approve", "F001", screen=self.screen)
        self.ok("run", "F001", "--non-interactive", screen=self.screen)
        self.assertTrue((self.place / ".git").exists())
        return self.root / ".ai-factory/local/F001" / worktree.RECORD

    def test_an_unreadable_record_never_stops_the_task_and_the_folder_is_left_alone(self):
        record = self.with_a_worktree()
        record.write_text(record.read_text()[:25])  # cut off, as an interrupted write would leave it
        cut = record.read_bytes()
        output = self.ok("run", "F001", screen=self.screen)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(self.gates.calls, ["red", "green"])
        self.assertEqual(output.count("IDE worktree · not updated:"), 1, "said once, not per stage")
        self.assertIn("is unreadable", output)
        self.assertTrue((self.place / ".git").exists())
        self.assertEqual(record.read_bytes(), cut, "left for the owner to look at")

    def test_removal_refuses_a_worktree_it_has_no_readable_record_of(self):
        record = self.with_a_worktree()
        record.write_text("{")
        code, _ = self.cli("worktree", "F001", "--remove")
        self.assertEqual(code, 1)
        self.assertIn("is unreadable", self.err.getvalue())
        self.assertTrue((self.place / ".git").exists())
        record.unlink()
        code, _ = self.cli("worktree", "F001", "--remove")
        self.assertEqual(code, 1, "no record at all is no licence to delete a folder either")
        self.assertIn("has no record of writing it", self.err.getvalue())
        self.assertTrue((self.place / ".git").exists())
        record.write_text("{")
        shutil.rmtree(self.place)  # the owner looked and deleted the folder by hand
        self.assertIn("IDE worktree, created now", self.ok("worktree", "F001", screen=self.screen))
        self.assertIn("fingerprint", json.loads(record.read_text()))

    def test_a_missing_record_never_stops_the_task(self):
        record = self.with_a_worktree()
        record.unlink()
        output = self.ok("run", "F001", screen=self.screen)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(output.count("IDE worktree · not updated:"), 1)
        self.assertIn("already exists and is not this task's worktree", output)
        self.assertTrue((self.place / ".git").exists())

    def test_nothing_writes_the_worktree_while_a_run_owns_the_task(self):
        self.awaiting_final_approval()
        with patch.object(worktree, "sync", wraps=worktree.sync) as sync, self.flow().state.lock():
            for arguments in (("worktree", "F001"), ("worktree", "F001", "--remove")):
                with self.assertRaisesRegex(Blocked, "Another controller owns this task"):
                    self.cli(*arguments, screen=self.screen)
            output = self.ok("diff", "F001", "--open", screen=self.screen)
            sync.assert_not_called()
        self.assertTrue((self.place / ".git").exists())
        self.assertIn("IDE worktree · left as it is: a run owns this task and keeps it up to date", output)
        self.assertIn("  before  .ai-factory/local/F001/review/before", output, "the copies still show the candidate")
        self.assertIn("Opened the task's worktree in IntelliJ IDEA:", self.ok("diff", "F001", "--open", screen=self.screen))

    def test_a_task_that_needs_a_new_baseline_gets_no_worktree_and_leaves_nothing_behind(self):
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        baseline = identity(self.root, cfg)
        (self.root / legacy.PROD_PATH).write_text("the owner went on working\n")
        with self.assertRaisesRegex(FactoryError, "changed after the baseline was approved"):
            worktree.sync(self.root, self.root / ".ai-factory/local/F001", "F001", baseline, {})
        self.assertFalse(self.place.parent.exists())
        self.assertEqual(len(self.git("worktree", "list", cwd=self.root).splitlines()), 1)

    def test_a_file_the_candidate_no_longer_changes_goes_back_to_the_baseline(self):
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        directory, baseline = self.root / ".ai-factory/local/F001", identity(self.root, cfg)
        added = "httpkt-dsl/src/test/kotlin/Added.kt"
        worktree.sync(self.root, directory, "F001", baseline, {legacy.PROD_PATH: "changed\n", added: "new\n"})
        self.assertEqual(self.local_changes(), sorted([legacy.PROD_PATH, added]))
        worktree.sync(self.root, directory, "F001", baseline, {})
        self.assertEqual(self.local_changes(), [])
        self.assertEqual((self.place / legacy.PROD_PATH).read_text(), "dirty original\n")

    def test_a_problem_with_the_worktree_never_stops_the_task(self):
        self.refined()
        with patch.object(worktree, "sync", side_effect=OSError("no space left")):
            output = self.ok("run", "F001", screen=self.screen)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(output.count("IDE worktree · not updated: no space left"), 1, "said once, not per stage")
        self.assertEqual(self.gates.calls, ["red", "green"])

    def test_an_unexpected_fault_in_the_worktree_code_never_stops_the_task_either(self):
        self.refined()
        with patch.object(worktree, "sync", side_effect=KeyError("written")):
            output = self.ok("run", "F001", screen=self.screen)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(output.count("IDE worktree · not updated: KeyError: 'written'"), 1)
        self.assertEqual(self.gates.calls, ["red", "green"])

    def test_the_owner_is_offered_the_worktree_in_the_editor_and_explicit_viewers_still_work(self):
        self.refined()
        self.look = "y\n"
        output = self.ok("run", "F001", screen=self.screen)
        self.assertEqual(self.state()["stage"], "COMPLETED")
        offers = [question for question in self.questions if question not in {"baseline", "plan", "final"}]
        self.assertEqual(len(offers), 3)
        self.assertIn("Open it in IntelliJ IDEA now?", offers[0])
        self.assertIn("Read the plan here before you decide?", offers[1])
        self.assertIn("Look at the candidate's changes in IntelliJ IDEA before you decide?", offers[2])
        self.assertEqual(self.tools.commands, [["/tools/idea", str(self.place)]] * 2)
        self.assertIn("Opened the task's worktree in IntelliJ IDEA:", output)
        self.assertFalse((self.root / ".ai-factory/local/F001/review").exists())
        self.assertIn("The IDE worktree is still there. Remove it with ./factory worktree F001 --remove", output)
        self.tools.commands.clear()
        self.ok("diff", "F001", "--viewer", "intellij", screen=self.screen)
        review = self.root / ".ai-factory/local/F001/review"
        self.assertEqual(self.tools.commands, [["/tools/idea", "diff", str(review / "before"), str(review / "after")]])
        shown = self.ok("worktree", "F001", "--open", screen=self.screen)
        self.assertIn(f"F001 · IDE worktree\n  {self.place}", shown)
        self.assertIn("Its local changes are the candidate: 2 file(s).", shown)
        self.assertEqual(self.tools.commands[-1], ["/tools/idea", str(self.place)])

    def test_the_setting_is_personal_and_touches_no_approval(self):
        self.assertEqual(settings({"worktree": "on"})[0]["worktree"], "on")
        self.assertEqual(settings({"worktree": True}), ({**settings()[0]}, ["display worktree must be one of: off, on"]))
        self.assertEqual(project_commands("intellij", self.place, Tools("idea").which), [["/tools/idea", str(self.place)]])
        self.assertEqual(project_commands("intellij", self.place, Tools().which, "darwin"),
                         [["open", "-na", "IntelliJ IDEA.app", "--args", str(self.place)]])
        self.assertEqual(project_commands("vscode", self.place, Tools("code").which), [["/tools/code", str(self.place)]])
        for missing in (("intellij", Tools().which, "linux"), ("vscode", Tools().which, "linux"),
                        ("terminal", Tools("idea").which, "linux")):
            self.assertEqual(project_commands(missing[0], self.place, *missing[1:]), [])
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(resilience.SESSION_MODE)
        self.refined()
        self.ok("approve", "F001")
        self.assertIn("worktree     off", self.ok("config"))
        self.assertIn("IDE worktree: on.", self.ok("config", "worktree", "on"))
        self.assertTrue(local.read_text().startswith(resilience.SESSION_MODE), "every existing line is kept")
        self.assertEqual(load_config(self.root / ".ai-factory/factory.toml")["display"]["worktree"], "on")
        self.assertIn("worktree     on", self.ok("config"))
        text = local.read_text()
        for wrong in (("worktree", "maybe"), ("worktree",), ("worktree", "on", "extra")):
            code, output = self.cli("config", *wrong)
            self.assertEqual((code, local.read_text()), (1, text), wrong)
            self.assertIn("Nothing was changed.", output)
        self.ok("config", "worktree", "off")
        self.assertEqual(local.read_text().count("worktree ="), 1, "changing the setting replaces its line")
        flow = self.flow()
        flow.prepare()
        self.assertTrue(flow.has_approval("baseline"), "a display setting never invalidates an approval")


class TimingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.task = {"id": "F001"}
        self.clock = 100.0
        self.wall = 1767225600.0  # 2026-01-01 00:00:00 UTC
        self.enterContext(patch("factory_engine.timing.monotonic", side_effect=lambda: self.clock))
        self.enterContext(patch("factory_engine.timing.wall_time", side_effect=lambda: self.wall))

    def state(self):
        return State(self.directory, self.task)

    def test_active_time_is_visible_during_work_and_carries_over_on_resume(self):
        state = self.state()
        with TaskTimer(state).work():
            self.clock += 10
            state.data["runs"] = [{"seconds": 8}, {"seconds": 9}]  # concurrent reviewers
            state.save()
            current = read_timing(self.state().data, None)
            self.assertEqual((current["activity"], current["active_seconds"], current["model_seconds"]),
                             ("working", 10, 17))
        self.clock += 30
        resumed = self.state()
        self.assertEqual(read_timing(resumed.data, None)["active_seconds"], 10)
        with TaskTimer(resumed).work():
            self.clock += 4
        self.assertEqual(read_timing(self.state().data, None)["active_seconds"], 14)

    def test_extra_call_prompt_suspends_the_active_clock(self):
        state = self.state()
        timer = TaskTimer(state)

        def confirm():
            self.clock += 120
            self.wall += 120
            current = read_timing(self.state().data, None)
            self.assertEqual((current["approval"], current["approval_wait_seconds"], current["active_seconds"]),
                             ("extra model calls", 120, 8))
            return True

        with timer.work():
            self.clock += 8
            self.assertTrue(timer.confirm_extra_calls(confirm))
            self.clock += 6
        current = read_timing(self.state().data, None)
        self.assertEqual((current["activity"], current["active_seconds"]), ("idle", 14))

    def test_approval_duration_is_available_for_old_state_without_inventing_active_time(self):
        data = self.state().data
        data["stage"] = "FINAL_APPROVAL_REQUIRED"
        data["events"] = [{"to": data["stage"], "at": "2026-01-01T00:00:00+00:00"}]
        self.wall += 90
        timing = read_timing(data, "final")
        self.assertEqual((timing["activity"], timing["approval_wait_seconds"]), ("waiting_for_approval", 90))
        self.assertIsNone(timing["active_seconds"])

    def test_stale_live_marker_does_not_keep_counting_after_a_dead_controller(self):
        data = self.state().data
        data["timing"] = {"active_seconds": 12, "active": {"since": self.clock, "pid": 123}}
        self.clock += 600
        with patch("factory_engine.timing.os.kill", side_effect=ProcessLookupError):
            timing = read_timing(data, None)
        self.assertEqual((timing["activity"], timing["active_seconds"]), ("idle", 12))

    def test_extra_call_waits_add_up_apart_from_active_time(self):
        state = self.state()
        timer = TaskTimer(state)

        def waiting(seconds, answer=True):
            def confirm():
                self.clock += seconds
                self.wall += seconds
                return answer
            return confirm

        with timer.work():
            self.clock += 5
            self.assertTrue(timer.confirm_extra_calls(waiting(120)))
            self.clock += 3
            self.assertFalse(timer.confirm_extra_calls(waiting(30, answer=False)))
        timing = self.state().data["timing"]
        self.assertEqual((timing["active_seconds"], timing["extra_call_wait_seconds"]), (8, 150))
        # The time after a no, until somebody runs the task again, lies between terminal sessions.
        self.wall += 3600
        with TaskTimer(self.state()).work():
            self.clock += 2
        self.assertEqual(self.state().data["timing"]["extra_call_wait_seconds"], 150)

    def test_a_timing_saved_before_waits_were_counted_never_claims_a_known_total(self):
        state = self.state()
        state.data["timing"] = {"active_seconds": 4.0}
        state.save()
        timer = TaskTimer(self.state())

        def confirm():
            self.wall += 60
            return True

        with timer.work():
            self.clock += 1
            timer.confirm_extra_calls(confirm)
        timing = self.state().data["timing"]
        self.assertEqual(timing["active_seconds"], 5)
        self.assertNotIn("extra_call_wait_seconds", timing, "an unknown earlier total stays unknown")


def run(stage, role, provider, seconds, usage=None, *, failed=False, engine=None, started="2026-01-01T00:00:00+00:00"):
    record = {"stage": stage, "role": role, "slot": role, "provider": provider, "requested_model": "m", "model": "m",
              "seconds": seconds, "usage": usage if usage is not None else {}, "started_at": started}
    if failed:
        record["failure"] = "boom"
    else:
        record["verdict"] = "APPROVED" if "review" in stage else "DELIVERED"
    if engine:
        record["engine"] = engine
    return record


CLAUDE_USAGE = {"input_tokens": 10, "cache_creation_input_tokens": 200, "cache_read_input_tokens": 3000,
                "output_tokens": 400, "output_tokens_details": {"thinking_tokens": 150}, "service_tier": "standard"}
GEMINI_USAGE = {"input_tokens": 5000, "output_tokens": 600, "thinking_tokens": 250, "cache_read_tokens": 7000,
                "total_tokens": 5600}
CODEX_USAGE = {"input_tokens": 900, "cached_input_tokens": 800, "output_tokens": 70, "reasoning_output_tokens": 30}
PRODUCTION, TEST, DOCUMENT = "m/src/main/kotlin/A.kt", "m/src/test/kotlin/ATest.kt", "README.md"


def file_diff(*paths):
    return "".join(f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n" for path in paths)


class BenchmarkTest(unittest.TestCase):
    """The measurements behind report --json: computed from saved state alone, never estimated."""

    def data(self, runs=(), **extra):
        return {"task_id": "T1", "pipeline": "fast", "stage": "COMPLETED", "baseline": {"commit": "c0ffee"},
                "runs": list(runs), "corrections": 0, "events": [], "approvals": {}, **extra}

    def measure(self, data, timing=None, found=None):
        return metrics.benchmark(data, timing or {"active_seconds": None, "approval_wait_seconds": None}, found,
                                 legacy.CFG["file_rules"])

    def test_parallel_reviews_add_up_as_model_work_while_active_time_counts_once(self):
        both = [run("review", "architect", "claude", 8.25), run("review", "tester", "gemini", 9.5)]
        result = self.measure(self.data(both), {"active_seconds": 10.0, "approval_wait_seconds": None})
        self.assertEqual((result["time"]["active_seconds"], result["time"]["model_seconds"]), (10.0, 17.75))
        self.assertEqual(result["calls"]["steps"], [
            {"stage": "review", "role": "architect", "calls": 1, "failed": 0, "seconds": 8.25},
            {"stage": "review", "role": "tester", "calls": 1, "failed": 0, "seconds": 9.5}])

    def test_failed_attempts_count_as_calls_and_reused_results_do_not(self):
        runs = [run("implement", "developer", "claude", 38.5, failed=True), run("implement", "developer", "claude", 39.25),
                run("correct", "developer", "claude", 16.0)]
        result = self.measure(self.data(runs, reused=["correct", "check:green"], corrections=1, red_corrections=2))
        self.assertEqual({key: result["calls"][key] for key in
                          ("total", "failed", "reused_results", "reused_checks", "corrections", "test_corrections")},
                         {"total": 3, "failed": 1, "reused_results": 1, "reused_checks": 1, "corrections": 1,
                          "test_corrections": 2})
        self.assertEqual(result["calls"]["steps"][0],
                         {"stage": "implement", "role": "developer", "calls": 2, "failed": 1, "seconds": 77.75})
        self.assertEqual(result["time"]["model_seconds"], 93.75)

    def test_tokens_are_read_per_provider_format_and_never_summed_across_kinds(self):
        runs = [run("plan", "planner", "claude", 1, CLAUDE_USAGE), run("review", "architect", "claude", 1, {}, failed=True),
                run("review", "tester", "gemini", 1, GEMINI_USAGE), run("tests", "test_writer", "codex", 1, CODEX_USAGE)]
        tokens = self.measure(self.data(runs))["tokens"]
        self.assertEqual(tokens["claude"], {"calls": 2, "calls_with_usage": 1, "input": 10, "output": 400,
                                            "thinking": 150, "cache_read": 3000, "cache_write": 200})
        self.assertEqual(tokens["gemini"], {"calls": 1, "calls_with_usage": 1, "input": 5000, "output": 600,
                                            "thinking": 250, "cache_read": 7000, "cache_write": None})
        self.assertEqual(tokens["codex"], {"calls": 1, "calls_with_usage": 1, "input": 900, "output": 70,
                                           "thinking": 30, "cache_read": 800, "cache_write": None})

    def test_a_reported_zero_is_zero_and_a_missing_field_is_unknown(self):
        runs = [run("plan", "planner", "claude", 1, {"input_tokens": 0, "output_tokens": 0, "usage_note": "x"}),
                run("tests", "test_writer", "gemini", 1, {"service_tier": "standard"})]
        tokens = self.measure(self.data(runs))["tokens"]
        self.assertEqual((tokens["claude"]["input"], tokens["claude"]["thinking"], tokens["claude"]["calls_with_usage"]),
                         (0, None, 1))
        self.assertEqual(tokens["gemini"], {"calls": 1, "calls_with_usage": 0, "input": None, "output": None,
                                            "thinking": None, "cache_read": None, "cache_write": None})

    def test_files_are_the_unique_files_of_the_final_candidate_by_kind(self):
        diff = file_diff(PRODUCTION, "m/src/main/kotlin/B.kt", TEST, DOCUMENT, "docs/notes.md", "pom.xml")
        result = self.measure(self.data(edits={PRODUCTION: "", "planned/but/unchanged.kt": ""}),
                              found={"verified": True, "diff": diff})
        self.assertEqual(result["files"], {
            "verified": True, "production": 2, "test": 1, "documentation": 2, "other": 1,
            "paths": {"production": [PRODUCTION, "m/src/main/kotlin/B.kt"], "test": [TEST],
                      "documentation": ["README.md", "docs/notes.md"], "other": ["pom.xml"]}})
        self.assertIsNone(self.measure(self.data())["files"], "no candidate yet")

    def test_old_state_keeps_unknown_measurements_unknown(self):
        data = self.data([run("plan", "planner", "claude", 2.0)])
        result = self.measure(data)
        self.assertEqual(result["time"], {"active_seconds": None, "model_seconds": 2.0, "approval_wait_seconds": None,
                                          "extra_call_wait_seconds": None})
        self.assertEqual(result["code"], {"task_base": "c0ffee", "policy": None, "engine": None,
                                          "runs_with_engine": 0})
        text = "\n".join(metrics.benchmark_lines(result))
        self.assertIn("not measured", text)
        self.assertIn("- Policy: not measured", text)
        self.assertNotIn("M0", text)

    def test_the_engine_is_named_only_by_runs_that_recorded_it(self):
        runs = [run("plan", "planner", "claude", 1, engine="aaa"), run("review", "tester", "gemini", 1),
                run("tests", "test_writer", "gemini", 1, engine="bbb")]
        data = self.data(runs, timing={"active_seconds": 3.0, "extra_call_wait_seconds": 0.0}, policy_hash="ab" * 32)
        result = self.measure(data, {"active_seconds": 3.0, "approval_wait_seconds": None})
        self.assertEqual(result["code"], {"task_base": "c0ffee", "policy": "ab" * 32, "engine": ["aaa", "bbb"],
                                          "runs_with_engine": 2})
        self.assertIn("- Policy: " + "ab" * 6, metrics.benchmark_lines(result))
        self.assertEqual(result["time"]["extra_call_wait_seconds"], 0.0, "a known zero stays zero")

    def test_measuring_is_stable_and_never_changes_the_state(self):
        runs = [run("plan", "planner", "claude", 1, CLAUDE_USAGE), run("review", "tester", "gemini", 2, GEMINI_USAGE)]
        data = self.data(runs, reused=["plan"], edits={PRODUCTION: "x"})
        before = json.dumps(data, sort_keys=True)
        found = {"verified": False, "diff": file_diff(PRODUCTION)}
        first, second = self.measure(data, found=found), self.measure(data, found=found)
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))
        self.assertEqual(json.dumps(data, sort_keys=True), before)


class StatusTest(Presentation):
    def test_live_status_reads_new_model_results_without_writing_state(self):
        self.refined()
        self.ok("approve", "F001")
        flow = self.flow()
        with flow.state.lock(), flow.timer.work():
            result = flow.state.directory / "finished-review" / "result.json"
            result.parent.mkdir()
            result.write_text(json.dumps({"stage": "review", "seconds": 7}))
            saved = flow.state.file.read_bytes()
            status = json.loads(self.ok("status", "F001", "--json"))["tasks"][0]
            self.assertEqual(status["timing"]["activity"], "working")
            self.assertEqual(status["model_calls"]["by_stage"]["review"], 1)
            self.assertEqual(status["next"]["commands"], ["./factory status F001"])
            self.assertEqual(flow.state.file.read_bytes(), saved)

    def test_status_reads_as_text_and_ends_with_the_exact_next_command(self):
        self.ok("new", "bug", "Keep path encoding stable")
        status = self.ok("status")
        for expected in ("F001 · Keep path encoding stable", "Registered, not refined yet", "standard · bug · P1",
                         "Next model  refiner: codex / gpt-6.2-sol", "Now         Refine",
                         "./factory setup\n", "./factory refine F001\n"):
            self.assertIn(expected, status + "\n")
        self.assertNotIn("--subscription-only", status, "setup saves the consent; Next no longer adds flags")
        self.assertIsNone(HASH.search(status))
        self.assertNotIn("\x1b", status)
        self.ok("refine", "F001")
        status = self.ok("status", "F001")
        self.assertIn("Specification refined, waiting for your approval", status)
        self.assertIn("Waiting for approval · scope", status)
        timing = json.loads(self.ok("status", "F001", "--json"))["tasks"][0]["timing"]
        self.assertEqual((timing["activity"], timing["approval"]), ("waiting_for_approval", "scope"))
        self.assertGreaterEqual(timing["active_seconds"], 0)
        self.assertIn("Approve     the scope is waiting for you", status)
        self.assertIn("./factory show F001\n", status)
        self.assertIn("./factory approve F001\n", status)
        self.assertIn("Model use   1 call so far (refine 1)", status)
        self.ok("approve", "F001")
        status = self.ok("status", "F001")
        self.assertIn("Specification approved, ready to plan", status)
        self.assertIn("Done        Refine, Scope approval", status)
        self.assertIn("First give this project your consent: ./factory setup.", status)
        self.assertIn("./factory run F001\n", status + "\n")
        self.assertNotIn("--authorize-claude", status)

    def test_setup_comes_first_until_every_consent_the_next_call_needs_is_saved(self):
        local = self.root / ".ai-factory/factory.local.toml"
        local.write_text("[factory]\nsubscription_confirmed = true\n" + resilience.SESSION_MODE)
        self.refined()
        self.ok("approve", "F001")
        status = self.ok("status", "F001")
        self.assertIn("./factory setup\n", status, "Claude reviews the plan and is not authorized yet")
        local.write_text("[factory]\nsubscription_confirmed = true\nclaude_authorized = true\n"
                         + resilience.SESSION_MODE)
        status = self.ok("status", "F001")
        self.assertNotIn("./factory setup", status)
        self.assertIn("./factory run F001\n", status + "\n")
        self.ok("run", "F001", "--provider", "claude", "--non-interactive")
        status = self.ok("status", "F001")
        self.assertIn("Plan reviewed, waiting for your approval", status)
        self.assertIn("./factory approve F001\n", status + "\n")
        self.assertNotIn("--authorize-claude", status)

    def test_a_new_task_is_followed_by_its_next_command(self):
        output = self.ok("new", "feature", "Support HTTP HEAD requests")
        self.assertIn("F001 · registered", output)
        self.assertIn("  ./factory setup\n  ./factory refine F001\n", output + "\n")

    def test_list_is_generated_from_the_tasks_with_open_work_first(self):
        self.assertIn("No tasks yet", self.ok("list"))
        self.completed()
        self.ok("new", "feature", "Support HTTP HEAD requests")
        lines = self.ok("list").splitlines()
        self.assertEqual(lines[0].split(), ["ID", "STATUS", "PRI", "KIND", "TITLE"])
        self.assertRegex(lines[1], r"^F002 +Registered, not refined yet +P2 +feature +Support HTTP HEAD requests$")
        self.assertRegex(lines[2], r"^F001 +Completed, .* +P1 +bug +Fix path encoding$")

    def test_a_stopped_run_ends_with_why_and_how_to_continue(self):
        self.session_mode()
        output = self.run_until_codex_quota()
        for expected in ("Blocked at: Implementation", "Stopped     developer: quota",
                         "nothing switches to paid usage",
                         "./factory setup\n", "./factory resume F001 --provider claude\n",
                         "./factory resume F001 --provider gemini\n"):
            self.assertIn(expected, output)
        self.assertNotIn("--provider codex", output)
        self.assertIn("./factory resume F001 --provider claude", self.ok("status", "F001"))

    def test_reused_results_are_counted_as_avoided_model_calls(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        calls = len(self.providers.seen)
        (self.root / ".ai-factory/policies/security.md").write_text("Changed policy.\n")
        self.ok("approve", "F001", "--baseline")
        output = self.ok("run", "F001", "--non-interactive")
        self.assertEqual(len(self.providers.seen), calls, "plan and both reviews come from the saved results")
        self.assertIn("3 avoided by reusing saved results", output)
        self.assertIn("reused saved result, no model call", output)

    def test_show_prints_the_specification_and_the_plan_on_request(self):
        self.refined()
        output = self.ok("show", "F001")
        self.assertIn("Scope       tests: " + legacy.TEST_PATH, output)
        self.assertIn("# F001 · canonical", output)
        self.assertIn("No plan yet.", self.ok("show", "F001", "--plan"))
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        self.assertIn("There is a plan: ./factory show F001 --plan", self.ok("show", "F001"))
        plan = self.ok("show", "F001", "--plan")
        self.assertIn("Synthetic report.", plan)
        self.assertNotIn("# F001 · canonical", plan)
        verbose = self.ok("show", "F001", "--verbose")
        self.assertRegex(verbose, r"Source +[0-9a-f]{40} / [0-9a-f]{64}")
        self.assertRegex(verbose, r"Evidence +\.ai-factory/local/F001\n")
        dry = self.ok("run", "F001", "--dry-run")
        self.assertIn("Dry run: no model was called", dry)

    def test_markdown_is_handed_to_glow_on_a_terminal(self):
        self.refined()
        tools = Tools("glow")
        self.ok("show", "F001", screen=tools.display(columns=100))
        self.assertEqual(tools.commands, [["/tools/glow", "--width", "100", "-"]])
        self.assertIn("# F001 · canonical", tools.input)


class CandidateTest(Presentation):
    def test_diff_shows_the_candidate_and_changes_nothing(self):
        self.completed()
        saved = (self.root / ".ai-factory/local/F001/candidate.diff").read_text()
        files, tree, production = self.task_files(), self.tree(), (self.root / legacy.PROD_PATH).read_text()
        stat = self.ok("diff", "F001", "--stat")
        self.assertIn("F001 · candidate, verified by the build checks", stat)
        self.assertIn("2 files, +4 -1", stat)
        self.assertRegex(stat, re.escape(legacy.PROD_PATH) + r" +\+1 -1")
        self.assertRegex(stat, re.escape(legacy.TEST_PATH) + r" +\+3 -0")
        self.assertEqual(self.ok("diff", "F001"), saved, "redirected output is exactly the patch")
        document = json.loads(self.ok("diff", "F001", "--json"))
        self.assertEqual(document["diff"], saved)
        self.assertTrue(document["verified"])
        self.assertEqual([(f["path"], f["added"], f["removed"]) for f in document["files"]],
                         [(legacy.PROD_PATH, 1, 1), (legacy.TEST_PATH, 3, 0)])
        self.assertEqual((self.task_files(), self.tree(), (self.root / legacy.PROD_PATH).read_text()),
                         (files, tree, production))

    def test_on_a_terminal_the_diff_goes_through_delta_with_a_file_overview(self):
        self.completed()
        tools = Tools("delta")
        output = self.ok("diff", "F001", "--side-by-side", screen=tools.display())
        self.assertEqual(tools.commands, [["/tools/delta", "--paging=never", "--side-by-side"]])
        self.assertEqual(tools.input, (self.root / ".ai-factory/local/F001/candidate.diff").read_text())
        self.assertIn("2 files, +4 -1", output)
        self.assertIn("Nothing was applied. Your working tree is unchanged.", output)

    def test_an_unfinished_candidate_is_shown_as_not_verified(self):
        self.session_mode()
        self.run_until_codex_quota()
        stat = self.ok("diff", "F001", "--stat")
        self.assertIn("in progress and not verified yet", stat)
        self.assertIn(legacy.TEST_PATH, stat)
        self.assertNotIn(legacy.PROD_PATH, stat)

    def test_no_candidate_yet_is_said_plainly(self):
        self.refined()
        self.assertEqual(self.ok("diff", "F001"), "F001 has no candidate changes yet.\n")
        self.assertEqual(json.loads(self.ok("diff", "F001", "--json"))["files"], [])

    def test_build_checks_read_as_one_line_each(self):
        gates = [{"gate": "DIFF-1", "passed": True}, {"gate": "DIFF-2", "passed": True},
                 {"gate": "MAVEN-JAVA-21", "passed": True, "tests": 147}, {"gate": "CONSUMERS", "passed": False}]
        self.assertEqual(views.gate_lines(gates),
                         ["whitespace passed (2 files)", "MAVEN-JAVA-21 passed (147 tests)", "CONSUMERS failed"])

    def test_line_counts_follow_the_hunks_not_the_look_of_a_line(self):
        patch_text = ("--- a/notes.md\n+++ b/notes.md\n@@ -1,3 +1,3 @@\n keep\n--- old rule\n+++ new rule\n keep\n"
                      "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+only line\n\\ No newline at end of file\n")
        self.assertEqual(views.changes(patch_text),
                         [{"path": "notes.md", "added": 1, "removed": 1, "new": False},
                          {"path": "new.txt", "added": 1, "removed": 0, "new": True}])

    def test_report_is_readable_and_keeps_the_identities_behind_verbose(self):
        self.completed()
        report = self.ok("report", "F001")
        for expected in ("# F001 · Fix path encoding", "## Candidate changes", "## Model calls",
                         "| RED | passed |", "## Approvals", "- final · ", "Saved as .ai-factory/local/F001/REPORT.md"):
            self.assertIn(expected, report)
        self.assertIsNone(HASH.search(report))
        verbose = self.ok("report", "F001", "--verbose")
        self.assertIn("## Technical details", verbose)
        self.assertIsNotNone(HASH.search(verbose))

    def test_report_measures_the_run_with_the_engine_that_made_its_calls(self):
        self.completed()
        state = self.state()
        first = json.loads(self.ok("report", "F001", "--json"))["benchmark"]
        self.assertEqual(json.loads(self.ok("report", "F001", "--json"))["benchmark"], first)
        self.assertEqual(first["calls"]["total"], len(state["runs"]))
        self.assertEqual(first["code"], {"task_base": state["baseline"]["commit"], "policy": state["policy_hash"],
                                         "engine": [metrics.engine_identity()],
                                         "runs_with_engine": len(state["runs"])})
        self.assertEqual({kind: first["files"][kind] for kind in ("production", "test", "documentation", "other")},
                         {"production": 1, "test": 1, "documentation": 0, "other": 0})
        self.assertTrue(first["files"]["verified"])
        self.assertIsInstance(first["time"]["active_seconds"], float)
        self.assertIsNotNone(first["time"]["extra_call_wait_seconds"], "a new task counts its waits from the start")
        self.assertEqual(sum(item["calls"] for item in first["tokens"].values()), len(state["runs"]))
        self.assertFalse(any(item["calls_with_usage"] for item in first["tokens"].values()),
                         "the fake agents report no usage")
        self.assertIn("## Measurements", self.ok("report", "F001"))


class CleanOutputTest(Presentation):
    def test_json_is_one_document_without_presentation_noise(self):
        self.completed()
        self.ok("new", "feature", "Support HTTP HEAD requests")
        tools = Tools("glow", "delta", "bat")
        for argv in (("list", "--json"), ("status", "--json"), ("status", "F001", "--json", "--verbose"),
                     ("show", "F001", "--json"), ("diff", "F001", "--json"), ("report", "F001", "--json")):
            with self.subTest(argv=argv):
                with patch("factory.Display", side_effect=lambda cfg, plain=False: Display(
                        cfg, plain=plain, env={}, which=tools.which, run=tools.run, tty=True)):
                    output = self.ok(*argv)
                document = json.loads(output)
                self.assertIsInstance(document, dict)
                self.assertNotIn("\x1b", output)
                self.assertNotIn("[FACTORY]", output)
                self.assertEqual(self.err.getvalue(), "")
        self.assertEqual(tools.commands, [], "--json never starts a presentation tool, even on a terminal")
        status = json.loads(self.ok("status", "F002", "--json"))["tasks"][0]
        self.assertEqual(status["next"]["commands"], ["./factory setup", "./factory refine F002"])
        self.assertEqual((status["now"], status["needs_approval"]), ("Refine", None))
        self.assertIn("source_fingerprint", status["technical"])

    def test_text_and_json_say_the_same_thing(self):
        self.refined()
        info = json.loads(self.ok("status", "F001", "--json"))["tasks"][0]
        text = self.ok("status", "F001")
        self.assertIn(info["status"], text)
        self.assertIn(info["next"]["text"], text)
        for command in info["next"]["commands"]:
            self.assertIn(command, text)

    def test_looking_never_changes_a_task(self):
        self.refined()
        self.ok("approve", "F001")
        self.ok("run", "F001", "--non-interactive")
        before = self.task_files()
        found = {"python": "3.12.0", "required": {"git": "/usr/bin/git"}, "providers": {}, "build": {"mvn": None, "java": {}},
                 "recommended": {"glow": None, "delta": None, "bat": None, "rg": None}, "install_hint": None,
                 "local_configuration": False, "pipelines": ["fast", "standard"], "subscription_confirmed": False,
                 "claude_authorized": False, "display_problems": [], "credential_names_excluded": []}
        with patch("factory.survey", return_value=found):
            for argv in (("list",), ("status",), ("status", "F001", "--verbose"), ("show", "F001"),
                         ("show", "F001", "--plan"), ("diff", "F001"), ("diff", "F001", "--stat"),
                         ("status", "--json"), ("run", "F001", "--dry-run"), ("backlog",)):
                self.cli(*argv)
            self.cli("doctor")
        self.assertEqual(self.task_files(), before)

    def test_presentation_modules_and_display_settings_are_outside_the_policy_hash(self):
        self.assertFalse({"display.py", "views.py", "onboarding.py"} & set(rules.GUARDED))
        self.refined()
        self.ok("approve", "F001")
        flow = self.flow()
        before = flow.policy_hash()
        flow.cfg["display"] = {"theme": "light", "width": 160, "markdown": "plain"}
        self.assertEqual(flow.policy_hash(), before)
        flow.prepare()
        self.assertTrue(flow.has_approval("baseline"))


def machine(providers=("codex", "claude", "gemini"), tools=("glow", "delta", "bat"), local=False):
    return {"python": "3.12.0", "required": {"git": "/usr/bin/git"},
            "providers": {name: ({"ok": True, "version": "1.0.0", "path": f"/bin/{name}"} if name in providers
                                 else {"ok": False, "detail": f"Executable not found: {name}"})
                          for name in ("codex", "claude", "gemini")},
            "build": {"mvn": "/bin/mvn", "java": {"21": "openjdk 21", "11": None}},
            "recommended": {**{name: (f"/bin/{name}" if name in tools else None) for name in ("glow", "delta", "bat")},
                            "rg": None},
            "install_hint": install_hint([n for n in ("glow", "delta", "bat") if n not in tools], Tools("brew").which),
            "local_configuration": local, "pipelines": ["fast", "standard"], "subscription_confirmed": False,
            "claude_authorized": False, "display_problems": [],
            "credential_names_excluded": []}


class OnboardingTest(Presentation):
    def setup_with(self, found, answers, *, brew=True):
        answers, said, ran = list(answers), [], []

        def ask(question):
            said.append(question)
            return answers.pop(0) if answers else ""  # an unanswered question is Enter

        def run(argv, **options):
            ran.append(argv)
            self.environments.append(options.get("env"))
            return subprocess.CompletedProcess(argv, self.login_code if argv[-1] in {"login", "--claudeai"} else 0)

        self.environments = getattr(self, "environments", [])
        self.login_code = getattr(self, "login_code", 0)
        with patch.object(onboarding, "survey", return_value=found):
            code = onboarding.setup(self.root, self.base.cfg, ask=ask if answers else None, run=run,
                                    which=Tools("brew").which if brew else Tools().which, out=said.append)
        return code, "\n".join(said), ran

    PERSONAL = ("# Personal factory settings for this machine. Gitignored.\n"
                "# Reviews on Codex while the Claude limit is low.  <- the owner's own note\n"
                "[factory]\ninteractive = true  # ask me\ncontext_budget_bytes = 30000\n\n"
                '[quality.jdk_homes]\n"21" = "/opt/jdk-21"\n\n'
                '[providers.gemini]\nexecutable = "agy"\n\n'
                '[roles.test_writer]\nmodel = "gemini-4-hydrogen-medium"\n\n'
                + resilience.SESSION_MODE + '\n[display]\ndiff_viewer = "intellij"\nworktree = "on"\n')

    def consents(self):
        return {name: load_config(self.root / ".ai-factory/factory.toml")["factory"].get(name, False)
                for name in onboarding.CONSENTS}

    def test_setup_adds_missing_consents_to_existing_settings_and_keeps_every_other_line(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(self.PERSONAL)
        local.chmod(0o640)
        _, said, _ = self.setup_with(machine(local=True), ["y", "y"])
        self.assertIn("subscription_confirmed: no · claude_authorized: no", said, "what is saved now is shown first")
        self.assertIn("Saving in .ai-factory/factory.local.toml: subscription_confirmed = true, "
                      "claude_authorized = true", said, "and what will be saved, before it is")
        self.assertEqual(self.consents(), {"subscription_confirmed": True, "claude_authorized": True})
        text = local.read_text()
        for line in self.PERSONAL.splitlines():
            self.assertIn(line, text.splitlines(), "every setting and comment is kept")
        self.assertEqual(len(text.splitlines()), len(self.PERSONAL.splitlines()) + 2, "only the two lines are added")
        self.assertEqual(local.stat().st_mode & 0o777, 0o640, "the file keeps its permissions")

    def test_enter_never_gives_a_consent_and_never_takes_one_back(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(self.PERSONAL)
        self.setup_with(machine(local=True), ["", ""])
        self.assertEqual(local.read_text(), self.PERSONAL)
        local.write_text(onboarding.with_consents(self.PERSONAL, dict.fromkeys(onboarding.CONSENTS, True)))
        before = local.read_text()
        _, said, _ = self.setup_with(machine(local=True), ["", ""])
        self.assertIn("Take back the confirmation", said)
        self.assertIn("Revoke Factory's permission to use your Claude subscription", said)
        self.assertEqual(local.read_text(), before)

    def test_setup_takes_back_a_consent_and_changes_only_that_line(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(onboarding.with_consents(self.PERSONAL, dict.fromkeys(onboarding.CONSENTS, True)))
        before = local.read_text()
        self.setup_with(machine(local=True), ["n", "y"])
        self.assertEqual(self.consents(), {"subscription_confirmed": True, "claude_authorized": False})
        self.assertEqual(local.read_text(), before.replace("claude_authorized = true", "claude_authorized = false"))

    def test_setup_run_again_with_the_same_answers_writes_nothing(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(self.PERSONAL)
        self.setup_with(machine(local=True), ["y", "y"])
        after, written = local.read_text(), local.stat().st_mtime_ns
        _, said, _ = self.setup_with(machine(local=True), ["n", "n"])  # no to taking either back
        self.assertIn("Consents unchanged. Nothing was written.", said)
        self.assertEqual((local.read_text(), local.stat().st_mtime_ns), (after, written))

    def test_a_failed_write_leaves_the_old_file_as_it_was(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(self.PERSONAL)
        with patch("factory_engine.core.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.setup_with(machine(local=True), ["y", "y"])
        self.assertEqual(local.read_text(), self.PERSONAL)
        self.assertEqual([path.name for path in local.parent.iterdir() if path.name.startswith(local.name)],
                         [local.name], "no temporary file is left behind")

    def test_settings_that_would_not_load_are_never_written(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(self.PERSONAL)
        with self.assertRaises(FactoryError):
            onboarding.save_local(self.root, self.PERSONAL,
                                  onboarding.with_setting(self.PERSONAL, "factory", "claude_authorized", 1))
        self.assertEqual(local.read_text(), self.PERSONAL)

    def test_a_file_changed_meanwhile_is_not_overwritten_with_what_was_read(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(self.PERSONAL)
        local.write_text(self.PERSONAL + "# changed in another terminal\n")
        with self.assertRaisesRegex(Blocked, "changed while this command ran"):
            onboarding.save_local(self.root, self.PERSONAL,
                                  onboarding.with_consents(self.PERSONAL, {"claude_authorized": True}))
        self.assertTrue(local.read_text().endswith("# changed in another terminal\n"))

    def test_a_symlinked_personal_file_is_never_followed(self):
        outside = Path(tempfile.mkdtemp()) / "elsewhere.toml"
        self.addCleanup(shutil.rmtree, outside.parent)
        outside.write_text(self.PERSONAL)
        (self.root / onboarding.LOCAL_FILE).symlink_to(outside)
        with self.assertRaises(FactoryError):
            onboarding.save_local(self.root, self.PERSONAL,
                                  onboarding.with_consents(self.PERSONAL, {"claude_authorized": True}))
        self.assertEqual(outside.read_text(), self.PERSONAL)

    def test_claude_is_asked_about_only_when_a_role_runs_on_it(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(onboarding.local_configuration(self.base.cfg, ["codex", "gemini"])[0])
        _, said, _ = self.setup_with(machine(local=True), ["y"])
        self.assertNotIn("Claude subscription", said)
        self.assertEqual(self.consents(), {"subscription_confirmed": True, "claude_authorized": False})

    def signed_out(self, *names, state="sign-in required"):
        found = machine(local=True)
        found["build"]["java"]["11"] = "openjdk 11"
        found.update(auth_checked=True, used=["claude", "codex", "gemini"])
        for name in ("codex", "claude", "gemini"):  # as survey(auth=True) finds them: every used CLI was asked
            found["providers"][name]["sign_in"] = (
                {"state": state, "detail": "not signed in"} if name in names
                else {"state": "model catalog available" if name == "gemini" else "signed in", "detail": "fake"})
        (self.root / onboarding.LOCAL_FILE).write_text(resilience.SESSION_MODE)
        return found

    def first_setup(self, installed, answers, states=None):
        """A first setup on a machine with these CLIs installed and signed in (or in `states`), no personal file yet."""
        found = machine(providers=installed)
        found["build"]["java"]["11"] = "openjdk 11"
        found.update(auth_checked=True, used=["claude", "codex", "gemini"])  # what the shared settings use
        signed = {"codex": "signed in", "claude": "signed in", "gemini": "model catalog available", **(states or {})}
        for name in installed:
            found["providers"][name]["sign_in"] = {"state": signed[name], "detail": "fake"}
        code, said, _ = self.setup_with(found, answers)
        return code, said, found

    def next_lines(self, said):
        return said.split("\nNext\n")[-1].splitlines()

    def test_a_first_setup_needs_only_the_providers_it_saved(self):
        start = ['  ./factory new "Describe your change" --auto']
        cases = (("only codex", ("codex",), ["codex", "y", "y", ""], ["codex"]),
                 ("only claude, both consents", ("claude",), ["claude", "y", "y", "y", ""], ["claude"]),
                 ("only gemini, a catalog", ("gemini",), ["gemini", "y", "y", ""], ["gemini"]),
                 ("codex and gemini", ("codex", "gemini"), ["codex,gemini", "y", "y", ""], ["codex", "gemini"]))
        for name, installed, answers, used in cases:
            with self.subTest(name):
                (self.root / onboarding.LOCAL_FILE).unlink(missing_ok=True)
                code, said, found = self.first_setup(installed, answers)
                self.assertIn("Wrote .ai-factory/factory.local.toml.", said)
                self.assertEqual((code, found["used"], found["problems"]), (0, used, []), said[-400:])
                self.assertEqual(self.next_lines(said), start)

    def test_a_proposal_that_is_not_written_changes_nothing_that_is_needed(self):
        code, said, found = self.first_setup(("codex",), ["codex", "y", "n", ""])
        self.assertIn("Nothing was written.", said)
        self.assertFalse((self.root / onboarding.LOCAL_FILE).exists())
        self.assertEqual((code, found["used"]), (1, ["claude", "codex", "gemini"]))
        self.assertIn("claude: not installed", found["problems"])
        self.assertEqual(self.next_lines(said), ["  ./factory setup"])

    def test_existing_personal_settings_decide_what_is_needed(self):
        local = self.root / onboarding.LOCAL_FILE
        text = onboarding.local_configuration(self.base.cfg, ["codex"])[0]
        local.write_text(onboarding.with_consents(text, {"subscription_confirmed": True}))
        before = local.read_text()
        found = machine(providers=("codex",), local=True)
        found["build"]["java"]["11"] = "openjdk 11"
        found.update(auth_checked=True, used=["claude", "codex", "gemini"])
        found["providers"]["codex"]["sign_in"] = {"state": "signed in", "detail": "fake"}
        code, said, _ = self.setup_with(found, ["n", ""])  # no to taking the confirmation back
        self.assertEqual((code, local.read_text(), found["used"]), (0, before, ["codex"]), said[-400:])

    def test_a_needed_provider_that_is_still_signed_out_keeps_setup_required(self):
        code, said, found = self.first_setup(("codex",), ["n", "codex", "y", "y", ""],
                                             states={"codex": "sign-in required"})
        self.assertEqual((code, found["problems"]), (1, ["codex: sign-in required"]))
        self.assertEqual(self.next_lines(said), ["  ./factory setup"])

    def test_a_provider_the_saved_settings_now_use_is_asked_before_it_counts(self):
        found = machine(providers=("codex", "gemini"))
        found["build"]["java"]["11"] = "openjdk 11"
        found.update(auth_checked=True, used=["codex"])  # gemini ran no role before, so nobody asked it
        found["providers"]["codex"]["sign_in"] = {"state": "signed in", "detail": "fake"}
        with patch.object(onboarding, "sign_in_status", return_value=("model catalog available", "fake")) as asked:
            code, said, _ = self.setup_with(found, ["gemini", "y", "y", ""])
        asked.assert_called_once_with("gemini", "/bin/gemini", self.root)
        self.assertEqual((code, found["used"]), (0, ["gemini"]), said[-400:])

    def test_setup_and_a_later_doctor_auth_agree_on_the_saved_settings(self):
        code, said, found = self.first_setup(("codex",), ["codex", "y", "y", ""])
        cfg = load_config(self.root / ".ai-factory/factory.toml")

        def capabilities(root, cfg, name):
            if name != "codex":
                raise FactoryError(f"Executable not found: {name}")
            return "/bin/codex", "1.0.0"

        with patch.object(onboarding, "capabilities", side_effect=capabilities), \
                patch.object(onboarding, "sign_in_status", return_value=("signed in", "fake")), \
                patch.object(onboarding, "java_runtimes",
                             side_effect=lambda root, required, homes: {v: ("/jdk", f"openjdk {v}") for v in required}):
            later = onboarding.survey(self.root, cfg, lambda name: f"/bin/{name}", auth=True)
        self.assertEqual((onboarding.ready(later), later["used"], later["problems"]),
                         (code == 0, found["used"], found["problems"]))

    def test_a_declined_sign_in_starts_nothing_and_setup_goes_on(self):
        _, said, ran = self.setup_with(self.signed_out("codex"), ["n", "", ""])
        self.assertIn("Sign in to Codex using your browser? [y/N]", said)
        self.assertIn("Codex stays signed out. Factory stops before any call to it until you sign in.", said)
        self.assertEqual(ran, [])
        self.assertIn("Consents unchanged.", said, "setup went on to the consents")

    def test_enter_at_the_sign_in_question_is_a_no(self):
        _, _, ran = self.setup_with(self.signed_out("claude"), ["", "", ""])
        self.assertEqual(ran, [])

    def test_an_interrupted_sign_in_ends_setup_and_writes_nothing(self):
        found = self.signed_out("codex")
        before = (self.root / onboarding.LOCAL_FILE).read_text()

        def interrupted(argv, **options):
            raise KeyboardInterrupt

        said = []
        with patch.object(onboarding, "survey", return_value=found):
            code = onboarding.setup(self.root, self.base.cfg, ask=lambda question: "y", run=interrupted,
                                    which=Tools("brew").which, out=said.append)
        self.assertEqual(code, 130)
        self.assertIn("Sign-in interrupted. Nothing was saved.", "\n".join(said))
        self.assertEqual((self.root / onboarding.LOCAL_FILE).read_text(), before)

    def test_a_yes_runs_the_official_sign_in_and_then_asks_the_cli_again(self):
        found = self.signed_out("codex", "claude")
        found["providers"]["claude"]["sign_in"]["state"] = "invalid sign-in mode"
        with patch.object(onboarding, "sign_in_status", return_value=("signed in", "ChatGPT")) as again:
            _, said, ran = self.setup_with(found, ["y", "y", "", "", ""])
        self.assertEqual(ran, [["/bin/codex", "-c", 'cli_auth_credentials_store="auto"', "login"],
                               ["/bin/claude", "auth", "login", "--claudeai"]])
        self.assertEqual([call.args[0] for call in again.call_args_list], ["codex", "claude"])
        self.assertIn("Codex: signed in (ChatGPT).", said)

    def test_gemini_gets_the_documented_sign_in_steps_and_no_command(self):
        _, said, ran = self.setup_with(self.signed_out("gemini"), ["", "", ""])
        self.assertIn("run `agy` in a terminal and sign in with Google OAuth", said)
        self.assertNotIn("Sign in to Gemini", said)
        self.assertEqual(ran, [])

    def test_setup_and_doctor_ask_only_status_commands_and_never_print_a_credential(self):
        asked = []

        def cli(argv, cwd):
            asked.append(argv[1:])
            if argv[-1] == "--version":
                return legacy.ProcessResult(argv, 0, 0, "9.9.9", "")
            if argv[-1] == "--help":
                return legacy.ProcessResult(argv, 0, 0, " ".join(sum(onboarding.EXPECTED_FLAGS.values(), [])), "")
            return legacy.ProcessResult(argv, 0, 0, "Logged in using an API key - sk-" + "b2" * 12, "")

        with patch("factory_engine.providers.shutil.which", side_effect=lambda name: f"/bin/{name}"), \
                patch("factory_engine.onboarding.metadata", side_effect=cli), \
                patch("factory_engine.providers.metadata", side_effect=cli), \
                patch("factory_engine.providers.run_streaming", side_effect=AssertionError("a model was called")):
            plain = onboarding.survey(self.root, self.base.cfg)
            found = onboarding.survey(self.root, self.base.cfg, auth=True)
        self.assertNotIn("sign_in", plain["providers"]["codex"], "not checked, so not reported")
        self.assertIn("sign-in not checked (./factory doctor --auth)", onboarding.doctor_text(self.root, plain))
        self.assertEqual(found["providers"]["codex"]["sign_in"], {"state": "invalid sign-in mode", "detail": "not ChatGPT"})
        text = onboarding.doctor_text(self.root, found) + json.dumps(found)
        self.assertNotIn("sk-", text)
        self.assertIn("codex    9.9.9 · /bin/codex · invalid sign-in mode (not ChatGPT)", text)
        self.assertNotIn("./factory new", text.split("Next\n")[1], "unclear and refused sign-ins are not ready")
        self.assertIn("claude   9.9.9 · /bin/claude · could not verify", text, "a status that is not JSON")
        allowed = {("--version",), ("--help",), ("login", "status"), ("auth", "status", "--json"), ("models",)}
        self.assertTrue(all(any(tuple(argv[-len(tail):]) == tail for tail in allowed) for argv in asked), asked)

    def test_a_browser_sign_in_gets_the_terminal_and_desktop_but_no_key_or_endpoint(self):
        made_up = {"OPENAI_API_KEY": "fake-openai", "ANTHROPIC_API_KEY": "fake-anthropic", "GEMINI_API_KEY": "fake",
                   "GOOGLE_API_KEY": "fake", "OPENAI_BASE_URL": "https://gateway.invalid",
                   "ANTHROPIC_BASE_URL": "https://gateway.invalid", "GOOGLE_GENAI_USE_VERTEXAI": "true",
                   "HOME": "/home/owner", "PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "LANG": "en_US.UTF-8",
                   "DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": "/run/user/1000",
                   "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus", "BROWSER": "firefox"}
        before = dict(os.environ)
        with patch.dict(os.environ, made_up, clear=True), \
                patch.object(onboarding, "sign_in_status", return_value=("signed in", "ChatGPT")):
            self.setup_with(self.signed_out("codex"), ["y", "", ""])
            self.assertEqual(dict(os.environ), made_up, "the factory's own environment is unchanged")
        self.assertEqual(dict(os.environ), before)
        env, = self.environments
        for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_BASE_URL",
                     "ANTHROPIC_BASE_URL", "GOOGLE_GENAI_USE_VERTEXAI"):
            self.assertNotIn(name, env)
        for name in ("HOME", "PATH", "TERM", "LANG", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
                     "DBUS_SESSION_BUS_ADDRESS", "BROWSER"):
            self.assertEqual(env[name], made_up[name])

    def test_a_failed_sign_in_is_reported_and_never_called_a_success(self):
        self.login_code = 1
        with patch.object(onboarding, "sign_in_status", return_value=("sign-in required", "not signed in")):
            _, said, ran = self.setup_with(self.signed_out("codex"), ["y", "", ""])
        self.assertEqual(len(ran), 1)
        self.assertIn("The Codex sign-in ended with exit code 1.", said)
        self.assertIn("Codex: sign-in required (not signed in).", said)
        self.assertNotIn("Codex: signed in", said)
        self.assertTrue(said.endswith("Next\n  ./factory setup"), said[-200:])

    def test_a_sign_in_that_cannot_start_is_reported(self):
        def missing(argv, **options):
            raise FileNotFoundError(argv[0])

        said = []
        with patch.object(onboarding, "survey", return_value=self.signed_out("codex")), \
                patch.object(onboarding, "sign_in_status", return_value=("sign-in required", "not signed in")):
            code = onboarding.setup(self.root, self.base.cfg, ask=lambda question: "y" if "Sign in" in question else "",
                                    run=missing, which=Tools().which, out=said.append)
        self.assertIn("Could not start the Codex sign-in.", "\n".join(said))
        self.assertEqual(code, 1)

    def test_setup_ends_with_the_next_step_the_saved_settings_allow(self):
        cases = (("consents declined", (), "", ["", ""], ["./factory setup"]),
                 ("ready", (), "", ["y", "y"], ['./factory new "Describe your change" --auto']),
                 ("a status unclear", ("codex",), "could not verify", ["y", "y"], ["./factory doctor --auth"]),
                 ("gemini signed out", ("gemini",), "sign-in required", ["y", "y"], ["agy", "./factory setup"]))
        for name, names, state, answers, expected in cases:
            with self.subTest(name):
                found = self.signed_out(*names, state=state)  # a fresh personal file without consents
                _, said, _ = self.setup_with(found, answers + [""])
                self.assertTrue(said.endswith("Next\n" + "\n".join("  " + line for line in expected)), said[-300:])
                self.assertEqual(said.count("Next"), 1, "one recommendation, at the end")

    def test_doctor_separates_required_from_recommended_and_names_the_install_command(self):
        text = onboarding.doctor_text(self.root, machine(providers=("claude",), tools=("glow",)))
        required, recommended = text.split("Recommended")
        self.assertIn("claude   1.0.0", required)
        self.assertIn("codex    MISSING", required)
        self.assertIn("java 11  MISSING", required)
        self.assertNotIn("delta", required)
        self.assertIn("delta    MISSING · diff rendering", recommended)
        self.assertIn("Install: brew install git-delta bat", recommended)
        self.assertIn("./factory setup", text)
        self.assertIn("\nReady.\n", text, "one provider and no display tools is a working setup")
        self.assertTrue(text.endswith("Next\n  ./factory setup"), "no subscription consent is saved yet")
        self.assertFalse(onboarding.healthy(machine(providers=())))
        self.assertIn("Not ready: install what is marked MISSING under AI providers (one is enough).\n",
                      onboarding.doctor_text(self.root, machine(providers=())), "only the section that lacks something")

    def test_doctor_json_is_the_same_survey(self):
        found = machine()
        with patch("factory.survey", return_value=found):
            self.assertEqual(json.loads(self.ok("doctor", "--json")), found)

    def test_without_a_terminal_setup_reports_and_changes_nothing(self):
        code, said, ran = self.setup_with(machine(providers=("claude",), tools=()), [])
        self.assertEqual(code, 0)
        self.assertIn("Run ./factory setup in a terminal", said)
        self.assertIn("brew install glow git-delta bat", said)
        self.assertEqual(ran, [])
        self.assertFalse((self.root / onboarding.LOCAL_FILE).exists())

    def test_a_single_provider_setup_is_written_only_after_a_yes_and_loads_cleanly(self):
        local = self.root / onboarding.LOCAL_FILE
        # Answers: providers (Enter: all signed-in ones), subscription use, Claude, write the file.
        _, said, _ = self.setup_with(machine(providers=("claude",)), ["", "y", "y", "n"])
        self.assertIn("Nothing was written.", said)
        self.assertFalse(local.exists())
        _, said, _ = self.setup_with(machine(providers=("claude",)), ["", "y", "y", "y"])
        self.assertIn("Review independence is reduced to separate sessions", said)
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        self.assertTrue(cfg["factory"]["subscription_confirmed"])
        self.assertTrue(cfg["factory"]["claude_authorized"])
        for name in cfg["pipelines"]:
            self.assertEqual(cfg["pipelines"][name]["independence"], "session")
            for role in cfg["roles"]:
                self.assertEqual(onboarding.profile(cfg, role)["provider"], "claude")
                self.assertTrue(onboarding.profile(cfg, role)["model"].startswith("claude-"))
        self.assertNotRegex(local.read_text(), r"(?i)token\s*=|key\s*=|/Users/|/home/")

    def test_roles_moved_to_one_provider_get_its_middle_model_and_a_stated_effort(self):
        # Moved roles used to land on the provider's heaviest model, and those whose old provider named no
        # effort ran at the adapter's silent high: nine of ten roles on the top model at high effort.
        self.setup_with(machine(providers=("claude",)), ["", "y", "y", "y"])
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        moved = {role: onboarding.profile(cfg, role) for role in
                 ("refiner", "planner", "orchestrator", "developer", "test_writer", "documentation", "tester")}
        middle = cfg["providers"]["claude"]["default_model"]
        self.assertNotEqual(middle, onboarding.profile(cfg, "code_reviewer")["model"], "the reviewers stay heavier")
        self.assertEqual({item["model"] for item in moved.values()}, {middle})
        self.assertEqual({role: item["effort"] for role, item in moved.items()},
                         {"refiner": "high", "planner": "high", "orchestrator": "high", "developer": "medium",
                          "test_writer": "medium", "documentation": "medium", "tester": "medium"})
        text = (self.root / onboarding.LOCAL_FILE).read_text()
        self.assertEqual(text.count('effort = "'), 7, "every moved role says its effort where the owner reads it")
        for role in ("architect", "security_reviewer", "code_reviewer"):
            self.assertEqual((onboarding.profile(cfg, role)["model"], onboarding.profile(cfg, role)["effort"]),
                             ("claude-fable-5-2", "high"), "the roles that stay are not touched")
        # A provider whose models carry their own level gets no effort line.
        text = onboarding.local_configuration(self.base.cfg, ["gemini"])[0]
        self.assertNotIn("\neffort = ", text)

    def test_subscription_use_is_never_confirmed_without_an_explicit_yes(self):
        _, said, _ = self.setup_with(machine(providers=("claude", "gemini")), ["claude, gemini", "", "", "y"])
        text = (self.root / onboarding.LOCAL_FILE).read_text()
        self.assertNotIn("subscription_confirmed", text)
        self.assertNotIn("claude_authorized", text)
        self.assertIn("add --subscription-only to each live command", said)
        saved = load_config(self.root / ".ai-factory/factory.toml")["factory"]
        self.assertFalse(saved.get("subscription_confirmed", False) or saved.get("claude_authorized", False))

    def test_setup_that_is_not_finished_says_why_after_its_last_question(self):
        # The owner declined the subscription question and pressed Enter at the review question. Setup then
        # ended with itself as the next step and no reason, which read as if Enter had been refused.
        _, said, _ = self.setup_with(machine(providers=("claude",)), ["claude", "n", "y", "y", ""])
        self.assertEqual(load_config(self.root / ".ai-factory/factory.toml")["display"]["diff_viewer"], "terminal")
        self.assertIn("Reviewing in the terminal.", said)
        reason = said.index("Setup is not finished: subscription use not confirmed.")
        self.assertLess(said.index("Where do you want to review a candidate's changes?"), reason)
        self.assertLess(reason, said.index("answer y to the subscription question, or add --subscription-only"))
        self.assertLess(reason, said.rindex("./factory setup"))
        # With every consent given, nothing is left to explain.
        _, said, _ = self.setup_with(machine(providers=("claude",)), ["y", "", ""])
        self.assertTrue(load_config(self.root / ".ai-factory/factory.toml")["factory"]["subscription_confirmed"])
        self.assertNotIn("Setup is not finished", said)
        self.assertIn('./factory new "Describe your change" --auto', said)

    def test_all_providers_and_no_confirmation_need_no_personal_file(self):
        _, said, _ = self.setup_with(machine(), ["", "n"])
        self.assertIn("No personal settings are needed", said)
        self.assertFalse((self.root / onboarding.LOCAL_FILE).exists())

    def test_existing_personal_settings_are_not_rewritten_when_no_consent_changes(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(resilience.SESSION_MODE)
        _, said, _ = self.setup_with(machine(providers=("claude",), local=True), ["n"])
        self.assertIn("Consents unchanged. Nothing was written.", said)
        self.assertEqual(local.read_text(), resilience.SESSION_MODE)

    def test_an_unknown_provider_answer_writes_nothing(self):
        code, said, _ = self.setup_with(machine(providers=("claude",)), ["codex"])
        self.assertEqual(code, 1)
        self.assertFalse((self.root / onboarding.LOCAL_FILE).exists())

    def test_setup_asks_where_to_review_and_adds_only_that_line_to_existing_settings(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(resilience.SESSION_MODE)
        # The first two answers are the consents (Enter keeps them as they are), the third the review place.
        _, said, _ = self.setup_with(machine(providers=("claude",), local=True), ["", "", ""])
        self.assertIn("Where do you want to review a candidate's changes? terminal, intellij, vscode, manual [terminal]",
                      said)
        self.assertEqual(local.read_text(), resilience.SESSION_MODE, "Enter keeps the terminal and writes nothing")
        _, said, _ = self.setup_with(machine(providers=("claude",), local=True), ["", "", "emacs"])
        self.assertIn("Kept the terminal.", said)
        self.assertEqual(local.read_text(), resilience.SESSION_MODE)
        _, said, _ = self.setup_with(machine(providers=("claude",), local=True), ["", "", "IntelliJ"])
        self.assertIn("Diff viewer: intellij · IntelliJ IDEA.", said)
        self.assertEqual(local.read_text(), resilience.SESSION_MODE + '\n[display]\ndiff_viewer = "intellij"\n')
        self.assertEqual(load_config(self.root / ".ai-factory/factory.toml")["display"]["diff_viewer"], "intellij")
        _, said, _ = self.setup_with(machine(providers=("claude",), local=True), ["", "", "vscode"])
        self.assertNotIn("Where do you want to review", said, "a choice already made is not asked for again")

    def test_display_tools_are_installed_only_after_a_yes(self):
        found = machine(tools=("glow",), local=True)
        (self.root / onboarding.LOCAL_FILE).write_text(resilience.SESSION_MODE)
        _, said, ran = self.setup_with(found, ["", "", "n"])
        self.assertEqual(ran, [])
        self.assertIn("brew install git-delta bat", said)
        _, said, ran = self.setup_with(found, ["", "", "y"])
        self.assertEqual(ran, [["brew", "install", "git-delta", "bat"]])
        _, said, ran = self.setup_with(found, ["", "", "y"], brew=False)
        self.assertEqual(ran, [], "without Homebrew the command is only shown")


if __name__ == "__main__":
    unittest.main()


def checked(states=None, *, subscription=True, claude=True, missing=()):
    """What doctor --auth found: every provider installed unless missing, each in the given sign-in state."""
    found = machine(providers=[name for name in ("codex", "claude", "gemini") if name not in missing])
    found["build"]["java"]["11"] = "openjdk 11"
    found.update(subscription_confirmed=subscription, claude_authorized=claude, auth_checked=True,
                 used=["claude", "codex", "gemini"])
    for name, state in {"codex": "signed in", "claude": "signed in", "gemini": "model catalog available",
                        **(states or {})}.items():
        if name not in missing:
            found["providers"][name]["sign_in"] = {"state": state, "detail": "fake"}
    return found


class DoctorAuthTest(Presentation):
    """doctor --auth is ready only when every provider a role uses is signed in and the consents are saved."""

    def doctor(self, found, *argv):
        with patch("factory.survey", side_effect=lambda root, cfg, auth=False: found):
            return self.cli("doctor", "--auth", *argv)

    def test_ready_when_every_used_provider_is_signed_in_and_both_consents_are_saved(self):
        code, output = self.doctor(checked())
        self.assertEqual(code, 0, output)
        self.assertIn("Status: READY", output)
        self.assertTrue(output.rstrip().endswith('./factory new "Describe your change" --auto'))

    def test_each_missing_piece_is_setup_required_with_exit_one(self):
        cases = {"a used provider signed out": (checked({"claude": "sign-in required"}), "claude: sign-in required"),
                 "Claude without its consent": (checked(claude=False), "Claude not authorized for this project"),
                 "no subscription consent": (checked(subscription=False), "subscription use not confirmed"),
                 "a used provider missing": (checked(missing=("codex",)), "codex: not installed"),
                 "a wrong sign-in mode": (checked({"codex": "invalid sign-in mode"}), "codex: invalid sign-in mode")}
        for name, (found, reason) in cases.items():
            with self.subTest(name):
                code, output = self.doctor(found)
                self.assertEqual(code, 1, output)
                self.assertIn("Status: SETUP REQUIRED", output)
                self.assertIn(reason, output)
                self.assertNotIn("\nReady.", output)
                self.assertTrue(output.rstrip().endswith("./factory setup"), output[-200:])

    def test_an_unknown_status_or_a_network_error_is_not_ready_and_says_check_again(self):
        code, output = self.doctor(checked({"claude": "could not verify"}))
        self.assertEqual(code, 1)
        self.assertIn("claude: could not verify", output)
        self.assertTrue(output.rstrip().endswith("./factory doctor --auth"))

    def test_a_missing_build_tool_is_installed_first_and_then_checked_again(self):
        for name, change in (("maven", lambda found: found["build"].update(mvn=None)),
                             ("jdk 11", lambda found: found["build"]["java"].update({"11": None}))):
            with self.subTest(name):
                found = checked()
                change(found)
                code, output = self.doctor(found)
                self.assertEqual(code, 1)
                self.assertTrue(output.rstrip().endswith(
                    "Next\n  Install what is marked MISSING, then: ./factory doctor --auth"), output[-200:])

    def test_a_provider_no_role_uses_does_not_matter(self):
        found = checked(missing=("gemini",))
        found["used"] = ["claude", "codex"]
        self.assertEqual(self.doctor(found)[0], 0)

    def test_a_gemini_catalog_counts_and_a_signed_out_gemini_needs_agy(self):
        self.assertEqual(self.doctor(checked({"gemini": "model catalog available"}))[0], 0)
        code, output = self.doctor(checked({"gemini": "sign-in required"}))
        self.assertEqual(code, 1)
        self.assertTrue(output.rstrip().endswith("Next\n  agy\n  ./factory setup"), output[-100:])

    def test_json_is_one_document_with_the_same_verdict(self):
        for found, code in ((checked(), 0), (checked({"claude": "sign-in required"}), 1)):
            with self.subTest(code=code):
                answer, output = self.doctor(found, "--json")
                document = json.loads(output)
                self.assertEqual(answer, code)
                self.assertEqual((document["ready"], bool(document["problems"])), (code == 0, code == 1))
                self.assertEqual(document["providers"]["codex"]["sign_in"], {"state": "signed in", "detail": "fake"})

    def test_plain_doctor_asks_no_cli_about_sign_ins_and_claims_none(self):
        with patch("factory_engine.onboarding.capabilities", side_effect=lambda root, cfg, name: (f"/bin/{name}", "9.9.9")), \
                patch("factory_engine.onboarding.sign_in_status", side_effect=AssertionError("asked a CLI")):
            code, output = self.cli("doctor")
        self.assertNotIn("Status: READY", output)
        self.assertIn("sign-in not checked (./factory doctor --auth)", output)
