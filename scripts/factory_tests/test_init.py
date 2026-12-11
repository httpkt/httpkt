"""factory init and the setup that follows it, through the real CLI wherever a person would use it.

Every provider is the fake codex from init_support on a PATH without real CLIs: no test signs in anywhere or
calls a model. The repositories are temporary folders outside this checkout, which must not change.
"""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import init_support as support
from init_support import FACTORY, INTERRUPT, ROOT, calls, python_repository, tools
from factory_engine import initialize, onboarding
from factory_engine.core import Blocked, load_config


def converse(argv, cwd, environment, answers, timeout=60, interrupt_when=None):
    """These tests are about documents, settings and setup. Where init proposes build checks for the Python
    project they use, the proposal is declined, which leaves the reading-only settings they are written for.
    test_proposal.py covers the proposal."""
    return support.converse(argv, cwd, environment, answers, timeout, interrupt_when,
                            whenever=[("Write this to .ai-factory/factory.toml?", "n")])

DRAFT_BOTH = [("Draft now or write yourself?", "d"), ("Model: ", "1"),
              ("Remember", "y"), ("Run this model call?", "y")]
STOP = ("Continue to setup now?", "n")  # init is complete: the owner stops there


# These tests also run where Factory's folder is no Git checkout: in the copy of a candidate that a check
# runs in when Factory works on its own engine. What Git would say is then read from the files themselves.
CHECKOUT = (ROOT / ".git").exists()
NOT_SOURCE = {"local", "build", "__pycache__", "factory.local.toml", ".DS_Store"}


def engine_files(*names):
    """The files of this checkout under the given names: what Git tracks, or every source file of an export."""
    if CHECKOUT:
        return subprocess.run(["git", "ls-files", *names], cwd=ROOT, capture_output=True, text=True,
                              check=True).stdout.split()
    found = []
    for name in names:
        start = ROOT / name
        paths = [start] if start.is_file() else sorted(start.rglob("*")) if start.is_dir() else []
        found += [path.relative_to(ROOT).as_posix() for path in paths
                  if path.is_file() and not NOT_SOURCE & set(path.relative_to(ROOT).parts)]
    return found


def engine_state():
    """What this checkout looks like, to prove that init in another repository leaves it alone: Git's status,
    or in an export every file with its size and time of change, build output aside."""
    if CHECKOUT:
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT,
                                capture_output=True, text=True, check=True).stdout
    else:
        status = sorted((path.relative_to(ROOT).as_posix(), path.stat().st_size, path.stat().st_mtime_ns)
                        for path in ROOT.rglob("*")
                        if path.is_file() and not {"build", "__pycache__"} & set(path.relative_to(ROOT).parts))
    return status, sorted(path.name for path in (ROOT / ".ai-factory").iterdir())


def httpkt_copy(path):
    """The files of this repository that init and setup read, as a repository of their own."""
    names = engine_files("README.md", "AGENTS.md", "pom.xml", ".ai-factory")
    for name in names:
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, path / name)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


