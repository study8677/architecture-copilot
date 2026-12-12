"""Offline exercise. Replay two routing policies against the same scripted streams."""

from typing import NamedTuple


class Trace(NamedTuple):
    attempts: tuple
    visible: str
    status: str


# Each script is a stream of text chunks followed by one terminal event.
# 'rejected' explicitly guarantees that the provider did not accept this request.
BACKUP = ("Blue sky", "done")
CASES = {
    "normal": (("Blue ", "sky", "done"), BACKUP),
    "rejected": (("rejected",), BACKUP),
    "no-reply": (("timeout",), BACKUP),
    "partial": (("Blue ", "timeout"), BACKUP),
    "both-reject": (("rejected",), ("rejected",)),
}


def replay(primary, backup, *, guarded):
    """Record what the caller sees. No model, client SDK, network or real billing."""
    attempts = []
    visible = ""
    for name, script in (("A", primary), ("B", backup)):
        attempts.append(name)
        for chunk in script[:-1]:
            visible += chunk
        outcome = script[-1]
        if outcome == "done":
            return Trace(tuple(attempts), visible, "complete")
        if outcome not in ("rejected", "timeout"):
            raise ValueError(f"unexpected outcome: {outcome}")
        if guarded:
            if visible:
                return Trace(tuple(attempts), visible, "interrupted")
            if outcome == "timeout":
                return Trace(tuple(attempts), visible, "unknown")
        # Legacy behavior retries either failure. The guarded policy only
        # reaches B after explicit rejection and before any visible output.
    return Trace(tuple(attempts), visible, "unavailable")


def main():
    for case, streams in CASES.items():
        for policy in ("legacy", "guarded"):
            trace = replay(*streams, guarded=policy == "guarded")
            print(f"{case:12} {policy:7} {'>'.join(trace.attempts):3} "
                  f"{trace.status:11} {trace.visible!r}")


if __name__ == "__main__":
    main()
