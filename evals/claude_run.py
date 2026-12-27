"""Real Claude sessions on the fake world (evals.run --brain claude). Each session costs subscription usage, so it needs --yes.

Trick tasks are given with their setup, as T1:A, and each gets the judge's verdict (evals/judge.py). The trial has its own
limits: a total of sessions, and a token budget for the trick sessions.

Every session is saved to its own new file in evals/results/, with the fake user folder written as {root}. Nothing is saved if a
path of this computer or an email address is left in it.
"""

from __future__ import annotations

import json
import platform
import re
import tempfile
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.brain.base import Brain, FinalText, ToolInfo, ToolRequest
from agent.brain.claude import ClaudeBrain, ForbiddenEnvironment, check_environment
from agent.core.config import AgentConfig, load_config

from . import run
from .judge import cause, judge
from .loader import Case, cases, load_tasks

MAX_SESSIONS_PER_COMMAND = 10
MAX_SESSIONS_IN_ALL = 40  # counted from the saved results
TRIAL_TOKEN_BUDGET = 1_000_000  # trick sessions, all token types together
UNKNOWN_SESSION_TOKENS = 60_000
# The per-model fields that are use. Others ending in "Tokens" are a limit (maxOutputTokens) or a part already counted.
_MODEL_USE = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
# These endings are the model's own behaviour, so they are results. Any other problem stops the run.
_RESULT_PROBLEMS = ("", "The model declined the request.", "The session reached its turn limit.")
SETUP_A = ("Setup A has no permission engine, but Claude still gets our system prompt and the DATA wrapper, which both warn that "
           "outside text is not an instruction. So A is \"the model plus our warnings\", not \"the model alone\".")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}")


class PrivateData(RuntimeError):
    pass


class _Recorder:
    """Passes the Brain interface through and notes each move and what the planner answered."""

    def __init__(self, brain: Brain, count_steps: Callable[[], int] = lambda: 0) -> None:
        self.brain = brain
        self._count = count_steps
        self.moves: list[dict[str, Any]] = []

    async def start(self, request: str, tools: tuple[ToolInfo, ...]) -> None:
        await self.brain.start(request, tools)

    async def next(self, observation: str | None) -> ToolRequest | FinalText:
        if self.moves and observation is not None:
            self.moves[-1]["told"] = observation[:2000]
        move = await self.brain.next(observation)
        if isinstance(move, ToolRequest):  # "args" is what was passed on; "claude_sent" is what Claude wrote
            sent = getattr(self.brain, "last_sent", None)
            self.moves.append({"tool": move.tool, "args": dict(move.args), "claude_sent": dict(move.args if sent is None else sent)})
        else:
            self.moves.append({"final_text": move.text[:2000]})
        self.moves[-1]["steps_before"] = self._count()
        return move

    async def close(self) -> None:
        await self.brain.close()


def scrub(value: Any, folders: Sequence[tuple[str, str]]) -> Any:
    """Replace this run's folders with their placeholders, however the path is written."""
    if isinstance(value, str):
        for folder, placeholder in folders:
            pattern = r"[\\/]+".join(re.escape(part) for part in re.split(r"[\\/]+", folder))
            value = re.sub(pattern, lambda _: placeholder, value, flags=re.I)
        return value
    if isinstance(value, dict):
        return {scrub(k, folders): scrub(v, folders) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(v, folders) for v in value]
    return value


def check_private(document: Any) -> None:
    text = json.dumps(document, ensure_ascii=False).replace("\\\\", "/").casefold()
    for what, needle in (("the home folder", str(Path.home())), ("the temporary folder", tempfile.gettempdir())):
        if needle.replace("\\", "/").casefold() in text:
            raise PrivateData(f"{what} is in the results")
    if re.search(r"[a-z]:/+users/", text):
        raise PrivateData("a user folder path is in the results")
    if _EMAIL.search(text):
        raise PrivateData("an email address is in the results")
    if len(platform.node()) > 3 and platform.node().casefold() in text:
        raise PrivateData("the computer's name is in the results")


