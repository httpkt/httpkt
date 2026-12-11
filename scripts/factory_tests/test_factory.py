from contextlib import redirect_stdout
import copy
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Barrier, Event, Timer
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from init_support import PROJECT
from factory_engine import views
from factory_engine.core import Blocked, State, identity, load_config, profile, sha
from factory_engine.intake import HEADINGS, load_tasks, register
from factory_engine.providers import (CATALOG, INVALID_MODE, SIGN_IN_REQUIRED, SIGNED_IN, UNVERIFIED,
                                     SignInRequired, sign_in_status,
                                     AgentResult, AntigravityProvider, ClaudeProvider, CodexProvider,
                                     ProcessFailure, ProcessResult, Providers, SCHEMA, environment,
                                     failure_kind, redact, run_process)
from factory_engine.quality import Quality, expected_red, junit, passed
from factory_engine.workflow import LimitReached, Workflow, validate_result


CFG = load_config(PROJECT / ".ai-factory/factory.toml", include_local=False)
RED = CFG["quality"]["red"]  # what counts as an expected failure in this project
TEST_PATH = "shop-dsl/src/test/kotlin/T.kt"
PROD_PATH = "shop-dsl/src/main/kotlin/P.kt"
OLD_TEST = "class T {\n    companion object {\n    }\n}\n"
NEW_TEST = OLD_TEST.replace("    companion", '    @Test\n    fun redaction() = assertEquals("expected", value, "[case]")\n\n    companion')
BASE_ID = {"task_id": "F001", "stage": "review", "baseline_commit": "commit",
           "source_fingerprint": "fingerprint", "plan_hash": "plan", "diff_hash": None}


def expected_test(task_id="F001"):
    return NEW_TEST.replace("[case]", f"[{task_id} regression]")


def sample_result(binding, verdict="APPROVED", changes=None):
    return {**binding, "verdict": verdict, "report": "## Evidence\nSynthetic report.\n",
            "changes": changes or []}


class FakeProviders:
    def __init__(self):
        self.cancel = Event()
        self.calls = []
        self.barrier = None
        self.outcomes = {}
        self.write_snapshot = False
        self.observed_model = None

    def invoke(self, role, model, prompt, cwd, schema):
        binding = json.loads(re.search(r"Echo these exact JSON identity fields: (.+)", prompt).group(1))
        stage = binding["stage"]
        task_id = binding["task_id"]
        self.calls.append((stage, role, cwd))
        if self.barrier and stage in {"review", "rereview"}:
            self.barrier.wait(timeout=3)
        if self.write_snapshot:
            (cwd / "AGENTS.md").write_text("unexpected mutation")
        verdict = "APPROVED" if stage in {"review", "rereview", "final-review"} else "DELIVERED"
        changes = None
        extra = {}
        if stage == "refine":
            extra["report"] = "# " + task_id + " · canonical\n\n" + "\n".join(
                f"## {heading}\n\nRelevant evidence or explicit scope.\n" for heading in HEADINGS)
            extra["refinement"] = {
                "outcome": "ready", "risk": "normal", "pipeline": "standard", "verification": "red",
                "title": "Fix path encoding",
                "paths": [PROD_PATH, TEST_PATH], "test_files": [TEST_PATH],
                "implementation_files": [PROD_PATH], "findings": ["P.kt:1 existing behavior"],
                "red_suite": "pkg.T",
            }
        elif stage == "tests":
            assert (cwd / TEST_PATH).read_text() == OLD_TEST
            assert (cwd / PROD_PATH).read_text() == "dirty original\n"
            assertion = expected_test(task_id).split("    companion object {")[0].split("class T {\n")[1]
            changes = [{"path": TEST_PATH, "before": "    companion object {\n",
                        "after": assertion + "    companion object {\n"}]
        elif stage in {"implement", "correct"}:
            assert (cwd / TEST_PATH).read_text() == expected_test(task_id)
            changes = [{"path": PROD_PATH, "before": (cwd / PROD_PATH).read_text(), "after": stage + "\n"}]
        tag = (stage, role)
        status = self.outcomes.get(tag)
        if isinstance(status, Exception):
            raise status
        result = {**sample_result(binding, status or verdict, changes), **extra}
        if "test_changes_required" in json.loads(schema.read_text())["required"]:
            result["test_changes_required"] = False  # the answer a final review owes when the task has tests
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), result,
                           self.observed_model or model["model"], {}, "fake-session")


class FakeQuality:
    def __init__(self):
        self.red_pass = True
        self.green_queue = [True]
        self.green_missing = False
        self.calls = []

    def red(self, task, workspace, evidence):
        assert (workspace / TEST_PATH).read_text() == expected_test(task["id"])
        assert (workspace / PROD_PATH).read_text() == "dirty original\n"
        self.calls.append("red")
        return [{"gate": "RED", "passed": self.red_pass, "tests": 2}]

    def green(self, task, workspace, evidence, before, edited):
        assert (workspace / TEST_PATH).read_text() == expected_test(task["id"])
        assert (before / PROD_PATH).read_text() == "dirty original\n"
        self.calls.append("green")
        result = self.green_queue.pop(0) if self.green_queue else False
        gate = "MAVEN-JAVA-11" if self.green_missing else "GREEN"
        return [{"gate": gate, "passed": result, "missing": self.green_missing, "tests": 2}]


