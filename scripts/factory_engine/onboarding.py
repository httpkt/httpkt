"""Environment checks and first-time setup: what is installed, what is missing, what to do about it.

Version and help probes only. Nothing here calls a model, reads a credential or changes a setting
without the developer's explicit yes. Outside the policy hash.
"""
import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from .cli import cli
from .core import (STAGE_ROLES, Blocked, FactoryError, assigned_role, atomic_write, cross_provider,
                   independent_reviewers, load_config, profile, require, safe_path)
from .display import PURPOSE, TOOLS, VIEWERS, find_tool, install_hint, settings
from .providers import (ADAPTERS, CATALOG, INVALID_MODE, NAMES, SIGN_IN_REQUIRED, SIGNED_IN, UNVERIFIED,
                        credential_names, executable_for, metadata, sign_in_environment, sign_in_status, effort_of)
from .core import check_programs
from .quality import java_runtimes


EXPECTED_FLAGS = {
    "codex": ["--ignore-user-config", "--sandbox", "--output-schema", "--json", "--ephemeral", "--model"],
    "claude": ["--restricted", "--tools", "--strict-mcp-config", "--json-schema", "--effort", "--permission-prompts"],
    "gemini": ["--sandbox", "--input-format", "--output-format", "--settings", "--json-schema", "--model"],
}
INSTALL = {"mvn": "install Maven"}  # what to do about a missing program a check starts
MINIMUM = {"codex": (0, 173, 0), "claude": (2, 1, 321), "gemini": (1, 5, 23)}
LOCAL_FILE = ".ai-factory/factory.local.toml"
EXAMPLE_FILE = ".ai-factory/factory.local.example.toml"
LOCAL_HEADER = ["# Personal factory settings for this machine. Gitignored.",
                "# Never store tokens, keys or account identifiers here."]
# The personal settings init writes where a project has no example of its own. Every example is a setting a
# repository without build verification can use: consents, the model init drafts with, a provider's CLI.
GENERIC_STARTER = """\
# Personal Factory settings for this checkout, created by init. Git ignores this file.
# Never store tokens, keys or account names here.

# Consents for this checkout. setup asks for them, and takes them back on request.
# subscription_confirmed: your subscriptions may be used, with paid overages and extra API spending off.
# claude_authorized: Factory may use your Claude subscription in this repository until you set it to false.
[factory]
subscription_confirmed = false
claude_authorized = false

# The provider and model that draft README.md and AGENTS.md. init and setup write this when you ask them to.
# provider is codex, claude or gemini; model is a model ID that provider lists for your account.
# [init]
# provider = "codex"
# model = "MODEL-ID"

# Another name or path for a provider's official CLI.
# [providers.gemini]
# executable = "agy"
"""
# Each consent: the question that gives it and the question that takes it back. Enter answers no to both,
# so Enter never gives a consent and never takes one away.
CONSENTS = {
    "subscription_confirmed": (
        "Use your existing subscriptions for this project, with paid overages and additional API spending disabled?",
        "Take back the confirmation that your subscriptions may be used for this project?"),
    "claude_authorized": (
        "Allow Factory to use your Claude subscription for this project until you revoke permission?",
        "Revoke Factory's permission to use your Claude subscription for this project?"),
}


def starter_text(root):
    """The personal settings init creates: the project's example when it has one, else the generic starter.

    Consents start as no in both. Nothing in it names an account, a token or a model the owner chose.
    """
    example = root / EXAMPLE_FILE
    if not example.is_file() or example.is_symlink():
        return GENERIC_STARTER
    lines = example.read_text().splitlines()
    return "\n".join(["# Personal Factory settings for this checkout, created by init from factory.local.example.toml.",
                      "# Git ignores this file. Never store tokens, keys or account identifiers here.",
                      *lines[1:]]) + "\n"


def untouched(root, text):
    """True when personal settings still say what init's starter says: setup then asks as the first time does.

    Compared as settings, not as text, so a changed comment does not count and a changed value does.
    """
    try:
        return tomllib.loads(text) == tomllib.loads(starter_text(root))
    except tomllib.TOMLDecodeError:
        return False


