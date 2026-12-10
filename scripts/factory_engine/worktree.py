"""An optional Git worktree per task, so the owner can follow the candidate in an IDE while the factory works.

The worktree is a view and nothing more. The candidate is the edit set in the task state: that is what
the build checks run on and what an approval is bound to. This module writes that candidate into a
separate checkout, where an IDE shows it as ordinary local changes with its own diff and navigation.
Nothing is read back from the worktree, no provider sees it and no build check runs in it, so a file
changed there by hand is never part of a candidate. It is not a sandbox either.

Like the rest of the presentation, this module is outside the policy hash.
"""
import hashlib
import json
import os
import subprocess
from pathlib import PurePosixPath

from .core import FactoryError, safe_path, write_json


RECORD = "worktree.json"  # in the task's local directory: what the controller last wrote, per file
EDITOR = frozenset({".idea", ".DS_Store"})  # and *.iml: editor output, when Git ignores it


def git(cwd, *args):
    """Git for the worktree only: no hooks, no signing, no prompt, and an identity that needs no configuration."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                           "-c", "commit.gpgsign=false", "-c", "user.name=Factory",
                           "-c", "user.email=factory@localhost", *args],
                          cwd=cwd, env=environment, timeout=60, check=True, capture_output=True).stdout


def location(root, task_id):
    """Beside the repository, not inside it, so an IDE with the repository open does not index a second copy."""
    return root.parent / f"{root.name}-factory" / task_id


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() and not path.is_symlink() else None


def load(directory):
    """What the controller last wrote in the worktree, or None when it kept no record.

    A record that cannot be read stops the worktree, never the task: without it the controller cannot tell
    its own files from the owner's, so it leaves the folder as it is and says so.
    """
    path = directory / RECORD
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text())
        readable = (isinstance(record["head"], str) and isinstance(record["fingerprint"], str)
                    and all(isinstance(value, str) for value in record["written"].values()))
    except (ValueError, KeyError, TypeError, AttributeError):
        readable = False
    if not readable:
        raise FactoryError(f"{path} is unreadable, so the factory cannot tell its own files in the worktree from "
                           "yours. The folder is left as it is. When you have looked at it, delete the folder and "
                           "that file, and it is written again")
    return record


def exists(root, directory, task_id):
    return (directory / RECORD).is_file() and (location(root, task_id) / ".git").exists()


def displaced(tree, record):
    """What moved the worktree off the commit and the clean index the controller left it with, or None.

    An IDE shows local changes against HEAD and the index. After a commit or staging there, they are no
    longer the candidate, and a commit can hold work that Git no longer lists as a change.
    """
    head = os.fsdecode(git(tree, "rev-parse", "HEAD")).strip()
    staged = [name for name in os.fsdecode(git(tree, "diff", "--cached", "--name-only", "-z")).split("\0") if name]
    if head == record["head"] and not staged:
        return None
    what = (f"a commit was made there (HEAD is {head[:10]}, the factory left it at {record['head'][:10]})"
            if head != record["head"] else f"files are staged there ({', '.join(staged)})")
    return f"{what}. git -C {tree} reset {record['head'][:10]} puts HEAD and the index back and keeps every file."


def generated(name, build=()):
    """Editor output, or a file in one of the project's build folders (build_directories)."""
    return any(part in EDITOR or part in build or part.endswith(".iml") for part in PurePosixPath(name).parts)


def changed(tree, ignored=False, build=()):
    """Every path that differs from the worktree's baseline commit, untracked files included.

    With ignored, also what Git ignores: a file Git does not list is still somebody's file. An ignored
    folder is named once, not file by file. Only ignored editor and build output is left out.
    """
    names, origin = [], False
    listing = git(tree, "status", "--porcelain", "-z", "--untracked-files=all",
                  *(["--ignored=matching"] if ignored else []))
    for field in os.fsdecode(listing).split("\0"):
        if field and not origin and not (field.startswith("!!") and generated(field[3:], build)):
            names.append(field[3:])
        origin = bool(field) and not origin and field[0] in "RC"  # a rename is followed by the name it came from
    return names


def foreign(tree, written, ignored=False, build=()):
    """Files in the worktree that are not what the controller last wrote there: somebody else's work."""
    return sorted(name for name in set(changed(tree, ignored, build)) | set(written)
                  if name not in written or digest(tree / name) != written[name])


