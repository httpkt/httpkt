"""Terminal presentation through optional tools: Glow for Markdown, Delta for diffs, Bat for syntax.

Nothing here decides anything about a task. Every function falls back to writing the text unchanged,
which is also what redirected output, --json and NO_COLOR get: no ANSI, no pager, no warnings.
This module is outside the policy hash: changing how something looks never touches an approval.
"""
import os
import shutil
import subprocess
import sys


# Tool name -> executable names to look for. Debian and Ubuntu install bat as batcat.
TOOLS = {"glow": ("glow",), "delta": ("delta",), "bat": ("bat", "batcat")}
PURPOSE = {"glow": "Markdown rendering", "delta": "diff rendering", "bat": "syntax highlighting"}
PACKAGES = {"glow": "glow", "delta": "git-delta", "bat": "bat"}
# Where the owner reviews a candidate: this terminal, an editor's own comparison, or a tool of their choice.
VIEWERS = {"terminal": "this terminal", "intellij": "IntelliJ IDEA", "vscode": "VS Code",
           "custom": "your own diff tool", "manual": "two folders you open yourself"}
DEFAULTS = {"markdown": "auto", "diff": "auto", "syntax_highlighting": "auto", "theme": "auto", "width": "auto",
            "diff_viewer": "terminal", "diff_viewer_command": [], "worktree": "off"}
CHOICES = {"markdown": ("auto", "glow", "plain"), "diff": ("auto", "delta", "plain"),
           "syntax_highlighting": ("auto", "never"), "theme": ("auto", "light", "dark"),
           "diff_viewer": tuple(VIEWERS), "worktree": ("off", "on")}
MAX_AUTO_WIDTH = 120


def settings(configured=None, env=None):
    """The [display] options with defaults filled in, and the problems found in what was configured.

    A wrong value never stops the factory: it falls back to auto and doctor reports it.
    FACTORY_THEME overrides the theme for one shell or one command.
    """
    env = os.environ if env is None else env
    options, problems = dict(DEFAULTS), []
    given = dict(configured or {})
    if env.get("FACTORY_THEME"):
        given["theme"] = env["FACTORY_THEME"]
    for key, value in given.items():
        if key not in DEFAULTS:
            problems.append(f"unknown display option: {key}")
        elif key == "width":
            if value == "auto" or (type(value) is int and 40 <= value <= 400):
                options[key] = value
            else:
                problems.append('display width must be "auto" or a number from 40 to 400')
        elif key == "diff_viewer_command":
            if isinstance(value, list) and all(isinstance(word, str) and word for word in value):
                options[key] = value
            else:
                problems.append('display diff_viewer_command must be a list of words, '
                                'such as ["meld", "{before}", "{after}"]')
        elif value in CHOICES[key]:
            options[key] = value
        else:
            problems.append(f"display {key} must be one of: {', '.join(CHOICES[key])}")
    return options, problems


def find_tool(name, which=shutil.which):
    return next((path for path in map(which, TOOLS[name]) if path), None)


def install_hint(missing, which=shutil.which, platform=sys.platform):
    """The command that installs the missing optional tools, or None when none are missing."""
    if not missing:
        return None
    packages = " ".join(PACKAGES[name] for name in missing)
    if which("brew"):
        return f"brew install {packages}"
    if platform == "darwin":
        return f"Install Homebrew (https://brew.sh), then: brew install {packages}"
    return f"Install with your package manager: {packages}"


def intellij(which=shutil.which, platform=sys.platform):
    """How IntelliJ IDEA is started here: its launcher on the PATH, or the application on macOS."""
    return [which("idea")] if which("idea") else (
        ["open", "-na", "IntelliJ IDEA.app", "--args"] if platform == "darwin" else None)


def project_commands(choice, folder, which=shutil.which, platform=sys.platform):
    """The command that opens a folder as a project in the owner's editor; empty when there is none."""
    launcher = {"intellij": intellij(which, platform), "vscode": [which("code")] if which("code") else None}.get(choice)
    return [[*launcher, str(folder)]] if launcher else []


def viewer_commands(choice, before, after, names, command=(), which=shutil.which, platform=sys.platform):
    """The commands that show the before and after folders in an external viewer; empty when there is none.

    Nothing is rendered here. IntelliJ IDEA compares the two folders itself. VS Code has no folder
    comparison, so it gets one comparison per file. A custom command is run as configured, with {before}
    and {after} replaced by the folders, or with both appended when it names neither.
    """
    if choice == "intellij":
        launcher = intellij(which, platform)
        return [[*launcher, "diff", str(before), str(after)]] if launcher else []
    if choice == "vscode":
        code = which("code")
        return [[code, "--diff", str(before / name), str(after / name)] if (before / name).is_file()
                else [code, str(after / name)] for name in names] if code else []
    if choice == "custom" and command:
        words = [word.replace("{before}", str(before)).replace("{after}", str(after)) for word in command]
        return [words if words != list(command) else [*words, str(before), str(after)]]
    return []


