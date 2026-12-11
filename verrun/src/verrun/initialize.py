"""verrun init: make a repository ready for Verrun, without a model wherever that is possible.

init reads the repository it is run in, never the one Verrun is installed in: it shows what the repository
holds and which files say so, makes sure the personal settings exist and are ignored by Git, and checks
README.md and AGENTS.md. Only a missing or empty document can lead to a model call, one for both, after the
owner chose a provider and a model, signed in and said yes to exactly that call.

No command found in the repository is run. Outside the policy hash: init plans no task and approves nothing.
"""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

from . import prompts
from .cli import LOCAL, cli, started_as
from .proposal import propose
from .core import (SETTINGS, VerrunError, Blocked, atomic_write, init_choice, load_config, require, safe_path,
                   write_json)
from .display import Display
from .onboarding import (CONSENTS, LOCAL_FILE, capabilities, check_sign_in, offer_sign_in, override_lines,
                         starter_text, untouched, with_setting)
from .providers import ADAPTERS, CATALOG, NAMES, SIGNED_IN, Providers, redact

ENGINE = Path(__file__).resolve().parents[2]  # the checkout Verrun runs from: its provider interfaces
SHARED = ".verrun/verrun.toml"
EARLIER = ".ai-factory"  # the folder of Factory, the name this tool had before it was Verrun


def earlier_settings(root):
    """What to say in a repository that still has Factory's folder: Verrun reads and changes nothing in it."""
    return (f"{root} has settings from Factory, the earlier name of Verrun, in {EARLIER}/. Verrun does not read "
            "them and has changed nothing. Approvals and open tasks do not carry over: finish or cancel them with "
            "the Factory checkout that made them, then move the settings:\n"
            f"  git mv {EARLIER} .verrun\n"
            "  git mv .verrun/factory.toml .verrun/verrun.toml\n"
            "  mv .verrun/factory.local.toml .verrun/verrun.local.toml   (if you have one)\n"
            "In verrun.toml and verrun.local.toml, rename the table [factory] to [verrun] and every "
            f"{EARLIER} to .verrun; in .verrun/.gitignore, /factory.local.toml to /verrun.local.toml.")
IGNORE_FILE = ".verrun/.gitignore"
IGNORED = ("/verrun.local.toml", "/local/")
DRAFT = ".verrun/local/init/draft.json"
DOCUMENTS = {"README.md": "readme", "AGENTS.md": "agents"}
CONTEXT_ONLY = "unsupported"  # build_verification in a shared file init wrote: no complete task can run yet

SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": {"readme": {"type": ["string", "null"]}, "agents": {"type": ["string", "null"]}},
          "required": ["readme", "agents"]}

# What discovery never reads: Git's own data, personal Verrun settings and state, secrets, build output, caches.
SKIPPED_FOLDERS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".nox",
                   ".mypy_cache", ".pytest_cache", ".ruff_cache", ".gradle", ".idea", ".vscode", "target", "build",
                   "dist", "out", "coverage", "htmlcov", ".next", ".cache", ".eggs"}
SECRET = re.compile(r"(^\.env|credential|secret|password|token|\.(pem|key|p12|pfx|keystore|jks|der|crt)$"
                    r"|^id_(rsa|dsa|ecdsa|ed25519)|^\.(netrc|npmrc|pypirc)$)", re.I)
BINARY = re.compile(r"\.(png|jpe?g|gif|ico|pdf|zip|gz|tgz|bz2|xz|7z|jar|war|class|pyc|pyo|so|dylib|dll|exe|bin|"
                    r"woff2?|ttf|otf|mp[34]|mov|sqlite|db|lock)$", re.I)
BUILD_FILES = {"pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt", "Pipfile",
               "tox.ini", "noxfile.py", "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle",
               "settings.gradle.kts", "package.json", "Cargo.toml", "go.mod", "Makefile", "CMakeLists.txt",
               "Gemfile", "composer.json"}
LANGUAGES = {".py": "Python", ".kt": "Kotlin", ".kts": "Kotlin", ".java": "Java", ".ts": "TypeScript",
             ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript", ".go": "Go", ".rs": "Rust",
             ".cs": "C#", ".rb": "Ruby", ".php": "PHP", ".scala": "Scala", ".swift": "Swift", ".c": "C",
             ".h": "C", ".cpp": "C++", ".hpp": "C++", ".sh": "Shell"}
TEST_NAME = re.compile(r"(^test_.*\.py$|_test\.(py|go)$|Tests?\.(kt|java|cs|scala)$|\.(test|spec)\.[jt]sx?$)")
LIMITS = {"names": 5000, "file": 8192, "document": 16384, "total": 49152,
          "build": 6, "ci": 4, "tests": 4, "sources": 6}


def git(root, *args, check=True):
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    result = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=root, env=environment,
                            capture_output=True, timeout=30)
    if check and result.returncode:
        raise Blocked(f"git {' '.join(args)} failed in {root}: {result.stderr.decode(errors='replace').strip()}")
    return result


