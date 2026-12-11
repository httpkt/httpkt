"""The checks RED and GREEN run are the project's, written in [quality] of factory.toml.

The controller holds them to a form it can run and to evidence it can read: a program with its arguments,
never a shell line, and JUnit XML with at least one run test in every group of reports. What is proved here
is that form, the reader, and that a project without Maven and Java runs through the same code as a Maven project.
No program starts: the process runner is replaced.
"""
from contextlib import redirect_stdout
import copy
from io import StringIO
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_factory as legacy
import test_fast_flow as fast
from factory_engine import onboarding
from factory_engine.core import Blocked, FactoryError, check_programs, quality_checks
from factory_engine.providers import ProcessResult
from factory_engine.quality import Quality, expected_red, junit, red_command
from factory_engine.workflow import Workflow

PASSED = '<testsuite name="tests.test_a.A" tests="2" failures="0" errors="0" skipped="0"/>'
EMPTY = '<testsuite name="tests.test_a.A" tests="0" failures="0" errors="0" skipped="0"/>'
MARKER = "[F001 regression]"


def python_project():
    """[quality] of a project that has neither Maven nor Java: one test run, with pytest writing the report."""
    return {"diff": ["git", "diff", "--check"], "build_directories": ["build"],
            "red": {"argv": ["python3", "-m", "pytest", "{test_file}", "--junitxml=build/red.xml"],
                    "reports": "build/red.xml"},
            "checks": [{"name": "TESTS", "argv": ["python3", "-m", "pytest", "--junitxml=build/tests.xml"],
                        "reports": {"tests": "build/tests.xml"}}]}


def maven_project():
    return copy.deepcopy({key: value for key, value in legacy.CFG["quality"].items() if key != "java_versions"})


