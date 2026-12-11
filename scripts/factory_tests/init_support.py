"""Test doubles for factory init: a fake official CLI on PATH and a terminal to answer the real CLI's questions.

The fake `codex` answers the same commands the adapter sends to the real one: --version, --help, login status,
login, debug models --bundled and exec. It never calls a model; it records every command in calls.jsonl next to
itself, so a test can count model calls and sign-in attempts, and read the prompt that would have been sent.
"""
import json
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
FACTORY = ROOT / "factory"
# A two-module Maven library as a project that uses Factory: settings, role instructions and policies.
PROJECT = Path(__file__).resolve().parent / "fixtures/maven-project"
sys.path.insert(0, str(ROOT / "scripts"))  # factory_engine, as the CLI imports it

FAKE_CODEX = r'''
import json, sys, pathlib
here = pathlib.Path(__file__).resolve().parent
def setting(name, default):
    path = here / f"codex.{name}"
    return path.read_text().strip() if path.exists() else default
def record(kind, **extra):
    with (here / "calls.jsonl").open("a") as log:
        log.write(json.dumps({"kind": kind, **extra}) + "\n")
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.200.0"); sys.exit(0)
if "--help" in args:
    print("--ignore-user-config --sandbox --output-schema --json --ephemeral --model"); sys.exit(0)
if args[-2:] == ["login", "status"]:
    record("status")
    if setting("state", "signed-in") == "signed-in":
        print("Logged in using ChatGPT"); sys.exit(0)
    print("Not logged in"); sys.exit(1)
if args and args[-1] == "login":
    record("login")
    if setting("login", "ok") == "ok":
        (here / "codex.state").write_text("signed-in"); sys.exit(0)
    sys.exit(1)
if args[:3] == ["debug", "models", "--bundled"]:
    print(json.dumps({"models": [{"slug": "fake-large", "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "high"}]},
                                 {"slug": "fake-small", "supported_reasoning_levels": [{"effort": "low"}]}]}))
    sys.exit(0)
if args and args[0] == "exec":
    prompt = sys.stdin.read()
    record("model", prompt=prompt, model=args[args.index("--model") + 1])
    if (here / "codex.hang").exists():  # a call that runs until someone stops it
        import os, time
        (here / "codex.running").write_text(str(os.getpid()))
        time.sleep(120)
    race = here / "codex.race"
    if race.exists():  # someone writes the document while the model works
        target = pathlib.Path(race.read_text().strip())
        target.write_text("# Written by a person while the draft was made\n")
    wanted = prompt.split("Documents to write: ", 1)[1].split("\n", 1)[0]
    reply = {"readme": "# Draft README\n\nWhat this project does, from the evidence.\n" if "README.md" in wanted else None,
             "agents": "# Draft AGENTS\n\nRun the tests before you finish.\n" if "AGENTS.md" in wanted else None}
    print(json.dumps({"type": "thread.started", "thread_id": "fake", "model": args[args.index("--model") + 1]}))
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(reply)}}))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
    sys.exit(0)
print("unexpected: " + " ".join(args), file=sys.stderr); sys.exit(2)
'''


def tools(folder):
    """A bin folder with the fake codex, Python and Git, and an environment whose PATH has nothing else.
    No real provider CLI can be reached, so no real sign-in or model call can happen."""
    folder.mkdir(parents=True, exist_ok=True)
    codex = folder / "codex"
    codex.write_text(f"#!{sys.executable}\n{FAKE_CODEX}")
    codex.chmod(0o755)
    (folder / "python3").symlink_to(sys.executable)
    home = folder.parent / "home"
    home.mkdir(exist_ok=True)
    environment = {"PATH": f"{folder}:/usr/bin:/bin", "HOME": str(home), "LANG": "en_US.UTF-8",
                   "TMPDIR": os.environ.get("TMPDIR", "/tmp"), "GIT_CONFIG_NOSYSTEM": "1"}
    return environment


def calls(folder, kind=None):
    log = folder / "calls.jsonl"
    entries = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [entry for entry in entries if kind is None or entry["kind"] == kind]


def python_repository(path, *, readme=None, agents=None):
    """A small Python project before its first commit: a function, its test and a pyproject.toml."""
    (path / "src/calc").mkdir(parents=True)
    (path / "tests").mkdir()
    (path / "src/calc/__init__.py").write_text("def add(a, b):\n    return a + b\n")
    (path / "tests/test_calc.py").write_text("import unittest\nfrom calc import add\n\n\nclass AddTest(unittest.TestCase):\n"
                                             "    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n")
    (path / "pyproject.toml").write_text('[project]\nname = "calc"\nversion = "0.1.0"\n\n'
                                         '[tool.pytest.ini_options]\npythonpath = ["src"]\n')
    (path / ".gitignore").write_text("__pycache__/\n.env\n")
    (path / ".env").write_text("API_TOKEN=do-not-send-this-value\n")
    for name, text in (("README.md", readme), ("AGENTS.md", agents)):
        if text is not None:
            (path / name).write_text(text)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


INTERRUPT = object()  # as an answer: Ctrl-C at that question instead of a typed line


def converse(argv, cwd, environment, answers, timeout=60, interrupt_when=None, whenever=()):
    """Run a command on a terminal of its own and answer its questions in order.

    answers: (text the question contains, answer) pairs. Returns the exit code and everything printed.
    A question that is not asked in time fails with the output so far. The answer INTERRUPT sends SIGINT.
    interrupt_when: a file; once it exists the command gets SIGINT, as Ctrl-C gives it. Provider CLIs run in a
    session of their own, so the terminal's Ctrl-C reaches only Factory, which must stop them itself.
    whenever: (text, answer) pairs for a question that may or may not come, answered each time it does.
    """
    leader, follower = pty.openpty()
    process = subprocess.Popen(argv, cwd=cwd, env=environment, stdin=follower, stdout=follower, stderr=follower,
                               close_fds=True)
    os.close(follower)
    output, pending, deadline = b"", list(answers), time.monotonic() + timeout
    try:
        while True:
            if interrupt_when is not None and interrupt_when.exists():
                process.send_signal(signal.SIGINT)
                interrupt_when = None
            for question, answer in whenever:
                if question.encode() in output.split(b"\x00")[-1]:
                    output += b"\x00"
                    os.write(leader, answer.encode() + b"\n")
            if pending and pending[0][0].encode() in output.split(b"\x00")[-1]:
                question, answer = pending.pop(0)
                output += b"\x00"  # each question is answered once, even when the next one repeats its words
                if answer is INTERRUPT:
                    process.send_signal(signal.SIGINT)
                else:
                    os.write(leader, answer.encode() + b"\n")
            ready, _, _ = select.select([leader], [], [], 0.2)
            if ready:
                try:
                    chunk = os.read(leader, 65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    break
                output += chunk
            elif process.poll() is not None:
                break
            if time.monotonic() > deadline:
                process.kill()
                raise AssertionError("no answer to the questions in time:\n" + output.decode(errors="replace"))
    finally:
        os.close(leader)
    code = process.wait(timeout=30)
    text = output.replace(b"\x00", b"").decode(errors="replace").replace("\r\n", "\n")
    if pending:
        raise AssertionError(f"never asked: {pending[0][0]!r}\n{text}")
    return code, text
