import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import tomllib
from datetime import datetime, timezone


class FactoryError(Exception):
    pass


class Blocked(FactoryError):
    pass


def require(condition, message):
    if not condition:
        raise Blocked(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def json_sha(value):
    return sha(json.dumps(value, sort_keys=True, ensure_ascii=True).encode())


def relative_path(value):
    require(isinstance(value, str) and value and "\\" not in value, "Invalid repository path")
    path = PurePosixPath(value)
    require(not path.is_absolute() and str(path) == value
            and all(part not in {".", "..", ".git", "target"} and not part.startswith(".env")
                    for part in path.parts), f"Invalid repository path: {value!r}")
    return path


def safe_path(root, name):
    current = root
    for part in relative_path(name).parts:
        current = current / part
        require(not current.is_symlink(), f"Symlink is outside factory scope: {name}")
    return current


def atomic_write(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as sink:
        temp = Path(sink.name)
        try:
            os.fchmod(sink.fileno(), mode)
            sink.write(data)
            sink.flush()
            os.fsync(sink.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, value):
    atomic_write(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode())


def local_overrides(cfg, root):
    local = safe_path(root, "factory.local.toml")
    if not local.is_file():
        return
    with local.open("rb") as source:
        overrides = tomllib.load(source)
    require(set(overrides) <= {"factory", "quality", "providers", "roles", "pipelines", "display"},
            "Unsupported local configuration section")
    # Presentation only, and checked leniently where it is used: a wrong value never stops the factory.
    cfg["display"] = {**cfg.get("display", {}), **overrides.get("display", {})}
    options = {"factory": {"subscription_confirmed", "interactive", "context_budget_bytes", "context_budgets"},
               "quality": {"jdk_homes"}}
    for section, keys in options.items():
        changes = overrides.get(section, {})
        require(set(changes) <= keys, f"Unsupported local {section} options")
        cfg[section].update(changes)
    for name, changes in overrides.get("providers", {}).items():
        require(name in cfg["providers"] and set(changes) <= {"executable", "default_model"},
                "Invalid local provider override")
        cfg["providers"][name].update(changes)
    role_keys = {"provider", "model", "effort", "instructions"}
    for name, changes in overrides.get("roles", {}).items():
        require(set(changes) <= role_keys, "Invalid local role override")
        cfg["roles"].setdefault(name, {}).update(changes)
    for name, changes in overrides.get("pipelines", {}).items():
        require(set(changes) <= {"workflow", "independence", "assign", "overrides"},
                "Invalid local pipeline override")
        # The shared configuration says which pipelines there are. Personal settings adjust one, never add one.
        require(name in cfg["pipelines"], f"Unknown pipeline in {local.name}: {name}. "
                f"There are: {', '.join(sorted(cfg['pipelines']))}")
        pipeline = cfg["pipelines"][name]
        for key, value in changes.items():
            if key in {"assign", "overrides"}:
                pipeline.setdefault(key, {}).update(value)
            else:
                pipeline[key] = value


def load_config(path, *, include_local=True):
    with path.open("rb") as source:
        cfg = tomllib.load(source)
    require(cfg.get("schema_version") == 2, "Unsupported factory.toml schema")
    if include_local:
        local_overrides(cfg, path.parent)
    legacy = safe_path(path.parent, "local/legacy-tasks.toml")
    if include_local and legacy.is_file():
        with legacy.open("rb") as source:
            archived = tomllib.load(source)
        require(set(archived) == {"tasks"} and not (archived["tasks"].keys() & cfg["tasks"].keys()),
                "Invalid archived task configuration")
        cfg["tasks"].update(archived["tasks"])
    budget = cfg["budget"]
    require(type(budget["additional_api_budget"]) is int and budget["additional_api_budget"] == 0
            and all(budget.get(k) is False for k in
                    ("allow_api_keys", "allow_paid_apis", "allow_overages", "allow_new_subscriptions")),
            "Only zero-additional-cost subscription mode is implemented")
    settings = cfg["factory"]
    require(settings["require_human_approval"] is True and settings["resume"] == "checkpoint"
            and type(settings["parallel_reviews"]) is bool
            and all(type(settings[k]) is int and settings[k] > 0
                    for k in ("timeout_seconds", "heartbeat_seconds"))
            and type(settings["max_correction_iterations"]) is int
            and settings["max_correction_iterations"] >= 0,
            "Invalid factory policy or correction limit")
    require(all(type(settings.get(key, default)) is bool for key, default in
                (("interactive", True), ("subscription_confirmed", False)))
            and type(settings.get("context_budget_bytes", 10240)) is int
            and 2048 <= settings.get("context_budget_bytes", 10240) <= 100000
            and all(type(n) is int and 2048 <= n <= 100000 for n in settings.get("context_budgets", {}).values()),
            "Invalid local consent, interactive setting or context budget")
    require(settings["local_directory"] == ".ai-factory/local", "State must stay in the ignored local area")
    interfaces = {
        "codex": (["exec"], "read-only", "chatgpt"),
        "claude": (["-p"], "read-only", "claude.ai"),
        "gemini": ([], "isolated-plan", "google-subscription"),
    }
    require(set(cfg["providers"]) == set(interfaces), "Unsupported provider set")
    for name, provider in cfg["providers"].items():
        require((provider["arguments"], provider["permissions"], provider["authentication"]) == interfaces[name]
                and isinstance(provider["executable"], str) and provider["executable"]
                and not provider["executable"].startswith("-"), f"Unsupported {name} CLI or permissions")
        require(re.fullmatch(r"[A-Za-z0-9._-]+", provider.get("default_model", "unset")),
                f"Invalid default model for {name}")
    require(cfg["providers"]["claude"]["requires_explicit_authorization"] is True,
            "Claude requires explicit authorization")
    for name, pipeline in cfg["pipelines"].items():
        require(pipeline["workflow"] == "tdd", f"Unknown workflow: {name}")
        require(type(pipeline.get("plan", True)) is bool, f"Invalid plan setting in {name}")
        require(type(pipeline.get("retired", False)) is bool, f"Invalid retired setting in {name}")
        require(set(pipeline.get("overrides", {})) <= set(cfg["roles"]), f"Unknown role in {name}")
        # A pipeline is the steps a task goes through. Who runs a role, on which model and with what effort,
        # is the role's own setting, the same in every pipeline. Only a retired pipeline keeps what it had.
        require(pipeline.get("retired") or not pipeline.get("overrides"),
                f"Pipeline {name} cannot set a provider, model or effort: set them per role under [roles.NAME]")
        roles = STAGE_ROLES
        require(set(pipeline.get("assign", {})) <= set(roles)
                and set(pipeline.get("assign", {}).values()) <= set(cfg["roles"]), f"Invalid stage roles in {name}")
        for role in cfg["roles"]:
            profile(cfg, name, role)
        mode = pipeline.get("independence", "provider")
        require(mode in {"provider", "session"}, f"Unknown independence mode: {name}")
        primary = {role: profile(cfg, name, assigned_role(cfg, name, role))["provider"] for role in roles}
        if mode == "provider":
            require(cross_provider(primary, independent_reviewers(pipeline)),
                    f"{name} must preserve cross-provider review independence")
    require(cfg["default_pipeline"] in offered(cfg), "Unknown or retired default pipeline")
    quality = cfg["quality"]
    require(quality["reactor"] == ["mvn", "-B", "-ntp", "clean", "verify"]
            and quality["diff"] == ["git", "diff", "--check"]
            and quality["consumer"] == ["scripts/test-consumers.sh"],
            "Quality commands must match the supported Maven and Git checks")
    require(quality["modules"] and len(set(quality["modules"])) == len(quality["modules"])
            and all(module == "." or str(relative_path(module)) == module for module in quality["modules"]),
            "Invalid Maven module paths")
    require(quality["java_versions"] and len(set(quality["java_versions"])) == len(quality["java_versions"])
            and all(type(v) is int and v >= 11 for v in quality["java_versions"])
            and quality["consumer_java"] in quality["java_versions"]
            and type(quality["require_all_java_versions"]) is bool, "Invalid Java matrix")
    require(all(str(v) in {"11", "21"} and isinstance(path, str) and Path(path).expanduser().is_absolute()
                for v, path in quality.get("jdk_homes", {}).items()), "Local JDK homes must be absolute paths")
    workspace = cfg["workspace"]
    for path in workspace["files"] + [p.rstrip("/") for p in workspace["prefixes"]]:
        relative_path(path)
    require(all(p.endswith("/") for p in workspace["prefixes"]), "Workspace prefixes must end with /")
    for alias, task in cfg["tasks"].items():
        require(all(isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9_-]+", x)
                    for x in (alias, task["id"])), "Invalid task ID")
        require(str(relative_path(task["directory"])).startswith(".ai-factory/runs/"), "Invalid task location")
        for path in task["test_files"] + task["implementation_files"]:
            relative_path(path)
            require(selected(cfg, path), f"Task path is outside its snapshot: {path}")
        require(task["test_files"] and task["implementation_files"]
                and not set(task["test_files"]) & set(task["implementation_files"])
                and all("/src/test/" in p for p in task["test_files"])
                and all("/src/main/" in p or p.endswith(".md") for p in task["implementation_files"]),
                "Task must separate test and implementation paths")
        red = task["red"]
        require(len(red) == 8 and red[:4] == ["mvn", "-B", "-ntp", "-pl"]
                and re.fullmatch(r"[A-Za-z0-9_-]+", red[4])
                and red[5:7] == ["clean", "test"] and re.fullmatch(r"-Dtest=[A-Za-z0-9_]+", red[7])
                and re.fullmatch(r"[A-Za-z0-9_.]+", task["red_suite"])
                and red[7][7:] == task["red_suite"].rsplit(".", 1)[-1]
                and task["red_marker"] and type(task["consumer_required"]) is bool, "Invalid focused RED gate")
    require(len({task["id"] for task in cfg["tasks"].values()}) == len(cfg["tasks"]), "Duplicate task ID")
    return cfg


STAGE_ROLES = ("planner", "orchestrator", "developer", "architect", "tester", "test_writer",
               "code_reviewer", "security_reviewer", "refiner", "documentation")


def cross_provider(primary, reviewers):
    """True when no writer shares a provider with a reviewer, and tests and production come from different ones."""
    return (primary["architect"] != primary["tester"]
            and all(primary[writer] != primary[reviewer]
                    for writer in ("planner", "orchestrator", "developer", "documentation", "test_writer")
                    for reviewer in reviewers)
            and primary["tester"] != primary["developer"] and primary["test_writer"] != primary["developer"])


def offered(cfg):
    """The pipelines a new task can get. A retired one stays readable, so a task already on it runs as approved."""
    return sorted(name for name, pipeline in cfg["pipelines"].items() if not pipeline.get("retired"))


def independent_reviewers(pipeline):
    """The reviewers a pipeline keeps independent of its writers. Security work goes through a pipeline with a
    plan stage and brings the security reviewer with it, so such a pipeline must be able to carry one."""
    security = pipeline.get("extra_security_review") or pipeline.get("plan", True)
    return {"architect", "code_reviewer"} | ({"security_reviewer"} if security else set())


def assigned_role(cfg, pipeline, role):
    return cfg["pipelines"][pipeline].get("assign", {}).get(role, role)


def profile(cfg, pipeline, role):
    overrides = cfg["pipelines"][pipeline].get("overrides", {}).get(role, {})
    require(set(overrides) <= {"provider", "model", "effort", "instructions"}, f"Invalid override for {role}")
    result = {**cfg["roles"][role], **overrides}
    require(result["provider"] in cfg["providers"] and re.fullmatch(r"[A-Za-z0-9._-]+", result["model"])
            and result.get("effort") in {None, "low", "medium", "high", "xhigh", "max", "ultra"},
            f"Invalid provider, model or effort for {role}")
    require(str(relative_path(result["instructions"])).startswith("agents/"), f"Invalid role path for {role}")
    require(result.get("effort") != "ultra" or result["provider"] == "codex", f"Unsupported effort for {role}")
    return result


def selected(cfg, name):
    return name in cfg["workspace"]["files"] or any(name.startswith(p) for p in cfg["workspace"]["prefixes"])


def git_read(root, *args):
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    return subprocess.check_output(["git", "-c", "core.fsmonitor=false", *args], cwd=root, env=environment,
                                   timeout=30)


def enumerate_source(root, cfg):
    tracked = set(git_read(root, "ls-files", "-z", "--cached").split(b"\0"))
    extras = set(git_read(root, "ls-files", "-z", "--others", "--exclude-standard").split(b"\0"))
    names = [os.fsdecode(p) for p in sorted(tracked | extras) if p and selected(cfg, os.fsdecode(p))]
    extra_names = [name for name in names if os.fsencode(name) in extras]
    return names, extra_names


def read_manifest(root, names):
    manifest = {}
    fingerprint = hashlib.sha256()
    for name in sorted(set(names), key=os.fsencode):
        relative = relative_path(name)
        parent = root if relative.parent == PurePosixPath(".") else safe_path(root, relative.parent.as_posix())
        path = parent / relative.name
        if path.is_symlink():
            kind, data = b"L", os.fsencode(os.readlink(path))
        elif path.is_file():
            kind, data = (b"X" if path.stat().st_mode & 0o111 else b"F"), path.read_bytes()
        else:
            kind, data = b"M", b""
        digest = hashlib.sha256(data).digest()
        fingerprint.update(os.fsencode(name) + b"\0" + kind + digest)
        manifest[name] = {"kind": kind.decode(), "sha256": digest.hex()}
    return fingerprint.hexdigest(), manifest


def identity(root, cfg):
    names, untracked = enumerate_source(root, cfg)
    fingerprint, manifest = read_manifest(root, names)
    return {"commit": git_read(root, "rev-parse", "HEAD").decode().strip(), "fingerprint": fingerprint,
            "untracked": untracked, "manifest": manifest}


def snapshot(root, destination, baseline):
    require(not destination.exists(), "Snapshot destination already exists")
    destination.mkdir(mode=0o700, parents=True)
    files = baseline["manifest"]
    for name, entry in files.items():
        source = safe_path(root, name)
        if entry["kind"] == "M":
            continue
        require(entry["kind"] in {"X", "F"} and source.is_file(), f"Unsupported snapshot entry: {name}")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(0o700 if entry["kind"] == "X" else 0o600)
    require(read_manifest(destination, files)[0] == baseline["fingerprint"], "Source changed while snapshotting")


def tree_signature(root):
    names = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_symlink() or not p.is_dir()]
    # Scope validation also stops unexpected symlinks and build artifacts created by a reviewer.
    require(not any((root / name).is_symlink() for name in names), "Unexpected snapshot symlink")
    return read_manifest(root, names)[0]


