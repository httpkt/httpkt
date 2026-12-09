from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import xml.etree.ElementTree as ET

from .core import Blocked, atomic_write, read_manifest, require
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


def surefire(paths):
    """The counts of the reports and each test that did not pass: an assertion failure or an error.

    An error that stops a whole test class, such as a class that cannot be loaded, has no test name in
    Surefire's report. It is named after its class, so that it can be told apart and reported.
    """
    counts = dict(tests=0, failures=0, errors=0, skipped=0)
    failures = []
    for path in sorted(paths):
        suite = ET.parse(path).getroot()
        require(suite.tag == "testsuite", "Unexpected Surefire XML root")
        for key in counts:
            counts[key] += int(suite.attrib[key])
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
    """The failed tests in a test class the task does not write: its change cannot be what they test."""
    own = {Path(name).stem for name in task.get("test_files") or []}
    return [item for item in failures if (item.get("suite") or "").rsplit(".", 1)[-1] not in own]


def build_hint(output):
    """The first line of Maven's output that says why a dependency could not be used, if there is one."""
    return next((line.strip() for line in output.splitlines()
                 if "is invalid" in line or "Could not" in line), None)


def expected_red(result, counts, failures, task):
    # Only assertion failures count: an error, such as a test class that cannot load, is never a RED.
    return (result.code == 1 and counts["tests"] > counts["failures"] == len(failures) > 0
            and counts["errors"] == counts["skipped"] == 0
            and all(f.get("kind", "failure") == "failure" for f in failures)
            and len({f["test"] for f in failures}) == len(failures)
            and all(f["suite"] == task["red_suite"] and f["type"] == "org.opentest4j.AssertionFailedError"
                    and task["red_marker"] in f["message"] for f in failures)
            and "BUILD FAILURE" in result.stdout
            and "There are test failures" in result.stdout)


def passed(result, counts):
    return result.code == 0 and counts["tests"] > 0 and not any(counts[k] for k in ("failures", "errors", "skipped"))


def files(directory):
    return {path.relative_to(directory).as_posix() for path in directory.rglob("*")
            if path.is_symlink() or path.is_file()}


