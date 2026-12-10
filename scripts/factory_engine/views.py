"""Human-readable views of a task: status, next step, approval summaries, change overviews, the report.

Read-only. Every view is built from the task state the controller itself uses, and an approval summary
is built from the exact binding that is stored when the owner approves. The text and the --json form
come from the same dictionary. Outside the policy hash: wording never touches an approval.
"""
import json
import re

import subprocess

from . import commit
from .core import Blocked, FactoryError, INTERRUPTED, State, identity
from .display import effort_text
from .providers import effort_of
from .metrics import benchmark, benchmark_lines
from .timing import read_timing


# The owner's view of the pipeline: one step per thing that happens, in order.
STEPS = (
    ("Refine", {"BACKLOG", "REFINING"}),
    ("Scope approval", {"REFINED"}),
    ("Plan", {"PLANNING"}),
    ("Plan review", {"PLAN_READY", "PLAN_REVIEW", "CHANGES_REQUIRED"}),
    ("Plan approval", {"PLAN_APPROVAL_REQUIRED"}),
    ("Tests", {"TEST_IMPLEMENTATION"}),
    ("RED check", {"RED_VERIFICATION"}),
    ("Implementation", {"IMPLEMENTATION"}),
    ("GREEN check", {"GREEN_VERIFICATION"}),
    ("Final review", {"FINAL_REVIEW"}),
    ("Final approval", {"FINAL_APPROVAL_REQUIRED"}),
)
WORKING = {
    "REFINING": "Refining the request against the repository",
    "PLANNING": "Drafting the plan",
    "PLAN_READY": "Plan drafted, independent review is next",
    "PLAN_REVIEW": "Independent plan review",
    "CHANGES_REQUIRED": "Reviewers asked for changes to the plan",
    "PLAN_APPROVAL_REQUIRED": "Plan reviewed, waiting for your approval",
    "TEST_IMPLEMENTATION": "Writing the regression tests",
    "RED_VERIFICATION": "Checking that the new tests fail before the fix",
    "IMPLEMENTATION": "Writing the change",
    "GREEN_VERIFICATION": "Running the full build checks",
    "FINAL_REVIEW": "Independent review of the verified candidate",
    "FINAL_APPROVAL_REQUIRED": "Candidate verified and reviewed, waiting for your approval",
    "COMPLETED": "Completed, the candidate diff is ready for you to apply",
}
INTERRUPTION = {"BLOCKED": "Blocked", "FAILED": "Failed", "PAUSED": "Paused", "CANCELLED": "Cancelled"}
APPROVAL_NAMES = {"baseline": "scope", "plan": "plan", "final": "final"}
DRIFT = "The source, the specification or the factory rules changed after your approval"


def effective_stage(data):
    """The stage the task is at, looking through an interruption to the checkpoint it will resume."""
    if data["stage"] in INTERRUPTED:
        return data.get("resume_stage", "BACKLOG")
    return data["stage"]


def task_title(root, task, data=None):
    """The task's name where it is shown. Once refined it is the refinement's title, the one the commit gets;
    until then it is what the owner typed, which can be a whole description cut at its length limit."""
    refined = ((data or {}).get("refinement") or {}).get("title")
    if refined:
        return refined
    if task.get("title"):
        return task["title"]
    spec = root / task["directory"] / task.get("spec", "SPEC.md")
    if spec.is_file():
        for line in spec.read_text(errors="replace").splitlines():
            if line.startswith("# "):
                return line[2:].strip().removeprefix(task["id"]).lstrip(" ·:-")
    return ""


def when(stamp):
    return stamp[:16].replace("T", " ") + " UTC" if stamp else ""


PLAN_STEPS = {"Plan", "Plan review", "Plan approval"}


def has_plan(cfg, data):
    """Whether the task's pipeline has a plan stage, from saved state alone."""
    pipeline = cfg["pipelines"].get(data.get("pipeline") or cfg["default_pipeline"], {})
    return pipeline.get("plan", True)


def headline(data, attention=None, planned=True):
    """One sentence saying where the task is."""
    if data.get("stale") or attention:
        return "Needs a new baseline approval" if is_drift(data, attention) else "Needs attention"
    stage = data["stage"]
    if stage in INTERRUPTED:
        return f"{INTERRUPTION[stage]} at: {current_step(data, planned) or 'the start'}"
    if stage == "BACKLOG":
        return "Registered, not refined yet"
    if stage == "REFINED":
        outcome = data.get("refinement", {}).get("outcome", "ready")
        if outcome != "ready":
            return f"Refinement ended as {outcome.replace('_', ' ')}, needs your decision"
        if "baseline" not in data["approvals"]:
            return "Specification refined, waiting for your approval"
        return "Specification approved, ready to " + ("plan" if planned else "write the tests and the change")
    return WORKING[stage]


