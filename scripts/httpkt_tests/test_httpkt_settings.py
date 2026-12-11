"""httpkt's own use of Verrun: its settings load, and say every value themselves.

Verrun is a tool of its own, https://github.com/verrun-dev/verrun, and is not part of this repository. This
test needs it installed for the Python that runs the test, as the workflow does; without it the test is
skipped and says so.
"""
from pathlib import Path
import tomllib
import unittest

try:
    from verrun.core import load_config
except ImportError:
    load_config = None

SETTINGS = Path(__file__).resolve().parents[2] / ".verrun/verrun.toml"
ENGINE_SECTIONS = ("default_pipeline", "budget", "verrun", "providers", "roles", "pipelines")


@unittest.skipIf(load_config is None, "Verrun is not installed: pipx or pip install git+https://github.com/verrun-dev/verrun.git")
class HttpktSettingsTest(unittest.TestCase):
    def test_the_settings_load_and_are_exactly_the_ones_the_file_names(self):
        with SETTINGS.open("rb") as source:
            own = tomllib.load(source)
        cfg = load_config(SETTINGS, include_local=False)
        for section in ENGINE_SECTIONS:
            with self.subTest(section=section):
                self.assertEqual(cfg[section], own[section])


if __name__ == "__main__":
    unittest.main()
