"""Environment checks and first-time setup: what is installed, what is missing, what to do about it.

Version and help probes only. Nothing here calls a model, reads a credential or changes a setting
without the developer's explicit yes. Outside the policy hash.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .core import STAGE_ROLES, Blocked, FactoryError, assigned_role, cross_provider, load_config, profile
from .display import PURPOSE, TOOLS, find_tool, install_hint, settings
from .providers import ADAPTERS, credential_names, executable_for, metadata
from .quality import java_runtimes


EXPECTED_FLAGS = {
    "codex": ["--ignore-user-config", "--sandbox", "--output-schema", "--json", "--ephemeral", "--model"],
    "claude": ["--restricted", "--tools", "--strict-mcp-config", "--json-schema", "--effort", "--permission-prompts"],
    "gemini": ["--sandbox", "--input-format", "--output-format", "--settings", "--json-schema", "--model"],
}
MINIMUM = {"codex": (0, 173, 0), "claude": (2, 1, 321), "gemini": (1, 5, 23)}
LOCAL_FILE = ".ai-factory/factory.local.toml"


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
    lines.append("  Credential variables kept away from agents: "
                 + (", ".join(found["credential_names_excluded"]) or "none detected"))
    lines += ["", "Ready." if healthy(found) else "Not ready: install what is marked MISSING under Required, "
              "AI providers (one is enough) and Build checks."]
    return "\n".join(lines)


def show_models(root, cfg, args):
    pipeline = args.pipeline or cfg["default_pipeline"]
    if pipeline not in cfg["pipelines"]:
        raise Blocked(f"Unknown pipeline: {pipeline}")
    print(f"[FACTORY] Pipeline {pipeline}")
    failed = False
    roles = ["refiner", "planner", "orchestrator", "architect", "tester", "test_writer", "developer",
             "documentation", "code_reviewer"]
    if cfg["pipelines"][pipeline].get("extra_security_review"):
        roles.append("security_reviewer")
    selected = {role: profile(cfg, pipeline, assigned_role(cfg, pipeline, role)) for role in roles}
    for stage, item in selected.items():
        print(f"  {stage}: {item['provider']} / {item['model']} / {item.get('effort', 'model preset')}")
    if args.catalog:
        checked = set()
        for item in selected.values():
            provider = item["provider"]
            key = (provider, item["model"], item.get("effort"))
            if key in checked:
                continue
            checked.add(key)
            try:
                executable, _ = capabilities(root, cfg, provider)
                print(f"[{provider.upper()}] {item['model']} · {ADAPTERS[provider].check(executable, root, item)}")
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
    lines = ["# Personal factory settings for this machine. Gitignored.",
             "# Never store tokens, keys or account identifiers here."]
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
        reviewers = {"architect", "code_reviewer"} | ({"security_reviewer"} if pipeline.get("extra_security_review")
                                                       else set())
        if pipeline.get("independence", "provider") == "provider" and not cross_provider(primary, reviewers):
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
    out('\nNext: ./factory new feature "What you want"   ·   ./factory list')
    return 0 if healthy(found) else 1