def is_drift(data, attention):
    return bool(data.get("stale") or (attention and ("drifted" in attention or "--baseline" in attention)))


def steps_for(planned=True):
    return [name for name, _ in STEPS if planned or name not in PLAN_STEPS]


def current_step(data, planned=True):
    stage = effective_stage(data)
    if stage == "COMPLETED":
        return None
    name = next(name for name, stages in STEPS if stage in stages)
    if stage == "REFINED":
        if data.get("refinement", {}).get("outcome", "ready") != "ready":
            name = "Refine"
        elif "baseline" in data["approvals"]:
            name = "Plan" if planned else "Tests"
    return name


def progress(data, planned=True):
    steps = steps_for(planned)
    current = current_step(data, planned)
    if current is None:
        return steps, None, []
    index = steps.index(current)
    return steps[:index], current, steps[index + 1:]


def roles_for(flow, stage):
    """The roles that make the next model call, empty when the next step is a build check or the owner's."""
    if stage in {"BACKLOG", "REFINING"}:
        return ["refiner"]
    if stage in {"REFINED", "PLANNING"}:
        return ["planner"] if flow.planned() else ["test_writer"]
    if stage in {"PLAN_READY", "PLAN_REVIEW"}:
        return flow.review_roles()
    if stage == "CHANGES_REQUIRED":
        return ["orchestrator"]
    if stage == "TEST_IMPLEMENTATION":
        return ["test_writer"]
    if stage == "IMPLEMENTATION":
        return ["developer"]
    if stage == "FINAL_REVIEW":
        return ["code_reviewer"]
    return []


def models(flow, roles):
    found = []
    for role in roles:
        try:
            model = flow.model_for(role)
        except (Blocked, KeyError):
            continue
        found.append({"role": role, "provider": model["provider"], "model": model["model"],
                      "effort": effort_of(model)})
    return found


def calls_text(calls):
    """One line per model call, in columns: the stage, who runs it on which model, and what it is for."""
    table = [(call["stage"], call["role"], f"{call['provider']}/{call['model']} · {effort_text(call.get('effort'))}",
              call["purpose"]) for call in calls]
    widths = [max(len(row[column]) for row in table) for column in range(3)] if table else []
    return ["  ".join([*(row[column].ljust(widths[column]) for column in range(3)), row[3]]) for row in table]


def live_flags(flow, provider=None):
    """The one-command flags a live command would need here: the consents ./factory setup has not saved.

    With `provider`, the command itself names the provider for the remaining stages (--provider), which
    for Claude is also its authorization. A provider remembered for the task is not: it never takes the
    place of a consent that was not given or was taken back.
    """
    flags = []
    if not flow.cfg["factory"].get("subscription_confirmed", False):
        flags.append("--subscription-only")
    if provider:
        return flags
    stage = effective_stage(flow.data)
    roles = ["developer", "test_writer", "code_reviewer"]
    if flow.planned():
        roles += ["planner", "orchestrator", "architect", "tester"]
    if flow.security_review():
        roles.append("security_reviewer")
    if stage in {"BACKLOG", "REFINING"}:
        roles = ["refiner"]
    if (not flow.cfg["factory"].get("claude_authorized", False)
            and any(item["provider"] == "claude" for item in models(flow, roles))):
        flags.append("--authorize-claude")
    return flags


SETUP = "./factory setup"
LIVE = {"refine", "plan", "review-plan", "run", "resume"}


AUTOMATIC = {"run", "resume"}  # the task commands that take --auto and --max-calls


def command(flow, verb, *extra, live=False):
    """A command for this task. live: it calls a model, so in an automatic run, run and resume go on automatically.

    Consents are never added as flags: ./factory setup saves them once (next_step puts it first when needed).
    Other commands, refine included, have no --auto: a person decides on them.
    """
    more = getattr(flow, "auto_flags", None) if live and verb in AUTOMATIC else None
    return " ".join(["./factory", verb, flow.task["id"], *extra, *(more() if more else [])])


def stopped_reason(data, attention=None):
    if attention:
        return DRIFT if is_drift(data, attention) else attention
    if data.get("stale"):
        return DRIFT
    if data["stage"] in INTERRUPTED and data["events"]:
        note = next((e["note"] for e in reversed(data["events"])
                     if e["to"] == data["stage"] and e["from"] != e["to"]), data["events"][-1]["note"])
        return note
    return None


