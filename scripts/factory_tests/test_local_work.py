"""Building, running tests, reading their results and detecting a failure are local work: no model call.

The real build checks run here against a fake process runner, so no Maven starts either. What is proved is
which programs the checks would start, and that a failed build is found and bounded without a model.
"""
from contextlib import redirect_stdout
import copy
from io import StringIO
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import test_factory as legacy
import test_presentation as presentation
import factory
from factory_engine import views
from factory_engine.core import Blocked
from factory_engine.providers import ProcessResult, Providers
from factory_engine.quality import Quality
from factory_engine.workflow import Workflow

PASSED = '<testsuite name="pkg.T" tests="2" failures="0" errors="0" skipped="0"/>'
FAILED = ('<testsuite name="pkg.T" tests="2" failures="1" errors="0" skipped="0"><testcase name="kept"/>'
          '<testcase name="redaction"><failure type="org.opentest4j.AssertionFailedError" '
          'message="[F001 regression] expected: &lt;a&gt; but was: &lt;b&gt;">trace</failure></testcase></testsuite>')
REACTOR = legacy.CFG["quality"]["checks"][0]["argv"]  # the build every Java version runs
REJECTION = "Kotlin 1.9.25 rejected the published 1.1.0 Kotlin metadata as expected."


class Checks(unittest.TestCase):
    """quality.Quality as it runs in a task, with only the process runner replaced."""

    def setUp(self):
        self.cfg = copy.deepcopy(legacy.CFG)
        self.started = []
        self.during = lambda argv, cwd, options: None  # what a test lets a started program do
        self.cache = None
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        (self.work / "candidate").mkdir()

    def checks(self, action, xml, code):
        """Run red or green with every Maven run ending in this Surefire report and exit code."""
        def run(argv, cwd, **options):
            self.started.append(list(argv))
            if "-version" not in argv:
                self.during(argv, Path(cwd), options)
            if argv[0] == "mvn" and "-version" not in argv:
                for module in self.cfg["quality"].get("modules", []):
                    reports = Path(cwd) / module / "target/surefire-reports"
                    reports.mkdir(parents=True, exist_ok=True)
                    (reports / "TEST-suite.xml").write_text(xml)
                output = "BUILD FAILURE\nThere are test failures" if code else "BUILD SUCCESS"
                return ProcessResult(argv, code, 1.0, output, "")
            if argv[0].endswith("test-consumers.sh"):
                for mode in ("kotlin19", "kotlin21", "legacy-abi"):
                    reports = Path(cwd) / "target/consumer-tests" / mode / "surefire-reports"
                    reports.mkdir(parents=True, exist_ok=True)
                    (reports / "TEST-suite.xml").write_text(PASSED)
                return ProcessResult(argv, 0, 1.0, REJECTION, "")
            return ProcessResult(argv, 0, 0.0, "Apache Maven 3.9.11" if argv[0] == "mvn" else "", "")

        runtimes = {21: (Path("/fake/21"), "JDK 21"), 11: (Path("/fake/11"), "JDK 11")}
        with patch("factory_engine.quality.run_process", side_effect=run), \
                patch("factory_engine.quality.java_runtimes", return_value=runtimes), \
                patch.object(Providers, "invoke", side_effect=AssertionError("a build check called a model")) as model, \
                redirect_stdout(StringIO()):
            records = action(Quality(self.cfg, self.cache) if self.cache else Quality(self.cfg))
        self.assertEqual(model.call_count, 0)
        return records

    def assert_only_local_tools(self):
        agents = {provider["executable"] for provider in self.cfg["providers"].values()}
        programs = {Path(argv[0]).name for argv in self.started}
        self.assertTrue(programs)
        self.assertLessEqual(programs, {"mvn", "git", "test-consumers.sh"}, "Maven, Git and the consumer script only")
        self.assertFalse(programs & agents)

    def green(self, quality):
        # The failing test is the task's own, so the source without the change is not built: BaselineTest.
        return quality.green({"production_changed": True, "test_files": [legacy.TEST_PATH]}, self.work / "candidate",
                             self.work / "evidence",
                             self.work / "before", {legacy.PROD_PATH: "edited"})

    def red(self, quality):
        task = {"test_files": ["httpkt-dsl/src/test/kotlin/pkg/T.kt"], "red_suite": "pkg.T",
                "red_marker": "[F001 regression]"}
        return quality.red(task, self.work / "candidate", self.work / "evidence")