class Repositories(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.bin = self.folder / "bin"
        self.env = tools(self.bin)
        self.before = engine_state()

    def tearDown(self):
        self.assertEqual(engine_state(), self.before, "nothing is written in Factory's own checkout")

    def factory(self, repo, *argv):
        done = subprocess.run([str(FACTORY), *argv], cwd=repo, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout, done.stderr

    def snapshot(self, repo, *names):
        return {name: (repo / name).read_bytes() for name in names}

    def ignored(self, repo, name):
        return subprocess.run(["git", "check-ignore", "-q", name], cwd=repo).returncode == 0


class TargetRepositoryTest(Repositories):
    def test_init_by_full_path_works_on_the_repository_it_is_run_in(self):
        repo = python_repository(self.folder / "calc")
        gitignore = (repo / ".gitignore").read_bytes()
        code, out, err = self.factory(repo, "init")
        self.assertEqual(code, 1, out + err)
        self.assertIn(f"Factory init · {repo}", out)
        self.assertIn("README.md: missing · AGENTS.md: missing", out)
        self.assertIn("Write README.md and AGENTS.md yourself", out)
        self.assertFalse((repo / "README.md").exists() or (repo / "AGENTS.md").exists(), "no placeholder files")
        self.assertIn('build_verification = "unsupported"', (repo / ".ai-factory/factory.toml").read_text())
        self.assertTrue((repo / ".ai-factory/factory.local.toml").is_file())
        self.assertTrue(self.ignored(repo, ".ai-factory/factory.local.toml"))
        self.assertTrue(self.ignored(repo, ".ai-factory/local/init/draft.json"))
        self.assertFalse(self.ignored(repo, ".ai-factory/factory.toml"), "shared settings belong in version control")
        self.assertEqual((repo / ".gitignore").read_bytes(), gitignore, "the project's own ignore rules stay")
        self.assertEqual(calls(self.bin), [], "inspection asks no provider anything")

        code, out, err = self.factory(repo, "setup")
        self.assertEqual(code, 1)
        self.assertIn(f"Factory setup · {repo}", out)
        self.assertIn("setup in a terminal", out)
        code, out, err = self.factory(repo, "status")
        self.assertEqual(code, 1)
        self.assertIn("cannot run status in this repository yet", err)
        self.assertIn("To run tasks here, replace .ai-factory/factory.toml with one that has [quality], [workspace] "
                      "and [classification]", err)
        self.assertIn(f"{FACTORY} init, {FACTORY} setup, {FACTORY} doctor and {FACTORY} models", err)
        self.assertNotIn("factory new", out + err)

    def test_a_repository_without_factory_settings_starts_with_init(self):
        repo = python_repository(self.folder / "calc")
        code, out, err = self.factory(repo, "status")
        self.assertEqual(code, 1)
        self.assertIn(f"Start with: {FACTORY} init", err)
        self.assertFalse((repo / ".ai-factory").exists())

    def test_factory_on_the_path_through_a_link_works_on_the_repository_it_is_run_in(self):
        repo = python_repository(self.folder / "calc")
        links = self.folder / "links"
        links.mkdir()
        (self.bin / "factory").symlink_to(FACTORY)               # ln -s .../factory ~/.local/bin/factory
        (links / "factory").symlink_to(Path("../bin/factory"))  # and a relative link to that link
        for folder in (self.bin, links):
            with self.subTest(folder=folder.name):
                done = subprocess.run(["factory", "init"], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True,
                                      text=True, timeout=120, env={**self.env, "PATH": f"{folder}:{self.env['PATH']}"})
                self.assertIn(f"Factory init · {repo}", done.stdout, done.stdout + done.stderr)
                self.assertIn("then: factory init", done.stdout, "the next command is the name on PATH")
                self.assertNotIn(str(FACTORY), done.stdout + done.stderr)
                self.assertNotIn("./factory", done.stdout + done.stderr, "which does not exist in this repository")
        self.assertEqual(calls(self.bin), [])

    def test_every_hint_names_the_command_as_it_was_started(self):
        repo = python_repository(self.folder / "calc", readme="# calc\n", agents="# Agents\n")
        (self.bin / "factory").symlink_to(FACTORY)
        on_path = lambda *argv, cwd=repo: subprocess.run(["factory", *argv], cwd=cwd, env=self.env, text=True,
                                                         stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        self.assertIn("usage: factory COMMAND", on_path("--help").stdout)
        self.assertIn("Start with: factory init", on_path("status").stderr)
        on_path("init")
        for argv in (("doctor",), ("models",), ("status",), ("setup",)):
            with self.subTest(argv=argv):
                done = on_path(*argv)
                self.assertNotIn("./factory", done.stdout + done.stderr)
                self.assertNotIn(str(FACTORY), done.stdout + done.stderr)
        code, out, err = self.factory(ROOT, "--help")
        self.assertIn("usage: ./factory COMMAND", out, "at the top of Factory's own checkout")

    def test_doctor_and_models_read_a_repository_init_prepared_and_say_what_tasks_need(self):
        repo = python_repository(self.folder / "calc", readme="# calc\n", agents="# Agents\n")
        self.factory(repo, "init")
        code, out, err = self.factory(repo, "doctor")
        self.assertEqual(code, 1, out + err)
        self.assertIn(f"Factory check · {repo}", out)
        self.assertIn("codex    0.200.0 · ", out)
        self.assertIn(f"{FACTORY} setup saves it", out, "started by full path: the full path")
        self.assertNotIn("./factory", out + err)
        self.assertIn("none configured: this project's factory.toml does not say how to build and test it", out)
        self.assertIn("replace .ai-factory/factory.toml with one that has [quality], [workspace] and [classification]", out)
        self.assertNotIn(" new ", out, "no task is offered")
        code, out, err = self.factory(repo, "models")
        self.assertEqual(code, 0, out + err)
        self.assertIn("developer", out)
        self.assertIn("These are the engine's defaults.", out)
        self.assertEqual(calls(self.bin, "model"), [])

    def test_init_outside_a_git_repository_is_refused(self):
        plain = self.folder / "plain"
        plain.mkdir()
        code, out, err = self.factory(plain, "init")
        self.assertEqual(code, 1)
        self.assertIn("init works on a Git repository", err)
        self.assertEqual(list(plain.iterdir()), [])

    def test_no_command_works_on_factorys_own_checkout_from_outside_any_git_repository(self):
        plain = self.folder / "plain"
        plain.mkdir()
        for command in ("doctor", "status", "models", "backlog"):
            with self.subTest(command=command):
                code, out, err = self.factory(plain, command)
                self.assertEqual(code, 1, out + err)
                self.assertIn(f"{command} works on a Git repository", err)
                self.assertNotIn(str(ROOT), out + err, "nothing is said about Factory's own checkout")
        self.assertEqual(list(plain.iterdir()), [])
        self.assertEqual(calls(self.bin), [])

    def test_a_task_command_works_on_the_checkout_the_owner_stands_in(self):
        if CHECKOUT:  # a candidate copy lies inside the repository of its task, which is then what Git finds
            self.assertEqual(initialize.target_root(ROOT / "scripts"), ROOT)
        self.assertIsNone(initialize.target_root(self.folder))
        repo = python_repository(self.folder / "calc")
        (repo / "src").mkdir(exist_ok=True)
        self.assertEqual(initialize.target_root(repo / "src"), repo)
        self.assertEqual(initialize.command(ROOT, cwd=ROOT), "./factory")
        self.assertEqual(initialize.command(ROOT, cwd=ROOT / "scripts"), str(FACTORY), "./factory is not there")
        self.assertEqual(initialize.command(repo, cwd=repo), str(FACTORY))

    def test_init_and_setup_in_a_linked_worktree_prepare_that_worktree(self):
        # Regression: init and setup run by full path from a linked worktree of Factory's own repository
        # prepared the checkout Factory was started from instead of the one the owner stood in.
        engine = self.folder / "engine"
        names = engine_files("factory", "scripts", ".ai-factory", "README.md", "AGENTS.md", "pom.xml", ".gitignore")
        for name in names:
            if name.startswith("scripts/factory_tests/"):
                continue
            (engine / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, engine / name)
        git = lambda *args, cwd=engine: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                                        *args], cwd=cwd, env=self.env, check=True,
                                                       capture_output=True, text=True).stdout
        git("init", "-q")
        git("add", "-A")
        git("commit", "-q", "-m", "engine")
        linked = self.folder / "linked"
        git("worktree", "add", "-q", "-b", "trial", str(linked))
        engine_before = git("status", "--porcelain", "--untracked-files=all", "--ignored")
        program = engine / "factory"
        # Regression: a worktree of the engine's own repository was taken for the engine, so a stable engine
        # could not work on a candidate of itself. The engine that runs is never the code it works on.
        self.assertEqual(initialize.target_root(linked, engine), linked, "the worktree is the target, not the engine")
        self.assertEqual(initialize.target_root(linked / "scripts", engine), linked)
        self.assertEqual(initialize.target_root(engine, engine), engine)

        for where in (linked, linked / "scripts"):
            done = subprocess.run([str(program), "init"], cwd=where, env=self.env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn(f"Factory init · {linked}", done.stdout)
            self.assertIn(f"  {program} setup", done.stdout, "Next runs from where the owner stands")
        self.assertTrue((linked / ".ai-factory/factory.local.toml").is_file(), "the worktree got the settings")
        self.assertTrue(self.ignored(linked, ".ai-factory/factory.local.toml"))
        self.assertFalse((engine / ".ai-factory/factory.local.toml").exists(), "Factory's checkout got none")

        next_line = [line.strip() for line in done.stdout.splitlines() if line.strip().endswith(" setup")][-1]
        done = subprocess.run(shlex.split(next_line), cwd=linked / "scripts", env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)
        self.assertIn(f"Factory check · {linked}", done.stdout, done.stdout + done.stderr)
        self.assertEqual(git("status", "--porcelain", "--untracked-files=all", "--ignored"), engine_before,
                         "Factory's own checkout is untouched")
        self.assertEqual(calls(self.bin, "model") + calls(self.bin, "login"), [])


class HttpktTest(Repositories):
    def test_init_keeps_the_documents_and_shared_settings_and_creates_ignored_personal_settings(self):
        repo = httpkt_copy(self.folder / "httpkt")
        kept = ("README.md", "AGENTS.md", ".ai-factory/factory.toml", ".ai-factory/.gitignore")
        before = self.snapshot(repo, *kept)
        code, out, err = self.factory(repo, "init")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.snapshot(repo, *kept), before)
        local = repo / ".ai-factory/factory.local.toml"
        self.assertTrue(self.ignored(repo, ".ai-factory/factory.local.toml"))
        settings = tomllib.loads(local.read_text())
        self.assertEqual(settings["factory"]["subscription_confirmed"], False)
        self.assertEqual(settings["factory"]["claude_authorized"], False)
        self.assertEqual(oct(local.stat().st_mode & 0o777), "0o600")
        self.assertIn("present, kept as it is", out)
        self.assertIn("Factory can run complete tasks in this repository once setup", out)
        self.assertEqual(calls(self.bin), [], "no model call and no sign-in from init")
        load_config(repo / ".ai-factory/factory.toml")  # the next command reads it as it is

        local.write_text(local.read_text() + '\n[roles.test_writer]\nmodel = "gemini-4-carbon-medium"\n')
        edited = local.read_bytes()
        code, out, err = self.factory(repo, "init")
        self.assertEqual((code, local.read_bytes()), (0, edited), "init again keeps every byte of your settings")
        self.assertEqual(self.snapshot(repo, *kept), before)


class SettingsTest(Repositories):
    def init(self, repo):
        with redirect_stdout(StringIO()) as out:
            code = initialize.init(repo, ask=None)
        return code, out.getvalue()

    def test_a_foreign_repository_gets_only_settings_init_and_setup_can_read(self):
        repo = python_repository(self.folder / "calc")
        self.init(repo)
        shared = (repo / ".ai-factory/factory.toml").read_text()
        local = (repo / ".ai-factory/factory.local.toml").read_text()
        for text in (shared, local):
            for foreign in ("gpt-", "gemini-4", "claude-fable", "mvn", "java", "httpkt-dsl", "F001"):
                self.assertNotIn(foreign, text)
        cfg = initialize.load_project(repo)
        self.assertTrue(cfg["context_only"])
        self.assertEqual({name: cfg["factory"][name] for name in ("subscription_confirmed", "claude_authorized")},
                         {"subscription_confirmed": False, "claude_authorized": False})
        self.assertNotIn("default_model", cfg["providers"]["codex"])
        self.assertEqual(cfg["init"], {})

    def test_init_again_keeps_every_file_and_adds_no_rule_twice(self):
        repo = python_repository(self.folder / "calc")
        (repo / ".ai-factory").mkdir()
        (repo / ".ai-factory/.gitignore").write_text("/notes/\n")
        self.init(repo)
        self.assertEqual((repo / ".ai-factory/.gitignore").read_text(), "/notes/\n/factory.local.toml\n/local/\n")
        local = repo / ".ai-factory/factory.local.toml"
        local.write_text(local.read_text() + "# my own note\n[init]\nprovider = \"codex\"\nmodel = \"fake-large\"\n")
        names = (".ai-factory/.gitignore", ".ai-factory/factory.toml", ".ai-factory/factory.local.toml")
        before = self.snapshot(repo, *names)
        code, out = self.init(repo)
        self.assertEqual(self.snapshot(repo, *names), before)
        self.assertIn("factory.local.toml: kept", out)

    def test_personal_settings_that_git_tracks_are_refused_and_left_as_they_are(self):
        repo = python_repository(self.folder / "calc")
        (repo / ".ai-factory").mkdir()
        local = repo / ".ai-factory/factory.local.toml"
        local.write_text("[factory]\nsubscription_confirmed = false\n")
        subprocess.run(["git", "add", "-f", ".ai-factory/factory.local.toml"], cwd=repo, check=True)
        with self.assertRaisesRegex(Blocked, "Git does not ignore"):
            self.init(repo)
        self.assertEqual(local.read_text(), "[factory]\nsubscription_confirmed = false\n")

    def test_a_negated_ignore_rule_is_kept_and_overruled_only_for_the_personal_files(self):
        repo = python_repository(self.folder / "calc")
        (repo / ".ai-factory").mkdir()
        (repo / ".ai-factory/.gitignore").write_text("!/factory.local.toml\n")
        self.init(repo)
        self.assertEqual((repo / ".ai-factory/.gitignore").read_text(),
                         "!/factory.local.toml\n/factory.local.toml\n/local/\n")
        self.assertTrue(self.ignored(repo, ".ai-factory/factory.local.toml"))

    def test_a_symlinked_settings_file_is_refused(self):
        repo = python_repository(self.folder / "calc")
        (repo / ".ai-factory").mkdir()
        outside = self.folder / "outside.toml"
        outside.write_text("[factory]\n")
        (repo / ".ai-factory/factory.local.toml").symlink_to(outside)
        with self.assertRaisesRegex(Blocked, "Symlink"):
            self.init(repo)
        self.assertEqual(outside.read_text(), "[factory]\n")

    def test_an_empty_document_is_explained_and_left_as_it_is_without_a_terminal(self):
        repo = python_repository(self.folder / "calc", readme="", agents="# Agents\n")
        code, out = self.init(repo)
        self.assertEqual(code, 1)
        self.assertIn("README.md: empty", out)
        self.assertIn("README.md is empty", out)
        self.assertEqual((repo / "README.md").read_bytes(), b"")


class DiscoveryTest(Repositories):
    def test_discovery_reads_project_files_and_skips_secrets_personal_settings_and_build_output(self):
        repo = python_repository(self.folder / "calc")
        files = {".github/workflows/ci.yml": "jobs:\n  test:\n    steps:\n      - run: python -m unittest\n"
                                             "      - run: |\n          pip install .\n          pytest -q\n",
                 "Makefile": "test:\n\tpython -m unittest\nVERSION := 1\n",
                 "credentials.json": '{"token": "x"}', "build/out.py": "generated = True\n",
                 "src/calc/keys.py": "KEY = 'sk-abcdefghijklmnopqrstuvwx'\n",
                 "docs/big.py": "x = 1\n" * 5000}
        for name, text in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text)
        (repo / ".gitignore").write_text((repo / ".gitignore").read_text() + "build/\n")
        found = initialize.discover(repo)
        self.assertIn("pyproject.toml", found["texts"])
        self.assertIn("tests/test_calc.py", found["texts"], "untracked files of a new repository count")
        for skipped in (".env", "credentials.json", "build/out.py", ".ai-factory/factory.local.toml"):
            self.assertNotIn(skipped, found["texts"])
        self.assertNotIn("src/calc/keys.py", found["texts"], "a file holding something like a key is never sent")
        observed = {line for line, _ in found["observed"]}
        self.assertTrue({"python -m unittest", "pip install .", "pytest -q", "make test"} <= observed, observed)
        self.assertEqual(found["suggested"], [], "a test command found in the repository needs no suggestion")
        text = initialize.evidence(found)
        self.assertNotIn("do-not-send-this-value", text)
        self.assertLessEqual(len(text.encode()), initialize.LIMITS["total"] + 4096)
        self.assertIn("[... cut at", found["texts"].get("docs/big.py", "[... cut at"))


