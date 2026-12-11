"""The verrun command."""

import sys

if sys.version_info < (3, 11):
    sys.exit(f"Verrun needs Python 3.11 or newer. This is Python {sys.version.split()[0]}, the first python3 "
             "on your PATH. Install a newer one (on macOS: brew install python@3.13) and put it first on PATH.")

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import termios
import tomllib

from . import __version__, commit, initialize, views, worktree
from .cli import INSTALLED, cli, started_as, use
from .core import (Blocked, VerrunError, INTERRUPTED, State, atomic_write, load_config, require,
                                 safe_path)
from .display import Display, VIEWERS
from .intake import KINDS, PRIORITIES, load_tasks, register
from .onboarding import configure, doctor_text, ready, setup, show_models, survey
from .providers import ADAPTERS, NAMES, ProcessFailure, Providers, SignInRequired
from .quality import Quality
from .workflow import LimitReached, Unauthorized, Workflow


ROOT = Path(__file__).resolve().parents[2]  # a source checkout's top; of no interest once installed

HELP = """\
Verrun: from one sentence to a tested, reviewed change you approve. Automate the work, keep the control.

Two commands to remember:
  new "what you want"   start a task and answer its questions
  status                where every task is, and the exact command that comes next

Add --auto to new, run or resume and the command answers the approvals itself, up to a local commit
on verrun/ID. It stops for you at anything unexpected, and merging is still yours.

Everyday:
  new [KIND] "..."      KIND is feature (the default), bug, improvement, refactor, docs or security
  status [ID]           one task, or all of them
  resume ID             continue a task that stopped
  diff ID               the change, in the terminal or with --open in your diff viewer
  commit ID             the approved change as one local commit on verrun/ID

First time on this machine:
  init                  read this repository, create your personal settings, check README.md and AGENTS.md
  setup                 check the tools and write your personal settings
  doctor                what is installed and what is missing
  config                show or change a personal setting
  models                which model runs which role

Step by step, instead of answering the questions of new:
  refine ID   show ID   approve ID   plan ID   review-plan ID   run ID

More:
  intake FILE           register a task from a text or Markdown file
  list   backlog        every task on one line; the historical findings
  report ID             the result, its checks, approvals and measurements
  worktree ID           the candidate as a folder for your IDE
  run-all               run the open tasks in order
  pause ID   cancel ID

Every command takes --help. Model calls need your yes; the build checks, Git and reports never call a model.
"""


def emit(value):
    """The --json form of a view: one JSON document on standard output and nothing else."""
    print(json.dumps(value, indent=2, ensure_ascii=False))


def terminal_answer(question, tty="/dev/tty"):
    """The line the owner types at the controlling terminal after the question is shown.

    Nothing else can answer: not standard input, not an agent, not a script. Keys pressed before the
    question appeared are discarded, so the answer is always a response to what is on the screen.
    """
    try:
        with open(tty, "r") as tty_input, open(tty, "w") as tty_output:
            if not tty_input.isatty():
                raise Blocked("Approval requires a human terminal")
            termios.tcflush(tty_input.fileno(), termios.TCIFLUSH)
            tty_output.write(question)
            tty_output.flush()
            return tty_input.readline()
    except (OSError, termios.error) as error:
        raise Blocked("Approval requires a human terminal; use approve from Terminal, Warp or IntelliJ") from error


def affirmative(answer):
    """y, yes or approve in any letter case. Enter, n and everything else mean no."""
    return answer.strip().lower() in {"y", "yes", "approve"}


def terminal_confirm(kind, binding, summary=None, commit=None):
    """Ask the owner to approve. An approval records a decision; it never applies a change to the working tree.

    With commit, the branch a local commit can be made on, one more answer approves and asks for that commit.
    It is returned as "commit", which approves like any yes.
    """
    text = summary or f"Approve {kind} for this exact identity?\n{json.dumps(binding, indent=2)}"
    offer = f"c approves and commits it locally on {commit}, " if commit else ""
    answer = terminal_answer(f"\n{text}\n\nApprove? y or yes approves, {offer}Enter or n declines: ")
    return "commit" if commit and answer.strip().lower() in {"c", "commit"} else affirmative(answer)


def at_terminal():
    """Whether there is an owner to ask: both ends of this command are a terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def model_block(heading, calls):
    return "\n".join([f"[MODEL] {heading}", *("  " + line for line in views.calls_text(calls))])


def model_confirm(text, kind, count=1):
    """Ask the owner whether the model calls just shown may start. kind: "start" for the first call of a
    new task, "extra" for calls beyond the approved number, "authorize" for the Claude account alone.
    Only the terminal answers, and Enter means no."""
    question = ("Use this Claude account for this command?" if kind == "authorize"
                else f"Run {'this model' if count == 1 else 'these models'}?")
    return affirmative(terminal_answer(f"\n{text}\n\n{question} [y/N] "))


AUTO_STOPS = ("Stops for a person at: a specification that is not ready, risk deep, a changed source, a blocked "
              "build, a review that needs more evidence, and a second round of model calls beyond the approved ones.")
# An automatic run never approves a task of this risk: a person does. Risk security is approved automatically,
# and still gets its independent security review of the plan and of the candidate, which must end in APPROVED.
PERSON_RISKS = {"deep"}


AUTO_HELP = ("answer the approvals for this one command and end in a local commit on verrun/ID; nothing is "
             "merged or pushed, and it stops for a person at anything unexpected")
MAX_CALLS_HELP = ("with --auto: the most model calls the task may use in total; by default the planned ones and "
                  "one round more, a plan revision or a correction with its reviews")


def calls_ahead(flow, planned=None):
    """Model calls of this task that were made, plus the approved ones that have not started yet."""
    made = flow.calls_made()
    allowance = flow.data.get("model_calls")
    if allowance is None:
        return made + len(flow.planned_calls() if planned is None else planned)
    return made + sum(max(0, count - allowance["started"].get(stage, 0))
                      for stage, count in allowance["planned"].items())


@dataclass
class Auto:
    """One command typed with --auto: the yes a person would give, and the cases where it stops instead.

    It lasts for that command and is never read from a settings file. Its approvals go through the same
    rules as a person's, bound to the same hashes, and are stored with the command as their actor.
    """
    typed: str                 # the command as the owner typed it
    limit: int | None = None   # --max-calls: the most model calls the task may have used when this command ends
    person: bool = False       # the owner sits at this command's terminal and interactive use is on

    def flags(self):
        """The flags that continue this run automatically: --auto, and the --max-calls the owner typed, unchanged."""
        return ["--auto", *(["--max-calls", str(self.limit)] if self.limit is not None else [])]

    @property
    def actor(self):
        return f"automatic · {self.typed}"

    def within(self, flow, extra=0, planned=None):
        """Whether the task stays inside the typed --max-calls with `extra` more calls. None typed: it does."""
        return self.limit is None or calls_ahead(flow, planned) + extra <= self.limit

    def asks(self, flow):
        """The risk of this task when its approvals are asked of the owner at this terminal, else None.

        Auto never approves such a task. With the owner there, the question is put where they sit instead of
        ending the command and naming `approve`: the answer is theirs, and is stored as theirs."""
        risk = (flow.data.get("refinement") or {}).get("risk")
        return risk if self.person and risk in PERSON_RISKS else None

    def refusal(self, flow, label, calls, offer, asked=False):
        """Why this approval is left to a person, or None when the automatic run may give it.
        asked: the owner answers this one at the terminal, so the risk is no reason to stop. The others are."""
        risk = (flow.data.get("refinement") or {}).get("risk")
        if label == "new source baseline":
            return "the source, the specification or the Verrun rules changed since the last approval"
        if risk in PERSON_RISKS and not asked:
            return f"the task's risk is {risk}, which a person approves"
        if calls is not None and not self.within(flow, planned=calls):
            return (f"the task would use {calls_ahead(flow, calls)} model calls, more than the {self.limit} "
                    "this command allows (--max-calls)")
        if label == "final" and not offer:
            return "no local commit can be made of the candidate, so a person decides what happens to it"
        return None

    def more(self, flow):
        """The answer to model calls beyond the approved ones.

        With --max-calls: yes while the task stays inside it. Without: yes to one round for the task, which is
        one question, a plan revision or a correction together with the reviews it needs. A task that has had
        extra calls before, from this run or from the owner's own yes, waits for a person."""
        def answer(calls, reason, approved):
            if self.limit is not None:
                allowed = self.within(flow, extra=len(calls))
                rule = f"{'allowed' if allowed else 'not allowed'} within the limit of {self.limit}"
            else:
                allowed = not flow.data["model_calls"]["extra"]
                rule = ("allowed as the one round an automatic run takes by itself" if allowed
                        else "not allowed: the task has had its one round, and another waits for you")
            print(f"[VERRUN] Automatic run · {len(calls)} model call{'s' * (len(calls) > 1)} beyond the "
                  f"{approved} approved · {rule} · why: {reason}", flush=True)
            return allowed
        return answer


