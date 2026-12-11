# AI Software Factory (preview)

AI Software Factory is a command-line tool that turns a short change request into a tested Git commit on a dedicated local branch. It was developed in the [httpkt repository](../README.md), where contributors use it to make changes to a published Kotlin library.

For example, a request to support HTTP HEAD can involve a new client method, tests for requests without a body, and an update to the user guide. Factory proposes which files may change. Agents write the tests and implementation within that scope. Factory runs the project's own build and test checks (Maven for httpkt) and gives the resulting diff and build evidence to an independent reviewer.

With `--auto`, an eligible task can go from the initial description to a local commit in one command. In interactive mode, you can approve the scope and inspect the final candidate yourself. The preview is used day to day in httpkt, and a Python project with `unittest` is tested end to end as well. Its Python engine uses the standard library, with project settings, role instructions and prompt files kept in the repository.

[Quick start](#quick-start) · [Fast and Standard workflows](#how-a-request-becomes-a-commit) · [Architecture](../docs/architecture/AI-FACTORY-ARCHITECTURE.md) · [Apache 2.0 license](../LICENSE)

## Quick start

From the root of a fresh httpkt checkout, run init in your terminal. When init is done it offers to go straight on to setup; Enter says yes. You need Python 3.11+, Git, Maven, JDK 11 and 21, and at least one supported provider CLI, installed and signed in: `codex` (OpenAI Codex CLI), `claude` (Claude Code) or `agy` (Google Antigravity, the `gemini` provider). `./factory doctor` shows which of them it finds; it calls no model.

```sh
./factory init     # ends with: Continue to setup now? [Y/n]
./factory setup    # only if you answered no, or to change your choices later
```

Init reads the checkout and creates your personal settings file, which Git ignores. httpkt already has README.md and AGENTS.md, so init calls no model and needs no sign-in. Setup checks your tools, guides you through provider sign-in and saves your choices for this checkout.

To use Factory in another repository, stand in it and start Factory by its full path, or put it on your PATH once with a link (an alias works too):

```sh
ln -s ~/git/httpkt/factory ~/.local/bin/factory   # any folder on your PATH; use where you cloned httpkt
cd ~/git/my-project
factory init
```

Every command works on the Git repository you stand in, a linked worktree included, and refuses to run outside one. Hints and Next lines show the command as you started it: `factory` through a link on PATH, the full path otherwise, `./factory` only at the top of Factory's own checkout. In a Maven project and in a Python project tested with `unittest`, init proposes the whole `.ai-factory/factory.toml`: the build and test commands, the files a task may touch and which folders hold code and tests, with the evidence for each. It runs none of the commands, and writes the file only after your yes at the terminal; read it through and commit it. In a repository of another shape, or when you say no, init writes a `factory.toml` for reading, drafting documents and setup only. `doctor` and `models` work there too and say what tasks still need: `[quality]`, `[workspace]` and `[classification]`, about 25 lines, as in the [Python example](#the-build-checks-are-configuration).

Start with a small change whose outcome you can describe in one sentence. This example starts an automatic run and can use your model subscription.

```sh
./factory new docs "Add a README example showing how to read all Set-Cookie values with headerValues" --auto
```

Factory prints a task ID, such as `F001`. Use your actual ID in the commands below. You can check progress from a second terminal. If the run pauses, `status` gives the reason and the next command.

```sh
./factory status F001
./factory diff F001       # inspect the candidate once available
git show factory/F001     # inspect the local commit after a successful automatic run
```

To set a hard limit on model usage, add `--max-calls N` alongside `--auto`, replacing `N` with the total calls you allow for the task. See [automatic approvals and stopping conditions](#letting-one-command-answer-the-approvals).

## How a request becomes a commit

The refiner recommends **Fast** for small, low-risk changes or **Standard** for work that needs a reviewed plan. Each box labelled **Model** represents a model call. Factory runs the Git and Maven steps locally. The diagrams show a successful run. Corrections can add calls, and a blocked check or exhausted budget pauses the task.

### Fast

Usually **four model calls** with new tests, or **three** when the approved scope uses existing tests. For a regression, RED means the new test must fail for the expected reason before implementation. GREEN verifies the candidate.

```mermaid
flowchart TD
    R["Model · Refine request"] --> S["Approve scope"]
    S --> N{"New tests in scope?"}
    N -->|Yes| T["Model · Write tests"]
    T --> V["Verify RED if required"]
    V --> I["Model · Implement change"]
    N -->|No| I
    I --> G["GREEN · Maven and required consumer checks"]
    G --> F["Model · Review verified diff"]
    F --> A["Approve candidate and commit locally"]
    classDef model fill:#eee5ff,stroke:#694594,color:#21142f;
    class R,T,I,F model;
```

### Standard

Usually **seven model calls** with new tests. The architect and tester review the plan independently and can work in parallel. If either requests changes, Factory revises the plan and submits it for review again. Security-sensitive work can add a security reviewer at both plan and final review.

```mermaid
flowchart TD
    R["Model · Refine request"] --> S["Approve scope"]
    S --> P["Model · Draft plan"]
    P --> A["Model · Architect reviews plan"]
    P --> T["Model · Tester reviews plan"]
    A --> D{"Both reviews approved?"}
    T --> D
    D -->|No| C["Model · Revise plan"]
    C --> A
    C --> T
    D -->|Yes| O["Approve plan"]
    O --> E["Continue with the Fast diagram from New tests in scope"]
    classDef model fill:#eee5ff,stroke:#694594,color:#21142f;
    class R,P,A,T,C model;
```

### The whole flow

This is what the `Next` lines take you through:

```sh
./factory refine F001     # one model call: your sentence becomes a specification
./factory show F001       # read the specification
./factory approve F001    # explains what you approve, then asks
./factory run F001        # tests, code, build checks and review; asks at each approval
./factory diff F001       # the finished change, for you to read in the terminal
./factory diff F001 --open   # the same change in your own diff viewer
./factory commit F001     # the approved change as one commit on its own branch, factory/F001
```

### Model calls need your yes

Lines that start with `[MODEL]` are model calls on your subscriptions. Lines that start with `[CHECK]` or `[FACTORY]` are local work: the configured build checks, Git, reports and cleanup never call a model. Before a model runs you see which one, in which role and for what. After it you see the result, the time it took and the path of its Markdown report from the repository root. `--verbose` adds prompt sizes and token counts.

A model call that was not in the group you approved asks first, with the reason: a correction after a failed build, a proposal the controller refused, a review that wants changes. A correction and the new final review it leads to are one question. If you say no, or there is no terminal to ask at, the task pauses and `./factory resume ID` asks again. `max_correction_iterations` still limits how many corrections there can be.

### Letting one command answer the approvals

```sh
./factory new docs "Add a README example showing how to read all Set-Cookie values with headerValues" --auto
./factory resume F001 --auto
```

`--auto` answers the approvals for the command it is typed on: the first model call, the scope with its planned calls, the plan in the Standard pipeline, and the verified candidate. It ends with the candidate as one local commit on `factory/F001`. Nothing is merged or pushed, so reading that branch and merging it is where you decide.

The approvals go through the same checks as yours and are stored as automatic, with the command. `--auto` is a flag only: no settings file can turn it on.

It stops and leaves the task for you when:

- the refinement is not `ready`;
- the task's risk is `deep`, which `--auto` never approves. Risk `security` is approved automatically; its independent security review of the plan and of the candidate still runs and has to end in `APPROVED`. At a terminal, with interactive use on, each approval of a `deep` task is asked of you right there and stored as yours, not as automatic. Without a terminal, or with `interactive = false`, the run stops and names `./factory approve`;
- the source, the specification or the factory rules changed after an approval;
- the build is blocked, or fails without the change;
- a review needs more evidence, or the correction limit is reached;
- no local commit can be made of the candidate;
- the task needs a second round of model calls beyond the approved ones. One round goes by itself, whatever its number of calls: a plan revision or a correction, with the reviews it needs. `--max-calls N` replaces that rule with a total for the task.

Apart from that one question, nobody is asked in an automatic run. Without the consents the run needs it stops before any model call, keeps the task where it is and prints `./factory setup` and the command that continues. No setting turns `--auto` on: it holds for the command you typed, and the commands it prints to continue repeat it. A `--max-calls N` you typed is repeated unchanged, never raised or dropped, and it is a hard total: no model call starts that would take the task past it, approved or not. When the next step needs a call beyond it, the run stops with `[FACTORY] Model call limit reached`, the task and candidate saved and nothing started. To go on, type the command again with a higher `--max-calls` yourself. Steps that need no model call, such as the final approval and the local commit, still run within a used-up limit. A result the factory reuses is not a call.

The exit code is `0` when the candidate is committed, `2` when the run stopped for you with the task saved, and `1` when the command itself failed. `./factory status` shows why it stopped and the command that continues.

**Required:** Python 3.11+, Git, Maven, JDK 11 and 21, and at least one signed-in official CLI (`codex`, `claude` or `agy`). macOS and Linux terminals work directly; Windows contributors can use WSL.

**Recommended:** [Glow](https://github.com/charmbracelet/glow) for Markdown, [Delta](https://github.com/dandavison/delta) for diffs, [Bat](https://github.com/sharkdp/bat) for highlighting. The factory works without them and never installs anything unasked.

```sh
brew install glow git-delta bat
```

`./factory doctor` shows what is installed and what is missing, required and recommended apart.

## Commands

| Command | What it does |
| --- | --- |
| `setup`, `doctor [--auth] [--json]` | Check tools, providers and configuration. `setup` asks each configured CLI whether it is signed in, offers its official browser sign-in, saves your consents and offers to install the display tools, each only after a yes. `doctor` is quick and checks no sign-in unless you add `--auth`. |
| `list [--json]` | All tasks, one line each, generated from the task registrations and their saved state. |
| `status [ID] [--verbose] [--json]` | Where each task is, why it stopped, what is waiting for your approval, and the exact next command. |
| `new [KIND] "description"`, `intake FILE [--kind KIND]` | Register a feature, or with `KIND` a bug, improvement, security task, refactor or docs task. Optional `--priority P0`–`P3` and repeatable `--depends-on ID`. `intake` calls no model. At a terminal `new` goes on to the refinement, the scope approval and the run, asking before the first model call; `--subscription-only` and `--authorize-claude` give a missing consent for that one command. |
| `refine ID [--provider NAME] [--pipeline NAME]` | Check the request against the repository and write the canonical specification. `--pipeline` is your choice and replaces the refiner's recommendation; the risk rule applies to what you chose. |
| `show ID [--plan] [--verbose] [--json]` | The task's status and its specification, or with `--plan` the current plan. |
| `approve ID [--baseline] [--verbose]` | Explain what is being approved and why, then ask. `y`, `yes` or `approve` typed at the terminal approves; Enter, `n` and anything else decline. |
| `run ID`, `resume ID` | Execute or continue the pipeline. `--provider NAME [--model NAME]` moves the remaining model stages to another signed-in provider, `--dry-run` only looks, `--non-interactive` stops at approval boundaries, `--retry-agent` asks for a fresh result. |
| `diff ID [--side-by-side] [--stat] [--json]` | The candidate's actual changes with files and line counts. Redirected, it prints exactly the patch. |
| `diff ID --open`, `diff ID --viewer NAME` | The same changes in your preferred diff viewer, or in the named one for this command. See [Reviewing a candidate](#reviewing-a-candidate). |
| `config`, `config diff-viewer NAME`, `config worktree on\|off` | Show your personal settings, choose where you review a candidate, or turn the IDE worktree on. |
| `commit ID [--message "first line"]` | Put the approved candidate on its own branch, `factory/ID`, as one local commit. Nothing is merged or pushed. See [Committing an approved candidate](#committing-an-approved-candidate). |
| `worktree ID [--open] [--remove]` | Show or update the task's IDE worktree, open it in your editor, or remove it. See [Following a task in your IDE](#following-a-task-in-your-ide). |
| `report ID [--verbose] [--json]` | Progress, changes, model calls, build checks, approvals and history as one document. |
| `run-all --dry-run`, `run-all --priority P1` | Inspect or process tasks sequentially, with dependency checks. A pending approval or unusable task stops the batch. |
| `plan ID`, `review-plan ID` | Use the planning or review stages separately, in a pipeline that has them. |
| `models [--pipeline NAME] [--catalog]` | Who runs each role (provider, model, effort) and the steps of each pipeline, as two separate lists. Catalog checks use provider metadata without inference. |
| `pause ID`, `cancel ID` | Mark an idle task checkpoint. |
| `backlog` | The historical findings R1–R12 and the task list. `show R1`–`show R12` print one finding. |

`./factory` in the repository root forwards to `scripts/factory`, and `python3 scripts/factory.py` is equivalent.

`--verbose` adds hashes, paths and timings. `--json` prints one JSON document and nothing else. Output that is redirected or piped is plain text: no colours, no pager, no display tools.

## Approvals

Each screen says what you approve, why, what earlier approvals are kept, and what happens next:

| Approval | When | What it covers |
| --- | --- | --- |
| Scope | After refinement | The specification, the files that may change, risk, pipeline and review independence. For a change under `src/main` the factory adds `CHANGELOG.md` to those files when the [classification](#which-files-are-code-tests-and-documentation) rules let a writer change it, so the entry is written, reviewed and approved with the code |
| Plan | After independent plan review. Not in `fast`, which has no plan stage | The exact reviewed plan |
| Final | After the build checks and final review | The exact verified candidate diff |
| New baseline | When the source, the specification or the factory rules changed after an approval | The current working tree as the new starting point. Lists what changed, keeps the refined specification, resets earlier approvals of that task |

The text you read is built from the same identity that is stored with the approval. `--verbose` prints that identity as well. Nothing approves on your behalf, and approving the final candidate does not apply it: use `./factory commit ID` for a local commit on its own branch, or `./factory diff ID` and `git apply`, when you want the change.

You answer with `y`, `yes` or `approve`, in any letter case. Enter, `n` and anything else decline. The question is read from the terminal itself, never from a pipe or an agent, and keys pressed before the question appeared are discarded, so a `y` typed by habit during a long run approves nothing.

At the final approval, `c` or `commit` approves and makes the local commit described below in one answer. It is offered only when that commit can be made, and the reason is printed when it cannot. If the commit then fails, the approval stands.

### Reviewing a candidate

A candidate is never written into your working tree, so your editor does not show it as a change there. Before the final approval the factory therefore offers to show it where you prefer to read code. With the [IDE worktree](#following-a-task-in-your-ide) on, the IntelliJ IDEA and VS Code viewers open that worktree instead of the two folders below.

| Viewer | What happens |
| --- | --- |
| `terminal` (default) | The diff is shown in the terminal, through Delta when it is installed and as plain text otherwise. |
| `intellij` | IntelliJ IDEA compares the two folders in its own diff viewer. Uses `idea` from your `PATH`, or the IntelliJ IDEA application on macOS. |
| `vscode` | VS Code opens one comparison per changed file with `code --diff`. |
| `custom` | Your own command, for example `./factory config diff-viewer custom meld`. `{before}` and `{after}` are replaced by the two folders; a command that names neither gets them as its last arguments. |
| `manual` | Nothing is opened. The two folders are named so you can compare them in any tool. |

Choose one with `./factory config diff-viewer NAME`, or answer the question in `./factory setup`. `./factory diff ID --open` shows a candidate the same way at any time.

The editor viewers work from two folders under `.ai-factory/local/ID/review/`: `before` holds the changed files as they are in your working tree, `after` as the candidate would leave them. They are read-only copies, rewritten each time. Editing one changes nothing: the candidate, its build evidence and the hash your approval is bound to all come from the task state. Looking is not approving, and approving is not applying.

### Committing an approved candidate

```sh
./factory commit F001
```

shows the branch, the files and the first line of the message, asks once, and then creates the branch `factory/F001` with one commit. What that commit is:

- The approved baseline commit plus exactly the files of the approved candidate, taken from the task state. Its parent is the baseline commit, not wherever `HEAD` is now.
- Built without your working tree, your index or the IDE worktree. Uncommitted, staged and untracked files of yours are neither included nor touched, and the branch you are on does not move.
- Checked first: the candidate's hash must be the one in your final approval and the one the build checks passed. No model is called and nothing is built again.
- Described by a generated message: `fix(dsl): <title>` from the kind of task, the module it changes and the English title the refinement returned, then the task, the approval time, and the trailers `Factory-Task` and `Factory-Candidate`. The title is shown with the scope approval, so you read it before anything is written. `--message` replaces the first line, and a task refined before titles were saved needs it.
- Yours to bring in. Nothing is merged, pushed or published. The command says whether `HEAD` is still the baseline (`git merge --ff-only factory/F001`) or has moved on, and whether the commits since then change the candidate's files.

It refuses, and creates nothing, when:

- the task has no final approval, or the stored candidate is not the approved one;
- your source files were not committed when you approved the scope. The build checks then ran on something the baseline commit does not hold, so that commit plus the candidate is not what they verified. The files are named, and `git apply` remains;
- the baseline commit is gone from the repository;
- the candidate is already committed somewhere, found by its `Factory-Candidate` trailer, or `factory/F001` exists and is anything but the baseline commit plus exactly the candidate. A commit added on top of it counts: that was never verified. Running the command again after a successful commit says so and changes nothing, and `./factory status` then names the commit instead of the command.

Git hooks do not run for this commit and it is not signed.

After the commit the task's IDE worktree is removed, with the same check as `./factory worktree ID --remove`: it stays, and its files are named, when it holds anything the factory did not write. A worktree that could not be removed never undoes the commit.

### Following a task in your IDE

To see the tests and the code arrive while the factory works, turn the IDE worktree on once:

```sh
./factory config worktree on
```

From the next `run`, the factory creates a Git worktree for the task beside the repository, in `../<repository>-factory/<ID>`, names the folder and offers to open it in IntelliJ IDEA or VS Code when that is your diff viewer. Open that folder as a project. Its local changes are the candidate: the test files appear while the RED check runs, the implementation while the GREEN check runs, and corrections after each round. Your editor's own Local Changes, side-by-side diff, navigation, colours and keyboard settings apply.

The worktree is a view. What it means in practice:

- The candidate is still the edit set in the task state. The build checks run on that, in their own temporary copy, and your approval is bound to its hash. Nothing is read back from the worktree.
- Only the factory controller writes there. No provider sees the folder or gets Git access.
- Your working tree is not touched. Your uncommitted and untracked source files are the task's starting point; in the worktree they are one local commit on no branch, so the local changes show the candidate alone.
- A file you change there is left as you changed it and is not part of the candidate. The factory says so, and the final approval screen says whether the worktree shows exactly what you approve.
- `./factory worktree ID --remove` removes it, unless it holds anything the factory did not write. Files Git ignores count too, such as a local `.env` or a notes folder. Then it lists them and removes nothing. The same check runs before a worktree is replaced after a new baseline. Editor and build output that Git ignores (`.idea`, `*.iml`, `target`, `.DS_Store`) does not count and is deleted with the worktree.
- A file the candidate adds is new to Git, so IntelliJ IDEA lists it under Unversioned Files in the Commit window, not among the changed files, and `git diff HEAD` there does not show it. `git status` does.
- Do not commit or stage in the worktree. Answering yes when an IDE offers to add new files to Git stages them. After a commit or staging there, its local changes are no longer the candidate, so the factory stops writing it, never calls it the candidate, does not remove it, and names the one `git reset` command that puts it back and keeps every file.
- The factory keeps a record of what it wrote, in `.ai-factory/local/ID/worktree.json`. If that file is missing or unreadable while the folder exists, the factory leaves the folder alone and says so. Delete the folder and the file yourself and it is written again. None of this stops a task.
- `./factory worktree ID` and `./factory diff ID --open` do not write the worktree while a run of the same task is working. The run keeps it up to date.
- A worktree is not a sandbox. Building or running tests there runs the generated code as you, like any other code you open.

`./factory worktree ID` creates or updates the worktree for one task without the setting, and `--open` opens it in your editor. A task that needs a new baseline gets a new worktree after you approve the baseline.

### What invalidates an approval

A changed source file in scope, a changed specification, a changed policy or instruction file, a changed prompt file of the engine, changed gate or scope configuration (`[classification]` included), and a change to the controller modules that enforce them (`core.py`, `providers.py`, `quality.py`, `intake.py`, `rules.py`, `classification.py`, and `unittest_junit.py`, which writes a Python project's test reports). The wording of every model prompt belongs to the engine, in `scripts/factory_engine/prompts/`: one plain text file per part with named `$placeholders`. It is read from the Factory checkout that runs the task, never from the repository of the task, and it names no language or build tool: where tests and production code live comes from `[classification]`, and what a RED assertion looks like from `[quality.red]`. The controller only chooses the parts and fills in the values. Stage sequencing, the CLI, how output looks (`display.py`, `views.py`, `onboarding.py`, the `[display]` settings), timeouts and the provider or model behind a role are outside: fixing the controller, changing the presentation or switching provider does not restart a task. After a new approval of an unchanged task, earlier agent deliverables are reused, and `status` counts them as avoided model calls.

## Starting in a repository: init

`./factory init` reads the Git repository you stand in and gets it ready for Factory. Started by its full path, such as `~/git/httpkt/factory init`, it works on that other repository, never on the checkout Factory runs from, and `setup` afterwards works on the same one.

It lists what the repository holds and which files show it: languages, build files, CI, tests and source, with commands written in the repository kept apart from commands it only suggests. It reads files Git tracks or would track, so a new repository counts before its first commit. It skips Factory's own files, `.env` files, anything that looks like a credential, build output and caches, and runs nothing it finds. It reads at most 16 KB of README.md and of AGENTS.md, 8 KB of any other file and 48 KB in all, and a model call gets no more than that. A document longer than 16 KB counts as present, whatever its first part holds, and is never offered for replacement. A folder where README.md or AGENTS.md belongs stops init with a message that names it. It then creates `.ai-factory/factory.local.toml` from the example, with both consents set to no, after making sure Git ignores it. A file that exists is kept byte for byte, so init can be run again at any time.

When README.md and AGENTS.md exist, that is all: no provider, model or sign-in is involved. In a terminal, init then asks `Continue to setup now? [Y/n]`: Enter or `y` starts the same setup as `./factory setup` in that repository, and anything else stops there with the command for later. The question comes only when both documents are in place, and never without a terminal. When one is missing or empty, init offers two ways on, drafting it now or writing it yourself and running init again. Drafting means one model call for both documents. You choose the provider when more than one supported CLI is installed (with one, init names it and goes on) and the model, from the CLI's own model list where it has one (Codex, agy) or as a model ID (Claude), sign in with the official CLI if needed, and see the provider, the model, the files sent and that it uses your subscription before you answer. That yes covers this call only. The drafts are shown before anything is written, rendered as Factory shows other Markdown (Glow on a terminal that has it, the source otherwise), and a document someone wrote in the meantime is kept. Ctrl-C during the call stops the provider's process and writes nothing; the next init asks for your yes again before any new call. A draft you did not save is offered again by the next init, without a new call, as long as the repository is unchanged. Without a terminal, init only reports what is missing.

In a repository without Factory settings, init also writes a minimal shared `.ai-factory/factory.toml` that belongs in version control and says that build and test verification is not set up there yet. Such a repository gets documentation and personal setup (`setup` chooses your provider and model and saves your consents), and no complete task: Factory says so rather than offering one.

## Personal settings

### The build checks are configuration

RED and GREEN run what `[quality]` in `factory.toml` says, and nothing else. The controller has no build tool built in.

```toml
[quality.red]                       # the tests alone, before the fix
argv = ["mvn", "-B", "-ntp", "-pl", "{module}", "clean", "test", "-Dtest={class}"]
reports = "{module}/target/surefire-reports/TEST-*.xml"
java = 21

[[quality.checks]]                  # GREEN runs these in order and stops at the first that fails
name = "MAVEN-JAVA-21"
argv = ["mvn", "-B", "-ntp", "clean", "verify"]
java = 21
reports = { httpkt-dsl = "httpkt-dsl/target/surefire-reports/TEST-*.xml" }
```

| Setting | Meaning |
| --- | --- |
| `argv` | A program and its arguments as a list. Never a shell line. A program with a `/` is a script of the repository. |
| `reports` | Where the command leaves JUnit XML, one entry per group. Every group must have run at least one test, with none failed, in error or skipped. A `testsuite` root and a `testsuites` root are both read. |
| `java` | The JDK the command runs on. Doctor looks for every JDK a check names; `[quality.jdk_homes]` in `factory.local.toml` says where one is when it is not found. |
| `uses = ["maven"]` | The command runs Maven: its version is recorded and it gets empty user settings, so local repository credentials are not read. |
| `output` | Texts the command must print. Its exit code alone is then not enough. |
| `needs` | An earlier check whose build output this one uses. It starts when that check passed, and the checks after it build a copy of the candidate meanwhile. One level only. |
| `when = "production"` | Only for a task that changes production code. |
| `build_directories` | In `[quality]`: the folder names a check may write in, at any depth, such as `target` for Maven or `build` and `__pycache__` for Python. A file a check leaves anywhere else stops the task, and a copy made for a check leaves these folders out. Every report is inside one, and no file a task reads or changes may be. Before a command starts, files matching its report patterns are removed there, so a report is always the command's own; a report that is a link, or is reached through one, stops the task. |
| `{module}`, `{suite}`, `{class}`, `{test_file}` | In `[quality.red]` only: the top folder of the task's test file, the test suite as the report names it, the test file's name without its extension, and the test file. The suite belongs to exactly one approved test file: that file's name without extension is a part of the suite's dotted name. |
| `{engine_unittest_junit}` | As one whole argument of any command: the path of the engine's unittest runner, a single standard-library file that runs `unittest` tests with the project's own Python and writes JUnit XML. No test at all ends with exit code 5. With `--discover DIR`, `--jobs N` runs each test file in a process of its own, N at a time (`0`: one per processor): the report names the same tests, a test file can no longer lean on what another left behind, and a suite of many slow files finishes sooner. |
| `suite`, `assertion`, `example` | In `[quality.red]`, optional: one line each that tells the models how this project's test report names a suite, what counts as an assertion, and what an assertion with the marker looks like (`{marker}` stands for it). |

RED passes only when the command ends with exit code 1 (`exit_code` changes that), at least one test passed, every failure is an assertion failure in the task's suite that carries the task's marker, and nothing is in error or skipped. `failure_types` narrows which failure types count and `output` adds texts the build tool must print; httpkt uses both.

A Python project tested with `unittest` needs no Maven and no Java. `scripts/factory_tests/fixtures/python-project/` is a complete, small example, and `test_python_project.py` takes it from a sentence to a local commit with real test runs. Its whole `.ai-factory/` is a `.gitignore` and a `factory.toml` with `schema_version`, `project`, `[quality]`, `[workspace]` and `[classification]`; this is the whole file:

```toml
schema_version = 2
project = "calc"
default_pipeline = "fast"

[quality]
diff = ["git", "diff", "--check"]
build_directories = ["build", "__pycache__"]

[quality.red]
argv = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/red.xml", "{test_file}"]
reports = "build/red.xml"
failure_types = ["AssertionError"]
suite = "the name of the test file without .py"
assertion = "a unittest assert method"
example = 'self.assertEqual(0, count, "{marker} reason")'

[[quality.checks]]
name = "UNITTEST"
argv = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/tests.xml", "--discover", "tests"]
reports = { tests = "build/tests.xml" }

[workspace]
files = ["README.md", ".gitignore"]
prefixes = ["src/", "tests/"]

[classification]
source_extensions = [".py"]
production_directories = ["src"]
test_directories = ["tests"]
documentation_extensions = [".md"]
documentation_files = ["README.md"]
documentation_directories = []
```

Such a project brings `factory.toml`, and in it only what the engine cannot know: `[quality]` (its checks), `[workspace]` (the files a task may read and change; a candidate is built from these files alone, so the build files belong there too) and `[classification]`. Providers, roles, pipelines, `[budget]` and `[factory]` come from the engine's `scripts/factory_engine/defaults/factory.toml`; the project's file is laid over them table by table, so `[roles.developer]` with only `model = "..."` changes that one value, and `factory.local.toml` is laid over both as before. Its role instructions (`agents/`), `PROJECT.md`, `WORKFLOW.md` and `policies/` are optional: the engine has a generic default of each in `scripts/factory_engine/defaults/`, and a project file with the same path under `.ai-factory/` replaces the default of that one file. The defaults name no language or build tool; they send the agents to the project's own `AGENTS.md` and `README.md` for its facts. An approval records which documents came from the project and which from the engine, so adding, changing or removing a project document, or changing a default the project uses, asks for a new approval. A project brings no prompt file and no Factory code. The `factory.toml` that `init` writes prepares a repository for reading and drafting only; replace it with one like the example above to run tasks.

Factory's own engine is such a project too. `.ai-factory/profiles/factory-engine/` holds its profile and says how a stable checkout of Factory runs a task on a candidate copy of itself.

A task cannot add, change or skip a check. `[quality]` is part of the policy hash, so a changed check asks every open task for a new baseline. The checks run the project's own code on your machine, without a sandbox, as before.

`./factory setup` asks which signed-in providers you use and writes `factory.local.toml` (gitignored) after showing it to you. A file init created and you have not changed counts as not set up yet: setup asks as the first time and keeps its lines. With fewer than three providers it moves the other roles to one you have, on that provider's `default_model` and with the effort written out (the role's own, or medium for a role whose old provider named none), and switches the affected pipelines to separate review sessions, which it says plainly and every scope approval repeats. It never regenerates an existing file: a consent, or a diff viewer chosen there or with `./factory config`, sets that one line and keeps every other line and comment. The new file is checked before it replaces the old one in a single step, with its permissions kept, and a file that changed meanwhile or is a symlink is left alone. [factory.local.example.toml](factory.local.example.toml) shows the same settings for editing by hand: executable paths, models per role, JDK homes.

### Consents

Two consents in `factory.local.toml` let model calls start in this checkout:

```toml
[factory]
subscription_confirmed = true   # your subscriptions may be used, with paid overages and extra API spending off
claude_authorized = true        # Factory may use your Claude subscription, until you revoke it
```

`setup` asks for each one, Claude only when a role runs on Claude, and saves only an explicit `y`. Enter never gives a consent and never takes one away. Run `setup` again to see them: for a consent that is saved it asks whether to revoke it, and `y` writes `false`. Both are `false` when missing. Only this personal file gives them: `factory.toml`, a task, a prompt or a model's result cannot, and the factory refuses a shared `factory.toml` that tries.

`--subscription-only` and `--authorize-claude` still give a missing consent for one command, and save nothing. So does your yes to the question that names Claude at the terminal, and `--provider claude` typed on a command. A provider remembered for a task from an earlier `--provider` is not a consent: once revoked, Claude is not called until you consent again.

A consent is not an approval. The scope, the plan and the final candidate are still approved by you, or by `--auto` on the command you typed, and nothing is merged, pushed or released for you.

### Sign-in and consent

A sign-in and a consent are different things. The sign-in is the provider's: the official CLI (`codex`, `claude`, `agy`) keeps it, with its own tokens, and every terminal, shell and later Factory process on the machine uses it for as long as the provider keeps it valid. The consent is yours, saved for this project. The factory needs both before a model call starts, and never takes one for the other.

`./factory setup` asks each CLI that one of your roles uses for its sign-in status, with the CLI's own status or catalog command and no model call. For one that is not signed in, or is signed in a mode the factory refuses (an API key, a gateway, an unknown plan), it asks `Sign in to Codex using your browser? [y/N]` and on `y` starts the official sign-in, `codex login` or `claude auth login --claudeai`, then asks the CLI again. `agy` has no sign-in command: setup tells you to run `agy` and sign in with Google OAuth. Declining leaves that provider signed out, and Ctrl-C ends setup with nothing saved. No other command starts a sign-in, `--auto` included. API keys and alternative endpoints in your shell stay out of a sign-in: the sign-in command gets the same short list of variables a model call gets (home, path, locale, terminal), plus the desktop session a browser needs on Linux (`DISPLAY`, `WAYLAND_DISPLAY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`, `BROWSER`, `COLORTERM`). Setup reports a sign-in that failed or could not start, and calls one successful only when the CLI's status says so afterwards. It ends with one `Next`, from what it actually saved: `./factory setup` while a consent or sign-in is missing, `./factory doctor --auth` when a status was unclear, `agy` and then `./factory setup` when Gemini is signed out, and the Quick Start command when everything is in place.

Plain `./factory doctor` is quick: it checks tools and configuration, asks no CLI about sign-ins and says so, and exits `1` only when Git, a program a build check starts (Maven here) or every provider CLI is missing. `./factory doctor --auth` also asks each CLI that a role uses, with no model call, and exits `0` only when that is enough to run a task: required tools and both JDKs present, each used provider signed in (for Gemini, a catalog that lists models), subscription use confirmed and, when Claude runs a role, Claude authorized. Anything else is `Status: SETUP REQUIRED` with the reasons and exit `1`. A provider no role uses does not count. `--json` gives the same verdict as `ready` and `problems`. `status`, `list`, `show` and `diff` ask no CLI about sign-ins.

The status is checked again before each model call, without counting that call: a refused check uses none of the approved calls and records no run. A passed check is reused for a minute within one command, for reviews running in parallel, and never stored. When a sign-in has ended, the task stops where it is with its approvals, candidate and build results, and says so:

```text
[FACTORY] Authentication required

  Provider   Claude
  Task       F013
  Stage      Final review

Run:
  ./factory setup

Continue:
  ./factory resume F013 --auto
```

Nothing switches to paid usage or to another provider. A status the CLI could not give, after a network error, a timeout or an answer the factory does not recognise (for Claude anything but an explicit `loggedIn` true or false), is reported as `could not verify` and stops the call the same way, without calling it an expired sign-in: check again with `./factory doctor --auth`.

The factory does not tie a consent to an account. It stores no email address or account identifier and never reads a CLI's credential store, so it does not notice that you signed in to another account or organisation: it only checks that the new sign-in is in an allowed mode. After such a switch, run `./factory setup` and revoke the consents that no longer apply.

### What the factory can and cannot check

The consent is your statement, not something the factory can verify. A program cannot read a provider's billing settings: a valid CLI sign-in does not prove that paid overages, extra credits or on-demand spending are off. Check them in each provider's account or workspace settings before you consent, and again when your plan changes. No local setting grants employer-account authorization, and no token or account identifier belongs in any factory file.

### Display

`[display]` in [factory.toml](factory.toml) sets `markdown`, `diff`, `syntax_highlighting`, `theme` and `width`, all `auto` by default, `diff_viewer`, which is `terminal` by default, and `worktree`, which is `off` by default. The same section in your `factory.local.toml` overrides them for you. `auto` leaves theme and width to each tool and the terminal. If that gives poor contrast, set `theme = "light"` or `"dark"`, or export `FACTORY_THEME=light` for your own shell. `NO_COLOR=1` turns the tools off. The factory changes no global Git or terminal configuration.

## When a provider runs out of quota

The factory saves the checkpoint, stays on subscription usage and prints the command to continue:

```sh
./factory resume F001 --provider claude
```

The remaining model stages of F001 then run on Claude. The interrupted stage starts again, completed stages and approvals are kept, and the next `resume` remembers the choice. Add `--model NAME` for a model other than the provider's `default_model` in [factory.toml](factory.toml). A pipeline with `independence = "provider"` refuses a switch that would give a writer and its reviewer the same provider, before any model is called.

## Pipelines and models

These are two separate settings. A **pipeline** is the steps a task goes through. A **model** is who runs a role: provider, model and reasoning effort. Choosing a pipeline never changes a model or its effort, and changing a model never changes the steps.

### Two pipelines

| | `fast` | `standard` |
| --- | --- | --- |
| For | Low-risk features and bug fixes: one module, clear acceptance criteria, no design decision | Changes that need a design decision, span modules or are not low risk |
| Before tests and code | Your approval of the specification | Your approval of the specification, a plan, two independent plan reviews, your approval of the plan |
| Model calls after the specification is approved | 3: test writer, implementation writer, independent final review | 6: plan, two plan reviews, then the same three |
| Security or deep risk | Not accepted | Adds an independent security review of the plan and of the final candidate (8 calls) |
| Build checks, final review, final approval | The same | The same |

The refinement recommends one per task from the risk it finds, and `./factory refine ID --pipeline fast|standard` is your choice. The scope approval shows the pipeline and every model call it plans. The security review follows the task's risk, which that approval binds, so there is no security pipeline to choose.

### Provider, model and effort per role

```sh
./factory models             # who runs each role, and the steps of each pipeline
./factory models --catalog   # also checks the names against each provider's catalog, without inference
```

Each role has one provider, one model and one effort, set under `[roles.NAME]` and the same in both pipelines. The shared defaults are in [factory.toml](factory.toml): Codex for refinement, planning and implementation (medium effort for the implementation writer), Gemini Carbon Medium for test design, Gemini Hydrogen Medium for writing tests, and Claude for the independent architecture, security and final reviews. Your own choices go in `factory.local.toml`, which is not committed:

```toml
[roles.developer]
provider = "claude"
model = "claude-opus-5-5"
effort = "medium"
```

A pipeline cannot set a provider, model or effort; the configuration is refused if one tries. Gemini has no effort setting: the model name carries the level, shown as `model preset`. A Codex or Claude role that names no effort is run at `high`, and every table and approval shows it as that. Every `[MODEL]` line of a run, every scope approval and `./factory status` show provider, model and effort for the call in question.

A pipeline may explicitly choose `independence = "session"` to use fewer providers. This gives separate review sessions. It does not give cross-provider review. The owner sees the mode at approval.

Provider scope and availability are verified with their official CLI capabilities where exposed. API keys, alternate gateways and paid fallback are excluded. Model names and provider billing choices never fall back silently. [Cost policy](policies/cost.md)

## Measuring Factory versions

`report ID --json` has a `benchmark` object, and `report ID` has a matching "Measurements" section. They show:

- **Code:** the task's base commit, the policy hash its approvals bind, prompt files included, and the engine, a digest of the controller code recorded with each model call. Calls made before the engine was recorded have none.
- **Time:** active time, summed model time, the current approval wait and the total time spent at extra-call questions. Time between terminal sessions, including the wait for scope, plan and final approvals, is not measured.
- **Model calls:** actual calls per stage and role, failed attempts included. Reused results and build checks are listed separately and never count as calls. Corrections are counted on their own.
- **Tokens:** usage per provider, as reported. Thinking is shown as part of the output, never added to it. Input, cache reads and cache writes are kept apart. Cache reads count per call, not as unique tokens. Each provider shows how many of its calls reported usage.
- **Files:** the unique files of the final candidate diff, by production, tests, documentation and other.

A value that was never recorded is `null` in JSON and "not measured" in the text. Active time is never rebuilt from timestamps or from the summed model time. `report` saves `REPORT.md` and checks the task first. For a historical task, read its `state.json` and `*/result.json` instead.

### Comparing two versions (M1B, not run yet)

Historical runs, read from their saved state. None has active time or an engine, so they show cost, not speed:

| Scenario | Pipeline | Calls | Model time | Files (prod / test / docs) |
| --- | --- | ---: | ---: | --- |
| F005, small Fast feature | fast | 9 | 431.55 s | 2 / 1 / 3 |
| F006, known compatibility break | standard | 15 | 1754.344 s | 2 / 1 / 1 |
| F007, repair of that break | standard | 9 | 1302.418 s | 2 / 2 / 2 |

- **Small Fast feature (like F005):** one module, no plan stage. Expected: tests and change in one pass, GREEN, final review approves. Evidence: the new regression test in the module's test suite and a passing GREEN.
- **Known compatibility break (like F006):** new final methods on `HttpException` can collide with an existing user subclass. Expected: a reviewer or a test finds the collision before final approval. Evidence: a review finding or a failing compatibility test. That test belongs in httpkt, not in the Factory suite.
- **Repair (like F007):** expected: RED shows the subclass compatibility test failing, then GREEN after the fix.

Each comparison holds everything fixed except the variable under test: the same base commit and specification per scenario, a fresh task state per run, the same providers, models and effort levels, and the same cache conditions. For the same cache conditions, start each run at least an hour after the previous one, or alternate the order of the versions. Record each run with `report ID --json` and compare the engine fields first.

Start with a pilot: the Fast scenario once per version. That is 2 task runs and about 8 to 18 model calls. Cap it at 20 calls. The full plan has three scenarios, two versions and two repetitions. That is 12 task runs. At historical rates it is about 132 model calls and 3.9 hours of summed model time, and at least 72 calls when no stage has to run twice (4 per Fast run, 7 per standard run). M1B needs the owner's separate approval. Historical numbers alone do not show that a version is faster.

## Which files are code, tests and documentation

`[classification]` in [factory.toml](factory.toml) tells the factory which files of this project are production code, tests and documentation. The controller itself knows no language or folder layout.

| Setting | Meaning |
| --- | --- |
| `source_extensions` | Extensions of code files. Refinement reads them as context, and only they can be written as code or tests |
| `production_directories` | Folders with production code. A change there runs the consumer checks and adds `CHANGELOG.md` to the scope |
| `test_directories` | Folders with tests. A test folder inside a production folder counts as tests |
| `documentation_extensions` | Extensions of documentation files |
| `documentation_files` | Documentation files the writers may change, from the repository root |
| `documentation_directories` | Folders whose documentation files the writers may change |

Folders are paths from the repository root and are compared name by name, so `src/main` never matches `src/mainly`. `*` stands for any one folder name, here each Maven module:

```toml
[classification]
source_extensions = [".kt", ".java"]
production_directories = ["*/src/main"]
test_directories = ["*/src/test"]
documentation_extensions = [".md"]
documentation_files = ["README.md", "CHANGELOG.md", "AGENTS.md"]
documentation_directories = ["docs"]
```

The same code classifies a small Python project from this:

```toml
[classification]
source_extensions = [".py"]
production_directories = ["src"]
test_directories = ["tests"]
documentation_extensions = [".md"]
documentation_files = ["README.md", "CHANGELOG.md"]
documentation_directories = ["docs"]
```

A category is not a permission. The report counts every file under `src/main` as production, a resource file included, but a writer may change only a source file in a production or test folder, a named documentation file or one in a documentation folder, and only inside `[workspace]`. A Markdown file anywhere else stays closed, and `CHANGELOG.md` joins a change to production code only when these rules allow it. The rules are shared: `factory.local.toml` cannot change them, and a contradiction is refused with the setting to correct: one folder named as both production and tests, `.` or a blank folder name, or a source extension and a documentation extension where one is the ending of the other (`.ts` and `.test.ts`). A change to them or to `classification.py` invalidates approvals like any other scope change. `approve --baseline` then reuses the saved refinement only while every file in its scope is still allowed by the current rules and `[workspace]`; otherwise it says which file and why, approves nothing and the task needs `./factory refine ID` again.

The checks themselves are configuration too: httpkt runs Maven, and the Python example runs `unittest`. Gradle and Node projects have no tested example yet.

## Where things are

| Path | Content | In Git |
| --- | --- | --- |
| `factory` | Entry point in the repository root | yes |
| `.ai-factory/factory.toml`, `README.md`, `policies/`, `agents/`, `PROJECT.md`, `WORKFLOW.md` | The project's shared configuration, rules and role instructions. Each document replaces the engine's default of the same name | yes |
| `scripts/factory_engine/prompts/`, `scripts/factory_engine/unittest_junit.py` | The engine's prompt wording and its unittest runner, used for every project the engine works on | yes |
| `scripts/factory_engine/defaults/` | The engine's default settings (`factory.toml`) and generic project documents, used where a project says nothing of its own | yes |
| `.ai-factory/factory.local.toml` | Your personal settings | no |
| `.ai-factory/local/tasks/ID/SPEC.md` | The one canonical specification of a task | no |
| `.ai-factory/local/ID/` | State, agent reports, build evidence, `candidate.diff`, `REPORT.md` | no |
| `.ai-factory/local/cache/consumers/` | Third-party dependencies of the consumer tests, kept between tasks. Safe to delete | no |
| `../<repository>-factory/ID/` | The task's IDE worktree, when you turned it on. Outside the repository | no |
| `scripts/factory.py`, `scripts/factory_engine/`, `scripts/factory_tests/` | The controller and its tests | yes |

See [architecture](../docs/architecture/AI-FACTORY-ARCHITECTURE.md) for state and security, and the [publication manifest](../docs/assessments/AI-FACTORY-PUBLICATION.md) for local and public files.
