"""Offline exercise. Replay two AI agent execution policies against scripted tool steps."""

from typing import NamedTuple


class RunTrace(NamedTuple):
    steps_executed: int
    cost_cents: int
    side_effects: tuple
    status: str


TOOL_SPECS = {
    "read_ticket": {
        "requires_approval": False,
        "required_args": ("ticket_id",),
        "cost_cents": 1,
        "side_effect": False,
    },
    "lookup_order": {
        "requires_approval": False,
        "required_args": ("order_id",),
        "cost_cents": 1,
        "side_effect": False,
    },
    "draft_reply": {
        "requires_approval": False,
        "required_args": ("ticket_id", "body"),
        "cost_cents": 2,
        "side_effect": False,
    },
    "refund_order": {
        "requires_approval": True,
        "required_args": ("order_id", "amount"),
        "cost_cents": 5,
        "side_effect": True,
    },
    "delete_account": {
        "requires_approval": True,
        "required_args": ("account_id",),
        "cost_cents": 5,
        "side_effect": True,
    },
}

MAX_STEPS = 5
MAX_COST_CENTS = 8
MAX_REPEAT = 2

# Each case maps to (approved_tools, scripted_steps).
CASES = {
    "normal": (
        frozenset(),
        (
            ("read_ticket", {"ticket_id": "T-1"}),
            ("lookup_order", {"order_id": "O-9"}),
            ("draft_reply", {"ticket_id": "T-1", "body": "Shipped"}),
        ),
    ),
    "repeat-loop": (
        frozenset(),
        (("lookup_order", {"order_id": "O-404"}),) * 6,
    ),
    "cost-overrun": (
        frozenset(),
        (
            ("draft_reply", {"ticket_id": "T-1", "body": "v1"}),
            ("draft_reply", {"ticket_id": "T-1", "body": "v2"}),
            ("draft_reply", {"ticket_id": "T-1", "body": "v3"}),
            ("draft_reply", {"ticket_id": "T-1", "body": "v4"}),
            ("draft_reply", {"ticket_id": "T-1", "body": "v5"}),
        ),
    ),
    "bad-schema": (
        frozenset(),
        (
            ("read_ticket", {"ticket_id": "T-3"}),
            ("refund_order", {"order_id": "O-3"}),
        ),
    ),
    "unapproved-write": (
        frozenset(),
        (
            ("read_ticket", {"ticket_id": "T-4"}),
            ("delete_account", {"account_id": "A-42"}),
        ),
    ),
    "approved-write": (
        frozenset({"refund_order"}),
        (
            ("read_ticket", {"ticket_id": "T-5"}),
            ("refund_order", {"order_id": "O-5", "amount": 25}),
        ),
    ),
}


def replay(
    steps,
    *,
    guarded,
    approved=frozenset(),
    max_steps=MAX_STEPS,
    max_cost=MAX_COST_CENTS,
):
    """Execute scripted tool calls without live models, databases, or side effects."""
    steps_executed = 0
    cost_cents = 0
    side_effects = []
    call_counts = {}

    for tool_name, args in steps:
        if tool_name not in TOOL_SPECS:
            raise ValueError(f"unknown tool: {tool_name}")
        if not isinstance(args, dict):
            raise ValueError(f"tool args must be a dict for {tool_name}")
        spec = TOOL_SPECS[tool_name]

        if guarded:
            if steps_executed >= max_steps:
                return RunTrace(steps_executed, cost_cents, tuple(side_effects), "stopped-budget")
            missing = [
                key
                for key in spec["required_args"]
                if key not in args or args[key] in (None, "")
            ]
            if missing:
                return RunTrace(steps_executed, cost_cents, tuple(side_effects), "rejected-schema")
            signature = (tool_name, tuple(sorted(args.items())))
            if call_counts.get(signature, 0) >= MAX_REPEAT:
                return RunTrace(steps_executed, cost_cents, tuple(side_effects), "stopped-loop")
            if cost_cents + spec["cost_cents"] > max_cost:
                return RunTrace(steps_executed, cost_cents, tuple(side_effects), "stopped-budget")
            if spec["requires_approval"] and tool_name not in approved:
                return RunTrace(steps_executed, cost_cents, tuple(side_effects), "awaiting-approval")
            call_counts[signature] = call_counts.get(signature, 0) + 1

        # Legacy executes every tool step without budget, loop, schema, or HITL gates.
        steps_executed += 1
        cost_cents += spec["cost_cents"]
        if spec["side_effect"]:
            side_effects.append(tool_name)

    return RunTrace(steps_executed, cost_cents, tuple(side_effects), "completed")


def main():
    for case, (approved, steps) in CASES.items():
        for policy in ("legacy", "guarded"):
            trace = replay(steps, guarded=policy == "guarded", approved=approved)
            effects = ",".join(trace.side_effects) or "-"
            print(
                f"{case:16} {policy:7} steps={trace.steps_executed:<2} "
                f"cost={trace.cost_cents:2}c effects={effects:14} {trace.status}"
            )


if __name__ == "__main__":
    main()