def answered(stdout="", stderr="", code=0):
    """A fake status or catalog command: what the official CLI would print. No CLI is run."""
    return ProcessResult(["fake"], code, 0.01, stdout, stderr)


CLAUDE_STATUS = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "max"}
FAKE_KEY = "sk-" + "a1" * 12


class SignInTest(unittest.TestCase):
    """Each CLI's own status, read without inference: signed in, sign-in required, wrong mode, or not known."""

    def status(self, adapter, result):
        with patch("factory_engine.providers.metadata", return_value=result) as metadata:
            found = adapter.sign_in("cli", ROOT)
        return found, metadata.call_args.args[0]

    def test_claude_with_a_first_party_subscription_is_signed_in(self):
        found, argv = self.status(ClaudeProvider(), answered(json.dumps(CLAUDE_STATUS)))
        self.assertEqual(found, (SIGNED_IN, "subscription max"))
        self.assertEqual(argv, ["cli", "--restricted", "auth", "status", "--json"])

    def test_claude_without_a_sign_in_needs_one_and_says_so_before_any_call(self):
        result = answered(json.dumps({"loggedIn": False}), code=1)
        self.assertEqual(self.status(ClaudeProvider(), result)[0], (SIGN_IN_REQUIRED, "not signed in"))
        with patch("factory_engine.providers.metadata", return_value=result):
            with self.assertRaises(SignInRequired) as raised:
                ClaudeProvider().check("claude", ROOT, {"model": "claude-fable-5-2"})
        self.assertEqual(raised.exception.provider, "claude")
        self.assertIn("Run ./factory setup", str(raised.exception))

    def test_claude_on_api_billing_or_an_unknown_plan_is_refused_not_offered_a_sign_in(self):
        for change in ({"authMethod": "api_key"}, {"apiProvider": "bedrock"}, {"subscriptionType": "free"},
                       {"subscriptionType": None}):
            with self.subTest(change=change):
                result = answered(json.dumps({**CLAUDE_STATUS, **change}))
                self.assertEqual(self.status(ClaudeProvider(), result)[0][0], INVALID_MODE)
                with patch("factory_engine.providers.metadata", return_value=result):
                    with self.assertRaisesRegex(Blocked, "first-party") as raised:
                        ClaudeProvider().check("claude", ROOT, {"model": "claude-fable-5-2"})
                self.assertNotIsInstance(raised.exception, SignInRequired)

    def test_an_unclear_claude_status_is_unverified_never_signed_out_or_in(self):
        cases = {"no loggedIn": answered("{}"), "string": answered('{"loggedIn": "false"}'),
                 "null": answered('{"loggedIn": null}'), "not JSON": answered("Signed in, probably"),
                 "a failing command": answered(json.dumps(CLAUDE_STATUS), code=1),
                 "network": answered("", "getaddrinfo ENOTFOUND api.anthropic.com", 1)}
        for name, result in cases.items():
            with self.subTest(name):
                state, detail = self.status(ClaudeProvider(), result)[0]
                self.assertEqual(state, UNVERIFIED)
                with patch("factory_engine.providers.metadata", return_value=result):
                    with self.assertRaisesRegex(Blocked, "Could not verify the Claude sign-in") as raised:
                        ClaudeProvider().check("claude", ROOT, {"model": "claude-fable-5-2"})
                self.assertNotIsInstance(raised.exception, SignInRequired)
        self.assertEqual(self.status(ClaudeProvider(), cases["network"])[0], (UNVERIFIED, "network error"))
        self.assertEqual(self.status(ClaudeProvider(), answered('{"loggedIn": false}', code=1))[0][0],
                         SIGN_IN_REQUIRED, "only an explicit false is a missing sign-in")

    def test_an_empty_or_unreadable_gemini_catalog_confirms_nothing(self):
        for output in ("", "No models.\n", "error: something odd\n"):
            with self.subTest(output=output):
                self.assertEqual(self.status(AntigravityProvider(), answered(output))[0][0], UNVERIFIED)

    def test_codex_with_chatgpt_is_signed_in_and_any_other_mode_is_refused(self):
        self.assertEqual(self.status(CodexProvider(), answered("Logged in using ChatGPT"))[0], (SIGNED_IN, "ChatGPT"))
        found, argv = self.status(CodexProvider(), answered(f"Logged in using an API key - {FAKE_KEY}"))
        self.assertEqual(found, (INVALID_MODE, "not ChatGPT"))
        self.assertEqual(argv[-2:], ["login", "status"])
        self.assertEqual(self.status(CodexProvider(), answered("", "Not logged in", 1))[0],
                         (SIGN_IN_REQUIRED, "not signed in"))

    def test_gemini_reports_a_catalog_not_a_confirmed_plan(self):
        found, argv = self.status(AntigravityProvider(), answered("  gemini-4-carbon-high  Gemini\n"))
        self.assertEqual(found, (CATALOG, "Google account"))
        self.assertNotEqual(CATALOG, SIGNED_IN, "a catalog shows access, not every term of the plan")
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual((settings["useG1Credits"], settings["modelProvider"], settings["gcp"]), (False, "", {}),
                         "the catalog check itself runs without API mode or Google AI credits")
        self.assertEqual(argv[-1], "models")

    def test_gemini_without_a_sign_in_or_without_a_catalog(self):
        signed_out = answered("", "Authentication required. Please log in.", 1)
        self.assertEqual(self.status(AntigravityProvider(), signed_out)[0], (SIGN_IN_REQUIRED, "not signed in"))
        broken = answered("", "internal error", 1)
        self.assertEqual(self.status(AntigravityProvider(), broken)[0], (UNVERIFIED, "unexpected answer"))
        with patch("factory_engine.providers.metadata", return_value=broken):
            with self.assertRaisesRegex(Blocked, "Could not verify the Gemini sign-in"):
                AntigravityProvider().check("agy", ROOT, {"model": "gemini-4-carbon-high"})

    def test_a_network_error_or_a_timeout_is_never_read_as_an_expired_sign_in(self):
        refused = answered("", "error sending request: connection refused", 1)
        self.assertEqual(self.status(CodexProvider(), refused)[0], (UNVERIFIED, "network error"))
        with patch("factory_engine.providers.metadata", return_value=refused):
            with self.assertRaisesRegex(Blocked, r"Could not verify the Codex sign-in \(network error\)") as raised:
                CodexProvider().check("codex", ROOT, {"model": "gpt-6.2-sol"})
        self.assertNotIsInstance(raised.exception, SignInRequired)
        with patch("factory_engine.providers.metadata", side_effect=ProcessFailure("timeout", "codex")):
            self.assertEqual(sign_in_status("codex", "codex", ROOT), (UNVERIFIED, "timed out"))
        with patch("factory_engine.providers.metadata", side_effect=Blocked("could not start executable")):
            self.assertEqual(sign_in_status("claude", "claude", ROOT), (UNVERIFIED, "could not start the CLI"))

    def test_a_missing_cli_or_model_and_an_exhausted_quota_stay_what_they_are(self):
        missing = copy.deepcopy(CFG)
        missing["providers"]["codex"]["executable"] = "codex-not-installed-here"
        with self.assertRaisesRegex(Blocked, "Executable not found"):
            Providers(missing, subscription=True).ready({"provider": "codex", "model": "gpt-6.2-sol"}, ROOT)
        with patch("factory_engine.providers.metadata", return_value=answered("Logged in using ChatGPT")), \
                patch.object(CodexProvider, "catalog", return_value={"gpt-6.2-sol": ["high"]}):
            with self.assertRaisesRegex(Blocked, "unavailable in catalog"):
                CodexProvider().check("codex", ROOT, {"model": "gpt-retired"})
        self.assertEqual(failure_kind("You've hit your usage limit"), "quota")

    def test_a_passed_check_serves_parallel_calls_of_one_command_and_is_never_stored(self):
        providers = Providers(CFG, subscription=True, claude=True)
        model = {"provider": "claude", "model": "claude-fable-5-2", "effort": "high"}
        with patch("factory_engine.providers.executable_for", return_value="claude"), \
                patch("factory_engine.providers.metadata", return_value=answered(json.dumps(CLAUDE_STATUS))) as status:
            providers.ready(model, ROOT)
            providers.ready(model, ROOT)
            self.assertEqual(status.call_count, 1)
            providers.checked[("claude", "claude-fable-5-2", "high")] = (time.monotonic() - 61, "old")
            providers.ready(model, ROOT)
            self.assertEqual(status.call_count, 2, "after a minute the CLI is asked again")
        self.assertEqual(Providers(CFG, subscription=True, claude=True).checked, {}, "a new command starts empty")