class EvidenceLimitTest(Repositories):
    def test_a_repository_with_more_text_than_the_limit_is_read_up_to_the_limit(self):
        # Live regression: in a full httpkt clone the budget ran out mid-list and the next read got a negative size.
        repo = python_repository(self.folder / "calc", readme="# calc\n" + "Words.\n" * 4000,
                                 agents="# Agents\n" + "Rules.\n" * 4000)
        for index in range(8):
            (repo / f"src/calc/module{index}.py").write_text("value = 1\n" * 2000)
        found = initialize.discover(repo)
        sent = sum(len(text.encode()) for text in found["texts"].values())
        self.assertLessEqual(sent, initialize.LIMITS["total"] + 1024)
        self.assertTrue(found["skipped"], "what did not fit is left out, not read")


class LargeDocumentTest(Repositories):
    def test_a_document_larger_than_the_limit_counts_as_present_and_is_read_only_up_to_it(self):
        limit = initialize.LIMITS["document"]
        repo = python_repository(self.folder / "calc", agents="# Agents\n")
        readme = repo / "README.md"
        readme.write_bytes(b" \n" * limit + b"# The text starts after the limit\n")  # first part only blanks
        before = readme.read_bytes()
        opened = []
        real_open = Path.open
        def tracking_open(path, mode="r", *args, **kwargs):
            handle = real_open(path, mode, *args, **kwargs)
            if path.name == "README.md":
                real_read = handle.read
                handle.read = lambda size=-1: opened.append(size) or real_read(size)
            return handle
        with patch.object(Path, "open", tracking_open), \
                patch.object(Path, "read_bytes", side_effect=AssertionError("a whole document was read")), \
                patch.object(Path, "read_text", side_effect=AssertionError("a whole document was read")):
            found = initialize.discover(repo)
        self.assertEqual(found["documents"]["README.md"], "present", "what lies past the limit is unknown")
        self.assertTrue(opened and all(0 <= size <= limit + 1 for size in opened), opened)
        self.assertLessEqual(len(found["texts"].get("README.md", "").encode()), limit + 64)
        self.assertEqual(initialize.wanted_documents(found), [], "never offered for replacement")

        code, out, err = self.factory(repo, "init")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(readme.read_bytes(), before)
        self.assertEqual(calls(self.bin), [])

    def test_a_document_of_blanks_within_the_limit_is_empty(self):
        repo = python_repository(self.folder / "calc", readme=" \n\t\n" * 100, agents="# Agents\n")
        self.assertEqual(initialize.discover(repo)["documents"]["README.md"], "empty")
        exactly = repo / "README.md"
        exactly.write_bytes(b" " * initialize.LIMITS["document"])
        self.assertEqual(initialize.discover(repo)["documents"]["README.md"], "empty", "all of it was read")
        exactly.write_bytes(b" " * (initialize.LIMITS["document"] + 1))
        self.assertEqual(initialize.discover(repo)["documents"]["README.md"], "present")

    def test_a_folder_where_a_document_belongs_is_named_and_left_alone(self):
        repo = python_repository(self.folder / "calc", readme="# calc\n")
        (repo / "AGENTS.md").mkdir()
        (repo / "AGENTS.md/notes.txt").write_text("kept\n")
        code, out, err = self.factory(repo, "init")
        self.assertEqual(code, 1)
        self.assertIn(f"{repo / 'AGENTS.md'} is a folder, not a file", err)
        self.assertEqual(len(err.strip().splitlines()), 1, "a short message, no traceback")
        self.assertEqual((repo / "AGENTS.md/notes.txt").read_text(), "kept\n")
        self.assertEqual(calls(self.bin), [])


    def test_a_folder_put_where_an_empty_document_was_while_drafting_is_kept(self):
        repo = python_repository(self.folder / "calc", readme="", agents="# Agents\n")
        found = initialize.discover(repo)
        (repo / "README.md").unlink()
        (repo / "README.md").mkdir()
        written, kept = initialize.write_documents(repo, {"README.md": "# Draft\n"}, found, lambda *_: None)
        self.assertEqual((written, kept), ([], ["README.md"]))
        self.assertTrue((repo / "README.md").is_dir())


