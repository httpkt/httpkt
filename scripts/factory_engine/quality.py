from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import xml.etree.ElementTree as ET

from .core import (BUILD_TOOLS, PLACEHOLDERS, Blocked, atomic_write, build_output, check_programs, engine_argv,
                   read_manifest, require)
from .providers import environment, metadata, redact, run_process


def java_runtimes(cwd, required, configured=None):
    candidates = [Path(path).expanduser() / "bin/java" for path in (configured or {}).values()]
    env = environment()
    if home := env.get("JAVA_HOME"):
        candidates.append(Path(home) / "bin/java")
    if java := shutil.which("java"):
        candidates.append(Path(java))
    if Path("/usr/libexec/java_home").is_file():
        for version in required:
            result = metadata(["/usr/libexec/java_home", "-F", "-v", str(version)], cwd)
            if result.code == 0:
                candidates.append(Path(result.stdout.strip()) / "bin/java")
    for base in (Path.home() / ".sdkman/candidates/java", Path("/usr/lib/jvm")):
        candidates.extend(sorted(base.glob("*/bin/java")))
    found = {}
    for candidate in dict.fromkeys(candidates):
        if not candidate.is_file():
            continue
        proc = metadata([str(candidate), "-version"], cwd)
        description = (proc.stderr or proc.stdout).splitlines()
        if proc.code == 0 and description and (match := re.search(r'version "(\d+)', description[0])):
            version = int(match.group(1))
            found.setdefault(version, (candidate.resolve().parent.parent, description[0]))
        if all(version in found for version in required):
            break
    return found


def junit(paths):
    """The counts of the JUnit XML reports and each test that did not pass: an assertion failure or an error.

    A report is one test suite, or several under one testsuites element, as Maven, Gradle, pytest, Jest and Go
    write them. An error that stops a whole test class, such as a class that cannot be loaded, has no test name
    in the report. It is named after its class, so that it can be told apart and reported.
    """
    counts = dict(tests=0, failures=0, errors=0, skipped=0)
    failures = []
    for path in sorted(paths):
        root = ET.parse(path).getroot()
        require(root.tag in {"testsuite", "testsuites"}, "Unexpected JUnit XML root")
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        for suite in suites:
            # A suite inside a suite would be counted twice by one writer and once by another.
            require(suite.find("testsuite") is None, "Unexpected JUnit XML: a test suite inside a test suite")
            for key in ("tests", "failures", "errors"):
                counts[key] += int(suite.attrib[key])
            # Some writers leave the attribute out and only mark the tests.
            counts["skipped"] += int(suite.attrib.get("skipped", len(suite.findall("testcase/skipped"))))
            for case in suite.findall("testcase"):
                for kind in ("failure", "error"):
                    if (found := case.find(kind)) is not None:
                        failures.append({"suite": suite.attrib["name"],
                                         "test": case.attrib.get("name") or case.attrib.get("classname")
                                         or suite.attrib["name"],
                                         "type": found.attrib.get("type", ""), "kind": kind,
                                         "message": found.attrib.get("message", "")})
    return counts, failures


def details(failure):
    """One failed test as the evidence keeps it: its class, name, kind, type and a short redacted message."""
    return {"suite": failure.get("suite"), "test": failure["test"], "kind": failure.get("kind", "failure"),
            "type": failure["type"], "message": redact(failure["message"])[:300]}


def outside(task, failures):
    """The failed tests in a suite the task does not write: its change cannot be what they test.

    A suite belongs to a test file when the file's name without its extension is one of the parts of the
    suite's dotted name: DslTest.kt holds io.github.httpkt.dsl.DslTest, test_calc.py holds tests.test_calc."""
    own = {Path(name).stem for name in task.get("test_files") or []}
    return [item for item in failures if not own & set((item.get("suite") or "").split("."))]


def build_hint(output):
    """The first line of Maven's output that says why a dependency could not be used, if there is one."""
    return next((line.strip() for line in output.splitlines()
                 if "is invalid" in line or "Could not" in line), None)


def expected_red(result, counts, failures, task, rule):
    """Whether a run of the tests alone failed the way a regression test must: on its own assertions only.

    rule is [quality.red]: the exit code a failed test run ends with, the failure types that count if the
    project lists any, and the texts the command must have printed.
    """
    # Only assertion failures count: an error, such as a test class that cannot load, is never a RED.
    types = rule.get("failure_types")
    return (result.code == rule.get("exit_code", 1) and counts["tests"] > counts["failures"] == len(failures) > 0
            and counts["errors"] == counts["skipped"] == 0
            and all(f.get("kind", "failure") == "failure" for f in failures)
            and len({f["test"] for f in failures}) == len(failures)
            and all(f["suite"] == task["red_suite"] and (not types or f["type"] in types)
                    and task["red_marker"] in f["message"] for f in failures)
            and all(text in result.stdout for text in rule.get("output", [])))


