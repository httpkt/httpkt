"""httpkt's own use of Verrun: its settings and the self-hosting profile load, and say every value themselves.

These tests read this repository's .verrun folder, so they stay with httpkt. Verrun's own suite in
verrun/tests uses the fixture projects there and runs without this repository.
"""
from pathlib import Path
import sys
import tomllib
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
sys.path.insert(0, str(ROOT / "verrun/src"))

from verrun.core import load_config

ENGINE_SECTIONS = ("default_pipeline", "budget", "verrun", "providers", "roles", "pipelines")
SETTINGS = (ROOT / ".verrun/verrun.toml", ROOT / ".verrun/profiles/verrun-engine/verrun.toml")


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
