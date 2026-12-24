"""Talking to an agent from the browser: conversations, grounding, cancellation.

**What changes from the read-only surface to here, stated plainly: reading runs discloses
information; this executes attacker-chosen code as the invoking user.** The Host allowlist,
the Origin check on state-changing methods, the absent CORS header and the token are the same
four defenses as before, but from this module on they are the only thing between a page the
developer happens to visit and arbitrary code running with their git and cloud credentials.
That is why the two rules below exist on top of the transport gate — and why they, not the
``--read-only`` switch, are what actually bounds the risk.

**W1 — the workspace comes from a server allowlist, referenced by index.** A free-form
``workspace`` string is arbitrary-filesystem-write by design: the agent's whole job is to
edit files in the directory it is given. The default allowlist is the single directory the
dashboard was started in.

**W2 — the server holds a permission ceiling, default ``smart``.** A request may ask for a
posture at least as strict as the ceiling and no looser, so ``yolo`` from a browser is
refused unless the operator started the dashboard with ``--max-permission yolo``. Same
reasoning as ``core/modes.py``'s ``FORCED_FIELDS``: a safety posture the caller can opt out
of is not a posture.

**W3 — the server holds a workspace-kind floor.** ``--web-workspace-kind`` works like the
ceiling, from the other side: a request may ask for the operator's kind or a more confined one
(``docker`` is the most confined) and is refused otherwise, so ``{"workspace_kind": "local"}``
from a browser cannot take a ``docker`` dashboard's conversation out of its container.

A turn is not reimplemented either: it is ``cli.py``'s chat loop with the 50 ms polling
deleted, because the browser polls the event log instead. ``JobManager`` owns concurrency,
cancellation and retention, which is what makes stopping a turn a two-line method.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from garuda.core.events import EventStore
from garuda.core.sessions import SessionStore
from garuda.interfaces.jobs import Job, JobManager
from garuda.interfaces.session_service import ConversationRecord
from garuda.interfaces.web import grounding
from garuda.interfaces.web.approvals import DECIDED_BY_CANCEL, ApprovalBroker
from garuda.model.config import ConfigError
from garuda.model.streaming import CHILD_CALL_END, PARENT_CLEARS_CHILDREN
from garuda.runtime.strict_store import StorageError

logger = logging.getLogger(__name__)

#: Strictest first. A request may name any mode with a rank at or below the ceiling.
PERMISSION_RANK = {"readonly": 0, "smart": 1, "auto": 2, "yolo": 3}

#: The default ceiling. `smart` still asks before anything destructive, which is the
#: posture that makes a browser-launched run recoverable.
DEFAULT_MAX_PERMISSION = "smart"

#: Least confined first; ``local`` and ``tmux`` both run as the user on the host. A request
#: may name the operator's own kind or one ranked strictly higher. ``remote`` is absent on
#: purpose: it is another Docker daemon, chosen by the environment rather than by a rank, so
#: a request may name it only on a dashboard started with it.
WORKSPACE_CONFINEMENT = {"local": 0, "tmux": 0, "sandbox": 1, "docker": 2}

#: How long an HTTP thread waits for the agent loop to accept a request. Submitting a job
#: is fast (it creates a task and returns); a timeout here means the loop is wedged, and a
#: 504 is a better answer than a hung connection.
LOOP_CALL_TIMEOUT = 30.0

MAX_TASK_CHARS = 20_000
TASK_TOO_LONG = (f"The message (`task`) must be at most {MAX_TASK_CHARS:,} characters. "
                 "Add long text as a source file instead.")
#: How much of a chat's newest message its approval row repeats.
MAX_LISTED_MESSAGE_CHARS = 200
MAX_PREVIEW_CHARS = 4_000
MAX_CHILD_PREVIEW_CHARS = 1_000
MAX_CHILD_PREVIEWS = 4
CHILD_LABEL_CHARS = 64


class WorkspaceBusy(Exception):
    """The chat's workspace is held by another session (or its runtime is full)."""


class SpecError(ValueError):
    """A bad request. Surfaces as a 400 with the message."""


class ModelCredentialMissing(SpecError):
    """The chat's model has no usable credential (``model.credential_missing``).

    Raised by ``start_chat`` before any session, lease or environment exists, so a chat
    whose first turn could only fail with a provider 401 is never opened."""


class BusyError(RuntimeError):
    """A turn is already in flight for this chat. Surfaces as a 409."""


class TooManyChats(RuntimeError):
    """The dashboard already holds ``MAX_RUNTIME_CHATS`` harness chats. Surfaces as a 429."""


@dataclass
class ChatSpec:
    """One validated request to open a conversation.

    No ``task``: a chat is opened empty and fed turns afterwards. It used to carry one,
    because the same type validated the (now removed) one-off run launcher, and the chat
    route passed a placeholder string that reached nothing.
    """

    agent: str | None = None
    model: str | None = None
    mode: str | None = None
    permission_mode: str | None = None
    #: Index into the server's workspace allowlist. Never a path.
    workspace: int = 0
    workspace_kind: str | None = None
    #: An external harness to chat with (``claude``, ``codex``, ...) instead of Garuda's
    #: own loop; ``model`` is then that harness's model id, or None for its default.
    runtime: str | None = None

    @classmethod
    def parse(cls, payload: Any) -> "ChatSpec":
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise SpecError("A JSON object body is required.")

        workspace = payload.get("workspace", 0)
        if isinstance(workspace, bool) or not isinstance(workspace, (int, str)):
            raise SpecError("`workspace` must be an index into the configured workspaces.")
        try:
            workspace_index = int(workspace)
        except (TypeError, ValueError):
            # Names the actual failure: a caller sending a path is not making a typo, they
            # are expecting an interface this deliberately does not have.
            raise SpecError(
                "`workspace` must be an index into the configured workspaces, not a path. "
                "GET /api/config lists them."
            ) from None

        model = _optional_str(payload.get("model"), "model")
        refusal = chat_model_refusal(model) if model else None
        if refusal:
            raise SpecError(refusal)
        runtime = _optional_str(payload.get("runtime"), "runtime")
        if runtime == "native":
            runtime = None
        if runtime is not None:
            from garuda.interfaces.web.chat_runtimes import MODEL_ID, RUNTIME_ID

            if not RUNTIME_ID.match(runtime):
                raise SpecError("`runtime` must be a runtime id; GET /api/chat/runtimes lists them.")
            if model is not None and not MODEL_ID.match(model):
                raise SpecError("`model` must be one of the harness's model ids.")
        return cls(
            agent=_optional_str(payload.get("agent"), "agent"),
            model=model,
            mode=_optional_str(payload.get("mode"), "mode"),
            permission_mode=_optional_str(payload.get("permission_mode"), "permission_mode"),
            workspace=workspace_index,
            workspace_kind=_optional_str(payload.get("workspace_kind"), "workspace_kind"),
            runtime=runtime,
        )


