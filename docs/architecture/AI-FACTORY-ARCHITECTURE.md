# Local factory architecture

The AI Software Factory is a development tool in this repository. It is a preview, introduced with httpkt 1.1.2. It follows the library's version, has no release of its own and is not part of the published jars.

`./factory` in the repository root forwards to `scripts/factory`, which starts a standard-library Python controller (Python 3.11+). There is no service and no database: configuration is TOML, and task state is JSON under the ignored `.ai-factory/local/`.

```mermaid
flowchart LR
    Intake --> Refinement --> ScopeApproval --> Plan --> IndependentReview
    IndependentReview --> PlanApproval --> Tests --> Red[RED check]
    Red --> Implementation --> Green[GREEN checks] --> FinalReview --> FinalApproval
```

## Modules

| Module | Responsibility | In the policy hash |
| --- | --- | --- |
| `core.py` | Configuration, source identity, snapshots, task state, the transition table, locking | yes |
| `rules.py` | Policy hash, drift detection, approval bindings, validation of agent results | yes |
| `intake.py` | Task registration, the canonical specification, validation of refinements and scoped edits | yes |
| `providers.py` | Command construction for the official CLIs, environment filtering, redaction, subscription checks | yes |
| `quality.py` | RED and GREEN checks through Maven and Surefire, the packaged consumer tests | yes |
| `workflow.py` | Stage sequencing, prompts, model selection, reuse of saved results, bounded RED correction | no |
| `views.py` | Status, the next command, approval summaries and the report, built from saved state | no |
| `display.py` | Optional rendering through Glow, Delta and Bat, with plain text as the fallback | no |
| `onboarding.py` | `doctor`, `setup` and `models` | no |
| `scripts/factory.py` | Argument parsing and command routing | no |

## State and approvals

Task state and proposed work are isolated by task ID. A candidate is a diff. The controller writes scoped edits only into a fresh snapshot of the task's baseline and never into the working tree, and it never executes a command supplied by a model. Applying an approved candidate is a separate, manual `git apply`.

Only the word `APPROVE` typed at the controlling terminal approves a step. Each approval is stored with a binding to the baseline commit, a fingerprint of the files in `[workspace]`, the specification and the policy hash. The policy hash covers the five modules marked above, `PROJECT.md`, `WORKFLOW.md`, the policy and role instruction files, and the gate and scope settings in `factory.toml`. When any bound value changes, the task's approvals are cleared and the owner is asked for a new baseline. Stage sequencing, prompts, the CLI, presentation, timeouts and the provider or model behind a role are outside the hash, so changing them does not restart a task.

The approval text is built from the binding that is stored. If the source no longer matches, no approval is offered.

## Agents and evidence

Agents read a snapshot that omits Git metadata and ignored private state. A context manifest records relevant paths and fingerprints once, and agents must justify further targeted reads. Writer results contain exact anchors and short replacements. The controller rejects ambiguous hunks and edits outside the approved scope.

RED requires an actual marked Surefire assertion failure in the new tests. If the tests fail for another reason, the test writer gets a bounded number of corrections. GREEN runs the reactor on Java 21 and Java 11, the packaged Kotlin consumers, and a whitespace check on every changed file.

A saved agent result is reused only when the binding, model, prompt digest, result schema and allowed scope are all unchanged. A missing or invalid artifact does not grant approval.

## Providers

The controller supports only signed-in official clients on existing subscriptions: Codex, Claude and Gemini through Antigravity. The budget section must be zero or the configuration does not load. API keys are removed from agent environments, logs are redacted, and nothing falls back to paid usage. Claude use requires consent per invocation.

Pipelines require by default that a writer and its reviewer run on different providers. A pipeline may opt into separate review sessions on one provider. That is not cross-provider review, and every scope approval shows which mode applies. When a provider runs out of quota, the checkpoint is kept and `resume --provider NAME` moves the remaining model stages of that task. Nothing switches by itself.

To add a provider, implement its command construction, authentication check, output parser and fake tests, then add an explicit configuration schema.

## Presentation

Output for people goes through `views.py` and `display.py`. Glow, Delta and Bat are used only when they are installed and the output is an interactive terminal. Redirected output, `--json`, `NO_COLOR` and `TERM=dumb` give plain text. The factory installs nothing unasked and changes no global Git or terminal configuration.

## Boundaries

These controls are file and workflow boundaries. They are not an OS security sandbox for arbitrary generated Maven tests. The build checks are specific to Maven and Surefire. Known limitations are listed in the [implementation report](../assessments/AI-FACTORY-IMPLEMENTATION-REPORT.md), and the [Quick Start](../../.ai-factory/README.md) contains setup and role examples.
