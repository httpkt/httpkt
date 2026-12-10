"""Local task intake, bounded discovery and refinement validation."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from .core import (atomic_write, build_output, enumerate_source, git_read, relative_path, require, safe_path, selected,
                   sha, write_json)
from .providers import redact


KINDS = {"feature", "bug", "improvement", "security", "refactor", "docs"}
PRIORITIES = {"P0", "P1", "P2", "P3"}
CHANGELOG = "CHANGELOG.md"
MAX_EDIT_HUNKS = 24
MAX_EDIT_CHARS = 16_000
MAX_NEW_FILE_CHARS = 32_768
HEADINGS = ("Problem", "User value", "Current behavior", "Desired behavior", "Requirements",
            "Acceptance criteria", "Examples", "Scope", "Security and compatibility", "Dependencies",
            "Out of scope", "Uncertainties")
RISKS = ("low", "normal", "security", "deep")
REFINEMENT = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "outcome": {"type": "string", "enum": ["ready", "duplicate", "already_implemented", "needs_clarification"]},
        "title": {"type": "string"},
        "risk": {"type": "string", "enum": ["low", "normal", "security", "deep"]},
        "pipeline": {"type": "string"},
        "verification": {"type": "string", "enum": ["red", "green"]},
        **{k: {"type": "array", "items": {"type": "string"}} for k in
           ("paths", "test_files", "implementation_files", "findings")},
        "red_suite": {"type": ["string", "null"],
                      "description": "For RED: the fully qualified test class as Surefire reports it "
                                     "(package.ClassName), never a file path. Null for GREEN."},
    },
}
REFINEMENT["required"] = list(REFINEMENT["properties"])


@contextmanager
def intake_lock(local):
    local.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(local / "intake.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def load_tasks(root, cfg):
    parent = safe_path(root, ".ai-factory/local/tasks")
    for directory in sorted(parent.glob("F[0-9]*")):
        require(not directory.is_symlink(), "Task directory symlink is unsafe")
        meta = directory / "intake.json"
        if not meta.is_file():
            continue
        task = json.loads(safe_path(directory, "intake.json").read_text())
        require(re.fullmatch(r"F\d{3,}", directory.name) and task["id"] == directory.name
                and task["id"] not in cfg["tasks"], "Invalid or duplicate registered task ID")
        task.update(directory=directory.relative_to(root).as_posix(), spec="SPEC.md")
        cfg["tasks"][task["id"]] = task


def title_key(title):
    return " ".join(re.findall(r"\w+", title.casefold()))


def register(root, cfg, text, kind, priority, dependencies, *, imported=False, title=None):
    require(kind in KINDS, "Unknown task kind")
    require(priority in PRIORITIES, "Unknown task priority")
    text = text.strip()
    require(text and len(text.encode()) <= 32768 and redact(text) == text,
            "Intake is empty, over 32 KB, or contains credential-shaped text")
    summary = next((line.lstrip("# ").strip() for line in text.splitlines() if line.strip("# ")), "")
    title = title or summary[:140]
    require(title_key(title), "Task title is required")
    local = safe_path(root, ".ai-factory/local")
    with intake_lock(local):
        cfg["tasks"].clear()
        load_tasks(root, cfg)
        require(set(dependencies) <= set(cfg["tasks"]), "Dependency must be a registered task ID")
        digest = sha(text.encode())
        for key, task in cfg["tasks"].items():
            if title_key(task.get("title", "")) == title_key(title) or task.get("intake_hash") == digest:
                return key, False
        ids = [int(key[1:]) for key in cfg["tasks"] if re.fullmatch(r"F\d{3,}", key)]
        parent = safe_path(local, "tasks")
        ids += [int(p.name[1:]) for p in parent.glob("F*") if re.fullmatch(r"F\d{3,}", p.name)]
        key = f"F{max(ids, default=0)+1:03d}"
        directory = parent / key
        directory.mkdir(mode=0o700, parents=True)
        spec = text + "\n" if imported else f"# {key} · {title}\n\n## Request\n\n{text}\n"
        atomic_write(directory / "SPEC.md", spec.encode())
        write_json(directory / "intake.json", {"id": key, "title": title, "kind": kind, "priority": priority,
                                               "dependencies": list(dict.fromkeys(dependencies)),
                                               "intake_hash": digest, "imported": imported})
        return key, True


def discovery(root, cfg, task, spec):
    names, _ = enumerate_source(root, cfg)
    code = [p for p in names if cfg["file_rules"].is_source(p)]
    terms = list(dict.fromkeys(word.lower() for word in re.findall(r"[A-Za-z][\w-]{2,}", spec)
                              if word.lower() not in {"the", "for", "and", "with", "feature", "support", "request", "http"}))
    terms = terms[:14]
    matches = []
    if shutil.which("rg") and terms and code:
        pattern = "|".join(r"\b" + re.escape(word) + r"\b" for word in terms)
        result = subprocess.run(["rg", "-il", "-m", "3", "-e", pattern, "--", *code], cwd=root,
                                capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            matches = result.stdout.splitlines()
    candidates = sorted(set(matches) | set(code), key=lambda p: (
        -sum(word in Path(p).stem.lower() for word in terms), p not in matches, p))
    paths = candidates[:8]
    excerpts = []
    for path in ["AGENTS.md", "README.md", "CHANGELOG.md", ".ai-factory/BACKLOG.md", *paths]:
        source = safe_path(root, path)
        if not source.is_file():
            continue
        lines = source.read_text(errors="replace").splitlines()
        if path == ".ai-factory/BACKLOG.md":
            lines = [line for line in lines if line.startswith("## R")]
        hits = [i for i, line in enumerate(lines)
                if any(re.search(r"\b" + re.escape(term) + r"\b", line, re.I) for term in terms)]
        if hits:
            ranges = sorted({j for i in hits[:3] for j in range(max(0, i-1), min(len(lines), i+2))})
            snippet = "\n".join(f"{j+1}: {lines[j][:240]}" for j in ranges)
            excerpts.append(f"{path}\n{snippet}")
    status = git_read(root, "status", "--short", "--", *paths, "README.md", "CHANGELOG.md").decode().strip()
    history = git_read(root, "log", "-4", "--format=%h %s", "--", *paths).decode().strip() if paths else ""
    delta = git_read(root, "diff", "--no-ext-diff", "--no-textconv", "--unified=1", "HEAD",
                     "--", *paths).decode(errors="replace").splitlines() if paths else []
    delta_excerpt = "\n".join(line[:200] for line in delta[:18])
    return paths, redact("\n\n".join([f"Relevant status:\n{status}", f"Recent relevant commits:\n{history}",
                                      f"Working-tree excerpt:\n{delta_excerpt}", *excerpts]))


def clean_title(title):
    """The commit title as it is stored: surrounding space and a final period are removed here, because a
    refinement call costs too much to refuse over them. English is asked for in the prompt and read by the
    owner at the scope approval; no word list can check it."""
    require(isinstance(title, str), "Invalid refinement title: a title is required")
    title = title.strip().rstrip(".").rstrip()
    require(0 < len(title) <= 60 and title.isprintable(),
            "Invalid refinement title: at most 60 characters on one line")
    return title


def task_risk(task, detail):
    """The refinement's rating, or security when the owner registered the task as that. Words in the
    description decide nothing: quoting a line of code that names a header is not a security task."""
    return "security" if task["kind"] == "security" else detail["risk"]


def risk_source(task, detail):
    return ("this task was registered as kind security" if task_risk(task, detail) != detail["risk"]
            else f"the refinement rated this task {detail['risk']}")


def planned_pipeline(cfg):
    return next((name for name, pipeline in cfg["pipelines"].items() if pipeline.get("plan", True)), None)


def planned_instead(cfg, task, detail):
    """The pipeline with a plan stage this task needs when the recommended one has none, else None.

    A recommendation of Fast for work above low risk is not an error to stop at: the task takes the
    pipeline with the plan and its reviews instead. Reads an answer that is not validated yet.
    """
    recommended = cfg["pipelines"].get(detail.get("pipeline")) if isinstance(detail.get("pipeline"), str) else None
    if recommended is None or recommended.get("plan", True) or detail.get("risk") not in RISKS:
        return None
    return None if task_risk(task, detail) == "low" else planned_pipeline(cfg)


def unplanned_refusal(cfg, task, detail):
    """Why a pipeline without a plan stage is refused for this task, and the command that goes on."""
    planned = planned_pipeline(cfg)
    onward = (f" Leave out --pipeline, or name one with a plan stage. The saved answer is judged again without "
              f"a new model call: ./factory refine {task['id']} --pipeline {planned}") if planned else ""
    return (f"Selected pipeline does not satisfy the task risk: {detail['pipeline']} has no plan stage and takes "
            f"low risk only, and {risk_source(task, detail)}.{onward}")


def validate_refinement(root, cfg, task, detail, spec):
    require(isinstance(detail, dict), "Invalid refinement metadata")
    title = clean_title(detail.get("title"))
    require(set(detail) == set(REFINEMENT["required"]), "Invalid refinement metadata")
    require(detail["outcome"] in REFINEMENT["properties"]["outcome"]["enum"]
            and detail["risk"] in RISKS
            and detail["verification"] in {"red", "green"}, "Invalid refinement outcome, risk or gate")
    risk = task_risk(task, detail)
    pipeline = detail["pipeline"]
    require(pipeline in cfg["pipelines"], "Selected pipeline does not exist")
    # Without a plan and its two independent reviews, only low-risk work is accepted. Security and deep risk
    # add the independent security review to the plan reviews and to the final review (Rules.security_review).
    require(risk == "low" or cfg["pipelines"][pipeline].get("plan", True), unplanned_refusal(cfg, task, detail))
    for key in ("paths", "test_files", "implementation_files", "findings"):
        values = detail[key]
        require(isinstance(values, list) and len(values) <= 16 and len(set(values)) == len(values)
                and all(isinstance(v, str) and v and len(v) <= 500 for v in values), f"Invalid refinement {key}")
    validate_scope(root, cfg, detail)
    prod = detail["implementation_files"]
    require(detail["outcome"] != "ready" or prod, "A ready specification requires concrete implementation scope")
    require(detail["outcome"] != "ready" or risk != "security" or task["kind"] == "docs" or detail["test_files"],
            "Security work requires independent adversarial tests")
    require(len(spec.encode()) <= 32768 and redact(spec) == spec and task["id"] in spec,
            "Invalid or oversized refined specification")
    headings = {re.sub(r"\s+\([^()]+\)$", "", line[3:].strip()).casefold()
                for line in spec.splitlines() if line.startswith("## ")}
    missing = [heading for heading in HEADINGS if heading.casefold() not in headings]
    require(not missing, f"Refined specification is missing required sections ({', '.join(missing)})")
    if (detail["outcome"] == "ready" and any(cfg["file_rules"].category(p) == "production" for p in prod)
            and CHANGELOG not in prod
            and len(prod) < 16 and selected(cfg, CHANGELOG) and cfg["file_rules"].writable_documentation(CHANGELOG)
            and safe_path(root, CHANGELOG).is_file()):
        # A change to shipped code has its changelog entry in the scope the owner approves, so the entry is
        # written, reviewed and approved with the code and is part of the candidate. Added here, not asked of
        # the model, so it never depends on one remembering it; only where a writer could have named it itself.
        prod = [*prod, CHANGELOG]
    return {**detail, "title": title, "risk": risk, "implementation_files": prod}


def validate_scope(root, cfg, detail):
    """The files a refinement reads and may change, checked against today's workspace, paths and
    classification. Used for a new refinement and again before a saved one is reused for a new baseline."""
    for path in detail["paths"]:
        require(selected(cfg, path) and safe_path(root, path).is_file(), f"Invalid context input: {path}")
    tests = detail["test_files"]
    prod = detail["implementation_files"]
    modules = set(cfg["quality"].get("modules", []))  # the top folders tests may be in, if the project lists any
    for path in detail["paths"] + tests + prod:
        require(not build_output(path, cfg["quality"]["build_directories"]),
                f"Path is inside a folder listed in build_directories: {path}")
    for path in tests + prod:
        relative_path(path)
        require(selected(cfg, path), f"Writer path is outside allowed project inputs: {path}")
        safe_path(root, path)
    files = cfg["file_rules"]
    for path in tests:
        require(files.writable_test(path),
                f"Test and production scope must be separate: {path} is not a source file in a test directory")
    for path in prod:
        require(files.writable_production(path) or files.writable_documentation(path),
                f"Test and production scope must be separate: {path} is neither a source file in a production "
                "directory nor writable documentation")
    require(not (set(tests) & set(prod)), "Test and production scope must be separate")
    require(not modules or all(p.split("/", 1)[0] in modules for p in tests),
            "Test files must belong to a configured module")
    if detail["verification"] == "red":
        suite = detail.get("red_suite")
        require(isinstance(suite, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]+", suite) and tests
                and len({path.split("/")[0] for path in tests}) == 1
                and (not modules or tests[0].split("/")[0] in modules)
                and any(path.rsplit("/", 1)[-1].rsplit(".", 1)[0] == suite.rsplit(".", 1)[-1] for path in tests),
                "RED requires a named test suite in one configured module")
        # Surefire reports package.ClassName; a bare class name would only fail later, at the RED gate.
        declared = {declared_suite(root, path) for path in tests
                    if path.rsplit("/", 1)[-1].rsplit(".", 1)[0] == suite.rsplit(".", 1)[-1]} - {None}
        require(not declared or suite in declared,
                "RED suite must be the fully qualified test class: " + " or ".join(sorted(declared)))


def declared_suite(root, path):
    """The class name Surefire reports for an existing test file that declares a package, else None."""
    file = safe_path(root, path)
    if not file.is_file():
        return None
    match = re.search(r"^[ \t]*package[ \t]+([A-Za-z_][A-Za-z0-9_.]*)", file.read_text(), re.M)
    return f"{match.group(1)}.{file.stem}" if match else None


def validate_edit_changes(root, edits, changes, allowed):
    require(isinstance(changes, list) and len(changes) <= MAX_EDIT_HUNKS, "Too many edit hunks")
    for change in changes:
        require(isinstance(change, dict) and set(change) == {"path", "before", "after"},
                "Use exactly path, before and after for edits")
        path, before, after = (change[key] for key in ("path", "before", "after"))
        require(isinstance(path, str) and path in allowed and isinstance(before, str) and isinstance(after, str)
                and "\0" not in before + after, "Invalid or out-of-scope edit hunk")
        new_file = not before and path not in edits and not safe_path(root, path).exists()
        limit = MAX_NEW_FILE_CHARS if new_file else MAX_EDIT_CHARS
        size = len(before) + len(after)
        require(size <= limit, f"Patch for {path} has {size} characters (limit {limit})")


def apply_edit_contract(root, edits, changes, allowed):
    validate_edit_changes(root, edits, changes, allowed)
    grouped = {}
    for change in changes:
        path, before, after = (change[key] for key in ("path", "before", "after"))
        if before == after:
            continue  # Valid and without effect: nothing to apply, and nothing worth a new model call.
        grouped.setdefault(path, []).append((before, after))
    files = []
    for name, hunks in grouped.items():
        path = safe_path(root, name)
        old = edits.get(name, path.read_text() if path.is_file() else None)
        if old is None:
            require(len(hunks) == 1 and hunks[0][0] == "", f"New file requires one insertion: {name}")
            files.append({"path": name, "content": hunks[0][1]})
            continue
        spans = []
        for before, after in hunks:
            require(before and old.count(before) == 1, f"Expected one exact anchor in {name}")
            index = old.index(before)
            spans.append((index, index + len(before), after))
        spans.sort()
        require(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), f"Overlapping edit hunks in {name}")
        result = old
        for start, end, after in reversed(spans):
            result = result[:start] + after + result[end:]
        files.append({"path": name, "content": result})
    return files
