"""Rules that decide whether earlier reviews and approvals still hold.

This module is part of the policy hash together with core.py, providers.py, quality.py and
intake.py: a change here invalidates approvals. Stage sequencing and prompts live in workflow.py,
which is deliberately outside the hash so that fixing the controller does not restart every task.
"""
import difflib
import json
from pathlib import Path
import re

from .core import INTERRUPTED, Blocked, identity, json_sha, now, profile, require, safe_path, sha
from .providers import SCHEMA, redact


PHASE1_FILES = {
    "task": "TASK.md", "plan": "PLAN.md", "handover": "HANDOVER.md",
    "architecture_review": "ARCHITECTURE-REVIEW.md", "test_plan": "TEST-PLAN.md",
    "consolidated": "CONSOLIDATED-PLAN.md", "implementation_handover": "IMPLEMENTATION-HANDOVER.md",
}
REVIEW_VERDICTS = {"APPROVED", "CHANGES_REQUIRED", "BLOCKED", "UNVERIFIED"}


def stage_verdicts(stage):
    """The verdicts a stage may return: reviews judge, every other stage delivers."""
    return REVIEW_VERDICTS if stage in {"review", "rereview", "final-review"} else {"DELIVERED"}


def phase1(root, task, source):
    pin = task["phase1"]
    directory = root / task["directory"]
    require((source["commit"], source["fingerprint"]) == (pin["commit"], pin["fingerprint"]),
            "R10 source differs from the verified Phase 1 baseline")
    contents = {}
    for key, name in PHASE1_FILES.items():
        path = safe_path(directory, name)
        require(path.is_file(), f"Missing Phase 1 artifact: {name}")
        data = path.read_bytes()
        require(sha(data) == pin[key], f"Phase 1 artifact hash mismatch: {name}")
        contents[key] = data.decode()
    shared = (pin["commit"], pin["fingerprint"], pin["task"], pin["plan"])
    for key in ("handover", "architecture_review", "test_plan", "consolidated"):
        require(all(value in contents[key] for value in shared), f"Inconsistent Phase 1 identities: {key}")
    require("**CHANGES_REQUIRED**" in contents["architecture_review"].split("## Verdict")[-1]
            and "**APPROVED**" in contents["test_plan"].split("### Verdict")[-1],
            "Inconsistent Phase 1 verdicts")
    require(all(pin[k] in contents["consolidated"] for k in ("architecture_review", "test_plan"))
            and pin["consolidated"] in contents["implementation_handover"], "Unpinned consolidation or handover")
    return contents


def marker_in_message(line, marker):
    """True when the marker sits inside a string literal, where an assertion message can carry it to Surefire."""
    return re.search(r'"[^"\n]*' + re.escape(marker) + r'[^"\n]*"', line) is not None


def validate_result(data, binding, stage, allowed):
    require(isinstance(data, dict) and set(data) == set(SCHEMA["required"]), "Missing or invalid agent deliverable")
    require(all(data.get(k) == v for k, v in binding.items()), "Agent deliverable identifies stale inputs")
    require(isinstance(data["report"], str) and data["report"].strip() and len(data["report"]) < 150_000,
            "Deliverable requires a bounded report")
    verdict = data["verdict"]
    require(isinstance(verdict, str) and verdict in stage_verdicts(stage), "Invalid agent verdict for this assignment")
    changes = data["changes"]
    require(isinstance(changes, list) and len(changes) <= len(allowed), "Unexpected file changes in deliverable")
    seen = set()
    for change in changes:
        require(isinstance(change, dict) and set(change) == {"path", "content"}, "Invalid proposed file")
        path, content = change["path"], change["content"]
        require(isinstance(path, str) and path in allowed and path not in seen, "Proposed file outside writer scope")
        require(isinstance(content, str) and content and "\0" not in content and len(content) < 400_000,
                "Proposed file must be bounded, nonempty UTF-8 text")
        seen.add(path)
    require(not allowed or changes, "Writer returned no file changes")

# Controller modules whose behavior an approval depends on: configuration and state rules, provider
# sandboxing, the build gates, scope validation, and this file.
GUARDED = ("core.py", "providers.py", "quality.py", "intake.py", "rules.py")
CONTROLLER = Path(__file__).resolve().parent


def guarded_sources(directory=None):
    directory = directory or CONTROLLER
    return {name: sha((directory / name).read_bytes()) for name in GUARDED}


