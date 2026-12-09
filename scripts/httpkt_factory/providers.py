import json
import os
from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import signal
import subprocess
from tempfile import TemporaryFile
from threading import Event
import time

from .core import Blocked, FactoryError, require


# Keep only operating-system and build variables. The official clients find their own
# standard subscription stores; do not pass alternate homes, gateways, proxies, or ADC.
INHERIT = {"HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM",
           "TMPDIR", "TZ", "JAVA_HOME", "SYSTEMROOT", "__CF_USER_TEXT_ENCODING"}
CREDENTIAL_NAMES = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH|BASE_URL|VERTEX|BEDROCK|FOUNDRY|PROXY",
                              re.IGNORECASE)
CREDENTIAL_VALUE = re.compile(
    r"(?i)(?:\b(?:sk-|ghp_|AIza)[A-Za-z0-9_\-]{12,}\b|\beyJ[A-Za-z0-9_.\-]{22,}\b"
    r"|(?<=Bearer )[A-Za-z0-9_.\-]{20,}|(?<=://)[^/\s:@]+:[^/\s@]+@)"
)


def environment(source=None):
    source = os.environ if source is None else source
    return {k: v for k, v in source.items() if k in INHERIT}


def credential_names(source=None):
    source = os.environ if source is None else source
    return sorted(k for k in source if k not in INHERIT and CREDENTIAL_NAMES.search(k))


def redact(value):
    return CREDENTIAL_VALUE.sub("[redacted]", value)


def failure_kind(message):
    rules = {
        "model_unavailable": r"unknown model|invalid model|model not found|model.{0,60}(not supported|unavailable|no access)|"
                             r"do not have access to (this|the) model",
        "quota": r"rate.limit|quota|usage.limit|insufficient.credit|billing|overage|extra usage|run out of|limit reached|hit your limit",
        "authentication": r"authenti(?:cation required|cation failed|cate)|unauthorized|invalid api key|not logged in|"
                          r"please log in|sign in required|http 401",
        "permission": r"permission denied|operation not permitted|sandbox.*not available|requires approval",
    }
    return next((kind for kind, rx in rules.items() if re.search(rx, message, re.I)), "process_error")


class ProcessFailure(FactoryError):
    def __init__(self, kind, label, result=None):
        super().__init__(f"{label}: {kind}")
        self.kind = kind
        self.result = result


@dataclass
class ProcessResult:
    argv: list
    code: int
    duration: float
    stdout: str
    stderr: str


def stop_group(child):
    for sig, delay in ((signal.SIGTERM, 2), (signal.SIGKILL, 2)):
        try:
            os.killpg(child.pid, sig)
        except ProcessLookupError:
            return
        try:
            child.communicate(timeout=delay)
            if sig == signal.SIGTERM:
                # Also remove any descendants that ignored TERM and detached their pipes.
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            return
        except subprocess.TimeoutExpired:
            pass


def tool_activity(line):
    try:
        event = json.loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(event, dict):
        return None
    if event.get("event") == "step_update":
        step = event.get("step_update", {})
        name, status = step.get("tool_name"), step.get("state")
        if name and status in {"ACTIVE", "DONE", "ERROR"}:
            return f"{name}: {status}"
    if event.get("type") in {"item.started", "item.completed"}:
        item = event.get("item", {}).get("type")
        if item in {"command_execution", "file_change", "mcp_tool_call"}:
            return f"{item}: {event['type'].split('.')[-1]}"
    if event.get("type") == "assistant":
        names = [block.get("name", "") for block in event.get("message", {}).get("content", [])
                 if block.get("type") == "tool_use"]
        if names:
            return "tools: " + ", ".join(names)
    return None