class ContractTest(unittest.TestCase):
    """What [quality] may say. Every refusal is made when the settings are read, before anything runs."""

    def refused(self, message, change, quality=None):
        quality = quality or maven_project()
        change(quality)
        with self.assertRaisesRegex(FactoryError, message):
            quality_checks(quality)

    def test_the_projects_own_settings_and_a_project_without_java_are_both_accepted(self):
        self.assertEqual([check["name"] for check in quality_checks(maven_project())],
                         ["MAVEN-JAVA-21", "CONSUMERS", "MAVEN-JAVA-11"])
        self.assertEqual([check["name"] for check in quality_checks(python_project())], ["TESTS"])

    def test_the_settings_from_before_configured_checks_are_refused_with_what_replaced_them(self):
        for key, value in (("reactor", ["mvn", "verify"]), ("consumer", ["x.sh"]), ("java_versions", [21]),
                           ("consumer_java", 21)):
            with self.subTest(key):
                self.refused(rf"Remove {key} from \[quality\]: .*\[\[quality.checks\]\]",
                             lambda quality: quality.update({key: value}))

    def test_a_command_is_a_list_of_arguments_and_never_a_shell_line(self):
        for argv in ("mvn clean verify", [], ["mvn", 3], ["-rf"], ["mvn", ""]):
            with self.subTest(argv):
                self.refused("argv is a program and its arguments", lambda q: q["checks"][0].update(argv=argv))

    def test_a_script_a_check_starts_is_a_file_of_the_repository(self):
        for program in ("/usr/local/bin/build.sh", "../other/build.sh", "scripts/../../build.sh"):
            with self.subTest(program):
                self.refused("Invalid repository path", lambda q: q["checks"][1].update(argv=[program]))

    def test_reports_are_named_files_inside_the_repository(self):
        for path in ("/tmp/reports/TEST-*.xml", "../reports/TEST-*.xml", "target/*/TEST-*.xml", "target/TEST-?.xml"):
            with self.subTest(path):
                self.refused("invalid report path", lambda q: q["checks"][0].update(reports={"all": path}))
        self.refused("reports names each group", lambda q: q["checks"][0].update(reports={}))
        self.refused("reports names each group", lambda q: q["checks"][0].update(reports="target/TEST-*.xml"))

    def test_a_check_cannot_be_declared_twice_or_take_a_name_the_controller_uses(self):
        self.refused("Invalid or repeated check name", lambda q: q["checks"].append(dict(q["checks"][0])))
        for name in ("DIFF-1", "MAVEN-RED", "MAVEN-JAVA-21-BASELINE", "lower", "WITH SPACE"):
            with self.subTest(name):
                self.refused("Invalid or repeated check name", lambda q: q["checks"][2].update(name=name))

    def test_a_check_only_needs_an_earlier_check_on_the_same_jdk(self):
        for needs in ("MAVEN-JAVA-11", "UNKNOWN", "CONSUMERS"):  # a later one, none, itself
            with self.subTest(needs):
                self.refused("needs names an earlier check", lambda q: q["checks"][1].update(needs=needs))
        self.refused("needs names an earlier check", lambda q: q["checks"][1].update(java=11))
        # One level only: a check that needs another cannot itself be needed.
        self.refused("needs names an earlier check", lambda q: q["checks"][2].update(needs="CONSUMERS", java=21))

    def test_unknown_options_and_tools_are_refused(self):
        self.refused(r"Unsupported \[quality\] options: shell", lambda q: q.update(shell=True))
        self.refused("A check has name, argv and reports", lambda q: q["checks"][0].update(shell=True))
        self.refused("uses can name maven", lambda q: q["checks"][0].update(uses=["gradle"]))
        self.refused("when can only be", lambda q: q["checks"][1].update(when="never"))
        self.refused("Configure at least one check", lambda q: q.update(checks=[]))

    def test_the_red_command_takes_only_the_placeholders_the_controller_fills_in(self):
        self.refused("argv may only use", lambda q: q["red"]["argv"].append("--branch={branch}"))
        self.refused("invalid report path", lambda q: q["red"].update(reports="{home}/red.xml"))
        self.refused(r"\{module\} needs the module folders", lambda q: q.pop("modules"))
        self.refused(r"\[quality.red\] has argv and reports", lambda q: q.pop("red"))
        self.refused("exit_code is the code", lambda q: q["red"].update(exit_code=0))

    def test_build_folders_are_plain_folder_names(self):
        for folders in ("build", ["build/classes"], ["*"], [".."], [".git"], ["build", "build"], [""]):
            with self.subTest(folders):
                self.refused("build_directories lists folder names",
                             lambda q: q.update(build_directories=folders), python_project())

    def test_a_report_is_build_output_and_two_groups_never_name_the_same_files(self):
        # Outside a build folder a report could be a file of the task, and one left behind could not be removed.
        self.refused("is not inside a folder listed in build_directories",
                     lambda q: q["checks"][0].update(reports={"tests": "reports/tests.xml"}), python_project())
        self.refused("is not inside a folder listed in build_directories",
                     lambda q: q.pop("build_directories"), python_project())
        self.refused("is not inside a folder listed in build_directories",
                     lambda q: q["red"].update(reports="{module}/reports/TEST-*.xml"))
        self.refused("two groups of reports name the same files",
                     lambda q: q["checks"][0]["reports"].update(again="build/tests.xml"), python_project())

    def test_doctor_looks_for_the_programs_the_checks_start_by_name(self):
        self.assertEqual(check_programs(maven_project()), ["mvn"], "the consumer script is a file of the repository")
        self.assertEqual(check_programs(python_project()), ["python3"])


