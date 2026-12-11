"""Verrun as an installed package: its version, its command name, the folder it runs from and old settings.

The engine must not care where its files lie: the same files in another folder are the same engine, with the
same identity and the same guarded hashes, which is what makes an installed wheel equal to the source checkout.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from init_support import ROOT, VERRUN

PACKAGE = ROOT / "src/verrun"
PROBE = ("import json, verrun; from verrun import metrics, rules, prompts; "
         "print(json.dumps([verrun.__version__, metrics.engine_identity(), rules.guarded_sources()]))")


class PackageTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.folder), "LANG": "en_US.UTF-8"}

    def python(self, *args, path, cwd=None):
        return subprocess.run([sys.executable, "-B", "-P", *args], cwd=cwd or self.folder, capture_output=True,
                              text=True, env={**self.env, "PYTHONPATH": str(path)}, timeout=60)

    def repository(self, name):
        repo = self.folder / name
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        return repo

    def test_the_version_is_the_packages_and_the_installed_command_is_named_verrun(self):
        done = self.python("-m", "verrun", "--version", path=ROOT / "src")
        self.assertEqual((done.returncode, done.stdout), (0, "verrun 0.1.0\n"), done.stderr)
        usage = self.python("-m", "verrun", "--help", path=ROOT / "src").stdout
        self.assertIn("usage: verrun COMMAND", usage)
        self.assertNotIn("./verrun", usage, "an installed command is not started from a checkout")
        self.assertIn("usage: ./verrun COMMAND", subprocess.run([str(VERRUN), "--help"], cwd=ROOT, capture_output=True,
                                                             text=True, env=self.env).stdout)

    def test_the_same_files_in_another_folder_are_the_same_engine(self):
        copy = self.folder / "elsewhere/lib"
        shutil.copytree(PACKAGE, copy / "verrun", ignore=shutil.ignore_patterns("__pycache__"))
        here, there = (self.python("-c", PROBE, path=path) for path in (ROOT / "src", copy))
        self.assertEqual(there.returncode, 0, there.stderr)
        self.assertEqual(here.stdout, there.stdout, "identity and guarded hashes follow content, not location")

    def test_a_package_named_verrun_in_the_folder_you_stand_in_is_never_run(self):
        # Regression: python3 -m searched the current folder first, so a repository holding a folder named
        # verrun ran that folder's code instead of the engine.
        repo = self.repository("project")
        (repo / "verrun").mkdir()
        (repo / "verrun/__init__.py").write_text("raise SystemExit('the repository ran as the engine')\n")
        (repo / "verrun/__main__.py").write_text("")
        done = subprocess.run([str(VERRUN), "--version"], cwd=repo, capture_output=True, text=True, env=self.env)
        self.assertEqual((done.returncode, done.stdout), (0, "verrun 0.1.0\n"), done.stderr)

    def test_settings_under_the_earlier_name_are_refused_and_left_alone(self):
        repo = self.repository("old")
        (repo / ".ai-factory").mkdir()
        (repo / ".ai-factory/factory.toml").write_text('schema_version = 2\nproject = "old"\n')
        (repo / "README.md").write_text("# old\n")
        before = sorted((path.relative_to(repo).as_posix(), path.read_bytes() if path.is_file() else None)
                        for path in repo.rglob("*") if ".git" not in path.relative_to(repo).parts)
        for command in (["init"], ["setup"], ["doctor"], ["status"], ["new", "Add a thing"]):
            with self.subTest(command=command[0]):
                done = subprocess.run([str(VERRUN), *command], cwd=repo, capture_output=True, text=True,
                                      env=self.env, stdin=subprocess.DEVNULL, timeout=60)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("settings from Factory, the earlier name of Verrun, in .ai-factory/", done.stderr)
                self.assertIn("Approvals and open tasks do not carry over", done.stderr)
                self.assertIn("git mv .ai-factory .verrun", done.stderr)
        after = sorted((path.relative_to(repo).as_posix(), path.read_bytes() if path.is_file() else None)
                       for path in repo.rglob("*") if ".git" not in path.relative_to(repo).parts)
        self.assertEqual(after, before, "nothing was written, moved or reinterpreted")

    def test_a_moved_repository_is_an_ordinary_verrun_repository(self):
        repo = self.repository("moved")
        (repo / ".verrun").mkdir()
        (repo / ".verrun/verrun.toml").write_text('schema_version = 2\nproject = "moved"\nbuild_verification = "unsupported"\n')
        done = subprocess.run([str(VERRUN), "status"], cwd=repo, capture_output=True, text=True, env=self.env,
                              stdin=subprocess.DEVNULL, timeout=60)
        self.assertNotIn("earlier name", done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