def ask_for_more(flow):
    """The owner's answer to model calls beyond the number approved with the scope."""
    def ask(calls, reason, approved):
        heading = (f"{len(calls)} call{'s' * (len(calls) > 1)} beyond the {approved} you approved for "
                   f"{flow.task['id']}\n  Why: {reason}")
        try:
            return model_confirm(model_block(heading, calls), "extra", len(calls))
        except Blocked:
            return False  # no terminal to ask at: nothing starts
    return ask


def setup_required(reason, then):
    """No model call starts without the project's consent: which one is missing, and the two commands that go on."""
    print("\n".join(["", "[VERRUN] Verrun setup required", "", reason, "", "Run:", f"  {cli()} setup", "",
                     "Then:", f"  {then}", "", "No model call was started."]), flush=True)


SUBSCRIPTION_REASON = ("This project has no saved confirmation that your subscriptions may be used, with paid "
                       "overages and additional API spending disabled.")


def signed_out(error):
    """The provider whose sign-in is missing or expired, when that is what stopped the task."""
    if isinstance(error, SignInRequired) or isinstance(error, ProcessFailure) and error.kind == "authentication":
        return getattr(error, "provider", None)
    return None


def step_name(flow):
    stage = views.effective_stage(flow.data)
    return next((name for name, stages in views.STEPS if stage in stages), stage)


def limit_reached(flow, error):
    """The typed --max-calls is used up: nothing more starts, and only the owner can raise it."""
    print("\n".join(["", "[VERRUN] Model call limit reached", "", f"  Task         {flow.task['id']}",
                     f"  Calls used   {error.made}", f"  Limit        {error.limit}", f"  Next step    {step_name(flow)}",
                     "", "No additional model call was started.", "Your task and candidate are saved.", "",
                     "To continue, explicitly increase --max-calls."]), flush=True)


def sign_in_required(flow, provider):
    """A sign-in ended or was never made: what is kept, and the two commands that go on. Nothing signs in here."""
    print("\n".join(["", "[VERRUN] Authentication required", "", f"  Provider   {NAMES.get(provider, provider)}",
                     f"  Task       {flow.task['id']}", f"  Stage      {step_name(flow)}", "",
                     "The task, its approvals, the candidate and earlier build results are saved. Nothing "
                     "switches to paid usage or to another provider.", "", "Run:", f"  {cli()} setup", "",
                     "Continue:", f"  {views.command(flow, 'resume', live=True)}"]), flush=True)


def claude_reason(roles):
    return (f"Claude is configured for {', '.join(roles)}, but this project has no saved authorization to use "
            "your Claude subscription.")


def permissions(cfg, args):
    """Subscription use and Claude use for one command: given by its flags, or saved for this project by setup.

    Nothing else gives them: not the shared configuration, not a signed-in CLI, not a provider remembered for a task.
    """
    saved = cfg["verrun"]
    return (getattr(args, "subscription_only", False) or saved.get("subscription_confirmed", False),
            getattr(args, "authorize_claude", False) or saved.get("claude_authorized", False))


def claude_unauthorized(flow, calls):
    """The roles among these calls that run on Claude when this command was not allowed to use it."""
    if getattr(flow.providers, "claude", True):
        return []
    return list(dict.fromkeys(call["role"] for call in calls if call["provider"] == "claude"))


def claude_note(roles, also="also "):
    return (f"Claude is the model for {', '.join(roles)}. Your yes {also}authorizes this Claude account for "
            f"this command. Nothing is saved: {cli()} setup saves it for this project.")


def authorize_claude(flow, roles):
    """The owner's yes, at the terminal, to this Claude account for this one command.

    The same authorization as --authorize-claude, given after the roles Claude runs were shown. Without a
    terminal there is nobody to ask, so the answer is no and the flag is the only way.
    """
    try:
        allowed = model_confirm("[MODEL] " + claude_note(roles, also=""), "authorize")
    except Blocked:
        allowed = False
    if allowed:
        flow.providers.claude = True
    return allowed


def review_copies(flow):
    """Before and after copies of the files the candidate changes, for any tool that compares two folders.

    Read-only copies under the task's ignored local directory, rewritten on every call. The candidate is
    the edit set in the task state and an approval is bound to its hash, so editing a copy changes neither.
    """
    review = safe_path(flow.state.directory, "review")
    shutil.rmtree(review, ignore_errors=True)
    before, after = review / "before", review / "after"
    for folder in (before, after):
        folder.mkdir(parents=True, mode=0o700)
    for name, content in sorted(flow.data["edits"].items()):
        source = safe_path(flow.root, name)
        if source.is_file():
            atomic_write(safe_path(before, name), source.read_bytes(), mode=0o400)
        atomic_write(safe_path(after, name), content.encode(), mode=0o400)
    return before, after


def mirror(flow, screen, *, offer=False, always=False, announce=True):
    """Write the candidate into the task's IDE worktree when the owner has asked for one.

    A view for the owner's editor. It never stops a task: whatever goes wrong here is said once and the
    run continues, because the candidate, its build checks and its approvals do not depend on it.
    """
    wanted = always or (screen is not None and screen.options["worktree"] == "on")
    if not wanted or "baseline" not in flow.data or not (always or flow.has_approval("baseline")):
        return None

    def say(message):
        if getattr(flow, "worktree_said", None) != message:
            flow.worktree_said = message
            print(f"[VERRUN] IDE worktree · {message}", flush=True)

    try:
        shown = worktree.sync(flow.root, flow.state.directory, flow.task["id"], flow.data["baseline"],
                              flow.data["edits"], flow.cfg["quality"]["build_directories"])
    except Exception as error:  # whatever it is, the view is not worth a stopped run
        detail = getattr(error, "stderr", None)
        known = isinstance(error, (VerrunError, OSError, subprocess.SubprocessError))
        say("not updated: " + (detail.decode(errors="replace").strip() if detail else
                               str(error) if known else f"{type(error).__name__}: {error}"))
        return None
    if shown["moved"]:
        say(f"not updated: {shown['moved']}")
    elif shown["outdated"]:
        say(f"still shows the previous baseline, because these files were changed there: "
            f"{', '.join(shown['foreign'])}. Restore or move them, or delete the folder, and it is written again.")
    elif shown["foreign"]:
        say(f"left as they were changed there, and not part of the candidate: {', '.join(shown['foreign'])}")
    if shown["created"] and announce:
        say(f"{shown['path']}\n  Open that folder in your IDE. Its local changes are the candidate, "
            "updated after each stage.")
        viewer = screen.options["diff_viewer"] if screen else None
        if offer and viewer in {"intellij", "vscode"}:
            try:
                if affirmative(terminal_answer(f"\nOpen it in {VIEWERS[viewer]} now? y or yes opens it, "
                                               "Enter or n skips: ")):
                    screen.open_project(viewer, shown["path"])
            except Blocked:
                pass  # No terminal to ask at. The folder is named above.
    return shown