def next_step(flow, attention=None):
    """What the owner does next: one sentence and the exact commands, most useful first.

    A command that calls a model comes after ./factory setup while this project lacks a consent it needs.
    """
    step = following(flow, attention)
    if live_flags(flow) and any(item.split()[1] in LIVE for item in step["commands"]):
        step = {"text": step["text"] + " First give this project your consent: ./factory setup.",
                "commands": [SETUP, *step["commands"]]}
    return step


def following(flow, attention):
    data = flow.data
    stage = data["stage"]
    if is_drift(data, attention):
        return {"text": "See what changed and approve the new baseline. No model is called.",
                "commands": [command(flow, "approve", "--baseline")]}
    if attention:
        return {"text": "Resolve this, then look at the task again.", "commands": [command(flow, "status")]}
    if stage in INTERRUPTED:
        # The saved runs are ordered by directory name, so the blocking event says what stopped the task.
        if stage == "BLOCKED" and (stopped_reason(data) or "").endswith(": quota"):
            spent = max((run for run in data.get("runs", []) if run.get("failure_kind") == "quota"),
                        key=lambda run: run.get("finished_at", ""), default={})
            others = [name for name in sorted(flow.cfg["providers"]) if name != spent.get("provider")]
            return {"text": "The provider ran out of quota. Continue on another signed-in provider.",
                    "commands": [command(flow, "resume", "--provider", name, live=True) for name in others]}
        text = ("Continue from the saved checkpoint." if stage in {"PAUSED", "CANCELLED"}
                else "Fix what stopped it, then continue from the saved checkpoint.")
        return {"text": text, "commands": [command(flow, "resume", live=True)]}
    if stage == "BACKLOG":
        return {"text": "Refine the request against the repository (one model call).",
                "commands": [command(flow, "refine", live=True)]}
    if stage == "REFINED":
        if data.get("refinement", {}).get("outcome", "ready") != "ready":
            return {"text": "Read the outcome and its open questions, then decide whether to refine again.",
                    "commands": [command(flow, "show"), command(flow, "refine", live=True)]}
        if "baseline" not in data["approvals"]:
            return {"text": "Read the specification, then approve its scope.",
                    "commands": [command(flow, "show"), command(flow, "approve")]}
        return {"text": ("Plan the change and have the plan reviewed." if flow.planned() else
                         "Write the tests and the change, verify them and have the result reviewed."),
                "commands": [command(flow, "run", live=True)]}
    if stage == "PLAN_APPROVAL_REQUIRED":
        return {"text": "Read the reviewed plan, then approve it.",
                "commands": [command(flow, "show", "--plan"), command(flow, "approve")]}
    if stage == "FINAL_APPROVAL_REQUIRED":
        return {"text": "Look at the verified candidate, then approve it.",
                "commands": [command(flow, "diff"), command(flow, "approve")]}
    if stage == "COMPLETED":
        path = (flow.state.directory / "candidate.diff").relative_to(flow.root).as_posix()
        try:
            made = commit.recorded(flow.root, flow.candidate_hash())
        except (FactoryError, KeyError, OSError, subprocess.SubprocessError):
            made = None  # status never fails on Git: it then names the command, which checks again
        if made:
            return {"text": f"Committed as {made[0][:10]}" + (f", in {', '.join(made[1])}" if made[1] else "")
                            + ". Nothing is merged or pushed for you.", "commands": [command(flow, "diff")]}
        return {"text": "Commit the candidate on a branch of its own, or apply it yourself. Nothing is merged "
                        "or pushed for you.",
                "commands": [command(flow, "diff"), command(flow, "commit"), f"git apply --check {path}"]}
    return {"text": "Continue the pipeline from here.", "commands": [command(flow, "resume", live=True)]}


def pending_approval(data, attention=None):
    if is_drift(data, attention):
        return "new baseline"
    stage = data["stage"]
    if stage == "PLAN_APPROVAL_REQUIRED":
        return "plan"
    if stage == "FINAL_APPROVAL_REQUIRED":
        return "final"
    if ("baseline" not in data["approvals"] and stage == "REFINED"
            and data.get("refinement", {}).get("outcome", "ready") == "ready"):
        return "scope"
    return None


