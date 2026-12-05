"""Giving an ACP asker the ``consult`` tool, only where it is proved (plan task G.3, #170).

``AcpConsultHost`` is what an ACP runtime asks, after ``initialize`` and before
``session/new``, for the ``mcpServers`` entry to send. It answers with an empty list unless the
exact adapter identity that connected passes :class:`~garuda.consult.transports.TransportPolicy`
(all three gates supported and implemented), the role has consult targets, and the broker
could start. Every other case leaves the adapter exactly as it was and records why in
``unavailable``; nothing here is a fallback to a weaker mechanism.

Permission requests are auto-allowed only when a per-adapter reader of the *structured*
request names the ``garuda-consult`` server and its ``consult`` tool for this live session.
A tool's display title is never consulted, and any adapter without such a reader gets the
ordinary approval flow.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from garuda.consult.broker import ConsultBroker
from garuda.consult.transports import DEFAULT, Exposure, TransportPolicy

logger = logging.getLogger(__name__)

SERVER_NAME = "garuda-consult"
TOOL_NAME = "consult"
#: The one stable code for a consult grant whose tool is not offered (the gate's own code).
UNSUPPORTED = Exposure(exposed=False, reason="").code
CONFINED_REASON = "a confined run has no host consult socket"
FLOW_STEP_REASON = "flow steps do not attach a consult host"
#: The reason can carry the adapter-reported name and version, so it is kept to one
#: printable, bounded line before it is stored or printed.
MAX_REASON = 300


def trusted_command() -> tuple[str, list[str]]:
    """An absolute executable that runs the MCP server: the ``garuda`` script installed beside
    this interpreter if there is one, else this interpreter running the module."""
    interpreter = Path(sys.executable)
    script = interpreter.parent / "garuda"
    if script.is_file() and os.access(script, os.X_OK):
        return str(script.absolute()), ["_consult-mcp"]
    return str(interpreter.absolute()), ["-m", "garuda.interfaces.consult_mcp"]


def server_entry(endpoint) -> dict:
    """The ``session/new`` ``mcpServers`` item. Holds the token: build it only after the token
    is registered with the redactor and never log it (use :func:`describe`)."""
    command, args = trusted_command()
    return {"name": SERVER_NAME, "command": command, "args": args,
            "env": [{"name": "GARUDA_CONSULT_ENDPOINT", "value": endpoint.path},
                    {"name": "GARUDA_CONSULT_TOKEN", "value": endpoint.token}]}


def describe(entry: dict) -> dict:
    """The same entry with every environment value masked, for logs and exports."""
    shown = dict(entry)
    shown["env"] = [{"name": item.get("name"), "value": "[masked]"}
                    for item in entry.get("env", [])]
    return shown


class AcpConsultHost:
    def __init__(self, service, *, targets, workspace: str, root_session: str | None = None,
                 policy: TransportPolicy | None = None):
        self._service = service
        self._targets = list(targets or [])
        self._workspace = workspace
        self._root = root_session
        self._policy = policy or DEFAULT
        self._broker: ConsultBroker | None = None
        self.unavailable = ""

    @property
    def exposed(self) -> bool:
        return self._broker is not None

    @property
    def has_targets(self) -> bool:
        return bool(self._targets)

    def exposure(self) -> dict:
        """What ``session meta`` records about whether the consult tool was offered."""
        if self.exposed:
            return {"exposed": True}
        return {"exposed": False, "code": UNSUPPORTED,
                "reason": self.unavailable or "the consult tool was not offered"}

    async def mcp_servers(self, agent_info, *, session_id: str, pid: int | None) -> list[dict]:
        info = agent_info if isinstance(agent_info, dict) else {}
        package, version = str(info.get("name") or ""), str(info.get("version") or "")
        if not self._targets:
            return self._refuse("this role has no consult targets")
        decision = self._policy.exposure(package, version)
        if not decision.exposed:
            return self._refuse(decision.reason)
        if pid is None:
            return self._refuse("the adapter process is not known")
        quiesce = self._policy.quiesce[(package, version)]
        try:
            if self._broker is None:
                self._broker = ConsultBroker(
                    self._service, asker_session=session_id, root_session=self._root or session_id,
                    workspace=self._workspace, pid=pid, quiesce=quiesce)
                endpoint = await self._broker.start()
            else:  # a resumed session: the earlier endpoint stops working
                endpoint = self._broker.rotate()
        except Exception:
            logger.warning("consult endpoint could not start; the tool is not exposed",
                           exc_info=False)
            await self.close()
            return self._refuse("the consult endpoint could not start")
        self.unavailable = ""
        return [server_entry(endpoint)]

    def allows_permission(self, params, agent_info, *, agent_session_id: str | None) -> bool:
        """Auto-allow only this tool, identified structurally, for the live session."""
        if self._broker is None or not isinstance(params, dict) or not agent_session_id:
            return False
        if params.get("sessionId") != agent_session_id:
            return False
        info = agent_info if isinstance(agent_info, dict) else {}
        key = (str(info.get("name") or ""), str(info.get("version") or ""))
        reader = self._policy.identity.get(key)
        if reader is None:
            return False
        try:
            return tuple(reader(params) or ()) == (SERVER_NAME, TOOL_NAME)
        except Exception:
            return False

    def _refuse(self, reason: str) -> list[dict]:
        self.unavailable = reason
        return []

    async def close(self) -> None:
        broker, self._broker = self._broker, None
        if broker is not None:
            await broker.close()


def record_exposure(host, store, session_id: str, *, confined: bool = False,
                    emit=None) -> dict | None:
    """Report a role's consult grant that is not usable, instead of leaving it silent (#655).

    Records ``consult_exposure`` in the session's meta (also when exposed, so a resumed
    session's earlier refusal is replaced) and, when the tool is not offered, prints one
    stderr notice. A role without consult targets records and prints nothing. Which adapters
    are exposed is decided elsewhere; this only reports the outcome.
    """
    if host is None or not host.has_targets:
        return None
    if confined:
        exposure = {"exposed": False, "code": UNSUPPORTED, "reason": CONFINED_REASON}
    else:
        exposure = host.exposure()
    if not exposure["exposed"]:
        text = "".join(ch if ch.isprintable() else " " for ch in str(exposure["reason"]))
        exposure = {**exposure,
                    "reason": " ".join(text.split())[:MAX_REASON] or "the consult tool was not offered"}
    try:
        store.update_meta(session_id, {"consult_exposure": exposure})
    except Exception:
        logger.warning("could not record the consult exposure for %s", session_id, exc_info=False)
    if not exposure["exposed"]:
        line = f"[garuda] consult not offered: {exposure['code']}: {exposure['reason']}"
        if emit is None:
            print(line, file=sys.stderr)
        else:
            emit(line)
    return exposure


class _Unattached:
    """A consult grant with no host to offer it: never exposed, for ``record_exposure``."""

    has_targets = True

    def __init__(self, reason: str):
        self._reason = reason

    def exposure(self) -> dict:
        return {"exposed": False, "code": UNSUPPORTED, "reason": self._reason}


def record_unattached(store, session_id: str, *, targets, reason: str = FLOW_STEP_REASON,
                      emit=None) -> dict | None:
    """Report a consult grant that a caller attaching no consult host cannot use (#927).

    A flow step never attaches a consult host, so its role's ``consult`` targets are inert;
    this records the same ``consult_exposure`` (code ``consult.transport_unsupported``) as
    :func:`record_exposure`. No targets records and prints nothing.
    """
    if not targets:
        return None
    return record_exposure(_Unattached(reason), store, session_id, emit=emit)