class Quality:
    def __init__(self, cfg, cache=None):
        self.cfg = cfg
        self.cache = cache  # where the consumer tests keep third-party dependencies between runs, if anywhere
        self.cancel = None  # set to stop the checks that run side by side when one of them cannot finish

    def runtime_identity(self, cwd):
        options = self.cfg["quality"]
        runtimes = java_runtimes(cwd, options["java_versions"], options.get("jdk_homes"))
        maven = shutil.which("mvn")
        return [maven, Path(maven).stat().st_mtime_ns if maven else None,
                {year: [str(home), version, (home / "bin/java").stat().st_mtime_ns]
                 for year, (home, version) in runtimes.items()}]

    def process(self, argv, cwd, evidence, name, runtime=None):
        env = environment()
        if self.cache:
            env["HTTPKT_CONSUMER_CACHE"] = str(self.cache)
        version = None
        build_tool = None
        if runtime:
            home, version = runtime
            env["JAVA_HOME"] = str(home)
            env["PATH"] = str(home / "bin") + os.pathsep + env.get("PATH", os.defpath)
            build_tool = next(iter(run_process(["mvn", "-version"], cwd, label="mvn-version", timeout=25, env=env, progress=False).stdout.splitlines()), None)
        settings = self.cfg["factory"]
        # The factory only needs Maven Central for public dependencies. Suppress user settings
        # and use the distribution defaults without reading local repository credentials.
        with tempfile.TemporaryDirectory(prefix="httpkt-maven-", dir="/tmp") as temporary:
            if runtime:
                settings_path = Path(temporary) / "settings.xml"
                settings_path.write_text("<settings/>\n")
                env["MAVEN_ARGS"] = f"-s {settings_path}"
                env["MAVEN_SKIP_RC"] = "true"
            result = run_process(argv, cwd, env=env, label=name, timeout=settings["timeout_seconds"],
                                 heartbeat=settings["heartbeat_seconds"], cancel=self.cancel)
        for stream in ("stdout", "stderr"):
            atomic_write(evidence / f"{name}.{stream}.log", redact(getattr(result, stream)).encode())
        record = {"gate": name, "command": argv, "exit_code": result.code, "seconds": result.duration,
                  "jdk": version, "maven": build_tool, "maven_settings": "empty user settings" if runtime else None}
        if runtime and result.code and re.search(
            r"SocketException: Operation not permitted|Could not (resolve|transfer)|"
            r"Could not find artifact|PluginResolutionException|UnknownHostException",
            result.stdout + result.stderr, re.I,
        ):
            record["environment_failure"] = True
        print(f"[{name}] Exit {result.code} · {result.duration}s", flush=True)
        return result, record

    def collect(self, directory, evidence, name):
        paths = sorted(directory.glob("TEST-*.xml"))
        for source in paths:
            atomic_write(evidence / name / source.name, redact(source.read_text()).encode())
        try:
            return surefire(paths)
        except (ET.ParseError, KeyError, ValueError) as error:
            raise Blocked(f"{name}: invalid Surefire evidence") from error

    def red(self, task, workspace, evidence):
        major = self.cfg["quality"]["consumer_java"]
        runtimes = java_runtimes(workspace, [major], self.cfg["quality"].get("jdk_homes"))
        require(major in runtimes, f"RED needs Java {major}")
        result, record = self.process(task["red"], workspace, evidence, "MAVEN-RED", runtimes[major])
        # The module is trusted configuration, validated before passing it to Maven.
        module = task["red"][4]
        counts, failures = self.collect(workspace / module / "target/surefire-reports", evidence, "red-xml")
        record.update(counts, assertions=[f["test"] for f in failures],
                      failure_details=[details(f) for f in failures[:10]],
                      passed=expected_red(result, counts, failures, task))
        return [record]

    def build(self, name, directory, evidence, runtime):
        """The whole reactor on one Java version, and what its test reports say."""
        options = self.cfg["quality"]
        result, record = self.process(options["reactor"], directory, evidence, name, runtime)
        totals = dict(tests=0, failures=0, errors=0, skipped=0)
        suites, failures = {}, []
        for module in options["modules"]:
            evidence_name = f"{name}-" + module.replace("/", "-")
            counts, failed = self.collect(directory / module / "target/surefire-reports", evidence, evidence_name)
            suites[module] = counts
            failures += failed
            for key, count in counts.items():
                totals[key] += count
        # Which tests failed and why: a correction needs more than the counts.
        record.update(totals, modules=suites, failure_details=[details(f) for f in failures[:10]],
                      passed=passed(result, totals) and all(suite["tests"] > 0 for suite in suites.values()))
        if not record["passed"] and (hint := build_hint(result.stdout)):
            record["hint"] = redact(hint)[:300]
        return record

    def baseline(self, name, before, evidence, runtime):
        """The same build on the approved source without the candidate, in a copy of its own.

        Only asked for when the candidate's build failed in tests the task does not write. If the source
        fails the same way without the change, no change of the candidate can make it pass.
        """
        with tempfile.TemporaryDirectory(prefix="baseline-", dir=before.parent) as temporary:
            copy = Path(temporary) / "source"
            shutil.copytree(before, copy, symlinks=True, ignore=shutil.ignore_patterns("target"))
            record = self.build(f"{name}-BASELINE", copy, evidence, runtime)
        return {key: record.get(key) for key in ("gate", "passed", "exit_code", "tests", "failures", "errors",
                                                  "failure_details", "hint")}

    def consumers(self, workspace, evidence, runtime):
        """The packaged jars as a consumer gets them. Needs the jars the same JDK has just built here."""
        result, record = self.process(self.cfg["quality"]["consumer"], workspace, evidence, "CONSUMERS", runtime)
        modes = {}
        for mode in ("kotlin19", "kotlin21", "legacy-abi"):
            reports = workspace / "target/consumer-tests" / mode / "surefire-reports"
            modes[mode] = self.collect(reports, evidence, f"CONSUMERS-{mode}")[0]
        expected = "Kotlin 1.9.25 rejected the published 1.1.0 Kotlin metadata as expected." in result.stdout
        record.update(modes=modes, expected_legacy_rejection=expected,
                      passed=expected and all(passed(result, counts) for counts in modes.values()))
        return record

    def green(self, task, workspace, evidence, before, edited):
        options = self.cfg["quality"]
        versions, consumer = options["java_versions"], options["consumer_java"]
        runtimes = java_runtimes(workspace, versions, options.get("jdk_homes"))
        records = []
        for number, name in enumerate(sorted(edited), start=1):
            old = before / name
            result, record = self.process([*options["diff"], "--no-index", "--no-ext-diff", "--", str(old) if old.exists()
                                           else "/dev/null", str(workspace / name)],
                                          workspace, evidence, f"DIFF-{number}")
            record["passed"] = result.code in {0, 1} and not (result.stdout.strip() or result.stderr.strip())
            records.append(record)
        self.cancel = threading.Event()
        with tempfile.TemporaryDirectory(prefix="other-java-", dir=workspace.parent) as temporary, \
                ThreadPoolExecutor(max_workers=1) as pool:
            # The consumer tests need the jars their own JDK built, and the next build cleans those away. So
            # the Java versions after it build a copy of the candidate while the consumer tests run. No
            # source path has a part named target, so leaving those out leaves out build output only.
            copy, names = Path(temporary) / "candidate", None
            if task["consumer_required"] and any(major in runtimes for major in versions[versions.index(consumer) + 1:]):
                shutil.copytree(workspace, copy, symlinks=True, ignore=shutil.ignore_patterns("target"))
                names = files(copy)
                unbuilt = read_manifest(copy, names)[0]
            directory, failed, waiting = workspace, None, None
            try:
                for major in versions:
                    name = f"MAVEN-JAVA-{major}"
                    if major not in runtimes:
                        records.append({"gate": name, "passed": not options["require_all_java_versions"],
                                        "reason": f"Java {major} unavailable", "missing": True})
                    elif failed:
                        # The candidate goes back as it is; another build of it could only cost time.
                        records.append({"gate": name, "passed": False, "reason": f"{failed} failed first"})
                    else:
                        records.append(self.build(name, directory, evidence, runtimes[major]))
                        if not records[-1]["passed"]:
                            failed = name
                            if outside(task, records[-1]["failure_details"]):
                                records[-1]["baseline"] = self.baseline(name, before, evidence, runtimes[major])
                        elif major == consumer and task["consumer_required"]:
                            waiting = len(records), pool.submit(self.consumers, workspace, evidence, runtimes[major])
                            directory = copy
                if waiting:
                    records.insert(waiting[0], waiting[1].result())
            except BaseException:
                self.cancel.set()  # the check that is still running stops with this one
                raise
            if names is not None:
                # The copy is held to what the controller requires of the candidate's own workspace.
                require(read_manifest(copy, names)[0] == unbuilt, "Quality command changed candidate files")
                require(all(name in names or "target" in Path(name).parts for name in files(copy)),
                        "Quality command wrote files outside build outputs")
        if task["consumer_required"] and not any(record["gate"] == "CONSUMERS" for record in records):
            # Not run, which is not the same as unavailable: "missing" is for a Java runtime that is not installed.
            records.append({"gate": "CONSUMERS", "passed": False, "reason": f"MAVEN-JAVA-{consumer} did not pass"})
        return records
