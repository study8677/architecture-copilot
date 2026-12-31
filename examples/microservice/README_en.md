# Why did a 5-second slowdown turn into a 100% outage?

[简体中文](README.md) · [Upgrade signals reference](../../skills/architecture-copilot/references/signals.md) · [Decision record](adr-001.en.md)

The Inventory service stalls under lock contention, and the Order service blindly retries every failure three times without a hop budget, idempotency key, or circuit breaker. Three incoming checkouts amplify into nine downstream calls over 4500 ms—and when a reservation succeeds right before the response times out, the retry deducts stock twice for one order.

This worked review replays both resilience policies against identical scripted bursts. Everything runs locally in Python with no containers, network, or databases. For a blind review, share just [main.py](main.py) and the prompt below.

## 1. Run from the repository root

```sh
python3 skills/architecture-copilot/scripts/repo_inventory.py examples/microservice
python3 examples/microservice/main.py
python3 -m unittest discover -s tests -p 'test_microservice_example.py' -v
```

The inventory identifies `main.py` as an entry point. The replay prints the scenario, policy, downstream call count, reservation count, elapsed milliseconds, and per-request outcomes. The last command runs [the regression tests](../../tests/test_microservice_example.py). Compare these six lines.

```text
timeout-dup    legacy  calls=2  reserved=2   540ms ('ok',)
timeout-dup    guarded calls=1  reserved=1   500ms ('uncertain',)
retry-storm    legacy  calls=9  reserved=0  4500ms ('failed', 'failed', 'failed')
retry-storm    guarded calls=2  reserved=0  1000ms ('uncertain', 'uncertain', 'circuit-open')
recovery       legacy  calls=8  reserved=2  3080ms ('failed', 'failed', 'failed', 'ok', 'ok')
recovery       guarded calls=4  reserved=2  1080ms ('uncertain', 'uncertain', 'circuit-open', 'ok', 'ok')
```

Each attempt sequence represents a separate order by default. To simulate a client retry, pass `Request("A", ("accepted-timeout",))` and `Request("A", ("ok",))` in one replay. The guarded policy reserves stock once across both calls.

## 2. Ask Architecture Copilot

> Review examples/microservice/main.py in read-only mode. Why does the legacy policy reserve stock twice in timeout-dup? How much load amplification occurs in retry-storm, and where does the circuit breaker intervene? Trace call counts, reservation counts, and latency along both policies. Cite line numbers, rank three improvements, and propose a reversible architecture decision. Identify unknowns about production deployments.

For a new design, start by asking whether an inventory timeout proves that the stock was never reserved. Then ask whether the business would rather risk double-deduction or mark ambiguous timeouts as pending reconciliation. Both answers define the retry and idempotency boundaries.

## 3. Check the review against the code

**Scope**　A single Python process runs the replay. `legacy` is the baseline and `guarded` is the proposed policy. Both live in [main.py](main.py). Real connection pools, thread scheduling, and database locks are out of scope.

```text
main -> CASES -> replay -> [breaker check] -> attempt loop (budget + idempotency) -> Trace
```

| Confidence | Evidence | Consequence |
|---|---|---|
| Observed | In `replay`, the legacy policy retries after `accepted-timeout` and skips the `seen_keys` check | `timeout-dup` creates 2 reservations for 1 checkout request |
| Observed | The legacy loop in `replay` retries on timeout. The guarded loop checks `budget_ms` before each attempt and stops with `uncertain` on timeout | `retry-storm` drops from 9 calls / 4500 ms to 2 calls / 1000 ms |
| Observed | In `replay`, consecutive failures at `BREAKER_THRESHOLD` open the breaker and `cooldown_at` allows a probe | Request 3 in `recovery` fails fast (`circuit-open`), then traffic resumes cleanly |
| Inferred | If API gateways or client SDKs also retry timeouts, effective amplification multiplies across layers | Audit client, gateway, and service-to-service timeout/retry configs together |
| Unknown | The replay models no pool limits, real P99 latency histograms, or reconciliation lag | Optimal production breaker thresholds and cooldown windows remain unknown |

### Three changes in priority order

| Priority | Change and cost | Minimum check | Rollback |
|---|---|---|---|
| 1 | Attach a per-request idempotency key to writes and stop retrying ambiguous timeouts; some orders enter `uncertain` pending reconciliation | `timeout-dup` yields `reserved == 1` and `'uncertain'` | Keep auto-retry off and leave ambiguous timeouts in `uncertain` for reconciliation |
| 2 | Enforce a per-request hop budget and consecutive-failure circuit breaker; sheds traffic during outages | `retry-storm` makes only 2 downstream calls and returns `circuit-open` on request 3 | Raise thresholds or bypass breaker tripping while keeping the hop budget cap |
| 3 | Log attempt latencies, breaker transitions, and idempotency keys for reconciliation; adds telemetry overhead | Verify `uncertain` orders reconcile cleanly against inventory ledger entries in staging | Reduce log verbosity while keeping failure and breaker counters |

The first change fixes silent data corruption. The second stops cascading retry storms. The third provides data to tune live thresholds and is outside the replay.

## 4. Apply it to your repository

Replace the exercise path with your downstream service client or gateway. Identify which error codes guarantee the target never executed the write, verify unique database constraints backing idempotency keys, and inspect retry multipliers across client, proxy, and service layers. Test breaker thresholds with sanitized failure scripts in staging, and keep fault injection out of production unless explicitly authorized.

Use the [review template](../../skills/architecture-copilot/assets/architecture-review-template.md), [sample ADR](adr-001.en.md) and [blank ADR](../../skills/architecture-copilot/assets/adr-template.md) to document your own decision.
