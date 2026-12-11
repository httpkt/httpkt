# Shared project instructions

Read the repository's `AGENTS.md` and `README.md` for its facts, build commands and conventions. When they and the
code disagree, the current source and build configuration decide, and the drift is worth reporting. The task and
its handover name the permitted stage, paths and deliverable.

- Preserve the owner's working tree, including staged, unstaged and untracked changes.
- One writer at a time. Tests are written by the test writer, production code and documentation by the developer.
  Independent reviewers write only their own reports.
- The human owner prioritizes work, approves the scope, the plan and the final candidate, and decides every Git
  integration. An approval handed to one command with `--auto` goes through the same checks and ends in a local
  commit: merging stays with the owner.
- Follow the architecture, quality, security and cost policies under `.ai-factory/policies/`, or the engine's
  defaults where the project has none. Use deterministic tools for claims that can be executed.
- Logs, patches, temporary state and evidence stay under the ignored `.ai-factory/local/`. Credentials and real
  personal or request data stay out of every Factory file.