class ReportTest(unittest.TestCase):
    def read(self, *documents):
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for number, document in enumerate(documents):
                paths.append(Path(folder) / f"report-{number}.xml")
                paths[-1].write_text(document)
            return junit(paths)

    def test_several_suites_under_one_root_are_read_as_pytest_jest_and_go_write_them(self):
        counts, failures = self.read(
            '<testsuites tests="99"><testsuite name="a" tests="2" failures="1" errors="0" skipped="0">'
            '<testcase name="one"/><testcase name="two"><failure type="AssertionError" message="no"/></testcase>'
            '</testsuite><testsuite name="b" tests="3" failures="0" errors="1" skipped="1">'
            '<testcase classname="b.C"><error type="ImportError" message="gone"/></testcase></testsuite></testsuites>')
        self.assertEqual(counts, {"tests": 5, "failures": 1, "errors": 1, "skipped": 1},
                         "the suites are counted, not the root's own total")
        self.assertEqual([(f["suite"], f["test"], f["kind"], f["type"]) for f in failures],
                         [("a", "two", "failure", "AssertionError"), ("b", "b.C", "error", "ImportError")])

    def test_a_single_suite_is_read_as_before(self):
        self.assertEqual(self.read(PASSED, PASSED)[0], {"tests": 4, "failures": 0, "errors": 0, "skipped": 0})

    def test_a_writer_that_leaves_out_the_skipped_count_still_has_its_skipped_tests_counted(self):
        counts, _ = self.read('<testsuite name="a" tests="2" failures="0" errors="0"><testcase name="one"/>'
                              '<testcase name="two"><skipped/></testcase></testsuite>')
        self.assertEqual(counts["skipped"], 1)

    def test_what_cannot_be_counted_once_is_refused(self):
        for document in ('<report tests="1"/>',
                         '<testsuites><testsuite name="a" tests="1" failures="0" errors="0">'
                         '<testsuite name="b" tests="1" failures="0" errors="0"/></testsuite></testsuites>'):
            with self.subTest(document), self.assertRaisesRegex(Blocked, "Unexpected JUnit XML"):
                self.read(document)
        with self.assertRaises(KeyError):  # collect turns this into "invalid JUnit XML evidence"
            self.read('<testsuite name="a" failures="0" errors="0"/>')


