#!/usr/bin/env python3
"""Terminal entry point for the local HTTPKT factory."""

import sys

if sys.version_info < (3, 11):
    sys.exit(f"The factory needs Python 3.11 or newer. This is Python {sys.version.split()[0]}.")

import argparse
import json
from pathlib import Path
import re
import subprocess
import tomllib

from httpkt_factory import views
from httpkt_factory.core import Blocked, FactoryError, INTERRUPTED, State, load_config, require, safe_path
from httpkt_factory.display import Display
from httpkt_factory.intake import KINDS, PRIORITIES, load_tasks, register
from httpkt_factory.onboarding import doctor_text, healthy, setup, show_models, survey
from httpkt_factory.providers import ADAPTERS, ProcessFailure, Providers
from httpkt_factory.quality import Quality
from httpkt_factory.workflow import Workflow


ROOT = Path(__file__).resolve().parents[1]


def emit(value):
    """The --json form of a view: one JSON document on standard output and nothing else."""
    print(json.dumps(value, indent=2, ensure_ascii=False))


def terminal_confirm(kind, binding, summary=None):
    """Ask the owner at the terminal. Only the typed word APPROVE approves; nothing here can answer for them."""
    text = summary or f"Approve {kind} for this exact identity?\n{json.dumps(binding, indent=2)}"
    try:
        with open("/dev/tty", "r") as tty_input, open("/dev/tty", "w") as tty_output:
            if not tty_input.isatty():
                raise Blocked("Approval requires a human terminal")
            tty_output.write(f"\n{text}\n\nType APPROVE to approve, anything else to decline: ")
            tty_output.flush()
            return tty_input.readline().strip() == "APPROVE"
    except OSError as error:
        raise Blocked("Approval requires a human terminal; use approve from Terminal, Warp or IntelliJ") from error


def approval_boundary(flow, kind=None, *, verbose=False):
    """Explain the pending approval, ask for it, and confirm what was stored."""
    def approve(name):
        asked = []

        def confirm(label, binding):
            asked.append(label)
            try:
                summary = views.approval_summary(flow, label, binding, verbose=verbose)
            except (FactoryError, KeyError, OSError):
                # The explanation is a convenience. The exact identity can always be approved as it is.
                return terminal_confirm(label, binding)
            if summary is None:
                print("[FACTORY] The source changed while this approval was prepared. Nothing was approved; "
                      "run the command again.", flush=True)
                return False
            return terminal_confirm(label, binding, summary)

        done = flow.approve(name, confirm)
        if done:
            print("\n" + views.approved_text(flow, asked[-1] if asked else name), flush=True)
        elif asked:
            print("\nNot approved. Nothing was changed.", flush=True)
        return done

    stage = flow.data["stage"]
    if kind == "baseline" or stage in {"BACKLOG", "REFINED"}:
        return approve("baseline")
    if stage == "PLAN_APPROVAL_REQUIRED":
        if not flow.has_approval("baseline") and not approve("baseline"):
            return False
        return approve("plan")
    if stage == "FINAL_APPROVAL_REQUIRED":
        return approve("final")
    raise Blocked("This stage is not awaiting approval")


def look(flow):
    """Check a task against the current source without changing anything. Returns what needs attention."""
    try:
        flow.prepare(write=False)
    except (Blocked, FileNotFoundError) as error:
        return str(error)
    return None


