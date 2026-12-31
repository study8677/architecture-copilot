"""Contract tests for the offline microservice resilience exercise."""

import importlib.util
import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "microservice"
spec = importlib.util.spec_from_file_location("microservice_demo", EXAMPLE / "main.py")
microservice = importlib.util.module_from_spec(spec)
spec.loader.exec_module(microservice)


class MicroserviceExampleTests(unittest.TestCase):
    def test_policy_must_be_an_explicit_boolean(self):
        for value in (None, 0, 1, "", "false"):
            with self.subTest(guarded=value), self.assertRaisesRegex(ValueError, "guarded"):
                microservice.replay(microservice.CASES["timeout-dup"][1], guarded=value)

    def test_original_failures_are_reproducible(self):
        dup = microservice.replay(microservice.CASES["timeout-dup"][1], guarded=False)
        self.assertEqual(dup, microservice.Trace(2, 2, 540, ("ok",)))

        storm = microservice.replay(microservice.CASES["retry-storm"][1], guarded=False)
        self.assertEqual(
            storm,
            microservice.Trace(9, 0, 4500, ("failed", "failed", "failed")),
        )

    def test_guarded_outcomes(self):
        expected = {
            "normal": microservice.Trace(2, 2, 80, ("ok", "ok")),
            "blip-refused": microservice.Trace(2, 1, 50, ("ok",)),
            "timeout-dup": microservice.Trace(1, 1, 500, ("uncertain",)),
            "retry-storm": microservice.Trace(
                2, 0, 1000, ("uncertain", "uncertain", "circuit-open")
            ),
            "recovery": microservice.Trace(
                4, 2, 1080, ("uncertain", "uncertain", "circuit-open", "ok", "ok")
            ),
        }
        self.assertEqual(set(microservice.CASES), set(expected))
        for case, (cooldown_at, requests) in microservice.CASES.items():
            with self.subTest(case=case):
                self.assertEqual(
                    microservice.replay(
                        requests, guarded=True, cooldown_at=cooldown_at
                    ),
                    expected[case],
                )

    def test_hop_budget_stops_retry_when_budget_exhausted(self):
        trace = microservice.replay((("refused", "ok"),), guarded=True, budget_ms=20)
        self.assertEqual(trace, microservice.Trace(1, 0, 10, ("refused",)))

    def test_hop_budget_boundary_and_per_request_reset(self):
        requests = (("refused", "ok"), ("refused", "ok"))

        # Just below the 50 ms combined cost (10 ms refused + 40 ms ok), neither request retries.
        below = microservice.replay(requests, guarded=True, budget_ms=49)
        self.assertEqual(below, microservice.Trace(2, 0, 20, ("refused", "refused")))

        # At exact equality (50 ms), the retry is permitted and the second request gets a fresh budget.
        exact = microservice.replay(requests, guarded=True, budget_ms=50)
        self.assertEqual(exact, microservice.Trace(4, 2, 100, ("ok", "ok")))

    def test_persistent_refusals_trip_circuit_breaker(self):
        trace = microservice.replay(
            (("refused", "refused", "refused"), ("refused", "refused", "refused"), ("ok",)),
            guarded=True,
        )
        self.assertEqual(
            trace,
            microservice.Trace(6, 0, 60, ("refused", "refused", "circuit-open")),
        )

    def test_cooldown_probe_recovers_only_when_probe_succeeds(self):
        trace = microservice.replay(
            (("timeout",), ("timeout",), ("ok",), ("ok",)),
            guarded=True,
            cooldown_at=2,
        )
        self.assertEqual(trace, microservice.Trace(4, 2, 1080, ("uncertain", "uncertain", "ok", "ok")))

    def test_failed_cooldown_probe_reopens_circuit(self):
        trace = microservice.replay(
            (("timeout",), ("timeout",), ("timeout",), ("ok",)),
            guarded=True,
            cooldown_at=2,
        )
        self.assertEqual(
            trace,
            microservice.Trace(
                3, 0, 1500, ("uncertain", "uncertain", "uncertain", "circuit-open")
            ),
        )

    def test_refused_half_open_probe_cannot_retry(self):
        trace = microservice.replay(
            (("timeout",), ("timeout",), ("refused", "ok"), ("ok",)),
            guarded=True,
            cooldown_at=2,
        )
        self.assertEqual(
            trace,
            microservice.Trace(3, 0, 1010, ("uncertain", "uncertain", "refused", "circuit-open")),
        )
        # The cooldown index alone must not limit a healthy circuit.
        trace = microservice.replay([("refused", "ok")], guarded=True, cooldown_at=0)
        self.assertEqual(trace, microservice.Trace(2, 1, 50, ("ok",)))

    def test_unknown_downstream_event_fails_loudly(self):
        with self.assertRaises(ValueError):
            microservice.replay((("typo",),), guarded=True)

    def test_client_retry_with_same_key_reserves_once(self):
        requests = [microservice.Request("one", ("accepted-timeout",)),
                    microservice.Request("one", ("ok",)), ("ok",)]
        self.assertEqual(microservice.replay(requests, guarded=True),
                         microservice.Trace(3, 2, 580, ("uncertain", "ok", "ok")))
        self.assertEqual(microservice.replay(requests, guarded=False).reservations, 3)
        for key in (" ", None):
            with self.subTest(key=key), self.assertRaises(ValueError):
                microservice.replay([microservice.Request(key, ("ok",))], guarded=True)

    def test_budget_and_cooldown_inputs(self):
        for value in (0, -1, True, float("nan"), float("inf"), None):
            with self.subTest(budget=value), self.assertRaises(ValueError):
                microservice.replay([], guarded=True, budget_ms=value)
        for value in (-1, True, 1.5, float("nan")):
            with self.subTest(cooldown=value), self.assertRaises(ValueError):
                microservice.replay([], guarded=True, cooldown_at=value)
        self.assertEqual(microservice.replay([("ok",)], guarded=True, cooldown_at=10).reservations, 1)

    def test_first_attempt_must_fit_budget(self):
        self.assertEqual(microservice.replay([("ok",)], guarded=True, budget_ms=39),
                         microservice.Trace(0, 0, 0, ("failed",)))
        self.assertEqual(microservice.replay([("ok",)], guarded=True, budget_ms=40).reservations, 1)

    def test_mappings_are_neither_requests_nor_attempts(self):
        for requests in ({("ok",): False}, [{"ok": False}], [microservice.Request("one", {"ok": False})]):
            with self.subTest(requests=requests), self.assertRaises(ValueError):
                microservice.replay(requests, guarded=True)

    def test_request_iterators_and_invalid_scripts(self):
        requests = (microservice.Request(key, (event for event in ["ok"])) for key in ("one", "one"))
        self.assertEqual(microservice.replay(requests, guarded=True),
                         microservice.Trace(2, 1, 80, ("ok", "ok")))
        self.assertEqual(microservice.replay(iter([iter(["refused", "ok"])]), guarded=True),
                         microservice.Trace(2, 1, 50, ("ok",)))
        for requests in (None, "ok", b"ok"):
            with self.subTest(requests=requests), self.assertRaises(ValueError):
                microservice.replay(requests, guarded=True)
        for attempts in ((), "ok", b"ok", None, ([],), ("refused",) * 3 + ("typo",)):
            with self.subTest(attempts=attempts), self.assertRaises(ValueError):
                microservice.replay([attempts], guarded=True)

    def test_main_prints_both_policies_for_each_case(self):
        output = io.StringIO()
        with redirect_stdout(output):
            microservice.main()
        rows = [line.split()[:2] for line in output.getvalue().splitlines()]
        self.assertEqual(rows, [
            [case, policy] for case in microservice.CASES for policy in ("legacy", "guarded")
        ])


if __name__ == "__main__":
    unittest.main()