def status(flow, attention=None):
    """Everything the status view says, as data. The text view and --json both come from this."""
    data = flow.data
    done, current, left = progress(data, flow.planned())
    calls = {}
    for run in data.get("runs", []):
        calls[run["stage"]] = calls.get(run["stage"], 0) + 1
    reused = data.get("reused", [])
    pipeline = flow.cfg["pipelines"][flow.pipeline]
    stage = effective_stage(data)
    approval = pending_approval(data, attention)
    timing = read_timing(data, approval)
    following = ({"text": "Factory is working. Refresh this view to follow the running task.",
                  "commands": [command(flow, "status")]}
                 if timing["activity"] == "working" and not attention else next_step(flow, attention))
    return {
        "id": flow.task["id"],
        "title": task_title(flow.root, flow.task, data),
        "kind": flow.task.get("kind"),
        "priority": flow.task.get("priority"),
        "stage": data["stage"],
        "resume_stage": data.get("resume_stage") if data["stage"] in INTERRUPTED else None,
        "status": headline(data, attention, flow.planned()),
        "pipeline": flow.pipeline,
        "review_independence": pipeline.get("independence", "provider"),
        "models": [] if data["stage"] == "COMPLETED" else models(flow, roles_for(flow, stage)),
        "scope": ({key: data["refinement"][key] for key in
                   ("outcome", "risk", "verification", "test_files", "implementation_files")}
                  if "refinement" in data else None),
        "done": done, "now": current, "left": left,
        "timing": timing,
        "model_calls": {"total": len(data.get("runs", [])), "by_stage": calls,
                        "this_run": len(getattr(flow, "session", [])), "approved": data.get("model_calls"),
                        "reused_results": sum(not item.startswith("check:") for item in reused),
                        "reused_checks": sum(item.startswith("check:") for item in reused)},
        "stopped": stopped_reason(data, attention),
        "approvals": {APPROVAL_NAMES.get(kind, kind): item.get("at") for kind, item in data["approvals"].items()},
        "needs_approval": approval or timing["approval"],
        "next": following,
    }


def technical(flow):
    """Identities and paths for --verbose and --json: the detail the normal view leaves out."""
    data, baseline = flow.data, flow.data.get("baseline", {})
    durations = {}
    for run in data.get("runs", []):
        durations[run["stage"]] = round(durations.get(run["stage"], 0) + (run.get("seconds") or 0), 1)
    for gate in data.get("gates", []):
        durations[gate["gate"]] = round(durations.get(gate["gate"], 0) + (gate.get("seconds") or 0), 1)
    return {
        "commit": baseline.get("commit"), "source_fingerprint": baseline.get("fingerprint"),
        "untracked_inputs": baseline.get("untracked", []),
        "task_hash": data.get("task_hash"), "policy_hash": data.get("policy_hash"),
        "plan_hash": data.get("plan", {}).get("sha256"),
        "specification": flow.spec_path.relative_to(flow.root).as_posix(),
        "evidence_directory": flow.state.directory.relative_to(flow.root).as_posix(),
        "seconds_by_stage": durations,
    }


def rows(pairs, minimum=0):
    """Label and value lines with the values aligned; continuation values go under the first."""
    width = max(minimum, *(len(label) for label, _ in pairs))
    lines = []
    for label, value in pairs:
        first, *rest = value if isinstance(value, list) else [value]
        lines.append(f"  {label.ljust(width)}  {first}")
        lines += [f"  {' ' * width}  {item}" for item in rest]
    return lines


