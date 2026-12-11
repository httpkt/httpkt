"""A proposed factory.toml for a repository init reads: its checks, workspace and classification.

Nothing here runs a command. A proposal is text with the evidence for each part, shown to the owner, and it
becomes the project's settings only when the owner says yes at a terminal. Two shapes are recognised, the two
that are verified end to end: a Maven project and a Python project tested with unittest. Anything else gets no
proposal, and init keeps the settings that only let Factory read the repository.
"""
import json
from pathlib import Path
import re

ROOT_FILES = ("README.md", "AGENTS.md", "CHANGELOG.md", ".gitignore")
PYTHON_BUILD_FILES = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt")
JVM = {".kt": "Kotlin", ".java": "Java"}
RED_NOTES = {
    ".kt": ("a kotlin.test or JUnit assertion", 'assertEquals(0, count, "{marker} reason")'),
    ".java": ("a JUnit assertion", 'assertEquals(0, count, "{marker} reason")'),
}


def array(values):
    return "[" + ", ".join(json.dumps(value) for value in values) + "]"


def existing(root, names):
    return [name for name in names if (root / name).is_file() and not (root / name).is_symlink()]


def header(project):
    return ["# Shared Factory settings for this repository. Commit this file.",
            "# Proposed by init from the files named in its output, and accepted by a person at a terminal.",
            "# Providers, roles and pipelines are the engine's defaults; factory.local.toml holds personal settings.",
            "schema_version = 2", f"project = {json.dumps(project)}", ""]


def classification(extensions, production, tests):
    return ["[classification]", f"source_extensions = {array(extensions)}",
            f"production_directories = {array(production)}", f"test_directories = {array(tests)}",
            'documentation_extensions = [".md"]', 'documentation_files = ["README.md"]',
            "documentation_directories = []"]


