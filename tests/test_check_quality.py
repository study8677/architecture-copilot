import importlib.util
from pathlib import Path
import unittest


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


if __name__ == "__main__":
    unittest.main()