class Runs(unittest.TestCase):
    """Quality with the process runner replaced: each started program may write files, then gets this result."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        (self.work / "candidate").mkdir()
        self.started, self.environments = [], []

    def quality(self, settings, writes, code=0, output=""):
        cfg = {"quality": {"build_directories": [], **settings,
                           "java_versions": [c["java"] for c in settings["checks"] if "java" in c]},
               "factory": {"timeout_seconds": 60, "heartbeat_seconds": 15}}

        def run(argv, cwd, **options):
            self.started.append(list(argv))
            self.environments.append(options["env"])
            for name, document in (writes(argv) or {}).items():
                (Path(cwd) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(cwd) / name).write_text(document)
            return ProcessResult(argv, 0, 0.0, "", "") if argv[0] == "git" else ProcessResult(argv, code, 1.0, output, "")
        return cfg, run

    def green(self, settings, writes, code=0, output="", task=None, runtimes=None):
        cfg, run = self.quality(settings, writes, code, output)
        with patch("factory_engine.quality.run_process", side_effect=run), \
                patch("factory_engine.quality.java_runtimes", return_value=runtimes or {}), redirect_stdout(StringIO()):
            return Quality(cfg).green(task or {"production_changed": True, "test_files": ["tests/test_a.py"]},
                                      self.work / "candidate", self.work / "evidence", self.work / "before",
                                      {"src/a.py": "edited"})


class OtherProjectTest(Runs):
    """A Python project goes through the same runner as a Maven project, with no Maven and no JDK."""

    def test_green_runs_the_configured_command_and_reads_its_report(self):
        records = self.green(python_project(), lambda argv: {"build/tests.xml": PASSED} if argv[0] == "python3" else None)
        self.assertEqual([(r["gate"], r["passed"]) for r in records], [("DIFF-1", True), ("TESTS", True)])
        tests = records[1]
        self.assertEqual((tests["tests"], tests["reports"]["tests"]["tests"], tests["jdk"], tests["maven"]),
                         (2, 2, None, None))
        self.assertEqual({argv[0] for argv in self.started}, {"git", "python3"}, "nothing but what the project named")
        self.assertFalse(any("MAVEN_ARGS" in env or "MAVEN_SKIP_RC" in env for env in self.environments),
                         "no Maven settings for a check that does not use Maven")
        self.assertTrue((self.work / "evidence/TESTS-tests/tests.xml").is_file(), "the report is kept as evidence")

    def test_a_run_that_reports_no_test_never_passes(self):
        for name, written in (("no report", {}), ("an empty suite", {"build/tests.xml": EMPTY})):
            with self.subTest(name):
                records = self.green(python_project(), lambda argv: written if argv[0] == "python3" else None)
                self.assertEqual((records[1]["passed"], records[1]["exit_code"], records[1]["tests"]), (False, 0, 0))

    def test_every_group_of_reports_must_have_run_a_test(self):
        settings = python_project()
        settings["checks"][0]["reports"]["integration"] = "build/integration.xml"
        records = self.green(settings, lambda argv: {"build/tests.xml": PASSED} if argv[0] == "python3" else None)
        self.assertEqual((records[1]["passed"], records[1]["tests"], records[1]["reports"]["integration"]["tests"]),
                         (False, 2, 0), "the group that ran tests does not cover for the one that ran none")

    def test_a_failing_check_stops_the_checks_after_it(self):
        settings = python_project()
        settings["checks"].append({"name": "LINT", "argv": ["ruff", "check"], "reports": {"lint": "build/lint.xml"}})
        records = self.green(settings, lambda argv: {"build/tests.xml": PASSED}, code=1)
        self.assertEqual([(r["gate"], r["passed"], r.get("reason")) for r in records[1:]],
                         [("TESTS", False, None), ("LINT", False, "TESTS failed first")])
        self.assertNotIn(["ruff", "check"], self.started)

    def test_red_fills_in_the_tasks_test_and_needs_no_failure_type_or_build_tool_text(self):
        failed = ('<testsuites><testsuite name="tests.test_a" tests="2" failures="1" errors="0" skipped="0">'
                  '<testcase name="kept"/><testcase name="fixed"><failure message="AssertionError: '
                  f'{MARKER} expected 1"/></testcase></testsuite></testsuites>')
        task = {"test_files": ["tests/test_a.py"], "red_suite": "tests.test_a", "red_marker": MARKER}
        cfg, run = self.quality(python_project(), lambda argv: {"build/red.xml": failed}, code=1)
        with patch("factory_engine.quality.run_process", side_effect=run), redirect_stdout(StringIO()):
            record, = Quality(cfg).red(task, self.work / "candidate", self.work / "evidence")
        self.assertEqual(self.started, [["python3", "-m", "pytest", "tests/test_a.py", "--junitxml=build/red.xml"]])
        self.assertEqual((record["gate"], record["passed"], record["assertions"]), ("TEST-RED", True, ["fixed"]))

    def test_red_is_still_only_an_assertion_failure_that_carries_the_marker(self):
        rule = python_project()["red"]
        task = {"red_suite": "tests.test_a", "red_marker": MARKER}
        counts = {"tests": 2, "failures": 1, "errors": 0, "skipped": 0}
        failure = {"suite": "tests.test_a", "test": "fixed", "kind": "failure", "type": "", "message": MARKER}
        run = ProcessResult([], 1, 0, "", "")
        self.assertTrue(expected_red(run, counts, [failure], task, rule))
        for name, arguments in (
                ("the command passed", (ProcessResult([], 0, 0, "", ""), counts, [failure])),
                ("another exit code", (ProcessResult([], 2, 0, "", ""), counts, [failure])),
                ("an error", (run, {**counts, "failures": 0, "errors": 1}, [{**failure, "kind": "error"}])),
                ("no marker", (run, counts, [{**failure, "message": "expected 1"}])),
                ("another suite", (run, counts, [{**failure, "suite": "tests.test_b"}])),
                ("every test failed", (run, {**counts, "tests": 1}, [failure])),
                ("a skipped test", (run, {**counts, "skipped": 1}, [failure]))):
            with self.subTest(name):
                self.assertFalse(expected_red(*arguments, task, rule))

    def test_the_red_command_of_the_maven_project_is_the_one_the_controller_built_before(self):
        task = {"test_files": ["shop-dsl/src/test/kotlin/com/example/shop/dsl/DslTest.kt"],
                "red_suite": "com.example.shop.dsl.DslTest"}
        self.assertEqual(red_command(task, legacy.CFG["quality"]["red"]),
                         (["mvn", "-B", "-ntp", "-pl", "shop-dsl", "clean", "test", "-Dtest=DslTest"],
                          "shop-dsl/target/surefire-reports/TEST-*.xml"))


class ReportIntegrityTest(Runs):
    """What is read as evidence was written by the command that just ran, inside the workspace, and once."""

    def project(self):
        """A packaging check, and tests that use the package: they share its folder and its build output."""
        settings = python_project()
        settings["checks"] = [
            {"name": "PACKAGE", "argv": ["python3", "-m", "build"], "reports": {"package": "build/package.xml"}},
            {"name": "INSTALLED", "argv": ["pytest"], "needs": "PACKAGE", "reports": {"tests": "build/*.xml"}}]
        return settings

    def test_a_report_the_earlier_check_left_behind_is_not_read_as_this_checks_result(self):
        # INSTALLED shares the folder with PACKAGE and writes nothing: PACKAGE's report matches its pattern.
        records = self.green(self.project(), lambda argv: {"build/package.xml": PASSED} if argv[0] == "python3" else None)
        self.assertEqual([(r["gate"], r["passed"], r.get("tests")) for r in records[1:]],
                         [("PACKAGE", True, 2), ("INSTALLED", False, 0)])
        self.assertTrue((self.work / "evidence/PACKAGE-package/package.xml").is_file(), "its evidence was kept first")

    def test_a_report_from_before_the_run_is_removed_before_the_command_starts(self):
        (self.work / "candidate/build").mkdir()
        (self.work / "candidate/build/tests.xml").write_text(PASSED)
        records = self.green(python_project(), lambda argv: None)  # the command writes no report
        self.assertEqual((records[1]["passed"], records[1]["tests"]), (False, 0))

    def test_red_does_not_read_a_report_from_before_its_run(self):
        failed = ('<testsuite name="tests.test_a" tests="2" failures="1" errors="0" skipped="0"><testcase name="kept"/>'
                  f'<testcase name="fixed"><failure message="{MARKER}"/></testcase></testsuite>')
        (self.work / "candidate/build").mkdir()
        (self.work / "candidate/build/red.xml").write_text(failed)
        task = {"test_files": ["tests/test_a.py"], "red_suite": "tests.test_a", "red_marker": MARKER}
        cfg, run = self.quality(python_project(), lambda argv: None, code=1)
        with patch("factory_engine.quality.run_process", side_effect=run), redirect_stdout(StringIO()):
            record, = Quality(cfg).red(task, self.work / "candidate", self.work / "evidence")
        self.assertEqual((record["passed"], record["tests"]), (False, 0))

    def test_a_report_that_is_a_link_or_sits_behind_one_is_refused_and_nothing_outside_is_touched(self):
        outside = self.work / "outside"
        outside.mkdir()
        (outside / "tests.xml").write_text(PASSED)

        def link_to_file(argv):
            if argv[0] == "python3":
                (self.work / "candidate/build").mkdir(exist_ok=True)
                (self.work / "candidate/build/tests.xml").symlink_to(outside / "tests.xml")

        def link_to_folder(argv):
            if argv[0] == "python3":
                (self.work / "candidate/build").symlink_to(outside, target_is_directory=True)
        inside = self.work / "candidate/src"
        inside.mkdir()
        (inside / "tests.xml").write_text(PASSED)  # a file of the task that happens to look like a report

        def link_inside_to_file(argv):
            if argv[0] == "python3":
                (self.work / "candidate/build").mkdir(exist_ok=True)
                (self.work / "candidate/build/tests.xml").symlink_to(inside / "tests.xml")

        def link_inside_to_folder(argv):
            if argv[0] == "python3":
                (self.work / "candidate/build").symlink_to(inside, target_is_directory=True)
        for name, writes in (("the report is a link out", link_to_file), ("its folder is a link out", link_to_folder),
                             ("the report is a link to a source file", link_inside_to_file),
                             ("its folder is a link to a source folder", link_inside_to_folder)):
            with self.subTest(name):
                with self.assertRaisesRegex(Blocked, "is a link or is reached through one"):
                    self.green({**python_project(), "build_directories": ["build", "src"]}, writes)
                self.assertEqual((outside / "tests.xml").read_text(), PASSED, "the file outside is still there")
                self.assertEqual((inside / "tests.xml").read_text(), PASSED, "and so is the file of the task")
                for left in (self.work / "candidate/build/tests.xml", self.work / "candidate/build"):
                    if left.is_symlink():
                        left.unlink()
                if (self.work / "candidate/build").is_dir():
                    (self.work / "candidate/build").rmdir()

    def test_a_link_left_where_a_report_goes_stops_the_check_before_anything_is_removed(self):
        outside = self.work / "outside.xml"
        outside.write_text(PASSED)
        (self.work / "candidate/build").mkdir()
        (self.work / "candidate/build/tests.xml").symlink_to(outside)
        with self.assertRaisesRegex(Blocked, "is a link or is reached through one"):
            self.green(python_project(), lambda argv: None)
        self.assertEqual((outside.read_text(), self.started[-1][0]), (PASSED, "git"), "no check started")

    def test_a_task_recorded_before_the_rename_still_gets_its_production_checks(self):
        settings = python_project()
        settings["checks"].append({"name": "PACKAGED", "argv": ["python3", "-m", "build"], "when": "production",
                                   "reports": {"package": "build/package.xml"}})
        writes = lambda argv: {"build/tests.xml": PASSED, "build/package.xml": PASSED} if argv[0] == "python3" else None
        for task, expected in (({"consumer_required": True}, ["TESTS", "PACKAGED"]), ({"consumer_required": False}, ["TESTS"]),
                               ({"production_changed": True}, ["TESTS", "PACKAGED"]), ({}, ["TESTS"])):
            with self.subTest(task):
                records = self.green(settings, writes, task={**task, "test_files": []})
                self.assertEqual([r["gate"] for r in records[1:]], expected)

    def test_a_file_two_groups_match_is_not_counted_twice(self):
        settings = python_project()
        settings["checks"][0]["reports"] = {"unit": "build/tests.xml", "all": "build/*.xml"}
        with self.assertRaisesRegex(Blocked, "build/tests.xml is counted by two groups of reports"):
            self.green(settings, lambda argv: {"build/tests.xml": PASSED} if argv[0] == "python3" else None)


class BuildFolderTest(Runs):
    """The folders a check may write in are the project's choice, not the name Maven happens to use."""

    def project(self, *folders):
        """A packaging check, then tests that use the package while the lint after them runs in a copy."""
        settings = python_project()
        settings["build_directories"] = list(folders)
        settings["checks"] = [
            {"name": "PACKAGE", "argv": ["python3", "-m", "build"], "reports": {"package": "build/package.xml"}},
            {"name": "INSTALLED", "argv": ["python3", "-m", "pytest"], "needs": "PACKAGE",
             "reports": {"tests": "build/tests.xml"}},
            {"name": "LINT", "argv": ["ruff", "check"], "reports": {"lint": "build/lint.xml"}}]
        return settings

    def writes(self, argv):
        if argv[0] == "ruff":
            return {"build/lint.xml": PASSED, "src/__pycache__/a.pyc": "compiled"}
        return {"build/package.xml": PASSED, "build/tests.xml": PASSED} if argv[0] == "python3" else None

    def test_a_check_may_write_in_the_folders_the_project_lists(self):
        (self.work / "candidate/src").mkdir()
        (self.work / "candidate/src/a.py").write_text("x = 1\n")
        records = self.green(self.project("build", "__pycache__"), self.writes)
        self.assertEqual([(r["gate"], r["passed"]) for r in records[1:]],
                         [("PACKAGE", True), ("INSTALLED", True), ("LINT", True)])

    def test_a_file_left_in_any_other_folder_stops_the_task(self):
        (self.work / "candidate/src").mkdir()
        (self.work / "candidate/src/a.py").write_text("x = 1\n")
        with self.assertRaisesRegex(Blocked, "Quality command wrote files outside build outputs"):
            self.green(self.project("build"), self.writes)  # __pycache__ is not listed

    def test_the_copy_the_later_checks_run_in_starts_without_build_output(self):
        (self.work / "candidate/build").mkdir()
        (self.work / "candidate/build/stale.xml").write_text("old")
        seen = []

        def writes(argv):
            return self.writes(argv)
        cfg, run = self.quality(self.project("build", "__pycache__"), writes)

        def watched(argv, cwd, **options):
            if argv[0] == "ruff":
                seen.append((Path(cwd).parent.name.startswith("other-checks-"), (Path(cwd) / "build/stale.xml").exists()))
            return run(argv, cwd, **options)
        with patch("factory_engine.quality.run_process", side_effect=watched), \
                patch("factory_engine.quality.java_runtimes", return_value={}), redirect_stdout(StringIO()):
            Quality(cfg).green({"production_changed": True, "test_files": []}, self.work / "candidate",
                               self.work / "evidence", self.work / "before", {})
        self.assertEqual(seen, [(True, False)], "the lint ran in a copy that held no earlier build output")


