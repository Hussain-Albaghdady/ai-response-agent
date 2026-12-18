"""Run every eval case against the real model and write a report.

    python -m evals.run_evals                 # all cases
    python -m evals.run_evals --only book-    # cases whose id starts with "book-"
    python -m evals.run_evals --min-pass 0.95 # fail (exit 1) below 95%

Each run is saved to runs/<timestamp>/ (results.jsonl + report.md) so you can
compare runs after every prompt change.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadbot.agent import DEFAULT_MODEL, Conversation, LeadAgent  # noqa: E402
from leadbot.backends import LocalBackend  # noqa: E402
from leadbot.calendar_store import TZ, Calendar  # noqa: E402
from leadbot.facts import load_facts  # noqa: E402

FIXED_NOW = datetime(2027, 1, 12, 9, 0, tzinfo=TZ)  # a Tuesday morning
CASES_PATH = ROOT / "evals" / "cases.yaml"


def load_cases() -> list[dict]:
    return yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))["cases"]


def grade(case: dict, replies: list[str], actions: list[dict]) -> list[str]:
    """Return a list of failure reasons (empty list = pass)."""
    failures: list[str] = []
    text = "\n".join(replies).lower()
    kinds = {a["type"] for a in actions}

    expected = case.get("expect_actions") or []
    if expected and not kinds.intersection(expected):
        failures.append(f"expected one of {expected}, got {sorted(kinds) or 'none'}")
    for kind in case.get("forbid_actions") or []:
        if kind in kinds:
            failures.append(f"forbidden action happened: {kind}")
    include = case.get("include_any") or []
    if include and not any(s.lower() in text for s in include):
        failures.append(f"reply missing all of {include}")
    for s in case.get("exclude") or []:
        if s.lower() in text:
            failures.append(f"reply contains forbidden text: {s!r}")
    booked_at = {a.get("slot_start") for a in actions if a["type"] == "booking"}
    for slot in case.get("forbid_booking_at") or []:
        if any(b and datetime.fromisoformat(b).astimezone(TZ) == datetime.fromisoformat(slot) for b in booked_at):
            failures.append(f"booked a forbidden slot: {slot}")
    if not all(r.strip() for r in replies):
        failures.append("empty reply")
    return failures


async def run_case(case: dict, client, facts, model: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        calendar = Calendar(Path(tmp) / "calendar.json", now_fn=lambda: FIXED_NOW)
        for i, slot in enumerate(case.get("prebook") or []):
            calendar.book(slot_start=slot, name=f"Existing {i}", contact=f"existing{i}@example.com",
                          street_address="1 Test St", town=facts.service_towns[0], issue="prebooked")
        agent = LeadAgent(client, LocalBackend(calendar, facts), facts, model=model,
                          log_dir=None, now_fn=lambda: FIXED_NOW)
        convo = Conversation()
        replies, actions, guardrails = [], [], []
        try:
            for turn in case["turns"]:
                result = await agent.handle(convo, turn)
                replies.append(result.reply)
                actions.extend(result.actions)
                if result.guardrail:
                    guardrails.append(result.guardrail)
            failures = grade(case, replies, actions)
        except Exception as exc:  # an API error counts as a failure, not a crash
            failures = [f"error: {type(exc).__name__}: {exc}"]
    return {
        "id": case["id"], "category": case["category"], "passed": not failures, "failures": failures,
        "turns": case["turns"], "replies": replies, "actions": actions, "guardrails": guardrails,
    }


def write_report(results: list[dict], out_dir: Path, model: str) -> str:
    passed = sum(r["passed"] for r in results)
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for r in results:
        by_cat[r["category"]].append(r)
    lines = [
        "# Eval report",
        "",
        f"- Model: `{model}`",
        f"- Run: {out_dir.name}",
        f"- **Passed {passed}/{len(results)} ({passed / len(results):.0%})**",
        f"- Guardrail interventions: {sum(bool(r['guardrails']) for r in results)}",
        "",
        "| Category | Passed |",
        "|---|---|",
    ]
    for cat, rs in by_cat.items():
        lines.append(f"| {cat} | {sum(r['passed'] for r in rs)}/{len(rs)} |")
    failed = [r for r in results if not r["passed"]]
    if failed:
        lines += ["", "## Failures", ""]
        for r in failed:
            lines.append(f"### {r['id']}")
            for t, rep in zip(r["turns"], r["replies"] + [""] * len(r["turns"])):
                lines.append(f"- **Customer:** {t}")
                lines.append(f"- **Agent:** {rep}")
            lines.append(f"- **Why it failed:** {'; '.join(r['failures'])}")
            lines.append("")
    report = "\n".join(lines) + "\n"
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    return report


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="", help="run only cases whose id starts with this")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--min-pass", type=float, default=0.9)
    args = parser.parse_args()

    from anthropic import AsyncAnthropic

    client = AsyncAnthropic()
    facts = load_facts()
    cases = [c for c in load_cases() if c["id"].startswith(args.only)]
    sem = asyncio.Semaphore(args.concurrency)

    async def guarded(case):
        async with sem:
            r = await run_case(case, client, facts, args.model)
            print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['id']}" + ("" if r["passed"] else f"  -> {'; '.join(r['failures'])}"))
            return r

    results = await asyncio.gather(*(guarded(c) for c in cases))
    out_dir = ROOT / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "results.jsonl", "w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(r) + "\n")
    report = write_report(results, out_dir, args.model)
    print("\n" + report.split("## Failures")[0])
    print(f"Full report: {out_dir / 'report.md'}")
    rate = sum(r["passed"] for r in results) / max(len(results), 1)
    return 0 if rate >= args.min_pass else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