def current(shown):
    """Whether the worktree was written from the candidate just now, so that its local changes can stand for it."""
    return bool(shown) and not (shown["outdated"] or shown["moved"])


def review(flow, screen, found, viewer=None, shown=None):
    """Show the candidate where the owner prefers to read it. Nothing is applied anywhere.

    shown is the task's IDE worktree as mirror() left it, from a caller that holds the task lock.
    """
    project = viewer is None and screen.options["worktree"] == "on"
    viewer = viewer or screen.options["diff_viewer"]
    if viewer == "terminal":
        screen.diff(found["diff"])
        return
    if project and viewer in {"intellij", "vscode"} and current(shown):
        print(f"Opened the task's worktree in {VIEWERS[viewer]}:" if screen.open_project(viewer, shown["path"])
              else f"Could not start {VIEWERS[viewer]}. Open this folder yourself:")
        print(f"  {shown['path']}\nIts local changes are the candidate. Editing there changes nothing: the "
              "candidate, its checks and your working tree stay as they are.", flush=True)
        return
    before, after = review_copies(flow)
    if viewer == "manual":
        print("Compare these two folders in the tool you prefer:")
    elif screen.open_viewer(viewer, before, after, sorted(flow.data["edits"])):
        print(f"Opened the candidate in {VIEWERS[viewer]}:")
    else:
        print(f"Could not start {VIEWERS[viewer]}. Compare these two folders yourself, or read the diff here "
              f"with {views.command(flow, 'diff')}:")
    print(f"  before  {before.relative_to(flow.root).as_posix()}\n  after   {after.relative_to(flow.root).as_posix()}")
    print("They are read-only copies of the changed files. Editing them changes nothing: the candidate, its "
          "checks and your working tree stay as they are.", flush=True)


def offer_review(flow, screen):
    """Before the final approval: offer the verified candidate in the owner's preferred viewer."""
    found = views.candidate(flow)
    if not (screen and found and found["verified"]):
        return
    shown = mirror(flow, screen)
    if shown and shown["moved"]:
        print(f"\nThe IDE worktree does not show this candidate: {shown['moved']}\n"
              "You approve the candidate in the task state; the worktree is not part of it.", flush=True)
    elif shown and (shown["foreign"] or shown["outdated"]):
        print(f"\nThe IDE worktree differs from this candidate in: {', '.join(shown['foreign'])}. "
              "You approve the candidate; those files are not part of it.", flush=True)
    elif shown:
        print(f"\nThe IDE worktree shows exactly this candidate: {shown['path']}", flush=True)
    viewer = screen.options["diff_viewer"]
    place = "here" if viewer == "terminal" else f"in {VIEWERS[viewer]}"
    try:
        if viewer == "manual" or affirmative(terminal_answer(
                f"\nLook at the candidate's changes {place} before you decide? y or yes shows them, "
                "Enter or n skips: ")):
            review(flow, screen, found, shown=shown)
    except Blocked:
        return  # No terminal to ask at: the approval itself will say so.


def offer_plan(flow, screen):
    """Before the plan approval: offer to show the plan where the owner is asked, as the candidate is offered
    before the final approval. Without it, reading the plan means declining, `show --plan` and `resume`."""
    if not screen or "plan" not in flow.data:
        return
    try:
        if affirmative(terminal_answer("\nRead the plan here before you decide? y or yes shows it, "
                                       "Enter or n skips: ")):
            plan = flow.read_artifact(flow.data["plan"])
            print(flush=True)
            screen.markdown(plan)
    except Blocked:
        return  # No terminal to ask at, or a plan that cannot be read: the approval itself will say so.


def commit_offer(flow):
    """The branch a local commit can be offered on with the final approval, or None with the reason printed."""
    try:
        if commit.available(flow) is None:
            return commit.branch(flow.task["id"])
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        print(f"[VERRUN] No local commit is offered: {error}", flush=True)
    return None


def commit_command(flow, first=None, *, approved=False):
    """Put the approved candidate on a branch of its own as one commit. Nothing is merged, pushed or applied.

    approved: the owner asked for the commit in the answer that approved the candidate, so that was the
    confirmation. A commit that cannot be made then leaves the approval as it is.
    """
    key = flow.task["id"]
    try:
        planned = commit.plan(flow, first)
        made = planned["existing"]
        if made:
            print(f"{key} is already committed: {made[:10]} on {planned['branch']}. Nothing was created.")
        else:
            print("\n".join([f"{key} · the approved candidate as one local commit",
                             f"  Branch    {planned['branch']}, new, from the approved baseline {planned['base'][:10]}",
                             f"  Files     {', '.join(sorted(planned['edits']))}",
                             f"  Message   {planned['message'].splitlines()[0]}"]), flush=True)
            if not approved and not affirmative(terminal_answer(
                    "\nYour working tree, your index and the branch you are on are not touched.\n"
                    "Create this branch and commit? y or yes creates it, Enter or n declines: ")):
                print(f"Nothing was created. {planned['position']}")
                return 1
            made = commit.create(flow.root, planned)
            print(f"Committed {made[:10]} on {planned['branch']}. Nothing was merged or pushed.")
        print(planned["position"])
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        print(f"[VERRUN] Not committed: {error}", file=sys.stderr)
        if approved:
            print(f"The approval stands. When that is solved: {views.command(flow, 'commit')}", file=sys.stderr)
        return 1
    retire_worktree(flow)
    return 0


def retire_worktree(flow):
    """After a commit the IDE worktree has done its job. It goes, unless it holds something the owner made.

    The same check as ./verrun worktree ID --remove. Whatever happens here, the commit stands.
    """
    key, place = flow.task["id"], worktree.location(flow.root, flow.task["id"])
    if not place.exists():
        return
    try:
        kept = worktree.remove(flow.root, flow.state.directory, key, flow.cfg["quality"]["build_directories"])
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        print(f"[VERRUN] IDE worktree · not removed: {error}", flush=True)
        return
    if kept:
        print("\n".join([f"[VERRUN] IDE worktree · kept, because Verrun did not write these: {place}",
                         *("  " + name for name in kept),
                         f"Move or restore them, then: {views.command(flow, 'worktree', '--remove')}"]), flush=True)
    else:
        print(f"[VERRUN] IDE worktree · removed: {place}", flush=True)


