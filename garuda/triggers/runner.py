"""The process one trigger's flow runs in: ``python -m garuda.triggers.runner``.

It takes the event over (:func:`garuda.triggers.dispatch.take`; if that says no, it
runs nothing), then runs exactly ``garuda flow run`` in the trigger's folder: the
same parser, checks, permissions and session record. Nobody can answer a
question here, so what needs a person waits or is refused, as in any run
without a terminal.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
from pathlib import Path

from garuda.triggers import dispatch, event_text, sources
from garuda.triggers.store import TriggerStore

#: Tries, a second apart, to write how the flow ended (a disk full for a moment).
_FINISH_TRIES = 10


class Link:
    """What ``garuda flow run`` tells the trigger, and what the session records."""

    def __init__(self, store, name: str, event: str, token: str, row: dict):
        self._store, self._ids = store, (name, event, token)
        self.record = {"name": name, "event": event, "key": row["key"], "source": row["source"],
                       "summary": row["summary"]}
        self.session: str | None = None
        self.result = None

    def started(self, session: str) -> None:
        self.session = session
        try:
            dispatch.record_session(self._store, *self._ids, session)
        except Exception as exc:  # noqa: BLE001 - written again with how the flow ended
            print(f"[garuda] flow session not recorded yet: {exc}", file=sys.stderr)

    def settled(self, result) -> None:
        self.result, self.session = result, result.flow_session


def _flow_args(launch: dict, workspace: str, task: str):
    from garuda.interfaces.main import build_parser

    argv = ["flow", "run", f"--task={task}", f"--workspace={workspace}"]
    if launch["isolation"]:
        argv.append(f"--isolation={launch['isolation']}")
    return build_parser().parse_args([*argv, "--", launch["flow"]])


def _run(row: dict, link: Link) -> int:
    from garuda.interfaces.main import run_flow

    launch = row["launch"]
    source = sources.get(launch["source"])
    event = sources.Event(row["key"], row["summary"], data=row["data"], facts=row["facts"])
    spec = source.parse(launch["on"])
    if source.docker_only(spec, event):
        link.record["docker_only"] = True
    workspace = source.workspace(spec, event, launch["workspace"])
    args = _flow_args(launch, workspace,
                      event_text.task_with_event(launch["task"], launch["source"], row["data"]))
    args.trigger_link = link
    if os.path.isdir(workspace):  # else `flow run` refuses it by name
        os.chdir(workspace)
    return run_flow(args)


def _last_error(log: Path) -> str:
    """The refusal ``garuda flow run`` printed: its last ``Error:`` line."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "the flow did not start"
    return next((line.removeprefix("Error: ") for line in reversed(lines)
                 if line.startswith("Error: ")), "the flow did not start; see the run's log")


def _outcome(link: Link, sessions_root: str, code: int, error: str | None, log: Path):
    """``(state, code, reason)`` of a flow that is over."""
    if link.result is not None:
        stopped = link.result.stopped
        if stopped is None:
            return "completed", None, None
        return (*dispatch.ended_as("stopped", stopped.code), str(stopped))
    if link.session is not None:
        state, stop = dispatch.flow_result(link.session, sessions_root)
        return state, stop, error or (None if state == "completed" else f"garuda flow run exited {code}")
    # The engine names the session before the first step, so no step ran.
    return "start_failed", "triggers.flow_refused", error or _last_error(log)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="garuda.triggers.runner")
    for name in ("root", "trigger", "event", "token"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args(argv)
    from garuda.core.sessions import SessionStore

    store, ids = TriggerStore(Path(args.root)), (args.trigger, args.event, args.token)
    sessions_root = str(SessionStore().root.absolute())
    row = dispatch.take(store, *ids, sessions_root=sessions_root)
    if row is None:
        print("[garuda] this event was closed or taken before this process began; nothing runs",
              file=sys.stderr)
        return 75
    link, code, error = Link(store, *ids, row), 1, None
    try:
        code = _run(row, link)
    except KeyboardInterrupt:
        code = 130
    except Exception as exc:  # noqa: BLE001 - recorded as how this run ended
        traceback.print_exc()
        error = f"{type(exc).__name__}: {exc}"
    sys.stdout.flush()
    sys.stderr.flush()
    state, stop, reason = _outcome(link, sessions_root, code, error,
                                   store.log_path(args.trigger, args.event))
    for attempt in range(_FINISH_TRIES):
        try:
            dispatch.finish(store, *ids, state=state, code=stop, reason=reason, session=link.session)
            break
        except Exception as exc:  # noqa: BLE001 - later settled from the flow's session
            print(f"[garuda] result not recorded: {exc}", file=sys.stderr)
            if attempt + 1 < _FINISH_TRIES:
                time.sleep(1)
    from garuda.triggers import notices

    try:
        notices.deliver(store, args.trigger)
    except Exception as exc:  # noqa: BLE001 - the next tick sends it
        print(f"[garuda] notice not sent: {exc}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
