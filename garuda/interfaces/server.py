"""JSON-RPC HTTP server for IDE and automation integrations."""

import asyncio
import hmac
import json
import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from garuda.agents.loader import list_profiles
from garuda.agents.setup import prepare_agent_run
from garuda.core.events import EventStore
from garuda.core.sessions import SessionStore
from garuda.interfaces.jobs import Job, JobManager
from garuda.interfaces.runner import run_agent_task

logger = logging.getLogger(__name__)

UNAUTHORIZED_CODE = -32001
PARSE_ERROR_CODE = -32700
METHOD_NOT_FOUND_CODE = -32601
INVALID_PARAMS_CODE = -32602
SERVER_ERROR_CODE = -32000


class InvalidParams(ValueError):
    """A request refused before any work starts: JSON-RPC -32602 with a typed
    Garuda code (``task.missing``, ``workspace.missing``, ...), the same codes
    the CLI prints for the same inputs."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


class MethodNotFound(ValueError):
    pass


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _write_simple(writer: "asyncio.StreamWriter", status: bytes, message: str,
                  *, code: int = PARSE_ERROR_CODE) -> None:
    """Write a minimal JSON error response for requests rejected before dispatch."""
    body = json.dumps(
        {"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}}
    ).encode("utf-8")
    writer.write(
        status
        + b"\r\nContent-Type: application/json\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode("utf-8")
        + body
    )

# Drop a client that hasn't sent a complete request within this many seconds
# (slow-loris protection).
REQUEST_READ_TIMEOUT = 30.0
# Ceiling on a request body. Generous for JSON-RPC (the largest realistic payload is
# a file write), and small enough that a declared Content-Length cannot be used to
# exhaust memory before the request is even authenticated.
MAX_REQUEST_BODY_BYTES = 32 * 1024 * 1024
# Authenticated body reads and ordinary dispatch; excess work is refused.
MAX_CONNECTIONS = 32
# A separate short-lived header phase cannot occupy authenticated request slots.
MAX_HEADER_CONNECTIONS = 128
HEADER_READ_TIMEOUT = 5.0


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    # Default reasoning model name. None is "unspecified": env, profile, project and
    # global bindings resolve, then the built-in. Any name is an explicit override.
    model: str | None = None
    reasoning_model: str | None = None
    collection_model: str | None = None
    no_collection: bool = False
    agent: str = "build"
    workspace: str = "."
    workspace_kind: str = "local"
    docker_image: str = "ubuntu:22.04"
    docker_host: str | None = None
    agents_dir: str | None = None
    mcp_config: str | None = None
    token: str | None = None
    max_jobs: int = 4
    # Operator-owned limits on what a caller may select (H.8): the agent names a
    # request may choose (None: any the operator's directories define) and the loosest
    # permission mode a run may use (None: that of the default `agent`).
    allowed_agents: list[str] | None = None
    permission_ceiling: str | None = None
    model_max_concurrency: int = 0
    # Retention for finished jobs. A completed job keeps its whole event history
    # in memory, so on a long-lived server these bound the process, not just the
    # response of `jobs.list`. 0 seconds disables the TTL (the count cap remains).
    max_retained_jobs: int = 200
    job_retain_seconds: float = 3600.0


def ensure_secure_config(config: ServerConfig) -> None:
    """Guarantee the server is authenticated before it accepts connections.

    A non-loopback bind still requires an explicit token (auto-generating one for
    an internet-facing port is a footgun). For loopback, a token is auto-generated
    and printed so the endpoint is not an unauthenticated local-RCE surface — any
    local process or a malicious web page the developer visits could otherwise
    drive it.
    """
    if config.token:
        return
    if config.host not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing to serve on non-loopback host {config.host!r} without authentication. "
            "Set a bearer token via --token or the GARUDA_SERVE_TOKEN env var, "
            "or bind to 127.0.0.1."
        )
    config.token = secrets.token_urlsafe(32)
    # flush=True is load-bearing, not tidiness. Python block-buffers stdout when it
    # is not a tty, which is how a server is normally started (`garuda serve > log`,
    # systemd, docker). The process then blocks in the event loop forever, so the
    # buffer never fills and never flushes: the only copy of the generated token is
    # stranded in memory and every request 401s. The server was unusable in exactly
    # the deployment shape this token exists for.
    print(
        "[garuda serve] No token configured; generated one for this session.\n"
        f"  Authorization: Bearer {config.token}",
        flush=True,
    )


class JsonRpcServer:
    """Minimal JSON-RPC 2.0 server over HTTP POST."""

    def __init__(self, config: ServerConfig):
        self._config = config
        self._job_manager: JobManager | None = None
        self._connection_slots = asyncio.BoundedSemaphore(MAX_CONNECTIONS)
        self._run_slots = asyncio.BoundedSemaphore(MAX_CONNECTIONS)
        self._header_reads: dict[asyncio.Task[bytes], None] = {}

    def _authorized(self, headers: dict[str, str] | None) -> bool:
        if not self._config.token:
            return True
        provided = ""
        for key, value in (headers or {}).items():
            if key.lower() == "authorization":
                provided = value.strip()
                break
        # Constant-time compare so the token can't be recovered by timing.
        return hmac.compare_digest(provided.encode("utf-8"), f"Bearer {self._config.token}".encode("utf-8"))

    @staticmethod
    def _has_browser_origin(headers: dict[str, str] | None) -> bool:
        """True if the request carries an Origin header — i.e. it came from a
        browser. Programmatic clients (IDE, curl, SDK) don't set Origin; rejecting
        it blocks cross-site CSRF / DNS-rebinding attempts as defense-in-depth."""
        return any(k.lower() == "origin" for k in (headers or {}))

    def _auth_refusal(self, headers: dict[str, str] | None) -> str | None:
        if self._has_browser_origin(headers):
            return "Unauthorized: cross-origin (browser) requests are not allowed"
        if not self._authorized(headers):
            return "Unauthorized: missing or invalid bearer token"
        return None

    async def handle(
        self,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Dispatch one request. Returns ``None`` for a notification (a request
        without an ``id``), which JSON-RPC 2.0 says gets no response; an
        unauthorized notification is still refused with an error, as before."""
        req_id = payload.get("id")
        notification = "id" not in payload
        method = payload.get("method")
        params = payload.get("params") or {}

        refusal = self._auth_refusal(headers)
        if refusal is not None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": UNAUTHORIZED_CODE,
                    "message": refusal,
                },
            }

        try:
            if not isinstance(params, dict):
                raise InvalidParams("params.invalid", "params must be an object")
            if method == "health":
                result = await self._health()
            elif method == "run":
                result = await self._run(params)
            elif method == "submit":
                result = await self._submit(params)
            elif method == "status":
                result = self._status(params)
            elif method == "events":
                result = self._job_events(params)
            elif method == "result":
                result = self._result(params)
            elif method == "cancel":
                result = self._cancel(params)
            elif method == "jobs":
                result = self._list_jobs(params)
            elif method == "sessions":
                from garuda.core.sessions import SessionLimitError, validate_session_limit

                # The #792 rule (a real integer >= 1, never coerced), in this
                # server's -32602 shape with a typed `data.code`.
                try:
                    limit = validate_session_limit(params.get("limit", 20))
                except SessionLimitError as exc:
                    raise InvalidParams("params.invalid", str(exc)) from None
                # A damaged record is skipped and counted, never fatal to the
                # whole listing; the shape `garuda sessions --json` prints (#1091).
                unreadable: list[str] = []
                rows = SessionStore().list_sessions(limit=limit, unreadable=unreadable)
                skipped = sorted(set(unreadable))
                result = {"sessions": rows, "unreadable_sessions": {
                    "count": len(skipped), "ids": [name[:128] for name in skipped[:50]]}}
            elif method == "list_agents":
                agents_dir = params.get("agents_dir", self._config.agents_dir)
                if agents_dir is not None and not isinstance(agents_dir, str):
                    raise InvalidParams("params.invalid", "params.agents_dir must be a path string")
                result = {
                    "agents": list_profiles(
                        extra_dir=Path(agents_dir) if agents_dir else None
                    )
                }
            elif method == "runtime_list":
                result = await self._runtime_list(params)
            elif method == "runtime_inspect":
                result = await self._runtime_inspect(params)
            elif method == "runtime_handoff":
                result = await self._runtime_handoff(params)
            elif method == "runtime_recover":
                result = await self._runtime_recover(params)
            elif method == "runtime_support":
                result = await self._runtime_support(params)
            else:
                raise MethodNotFound(f"Unknown method: {method}")
            response = {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as exc:
            from garuda.agents.selection import SelectionRefused
            from garuda.interfaces.runtime_cli import HandoffRefused

            error: dict[str, Any] = {"code": SERVER_ERROR_CODE, "message": str(exc)}
            if isinstance(exc, MethodNotFound):
                error["code"] = METHOD_NOT_FOUND_CODE
            elif isinstance(exc, (InvalidParams, SelectionRefused)):
                error["code"] = INVALID_PARAMS_CODE
                error["data"] = {"code": exc.code}
            elif isinstance(exc, HandoffRefused):
                error["data"] = {"code": exc.code}
            response = {"jsonrpc": "2.0", "id": req_id, "error": error}
        return None if notification else response

    async def _health(self) -> dict[str, Any]:
        # `garuda.__version__`, not importlib.metadata: under `pip install -e .` the
        # distribution metadata is a snapshot from install time, so health reported
        # 1.1.0 while the running code was 1.1.1. A version that lags whatever you
        # last installed is worse than no version — it is the field a client uses to
        # decide whether a fix is deployed. `tests/test_server_auth.py` pins this
        # against pyproject so the two cannot drift.
        from garuda import __version__

        return {"status": "ok", "version": __version__}

    def _runtime_catalog(self, params: dict[str, Any]):
        """Build the trusted catalog; request data may only select an ID."""
        if "runtimes" in params:
            raise ValueError("request-defined runtime manifests are not permitted")
        from garuda.config.agent_home import resolve_agent_home
        from garuda.interfaces.runtime_cli import configured_catalog

        home = resolve_agent_home(self._config.workspace)
        return configured_catalog(
            self._config.workspace,
            global_settings=getattr(home, "global_settings", None),
            project_settings=getattr(home, "settings", None),
        )

    def _runtime_registry(self, params: dict[str, Any]):
        return self._runtime_catalog(params).registry

    async def _runtime_list(self, params: dict[str, Any]) -> dict[str, Any]:
        from garuda.acp.catalog import discover, health_of
        from garuda.interfaces.runtime_cli import RUNTIME_API_VERSION
        catalog = self._runtime_catalog(params)
        registry = catalog.registry
        return {
            "api": f"runtime/v{RUNTIME_API_VERSION}",
            "runtimes": [
                health_of(entry)
                for entry in await asyncio.to_thread(
                    discover, registry.manifests, disabled=registry.disabled_ids)
            ],
        }

    async def _runtime_inspect(self, params: dict[str, Any]) -> dict[str, Any]:
        from garuda.acp.catalog import discover, health_of
        from garuda.interfaces.runtime_cli import RUNTIME_API_VERSION
        runtime_id = params.get("runtime")
        if not runtime_id or not isinstance(runtime_id, str):
            raise InvalidParams("params.invalid", "params.runtime must be a runtime id string")
        registry = self._runtime_registry(params)
        found = {
            entry.runtime_id: entry
            for entry in await asyncio.to_thread(
                discover, registry.manifests, disabled=registry.disabled_ids)
        }
        if runtime_id not in found:
            raise ValueError(f"Unknown runtime {runtime_id!r}")
        entry = found[runtime_id]
        record = health_of(entry)
        record["auth_guidance"] = entry.describe_auth()
        record["api"] = f"runtime/v{RUNTIME_API_VERSION}"
        return record

    async def _runtime_handoff(self, params: dict[str, Any]) -> dict[str, Any]:
        from garuda.core.sessions import SessionStore
        from garuda.interfaces.runtime_cli import (
            RUNTIME_API_VERSION,
            cmd_handoff_confirm,
            cmd_handoff_preview,
        )

        session_id = params.get("session")
        target = params.get("target")
        if not session_id or not target:
            raise ValueError("params.session and params.target are required")
        catalog = self._runtime_catalog(params)
        registry = catalog.registry
        resolved = registry.get(target)
        if resolved.kind.value != "native":
            from garuda.acp.catalog import discover

            found = {
                entry.runtime_id: entry
                for entry in await asyncio.to_thread(
                    discover, registry.manifests, disabled=registry.disabled_ids)
            }
            if not found.get(target) or not found[target].available:
                raise ValueError(f"Runtime {target!r} is unavailable")
        store = SessionStore()
        if params.get("confirm"):
            from garuda.context.pack import ContextPackManager

            manager = ContextPackManager(store.session_dir(session_id))
            text = await cmd_handoff_confirm(
                store, session_id, target,
                workspace=self._config.workspace,
                catalog=catalog,
                pack_manager=manager,
            )
            return {"api": f"runtime/v{RUNTIME_API_VERSION}", "acknowledged": True, "detail": text}
        return {
            "api": f"runtime/v{RUNTIME_API_VERSION}",
            "prepared": False,
            "detail": cmd_handoff_preview(store, session_id, target, catalog=catalog),
        }

    async def _runtime_recover(self, params: dict[str, Any]) -> dict[str, Any]:
        from garuda.core.sessions import SessionStore
        from garuda.interfaces.runtime_cli import RUNTIME_API_VERSION

        session_id = params.get("session")
        if not session_id:
            raise ValueError("params.session is required")
        from garuda.interfaces.runtime_cli import recover_dict

        store = SessionStore()
        payload = recover_dict(store, session_id)
        payload["api"] = f"runtime/v{RUNTIME_API_VERSION}"
        return payload

    async def _runtime_support(self, params: dict[str, Any]) -> dict[str, Any]:
        from garuda.core.sessions import SessionStore
        from garuda.interfaces.runtime_cli import RUNTIME_API_VERSION, support_bundle_dict

        session_id = params.get("session")
        if not session_id:
            raise ValueError("params.session is required")
        store = SessionStore()
        categories = params.get("categories")
        if categories is not None and (
            not isinstance(categories, list)
            or any(not isinstance(item, str) for item in categories)
        ):
            raise ValueError("params.categories must be a list of category names")
        mode = params.get("mode", "support")
        if mode == "support":
            payload = support_bundle_dict(store, session_id)
        elif mode in {"preview", "export"}:
            from garuda.core.failure_evidence import DiagnosticService

            service = DiagnosticService(store)
            preview = service.preview(session_id, categories=categories)
            payload = preview if mode == "preview" else {
                "session_id": preview["session_id"],
                "json": preview["json"],
                "bytes": preview["bytes"],
                "digest": preview["digest"],
            }
        else:
            raise ValueError("runtime_support mode must be support, preview, or export")
        payload["api"] = f"runtime/v{RUNTIME_API_VERSION}"
        return payload

    def _vet(self, params: dict[str, Any]) -> dict[str, Any]:
        """Refuse a request the CLI would refuse, before any job, session or
        workspace exists (#790, #791). Raises :class:`InvalidParams` or
        ``SelectionRefused``; returns the checked selections."""
        from garuda.agents.selection import SelectionRefused, check_named
        from garuda.config.agent_home import resolve_agents_dirs
        from garuda.core.modes import MODE_CHOICES
        from garuda.interfaces.main import task_text, workspace_refusal

        # The CLI's own checks (#780): a blank task and a missing workspace are
        # refused with the same codes `garuda run` prints.
        task = params.get("task")
        if not isinstance(task, str) or task_text(SimpleNamespace(task=task)) is None:
            raise InvalidParams("task.missing", "params.task must be a non-empty string")
        for forbidden in ("agent_file", "agent_spec", "definition"):
            if forbidden in params:
                raise SelectionRefused("agent.inline_over_http",
                                       f"params.{forbidden} is not accepted from a request")
        # A restricted client selects work, never launch authority. Reject
        # before resolving project definitions or starting any MCP subprocess.
        # A launch override has its own code, not the inline-definition one (#657).
        if self._config.allowed_agents is not None or self._config.permission_ceiling is not None:
            for field in ("agents_dir", "mcp_config", "workspace", "workspace_kind",
                          "docker_host", "docker_image"):
                if field in params and params[field] != getattr(self._config, field):
                    raise SelectionRefused(
                        "serve.launch_override_refused",
                        f"params.{field} cannot override a restricted server's launch settings",
                    )
        # Launch fields are typed here, so a wrong type is refused before a job
        # is queued rather than failing inside the run (#1091). Only values the
        # request sends are checked; null leaves an optional field unset.
        for field, optional in (("agents_dir", True), ("mcp_config", True),
                                ("docker_host", True), ("docker_image", False)):
            value = params.get(field)
            if field in params and not (
                    (optional and value is None) or (isinstance(value, str) and value)):
                raise InvalidParams("params.invalid", f"params.{field} must be a non-empty "
                                    f"string{' or null' if optional else ''}")
        mode = params.get("mode")  # None -> honor the profile's own mode
        if mode is not None and mode not in MODE_CHOICES:
            raise InvalidParams("mode.invalid", f"params.mode must be one of "
                                f"{', '.join(MODE_CHOICES)}; got {mode!r}")
        for field in ("model", "reasoning_model", "collection_model"):
            value = params.get(field)
            if field in params and (not isinstance(value, str) or not value.strip()):
                raise InvalidParams("model.invalid",
                                    f"params.{field} must be a non-empty model name")
        if not isinstance(params.get("no_collection", False), bool):
            raise InvalidParams("params.invalid", "params.no_collection must be a boolean")
        workspace = params.get("workspace", self._config.workspace)
        if not isinstance(workspace, str) or not workspace:
            raise InvalidParams("workspace.missing", "params.workspace must be a directory path")
        from garuda.workspace.factory import WORKSPACE_KINDS

        workspace_kind = params.get("workspace_kind", self._config.workspace_kind)
        if workspace_kind not in WORKSPACE_KINDS:
            raise InvalidParams("params.invalid", "params.workspace_kind must be one of "
                                f"{', '.join(WORKSPACE_KINDS)}; got {workspace_kind!r}")
        refusal = workspace_refusal(workspace)
        if refusal:
            code, _, message = refusal.partition(": ")
            raise InvalidParams(code, message)
        resume = params.get("resume")
        if resume is not None:
            if not isinstance(resume, str) or not resume.strip():
                raise InvalidParams("session.not_found", "params.resume must be a session reference")
            from garuda.core.project_identity import ProjectIdentityError

            # The selection `garuda run --resume` makes (``plan_resume``).
            try:
                SessionStore().resolve(resume, workspace=os.path.realpath(workspace))
            except (OSError, ValueError, ProjectIdentityError) as exc:
                raise InvalidParams("session.not_found", str(exc)) from exc
        agent_name = params.get("agent", self._config.agent)
        agents_dir = params.get("agents_dir", self._config.agents_dir)
        # Default the profiles dirs to the workspace's `.agent/agents` (then
        # `.garuda/agents`) when unset, so both the top-level run and any forked
        # subagents resolve custom profiles the same standard way.
        agents_path = resolve_agents_dirs(workspace, agents_dir)
        try:
            capped = check_named(agent_name, workspace=workspace, agents_dirs=agents_path,
                                 allowed=self._config.allowed_agents,
                                 ceiling=self._config.permission_ceiling,
                                 default_agent=self._config.agent)
        except FileNotFoundError as exc:
            raise InvalidParams("agent.not_found", str(exc)) from exc
        except SelectionRefused:
            raise
        except ValueError as exc:
            # A malformed agent name or definition (a ConfigError); its message
            # may already carry its code, which InvalidParams adds once.
            code = getattr(exc, "code", None) or "agent.invalid"
            message = str(exc).removeprefix(f"{code}: ")
            raise InvalidParams(code, message) from exc
        return {"task": task, "workspace": workspace, "agents_path": agents_path,
                "mode": mode, "agent": agent_name, "capped": capped}

    async def _execute(self, params: dict[str, Any], events: EventStore):
        """Build run dependencies from params and execute one agent task.

        Shared by the blocking ``run`` and the async job queue. The caller owns
        the ``events`` store so a submitted job can poll it incrementally.
        """
        vetted = self._vet(params)
        task, workspace, agents_path, mode = (
            vetted["task"], vetted["workspace"], vetted["agents_path"], vetted["mode"])
        agent_name, capped = vetted["agent"], vetted["capped"]
        workspace_kind = params.get("workspace_kind", self._config.workspace_kind)
        mcp_config = params.get("mcp_config", self._config.mcp_config)
        # Resolved fresh per request through shared setup: one job's models
        # never leak into another's, and identical inputs resolve identically
        # to every other entry point.
        prepared = await prepare_agent_run(
            agent_name,
            workspace=workspace,
            agents_dir=agents_path,
            permission_mode=capped,
            mcp_config_path=mcp_config,
            mode=mode,
            model=params.get("model", self._config.model),
            reasoning_model=params.get("reasoning_model", self._config.reasoning_model),
            collection_model=params.get("collection_model", self._config.collection_model),
            no_collection=params.get("no_collection", self._config.no_collection),
        )
        profile, config, permissions, tools, agent, mcp_manager = prepared
        model = prepared.reasoning
        config.workspace_kind = workspace_kind
        config.docker_image = params.get("docker_image", self._config.docker_image)
        return await run_agent_task(
            task=task,
            model=model,
            agent=agent,
            tools=tools,
            config=config,
            permissions=permissions,
            workspace=workspace,
            events=events,
            workspace_kind=workspace_kind,
            docker_image=config.docker_image,
            docker_host=params.get("docker_host", self._config.docker_host),
            mcp_manager=mcp_manager,
            agents_dir=agents_path,
            resume=params.get("resume"),
            collection_model=prepared.collection,
            collection_policy=prepared.collection_policy,
        )

    async def _run(self, params: dict[str, Any]) -> dict[str, Any]:
        """Blocking run: execute to completion and return the full event list."""
        events = EventStore()
        result = await self._execute(params, events)
        return {
            "success": result.success,
            "final_message": result.final_message,
            "turns": result.turns,
            "session_id": events.session_id,
            "events": events.get_all(),
        }

    # --- Job queue (submit → poll/stream → result/cancel) ---------------------

    def _jobs(self) -> "JobManager":
        if self._job_manager is None:
            self._job_manager = JobManager(
                max_jobs=self._config.max_jobs,
                max_retained=self._config.max_retained_jobs,
                retain_seconds=self._config.job_retain_seconds,
            )
        return self._job_manager

    def _require_job(self, params: dict[str, Any]) -> "Job":
        job_id = params.get("job_id")
        if not job_id or not isinstance(job_id, str):
            raise InvalidParams("params.invalid", "params.job_id must be a non-empty string")
        job = self._jobs().get(job_id)
        if job is None:
            raise ValueError(f"Unknown job_id: {job_id}")
        return job

    async def _submit(self, params: dict[str, Any]) -> dict[str, Any]:
        # Refused synchronously, never queued to fail later (#790, #791).
        task = self._vet(params)["task"]
        events = EventStore()
        job = self._jobs().submit(
            lambda j: self._execute(params, j.events),
            task=task,
            events=events,
        )
        return {"job_id": job.id, "state": job.state.value, "session_id": job.session_id}

    def _status(self, params: dict[str, Any]) -> dict[str, Any]:
        job = self._require_job(params)
        return {
            "job_id": job.id,
            "state": job.state.value,
            "done": job.done,
            # None while queued/running or cancelled; a bool once the run finished.
            "success": job.success,
            "session_id": job.session_id,
            "turns": job.result.turns if job.result else 0,
            "error": job.error,
            "event_count": job.events.count(),
        }

    def _job_events(self, params: dict[str, Any]) -> dict[str, Any]:
        job = self._require_job(params)
        cursor = params.get("cursor")
        if cursor is None:
            cursor = 0
        # Strict: no coercion of strings, floats or bools, and negatives are
        # refused rather than clamped so the returned cursor never points
        # before events already delivered (#1090).
        if type(cursor) is not int or cursor < 0:
            raise InvalidParams("params.invalid", "params.cursor must be an integer >= 0")
        new_events = job.events.get_since(cursor)
        return {
            "job_id": job.id,
            "state": job.state.value,
            "done": job.done,
            "events": new_events,
            "cursor": cursor + len(new_events),
        }

    def _result(self, params: dict[str, Any]) -> dict[str, Any]:
        job = self._require_job(params)
        if not job.done:
            return {"job_id": job.id, "state": job.state.value, "ready": False}
        return {
            "job_id": job.id,
            "state": job.state.value,
            "ready": True,
            "success": job.result.success if job.result else False,
            "final_message": job.result.final_message if job.result else "",
            "turns": job.result.turns if job.result else 0,
            "session_id": job.session_id,
            "error": job.error,
            "events": job.events.get_all(),
        }

    def _cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        job = self._require_job(params)
        cancelled = self._jobs().cancel(job.id)
        return {"job_id": job.id, "cancelling": cancelled, "state": job.state.value}

    def _list_jobs(self, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "jobs": [
                {"job_id": j.id, "state": j.state.value, "task": str(j.task)[:120]}
                for j in self._jobs().list()
            ]
        }

    async def serve(self) -> None:
        ensure_secure_config(self._config)
        if self._config.model_max_concurrency:
            # Cap concurrent provider calls across all in-flight jobs (pairs with
            # the job-concurrency semaphore to bound total provider load).
            from garuda.model.governor import set_max_concurrency

            set_max_concurrency(self._config.model_max_concurrency)
        server = await asyncio.start_server(
            self._connection_handler,
            self._config.host,
            self._config.port,
        )
        addrs = ", ".join(str(sock.getsockname()) for sock in server.sockets or [])
        # Same reason as the token banner: this is the last thing printed before the
        # loop blocks, so unflushed it never reaches a redirected stdout.
        print(f"Garuda JSON-RPC server listening on {addrs}", flush=True)
        async with server:
            await server.serve_forever()

    async def _connection_handler(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        admitted = run_admitted = False
        try:
            # Replace the oldest untrusted header read when full, rather than
            # letting idle peers prevent a fresh client from authenticating.
            if len(self._header_reads) >= MAX_HEADER_CONNECTIONS:
                oldest = next(iter(self._header_reads))
                self._header_reads.pop(oldest)
                oldest.cancel()

            async def read_headers():
                async with asyncio.timeout(HEADER_READ_TIMEOUT):
                    return await reader.readuntil(b"\r\n\r\n")

            header_read = asyncio.create_task(read_headers())
            self._header_reads[header_read] = None
            try:
                raw = await header_read
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                return  # This header read was evicted to admit a fresh client.
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                return
            finally:
                self._header_reads.pop(header_read, None)
            header, _, body_bytes = raw.partition(b"\r\n\r\n")
            headers: dict[str, str] = {}
            for line in header.split(b"\r\n")[1:]:
                if b":" in line:
                    key, _, value = line.partition(b":")
                    headers[key.decode("utf-8", "replace").strip().lower()] = value.decode(
                        "utf-8", "replace"
                    ).strip()
            # A client-declared Content-Length is untrusted input. Without a ceiling,
            # `Content-Length: 5000000000` has the server allocating toward 5 GB
            # before any auth check runs; a non-numeric value used to raise straight
            # out of the handler.
            try:
                length = int(headers.get("content-length", 0) or 0)
            except ValueError:
                _write_simple(writer, b"HTTP/1.1 400 Bad Request", "Invalid Content-Length")
                await writer.drain()
                return
            if length < 0 or length > MAX_REQUEST_BODY_BYTES:
                _write_simple(
                    writer,
                    b"HTTP/1.1 413 Payload Too Large",
                    f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes",
                )
                await writer.drain()
                return
            if len(body_bytes) > MAX_REQUEST_BODY_BYTES:
                _write_simple(
                    writer,
                    b"HTTP/1.1 413 Payload Too Large",
                    f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes",
                )
                await writer.drain()
                return
            refusal = self._auth_refusal(headers)
            if refusal is not None:
                _write_simple(writer, b"HTTP/1.1 401 Unauthorized", refusal, code=UNAUTHORIZED_CODE)
                await writer.drain()
                return
            # No await between checking capacity and acquiring an available slot.
            if self._connection_slots.locked():
                _write_simple(writer, b"HTTP/1.1 503 Service Unavailable", "Too many requests")
                await writer.drain()
                return
            await self._connection_slots.acquire()
            admitted = True
            if length and len(body_bytes) < length:
                try:
                    body_bytes += await asyncio.wait_for(
                        reader.readexactly(length - len(body_bytes)), timeout=REQUEST_READ_TIMEOUT
                    )
                except (asyncio.TimeoutError, asyncio.IncompleteReadError):
                    return
            try:
                payload = json.loads(body_bytes.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                payload = None
            if isinstance(payload, dict):
                if payload.get("method") == "run":
                    # Long runs have their own bounded capacity. Control calls
                    # must still be able to observe and cancel work.
                    if self._run_slots.locked():
                        _write_simple(writer, b"HTTP/1.1 503 Service Unavailable", "Too many runs")
                        await writer.drain()
                        return
                    await self._run_slots.acquire()
                    run_admitted = True
                    self._connection_slots.release()
                    admitted = False
                response = await self.handle(payload, headers=headers)
            else:
                # Malformed body or a JSON scalar/array: return a proper parse error
                # instead of letting payload.get(...) raise and silently drop the socket.
                response = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": PARSE_ERROR_CODE, "message": "Parse error: body must be a JSON object"},
                }
            if response is None:
                # A notification: JSON-RPC 2.0 sends no response object.
                writer.write(b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                return
            status = b"HTTP/1.1 200 OK"
            if response.get("error", {}).get("code") == UNAUTHORIZED_CODE:
                status = b"HTTP/1.1 401 Unauthorized"
            body = json.dumps(response, default=str).encode("utf-8")
            writer.write(
                status
                + b"\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode("utf-8")
                + body
            )
            await writer.drain()
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            finally:
                if admitted:
                    self._connection_slots.release()
                if run_admitted:
                    self._run_slots.release()


async def serve(config: ServerConfig) -> None:
    server = JsonRpcServer(config)
    await server.serve()