class InterruptTest(Repositories):
    def test_ctrl_c_during_the_model_call_stops_the_provider_and_keeps_everything(self):
        repo = python_repository(self.folder / "calc", readme="# calc\n\nAdds numbers.\n")
        readme = (repo / "README.md").read_bytes()
        (self.bin / "codex.hang").write_text("yes")
        running = self.bin / "codex.running"
        started = __import__("time").monotonic()
        code, text = converse([str(FACTORY), "init"], repo, self.env,
                              [("Draft now or write yourself?", "d"), ("Model: ", "1"),
                               ("Remember", "y"), ("Run this model call?", "y")],
                              timeout=30, interrupt_when=running)
        self.assertEqual(code, 130, text)
        self.assertLess(__import__("time").monotonic() - started, 30)
        pid = int(running.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            __import__("time").sleep(0.1)
        else:
            self.fail("the provider process still runs after Ctrl-C")
        self.assertIn("Interrupted. Nothing was written to your documents.", text)
        self.assertNotIn("Traceback", text)
        self.assertEqual((repo / "README.md").read_bytes(), readme)
        self.assertFalse((repo / "AGENTS.md").exists())
        self.assertFalse((repo / initialize.DRAFT).exists(), "no half draft to reuse")
        self.assertEqual(len(calls(self.bin, "model")), 1)

        (self.bin / "codex.hang").unlink()
        code, text = converse([str(FACTORY), "init"], repo, self.env,
                              [("Draft now or write yourself?", "d"), ("Run this model call?", "n")], timeout=30)
        self.assertIn("No model was called. Nothing was written.", text)
        self.assertNotIn("matches the repository as it is now", text)
        self.assertEqual(code, 1)
        self.assertEqual(len(calls(self.bin, "model")), 1, "the next call waits for a new yes")


class DocumentsTest(Repositories):
    def init(self, repo, answers, timeout=90):
        return converse([str(FACTORY), "init"], repo, self.env, answers, timeout)

    def test_one_approved_call_drafts_both_documents_and_writes_them_after_a_preview(self):
        repo = python_repository(self.folder / "calc")
        code, out = self.init(repo, [*DRAFT_BOTH, ("Save README.md and AGENTS.md", "y"), STOP])
        self.assertEqual(code, 0, out)
        models = calls(self.bin, "model")
        self.assertEqual(len(models), 1)
        prompt = models[0]["prompt"]
        self.assertIn("Documents to write: README.md and AGENTS.md", prompt)
        for evidence in ("===== pyproject.toml =====", "def add(a, b)", "class AddTest", "python -m pytest"):
            self.assertIn(evidence, prompt)
        self.assertNotIn("do-not-send-this-value", prompt)
        self.assertNotIn(str(self.folder), prompt, "the prompt names the repository, not the owner's folders")
        self.assertIn("Provider: Codex · model fake-large", out)
        self.assertNotIn("Which provider", out, "one installed provider is nothing to choose between")
        self.assertLess(out.index("Provider: Codex, the only supported CLI installed here."), out.index("Model: "))
        self.assertIn("This uses your Codex subscription quota", out)
        self.assertIn("Evidence sent: pyproject.toml, tests/test_calc.py, src/calc/__init__.py", out)
        self.assertLess(out.index("----- Draft README.md"), out.index("Save README.md and AGENTS.md"))
        self.assertEqual((repo / "README.md").read_text(), "# Draft README\n\nWhat this project does, from the evidence.\n")
        self.assertTrue((repo / "AGENTS.md").read_text().startswith("# Draft AGENTS"))
        self.assertFalse((repo / initialize.DRAFT).exists())
        self.assertEqual(initialize.load_project(repo)["init"], {"provider": "codex", "model": "fake-large"})
        self.assertIn("Documentation and personal settings are ready.", out)
        self.assertIn("Factory cannot run a complete task in this repository yet", out)
        self.assertNotIn("factory new", out)

        written = self.snapshot(repo, "README.md", "AGENTS.md", ".ai-factory/factory.local.toml")
        code, out = self.init(repo, [STOP])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.snapshot(repo, "README.md", "AGENTS.md", ".ai-factory/factory.local.toml"), written)
        self.assertEqual(len(calls(self.bin, "model")), 1, "a complete repository needs no model")

    def test_one_missing_document_is_drafted_with_the_other_as_context(self):
        readme = "# calc\n\nAdds numbers. Run python -m unittest.\n"
        repo = python_repository(self.folder / "calc", readme=readme)
        code, out = self.init(repo, [("Draft now or write yourself?", "d"),
                                     ("Model: ", "fake-small"), ("Remember", ""), ("Run this model call?", "y"),
                                     ("Save AGENTS.md", "y"), STOP])
        self.assertEqual(code, 0, out)
        prompt = calls(self.bin, "model")[0]["prompt"]
        self.assertIn("Documents to write: AGENTS.md\n", prompt)
        self.assertIn("README.md already exists and stays as it is", prompt)
        self.assertIn(readme.strip(), prompt)
        self.assertEqual((repo / "README.md").read_text(), readme)
        self.assertTrue((repo / "AGENTS.md").is_file())
        self.assertEqual(initialize.load_project(repo)["init"], {}, "a choice is remembered only on a yes")

    def test_writing_the_documents_yourself_asks_no_provider_anything(self):
        repo = python_repository(self.folder / "calc")
        code, out = self.init(repo, [("Draft now or write yourself?", "")])
        self.assertEqual(code, 1)
        self.assertEqual(calls(self.bin), [])
        self.assertIn("Write README.md and AGENTS.md yourself", out)
        self.assertNotIn("Continue to setup", out, "setup is offered only once both documents are there")
        self.assertFalse((repo / "README.md").exists())

    def test_no_to_the_model_call_calls_nothing_and_writes_nothing(self):
        repo = python_repository(self.folder / "calc")
        answers = [*DRAFT_BOTH[:3], ("Run this model call?", "n")]
        code, out = self.init(repo, answers)
        self.assertEqual(code, 1)
        self.assertEqual(calls(self.bin, "model"), [])
        self.assertIn("No model was called. Nothing was written.", out)
        self.assertFalse((repo / "README.md").exists() or (repo / initialize.DRAFT).exists())
        self.assertEqual(initialize.load_project(repo)["init"], {}, "a choice is saved only with the call")

    def test_no_to_saving_keeps_the_draft_for_the_next_init_without_a_new_call(self):
        repo = python_repository(self.folder / "calc")
        code, out = self.init(repo, [*DRAFT_BOTH, ("Save README.md and AGENTS.md", "n")])
        self.assertEqual(code, 1)
        self.assertFalse((repo / "README.md").exists() or (repo / "AGENTS.md").exists())
        self.assertTrue((repo / initialize.DRAFT).is_file())
        self.assertTrue(self.ignored(repo, initialize.DRAFT))
        code, out = self.init(repo, [("Show it again, without a new model call?", "y"),
                                     ("Save README.md and AGENTS.md", "y"), STOP])
        self.assertEqual(code, 0, out)
        self.assertEqual(len(calls(self.bin, "model")), 1)
        self.assertTrue((repo / "README.md").is_file() and (repo / "AGENTS.md").is_file())

    def test_a_document_written_during_the_call_is_kept(self):
        repo = python_repository(self.folder / "calc")
        (self.bin / "codex.race").write_text(str(repo / "README.md"))
        code, out = self.init(repo, [*DRAFT_BOTH, ("Save README.md and AGENTS.md", "y"), STOP])
        self.assertEqual(code, 0, out)
        self.assertEqual((repo / "README.md").read_text(), "# Written by a person while the draft was made\n")
        self.assertTrue((repo / "AGENTS.md").read_text().startswith("# Draft AGENTS"))
        self.assertIn("README.md was written by someone else while the draft was made", out)

    def test_an_empty_document_is_filled_only_after_a_yes(self):
        repo = python_repository(self.folder / "calc", readme="\n", agents="# Agents\n\nRun the tests.\n")
        code, out = self.init(repo, [("Draft now or write yourself?", "d"),
                                     ("Model: ", "1"), ("Remember", ""), ("Run this model call?", "y"),
                                     ("Save README.md", "y"), STOP])
        self.assertEqual(code, 0, out)
        self.assertIn("README.md exists but is empty", out)
        self.assertTrue((repo / "README.md").read_text().startswith("# Draft README"))
        self.assertEqual((repo / "AGENTS.md").read_text(), "# Agents\n\nRun the tests.\n")


