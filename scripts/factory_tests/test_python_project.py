"""One engine, another language: a Python project goes from a sentence to a local commit.

The repository is the fixture in fixtures/python-project: two functions, their unittest tests, and a factory.toml
that names only the project's checks, workspace and classification. Providers, roles, pipelines and every
governance document are the engine's defaults. It holds no Factory prompt file and no Factory code. The models are
fake; every build and test process is real: Git, python3 and the engine's unittest runner. No model is called.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import factory
from factory_engine.intake import HEADINGS
from factory_engine.providers import AgentResult, ProcessResult
from factory_engine.quality import Quality
from factory_engine.workflow import Workflow

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
TEST, PRODUCTION = "tests/test_calc.py", "src/calc.py"
MARKER = "[F001 regression]"
LAST_TEST = "    def test_double(self):\n        self.assertEqual(double(3), 6)\n"
REGRESSION = f'\n    def test_adds(self):\n        self.assertEqual(add(2, 2), 4, "{MARKER} sum")\n'
BUG, FIX = "    return a - b\n", "    return a + b\n"


class Models:
    """Fake agents that answer as a refiner, a test writer, a developer and a reviewer of this project would."""

    def __init__(self):
        self.cancel = Event()
        self.subscription = True
        self.claude = True
        self.stages = []
        self.prompts = {}
        self.added_test = REGRESSION  # what the test writer adds to the test file
        self.new_test_file = None     # or (path, text) of a test file it creates
        self.fix = FIX

    def invoke(self, role, model, prompt, cwd, schema):
        binding = json.loads(re.search(r"Echo these exact JSON identity fields: (.+)", prompt).group(1))
        stage = binding["stage"]
        self.stages.append(stage)
        self.prompts[stage] = prompt
        result = {**binding, "verdict": "APPROVED" if stage == "final-review" else "DELIVERED",
                  "report": "## Evidence\nSynthetic report.\n", "changes": []}
        if stage == "refine":
            result["report"] = f"# {binding['task_id']} · add subtracts\n\n" + "\n".join(
                f"## {heading}\n\nRelevant evidence or explicit scope.\n" for heading in HEADINGS)
            result["refinement"] = {
                "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "red",
                "title": "Fix add so that it adds", "paths": [PRODUCTION, TEST],
                "test_files": [self.new_test_file[0] if self.new_test_file else TEST],
                "implementation_files": [PRODUCTION], "findings": ["src/calc.py:2 subtracts"],
                "red_suite": Path(self.new_test_file[0]).stem if self.new_test_file else "test_calc"}
        elif stage == "tests":
            if self.new_test_file:
                result["changes"] = [{"path": self.new_test_file[0], "before": "", "after": self.new_test_file[1]}]
            else:
                result["changes"] = [{"path": TEST, "before": LAST_TEST, "after": LAST_TEST + self.added_test}]
        elif stage in {"implement", "correct"}:
            result["changes"] = [{"path": PRODUCTION, "before": BUG, "after": self.fix}]
        if "test_changes_required" in json.loads(schema.read_text())["required"]:
            result["test_changes_required"] = False
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), result, model["model"], {}, "fake-session")


@unittest.skipUnless(shutil.which("python3") and shutil.which("git"), "needs python3 and git on PATH")
class PythonProject(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.git("add", "-A")
        self.git("commit", "-qm", "calc as the owner wrote it")
        self.models = Models()
        self.records = []  # every check the real Quality ran, in order

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def cli(self, *argv, answer=True):
        def build(root, cfg, task, state, args):
            quality = Quality(cfg, root / cfg["factory"]["local_directory"] / "cache/checks")
            for name in ("red", "green"):
                setattr(quality, name, self.recording(getattr(quality, name)))
            return Workflow(root, cfg, task, state, self.models, quality)

        out = StringIO()
        with patch("factory.flow_for", side_effect=build), patch("factory.terminal_confirm", return_value=answer), \
                patch("factory.model_confirm", return_value=True), patch("factory.terminal_answer", return_value="y\n"), \
                patch("factory.at_terminal", return_value=False), redirect_stdout(out), redirect_stderr(out):
            code = factory.main(list(argv), self.root)
        return code, out.getvalue()

    def recording(self, run):
        def recorded(*arguments):
            found = run(*arguments)
            self.records += found
            return found
        return recorded

    def ok(self, *argv):
        code, output = self.cli(*argv)
        self.assertEqual(code, 0, output)
        return output

    def state(self):
        return json.loads((self.root / ".ai-factory/local/F001/state.json").read_text())

    def gates(self):
        return [(record["gate"], record["passed"]) for record in self.records]


class WholeFlowTest(PythonProject):
    def test_a_sentence_becomes_a_tested_local_commit_with_real_red_and_green(self):
        self.assertFalse((self.root / ".ai-factory/prompts").exists(), "the project holds no Factory prompt")
        self.assertEqual(list(self.root.rglob("factory_engine")), [], "and no Factory code")
        before = self.git("rev-parse", "HEAD")
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        self.assertEqual(self.state()["stage"], "REFINED")
        output = self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED", output)
        self.assertEqual(self.models.stages, ["refine", "tests", "implement", "final-review"], "four model calls")

        # RED: the real runner, on the candidate with the new test and without the fix.
        red, diff, green = self.records[0], self.records[1:-1], self.records[-1]
        self.assertEqual((red["gate"], red["passed"], red["exit_code"]), ("TEST-RED", True, 1))
        self.assertEqual((red["tests"], red["failures"], red["errors"], red["skipped"]), (3, 1, 0, 0))
        self.assertEqual([(d["suite"], d["test"], d["type"]) for d in red["failure_details"]],
                         [("test_calc", "CalcTest.test_adds", "AssertionError")])
        self.assertIn(MARKER, red["failure_details"][0]["message"])
        self.assertEqual(Path(red["command"][2]).name, "{engine_unittest_junit}", "recorded as the project wrote it")
        self.assertEqual(red["command"][-1], TEST, "RED ran the approved test file and nothing else")
        # GREEN: whitespace, then every test, with the fix.
        self.assertTrue(diff and all(record["gate"].startswith("DIFF-") and record["passed"] for record in diff))
        self.assertEqual((green["gate"], green["passed"], green["exit_code"]), ("UNITTEST", True, 0))
        self.assertEqual((green["tests"], green["failures"], green["errors"], green["skipped"]), (3, 0, 0, 0))
        self.assertEqual((green["jdk"], green["maven"]), (None, None), "no Java and no Maven anywhere")

        # What the models were told came from this project's settings, in the engine's wording.
        self.assertIn("test_files are .py files under tests", self.models.prompts["refine"])
        self.assertIn("(the name of the test file without .py)", self.models.prompts["refine"])
        self.assertIn(f'e.g. self.assertEqual(0, count, "{MARKER} reason")', self.models.prompts["tests"])
        for prompt in self.models.prompts.values():
            for word in ("Maven", "Kotlin", "kotlin", "Surefire", "JUnit", "src/main"):
                self.assertNotIn(word, prompt)

        # The owner's checkout is untouched until the local commit, which is a branch of its own.
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (before, ""))
        self.assertIn("Committed ", self.ok("commit", "F001"))
        self.assertEqual(self.git("rev-parse", "factory/F001^"), before)
        self.assertEqual(sorted(self.git("diff", "--name-only", before, "factory/F001").splitlines()), [PRODUCTION, TEST])
        self.assertIn("return a + b", self.git("show", f"factory/F001:{PRODUCTION}"))
        self.assertIn(MARKER, self.git("show", f"factory/F001:{TEST}"))
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("symbolic-ref", "--short", "HEAD")), (before, "main"))
        self.assertEqual(self.models.stages, ["refine", "tests", "implement", "final-review"], "the commit called no model")


class NothingElsePassesTest(PythonProject):
    """What a test writer or a developer can deliver that must not get past the real RED or the real GREEN."""

    NOTE = f'NOTE = "{MARKER}"\n'  # the marker in a string, so the controller's own text check is not what stops it

    def run_task(self):
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        code, output = self.cli("run", "F001")
        return code, output

    def test_red_is_not_satisfied_by_anything_but_an_assertion_failure_of_the_regression_test(self):
        cases = {
            "a test file that cannot be imported": {"added_test": "\n\nfrom nothing_here import missing\n" + self.NOTE},
            "a test file that cannot be parsed": {"added_test": "\n\ndef broken(:\n    pass\n" + self.NOTE},
            "a new test file without a single test": {"new_test_file": ("tests/test_adds.py", "import unittest\n" + self.NOTE)},
            "a failing assertion without the marker in its message": {
                "added_test": "\n    def test_adds(self):\n        self.assertEqual(add(2, 2), 4)\n\n\n" + self.NOTE},
            "an exception with the marker instead of an assertion": {
                "added_test": f'\n    def test_adds(self):\n        raise RuntimeError("{MARKER}")\n'},
            "a regression test marked as an expected failure": {
                "added_test": "\n    @unittest.expectedFailure" + REGRESSION},
            "a test that already passes": {
                "added_test": f'\n    def test_adds(self):\n        self.assertEqual(add(2, 0), 2, "{MARKER} sum")\n'},
        }
        for name, delivery in cases.items():
            with self.subTest(name):
                self.setUp()
                for key, value in delivery.items():
                    setattr(self.models, key, value)
                code, output = self.run_task()
                red = [record for record in self.records if record["gate"] == "TEST-RED"]
                self.assertTrue(red, output)
                self.assertFalse(any(record["passed"] for record in red), red)
                self.assertNotEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
                self.assertNotIn("implement", self.models.stages, "no developer is asked before a real RED")
                self.assertFalse([record for record in self.records if record["gate"] == "UNITTEST"], "and GREEN never ran")
                self.assertEqual(self.git("status", "--porcelain"), "", "the owner's checkout is untouched")
                self.doCleanups()

    def test_the_marker_in_a_comment_is_refused_before_red_runs(self):
        self.models.added_test = REGRESSION.replace(f'"{MARKER} sum"', f'"sum"  # {MARKER}')
        code, output = self.run_task()
        self.assertNotEqual(code, 0)
        self.assertIn("in the assertion's failure message, not in a comment", output)
        self.assertEqual(self.records, [])

    def test_green_is_not_satisfied_by_a_fix_that_does_not_fix_or_that_breaks_the_code(self):
        for name, fix in (("a change that leaves the bug", "    return a - b + 0\n"),
                          ("production code that cannot be imported", "    return a + b\n\n\nimport nothing_here\n"),
                          ("production code that cannot be parsed", "    return a + b +\n")):
            with self.subTest(name):
                self.setUp()
                self.models.fix = fix
                code, output = self.run_task()
                green = [record for record in self.records if record["gate"] == "UNITTEST"]
                self.assertTrue(self.records[0]["passed"], "RED was real")
                self.assertTrue(green and not any(record["passed"] for record in green), output)
                self.assertNotEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
                self.assertNotIn("final-review", self.models.stages, "nothing is reviewed that did not pass")
                self.assertNotIn("refs/heads/factory/F001", self.git("for-each-ref", "--format=%(refname)"))
                self.doCleanups()


if __name__ == "__main__":
    unittest.main()
