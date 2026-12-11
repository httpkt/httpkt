"""The wording of the model prompts, read from the engine's own prompts folder and filled in with string.Template.

The prompt files belong to the engine that runs a task, not to the repository the task is in: a project
brings its settings, role instructions and policies, and never a copy of these files. A prompt file holds
text and named placeholders, nothing else: which file is used, and with which values, is decided by the
caller. What a project's settings say about its tests and folders reaches a prompt as a value. The content of
every file is part of the policy hash, so a change of wording needs a new approval.
"""
from pathlib import Path
from string import Template

from .core import Blocked, require, sha

DIRECTORY = Path(__file__).resolve().parent / "prompts"


def shown(name):
    return f"engine prompt file prompts/{name}.txt"


def prompt_hashes():
    """The content hash of every prompt file of the running engine, by name."""
    return {path.name: sha(path.read_bytes()) for path in sorted(DIRECTORY.glob("*.txt"))}


def read(name):
    """The text of one prompt file without its final line break, which is there for editors only."""
    path = DIRECTORY / f"{name}.txt"
    require(DIRECTORY.resolve() in path.resolve().parents and path.is_file(), f"Missing {shown(name)}")
    text = path.read_text(encoding="utf-8")
    return text[:-1] if text.endswith("\n") else text


def fill(name, /, **values):
    """One prompt file with its placeholders filled in. Every placeholder in the file needs a value."""
    try:
        return Template(read(name)).substitute(values)
    except KeyError as error:
        raise Blocked(f"Unknown placeholder ${error.args[0]} in {shown(name)}") from None
    except ValueError as error:
        raise Blocked(f"Invalid placeholder in {shown(name)}: {error}") from None
