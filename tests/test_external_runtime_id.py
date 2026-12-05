"""One shared answer to "is this session's active runtime an external (ACP) harness" (#930)."""

from __future__ import annotations

import pytest

import garuda.core.session_fork as session_fork
import garuda.eval.paired_report as paired_report
from garuda.runtime.session import external_runtime_id

NATIVE = {"kind": "native", "runtime_id": "native"}
ACP_CLAUDE = {"kind": "acp", "runtime_id": "claude"}


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        # ACP last segment names its harness.
        ({"runtime_segments": [NATIVE, ACP_CLAUDE]}, "claude"),
        # A native segment after a reclaim wins over a stale acp: model.
        ({"runtime_segments": [ACP_CLAUDE, NATIVE], "model": "acp:claude/haiku"}, None),
        # Legacy metadata without segments falls back to the acp: model prefix.
        ({"model": "acp:claude/haiku"}, "claude"),
        ({"model": "acp:codex"}, "codex"),
        ({"runtime_segments": [], "model": "acp:codex"}, "codex"),
        # Native model with no usable segments is not external.
        ({"model": "openai/gpt-5"}, None),
        ({"runtime_segments": [], "model": "openai/gpt-5"}, None),
        ({}, None),
        # Missing harness id falls back to agent, then "unknown".
        ({"runtime_segments": [{"kind": "acp"}], "agent": "claude"}, "claude"),
        ({"runtime_segments": [{"kind": "acp", "runtime_id": ""}]}, "unknown"),
        ({"model": "acp:", "agent": "gemini"}, "gemini"),
        ({"model": "acp:"}, "unknown"),
        # A non-dict last segment falls through to the model fallback.
        ({"runtime_segments": [NATIVE, "bogus"], "model": "acp:claude"}, "claude"),
        ({"runtime_segments": ["bogus"], "model": "native"}, None),
    ],
)
def test_external_runtime_id(meta, expected):
    assert external_runtime_id(meta) == expected


def test_non_mapping_meta_is_not_external():
    assert external_runtime_id(None) is None  # type: ignore[arg-type]


def test_callers_share_the_single_helper():
    assert not hasattr(paired_report, "_external_runtime_id")
    assert paired_report.external_runtime_id is external_runtime_id
    assert session_fork.external_runtime_id is external_runtime_id