class BuildChecksTest(Checks):
    def test_a_passing_build_is_run_and_read_without_a_model(self):
        records = self.checks(self.green, PASSED, 0)
        self.assert_only_local_tools()
        self.assertEqual([(r["gate"], r["passed"]) for r in records],
                         [("DIFF-1", True), ("MAVEN-JAVA-21", True), ("CONSUMERS", True), ("MAVEN-JAVA-11", True)])

    def test_a_failed_build_is_detected_and_its_failing_test_named_without_a_model(self):
        records = self.checks(self.green, FAILED, 1)
        self.assert_only_local_tools()
        maven = next(r for r in records if r["gate"] == "MAVEN-JAVA-21")
        self.assertFalse(maven["passed"])
        self.assertEqual((maven["failures"], maven["failure_details"][0]["test"]), (2, "redaction"))
        consumers = next(r for r in records if r["gate"] == "CONSUMERS")
        self.assertEqual((consumers["passed"], consumers["reason"]), (False, "MAVEN-JAVA-21 did not pass"),
                         "not run, and said so")
        self.assertNotIn("missing", consumers, "nothing is missing: the script is there and was not started")

    def test_a_failed_build_is_not_repeated_on_the_next_java_version(self):
        # The candidate goes back as it is, so the second build could only cost time.
        records = self.checks(self.green, FAILED, 1)
        builds = [argv for argv in self.started if argv == REACTOR]
        self.assertEqual(len(builds), 1, "Java 11 did not build after Java 21 failed")
        later = next(r for r in records if r["gate"] == "MAVEN-JAVA-11")
        self.assertEqual((later["passed"], later["reason"]), (False, "MAVEN-JAVA-21 failed first"))
        self.assertNotIn("missing", later, "its Java runtime is installed: the task must not stop as if it were not")
        self.assertNotIn("exit_code", later)
        self.assertEqual([r["gate"] for r in records], ["DIFF-1", "MAVEN-JAVA-21", "MAVEN-JAVA-11", "CONSUMERS"])
        self.assertEqual(views.gate_lines(records), ["whitespace passed (1 files)", "MAVEN-JAVA-21 failed (4 tests)",
                                                     "MAVEN-JAVA-11 not run", "CONSUMERS not run"],
                         "what never started is not shown as failed")

    def test_a_correction_is_told_which_checks_failed_and_which_never_ran(self):
        evidence = Workflow.green_evidence(Workflow, self.checks(self.green, FAILED, 1))
        first = evidence.splitlines()[0]
        self.assertEqual(first, "Quality checks failed: MAVEN-JAVA-21. Not run: MAVEN-JAVA-11 (MAVEN-JAVA-21 failed "
                                "first), CONSUMERS (MAVEN-JAVA-21 did not pass). Passed: DIFF-1.")
        self.assertEqual([line.split(":")[0] for line in evidence.splitlines()[1:]],
                         ["MAVEN-JAVA-21", "Failed test"], "details for the build that ran, and its failing test")

    def test_the_expected_failure_of_a_new_test_is_recognised_without_a_model(self):
        records = self.checks(self.red, FAILED, 1)
        self.assert_only_local_tools()
        self.assertTrue(records[0]["passed"], "one failing assertion carrying the task's marker is what RED expects")
        self.assertFalse(self.checks(self.red, PASSED, 0)[0]["passed"], "a test that passes shows no gap")


