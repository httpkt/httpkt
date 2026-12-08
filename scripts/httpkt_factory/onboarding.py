"""Environment checks and first-time setup: what is installed, what is missing, what to do about it.

Version and help probes only. Nothing here calls a model, reads a credential or changes a setting
without the developer's explicit yes. Outside the policy hash.
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from .core import (STAGE_ROLES, Blocked, FactoryError, assigned_role, cross_provider, independent_reviewers, load_config,
                   offered, profile)
from .display import PURPOSE, TOOLS, VIEWERS, find_tool, install_hint, settings
from .providers import ADAPTERS, credential_names, executable_for, metadata
from .quality import java_runtimes


EXPECTED_FLAGS = {
    "codex": ["--ignore-user-config", "--sandbox", "--output-schema", "--json", "--ephemeral", "--model"],
    "claude": ["--restricted", "--tools", "--strict-mcp-config", "--json-schema", "--effort", "--permission-prompts"],
    "gemini": ["--sandbox", "--input-format", "--output-format", "--settings", "--json-schema", "--model"],
}
MINIMUM = {"codex": (0, 173, 0), "claude": (2, 1, 321), "gemini": (1, 5, 23)}
LOCAL_FILE = ".ai-factory/factory.local.toml"
LOCAL_HEADER = ["# Personal factory settings for this machine. Gitignored.",
                "# Never store tokens, keys or account identifiers here."]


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


def survey(root, cfg, which=shutil.which):
    """What this machine has, as data: doctor prints it, setup acts on it, --json returns it."""
    providers = {}
    for name in cfg["providers"]:
        try:
            path, version = capabilities(root, cfg, name)
            providers[name] = {"ok": True, "version": version, "path": path}
        except FactoryError as error:
            providers[name] = {"ok": False, "detail": str(error)}
    required = cfg["quality"]["java_versions"]
    runtimes = java_runtimes(root, required, cfg["quality"].get("jdk_homes"))
    _, problems = settings(cfg.get("display"))
    return {
        "python": sys.version.split()[0],
        "required": {name: which(name) for name in ("git",)},
        "providers": providers,
        "build": {"mvn": which("mvn"),
                  "java": {str(v): (runtimes[v][1] if v in runtimes else None) for v in required}},
        "recommended": {**{name: find_tool(name, which) for name in TOOLS}, "rg": which("rg")},
        "install_hint": install_hint([name for name in TOOLS if not find_tool(name, which)], which),
        "local_configuration": (root / LOCAL_FILE).is_file(),
        "pipelines": offered(cfg),
        "subscription_confirmed": cfg["factory"].get("subscription_confirmed", False),
        "display_problems": problems,
        "credential_names_excluded": credential_names(),
    }


def healthy(found):
    return bool(found["required"]["git"] and found["build"]["mvn"]
                and any(item["ok"] for item in found["providers"].values()))


def doctor_text(root, found):
    def line(name, value, missing):
        return f"  {name.ljust(8)} {value if value else 'MISSING · ' + missing}"

    lines = [f"Factory check · {root}", "Version and help probes only: no model call, no account usage check.", "",
             "Required",
             line("python", found["python"], ""),
             line("git", found["required"]["git"], "install Git")]
    lines += ["", "AI providers (at least one signed-in official CLI)"]
    for name, item in found["providers"].items():
        lines.append(line(name, f"{item['version']} · {item['path']}" if item["ok"] else None,
                          item.get("detail", "")))
    working = [name for name, item in found["providers"].items() if item["ok"]]
    if working and len(working) < len(found["providers"]):
        lines.append("  Not every provider is installed. `./factory setup` moves their roles to one you have.")
    lines += ["", "Build checks (needed for RED and GREEN)",
              line("mvn", found["build"]["mvn"], "install Maven")]
    lines += [line(f"java {version}", detail, "install this JDK; a candidate cannot complete without it")
              for version, detail in found["build"]["java"].items()]
    lines += ["", "Recommended (the factory works without them, output is then plain text)"]
    lines += [line(name, found["recommended"][name], PURPOSE[name]) for name in TOOLS]
    lines.append(line("rg", found["recommended"]["rg"], "faster, better targeted refinement context"))
    if found["install_hint"]:
        lines.append(f"  Install: {found['install_hint']}")
    lines += ["", "Configuration",
              f"  Personal settings: {LOCAL_FILE} " + ("(present)" if found["local_configuration"]
                                                        else "(none yet · ./factory setup creates it)"),
              "  Subscription use confirmed: " + ("yes" if found["subscription_confirmed"]
                                                    else "no · live commands need --subscription-only")]
    lines += [f"  Display setting ignored: {problem}" for problem in found["display_problems"]]
    lines += [f"  Pipelines, the steps a task goes through: {', '.join(found['pipelines'])}",
              "  Models, who runs each role (provider, model, effort), the same in every pipeline: ./factory models"]
    lines.append("  Credential variables kept away from agents: "
                 + (", ".join(found["credential_names_excluded"]) or "none detected"))
    lines += ["", "Ready." if healthy(found) else "Not ready: install what is marked MISSING under Required, "
              "AI providers (one is enough) and Build checks."]
    return "\n".join(lines)


ROLE_ORDER = ("refiner", "planner", "architect", "tester", "orchestrator", "security_reviewer", "test_writer",
              "developer", "documentation", "code_reviewer")


def pipeline_roles(pipeline):
    """The roles a pipeline can call, each with when it is called (None: for every task)."""
    roles = dict.fromkeys(("refiner", "test_writer", "developer", "code_reviewer"))
    roles["documentation"] = "when only documentation changes"
    if pipeline.get("plan", True):
        roles.update(dict.fromkeys(("planner", "architect", "tester")))
        roles["orchestrator"] = None if pipeline.get("consolidate") else "when a plan review asks for changes"
        roles["security_reviewer"] = None if pipeline.get("extra_security_review") else "security or deep risk only"
    return roles


def pipeline_steps(pipeline):
    """The owner's steps through a pipeline, in order, in one line."""
    steps = ["approve specification"]
    if pipeline.get("plan", True):
        steps += ["plan", "plan reviews", "approve plan"]
    steps += ["tests", "change", "build checks", "final review", "approve result"]
    return (" → ".join(steps) + ("" if pipeline.get("plan", True) else " · low risk only")
            + (" · retired, takes no new work" if pipeline.get("retired") else ""))


