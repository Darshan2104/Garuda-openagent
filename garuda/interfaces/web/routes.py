"""The dashboard's route table.

``dispatch`` is a pure function of a :class:`~garuda.interfaces.web.wire.Request` and
a context object, so every route is testable by calling it — no socket, no thread, no
server lifecycle. ``http.py`` is the only thing that knows about sockets.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import garuda
from garuda.agents.loader import list_profiles, load_profile
from garuda.core import read_model
from garuda.core.modes import GATE_FIELDS, MODE_CHOICES, MODE_PRESETS
from garuda.core.sessions import SessionStore
from garuda.interfaces.web import live as live_module
from garuda.interfaces.web import reads
from garuda.interfaces.web.discovery import DiscoveryMemo
from garuda.interfaces.web.grounding import SourceError
from garuda.interfaces.web.reads import validate_session_ref
from garuda.interfaces.web.resilience import (
    ListedStore,
    QueueOnce,
    meta_refusal,
    projected,
    projecting_all,
    rows_isolating,
)
from garuda.interfaces.web.security import check_request
from garuda.interfaces.web.session_index import unreadable_report
from garuda.interfaces.web.tail import tail_records
from garuda.interfaces.web.wire import (
    CODE_EXPIRED,
    CODE_MODEL_CREDENTIAL_MISSING,
    CODE_READ_ONLY,
    BadRequest,
    Request,
    Response,
    error,
    invalid,
    not_found,
    ok,
)
from garuda.model.protocol import DEFAULT_MODEL
from garuda.runtime import RegistryError

logger = logging.getLogger(__name__)


@dataclass
class DashboardContext:
    """Everything a route needs, resolved once at startup."""

    port: int
    token: str
    store: SessionStore
    allow_run: bool = False
    agents_dir: Path | None = None
    #: Set by http.py once the static directory is known, so routes need no path logic.
    static_dir: Path | None = None
    #: Warm trajectory readers, so polling an open run tails bytes instead of re-reading
    #: the whole log. Shared across HTTP threads; the cache owns the locking.
    readers: reads.ReaderCache = field(default_factory=reads.ReaderCache)
    #: The agent loop, and the write-mode surface that runs on it. Both None in read-only
    #: mode, which is why every write route checks for them rather than assuming.
    loop: Any = None
    live: Any = None
    #: Server-loop owner for durable flow starter operations. It exists only
    #: in write mode and never borrows the HTTP connection lifetime.
    flow_starts: Any = None
    extra: dict[str, Any] = field(default_factory=dict)
    workspace: Path = field(default_factory=lambda: Path.cwd())
    #: Read-only starter requests use the same index allowlist as live requests.
    workspaces: tuple[Path, ...] = ()
    #: One harness discovery shared by the runtime pages for a few seconds (discovery.py).
    discovery: DiscoveryMemo = field(default_factory=DiscoveryMemo)
    #: Runtime logins this dashboard runs (runtime_login.py); created on the first one.
    logins: Any = None

    @property
    def allowed_workspaces(self) -> tuple[Path, ...]:
        """One index allowlist for config, previews and the attached live owner."""
        if self.live is not None:
            # Preserve contexts assembled directly around LiveRuns, including
            # an explicitly empty live allowlist. Never widen it to the cwd.
            return self.live.workspaces
        return self.workspaces or (self.workspace,)

    @property
    def capabilities(self) -> dict[str, bool]:
        """What the UI is allowed to offer. It hides controls off this rather than
        showing buttons that 503.

        ``chat`` needs both the flag *and* an attached loop: a read-write dashboard with no
        agent loop would advertise a conversation that could never take a turn.
        """
        return {
            "chat": self.allow_run and self.live is not None,
            "starter_start": bool(
                self.allow_run and self.flow_starts is not None
                and self.flow_starts.available),
        }


Handler = Callable[[Request, DashboardContext, "re.Match[str]"], Response]

_ROUTES: list[tuple[str, re.Pattern[str], Handler]] = []


def route(method: str, pattern: str):
    """Register a handler. Patterns are anchored so a prefix cannot match by accident."""

    def register(func: Handler) -> Handler:
        _ROUTES.append((method, re.compile(rf"\A{pattern}\Z"), func))
        return func

    return register


def dispatch(request: Request, ctx: DashboardContext) -> Response:
    refusal = check_request(request, port=ctx.port, token=ctx.token)
    if refusal is not None:
        return refusal

    matched_path = False
    for method, pattern, handler in _ROUTES:
        match = pattern.match(request.path)
        if not match:
            continue
        matched_path = True
        if method != request.method:
            continue
        try:
            return handler(request, ctx, match)
        except BadRequest as exc:
            # Request validation (`_session_ref`, a malformed JSON body, the `?file=` enum)
            # raises this, and only this is the client's mistake.
            return invalid(str(exc))
        except TimeoutError:
            # `call_on_loop` gave up waiting for the agent loop: busy, not broken.
            logger.warning("Dashboard route %s %s timed out", request.method, request.path)
            return error("unavailable", "The agent loop did not answer in time; retry.",
                         status=504)
        except Exception:
            # Anything else — including a ValueError from reading a damaged record — is
            # an internal fault: logged here with its traceback, answered with the same
            # envelope as every other error, and never blamed on the request.
            logger.exception("Dashboard route %s %s failed", request.method, request.path)
            return error(CODE_INTERNAL, "The dashboard failed to handle this request; "
                         "the server log has the details.", status=500)
    if matched_path:
        return error(
            "method_not_allowed", f"{request.method} is not supported for this path.", status=405
        )
    return not_found(f"No route for {request.path}.")


CODE_INTERNAL = "internal_error"

#: Default and ceiling for the list routes that had no ``limit`` at all.
LIST_LIMIT = 200
MAX_LIST_LIMIT = 1000
LIMIT_REFUSAL = "`limit` must be an integer >= 1."


def _list_limit(request: Request, default: int | None) -> tuple[int | None, Response | None]:
    """``limit`` as every list endpoint reads it: absent is ``default``; anything but an
    integer >= 1 is a 400, never silently ignored or answered with an empty page."""
    raw = request.first("limit")
    if raw is None or raw == "":
        return default, None
    limit = request.int_param("limit", 0)
    if limit is None or limit < 1:
        return None, invalid(LIMIT_REFUSAL)
    return limit, None

#: The largest session document ``/raw`` will parse and send.
MAX_RAW_BYTES = reads.MAX_DOCUMENT_BYTES


def _session_ref(value: str) -> str:
    """A session id from the URL, or a 400: the one request validator most routes share."""
    try:
        return validate_session_ref(value)
    except ValueError as exc:
        raise BadRequest(str(exc)) from None


#: What a refused route does, for the read-only refusal's message.
TALKING = "talking to an agent"


def requires_write(ctx: DashboardContext, what: str = TALKING) -> Response | None:
    """Write mode is opt-in; without it these routes do not exist in effect.

    ``what`` names the refused action (Stop, an approval, a provider refresh), so the
    message says what is disabled rather than always naming a conversation."""
    if ctx.allow_run:
        return None
    return error(
        CODE_READ_ONLY,
        f"This dashboard was started with `--read-only`, so {what} is disabled. "
        "Relaunch `garuda web` without it.",
        status=503,
    )


# --- starters: read-only even when preview uses POST -------------------------


@route("GET", r"/api/scenarios")
def _starter_library(request: Request, ctx: DashboardContext, _match) -> Response:
    from garuda.interfaces.web import scenarios

    return scenarios.respond(scenarios.library, request, ctx)


@route("POST", r"/api/scenarios/preview")
def _starter_preview(request: Request, ctx: DashboardContext, _match) -> Response:
    from garuda.interfaces.web import scenarios

    return scenarios.respond(scenarios.preview, request, ctx)


@route("POST", r"/api/scenarios/start")
def _starter_start(request: Request, ctx: DashboardContext, _match) -> Response:
    from garuda.interfaces.web import scenarios

    refusal = _live(ctx, "starting a starter or flow")
    if refusal is not None:
        return refusal
    return scenarios.start(request, ctx)


@route("POST", r"/api/scenarios/resume")
def _starter_resume(request: Request, ctx: DashboardContext, _match) -> Response:
    from garuda.interfaces.web import scenarios

    refusal = _live(ctx, "resuming a flow")
    if refusal is not None:
        return refusal
    return scenarios.resume(request, ctx)


@route("GET", r"/api/scenario-operations/(?P<operation>[0-9a-f-]+)")
def _starter_operation(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web import scenarios

    refusal = _live(ctx, "following a starter or flow start")
    if refusal is not None:
        return refusal
    return scenarios.operation(request, ctx, match["operation"])


@route("GET", r"/api/scenarios/(?P<starter>[a-z0-9][a-z0-9_-]{0,47})")
def _starter_detail(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web import scenarios

    return scenarios.respond(scenarios.detail, request, ctx, match["starter"])


# --- flows: every available flow, read only; start reuses the run-flow starter ----


@route("GET", r"/api/flows")
def _flow_library(request: Request, ctx: DashboardContext, _match) -> Response:
    from garuda.interfaces.web import flows, scenarios

    return scenarios.respond(flows.library, request, ctx)


@route("GET", r"/api/flows/(?P<name>[a-z0-9][a-z0-9_-]{0,47})")
def _flow_detail(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web import flows, scenarios

    try:
        return scenarios.respond(flows.detail, request, ctx, match["name"])
    except flows.FlowNotFound:
        return not_found(f"No flow named {match['name']!r} is available in this workspace.")


@route("GET", r"/api/scenario-runs/(?P<sid>[^/]+)")
def _starter_result(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web import scenarios

    return scenarios.respond(scenarios.result, request, ctx, match["sid"])


# --- health and configuration ------------------------------------------------


@route("GET", r"/api/health")
def _health(request: Request, ctx: DashboardContext, _match) -> Response:
    return ok(
        {
            "status": "ok",
            "version": garuda.__version__,
            "mode": "read-write" if ctx.allow_run else "read-only",
            "capabilities": ctx.capabilities,
            "sessions_root": str(ctx.store.root),
            "port": ctx.port,
        }
    )


@route("GET", r"/api/config")
def _config(request: Request, ctx: DashboardContext, _match) -> Response:
    """What the chat composer needs to offer exactly what will be accepted.

    Modes and gate fields are served from ``core/modes.py`` itself rather than a copied
    list, so the UI cannot describe a posture the harness does not have.
    """
    from garuda.interfaces.web import providers

    models = sorted(
        {meta["model"] for meta in ctx.store.list_sessions(limit=reads.MAX_LIMIT, unreadable=[])
         if isinstance(meta.get("model"), str) and meta["model"]
         # A flow parent ("flow") or an external harness ("acp:claude/haiku") is not a model
         # Garuda's own loop can call; a chat started with one fails at its first turn.
         and not live_module.chat_model_refusal(meta["model"])}
    )
    return ok(
        {
            "default_model": DEFAULT_MODEL,
            # What the native loop can call here: the default and every configured alias,
            # each with the credential reading the start refuses on (the Providers page
            # shows the same rows).
            "native_models": providers.native_models(
                default_model=ctx.live.default_model if ctx.live else None),
            # There is no model catalog anywhere in the repo — models are free-text
            # litellm strings — so the UI offers what this machine has actually run.
            "recent_models": models,
            "modes": list(MODE_CHOICES),
            "gate_fields": list(GATE_FIELDS),
            "presets": {name: dict(preset) for name, preset in MODE_PRESETS.items()},
            "agents": list_profiles(extra_dir=ctx.agents_dir),
            "default_agent": ctx.live.default_agent if ctx.live else None,
            # Write mode's two rules, published so the composer offers exactly what will be
            # accepted instead of letting the user discover the ceiling via a 400.
            "workspaces": [
                {"index": index, "path": str(path)}
                for index, path in enumerate(ctx.allowed_workspaces)
            ],
            "max_permission": ctx.live.max_permission if ctx.live else None,
            "permission_modes": [
                name
                for name, rank in sorted(live_module.PERMISSION_RANK.items(), key=lambda x: x[1])
                if ctx.live is None
                or rank <= live_module.PERMISSION_RANK.get(ctx.live.max_permission, 1)
            ],
            # W3: the operator's workspace kind is a floor; a request may name these.
            "workspace_kind": ctx.live.workspace_kind if ctx.live else None,
            "workspace_kinds": ctx.live.allowed_workspace_kinds() if ctx.live else [],
        }
    )


@route("GET", r"/api/agents")
def _agents(request: Request, ctx: DashboardContext, _match) -> Response:
    return ok({"agents": list_profiles(extra_dir=ctx.agents_dir)})


@route("GET", r"/api/agents/(?P<name>[A-Za-z0-9._-]+)")
def _agent_detail(request: Request, ctx: DashboardContext, match) -> Response:
    try:
        profile = load_profile(match["name"], extra_dir=ctx.agents_dir)
    except (FileNotFoundError, ValueError) as exc:
        return not_found(str(exc))
    return ok(
        {
            "name": profile.name,
            "description": getattr(profile, "description", None),
            "mode": getattr(profile, "mode", None),
            "permission_mode": getattr(profile, "permission_mode", None),
            "tools": getattr(profile, "tools", None),
            "declared_fields": sorted(getattr(profile, "declared_fields", set()) or set()),
        }
    )


def _queue_or_none():
    from garuda.runtime.queue import QueueStore

    try:
        return QueueStore()
    except Exception:
        return None


@route("GET", r"/api/sessions")
def _sessions(request: Request, ctx: DashboardContext, _match) -> Response:
    """The shared read model (D.3): the same rows ``garuda sessions --json`` prints.

    ``offset`` pages back through older sessions; ``q`` (search) and ``state`` (a state
    label) filter server side across every session, not only the rows a page loaded."""
    limit, refusal = _list_limit(request, reads.DEFAULT_LIMIT)
    if refusal is not None:
        return refusal
    offset = request.int_param("offset", 0)
    if offset is None or offset < 0:
        return invalid("`offset` must be a non-negative integer.")
    queue = _queue_or_none()
    queue = QueueOnce(queue) if queue is not None else None
    page = reads.session_page(ctx.store, limit=min(limit, reads.MAX_LIMIT), offset=offset,
                              query=request.first("q"), label=request.first("state"),
                              queue=queue)
    from garuda.interfaces.web.operation_approvals import count_on_rows

    # This dashboard's broker asks count on the rows they wait on, as the Overview counts them.
    count_on_rows(ctx, page.get("sessions") or [])
    return ok(page)


@route("GET", r"/api/activity")
def _activity_list(request: Request, ctx: DashboardContext, _match) -> Response:
    """Every session once, for the Activity page (#1273): search, status, flow, model, agent."""
    from garuda.interfaces.web import activity
    from garuda.interfaces.web.operation_approvals import count_on_rows

    limit, refusal = _list_limit(request, reads.DEFAULT_LIMIT)
    if refusal is not None:
        return refusal
    offset = request.int_param("offset", 0)
    if offset is None or offset < 0:
        return invalid("`offset` must be a non-negative integer.")
    status = request.first("status")
    if status and status not in activity.STATUSES:
        return invalid(f"`status` must be one of {', '.join(activity.STATUSES)}.")
    queue = _queue_or_none()
    page = activity.page(
        ctx.store, limit=min(limit, reads.MAX_LIMIT), offset=offset, query=request.first("q"),
        status=status, flow=request.first("flow"), model=request.first("model"),
        agent=request.first("agent"), fold=request.first("fold") != "0",
        steps=request.first("steps") == "1", asked=_asked_sessions(ctx),
        queue=QueueOnce(queue) if queue is not None else None)
    count_on_rows(ctx, page["rows"])
    return ok(page)


@route("GET", r"/api/sessions/(?P<sid>[^/]+)")
def _session(request: Request, ctx: DashboardContext, match) -> Response:
    try:
        session_id = validate_session_ref(match["sid"])
    except ValueError:
        return not_found(f"No session {match['sid']!r}.")
    refusal = meta_refusal(ctx.store, session_id)
    if refusal is not None:
        return refusal
    from garuda.interfaces.web.operation_approvals import add_step_questions, count_on_rows
    from garuda.interfaces.web.orchestrate import add_view

    # The same count as its list row and the Overview: this dashboard's broker asks too.
    # A flow with an orchestrate step also gets its task table (#1243).
    return projected(session_id, lambda: ok(add_view(ctx.store, add_step_questions(ctx, count_on_rows(ctx, [
        read_model.session(ctx.store, session_id, queue=_queue_or_none())])[0]))))


@route("GET", r"/api/sessions/(?P<sid>[^/]+)/picture")
def _flow_picture(request: Request, ctx: DashboardContext, match) -> Response:
    """A flow as its picture draws it (#1270): steps, tasks, roles, harnesses, usage."""
    from garuda.interfaces.web import flow_picture
    from garuda.interfaces.web.operation_approvals import live_approvals

    session_id = _session_ref(match["sid"])
    refusal = meta_refusal(ctx.store, session_id)
    if refusal is not None:
        return refusal
    asked = any(row.get("session_id") == session_id for row in live_approvals(ctx))
    try:
        return projected(session_id, lambda: ok(
            flow_picture.picture(ctx.store, session_id, asked=asked)))
    except flow_picture.NotAFlow:
        return not_found(f"Session {session_id!r} is not a flow.")


def _diagnostic_categories(request: Request) -> list[str] | None:
    raw = request.first("select")
    return [item.strip() for item in raw.split(",") if item.strip()] if raw else None


@route("GET", r"/api/sessions/(?P<sid>[^/]+)/failure-evidence")
def _failure_evidence(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.core.failure_evidence import FailureEvidenceError

    try:
        return ok(read_model.failure_evidence(ctx.store, validate_session_ref(match["sid"])))
    except FailureEvidenceError as exc:
        return error("evidence_unavailable", str(exc), status=409)
    except (FileNotFoundError, ValueError):
        return not_found(f"No session {match['sid']!r}.")


@route("GET", r"/api/sessions/(?P<sid>[^/]+)/diagnostics/preview")
def _diagnostic_preview(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.core.failure_evidence import DiagnosticService

    try:
        return ok(DiagnosticService(ctx.store).preview(
            validate_session_ref(match["sid"]), categories=_diagnostic_categories(request)
        ))
    except (FileNotFoundError, ValueError) as exc:
        return invalid(str(exc))


@route("GET", r"/api/sessions/(?P<sid>[^/]+)/diagnostics/export")
def _diagnostic_export(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.core.failure_evidence import DiagnosticService

    try:
        raw = DiagnosticService(ctx.store).export(
            validate_session_ref(match["sid"]), categories=_diagnostic_categories(request)
        )
        return Response(body=raw.encode("utf-8"), content_type="application/json; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=garuda-diagnostic.json"})
    except (FileNotFoundError, ValueError) as exc:
        return invalid(str(exc))


@route("GET", r"/api/inbox")
def _inbox(request: Request, ctx: DashboardContext, _match) -> Response:
    """Pending approvals across active sessions, with the digest each answer must bind.

    Every session, not ``read_model.inbox``'s newest 200: a session parked on an approval
    stops updating, so a cap by ``updated_at`` would hide exactly the request that is
    waiting longest. ``limit`` caps the rows returned (longest-waiting first); ``total``
    counts them all."""
    limit, refusal = _list_limit(request, None)
    if refusal is not None:
        return refusal
    unreadable: list[str] = []
    metas = ctx.store.list_sessions(limit=None, unreadable=unreadable)
    rows = rows_isolating(lambda chunk: read_model.inbox(ListedStore(ctx.store, chunk), limit=None),
                          metas, unreadable, newest_last=True)
    from garuda.interfaces.web.operation_approvals import live_approvals, mark_covered

    # `approvals` stays the shared read model's list (what `garuda` reads from session
    # files); `live` adds what this dashboard's own broker holds for the flows it started,
    # each naming (`covers`) the step session's file request that is the same ask.
    live = mark_covered(ctx, live_approvals(ctx), rows)
    if ctx.live is not None:
        ctx.live.name_chats(rows)
    return ok({"approvals": rows if limit is None else rows[:limit], "total": len(rows),
               "live": live, "unreadable_sessions": unreadable_report(unreadable)})


@route("GET", r"/api/overview")
def _overview(request: Request, ctx: DashboardContext, _match) -> Response:
    """The landing page: what needs attention, what is running, what finished last.
    Selected from every session server side; reads only."""
    from garuda.interfaces.web.overview import overview

    unreadable: list[str] = []
    metas = ctx.store.list_sessions(limit=None, unreadable=unreadable)
    queue = _queue_or_none()
    queue = QueueOnce(queue) if queue is not None else None
    payload = projecting_all(lambda chunk: overview(ListedStore(ctx.store, chunk), queue=queue),
                             metas, unreadable)
    from garuda.interfaces.web.operation_approvals import live_approvals, mark_covered

    # Approvals this dashboard's broker holds for flows it started count as waiting too,
    # once: a step's own file request for the same ask is not counted again.
    live = mark_covered(ctx, live_approvals(ctx))
    covered = [c for row in live for c in row.get("covers", [])]
    approvals = dict(payload.get("approvals") or {})
    approvals["live"] = len(live)
    approvals["waiting"] = max(0, approvals.get("waiting", 0) - len(covered)) + len(live)
    approvals["sessions"] = (max(0, approvals.get("sessions", 0) - len({c["session_id"] for c in covered}))
                             + len({row["session_id"] for row in live}))
    return ok({**payload, "approvals": approvals,
               "unreadable_sessions": unreadable_report(unreadable)})


_APPROVAL_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
_DIGEST = re.compile(r"^[0-9a-f]{64}\Z")


@route("POST", r"/api/sessions/(?P<sid>[^/]+)/approvals/(?P<aid>[^/]+)")
def _answer_approval(request: Request, ctx: DashboardContext, match) -> Response:
    """Answer one session's parked approval through its file channel (B.8).

    The inbox never answers a runtime: it writes the session-bound answer file and the
    broker, the one place a decision is made, validates it (session, request digest,
    nonce, expiry, permission ceiling) and records the single decision. So a 200 here
    means "the answer was recorded for the broker", not "the tool will run". The page must
    send the request digest it was shown; a request that has since changed refuses.
    """
    from garuda.acp.approval_channel import (
        AnswerRefused,
        OwnerGone,
        RequestExpired,
        StaleRequest,
        write_answer,
    )

    refusal = requires_write(ctx, "answering approvals")
    if refusal is not None:
        return refusal
    try:
        session_id = validate_session_ref(match["sid"])
    except ValueError:
        return not_found("No such session.")
    approval_id = match["aid"]
    body = request.json_body()
    if not _APPROVAL_ID.match(approval_id):
        return invalid("Not an approval id.")
    if (not isinstance(body, dict) or not isinstance(body.get("allow"), bool)
            or not isinstance(body.get("digest"), str) or not _DIGEST.match(body["digest"])):
        return invalid("`allow` (true or false) and the request `digest` you were shown are required.")
    directory = ctx.store.session_dir(session_id) / "approvals"
    try:
        write_answer(directory, session_id, approval_id, body["allow"],
                     expect_digest=body["digest"])
    except FileNotFoundError:
        return not_found("No such pending approval.")
    except FileExistsError:
        # One winner: a terminal answer, another tab or an earlier click got there first.
        return error("already_answered", "That approval already has an answer or a decision.",
                     status=409)
    except StaleRequest:
        return error("stale_request", "That request changed since the page loaded; reload it.",
                     status=409)
    except RequestExpired:
        return error(CODE_EXPIRED, "That approval expired and will be denied.", status=410)
    except OwnerGone:
        return error("owner_gone", "The run that asked has exited; no one would act on an answer.",
                     status=410)
    except (AnswerRefused, ValueError) as exc:
        return error("refused", f"The answer was not recorded: {exc}", status=409)
    except OSError as exc:
        # The OS error's text carries the absolute path; keep only its reason (#797).
        return error("refused", "The answer was not recorded: "
                     f"{exc.strerror or type(exc).__name__}", status=409)
    return ok({"session_id": session_id, "approval_id": approval_id, "allow": body["allow"],
               "state": "answer_recorded"})


@route("GET", r"/api/sessions/(?P<sid>[^/]+)/conversation")
def _conversation(request: Request, ctx: DashboardContext, match) -> Response:
    """Models used, lanes and linked sessions for one conversation (F.1)."""
    from garuda.core import conversation
    from garuda.observability.ledger import Ledger

    try:
        session_id = validate_session_ref(match["sid"])
    except ValueError:
        return not_found(f"No session {match['sid']!r}.")
    refusal = meta_refusal(ctx.store, session_id)
    if refusal is not None:
        return refusal
    # Linked sessions come from a listing; one unreadable sibling must not hide the rest.
    store = ListedStore(ctx.store)
    return projected(session_id, lambda: ok(conversation.conversation(
        store, session_id, ledger=Ledger(), queue=_queue_or_none())))


@route("POST", r"/api/sessions/(?P<sid>[^/]+)/cancel")
def _cancel_session(request: Request, ctx: DashboardContext, match) -> Response:
    """Stop a background session: leave the queue, or stop its worker (identity-checked)."""
    from garuda.interfaces.bg_sessions import BackgroundRefused, cancel

    refusal = requires_write(ctx, "stopping a session")
    if refusal is not None:
        return refusal
    try:
        session_id = validate_session_ref(match["sid"])
        message = cancel(ctx.store, session_id, queue=_queue_or_none())
    except (FileNotFoundError, ValueError):
        return not_found(f"No session {match['sid']!r}.")
    except BackgroundRefused as exc:
        return error("not_background", str(exc), status=409)
    return ok({"session_id": session_id, "result": message})


STREAM_MAX_SECONDS = 60.0
STREAM_HEARTBEAT_SECONDS = 15.0
STREAM_POLL_SECONDS = 0.5


def sse_frames(store, session_id: str, offset: int, *, max_seconds: float = STREAM_MAX_SECONDS,
               poll: float = STREAM_POLL_SECONDS, heartbeat: float = STREAM_HEARTBEAT_SECONDS,
               sleep=None, clock=None):
    """Server-sent frames for one session's event log, resumable by byte offset.

    Each event frame's ``id`` is the offset just after its line, so ``Last-Event-ID``
    resumes with the next event: nothing repeats and nothing is skipped. The stream ends
    with an ``end`` frame once the session is finished and a poll makes no progress, and after
    ``max_seconds`` regardless (the client reconnects with its last id)."""
    import time as _time

    from garuda.runtime.session_state import ACTIVE_WORK, effective_state

    sleep = sleep or _time.sleep
    clock = clock or _time.monotonic
    path = store.events_path(session_id)
    started = last_sent = clock()
    try:
        while True:
            previous = offset
            records, offset, malformed = tail_records(path, offset)
            for end, event in records:
                yield f"id: {end}\nevent: event\ndata: {json.dumps(event, default=str)}\n\n".encode()
                last_sent = clock()
            if malformed:
                yield (f"id: {offset}\nevent: skipped\ndata: "
                       f"{json.dumps({'malformed': malformed})}\n\n").encode()
                last_sent = clock()
            if not records:
                try:
                    finished = effective_state(store.load_meta(session_id)).get("work") \
                        not in ACTIVE_WORK
                except (OSError, ValueError):
                    finished = True
                if finished and offset == previous:
                    yield f"id: {offset}\nevent: end\ndata: {{}}\n\n".encode()
                    return
            now = clock()
            if now - started >= max_seconds:
                return
            if now - last_sent >= heartbeat:
                yield b": keep-alive\n\n"
                last_sent = now
            if not records:
                sleep(poll)
    except Exception:
        # A StorageError from a protected record, a failing tail read: logged with its
        # traceback, told to the client as one `error` frame carrying the last good id
        # (so a reconnect resumes there), then a clean end of the response — never a
        # connection dropped mid-frame.
        logger.exception("Dashboard stream for session %s failed", session_id)
        yield sse_error_frame("The live stream failed; it will reconnect.", offset=offset)


def sse_error_frame(message: str, *, offset: int | None = None,
                    code: str = "stream_failed") -> bytes:
    """The ``error`` frame a stream ends with when serving it fails."""
    head = f"id: {offset}\n" if offset is not None else ""
    data = json.dumps({"error": {"code": code, "message": message}})
    return f"{head}event: error\ndata: {data}\n\n".encode()


@route("GET", r"/api/sessions/(?P<sid>[^/]+)/stream")
def _session_stream(request: Request, ctx: DashboardContext, match) -> Response:
    try:
        session_id = validate_session_ref(match["sid"])
    except ValueError:
        return not_found("No such session.")
    if not ctx.store.session_dir(session_id).is_dir():
        return not_found(f"No session {session_id!r}.")
    raw = request.headers.get("last-event-id") or request.first("last_event_id") or "0"
    try:
        offset = int(raw)
    except ValueError:
        return invalid("`Last-Event-ID` must be a byte offset from an earlier frame.")
    if offset < 0:
        return invalid("`Last-Event-ID` must be a byte offset from an earlier frame.")
    return Response(content_type="text/event-stream; charset=utf-8",
                    stream=sse_frames(ctx.store, session_id, offset))


@route("GET", r"/api/memory/proposals")
def _memory_proposals(request: Request, ctx: DashboardContext, _match) -> Response:
    """Pending note proposals, read-only. Accepting happens only at a terminal
    (`garuda memory review`); this route cannot change anything."""
    from garuda.context.notes import ProposalStore

    limit, refusal = _list_limit(request, LIST_LIMIT)
    if refusal is not None:
        return refusal
    try:
        pending = ProposalStore(ctx.store, ctx.workspace).pending()
    except Exception:
        # The store failing is not the request's fault: a 503 with a server-side log.
        logger.warning("Dashboard could not read the memory proposals", exc_info=True)
        return error("proposals_unavailable", "The proposal store could not be read; "
                     "the server log has the details.", status=503)
    return ok({"proposals": [
        {"id": p.id, "scope": p.scope, "text": p.text, "session_id": p.session_id,
         "state": p.state, "created_at": p.created_at} for p in pending[:min(limit, MAX_LIST_LIMIT)]],
        "total": len(pending)})


# --- runs --------------------------------------------------------------------


@route("GET", r"/api/runs")
def _runs(request: Request, ctx: DashboardContext, _match) -> Response:
    limit, refusal = _list_limit(request, reads.DEFAULT_LIMIT)
    if refusal is not None:
        return refusal
    offset = request.int_param("offset", 0)
    if offset is None:
        return invalid("`offset` must be a non-negative integer.")
    return ok(
        reads.list_runs(
            ctx.store,
            limit=limit,
            offset=offset,
            status=request.first("status"),
            agent=request.first("agent"),
            model=request.first("model"),
            query=request.first("q"),
            asked=_asked_sessions(ctx),
        )
    )


def _asked_sessions(ctx: DashboardContext) -> frozenset[str]:
    """Sessions an approval request held only by this dashboard waits on, as the Sessions
    rows count them (``count_on_rows``)."""
    from garuda.interfaces.web.operation_approvals import live_approvals, mark_covered

    return frozenset(ask["session_id"] for ask in mark_covered(ctx, live_approvals(ctx))
                     if not ask.get("covers") and isinstance(ask.get("session_id"), str))


@route("GET", r"/api/runs/(?P<sid>[^/]+)")
def _run_detail(request: Request, ctx: DashboardContext, match) -> Response:
    session_id = _session_ref(match["sid"])

    def build() -> Response:
        payload = reads.read_run(ctx.store, session_id, readers=ctx.readers,
                                 asked=_asked_sessions(ctx))
        return not_found(f"No session {session_id!r}.") if payload is None else ok(payload)

    return projected(session_id, build)


@route("GET", r"/api/runs/(?P<sid>[^/]+)/events")
def _run_events(request: Request, ctx: DashboardContext, match) -> Response:
    """The raw-event escape hatch: a window of the log by index."""
    limit, refusal = _list_limit(request, reads.MAX_EVENT_WINDOW)
    if refusal is not None:
        return refusal
    start = request.int_param("start", 0)
    if start is None:
        return invalid("`start` must be a non-negative integer.")
    payload = reads.read_events(
        ctx.store, _session_ref(match["sid"]), start=start, limit=limit, readers=ctx.readers
    )
    if payload is None:
        return not_found(f"No session {match['sid']!r}.")
    return ok(payload)


@route("GET", r"/api/runs/(?P<sid>[^/]+)/raw")
def _run_raw(request: Request, ctx: DashboardContext, match) -> Response:
    name = request.first("file")
    if name not in reads.RAW_FILES:
        return invalid(f"`file` must be one of {', '.join(reads.RAW_FILES)}; got {name!r}.")
    session_id = _session_ref(match["sid"])
    try:
        size = (ctx.store.session_dir(session_id) / name).stat().st_size
    except OSError:
        size = 0
    if size > MAX_RAW_BYTES:
        # Parsed into memory and re-serialized whole, so a size cap rather than a slice.
        return error("too_large", f"{name} is {size} bytes, over the {MAX_RAW_BYTES}-byte "
                     "limit for showing it here; open it from the session directory.",
                     status=413)
    document = reads.read_raw(ctx.store, session_id, name)
    if document is None:
        return not_found(f"No readable {name} for session {match['sid']!r}.")
    return ok({"file": name, "content": document})


@route("GET", r"/api/runs/(?P<sid>[^/]+)/subagents/(?P<sub>[^/]+)")
def _run_subagent(request: Request, ctx: DashboardContext, match) -> Response:
    """One subagent's own trajectory, nested under the run that invoked it.

    A subagent runs on a **separate** ``EventStore`` — its turns are not interleaved into the
    parent's log, which is what keeps the parent's turn segmentation honest. So it is a
    separate document, addressed by the sub-session id the parent recorded, and read by the
    same reader as everything else.
    """
    payload = reads.read_subagent(ctx.store, _session_ref(match["sid"]),
                                  _session_ref(match["sub"]), readers=ctx.readers)
    if payload is None:
        return not_found(f"No subagent log {match['sub']!r} under session {match['sid']!r}.")
    return ok(payload)


@route("GET", r"/api/runs/(?P<sid>[^/]+)/tail")
def _run_tail(request: Request, ctx: DashboardContext, match) -> Response:
    """One poll of a live run, addressed by **byte** offset.

    Deliberately a different route from ``/events``, which is index-addressed. A cursor
    needs bytes — that is what ``seek`` takes, and re-deriving it from an index would mean
    re-reading the file every poll. A cross-reference needs indices, because that is what
    ``Turn.events`` holds. Serving both from one parameter would make one of the two wrong.
    """
    offset = request.int_param("offset", 0)
    if offset is None:
        return invalid("`offset` must be a non-negative integer.")
    session_id = _session_ref(match["sid"])

    def build() -> Response:
        payload = reads.tail_run(ctx.store, session_id, offset=offset)
        return not_found(f"No session {session_id!r}.") if payload is None else ok(payload)

    return projected(session_id, build)


@route("GET", r"/api/runs/(?P<sid>[^/]+)/buffers")
def _run_buffers(request: Request, ctx: DashboardContext, match) -> Response:
    limit, refusal = _list_limit(request, LIST_LIMIT)
    if refusal is not None:
        return refusal
    buffers = reads.list_buffers(ctx.store, _session_ref(match["sid"]))
    return ok({"buffers": buffers[:min(limit, MAX_LIST_LIMIT)], "total": len(buffers)})


@route("GET", r"/api/runs/(?P<sid>[^/]+)/buffers/(?P<bid>[A-Za-z0-9._-]+)")
def _run_buffer(request: Request, ctx: DashboardContext, match) -> Response:
    payload = reads.read_buffer(ctx.store, _session_ref(match["sid"]), match["bid"])
    if payload is None:
        return not_found(f"No buffer {match['bid']!r}.")
    return ok(payload)


# --- talking to an agent ------------------------------------------------------
#
# Every route below 503s under `--read-only`. The transport gate (Host, Origin on
# state-changing methods, no CORS, token) is unchanged from the read-only surface — but
# from here it is the only thing between a page the developer visits and code running as
# them, which is why the module-level rules W1 (workspace allowlist) and W2 (permission
# ceiling) exist on top of it.


def _live(ctx: DashboardContext, what: str = TALKING) -> Response | None:
    """The write-mode preconditions, in one place."""
    refusal = requires_write(ctx, what)
    if refusal is not None:
        return refusal
    if ctx.live is None or ctx.loop is None:
        return error(
            "unavailable",
            f"{what[:1].upper()}{what[1:]} is enabled but no agent loop is attached to this "
            "dashboard.",
            status=503,
        )
    return None


@route("GET", r"/api/jobs/(?P<job_id>[A-Za-z0-9]+)")
def _job(request: Request, ctx: DashboardContext, match) -> Response:
    refusal = _live(ctx, "following a dashboard job")
    if refusal is not None:
        return refusal
    payload = live_module.call_on_loop(ctx.loop, ctx.live.get_job(match["job_id"]))
    if payload is None:
        return _job_expired(match["job_id"])
    return ok(payload)


@route("POST", r"/api/jobs/(?P<job_id>[A-Za-z0-9]+)/cancel")
def _cancel_job(request: Request, ctx: DashboardContext, match) -> Response:
    refusal = _live(ctx, "stopping a dashboard job")
    if refusal is not None:
        return refusal
    payload = live_module.call_on_loop(ctx.loop, ctx.live.cancel_job(match["job_id"]))
    if payload is None:
        return _job_expired(match["job_id"])
    return ok(payload)


# --- write mode: chat and approvals ------------------------------------------


@route("POST", r"/api/chat")
def _start_chat(request: Request, ctx: DashboardContext, _match) -> Response:
    refusal = _live(ctx)
    if refusal is not None:
        return refusal
    from garuda.interfaces.web.chat_runtimes import RuntimeNotReady

    try:
        spec = live_module.ChatSpec.parse(request.json_body())
        # A harness start that times out is cancelled (its gates run on a worker thread, and
        # nothing exists until they pass), so a 504 never leaves a chat behind.
        payload = live_module.call_on_loop(ctx.loop, ctx.live.start_chat(spec),
                                           cancel_on_timeout=spec.runtime is not None)
    except live_module.ModelCredentialMissing as exc:
        return error(CODE_MODEL_CREDENTIAL_MISSING, str(exc), status=400)
    except RuntimeNotReady as exc:
        # The CLI's own typed code (harness.logged_out, harness.cli_missing, ...): refused
        # before any session, lease or harness process exists.
        return error(exc.code, exc.message, status=400)
    except live_module.SpecError as exc:
        return invalid(str(exc))
    except live_module.WorkspaceBusy as exc:
        return error("workspace_busy", str(exc), status=409)
    except live_module.TooManyChats as exc:
        return error("chat.too_many", str(exc), status=429)
    except TimeoutError:
        return error("unavailable", "The agent loop did not open the chat in time.", status=504)
    return ok(payload, status=201)


@route("GET", r"/api/chat")
def _chats(request: Request, ctx: DashboardContext, _match) -> Response:
    refusal = _live(ctx)
    if refusal is not None:
        return refusal
    return ok(live_module.call_on_loop(ctx.loop, ctx.live.list_chats()))


@route("GET", r"/api/chat/runtimes")
def _chat_runtimes(request: Request, ctx: DashboardContext, _match) -> Response:
    """The Runtimes group of the Chat page's model picker: each external harness with its
    readiness (installed, logged in), its models and the permissions it can honour. Reads
    the shared discovery and the recorded login checks; runs no login check and no prompt.
    Registered before ``/api/chat/<id>``, which would otherwise take ``runtimes`` as an id."""
    refusal = _live(ctx)
    if refusal is not None:
        return refusal
    from garuda.interfaces.web.chat_runtimes import runtime_options

    return ok(runtime_options(ctx))


@route("GET", r"/api/chat/(?P<chat_id>[A-Za-z0-9]+)/transcript")
def _chat_transcript(request: Request, ctx: DashboardContext, match) -> Response:
    """A harness chat's transcript, in the tail shape (``events``, ``offset``,
    ``truncated``): Garuda keeps an external harness's messages only for the open chat."""
    refusal = _live(ctx)
    if refusal is not None:
        return refusal
    offset = request.int_param("offset", 0)
    if offset is None or offset < 0:
        return invalid("`offset` must be a non-negative integer.")
    payload = live_module.call_on_loop(ctx.loop, _transcript(ctx, match["chat_id"], offset))
    if payload is None:
        return not_found(f"No harness chat {match['chat_id']!r}.")
    return ok(payload)


async def _transcript(ctx: DashboardContext, chat_id: str, offset: int):
    return ctx.live.chat_transcript(chat_id, offset)


@route("GET", r"/api/chat/(?P<chat_id>[A-Za-z0-9]+)")
def _chat(request: Request, ctx: DashboardContext, match) -> Response:
    """Also the heartbeat. Any request naming a chat marks it seen, which is what stops the
    reaper denying its pending approvals while someone is still watching."""
    refusal = _live(ctx)
    if refusal is not None:
        return refusal
    payload = live_module.call_on_loop(ctx.loop, ctx.live.touch_chat(match["chat_id"]))
    if payload is None:
        return not_found(f"No chat {match['chat_id']!r}.")
    return ok(payload)


@route("POST", r"/api/chat/(?P<chat_id>[A-Za-z0-9]+)/turn")
def _chat_turn(request: Request, ctx: DashboardContext, match) -> Response:
    refusal = _live(ctx)
    if refusal is not None:
        return refusal
    body = request.json_body()
    if not isinstance(body, dict):
        return invalid("A JSON object body is required.")
    from garuda.interfaces.web.chat_runtimes import RuntimeNotReady

    try:
        # Cancelled on a timeout: a 504'd harness turn is not sent once its gates finish.
        payload = live_module.call_on_loop(
            ctx.loop, ctx.live.chat_turn(match["chat_id"], body.get("task") or ""),
            cancel_on_timeout=True,
        )
    except RuntimeNotReady as exc:
        # A harness chat's next session repeats every start gate: the same typed codes.
        return error(exc.code, exc.message, status=400)
    except live_module.WorkspaceBusy as exc:
        return error("workspace_busy", str(exc), status=409)
    except live_module.BusyError as exc:
        # 409, not 400: the request is well-formed and will succeed when the current turn
        # finishes, which is a different thing for a client to do about it.
        return error("turn_in_flight", str(exc), status=409)
    except live_module.SpecError as exc:
        return invalid(str(exc))
    except TimeoutError:
        return error("unavailable", "The agent loop did not accept the turn in time.", status=504)
    if payload is None:
        return not_found(f"No chat {match['chat_id']!r}.")
    return ok(payload, status=202)


@route("POST", r"/api/chat/(?P<chat_id>[A-Za-z0-9]+)/stop")
def _chat_stop(request: Request, ctx: DashboardContext, match) -> Response:
    """Interrupt the turn in flight without ending the conversation.

    Separate from ``DELETE``: stopping a turn that has gone off the rails is the common
    case, and having to throw away the workspace and the whole conversation to do it would
    make the button useless. Cancellation propagates through ``JobManager`` to the awaiting
    agent loop, and an approval parked at that moment unparks on its own — the handler's
    ``finally`` does it, so there is nothing extra to clean up here.
    """
    refusal = _live(ctx, "stopping a turn")
    if refusal is not None:
        return refusal
    payload = live_module.call_on_loop(ctx.loop, ctx.live.stop_turn(match["chat_id"]))
    if payload is None:
        return not_found(f"No chat {match['chat_id']!r}.")
    return ok(payload)


@route("GET", r"/api/chat/(?P<chat_id>[A-Za-z0-9]+)/sources")
def _chat_sources(request: Request, ctx: DashboardContext, match) -> Response:
    refusal = _live(ctx)
    if refusal is not None:
        return refusal
    payload = live_module.call_on_loop(ctx.loop, ctx.live.list_sources(match["chat_id"]))
    if payload is None:
        return not_found(f"No chat {match['chat_id']!r}.")
    return ok(payload)


@route("POST", r"/api/chat/(?P<chat_id>[A-Za-z0-9]+)/sources")
def _chat_add_source(request: Request, ctx: DashboardContext, match) -> Response:
    """Ground the conversation in a document or a web page.

    Both kinds land as a **file in the chat's workspace**, and the next turn's task names
    them. Nothing here injects text into the model's context directly: the agent already has
    ``read_file``, ``read_pdf`` and ``read_spreadsheet``, and a source it reads with its own
    tools is one it can re-read, quote a line from and cite — where a blob pasted into the
    prompt is a thing it has to hold in context forever whether or not it is relevant.

    A URL is fetched **server-side through the same SSRF-vetted fetcher the ``web_fetch``
    tool uses**, so the dashboard cannot be turned into a proxy for reaching things the
    agent's own tool is not allowed to reach.
    """
    refusal = _live(ctx)
    if refusal is not None:
        return refusal
    body = request.json_body()
    if not isinstance(body, dict):
        return invalid("A JSON object body is required.")
    try:
        payload = live_module.call_on_loop(
            ctx.loop, ctx.live.add_source(match["chat_id"], body), timeout=90.0
        )
    except live_module.SpecError as exc:
        return invalid(str(exc))
    except SourceError as exc:
        # The request was well-formed and the fetch or the decode failed. 502, because the
        # failure is upstream of this dashboard, and the message says which URL.
        return error("source_unavailable", str(exc), status=502)
    except TimeoutError:
        return error("unavailable", "Fetching that source took too long.", status=504)
    if payload is None:
        return not_found(f"No chat {match['chat_id']!r}.")
    return ok(payload, status=201)


@route("DELETE", r"/api/chat/(?P<chat_id>[A-Za-z0-9]+)")
def _close_chat(request: Request, ctx: DashboardContext, match) -> Response:
    refusal = _live(ctx)
    if refusal is not None:
        return refusal
    payload = live_module.call_on_loop(ctx.loop, ctx.live.close_chat(match["chat_id"]))
    if payload is None:
        return not_found(f"No chat {match['chat_id']!r}.")
    return ok(payload)


@route("GET", r"/api/approvals")
def _approvals(request: Request, ctx: DashboardContext, _match) -> Response:
    """Pending asks, and the heartbeat that keeps them alive.

    Polling this *is* the heartbeat: an owner that stops polling has its pending asks denied
    within the grace window. That is what makes closing a tab mid-approval safe rather than
    leaving a run — and its container — wedged for the full timeout.
    """
    refusal = _live(ctx, "answering approvals")
    if refusal is not None:
        return refusal
    owner = request.first("owner")
    if owner:
        ctx.live.approvals.touch(owner)
    # From the broker instance, not the module defaults: a dashboard constructed with
    # different timings would otherwise publish numbers it does not honour, and the client
    # sets its poll interval from these.
    return ok({
        "approvals": ctx.live.approvals.pending(owner),
        # Who settled each recent ask. The engine words every falsy answer as "User denied",
        # so this is the only place a reaper's or a timeout's denial can be told apart.
        "settled": ctx.live.approvals.settled(owner),
        "timeout_seconds": ctx.live.approvals.timeout_seconds,
        "grace_seconds": ctx.live.approvals.grace_seconds,
    })


@route("POST", r"/api/approvals/(?P<ask_id>[A-Za-z0-9]+)")
def _resolve_approval(request: Request, ctx: DashboardContext, match) -> Response:
    refusal = _live(ctx, "answering approvals")
    if refusal is not None:
        return refusal
    body = request.json_body()
    if not isinstance(body, dict) or not isinstance(body.get("approved"), bool):
        return invalid("`approved` must be true or false.")
    if not isinstance(body.get("owner"), str) or not isinstance(body.get("digest"), str):
        return invalid("`owner` and `digest` from the pending approval are required.")
    outcome = ctx.live.approvals.resolve_from_thread(
        match["ask_id"], body["approved"], loop=ctx.loop,
        owner=body["owner"], digest=body["digest"],
    )
    if outcome in ("unknown", "already_resolved"):
        # A settled ask is unparked, so a late second answer finds nothing pending. Say what
        # actually happened to it rather than "no such approval".
        record = ctx.live.approvals.settled_ask(match["ask_id"])
        if record is not None and record["owner"] == body["owner"]:
            return error("already_resolved",
                         f"That approval was already settled: {record['summary']}.",
                         status=409)
    if outcome == "unknown":
        return not_found(f"No pending approval {match['ask_id']!r}.")
    if outcome == "mismatch":
        # Another chat's ask, or a card for an action that is not the one pending.
        return error("approval_mismatch",
                     "That answer does not match the pending approval's owner and request.",
                     status=409)
    if outcome == "already_resolved":
        # Answered by the other tab, the timeout, or the reaper. A 409 rather than a 200,
        # because the caller's answer is not what the agent acted on.
        return error(
            "already_resolved",
            "That approval was already answered — by a timeout, the reaper, or another tab.",
            status=409,
        )
    return ok({"ask_id": match["ask_id"], "approved": body["approved"], "state": outcome})


def _job_expired(job_id: str) -> Response:
    """410, not 404.

    ``JobManager`` cannot distinguish an evicted job from one that never existed, but the
    browser still holds the ``session_id`` it got at submit time and the on-disk session
    lives forever. So the honest answer is "this handle is gone, the run is not" — and the
    UI's response is to switch to ``/api/runs/<session_id>`` rather than show an error.
    Eviction becomes invisible.
    """
    return error(
        "expired",
        f"Job {job_id!r} is no longer held in memory. The run itself is still readable at "
        f"/api/runs/<session_id>.",
        status=410,
    )


# --- runtimes, handoff, diff, recovery (P1.7) --------------------------------------


@route("GET", r"/api/runtimes")
def _runtimes(request: Request, ctx: DashboardContext, _match) -> Response:
    from garuda.interfaces.web.runtimes import (
        list_runtimes,
        login_checks,
        registry_from_context,
        with_login_actions,
        with_login_checks,
    )

    workspace = str(ctx.workspace)
    registry = registry_from_context(ctx.extra, workspace)
    entries = list_runtimes(registry=registry, memo=ctx.discovery)
    return ok(with_login_actions(with_login_checks(entries, login_checks(ctx.extra, workspace)),
                                 registry))


def _no_record(ctx: DashboardContext, session_id: str) -> bool:
    """No such session: a typo, said so instead of the missing file's error and path."""
    return not (ctx.store.session_dir(session_id) / "meta.json").exists()


def _usage_range(request: Request):
    name = request.first("range", "7d")
    if name not in ("24h", "7d", "30d"):
        return None
    return name


@route("GET", r"/api/usage")
def _usage(request: Request, ctx: DashboardContext, _match) -> Response:
    """Ledger statistics for a rolling UTC window; a report, never a routing input (F.3)."""
    import time as _time

    from garuda.core import usage_stats
    from garuda.interfaces.web import usage_limits
    from garuda.interfaces.web.overview import active_sessions
    from garuda.observability import reported_baseline, reported_cost, usage_overview
    from garuda.observability.ledger import Ledger

    name = _usage_range(request)
    if name is None:
        return invalid("`range` must be 24h, 7d or 30d.")
    now = _time.time()
    from garuda.core.project_aliases import verified_aliases
    from garuda.core.project_identity import ProjectIdentityError

    try:
        aliases = verified_aliases(ctx.store.root)
    except ProjectIdentityError:
        return invalid("Project identity recovery cannot be verified; usage grouping is unavailable.")
    ledger = Ledger()
    records, earlier = reported_baseline.read(ledger, now - 31 * 86400)
    metas = ctx.store.list_sessions(limit=None, unreadable=[])
    lost = reported_baseline.lost_starts(metas, ledger)
    payload = usage_stats.stats(records, name, now, project_aliases=aliases)
    # The harnesses' own cost figures, beside the metered cost and never in it (#1271).
    reported = payload["reported_cost"] = reported_cost.report(
        earlier + records, *usage_stats.window(name, now), project_aliases=aliases, lost=lost)
    _name_projects(payload["by_project"] + reported["by_project"], metas, aliases)
    # What the page shows at a glance (#1272).
    payload["overview"] = usage_overview.overview(
        earlier + records, *usage_stats.window(name, now), lost=lost)
    payload["active_sessions"] = active_sessions(metas)
    payload["limits"] = usage_limits.limits(records, _recorded_logins(ctx), now=now)
    payload["ledger_empty"] = not ledger.has_records()
    return ok(annotate_usage_unknowns(payload, records, name, now, project_aliases=aliases))


def _recorded_logins(ctx: DashboardContext) -> dict[str, dict]:
    """The recorded login checks; none when the runtime settings cannot be read, which the
    Setup page reports and which must not hide the ledger."""
    from garuda.interfaces.web.runtimes import login_checks

    try:
        return login_checks(ctx.extra, str(ctx.workspace))
    except Exception:
        logger.warning("login checks unavailable for the usage page", exc_info=True)
        return {}


@route("GET", r"/api/usage/history")
def _usage_history(request: Request, ctx: DashboardContext, _match) -> Response:
    """All-time figures over what the ledger keeps, with the date it begins (#1272)."""
    from garuda.observability.usage_history import history

    return ok(history().figures())


@route("GET", r"/api/today")
def _today(request: Request, ctx: DashboardContext, _match) -> Response:
    """What finished, and the tokens and cost recorded, since the reader's day began (#1269)."""
    import time as _time

    from garuda.interfaces.web.today import today, valid_since
    from garuda.observability import reported_baseline
    from garuda.observability.ledger import Ledger

    now = _time.time()
    since = valid_since(request.first("since"), now)
    if since is None:
        return invalid("`since` must be when your day began, in epoch seconds, at most 27 hours ago.")
    unreadable: list[str] = []
    metas = ctx.store.list_sessions(limit=None, unreadable=unreadable)
    ledger = Ledger()
    records, earlier = reported_baseline.read(ledger, now - 31 * 86400)
    lost = reported_baseline.lost_starts(metas, ledger)
    payload = projecting_all(
        lambda chunk: today(chunk, records, since, now, earlier=earlier, lost=lost), metas, unreadable)
    return ok({**payload, "unreadable_sessions": unreadable_report(unreadable)})


def _name_projects(rows: list[dict], metas: list[dict], aliases: dict[str, str]) -> None:
    """Add each project's folder name (``project``), from the sessions recorded in it.

    The name only, never the path; two projects of one name keep a piece of their id, and a
    project no readable session names keeps its opaque id alone (``None``)."""
    from collections import Counter

    wanted = {row["project_id"] for row in rows}
    names: dict[str, str] = {}
    for meta in metas if wanted - {"unknown"} else []:
        project, path = meta.get("project_id"), meta.get("project_path")
        if isinstance(project, str) and isinstance(path, str) and Path(path).name:
            names.setdefault(aliases.get(project, project), Path(path).name)
    shared = Counter(names[p] for p in wanted if p in names)
    for row in rows:
        name = names.get(row["project_id"])
        row["project"] = f"{name} ({row['project_id'][:9]})" if shared[name] > 1 else name


_TOKEN_KEYS = ("input_tokens", "output_tokens", "total_tokens")


def _tokens_state(row: dict, missing_row: dict | None) -> None:
    counted = (row.get("native_calls") or 0) + (row.get("acp_turns") or 0)
    missing = ((missing_row.get("native_calls") or 0) + (missing_row.get("acp_turns") or 0)
               if missing_row else 0)
    row["tokens_unknown"] = missing
    row["tokens_state"] = ("none" if not counted else "unknown" if missing >= counted
                           else "partial" if missing else "known")


def annotate_usage_unknowns(payload: dict, records: list[dict], range_name: str, now: float,
                            *, project_aliases=None) -> dict:
    """Say which token sums are unknown rather than zero, and what ACP usage exists.

    ``usage_stats`` sums ``input/output/total_tokens`` with ``or 0``, so a range whose calls
    recorded no token counts reads "0 tokens". The same statistics over only the counted
    records that carry no token field at all give, row for row, how many of each row's
    units are unknown; every row gets ``tokens_state`` (none/unknown/partial/known).

    ACP usage is recorded as adapter snapshots (running figures, never summed), and per turn
    only for an adapter version proved to report per turn (``observability.acp_usage.PROVED``).
    ``acp_reports`` counts the snapshots and the sessions that sent them, so the page can say
    what it does not meter instead of "0".
    """
    from garuda.core import usage_stats

    start, end = usage_stats.window(range_name, now)
    blank = [r for r in records if r.get("kind") in ("native_model_call", "acp_usage_delta")
             and all(r.get(k) is None for k in _TOKEN_KEYS)]
    missing = usage_stats.stats(blank, range_name, now, project_aliases=project_aliases)
    _tokens_state(payload["measures"], missing["measures"])
    keyed = {"harness_model": lambda r: (r.get("harness"), r.get("model")),
             "daily": lambda r: r.get("date"), "by_role": lambda r: r.get("role"),
             "by_origin": lambda r: r.get("origin"), "by_project": lambda r: r.get("project_id")}
    for table, key in keyed.items():
        index = {key(r): r for r in missing.get(table) or []}
        for row in payload.get(table) or []:
            _tokens_state(row, index.get(key(row)))
    snapshots = [r for r in records if r.get("kind") == "acp_usage_snapshot"
                 and isinstance(r.get("time"), (int, float)) and start <= r["time"] < end]
    payload["acp_reports"] = {
        "snapshots": len(snapshots),
        "sessions": len({r.get("session_id") for r in snapshots if r.get("session_id")}),
        "per_turn_metered": bool(payload["measures"].get("acp_turns")),
        "note": "external harnesses' usage reports are adapter snapshots (running figures); "
                "Garuda does not meter them per turn until an adapter version is proved",
        "turn_tokens_note": "a turn's tokens are those of the harness's main agent: work of its "
                            "own subagents is in the reported cost but not in these counts",
    }
    return payload


@route("GET", r"/api/usage/export")
def _usage_export(request: Request, ctx: DashboardContext, _match) -> Response:
    import time as _time

    from garuda.core import usage_stats
    from garuda.observability.ledger import Ledger

    name = _usage_range(request)
    fmt = request.first("format", "json")
    if name is None or fmt not in ("csv", "json"):
        return invalid("`range` must be 24h, 7d or 30d and `format` csv or json.")
    now = _time.time()
    rows = usage_stats.export_rows(list(Ledger().records(since=now - 31 * 86400)), name, now)
    body = usage_stats.export_csv(rows) if fmt == "csv" else usage_stats.export_json(rows)
    return Response(
        body=body.encode("utf-8"),
        content_type="text/csv; charset=utf-8" if fmt == "csv"
        else "application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="garuda-usage-{name}.{fmt}"'})


@route("GET", r"/api/setup")
def _setup(request: Request, ctx: DashboardContext, _match) -> Response:
    """Diagnostics, effective-config provenance, roles and flows (F.4). Read-only."""
    from garuda.core import setup_view
    from garuda.interfaces.web.providers import annotate_setup_logins
    from garuda.interfaces.web.runtimes import login_checks

    workspace = str(ctx.workspace)
    # The same recorded login reading the Runtimes and Providers pages show, with its age.
    payload = setup_view.setup(workspace)
    return ok(annotate_setup_logins(payload, login_checks(ctx.extra, workspace)))


@route("GET", r"/api/providers")
def _providers(request: Request, ctx: DashboardContext, _match) -> Response:
    """One card per harness and per API provider: limits with their source and time,
    observed use "through Garuda only". Reads records; starts nothing."""
    from garuda.interfaces.web import providers
    from garuda.interfaces.web.runtimes import list_runtimes, registry_from_context, with_login_actions

    registry = registry_from_context(ctx.extra, str(ctx.workspace))
    # Copies: the login commands (Home's Log in button) must not reach the memoized records.
    entries = with_login_actions(
        [dict(e) for e in list_runtimes(registry=registry, memo=ctx.discovery)], registry)
    payload = providers.cards(entries, {m.runtime_id: m for m in registry.manifests})
    payload["native_models"] = providers.native_models(
        default_model=ctx.live.default_model if ctx.live else None)
    return ok(payload)


@route("GET", r"/api/connections")
def _connections(request: Request, ctx: DashboardContext, _match) -> Response:
    """One card per subscription or harness: signed in or not, limits, how to log in and out,
    how to install it, who uses it. Reads records; runs no login check."""
    from garuda.interfaces.web.connections import connections

    return ok(connections(ctx))


@route("POST", r"/api/providers/refresh")
def _providers_refresh(request: Request, ctx: DashboardContext, _match) -> Response:
    """Re-run the documented status reads (login check, proved limit read). No prompt."""
    from garuda.interfaces.web import providers

    refusal = requires_write(ctx, "refreshing provider status")
    if refusal is not None:
        return refusal
    # An explicit refresh never answers from the shared discovery.
    ctx.discovery.forget()
    return ok(providers.refresh(str(ctx.workspace), extra=ctx.extra))


@route("GET", r"/api/runtimes/(?P<rid>[A-Za-z0-9._-]+)")
def _runtime_detail(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web.runtimes import (
        inspect_runtime,
        login_checks,
        registry_from_context,
        with_login_actions,
    )

    workspace = str(ctx.workspace)
    payload = inspect_runtime(None, match["rid"], workspace=workspace, extra=ctx.extra,
                              memo=ctx.discovery, checks=login_checks(ctx.extra, workspace))
    if payload is None:
        return not_found(f"No runtime {match['rid']!r}.")
    return ok(with_login_actions([payload], registry_from_context(ctx.extra, workspace))[0])


# --- runtime login: the harness's own documented login command, run for the user ------
#
# Write mode plus the request gate every route already passed (loopback Host, same-origin
# Origin, the capability token): the same authority as every other mutating dashboard
# action. The browser names a runtime id and nothing else; the command is the trusted
# manifest's `login.argv` / `login.logout_argv` / `login.device_argv` (runtime_login.py).

_LOGIN_ID = re.compile(r"[0-9a-f]{32}\Z")


def _logins(ctx: DashboardContext):
    if ctx.logins is None:
        from garuda.interfaces.web.runtime_login import LoginManager

        # A finished login makes the shared discovery stale: the row must re-read.
        ctx.logins = LoginManager(on_finish=lambda _rid: ctx.discovery.forget())
    return ctx.logins


def _login_refusal(exc) -> Response:
    return error(exc.code, str(exc), status=exc.status)


def _login_body(request: Request) -> tuple[dict, Response | None]:
    body = request.json_body()
    if not isinstance(body, dict):
        return {}, invalid("The request body must be a JSON object.")
    login_id = body.get("login_id")
    if not isinstance(login_id, str) or not _LOGIN_ID.match(login_id):
        return body, invalid("`login_id` from the running login is required.")
    return body, None


@route("POST", r"/api/runtimes/(?P<rid>[A-Za-z0-9._-]+)/login")
def _runtime_login_start(request: Request, ctx: DashboardContext, match) -> Response:
    """Run the runtime's documented login (or logout) command under a dashboard terminal.

    A logout while unfinished work uses the harness is refused with that work named, until
    the body says ``while_running: true``: the page asks again, with the names in the question."""
    from garuda.interfaces.web.runtime_login import LoginRefused
    from garuda.interfaces.web.runtimes import registry_from_context

    refusal = requires_write(ctx, "logging in to a runtime")
    if refusal is not None:
        return refusal
    body = request.json_body()
    if not isinstance(body, dict) or set(body) - {"action", "while_running"} \
            or not isinstance(body.get("while_running", False), bool):
        return invalid("The body may carry only `action` (login, logout or device-login) and "
                       "`while_running` (true or false).")
    action = body.get("action", "login")
    registry = registry_from_context(ctx.extra, str(ctx.workspace))
    manifest = next((m for m in registry.manifests if m.runtime_id == match["rid"]), None)
    if manifest is None:
        return not_found(f"No runtime {match['rid']!r}.")
    if manifest.runtime_id in registry.disabled_ids:
        return error("runtime_disabled",
                     f"{manifest.runtime_id} is disabled in your global settings "
                     "(disabled_runtimes); enable it there to log in or out from here.", status=409)
    if action == "logout" and not body.get("while_running", False):
        from garuda.interfaces.web.connections import in_use

        busy = in_use(ctx, manifest.runtime_id)
        if busy:
            names = ", ".join(sorted({run["name"] for run in busy})[:5])
            return error("runtime_in_use",
                         f"{manifest.runtime_id} is in use by {names}. Logging out can make that "
                         "work fail.", status=409)
    try:
        return ok(_logins(ctx).start(manifest, action), status=201)
    except LoginRefused as exc:
        return _login_refusal(exc)


@route("GET", r"/api/runtimes/(?P<rid>[A-Za-z0-9._-]+)/login")
def _runtime_login_status(request: Request, ctx: DashboardContext, match) -> Response:
    """The login's state and redacted transcript; polling it keeps the login alive."""
    from garuda.interfaces.web.runtime_login import LoginRefused

    refusal = requires_write(ctx, "logging in to a runtime")
    if refusal is not None:
        return refusal
    login_id = request.first("login_id")
    if login_id is not None and not _LOGIN_ID.match(login_id):
        return invalid("`login_id` is malformed.")
    try:
        return ok(_logins(ctx).status(match["rid"], login_id))
    except LoginRefused as exc:
        return _login_refusal(exc)


@route("POST", r"/api/runtimes/(?P<rid>[A-Za-z0-9._-]+)/login/input")
def _runtime_login_input(request: Request, ctx: DashboardContext, match) -> Response:
    """The user's answer to the login command: exactly one of `text` (a typed line),
    `choose` (an option of the menu on its screen) or `search` (that menu's filter)."""
    from garuda.interfaces.web.runtime_login import LoginRefused

    refusal = requires_write(ctx, "logging in to a runtime")
    if refusal is not None:
        return refusal
    body, bad = _login_body(request)
    if bad is not None:
        return bad
    try:
        logins = _logins(ctx)
        send = {"text": logins.send_input, "choose": logins.choose, "search": logins.search}
        given = set(body) - {"login_id"}
        if len(given) != 1 or not given <= set(send):
            return invalid("Send exactly one of `text`, `choose` or `search`.")
        answer = given.pop()
        return ok(send[answer](match["rid"], body["login_id"], body[answer]))
    except LoginRefused as exc:
        return _login_refusal(exc)


@route("POST", r"/api/runtimes/(?P<rid>[A-Za-z0-9._-]+)/login/cancel")
def _runtime_login_cancel(request: Request, ctx: DashboardContext, match) -> Response:
    """Kill the login command's whole process group."""
    from garuda.interfaces.web.runtime_login import LoginRefused

    refusal = requires_write(ctx, "logging in to a runtime")
    if refusal is not None:
        return refusal
    body, bad = _login_body(request)
    if bad is not None:
        return bad
    try:
        return ok(_logins(ctx).cancel(match["rid"], body["login_id"]))
    except LoginRefused as exc:
        return _login_refusal(exc)


@route("GET", r"/api/runs/(?P<sid>[^/]+)/handoff")
def _handoff_preview(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web.runtimes import handoff_preview, registry_from_context

    session_id = _session_ref(match["sid"])
    target = request.first("to")
    if not target:
        return invalid("`to` query parameter is required.")
    if _no_record(ctx, session_id):
        return not_found(f"No session {session_id!r}.")
    try:
        return ok(
            handoff_preview(
                ctx.store,
                session_id,
                target,
                registry=registry_from_context(ctx.extra, str(ctx.workspace)),
            )
        )
    except RegistryError as exc:
        return not_found(f"Cannot hand off to {target!r}: {exc}")
    except (OSError, ValueError) as exc:
        return not_found(f"No readable session {session_id!r}: {exc}")


@route("POST", r"/api/runs/(?P<sid>[^/]+)/handoff")
def _handoff_prepare(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web.runtimes import handoff_prepare, registry_from_context

    refusal = requires_write(ctx, "preparing a handoff")
    if refusal is not None:
        return refusal
    session_id = _session_ref(match["sid"])
    body = request.json_body()
    target = body.get("target") if isinstance(body, dict) else None
    if not target or not isinstance(target, str):
        return invalid("JSON body `target` is required.")
    if _no_record(ctx, session_id):
        return not_found(f"No session {session_id!r}.")
    try:
        return ok(
            handoff_prepare(
                ctx.store,
                session_id,
                target,
                registry=registry_from_context(ctx.extra, str(ctx.workspace)),
            )
        )
    except (OSError, ValueError, RegistryError) as exc:
        return not_found(f"Cannot prepare handoff for {session_id!r}: {exc}")


@route("GET", r"/api/runs/(?P<sid>[^/]+)/diff")
def _run_diff(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web.runtimes import diff_timeline
    from garuda.workspace.diff import DiffError

    session_id = _session_ref(match["sid"])
    if _no_record(ctx, session_id):
        return not_found(f"No session {session_id!r}.")
    try:
        return ok(diff_timeline(ctx.store, session_id))
    except (DiffError, OSError, ValueError) as exc:
        return not_found(f"No readable session {session_id!r}: {exc}")


@route("GET", r"/api/runs/(?P<sid>[^/]+)/recover")
def _recover_preview(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web.runtimes import recover_report

    session_id = _session_ref(match["sid"])
    return ok(recover_report(ctx.store, session_id))


@route("POST", r"/api/runs/(?P<sid>[^/]+)/recover")
def _recover_run(request: Request, ctx: DashboardContext, match) -> Response:
    from garuda.interfaces.web.runtimes import recover_report

    refusal = requires_write(ctx, "recovering a run")
    if refusal is not None:
        return refusal
    session_id = _session_ref(match["sid"])
    return ok(recover_report(ctx.store, session_id, run=True))