def approval_boundary(flow, kind=None, *, verbose=False, screen=None, auto=None):
    """Explain the pending approval, ask for it, and confirm what was stored.

    auto: the command was typed with --auto. The same explanation is printed and the same binding is
    stored; the answer comes from Auto.refusal instead of the terminal.
    """
    def approve(name):
        asked, wanted, planned, refused = [], [], [], []
        risk = auto.asks(flow) if auto else None  # set: this approval is the owner's own, asked here

        def confirm(label, binding):
            asked.append(label)
            offer = commit_offer(flow) if label == "final" else None
            planned[:] = []
            calls = None
            try:
                calls = flow.planned_calls() if label in {"baseline", "new source baseline"} else None
                summary = views.approval_summary(flow, label, binding, verbose=verbose, calls=calls)
                planned[:] = [calls] if calls is not None and summary else []
            except (VerrunError, KeyError, OSError):
                # The explanation is a convenience. The exact identity can always be approved as it is.
                summary = False
            if summary is None:
                print("[VERRUN] The source changed while this approval was prepared. Nothing was approved; "
                      "run the command again.", flush=True)
                return False
            if auto:
                refused[:] = [reason for reason in [auto.refusal(flow, label, calls, offer, asked=bool(risk))] if reason]
            if auto and risk and not refused:
                print(f"\n[VERRUN] Automatic run · the task's risk is {risk}, which a person approves. "
                      "You are asked here; nothing is approved without your answer.", flush=True)
                answer = terminal_confirm(label, binding, summary or None, commit=offer)
            elif auto:
                print("\n" + (summary or f"Approve {label} for this exact identity?\n{json.dumps(binding, indent=2)}"),
                      flush=True)
                answer = False if refused else "commit"
            else:
                answer = terminal_confirm(label, binding, summary or None, commit=offer)
            wanted[:] = [bool(offer) and answer == "commit"]
            return answer

        done = flow.approve(name, confirm, **({"actor": auto.actor} if auto and not risk else {}))
        if done and name == "baseline" and asked:
            # The model calls that were shown are the ones approved. Shown none: every call asks first.
            flow.grant(planned[0] if planned else [])
        if done:
            # A security task that nobody was asked about says so at each approval: it is never approved quietly.
            by = (f" Automatically, by {auto.typed}" + (
                " · risk security, with the independent security review of the plan and of the candidate"
                if flow.security_review() else "")) if auto and not risk else ""
            print("\n" + views.approved_text(flow, asked[-1] if asked else name) + by, flush=True)
            if wanted == [True]:
                print(flush=True)
                commit_command(flow, approved=True)
        elif refused:
            print(f"\n[VERRUN] Automatic run stopped before this approval: {refused[0]}. Nothing was approved. "
                  f"A person decides from here: {views.command(flow, 'approve')}", flush=True)
        elif asked:
            print("\nNot approved. Nothing was changed.", flush=True)
        return done

    stage = flow.data["stage"]
    if kind == "baseline" or stage in {"BACKLOG", "REFINED"}:
        return approve("baseline")
    if stage == "PLAN_APPROVAL_REQUIRED":
        if not flow.has_approval("baseline") and not approve("baseline"):
            return False
        if not auto or auto.asks(flow):
            offer_plan(flow, screen)
        return approve("plan")
    if stage == "FINAL_APPROVAL_REQUIRED":
        if not auto or auto.asks(flow):
            offer_review(flow, screen)
        return approve("final")
    raise Blocked("This stage is not awaiting approval")


def look(flow):
    """Check a task against the current source without changing anything. Returns what needs attention."""
    try:
        flow.prepare(write=False)
    except (Blocked, FileNotFoundError) as error:
        return str(error)
    return None


def describe(flow, *, attention=None, verbose=False, full=False, gap=True):
    """Print where the task is, why it stopped if it did, and the exact command that comes next."""
    info = views.status(flow, attention)
    print("\n" * gap + views.status_text(info, views.technical(flow) if verbose else None, full=full), flush=True)
    return info


def build_parser():
    parser = argparse.ArgumentParser(prog=cli(), usage=f"{cli()} COMMAND [options]", description=HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"verrun {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND", prog=cli(),
                                     help=argparse.SUPPRESS)
    technical = "also show hashes, paths and timings"
    machine = "print one JSON document instead of text"
    commands.add_parser("init", help="read the repository you are in and prepare it for Verrun")
    commands.add_parser("setup", help="check this machine and create personal settings")
    doctor = commands.add_parser("doctor", help="check tools, providers and configuration")
    doctor.add_argument("--json", action="store_true", help=machine)
    doctor.add_argument("--auth", action="store_true",
                        help="also ask each configured provider's CLI whether it is signed in (no model call)")
    commands.add_parser("list", help="all tasks, one line each").add_argument(
        "--json", action="store_true", help=machine)
    status = commands.add_parser("status", help="where each task is and what to run next")
    status.add_argument("task", nargs="?")
    status.add_argument("--verbose", action="store_true", help=technical)
    status.add_argument("--json", action="store_true", help=machine)
    commands.add_parser("backlog", help="the historical findings and the task list")
    commands.add_parser("config", help="show or change your personal settings").add_argument(
        "words", nargs=argparse.REMAINDER, metavar="SETTING VALUE",
        help="nothing to show them, or: diff-viewer terminal|intellij|vscode|manual|custom [command ...], "
             "or: worktree on|off")
    models = commands.add_parser("models")
    models.add_argument("--pipeline")
    models.add_argument("--catalog", action="store_true", help="official non-inference catalog/auth probes")
    for name in ("new", "intake"):
        sub = commands.add_parser(name, usage=f'{cli()} new [KIND] "DESCRIPTION" [options]' if name == "new" else None)
        if name == "new":
            sub.add_argument("words", nargs="+", metavar='[KIND] "DESCRIPTION"',
                             help=f"what you want, in quotes; KIND is feature unless you name one of: "
                                  f"{', '.join(sorted(KINDS))}")
        else:
            sub.add_argument("file", type=Path)
            sub.add_argument("--kind", choices=sorted(KINDS), default="feature")
        sub.add_argument("--priority", choices=sorted(PRIORITIES))
        sub.add_argument("--depends-on", action="append", default=[])
        if name == "new":
            sub.add_argument("--subscription-only", action="store_true",
                             help="for this command only: attest that subscription usage is authorized and overages are off (setup saves it)")
            sub.add_argument("--authorize-claude", action="store_true",
                             help="for this command only: authorize this Claude account (setup saves it for the project)")
            sub.add_argument("--auto", action="store_true", help=AUTO_HELP)
            sub.add_argument("--max-calls", type=int, metavar="N", help=MAX_CALLS_HELP)
    for name in ("show", "diff", "worktree", "commit", "refine", "plan", "review-plan", "approve", "run", "resume",
                 "run-all", "report", "pause", "cancel"):
        sub = commands.add_parser(name)
        if name != "run-all":
            sub.add_argument("task")
        else:
            sub.add_argument("--priority", choices=sorted(PRIORITIES))
        sub.add_argument("--pipeline")
        if name in {"show", "report", "approve", "run", "resume", "refine"}:
            sub.add_argument("--verbose", action="store_true", help=technical)
        if name in {"show", "diff", "report"}:
            sub.add_argument("--json", action="store_true", help=machine)
        if name == "show":
            sub.add_argument("--plan", action="store_true", help="show the current plan instead of the specification")
        if name == "diff":
            sub.add_argument("--side-by-side", action="store_true", help="two columns; needs delta")
            sub.add_argument("--stat", action="store_true", help="only the changed files and line counts")
            sub.add_argument("--open", action="store_true",
                             help=f"show the changes in your preferred diff viewer ({cli()} config)")
            sub.add_argument("--viewer", choices=sorted(VIEWERS), help="use this viewer for this one command")
        if name == "worktree":
            sub.add_argument("--open", action="store_true", help=f"open the worktree in your editor ({cli()} config)")
            sub.add_argument("--remove", action="store_true",
                             help="remove the worktree, unless it holds changes Verrun did not write")
        if name == "commit":
            sub.add_argument("--message", help="the first line of the commit message instead of the generated one")
        if name in {"refine", "plan", "review-plan", "run", "resume", "run-all"}:
            sub.add_argument("--dry-run", action="store_true")
            sub.add_argument("--subscription-only", action="store_true",
                             help="for this command only: attest that subscription usage is authorized and overages are off (setup saves it)")
            sub.add_argument("--authorize-claude", action="store_true",
                             help="for this command only: authorize this Claude account (setup saves it for the project)")
            sub.add_argument("--retry-agent", action="store_true", help="request a fresh result instead of a cached artifact")
        if name in {"run", "resume"}:
            group = sub.add_mutually_exclusive_group()
            group.add_argument("--interactive", dest="interactive", action="store_true", default=None)
            group.add_argument("--non-interactive", dest="interactive", action="store_false")
            group.add_argument("--auto", action="store_true", help=AUTO_HELP)
            sub.add_argument("--max-calls", type=int, metavar="N", help=MAX_CALLS_HELP)
        if name == "refine":
            sub.add_argument("--provider", choices=sorted(ADAPTERS))
        if name in {"run", "resume"}:
            sub.add_argument("--provider", choices=sorted(ADAPTERS),
                             help="run the remaining model stages of this task on this signed-in provider; "
                                  "remembered for the task, and for claude it also authorizes Claude")
            sub.add_argument("--model", help="model for --provider instead of its default_model")
        if name == "resume":
            sub.add_argument("--recheck", action="store_true",
                             help="after failed build checks, build the same candidate again without a model call")
        if name == "approve":
            sub.add_argument("--baseline", action="store_true")
    return parser