TRANSITIONS = {
    "BACKLOG": {"REFINING", "PLANNING", "PLAN_REVIEW"},
    "REFINING": {"REFINED"},
    # TEST_IMPLEMENTATION: a pipeline without a plan stage works from the approved specification.
    "REFINED": {"PLANNING", "REFINING", "TEST_IMPLEMENTATION"},
    "PLANNING": {"PLAN_READY"},
    "PLAN_READY": {"PLAN_REVIEW"},
    "PLAN_REVIEW": {"CHANGES_REQUIRED", "PLAN_APPROVAL_REQUIRED"},
    "CHANGES_REQUIRED": {"PLAN_READY"},
    "PLAN_APPROVAL_REQUIRED": {"TEST_IMPLEMENTATION"},
    # GREEN_VERIFICATION: tests corrected after a final review on the GREEN-only route; the implementation stays.
    "TEST_IMPLEMENTATION": {"RED_VERIFICATION", "IMPLEMENTATION", "GREEN_VERIFICATION"},
    "RED_VERIFICATION": {"IMPLEMENTATION", "TEST_IMPLEMENTATION"},
    # TEST_IMPLEMENTATION: on the GREEN-only route the implementation writer attributes a Maven failure to a test.
    "IMPLEMENTATION": {"GREEN_VERIFICATION", "TEST_IMPLEMENTATION"},
    "GREEN_VERIFICATION": {"FINAL_REVIEW", "IMPLEMENTATION"},
    "FINAL_REVIEW": {"FINAL_APPROVAL_REQUIRED", "IMPLEMENTATION", "TEST_IMPLEMENTATION"},
    "FINAL_APPROVAL_REQUIRED": {"COMPLETED"},
    "COMPLETED": set(),
}
INTERRUPTED = {"BLOCKED", "FAILED", "PAUSED", "CANCELLED"}


