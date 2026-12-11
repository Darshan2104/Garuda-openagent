"""Convert Garuda EventStore records to ATIF (Agent Trajectory Interchange Format)."""

import json
import uuid
from pathlib import Path
from typing import Any

from garuda import __version__ as _GARUDA_VERSION
from garuda.core.metrics import aggregate_model_metrics
from garuda.eval.costs import duration_ms, estimate_cost, merge_usage


def events_to_atif(
    events: list[dict[str, Any]],
    session_id: str,
    *,
    agent_name: str = "garuda",
    # The running version, not a literal. This was pinned at "0.5.0" and went on
    # being exported long past 1.1.1, stamping the wrong version into every graded
    # trajectory — the field whose whole job is telling you which harness produced
    # a number. Same drift as `serve`'s health endpoint, and equally invisible
    # because nothing compares it to anything.
    agent_version: str = _GARUDA_VERSION,
    model_name: str | None = None,
    instruction: str | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    cost_usd: float | None = None,
) -> dict[str, Any]:
    """Build an ATIF-v1.7 trajectory dict from Garuda event records.

    Args:
        events: Event dicts from ``EventStore.get_all()``.
        session_id: Session identifier for the trajectory.
        agent_name: Agent name for the ATIF agent block.
        agent_version: Agent version string.
        model_name: Optional model name used during the run.
        instruction: Task instruction; inferred from events when omitted.
        prompt_tokens: Optional aggregate prompt token count.
        completion_tokens: Optional aggregate completion token count.
        cost_usd: Optional aggregate cost in USD.

    Returns:
        A dict compatible with Harbor's ATIF ``Trajectory`` schema.
    """
    task = instruction
    success: bool | None = None
    turns: int | None = None
    session_start_ts: str | None = None
    session_end_ts: str | None = None
    if model_name is None:
        for event in events:
            if event.get("type") == "session_start":
                model_name = event.get("payload", {}).get("model") or model_name

    for event in events:
        payload = event.get("payload", {})
        if event.get("type") == "session_start":
            session_start_ts = session_start_ts or event.get("timestamp")
            if not task:
                task = payload.get("task")
        if event.get("type") == "session_end":
            success = payload.get("success")
            turns = payload.get("turns")
            session_end_ts = event.get("timestamp")

    # Accumulate per-step token usage into a lossless total.
    usage_totals: dict[str, int] = {}
    # Per-step costs, summed rather than re-derived from the totals: a step may
    # carry the provider's own figure, which no re-derivation can improve on.
    step_cost_total = 0.0
    priced_steps = 0

    steps: list[dict[str, Any]] = []
    step_id = 1

    if task:
        steps.append(_user_step(step_id, task, _event_timestamp(events[0]) if events else None))
        step_id += 1

    current_agent_step: dict[str, Any] | None = None

    def account(usage: dict[str, Any], call_model: Any, cost: float | None = None) -> float | None:
        """Add one model call to the totals, priced at the model it ran on."""
        nonlocal step_cost_total, priced_steps
        if not usage and cost is None:
            return None
        merge_usage(usage_totals, usage)
        if cost is None:
            cost = estimate_cost(call_model or model_name, usage)
        if cost is not None:
            step_cost_total += cost
            priced_steps += 1
        return cost

    for event in events:
        event_type = event.get("type")
        payload = event.get("payload", {})
        timestamp = event.get("timestamp")

        if event_type == "user_message":
            content = payload.get("content", "")
            if content and (not steps or steps[-1].get("message") != content):
                steps.append(_user_step(step_id, content, timestamp))
                step_id += 1
            current_agent_step = None
            continue

        if event_type == "model_response" and payload.get("accounting") == "auxiliary":
            # A summarizer, verifier or other side call: it counts in the
            # totals but is not a turn of the agent, so it gets no step and
            # does not detach later tool results from the controller's step.
            account(payload.get("usage") or {}, payload.get("model"))
            continue

        if event_type == "model_call_failed":
            # Billed tokens of a failed attempt still belong in the totals.
            account(payload.get("usage") or {}, payload.get("model"))
            continue

        if event_type == "collection" and isinstance(payload.get("attempt_metrics"), list):
            for attempt in payload["attempt_metrics"]:
                if not isinstance(attempt, dict):
                    continue
                reported = attempt.get("cost_usd")
                known = (
                    float(reported)
                    if isinstance(reported, (int, float))
                    and not isinstance(reported, bool)
                    and reported >= 0
                    else None
                )
                account(attempt.get("usage") or {}, attempt.get("model"), known)
            continue

        if event_type == "model_response":
            tool_calls = _tool_calls_from_model_response(payload)
            message = payload.get("content") or ("[tool call]" if tool_calls else "")
            current_agent_step = {
                "step_id": step_id,
                "source": "agent",
                "message": message,
                "timestamp": timestamp,
            }
            if tool_calls:
                current_agent_step["tool_calls"] = tool_calls
            usage = payload.get("usage") or {}
            if usage:
                # Only the fields the ATIF Metrics schema permits.
                step_metrics: dict[str, Any] = {}
                if usage.get("prompt_tokens"):
                    step_metrics["prompt_tokens"] = usage["prompt_tokens"]
                if usage.get("completion_tokens"):
                    step_metrics["completion_tokens"] = usage["completion_tokens"]
                if usage.get("cache_read_tokens"):
                    step_metrics["cached_tokens"] = usage["cache_read_tokens"]
                step_cost = account(usage, payload.get("model"))
                if step_cost is not None:
                    step_metrics["cost_usd"] = step_cost
                if step_metrics:
                    current_agent_step["metrics"] = step_metrics
            steps.append(current_agent_step)
            step_id += 1
            continue

        if event_type == "tool_result" and current_agent_step is not None:
            _append_tool_result(
                current_agent_step,
                tool_name=payload.get("name", "unknown"),
                tool_call_id=payload.get("tool_call_id"),
                content=payload.get("content", ""),
                is_error=payload.get("is_error", False),
            )
            continue

        if event_type == "verification":
            feedback = payload.get("feedback", "")
            approved = payload.get("approved", False)
            label = "approved" if approved else "rejected"
            message = f"[verification {label}] {feedback}".strip()
            steps.append(
                {
                    "step_id": step_id,
                    "source": "agent",
                    "message": message,
                    "timestamp": timestamp,
                }
            )
            step_id += 1
            current_agent_step = None
            continue

        if event_type == "summarization":
            steps.append(
                {
                    "step_id": step_id,
                    "source": "agent",
                    "message": "[context summarized]",
                    "timestamp": timestamp,
                }
            )
            step_id += 1
            current_agent_step = None

    if not steps:
        steps.append(_user_step(1, task or "(no events recorded)", None))

    final_metrics: dict[str, Any] = {"total_steps": len(steps)}
    # Prefer explicit args (caller-provided aggregates); otherwise derive from
    # the per-step usage accumulated above so trajectories are self-contained.
    total_prompt = prompt_tokens if prompt_tokens is not None else usage_totals.get("prompt_tokens")
    total_completion = (
        completion_tokens if completion_tokens is not None else usage_totals.get("completion_tokens")
    )
    if total_prompt is not None:
        final_metrics["total_prompt_tokens"] = total_prompt
    if total_completion is not None:
        final_metrics["total_completion_tokens"] = total_completion
    if usage_totals.get("cache_read_tokens"):
        final_metrics["total_cached_tokens"] = usage_totals["cache_read_tokens"]

    if cost_usd is None and priced_steps:
        cost_usd = round(step_cost_total, 8)
    if cost_usd is None:
        # No per-step usage to sum (e.g. a streamed run that only reported
        # aggregates). Price the totals — cache-aware, so the discounted reads
        # are not charged at the fresh-input rate.
        cost_usd = estimate_cost(
            model_name,
            {
                "prompt_tokens": total_prompt or 0,
                "completion_tokens": total_completion or 0,
                "cache_read_tokens": usage_totals.get("cache_read_tokens", 0),
                "cache_creation_tokens": usage_totals.get("cache_creation_tokens", 0),
            },
        )
    if cost_usd is not None:
        final_metrics["total_cost_usd"] = cost_usd

    # Non-standard aggregates live under the schema's `extra` dict.
    extra: dict[str, Any] = {}
    if success is not None:
        extra["success"] = success
    if turns is not None:
        extra["turns"] = turns
    if usage_totals.get("total_tokens"):
        extra["total_tokens"] = usage_totals["total_tokens"]
    if usage_totals.get("cache_creation_tokens"):
        extra["cache_creation_tokens"] = usage_totals["cache_creation_tokens"]
    session_duration = duration_ms(session_start_ts, session_end_ts)
    if session_duration is not None:
        extra["duration_ms"] = session_duration
    role_metrics = aggregate_model_metrics(events)
    if role_metrics["by_model_binding_role"]:
        extra.update(role_metrics)
    if extra:
        final_metrics["extra"] = extra

    return {
        "schema_version": "ATIF-v1.7",
        "session_id": session_id,
        "agent": {
            "name": agent_name,
            "version": agent_version,
            "model_name": model_name,
        },
        "steps": steps,
        "final_metrics": final_metrics,
        "notes": "Exported from Garuda EventStore",
    }


