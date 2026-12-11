# Local factory architecture

> History. The tool described here is now [Verrun](https://github.com/verrun-dev/verrun) and has its own repository. This document describes it as it was inside httpkt, under its earlier name and paths.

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

There are two pipelines, `fast` and `standard`. A pipeline is only the steps a task goes through: provider, model and effort belong to the role (`[roles.NAME]`) and are the same in both, and `load_config` refuses a pipeline that sets them. Work whose refinement settles on security or deep risk must use a pipeline with a plan stage, and `Rules.security_review` then adds the security reviewer to the plan reviews and to the final review. The risk is part of what the scope approval binds, and the final approval requires the security review of the exact candidate, so the review cannot be dropped by choosing a pipeline.

## Modules

| Module | Responsibility | In the policy hash |
| --- | --- | --- |
| `core.py` | Configuration, source identity, snapshots, task state, the transition table, locking | yes |
| `rules.py` | Policy hash, drift detection, approval bindings, validation of agent results | yes |
| `intake.py` | Task registration, the canonical specification, validation of refinements and scoped edits | yes |
| `providers.py` | Command construction for the official CLIs, environment filtering, redaction, subscription checks | yes |
| `quality.py` | Runs the RED command and the GREEN checks the project configured in `[quality]`, and reads their JUnit XML | yes |
| `classification.py` | Which files are production code, tests and documentation, from `[classification]` in `factory.toml` | yes |
| `workflow.py` | Stage sequencing, prompts, model selection, reuse of saved results, bounded RED correction | no |
| `views.py` | Status, the next command, approval summaries and the report, built from saved state | no |
| `display.py` | Optional rendering through Glow, Delta and Bat, with plain text as the fallback | no |
| `onboarding.py` | `doctor`, `setup` and `models` | no |
| `initialize.py` | `init`: which repository a command works on (the checkout the owner stands in, also when it is another checkout of the engine's own repository), discovery without a model, the personal settings file, document drafts | no |
| `prompts.py` | Reads the engine's own prompt files in `scripts/factory_engine/prompts/` and fills in their placeholders. The repository of a task holds none | no (the prompt files are) |
| `unittest_junit.py` | Standalone standard-library runner: `unittest` tests to JUnit XML, started with the project's own Python as `{engine_unittest_junit}` | yes |
| `metrics.py` | Token usage, the identity of the running controller code and the measurements of a task | no |
| `timing.py` | Active time and waiting time of a task | no |
| `worktree.py` | The candidate as a Git worktree for an IDE | no |
| `commit.py` | The approved candidate as one local commit on its own branch, built in a temporary index | no |
| `scripts/factory.py` | Argument parsing and command routing | no |

## State and approvals

Task state and proposed work are isolated by task ID. A candidate is a diff. The controller writes scoped edits only into a fresh snapshot of the task's baseline and never into the working tree, and it never executes a command supplied by a model. Bringing an approved candidate into the repository is a separate step the owner asks for: `./factory commit ID`, described below, or a manual `git apply`.

Only an answer typed at the controlling terminal approves a step: `y`, `yes` or `approve` in any letter case, while Enter, `n` and anything else decline. The question is read from the terminal device, so no pipe, script or agent can answer, and input typed before the question was shown is discarded. Each approval is stored with a binding to the baseline commit, a fingerprint of the files in `[workspace]`, the specification and the policy hash. The policy hash covers the seven modules marked above, the engine's prompt files, `PROJECT.md`, `WORKFLOW.md`, the policy and role instruction files, and the gate and scope settings in `factory.toml`. When any bound value changes, the task's approvals are cleared and the owner is asked for a new baseline. Stage sequencing, the CLI, presentation, timeouts and the provider or model behind a role are outside the hash, so changing them does not restart a task.

The engine owns defaults in `scripts/factory_engine/defaults/`. `factory.toml` there holds the providers, roles, pipelines, `[budget]` and `[factory]`; `load_config` lays the project's `factory.toml` over it table by table and the owner's `factory.local.toml` over that, and the hash takes the settings in effect, wherever they came from. A project adds only `[quality]`, `[workspace]` and `[classification]`. The Markdown files there are generic versions of `PROJECT.md`, `WORKFLOW.md`, the four policies and the role instructions. `core.project_document` uses a project's own file when it has one and the engine's otherwise, and an approval records a default as `engine:defaults/<name>`, so replacing a default with a project file, or the other way round, needs a new approval.

The approval text is built from the binding that is stored. If the source no longer matches, no approval is offered.

## Agents and evidence

Agents read a snapshot that omits Git metadata and ignored private state. A context manifest records relevant paths and fingerprints once, and agents must justify further targeted reads. Writer results contain exact anchors and short replacements. The controller rejects ambiguous hunks and edits outside the approved scope.

RED requires an actual marked assertion failure in the new tests, read from JUnit XML. If the tests fail for another reason, the test writer gets a bounded number of corrections. GREEN runs the checks listed in `[[quality.checks]]` and a whitespace check on every changed file. The controller has no build tool built in: each check is a program with its arguments, the reports it must leave and, where it needs one, its JDK. For httpkt that is the reactor on Java 21 and Java 11 and the packaged Kotlin consumers, which need the jars the Java 21 build made and run while Java 11 builds a copy. A group of reports without one run test never passes. A check may only write in the folders `build_directories` names; for httpkt that is `target`. All of it is local work and no model call.

The consumer tests need the jars their own JDK has just built, and the next build would clean those away. So Java 11 builds a copy of the candidate while the consumer tests run, and that copy is held to the same two rules as the candidate's workspace: no source file changed, nothing written outside build output. A build that fails is not repeated on the next Java version. That version is recorded as not run with the reason, and the candidate goes back for correction on the evidence of the build that failed. Every check runs again on the corrected candidate.

The consumer tests resolve from a private Maven repository inside the workspace, so nothing installed locally can mask a regression. Released dependencies from others are kept between tasks in `.ai-factory/local/cache/consumers` and used only for what the private repository lacks. The project's own artifacts, built or published, snapshots and repository metadata never enter that cache, and it is written only after a run where every consumer mode passed. Delete the folder at any time: the next run downloads again.

A saved agent result is reused only when the binding, model, prompt digest, result schema and allowed scope are all unchanged. A missing or invalid artifact does not grant approval.

## Model calls and the owner's yes

No model call starts without an answer from the owner that named it. `new` at a terminal shows the one refinement call and asks. The scope approval lists `Workflow.planned_calls()`: the calls from there to the final approval when nothing has to be done twice. Approving stores them per stage in the task state (`model_calls`), next to the approval and outside its binding, so the approval rules in `rules.py` are unchanged.

`Workflow.spend()` runs before every call that is not replayed from a saved result. A call whose stage has no approved call left is put to the owner through `Workflow.more_calls`, with the reason: the first line of the build evidence, of the refusal, or of where the correction comes from. A correction changes the candidate, so the final review it leads to is part of the same question. A plan revision is asked the same way: the `consolidate` call and the `rereview` calls it makes necessary are one question. Without a yes, or without a terminal, `Unauthorized` is raised and the task goes to `PAUSED` at its checkpoint; `resume` asks again. Reviews that run side by side are counted before their threads start, so a question never comes from two threads. Refinement is not counted: it is asked for by name, before there is a scope.

`--auto` gives the owner's approvals for one command to the controller: the scope, the plan and the final candidate are approved automatically after the same checks, and the task ends in a local commit on `factory/<ID>`, never a merge or a push. Without `--max-calls` it takes one round of extra calls by itself, one plan revision with its reviews or one correction with its final review, and a second round waits for a person. `--max-calls N` replaces that rule with a hard total for the task. It stops for a person at risk `deep`, a specification that is not ready, a changed source, a blocked build and a review that needs more evidence; risk `security` is approved automatically and keeps its independent security review of the plan and the candidate.

A call is recorded in its `result.json` before it starts, marked unfinished, and the record is replaced when the call returns. `--max-calls` counts these records. A process killed while a model works therefore leaves a call that still counts and that the report shows as interrupted; the next `run` or `resume` says so, because the controller cannot tell whether the provider finished it.

Progress lines say what kind of work they report: `[MODEL]` for a model call, with role, provider, model and purpose before it and verdict, seconds, changed files and the report path after it; `[CHECK]` for a configured build check; `[FACTORY]` for everything else the controller does. The result line is built from the saved answer. Building, testing, parsing reports, Git, status, reports and cleanup call no model, and `test_local_work.py` holds them to that.

## Providers

The controller supports only signed-in official clients on existing subscriptions: Codex, Claude and Gemini through Antigravity. The budget section must be zero or the configuration does not load. API keys are removed from agent environments, logs are redacted, and nothing falls back to paid usage. Claude use needs the owner's consent for the checkout: `claude_authorized = true` in the personal `factory.local.toml`, which `./factory setup` saves after an explicit yes. Without it, `--authorize-claude` or a yes at the terminal allows Claude for that one command. The shared `factory.toml` cannot give consent.

Pipelines require by default that a writer and its reviewer run on different providers. A pipeline may opt into separate review sessions on one provider. That is not cross-provider review, and every scope approval shows which mode applies. When a provider runs out of quota, the checkpoint is kept and `resume --provider NAME` moves the remaining model stages of that task. Nothing switches by itself.

To add a provider, implement its command construction, authentication check, output parser and fake tests, then add an explicit configuration schema.

## Presentation

Output for people goes through `views.py` and `display.py`. Glow, Delta and Bat are used only when they are installed and the output is an interactive terminal. Redirected output, `--json`, `NO_COLOR` and `TERM=dumb` give plain text. The factory installs nothing unasked and changes no global Git or terminal configuration.

A candidate exists only in the task state, so an editor does not show it as a change. For review in an editor, `scripts/factory.py` writes read-only copies of the changed files to `.ai-factory/local/ID/review/before` and `review/after` and starts the owner's chosen viewer on the two folders: IntelliJ IDEA's own folder comparison, `code --diff` per file for VS Code, or a custom command. The factory renders nothing itself and requires no editor; the terminal diff remains the default. The copies are views. The candidate hash, the exported diff and every approval binding are computed from the task state, so editing a copy cannot change what was verified or what is approved. The viewer is offered before the final approval and is a `[display]` setting, outside the policy hash.

## Local commit

`scripts/factory_engine/commit.py` turns a completed task into one commit on the branch `factory/<ID>`. It reads the baseline commit and the candidate's files from the task state, builds the tree in a temporary index (`read-tree`, `hash-object`, `update-index --cacheinfo`, `write-tree`, `commit-tree`) and creates the branch with `update-ref`, which fails if the branch has appeared in the meantime. The working tree, the owner's index and the IDE worktree are neither read nor written.

Before anything is written it checks that the task is completed, that the archived final approval names the stored candidate, its exported diff, the baseline commit and a fingerprint the stored manifest still produces, and that every file of that manifest is what the baseline commit holds. The last check is what makes the commit the verified candidate: the build checks ran on the owner's working tree, and only when that was the commit itself is the commit plus the candidate what they ran on. An existing `factory/<ID>` counts as that commit only when its tip has the baseline commit as its one parent and holds exactly the candidate's files; anything else is refused and left alone. A candidate committed elsewhere is found by its `Factory-Candidate` trailer. The message is generated from the task, never by a model, and says who gave the final approval: the owner, or an automatic run with its command. Nothing is merged or pushed, and afterwards the IDE worktree is retired through the same check as its manual removal.

The module is outside the policy hash. The owner authorizes the Git mutation by typing the command and confirming it, or by answering `c` at the final approval.

## IDE worktree

The before and after folders hold only the changed files, which is enough to read a diff but gives an editor no project around them. With `worktree = "on"` in the personal `[display]` settings, `scripts/factory_engine/worktree.py` also writes the candidate into a Git worktree per task, in `../<repository>-factory/<ID>`, where an IDE shows it as ordinary local changes. The controller updates it between stages, after the source check, through one presentation hook in `workflow.py`.

The worktree is a projection of the candidate and never a source of it:

- The candidate remains the edit set in the task state. Snapshots for providers, the configured checks in their temporary copy, the candidate hash and every approval binding are unchanged. Nothing is read back from the worktree, and a failure to write it never stops a task.
- It is created as a detached checkout of `HEAD` and brought to the approved baseline, the owner's uncommitted and untracked source files included, as one local commit. The commit is on no branch, so nothing pushes it. The owner's working tree and its identity are not affected.
- The controller records the hash of every file it writes there. A file that differs from that record was changed by someone else: it is left alone, reported, and named at the final approval. Removal refuses while such files exist.
- After a new baseline the worktree is rebuilt, unless it holds such files.
- The module is outside the policy hash and outside the guarded modules. It is not a sandbox: providers get neither the folder nor Git access, and the build boundary is unchanged.

Making the worktree the place where the candidate lives and the gates run was considered and rejected: the candidate would then be a tree that an editor can change, every approval would have to be bound to a moving target, and the guarded core would have to be rewritten.

## Boundaries

These controls are file and workflow boundaries. They are not an OS security sandbox for arbitrary generated tests. The build checks are whatever the project configures in `[quality]`, each a program with its arguments that leaves JUnit XML: httpkt runs Maven with Surefire reports, and the Python fixture and the self-hosting profile run `unittest` through the engine's `unittest_junit.py`. Known limitations are listed in the [implementation report](../assessments/AI-FACTORY-IMPLEMENTATION-REPORT.md), and the [Quick Start](../../.ai-factory/README.md) contains setup and role examples.
