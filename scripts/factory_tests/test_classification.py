"""Which files are production code, tests or documentation, and what each answer decides.

The rules come from [classification] in factory.toml. A category is not a permission: the controller uses
files for different purposes (context for refinement, test writing, implementation, documentation,
statistics, consumer checks and the changelog), and these tests keep those purposes apart.

No model, no Maven and no network. Scope checks run against a temporary folder; the routing tests use the
synthetic Git fixture of the other suites with fake agents and gates.
"""
from contextlib import redirect_stdout
import copy
from io import StringIO
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest

import test_factory as legacy
import test_intake as intake_suite
from factory_engine import metrics, rules
from factory_engine.classification import FileRules, file_rules
from factory_engine.core import Blocked, State, load_config
from factory_engine.intake import HEADINGS, load_tasks, validate_refinement, validate_scope
from factory_engine.quality import red_command
from factory_engine.workflow import Workflow


TASK = {"id": "F001", "kind": "feature"}
SPEC = "# F001 Keep it\n\n" + "".join(f"## {heading}\n\nText.\n\n" for heading in HEADINGS)
SEPARATE = "Test and production scope must be separate"
OUTSIDE = "outside allowed project inputs"


PYTHON = {
    "source_extensions": [".py"],
    "production_directories": ["src"],
    "test_directories": ["tests"],
    "documentation_extensions": [".md"],
    "documentation_files": ["README.md", "CHANGELOG.md"],
    "documentation_directories": ["docs"],
}


def scope(tests=(), production=(), **extra):
    return {"outcome": "ready", "title": "Keep it", "risk": "normal", "pipeline": "standard",
            "verification": "green", "paths": [], "test_files": list(tests), "implementation_files": list(production),
            "findings": [], "red_suite": None, **extra}


class HttpktCategoryTest(unittest.TestCase):
    """The categories the httpkt configuration gives, and why a category is not a permission."""

    rules = legacy.CFG["file_rules"]

    def categories(self, expected):
        for path, category in expected.items():
            with self.subTest(path=path):
                self.assertEqual(self.rules.category(path), category)

    def test_the_project_files(self):
        self.categories({
            "httpkt-dsl/src/main/kotlin/Client.kt": "production",
            "httpkt-functions/src/main/java/Client.java": "production",
            "httpkt-dsl/src/test/kotlin/ClientTest.kt": "test",
            "httpkt-functions/src/test/java/ClientTest.java": "test",
            "README.md": "documentation",
            "AGENTS.md": "documentation",
            "CHANGELOG.md": "documentation",
            "docs/architecture/design.md": "documentation",
            "pom.xml": "other",
            "LICENSE": "other",
            ".github/workflows/maven-test.yml": "other",
        })

    def test_directories_decide_before_extensions(self):
        self.categories({
            "httpkt-dsl/src/main/resources/app.properties": "production",
            "httpkt-dsl/src/test/resources/response.json": "test",
            "httpkt-dsl/src/main/kotlin/notes.md": "production",
            "httpkt-dsl/src/main/kotlin/a/b/c/My Client.kt": "production",
            "consumer-tests/src/main/kotlin/Consumer.kt": "production",
            "consumer-tests/src/test/kotlin/ConsumerTest.kt": "test",
            "consumer-tests/pom.xml": "other",
        })

    def test_near_names_case_and_root_folders_do_not_match(self):
        self.categories({
            "httpkt-dsl/src/mainly/Client.kt": "other",
            "httpkt-dsl/src/main-backup/Client.kt": "other",
            "httpkt-dsl/src/testing/ClientTest.kt": "other",
            "httpkt-dsl/src/test-data/response.json": "other",
            "httpkt-dsl/src/Main/kotlin/Client.kt": "other",
            "src/main/kotlin/Client.kt": "other",
            "README.MD": "other",
            "httpkt-dsl/src/main/kotlin/build.gradle.kts": "production",
        })

    def test_writable_files_are_narrower_than_their_category(self):
        rules = self.rules
        self.assertTrue(rules.writable_production("httpkt-dsl/src/main/kotlin/a/Client.kt"))
        self.assertTrue(rules.writable_test("httpkt-functions/src/test/java/ClientTest.java"))
        for path in ("httpkt-dsl/src/main/resources/app.properties", "httpkt-dsl/src/main/kotlin/Client.KT",
                     "httpkt-dsl/src/main/kotlin/build.gradle.kts", "httpkt-dsl/src/test/kotlin/ClientTest.kt"):
            with self.subTest(path=path):
                self.assertFalse(rules.writable_production(path))
        self.assertFalse(rules.writable_test("httpkt-dsl/src/main/kotlin/Client.kt"))
        for path in ("README.md", "AGENTS.md", "CHANGELOG.md", "docs/a/b.md"):
            with self.subTest(path=path):
                self.assertTrue(rules.writable_documentation(path))
        closed = {"httpkt-dsl/README.md": "documentation", ".ai-factory/README.md": "documentation",
                  "httpkt-dsl/src/main/kotlin/notes.md": "production", "docs/diagram.png": "other",
                  "LICENSE": "other", "README.MD": "other"}
        for path, category in closed.items():
            with self.subTest(path=path):
                self.assertEqual(rules.category(path), category)
                self.assertFalse(rules.writable_documentation(path))

    def test_discovery_reads_source_files_that_no_writer_may_change(self):
        found = "consumer-tests/src/fixture.kt"
        self.assertTrue(self.rules.is_source(found))
        self.assertFalse(self.rules.writable_production(found) or self.rules.writable_test(found))
        self.assertFalse(self.rules.is_source("httpkt-dsl/src/main/resources/app.properties"))