def save_atif_trajectory(path: str | Path, trajectory: dict[str, Any]) -> None:
    """Write an ATIF trajectory dict to disk as formatted JSON."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(trajectory, indent=2) + "\n", encoding="utf-8")


def _event_timestamp(event: dict[str, Any]) -> str | None:
    return event.get("timestamp")


def _user_step(step_id: int, message: str, timestamp: str | None) -> dict[str, Any]:
    step: dict[str, Any] = {
        "step_id": step_id,
        "source": "user",
        "message": message,
    }
    if timestamp:
        step["timestamp"] = timestamp
    return step


def _tool_calls_from_model_response(payload: dict[str, Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for index, call in enumerate(payload.get("tool_calls") or []):
        call_id = call.get("id") or f"call-{index}-{uuid.uuid4().hex[:8]}"
        calls.append(
            {
                "tool_call_id": call_id,
                "function_name": call.get("name", "unknown"),
                "arguments": call.get("arguments") or {},
            }
        )
    return calls


def _append_tool_result(
    agent_step: dict[str, Any],
    *,
    tool_name: str,
    tool_call_id: str | None = None,
    content: str,
    is_error: bool,
) -> None:
    observation = agent_step.setdefault("observation", {"results": []})
    results = observation.setdefault("results", [])
    tool_calls = agent_step.get("tool_calls") or []
    # Ids already claimed by earlier results in this step. Without this, name
    # matching hands every result of a repeated tool to that tool's *first* call:
    # a turn with two `read_file` calls attributed both outputs to the first one and
    # left the second call with no observation at all, which reads in the trajectory
    # as a call the agent made and never got an answer to.
    claimed = {
        result.get("source_call_id") for result in results if result.get("source_call_id")
    }

    def _unclaimed(candidates: list[dict]) -> str | None:
        for call in candidates:
            call_id = call.get("tool_call_id")
            if call_id and call_id not in claimed:
                return call_id
        return None

    source_call_id = None
    # Prefer exact id match — authoritative, and the only signal that stays correct
    # when results arrive out of order.
    if tool_call_id:
        source_call_id = next(
            (
                call.get("tool_call_id")
                for call in tool_calls
                if call.get("tool_call_id") == tool_call_id
            ),
            None,
        )
    # Then the earliest call of this name that nothing has claimed yet, then the
    # earliest unclaimed call of any name. Both rest on results arriving in call
    # order, which is what the loop appends.
    if source_call_id is None:
        source_call_id = _unclaimed(
            [call for call in tool_calls if call.get("function_name") == tool_name]
        )
    if source_call_id is None:
        source_call_id = _unclaimed(tool_calls)

    result: dict[str, Any] = {"content": content}
    if source_call_id:
        result["source_call_id"] = source_call_id
    if is_error:
        result["extra"] = {"is_error": True}
    results.append(result)
