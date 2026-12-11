# Factory implementation and evidence

> Historical document. For the current Factory, read [AI-FACTORY-ARCHITECTURE.md](../architecture/AI-FACTORY-ARCHITECTURE.md) and [.ai-factory/README.md](../../.ai-factory/README.md).

The AI Software Factory is introduced as a preview with httpkt 1.1.2. This report states what was built, what was verified and how, and what is not verified yet. Task state, approval records and candidates stay local and are not part of the repository.

## What was built

| Step | Content |
| --- | --- |
| Pilot | A manual multi-agent run on one finding from the technical review: redaction of the DSL response string (R10). Task, plan, independent architecture and test reviews, consolidated plan. |
| Controller | A dependency-free Python controller: state machine, checkpoints, provider adapters for Codex, Claude and Gemini, Maven RED and GREEN checks, approval at the terminal. |
| Intake | `new`, `intake` and `refine`, one canonical specification per task, compact `before`/`after` edits, reuse of saved agent results, pipelines (`fast`, `standard`, `security`, `deep`) and `run-all`. |
| Robustness | Provider and model switch per task, a policy hash limited to the modules that enforce the rules, bounded recovery when new tests fail for the wrong reason, `./factory` in the repository root. |
| Readability | Readable status and approvals, `setup`, `doctor`, `list`, `diff`, `show --plan`, `report`, `--verbose` and `--json`, optional Glow, Delta and Bat. |

## Verification

**Factory tests.** `python3 -B -m unittest discover -s scripts/factory_tests` passes **114 tests**, in the working checkout and in a clean copy of the public files without `.ai-factory/local/`, `.ai-factory/runs/` or `factory.local.toml`. The tests use fake providers and make no model call.

| Test class | Tests | Covers |
| --- | ---: | --- |
| `test_factory.ConfigAndAdaptersTest` | 9 | Configuration, adapter commands, environment filtering, redaction |
| `test_factory.VerificationTest` | 4 | Surefire parsing, RED and GREEN |
| `test_factory.WorkflowTest` | 15 | State machine, approvals, drift, snapshots |
| `test_intake.PhaseThreeTest` | 22 | Intake, refinement, compact edits, reuse, batches |
| `test_resilience.ProviderSwitchTest` | 5 | Provider switch and quota stops |
| `test_resilience.PolicyScopeTest` | 4 | What is inside and outside the policy hash |
| `test_resilience.RedRecoveryTest` | 6 | Bounded RED correction |
| `test_presentation.DisplayTest` | 13 | Tool detection, fallback, theme, width |
| `test_presentation.ApprovalTest` | 8 | Approval summaries and bindings, declined approvals, new baseline |
| `test_presentation.StatusTest` | 8 | Status, next command, task list, reused results |
| `test_presentation.CandidateTest` | 7 | Diff, line counts, report |
| `test_presentation.CleanOutputTest` | 4 | Clean JSON, unchanged state, policy hash |
| `test_presentation.OnboardingTest` | 9 | `doctor`, `setup`, consent |

**Live run, completed.** R10 ran through the whole pipeline with real providers on the first controller version: tests by Gemini, implementation by Codex, final review by Claude, three owner approvals. The response redaction fix in 1.1.2 is that candidate. It was applied with `git apply`, and the library gates were run again on the result: 147 reactor tests on Java 21 and on Java 11, and nine packaged consumer tests on Java 21.

**Live run, partial.** A second task ran with real providers through refinement, planning, plan review and test writing. It stopped at the RED check and exposed four contract faults between the controller and its prompts. All four were fixed with regression tests. The task has not been completed.

## Observed execution baseline

| Pilot step | Elapsed time | Observed activity |
| --- | ---: | --- |
| Gemini test writing | 784.3 s | 15 tool read events, including one failed read; provider reported 133,234 input tokens and 67,038 output tokens |
| Codex implementation | 473.0 s | Eight command-execution events; provider reported 691,403 input tokens, 598,144 cached input tokens and 22,079 output tokens |
| Final independent review | 151.5 s | Completed with an approved verdict |

These are records of different roles on one run. They do not isolate model speed. The old test prompt was reconstructed at 43,249 UTF-8 bytes from its bound inputs. An offline reconstruction of the equivalent focused test prompt with compact requirements and test strategy measured **7,323 bytes**, about 83% smaller. The old test delivery returned a 62,204-byte complete file. The recovered unified diff was 11,239 bytes, about 82% smaller, for the same three tests. These are reproducible payload measurements, not a live latency benchmark.

## Not verified

- No task has run from intake to final approval on the current controller with real providers. The provider switch, the RED recovery and the new approval screens are covered by tests with fake providers only.
- The suite has run on macOS only. CI runs the library build and does not run the factory tests.
- Interactive `setup`, including the offer to install the display tools, is tested with scripted answers only.
- A configuration with Gemini as the only provider has not been run.

## Known limitations

- **Maven only.** The build checks validate fixed Maven arguments and read Surefire reports. Gradle and other build tools are not supported.
- **Project specific.** Module names and the workspace scope are those of this repository, and the `.ai-factory/` location is fixed.
- **macOS and Linux.** Approval reads from `/dev/tty` and locking uses `flock`. Windows needs WSL.
- **Approval needs a terminal.** Without a controlling terminal an approval is refused, so a run started from a tool without one stops at each approval boundary.
- **Display settings are shared.** `[display]` is read from `factory.toml` only. `FACTORY_THEME` and `NO_COLOR` are the per-user overrides.
- **One provider for a switched task.** `--provider` moves all remaining model stages of a task. A pipeline that requires cross-provider review refuses a switch that would give a writer and its reviewer the same provider.
- **Coarse drift message.** When the rules change, the new-baseline screen says so without naming the file.
- **Applied candidates are not tracked.** A completed task keeps offering its diff after you have applied and committed it.
- **No version command.** The factory follows the library's version and has no `--version`.
- **Not a sandbox.** Isolation is by files and workflow. Generated Maven tests run with the user's permissions.

Use the [Quick Start](../../.ai-factory/README.md) to get started, the [architecture](../architecture/AI-FACTORY-ARCHITECTURE.md) for state and security, and the [publication notes](AI-FACTORY-PUBLICATION.md) for what is public and what stays local.
