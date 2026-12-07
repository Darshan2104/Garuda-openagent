import re
import time
import uuid

from garuda.core.side_effects import LAUNCH_DIR, is_backgrounding, read_launch, wrap_launch
from garuda.tools.background import _unsupported_backend
from garuda.tools.protocol import ToolContext, ToolEffect, positive_int, positive_number
from garuda.types import ToolResult
from garuda.workspace.protocol import Environment

# Applied when the caller sets no timeout and there is no wall-clock budget to
# derive one from. Mirrors the environment-layer default.
DEFAULT_TIMEOUT_SEC = 120.0

# Never squeeze a command below this, however little budget is left: a one-second
# ceiling turns every command into a failure and teaches the model nothing.
MIN_COMMAND_TIMEOUT_SEC = 15.0

BUDGET_CAPPED_NOTE = (
    "\n\n[budget] This command was capped at {capped:.0f}s (you asked for {asked:.0f}s) "
    "because only {remaining:.0f}s of the run's wall-clock budget remain. A single command "
    "may not consume the rest of the run."
)

# A foreground `sleep` at least this long earns the background-wait hint.
SLEEP_HINT_MIN_SEC = 10.0

SLEEP_HINT_NOTE = (
    "\n\n[hint] {what} To wait for a job, start "
    "it with bash_background and call task_output(task_id=..., wait_seconds=N, "
    "until=\"<regex>\"): it returns as soon as the job exits or prints the pattern, in one call."
)

# `sleep N` alone, or followed by `&&` / `;` and one simple check. Anything with
# a further separator, a loop, a subshell or a background `&` is left alone.
_SLEEP_COMMAND = re.compile(
    r"\s*sleep\s+(\d+(?:\.\d+)?)([smh]?)\s*(?:(?:&&|;)\s*([^;&|\n`$()<>]+(?:\|[^;&|\n`$()<>]+)?))?\s*;?\s*"
)
_SLEEP_UNITS = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0}


def foreground_sleep_seconds(command: str) -> float | None:
    """Seconds a command spends in a leading foreground ``sleep``, or None.

    Conservative on purpose: only ``sleep N`` by itself, or followed by one
    cheap check (``sleep 30 && cat log``, ``sleep 5; curl -s url | head``), is
    recognised. Loops, compound commands and anything ambiguous return None.
    """
    match = _SLEEP_COMMAND.fullmatch(command)
    if match is None:
        return None
    rest = (match.group(3) or "").strip()
    if rest.split(" ", 1)[0] in {"sleep", "while", "until", "for", "if", "do", "then"}:
        return None
    return float(match.group(1)) * _SLEEP_UNITS[match.group(2)]


def _sleep_hint(slept: float, timeout: float | None) -> str:
    """The hint, its first sentence true to what the command actually did."""
    if timeout is not None and timeout < slept:
        # The leading sleep outlasted the command's timeout, so it was cut short.
        what = (f"This command asked to sleep {slept:.0f}s in the foreground and was "
                f"killed by its {timeout:.0f}s timeout first.")
    else:
        what = f"This command slept {slept:.0f}s in the foreground."
    return SLEEP_HINT_NOTE.format(what=what)


def _background_usable(env: Environment, ctx: ToolContext) -> bool:
    """Whether bash_background can actually run a task here (offered and supported)."""
    return ("bash_background" not in getattr(ctx, "removed_tools", ())
            and _unsupported_backend(env) is None)


def resolve_timeout(
    requested: float | None,
    deadline_monotonic: float | None,
    fraction: float,
) -> tuple[float | None, float | None, float | None]:
    """Bound a requested timeout by the share of remaining budget a command may use.

    Returns ``(effective, requested, remaining)`` where ``effective`` is what to
    run with and the other two are non-None only when a cap was actually applied,
    so the caller can explain the change to the model.
    """
    if deadline_monotonic is None:
        return (requested if requested is not None else DEFAULT_TIMEOUT_SEC), None, None
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        # Budget already gone: still allow a short command so the agent can write
        # out a final answer rather than being unable to act at all.
        return MIN_COMMAND_TIMEOUT_SEC, requested, 0.0
    ceiling = max(MIN_COMMAND_TIMEOUT_SEC, remaining * fraction)
    asked = requested if requested is not None else DEFAULT_TIMEOUT_SEC
    if asked <= ceiling:
        return asked, None, None
    return ceiling, asked, remaining


