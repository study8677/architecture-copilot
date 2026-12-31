"""The worked review and decision record must agree with the offline traces."""

import importlib.util
import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import MappingProxyType

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "ai-gateway"
spec = importlib.util.spec_from_file_location("gateway_demo", EXAMPLE / "main.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)


class GatewayExampleTests(unittest.TestCase):
    def test_policy_must_be_an_explicit_boolean(self):
        for value in (None, 0, 1, "", "false"):
            with self.subTest(guarded=value), self.assertRaisesRegex(ValueError, "guarded"):
                gateway.replay(*gateway.CASES["partial"], guarded=value)

    def test_original_failure_is_reproducible(self):
        partial = gateway.replay(*gateway.CASES["partial"], guarded=False)
        self.assertEqual(partial, (("A", "B"), "Blue Blue sky", "complete"))

    def test_guarded_outcomes(self):
        expected = {
            "normal": (("A",), "Blue sky", "complete"),
            "rejected": (("A", "B"), "Blue sky", "complete"),
            "no-reply": (("A",), "", "unknown"),
            "partial": (("A",), "Blue ", "interrupted"),
            "both-reject": (("A", "B"), "", "unavailable"),
        }
        self.assertEqual(set(gateway.CASES), set(expected))
        for case, streams in gateway.CASES.items():
            with self.subTest(case=case):
                self.assertEqual(gateway.replay(*streams, guarded=True), expected[case])

    def test_visible_output_prevents_switch_even_on_contradictory_rejection(self):
        trace = gateway.replay(("A chunk", "rejected"), gateway.BACKUP, guarded=True)
        self.assertEqual(trace, (("A",), "A chunk", "interrupted"))

    def test_failed_backup_does_not_restart_routing(self):
        trace = gateway.replay(("rejected",), ("timeout",), guarded=True)
        self.assertEqual(trace, (("A", "B"), "", "unknown"))

    def test_backup_timeout_after_visible_output_is_interrupted(self):
        trace = gateway.replay(("rejected",), ("Blue ", "sky", "timeout"), guarded=True)
        self.assertEqual(trace, (("A", "B"), "Blue sky", "interrupted"))

    def test_unknown_event_type_fails_loudly(self):
        with self.assertRaises(ValueError):
            gateway.replay(("typo",), gateway.BACKUP, guarded=True)

    def test_invalid_streams_fail_on_attempt(self):
        for stream in ((), "done", b"done", None, (1, "done"), (None,),
                       {"done": False}, MappingProxyType({"done": False})):
            with self.subTest(primary=stream), self.assertRaises(ValueError):
                gateway.replay(stream, gateway.BACKUP, guarded=True)
            with self.subTest(backup=stream), self.assertRaises(ValueError):
                gateway.replay(("rejected",), stream, guarded=True)
        self.assertEqual(gateway.replay(("done",), (), guarded=True).attempts, ("A",))

    def test_one_shot_streams_and_visible_whitespace(self):
        trace = gateway.replay(iter(["", "rejected"]), iter(gateway.BACKUP), guarded=True)
        self.assertEqual(trace, (("A", "B"), "Blue sky", "complete"))
        self.assertEqual(gateway.replay((" ", "timeout"), gateway.BACKUP, guarded=True),
                         (("A",), " ", "interrupted"))

    def test_main_prints_both_policies_for_each_case(self):
        output = io.StringIO()
        with redirect_stdout(output):
            gateway.main()
        rows = [line.split()[:2] for line in output.getvalue().splitlines()]
        self.assertEqual(rows, [
            [case, policy] for case in gateway.CASES for policy in ("legacy", "guarded")
        ])


if __name__ == "__main__":
    unittest.main()