def new_request(words):
    """The kind and the sentence of `new`: `new "sentence"` is a feature, `new bug "sentence"` names the kind."""
    usage = (f'Use: {cli()} new "what you want", or {cli()} new KIND "what you want" with KIND one of '
             + ", ".join(sorted(KINDS)))
    require(len(words) <= 2 and (len(words) == 1 or words[0] in KINDS), usage)
    require(words[-1].strip() and not (len(words) == 1 and words[0] in KINDS), usage)
    return (words[0] if len(words) == 2 else "feature"), words[-1]


def flow_for(root, cfg, task, state, args):
    subscription, claude = permissions(cfg, args)
    providers = Providers(cfg, subscription=subscription, claude=claude)
    providers.retry_agent = getattr(args, "retry_agent", False)
    # Dependencies a check downloads stay here between tasks, in the ignored local area (cache_env).
    kept = root / cfg["verrun"]["local_directory"] / "cache/consumers"
    return Workflow(root, cfg, task, state, providers, Quality(cfg, kept))


def show(flow, screen, args, *, dry=False):
    """The status block and one document: the specification, or with --plan the current plan."""
    attention = look(flow)
    wants_plan = getattr(args, "plan", False)
    try:
        plan = flow.read_artifact(flow.data["plan"]) if "plan" in flow.data else None
    except Blocked:
        plan = None
    specification = flow.spec_path.read_text() if flow.spec_path.is_file() else None
    if getattr(args, "json", False):
        emit({**views.status(flow, attention), "technical": views.technical(flow),
              "specification": specification, "plan": plan})
        return 0
    describe(flow, attention=attention, verbose=getattr(args, "verbose", False), full=True, gap=False)
    if dry:
        print("\nDry run: no model was called and nothing was approved, built or changed.")
        return 0
    document = plan if wants_plan else specification
    if document is None:
        print("\nNo plan yet." if wants_plan else "\nThe specification file is missing.")
        return 0
    print(flush=True)
    screen.markdown(document)
    if plan and not wants_plan:
        print(f"\nThere is a plan: {views.command(flow, 'show', '--plan')}")
    return 0


def diff(flow, screen, args):
    """Show the candidate's changes. Nothing is applied and the working tree is not touched."""
    attention = look(flow)
    found = views.candidate(flow)
    files = views.changes(found["diff"]) if found else []
    if args.json:
        emit({"id": flow.task["id"], "verified": bool(found and found["verified"]), "files": files,
              "diff": found["diff"] if found else "", "attention": attention})
        return 0
    if not found:
        print(f"{flow.task['id']} has no candidate changes yet.")
        if not screen.rich():
            return 0
        describe(flow, attention=attention)
        return 0
    summary = [f"{flow.task['id']} · candidate, " + ("verified by the build checks" if found["verified"]
                                                    else "in progress and not verified yet"),
               *("  " + line for line in views.changes_text(files))]
    if args.stat:
        print("\n".join(summary))
        return 0
    if args.open or args.viewer:
        print("\n".join(summary) + "\n", flush=True)
        shown = None
        if not args.viewer and screen.options["worktree"] == "on":
            try:
                with flow.state.lock():
                    shown = mirror(flow, screen)
            except Blocked:
                print("[VERRUN] IDE worktree · left as it is: a run owns this task and keeps it up to date")
        review(flow, screen, found, args.viewer, shown)
        return 0
    if not screen.rich():
        # Redirected or piped: exactly the patch, so it can go straight into a file or git apply --check.
        screen.write(found["diff"])
        return 0
    print("\n".join(summary) + "\n", flush=True)
    screen.diff(found["diff"], side_by_side=args.side_by_side)
    if attention:
        print(f"\nNote: {views.stopped_reason(flow.data, attention)}.")
    print("\nNothing was applied. Your working tree is unchanged.")
    return 0


def worktree_command(flow, screen, args):
    """Show, update, open or remove the task's IDE worktree. The candidate and its approvals are not touched."""
    key = flow.task["id"]
    try:
        if args.remove:
            kept = worktree.remove(flow.root, flow.state.directory, key, flow.cfg["quality"]["build_directories"])
            if kept:
                print("\n".join([f"Kept {worktree.location(flow.root, key)}.",
                                 "Verrun did not write these, so it does not delete them:",
                                 *("  " + name for name in kept),
                                 "Move or restore them, then run the command again."]))
                return 1
            print(f"{key} has no IDE worktree now. The candidate and its approvals are unchanged.")
            return 0
    except (VerrunError, OSError, subprocess.SubprocessError) as error:
        print(f"[VERRUN] IDE worktree · not removed: {error}", file=sys.stderr)
        return 1
    if "baseline" not in flow.data:
        print(f"{key} has no approved starting point yet, so there is nothing to show.")
        return 1
    shown = mirror(flow, screen, always=True, announce=False)
    if not shown:
        print(f"Nothing was created. {views.command(flow, 'status')} shows whether the task needs a new "
              "baseline first.")
        return 1
    files = len(flow.data["edits"]) - len([name for name in shown["foreign"] if name in flow.data["edits"]])
    print(f"{key} · IDE worktree" + (", created now" if shown["created"] else "") + f"\n  {shown['path']}")
    if current(shown):
        print(f"  Its local changes are the candidate: {files} file(s). The candidate itself is in the task "
              "state; nothing is read back from this folder.")
    viewer = screen.options["diff_viewer"]
    if args.open and viewer in {"intellij", "vscode"}:
        print(f"Opened it in {VIEWERS[viewer]}." if screen.open_project(viewer, shown["path"])
              else f"Could not start {VIEWERS[viewer]}. Open the folder yourself.")
    elif args.open:
        print(f"Open the folder in your editor, or choose one with {cli()} config diff-viewer intellij|vscode.")
    print(f"Remove it with {views.command(flow, 'worktree', '--remove')}")
    return 0


STOPPED = 2  # the exit code of an automatic run that stopped for a person; 0 is a commit, 1 a failed command


def auto_result(flow):
    """How an automatic run ended: 0 with the candidate committed on its branch, otherwise STOPPED."""
    key = flow.task["id"]
    try:
        made = flow.data["stage"] == "COMPLETED" and commit.recorded(flow.root, flow.candidate_hash())
    except (VerrunError, KeyError, OSError, subprocess.SubprocessError):
        made = None
    if made:
        print(f"\n[VERRUN] Automatic run finished: {key} is committed as {made[0][:10]} on {commit.branch(key)}. "
              "Nothing was merged or pushed: read it, then merge it yourself.", flush=True)
        return 0
    print(f"\n[VERRUN] Automatic run stopped for you at {key}. See Next above.", flush=True)
    return STOPPED