class BashTool:
    effect = ToolEffect.MUTATING
    name = "bash"
    #: Per-agent options (H.6): the timeout the command runs with (the most it
    #: may ask for) and a cap on the output returned.
    options_schema = {"timeout_sec": positive_number, "max_output_bytes": positive_int}
    description = (
        "Execute a shell command in the workspace and return stdout, stderr, and exit code. "
        "Set timeout for long builds/tests (default 120s) and cwd to run in a subdirectory."
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command to execute"},
            "timeout": {
                "type": "number",
                "description": "Max seconds to wait before the command is killed (default 120)",
            },
            "cwd": {
                "type": "string",
                "description": "Working directory to run the command in (default: workspace root)",
            },
        },
        "required": ["command"],
    }

    async def execute(
        self,
        arguments: dict,
        env: Environment,
        ctx: ToolContext,
    ) -> ToolResult:
        command = arguments["command"]
        timeout = arguments.get("timeout")
        cwd = arguments.get("cwd")
        limit = ctx.option("bash", "timeout_sec") if hasattr(ctx, "option") else None
        if limit is not None:
            timeout = limit if timeout is None else min(float(timeout), float(limit))
        effective, asked, remaining = resolve_timeout(
            float(timeout) if timeout is not None else None,
            getattr(ctx, "deadline_monotonic", None),
            getattr(ctx, "command_budget_fraction", 0.5),
        )
        kwargs: dict = {"timeout": effective}
        if cwd:
            kwargs["cwd"] = cwd
        # Persistent mode (opt-in, local env): reuse a long-lived shell so cwd/env
        # persist across calls. Falls back to per-call execution otherwise.
        persistent = getattr(ctx, "persistent_shell", False) and hasattr(env, "persistent_execute")
        # A command that backgrounds something is asked to name the process group
        # it leaves behind, so the pre-completion sweep has an exact handle on it
        # instead of a pattern guessed from the command text. Not in persistent
        # mode: there the group belongs to the long-lived shell that serves every
        # command in the run, and sweeping it would kill the session itself.
        instrument = not persistent and is_backgrounding(command)
        launch = None
        if persistent:
            result = await env.persistent_execute(command, **kwargs)
        elif instrument:
            record = f"{LAUNCH_DIR}/{uuid.uuid4().hex[:12]}"
            result = await env.execute(wrap_launch(command, record), **kwargs)
            launch = await read_launch(env, record)
        else:
            result = await env.execute(command, **kwargs)

        failed = result.exit_code != 0
        if not result.stdout and not result.stderr:
            status = f"Command failed with no output (exit {result.exit_code})." if failed \
                else "Command ran successfully with no output."
            output = f"exit_code: {result.exit_code}\n{status}"
        else:
            output = (
                f"exit_code: {result.exit_code}\n"
                f"stdout:\n{result.stdout}\n"
                f"stderr:\n{result.stderr}"
            ).strip()
        from garuda.core.artifact_read_model import source_capture

        completeness = "partial" if result.truncated else "complete"
        omitted_source_bytes = None
        capture_reason = "environment_output_truncated" if result.truncated else None
        if result.truncated:
            output += (
                "\n\n[capture] Command output is partial because the execution "
                "environment truncated its observation."
            )
        cap = ctx.option("bash", "max_output_bytes") if hasattr(ctx, "option") else None
        if cap is not None and len(output.encode("utf-8")) > cap:
            before = len(output.encode("utf-8"))
            prefix = output.encode("utf-8")[:cap].decode("utf-8", errors="ignore")
            if not result.truncated:
                omitted_source_bytes = before - len(prefix.encode("utf-8"))
            output = (prefix
                      + f"\n[output cut at {cap} bytes by tools.options.bash.max_output_bytes]")
            completeness = "partial"
            capture_reason = (
                "environment_and_tool_output_clipped" if result.truncated
                else "tool_output_option_clipped"
            )
        slept = foreground_sleep_seconds(command)
        if slept is not None and slept >= SLEEP_HINT_MIN_SEC and _background_usable(env, ctx):
            output += _sleep_hint(slept, effective)
        if asked is not None:
            output += BUDGET_CAPPED_NOTE.format(
                capped=effective, asked=asked, remaining=remaining or 0.0
            )
        # exit_code is on the metadata, not only in the rendered text: the working
        # state records which verification commands passed, and re-parsing it out of
        # the content would mean regexing a header the model can also produce.
        metadata: dict = {
            "exit_code": result.exit_code,
            "artifact_source": source_capture(
                kind="tool_observation",
                completeness=completeness,
                omitted_source_bytes=omitted_source_bytes,
                identity="bash",
                reason=capture_reason,
            ),
        }
        if launch:
            metadata["launch"] = launch
        return ToolResult(
            tool_call_id="",
            content=output,
            is_error=failed,
            metadata=metadata,
        )
