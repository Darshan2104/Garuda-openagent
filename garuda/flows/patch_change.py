"""Whether a step that outputs a ``patch`` changed the workspace, as Garuda measured it (#1205).

A ``patch`` block is the agent's own account; the change is Garuda's measurement:
every path changed from the step's first attempt's baseline to the workspace now,
the same list the review packet is built from. Bytecode caches stay in that list;
git-ignored files are not in it (the baseline and the delta come from
``git status`` without ``--ignored``), so a step that changed only ignored files
measures ``unchanged``. ``unknown`` (no baseline, not attributable, an error) is
never reported as unchanged. Read-only: nothing is written to the workspace.
"""

from __future__ import annotations

CHANGED, UNCHANGED, UNKNOWN = "changed", "unchanged", "unknown"
VALUES = (CHANGED, UNCHANGED, UNKNOWN)

#: What the measurement does not cover, stated in every fact about it.
SCOPE = "git-ignored files are not measured"


def classify(changed: list | None) -> str:
    """``None`` -> unknown, empty -> unchanged, else changed."""
    return UNKNOWN if changed is None else (UNCHANGED if not changed else CHANGED)


def declares_patch(step: dict) -> bool:
    return "patch" in (step.get("outputs") or [])


def measure(store, first_session: str | None, workspace) -> str:
    """The step's change value from its first attempt's baseline; any failure is unknown."""
    from garuda.workspace.evidence import changed_since_baseline

    try:
        return classify(changed_since_baseline(store, first_session, workspace))
    except Exception:  # noqa: BLE001 - an unmeasurable change is unknown, never unchanged
        return UNKNOWN


def unchanged_fact(step: str, attempt: int) -> str:
    """The ``[garuda]`` line beside a patch input whose producer changed nothing."""
    return (f"[garuda] Garuda measured no change in the workspace by step `{step}` (from its "
            f"first attempt's baseline to the end of attempt {int(attempt)}; {SCOPE}); no "
            "measured file change backs its patch. That can be right if nothing needed "
            "changing, so check it against the workspace.")


PACKET_UNCHANGED_LINE = (
    "[garuda] Garuda measured no change in the workspace by the reviewed step (from its first "
    f"attempt's baseline to this candidate; {SCOPE}), though it declares a patch. That can be "
    "right if nothing needed changing; check the candidate against the workspace.\n")
