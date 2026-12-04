"""Human-readable output: optional display tools, plain fallback, approval summaries, clean JSON, setup.

Synthetic repository, fake providers and gates, fake Glow, Delta, Bat and Homebrew: no model, no Maven,
no real presentation command and nothing installed.
"""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
import re
import subprocess
import unittest
from unittest.mock import patch

import test_factory as legacy
import test_resilience as resilience
import factory
from httpkt_factory import onboarding, rules, views
from httpkt_factory.core import Blocked, State, identity, load_config
from httpkt_factory.intake import load_tasks
from httpkt_factory.display import Display, find_tool, install_hint, settings
from httpkt_factory.workflow import Workflow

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
        screen = tools.display({"theme": "dark"}, env={"FACTORY_THEME": "light"})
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
                                   "theme": "auto", "width": "auto"})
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
                           "theme": "auto", "width": "auto"}, []))
        self.assertIn("display", legacy.CFG)


class Presentation(resilience.Fixture):
    """The real CLI with fake agents and gates, and an owner whose approval prompts are recorded."""

    def setUp(self):
        super().setUp()
        self.asked = []
        self.answer = True

    def cli(self, *argv, screen=None):
        self.providers.subscription = True
        build = lambda root, cfg, task, state, args: Workflow(root, cfg, task, state, self.providers, self.gates)

        def confirm(kind, binding, summary=None):
            self.asked.append((kind, binding, summary))
            return self.answer

        self.err = StringIO()
        out = StringIO()
        patches = [patch("factory.flow_for", side_effect=build), patch("factory.terminal_confirm", side_effect=confirm)]
        if screen:
            patches.append(patch("factory.Display", return_value=screen))
        with patches[0], patches[1], redirect_stdout(out), redirect_stderr(self.err):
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
        self.assertIn("Scope approval · F001 · Keep path encoding stable", scope)
        self.assertIn(f"Test files: {legacy.TEST_PATH}", scope)
        self.assertIn(f"Implementation files: {legacy.PROD_PATH}", scope)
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
        changed = {**binding, "risk": "security", "pipeline": "deep", "review_independence": "session",
                   "scope": {**binding["scope"], "implementation_files": ["httpkt-dsl/src/main/kotlin/Other.kt"]}}
        other = views.approval_summary(flow, kind, changed)
        self.assertIn("Implementation files: httpkt-dsl/src/main/kotlin/Other.kt", other)
        self.assertIn("Risk security · pipeline deep · reviews in separate sessions, not separate providers", other)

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
        self.assertIn("New baseline approval · F001 · Keep path encoding stable", summary)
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


class StatusTest(Presentation):
    def test_status_reads_as_text_and_ends_with_the_exact_next_command(self):
        self.ok("new", "bug", "Keep path encoding stable")
        status = self.ok("status")
        for expected in ("F001 · Keep path encoding stable", "Registered, not refined yet", "standard · bug · P1",
                         "Next model  refiner: codex / gpt-6.2-sol", "Now         Refine",
                         "./factory refine F001 --subscription-only"):
            self.assertIn(expected, status)
        self.assertNotIn("--authorize-claude", status, "refinement runs on Codex here")
        self.assertIsNone(HASH.search(status))
        self.assertNotIn("\x1b", status)
        self.ok("refine", "F001")
        status = self.ok("status", "F001")
        self.assertIn("Specification refined, waiting for your approval", status)
        self.assertIn("Approve     the scope is waiting for you", status)
        self.assertIn("./factory show F001\n", status)
        self.assertIn("./factory approve F001\n", status)
        self.assertIn("Model use   1 call so far (refine 1)", status)
        self.ok("approve", "F001")
        status = self.ok("status", "F001")
        self.assertIn("Specification approved, ready to plan", status)
        self.assertIn("Done        Refine, Scope approval", status)
        self.assertIn("./factory run F001 --subscription-only --authorize-claude", status,
                      "Claude reviews in the shared defaults, so the pasted command must authorize it")

    def test_confirmed_subscription_and_a_chosen_provider_shorten_the_command(self):
        (self.root / ".ai-factory/factory.local.toml").write_text(
            "[factory]\nsubscription_confirmed = true\n" + resilience.SESSION_MODE)
        self.refined()
        self.ok("approve", "F001")
        self.assertIn("./factory run F001 --authorize-claude\n", self.ok("status", "F001") + "\n")
        self.ok("run", "F001", "--provider", "claude", "--non-interactive")
        status = self.ok("status", "F001")
        self.assertIn("Plan reviewed, waiting for your approval", status)
        self.assertIn("./factory approve F001\n", status + "\n")
        self.assertNotIn("--authorize-claude", status)

    def test_a_new_task_is_followed_by_its_next_command(self):
        output = self.ok("new", "feature", "Support HTTP HEAD requests")
        self.assertIn("F001 · registered", output)
        self.assertIn("  ./factory refine F001 --subscription-only", output)

    def test_list_is_generated_from_the_tasks_with_open_work_first(self):
        self.assertIn("No tasks yet", self.ok("list"))
        self.completed()
        self.ok("new", "feature", "Support HTTP HEAD requests")
        lines = self.ok("list").splitlines()
        self.assertEqual(lines[0].split(), ["ID", "STATUS", "PRI", "KIND", "TITLE"])
        self.assertRegex(lines[1], r"^F002 +Registered, not refined yet +P2 +feature +Support HTTP HEAD requests$")
        self.assertRegex(lines[2], r"^F001 +Completed, .* +P1 +bug +Keep path encoding stable$")

    def test_a_stopped_run_ends_with_why_and_how_to_continue(self):
        self.session_mode()
        output = self.run_until_codex_quota()
        for expected in ("Blocked at: Implementation", "Stopped     developer: quota",
                         "nothing switches to paid usage",
                         "./factory resume F001 --provider claude --subscription-only",
                         "./factory resume F001 --provider gemini --subscription-only"):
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
        self.ok("show", "F001", screen=tools.display())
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
        for expected in ("# F001 · Keep path encoding stable", "## Candidate changes", "## Model calls",
                         "| RED | passed |", "## Approvals", "- final · ", "Saved as .ai-factory/local/F001/REPORT.md"):
            self.assertIn(expected, report)
        self.assertIsNone(HASH.search(report))
        verbose = self.ok("report", "F001", "--verbose")
        self.assertIn("## Technical details", verbose)
        self.assertIsNotNone(HASH.search(verbose))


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
        self.assertEqual(status["next"]["commands"], ["./factory refine F002 --subscription-only"])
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
                 "local_configuration": False, "subscription_confirmed": False, "display_problems": [],
                 "credential_names_excluded": []}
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
            "local_configuration": local, "subscription_confirmed": False, "display_problems": [],
            "credential_names_excluded": []}


