from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from copy import deepcopy
import difflib
import json
import re
import shutil
import tempfile
import threading
import time

from .core import (Blocked, FactoryError, INTERRUPTED, STAGE_ROLES, assigned_role, cross_provider, atomic_write, identity, json_sha, now, profile,
                   project_document, read_manifest, require, safe_path, sha, snapshot, tree_signature, write_json)
from . import prompts
from .display import effort_text
from .metrics import engine_identity
from .intake import (MAX_EDIT_CHARS, MAX_EDIT_HUNKS, MAX_NEW_FILE_CHARS, REFINEMENT, apply_edit_contract, discovery,
                     planned_instead, risk_source, validate_edit_changes, validate_refinement)
from .providers import ProcessFailure, SCHEMA, effort_of, failure_kind, redact
from .core import build_output
from .quality import Quality, required
from .rules import Rules, stage_verdicts, validate_result  # noqa: F401 (re-exported)
from .timing import TaskTimer

engine_identity()  # computed now, so it names the code this process loaded, not a later edit


class Rejected(Blocked):
    """The edit contract refused a writer's proposal. Nothing was applied, so the writer can be told why."""


class Unauthorized(Blocked):
    """A model call the owner has not said yes to. Nothing started, and the task waits at its checkpoint."""


class LimitReached(Unauthorized):
    """The next call would take the task past the --max-calls the owner typed. Nothing started."""

    def __init__(self, made, limit):
        super().__init__(f"Model call limit reached: {made} of {limit} used")
        self.made, self.limit = made, limit


# What each kind of model call is for, as the owner is told before it runs.
PURPOSE = {"refine": "turns your description into a specification and proposes the scope",
           "plan": "drafts the implementation plan", "review": "reviews the plan independently",
           "consolidate": "revises the plan from the reviews", "rereview": "reviews the revised plan independently",
           "tests": "writes the tests", "implement": "writes the change",
           "correct": "corrects the change", "final-review": "reviews the verified candidate independently"}


REVISED = "the plan was revised, so it is reviewed again"


def whitespace_line(records, names):
    """The whitespace checks, one per changed file, as one line: how many passed, or which files did not."""
    failed = [names[number] if (number := int(item["gate"][5:]) - 1) < len(names) else item["gate"]
              for item in records if not item["passed"]]
    if failed:
        return f"whitespace · failed · {', '.join(failed)}"
    return f"whitespace · passed · {len(records)} file{'s' * (len(records) != 1)}"


def gate_line(record):
    """One build check as the terminal shows it: its outcome, and for a failed test run what failed."""
    if record["passed"]:
        return f"{record['gate']} · passed · {record.get('tests', 'see evidence')} tests"
    if record.get("reason"):
        return f"{record['gate']} · not run · {record['reason']}"
    counts = [f"{record[key]} {key}" for key in ("failures", "errors") if type(record.get(key)) is int]
    return f"{record['gate']} · failed · " + ", ".join([f"{record.get('tests', 'see evidence')} tests", *counts])


def failure_text(item):
    """One failed test: its class, name, whether it failed an assertion or stopped on an error, and why."""
    suite = item.get("suite")
    name = item["test"] if not suite or item["test"] == suite else f"{suite} · {item['test']}"
    return f"{name} ({item.get('kind', 'failure')} {item.get('type') or 'unknown type'}): {item.get('message', '')}"


def first_failure(record):
    found = (record.get("failure_details") or [None])[0]
    return failure_text(found) if found else None


