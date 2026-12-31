"""Offline exercise. Replay two microservice resilience policies on checkout bursts."""

from collections.abc import Iterable, Mapping
from typing import NamedTuple


class Request(NamedTuple):
    """Use the same key to replay a client retry across requests."""

    key: str
    attempts: Iterable[str]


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
    if not isinstance(guarded, bool):
        raise ValueError("guarded must be a boolean")  # noqa: TRY004
    if (
        isinstance(budget_ms, bool)
        or not isinstance(budget_ms, (int, float))
        or not 0 < budget_ms < float("inf")
    ):
        raise ValueError("budget_ms must be finite and positive")
    if cooldown_at is not None and (
        isinstance(cooldown_at, bool) or not isinstance(cooldown_at, int) or cooldown_at < 0
    ):
        raise ValueError("cooldown_at must be a non-negative request index")
    if not isinstance(requests, Iterable) or isinstance(requests, (str, bytes, Mapping)):
        raise ValueError("expected a sequence of requests")  # noqa: TRY004
    downstream_calls = 0
    reservations = 0
    elapsed_ms = 0
    outcomes = []
    consecutive_failures = 0
    seen_keys = set()

    for idx, request in enumerate(requests):
        # Anonymous requests use integer keys, disjoint from explicit string keys.
        if isinstance(request, Request):
            idempotency_key, attempts = request
            if not isinstance(idempotency_key, str) or not idempotency_key.strip():
                raise ValueError("invalid idempotency key")
        else:
            idempotency_key, attempts = idx, request
        if not isinstance(attempts, Iterable) or isinstance(attempts, (str, bytes, Mapping)):
            raise ValueError("expected a sequence of downstream attempts")  # noqa: TRY004
        attempts = tuple(attempts)
        if not attempts:
            raise ValueError("empty downstream attempt script")
        for event in attempts:
            if not isinstance(event, str) or event not in ATTEMPT_MS:
                raise ValueError(f"unexpected downstream event: {event}")

        breaker_open = guarded and consecutive_failures >= BREAKER_THRESHOLD
        if breaker_open and idx != cooldown_at:
            outcomes.append("circuit-open")
            continue

        # Only a successful single probe can reset the failure count.
        if guarded:
            attempts = attempts[:1] if breaker_open else attempts[:3]
        req_elapsed = 0
        req_outcome = "failed"
        for event in attempts:
            step_ms = ATTEMPT_MS[event]
            if guarded and req_elapsed + step_ms > budget_ms:
                break

            downstream_calls += 1
            req_elapsed += step_ms
            elapsed_ms += step_ms

            if event in ("ok", "accepted-timeout") and (
                not guarded or idempotency_key not in seen_keys
            ):
                reservations += 1
                seen_keys.add(idempotency_key)

            if event == "ok":
                req_outcome = "ok"
                consecutive_failures = 0
                break

            if event in ("accepted-timeout", "timeout"):
                if guarded:
                    req_outcome = "uncertain"
                    consecutive_failures += 1
                    break
                continue

            # Explicit pre-execution refusal ("refused") is safe to retry within budget.
            req_outcome = "refused"

        if guarded and req_outcome == "refused":
            consecutive_failures += 1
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
