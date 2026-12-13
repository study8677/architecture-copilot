"""Offline exercise. Replay two microservice resilience policies on checkout bursts."""

from typing import NamedTuple


class Trace(NamedTuple):
    downstream_calls: int
    reservations: int
    elapsed_ms: int
    outcomes: tuple


# Each request is a tuple of scripted attempts against the Inventory service:
#   "ok"               -> inventory reserved (40 ms)
#   "refused"          -> explicit 503 pre-execution rejection (10 ms, safe to retry)
#   "timeout"          -> no response within hop timeout (500 ms, execution uncertain)
#   "accepted-timeout" -> downstream reserved stock, then response timed out (500 ms)
# Each case maps to (cooldown_after_req_index, requests_tuple).
ATTEMPT_MS = {
    "ok": 40,
    "refused": 10,
    "timeout": 500,
    "accepted-timeout": 500,
}
HOP_BUDGET_MS = 600
BREAKER_THRESHOLD = 2

CASES = {
    "normal": (None, (("ok",), ("ok",))),
    "blip-refused": (None, (("refused", "ok"),)),
    "timeout-dup": (None, (("accepted-timeout", "ok"),)),
    "retry-storm": (
        None,
        (
            ("timeout", "timeout", "timeout"),
            ("timeout", "timeout", "timeout"),
            ("timeout", "timeout", "timeout"),
        ),
    ),
    "recovery": (
        3,
        (
            ("timeout", "timeout"),
            ("timeout", "timeout"),
            ("timeout", "timeout"),
            ("ok",),
            ("ok",),
        ),
    ),
}


def replay(requests, *, guarded, cooldown_at=None, budget_ms=HOP_BUDGET_MS):
    """Simulate Order -> Inventory calls without network, threads, or real state."""
    downstream_calls = 0
    reservations = 0
    elapsed_ms = 0
    outcomes = []
    consecutive_failures = 0
    breaker_open = False
    seen_keys = set()

    for idx, attempts in enumerate(requests):
        if cooldown_at is not None and idx == cooldown_at and breaker_open:
            # Cooldown elapsed: allow a single half-open probe.
            breaker_open = False

        if guarded and breaker_open:
            outcomes.append("circuit-open")
            continue

        idempotency_key = f"order-{idx}"
        req_elapsed = 0
        req_outcome = "failed"
        max_attempts = len(attempts) if not guarded else 3

        for step, event in enumerate(attempts[:max_attempts]):
            if event not in ATTEMPT_MS:
                raise ValueError(f"unexpected downstream event: {event}")
            step_ms = ATTEMPT_MS[event]
            if guarded and step > 0 and req_elapsed + step_ms > budget_ms:
                break

            downstream_calls += 1
            req_elapsed += step_ms
            elapsed_ms += step_ms

            if event == "ok":
                if not guarded or idempotency_key not in seen_keys:
                    reservations += 1
                    seen_keys.add(idempotency_key)
                req_outcome = "ok"
                consecutive_failures = 0
                break

            if event == "accepted-timeout":
                # Downstream applied the mutation before the response timed out.
                if not guarded or idempotency_key not in seen_keys:
                    reservations += 1
                    seen_keys.add(idempotency_key)
                if guarded:
                    req_outcome = "uncertain"
                    consecutive_failures += 1
                    break
                # Legacy ignores ambiguous timeout and retries without idempotency.
                continue

            if event == "timeout":
                if guarded:
                    req_outcome = "uncertain"
                    consecutive_failures += 1
                    break
                continue

            # Explicit pre-execution refusal ("refused") is safe to retry within budget.
            req_outcome = "refused"

        if guarded and req_outcome == "refused":
            consecutive_failures += 1
        if guarded and consecutive_failures >= BREAKER_THRESHOLD:
            breaker_open = True
        outcomes.append(req_outcome)

    return Trace(downstream_calls, reservations, elapsed_ms, tuple(outcomes))


def main():
    for case, (cooldown_at, requests) in CASES.items():
        for policy in ("legacy", "guarded"):
            trace = replay(requests, guarded=policy == "guarded", cooldown_at=cooldown_at)
            print(
                f"{case:14} {policy:7} calls={trace.downstream_calls:<2} "
                f"reserved={trace.reservations:<2} {trace.elapsed_ms:4}ms {trace.outcomes}"
            )


if __name__ == "__main__":
    main()