def chat_model_refusal(model: str) -> str | None:
    """Why a dashboard chat cannot run ``model``, or ``None`` when it can.

    A chat runs Garuda's own model loop. Session records also carry ``flow`` (a flow parent)
    and ``acp:<harness>[/<model>]`` (an external coding agent), which that loop cannot call:
    accepted, they failed only at the first turn with a provider error."""
    if model == "flow":
        return "`flow` is a flow session, not a model. Start a flow from the Flows page."
    if model.startswith("acp:"):
        return (f"`{model}` is an external coding agent, not a model of Garuda's own loop. "
                "Pick it under Runtimes in the Model list (the request's `runtime` field), "
                "or run it as a role from Starters or Flows.")
    return None


def _optional_str(value: Any, name: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise SpecError(f"`{name}` must be a string.")
    return value


@dataclass
class LiveRuns:
    """Owns the job queue and the two write-mode rules.

    Constructed on the asyncio loop that will run the agents, and every method that
    touches the loop is a coroutine — the HTTP thread reaches them through
    ``call_on_loop`` rather than touching a task or a future directly.
    """

    loop: asyncio.AbstractEventLoop
    store: SessionStore
    #: W1: the only directories a browser conversation may be given.
    workspaces: tuple[Path, ...] = ()
    #: W2: the loosest posture a request may ask for.
    max_permission: str = DEFAULT_MAX_PERMISSION
    #: `--web-model`: the model a chat that names none runs. None (the default) leaves
    #: the choice to the model bindings and then the built-in, as `garuda run` does.
    default_model: str | None = None
    default_agent: str = "build"
    #: H.8: the agent names a request may select (None: any the operator defines). A
    #: request names an agent; it never supplies a definition.
    allowed_agents: list[str] | None = None
    agents_dir: Path | None = None
    workspace_kind: str = "local"
    docker_image: str | None = None
    jobs: JobManager = field(default_factory=JobManager)
    approvals: ApprovalBroker = field(default_factory=ApprovalBroker)
    chats: dict[str, "LiveChat"] = field(default_factory=dict)
    #: A closed tab never sends DELETE, and an abandoned chat holds a container.
    chat_idle_seconds: float = 1800.0
    reap_interval_seconds: float = 10.0
    _reaper: Any = None

    # -- W1 and W2 ------------------------------------------------------------

    def resolve_workspace(self, index: int) -> Path:
        if not self.workspaces:
            raise SpecError("No workspaces are configured for this dashboard.")
        if index < 0 or index >= len(self.workspaces):
            raise SpecError(
                f"`workspace` must be 0–{len(self.workspaces) - 1}; got {index}."
            )
        return self.workspaces[index]

    def clamp_permission(self, requested: str | None) -> str:
        """The posture to run with, refusing anything looser than the ceiling.

        Refuses rather than silently clamping. A caller who asked for ``yolo`` and
        quietly got ``smart`` would see approval prompts they did not expect and blame
        the harness; being told the ceiling exists is the useful answer.
        """
        ceiling = PERMISSION_RANK.get(self.max_permission, PERMISSION_RANK[DEFAULT_MAX_PERMISSION])
        if requested is None:
            # Not the ceiling itself: a run should be as strict as the operator's
            # default allows, and the ceiling is a maximum, not a target.
            return self.max_permission
        rank = PERMISSION_RANK.get(requested)
        if rank is None:
            raise SpecError(
                f"`permission_mode` must be one of {', '.join(PERMISSION_RANK)}."
            )
        if rank > ceiling:
            raise SpecError(
                f"`permission_mode` {requested!r} is looser than this dashboard's ceiling "
                f"({self.max_permission!r}). Relaunch with "
                f"`garuda web --max-permission {requested}` to allow it."
            )
        return requested

    def allowed_workspace_kinds(self) -> list[str]:
        """W3: the kinds a request may name, the operator's own and every more confined one."""
        floor = WORKSPACE_CONFINEMENT.get(self.workspace_kind)
        if floor is None:
            return [self.workspace_kind]
        return [self.workspace_kind] + [
            kind for kind, rank in WORKSPACE_CONFINEMENT.items()
            if rank > floor and kind != self.workspace_kind]

    def clamp_workspace_kind(self, requested: str | None) -> str:
        """The workspace kind to run in, refusing anything less confined than the floor.

        Refuses rather than silently keeping the floor, as ``clamp_permission`` does: a
        caller who asked for ``local`` and quietly got a container would misread every path
        and process it saw.
        """
        if requested is None or requested == self.workspace_kind:
            return self.workspace_kind
        from garuda.workspace.factory import WORKSPACE_KINDS

        if requested not in WORKSPACE_KINDS:
            raise SpecError(f"`workspace_kind` must be one of {', '.join(WORKSPACE_KINDS)}.")
        allowed = self.allowed_workspace_kinds()
        if requested not in allowed:
            raise SpecError(
                f"`workspace_kind` {requested!r} is less confined than this dashboard's "
                f"workspace kind ({self.workspace_kind!r}); a request may ask for "
                f"{' or '.join(repr(kind) for kind in allowed)}. Relaunch with "
                f"`garuda web --web-workspace-kind {requested}` to allow it."
            )
        return requested

    # -- inspecting and cancelling -------------------------------------------

    def job_payload(self, job: Job) -> dict[str, Any]:
        return {
            "job_id": job.id,
            "session_id": job.session_id,
            "task": job.task,
            "state": job.state.value,
            "done": job.done,
            "error": job.error,
            "success": job.success,
            "turns": job.result.turns if job.result else None,
        }

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return self.job_payload(job) if job else None

    async def cancel_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        cancelling = self.jobs.cancel(job_id)
        if cancelling:
            for chat in self.chats.values():
                if chat.job_id == job_id:
                    chat.reset_preview()
        return {**self.job_payload(job), "cancelling": cancelling}

    # -- chat -----------------------------------------------------------------

    async def start_chat(self, spec: ChatSpec) -> dict[str, Any]:
        """Open a conversation. One workspace and one environment for its whole life, as
        ``cli.py`` does — a chat that rebuilt its container per turn would lose every file
        it wrote."""
        if spec.runtime is not None:
            return await self._start_runtime_chat(spec)
        from garuda.interfaces.runner import resolve_environment
        from garuda.interfaces.session import AgentSession

        workspace = self.resolve_workspace(spec.workspace)
        permission_mode = self.clamp_permission(spec.permission_mode)
        workspace_kind = self.clamp_workspace_kind(spec.workspace_kind)
        chat_id = uuid.uuid4().hex
        # A named model is honored exactly, the built-in default's string included;
        # None resolves through the bindings. What is recorded is what resolution chose.
        requested = spec.model or self.default_model
        agent = spec.agent or self.default_agent
        if self.allowed_agents is not None:
            from garuda.agents.selection import check_named

            try:
                check_named(agent, workspace=str(workspace), agents_dirs=self.agents_dir,
                            allowed=self.allowed_agents, ceiling=self.max_permission)
            except ConfigError as exc:
                raise SpecError(str(exc)) from exc

        # The handler needs the session's own event store to recover structured tool
        # arguments, but `AgentSession.create` takes the handler and creates the store. A
        # lazy provider closes that ordering gap without reaching into private state.
        holder: dict[str, EventStore] = {}
        from garuda.agents.resolve import AgentNotFound
        from garuda.model.credentials import MissingCredentialError

        try:
            session = await AgentSession.create(
                agent_name=agent,
                model=requested,
                workspace=str(workspace),
                agents_dir=self.agents_dir,
                mode=spec.mode,
                permission_mode=permission_mode,
                approval_handler=self.approvals.make_handler(chat_id, lambda: holder.get("events")),
                workspace_kind=workspace_kind,
            )
        except MissingCredentialError as exc:
            # The shared model factory refuses before building a client: no request was
            # sent and nothing was opened. Typed, so the Chat page can say what to do.
            raise ModelCredentialMissing(str(exc)) from exc
        except (AgentNotFound, ConfigError) as exc:
            # An unknown or malformed agent name: refused before any session,
            # lease or environment exists, as a 400 rather than a 500.
            raise SpecError(str(exc)) from exc
        holder["events"] = session.events
        # A conversation: a plain reply answers the user and ends the turn (no nudge).
        session.config.reply_ends_turn = True
        # The model the chat calls, as `garuda run` and `garuda chat` record it: the
        # request resolved through the bindings and aliases, not the request itself.
        # Recording the request said `openrouter/...` for a chat a local model answered.
        from garuda.model.factory import safe_model_identity

        model = safe_model_identity(session.model)
        # One session lifecycle with `garuda run`, `garuda chat` and the SDK
        # (B.6), held for the chat's whole life: capacity and the workspace
        # lease, then the session record, the baseline, the approval broker
        # and the environment. A second editor of the workspace is refused,
        # not interleaved.
        from garuda.interfaces import session_service
        from garuda.interfaces.run_guard import lease_mode_for

        recorded: dict[str, Any] = {}

        def begin(path: str) -> None:
            recorded["events_path"] = self.store.begin(
                session_id=session.events.session_id,
                task="(dashboard chat)",
                model=model,
                agent=session.profile.name,
                workspace=str(path),
            )

        try:
            live = await session_service.open_session(
                self.store,
                session.events.session_id,
                str(workspace),
                workspace_kind=session.config.workspace_kind,
                permissions=session.permissions,
                lease_mode=lease_mode_for(permission_mode),
                docker_image=session.config.docker_image,
                docker_host=getattr(session.config, "docker_host", None),
                begin=begin,
                resolve_env=resolve_environment,
            )
        except session_service.SessionRefused as exc:
            await session.close()
            from garuda.runtime.capacity import CapacityError
            from garuda.workspace.lease import LeaseError

            if isinstance(exc.cause, (LeaseError, CapacityError)):
                raise WorkspaceBusy(str(exc)) from exc.cause
            raise exc.cause from exc
        env, env_handle = live.env, live.env_handle
        session.events.attach_persistence(recorded["events_path"])
        from garuda.observability import usage as usage_ledger

        usage_ledger.attach(session.events, self.store)

        chat = LiveChat(
            chat_id=chat_id, session=session, env=env, env_handle=env_handle,
            workspace=workspace, permission_mode=permission_mode, model=model,
            agent=session.profile.name, last_seen_at=time.monotonic(),
            workspace_delta_loader=live.delta_loader, lease=live.lease, live=live,
        )
        session.events.add_observer(chat.observe_event)
        self.chats[chat_id] = chat
        logger.info("Dashboard opened chat %s in %s as %s", chat_id, workspace, permission_mode)
        return chat.as_dict()

    async def _start_runtime_chat(self, spec: ChatSpec) -> dict[str, Any]:
        """Open a conversation with an external harness (``spec.runtime``).

        W1, W2 and W3 apply as to any chat; then every gate of
        :func:`~garuda.interfaces.web.chat_runtimes.check_start` runs here, on the server,
        whatever the picker showed. Nothing is launched yet: the first message starts
        ``run_acp_task`` — the path ``garuda run --runtime`` takes — which takes the
        workspace lease and holds it, with one harness session, until the chat ends.
        """
        from garuda.interfaces.web.chat_runtimes import check_start

        workspace = self.resolve_workspace(spec.workspace)
        permission_mode = self.clamp_permission(spec.permission_mode)
        workspace_kind = self.clamp_workspace_kind(spec.workspace_kind)
        if spec.agent is not None or spec.mode is not None:
            raise SpecError("`agent` and `mode` choose Garuda's own loop; an external harness "
                            "runs its own agent. Leave them out with `runtime`.")
        self._check_runtime_chat_room()
        choice = await asyncio.to_thread(check_start, str(workspace), spec.runtime, spec.model,
                                         permission_mode, workspace_kind=workspace_kind)
        self._check_runtime_chat_room()  # another start may have taken the last slot meanwhile
        chat = RuntimeChat(
            chat_id=uuid.uuid4().hex, runtime_id=choice.runtime_id, model_id=choice.model_id,
            version=choice.version, workspace=workspace, permission_mode=permission_mode,
            workspace_kind=workspace_kind, last_seen_at=time.monotonic())
        self.chats[chat.chat_id] = chat
        logger.info("Dashboard opened chat %s on %s in %s as %s", chat.chat_id,
                    choice.runtime_id, workspace, permission_mode)
        return chat.as_dict()

    def _check_runtime_chat_room(self) -> None:
        held = sum(1 for chat in self.chats.values() if isinstance(chat, RuntimeChat))
        if held >= MAX_RUNTIME_CHATS:
            raise TooManyChats(f"This dashboard already has {held} harness chats open (at most "
                               f"{MAX_RUNTIME_CHATS}); close one first.")

    async def _runtime_turn(self, chat: "RuntimeChat", task: str) -> dict[str, Any] | None:
        from garuda.interfaces.web.chat_runtimes import check_start

        if chat.busy or chat.run_ending:
            raise BusyError("A turn is already in flight for this chat (or its harness session "
                            "is closing); wait for it or stop it.")
        task = (task or "").strip()
        if not task:
            raise SpecError("`task` is required and must be a non-empty string.")
        if len(task) > MAX_TASK_CHARS:
            raise SpecError(TASK_TOO_LONG)
        chat.busy = True  # held while the gates run, so a second message is a 409
        if chat.run is None:
            # A new harness session: every gate of the start runs again, on the server —
            # the login, the model allow-list, the permission and the workspace lease can
            # all have changed since the chat opened or its last session ended.
            chat.stop_requested = False
            try:
                await asyncio.to_thread(check_start, str(chat.workspace), chat.runtime_id,
                                        chat.model_id, chat.permission_mode,
                                        workspace_kind=chat.workspace_kind)
            except BaseException:  # a refusal, or the request cancelled (a 504)
                chat.busy = False
                chat.stop_requested = False
                raise
            if chat.closed:
                chat.busy = False
                return None
            if chat.stop_requested:  # Stop while the gates ran: the message is not sent
                chat.busy = False
                chat.stop_requested = False
                chat.add_event("chat_note", {"text": "Stopped before the harness started; "
                                                     "that message was not sent."})
                return {"chat_id": chat.chat_id, "job_id": None,
                        "session_id": chat.session_id, "turn_index": chat.turn_index,
                        "state": "stopped"}
        prompt = grounding.announce(chat.new_sources) + task
        chat.new_sources.clear()
        chat.turn_index += 1
        chat.last_message = task[:MAX_LISTED_MESSAGE_CHARS]
        chat.add_event("user_message", {"content": task})
        if chat.run is None:
            if chat.runs:
                chat.session_id = str(uuid.uuid4())
            chat.runs += 1
            chat.pending_title = task[:200]
            chat.run = asyncio.create_task(self._run_runtime_chat(chat, prompt))
        else:
            chat.inbox.put_nowait(prompt)
        return {"chat_id": chat.chat_id, "job_id": None, "session_id": chat.session_id,
                "turn_index": chat.turn_index, "state": "running"}

    async def _run_runtime_chat(self, chat: "RuntimeChat", first_prompt: str) -> None:
        """One harness session for as many turns as the chat sends: ``run_acp_task`` with an
        ``after_turn`` hook that waits for the next message. Ending the chat finishes the run
        (harness closed, evidence settled, lease released); a stop cancels it."""
        from garuda.interfaces.runtime_cli import run_acp_task
        from garuda.runtime.turn_hook import TurnDecision

        async def after_turn(report):
            chat.record_turn(report)
            if chat.pending_title is not None:
                try:
                    self.store.update_meta(chat.session_id, {"task": chat.pending_title})
                    chat.session_task = chat.pending_title
                except (OSError, StorageError):
                    logger.warning("Could not name dashboard session %s", chat.session_id,
                                   exc_info=True)
                chat.pending_title = None
            if report.error is not None or not report.live:
                # A failed turn raises below; a closed harness session cannot take another
                # prompt. Either way the next message starts a new harness session.
                chat.run_ending = True
                return TurnDecision.finish("harness session ended")
            following = await chat.inbox.get()
            if following is None:
                chat.run_ending = True
                return TurnDecision.finish("chat ended")
            return TurnDecision.next(following)

        readonly = chat.permission_mode == "readonly"
        try:
            await run_acp_task(
                first_prompt, runtime_id=chat.runtime_id, workspace=str(chat.workspace),
                store=self.store, emit=lambda *_args: None,
                # A person answers every ask from the Chat page, through the same broker as
                # a native chat's; a read-only run denies every ask itself (confined).
                approval=None if readonly else self.approvals.make_handler(
                    chat.chat_id, lambda: None),
                permission=chat.permission_mode, permission_ceiling=chat.permission_mode,
                model_id=chat.model_id, session_id=chat.session_id, after_turn=after_turn)
        except asyncio.CancelledError:
            chat.add_event("session_end", {"success": False, "reason": "cancelled"})
            chat.add_event("chat_note", {"text": "Stopped. The harness session ended; your "
                                                 "next message starts a new one."})
        except Exception as exc:
            if not chat.error_reported:
                chat.add_event("model_call_failed", {"error": _short_error(exc)})
            chat.add_event("chat_note", {"text": "The harness session ended; your next "
                                                 "message starts a new one."})
        finally:
            chat.busy = False
            chat.run = None
            chat.run_ending = False
            chat.error_reported = False
            chat.pending_title = None
            chat.inbox = asyncio.Queue()

    def chat_transcript(self, chat_id: str, offset: int) -> dict[str, Any] | None:
        chat = self.chats.get(chat_id)
        if not isinstance(chat, RuntimeChat):
            return None
        return chat.transcript_since(offset)

    async def chat_turn(self, chat_id: str, task: str) -> dict[str, Any] | None:
        """Submit one turn. ``None`` for an unknown chat; raises ``BusyError`` for a 409."""
        chat = self.chats.get(chat_id)
        if chat is None:
            return None
        chat.last_seen_at = time.monotonic()
        if isinstance(chat, RuntimeChat):
            return await self._runtime_turn(chat, task)
        if chat.busy:
            raise BusyError(
                "A turn is already in flight for this chat. One ContextManager spans the "
                "conversation and is not concurrency-safe."
            )
        task = (task or "").strip()
        if not task:
            raise SpecError("`task` is required and must be a non-empty string.")
        if len(task) > MAX_TASK_CHARS:
            raise SpecError(TASK_TOO_LONG)

        # Sources added since the last turn are announced with this one, then cleared. On
        # *this* turn rather than at upload time, because an upload is not a turn: injecting
        # one would either take a model call to acknowledge a file the user is still choosing
        # files alongside, or need a second conversation state for "files pending".
        prompt = grounding.announce(chat.new_sources) + task
        record = chat.record or ConversationRecord(self.store, chat.session_id, chat.session.events)
        context = record.begin_turn(task=prompt, session=chat.session)

        chat.record = record
        chat.new_sources.clear()
        chat.reset_preview()
        chat.turn_index += 1
        chat.last_message = task[:MAX_LISTED_MESSAGE_CHARS]
        chat.stop_requested = False
        started = datetime.now(timezone.utc).isoformat()
        if chat.turn_index == 1:
            # A chat opens before there is anything to call it, so `store.begin` writes a
            # placeholder. Naming it after the first message is what makes the run list
            # readable — a column of "(dashboard chat)" rows is a list you cannot use.
            # The raw message, not `prompt`: the grounding preamble is scaffolding.
            title = task[:200]
            try:
                self.store.update_meta(chat.session_id, {"task": title})
            except (OSError, StorageError):
                logger.warning("Could not name dashboard session %s", chat.session_id, exc_info=True)
            else:
                chat.session_task = title
        chat.session.config.stream_subagent_deltas = True
        job = self.jobs.submit(
            lambda job: chat.guarded(chat.record.turn(chat.session.agent.run(
                task=prompt,
                model=chat.session.model,
                env=chat.env,
                tools=chat.session.tools,
                config=chat.session.config,
                events=chat.session.events,
                permissions=chat.session.permissions,
                agents_dir=chat.session.agents_dir,
                context=context,
                workspace_delta_loader=chat.workspace_delta_loader,
                collection_model=getattr(chat.session, "collection", None),
                collection_policy=getattr(chat.session, "collection_policy", None),
                model_delta_consumer=chat.on_model_delta,
                **chat.record.checkpoints,
            ))),
            task=prompt,
            events=chat.session.events,
        )
        # Submission and publication share one event-loop tick. If checkpointing
        # fails above, no job was started and the chat must remain closable or retryable.
        chat.job_id = job.id
        chat.busy = True
        if job._task is not None:
            job._task.add_done_callback(
                lambda task: self._turn_settled(chat, job.id, started, cancelled=task.cancelled()))
        return {
            "chat_id": chat_id,
            "job_id": job.id,
            "session_id": chat.session_id,
            "turn_index": chat.turn_index,
            "state": job.state.value,
        }

    def _turn_settled(self, chat: "LiveChat", job_id: str, started: str, *, cancelled: bool) -> None:
        """End a turn; for a stopped one, keep when it stopped and which asks it withdrew.

        Nothing in the event log says a turn was stopped, so without this the transcript showed
        its last words as if they were the answer."""
        if cancelled and chat.job_id == job_id:
            chat.stopped.append({
                "at": datetime.now(timezone.utc).isoformat(),
                "by_user": chat.stop_requested,
                "withdrawn": [item["tool_name"] or "a tool call"
                              for item in self.approvals.settled(chat.chat_id)
                              if item["decided_by"] == DECIDED_BY_CANCEL and item["settled_at"] >= started],
            })
        chat.finish_turn(job_id, cancelled=cancelled)

    def name_chats(self, rows: list[dict[str, Any]]) -> None:
        """Say which open chat an approval row belongs to: its permission and the message it is
        working on. The row itself holds only a digest of the ceiling and the chat's first
        message. Reads only; called from HTTP threads."""
        chats = {chat.session_id: chat for chat in tuple(self.chats.values())}
        for row in rows:
            chat = chats.get(row.get("session_id"))
            if chat is not None:
                row["chat"] = {"chat_id": chat.chat_id, "permission_mode": chat.permission_mode,
                               "message": chat.last_message}

    async def stop_turn(self, chat_id: str) -> dict[str, Any] | None:
        """Interrupt the turn in flight, keeping the conversation open.

        Cancellation lands on the ``await`` inside the agent loop and unwinds through the same
        path a Ctrl-C takes, so an approval parked at that moment is unparked by its own
        handler's ``finally`` and nothing here has to know about it. The workspace, the
        environment and the message history all survive — that is the difference from
        ``close_chat``, and the reason a stop button can exist at all.
        """
        chat = self.chats.get(chat_id)
        if chat is None:
            return None
        chat.last_seen_at = time.monotonic()
        if isinstance(chat, RuntimeChat):
            # A harness turn cannot be cancelled without ending its session (#813): the
            # run is cancelled, settles `cancelled` and releases the lease; the chat stays.
            if chat.busy and chat.run is None:
                # The next session's gates are still running: nothing has launched yet,
                # and the message is not sent when they finish.
                chat.stop_requested = True
                return {**chat.as_dict(), "stopped": True}
            if not chat.busy or chat.run is None:
                return {**chat.as_dict(), "stopped": False, "reason": "nothing in flight"}
            chat.run.cancel()
            return {**chat.as_dict(), "stopped": True}
        if not chat.busy or chat.job_id is None:
            return {**chat.as_dict(), "stopped": False, "reason": "nothing in flight"}
        cancelling = self.jobs.cancel(chat.job_id)
        if cancelling:
            chat.stop_requested = True
            chat.reset_preview()
        # `busy` is cleared by the job's done-callback, not here: clearing it now would let a
        # new turn start while the cancelled one is still unwinding its tool calls.
        return {**chat.as_dict(), "stopped": bool(cancelling)}

    # -- grounding ------------------------------------------------------------

    async def add_source(self, chat_id: str, body: dict[str, Any]) -> dict[str, Any] | None:
        """Attach a document or a web page to a conversation."""
        chat = self.chats.get(chat_id)
        if chat is None:
            return None
        chat.last_seen_at = time.monotonic()
        kind = body.get("kind") or ("url" if body.get("url") else "file")
        if kind == "url":
            source = await grounding.store_url(chat.workspace, body.get("url"))
        elif kind == "file":
            source = await grounding.store_file(
                chat.workspace, body.get("name"), body.get("content_b64")
            )
        else:
            raise SpecError("`kind` must be `file` or `url`.")
        chat.sources.append(source)
        chat.new_sources.append(source)
        return {"source": source.as_dict(), "pending": len(chat.new_sources)}

    async def list_sources(self, chat_id: str) -> dict[str, Any] | None:
        chat = self.chats.get(chat_id)
        if chat is None:
            return None
        return {
            "sources": [source.as_dict() for source in chat.sources],
            # Which ones the agent has not been told about yet. The UI marks these, so
            # "uploaded" and "the agent knows" are visibly different states.
            "pending": [source.path for source in chat.new_sources],
            "directory": grounding.GROUNDING_DIR,
        }

    async def list_chats(self) -> dict[str, Any]:
        # The pending count lets a page that is not watching a chat say it is waiting for an
        # answer. Listing is not a heartbeat: it touches nothing.
        return {"chats": [
            {**chat.as_dict(), "pending_approvals": len(self.approvals.pending(chat.chat_id))}
            for chat in self.chats.values()
        ]}

    async def touch_chat(self, chat_id: str) -> dict[str, Any] | None:
        chat = self.chats.get(chat_id)
        if chat is None:
            return None
        chat.last_seen_at = time.monotonic()
        self.approvals.touch(chat_id)
        return chat.as_dict()

    async def close_chat(self, chat_id: str) -> dict[str, Any] | None:
        """Deny asks, settle the active turn, then close and release its workspace."""
        chat = self.chats.pop(chat_id, None)
        if chat is None:
            return None
        # The cleanup task outlives cancellation of the HTTP request. Hold the
        # workspace until both the active turn and teardown have actually settled.
        closing = asyncio.create_task(self._close_chat(chat))
        cancelled = False
        while not closing.done():
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError:
                cancelled = True
        result = closing.result()
        if cancelled:
            raise asyncio.CancelledError
        return result

    async def _close_chat(self, chat: "LiveChat") -> dict[str, Any]:
        chat_id = chat.chat_id
        denied = self.approvals.forget(chat_id)
        summary = chat.as_dict()
        if isinstance(chat, RuntimeChat):
            chat.closed = True
            run = chat.run
            if run is not None and not run.done():
                if chat.busy:
                    run.cancel()
                else:
                    chat.inbox.put_nowait(None)  # the run finishes: harness closed, lease released
                await asyncio.gather(run, return_exceptions=True)
            return {**summary, "closed": True, "denied_approvals": denied}
        job = self.jobs.get(chat.job_id) if chat.job_id is not None else None
        if job is not None and job._task is not None:
            if not job._task.done() and not job._task.cancelling():
                self.jobs.cancel(job.id)
            await asyncio.gather(job._task, return_exceptions=True)
        try:
            await chat.session.close()
        except Exception:
            logger.warning("Closing chat %s session failed", chat_id, exc_info=True)

        async def finish() -> None:
            record = chat.record or ConversationRecord(self.store, chat.session_id, chat.session.events)
            await record.finish(chat.workspace)

        if chat.live is not None:
            # Reap background processes, tear the workspace down, record the
            # evidence, then release the lease last (or quarantine) — B.6.
            await chat.live.close(finish)
        else:
            try:
                from garuda.interfaces.runner import cleanup_workspace

                await cleanup_workspace(chat.env_handle)
            except Exception:
                logger.warning("Tearing down chat %s workspace failed", chat_id, exc_info=True)
            await finish()
            if chat.lease is not None:
                await chat.lease.release()
        return {**summary, "closed": True, "denied_approvals": denied}

    async def reap(self) -> dict[str, int]:
        """Deny abandoned approvals and close idle chats.

        Runs on the agent loop as a periodic task, because a closed tab never sends a
        DELETE and an abandoned chat holds a container, an MCP subprocess and a persistent
        shell. Both halves matter: the approval reaper unblocks a wedged run in seconds, the
        chat reaper reclaims its resources minutes later.
        """
        denied = self.approvals.reap()
        cutoff = time.monotonic() - self.chat_idle_seconds
        closed = 0
        for chat_id, chat in list(self.chats.items()):
            if chat.busy or chat.last_seen_at >= cutoff:
                continue
            logger.info("Closing chat %s after %.0fs idle", chat_id, self.chat_idle_seconds)
            await self.close_chat(chat_id)
            closed += 1
        return {"denied_approvals": denied, "closed_chats": closed}

    async def run_reaper(self) -> None:
        """The periodic task. Cancelled by ``aclose``."""
        while True:
            await asyncio.sleep(self.reap_interval_seconds)
            try:
                await self.reap()
            except Exception:  # pragma: no cover - a reaper that dies is worse than one
                logger.warning("Reaper pass failed", exc_info=True)

    async def aclose(self) -> None:
        """Cancel everything still running. Called from the server's shutdown path so a
        Ctrl-C does not leave a container or an MCP subprocess behind — ``run_agent_task``
        tears those down in its own ``finally``, but only if the task is actually
        cancelled."""
        if self._reaper is not None:
            self._reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper
            self._reaper = None
        for chat_id in list(self.chats):
            await self.close_chat(chat_id)
        for job in self.jobs.list():
            if not job.done:
                self.jobs.cancel(job.id)
        pending = [job._task for job in self.jobs.list() if job._task and not job._task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def start_reaper(self) -> None:
        if self._reaper is None:
            self._reaper = asyncio.ensure_future(self.run_reaper())


@dataclass
class LiveChat:
    """One multi-turn conversation: an ``AgentSession`` plus one workspace for its life.

    ``busy`` is not bookkeeping. A single ``ContextManager`` spans the whole chat and is not
    concurrency-safe: two turns in flight interleave appends and can split a
    ``tool_calls``/``tool_result`` pair, which providers reject outright with a 400. So a
    second turn while one is running is a 409, and ``busy`` is set in the same loop tick as
    the submit so there is no window between the check and the flag.
    """

    chat_id: str
    session: Any
    env: Any
    env_handle: Any
    workspace: Path
    permission_mode: str
    model: str
    agent: str
    busy: bool = False
    turn_index: int = 0
    last_seen_at: float = 0.0
    hooks: Any = None
    #: The job running the current turn, so it can be cancelled without ending the chat.
    job_id: str | None = None
    #: What the run list calls this conversation: the first message, set on the first turn.
    session_task: str | None = None
    #: Reads the delta from the baseline recorded when the chat opened; handed to every
    #: turn's verifier so no turn can complete against a missing record.
    workspace_delta_loader: Any = None
    #: Everything grounded into this conversation, and the subset not yet announced to the
    #: agent. Two lists rather than a flag per source: the announcement is per turn, and
    #: "which files does this turn need to mention" is exactly a queue.
    sources: list[Any] = field(default_factory=list)
    new_sources: list[Any] = field(default_factory=list)
    #: The workspace lease held for the chat's whole life (B.4).
    lease: Any = None
    #: The shared session lifecycle that opened this chat (B.6).
    live: Any = None
    record: Any = None
    #: The newest message (cut), and the turns stopped before they finished.
    last_message: str | None = None
    stop_requested: bool = False
    stopped: list[dict[str, Any]] = field(default_factory=list)
    _preview_text: str = ""
    _preview_cursor: int = -1
    # Delta consumers, event observers and HTTP snapshots (via call_on_loop)
    # all execute on the agent loop, so this transient state needs no lock.
    _child_previews: dict[str, dict] = field(default_factory=dict)
    _child_cursor: int = -1

    def reset_preview(self) -> None:
        self._preview_text = ""
        self._preview_cursor = -1
        self._child_previews.clear()
        self._child_cursor = -1

    def finish_turn(self, job_id: str, *, cancelled: bool = False) -> None:
        if self.job_id == job_id:
            if cancelled and self.record is not None:
                self.record.cancelled = True
            self.reset_preview()
            self.busy = False

    def on_model_delta(self, delta) -> None:
        """Bounded transient text; reasoning and partial calls never enter the log."""
        if getattr(delta, "source", None) is not None:
            self._on_child_delta(delta)
            return
        cursor = self.session.events.count()
        if cursor != self._preview_cursor or delta.kind == "discard":
            self._preview_text = ""
        self._preview_cursor = cursor
        if delta.kind == "text":
            self._preview_text = (self._preview_text + delta.text[-MAX_PREVIEW_CHARS:])[-MAX_PREVIEW_CHARS:]

    def _on_child_delta(self, delta) -> None:
        if not self.busy or delta.kind == "reasoning":
            return
        cursor = self.session.events.count()
        if cursor != self._child_cursor:
            self._child_previews.clear()
            self._child_cursor = cursor
        if delta.kind == "discard":
            self._child_previews.pop(delta.source, None)
        elif delta.kind == "text" and delta.text:
            previous = self._child_previews.get(delta.source, {}).get("text", "")
            self._child_previews[delta.source] = {
                "agent": (delta.agent or "subagent")[:CHILD_LABEL_CHARS], "depth": int(delta.depth),
                "text": (previous + delta.text[-MAX_CHILD_PREVIEW_CHARS:])[-MAX_CHILD_PREVIEW_CHARS:],
                "updated": time.monotonic(),
            }
            if len(self._child_previews) > MAX_CHILD_PREVIEWS:
                oldest = min(self._child_previews, key=lambda key: self._child_previews[key]["updated"])
                del self._child_previews[oldest]

    def observe_event(self, event, store) -> None:
        if store is self.session.events:
            if event.get("type") in PARENT_CLEARS_CHILDREN:
                self._child_previews.clear()
        elif event.get("type") in CHILD_CALL_END:
            self._child_previews.pop(store.session_id, None)

    def child_previews(self) -> dict | None:
        events = self.session.events
        if not self.busy or not self._child_previews or self._child_cursor != events.count():
            return None
        previous = events.get_since(self._child_cursor - 1)
        return {
            "after": previous[-1]["timestamp"] if previous else None,
            "items": [{"source": source, "agent": child["agent"], "depth": child["depth"],
                       "text": child["text"]} for source, child in self._child_previews.items()],
        }

    def preview(self) -> dict | None:
        events = self.session.events
        # Any newly recorded event invalidates the previous call's preview.
        # The anchor also lets a polling browser reject a stale snapshot if the
        # persisted tail advanced between its two HTTP requests.
        # Whitespace alone is no text yet: a local model streams "\n\n" after its
        # thinking and before its tool calls, which drew an empty "writing…" bubble.
        if (not self.busy or not self._preview_text.strip()
                or self._preview_cursor != events.count()):
            return None
        previous = events.get_since(self._preview_cursor - 1)
        return {"text": self._preview_text, "after": previous[-1]["timestamp"] if previous else None}

    def guarded(self, work):
        """Run a turn under the chat's lease: a lost lease stops the turn."""
        return self.lease.race(work) if self.lease is not None else work

    @property
    def session_id(self) -> str:
        return self.session.events.session_id

    def as_dict(self) -> dict[str, Any]:
        return {
            "chat_id": self.chat_id,
            "session_id": self.session_id,
            "agent": self.agent,
            "model": self.model,
            "permission_mode": self.permission_mode,
            "workspace": str(self.workspace),
            "busy": self.busy,
            "preview": self.preview(),
            "child_previews": self.child_previews(),
            "stopped": list(self.stopped),
            "turns": self.turn_index,
            "task": self.session_task,
            "sources": len(self.sources),
            "pending_sources": len(self.new_sources),
            "idle_seconds": round(time.monotonic() - self.last_seen_at, 1),
        }


#: The most transcript events a harness chat keeps in memory.
MAX_TRANSCRIPT_EVENTS = 2_000
#: The most bytes of one harness reply the transcript keeps (the rest is cut, and marked).
MAX_REPLY_BYTES = 64 * 1024
#: The most harness chats one dashboard holds open at once (each can hold a harness process
#: and a workspace lease).
MAX_RUNTIME_CHATS = 8


def _capped_reply(reply: str) -> dict[str, Any]:
    data = reply.encode("utf-8")
    if len(data) <= MAX_REPLY_BYTES:
        return {"content": reply}
    kept = data[:MAX_REPLY_BYTES].decode("utf-8", "ignore")
    return {"content": kept + f"\n\n[reply cut: {len(data)} bytes in all, the first "
                              f"{MAX_REPLY_BYTES} kept]", "truncated": True}


def _short_error(exc: BaseException) -> str:
    """One redacted line: an agent's error text is its own (stderr tails, remote data)."""
    from garuda.context.redact import redact_text

    text, _ = redact_text(str(exc))
    return (" ".join(text.split()) or type(exc).__name__)[:500]


@dataclass
class RuntimeChat:
    """A conversation with an external harness: one ``run_acp_task`` per harness session.

    Its transcript is kept here, in memory, in the native event shapes the Chat page
    already renders: Garuda records an external harness's trail (event kinds, turns,
    digests), never its messages, so the replies exist only for the open chat.
    """

    chat_id: str
    runtime_id: str
    model_id: str | None
    version: str | None
    workspace: Path
    permission_mode: str
    workspace_kind: str = "local"
    busy: bool = False
    closed: bool = False
    stop_requested: bool = False
    turn_index: int = 0
    last_seen_at: float = 0.0
    job_id: str | None = None
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    session_task: str | None = None
    last_message: str | None = None
    sources: list[Any] = field(default_factory=list)
    new_sources: list[Any] = field(default_factory=list)
    run: Any = None
    runs: int = 0
    run_ending: bool = False
    error_reported: bool = False
    pending_title: str | None = None
    inbox: Any = field(default_factory=asyncio.Queue)
    events: list[dict] = field(default_factory=list)
    dropped: int = 0

    def reset_preview(self) -> None:
        """Nothing streams from a harness turn into the transcript."""

    def add_event(self, kind: str, payload: dict) -> None:
        self.events.append({"type": kind, "payload": payload,
                            "timestamp": datetime.now(timezone.utc).isoformat()})
        if len(self.events) > MAX_TRANSCRIPT_EVENTS:
            excess = len(self.events) - MAX_TRANSCRIPT_EVENTS
            del self.events[:excess]
            self.dropped += excess

    def record_turn(self, report) -> None:
        """What one harness turn adds to the transcript: its denials, its reply, its end."""
        for denied in report.denied:
            self.add_event("permission_ask", {"approved": False, "name": str(denied)[:300],
                                              "reason": "denied"})
        if (report.reply or "").strip():
            self.add_event("model_response", _capped_reply(report.reply))
        if report.error is not None:
            self.error_reported = True
            self.add_event("model_call_failed", {"error": _short_error(report.error)})
        else:
            self.add_event("session_end", {"success": True,
                                           "reason": report.stop_reason or "end_turn"})
        self.busy = False

    def transcript_since(self, offset: int) -> dict[str, Any]:
        """The tail shape the Chat page reads (``events``, ``offset``, ``truncated``).

        Offsets count every event the chat ever added. ``0`` reads from the oldest event
        still kept, which is where the page restarts after ``truncated`` — an offset inside
        the dropped head, or past the end."""
        end = self.dropped + len(self.events)
        if offset == 0:
            return {"events": list(self.events), "offset": end, "truncated": False,
                    "dropped": self.dropped}
        if offset < self.dropped or offset > end:
            return {"events": [], "offset": 0, "truncated": True, "dropped": self.dropped}
        return {"events": self.events[offset - self.dropped:], "offset": end,
                "truncated": False, "dropped": self.dropped}

    def as_dict(self) -> dict[str, Any]:
        from garuda.interfaces.web.chat_runtimes import display_name

        return {
            "chat_id": self.chat_id,
            "session_id": self.session_id,
            "agent": display_name(self.runtime_id),
            "model": f"acp:{self.runtime_id}" + (f"/{self.model_id}" if self.model_id else ""),
            "runtime": self.runtime_id,
            "model_id": self.model_id,
            "version": self.version,
            "permission_mode": self.permission_mode,
            "workspace": str(self.workspace),
            "busy": self.busy,
            "preview": None,
            "child_previews": None,
            "turns": self.turn_index,
            "task": self.session_task,
            "sources": len(self.sources),
            "pending_sources": len(self.new_sources),
            "idle_seconds": round(time.monotonic() - self.last_seen_at, 1),
        }


#: How long a cancelled call (``cancel_on_timeout``) gets to unwind before the 504.
LOOP_CANCEL_SETTLE = 5.0


def call_on_loop(loop: asyncio.AbstractEventLoop, coro, *, timeout: float | None = None,
                 cancel_on_timeout: bool = False):
    """Run a coroutine on the agent loop from an HTTP thread and wait for it.

    The HTTP server is threaded and the agent loop is a single asyncio loop, so every
    crossing goes through ``run_coroutine_threadsafe``. Anything else — creating a task
    from the wrong thread, touching a future directly — is undefined behaviour that
    usually looks like it works.

    The same-thread check is not defensive padding. Called from the loop's *own* thread
    this deadlocks for the full timeout: the loop cannot run the coroutine because the
    thread that would run it is blocked on ``result()``. A 30-second hang that resolves
    into a 504 is close to undiagnosable, so it is turned into an immediate, named error.

    With ``cancel_on_timeout`` a call that outlives ``timeout`` is cancelled on the loop
    before the ``TimeoutError`` (the route's 504) is raised, so a request the client was
    told failed does not go on to open a chat or send a turn. If it finished before the
    cancellation landed, its result is returned instead.
    """
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        coro.close()
        raise RuntimeError(
            "call_on_loop was called from the agent loop's own thread, which would "
            "deadlock. Dashboard routes run on HTTP threads; await the coroutine directly "
            "instead."
        )
    import concurrent.futures

    timeout = LOOP_CALL_TIMEOUT if timeout is None else timeout
    holder: dict[str, asyncio.Task] = {}

    async def tracked():
        holder["task"] = asyncio.current_task()
        return await coro

    future = asyncio.run_coroutine_threadsafe(tracked() if cancel_on_timeout else coro, loop)
    try:
        return future.result(timeout=timeout)
    except TimeoutError:
        if not cancel_on_timeout:
            raise
        task = holder.get("task")
        if task is None:
            future.cancel()
        else:
            loop.call_soon_threadsafe(task.cancel)
        try:
            return future.result(timeout=LOOP_CANCEL_SETTLE)
        except (concurrent.futures.CancelledError, asyncio.CancelledError, TimeoutError):
            raise TimeoutError("the agent loop did not finish the call in time; "
                               "it was cancelled") from None