def start(root, cfg, flow, screen, args, session, typed, carried=None):
    """At a terminal, `new` goes on from the registered sentence: one question before the first model call,
    the scope approval, which also covers the planned calls, and the final approval. Every no stops here
    with the task saved, and the step-by-step commands still work from wherever it stopped."""
    key, auto = flow.task["id"], args.auto
    step = views.next_step(flow)
    stepwise = ["Next: " + step["text"], *("  " + line for line in step["commands"])]
    flags = ["--" + name for name in ("subscription-only", "authorize-claude") if getattr(args, name.replace("-", "_"))]
    # The pipeline is chosen by the refinement, so this is the default pipeline's answer. The run checks
    # the chosen one again before the scope is approved.
    likely = []
    for stage, role in (("refine", "refiner"), ("tests", "test_writer"), ("implement", "developer"),
                        ("final-review", "code_reviewer")):
        try:
            likely.append(flow.call(stage, role))
        except (Blocked, KeyError):
            pass
    claude = claude_unauthorized(flow, likely)
    first = model_block("1 planned call before there is a specification to approve", [flow.call("refine", "refiner")])
    if auto and claude:
        setup_required(claude_reason(claude) + " Nobody is asked in an automatic run.", typed)
        return STOPPED
    if auto:
        print(f"[VERRUN] Automatic run · {typed}\n  {AUTO_STOPS}\n\n{first}", flush=True)
    else:
        try:
            go = model_confirm(first + ("\n\n" + claude_note(claude) if claude else ""), "start")
        except Blocked:
            go = False
        if not go:
            print("\n".join(["No model was called.", *stepwise]))
            return 0
    if claude:
        flow.providers.claude = True
        flags.append("--authorize-claude")
    code = main(["refine", key, *flags], root, session=session, chained=True, typed=typed, carried=carried)
    state = State(flow.state.directory, flow.task)
    if code or state.data["stage"] != "REFINED" or state.data["refinement"]["outcome"] != "ready":
        if auto and state.data["stage"] == "REFINED":
            print(f"\n[VERRUN] Automatic run stopped: the refinement says {state.data['refinement']['outcome']}, "
                  "not ready. Nothing was approved.")
        return STOPPED if auto and state.data["stage"] != "FAILED" else code
    print(f"\nSpecification · {flow.spec_path.relative_to(root).as_posix()}\n", flush=True)
    screen.markdown(flow.spec_path.read_text())
    print(flush=True)
    if auto:
        flags += ["--auto", *(["--max-calls", str(args.max_calls)] if args.max_calls is not None else [])]
    return main(["run", key, *flags], root, session=session, typed=typed)


