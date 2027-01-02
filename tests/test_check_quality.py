import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check_quality.py"
SPEC = importlib.util.spec_from_file_location("check_quality", SCRIPT_PATH)
assert SPEC and SPEC.loader
CHECK_QUALITY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK_QUALITY)


class CheckQualityFixtureTests(unittest.TestCase):
    def test_case_without_fixture_is_valid(self) -> None:
        self.assertEqual(CHECK_QUALITY.validate_case_fixture({}, "eval case #1"), [])

    def test_valid_fixture_passes(self) -> None:
        case = {
            "fixture": {
                "id": "demo-repo",
                "cwd": ".",
                "mode": "read-only",
                "requirements": ["Keep working tree clean."],
            }
        }
        self.assertEqual(CHECK_QUALITY.validate_case_fixture(case, "eval case #2"), [])

    def test_non_object_fixture_reports_case_and_field(self) -> None:
        errors = CHECK_QUALITY.validate_case_fixture({"fixture": "bad"}, "eval case #3")
        self.assertEqual(errors, ["eval case #3 fixture must be an object"])

    def test_missing_and_blank_fixture_fields_report_diagnostics(self) -> None:
        case = {
            "fixture": {
                "id": "   ",
                "mode": "read-only",
                "requirements": ["ok"],
            }
        }
        errors = CHECK_QUALITY.validate_case_fixture(case, "eval case #4")
        self.assertEqual(
            errors,
            [
                "eval case #4 fixture.id must be a non-empty string",
                "eval case #4 fixture.cwd must be a non-empty string",
            ],
        )

    def test_malformed_requirements_report_diagnostics(self) -> None:
        for bad in ([], ["   "], [123], "not-a-list"):
            with self.subTest(requirements=bad):
                case = {
                    "fixture": {
                        "id": "demo",
                        "cwd": ".",
                        "mode": "disposable-write",
                        "requirements": bad,
                    }
                }
                errors = CHECK_QUALITY.validate_case_fixture(case, "eval case #5")
                self.assertEqual(
                    errors,
                    [
                        "eval case #5 fixture.requirements must be a non-empty list of non-blank strings"
                    ],
                )


