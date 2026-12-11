# Verrun

**Automate the work. Keep the control.**

Verrun (Verified Run) is a local-first AI software engineering orchestration tool with human governance, bounded model calls, verified tests, independent reviews and Git-native delivery. You describe a change in one sentence. Verrun proposes a scope, has AI agents write the tests and the change, runs your project's own build and test commands, has a separate model review the result, and ends with a commit on a local task branch that you merge yourself.

> **Preview, 0.1.0.** Verrun has been developed and tested on one Maven library and a Python example project. Expect rough edges elsewhere.

## What "local" means

Verrun runs on your machine and keeps all its state in your repository and beside it. The models do not run locally: Verrun starts the official command-line tools of providers you already subscribe to (`codex`, `claude`, `agy`), and those tools talk to their providers. Verrun uses no API keys, never reads or stores a provider's sign-in, and never falls back to paid API usage.

## Install

Verrun needs Python 3.11 or newer and Git, on macOS or Linux, and has no third-party Python dependencies. The packages below are planned for the first release and are not published yet.

```sh
brew install verrun/tap/verrun
```

```sh
pipx install verrun
```

```sh
uv tool install verrun
```

Until then, install from a source checkout with `pipx install .` or run `./verrun` from its top folder.

## Quick start

```sh
cd ~/git/my-project
verrun init
verrun new "Describe the change" --auto --max-calls 7
verrun status
verrun diff F001
```

- `init` reads the repository without running any of its commands. For a Maven project and for a Python project tested with `unittest` it proposes the build and test settings and writes them only after your yes at the terminal. It then offers `setup`, which checks your tools and provider sign-ins and saves your consents.
- `new ... --auto --max-calls 7` runs one task from description to local commit and stops when seven model calls are used. Without `--auto` you approve the scope and the final candidate yourself.
- The result is a commit on the branch `verrun/F001`. Verrun never merges and never pushes.

## What it guarantees

| | |
| --- | --- |
| Two pipelines | Fast for small, low-risk changes; Standard adds a reviewed plan |
| Hard budgets | A limit on model calls per task and a bounded number of correction rounds |
| Tests that ran | A new test must fail for the expected reason before the change and pass after it; the evidence is the test reports |
| Independent review | The reviewer is a separate model call that sees the diff and the build results; security-relevant changes get a security review |
| Approvals that bind | An approval covers one exact scope or candidate; when the source, the specification or the rules change, it no longer applies |
| Resumable | Every stage is checkpointed; a stopped run continues with one command |
| Git-native | Work happens in copies and optional worktrees; the outcome is a local commit on a task branch |

## What it does not do

No local model inference, no API-key mode, no automatic merge or push, no server, database or GUI. Build checks are proposed for Maven and Python `unittest` only; other projects write the roughly 25 lines of settings themselves, and Gradle, npm and pytest have no tested example.

## More

- [Guide](docs/guide.md): workflows, commands, approvals, settings.
- [Releasing](docs/RELEASING.md) and [moving from Factory](docs/MIGRATING.md), the name this tool had inside the httpkt repository.
- License: [Apache 2.0](LICENSE).