class PythonProjectTest(unittest.TestCase):
    """The same module classifies a Python layout from configuration alone. No Python build is run."""

    rules = file_rules(PYTHON)

    def test_categories(self):
        expected = {
            "src/calculator.py": "production",
            "src/services/customer.py": "production",
            "tests/test_calculator.py": "test",
            "tests/unit/test_customer.py": "test",
            "README.md": "documentation",
            "docs/usage.md": "documentation",
            "pyproject.toml": "other",
            ".gitignore": "other",
        }
        for path, category in expected.items():
            with self.subTest(path=path):
                self.assertEqual(self.rules.category(path), category)
        self.assertTrue(self.rules.writable_production("src/services/customer.py"))
        self.assertTrue(self.rules.writable_test("tests/unit/test_customer.py"))
        self.assertTrue(self.rules.writable_documentation("docs/usage.md"))

    def test_a_kotlin_file_is_not_source_here(self):
        self.assertEqual(self.rules.category("src/Legacy.kt"), "production")
        self.assertFalse(self.rules.is_source("src/Legacy.kt"))
        self.assertFalse(self.rules.writable_production("src/Legacy.kt"))

    def test_tests_inside_the_source_folder_count_as_tests(self):
        nested = file_rules({**PYTHON, "test_directories": ["src/tests"]})
        self.assertEqual(nested.category("src/tests/test_calculator.py"), "test")
        self.assertEqual(nested.category("src/calculator.py"), "production")
        self.assertEqual(nested.category("tests/test_calculator.py"), "other")
        self.assertFalse(nested.writable_production("src/tests/test_calculator.py"))

    def test_the_engine_takes_a_python_scope_from_configuration_alone(self):
        shared = (legacy.ROOT / ".ai-factory/factory.toml").read_text()
        table = "[classification]\n" + "".join(f"{key} = {value!r}\n".replace("'", '"') for key, value in PYTHON.items())
        shared = re.sub(r"\[classification\]\n(?:\w+ = .*\n)+", table, shared)
        shared = re.sub(r"\[workspace\]\n(?:\w+ = .*\n)+",
                        '[workspace]\nfiles = ["README.md", "pyproject.toml"]\nprefixes = ["src/", "tests/", "docs/"]\n',
                        shared)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / ".ai-factory").mkdir()
            (Path(folder) / ".ai-factory/factory.toml").write_text(shared)
            cfg = load_config(Path(folder) / ".ai-factory/factory.toml", include_local=False)
            self.assertEqual(cfg["file_rules"], self.rules)
            accepted = scope(production=["src/calculator.py", "docs/usage.md"])
            self.assertEqual(validate_refinement(Path(folder), cfg, TASK, accepted, SPEC)["implementation_files"],
                             ["src/calculator.py", "docs/usage.md"])
            for path in ("src/Legacy.kt", "tests/test_calculator.py", "src/notes.md"):
                with self.subTest(path=path), self.assertRaisesRegex(Blocked, SEPARATE):
                    validate_refinement(Path(folder), cfg, TASK, scope(production=[path]), SPEC)