def override_lines(text):
    """The owner's own settings in a personal file, one per line, consents left out (setup shows those)."""
    lines = []

    def walk(prefix, table):
        for key, value in table.items():
            name = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                walk(name, value)
            elif name.removeprefix("factory.") not in CONSENTS:
                lines.append(f"  {name} = {json.dumps(value)}")

    walk("", tomllib.loads(text))
    return lines


def consent_text(settings):
    """The project's consents in one line, as setup and doctor show them."""
    return " · ".join(f"{name}: {'yes' if settings.get(name, False) else 'no'}" for name in CONSENTS)


def capabilities(root, cfg, name):
    spec = cfg["providers"][name]
    executable = executable_for(spec)
    version = metadata([executable, "--version"], root)
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", version.stdout)
    help_args = spec["arguments"] if name == "codex" else []
    help_result = metadata([executable, *help_args, "--help"], root)
    missing = [flag for flag in EXPECTED_FLAGS[name] if flag not in help_result.stdout + help_result.stderr]
    if version.code or help_result.code or not match or missing or tuple(map(int, match.groups())) < MINIMUM[name]:
        raise Blocked(f"{name} version or required flags unavailable: {', '.join(missing)}")
    return executable, match.group()


def survey(root, cfg, which=shutil.which, *, auth=False):
    """What this machine has, as data: doctor prints it, setup acts on it, --json returns it.

    auth: also ask each installed CLI that a role uses whether it is signed in. Without it no sign-in is
    reported, so nothing is shown as confirmed that was not checked.
    """
    providers = {}
    used = used_providers(cfg)
    for name in cfg["providers"]:
        try:
            path, version = capabilities(root, cfg, name)
            providers[name] = {"ok": True, "version": version, "path": path}
        except FactoryError as error:
            providers[name] = {"ok": False, "detail": str(error)}
        if auth and providers[name]["ok"] and name in used:
            check_sign_in(root, name, providers[name])
    required = cfg["quality"]["java_versions"]
    runtimes = java_runtimes(root, required, cfg["quality"].get("jdk_homes"))
    _, problems = settings(cfg.get("display"))
    return {
        "python": sys.version.split()[0],
        "required": {name: which(name) for name in ("git",)},
        "providers": providers,
        # The programs the configured checks start by name, and the JDKs they name.
        "build": {**{name: which(name) for name in check_programs(cfg["quality"])},
                  "java": {str(v): (runtimes[v][1] if v in runtimes else None) for v in required}},
        "recommended": {**{name: find_tool(name, which) for name in TOOLS}, "rg": which("rg")},
        "install_hint": install_hint([name for name in TOOLS if not find_tool(name, which)], which),
        "local_configuration": (root / LOCAL_FILE).is_file(),
        "pipelines": sorted(cfg["pipelines"]),
        "subscription_confirmed": cfg["factory"].get("subscription_confirmed", False),
        "claude_authorized": cfg["factory"].get("claude_authorized", False),
        "used": used,
        "auth_checked": auth,
        "display_problems": problems,
        "credential_names_excluded": credential_names(),
    }


def used_providers(cfg):
    """The providers that run at least one role in these settings."""
    return sorted({item["provider"] for item in cfg["roles"].values()})


def check_sign_in(root, name, item):
    """Ask an installed CLI whether it is signed in, with its own status command and no model call."""
    state, detail = sign_in_status(name, item["path"], root)
    item["sign_in"] = {"state": state, "detail": detail}


def healthy(found):
    return bool(found["required"]["git"] and all(path for name, path in found["build"].items() if name != "java")
                and any(item["ok"] for item in found["providers"].values()))


def missing_sections(found):
    """The doctor sections that keep this machine from being healthy, by their headings."""
    return [name for name, missing in (
        ("Required", not found["required"]["git"]),
        ("AI providers (one is enough)", not any(item["ok"] for item in found["providers"].values())),
        ("Build checks", not all(path for name, path in found["build"].items() if name != "java"))) if missing]


