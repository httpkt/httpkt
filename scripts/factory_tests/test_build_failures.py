"""A build that fails without the task's change, and a build check run again without a model call.

The case behind it (F008): a broken local Maven cache stopped every WireMock test class while it loaded.
Surefire reported errors, not failures, and the factory offered a model call to correct a candidate that
was right. Fake agents and gates throughout, except where Quality's own decisions are under test.
"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_factory as legacy
import test_fast_flow as fast
from factory_engine.providers import ProcessResult
from factory_engine.quality import Quality, expected_red, junit

CLASS_INIT_ERROR = """<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="com.example.shop.dsl.DslTest" tests="1" failures="0" errors="1" skipped="0">
  <testcase name="" classname="com.example.shop.dsl.DslTest" time="0.026">
    <error message="org/eclipse/jetty/util/thread/ThreadPool" type="java.lang.NoClassDefFoundError">trace</error>
  </testcase>
</testsuite>
"""
ERROR = {"suite": "pkg.Other", "test": "pkg.Other", "kind": "error", "type": "java.lang.NoClassDefFoundError",
         "message": "org/eclipse/jetty/util/thread/ThreadPool"}
HINT = "[WARNING] The POM for org.eclipse.jetty:jetty-server:jar:11.0.15 is invalid"
NOT_RUN = [{"gate": "MAVEN-JAVA-11", "passed": False, "reason": "MAVEN-JAVA-21 failed first"},
           {"gate": "CONSUMERS", "passed": False, "reason": "MAVEN-JAVA-21 did not pass"}]


def failed_build(source_passes):
    """The F008 build: errors in a class the task does not write, with the result of the same build without it."""
    record = {"gate": "MAVEN-JAVA-21", "passed": False, "exit_code": 1, "tests": 5, "failures": 0, "errors": 4,
              "hint": HINT, "failure_details": [dict(ERROR)]}
    record["baseline"] = ({"gate": "MAVEN-JAVA-21-BASELINE", "passed": True, "tests": 5} if source_passes else
                          {"gate": "MAVEN-JAVA-21-BASELINE", "passed": False, "exit_code": 1, "tests": 5,
                           "failures": 0, "errors": 4, "hint": HINT, "failure_details": [dict(ERROR)]})
    return [record, *(dict(item) for item in NOT_RUN)]


class SurefireTest(unittest.TestCase):
    def report(self, text):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder))
        (folder / "TEST-x.xml").write_text(text)
        return junit([folder / "TEST-x.xml"])

    def test_an_error_while_a_test_class_loads_is_collected_with_its_class_and_message(self):
        counts, failed = self.report(CLASS_INIT_ERROR)
        self.assertEqual(counts, {"tests": 1, "failures": 0, "errors": 1, "skipped": 0})
        self.assertEqual(failed, [{"suite": "com.example.shop.dsl.DslTest", "test": "com.example.shop.dsl.DslTest",
                                   "type": "java.lang.NoClassDefFoundError", "kind": "error",
                                   "message": "org/eclipse/jetty/util/thread/ThreadPool"}])

    def test_red_still_takes_only_assertion_failures(self):
        task = {"red_suite": "com.example.shop.dsl.DslTest", "red_marker": "[F001 regression]"}
        run = ProcessResult(["mvn"], 1, 1.0, "BUILD FAILURE\nThere are test failures", "")
        counts, failed = self.report(CLASS_INIT_ERROR)
        self.assertFalse(expected_red(run, counts, failed, task, legacy.RED))
        failed[0]["message"] += " [F001 regression]"  # not even with the marker in the message
        self.assertFalse(expected_red(run, {**counts, "errors": 0, "failures": 1}, failed, task, legacy.RED))


class BaselineDecisionTest(unittest.TestCase):
    """Quality.green builds the source without the change only when tests outside the task's own failed."""

    def green(self, failure):
        quality, built = Quality(legacy.CFG), []
        quality.check = lambda check, directory, evidence, runtime: {
            "gate": check["name"], "passed": False, "tests": 3, "failures": 1, "errors": 0, "failure_details": [failure]}
        quality.baseline = lambda check, before, evidence, runtime: built.append(check["name"]) or {"passed": False}
        task = {"test_files": [legacy.TEST_PATH], "production_changed": False}
        runtimes = {major: (Path("/jdk"), f"java {major}") for major in legacy.CFG["quality"]["java_versions"]}
        with tempfile.TemporaryDirectory() as temporary, patch("factory_engine.quality.java_runtimes",
                                                               return_value=runtimes):
            records = quality.green(task, Path(temporary), Path(temporary), Path(temporary) / "before", {})
        return records, built

    def test_a_failure_in_another_test_class_builds_the_source_without_the_change(self):
        records, built = self.green(dict(ERROR))
        self.assertEqual(built, ["MAVEN-JAVA-21"])
        self.assertEqual(records[0]["baseline"], {"passed": False})

    def test_a_failure_only_in_the_tasks_own_tests_builds_nothing_more(self):
        records, built = self.green({**ERROR, "suite": "pkg.T", "test": "redaction", "kind": "failure"})
        self.assertEqual(built, [])
        self.assertNotIn("baseline", records[0])