class MavenProfileTest(Runs):
    """What the Maven project required before the checks were configuration, it still requires."""

    RUNTIMES = {21: (Path("/fake/21"), "JDK 21"), 11: (Path("/fake/11"), "JDK 11")}
    REJECTION = "Kotlin 1.9.25 rejected the published 1.1.0 Kotlin metadata as expected."

    def writes(self, argv, without=()):
        if argv[0] == "mvn" and "-version" not in argv:
            return {f"{module}/target/surefire-reports/TEST-s.xml": PASSED
                    for module in ("shop-dsl", "shop-functions") if module not in without}
        if argv[0].endswith("test-consumers.sh"):
            return {f"target/consumer-tests/{mode}/surefire-reports/TEST-s.xml": PASSED
                    for mode in ("kotlin19", "kotlin21", "legacy-abi") if mode not in without}

    def run_green(self, without=(), output=REJECTION, **options):
        return self.green(maven_project(), lambda argv: self.writes(argv, without), output=output,
                          runtimes=self.RUNTIMES, **options)

    def test_both_java_versions_both_modules_and_all_three_consumers_are_required(self):
        records = {r["gate"]: r for r in self.run_green()}
        self.assertEqual([name for name in records if not name.startswith("DIFF-")],
                         ["MAVEN-JAVA-21", "CONSUMERS", "MAVEN-JAVA-11"])
        self.assertTrue(all(record["passed"] for record in records.values()))
        self.assertEqual((records["MAVEN-JAVA-21"]["jdk"], records["MAVEN-JAVA-11"]["jdk"]), ("JDK 21", "JDK 11"))
        for name in ("MAVEN-JAVA-21", "MAVEN-JAVA-11"):
            self.assertEqual(sorted(records[name]["reports"]), ["shop-dsl", "shop-functions"])
        self.assertEqual(sorted(records["CONSUMERS"]["reports"]), ["kotlin19", "kotlin21", "legacy-abi"])
        self.assertIs(records["CONSUMERS"]["expected_output"], True)
        self.assertEqual(records["CONSUMERS"]["maven_settings"], "empty user settings")
        self.assertEqual(legacy.CFG["quality"]["build_directories"], ["target"])

    def test_a_module_or_a_consumer_without_a_run_test_fails_its_check(self):
        for missing, gate in (("shop-functions", "MAVEN-JAVA-21"), ("legacy-abi", "CONSUMERS")):
            with self.subTest(missing):
                records = {r["gate"]: r for r in self.run_green(without=(missing,))}
                self.assertFalse(records[gate]["passed"])
                self.assertEqual(records[gate]["reports"][missing]["tests"], 0)

    def test_the_consumer_script_must_say_that_kotlin_1_9_rejected_the_old_metadata(self):
        records = {r["gate"]: r for r in self.run_green(output="all consumers passed")}
        self.assertEqual((records["CONSUMERS"]["passed"], records["CONSUMERS"]["expected_output"]), (False, False))
        self.assertEqual(records["CONSUMERS"]["exit_code"], 0, "its exit code alone is not the evidence")

    def test_consumers_are_not_asked_for_when_no_production_code_changes(self):
        records = self.run_green(task={"production_changed": False, "test_files": [legacy.TEST_PATH]})
        self.assertEqual([r["gate"] for r in records], ["DIFF-1", "MAVEN-JAVA-21", "MAVEN-JAVA-11"])

    def test_a_missing_jdk_is_reported_as_missing_and_fails_green(self):
        records = {r["gate"]: r for r in self.green(maven_project(), self.writes, output=self.REJECTION,
                                                    runtimes={21: self.RUNTIMES[21]})}
        self.assertEqual({key: records["MAVEN-JAVA-11"].get(key) for key in ("passed", "reason", "missing")},
                         {"passed": False, "reason": "Java 11 unavailable", "missing": True})


