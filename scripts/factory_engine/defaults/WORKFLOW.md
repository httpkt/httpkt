# Workflow

A request becomes a specification. Refinement reads a bounded set of Git changes, history and source and test
excerpts, and proposes scope, verification, risk and a pipeline. Only a ready specification can be approved;
duplicate, already-implemented and unclear requests stay visible and start nothing.

The owner approves the specification and its scope. If the specification or a file the refinement relied on changes
afterwards, the task returns for a new refinement. In a pipeline with a plan stage, independent reviewers assess the
same plan without seeing each other's results, a revised plan is reviewed again, and the owner approves the exact
plan.

The test writer adds independent tests. A behavior gap is shown first by the configured RED check: the task's
regression test fails on an assertion that carries the task's marker, against the unchanged production code. The
developer then changes only the approved production and documentation paths, never the tests. The configured build
checks (GREEN) verify the candidate, and verify it again after every correction. An independent final review and
the owner's approval are tied to the exact verified candidate. A local commit is the last step; merging stays with
the owner.

Agents work in separate read-only snapshots and return proposals; the controller applies them to a copy and runs
the checks. Corrections are limited in number, and every model call beyond the approved number needs the owner's
yes.
