# Owned delegate steps (checked flows and dashboard starts)

**Status: implemented (parts 1 to 4), 2026-12-13; part 5 (#1183), 2026-12-14.** Design record for
[#1172](https://github.com/Darshan2104/Garuda-openagent/issues/1172). Part 1
runs a `delegate` step with `mode: research` in a checked CLI flow; part 2 runs
one with `mode: edit` (`split-build-review`) there too; part 3 starts and
resumes a research flow from the dashboard; part 4 starts and resumes an
editing one from the dashboard.

## Problem and constraints

A `delegate` step runs a lead, parallel workers and an optional citer, each a
fresh harness session. Before this change every session ran in-process, so an
owned flow (a checked `garuda flow run --check` or a dashboard start) refused
the step with `flow.delegate_verification_unavailable`: nothing proved each
session's process tree closed before evidence was taken.

The owned path keeps the guarantees of the
[verification ownership design](2026-10-08-flow-verification-ownership-design.md)
and the [owned one-click starts design](2026-10-08-owned-one-click-flow-starts-design.md):
a step's worker tree is proved closed (Linux subreaper, ECHILD) before its
evidence; exactly two journal entries per attempt; one writer per workspace;
uncertain state is quarantined, never replayed. macOS keeps refusing checked
runs earlier with `flow.verification_unavailable`.

## Flag

`approvals.owned_delegate`, a boolean in the user `garuda.yaml`, off unless set
true. A project `garuda.yaml` may turn it off, never on
(`config.project_widening`), the same pattern as `approvals.parallel_edits`
and `approvals.signoff_steps`. With it off, or for any owned flow part 1 does
not cover, the engine refuses before the flow session, its lease or any step
exists, with the same code and message as before
(`FlowRunner._owned_delegate_gate`). The flag is not in `needed_settings`:
`research` and `split-build-review` still run from a terminal without it.

Part 1 admits exactly: a checked CLI flow (`verification_cli_checks` set, no
dashboard operation, no queued background admission, no run parent, no quota
recovery) whose delegate steps all have `mode: research`. A checked flow with a
`mode: edit` step refuses with the same code and a message naming the setting's
current scope.

## Sessions as owned workers

Each lead, worker, citer and repair session launches through the shared owned
launcher (`garuda.runtime.owned_role`), exactly as an owned role step does,
with three differences:

- **Its own capability.** The parent lends its workspace lease to each session
  with `lease.delegate("<flow>:<step>:<label>:<attempt>")`, revoked when that
  session returns. The launch id is `<step>:<label>` (`research:lead-1`,
  `research:r1-eu`, `research:citer`), so the closure, the launch record
  (`flow/launches/<step>:<label>-<attempt>.json`) and the capability all name
  the session. Capacity is drawn per session from the parent as for a role
  step; a capacity refusal happens before any worker starts and keeps the
  round's capacity wait.
- **Its scratch directory.** The session's working directory stays its empty
  scratch directory under the flow's private directory. The owned request marks
  it `delegate_session`; the parent's role control keeps the lent workspace as
  its authority but gives the worker the scratch directory as its lease
  workspace. `execute_owned_role` refuses a delegate session whose directory is
  not exactly its own scratch directory
  (`<flow>/delegate/<step>-<attempt>/<label>` for the launch `<step>:<label>`
  of that attempt: never the flow's receipts, evidence or another session's
  scratch), or that is not an ACP session without `no-edits`.
- **Its guardrail.** The forced ask-before-change mode, no `approvals.allow`,
  no approval handler (every ask is denied) and, for a worker, the approved
  `fetch` kind travel in the owned request (`approve_kinds`). The workspace
  manifest check before and after the step and the empty-scratch check are
  unchanged.

A session returns to the delegate loop only after its bound closure is
verified (`FlowRunner._closed_step` with the session's launch id). An unproved
closure stops the heartbeat (the lease stays quarantined) and the flow stops
`flow.cleanup_unproved` with the attempt's intent unsettled. A refusal before a
worker started (`prepare_owned_step`) is a failed session with the refusal's
code and no session, as an in-process harness's proved start refusal is.

## Evidence and journal: per attempt, closures per session

The journal still has exactly one intent and one receipt per attempt; sessions
never journal. The evidence boundary is also **per attempt**: one boundary,
taken after every session of the attempt closed and after the workspace
manifest check. A research attempt never writes the workspace, so its segment
records that (or catches a session that did, which also stops the step
`flow.no_edits_changed`).

Closures are **per session**. The receipt adds `closures`: one entry per
launched session, `{label, session_id, closure}` (and `interrupted: true` for
a session closed under a signal). Coverage (`_evidence_coverage`) verifies
every entry against the parent's ownership snapshot and binds every member to
its own session's closure: the closure's label is the member's label, and the
label's kind (`lead-<k>`, `r<k>-<task>`, `citer`, each with its repair) names
the member's role. A member reused from an earlier attempt must name an earlier
attempt of the same step whose receipt holds that session's closure under the
same label (or its repair's), following that attempt's own reuse. A member
without a session is accepted only as a failed one with no outputs (a session
refused before it started); a forged or emptied session id is refused. A lead's or citer's typed refusal and
`flow.tasks_invalid` are resumable checked stops like a plain step's.

## Interrupts, resume and crashes

- **SIGTERM or Ctrl-C.** Each running session's owned worker closes its tree and
  reports a cancelled closure; each session whose closure is proved has its
  step-session record settled `cancelled` (as a plain owned step's is), whether
  or not the attempt then settles. When every session the attempt launched has a
  proved closure, the attempt settles as a stopped `flow.interrupted` receipt
  with its closures and boundary; the flow records its resume checkpoint and
  `garuda flow resume` runs a new attempt, which reuses the settled lead turns
  and workers from the progress file (same context digest) and runs only what
  is missing. If any session's closure is unproved, the cancellation stands,
  the intent stays unsettled and the flow is never resumed past it
  (`flow.interrupted_unsettled`).
- **A crash of the flow's process.** A delegate attempt has several owned
  sessions and no single launch record, so crash continuation
  (`garuda.flows.crash.prove`) refuses it explicitly: it stays quarantined and
  `flow resume` says so. `_settle_crashed` refuses a delegate step as well.
- **Resume admission.** A resume re-reads the flag: turned off since the run,
  the resume refuses before its lease.

## Where the checks run

Unchanged: after every step, under the same lease, on the final candidate
(`_finalize_verification`). In edit mode (part 2) the combined patch is applied
inside the step, so the checks run after the combine, on the combined result.

## Part 2: edit mode, checked from the CLI

The gate admits an editing delegate step on the same terms (a checked CLI flow
with the flag on; `approvals.parallel_edits` is still needed and still checked
first, at load). `run_edit` launches each session through the same owned
wrapper as research mode:

- **Sessions.** Every lead, worker and repair session is an owned worker with
  its role's own plan (permissions, harness mode, `approvals.allow`; no
  approval handler, so an ask the role does not approve is denied), borrowing
  the flow's lease through its own capability, revoked on every exit. Its
  directory is its own copy, `<flow>/copies/<32 hex>/work`, which the attempt's
  progress file records for that session (`copy` row: label, attempt, name)
  before the copy exists; `execute_owned_role` accepts the copy only when that
  record names it. A session's closure is verified before its reply is read or
  its copy captured.
- **One writer.** Sessions write only their copies. The combine stays the
  parent's own work under the flow's mutating lease: proved
  (`prove_combination`), then one `combine: applying` record, one
  `apply_combination`, one `combine: applied` record (`garuda.flows.combine`,
  unchanged, including `CombinePartial`).
- **Evidence.** Still one intent, one receipt and one evidence boundary per
  attempt; the boundary is taken after the apply, so its segment and the
  flow's checks cover the combined change. The receipt adds `closures` as in
  research mode, and coverage binds them to the members the same way.
- **Interrupts.** A provably closed interrupt while the sessions run settles
  as `flow.interrupted` with `combine.status: not_applied`; a resume reuses the
  settled lead turns and the done workers whose stored patches prove again. A
  cancellation after the sessions settled (the workspace check, the proof, the
  apply) leaves the intent without a receipt (`flow.interrupted_unsettled` on
  resume), and `flow.delegate_combine_recorded` refuses any later attempt
  after `applying`. A failure to publish the boundary after the apply stops the
  heartbeat and leaves the intent without a receipt: quarantined, never rerun.
  A crashed attempt is never continued (as in part 1).
- **Review rounds.** The review loop is unchanged: each round runs `run_edit`
  again (all owned sessions), the reviewer is an ordinary owned step, its
  approval is bound to the round's `packet_digest`, a workspace that moved
  after the combine is `flow.review_stale_candidate`, and the reviewer must be
  independent of the lead and the worker (`flow.review_not_independent`). A
  checked resume additionally refuses a workspace changed between steps.

## Part 3: dashboard starts

**Admission.** `FlowRunner._owned_delegate_gate` also admits a dashboard flow
(`owned_flow`: an operation binding, not a run parent or a queued background
run), checked or not, start or owned resume, with the flag on and only
`mode: research`. A quota recovery continuation, a run parent and a queued
background run still refuse with today's code and message, and so does
everything with the flag off. The authority (`flow_authority`) admits the same
shape: with the flag on, a research delegate step's lead, worker and citer
roles are scoped against the dashboard ceiling like any role and listed in the
envelope's `steps` (`delegate: {part, mode}`), and the envelope carries
`flow.owned_delegate: true`, so the setting is part of the start's authority
digest. With the flag off the blocker (and every envelope) is byte-for-byte
today's; `mode: edit` is blocked with the engine's code and its own message.
The Flows page and a read-only dashboard read the same authority.

**Approvals.** The dashboard's approval broker is never attached to a delegate
session: as from a terminal, the lead's and citer's asks and a worker's asks
outside public fetches are denied and recorded. The guardrail, not a person,
decides; the dashboard ceiling still bounds each role's configured permission.

**Closure binding.** A scratch directory has no admitted identity, so an owned
delegate session's request and closure bind three things:

- `workspace_identity`: the workspace its capability lends (the flow's lease
  workspace; for a dashboard flow the operation's admitted workspace or its
  execution worktree), the same field a role step's closure carries. The
  launch passes the operation's identity, so preparation refuses
  `flow.workspace_changed` before any worker starts when the workspace was
  replaced; the worker re-checks it before activation.
- `session_workspace_identity`: the session's scratch directory, checked by
  the worker before activation and by the parent against the scratch it made.
  It must differ from the lent workspace's.
- `operation_id`: the dashboard operation (start or owned resume) the session
  ran under; absent for a CLI flow.

The parent (`FlowRunner._closed_step` with `_delegate_binding`) refuses a
closure whose `workspace_identity` is not the operation's (for a CLI flow, the
flow workspace's current identity), whose scratch identity is missing,
malformed, equal to the workspace's or not the scratch it made, or whose
`operation_id` is another operation's or missing. As for any unproved closure,
the heartbeat stops, the lease stays quarantined and the flow is quarantined
(`flow.cleanup_unproved`) with the intent unsettled; the start operation stays
quarantined and no resume is admitted. The receipt's `closures` keep both new
fields, so evidence coverage re-verifies them for a checked dashboard flow.
`parent_owner` (the lease epoch) already separates a start from the resume
that superseded it; `operation_id` names the operation directly.

**Stop, resume and crash.** Stopping the dashboard cancels the operation:
when every launched session's closure is proved, the attempt settles as
`flow.interrupted` (for a flow without checks too, as for a dashboard role
step), and its message names the dashboard's Resume. The owned resume runs a
new attempt that reuses the settled lead turns and workers; its sessions name
the resume operation. If the flag was turned off since, the recompiled start no
longer matches and the resume refuses before its lease. A dashboard that died
mid-attempt is never continued: the owned resume's crash proof refuses a
delegate attempt (part 1's `crash.prove` refusal), read-only, before any
operation is recorded.

**What the dashboard shows.** Each owned session records `flow_step` with its
launch id (`research:lead-1`, `research:r1-eu`), so while it runs the Overview
nests it under its flow and the Sessions list names its step; the session page
draws the attempt's rounds, workers and lead sessions from the receipt as for
a terminal run.

## Part 4: dashboard starts of edit mode

**Admission.** With `approvals.owned_delegate: true` and
`approvals.parallel_edits: true`, `FlowRunner._owned_delegate_gate` admits a
dashboard flow start or owned resume of a `mode: edit` step too, checked or not.
`flow_authority` (`authority._delegate_scope`) admits the same shape: the lead
and worker roles are scoped against the dashboard ceiling (`no_edits: false`,
`delegate: {part, mode: "edit"}`), the step's `review.by` reviewer is scoped as
any reviewed step's, and the envelope carries `flow.owned_delegate: true` and
`flow.parallel_edits: true`, so turning either off after a preview changes the
authority digest and the start or resume refuses. `approvals.parallel_edits`
stays required exactly as from a terminal: loading the configuration refuses the
flow (`config.parallel_edits_disabled`), the authority refuses on its own with
`flow.parallel_edits_disabled`, and so does the engine's gate. With
`approvals.owned_delegate` off every refusal is part 3's, byte for byte. A
quota recovery continuation, a run parent and a queued background run still
refuse. The dashboard preview's readiness checks the reviewer's independence
against the lead and the worker, as the engine does (it used to fail on a
reviewed step without a `role`).

**Isolation.** A dashboard flow always runs in the shared checkout (a
non-shared `isolation` is refused before admission, and the flow service passes
`shared`), so the combine applies into the operation's admitted workspace.
Before `combine: applying` the parent re-checks the admitted identity
(`FlowRunner._validate_operation_workspace`): a workspace replaced at the same
path since admission, even with the same content, stops the step with
`flow.workspace_changed`, recorded as a refused combine, with nothing applied.
The stale-base check compares content only, so it alone would not catch this.

**Closure binding.** An edit session's directory is its copy
`<flow>/copies/<32 hex>/work`. Its closure binds the lent workspace
(`workspace_identity`, the operation's), the operation (`operation_id`) and
`session_workspace_identity`, which the parent requires to be the identity of
the copy the attempt's progress file last recorded for that session's label
(`_EditDelegate._session_directory`), and that copy must be the directory the
session ran in. Another session's copy, another attempt's copy, the workspace
itself, another operation or none quarantines the flow
(`flow.cleanup_unproved`) with nothing applied, the intent unsettled and no
resume admitted.

**Stop, resume and crash.** A stop of the dashboard while sessions run, with
every launched session's closure proved, settles the attempt as
`flow.interrupted` with `combine: not_applied`; its message names the
dashboard's Resume (and "under the original checks" only for a checked flow).
The owned resume runs a new attempt that reuses the settled lead turns and the
done workers whose stored patches prove again; its sessions name the resume
operation. A stop during the combine (after `combine: applying`) leaves the
intent without a receipt: never replayed, and the owned resume refuses. A
crashed dashboard's attempt is never continued (`crash.prove`).

**Journal and evidence.** Exactly two journal entries per attempt (intent and
receipt). With checks, the attempt's one evidence boundary is taken after the
combine, so the flow's checks and the reviewer's packet see the combined
change; the reviewer keeps `packet_digest` binding, independence and the
stale-candidate refusal.

**Approvals and UI.** No approval broker is attached to a delegate session:
asks outside a role's `approvals.allow` are denied, as from a terminal. Each
session records `flow_step` (`build:lead-1`, `build:r1-api`), so the Overview
nests it under its flow. The session page's delegate attempt shows its mode
and its combine: applied (files changed), refused (Garuda's code and message)
or not applied (why).

**Not covered by part 4.** A running worker can still write into a sibling's
copy or the progress file (separation, not confinement). Part 5 locks each copy
to its own session, behind a setting.

## Part 5: each copy locked to its own session (#1183)

**Status: implemented, 2026-12-14**, for
[#1183](https://github.com/Darshan2104/Garuda-openagent/issues/1183).

**Gaps closed.** Under parts 2 to 4 (a) a live sibling could write into another
worker's copy between that worker's closure proof and its capture; (b) any
session could append rows to the progress file, which a resume trusted and
`_session_directory` read, so a forged `copy` row quarantined a sibling (a denial
of service, fail-safe); (c) a progress file padded past 4 MiB read as missing
records, with the same effect.

**Setting.** `approvals.confined_copies`, a user-only boolean, off unless set; a
project may turn it off, never on (`config.project_widening`), like
`owned_delegate` and `parallel_edits`. It applies to an owned editing delegate
step (admitted by `_owned_delegate_gate`: a checked CLI flow or a dashboard start
or owned resume). With it off nothing changes: no field in a request, row or
receipt, and every path is byte for byte part 4's. A terminal run without
`--check` (in-process sessions) is not affected.

**Mechanism: two locks.** Measured on dev1 (Ubuntu 24.04 userland in an LXD
container, kernel 5.15): `/sys/kernel/security/lsm` lists `landlock`, the ABI
probe (`landlock_create_ruleset(NULL, 0, VERSION)`) answers 1, and unprivileged
user, mount and PID namespaces work (`kernel.unprivileged_userns_clone=1`; the
kernel predates AppArmor's userns restriction). The first version used Landlock
alone. An independent review of #1187 showed that this is not enough on ABI 1:
it does not cover `truncate` (before ABI 3), `chmod`, `utime`, `chown` or
extended attributes, unix-socket `connect` or signals. A session could therefore
empty and `chmod` a live sibling's file or the real workspace README, undo a
freeze with `chmod u+w`, plant hooks in `~/.claude/settings.json` that later
unconfined sessions run, or ask a same-uid service to write for it
(`systemd-run --user`, a tmux or ssh-agent socket, the Docker socket, a running
dashboard whose token sits in its `/proc/<pid>/environ`). So each session now
runs behind two locks, both applied by the launcher before the harness starts:

1. *Namespaces* (the mount layer, which covers every write). The launcher
   `unshare`s a user, mount and PID namespace, mapping the uid and gid to
   themselves (so `HOME`, file ownership and the harness's login are unchanged;
   the network is shared). It clones its own holder (`open_tree`), remounts every
   mount read-only (keeping each mount's locked flags), hides what the session
   must not see, then attaches the holder back writable. Every write outside the
   holder, including `truncate`, `chmod`, `utime`, `chown`, xattrs, `mkdir`,
   `symlink`, `rmdir`, `mkfifo`, a hard link and a rename, fails with `EROFS`.
   Hidden behind an empty read-only tmpfs: the copies directory (every other
   copy; only its own holder is attached back), the sessions root (every flow's
   records and the progress file), the lease and quota-recovery roots,
   `/run/user/<uid>` (session bus, systemd user manager, keyring, gpg and other
   agents) and screen's socket directory. Every unix socket found two levels
   down in `/run`, `/tmp`, `/var/tmp` and `HOME`, the Docker socket, and every
   socket an environment variable names are covered by `/dev/null`. Variables
   naming a same-uid service (`SSH_AUTH_SOCK`, `DBUS_SESSION_BUS_ADDRESS`,
   `XDG_RUNTIME_DIR`, `TMUX`, `STY`, `DISPLAY`, `DOCKER_HOST`,
   `GARUDA_WEB_TOKEN`, ...) are unset. The namespace's first process mounts its
   own `/proc`, so no outside process can be signalled (`ESRCH`), traced or read
   through `/proc`, and passes signals to the harness and its exit code back.
   A seccomp filter refuses every new unix-domain socket (`socket(AF_UNIX)`
   fails with `EACCES`), which also closes abstract sockets and any socket the
   sweep missed. It also refuses datagram sockets and `io_uring`, so neither
   can be used to reach a socket without the `socket(AF_UNIX)` call the filter
   first watched; it is not only `socket()` that is filtered. Pipes still work.
2. *Landlock* on top, as before: writes only beneath the holder, the state
   directories and `/dev/null`. With `no_new_privs` and no capability left after
   `exec` (the harness is not uid 0 in its namespace), the harness cannot mount,
   unmount or remount anything, and Landlock refuses mount changes outright.

Why namespaces now, though part 5 first avoided them: the earlier concern
(`/proc/<pid>/root` of another process reaching outside a mount namespace) is
gone with the PID namespace and its own `/proc`; the subreaper's accounting is
unchanged because the namespace's processes are still descendants of the owned
worker, and the launcher (the process the worker started) stays the group leader
and waits for the namespace's first process. Overlayfs would have given the
harness a writable view of its state, but it refuses the container's idmapped
root (`EINVAL`), so state directories are built from bind mounts instead.

**Harness state.** In a harness state directory
(`garuda.runtime.copy_confinement.HARNESS_STATE`) every existing entry where the
harness keeps state is covered by a private, empty one of the same kind (a
directory or a file) in the holder (`<holder>/state/<n>/...`); the rest of the
directory stays the real one, read-only and live. For Claude Code the private
entries of `~/.claude` are `sessions`, `projects`, `session-env`,
`shell-snapshots`, `todos`, `tasks`, `plans`, `backups`, `cache`, `statsig`,
`telemetry`, `debug`, `file-history`, `paste-cache`, `ide` and `history.jsonl`,
and `~/.cache/claude-cli-nodejs` is wholly private; `.credentials.json`,
`settings*.json`, `CLAUDE.md`, `hooks`, `commands`, `agents`, `skills` and
`plugins` stay read-only, and no new entry can be made in `~/.claude`. For
Codex every existing entry of `~/.codex` but `auth.json`, `config.toml`,
`AGENTS.md`, `prompts`, `rules` and `skills` is private. Anything a session
writes there is its own, never reaches the user's real directories, and is
deleted with its holder. Measured with `strace` through `claude-agent-acp`
(initialize and `session/new`): inside, it works; it tries and is refused
(`EROFS`) a lock in `plugins/store` and the `~/.claude.json` lock directory, and
a few `socket(AF_UNIX)` calls (`EACCES`), and carries on (the filter has grown
since this measurement). `codex-acp` starts the
same way inside (on dev1 it is not logged in, so `session/new` asks for
authentication both inside and outside). A state directory overlapping the
sessions root or the workspace, in either direction (one inside the other, or
the same), refuses the flow.

*The login must stay read-only and live, never copied.* A first version of
this lock replaced all of `~/.claude` with a private directory and bound the
login file back into it. That pinned the file's inode, so a login another
process refreshed (by writing a new file) was not seen, and it let the harness
take its refresh lock in the private directory and refresh its OAuth token,
then fail to save the new one (`EROFS` on `.credentials.json`). OAuth refresh
tokens rotate, so a refresh that cannot be saved leaves the stored login stale;
during this work Claude Code on dev1 ended up logged out. The design above keeps
the real `~/.claude` (and its lock) read-only: a session whose access token has
expired cannot take the refresh lock, so it does not refresh, and fails with
`Authentication required` instead of spending the user's refresh token.

This relies on the installed Claude Code taking `~/.claude/.oauth_refresh.lock`
before it refreshes. That lock sits in the read-only `~/.claude`. It held for
Claude Code 2.1.330, but a later version could change it, so a Claude Code
upgrade needs this checked again.

Codex has no such lock file. Inside the confinement its token refresh URL is
forced to an unreachable address, so a confined Codex can never spend its
refresh token. A confined Codex whose token has expired fails to authenticate.

**Refreshing the login outside the lock (#1190).** `_EditDelegate._call` awaits
`login_refresh.refresh` just before each confined launch (after any wait for a
round slot). It runs the harness's own command from `login_refresh.json`; Garuda
never reads the expiry or writes the login. Measured with Claude Code 2.1.330 in
a namespace with no network, a scratch `HOME`, a fake login and a fake token
endpoint:

| Command | Login with over 5 minutes left | Near or past expiry | Token answer after 6 to 25 seconds |
|---|---|---|---|
| `claude auth status` | no token request | refreshes | exits after about 5 to 8 seconds, the new login **lost** |
| `claude -p /usage` | no token request | refreshes, no model request | waits, the new login saved |

So `claude -p /usage` is used. Four at once made one token request (Claude Code's
own lock), and the login file is replaced, not rewritten in place. With
`~/.claude` read-only, as inside the lock, an expired login made no token request.
Claude Code gives up on a token answer after 30 seconds; one that comes later is
lost, as in any Claude Code session.

`/usage` is a documented command, but the refresh is a side effect of it, not a
documented contract, so a Claude Code upgrade needs this checked again. A CLI that
did not know the command would send the text to a model, so Garuda requires 2.1.330
or later and names a model that does not exist.

The command is never killed: a refresh stopped between the answer and the save
loses the login. It runs in its own session, and after 120 seconds Garuda stops
waiting, leaves it running and starts no second one beside it. Within a process one
run is shared, and reused for 60 seconds. A failed refresh does not stop the launch,
since the access token may still be good.

Codex 0.171.0 has no command here. It saves its login atomically under a lock, but
its source says that network requests never hold that lock, so two processes can
spend the same rotating refresh token. Its documentation names only a model run as
the way to refresh, and says not to share one login between concurrent jobs.

A session the harness refuses for its login fails with `harness.login_expired`,
which names the login command. The step stops `flow.step_failed`, so a resume keeps
the finished workers.

**Where it is applied.** `_EditDelegate.session` builds the spec
(`session_spec`: version 2, its holder as the only write root, the state
directories with their read-only entries, the hidden paths, `/dev/null`, its
`tmp`) and passes it in the launch (`StepLaunch.confine`); the owned request
carries it (so the request digest binds it). `execute_owned_role` binds the
session to its copy from that spec (`_confined_copy`), never from the progress
file, and refuses a spec that does not name the session's own holder under
`<flow>/copies` (`valid_spec`: exactly the holder as write root, the copies
directory hidden, no state directory inside or around the holder, no extra key).
The role worker refuses a spec on anything but a delegate session and otherwise
sets it (`role_worker._confined`); `AcpProcess.launch` starts every ACP harness
of that session through the launcher `python -I -c ... copy_confinement.main`
with the path of the spec file, which is kept outside the holder. A launcher that cannot apply any part writes
`flow.copy_confinement_unavailable` to stderr and exits 126 without starting the
harness: the session fails, never runs unconfined.

A relaunch on the same holder (a harness restarted within one session) rebuilds
the holder's `state` directory from scratch and never follows a symlink: a
session could have planted one in its own holder. The spec file is kept outside
the holder, where the session cannot write or replace it.

**Unavailable.** With the setting on, `FlowRunner._confined_copies_gate` (after
`_owned_delegate_gate` admits the flow, before its session, lease or any step)
refuses `flow.copy_confinement_unavailable` when the kernel is not Linux
(`uname`, not `sys.platform`), offers no Landlock, the machine is not x86_64 or
aarch64 (the seccomp filter's architectures), unprivileged user namespaces fail,
or a known harness's state directory overlaps the sessions root or the
workspace. The namespace check is real: a child process (`_probe`) creates the
namespaces, remounts every mount read-only, mounts a tmpfs and, in a new PID
namespace, a `/proc`; any failure (a sysctl such as
`kernel.unprivileged_userns_clone=0` or `user.max_user_namespaces=0`, AppArmor's
`apparmor_restrict_unprivileged_userns` on Ubuntu 23.10 and later, a container
that forbids it) is the refusal's reason. The dashboard authority
(`authority._delegate_scope`) blocks with the same code, and while the setting
is on its envelope carries `flow.confined_copies: true`, so the start's digest
binds it and a start or resume after it changed refuses.

**Freeze before capture.** Once a session's closure is proved (all its
processes gone), Garuda removes every write bit beneath its copy (`freeze`) and
takes the copy's digest at once (`copy_digest`: every entry's name, type, mode,
content and symlink target, `.git` included). The capture recomputes it first: a
copy changed since the freeze is not captured (`combine.copy_changed`, the
worker fails and nothing is applied). The frozen copy is kept until the combine,
which checks every captured copy's digest again (`_check_frozen`). No session
can reach another copy at all (hidden), so the freeze and the digest are a
second check against writers outside any session.

`freeze` and `copy_digest`, at the freeze and again at the capture, enforce the
snapshot's size and file-count limits. A copy that exceeds them is refused
without its content being read, so a session cannot make Garuda read an
unbounded tree. Only a run with the setting
on gives the owner write access back to delete a frozen copy; with it off
removal is part 4's `rmtree`, unchanged.

**Garuda-only progress.** No session can see the progress file (the sessions
root is hidden), and nothing about a confined launch reads it: the owned worker
binds the session to its copy from the request's spec, and `_session_directory`
takes the copy Garuda made for the label from its own memory. Each record Garuda
writes carries `seal`, the next link of a SHA-256 chain that starts from the
flow, step and attempt; the receipt carries the last link (`progress_seal`) and
`confined_copies: true`. A done worker's record also carries its frozen copy's
digest (`patch.copy_digest`). A resume reuses an earlier attempt's records only
when every one carries the next link and the last is the receipt's; otherwise (a
record appended, edited, reordered or lost to padding, or an attempt without
seals) nothing is reused and the step runs again, never a stop. So the DoS of
#1183's comment is gone, not merely made non-fatal: a session cannot write or
pad the file, and a row or padding written by anything else is ignored (a file
padded to 17 MiB no longer stops a later sibling's launch).

**What remains.** Reads are not restricted: a session can read anything the
user can (other repositories, `~/.ssh` keys, `~/.garuda.env`, a dashboard URL a
log file kept). The network (TCP and UDP, including a dashboard or other
service on localhost) is not restricted either; a local service that trusts any
local TCP client is reachable.

A confined session can fill the disk or the inodes from its own holder. The
lock bounds where it writes, not how much.

A worker's in-scope output can later run unconfined, through the flow's checks
or later sessions. A `conftest.py` is one example. Another is a
`.claude/settings.json` with hooks, if the task's paths include `.claude/`.
Reviewers and checks should treat such files as code.

`/dev/fuse` and `/sys/kernel/debug/tracing` remain read-write mounts. Only
Landlock protects them.

The harness login is read-only inside, and is refreshed only before a session
starts. Claude Code refreshes only in the last five minutes, so a login with six
minutes left is not refreshed and expires during a longer session, unless a
later session's start refreshes it meanwhile. That session fails with
`harness.login_expired`. The Claude side depends on the Claude Code version, as
described above.

A unix socket passed in as an open descriptor would still work, but the
launcher passes none (the ACP pipes only). The holder's own `state` directory is
the session's to write, and Garuda never reads it.

**Invariants kept.** Exactly two journal entries per attempt; one evidence
boundary, after the combine; the combine proved, recorded `applying`, applied
once, recorded `applied`; review `packet_digest` binding, stale-candidate refusal
and independence are unchanged.
