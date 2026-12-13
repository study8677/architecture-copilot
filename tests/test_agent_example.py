"""Contract tests for the offline AI agent safety and budget exercise."""

import importlib.util
import unittest
from pathlib import Path


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "agent"
spec = importlib.util.spec_from_file_location("agent_demo", EXAMPLE / "main.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


class AgentExampleTests(unittest.TestCase):
    def test_original_failures_are_reproducible(self):
        self.assertEqual(
            agent.replay(agent.CASES["repeat-loop"][1], guarded=False),
            agent.RunTrace(6, 6, (), "completed"),
        )
        self.assertEqual(
            agent.replay(agent.CASES["cost-overrun"][1], guarded=False),
            agent.RunTrace(5, 10, (), "completed"),
        )
        self.assertEqual(
            agent.replay(agent.CASES["bad-schema"][1], guarded=False),
            agent.RunTrace(2, 6, ("refund_order",), "completed"),
        )
        self.assertEqual(
            agent.replay(agent.CASES["unapproved-write"][1], guarded=False),
            agent.RunTrace(2, 6, ("delete_account",), "completed"),
        )

    def test_guarded_outcomes(self):
        expected = {
            "normal": agent.RunTrace(3, 4, (), "completed"),
            "repeat-loop": agent.RunTrace(2, 2, (), "stopped-loop"),
            "cost-overrun": agent.RunTrace(4, 8, (), "stopped-budget"),
            "bad-schema": agent.RunTrace(1, 1, (), "rejected-schema"),
            "unapproved-write": agent.RunTrace(1, 1, (), "awaiting-approval"),
            "approved-write": agent.RunTrace(2, 6, ("refund_order",), "completed"),
        }
        self.assertEqual(set(agent.CASES), set(expected))
        for case, (approved, steps) in agent.CASES.items():
            with self.subTest(case=case):
                self.assertEqual(
                    agent.replay(steps, guarded=True, approved=approved),
                    expected[case],
                )

    def test_max_steps_budget_stops_even_low_cost_calls(self):
        steps = tuple(
            ("read_ticket", {"ticket_id": f"T-{i}"}) for i in range(6)
        )
        self.assertEqual(
            agent.replay(steps, guarded=True, max_steps=3, max_cost=100),
            agent.RunTrace(3, 3, (), "stopped-budget"),
        )

    def test_blank_required_argument_is_rejected_before_execution(self):
        steps = (("refund_order", {"order_id": "O-1", "amount": ""}),)
        self.assertEqual(
            agent.replay(
                steps, guarded=True, approved=frozenset({"refund_order"})
            ),
            agent.RunTrace(0, 0, (), "rejected-schema"),
        )

    def test_approval_is_scoped_per_tool_name(self):
        steps = (("delete_account", {"account_id": "A-1"}),)
        self.assertEqual(
            agent.replay(
                steps, guarded=True, approved=frozenset({"refund_order"})
            ),
            agent.RunTrace(0, 0, (), "awaiting-approval"),
        )

    def test_unknown_tool_fails_loudly(self):
        with self.assertRaises(ValueError):
            agent.replay((("drop_database", {}),), guarded=True)

    def test_non_dict_args_fails_loudly(self):
        with self.assertRaises(ValueError):
            agent.replay((("read_ticket", ["T-1"]),), guarded=True)

    def test_zero_amount_refund_is_accepted_when_approved(self):
        steps = (("refund_order", {"order_id": "O-9", "amount": 0}),)
        self.assertEqual(
            agent.replay(
                steps, guarded=True, approved=frozenset({"refund_order"})
            ),
            agent.RunTrace(1, 5, ("refund_order",), "completed"),
        )


if __name__ == "__main__":
    unittest.main()