class PreviewTest(Repositories):
    def test_a_draft_is_shown_through_the_markdown_renderer_on_a_terminal(self):
        glow = self.bin / "glow"  # stands in for Glow: marks what it rendered, so the test can tell it was used
        glow.write_text(f"#!{support.sys.executable}\nimport sys\n"
                        "print('[glow ' + ' '.join(sys.argv[1:3]) + ']')\n"
                        "print(sys.stdin.read().replace('# ', 'RENDERED '))\n")
        glow.chmod(0o755)
        repo = python_repository(self.folder / "calc")
        code, out = converse([str(FACTORY), "init"], repo, self.env,
                             [*DRAFT_BOTH, ("Save README.md and AGENTS.md", "y"), STOP], 90)
        self.assertEqual(code, 0, out)
        for name, title in (("README.md", "Draft README"), ("AGENTS.md", "Draft AGENTS")):
            start, end = out.index(f"----- Draft {name} ("), out.index(f"----- End of {name} -----")
            shown = out[start:end]
            self.assertIn("[glow --width ", shown)
            self.assertIn(f"RENDERED {title}", shown)
            self.assertNotIn(f"# {title}", shown, "the renderer's output is shown, not the source beside it")
        self.assertLess(out.index("----- End of AGENTS.md -----"), out.index("Save README.md and AGENTS.md"))
        self.assertTrue((repo / "README.md").read_text().startswith("# Draft README"), "the file gets the source")