def duration(seconds):
    hours, rest = divmod(round(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02}m {seconds:02}s"
    return f"{minutes}m {seconds:02}s" if minutes else f"{seconds}s"


def timing_rows(timing):
    activity = timing["activity"]
    if activity == "waiting_for_approval":
        activity = f"Waiting for approval · {timing['approval']}"
        if timing["approval_wait_seconds"] is not None:
            activity += f" · {duration(timing['approval_wait_seconds'])} waiting"
    elif activity == "idle":
        activity = "Idle at the saved checkpoint"
    else:
        activity = activity.capitalize()
    active = timing["active_seconds"]
    recorded = "active time not recorded" if active is None else f"{duration(active)} active"
    models = f"{duration(timing['model_seconds'])} in recorded model calls (sum across roles)"
    return [("Activity", activity), ("Time", f"{recorded} · {models}")]


def status_text(info, detail=None, *, full=False):
    """The status block. `full` adds the approved scope, `detail` the identities behind --verbose."""
    pairs = [("Status", info["status"]), *timing_rows(info["timing"])]
    facts = [info["pipeline"],
             *(value for value in (info["kind"], info["priority"]) if value),
             "reviews by separate providers" if info["review_independence"] == "provider"
             else "reviews in separate sessions"]
    pairs.append(("Pipeline", " · ".join(facts)))
    if full and info["scope"]:
        scope = info["scope"]
        pairs.append(("Scope", [f"tests: {', '.join(scope['test_files']) or 'none'}",
                                f"implementation: {', '.join(scope['implementation_files']) or 'none'}",
                                f"risk {scope['risk']} · verification {scope['verification']}"]))
    if info["models"]:
        pairs.append(("Next model", [f"{m['role']}: {m['provider']} / {m['model']} · {effort_text(m.get('effort'))}"
                                     for m in info["models"]]))
    if info["now"] is None:
        pairs.append(("Done", f"all {len(info['done'])} steps"))
    else:
        if info["done"]:
            pairs.append(("Done", ", ".join(info["done"])))
        pairs.append(("Now", info["now"]))
        if info["left"]:
            pairs.append(("Left", ", ".join(info["left"])))
    usage = info["model_calls"]
    if usage["total"] or usage["reused_results"] or usage["reused_checks"]:
        split = ", ".join(f"{stage} {count}" for stage, count in usage["by_stage"].items())
        text = f"{usage['total']} call{'s' * (usage['total'] != 1)} so far" + (f" ({split})" if split else "")
        if usage.get("this_run"):
            earlier = usage["total"] - usage["this_run"]
            text += f" · {usage['this_run']} in this run" + (f", {earlier} earlier" if earlier > 0 else "")
        if (usage.get("approved") or {}).get("extra"):
            approved = usage["approved"]
            text += (f" · {approved['extra']} beyond the {sum(approved['planned'].values()) - approved['extra']} "
                     "approved with the scope, each with your yes")
        if usage["reused_results"]:
            text += f" · {usage['reused_results']} avoided by reusing saved results"
        if usage["reused_checks"]:
            text += f" · {usage['reused_checks']} build check{'s' * (usage['reused_checks'] != 1)} reused"
        pairs.append(("Model use", text))
    if info["approvals"]:
        pairs.append(("Approved", ", ".join(f"{kind} {when(at)}" for kind, at in info["approvals"].items())))
    if info["stopped"]:
        pairs.append(("Stopped", info["stopped"]))
    if info["needs_approval"]:
        pairs.append(("Approve", f"the {info['needs_approval']}"
                      + ("" if info["needs_approval"] == "new baseline" else " is waiting for you")))
    pairs.append(("Next", [info["next"]["text"], *info["next"]["commands"]]))
    if detail:
        pairs.append(("Stage", info["stage"] + (f" (resumes {info['resume_stage']})" if info["resume_stage"] else "")))
        pairs.append(("Source", f"{detail['commit'] or 'pending'} / {detail['source_fingerprint'] or 'pending'}"))
        pairs.append(("Plan", detail["plan_hash"] or "pending"))
        pairs.append(("Spec file", detail["specification"]))
        pairs.append(("Evidence", detail["evidence_directory"]))
        if detail["untracked_inputs"]:
            pairs.append(("Untracked", detail["untracked_inputs"]))
        if detail["seconds_by_stage"]:
            pairs.append(("Seconds", ", ".join(f"{k} {v}" for k, v in detail["seconds_by_stage"].items())))
    title = f"{info['id']} · {info['title']}" if info["title"] else info["id"]
    return "\n".join([title, *rows(pairs, 10)])  # one width for every task, so a list of them lines up


def task_list(root, cfg, local):
    """One entry per known task, from the task registrations and the saved state. No Git, no model."""
    entries = []
    for key, task in cfg["tasks"].items():
        data = State(local / task["id"], task).data
        planned = has_plan(cfg, data)
        entries.append({"id": task["id"], "status": headline(data, planned=planned), "stage": data["stage"],
                        "now": current_step(data, planned), "priority": task.get("priority"),
                        "kind": task.get("kind"), "title": task_title(root, task, data)})
    return sorted(entries, key=lambda e: (e["stage"] == "COMPLETED", e["priority"] or "P9", e["id"]))


def list_text(entries):
    if not entries:
        return 'No tasks yet. Add one: ./factory new "What you want"'
    table = [("ID", "STATUS", "PRI", "KIND", "TITLE")]
    table += [(e["id"], e["status"], e["priority"] or "-", e["kind"] or "-", e["title"]) for e in entries]
    widths = [max(len(row[i]) for row in table) for i in range(4)]
    return "\n".join("  ".join([*(cell.ljust(widths[i]) for i, cell in enumerate(row[:4])), row[4]]).rstrip()
                     for row in table)


def changes(diff_text):
    """Files and line counts of a unified diff, read from its hunk headers: language-agnostic and exact."""
    files, current, old_left, new_left, previous = [], None, 0, 0, ""
    for line in diff_text.splitlines():
        if old_left or new_left:
            if line.startswith("\\"):
                continue
            if line.startswith("+"):
                current["added"] += 1
                new_left -= 1
            elif line.startswith("-"):
                current["removed"] += 1
                old_left -= 1
            else:
                old_left, new_left = old_left - 1, new_left - 1
        elif line.startswith("+++ ") and previous.startswith("--- "):
            new = previous[4:] == "/dev/null"
            name = (line[4:] if line[4:] != "/dev/null" else previous[4:]).split("\t")[0]
            current = {"path": re.sub(r"^[ab]/", "", name), "added": 0, "removed": 0, "new": new}
            files.append(current)
        elif current and (match := re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)):
            old_left = int(match.group(1) or 1)
            new_left = int(match.group(2) or 1)
        previous = line
    return files