def models_text(cfg, names):
    """Two separate answers: who runs each role, and which steps each pipeline has."""
    used = {}
    for role in ROLE_ORDER:
        for name in names:
            when = pipeline_roles(cfg["pipelines"][name])
            if role in when:
                item = profile(cfg, name, assigned_role(cfg, name, role))
                used.setdefault((role, item["provider"], item["model"], item.get("effort") or "model preset"),
                                []).append((name, when[role]))
    table = [("role", "provider", "model", "effort", "used in")]
    for row, where in used.items():
        notes = {note for _, note in where}
        text = ", ".join(name if len(notes) == 1 or not note else f"{name} ({note})" for name, note in where)
        table.append((*row, text + (f" · {next(iter(notes))}" if len(notes) == 1 and None not in notes else "")))
    widths = [max(len(row[column]) for row in table) for column in range(4)]
    kept = [name for name in names if cfg["pipelines"][name].get("retired")]
    lines = ["[FACTORY] Models · who runs each role. " + (
                 f"Pipeline {', '.join(kept)} is retired and keeps the model and effort it had." if kept
                 else "Set per role, the same in every pipeline."),
             *("  " + "  ".join([*(row[column].ljust(widths[column]) for column in range(4)), row[4]]) for row in table)]
    if any(row[3] == "model preset" for row in table):
        lines.append("  model preset: the provider has no effort setting, the model name carries the level.")
    lines += ["  Change one: [roles.NAME] provider, model, effort in .ai-factory/factory.local.toml (yours) "
              "or factory.toml (shared).",
              "[FACTORY] Pipelines · the steps a task goes through. Chosen per task, never changes a model or its effort."]
    width = max(len(name) for name in names)
    lines += [f"  {name.ljust(width)}  {pipeline_steps(cfg['pipelines'][name])}" for name in names]
    lines.append("  Choose one: the refinement recommends per task, and ./factory refine ID --pipeline "
                 + "|".join(offered(cfg)) + " decides.")
    return lines