class InitToSetupTest(Repositories):
    """A complete init in a terminal offers the setup that comes next. Nothing else starts it."""

    def ready(self):
        return python_repository(self.folder / "calc", readme="# calc\n", agents="# Agents\n")

    def test_enter_goes_on_to_setup_where_no_task_can_run_yet(self):
        repo = self.ready()
        code, out = converse([str(FACTORY), "init"], repo, self.env, [
            ("Continue to setup now? [Y/n]", ""), ("Model: ", "2"), ("Use your existing subscriptions", "y"),
            (f"Write {onboarding.LOCAL_FILE}?", "y")])
        self.assertEqual(code, 0, out)
        self.assertLess(out.index("Documentation and personal settings are ready."), out.index(f"Factory setup · {repo}"))
        self.assertNotIn("Which provider", out)
        settings = initialize.load_project(repo)
        self.assertEqual(settings["init"], {"provider": "codex", "model": "fake-small"})
        self.assertTrue(settings["factory"]["subscription_confirmed"])
        self.assertEqual(calls(self.bin, "model"), [], "existing documents and setup need no model")

    def test_yes_goes_on_to_the_ordinary_setup_of_a_configured_repository(self):
        repo = httpkt_copy(self.folder / "httpkt")
        code, out = converse([str(FACTORY), "init"], repo, self.env, [
            ("Continue to setup now? [Y/n]", "y"), ("Which signed-in providers do you want to use?", ""),
            ("Use your existing subscriptions", "y"), (f"Write {onboarding.LOCAL_FILE}?", "y"),
            ("Where do you want to review a candidate's changes?", "")])
        self.assertLess(out.index("Continue to setup now?"), out.index(f"Factory check · {repo}"), out)
        self.assertIn(f"Wrote {onboarding.LOCAL_FILE}.", out)
        settings = tomllib.loads((repo / onboarding.LOCAL_FILE).read_text())
        self.assertTrue(settings["factory"]["subscription_confirmed"])
        self.assertEqual(settings["roles"]["architect"]["provider"], "codex")
        self.assertNotIn("Traceback", out)
        self.assertEqual(calls(self.bin, "model"), [])

    def test_no_or_anything_else_stops_after_init_with_the_command_for_later(self):
        repo = self.ready()
        for answer in ("n", "later"):
            with self.subTest(answer=answer):
                code, out = converse([str(FACTORY), "init"], repo, self.env, [("Continue to setup now?", answer)])
                self.assertEqual(code, 0, out)
                self.assertIn(f"Next\n  {FACTORY} setup", out)
                self.assertIn(f"Setup was not started. Run it when you are ready: {FACTORY} setup", out)
                self.assertNotIn("Factory setup ·", out)
        self.assertEqual(calls(self.bin), [], "no sign-in check, no model")

    def test_without_a_terminal_init_ends_as_before(self):
        repo = self.ready()
        code, out, err = self.factory(repo, "init")
        self.assertEqual((code, err), (0, ""), out)
        self.assertNotIn("Continue to setup", out)
        self.assertNotIn("Factory setup ·", out)
        self.assertTrue(out.rstrip().endswith(f"{FACTORY} setup    choose your provider and model, sign in and save "
                                              "your consents"), out[-300:])

    def test_ctrl_c_at_the_question_or_in_the_setup_that_follows_ends_cleanly(self):
        repo = self.ready()
        self.factory(repo, "init")
        local = repo / onboarding.LOCAL_FILE
        before = local.read_bytes()
        for answers in ([("Continue to setup now?", INTERRUPT)],
                        [("Continue to setup now?", ""), ("Model: ", INTERRUPT)]):
            with self.subTest(at=answers[-1][0]):
                code, out = converse([str(FACTORY), "init"], repo, self.env, answers, 30)
                self.assertEqual(code, 130, out)
                self.assertNotIn("Traceback", out)
                self.assertEqual(local.read_bytes(), before, "nothing half written")
                self.assertEqual(sorted(path.name for path in local.parent.iterdir() if ".tmp" in path.name), [])
        self.assertEqual(calls(self.bin, "model"), [])