class Display:
    """Writes Markdown, diffs and plain text to standard output, with the optional tools when they help."""

    def __init__(self, configured=None, *, plain=False, env=None, which=shutil.which, run=subprocess.run,
                 tty=None, columns=None):
        self.env = os.environ if env is None else env
        self.options, self.problems = settings(configured, self.env)
        self.plain, self.which, self.run = plain, which, run
        self.tty, self.columns = tty, columns
        self.broken = set()
        self.noted = set()

    def rich(self):
        """True only for an interactive terminal that has not asked for plain output."""
        if self.plain or self.env.get("NO_COLOR") or self.env.get("TERM") == "dumb":
            return False
        return sys.stdout.isatty() if self.tty is None else self.tty

    def width(self):
        if self.options["width"] != "auto":
            return self.options["width"]
        columns = self.columns or shutil.get_terminal_size((100, 24)).columns
        return max(40, min(columns, MAX_AUTO_WIDTH))

    def tool(self, name):
        if not self.rich() or name in self.broken:
            return None
        return find_tool(name, self.which)

    def write(self, text):
        sys.stdout.write(text if text.endswith("\n") or not text else text + "\n")
        sys.stdout.flush()

    def note(self, message):
        """One line on standard error, at most once per run, and never when output is not a terminal."""
        if self.rich() and message not in self.noted:
            self.noted.add(message)
            print(message, file=sys.stderr, flush=True)

    def through(self, name, argv, text):
        """Let a tool render text straight to the terminal. False means: print it plainly instead."""
        sys.stdout.flush()
        try:
            done = self.run(argv, input=text, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            done = None
        if done is None or done.returncode != 0:
            self.broken.add(name)  # no second attempt and no repeated complaint during this run
            return False
        return True

    def open_viewer(self, viewer, before, after, names):
        """Start an external viewer on the two folders. False when it is not installed or did not start."""
        return self.launch(viewer_commands(viewer, before, after, names,
                                           self.options["diff_viewer_command"], self.which))

    def open_project(self, viewer, folder):
        """Open a folder as a project in the owner's editor. False when that editor is not available."""
        return self.launch(project_commands(viewer, folder, self.which))

    def launch(self, commands):
        try:
            return bool(commands) and all(self.run(argv).returncode == 0 for argv in commands)
        except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
            return False

    def bat(self, text, language):
        path = self.tool("bat") if self.options["syntax_highlighting"] == "auto" else None
        if not path:
            return False
        argv = [path, f"--language={language}", "--style=plain", "--paging=never"]
        if self.options["theme"] != "auto":
            argv.append(f"--theme={self.options['theme']}")
        return self.through("bat", argv, text)

    def markdown(self, text):
        """Glow, else Bat, else the Markdown source as it is. Returns the renderer that was used."""
        choice = self.options["markdown"]
        path = self.tool("glow") if choice != "plain" else None
        if path:
            argv = [path, "--width", str(self.width())]
            if self.options["theme"] != "auto":
                argv += ["--style", self.options["theme"]]
            if self.through("glow", [*argv, "-"], text):
                return "glow"
        if choice != "plain" and self.bat(text, "markdown"):
            return "bat"
        self.write(text)
        return "plain"

    def diff(self, text, *, side_by_side=False):
        """Delta, else Bat, else the unified diff as it is. Returns the renderer that was used."""
        choice = self.options["diff"]
        path = self.tool("delta") if choice != "plain" else None
        if path:
            argv = [path, "--paging=never"]
            if self.options["theme"] != "auto":
                argv.append("--" + self.options["theme"])
            if self.options["width"] != "auto":
                argv += ["--width", str(self.options["width"])]
            if side_by_side:
                argv.append("--side-by-side")
            if self.through("delta", argv, text):
                return "delta"
        if side_by_side:
            self.note("Side-by-side needs delta (" + (install_hint(["delta"], self.which) or "git-delta")
                      + "). Showing the unified diff.")
        if choice != "plain" and self.bat(text, "diff"):
            return "bat"
        self.write(text)
        return "plain"


def effort_text(effort):
    """How a role's reasoning effort is shown. Some providers have no such setting: the model name carries it."""
    return f"effort {effort}" if effort else "model preset"
