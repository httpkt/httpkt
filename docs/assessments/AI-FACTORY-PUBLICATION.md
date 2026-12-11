# Publication: what is public and what stays local

> Historical document. For the current Factory, read [AI-FACTORY-ARCHITECTURE.md](../architecture/AI-FACTORY-ARCHITECTURE.md) and [.ai-factory/README.md](../../.ai-factory/README.md).

## Strategy

The factory lives in the same repository as the library and follows its version. It is introduced as **AI Software Factory Preview in httpkt 1.1.2**. There is no separate factory version, no separate Git tag and no separate release. It is a development tool: it is not a Maven module, adds no dependency to either library module, and nothing from it is packaged into the published jars. Maven Central receives the two library artifacts only.

If the factory is later moved to a repository of its own, it can get its own versioning there.

## Commits

The work is split into four commits, so that the library changes can be read and reverted without the tool.

| Commit | Content | Files |
| --- | --- | ---: |
| `80ad6d5` Stabilize 1.1.2 | Jackson update, non-nullable JSON `null` handling in both modules, the packaged Kotlin consumer tests and their wiring in CI and the release script, with the documentation paired with those changes | 16 |
| `1db912a` Response redaction (R10) | The owner-approved factory candidate, applied unchanged: the response diagnostic string, three regression tests and the matching documentation | 5 |
| `3712cfb` Factory preview | Launcher, controller, tests, shared configuration, policies, role instructions and templates | 42 |
| Documentation | This file, the architecture, the implementation report, and the entries in the root `README.md` and `CHANGELOG.md` | 5 |

## Public files

| Area | Paths |
| --- | --- |
| Entry points | `factory`, `scripts/factory`, `scripts/factory.py` |
| Controller | `scripts/httpkt_factory/`: `__init__.py`, `core.py`, `rules.py`, `intake.py`, `providers.py`, `quality.py`, `workflow.py`, `views.py`, `display.py`, `onboarding.py` |
| Tests | `scripts/factory_tests/`: `test_factory.py`, `test_intake.py`, `test_resilience.py`, `test_presentation.py` |
| Shared configuration | `.ai-factory/factory.toml`, `.ai-factory/factory.local.example.toml` |
| Rules and instructions | `.ai-factory/PROJECT.md`, `.ai-factory/WORKFLOW.md`, `.ai-factory/policies/` (4 files), `.ai-factory/agents/` (7 files) |
| Backlog | `.ai-factory/BACKLOG.md` |
| Documentation | `.ai-factory/README.md`, `docs/architecture/AI-FACTORY-ARCHITECTURE.md`, `docs/assessments/AI-FACTORY-IMPLEMENTATION-REPORT.md`, this file |
| Agent entry file | `CLAUDE.md`, which imports `AGENTS.md` and `.ai-factory/PROJECT.md` |
| Ignore rules | `.gitignore`, `.ai-factory/.gitignore`, `scripts/.gitignore` |

## Local only

These paths are covered by the ignore rules and must stay out of Git.

| Path | Content |
| --- | --- |
| `.ai-factory/local/` | Task registrations and specifications, per-task state, approval records, agent reports and transcripts, build evidence, candidate patches, handovers |
| `.ai-factory/factory.local.toml` | Personal provider, model and JDK settings |
| `.ai-factory/runs/` | The original pilot tasks, plans and independent reports |
| `scripts/recover-r10.py` | A one-off recovery tool from the pilot |
| `HTTPKT-INDEPENDENT-TECHNICAL-REVIEW.md` | The full technical review draft |
| `__pycache__/`, `target/` | Generated |

No token, account identifier or private path belongs in any factory file, public or local.

## Before staging a factory change

Stage explicit paths and check `git status --short --ignored` first. Keep local approvals, raw agent responses, tool output, account status output and user-supplied specification text out of Git. A regex screen for credentials supplements reading the diff and does not replace it. The Kotlin fixture trees and the Python scanner tests contain synthetic data only.