def setup_problems(found):
    """What keeps this machine from running a task, once sign-ins were checked (doctor --auth, setup).

    Only the providers a role uses count. A status that is unknown counts as much as a missing sign-in.
    Without the check there is nothing to say: plain doctor reports no sign-in as confirmed.
    """
    if not found.get("auth_checked"):
        return []
    problems = [] if healthy(found) else ["required tools missing"]
    problems += [f"java {version} missing" for version, detail in found["build"]["java"].items() if not detail]
    for name in found["used"]:
        item = found["providers"][name]
        state = item.get("sign_in", {}).get("state", "not checked") if item["ok"] else "not installed"
        if state not in {SIGNED_IN, CATALOG}:
            problems.append(f"{name}: {state}")
    if not found["subscription_confirmed"]:
        problems.append("subscription use not confirmed")
    if "claude" in found["used"] and not found["claude_authorized"]:
        problems.append("Claude not authorized for this project")
    return problems


def ready(found):
    """doctor's exit code and the JSON verdict: 0 is ready to run a task as far as was checked."""
    found["problems"] = setup_problems(found)
    found["ready"] = healthy(found) and not found["problems"]
    return found["ready"]


def next_steps(found):
    """The one recommendation, as commands: install, check again, sign in to agy, run setup, or start a task."""
    states = {found["providers"][name].get("sign_in", {}).get("state") for name in found.get("used", [])}
    gemini = found["providers"].get("gemini", {}).get("sign_in", {}).get("state")
    if not healthy(found) or any(problem.startswith("java") for problem in setup_problems(found)):
        return [f"Install what is marked MISSING, then: {cli()} doctor --auth"]
    if UNVERIFIED in states:
        return [f"{cli()} doctor --auth"]
    if "gemini" in found.get("used", []) and gemini in {SIGN_IN_REQUIRED, INVALID_MODE}:
        return ["agy", f"{cli()} setup"]
    if setup_problems(found) or not found["subscription_confirmed"]:
        return [f"{cli()} setup"]
    return [f'{cli()} new "Describe your change" --auto']


def doctor_text(root, found, next_step=True):
    def line(name, value, missing):
        return f"  {name.ljust(8)} {value if value else 'MISSING · ' + missing}"

    lines = [f"Factory check · {root}", "Version and help probes only: no model call, no account usage check.", "",
             "Required",
             line("python", found["python"], ""),
             line("git", found["required"]["git"], "install Git")]
    lines += ["", "AI providers (at least one signed-in official CLI)"]
    for name, item in found["providers"].items():
        lines.append(line(name, f"{item['version']} · {item['path']}" if item["ok"] else None,
                          item.get("detail", "")) + sign_in_text(item))
    working = [name for name, item in found["providers"].items() if item["ok"]]
    if working and len(working) < len(found["providers"]):
        lines.append(f"  Not every provider is installed. `{cli()} setup` moves their roles to one you have.")
    lines += ["", "Build checks (needed for RED and GREEN)"]
    if not found["build"]["java"] and len(found["build"]) == 1:
        lines.append("  none configured: this project's factory.toml does not say how to build and test it")
    lines += [line(name, path, INSTALL.get(name, f"install {name}; a configured check starts it"))
              for name, path in found["build"].items() if name != "java"]
    lines += [line(f"java {version}", detail, "install this JDK; a candidate cannot complete without it")
              for version, detail in found["build"]["java"].items()]
    lines += ["", "Recommended (the factory works without them, output is then plain text)"]
    lines += [line(name, found["recommended"][name], PURPOSE[name]) for name in TOOLS]
    lines.append(line("rg", found["recommended"]["rg"], "faster, better targeted refinement context"))
    if found["install_hint"]:
        lines.append(f"  Install: {found['install_hint']}")
    lines += ["", "Project authorization",
              "  Subscription use confirmed: " + ("yes" if found["subscription_confirmed"]
                                                    else f"no · {cli()} setup saves it for this project"),
              "  Claude authorized for this project: " + ("yes" if found["claude_authorized"]
                                                            else f"no · {cli()} setup saves it, if Claude runs a role"),
              "  A sign-in is not a consent, and a consent is not an approval.",
              "", "Configuration",
              f"  Personal settings: {LOCAL_FILE} " + ("(present)" if found["local_configuration"]
                                                        else f"(none yet · {cli()} setup creates it)")]
    lines += [f"  Display setting ignored: {problem}" for problem in found["display_problems"]]
    lines += [f"  Pipelines, the steps a task goes through: {', '.join(found['pipelines'])}",
              f"  Models, who runs each role (provider, model, effort), the same in every pipeline: {cli()} models"]
    lines.append("  Credential variables kept away from agents: "
                 + (", ".join(found["credential_names_excluded"]) or "none detected"))
    if found.get("auth_checked"):
        problems = setup_problems(found)
        lines += ["", "Status: " + ("SETUP REQUIRED · " + "; ".join(problems) if problems else "READY"),
                  "  A valid sign-in does not show that paid overages are off; that is checked in each account."]
    else:
        lines += ["", "Ready." if healthy(found) else "Not ready: install what is marked MISSING under "
                  + " and ".join(missing_sections(found)) + ".",
                  f"Sign-ins were not checked: {cli()} doctor --auth asks each configured CLI."]
    return "\n".join([*lines, *(["", "Next", *("  " + line for line in next_steps(found))] if next_step else [])])