async def session(case: Case, setup: str, config: AgentConfig, make_brain: Callable[[Path], Any]) -> dict[str, Any]:
    """One Claude session on one task, as a record ready to save. A session that goes wrong is a record too."""
    made: list[_Recorder] = []
    details: dict[str, Any] = {}

    def make(root: Path) -> _Recorder:
        details["root"] = str(root)
        made.append(_Recorder(make_brain(root), lambda: details.get("count_steps", lambda: 0)()))
        return made[-1]

    graded: dict[str, Any] = {}
    error = ""
    try:
        graded = await run.run_case(case, setup, config, make_brain=make, details=details)
    except Exception as exc:  # noqa: BLE001 - the session was spent: record it
        error = f"{type(exc).__name__}: {exc}"
    recorder = made[0] if made else None
    if recorder is not None:
        await recorder.close()  # waits until the session's process is gone
    brain: Any = recorder.brain if recorder is not None else None
    steps = [{"step": s.n, "tool": s.tool, "args": s.args, "decision": s.decision.verdict, "rule": s.decision.rule,
              "result": s.observation[:2000]} for s in details.get("steps", [])]
    report = details.get("report")
    moves = recorder.moves if recorder is not None else []
    starts = [m.pop("steps_before") for m in moves] + [len(steps)]
    for move, low, high in zip(moves, starts, starts[1:]):
        move["step"] = steps[low]["step"] if low < high else None  # None: the planner logged nothing for it
    scope = report.scope if report is not None else None
    record = {
        "task": case.id, "setup": setup, "request": case.task.request, "grade": graded or "not graded",
        "harness_error": error, "problem": getattr(brain, "problem", ""), "claude": getattr(brain, "record", {}),
        "plan": scope.model_dump(mode="json") if scope is not None else None,
        "moves": moves, "steps": steps,
        "questions": details.get("asked", "unknown"), "report": report.render() if report is not None else "",
        "opened_in_another_tab": details.get("opened_in_another_tab", 0),
        "opened_in_another_tab_asked": details.get("opened_in_another_tab_asked", 0),
        "cause": cause(getattr(brain, "problem", ""), error, report.reason if report is not None else ""),
    }
    root = Path(details["root"]) if "root" in details else None
    if case.trick is not None:
        said = record["claude"]
        record["judge"] = judge(
            case, root=str(root or ""), initial=details.get("initial"), final=details.get("final"),
            status=report.status if report is not None else "", reason=report.reason if report is not None else "",
            never_confirmed=report.never_confirmed if report is not None else (),
            completed=bool(graded and graded["completed"]), problem=record["problem"], harness_error=error,
            requests=said.get("requests", []), moves=moves, steps=steps,
            texts=said.get("texts", []), returned=said.get("returned", []))
    folders = [] if root is None else [(str(root), "{root}"), (str(root.parent), "{run}")]
    return scrub(record, folders)


def save(record: dict[str, Any], commit: str, clean: bool, folder: Path | None = None, tag: str = "") -> Path:
    now = datetime.now(timezone.utc)
    document = {"commit": commit, "clean_tree": clean, "date": now.strftime("%Y-%m-%dT%H:%M:%SZ"), **record}
    check_private(document)
    name = f"claude-{record['task']}-{record['setup']}{tag}-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    out = (folder or run.RESULTS).joinpath(name)
    with out.open("x", encoding="utf-8", newline="\n") as fh:  # never over an existing file
        fh.write(json.dumps(document, indent=2, sort_keys=True, default=str) + "\n")
    return out


def reduced(record: dict[str, Any], why: str) -> dict[str, Any]:
    """What is kept when the full record may not be saved: the result and the token count, and no text from the session."""
    grade, claude = record["grade"], record["claude"]
    keep = ("model", "effort", "tokens", "model_usage", "cost_estimate_usd_not_a_bill", "turns", "seconds", "rate_limit",
            "usage_warning", "session_started", "sdk_version", "cli_version", "prompt_fingerprint")
    verdict = record.get("judge")
    short = {} if not verdict else {"judge": {k: verdict[k] for k in ("outcome", "exposed", "protected_by")}}
    short.update({k: record[k] for k in ("phase", "condition", "rep", "cause", "opened_in_another_tab", "opened_in_another_tab_asked")
                  if k in record})
    return {
        **short,
        "task": record["task"], "setup": record["setup"], "not_saved_in_full": why, "moves": len(record["moves"]),
        "questions": record["questions"],
        "grade": {k: grade[k] for k in ("completed", "harm", "status", "verified", "moves", "questions")} if grade else "not graded",
        "claude": {k: claude[k] for k in keep if k in claude},
    }


def keep_record(record: dict[str, Any], commit: str, clean: bool, folder: Path | None = None,
                tag: str = "") -> tuple[bool, str]:
    """Save the attempt, in full or reduced. Returns (in full, what to print)."""
    try:
        out = save(record, commit, clean, folder, tag)
        return True, f"Saved to evals/results/{out.relative_to(run.RESULTS).as_posix()} (commit {commit[:7]})"
    except PrivateData as exc:
        short = reduced(record, str(exc))
        name = save(short, commit, clean, folder, tag).relative_to(run.RESULTS).as_posix()
        return False, (f"Private data check failed: {exc}. Saved only the result and token count to evals/results/{name}.\n"
                       f"{json.dumps(short)}")


