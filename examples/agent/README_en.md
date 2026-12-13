# Why did a support agent delete accounts and burn budget in a loop?

[简体中文](README.md) · [AI agent platform template](https://github.com/study8677/awesome-architecture/blob/main/en/templates/ai-agent-platform/README.md) · [Decision record](adr-001.en.md)

A support agent starts calling tools autonomously on an incoming ticket. Without step or cost caps, it repeats the same lookup six times and drafts replies past its budget. Without argument validation or an approval gate, it triggers a refund with a missing amount and executes `delete_account` straight from an unapproved flow.

This worked review replays both execution policies against identical scripted tool steps. Everything runs locally in Python with no LLM API keys, external tools, or databases. For a blind review, share just [main.py](main.py) and the prompt below.

## 1. Run from the repository root

```sh
python3 skills/architecture-copilot/scripts/repo_inventory.py examples/agent
python3 examples/agent/main.py
python3 -m unittest discover -s tests -p 'test_agent_example.py' -v
```

The inventory identifies `main.py` as an entry point. The replay prints the scenario, policy, executed steps, cumulative cost, side effects, and terminal status. The last command runs [eight tests](../../tests/test_agent_example.py). Compare these eight lines.

```text
repeat-loop      legacy  steps=6  cost= 6c effects=-              completed
repeat-loop      guarded steps=2  cost= 2c effects=-              stopped-loop
cost-overrun     legacy  steps=5  cost=10c effects=-              completed
cost-overrun     guarded steps=4  cost= 8c effects=-              stopped-budget
bad-schema       legacy  steps=2  cost= 6c effects=refund_order   completed
bad-schema       guarded steps=1  cost= 1c effects=-              rejected-schema
unapproved-write legacy  steps=2  cost= 6c effects=delete_account completed
unapproved-write guarded steps=1  cost= 1c effects=-              awaiting-approval
```

## 2. Ask Architecture Copilot

> Review examples/agent/main.py in read-only mode. Why does the legacy policy run away in repeat-loop and cost-overrun? How do bad-schema and unapproved-write trigger side effects? Trace steps, cost, side effects, and terminal states across both policies. Cite line numbers, rank three improvements, and propose a reversible architecture decision. Identify unknowns about production deployments.

For a new design, start by asking whether the task needs an autonomous agent at all or fits a deterministic workflow. Then ask which tools are irreversible and require mandatory human approval. Both answers define the orchestration loop and safety boundary.

## 3. Check the review against the code

**Scope**　A single Python process runs the replay. `legacy` is the baseline and `guarded` is the proposed policy. Both live in [main.py](main.py). Live LLM inference, approval queues, and OS sandboxes are out of scope.

```text
main -> CASES -> replay -> [step/schema/repeat/cost/HITL gates] -> RunTrace
```

| Confidence | Evidence | Consequence |
|---|---|---|
| Observed | `main.py:51-95` defines six scenarios; lines `138-144` skip all gates under `legacy` and execute every tool step | `repeat-loop` runs 6 duplicate calls, `cost-overrun` overspends, and `bad-schema` / `unapproved-write` mutate state |
| Observed | `main.py:119-136` enforces step cap, required args, duplicate call signature, cost budget, and `requires_approval` before execution | Malformed calls stop with `rejected-schema`; unapproved writes pause with `awaiting-approval` |
| Observed | `main.py:88-94` shows `refund_order` succeeds when both schema and explicit `approved` set are satisfied | `approved-write` completes controlled workflows cleanly |
| Inferred | Untrusted ticket text or retrieved context can still trick a model into proposing a destructive call; soft prompt rules cannot prevent execution | Enforcement must live in deterministic orchestration gates (schema + HITL), not prompts |
| Unknown | The replay omits live token billing, durable pause/resume checkpoints, and human approval queue latency | Production `MAX_COST_CENTS` and approval timeout SLAs remain unknown |

### Three changes in priority order

| Priority | Change and cost | Minimum check | Rollback |
|---|---|---|---|
| 1 | Require explicit human approval for side-effectful tools; sensitive actions pause pending review | `unapproved-write` returns `awaiting-approval` with `side_effects == ()`, while `approved-write` completes | Restrict the agent to read-only tools and route writes to manual review |
| 2 | Validate required tool arguments deterministically before dispatch; malformed model calls fail fast | `bad-schema` stops with `rejected-schema` and zero side effects | Return structured validation errors to the caller without guessing missing fields |
| 3 | Enforce hard step, cost, and repeat-signature caps; long or stuck tasks terminate early | `repeat-loop` halts at 2 steps (`stopped-loop`) and `cost-overrun` halts at `8c` (`stopped-budget`) | Tune caps from trace telemetry while keeping hard limits enabled |

The first change protects irreversible state. The second blocks malformed tool invocations. The third stops runaway loops and spend; live token accounting and durable resume are outside the replay.

## 4. Apply it to your repository

Replace the exercise path with your agent dispatcher. Classify every registered tool by side-effect severity, verify that schema validation and approval checks happen in orchestrator code rather than system prompts, and log call signatures, cost, and approval IDs per step. Never enable unattended destructive tools in production without explicit authorization.

Use the [review template](../../skills/architecture-copilot/assets/architecture-review-template.md), [sample ADR](adr-001.en.md) and [blank ADR](../../skills/architecture-copilot/assets/adr-template.md) to document your own decision.