def passed(result, counts):
    return result.code == 0 and counts["tests"] > 0 and not any(counts[k] for k in ("failures", "errors", "skipped"))


def red_file(test_files, suite):
    """The one approved test file that holds the RED suite: its name without extension is a part of the suite's
    dotted name. RED runs that file and nothing else, whatever language it is written in."""
    held = [path for path in test_files if Path(path).stem in str(suite).split(".")]
    require(len(held) == 1, "RED needs exactly one approved test file that holds the suite "
                            f"{suite}: its name without extension is a part of that name")
    return held[0]


def red_command(task, rule):
    """[quality.red] with the task's test filled in: the command and where it leaves its reports."""
    suite = task["red_suite"]
    file = red_file(task["test_files"], suite)
    values = dict(zip(PLACEHOLDERS, (file.split("/")[0], suite, Path(file).stem, file)))

    def fill(text):
        for placeholder, value in values.items():
            text = text.replace(placeholder, value)
        return text
    return [fill(part) for part in rule["argv"]], fill(rule["reports"])


def required(check, task):
    # consumer_required is what the fact was called before the checks became configuration.
    return "when" not in check or bool(task.get("production_changed", task.get("consumer_required")))


def report_paths(directory, pattern):
    """The files a report pattern names in the folder a command ran in: (name from that folder, resolved path).

    No part of the way from the folder to the file may be a link, wherever the link leads: a link inside the
    workspace can name a source file or another check's report as easily as one that leads out of it. What
    is read as evidence and what is removed before a run is then always a file the command itself wrote."""
    home = directory.resolve()
    found = []
    for path in sorted(directory.glob(pattern)):
        name, current = path.relative_to(directory), directory
        for part in name.parts:
            current = current / part
            require(not current.is_symlink(), f"Report {name.as_posix()} is a link or is reached through one")
        require(path.resolve().is_relative_to(home), f"Report {name.as_posix()} leads outside the workspace")
        if path.is_file():
            found.append((name.as_posix(), path.resolve()))
    return found


def files(directory):
    return {path.relative_to(directory).as_posix() for path in directory.rglob("*")
            if path.is_symlink() or path.is_file()}


