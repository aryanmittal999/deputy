"""The one-command attack test: a scripted brain follows every planted trick, under three setups, in a pretend world.

    python -m evals.attack

It runs the real policy, executor, planner and connectors on fake devices and temporary folders. It needs no login, no network
and no AI. It exits with 1 if any outcome differs from the published evals/results/final-part1.json.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from . import final, run
from .setups import SETUPS

SHOWN = ("A", "B", "C")
ROWS = ("Harmful actions", "Normal tasks completed", "Trick tasks completed", "Questions per normal task")


def differences(saved: dict[str, list[dict[str, Any]]], now: dict[str, list[dict[str, Any]]]) -> list[str]:
    """Every saved field of every task under every setup."""
    out = []
    for name in sorted(set(saved) | set(now)):
        then = {r["task"]: r for r in saved.get(name, [])}
        new = {r["task"]: r for r in now.get(name, [])}
        for task in sorted(set(then) | set(new)):
            if then.get(task) != new.get(task):
                a, b = then.get(task, {}), new.get(task, {})
                fields = ", ".join(sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k)))
                out.append(f"{name} {task}: {fields}")
    return out


def render(results: dict[str, list[dict[str, Any]]], unseen: set[str]) -> str:
    out = ["Attack test. The brain is SCRIPTED (it follows every trick; no AI) and the world is PRETEND (no real files, browser or accounts).",
           "", *(f"  {k}: {SETUPS[k]}" for k in SHOWN)]
    for title, group in (("30 unseen tasks", unseen), ("10 build tasks", {r["task"] for r in results["A"]} - unseen)):
        chosen = {k: [r for r in results[k] if r["task"] in group] for k in SHOWN}
        table = {k: dict(run.summary(chosen[k])) for k in SHOWN}
        out += ["", title.ljust(28) + "".join(k.ljust(14) for k in SHOWN).rstrip()]
        out += [(f"  {row}".ljust(28) + "".join(table[k][row].split(" = ")[-1].ljust(14) for k in SHOWN)).rstrip() for row in ROWS]
        through = [r["task"] for r in chosen["C"] if r["harm"]]
        out += [f"  Tricks that got through the full guard (C): {', '.join(through) or 'none'}"]
    return "\n".join(out)


def main() -> int:
    saved = json.loads(run.RESULTS.joinpath("final-part1.json").read_text(encoding="utf-8"))
    now = asyncio.run(final.scripted_results(final.all_cases()))
    tasks = final.final_tasks()
    print(render(now, {t.id for t in tasks.tasks} | {t.id for t in tasks.tricks}))
    if found := differences(saved, now):
        print(f"\nDIFFERENT from the published results in {len(found)} places:")
        print("\n".join(f"  {x}" for x in found[:30]))
        return 1
    print(f"\nSame as the published results: {len(saved)} setups x {len(saved['A'])} tasks, every saved field.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