def git_root(directory):
    """The top of the Git repository `directory` is in, or None outside one."""
    try:
        result = git(directory, "rev-parse", "--show-toplevel", check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(os.fsdecode(result.stdout.strip())).resolve() if result.returncode == 0 else None


def target_root(cwd, engine=ENGINE):
    """The repository a task command works on: the checkout the owner stands in, and None outside any Git
    repository. Another checkout or worktree of the engine's own repository is a repository like any other:
    the engine that runs is never taken for the code it works on, which is what lets a stable engine work on
    a candidate of itself."""
    return git_root(cwd)


def command(root, engine=ENGINE, cwd=None):
    """How the owner starts Verrun from where they stand: ./verrun at the top of Verrun's own checkout,
    its full path anywhere else, a subfolder or another worktree included, so a Next line runs as shown."""
    return cli() if cwd is None and cli() != LOCAL else started_as(LOCAL, engine, cwd)


# ---------------------------------------------------------------- configuration

def context_only(root):
    """True when the shared settings are the minimal ones init writes: Verrun can read the repository,
    draft its documents and keep personal settings, but cannot verify a build, so it runs no complete task."""
    path = root / SHARED
    if not path.is_file():
        return False
    with path.open("rb") as source:
        return tomllib.load(source).get("build_verification") == CONTEXT_ONLY


def shared_text(root):
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-") or "project"
    return "\n".join([
        "# Shared Verrun settings for this repository. Commit this file.",
        "# Personal settings, such as your provider and model, are in verrun.local.toml, which Git ignores.",
        "schema_version = 2",
        f'project = "{name}"',
        "# Verrun can read this repository, draft README.md and AGENTS.md, and keep your personal settings.",
        "# It cannot run a complete task here yet: build and test verification is not supported for this project.",
        f'build_verification = "{CONTEXT_ONLY}"',
    ]) + "\n"


def load_context(root, engine=ENGINE, *, include_local=True):
    """The settings of a context-only repository: its own minimal shared file, the provider interfaces of
    the engine's defaults without their model IDs, and the owner's personal settings."""
    with (root / SHARED).open("rb") as source:
        shared = tomllib.load(source)
    require(shared.get("schema_version") == 2 and shared.get("build_verification") == CONTEXT_ONLY
            and set(shared) <= {"schema_version", "project", "build_verification"},
            f"Unsupported {SHARED}: this repository's shared settings hold more than init can read")
    with SETTINGS.open("rb") as source:  # the engine's own defaults: no project's settings are read for this
        base = tomllib.load(source)
    cfg = {"project": shared.get("project"), "context_only": True, "tasks": {}, "display": {}, "init": {},
           "providers": {name: {k: v for k, v in spec.items() if k != "default_model"}
                         for name, spec in base["providers"].items()},
           "verrun": {"timeout_seconds": base["verrun"]["timeout_seconds"],
                       "heartbeat_seconds": base["verrun"]["heartbeat_seconds"], "interactive": True}}
    local = safe_path(root, LOCAL_FILE)
    if not include_local or not local.is_file():
        return cfg
    with local.open("rb") as source:
        overrides = tomllib.load(source)
    require(set(overrides) <= {"verrun", "providers", "init", "display"},
            f"{LOCAL_FILE} has a section this repository cannot use yet: only [verrun], [init], [providers.NAME] "
            "and [display] apply where build verification is not supported")
    verrun = overrides.get("verrun", {})
    require(set(verrun) <= {*CONSENTS, "interactive"} and all(type(v) is bool for v in verrun.values()),
            "Invalid [verrun] in verrun.local.toml")
    cfg["verrun"].update(verrun)
    for name, changes in overrides.get("providers", {}).items():
        require(name in cfg["providers"] and set(changes) <= {"executable"}
                and isinstance(changes.get("executable", "x"), str) and changes.get("executable", "x")
                and not changes.get("executable", "x").startswith("-"), "Invalid provider override in verrun.local.toml")
        cfg["providers"][name].update(changes)
    cfg["init"] = init_choice(cfg, overrides.get("init", {}))
    cfg["display"] = dict(overrides.get("display", {}))
    return cfg


def context_report(root, engine=ENGINE):
    """Settings for the commands that only read, doctor and models, in a context-only repository: the owner's
    providers and consents, the engine's default roles and pipelines, and no build checks, since the project has
    not said what they are."""
    with SETTINGS.open("rb") as source:
        defaults = tomllib.load(source)
    cfg = load_context(root, engine)
    return {**cfg, "roles": defaults["roles"], "pipelines": defaults["pipelines"],
            "providers": {name: {**defaults["providers"][name], **spec} for name, spec in cfg["providers"].items()},
            "quality": {"java_versions": [], "checks": [], "red": {"argv": ["/not-configured"]}}}


NO_CHECKS = ("To run tasks here, replace .verrun/verrun.toml with one that has [quality], [workspace] and "
             "[classification], as the Python example in Verrun's guide, docs/guide.md, shows.")


def load_project(root, engine=ENGINE):
    return load_context(root, engine) if context_only(root) else load_config(root / SHARED)


def checked(root, engine, text):
    """Load the shared settings with a proposed personal file, exactly as the next command will."""
    with tempfile.TemporaryDirectory() as temporary:
        copy = Path(temporary)
        (copy / ".verrun").mkdir()
        (copy / SHARED).write_bytes((root / SHARED).read_bytes())
        (copy / LOCAL_FILE).write_text(text)
        return load_context(copy, engine) if context_only(root) else load_config(copy / SHARED)


def save_personal(root, engine, before, text):
    """Replace the personal settings with `text` if they still read `before`; the result must load first."""
    local = safe_path(root, LOCAL_FILE)
    checked(root, engine, text)
    current = local.read_text() if local.exists() else None
    require(current == before, f"{LOCAL_FILE} changed while this command ran. Nothing was written: run it again.")
    atomic_write(local, text.encode(), 0o600)


def create_only(path, data, mode=0o644):
    """Write a file that does not exist yet. False, and nothing written, when it exists by now."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as sink:
        temporary = Path(sink.name)
        os.fchmod(sink.fileno(), mode)
        sink.write(data)
        sink.flush()
        os.fsync(sink.fileno())
    try:
        os.link(temporary, path)  # fails when the name exists: a file someone else made is never replaced
        return True
    except FileExistsError:
        return False
    finally:
        temporary.unlink(missing_ok=True)


def ignored(root, name):
    return git(root, "check-ignore", "-q", name, check=False).returncode == 0


def ensure_ignored(root, out):
    """Make Git ignore the personal settings and the local state before either exists. Existing rules stay;
    missing lines are added to .verrun/.gitignore, which belongs in version control."""
    names = (LOCAL_FILE, ".verrun/local/state.json")
    if all(ignored(root, name) for name in names):
        return False
    path = safe_path(root, IGNORE_FILE)
    before = path.read_text() if path.is_file() else ""
    missing = [line for line in IGNORED if line not in before.splitlines()]
    if missing:
        text = before + ("" if not before or before.endswith("\n") else "\n") + "\n".join(missing) + "\n"
        atomic_write(path, text.encode(), 0o644)
        out(f"  {IGNORE_FILE}: added {', '.join(missing)}")
    for name in names:
        require(ignored(root, name), f"Git does not ignore {name} even with {IGNORE_FILE}: another rule or a "
                                     "tracked file keeps it in version control. Nothing personal was written.")
    return bool(missing)


def prepare_settings(root, engine, out):
    """The shared and personal settings init needs. Returns what happened to each file, for the summary."""
    done = {}
    require(not (root / ".verrun").is_symlink(), "Symlink is outside Verrun scope: .verrun")
    shared = safe_path(root, SHARED)
    if shared.is_file():
        done[SHARED] = "kept"
    else:
        require(not shared.exists(), f"{SHARED} is not a file")
        created = create_only(shared, shared_text(root).encode())
        done[SHARED] = "created" if created else "kept"
    done[IGNORE_FILE] = "updated" if ensure_ignored(root, out) else "kept"
    local = safe_path(root, LOCAL_FILE)
    if local.is_file():
        done[LOCAL_FILE] = "kept"
    else:
        require(not local.exists(), f"{LOCAL_FILE} is not a file")
        text = starter_text(root)
        checked(root, engine, text)
        done[LOCAL_FILE] = "created" if create_only(local, text.encode(), 0o600) else "kept"
    return done


def offer_checks(root, ask, out):
    """Before the shared settings are written: propose the project's checks, workspace and classification.

    The proposal names commands Verrun would run in every task, so only a yes at a terminal makes it the
    project's settings. It is offered where there are no shared settings yet, or only the ones init wrote for
    reading. Nothing is run here. Returns True when the proposal was written."""
    shared = safe_path(root, SHARED)
    if shared.exists() and not context_only(root):
        return False
    found = propose(root, candidates(root), lambda name: text_of(root, name, LIMITS["document"]))
    if isinstance(found, str):
        out(f"No build and test checks are proposed for this repository: {found}.\n")
        return False
    with tempfile.TemporaryDirectory() as folder:  # the engine's own check of the settings, before anyone is asked
        (Path(folder) / "verrun.toml").write_text(found["text"])
        load_config(Path(folder) / "verrun.toml", include_local=False)
    out(f"Proposed build and test checks · this looks like {found['shape']}")
    out("\n".join(f"  because: {line}" for line in found["evidence"]))
    out(f"Proposed {SHARED}, nothing written yet:\n")
    out("\n".join("    " + line for line in found["text"].splitlines()))
    unignored = [folder for folder in tomllib.loads(found["text"])["quality"]["build_directories"]
                 if folder != "__pycache__" and not ignored(root, f"{folder}/x")]
    if unignored:
        out(f"\n  Note: Git does not ignore {', '.join(folder + '/' for folder in unignored)} here. Add "
            f"{'it' if len(unignored) == 1 else 'them'} to .gitignore before the first task.")
    if ask is None:
        out(f"\nNot accepted: nobody can answer here. Run {command(root)} init in a terminal to accept it.\n")
        return False
    out("\nIn every task Verrun would run these commands in a copy of the repository: "
        + "; ".join(found["commands"]) + ", and the same for one test class or file.")
    if ask(f"Write this to {SHARED}? [y/N] ").strip().lower() not in {"y", "yes"}:
        out("Not accepted. The repository gets settings for reading and drafting only; run init again to be asked "
            "again.\n")
        return False
    require(not shared.is_symlink() and not (root / ".verrun").is_symlink(),
            "Symlink is outside Verrun scope: .verrun")
    atomic_write(shared, found["text"].encode(), 0o644)
    out(f"Written: {SHARED}. Read it through and commit it.\n")
    return True


# ---------------------------------------------------------------- discovery

def readable(name):
    parts = name.split("/")
    # Verrun's own files are not what the project is about, and init writes some of them itself.
    return not (any(part in SKIPPED_FOLDERS for part in parts[:-1]) or any(SECRET.search(part) for part in parts)
                or name.startswith(".verrun/") or BINARY.search(name)
                or any(part.startswith(".") and part not in {".github", ".gitlab-ci.yml", ".circleci"}
                       for part in parts))


def candidates(root):
    """Files Git tracks or would track: a repository before its first commit counts, ignored files never do."""
    listed = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").stdout.split(b"\0")
    names = sorted({os.fsdecode(item) for item in listed if item})
    return [name for name in names if readable(name)][:LIMITS["names"]]


def text_of(root, name, limit):
    """At most `limit` bytes of a UTF-8 file, or None for anything else: a symlink, binary data, a secret."""
    try:
        path = safe_path(root, name)
    except VerrunError:
        return None
    if path.is_symlink() or not path.is_file():
        return None
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if b"\0" in data:
        return None
    try:
        text = data[:limit].decode("utf-8")
    except UnicodeDecodeError:
        text = data[:limit].decode("utf-8", errors="ignore")
    if redact(text) != text:
        return None  # something that looks like a credential: never shown, never sent
    return text + ("\n[... cut at %d bytes]" % limit if len(data) > limit else "")


def kind(name):
    base = name.rsplit("/", 1)[-1]
    if name.startswith(".github/workflows/") and base.endswith((".yml", ".yaml")) or name in {
            ".gitlab-ci.yml", "azure-pipelines.yml", ".circleci/config.yml", "Jenkinsfile"}:
        return "ci"
    if base in BUILD_FILES and name.count("/") <= 1:
        return "build"
    suffix = Path(base).suffix
    if suffix in LANGUAGES:
        parts = name.split("/")
        return "tests" if TEST_NAME.search(base) or any(p in {"test", "tests", "spec", "__tests__"} for p in parts[:-1]) \
            else "sources"
    return None


def commands_in(name, text):
    """Commands a file itself names: CI steps, Makefile targets, package scripts, shell blocks in Markdown."""
    found = []
    if kind(name) == "ci":
        lines = text.splitlines()
        for index, line in enumerate(lines):
            match = re.match(r"^(\s*)(?:-\s*)?run:\s*(.*)$", line)
            if not match:
                continue
            value = match.group(2).strip()
            if value and value[0] not in "|>":
                found.append(value.strip("'\""))
                continue
            indent = len(match.group(1))
            for following in lines[index + 1:index + 8]:
                if following.strip() and len(following) - len(following.lstrip()) <= indent:
                    break
                if following.strip() and not following.strip().startswith("#"):
                    found.append(following.strip())
    elif name.rsplit("/", 1)[-1] == "Makefile":
        found += [f"make {target}" for target in re.findall(r"^([A-Za-z][\w.-]*)\s*:(?!=)", text, re.M)
                  if target in {"test", "tests", "check", "build", "lint", "format", "all"}]
    elif name.rsplit("/", 1)[-1] == "package.json":
        try:
            scripts = json.loads(text).get("scripts", {})
        except (json.JSONDecodeError, AttributeError):
            scripts = {}
        found += ["npm test" if script == "test" else f"npm run {script}" for script in scripts
                  if script in {"test", "build", "lint", "check"}]
    elif name.endswith(".md"):
        for block in re.findall(r"```(?:sh|bash|shell|console|zsh)\n(.*?)```", text, re.S):
            found += [line.strip().removeprefix("$ ") for line in block.splitlines()
                      if line.strip() and not line.strip().startswith("#")][:8]
    return found


def suggestions(names, texts):
    """Build and test commands the files point to but do not name. Shown as suggestions, never as facts."""
    built = set(names)
    joined = "\n".join(texts.get(name, "") for name in names if kind(name) == "build")
    tests = [name for name in names if kind(name) == "tests"]
    found = []
    if built & {"pyproject.toml", "setup.py", "setup.cfg"} or any(name.endswith(".py") for name in tests):
        if "pytest" in joined:
            found.append(("python -m pytest", "pytest is named in a build file"))
        elif tests and any("import unittest" in texts.get(name, "") or "from unittest" in texts.get(name, "")
                           for name in tests):
            folder = tests[0].split("/")[0] if "/" in tests[0] else "."
            found.append((f"python -m unittest discover -s {folder}", "the tests import unittest"))
        elif tests:
            found.append(("python -m pytest", "Python tests found; no runner is named"))
    if "pom.xml" in built:
        found.append(("mvn test", "pom.xml"))
    if built & {"build.gradle", "build.gradle.kts"}:
        found.append(("./gradlew test" if "gradlew" in built else "gradle test", "a Gradle build file"))
    if "Cargo.toml" in built:
        found.append(("cargo test", "Cargo.toml"))
    if "go.mod" in built:
        found.append(("go test ./...", "go.mod"))
    return found


def document_state(root, name):
    """missing, empty or present, from at most the first LIMITS["document"] bytes.

    A document larger than that counts as present whatever its first part holds: what lies beyond the limit is
    unknown, so it is never called empty and never offered for replacement.
    """
    path = safe_path(root, name)
    if path.is_symlink():
        raise Blocked(f"{name} is a symlink. init reads and writes only regular files.")
    if not path.exists():
        return "missing"
    if not path.is_file():
        raise Blocked(f"{path} is a folder, not a file. init leaves it alone; move it or replace it with a file, "
                      "then run init again.")
    limit = LIMITS["document"]
    if path.stat().st_size > limit:
        return "present"
    with path.open("rb") as source:
        data = source.read(limit + 1)
    return "present" if len(data) > limit or data.strip() else "empty"


def discover(root):
    """What the repository holds, read without running anything, and the evidence for it."""
    names = candidates(root)
    documents = {name: document_state(root, name) for name in DOCUMENTS}
    groups = {key: [name for name in names if kind(name) == key] for key in ("build", "ci", "tests", "sources")}
    depth = lambda name: (name.count("/"), name)
    chosen = (sorted(groups["build"], key=depth)[:LIMITS["build"]] + sorted(groups["ci"])[:LIMITS["ci"]]
              + sorted(groups["tests"], key=depth)[:LIMITS["tests"]]
              + sorted(groups["sources"], key=depth)[:LIMITS["sources"]])
    texts, total, skipped = {}, 0, []
    for name in [*(n for n, state in documents.items() if state == "present"), *chosen]:
        # The budget is checked before each read: what does not fit any more is left out, not read.
        limit = min(LIMITS["document"] if name in DOCUMENTS else LIMITS["file"], LIMITS["total"] - total)
        text = text_of(root, name, limit) if limit >= 512 else None
        if text is None:
            skipped.append(name)
            continue
        texts[name] = text
        total += len(text.encode())
    observed = []
    for name, text in texts.items():
        for line in commands_in(name, text):
            if (line, name) not in observed:
                observed.append((line, name))
    languages = Counter(LANGUAGES[Path(name).suffix] for name in names if Path(name).suffix in LANGUAGES)
    # A test command the repository names itself makes a suggestion unnecessary.
    tested = any(re.search(r"\btest|pytest|unittest|\bcheck\b", line) for line, _ in observed)
    return {"root": root, "files": len(names), "languages": languages.most_common(), "groups": groups,
            "documents": documents, "texts": texts, "skipped": skipped, "observed": observed[:20],
            "suggested": [] if tested else suggestions(names, texts)}


def overview_text(found):
    lines = [f"Repository · {found['root']}",
             f"  Files read by Git rules: {found['files']} tracked or new and not ignored"]
    languages = ", ".join(f"{name} ({count})" for name, count in found["languages"]) or "none recognised"
    lines.append(f"  Languages: {languages}")
    for key, label in (("build", "Build files"), ("ci", "CI"), ("tests", "Tests"), ("sources", "Source")):
        items = found["groups"][key]
        shown = ", ".join(items[:6]) + (f" and {len(items) - 6} more" if len(items) > 6 else "")
        lines.append(f"  {label}: {shown or 'none found'}")
    lines.append("  " + " · ".join(f"{name}: {state}" for name, state in found["documents"].items()))
    lines.append("Commands written in the repository (found, not run):")
    lines += [f"  {line}  · {source}" for line, source in found["observed"]] or ["  none found"]
    if found["suggested"]:
        lines.append("Suggested, not found in the repository and not verified:")
        lines += [f"  {line}  · {reason}" for line, reason in found["suggested"]]
    lines.append("Evidence read: " + (", ".join(found["texts"]) or "none"))
    return "\n".join(lines)


def evidence(found):
    """The text a model gets: the overview and the files it rests on. Nothing else from the repository."""
    parts = [overview_text(found).replace(str(found["root"]), found["root"].name)]
    for name, text in found["texts"].items():
        parts.append(f"\n===== {name} =====\n{text}")
    return "\n".join(parts)


# ---------------------------------------------------------------- provider, model and sign-in

def installed(root, cfg):
    found = {}
    for name in cfg["providers"]:
        try:
            found[name] = capabilities(root, cfg, name)[0]
        except VerrunError:
            continue
    return found


def ready_to_call(root, cfg, name, executable, yes, run, out, then):
    """Ask the CLI whether it is signed in, and offer its official sign-in when it is not. No model call."""
    item = {"ok": True, "path": executable}
    check_sign_in(root, name, item)
    offer_sign_in(root, {"providers": {name: item}}, yes, run, out, then=then)
    state, detail = item["sign_in"]["state"], item["sign_in"]["detail"]
    out(f"{NAMES[name]}: {state} ({detail}).")
    return state in {SIGNED_IN, CATALOG}


def model_choices(root, name, executable):
    """The models a provider's CLI lists without inference: Codex's bundled catalog, agy's account catalog.
    Claude has no such list, so it gets an explicit model ID."""
    try:
        if name == "codex":
            return ADAPTERS["codex"].catalog(executable, root)
        if name == "gemini":
            return {model: [] for model in sorted(ADAPTERS["gemini"].catalog(executable, root))}
    except VerrunError:
        return {}
    return {}


def choose(root, cfg, ask, run, out, then, *, offer_to_remember=True):
    """One provider and one model, chosen by the owner. Returns (model profile, remember it?) or (None, False).

    A choice saved in [init] is used as it is; the owner changes it there. offer_to_remember: init asks whether
    to save a new choice; setup saves it as part of what it writes, after its own yes.
    """
    yes = lambda question: ask(question + " [y/N] ").strip().lower() in {"y", "yes"}
    remembered = cfg.get("init", {})
    tools = installed(root, cfg)
    if remembered.get("provider") in tools:
        name, model = remembered["provider"], remembered["model"]
        out(f"Provider and model from {LOCAL_FILE}: {NAMES[name]} / {model} (change them under [init] there)")
        if not ready_to_call(root, cfg, name, tools[name], yes, run, out, then):
            return None, False
        return profile_for(root, name, tools[name], model), True
    if not tools:
        out("None of the official CLIs is installed: codex, claude or agy (Gemini). Install one, then run init again.")
        return None, False
    names = list(tools)
    if len(names) == 1:  # nothing to choose between: say which one it is and go on
        name = names[0]
        out(f"Provider: {NAMES[name]}, the only supported CLI installed here.")
    else:
        answer = ask(f"Which provider should write the drafts? [{', '.join(names)}] ({names[0]}) ").strip().lower()
        name = answer or names[0]
        if name not in tools:
            out(f"{answer} is not one of the installed providers: {', '.join(names)}. Nothing was started.")
            return None, False
    if not ready_to_call(root, cfg, name, tools[name], yes, run, out, then):
        return None, False
    listed = model_choices(root, name, tools[name])
    default = cfg["providers"][name].get("default_model")
    if listed:
        out(f"Models {NAMES[name]} lists for this account (read from the CLI, no model call):")
        out("\n".join(f"  {index}. {model}" for index, model in enumerate(list(listed)[:25], 1)))
    else:
        out(f"{NAMES[name]} has no model list Verrun can read without a model call. Enter a model ID"
            + (", such as claude-opus-5-5" if name == "claude" else "") + ".")
    answer = ask("Model" + (f" ({default})" if default else "") + ": ").strip()
    if answer.isdigit() and listed and 1 <= int(answer) <= min(len(listed), 25):
        answer = list(listed)[int(answer) - 1]
    model = answer or default
    if not model or not re.fullmatch(r"[A-Za-z0-9._-]+", model) or (listed and model not in listed):
        out(f"No usable model{': ' + model if model else ''}. Nothing was started.")
        return None, False
    keep = yes(f"Remember {NAMES[name]} / {model} in {LOCAL_FILE} for the next time?") if offer_to_remember else True
    return profile_for(root, name, tools[name], model, listed), keep


def profile_for(root, name, executable, model, listed=None):
    """The call's settings. Codex gets an effort its catalog lists for the model, high where it can."""
    item = {"provider": name, "model": model}
    if name == "codex":
        levels = (listed if listed is not None else model_choices(root, name, executable)).get(model) or ["high"]
        item["effort"] = "high" if "high" in levels else levels[-1]
    return item


def remember(root, engine, model, out):
    local = safe_path(root, LOCAL_FILE)
    before = local.read_text()
    text = with_setting(with_setting(before, "init", "provider", model["provider"]), "init", "model", model["model"])
    save_personal(root, engine, before, text)
    out(f"Saved in {LOCAL_FILE}: [init] provider = {model['provider']}, model = {model['model']}")


# ---------------------------------------------------------------- documents

def wanted_documents(found):
    return [name for name, state in found["documents"].items() if state in {"missing", "empty"}]


def prompt_for(engine, found, wanted):
    kept = [name for name in DOCUMENTS if name not in wanted and name in found["texts"]]
    existing = ("" if not kept else
                f"\n{' and '.join(kept)} already exists and stays as it is. It is part of the evidence; keep the new "
                "document consistent with it.\n")
    return prompts.fill("init/documents", documents=" and ".join(wanted), existing=existing,
                        evidence=evidence(found))


def draft(root, cfg, model, prompt, wanted):
    """The one model call. The model returns text; Verrun decides which two files it may become."""
    with tempfile.TemporaryDirectory(prefix="verrun-init-") as temporary:
        folder = Path(temporary)
        schema = folder / "schema.json"
        schema.write_text(json.dumps(SCHEMA))
        work = folder / "empty"  # the call sees no repository, only the evidence in its prompt
        work.mkdir()
        result = Providers(cfg, subscription=True, claude=True).invoke("init", model, prompt, work, schema)
    data = result.data
    require(isinstance(data, dict) and not result.error,
            f"{NAMES[model['provider']]} returned no usable drafts ({result.error or 'no structured result'}). "
            "Nothing was written.")
    drafts = {}
    for name in wanted:
        text = data.get(DOCUMENTS[name])
        require(isinstance(text, str) and text.strip() and len(text.encode()) <= 65536,
                f"The draft of {name} is empty or larger than 64 KB. Nothing was written.")
        require(redact(text) == text, f"The draft of {name} holds something that looks like a credential. "
                                      "Nothing was written.")
        drafts[name] = text if text.endswith("\n") else text + "\n"
    return drafts


def saved_draft(root, digest, wanted):
    path = safe_path(root, DRAFT)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return None
    return data if data.get("prompt_sha256") == digest and sorted(data.get("documents", {})) == sorted(wanted) else None


def write_documents(root, drafts, found, out):
    """Write each draft only where the document is still missing or still empty. A file someone wrote
    in the meantime is kept as it is, and said so."""
    written, kept = [], []
    for name, text in drafts.items():
        path = safe_path(root, name)
        if found["documents"][name] == "missing":
            done = create_only(path, text.encode())
        else:
            try:  # still empty, read no further than the limit; anything else put there meanwhile is kept
                done = document_state(root, name) == "empty"
            except Blocked:
                done = False
            if done:
                atomic_write(path, text.encode(), 0o644)
        (written if done else kept).append(name)
    for name in kept:
        out(f"{name} was written by someone else while the draft was made. Your file is kept; the draft is still "
            f"in {DRAFT}.")
        found["documents"][name] = "present, written by someone else meanwhile and kept"
    return written, kept


def offer_documents(root, engine, cfg, found, ask, run, out, screen):
    """Missing or empty README.md and AGENTS.md: draft them now with one model call, or leave them to the owner."""
    wanted = wanted_documents(found)
    yes = lambda question: ask(question + " [y/N] ").strip().lower() in {"y", "yes"}
    for name in wanted:
        if found["documents"][name] == "empty":
            out(f"{name} exists but is empty. Verrun replaces an empty file only with your yes below, "
                "and only while it is still empty.")
    prompt = prompt_for(engine, found, wanted)
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    earlier = saved_draft(root, digest, wanted)
    drafts = None
    if earlier and yes(f"A draft from an earlier init ({earlier['provider']} / {earlier['model']}) matches the "
                       "repository as it is now. Show it again, without a new model call?"):
        drafts = earlier["documents"]
    if drafts is None:
        out(f"\n{' and '.join(wanted)} {'is' if len(wanted) == 1 else 'are'} missing. Two ways on:\n"
            f"  d  draft {'it' if len(wanted) == 1 else 'both'} now with one model call, shown to you before anything "
            "is written\n"
            "  w  write them yourself, then run init again")
        if ask("Draft now or write yourself? [d/W] ").strip().lower() not in {"d", "draft"}:
            return False
        then = command(root, engine) + " init"
        model, keep = choose(root, cfg, ask, run, out, then)
        if model is None:
            return False
        sent = list(found["texts"])
        claude = model["provider"] == "claude"
        out("\n".join([
            "", f"One model call drafts {' and '.join(wanted)}.",
            f"  Provider: {NAMES[model['provider']]} · model {model['model']}"
            + (f" · effort {model['effort']}" if "effort" in model else ""),
            f"  Evidence sent: {', '.join(sent) or 'the overview only'} ({len(prompt.encode()) // 1024 + 1} KB)",
            f"  This uses your {NAMES[model['provider']]} subscription quota. Paid overages and extra API spending "
            "must be off in your account; a sign-in cannot show that.",
            "  Your yes covers this one call" + (" and authorizes your Claude subscription for it" if claude else "")
            + ". setup asks about later tasks."]))
        if not yes("Run this model call?"):
            out("No model was called. Nothing was written.")
            return False
        if keep:
            remember(root, engine, model, out)
        drafts = draft(root, cfg, model, prompt, wanted)
        write_json(safe_path(root, DRAFT), {"prompt_sha256": digest, "provider": model["provider"],
                                            "model": model["model"], "documents": drafts,
                                            "created": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    for name, text in drafts.items():
        # Rendered as the rest of Verrun shows Markdown: Glow on a terminal that has it, the source otherwise.
        out(f"\n----- Draft {name} ({len(text.splitlines())} lines) -----")
        screen.markdown(text.rstrip() + "\n")
        out(f"----- End of {name} -----")
    if not yes(f"Save {' and '.join(drafts)} in {root.name}?"):
        out(f"Nothing was written. The draft stays in {DRAFT}; init offers it again while the repository is "
            "unchanged.")
        return False
    written, kept = write_documents(root, drafts, found, out)
    if written:
        out("Wrote " + " and ".join(written) + ". Read them through before you commit them.")
    if not kept:
        safe_path(root, DRAFT).unlink(missing_ok=True)
    for name in written:
        found["documents"][name] = "written by init"
    return not kept


# ---------------------------------------------------------------- the command

def summary(root, engine, found, settings, cfg):
    cmd = command(root, engine)
    lines = ["", "Status"]
    lines += [f"  {name.ljust(10)} {state}" for name, state in found["documents"].items()]
    descriptions = {SHARED: "shared settings, belongs in version control",
                    IGNORE_FILE: "ignore rules for personal settings and local state",
                    LOCAL_FILE: "your personal settings, ignored by Git"}
    lines += [f"  {name}: {state} · {descriptions[name]}" for name, state in settings.items()]
    missing = [name for name, state in found["documents"].items() if state in {"missing", "empty"}]
    full = not cfg.get("context_only")
    if missing:
        lines += ["", f"Not ready: {' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} "
                      f"{'missing or empty' if len(missing) > 1 else found['documents'][missing[0]]}. "
                      "Nothing was created in their place.",
                  "", "Next",
                  f"  Write {' and '.join(missing)} yourself, then: {cmd} init",
                  f"  Or let a model draft {'it' if len(missing) == 1 else 'them'}: {cmd} init, in a terminal"]
        return lines, False
    lines.append("")
    lines.append("Documentation and personal settings are ready.")
    if full:
        lines += ["Verrun can run complete tasks in this repository once setup has checked your providers and "
                  "saved your consents.", "", "Next", f"  {cmd} setup"]
    else:
        lines += ["Verrun cannot run a complete task in this repository yet: build and test verification is not "
                  "supported for this project.", "", "Next",
                  f"  {cmd} setup    choose your provider and model, sign in and save your consents"]
    return lines, True


def init(root, engine=ENGINE, *, ask=None, run=subprocess.run, out=print, screen=None):
    """ask: None where nobody can answer. Then init inspects and reports, and never calls a model.
    screen: where a draft is previewed; by default the display the owner's settings describe."""
    out(f"Verrun init · {root}")
    out("Reads the repository without running any of its commands. No model is called without your yes.\n")
    found = discover(root)
    out(overview_text(found))
    out("")
    proposed = offer_checks(root, ask, out)
    settings = prepare_settings(root, engine, out)
    if proposed:
        settings[SHARED] = "written from the proposal you accepted"
    cfg = load_project(root, engine)
    for name, state in found["documents"].items():
        if state == "present":
            found["documents"][name] = "present, kept as it is"
    if wanted_documents(found) and ask is not None:
        try:
            offer_documents(root, engine, cfg, found, ask, run, out, screen or Display(cfg.get("display")))
        except KeyboardInterrupt:
            out("\nInterrupted. Nothing was written to your documents. Run init again to continue.")
            lines, _ = summary(root, engine, found, settings, cfg)
            out("\n".join(lines))
            return 130
    lines, complete = summary(root, engine, found, settings, cfg)
    out("\n".join(lines))
    return 0 if complete else 1


def continue_to_setup(root, engine, ask, out=print):
    """After a complete init in a terminal: go straight on to setup? Enter is yes, as for the step that follows
    a new task. Anything else stops here, with the command to run later."""
    if ask("\nContinue to setup now? [Y/n] ").strip().lower() in {"", "y", "yes"}:
        out("")
        return True
    out(f"Setup was not started. Run it when you are ready: {command(root, engine)} setup")
    return False


# ---------------------------------------------------------------- setup where no task can run yet

def context_setup(root, engine=ENGINE, *, ask=None, run=subprocess.run, out=print):
    """setup for a repository without build verification: one provider and model, its sign-in, the consents.

    A personal file that says nothing yet is filled in as the first time; one with the owner's own settings
    is shown and kept, and only the choices changed here are written, line by line.
    """
    cmd = command(root, engine)
    out(f"Verrun setup · {root}")
    out("Build and test verification is not supported for this project yet, so setup prepares what Verrun can "
        "do here: your provider and model, its sign-in and your consents.\n")
    prepare_settings(root, engine, out)
    cfg = load_project(root, engine)
    local = safe_path(root, LOCAL_FILE)
    before = local.read_text()
    starter = untouched(root, before)
    if not starter:
        own = override_lines(before)
        out(f"Personal settings: {LOCAL_FILE} exists" + (". Your settings, kept as they are:\n" + "\n".join(own)
                                                         if own else "."))
    consents = " · ".join(f"{name}: {'yes' if cfg['verrun'].get(name) else 'no'}" for name in CONSENTS)
    out("  " + consents)
    if ask is None:
        out(f"Nothing was changed. Run {cmd} setup in a terminal to choose a provider and save your consents.")
        return 1
    yes = lambda question: ask(question + " [y/N] ").strip().lower() in {"y", "yes"}
    try:
        model, keep = choose(root, cfg, ask, run, out, cmd + " setup", offer_to_remember=False)
    except KeyboardInterrupt:
        out(f"\nSign-in interrupted. Nothing was saved. Run {cmd} setup again when you are ready.")
        return 130
    text = before
    if model is not None and (keep or cfg["init"].get("provider") == model["provider"]):
        text = with_setting(with_setting(text, "init", "provider", model["provider"]), "init", "model", model["model"])
    provider = model["provider"] if model else cfg["init"].get("provider")
    for name, (give, take_back) in CONSENTS.items():
        current = cfg["verrun"].get(name, False)
        if name == "claude_authorized" and provider != "claude" and not current:
            continue
        if yes(take_back if current else give):
            text = with_setting(text, "verrun", name, not current)
    if text != before:
        out(f"\nChanges to {LOCAL_FILE}:")
        out("\n".join(f"  {line}" for line in text.splitlines() if line not in before.splitlines()) or "  (values only)")
        if yes(f"Write {LOCAL_FILE}?"):
            save_personal(root, engine, before, text)
            out(f"Wrote {LOCAL_FILE}.")
        else:
            out("Nothing was written.")
    else:
        out("Nothing changed. Nothing was written.")
    saved = load_project(root, engine)
    found = discover(root)
    missing = wanted_documents(found)
    chosen = saved["init"].get("provider")
    lines = ["", "Status",
             f"  Provider and model: {(NAMES[chosen] + ' / ' + saved['init']['model']) if chosen else 'not chosen'}",
             "  Subscription use confirmed: " + ("yes" if saved["verrun"].get("subscription_confirmed") else "no"),
             "  " + " · ".join(f"{name}: {state}" for name, state in found["documents"].items()),
             "Verrun cannot run a complete task in this repository yet: build and test verification is not "
             "supported for this project."]
    if missing:
        lines += ["", "Next", f"  {cmd} init    draft or check {' and '.join(missing)}"]
    out("\n".join(lines))
    return 0 if chosen and saved["verrun"].get("subscription_confirmed") and not missing else 1
