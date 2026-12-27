# Troubleshooting

Find the fix for a problem by its symptom, or look up any error or stop code Garuda reports.

## Start here

Run these four checks first. They read your setup and saved records; none of
them calls a model.

<div class="gd-steps" markdown>

1.  **Check the setup**

    ```bash
    garuda doctor
    ```

    Every line carries a code and a `fix:` line: a missing or logged-out
    harness, an invalid `settings.yaml` or `garuda.yaml` value, an untrusted
    project file.

2.  **Check the roles**

    ```bash
    garuda config check
    ```

    One line per role and fallback, plus `[advice]` lines about your flows.
    Add `--probe` to start each harness once and see the models it offers.

3.  **Read what the run recorded**

    ```bash
    garuda flow show latest
    garuda sessions show latest
    ```

    A stopped flow prints its stop code, step and message; a failed session
    prints its error code. Search this page for that code.

4.  **Collect a support bundle**

    ```bash
    garuda runtime support --session latest
    ```

    A redacted bundle to attach to an issue when the code alone does not
    explain it.

</div>

| Symptom | Go to |
|---|---|
| `garuda` is not found, a model or API key is refused | [Install and models](#install-and-models) |
| A command or edit is denied, or the agent asks too often | [Permissions and modes](#permissions-and-modes) |
| A worktree, container or sandbox run fails; a merge is refused | [Workspaces](#workspaces) |
| A session will not resume, a harness is missing or logged out | [Sessions and runtimes](#sessions-and-runtimes) |
| A flow stopped, a role is refused, a step failed or went silent | [Agents, roles and flows](#agents-roles-and-flows) |
| The dashboard or an MCP server does not work | [Dashboard and MCP](#dashboard-and-mcp) |
| `garuda.yaml` or `settings.yaml` is refused (`config.*`, `settings.invalid`) | [Setup and configuration](#setup-and-configuration) |
| A flow stopped with a `flow.step_*` code | [Flow step stops](#flow-step-stops) |
| A stopped flow will not resume | [Flow resume and recovery](#flow-resume-and-recovery) |
| A check failed or was refused (`verification.*`) | [Checks and verification](#checks-and-verification) |
| `garuda flow publish` or `garuda flow follow` refused | [Publish and follow](#publish-and-follow) |
| You only have a code | [Error and stop codes](#error-and-stop-codes) |

A quick example: a flow stopped and you want to know why and continue it.

```bash
garuda flow show latest      # prints the stop code, for example flow.step_silent
garuda flow resume latest    # continues after the last finished step
```

The problems below are grouped by area. Click a problem to see the fix.

## Install and models

??? question "What is wrong with my setup?"

    Run `garuda doctor`. Every line carries a stable code and a fix, for
    example `harness.logged_out` (log in with the harness's own CLI),
    `harness.cli_missing` (install it), `config.invalid` (with the path of the
    bad value) or `config.project_untrusted` (review the project file with
    `garuda config trust`). A login check that timed out, failed or answered
    something unexpected is reported as such, never as "logged out". Only
    the harnesses your roles use are checked, including each role's
    `fallback:` harnesses; add `--runtime ID` for another. A fallback-only
    harness that is missing or logged out is a warning, not an error: the
    role can still start, but that fallback can never be taken.

    Doctor also validates `~/.agent/settings.yaml` (or `GARUDA_GLOBAL_SETTINGS`)
    with the runtime's loaders and section validators: capacity, routing, models,
    model bindings, collection, reminders, language servers, hooks, agent ceilings,
    runtime manifests and disablement. It collects errors across sections as
    `settings.invalid`, with the file path, key and a fix hint. Invalid YAML or a
    non-mapping file is also an error. Missing, empty and comment-only files
    use defaults, as do null sections such as `routing:` with all entries
    commented out. Non-null invalid values such as `routing: 7` remain errors.
    Errors exit 1 and appear in `garuda doctor --json`; valid settings exit 0
    unless another check fails. Invalid global settings prevent harness probes;
    configured hooks are never executed by this settings check.

    Outside `garuda doctor`, a `settings.yaml` that is not valid YAML or not a
    mapping is refused by `garuda run`, `garuda init` and `garuda runtime`
    (`runtime selection refused`, exit 2) and by `garuda config migrate`
    (`config.invalid: settings.yaml`, exit 2, nothing written). Read-only
    commands such as `garuda agent list` ignore the file and print one
    `Ignoring global agent settings ...` warning naming it.

??? question "`harness.logged_out` when I run a role or `--runtime`"

    The harness's own login check (for Codex, `codex login status`) says you
    are logged out, so Garuda refuses the run before it starts (exit 2) and
    never runs it natively instead. Log in with the harness's CLI as the
    message says (for Codex, `codex login`), then run again. A role with a
    `fallback:` list moves to the next entry instead, and refuses with
    `harness.no_candidate` only when no entry can start. A `--bg` run is
    refused when you queue it; if the harness logs out while the run waits,
    `garuda sessions show` reads `refused` with `harness.logged_out`.

??? question "`garuda: command not found`"

    The folder that holds the `garuda` command is not on your `PATH`. Run the
    line for the way you installed it, then open a new terminal:

    ```bash
    uv tool update-shell    # installed with uv tool
    pipx ensurepath         # installed with pipx
    ```

    `uv tool list` or `pipx list` shows whether `garuda-openagent` is
    installed. If you installed from a checkout, activate its virtual
    environment (`source .venv/bin/activate`) in every new terminal instead;
    `python -m pip show garuda-openagent` checks that install.

??? question "`requires a different Python` or `python3.12: command not found`"

    Garuda needs Python 3.12+. Install it and recreate the virtual environment
    with that interpreter, following [Install](../guides/getting-started.md#1-install).
    After activating the environment, check `python --version`.

??? question "`error: externally-managed-environment`"

    Install into a virtual environment as shown in
    [Install and first run](../guides/getting-started.md#1-install).
    Don't use `--break-system-packages` to override your system Python's protections.

??? question "Installing on Windows"

    Native Windows is not supported or tested. Use WSL 2 and follow the
    [Linux install steps](../guides/getting-started.md#1-install) inside it.

??? question "Missing credential or provider authentication error"

    The key must match the selected model. The default model needs
    `OPENROUTER_API_KEY`; another provider needs its own variable. Check which
    model was selected on the `[garuda] reasoning=…` line at startup.

    `model.credential_missing` means Garuda found no key variable for the
    selected model's provider and no `api_base` on its alias, so it refused
    before sending anything (`garuda run` and `garuda chat` exit 2; the
    dashboard's Chat shows it instead of opening a chat). With no provider key,
    use a local OpenAI-compatible model: see
    [Local OpenAI-compatible models](../harness/models.md#use-a-local-model).
    If a local model's calls still go to `api.openai.com`, the model you selected
    is not the alias: name the alias, or use exactly its `model` string.

    Garuda never turns a vendor CLI login (Claude Code, Codex, …) into an API key
    for the native runtime. To use a subscription, run that harness through
    [ACP](../use-cases/advanced.md#run-a-task-with-claude-code-codex-or-another-harness).

??? question "The wrong model is being used"

    `--model` on the command line wins. After it come `GARUDA_REASONING_MODEL`,
    `GARUDA_MODEL`, then model bindings in settings. A stray
    `GARUDA_REASONING_MODEL` in your shell beats `GARUDA_MODEL`. Read the
    `[garuda] reasoning=…` startup line to confirm the model and where its
    setting came from. The full order is in
    [How the model is chosen](../harness/models.md#how-the-model-is-chosen).

??? question "Rate limits, quota, or unexpected cost"

    - Start with a small task in the default mode. `eval` and `rigorous` make
      extra model calls.
    - Bound runs with `--max-turns` and `--deadline-sec`.
    - Leave the collection model off unless you need it (`--no-collection`).
    - Your provider's billing page is the authority on cost.
    - `harness.limit_reached: You've hit your usage limit ...` means an
      external harness (for example Codex or Claude Code) refused the turn at
      its plan limit. Wait for the reset time in the message (Claude's is
      given in UTC, for example `resets at 2026-11-26 15:00 UTC`), or use
      another harness in the role's `fallback:` chain. Garuda does not resume
      a `garuda run` by itself when the limit resets. A flow step stopped by a
      Claude limit stops the flow with `flow.quota_wait` and its reset time
      (`garuda flow show` prints `limit: five_hour; resets at ...`). Run
      `garuda flow resume` after the reset, or enable
      [quota recovery](../use-cases/automate.md#claude-flows) to resume it
      automatically. A checked flow (`--check`) waits for the reset in its
      own `garuda flow run` process and then continues; if that process
      stopped, `garuda flow resume` continues it. A host error such as `Disk quota
      exceeded (os error 122)` is not typed as a limit: it stays a plain
      `agent error`, so free disk space instead. Error text an agent sends
      back is redacted for secret patterns before Garuda stores or shows it.

## Permissions and modes

??? question "An approval of a run queued from the dashboard timed out"

    A run started with **Queue in background** parks each approval in the inbox for 300 seconds,
    then denies it (`Approval timed out: ...`). Answer it from the
    dashboard's Approvals page or with `garuda approvals answer`, or give it
    more time with `approvals: {park_timeout_sec: 1800}` in `~/.agent/garuda.yaml`
    (30 to 86400 seconds). A project `garuda.yaml` can only shorten it. See
    [Configuration](../workflows/configuration.md).
    A foreground step of a flow started from the dashboard asks the dashboard
    instead: its approval waits a fixed 5 minutes, which
    `park_timeout_sec` does not change.

??? question "\"Approval required but no handler configured\" or \"User denied\""

    The action matched an "ask" rule (for example `sudo`, `chmod`, recursive
    `rm`, or a profile's `ask` path). `garuda run` has nobody to ask, so it
    denies the action and records it. Either:

    - run the task in `garuda chat` with a `smart` profile (such as the default
      `build`) and answer the `y/N` prompt; or
    - change the profile's `path_rules` or `bash_rules` if the action should be
      allowed. See [your own agents](../use-cases/customize.md#create-your-own-agent).

??? question "A read-only run can't run tests, `git`, or `find`"

    That is expected. Read-only mode allows only inspection commands such as
    `ls`, `cat`, `grep`, `rg`, `head`, `tail`, `tree`, `diff`, and `jq`.
    Interpreters, build tools, test runners, `git`, and `find` are denied.

    - To review changes, save the diff first: `git diff HEAD > review.diff`.
    - To run tests, drop `--mode readonly` and use a
      [Docker workspace](../use-cases/change-code.md#run-untrusted-code-in-docker)
      if you don't trust the code.

??? question "Project Python tools or hooks don't load"

    They execute repository code, so a repository can't enable them by itself.
    Pass `--load-project-tools` for one run, or set `load_project_tools: true`
    (and `trust_project_hooks: true` for hooks) in `~/.agent/settings.yaml`.

## Workspaces

??? question "The `sandbox` workspace refuses to start"

    No OS sandbox backend is available. On Linux, Bubblewrap must be installed,
    and user namespaces must be allowed by the host's security settings. On
    macOS, Seatbelt is used.

    Use a Docker workspace instead. `--allow-unsandboxed` runs the task
    **unconfined** on the host; use it only when that is acceptable.

??? question "The Docker workspace fails or can't install dependencies"

    - Make sure the Docker daemon is running: `docker info`.
    - `--no-network` means the container can't download anything. Use an image
      that already has your toolchain (`--docker-image python:3.12`), or drop
      `--no-network`.
    - Raise the limits with `--docker-memory 4g --docker-cpus 4` if the build
      runs out of memory.
    - For `remote`, the workspace path must exist on the remote Docker host.

??? question "Garuda refuses because the workspace is in use"

    Another session holds a lease that lets it edit this workspace, and Garuda
    won't let two sessions mix their changes. If that session is still running,
    wait for it, or start yours in its own worktree:

    ```bash
    garuda run --isolation worktree -t "…"
    ```

    If the message says the holder's **parent is dead but descendant cleanup is
    not proved**, the other session crashed (for example it was killed with
    `kill -9`, or its terminal was closed). `garuda doctor` lists the lease as
    `lease.stale`. Release it with:

    ```bash
    garuda runtime recover --session ID   # the id, prefix or name from the message
    ```

    Recovery releases the lease, and the runtime capacity slots of the session
    and its flow steps, only when it can prove the owner is gone: the owner's
    pid has exited (or now belongs to another process), the commands that
    Garuda recorded for it are stopped, and no process the owner started
    (they carry its lineage in `GARUDA_OWNER_LINEAGE`) is still running. If a
    leftover process is still running, the refusal names its pid. Stop it and
    run the command again. Recovery never takes a lease from a running owner.
    A lease that a session **quarantined** (`lease.quarantined`) is kept on
    purpose until its cleanup is reconciled. Recovery can't release it, so use
    `--isolation worktree` (or `--no-edits` for read-only work) meanwhile.
    On Linux the proof reads `/proc`; on macOS it reads one `ps -E` listing of
    your processes and their start-time environments. If that listing fails,
    or a process of yours that started no earlier than the dead owner hides
    its environment, recovery refuses and says so: stop any process left from
    that run, then run the command again. Don't delete lease records by hand.

    If a dashboard or flow step's role worker is killed, the run does not
    quarantine. Its supervisor proves that the worker's whole process tree,
    including detached children, has stopped, so the step fails with
    `flow.step_failed` ("the role worker exited without a result") and the
    lease and slot are released straight away, while the dashboard is still
    running. A lease that still reads `lease.quarantined` after a worker kill
    either comes from an older Garuda or was quarantined because the worker
    itself asked to keep it or its cleanup could not be proved (for example
    its supervisor was killed too). Recovery keeps refusing those.

    A flow run with `--check` whose step role is refused before its prompt
    (a logged-out harness gives `role.start_failed`; a model the harness no
    longer offers gives `role.model_unavailable`) stops with that code, as it
    does without `--check`. It releases its lease and slot, and
    `garuda flow resume FLOW_ID` retries the step once the harness is fixed.
    Older Garuda versions ended such a flow with `flow.cleanup_unproved` and
    quarantined it; start a new flow for those.

    Without `--check`, a step whose harness refused to start (`role.start_failed`,
    `role.adapter_mismatch`, `role.options_unproven`, ...) records a stopped
    receipt with that code once the harness is proved gone (never started, or closed and reaped), and
    `garuda flow resume FLOW_ID` runs the step again as a new attempt. When the
    harness is not proved gone (its close failed, or a read-only step's Docker
    container may outlive its client), the flow is quarantined at once with
    `flow.cleanup_unproved`, and the refusal names the start failure. A flow
    already quarantined this way by an older Garuda stays quarantined; start a
    new flow.

    Without `--check`, a step whose turn failed (the agent errored, exited or
    timed out) and whose harness then could not be closed used to get an
    ordinary failed receipt, which `garuda flow resume` ran past although the
    harness might still be running. It is now quarantined at once with
    `flow.cleanup_unproved`; the receipt and the resume refusal
    (`flow.quarantined`) name the failure and the close error. A failed turn
    whose harness closed cleanly still stops with `flow.step_failed` and
    resumes as before.

    With `--check` or from the dashboard, a step refused by Garuda itself after
    it was launched used to stop with no receipt, so the flow had an unsettled
    attempt (a checked flow then stopped with
    `flow.verification_reconciliation_required`, and resume quarantined it).
    That covers `flow.workspace_changed` and `workspace.readonly_unenforced`
    before the step's worker started, and `flow.authority_changed` before it
    started or after it was proved closed. The attempt now gets a stopped
    receipt with that code and the flow stops with it. `garuda flow resume
    FLOW_ID` (or the dashboard's Resume) first checks the workspace and the
    configuration again: while the change stands it refuses before launching
    anything (a checked flow names the changed file); once you undo it (put the
    original `garuda.yaml` or agent file back, configure the confinement image,
    or restore the original workspace directory) it runs the step as a new
    attempt. A dashboard flow without checks resumes after
    `workspace.readonly_unenforced` only; after the other two, start a new run.

    A flow stopped by **SIGTERM** (`timeout`, `systemctl stop`, a CI cancel)
    settles like Ctrl-C: the running step is cancelled and its worker tree
    reaped. For a `--check` flow whose step closed provably, the attempt is
    recorded as a settled `flow.interrupted` stop, the lease and slot are
    released, the command exits 143, and `garuda flow resume FLOW_ID` reruns
    the step under the original checks. A flow without `--check` records the
    same stop when the lineage scan proves the step's processes gone, and
    `flow.quarantined` otherwise. If the flow was killed outright
    (`kill -9`, the OOM killer, a reboot) it stays `running` with a
    `lease.stale` and `capacity.stale` entry. Run
    `garuda flow resume FLOW_ID`: it does what `garuda runtime recover
    --session FLOW_ID` does, releasing them only when the flow's owner, every
    step worker, every process carrying its lineage, and every Docker
    container a confined step recorded are proved gone, then also proves the
    killed attempt's subreaper supervisor and worker gone by their recorded
    pids and start times. With all of that proved it records the attempt as
    stopped (`flow.interrupted`) and runs the step again as the next attempt
    (see [Crash continuation](../workflows/recovery.md#crash-continuation-checked-flows)).
    Otherwise it refuses with `flow.interrupted_unsettled`, says what is
    uncertain and what to run: a survivor is named by pid (stop it and resume
    again), a container comes with the `docker rm -f NAME` to run, and an
    attempt with no launch record (started by an older Garuda, or killed while
    its worker was being activated) can't be continued, so start a new flow.
    Running `runtime recover` on a step session points you at its flow.

    A SIGTERM during the **check phase** (every step done) records the flow
    `interrupted`. `garuda flow resume FLOW_ID` runs the checks again on the
    unchanged candidate. A flow left `quarantined` there, with
    `lease.quarantined` in `doctor` and `flow resume` refusing
    `flow.recovery_required`, needs `garuda runtime recover --session FLOW_ID`
    first. That command releases the lease only when the owner is proved dead
    and every check has a terminal receipt or never launched. A check that may
    still be running keeps the quarantine. If the workspace changed since the
    check phase, the rerun refuses, so start a new flow.

??? question "`sessions merge` fails with `integration.check_failed`"

    The check runs in Docker with your merged code mounted read-only, **no
    network**, and a non-root user, using `python:3.12-slim` unless you pass
    `--image`. That image has no pytest, and it can't install anything. Build
    an image with your test tools and pass it:

    ```bash
    printf 'FROM python:3.12-slim\nRUN pip install --no-cache-dir pytest\n' | docker build -t my-checks -
    garuda sessions merge NAME --image my-checks --check "python -m pytest -q -p no:cacheprovider"
    ```

    `-p no:cacheprovider` stops pytest from trying to write its cache to the
    read-only mount. Below the error, `garuda sessions merge` prints the failed
    check's exit code (or that it timed out) and the last 2000 characters of
    its output, with secrets redacted. An editing worker's integration result,
    `editing_worker` event and receipt carry the same as `check`.

    If every check fails as though the project were missing (`No module named
    ...`, `ls /src` empty), Docker cannot see the checked tree. Garuda writes
    it under its home (`<home>/worktrees/.checks`, under your home directory by default), not
    the system temporary directory, because a Docker VM such as Colima on macOS
    shares only your home directory. If your Garuda home
    (`GARUDA_GLOBAL_SETTINGS`) is outside the paths your Docker VM shares,
    move it or add a mount for it.

    Garuda removes each check tree when the check ends. One left by a killed
    process stays as a dot-named directory under `<home>/worktrees/.checks`;
    nothing sweeps it. When no merge or integration is running, you can delete
    those directories.

    Other codes: `integration.no_confined_checker` (Docker
    isn't available; a host check is never used instead), and a merge conflict
    refuses before any check runs.

    If Garuda was killed while a merge check ran, its container goes on running
    the check; `garuda runtime recover --session NAME` (the merged session)
    removes it once that Garuda process is proved gone.

??? question "A `--no-edits` run exits with status 3 and withholds its answer"

    Garuda found a change in the workspace after the run (or couldn't finish
    comparing), so it reports **changes detected** and records the changed
    paths. Nothing was reverted: run `git status` to inspect them. `--no-edits`
    can't be combined with `--isolation`, because it checks the workspace in
    place.

## Sessions and runtimes

??? question "`--resume` or `--session` says the reference is ambiguous or missing"

    Use `garuda sessions` and pass a longer prefix, the full ID, or `latest`.
    Ambiguous references fail before anything changes.

??? question "Native resume refuses: the session is owned by an external runtime"

    The session was handed off and the harness may still be acting. Check, take
    it back once the harness has stopped, then continue:

    ```bash
    garuda runtime recover --session latest
    garuda runtime reclaim --session latest
    garuda runtime resume --session latest -t "Continue natively"
    ```

??? question "`runtime handoff` refuses with `runtime.handoff_external_source`"

    Only a session the native runtime owns can be handed off. This one is
    owned by an external harness (a Claude or Codex role run, or an earlier
    handoff). Continue it on another runtime from its brief with
    `garuda run --resume S --as RUNTIME -t "..."`. To take it back natively
    once the harness has stopped, use `garuda runtime reclaim --session S`.

??? question "The Approvals page says `stale_request`, `already_answered` or `expired`"

    The page answered a request that is no longer the one it showed
    (`stale_request`: reload), one that already has an answer or a decision from
    the terminal, another tab or an earlier click (`already_answered`), or one
    past its expiry (`expired`; it is denied). "Answer recorded" only means the
    broker has the file: if the permission ceiling changed meanwhile, the broker
    denies it and says why in the session's approval decision.

??? question "A run refuses with `storage.unavailable: session store unavailable`"

    Garuda couldn't create or lock its session store (by default
    `~/.agent/sessions`, or `GARUDA_SESSIONS_DIR`), usually because the
    directory isn't writable by you. Nothing was started or written. Make the
    directory writable and owner-only (`chmod 700`), or point
    `GARUDA_SESSIONS_DIR` at one that is. `storage.corrupt_record` means a stored
    record is unreadable, malformed or from a newer Garuda version.

??? question "A `--bg` session stays `queued`"

    It's waiting for a free slot: its runtime is at its `capacity` limit, which
    foreground runs share. `garuda sessions` shows what holds the slots. A
    session that reads `crashed` lost its worker; its slot stays held until
    Garuda can prove its child processes are gone, so it isn't silently
    replaced. `garuda sessions cancel SESSION` removes a queued session or stops
    a running one. The worker's output is in
    `~/.agent/sessions/<id>/worker.log` (cut at 1 MB).

??? question "A run is refused: `runtime 'native' is at its capacity of N`"

    A foreground run never waits for a slot. Wait for a running session to
    finish, start this one with `--bg` so it queues, or raise `capacity` in
    `~/.agent/settings.yaml`.

??? question "A background run says its approvals were denied"

    Background runs, like every `garuda run`, have nobody to answer an approval,
    so the request is denied as soon as it's asked. Run the task in
    `garuda chat` to approve actions yourself, or change the agent's rules if
    the action should be allowed.

??? question "`sessions cancel` says the worker's pid was reused"

    The recorded process identity no longer matches that pid, so nothing was
    signalled; the session is marked failed. Garuda never signals a process it
    cannot prove is its worker.

??? question "A runtime shows as unavailable"

    Run `garuda runtime inspect <id>`. Common causes: the vendor CLI isn't
    installed or isn't on `PATH`, the runtime is disabled in
    `~/.agent/settings.yaml`, or its version check fails. Login and quota often
    show as `unknown`; that alone does not make a runtime unavailable. A
    `version probe timed out` warning means the CLI's `--version` was slower
    than its probe timeout; set `version_timeout_sec` on its manifest (see
    [Custom ACP servers](../guides/external-harnesses.md#custom-acp-servers)).

??? question "A harness fails to start: `initialize exceeded its 30s deadline`"

    The external harness did not answer its startup calls in time, which
    can happen on a loaded machine. Raise its deadline in your user
    `garuda.yaml`, for example
    `harnesses: {codex: {handshake_timeout_sec: 90}}` (5 to 600 seconds;
    default 30). See [Roles and flows](../workflows/configuration.md).

??? question "A `consult` call is refused (`consult.*`)"

    The code says why, and a refused consult never runs the other role or
    spends its budget (except `consult.timeout`, `consult.failed`,
    `consult.unexpected_changes` and `consult.comparison_timeout`, which did run
    and say so in the receipt).

    - `consult.comparison_timeout`: the consulted role answered, but the
      read-only snapshot check that runs afterwards did not finish within its
      grace period, so the answer is withheld. This usually means a very large
      or slow workspace; retry, or consult on a smaller checkout.

    - `consult.not_granted`: the asking role's `consult:` list (user
      `garuda.yaml`) does not include the target. Projects cannot grant it.
    - `consult.nested`: a consulted role tried to consult.
    - `consult.limit`, `consult.too_long`: `consults.max_per_session` or the
      question size limit was reached; raise it in your user file.
    - `consult.busy`: another consult from this session (or the same request id)
      is still in progress; consults run one at a time per asker.
    - `consult.capacity_unavailable`: the target's harness is at its
      `max_parallel`; consults never wait for a slot.
    - `consult.spend_unsupported`: a run-tree token or dollar cap is active,
      but the target uses ACP, whose model calls Garuda cannot meter. Choose a
      native consult target to keep the run-tree cap enforced.
    - `consult.snapshot_unsupported`, `consult.snapshot_unstable`: the workspace
      is not a git checkout Garuda can snapshot, or it changed (or background
      processes ran, or pausing the asker failed) while the snapshot was
      taken. The unlaunched request's slot is returned; retry when it is quiet.
    - `consult.target_unavailable`: the target role's agent requires a
      final-output schema or a completion check, which a read-only question
      can't satisfy.
    - `consult.isolation_unavailable`: an external target needs the Docker
      read-only confinement and it is not available.
    - `consult.transport_unsupported`: an ACP role has consult targets, but
      its adapter version has not proved MCP forwarding, structured permission
      identity and a workspace-pause handshake (or the run is confined and has
      no host consult socket), so the tool is not offered. The run prints
      `[garuda] consult not offered: consult.transport_unsupported: <reason>`
      once on stderr at start, and `sessions show` repeats it on the
      `consults` line. Use a native role for the asking side.
    - `consult.unauthenticated`: the consult endpoint of an ACP session refused
      the token (old or wrong); it is replaced whenever the session resumes.
    - `consult.payload_changed`: the same request id was reused with a different
      question.
    - `consult.interrupted`, `consult.quarantined`: Garuda was killed mid-consult,
      or the consulted process could not be confirmed stopped. The slot stays held
      until you inspect it with `garuda sessions`.

## Agents, roles and flows

??? question "`garuda agent check` reports `agent.*` errors"

    Version 1 definitions are strict, so mistakes are caught before a run. The
    message names the field and a fix. The common ones:

    - `agent.not_found`: no agent with that name, or no file at that path.
      `garuda agent list` shows the names; `garuda/build` is always the
      packaged agent.
    - `agent.unknown_field`: a typo such as `limits.max_turn`; `garuda agent
      show garuda/build` lists the real fields.
    - `agent.unsupported_field`: a field that isn't supported yet, such as
      `hooks:` (use settings hooks) or `write_policy:` (set it on a role).
    - `agent.invalid_budget`: the context numbers don't add up, or a deadline
      isn't positive.
    - `agent.project_widening`, `agent.required_gate`: a project agent asked for
      more permission than `agents.project_ceiling` allows, or tried to turn off
      a required check (`completion.verifier`, or a legacy profile's
      `enable_verifier: false`). A file inside the workspace is a project
      agent even when you pass it with `--agent-file`.
    - `agent.output_schema_*`: the output schema uses an unsupported keyword or
      a reference outside the file.

    See the [Agent definitions guide](../harness/agent-definitions.md#checks-before-a-run).

??? question "A `garuda serve` request is refused with `serve.launch_override_refused` or `agent.inline_over_http`"

    Both are JSON-RPC `-32602` refusals with the code in `error.data.code`;
    nothing is queued.

    - `serve.launch_override_refused`: the server was started with
      `--allow-agent` or `--permission-ceiling`, so a request may not change
      `workspace`, `workspace_kind`, `docker_host`, `docker_image`, `agents_dir`
      or `mcp_config`. Drop the field, repeat the configured value, or restart
      the server with the setting you want.
    - `agent.inline_over_http`: the request sent `agent_file`, `agent_spec`,
      `definition` or a non-name `agent`. Every server refuses a definition
      over HTTP; select an agent by name instead.

    See [Call Garuda over HTTP](../use-cases/automate.md#call-garuda-over-http).

??? question "`garuda recipe run` refuses with `recipe.*`"

    The recipe is checked before anything runs. The message names the field.

    - `recipe.invalid`: an unknown key, an empty `steps` list, a step without
      `agent` or `prompt`, an unknown `mode`, a `{{name}}` that isn't a declared
      parameter, or a file that isn't valid YAML.
    - `recipe.not_found` or `recipe.unreadable`: check the recipe path.
    - `recipe.agent_not_found`: `garuda agent list` shows the agent names.
    - `recipe.param_missing`: pass `--param NAME=VALUE` or give it a `default`.
    - `recipe.param_unknown`: the `--param` isn't declared under `parameters`.

??? question "A run says `verification: unavailable`"

    No check ran, so nothing verified the result. Pass `--check COMMAND`, add
    `checks:` to your `garuda.yaml`, or trust the project's checks with
    `garuda config trust`. The agent's own completion gate is reported
    separately as its self-check.

??? question "`config.project_untrusted`: the project's checks are ignored"

    The project's `garuda.yaml` asks Garuda to run something (checks, or a
    `native` model), and you haven't trusted this exact file. Review and trust
    it at a terminal with `garuda config trust`. Any edit to the file needs
    trust again.

??? question "`garuda doctor` reports `config.ok` but a role never runs"

    Check the role's `harness`: it must be a runtime ID from
    `garuda runtime list` (`native`, `claude`, `codex`, `cursor`, `opencode`,
    `pi`, `goose`, `omp`). `doctor` only checks the harnesses it recognises, so a
    misspelled one is skipped rather than reported.

??? question "A flow stops with `flow.output_missing`"

    The step didn't end with the `<garuda-artifact type="…">` block the next
    step needs, and the one repair turn Garuda gives an external (ACP) step did
    not supply it either (the receipt's `repairs`). For a native role, the block must be in the summary it passes to
    `task_complete`. Give the role an agent that says so; see
    [Level 5](../use-cases/teams.md#run-a-plan-build-review-flow).

??? question "A flow stops with `flow.artifact_malformed`"

    The step's answer has a `</garuda-artifact>` tag outside any block, or a
    `<garuda-artifact>` block (or one quoted inside it) that never closes.
    Garuda stops instead of guessing where the artifact ends. A complete
    envelope quoted inside a block is fine; the stop message names the line.
    A block whose text is not valid Unicode (a lone surrogate, as left by an
    emoji split across two escaped stream chunks) stops the same way; the
    message says so and the step can run again.
    Ask the role's agent to close each block once, at the end of its answer.
    A checked flow (`--check`) stopped this way, or with
    `flow.artifact_too_large`, resumes with `garuda flow resume FLOW_ID`,
    which runs that step again.

??? question "A flow stops with `flow.step_deadline` or `flow.step_silent`"

    The step ran past its `limits.deadline_min`, or its external harness sent
    nothing for `limits.silence_min` (`tool_silence_min` while a tool call was
    running). Garuda cancelled the turn and stopped the agent; the step's
    receipt has the stop and its `cause`. Check the step session
    (`garuda sessions show ID`) for what it was doing, raise the limit in
    `garuda.yaml` if the work needs longer, then `garuda flow resume FLOW_ID`
    to run the step again. See
    [Step limits](../workflows/long-running-steps.md#step-limits).

??? question "A flow stops with `flow.step_cut_off`"

    With `flows.protections: true`, the harness ended a step's turn at its
    output token limit (`max_tokens`) or request limit (`max_turn_requests`)
    before the step finished. Garuda sent one continuation in the same session
    and the next turn was cut off too (or the session had closed), so the step
    is not counted as done. Make the task smaller or raise the model's output
    limit, then `garuda flow resume FLOW_ID`; a step with `retries` runs again
    by itself. `garuda flow show` lists the step's continuation and the stop.
    See [Long steps](../workflows/long-running-steps.md#cut-off-turns).

??? question "A flow stops with `flow.step_no_progress`, `flow.step_max_turns` or `flow.step_refused`"

    A `long_run` step paused itself. `flow.step_no_progress`: for
    `long_run.no_progress_turns` turns nothing Garuda can measure changed (the
    step's files, its outputs). `flow.step_max_turns`: it used
    `long_run.max_turns`. A `long_run` step that reaches `long_run.max_hours`
    stops with `flow.step_deadline`. `flow.step_refused`: the model refused the
    task, which is never continued; a plain ACP step (no `long_run`) whose turn
    ended `refusal` also stops with `flow.step_refused`, never retried, instead
    of being recorded done. Read the step's progress file
    (`progress/STEP-ATTEMPT.jsonl` beside the flow's receipts, see `garuda flow
    show`) for each turn's stop reason, change and progress note, adjust the
    task or `long_run`, then `garuda flow resume FLOW_ID`. See
    [Long steps](../workflows/long-running-steps.md#long-steps-the-turn-loop).

??? question "A flow stops with `flow.step_repeated_failure`"

    With `flows.protections` on, Garuda watched an ACP step's harness and saw
    one tool call fail five times in one turn with exactly the same result. This
    is detection after the fact: Garuda cannot block a harness's tool call, so
    it ended the turn (which closes the harness session) and sent one more turn
    in a fresh session with a note. The step paused because the same call failed
    the same way again (or the step's container cannot restart its harness).
    Calls that succeeded, failed differently, depend on the time, were denied by
    Garuda or launched a detached process never count, and a wait or poll, or a
    successful change, between attempts starts the count again. Look at the call and its
    error in `garuda flow show FLOW_ID` (`repeated_failure` in the receipt),
    fix the cause, then `garuda flow resume FLOW_ID` runs the step again. It is
    never retried or routed automatically.

??? question "A long flow step looks stuck"

    `garuda flow show FLOW_ID` prints its live status: the step and attempt,
    the turn and harness sessions, how long ago it last did anything (its
    progress file and event log), its last context use, its deadline and the
    last checkpoint; `--json` has the same under `live`. A step with no turn
    finished yet is still listed, from the moment it launched. If the last
    activity is old and the step has `limits.silence_min`, the silence
    watchdog stops it with `flow.step_silent`; without it, stop the flow
    (Ctrl-C or SIGTERM settles a checked step, or an unchecked step proved gone,
    as `flow.interrupted`) and
    `garuda flow resume FLOW_ID`. A paused flow prints its stop code and the
    step and attempt it paused after, and for `flow.quota_wait` when the limit
    resets.

??? question "A flow stops with `flow.long_run_unsupported`"

    The step sets `long_run`, but its role runs on the native harness. The turn
    loop runs external (ACP) harness steps only: give the step an ACP role, or
    remove `long_run` from it.

??? question "A read-only flow step runs until it hits its turn limit"

    The native completion checker can ask a read-only step for evidence it
    isn't allowed to collect. Give read-only roles an agent with
    `completion: {verifier: false}`, as shown in
    [Level 5](../use-cases/teams.md#run-a-plan-build-review-flow).

??? question "A flow stops with `flow.review_not_independent`"

    The reviewer would run as the same harness and model as the role it
    reviews, one of that role's fallbacks, or a role it may consult. For a
    delegate step with `mode: edit`, both the lead and the worker count as
    reviewed roles. Give the
    reviewer a different model, or remove the reviewer from the reviewed role's
    `consult:` list. When the configured roles already collide, the flow stops
    before its first step (nothing ran); otherwise it stops when the reviewer is
    selected, after a fallback or consult made them share an identity.
    With `review: {verify_reported_model: true}` it also stops after the
    reviewer ran when the reviewer's harness reported the same model as the
    reviewed step on the same runtime; the reason names the model. Check
    `garuda flow show` for `model_mismatch` lines and fix the harness's model
    selection. See [reported models](../workflows/defining-flows.md#reported-models).

??? question "`garuda run` warns `ran <model>, not the requested <model>`"

    The harness reported, in its usage updates, running a different model than
    the one the role set; the run's cost is that model's. Claude Code, for
    example, runs sonnet for the `haiku` alias in plan mode. `garuda sessions
    show <id>` records both (`reported_model`, `requested_model`,
    `model_mismatch`). Pick a model the harness keeps in that mode, or run
    without the mode. See [`garuda sessions show`](cli.md#garuda-sessions-show).

??? question "A flow stops with `flow.review_candidate_unknown`"

    The reviewed step's workspace version can't tell candidates apart, usually
    because the workspace isn't a git work tree, so Garuda can't prove the
    reviewer saw what the step produced. Run the flow in a git repository, or
    set `independent: false` on the review to accept an unenforced binding.

??? question "`garuda flow show` says `flow.session_not_found` or `flow.not_a_flow`"

    `flow show` and `flow resume` take the flow ID that `garuda flow run`
    prints at the end (`"flow_session": "…"`, for a stopped flow too), a unique
    prefix of it, or `latest`. Prefixes and `latest` are looked up in the
    current project; pass `--workspace` from elsewhere. `flow.not_a_flow`
    means the ID names a session that isn't a flow, such as one flow step.

??? question "`garuda flow resume` stops with `flow.review_unresolved`"

    The reviewed step finished, but its reviewer never approved it: the review
    was invalid, still asked for changes after the last round, or never ran. A
    checked CLI flow can retry a settled reviewer failure before checks start
    when its saved review checkpoint and candidate still match. If resume
    reports `flow.review_unresolved`, start a new flow.

??? question "A checked flow stops with `flow.source_folder_untrusted`"

    Before a checked flow's first step, and before each step starts, Garuda
    checks the configuration files the flow was admitted with (your
    `garuda.yaml`, `settings.yaml`, agent definitions, project files). It
    refuses a file below a folder that other users can write to (group- or
    world-writable, other than a root-owned sticky folder such as `/tmp`) or
    that another user owns: someone else could swap the file between its reads.
    The message names the file and the folder. A common cause is `~/.agent`
    created under `umask 002`.

    Remove the write access, for example `chmod go-w ~/.agent`, or move the
    configuration to a folder only you can write to, then run
    `garuda flow resume FLOW` (the refused step gets a stopped receipt and runs
    again as a new attempt). `garuda flow show FLOW` reports the same stop.

    A folder that becomes writable by others while a step runs is caught when
    the step ends and reported as `flow.authority_changed` (the configuration
    the step was admitted with changed during it), with the same folder and
    remedy in its message.

    Garuda's own installed package is not held to this rule: a checked flow
    works when Garuda is installed below a shared-writable folder, such as a
    GitHub runner's `/opt/hostedtoolcache`. The `garuda` package folder and the
    folders above it may be writable by others, because whoever can write there
    can rewrite Garuda's code anyway; folders inside the package must not be,
    and every packaged file is still checked against the digest of what Garuda
    read. Before this, such a flow failed with
    `flow.verification_reconciliation_required: protected flow evidence is
    unavailable`.

??? question "A checked flow refuses resume with `flow.verification_reconciliation_required`"

    Garuda could not prove the original check request, stopped workspace and
    evidence, or a consistent check phase. Checked flows created before the
    resume checkpoint was introduced have no saved request. Start a new flow
    after inspecting the workspace and any retained check records. If you need
    to change configuration to fix a confinement refusal, use a new checked
    flow with the updated configuration.

    The checks are bound to the exact bytes of the configuration files they
    were resolved from, including the user `garuda.yaml`: any edit to one while
    the flow is stopped (even adding an unused role) refuses the resume, and the
    message names the file that changed. Restore its earlier contents and
    resume again, or start a new flow under the new configuration.

??? question "A flow stops with `flow.review_invalid`"

    The review block must be plain lines: `verdict: approve` or
    `verdict: changes`, then `findings:` and one `- [blocker|major|minor|nit] …`
    line per finding. Garuda gives the reviewer this format; a reviewer that
    adds Markdown or prose inside the block is refused rather than guessed at.
    An approval with nothing to report leaves `findings:` empty; a common
    "no findings" line such as `- none.` is accepted under `verdict: approve`
    only. A checked flow (`--check`) stopped this way resumes with
    `garuda flow resume FLOW_ID`, which runs the reviewer again on the same
    candidate.

??? question "`garuda flow resume` refuses with `flow.resume_in_progress`"

    The flow is still running: its own `garuda flow run` (or an earlier
    `garuda flow resume`) process holds its workspace lease, and the refusal
    names that process by pid. Nothing was written; the running step is not
    quarantined. Wait for that process to finish, or stop it (Ctrl-C or
    SIGTERM), then run `garuda flow resume FLOW_ID` again. On the dashboard the
    same code means the dashboard is still running the flow or another resume
    of it is unfinished.

??? question "`garuda flow resume` stops with `flow.stop_not_resumable`"

    The checked flow stopped before its checks with a code that a resume does
    not continue, for example `flow.review_changes_requested`. The message
    names that code. Nothing is wrong with the check records; start a new flow.

??? question "A read-only external role refuses with `workspace.readonly_unenforced`"

    A role on an external harness with `permissions: readonly` runs only in a
    Docker container that Garuda proves is confined. Set
    `harnesses.<id>.confinement.image` in your `garuda.yaml` to an image where
    you installed and logged in to the harness, and make sure Docker is
    running. Garuda never runs such a role on the host instead.
    For a flow, a missing image on a statically resolved read-only ACP step stops
    the flow before any step runs. The CLI prints the flow session ID and
    `workspace.readonly_unenforced`.

## Dashboard and MCP

??? question "The dashboard port is busy, or the browser doesn't open"

    Pick another port with `--port 8790`. Use `--no-browser` on headless
    machines and open the printed address yourself.

??? question "MCP tools don't appear"

    Run `garuda mcp list --no-connect` to see which config files were found
    and which servers they define. Then `garuda mcp list` connects and lists
    each server's tools. A project server marked "not trusted" never starts;
    review it and run `garuda mcp trust`. Project and global configs merge by
    default; set `GARUDA_MCP_MERGE=0` to use only one, or pass `--mcp-config FILE`.

??? question "`session.project_key_missing`: every run refuses"

    The key that names your projects (`.identity/key` in the session store) is
    gone, but saved sessions already use it. Garuda won't make a new one on its
    own, because that would split every project in two. Stop any running
    sessions, then run `garuda doctor --recover-project-ids`. Retained workspace
    leases block recovery even after expiry or parent death, because descendant
    cleanup remains unproved; the key is not staged or replaced on refusal.
    Sessions whose
    repository is still where it was (same path and filesystem identity) move
    to the new key with their names; any others keep their old id and still
    resolve by full ID.

## Error and stop codes

Every refusal, failure and stop Garuda reports carries a stable code such as
`flow.step_silent`. Codes are the contract: tools and tests match the code, never
the message. This index lists every code the package can emit, grouped by area.
A test (`tests/test_docs_reference.py`) fails when the code emits one that is
missing here.

Where a code shows up:

- **CLI**: `Error: CODE: message` on stderr. A refusal before any work starts
  exits 2; `garuda doctor`, `garuda config check` and `garuda agent check` print
  `✗ CODE: message` with a `fix:` line and exit 1 on an error.
- **Sessions**: `garuda sessions show S` prints a failed session's error code;
  a refused `--bg` run reads `refused` with the code.
- **Flows**: `garuda flow show FLOW` prints a stopped flow's stop code, its step
  and, for a failed step, that step session's error code.
- **Dashboard and JSON-RPC**: the code is in the error body
  (`error.data.code` for JSON-RPC `-32602`).

The usual next steps are: fix the named configuration key and run again; log
in with the harness's own CLI; wait for a usage-limit reset (or let
[quota recovery](cli.md#garuda-recovery-enable) do it); resume a stopped flow with
`garuda flow resume FLOW`; or, for an integrity guard you should never normally
see, leave Garuda's session files alone and attach
`garuda runtime support --session S` to an issue.

`acp.rpc_<number>` is an external harness's own JSON-RPC error number, recorded
as a session error code when the harness reports one; the message carries the
harness's text. A Python exception name (for example `RuntimeTimeoutError`) in
the same place means the harness failed without a numbered error.

### Setup and configuration

| Code | Meaning | What to do |
|---|---|---|
| `config.ok` | `garuda doctor` read `garuda.yaml`; the line lists its roles. | Nothing to do. |
| `config.missing` | `garuda doctor` found no user `garuda.yaml` (`~/.agent/garuda.yaml`), so no roles or flows are configured. Informational. | Run `garuda init` to propose one, or ignore it if you only use native runs. |
| `config.invalid` | A value in `garuda.yaml` is wrong; the message names the path and the file. Refused at start and reported by `garuda doctor`. | Fix the named path in that file; `garuda config show` prints what Garuda read. |
| `config.conflict` | Two settings disagree: a role names both `agent` and `profile` differently, a `settings.yaml` key sits in `garuda.yaml`, `harnesses.ID.max_parallel` differs from `capacity.ID` in `settings.yaml`, or `--runtime` or `--model` contradicts the selected role. | Keep each setting in one place: remove the value at the named path (`garuda config migrate` moves settings keys out of `garuda.yaml`), or drop the contradicting flag. |
| `config.unsupported_version` | The `version:` in `garuda.yaml` is not one this Garuda reads. | Set `version: 1` in that file. |
| `config.project_untrusted` | The project `garuda.yaml` asks Garuda to run something (checks, or a `native` model) and you have not trusted this exact file, so those parts are withheld. A warning. | Review and trust it at a terminal with `garuda config trust`. Any edit to the file needs trust again. |
| `config.project_widening` | The project `garuda.yaml` tried to grant more than your user file: a role `permissions` above `agents.project_ceiling` (in `settings.yaml`), or new `fallback`, `consult` or `approvals.allow` entries. A project may only narrow. | Narrow the value in the project file, or set it in your user `~/.agent/garuda.yaml`. |
| `config.trust_requires_terminal` | `garuda config trust` or `garuda init --project` ran without an interactive terminal. Trust needs a yes typed in a terminal, so nothing was written (exit 2). | Run the command again in an interactive terminal; `--yes` does not apply to `--project`. |
| `config.branching_signoff_unsupported` | A flow in `garuda.yaml` uses `on_result` and also has a `signoff` step. The first version of branching refuses the combination: a route could skip the sign-off or re-run the step it approved, and a sign-off rejection reruns its producer outside the branch path. Refused when the configuration loads. | Remove `on_result` or the `signoff` step, or split the work into two flows. |
| `config.signoff_disabled` | A flow in `garuda.yaml` has a `signoff` step, but sign-off steps are off: `approvals.signoff_steps` is unset or false in your user `garuda.yaml` (off by default). A project file may turn the setting off, never on (`config.project_widening`). Refused when the configuration loads and reported by `garuda doctor` and `garuda config check`. | Set `approvals.signoff_steps: true` in your user `~/.agent/garuda.yaml`, or remove the `signoff` step from the flow. |
| `config.parallel_edits_disabled` | A flow in `garuda.yaml` has a delegate step with `mode: edit`, but parallel editing is off: `approvals.parallel_edits` is unset or false in your user `garuda.yaml` (off by default). A project file may turn the setting off, never on (`config.project_widening`). Refused when the configuration loads. | Set `approvals.parallel_edits: true` in your user `~/.agent/garuda.yaml`, or remove `mode: edit` from the step. |
| `config.orchestrate_disabled` | A flow in `garuda.yaml` has an `orchestrate` step, but orchestrate steps are off: `flows.orchestrate` is unset or false in your user-level `settings.yaml` (off by default; a project file never turns it on). Refused when the configuration loads. | Set `flows: {orchestrate: true}` in `~/.agent/settings.yaml`, or remove the `orchestrate` step from the flow. |
| `settings.invalid` | `garuda doctor` found an invalid value in `~/.agent/settings.yaml` (or `GARUDA_GLOBAL_SETTINGS`). Errors from every section are collected with the file, key and a hint; exit 1, and harness probes are skipped. | Fix the named key as the hint says, then rerun `garuda doctor`. |
| `init.requires_confirmation` | `garuda init` had no terminal to confirm in and `--yes` was not passed, so the proposed `garuda.yaml` was not written (exit 2). | Run it in a terminal, or pass `--yes` to write it without asking. |
| `init.model_unused` | `garuda init --model HARNESS=ID` named a harness that init did not find on `PATH` (with none found, only `native` is accepted), or one that no proposed role uses (when Claude Code is installed every role uses `claude`); with `--flows`, also more than two models for one harness, or a second model that no proposed role uses (it is the reviewer's only when a chosen flow needs an independent reviewer on that harness). Nothing was written (exit 2). | Check the spelling against the `harnesses found` line, install the harness, or drop that `--model`. |
| `init.flows_unknown` | `garuda init --flows NAME` named something that is not a packaged flow (or no flow at all), so nothing was written (exit 2). The message lists the valid names. | Use names from the list, separated by commas, or `--flows all`; `garuda flow list` shows the packaged flows. |
| `init.flow_unsupported` | A flow named in `garuda init --flows NAME` cannot run on any harness init found: `research` runs its `lead`, `researcher` and `citer` only as Claude Code roles, and `split-build-review` needs a harness (ACP), not the native harness. Nothing was written (exit 2). | Install the harness the message names (Claude Code for `research`) and run init again, or leave that flow out of `--flows`. |
| `init.flows_project` | `garuda init --flows NAME` was combined with `--project`. `--flows` proposes roles and user-only settings (`approvals.signoff_steps`, `approvals.parallel_edits`) for your user `garuda.yaml`, so nothing was written (exit 2). | Run `garuda init --flows NAME` without `--project`; propose project checks separately with `garuda init --project`. |
| `model.credential_missing` | The selected native model has no usable credential: its provider's key variable (named in the message) is unset and its alias sets no `api_base`, or it is a subscription provider (`chatgpt/`, `github_copilot/`). Refused before any request by `garuda run`, `garuda chat`, native roles, the SDK and the dashboard's Chat (`400 model_credential_missing`). | Export the named key; or add a local OpenAI-compatible model alias with `api_base` ([how](../harness/models.md#use-a-local-model)) and select it; or run a Claude or Codex role from Starters or Flows. |
| `mcp.config_invalid` | `garuda mcp list` or `garuda mcp trust` could not read an MCP config file; the message gives the same refusal `garuda run` would (exit 2). | Fix the config file named in the message; `garuda mcp list --no-connect` shows which files were found. |
| `agent.untrusted_project_code` | A project MCP server is not trusted for this repository. An optional server is skipped with this warning; a run whose agent requires the server (or whose entry is marked required) is refused. | Review the server, then run `garuda mcp trust --workspace W NAME`. |
| `agent.untrusted_project_language_server` | The project's `settings.yaml` sets `language_servers`, which Garuda reads only from the global settings file, so the entry was ignored. A warning. | Move the `language_servers` entry to `~/.agent/settings.yaml` if you want it. |
| `agent.untrusted_project_browser` | The project's `settings.yaml` sets `browser`, which Garuda reads only from the global settings file, so the entry was ignored. A warning. | Move the `browser` entry to `~/.agent/settings.yaml` if you want the browser tool. |
| `browser.non_loopback_url` | The global `browser.url` is not a loopback address; the run of an agent that lists `browser` is refused. | Use `http://127.0.0.1:<port>` (or `::1`, `localhost`). |
| `browser.daemon_unreachable` | A `browser` tool call found no bridge daemon at `browser.url`. | Start the bridge daemon on this machine, then retry. |
| `browser.extension_disconnected` | The bridge daemon runs but its browser extension is not connected. | Open the browser with the bridge extension enabled. |
| `browser.invalid` | The global `browser` entry is malformed: not a mapping, an unknown key, a `bridge` other than `kimi-webbridge`, a `url` that is not a plain `http://` bridge address (no credentials, path or query), or a `timeout` or `max_output_bytes` out of range. The run of an agent that lists `browser` is refused; `garuda doctor` reports it. | Fix the entry as [browser](configuration.md#browser-in-settingsyaml) describes. |
| `browser.timeout` | A `browser` tool call got no answer from the bridge within `browser.timeout` seconds. Returned to the agent as the tool's error. | Check that the browser is responsive, or raise `browser.timeout` (at most 300). |
| `browser.bridge_error` | The bridge answered a `browser` tool call with an error of its own; the message carries the bridge's text. | Read the message; retry once the page or the bridge is in a usable state. |
| `browser.bad_reply` | The bridge's answer to a `browser` tool call was not the reply Garuda expects. | Check that the bridge daemon and its extension are current, then retry. |
| `browser.invalid_arguments` | The agent called the `browser` tool with arguments it does not accept. Returned to the agent, which normally corrects the call. | Nothing to do unless it repeats; then check the agent's instructions for the tool. |

### Design advice from config check

`garuda config check` prints these after the role rows as `[advice] ...` lines
(with `--json`, rows with `status: advice` and a `code`). They are advice about
a flow's design, never errors, and never change the exit code. See
[Design advice](../workflows/defining-flows.md#design-advice).

| Code | Meaning | What to do |
|---|---|---|
| `advice.edit_unchecked` | A step may edit and nothing after it reviews or checks the result. `config check` cannot see a `--check` on the command line, which would also cover it. | Add `review: {by: ROLE}` on the step, a later check step, or `checks:` in `garuda.yaml` (and `write_policy: no-edits` if the step need not edit). An `orchestrate` step takes only the review or the check step. |
| `advice.no_silence_limit` | An external harness step has no silence limit and no deadline, so a harness that hangs keeps the flow waiting. | Add `limits: {silence_min: 30}` (or a `deadline_min`) on the step or the flow, or set `flows: {protections: true}` in your global `settings.yaml`. |
| `advice.output_unread` | A step outputs a `patch`, `findings` or `review` that no later step reads. | Add the artifact to a later step's `inputs`, or remove it from `outputs`. |
| `advice.input_by_position` | A step takes a plain `plan` or `patch` input while several earlier steps output one, so it gets the latest by position. | Name the producer: `inputs: [{type: patch, from: STEP}]`. |
| `advice.review_not_independent` | A step sets `review.independent: false`, so the reviewer may run on the same harness and model as the step it reviews. | Remove `independent: false` and give the reviewer role another harness or model. |
| `advice.retry_keeps_edits` | A retried editing step runs in your checkout, so a failed attempt's edits stay and the next attempt starts on top of them. | Add `isolation: worktree` on the flow, `write_policy: no-edits` if the step need not edit, or drop `retries`. |

### Harnesses and runtimes

| Code | Meaning | What to do |
|---|---|---|
| `harness.ok` | The harness is installed and its login check says you are logged in. | Nothing to do. |
| `harness.cli_missing` | The harness's executable is not installed or not on `PATH`. An error for a harness a role uses, a warning for one used only as a fallback. | Install it as the fix line says, then rerun `garuda doctor`. |
| `harness.disabled` | The harness is listed in `disabled_runtimes` in `settings.yaml`, so it is not checked and cannot run. A warning. | Remove it from `disabled_runtimes` in `~/.agent/settings.yaml` to use it. |
| `harness.logged_out` | The harness's own login check (for Codex, `codex login status`) says you are logged out, so the run is refused before it starts (exit 2). A `--bg` session that waited reads `refused` with this code. | Log in with the harness's own CLI (for Codex, `codex login`), then run again. A role with a `fallback:` list moves to the next entry instead. |
| `harness.login_probe_failed` | The harness's login check command failed, so Garuda cannot tell whether you are logged in. A `garuda doctor` warning, never reported as logged out. | Run the command named in the fix line yourself to see why it failed. |
| `harness.login_timeout` | The login check did not answer within its timeout (10 seconds in `garuda doctor`). A warning, never reported as logged out. | Run the named command yourself; if it answers, the harness is usable. |
| `harness.login_unrecognized` | The login check answered with output Garuda does not recognise. A warning, never reported as logged out. | Run the named command yourself and read its answer. |
| `harness.path_differs_from_pin` | `garuda doctor`, with `harnesses.managed_versions` on: the harness's copy on `PATH` reports another version than the pinned one. Flows launch the pinned copy. | Nothing for flows; upgrade or remove the `PATH` copy if other tools should agree. |
| `harness.unpinned` | `garuda doctor`, with `harnesses.managed_versions` on: the harness has no pinned version, so it launches the copy on `PATH`. Informational. | Optional: `garuda runtime install ID VERSION`. |
| `harness.login_unknown` | The harness has no documented login check, or the last recorded check ended in an unknown state (dashboard Setup page). Informational. As a warning with `login not checked: ...`: Claude Code is older than 2.1.330, or it was still refreshing its login, which Garuda never interrupts. Never reported as logged out. | Run the harness once yourself to confirm you are logged in. For the warning, update Claude Code or check again in a minute. |
| `harness.not_checked` | The harness was not probed: no role uses it, its login has not been checked yet (dashboard Setup page), or its version and options are checked only at launch. Informational. | Check it with `garuda doctor --runtime ID`. |
| `harness.unknown` | `--runtime` (in `garuda run` or `garuda doctor`) names no known harness id or alias. | Use one of the ids the message lists; `garuda runtime list` shows them. |
| `harness.no_candidate` | A role has a `fallback:` list and no entry could start (each one was missing, logged out, out of quota or lacked the model). | Make at least one entry usable (install it, log in, or wait for its limit to reset), or change the role's `fallback:` list. |
| `harness.limit_reached` | An external harness (Claude Code or Codex) refused the turn because the account's usage limit is reached. The message gives the reset time when the harness reports one (Claude's is in UTC, for example `the five_hour limit resets at 2026-11-26 15:00 UTC`). It is also the reason a role's `fallback:` chain skips a Codex entry whose limit Garuda has proved exhausted. | A `garuda run` or chat session is never resumed for you: wait for the reset and run again, or use another harness in the role's `fallback:` chain. A Claude flow step does not fail: the flow parks with `flow.quota_wait` and records the reset (`garuda flow show` prints it). It continues without you if quota recovery was enabled before the flow started (`garuda recovery enable`; the hourly tick resumes it about two minutes after the reset), or if it is a `--check` flow (its own `garuda flow run` process waits and then continues). Otherwise, or if that waiting process stopped, run `garuda flow resume FLOW` after the reset; a dashboard flow is resumed from the dashboard once the reset has passed. A Codex step stops with `flow.step_failed`: quota recovery resumes it once Codex's account read shows quota again; without recovery, run `garuda flow resume FLOW` after the reset. |
| `runtime.selection_refused` | No runtime satisfies the request: an explicit `--runtime` (or an agent's pinned runtime) is not configured or not usable, or no rule, default or native fallback could start. Exit 2; a `--bg` session records the same code. | Read the reasons in the message, check the runtime with `garuda runtime inspect ID` or `garuda doctor --runtime ID`, or choose another with `--runtime`. |
| `runtime.handoff_external_source` | `garuda runtime handoff` only hands off a session the native runtime owns; this one is owned by an external harness. | Continue it on another runtime with `garuda run --resume S --as RUNTIME -t "..."`, or take it back natively with `garuda runtime reclaim --session S` once the harness has stopped. |
| `runtime.handoff_native_target` | `garuda runtime handoff --to native` (preview or `--confirm`): the native runtime is never a handoff target. Exit 2; over JSON-RPC an error with `data.code`. | Continue the session natively with `garuda runtime resume`, or name an external runtime with `--to`. |
| `runtime.handoff_not_external` | The handoff target resolved to a runtime that is not an external (ACP) runtime. Exit 2; over JSON-RPC an error with `data.code`. | Name an external runtime (`garuda runtime list` shows them), or resume the session natively. |
| `runtime.unknown` | Catch-all failure code for an error Garuda could not classify further. Shows as a turn's failure code or as a cause in `garuda runtime support`. | Read the detail in `garuda sessions show S`. If it does not explain the failure, collect `garuda runtime support --session S` and report it. |
| `acp.timeout` | A call to an external harness over ACP passed its deadline, for example the startup handshake (`initialize exceeded its 30s deadline`). Recorded as the turn's failure code and as a cause in `garuda runtime support`. In a flow, a silent step is reported as `flow.step_silent` instead. | For a slow start, raise `harnesses.ID.handshake_timeout_sec` in your user `garuda.yaml` (5 to 600). Otherwise run again, or `garuda flow resume FLOW` for a flow step. |
| `acp.process_exit` | The external harness process exited unexpectedly; the record keeps its exit code and the end of its stderr. | Check the harness on its own (`garuda doctor --runtime ID`, or run its CLI), then run again or `garuda flow resume FLOW`. |
| `acp.cancelled` | A pending call to the harness was cancelled: the run was stopped (Ctrl-C, a cancel, a flow stop), or the agent ended its turn cancelled, often after Garuda denied an action it asked for. | Nothing if you stopped it. If an action was denied, see `permission.denied`, then run the task again. |
| `acp.repeated_failure` | The opt-in repeat watch ended a harness turn: one tool call failed the same way, with the same result, as many times as the watch's limit. Garuda cannot block the harness's own tool, so it ended the turn and stopped the agent. Only a caller that asked for the watch can see it. | Read the step's last events for the failing call, fix what it needs (a missing path, a tool, a permission), then run the task again. |
| `permission.denied` | Garuda's permission broker denied an action the agent requested, and the turn ended. Recorded as a cause (boundary `permission-broker`) in the session's evidence. | Answer approvals where someone can (`garuda chat`, the dashboard, `garuda approvals answer`), or allow the action in the role's or agent's rules if it should be allowed. |
| `readonly.docker` | `garuda doctor`: read-only steps on this harness run in its Docker confinement image; `readonly_without_docker` is ignored while an image is configured. Informational. | Nothing to do. |
| `readonly.separated` | `garuda doctor`: read-only flow steps on this harness run separated, on a throwaway copy of the workspace, not confined (`harnesses.<id>.readonly_without_docker: copy`). Informational. | Nothing to do; set `harnesses.<id>.confinement.image` for Docker confinement. See [the separated tier](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier). |
| `readonly.separated_unsupported` | `garuda doctor`: the harness sets `readonly_without_docker` but cannot use it (only Claude Code and Codex can), so its read-only steps refuse without a confinement image. A warning. | Configure `harnesses.<id>.confinement.image`. |

### Roles

| Code | Meaning | What to do |
|---|---|---|
| `role.model_not_allowed` | The role's (or a fallback's) `model_id` is not in `harnesses.ID.allowed_models`. Refused before any probe. | Add the model to `harnesses.ID.allowed_models`, or change the role's model. |
| `role.model_unavailable` | The harness does not offer the role's model this session. A flow step stops with this code and releases its lease and slot. | Pick a model the agent offers (`garuda config check --probe` lists them) or add a `fallback:` entry; for a flow, then `garuda flow resume FLOW`. |
| `role.options_unproven` | The role sets `model_id`, `effort` or a harness mode on an adapter version for which Garuda has not proven it can set them. | Remove those keys from the role, or use a proven adapter version. |
| `role.option_missing` | The harness offers no option of that kind (for example effort) for this model in this session. Refused before the prompt. | Remove the option from the role, or choose a model that has it. |
| `role.option_unavailable` | The value the role sets (effort or mode) is not among those the harness offers for this model; the message lists them and, for a mode, which `permissions` fit. | Use one of the listed values, or another model. |
| `role.option_not_applied` | Garuda set an option but the harness reports a different value afterwards (for example the model does not support that mode). | Choose a model that supports the option, or the permissions the message suggests. |
| `role.adapter_mismatch` | The ACP adapter reported a different version at `initialize` than the `--version` Garuda checked before launch, so no option was set and nothing was prompted. | Reinstall a single adapter version so `--version` and the running agent agree. |
| `role.mode_unknown` | The requested `harness_mode` is not one Garuda knows for that harness, so it cannot check it against the role's permissions. | Use a mode from [A role's harness mode](../workflows/roles.md#a-roles-harness-mode). |
| `role.mode_exceeds_permissions` | The role's `harness_mode` (or `--harness-mode`) needs more than the role's `permissions` or the step allows; a no-edits step allows only modes that cannot write. Refused before launch. | Pick a mode that fits (see [A role's harness mode](../workflows/roles.md#a-roles-harness-mode)), or raise the role's `permissions`. |
| `role.mode_needs_role` | `--harness-mode` was given without a role. | Add `--role NAME`, or drop `--harness-mode`. |
| `role.mode_unenforced` | Before the first prompt, the mode the harness reports needs more permission than the run allows, or the harness reports no mode or one Garuda cannot classify. | Use a proven adapter version (the message names them), or give the role `permissions` that cover the reported mode. |
| `role.workspace_unsupported` | A role on an external harness, or a run that names one with `--runtime`, cannot run in a non-local `--workspace-kind` (sandbox, tmux, docker or remote), because those flags do not confine an external harness. A `fallback:` chain skips such entries with this reason. | Run that role with the local workspace kind (read-only roles get Docker through `harnesses.ID.confinement.image`), or use a native role. |
| `role.start_failed` | The role's harness could not start (for example logged out or timed out). A role is bound to its harness, so no other runtime is used. A flow step stops with this code, records the attempt as a stopped receipt and releases its lease and slot. If a flow without `--check` cannot prove the harness process gone after the failed start, it quarantines the attempt instead (`flow.cleanup_unproved`, naming this code). | Fix the cause in the message (log in, install, raise the handshake timeout), then run again or `garuda flow resume FLOW`, which runs the step again as a new attempt. |
| `agent.field_unsupported` | A role on an external harness names an agent with a field the harness cannot honour (only effort, permission mode and added instructions pass; for example `tools.mcp`, `model.binding`, `instructions.mode: replace` or `output.schema` are refused), or sets `permissions.mode` on an adapter that cannot select modes. | Remove the named fields from that agent, give the role a separate agent, or run the role on the native harness. See [A role's agent](../workflows/roles.md#a-roles-agent). |

### Agent definitions

| Code | Meaning | What to do |
|---|---|---|
| `agent.ok` | `garuda agent check` resolved the definition; the message shows its `extends` chain. | Nothing to do. |
| `agent.not_found` | No agent with that name, no file at that path, or an agent the definition `extends` is missing. | Check the name with `garuda agent list`, or the path to the file. `garuda/build` is always the packaged agent. |
| `agent.invalid` | Fallback code when a role's agent definition is refused without a more specific code. Every current definition error carries its own code, so you should not normally see it. | Run `garuda agent check NAME` for the specific diagnostic. |
| `agent.invalid_name` | The agent reference is not a valid name: empty, absolute, containing `..` or a backslash, or with an unknown namespace. | Use a plain name, or `garuda/`, `user/` or `project/NAME`. |
| `agent.unsupported_version` | The definition's `version:` is not one this Garuda reads. | Set `version: 1`. |
| `agent.unknown_field` | A field that does not exist, often a typo such as `limits.max_turn`. | Remove or rename it; `garuda agent show garuda/build` lists the real fields. |
| `agent.unsupported_field` | A recognised field that is not supported yet, such as `hooks:` or `write_policy:`. It is refused rather than ignored. | Remove it: use settings hooks, or set `write_policy` on a role. |
| `agent.invalid_value` | A field has the wrong type or a value outside its choices (the message says which), `workspace.docker.memory` is empty, `0` or not a size such as `2g`, a rule list is malformed, or the definition is not a mapping or not a regular file. | Fix the value at the named path; `garuda agent show NAME` lists the fields. |
| `agent.invalid_budget` | The context numbers do not add up (output reserve plus safety margin do not fit `context.max_tokens`), or a deadline is not positive. | Adjust the named budgets so they fit. |
| `agent.invalid_yaml` | The definition's YAML has more than 64 aliases or is nested more than 16 levels deep. | Simplify the YAML (fewer aliases, less nesting). |
| `agent.too_large` | The definition file is over 256 KiB. | Keep the definition under 256 KiB. |
| `agent.ambiguous_instructions` | A Markdown definition has both a body and `instructions.text`. | Use either the Markdown body or `instructions.text`. |
| `agent.instruction_file_missing` | A file listed in `instructions.files` does not exist. | Create the file, or remove it from the list. |
| `agent.path_escapes` | The definition file, an `instructions.files` entry or the `output.schema` path resolves outside the agent's directory or repository, or is a symlink. | Keep the path inside the agent's own directory or repository, as a regular file. |
| `agent.extends_cycle` | The `extends` chain leads back to an agent already in it. | Break the cycle at the named path; to build on a packaged agent, extend `garuda/NAME`. |
| `agent.extends_too_deep` | The `extends` chain is longer than four levels. | Flatten the chain to at most four levels. |
| `agent.unknown_tool` | `tools.add` names a tool that is not registered. | Use a registered tool name. |
| `agent.unknown_tool_option` | `tools.options` sets an option the tool does not declare, or options for a tool that takes none. | Use an option the tool declares; `garuda agent show` lists them. |
| `agent.unknown_skill` | `skills.include` names a skill Garuda cannot find. | Add the skill, or remove it from `skills.include`. |
| `agent.unknown_subagent` | `tools.subagents` names an agent that does not exist. | Define the agent, or remove it from `tools.subagents`. |
| `agent.unknown_mcp_server` | `tools.mcp` names a server that no MCP config defines. | Configure the server, or remove it from `tools.mcp`. |
| `agent.mcp_tools_unknown` | The agent uses MCP servers whose tools are known only to a running server, so `garuda agent check` cannot list them. Informational. | Start a run (or `garuda mcp list`) to see the tools those servers provide. |
| `skill.tool_not_granted` | A skill the agent loads names tools in `allowed-tools` that the agent does not have. A warning; `allowed-tools` is advisory. | Grant those tools to the agent, or expect the skill to work without them. |
| `skill.invalid_frontmatter` | A skill file's front matter is not valid YAML, is not a mapping, or has a `name` that is not text. A warning: the skill is skipped and the other skills still load. | Fix the front matter in the named file (quote a value that contains `: `), or remove the skill. |
| `agent.project_widening` | A project agent asked for more permission than `agents.project_ceiling` allows. | Lower the permissions in the project file, or pass `--permission-mode` for one run. |
| `agent.required_gate` | A project agent tried to turn off `completion.verifier`, or the acceptance contract in `eval` or `rigorous` mode. A legacy project profile (no `version:`) is held to the same rule: `enable_verifier: false`, or `enable_acceptance_contract: false` with `mode: eval` or `rigorous`. A file whose real path is inside the workspace is a project agent however it is named, so `--agent-file`, `garuda agent check PATH` and `garuda agent migrate PATH` refuse it too (migrate writes nothing). The message names the file and the key. Project trust does not lift it. | Remove the key from the project file, and pass `--no-verifier` for one run to skip the verifier. To run the file as your own, move it to your user agents directory (`~/.agent/agents/`; the message prints the path) or anywhere outside the workspace. |
| `agent.legacy_warning` | A legacy profile (no `version:`) has a key that version 1 reads differently or ignores. A warning from `garuda agent check`. | Fix the key, or run `garuda agent migrate PATH` to see the version 1 form. |
| `agent.migrate_changes_behaviour` | `garuda agent migrate PATH --write` found that the version 1 form would behave differently, so it wrote nothing (exit 2). The preview lists each `changes behaviour` line. | Edit the file by hand using the preview, or keep the legacy file, which still works. |
| `agent.migrate_conflict` | The file changed between `garuda agent migrate` reading it and writing it, so nothing was replaced. | Run `garuda agent migrate PATH --write` again. |
| `agent.narrow_refused` | SDK only: `AgentSpec.narrow(...)` was asked for something looser than the spec (a looser permission mode, more tools, wider MCP, subagent or domain allowances, larger budgets, or a disabled check). | Pass only stricter values to `narrow`; write a separate definition for a looser agent. |
| `agent.instructions_too_large` | The agent's instructions and skills alone are over `memory.max_total_chars`, after memory and context were trimmed. A version 1 definition is refused; a legacy profile logs a warning. | Shorten the instructions, or raise `memory.max_total_chars`. |
| `agent.prompt_over_budget` | The instructions and skills alone do not fit the model's token budget (`context.max_tokens` minus the output reserve and safety margin), after memory and context were trimmed. A version 1 definition is refused. | Shorten the instructions or skills, or raise `context.max_tokens`. |
| `memory.truncated` | A memory file is longer than `memory.max_chars` (default 8,000), so only its first part reaches the model. Shown by `garuda agent prompt NAME`. | Shorten the file, or move detail into files the agent can read. |
| `memory.trimmed` | The whole prompt was over `memory.max_total_chars` or the model's token budget, so a section (the context pack first, then notes, then project memory) was shortened or dropped. Shown by `garuda agent prompt NAME`. | Shorten that file, or raise `memory.max_total_chars`. |
| `memory.path_escapes` | A project memory file (`memory.project`) is an absolute or `..` path, resolves outside the workspace, or is an unreadable symlink. A version 1 agent is refused; a legacy profile skips the file with this diagnostic. | Point `memory.project` at a file inside the repository. |
| `agent.output_schema_invalid` | The `output.schema` file is not a valid JSON Schema object, or a node in it has the wrong shape. | Fix the schema file named by the path. |
| `agent.output_schema_unsupported` | The schema uses a keyword Garuda refuses rather than ignores: `format`, `pattern`, `patternProperties`, `content*`, `$id`, `$anchor` or `$dynamic*`. | Remove the keyword; see [Structured output](../harness/agent-definitions.md#structured-output). |
| `agent.output_schema_ref` | A `$ref` leaves the file, does not resolve, or points into data such as `default`, `examples`, `const` or `enum`. | Use only same-file references to schema nodes (`#/$defs/...`). |
| `agent.output_schema_too_large` | The schema is over 64 KiB, 32 levels deep or 64 references. | Shrink the schema (size, depth, references). |
| `agent.output_invalid` | The agent's final `result` still did not match its `output.schema` after two repair turns, so the run failed and returned no output. | Tell the agent in its instructions what the result must look like, or relax the schema. |

### Subagent delegation

| Code | Meaning | What to do |
|---|---|---|
| `agent.subagent_not_allowed` | The agent asked `invoke_subagent` for an agent that is not in its `tools.subagents` list (or the list is empty). Returned to the model as a refused tool result. | Add the agent to `tools.subagents` if it should be allowed. |
| `agent.delegation_too_deep` | The subagent would nest more than two levels deep. Returned to the model as a refused tool result. | Nothing to configure; the limit is fixed. Let the parent do that part of the work itself. |
| `agent.delegation_exhausted` | The run's subagent tree has already started its eight children (every child in a batch counts). Returned to the model as a refused tool result. | Nothing to configure; start a new run for further delegated work. |
| `agent.delegation_busy` | A subagent is already running; a run starts one child at a time. Returned to the model as a refused tool result. | Nothing; the agent can delegate again when the running child finishes. |
| `agent.delegation_deadline` | The run's deadline passed before, or while, the child was prepared. Returned to the model as a refused tool result. | Raise `--deadline-sec` (or `limits.deadline_sec`) if the work needs longer. |

### Memory notes

| Code | Meaning | What to do |
|---|---|---|
| `agent.notes_unavailable` | `memory.notes: propose` cannot work: cross-process file locking or the redaction gate is missing (the definition is refused), the `remember` tool was called without notes enabled, or the proposal could not be stored. | Remove `memory.notes: propose` on a platform without file locking; for a storage error, make the session store (`~/.agent/sessions` or `GARUDA_SESSIONS_DIR`) writable. |
| `memory.empty` | The agent called `remember` with no text. Refused tool result. | Nothing; the agent should send the note text. |
| `memory.too_long` | A note, or your edit in `garuda memory review`, is empty or over 500 characters. | Keep the note to 1-500 characters. |
| `memory.secret_shaped` | The note, or your edit, looks like it contains a secret, so nothing was recorded. | Reword it without the secret. |
| `memory.invalid_scope` | `remember` was called with a scope other than `user` or `project`. | Use `user` or `project`. |
| `memory.invalid_action` | `remember` was called with an action other than `propose` or `search`. | Use `propose` or `search`. |
| `memory.limit` | The task already recorded ten proposals (its subagents share the count). | Review them with `garuda memory review`; a new task can propose more. |
| `memory.invalid_provenance` | A proposal's evidence, sources, `supersedes` or `expires_at` is malformed or secret-shaped: more than eight sources, a path outside the workspace, or `supersedes` naming a note that is not accepted in the same project and scope. | Fix the named field in the proposal. |
| `memory.source_refused` | The permission policy does not allow reading a source the proposal references, so no source was read. | Drop that source, or allow reading it in the agent's rules. |
| `memory.source_unavailable` | Garuda could not fingerprint a referenced source (for example it does not exist). | Reference a file that exists in the workspace. |
| `memory.invalid_budget` | A note search asked for `max_chars` outside 256-4000 or `limit` outside 1-10. | Use values in range (`garuda memory search QUERY --max-chars N --limit N`). |
| `memory.invalid_query` | A note search query is over 200 characters or contains no word. | Search with 1-200 characters that include a word. |
| `memory.invalid_proposal` | The proposal id is not a 32-character hex id. | Use an id shown by `garuda memory list`. |
| `memory.unknown_proposal` | No proposal with that id exists in this project. | Check `garuda memory list`. |
| `memory.not_pending` | The proposal was already accepted or rejected. | Nothing; it is decided. |
| `memory.foreign_project` | The proposal, its directory or the run's workspace belongs to another project. | Run `garuda memory` from the project the note was proposed in, or pass `--workspace`. |
| `memory.symlink_target` | The memory file (`~/.agent/memory.md` or `.agent/memory.md`) or its directory is a symbolic link, leaves the project or cannot be opened, so the note was not written or the file was not loaded. | Replace the link with a regular file inside the project. |
| `memory.stale` | The proposal changed after it was shown, its record does not match its digest or filename, or the target of an interrupted acceptance changed. Integrity guard. | Run `garuda memory review` again. If it repeats, do not edit Garuda's session files; collect `garuda runtime support --session S` and report it. |
| `memory.unavailable` | The proposal store or an accepted note could not be read safely (a symlinked or non-directory store, unreadable records, or an unconfirmed project identity). Integrity guard. | Do not edit Garuda's session files; collect `garuda runtime support --session S` and report it. |

### Sessions, approvals, leases and capacity

| Code | Meaning | What to do |
|---|---|---|
| `session.not_found` | The `--resume` reference (or `params.resume` over `garuda serve`) matches no session. | Run `garuda sessions` and pass the full id, a longer prefix, a name, or `latest`. |
| `session.unreadable` | `garuda runtime recover`, `reclaim` or `handoff` found the session's `meta.json` missing, not valid JSON (for example a torn write) or not a session record. Nothing was changed. | Inspect `~/.agent/sessions/<id>/meta.json` (or under `GARUDA_SESSIONS_DIR`); restore `meta.json` from a backup, or remove the broken session directory if the session is not needed. |
| `session.as_needs_resume` | `--as RUNTIME` was given without `--resume`. | Add `--resume S`. |
| `session.live_owner` | The session you are resuming is still running. | Wait for it, or stop it with `garuda sessions cancel S`, then resume. |
| `session.name_taken` | `--name` is already used by another session in this project. | Choose another name. |
| `session.tag_unknown` | `--with NAME` or `--with-id ID` names no session (for `--with`, in this project). | Check the name or id with `garuda sessions`. |
| `session.cross_project_context_denied` | `--with` or `--with-id` names a session of another project, and sharing it was not granted. | Use `--with-id ID --allow-cross-project-context`, or confirm when asked at a terminal. |
| `session.tag_unsafe` | The name record of a tagged session is unsafe (a symlink or a malformed marker). Integrity guard. | Do not edit Garuda's session files; collect `garuda runtime support --session S` and report it. |
| `session.project_identity` | Garuda could not settle the project identity: a `--name` is invalid (lowercase letters, digits and `-`, at most 48 characters), no automatic name was free, or the project key is unreadable or malformed. | Fix the session name. For a key error, do not edit Garuda's session files; collect `garuda runtime support --session S` and report it. |
| `session.project_key_missing` | The key that names your projects (`.identity/key` in the session store) is gone, but saved sessions already use it, so every run refuses. | Stop any running sessions, then run `garuda doctor --recover-project-ids`. |
| `approval.not_found` | `garuda approvals answer` found no parked approval with that id for the session. | List the current ones with `garuda approvals list S`. |
| `approval.answered` | That approval already has an answer or a decision (from the terminal, the dashboard or an earlier command). | Nothing; the first answer stands. |
| `approval.stale_request` | With `--digest`, the pending request is no longer the one you were shown. | Run `garuda approvals list S` again and answer the current request. |
| `approval.expired` | The approval is past its expiry and has been denied. | Nothing to answer. To give background steps more time, set `approvals.park_timeout_sec` in `~/.agent/garuda.yaml` (30 to 86400). |
| `approval.owner_gone` | The run that parked the approval has exited, so no one would act on an answer. | Nothing to answer; `garuda runtime recover --session S` withdraws it. |
| `approval.invalid_id` | The approval id could leave the approvals directory, so it was refused before any file was touched. | Copy the id exactly from `garuda approvals list S`. |
| `approval.refused` | The request file was modified, belongs to another session, or could not be read, so no answer was written. Integrity guard. | Do not edit Garuda's session files; collect `garuda runtime support --session S` and report it. |
| `approval.unavailable` | The session's approvals directory could not be used (it is not owner-only, or an OS error occurred). | Make the session store owner-only (`chmod 700`) and writable, then answer again. |
| `lease.held` | `garuda doctor`: a running session holds the lease on that workspace. Informational. | Wait for that session, or stop it; start yours with `--isolation worktree` meanwhile. |
| `lease.overdue` | The lease is past its expiry, but its owner process is still running. A warning. | Wait for the owner, or stop that session. |
| `lease.stale` | The lease's owner is dead (for example killed with `kill -9`, or its terminal closed). | Run `garuda runtime recover --session S`; it releases the lease once it proves no descendant survives. If it refuses, do what its reason says (stop the process it names, or restore `ps`) and run it again. For a flow, `garuda flow resume FLOW` does the same. |
| `lease.unknown` | Garuda cannot tell whether the lease's owner pid is alive. A warning. | Check that pid yourself; use `--isolation worktree` meanwhile. |
| `lease.quarantined` | A session kept its lease on purpose because its cleanup or a phase was not reconciled. Recovery cannot release it. | See `garuda sessions show S`; use `--isolation worktree` (or `--no-edits`) meanwhile. |
| `keep_awake.available` | `garuda doctor`: a sleep inhibitor for `flows.keep_awake` is on PATH; the message says whether the setting is on. Informational. | Nothing. |
| `keep_awake.unavailable` | `garuda doctor`: no sleep inhibitor (`caffeinate` on macOS, `systemd-inhibit` on Linux) is on PATH, so `flows.keep_awake` cannot keep the machine awake. Informational. | Install the tool, or leave `flows.keep_awake` off. |
| `tree_cleanup.survivor` | `garuda doctor`: a process `runtime.tree_cleanup` killed at a step's end was still running at its last check, and its pid still names that process. A warning. | Check it with `ps -p PID` and stop it if it is yours. |
| `tree_cleanup.unreadable` | `garuda doctor`: Garuda could not read the identity of a process left by a step, so it never signalled it; or a survivor record could not be read. A warning. | Check the pid with `ps -p PID`; stop it yourself if it is yours. |
| `lease.unreadable` | A lease record could not be read; a corrupt lease blocks its workspace. A `garuda doctor` warning. | Do not delete lease records by hand; collect `garuda runtime support --session S` for the holding session and report it. |
| `capacity.held` | `garuda doctor`: a running process holds a runtime capacity slot. Informational. | Nothing; the slot frees when its owner ends. |
| `capacity.stale` | A capacity slot's owner is dead. | Run `garuda runtime recover --session S`; it releases the slot once no descendant survives. If it refuses, do what its reason says (stop the process it names, or restore `ps`) and run it again. |
| `capacity.retained` | A slot is not released automatically: its owner quarantined it, it is bound to a queued session or loaned, or its owner's liveness is unknown. A warning; the reason is in the message. | See `garuda sessions show S`; a queued session can be removed with `garuda sessions cancel S`. |
| `capacity.unavailable` | A dashboard flow or role run was refused at start because its runtime had no free capacity slot; nothing was launched. | Wait for a running session to finish, or raise `capacity` in `~/.agent/settings.yaml`. |
| `capacity.unreadable` | The capacity records could not be read; a corrupt record blocks its runtime. A `garuda doctor` warning. | Do not delete capacity records by hand; collect `garuda runtime support --session S` and report it. |

### Serve, dashboard and recipes

| Code | Meaning | What to do |
|---|---|---|
| `agent.inline_over_http` | A `garuda serve` or dashboard request sent a definition (`agent_file`, `agent_spec`, `definition` or a non-name `agent`). JSON-RPC `-32602` with the code in `error.data.code`; nothing is queued. | Select an agent by name instead. |
| `agent.not_allowed` | The requested agent is not one the server's `--allow-agent` list allows. JSON-RPC `-32602` with the code in `error.data.code`. | Use an allowed agent, or restart the server with `--allow-agent NAME`. |
| `serve.launch_override_refused` | The server was started with `--allow-agent` or `--permission-ceiling`, so a request may not change `workspace`, `workspace_kind`, `docker_host`, `docker_image`, `agents_dir` or `mcp_config`. JSON-RPC `-32602`; nothing is queued. | Drop the field, repeat the configured value, or restart the server with the setting you want. |
| `mode.invalid` | A `garuda serve` request's `params.mode` is not `interactive`, `eval`, `rigorous`, `readonly` or `standard`. JSON-RPC `-32602`. | Send one of those values, or omit `mode` to use the agent's own. |
| `model.invalid` | `params.model`, `params.reasoning_model` or `params.collection_model` is present but not a non-empty string. JSON-RPC `-32602`. | Send a model name, or omit the field. |
| `params.invalid` | A `garuda serve` request's `params` is not an object, `params.no_collection` is not a boolean, a `run`/`submit` launch field has the wrong type (`agents_dir`, `mcp_config` or `docker_host` not a non-empty string or null, `docker_image` not a non-empty string), or the `sessions` method's `limit` is not an integer of at least 1. JSON-RPC `-32602`. | Fix the named parameter. |
| `recipe.not_found` | `garuda recipe run` found no recipe file at that path. | Check the recipe path. |
| `recipe.unreadable` | The recipe file exists but could not be read. | Check the path and the file's permissions. |
| `recipe.invalid` | The recipe has an unknown key, an empty `steps` list, a step without `agent` or `prompt`, an unknown `mode`, a `{{name}}` that is not a declared parameter, or is not valid YAML. Checked before anything runs. | Fix the field the message names. |
| `recipe.agent_not_found` | A recipe step names an agent that does not exist. | Check the names with `garuda agent list`. |
| `recipe.param_missing` | A declared parameter has no value and no `default`. | Pass `--param NAME=VALUE`, or give it a `default`. |
| `recipe.param_unknown` | A `--param` is not declared under `parameters`. | Declare it in the recipe, or drop the flag. |
| `dashboard.read_only` | The dashboard was started with `--read-only`, so it lists a flow's start as unavailable and shows the command to copy instead. | Start `garuda web` without `--read-only` to start flows from the dashboard. |
| `chat.too_many` | The dashboard already has 8 conversations open on external harnesses and refused to open another (HTTP 429). | Close a conversation you no longer need, then start the new one. |

### Creating a flow from a description

`garuda flow new` and `garuda flow skill` print `Error: CODE: message` and exit 2. None of these changed a file.

| Code | Meaning | What to do |
|---|---|---|
| `flow.description_missing` | There is no description, or an empty one. | Give it in quotes, or with `-f FILE`. |
| `flow.description_unreadable` | The file given with `-f` cannot be read as text. | Check the path and that it is a UTF-8 text file. |
| `flow.no_roles` | Your user `garuda.yaml` has no roles, and a flow is made of roles. | Run `garuda init`. |
| `flow.name_taken` | A user, project or packaged flow already has the name given with `--name`. | Pick another name; `garuda flow list` shows the taken ones. |
| `flow.author_unavailable` | None of your roles can write the draft read-only. The message gives the reason for each. | Name a native, Claude Code or Codex role with `--role`, or give the harness a Docker image. |
| `flow.draft_failed` | The role gave no answer, for example at a login or usage limit. | Run `garuda doctor`, or use another `--role`. |
| `flow.draft_invalid` | The draft was still refused after one correction. The lines above the error say why. | Say more about who does what, or use a stronger role. |
| `flow.new_requires_confirmation` | The draft is fine, but there is no terminal to say yes in. | Run it in a terminal, or copy the YAML yourself. |
| `flow.config_changed` | `garuda.yaml` changed while the question was open. | Run the command again. |
| `flow.config_not_written` | The file could not be written. | Check its permissions. |
| `flow.skill_not_installed` | A different copy of the skill is already there, or the folder cannot be written. | Move your copy away, then install again. |

### Flow start and configuration

These refusals come before a flow's first step. The CLI prints `Error: CODE: message` and exits 2.

| Code | Meaning | What to do |
|---|---|---|
| `flow.unknown` | No flow with that name is available here (packaged, user or project `garuda.yaml`). The dashboard reports it when a starter's flow is gone. | Run `garuda flow list` for the names, or define the flow under `flows:` in `garuda.yaml`. |
| `flow.docker_required` | A [trigger](../features/triggers.md#pull-requests-from-forks) started the flow for a pull request from a fork, and something in the flow would run on your computer. The message names it. Nothing started. | Give the flow only read-only roles on a harness with `confinement.image`, or set `forks: false`. |
| `flow.missing_roles` | The flow names roles that your `garuda.yaml` does not define. The message lists them. | Define the missing roles in `garuda.yaml`; `garuda init` proposes them. |
| `flow.limits_invalid` | A step's `limits.deadline_min`, `silence_min` or `tool_silence_min` is not a positive number. Loading `garuda.yaml` normally refuses this first as `config.invalid`. | Fix the named `limits` key in `garuda.yaml`, then run the flow again. |
| `flow.long_run_invalid` | A step's `long_run` has a key that is not a positive number, or `session_hours` longer than `max_hours`. Loading `garuda.yaml` normally refuses this first as `config.invalid`. | Fix the named `long_run` key in `garuda.yaml`, then run the flow again. |
| `flow.long_run_unsupported` | The step sets `long_run` but its role runs on the native harness; the turn loop is for external (ACP) steps only. | Give the step an ACP role, or remove `long_run` from it. |
| `flow.isolation_invalid` | The flow's `isolation` is not `shared` or `worktree`. Loading `garuda.yaml` normally refuses this first as `config.invalid`. | Set `isolation: shared` or `isolation: worktree` on the flow. |
| `flow.isolation_resume` | Internal guard: a resume was asked to change the flow's isolation. A resumed flow keeps the workspace it ran in, and `garuda flow resume` has no `--isolation` flag. | Nothing; resume without changing isolation. If you see it, collect `garuda runtime support --session FLOW` and report it. |
| `flow.delegate_verification_unavailable` | The flow has a delegate step and runs checked (`--check`) or from the dashboard without `approvals.owned_delegate: true` in your user `garuda.yaml`. Nothing starts. | Set `approvals.owned_delegate: true` in your user `~/.agent/garuda.yaml` ([checked flows](../workflows/checked-flows.md#delegate-steps-in-a-checked-flow), [dashboard](../guides/web-dashboard.md#flows)); an editing step also needs `approvals.parallel_edits: true`. Otherwise run the flow from a terminal without `--check`: `garuda flow run NAME`. |
| `flow.copy_confinement_unavailable` | `approvals.confined_copies` is on, the flow has a delegate step with `mode: edit` and runs owned (checked or from the dashboard), but this host cannot lock each session to its own copy: it is not Linux, the kernel offers no Landlock (5.13 or later, `landlock` in `/sys/kernel/security/lsm`), the machine is not x86_64 or aarch64, unprivileged user namespaces are blocked (the message says how the probe failed: `kernel.unprivileged_userns_clone=0`, `user.max_user_namespaces=0`, AppArmor's `kernel.apparmor_restrict_unprivileged_userns=1` on Ubuntu 23.10 and later, or a container that forbids nested namespaces), or a harness's state directory (`~/.claude`, `~/.cache/claude-cli-nodejs`, `~/.codex`) and Garuda's sessions folder or the workspace overlap (one inside the other, for example `HOME` as the workspace). Nothing starts. If a session's launcher itself cannot set up the namespaces or the rule set, that session's harness is never started and it fails with this code. | Run on a Linux host with Landlock and unprivileged user namespaces (on Ubuntu 23.10 or later an AppArmor profile for Garuda's Python, or `sysctl kernel.apparmor_restrict_unprivileged_userns=0`, allows them), keep the sessions folder (`GARUDA_SESSIONS_DIR`) and the workspace apart from every harness state directory, or set `approvals.confined_copies: false` in your user `~/.agent/garuda.yaml` to run the sessions unlocked ([locked copies](../workflows/checked-flows.md#lock-each-copy-to-its-session)). A confined worker that fails with `Authentication required` is a separate case: its login token expired and it cannot refresh inside the lock, so run any `claude` (or `codex`) command first. |
| `flow.delegate_role_unsupported` | With `mode: edit`: the lead or worker runs on the native harness, or is read-only. Otherwise: a delegate step's lead, worker or citer role is not a `claude` role with `permissions: smart`. A read-only role promises Docker confinement, which a delegate step does not give; `auto` and `yolo` may approve requests before Garuda's policy sees them; Codex's read-only mode runs read-only commands in its own sandbox without asking, so the guardrail cannot be shown to hold. Nothing starts. | With `mode: edit`, put the lead and the worker on an external harness, with permissions that may edit. Otherwise give the lead, the worker and the citer `permissions: smart` on `claude`. |
| `flow.parallel_edits_disabled` | The flow has a delegate step with `mode: edit` but `approvals.parallel_edits` is off for this run, so it stopped before any session started. Loading `garuda.yaml` normally refuses this first as `config.parallel_edits_disabled`; the packaged `split-build-review` is not part of your file, so it is refused here. | Set `approvals.parallel_edits: true` in your user `~/.agent/garuda.yaml`. |
| `flow.orchestrate_disabled` | The flow has an `orchestrate` step but `flows.orchestrate` is off for this run (it was turned off after the configuration loaded), so it stopped before the lease or any session. Loading `garuda.yaml` normally refuses this first as `config.orchestrate_disabled`; the packaged `orchestrate` flow is not part of your file, so it is refused here. | Set `flows: {orchestrate: true}` in `~/.agent/settings.yaml`, or use a flow without an `orchestrate` step. |
| `flow.orchestrate_unsupported` | The flow has an `orchestrate` step and runs where the step cannot run yet: as a queued or background run, as a quota recovery continuation, or checked (`--check`) or from the dashboard while `approvals.confined_copies` is on or while the lead or an agent is [read-only on an external harness without a confinement image](configuration.md#read-only-roles-in-an-orchestrate-step). Nothing starts. | Run the flow from a terminal without `--check`: `garuda flow run NAME`. With `approvals.confined_copies` on, you can also set it to `false` in your user `garuda.yaml`. For a read-only role, you can also set `harnesses.<id>.confinement.image` (`readonly_without_docker: copy` does not apply to these runs), or give the role permissions that may edit, or `harness: native`. |
| `flow.orchestrate_role_unsupported` | An agent of an `orchestrate` step has `web: true` on the native loop or on a read-only role (where it has no effect), or its lead or an agent runs on the native loop without a resolved plan. Loading `garuda.yaml` refuses the configured cases first; this catches what only the resolved role shows. Nothing starts. | Remove `web: true` from the native or read-only agent, or name the role's `harness`. A read-only role nothing can enforce stops with `workspace.readonly_unenforced` instead. |
| `flow.orchestrate_session_refused` | A native-loop session of an `orchestrate` step could not start because of its configuration: for example a `required` MCP server that is untrusted, not ready, or not exactly what you trusted in this workspace (an earlier task changed it), or an unusable model setting. An agent's refusal fails its task, with the reason in the task's row; a lead's stops the step. | Read the reason in `garuda flow show FLOW`. For an untrusted server, review it and run `garuda mcp trust` in your workspace. If a lead was refused, `garuda flow resume FLOW` then runs its turn again; a task refused in a finished round stays failed on a resume, so start a new flow to run it again. |
| `flow.orchestrate_unavailable` | Shown only by a flow stopped by an earlier Garuda version (#1235), which had no run loop for the `orchestrate` step yet; this version no longer stops with it. Earlier steps kept their results; nothing ran for the step. | `garuda flow resume FLOW`: this version runs the step. |
| `flow.orchestrate_lead_no_summary` | A warning, not a stop: an `orchestrate` step's lead gave no usable summary on its last turn, even after its one fresh retry, but some tasks' changes had been accepted. Garuda applied that accepted work (all or nothing, and only if your workspace had not changed since the step started) and wrote the step's `summary` itself: the task table (id, agent, status, files changed) and a line saying the lead wrote no summary. `garuda flow run` prints the warning before the summary; the receipt records it as `warning`. | Review the applied changes (`git diff`) against the task table. Make the lead role's instructions or the step's `prompt` clearer, or give the lead a stronger model. |
| `flow.orchestrate_stalled` | An `orchestrate` step ran two rounds in a row in which every task failed, so no change was made, and stopped rather than spend more sessions. Each failed task's reason is in the step's receipt (`garuda flow show FLOW`) and was shown to the lead. Nothing was applied to your workspace. | Fix what the tasks failed on (an agent's runtime, its permissions or approvals, its `paths`, or a missing notes block from an external harness agent), then `garuda flow resume FLOW`: it keeps the earlier rounds, runs the last round's tasks again and counts failed rounds from zero. |
| `flow.orchestrate_sessions_spent` | All attempts of an `orchestrate` step together started 90 sessions (three times the 30 one attempt may count), so the step stopped before the next one. Resuming after a stop keeps the finished work, but every session it starts counts here. Nothing was applied to your workspace. | Start a new flow; a resume stops here again. The finished tasks' patches are in the flow's folder (`flow/orchestrate/<step>-<attempt>/round-<N>/`). |
| `flow.delegate_workspace_unsupported` | A delegate step with `mode: edit`, or an `orchestrate` step, could not copy the workspace: it is not a Git repository, or it has submodules, a sparse checkout, a filter driver such as Git LFS, more than 50,000 files or more than 512 MB. No session started. | Run the flow in a plain Git repository within those limits. |
| `delegate.workers_failed` | The cause of `flow.step_failed` from a delegate step with `mode: edit`: at least one worker gave no notes, changed a file outside its `paths` (`combine.out_of_scope`), changed `.gitignore`, `.gitattributes` or `.gitmodules` (`combine.metadata_path`) or a symlink (`combine.link_entry`), or left a copy Garuda could not read (`combine.worker_unreadable`). Nothing was applied. | `garuda flow resume FLOW` runs only the failed workers again. |
| `combine.stale_base` | The cause of `flow.step_failed` from a delegate step with `mode: edit` or an `orchestrate` step: your workspace (its files, index or `HEAD`) changed while the workers ran, so Garuda applied nothing. | Resume when nothing else edits the workspace; the step runs again from the start. |
| `harness.login_expired` | With `approvals.confined_copies` on, the harness refused its login in a session of a delegate step with `mode: edit`: the login has expired or is logged out, and a session locked to its copy cannot refresh it. It is the cause of `flow.step_failed`, or a worker's reason under `delegate.workers_failed`. If Garuda could not have the login refreshed before the session, the message says why. Nothing was applied. | Run the login command the message names (`claude auth login`, `codex login`), then `garuda flow resume FLOW`: finished workers are kept ([Lock each copy](../workflows/checked-flows.md#lock-each-copy-to-its-session)). |
| `combine.copy_changed` | The cause of `flow.step_failed` from a delegate step with `mode: edit` and `approvals.confined_copies` on: a worker's copy, made read-only (and its digest taken) once its session closed, changed before Garuda captured it or before the combine (something outside the sessions wrote to it: no session can reach another's copy). Nothing was applied. | Find what writes under Garuda's sessions folder, then resume; the step runs again. |
| `combine.base_tampered` | The cause of `flow.step_failed` (or a worker's refusal under `delegate.workers_failed`) from a delegate step with `mode: edit`: Garuda's own copy of your workspace under the flow's folder was changed while the sessions ran (its config, its snapshot, a `refs/replace` ref, alternates or an object). Nothing was applied. | Check what the lead and worker roles may write, then resume; the step runs again. |
| `flow.delegate_combine_recorded` | A second guard on a delegate step with `mode: edit` or an `orchestrate` step: a new attempt was about to start, but the step's records show an earlier attempt that may have written its workers' changes into your workspace, so no session started. With `review` on the step, a new attempt may follow an earlier one only as the next review round: that attempt finished applying and the reviewer asked for changes to exactly it. An interrupted combine normally shows `flow.quarantined` on resume instead; this code appears when Garuda's records disagree, for example a review checkpoint that does not match the step's receipts. | Inspect the workspace (`git status`), then start a new flow. |
| `flow.workspace_uncheckable` | A delegate step could not take the workspace baseline it compares against afterwards (for example an unreadable path), so it starts no session. | Fix the reason the message names (`git status` shows the workspace), then `garuda flow resume FLOW`. |
| `flow.retries_unsupported` | A step sets `retries`, but the flow runs checked (`--check` or a checked dashboard start), as a dashboard run parent or queued run, or under quota recovery. Their evidence assumes a stopped attempt ends the run. | Remove `retries` from the flow, or run it without `--check`. For a checked flow, set `approvals.owned_shapes: true` in your user `garuda.yaml`. |
| `flow.branching_disabled` | The flow uses `on_result`, but `flows.branching` is not `true` in your user-level `settings.yaml`. Refused before any session or step. | Set `flows: {branching: true}` in `~/.agent/settings.yaml`, or remove `on_result` from the flow. |
| `flow.branching_unsupported` | A flow that uses `on_result` was run checked (`--check` or `checks:` in `garuda.yaml`) or from the dashboard while `approvals.owned_shapes` is off, or as a run parent or under quota recovery; or a flow with a check step was run checked or from the dashboard, whatever the setting (its command runs outside any supervised worker). Their evidence and resume assume steps run in list order. | Set `approvals.owned_shapes: true` in your user `~/.agent/garuda.yaml` for an `on_result` flow ([Branching](../workflows/checked-flows.md#branching)), or run it with `garuda flow run NAME` from a terminal without checks. |
| `flow.max_hops_reached` | A step's result would take its `on_result` route once more than its `max_hops` allows. The flow stopped; the hop counts are kept. | Look at why the loop did not converge (`garuda flow show` prints the path). `garuda flow resume` runs the stopped step once more; a `done` route continues only after you raise `max_hops`. In a checked or dashboard flow (`approvals.owned_shapes`) the stop is final: raise `max_hops` and start a new flow. |
| `flow.check_steps_disabled` | The flow has a `check` step, but `flows.check_steps` is not `true` in your user-level `settings.yaml` (it also needs `flows.branching`). Refused before any session or step. | Set `flows: {branching: true, check_steps: true}` in `~/.agent/settings.yaml`, or remove the check step. |
| `flow.check_failed` | A check step's command exited non-zero and the step has no `check.failed` route. Its receipt and findings are recorded. | Read the findings (`garuda flow show`), fix the cause, then `garuda flow resume` runs the check again. Or add `on_result: {check.failed: STEP}` with `max_hops`. |
| `check.passed` | Not an error: the result of a [check step](../workflows/defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail) whose command exited 0. Also `check.failed`, any other exit. Both are names you route on with `on_result`. | Nothing to do; a `check.failed` with no route stops the flow with `flow.check_failed`. |
| `flow.check_timeout` | A check step's command ran past its `timeout_min`; Garuda ended its process group. It never routes. | Raise `timeout_min` (at most 120) or speed up the command, then `garuda flow resume`. |
| `flow.check_unavailable` | A check step's command could not start: a spawn error, a `cwd` that is not a directory in the workspace, or exit 126 or 127 (the shell's "cannot execute" and "not found"). It never routes. | Fix the command or its `cwd` (a test runner that itself exits 127 reads as this too), then `garuda flow resume`. |
| `flow.branch_state_invalid` | A branching flow's record of where it is (`flow_branch`) is missing or names steps its current definition no longer has. | Start a new flow. |
| `flow.check_request_invalid` | The selected checks, or the configuration files they come from, do not fit the bounded check request: at most 16 commands of at most 2048 characters each. | Pass fewer or shorter `--check` commands, or trim `checks:` in `garuda.yaml`. |
| `flow.verification_unavailable` | `--check` was given (or a checked dashboard flow has trusted checks), but flow checks need the Linux supervisor and this host is not Linux. Nothing ran. | Run the checked flow on Linux, or run it without `--check`. |
| `flow.setting_disabled` | The dashboard's Flows page: the flow needs an opt-in setting that is off. The message names the line to add, such as `flows.branching: true`. Nothing started. | Set that line in the user-level file the fix names, then open the flow again. |
| `flow.session_exists` | Internal guard: the new flow's session directory already exists, so Garuda refuses to reuse it. | Run the flow again (a new session ID is used). If it repeats, collect `garuda runtime support` and report it. |
| `flow.session_not_found` | `garuda flow show`, `resume`, `export` or `rollback` found no flow session for that ID, prefix or `latest` in this project. | Use the `flow_session` ID that `garuda flow run` printed, or pass `--workspace` for the project it ran in. |
| `flow.session_unresolved` | The flow reference could not be looked up: usually a prefix that matches more than one session, or a session store Garuda cannot read. Exit 2. | Pass a longer prefix or the full flow ID. If the store is unreadable, check the permissions of `~/.agent/sessions`. |
| `flow.not_a_flow` | The ID names a session that is not a flow, for example one flow step's session. | Pass the parent flow's ID from `garuda flow run` output or `garuda sessions`. |
| `flow.export_unavailable` | `garuda flow export` could not read the flow's trajectory records. Exit 2, nothing written. | Check `garuda flow show FLOW`; if its records are unreadable, collect `garuda runtime support --session FLOW` and report it. |
| `flow.list_unavailable` | `garuda flow show` without an ID could not list this project's flow sessions: the session store or the project's identity could not be read. Exit 2. | Check that `--workspace` names the project directory, then run `garuda doctor`; `garuda sessions` lists every session. |
| `flow.export_failed` | `garuda flow export --out FILE` could not write the file, for example a missing directory, no permission, or a symlink at that path (it is never followed). Exit 2. | Choose a writable path that is not a symlink, or use `--out -` for standard output. |
| `flow.not_resolved` | The dashboard Flows page could not resolve this flow's roles, so it cannot be previewed or started. | Run `garuda config show` and `garuda init` to define the roles, then reload the page. |
| `flow.project_source` | Dashboard notice: this flow comes from the project's `garuda.yaml`, not your own configuration, and may not be trusted. | Review the flow's steps before starting it; trust the file with `garuda config trust` if you accept it. |
| `flow.already_completed` | SDK only: `Flows.resume` was given a flow that already completed (raised as `FlowNotResumable`). `garuda flow resume` on such a flow reports it completed and runs nothing. | Start a new flow with `Flows.start`. |
| `flow.refused` | SDK only: `Flows.start` or `resume` was refused by an error that carries no code of its own (the CLI prints its message after `Error:` and exits 2). | Read the message; `garuda flow run` with the same arguments prints the same refusal. |
| `flow.workspace_lease` | SDK only: the workspace lease could not be read or taken for the flow; the message says why. | Read the message; `garuda flow run` with the same arguments prints the same refusal. |
| `config.not_project_file` | SDK only: `Flows(path)` was given a file that is not the `garuda.yaml` at the root of its project, so Garuda would not read it. | Pass the project directory, or the `garuda.yaml` at the project root. |
| `task.missing` | No task was given: `-t/--task` and `-f/--file` are both missing or blank. Over JSON-RPC, `params.task` is missing or blank (error -32602). | Pass `-t "..."` or `-f FILE`, or send a non-empty `task`. |
| `task.file_unreadable` | The file given with `-f/--file` could not be read. Exit 2, nothing started. | Check the path and its permissions. |

### Flow step stops

A step stop ends the run with `[garuda] flow stopped: ...`, exit 3 (143 after SIGTERM), and a JSON line with the flow ID and `code`. `garuda flow show FLOW` prints the stop code.

| Code | Meaning | What to do |
|---|---|---|
| `flow.step_failed` | The step's session failed. The stop carries the step session's own cause. With `retries` the step runs again first. | Read the cause in `garuda flow show FLOW` or `garuda sessions show STEP`, fix it, then `garuda flow resume FLOW`. |
| `flow.tasks_invalid` | A delegate step's lead gave no usable task list (not strict JSON, more than `max_workers` tasks, a repeated or invalid id, a missing or over-long field, a summary or neither block on its first turn, or both blocks before its last turn), and its one repair session did not fix it. In an `orchestrate` step: the lead's `tasks` block named an unknown agent, repeated an id, gave tasks overlapping `paths` in one round, gave `inputs` that name no earlier finished task, or listed more tasks than the round may run, and its one fresh retry did not fix it. | Make the lead role's instructions or the step's `prompt` clearer, then `garuda flow resume FLOW`. |
| `flow.output_missing` | The step did not end with the `<garuda-artifact type="...">` block a later step needs, and the repair turn did not supply it. In a delegate step: the lead gave no summary on its last turn (or neither block on a middle turn), or the citer gave no usable summary, after its repair session. In an `orchestrate` step: the lead gave neither a `tasks` nor a `summary` block, or gave tasks on its last turn, after its one fresh retry; nothing was applied. (On the last turn, when some task's changes were accepted, Garuda applies them under its own summary instead: `flow.orchestrate_lead_no_summary`.) | Give the role an agent that ends with that block, then `garuda flow resume FLOW`. |
| `flow.artifact_malformed` | The step's answer has an unclosed `<garuda-artifact>` block or a stray closing tag (the message names the line), or a block whose text is not valid Unicode (a lone surrogate). | Ask the role's agent to close each block once, then `garuda flow resume FLOW`. |
| `flow.artifact_too_large` | An artifact the step produced is over the size limit after redaction. | Ask the role for a shorter artifact, then `garuda flow resume FLOW`. |
| `flow.step_deadline` | The step ran past `limits.deadline_min` (or `long_run.max_hours`); Garuda cancelled the turn and stopped the agent. | Raise the limit in `garuda.yaml` if the work needs it, then `garuda flow resume FLOW`. |
| `flow.step_silent` | The step's harness sent nothing for `limits.silence_min` (`tool_silence_min` while a tool ran), so Garuda stopped it. | Raise the limit if needed, then `garuda flow resume FLOW`. |
| `flow.step_no_progress` | A `long_run` step paused after `no_progress_turns` turns with no change Garuda could measure. | Read the step's progress file, adjust the task or `long_run`, then `garuda flow resume FLOW`. |
| `flow.step_cut_off` | With `flows.protections: true`, a step's turn was cut off at the harness's token or request limit and was still cut off after its one continuation (or its session was no longer live). It is retried by the step's `retries`. | Make the task smaller or raise the model's output limit, then `garuda flow resume FLOW`. |
| `flow.step_repeated_failure` | With `flows.protections`, the same tool call failed the same way five times in one turn, again after one fresh harness session. | Read the call in `garuda flow show`, fix its cause or change the task, then `garuda flow resume FLOW`. |
| `flow.step_max_turns` | A `long_run` step used `long_run.max_turns`. | Raise `max_turns` if the work needs it, then `garuda flow resume FLOW`. |
| `flow.step_refused` | The model refused the step's task; Garuda never continues a refusal by itself. | Change the task or role, then `garuda flow resume FLOW`. |
| `flow.quota_wait` | A Claude step hit its usage limit; the flow paused with the reset time (`garuda flow show` prints it). It continues by itself only while quota recovery waits for it (a flow without checks started after `garuda recovery enable`) or its checked `garuda flow run` process is still waiting for the reset; the dashboard says which. Also refuses a resume while another process is waiting for that reset. | Run `garuda flow resume FLOW` after the reset, or stop the waiting process to resume now. |
| `flow.infra_wait` | A step of a flow with `infra_wait: true` failed on a network, provider or harness-crash error (a harness exit mid-turn, an overload, a 5xx, a dropped connection). The `garuda flow run` or `garuda flow resume` process that stopped waits its backoff and runs the step again; a message with `wait budget is used` means the 1 h cap was reached. Also refuses a resume while that process is still waiting. | Nothing while the process waits (or stop it to resume now). After the cap, or if the process stopped, check your network and the provider's status, then run `garuda flow resume FLOW`. |
| `flow.interrupted` | A checked step was stopped by SIGTERM or Ctrl-C after its worker tree was proved closed, or a crashed attempt was proved closed. In a flow without `--check`, a step stopped by SIGTERM or Ctrl-C whose processes the lineage scan proved gone. The dashboard shows the flow **interrupted** (its `pause` is `{"kind": "interrupted"}`), not failed. | `garuda flow resume FLOW` runs the step again (under the original checks for a checked flow). |
| `flow.step_backstop` | A checked or dashboard step's worker was killed by the supervisor's backstop: one hour without `limits.deadline_min`, or 10 minutes past the deadline. The kill cannot prove cleanup, so the flow is quarantined; the CLI prints it after `flow.cleanup_unproved`. | Set `limits.deadline_min` for a step that runs that long. The flow is never resumed: inspect the workspace with `git status` and start a new flow. |
| `flow.no_edits_changed` | A step with `write_policy: no-edits` changed the workspace (for a delegate or `orchestrate` step: the workspace changed while its sessions ran, and the step's changes were not applied). The stop names the changed paths (the receipt records them); nothing was reverted. | Inspect them (`git status`), remove or restore each path yourself, and give the role an agent that does not edit. An unchecked flow: then `garuda flow resume FLOW`, which refuses (naming the paths) while they are still there. A checked or dashboard flow cannot resume: start a new flow. |
| `flow.parallel_changed` | A member of a parallel review group changed the workspace or its snapshot (an owned group, with `approvals.owned_shapes`, has no snapshot: the workspace). | Inspect and undo the changes (`git status`), and make the group's roles read-only. An unchecked flow can then `garuda flow resume FLOW`; a checked or dashboard flow (where an owned group runs) cannot. |
| `flow.requirements_unmet` | A parallel group with `requirements_gate: true` ended with a plan requirement its reviewers' combined ledgers mark unmet. The message names each one and every reviewer's status; `garuda flow show FLOW` prints the table. | Fix the workspace so the requirement is met, then `garuda flow resume FLOW`: the group reviews it again. To let the flow continue past unmet requirements, remove `requirements_gate`. |
| `flow.parallel_reviewer_not_readonly` | An external role in a parallel group is not `permissions: readonly`; parallel reviewers must run confined. | Set `permissions: readonly` on that role in `garuda.yaml`, then `garuda flow resume FLOW`. |
| `flow.parallel_verification_unavailable` | A checked or dashboard-started flow reached a parallel group while `approvals.owned_shapes` is off (or the run is a run parent, a queued run or a quota recovery, which never run one). | Set `approvals.owned_shapes: true` in your user `garuda.yaml` ([Parallel groups](../workflows/checked-flows.md#parallel-groups)), or run the flow from a terminal without `--check`: `garuda flow run NAME`. |
| `flow.snapshot_unavailable` | Garuda could not take the detached Git snapshot a parallel group reviews; the message says why (for example not a Git repository with a commit). | Run the flow in a Git repository with at least one commit, then `garuda flow resume FLOW`. |
| `flow.input_missing` | Two cases: no earlier step produced an input this step declares, or the stored artifact file of an earlier step is gone from the flow's directory. | Do not edit Garuda's session files. Start a new flow; if it repeats, collect `garuda runtime support --session FLOW` and report it. |
| `flow.input_stale` | A `review` or `findings` artifact from an earlier step was produced against a different version of the workspace than the one now there, usually because files changed between steps. | Do not edit the workspace while a flow runs. Start a new flow. |
| `flow.input_forged` | Integrity guard: a stored artifact's bytes no longer match the digest its step recorded. | Do not edit Garuda's session files; collect `garuda runtime support --session FLOW` and report it. |
| `flow.input_escapes` | Integrity guard: an artifact reference points outside the flow's directory. | Do not edit Garuda's session files; collect `garuda runtime support --session FLOW` and report it. |
| `flow.input_not_regular` | Integrity guard: a stored artifact is a symlink, directory or other non-regular file, or could not be opened without following links. | Do not edit Garuda's session files; collect `garuda runtime support --session FLOW` and report it. |
| `flow.input_version` | A stored artifact has an artifact version this Garuda does not read, for example from a different Garuda version. | Start a new flow. |
| `flow.artifact_type` | Internal guard: a step tried to store an output whose type is not an artifact type. Config loading refuses unknown output types first. | Collect `garuda runtime support --session FLOW` and report it. |
| `flow.source_folder_untrusted` | A configuration file the flow was admitted with (`garuda.yaml`, `settings.yaml`, an agent definition) is below a folder other users can write to or own; the message names the file and the folder. A refusal at a step settles that attempt `stopped`. Garuda's own installed package folder and those above it are exempt; folders inside the package are not. | Run `chmod go-w FOLDER` (or move the configuration to a private folder), then `garuda flow resume FLOW`. |
| `workspace.readonly_unenforced` | A read-only external role needs a proved Docker confinement and none is configured or available. A statically resolved step stops the flow before any step runs. | Set `harnesses.<id>.confinement.image` in `garuda.yaml` and make sure Docker runs. A checked flow then resumes with `garuda flow resume FLOW`. |

### Parallel editing: combining the workers' changes

A delegate step with `mode: edit` ([parallel editing](../workflows/defining-flows.md#parallel-editing))
gives each worker its own copy of the workspace, then combines their changes
into your workspace, all or nothing. These codes are the cause recorded under
`flow.step_failed` or `delegate.workers_failed`; with any of them, nothing was
applied. `combine.stale_base`, `combine.copy_changed`, `combine.base_tampered`
and the worker codes `combine.out_of_scope`, `combine.metadata_path`,
`combine.link_entry` and `combine.worker_unreadable` are explained under
[Flow start and configuration](#flow-start-and-configuration).

| Code | Meaning | What to do |
|---|---|---|
| `combine.paths_invalid` | A task in the lead's task list has `paths` Garuda cannot use as a scope: an absolute path, a `..`, something inside `.git`, or more than 16 entries. The message names the task and the reason. The lead gets one repair session; a list still unusable stops the step with `flow.tasks_invalid`. | Run the flow again with a task that says which files or folders each piece of work owns. |
| `combine.scopes_overlap` | Two tasks in the lead's task list share a path, or one task's path is inside another's, so their changes could not be kept apart. Handled like `combine.paths_invalid`. | Ask in the task for pieces of work that each own separate files or folders. |
| `combine.base_unsupported` | The workspace could not be captured as the base the workers start from; the message carries the reason. | Fix what the message names (`git status` shows the workspace), then resume. |
| `combine.base_changed` | The workspace's index or `HEAD` changed while Garuda captured it. | Resume when nothing else edits the workspace. |
| `combine.worker_setup_failed` | Garuda could not create a worker's copy of the workspace, for example because the disk is full. | Fix the reason in the message, then resume. |
| `combine.foreign_result` | Integrity guard: a worker's result, or the proved combination, was captured against another base than this step's. | Resume the flow; if it repeats, collect `garuda runtime support --session FLOW` and report it. |
| `combine.conflict` | One task's changes do not combine with the tasks before it, or its patch changed other paths than the task owns. The message names the task. | `garuda flow resume FLOW`; if it repeats, split the work so tasks do not touch the same lines. |
| `combine.apply_failed` | The combined patch did not apply to your workspace. | Check that nothing else changed the workspace, then resume. |
| `combine.destination_unreadable` | Applying the combined patch failed and Garuda confirmed the workspace still equals its base. | Fix the reason in the message (permissions, disk space), then resume. |
| `copy.too_large` | A worker's copy is over the size Garuda captures: too many files, one file too large, or too many bytes in total. The message says which. | Keep build output and downloads out of the workers' copies (for example with `.gitignore`), then resume. |
| `delegate.capacity_unavailable` | A delegate worker never got a free slot of its harness before the wait for capacity ended ("no harness capacity became free"). Its round counts it as failed. | Wait for other runs of that harness to finish, or raise `harnesses.<id>.max_parallel`; then resume. |

### Reviews

| Code | Meaning | What to do |
|---|---|---|
| `flow.review_invalid` | The reviewer's review block did not parse (it must be `verdict:` and `findings:` lines). | A checked flow: `garuda flow resume FLOW` runs the reviewer again on the same candidate. Otherwise start a new flow. |
| `flow.review_changes_requested` | The reviewer still asked for changes after `review.max_rounds`. | Not resumable. Read the findings in `garuda flow show FLOW`, then start a new flow or raise `review.max_rounds`. |
| `flow.review_not_independent` | The reviewer would run as the same harness and model as the reviewed role (for a delegate step with `mode: edit`, its lead or its worker; for an `orchestrate` step, its lead or any agent), one of its fallbacks, or a role it may consult. | Give the reviewer a different model, or remove it from the reviewed role's `consult:` list. |
| `flow.review_candidate_unknown` | The reviewed step's workspace version cannot tell candidates apart, usually because the workspace is not a Git work tree. | Run the flow in a Git repository, or set `independent: false` on the review. |
| `flow.review_unresolved` | On resume, a reviewed step had finished but its reviewer never approved it. | Start a new flow. |
| `flow.review_stale_candidate` | The workspace changed after the reviewed step finished, or while the reviewer ran, so the review does not describe the current candidate. Never counted as an approval. | Do not edit the workspace during a review. Start a new flow. |
| `flow.review_packet` | Internal guard: the reviewer was about to run with no receipt of the step it reviews. | Collect `garuda runtime support --session FLOW` and report it. |
| `flow.recovery_checkpoint_invalid` | Internal guard: the saved review continuation (round, pending step, history) that a resume or quota recovery continues from is malformed. | Do not edit Garuda's session files; start a new flow and report it with `garuda runtime support --session FLOW`. |

### Sign-off steps

A [sign-off step](../workflows/defining-flows.md#sign-off-steps) runs no agent: it stops the flow until a person approves or rejects the artifact of the step before it with `garuda flow signoff FLOW`. The answer takes effect at the next `garuda flow resume FLOW`. Sign-off steps are off unless `approvals.signoff_steps: true` is set in your user `garuda.yaml`. A sign-off is never a review approval.

| Code | Meaning | What to do |
|---|---|---|
| `flow.signoff_wait` | The flow reached a sign-off step and waits for a person to answer on the named artifact (its sha256 is in the message). Nothing failed; a checked flow resumes from it too. `garuda flow show FLOW` lists the pending sign-off and when it expires. | Read the artifact with `garuda flow signoff FLOW`, answer with `--approve` or `--reject --note "why"`, then `garuda flow resume FLOW`. Resuming before you answer stops at the same wait again. |
| `flow.signoff_rejected` | The artifact was rejected and the flow will not continue: the rejection had no note, the producing step already ran again for that note and returned the same output, or the step's `max_rounds` rejection rounds are used up. Resuming stops here again. | Start a new flow with `garuda flow run NAME`. To allow more rounds of changes, raise the step's `max_rounds` (0 to 10), and reject with a `--note` saying what to change. |
| `flow.signoff_expired` | Nobody answered before the step's `timeout_min` ran out. An expired wait is never treated as an approval, and resuming stops here again. | Start a new flow and answer within the limit, or raise or remove the step's `timeout_min`. |
| `flow.signoff_disabled` | The flow has a sign-off step but `approvals.signoff_steps` is off for this run, so it stopped before any step ran (on a start or a resume). Loading `garuda.yaml` normally refuses this first as `config.signoff_disabled`. | Set `approvals.signoff_steps: true` in your user `~/.agent/garuda.yaml`, or use a flow without a `signoff` step. |
| `flow.signoff_unsupported` | The flow has a sign-off step and was started from the dashboard, which cannot pause for a sign-off yet. Nothing started. | Run the flow from a terminal: `garuda flow run NAME`. |
| `flow.signoff_unreadable` | The flow's sign-off records (the `signoffs/` folder in its flow directory) could not be read: a record is malformed, is not a regular file, or names another step or artifact. Nothing was approved. | Do not edit Garuda's session files. Start a new flow; if it repeats, collect `garuda runtime support --session FLOW` and report it. |
| `signoff.not_pending` | `garuda flow signoff` was used on a flow that is not stopped at a sign-off step, or whose sign-off was already answered. Exit 2. | Check `garuda flow show FLOW`. If the sign-off is answered, run `garuda flow resume FLOW`. |
| `signoff.already_decided` | Someone already answered for this artifact; an answer is written once and never replaced. Exit 2. | Run `garuda flow resume FLOW` to act on the recorded answer; `garuda flow show FLOW` shows who answered and when. |
| `signoff.stale` | `--digest` does not match the artifact now waiting, usually because the producing step ran again after a rejection. Nothing was recorded. Exit 2. | Run `garuda flow signoff FLOW` to read the current artifact, then answer with its digest. |
| `signoff.expired` | The wait passed the step's `timeout_min` before you answered, so the answer was not recorded. Exit 2. | Resuming stops the flow with `flow.signoff_expired`; start a new flow. |
| `signoff.note_invalid` | The note is empty, longer than 4000 characters, contains control characters other than newlines and tabs, or was given without `--reject`. Exit 2. | Pass `--note` only with `--reject`, as plain text of 1 to 4000 characters. |
| `signoff.invalid` | `garuda flow signoff` could not read the sign-off records or the artifact to show, for example a malformed or non-regular record file. Exit 2. | Do not edit Garuda's session files; collect `garuda runtime support --session FLOW` and report it. |

### Flow resume and recovery

`garuda flow resume FLOW` never replays a step that has a receipt. A flow run without `--check` resumes after any settled stop, including a `flow.interrupted` stop recorded when Ctrl-C or SIGTERM interrupted a step whose processes were proved gone, and runs the first step that has no finished receipt, with the current `garuda.yaml`. It refuses a flow whose own process still runs (`flow.resume_in_progress`, nothing is written), a step that was launched and never settled or was interrupted without that proof (`flow.quarantined`) and a reviewed step without an approval (`flow.review_unresolved`). A checked flow resumes only from these stops before its checks began: `flow.step_failed`, `flow.output_missing`, `flow.artifact_malformed`, `flow.artifact_too_large`, `flow.review_invalid`, `flow.interrupted`, `flow.step_deadline`, `flow.step_silent`, `flow.step_no_progress`, `flow.step_max_turns`, `flow.step_refused`, `flow.step_cut_off`, `flow.step_repeated_failure`, `flow.quota_wait`, `flow.infra_wait`, `workspace.readonly_unenforced`, `flow.source_folder_untrusted`, and a role refusal such as `role.start_failed`. It also continues a crashed attempt it can prove closed, and runs an interrupted check phase again. Every other checked stop refuses with `flow.stop_not_resumable`. Quarantined flows (`flow.cleanup_unproved`, `flow.evidence_incomplete`, `flow.evidence_unavailable`, `flow.step_backstop`) are never resumed. A dashboard-started flow resumes only from the dashboard.

| Code | Meaning | What to do |
|---|---|---|
| `flow.resume_in_progress` | `garuda flow resume` found the flow still running: its own process (named by pid) holds its workspace lease. Nothing was written and the running step was not quarantined. | Wait for that process to finish, or stop it, then resume again. |
| `flow.stop_not_resumable` | The checked flow stopped before its checks with a code a resume does not continue; the message names it. | Start a new flow. |
| `flow.recovery_required` | The flow is still recorded `running` (or `quarantined` in its check phase); its process may have been killed. | `garuda runtime recover --session FLOW`, then `garuda flow resume FLOW`. |
| `flow.interrupted_unsettled` | A step was launched and never settled, and Garuda cannot prove its processes are gone; the message says what is uncertain. | Stop the named survivor or remove the named container and resume again; otherwise start a new flow. |
| `flow.quarantined` | A step was launched but never settled (an unchecked flow's process died mid-step), an unchecked step was interrupted by SIGTERM or Ctrl-C and its processes could not be proved gone (the message names what is uncertain, such as a process still running, an inconclusive scan or a Docker step), or Garuda could not prove a step's cleanup or evidence. Such a flow is never resumed. | Make sure nothing from the flow still runs, inspect the workspace with `git status`, and start a new flow. |
| `flow.cleanup_unproved` | Garuda could not prove that owned flow work (a step worker, container or check) stopped, so the flow is quarantined. In a flow without `--check` it also means a step's harness refused to start (the message names the code, such as `role.start_failed`) and its process could not be proved gone. | Inspect the workspace and start a new flow. Older flows quarantined this way cannot be resumed. |
| `flow.evidence_incomplete` | Integrity guard: a checked flow's step receipts do not cover every launched attempt, or a settled receipt changed. The flow and its workspace lease are quarantined. | Do not edit Garuda's session files; inspect the workspace with `git status`, start new work with `--isolation worktree`, and report `garuda runtime support --session FLOW`. |
| `flow.evidence_unavailable` | A checked or dashboard flow could not publish a step attempt's evidence, or finalize the flow's evidence. The flow and its workspace lease are quarantined. | Inspect the workspace with `git status`, start new work with `--isolation worktree`, and report `garuda runtime support --session FLOW`. |
| `flow.owner_lost` | Recorded by `garuda runtime recover` (or by `flow resume`, which does the same): the flow's process died, and its leases and slots were released. Its step sessions read `flow.owner_lost` too. | `garuda flow resume FLOW`. A checked flow reruns the crashed step; an unchecked flow that died mid-step refuses with `flow.quarantined`. |
| `flow.owner_host_unproved` | The step that never settled ran on another host or PID namespace, or no record says where, so "absent here" proves nothing. | Resume from the host whose flow or dashboard ran it, or start a new flow. |
| `flow.check_phase_interrupted` | Recorded by `garuda runtime recover`: the flow's process stopped during its check phase, and recovery proved it and every check process gone. | `garuda flow resume FLOW` runs the checks again (a dashboard flow: its Resume button). |
| `flow.operation_managed` | `garuda flow resume` was used on a flow the dashboard started; only the dashboard's owned gateway resumes it. | Press **Resume** on the flow's page in the dashboard, or POST `/api/scenarios/resume` to the write-mode dashboard. |
| `flow.workspace_changed` | The flow's workspace or worktree is gone, was replaced, or no longer has the identity the flow recorded. A step refused this way after it was launched gets a stopped receipt with this code. For a dashboard-started delegate step with `mode: edit`, Garuda checks this last before combining the coders' work: the step stops with nothing written (its receipt's `combine.status: refused`). | The flow cannot continue there; start a new flow. A checked flow resumes (as a new attempt) only if the original directory is put back. |
| `flow.check_authority_changed` | The configuration files that a checked flow's checks came from changed between admission and the first step. | Do not edit `garuda.yaml` while a checked flow starts; start a new flow. |
| `flow.harness_admission_failed` | With `harnesses.managed_versions` on, a new flow could not record or hold its pinned harness copies, so it stopped before its first step. | Fix the reported problem (for example a harness store under `~/.agent/harnesses/` that cannot be written) and run the flow again. |
| `flow.recovery_changed` | Quota recovery found its records, or the account, CLI version, configuration or workspace it admitted, changed or unreadable, so it stopped instead of guessing. | Read the reason with `garuda recovery status` or `garuda flow show FLOW`; `garuda recovery cancel FLOW`, then resume by hand or start a new flow. |
| `flow.recovery_claim_invalid` | A quota recovery continuation claim is missing or changed, or recovery tried to continue a checked flow. | For a checked flow run `garuda flow resume FLOW` yourself; otherwise check `garuda recovery status`. |

### Dashboard-started flows

These come from the dashboard's owned flow gateway (start, preview or Resume button, or `POST /api/scenarios/resume`).

| Code | Meaning | What to do |
|---|---|---|
| `flow.isolation_unsupported` | The flow sets `isolation: worktree`; dashboard flow starts and resumes run only in the shared checkout. | Run it from a terminal with `garuda flow run NAME`. |
| `flow.ownership_unavailable` | Dashboard-owned flows need the Linux descendant supervisor, and this host is not Linux. | Run the dashboard on Linux, or run the flow with `garuda flow run`. |
| `flow.authority_changed` | The configuration the flow admitted (`garuda.yaml`, agent definitions) changed before the first step or while a step ran. A step refused this way gets a stopped receipt with this code. | Put the original configuration back and resume a checked flow (it runs the step as a new attempt; while the change stands the resume refuses), or start a new run. |
| `flow.authority_invalid` | Internal guard: the prepared start exceeds or disagrees with the authority the dashboard admitted. | Reload the Flows page and start again; if it repeats, report it with `garuda runtime support`. |
| `flow.permission_ceiling_invalid` | Internal guard: the dashboard's permission ceiling is not one of `readonly`, `smart`, `auto` or `yolo`. | Restart the dashboard with a supported permission ceiling. |
| `flow.prepared_invalid` | Internal guard: the admitted starter plan, flow context or operation binding disagree. | Reload the page and start again; if it repeats, report it with `garuda runtime support`. |
| `flow.background_invalid` | Internal guard: a queued background flow's admission disagrees with its record, or a background start arrived without its queue owner. | Start the flow again; if it repeats, report it with `garuda runtime support`. |
| `flow.role_unprepared` | Internal guard: a step's role is missing from the authority the dashboard admitted. | Start a new run from the Flows page; report it if it repeats. |
| `flow.resume_invalid` | The resume request was malformed: it needs exactly `operation_id` and `session_id`, both canonical UUIDv4, and a new operation ID. HTTP 400. | Reload the page and resume again. |
| `flow.resume_unknown` | This dashboard's session store has no such flow. HTTP 404. | Open the flow from **Activity** in the dashboard that started it. |
| `flow.resume_not_owned` | The flow was not started by a dashboard, so the dashboard cannot resume it. | Resume it from a terminal: `garuda flow resume FLOW`. |
| `flow.resume_role_run` | A dashboard started this session as a role run (Run a task as a chosen role or Ask role, foreground or queued in the background); a role run is not resumable from the dashboard. HTTP 409. | Start it again from Starters. |
| `flow.resume_record_mismatch` | The flow's start record is missing, malformed or does not match the flow, so its admitted authority cannot be proved. | Start a new run of the flow. |
| `flow.resume_start_unsettled` | The flow's start operation has not settled yet. | Wait until the start operation is terminal, then resume. |
| `flow.resume_owner_unknown` | An unfinished start or resume of this flow belongs to a dashboard process that can be proved neither alive nor dead; the message names its pid. | Make sure that process and its group have exited, then resume again. |
| `flow.resume_in_progress` | This dashboard is still running the flow, or another resume of it has not finished. | Follow that operation; resume again once it has stopped. |
| `flow.resume_definition_changed` | The flow's definition, roles, checks or effective configuration changed since it started, so the plan is not the one admitted. | Start a new run (the Flows page previews the current plan). |
| `flow.resume_authority_changed` | The dashboard's permission ceiling or a role's admitted authority changed since the flow started. | Restart the dashboard with the ceiling it started under, or start a new run. |
| `flow.resume_completed` | The flow already completed; there is nothing to resume. | Run it again from the Flows page if you need another run. |
| `flow.resume_quota_wait` | The flow is paused on a usage limit whose reset (plus Garuda's margin) has not passed yet. | Resume it after the reset time shown. |
| `workspace.busy` | Reason on a dashboard flow operation that was refused before launch: another session holds the workspace lease. A background run's worker records it the same way: the operation and its session read `refused`, and the session's error carries the lease's message. | Wait for that session to finish, then start again. When the message says the holder's owner is dead, run the `garuda runtime recover --session S` it names first. |
| `flow.stopped` | Reason on a dashboard flow operation that stopped before its flow session existed, when the stop's own code could not be recorded. | Read the server log for the stop, fix it, and start again. |
| `flow.failed` | Reason on a dashboard flow operation that failed with an unexpected error before its flow session existed. For a background run it is also the session's error code, with the error's type and message on one redacted line. | Read the dashboard's log (for a background run, the session's `worker.log`) for the error; start again, and report it if it repeats. |

### Checks and verification

| Code | Meaning | What to do |
|---|---|---|
| `verification.no_trusted_check` | No check you stand behind ran, so verification is `unavailable`. The dashboard's starter previews report it too. | Add a check to `garuda.yaml`, or pass `--check COMMAND`. |
| `verification.docker_unavailable` | A `mode: docker` check could not start: no `docker` executable, or the Docker daemon did not answer. `garuda run`, `garuda flow run` (with or without `--check`) and `garuda flow resume` ask before anything starts and refuse (exit 2, no agent or step launched, no quota spent); a check that finds Docker gone when it runs is `refused` and never ran, so verification cannot be `passed`. | Install or start Docker (`docker info` must work for your user), then start (or resume) again, or run the checks again. |
| `verification.docker_image_missing` | A `mode: docker` check's image (`checks[].image`, default `python:3.12-slim`) is not present locally; Garuda never pulls it. A run or flow with that check refuses at start (as for `verification.docker_unavailable`); at check time the check is `refused`, or `failed` if the image vanished as it started. | `docker pull IMAGE` (or build it), then start (or resume) again, or run the checks again. |
| `verification.workspace_unsupported` | A `garuda run --workspace-kind container` run has acceptance checks (`--check` or garuda.yaml `checks`). Checks run on the host workspace, which is not the attached container's tree, so the run refuses before starting. | Drop the checks for that run, and verify with `task_complete` verification commands, which run inside the container. |
| `verification.unsupported_supervisor` | Flow checks need the Linux supervisor; on this host verification is `unavailable` and no check runs. | Run the checked flow on Linux. |
| `verification.candidate_changed` | The workspace changed while the checks ran, so the verdict is `invalidated`. | Do not edit the workspace during checks; start a new checked flow. |
| `verification.check_changed_tree` | A check changed the files it was checking (for example a cache or build output), so its result is void and verification `invalidated`. | Make the check write outside the workspace (for pytest, `-p no:cacheprovider`), then run it again. |
| `verification.test_infra_changed` | The session changed test setup the check depends on (for example `conftest.py`, `pyproject.toml`, `package.json`), so the check counts as `unverified`. | Review those changes yourself; verify with a check that does not depend on them. |
| `verification.authority_changed` | The check permission ceiling or the configuration the checks came from changed during the check phase, so verification is `invalidated`. | Leave `garuda.yaml` and the ceiling unchanged while checks run; start a new checked flow. |
| `verification.cancelled` | The check phase was cancelled (Ctrl-C, SIGTERM) after proved cleanup; verification is `unavailable`. | For a checked flow, `garuda flow resume FLOW` runs the checks again. |
| `verification.phase_timeout` | All of a checked flow's checks together ran past `check_limits.phase_timeout_sec` (default 3600); verification is `unavailable`. | Raise `check_limits.phase_timeout_sec` in your user `garuda.yaml` and start a new checked flow. |
| `flow.verification_not_requested` | Internal guard: a checked flow reached its check phase with no check selected. | Collect `garuda runtime support --session FLOW` and report it. |
| `flow.verification_interrupted` | The check phase stopped before it finished and cannot be run again from here, for example because the process that ran it is still alive. No check is replayed. | Stop the process still running the flow; run `garuda runtime recover --session FLOW` and `garuda flow resume FLOW`. Otherwise start a new flow. |
| `flow.verification_uncertain` | A check of the interrupted phase may have launched without a terminal receipt, so its outcome cannot be known. Never replayed. | Inspect the workspace and start a new checked flow. |
| `flow.verification_publication_incomplete` | The checks finished, but their result was never published to the flow. Never replayed. | Collect `garuda runtime support --session FLOW` and report it; start a new checked flow for a verdict. |
| `flow.verification_reconciliation_required` | Garuda could not prove the original check request, the stopped workspace and evidence, or a consistent check phase. | Inspect the workspace and start a new flow. |

### Worktrees, checkpoints and integration

| Code | Meaning | What to do |
|---|---|---|
| `worktree.invalid_mode` | The isolation value is not `shared`, `worktree` or `auto`. The CLI's own choices normally refuse this first. | Use `--isolation shared`, `worktree` or `auto` (flows: `shared` or `worktree`). |
| `worktree.no_commit` | Worktree isolation needs a Git repository with at least one commit. | Make a first commit, or run with `--isolation shared`. |
| `worktree.branch_taken` | The `garuda/<session>` branch for the new worktree already exists. | Delete or rename that branch, or run again (a new session ID is used). |
| `worktree.add_failed` | `git worktree add` failed; the message is Git's error. The branch it created is removed again. | Fix what Git reports (disk space, permissions, a locked worktree), then run again. |
| `worktree.unsupported_kind` | `--isolation worktree` or `auto` was combined with a non-local workspace (Docker, remote). | Use a local workspace, or drop `--isolation`. |
| `worktree.resume` | `--isolation` was given with `--resume`; a resumed session keeps the workspace it ran in. | Drop `--isolation`. |
| `worktree.missing` | The session being resumed ran in a worktree that no longer exists. | Start a new session; the old worktree's work cannot be resumed. |
| `worktree.unmerged` | `garuda sessions remove-worktree` refused: the worktree holds work that was never published with `sessions merge`. | Merge it with `garuda sessions merge S --check CMD`, or remove it with `--force`. |
| `worktree.unpublished` | `garuda doctor` lists a session worktree under `~/.agent/worktrees` that holds work no merge published: its contents differ from both the commit it started from and its published integration commit. A merged or untouched worktree is not listed. | Merge it (`garuda sessions merge S --check CMD`), or remove it with `garuda sessions remove-worktree S` (`--force` if unpublished). |
| `flow.rollback_shared` | `garuda flow rollback` works only on a flow that ran in its own worktree; this one ran in your checkout. | Nothing to roll back; use Git in your checkout instead. |
| `flow.running` | `garuda flow rollback` refused: the flow is still running, or a step or check holds its worktree lease. | Stop the flow first; if its process was killed, `garuda runtime recover --session FLOW`. |
| `flow.checkpoint_unknown` | The flow has no checkpoint with that number. | Pick a number from `garuda flow show FLOW`. |
| `flow.checkpoint_pruned` | That checkpoint was pruned (a flow keeps at most 64). | Pick a checkpoint that `garuda flow show FLOW` lists without `pruned`. |
| `flow.checkpoint_changed` | The checkpoint's ref `refs/garuda/<flow>/<n>` no longer points at the commit Garuda recorded. | Pick another checkpoint; do not move Garuda's checkpoint refs. |
| `flow.rollback_incomplete` | After the restore, the worktree did not match the checkpoint, for example because something wrote to it meanwhile. The state before the rollback was checkpointed first. | Make sure nothing writes to the worktree, then roll back again; `garuda flow show FLOW` lists the "before rollback" checkpoint. |
| `checkpoint.git_failed` | A Git command for a checkpoint or rollback failed; the message is Git's error. During a step the checkpoint is recorded as failed and the flow goes on; `flow rollback` exits 2. | Fix what Git reports (disk space, repository health), then roll back again. |
| `integration.not_a_worktree` | `garuda sessions merge` was used on a session that did not run in a worktree. | Nothing to merge: its changes are already in your checkout. |
| `integration.no_destination` | No branch to merge into: `HEAD` is detached, the `--into` name is not a branch name, or that branch does not exist. | Pass `--into BRANCH` with an existing branch. |
| `integration.conflicts` | The session's work conflicts with the destination branch (the message lists files), or an editing worker's patch does not apply cleanly. Nothing was checked or published. | Resolve the conflict in the worktree or the destination branch, then merge again. |
| `integration.preview_failed` | Git's `merge-tree` preview of the merge failed; the message is Git's error. | Check the repository with Git (Git 2.38 or later has `merge-tree --write-tree`), then merge again. |
| `integration.check_failed` | A merge or editing-worker integration check failed in its Docker container (no network, read-only, non-root). `garuda sessions merge` prints its exit code and its redacted, bounded output tail; an editing worker's result, event and receipt carry them as `check`. The command is shown redacted too. | Fix the code, or build an image with your test tools and pass `--image`. If the tree looks empty in the container, make sure Docker can mount your Garuda home (`<home>/worktrees/.checks`). |
| `integration.check_dir_unavailable` | The directory a merge or editing-worker check tree is written to, `<home>/worktrees/.checks`, could not be created privately (for example it is a symlink or not writable). Nothing was checked or published. | Fix or remove that path, then merge or integrate again. |
| `integration.no_confined_checker` | Docker is not available, so merge checks cannot run; a host check is never used instead. | Start Docker (`docker info`), then merge again. |
| `integration.no_trusted_check` | `garuda sessions merge` was run without `--check`, or editing-worker integration (SDK) has no checks or image configured. A merge never publishes unchecked work. | Pass at least one `--check COMMAND` to `sessions merge` (configure `checks` and `image` for editing workers). |
| `integration.check_changed_tree` | A merge or integration check changed the tree it was checking. | Make the check write outside the source tree, then merge again. |
| `integration.destination_moved` | The destination branch moved while the merge checks ran. Nothing was published. | Merge again against the new branch tip. |
| `integration.already_merged` | `sessions merge` of a session that was already merged: its integration commit is published as `refs/garuda/integration/<session>` and its worktree has not changed since. Nothing is checked or published again. | Apply the published commit with the `git merge --ff-only` command the message prints, or remove the worktree with `garuda sessions remove-worktree SESSION`. |
| `integration.ref_moved` | `refs/garuda/integration/<session>` could not be created because it already exists: the session was already merged and its worktree changed since (the message says so), or another merge published it meanwhile. A session is published once. | Apply the earlier result with the `git merge --ff-only` command it printed, or delete that ref with `git update-ref -d` and merge again. |
| `integration.flow_unsettled` | `sessions merge` refused a worktree flow that is still running or quarantined. | Merge it once the flow has settled. |
| `integration.flow_unverified` | `sessions merge` refused a checked worktree flow whose checks have not passed. | Complete its checks with `garuda flow resume FLOW`, then merge. |
| `integration.stale_base` | Editing-worker integration (SDK): the parent workspace, `HEAD` or index changed since the worker was admitted and cannot be safely rebased. | Integrate again from the current parent, or start a new worker. |
| `integration.candidate_changed` | Editing-worker integration (SDK): the candidate's patch or worktree changed, or the patch does not produce the checked tree. | Do not edit a retained worker's files; start a new worker. |
| `integration.invalid_candidate` | Editing-worker integration (SDK): the candidate is foreign, not ready, or its provenance digest does not match. | Use the `candidate_id` and `provenance_digest` from a `ready` worker receipt. |
| `integration.permission_denied` | Editing-worker integration (SDK): the parent's permissions refused a changed path or an integration check, or no permission engine was given. | Allow those paths and checks in the parent's profile, or leave the candidate unintegrated. |
| `integration.failed` | Editing-worker integration (SDK) ended with an error that carries no code of its own; the receipt keeps the message. | Read the message in the worker receipt; retry once the cause is fixed. |

### Publish and follow

`garuda flow publish` and `garuda flow follow` print `Error: CODE: message` and
exit 2; nothing is pushed on a `publish.*` refusal. A `follow.*` stop is
recorded, and running `garuda flow follow FLOW` again continues. See
[Publish a flow and follow its pull request](../workflows/publish-and-follow.md).

| Code | Meaning | What to do |
|---|---|---|
| `publish.disabled` | Publishing is off. | Set `publish: {enabled: true}` in your global `settings.yaml`; a project file cannot turn it on. |
| `publish.invalid_setting` | The `publish` or `follow` entry in the global `settings.yaml` is invalid or the file is unreadable. It is never read as on. | Fix the entry as [publish and follow](configuration.md#publish-and-follow-in-settingsyaml) describes. |
| `publish.confirmation_required` | `garuda flow publish` ran without a terminal and without `--yes`, so it could not ask. | Review the printed plan, then pass `--yes`. |
| `publish.not_worktree` | The flow did not run in its own worktree, recorded no starting commit, or its worktree is gone or was replaced. | Run the flow with `--isolation worktree` to publish it. |
| `publish.not_approved` | The session is not a flow, the flow is not `completed`, or it has no review approval. Only a reviewed and approved candidate is published. | Finish the flow (`garuda flow resume FLOW`) with a flow that has a review step. |
| `publish.unverified` | A checked flow's checks have not passed. | Complete its checks with `garuda flow resume FLOW`, then publish. |
| `publish.candidate_changed` | The worktree is not the tree the review approved: it changed after the approval, while it was read, or after the plan was shown. | Do not edit the flow's worktree after the approval; run a new flow for further changes. |
| `publish.no_change` | The approved tree equals the commit the flow started from. | Nothing to publish. |
| `publish.no_remote` | The repository has no remote of the configured name. | Add the remote, or set `publish.remote`. |
| `publish.no_base` | The checkout is on no branch, so there is no default base for the pull request. | Pass `--base BRANCH`. |
| `publish.no_identity` | Git could not create the commit because no author identity is configured. | Set `git config user.name` and `git config user.email`. |
| `publish.git_failed` | A Git command the publish needs failed; the message carries its error text. | Fix the cause in the message, then run the command again. |
| `publish.gh_missing` | The GitHub CLI `gh` is not on `PATH`. | Install it and run `gh auth login`. |
| `publish.gh_failed` | A `gh` command timed out, exited non-zero or did not answer as expected. If the branch was already pushed, the message says so. | Run `garuda flow publish FLOW` again: it finishes the same publish with the same commit. |
| `publish.already_published` | The flow is already published. | Follow its pull request with `garuda flow follow FLOW`. |
| `publish.not_origin` | The session is a follow round, not the flow that was published. | Use `garuda flow follow`, which publishes its rounds. |
| `publish.busy` | Another publish or follow of the same flow is running. | Wait for it to finish. |
| `publish.record_invalid` | A publish record in the flow's session folder is unreadable or malformed. | Do not edit Garuda's session files; collect `garuda runtime support --session FLOW` and report it. |
| `follow.not_published` | The flow has no pull request yet. | Run `garuda flow publish FLOW` first (again, if it stopped after the push). |
| `follow.max_rounds` | The rounds for this pull request reached `follow.max_rounds`. | Raise `follow.max_rounds` (at most 10), then follow again. |
| `follow.no_change` | A round finished without changing anything, so there is nothing to push. | Read the round with `garuda flow show`; follow again when there is new feedback. |
| `follow.round_stopped` | A round did not start, or ended without a publishable approval. The message names the round's flow and its code. | Resume that round with `garuda flow resume FLOW`, then follow again. |
| `follow.head_changed` | The pull request's head is not the commit Garuda pushed. Garuda pushes only on top of its own commit. | Remove the extra commits from the branch, or continue by hand. |
| `follow.workspace_changed` | The flow's worktree is no longer the published tree. A round starts only from what was published. | Restore the worktree with the `git restore` command the message prints. |
| `follow.checks_unavailable` | A checked flow's original checks cannot be read, and a round never runs without them. | Start a new checked flow for the change. |

### Runs, workspaces and forks

| Code | Meaning | What to do |
|---|---|---|
| `run.cancelled` | The run was stopped by Ctrl-C (exit 130) or SIGTERM (exit 143); the session is recorded `cancelled` and parked approvals are withdrawn. | Nothing; run again if needed. |
| `run.deadline_exceeded` | Session error code: an ACP run passed `--deadline-sec`, or a flow step's native worker ran out of its deadline; the turn was cancelled. | Raise `--deadline-sec` (or the step's `limits.deadline_min`) and run again. |
| `run.silence_exceeded` | Session error code of a flow step whose harness was silent past `limits.silence_min`; the flow itself stops with `flow.step_silent`. | Raise the step's silence limit, then `garuda flow resume FLOW`. |
| `run.repeated_failure` | Session error code of a run whose harness repeated one failing tool call until the opt-in repeat watch ended the turn (`stop_reason: repeated_failure`). | See `acp.repeated_failure`. |
| `run.owner_lost` | Recorded by `garuda runtime recover`: the run's process exited without settling, and recovery proved it gone and recorded the session interrupted. | Inspect the workspace and run the task again (or continue it with `garuda run --resume S -t "..."`). |
| `run.options_unsupported` | `garuda run --mode eval` or `--mode rigorous` on an ACP runtime (a role on an external harness, `--runtime`, or routing): their completion gates exist only in the native harness, so the run is refused before any session exists, foreground and `--bg` (the SDK refuses the same with `sdk.options_unsupported`). A background worker whose classifier picks an ACP runtime settles `refused` with this code. | Use `--runtime native` or a native role for eval gates, or `--mode interactive` (or `readonly`) on the harness. |
| `run.acp_limit_unenforceable` | A background run's worker refused because the runtime chosen at run time (by the classifier) is ACP, which cannot enforce `--max-turns`, an invalid `--deadline-sec` or the spend caps. `sessions show` reads `refused`. | Drop those limits, or name a native runtime with `--runtime`. |
| `workspace.missing` | The workspace path does not exist. Over JSON-RPC (error -32602) it also means `params.workspace` is missing. | Pass an existing directory with `--workspace`. |
| `workspace.not_directory` | The workspace path exists but is not a directory. | Pass a directory with `--workspace`. |
| `workspace.unavailable` | The SDK's base error code for a workspace that is not an existing directory; raised errors carry `workspace.missing` or `workspace.not_directory`. | Pass an existing directory as the workspace. |
| `workspace.start_failed` | A Docker, remote or tmux workspace could not start, or an attached container is missing, stopped or lacks the working directory; the message has the cause. The session is settled failed and its lease released. | Fix the cause (`docker info`, the image name, `--docker-host`), then run again. |
| `workspace.container_required` | `--workspace-kind container` was given without `--container`. | Name the running container: `--container NAME_OR_ID`. |
| `workspace.container_kind` | `--container` or `--container-workdir` was given with another workspace kind. | Add `--workspace-kind container`, or drop the container options. |
| `workspace.container_workdir` | `--container-workdir` is not an absolute path. | Pass an absolute path inside the container, such as `/app`. |
| `workspace.baseline_failed` | Garuda could not record the workspace's starting state before the run, so nothing was prompted. | Check the workspace exists and is readable (and the remote host for non-local workspaces), then run again. |
| `fork.source_not_native` | A context fork was asked of a flow session or an external (ACP) harness session, which keep no native message history. | Fork a native session instead. |
| `fork.role_not_native` | A context fork (`--fork`) was given a `--role` whose harness is not native; context forks continue on the native runtime. | Use a native role, or drop `--role`. |

### Starters: inputs, sources and configuration

These come from `garuda starter list`, `show`, `run` and `example`, and from the Starters and Flows previews in the dashboard. The CLI prints `Error: CODE: message` and exits 2 (with `--json`, one `{"error": {"code": ..., "message": ...}}` document); the dashboard shows the code with the message.

| Code | Meaning | What to do |
|---|---|---|
| `starter.unknown` | The starter id is not an installed starter. `starter show` also refuses `run-flow`, which is reachable only through `starter run`. | Run `garuda starter list` and use one of the listed ids. |
| `starter.invalid` | Fallback code that `garuda starter ... --json` prints for an error with no code of its own (for example an OS error while reading a file). The message says what failed. | Fix what the message names and run the command again. |
| `starter.catalog_invalid` | A packaged starter definition failed validation. Starters are read only from the installed package, so this means a damaged or modified installation. | Reinstall Garuda. If it persists, report it with the message. |
| `starter.input_invalid` | A starter input has the wrong shape: an unknown field, text containing NUL characters, sources that are not a list, an invalid `bg`, `isolation` or `checks` option (at most 16 checks of 2048 characters, without credential text), or a cross-project grant that is not a boolean. | Fix the field the message names. `garuda starter show STARTER` lists the fields the starter takes. |
| `starter.input_required` | A required field, such as `--goal` or `--question`, is missing or empty. | Supply the named field. |
| `starter.input_too_large` | A text field is longer than 32,768 characters, or the compiled task (inputs plus sources and briefs) exceeds 128,000 characters or 512,000 bytes. | Shorten the named field, or name fewer or smaller sources. |
| `starter.option_unsupported` | The starter does not accept that execution option; `garuda starter run` names the flag and the flags the starter takes. Run starters take only the options they list (`--name`, `--isolation`, `--bg`, `--check`), `run-flow` takes only `--check`, and the other flow starters take none (`--isolation` on them is refused here, not as an unknown field). | Drop the option, or run the equivalent `garuda flow run` or `garuda run` command that `--preview` prints. |
| `starter.role_invalid` | `--role` is not a plain role name (lowercase letters, digits, `-` and `_`). | Pass the name of a role defined in your `garuda.yaml`. |
| `starter.missing_roles` | The starter needs roles (for example `planner`, `coder` or `reviewer`) that your configuration does not define. The message lists them. | For a flow, run `garuda init --flows FLOW`: it proposes every role that flow needs, and on a yes replaces your user `garuda.yaml` (the old file is kept as a backup, so copy your own roles back from it). Or add the roles under `roles:` yourself. For a single-role starter, pick an existing role with `--role`. |
| `starter.runtime_disabled` | A role the starter would run uses a harness that is disabled in `~/.agent/settings.yaml`. | Enable the harness in `settings.yaml`, or bind the role to another harness, then rerun `garuda init`. |
| `starter.flow_invalid` | `run-flow` got no flow name, or a malformed one, in `--flow`. | Pass a name that `garuda flow list` shows. |
| `starter.variant_invalid` | `--variant` names no variant of this starter. | Use a variant listed by `garuda starter show STARTER`. |
| `starter.plan_required` | The `pair` variant of `build-review` was selected without a validated plan, or **Build and check** was asked to drop a selected plan handoff. | Pass `--plan-artifact FLOW:STEP:ATTEMPT` from a finished planning run, or choose another variant. |
| `starter.plan_invalid` | The plan named by `--plan-artifact` could not be read or validated, or a queued starter's recorded metadata is unreadable. A `garuda starter result` offers "Inspect plan handoff evidence" with this code instead of an implement command. | Check the planning run with `garuda flow show FLOW`. If its plan is damaged, produce a new one with the `plan-change` starter. |
| `starter.plan_constraints_required` | The selected plan comes from an older run that did not record its original inputs, so Garuda cannot carry its constraints forward. | Pass `--constraints` explicitly. |
| `starter.source_invalid` | A `--source` is not a regular repository file reached without symlinks (absolute path, `~`, a symlink, a directory, an empty `#section`), there are more than 16 sources or one is longer than 1024 characters, or the file could not be read stably. | Name regular, non-symlink files relative to the workspace (`path#section`), or `session:NAME`. |
| `starter.source_escapes` | A `--source` file does not exist, or resolves to a path outside the workspace. | Fix the path; sources must be inside `--workspace`. |
| `starter.source_too_large` | A source file is larger than 16 MiB. | Name a smaller file. |
| `starter.source_changed` | A source file changed while Garuda was reading it for the preview. | Preview again once nothing is writing the file. |
| `starter.workspace_invalid` | The workspace is not an existing directory. In the dashboard, the workspace index is not one of its `--allow-workspace` directories, or that directory is gone or was replaced. | Pass an existing `--workspace`. In the dashboard, select an allowed workspace, or restart the dashboard if the directory moved. |
| `starter.config_invalid` | A configuration file the starter reads (user or project `garuda.yaml`, `~/.agent/settings.yaml`, `.agent/settings.yaml`, `.garuda/settings.yaml`) is unreadable or not a regular file, or the project `garuda.yaml` is a symlink. | Fix the file's permissions, or replace the symlink with a regular file. |
| `starter.config_too_large` | One of those configuration files is larger than 1 MiB. | Shrink the file. |
| `starter.config_changed` | A configuration file changed while the preview was being compiled. | Preview again. |
| `starter.preview_changed` | The starter's inputs, sources or configuration (including a step's `retries`) changed between preview and start, or before a queued starter's worker dispatched it, so the plan digest no longer matches. | Preview again and start from the new preview. |
| `starter.not_ready` | At start time the starter's readiness has an error, for example a review that is not independent, checks on a host without the check supervisor, or a `long_run` step on a native role. | Run `garuda starter run STARTER ... --preview` (or **Preview** in the dashboard) and fix each error it lists. |
| `starter.project_role` | `run-flow` selected a flow whose role has its harness, model, agent, mode or effort chosen by the project's `garuda.yaml`. A selected flow runs only roles you configured. | Define that role in your user `garuda.yaml`, or remove its definition from the project file. |
| `starter.resolution_not_checked` | `garuda starter list` (or the Starters page) could not resolve a starter because the runtime registry or runtime settings failed to load, so its readiness reads "not checked". The message has the cause. | Run `garuda doctor`, review `garuda config show`, and rerun `garuda init`. |
| `starter.live_checkout` | Warning on every `ask-role` preview: the question runs in the live checkout under the no-edits guard, so another writer changing files can make Garuda withhold the answer. | Nothing; informational. Ask from an idle checkout for a stable answer. |
| `starter.launch_refused` | `garuda starter run` (without `--preview`) compiled the plan, but the role run refused before it created a session, for example on a busy workspace, a full runtime or a logged-out harness. The cause is printed on stderr. | Fix the cause printed before it and run the command again. |
| `starter.example_conflict` | `garuda starter example reconnect DIR` refused because DIR already exists or lies inside an existing Git repository. Nothing is overwritten. | Choose a new directory outside any repository. |
| `starter.example_invalid` | DIR cannot be resolved, its parent directory does not exist, or one of its parents is a symlink. | Create the parent directory first, or choose a path without symlinked parents. |
| `starter.example_git_failed` | The example files were written, but `git init`, `add` or `commit` in the new directory failed. | Inspect the new directory (is `git` installed?), delete it, and run the command again. |

### Dashboard starts and resumes

These come only from a write-mode dashboard (`garuda web` without `--read-only`): its **Start flow**, **Start run**, **Ask role** and **Resume** buttons and the `POST /api/scenarios/start`, `POST /api/scenarios/resume` and `GET /api/scenario-operations/<id>` calls. See [Web dashboard](../guides/web-dashboard.md#resume-a-dashboard-flow) for the full resume rules.

| Code | Meaning | What to do |
|---|---|---|
| `starter.start_invalid` | The start request did not carry exactly `operation_id`, `starter_id`, `inputs`, `workspace`, `preview_digest` and `authority_digest` with valid types (HTTP 400). | Reload the page, preview again and start. |
| `starter.operation_invalid` | The operation id is not a canonical UUIDv4, or an operation lookup was malformed (HTTP 400). | Reload the page and try again. |
| `starter.operation_conflict` | The operation id already names a different start or resume request (HTTP 409). | Reload the page and start or resume again; a new id is used. |
| `starter.operation_scope_changed` | The operation's workspace left the dashboard's allowlist, is unavailable, or changed identity (HTTP 403). | Start the dashboard with that workspace allowed (`--allow-workspace DIR`) and retry. |
| `starter.operation_unavailable` | The dashboard's launch operation store in the session store could not be read or written, or a finished resume could not be recorded (HTTP 503). Usually transient. | Retry; the same operation is reused. If it keeps failing, make sure the session store is writable. |
| `starter.ownership_unavailable` | The host has no Linux descendant supervisor, so the dashboard cannot own a start or resume (HTTP 503). The Flows and Starters pages show such flows as copy-only. | Copy the equivalent command and run it in a terminal, or use a dashboard on Linux over the same session store. |
| `starter.gateway_closing` | The dashboard is shutting down and admits no new start or resume (HTTP 503). | Retry once the dashboard is running again. |
| `starter.gateway_unavailable` | The dashboard has no owned flow gateway (HTTP 503), or the gateway did not answer admission, resume or status in time (HTTP 504). | Retry; the same operation is reused, so nothing runs twice. |
| `starter.workspace_changed` | The selected workspace was replaced (its device and inode changed) while the start or resume was compiled (HTTP 409). | Preview again. For a resume, check that the workspace directory was not moved or recreated. |
| `starter.authority_changed` | The dashboard authority (its permission ceiling, a role's effective permission, its capabilities or its server epoch, which a dashboard restart renews) differs from the one the preview showed (HTTP 409). | Preview again and start from the new preview. |
| `starter.permission_exceeds_ceiling` | A role, or one of its fallbacks, would run above the dashboard's `--max-permission` ceiling, so the flow or run is copy-only. | Tighten the role's permissions or agent profile, restart the dashboard with a higher `--max-permission`, or copy the command and run it in a terminal. |
| `starter.permission_ceiling_invalid` | The dashboard's permission ceiling is not `readonly`, `smart`, `auto` or `yolo`. The CLI accepts only those values, so this is an internal guard. | Restart the dashboard with a supported `--max-permission`. |
| `starter.approval_unavailable` | The dashboard has no approval broker, so it cannot own a start. A write-mode dashboard always attaches one, so this is an internal guard. | Restart the dashboard in write mode (without `--read-only`). |
| `starter.fallback_unprepared` | A role's `fallback` chain did not resolve to one candidate per entry, so the preview cannot freeze it. | Preview again. If it persists, check the role's `fallback` list in `garuda config show`. |
| `starter.isolation_unsupported` | The flow sets an `isolation` other than `shared`. A dashboard start runs only in the shared checkout, so the flow is copy-only. | Run `garuda flow run FLOW` in a terminal, or remove the flow's `isolation`. |
| `starter.parallel_ownership_unavailable` | The flow has a parallel group and `approvals.owned_shapes` is off, so the flow is copy-only. | Set `approvals.owned_shapes: true` in your user `garuda.yaml`, run `garuda flow run FLOW` in a terminal, or make the step sequential. |
| `starter.launch_kind_mismatch` | The preview's launch kind (flow or run) disagrees with what the start resolved. Internal consistency guard. | Preview the starter again. |
| `starter.role_unprepared` | A run starter's target role was not resolved in the preview. Internal consistency guard. | Preview the starter again. |
| `starter.record_invalid` | The start record kept by a dashboard-started flow is incomplete. A resume reports it as `flow.resume_record_mismatch`, so it is not shown on its own. | Start a new run of the flow. |
| `starter.definition_changed` | The starter a dashboard-started flow used is no longer installed in the same version, for example after a Garuda upgrade. A resume reports it as `flow.resume_definition_changed`. | Start a new run of the flow. |

### Dashboard operations and background runs

Most of these are the `reason` of a dashboard start, resume or **Queue in background** operation, shown in its operation panel and in `GET /api/scenario-operations/<id>`. Two are refusals of a `garuda run --bg`: `background.admission_changed` and `background.fallback_unbound`.

| Code | Meaning | What to do |
|---|---|---|
| `admission.pending` | A queued background run's worker is still claiming its queue slot, so it is not admitted yet. | Nothing; wait. |
| `cleanup.pending` | The background worker is still releasing its queue slot and workspace after the run, so the operation is not terminal yet. | Nothing; wait for it to settle. |
| `background.quarantined` | The background run's queue entry or flow is quarantined: its cleanup was not proved, so its slot stays held. | Inspect it with `garuda sessions show SESSION`, and check the workspace (`git status`) before starting a new run. |
| `worker.dead` | The background run's recorded worker process is gone. A queued run reads `uncertain`; a running one reads `quarantined` and keeps its slot. It is never relaunched. | Inspect it with `garuda sessions show SESSION`, check the workspace, and start a new run if needed. |
| `owner.uncertain` | The dashboard process that owns a start or resume is gone or cannot be proved alive, so the operation reads `uncertain`. | Start the dashboard again and resume the flow; no `garuda runtime recover` is needed first. |
| `owner.lost` | A resume whose dashboard died before it ran any step was refused by the next resume. Nothing ran under it. | Nothing; informational. A later resume continues the flow. |
| `publication.uncertain` | Garuda could not durably record how an operation ended (the session store refused a write, or the flow's records and the operation disagree), so its status is `uncertain`. It is never retried automatically. | Open the session to see what actually ran (`garuda flow show FLOW`), and make sure the session store is writable. |
| `server.shutdown` | The dashboard shut down while the operation ran. One not yet launched reads `abandoned`; one that launched settles from its flow's state, or `uncertain`. | Start the dashboard again. If the flow's page offers **Resume**, use it. |
| `background.admission_changed` | A queued `--bg` run's worker found that its runtime binding or configuration no longer matches what was frozen when it was queued (for example `garuda.yaml` changed), so it refused. `garuda sessions show SESSION --json` shows `status: refused` with this `background_refusal`. | Queue the run again with the current configuration. |
| `background.refused` | A dashboard background run's worker refused before running anything: its queue binding, admitted sources, configuration or authority changed while it waited. The operation reads `terminal` (`stopped`, or `interrupted` when it was still queued) with this reason, and the session's error says which check refused. | Preview and start it again. |
| `background.fallback_unbound` | `garuda run --bg` refused a role with a `fallback` chain: a background run needs its runtime fixed before it is queued. | Run it in the foreground, or use a role without `fallback`. |

### Consults

A refused consult is returned to the asking agent as the `consult` tool's result and counted on the `consults:` line of `garuda sessions show`. See [Consults](../workflows/roles.md#consults).

| Code | Meaning | What to do |
|---|---|---|
| `consult.not_granted` | The asking role's `consult:` list in your user `garuda.yaml` does not include the target. Projects cannot grant it. | Add the target to the role's `consult:` list in your user file. |
| `consult.nested` | A consulted role tried to consult. | Nothing; consults cannot be nested. |
| `consult.invalid` | The consult request was malformed: an unknown asking session, an asker outside that task, an empty question, extra fields, a request id that is not 1-128 letters, digits, `.`, `_` or `-` starting with a letter or digit, or an asking session that already ended. | Nothing for you to fix; the agent can ask again with a non-empty question (and a plain request id, or none) while its session runs. |
| `consult.too_long` | The question or brief is longer than the configured limit. | Shorten it, or raise the limit under `consults:` in your user file. |
| `consult.limit` | `consults.max_per_session` was reached. | Raise `consults.max_per_session` in your user file. |
| `consult.busy` | Another consult from this session, or the same request id, is still in progress; consults run one at a time per asker. | Wait for it to finish. |
| `consult.payload_changed` | The same request id was reused with a different question. | Use a new request id. |
| `consult.capacity_unavailable` | The target's harness is at its `max_parallel`; consults never wait for a slot. | Retry when a slot is free. |
| `consult.target_unavailable` | No consultable role has that name (or it is the asker's own role), or the target's agent requires a final-output schema or a completion check, which a read-only question cannot satisfy. | Consult another role, or give the target an agent without those requirements. |
| `consult.snapshot_unsupported` | The workspace is not a Git checkout Garuda can snapshot (the message carries the `snapshot.*` code), or the adapter cannot pause its workspace. The slot is returned. | Fix what the `snapshot.*` code names, or consult from a repository root Garuda can snapshot. |
| `consult.snapshot_unstable` | The workspace changed, background processes ran, or pausing the asker failed while the snapshot was taken. Admission and slot are returned. | Retry when the workspace is quiet. |
| `consult.isolation_unavailable` | An external target needs the Docker read-only confinement, and it is not available. Nothing ran on the host. | Configure the harness's confinement image and install Docker, or consult a native role. |
| `consult.spend_unsupported` | A run-tree token or dollar cap is active, but the target runs on ACP, whose model calls Garuda cannot meter. | Choose a native consult target, or run without the cap. |
| `consult.transport_unsupported` | An ACP role has consult targets, but its adapter has not proved MCP forwarding, permission identity and a workspace pause (or the run is confined), so the tool is not offered. Printed once on stderr and on the `consults` line of `sessions show`. | Use a native role for the asking side. |
| `consult.unauthenticated` | The consult endpoint of an ACP session refused the token (old or wrong). The token is replaced whenever the session resumes. | Nothing; resume the session if consults keep failing. |
| `consult.timeout` | The consulted role did not answer within `consults.timeout_sec`. The consult ran, and its receipt says so. | Raise `consults.timeout_sec` in your user file, or ask a narrower question. |
| `consult.cancelled` | The asking run was cancelled (Ctrl-C, its deadline or a stop) while the consult was in progress. The receipt records it. | Nothing; ask again in a new run if you still need the answer. |
| `consult.failed` | The consult ran but the consulted role produced no answer, or its admission storage failed. The receipt says so. | Check the `consults:` line in `garuda sessions show SESSION`, then ask again. |
| `consult.unexpected_changes` | The consulted role answered, but its read-only snapshot changed or could not be compared, so the answer is withheld. | Retry. If it repeats, check what the target's agent can write. |
| `consult.comparison_timeout` | The consulted role answered, but the snapshot check afterwards did not finish within its grace period, so the answer is withheld. Usually a very large or slow workspace. | Retry, or consult on a smaller checkout. |
| `consult.interrupted` | Garuda was killed mid-consult. The request is never sent again, and its slot stays held. | Inspect it with `garuda sessions`. |
| `consult.quarantined` | The consulted process could not be confirmed stopped, so its slot stays held. | Inspect it with `garuda sessions`. |

### Workspace snapshots

Snapshots back `--isolation worktree`, consults, parallel flow groups and editing workers. Worktree isolation reports these codes directly; consults wrap them in `consult.snapshot_unsupported` or `consult.snapshot_unstable`, and parallel groups in `flow.snapshot_unavailable`, with the code in the message.

| Code | Meaning | What to do |
|---|---|---|
| `snapshot.not_git` | The workspace is not inside a Git work tree. | Run in a Git repository with at least one commit, or use `--isolation shared`. |
| `snapshot.not_root` | The workspace is a subdirectory of a Git repository; snapshots are taken only at the repository root, which the message names. | Use the repository root as the workspace. |
| `snapshot.submodules` | The repository has submodules (`.gitmodules` or gitlink entries), which snapshots do not support. | Use `--isolation shared` for this repository, or a checkout without submodules. |
| `snapshot.unsafe_path` | The repository's index lists a path outside the work tree (absolute, with a `..` part or an empty part) or in the repository's own `.git`. Git never writes such an entry, so the index was edited by hand; Garuda reads no file and refuses the snapshot. With parallel editing, a worker whose copy has such an index fails (`combine.worker_unreadable`). | Rebuild the index (`git read-tree HEAD`) after checking who changed it. |
| `snapshot.unsupported_name` | A tracked or untracked file name in the repository is not valid UTF-8, so Garuda cannot copy the workspace. With parallel editing, the step stops with `flow.delegate_workspace_unsupported` before any session. | Rename the file (or add it to `.gitignore`), then run again. |
| `snapshot.sparse` | The repository is a sparse checkout (`core.sparseCheckout` is on), which snapshots do not support. | Disable the sparse checkout, or use `--isolation shared`. |
| `snapshot.custom_filter` | A `.gitattributes` file or `.git/info/attributes` declares a `filter=` driver (Git LFS, for example), which a snapshot would not apply. | Use `--isolation shared` for this repository, or remove the filter attribute. |
| `snapshot.too_large` | Tracked plus untracked, non-ignored files exceed a snapshot limit: more than 50,000 files, one file over 100 MiB, or more than 512 MiB in total. | Add large or generated files to `.gitignore`, or work in a smaller checkout. |
| `snapshot.symlinked_parent` | A file to snapshot sits under a symlinked directory, named in the message. | Replace the symlinked directory with a real one, or add it to `.gitignore`. |
| `snapshot.unsupported_type` | A path to snapshot is neither a regular file nor a symlink (a socket, FIFO or device). | Remove it, or add it to `.gitignore`. |
| `snapshot.changed` | Files changed while the snapshot was being taken. | Retry when nothing else is writing to the workspace. |
| `git.failed` | A Git command that Garuda runs for snapshots, worktrees or editing workers failed. The message names the command and Git's error. Garuda runs Git without your global or system Git configuration. | Run that Git command in the workspace to see the problem (for example a damaged repository or one owned by another user) and fix it. |

### Editing workers and fan-out

Editing workers and `fan_out_editing_workers` exist only in the Python API (`LocalEditingWorkers`, `AgentConfig(editing_workers=..., editing_worker_fanout=True)`); the CLI exposes only `garuda sessions show --json`, `cleanup-workers` and `discard-worker`. Fan-out codes are returned to the model in the tool's JSON result. See [Isolate a native editing worker](../use-cases/teams.md#isolate-a-native-editing-worker).

| Code | Meaning | What to do |
|---|---|---|
| `fanout.not_enabled` | `fan_out_editing_workers` is not offered because the caller did not set `AgentConfig.editing_worker_fanout=True`. Logged only at debug level. | Set `editing_worker_fanout=True` together with `editing_workers=` in `AgentConfig`. |
| `fanout.removed` | The tool is not offered because it is in the run's removed tools. Logged only at debug level. | Take `fan_out_editing_workers` out of the removed tools. |
| `fanout.restricted_effects` | The tool is not offered because the run restricts which tool effects are allowed. Logged only at debug level. | Use a parent run without that restriction. |
| `fanout.delegation_not_admitted` | `invoke_subagent` is not available to the parent or its permissions deny it, or a task's delegation check (including an approval answered no) refused before any worker launched. | Allow `invoke_subagent` for the parent and approve its asks. |
| `fanout.denied` | The parent's permissions deny `fan_out_editing_workers` or `integrate_editing_worker`, or the call had no permission engine. | Allow both tools in the parent's permission rules. |
| `fanout.readonly` | The parent runs in `readonly` mode, so it cannot fan out editing workers. | Run the parent with a permission mode that can edit. |
| `fanout.invalid_arguments` | The call's arguments are invalid: `tasks` must be a non-empty list of `{profile, task}` items (each task at most 20,000 characters) and `integrate` must be `none` or `in_order`. Nothing launched. | Nothing for you to fix; the model can correct the call. |
| `fanout.no_runner` | The tool was called without a subagent runner. Internal wiring guard. | Pass a configured `SubagentRunner`; if it appears through `DefaultAgent`, report it. |
| `fanout.output_budget_too_small` | The live output budget cannot hold even compact receipts for this many workers, so nothing launched. | Ask for fewer tasks, or raise the tool output budget. |
| `fanout.receipt_budget_exceeded` | The workers ran, but a custom worker service returned identities too large for the output budget even after compaction, so the result is `delivery_failed`. | Inspect the workers with `garuda sessions show SESSION --json`; use a service with fixed-size receipts. |
| `fanout.halted_after_uncertain` | With `integrate: "in_order"`, an earlier candidate was quarantined, so this ready candidate was not integrated. It stays available. | Inspect the quarantined worker, then integrate the remaining candidates explicitly. |
| `spend.exhausted` | The run-tree spend cap was already used up when the model called `fan_out_editing_workers`, so nothing launched. `cause` is `tokens`, `dollars` or `cost_unknown` (a dollar-only cap cannot be enforced with unknown costs). | Raise the run's token or dollar cap (add a token cap when costs are unknown), or start a new run. |
| `worker.disabled` | Editing workers were requested, but the caller passed no `editing_workers` service. | Pass `editing_workers=LocalEditingWorkers(...)` to the runner or `AgentConfig`. |
| `worker.unsupported_environment` | Editing workers need a local workspace; Docker, remote, sandbox and tmux environments refuse. | Use a local environment. |
| `worker.environment_unavailable` | The parent's monitored environment reported that it is no longer alive. | Restart the parent run. |
| `worker.foreign_parent` | The worker service or worker belongs to another parent session or workspace, or the parent's lease ownership changed. `sessions cleanup-workers` and `discard-worker` give it for another session's worker. | Use the service and session that own the worker; `garuda sessions show SESSION --json` lists them under `ownership.editing_workers`. |
| `worker.no_parent_authority` | The runner has no parent permissions or parent tools to hand to the worker. | Pass `parent_permissions` and `parent_tools` to `SubagentRunner`. |
| `worker.typed_output_required` | The editing profile declares no output schema. | Add `output: {schema: FILE}` to the profile. |
| `worker.invalid_root` | The worker store root lies inside the parent workspace. | Use the default root, or a `root=` outside the workspace. |
| `worker.busy` | An integration is running, all `max_concurrent` worker slots are taken, or integration was asked while a worker run was live. | Wait for running workers to settle, then integrate one candidate at a time. |
| `worker.batch_invalid` | A batch was empty or larger than the service's `max_concurrent`, so nothing launched. | Send between 1 and `max_concurrent` requests. |
| `worker.batch_failed` | A worker child raised an exception during a fan-out. Live siblings were quarantined and nothing was integrated. | Inspect with `garuda sessions show SESSION --json`, then run `garuda sessions cleanup-workers SESSION`. |
| `worker.capacity_unavailable` | The native runtime had no free capacity slot for this worker. No ownership began, the worker settled as refused, and siblings can still finish. | Raise the native `capacity` in `~/.agent/settings.yaml`, or lower `max_concurrent`. |
| `worker.admission_failed` | Worker admission failed on a lease or capacity store error that has no code of its own; the message says which. A started worker is quarantined. | Run `garuda doctor` to check leases and capacity, then retry. |
| `worker.uncertain` | Garuda cannot prove a retained worker's ownership or cleanup (a missing or invalid receipt, an incomplete inventory, unproved settlement). New admission and integration refuse until it is resolved. | Run `garuda sessions cleanup-workers SESSION` after the parent run ends. Do not delete worker directories by hand; if it stays, collect `garuda runtime support --session SESSION` and report it. |
| `worker.ownership_retained` | Cleanup or discard refused because the worker's own lease or capacity slot is still held. | Wait for the worker to stop; `garuda doctor` shows held leases and slots. |
| `worker.parent_owned` | Cleanup or discard refused because the parent session still holds its workspace lease. | Wait for the parent run to end, then run `garuda sessions cleanup-workers SESSION` again. |
| `worker.candidate_retained` | Cleanup kept a worker whose candidate is still ready and not integrated. | Integrate it, or discard it with `garuda sessions discard-worker SESSION CANDIDATE_ID`. |
| `worker.unintegrated_changes` | The worker repository holds data beyond its recorded tree (commits, staged, untracked or ignored files, extra refs or reflogs), so cleanup does not remove it. | Inspect the repository path from `garuda sessions show SESSION --json`. To drop it, run `garuda sessions discard-worker SESSION CANDIDATE_ID`. |

### Hooks, SDK, storage and usage ledger

| Code | Meaning | What to do |
|---|---|---|
| `hook.failed_blocked` | A `before_tool` guard hook exited with a code other than 0 or 2, could not start, timed out or failed, or the run's deadline passed before it ran, so the tool call was blocked. Logged as a warning. | Fix the hook command (exit 0 allows, 2 blocks, finish within `timeout`), or set `on_failure: allow` on it in your global settings file to make it advisory. See [Permissions and hooks](../harness/hooks.md). |
| `hooks config PATH: hooks.before_tool[N]: ...` | A settings file's `hooks` section or a `before_tool` guard entry is malformed (a mapping instead of a list, a bare string, a non-string or missing `command`, a non-string `match`), so `garuda run`, `chat` or `recipe run` refuses to start rather than run without the guard. A malformed `after_tool` or session entry is only skipped with a warning. | Fix the named entry: each event is a list of mappings, for example `- match: bash` then `command: ./guard.sh`. See [Permissions and hooks](../harness/hooks.md). |
| `reminder.invalid` | A reminder rule or `reminders` block in a settings file is malformed or unreadable. It is skipped with a warning naming its source and location, or loading refuses when `reminders.strict: true`. | Fix the rule at the named location. See [Conditional reminders](../harness/hooks.md#reminders). |
| `reminder.untrusted` | A project `.agent/settings.yaml` (or `.garuda/settings.yaml`) has reminders, but the global `trust_project_hooks: true` is not set, so they are ignored with a warning. | Set `trust_project_hooks: true` in `~/.agent/settings.yaml` (this also enables project hooks), or move the rules to your global file. |
| `sdk.tools_unsupported` | Python SDK: custom tools or `load_project_tools=True` on an ACP runtime, which runs its own tools. Raised as `ToolsUnsupportedOnRuntime` before the harness starts. | Use `runtime="native"` for custom tools, or run without them. |
| `sdk.options_unsupported` | Python SDK: a native-only option on an ACP runtime (`model=`, `reasoning_model=`, `collection_model=`, `model_binding=`, a non-default `agent=` or `mode=`, `mcp_config=`, `run(resume=...)`, `resume_all_projects=`, `events=`). Raised as `OptionsUnsupportedOnRuntime` before the harness starts. | Remove the option or use `runtime="native"`; to continue an ACP run, use a conversation. |
| `storage.unavailable` | Garuda could not create or lock its session store (`~/.agent/sessions`, or `GARUDA_SESSIONS_DIR`), usually because you cannot write it. The CLI prints `Error: storage.unavailable: session store unavailable: ...` and exits 2; nothing was started or written. | Make the directory writable and owner-only (`chmod 700`), or point `GARUDA_SESSIONS_DIR` at one that is. |
| `storage.corrupt_record` | A stored record is unreadable, malformed or from a newer Garuda version. Nothing was changed. | If a newer Garuda wrote it, upgrade. Otherwise do not edit Garuda's session files; collect `garuda runtime support --session S` and report it. |
| `ledger.unavailable` | The usage ledger (`~/.agent/usage/`) could not be locked or written. The run continues; the record is logged at debug level. When a native run, dashboard chat or SDK conversation ends, and when a resume recovers a run that crashed, Garuda adds the records the ledger lacks from the session's event log (`usage.settle`, once per call), so they are missing from usage totals only while the ledger stays unwritable. | Make `~/.agent/usage` writable by you and owner-only. See [Usage ledger](../features/usage-and-limits.md#the-usage-ledger). |
| `ledger.unknown_kind` | The usage ledger refused a record of an unknown kind. Internal integrity guard; the run continues without that record. | Nothing to do unless usage totals look wrong; then report it with `garuda runtime support --session S`. |
| `ledger.field_not_in_schema` | The usage ledger refused a record with a field outside its schema (it never stores text, prompts or paths). Internal integrity guard. | Nothing to do unless usage totals look wrong; then report it with `garuda runtime support --session S`. |
| `ledger.invalid_value` | The usage ledger refused a record with an invalid field value. Internal integrity guard. | Nothing to do unless usage totals look wrong; then report it with `garuda runtime support --session S`. |
| `ledger.missing_field` | The usage ledger refused a record without `version`, `kind`, `key` or `time`. Internal integrity guard. | Nothing to do unless usage totals look wrong; then report it with `garuda runtime support --session S`. |
| `flow.finished` | A [flow notification](../workflows/run-watch-resume.md#get-told-when-a-flow-stops-or-waits) event: the flow completed. Also `flow.stopped`, `flow.quarantined`, `flow.quota_wait` and `flow.infra_wait` (sent as events with the stop code), and `notify.test` from `garuda notify test`. | Nothing to do; `garuda flow show FLOW` (the payload's `show`) has the details. |
| `flow.approval_parked` | A flow notification event: a flow step parked an approval and waits for an answer. | Answer it: `garuda approvals list`, then `garuda approvals answer`, or the dashboard. |
| `notify.configured` | `garuda doctor`: flow notifications are on; the line names the sinks (never the URL). | Nothing to do; `garuda notify test` sends a test event. |
| `notify.off` | `garuda doctor`: no `notify` entry in the global settings file, so flows notify nobody. Informational. | Add [`notify`](configuration.md#notify-in-settingsyaml) if you want to be told when a flow stops or waits. |
| `trigger.start_failed` | A [trigger](../features/triggers.md#when-something-goes-wrong) notification event: its flow could not start. Also `trigger.uncertain`, `trigger.paused`, `trigger.held` and `trigger.settings_invalid`. | `garuda triggers history NAME` gives the reason. |
| `triggers.disabled` | Triggers are off, so nothing was started. | Run `garuda triggers enable`. |
| `triggers.paused` | The trigger is paused, by you or after three failures in a row. | Fix the cause, then `garuda triggers resume NAME`. |
| `triggers.busy` | A run of this trigger has not ended; only one runs at a time. | Wait for it, or stop its flow. |
| `triggers.needs_event` | `garuda triggers run` was used on a GitHub trigger, which needs a real pull request or issue. Nothing was started or counted as a failure. | Open or update a pull request; `garuda triggers test NAME` shows what would run. |
| `triggers.unknown` | No trigger has that name. | `garuda triggers list` shows the names. |
| `triggers.project_file` | A project's `settings.yaml` has a `triggers` block. A project file cannot create a trigger. | Remove it there; write the triggers you want in your own global `settings.yaml`. |
| `triggers.not_webhook` | `garuda triggers webhook` was given a trigger that does not start on a webhook. | Name one with `on: {webhook: ...}`. |
| `triggers.not_local` | `garuda triggers serve` was given a `--host` that others can reach. | Leave `--host` out and [use a tunnel](../features/triggers.md#reach-it-from-the-internet). |
| `webhook.unauthorized` | The listener refused a request: no such webhook trigger, or the secret or signature is missing or wrong. The answer never says which. | Check the name in the address and the secret; `garuda triggers webhook NAME --new-secret` makes a new one. |
| `webhook.too_many` | More than 60 requests in a minute for one trigger, or that many without a valid secret. | Send fewer; `Retry-After` says when to try again. |
| `webhook.unavailable` | The listener cannot read the file with the secrets, or others can read it too. | Its output names the problem. If others could read it, `chmod 600` it and make new secrets with `--new-secret`. |
| `webhook.busy` | The listener is handling too many requests, or could not store this one in time (HTTP 503). | Send it again; `Retry-After` says when. |
| `webhook.internal` | The listener failed on this request (HTTP 500). | Read the output of `garuda triggers serve`. |
| `webhook.bad_request` | The listener refused a request it cannot use. Also `webhook.length_required`, `webhook.method`, `webhook.not_found`, `webhook.not_json`, `webhook.bad_delivery_id`, `webhook.too_large`, `webhook.too_slow` and `webhook.browser`. The message says what was wrong. | Send a complete JSON `POST` with a `Content-Length` to `/hooks/NAME` ([what the service is told](../features/triggers.md#what-the-service-is-told)). |
| `triggers.not_started` | The process for a run could not be started, or did not begin in time. No flow ran. | Read the run's log beside the trigger's record; `garuda triggers run NAME` tries again. |
| `triggers.no_identity` | The process for a run could not read its own start time, so it ran nothing. | Check that `ps` (macOS) or `/proc` (Linux) works, then try again. |
| `triggers.flow_refused` | `garuda flow run` refused the run; the reason follows it. | Fix the reason, then `garuda triggers test NAME`. |
| `triggers.uncertain` | The run's process ended and nothing says how the flow went. It is not started again. | Look at the flow (`garuda flow show FLOW`) and the folder; then `garuda triggers run NAME` if you want another run. |
| `triggers.record_unusable` | A trigger's record cannot be read or written, so it starts nothing. | Free disk space, or look at the file `garuda triggers list` names and move it away. |
| `triggers.timer_broken` | `garuda doctor`: triggers are on, but the timer is not installed as it should be. | Run `garuda triggers enable` again. |
| `triggers.attention` | `garuda doctor`: a trigger paused itself, its record cannot be read, or nothing says how its last run ended. | Read `garuda triggers history NAME`, then `garuda triggers resume NAME`. |
| `triggers.off` | `garuda doctor`: triggers are off, or you have none. `triggers.ok` says they are on and when the timer last ran. Informational. | Nothing to do; `garuda triggers enable` turns them on. |
| `triggers.tick_stale` | `garuda doctor`: the timer is installed but has not run for ten minutes. | Wait a minute after the computer wakes; else run `garuda triggers enable` again. |
| `triggers.tick_problem` | `garuda doctor`: the timer's last look had a problem, which the line names. | Fix what it names. |
| `cleanup.uncertain` | Closing an external harness process or its consult host failed, so Garuda cannot prove it exited. Recorded in the session's failure evidence (`garuda runtime support`, the dashboard's session details). | Run `garuda runtime recover --session S`; if it names a surviving process, stop it and run the command again. |

## Still stuck?

Generate a redacted support bundle and attach it to an
[issue](https://github.com/Darshan2104/Garuda-openagent/issues):

```bash
garuda runtime support --session latest
```

For a smaller attachment, preview selected categories first and inspect the
exact JSON before exporting it:

```bash
garuda runtime support --session latest --select causes,identities,review,acceptance --preview
garuda runtime support --session latest --select causes,identities,review,acceptance --export > diagnostic.json
```

`unavailable` means the selected session never retained that fact or its bounded
record could not be read. It is not evidence that the event did not happen.
`clipped` and `withheld` are similarly explicit; support output never fills
those gaps with a transcript, current configuration, or a provider probe.

## Next steps

<div class="grid cards" markdown>

-   :material-format-list-checks: **Cheat sheet**

    ---

    Everyday commands, ready to copy.

    [:octicons-arrow-right-24: Open the cheat sheet](cheat-sheet.md)

-   :material-restore: **Recovery**

    ---

    How a stopped flow is resumed or recovered.

    [:octicons-arrow-right-24: Resume a flow](../workflows/recovery.md)

-   :material-history: **Sessions**

    ---

    How runs are recorded and resumed.

    [:octicons-arrow-right-24: Read about sessions](../harness/sessions.md)

-   :material-shield-lock: **Workspaces and sandboxes**

    ---

    What each workspace kind and permission mode guarantees.

    [:octicons-arrow-right-24: Compare workspaces](../harness/workspaces.md)

-   :material-console: **CLI reference**

    ---

    Every command and flag.

    [:octicons-arrow-right-24: Look up a command](cli.md)

</div>