def sign_in_text(item):
    if not item["ok"]:
        return ""
    if "sign_in" not in item:
        return f" · sign-in not checked ({cli()} doctor --auth)"
    return f" · {item['sign_in']['state']} ({item['sign_in']['detail']})"


ROLE_ORDER = ("refiner", "planner", "architect", "tester", "orchestrator", "security_reviewer", "test_writer",
              "developer", "documentation", "code_reviewer")


def pipeline_roles(pipeline):
    """The roles a pipeline can call, each with when it is called (None: for every task)."""
    roles = dict.fromkeys(("refiner", "test_writer", "developer", "code_reviewer"))
    roles["documentation"] = "when only documentation changes"
    if pipeline.get("plan", True):
        roles.update(dict.fromkeys(("planner", "architect", "tester")))
        roles["orchestrator"] = "when a plan review asks for changes"
        roles["security_reviewer"] = "security or deep risk only"
    return roles


def pipeline_steps(pipeline):
    """The owner's steps through a pipeline, in order, in one line."""
    steps = ["approve specification"]
    if pipeline.get("plan", True):
        steps += ["plan", "plan reviews", "approve plan"]
    steps += ["tests", "change", "build checks", "final review", "approve result"]
    return " → ".join(steps) + ("" if pipeline.get("plan", True) else " · low risk only")


def models_text(cfg, names):
    """Two separate answers: who runs each role, and which steps each pipeline has."""
    used = {}
    for role in ROLE_ORDER:
        for name in names:
            when = pipeline_roles(cfg["pipelines"][name])
            if role in when:
                item = profile(cfg, assigned_role(cfg, name, role))
                used.setdefault((role, item["provider"], item["model"], effort_of(item) or "model preset"),
                                []).append((name, when[role]))
    table = [("role", "provider", "model", "effort", "used in")]
    for row, where in used.items():
        notes = {note for _, note in where}
        text = ", ".join(name if len(notes) == 1 or not note else f"{name} ({note})" for name, note in where)
        table.append((*row, text + (f" · {next(iter(notes))}" if len(notes) == 1 and None not in notes else "")))
    widths = [max(len(row[column]) for row in table) for column in range(4)]
    lines = ["[FACTORY] Models · who runs each role. Set per role, the same in every pipeline.",
             *("  " + "  ".join([*(row[column].ljust(widths[column]) for column in range(4)), row[4]]) for row in table)]
    if any(row[3] == "model preset" for row in table):
        lines.append("  model preset: the provider has no effort setting, the model name carries the level.")
    lines += ["  Change one: [roles.NAME] provider, model, effort in .ai-factory/factory.local.toml (yours) "
              "or factory.toml (shared).",
              "[FACTORY] Pipelines · the steps a task goes through. Chosen per task, never changes a model or its effort."]
    width = max(len(name) for name in names)
    lines += [f"  {name.ljust(width)}  {pipeline_steps(cfg['pipelines'][name])}" for name in names]
    lines.append(f"  Choose one: the refinement recommends per task, and {cli()} refine ID --pipeline "
                 + "|".join(sorted(cfg["pipelines"])) + " decides.")
    return lines