def describe(flow, *, attention=None, verbose=False, full=False, gap=True):
    """Print where the task is, why it stopped if it did, and the exact command that comes next."""
    info = views.status(flow, attention)
    print("\n" * gap + views.status_text(info, views.technical(flow) if verbose else None, full=full), flush=True)
    return info


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    technical = "also show hashes, paths and timings"
    machine = "print one JSON document instead of text"
    commands.add_parser("setup", help="check this machine and create personal settings")
    commands.add_parser("doctor", help="check tools, providers and configuration").add_argument(
        "--json", action="store_true", help=machine)
    commands.add_parser("list", help="all tasks, one line each").add_argument(
        "--json", action="store_true", help=machine)
    status = commands.add_parser("status", help="where each task is and what to run next")
    status.add_argument("task", nargs="?")
    status.add_argument("--verbose", action="store_true", help=technical)
    status.add_argument("--json", action="store_true", help=machine)
    commands.add_parser("backlog", help="the historical findings and the task list")
    models = commands.add_parser("models")
    models.add_argument("--pipeline")
    models.add_argument("--catalog", action="store_true", help="official non-inference catalog/auth probes")
    for name in ("new", "intake"):
        sub = commands.add_parser(name)
        if name == "new":
            sub.add_argument("kind", choices=sorted(KINDS))
            sub.add_argument("description")
        else:
            sub.add_argument("file", type=Path)
            sub.add_argument("--kind", choices=sorted(KINDS), default="feature")
        sub.add_argument("--priority", choices=sorted(PRIORITIES))
        sub.add_argument("--depends-on", action="append", default=[])
    for name in ("show", "diff", "refine", "plan", "review-plan", "approve", "run", "resume", "run-all",
                 "report", "pause", "cancel"):
        sub = commands.add_parser(name)
        if name != "run-all":
            sub.add_argument("task")
        else:
            sub.add_argument("--priority", choices=sorted(PRIORITIES))
        sub.add_argument("--pipeline")
        if name in {"show", "report", "approve", "run", "resume", "refine"}:
            sub.add_argument("--verbose", action="store_true", help=technical)
        if name in {"show", "diff", "report"}:
            sub.add_argument("--json", action="store_true", help=machine)
        if name == "show":
            sub.add_argument("--plan", action="store_true", help="show the current plan instead of the specification")
        if name == "diff":
            sub.add_argument("--side-by-side", action="store_true", help="two columns; needs delta")
            sub.add_argument("--stat", action="store_true", help="only the changed files and line counts")
        if name in {"refine", "plan", "review-plan", "run", "resume", "run-all"}:
            sub.add_argument("--dry-run", action="store_true")
            sub.add_argument("--subscription-only", action="store_true",
                             help="attest that subscription usage is authorized and overages are off")
            sub.add_argument("--authorize-claude", action="store_true",
                             help="explicitly authorize this Claude account for the invocation")
            sub.add_argument("--retry-agent", action="store_true", help="request a fresh result instead of a cached artifact")
        if name in {"run", "resume"}:
            group = sub.add_mutually_exclusive_group()
            group.add_argument("--interactive", dest="interactive", action="store_true", default=None)
            group.add_argument("--non-interactive", dest="interactive", action="store_false")
        if name == "refine":
            sub.add_argument("--provider", choices=sorted(ADAPTERS))
        if name in {"run", "resume"}:
            sub.add_argument("--provider", choices=sorted(ADAPTERS),
                             help="run the remaining model stages of this task on this signed-in provider; "
                                  "remembered for the task, and for claude it also authorizes Claude")
            sub.add_argument("--model", help="model for --provider instead of its default_model")
        if name == "approve":
            sub.add_argument("--baseline", action="store_true")
    return parser


def flow_for(root, cfg, task, state, args):
    providers = Providers(cfg, subscription=(getattr(args, "subscription_only", False)
                                              or cfg["factory"].get("subscription_confirmed", False)),
                          claude=getattr(args, "authorize_claude", False))
    providers.retry_agent = getattr(args, "retry_agent", False)
    return Workflow(root, cfg, task, state, providers, Quality(cfg))


def show(flow, screen, args, *, dry=False):
    """The status block and one document: the specification, or with --plan the current plan."""
    attention = look(flow)
    wants_plan = getattr(args, "plan", False)
    try:
        plan = flow.read_artifact(flow.data["plan"]) if "plan" in flow.data else None
    except Blocked:
        plan = None
    specification = flow.spec_path.read_text() if flow.spec_path.is_file() else None
    if getattr(args, "json", False):
        emit({**views.status(flow, attention), "technical": views.technical(flow),
              "specification": specification, "plan": plan})
        return 0
    describe(flow, attention=attention, verbose=getattr(args, "verbose", False), full=True, gap=False)
    if dry:
        print("\nDry run: no model was called and nothing was approved, built or changed.")
        return 0
    document = plan if wants_plan else specification
    if document is None:
        print("\nNo plan yet." if wants_plan else "\nThe specification file is missing.")
        return 0
    print(flush=True)
    screen.markdown(document)
    if plan and not wants_plan:
        print(f"\nThere is a plan: {views.command(flow, 'show', '--plan')}")
    return 0


