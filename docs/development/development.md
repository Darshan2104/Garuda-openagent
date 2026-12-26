# Development

## Local checks

```bash
pip install -e ".[dev]"
pytest -q
ruff check garuda tests
python scripts/check_docs.py
```

Run narrow tests before broad tests. The full suite is safe to run in parallel with `pytest -q -n auto` (pytest-xdist, part of `.[dev]`); CI runs it that way.

On pull requests, CI gates on the pinned `test` job (Ubuntu and macOS), the wheel install, the docs contract, and the contract matrix. The non-blocking `latest dependencies` and `live sandbox` jobs run on every push to `main`, nightly, and on manual dispatch, not on pull requests, so hosted macOS runners are not exhausted when several pull requests are open. Trigger them for a branch with `gh workflow run CI --ref <branch>`.

Live integrations are intentionally opt-in: Harbor needs `.[eval]`, tmux needs the system binary (3.2 or newer), Docker needs a reachable daemon, and macOS Seatbelt checks need `GARUDA_LIVE_SANDBOX=1`.

The autouse test isolation gives settings, sessions, leases, and the derived
recovery store a fresh owner for every test. It removes an inherited
`GARUDA_RECOVERY_ROOT` and `GARUDA_TRIGGERS_ROOT`, so ordinary pytest cannot write fixture recovery records
or settings into an operator-selected store. The regression creates its own
owner-private canary and runs the complete recovery owner suite against the
inherited override:

```bash
pytest tests/test_store_isolation.py -q -p no:cacheprovider
```

## Guarantee tests and planted bugs

A test that shows a guarantee holds on healthy code says nothing about whether
it would notice the guarantee breaking. The rule: **a new guarantee test comes
with its planted-bug run.** `tests/planted_bugs.py` runs a scenario twice, once
as is (it must pass) and once with a named fault switched on (it must fail with
an assertion matching the fault's expected text, normally the stop code):

```python
from tests.planted_bugs import Fault, assert_catches

def _guard_sees_nothing(mp):
    mp.setattr(no_edits.NoEditsGuard, "check", lambda self: no_edits.GuardResult())

def test_a_read_only_step_that_changes_the_workspace(tmp_path):
    assert_catches(_read_only_writes, Fault("guard-sees-nothing", _guard_sees_nothing,
                                            r"stopped with None"), tmp_path)
```

A scenario takes a fresh directory (sync or async) and builds its own
workspace there; it selects its own session or flow by workspace or returned id,
because both runs share one test store. It puts the observed value in each
assertion message. A planted run that still passes is reported as a failing
test ("was not caught"); one that fails for another reason, or crashes, is a
failure or error too. Faults are `pytest.MonkeyPatch` switches inside tests,
undone after the run; no fault switch ships in `garuda/` or in the fake ACP
agent.

`tests/test_planted_bugs.py` covers an approval bound to a stale candidate
(`flow.review_stale_candidate`), a read-only step that changes the workspace
(`flow.no_edits_changed`), a stale workspace-bound artifact (`flow.input_stale`),
a confined no-edits denial answered as an allow (on the fake ACP agent), and a
reviewer that sees coder free text. `tests/test_flow_signoff.py` adds a
sign-off answer read for another artifact digest (`flow.signoff_rejected`
instead of a new `flow.signoff_wait`).

Deferred: planted-bug runs for the older guarantee tests beyond these five; a CI
check that enforces the rule (it is a review rule for now); fault profiles in
the fake ACP agent; a pytest marker or plugin form of the helper.

## Real harness sessions

`tests/test_acp_session_replay.py` replays short, real Claude Code and Codex turns
through the adapter code. [Session recordings](session-recordings.md) says how to
record a new adapter version and what to do when a replay fails.

## Owned ACP Docker lifecycle checks

On Linux with a reachable Docker daemon, build the stdlib-only protocol fixture
and opt in to actual confinement and daemon cleanup checks:

```bash
docker build -t garuda-owned-acp-fixture:local -f tests/fixtures/owned-acp.Dockerfile .
GARUDA_LIVE_OWNED_DOCKER=1 python3.12 -m pytest tests/test_owned_role.py tests/test_web_run_starts.py -k 'proves_daemon or dashboard_acp_ask' -q
```

These exercise source/Git write denial, usable scratch, normal exit, active
cancellation, timeout, cleanup failure, foreign identity and resource-record
disagreement. The fixture uses no vendor login or provider network. If the test
runner itself is in Docker, use `--init`, make its Docker CLI/daemon reachable,
and mount the test temporary directory at the same absolute host/container path
so sibling containers see the fixture workspace. Ordinary pytest does not opt in.

The same variable runs an orchestrate step's read-only sessions on the daemon (normal
end, stop, killed owner, review round, dashboard); without it they use a stand-in client:

```bash
GARUDA_LIVE_OWNED_DOCKER=1 python3.12 -m pytest tests/test_orchestrate_owned_readonly.py -k live -q
```

## Documentation contract (P0.3)

CI fails on broken local Markdown links, unexpected nested `README.md` files,
hand-maintained test-count claims, duplicate table rows and pipe-row blocks
missing a header delimiter in maintained user docs. Fenced code examples are
excluded from the delimiter check. These checks are stdlib-only and never fetch
remote URLs:

```bash
python scripts/check_docs.py
pytest tests/test_docs_contract.py -q
```

After installing Garuda, validate fenced and inline CLI examples against the
real argparse command tree:

```bash
python scripts/check_docs.py --commands
pytest tests/test_docs_commands.py -q
```

It also fails when a public command (any subcommand not hidden from `--help`)
is never run in a `docs/use-cases/` page or `docs/reference/cheat-sheet.md`:
every new command needs a demonstration, not only a reference row.

The reference pages are checked against the code by
`tests/test_docs_reference.py` (part of the ordinary test suite):

- every public command needs a ``### `garuda …` `` section in
  `docs/reference/cli.md` with an example, every public flag of that command
  must be named in its section, and a flag row naming a flag the command does
  not accept fails;
- every error, refusal or stop code the package emits (a dotted literal such as
  `flow.step_silent` in one of the code namespaces, or a code that leads an
  `Error: CODE:` message) must appear in backticks in
  `docs/reference/troubleshooting.md`, normally as a row of its
  "Error and stop codes" index. A literal in a code namespace that is not a
  code (a configuration path, a file name) goes in the test's `NOT_CODES`.

```bash
pytest tests/test_docs_reference.py -q
```

Command validation covers `README.md` and user-facing documentation under
`docs/`, including any new documentation directory. It excludes the
contributor architecture/module/backlog/changes pages plus archive, roadmap,
design, and plan records because those may intentionally describe historical
or proposed commands. A deliberately non-executing example can use
`docs-command-ignore` on its fence or line, but exceptions should remain rare
and reviewable.

Only the root `README.md` may exist; historical counts under `docs/archive/`
are exempt. Any other exception must be added explicitly to
`scripts/check_docs.py` with reviewer approval. Do not hand-maintain test
counts in `README.md`, `AGENTS.md`, or `docs/` — cite the CI run instead.

## Documentation site

Install the dedicated site dependencies and run a local preview:

```bash
pip install -e ".[site]" -c constraints.txt
mkdocs serve
```

Before opening a documentation pull request, build the same strict site used by
CI and GitHub Pages:

```bash
mkdocs build --strict
python scripts/check_diagram_links.py site
```

The strict build fails on a page missing from the `nav` in `mkdocs.yml`, a
broken link, or a link to a missing anchor. `check_diagram_links.py` does the
same for Mermaid `click` targets, which MkDocs cannot see. Interactive command
builders (`data-garuda-builder` blocks) have each choice validated by
`check_docs.py --commands`.

Pull requests validate the site but never deploy it. A successful merge to
`main` builds and publishes the `site/` artifact through GitHub's official Pages
actions.

## Reproducible dependency checks

```bash
pip install -e ".[dev,eval]" -c constraints.txt
pytest -q
```

The project also needs a dependency check without `constraints.txt` before releases because users install from the declared compatible ranges. LiteLLM is supported from 1.87.0, the verified baseline that consumes `_skip_mcp_handler` before building provider SDK kwargs. Garuda sets that private integration flag because its `Model` boundary transports inference and ordinary function schemas while Garuda owns tool and MCP execution; pinned and newest dependency checks must exercise real local HTTP completion and streaming requests with tools so an upstream change fails at the transport boundary. MCP is deliberately capped below 2 until an HTTP transport migration is implemented and tested. Pydantic is capped below 2.14 because the supported MCP 1.19 release imports `eval_type_backport`, which Pydantic 2.14 removed. The measurement constraints pin the verified Pydantic 2.13.5 release; raising that cap requires checking MCP imports and both transport contracts.

## Change discipline

- Add regression coverage at the lowest layer that would have caught the bug.
- Keep security and workspace behavior fail-closed.
- Update relevant docs and durable context when a public boundary or safety claim changes.
- Use `AGENTS.md` as the contributor contract.