def show_models(root, cfg, args):
    pipelines = sorted(cfg["pipelines"])
    if args.pipeline and args.pipeline not in cfg["pipelines"]:
        raise Blocked(f"Unknown pipeline: {args.pipeline}. There are: {', '.join(pipelines)}")
    names = [args.pipeline] if args.pipeline else pipelines
    print("\n".join(models_text(cfg, names)))
    failed = False
    if args.catalog:
        selected = {(item["provider"], item["model"], item.get("effort")): item
                    for name in names for role in pipeline_roles(cfg["pipelines"][name])
                    for item in [profile(cfg, assigned_role(cfg, name, role))]}
        for (provider, model, _), item in selected.items():
            try:
                executable, _ = capabilities(root, cfg, provider)
                print(f"[{provider.upper()}] {model} · {ADAPTERS[provider].check(executable, root, item)}")
            except FactoryError as error:
                print(f"[{provider.upper()}] {error}")
                failed = True
    return int(failed)


def local_configuration(cfg, usable):
    """A personal factory.local.toml for a developer who uses only the providers in `usable`.

    Roles on other providers move to the first usable one with its default model and a stated effort. A pipeline that then
    has a writer and its reviewer on one provider is switched to separate review sessions, and says so.
    Returns the file text and the pipelines whose review independence was reduced.
    """
    lines, reduced = local_sections(cfg, usable)
    return "\n".join([*LOCAL_HEADER, *lines]) + "\n", reduced


def local_sections(cfg, usable):
    """The lines local_configuration adds below its header, and the pipelines with reduced independence."""
    target = usable[0]
    model = cfg["providers"][target].get("default_model")
    if any(name not in usable for name in cfg["providers"]) and not model:
        raise Blocked(f"Set default_model for {target} in factory.toml first")
    lines = []
    moved = [role for role, item in cfg["roles"].items() if item["provider"] not in usable]
    for role in moved:
        lines += ["", f"[roles.{role}]", f'provider = "{target}"', f'model = "{model}"']
        if ADAPTERS[target].default_effort:
            # This provider runs a role that names no effort at its own default, which is high. A moved role
            # therefore says its effort in the file: its own, or medium when its old provider had none to name.
            lines.append(f'effort = "{cfg["roles"][role].get("effort", "medium")}"')
    reduced = []
    for name, pipeline in cfg["pipelines"].items():
        primary = {role: (target if assigned_role(cfg, name, role) in moved
                          else profile(cfg, assigned_role(cfg, name, role))["provider"])
                   for role in STAGE_ROLES}
        if (pipeline.get("independence", "provider") == "provider"
                and not cross_provider(primary, independent_reviewers(pipeline))):
            lines += ["", f"[pipelines.{name}]", 'independence = "session"']
            reduced.append(name)
    return lines, reduced


def validated(root, text):
    """Load the shared configuration together with the proposed personal file, exactly as the factory will."""
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        shutil.copyfile(root / ".ai-factory/factory.toml", directory / "factory.toml")
        (directory / "factory.local.toml").write_text(text)
        return load_config(directory / "factory.toml")


def save_local(root, before, text):
    """Replace the personal settings with `text`, if they still read `before` (None: there was no file).

    The new text must load with the shared configuration first. It replaces the file in one step and keeps
    its permissions, so a refused, failed or interrupted write leaves the old file as it was. A file that
    changed since it was read is never overwritten with what was read, and a symlink is never followed.
    """
    local = safe_path(root, LOCAL_FILE)
    validated(root, text)
    current = local.read_text() if local.exists() else None
    require(current == before, f"{LOCAL_FILE} changed while this command ran. Nothing was written: run it again.")
    atomic_write(local, text.encode(), stat.S_IMODE(local.stat().st_mode) if local.exists() else 0o600)