def changes_text(files):
    if not files:
        return ["no file changes"]
    total = f"{len(files)} file{'s' * (len(files) != 1)}, +{sum(f['added'] for f in files)} -{sum(f['removed'] for f in files)}"
    width = max(len(f["path"]) for f in files)
    return [total, *(f"{f['path'].ljust(width)}  +{f['added']} -{f['removed']}" + ("  (new file)" if f["new"] else "")
                     for f in files)]


def candidate(flow):
    """The candidate diff and whether it is the verified one. None when nothing has been proposed yet."""
    data = flow.data
    if "exported_diff" in data and data.get("verified_candidate") == flow.candidate_hash():
        return {"verified": True, "diff": flow.read_artifact(data["exported_diff"])}
    if data.get("edits"):
        return {"verified": False, "diff": flow.diff_text()}
    return None


def source_changes(before, after):
    """What differs between two source manifests, as (letter, path) in path order."""
    result = []
    for name in sorted(set(before) | set(after)):
        if name not in before:
            result.append(("A", name))
        elif name not in after or after[name]["kind"] == "M":
            if before[name]["kind"] != "M":
                result.append(("D", name))
        elif before[name] != after[name]:
            result.append(("M", name))
    return result


def latest_gates(data, candidate_hash):
    latest = {}
    for gate in data.get("gates", []):
        if gate.get("candidate") == candidate_hash:
            latest[gate["gate"]] = gate
    return latest


def outcome(gate):
    """passed, failed, or not run for a check that never started and says why."""
    return "passed" if gate["passed"] else "not run" if gate.get("reason") else "failed"


def gate_lines(gates):
    """One line per build check, with the per-file whitespace checks counted as one."""
    lines, whitespace = [], []
    for gate in gates:
        if gate["gate"].startswith("DIFF-"):
            whitespace.append(gate["passed"])
            continue
        tests = f" ({gate['tests']} tests)" if type(gate.get("tests")) is int else ""
        lines.append(f"{gate['gate']} {outcome(gate)}{tests}")
    if whitespace:
        lines.insert(0, f"whitespace {'passed' if all(whitespace) else 'failed'} ({len(whitespace)} files)")
    return lines


