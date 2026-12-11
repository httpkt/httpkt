"""init proposes a runnable factory.toml for a Maven project and for a Python project tested with unittest.

A proposal is text and evidence. It becomes the project's settings only after a yes at a terminal, and nothing
in it is run by init. Providers are the fake codex from init_support: no test signs in or calls a model.
"""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import test_python_project as python_project
from factory_engine.core import load_config
from factory_engine.proposal import propose
from init_support import FACTORY, calls, converse, python_repository, tools

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
SHARED = ".ai-factory/factory.toml"
STOP = ("Continue to setup now?", "n")
POM = ("<project><properties><java.version>21</java.version></properties>{modules}</project>\n")
TEST_CLASS = "package demo\nimport kotlin.test.Test\nclass OrderTest {{ @Test fun works() {{}} }}\n"


def tree(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def proposal(root):
    names = sorted(str(path.relative_to(root)) for path in root.rglob("*")
                   if path.is_file() and ".git" not in path.parts and ".ai-factory" not in path.parts)
    return propose(root, names, lambda name: (root / name).read_text())


def sections(text):
    data = tomllib.loads(text)
    return {name: data[name] for name in ("quality", "workspace", "classification")}


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def loads(self, text):
        path = self.folder / "check" / "factory.toml"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        return load_config(path, include_local=False)


class ShapeTest(Folder):
    def test_the_python_fixture_gets_the_settings_its_whole_task_runs_on(self):
        root = self.folder / "calc"
        shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("build", "__pycache__", ".ai-factory"))
        found = proposal(root)
        self.assertEqual(found["shape"], "a Python project tested with unittest")
        self.assertEqual(sections(found["text"]), sections((FIXTURE / SHARED).read_text()))
        self.assertEqual(tomllib.loads(found["text"])["project"], "calc")
        self.loads(found["text"])

    def test_a_python_project_without_src_imports_from_the_top(self):
        root = tree(self.folder / "flat", {"README.md": "# flat\n", "flat/__init__.py": "X = 1\n",
                                           "tests/test_flat.py": "import unittest\n"})
        data = self.loads(proposal(root)["text"])
        self.assertIn("--path", data["quality"]["red"]["argv"])
        self.assertEqual(data["quality"]["red"]["argv"][data["quality"]["red"]["argv"].index("--path") + 1], ".")
        self.assertEqual(data["workspace"]["prefixes"], ["flat/", "tests/"])

    def test_a_one_module_maven_project(self):
        root = tree(self.folder / "shop", {"pom.xml": POM.format(modules=""), "README.md": "# shop\n",
                                           "src/main/kotlin/demo/Order.kt": "package demo\nclass Order\n",
                                           "src/test/kotlin/demo/OrderTest.kt": TEST_CLASS.format()})
        found = proposal(root)
        self.assertEqual(found["shape"], "a Maven project")
        data = self.loads(found["text"])
        self.assertEqual(data["quality"]["red"]["argv"], ["mvn", "-B", "-ntp", "clean", "test", "-Dtest={class}"])
        self.assertEqual(data["quality"]["checks"][0]["argv"], ["mvn", "-B", "-ntp", "clean", "verify"])
        self.assertEqual((data["quality"]["red"]["java"], data["quality"]["checks"][0]["java"]), (21, 21))
        self.assertEqual(data["workspace"], {"files": ["pom.xml", "README.md"], "prefixes": ["src/"]})
        self.assertEqual(data["classification"]["source_extensions"], [".kt"])
        self.assertTrue(any("<java.version>21</java.version> in pom.xml" in line for line in found["evidence"]))

    def test_a_maven_project_with_modules_names_them(self):
        modules = "<modules><module>api</module><module>core</module></modules>"
        root = tree(self.folder / "multi", {"pom.xml": POM.format(modules=modules), "api/pom.xml": "<project/>",
                                            "core/pom.xml": "<project/>",
                                            "core/src/main/java/demo/Core.java": "package demo;\nclass Core {}\n",
                                            "core/src/test/java/demo/CoreTest.java": "package demo;\nclass CoreTest {}\n"})
        data = self.loads(proposal(root)["text"])
        self.assertEqual(data["quality"]["modules"], ["api", "core"])
        self.assertIn("{module}", data["quality"]["red"]["argv"])
        self.assertEqual(sorted(data["quality"]["checks"][0]["reports"]), ["api", "core"])
        self.assertEqual(data["workspace"]["prefixes"], ["api/", "core/"])
        self.assertEqual(data["classification"]["test_directories"], ["*/src/test"])

    def test_what_is_not_verified_end_to_end_gets_no_proposal_and_a_reason(self):
        cases = {
            "pytest": ({"src/a/__init__.py": "", "tests/test_a.py": "import pytest\n"}, "its tests use pytest"),
            "top": ({"a.py": "", "tests/test_a.py": "import unittest\n"}, "modules at the top of the repository"),
            "node": ({"package.json": "{}", "index.js": ""}, "neither a Maven project nor a Python project"),
            "maven-no-tests": ({"pom.xml": POM.format(modules=""), "src/main/java/A.java": ""}, "no Kotlin or Java tests"),
        }
        for name, (files, reason) in cases.items():
            with self.subTest(name=name):
                found = proposal(tree(self.folder / name, files))
                self.assertIsInstance(found, str)
                self.assertIn(reason, found)