class State:
    def __init__(self, directory, task, pipeline=None):
        self.directory = directory
        self.file = directory / "state.json"
        require(not self.file.is_symlink(), "Unsafe state path")
        if self.file.exists():
            self.data = json.loads(self.file.read_text())
            require(self.data["task_id"] == task["id"], "State task ID mismatch")
            require(pipeline is None or pipeline == self.data["pipeline"], "Pipeline is pinned to the task")
        else:
            self.data = {"task_id": task["id"], "pipeline": pipeline, "stage": "BACKLOG", "events": [],
                         "approvals": {}, "reviews": {}, "gates": [], "runs": [], "edits": {},
                         "plan_revisions": 0, "corrections": 0}

    @contextlib.contextmanager
    def lock(self):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.directory / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Blocked("Another controller owns this task") from error
            yield

    def save(self):
        write_json(self.file, self.data)

    def move(self, stage, note):
        old = self.data["stage"]
        if stage in INTERRUPTED:
            if old not in INTERRUPTED:
                self.data["resume_stage"] = old
        elif old in INTERRUPTED:
            require(stage == self.data.get("resume_stage"), "Resume must restore the last checkpoint")
        else:
            require(stage in TRANSITIONS[old], f"Invalid transition {old} → {stage}")
        self.data["stage"] = stage
        self.data["events"].append({"from": old, "to": stage, "at": now(), "note": note})
        self.save()
        print(f"[FACTORY] {stage} · {note}", flush=True)
