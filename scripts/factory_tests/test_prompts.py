"""The exact wording of every model prompt, pinned byte for byte by golden files.

compact_prompt builds the prompt for synthetic tasks in a scratch directory: no model, no network, no Git.
The role instructions and the specification are synthetic too, so the golden files hold the controller's
own wording and nothing that changes with the agent files. Each variant covers one branch of compact_prompt.
"""
import copy
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

from httpkt_factory.core import State
from httpkt_factory.workflow import Workflow

GOLDEN = Path(__file__).resolve().parent / "golden" / "prompts"
ROLES = ("refiner", "planner", "orchestrator", "architect", "tester", "test_writer", "developer", "code_reviewer")
CFG = {
    "default_pipeline": "standard",
    "pipelines": {"standard": {"workflow": "tdd"}, "fast": {"workflow": "tdd", "plan": False}},
    "providers": {"fake": {}},
    "roles": {role: {"provider": "fake", "model": "fake-model", "effort": "high",
                     "instructions": f"agents/golden-{role}.md"} for role in ROLES},
    "factory": {},
}
TEST_FILE = "httpkt-dsl/src/test/kotlin/io/github/httpkt/dsl/PathTest.kt"
PROD_FILE = "httpkt-dsl/src/main/kotlin/io/github/httpkt/dsl/Path.kt"
SPEC = "# F900 · Keep path encoding stable\n\n## Problem\n\nA synthetic specification.\n"
PLAN = "# Plan\n\n1. Add a regression test.\n2. Fix the encoder.\n"
FINDINGS = ["Path.kt:12 encodes spaces as +", "PathTest.kt:30 covers only ASCII"]


def refinement(**changes):
    detail = {"outcome": "ready", "risk": "normal", "pipeline": "standard", "verification": "red",
              "paths": ["README.md", PROD_FILE], "test_files": [TEST_FILE], "implementation_files": [PROD_FILE],
              "findings": FINDINGS, "red_suite": "io.github.httpkt.dsl.PathTest"}
    return {**detail, **changes}


GREEN = {"verification": "green"}
# name: (stage, role, pipeline, refinement or None, plan present, allowed, context)
VARIANTS = {
    "refine": ("refine", "refiner", "standard", None, False, (), {}),
    "plan": ("plan", "planner", "standard", refinement(), False, (), {}),
    "plan-without-refinement": ("plan", "planner", "standard", None, False, (), {}),
    "consolidate": ("consolidate", "orchestrator", "standard", refinement(), True, (),
                    {"Independent report architect": "Split the encoder.", "Independent report tester": "Add a case."}),
    "review": ("review", "architect", "standard", refinement(), True, (), {}),
    "rereview": ("rereview", "tester", "standard", refinement(), True, (), {}),
    "final-review": ("final-review", "code_reviewer", "standard", refinement(), True, (),
                     {"Candidate diff": "--- a/x\n+++ b/x\n", "Quality results": "GREEN passed"}),
    "final-review-test-route": ("final-review", "code_reviewer", "standard", refinement(**GREEN), True, (),
                                {"Candidate diff": "--- a/x\n+++ b/x\n", "Quality results": "GREEN passed"}),
    "final-review-without-plan-stage": ("final-review", "code_reviewer", "fast",
                                        refinement(pipeline="fast", risk="low", **GREEN), False, (), {}),
    "tests-red": ("tests", "test_writer", "standard", refinement(), True, (TEST_FILE,),
                  {"Independent test strategy": "Cover spaces and slashes."}),
    "tests-green-with-plan": ("tests", "test_writer", "standard", refinement(**GREEN), True, (TEST_FILE,), {}),
    "tests-green-without-plan-stage": ("tests", "test_writer", "fast",
                                       refinement(pipeline="fast", risk="low", findings=[], **GREEN), False,
                                       (TEST_FILE,), {}),
    "tests-security": ("tests", "test_writer", "standard", refinement(risk="security"), True, (TEST_FILE,), {}),
    "implement": ("implement", "developer", "standard", refinement(), True, (PROD_FILE,),
                  {"Approved test diff and candidate": "--- a/t\n+++ b/t\n", "Gate or review evidence summary": "[]"}),
    "implement-correction": ("correct", "developer", "standard", refinement(), True, (PROD_FILE,),
                             {"Approved test diff and candidate": "--- a/t\n+++ b/t\n",
                              "Gate or review evidence summary": "The final review requires changes.\n\nRename it.",
                              "A failing test may itself be wrong": "Never change production to satisfy it."}),
    "implement-without-findings": ("implement", "developer", "fast",
                                   refinement(pipeline="fast", risk="low", findings=[], **GREEN), False,
                                   (PROD_FILE,), {}),
}


