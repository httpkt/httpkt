"""The wording of the model prompts, read from .ai-factory/prompts/ and filled in with string.Template.

A prompt file holds text and named placeholders, nothing else: which file is used, and with which values,
is decided by the caller. The files are part of the policy hash, so a change of wording needs a new approval.
"""
from string import Template

from .core import Blocked, require, safe_path

DIRECTORY = ".ai-factory/prompts"


def prompt_files(root):
    """The prompt files of a checkout, as paths from its root, in name order."""
    return sorted(f"{DIRECTORY}/{path.name}" for path in (root / DIRECTORY).glob("*.txt"))


def read(root, name):
    """The text of one prompt file without its final line break, which is there for editors only."""
    shown = f"{DIRECTORY}/{name}.txt"
    path = safe_path(root, shown)
    require(path.is_file(), f"Missing prompt file: {shown}")
    text = path.read_text(encoding="utf-8")
    return text[:-1] if text.endswith("\n") else text


def fill(root, name, /, **values):
    """One prompt file with its placeholders filled in. Every placeholder in the file needs a value."""
    shown = f"{DIRECTORY}/{name}.txt"
    try:
        return Template(read(root, name)).substitute(values)
    except KeyError as error:
        raise Blocked(f"Unknown placeholder ${error.args[0]} in prompt file {shown}") from None
    except ValueError as error:
        raise Blocked(f"Invalid placeholder in prompt file {shown}: {error}") from None