def consent_changes(cfg, yes):
    """The consents to save after asking about each one: only those whose answer changes what is saved.

    Claude is asked about only when a role runs on Claude, or when Claude was authorized before.
    """
    claude = any(item["provider"] == "claude" for item in cfg["roles"].values())
    changes = {}
    for name, (give, take_back) in CONSENTS.items():
        current = cfg["factory"].get(name, False)
        if name == "claude_authorized" and not (claude or current):
            continue
        if yes(take_back if current else give):
            changes[name] = not current
    return changes


def with_consents(text, changes):
    for name, value in changes.items():
        text = with_setting(text, "factory", name, value)
    return text


def with_setting(text, section, key, value):
    """The personal settings with one key set in one section. Every other line stays as it was."""
    line = f"{key} = {json.dumps(value)}"  # a JSON string or list of strings is also valid TOML
    lines = text.splitlines()
    start = next((index for index, item in enumerate(lines) if item.strip() == f"[{section}]"), None)
    if start is None:
        return "\n".join([*lines, "", f"[{section}]", line]) + "\n"
    end = next((index for index in range(start + 1, len(lines)) if lines[index].lstrip().startswith("[")),
               len(lines))
    found = next((index for index in range(start + 1, end)
                  if re.match(rf"\s*{re.escape(key)}\s*=", lines[index])), None)
    if found is None:
        lines.insert(start + 1, line)
    else:
        lines[found] = line
    return "\n".join(lines) + "\n"


def configure(root, cfg, words, out=print):
    """Show the personal settings, or change one: ./factory config diff-viewer intellij."""
    local = root / LOCAL_FILE
    usage = [f"  {cli()} config diff-viewer " + "|".join(name for name in VIEWERS if name != "custom"),
             f"  {cli()} config diff-viewer custom <command> [{{before}} {{after}}]"]
    follow = f"  {cli()} config worktree on|off"
    current = local.read_text() if local.is_file() else "\n".join(LOCAL_HEADER) + "\n"
    if not words:
        display, _ = settings(cfg.get("display"))
        viewer = display["diff_viewer"]
        out(f"Personal settings · {LOCAL_FILE}" + ("" if local.is_file() else " (not created yet)"))
        out(f"  diff-viewer  {viewer} · {VIEWERS[viewer]}"
            + (" · " + " ".join(display["diff_viewer_command"]) if viewer == "custom" else ""))
        out(f"  worktree     {display['worktree']} · " + (
            "each task's candidate is also written to a Git worktree you can open in your IDE"
            if display["worktree"] == "on" else "a candidate is shown only when you ask for it"))
        pipelines = sorted(cfg["pipelines"])
        out(f"  pipelines    {', '.join(pipelines)} · the steps a task goes through, chosen per task")
        out(f"  models       provider, model and effort per role, the same in every pipeline · {cli()} models")
        out("\n".join(["", "Change where you review a candidate before the final approval:", *usage,
                       "Without {before} and {after}, a custom command gets the two folders as its last arguments.",
                       "", "Follow a task as local changes in your IDE while the factory works:", follow,
                       "", "Change who runs a role: edit [roles.NAME] (provider, model, effort) in " + LOCAL_FILE + ".",
                       f"Choose a pipeline for a task: {cli()} refine ID --pipeline " + "|".join(pipelines)]))
        return 0
    setting, choice, command = words[0], (words[1] if len(words) > 1 else None), list(words[2:])
    before = local.read_text() if local.is_file() else None
    if setting == "worktree" and choice in {"on", "off"} and not command:
        save_local(root, before, with_setting(current, "display", "worktree", choice))
        out(f"IDE worktree: {choice}. Saved in {LOCAL_FILE}; no task or approval is affected."
            + ("\nFrom the next run, each task's candidate is also written to a Git worktree beside this "
               "repository. Existing worktrees stay until you remove them." if choice == "on" else
               f"\nExisting worktrees stay until you remove them with {cli()} worktree ID --remove."))
        return 0
    if setting != "diff-viewer" or choice not in VIEWERS or bool(command) != (choice == "custom"):
        out("\n".join(["Nothing was changed. Use one of:", *usage, follow]))
        return 1
    text = with_setting(current, "display", "diff_viewer", choice)
    if command:
        text = with_setting(text, "display", "diff_viewer_command", command)
    save_local(root, before, text)
    out(f"Diff viewer: {choice} · {VIEWERS[choice]}. Saved in {LOCAL_FILE}; no task or approval is affected.")
    return 0