class PromptFixture(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        # The public factory files, so prompt files that live there are found as in a checkout.
        shutil.copytree(ROOT / ".ai-factory", self.root / ".ai-factory",
                        ignore=shutil.ignore_patterns("local", "runs", "factory.local.toml"))
        for role in ROLES:
            (self.root / f".ai-factory/agents/golden-{role}.md").write_text(f"Synthetic instructions for {role}.\n")
        (self.root / "tasks/F900").mkdir(parents=True)
        (self.root / "tasks/F900/SPEC.md").write_text(SPEC)

    def flow(self, pipeline="standard", detail=None, plan=False, task=None):
        cfg = copy.deepcopy(CFG)
        task = task or {"id": "F900", "directory": "tasks/F900", "spec": "SPEC.md"}
        state = State(self.root / ".ai-factory/local/F900", task)
        state.data["pipeline"] = pipeline
        if detail:
            state.data["refinement"] = detail
        flow = Workflow(self.root, cfg, task, state, providers=None, quality=None)
        if plan:
            flow.data["plan"] = flow.artifact("plan.md", PLAN)
        return flow

    def render(self, name):
        stage, role, pipeline, detail, plan, allowed, context = VARIANTS[name]
        task = None
        if detail is None and stage != "refine":
            task = {"id": "F900", "directory": "tasks/F900", "spec": "SPEC.md",
                    "test_files": [TEST_FILE], "implementation_files": [PROD_FILE]}
        flow = self.flow(pipeline, detail, plan, task)
        binding = {"task_id": "F900", "baseline_commit": "0" * 40, "source_fingerprint": "f" * 64,
                   "plan_hash": flow.data.get("plan", {}).get("sha256"), "diff_hash": None, "stage": stage}
        return flow.compact_prompt(stage, role, binding, allowed, dict(context)).encode()


class GoldenPromptTest(PromptFixture):
    def test_every_variant_matches_its_golden_file_byte_for_byte(self):
        for name in VARIANTS:
            with self.subTest(variant=name):
                golden = GOLDEN / f"{name}.txt"
                self.assertTrue(golden.is_file(), f"missing golden file {golden.name}")
                self.assertEqual(self.render(name), golden.read_bytes())

    def test_every_golden_file_belongs_to_a_variant(self):
        self.assertEqual(sorted(path.stem for path in GOLDEN.glob("*.txt")), sorted(VARIANTS))

    def test_the_variants_reach_every_branch(self):
        prompts = {name: self.render(name).decode() for name in VARIANTS}
        expected = {
            "refine": "Recommend one pipeline.",
            "plan": "Refinement evidence: ",
            "consolidate": "Provide a focused plan",
            "review": "Review only this stage.",
            "final-review-test-route": "Set test_changes_required to true",
            "final-review-without-plan-stage": "This pipeline has no plan stage.",
            "tests-red": "Before the fix the new tests must fail",
            "tests-green-with-plan": "Write the tests the approved plan describes",
            "tests-green-without-plan-stage": "the specification's acceptance criteria call for",
            "tests-security": "Include adversarial regression cases",
            "implement": "Implement production or documentation only.",
            "implement-correction": "A failing test may itself be wrong:\n",
        }
        for name, text in expected.items():
            self.assertIn(text, prompts[name], name)
        self.assertNotIn("Set test_changes_required", prompts["final-review"])
        self.assertNotIn("Refinement evidence", prompts["implement-without-findings"])
        self.assertNotIn("Refinement evidence", prompts["plan-without-refinement"])
        self.assertIn("Current plan:\n", prompts["review"])


if __name__ == "__main__":
    unittest.main()
