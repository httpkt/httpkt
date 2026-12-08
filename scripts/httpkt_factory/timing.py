"""Measure active pipeline time once, even when several workers run in parallel."""

from contextlib import contextmanager
from datetime import datetime
import os
from time import monotonic, time as wall_time


def elapsed(started, finished):
    return max(0.0, finished - started)


class TaskTimer:
    def __init__(self, state):
        self.state = state

    def _start(self, timing):
        timing["active"] = {"since": monotonic(), "pid": os.getpid()}
        self.state.save()

    def _stop(self, timing):
        active = timing.pop("active", None)
        if active:
            timing["active_seconds"] += elapsed(active["since"], monotonic())

    def _timing(self):
        # Waits are counted from the start of a new timing only: an older timing keeps an unknown total.
        return self.state.data.setdefault("timing", {"active_seconds": 0.0, "extra_call_wait_seconds": 0.0})

    @contextmanager
    def work(self):
        timing = self._timing()
        timing.pop("extra_calls_since", None)
        try:
            self._start(timing)
            yield
        finally:
            self._stop(timing)
            self.state.save()

    def confirm_extra_calls(self, confirm):
        timing = self._timing()
        working = "active" in timing
        self._stop(timing)
        timing["extra_calls_since"] = asked = wall_time()
        self.state.save()
        approved = confirm()
        if "extra_call_wait_seconds" in timing:
            timing["extra_call_wait_seconds"] += elapsed(asked, wall_time())
        if approved:
            timing.pop("extra_calls_since")
            if working:
                self._start(timing)
            else:
                self.state.save()
        return approved


def owner_running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def read_timing(data, approval):
    stage = data["stage"]
    timing = data.get("timing", {})
    active = timing.get("active")
    working = bool(active and owner_running(active["pid"]))
    active_seconds = timing.get("active_seconds")
    if working:
        active_seconds += elapsed(active["since"], monotonic())

    waiting_since = None
    if not working and stage not in {"CANCELLED", "COMPLETED"}:
        if approval:
            # Stage transitions are already saved even when the command exits at an approval.
            event = next((event for event in reversed(data["events"]) if event["to"] == stage), None)
            if event:
                waiting_since = datetime.fromisoformat(event["at"]).timestamp()
        elif "extra_calls_since" in timing:
            approval = "extra model calls"
            waiting_since = timing["extra_calls_since"]

    if working:
        activity = "working"
    elif approval:
        activity = "waiting_for_approval"
    elif stage in {"PAUSED", "CANCELLED", "FAILED", "BLOCKED", "COMPLETED"}:
        activity = stage.lower()
    else:
        activity = "idle"

    return {
        "activity": activity,
        "approval": approval if activity == "waiting_for_approval" else None,
        "approval_wait_seconds": round(elapsed(waiting_since, wall_time()), 1) if waiting_since is not None else None,
        "active_seconds": round(active_seconds, 1) if active_seconds is not None else None,
        "model_seconds": round(sum(run.get("seconds") or 0 for run in data.get("runs", [])), 1),
    }
