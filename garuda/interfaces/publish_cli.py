"""`garuda flow publish` and `garuda flow follow` (#1139): see :mod:`garuda.flows.publish`."""

from __future__ import annotations

import sys


def run_publish_command(args) -> int:
    """Both commands refuse with ``publish.disabled`` before touching git, gh or a flow."""
    from garuda.flows import publish as pub

    try:
        settings = pub.require_enabled()
    except pub.PublishError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    from garuda.core.sessions import SessionStore
    from garuda.interfaces.main import _resolve_flow_session

    store = SessionStore()
    flow_session, meta = _resolve_flow_session(store, args.flow_session, args.workspace)
    if flow_session is None:
        return 2
    link = (meta or {}).get("flow_follow")
    if isinstance(link, dict) and isinstance(link.get("origin"), str):
        # A follow round (what `latest` names after a round) stands for its origin flow.
        print(f"[garuda] {flow_session} is round {link.get('round')} of flow {link['origin']}; "
              f"using {link['origin']}", file=sys.stderr)
        flow_session = link["origin"]
    try:
        if args.flow_command == "publish":
            return _publish(store, flow_session, settings, args)
        return _follow(store, flow_session, settings, args)
    except pub.FollowStop as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except pub.PublishError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


def _publish(store, flow_session: str, settings, args) -> int:
    from garuda.flows import publish as pub

    plan = pub.plan(store, flow_session, settings, base=args.base)
    print("[garuda] garuda flow publish will push this commit and open a pull request:")
    for line in pub.describe(plan):
        print(f"  {line}")
    if not args.yes:
        if not sys.stdin.isatty():
            print("Error: publish.confirmation_required: nothing was pushed; run it in a "
                  "terminal to confirm, or pass --yes", file=sys.stderr)
            return 2
        answer = input("Push and open the pull request? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("[garuda] nothing was pushed")
            return 1
    record = pub.publish(store, plan, title=args.title)
    print(f"[garuda] pushed {record['commit'][:12]} to {record['remote']} "
          f"{record['remote_branch']}; pull request #{record['pr']['number']}: "
          f"{record['pr']['url']}")
    print(f"[garuda] Garuda never merges it. Follow CI and comments: "
          f"garuda flow follow {flow_session}")
    return 0


def _follow(store, flow_session: str, settings, args) -> int:
    import asyncio

    from garuda.flows import publish as pub
    from garuda.flows.service import FlowExecutionService

    def run_round(name, task, worktree, checks, follow, started) -> None:
        def on_started(round_session: str) -> None:
            started(round_session)
            print(f"[garuda] round {follow['round']}: flow {round_session} started "
                  f"(watch: garuda flow show {round_session})", file=sys.stderr, flush=True)

        service = FlowExecutionService(store)
        service.on_started = on_started
        outcome = asyncio.run(service.run(name, task, worktree, checks=checks,
                                          isolation="shared", follow=follow))
        result = outcome.flow
        state = "completed" if result.completed else f"stopped ({result.stopped.code})"
        print(f"[garuda] round {follow['round']}: flow {result.flow_session} {state}")

    return pub.follow(store, flow_session, settings, once=args.once, run_round=run_round)
