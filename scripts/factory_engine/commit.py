"""The approved candidate as one local commit on a branch of its own, for the owner to merge.

The commit is the approved baseline commit plus the candidate's files, built in a temporary index. The
working tree, the owner's index and the IDE worktree are neither read nor written, so nothing unrelated
can come along. Nothing is merged or pushed. No model is called and nothing is built: that the commit is
the candidate the build checks ran on is proved by its hashes, not by running them again.

Like the worktree, this module is outside the policy hash.
"""
import hashlib
import os
import subprocess
import tempfile
import textwrap
from pathlib import Path

from .core import Blocked, require, selected
from .rules import OWNER


TYPES = {"feature": "feat", "improvement": "feat", "bug": "fix", "security": "fix", "refactor": "refactor",
         "docs": "docs"}
MODES = {"F": "100644", "X": "100755", "L": "120000"}  # a manifest entry's kind as Git stores it


def git(root, *args, data=None, index=None, check=True):
    """Git with the owner's own identity and configuration, and never a prompt."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    if index:
        environment["GIT_INDEX_FILE"] = str(index)
    done = subprocess.run(["git", "--literal-pathspecs", "-c", "core.fsmonitor=false", *args], cwd=root,
                          env=environment, input=data, timeout=60, capture_output=True)
    if check and done.returncode:
        raise Blocked(f"git {args[0]} failed: {os.fsdecode(done.stderr).strip()}")
    return done


def text(root, *args, **options):
    return os.fsdecode(git(root, *args, **options).stdout).strip()


def branch(task_id):
    return f"factory/{task_id}"


def fingerprint(manifest):
    """The source fingerprint of a stored manifest, as core.read_manifest computes it from the files."""
    digest = hashlib.sha256()
    for name in sorted(manifest, key=os.fsencode):
        digest.update(os.fsencode(name) + b"\0" + manifest[name]["kind"].encode()
                      + bytes.fromhex(manifest[name]["sha256"]))
    return digest.hexdigest()


def uncommitted(root, cfg, baseline):
    """Source files of the approved baseline that the baseline commit does not hold in that form.

    The build checks ran on the owner's working tree as it was. Only when that was the commit itself is
    "the baseline commit plus the candidate" the thing they verified.
    """
    committed = {}
    for line in git(root, "ls-tree", "-r", "-z", baseline["commit"]).stdout.split(b"\0"):
        if line:
            entry, name = line.split(b"\t", 1)
            committed[os.fsdecode(name)] = (entry.split()[0].decode(), entry.split()[2].decode())
    manifest = baseline["manifest"]
    names = [name for name in committed if selected(cfg, name) and name not in manifest]
    # A file that is missing on one side or has another mode differs without being read.
    names += [name for name, entry in manifest.items()
              if committed.get(name, (None, None))[0] != MODES.get(entry["kind"])]
    compared = [name for name, entry in manifest.items() if entry["kind"] in MODES and name not in names]
    blobs = contents(root, [committed[name][1] for name in compared])
    names += [name for name in compared
              if hashlib.sha256(blobs[committed[name][1]]).hexdigest() != manifest[name]["sha256"]]
    return sorted(names)


def contents(root, blobs):
    """The content of each of these blobs, read by one Git process."""
    out = git(root, "cat-file", "--batch", data="".join(f"{blob}\n" for blob in blobs).encode()).stdout
    found, at = {}, 0
    for blob in blobs:
        end = out.index(b"\n", at)  # "<object> blob <size>", then the content and a newline
        size = int(out[at:end].split()[2])
        found[blob] = out[end + 1:end + 1 + size]
        at = end + 2 + size
    return found


def holds(root, made, base, edits):
    """True when this commit is the baseline commit plus exactly the candidate's files, and nothing else."""
    if text(root, "rev-list", "--parents", "-1", made).split()[1:] != [base]:
        return False
    changed = {os.fsdecode(name) for name in git(root, "diff", "--name-only", "-z", base, made).stdout.split(b"\0")
               if name}
    return changed <= set(edits) and all(
        (found := git(root, "cat-file", "blob", f"{made}:{name}", check=False)).returncode == 0
        and found.stdout == content.encode() for name, content in edits.items())


def trailer(candidate):
    return f"Factory-Candidate: {candidate}"


def recorded(root, candidate):
    """The newest commit that names this candidate in its message and the branches it is in, or None."""
    found = text(root, "log", "--all", "-1", "--format=%H", "--fixed-strings", f"--grep={trailer(candidate)}")
    if not found:
        return None
    return found, text(root, "branch", "--all", "--contains", found, "--format=%(refname:short)").split()


def header(kind, names, title, room=72, project=""):
    """type(scope): title, from the kind of task and the one top-level folder its files are in, if it is one.
    A folder named after the project, as shop-dsl in the project shop, gives the scope dsl."""
    areas = {name.split("/", 1)[0] for name in names if "/" in name}
    start = TYPES.get(kind, "chore") + (f"({areas.pop().removeprefix(project + '-')})" if len(areas) == 1
                                       else "") + ": "
    if len(start + title) > room:
        title = title[:room - len(start) - 1].rsplit(" ", 1)[0] + "…"
    return start + title