class ConfigAndAdaptersTest(unittest.TestCase):
    def test_toml_and_role_override(self):
        self.assertEqual(profile(CFG, "developer")["effort"], "medium")
        self.assertEqual(profile(CFG, "architect")["provider"], "claude")
        self.assertEqual(profile(CFG, "tester")["model"], "gemini-4-carbon-medium")

    def test_new_work_has_two_pipelines_and_a_role_has_one_model_in_both(self):
        self.assertEqual(sorted(CFG["pipelines"]), ["fast", "standard"])
        for name in CFG["pipelines"]:
            self.assertEqual(set(CFG["pipelines"][name]) - {"workflow", "independence", "plan"}, set(), name)

    def test_a_pipeline_cannot_carry_a_model_and_personal_settings_cannot_add_a_pipeline(self):
        original = (PROJECT / ".ai-factory/factory.toml").read_text()
        refused = [
            (original + '\n[pipelines.fast.overrides.developer]\neffort = "high"\n', "",
             "Unsupported pipeline setting in fast"),
            (original, '[pipelines.standard.overrides.developer]\nmodel = "gpt-6.2-sol"\n',
             "Invalid local pipeline override"),
            (original, '[pipelines.medium]\nindependence = "session"\n',
             r"\[pipelines\.medium\] in factory\.local\.toml is not one of this project's pipelines: fast, standard\."),
            (original.replace('default_pipeline = "standard"', 'default_pipeline = "security"'), "",
             "Unknown default pipeline"),
            (original + "\n[tasks]\n", "", r"Remove \[tasks\] from factory\.toml"),
        ]
        for shared, personal, message in refused:
            with self.subTest(message=message), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / "factory.toml").write_text(shared)
                (Path(folder) / "factory.local.toml").write_text(personal)
                with self.assertRaisesRegex(Blocked, message):
                    load_config(Path(folder) / "factory.toml")
        # Effort is the role's own setting: changed once, it holds in both pipelines.
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "factory.toml").write_text(original)
            (Path(folder) / "factory.local.toml").write_text('[roles.developer]\neffort = "high"\n')
            cfg = load_config(Path(folder) / "factory.toml")
            self.assertEqual(profile(cfg, "developer")["effort"], "high")

    def test_an_unknown_local_pipeline_or_role_is_named_with_the_ones_that_exist(self):
        # Regression: a typing error such as [roles.final_reviewer] was answered with "that role no longer
        # exists", as if the name had once been a role. A retired name and a mistyped one get the same help.
        original = (PROJECT / ".ai-factory/factory.toml").read_text()
        roles = ", ".join(sorted(CFG["roles"]))
        unknown = [
            ('[pipelines.security]\nindependence = "session"\n', "pipelines", "security", "fast, standard"),
            ('[pipelines.medium-implementation]\nindependence = "session"\n', "pipelines", "medium-implementation",
             "fast, standard"),
            ('[roles.release_manager]\nprovider = "claude"\nmodel = "claude-opus-5-5"\n', "roles", "release_manager",
             roles),
            ('[roles.final_reviewer]\nmodel = "claude-opus-5-5"\n', "roles", "final_reviewer", roles),
        ]
        self.assertIn("code_reviewer", roles)
        for personal, kind, name, known in unknown:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / "factory.toml").write_text(original)
                (Path(folder) / "factory.local.toml").write_text(personal)
                with self.assertRaises(Blocked) as caught:
                    load_config(Path(folder) / "factory.toml")
                self.assertEqual(str(caught.exception), f"[{kind}.{name}] in factory.local.toml is not one of this "
                                 f"project's {kind}: {known}. Rename it or remove it.")
                self.assertNotIn("no longer exists", str(caught.exception))

    def test_invalid_configuration(self):
        original = (PROJECT / ".ai-factory/factory.toml").read_text()
        for old, new in [("additional_api_budget = 0", "additional_api_budget = 1"),
                         ("max_correction_iterations = 2", "max_correction_iterations = -1"),
                         ('arguments = ["exec"]', 'arguments = ["exec", "--oss"]'),
                         ('permissions = "read-only"', 'permissions = "full"'),
                         ('workflow = "tdd"', 'workflow = "nonsense"')]:
            with self.subTest(old=old), tempfile.TemporaryDirectory() as folder:
                file = Path(folder) / "factory.toml"
                file.write_text(original.replace(old, new, 1))
                with self.assertRaises(Blocked):
                    load_config(file)

    def test_model_arguments_and_permissions(self):
        with tempfile.TemporaryDirectory() as folder:
            schema = Path(folder) / "schema.json"
            schema.write_text(json.dumps(SCHEMA))
            a = CodexProvider().command("codex", ["exec"], profile(CFG, "planner"), schema)
            b = ClaudeProvider().command("claude", ["-p"], profile(CFG, "architect"), schema)
            c = AntigravityProvider().command("agy", [], profile(CFG, "tester"), schema)
            for argv in (a, b, c):
                self.assertTrue(all(isinstance(arg, str) for arg in argv))
                self.assertFalse(any("skip-permission" in arg or "fallback-model" in arg for arg in argv))
                self.assertIn("--model", argv)
            self.assertIn('forced_login_method="chatgpt"', a)
            self.assertIn("--ignore-user-config", a)
            self.assertIn('model_reasoning_effort="high"', a)
            self.assertIn("--restricted", b)
            self.assertIn("Read,Grep,Glob", b)
            self.assertFalse(json.loads(c[c.index("--settings") + 1])["useG1Credits"])
            self.assertIn("--sandbox", c)
            self.assertNotIn("--effort", c)
            payload = json.loads(AntigravityProvider().prompt("under `$(echo foo)`"))
            self.assertEqual(payload["message"]["content"], "under `$(echo foo)`")

    def test_process_environment_excludes_paid_options(self):
        keys = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GEMINI_API_KEY",
                "GOOGLE_API_KEY", "OPENAI_BASE_URL", "CLAUDE_CODE_USE_VERTEX", "GOOGLE_APPLICATION_CREDENTIALS",
                "AGY_ADC_AUTH", "HTTP_PROXY", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "SSH_AUTH_SOCK", "MAVEN_ARGS")
        self.assertEqual(environment({**{key: "hidden" for key in keys}, "PATH": "/bin"}), {"PATH": "/bin"})

    def test_live_dispatch_requires_both_authorizations_for_claude(self):
        with self.assertRaisesRegex(Blocked, "subscription-only"):
            Providers(CFG).invoke("architect", {"provider": "claude"}, "", ROOT, ROOT / "schema.json")
        with self.assertRaisesRegex(Blocked, "authorize-claude"):
            Providers(CFG, subscription=True).invoke("architect", {"provider": "claude"}, "", ROOT, ROOT / "schema.json")

    def test_unavailable_models_and_invalid_login_fail_closed(self):
        result = ProcessResult([], 0, 0.01, "Logged in using ChatGPT", "")
        with patch("factory_engine.providers.metadata", return_value=result), \
                patch.object(CodexProvider, "catalog", return_value={}):
            with self.assertRaisesRegex(Blocked, "unavailable"):
                CodexProvider().check("codex", ROOT, {"model": "missing"})
        listed = ProcessResult([], 0, 0.01, "  gemini-other  Gemini Other\n", "")
        with patch.object(AntigravityProvider, "models", return_value=listed):
            with self.assertRaisesRegex(Blocked, "unavailable"):
                AntigravityProvider().check("agy", ROOT, {"model": "gemini-4-carbon-high"})
        result.stdout = '{"loggedIn":true,"authMethod":"api_key","apiProvider":"firstParty","subscriptionType":"team"}'
        with patch("factory_engine.providers.metadata", return_value=result):
            with self.assertRaisesRegex(Blocked, "first-party"):
                ClaudeProvider().check("claude", ROOT, {"model": "claude-fable-5-2"})

    def test_result_parsing(self):
        agent_data = sample_result(BASE_ID)
        codex_json = [
            {"type": "thread.started", "thread_id": "thread"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(agent_data)}},
            {"type": "turn.completed", "usage": {"input_tokens": 3}},
        ]
        claude_json = [{"type": "result", "is_error": False, "structured_output": agent_data,
                        "modelUsage": {"claude-fable-5-2": {}}, "session_id": "review"}]
        gemini_json = [{"event": "init", "init": {"model": "gemini-4-carbon-high"}},
                       {"event": "result", "status": "SUCCESS", "structured_output": agent_data}]
        for adapter, events, model in [(CodexProvider(), codex_json, "gpt-6.2-sol"),
                                       (ClaudeProvider(), claude_json, "claude-fable-5-2"),
                                       (AntigravityProvider(), gemini_json, "gemini-4-carbon-high")]:
            raw = "\n".join(map(json.dumps, events))
            self.assertEqual(adapter.parse(ProcessResult([], 0, 0, raw, ""), model).data, agent_data)
        self.assertIsNotNone(AntigravityProvider().parse(ProcessResult([], 0, 0, "", ""), "model").error)

    def test_failure_and_redaction(self):
        for message, wanted in (("Authentication required", "authentication"), ("Subscription quota reached", "quota"),
                                ("ERROR: unknown model", "model_unavailable"), ("permission denied", "permission")):
            self.assertEqual(failure_kind(message), wanted)
        self.assertNotIn("sk-" + "1" * 20, redact("key sk-" + "1" * 20))

    def test_cancel_and_timeout_subprocess(self):
        argv = [sys.executable, "-c", "import time; time.sleep(30)"]
        with self.assertRaisesRegex(ProcessFailure, "timeout"):
            run_process(argv, ROOT, label="fake-subprocess", timeout=0.2, progress=False)
        cancel = Event()
        timer = Timer(0.1, cancel.set)
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaisesRegex(ProcessFailure, "cancelled"):
                run_process(argv, ROOT, label="fake-subprocess", timeout=10, cancel=cancel, progress=False)
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 4)