class Workflow(Rules):
    def __init__(self, root, cfg, task, state, providers, quality):
        self.root, self.cfg, self.task, self.state = root, cfg, task, state
        self.providers, self.quality = providers, quality
        self.data = state.data
        self.directory = root / task["directory"]
        self.spec_path = safe_path(self.directory, task.get("spec", "SPEC.md"))
        if "refinement" in self.data:
            self.configure_scope(self.data["refinement"])
        self.pipeline = self.data["pipeline"] or cfg["default_pipeline"]
        self.data["pipeline"] = self.pipeline
        self.on_stage = None  # presentation only: called between stages, after the source check
        self.more_calls = None  # asks the owner about model calls beyond the approved number; None answers no
        self.call_limit = None  # --max-calls typed on this command: no call starts past it, approved or not
        self.verbose = False  # presentation only: prompt sizes and token counts in the progress lines
        self.session = []  # the model calls this command has started, apart from the task's earlier ones
        self.counting = threading.Lock()
        self.timer = TaskTimer(state)

    def model_for(self, role):
        """The role's configured profile, moved to the provider chosen for this task when one is set.

        The choice lives in the task state, outside the policy hash: which model does the work is
        not what an approval is about. Review independence is, and stays in the approved pipeline.
        """
        model = profile(self.cfg, assigned_role(self.cfg, self.pipeline, role))
        choice = self.data.get("provider_override")
        if not choice or (choice["provider"] == model["provider"] and not choice.get("model")):
            return model
        provider = choice["provider"]
        name = choice.get("model") or self.cfg["providers"][provider].get("default_model")
        require(name, f"Set default_model for {provider} in factory.toml or pass --model")
        moved = {**model, "provider": provider, "model": name}
        if provider == "gemini":
            moved.pop("effort", None)
        elif moved.get("effort") == "ultra" and provider != "codex":
            moved["effort"] = "high"
        return moved

    def choose_provider(self, provider=None, model=None):
        """Remember a provider (and optionally a model) for every remaining model stage of this task."""
        current = self.data.get("provider_override")
        if provider is None and model is None:
            choice = current
        else:
            require(provider or current, "Use --provider together with --model")
            choice = {"provider": provider or current["provider"],
                      "model": model or (current.get("model") if current and not provider else None)}
        if not choice:
            return None
        require(choice["provider"] in self.cfg["providers"]
                and re.fullmatch(r"[A-Za-z0-9._-]+", choice["model"] or "default"), "Invalid provider or model")
        previous, self.data["provider_override"] = current, choice
        pipeline = self.cfg["pipelines"][self.pipeline]
        if pipeline.get("independence", "provider") == "provider":
            reviewers = {"architect", "code_reviewer"} | ({"security_reviewer"} if self.security_review() else set())
            if not cross_provider({role: self.model_for(role)["provider"] for role in STAGE_ROLES}, reviewers):
                if previous:
                    self.data["provider_override"] = previous
                else:
                    self.data.pop("provider_override")
                raise Blocked(
                    f"Running the remaining stages on {choice['provider']} gives a writer and its reviewer the same "
                    f"provider, and pipeline {self.pipeline} requires cross-provider review. No model was called. "
                    f'Set independence = "session" under [pipelines.{self.pipeline}] in .ai-factory/factory.local.toml '
                    "and approve again, or keep the configured providers.")
        if choice != current:
            print(f"[FACTORY] Remaining model stages use {choice['provider']} / "
                  f"{choice['model'] or 'configured or default model'}. Completed stages are kept.", flush=True)
        return choice

    def artifact(self, name, content):
        destination = safe_path(self.state.directory, name)
        atomic_write(destination, content.encode())
        return {"path": name, "sha256": sha(content.encode())}

    def read_artifact(self, info):
        path = safe_path(self.state.directory, info["path"])
        require(path.is_file(), f"Missing local artifact: {info['path']}")
        content = path.read_bytes()
        require(sha(content) == info["sha256"], f"Stale local artifact: {info['path']}")
        return content.decode()

    def make_snapshot(self, destination, edits=None):
        baseline = self.data["baseline"]
        require(identity(self.root, self.cfg) == baseline, "Source changed during execution")
        snapshot(self.root, destination, baseline)
        for name, content in (edits or {}).items():
            path = safe_path(destination, name)
            atomic_write(path, content.encode(), mode=0o600)
        require(identity(self.root, self.cfg) == baseline, "Source changed during copying")

    def configure_scope(self, detail):
        tests = detail["test_files"]
        self.task.update(test_files=tests, implementation_files=detail["implementation_files"],
                         verification=detail["verification"],
                         production_changed=any(self.cfg["file_rules"].category(p) == "production"
                                               for p in detail["implementation_files"]),
                         red_marker=f"[{self.task['id']} regression]")
        if detail["verification"] == "red":
            suite = detail["red_suite"]
            self.task.update(red_suite=suite)  # the command itself is [quality.red], filled in when it runs

    def shown(self, path):
        """A file of this task as the owner can open it: from the repository root."""
        return (self.state.directory / path).relative_to(self.root).as_posix()

    def call(self, stage, role, model=None):
        """One model call as the owner is shown it before it runs."""
        model = model or self.model_for(role)
        return {"stage": stage, "role": assigned_role(self.cfg, self.pipeline, role), "provider": model["provider"],
                "model": model["model"], "effort": effort_of(model), "purpose": PURPOSE.get(stage, stage)}

    def implementation_role(self):
        """The documentation writer when the approved scope is documentation only, else the developer."""
        files = self.task.get("implementation_files") or []
        documentation = bool(files) and all(self.cfg["file_rules"].writable_documentation(p) for p in files)
        return "documentation" if documentation else "developer"

    def planned_calls(self):
        """The model calls from the scope approval to the final approval when nothing has to be done twice."""
        stages = []
        if self.planned():
            stages.append(("plan", "planner"))
            stages += [("review", role) for role in self.review_roles()]
        if self.task.get("test_files"):
            stages.append(("tests", "test_writer"))
        stages.append(("implement", self.implementation_role()))
        if self.security_review():
            stages.append(("final-review", "security_reviewer"))
        stages.append(("final-review", "code_reviewer"))
        return [self.call(stage, role) for stage, role in stages]

    def grant(self, calls):
        """The owner approved the scope after being shown these planned model calls: they may start, each once."""
        planned = {}
        for call in calls:
            planned[call["stage"]] = planned.get(call["stage"], 0) + 1
        self.data["model_calls"] = {"planned": planned, "started": {}, "extra": 0}
        self.state.save()

    def spend(self, calls, because=None):
        """Count model calls about to start against the ones the owner said yes to, stage by stage.

        A call that was not among them is put to the owner first, with the reason, and without a yes it
        does not start: a failed build, a refused proposal or a review that wants changes never buys a
        model call by itself. A correction changes the candidate, so the final review it will need again
        is asked about in the same question; a consolidation changes the plan, so its new reviews are too.
        """
        allowance = self.data.get("model_calls")
        if allowance is None:  # the scope was approved before model calls were counted
            return
        planned, started, extra = allowance["planned"], dict(allowance["started"]), []
        for call in calls:
            started[call["stage"]] = started.get(call["stage"], 0) + 1
            if started[call["stage"]] > planned.get(call["stage"], 0):
                extra.append(call)
        if extra:
            approved = sum(planned.values()) - allowance["extra"]
            if any(call["stage"] in {"correct", "tests", "implement"} for call in extra):
                reviews = [call for call in self.planned_calls() if call["stage"] == "final-review"]
                left = planned.get("final-review", 0) - started.get("final-review", 0)
                extra += reviews[:max(0, len(reviews) - left)]
            if any(call["stage"] == "consolidate" for call in extra):
                reviews = [self.call("rereview", role) for role in self.review_roles()]
                left = planned.get("rereview", 0) - started.get("rereview", 0)
                extra += reviews[:max(0, len(reviews) - left)]
            reason = because or next(
                (text.splitlines()[0][:200] for text in (self.data.get("red_feedback") if calls[0]["stage"] == "tests"
                                                         else None, self.data.get("correction_reason")) if text),
                "an earlier call did not give a result that could be used")
            if not self.timer.confirm_extra_calls(lambda: self.more_calls and self.more_calls(extra, reason, approved)):
                names = ", ".join(f"{call['stage']} by {call['role']} on {call['provider']}/{call['model']}"
                                  for call in extra)
                raise Unauthorized(f"Waiting for your yes to {len(extra)} model call{'s' * (len(extra) > 1)} beyond "
                                   f"the {approved} approved with the scope: {names}. Why: {reason}")
            for call in extra:
                planned[call["stage"]] = planned.get(call["stage"], 0) + 1
            allowance["extra"] += len(extra)
        allowance["started"] = started
        self.state.save()

    def refine(self, provider=None, pipeline=None):
        with self.timer.work():
            self._refine(provider, pipeline)

    def _refine(self, provider, pipeline):
        require(not self.data["approvals"], "Refinement is available before specification approval")
        if self.data["stage"] == "REFINED":
            require(self.data["refinement"]["outcome"] != "ready", "The canonical specification is already ready")
        require(self.data["stage"] in {"BACKLOG", "REFINING", "REFINED"}, "Task cannot be refined at this stage")
        pending = self.data.get("pending_refinement")
        self.prepare()
        if pending:
            return
        spec = self.spec_path.read_text()
        suggestions, evidence = discovery(self.root, self.cfg, self.task, spec)
        if self.data["stage"] != "REFINING":
            self.state.move("REFINING", "Checking targeted repository evidence")
        context = {"Targeted discovery": evidence, "Suggested context paths": "\n".join(suggestions)}
        self.owner_pipeline = pipeline
        item = self.invoke("refine", "refiner", context=context, provider=provider)
        require(item["verdict"] == "DELIVERED", "Refinement did not produce a specification")
        content = self.read_artifact(item["artifact"])
        detail = validate_refinement(self.root, self.cfg, self.task, self.chosen(item["refinement"]), content)
        pending = {"artifact": item["artifact"], "detail": detail}
        self.data["pending_refinement"] = pending
        self.state.save()
        self.finish_refinement(pending)

    def chosen(self, detail):
        """The refiner recommends a pipeline and the owner decides: an explicit --pipeline replaces the
        recommendation before anything is judged, so the risk rule is applied to the owner's choice."""
        pipeline = getattr(self, "owner_pipeline", None)
        if not isinstance(detail, dict):
            return detail
        if pipeline:
            return {**detail, "pipeline": pipeline}
        # No choice by the owner: a recommendation the risk does not allow becomes the pipeline with a plan.
        needed = planned_instead(self.cfg, self.task, detail)
        if needed and getattr(self, "replaced", None) != (detail["pipeline"], needed):
            self.replaced = (detail["pipeline"], needed)
            print(f"[FACTORY] Pipeline {needed} instead of the recommended {detail['pipeline']}: "
                  f"{risk_source(self.task, detail)}, and {detail['pipeline']} takes low risk only.", flush=True)
        return {**detail, "pipeline": needed} if needed else detail

    def finish_refinement(self, pending):
        detail = pending["detail"]
        content = self.read_artifact(pending["artifact"])
        spec = self.spec_path.read_text()
        if self.data["stage"] in INTERRUPTED:
            require(self.data["resume_stage"] == "REFINING", "Unexpected pending-refinement checkpoint")
            self.state.move("REFINING", "Continuing saved refinement")
        require(self.data["stage"] == "REFINING", "Unexpected refinement checkpoint")
        if content != spec:
            self.artifact(f"history/spec-{sha(spec.encode())}.md", spec)
            atomic_write(self.spec_path, content.encode())
        self.pipeline = detail["pipeline"]
        self.data["pipeline"] = self.pipeline
        self.data["refinement"] = detail
        self.configure_scope(detail)
        self.data["task_hash"] = sha(content.encode())
        self.data["policy_hash"] = self.policy_hash()
        self.data.pop("pending_refinement")
        self.state.move("REFINED", f"{detail['outcome']} · {detail['risk']} · {self.pipeline}")
        self.write_context()

    def write_context(self):
        detail = self.data["refinement"]
        baseline = self.data["baseline"]
        paths = list(dict.fromkeys(detail["paths"] + detail["test_files"] + detail["implementation_files"]))
        write_json(safe_path(self.state.directory, "context.json"), {
            "spec_sha256": self.data["task_hash"], "baseline": baseline["fingerprint"],
            "plan_sha256": self.data.get("plan", {}).get("sha256"),
            "paths": {path: baseline["manifest"].get(path) for path in paths}, "findings": detail["findings"],
        })

    def review_roles(self):
        roles = ["architect", "tester"]
        if self.security_review():
            roles.append("security_reviewer")
        return roles

    def test_route(self):
        """True when the task has tests of its own: a final review may then send them back to their writer."""
        return bool(self.task.get("test_files"))

    def red_route(self):
        """True when the task's tests must fail before the fix.

        RED evidence belongs to the exact tests that failed, so tests that change afterwards are shown to fail
        again without the production changes before anything else happens.
        """
        return bool(self.task.get("verification", "red") == "red" and self.task.get("test_files"))

    def compact_prompt(self, stage, role, binding, allowed, context, report=True):
        """The prompt of one model call. The wording is in the engine's prompts folder; this chooses the parts."""
        instructions = profile(self.cfg, assigned_role(self.cfg, self.pipeline, role))["instructions"]
        parts = [self.wording("task", task=self.task["id"], stage=stage, role=role), self.wording("rules"),
                 project_document(self.root, instructions)[1].read_text(),
                 self.wording("identity", binding=json.dumps(binding)),
                 self.wording("verdict", verdicts=" or ".join(sorted(stage_verdicts(stage)))),
                 self.wording("specification", specification=self.spec_path.read_text())]
        if stage == "refine":
            parts.append(self.refine_wording())
        else:
            parts += self.stage_wording(stage, allowed)
        for name, text in context.items():
            parts.append(f"{name}:\n{text}")
        prompt = "\n\n".join(parts)
        config = self.cfg["factory"]
        budget = config.get("context_budgets", {}).get(stage, config.get("context_budget_bytes", 10240))
        size = len(prompt.encode())
        if size > budget and report and self.verbose:
            print(f"[CONTEXT] {stage}: {size} B > {budget} B soft target; retained required inputs", flush=True)
        return prompt

    def wording(self, file, /, **values):
        return prompts.fill(file, **values)

    def refine_wording(self):
        pipelines = sorted(self.cfg["pipelines"])
        planned = [name for name in pipelines if self.cfg["pipelines"][name].get("plan", True)]
        unplanned = "".join(self.wording("refine-unplanned", name=name) + " "
                            for name in pipelines if name not in planned)
        red = self.cfg["quality"]["red"]
        return self.wording("refine", pipelines=", ".join(pipelines), unplanned=unplanned, planned=", ".join(planned),
                            red_suite=f" ({red['suite']})" if "suite" in red else "", **self.scope_wording())

    def scope_wording(self):
        """Where tests, production code and documentation live, as [classification] and [quality] say it."""
        rules, modules = self.cfg["file_rules"], self.cfg["quality"].get("modules", [])
        listed = lambda names: " or ".join(filter(None, [", ".join(names[:-1]), names[-1]]))
        folders = lambda directories: listed(["/".join(directory) for directory in directories])
        source = listed(list(rules.source_extensions))
        documents = [*rules.documentation_files,
                     *(f"{listed(list(rules.documentation_extensions))} files under {'/'.join(directory)}"
                       for directory in rules.documentation_directories)]
        return {
            "test_scope": f"{source} files under {folders(rules.test_directories)}, all under one top folder"
                          + (f" ({listed(modules)})" if modules else ""),
            "implementation_scope": f"{source} files under {folders(rules.production_directories)}"
                                    + (f", or the documentation {listed(documents)}" if documents else ""),
        }

    def stage_wording(self, stage, allowed):
        """The parts after the specification for every stage but refine, in prompt order."""
        detail = self.data.get("refinement", {"paths": [], "test_files": self.task.get("test_files", []),
                                               "implementation_files": self.task.get("implementation_files", []),
                                               "findings": [], "risk": "normal"})
        paths = list(dict.fromkeys(detail["paths"] + detail["test_files"] + detail["implementation_files"]))
        parts = [self.wording("context-paths", paths=", ".join(paths))]
        if detail["findings"]:
            parts.append(self.wording("findings", findings="; ".join(detail["findings"])))
        if "plan" in self.data:
            parts.append(self.wording("plan", plan=self.read_artifact(self.data["plan"])))
        elif not self.planned():
            parts.append(self.wording("no-plan-stage"))
        if stage in {"plan", "consolidate"}:
            parts.append(self.wording("planning"))
        elif stage in {"review", "rereview", "final-review"}:
            parts.append(self.wording("review"))
            if stage == "final-review" and self.test_route():
                parts.append(self.wording("final-review-test-route", test_files=", ".join(self.task["test_files"])))
                if self.red_route():
                    parts.append(self.wording("final-review-test-route-red"))
        elif allowed:
            parts.append(self.wording("edit-contract", allowed=", ".join(allowed), max_hunks=MAX_EDIT_HUNKS,
                                      max_new_file_chars=MAX_NEW_FILE_CHARS, max_edit_chars=MAX_EDIT_CHARS))
            parts += self.tests_wording(detail) if stage == "tests" else [self.wording("implement")]
        return parts

    def tests_wording(self, detail):
        parts = [self.wording("tests-security")] if detail["risk"] == "security" else []
        if self.task.get("verification", "red") == "red":
            red, marker = self.cfg["quality"]["red"], self.task.get("red_marker")
            return parts + [self.wording(
                "tests-red", marker=marker, assertion=f" ({red['assertion']})" if "assertion" in red else "",
                example=f", e.g. {red['example'].replace('{marker}', str(marker))}" if "example" in red else "")]
        # GREEN-only: nothing is built before the implementation, so a test of new API can name it. Asking
        # for an assertion failure first pushes the writer to reflection instead.
        source = self.wording("tests-green-source-plan" if self.planned() else "tests-green-source-specification")
        return parts + [self.wording("tests-green", source=source)]

    def schema_for(self, stage, allowed):
        definition = deepcopy(SCHEMA)
        definition["properties"]["verdict"]["enum"] = sorted(stage_verdicts(stage))
        if stage == "refine":
            definition["required"].append("refinement")
            definition["properties"]["refinement"] = REFINEMENT
        if stage == "final-review" and self.test_route():
            definition["required"].append("test_changes_required")
            definition["properties"]["test_changes_required"] = {"type": "boolean"}
        return definition

    def deliverable(self, binding, model, prompt, schema_definition, allowed):
        # The prompt carries the instructions, specification and plan, and the binding the source: a
        # deliverable depends on nothing else, so it survives a new approval of an unchanged task.
        key = json_sha([binding, model, sha(prompt.encode()), json_sha(schema_definition), list(allowed)])
        return safe_path(self.state.directory, f"deliverables/{key}.json")

    def saved_call(self, stage, role, model, binding, allowed=(), context=None):
        """The prompt and schema of this call, where its result is saved, and whether a saved one may be reused.

        Reuse is checked again when the result is read (digest, artifact, delivery); --retry-agent asks for a new one.
        """
        prompt = self.compact_prompt(stage, role, binding, allowed, context or {})
        schema_definition = self.schema_for(stage, allowed)
        cached = self.deliverable(binding, model, prompt, schema_definition, allowed)
        reuse = cached.exists() and not getattr(self.providers, "retry_agent", False)
        return prompt, schema_definition, cached, reuse

    def consolidation_context(self, reports):
        """The independent reports in role order, so the prompt does not depend on which reviewer finished first."""
        return {f"Independent report {role}": reports[role] for role in reports}

    def invoke(self, stage, role, allowed=(), context=None, edited=False, provider=None, because=None,
               reserved=False):
        context = context or {}
        binding = {**self.binding(diff=edited), "stage": stage}
        assigned = assigned_role(self.cfg, self.pipeline, role)
        model = self.model_for(role)
        if provider and provider != model["provider"]:
            alternatives = [profile(self.cfg, name) for name in
                            ("refiner", "developer", "architect", "tester")]
            require(any(p["provider"] == provider for p in alternatives), "No profile configured for that refinement provider")
            model = next(p for p in alternatives if p["provider"] == provider)
        prompt, schema_definition, cached, reuse = self.saved_call(stage, role, model, binding, allowed, context)
        if reuse:
            saved = json.loads(cached.read_text())
            require(saved["digest"] == json_sha(saved["result"]), "Cached deliverable digest differs")
            payload = saved["result"]
            artifact = saved["artifact"]
            report = self.read_artifact(artifact)
            if reserved and self.data.get("model_calls"):
                with self.counting:  # counted before the saved result was found: no call starts after all
                    self.data["model_calls"]["started"][stage] -= 1
            return self.check_delivery(payload, report, binding, stage, allowed, artifact, cached=True)
        self.ready(model)
        if not reserved:
            self.keep_limit(1)
            if stage != "refine":  # a refinement is asked for by name, before there is a scope to approve calls with
                self.spend([self.call(stage, role, model)], because)
        self.session.append(stage)
        run_dir = Path(tempfile.mkdtemp(prefix=f"{stage}-{role}-", dir=self.state.directory))
        label = run_dir.relative_to(self.state.directory).as_posix()
        schema = run_dir / "schema.json"
        write_json(schema, schema_definition)
        work = run_dir / "snapshot"
        self.make_snapshot(work, self.data["edits"] if edited else None)
        signature = tree_signature(work)
        start, timer = now(), time.monotonic()
        print(f"[MODEL] {self.task['id']} · {stage} · {assigned} · {model['provider']}/{model['model']} "
              f"· {effort_text(effort_of(model))} · {PURPOSE.get(stage, stage)}"
              + (f" · {len(prompt.encode())} B" if self.verbose else ""), flush=True)
        record = {"stage": stage, "role": assigned, "slot": role, "provider": model["provider"], "requested_model": model["model"],
                  "effort": effort_of(model), "started_at": start, "artifact_directory": label,
                  "binding": binding, "prompt_bytes": len(prompt.encode()), "engine": engine_identity()}
        # Recorded before the call starts and replaced when it returns. A process killed while the model works
        # has still used the call: this record is what then counts it against --max-calls and shows it.
        write_json(run_dir / "result.json", {**record, "unfinished": True, "failure_kind": "interrupted",
                                             "failure": "The call was interrupted before its result was saved"})
        try:
            result = self.providers.invoke(role, model, prompt, work, schema)
            for stream in ("stdout", "stderr"):
                atomic_write(run_dir / f"{stream}.log", redact(getattr(result.process, stream)).encode())
            record.update(command=result.process.argv, exit_code=result.process.code,
                          seconds=result.process.duration, model=result.model,
                          usage=result.usage, session=result.session)
            if result.error or result.process.code:
                fault = failure_kind(f"{result.error or ''}\n{result.process.stderr}\n"
                                     + (result.process.stdout if result.process.code else ""))
                raise ProcessFailure(fault, role, result.process)
            require(not result.model or result.model == model["model"],
                    "Provider returned a different model from the requested identifier")
            require(tree_signature(work) == signature, "Agent wrote to its read-only review snapshot")
            payload = dict(result.data or {})
            require(isinstance(payload.get("report"), str), "Missing agent report")
            report = redact(payload["report"])
            artifact = self.artifact(f"{label}/report.md", report)
            payload["report"] = report
            self.cache_deliverable(cached, payload, artifact, binding, schema_definition, allowed)
            item = self.check_delivery(payload, report, binding, stage, allowed, artifact)
            record.update(verdict=item["verdict"], artifact=artifact)
            # The result line is read from the saved answer: no model summarises a model.
            facts = [item["verdict"], f"{result.process.duration:.0f} s"]
            changed = len({change.get("path") for change in item["changes"] or [] if isinstance(change, dict)})
            if changed:
                facts.append(f"{changed} file{'s' * (changed > 1)} changed")
            if self.verbose:
                numeric = {k: v for k, v in result.usage.items() if type(v) is int and "token" in k}
                facts.append(str(numeric or "usage unreported"))
            print(f"[MODEL] {stage} · {' · '.join(facts)} · {self.shown(artifact['path'])}", flush=True)
            return item
        except (Blocked, ProcessFailure) as error:
            record["failure"] = str(error)
            if isinstance(error, ProcessFailure):
                record["failure_kind"] = error.kind
                error.provider = model["provider"]
            raise
        finally:
            record["finished_at"] = now()
            record.setdefault("seconds", round(time.monotonic() - timer, 3))
            native_log = run_dir / "antigravity.log"
            if native_log.is_file() and not native_log.is_symlink():
                atomic_write(native_log, redact(native_log.read_text(errors="replace")).encode())
            write_json(run_dir / "result.json", record)
            shutil.rmtree(work)

    def calls_made(self):
        """Model calls this task has started, each recorded by its result.json. Reused results are not calls."""
        return len(list(self.state.directory.glob("*/result.json")))

    def interrupted_calls(self):
        """Calls whose record was never replaced by a result: the process ended while the model worked."""
        return sum(1 for path in self.state.directory.glob("*/result.json")
                   if json.loads(path.read_text()).get("unfinished"))

    def keep_limit(self, calls):
        """Refuse `calls` more when they would take the task past the typed --max-calls, before any of them starts."""
        if self.call_limit is not None and self.calls_made() + calls > self.call_limit:
            raise LimitReached(self.calls_made(), self.call_limit)

    def ready(self, model):
        """The provider's own checks of consent and sign-in, before a call is counted or its run recorded.

        A check that fails here started no inference: it uses no approved call and leaves no result.json.
        """
        check = getattr(self.providers, "ready", None)
        if check:
            check(model, self.root)

    def cache_deliverable(self, cached, payload, artifact, binding, schema_definition, allowed):
        # Cache only scan-clean data for this scope. Redaction stays in the logs.
        require(set(payload) == set(schema_definition["required"]) and all(payload.get(k) == v for k, v in binding.items()),
                "Deliverable fields or task/input hashes differ")
        validate_edit_changes(self.root, self.data["edits"], payload["changes"], allowed)
        for change in payload["changes"]:
            for key in ("before", "after"):
                for index, line in enumerate(change[key].splitlines(), start=1):
                    require(redact(line) == line,
                            f"Credential-shaped patch data: {change['path']} ({key}, line {index})")
        if "refinement" in payload:
            metadata = json.dumps(payload["refinement"], ensure_ascii=False)
            require(redact(metadata) == metadata, "Credential-shaped refinement metadata")
        # A verdict this stage may not return makes the deliverable unusable.
        if payload.get("verdict") in stage_verdicts(binding["stage"]) - {"BLOCKED", "UNVERIFIED"}:
            write_json(cached, {"digest": json_sha(payload), "result": payload, "artifact": artifact})

    def check_delivery(self, payload, report, binding, stage, allowed, artifact, *, cached=False):
        payload = dict(payload)
        detail = payload.pop("refinement", None)
        test_changes = payload.pop("test_changes_required", None)
        if stage == "final-review" and self.test_route():
            require(type(test_changes) is bool, "Final review must state whether test changes are required")
        if allowed:
            proposed = payload.get("changes")
            try:
                payload["changes"] = apply_edit_contract(self.root, self.data["edits"], proposed, allowed)
            except Blocked as error:
                raise Rejected(str(error)) from error
            unchanged = sum(change["before"] == change["after"] for change in proposed)
            if unchanged:
                print(f"[FACTORY] {stage} · dropped {unchanged} edit hunk{'s' * (unchanged > 1)} that "
                      f"change{'s' * (unchanged == 1)} nothing", flush=True)
            # An implementation writer may answer a failed check in the task's own tests without a change.
            hand_over = stage == "correct" and self.data.get("test_failures") and not payload["changes"]
            require(payload["changes"] or hand_over,
                    f"The writer proposed no file changes; its reasons are in {artifact['path']}. "
                    "A resume replays this saved answer: add --retry-agent to ask again"
                    + (", or --recheck to build the same candidate again without a model call."
                       if stage == "correct" and self.data.get("green_correction") else "."))
            allowed = allowed if payload["changes"] else ()
        validate_result(payload, binding, stage, allowed)
        if stage == "refine":
            validate_refinement(self.root, self.cfg, self.task, self.chosen(detail), report)
        if cached:
            # Recorded for the status view only: a saved result that made a model call unnecessary.
            self.data.setdefault("reused", []).append(stage)
            print(f"[FACTORY] {stage} · reused saved result, no model call · {self.shown(artifact['path'])}",
                  flush=True)
        return {"binding": binding, "artifact": artifact, "verdict": payload["verdict"],
                "changes": payload["changes"], **({"refinement": detail} if detail else {}),
                **({"test_changes": True} if test_changes and payload["verdict"] == "CHANGES_REQUIRED" else {})}

    def collect_runs(self):
        self.data["runs"] = [json.loads(p.read_text()) for p in sorted(self.state.directory.glob("*/result.json"))]

    def current_reviews(self, stage):
        result = {}
        for role, item in self.data["reviews"].get(stage, {}).items():
            if item["binding"] == {**self.binding(), "stage": stage}:
                self.read_artifact(item["artifact"])
                result[role] = item
        return result

    def reviews(self, stage):
        reviews = self.current_reviews(stage)
        pending = [role for role in self.review_roles() if role not in reviews]
        if self.cfg["factory"]["parallel_reviews"] and pending:
            # Counted, and asked about if need be, here: a question is never put from two threads at once.
            # A saved result of the same call is reused without a model call, so only the others are counted.
            binding = {**self.binding(), "stage": stage}
            calls = [role for role in pending if not self.saved_call(stage, role, self.model_for(role), binding)[3]]
            for role in calls:
                self.ready(self.model_for(role))
            self.keep_limit(len(calls))
            self.spend([self.call(stage, role) for role in calls], REVISED if stage == "rereview" else None)
            pool = ThreadPoolExecutor(max_workers=len(pending))
            futures = {pool.submit(self.invoke, stage, role, reserved=role in calls): role for role in pending}
            errors = []
            try:
                for future in as_completed(futures):
                    try:
                        reviews[futures[future]] = future.result()
                    except (Blocked, ProcessFailure) as error:
                        errors.append(error)
                        self.providers.cancel.set()
            except KeyboardInterrupt:
                self.providers.cancel.set()
                raise
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
                self.data["reviews"][stage] = reviews
                self.state.save()
            if errors:
                raise next((error for error in errors
                            if not isinstance(error, ProcessFailure) or error.kind != "cancelled"), errors[0])
        else:
            for role in pending:
                reviews[role] = self.invoke(stage, role, because=REVISED if stage == "rereview" else None)
                self.data["reviews"][stage] = reviews
                self.state.save()
        for role, review in reviews.items():
            print(f"[{role.upper()}] {review['verdict']} · {self.shown(review['artifact']['path'])}", flush=True)
        stalled = [role for role, review in reviews.items() if review["verdict"] in {"BLOCKED", "UNVERIFIED"}]
        if stalled:
            for role in stalled:
                reviews.pop(role)
            raise Blocked("Independent review requires more evidence. Inspect the latest local reports.")
        return reviews

    def set_plan(self, item):
        self.data["plan"] = item["artifact"]
        self.write_context()
        self.data["approvals"].pop("plan", None)
        self.data["approvals"].pop("final", None)
        self.data["reviews"].pop("rereview", None)
        self.data.pop("plan_review_round", None)

    def checked_quality_records(self, checkpoint):
        for path, digest in checkpoint["evidence"].items():
            evidence = safe_path(self.state.directory, path)
            require(evidence.is_file() and sha(evidence.read_bytes()) == digest,
                    "Cached verification evidence differs")
        return checkpoint["records"]

    def quality_run(self, stage):
        options = self.cfg["quality"]
        runtime_identity = self.quality.runtime_identity(self.root) if isinstance(self.quality, Quality) else None
        key = json_sha([stage, self.candidate_hash(), options, runtime_identity])
        verified = self.data.get("quality_checkpoints", {}).get(key)
        if verified:
            records = self.checked_quality_records(verified)
            self.data.setdefault("reused", []).append("check:" + stage)
            print(f"[FACTORY] Reused {stage.upper()} evidence for identical candidate", flush=True)
            return records
        with tempfile.TemporaryDirectory(prefix=f"{stage}-workspace-", dir=self.state.directory) as temporary:
            directory = Path(temporary)
            work, original = directory / "candidate", directory / "baseline"
            self.make_snapshot(work, self.data["edits"])
            evidence = Path(tempfile.mkdtemp(prefix=f"{stage}-evidence-", dir=self.state.directory))
            source_names = set(self.data["baseline"]["manifest"]) | set(self.data["edits"])
            before = read_manifest(work, source_names)[0]
            folders = options["build_directories"]
            # A check may write there and a copy leaves it out, so nothing the task covers can live there.
            require(not any(build_output(name, folders) for name in source_names),
                    "A source file is inside a folder listed in build_directories")
            if stage == "red":
                records = self.quality.red(self.task, work, evidence)
            else:
                self.make_snapshot(original)
                records = self.quality.green(self.task, work, evidence, original, self.data["edits"])
            require(read_manifest(work, source_names)[0] == before, "Quality command changed candidate files")
            require(all(p.relative_to(work).as_posix() in source_names
                        or build_output(p.relative_to(work).as_posix(), folders)
                        for p in work.rglob("*") if p.is_file() or p.is_symlink()),
                    "Quality command wrote files outside build outputs")
        whitespace = [item for item in records if item["gate"].startswith("DIFF-")]
        if whitespace:
            print(f"[CHECK] {whitespace_line(whitespace, sorted(self.data['edits']))} · {self.shown(evidence.name)}",
                  flush=True)
        for item in records:
            item.update(candidate=self.candidate_hash(), evidence=evidence.name, at=now())
            self.data["gates"].append(item)
            if item in whitespace:
                continue
            print(f"[CHECK] {gate_line(item)} · {self.shown(evidence.name)}", flush=True)
            if not item["passed"] and (first := first_failure(item)):
                print(f"  first failure: {first}", flush=True)
        if records and all(item["passed"] and not item.get("missing") for item in records):
            self.data.setdefault("quality_checkpoints", {})[key] = {
                "records": records,
                "evidence": {p.relative_to(self.state.directory).as_posix(): sha(p.read_bytes())
                             for p in evidence.rglob("*") if p.is_file()},
            }
        self.state.save()
        return records

    def diff_text(self, names=None):
        chunks = []
        for name, content in sorted(self.data["edits"].items()):
            if names is not None and name not in names:
                continue
            path = safe_path(self.root, name)
            before = path.read_text() if path.is_file() else ""
            chunks.extend(difflib.unified_diff(before.splitlines(keepends=True), content.splitlines(keepends=True),
                                               fromfile="a/" + name if path.is_file() else "/dev/null",
                                               tofile="b/" + name))
        return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                       for line in chunks)

    def retry_tests(self, reason, limit=None):
        """Send a rejected test proposal back to the test writer, a bounded number of times."""
        budget = self.cfg["factory"]["max_correction_iterations"]
        budget = budget if limit is None else min(budget, limit)
        used = self.data.get("red_corrections", 0)
        require(used < budget, f"RED assertion was not demonstrated after {used} test correction(s). {reason}")
        self.data["red_corrections"] = used + 1
        # The attempt number keeps a repeated rejection from replaying the saved, already rejected proposal.
        self.data["red_feedback"] = f"Correction {used + 1} of {budget}. {reason}"
        for path in self.task["test_files"]:
            self.data["edits"].pop(path, None)
        note = f"Test correction {used + 1}/{budget}: {reason[:160]}"
        if self.data["stage"] == "TEST_IMPLEMENTATION":
            self.state.save()
            print(f"[FACTORY] TEST_IMPLEMENTATION · {note}", flush=True)
        else:
            self.state.move("TEST_IMPLEMENTATION", note)

    @staticmethod
    def failed_tests(records):
        """The tests the checks saw fail, once each however many checks ran them."""
        tests = {}
        for record in records:
            for item in record.get("failure_details", []):
                tests.setdefault((item.get("suite"), item["test"]), item)
        return list(tests.values())

    def green_evidence(self, records):
        """What failed, worded the same for the same candidate: no paths, times or commands of passing gates."""
        # A check that never started carries the reason instead of a result. It did not fail.
        failed = [record for record in records if not record["passed"] and not record.get("reason")]
        waiting = [f"{record['gate']} ({record['reason']})" for record in records
                   if not record["passed"] and record.get("reason")]
        lines = ["Quality checks failed: " + (", ".join(record["gate"] for record in failed) or "none") + "."
                 + (" Not run: " + ", ".join(waiting) + "." if waiting else "") + " Passed: "
                 + (", ".join(record["gate"] for record in records if record["passed"]) or "none") + "."]
        for record in failed:
            facts = {key: record[key] for key in ("exit_code", "tests", "failures", "errors")
                     if record.get(key) is not None}
            lines.append(f"{record['gate']}: {json.dumps(facts)}")
        lines += ["Failed test: " + failure_text(test) for test in self.failed_tests(records)]
        return "\n".join(lines)

    def stop_when_the_source_fails(self, records):
        """Stop before a correction when the build failed the same way on the source without the candidate.

        Nothing the writer changes can fix a build that fails without its change, so no model is offered
        and the correction budget is left as it is. A resume runs the build checks again.
        """
        for record in records:
            source = record.get("baseline")
            if not source or source["passed"]:
                continue
            first = first_failure(source) or first_failure(record)
            raise Blocked("\n".join(filter(None, [
                f"{record['gate']} also fails without this task's changes: the approved source does not build "
                "here, so no model was asked to correct the candidate.",
                f"  First failure: {first}" if first else None,
                f"  The build said: {source.get('hint') or record.get('hint')}" if source.get("hint") or record.get("hint")
                else None,
                f"  Evidence: {self.shown(record['evidence'])}",
                "  Fix the build environment, then resume the task as shown under Next: the build checks run "
                "again before any model is called."])))

    def quality_summary(self):
        """What the final reviewer reads about the checks: the latest GREEN that passed for the exact verified
        candidate, and the approved RED of the tests before the fix. One run each, never a mix of attempts;
        the full logs stay in the evidence directories named here."""
        candidate, real = self.data["verified_candidate"], isinstance(self.quality, Quality)
        batches = {}  # one quality run each, in the order they ran
        for record in self.data["gates"]:
            batches.setdefault((record.get("candidate"), str(record.get("evidence") or "")), []).append(record)

        def passed_batch(stage, fingerprint, checkpoint_fingerprint):
            def matches(key, records, expected):
                identity, folder = key
                return (identity and folder.startswith(f"{stage}-evidence-")
                        and (expected is None or identity == expected) and all(record["passed"] for record in records))

            for key, records in reversed(batches.items()):
                if matches(key, records, fingerprint):
                    return key, records

            # A new approval clears the gate history but can reuse checkpoints of those exact inputs.
            for checkpoint in reversed(self.data.get("quality_checkpoints", {}).values()):
                records = checkpoint["records"]
                if not records:
                    continue
                key = records[0]["candidate"], records[0]["evidence"]
                if matches(key, records, checkpoint_fingerprint) and all(
                        (record["candidate"], record["evidence"]) == key for record in records):
                    return key, self.checked_quality_records(checkpoint)
            return None

        green = passed_batch("green", candidate, candidate)
        require(green, "The final review needs the GREEN evidence of the verified candidate; inspect the local evidence")
        (_, folder), records = green
        names = [record["gate"] for record in records]
        diffs = sum(name.startswith("DIFF-") for name in names)
        directory = safe_path(self.state.directory, folder)
        complete = len(names) == len(set(names)) and directory.is_dir()
        if real:
            expected = {check["name"] for check in self.cfg["quality"]["checks"] if required(check, self.task)}
            complete = complete and expected <= set(names) and diffs == len(self.data["edits"]) and all(
                (directory / f"{record['gate']}.stdout.log").is_file() for record in records if record.get("command"))
        require(complete, f"GREEN evidence {folder} is missing or inconsistent with the verified candidate; "
                          "inspect the local evidence")
        lines = [f"GREEN of the verified candidate {candidate[:12]}, full logs in {folder}:",
                 f"Diff checks (git diff --check per changed file): {diffs} passed"]
        lines += [self.gate_line(record, real) for record in records if not record["gate"].startswith("DIFF-")]
        red_route = self.red_route()
        red = None
        if red_route:
            tests = {path: self.data["edits"][path] for path in self.task["test_files"] if path in self.data["edits"]}
            test_candidate = json_sha({"baseline": self.data["baseline"]["fingerprint"], "edits": tests})
            # The live history records the accepted RED. If it was cleared, only these pre-fix inputs can supply it.
            red = passed_batch("red", None, test_candidate)
        if red:
            (before, folder), records = red
            lines.append(f"RED before the fix, a separate candidate {before[:12]} with the tests only, "
                         f"full logs in {folder}:")
            lines += [self.red_line(record) for record in records]
        elif red_route:
            lines.append("RED: no approved result from before the fix is recorded.")
        else:
            lines.append("RED: not on this route; GREEN alone verifies the tests.")
        return "\n".join(lines)

    def gate_line(self, record, real):
        """One check of a passed GREEN: version labels and counts, held to the result they explain."""
        gate = record["gate"]
        if record.get("reason"):
            return f"{gate} · not run: {record['reason']} · allowed by policy"
        facts = [f"JDK {record['jdk']}"] if record.get("jdk") else []
        if record.get("maven"):
            facts.append(record["maven"].split(" (")[0])
        check = next((check for check in self.cfg["quality"]["checks"] if check["name"] == gate), None) if real else None
        groups = record.get("reports")
        if check or groups is not None or type(record.get("tests")) is int:
            counts = {key: record.get(key, 0) for key in ("tests", "failures", "errors", "skipped")}
            # A passed check ran tests in every group of reports the project asked for, and printed what it had to.
            require(type(counts["tests"]) is int and counts["tests"] > 0
                    and not any(counts[key] for key in ("failures", "errors", "skipped"))
                    and all(type(group.get("tests")) is int and group["tests"] > 0
                            and not any(group.get(key, 0) for key in ("failures", "errors", "skipped"))
                            for group in (groups or {}).values())
                    and (not check or (set(groups or {}) == set(check["reports"])
                                       and (not check.get("output") or record.get("expected_output") is True))),
                    f"{gate} passed with missing or contradicting evidence; inspect the local evidence")
            facts.append(f"{counts['tests']} tests, 0 failed")
            if len(groups or {}) > 1:
                facts += [f"{label} {group['tests']} tests" for label, group in groups.items()]
        if record.get("missing"):
            facts.append("runtime marked unavailable")
        return " · ".join([gate, "passed", *facts])

    def red_line(self, record):
        """The approved RED: how many tests failed on the marker before the fix, and which."""
        facts = [f"JDK {record['jdk']}"] if record.get("jdk") else []
        facts += [f"{record[key]} {key}" for key in ("tests", "failures", "errors") if type(record.get(key)) is int]
        failing = record.get("assertions") or [item.get("test") for item in record.get("failure_details") or []]
        failing = [name for name in failing if name]
        marker, suite = self.task.get("red_marker"), self.task.get("red_suite")
        if marker:
            facts.append(f"failures carry {marker}" + (f" in {suite}" if suite else ""))
        if failing:
            facts.append("failing: " + ", ".join(failing[:10])
                         + (f" and {len(failing) - 10} more" if len(failing) > 10 else ""))
        return " · ".join([record["gate"], "expected failure verified", *facts])

    def tests_back(self, reason, note):
        """Return the tests to their writer. Only the test writer changes tests: the rejected proposal leaves
        the candidate and the production changes stay, so the writer sees the implementation the tests run against.

        On the RED route the production changes are set aside instead, and return unchanged once the changed
        tests have failed without them."""
        rejected = self.diff_text(self.task["test_files"])
        for path in self.task["test_files"]:
            self.data["edits"].pop(path, None)
        if self.red_route():
            self.data["set_aside"], self.data["edits"] = self.data["edits"], {}
        for key in ("red_feedback", "test_failures", "green_correction"):
            self.data.pop(key, None)
        self.data["correction_reason"] = f"{reason}\n\nThe rejected test proposal:\n{rejected}"
        self.state.move("TEST_IMPLEMENTATION", note)

    def recheck_refusal(self):
        """Why --recheck cannot run now, or None. It is for one case only: a correction asked for by failed
        build checks, with the candidate exactly as those checks saw it."""
        stage = self.data.get("resume_stage") if self.data["stage"] in INTERRUPTED else self.data["stage"]
        marker = self.data.get("green_correction")
        if stage != "IMPLEMENTATION" or not marker:
            return ("--recheck only applies to a task that waits for a correction after failed build checks. "
                    f"{self.task['id']} is not waiting for one.")
        if marker["candidate"] != self.candidate_hash():
            return "--recheck builds the candidate the failed checks saw, and the candidate has changed since."
        return None

    def recheck(self):
        """Build the same candidate again without a model call, and give back the correction it led to."""
        refusal = self.recheck_refusal()
        require(refusal is None, refusal)
        self.data["corrections"] -= 1
        for key in ("correction_reason", "test_failures", "green_correction"):
            self.data.pop(key, None)
        self.state.move("GREEN_VERIFICATION", "Owner asked for the build checks again without a model call; "
                                              "the correction is given back")

    def correction(self, reason, *, tests=False, failing=None, source=None):
        budget = self.cfg["factory"]["max_correction_iterations"]
        require(self.data["corrections"] < budget, "Correction limit reached; inspect the evidence")
        self.data["corrections"] += 1
        self.data.pop("test_failures", None)
        self.data.pop("green_correction", None)
        if tests and self.test_route():
            self.tests_back("The final review requires test changes.\n\n" + reason,
                            f"Test correction {self.data['corrections']}/{budget}: final review requires test changes")
            return
        own = {Path(name).stem for name in self.task.get("test_files") or []}
        # Not on the RED route: those tests have failed before the fix, so a failure after it is the fix's.
        if (self.test_route() and not self.red_route() and failing
                and all((test.get("suite") or "").rsplit(".", 1)[-1] in own for test in failing)):
            # Every failure is in the task's own tests: the implementation writer may say the test is wrong.
            self.data["test_failures"] = failing
        # The first line says where the correction comes from: the writer reads it, and so does the owner
        # when the correction needs a model call beyond the approved number.
        self.data["correction_reason"] = f"{source}\n\n{reason}" if source else reason
        self.state.move("IMPLEMENTATION", f"Correction {self.data['corrections']}/{budget}")

    def advance(self, stop=None):
        interrupted = self.interrupted_calls()
        if interrupted:
            print(f"[FACTORY] {interrupted} earlier model call{' was' if interrupted == 1 else 's were'} interrupted "
                  "before its result was saved. Factory cannot tell whether the provider finished it, so it counts "
                  "as made.", flush=True)
        with self.timer.work():
            self._advance(stop)

    def _advance(self, stop):
        while True:
            self.prepare()
            if self.on_stage:
                self.on_stage()
            stage = self.data["stage"]
            if stage == stop or stage in {"PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED", "COMPLETED"}:
                return
            if stage in INTERRUPTED:
                return
            if stage in {"BACKLOG", "REFINED"}:
                require(stage == "REFINED", "Run refine before planning")
                require(self.has_approval("baseline"), "Approve the baseline with approve --baseline before planning")
                if self.planned():
                    self.state.move("PLANNING", "Baseline approved; drafting initial plan")
                else:
                    self.state.move("TEST_IMPLEMENTATION",
                                    f"Specification approved; pipeline {self.pipeline} has no plan stage")
            elif stage == "PLANNING":
                self.set_plan(self.invoke("plan", "planner"))
                self.data["review_round"] = "review"
                self.state.move("PLAN_READY", "Initial plan available")
            elif stage == "PLAN_READY":
                self.state.move("PLAN_REVIEW", "Independent plan reviews")
            elif stage == "PLAN_REVIEW":
                round_name = self.data["review_round"]
                reviews = self.reviews(round_name)
                if all(r["verdict"] == "APPROVED" for r in reviews.values()):
                    if round_name == "review":
                        self.data["plan_review_round"] = round_name
                    count = "Both" if len(reviews) == 2 else f"All {len(reviews)}"
                    self.state.move("PLAN_APPROVAL_REQUIRED", f"{count} independent reviews approve the current plan")
                else:
                    self.data["consolidation_from"] = round_name
                    self.state.move("CHANGES_REQUIRED", "Reconcile independent findings into the revised plan")
            elif stage == "CHANGES_REQUIRED":
                require(self.data["plan_revisions"] < 1 + self.cfg["factory"]["max_correction_iterations"],
                        "Plan revision limit reached")
                reviews = self.current_reviews(self.data["consolidation_from"])
                require(set(reviews) == set(self.review_roles()), "Missing independent reports for consolidation")
                context = self.consolidation_context({role: self.read_artifact(reviews[role]["artifact"])
                                                      for role in self.review_roles()})
                wanting = [role for role in self.review_roles() if reviews[role]["verdict"] != "APPROVED"]
                self.set_plan(self.invoke("consolidate", "orchestrator", context=context, because=(
                    f"the plan review by {' and '.join(wanting)} did not end in APPROVED; the revised plan is "
                    "reviewed again")))
                self.data["plan_revisions"] += 1
                self.data["review_round"] = "rereview"
                self.state.move("PLAN_READY", "Revised plan requires new independent reviews")
            elif stage in {"TEST_IMPLEMENTATION", "RED_VERIFICATION", "IMPLEMENTATION", "GREEN_VERIFICATION",
                           "FINAL_REVIEW"}:
                require(self.has_approval("baseline") and (not self.planned() or self.has_approval("plan")),
                        "Implementation approval is stale")
                self.implement(stage)
            else:
                raise Blocked(f"Unsupported workflow stage: {stage}")

    def implement(self, stage):
        if stage == "TEST_IMPLEMENTATION":
            if not self.task["test_files"]:
                self.state.move("IMPLEMENTATION", "Approved scope needs GREEN only")
                return
            context = {}
            if self.planned():
                strategy = self.current_reviews(self.data.get("plan_review_round", "rereview"))["tester"]
                context["Independent test strategy"] = self.read_artifact(strategy["artifact"])
            correcting = self.data.get("correction_reason")
            if correcting:
                context["Your earlier test proposal must be replaced. The specification's acceptance criteria "
                        "decide what the tests must show: correct the defect, and never weaken or drop a check "
                        "of an approved criterion to make the build pass. Correct exactly this"] = correcting
            if feedback := self.data.get("red_feedback"):
                context["Your previous test proposal was rejected. Correct exactly this"] = feedback
            try:
                result = self.invoke("tests", "test_writer",
                                     self.task["test_files"], context, edited=bool(correcting))
            except Rejected as error:
                self.retry_tests(f"The controller rejected the proposal before the tests ran: {error}")
                return
            try:
                self.apply(result, tests=True)
            except Blocked as error:
                self.retry_tests(f"The controller rejected the proposal before the tests ran: {error}")
                return
            if correcting and self.red_route():
                self.state.move("RED_VERIFICATION", "Tests corrected by the test writer; they must fail again "
                                                    "without the production changes")
                return
            if correcting:
                self.data.pop("correction_reason", None)
                self.state.move("GREEN_VERIFICATION", "Tests corrected by the test writer; production changes kept")
                return
            self.state.move("RED_VERIFICATION" if self.task.get("verification", "red") == "red" else "IMPLEMENTATION",
                            "Test-only change prepared")
        elif stage == "RED_VERIFICATION":
            records = self.quality_run("red")
            require(records, "RED assertion was not demonstrated")
            require(not any(r.get("environment_failure") for r in records),
                    "RED could not run: build environment or dependency resolution is blocked; inspect local evidence")
            if not all(r["passed"] for r in records):
                record = next(r for r in records if not r["passed"])
                counted = all(type(record.get(k)) is int for k in ("tests", "failures", "errors"))
                no_gap = (counted and record.get("exit_code") == 0 and record["tests"] > 0
                          and record["failures"] == record["errors"] == 0)
                reason = ("Every test passed before the fix, so the new tests did not reproduce the behavior gap."
                          if no_gap else
                          f"The RED check did not see the expected failure: {json.dumps({k: record.get(k) for k in ('exit_code', 'tests', 'failures', 'errors', 'failure_details')})}. "
                          f"Every new test must fail on an assertion in {self.task.get('red_suite')} whose failure "
                          f"message contains {self.task.get('red_marker')}; every existing test must pass.")
                # A test that passes may mean there is no gap to fix: one more attempt, then the owner decides.
                self.retry_tests(reason, limit=1 if no_gap else None)
                return
            self.data.pop("red_feedback", None)
            if "set_aside" in self.data:
                # Tests corrected after a final review: the implementation is not written again.
                self.data["edits"].update(self.data.pop("set_aside"))
                self.data.pop("correction_reason", None)
                self.state.move("GREEN_VERIFICATION", "Corrected tests failed before the fix as expected; "
                                                      "production changes returned unchanged")
                return
            self.state.move("IMPLEMENTATION", "Expected regression failure verified")
        elif stage == "IMPLEMENTATION":
            correcting = self.data.get("correction_reason")
            role = self.implementation_role()
            context = {"Approved test diff and candidate": self.diff_text(),
                       "Gate or review evidence summary": correcting or json.dumps(self.data["gates"][-1:])}
            failing = self.data.get("test_failures") if correcting else None
            if failing:
                context["A failing test may itself be wrong"] = (
                    "Never change production to satisfy an incorrect test: behavior the specification does not "
                    "change stays as it is. If a failure above is a defect in the test, return no changes and "
                    "name that test and its failure message in the report. The test then returns to the test "
                    "writer, your production changes are kept, and the checks and the final review run again.")
            # A refused proposal was never applied, so it goes back with the reason instead of blocking the task.
            # The attempts are not stored: a resume replays the saved proposals and buys no new ones.
            attempts = 1 + self.cfg["factory"]["max_correction_iterations"]
            because = None
            for attempt in range(1, attempts + 1):
                try:
                    result = self.invoke("correct" if correcting else "implement", role,
                                         self.task["implementation_files"], context, edited=True, because=because)
                    break
                except Rejected as error:
                    because = f"the controller refused the previous proposal: {str(error)[:160]}"
                    require(attempt < attempts, f"The controller refused {attempts} implementation proposals. "
                                                f"The last reason: {error}")
                    print(f"[FACTORY] IMPLEMENTATION · proposal {attempt}/{attempts} refused, returned to the "
                          f"writer: {str(error)[:200]}", flush=True)
                    context = {**context,
                               "The controller refused your previous proposal and applied none of it. Send the "
                               "whole proposal again and correct exactly this":
                                   f"Refused proposal {attempt} of {attempts}. {error}"}
            if failing and not result["changes"]:
                report, names = self.read_artifact(result["artifact"]), ", ".join(test["test"] for test in failing)
                # Surefire can report an internal Kotlin method with its JVM module suffix, such as $httpkt_dsl.
                reported_names = (test["test"].split("(", 1)[0] for test in failing)
                require(any(re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*$", "", name) in report for name in reported_names),
                        f"The implementation writer changed nothing and its report names none of the failing tests "
                        f"({names}). Read {result['artifact']['path']}. A resume replays this saved answer: "
                        "add --retry-agent to ask again.")
                self.tests_back("The checks failed on these tests, and the implementation writer attributes the failure "
                                f"to the tests.\n\n{correcting}\n\nThe implementation writer's finding:\n{report}",
                                f"Correction {self.data['corrections']}/{self.cfg['factory']['max_correction_iterations']}: "
                                f"the implementation writer points at a test defect ({names}); "
                                "the tests return to the test writer")
                return
            self.apply(result, tests=False)
            for key in ("correction_reason", "test_failures", "green_correction"):
                self.data.pop(key, None)
            self.state.move("GREEN_VERIFICATION", "Candidate prepared; regression tests are fixed in place")
        elif stage == "GREEN_VERIFICATION":
            records = self.quality_run("green")
            require(not any(r.get("missing") and not r["passed"] for r in records),
                    "A required Java runtime is unavailable")
            require(not any(r.get("environment_failure") for r in records),
                    "Build environment or dependency resolution is blocked; inspect local evidence")
            if records and all(r["passed"] for r in records):
                self.data["verified_candidate"] = self.candidate_hash()
                self.data["exported_diff"] = self.artifact("candidate.diff", self.diff_text())
                self.state.move("FINAL_REVIEW", "Whitespace and every required check passed")
            else:
                self.stop_when_the_source_fails(records)
                self.correction(self.green_evidence(records), failing=self.failed_tests(records))
                # Kept so that the owner can have the same candidate built again without a model call.
                self.data["green_correction"] = {"candidate": self.candidate_hash()}
                self.state.save()
        else:
            require(self.data.get("verified_candidate") == self.candidate_hash(), "Quality evidence is stale")
            context = {"Candidate diff": self.diff_text(), "Quality results": self.quality_summary()}
            if self.security_review():
                security = self.data.get("security_final_review")
                if not security:
                    security = self.invoke("final-review", "security_reviewer", edited=True, context=context)
                    if security["verdict"] == "CHANGES_REQUIRED":
                        self.correction(self.read_artifact(security["artifact"]), tests=security.get("test_changes"),
                                        source="The final security review requires changes.")
                        return
                    require(security["verdict"] == "APPROVED", "Final security review requires more evidence")
                    self.data["security_final_review"] = security
                    self.state.save()
            result = self.invoke("final-review", "code_reviewer", edited=True, context=context)
            result["binding"].pop("stage")
            self.data["final_review"] = result
            if result["verdict"] == "APPROVED":
                self.state.move("FINAL_APPROVAL_REQUIRED", "Final independent review matches the verified diff")
            elif result["verdict"] == "CHANGES_REQUIRED":
                self.correction(self.read_artifact(result["artifact"]), tests=result.get("test_changes"),
                                source="The final review requires changes.")
            else:
                raise Blocked("Final review requires more evidence")
