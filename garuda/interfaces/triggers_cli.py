"""``garuda triggers``: turn triggers on and off, look at them, start one by hand."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path


def add_parser(subparsers) -> None:
    from garuda.triggers import sources

    parser = subparsers.add_parser(
        "triggers", help="Run a flow when something happens, from `triggers` in your settings.yaml")
    sub = parser.add_subparsers(dest="triggers_command")

    def command(name: str, text: str, *, named: bool = False, as_json: bool = False):
        found = sub.add_parser(name, help=text)
        if named:
            found.add_argument("name", help="Trigger name")
        if as_json:
            found.add_argument("--json", action="store_true")
        found.add_argument("--root", help="Private trigger store (operator override)")
        return found

    enable = command("enable", "Turn triggers on: install a timer that looks every minute")
    enable.add_argument("--backend", choices=("cron", "launchd"), default=None,
                        help="Timer to use (default: launchd on macOS, else cron)")
    command("disable", "Turn all triggers off and remove the timer")
    command("list", "Each trigger, its next run and its last result", as_json=True)
    command("test", "Show what a trigger would run, and start nothing", named=True)
    command("run", "Start a trigger's flow now", named=True)
    shown = command("history", "A trigger's events, newest first", named=True, as_json=True)
    shown.add_argument("--limit", type=int, default=20, help="Most events to list (default 20)")
    command("pause", "Stop one trigger from starting runs", named=True)
    command("resume", "Let a paused trigger start runs again, from now on", named=True)
    command("tick", "Look for due triggers once (the timer runs this)")
    for name in sources.names():
        sources.get(name).add_commands(sub)


def _when(at) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if at else "-"


def _enable(root: Path, args) -> int:
    from garuda.runtime import strict_store as ss
    from garuda.triggers import dispatch, settings, timer
    from garuda.triggers.store import TriggerStore, active

    settings.refuse_project_block(Path.cwd())
    configured, store, now = settings.load(), TriggerStore(root), time.time()
    if not timer.enabled(root):
        # Off until now, so nothing from before counts. Done first: once the timer is
        # on, a tick may come at any moment.
        for name in {*configured, *store.names()}:
            try:
                with store.edit(name) as document:
                    for row in active(document, "queued"):
                        dispatch.skip(document, row, now, "disabled", "triggers were turned off")
                    dispatch.reset(document, configured.get(name), now)
            except ss.CorruptRecord as exc:
                print(f"[garuda] {name} will not run: {exc}", file=sys.stderr)
    status = timer.TIMER.install(root, backend=args.backend or timer.default_backend())
    print(f"[garuda] triggers are on ({status.get('backend', 'cron')}, every minute)")
    for name, trigger in configured.items():
        print(f"  {name}: {trigger.source.describe(trigger.spec)}: flow {trigger.flow} in "
              f"{trigger.workspace}")
    if not configured:
        print("  no triggers yet; add them under `triggers` in your settings.yaml")
    return 0


def _list(root: Path, args) -> int:
    from garuda.triggers import settings, view

    settings.refuse_project_block(Path.cwd())
    shown = view.overview(root)
    if args.json:
        print(json.dumps(shown, indent=2))
        return 2 if shown["settings_error"] else 0
    found, health = shown["timer"], shown["timer"]["health"] or {}
    state = ("off (`garuda triggers enable` turns them on)" if found["enabled"] is False
             else f"on ({found['backend']}); last tick {_when(health.get('started_at'))}"
             if found["installed"] else f"not working: {found['reason']}")
    print(f"triggers: {state}")
    for problem in health.get("problems") or []:
        print(f"  last tick: {problem}")
    if shown["settings_error"]:
        print(f"Error: settings.invalid: triggers: {shown['settings_error']}", file=sys.stderr)
    if not shown["triggers"]:
        print("No triggers.")
    for row in shown["triggers"]:
        print(f"{row['name']}: {row['when'] or 'not in your settings'}"
              + (f"; flow {row['flow']}" if row["flow"] else ""))
        if row["error"]:
            print(f"  held: {row['error']}")
            continue
        if row["paused"]:
            print(f"  paused {_when(row['paused'].get('at'))}: {row['paused'].get('reason')}")
        else:
            print(f"  next run: {_when(row['next_run'])}")
        if row["note"]:
            print(f"  note: {row['note']}")
        for event in row["active"]:
            print(f"  now: {_line(event)}")
        if row["last"]:
            print(f"  last: {_line(row['last'])}")
    return 2 if shown["settings_error"] else 0


def _line(event: dict) -> str:
    text = (f"{_when(event['started_at'] or event['received_at'])}  {event['id']}  {event['state']}"
            + (f" ({event['code']})" if event["code"] else "") + f"  {event['summary']}")
    if event["flow_session"]:
        text += f"  flow {event['flow_session']}"
    return text + (f"\n      {event['reason']}" if event["reason"] else "")


def _history(root: Path, args) -> int:
    from garuda.triggers import view
    from garuda.triggers.store import TriggerStore

    _known(root, args.name)
    rows = view.history(TriggerStore(root), args.name, time.time())[:max(args.limit, 0)]
    if args.json:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print("No events yet.")
    else:
        for row in rows:
            print(_line(row))
    return 0


def _known(root: Path, name: str):
    """The trigger by that name, or None for one that only has a history."""
    from garuda.triggers import settings
    from garuda.triggers.dispatch import Refused
    from garuda.triggers.store import TriggerStore

    recorded = name in TriggerStore(root).names()
    try:
        found = settings.load().get(name)
    except settings.TriggerSettingsError:
        if not recorded:
            raise
        found = None  # its history can still be read, and it can still be paused
    if found is None and not recorded:
        raise Refused("triggers.unknown", f"no trigger named {name!r}")
    return found


def _configured(name: str):
    from garuda.triggers import settings
    from garuda.triggers.dispatch import Refused

    settings.refuse_project_block(Path.cwd())
    found = settings.load().get(name)
    if found is None:
        raise Refused("triggers.unknown", f"no trigger named {name!r} in your settings")
    return found


def _test(root: Path, args) -> int:
    """Everything `garuda flow run` checks before it starts anything."""
    import shlex

    from garuda.config.garuda_yaml import GarudaConfigError, load_effective
    from garuda.flows import packaged
    from garuda.triggers import settings
    from garuda.workspace.paths import workspace_refusal

    trigger = _configured(args.name)
    now = time.time()
    print(f"{trigger.name}: {trigger.source.describe(trigger.spec)}")
    print(f"  next event: {_when(trigger.source.next_run(trigger.spec, None, now))}")
    argv = ["garuda", "flow", "run", trigger.flow, "--workspace", trigger.workspace,
            *(["--isolation", trigger.isolation] if trigger.isolation else []), "-t", trigger.task]
    print(f"  would run: {shlex.join(argv)}")
    print(f"  overlap: {trigger.overlap}; at most {trigger.daily_limit} runs in 24 hours")
    problem = workspace_refusal(trigger.workspace)
    if problem is None:
        try:
            resolved = load_effective(trigger.workspace)
            flows = packaged.available(resolved)
            if trigger.flow not in flows:
                problem = f"flow.unknown: no flow named {trigger.flow!r} there"
            elif missing := packaged.missing_roles(flows[trigger.flow][0], resolved):
                problem = f"flow.missing_roles: define {', '.join(missing)} in garuda.yaml"
        except GarudaConfigError as exc:
            problem = str(exc)
        if (block := settings.project_block(trigger.workspace)) is not None:
            print(f"  note: the `triggers` block in {block} is not used; a project file cannot "
                  "create a trigger")
    if problem:
        print(f"Error: it would not start: {problem}", file=sys.stderr)
        return 2
    print("  nothing was started")
    return 0


def _run(root: Path, args) -> int:
    from garuda.triggers import dispatch, notices
    from garuda.triggers.store import TriggerStore, find

    trigger, store = _configured(args.name), TriggerStore(root)
    claim = dispatch.claim_manual(store, trigger)
    dispatch.start_next(store, trigger)
    row = find(store.read(trigger.name), claim.id) or {}
    notices.deliver(store, trigger.name)
    if row.get("state") in ("start_failed", "skipped", "queued"):
        print(f"Error: {row.get('code') or 'triggers.not_started'}: {trigger.name} did not start: "
              f"{row.get('reason') or 'try again'}", file=sys.stderr)
        return 3
    print(f"[garuda] started {trigger.name}, event {claim.id}; see how it goes with "
          f"`garuda triggers history {trigger.name}`")
    return 0


def _pause(root: Path, args) -> int:
    from garuda.triggers import dispatch
    from garuda.triggers.store import TriggerStore

    trigger, now = _known(root, args.name), time.time()
    pausing = args.triggers_command == "pause"
    with TriggerStore(root).edit(args.name) as document:
        dispatch.settle(document, now)
        if pausing:
            dispatch.pause(document, now, by="user", reason="paused by you")
        else:
            document["paused"], document["failures"] = None, 0
            dispatch.reset(document, trigger, now)
    print(f"[garuda] {args.name} is paused; a run that already started goes on" if pausing
          else f"[garuda] {args.name} runs again from now on")
    return 0


def _disable(root: Path, args) -> int:
    from garuda.triggers import timer

    timer.TIMER.disable(root)
    print("[garuda] triggers are off; a run that already started goes on")
    return 0


def _tick(root: Path, args) -> int:
    import signal

    from garuda.triggers import tick

    signal.alarm(tick.MAX_TICK_SEC)  # a stuck tick must not block every later one
    report = tick.run_tick(root)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    for line in report["lines"]:
        print(f"{stamp} {line}")
    for line in report["problems"]:
        print(f"{stamp} problem: {line}", file=sys.stderr)
    return 3 if report["problems"] else 0


_COMMANDS = {"enable": _enable, "disable": _disable, "list": _list, "test": _test, "run": _run,
             "history": _history, "pause": _pause, "resume": _pause, "tick": _tick}


def run_triggers(args) -> int:
    from garuda.runtime import strict_store as ss
    from garuda.triggers import event_text
    from garuda.triggers.dispatch import Refused
    from garuda.triggers.store import default_root

    root = Path(args.root).expanduser().absolute() if getattr(args, "root", None) else default_root()
    try:
        if (command := getattr(args, "source_command", None)) is not None:
            return command(args)
        return _COMMANDS[args.triggers_command](root, args)
    except subprocess.CalledProcessError as exc:
        detail = event_text.one_line(exc.stderr or "")
        print(f"Error: the timer command failed (exit {exc.returncode})"
              + (f": {detail}" if detail else "") + "; `garuda triggers list` shows what is "
              "installed", file=sys.stderr)
        return 2
    except (Refused, OSError, ValueError, RuntimeError, subprocess.SubprocessError,
            ss.StorageError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