class SignInTest(Repositories):
    def test_a_signed_out_cli_is_offered_its_own_sign_in_before_the_call(self):
        repo = python_repository(self.folder / "calc")
        (self.bin / "codex.state").write_text("signed-out")
        code, out = converse([str(FACTORY), "init"], repo, self.env, [
            ("Draft now or write yourself?", "d"),
            ("Sign in to Codex using your browser?", "y"), ("Model: ", "1"), ("Remember", ""),
            ("Run this model call?", "y"), ("Save README.md and AGENTS.md", "y"), STOP])
        self.assertEqual(code, 0, out)
        kinds = [entry["kind"] for entry in calls(self.bin)]
        self.assertEqual(kinds.count("login"), 1)
        self.assertLess(kinds.index("login"), kinds.index("model"))

    def test_a_declined_or_failed_sign_in_starts_no_call(self):
        for answer, login in (("n", "ok"), ("y", "fail")):
            with self.subTest(answer=answer, login=login):
                repo = python_repository(self.folder / f"calc-{answer}")
                (self.bin / "codex.state").write_text("signed-out")
                (self.bin / "codex.login").write_text(login)
                (self.bin / "calls.jsonl").unlink(missing_ok=True)
                code, out = converse([str(FACTORY), "init"], repo, self.env, [
                    ("Draft now or write yourself?", "d"),
                    ("Sign in to Codex using your browser?", answer)])
                self.assertEqual(code, 1, out)
                self.assertEqual(calls(self.bin, "model"), [])
                self.assertEqual(len(calls(self.bin, "login")), 1 if answer == "y" else 0)
                self.assertIn("Codex: sign-in required", out)
                self.assertFalse((repo / "README.md").exists())

    def test_an_interrupted_sign_in_ends_init_and_writes_nothing(self):
        repo = python_repository(self.folder / "calc")
        (self.bin / "codex.state").write_text("signed-out")
        answers = iter(["n", "d", "y"])  # first: the proposed build checks, declined

        def interrupted(argv, **options):
            raise KeyboardInterrupt

        with patch.dict(os.environ, {"PATH": self.env["PATH"]}), redirect_stdout(StringIO()) as out:
            code = initialize.init(repo, ask=lambda question: next(answers), run=interrupted)
        self.assertEqual(code, 130)
        self.assertIn("Interrupted. Nothing was written to your documents. Run init again", out.getvalue())
        self.assertFalse((repo / "README.md").exists() or (repo / initialize.DRAFT).exists())
        self.assertEqual(calls(self.bin, "model"), [])


class ProviderChoiceTest(Repositories):
    def test_claude_lists_no_models_so_init_asks_for_an_explicit_model_id_and_says_what_the_yes_covers(self):
        repo = python_repository(self.folder / "calc")
        answers = iter(["n", "d", "claude-opus-5-5", "", "y", "y"])
        sent = []

        def invoke(self_, role, model, prompt, cwd, schema):
            sent.append((model, list(cwd.iterdir())))
            reply = {"readme": "# R\n", "agents": "# A\n"}
            return type("Result", (), {"data": reply, "error": None})()

        with patch.object(initialize, "installed", return_value={"claude": "/bin/claude"}), \
                patch.object(initialize, "ready_to_call", return_value=True), \
                patch.object(initialize.Providers, "invoke", invoke), redirect_stdout(StringIO()) as out:
            code = initialize.init(repo, ask=lambda question: next(answers))
        text = out.getvalue()
        self.assertEqual(code, 0, text)
        self.assertIn("Claude has no model list Factory can read without a model call. Enter a model ID", text)
        self.assertIn("authorizes your Claude subscription for it", text)
        self.assertIn("Provider: Claude, the only supported CLI installed here.", text)
        self.assertNotIn("Continue to setup", text, "the offer belongs to the command in a terminal")
        self.assertIn("----- Draft README.md (1 lines) -----\n# R\n----- End of README.md -----", text,
                      "without a terminal the draft is shown as its Markdown source")
        self.assertIn("----- Draft AGENTS.md (1 lines) -----\n# A\n----- End of AGENTS.md -----", text)
        self.assertEqual(sent, [({"provider": "claude", "model": "claude-opus-5-5"}, [])],
                         "one call, in an empty folder: the model sees only the evidence it was given")

    def test_with_several_providers_installed_the_owner_chooses_one(self):
        repo = python_repository(self.folder / "calc")
        answers = iter(["n", "d", "claude", "claude-opus-5-5", "", "y", "y"])
        asked, sent = [], []

        def invoke(self_, role, model, prompt, cwd, schema):
            sent.append(model["provider"])
            return type("Result", (), {"data": {"readme": "# R\n", "agents": "# A\n"}, "error": None})()

        with patch.object(initialize, "installed", return_value={"codex": "/bin/codex", "claude": "/bin/claude"}), \
                patch.object(initialize, "ready_to_call", return_value=True), \
                patch.object(initialize.Providers, "invoke", invoke), redirect_stdout(StringIO()) as out:
            code = initialize.init(repo, ask=lambda question: asked.append(question) or next(answers))
        self.assertEqual((code, sent), (0, ["claude"]), out.getvalue())
        self.assertEqual(asked[2], "Which provider should write the drafts? [codex, claude] (codex) ")
        self.assertNotIn("the only supported CLI", out.getvalue())

    def test_agy_gets_the_guided_sign_in_that_names_the_command_to_run_again(self):
        said = []
        found = {"providers": {"gemini": {"ok": True, "path": "/bin/agy",
                                          "sign_in": {"state": "sign-in required", "detail": "fake"}}}}
        onboarding.offer_sign_in(self.folder, found, lambda question: True, None, said.append, then="/x/factory init")
        self.assertEqual(said, ["Gemini: run `agy` in a terminal and sign in with Google OAuth, using your personal "
                                "Google account. Then run /x/factory init again."])