class QualityGateTests(unittest.TestCase):
    def setUp(self):
        # Mirror only the gate inputs. Never mutate the actual checkout.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        source = SCRIPT_PATH.parents[1]
        for pattern in ("*.md", ".cursor/rules/*.mdc", ".github/workflows/*.yml",
                        "evals/*", "skills/architecture-copilot/**/*"):
            for path in source.glob(pattern):
                if path.is_file() and path.suffix in {".md", ".mdc", ".yml", ".yaml", ".py", ".json"}:
                    copy = self.root / path.relative_to(source)
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    copy.write_bytes(path.read_bytes())
        self.skill = self.root / "skills/architecture-copilot/SKILL.md"
        self.case_file = self.root / "evals/cases.json"
        self.cases = json.loads(self.case_file.read_text(encoding="utf-8"))

    def errors(self):
        errors, _ = CHECK_QUALITY.run_checks(self.root)
        return "\n".join(errors)

    def check_cases(self, cases, *messages):
        self.case_file.write_text(json.dumps(cases), encoding="utf-8")
        errors = self.errors()
        for message in messages:
            self.assertIn(message, errors)

    def test_main_can_recover_from_failed_run(self):
        doc = self.root / "INSTALL.md"
        doc.write_bytes(b"\xff")
        stderr, stdout = io.StringIO(), io.StringIO()
        with redirect_stderr(stderr), redirect_stdout(stdout):
            self.assertEqual(CHECK_QUALITY.main(self.root), 1)
            self.assertIn("INSTALL.md", stderr.getvalue())
            self.assertEqual(stdout.getvalue(), "")
            doc.write_text("valid", encoding="utf-8")
            self.assertEqual(CHECK_QUALITY.main(self.root), 0)
        self.assertIn("quality checks passed", stdout.getvalue())
        self.assertIn(f"{len(self.cases)} behavior eval cases", stdout.getvalue())

    def test_missing_and_unreadable_files(self):
        (self.skill.parent / "agents/openai.yaml").unlink()
        (self.root / "AGENTS.md").write_text("unrelated", encoding="utf-8")
        (self.skill.parent / "references/repository-review.md").write_text("", encoding="utf-8")
        (self.root / "evals/rubric.md").write_text("", encoding="utf-8")
        errors = self.errors()
        for msg in ("missing required file", "missing display_name", "must mention $architecture",
                    "shared capability anchor", "implementation boundary", "workflow anchor", "rubric anchor"):
            self.assertIn(msg, errors)
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            self.assertIn("denied", self.errors())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires named pipes")
    def test_required_file_must_be_regular_before_reading(self):
        doc = self.root / "INSTALL.md"
        doc.unlink()
        os.mkfifo(doc)
        # Never open the pipe, even if the check regresses.
        read_text = Path.read_text

        def read_regular(path, *args, **kwargs):
            self.assertNotEqual(path, doc)
            return read_text(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", read_regular):
            self.assertIn("INSTALL.md", self.errors())

    def test_required_file_cannot_resolve_outside_checkout(self):
        with tempfile.TemporaryDirectory() as other:
            external = Path(other) / "document.md"
            external.write_text("external", encoding="utf-8")
            doc = self.root / "INSTALL.md"
            doc.unlink()
            try:
                doc.symlink_to(external)
            except OSError:
                self.skipTest("symlinks unavailable")
            self.assertIn("INSTALL.md", self.errors())

    def test_frontmatter_delimiters_and_nonempty_description(self):
        body = self.skill.read_text(encoding="utf-8").split("\n---\n", 1)[1]
        start = "---\nname: architecture-copilot\ndescription: "
        for front, diagnostic in (
            ("", "must start"),
            ("---\n", "not closed"),
            ("---\ndescription\n  text\n---\n", "only name and description"),
            ("---\nname: wrong\ndescription: ok\n---\n", "name must be"),
            ("---\nname:architecture-copilot\ndescription:ok\n---\n", "only name and description"),
            (start + "a --- b\nextra: x\n---\n", "only name and description"),
            (start + "x\ndescription: x\n---\n", "only name and description"),
            (start + "   \n---\n", "description must"),
            (start + "''\n---\n", "description must"),
            (start + ">-\n  \n---\n", "description must"),
        ):
            with self.subTest(front=front):
                self.skill.write_text(front if diagnostic == "not closed" else front + body, encoding="utf-8")
                self.assertIn(diagnostic, self.errors())
        self.skill.write_bytes((start + "a --- b\n---\n" + body).replace("\n", "\r\n").encode())
        self.assertEqual(self.errors(), "")

    def test_frontmatter_empty_description_with_comments(self):
        for value in (">- # comment", "|2+ # comment", ">-2", "|\n  ", "# comment",
                      "\n  # only a comment", "'' # comment", '"  " # comment',
                      "\n  '' # comment", "\n  >- # comment", '"\n  "',
                      "null", "~ # absent", "NULL", "[]", "{}"):
            with self.subTest(value=value):
                errors = []
                CHECK_QUALITY._check_frontmatter(
                    f"---\nname: architecture-copilot\ndescription: {value}\n---\n", errors
                )
                self.assertEqual(errors, ["SKILL.md description must be non-empty"])

    def test_frontmatter_description_preserves_scalar_content(self):
        for value in (">- # comment\n  text", "|2- # comment\n  # literal text",
                      "\n  # comment\n  text", '"# quoted text" # comment',
                      '"null"', "|\n  ~"):
            with self.subTest(value=value):
                errors = []
                CHECK_QUALITY._check_frontmatter(
                    f"---\nname: architecture-copilot\ndescription: {value}\n---\n", errors
                )
                self.assertEqual(errors, [])

    def test_catalog_and_stale_docs(self):
        self.skill.write_text(
            "| demo | demo | x | missing |\n" * 2 + "| bad | bad | x | ? |\n| short |",
            encoding="utf-8",
        )
        (self.root / "README.md").write_text("26 章 25 templates", encoding="utf-8")
        errors = self.errors()
        for msg in ("duplicate catalog slug", "invalid reference pack", "at least 30",
                    "not present in missing.md", "must route repository audits",
                    "fixed Chinese tutorial", "fixed English template"):
            self.assertIn(msg, errors)

    def test_json_syntax_and_duplicate_keys(self):
        for raw in ("[", '[{"fixture":{"id":"a","id":"b"}}]', "[NaN]"):
            with self.subTest(raw=raw[:50]):
                self.case_file.write_text(raw, encoding="utf-8")
                self.assertIn("invalid JSON", self.errors())
        self.check_cases({}, "top-level list", "at least 10", "missing category prefix")
        self.check_cases([None], "must be an object")

    def test_deep_arrays_are_rejected_even_when_the_decoder_accepts_them(self):
        raw = "[" * 10000 + "]" * 10000
        self.case_file.write_text(raw, encoding="utf-8")
        self.assertRegex(self.errors(), r"invalid JSON|eval case #1 must be an object")
        with mock.patch.object(json, "loads", side_effect=RecursionError):
            self.assertIn("invalid JSON", self.errors())

    def test_case_diagnostics_accumulate_even_with_missing_fields(self):
        bad = {"id": "BAD", "prompt": " ", "category": " ", "fixtrue": {},
               "expected": ["a", " a "], "fixture": {"mode": "prod", "extra": True}}
        self.check_cases([bad, dict(self.cases[0], forbidden=["x", "x"]), self.cases[0]],
                         "missing fields", "invalid id", "prompt must", "category must", "fixtrue",
                         "duplicate expected", "duplicate forbidden", "duplicate eval case id",
                         "fixture.mode", "extra", "fixture.requirements")
        self.check_cases([dict(self.cases[0], expected=[{}], forbidden=[])],
                         "expected must", "forbidden must")

    def test_missing_fields_and_unresolvable_directory(self):
        self.check_cases([{"fixture": None}], "missing fields", "fixture must be an object")
        case = {"fixture": {"id": "demo", "mode": "read-only", "requirements": ["ok"], "cwd": "."}}
        with mock.patch.object(Path, "resolve", side_effect=OSError):
            errors = CHECK_QUALITY.validate_case_fixture(case, "case", root=self.root)
        self.assertIn("fixture.cwd", errors[0])

    def test_rubric_required_cases(self):
        for case_id in ("repository-audit-inspect-first", "evolution-signal-driven",
                        "direct-notification-minimal"):
            with self.subTest(case_id=case_id):
                renamed = [dict(c, id="renamed") if c["id"] == case_id else c for c in self.cases]
                self.check_cases(renamed, case_id)

    def test_rubric_non_trigger_coverage_and_fixture_modes(self):
        remaining = [c for c in self.cases if not c["category"].startswith("non-trigger.")]
        remaining.extend([c for c in self.cases if c["category"].startswith("non-trigger.")][:2])
        self.check_cases(remaining, "at least 3 non-trigger")
        for case_id in ("repository-audit-inspect-first", "nontrigger-nextjs-config-fix"):
            with self.subTest(case=case_id):
                case = next(c for c in self.cases if c["id"] == case_id)
                missing = case.copy()
                fixture = missing.pop("fixture")
                wrong_mode = "read-only" if fixture["mode"] == "disposable-write" else "disposable-write"
                other = [c for c in self.cases if c is not case]
                for replacement in (missing, dict(case, fixture=dict(fixture, mode=wrong_mode, cwd="."))):
                    self.check_cases([*other, replacement], case["id"], fixture["mode"])

    def test_fixture_ids_and_requirements(self):
        fixture = next(c["fixture"] for c in self.cases if "fixture" in c)
        self.check_cases([*self.cases, dict(self.cases[0], id="other", fixture=fixture)],
                         "duplicate fixture id")
        self.check_cases([dict(self.cases[0], fixture=dict(fixture, id="BAD!", requirements=["r", "r"]))],
                         "fixture.id", "duplicate fixture.requirements")

    def test_invalid_fixture_ids_are_not_duplicates(self):
        for fixture_id in ("", "  ", "BAD!", None, []):
            with self.subTest(fixture_id=fixture_id):
                fixture = {"id": fixture_id, "cwd": ".", "mode": "read-only", "requirements": ["ok"]}
                cases = [dict(case, fixture=fixture) for case in self.cases[:2]]
                errors = []
                CHECK_QUALITY._validate_cases(json.dumps(cases), self.root, errors)
                self.assertEqual(sum("fixture.id" in error for error in errors), 2)
                self.assertFalse(any("duplicate fixture id" in error for error in errors), errors)

    def test_fixture_cwd_rejects_invalid_paths_in_all_modes(self):
        invalid = (
            "", " /etc", " C:/tmp", " ..", "my dir ", "\u00a0/tmp", "dir\u3000",
            "foo\nbar", "foo\rbar", "foo\tbar", "foo\0bar", "foo\x1bbar",
            "foo\x7fbar", "foo\x85bar", "foo\u2028bar", "foo\u2029bar",
            r"skills\architecture-copilot", r"skills/architecture-copilot\scripts",
            "/tmp", "..", "sub/../dir", "sub/.. /dir", "C:/tmp", "C:tmp",
            "./C:tmp", "sub/C:/tmp", r"\\server\share", "//server/share",
            "foo./bar", "foo /bar", "nested/aux.txt", "com1/log", "prn", "LPT²",
            "foo?bar", "foo*bar", 'foo"bar', "<tmp>", "x|y", "bad\udcff",
        )
        for mode in ("read-only", "disposable-write"):
            for root in (None, self.root):
                for cwd in invalid:
                    with self.subTest(mode=mode, root=root, cwd=cwd):
                        self.assertFalse(CHECK_QUALITY._valid_cwd(cwd, root, mode))

    def test_fixture_cwd_accepts_relative_directories_in_all_modes(self):
        (self.root / "my dir" / "子目录").mkdir(parents=True)
        for mode in ("read-only", "disposable-write"):
            for root in (None, self.root):
                for cwd in (".", "skills/architecture-copilot", "my dir", "./my dir/子目录"):
                    with self.subTest(mode=mode, root=root, cwd=cwd):
                        self.assertTrue(CHECK_QUALITY._valid_cwd(cwd, root, mode))

    def test_disposable_directory_may_be_missing_but_cannot_be_a_file(self):
        for cwd in ("README.md", "README.md/subdir"):
            with self.subTest(cwd=cwd):
                self.assertFalse(CHECK_QUALITY._valid_cwd(cwd, self.root, "disposable-write"))
        self.assertTrue(CHECK_QUALITY._valid_cwd("new/project", self.root, "disposable-write"))

    def test_fixture_paths_are_portable_and_contained(self):
        fixture = {"id": "demo", "mode": "read-only", "requirements": ["ok"]}
        for cwd in ("..", "sub/../../dir", r"sub\..\dir", "/tmp", "C:/tmp", r"\tmp", "x\0y",
                    "C:relative", "nonexistent", "README.md"):
            with self.subTest(cwd=cwd):
                self.check_cases([dict(self.cases[0], fixture=dict(fixture, cwd=cwd))], "fixture.cwd")
        link = self.root / "outside"
        try:
            link.symlink_to(self.root.parent, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        for mode in ("read-only", "disposable-write"):
            with self.subTest(mode=mode):
                self.assertFalse(CHECK_QUALITY._valid_cwd("outside", self.root, mode))
                self.assertFalse(CHECK_QUALITY._valid_cwd("outside/missing", self.root, mode))


class NestedTestCheckTests(unittest.TestCase):
    def test_accepts_direct_testcase_methods_and_nested_helpers(self) -> None:
        source = (
            "import unittest\n\n"
            "def module_helper():\n"
            "    def inner_helper():\n"
            "        return 1\n"
            "    return inner_helper()\n\n"
            "class SampleTests(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        def build():\n"
            "            return 2\n"
            "        self.assertEqual(build(), 2)\n"
        )
        self.assertEqual(CHECK_QUALITY.find_nested_test_defs("tests/sample.py", source), [])

    def test_reports_test_nested_inside_module_helper_after_return(self) -> None:
        source = (
            "def module_helper():\n"
            "    return 1\n\n"
            "    def test_skipped():\n"
            "        assert True\n"
        )
        errors = CHECK_QUALITY.find_nested_test_defs("tests/test_repo_inventory.py", source)
        self.assertEqual(
            errors,
            ["nested test definition test_skipped in tests/test_repo_inventory.py:4"],
        )

    def test_reports_test_nested_inside_method_without_executing_source(self) -> None:
        source = (
            "import unittest\n\n"
            "raise RuntimeError('must not execute')\n\n"
            "class SampleTests(unittest.TestCase):\n"
            "    def test_outer(self):\n"
            "        def test_inner():\n"
            "            pass\n"
        )
        errors = CHECK_QUALITY.find_nested_test_defs("tests/sample.py", source)
        self.assertEqual(
            errors,
            ["nested test definition test_inner in tests/sample.py:7"],
        )


class DuplicateTestCheckTests(unittest.TestCase):
    def test_reports_two_methods_with_the_same_name_in_one_class(self) -> None:
        source = (
            "import unittest\n\n"
            "class SampleTests(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        pass\n\n"
            "    def test_ok(self):\n"
            "        pass\n"
        )
        errors = CHECK_QUALITY.find_duplicate_test_defs("tests/sample.py", source)
        self.assertEqual(
            errors,
            ["duplicate test definition SampleTests.test_ok in tests/sample.py:4 and tests/sample.py:7"],
        )

    def test_keeps_the_same_name_in_two_classes_and_repeated_helpers(self) -> None:
        source = (
            "import unittest\n\n"
            "class FirstTests(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        pass\n\n"
            "    def build(self):\n"
            "        return 1\n\n"
            "    def build(self):\n"
            "        return 2\n\n"
            "class SecondTests(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        pass\n"
        )
        self.assertEqual(CHECK_QUALITY.find_duplicate_test_defs("tests/sample.py", source), [])

    def test_reports_a_syntax_error_once_without_executing_source(self) -> None:
        source = "raise RuntimeError('must not execute')\n\ndef broken(:\n"
        errors = CHECK_QUALITY.find_duplicate_test_defs("tests/sample.py", source)
        self.assertEqual(len(errors), 1)
        self.assertIn("cannot parse Python test file", errors[0])


if __name__ == "__main__":
    unittest.main()