def available(flow):
    """Whether this task's candidate can become a commit of its own. Reads Git and changes nothing.

    Returns the commit that already holds the candidate on the task's branch, or None when the branch is
    free. Raises Blocked when the commit must not be made.
    """
    root, base, name = flow.root, flow.data["baseline"], branch(flow.task["id"])
    require(git(root, "cat-file", "-e", base["commit"] + "^{commit}", check=False).returncode == 0,
            f"The approved baseline commit {base['commit'][:10]} is no longer in this repository")
    changed = uncommitted(root, flow.cfg, base)
    require(not changed, "The approved baseline held source files that were not committed ("
            + ", ".join(changed[:5]) + (f" and {len(changed) - 5} more" if len(changed) > 5 else "")
            + "), so the baseline commit plus the candidate is not what the build checks ran on. "
            f"Apply the candidate yourself: git apply {flow.state.directory.relative_to(root).as_posix()}/candidate.diff")
    tip = git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False)
    if tip.returncode == 0:
        # Its tip must be the candidate and nothing more: a commit added on top was never verified.
        made = os.fsdecode(tip.stdout).strip()
        require(holds(root, made, base["commit"], flow.data["edits"]),
                f"The branch {name} already exists and is not exactly this candidate on the approved baseline. "
                "It is left as it is: rename or delete it yourself, then run the command again")
        return made
    elsewhere = recorded(root, flow.candidate_hash())
    if elsewhere:
        raise Blocked(f"This candidate is already committed as {elsewhere[0][:10]}"
                      + (f", which is in {', '.join(elsewhere[1])}" if elsewhere[1] else "")
                      + ". No branch was created")
    return None


def position(root, base, names, name):
    """Where HEAD is compared with the approved baseline, and so what bringing the commit in will take."""
    if text(root, "rev-parse", "HEAD") == base:
        return f"HEAD is the approved baseline: git merge --ff-only {name} brings the commit in."
    if git(root, "merge-base", "--is-ancestor", base, "HEAD", check=False).returncode:
        return (f"The approved baseline {base[:10]} is not in the history of HEAD. The branch holds exactly what "
                "was verified; where it goes from there is yours to decide.")
    ahead = int(text(root, "rev-list", "--count", f"{base}..HEAD"))
    start = f"HEAD is {ahead} commit{'s' * (ahead > 1)} past the approved baseline"
    touched = text(root, "diff", "--name-only", base, "HEAD", "--", *names).splitlines()
    if touched:
        return (f"{start}, and they change files the candidate changes: {', '.join(touched)}. The branch holds "
                f"exactly what was verified; git merge {name} is yours to resolve and test.")
    return (f"{start}; none of them changes a file of the candidate. git merge {name} brings the commit in. "
            "The two together have not been built.")


def plan(flow, first=None):
    """Everything about the commit, decided and checked before anything is written."""
    data, key = flow.data, flow.task["id"]
    require(data["stage"] == "COMPLETED", f"{key} has no final approval yet, and only an approved candidate is "
                                          "committed")
    flow.prepare()  # the archived final approval still names the stored candidate and its exported diff
    base, binding, candidate = data["baseline"], data["approvals"]["final"]["binding"], flow.candidate_hash()
    require(data["edits"] and binding["diff_hash"] == binding["tested"] == data.get("verified_candidate") == candidate
            and binding["exported_diff"] == data["exported_diff"]["sha256"]
            and binding["baseline_commit"] == base["commit"]
            and binding["source_fingerprint"] == base["fingerprint"] == fingerprint(base["manifest"]),
            "The stored candidate is not the one the final approval names")
    require(first is None or (first.strip() and "\n" not in first.strip()), "--message is the first line: one line")
    title = data.get("refinement", {}).get("title")
    require(title or first, "This task has no saved refinement title. Pass --message to set the commit subject")
    name, existing = branch(key), available(flow)
    summary = f"Factory task {key} ({flow.pipeline})"
    if title:
        summary += f": {title}"
    approval = data["approvals"]["final"]
    actor = approval.get("actor", OWNER)  # an approval stored before actors were recorded was a person's
    by = "the owner" if actor == OWNER else f"an automatic run ({actor.removeprefix('automatic · ')})"
    message = "\n".join([
        first.strip() if first else header(flow.task.get("kind"), data["edits"], title, project=flow.cfg.get("project") or ""), "",
        textwrap.fill(summary, 72), "",
        textwrap.fill("The exact candidate that passed the build checks and the independent final review. "
                      f"Final approval by {by}: {approval['at']}.", 72, break_long_words=False,
                      break_on_hyphens=False), "",
        f"Factory-Task: {key}", trailer(candidate), ""])
    return {"task": key, "branch": name, "base": base["commit"], "edits": data["edits"], "message": message,
            "existing": existing, "position": position(flow.root, base["commit"], sorted(data["edits"]), name)}


def create(root, planned):
    """Write the commit and the branch. Returns the new commit. No file, index or other branch is touched."""
    base, edits = planned["base"], planned["edits"]
    with tempfile.TemporaryDirectory(prefix="factory-index-") as temporary:
        index = Path(temporary) / "index"
        git(root, "read-tree", base, index=index)
        for name, content in sorted(edits.items()):
            blob = text(root, "hash-object", "-w", "--no-filters", "--stdin", data=content.encode())
            listed = text(root, "ls-files", "--stage", "--", name, index=index).split()
            git(root, "update-index", "--add", "--cacheinfo", f"{listed[0] if listed else '100644'},{blob},{name}",
                index=index)
        tree = text(root, "write-tree", index=index)
    made = text(root, "commit-tree", tree, "-p", base, data=planned["message"].encode())
    require(holds(root, made, base, edits), "The commit would not be exactly the candidate. Nothing was created")
    # The empty old value makes this fail, and change nothing, if the branch has appeared in the meantime.
    git(root, "update-ref", f"refs/heads/{planned['branch']}", made, "")
    return made