class EvidenceTest(unittest.TestCase):
    """The summary of a passed GREEN holds a real record to what its check is configured to prove."""

    def line(self, record):
        return Workflow.gate_line(SimpleNamespace(cfg=legacy.CFG), record, True)

    def consumers(self, **changes):
        groups = {mode: {"tests": 3} for mode in ("kotlin19", "kotlin21", "legacy-abi")}
        return {"gate": "CONSUMERS", "passed": True, "tests": 9, "reports": groups, "expected_output": True, **changes}

    def test_a_complete_record_is_summarised_with_its_groups(self):
        self.assertEqual(self.line(self.consumers()), "CONSUMERS · passed · 9 tests, 0 failed · kotlin19 3 tests · "
                                                      "kotlin21 3 tests · legacy-abi 3 tests")

    def test_a_passed_record_that_lacks_what_its_check_must_prove_is_refused(self):
        two = {mode: {"tests": 3} for mode in ("kotlin19", "kotlin21")}
        for name, record in (("a group missing", self.consumers(reports=two)),
                             ("a group without tests", self.consumers(reports={**two, "legacy-abi": {"tests": 0}})),
                             ("the required text missing", self.consumers(expected_output=False)),
                             ("no record of the required text", {k: v for k, v in self.consumers().items()
                                                                 if k != "expected_output"}),
                             ("a failure", self.consumers(failures=1)),
                             ("no reports", {"gate": "MAVEN-JAVA-21", "passed": True, "tests": 5})):
            with self.subTest(name), self.assertRaisesRegex(Blocked, "passed with missing or contradicting evidence"):
                self.line(record)