def python_unittest(root, names, read, project):
    tests = [name for name in names if re.search(r"(^|/)test_[^/]*\.py$", name)]
    if not tests:
        return None
    folders = sorted({name.split("/")[0] for name in tests if "/" in name})
    if len(folders) != 1 or any("/" not in name for name in tests):
        return "its Python tests are not in one folder at the top of the repository"
    folder = folders[0]
    texts = [read(name) or "" for name in tests[:20]]
    if any(re.search(r"^\s*(import|from)\s+pytest\b", text, re.M) for text in texts):
        return "its tests use pytest, and so far Factory verifies Python projects tested with unittest"
    if not any(re.search(r"^\s*(import|from)\s+unittest\b", text, re.M) for text in texts):
        return "its Python tests do not import unittest"
    sources = [name for name in names if name.endswith(".py") and not name.startswith(folder + "/")
               and name not in PYTHON_BUILD_FILES]
    if any("/" not in name for name in sources):
        return "it has Python modules at the top of the repository, outside any folder"
    if any(name.startswith("build/") for name in names):
        return "it keeps files in build/, where the test reports would be written"
    tops = sorted({name.split("/")[0] for name in sources})
    if not tops:
        return "it has Python tests and no Python source folder"
    path, production = ("src", ["src"]) if "src" in tops else (".", tops)
    runner = ["python3", "-B", "{engine_unittest_junit}", "--path", path, "--output"]
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', 'build_directories = ["build", "__pycache__"]', "",
        "[quality.red]", f"argv = {array([*runner, 'build/red.xml', '{test_file}'])}", 'reports = "build/red.xml"',
        'failure_types = ["AssertionError"]', 'suite = "the name of the test file without .py"',
        'assertion = "a unittest assert method"', "example = 'self.assertEqual(0, count, \"{marker} reason\")'", "",
        "[[quality.checks]]", 'name = "UNITTEST"',
        f"argv = {array([*runner, 'build/tests.xml', '--discover', folder])}",
        'reports = { tests = "build/tests.xml" }', "",
        "[workspace]", f"files = {array(existing(root, (*ROOT_FILES[:1], *PYTHON_BUILD_FILES, *ROOT_FILES[1:])))}",
        f"prefixes = {array([top + '/' for top in dict.fromkeys([*production, folder])])}", "",
        *classification([".py"], production, [folder])]
    evidence = [f"{len(tests)} test file{'s' * (len(tests) > 1)} in {folder}/ that import unittest, such as {tests[0]}",
                f"Python source in {', '.join(top + '/' for top in production)}: imported with --path {path}",
                "the engine's own unittest runner writes the JUnit XML reports to build/, which Git must ignore"]
    return {"shape": "a Python project tested with unittest", "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join([*runner, "build/tests.xml", "--discover", folder])]}


def java_version(pom):
    for tag in ("java.version", "maven.compiler.release", "maven.compiler.target"):
        found = re.search(rf"<{re.escape(tag)}>\s*(\d+)\s*</{re.escape(tag)}>", pom)
        if found and int(found.group(1)) >= 11:
            return int(found.group(1)), tag
    return None, None


def maven(root, names, read, project):
    if "pom.xml" not in names:
        return None
    pom = read("pom.xml")
    if pom is None:
        return "its pom.xml could not be read as text"
    modules = re.findall(r"<module>\s*([^<\s]+)\s*</module>", pom)
    if any("/" in module or not (root / module / "pom.xml").is_file() for module in modules):
        return "its Maven modules are not folders at the top of the repository"
    bases = [module + "/" for module in modules] or [""]
    tests = [name for name in names if any(name.startswith(base + "src/test/") for base in bases)
             and Path(name).suffix in JVM]
    if not tests:
        return "it has a pom.xml and no Kotlin or Java tests under src/test"
    extensions = sorted({Path(name).suffix for name in names if Path(name).suffix in JVM
                         and any(name.startswith(base + "src/") for base in bases)})
    version, tag = java_version(pom)
    java = [f"java = {version}"] if version else []
    assertion, example = RED_NOTES[".kt" if ".kt" in extensions else ".java"]
    reports = "target/surefire-reports/TEST-*.xml"
    red = ["mvn", "-B", "-ntp", *(["-pl", "{module}"] if modules else []), "clean", "test", "-Dtest={class}"]
    verify = ["mvn", "-B", "-ntp", "clean", "verify"]
    groups = ", ".join(f"{json.dumps(module)} = {json.dumps(f'{module}/{reports}')}" for module in modules)
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', *([f"modules = {array(modules)}"] if modules else []),
        'build_directories = ["target"]', "",
        "[quality.red]", f"argv = {array(red)}",
        f"reports = {json.dumps(('{module}/' if modules else '') + reports)}", *java, 'uses = ["maven"]',
        'failure_types = ["org.opentest4j.AssertionFailedError", "java.lang.AssertionError"]',
        'output = ["BUILD FAILURE", "There are test failures"]',
        'suite = "the fully qualified test class, package.ClassName"', f"assertion = {json.dumps(assertion)}",
        f"example = '{example}'", "",
        "[[quality.checks]]", 'name = "MAVEN"', f"argv = {array(verify)}", *java, 'uses = ["maven"]',
        "reports = { " + (groups or f"tests = {json.dumps(reports)}") + " }", "",
        "[workspace]", f"files = {array(existing(root, ('pom.xml', *ROOT_FILES)))}",
        f"prefixes = {array([base + 'src/' for base in bases] if not modules else bases)}", "",
        *classification(extensions, ["*/src/main"] if modules else ["src/main"],
                        ["*/src/test"] if modules else ["src/test"])]
    evidence = ["pom.xml at the top of the repository: a Maven project"
                + (f" with the modules {', '.join(modules)}" if modules else " with one module"),
                f"{len(tests)} {' and '.join(JVM[extension] for extension in extensions)} test "
                f"file{'s' * (len(tests) > 1)} under src/test, such as {tests[0]}",
                (f"<{tag}>{version}</{tag}> in pom.xml: the checks run on JDK {version}" if version
                 else "pom.xml names no Java version: the checks run on the JDK your shell uses"),
                "Surefire writes the JUnit XML reports to target/, which Git must ignore"]
    return {"shape": "a Maven project", "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join(verify)]}


def propose(root, names, read):
    """names: the files Git tracks or would track. read: name -> text or None, never a secret.
    Returns a proposal, or the reason there is none as a sentence that completes "No proposal: ..."."""
    project = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(root).name).strip("-") or "project"
    reasons = []
    for shape in (maven, python_unittest):
        found = shape(Path(root), names, read, project)
        if isinstance(found, dict):
            return found
        if found:
            reasons.append(found)
    return "; ".join(reasons) or "it is neither a Maven project nor a Python project tested with unittest"