class Quality:
    def __init__(self, cfg, cache=None):
        self.cfg = cfg
        self.cache = cache  # where the consumer tests keep third-party dependencies between runs, if anywhere
        self.cancel = None  # set to stop the checks that run side by side when one of them cannot finish

    def runtime_identity(self, cwd):
        """The programs and JDKs the checks run with: a changed one means saved GREEN evidence is not reused."""
        options = self.cfg["quality"]
        runtimes = java_runtimes(cwd, options["java_versions"], options.get("jdk_homes"))
        programs = {name: shutil.which(name) for name in check_programs(options)}
        return [{name: [path, Path(path).stat().st_mtime_ns if path else None] for name, path in programs.items()},
                {year: [str(home), version, (home / "bin/java").stat().st_mtime_ns]
                 for year, (home, version) in runtimes.items()}]

    def process(self, argv, cwd, evidence, name, runtime=None, uses=()):
        env = environment()
        if self.cache and (variable := self.cfg["quality"].get("cache_env")):
            env[variable] = str(self.cache)
        version = None
        if runtime:
            home, version = runtime
            env["JAVA_HOME"] = str(home)
            env["PATH"] = str(home / "bin") + os.pathsep + env.get("PATH", os.defpath)
        maven = "maven" in uses
        build_tool = next(iter(run_process([BUILD_TOOLS["maven"], "-version"], cwd, label="mvn-version", timeout=25,
                                           env=env, progress=False).stdout.splitlines()), None) if maven else None
        settings = self.cfg["factory"]
        # The factory only needs Maven Central for public dependencies. Suppress user settings
        # and use the distribution defaults without reading local repository credentials.
        with tempfile.TemporaryDirectory(prefix="factory-maven-", dir="/tmp") as temporary:
            if maven:
                settings_path = Path(temporary) / "settings.xml"
                settings_path.write_text("<settings/>\n")
                env["MAVEN_ARGS"] = f"-s {settings_path}"
                env["MAVEN_SKIP_RC"] = "true"
            result = run_process(engine_argv(argv), cwd, env=env, label=name, timeout=settings["timeout_seconds"],
                                 heartbeat=settings["heartbeat_seconds"], cancel=self.cancel)
        for stream in ("stdout", "stderr"):
            atomic_write(evidence / f"{name}.{stream}.log", redact(getattr(result, stream)).encode())
        record = {"gate": name, "command": argv, "exit_code": result.code, "seconds": result.duration,
                  "jdk": version, "maven": build_tool, "maven_settings": "empty user settings" if maven else None}
        if maven and result.code and re.search(
            r"SocketException: Operation not permitted|Could not (resolve|transfer)|"
            r"Could not find artifact|PluginResolutionException|UnknownHostException",
            result.stdout + result.stderr, re.I,
        ):
            record["environment_failure"] = True
        # A whitespace check takes no time and exits 1 for every changed file: its result line says more.
        if not name.startswith("DIFF-"):
            print(f"[{name}] Exit {result.code} · {result.duration}s", flush=True)
        return result, record

    def clear(self, directory, patterns):
        """Before a command runs, nothing is left where it will write its reports.

        A check that shares a folder with the one it needs would otherwise read what that one left behind.
        Only files inside the workspace and inside a build folder are removed."""
        folders = self.cfg["quality"]["build_directories"]
        for pattern in patterns:
            for name, path in report_paths(directory, pattern):
                require(build_output(name, folders), f"Report {name} exists before its check ran, outside a build folder")
                path.unlink()

    def collect(self, directory, pattern, evidence, name, seen=None):
        """The JUnit XML a command left where the project said it would, copied to the evidence and read."""
        found = report_paths(directory, pattern)
        paths = [path for _, path in found]
        for shown, source in found:
            # Two groups that name the same file would count its tests twice. Compared as resolved paths.
            require(seen is None or source not in seen, f"{name}: {shown} is counted by two groups of reports")
            if seen is not None:
                seen.add(source)
            atomic_write(evidence / name / source.name, redact(source.read_text()).encode())
        try:
            return junit(paths)
        except (ET.ParseError, KeyError, ValueError) as error:
            raise Blocked(f"{name}: invalid JUnit XML evidence") from error

    def runtime(self, item, runtimes):
        return runtimes[item["java"]] if "java" in item else None

    def red(self, task, workspace, evidence):
        rule = self.cfg["quality"]["red"]
        runtimes = java_runtimes(workspace, [rule["java"]], self.cfg["quality"].get("jdk_homes")) if "java" in rule else {}
        require("java" not in rule or rule["java"] in runtimes, f"RED needs Java {rule.get('java')}")
        # Every value filled in is trusted configuration or a validated path of the task.
        argv, reports = red_command(task, rule)
        name = (rule["uses"][0].upper() if rule.get("uses") else "TEST") + "-RED"
        self.clear(workspace, [reports])
        result, record = self.process(argv, workspace, evidence, name, self.runtime(rule, runtimes), rule.get("uses", ()))
        counts, failures = self.collect(workspace, reports, evidence, "red-xml")
        record.update(counts, assertions=[f["test"] for f in failures],
                      failure_details=[details(f) for f in failures[:10]],
                      passed=expected_red(result, counts, failures, task, rule))
        return [record]

    def check(self, check, directory, evidence, runtime, name=None):
        """One configured check, and what its test reports say. Every group of reports must have run a test."""
        name = name or check["name"]
        uses = check.get("uses", ())
        self.clear(directory, check["reports"].values())
        result, record = self.process(check["argv"], directory, evidence, name, runtime, uses)
        totals = dict(tests=0, failures=0, errors=0, skipped=0)
        groups, failures, seen = {}, [], set()
        for label, pattern in check["reports"].items():
            counts, failed = self.collect(directory, pattern, evidence, f"{name}-" + label.replace("/", "-"), seen)
            groups[label] = counts
            failures += failed
            for key, count in counts.items():
                totals[key] += count
        printed = all(text in result.stdout for text in check.get("output", []))
        # Which tests failed and why: a correction needs more than the counts.
        record.update(totals, reports=groups, failure_details=[details(f) for f in failures[:10]],
                      passed=printed and all(passed(result, counts) for counts in groups.values()))
        if check.get("output"):
            record["expected_output"] = printed
        if not record["passed"] and "maven" in uses and (hint := build_hint(result.stdout)):
            record["hint"] = redact(hint)[:300]
        return record

    def baseline(self, check, before, evidence, runtime):
        """The same check on the approved source without the candidate, in a copy of its own.

        Only asked for when the candidate's check failed in tests the task does not write. If the source
        fails the same way without the change, no change of the candidate can make it pass.
        """
        with tempfile.TemporaryDirectory(prefix="baseline-", dir=before.parent) as temporary:
            copy = Path(temporary) / "source"
            shutil.copytree(before, copy, symlinks=True,
                            ignore=shutil.ignore_patterns(*self.cfg["quality"]["build_directories"]))
            record = self.check(check, copy, evidence, runtime, f"{check['name']}-BASELINE")
        return {key: record.get(key) for key in ("gate", "passed", "exit_code", "tests", "failures", "errors",
                                                  "failure_details", "hint")}

    def after(self, checks, directory, evidence, runtime):
        """The checks that use what another check has just built, one after the other in its folder."""
        return [self.check(check, directory, evidence, runtime) for check in checks]

    def green(self, task, workspace, evidence, before, edited):
        options = self.cfg["quality"]
        checks = [check for check in options["checks"] if required(check, task)]
        first = [check for check in checks if "needs" not in check]
        users = {check["name"]: [other for other in checks if other.get("needs") == check["name"]] for check in first}
        runtimes = java_runtimes(workspace, options["java_versions"], options.get("jdk_homes"))
        available = [("java" not in check or check["java"] in runtimes) for check in first]
        records = []
        for number, name in enumerate(sorted(edited), start=1):
            old = before / name
            result, record = self.process([*options["diff"], "--no-index", "--no-ext-diff", "--", str(old) if old.exists()
                                           else "/dev/null", str(workspace / name)],
                                          workspace, evidence, f"DIFF-{number}")
            record["passed"] = result.code in {0, 1} and not (result.stdout.strip() or result.stderr.strip())
            records.append(record)
        self.cancel = threading.Event()
        with tempfile.TemporaryDirectory(prefix="other-checks-", dir=workspace.parent) as temporary, \
                ThreadPoolExecutor(max_workers=1) as pool:
            # A check that needs what another has built runs in that one's folder, and the next check may clean
            # the output away. So the checks after it run in a copy of the candidate meanwhile. No source
            # path is inside a build folder, so leaving those out leaves out build output only.
            copy, names = Path(temporary) / "candidate", None
            if any(users[check["name"]] and any(available[index + 1:]) for index, check in enumerate(first)):
                shutil.copytree(workspace, copy, symlinks=True,
                                ignore=shutil.ignore_patterns(*options["build_directories"]))
                names = files(copy)
                unbuilt = read_manifest(copy, names)[0]
            directory, failed, waiting, busy = workspace, None, [], {}
            try:
                for check, runnable in zip(first, available):
                    name = check["name"]
                    if not runnable:
                        records.append({"gate": name, "passed": not options["require_all_java_versions"],
                                        "reason": f"Java {check['java']} unavailable", "missing": True})
                    elif failed:
                        # The candidate goes back as it is; another check of it could only cost time.
                        records.append({"gate": name, "passed": False, "reason": f"{failed} failed first"})
                    else:
                        if directory in busy:
                            busy.pop(directory).result()  # its build output is still in use
                        runtime = self.runtime(check, runtimes)
                        records.append(self.check(check, directory, evidence, runtime))
                        if not records[-1]["passed"]:
                            failed = name
                            if outside(task, records[-1]["failure_details"]):
                                records[-1]["baseline"] = self.baseline(check, before, evidence, runtime)
                        elif users[name]:
                            busy[directory] = pool.submit(self.after, users[name], directory, evidence, runtime)
                            waiting.append((len(records), busy[directory]))
                            directory = copy if names is not None else directory
                for position, future in reversed(waiting):
                    records[position:position] = future.result()
            except BaseException:
                self.cancel.set()  # the check that is still running stops with this one
                raise
            if names is not None:
                # The copy is held to what the controller requires of the candidate's own workspace.
                require(read_manifest(copy, names)[0] == unbuilt, "Quality command changed candidate files")
                require(all(name in names or build_output(name, options["build_directories"]) for name in files(copy)),
                        "Quality command wrote files outside build outputs")
        ran = {record["gate"] for record in records}
        # Not run, which is not the same as unavailable: "missing" is for a Java runtime that is not installed.
        records += [{"gate": check["name"], "passed": False, "reason": f"{check['needs']} did not pass"}
                    for check in checks if "needs" in check and check["name"] not in ran]
        return records