class SourceInBuildFolderTest(fast.FastFlow):
    """A check may write in a build folder, a copy leaves it out and its reports are removed there before a
    run. So nothing a task reads or changes can live in one: that is refused before the scope is approved,
    and again before a check runs for a scope that was approved under other settings."""

    def settings(self, folders):
        path = self.root / ".ai-factory/factory.toml"
        path.write_text(path.read_text().replace('build_directories = ["target"]', f"build_directories = {folders}"))

    def test_a_refinement_whose_files_are_inside_a_build_folder_is_refused(self):
        self.settings('["target", "kotlin"]')
        self.ok("new", "bug", "Keep path encoding stable")
        passing, runs = self.gates.green, []
        self.gates.green = lambda *arguments: runs.append(1) or passing(*arguments)
        code, output = self.cli("refine", "F001")
        self.assertEqual((code, runs), (1, []))
        self.assertIn("is inside a folder listed in build_directories", output)

    def test_a_source_file_outside_the_scope_but_inside_a_build_folder_stops_before_a_check_runs(self):
        # Not a file of the task, so the refinement has nothing to refuse: the workspace itself holds it.
        self.settings('["target", "generated"]')
        extra = self.root / "shop-dsl/src/main/kotlin/generated/G.kt"
        extra.parent.mkdir(parents=True)
        extra.write_text("generated\n")
        self.registered()
        passing, runs = self.gates.green, []
        self.gates.green = lambda *arguments: runs.append(1) or passing(*arguments)
        code, output = self.cli("run", "F001")
        self.assertEqual((code, runs), (1, []))
        self.assertIn("A source file is inside a folder listed in build_directories", output)


class DoctorTest(unittest.TestCase):
    def test_doctor_asks_for_the_programs_and_jdks_the_checks_name(self):
        cfg = copy.deepcopy(legacy.CFG)
        cfg["quality"] = {**python_project(), "java_versions": [], "require_all_java_versions": True,
                          "build_directories": ["build"]}
        cfg["quality"]["checks"].append({"name": "LINT", "argv": ["ruff", "check"],
                                         "reports": {"lint": "build/lint.xml"}})
        with tempfile.TemporaryDirectory() as folder, patch("factory_engine.onboarding.capabilities",
                                                            return_value={"ok": False, "detail": "not installed"}):
            found = onboarding.survey(Path(folder), cfg, {"git": "/bin/git", "python3": "/bin/python3"}.get)
            text = onboarding.doctor_text(Path(folder), found)
        self.assertEqual(found["build"], {"python3": "/bin/python3", "ruff": None, "java": {}})
        self.assertFalse(onboarding.healthy(found), "a program a check starts is missing")
        self.assertIn("ruff     MISSING · install ruff; a configured check starts it", text)
        self.assertNotIn("mvn", text)


if __name__ == "__main__":
    unittest.main()
