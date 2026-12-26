"""Ask a real model for every case's flow and grade the answers. By hand only, never in CI (#1278).

    python evals/flow-authoring/run.py --role ROLE --out DIR [--samples 3] [--case ID ...]

ROLE is a role of your own ``garuda.yaml``; it is asked the way ``garuda flow new`` asks it, with
no tools and one repair. Everything else happens in a throwaway home with a fake agent. ``DIR``
gets each answer and ``results.json``. It stops at the first turn that gives no answer, for
example at a usage limit, and keeps what it has.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cases import BY_ID, CASES  # noqa: E402
from grade import Home, drafts, grade, read, setups  # noqa: E402

from garuda.flow_authoring import skill  # noqa: E402
from garuda.flow_authoring.ask import AskRefused, ask  # noqa: E402


def author(role: str):
    from garuda.agents import role_agent

    mine = setups.load(".")
    if mine is None or role not in mine.roles:
        raise SystemExit(f"there is no role {role} in your garuda.yaml")
    return role_agent.bind(mine.plan(role), mine.workspace)


def sample(case, plan, folder: Path) -> dict:
    """One answer to ``case``, repaired once when it is refused, and its problems."""
    home = Home(folder / "draft")
    with home.active():
        first = drafts.prompt(case.task, setups.load(home.workspace))
    started = time.monotonic()
    answers = [asyncio.run(ask(plan, first))]
    refused = None
    try:
        read(answers[0], home)
    except drafts.Declined:
        pass
    except drafts.Problems as exc:
        refused = exc.found
        answers.append(asyncio.run(ask(plan, drafts.repair_prompt(first, answers[0], exc.found))))
    seconds = round(time.monotonic() - started)
    return {"case": case.id, "problems": grade(case, answers[-1], folder / "grade"),
            "first_refused": refused, "seconds": seconds, "answers": answers}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--role", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--case", action="append", choices=sorted(BY_ID))
    parser.add_argument("--model-name", help="The exact model to record, when the role names an "
                                             "alias (default: the role's harness and model)")
    parser.add_argument("--no-held-out", action="store_true",
                        help="Leave out the cases kept unseen while the skill is tuned")
    args = parser.parse_args()
    plan = author(args.role)
    args.out.mkdir(parents=True, exist_ok=False)
    cases = [c for c in CASES if (not args.case or c.id in args.case)
             and not (args.no_held_out and c.held_out)]
    report = {"model": args.model_name or " · ".join(
        v for v in (plan.runtime_id, plan.model_id) if v),
              "date": dt.date.today().isoformat(), "samples": args.samples,
              "skill": hashlib.sha256(skill.text().encode()).hexdigest()[:12],
              "stopped": None, "results": []}
    results = args.out / "results.json"
    for case in cases:
        for number in range(1, args.samples + 1):
            with tempfile.TemporaryDirectory(prefix="garuda-flow-eval-") as folder:
                try:
                    got = sample(case, plan, Path(folder).resolve())
                except AskRefused as exc:
                    report["stopped"] = f"{case.id} {number}: {exc}"
                    results.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
                    print(f"stopped, no answer: {exc}")
                    return 1
            for name, text in zip(("", ".repaired"), got.pop("answers"), strict=False):
                (args.out / f"{case.id}.{number}{name}.md").write_text(text + "\n",
                                                                       encoding="utf-8")
            report["results"].append({"sample": number, **got})
            results.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
            print(f"{case.id} {number}: {'; '.join(got['problems']) or 'pass'}"
                  f"{' (after one repair)' if got['first_refused'] else ''}, {got['seconds']} s",
                  flush=True)
    for case in cases:
        mine = [r for r in report["results"] if r["case"] == case.id]
        print(f"{case.id}: {sum(not r['problems'] for r in mine)} of {len(mine)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
