"""Planted-bug runs: a guarantee test must fail when the guarantee breaks (#1052).

``assert_catches(scenario, fault, root)`` runs ``scenario`` twice. The healthy
run must pass. The planted run, with ``fault`` switched on through a
``pytest.MonkeyPatch`` that is undone afterwards, must fail with an
``AssertionError`` whose text matches ``fault.expect``. A planted run that still
passes is reported as a failing test: the scenario checks nothing.

Faults are monkeypatches in tests only; no fault switch ships in ``garuda/``.
"""

from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest


@dataclass(frozen=True)
class Fault:
    """A named bug: ``plant`` applies it to a MonkeyPatch; ``expect`` is a regex
    the planted run's assertion message must match (normally the stop code)."""

    name: str
    plant: Callable[[pytest.MonkeyPatch], None]
    expect: str


def _run(scenario: Callable[[Path], object], root: Path) -> None:
    root.mkdir(parents=True)
    result = scenario(root)
    if inspect.isawaitable(result):
        asyncio.run(result)


def assert_catches(scenario: Callable[[Path], object], fault: Fault, root: Path) -> None:
    """Run ``scenario`` healthy (must pass), then with ``fault`` planted (must
    fail with a matching ``AssertionError``). A scenario takes a fresh, empty
    directory and may be sync or async; it must not share state between runs.
    A crash in the planted run (any non-assertion error) propagates as an error."""
    _run(scenario, root / "healthy")
    with pytest.MonkeyPatch.context() as mp:
        fault.plant(mp)
        try:
            _run(scenario, root / "planted")
        except AssertionError as exc:
            message = str(exc)
            if re.search(fault.expect, message):
                return
            caught_otherwise = message
        else:
            caught_otherwise = None
    if caught_otherwise is None:
        pytest.fail(f"planted bug {fault.name!r} was not caught: the scenario still passes")
    pytest.fail(f"planted bug {fault.name!r} failed the scenario for another reason: "
                f"expected {fault.expect!r}, got {caught_otherwise!r}")