def run_streaming(argv, cwd, label, timeout, heartbeat, input_text, env, cancel):
    started = time.monotonic()
    with TemporaryFile() as source, TemporaryFile() as stdout, TemporaryFile() as stderr:
        source.write((input_text or "").encode())
        source.seek(0)
        try:
            child = subprocess.Popen(argv, cwd=cwd, env=env, stdin=source, stdout=stdout, stderr=stderr,
                                     start_new_session=True)
        except OSError as error:
            raise Blocked(f"{label}: could not start executable ({error.strerror})") from error
        offset, pending, last = 0, b"", started
        try:
            while True:
                current = time.monotonic()
                new = os.pread(stdout.fileno(), 262144, offset)
                offset += len(new)
                lines = (pending + new).split(b"\n")
                pending = lines.pop()
                if len(pending) > 1_000_000:
                    pending = b""
                for line in lines:
                    activity = tool_activity(line)
                    if activity and re.fullmatch(r"[\w .,:-]{1,120}", activity):
                        print(f"[{label}] {int(current-started)}s · {activity}", flush=True)
                        last = current
                if child.poll() is not None:
                    stdout.seek(0)
                    stderr.seek(0)
                    return ProcessResult(argv, child.returncode, round(current-started, 3),
                                         stdout.read().decode(errors="replace"), stderr.read().decode(errors="replace"))
                if cancel is not None and cancel.is_set():
                    raise ProcessFailure("cancelled", label)
                if current - started >= timeout:
                    raise ProcessFailure("timeout", label)
                if current - last >= heartbeat:
                    print(f"[{label}] Alive · {int(current-started)}s (no new tool event)", flush=True)
                    last = current
                time.sleep(0.25)
        except BaseException:
            stop_group(child)
            raise


def run_process(argv, cwd, *, label, timeout, heartbeat=15, input_text=None, env=None, cancel=None, progress=True):
    started = time.monotonic()
    if cancel is not None and cancel.is_set():
        raise ProcessFailure("cancelled", label)
    try:
        child = subprocess.Popen(argv, cwd=cwd, env=environment() if env is None else env,
                                 stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                 errors="replace", start_new_session=True)
    except OSError as error:
        raise Blocked(f"{label}: could not start executable ({error.strerror})") from error
    try:
        last_progress = started
        pending = input_text
        while True:
            elapsed = time.monotonic() - started
            if cancel is not None and cancel.is_set():
                stop_group(child)
                raise ProcessFailure("cancelled", label)
            if elapsed >= timeout:
                stop_group(child)
                raise ProcessFailure("timeout", label)
            try:
                stdout, stderr = child.communicate(input=pending, timeout=min(1, timeout - elapsed))
                return ProcessResult(argv, child.returncode, round(time.monotonic() - started, 3), stdout, stderr)
            except subprocess.TimeoutExpired:
                pending = None
                current = time.monotonic()
                if progress and current - last_progress >= heartbeat:
                    print(f"[{label}] Working · {int(current - started)} s", flush=True)
                    last_progress = current
    except BaseException:
        stop_group(child)
        raise


def metadata(argv, cwd):
    return run_process(argv, cwd, label=Path(argv[0]).name, timeout=25, progress=False)


def objects(stdout):
    for line in stdout.splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


def structured(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


@dataclass
class AgentResult:
    process: ProcessResult
    data: dict | None
    model: str | None
    usage: dict
    session: str | None
    error: str | None = None


SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        **{k: {"type": "string"} for k in
           ("task_id", "stage", "baseline_commit", "source_fingerprint", "report")},
        "plan_hash": {"type": ["string", "null"]},
        "diff_hash": {"type": ["string", "null"]},
        "verdict": {"type": "string", "enum": ["DELIVERED", "APPROVED", "CHANGES_REQUIRED", "BLOCKED", "UNVERIFIED"]},
        "changes": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                     "properties": {k: {"type": "string"} for k in ("path", "before", "after")},
                     "required": ["path", "before", "after"]}},
    },
}
SCHEMA["required"] = list(SCHEMA["properties"])