class BaselineTest(Checks):
    """A test the task did not write fails: the same build runs on a copy of the source without the change."""

    ERROR = ('<testsuite name="pkg.Other" tests="1" failures="0" errors="1" skipped="0"><testcase name="" '
             'classname="pkg.Other"><error type="java.lang.NoClassDefFoundError" message="org/eclipse/jetty/Server">'
             'trace</error></testcase></testsuite>')

    def test_the_same_build_runs_with_the_same_jdk_on_a_copy_and_leaves_the_source_untouched(self):
        before = self.work / "before"
        (before / "httpkt-dsl/target").mkdir(parents=True)
        (before / "pom.xml").write_text("<project/>\n")
        (self.work / "candidate/pom.xml").write_text("<project>candidate</project>\n")
        (before / "httpkt-dsl/target/stale.txt").write_text("old build output\n")
        untouched = sorted(path.relative_to(before).as_posix() for path in before.rglob("*"))
        seen = []
        self.during = lambda argv, cwd, options: seen.append(
            (cwd, (cwd / "pom.xml").read_text(), (cwd / "httpkt-dsl/target/stale.txt").exists(),
             options["env"]["JAVA_HOME"])) if argv == REACTOR else None
        task = {"production_changed": True, "test_files": [legacy.TEST_PATH]}
        records = self.checks(lambda quality: quality.green(task, self.work / "candidate", self.work / "evidence",
                                                            before, {legacy.PROD_PATH: "edited"}), self.ERROR, 1)
        self.assert_only_local_tools()
        maven = next(r for r in records if r["gate"] == "MAVEN-JAVA-21")
        self.assertEqual(maven["baseline"]["gate"], "MAVEN-JAVA-21-BASELINE")
        self.assertEqual((maven["baseline"]["passed"], maven["baseline"]["errors"]), (False, 2), "one per module")
        self.assertEqual(maven["failure_details"][0]["test"], "pkg.Other", "an empty test name is the class")
        (candidate, _, _, jdk), (copy, pom, stale, baseline_jdk) = seen
        self.assertEqual((candidate, jdk), (self.work / "candidate", baseline_jdk), "the same JDK both times")
        self.assertNotIn(copy, (before, candidate))
        self.assertEqual((pom, stale), ("<project/>\n", False), "a copy of the source, without old build output")
        self.assertFalse(copy.exists(), "the copy is removed afterwards")
        self.assertEqual(sorted(path.relative_to(before).as_posix() for path in before.rglob("*")), untouched)


class SideBySideTest(Checks):
    """The consumer tests and the next Java version run at the same time, each on files of its own."""

    def setUp(self):
        super().setUp()
        (self.work / "candidate/pom.xml").write_text("<project/>\n")
        self.where = {}

    def kind(self, argv, options):
        if argv[0].endswith("test-consumers.sh"):
            return "consumers"
        return "java-" + Path(options["env"]["JAVA_HOME"]).name if argv == REACTOR else None

    def test_the_consumer_tests_and_java_11_run_at_the_same_time_in_separate_directories(self):
        together = threading.Barrier(2, timeout=5)  # broken unless both are running at once

        def during(argv, cwd, options):
            kind = self.kind(argv, options)
            self.where[kind] = (cwd, (cwd / "pom.xml").read_text() if kind else None)
            if kind in {"consumers", "java-11"}:
                together.wait()

        self.during = during
        records = self.checks(self.green, PASSED, 0)
        self.assert_only_local_tools()
        self.assertEqual([(r["gate"], r["passed"]) for r in records],
                         [("DIFF-1", True), ("MAVEN-JAVA-21", True), ("CONSUMERS", True), ("MAVEN-JAVA-11", True)],
                         "the same checks in the same order as when they ran one after the other")
        candidate = self.work / "candidate"
        self.assertEqual((self.where["java-21"][0], self.where["consumers"][0]), (candidate, candidate),
                         "the consumer tests use the jars their own JDK just built")
        self.assertNotEqual(self.where["java-11"][0], candidate, "whose build directories Java 11 would clean away")
        self.assertEqual(self.where["java-11"][1], "<project/>\n", "Java 11 builds the same candidate")
        self.assertEqual(records[-1]["tests"], 4, "and its test reports are read from where it built")
        self.assertEqual(sorted(path.name for path in self.work.iterdir()), ["candidate", "evidence"],
                         "the copy is gone afterwards")

    def test_the_copy_java_11_builds_is_held_to_the_same_rules_as_the_candidate(self):
        def changes(argv, cwd, options):
            if self.kind(argv, options) == "java-11":
                (cwd / "pom.xml").write_text("<project>changed</project>\n")

        def writes(argv, cwd, options):
            if self.kind(argv, options) == "java-11":
                (cwd / "left-behind.txt").write_text("not build output\n")

        for during, message in ((changes, "Quality command changed candidate files"),
                                (writes, "Quality command wrote files outside build outputs")):
            self.during = during
            with self.assertRaisesRegex(Blocked, message):
                self.checks(self.green, PASSED, 0)

    def test_stopping_one_of_the_two_stops_the_other(self):
        seen = {}

        def during(argv, cwd, options):
            kind = self.kind(argv, options)
            if kind == "consumers":
                seen["stopped"] = options["cancel"].wait(5)
            if kind == "java-11":
                raise KeyboardInterrupt

        self.during = during
        with self.assertRaises(KeyboardInterrupt):
            self.checks(self.green, PASSED, 0)
        self.assertTrue(seen["stopped"], "the consumer tests were told to stop, not left running")

    def test_the_dependency_cache_is_named_to_the_consumer_tests_only_when_one_is_configured(self):
        named = []
        self.during = lambda argv, cwd, options: named.append(
            (self.kind(argv, options), options["env"].get("HTTPKT_CONSUMER_CACHE")))
        self.checks(self.green, PASSED, 0)
        self.assertEqual(dict(named)["consumers"], None, "without one, the script runs as it does in CI")
        named.clear()
        self.cache = self.work / "cache"
        self.checks(self.green, PASSED, 0)
        self.assertEqual(dict(named)["consumers"], str(self.work / "cache"))

    def test_the_factory_keeps_that_cache_in_its_ignored_local_area(self):
        with patch("factory.Workflow") as workflow, patch("factory.Providers"):
            factory.flow_for(Path("/repo"), self.cfg, {}, None, object())
        self.assertEqual(workflow.call_args.args[-1].cache, Path("/repo/.ai-factory/local/cache/consumers"))