class OnboardingTest(Presentation):
    def setup_with(self, found, answers, *, brew=True):
        answers, said, ran = list(answers), [], []

        def ask(question):
            said.append(question)
            return answers.pop(0)

        def run(argv):
            ran.append(argv)
            return subprocess.CompletedProcess(argv, 0)

        with patch.object(onboarding, "survey", return_value=found):
            code = onboarding.setup(self.root, self.base.cfg, ask=ask if answers else None, run=run,
                                    which=Tools("brew").which if brew else Tools().which, out=said.append)
        return code, "\n".join(said), ran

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
        self.assertTrue(text.rstrip().endswith("Ready."), "one provider and no display tools is a working setup")
        self.assertFalse(onboarding.healthy(machine(providers=())))
        self.assertIn("Not ready", onboarding.doctor_text(self.root, machine(providers=())))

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
        _, said, _ = self.setup_with(machine(providers=("claude",)), ["", "y", "n"])
        self.assertIn("Nothing was written.", said)
        self.assertFalse(local.exists())
        _, said, _ = self.setup_with(machine(providers=("claude",)), ["", "y", "y"])
        self.assertIn("Review independence is reduced to separate sessions", said)
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        self.assertTrue(cfg["factory"]["subscription_confirmed"])
        for name in cfg["pipelines"]:
            self.assertEqual(cfg["pipelines"][name]["independence"], "session")
            for role in cfg["roles"]:
                self.assertEqual(onboarding.profile(cfg, name, role)["provider"], "claude")
                self.assertTrue(onboarding.profile(cfg, name, role)["model"].startswith("claude-"))
        self.assertNotRegex(local.read_text(), r"(?i)token\s*=|key\s*=|/Users/|/home/")

    def test_subscription_use_is_never_confirmed_without_an_explicit_yes(self):
        _, said, _ = self.setup_with(machine(providers=("claude", "gemini")), ["claude, gemini", "", "y"])
        text = (self.root / onboarding.LOCAL_FILE).read_text()
        self.assertNotIn("subscription_confirmed", text)
        self.assertIn("add --subscription-only to each live command", said)
        self.assertFalse(load_config(self.root / ".ai-factory/factory.toml")["factory"].get("subscription_confirmed", False))

    def test_all_providers_and_no_confirmation_need_no_personal_file(self):
        _, said, _ = self.setup_with(machine(), ["", "n"])
        self.assertIn("No personal settings are needed", said)
        self.assertFalse((self.root / onboarding.LOCAL_FILE).exists())

    def test_existing_personal_settings_are_never_rewritten(self):
        local = self.root / onboarding.LOCAL_FILE
        local.write_text(resilience.SESSION_MODE)
        _, said, _ = self.setup_with(machine(providers=("claude",), local=True), ["n"])
        self.assertIn("exists and is left unchanged", said)
        self.assertEqual(local.read_text(), resilience.SESSION_MODE)

    def test_an_unknown_provider_answer_writes_nothing(self):
        code, said, _ = self.setup_with(machine(providers=("claude",)), ["codex"])
        self.assertEqual(code, 1)
        self.assertFalse((self.root / onboarding.LOCAL_FILE).exists())

    def test_display_tools_are_installed_only_after_a_yes(self):
        found = machine(tools=("glow",), local=True)
        _, said, ran = self.setup_with(found, ["n"])
        self.assertEqual(ran, [])
        self.assertIn("brew install git-delta bat", said)
        _, said, ran = self.setup_with(found, ["y"])
        self.assertEqual(ran, [["brew", "install", "git-delta", "bat"]])
        _, said, ran = self.setup_with(found, ["y"], brew=False)
        self.assertEqual(ran, [], "without Homebrew the command is only shown")


if __name__ == "__main__":
    unittest.main()
