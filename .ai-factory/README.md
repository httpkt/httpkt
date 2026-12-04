# AI Software Factory (preview)

Describe a change in one sentence. AI agents on your own subscriptions write the tests and the code, Maven proves that it works, and you approve each step at the terminal. Nothing touches your code until you apply the result yourself.

The factory is a development tool for this repository. It is not part of the published httpkt jars, and you do not need it to use the library.

## Quick start

Run these from the repository root.

**1. Check your machine**

```sh
./factory setup
```

It tells you what is installed and what is missing, and offers to write your personal settings. Nothing is installed or written without a yes.

**2. Describe what you want**

```sh
./factory new feature "Support HTTP HEAD requests"
```

This registers a task and prints its ID, `F001` in a fresh clone. No model is called yet.

**3. Follow the `Next` line**

```sh
./factory status
```

Every command ends with a `Next` line holding the exact command to run next, including the flags this machine needs. Keep following it. The factory stops and asks whenever something needs your approval, and only the word `APPROVE` typed by you approves.

### The whole flow

This is what the `Next` lines take you through:

```sh
./factory refine F001     # one model call: your sentence becomes a specification
./factory show F001       # read the specification
./factory approve F001    # explains what you approve, then asks
./factory run F001        # plan, review, tests, code, build checks; asks at each approval
./factory diff F001       # the finished change, for you to read
git apply .ai-factory/local/F001/candidate.diff   # only when you want it
```

**Required:** Python 3.11+, Git, Maven, JDK 11 and 21, and at least one signed-in official CLI (`codex`, `claude` or `agy`). macOS and Linux terminals work directly; Windows contributors can use WSL.

