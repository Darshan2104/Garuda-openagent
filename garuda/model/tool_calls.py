"""Provider-neutral tool-call parsing and streamed-fragment assembly.

Kept apart from ``litellm_model`` so the streaming accumulator, the loop and the
CLI can use it without importing litellm, which costs seconds at startup.
"""

import json
import uuid

from garuda.types import ToolCall

TOOL_ARG_PARSE_ERROR_KEY = "__tool_arg_parse_error__"


def _parse_tool_calls(raw_calls: list) -> list[ToolCall]:
    parsed: list[ToolCall] = []
    for call in raw_calls:
        fn = call.function if hasattr(call, "function") else call.get("function", {})
        name = fn.name if hasattr(fn, "name") else fn.get("name", "")
        raw_args = fn.arguments if hasattr(fn, "arguments") else fn.get("arguments", "{}")
        if isinstance(raw_args, str):
            try:
                arguments = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError as exc:
                arguments = {TOOL_ARG_PARSE_ERROR_KEY: f"Malformed tool arguments ({exc}): {raw_args[:2000]}"}
        else:
            arguments = raw_args or {}
        if not isinstance(arguments, dict):
            arguments = {
                TOOL_ARG_PARSE_ERROR_KEY: f"Tool arguments must be an object, got: {str(arguments)[:2000]}"
            }
        call_id = call.id if hasattr(call, "id") else call.get("id", str(uuid.uuid4()))
        parsed.append(ToolCall(id=call_id, name=name, arguments=arguments))
    return parsed


def _merge_tool_fragment(tool_frags: dict, frag: dict) -> None:
    """Fold a streamed tool-call fragment into per-call accumulators.

    ``index`` is the natural key, but not every provider sends one. Coercing a
    missing index to 0 (as this did) merged *every* parallel tool call of the turn
    into a single slot, so the model's second and third calls silently vanished
    and their arguments were concatenated onto the first.
    """
    index = frag.get("index")
    if index is not None:
        key: object = index
    elif frag.get("id"):
        # No index: the id identifies the call.
        key = f"id:{frag['id']}"
    elif tool_frags:
        # Neither index nor id: a bare argument fragment continuing the open call.
        key = next(reversed(tool_frags))
    else:
        key = 0
    slot = tool_frags.setdefault(key, {"id": None, "name": None, "arguments": ""})
    _merge_slot(slot, frag)


def _ordered_slots(tool_frags: dict) -> list[dict]:
    """Accumulated calls in provider order.

    Sorting is only meaningful when every key is an index; a mixed int/str key set
    (some providers send an index, some only an id) would raise on comparison, so
    fall back to insertion order — which is the arrival order anyway.
    """
    if tool_frags and all(isinstance(key, int) for key in tool_frags):
        return [slot for _, slot in sorted(tool_frags.items())]
    return list(tool_frags.values())


def _merge_slot(slot: dict, frag: dict) -> None:
    if frag.get("id"):
        slot["id"] = frag["id"]
    if frag.get("name"):
        slot["name"] = frag["name"]
    if frag.get("arguments"):
        slot["arguments"] += frag["arguments"]
