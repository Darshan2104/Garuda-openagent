"""Identifier validators must reject a trailing newline (issue #1096).

In Python ``$`` also matches just before a final ``\\n``, so a ``^...$`` pattern
used with ``.match`` accepts ``"name\\n"``. Each validator below guards an id or
file name and must refuse it.
"""

import pytest

from garuda.agents.resolve import _NAME as AGENT_NAME
from garuda.context.tags import _FULL_ID
from garuda.core.project_identity import ProjectIdentityError, validate_name
from garuda.interfaces.web import routes
from garuda.interfaces.web.http import serve_static
from garuda.model.transports import _NODEID_RE
from garuda.observability.ledger import _token

_UUID = "0123abcd-0123-4567-89ab-0123456789ab"


@pytest.mark.parametrize("pattern, valid", [
    (AGENT_NAME, "reviewer"),
    (_FULL_ID, _UUID),
    (_NODEID_RE, "tests/test_x.py::test_y"),
    (routes._APPROVAL_ID, "appr_1"),
    (routes._DIGEST, "a" * 64),
])
def test_pattern_rejects_trailing_newline(pattern, valid):
    assert pattern.match(valid)
    assert not pattern.match(valid + "\n")


def test_ledger_token_rejects_trailing_newline():
    assert _token("model-1")
    assert not _token("model-1\n")


def test_project_name_rejects_trailing_newline():
    assert validate_name("my-project") == "my-project"
    with pytest.raises(ProjectIdentityError):
        validate_name("my-project\n")


def test_static_asset_rejects_trailing_newline(tmp_path):
    (tmp_path / "app.js").write_text("1")
    assert serve_static("app.js", tmp_path).status == 200
    assert serve_static("app.js\n", tmp_path).status == 400


def test_route_patterns_reject_trailing_newline():
    assert any(p.match("/api/scenarios") for _m, p, _h in routes._ROUTES)
    assert not any(p.match("/api/scenarios\n") for _m, p, _h in routes._ROUTES)