def main(argv=None, root=None, *, session=None, chained=False, typed=None, carried=None):
    """root: the repository to work on. None: the Git repository the owner stands in, so Verrun started by its
    full path works on that one; Verrun's own checkout outside any repository, as before.
    session: the model calls of the command the owner typed, shared by the commands it runs in turn.
    chained: this command is one of those, so the next one says what there is to say.
    typed: the command the owner typed, when this one was started by it.
    carried: the Auto of that command, for a step it runs that has no --auto of its own (the refinement)."""
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        build_parser().print_help()
        return 0
    args = build_parser().parse_args(argv)
    direct = typed is None
    typed = typed or shlex.join([cli(), *argv])
    if args.command == "new":
        args.kind, args.description = new_request(args.words)
    wants_auto = getattr(args, "auto", False)
    limit = getattr(args, "max_calls", None)
    require(limit is None or (wants_auto and limit > 0), "--max-calls N goes with --auto, and N is at least 1")
    auto = Auto(typed, limit) if wants_auto else carried
    session = [] if session is None else session
    # init and setup prepare the checkout the owner stands in, a linked worktree included. Task commands keep
    # working on Verrun's own checkout for its own repository and its worktrees, as before.
    standing = (initialize.git_root(Path.cwd()) if args.command in {"init", "setup"}
                else initialize.target_root(Path.cwd(), ROOT)) if root is None else root
    # Outside any Git repository only Verrun's own folder is a place to work in (a candidate copy of the engine
    # has no .git): anywhere else a command would quietly work on Verrun's checkout instead of the owner's.
    require(standing is not None or Path.cwd().resolve().is_relative_to(ROOT.resolve()),
            f"{args.command} works on a Git repository. Run it from inside one, or run git init first.")
    root = standing or ROOT
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if args.command == "init":
        require(standing is not None, "init works on a Git repository. Run it from inside one, or run git init first.")
        require((root / ".verrun").exists() or not (root / initialize.EARLIER).is_dir(), initialize.earlier_settings(root))
        code = initialize.init(root, ROOT, ask=input if interactive else None)
        # Documents and settings are ready and someone can answer: offer the setup that comes next anyway.
        if code != 0 or not interactive or not initialize.continue_to_setup(root, ROOT, input):
            return code
        args.command = "setup"
    if not (root / ".verrun/verrun.toml").is_file():
        require(not (root / initialize.EARLIER).is_dir(), initialize.earlier_settings(root))
        raise Blocked(f"Verrun is not set up in {root}. Start with: {initialize.command(root, ROOT)} init")
    if initialize.context_only(root):
        if args.command == "setup":
            return initialize.context_setup(root, ROOT, ask=input if interactive else None)
        cmd = initialize.command(root, ROOT)
        if args.command == "doctor":  # reads the machine: what is installed counts before the project has checks
            found = survey(root, initialize.context_report(root, ROOT), auth=args.auth)
            emit(found) if args.json else print("\n".join([doctor_text(root, found, next_step=False), "", "Next",
                                                            "  " + initialize.NO_CHECKS + f" Then: {cmd} doctor"]))
            return 1
        if args.command == "models":
            code = show_models(root, initialize.context_report(root, ROOT), args)
            print("\nThese are the engine's defaults. " + initialize.NO_CHECKS)
            return code
        raise Blocked(f"Verrun cannot run {args.command} in this repository yet: .verrun/verrun.toml does not "
                      f"say how to build and test it. What works here now: {cmd} init, {cmd} setup, {cmd} doctor and "
                      f"{cmd} models. " + initialize.NO_CHECKS)
    cfg = load_config(root / ".verrun/verrun.toml")
    load_tasks(root, cfg)
    command = args.command
    screen = Display(cfg.get("display"), plain=getattr(args, "json", False))
    local = safe_path(root, cfg["verrun"]["local_directory"])
    if command in {"new", "intake"}:
        text = args.description if command == "new" else args.file.read_text()
        priority = args.priority or {"security": "P0", "bug": "P1"}.get(args.kind, "P2")
        key, created = register(root, cfg, text, args.kind, priority, args.depends_on, imported=command == "intake")
        print(f"[VERRUN] {key} · {'registered' if created else 'duplicate of existing task'}")
        cfg["tasks"].clear()
        load_tasks(root, cfg)
        task = cfg["tasks"][key]
        flow = flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args)
        if auto and not flow.providers.subscription:
            setup_required(SUBSCRIPTION_REASON, typed)
            return STOPPED
        if auto and not (command == "new" and flow.data["stage"] == "BACKLOG"):
            print("[VERRUN] Automatic run not started: the task already exists and is past its registration. "
                  f"Continue it with {views.command(flow, 'resume', *auto.flags())}")
            return STOPPED
        if command == "new" and flow.data["stage"] == "BACKLOG" and flow.providers.subscription and (
                auto or (cfg["verrun"].get("interactive", True) and at_terminal())):
            return start(root, cfg, flow, screen, args, session, typed, auto)
        step = views.next_step(flow)
        print("\n".join(["Next: " + step["text"], *("  " + line for line in step["commands"])]))
        return 0
    if command == "doctor":
        found = survey(root, cfg, auth=args.auth)
        verdict = ready(found)
        emit(found) if args.json else print(doctor_text(root, found))
        return 0 if verdict else 1
    if command == "setup":
        return setup(root, cfg, ask=input if interactive else None)
    if command == "config":
        return configure(root, cfg, args.words)
    if command == "models":
        return show_models(root, cfg, args)
    if command == "list":
        entries = views.task_list(root, cfg, local)
        emit({"tasks": entries}) if args.json else print(views.list_text(entries))
        return 0
    if command == "backlog":
        backlog = root / ".verrun/BACKLOG.md"  # optional: a project's own list of recommendations
        if backlog.is_file():
            screen.markdown(backlog.read_text())
        print("\n" + views.list_text([e for e in views.task_list(root, cfg, local)]))
        return 0
    if command == "run-all":
        pending = sorted(((key, task) for key, task in cfg["tasks"].items()
                          if not args.priority or task.get("priority", "P2") == args.priority),
                         key=lambda pair: (pair[1].get("priority", "P2"), pair[0]))
        completed = {key for key, task in cfg["tasks"].items()
                     if State(safe_path(local, task["id"]), task).data["stage"] == "COMPLETED"}
        pending = [(key, task) for key, task in pending if key not in completed]
        if args.dry_run:
            for key, task in pending:
                stage = State(safe_path(local, task["id"]), task).data["stage"]
                waiting = set(task.get("dependencies", [])) - completed
                print(f"[VERRUN] Batch preview · {key} · {stage}"
                      + (f" · waiting for {', '.join(sorted(waiting))}" if waiting else ""))
            return 0
        while pending:
            eligible = next(((key, task) for key, task in pending
                             if set(task.get("dependencies", [])) <= completed), None)
            require(eligible is not None, "Batch has unmet dependencies")
            key, task = eligible
            pending.remove(eligible)
            print(f"[VERRUN] Batch · {key}")
            flags = ["--" + opt for opt in ("subscription-only", "authorize-claude", "retry-agent")
                     if getattr(args, opt.replace("-", "_"), False)]
            if args.pipeline:
                flags += ["--pipeline", args.pipeline]
            result = main(["run", key, "--non-interactive", *flags], root)
            if result or State(safe_path(local, task["id"]), task).data["stage"] != "COMPLETED":
                print(f"[VERRUN] Batch stopped at {key}")
                return result
            completed.add(key)
        return 0

    def find(name):
        return cfg["tasks"].get(name) or next((t for t in cfg["tasks"].values() if t["id"] == name), None)

    if command == "status":
        if args.task and not find(args.task):
            raise Blocked(f"Unknown task: {args.task}. See {cli()} list.")
        blocks = []
        order = {entry["id"]: index for index, entry in enumerate(views.task_list(root, cfg, local))}
        for task in ([find(args.task)] if args.task
                     else sorted(cfg["tasks"].values(), key=lambda item: order[item["id"]])):
            flow = flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args)
            if flow.data.get("timing", {}).get("active"):
                flow.collect_runs()  # include calls that finished since the live command started
            info = views.status(flow, look(flow))
            detail = views.technical(flow) if args.verbose or args.json else None
            blocks.append({**info, "technical": detail} if args.json else views.status_text(info, detail))
        if args.json:
            emit({"tasks": blocks})
        else:
            print("\n\n".join(blocks) if blocks else views.list_text([]))
        return 0
    task = find(args.task)
    if not task and command == "show" and re.fullmatch(r"R(?:[1-9]|1[0-2])", args.task):
        backlog = root / ".verrun/BACKLOG.md"
        for section in re.split(r"(?=^## R\d+\b)", backlog.read_text() if backlog.is_file() else "", flags=re.M):
            if section.startswith("## " + args.task + " "):
                screen.markdown(section.strip())
                return 0
    if not task:
        raise Blocked(f"Unknown task: {args.task}. See {cli()} list.")
    if args.pipeline and args.pipeline not in cfg["pipelines"]:
        raise Blocked(f"Unknown pipeline: {args.pipeline}")
    directory = safe_path(local, task["id"])
    state = State(directory, task, None if command == "refine" else args.pipeline)
    dry = getattr(args, "dry_run", False)
    if command in {"worktree", "commit"}:
        with state.lock():  # both write or remove the worktree, so never beside a run of the same task
            state = State(directory, task, args.pipeline)
            flow = flow_for(root, cfg, task, state, args)
            return commit_command(flow, args.message) if command == "commit" else worktree_command(flow, screen, args)
    if command in {"show", "diff"} or dry:
        flow = flow_for(root, cfg, task, state, args)
        return diff(flow, screen, args) if command == "diff" else show(flow, screen, args, dry=dry)
    verbose = getattr(args, "verbose", False)
    with state.lock():
        state = State(directory, task, None if command == "refine" else args.pipeline)
        flow = flow_for(root, cfg, task, state, args)
        flow.on_stage = lambda: mirror(flow, screen)
        flow.verbose, flow.session = verbose, session
        if auto:
            flow.auto_flags = auto.flags  # every command it prints continues automatically, with the same limit
            flow.call_limit = auto.limit
        try:
            if command in {"pause", "cancel"}:
                # Before the identity check: stopping a task approves nothing, so it never needs a new
                # baseline first. A change in the source is still found when the task is taken up again.
                if flow.data["stage"] == "COMPLETED":
                    raise Blocked("Task already completed")
                state.move("PAUSED" if command == "pause" else "CANCELLED", "Requested from terminal")
                describe(flow)
                return 0
            if command == "approve" and args.baseline:
                if not flow.data.get("stale"):
                    try:
                        flow.prepare()
                    except Blocked:
                        if not flow.data.get("stale"):
                            raise
                if not approval_boundary(flow, "baseline", verbose=verbose, screen=screen):
                    return 1
                describe(flow)
                return 0
            if command == "refine" and not flow.data["approvals"]:
                # Nothing approved yet, so drift only means: start the refinement again.
                try:
                    flow.prepare()
                except Blocked:
                    if not flow.data.get("stale"):
                        raise
                    flow.require_refinement()
            flow.prepare()
            if getattr(args, "recheck", False) and (refusal := flow.recheck_refusal()):
                # A refused flag changes nothing: the task stays where it is, with its budget and approvals.
                print(f"[VERRUN] {refusal}", file=sys.stderr)
                return 1
            if command == "report":
                flow.collect_runs()
                info = views.status(flow)
                text = views.report_markdown(flow, info, verbose=verbose)
                saved = (state.directory / flow.artifact("REPORT.md", text)["path"]).relative_to(root).as_posix()
                if args.json:
                    emit({**info, "technical": views.technical(flow), "benchmark": views.measurements(flow, info),
                          "runs": flow.data["runs"],
                          "gates": flow.data["gates"], "events": flow.data["events"], "report": saved})
                else:
                    screen.markdown(text)
                    print(f"\nSaved as {saved}")
                return 0
            if command == "approve":
                if not approval_boundary(flow, "baseline" if args.baseline else None, verbose=verbose,
                                         screen=screen):
                    return 1
                describe(flow)
                return 0
            if not flow.providers.subscription:
                setup_required(SUBSCRIPTION_REASON, typed)
                return STOPPED if auto else 0
            if command in {"run", "resume"}:
                try:
                    choice = flow.choose_provider(args.provider, args.model)
                except Blocked as error:
                    # A refused switch changes nothing: the task stays at its checkpoint with its approvals.
                    print(f"[VERRUN] {error}", file=sys.stderr)
                    return 1
                # Naming Claude in this command is the owner's explicit choice of that account for it. A
                # provider remembered from an earlier command is not: a consent taken back stays taken back.
                if args.provider == "claude":
                    flow.providers.claude = True
            if flow.data["stage"] == "COMPLETED":
                describe(flow, verbose=verbose)
                return 0
            for dependency in task.get("dependencies", []):
                prior = cfg["tasks"].get(dependency)
                require(prior and State(safe_path(local, prior["id"]), prior).data["stage"] == "COMPLETED",
                        f"Dependency {dependency} is not complete")
            if command in {"resume", "refine"} and flow.data["stage"] in INTERRUPTED:
                state.move(flow.data["resume_stage"], "Explicit resume")
            if getattr(args, "recheck", False):
                flow.recheck()
            if command == "refine" or (command == "resume" and flow.data["stage"] == "REFINING"):
                flow.refine(getattr(args, "provider", None), args.pipeline)
                if not (command == "resume" and auto):  # an automatic run goes on, and stops where Auto says
                    if not (chained and flow.data.get("refinement", {}).get("outcome") == "ready"):
                        describe(flow, verbose=verbose)
                    return 0
            if command in {"plan", "review-plan"} and not flow.planned():
                # A wrong command is not a reason to stop the task: say what to run instead.
                print(f"[VERRUN] Pipeline {flow.pipeline} has no plan stage. "
                      f"Use: {views.command(flow, 'run', live=True)}", file=sys.stderr)
                return 1
            interactive = getattr(args, "interactive", None)
            if interactive is None:
                interactive = cfg["verrun"].get("interactive", True)
            if auto:
                # A risk only a person approves is asked of the owner when they are there; --non-interactive,
                # interactive = false or no terminal keep the stop.
                auto.person = bool(interactive) and at_terminal()
                # The approvals are answered by the rules of Auto, so the run goes on as an interactive one does.
                interactive = True
                if direct:
                    print(f"[VERRUN] Automatic run · {typed}\n  {AUTO_STOPS}", flush=True)
                unready = (flow.data["stage"] == "BACKLOG" and "it is not refined yet: "
                           + views.command(flow, "refine", live=True)
                           or flow.data["stage"] == "REFINED" and flow.data["refinement"]["outcome"] != "ready"
                           and f"the refinement says {flow.data['refinement']['outcome']}, not ready"
                           or "baseline" in flow.data["approvals"] and flow.data.get("model_calls") is None
                           and "its scope was approved before model calls were counted, so no limit can be kept")
                if unready:
                    describe(flow, verbose=verbose)
                    print(f"\n[VERRUN] Automatic run stopped: {unready}. Nothing was approved.")
                    return STOPPED
                flow.more_calls = auto.more(flow)
            elif interactive:
                flow.more_calls = ask_for_more(flow)
            if flow.data["stage"] == "REFINED" and not flow.has_approval("baseline"):
                if not interactive:
                    describe(flow, verbose=verbose)
                    return 0
                claude = claude_unauthorized(flow, flow.planned_calls())
                if claude and (auto or not authorize_claude(flow, claude)):
                    # Said before the scope is approved, not after two model calls have been spent on the way.
                    setup_required(claude_reason(claude) + " Nothing was approved.",
                                   views.command(flow, command, live=True))
                    return STOPPED if auto else 1
                if not approval_boundary(flow, verbose=verbose, screen=screen, auto=auto):
                    return STOPPED if auto else 1
            else:
                # A task taken up again: the next model call is checked here, before it is counted.
                claude = claude_unauthorized(flow, views.models(flow, views.roles_for(flow, flow.data["stage"])))
                if claude and (auto or not interactive or not authorize_claude(flow, claude)):
                    setup_required(claude_reason(claude), views.command(flow, command, live=True))
                    return STOPPED if auto else 1
            if command in {"plan", "review-plan"} and flow.data["stage"] in {
                    "TEST_IMPLEMENTATION", "RED_VERIFICATION", "IMPLEMENTATION", "GREEN_VERIFICATION",
                    "FINAL_REVIEW", "FINAL_APPROVAL_REQUIRED", "COMPLETED"}:
                describe(flow, verbose=verbose)
                return 0
            stop = {"plan": "PLAN_READY", "review-plan": "PLAN_APPROVAL_REQUIRED"}.get(command)
            if command in {"run", "resume"}:
                mirror(flow, screen, offer=interactive and not auto)
            if command != "plan" or flow.data["stage"] in {"BACKLOG", "REFINED", "PLANNING"}:
                flow.advance(stop=stop)
            while command in {"run", "resume"} and interactive and flow.data["stage"] in {
                    "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}:
                if not approval_boundary(flow, verbose=verbose, screen=screen, auto=auto):
                    break
                if flow.data["stage"] == "COMPLETED":
                    break  # nothing is left to run, and the stage hook would write a worktree the commit just removed
                flow.advance()
            flow.collect_runs()
            describe(flow, verbose=verbose)
            if flow.data["stage"] == "COMPLETED" and worktree.exists(root, state.directory, task["id"]):
                print(f"\nThe IDE worktree is still there. Remove it with {views.command(flow, 'worktree', '--remove')}")
            if auto:
                return auto_result(flow)
            return 0
        except KeyboardInterrupt:
            flow.providers.cancel.set()
            if flow.data["stage"] != "COMPLETED":
                # An approved task stays approved: only the commit or the cleanup after it was interrupted.
                state.move("PAUSED", "Interrupted by owner; saved checkpoint, rerun resume")
            describe(flow)
            return 130
        except (Blocked, ProcessFailure) as error:
            # A refused approval leaves the task where it was; drift found by prepare() is already recorded.
            stopped = command != "approve" and flow.data["stage"] not in {
                "COMPLETED", "PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}
            if stopped:
                # A model call the owner has not said yes to is a pause, not a fault: resume asks again.
                stop_stage = ("PAUSED" if isinstance(error, Unauthorized) else
                              "FAILED" if isinstance(error, ProcessFailure) and
                              error.kind in {"process_error", "timeout"} else "BLOCKED")
                if flow.data["stage"] != stop_stage or not flow.data["events"]:
                    state.move(stop_stage, str(error))
            else:
                print(f"[VERRUN] {error}", file=sys.stderr)
            if isinstance(error, ProcessFailure) and error.kind == "quota":
                print(f"[VERRUN] {getattr(error, 'provider', None) or 'The provider'} is out of quota. "
                      "The checkpoint is saved and nothing switches to paid usage.", flush=True)
            if stopped:
                # Why it stopped and the exact command that continues it. Never let this hide the error.
                try:
                    flow.collect_runs()
                    describe(flow)
                    if signed_out(error):
                        sign_in_required(flow, signed_out(error))
                    if isinstance(error, LimitReached):
                        limit_reached(flow, error)
                except (VerrunError, KeyError, OSError):
                    pass
            if auto and flow.data["stage"] != "FAILED":
                print(f"\n[VERRUN] Automatic run stopped for you: {error}", flush=True)
                return STOPPED
            return 1
        finally:
            if state.file.exists():
                flow.collect_runs()
                state.save()


def run():
    """The installed command and python3 -m verrun."""
    if os.environ.get("VERRUN_STARTED_AS"):  # set by the launcher script of a source checkout: how it was started
        use(started_as(os.environ["VERRUN_STARTED_AS"], ROOT))
    else:
        use(INSTALLED)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[VERRUN] Interrupted.", file=sys.stderr)
        sys.exit(130)
    except BrokenPipeError:  # the reader went away, as in ./verrun backlog | head
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
    except (VerrunError, OSError, ValueError, KeyError, TypeError, tomllib.TOMLDecodeError,
            subprocess.SubprocessError) as error:
        print(f"[VERRUN] {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    run()