def create(root, tree, task_id, baseline):
    """A detached checkout of HEAD, brought to the approved baseline as one local commit.

    The baseline is the owner's working tree, uncommitted and untracked source files included. Committing
    it here leaves exactly the candidate as local changes. The commit sits on no branch, so nothing can
    push it by accident.
    """
    if tree.exists():
        raise FactoryError(f"{tree} already exists and is not this task's worktree")
    sources = {}
    for name, entry in sorted(baseline["manifest"].items()):
        if entry["kind"] in {"F", "X"}:
            sources[name] = safe_path(root, name).read_bytes()
            if hashlib.sha256(sources[name]).hexdigest() != entry["sha256"]:
                # Checked before anything is created, so a task that needs a new baseline leaves nothing behind.
                raise FactoryError(f"{name} changed after the baseline was approved")
    tree.parent.mkdir(parents=True, exist_ok=True)
    # --force only takes over a registration whose folder was deleted by hand.
    git(root, "worktree", "add", "--force", "--detach", "--quiet", str(tree), "HEAD")
    try:
        staged = []
        for name, entry in sorted(baseline["manifest"].items()):
            target = safe_path(tree, name)
            if entry["kind"] == "M" and target.exists():
                git(tree, "rm", "--quiet", "--", name)
            if name not in sources:
                continue
            executable = entry["kind"] == "X"
            if digest(target) != entry["sha256"] or os.access(target, os.X_OK) != executable:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(sources[name])
                target.chmod(0o755 if executable else 0o644)
                staged.append(name)
        if staged:
            git(tree, "add", "--", *staged)
        if git(tree, "status", "--porcelain"):
            git(tree, "commit", "--quiet", "--no-verify", "-m",
                f"Factory baseline for {task_id}: the owner's working tree, local only")
    except BaseException:
        discard(root, tree)  # half a view is worse than none
        raise


def discard(root, tree):
    """Delete the folder and everything in it. Only retire may call this for a worktree that has been in use."""
    git(root, "worktree", "remove", "--force", str(tree))
    try:
        tree.parent.rmdir()  # the shared parent, when this was the last task in it
    except OSError:
        pass


def retire(root, tree, record, build=()):
    """Remove a worktree unless it holds something the controller did not write. Returns what holds it back.

    The one check before every deletion. It counts files Git ignores too, because the removal is forced
    and would take them along: a local .env or a notes folder is the owner's, whatever Git thinks of it.
    A commit made there or staged files stop it outright: they can hold work that no file listing shows.
    """
    moved = displaced(tree, record)
    if moved:
        raise FactoryError(moved)
    kept = foreign(tree, record["written"], ignored=True, build=build)
    if not kept:
        discard(root, tree)
    return kept


def sync(root, directory, task_id, baseline, edits, build=()):
    """Bring the task's worktree to the current candidate, creating it when it is missing.

    Returns where it is, whether it was created now, and the files it left alone because they were
    changed there by someone else. Those are never overwritten and never part of the candidate. With
    outdated or moved set, nothing was written: the worktree does not show the candidate.
    """
    tree = location(root, task_id)
    record = load(directory) if (tree / ".git").exists() else None  # without the folder a record protects nothing
    if record:
        moved = displaced(tree, record)
        if moved:
            return {"path": tree, "created": False, "foreign": [], "outdated": False, "moved": moved}
    if record and record["fingerprint"] != baseline["fingerprint"]:
        # A new baseline was approved: the old view no longer starts where this task starts.
        kept = retire(root, tree, record, build)
        if kept:
            return {"path": tree, "created": False, "foreign": kept, "outdated": True, "moved": None}
        record = None
    created = not record
    if created:
        create(root, tree, task_id, baseline)
        record = {"fingerprint": baseline["fingerprint"], "written": {},
                  "head": os.fsdecode(git(tree, "rev-parse", "HEAD")).strip()}
    written = record["written"]
    kept = set(foreign(tree, written, build=build))
    for name in sorted((set(edits) | set(written)) - kept):
        target = safe_path(tree, name)
        if name in edits:
            data = edits[name].encode()
            if digest(target) != hashlib.sha256(data).hexdigest():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            written[name] = hashlib.sha256(data).hexdigest()
            continue
        try:
            git(tree, "checkout", "HEAD", "--", name)  # the candidate no longer changes it: back to the baseline
        except subprocess.CalledProcessError:
            target.unlink(missing_ok=True)  # the candidate had added it
        del written[name]
    write_json(directory / RECORD, record)  # atomic: an interrupted write leaves the previous record
    return {"path": tree, "created": created, "foreign": sorted(kept), "outdated": False, "moved": None}


def remove(root, directory, task_id, build=()):
    """Remove the task's worktree unless it holds work the controller did not write. Returns those files."""
    tree = location(root, task_id)
    if tree.exists():
        record = load(directory) if (tree / ".git").exists() else None
        if not record:
            raise FactoryError(f"{tree} exists, but the factory has no record of writing it, so it is left as it "
                               "is. Delete the folder yourself when you have looked at it")
        kept = retire(root, tree, record, build)
        if kept:
            return kept
    (directory / RECORD).unlink(missing_ok=True)
    return []
