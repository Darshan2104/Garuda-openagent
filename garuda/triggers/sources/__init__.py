"""Where events come from: one module per source, found by its file name.

``on: {<name>: ...}`` in a trigger selects ``garuda/triggers/sources/<name>.py``,
which exports ``SOURCE``, an instance of a :class:`Source` subclass whose
``name`` is that file name. Adding a source is adding that file: nothing here or
in the shared code (:mod:`garuda.triggers.dispatch`) lists sources.

A source only *finds* events. Claiming an event once, overlap, the daily limit,
history, notices, starting the flow and the ``uncertain`` state are shared.

Two ways to deliver events:

- **pulled**: the minute tick calls :meth:`Source.poll` (schedules, GitHub);
- **pushed**: a listener calls :func:`garuda.triggers.dispatch.accept`, which
  returns only after the event is stored, then
  :func:`garuda.triggers.dispatch.start_next` (webhooks). Its ``poll`` keeps
  the default, which finds nothing.
"""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Event:
    """One thing that happened. The same thing must always give the same ``key``."""

    #: Stable and unique within the trigger, e.g. ``at:2026-12-26T09:00``.
    key: str
    #: One line for the history. Identifiers only: never text someone else wrote.
    summary: str
    #: Text written outside Garuda. Dispatch redacts and bounds it before it is
    #: stored, and the flow gets it fenced, after the user's own task.
    data: str | None = None
    #: Small JSON values the source needs back in :meth:`Source.workspace`
    #: (a pull request number, a commit). Stored as they are, never shown to an agent.
    facts: dict = field(default_factory=dict)
    #: ``(code, reason)`` when the source itself refuses the event (a missed run, an
    #: author who is not listed): recorded in the history and never started.
    refused: tuple[str, str] | None = None


@dataclass(frozen=True)
class Poll:
    events: tuple[Event, ...] = ()
    #: The source's own cursor, given back to the next poll. Saved in the same
    #: write that claims ``events``, so a crash loses neither or both.
    state: dict | None = None
    #: One line for ``garuda triggers list``, e.g. "rate limited until 10:40".
    note: str | None = None


class Source:
    """The interface. Only ``name``, :meth:`parse` and :meth:`describe` are required."""

    name: str
    #: Why ``garuda triggers run`` cannot start this source's triggers, for a flow that is
    #: useless without a real event; None when it can.
    not_by_hand: str | None = None

    def parse(self, raw):
        """The validated settings under ``on.<name>``; ``ValueError`` refuses them."""
        raise NotImplementedError

    def describe(self, spec) -> str:
        """One line for ``garuda triggers list``."""
        raise NotImplementedError

    def baseline(self, spec, now: float) -> dict | None:
        """The state a trigger starts from: when it is new, after its ``on`` changed,
        and after a pause or ``enable``. What happened before it is not run. ``None``
        lets the next :meth:`poll` take the baseline (and return no events)."""
        return None

    def poll(self, spec, state: dict | None, now: float) -> Poll:
        """New events since ``state``. Called without any lock held, by one tick at a
        time. It must bound its own time (30 seconds) and may return an event it
        returned before: the key makes it count once. An exception leaves the state
        as it was and is reported; other triggers go on."""
        return Poll(state=state)

    def next_run(self, spec, state: dict | None, now: float) -> float | None:
        """When the next event is due, if that can be known."""
        return None

    def workspace(self, spec, event: Event, workspace: str) -> str:
        """The folder the flow runs in; called once, in the flow's own process, just
        before it starts. An exception is a run that could not start."""
        return workspace

    def docker_only(self, spec, event: Event) -> bool:
        """Whether this event's flow may run only in Docker. ``garuda flow run`` then
        checks every step before the first one starts, and refuses the flow otherwise."""
        return False

    def add_commands(self, subparsers) -> None:
        """Add ``garuda triggers`` subcommands. Each sets ``source_command`` to a
        function that takes the parsed arguments and returns the exit code."""


def names() -> list[str]:
    return sorted(m.name for m in pkgutil.iter_modules(__path__) if not m.name.startswith("_"))


def get(name: str) -> Source:
    if name not in names():
        raise ValueError(f"unknown source {name!r} (known: {', '.join(names())})")
    return importlib.import_module(f"{__name__}.{name}").SOURCE
