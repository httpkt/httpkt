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

from .core import FactoryError, safe_path


RECORD = "worktree.json"  # in the task's local directory: what the controller last wrote, per file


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
    path = directory / RECORD
    return json.loads(path.read_text()) if path.is_file() else None


def exists(root, directory, task_id):
    return load(directory) is not None and (location(root, task_id) / ".git").exists()


def changed(tree):
    """Every path that differs from the worktree's baseline commit, untracked files included."""
    names, origin = [], False
    for field in os.fsdecode(git(tree, "status", "--porcelain", "-z", "--untracked-files=all")).split("\0"):
        if field and not origin:
            names.append(field[3:])
        origin = bool(field) and not origin and field[0] in "RC"  # a rename is followed by the name it came from
    return names


def foreign(tree, written):
    """Files in the worktree that are not what the controller last wrote there: somebody else's work."""
    return sorted(name for name in set(changed(tree)) | set(written)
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
    git(root, "worktree", "remove", "--force", str(tree))
    try:
        tree.parent.rmdir()  # the shared parent, when this was the last task in it
    except OSError:
        pass


def sync(root, directory, task_id, baseline, edits):
    """Bring the task's worktree to the current candidate, creating it when it is missing.

    Returns where it is, whether it was created now, and the files it left alone because they were
    changed there by someone else. Those are never overwritten and never part of the candidate.
    """
    tree, record = location(root, task_id), load(directory)
    present = (tree / ".git").exists()
    if record and present and record["fingerprint"] != baseline["fingerprint"]:
        # A new baseline was approved: the old view no longer starts where this task starts.
        kept = foreign(tree, record["written"])
        if kept:
            return {"path": tree, "created": False, "foreign": kept, "outdated": True}
        discard(root, tree)
        record = None
    created = not (record and present)
    if created:
        create(root, tree, task_id, baseline)
        record = {"fingerprint": baseline["fingerprint"], "written": {}}
    written = record["written"]
    kept = set(foreign(tree, written))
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
    directory.mkdir(parents=True, exist_ok=True)
    (directory / RECORD).write_text(json.dumps(record, indent=2, sort_keys=True))
    return {"path": tree, "created": created, "foreign": sorted(kept), "outdated": False}


def remove(root, directory, task_id):
    """Remove the task's worktree unless it holds work the controller did not write. Returns those files."""
    tree, record = location(root, task_id), load(directory)
    if record and (tree / ".git").exists():
        kept = foreign(tree, record["written"])
        if kept:
            return kept
        discard(root, tree)
    (directory / RECORD).unlink(missing_ok=True)
    return []
