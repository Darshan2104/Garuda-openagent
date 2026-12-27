# Level 2 · Change code

<span class="gd-level">Level 2</span> Let Garuda edit files and run commands, accept the result only when your own check passes, and choose how much of your machine it can touch.

**After this level you can:**

- fix a bug with Git as the way back;
- approve risky actions yourself, in a terminal chat or in the browser;
- count a run as done only when your test command passes;
- run code you don't trust in Docker or an OS sandbox, with caps on time, turns and cost.

## Before you start

- Garuda is installed and has a model for the native harness (a provider API
  key or a local model, see [Models](../harness/models.md)), or a
  [role](teams.md#run-a-task-as-a-role) on Claude Code or Codex.
- A Git repository with a clean tree, so `git diff` shows only Garuda's work.
- Docker, for the two container recipes only.

Start on your own machine with Git as a safety net. Move to Docker when the
code isn't yours to trust.

```mermaid
flowchart LR
  q{"Do you trust<br/>the code?"} -- yes --> local["Your machine<br/>+ Git safety net"]
  q -- "not fully" --> sandbox["OS sandbox<br/>limits writes and network"]
  q -- no --> docker["Docker, no network<br/>isolation boundary"]
  click local "#fix-a-bug-with-a-git-safety-net"
  click sandbox "#limit-writes-and-network-with-the-os-sandbox"
  click docker "#run-untrusted-code-in-docker"
```

!!! note "Native harness or external harness"
    Unless a recipe says otherwise, the commands here run Garuda's native
    harness (its own agent loop), which needs a provider API key (`--model`, `--mode`, `--agent`,
    `garuda chat`, the dashboard chat, Docker and sandbox workspaces, the
    token and dollar caps, streaming previews). With a Claude Code or Codex
    subscription, run the task as a [role](teams.md#run-a-task-as-a-role) or
    with `--runtime claude`: `--check`, `--deadline-sec`, `--name`, `@name`
    and `--with` work there too, and the harness edits on your machine with
    its own tools.

## Recipes on this page

| Recipe | Use it when | Command |
|---|---|---|
| [Fix a bug with a Git safety net](#fix-a-bug-with-a-git-safety-net) | You have a known bug or failing test in a repository you trust | `garuda run -t "…"` |
| [Preserve files and line endings when editing](#preserve-files-and-line-endings-when-editing) | Your files use CRLF or mixed line endings | the `edit` and `write_file` tools |
| [Chat and approve risky actions yourself](#chat-and-approve-risky-actions-yourself) | You want to steer the work turn by turn | `garuda chat --workspace .` |
| [Work with the agent in your browser](#work-with-the-agent-in-your-browser) | You prefer a visual chat with diffs and approval buttons | `garuda web --allow-workspace . --max-permission smart` |
| [Verify the result with your own check](#verify-the-result-with-your-own-check) | "Done" should mean your test command passes | `garuda run --check "python -m pytest -q" -t "…"` |
| [Inspect post-edit diagnostics](#inspect-post-edit-diagnostics) | Your own Python code calls the edit tools | `result.metadata["diagnostics"]` |
| [Make Garuda prove the fix](#make-garuda-prove-the-fix) | The agent should gather evidence before it stops | `garuda run --mode rigorous -t "…"` |
| [Run untrusted code in Docker](#run-untrusted-code-in-docker) | The repository or its tests aren't yours to trust | `garuda run --workspace-kind docker --no-network -t "…"` |
| [Work inside a container that is already running](#work-inside-a-container-that-is-already-running) | The real environment is a running container | `garuda run --workspace-kind container --container my-dev -t "…"` |
| [Limit writes and network with the OS sandbox](#limit-writes-and-network-with-the-os-sandbox) | You want less risk than a local run but can't use Docker | `garuda run --workspace-kind sandbox -t "…"` |
| [Refuse edits to files that changed since they were read](#refuse-edits-to-files-that-changed-since-they-were-read) | Files may change under the agent | `edit: {contract: versioned}` in an agent |
| [Cap time, turns, and cost](#cap-time-turns-and-cost) | A run should stay small and predictable | `garuda run --deadline-sec 900 --max-turns 30 -t "…"` |
| [Stop a run repeating the same failing call](#stop-a-run-repeating-the-same-failing-call) | A model keeps re-running a command that fails the same way | on by default; `limits:` in an agent |
| [Name a session and build on it](#name-a-session-and-build-on-it) | A later task should know what an earlier one did | `garuda run -t "… @fix-tests …"` |
| [Use a different model for one run](#use-a-different-model-for-one-run) | You want another model or more reasoning for one task | `garuda run --model provider/model -t "…"` |
| [Inspect retry and failed-call usage](#inspect-retry-and-failed-call-usage) | Your code needs the usage of every attempt of a model call | `response.attempt_usage` |
| [Preview a Python import migration](#preview-a-python-import-migration) | You rename an imported name across several Python files | the `python_codemod` tool |

## Fix a bug with a Git safety net

<p class="gd-facts">Changes files: yes · Runs on: your machine · Needs: Git</p>

**Use it when** you have a known bug or failing test in a repository you trust.

```bash
git status
garuda run -t "Fix the failing test in tests/test_parser.py, then run it to confirm"
git diff
```

Keep the result with `git commit`; throw it away with `git restore .` and
delete any new files that `git status` lists.

**What happens**

- The default `build` profile can edit files and run commands, including your
  tests.
- Dangerous commands, such as writing to a raw device, are refused.
- Risky commands, such as `sudo`, `chmod`, recursive `rm`, or piping a download
  into a shell, need approval. `garuda run` has nobody to ask, so they are
  denied and recorded. Use [`garuda chat`](#chat-and-approve-risky-actions-yourself)
  to approve them yourself.
- Garuda records the starting state, so the session's changes stay separate
  from edits that were already there.

**Watch for**

- Start from a clean tree (or commit first) so `git diff` shows only Garuda's
  work.
- `garuda run` has nobody to ask, so a risky command is denied, not paused.

## Preserve files and line endings when editing

<p class="gd-facts">Applies to: local and OS-sandbox workspaces · Nothing to turn on</p>

**Use it when** your files use CRLF, bare CR or mixed line endings and an edit
must not rewrite them.

Local and OS-sandbox workspaces preserve original text line endings. For example,
an agent can issue these tool calls:

```json title="Tool calls"
[
  {"tool":"write_file","arguments":{"path":"example.txt","content":"alpha\r\nbeta\r\ngamma\r\n"}},
  {"tool":"edit","arguments":{"path":"example.txt","old_string":"beta","new_string":"BETA"}}
]
```

**What happens**

The bytes become `b"alpha\r\nBETA\r\ngamma\r\n"`. Bare CR and mixed endings
also survive outside the replacement. When `old_string` matches only after
ignoring indentation, the new lines take the line ending of the lines they
replace and every other line keeps its own ending. `multi_edit` uses the same
local read/write path, and versioned edits hash the original endings, including across paged reads.

**Watch for**

- `edit` and `multi_edit` refuse a file that is not valid UTF-8 on every
  workspace kind, rather than writing back text whose undecodable bytes were
  replaced. Change such a file with `bash`, using a tool that keeps its
  encoding.
- This does not lock out concurrent writers or guarantee rollback after
  cancellation.

??? note "How local writes are staged, and what a replacement does not keep"

    Local writes validate UTF-8, write and fsync a sibling staging file, then replace
    the destination. An unencodable string (such as a lone JSON surrogate) returns a
    tool error and keeps the destination unchanged. When staging is available, a
    full-disk failure before replacement or failed replacement also preserves the
    destination. Existing mode bits and file symlinks are preserved;
    new files use the normal umask. Staging files named `.garuda-write-<hex>.tmp` are
    visible to watchers and Git during writes and may remain after SIGKILL.
    Replacement creates a new inode: hard-link aliases
    retain the previous contents, and ownership, ACLs and extended attributes are not
    copied. Atomic replacement needs directory permission as well as destination
    write permission. If staging creation fails with EACCES, EPERM or EROFS for an
    existing writable regular file, Garuda falls back to truncating and writing the
    already-encoded bytes in place. This allows edits in non-writable directories,
    but a mid-write I/O error can leave a partial or empty file. Encoding failures
    still preserve the original file. Symlink loops return tool errors.
    Docker/remote uploads clean host staging files on failure, but retain `docker cp`
    destination semantics.

## Chat and approve risky actions yourself

<p class="gd-facts">Changes files: yes · Runs on: your machine · Interactive</p>

**Use it when** you want to steer the work turn by turn.

```bash
garuda chat --workspace .
```

**What happens**

- Type a task at the `task>` prompt. The agent works, then waits for the next
  one, keeping the conversation.
- When it wants a risky action, you see
  `[garuda] Approve <action>? [y/N]`. Anything but `y` or `yes` denies it.
  The prompt appears when the profile's own permission mode is `smart`, as
  with the default `build` profile; other profiles deny asks.
- Press ++enter++ on an empty line, or ++ctrl+d++, to finish. ++ctrl+c++
  cancels the turn and ends the chat with `Bye.`; the session is saved as
  `cancelled`.
- Away from that terminal? While the prompt waits, you can answer it from
  another one, or from the dashboard's Approvals page. See
  [answer an approval from elsewhere](parallel.md#answer-an-approval-from-another-terminal-or-the-browser).

Add `--mode readonly` for a read-only chat, or `--agent plan` to discuss a
plan before building it.

## Work with the agent in your browser

<p class="gd-facts">Changes files: yes · Opens: a local web page</p>

**Use it when** you prefer a visual chat with live tool calls, diffs, and
approval buttons.

```bash
garuda web --allow-workspace . --max-permission smart
```

**What happens**

- The dashboard can start native conversations in the directories you
  listed with `--allow-workspace` (repeat the flag for more).
- A browser request can ask for `--max-permission` or something stricter,
  never looser.
- The Chat **Model** picker also lists the external harnesses that are
  installed and logged in, so you can chat on Claude Code or Codex from the
  browser. See [Chat on a runtime](../guides/web-dashboard.md#chat-on-a-runtime).
- You can attach files or URLs as grounding. They are saved under `grounding/`
  in the workspace and read by the agent with its normal tools.

**Watch for**

- The dashboard starts conversations only in directories you listed with
  `--allow-workspace`.
- If the browser abandons an approval, Garuda denies it instead of waiting
  forever.

More in the [Web dashboard guide](../guides/web-dashboard.md).

## Verify the result with your own check

<p class="gd-facts">Changes files: yes · Works with external harnesses too</p>

**Use it when** "done" should mean "your test command passes", not "the agent
says so".

```bash
garuda run --name fix-tests -t "Fix the failing tests by changing src/ only" --check "python -m pytest -q"
```

```text title="What you should see"
[garuda] verification: passed (user-request)
```

**What happens**

- After the session ends, Garuda runs each `--check` command (repeat the flag
  for more) and records a receipt: who asked for it, the exact command, the
  code it ran against, and the result.
- The session's **verification** becomes `passed` or `failed`. It is kept
  apart from the agent's own **self-check**, so `garuda sessions show
  fix-tests` shows both.
- Without a check, verification reads `unavailable`. Checks can also come
  from your `garuda.yaml` or a project file you trusted; see
  [Level 5](teams.md#require-checks-for-every-run-in-this-project).

**Watch for**

- A check can't pass if it changes the code it checks, or if the session
  changed the test setup it relies on (for example `conftest.py` for pytest).

## Inspect post-edit diagnostics

<p class="gd-facts">For: Python code that calls the tools directly · Advisory, not verification</p>

**Use it when** your own Python code calls the edit tools and you want to know
whether a syntax checker ran on the edited file.

Native `write_file`, `edit` and `multi_edit` keep successful, clean edits quiet.
Direct tool callers can inspect advisory checker state without treating silence
as proof that a checker ran:

```python
import asyncio
from tempfile import TemporaryDirectory

from garuda.tools.files import WriteFileTool
from garuda.tools.protocol import ToolContext
from garuda.workspace.local import LocalEnvironment

async def demo():
    with TemporaryDirectory() as workspace:
        result = await WriteFileTool().execute(
            {"path": "example.json", "content": '{"answer": 42}\n'},
            LocalEnvironment(workspace_root=workspace),
            ToolContext(session_id="diagnostic-demo"),
        )
        syntax = result.metadata["diagnostics"]["checkers"]["syntax"]
        print(syntax["status"], syntax["ran"], syntax["source_version"])
        # clean True <SHA-256 of the checked file>

asyncio.run(demo())
```

**What happens**

Each checker reports `available` (`None` if unobserved), `ran`, `source_version`,
`status` and `duration_ms`. A missing executable is `unavailable`; crashes,
timeouts and observed content changes are `error`. Compare the digest with the
current file before reusing a result. Diagnostic lists and text are bounded;
`complete: false` discloses omitted details.

??? note "How a diagnostic is labelled introduced, preexisting or unknown"

    On violations, `edit` and `multi_edit` can compare known pre-edit content.
    Diagnostics are `introduced` against a clean baseline, or `preexisting` when
    the same diagnostic and its source prefix are unchanged. Ruff can also identify
    new diagnostic identities against a complete baseline. Changed/moved matches,
    failed or incomplete baselines, baselines over 64 KiB and Node module ambiguity
    stay `unknown`. Whole-file writes do not read a baseline and use `unknown`.
    Clean edits do not run baseline checkers.

**Watch for**

- This state is returned to direct tool callers; it is not an acceptance
  receipt or a persisted session verification result. Use an authorized
  [`--check`](#verify-the-result-with-your-own-check) for acceptance
  verification.
- Project-aware commands retain their existing trust requirements.

## Make Garuda prove the fix

<p class="gd-facts">Changes files: yes · Costs: extra model calls</p>

**Use it when** "it says it's done" isn't good enough and you want the agent
to gather evidence before it stops. These modes make the agent check its own
work; pair them with [`--check`](#verify-the-result-with-your-own-check) when
you also want an independent result.

```bash
garuda run --mode eval -t "Make tests/test_parser.py pass without changing the tests"
garuda run --mode rigorous -t "Fix the date parsing bug and show evidence that it is fixed"
```

| Mode | Adds before accepting "done" | Extra cost |
|---|---|---|
| `eval` | Acceptance criteria, an LLM judge, and evidence that is discriminating and stable | About two model calls per completion attempt |
| `rigorous` | Everything in `eval`, plus a plan → execute → critique → repair cycle | More than `eval` |

**What happens**

If a check fails, the agent goes back to work instead of finishing.

Interactive and readonly runs allow a summary without evidence. To inspect that
distinction after a run:

```bash
garuda sessions show latest
garuda sessions show latest --json
```

An approved completion records `self_check: passed` only when this attempt has
a verification command examined by the gate that runs the work or asserts on it.
Otherwise it records `self_check: no_evidence`; display-only commands such as
`cat` or `ls`, tool results, workspace changes, and summary claims do not count.
After a failed build, compile or test, a completion verified only by display
commands is rejected until a passing check is included. The run summary and
dashboard show the same status.

**Watch for**

- Exit code 0 still means completion was accepted, not that evidence was
  found. Choose eval or rigorous for required evidence, and `--check` for
  independent verification.

## Run untrusted code in Docker

<p class="gd-facts">Changes files: yes, inside the mounted project · Runs in: a container · Needs: Docker</p>

**Use it when** the repository, its dependencies, or its tests aren't yours to
trust.

```bash
garuda run --workspace-kind docker --docker-image python:3.12 --no-network -t "Run the test suite and summarize the failures"
```

**What happens**

- Commands run in a container with the project mounted at `/workspace`.
- `--no-network` switches the container to Docker's `none` network. Without it,
  networking is bridged.
- Default limits are 2 GiB of memory and 2 CPUs. Change them with
  `--docker-memory 4g --docker-cpus 4`.
- The default image is `ubuntu:22.04`. Pick one that already has your toolchain.

**Watch for**

- This is a native-harness workspace. A role on an external harness refuses it
  before starting (`role.workspace_unsupported`); a read-only external run
  uses its own [confinement image](teams.md#keep-a-role-from-changing-anything)
  instead.

!!! warning "What Docker does not cover"
    - **The host side.** Garuda itself, model calls, `web_fetch` and
      `web_search`, and any project tools or hooks you enabled run on the host.
    - **MCP servers.** They start on the host, including ones the repository
      defines in `.agent/mcp.json` or `.cursor/mcp.json`. For an untrusted
      repository, add `--mcp-config` pointing at an empty `{}` file outside it.
    - **Offline installs.** With `--no-network` the container can't download
      dependencies. Use an image that has them, or drop `--no-network`.

??? note "Use another machine's Docker"

    ```bash
    garuda run --workspace /srv/project --workspace-kind remote --docker-host ssh://builder.example --no-network -t "Run the test suite"
    ```

    The workspace path must already exist **on the remote host**: Garuda passes
    it as a bind mount and does not copy files. Use only a Docker daemon and
    SSH or TLS setup you trust.

## Work inside a container that is already running

<p class="gd-facts">Changes files: yes, inside the container · Runs in: your running container · Needs: Docker</p>

**Use it when** the real environment is a container someone already started:
a dev container, a CI service container, or a task container with the
toolchain and files the work needs.

```bash
docker run -d --name my-dev -w /app python:3.12-slim sleep infinity
garuda run --workspace-kind container --container my-dev --container-workdir /app -t "Fix the failing test and run it"
```

**What happens**

- Every native tool acts inside the container: `bash` runs there, and
  `read_file`, `write_file`, `edit`, `grep` and `ls` read and write its files.
  Relative paths start at `--container-workdir` (default: the image's
  `WORKDIR`, else `/`). There is no host shell wrapper, so heredocs and quotes
  reach the container unchanged.
- Garuda **attaches only**. It never creates, stops or removes the container,
  and records the attachment as not owned (`workspace_container.owned: false`
  in the session). `--docker-host` reaches a container on another daemon;
  `--docker-image`, `--docker-memory`, `--docker-cpus` and `--no-network` do
  not apply.
- Commands run under `bash` when the image has it, else `sh`, as a non-login
  shell, so they see the same environment as `docker exec` (the image's
  `ENV PATH` is kept). A timeout stops the whole command inside the container,
  with coreutils `timeout` when the image has it, else by killing the command's
  process group (busybox images).
- Writes and edits run as the container's exec user: an edited file keeps its
  owner, group and mode, and a new file gets that user's ownership and default
  mode.

**Watch for**

- `bash_background` needs `python3` in the container. Without it, the tool
  says background tasks are unavailable there.
- The `--workspace` directory on the host only anchors the session (leases,
  records). The container's files are not on the host, so no session diff is
  attributed: the session records `baseline_state: unsupported_nonlocal` with a
  note. The completion verifier's `verification_commands` and permission rules
  still apply inside the container; path rules match container paths relative
  to the working directory.
- Acceptance checks (`--check`, garuda.yaml `checks`) run on the host
  workspace, which is not the container's tree, so a run with any refuses
  before starting (`verification.workspace_unsupported`).
- The container must already be running, and the working directory must exist.
  A missing `--container` refuses with `workspace.container_required`, and
  `--container` with another kind with `workspace.container_kind`.

!!! warning "Not a sandbox"
    The agent has whatever access the container has, including its mounts,
    network and user. If Garuda is killed mid-run, the workspace lease stays
    held until the container is stopped or restarted, or you check
    `docker top my-dev` and remove the executor record the refusal names.

## Limit writes and network with the OS sandbox

<p class="gd-facts">Changes files: yes · Runs on: your machine, under Bubblewrap or Seatbelt</p>

**Use it when** you want less blast radius than plain local runs but can't use
Docker.

```bash
garuda run --workspace-kind sandbox -t "Run the tests and fix the failure"
garuda run --workspace-kind sandbox --allow-network -t "Install the dependencies and run the tests"
```

**What happens**

- Linux uses Bubblewrap and macOS uses Seatbelt to restrict writes and network.
- Network is **denied** by default. `--allow-network` permits it for one run.

**Watch for**

- If no sandbox backend is available, Garuda refuses to start.

!!! danger "Know the limits"
    The sandbox does **not** stop the agent reading host files.
    `--allow-unsandboxed` turns the refusal into unconfined host execution. It
    is an availability escape hatch, not a safety boundary.

## Refuse edits to files that changed since they were read

<p class="gd-facts">Opt-in per agent · Works with any workspace · A precondition, not a lock</p>

**Use it when** files may change under the agent (you edit alongside it, or
another tool writes to the tree) and a still-matching replacement must not
land on content the agent never saw.

```yaml title=".garuda/agents/careful.yaml"
version: 1
extends: garuda/build
tools:
  options:
    edit: {contract: versioned}
    multi_edit: {contract: versioned}
```

```bash
garuda run --agent careful -t "Rename the retry setting in config.py"
```

**What happens**

- Every `read_file` reports `(version: v1:…)`, a token for the full content
  of the file (not only the lines shown), this session and this path. A
  `tail` or `bounded` read of a large file reports `version: unknown`, and an
  edit naming it is refused until the file is read without them.
- `edit` and `multi_edit` must pass that token as `expected_version`. If the
  file changed since, or the token belongs to another file or session, the
  edit is refused and nothing is written; the agent reads the file again.
- A successful edit reads the file back and reports the version that read
  sees, so a following edit can chain. If the file cannot be read back as the
  edit wrote it (another writer got there first), the version is reported as
  unknown and the agent reads the file again.
- With the default `legacy` contract, edits work as before. A token is
  optional there and checked only when given.

**Watch for**

- The check runs on the content the edit itself reads. A writer that changes
  the file in the moment between that read and the write is not prevented.

## Cap time, turns, and cost

<p class="gd-facts">Works with: any native run · `--deadline-sec` also bounds an ACP run</p>

**Use it when** you want a run to stay small and predictable.

```bash
garuda run --deadline-sec 900 --max-turns 30 -t "Fix the flaky test in tests/test_cache.py"
garuda run --max-run-tokens 400000 --max-run-cost-usd 2 -t "Refactor the cache module"
```

**What happens**

- `--deadline-sec` sets a wall-clock budget. The agent paces itself against it
  and keeps turns in reserve to finish cleanly. Rigorous mode shares one
  deadline across planning, execution, critique, and any repairs. If it passes
  before execution starts, the run reports the unexecuted plan, labelled as
  such, rather than as an answer. If planning itself failed (for example, a model error),
  the run says no plan was produced and shows the planner's output as is.
- On an ACP runtime, `--deadline-sec` is the run's wall-clock budget from
  launch. When it runs out, Garuda sends the harness `session/cancel`, stops its
  process, and exits with status 1:

    ```text title="What you should see"
    Error: the run exceeded --deadline-sec 900; the ACP turn was cancelled and the agent stopped
    ```

    The session is saved as `failed`; its `meta.json` records
    `stop_reason: deadline`, `error_code: run.deadline_exceeded` and the budget
    under `limits.deadline_sec`. A value that is not a finite number above 0
    is refused.
- In a flow, bound each step in `garuda.yaml` instead: `limits:
  {deadline_min: 90, silence_min: 15}` stops a step that runs too long
  (`flow.step_deadline`) or whose harness goes quiet (`flow.step_silent`). See
  [Step limits](../workflows/long-running-steps.md#step-limits).
- `--max-turns` caps the number of agent turns. An ACP harness runs its own tool
  loop inside one Garuda turn, so `garuda run` refuses `--max-turns` on an ACP
  runtime; use `--deadline-sec` there. When the role or `--runtime` names an ACP
  runtime, `garuda run --bg` refuses `--max-turns`, an invalid `--deadline-sec`
  and `--max-run-tokens`/`--max-run-cost-usd` immediately, with the same error,
  instead of queueing a session that would fail when its worker starts.
- `--max-run-tokens` caps tokens across the whole native run tree: the main
  calls, summaries, the verifier, collection workers, rigorous mode's plan and
  critic, and every native subagent and native consult (including advisors)
  share one budget. When the budget is gone the run stops with `spend_limit`,
  and the session records the final `spend_gate` snapshot.
- `--max-run-cost-usd` stops admitting calls once provider-reported spend
  reaches the amount. It is a stop, not a prepaid maximum: a call in flight
  can overshoot. If a completed call returns no provider-reported cost, the
  dollar budget cannot be enforced for that model and no further calls are
  admitted, unless `--max-run-tokens` is also set; use it for models whose
  pricing is unavailable. A call the provider rejected outright (for example
  an oversized prompt) does not count as unpriced. A streamed call (the live
  terminal output) keeps the cost the provider reported, so a dollar cap also
  works while text streams.
- Both caps bound Garuda's native harness only. An ACP runtime makes its own model
  calls, so `garuda run` refuses either flag there and capped native runs refuse
  ACP consult targets with `consult.spend_unsupported`; a
  token cap below 1 or a cost that is not a finite amount above 0 is refused too.

??? note "How the token cap reserves and charges tokens"

    Each call sends an output `max_tokens` ceiling. Main calls can reduce it to
    the remaining budget after the full prompt estimate, including tool schemas,
    but require at least the smaller of that ceiling and 1,024 tokens. With
    thinking enabled, the minimum adds the thinking budget plus one token, up to
    the ceiling. Auxiliary calls (summaries, verifier, contract, critic, and buffer
    queries) require their full requested ceiling, or 4,096 tokens when unset;
    they are refused instead of shortened. Provider thinking requirements count
    toward admission, including through model wrappers. LiteLLM clamps ceilings
    to a known model `max_output_tokens` limit; unknown limits leave them unchanged.
    The gate reserves the prompt estimate plus the output ceiling under one lock.
    Without a token cap, an unset `max_tokens` stays unset.
    Prompt counts remain estimates. A failed stream can trigger a second full
    non-streaming call inside the same reservation, roughly doubling one call's
    spend. Transport retries also re-send the request. Actual reported usage is
    charged even when it exceeds the reservation. A call whose provider reports no token
    usage is charged that estimate.
    A spend refusal during forced final submission also reports `spend_limit`
    with its cause, instead of telling you to raise `--max-turns`.

??? note "Resumed runs, crashes, retries and cancellation under a cap"

    - A resumed run (`--resume`) with these flags continues from the source
      session's recorded tree spend (`spend_gate` in its `meta.json`) instead of
      starting at zero; the new session records what it inherited under
      `spend_inherited`. If the source recorded no spend (it ran without these
      flags), prior spend is unknown: a dollar-only budget then refuses to admit
      calls, and a token budget starts from zero and says so.
    - Capped runs checkpoint each reservation before sending and each settlement.
      Failed calls that report dollars without token counts retain the known price
      and charge estimated tokens. Definite rejections and explicitly reported zero
      tokens keep their existing accounting behavior.

      After a crash, resume charges interrupted calls their reserved token estimate
      and records their cost as unknown (`spend_inherited.source: spend_checkpoint`).
      Cancelled or unknown-outcome failed calls are also charged their reservation
      with unknown cost, even if they may never have been sent. Definite rejections
      (context overflow or integer HTTP 4xx except 408) without usage release the
      reservation without charge. A dollar-only cap refuses further calls while
      any such cost is unknown: one unknown-outcome failure is enough. Use
      `--max-run-tokens` to bound continued work. If a
      reservation cannot be checkpointed, the call is refused before sending with
      `Run stopped fail-closed: run-tree spend could not be recorded (<detail>)`.
      This reports a recording failure rather than an exhausted budget; the result
      retains `spend_limit: checkpoint` and the session-end reason is `spend_limit`.
    - A transient failure retried successfully still costs tokens. For example,
      an unreported 500 followed by a success reporting 20 prompt and 4 output
      tokens charges 44 tokens: 24 reported plus 20 for the failed request. Each
      attempt without usage, except a definite failed rejection, adds the largest
      reported prompt size in the call, or the reservation estimate when unavailable. Its cost
      remains unknown, so a dollar-only cap stops further calls; include
      `--max-run-tokens` to continue within a token budget. This is a lower bound:
      unreported output from a failed stream is not counted.
    - Cancelling an active retry charges at least that attempt's own reservation
      on top of known earlier usage. For example, 3,400 tokens reported before a
      retry with a 4,773-token reservation charges 8,173 tokens when that retry is
      cancelled without usage. The reservation increase counts as estimated usage;
      known dollars remain recorded and the final cost stays unknown.

Inspect the selected limits and recorded spend with `garuda sessions show <id>`
(or `--json` for the structured `spend` block). For example, after a resumed run
with unpriced calls:

```text title="What you should see"
garuda sessions show <id>
Spend: native_run_tree; caps: tokens=400000, USD=2; settled tokens: 1200; reserved tokens: 0; cost: unknown; known settled USD (lower bound): 0.03
  cost_unknown_calls: 2; prior_spend_unknown: False; interrupted_calls: 0; unknown_outcome_calls: 0; unreported_failed_attempts: 0; estimated_token_calls: 0; refused: 0
  inherited: spend_gate; tokens: 800
```

??? note "How spend is shown in the dashboard and for older sessions"

    Dollar caps are stops based on reported spend; unknown cost is shown as unknown,
    never zero. Known settled dollars remain visible as a labelled lower bound,
    including when outstanding reservations or contradictory uncertainty counters or
    inheritance indicate unknown cost.
    A run's page in the dashboard (under **Details**) and the Usage page show these caps, settled/reserved tokens,
    unknown-cost counts, inheritance and the `native_run_tree` scope. Usage shows
    snapshots from up to 200 recent sessions separately from its rolling-window
    ledger totals: resumed trees overlap, so snapshot rows must not be summed.
    Legacy sessions say spend is not recorded; malformed snapshots say unreadable.
    Older snapshots with core spend totals remain readable; counters added later
    default to zero when absent, while invalid recorded counters remain unreadable.
    Snapshots are the last persisted checkpoint, not a live provider bill.

**Watch for**

- Check the `[garuda] reasoning=…` line at startup to confirm the model.
- Start with the default mode. `eval` and `rigorous` add model calls.
- Your provider's billing page is the authority on cost. Garuda does not guess
  missing prices.
- To see what runs actually used, open the dashboard's
  [Usage page](parallel.md#see-usage-cost-and-limits).

## Stop a run repeating the same failing call

<p class="gd-facts">Works with: any native run · on by default</p>

**Use it when** a model, often a small local one, keeps re-running a command
that fails the same way every time, for example `ls -la /workspace` when the
directory does not exist, or keeps answering without calling any tool.
There is no command to run: the guard is on by default.

**What happens**

The native harness counts failures per call across the whole session, not only in
a row, so a failing call interleaved with working ones is still caught. A call
is identified by the tool name plus its exact arguments, together with the
result it failed with: its exit code and output. The one exception is a
one-line shell command, where extra spaces between words and output-only
redirects such as `2>&1` or `2>/dev/null` are ignored. Everything else,
including an edit's text, a file's content and a multi-line command, is
compared exactly, so a retry that changes only indentation counts as a new
call. It escalates in three steps:

1. **Steer.** After 3 identical failures, the next turn starts with a note that
   names the call and its error, says that repeating it will not change the
   result, suggests what kind of change fits the tool and error, and warns that further identical attempts will be blocked.
2. **Block.** Once the call has failed identically 4 times, the next identical
   call is not run. It gets an error result beginning `[repeat blocked]` that
   names the turn the call first failed at and repeats the original error, so
   the model loses no information.
3. **Stop.** After 5 blocked attempts the run winds down the way an exhausted
   budget does: one final turn to commit an answer, then the forced final
   submission. An unaccepted run ends with session-end reason
   `repeated_failure`.

Legitimate retries keep working. A call is refused, or counted toward the
stop, only when repeating it cannot change the result:

??? note "Which calls are never blocked, and what resets the count"

    - A call whose result may depend on time or outside state is never blocked,
      even when it fails the same way every time: a command that waits (`sleep`,
      `timeout`, a `while`/`until` loop), a network client or URL (`curl`, `nc`,
      `localhost`), a process, port or service probe (`ps`, `ss`, `docker`,
      `systemctl`), inline code that sleeps or opens sockets, a call that timed
      out, and any tool not known to read only the workspace (`task_output`, web,
      browser, debugger and MCP tools). After 3 identical failures it gets a
      different steer instead: wait once with a bound (one retry loop with a
      deadline, or `task_output` with `wait_seconds`) rather than checking once
      per turn.
    - For 5 minutes after a command that launches detached work (`nohup`,
      `setsid`, `docker ... -d`, `systemctl start`), no call is blocked, since the
      service may still be coming up. When the 5 minutes are over, every recorded
      call runs once more before it can be blocked.
    - A call whose result changes between attempts starts the count again.
    - Calls made from inside one `code_cell` count at most once per cell and are
      never blocked within that cell, so a retry loop in a cell cannot trip a
      refusal by itself.
    - A call refused for lack of access is not counted, since access can be
      granted while the run goes on.
    - A call that succeeds is forgotten, so successful identical reads are never
      blocked.
    - A changed command or different arguments have their own count.
    - A successful call that may change the workspace (a file write or edit, or a
      shell command that is not a known read-only command) lets every recorded call
      run once more, because it may now behave differently, and cancels a stop
      requested earlier in the same response. If it fails the same way again, its
      count carries on and the next identical attempt is blocked. A failed attempt
      at a change does not count as a change.
    - While background work started by the agent is running (`bash_background` or
      a shell command ending in `&`), calls are not blocked, since that work may
      change the result. The steer still applies, as the wait-once note. When
      that work ends, every recorded call runs once more, as after a change to the
      workspace.
    - `task_complete` is never blocked; the completion gate handles rejected
      submissions.

Responses that call no tool are counted the same way. The first two get the
usual reminder to call a tool or `task_complete`; from the third a specific
note counts them and says when the run will end; after 5 in a row the run winds
down with session-end reason `no_tool_calls`. Any tool call resets the count.

??? note "Generic nudges and what the session log records"

    The generic nudges escalate too. Three identical responses in a row, or three
    all-failing tool steps in a row, still get the general note; if the pattern
    carries on, every further three get a stronger note (for failures, one that
    lists the recent failing calls and their errors) instead of the same text
    again.

    Each step shows in the session log as a `repeated_failure` event. Its `action`
    is `steer`, `block` or `stop`; for a call it carries the call, its error and the
    counts, and for tool-free responses it has `kind: no_tool_response`. A stop
    also records a `budget` event with stage `final_turn` and the reason.

Change the thresholds in an agent definition, or set `0` to turn a step off:

```yaml title="In an agent definition"
limits:
  repeat_failure_steer_after: 3   # identical failures before the steer
  repeat_failure_block_after: 4   # identical failures before the call is refused
  repeat_failure_stop_after: 5    # refused attempts before the run winds down
  no_tool_stop_after: 5           # tool-free responses in a row before it winds down
```

In Python, set the same fields on `AgentConfig`.

**Watch for**

- With blocking off, the run is never stopped by the repeated-failure guard.
- A retry that changes only indentation counts as a new call, so it starts its
  own count.

## Name a session and build on it

<p class="gd-facts">Changes files: depends on the task · Shares: a short brief, never the transcript</p>

**Use it when** a later task should know what an earlier one did, without you
re-explaining it.

```bash
garuda run --name fix-tests -t "Fix the failing tests"
garuda run --no-edits -t "In two sentences, explain what @fix-tests changed and why"
garuda run --with fix-tests --with add-docs -t "Write the release note for these changes"
```

```text title="What you should see"
[garuda] tagged: fix-tests (native · openrouter/deepseek/deepseek-v4-flash-0731)
```

**What happens**

- `--name` gives the session a name that is unique in this project. Without
  it, Garuda makes one from the task. Names work anywhere a session ID does:
  `--resume fix-tests`, `garuda sessions show fix-tests`.
- `@fix-tests` in the task, or `--with fix-tests`, attaches that session's
  **brief**: its task, state, changed files, checks and final answer. The
  transcript is never attached. The brief arrives as labelled data, not as
  instructions.

**Watch for**

- A session from another project needs its full ID, `--with-id FULL_ID`, and
  your permission: Garuda asks in a terminal, or you pass
  `--allow-cross-project-context` in a script.

In `garuda chat`, `@name` works in any message.

!!! tip "Brief or resume?"
    `--resume` continues the conversation itself, with the full history.
    `@name` and `--with` start fresh and hand over only the brief, which keeps
    the new run's context small.

## Use a different model for one run

<p class="gd-facts">Needs: the provider's API key</p>

**Use it when** you want another model, or more reasoning, for a single task
without changing your defaults.

```bash
export ANTHROPIC_API_KEY=...   # placeholder
garuda run --model anthropic/MODEL_ID -t "Refactor utils.py into smaller functions"
garuda run --reasoning-effort high -t "Find the race condition in the job queue"
```

**What happens**

- Replace `MODEL_ID` with the provider's model name. `--model` accepts any
  LiteLLM `provider/model` name and beats model environment variables and
  configured bindings.
- `--reasoning-effort minimal|low|medium|high` turns on extended thinking
  across providers. `--thinking-budget TOKENS` sets an Anthropic thinking
  budget.

To change the default for every run, see [Configuration](../harness/models.md#how-the-model-is-chosen).

### Use a local model without an API key

<p class="gd-facts">Needs: a local OpenAI-compatible server (for example `mlx_lm.server` on port 8080)</p>

```yaml title="~/.agent/settings.yaml"
models:
  local:
    model: openai/qwen3.5-4b-mlx-4bit
    api_base: http://127.0.0.1:8080/v1
```

```bash
garuda run --model local -t "Explain what utils.py does"
garuda web --allow-workspace .   # Chat → Model: local (ready)
```

**What happens**

- No `OPENAI_API_BASE` or `OPENAI_API_KEY` is needed: the alias's `api_base`
  applies wherever the model is named, including a role's
  `model_id: openai/qwen3.5-4b-mlx-4bit`.
- Add `model_bindings: {local: {reasoning: local}}` and
  `model_bindings_default: local` to make it the default everywhere.

**Watch for**

- With neither a key nor a local alias, Garuda refuses with
  `model.credential_missing` before sending a request, and names the variable
  to set. Details: [Local OpenAI-compatible models](../harness/models.md#use-a-local-model).

### Inspect why a model response ended

Callers using the model helpers can distinguish a token limit from a normal
stop without examining the generated text:

```python
from garuda.model import LitellmModel
from garuda.types import Message, Role

model = LitellmModel("anthropic/MODEL_ID")
messages = [Message(role=Role.USER, content="Summarize the repository")]

ordinary = await model.complete(messages)
streamed = await model.complete_streaming(messages)
print(ordinary.raw["finish_reason"], streamed.raw["finish_reason"])
```

Both response paths expose the provider's `finish_reason` and `status` in
`ModelResponse.raw`. The lower-level `model.stream()` exposes the same optional
values on `StreamDelta`. A provider that omits a value produces `None`; Garuda
does not guess from content, tool calls, stream exhaustion, or `done=True`.
Empty terminal chunks and later usage-only chunks preserve an observed value.

These are model-helper APIs. Native `garuda run` and `garuda chat` attach live
output in a terminal as described below.
External harness streaming follows its separate runtime path.

### Watch assistant text live in the terminal

```bash
garuda run -t "Explain how the request router works"
garuda chat --workspace .
garuda chat --workspace . --no-stream
garuda run --no-stream -t "Explain how the request router works"
garuda run --quiet -t "Explain how the request router works"
garuda run --json -t "Explain how the request router works" > events.jsonl
TERM=dumb garuda run -t "Explain how the request router works"
```

On a TTY, native `run` and interactive `chat` show assistant text as it arrives.
In chat, enter a task at `task>`; the thinking spinner yields to the preview,
resumes when the preview clears or is replaced, and stops at turn exit.
Every turn exit clears the preview. Chat retains its existing final done panel.
Like `run`, streaming chat skips auxiliary-accounting `model_response` content
(`accounting == "auxiliary"`); `--no-stream` chat still prints it.
The preview is transient: the assembled response replaces it once. If streaming fails, the
preview is erased before the ordinary retry, whose completed answer replaces
it. Cancellation or a failed call closes the preview. Only assistant text is
shown live; reasoning and tool argument fragments are not. Complete tool calls
and results use the existing terminal renderer.

Cancel a streaming turn with Ctrl-C: its preview closes and no partial response
or tool call is dispatched. The chat ends with `Bye.` (exit code `130`) and the
session is saved as `cancelled`. Any usage already reported stays in the ledger as
`model_call_failed` with `outcome: interrupted`. With a spend gate enabled, those
tokens are a lower bound: the interrupted active attempt charges at least its
own reservation on top of known earlier attempts. Reported dollars are retained
and the final cost remains unknown. Cancellation
never replays the turn, including when it interrupts an ordinary fallback call.

`--no-stream` keeps ordinary completed output in either command. On `run`,
`--quiet` also suppresses the native startup/model notices. JSON and redirected
stdout automatically keep the
ordinary path, without terminal control codes. No-edits runs also keep that path
so outputs can be withheld if their check fails. A model without a streaming API
still works through `complete()`.

??? note "Terminal details, and labelled subagent output for SDK callers"

    Rich is optional. With it, the preview shows the last terminal-height-minus-one
    wrapped lines; without it, a bounded single-line preview shows the latest text.
    Previews refresh at most ten times per second. Dumb terminals (or an unset
    `TERM`) show completed responses without previews or preview erase codes. The full
    assembled response is always printed. For `run`, final output that repeats any
    already rendered response is suppressed, including when the run exhausts its turn budget.
    ACP does not attach this native consumer.
    Dashboard chat and opt-in SDK callbacks use the same loop consumer.

    SDK callers can opt into labelled child output. Group fragments by source so
    child text stays separate from the parent's answer:

    ```python
    from collections import defaultdict
    from garuda.sdk.software_agent import SoftwareAgent

    text_by_source = defaultdict(str)
    labels = {}

    def on_delta(delta):
        # None is the parent's own call; child sources are session ids.
        labels[delta.source] = (delta.agent, delta.depth)
        if delta.kind == "discard":
            text_by_source[delta.source] = ""
        elif delta.kind == "text":
            text_by_source[delta.source] += delta.text

    agent = SoftwareAgent(workspace=".")
    result = await agent.run(
        "Delegate an investigation to harbor, then summarize it",
        on_delta=on_delta,
        subagent_deltas=True,
    )
    ```

    `subagent_deltas` defaults to false and requires `on_delta` when enabled. The
    parent's deltas have `source=None`, `agent=None`, `depth=0`. Child deltas carry
    session id, resolved profile and delegation depth; nested labels preserve the
    innermost child. Editing-worker sources are candidate ids. Concurrent workers
    interleave by scheduling while retaining order within each source. Discard
    clears only the current call for its source; applications keeping a full history
    should track call boundaries separately. Each conversation turn must opt in
    again. Consult and collection children are excluded. Terminal and dashboard
    previews group ordinary subagents separately from the parent.

### Watch subagents work live

```bash
garuda run -t "Delegate an investigation to harbor, then summarize it"
garuda chat --workspace .
garuda run --no-stream -t "Delegate an investigation to harbor, then summarize it"
garuda web --allow-workspace .
```

With a TTY and usable `TERM`, native run/chat show dim lines such as
`↳ harbor · depth 1 │ checking the request router`. Rich shares one transient
region with the parent tail: at most three child lines plus an overflow count,
tracking eight sources with 512-character tails and 32-character labels. The
plain backend uses one erasable line; the parent wins when both have text.
Child text and labels are reduced to printable characters; newlines become spaces.
Each line shows the newest text that fits the terminal width.

??? note "When child lines clear, where forwarding is off, and how child spend is counted"

    Each child's line clears when its model call completes or fails, on session end,
    or on its labelled discard. Parent response/tool/user/session events clear all
    children; budget and metric events do not. Turn exit clears everything. Clearing
    happens before child tools run, and terminal approval prompts suspend every live
    preview in the process, including streaming siblings. The thinking spinner yields
    to previews and resumes when the last preview clears. Approval presentation stops
    and restarts it even with `--no-stream`, adding terminal control bytes around the
    prompt. After a cancelled prompt, previews resume while its orphan stdin reader
    may remain; the next approval discards that reader's line before asking again.

    `--no-stream` disables both parent and child previews. Quiet, JSON, non-TTY,
    dumb/unset `TERM` and run's no-edits mode keep child forwarding off. Dashboard
    chat always enables it: collapsed **harbor · depth 1 · writing…** rows open to
    show child tails, with expansion preserved across polls. It retains at most four
    sources, 1,000 characters each and 64-character labels. Completion, stop, job
    cancel and settlement clear them. A parent-event anchor rejects stale snapshots.

    These tails never become the parent answer or persisted events. Completed child
    responses and the existing subagent handoff remain authoritative. Enabling
    forwarding selects the child's streaming transport, so child `model_response`
    events gain `live_coverage` and any existing stream/consumer error metadata.
    Child spend follows the parent streaming path's usage semantics: if a provider
    omits stream usage, attempts are charged at estimated prompt size with unknown cost.
    The SDK remains opt-in. Consults stay excluded because their answers can be
    withheld by a post-run workspace check; collection is auxiliary maintenance.
    Reasoning and tool arguments never appear in live previews.

### Watch assistant text in dashboard chat

```bash
garuda web --allow-workspace .
```

Open **Chat** and submit a task. The **writing…** row shows the most recent
4,000 characters while the native model generates. It disappears when a complete
response arrives. Stopping a turn through `POST /api/chat/<id>/stop` or cancelling
its job through `POST /api/jobs/<id>/cancel` clears its preview before the request
returns, even while cleanup continues. The chat stays busy until cleanup finishes;
other chats keep their previews. Each turn starts with an empty preview,
including while queued behind other work. On a stream fallback, discarded text is
replaced by the completed answer. Reasoning and tool arguments are excluded from
the preview. Collapsible labelled child rows show ordinary delegated work separately.
Only completed responses enter the saved event log; previews are
transient and refresh with the dashboard poll. Non-streaming models keep their
ordinary response behavior.

### Show model output live from your own driver

Code that calls the native harness directly can pass a delta consumer. Each model
call then streams, while tools, permissions, the completion gate and accounting
still act on the complete response:

```python
from garuda.core.loop import DefaultAgent

def show(delta):
    if delta.kind == "text":
        print(delta.text, end="", flush=True)
    elif delta.kind == "discard":
        print("\n[stream interrupted; answer follows from the retry]")

result = await DefaultAgent().run(
    task="Summarize the repository", model=model, env=env, tools=tools,
    model_delta_consumer=show,
)
```

The consumer receives `text` and `reasoning` fragments, and `discard` if a stream
fails before it finishes. Tool calls are never streamed: they run only after the
whole response has arrived. A failed stream is replaced by exactly one ordinary
`complete()` call; its answer is not re-sent as fragments, so render it from the
turn's `model_response` event. That event's `live_coverage` is `streamed`,
`fallback` (with the bounded `stream_error`) or `not_streamed` for a model without
`stream()`. A consumer that raises is detached for the rest of that call and
recorded as `live_consumer_error`; the run continues. Cancelling the run stops the
stream and dispatches nothing. Without a consumer nothing changes, and ACP does
not attach one. Native TTY `garuda run` and `garuda chat` attach it as described
above, dashboard chat attaches it for its preview, and SDK callers opt in with
`on_delta`.

## Inspect retry and failed-call usage

<p class="gd-facts">For: Python code that calls the model helpers · No new option</p>

**Use it when** your own code needs to know what each attempt of a model call
used, including attempts that failed.

Using `model` and `messages` from the model-helper example above:

```python
try:
    response = await model.complete(messages)
except Exception as error:
    print(getattr(error, "usage", {}))
    print(getattr(error, "attempt_usage", []))
else:
    print(response.usage)
    print(response.attempt_usage)
```

**What happens**

`usage` is the known subtotal across every attempt in this logical call.
`attempt_usage` contains entries such as
`{"usage": {"prompt_tokens": 10, "cost_usd": 0.1}, "outcome": "failed"}`.
An attempt with no reported usage has `"usage": {}`; it is unknown, not free.
If another attempt reports $0.30, the subtotal is $0.40 only when both amounts
are reported.

**Watch for**

- A missing invoice leaves the known subtotal incomplete. Ambiguous zero token
  fields normalized by LiteLLM also remain unknown.

??? note "Streaming calls, raised errors and the session log"

    `complete_streaming()` includes interrupted-stream usage alongside its ordinary
    fallback call. Stream usage reports are snapshots of the same attempt, so
    repeated snapshots are counted once. Raised errors retain their original type
    and carry the same usage attributes, including when fallback fails.

    Native harness and auxiliary failures each produce one `model_call_failed` event
    with `outcome: failed`, never a `model_response`, so transcripts and exports show
    no empty reply. Its `usage_unknown` list names fields missing from any attempt.
    The session metrics and usage ledger count known subtotals once and expose unknown
    coverage separately; usage views label incomplete cost as partial or unknown.
    No new option is needed, and retry counts and fallback behavior stay the same.

## Preview a Python import migration

<p class="gd-facts">Opt-in tool · Native harness · Preview first, then apply</p>

**Use it when** you rename an imported name across several Python files and
want to review every diff before anything is written.

The opt-in `python_codemod` tool renames an imported API name across an explicit
list of Python files. Add it to a native agent definition (see
[agent definitions](customize.md#create-your-own-agent)):

```yaml title="Agent definition"
version: 1
extends: garuda/build
tools:
  add: [python_codemod]
```

Ask the agent to call it with these arguments:

```json title="python_codemod arguments: preview"
{
  "action": "preview",
  "paths": ["client.py", "worker.py"],
  "transformation": {
    "kind": "rename_import", "module": "api", "old": "fetch", "new": "fetch_one"
  }
}
```

**What happens**

For `from api import fetch`, preview proposes `from api import fetch_one` and
updates unambiguous `fetch(...)` references in that file. For
`from api import fetch as load`, it changes the imported name and retains `load`.
Review each diff, SHA-256 `before_digest`, and `issues`, then explicitly apply:

```json title="python_codemod arguments: apply"
{"action": "apply", "preview_token": "<exact token returned by preview>"}
```

**Watch for**

- Shadowed or rebound names, star imports, dynamic lookup, nested target
  imports, uncertain token positions and syntax errors block the entire plan.
- The tool does not resolve symbols across modules or migrate `module.fetch`.
- Read-only mode refuses the tool, including preview.
- A token is single-use, and a resumed session needs a fresh preview.

??? note "Limits, permissions and what happens when a write fails"

    Preview reads through the Environment and parses on the host without executing
    workspace code or requiring Python in a container. It preserves comments,
    spacing, line endings, and all text outside replaced name tokens. The limits are
    16 relative `.py` paths, 128 KiB per input/output file, and 1,000 replacements
    across the plan. Only ASCII rename identifiers and UTF-8 source without a BOM
    are supported. Strings and attribute names remain unchanged and are listed as
    skipped; shadowed/rebound names, star imports, dynamic lookup, nested target
    imports, uncertain token positions, and syntax errors block the entire plan.
    This tool does not resolve symbols across modules or migrate `module.fetch`.

    Apply screens each selected path through the current read/write permission
    engine and checks every original byte digest before the first write, including
    files with no changes. Tokens are single-use after admission, bound to the same
    session context and Environment instance; only the latest four previews are
    retained in memory, and resume requires a fresh preview. Read-only mode refuses
    the tool, including preview. Existing default edit tools are unchanged.

    A failed write restores every attempted file, including a partially written
    failing file, and verifies restoration by reading it back. The report gives
    per-file `status`, `write`, and `restoration` results, distinguishing restored,
    unattempted, and unknown restoration. Cancellation settles the active write and
    attempts restoration before propagating. This is a bounded restoration protocol,
    not a filesystem transaction: other processes can observe intermediate writes,
    and concurrent external writers, process death, or an unavailable Environment
    can prevent restoration. Review any `restoration_failed` report before continuing.

## Next steps

<div class="grid cards" markdown>

-   :material-school-outline: **Level 3 · Teach it your project**

    ---

    Make every run understand your project.

    [:octicons-arrow-right-24: Next level](customize.md)

-   :material-account-group-outline: **Level 5 · Build a team of roles**

    ---

    Plan, build and review with independent roles.

    [:octicons-arrow-right-24: Open](teams.md)

-   :material-shield-lock-outline: **Workspaces and sandboxes**

    ---

    Workspace kinds and their limits.

    [:octicons-arrow-right-24: Read](../harness/workspaces.md)

-   :material-speedometer: **Budgets and checks**

    ---

    Deadlines, turn and spend caps, and acceptance checks in full.

    [:octicons-arrow-right-24: Read](../harness/budgets-and-checks.md)

</div>