class CodexProvider:
    def command(self, executable, arguments, profile, schema):
        return [executable, *arguments, "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                "--sandbox", "read-only", "--model", profile["model"], "-c", 'forced_login_method="chatgpt"',
                "-c", 'cli_auth_credentials_store="auto"', "-c", 'approval_policy="never"',
                "-c", 'model_provider="openai"', "-c", 'web_search="disabled"',
                "--disable", "fast_mode", "--disable", "ultrafast_mode",
                "-c", f'model_reasoning_effort="{profile.get("effort", "high")}"',
                "--json", "--output-schema", str(schema), "-"]

    def prompt(self, text):
        return text

    def parse(self, result, requested_model):
        message, model, usage, session, error = None, None, {}, None, None
        for event in objects(result.stdout):
            kind = event.get("type")
            if kind == "thread.started":
                session = event.get("thread_id")
                model = event.get("model")
            if kind == "turn.completed":
                usage = event.get("usage", {})
            if kind == "item.completed" and event.get("item", {}).get("type") == "agent_message":
                message = structured(event["item"].get("text"))
            if kind in {"error", "turn.failed"}:
                error = str(event.get("error", event.get("message", "")))
        return AgentResult(result, message, model, usage, session, error if result.code or not message else None)

    def check(self, executable, cwd, model):
        auth = metadata([executable, "-c", 'cli_auth_credentials_store="auto"', "login", "status"], cwd)
        require(auth.code == 0 and "logged in using chatgpt" in (auth.stdout + auth.stderr).lower(),
                "Codex requires the ChatGPT login mode")
        catalog = self.catalog(executable, cwd)
        require(model["model"] in catalog, f"Codex model unavailable in catalog: {model['model']}")
        require(model.get("effort", "high") in catalog[model["model"]], "Codex reasoning effort is unsupported")
        return "ChatGPT mode; model and effort in bundled catalog"

    def catalog(self, executable, cwd):
        result = metadata([executable, "debug", "models", "--bundled"], cwd)
        require(result.code == 0, "Could not read Codex bundled model catalog")
        return {item["slug"]: [level["effort"] for level in item.get("supported_reasoning_levels", [])]
                for item in json.loads(result.stdout)["models"]}


class ClaudeProvider:
    settings = {
        "forceLoginMethod": "claudeai", "fastMode": False, "alwaysThinkingEnabled": True,
        "disableAllHooks": True, "disableClaudeAiConnectors": True, "autoMemoryEnabled": False,
    }

    def command(self, executable, arguments, profile, schema):
        return [executable, *arguments, "--restricted", "--no-session-persistence", "--strict-mcp-config",
                "--disable-slash-commands", "--no-chrome", "--permission-mode", "plan",
                "--permission-prompts", "none", "--tools", "Read,Grep,Glob",
                "--settings", json.dumps(self.settings), "--model", profile["model"], "--effort",
                profile.get("effort", "high"), "--output-format", "stream-json", "--verbose", "--json-schema", schema.read_text()]

    def prompt(self, text):
        return text

    def parse(self, result, requested_model):
        event = next((e for e in reversed(list(objects(result.stdout))) if e.get("type") == "result"), {})
        models = event.get("modelUsage", {})
        observed = requested_model if requested_model in models else next(iter(models), None)
        error = str(event.get("errors") or event.get("result") or event.get("subtype")) if event.get("is_error") else None
        return AgentResult(result, structured(event.get("structured_output")) or structured(event.get("result")),
                           observed, event.get("usage", {}), event.get("session_id"), error)

    def check(self, executable, cwd, model):
        result = metadata([executable, "--restricted", "auth", "status", "--json"], cwd)
        auth = structured(result.stdout) or {}
        require(result.code == 0 and auth.get("loggedIn") is True and auth.get("authMethod") == "claude.ai"
                and auth.get("apiProvider") == "firstParty"
                and auth.get("subscriptionType") in {"pro", "max", "max_5x", "max_20x", "ultra", "team", "enterprise"},
                "Claude requires a first-party Claude subscription login; API, gateway and unknown modes are blocked")
        require(model["model"].startswith("claude-"), "Use a pinned Claude model identifier")
        return f"Claude subscription mode ({auth['subscriptionType']}); entitlement checked at invocation"


