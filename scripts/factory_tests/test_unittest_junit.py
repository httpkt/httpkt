"""The unittest runner a Python project's checks can use, run for real, and what RED and GREEN make of it.

Every test here starts the runner as its own process with this Python, in a small project in a scratch
folder: no model, no network, no fake report. The verdict tests then give the report to the same
Quality code that judges httpkt's Maven runs.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
import xml.etree.ElementTree as ET

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from factory_engine.core import ENGINE, ENGINE_FILES, Blocked, engine_argv, quality_checks
from factory_engine.quality import Quality, junit

RUNNER = ENGINE / "unittest_junit.py"
MARKER = "[F001 regression]"
PRODUCTION = "def add(a, b):\n    return a - b\n"  # the bug the regression test is about
FIXED = "def add(a, b):\n    return a + b\n"
HEAD = "import unittest\nfrom calc import add\n\n\nclass CalcTest(unittest.TestCase):\n"
KEPT = "    def test_zero_is_neutral(self):\n        self.assertEqual(add(2, 0), 2)\n"
REGRESSION = f'    def test_adds(self):\n        self.assertEqual(add(2, 2), 4, "{MARKER} sum")\n'


def body(text):
    return textwrap.indent(textwrap.dedent(text), "    ")


class Project(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "project"
        (self.root / "src").mkdir(parents=True)
        (self.root / "tests").mkdir()
        (self.root / "src/calc.py").write_text(PRODUCTION)
        self.evidence = Path(folder.name) / "evidence"

    def write_tests(self, text, name="test_calc.py"):
        (self.root / "tests" / name).write_text(text)

    def run_runner(self, *arguments):
        result = subprocess.run([sys.executable, "-B", str(RUNNER), "--output", "build/report.xml", "--path", "src",
                                 *arguments], cwd=self.root, capture_output=True, text=True, timeout=60)
        report = self.root / "build/report.xml"
        return result, junit([report]) if report.is_file() else None


class RunnerTest(Project):
    def test_it_is_one_file_that_imports_nothing_but_the_standard_library(self):
        source = RUNNER.read_text()
        self.assertNotIn("factory_engine", source.replace("unittest_junit.py", ""))
        imported = {line.split()[1].split(".")[0] for line in source.splitlines() if line.startswith(("import ", "from "))}
        self.assertLessEqual(imported, set(sys.stdlib_module_names))
        # Started by path with any Python, from the project's folder: the engine is not on its import path.
        alone = subprocess.run([sys.executable, "-I", "-B", str(RUNNER), "--help"], cwd=self.root, capture_output=True,
                               text=True, timeout=60)
        self.assertEqual((alone.returncode, "--discover" in alone.stdout), (0, True))

    def test_passing_tests_end_with_zero_and_are_counted(self):
        self.write_tests(HEAD + KEPT)
        result, (counts, failures) = self.run_runner("tests/test_calc.py")
        self.assertEqual((result.returncode, counts, failures),
                         (0, {"tests": 1, "failures": 0, "errors": 0, "skipped": 0}, []))

    def test_an_assertion_is_a_failure_and_an_exception_is_an_error_each_with_its_test_and_message(self):
        self.write_tests(HEAD + KEPT + REGRESSION + body('''
            def test_explodes(self):
                raise RuntimeError("no connection")
        '''))
        result, (counts, failures) = self.run_runner("tests/test_calc.py")
        self.assertEqual((result.returncode, counts), (1, {"tests": 3, "failures": 1, "errors": 1, "skipped": 0}))
        found = {item["test"]: (item["suite"], item["kind"], item["type"], item["message"]) for item in failures}
        self.assertEqual(found["CalcTest.test_adds"], ("test_calc", "failure", "AssertionError", f"0 != 4 : {MARKER} sum"))
        self.assertEqual(found["CalcTest.test_explodes"], ("test_calc", "error", "RuntimeError", "no connection"))
        text = ET.parse(self.root / "build/report.xml").getroot().find(".//failure").text
        self.assertIn("Traceback", text, "the evidence keeps where it failed")

    def test_each_failing_subtest_is_its_own_failure_and_a_test_whose_subtests_pass_counts_once(self):
        self.write_tests(HEAD + body(f'''
            def test_adds_each(self):
                for n in (0, 1, 2):
                    with self.subTest(n=n):
                        self.assertEqual(add(n, n), 2 * n, "{MARKER} n")

            def test_all_pass(self):
                for n in (0, 1):
                    with self.subTest(n=n):
                        self.assertEqual(add(n, 0), n)
        '''))
        result, (counts, failures) = self.run_runner("tests/test_calc.py")
        self.assertEqual((result.returncode, counts), (1, {"tests": 3, "failures": 2, "errors": 0, "skipped": 0}))
        self.assertEqual(sorted(item["test"] for item in failures),
                         ["CalcTest.test_adds_each (n=1)", "CalcTest.test_adds_each (n=2)"])

    def test_a_skip_and_an_expected_failure_are_skipped_and_an_unexpected_success_is_an_error(self):
        self.write_tests(HEAD + KEPT + body('''
            @unittest.skip("not on this machine")
            def test_skipped(self):
                self.fail("never runs")

            @unittest.expectedFailure
            def test_known_bug(self):
                self.assertEqual(add(2, 2), 4)

            @unittest.expectedFailure
            def test_said_to_fail(self):
                self.assertEqual(add(2, 0), 2)
        '''))
        result, (counts, failures) = self.run_runner("tests/test_calc.py")
        self.assertEqual((result.returncode, counts), (1, {"tests": 4, "failures": 0, "errors": 1, "skipped": 2}))
        self.assertEqual([(item["test"], item["kind"], item["type"]) for item in failures],
                         [("CalcTest.test_said_to_fail", "error", "UnexpectedSuccess")])

    def test_a_file_that_cannot_be_imported_or_parsed_is_an_error_in_the_report_and_never_silence(self):
        for name, text, kind in (("an import that fails", "import nothing_here\n", "ModuleNotFoundError"),
                                 ("a syntax error", "def broken(:\n", "SyntaxError"),
                                 ("a failing setUpClass", HEAD + KEPT + body('''
                                     @classmethod
                                     def setUpClass(cls):
                                         raise ValueError("no fixture")
                                 '''), "no fixture")):
            with self.subTest(name):
                self.write_tests(text)
                result, (counts, failures) = self.run_runner("tests/test_calc.py")
                self.assertEqual((result.returncode, counts["errors"], counts["failures"]), (1, 1, 0))
                self.assertEqual((failures[0]["suite"], failures[0]["kind"]), ("test_calc", "error"))
                self.assertIn(kind, failures[0]["message"] + result.stdout)
        result, (counts, failures) = self.run_runner("tests/missing.py")
        self.assertEqual((result.returncode, counts["errors"], failures[0]["type"]), (1, 1, "FileNotFoundError"))

    def test_no_test_at_all_is_never_a_success(self):
        self.write_tests("import unittest\n")
        for arguments in (["tests/test_calc.py"], ["--discover", "tests"], ["--discover", "tests", "--pattern", "none*.py"]):
            with self.subTest(arguments):
                result, (counts, _) = self.run_runner(*arguments)
                self.assertEqual((result.returncode, counts["tests"]), (5, 0))
                self.assertIn("NO TESTS RAN", result.stdout)

    def test_discovery_runs_every_file_and_names_each_suite_after_its_file(self):
        self.write_tests(HEAD + KEPT)
        (self.root / "tests/unit").mkdir()
        (self.root / "tests/unit/__init__.py").write_text("")
        self.write_tests(HEAD.replace("CalcTest", "MoreTest") + REGRESSION, "unit/test_more.py")
        result, (counts, failures) = self.run_runner("--discover", "tests")
        self.assertEqual((result.returncode, counts["tests"], [item["suite"] for item in failures]),
                         (1, 2, ["unit.test_more"]))
        names = [suite.attrib["name"] for suite in ET.parse(self.root / "build/report.xml").getroot()]
        self.assertEqual(sorted(names), ["test_calc", "unit.test_more"])


class JobsTest(Project):
    """--jobs N: one process per test file, N at a time, and the same report as one process gives."""

    def several_files(self):
        self.write_tests(HEAD + KEPT + REGRESSION)
        self.write_tests(HEAD.replace("CalcTest", "OtherTest") + KEPT + body("""
            def test_explodes(self):
                raise RuntimeError("boom")

            @unittest.skip("later")
            def test_skipped(self):
                pass
        """), "test_other.py")
        (self.root / "tests/unit").mkdir()
        (self.root / "tests/unit/__init__.py").write_text("")
        self.write_tests(HEAD.replace("CalcTest", "UnitTest") + KEPT, "unit/test_calc.py")  # the same file name again
        (self.root / "tests/data").mkdir()  # not a package: discovery does not look inside
        self.write_tests("raise SystemExit('never imported')\n", "data/test_fixture.py")

    def cases(self):
        """Every test in the report with its suite, kind, type and message: all but the times."""
        found = []
        for suite in ET.parse(self.root / "build/report.xml").getroot():
            for case in suite:
                kind = next((child for child in case), None)
                found.append((suite.attrib["name"], case.attrib["name"], getattr(kind, "tag", "passed"),
                              getattr(kind, "attrib", {}).get("type"), getattr(kind, "attrib", {}).get("message")))
        return found

    def test_the_report_is_the_same_as_from_one_process(self):
        self.several_files()
        alone, (counts, failures) = self.run_runner("--discover", "tests")
        expected = self.cases()
        self.assertEqual((alone.returncode, counts), (1, {"tests": 6, "failures": 1, "errors": 1, "skipped": 1}))
        for jobs in ("2", "0"):
            with self.subTest(jobs=jobs):
                (self.root / "build/report.xml").unlink()
                together, (counts_together, failures_together) = self.run_runner("--discover", "tests", "--jobs", jobs)
                self.assertEqual((together.returncode, counts_together), (alone.returncode, counts), together.stderr)
                self.assertEqual(sorted(self.cases()), sorted(expected))
                self.assertEqual(sorted(map(str, failures_together)), sorted(map(str, failures)))
                self.assertIn("Ran 6 tests: 2 failed or in error, 1 skipped.", together.stdout)
                self.assertIn("--- test_other.py (exit code 1)", together.stderr, "what a failing file printed is kept")

    def test_nothing_but_the_report_is_written_in_the_project_and_only_when_the_tests_are_done(self):
        # The Factory tests read their repository's Git status: parts of the report that came and went in the
        # project made tests in another process fail, though nothing they tested had changed.
        self.write_tests(HEAD + KEPT)
        self.write_tests(textwrap.dedent("""
            import os
            import unittest


            class SeenTest(unittest.TestCase):
                def test_the_report_folder_is_empty_while_tests_run(self):
                    self.assertEqual(os.listdir("build"), [])
        """), "test_seen.py")
        result, (counts, failures) = self.run_runner("--discover", "tests", "--jobs", "2")
        self.assertEqual((result.returncode, counts["tests"], failures), (0, 2, []), result.stderr)
        self.assertEqual([path.name for path in (self.root / "build").iterdir()], ["report.xml"])

    def test_a_package_that_chooses_its_own_tests_is_not_split(self):
        # Split by file, the tests such a package adds from elsewhere would run in no process, and pass unseen.
        self.write_tests(HEAD + KEPT)
        (self.root / "tests/unit").mkdir()
        self.write_tests("import unittest\n\n\nclass ChosenTest(unittest.TestCase):\n"
                         "    def test_chosen(self):\n        self.assertTrue(True)\n", "unit/chosen.py")
        (self.root / "tests/unit/__init__.py").write_text(
            "import unittest\nfrom . import chosen\n\n\ndef load_tests(loader, tests, pattern):\n"
            "    return loader.loadTestsFromModule(chosen)\n")
        alone, (counts, _) = self.run_runner("--discover", "tests")
        together, (counts_together, _) = self.run_runner("--discover", "tests", "--jobs", "2")
        self.assertEqual((alone.returncode, counts["tests"]), (0, 2))
        self.assertEqual((together.returncode, counts_together), (0, counts))
        self.assertIn("defines load_tests: every test runs in this process", together.stdout)

    def test_a_file_whose_process_ends_without_a_report_is_an_error_of_that_file(self):
        # In one process such a file ends the whole run with no report at all. Here the other files still count.
        self.write_tests(HEAD + KEPT)
        self.write_tests("import os\nos._exit(3)\n", "test_gone.py")
        result, (counts, failures) = self.run_runner("--discover", "tests", "--jobs", "2")
        self.assertEqual((result.returncode, counts), (1, {"tests": 2, "failures": 0, "errors": 1, "skipped": 0}))
        (failure,) = failures
        self.assertEqual((failure["suite"], failure["type"], failure["message"]),
                         ("test_gone", "ProcessEnded", "exit code 3"))
        self.assertIn("ERROR: test_gone · (the test process ended without a report): exit code 3", result.stdout)

    def test_no_test_at_all_is_never_a_success_with_jobs_either(self):
        self.write_tests("import unittest\n")
        for arguments in (["--discover", "tests"], ["--discover", "tests", "--pattern", "none*.py"]):
            with self.subTest(arguments):
                result, (counts, _) = self.run_runner(*arguments, "--jobs", "2")
                self.assertEqual((result.returncode, counts["tests"]), (5, 0))
                self.assertIn("NO TESTS RAN", result.stdout)

    def test_jobs_go_with_a_folder_and_are_not_negative(self):
        self.write_tests(HEAD + KEPT)
        for arguments in (["--jobs", "2", "tests/test_calc.py"], ["--discover", "tests", "--jobs", "-1"]):
            with self.subTest(arguments):
                result, report = self.run_runner(*arguments)
                self.assertEqual((result.returncode, report), (2, None))
                self.assertIn("--jobs N goes with --discover DIR", result.stderr)


class EnginePathTest(unittest.TestCase):
    """{engine_unittest_junit} is the runner of the engine that runs the task, wherever the project is."""

    def settings(self, **red):
        return {"diff": ["git", "diff", "--check"], "build_directories": ["build"],
                "red": {"argv": ["python3", "-B", "{engine_unittest_junit}", "--output", "build/red.xml", "{test_file}"],
                        "reports": "build/red.xml", **red},
                "checks": [{"name": "TESTS", "reports": {"tests": "build/tests.xml"},
                            "argv": ["python3", "-B", "{engine_unittest_junit}", "--output", "build/tests.xml",
                                     "--discover", "tests"]}]}

    def test_the_placeholder_is_one_whole_argument_and_becomes_a_path_into_the_running_engine(self):
        quality_checks(self.settings())
        started = engine_argv(["python3", "{engine_unittest_junit}", "--output", "build/t.xml"])
        self.assertEqual(Path(started[1]), SCRIPTS / "factory_engine/unittest_junit.py")
        self.assertTrue(Path(started[1]).is_file())
        self.assertEqual(set(ENGINE_FILES.values()), {"unittest_junit.py"}, "a fixed list, never a path a project wrote")

    def test_a_project_cannot_point_the_placeholder_anywhere_else(self):
        for argv in (["{engine_unittest_junit}"], ["python3", "{engine_unittest_junit}/../core.py"],
                     ["python3", "--runner={engine_unittest_junit}"], ["python3", "{engine_core}"],
                     ["python3", "{engine_unittest_junit}{test_file}"]):
            for where in ("red", "check"):
                with self.subTest(argv=argv, where=where):
                    settings = self.settings()
                    (settings["red"] if where == "red" else settings["checks"][0])["argv"] = argv
                    with self.assertRaisesRegex(Blocked, "a file of the engine is one whole argument"):
                        quality_checks(settings)

    def test_the_texts_for_the_models_are_short_plain_lines(self):
        quality_checks(self.settings(suite="the test file's name without .py", assertion="a unittest assert method",
                                     example='self.assertEqual(0, count, "{marker} reason")'))
        for key, value in (("suite", "x" * 201), ("assertion", "two\nlines"), ("example", "uses ${other}"),
                           ("suite", "{marker}"), ("assertion", "")):
            with self.subTest(key=key, value=value[:20]):
                with self.assertRaisesRegex(Blocked, "red: "):
                    quality_checks(self.settings(**{key: value}))


class VerdictTest(Project):
    """RED and GREEN on real runs: only an assertion failure of the approved regression test is a RED."""

    TASK = {"test_files": ["tests/test_calc.py"], "red_suite": "test_calc", "red_marker": MARKER,
            "production_changed": True}

    def cfg(self):
        python = [sys.executable, "-B", "{engine_unittest_junit}", "--path", "src"]
        return {"factory": {"timeout_seconds": 60, "heartbeat_seconds": 15},
                "quality": {"diff": ["git", "diff", "--check"], "build_directories": ["build"], "java_versions": [],
                            "red": {"argv": [*python, "--output", "build/red.xml", "{test_file}"],
                                    "reports": "build/red.xml", "failure_types": ["AssertionError"]},
                            "checks": [{"name": "TESTS", "reports": {"tests": "build/tests.xml"},
                                        "argv": [*python, "--output", "build/tests.xml", "--discover", "tests"]}]}}

    def red(self, text, task=None):
        self.write_tests(text)
        with redirect_stdout(StringIO()):
            record, = Quality(self.cfg()).red(task or self.TASK, self.root, self.evidence)
        return record

    def green(self, text, production=FIXED):
        self.write_tests(text)
        (self.root / "src/calc.py").write_text(production)
        before = self.root.parent / "before"
        before.mkdir(exist_ok=True)
        with redirect_stdout(StringIO()):
            return Quality(self.cfg()).green(self.TASK, self.root, self.evidence, before, {})[-1]

    def test_an_assertion_failure_with_the_marker_in_the_approved_test_file_is_red(self):
        record = self.red(HEAD + KEPT + REGRESSION)
        self.assertEqual((record["passed"], record["tests"], record["failures"], record["errors"]), (True, 2, 1, 0))
        self.assertEqual(record["failure_details"][0]["test"], "CalcTest.test_adds")
        self.assertIn(MARKER, record["failure_details"][0]["message"])
        self.assertTrue((self.evidence / "red-xml/red.xml").is_file(), "the report is kept as evidence")

    def test_failing_subtests_with_the_marker_are_red(self):
        record = self.red(HEAD + KEPT + body(f'''
            def test_adds_each(self):
                for n in (1, 2):
                    with self.subTest(n=n):
                        self.assertEqual(add(n, n), 2 * n, "{MARKER} n")
        '''))
        self.assertEqual((record["passed"], record["failures"]), (True, 2))

    def test_nothing_else_is_red(self):
        expected = HEAD + KEPT + body('''
            @unittest.expectedFailure
            def test_adds(self):
                self.assertEqual(add(2, 2), 4, "MARKER sum")
        ''').replace("MARKER", MARKER)
        cases = {
            "every test passes": HEAD + KEPT,
            "no marker in the failure message": HEAD + KEPT + REGRESSION.replace(MARKER, "sum is wrong"),
            "the marker only in a comment": HEAD + KEPT + REGRESSION.replace(f'"{MARKER} sum"', '"sum"  # ' + MARKER),
            "an exception instead of an assertion": HEAD + KEPT + f'    def test_adds(self):\n        raise RuntimeError("{MARKER}")\n',
            "an expected failure": expected,
            "an unexpected success": expected.replace("add(2, 2), 4", "add(2, 0), 2"),
            "a regression test beside a skipped one": HEAD + KEPT + REGRESSION + '    @unittest.skip("later")\n    def test_more(self):\n        pass\n',
            "an import that fails": f"import nothing_here  # {MARKER}\n",
            "a syntax error": f'def broken(:  # "{MARKER}"\n',
            "no test at all": f'import unittest\nMARK = "{MARKER}"\n',
            "only the regression test and nothing that still passes": HEAD + REGRESSION,
            "an old test that fails too": HEAD + REGRESSION + "    def test_old(self):\n        self.assertEqual(add(1, 1), 2)\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                record = self.red(text)
                self.assertFalse(record["passed"], record)
        with self.subTest("a failure in a file the task did not approve"):
            self.write_tests(HEAD.replace("CalcTest", "OtherTest") + KEPT + REGRESSION, "test_other.py")
            with self.assertRaisesRegex(Blocked, "exactly one approved test file"):
                self.red(HEAD + KEPT, {**self.TASK, "red_suite": "test_other"})

    def test_red_does_not_read_a_report_left_by_an_earlier_run(self):
        self.assertTrue(self.red(HEAD + KEPT + REGRESSION)["passed"])
        stale = (self.root / "build/red.xml").read_bytes()
        # The next command writes nothing at all: what the earlier run left must not stand in for it.
        cfg = self.cfg()
        cfg["quality"]["red"]["argv"] = [sys.executable, "-c", "raise SystemExit(1)"]
        (self.root / "build/red.xml").write_bytes(stale)
        with redirect_stdout(StringIO()):
            record, = Quality(cfg).red(self.TASK, self.root, self.evidence)
        self.assertEqual((record["passed"], record["tests"], (self.root / "build/red.xml").exists()), (False, 0, False))

    def test_green_needs_every_test_to_pass_for_real(self):
        self.assertEqual((lambda r: (r["gate"], r["passed"], r["tests"]))(self.green(HEAD + KEPT + REGRESSION)),
                         ("TESTS", True, 2))
        cases = {
            "the bug is still there": (HEAD + KEPT + REGRESSION, PRODUCTION),
            "an unexpected success": (HEAD + KEPT + "    @unittest.expectedFailure\n" + REGRESSION, FIXED),
            "an import that fails": ("import nothing_here\n", FIXED),
            "a syntax error": ("def broken(:\n", FIXED),
            "no test at all": ("import unittest\n", FIXED),
        }
        for name, (text, production) in cases.items():
            with self.subTest(name):
                self.assertFalse(self.green(text, production)["passed"])

    def test_green_does_not_read_a_report_left_by_an_earlier_run(self):
        self.assertTrue(self.green(HEAD + KEPT + REGRESSION)["passed"])
        stale = (self.root / "build/tests.xml").read_bytes()
        cfg = self.cfg()
        cfg["quality"]["checks"][0]["argv"] = [sys.executable, "-c", "pass"]  # ends with 0 and writes no report
        (self.root / "build/tests.xml").write_bytes(stale)
        with redirect_stdout(StringIO()):
            record = Quality(cfg).green(self.TASK, self.root, self.evidence, self.root.parent / "before", {})[-1]
        self.assertEqual((record["passed"], record["tests"]), (False, 0))


if __name__ == "__main__":
    unittest.main()
