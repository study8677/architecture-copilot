import importlib.util
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "check_quality.py"
SPEC = importlib.util.spec_from_file_location("check_quality", SCRIPT_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("could not load check_quality.py")
check_quality = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = check_quality
with redirect_stdout(io.StringIO()):
    SPEC.loader.exec_module(check_quality)


class CheckQualityFixtureTests(unittest.TestCase):
    def test_current_eval_fixtures_are_valid(self):
        cases = json.loads((ROOT / "evals" / "cases.json").read_text(encoding="utf-8"))
        fixtures = [
            (f"eval case #{index + 1}", case["fixture"])
            for index, case in enumerate(cases)
            if "fixture" in case
        ]
        self.assertGreaterEqual(len(fixtures), 2)
        for label, fixture in fixtures:
            with self.subTest(label=label):
                self.assertEqual(check_quality.validate_fixture(label, fixture), [])

    def test_rejects_missing_field_blank_value_and_malformed_requirements(self):
        missing_mode = json.loads(
            json.dumps(
                {
                    "id": "demo-fixture",
                    "cwd": ".",
                    "requirements": ["Keep repo clean."],
                }
            )
        )
        errors = check_quality.validate_fixture("eval case #99", missing_mode)
        self.assertTrue(any("eval case #99" in err and "mode" in err for err in errors))

        blank_cwd = json.loads(
            json.dumps(
                {
                    "id": "demo-fixture",
                    "cwd": "   ",
                    "mode": "read-only",
                    "requirements": ["Keep repo clean."],
                }
            )
        )
        errors = check_quality.validate_fixture("eval case #100", blank_cwd)
        self.assertTrue(any("eval case #100" in err and "cwd" in err for err in errors))

        for bad_requirements in ([], "not-a-list", ["valid", "   "], [123]):
            with self.subTest(bad_requirements=bad_requirements):
                malformed = json.loads(
                    json.dumps(
                        {
                            "id": "demo-fixture",
                            "cwd": ".",
                            "mode": "read-only",
                            "requirements": bad_requirements,
                        }
                    )
                )
                errors = check_quality.validate_fixture("eval case #101", malformed)
                self.assertTrue(
                    any("eval case #101" in err and "requirements" in err for err in errors)
                )


if __name__ == "__main__":
    unittest.main()
