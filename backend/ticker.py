"""Decide what the ticker workflow does next: start an update now, and how long to wait before the next look.

Writes `due=true|false` and `wait=wait-N` to $GITHUB_OUTPUT. `wait-N` is a GitHub environment whose wait timer
holds the next run for N minutes without using a runner (see .github/workflows/ticker.yml).
"""
import os
from datetime import datetime

import build_site as b

WAITS = (5, 15, 60, 240, 720)  # minutes; one environment "wait-N" must exist for each


def plan(now, done_slot):
    """(is an update due, minutes to wait). After starting an update, look again in 15 min so a failure is retried."""
    slot = b.due_slot(now)
    if slot and slot.isoformat() != done_slot:
        return True, 15
    nxt = b.next_slot(now)
    gap = (nxt - now).total_seconds() / 60 if nxt else 720
    return False, max([w for w in WAITS if w <= gap], default=WAITS[0])


if __name__ == "__main__":
    now = datetime.now(b.ET)
    due, wait = plan(now, b.load_json(b.SUMMARY, {}).get("slot"))
    print(f"{now:%a %Y-%m-%d %H:%M} ET · update due: {due} · next look in {wait} min")
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a") as f:
            f.write(f"due={'true' if due else 'false'}\nwait=wait-{wait}\n")