class ConfigurationTest(unittest.TestCase):
    """Rules that cannot be read one way only are refused, with the setting to correct."""

    def refused(self, message, **changes):
        with self.assertRaisesRegex(ValueError, message):
            file_rules({**PYTHON, **changes})

    def test_a_missing_section_or_setting(self):
        with self.assertRaisesRegex(ValueError, r"no \[classification\] section"):
            file_rules(None)
        incomplete = dict(PYTHON)
        del incomplete["test_directories"]
        with self.assertRaisesRegex(ValueError, r"\[classification\]\.test_directories is missing"):
            file_rules(incomplete)

    def test_a_misspelt_setting_names_the_one_meant(self):
        with self.assertRaisesRegex(ValueError, r"\[classification\]\.source_extension: did you mean source_extensions"):
            file_rules({**PYTHON, "source_extension": [".py"]})
        with self.assertRaisesRegex(ValueError, "Known settings"):
            file_rules({**PYTHON, "colour": ["red"]})

    def test_types_and_empty_values(self):
        self.refused(r"source_extensions must be a list", source_extensions=".py")
        self.refused(r"production_directories must be a list", production_directories=["src", 1])
        self.refused(r"test_directories must be a list", test_directories=[""])
        self.refused(r"source_extensions must name at least one", source_extensions=[])
        self.refused(r"production_directories must name at least one", production_directories=[])
        self.refused(r"documentation_files lists an entry twice", documentation_files=["README.md", "README.md"])
        self.assertEqual(file_rules({**PYTHON, "documentation_files": [], "documentation_directories": []})
                         .writable_documentation("README.md"), False)

    def test_extensions(self):
        for value in ("py", ".", ".p y", "*.py", ".py/"):
            with self.subTest(value=value):
                self.refused(r"source_extensions: .* is not a file extension", source_extensions=[value])
        self.assertEqual(file_rules({**PYTHON, "source_extensions": [".test.ts"]}).source_extensions, (".test.ts",))

    def test_paths_stay_inside_the_repository(self):
        for value in ("../src", "/src", "src/", "./src", "src/../tests", "src\\main", "src//main"):
            with self.subTest(value=value):
                self.refused(r"production_directories: .* must be a relative path", production_directories=[value])
        self.refused(r"documentation_files: .* must be a relative path", documentation_files=["/README.md"])
        self.refused(r"may use \* only as a whole directory name", test_directories=["test*"])
        self.refused(r"must name one file", documentation_files=["docs/*.md"])

    def test_a_path_must_name_real_folders(self):
        # "." has no names at all, so it would match every file; the others are not folders a project has.
        for field in ("production_directories", "test_directories", "documentation_directories"):
            for value in (".", " ", "src/ /main", "src/\x00", "src/\tmain", "docs\n", "C:/project/src", "c:"):
                with self.subTest(field=field, value=value):
                    self.refused(rf"\[classification\]\.{field}: .* must be a relative path", **{field: [value]})
        self.refused(r"documentation_files: .* must be a relative path", documentation_files=["C:/README.md"])
        spaced = file_rules({**PYTHON, "production_directories": ["my app/src"], "documentation_directories": ["user docs"],
                             "documentation_files": ["Read Me.md"]})
        self.assertEqual(spaced.category("my app/src/main.py"), "production")
        self.assertTrue(spaced.writable_documentation("user docs/guide.md"))
        self.assertTrue(spaced.writable_documentation("Read Me.md"))

    def test_extensions_that_end_alike_across_categories_are_ambiguous(self):
        self.refused(r'Ambiguous classification: source extension "\.ts" overlaps documentation extension "\.test\.ts"',
                     source_extensions=[".ts"], documentation_extensions=[".test.ts"], documentation_files=[])
        self.refused(r'Ambiguous classification: source extension "\.test\.ts" overlaps documentation extension "\.ts"',
                     source_extensions=[".test.ts"], documentation_extensions=[".ts"], documentation_files=[])
        compound = file_rules({**PYTHON, "source_extensions": [".ts", ".test.ts", ".spec.js"]})
        self.assertTrue(compound.is_source("src/Example.test.ts"))
        self.assertEqual(file_rules({**PYTHON, "documentation_extensions": [".md", ".test.md"]}).documentation_extensions,
                         (".md", ".test.md"))

    def test_the_project_rules_stay_valid(self):
        self.assertEqual(legacy.CFG["file_rules"].production_directories, (("*", "src", "main"),))
        self.assertEqual(file_rules(PYTHON).test_directories, (("tests",),))

    def test_conflicting_rules(self):
        self.refused("both a production and a test directory", test_directories=["src"])
        self.refused("lies inside test directory tests and would never apply",
                     production_directories=["src", "tests/fixtures"])
        self.refused("lies inside test directory \\*/tests", production_directories=["lib/tests/data"],
                     test_directories=["*/tests"])
        self.refused("both a source and a documentation extension", documentation_extensions=[".md", ".py"])
        self.refused("LICENSE has no documentation extension", documentation_files=["README.md", "LICENSE"])

    def test_the_configuration_flow_reports_the_problem_and_keeps_it_shared(self):
        shared = (legacy.ROOT / ".ai-factory/factory.toml").read_text()
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "factory.toml"
            file.write_text(shared.replace('test_directories = ["*/src/test"]', 'test_directories = ["*/src/main"]'))
            with self.assertRaisesRegex(Blocked, "both a production and a test directory"):
                load_config(file)
            file.write_text(re.sub(r"\[classification\]\n(?:\w+ = .*\n)+", "", shared))
            with self.assertRaisesRegex(Blocked, r"no \[classification\] section"):
                load_config(file)
            file.write_text(shared)
            (Path(folder) / "factory.local.toml").write_text('[classification]\nsource_extensions = [".md"]\n')
            with self.assertRaisesRegex(Blocked, "Unsupported local configuration section"):
                load_config(file)

    def test_rules_are_immutable(self):
        with self.assertRaises(AttributeError):
            legacy.CFG["file_rules"].source_extensions = (".md",)
        self.assertIsInstance(legacy.CFG["file_rules"], FileRules)


