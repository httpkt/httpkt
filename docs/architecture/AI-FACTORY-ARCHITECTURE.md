# Local factory architecture

The AI Software Factory is a development tool in this repository. It is a preview, introduced with httpkt 1.1.2. It follows the library's version, has no release of its own and is not part of the published jars.

`./factory` in the repository root forwards to `scripts/factory`, which starts a standard-library Python controller (Python 3.11+). There is no service and no database: configuration is TOML, and task state is JSON under the ignored `.ai-factory/local/`.

```mermaid
flowchart LR
    Intake --> Refinement --> ScopeApproval --> Plan --> IndependentReview
    IndependentReview --> PlanApproval --> Tests --> Red[RED check]
    Red --> Implementation --> Green[GREEN checks] --> FinalReview --> FinalApproval
    ScopeApproval -. "fast: no plan stage" .-> Tests
```

A pipeline with `plan = false`, which is `fast`, goes from the approved specification straight to the tests. Tests, implementation and the final review then follow the specification's acceptance criteria and scope, the build checks and the final approval are the same, and the scope approval is the only approval before the final one. Refinement accepts such a pipeline for low risk only. Whether a pipeline plans is part of the policy hash and cannot be changed in a personal settings file.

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

Only an answer typed at the controlling terminal approves a step: `y`, `yes` or `approve` in any letter case, while Enter, `n` and anything else decline. The question is read from the terminal device, so no pipe, script or agent can answer, and input typed before the question was shown is discarded. Each approval is stored with a binding to the baseline commit, a fingerprint of the files in `[workspace]`, the specification and the policy hash. The policy hash covers the five modules marked above, `PROJECT.md`, `WORKFLOW.md`, the policy and role instruction files, and the gate and scope settings in `factory.toml`. When any bound value changes, the task's approvals are cleared and the owner is asked for a new baseline. Stage sequencing, prompts, the CLI, presentation, timeouts and the provider or model behind a role are outside the hash, so changing them does not restart a task.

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

A candidate exists only in the task state, so an editor does not show it as a change. For review in an editor, `scripts/factory.py` writes read-only copies of the changed files to `.ai-factory/local/ID/review/before` and `review/after` and starts the owner's chosen viewer on the two folders: IntelliJ IDEA's own folder comparison, `code --diff` per file for VS Code, or a custom command. The factory renders nothing itself and requires no editor; the terminal diff remains the default. The copies are views. The candidate hash, the exported diff and every approval binding are computed from the task state, so editing a copy cannot change what was verified or what is approved. The viewer is offered before the final approval and is a `[display]` setting, outside the policy hash.

## IDE worktree

The before and after folders hold only the changed files, which is enough to read a diff but gives an editor no project around them. With `worktree = "on"` in the personal `[display]` settings, `scripts/httpkt_factory/worktree.py` also writes the candidate into a Git worktree per task, in `../<repository>-factory/<ID>`, where an IDE shows it as ordinary local changes. The controller updates it between stages, after the source check, through one presentation hook in `workflow.py`.

The worktree is a projection of the candidate and never a source of it:

- The candidate remains the edit set in the task state. Snapshots for providers, the Maven gates in their temporary copy, the candidate hash and every approval binding are unchanged. Nothing is read back from the worktree, and a failure to write it never stops a task.
- It is created as a detached checkout of `HEAD` and brought to the approved baseline, the owner's uncommitted and untracked source files included, as one local commit. The commit is on no branch, so nothing pushes it. The owner's working tree and its identity are not affected.
- The controller records the hash of every file it writes there. A file that differs from that record was changed by someone else: it is left alone, reported, and named at the final approval. Removal refuses while such files exist.
- After a new baseline the worktree is rebuilt, unless it holds such files.
- The module is outside the policy hash and outside the guarded modules. It is not a sandbox: providers get neither the folder nor Git access, and the build boundary is unchanged.

Making the worktree the place where the candidate lives and the gates run was considered and rejected: the candidate would then be a tree that an editor can change, every approval would have to be bound to a moving target, and the guarded core would have to be rewritten.

## Boundaries

These controls are file and workflow boundaries. They are not an OS security sandbox for arbitrary generated Maven tests. The build checks are specific to Maven and Surefire. Known limitations are listed in the [implementation report](../assessments/AI-FACTORY-IMPLEMENTATION-REPORT.md), and the [Quick Start](../../.ai-factory/README.md) contains setup and role examples.