def approval_summary(flow, kind, binding, *, verbose=False, calls=None):
    """What the owner is about to approve, in words, built from the binding that will be stored.

    calls: the model calls a scope approval also says yes to, as the caller will count them.
    Returns None when the summary cannot be made to match the binding; the caller then declines.
    """
    data, task = flow.data, flow.task
    name = f"{task['id']} · {task_title(flow.root, task, data)}".rstrip(" ·")
    show = command(flow, "show")
    if kind == "new source baseline":
        current = identity(flow.root, flow.cfg)
        if current["fingerprint"] != binding["source_fingerprint"] or current["commit"] != binding["baseline_commit"]:
            return None
        old = data.get("baseline", {})
        reasons = []
        if binding["policy_hash"] != data.get("policy_hash"):
            reasons.append("Factory rules changed: a controller module that enforces approvals, a policy or "
                           "instruction file, or the gate and scope configuration.")
        if binding["task_hash"] != data.get("task_hash"):
            reasons.append("The specification changed.")
        if binding["baseline_commit"] != old.get("commit"):
            reasons.append(f"Git moved from commit {str(old.get('commit'))[:10]} to {binding['baseline_commit'][:10]}.")
        differing = source_changes(old.get("manifest", {}), current["manifest"])
        if differing:
            reasons.append(f"Source files in scope changed ({len(differing)}):")
            reasons += [f"  {letter} {path}" for letter, path in differing[:20]]
            if len(differing) > 20:
                reasons.append(f"  and {len(differing) - 20} more")
        if not reasons:
            reasons.append("The saved state no longer matched its recorded evidence.")
        kept = ["The refined specification and its scope, so no new refine call.",
                "Saved agent results are reused where their inputs are unchanged."]
        pairs = [("Why", ["An approval is tied to the exact source, specification and factory rules it was given for.",
                          *reasons]),
                 ("You approve", [f"The working tree as it is now as the new starting point: commit "
                                  f"{binding['baseline_commit'][:10]}, {len(current['manifest'])} files in scope.",
                                  f"Specification: {show}"]),
                 ("Kept", kept),
                 ("Reset", "Earlier scope, plan and final approvals, plan reviews and candidate edits of this task."),
                 ("Then", "Planning starts from this baseline.")]
        heading = "New baseline approval"
    elif kind == "baseline":
        scope = binding.get("scope")
        pairs = [("Why", "Nothing is planned or written before you accept what the task is and which files it may touch.")]
        subject = [f"Specification: {flow.spec_path.relative_to(flow.root).as_posix()}  (read it: {show})"]
        if scope:
            subject += [f"Test files: {', '.join(scope['test_files']) or 'none'}",
                        f"Implementation files: {', '.join(scope['implementation_files'])}",
                        "Verification: " + ("new tests must fail before the fix (RED), then everything passes (GREEN)"
                                            if scope["verification"] == "red" else "the full build passes (GREEN)"),
                        f"Risk {binding['risk']} · pipeline {binding['pipeline']} · "
                        + ("reviews by separate providers" if binding["review_independence"] == "provider"
                           else "reviews in separate sessions, not separate providers")]
        title = data.get("refinement", {}).get("title")
        if title:
            subject.append(f"Commit title: {title}")
        subject.append(f"Source: commit {binding['baseline_commit'][:10]} plus the working tree as it is now "
                       f"({len(data['baseline']['manifest'])} files in scope)")
        after = (["The plan is drafted and reviewed independently.",
                  "You approve the plan before any code is written."] if flow.planned() else
                 [f"Pipeline {binding.get('pipeline', flow.pipeline)} has no plan stage: tests and the change are "
                  "written from this specification,",
                  "verified by the same build checks and reviewed independently.",
                  "This is the only approval before you approve the verified result."])
        pairs += [("You approve", subject), ("Kept", "No earlier approval is affected."), ("Then", after)]
        heading = "Scope approval"
    elif kind == "plan":
        plan = flow.read_artifact(data["plan"])
        reviews = data["reviews"].get(data.get("plan_review_round", "rereview"), {})
        verdicts = [f"{role} {reviews[role]['verdict']}" for role in sorted(binding["re_reviews"])]
        pairs = [("Why", ["Tests and code are written only from a plan you have accepted.",
                          "The independent reviews approved exactly this plan."]),
                 ("You approve", [f"The plan, {len(plan.splitlines())} lines  (read it: {command(flow, 'show', '--plan')})",
                                  "Reviews: " + " · ".join(verdicts)]),
                 ("Kept", f"Your scope approval of {when(data['approvals']['baseline']['at'])}."),
                 ("Then", ["Tests, RED check, implementation, GREEN check and final review run.",
                           "You approve the result before the task completes."])]
        heading = "Plan approval"
    else:
        diff = flow.read_artifact(data["exported_diff"])
        if data["exported_diff"]["sha256"] != binding["exported_diff"]:
            return None
        checks = gate_lines(latest_gates(data, binding["diff_hash"]).values())
        # RED ran on the tests alone, before the fix existed, so it belongs to an earlier candidate.
        if any("RED" in gate["gate"] and gate["passed"] for gate in data.get("gates", [])):
            checks.insert(0, "new tests failed before the fix (RED)")
        review = data["final_review"]["verdict"]
        path = (flow.state.directory / data["exported_diff"]["path"]).relative_to(flow.root).as_posix()
        pairs = [("Why", ["The candidate passed the build checks and an independent review.",
                          "Approving completes the task. It does not apply anything to your working tree."]),
                 ("You approve", ["The verified candidate: " + changes_text(changes(diff))[0],
                                  *("  " + line for line in changes_text(changes(diff))[1:]),
                                  "Checks:", *("  " + line for line in checks or ["see the report"]),
                                  f"Final review: {review}" + (" · security review APPROVED"
                                                               if "security_review" in binding else ""),
                                  f"See the diff: {command(flow, 'diff')}  (in your diff viewer: add --open)"]),
                 ("Kept", "Your scope and plan approvals." if flow.planned() else "Your scope approval."),
                 ("Then", f"The task is completed. Apply {path} yourself when you want it.")]
        heading = "Final approval"
    if calls is not None and kind in {"baseline", "new source baseline"}:
        count = f"{len(calls)} model call{'s' * (len(calls) != 1)}"
        pairs.insert(-1, ("Model calls", [f"Approving also says yes to these {count}, on your subscriptions:"
                                           if calls else "None are planned.",
                                           *("  " + line for line in calls_text(calls)),
                                           "The build checks, Git, reports and cleanup call no model. Any model call beyond "
                                           "these asks you first."]))
    lines = [f"{heading} · {name}", *rows(pairs)]
    if verbose:
        lines += ["", "Exact identity stored with the approval:", json.dumps(binding, indent=2)]
    return "\n".join(lines)


