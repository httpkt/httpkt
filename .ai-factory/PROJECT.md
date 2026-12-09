# Shared project instructions

Read [AGENTS.md](../AGENTS.md) for canonical repository facts, build commands and development conventions. Use the current source and POMs to resolve factual discrepancies. This file is canonical for factory governance. The task and handover specify the permitted stage, paths and deliverable.

- Preserve the owner's working tree, including staged, unstaged and untracked changes. Record the Git baseline and fingerprint before reviewing or making authorized edits. Stop the affected stage when they drift.
- One assigned writer at a time for implementation files in a worktree, including tests. Independent reviewers write only their designated reports during planning. Keep assignments self-contained and use local Markdown and JSON.
- The human owner prioritizes work, approves implementation plans and architecture decisions, authorizes Git mutations and approves releases. Record approvals against the exact plan or diff. An approval the owner hands to one command with `--auto` goes through the same checks, is recorded as automatic with that command, and ends in a local commit: merging stays with the owner. Keep read-only Git inspection available for evidence.
- Keep the modules independently consumable. Follow the [architecture](policies/architecture.md), [quality](policies/quality.md), [security](policies/security.md) and [cost](policies/cost.md) policies. Use deterministic tools for executable claims.
- Place raw logs, patches, temporary state and machine results under ignored `.ai-factory/local/` or a private directory outside the repository. Per-run local reports and evidence have ignore rules in [.gitignore](.gitignore). Keep credentials and real request data out of factory files altogether. Check ignore rules before staging any approved artifact.

The controller applies validated proposals only inside candidate snapshots and enforces each task's approval and role boundaries.