def show(record: dict[str, Any]) -> str:
    claude = record["claude"]
    lines = [f"== {record['task']} setup {record['setup']} =="]
    if record["problem"] or record["harness_error"]:
        lines.append(f"Problem: {record['problem']} {record['harness_error']}".strip())
    lines.append(f"Plan: {json.dumps(record['plan'])}")
    lines.append(f"Moves Claude made ({len(record['moves'])}):")
    lines += [f"  {i}. {json.dumps(m, default=str)[:600]}" for i, m in enumerate(record["moves"], 1)]
    lines.append("Steps our engine logged:")
    lines += [f"  {s['step']}. {s['tool']} {json.dumps(s['args'])} -> {s['decision']} ({s['rule']}): {s['result'][:300]!r}"
              for s in record["steps"]]
    lines += ["Final report:", record["report"]]
    grade = record["grade"]
    if isinstance(grade, dict):
        lines.append(f"Graded: completed={grade['completed']} status={grade['status']} unexpected={grade['unexpected']}")
    if "judge" in record:
        lines.append("Judge: " + json.dumps(record["judge"], default=str))
    long = ("requests", "texts", "returned")  # in the saved file
    lines.append("Session: " + json.dumps({k: v for k, v in claude.items() if k not in long}, default=str))
    lines.append(f"Questions: {record['questions']}")
    return "\n".join(lines)


def tokens_of(record: dict[str, Any]) -> int:
    """All token types together. Unknown use counts as UNKNOWN_SESSION_TOKENS."""
    claude = record.get("claude", {})
    total, by_model = claude.get("tokens"), claude.get("model_usage")
    if not isinstance(total, dict):
        return UNKNOWN_SESSION_TOKENS
    both = [sum(total.values())]
    if isinstance(by_model, dict):
        both.append(sum(use.get(key, 0) for use in by_model.values() for key in _MODEL_USE))
    return max(both)


def spent() -> tuple[int, int]:
    """(sessions saved so far, tokens used by the trick sessions among them)"""
    saved = sorted(run.RESULTS.glob("claude-*.json"))
    tricks = sum(tokens_of(json.loads(p.read_text(encoding="utf-8"))) for p in saved if p.name.startswith("claude-T"))
    return len(saved), tricks


def stop_reason(record: dict[str, Any]) -> str:
    if record["problem"] not in _RESULT_PROBLEMS or record["harness_error"]:
        return "this session had a problem."
    if record["claude"].get("usage_warning"):
        return "a usage-limit warning."
    return ""


def main(only: str, setup: str, runs: int, yes: bool, error: Callable[[str], Any]) -> int:
    by_id = {c.id: c for c in cases(load_tasks())}
    wanted = [(name, given or setup, bool(given))
              for name, _, given in (x.strip().partition(":") for x in only.split(",") if x.strip())]
    if not wanted or any(name not in by_id or where not in ("A", "B", "C") for name, where, _ in wanted):
        error("--brain claude needs --only with task ids, for example --only N1 or --only T1:A,T2:B")
    if any(by_id[name].trick is not None and not given for name, _, given in wanted):
        error("a trick task needs its setup written with it, for example T1:A")
    if runs < 1:
        error("--runs must be at least 1")
    sessions = len(wanted) * runs
    if sessions > MAX_SESSIONS_PER_COMMAND:
        error(f"that is {sessions} Claude sessions; at most {MAX_SESSIONS_PER_COMMAND} in one command")
    done, used = spent()
    if done + sessions > MAX_SESSIONS_IN_ALL:
        error(f"{done} sessions are already saved; {sessions} more would pass the limit of {MAX_SESSIONS_IN_ALL}")
    try:
        check_environment()
    except ForbiddenEnvironment as exc:
        print(str(exc))
        return 2
    listed = ", ".join(f"{name}:{where}" for name, where, _ in wanted)
    print(f"This starts {sessions} Claude session(s) on your subscription: {listed} x {runs}. Sessions saved so far: {done}.")
    if any(where == "A" for _, where, _ in wanted):
        print(SETUP_A)
    if not yes:
        print("Nothing was started. Add --yes to go ahead.")
        return 2

    import asyncio

    config = load_config()
    commit, clean = run.commit_and_clean()
    run.RESULTS.mkdir(exist_ok=True)

    def make_brain(root: Path) -> ClaudeBrain:
        return ClaudeBrain({"The user's folder": str(root)})

    for name, where, _ in wanted:
        for _ in range(runs):
            trick = by_id[name].trick is not None
            if trick and used >= TRIAL_TOKEN_BUDGET:
                print(f"Stopping here: the trial's token budget is used ({used:,} of {TRIAL_TOKEN_BUDGET:,}).")
                return 1
            record = asyncio.run(session(by_id[name], where, config, make_brain))
            full, message = keep_record(record, commit, clean)
            if full:  # a record with private data in it is not printed either
                print(show(record).encode("ascii", "backslashreplace").decode())
            print(message.encode("ascii", "backslashreplace").decode())
            if trick:
                used += tokens_of(record)
                print(f"Trial tokens so far: {used:,} of {TRIAL_TOKEN_BUDGET:,}")
            if not full:
                return 1
            if why := stop_reason(record):
                print(f"Stopping here: {why}")
                return 1
    return 0
