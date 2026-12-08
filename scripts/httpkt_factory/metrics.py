"""Measurements of one task for comparing Factory versions: time, model calls, tokens and changed files.

Read-only and computed from saved state alone. A value that was never recorded is None, never an estimate:
active time is not rebuilt from timestamps or from the sum of model calls. Outside the policy hash.
"""
from functools import cache
import hashlib
from pathlib import Path

CONTROLLER = Path(__file__).resolve().parent

# Usage field names per meaning, as the providers report them. Thinking is part of the output for every
# provider here, so it is shown as a share of the output and never added to it. Cache reads count tokens
# served from cache per call, so the same tokens are counted again by each call that reads them.
TOKEN_FIELDS = {
    "input": (("input_tokens",),),
    "output": (("output_tokens",),),
    "thinking": (("thinking_tokens",), ("output_tokens_details", "thinking_tokens"), ("reasoning_output_tokens",)),
    "cache_read": (("cache_read_input_tokens",), ("cache_read_tokens",), ("cached_input_tokens",)),
    "cache_write": (("cache_creation_input_tokens",),),
}
FILE_KINDS = ("production", "test", "documentation", "other")


@cache
def engine_identity():
    """A short digest of the controller code that runs this process, recorded with each model call."""
    digest = hashlib.sha256()
    for path in [*sorted(CONTROLLER.glob("*.py")), CONTROLLER.parent / "factory.py"]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:12]


def token_value(usage, path):
    value = usage
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value if type(value) is int else None


def tokens(runs):
    result = {}
    for record in runs:
        item = result.setdefault(record.get("provider") or "unknown",
                                 {"calls": 0, "calls_with_usage": 0, **{name: None for name in TOKEN_FIELDS}})
        item["calls"] += 1
        usage, reported = record.get("usage") or {}, False
        for name, paths in TOKEN_FIELDS.items():
            value = next((found for path in paths if (found := token_value(usage, path)) is not None), None)
            if value is not None:
                item[name] = (item[name] or 0) + value
                reported = True
        item["calls_with_usage"] += reported
    return dict(sorted(result.items()))


def file_kind(path):
    """The same split as the scope rules: src/main is production, src/test is tests, Markdown is documentation."""
    if "/src/test/" in path:
        return "test"
    if "/src/main/" in path:
        return "production"
    return "documentation" if path.endswith(".md") else "other"


def files(found, changes):
    """Unique files of the final candidate diff, not the planned scope or the edits of earlier attempts."""
    if not found:
        return None
    paths = {kind: [] for kind in FILE_KINDS}
    for name in dict.fromkeys(item["path"] for item in changes(found["diff"])):
        paths[file_kind(name)].append(name)
    return {"verified": found["verified"], **{kind: len(paths[kind]) for kind in FILE_KINDS},
            "paths": {kind: sorted(names) for kind, names in paths.items()}}


def benchmark(data, timing, found, changes=None):
    """The measurements of one task as plain data, for report --json and the report's text.

    timing: the status view's reading of the task's clock. found: the candidate diff, or None.
    """
    if changes is None:
        from .views import changes
    runs = data.get("runs", [])
    steps = {}
    for record in runs:
        step = steps.setdefault((record["stage"], record["role"]),
                                {"stage": record["stage"], "role": record["role"], "calls": 0, "failed": 0,
                                 "seconds": 0.0})
        step["calls"] += 1
        step["failed"] += "failure" in record
        step["seconds"] = round(step["seconds"] + (record.get("seconds") or 0), 3)
    reused = data.get("reused", [])
    engines = sorted({record["engine"] for record in runs if record.get("engine")})
    return {
        "task": data["task_id"],
        "pipeline": data.get("pipeline"),
        "code": {"task_base": data.get("baseline", {}).get("commit"), "policy": data.get("policy_hash"),
                 "engine": engines or None,
                 "runs_with_engine": sum(bool(record.get("engine")) for record in runs)},
        "time": {"active_seconds": timing.get("active_seconds"),
                 "model_seconds": round(sum(record.get("seconds") or 0 for record in runs), 3),
                 "approval_wait_seconds": timing.get("approval_wait_seconds"),
                 "extra_call_wait_seconds": data.get("timing", {}).get("extra_call_wait_seconds")},
        "calls": {"total": len(runs), "failed": sum("failure" in record for record in runs),
                  "reused_results": sum(not item.startswith("check:") for item in reused),
                  "reused_checks": sum(item.startswith("check:") for item in reused),
                  "corrections": data.get("corrections", 0), "test_corrections": data.get("red_corrections", 0),
                  "steps": list(steps.values())},
        "tokens": tokens(runs),
        "files": files(found, changes),
    }


def seconds_text(value):
    return "not measured" if value is None else f"{value:.1f} s"


def count_text(value):
    return "not measured" if value is None else f"{value:,}".replace(",", " ")


def benchmark_lines(result):
    """The measurements as Markdown lines for the report: the same values, with unknowns said in words."""
    code, time, calls = result["code"], result["time"], result["calls"]
    lines = [f"- Task base: {code['task_base'] or 'not measured'} · pipeline {result['pipeline']}",
             "- Engine: " + (", ".join(code["engine"]) + f" ({code['runs_with_engine']} of {calls['total']} calls)"
                             if code["engine"] else "not measured"),
             f"- Policy: {code['policy'][:12] if code['policy'] else 'not measured'}",
             f"- Active time: {seconds_text(time['active_seconds'])} · model time {seconds_text(time['model_seconds'])} "
             "(sum across calls)",
             f"- Waiting for approval now: {seconds_text(time['approval_wait_seconds'])} · extra-call questions in "
             f"total: {seconds_text(time['extra_call_wait_seconds'])} · scope, plan and final approvals in total: "
             "not measured",
             f"- Model calls: {calls['total']}, {calls['failed']} failed · {calls['reused_results']} saved results "
             f"and {calls['reused_checks']} build checks reused, not counted · corrections {calls['corrections']}, "
             f"test corrections {calls['test_corrections']}"]
    if calls["steps"]:
        lines += ["", "| Stage | Role | Calls | Failed | Seconds |", "| --- | --- | ---: | ---: | ---: |"]
        lines += [f"| {s['stage']} | {s['role']} | {s['calls']} | {s['failed']} | {s['seconds']:.1f} |"
                  for s in calls["steps"]]
    if result["tokens"]:
        lines += ["", "| Provider | Calls with usage | Input | Output | of which thinking | Cache read | Cache write |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
        lines += [f"| {name} | {item['calls_with_usage']} of {item['calls']} | "
                  + " | ".join(count_text(item[key]) for key in TOKEN_FIELDS) + " |"
                  for name, item in result["tokens"].items()]
        lines.append("Cache reads are counted per call, not as unique tokens.")
    found = result["files"]
    lines.append("")
    lines.append("- Changed files: not measured, no candidate yet" if found is None else
                 f"- Changed files{'' if found['verified'] else ' (not verified yet)'}: "
                 + ", ".join(f"{found[kind]} {kind}" for kind in FILE_KINDS))
    return lines