def show_models(root, cfg, args):
    if args.pipeline and args.pipeline not in cfg["pipelines"]:
        raise Blocked(f"Unknown pipeline: {args.pipeline}. There are: {', '.join(offered(cfg))}")
    names = [args.pipeline] if args.pipeline else offered(cfg)
    print("\n".join(models_text(cfg, names)))
    failed = False
    if args.catalog:
        selected = {(item["provider"], item["model"], item.get("effort")): item
                    for name in names for role in pipeline_roles(cfg["pipelines"][name])
                    for item in [profile(cfg, name, assigned_role(cfg, name, role))]}
        for (provider, model, _), item in selected.items():
            try:
                executable, _ = capabilities(root, cfg, provider)
                print(f"[{provider.upper()}] {model} · {ADAPTERS[provider].check(executable, root, item)}")
            except FactoryError as error:
                print(f"[{provider.upper()}] {error}")
                failed = True
    return int(failed)


def local_configuration(cfg, usable, confirmed):
    """A personal factory.local.toml for a developer who uses only the providers in `usable`.

    Roles on other providers move to the first usable one with its default model. A pipeline that then
    has a writer and its reviewer on one provider is switched to separate review sessions, and says so.
    Returns the file text and the pipelines whose review independence was reduced.
    """
    target = usable[0]
    model = cfg["providers"][target].get("default_model")
    if any(name not in usable for name in cfg["providers"]) and not model:
        raise Blocked(f"Set default_model for {target} in factory.toml first")
    lines = list(LOCAL_HEADER)
    if confirmed:
        lines += ["", "[factory]", "subscription_confirmed = true"]
    moved = [role for role, item in cfg["roles"].items() if item["provider"] not in usable]
    for role in moved:
        lines += ["", f"[roles.{role}]", f'provider = "{target}"', f'model = "{model}"']
    reduced = []
    for name, pipeline in cfg["pipelines"].items():
        block = []
        primary = {role: (target if assigned_role(cfg, name, role) in moved
                          else profile(cfg, name, assigned_role(cfg, name, role))["provider"])
                   for role in STAGE_ROLES}
        if (pipeline.get("independence", "provider") == "provider"
                and not cross_provider(primary, independent_reviewers(pipeline))):
            block.append('independence = "session"')
            reduced.append(name)
        # A pipeline's own model for a moved role would otherwise stay with the provider it left.
        stale = [role for role, change in pipeline.get("overrides", {}).items() if role in moved and "model" in change]
        if block or stale:
            lines += ["", f"[pipelines.{name}]", *block]
            for role in stale:
                lines += [f"[pipelines.{name}.overrides.{role}]", f'model = "{model}"']
    return "\n".join(lines) + "\n", reduced


def validated(root, text):
    """Load the shared configuration together with the proposed personal file, exactly as the factory will."""
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        shutil.copyfile(root / ".ai-factory/factory.toml", directory / "factory.toml")
        (directory / "factory.local.toml").write_text(text)
        load_config(directory / "factory.toml")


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
    usage = ["  ./factory config diff-viewer " + "|".join(name for name in VIEWERS if name != "custom"),
             "  ./factory config diff-viewer custom <command> [{before} {after}]"]
    follow = "  ./factory config worktree on|off"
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
        out(f"  pipelines    {', '.join(offered(cfg))} · the steps a task goes through, chosen per task")
        out("  models       provider, model and effort per role, the same in every pipeline · ./factory models")
        out("\n".join(["", "Change where you review a candidate before the final approval:", *usage,
                       "Without {before} and {after}, a custom command gets the two folders as its last arguments.",
                       "", "Follow a task as local changes in your IDE while the factory works:", follow,
                       "", "Change who runs a role: edit [roles.NAME] (provider, model, effort) in " + LOCAL_FILE + ".",
                       "Choose a pipeline for a task: ./factory refine ID --pipeline " + "|".join(offered(cfg))]))
        return 0
    setting, choice, command = words[0], (words[1] if len(words) > 1 else None), list(words[2:])
    if setting == "worktree" and choice in {"on", "off"} and not command:
        text = with_setting(current, "display", "worktree", choice)
        validated(root, text)
        local.write_text(text)
        out(f"IDE worktree: {choice}. Saved in {LOCAL_FILE}; no task or approval is affected."
            + ("\nFrom the next run, each task's candidate is also written to a Git worktree beside this "
               "repository. Existing worktrees stay until you remove them." if choice == "on" else
               "\nExisting worktrees stay until you remove them with ./factory worktree ID --remove."))
        return 0
    if setting != "diff-viewer" or choice not in VIEWERS or bool(command) != (choice == "custom"):
        out("\n".join(["Nothing was changed. Use one of:", *usage, follow]))
        return 1
    text = with_setting(current, "display", "diff_viewer", choice)
    if command:
        text = with_setting(text, "display", "diff_viewer_command", command)
    validated(root, text)
    local.write_text(text)
    out(f"Diff viewer: {choice} · {VIEWERS[choice]}. Saved in {LOCAL_FILE}; no task or approval is affected.")
    return 0


