# Plan: Factory as its own repository and installable tool

Status: phases 1 to 5 are done. Since 2026-12-11 the tool is [verrun-dev/verrun](https://github.com/verrun-dev/verrun), and the engine is no longer in this repository: paths below that start with `verrun/` or `scripts/factory` are in that repository or in this one's history. Phase 6, the first release, is described in that repository's `docs/RELEASING.md`. This document is kept as the record of the move.
Facts below were read from the code on `master` at `65f83d4` plus the branch `fix/factory-first-use`.

## Goal

A developer installs Factory once and uses it in any Git repository:

```sh
brew install <org>/tap/<name>      # or: pipx install <name>
cd ~/git/my-project
<name> init                        # offers to continue to setup
<name> new "Describe the change"
```

The project commits only `.ai-factory/factory.toml` (its checks, workspace and classification) and
`.ai-factory/.gitignore`. Prompts, role instructions, policies, providers, roles and pipelines live in the installed
engine. The acceptance criterion for the whole plan: **Factory works installed outside its own repository**, with
prompts, default settings, approval rules and the test runner intact, and the same policy hash for the same inputs.

## Where we are

| Area | State | Evidence |
| --- | --- | --- |
| Checks are configuration (`[quality]`), Maven and Python `unittest` | done | httpkt and the Python fixture run whole tasks in tests |
| Engine-owned prompts, default documents, default settings | done | `scripts/factory_engine/prompts/`, `defaults/` |
| Engine and target repository are separate | done | a stable engine runs on a candidate of itself (dry runs) |
| `factory` through a link on PATH; commands refuse outside Git | done | tests in `test_init.py` |
| Hints name the command as it was started; `doctor` and `models` work after `init` | done (phase 1) | `factory_engine/cli.py`, tests in `test_init.py` |
| `init` proposes a runnable `factory.toml`, written after a yes at a terminal | done (phase 2) | `factory_engine/proposal.py`, `test_proposal.py`; smoke-checked on a fresh clone of `httpkt-spring-boot-demo` |
| Test suite independent of httpkt | done (phase 3) | the suite reads `scripts/factory_tests/fixtures/` only and runs in a folder holding just the engine, its tests and fixtures; CI does that on every push. httpkt's own checks are in `scripts/httpkt_tests/` |
| Layout assumptions in code | done (phase 4) | the engine is the package `verrun/src/verrun`; identity and guarded hashes follow file content, and a test runs the same files from another folder |
| Installable package | done (phase 4) | `verrun/pyproject.toml`, command `verrun`, Python 3.11+, no runtime dependencies; wheel and sdist build, and the wheel runs a whole task outside the source tree. Homebrew: formula prepared, not published |
| Its own repository | done (phase 5) | `verrun-dev/verrun`, history and authorship kept; its CI passes on Linux and macOS, Python 3.11 and the newest, at `2330619`. This repository keeps `.verrun/` and a workflow that loads those settings in an installed Verrun |
| A real model run by someone other than the author | open | first self-hosted run not authorized yet |

The engine is about 8 300 lines of standard-library Python with no third-party dependency. The four mentions of
httpkt left in engine code are comments or names, not behaviour.

## Owner decisions, 2026-12-11

The product is **Verrun** (Verified Run). Tagline: Automate the work. Keep the control.

| What | Name |
| --- | --- |
| Command, Python package and module | `verrun` |
| Repository | `verrun/verrun`, if the organization can be had |
| Project folder and files | `.verrun/`, `verrun.toml`, `verrun.local.toml` |
| Task branches | `verrun/F001` |
| License, first release | Apache 2.0, `v0.1.0` preview |

Checked 2026-12-11: `verrun` is free on PyPI and in homebrew-core. On GitHub the name `verrun` belongs to a
user account, so the organization `verrun` cannot be created as it stands; another organization name is needed
before phase 5. The rename happens once, in phase 4, together with the packaging. Until then the code says
Factory. Not in scope during the extraction: Gradle, npm, pytest, APT, Docker, a server, a GUI, a plugin framework.

## Decisions the owner must make

Phases 1 to 3 need none of them. The name must be settled before phase 4; timing, home, history and what httpkt
keeps before phase 5.

1. **Name.** `factory` is too generic for PATH, PyPI and Homebrew. The command, package and repository need one
   distinctive name. It is hard to change after the first release.
2. **Timing against the employment clarification.** The extraction and what follows is future private development.
   Do it either before the start date or after a written answer that names Factory and its own repository.
3. **Home.** Own organization, or a second repository under `httpkt`. An own organization fits a general tool.
4. **History.** Keep Git history with `git filter-repo` on `scripts/`, `.ai-factory/`, `docs/`, or start with one
   import commit that names the source SHA. Recommendation: keep history; it is the evidence for the tool.
5. **What httpkt keeps.** Recommendation: httpkt keeps only its own `.ai-factory/` (settings and its project
   documents) and uses the installed tool. The `./factory` launcher and `scripts/factory*` leave httpkt.

## Phases

Each phase ends on `master` green, in httpkt, before the next starts. Phases 1 to 4 happen in the httpkt repository
so that every step is verified by the existing suite and CI. Only phase 5 moves anything.

### Phase 1: first use without knowing the layout (done)

- One function gives the command name for every hint: `./factory` in Factory's own checkout, the name it was started
  as otherwise. Replace the 57 literals. `--help` uses the same name.
- `doctor` and `models` work in a repository `init` prepared (they only read).
- Merge `fix/factory-first-use`.

Done when: the newcomer walkthrough (fresh clone, no provider CLI, Python fixture copied into a new repository)
shows no hint that cannot be run as printed.

### Phase 2: `init` proposes a runnable `factory.toml` (done)

Build commands must come from configuration the project owner approved, never from a guess the engine executes.
So `init` may propose, and a person must accept:

- Detect a known shape: Maven or Python `unittest`, the two that are verified end to end. Other shapes, `pytest`
  included, wait until after the extraction. Show the proposed `[quality]`,
  `[workspace]` and `[classification]` and the evidence for each line.
- Write the file only after a yes at the terminal. Without a terminal, print the proposal and write the reading-only
  file as today.
- Unknown shape: keep today's behaviour and point to the example.

Done when: a new Python repository goes from `init` to a completed task with fake models in a test, and a declined
proposal leaves the reading-only file. Smoke check on a real, foreign Maven repository, `httpkt-spring-boot-demo`:
`init`, the accepted proposal and `doctor`, without a model call. A whole task there with real models needs the
owner's authorization.

### Phase 3: the suite stands without httpkt (done)

- A small Maven-shaped fixture project under `scripts/factory_tests/fixtures/` replaces httpkt's `.ai-factory` and
  module names in the 14 test files. httpkt-specific expectations (two modules, consumer checks) move to a short test
  file that stays in httpkt.
- `initialize.load_context` takes provider interfaces from the engine's `defaults/factory.toml`, not from
  `<engine>/.ai-factory/factory.toml`.
- CI job: copy `scripts/` to an empty folder, `git init`, run the suite there.

Done when: the suite is green in a folder that contains only the engine, its tests and fixtures.

### Phase 4: an installable package (done)

- Package layout with the engine, `prompts/`, `defaults/` and `unittest_junit.py` as package data; one console
  script entry. Resources are located from the package (`Path(__file__)`), which already holds for `core.ENGINE`.
- `factory.py` moves into the package. Today `factory.py` (`ROOT = parents[1]`) and `metrics.engine_identity()`
  (which hashes the engine's `*.py` and `factory.py` in the folder above) assume it lies beside the package. The
  identity stays a hash of the package's own files, not a version number: it must change when the code does.
- The layout is final here, before the move, so the history moved in phase 5 already has it.
- `pyproject.toml`, standard library only, Python 3.11+.
- Tests: build a wheel, install it into a clean virtual environment, run `doctor`, `init` and one whole fake-model
  task from the installed command in a repository outside the source tree; assert the policy hash equals the one
  from the source checkout for the same project.
- `{engine_unittest_junit}` must resolve to a real file on disk in an installed package (no zip install).

Done when: `pipx install <path-to-wheel>` gives a working command with the source tree deleted, and the smoke check
of phase 2 passes with the installed command.

### Phase 5: move (prepared, waits for the owner's approval)

Nothing is published and nothing is removed from httpkt before the owner approves. The procedure below was run
on 2026-12-11 against a scratch clone of the branch `feat/verrun-extraction`: 141 commits became 54, every one by
the original author, the resulting tree equals `verrun/` plus `profiles/`, no path in the new history holds
personal settings, local task state, `BACKLOG.md` of httpkt or `runs/pilot/`, and the suite passed in the result
(640 tests) as a Git checkout.

Needs `git-filter-repo` (`brew install git-filter-repo`) and a decided `OWNER` (the organization `verrun` cannot
be created: the name belongs to a user account).

```sh
git clone --no-local https://github.com/httpkt/httpkt.git verrun && cd verrun
git filter-repo \
  --path verrun/ --path scripts/factory_engine/ --path scripts/factory_tests/ --path scripts/factory.py --path factory \
  --path .ai-factory/README.md --path .ai-factory/profiles/ --path .verrun/profiles/ \
  --path-rename scripts/factory_engine/:src/verrun/ --path-rename scripts/factory_tests/:tests/ \
  --path-rename scripts/factory.py:src/verrun/main.py --path-rename factory:verrun \
  --path-rename .ai-factory/README.md:docs/guide.md \
  --path-rename .ai-factory/profiles/factory-engine/:profiles/verrun-engine/ \
  --path-rename .verrun/profiles/verrun-engine/:profiles/verrun-engine/ \
  --path-rename verrun/:
git branch -m main
git log --all --format= --name-only | sort -u | grep -i 'local\.toml\|/runs/\|pilot\|HANDOVER'   # must print nothing
python3 -B -m unittest discover -s tests                                                         # must pass
```

One commit in the new repository before the first push: in `profiles/verrun-engine/` replace `engine/verrun/` with
`engine/` and the copy command in its README with `cp -R engine/profiles/verrun-engine .verrun`; in `README.md`,
`docs/guide.md` and `docs/RELEASING.md` replace `OWNER` and the links that point into httpkt; move the
architecture document over if it should follow (it still says Factory). Then, after approval only:

```sh
gh repo create OWNER/verrun --public --source . --description "Automate the work. Keep the control."
git push -u origin main
```

What moves: the package, its tests and fixtures, the guide, the self-hosting profile, license, packaging files.
What stays in httpkt: `.verrun/verrun.toml`, `PROJECT.md`, `WORKFLOW.md`, `policies/`, `agents/`, `BACKLOG.md`,
`runs/pilot/`, `scripts/httpkt_tests/`. History that moves still mentions httpkt in old commits and old test
files; that is history, not content of the tip.

httpkt afterwards, in one commit, once `OWNER/verrun` is public: `git rm -r verrun .verrun/profiles
.github/workflows/verrun-tests.yml`; `scripts/httpkt_tests/test_httpkt_settings.py` imports the installed
`verrun` instead of `verrun/src`; the README section says `pipx install verrun` (or the Git URL) and
`verrun init`; a small workflow installs Verrun and runs `scripts/httpkt_tests`.

### Phase 6: distribution (prepared)

The steps are in `verrun/docs/RELEASING.md`: tag and GitHub release `v0.1.0` (preview), PyPI with a trusted
publisher, a Homebrew tap from `verrun/packaging/homebrew/verrun.rb`. `verrun/.github/workflows/ci.yml` runs the
suite and the wheel check on Python 3.11 and the newest, on Linux and macOS, once the folder is its own
repository. Not verified locally: Python 3.11 and 3.12 (this machine has 3.13 and 3.14) and Linux; `brew install`
of the formula. Not now: APT, Docker, a server, a plugin system.

## Verification, 2026-12-11

Every result belongs to the commit named, tested in a clean clone of it. Fake providers throughout; no model call.

| Phase | Commit | Suite, parallel | Suite, as CI runs it | Other evidence |
| --- | --- | --- | --- | --- |
| 2 | `a853869` | 642 passed, 95 s | 642 passed, 452 s | terminal smoke check on a fresh clone of `httpkt-spring-boot-demo` |
| 3 | `8c50931` | 635 passed | 635 passed, 416 s; httpkt's own 8 passed | 635 passed, none skipped, in a folder of 124 files: engine, tests and fixtures, no Git, no httpkt |
| 4 | `34df9a1` | 640 passed | 640 passed, 391 s; httpkt's own 8 passed | 640 passed in a copy of `verrun/` alone; 640 passed on Python 3.14; wheel and sdist built and installed, see below |

The suite of phase 3 is smaller than that of phase 2 because seven consumer-cache tests moved to `scripts/httpkt_tests`.
An earlier run on `b16acb9` was stopped by hand: init tests waited for an answer to the new proposal question. The
answers were added and the commit became `a853869`. A first CI-style run of `34df9a1` showed three failures in
Ctrl-C tests; it had been started as a shell background job, which ignores SIGINT. Rerun normally: passed.

Installed package, from the wheel of `34df9a1` in a clean virtual environment, run from outside the source tree
with `PATH` holding only that environment, a fake `codex` and the system tools:

- The 60 files of the installed package are byte-identical to `verrun/src/verrun`: 22 modules, 23 prompts, 15
  default documents and settings. The first build lacked `prompts/init/documents.txt`; the package data was
  corrected and CI now compares the two file lists.
- `verrun --version`, `--help`, `init` (proposal accepted at a terminal), `setup`, `doctor`, `models`, `status`.
- A whole task in an external Python repository on the settings init wrote: refine, tests, implement, final
  review; RED 3 tests with 1 expected failure, GREEN 3 passed, both through the packaged unittest runner; local
  commit on `verrun/F001` with the owner's `HEAD` untouched; then `verrun status` and `verrun diff F001`.
- Engine identity `63c8831f7af6` and the task's policy hash are equal for the installed package, the source
  checkout and an installation from the sdist on Python 3.14.
- Fresh clone of `httpkt-spring-boot-demo`: `init` proposes Maven on JDK 21 and writes it after a yes; `doctor`
  finds `mvn` and Java 21; `models` and `status` run. No whole task was run there: it needs a real Maven build.

## Order and size

| Phase | Depends on | Size | Risk |
| --- | --- | --- | --- |
| 1 Hints and first use | nothing | small | low |
| 2 `init` proposal | 1 | medium | medium: must not weaken "commands only from approved configuration" |
| 3 Suite without httpkt | nothing (parallel with 2 if files do not overlap) | large | medium: 14 test files, behaviour must not change |
| 4 Package | 3 | medium | medium: resource paths, policy hash |
| 5 Move | 4, owner decisions | small | low, but public and hard to undo |
| 6 Distribution | 5, name | small | low |

No time estimates are given: phase 3 has not been measured, and "one to two hours" for packaging does not include
the installed-engine tests that make it trustworthy.

## Risks

- **Policy hash drift.** `core.py` and `rules.py` are guarded modules; moving files must not change what an approval
  binds beyond the documented invalidation. Phase 4 tests the hash explicitly.
- **Guessing build commands.** Phase 2 is the only place the plan touches a non-negotiable rule. It needs its own
  review before code.
- **Two writers.** Phases 2 and 3 touch `initialize.py` and the init tests. One writer at a time per file.
- **A public first impression.** The repository link has been shared. Each phase lands complete, with documentation
  in the same commit, so `master` never shows a half-moved tool.
- **No outside user yet.** Everything so far is verified with fake models and by the author. One real run by another
  developer should happen before `v0.1.0`, not after.

## What this plan does not change

Two pipelines. Subscription-only providers with hard call budgets. Independent review, checkpoints, approvals and
candidate integrity. No database, service, plugin framework or extra orchestration layer.