class SourceFailsTest(fast.FastFlow):
    def builds(self, *outcomes):
        """Each build returns the next outcome: a list of records, or True for the passing fake."""
        passing, queue, seen = self.gates.green, list(outcomes), []

        def green(task, workspace, evidence, before, edited):
            seen.append(len(self.providers.seen))
            outcome = queue.pop(0) if queue else True
            return passing(task, workspace, evidence, before, edited) if outcome is True else outcome
        self.gates.green = green
        return seen

    def test_a_build_that_fails_without_the_change_stops_without_a_model_call(self):
        self.registered()
        builds = self.builds(failed_build(source_passes=False))
        code, output = self.cli("run", "F001")
        state = self.state()
        self.assertEqual((code, state["stage"], state["resume_stage"]), (1, "BLOCKED", "GREEN_VERIFICATION"))
        self.assertEqual(self.stages(), ["tests", "implement"], "no correction was asked for or made")
        self.assertEqual((self.model_questions, state["corrections"]), ([], 0), "and the budget is untouched")
        self.assertNotIn("green_correction", state)
        self.assertIn("[CHECK] MAVEN-JAVA-21 · failed · 5 tests, 0 failures, 4 errors", output)
        self.assertIn("first failure: pkg.Other (error java.lang.NoClassDefFoundError): "
                      "org/eclipse/jetty/util/thread/ThreadPool", output)
        self.assertIn("MAVEN-JAVA-21 also fails without this task's changes", output)
        self.assertIn(f"The build said: {HINT}", output)
        self.assertIn("Evidence: .ai-factory/local/F001/green-evidence-", output)

        # The environment is fixed: a plain resume builds again, and the task goes on as approved.
        self.ok("resume", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertEqual(self.stages(), ["tests", "implement", "final-review"])
        self.assertEqual((builds, self.state()["corrections"]), ([2, 2], 0))

    def test_a_build_that_passes_without_the_change_is_corrected_as_before(self):
        self.registered()
        self.builds(failed_build(source_passes=True))
        self.ok("run", "F001")
        self.assertEqual(self.stages(), ["tests", "implement", "correct", "final-review"])
        (kind, question), = self.model_questions
        self.assertEqual(kind, "extra")
        self.assertIn("Failed test: pkg.Other (error java.lang.NoClassDefFoundError)",
                      self.flow().data["events"][-1]["note"] + question + str(self.providers.inputs[-2]))

    def test_recheck_builds_the_same_candidate_again_and_gives_the_correction_back(self):
        self.registered()
        builds = self.builds(failed_build(source_passes=True))
        self.models["extra"] = False  # the owner does not want the correction: the build was the problem
        code, _ = self.cli("run", "F001")
        state = self.state()
        self.assertEqual((code, state["stage"], state["resume_stage"], state["corrections"]),
                         (1, "PAUSED", "IMPLEMENTATION", 1))
        output = self.ok("resume", "F001", "--recheck")
        state = self.state()
        self.assertEqual(state["stage"], "COMPLETED")
        self.assertEqual(self.stages(), ["tests", "implement", "final-review"], "no correction call")
        self.assertEqual((builds, state["corrections"]), ([2, 2], 0))
        self.assertIn("Owner asked for the build checks again without a model call", output)
        self.assertEqual([kind for kind, _ in self.model_questions], ["extra"], "asked once, before the recheck")

    def test_recheck_is_refused_where_it_does_not_apply_and_changes_nothing(self):
        self.registered()
        before = self.task_files()
        code, _ = self.cli("resume", "F001", "--recheck")
        self.assertEqual((code, self.task_files()), (1, before))
        self.assertIn("--recheck only applies to a task that waits for a correction after failed build checks",
                      self.err.getvalue())

        self.providers.forced_verdicts["final-review"] = "CHANGES_REQUIRED"
        self.models["extra"] = False  # a correction the final review asked for, not the build
        self.cli("run", "F001")
        self.assertEqual((self.state()["stage"], self.state()["resume_stage"]), ("PAUSED", "IMPLEMENTATION"))
        before = self.task_files()
        code, _ = self.cli("resume", "F001", "--recheck")
        self.assertEqual((code, self.task_files()), (1, before))


if __name__ == "__main__":
    unittest.main()
