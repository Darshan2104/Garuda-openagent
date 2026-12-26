"""Find, list and show flow sessions: shared by ``garuda flow`` and ``garuda.sdk`` (#996).

Read only. Each refusal is a :class:`FlowLookupError` with the stable code the
CLI prints (``Error: CODE: message``), so the SDK raises the same refusals.
"""

from __future__ import annotations

import os


class FlowLookupError(Exception):
    """A flow reference that could not be resolved or listed; ``code`` is stable."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def resolve(store, ref: str, workspace, *,
            protected_meta: bool = False) -> tuple[str, dict | None]:
    """Resolve a flow reference (id, unique prefix, name or ``latest``) in a project.

    Returns ``(session_id, meta)``. With ``protected_meta`` (resume), metadata
    strict storage cannot read is left to the flow service (``meta`` is ``None``),
    which reports it as a reconciliation stop.
    """
    from garuda.core.project_identity import ProjectIdentityError
    from garuda.runtime.strict_store import StorageError

    try:
        session_id = store.resolve(ref, workspace=os.path.realpath(workspace), kind="flow")
        try:
            meta = store.load_meta(session_id)
        except StorageError:
            if not protected_meta:
                raise
            return session_id, None
    except FileNotFoundError as exc:
        raise FlowLookupError("flow.session_not_found", f"no such flow session {ref!r}") from exc
    except ProjectIdentityError as exc:
        raise FlowLookupError(exc.code, str(exc)) from exc
    except (OSError, ValueError, StorageError) as exc:
        raise FlowLookupError("flow.session_unresolved", str(exc)) from exc
    if meta.get("kind") != "flow":
        raise FlowLookupError("flow.not_a_flow", f"session {session_id} is not a flow session")
    return session_id, meta


def recent(store, workspace, limit: int | None = 20) -> list[dict]:
    """This project's recent flow sessions, newest first, as ``flow show --json`` lists them.

    Each flow's state is the one ``garuda sessions`` reports (a flow whose
    process died reads as such, not as running).
    """
    from garuda.core.project_identity import ProjectIdentityError
    from garuda.runtime.session_state import effective_state, summary_label

    unreadable: list[str] = []
    try:
        identity = store._resolution_identity(os.path.realpath(workspace))
        flows = [meta for meta in store.list_sessions(limit=None, unreadable=unreadable)
                 if meta.get("kind") == "flow"
                 and store._in_project(meta, identity.project_id, identity.path)]
    except (ProjectIdentityError, OSError, ValueError) as exc:
        raise FlowLookupError("flow.list_unavailable", str(exc)) from exc
    rows = []
    for meta in flows[:limit]:
        flow = meta.get("flow") if isinstance(meta.get("flow"), dict) else {}
        rows.append({"flow_session": meta.get("session_id"), "flow": flow.get("name"),
                     "state": summary_label(effective_state(meta)),
                     "flow_state": meta.get("flow_state"),
                     "updated_at": meta.get("updated_at"), "task": meta.get("task")})
    return rows


def shown(store, flow_session: str, meta: dict | None = None) -> dict:
    """The document ``garuda flow show FLOW --json`` prints: the whole trajectory,
    the running (or paused) step's live status, a worktree flow's checkpoints and
    a branching flow's ``branch`` record."""
    from garuda.core.read_model import flow_in_flight
    from garuda.flows import engine
    from garuda.flows.checkpoints import listing
    from garuda.flows.trajectory import trajectory

    if meta is None:
        meta = store.load_meta(flow_session)
    document = trajectory(store, flow_session, meta)
    # The running (or paused) step's live status, read only (no lease).
    document = {**document, "live": flow_in_flight(store, flow_session, meta)}
    if meta.get("isolation") == "worktree":
        document = {**document, "checkpoints": listing(engine.flow_dir(store, flow_session))}
    if isinstance(meta.get("flow_branch"), dict):
        # A branching flow's cursor, hop counts and path taken (#1054); only when present.
        document = {**document, "branch": meta["flow_branch"]}
    if isinstance(meta.get("trigger"), dict):
        document = {**document, "trigger": meta["trigger"]}  # what started it (#1279)
    if isinstance(meta.get("harness_admission"), dict):
        # The harness copies the flow was admitted with (#1056); absent unless
        # `harnesses.managed_versions` was on when it started.
        document = {**document, "harness_admission": meta["harness_admission"]}
    records = {k: meta[k] for k in ("flow_protections", "flow_protections_applied")
               if isinstance(meta.get(k), dict)}
    if records:
        document = {**document, "protections": records}
    return document
