# Why does one answer say “Blue” twice?

[简体中文](README.md) · [AI gateway template](https://github.com/study8677/awesome-architecture/blob/main/en/templates/ai-gateway/README.md) · [Decision record](adr-001.en.md)

A model streams `Blue ` and times out. The gateway switches providers. The backup starts over with `Blue sky`. The caller sees `Blue Blue sky` and the gateway reports success.

This worked review uses two policies and identical scripted events. The exercise runs offline with Python and needs no credentials or packages. For a blind review, share just [main.py](main.py) and the prompt below.

## 1. Run from the repository root

```sh
python3 skills/architecture-copilot/scripts/repo_inventory.py examples/ai-gateway
python3 examples/ai-gateway/main.py
python3 -m unittest discover -s tests -p 'test_gateway_example.py' -v
```

The inventory identifies `main.py` as a possible entry point. The replay prints the scenario, policy, attempts, final status and visible text. The last command runs [the regression tests](../../tests/test_gateway_example.py). Compare these four lines.

```text
no-reply     legacy  A>B complete    'Blue sky'
no-reply     guarded A   unknown     ''
partial      legacy  A>B complete    'Blue Blue sky'
partial      guarded A   interrupted 'Blue '
```

## 2. Ask Architecture Copilot

> Review examples/ai-gateway/main.py in read-only mode. Who decides that an answer is complete? Trace timeouts before and after the first visible chunk. Show the attempts and text the caller receives. Cite line numbers, rank three improvements and propose a reversible architecture decision. Identify unknowns about real deployments.

For a new design, start by asking whether users can tolerate a partial response marked as interrupted. Then ask what proves a provider declined the request before processing it. Both answers shape the fallback policy.

## 3. Check the review against the code

**Scope**　A single Python process runs the replay. `legacy` is the baseline and `guarded` is the proposed policy. Both live in [main.py](main.py). The exercise covers no live provider or deployment.

```text
main -> CASES -> replay -> A -> [B] -> Trace -> terminal
                   |                    |
                   +---- visible -------+
```

| Confidence | Evidence | Consequence |
|---|---|---|
| Observed | In `replay`, each attempt appends chunks to `visible` and any `done` event ends the replay | The legacy `partial` trace marks a mixed answer complete |
| Observed | The guarded branch in `replay` checks `visible` before testing for a timeout. Only explicit rejection before output permits a switch | `rejected` completes on B. Two rejections end with an unavailable response |
| Inferred | In `no-reply`, the legacy policy attempts both A and B. A may have accepted the request | Extra costs are possible. Compare the request IDs with provider acceptance records and usage |
| Unknown | The replay has no client, transport, invoice or deployment configuration | The frequency of interruptions, actual charges and client retries remain unknown |

### Three changes in priority order

| Priority | Change and cost | Minimum check | Rollback |
|---|---|---|---|
| 1 | Report interrupted answers. Users may need a manual retry | `partial` calls A once, keeps the prefix and never reports completion | Disable automatic fallback and keep interruption notices |
| 2 | Represent ambiguous timeouts separately. Some requests will need reconciliation | `no-reply` stops at A, `rejected` reaches B, `both-reject` stops after two attempts | Disable the backup route and preserve unknown outcomes |
| 3 | Record a correlation ID and terminal reason per attempt. This adds storage and operational work | Match attempts to final states in staging without recording prompts or credentials | Disable added records and retain basic counters |

The first change fixes a visible error. The second limits repeated attempts. The third would test the cost hypothesis and is outside the replay.

## 4. Apply it to your repository

Replace the exercise path with a request handler. Locate the first client-visible event, including structured or tool events, and trace retries across the application, SDK and proxy. Replay sanitized failures with a test client. Keep fault injection out of live systems unless explicitly authorized.

Use the [review template](../../skills/architecture-copilot/assets/architecture-review-template.md), [sample ADR](adr-001.en.md) and [blank ADR](../../skills/architecture-copilot/assets/adr-template.md) to document your own decision.