class AntigravityProvider:
    settings = {
        "modelProvider": "", "gcp": {}, "useG1Credits": False, "allowNonWorkspaceAccess": False,
        "agentMode": "plan", "toolPermission": "request-review", "enableTerminalSandbox": True,
        "permissions": {"allow": [], "ask": [],
                        "deny": ["command(*)", "unsandboxed(*)", "mcp(*)", "write_file(*)", "read_url(*)"]},
    }

    def command(self, executable, arguments, profile, schema):
        command = [executable, *arguments, "--input-format", "stream-json", "--output-format", "stream-json",
                   "--mode", "plan", "--sandbox", "--disable-slash-commands", "--settings",
                   json.dumps(self.settings), "--model", profile["model"], "--json-schema", str(schema),
                   "--log-file", str(schema.parent / "antigravity.log")]
        if "effort" in profile:
            command.extend(["--effort", profile["effort"]])
        return command

    def prompt(self, text):
        return json.dumps({"event": "user", "message": {"content": text}}) + "\n"

    def parse(self, result, requested_model):
        start, end = {}, {}
        for event in objects(result.stdout):
            if event.get("event") == "init":
                start = event.get("init", {})
            if event.get("event") == "result":
                end = event.get("result", event)
        status = end.get("status")
        error = (end.get("error") or f"Unsuccessful or missing result: {status}") if status != "SUCCESS" else None
        return AgentResult(result, structured(end.get("structured_output")) or structured(end.get("response")),
                           start.get("model"), end.get("usage", {}), end.get("conversation_id"), error)

    def check(self, executable, cwd, model):
        catalog = self.catalog(executable, cwd)
        require(model["model"] in catalog, f"Antigravity model unavailable in account catalog: {model['model']}")
        return "Google sign-in model catalog; per-run settings disable API mode and Google AI credits"

    def catalog(self, executable, cwd):
        # Pin the same subscription settings for the read-only catalog check.
        result = metadata([executable, "--settings", json.dumps(self.settings), "models"], cwd)
        require(result.code == 0, f"Antigravity model catalog unavailable ({failure_kind(result.stderr)})")
        return {m.group(1) for line in result.stdout.splitlines()
                if (m := re.match(r"^\s*([a-z][a-z0-9.-]*-[a-z0-9.-]+)\s+", line))}


ADAPTERS = {"codex": CodexProvider(), "claude": ClaudeProvider(), "gemini": AntigravityProvider()}


def executable_for(provider):
    executable = shutil.which(provider["executable"])
    require(executable is not None, f"Executable not found: {provider['executable']}")
    return executable


SUBSCRIPTION_MISSING = ("Factory setup required: this project has no saved confirmation that your subscriptions may be "
                        "used with paid overages and additional API spending disabled. Run ./factory setup, or add "
                        "--subscription-only to this one command.")
CLAUDE_MISSING = ("Factory setup required: Claude is configured for this task, but this project has no saved "
                  "authorization to use your Claude subscription. Run ./factory setup, or add --authorize-claude "
                  "to this one command.")


class Providers:
    """The official CLIs for one command. subscription and claude: the consents this command has, from its
    flags or from ./factory setup. A signed-in CLI alone is never taken as either."""

    def __init__(self, cfg, *, subscription=False, claude=False):
        self.cfg = cfg
        self.subscription = subscription
        self.claude = claude
        self.cancel = Event()

    def invoke(self, role, model, prompt, cwd, schema):
        provider = model["provider"]
        require(self.subscription, SUBSCRIPTION_MISSING)
        require(provider != "claude" or self.claude, CLAUDE_MISSING)
        spec = self.cfg["providers"][provider]
        executable = executable_for(spec)
        adapter = ADAPTERS[provider]
        label = f"{provider.upper()}/{role}"
        print(f"[{label}] {model['model']} · effort {model.get('effort', 'model preset')} · starting", flush=True)
        print(f"[{label}] {adapter.check(executable, cwd, model)}", flush=True)
        argv = adapter.command(executable, spec["arguments"], model, schema)
        settings = self.cfg["factory"]
        result = run_streaming(argv, cwd, label, settings["timeout_seconds"], settings["heartbeat_seconds"],
                               adapter.prompt(prompt), environment(), self.cancel)
        if "requires approval" in result.stderr.lower() or "permission denied" in result.stderr.lower():
            print(f"[{label}] CLI reported permission restrictions; see local stderr evidence", flush=True)
        return adapter.parse(result, model["model"])