def setup(root, cfg, *, ask=None, run=subprocess.run, which=shutil.which, out=print):
    """Guided first-time setup. `ask` is None when nobody can answer: then nothing is changed."""
    found = survey(root, cfg, which)
    out(doctor_text(root, found))
    out("")
    yes = lambda question: ask is not None and ask(question + " [y/N] ").strip().lower() in {"y", "yes"}
    working = [name for name, item in found["providers"].items() if item["ok"]]
    local = root / LOCAL_FILE
    if found["local_configuration"]:
        out(f"Personal settings: {LOCAL_FILE} exists and is left unchanged.")
    elif not working:
        out("Install and sign in to at least one of the official CLIs (codex, claude, agy), then run setup again.")
    elif ask is None:
        out(f"No personal settings yet. Run ./factory setup in a terminal to create {LOCAL_FILE}.")
    else:
        answer = ask(f"Which signed-in providers do you want to use? [{', '.join(working)}] ").strip()
        usable = [name.strip() for name in answer.split(",") if name.strip()] or working
        if not set(usable) <= set(working):
            out(f"Unknown or missing provider in: {answer}. Nothing was written.")
            return 1
        confirmed = yes("Do your signed-in subscriptions permit this work, with paid overages switched off?")
        text, reduced = local_configuration(cfg, usable, confirmed)
        validated(root, text)
        if len(text.splitlines()) <= 2:
            out("The shared defaults fit this machine. No personal settings are needed.")
        else:
            out(f"\nProposed {LOCAL_FILE}:\n\n{text}")
            if reduced:
                out("Review independence is reduced to separate sessions on one provider in: "
                    + ", ".join(reduced) + ". Every scope approval shows this.")
            if yes(f"Write {LOCAL_FILE}?"):
                local.write_text(text)
                out(f"Wrote {LOCAL_FILE}.")
            else:
                out("Nothing was written.")
        if not confirmed:
            out("Without that confirmation, add --subscription-only to each live command.")
    missing = [name for name in TOOLS if not found["recommended"][name]]
    if missing:
        hint = found["install_hint"]
        if which("brew") and yes(f"Optional display tools are missing ({', '.join(missing)}). Run `{hint}` now?"):
            done = run(hint.split())
            out("Installed." if done.returncode == 0 else f"The installation failed. Run it yourself: {hint}")
        else:
            out(f"Optional display tools are missing ({', '.join(missing)}). {hint}")
    chosen = tomllib.loads(local.read_text()).get("display", {}) if local.is_file() else {}
    if ask is not None and "diff_viewer" not in chosen:
        names = [name for name in VIEWERS if name != "custom"]
        answer = ask(f"Where do you want to review a candidate's changes? {', '.join(names)} [terminal] ").strip().lower()
        if answer in names and answer != "terminal":
            configure(root, cfg, ["diff-viewer", answer], out)
        elif answer and answer != "terminal":
            out("Kept the terminal. Change it later with ./factory config diff-viewer, which also takes your own command.")
    out('\nNext: ./factory new feature "What you want"   ·   ./factory list')
    return 0 if healthy(found) else 1