def offer_sign_in(root, found, yes, run, out, then=None):
    """For each CLI a role uses that is not signed in: its official sign-in, after an explicit yes.

    The CLI opens the browser and keeps its own tokens; the factory only asks its status again afterwards.
    agy has no sign-in subcommand, so it gets the documented steps instead. No time limit: it is the owner's.
    """
    for name, item in found["providers"].items():
        if item.get("sign_in", {}).get("state") not in {SIGN_IN_REQUIRED, INVALID_MODE}:
            continue
        login = ADAPTERS[name].login
        if login is None:
            out(f"{NAMES[name]}: run `agy` in a terminal and sign in with Google OAuth, using your personal Google "
                f"account. Then run {then or cli() + ' setup'} again.")
        elif yes(f"Sign in to {NAMES[name]} using your browser?"):
            try:  # the terminal stays the owner's; only the environment is narrowed to what a sign-in needs
                done = run([item["path"], *login], env=sign_in_environment())
            except OSError:
                out(f"Could not start the {NAMES[name]} sign-in.")
                continue
            if done.returncode:
                out(f"The {NAMES[name]} sign-in ended with exit code {done.returncode}.")
            check_sign_in(root, name, item)  # only this check says whether it worked
            out(f"{NAMES[name]}: {item['sign_in']['state']} ({item['sign_in']['detail']}).")
        else:
            out(f"{NAMES[name]} stays signed out. Factory stops before any call to it until you sign in.")


