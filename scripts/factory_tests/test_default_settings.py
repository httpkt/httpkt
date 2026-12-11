"""The engine's default shared settings: providers, roles, pipelines, budget and the factory's own settings.

load_config lays a project's factory.toml over scripts/factory_engine/defaults/factory.toml, and the owner's
factory.local.toml over that. A project says only what the engine cannot know: its checks, workspace and
classification. No test calls a model or a real provider CLI.
"""
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

from factory_engine.core import CONSENTS, Blocked, load_config
from init_support import FACTORY, calls, tools

DEFAULTS = SCRIPTS / "factory_engine/defaults/factory.toml"
FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
ENGINE_SECTIONS = ("default_pipeline", "budget", "factory", "providers", "roles", "pipelines")


def parsed(path):
    with path.open("rb") as source:
        return tomllib.load(source)


class Settings(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.root = self.folder / "calc"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        self.shared = self.root / ".ai-factory/factory.toml"

    def load(self, extra="", *, local=None):
        if extra:
            self.shared.write_text(self.shared.read_text() + "\n" + extra)
        if local is not None:
            (self.root / ".ai-factory/factory.local.toml").write_text(local)
        return load_config(self.shared, include_local=local is not None)


class DefaultSettingsTest(Settings):
    def test_a_minimal_project_has_only_its_own_sections_and_no_governance_documents(self):
        own = parsed(self.shared)
        self.assertEqual(sorted(own), ["classification", "default_pipeline", "project", "quality", "schema_version",
                                       "workspace"])
        self.assertEqual(sorted(path.name for path in (self.root / ".ai-factory").iterdir()),
                         [".gitignore", "factory.toml"])
        cfg = self.load()
        engine = parsed(DEFAULTS)
        for section in ("budget", "factory", "providers", "roles", "pipelines"):
            with self.subTest(section=section):
                self.assertEqual(cfg[section], engine[section])
        self.assertEqual((cfg["default_pipeline"], cfg["project"]), ("fast", "calc"), "the project's own values win")

    def test_httpkts_settings_are_exactly_the_ones_its_own_file_names(self):
        for path in (ROOT / ".ai-factory/factory.toml", ROOT / ".ai-factory/profiles/factory-engine/factory.toml"):
            own, cfg = parsed(path), load_config(path, include_local=False)
            for section in ENGINE_SECTIONS:
                with self.subTest(path=path.parent.name, section=section):
                    self.assertEqual(cfg[section], own[section])

    def test_a_project_changes_one_value_of_a_table_and_keeps_the_rest(self):
        cfg = self.load('[roles.developer]\nmodel = "gpt-6.2-mini"\n\n[factory]\ntimeout_seconds = 600\n')
        engine = parsed(DEFAULTS)
        self.assertEqual(cfg["roles"]["developer"], {**engine["roles"]["developer"], "model": "gpt-6.2-mini"})
        self.assertEqual(cfg["roles"]["architect"], engine["roles"]["architect"])
        self.assertEqual(cfg["factory"], {**engine["factory"], "timeout_seconds": 600})

    def test_the_personal_file_is_laid_over_the_defaults_and_the_project(self):
        cfg = self.load('[roles.developer]\nmodel = "gpt-6.2-mini"\n',
                        local='[roles.developer]\nmodel = "gpt-6.2-nano"\n')
        self.assertEqual(cfg["roles"]["developer"]["model"], "gpt-6.2-nano")
        self.assertEqual(cfg["roles"]["developer"]["provider"], parsed(DEFAULTS)["roles"]["developer"]["provider"])

    def test_a_project_value_is_still_checked_as_before(self):
        with self.assertRaises(Blocked):
            self.load('[budget]\nallow_api_keys = true\n')
        self.shared.write_text(self.shared.read_text().replace('project = "calc"',
                                                               'project = "calc"\n\n[factory]\nclaude_authorized = true'))
        with self.assertRaises(Blocked) as raised:
            self.load()
        self.assertIn("consent to use a subscription is personal", str(raised.exception))

    def test_checks_workspace_and_classification_have_no_default_and_are_named_when_missing(self):
        text = self.shared.read_text()
        self.shared.write_text(text[:text.index("[workspace]")] + text[text.index("[classification]"):])
        with self.assertRaises(Blocked) as raised:
            self.load()
        self.assertIn("Add [workspace] to factory.toml", str(raised.exception))

    def test_the_defaults_hold_nothing_only_a_project_or_its_owner_can_say(self):
        engine = parsed(DEFAULTS)
        self.assertEqual(set(engine) & {"schema_version", "project", "quality", "workspace", "classification",
                                        "tasks", "display"}, set())
        self.assertEqual(set(engine["factory"]) & set(CONSENTS), set())


@unittest.skipUnless(shutil.which("git"), "needs git on PATH")
class MinimalProjectCommandsTest(Settings):
    """doctor and models in a Git repository whose factory.toml has only the project's own sections."""

    def setUp(self):
        super().setUp()
        self.bin = self.folder / "bin"
        self.env = tools(self.bin)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, env=self.env)

    def factory(self, *argv):
        done = subprocess.run([str(FACTORY), *argv], cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout + done.stderr

    def test_doctor_and_models_work_and_call_no_model(self):
        code, out = self.factory("doctor")
        self.assertEqual(code, 0, out)
        self.assertIn("Pipelines, the steps a task goes through: fast, standard", out)
        code, out = self.factory("models")
        self.assertEqual(code, 0, out)
        roles = parsed(DEFAULTS)["roles"]
        for role in ("refiner", "developer", "code_reviewer"):
            with self.subTest(role=role):
                self.assertIn(roles[role]["model"], out)
        self.assertEqual(calls(self.bin, "model"), [])


if __name__ == "__main__":
    unittest.main()