class HttpktScopeTest(unittest.TestCase):
    """What the httpkt configuration lets each writer change. The files need not exist yet."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cfg = copy.deepcopy(legacy.CFG)

    def validate(self, detail, task=TASK):
        return validate_refinement(self.root, self.cfg, task, detail, SPEC)

    def refused(self, message, **files):
        with self.assertRaisesRegex(Blocked, message):
            self.validate(scope(**files))

    def test_source_files_in_test_and_production_directories_are_writable(self):
        tests = ["httpkt-dsl/src/test/kotlin/example/ClientTest.kt",
                 "httpkt-functions/src/test/java/example/deeper/ClientTest.java"]
        production = ["httpkt-dsl/src/main/kotlin/example/Client.kt",
                      "httpkt-functions/src/main/java/example/a/b/c/Client.java",
                      "httpkt-dsl/src/main/kotlin/example/My Client.kt"]
        result = self.validate(scope(tests, production))
        self.assertEqual((result["test_files"], result["implementation_files"]), (tests, production))

    def test_root_documentation_and_the_docs_folder_are_writable(self):
        production = ["README.md", "AGENTS.md", "CHANGELOG.md", "docs/architecture/design.md"]
        self.assertEqual(self.validate(scope(production=production))["implementation_files"], production)

    def test_production_code_is_never_a_test_file_and_tests_are_never_production(self):
        self.refused(SEPARATE, tests=["httpkt-dsl/src/main/kotlin/Client.kt"], production=["README.md"])
        self.refused(SEPARATE, production=["httpkt-dsl/src/test/kotlin/ClientTest.kt"])
        self.refused(SEPARATE, tests=["httpkt-dsl/src/test/kotlin/T.kt"], production=["httpkt-dsl/src/test/kotlin/T.kt"])

    def test_resources_count_as_production_or_tests_but_are_not_writable(self):
        self.refused(SEPARATE, production=["httpkt-dsl/src/main/resources/app.properties"])
        self.refused(SEPARATE, tests=["httpkt-dsl/src/test/resources/response.json"], production=["README.md"])

    def test_directory_names_match_whole_segments_only(self):
        for name in ("mainly", "main-backup"):
            with self.subTest(name=name):
                self.refused(SEPARATE, production=[f"httpkt-dsl/src/{name}/kotlin/Client.kt"])
        for name in ("testing", "test-data"):
            with self.subTest(name=name):
                self.refused(SEPARATE, tests=[f"httpkt-dsl/src/{name}/kotlin/ClientTest.kt"], production=["README.md"])

    def test_names_are_case_sensitive(self):
        self.refused(SEPARATE, production=["httpkt-dsl/src/main/kotlin/Client.KT"])
        self.refused(SEPARATE, production=["httpkt-dsl/src/Main/kotlin/Client.kt"])
        self.refused(SEPARATE, production=["docs/Guide.MD"])

    def test_markdown_alone_gives_no_write_access(self):
        self.refused(SEPARATE, production=["httpkt-dsl/src/notes.md"])
        self.refused(SEPARATE, production=["httpkt-dsl/src/main/kotlin/notes.md"])
        self.refused(SEPARATE, production=["docs/diagram.png"])
        self.refused(OUTSIDE, production=[".ai-factory/README.md"])

    def test_other_project_files_are_not_writable(self):
        for path in ("pom.xml", "LICENSE", ".github/workflows/maven-test.yml", "scripts/test-consumers.sh"):
            with self.subTest(path=path):
                self.refused(SEPARATE, production=[path])

    def test_the_workspace_allowlist_still_comes_first(self):
        for path in ("src/main/kotlin/Client.kt", "other-module/src/main/kotlin/Client.kt", "scripts/Tool.kt"):
            with self.subTest(path=path):
                self.refused(OUTSIDE, production=[path])

    def test_classification_never_widens_the_workspace(self):
        self.cfg["workspace"]["prefixes"].remove("docs/")
        self.refused(OUTSIDE, production=["docs/usage.md"])
        self.cfg["workspace"]["files"].remove("AGENTS.md")
        self.refused(OUTSIDE, production=["AGENTS.md"])

    def test_consumer_tests_hold_production_code_but_no_module_tests(self):
        production = ["consumer-tests/src/main/kotlin/Consumer.kt"]
        self.assertEqual(self.validate(scope(production=production))["implementation_files"], production)
        self.refused("configured module", tests=["consumer-tests/src/test/kotlin/ConsumerTest.kt"],
                     production=production)

    def test_unsafe_paths_are_refused_before_any_classification(self):
        self.refused("Invalid repository path", production=["../httpkt-dsl/src/main/kotlin/Client.kt"])
        self.refused("Invalid repository path", production=["/httpkt-dsl/src/main/kotlin/Client.kt"])
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        os.symlink(outside.name, self.root / "httpkt-dsl")
        self.refused("Symlink", production=["httpkt-dsl/src/main/kotlin/Client.kt"])

    def test_red_still_needs_one_configured_module_and_the_test_class_name(self):
        tests = ["httpkt-dsl/src/test/kotlin/example/ClientTest.kt"]
        production = ["httpkt-dsl/src/main/kotlin/example/Client.kt"]
        red = scope(tests, production, verification="red", red_suite="example.ClientTest")
        self.assertEqual(self.validate(red)["red_suite"], "example.ClientTest")
        with self.assertRaisesRegex(Blocked, "exactly one approved test file that holds the suite example.OtherTest"):
            self.validate({**red, "red_suite": "example.OtherTest"})
        with self.assertRaisesRegex(Blocked, "RED requires"):
            self.validate({**red, "test_files": [*tests, "httpkt-functions/src/test/java/ClientTest.java"]})
        with self.assertRaisesRegex(Blocked, "exactly one approved test file"):  # two files could hold the suite
            self.validate({**red, "test_files": [*tests, "httpkt-dsl/src/test/java/example/ClientTest.java"]})
        (self.root / "httpkt-dsl/src/test/kotlin/example").mkdir(parents=True)
        (self.root / tests[0]).write_text("package io.example\n\nclass ClientTest\n")
        with self.assertRaisesRegex(Blocked, "io.example.ClientTest"):
            self.validate(red)

    def test_red_binds_a_suite_to_its_test_file_in_any_language(self):
        # Python names a suite after the test file, Kotlin after the class in it: the file's name is a part of both.
        rules = file_rules({"source_extensions": [".py"], "production_directories": ["src"],
                            "test_directories": ["tests"], "documentation_extensions": [".md"],
                            "documentation_files": ["README.md"], "documentation_directories": []})
        cfg = {**self.cfg, "file_rules": rules, "quality": {**self.cfg["quality"], "modules": []},
               "workspace": {"files": ["README.md"], "prefixes": ["src/", "tests/"]}}
        red = scope(["tests/test_calc.py", "tests/test_other.py"], ["src/calc.py"], verification="red",
                    red_suite="test_calc")
        for suite in ("test_calc", "unit.test_calc", "tests.test_calc.CalcTest"):
            validate_scope(self.root, cfg, {**red, "paths": [], "red_suite": suite})
            self.assertEqual(red_command({**red, "red_suite": suite, "red_marker": "m"},
                                         {"argv": ["python3", "{test_file}", "{class}"], "reports": "build/red.xml"})[0],
                             ["python3", "tests/test_calc.py", "test_calc"])
        for suite in ("calc", "test_calcs", "tests", "tests/test_calc.py", "test_calc.test_other"):
            with self.subTest(suite=suite), self.assertRaisesRegex(Blocked, "RED"):
                validate_scope(self.root, cfg, {**red, "paths": [], "red_suite": suite})

    def test_the_changelog_joins_a_change_to_production_code_only(self):
        (self.root / "CHANGELOG.md").write_text("# Changelog\n")
        code = ["httpkt-dsl/src/main/kotlin/Client.kt"]
        self.assertEqual(self.validate(scope(production=code))["implementation_files"], [*code, "CHANGELOG.md"])
        self.assertEqual(self.validate(scope(production=["README.md"]))["implementation_files"], ["README.md"])
        tests_only = scope(["httpkt-dsl/src/test/kotlin/ClientTest.kt"], ["docs/usage.md"])
        self.assertEqual(self.validate(tests_only)["implementation_files"], ["docs/usage.md"])

    def test_security_work_still_needs_tests(self):
        with self.assertRaisesRegex(Blocked, "adversarial tests"):
            self.validate(scope(production=["httpkt-dsl/src/main/kotlin/Client.kt"]), {**TASK, "kind": "security"})


class ChangelogScopeRulesTest(unittest.TestCase):
    """CHANGELOG.md joins a change to production code only where a writer could have named it itself."""

    CODE = ["httpkt-dsl/src/main/kotlin/Client.kt"]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cfg = copy.deepcopy(legacy.CFG)
        (self.root / "CHANGELOG.md").write_text("# Changelog\n")

    def classify(self, **changes):
        """New rules the way load_config makes them: the section and the FileRules read from it."""
        self.cfg["classification"] = {**self.cfg["classification"], **changes}
        self.cfg["file_rules"] = file_rules(self.cfg["classification"])

    def scope_of(self, production):
        return validate_refinement(self.root, self.cfg, TASK, scope(production=production), SPEC)["implementation_files"]

    def test_an_allowed_changelog_is_added_once(self):
        self.assertEqual(self.scope_of(self.CODE), [*self.CODE, "CHANGELOG.md"])
        self.assertEqual(self.scope_of([*self.CODE, "CHANGELOG.md"]), [*self.CODE, "CHANGELOG.md"])

    def test_a_changelog_the_documentation_rules_do_not_name_is_left_out(self):
        self.classify(documentation_files=["README.md", "AGENTS.md"])
        self.assertEqual(self.scope_of(self.CODE), self.CODE)

    def test_a_changelog_without_a_documentation_extension_is_left_out(self):
        self.classify(documentation_extensions=[".rst"], documentation_files=["README.rst"])
        self.assertEqual(self.scope_of(self.CODE), self.CODE)

    def test_a_changelog_outside_the_workspace_is_left_out(self):
        self.cfg["workspace"]["files"].remove("CHANGELOG.md")
        self.assertEqual(self.scope_of(self.CODE), self.CODE)

    def test_a_missing_changelog_is_neither_added_nor_created(self):
        (self.root / "CHANGELOG.md").unlink()
        self.assertEqual(self.scope_of(self.CODE), self.CODE)
        self.assertFalse((self.root / "CHANGELOG.md").exists())

    def test_documentation_work_gets_no_changelog(self):
        self.assertEqual(self.scope_of(["README.md", "docs/usage.md"]), ["README.md", "docs/usage.md"])

    def test_the_file_limit_is_kept(self):
        full = [f"httpkt-dsl/src/main/kotlin/File{index}.kt" for index in range(16)]
        self.assertEqual(self.scope_of(full), full)

    def test_a_changelog_the_rules_forbid_is_refused_when_named(self):
        self.classify(documentation_files=["README.md", "AGENTS.md"])
        with self.assertRaisesRegex(Blocked, "CHANGELOG.md is neither"):
            self.scope_of([*self.CODE, "CHANGELOG.md"])


class RoutingTest(unittest.TestCase):
    """What a classified scope decides once approved: consumer checks and which writer implements it."""

    def setUp(self):
        self.suite = intake_suite.PhaseThreeTest()
        self.suite.setUp()
        self.addCleanup(self.suite.doCleanups)

    def roles(self, flow):
        return [(call["stage"], call["role"]) for call in flow.planned_calls()]

    def test_a_change_to_production_code_runs_the_consumer_checks_and_the_developer(self):
        flow = self.suite.approved_flow()
        self.assertTrue(flow.task["production_changed"])
        self.assertIn(("implement", "developer"), self.roles(flow))
        self.assertEqual(flow.pipeline, "standard")

    def test_documentation_only_work_skips_consumer_checks_and_uses_the_documentation_writer(self):
        self.suite.providers.detail.update(verification="green", test_files=[], red_suite=None,
                                           implementation_files=["README.md", "docs/usage.md"])
        (self.suite.root / "README.md").write_text("Old description\n")
        flow = self.suite.approved_flow()
        self.assertFalse(flow.task["production_changed"])
        self.assertIn(("implement", "documentation"), self.roles(flow))
        with redirect_stdout(StringIO()):
            flow.advance()
        self.assertIn(("implement", "documentation", "gemini-4-hydrogen-medium"), self.suite.providers.calls)


class ReportTest(unittest.TestCase):
    """The report counts the unique files of the final candidate by the configured categories."""

    def test_files_by_category(self):
        diff = "".join(f"diff --git a/{path} b/{path}\n" for path in (
            "httpkt-dsl/src/main/kotlin/A.kt", "httpkt-dsl/src/main/resources/app.properties",
            "httpkt-dsl/src/test/kotlin/ATest.kt", "httpkt-dsl/src/main/kotlin/A.kt", "README.md",
            ".ai-factory/notes.md", "pom.xml"))
        changes = lambda text: [{"path": line.split(" b/", 1)[1]} for line in text.splitlines()]
        found = metrics.files({"verified": True, "diff": diff}, changes, legacy.CFG["file_rules"])
        self.assertEqual({kind: found[kind] for kind in metrics.FILE_KINDS},
                         {"production": 2, "test": 1, "documentation": 2, "other": 1})
        self.assertIsNone(metrics.files(None, changes, legacy.CFG["file_rules"]))

    def test_the_same_diff_counts_by_another_projects_rules(self):
        diff = "diff --git a/src/app.py b/src/app.py\ndiff --git a/tests/test_app.py b/tests/test_app.py\n"
        changes = lambda text: [{"path": line.split(" b/", 1)[1]} for line in text.splitlines()]
        found = metrics.files({"verified": False, "diff": diff}, changes, file_rules(PYTHON))
        self.assertEqual(found["paths"]["production"], ["src/app.py"])
        self.assertEqual(found["paths"]["test"], ["tests/test_app.py"])


class SavedScopeTest(unittest.TestCase):
    """A new baseline reuses the saved refinement only while its scope is still allowed by today's rules.

    Each change is written to the fixture's factory.toml and read back by a new Workflow, as the next
    ./factory command would: the rules the engine enforces, not a dictionary patched in memory.
    """

    def setUp(self):
        self.suite = intake_suite.PhaseThreeTest()
        self.suite.setUp()
        self.addCleanup(self.suite.doCleanups)
        self.root = self.suite.root
        self.asked = []

    def confirm(self, kind, binding):
        self.asked.append(kind)
        return True

    def approved(self, **detail):
        self.suite.providers.detail.update(detail)
        with redirect_stdout(StringIO()):
            flow = self.suite.approved_flow()
        return flow.task["id"]

    def change_config(self, old, new):
        config = self.root / ".ai-factory/factory.toml"
        text = config.read_text()
        self.assertIn(old, text)
        config.write_text(text.replace(old, new, 1))

    def reopen(self, key):
        cfg = load_config(self.root / ".ai-factory/factory.toml")
        load_tasks(self.root, cfg)
        task = cfg["tasks"][key]
        return Workflow(self.root, cfg, task, State(self.root / ".ai-factory/local" / key, task),
                        self.suite.providers, self.suite.gates)

    def new_baseline(self, key):
        """prepare() as every command does, then approve --baseline. Returns the result and what was printed."""
        flow = self.reopen(key)
        with redirect_stdout(StringIO()) as out:
            with self.assertRaisesRegex(Blocked, "drifted"):
                flow.prepare()
            done = flow.approve("baseline", self.confirm)
        return flow, done, out.getvalue()

    def assert_refused(self, key, path):
        calls = len(self.suite.providers.calls)
        flow, done, printed = self.new_baseline(key)
        self.assertFalse(done)
        self.assertEqual(self.asked, [], "the old scope is never offered for approval")
        self.assertEqual((flow.data["stage"], flow.data["approvals"]), ("BACKLOG", {}))
        self.assertNotIn("refinement", flow.data)
        self.assertIn("no longer matches the project rules", printed)
        self.assertIn(path, printed)
        self.assertIn(f"./factory refine {key}", printed)
        self.assertTrue(list((flow.state.directory / "history").glob("*.json")), "the old state is kept")
        # The next command, in a new process, sees the same reset task and cannot approve it either.
        again = self.reopen(key)
        again.prepare()
        self.assertEqual(again.data["stage"], "BACKLOG")
        with self.assertRaisesRegex(Blocked, "ready specification"):
            again.approve("baseline", self.confirm)
        self.assertEqual(len(self.suite.providers.calls), calls, "no model is called by the baseline check")

    def assert_reused(self, key):
        calls = len(self.suite.providers.calls)
        scope = self.reopen(key).data["refinement"]
        flow, done, _ = self.new_baseline(key)
        self.assertTrue(done)
        self.assertEqual(self.asked, ["new source baseline"])
        self.assertEqual(flow.data["refinement"], scope)
        self.assertEqual(flow.data["stage"], "REFINED")
        self.assertEqual(len(self.suite.providers.calls), calls)

    def test_a_production_file_whose_extension_is_no_longer_source(self):
        java = "httpkt-dsl/src/main/java/example/Client.java"
        key = self.approved(implementation_files=[java])
        self.change_config('source_extensions = [".kt", ".java"]', 'source_extensions = [".kt"]')
        self.assert_refused(key, java)

    def test_a_test_file_outside_the_new_test_directories(self):
        key = self.approved()
        self.change_config('test_directories = ["*/src/test"]', 'test_directories = ["*/src/it"]')
        self.assert_refused(key, legacy.TEST_PATH)

    def test_documentation_that_is_no_longer_writable(self):
        key = self.approved(implementation_files=[legacy.PROD_PATH, "AGENTS.md"])
        self.change_config('documentation_files = ["README.md", "CHANGELOG.md", "AGENTS.md"]',
                           'documentation_files = ["README.md", "CHANGELOG.md"]')
        self.assert_refused(key, "AGENTS.md")

    def test_a_planned_new_file_outside_the_workspace(self):
        # The file does not exist yet, so the source manifest cannot notice that the workspace lost it.
        key = self.approved(implementation_files=[legacy.PROD_PATH, "docs/usage.md"])
        self.change_config('prefixes = ["docs/", ', 'prefixes = [')
        self.assert_refused(key, "docs/usage.md")

    def test_more_source_extensions_keep_the_refinement(self):
        key = self.approved()
        self.change_config('source_extensions = [".kt", ".java"]', 'source_extensions = [".kt", ".java", ".kts"]')
        self.assert_reused(key)

    def test_an_unrelated_rule_change_keeps_the_refinement(self):
        key = self.approved(implementation_files=[legacy.PROD_PATH, "docs/usage.md"])
        self.change_config('documentation_directories = ["docs"]', 'documentation_directories = ["docs", "guides"]')
        self.assert_reused(key)
        self.asked.clear()
        self.change_config('"docs", "guides"]', '"docs"]')
        workflow = self.root / ".ai-factory/WORKFLOW.md"
        workflow.write_text(workflow.read_text() + "\nA changed rule.\n")
        self.assert_reused(key)


class PolicyHashTest(unittest.TestCase):
    """Classification decides what writers may change, so its code and its rules are bound by approvals."""

    def setUp(self):
        self.suite = intake_suite.PhaseThreeTest()
        self.suite.setUp()
        self.addCleanup(self.suite.doCleanups)
        with redirect_stdout(StringIO()):
            self.flow = self.suite.flow(self.suite.register())

    def test_the_module_is_guarded(self):
        self.assertIn("classification.py", rules.GUARDED)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        copy_ = Path(folder.name) / "factory_engine"
        shutil.copytree(rules.CONTROLLER, copy_, ignore=shutil.ignore_patterns("__pycache__"))
        before = rules.guarded_sources(copy_)
        (copy_ / "classification.py").write_text((copy_ / "classification.py").read_text() + "# wider scope\n")
        self.assertNotEqual(rules.guarded_sources(copy_), before)

    def test_a_rule_change_changes_the_hash_and_a_display_change_does_not(self):
        before = self.flow.policy_hash()
        self.flow.cfg["display"] = {"theme": "dark", "width": 100}
        self.assertEqual(self.flow.policy_hash(), before)
        for key, value in (("documentation_directories", ["docs", "guides"]), ("source_extensions", [".kt"]),
                           ("test_directories", ["*/src/test", "*/src/it"])):
            with self.subTest(key=key):
                changed = copy.deepcopy(self.flow.cfg)
                changed["classification"][key] = value
                self.flow.cfg = changed
                self.assertNotEqual(self.flow.policy_hash(), before)


if __name__ == "__main__":
    unittest.main()
