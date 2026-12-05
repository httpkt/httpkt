import os
from pathlib import Path
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET

from .core import Blocked, atomic_write, require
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
    counts = dict(tests=0, failures=0, errors=0, skipped=0)
    failures = []
    for path in sorted(paths):
        suite = ET.parse(path).getroot()
        require(suite.tag == "testsuite", "Unexpected Surefire XML root")
        for key in counts:
            counts[key] += int(suite.attrib[key])
        for case in suite.findall("testcase"):
            if (failure := case.find("failure")) is not None:
                failures.append({"suite": suite.attrib["name"], "test": case.attrib["name"],
                                 "type": failure.attrib.get("type", ""),
                                 "message": failure.attrib.get("message", "")})
    return counts, failures


def expected_red(result, counts, failures, task):
    return (result.code == 1 and counts["tests"] > counts["failures"] == len(failures) > 0
            and counts["errors"] == counts["skipped"] == 0
            and len({f["test"] for f in failures}) == len(failures)
            and all(f["suite"] == task["red_suite"] and f["type"] == "org.opentest4j.AssertionFailedError"
                    and task["red_marker"] in f["message"] for f in failures)
            and "BUILD FAILURE" in result.stdout
            and "There are test failures" in result.stdout)


def passed(result, counts):
    return result.code == 0 and counts["tests"] > 0 and not any(counts[k] for k in ("failures", "errors", "skipped"))


class Quality:
    def __init__(self, cfg):
        self.cfg = cfg

    def runtime_identity(self, cwd):
        options = self.cfg["quality"]
        runtimes = java_runtimes(cwd, options["java_versions"], options.get("jdk_homes"))
        maven = shutil.which("mvn")
        return [maven, Path(maven).stat().st_mtime_ns if maven else None,
                {year: [str(home), version, (home / "bin/java").stat().st_mtime_ns]
                 for year, (home, version) in runtimes.items()}]

    def process(self, argv, cwd, evidence, name, runtime=None):
        env = environment()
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
                                 heartbeat=settings["heartbeat_seconds"])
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
                      failure_details=[{"test": f["test"], "type": f["type"], "message": redact(f["message"])[:300]}
                                       for f in failures[:10]],
                      passed=expected_red(result, counts, failures, task))
        return [record]

    def green(self, task, workspace, evidence, before, edited):
        options = self.cfg["quality"]
        runtimes = java_runtimes(workspace, options["java_versions"], options.get("jdk_homes"))
        records = []
        for number, name in enumerate(sorted(edited), start=1):
            old = before / name
            result, record = self.process([*options["diff"], "--no-index", "--no-ext-diff", "--", str(old) if old.exists()
                                           else "/dev/null", str(workspace / name)],
                                          workspace, evidence, f"DIFF-{number}")
            record["passed"] = result.code in {0, 1} and not (result.stdout.strip() or result.stderr.strip())
            records.append(record)
        # Run the packaged consumer immediately after its prerequisite Java 21 package.
        for major in options["java_versions"]:
            if major not in runtimes:
                records.append({"gate": f"MAVEN-JAVA-{major}", "passed": not options["require_all_java_versions"],
                                "reason": f"Java {major} unavailable", "missing": True})
                continue
            name = f"MAVEN-JAVA-{major}"
            result, record = self.process(options["reactor"], workspace, evidence, name, runtimes[major])
            totals = dict(tests=0, failures=0, errors=0, skipped=0)
            suites, failures = {}, []
            for module in options["modules"]:
                evidence_name = f"{name}-" + module.replace("/", "-")
                counts, failed = self.collect(workspace / module / "target/surefire-reports", evidence, evidence_name)
                suites[module] = counts
                failures += failed
                for key, count in counts.items():
                    totals[key] += count
            # Which tests failed and why: a correction needs more than the counts.
            details = [{"suite": f["suite"], "test": f["test"], "type": f["type"], "message": redact(f["message"])[:300]}
                       for f in failures[:10]]
            record.update(totals, modules=suites, failure_details=details, passed=passed(result, totals)
                          and all(suite["tests"] > 0 for suite in suites.values()))
            records.append(record)
            if major == options["consumer_java"] and task["consumer_required"] and record["passed"]:
                result, record = self.process(options["consumer"], workspace, evidence, "CONSUMERS", runtimes[major])
                modes = {}
                for mode in ("kotlin19", "kotlin21", "legacy-abi"):
                    reports = workspace / "target/consumer-tests" / mode / "surefire-reports"
                    modes[mode] = self.collect(reports, evidence, f"CONSUMERS-{mode}")[0]
                expected = "Kotlin 1.9.25 rejected the published 1.1.0 Kotlin metadata as expected." in result.stdout
                record.update(modes=modes, expected_legacy_rejection=expected,
                              passed=expected and all(passed(result, counts) for counts in modes.values()))
                records.append(record)
        if task["consumer_required"] and not any(record["gate"] == "CONSUMERS" for record in records):
            records.append({"gate": "CONSUMERS", "passed": False, "missing": True,
                            "reason": "Prerequisite package on the configured consumer JDK did not pass"})
        return records