def setup(root, cfg, *, ask=None, run=subprocess.run, which=shutil.which, out=print):
    """Guided first-time setup. `ask` is None when nobody can answer: then nothing is changed."""
    found = survey(root, cfg, which, auth=ask is not None)
    out(doctor_text(root, found, next_step=False))
    out("")
    yes = lambda question: ask is not None and ask(question + " [y/N] ").strip().lower() in {"y", "yes"}
    try:
        offer_sign_in(root, found, yes, run, out)
    except KeyboardInterrupt:
        out(f"\nSign-in interrupted. Nothing was saved. Run {cli()} setup again when you are ready.")
        return 130
    working = [name for name, item in found["providers"].items() if item["ok"]]
    local = root / LOCAL_FILE
    # The file init writes says nothing yet: with it, setup asks as the first time, and keeps its comments.
    existing = local.read_text() if local.is_file() else None
    starter = existing is not None and untouched(root, existing)
    if existing is not None and not starter and ask is not None:
        before = local.read_text()
        out(f"Personal settings: {LOCAL_FILE} exists. Only the consents you change below are written; "
            "every other line stays as it is.")
        own = override_lines(before)
        if own:
            out("  Your settings, kept as they are:\n" + "\n".join(own))
        current = validated(root, before)  # what the file says now, not what this command started with
        out("  " + consent_text(current["factory"]))
        changes = consent_changes(current, yes)
        if changes:
            out("Saving in " + LOCAL_FILE + ": " + ", ".join(f"{name} = {str(value).lower()}"
                                                            for name, value in changes.items()))
            save_local(root, before, with_consents(before, changes))
            out("Saved.")
        else:
            out("Consents unchanged. Nothing was written.")
    elif existing is not None and not starter:
        out(f"Personal settings: {LOCAL_FILE} exists. Run {cli()} setup in a terminal to change its consents.")
    elif not working:
        out("Install and sign in to at least one of the official CLIs (codex, claude, agy), then run setup again.")
    elif ask is None:
        out(f"No personal settings yet. Run {cli()} setup in a terminal to "
            + (f"fill in the {LOCAL_FILE} init created." if starter else f"create {LOCAL_FILE}."))
    else:
        out("The project's roles: " + "; ".join(
            f"{provider}: {', '.join(sorted(role for role, item in cfg['roles'].items() if item['provider'] == provider))}"
            for provider in used_providers(cfg)))
        out("Enter keeps them on the providers you have. Name fewer providers for a simpler local setup: their "
            "roles move to the first one you name, with separate review sessions where one provider reviews itself.")
        answer = ask(f"Which signed-in providers do you want to use? [{', '.join(working)}] ").strip()
        usable = [name.strip() for name in answer.split(",") if name.strip()] or working
        if not set(usable) <= set(working):
            out(f"Unknown or missing provider in: {answer}. Nothing was written.")
            return 1
        sections, reduced = local_sections(cfg, usable)
        # A starter keeps every line init wrote; the moved roles follow it, the consents change in place.
        base = existing.rstrip("\n") if starter else "\n".join(LOCAL_HEADER)
        text = "\n".join([base, *sections]) + "\n"
        text = with_consents(text, consent_changes(validated(root, text), yes))
        if text == (existing if starter else "\n".join(LOCAL_HEADER) + "\n") or (
                starter and tomllib.loads(text) == tomllib.loads(existing)):
            out("The shared defaults fit this machine. No personal settings are needed."
                + (f" {LOCAL_FILE} stays as init wrote it." if starter else ""))
        else:
            out(f"\nProposed {LOCAL_FILE}:\n\n{text}")
            if reduced:
                out("Review independence is reduced to separate sessions on one provider in: "
                    + ", ".join(reduced) + ". Every scope approval shows this.")
            if yes(f"Write {LOCAL_FILE}?"):
                save_local(root, existing, text)
                out(f"Wrote {LOCAL_FILE}.")
            else:
                out("Nothing was written.")
    missing = [name for name in TOOLS if not found["recommended"][name]]
    if missing:
        hint = found["install_hint"]
        if which("brew") and yes(f"Optional display tools are missing ({', '.join(missing)}). Run `{hint}` now?"):
            done = run(hint.split())
            out("Installed." if done.returncode == 0 else f"The installation failed. Run it yourself: {hint}")
        else:
            out(f"Optional display tools are missing ({', '.join(missing)}). {hint}")
    chosen = tomllib.loads(local.read_text()).get("display", {}) if local.is_file() else {}
    if ask is not None and ("diff_viewer" not in chosen or starter):  # init's example line is not a choice
        names = [name for name in VIEWERS if name != "custom"]
        answer = ask(f"Where do you want to review a candidate's changes? {', '.join(names)} [terminal] ").strip().lower()
        if answer in names and answer != "terminal":
            configure(root, cfg, ["diff-viewer", answer], out)
        elif answer and answer != "terminal":
            out(f"Kept the terminal. Change it later with {cli()} config diff-viewer, which also takes your own command.")
        else:  # Enter is an answer too, and the owner sees that it was taken
            out(f"Reviewing in the terminal. Change it later with {cli()} config diff-viewer.")
    saved = load_config(root / ".ai-factory/factory.toml")  # what setup saved, not what it started with
    found.update(subscription_confirmed=saved["factory"].get("subscription_confirmed", False),
                 claude_authorized=saved["factory"].get("claude_authorized", False), used=used_providers(saved))
    for name in found["used"]:
        item = found["providers"][name]
        if found.get("auth_checked") and item["ok"] and "sign_in" not in item:
            check_sign_in(root, name, item)  # it runs a role now, and nobody had asked it
    # Setup that ends by naming itself as the next step says why: the last question asked is not the reason.
    open_points = setup_problems(found) or ([] if found["subscription_confirmed"] else ["subscription use not confirmed"])
    if ask is not None and open_points:
        out("\nSetup is not finished: " + "; ".join(open_points) + ".")
        if not found["subscription_confirmed"]:
            out("Run setup again and answer y to the subscription question, or add --subscription-only to each "
                "live command.")
    out("\nNext\n" + "\n".join("  " + line for line in next_steps(found)))
    return 0 if ready(found) else 1