def approved_text(flow, kind):
    """The confirmation printed after an approval was stored."""
    record = flow.data["approvals"].get("baseline" if kind in {"baseline", "new source baseline"} else kind)
    label = {"baseline": "scope", "new source baseline": "new baseline", "plan": "plan",
             "final": "final candidate"}[kind]
    kept = [name for key, name in (("baseline", "scope"), ("plan", "plan"))
            if key in flow.data["approvals"] and name != label and kind != "new source baseline"]
    return (f"Approved: {label} for {flow.task['id']} at {when(record['at'])}."
            + (f" Still valid: {' and '.join(kept)} approval." if kept else ""))


def measurements(flow, info):
    """The task's measurements for comparing Factory versions, from the same state as the report."""
    return benchmark(flow.data, info["timing"], candidate(flow), flow.cfg["file_rules"], changes)


def report_markdown(flow, info, *, verbose=False):
    data = flow.data
    lines = [f"# {info['id']} · {info['title']}".rstrip(" ·"), "",
             f"- **Status:** {info['status']}",
             *(f"- **{label}:** {value}" for label, value in timing_rows(info["timing"])),
             f"- **Pipeline:** {info['pipeline']} ({info['review_independence']} review independence)"]
    if info["stopped"]:
        lines.append(f"- **Stopped:** {info['stopped']}")
    lines.append(f"- **Next:** {info['next']['text']}")
    lines += [f"  - `{item}`" for item in info["next"]["commands"]]
    lines += ["", "## Progress", ""]
    if info["now"] is None:
        lines.append(f"All {len(info['done'])} steps are done.")
    else:
        lines += [f"- Done: {', '.join(info['done']) or 'nothing yet'}", f"- Now: {info['now']}",
                  f"- Left: {', '.join(info['left']) or 'nothing'}"]
    found = candidate(flow)
    if found:
        lines += ["", "## Candidate changes" + ("" if found["verified"] else " (not verified yet)"), "",
                  "| File | Added | Removed |", "| --- | ---: | ---: |"]
        lines += [f"| `{f['path']}` | {f['added']} | {f['removed']} |" for f in changes(found["diff"])]
        lines += ["", f"See them: `{command(flow, 'diff')}`"]
    usage = info["model_calls"]
    lines += ["", "## Model calls", "",
              f"{usage['total']} made, {usage['reused_results']} avoided by reusing saved results.", ""]
    if data.get("runs"):
        lines += ["| Stage | Role | Provider / model | Seconds | Result |", "| --- | --- | --- | ---: | --- |"]
        lines += [f"| {r['stage']} | {r['role']} | {r['provider']} / {r.get('model') or r['requested_model']} | "
                  f"{r.get('seconds') or 0:.0f} | {r.get('failure_kind') or r.get('failure') or r.get('verdict', '')} |"
                  for r in data["runs"]]
    lines += ["", "## Measurements", "", *benchmark_lines(measurements(flow, info))]
    lines += ["", "## Build checks", ""]
    if data.get("gates"):
        lines += ["| Check | Result | Tests | Evidence |", "| --- | --- | ---: | --- |"]
        lines += [f"| {g['gate']} | {outcome(g)} | "
                  f"{g['tests'] if type(g.get('tests')) is int else ''} | {g.get('evidence', '')} |"
                  for g in data["gates"]]
    else:
        lines.append("None run yet.")
    lines += ["", "## Approvals", ""]
    if data["approvals"]:
        lines += [f"- {APPROVAL_NAMES.get(kind, kind)} · {when(item['at'])} · {item.get('actor', '')}"
                  for kind, item in data["approvals"].items()]
    else:
        lines.append("None yet.")
    lines += ["", "## History", ""]
    lines += [f"- {when(e['at'])} · {e['to']} · {e['note']}" for e in data["events"]]
    if verbose:
        lines += ["", "## Technical details", "", "```json",
                  json.dumps({**technical(flow), "approvals": {k: v["binding"] for k, v in data["approvals"].items()}},
                             indent=2), "```"]
    return "\n".join(lines) + "\n"
