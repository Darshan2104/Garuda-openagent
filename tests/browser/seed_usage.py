"""Usage ledgers of different kinds of use, all invented, for check_usage.py.

    GARUDA_GLOBAL_SETTINGS=<dir>/settings.yaml python seed_usage.py <dir> <scenario>

``native`` one model without a price; ``claude`` metered Claude Code turns; ``unmetered`` a Claude
Code version that reports cost only, with one small native session; ``mixed`` twelve native
models, Claude Code and Codex, over three months; ``codex`` neither tokens nor cost; ``quiet``
nothing in the last 7 days; ``empty`` nothing at all.
"""

import random
import sys
import time
from pathlib import Path

from garuda.core.sessions import SessionStore
from garuda.observability.ledger import Ledger
from garuda.observability.limits import LimitObservation, LimitStore, Window
from garuda.runtime.session_state import started

MODELS = ["vendor/qwen/coder-large", "vendor/glm", "lab/gemini-fast", "lab/gpt-mini", "open/devstral",
          "open/deepseek", "local/lfm", "open/grok-code", "open/llama", "open/command", "open/nemotron",
          "vendor/kimi"]
DAY = 86400.0


def seed(root: Path, scenario: str) -> None:
    random.seed(7)
    now = time.time()
    ledger, records = Ledger(), []

    def add(kind: str, session: str, when: float, **fields) -> None:
        records.append({"kind": kind, "key": f"{kind}:{len(records)}", "time": min(when, now - 5),
                        "session_id": session, **fields})

    def native(session: str, when: float, model: str, calls: int, cost: bool = True) -> None:
        for i in range(calls):
            read, wrote = random.randint(2000, 60000), random.randint(80, 1500)
            add("native_model_call", session, when + i * 20, harness="native", model=model, calls=1,
                call_purpose="controller", input_tokens=read, output_tokens=wrote,
                total_tokens=read + wrote, cache_tokens=int(read * 0.7), duration_ms=wrote * 17,
                **({"cost_usd": round(read * 4e-7, 6)} if cost else {}))

    def harness(session: str, when: float, name: str, model: str, *, cost=None, metered=False, **limit):
        if metered:
            read = random.randint(20000, 300000)
            add("acp_usage_delta", session, when, harness=name, adapter=name, adapter_version="0.110.1",
                model=model, input_tokens=read, output_tokens=900, total_tokens=read + 900,
                cache_tokens=int(read * 0.9))
        add("acp_usage_snapshot", session, when, harness=name, adapter=name, adapter_version="0.110.1",
            segment=f"{name}:0.110.1:{session}", model=model, context_used=22000, context_size=200000,
            **({} if cost is None else {"cost_usd": cost}), **limit)

    allowed = {"rate_limit_status": "allowed", "rate_limit_type": "five_hour",
               "rate_limit_resets_at": int(now + 9000)}
    if scenario == "native":
        for i in range(40):
            native(f"n{i}", now - i * DAY / 3, MODELS[0], 4, cost=False)
    if scenario in ("claude", "unmetered"):
        for i in range(30):
            harness(f"c{i}", now - i * DAY / 4, "claude", "claude-sonnet", cost=0.4 + i % 5,
                    metered=scenario == "claude", **allowed)
    if scenario == "unmetered":
        native("small", now - 3 * DAY, MODELS[6], 1, cost=False)
    if scenario == "mixed":
        for i in range(200):
            native(f"n{i}", now - i * 0.45 * DAY, MODELS[i % 12], 1 + 24 // (1 + i % 12))
        for i in range(60):
            harness(f"c{i}", now - i * 1.4 * DAY, "claude", "claude-sonnet", cost=0.3 + i % 4,
                    metered=True, **allowed)
    if scenario in ("mixed", "codex"):
        for i in range(8):
            harness(f"x{i}", now - i * 0.8 * DAY, "codex", "gpt-codex")
        LimitStore(ledger=ledger).record(LimitObservation(
            "codex", "0.163.0", now - 180, "codex.account.rateLimits.read", reached=False,
            windows=(Window("primary", 0.82, now + 5400, 300), Window("secondary", 0.19, now + 3 * DAY, 10080))))
    if scenario == "quiet":
        native("old", now - 12 * DAY, MODELS[1], 5)
    if records:
        ledger.append_many(records)
    store = SessionStore(root / "sessions")
    store.root.mkdir(parents=True, exist_ok=True)
    if scenario != "empty":
        for i in range(3):
            store.begin(f"live{i}", task=f"Sample task {i}", model="m", agent="build", workspace=str(root))
            store.update_meta(f"live{i}", {"state": started()})


if __name__ == "__main__":
    seed(Path(sys.argv[1]), sys.argv[2])