@unittest.skipUnless(shutil.which("git"), "needs git on PATH")
class InitTest(Folder):
    def setUp(self):
        super().setUp()
        self.bin = self.folder / "bin"
        self.env = tools(self.bin)
        self.repo = python_repository(self.folder / "calc", readme="# calc\n", agents="# Agents\n")

    def factory(self, *argv):
        done = subprocess.run([str(FACTORY), *argv], cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout + done.stderr

    def test_a_yes_at_the_terminal_writes_the_proposal_and_the_repository_can_run_tasks(self):
        code, out = converse([str(FACTORY), "init"], self.repo, self.env, [("Write this to", "y"), STOP])
        self.assertEqual(code, 0, out)
        self.assertIn("this looks like a Python project tested with unittest", out)
        self.assertIn("because: 1 test file in tests/ that import unittest", out)
        self.assertIn("Git does not ignore build/ here", out)
        self.assertIn("Factory can run complete tasks in this repository", out)
        data = load_config(self.repo / SHARED, include_local=False)
        self.assertEqual(data["quality"]["checks"][0]["name"], "UNITTEST")
        self.assertFalse((self.repo / "build").exists(), "init ran none of the commands it proposed")
        code, out = self.factory("status")
        self.assertEqual(code, 0, out)
        self.assertIn("No tasks yet", out)
        self.assertEqual(calls(self.bin, "model"), [])

    def test_anything_but_yes_keeps_the_settings_for_reading_only_and_asks_again_next_time(self):
        for answer in ("", "n"):
            with self.subTest(answer=answer):
                code, out = converse([str(FACTORY), "init"], self.repo, self.env, [("Write this to", answer), STOP])
                self.assertIn("Not accepted", out)
                self.assertIn('build_verification = "unsupported"', (self.repo / SHARED).read_text())
        code, out = converse([str(FACTORY), "init"], self.repo, self.env, [("Write this to", "yes"), STOP])
        self.assertEqual(code, 0, out)
        self.assertNotIn("build_verification", (self.repo / SHARED).read_text())

    def test_without_a_terminal_the_proposal_is_shown_and_not_accepted(self):
        code, out = self.factory("init")
        self.assertIn("Proposed .ai-factory/factory.toml, nothing written yet", out)
        self.assertIn("Not accepted: nobody can answer here", out)
        self.assertIn('build_verification = "unsupported"', (self.repo / SHARED).read_text())

    def test_settings_the_project_already_has_are_kept_and_nothing_is_proposed(self):
        own = (FIXTURE / SHARED).read_text()
        (self.repo / ".ai-factory").mkdir()
        (self.repo / SHARED).write_text(own)
        code, out = self.factory("init")
        self.assertNotIn("Proposed", out)
        self.assertEqual((self.repo / SHARED).read_text(), own)

    def test_a_repository_of_another_shape_is_told_why_and_keeps_the_reading_settings(self):
        shutil.rmtree(self.repo / "tests")
        code, out = self.factory("init")
        self.assertIn("No build and test checks are proposed for this repository: it is neither", out)
        self.assertIn('build_verification = "unsupported"', (self.repo / SHARED).read_text())


class ProposedSettingsFlowTest(python_project.WholeFlowTest):
    """The whole task of the Python project, on the settings init proposes for it instead of its own file."""

    def setUp(self):
        super().setUp()
        found = proposal(self.root)
        (self.root / SHARED).write_text(found["text"])
        self.git("commit", "-qam", "settings as init proposed them")


if __name__ == "__main__":
    unittest.main()
