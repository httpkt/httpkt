"""scripts/test-consumers.sh can keep third-party dependencies between runs, and only those.

The script runs here for real, in a made-up checkout, with a stand-in for Maven on PATH that records how
it was called and leaves in the private repository what a real run leaves there. Nothing is downloaded.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "test-consumers.sh"
VERSION = "9.9.9-SNAPSHOT"
LIBRARY = "org/example/lib/1.0/lib-1.0.jar"
MAVEN = r'''#!/usr/bin/env bash
echo "$*" >> "$STUB_CALLS"
repository="" fallback="" build=""
for argument in "$@"; do
    case "$argument" in
        help:evaluate) printf '%s' "9.9.9-SNAPSHOT"; exit 0 ;;
        -Dmaven.repo.local=*) repository="${argument#*=}" ;;
        -Dmaven.repo.local.tail=*) fallback="${argument#*=}" ;;
        -Dconsumer.build.directory=*) build="${argument#*=}" ;;
    esac
done
library="org/example/lib/1.0/lib-1.0.jar"
mkdir -p "$repository/org/example/lib/1.0" "$repository/org/example/other/2.0-SNAPSHOT"
if [[ -n "$fallback" && -f "$fallback/$library" ]]; then
    echo "cache" >> "$STUB_SOURCES"
elif [[ -f "$repository/$library" ]]; then
    echo "private" >> "$STUB_SOURCES"
else
    echo "downloaded" > "$repository/$library"
    echo "download" >> "$STUB_SOURCES"
fi
# What a real run leaves besides: the published httpkt jars, and files that are not the dependency itself.
mkdir -p "$repository/io/github/httpkt/httpkt-dsl/1.1.0"
echo "published" > "$repository/io/github/httpkt/httpkt-dsl/1.1.0/httpkt-dsl-1.1.0.jar"
echo "tried" > "$repository/$library.lastUpdated"
echo "listing" > "$repository/org/example/lib/maven-metadata-central.xml"
echo "checked" > "$repository/org/example/lib/resolver-status.properties"
echo "moving" > "$repository/org/example/other/2.0-SNAPSHOT/other-2.0-SNAPSHOT.jar"
if [[ "$build" == */kotlin19-published ]]; then
    echo "httpkt-dsl-1.1.0.jar!"
    echo "httpkt-functions-1.1.0.jar!"
    echo "metadata is 2.1.0, expected version is 1.9.0"
    exit 1
fi
[[ "$build" == */"${STUB_FAILS:-nothing}" ]] && exit 1
exit 0
'''


@unittest.skipUnless(shutil.which("bash") and shutil.which("rsync"), "needs bash and rsync")
class ConsumerCacheTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "check out"  # a space, as a home directory may have one
        (self.root / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, self.root / "scripts")
        (self.root / "pom.xml").write_text("<project/>\n")
        for module in ("httpkt-core", "httpkt-dsl", "httpkt-functions"):
            (self.root / module / "target").mkdir(parents=True)
            (self.root / module / "pom.xml").write_text("<project/>\n")
            (self.root / module / "target" / f"{module}-{VERSION}.jar").write_text("built now\n")
        tools = self.root.parent / "bin"
        tools.mkdir()
        (tools / "mvn").write_text(MAVEN)
        (tools / "mvn").chmod(0o755)
        self.calls, self.sources = self.root.parent / "calls", self.root.parent / "sources"
        self.cache = self.root.parent / "kept between runs"
        self.private = self.root / "target/consumer-tests/m2"
        self.environment = {"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "STUB_CALLS": str(self.calls),
                            "STUB_SOURCES": str(self.sources)}

    def run_script(self, *, cache=True, **extra):
        for record in (self.calls, self.sources):
            record.unlink(missing_ok=True)
        environment = {**self.environment, **extra, **({"HTTPKT_CONSUMER_CACHE": str(self.cache)} if cache else {})}
        done = subprocess.run(["bash", str(self.root / "scripts/test-consumers.sh")], env=environment, text=True,
                              capture_output=True, timeout=60)
        consumers = [line for line in self.calls.read_text().splitlines() if "help:evaluate" not in line]
        return done, consumers, self.sources.read_text().split()

    def kept(self):
        return sorted(path.relative_to(self.cache).as_posix() for path in self.cache.rglob("*") if path.is_file())

    def test_without_a_cache_the_script_runs_as_it_always_has(self):
        done, consumers, sources = self.run_script(cache=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Kotlin 1.9.25 rejected the published 1.1.0 Kotlin metadata as expected.", done.stdout)
        self.assertEqual(len(consumers), 5)
        self.assertTrue(all(f"-Dmaven.repo.local={self.private}" in line for line in consumers))
        self.assertFalse(any("maven.repo.local.tail" in line for line in consumers))
        self.assertFalse(self.cache.exists(), "CI and the release script name no cache and get none")

    def test_a_passing_run_keeps_third_party_dependencies_and_the_next_checkout_uses_them(self):
        done, consumers, sources = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(any("maven.repo.local.tail" in line for line in consumers), "there was nothing to use yet")
        self.assertEqual(sources[0], "download")
        self.assertEqual(self.kept(), [LIBRARY], "the released dependency, and nothing else")

        shutil.rmtree(self.root / "target")  # the next task builds in a new workspace
        done, consumers, sources = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sources, ["cache"] * 5, "nothing was downloaded again")
        self.assertTrue(all(f"-Dmaven.repo.local.tail={self.cache}" in line for line in consumers))
        self.assertTrue(all(f"-Dmaven.repo.local={self.private}" in line for line in consumers),
                        "the private repository still comes first")
        built = self.private / f"io/github/httpkt/httpkt-dsl/{VERSION}/httpkt-dsl-{VERSION}.jar"
        self.assertEqual(built.read_text(), "built now\n", "and holds the jars this checkout built")

    def test_the_projects_own_artifacts_never_enter_the_cache(self):
        self.run_script()
        self.assertTrue((self.private / "io/github/httpkt/httpkt-dsl/1.1.0/httpkt-dsl-1.1.0.jar").is_file())
        self.assertTrue((self.private / f"io/github/httpkt/httpkt-dsl/{VERSION}/httpkt-dsl-{VERSION}.jar").is_file())
        self.assertTrue((self.cache / LIBRARY).is_file())
        self.assertFalse((self.cache / "io/github/httpkt").exists(), "neither the jars under test nor the published ones")
        self.assertFalse(any("SNAPSHOT" in name or name.endswith((".lastUpdated", ".xml", ".properties"))
                             for name in self.kept()), "nor anything that can change or is not the dependency")

    def test_a_failing_run_leaves_the_cache_as_it_was(self):
        done, consumers, sources = self.run_script(STUB_FAILS="kotlin21")
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse(self.cache.exists())

    def test_a_kept_file_is_never_replaced(self):
        (self.cache / LIBRARY).parent.mkdir(parents=True)
        (self.cache / LIBRARY).write_text("kept first\n")
        (self.private / LIBRARY).parent.mkdir(parents=True)
        (self.private / LIBRARY).write_text("another copy\n")
        done, consumers, sources = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.cache / LIBRARY).read_text(), "kept first\n")

    def test_two_checkouts_filling_the_same_cache_at_once_both_pass(self):
        other = self.root.parent / "second check out"
        shutil.copytree(self.root, other)
        runs = [subprocess.Popen(["bash", str(root / "scripts/test-consumers.sh")], text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env={**self.environment, "HTTPKT_CONSUMER_CACHE": str(self.cache),
                                      "STUB_CALLS": str(root / "calls"), "STUB_SOURCES": str(root / "sources")})
                for root in (self.root, other)]
        for run in runs:
            output, errors = run.communicate(timeout=60)
            self.assertEqual((run.returncode, errors), (0, ""), output)
        self.assertEqual(self.kept(), [LIBRARY])
        self.assertEqual((self.cache / LIBRARY).read_text(), "downloaded\n")
        self.assertEqual([path.name for path in self.cache.rglob(".*")], [], "no half-written file is left behind")

    def test_a_cache_that_cannot_be_written_does_not_fail_the_tests(self):
        self.cache.write_text("a file where the directory should be\n")
        done, consumers, sources = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("not updated", done.stderr)
        self.assertFalse(any("maven.repo.local.tail" in line for line in consumers))


if __name__ == "__main__":
    unittest.main()