class SetupAfterInitTest(Repositories):
    def test_setup_after_init_asks_as_the_first_time_and_keeps_the_starter_lines(self):
        repo = httpkt_copy(self.folder / "httpkt")
        self.factory(repo, "init")
        local = repo / onboarding.LOCAL_FILE
        starter = local.read_text()
        found = support_machine()
        answers = iter(["codex", "y", "y", ""])
        said = []
        with patch.object(onboarding, "survey", return_value=found):
            code = onboarding.setup(repo, load_config(repo / ".ai-factory/factory.toml"),
                                    ask=lambda question: said.append(question) or next(answers, ""),
                                    run=lambda *a, **k: subprocess.CompletedProcess(a, 0), which=lambda name: None,
                                    out=said.append)
        text = "\n".join(said)
        self.assertIn("Which signed-in providers do you want to use?", text)
        self.assertIn("The project's roles: ", text)
        self.assertIn(f"Wrote {onboarding.LOCAL_FILE}.", text)
        self.assertIn("Where do you want to review a candidate's changes?", text,
                      "the example's diff_viewer line is init's, not a choice the owner made")
        written = local.read_text()
        comments = [line for line in starter.splitlines() if line.startswith("#")]
        self.assertTrue(all(line in written.splitlines() for line in comments), "init's comments stay")
        settings = tomllib.loads(written)
        self.assertEqual(settings["factory"]["subscription_confirmed"], True)
        self.assertEqual(settings["roles"]["architect"]["provider"], "codex")
        self.assertEqual(settings["pipelines"]["standard"]["independence"], "session")
        self.assertEqual(code, 0, text[-600:])

    def test_setup_shows_and_keeps_settings_the_owner_already_made(self):
        repo = httpkt_copy(self.folder / "httpkt")
        self.factory(repo, "init")
        local = repo / onboarding.LOCAL_FILE
        local.write_text(local.read_text() + '\n# mine\n[roles.test_writer]\nmodel = "gemini-4-carbon-medium"\n')
        before = local.read_text()
        said = []
        with patch.object(onboarding, "survey", return_value=support_machine()):
            onboarding.setup(repo, load_config(repo / ".ai-factory/factory.toml"), ask=lambda question: "",
                             run=lambda *a, **k: subprocess.CompletedProcess(a, 0), which=lambda name: None,
                             out=said.append)
        text = "\n".join(said)
        self.assertNotIn("Which signed-in providers", text)
        self.assertIn('roles.test_writer.model = "gemini-4-carbon-medium"', text)
        self.assertEqual(local.read_text(), before)

    def test_setup_in_a_foreign_repository_chooses_one_provider_and_model_and_saves_consents(self):
        repo = python_repository(self.folder / "calc", readme="# calc\n", agents="# Agents\n")
        self.factory(repo, "init")
        local = repo / ".ai-factory/factory.local.toml"
        starter = local.read_text()
        code, out = converse([str(FACTORY), "setup"], repo, self.env, [
            ("Model: ", "2"), ("Use your existing subscriptions", "y"),
            (f"Write {onboarding.LOCAL_FILE}?", "y")])
        self.assertEqual(code, 0, out)
        settings = initialize.load_project(repo)
        self.assertEqual(settings["init"], {"provider": "codex", "model": "fake-small"})
        self.assertTrue(settings["factory"]["subscription_confirmed"])
        self.assertFalse(settings["factory"]["claude_authorized"])
        self.assertTrue(all(line in local.read_text().splitlines() for line in starter.splitlines()
                            if line.startswith("#")))
        self.assertIn("Factory cannot run a complete task in this repository yet", out)
        self.assertNotIn("factory new", out)
        self.assertEqual(calls(self.bin, "model"), [])

        local.write_text(local.read_text() + '\n# my CLI\n[providers.gemini]\nexecutable = "agy"\n')
        before = local.read_text()
        code, out = converse([str(FACTORY), "setup"], repo, self.env, [
            ("Take back the confirmation", "")])
        self.assertEqual(code, 0, out)
        self.assertIn('providers.gemini.executable = "agy"', out)
        self.assertIn("Provider and model from .ai-factory/factory.local.toml: Codex / fake-small", out)
        self.assertEqual(local.read_text(), before)
        self.assertEqual(calls(self.bin, "model"), [])


def support_machine():
    """A machine with only codex installed and signed in: setup's first-time flow moves every role to it."""
    found = {"python": "3.13.0", "required": {"git": "/usr/bin/git"},
             "providers": {"codex": {"ok": True, "version": "1.0.0", "path": "/bin/codex",
                                     "sign_in": {"state": "signed in", "detail": "fake"}},
                           "claude": {"ok": False, "detail": "Executable not found: claude"},
                           "gemini": {"ok": False, "detail": "Executable not found: agy"}},
             "build": {"mvn": "/bin/mvn", "java": {"21": "openjdk 21", "11": "openjdk 11"}},
             "recommended": {"glow": "/bin/glow", "delta": "/bin/delta", "bat": "/bin/bat", "rg": None},
             "install_hint": None, "local_configuration": True, "pipelines": ["fast", "standard"],
             "subscription_confirmed": False, "claude_authorized": False, "display_problems": [],
             "credential_names_excluded": [], "auth_checked": True, "used": ["claude", "codex", "gemini"]}
    return found


if __name__ == "__main__":
    unittest.main()
