"""httpkt's own use of the engine: its settings and the self-hosting profile load, and say every value themselves.

These tests read this repository's .ai-factory folder, so they stay with httpkt. The engine's own suite in
scripts/factory_tests uses the fixture projects there and runs without this repository.
"""
from pathlib import Path
import sys
import tomllib
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

from factory_engine.core import load_config

ENGINE_SECTIONS = ("default_pipeline", "budget", "factory", "providers", "roles", "pipelines")
SETTINGS = (ROOT / ".ai-factory/factory.toml", ROOT / ".ai-factory/profiles/factory-engine/factory.toml")


class HttpktSettingsTest(unittest.TestCase):
    def test_the_settings_load_and_are_exactly_the_ones_the_files_name(self):
        for path in SETTINGS:
            with path.open("rb") as source:
                own = tomllib.load(source)
            cfg = load_config(path, include_local=False)
            for section in ENGINE_SECTIONS:
                with self.subTest(path=path.parent.name, section=section):
                    self.assertEqual(cfg[section], own[section])


if __name__ == "__main__":
    unittest.main()