class Rules:
    def policy_hash(self):
        """Identity of everything an approval relies on besides the source and the specification.

        Inside: the policy and instruction files, the gates and scope the configuration sets, and the
        controller modules that enforce them (GUARDED). Outside: stage sequencing, the CLI, which
        provider or model runs a role, and operational settings such as timeouts.
        """
        paths = [".ai-factory/PROJECT.md", ".ai-factory/WORKFLOW.md"]
        paths += [f".ai-factory/policies/{name}.md" for name in ("architecture", "quality", "security", "cost")]
        paths += sorted({f".ai-factory/{profile(self.cfg, self.pipeline, role)['instructions']}"
                         for role in self.cfg["roles"]})
        pipeline = self.cfg["pipelines"][self.pipeline]
        policy = {
            "budget": self.cfg["budget"],
            "quality": {k: v for k, v in self.cfg["quality"].items() if k != "jdk_homes"},
            "workspace": self.cfg["workspace"],
            "factory": {k: self.cfg["factory"][k] for k in ("require_human_approval", "max_correction_iterations")},
            "pipeline": {k: pipeline.get(k) for k in ("workflow", "independence", "extra_security_review",
                                                       "consolidate", "assign", "plan")},
        }
        if self.registered:
            policy["task"] = self.task
        return json_sha([policy, self.pipeline, guarded_sources(),
                         {name: sha(safe_path(self.root, name).read_bytes()) for name in paths}])

    def planned(self):
        """False for a pipeline without a plan stage. The approved specification, its acceptance criteria and
        its scope are then what tests, implementation and the final review follow, and the scope approval is
        the only approval before the final one."""
        return not self.registered or self.cfg["pipelines"][self.pipeline].get("plan", True)

    def security_review(self):
        """Whether an independent security reviewer also reads the plan and the final candidate.

        It follows the risk the refinement settled, which the scope approval binds, so security work needs no
        pipeline of its own. A retired pipeline configured with extra_security_review still has it for every task.
        """
        risk = (self.data.get("refinement") or {}).get("risk")
        return bool(self.registered and (self.cfg["pipelines"][self.pipeline].get("extra_security_review")
                                         or risk in {"security", "deep"}))

    def prepare(self, *, write=True):
        if self.data["stage"] == "COMPLETED":
            if "plan" in self.data:
                self.read_artifact(self.data["plan"])
            self.read_artifact(self.data["exported_diff"])
            require(self.data["approvals"]["final"]["binding"]["diff_hash"] == self.candidate_hash(),
                    "Archived final approval differs from its candidate")
            return
        try:
            current = identity(self.root, self.cfg)
            task_path = self.spec_path
            require(task_path.is_file(), "Task specification is missing")
            task_hash = sha(task_path.read_bytes())
            policy = self.policy_hash()
            if "baseline" in self.data:
                require(current == self.data["baseline"] and policy == self.data["policy_hash"],
                        "Source, task or factory policy drifted")
                pending = self.data.get("pending_refinement")
                if self.registered and pending:
                    require(not self.data["approvals"] and task_hash in
                            {self.data["task_hash"], pending["artifact"]["sha256"]},
                            "Specification changed during the refinement checkpoint")
                    if write:
                        self.finish_refinement(pending)
                    return
                require(task_hash == self.data["task_hash"], "Source, task or factory policy drifted")
                require(not self.data.get("stale"), "Run approve --baseline to establish a new approved baseline")
                if "plan" in self.data:
                    self.read_artifact(self.data["plan"])
                if "phase1" in self.task and not self.data.get("phase1_rebased"):
                    phase1(self.root, self.task, current)
                return
        except (Blocked, FileNotFoundError):
            if write and "baseline" in self.data and not self.data.get("stale"):
                self.artifact(f"history/{json_sha(self.data)}.json", json.dumps(self.data, indent=2))
                self.data["approvals"] = {}
                self.data["reviews"] = {}
                self.data["stale"] = True
                self.state.move("BLOCKED", "Identity drift invalidated reviews and approvals")
            raise
        self.data.update(baseline=current, task_hash=task_hash, policy_hash=policy)
        if "phase1" in self.task:
            imported = phase1(self.root, self.task, current)
            if write:
                self.data["plan"] = self.artifact("plans/phase1-consolidated.md", imported["consolidated"])
                self.data["phase1_import"] = {
                    "artifacts": {name: self.task["phase1"][key] for key, name in PHASE1_FILES.items()},
                    "original_verdicts": {"architect": "CHANGES_REQUIRED", "tester": "APPROVED"},
                    "imported_at": now(),
                }
                self.data["review_round"] = "rereview"
                self.state.move("PLAN_REVIEW", "Imported verified Phase 1 artifacts. Consolidated plan requires re-review.")
            else:
                self.data["stage"] = "PLAN_REVIEW"
                self.data["review_round"] = "rereview"
                self.data["plan"] = {"sha256": self.task["phase1"]["consolidated"],
                                     "path": self.task["directory"] + "/CONSOLIDATED-PLAN.md"}
        elif write:
            self.state.save()

    def candidate_hash(self):
        # A canonical digest of the exact edit set paired with the approved source identity.
        return json_sha({"baseline": self.data["baseline"]["fingerprint"], "edits": self.data["edits"]})

    def binding(self, *, diff=False):
        base = self.data["baseline"]
        return {"task_id": self.task["id"], "baseline_commit": base["commit"], "source_fingerprint": base["fingerprint"],
                "plan_hash": self.data.get("plan", {}).get("sha256"),
                "diff_hash": self.candidate_hash() if diff else None}

    def approval_value(self, kind):
        base = self.data["baseline"]
        value = {"baseline_commit": base["commit"], "source_fingerprint": base["fingerprint"],
                 "task_hash": self.data["task_hash"], "policy_hash": self.data["policy_hash"]}
        if self.registered:
            detail = self.data.get("refinement")
            require(detail and detail["outcome"] == "ready", "Refine to a ready specification before approval")
            value.update(risk=detail["risk"], pipeline=self.pipeline,
                         review_independence=self.cfg["pipelines"][self.pipeline].get("independence", "provider"),
                         scope={k: detail[k] for k in ("test_files", "implementation_files", "verification")})
        if kind != "baseline" and self.planned():
            value.update(plan_hash=self.data["plan"]["sha256"],
                         re_reviews={k: v["artifact"]["sha256"] for k, v in self.current_reviews(self.data.get("plan_review_round", "rereview")).items()})
        if kind == "final":
            if self.security_review():
                security = self.data["security_final_review"]
                require(security["binding"] == {**self.binding(diff=True), "stage": "final-review"}
                        and security["verdict"] == "APPROVED", "Final security review is stale")
                self.read_artifact(security["artifact"])
                value["security_review"] = security["artifact"]["sha256"]
            value.update(diff_hash=self.candidate_hash(), tested=self.data.get("verified_candidate"),
                         final_review=self.data["final_review"]["artifact"]["sha256"],
                         exported_diff=self.data["exported_diff"]["sha256"])
        return value

    def has_approval(self, kind):
        return self.data["approvals"].get(kind, {}).get("binding") == self.approval_value(kind)

    def approve(self, kind, confirm):
        if kind == "baseline" and self.data.get("stale"):
            replacement = identity(self.root, self.cfg)
            task_hash = sha(self.spec_path.read_bytes())
            if not self.refinement_current(replacement, task_hash):
                self.require_refinement()
                return False
            policy = self.policy_hash()
            if not confirm("new source baseline", {"baseline_commit": replacement["commit"],
                                                    "source_fingerprint": replacement["fingerprint"],
                                                    "task_hash": task_hash, "policy_hash": policy}):
                return False
            require(replacement == identity(self.root, self.cfg)
                    and task_hash == sha(self.spec_path.read_bytes())
                    and policy == self.policy_hash(), "Baseline changed during confirmation")
            # Preserve old artifacts and state before starting a new plan.
            self.artifact(f"history/{json_sha(self.data)}.json", json.dumps(self.data, indent=2))
            self.data.update(baseline=replacement, task_hash=task_hash, policy_hash=policy,
                             phase1_rebased=True, stale=False, reviews={}, approvals={}, edits={},
                             gates=[], corrections=0, plan_revisions=0, stage="REFINED" if self.registered else "BACKLOG")
            for key in ("plan", "final_review", "verified_candidate", "exported_diff", "resume_stage",
                        "correction_reason", "review_round", "red_feedback", "red_corrections"):
                self.data.pop(key, None)
            binding = self.approval_value("baseline")
            self.data["approvals"]["baseline"] = {"binding": binding, "at": now(), "actor": "terminal owner"}
            if self.registered:
                self.write_context()
            self.state.save()
            return True
        stage = self.data["stage"]
        if kind == "baseline":
            require(stage in {"BACKLOG", "REFINED", "PLAN_REVIEW", "PLAN_APPROVAL_REQUIRED"},
                    "Baseline approval is unavailable after implementation begins")
        if kind == "plan":
            require(stage == "PLAN_APPROVAL_REQUIRED", "Plan must pass independent re-review before approval")
            require(self.has_approval("baseline"), "Approve the source baseline first")
            reviews = self.current_reviews(self.data.get("plan_review_round", "rereview"))
            require(set(reviews) == set(self.review_roles()) and all(r["verdict"] == "APPROVED" for r in reviews.values()),
                    "Both re-review reports must approve the exact plan")
        if kind == "final":
            require(stage == "FINAL_APPROVAL_REQUIRED", "Final gates and independent review must finish first")
            require(self.has_approval("plan" if self.planned() else "baseline"),
                    "The approval the candidate was written under no longer applies")
            require(self.data.get("verified_candidate") == self.candidate_hash(), "Verified diff is stale")
            self.read_artifact(self.data["final_review"]["artifact"])
            require(self.read_artifact(self.data["exported_diff"]) == self.diff_text(), "Exported candidate diff is stale")
            require(self.data["final_review"]["binding"] == self.binding(diff=True)
                    and self.data["final_review"]["verdict"] == "APPROVED", "Final review is stale")
        binding = self.approval_value(kind)
        if not confirm(kind, binding):
            return False
        self.prepare()
        require(binding == self.approval_value(kind), "Approval subject changed during confirmation")
        self.data["approvals"][kind] = {"binding": binding, "at": now(), "actor": "terminal owner"}
        if kind == "plan":
            self.state.move("TEST_IMPLEMENTATION", "Owner approved the source and exact reviewed plan")
        elif kind == "final":
            self.state.move("COMPLETED", "Owner approved the verified candidate. The source checkout was not integrated.")
        else:
            self.state.save()
        return True

    def refinement_current(self, replacement, task_hash):
        """True when the refined spec and every file the refinement relied on are unchanged."""
        detail = self.data.get("refinement")
        if not self.registered:
            return True
        if not detail:
            return False  # nothing refined yet, so nothing to carry over: refine again
        paths = set(detail["paths"] + detail["test_files"] + detail["implementation_files"])
        before = self.data["baseline"]["manifest"]
        return task_hash == self.data["task_hash"] and all(
            before.get(path) == replacement["manifest"].get(path) for path in paths)

    def require_refinement(self):
        # Changed requirements or evidence: the old scope and risk must not be approved again.
        self.artifact(f"history/{json_sha(self.data)}.json", json.dumps(self.data, indent=2))
        for key in ("test_files", "implementation_files", "verification", "consumer_required",
                    "red_marker", "red_suite", "red"):
            self.task.pop(key, None)
        for key in ("baseline", "task_hash", "policy_hash", "refinement", "plan", "final_review",
                    "verified_candidate", "exported_diff", "resume_stage", "correction_reason", "review_round",
                    "red_feedback", "red_corrections"):
            self.data.pop(key, None)
        self.data.update(stale=False, reviews={}, approvals={}, edits={}, gates=[], corrections=0,
                         plan_revisions=0)
        note = "Specification, source or factory policy changed; run refine before approving scope"
        self.data["events"].append({"from": self.data["stage"], "to": "BACKLOG", "at": now(), "note": note})
        self.data["stage"] = "BACKLOG"
        self.state.save()
        print(f"[FACTORY] BACKLOG · {note}", flush=True)

    def apply(self, result, *, tests):
        proposed = {}
        for change in result["changes"]:
            name, contents = change["path"], change["content"]
            path = safe_path(self.root, name)
            actual = path.read_bytes() if path.exists() else b""
            before = self.data["edits"].get(name, actual.decode())
            require(before != contents, f"Proposed file has no changes: {name}")
            if tests:
                if self.task.get("verification", "red") == "red":
                    marker = self.task["red_marker"]
                    require(marker in contents, "Missing expected RED assertion marker")
                    require(all(marker_in_message(line, marker) for line in contents.splitlines() if marker in line),
                            f"Put {marker} in the assertion's failure message, not in a comment: "
                            "the RED gate reads it from the Surefire failure message")
                anchor = self.task.get("test_anchor")
                if anchor and before:
                    line = anchor + "\n"
                    require(before.count(line) == contents.count(line) == 1, "Test insertion anchor must remain unique")
                    prefix, suffix = before.split(line)
                    candidate, tail = contents.split(line)
                    require(candidate.startswith(prefix) and tail == suffix
                            and candidate[len(prefix):].strip().startswith("@Test"),
                            "Existing test lines must be preserved. Add tests immediately before the configured anchor.")
                elif before:
                    old = before.splitlines(keepends=True)
                    new = contents.splitlines(keepends=True)
                    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
                    require(all(op in {"insert", "equal"} for op, *_ in matcher.get_opcodes()),
                            "Test-first proposals may only add lines to existing test files")
            matcher = difflib.SequenceMatcher(None, before.splitlines(), contents.splitlines(), autojunk=False)
            additions = contents.splitlines()
            for op, _, _, start, end in matcher.get_opcodes():
                if op in {"insert", "replace"}:
                    for index in range(start, end):
                        require(redact(additions[index]) == additions[index],
                                f"Credential-shaped added line: {name}:{index + 1}")
            proposed[name] = contents
        require(proposed, "No applicable source changes")
        self.data["edits"].update(proposed)
        self.data.pop("verified_candidate", None)
        self.data.pop("final_review", None)
        self.data.pop("security_final_review", None)
        self.data["approvals"].pop("final", None)