**Recommended:** [Glow](https://github.com/charmbracelet/glow) for Markdown, [Delta](https://github.com/dandavison/delta) for diffs, [Bat](https://github.com/sharkdp/bat) for highlighting. The factory works without them and never installs anything unasked.

```sh
brew install glow git-delta bat
```

`./factory doctor` shows what is installed and what is missing, required and recommended apart.

## Commands

| Command | What it does |
| --- | --- |
| `setup`, `doctor [--json]` | Check tools, providers and configuration. `setup` can create your personal settings and offers to install the display tools, each only after a yes. |
| `list [--json]` | All tasks, one line each, generated from the task registrations and their saved state. |
| `status [ID] [--verbose] [--json]` | Where each task is, why it stopped, what is waiting for your approval, and the exact next command. |
| `new KIND "description"`, `intake FILE [--kind KIND]` | Register a feature, bug, improvement, security task, refactor or docs task. Optional `--priority P0`–`P3` and repeatable `--depends-on ID`. No model is called. |
| `refine ID [--provider NAME] [--pipeline NAME]` | Check the request against the repository and write the canonical specification. |
| `show ID [--plan] [--verbose] [--json]` | The task's status and its specification, or with `--plan` the current plan. |
| `approve ID [--baseline] [--verbose]` | Explain what is being approved and why, then ask. Only the word `APPROVE` typed at the terminal approves. |
| `run ID`, `resume ID` | Execute or continue the pipeline. `--provider NAME [--model NAME]` moves the remaining model stages to another signed-in provider, `--dry-run` only looks, `--non-interactive` stops at approval boundaries, `--retry-agent` asks for a fresh result. |
| `diff ID [--side-by-side] [--stat] [--json]` | The candidate's actual changes with files and line counts. Redirected, it prints exactly the patch. |
| `report ID [--verbose] [--json]` | Progress, changes, model calls, build checks, approvals and history as one document. |
| `run-all --dry-run`, `run-all --priority P1` | Inspect or process tasks sequentially, with dependency checks. A pending approval or unusable task stops the batch. |
| `plan ID`, `review-plan ID` | Use the planning or review stages separately. |
| `models [--pipeline NAME] [--catalog]` | Configured models per role. Catalog checks use provider metadata without inference. |
| `pause ID`, `cancel ID` | Mark an idle task checkpoint. |
| `backlog` | The historical findings R1–R12 and the task list. `show R1`–`show R12` print one finding. |

`./factory` in the repository root forwards to `scripts/factory`, and `python3 scripts/factory.py` is equivalent.

`--verbose` adds hashes, paths and timings. `--json` prints one JSON document and nothing else. Output that is redirected or piped is plain text: no colours, no pager, no display tools.

## Approvals

There are four, and each screen says what you approve, why, what earlier approvals are kept, and what happens next:

| Approval | When | What it covers |
| --- | --- | --- |
| Scope | After refinement | The specification, the files that may change, risk, pipeline and review independence |
| Plan | After independent plan review | The exact reviewed plan |
| Final | After the build checks and final review | The exact verified candidate diff |
| New baseline | When the source, the specification or the factory rules changed after an approval | The current working tree as the new starting point. Lists what changed, keeps the refined specification, resets earlier approvals of that task |

The text you read is built from the same identity that is stored with the approval. `--verbose` prints that identity as well. Nothing approves on your behalf, and approving the final candidate does not apply it: use `./factory diff ID` and `git apply` when you want the change.

### What invalidates an approval

A changed source file in scope, a changed specification, a changed policy or instruction file, changed gate or scope configuration, and a change to the controller modules that enforce them (`core.py`, `providers.py`, `quality.py`, `intake.py`, `rules.py`). Stage sequencing, prompts, the CLI, how output looks (`display.py`, `views.py`, `onboarding.py`, the `[display]` settings), timeouts and the provider or model behind a role are outside: fixing the controller, changing the presentation or switching provider does not restart a task. After a new approval of an unchanged task, earlier agent deliverables are reused, and `status` counts them as avoided model calls.

## Personal settings

`./factory setup` asks which signed-in providers you use and writes `factory.local.toml` (gitignored) after showing it to you. With fewer than three providers it moves the other roles to one you have and switches the affected pipelines to separate review sessions, which it says plainly and every scope approval repeats. It never rewrites an existing file. [factory.local.example.toml](factory.local.example.toml) shows the same settings for editing by hand: executable paths, models per role, JDK homes.

Subscription use is confirmed either once in that file (`subscription_confirmed = true`, which `setup` writes only after an explicit yes) or per command with `--subscription-only`. Claude additionally needs `--authorize-claude`, or `--provider claude` for the task. The `Next` line already contains the flags that apply. No local setting grants employer-account authorization, and no token or account identifier belongs in any factory file.

### Display

`[display]` in [factory.toml](factory.toml) sets `markdown`, `diff`, `syntax_highlighting`, `theme` and `width`, all `auto` by default. `auto` leaves theme and width to each tool and the terminal. If that gives poor contrast, set `theme = "light"` or `"dark"`, or export `FACTORY_THEME=light` for your own shell. `NO_COLOR=1` turns the tools off. The factory changes no global Git or terminal configuration.

## When a provider runs out of quota

The factory saves the checkpoint, stays on subscription usage and prints the command to continue:

```sh
./factory resume F001 --provider claude
```

The remaining model stages of F001 then run on Claude. The interrupted stage starts again, completed stages and approvals are kept, and the next `resume` remembers the choice. Add `--model NAME` for a model other than the provider's `default_model` in [factory.toml](factory.toml). A pipeline with `independence = "provider"` refuses a switch that would give a writer and its reviewer the same provider, before any model is called.

## Profiles and costs

The public defaults use Codex medium for ordinary implementation, Gemini Carbon Medium for test design, Hydrogen Medium for test implementation, and Claude for independent architecture and final review. Use `fast` for low risk, `standard` for ordinary changes, `security` for adversarial cases and an additional security review, or `deep` for larger changes and consolidation. Overrides in `[pipelines.NAME.assign]` select roles, and `[roles.NAME]` / `[pipelines.NAME.overrides.ROLE]` set provider, model and effort. A pipeline may explicitly choose `independence = "session"` to use fewer providers. This gives separate review sessions. It does not give cross-provider review. The owner sees the mode at approval.

Provider scope and availability are verified with their official CLI capabilities where exposed. API keys, alternate gateways and paid fallback are excluded. Model names and provider billing choices never fall back silently. [Cost policy](policies/cost.md)

## Where things are

| Path | Content | In Git |
| --- | --- | --- |
| `factory` | Entry point in the repository root | yes |
| `.ai-factory/factory.toml`, `README.md`, `policies/`, `agents/`, `PROJECT.md`, `WORKFLOW.md` | Shared configuration, rules and role instructions | yes |
| `.ai-factory/factory.local.toml` | Your personal settings | no |
| `.ai-factory/local/tasks/ID/SPEC.md` | The one canonical specification of a task | no |
| `.ai-factory/local/ID/` | State, agent reports, build evidence, `candidate.diff`, `REPORT.md` | no |
| `scripts/factory.py`, `scripts/httpkt_factory/`, `scripts/factory_tests/` | The controller and its tests | yes |

See [architecture](../docs/architecture/AI-FACTORY-ARCHITECTURE.md) for state and security, and the [publication manifest](../docs/assessments/AI-FACTORY-PUBLICATION.md) for local and public files.