class FailedBuildTest(presentation.Presentation):
    """A whole task through the real controller with a build that never passes."""

    def test_no_model_runs_during_the_checks_and_a_failed_build_never_buys_calls_past_the_limit(self):
        outcomes = []  # the number of model calls made when each build started

        def green(task, workspace, evidence, before, edited):
            outcomes.append(len(self.providers.calls))
            return [{"gate": "MAVEN-JAVA-21", "passed": False, "exit_code": 1, "tests": 2, "failures": 1,
                     "errors": 0, "failure_details": [{"suite": "pkg.T", "test": "redaction",
                                                       "type": "org.opentest4j.AssertionFailedError",
                                                       "message": "expected: <a> but was: <b>"}]},
                    {"gate": "MAVEN-JAVA-11", "passed": False, "reason": "MAVEN-JAVA-21 failed first"},
                    {"gate": "CONSUMERS", "passed": False, "reason": "MAVEN-JAVA-21 did not pass"}]

        original, attempts = self.providers.invoke, []

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "correct":  # every correction is a new attempt, and none of them helps
                attempts.append(prompt)
                result.data["changes"] = [{"path": legacy.PROD_PATH, "before": (cwd / legacy.PROD_PATH).read_text(),
                                           "after": f"attempt {len(attempts)}\n"}]
            return result

        self.providers.invoke = invoke
        self.gates.green = green
        self.refined()
        code, output = self.cli("run", "F001")
        limit = legacy.CFG["factory"]["max_correction_iterations"]
        self.assertEqual(code, 1, output)
        self.assertEqual(self.state()["stage"], "BLOCKED")
        self.assertIn("Correction limit reached", output)
        self.assertEqual(len(outcomes), limit + 1, "the build ran once per candidate")
        self.assertEqual([b - a for a, b in zip(outcomes, outcomes[1:])], [1] * limit,
                         "between two builds there is exactly the one correction call, and none after the last")
        self.assertIn("pkg.T", attempts[0], "the correction gets the failing test from the parsed report, not from a model")
        self.assertNotIn("A required Java runtime is unavailable", output, "a check that was not run is not a missing tool")
        for gate, reason in (("MAVEN-JAVA-11", "MAVEN-JAVA-21 failed first"), ("CONSUMERS", "MAVEN-JAVA-21 did not pass")):
            self.assertIn(f"[CHECK] {gate} · not run · {reason}", output)
            self.assertNotIn(f"{gate} · failed", output)
        self.assertIn("[CHECK] MAVEN-JAVA-21 · failed · 2 tests", output)
        self.assertIn("Quality checks failed: MAVEN-JAVA-21. Not run: MAVEN-JAVA-11 (MAVEN-JAVA-21 failed first), "
                      "CONSUMERS (MAVEN-JAVA-21 did not pass).", attempts[0], "and the writer is told the same")
        report = self.cli("report", "F001")[1]
        self.assertIn("| MAVEN-JAVA-11 | not run |", report)
        self.assertIn("| CONSUMERS | not run |", report)
        self.assertEqual(self.providers.count("correct"), limit, "one model call per allowed correction, no more")
        self.assertEqual(self.providers.count("final-review"), 0, "an unverified candidate is never reviewed")
        calls = len(self.providers.calls)
        for argv in (["status", "F001"], ["show", "F001"], ["diff", "F001"], ["report", "F001"]):
            self.cli(*argv)
        self.assertEqual(len(self.providers.calls), calls, "status, diff and report are local too")