def diff(flow, screen, args):
    """Show the candidate's changes. Nothing is applied and the working tree is not touched."""
    attention = look(flow)
    found = views.candidate(flow)
    files = views.changes(found["diff"]) if found else []
    if args.json:
        emit({"id": flow.task["id"], "verified": bool(found and found["verified"]), "files": files,
              "diff": found["diff"] if found else "", "attention": attention})
        return 0
    if not found:
        print(f"{flow.task['id']} has no candidate changes yet.")
        if not screen.rich():
            return 0
        describe(flow, attention=attention)
        return 0
    summary = [f"{flow.task['id']} · candidate, " + ("verified by the build checks" if found["verified"]
                                                    else "in progress and not verified yet"),
               *("  " + line for line in views.changes_text(files))]
    if args.stat:
        print("\n".join(summary))
        return 0
    if not screen.rich():
        # Redirected or piped: exactly the patch, so it can go straight into a file or git apply --check.
        screen.write(found["diff"])
        return 0
    print("\n".join(summary) + "\n", flush=True)
    screen.diff(found["diff"], side_by_side=args.side_by_side)
    if attention:
        print(f"\nNote: {views.stopped_reason(flow.data, attention)}.")
    print("\nNothing was applied. Your working tree is unchanged.")
    return 0


def main(argv=None, root=ROOT):
    args = build_parser().parse_args(argv)
    cfg = load_config(root / ".ai-factory/factory.toml")
    load_tasks(root, cfg)
    command = args.command
    screen = Display(cfg.get("display"), plain=getattr(args, "json", False))
    local = safe_path(root, cfg["factory"]["local_directory"])
    if command in {"new", "intake"}:
        text = args.description if command == "new" else args.file.read_text()
        priority = args.priority or {"security": "P0", "bug": "P1"}.get(args.kind, "P2")
        key, created = register(root, cfg, text, args.kind, priority, args.depends_on, imported=command == "intake")
        print(f"[FACTORY] {key} · {'registered' if created else 'duplicate of existing task'}")
        cfg["tasks"] = {name: task for name, task in cfg["tasks"].items() if not task.get("registered")}
        load_tasks(root, cfg)
        task = cfg["tasks"][key]
        step = views.next_step(flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args))
        print("\n".join(["Next: " + step["text"], *("  " + line for line in step["commands"])]))
        return 0
    if command == "doctor":
        found = survey(root, cfg)
        emit(found) if args.json else print(doctor_text(root, found))
        return 0 if healthy(found) else 1
    if command == "setup":
        return setup(root, cfg, ask=input if sys.stdin.isatty() and sys.stdout.isatty() else None)
    if command == "models":
        return show_models(root, cfg, args)
    if command == "list":
        entries = views.task_list(root, cfg, local)
        emit({"tasks": entries}) if args.json else print(views.list_text(entries))
        return 0
    if command == "backlog":
        screen.markdown((root / ".ai-factory/BACKLOG.md").read_text())
        print("\n" + views.list_text([e for e in views.task_list(root, cfg, local)]))
        return 0
    if command == "run-all":
        pending = sorted(((key, task) for key, task in cfg["tasks"].items()
                          if not args.priority or task.get("priority", "P2") == args.priority),
                         key=lambda pair: (pair[1].get("priority", "P2"), pair[0]))
        completed = {key for key, task in cfg["tasks"].items()
                     if State(safe_path(local, task["id"]), task).data["stage"] == "COMPLETED"}
        pending = [(key, task) for key, task in pending if key not in completed]
        if args.dry_run:
            for key, task in pending:
                stage = State(safe_path(local, task["id"]), task).data["stage"]
                waiting = set(task.get("dependencies", [])) - completed
                print(f"[FACTORY] Batch preview · {key} · {stage}"
                      + (f" · waiting for {', '.join(sorted(waiting))}" if waiting else ""))
            return 0
        while pending:
            eligible = next(((key, task) for key, task in pending
                             if set(task.get("dependencies", [])) <= completed), None)
            require(eligible is not None, "Batch has unmet dependencies")
            key, task = eligible
            pending.remove(eligible)
            print(f"[FACTORY] Batch · {key}")
            flags = ["--" + opt for opt in ("subscription-only", "authorize-claude", "retry-agent")
                     if getattr(args, opt.replace("-", "_"), False)]
            if args.pipeline:
                flags += ["--pipeline", args.pipeline]
            result = main(["run", key, "--non-interactive", *flags], root)
            if result or State(safe_path(local, task["id"]), task).data["stage"] != "COMPLETED":
                print(f"[FACTORY] Batch stopped at {key}")
                return result
            completed.add(key)
        return 0

    def find(name):
        return cfg["tasks"].get(name) or next((t for t in cfg["tasks"].values() if t["id"] == name), None)

    if command == "status":
        if args.task and not find(args.task):
            raise Blocked(f"Unknown task: {args.task}. See ./factory list.")
        blocks = []
        order = {entry["id"]: index for index, entry in enumerate(views.task_list(root, cfg, local))}
        for task in ([find(args.task)] if args.task
                     else sorted(cfg["tasks"].values(), key=lambda item: order[item["id"]])):
            flow = flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args)
            info = views.status(flow, look(flow))
            detail = views.technical(flow) if args.verbose or args.json else None
            blocks.append({**info, "technical": detail} if args.json else views.status_text(info, detail))
        if args.json:
            emit({"tasks": blocks})
        else:
            print("\n\n".join(blocks) if blocks else views.list_text([]))
        return 0
    task = find(args.task)
    if not task and command == "show" and re.fullmatch(r"R(?:[1-9]|1[0-2])", args.task):
        backlog = (root / ".ai-factory/BACKLOG.md").read_text()
        for section in re.split(r"(?=^## R\d+\b)", backlog, flags=re.M):
            if section.startswith("## " + args.task + " "):
                screen.markdown(section.strip())
                return 0
    if not task:
        raise Blocked(f"Unknown task: {args.task}. See ./factory list.")
    if args.pipeline and args.pipeline not in cfg["pipelines"]:
        raise Blocked(f"Unknown pipeline: {args.pipeline}")
    directory = safe_path(local, task["id"])
    state = State(directory, task, None if command == "refine" else args.pipeline)
    dry = getattr(args, "dry_run", False)
    if command in {"show", "diff"} or dry:
        flow = flow_for(root, cfg, task, state, args)
        return diff(flow, screen, args) if command == "diff" else show(flow, screen, args, dry=dry)
    verbose = getattr(args, "verbose", False)
    with state.lock():
        state = State(directory, task, None if command == "refine" else args.pipeline)
        flow = flow_for(root, cfg, task, state, args)
        try:
            if command == "approve" and args.baseline:
                if not flow.data.get("stale"):
                    try:
                        flow.prepare()
                    except Blocked:
                        if not flow.data.get("stale"):
                            raise
                if not approval_boundary(flow, "baseline", verbose=verbose):
                    return 1
                describe(flow)
                return 0
            if command == "refine" and flow.registered and not flow.data["approvals"]:
                # Nothing approved yet, so drift only means: start the refinement again.
                try:
                    flow.prepare()
                except Blocked:
                    if not flow.data.get("stale"):
                        raise
                    flow.require_refinement()
            flow.prepare()
            if command == "report":
                flow.collect_runs()
                info = views.status(flow)
                text = views.report_markdown(flow, info, verbose=verbose)
                saved = (state.directory / flow.artifact("REPORT.md", text)["path"]).relative_to(root).as_posix()
                if args.json:
                    emit({**info, "technical": views.technical(flow), "runs": flow.data["runs"],
                          "gates": flow.data["gates"], "events": flow.data["events"], "report": saved})
                else:
                    screen.markdown(text)
                    print(f"\nSaved as {saved}")
                return 0
            if command == "approve":
                if not approval_boundary(flow, "baseline" if args.baseline else None, verbose=verbose):
                    return 1
                describe(flow)
                return 0
            if command in {"pause", "cancel"}:
                if flow.data["stage"] == "COMPLETED":
                    raise Blocked("Task already completed")
                state.move("PAUSED" if command == "pause" else "CANCELLED", "Requested from terminal")
                describe(flow)
                return 0
            if not flow.providers.subscription:
                describe(flow, verbose=verbose)
                print("\nNo model was called. A live command needs --subscription-only as shown under Next, "
                      "or confirm once with ./factory setup.")
                return 0
            if command in {"run", "resume"}:
                try:
                    choice = flow.choose_provider(args.provider, args.model)
                except Blocked as error:
                    # A refused switch changes nothing: the task stays at its checkpoint with its approvals.
                    print(f"[FACTORY] {error}", file=sys.stderr)
                    return 1
                # Naming Claude for this task is the owner's explicit choice of that account for it.
                if choice and choice["provider"] == "claude":
                    flow.providers.claude = True
            if flow.data["stage"] == "COMPLETED":
                describe(flow, verbose=verbose)
                return 0
            for dependency in task.get("dependencies", []):
                prior = cfg["tasks"].get(dependency)
                require(prior and State(safe_path(local, prior["id"]), prior).data["stage"] == "COMPLETED",
                        f"Dependency {dependency} is not complete")
            if command in {"resume", "refine"} and flow.data["stage"] in INTERRUPTED:
                state.move(flow.data["resume_stage"], "Explicit resume")
            if command == "refine" or (command == "resume" and flow.data["stage"] == "REFINING"):
                flow.refine(getattr(args, "provider", None), args.pipeline)
                describe(flow, verbose=verbose)
                return 0
            interactive = getattr(args, "interactive", None)
            if interactive is None:
                interactive = cfg["factory"].get("interactive", True)
            if flow.data["stage"] == "REFINED" and not flow.has_approval("baseline"):
                if not interactive:
                    describe(flow, verbose=verbose)
                    return 0
                if not approval_boundary(flow, verbose=verbose):
                    return 1
            if command in {"plan", "review-plan"} and flow.data["stage"] in {
                    "TEST_IMPLEMENTATION", "RED_VERIFICATION", "IMPLEMENTATION", "GREEN_VERIFICATION",
                    "FINAL_REVIEW", "FINAL_APPROVAL_REQUIRED", "COMPLETED"}:
                describe(flow, verbose=verbose)
                return 0
            stop = {"plan": "PLAN_READY", "review-plan": "PLAN_APPROVAL_REQUIRED"}.get(command)
            if command != "plan" or flow.data["stage"] in {"BACKLOG", "REFINED", "PLANNING"}:
                flow.advance(stop=stop)
            while command in {"run", "resume"} and interactive and flow.data["stage"] in {
                    "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}:
                if not approval_boundary(flow, verbose=verbose):
                    break
                flow.advance()
            flow.collect_runs()
            describe(flow, verbose=verbose)
            return 0
        except KeyboardInterrupt:
            flow.providers.cancel.set()
            state.move("PAUSED", "Interrupted by owner; saved checkpoint, rerun resume")
            describe(flow)
            return 130
        except (Blocked, ProcessFailure) as error:
            # A refused approval leaves the task where it was; drift found by prepare() is already recorded.
            stopped = command != "approve" and flow.data["stage"] not in {
                "COMPLETED", "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}
            if stopped:
                stop_stage = ("FAILED" if isinstance(error, ProcessFailure) and
                              error.kind in {"process_error", "timeout"} else "BLOCKED")
                if flow.data["stage"] != stop_stage or not flow.data["events"]:
                    state.move(stop_stage, str(error))
            else:
                print(f"[FACTORY] {error}", file=sys.stderr)
            if isinstance(error, ProcessFailure) and error.kind == "quota":
                print(f"[FACTORY] {getattr(error, 'provider', None) or 'The provider'} is out of quota. "
                      "The checkpoint is saved and nothing switches to paid usage.", flush=True)
            if stopped:
                # Why it stopped and the exact command that continues it. Never let this hide the error.
                try:
                    flow.collect_runs()
                    describe(flow)
                except (FactoryError, KeyError, OSError):
                    pass
            return 1
        finally:
            if state.file.exists():
                flow.collect_runs()
                state.save()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (FactoryError, OSError, ValueError, KeyError, TypeError, tomllib.TOMLDecodeError,
            subprocess.SubprocessError) as error:
        print(f"[FACTORY] {error}", file=sys.stderr)
        sys.exit(1)