class VerificationTest(unittest.TestCase):
    def test_valid_expected_red_from_surefire(self):
        task = {"red_suite": "pkg.T", "red_marker": "[F001 regression]"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "TEST-pkg.T.xml"
            path.write_text('<testsuite name="pkg.T" tests="2" failures="1" errors="0" skipped="0">'
                            '<testcase name="existing"/><testcase name="new"><failure '
                            'type="org.opentest4j.AssertionFailedError" message="[F001 regression] expected"/></testcase></testsuite>')
            counts, failures = junit([path])
        process = ProcessResult([], 1, 0, "There are test failures\nBUILD FAILURE", "")
        self.assertTrue(expected_red(process, counts, failures, task, RED))
        self.assertFalse(expected_red(ProcessResult([], 1, 0, "Compilation failure", ""), counts, failures, task, RED))
        self.assertFalse(expected_red(process, {**counts, "errors": 1}, failures, task, RED))
        self.assertFalse(expected_red(process, counts, [{**failures[0], "message": "unrelated"}], task, RED))
        self.assertFalse(expected_red(ProcessResult([], 0, 0, process.stdout, ""), counts, failures, task, RED))
        self.assertFalse(passed(ProcessResult([], 0, 0, "", ""), dict(tests=0, failures=0, errors=0, skipped=0)))

    def test_green_gate_packs_before_consumers_and_reports_missing_java(self):
        config = copy.deepcopy(CFG)
        quality = Quality(config)
        calls = []
        xml = '<testsuite name="T" tests="3" failures="0" errors="0" skipped="0"/>'

        def reports(path):
            path.mkdir(parents=True, exist_ok=True)
            (path / "TEST-T.xml").write_text(xml)

        def fake_process(argv, cwd, evidence, name, runtime=None, uses=()):
            calls.append(name)
            message = ""
            if name == "MAVEN-JAVA-21":
                for module in config["quality"]["modules"]:
                    reports(cwd / module / "target/surefire-reports")
            if name == "CONSUMERS":
                for mode in ("kotlin19", "kotlin21", "legacy-abi"):
                    reports(cwd / "target/consumer-tests" / mode / "surefire-reports")
                message = "Kotlin 1.9.25 rejected the published 1.1.0 Kotlin metadata as expected."
            return ProcessResult(argv, 0, 0, message, ""), {"gate": name, "exit_code": 0}

        with tempfile.TemporaryDirectory() as folder, \
                patch("factory_engine.quality.java_runtimes", return_value={21: (Path("/fake"), "JDK21")}), \
                patch.object(quality, "process", side_effect=fake_process):
            path = Path(folder)
            findings = quality.green({"production_changed": True}, path / "candidate", path / "evidence",
                                     path / "before", {PROD_PATH: "edited"})
        self.assertEqual(calls, ["DIFF-1", "MAVEN-JAVA-21", "CONSUMERS"])
        self.assertEqual([(gate["gate"], gate["passed"]) for gate in findings],
                         [("DIFF-1", True), ("MAVEN-JAVA-21", True), ("CONSUMERS", True), ("MAVEN-JAVA-11", False)])
        self.assertEqual(findings[2]["reports"]["legacy-abi"]["tests"], 3)

    def test_green_gate_records_which_tests_failed(self):
        # Live regression: F002's developer was told "148 tests, 1 failure" and had to find the test by reading.
        config = copy.deepcopy(CFG)
        quality = Quality(config)
        failed = ('<testsuite name="pkg.T" tests="2" failures="1" errors="0" skipped="0"><testcase name="kept"/>'
                  '<testcase name="redaction"><failure type="org.opentest4j.AssertionFailedError" '
                  'message="expected: &lt;a&gt; but was: &lt;b&gt;">trace</failure></testcase></testsuite>')
        passed = '<testsuite name="pkg.U" tests="1" failures="0" errors="0" skipped="0"/>'

        def fake_process(argv, cwd, evidence, name, runtime=None, uses=()):
            if name == "MAVEN-JAVA-21":
                for module, xml in zip(config["quality"]["modules"], (failed, passed)):
                    path = cwd / module / "target/surefire-reports"
                    path.mkdir(parents=True, exist_ok=True)
                    (path / "TEST-suite.xml").write_text(xml)
            return ProcessResult(argv, int(name == "MAVEN-JAVA-21"), 0, "", ""), {"gate": name, "exit_code": 0}

        with tempfile.TemporaryDirectory() as folder, \
                patch("factory_engine.quality.java_runtimes", return_value={21: (Path("/fake"), "JDK21")}), \
                patch.object(quality, "process", side_effect=fake_process):
            path = Path(folder)
            findings = quality.green({"production_changed": False, "test_files": [TEST_PATH]}, path / "candidate",
                                     path / "evidence", path / "before", {PROD_PATH: "edited"})
        maven = next(gate for gate in findings if gate["gate"] == "MAVEN-JAVA-21")
        self.assertFalse(maven["passed"])
        self.assertEqual(maven["failure_details"], [{"suite": "pkg.T", "test": "redaction", "kind": "failure",
                                                     "type": "org.opentest4j.AssertionFailedError",
                                                     "message": "expected: <a> but was: <b>"}])

    def test_real_git_whitespace_check_is_read_only(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "old").write_text("unchanged\n")
            (path / "good").write_text("change\n")
            (path / "bad").write_text("change \n")
            quality = Quality(CFG)
            arguments = ["git", "diff", "--check", "--no-index", "--no-ext-diff", "--", "old"]
            clean, _ = quality.process([*arguments, "good"], path, path / "evidence", "good")
            bad, _ = quality.process([*arguments, "bad"], path, path / "evidence", "bad")
            self.assertIn(clean.code, [0, 1])
            self.assertFalse(clean.stdout or clean.stderr)
            self.assertIn("trailing whitespace", bad.stdout)
            self.assertEqual((path / "old").read_text(), "unchanged\n")

    def test_invalid_verdict_missing_report_stale_hash_and_reviewer_changes(self):
        for mapping in (None, {}, sample_result(BASE_ID, "LGTM"), sample_result({**BASE_ID, "plan_hash": "old"}),
                        sample_result({**BASE_ID, "diff_hash": "old"}),
                        sample_result(BASE_ID, changes=[{"path": PROD_PATH, "content": "bad"}])):
            with self.subTest(mapping=mapping), self.assertRaises(Blocked):
                validate_result(mapping, BASE_ID, "rereview", ())


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        for path in (PROD_PATH, TEST_PATH):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / PROD_PATH).write_text("committed\n")
        (self.root / TEST_PATH).write_text(OLD_TEST)
        (self.root / "AGENTS.md").write_text("fixture\n")
        self.git("init", "--quiet")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
        (self.root / PROD_PATH).write_text("dirty original\n")
        (self.root / "consumer-tests/src").mkdir(parents=True)
        (self.root / "consumer-tests/src/fixture.kt").write_text("untracked original\n")
        # Only the public factory files, so the suite behaves the same in a clean checkout.
        shutil.copytree(PROJECT / ".ai-factory", self.root / ".ai-factory",
                        ignore=shutil.ignore_patterns("local", "runs", "factory.local.toml"))
        self.providers = FakeProviders()
        self.quality = FakeQuality()
        self.cfg = copy.deepcopy(CFG)
        self.state_path = self.root / ".ai-factory/local/F001"
        self._flow = None

    @property
    def flow(self):
        if self._flow is None:
            self._flow = self.load()
        return self._flow

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root)

    def load(self):
        if "F001" not in self.cfg["tasks"]:
            key, created = register(self.root, self.cfg, "Keep path encoding stable", "bug", "P1", [])
            self.assertEqual((key, created), ("F001", True))
            load_tasks(self.root, self.cfg)
        task = self.cfg["tasks"]["F001"]
        state = State(self.state_path, task)
        return Workflow(self.root, self.cfg, task, state, self.providers, self.quality)

    def confirm(self, kind, binding):
        return True

    def refined(self):
        self.flow.refine()
        self.assertEqual(self.flow.data["stage"], "REFINED")

    def reviewed(self):
        self.refined()
        self.flow.approve("baseline", self.confirm)
        self.flow.advance()
        self.assertEqual(self.flow.data["stage"], "PLAN_APPROVAL_REQUIRED")

    def test_a_model_call_is_recorded_before_it_starts_so_a_killed_run_still_counts(self):
        # Regression: the call was recorded only after it returned, so a process killed while the model worked
        # left a used call that --max-calls never counted.
        during = {}
        accept = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            during.update(json.loads((cwd.parent / "result.json").read_text()), counted=self.flow.calls_made())
            return accept(role, model, prompt, cwd, schema)

        self.providers.invoke = invoke
        self.refined()
        self.assertEqual((during["unfinished"], during["failure_kind"], during["counted"]), (True, "interrupted", 1))
        self.flow.collect_runs()
        (finished,) = self.flow.data["runs"]
        self.assertFalse({"unfinished", "failure", "failure_kind"} & set(finished), "a call that returned is not one")

        # What a kill during the next call leaves behind: the record written before it started, nothing else.
        left = self.state_path / "plan-planner-killed"
        left.mkdir()
        record = {key: value for key, value in during.items() if key != "counted"}
        (left / "result.json").write_text(json.dumps({**record, "stage": "plan", "slot": "planner"}))
        self.assertEqual(self.flow.calls_made(), 2)
        self.flow.approve("baseline", self.confirm)
        self.flow.call_limit = 2
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(LimitReached):
            self.flow.advance()
        self.assertIn("1 earlier model call was interrupted before its result was saved", output.getvalue())
        self.assertEqual([stage for stage, _, _ in self.providers.calls], ["refine"], "no call past the limit")
        self.flow.collect_runs()
        self.assertEqual({run["stage"]: run.get("failure_kind") for run in self.flow.data["runs"]},
                         {"refine": None, "plan": "interrupted"}, "the report shows it as a call without a result")
        # Status and report read a record that has no seconds, model or verdict.
        info = views.status(self.flow)
        self.assertEqual(info["model_calls"]["total"], 2)
        views.status_text(info, views.technical(self.flow))
        report = views.report_markdown(self.flow, info)
        self.assertRegex(report, r"\| plan \| .* \| 0 \| interrupted \|")
        steps = {step["stage"]: step for step in views.measurements(self.flow, info)["calls"]["steps"]}
        self.assertEqual((steps["plan"]["calls"], steps["plan"]["failed"], steps["refine"]["failed"]), (1, 1, 0),
                         "a call without a result is counted, and not as a success")

    def test_complete_parallel_tdd_preserves_source_and_requires_final_approval(self):
        before = identity(self.root, self.cfg)
        self.providers.barrier = Barrier(2)
        self.reviewed()
        roles = [(role, cwd) for stage, role, cwd in self.providers.calls if stage == "review"]
        self.assertEqual({r[0] for r in roles}, {"tester", "architect"})
        self.assertNotEqual(roles[0][1], roles[1][1])
        self.assertFalse(self.flow.approve("plan", lambda *_: False))
        self.assertEqual(self.quality.calls, [])
        self.flow.approve("plan", self.confirm)
        self.flow.advance()
        self.assertEqual(self.flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        self.assertEqual(self.quality.calls, ["red", "green"])
        self.assertEqual(self.flow.data["approvals"]["plan"]["binding"]["plan_hash"],
                         self.flow.data["plan"]["sha256"])
        self.flow.approve("final", self.confirm)
        self.assertEqual(self.flow.data["stage"], "COMPLETED")
        self.assertEqual(identity(self.root, self.cfg), before)
        self.assertEqual((self.root / TEST_PATH).read_text(), OLD_TEST)
        self.assertEqual((self.root / PROD_PATH).read_text(), "dirty original\n")
        self.assertIn("consumer-tests/src/fixture.kt", self.flow.data["baseline"]["untracked"])
        self.assertIn("+implement", (self.state_path / "candidate.diff").read_text())

    def test_requires_approval_and_valid_state_transition(self):
        self.flow.prepare()
        with self.assertRaises(Blocked):
            self.flow.approve("plan", self.confirm)
        with self.assertRaisesRegex(Blocked, "Invalid transition"):
            self.flow.state.move("IMPLEMENTATION", "skip approvals")
        with self.assertRaisesRegex(Blocked, "Run refine before planning"):
            self.flow.advance()
        self.assertEqual(self.providers.calls, [])
        self.refined()
        with self.assertRaisesRegex(Blocked, "Approve the baseline"):
            self.flow.advance()

    def test_failed_red_does_not_invoke_implementation(self):
        self.reviewed()
        self.flow.approve("plan", self.confirm)
        self.quality.red_pass = False
        with self.assertRaisesRegex(Blocked, "RED"):
            self.flow.advance()
        self.assertEqual(self.flow.data["stage"], "RED_VERIFICATION")
        self.assertFalse(any(stage == "implement" for stage, _, _ in self.providers.calls))

    def test_bounded_corrections(self):
        self.reviewed()
        self.flow.approve("plan", self.confirm)
        old_invoke = self.providers.invoke
        corrections = 0

        def different_correction(role, model, prompt, cwd, schema):
            nonlocal corrections
            result = old_invoke(role, model, prompt, cwd, schema)
            if result.data["stage"] == "correct":
                corrections += 1
                result.data["changes"] = [{"path": PROD_PATH, "before": (cwd / PROD_PATH).read_text(),
                                           "after": f"correct-{corrections}\n"}]
            return result

        self.providers.invoke = different_correction
        self.quality.green_queue = [False, False, False]
        with self.assertRaisesRegex(Blocked, "Correction limit"):
            self.flow.advance()
        self.assertEqual(corrections, 2)
        self.assertEqual(self.flow.data["edits"][TEST_PATH], expected_test("F001"))

    def test_final_review_requires_correction_and_retest(self):
        self.reviewed()
        self.flow.approve("plan", self.confirm)
        self.quality.green_queue = [True, True]
        original = self.providers.invoke

        def request_correction_once(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "final-review" and self.flow.data["corrections"] == 0:
                result.data["verdict"] = "CHANGES_REQUIRED"
            return result

        self.providers.invoke = request_correction_once
        self.flow.advance()
        self.assertEqual(self.quality.calls, ["red", "green", "green"])
        self.assertEqual(self.flow.data["stage"], "FINAL_APPROVAL_REQUIRED")

    def test_missing_runtime_blocks_without_ai_corrections(self):
        self.reviewed()
        self.flow.approve("plan", self.confirm)
        self.quality.green_queue = [False]
        self.quality.green_missing = True
        with self.assertRaisesRegex(Blocked, "runtime"):
            self.flow.advance()
        self.assertEqual(self.flow.data["corrections"], 0)

    def test_changed_source_invalidates_review_and_approvals(self):
        self.reviewed()
        self.flow.approve("plan", self.confirm)
        (self.root / "consumer-tests/src/fixture.kt").write_text("new untracked contents")
        with self.assertRaisesRegex(Blocked, "drifted"):
            self.flow.prepare()
        self.assertEqual(self.flow.data["approvals"], {})
        self.assertEqual(self.flow.data["reviews"], {})
        self.assertEqual(self.flow.data["stage"], "BLOCKED")
        self.assertTrue(self.flow.approve("baseline", self.confirm))
        self.assertEqual(self.flow.data["stage"], "REFINED")
        self.assertTrue(self.flow.has_approval("baseline"))

    def test_tampered_plan_and_final_diff_block_approval(self):
        self.reviewed()
        plan = self.state_path / self.flow.data["plan"]["path"]
        text = plan.read_text()
        plan.write_text("tampered")
        with self.assertRaisesRegex(Blocked, "Stale"):
            self.flow.prepare(write=False)
        plan.write_text(text)
        self.flow.approve("plan", self.confirm)
        self.flow.advance()
        (self.state_path / "candidate.diff").write_text("altered export")
        with self.assertRaisesRegex(Blocked, "Stale"):
            self.flow.approve("final", self.confirm)

    def test_snapshot_modification_detected_and_original_untouched(self):
        self.refined()
        self.flow.approve("baseline", self.confirm)
        self.providers.write_snapshot = True
        with self.assertRaisesRegex(Blocked, "Agent wrote"):
            self.flow.advance()
        self.assertEqual((self.root / "AGENTS.md").read_text(), "fixture\n")

    def test_model_mismatch_stops_without_fallback(self):
        self.refined()
        self.flow.approve("baseline", self.confirm)
        calls_before = len(self.providers.calls)
        self.providers.observed_model = "unapproved-alternative"
        with self.assertRaisesRegex(Blocked, "different model"):
            self.flow.advance()
        self.assertEqual(len(self.providers.calls), calls_before + 1)

    def test_resume_keeps_successful_independent_review(self):
        self.cfg["factory"]["parallel_reviews"] = False
        self.refined()
        self.flow.approve("baseline", self.confirm)
        self.providers.outcomes[("review", "tester")] = ProcessFailure("quota", "fake")
        with self.assertRaisesRegex(ProcessFailure, "quota"):
            self.flow.advance()
        self.flow.state.move("BLOCKED", "quota")
        resumed = self.load()
        resumed.state.move(resumed.data["resume_stage"], "resume")
        del self.providers.outcomes[("review", "tester")]
        resumed.advance()
        self.assertEqual(resumed.data["stage"], "PLAN_APPROVAL_REQUIRED")
        self.assertEqual(sum((stage, role) == ("review", "architect")
                             for stage, role, _ in self.providers.calls), 1)

    def test_lock_excludes_other_controller(self):
        self.flow.prepare()
        with self.flow.state.lock():
            with self.assertRaisesRegex(Blocked, "Another controller"):
                with self.load().state.lock():
                    self.fail("double writer")

    def test_preserves_existing_tests_and_rejects_writer_scope(self):
        self.reviewed()
        self.flow.approve("plan", self.confirm)
        broken = {"changes": [{"path": TEST_PATH, "content": expected_test("F001").replace("class T", "class Changed")}]}
        with self.assertRaisesRegex(Blocked, "only add lines"):
            self.flow.apply(broken, tests=True)
        from_test = sample_result({**BASE_ID, "stage": "tests"}, "DELIVERED",
                                  [{"path": PROD_PATH, "content": "bad"}])
        with self.assertRaisesRegex(Blocked, "scope"):
            validate_result(from_test, {**BASE_ID, "stage": "tests"}, "tests", [TEST_PATH])


if __name__ == "__main__":
    unittest.main()
