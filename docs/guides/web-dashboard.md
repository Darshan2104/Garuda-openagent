# Web dashboard

`garuda web` serves a local dashboard in your browser for watching runs and flows, answering approvals, starting work and chatting with an agent.

This guide starts with a short tour, then walks through each page and what it
shows, then documents the HTTP API and safety model for anyone scripting
against it.

## What you can do in the dashboard

<div class="grid cards" markdown>

-   :material-eye-outline: **See what is happening**

    ---

    What needs you, what is running and what finished last, on one page.

    [:octicons-arrow-right-24: Home](#home)

-   :material-play-circle-outline: **Start and resume flows**

    ---

    Pick a flow, preview it, start it, and resume it after a stop.

    [:octicons-arrow-right-24: Flows](#flows)

-   :material-package-variant-closed: **Run a packaged starter**

    ---

    Plan a change, build and review, or ask a role a question.

    [:octicons-arrow-right-24: Starters](#starters)

-   :material-chart-timeline-variant: **Inspect a run**

    ---

    The result first, then the timeline, the files, the flow picture and the details.

    [:octicons-arrow-right-24: A run's page](#a-runs-page)

-   :material-format-list-checks: **Follow and control runs**

    ---

    Every run in one list: what is working, what waits, what failed, and Stop.

    [:octicons-arrow-right-24: Activity](#activity)

-   :material-shield-check-outline: **Answer approvals**

    ---

    Allow or deny every waiting request from one inbox.

    [:octicons-arrow-right-24: Approvals](#approvals)

-   :material-chat-outline: **Chat with an agent**

    ---

    Talk to the native agent, or to a logged-in harness such as Claude Code.

    [:octicons-arrow-right-24: Chat](#chat)

-   :material-cash-multiple: **Check usage and cost**

    ---

    Totals and breakdowns from the usage ledger, with CSV or JSON export.

    [:octicons-arrow-right-24: Usage](#usage)

-   :material-connection: **Check setup and logins**

    ---

    Roles, flows and agents, and whether each harness is installed and logged in.

    [:octicons-arrow-right-24: Providers](#providers)

</div>

More: [Setup](#setup) shows where each configuration value came from,
[Runtimes](#runtimes) handles handoffs, recovery and
[logging in to a harness](#log-in-to-a-runtime), and the
[HTTP API](#http-api) is for scripts.

## Before you start

- Garuda is installed ([Install and first run](getting-started.md)).
- Flows and role runs need roles in your `garuda.yaml`.
- Chat needs one of: a provider API key, a local model alias with an
  `api_base`, or a logged-in external harness
  ([Chat on a runtime](#chat-on-a-runtime)).
- Starting flows, background runs and worktrees from the browser works on
  Linux. On macOS the dashboard shows the command to copy into a terminal.

## Your first five minutes

<div class="gd-steps" markdown>

1.  **Start it read-only**

    ```bash
    garuda web --read-only
    ```

    The command prints a URL with a one-time token
    (`http://127.0.0.1:8787/#t=…`) and opens your browser. Open that exact
    URL. Read-only mode shows everything and changes nothing.

2.  **Read Home**

    The landing page says in one sentence what is working and what needs you.
    Below it are the things you can do now, each with its button, then the
    running flows, today's figures and what finished last.

3.  **Open one run**

    Choose **Activity** and click a row. The page starts with what came out of
    the run and what you can do next. The timeline under it shows what the agent
    did; files and the technical records have their own tabs.

4.  **Check your logins**

    **Connections** shows which subscriptions are logged in, and logs you in
    or out of each one (in write mode).

5.  **Restart in write mode to act**

    Press Ctrl-C to stop the dashboard; it prints `Garuda dashboard stopped.`
    Then start it with a workspace it may use:

    ```bash
    garuda web --allow-workspace . --max-permission smart
    ```

    Now **Approvals** has Allow and Deny, **Chat** is available, and
    **Start** takes a task and starts a flow on Linux (elsewhere it copies the
    `garuda flow run` command). See [Start](#start).

</div>

!!! abstract "At a glance"
    - Binds to loopback only, generates a capability token, validates `Host`
      and `Origin`, and emits no CORS headers.
    - `--read-only` shows everything but changes nothing: no conversations,
      Stop, Allow or Deny buttons, handoffs or recovery.
    - The dashboard's controls don't turn a local or tmux workspace into
      confinement. Use Docker for untrusted code.

## Start the dashboard

=== "Watch only"

    ```bash
    garuda web --read-only
    ```

=== "Watch, control and chat"

    ```bash
    garuda web --allow-workspace . --max-permission smart
    ```

    Repeat `--allow-workspace` for more directories. A browser request picks a
    directory by its allowlist index, never by a typed path, and may ask for
    the `--max-permission` posture or a stricter one. It may likewise ask for
    the `--web-workspace-kind` workspace or a more confined one, never a less
    confined one.

`garuda dashboard` is the same command. There is no `--host`: the dashboard
always binds to `127.0.0.1`. If the port you asked for (`--port`, default
`8787`) is busy, it takes the next free one, up to 9 ports higher, and the
printed link carries the port it actually bound.

??? question "How do I reach the dashboard from another machine?"
    Start it with `--no-browser` and forward the port in the printed link to
    the same port number locally (for example
    `ssh -L 8788:127.0.0.1:8788 HOST` when it printed `8788`; the `Host`
    check accepts only the dashboard's own port), then open the printed link
    locally.

The command prints a URL with a one-time token (`http://127.0.0.1:8787/#t=…`);
open that exact URL. It opens on **Home**. Right after it starts listening,
the dashboard reads every session record and runs the harness discovery
Home's own requests would run, in the background (it never delays startup,
and stops on shutdown), so the first page is fast. Press Ctrl-C (or send it
SIGTERM, as `kill` and service managers do) to stop it: the
dashboard finishes the flow and chat operations it owns, prints
`Garuda dashboard stopped.` and exits 0. Pasting the link into a tab that is
already open works too: the dashboard takes the token, removes it from the
address bar and history, and reloads its data. If the dashboard restarted (a new
token), every page shows **This dashboard was restarted or the link expired**; a
tab that never had a token shows **This dashboard needs its link — open the one
printed by garuda web**. Both have a field to paste the link into; it returns to
the page you were on.

| Flag | Default | Use |
|---|---|---|
| `--read-only` | off | Serve without any control or conversation |
| `--allow-workspace DIR` | current directory | A directory conversations and starter previews may use; repeatable, also in read-only mode |
| `--max-permission` | `smart` | Loosest posture a browser request may ask for, including any subagents it starts and every step of a flow started here (a role with `permissions: auto`, such as an OpenCode role, needs `auto`) |
| `--allow-agent NAME` | any you define | An agent a request may select by name; repeatable |
| `--web-model` | your bindings | Default model for conversations; a model named here is used exactly, the built-in default's own string included |
| `--web-agent` | `build` | Default agent for conversations |
| `--web-workspace-kind` | `local` | Least confined workspace kind a conversation runs in. A request may ask for this kind or a more confined one: `sandbox` or `docker` from `local` or `tmux`, `docker` from `sandbox`. `remote` is accepted only when it is this kind. Anything else is refused (400) |
| `--agents-dir DIR` | project directories | Read agents from another directory |
| `--sessions-dir DIR` | configured root | Read sessions from another store |
| `--port` | `8787` | Port to listen on; when it is busy, the next free one (up to 9 higher), which the printed link names |
| `--no-browser` | off | Don't open a browser automatically |

## What you can do here

| To | Go to | Needs |
|---|---|---|
| Start something, step by step | **Start**: describe the task, pick who does it, fix what is missing, press **Start** | Write mode on Linux; elsewhere **Copy command** |
| Log in to or out of a subscription | **Connections** | Write mode |
| Start a flow with checks and sources | **Flows**, pick the flow, fill **Task**, **Preview**, then **Start flow** | Write mode on Linux; elsewhere **Copy** the `garuda flow run` command |
| Run a task as a role, or ask a role a question | **Starters** → **Run a task as a chosen role** (**Start run**) or **Ask a configured role a question** (**Ask role**) | Write mode on Linux; elsewhere copy the command |
| Answer an approval | **Approvals** (the count in the top bar), or the operation panel on the run's page | Write mode |
| Resume a stopped dashboard flow | The flow's page → **Resume** | Write mode, the dashboard that started it ([Resume a dashboard flow](#resume-a-dashboard-flow)) |
| Stop a background session | **Activity** → the run → **Stop** | Write mode; a foreground flow or run started here has no Stop, only stopping the dashboard ends it |
| Talk to an agent | **Chat** | Write mode, and a model key, a local model alias with `api_base`, or a logged-in external harness picked under **Runtimes** in the Model picker ([Chat on a runtime](#chat-on-a-runtime)) |
| Hand a session off or recover one | **Runtimes** | Write mode for prepare and recovery |
| Watch runs, usage and setup | **Home**, **Activity**, **Usage**, **Setup**, **Providers** | Also read-only |

A flow started here runs its steps on the harnesses its roles name (Claude
Code, Codex, OpenCode and so on), so install and log in to them first
([Vendor setup](external-harnesses.md#vendor-setup)); **Connections** shows
whether each is logged in.

## Pages

The top bar has five places. Start and Connections each have one page that
covers the usual case and links to detailed pages; on those, and in Activity, a
small switch at the top moves between the pages of the place. On a phone the places are a bar at the
bottom of the screen.

| Place | Page | Route | What it's for |
|---|---|---|---|
| Home | Home | `#/` (also `#/overview`) | The landing page: what needs you with its button, what is running, today's figures and what finished last |
| Start | Start | `#/start`, `#/start?flow=<name>&workspace=N` | Describe a task, pick who does it, see what is missing, start it or copy the command ([Start](#start)) |
| Start | Flows | `#/flows`, `#/flows/<name>?workspace=N` | Every flow you can run (yours, the project's, the packaged examples): its pipeline, readiness, a preview, and an owned Linux start in write mode |
| Start | Starters | `#/starters`, `#/starters/<id>` | Five packaged journeys, configured readiness, preview/copy, and owned Linux flow starts in write mode |
| Start | Chat | `#/chat` | A conversation with the native agent or a logged-in external harness (not in `--read-only`) |
| Activity | Activity | `#/activity` (also `#/sessions`) | Every run in one list: what it is, how it ended, what waits for you |
| Activity | Numbers | `#/runs` | Charts, totals and a full table over the same runs |
| Activity | One run | `#/sessions/<id>`, `#/runs/<id>` | The result, the next action, the timeline, the flow picture, files and details |
| Usage | Usage | `#/usage` | What you used, what it cost and how close a limit is; every table and the CSV or JSON export under Details |
| Connections | Connections | `#/connections` | Every subscription: logged in or not, log in, log out, limits, install steps ([Connections](#connections)) |
| Connections | Setup | `#/setup` | Roles, flows, agents, where each value came from, diagnostics |
| Connections | Providers | `#/providers` | Each harness and API provider: install, login, limits |
| Connections | Runtimes | `#/runtimes` | Runtime health, handoffs and recovery |
| (top bar) | Approvals | `#/inbox` | Every waiting approval; Allow or Deny |

Every link to the old Runs and Sessions pages, to one run or to one turn still opens
the same thing.

## Finding your way

**Activity** is the one list of runs. A switch at its top changes between the
**List** and the **Numbers** over the same runs. Every row opens the run's page.

**Approvals** is a button in the top bar of every page. It shows how many
requests wait for you, or **No approvals**; when the last check failed it says
only **Approvals**, because the number is not known. Press it to read and answer
the requests without leaving the page: **Allow** and **Deny** work as they do on
the [Approvals](#approvals) page, which the panel links to. The count is a
read-only poll of `/api/inbox` every 20 seconds and pauses while the browser tab
is hidden.

**Search** (`Cmd+K` on a Mac, `Ctrl+K` elsewhere, or the button) jumps to a
page, a flow or a run. Type part of a name or a task, move with the arrow keys
and press `Enter`; `Esc` closes it. It also knows pages by other words, such as
"cost" for Usage and "login" for Connections. Runs are searched among all your
sessions, not only recent ones; flows are those of the workspaces this dashboard
may use (the first six). If flows or runs cannot be loaded, that part says so and
offers **Try again**, and the rest keeps working.

The **?** button lists the keyboard shortcuts and says whether this dashboard may
change anything, its version and its port.

If the dashboard stops answering, one banner says **Can't reach the
dashboard — is `garuda web` still running? Retrying…** and retries with a
growing gap (at most 30 seconds); when the dashboard answers, the banner goes
away and the page reloads its data. Coming back to the tab (focusing the window,
showing the tab again, or the network coming back) and **Retry now** check at
once instead of waiting out that gap, so a restarted dashboard is back as soon as
you look; at most one such check runs per step of the gap. With more than 32 connections open at once
(many tabs), it says **Too many open dashboard tabs** instead and waits as long
as the dashboard asks. Buttons that change something (Recover, Prepare,
Providers Refresh) show **working…** (Preview, Start and Resume name their step:
**Previewing…**, **Starting…**, **Resuming…**) and ignore repeat clicks until the request
finishes; a refusal shows the dashboard's message and error code.

| Key | Does |
|---|---|
| `Cmd+K` or `Ctrl+K` | Search pages, flows and runs, also while typing in a field |
| `1`–`5` | Home, Start, Activity, Usage, Connections |
| `c` | Chat (write mode) |
| `a` | Show approvals |
| `/` | Go to the page's search field; on a page without one, open the search |
| `r` | Reload the current view, except Chat or a view with unsubmitted edits |
| `t` | Toggle light and dark |
| `?` | Show or hide the shortcut list |
| `Esc` | Close what is open, or leave a field |

The other keys do nothing while you are typing in a field or holding Cmd, Ctrl or Alt.
Reload stays disabled after an edited field loses focus, until its inputs are
successfully submitted or you navigate away.

## How state is drawn

Every page draws a state the same way: a small marker with its own colour
**and** shape, and the word beside it, so a state reads without colour too.
Pills (`working`), state chips (`outcome: completed`), the flow pipeline's step
markers and the coloured stripe at the left of a list row all use it.

| Marker | State | Means |
|---|---|---|
| blue dot with a halo | running, working, live | Work is in progress now |
| orange dot with a halo | waiting | It is waiting on you: an approval to answer |
| grey ring | queued | Waiting for a slot; nothing has run yet |
| green dot | completed, done, passed | It finished, or its check passed |
| red dot | failed, refused | It ended without succeeding, or its check failed |
| crimson diamond | crashed, quarantined | Its worker is gone without recording an end |
| violet two bars | paused | A flow stopped on a resumable pause; `garuda flow resume` (or quota recovery) continues it |
| grey dot | cancelled, stopped | A known end that is neither success nor failure |
| hollow grey ring | unknown, not recorded | Not known: never drawn as success, zero or blank |

Outcome and verification are always two separate chips, and a review has its
own chip that never uses verification's wording. Tags that say what something
*is* rather than its state (flow, consult, example, other project) are outlined
with no marker. A cost an adapter reported is labelled as reported, not
metered. Light and dark themes follow the system setting; `t` or the ◑ button
switches. On a phone each table row becomes a card of labelled values, and
neither the page nor a table inside it scrolls sideways (only code, diffs and
raw payloads may).

## Home

`#/` answers "what is happening, and does anything need me?" It opens with one
sentence, for example **1 flow is working. 3 things need you.** On a fresh
install it says **Nothing has run yet.** instead, with a button to [Start](#start)
(in write mode) and the three steps from a
terminal: log in, `garuda init`, a first run. They go away with your first
session.

### What needs you

Each item says what happened and has its action on it:

| Item | What you can do here |
|---|---|
| A run waits for an approval | Read the exact action, then **Allow** or **Deny**. It is the same answer the [Approvals](#approvals) page sends, bound to the request you read. Two are shown in full; more lead to Approvals |
| A flow is **paused** on a limit of its own (deadline, silence, turns, no progress) or on a usage limit you must resume after | **Resume**, when Garuda's own check says it can continue. A flow started in a terminal shows its `garuda flow resume <id>` command to copy |
| A flow **stopped (dashboard died)** | **Resume** once its processes were proved gone, else **What to do** |
| A harness your roles use is logged out | **Log in**: the sign-in opens over this page, as on [Connections](#connections). A harness that is not available leads to its setup |
| Your configuration has an error | **Open Setup** |
| A step is quiet near its silence limit, or past it | **Open** |
| A session crashed, or waits with no approval | **Open** |

A flow that waits for a usage limit and resumes by itself is not in this list; it
is under **Working now**. Rows past the newest few of a kind, or older than a
day, fold into one line (**3 crashed sessions older than a day**). Nothing is
hidden, but what is older than a day is not counted in the sentence.

A read-only dashboard has no buttons here. Each item says what to do instead: how
to start the dashboard so it can answer, or the command to run. Resuming from the
dashboard also needs Linux; on other systems the item says so.

If a login was never checked, or a read failed, the page says that. It says
**Nothing needs you.** only when everything was checked.

### Working now

One strip per run: its name and task, what it is doing, its steps drawn as
points on a line (done, working, waiting for you, still to come), and how long
it has run. Below the line are the harness and model at work, its turn and its
last activity. A step's own session belongs to its flow and has no row of its own.

### Today

How many runs finished today, their tokens and their cost. "Today" is **your**
day: it begins at midnight where your browser is, also when the dashboard runs on
another machine, and the page prints that time zone. A flow counts as one run.

A figure that is not whole says why: which harness did not report tokens or a
cost, how many calls have no price, how many open runs are not in it yet. Nothing
recorded is **unknown**, never 0. The cost a harness estimates by itself is never
added to the cost Garuda metered; it is named beside it. See
[Usage and limits](../features/usage-and-limits.md).

### Finished

The newest finished runs, with outcome and verification as two separate words (a
review is never shown as verification).

### How the page updates

While the tab is visible it reads runs every 10 seconds, approvals every 5, today's
figures every 30 and harnesses every minute. While your pointer or the keyboard is on something, nothing
changes place: a new item goes last, and one that is over stays and says so. An
answered approval stays a moment, so no other button slides under your pointer. If
the server stops answering, the page keeps what it had and says from when it is.

## Start

The shortest way from a task to agents at work. Open `#/start`.

1. **Say what should get done** in the big field. What you type is kept in this
   tab until it starts.
2. **Pick who does it.** Each card is one of your flows, a packaged example,
   **One agent** (a role does the task, nobody reviews it), **Ask a question** (a
   role reads and answers) or **Just chat**. Its drawing is the shape of the flow:
   a dot is a step, dots side by side work at the same time. What needs setup
   first is under **more, after some setup**.
3. **Read the panel.** It names the workspace, each role with its tool and model,
   and whether that tool is ready. **Log in** opens the vendor's sign-in right
   there ([how it works](#log-in-to-a-runtime)); **Install** leads to Connections.
   Anything else that is missing is under **Before it can start** with the command
   or the setting that fixes it. A login that was never checked does not stop you;
   it is tried when the work starts, and **Check now** asks the tools.
4. **Press the button.** On Linux in write mode it says **Start**: the page asks the
   server for a fresh preview, starts exactly that one, and opens its session.
   Everywhere else it says **Copy command**, and the command is shown: paste it in
   a terminal.

On a fresh install, with no roles yet, the page shows the setup instead: connect a
tool, run `garuda init --flows pair` in a terminal, come back. A `garuda.yaml` that
cannot be read is reported as that, with its message, and nothing is offered.

**Steps, checks and more options** opens the flow's own page with your task filled
in, for sources, checks and the full preview. The page writes no settings: which
model a role uses is changed in `garuda.yaml`.

## Flows

**Flows** lists every flow `garuda flow list` shows for the selected workspace:

- your own, from your `garuda.yaml`;
- the project's, from its `garuda.yaml`, with a warning that it is not your
  configuration and whether that file is trusted;
- the packaged examples.

Each card shows its steps (step → role → harness/model, with review loops and
parallel groups), readiness, missing roles and settings with the command that
sets them up, and **Start from dashboard: yes** or **copy-only** with the reason. Without any flow of your own
the page explains how to define one.

A flow whose roles cannot be resolved is listed with its error and its
configured steps. If a `garuda.yaml` cannot be loaded, the packaged flows are
still listed beside its error.

Open a flow for its full pipeline, drawn like a finished flow on its session
page. Each step shows:

- its roles, with runtime, model, effort, configured and effective permission,
  write policy and fallbacks;
- its inputs (with `from` for an input taken from a named step) and outputs;
- its review, retries, limits and `long_run`;
- the backstop a dashboard start gives it: one hour without
  `limits.deadline_min`, else its deadline plus a margin.

Values the dashboard cannot know are listed as unknown with the reason.

### Preview and start a flow

Fill **Task** (required), **Sources** and **Explicit checks** (one command per
line) and press **Preview**. The preview shows:

- readiness, with every blocker and warning and its fix;
- who runs each step, with configured and effective permission against the
  dashboard ceiling;
- the checks and their authority, and the limits;
- the equivalent `garuda flow run` command with **Copy**;
- what to know before starting: a step without `deadline_min` is stopped at the
  backstop (the actual minutes), stopping the dashboard interrupts the flow, and
  a flow started here resumes only from a write-mode dashboard
  ([Resume a dashboard flow](#resume-a-dashboard-flow); `garuda flow resume`
  refuses it with `flow.operation_managed`).

Editing any field discards the preview. What you typed is kept in this browser tab
until the flow starts, so a reload does not lose it.

**Start flow** appears only in write mode on Linux, for a flow the dashboard can
run, with every step within the permission ceiling and readiness without errors.
Otherwise the flow is [copy-only](#when-a-flow-is-copy-only). A repeated click
returns the same flow, never a second one. Once it starts, the page opens the
flow's session at `#/sessions/<id>?operation=<uuid>`.

**Answer its approvals** on that page or on **Approvals**: **Allow** or **Deny**.
Each waits up to 5 minutes and is then denied. Keep a dashboard tab open: about
90 seconds after no tab is watching a run, a waiting approval is denied, the step
sees the denial, and the flow keeps running. If the dashboard stops, a waiting
approval is denied at once.

The page of a finished run offers **Run again**, back to the flow with the
workspace selected and the recorded task filled in to edit.

<details class="note" markdown>
<summary>How it works: session names, start and approvals</summary>

The task the flow receives starts with a title made of the first words of your **Task**
(lowercase letters and digits only), so its session is named after your task,
as the equivalent `garuda flow run` command names it
(`implement-the-textkit-package-so`, then the next free suffix such as `-2`;
step sessions draw from the same names, so the next run can be `-3`), rather
than after the starter's instructions: a short Task is the whole name (`wait`
is named `wait`), since a name takes its words from the task's first paragraph
only.

A role run from **Starters** (**Run a task as a chosen role**) is named after
its **Goal** the same way when **Session name** is left empty.

The owned engine runs a flow with no step retries in a flow with checks, no
`isolation` other than `shared`, no parallel group or `on_result` unless
`approvals.owned_shapes` is on, no check step, no delegate step unless
`approvals.owned_delegate` is on, and no `long_run` on a non-ACP role. Whether a
flow can start is the server's answer (`start.supported` on **Flows**, the
preview's authority); the page adds no rule of its own. It sends the `run-flow`
starter's preview and authority digests with one operation id, reused on a retry.

**Approvals** lists a flow's asks beside the session-file requests (marked
**dashboard flow**, linking to the session) and counts them in the nav badge and
on Home. The step's own file request for the same ask is shown and counted
once, as this one. Such an approval is held by this dashboard, not a session file:
an answer is the decision at once, bound to the ask's owner and digest, so any tab
that lists it may answer it. Every run a tab started or opened stays watched from
any page of that tab, even hidden.

Below its waiting asks the operation panel lists the ones already settled, each
with who settled it as the dashboard recorded it: **denied by you** (or approved),
**the dashboard stopped watching**, or **nobody answered**. The dashboard keeps
that record in memory, so a restart forgets it (the step session's own record
keeps only allow, deny or disconnected). An answered card on **Approvals** leaves
at once and does not come back while the server still lists the request.

</details>

### Resume a dashboard flow

A flow a dashboard started is resumed only from a write-mode dashboard. When it
stopped on a resumable stop (a pause, an interruption, a usage limit after its
reset), its page shows **Resume** at the top. The confirmation says
which step runs again. Before a usage limit's reset the button is disabled, with
the time it becomes available. Home's paused rows have the same button, and
Activity links to the page.

Stopping the dashboard while a step runs is safe: the step is recorded as
interrupted, and after a restart **Resume** runs it again. After a hard kill
(SIGKILL, out of memory, a reboot), start the dashboard again and press
**Resume**; no `garuda runtime recover` is needed first. Garuda resumes only when
it can prove the old step's processes are gone, and otherwise says what is
uncertain.

A flow run from the CLI keeps its `garuda flow resume` command.

<details class="note" markdown>
<summary>How it works: when a resume is admitted</summary>

A flow a dashboard started is resumed only by a write-mode dashboard's owned
flow gateway, as one durable operation under the same guarantees as its start.
`POST /api/scenarios/resume` (see [HTTP API](#http-api)) admits it only when:

- the flow is bound to a settled start operation this session store recorded
  (or one whose dashboard is proved gone), in an allowlisted workspace with the
  same identity;
- the start recompiles from its record to the **same plan digest** (the starter,
  effective configuration, flow definition, role bindings and fallbacks, and
  checks; the compiled task and sources are taken from the record, not read
  again) and the **same authority digest** (the dashboard ceiling and every
  role's effective permission, under the start's server epoch);
- the flow is on a stop its kind resumes: a checked flow from its resume
  checkpoint (a resumable checked stop before its checks began) under its
  original checks; a flow without checks from a settled resumable stop
  (`flow.interrupted`, `flow.step_failed`, the step limits and long-step pauses,
  or `flow.quota_wait` once the reported reset has passed), a settled refusal
  (the stopped step's receipt records the refusal: the role's own code such as
  `role.model_unavailable`, or `flow.workspace_changed` / `flow.authority_changed`;
  the step runs again only after the workspace and authority checks pass), or an
  interruption between steps; or a flow whose dashboard was killed hard mid-step,
  on proof (see the next
  note). Running, completed, quarantined and unsettled flows refuse;
- no other resume of the flow is unfinished.

Stopping the dashboard while a step runs settles that attempt as a resumable
`flow.interrupted` stop once the supervisor proved its tree closed, so a
dashboard restart is followed by a resume, never a replay.

The workspace lease, review independence, approvals and evidence work as in the
start; the engine proves the stop again under the lease before any step runs. A
resume that cannot prove its owned workers closed before that point quarantines
the flow rather than refusing.

A retry with the same `operation_id` returns the recorded operation. A refusal
names its code (below); nothing is written to make a flow resumable.

A resume whose dashboard died before its resume binding (`launch-authorized`)
never ran a step: the next resume replaces its claim and records it `refused`
with reason `owner.lost`. One that died after binding settles `terminal` with
the flow's outcome. Both happen only when its dashboard is proved dead on this
host and pid namespace, with no process carrying its lineage.

</details>

<details class="note" markdown>
<summary>How it works: the proof after a hard kill</summary>

A dashboard killed by SIGKILL, the OOM killer or a
reboot while a step runs leaves that attempt launched and never settled, the
flow recorded running and its operation admitted under a dead owner (the
operation page shows it `uncertain`, `owner.uncertain`). Start the dashboard
again and resume the flow; no `garuda runtime recover` is needed first.

The owned resume continues it under exactly the proof a checked `garuda flow
resume` uses after a crash: the journal ends with that attempt's intent, the
only unsettled one; the flow's owner (the dead dashboard) is dead; the
attempt's launch record shows it ran in an owned worker under Garuda's Linux
subreaper, and its supervisor, its worker and the lease owner are dead by pid
and start identity; then what `garuda runtime recover` proves (every step
worker gone, every recorded confined container absent, the dead dashboard's
leases and slots reclaimed); then no live process carries the dead dashboard's
lineage and no lease or slot names the flow.

Admission checks the process facts read only; the full proof, which reclaims
the holdings, runs only once the resume holds the flow's resume claim, and the
engine then settles the attempt under the workspace lease as a stopped
`flow.interrupted` attempt with its proof (`crash`, `owned: true`), so the
journal keeps two entries per attempt, and runs the step again.

A checked flow reopens its evidence from the on-disk history (the original
check request unchanged, every settled attempt covered by its boundary, a
boundary for the crashed attempt as it was left) and runs its original checks.
The dead dashboard's admitted operations of the flow settle `terminal` with
outcome `interrupted`, the start projecting `resumed_by`.

Any fact that cannot be proved writes nothing: the resume refuses
`flow.interrupted_unsettled` (or `flow.recovery_required` while the dashboard
may still live), naming what is uncertain and what to do next, and the attempt
is never replayed.

Every fact of that proof is about processes of this host's kernel and pid
namespace, so the launch record also names where the attempt ran (boot id, pid
namespace, machine id, hostname). A pid that is absent here is only proved dead
when the attempt ran here: in this pid namespace under the current boot, or
under an earlier boot of the same machine (same machine id and hostname) in the
same namespace.

Otherwise, or without that record (an attempt from an older Garuda), the resume
refuses `flow.owner_host_unproved` before anything is reclaimed: resume it from
the dashboard of the host that ran it. The same rule applies to `garuda flow
resume` of a checked CLI flow.

Admission's check is read only: the process facts, every step worker and
recorded confinement container gone (Docker is asked by name, nothing is
removed), and every lease and capacity slot naming the flow reclaimable. A
refusal there records nothing, not even an operation. A fact that changes
between admission and the full proof (run once the resume holds the flow's
claim) refuses then, and that resume operation is recorded `refused`.

The page's Resume block uses the same read-only check (reused for a few
seconds per flow state). Malformed or unreadable step records refuse
`flow.resume_record_mismatch` (409), never as a malformed request.

**Limit.** The proof finds a crashed attempt's processes by pid, start identity
and the lineage token every Garuda launch passes on. A process that escapes that
lineage is not detected: one started with a scrubbed environment (`env -i`),
under `sudo` or another user, through `systemd-run`, or a container the step
started itself (`docker run -d`) rather than Garuda's recorded confinement
container. Make sure such a process has exited before resuming.

</details>

<details class="note" markdown>
<summary>How it works: what the run's page shows</summary>

A dashboard-started flow stopped on a resumable stop
(a pause, an interruption, a usage limit after its reset) shows **Resume** at
the top of its page. Its confirmation says which step runs again; the button sends one
operation id, kept for the tab and reused on a retry, then the page shows the
resume's operation panel (its approvals are keyed by the resume operation and
follow you across pages like a start's) and the new attempt live, marked
**resumed** in the pipeline. Before a usage limit's reset the button is
disabled with the time it becomes available.

The start's operation panel then says **Resumed by** the resume operation. A
flow quarantined by a resume that could not prove its workers closed says so.
Home's paused rows have the same **Resume** button, and Activity links to the
page. A flow run from the CLI keeps its `garuda flow resume` command.

If the dashboard's server was killed (SIGKILL, OOM) or the machine rebooted
while a step ran, the restarted dashboard offers **Resume** once the crash
proof's process facts hold (see "the proof after a hard kill"); otherwise the
block shows the refusal and what is uncertain.

Such a flow is still recorded running, so the read model says so in its own
fact (`dashboard_operation.dashboard_died`, with `crash`: the step and attempt
that never settled and the read-only proof's answer): the page, Activity
and Home call it **stopped (dashboard died)**, never running or
crashed. The page says "The dashboard stopped without settling step `<id>`
(attempt N); its processes were proved gone, so Resume runs it again." and
offers **Resume**; when the proof fails it shows the refusal's own message in
full, which names what is uncertain (a surviving process, a lease still held)
and the next step (stop that process, or `garuda runtime recover --session
FLOW_ID`), then **Resume** again.

While the dashboard that ran it may still be alive (the proof has no answer
yet; it is cached for a few seconds per flow state) the block says it is
checking and that dashboard may still be running, offers nothing, and the page
asks again; Home says **checking: the dashboard that ran it may still
be running**.

A resume whose own dashboard died before it ran any step is shown refused with
`owner.lost` as history ("Its dashboard died before this resume ran any step");
a later resume continues the flow.

</details>

<details class="note" markdown>
<summary>Every refusal code of a resume</summary>

Each refusal, as the page words it:

| Code | HTTP | Meaning | Next step |
|---|---|---|---|
| `flow.resume_invalid`, `starter.operation_invalid` | 400 | The request was malformed. | Reload the page and try again. |
| `flow.resume_unknown` | 404 | This dashboard's session store has no such flow. | Open it in the dashboard that started it. |
| `starter.operation_scope_changed` | 403 | The workspace left the allowlist or changed identity. | Allow that workspace (`--allow-workspace`) and retry. |
| `flow.resume_not_owned` | 409 | A dashboard did not start this flow. | `garuda flow resume FLOW_ID` |
| `flow.resume_role_run` | 409 | A dashboard started it as a role run (**Run a task as a chosen role** or **Ask role**, foreground or queued in the background), which is not resumable from the dashboard. | Start it again from **Starters**. |
| `flow.resume_record_mismatch` | 409 | The start's record is missing or disagrees, or the flow's step records are malformed or unreadable. | Start a new run. |
| `flow.resume_start_unsettled` | 409 | The start operation has not settled. | Wait for it, then resume. |
| `flow.resume_definition_changed` | 409 | The definition, roles, checks or configuration changed. | Start a new run (preview the current plan on Flows). |
| `flow.resume_authority_changed` | 409 | The ceiling or a role's permissions changed. | Restore them, or start a new run. |
| `flow.resume_completed` | 409 | The flow completed. | Nothing to resume. |
| `flow.recovery_required` | 409 | Still recorded running and its dashboard is alive or cannot be proved gone. | Stop that dashboard, or `garuda runtime recover --session FLOW_ID`, then resume. |
| `flow.resume_in_progress` | 409 | It runs here, or another resume is unfinished. | Follow that operation. |
| `flow.resume_owner_unknown` | 409 | An unfinished operation's dashboard process (its pid is named) is neither proved alive nor gone. | Make sure that process exited, then resume. |
| `flow.quarantined` | 409 | A step's process tree or evidence was not proved closed. | Inspect the workspace (`git status`); start a new run. |
| `flow.owner_host_unproved` | 409 | The crashed attempt ran on another host or pid namespace (or no record says where), so its processes cannot be proved gone from here. | Resume from the dashboard of the host that ran it, or inspect the workspace and start a new run. |
| `flow.interrupted_unsettled` | 409 | A launched step never settled and its process tree cannot be proved gone (the message names what is uncertain, such as a surviving pid). | Stop what it names and resume again; with no launch record, inspect the workspace and start a new run. |
| `flow.stop_not_resumable` | 409 | The stop is not one a resume continues. | Start a new run. |
| `flow.resume_quota_wait` | 409 | The usage limit has not reset yet. | Resume after the reset. |
| `flow.verification_reconciliation_required` | 409 | Check or step records are unreadable or disagree. | Inspect the records; start a new run. |
| `starter.operation_conflict` | 409 | The operation id names another request. | Reload and resume again. |
| `starter.ownership_unavailable`, `starter.gateway_closing`, `starter.operation_unavailable` | 503 | Transient: no supervisor, shutting down, or the operation store is busy. | Retry; the same operation is reused. |
| `starter.gateway_unavailable` | 503/504 | Transient: the gateway did not answer in time. | Retry; the same operation is reused. |

The start's transport and mode refusals apply too (`unauthorized`,
`forbidden_origin`, `forbidden_host`, `read_only`).

</details>

### When a flow is copy-only

Preview and Copy always work. **Start flow** is missing, with its reason, when:

- the dashboard is read-only (`dashboard.read_only`);
- the host has no Linux supervisor (`starter.ownership_unavailable`);
- the flow has a shape the dashboard does not run, listed below;
- a step is above the ceiling (`starter.permission_exceeds_ceiling`);
- the project file chose a role (`starter.project_role`);
- there is another readiness error.

| Reason | Shape of the flow | To start it from the dashboard |
|---|---|---|
| `starter.isolation_unsupported` | `isolation` other than `shared` | Not possible |
| `flow.long_run_unsupported` | `long_run` on a native role | Not possible |
| `flow.branching_unsupported` | A check step | Not possible: its command runs outside any owned worker |
| `flow.signoff_unsupported` | A sign-off step | Not possible |
| `starter.parallel_ownership_unavailable` | A parallel group | `approvals.owned_shapes: true` |
| `flow.branching_unsupported` | `on_result` | `approvals.owned_shapes: true` |
| `flow.retries_unsupported` | Step `retries` in a flow with checks | `approvals.owned_shapes: true`, or remove the checks |
| `flow.delegate_verification_unavailable` | A delegate step, such as in `research` | `approvals.owned_delegate: true` |
| `flow.delegate_verification_unavailable` | A delegate step with `mode: edit`, such as in `split-build-review` | `approvals.owned_delegate: true` and `approvals.parallel_edits: true` |

Set these in your user `~/.agent/garuda.yaml`. The reason shows the exact
`garuda flow run` command, with your task once previewed. For a delegate step or
retries with checks it is the command without its `--check` arguments.

<details class="note" markdown>
<summary>How it works: delegate steps (<code>approvals.owned_delegate</code>)</summary>

A flow's card and pipeline label the step a delegate step and name its lead,
worker and citer roles. The run's page shows each delegate attempt's rounds, every
worker's task, status and reason, the lead's sessions and the citation pass.

With `approvals.owned_delegate: true`, Start runs a flow whose delegate steps
have `mode: research` (such as `research`), with or without checks
([#1172](https://github.com/Darshan2104/Garuda-openagent/issues/1172)).

Each lead, worker and citer session runs in its own supervised worker, in its
own empty scratch folder, with the same guardrail as from a terminal: the
lead's and the citer's requests are denied and a worker may only search the web
and fetch public pages. These requests never reach the dashboard's approvals.

Each session is listed as a step of the flow (`step research:lead-1`, `step
research:r1-eu`) while it runs.

The setting is part of what you previewed: turn it off and a start or resume of
that preview refuses. If Garuda cannot prove a session's processes are gone, or
a session reports a closure for another operation or workspace, the flow is
quarantined (`flow.cleanup_unproved`) and never resumed.

Stopping the dashboard mid-step settles the step once every session's processes
are proved gone; Resume runs it again and keeps the lead turns and workers that
had finished. If the dashboard itself dies during the step, the step is never
continued (`flow.interrupted_unsettled`); start a new flow.

With `approvals.owned_delegate: true` and `approvals.parallel_edits: true`,
Start also runs a flow whose delegate step has `mode: edit`, such as
`split-build-review`, with or without checks
([#1172](https://github.com/Darshan2104/Garuda-openagent/issues/1172)). Without
`approvals.parallel_edits` it refuses as from a terminal.

The lead and each coder run in their own supervised worker, each in its own
copy of the workspace, with their roles' own permissions (scoped by the
dashboard ceiling, as for any role); asks their roles' `approvals.allow` does
not cover are denied and never reach the dashboard's approvals.

The flow always runs in the dashboard's own checkout: Garuda combines the
coders' proved work into it once, and checks just before that it is still the
folder you started in (a folder replaced at the same path stops the step with
`flow.workspace_changed` and nothing is written). With checks, they run on the
combined result. A session that reports a closure for another operation or
another session's copy quarantines the flow with nothing combined.

Stopping the dashboard while sessions run settles the step with nothing
combined; Resume runs it again, keeping the lead's turns and the coders whose
work still applies. Stopping it while Garuda writes the combined change leaves
the step unsettled: it is never run again, so start a new flow after checking
`git status`.

The run's page shows each attempt's combine: applied (and how many files
changed), refused (with Garuda's reason) or not applied (and why).

With `approvals.confined_copies: true` each session can also write only its own
copy ([locked
copies](../workflows/checked-flows.md#lock-each-copy-to-its-session)); the
setting is part of what you previewed, and a host without Linux Landlock or
unprivileged user namespaces blocks Start with
`flow.copy_confinement_unavailable`.

</details>

<details class="note" markdown>
<summary>How it works: step retries</summary>

A flow whose steps set `retries` starts here unless checks would run; then its
reason says "A flow with checks cannot retry steps — remove the checks, or start
it from the CLI without checks", with that command without its `--check`
arguments.

Step `retries` start and resume from the dashboard like `garuda flow run` runs
them: a plain step that stops with a retryable stop (`flow.step_failed`,
`flow.output_missing`, `flow.artifact_malformed`, `flow.artifact_too_large`,
`flow.step_cut_off`) after it launched runs again, each attempt its own owned worker with its own
closure proof, intent and receipt, under the same approval broker, lease and
permission ceiling.

Refusals, interruptions, liveness and quota stops are never retried, and an
attempt whose cleanup is unproved quarantines the flow instead.

The `retries` values are part of the preview digest, so an edited value refuses
a start (`starter.preview_changed`) or a resume
(`flow.resume_definition_changed`). A checked flow (configured or explicit
checks) refuses retries (`flow.retries_unsupported`) unless
`approvals.owned_shapes` is on, as a terminal run with `--check` does.

Whenever the setting is on, the preview binds it (it also decides whether
`flows.protections` gives a checked flow's read-only steps their default
retry), so turning it on or off after a preview refuses the start
(`starter.authority_changed`).

The preview of a flow with retries lists, under **Before you start**, how many
more times each such step may run. On the run's page each attempt is listed:
an attempt the engine ran again in the same run is marked **retry** (an attempt
a resume ran is marked **resumed**), the step says how many retries it took, a
running retry says so in **Step in flight**, and an earlier failed attempt
reads as history, "failed · replaced by attempt 2", once a later attempt
succeeds.

Approvals belong to the flow's operation, so every attempt's asks show in the
same operation panel.

</details>

<details class="note" markdown>
<summary>How it works: parallel groups and branching (<code>approvals.owned_shapes</code>)</summary>

With `approvals.owned_shapes: true`, **Start flow** also starts a flow with a
parallel group, checked or not. The preview scopes each member as a no-edits
role against the ceiling and binds the setting (turning it off after a preview
refuses the start, and refuses an owned resume).

Each member runs as its own owned worker in the workspace, read-only and with
no approval broker (every ask is denied), and its closure is bound to the
operation's workspace.

Stop during the group settles it as `flow.interrupted`; **Resume** runs the
whole group again. See [Parallel
groups](../workflows/checked-flows.md#parallel-groups).

With `approvals.owned_shapes: true` (and `flows: {branching: true}` in
`settings.yaml`), **Start flow** also starts a flow whose steps use
`on_result`, checked or not. The preview binds the setting, and its
role-invocation estimate counts one pass over the steps per `max_hops` hop the
flow allows, plus one.

Every visit runs as its own owned worker with the same routes and hop limits as
from a terminal; with checks they run once, after the last visit, and
`flow.max_hops_reached` is final. Stop during a visit settles it as
`flow.interrupted`; **Resume** continues the path with the same hop counts.

A flow with a check step stays copy-only whatever the setting
(`flow.branching_unsupported`): its command runs outside any owned worker. See
[Branching](../workflows/checked-flows.md#branching).

With the setting off (the default), a parallel group's reason says "Parallel
groups run only from the CLI" and names the setting. Its members would run concurrently in-process on a
snapshot, outside the owned worker supervision, closure proof and approval broker
every owned attempt needs. The equivalent `garuda flow run NAME` command runs
them.

</details>

## Starters

Open **Starters** and choose a journey, enter its goal or question, and
optionally name sources, one per line: regular files in the repository
(`path#section`, no symlinks) or an earlier session (`session:NAME`). To look
around without starting anything, run
`garuda web --read-only --allow-workspace .`.

**Fill in an example** replaces what the form holds with a sample goal; it does not
create files. What you typed is kept in this browser tab, so a reload does not
lose it. The build starter lets you select its flow variant and an explicit
validated plan reference. Select a workspace from the operator's allowlist.

**Preview command** shows the effective flow source, configured runtime/model
bindings, permission posture, review policy, source and configuration digests,
checks and their authority, configured invocation/review bounds, and unknown
cost. Expand the provenance details to inspect these values.

Readiness describes configured preflight; it does not prove current login,
versions or observed capabilities.

Named sources do not prove a runtime read them. A question also shows its
live-checkout/no-edits limitation.

With one harness, remedies appear in order: connect a second harness, **Build
and check** (explicitly **no review**), or author a waiver in your
configuration. A user-authored waiver stays labelled **review not
independent**.

Build-review previews show authorized configured checks and their authority.
Linux CLI starts and Linux write-mode browser flow starts can produce
candidate-bound verification. Preview itself remains pure and never launches a
check.

**Copy command** copies the exact quoted CLI command. Run it explicitly in a
terminal. Changing inputs invalidates the preview; preview again after sources
or configuration change.

Equivalent commands use the ordinary flow/run CLI and record ordinary sessions;
`garuda starter run` additionally records structured starter inputs/source
provenance and recompiles at launch.

Library/detail/result reads and POST preview create no sessions, queue rows,
files, processes or model calls.

### Start from the dashboard

On Linux, a dashboard started without `--read-only` can also start a ready
preview, when it fits `--max-permission` and the runtime, approval and
process-owner capabilities it needs are there:

- **Start flow** for a flow starter;
- **Start run** for `run-with-role`, and **Ask role** for `ask-role`;
- **Queue in background** for a run that should continue after you close the tab
  or the dashboard.

A duplicate click never launches a second one. If the workspace is busy or the
runtime has no free slot, the start is `refused`: preview and start again.
Read-only dashboards, unsupported hosts and unsupported run options stay
copy-only.

**To stop one:** closing the tab does not cancel it. **Stop** is offered only for
a background session. A foreground flow or run ends only when the dashboard stops
(Ctrl-C or SIGTERM); afterwards a flow can be resumed
([Resume a dashboard flow](#resume-a-dashboard-flow)) and a role run started
again.

**To answer its approvals:** they appear on the **Approvals** page. A foreground
run's request waits up to 5 minutes. A background run's can also be answered with
`garuda approvals`.

<details class="note" markdown>
<summary>How it works: a foreground start</summary>

Start creates one durable operation and runs through the existing flow engine.
The operation ID stays with the page while it polls, so a duplicate request
returns the same admission. Source, configuration, role/runtime scope or authority
changes after preview refuse before a child starts. A refusal raised before the
flow reserves its parent session is reported as `refused`, and that operation
stays refused. `POST /api/sessions/<id>/cancel` answers `409 not_background` for a
foreground session.

Garuda stops new admission during server shutdown, drains its tasks, and never
replays uncertain work after restart. A foreground operation remains nonterminal
while its completed parent awaits the matching terminal intent publication; status
reads only project the durable record and do not advance or replay it. Permissions
above `--max-permission` refuse before any operation is recorded; copy the
equivalent command if that ceiling is unsuitable.

</details>

<details class="note" markdown>
<summary>How it works: role runs (<code>run-with-role</code> and <code>ask-role</code>)</summary>

Each runs as one owned parent session with exactly one role step, under the same
operation, digest, duplicate and refusal rules as **Start flow**. The role child
receives the exact previewed task, through the shared owned native/ACP role
executor; ACP never runs through a dashboard chat. Ask-role runs read-only with
the no-edits check and withholds output if the checkout changed. Configured and
explicit checks run through the flow engine's candidate-bound verification.

Session names and `worktree`/`auto` isolation are supported. The parent selects
and leases the execution checkout before launching its child, preserving the
previewed source authority. Uncommitted source changes are not copied to a
worktree; its session records that fact. Refused, never-admitted worktrees are
removed after preparation settles; admitted worktrees remain for inspection.

The child runs in its own process, but its approval waits on the **Approvals**
page like any dashboard approval. An answer after 5 minutes is a denial, and so is
a dashboard that stops while the request waits.

An unchecked native ask-role takes a read-only parent lease, so it can inspect
alongside an editor. Configured acceptance checks retain a mutating parent lease
because checks may write. The authority preview discloses the effective lease mode;
concurrent edits can still invalidate a no-edits answer.

</details>

<details class="note" markdown>
<summary>How it works: Queue in background</summary>

It creates the intent's reserved session and binds its operation before
enqueueing. The detached Linux worker waits without a workspace lease, revalidates
the admitted configuration and sources, then owns the role and any checks.
Requests with the same operation ID inspect that session and queue binding,
including after a restart or a lost HTTP response; they never enqueue or spawn
again.

A worker that ends before a result records why on its session and its operation
(the code as the reason, and one redacted line with the next step), so the
session's page and `garuda sessions show` say it; the traceback stays in the
session's `worker.log`.

A busy workspace or full capacity before the run starts is `refused`
(`workspace.busy`, `capacity.unavailable`), as in the foreground; the
workspace's lease is never taken over.

**Stop** uses the recorded worker identity and waits for owned cleanup;
uncertain closure retains capacity. Queued cancellation removes work before
dispatch.

Missing or conflicting publication is shown as uncertainty and is never retried
automatically.

</details>

<details class="note" markdown>
<summary>How it works: confinement and fallbacks</summary>

Read-only/no-edits ACP roles require a user-configured confinement image and
Docker. Their runtime can be installed only in that image.

Readiness decides this per step: a role that also runs an editing step (or a
delegate session) needs its harness CLI on the host as well, and reports
`harness.cli_missing` without it.

The parent owns the probe and execution containers, records their identities
before launch, and verifies removal before releasing its lease or capacity.
Failed confinement never substitutes a host run; ambiguous cleanup retains
quarantine.

Roles with fallback chains probe only after durable parent admission. The
preview freezes every candidate and enforces the permission ceiling on each.

Missing CLIs, documented logged-out answers and proved quota exhaustion can
select the next candidate; uncertain status keeps the current one. Probe
descendants close and the selection is recorded before the runtime is prompted.

Image-only read-only candidates retain unknown host availability until owned
confinement starts them; host absence does not select another harness.

</details>

### Results

Follow the resulting run in **Activity**. The shared starter panel keeps process, work, outcome,
review and verification separate; it shows actual recorded identities,
historical artifacts and acceptance receipts, supplied-source provenance, and
bounded selected-session coverage.

Ordinary runs show **Recorded run evidence** with absent starter provenance
explicitly unknown. Missing or unreadable records stay unknown; a partial page
does not prove project completion. Historical receipts do not probe the current
workspace.

**Preview implementation of this plan** opens the build form with the validated
plan selected. It requires another explicit preview/copy step and starts
nothing.

See [Ready-to-use workflows](../use-cases/workflows.md) for the five journeys.

## Activity

Activity (`#/activity`) lists every run, newest first, 50 at a time: a single
agent's run, a flow, a chat. Work that is going on now is on top. Each row says
in one word how it stands (**Working**, **Needs you**, **Queued**, **Paused**,
**Done**, **Failed**, **Refused**, **Stopped**, **Crashed**, **No outcome**),
what the run is, what it ran on, how long it took and what it cost. Whether
somebody checked the result is written beside the outcome and never mixed with
it. A cost nobody recorded is left out, never shown as $0.

- **Search** looks at the name, the task, the id and the workspace of every run
  in the store, not only the loaded rows.
- **Filters** pick the status, the flow, the model and the agent. Search and
  filters are part of the address
  (`#/activity?q=…&status=…&flow=…&model=…&agent=…`), so a filtered list survives
  a reload, can be shared, and Back steps through it.
- **Old crashes stay out of the way.** Runs that stopped long ago without an
  outcome, and the steps that belong to a flow, are not in the list. A line for
  each says how many there are, with **Show them** or **List them**. A search
  always looks through all of them.
- The list refreshes every 15 seconds while the tab is visible and replaces only
  the rows that changed, so your place and the focus stay. **Show more** loads
  the next 50.

A run whose record is damaged is left out, and the page says **N sessions could
not be read** with a link for each ([more](#the-records-in-depth)).

### Numbers

**Numbers** (`#/runs`) covers every run in the store. It loads the newest
100 that match the search and filters and says how many there are in all
(**100 of 1,160 runs loaded**); **Load older runs** under the table brings the
next 100, and the tiles and charts say when they cover only the loaded runs.
Search matches the task, session name, id, agent and model across the whole
store. The search, the
status and the agent are part of the address (`#/runs?q=fib&status=failed`),
so a filtered list survives a reload, can be shared, and Back undoes a filter.
Back from a run returns to the row you opened, with the older runs you had
loaded.
Each row shows the whole task with the run's name under it; the task opens
every turn of the run and the name its summary. On a phone the rows stack.

The list counts each run by its recorded **outcome**, so a
native run (`success`), an external-harness run or a flow (`completed`) count
alike. The **Completed** tile is completed ÷ finished runs; it says how runs
ended, not whether anyone checked the result, so verified runs are counted
separately. Turns, tokens, cost and duration a run never recorded (an
external harness or a flow records no turns or tokens) show as **—** or
**unknown**, never 0; totals say how many runs they cover. A flow's duration
runs from its start to its last step receipt. The status filter matches the
outcome: **completed** finds native and external runs alike. A run without an
outcome shows the state its session records: **queued**, **waiting** on an
approval, **running** while its worker is live, **crashed** when the worker is
gone, **abandoned** when nothing proves a worker and its log has been quiet
for an hour, else **unknown**. A quiet log alone never marks a live or waiting
run as stopped. **no outcome recorded** finds the crashed, abandoned and
unknown ones. The list, the charts and the run's page use the same state. A flow paused on
a resumable stop is drawn **paused** with its reason and how it resumes
(`pause`, the same field as in Activity), in the list and in its run's
header, and **paused** finds it; the outcome counts read its recorded outcome
(`failed`), so **failed** finds it too.

Under the tiles, four charts cover the same runs and follow the search and
filters. **Tokens** (prompt and completion), **Duration** and **Cost per run**
draw one bar per run, in the list's order with the latest activity on the
right, so a run sits at the same place in
all three; the y axes are in tokens, time and dollars, and the duration chart
marks the median. A run that did not record the measure is a short tick under
the axis, counted in the legend, never a bar of zero. Hover anywhere over a
run's column (or tab to a chart and use the arrow keys) for a tooltip with its
values, task, agent, status and last activity; the same run lights up in the
other charts, and a click or Enter opens it. **Outcomes** splits the runs by
how they ended (completed, failed, refused or cancelled, in progress, no
outcome); clicking a part filters the list to it. When no run can be priced,
the cost card says why: runs that recorded no tokens (external harnesses and
flows report none) and models with no known price. A run is priced from what
its provider charged, else `GARUDA_TOKEN_PRICES`, else Garuda's built-in
pricing snapshot. Each per-run chart has a **Table view** with every value.

## A run's page

There is one page for each run, whatever ran it. `#/sessions/<id>` opens its
summary and `#/runs/<id>` every turn of it. The first screen answers three
questions: what came out of it, how it ended, and what you can do now.

- **The headline** says it in a few words: **Done in 24 min.**, **Working for
  9 min.**, **It is waiting for you.**, **It is paused.**, **It did not
  finish.** For a flow at work it also names the step (**Step 2 of 3: build.**).
- **The result** is the agent's own last message, or what the flow's last step
  wrote. It is labelled as the agent's words. A long one is folded.
- **The facts** beside it keep **Outcome** and **Verification** apart. Outcome
  is how the run ended. Verification is whether a check ran, and **Not
  verified** when none was recorded. An agent's own self-check and a review by
  another agent are named as that, never as verification. **Cost** says who
  counted it, and reads **unknown** when nobody did. While the run is going on
  the page says only that it is still working.
- **What you can do next** follows the state: answer the approval, see the
  changed files, resume a paused or stopped flow, copy the command that
  continues it, or stop it.

### When a run failed

A tinted **What to do** block comes first, with the fix and, where there is
one, the command to copy or the page to open. **What happened** follows in a
plain sentence, then the recorded words and the recorded code.

The page never guesses. It explains a code that Garuda recorded, such as
`harness.logged_out` or `max_turns`, in plain words. A code it has no words for
is shown as it was recorded. When nothing recorded why, it says **no reason was
recorded** and points to the evidence.

### Timeline

**Summary** is the short version: one row for each thing the agent did, with
when it happened and how long it took. Calls of one kind in a row become one
row (**Read 6 files, searched once**); open it to see each call. A failure
always has its own red row with the last line of its output. **Show failures
only** leaves just those. For a flow there is one part per step, with a row for
each attempt.

**Every turn** (for a flow, **Every attempt**) is the full record: thinking
where available, tool calls with their input and output, diffs, completion
checks, the context chart and nested subagent traces. Click the time of a row
to open its turn. Each turn has an address (`#/runs/<id>?turn=12`).

### Picture, Files and Details

- **Picture** is the [flow picture](#the-flow-picture). A flow that is running
  opens on it.
- **Files** lists each changed file with the edits the log holds, and what
  differs in the workspace since the run began when that was recorded.
- **Details** has the rest: the whole task, who ran it and where, usage and the
  spend gate, a flow's **Measured** table, the models used, ownership,
  artifact references, failure evidence and the raw events.

The tabs are in the address (`?tab=files`), and the arrow keys move between
them. Updates are made in place: the tab, the scroll position, the focus and
what you opened stay.

### The records in depth

- **Models used** lists every model call grouped by work type, harness and
  model (a native session's controller, collector, classifier and summarizer
  calls each get a row; a flow's sessions use their step roles). The model
  that was *selected* is kept apart from the one *reported*: an external
  harness's internal calls on other models read **not reported**. Context
  snapshots are occupancy, not billable usage, and external-harness turns are
  not native call counts. A session from before the usage ledger says **from
  session metrics**.
- **Links and lanes** show the sessions this one resumed from or was continued
  by, the sessions it tagged with `@name` and those that tagged it, the
  runtime lanes, any fallback, and a receipt for context shared across
  projects (never the shared content).
- **Agent** shows the agent and definition digest each native execution
  started from, and the digest and size of each system prompt it actually
  sent. For an external harness it shows the digest of each request Garuda
  attempted to send; the harness's own internal system prompt stays unknown.
  Older measurements without a recorded execution are labelled
  **Unattributed historical prompts**, and gaps read **runtime tenure
  unknown** rather than being filled in.
- **What Garuda recorded** stands in the timeline of a Claude Code, Codex or
  other ACP run with no native log: prompts sent, the harness and adapter
  version, role, model, effort, harness mode and write policy, a per-turn
  count of message events, tool calls, tool results, approval requests and
  errors, and each approval with its outcome (approval requests with no stored
  decision say so). Garuda never stores the harness's own messages or tool
  calls, so one short **Not recorded** note replaces the empty turns,
  context-pressure and raw-event panels. A run that mixes a native lane with
  an external one shows the same facts as an **External harness** card above
  its native turns. **Models used** adds each turn's context snapshot, with
  the model the harness reported and its estimated cost when it gives them.
  The run's **Cost** is that adapter-reported cost, labelled as such, or
  **unknown**.
- **A flow** has no event log of its own: each step ran in its own session.
  **Every attempt** lists the steps in order with each attempt: who ran it, its
  status, duration, turn-loop counts, what it consumed and produced, and links
  to that step session's turns and summary. **Measured**, under Details, shows
  each attempt's receipt measure (prompt size as an estimate, turns, tool calls,
  wall time, peak context of context size, the adapter-reported cost) and the
  flow's totals; peak context is occupancy, not billable tokens, the cost is not
  metered by Garuda, and anything a receipt did not record reads **not
  recorded**. Artifact edges name the producing and consuming attempts, so two
  review rounds do not read as a duplicate.
- **Following a live run** patches the page in place every few seconds. A turn
  or panel whose content did not change is left alone, so an expanded turn, a
  loaded subagent trace, the raw-events window with its filter and the focus
  in it, the Models used panel (refreshed once when the run ends), the scroll
  position and a text selection all stay put. A part holding your text
  selection is updated once the selection is cleared. While the run is live,
  its missing `session_end` and its unfinished last turn are shown as **in
  progress**, not as alarms; a run that is no longer live and never finished
  says that it **stopped without an outcome**, in which turn, and the call
  that never returned. If the
  dashboard stops answering, the Live card says **can't reach the dashboard —
  retrying**, retries with a doubling wait of up to 30 seconds, and resumes
  on its own.
- **Raw events** opens and copies any event whole. It loads up to 500 at a time, and its filter searches
  that loaded window only. A filter with no match names the events it
  searched and offers **Search later events** / **Search earlier events**,
  which walk the rest of the log a window at a time until one matches.
- A link to a run that does not exist says **No such run** and links back to
  Activity.
- **Consults** lists each question the session asked another role as a lane:
  who asked whom, the identity that ran, its outcome (`answered`, `withheld`,
  `failed`, `timeout`, `quarantined`, `interrupted`), duration, denied
  operations and observed changes, with a link to the consulted session. A
  consult without a receipt reads **no receipt** and its changes read
  **unknown**. The question and answer are never stored or shown.

- When the run, or a step of the flow, waits for an answer, the headline says
  **It is waiting for you.** and names the step. The request stands under it with
  **Allow** and **Deny**; its name leads to the step. A read-only dashboard shows
  the same request and says to answer in the terminal.
- A role run started from **Starters** stores no result on its own session (its
  runtime reads `flow`): its page shows its step session's final message and
  files, with a link to that session (`result_from` in the session's JSON).
- For a flow, a vertical pipeline of its steps: who ran each (role → harness
  and model), its status, attempts with their duration, workspace change and a
  link to each attempt's session, the artifacts it passed on, and the review
  outcome with its rounds, such as **approved after 2 rounds** (never shown as
  verification), with **coverage: partial** when the reviewer saw only part of
  the change set. A long step's attempt adds its turn loop as its receipt
  recorded it (**7 turns · 1 rotation · 5 continuations · 1 repair**); a
  one-turn step shows none. A stopped attempt names its stop code in a plain
  sentence, in red only while its failure stands: an attempt a later attempt of
  the same step replaced with a success is history, drawn neutral
  (**interrupted · replaced by attempt 2** with its sentence). The step in
  flight is highlighted. When the flow stopped, the top of the page says why and how
  to resume it.
- **Orchestrated tasks**, for a flow with an `orchestrate` step (started here or in
  a terminal): every task by round, updated in place while the flow runs, with its
  agent, runtime and model, status, the files it changed and, for a task that is not
  done, why. A task's notes and full assignment open with a click and stay open
  through updates. Above the table are what runs now (**Lead turn 2** or **Round 1:
  1 of 3 tasks settled**), the lead's latest plan, its earlier plans (closed) and its
  summary. Each round links to the lead session that decided it. When the lead
  gave no usable summary the card says **Garuda wrote this summary, not the lead**.
  Once the flow completes, the result points to that summary.
  Every attempt is listed, newest first; tasks a resume kept say **reused from
  attempt 1**. What agents wrote is formatted (headings, lists, bold, code), never as
  HTML or links, and long texts are cut with their full length named. **Files** lists
  what the agents changed.
- **Show original text** under anything an agent wrote (a run's result, a step's
  outputs, a task's notes) switches to the exact text it recorded, and **Show formatted
  text** switches back. The choice applies to every such text and your browser remembers
  it. Text that looks the same both ways has no button.
- **Step in flight**, for a flow whose step is running now (the live view's
  `running`; an open attempt whose process is gone shows no card and no quiet
  line): the attempt, when it started and for how long, who runs it (role →
  harness/model, read from the step's own session), links to that session and
  its trace, turns · rotations · continuations, the last turn's stop reason and
  decision in plain words, the last activity and how long the step has been
  idle, context occupancy as **56k of 200k (28%)** with a small meter (how full
  the harness reported its window, not billed tokens), time left to the step's
  deadline, the last checkpoint, and the agent's own last progress note
  (escaped, collapsed when long, labelled as its words rather than a Garuda
  fact). It also shows how long the step has been quiet and its recent turns. A
  field that was not recorded is left out, never guessed.
- For a session started from a Starter, its result and, when there is one, the
  next action (a plain completed flow is no longer told to configure checks).
- **The live line** beside the tabs (not for a flow, which has no event log of
  its own) counts the events read. It polls the log while the tab is visible and holds no
  connection open, so many open pages do not slow the others down; it
  reads **connected · waiting for events** when the session is quiet, and
  continues from a byte offset, so nothing repeats or is skipped. If the
  dashboard does not answer it says so and retries with growing pauses (up to
  30 seconds) until it is back; a refused request (401, 403, 404) says why and
  stops, with **Retry now**.
- **Usage**: Garuda's usage and cost, what the harness itself reported (an
  external session's adapter figure, or for a flow the total over its step
  sessions, labelled *adapter-reported, not metered by Garuda*), and every
  spend-gate value. A session with no native event log (a flow, whose steps
  have their own; an external harness, whose reports are in the timeline) and
  no spend snapshot says so in one line instead of showing empty panels.
- **Details** ends with the four state facts, ownership and reconciliation,
  artifact references, failure evidence, and a Starter's coverage, integrity and
  recorded identities.

<details class="note" markdown>
<summary>How it works: how a stopped or paused flow is shown</summary>

When the flow stopped, **What to do** says why in one sentence and, for a resumable
stop (a deadline, silence, no progress, the turn budget, a refusal, a failed
step or missing output), that `garuda flow resume <id>` runs the step again.

A paused flow leads with the pause: why, and for a usage limit when
it resets (**resets 13:24 (in 12 min)**), how it ends as the session row's
`pause.resume` says (**automatic**: quota recovery resumes it after the reset;
**manual**: the `garuda flow resume <id>` command, with a Copy button, to run
after the reset — a checked flow stopped on a usage limit is manual). Without a
recorded reset time it shows the read model's own sentence (`pause.action`),
any timestamp in it in local time; a raw timestamp is never shown.

Once the reset time has passed and nothing resumed it, it says **reset passed;
run the command to continue** rather than counting below zero. A pause is not a
failure to investigate: its failure evidence stays under **Details**.

The pause is said once, there: a paused flow has no live step card (it is not
running), the pipeline's paused step reads **paused — usage limit, see
What to do**, its stopped attempt reads **stopped on a usage limit — see What to do**
in the pause style (the raw stop code in its tooltip; the red callout is for
failures only), and the header, Home's paused rows and Activity keep one line
each.

A flow paused on its own pause (a usage limit, a deadline, silence, no
progress, the turn budget or a refusal) says **paused** in its header; a
checked flow whose step SIGTERM or Ctrl-C stopped after its worker tree was
proved closed (`flow.interrupted`) says **interrupted**, with the `garuda flow
resume <id>` command that runs the step again, as `garuda flow show` does. Its
recorded outcome stays as stored (`failed`) and the session row's `pause` field
says why (`{"kind": "interrupted"}` for the latter), the same in `garuda
sessions --json`.

A failed step is a failure, not a pause. An interrupted attempt shows the
counts its receipt recovered from the step's progress file, labelled **last
known, from the progress file**, with its last turn's decision and time.

A usage-limit stop the session row has no `pause` for says it resumes by itself
only while quota recovery waits for it (its record's state, or the live block's
next check); otherwise it gives the `garuda flow resume <id>` command for after
the reset, unless the checked run that stopped is still waiting for the reset.
Quota recovery never runs a checked flow, a flow started before `garuda
recovery enable`, or one whose waiting process was killed.

A flow whose process stopped mid-step (`interrupted`, no recorded stop) says
so: **Interrupted: the flow's process stopped before step build finished** and,
for an attempt settled as `flow.interrupted`, that `garuda flow resume <id>`
runs it again; a launched attempt that recorded no outcome is never replayed,
and the page says that instead.

A step killed by the supervisor's backstop (`flow.step_backstop`) is
quarantined instead, and the page says to set `limits.deadline_min` for a step
that runs that long.

</details>

<details class="note" markdown>
<summary>How it works: the step in flight</summary>

A **Quiet** line shows how long the step has been quiet against the silence
limit that applies (**quiet for 12 min of a 20 min limit**) with the live
view's own judgement as a state: within its limit; a tool call running (the
longer tool limit applies); waiting on an approval (silence is not counted);
nearing the limit; or past it. A step without a silence limit (no
`limits.silence_min`) reads **no silence limit is set for this step** instead
of "within its limit".

An `orchestrate` step's limits apply to each session on its own, so its line
shows them in minutes (**each lead and agent session may be silent for 10 min**),
without a quiet time.

**Recent turns** lists the attempt's last turns newest first (turn, harness
session, what happened in words, duration, files changed, context), three shown
and the rest one click away. A field the live view does not report (a step
without limits, an older flow) leaves its line out rather than guessing.

The step never reads "not run yet" while it is in flight, nor once a launched
attempt's process is gone without a recorded outcome (a Stop, a crash): the
pipeline then reads **interrupted · attempt 1**, says the process exited before
it recorded an outcome, and links the attempt's step session and trace. A step
stopped on something that is not a pause (a quarantine) says why here, and
`garuda flow resume <id>` where the engine lists the stop as resumable.

An older flow, or one whose records the reader cannot read, says **No live
detail recorded for this step**.

Every value is the shared live view (`garuda flow show --json`'s `live`),
nothing estimated; the block updates in place on the page's refresh.

</details>

While the session is active the page re-reads it every 10 seconds and as soon
as its log shows the state changed or ended, and updates each section in place:
what you opened stays open. **Stop**, for a background session, asks you to
confirm, is disabled while the request is in flight, and shows the server's
answer: the session leaves the queue, or its worker is stopped once its
recorded process identity matches.

`garuda sessions --json` prints the same rows: the CLI and the dashboard read
one model.

A session whose record is damaged (a `meta.json` that isn't a JSON object, an
`updated_at` that isn't text, a file the dashboard can't read, or a field whose
wrong type stops its row from being built) is left out of the Activity,
Numbers, Approvals and Home lists, and each page says **N sessions could not be
read**, naming each one with a link to its page; that page says in one sentence
what is wrong with the record (`session_unreadable`) instead of failing.

`garuda sessions` leaves the same records out: the table says on stderr how
many it could not read and names them, and `--json` adds `unreadable_sessions:
{"count", "ids"}`.

Other fields are not checked for type, so a record with one odd value is listed
rather than left out: a `state` that isn't the four-fact object, for example,
is read from the legacy `status` field.

A flow step's own session names its flow and step in the list (**step build
(attempt 1) of flow …**) and on its page.

A queue that can't be read shows as `unknown`, not as empty. A session row's
`metered` block has the tokens and cost a finished native run recorded (shown as
**≥** when some calls reported none); without one, usage and cost read `unknown`.
The Usage page has the totals, and a session's detail adds `reported_usage`, what an external harness's adapter
reported (see [Sessions](../harness/sessions.md#external-harness-sessions)).

### The flow picture

A flow's page has a **Picture** tab with the whole flow, while it runs and after it has finished.
Read it from left to right: the **steps**, the **tasks** a lead agent handed out, the **roles**
that do them, and the **harness and model** each role runs on. Steps on the same branch run at
the same time.

```bash
garuda web --allow-workspace .    # then Activity, and open a flow
```

- **Now.** What works is solid blue with its own clock. What needs you is orange, paused is
  violet, failed is red, crashed is a diamond, and what has not started has a dashed border.
  Every node also says its state in words.
- **Figures.** Time, steps and tasks done, tokens and cost stand above the picture. *At least*,
  or a `+`, means that some work reported nothing. *Unknown* means that nobody recorded it: it
  is never a zero. *Metered* cost is counted by Garuda and
  *reported* cost is the harness's own estimate. They are two figures and are never added.
- **Details.** Pick any node to follow it: its lines stay and the rest steps back. The panel
  shows its state, time, role, harness and model, tokens and cost, the reason of a stop, earlier
  tries, and a link to its session. Pick it again, or press Escape, to see everything.
- **Many tasks.** Above 24 tasks the finished ones become one node, such as **32 done**. Pick it
  to list them. A failed task always keeps its own node.
- **Keyboard.** Tab reaches every node and the arrow keys walk between them. Enter picks one. A
  screen reader hears its name, state, role, harness and model.
- **Phone.** Under 860 px the picture is a list with the same facts.

The picture updates every three seconds and stops when the flow is over. For steps that have not
started it shows the roles that were configured when the flow began. A flow started by an older
Garuda has no such record, so its later steps show no role until they run.

## Chat

`#/chat` starts nothing on its own. It resumes the chat this tab was using (or
the newest open one), and otherwise shows **New chat** with the workspace,
agent, model and permission choices the server accepts. A chat runs Garuda's
own model loop or, picked under **Runtimes**, an external harness (see
[Chat on a runtime](#chat-on-a-runtime)). The typed-model suggestions leave out
what this machine ran that Garuda's loop cannot call (`flow`, `acp:claude/haiku`
and other external agents), and a typed `acp:` name is refused with the reason:
pick the harness under **Runtimes** instead.

The **Model** picker lists the default (what a chat that names no model
resolves to, including your `model_bindings` default) and every alias in your
global `settings.yaml`, each marked ready or not ready from the same reading
the Providers page shows: ready when its provider's key variable is set or the
alias names an `api_base` (a local OpenAI-compatible server; see
[Local OpenAI-compatible models](../harness/models.md#use-a-local-model)).
Picking a model that is not ready names the missing variable and disables
**Start chat**; **Other model** takes any `provider/model` or alias name. A
model you name (**Other model**, `--web-model`, or `model` in `POST /api/chat`)
is used exactly, even when it is the built-in default's own string; only
**Default**, which names no model, goes through your bindings. A
start whose model has no credential is refused before any session, workspace
lease or request (`400 model_credential_missing`), and the page shows the
message with the ways out instead of opening a chat whose first turn would fail
with a provider error. The model a chat shows, in the chat API, the chat list,
its session record and its run's page, is the one its turns call: for
**Default**, what the bindings resolved to, not the built-in. If the previous chat is
no longer open on the server (ended, reclaimed after sitting unwatched, or the
dashboard restarted), the page says so instead of opening a new one; its
transcript stays in Activity.

### Chat on a runtime

Under **Runtimes**, the **Model** picker lists every external harness this
machine has configured (Claude Code, Codex, OpenCode, ...), read from what the
dashboard already holds: installed and its version from the same discovery the
Runtimes page shows, and logged in from the recorded login check every page
shows. The picker runs no login check and reads no credential file. A ready
harness offers **harness default** and, when Garuda has proved it can select a
model on that adapter version, each model id it knows for the harness: your user
`garuda.yaml`'s `allowed_models` and role models, and the models the agent
itself offered on its latest recorded sessions (filtered by `allowed_models`).
A harness that is logged out, not installed, disabled in `settings.yaml`, or
not usable on this dashboard (one started with `--web-workspace-kind docker` or
`sandbox`: an external harness runs on the host) appears disabled, and a line
under the picker says why, with a link to the **Runtimes** page. A login check
that could not tell (not checked yet, failed, timed out) does not disable a
harness: the start checks it again.

Picking a runtime hides **Agent** (the harness runs its own agent), limits
**Permission** to what the harness can honour under the dashboard's ceiling
(`readonly` needs a confinement image for the harness in your user
`garuda.yaml`; a harness whose modes all decide for themselves what to ask, such
as OpenCode, needs `auto`), and the line under the form reads, for example,
`ready: Claude Code logged in (checked 2m ago) · adapter 0.110.1 · runs sonnet`.

The chat opens at once. The first message starts the harness; later messages go to
the same harness session. Every ask the harness makes waits for **Allow** or
**Deny** on the Chat page. **Stop** cancels the turn and ends the harness session;
the chat stays open and its next message starts a new one. **End chat** closes the
harness and frees the workspace. The replies are kept only by the open chat; the
session in **Activity** has the run's record. At most 8 harness chats can be open at
once.

<details class="note" markdown>
<summary>How it works: what the server checks, sessions and limits</summary>

The server never trusts the picker. `POST /api/chat` with `runtime` (and
`model`, the harness's model id) repeats every gate before anything exists and
refuses with the CLI's typed codes: `harness.unknown`, `harness.disabled`,
`harness.cli_missing`, `harness.logged_out` (a fresh login check, as background
admission runs), `role.model_not_allowed`, `role.options_unproven` (a model on
an adapter version where selecting one is not proved),
`workspace.readonly_unenforced` (readonly with no confinement image),
`role.mode_exceeds_permissions` (no mode of the harness runs at the chat's
permission, such as OpenCode under `smart`) and `role.workspace_unsupported`,
all 400s, and `workspace_busy` (409) when another chat, flow or run holds the
workspace for editing.

The workspace index, the permission ceiling and the workspace-kind floor apply
exactly as to any chat; a request with no `permission_mode` runs at the
dashboard's ceiling (`--max-permission`, `smart` by default), as a native chat
does. `agent` and `mode` are refused with `runtime`.

The dashboard holds at most 8 harness chats at once; a ninth start is refused
with `chat.too_many` (429).

The picker's models and readiness are worked out against the dashboard's first
workspace (its `garuda.yaml` and runtime settings); the start checks again
against the workspace you chose, so a harness that the chosen workspace's
settings disable or a model they do not allow is refused there.

The chat opens at once, with its session link, before anything runs; the
session record is written when the first message starts the harness. The chat
itself runs the path `garuda run --runtime <harness>` takes (`run_acp_task`):
the first message repeats the start's checks, takes the workspace lease, starts
the harness, applies the model and the harness mode for the chat's permission,
and checks the mode the agent reports before the prompt; later messages go to
the same harness session; every ask the harness makes waits for **Allow** or
**Deny** on the Chat page, through the same approval broker as a native chat's
(a `readonly` chat runs confined and denies every ask).

**End chat** (or the idle reaper) finishes the run: the harness is closed, the
session settles with its workspace delta and the lease is released.

**Stop** cancels the turn, which ends the harness session (a harness turn
cannot be cancelled on its own); the chat stays open and its next message
starts a new harness session.

The workspace lease is held only while a harness session is alive: between
sessions (after **Stop**, an error, or the harness exiting) a flow or another
chat can take the workspace. So every new harness session repeats the start's
checks first (login, allowed models, permission, the workspace lease), and a
message the checks refuse is not sent: the page shows the typed code and the
chat stays open.

**Stop** while those checks run, or a send that times out (504), cancels the
message before anything starts.

Garuda records an external harness's trail, not its messages, so the replies
are kept only by the open chat (`GET /api/chat/<id>/transcript`, the latest
2,000 events, each reply cut at 64 KB and marked); the session in **Activity** has
the run's record.

That bounds the memory a harness chat can hold to about 2,000 events of up to
64 KB each (roughly 128 MB in the worst case), for at most 8 harness chats per
dashboard.

</details>

- A typed message is kept per chat while you visit other pages.
- A model reply with no text, such as one that only calls tools (a local model
  often sends a blank line there), draws no **AGENT** row; its thinking and tool
  rows stay. The agent's answer is drawn with its code blocks, inline code,
  lists, headings, bold and `http(s)` links (each followed by the site it goes
  to); tables, HTML and images stay as plain text. A very long answer or tool
  output is cut with **Show all**.
- **Sources** opens a panel for files and web pages the agent should read. A
  file that could not be added stays named there. The next message shows your
  words, with the added files and the note Garuda sent about them folded below.
- A message can be up to 20,000 characters; add longer text as a source.
- **End chat** asks first when a turn is running or an approval is waiting.
- If the dashboard stops answering, the banner at the top says so, retries with backoff (up
  to 30 seconds between tries) and recovers by itself.
- **Enter** sends; **Shift+Enter** starts a new line (**⌘/Ctrl+Enter** also
  sends). Enter that confirms an input-method composition (Japanese, Chinese, …)
  does not send, an empty box sends nothing, and a second Enter while a message
  is being sent is ignored.
- Each turn shows the agent's reply. Everything else the turn did (thinking,
  tool calls, results, denials, notes) is folded into one summary row before the
  reply, such as *Thought ×2 · 2 tool calls · 2 results*. Click it, or focus it
  and press Enter or Space, to see the turn in full, in the order it ran;
  long results scroll inside their row. The page remembers which turns you
  opened while it stays open. A turn still running shows its summary with
  **working…**, or **waiting for your approval**; a turn that ended without a
  reply shows the error, that it was stopped (and which calls were waiting and
  never ran), or the last thing it did, instead. **trace** opens the whole record.
- A reply without a tool call ends the turn: the chat waits for your next
  message instead of telling the model to keep working or call `task_complete`
  (a chat used to answer "Hello! How can I help you today?" by starting to run
  tools). `garuda chat` behaves the same; `garuda run`, flows, starters and evals
  still nudge (see [the loop](../how-it-works/native-harness-loop.md)).

A tool call that needs approval shows a card just above the message box, on
screen wherever you are in the thread, with **Allow** and
**Deny**, the same words as everywhere else on the dashboard. The chat's poll is
also its heartbeat: while a turn runs or an approval waits, it keeps going when
the tab is in the background or you are on another dashboard page (the
approvals button then shows a count, and so does Chat inside Start). The same holds for every chat the tab has open:
**New chat** inside a chat starts another without dropping the first, and while
you work in one, the others that wait for an answer are listed above it with a
link back (and marked in the New chat page's list of open chats). An approval
nobody answers is denied after five minutes, also while the tab is open; ending
the chat denies it at once. Once the tab is closed, the server denies the waiting
approval after a 90-second grace window, so the run is not blocked for the full
five-minute timeout. 90 seconds is longer than the slowest heartbeat a
background tab can send (browsers may wake a long-hidden tab's timers only once
a minute). The transcript says who decided each denial: **denied by you**,
**the dashboard stopped watching**, **nobody answered** within the timeout, or
**the chat was closed**; when the dashboard has no record that is certainly this
approval's, it says who decided is unknown. A second answer to the same approval gets a 409 that
names the first outcome.

## Approvals

The Approvals page lists every approval waiting in an interactive session (a
`garuda chat`, or a dashboard conversation), every request a background flow
step parked in its session's file channel, and the asks of flows started from
this dashboard. It answers a session-file request by writing a session-bound
answer for the session's approval broker. A successful response
means "answer recorded", not "the tool will run": the broker checks the
session, request digest, nonce, expiry and permission ceiling, and records one
decision.

- The header counts what can still be answered, as the count in the top bar does;
  expired requests are listed apart under **Expired** (the broker denies them).
  A request whose owner, the process that would act on the answer, is proved
  gone (a dashboard or step that was killed) is not listed or counted anywhere,
  since answering it is refused (`owner_gone`, 410); nor is any request of a
  session whose work has ended. The session's `approval_summary` still counts it
  as requested, under the `unanswered` outcome.
- The page refreshes every 5 seconds while the tab is visible. A new request
  appears and an answered or withdrawn one goes away without rebuilding the
  other cards, so nothing moves under the pointer.
- Both buttons are disabled while an answer is in flight. The page sends the
  digest it showed you. A request that changed since is refused
  (`stale_request`, 409); a second answer, or one after the decision, loses
  (`already_answered`, 409); an expired request is refused (`expired`, 410)
  and denied. The card shows the server's message, code and status.
- If the browser abandons an approval it was polling, Garuda denies it instead
  of leaving the run blocked.
- How long a request waits, by kind (the page says so under **How long a request
  waits**):
  - a session-file request (a chat, a background flow step) waits until its
    expiry, shown on its card: 300 s, or for a background step
    `approvals.park_timeout_sec` (300 s by default, 30 s to 24 h). After that
    it is denied, and an answer is refused (`expired`, 410);
  - a flow started from this dashboard asks here directly, also when the step
    runs in its own role worker process: the answer is the decision at once.
    It is denied after its timeout unanswered (5 minutes), about 90 seconds
    after no dashboard tab is watching its run, or at once if the dashboard
    stops (the step's process sees its parent gone and takes that as a
    denial).
- Headless runs (`garuda run --bg`) deny approvals at once, so they never
  appear here.

## Usage

`#/usage` answers three questions on one screen: how much you used, what it cost and how
close you are to a limit. It reads the
[usage ledger](../features/usage-and-limits.md#the-usage-ledger) for the last 24 hours, 7 days
or 30 days (rolling UTC windows). Opening it starts no harness and calls no model.

From top to bottom:

- **One large figure.** Normally the tokens recorded. When less than half of your sessions' token
  use is known (a Codex session, or an older Claude Code version), a token total would look far too small. Then
  the page leads with the cost that covers more sessions, or, when there is no cost either, with
  the number of sessions. A line under the figure says what is missing, for example *Not
  complete: 4 of 35 sessions reported no tokens*.
- **Beside it:** the **metered cost** of native calls and the **reported cost**, which is the harness's
  own estimate (the two are never added together), the share of input tokens **read from cache**,
  the **speed** of the latest 50 native calls (output tokens per second, waiting time included) and
  the sessions **active now**. A flow and its running step count as one.
- **The split by model.** The five largest have their own colour and the rest are together. A model
  whose harness reported nothing is a dashed box with a "?", never drawn to scale.
- **Limits**, one row per harness that ran in the last 31 days or has a recorded reading: what is left, when it
  resets and when that was read. Claude Code gives no percentage, so its row shows its status
  (*Available*, *Close to the limit*, *Limit reached*) and reset time. After a reset the old figure
  is dropped until there is a new reading. **Check again on Connections** opens the page that can ask again.
- **The chart**, per day, or per hour for 24 hours, in UTC. Point at a bar, tap it, or use the arrow
  keys to read it. A dashed box or cap means that some or all of it was not reported.
- **Since** the first date on record: the busiest day, the most used model, the days with work and
  all recorded tokens. The ledger keeps 13 months, so this is not your whole history.
- **Details and export** holds every table: work type, model, harness × model, day or hour, role,
  origin (run, subagent, flow, consult) and project (its folder's name, or its opaque ID when no
  saved session names one), with the median tokens and duration per native call.

How to read the figures:

- **Units stay apart.** Native calls, external-harness turns and snapshots are
  different measures. Percentages compare native calls only, and the page
  lists what it left out.
- **Unknown cost is never zero.** A range of unpriced calls reads *unknown*; a
  mixed one shows the known sum beside the number of unpriced records.
- **Unknown tokens are never zero either.** Calls that recorded no token count
  read *unknown*, and a mixed row shows the known sum beside how many calls
  recorded none.
- **The harness's own cost has its own line** in the Cost tile under Details, for example
  *Reported by the harness: $0.0200 from 1 session*. It is the harness's
  estimate, counted once per harness session even after a resume, and never added
  to the metered cost. See
  [Cost reported by the harness](../features/usage-and-limits.md#cost-reported-by-the-harness).
- **ACP turns read *not metered*** while external harnesses' usage is recorded
  only as adapter snapshots (running figures, never summed); the tile counts
  those reports and the sessions that sent them.
- **Export CSV / JSON** downloads fixed schema fields: identities and counts,
  no text, paths or account names. The CSV's `time` is a UTC date and time a
  spreadsheet can read; the JSON's is epoch seconds.
- These statistics are a report. They never choose a harness or model.
- After project-key recovery, usage groups old IDs through verified aliases;
  an unfinished recovery refuses grouped reporting until
  `garuda doctor --recover-project-ids` completes. Raw exports keep each
  record's original ID.

## Providers

`#/providers` shows a card per harness and per API provider: whether it is
installed, its last recorded **login** check with when it was taken
(**checked 3d ago**; `not checked` until a check runs), and its **limits**.
Runtimes, Providers and Setup all show this one recorded check, so they never
disagree. Reading any of these pages runs no login check and changes
nothing; only **Refresh** (write mode, here or **Refresh login checks** on
the Runtimes page) renews it by running each harness's documented status
command. A limit reading shows its age the same way (**observed 3d ago**).

- A limit always carries its source and when it was observed. It reads
  **unknown** unless Garuda proved that source for the exact version (Claude
  Code has no documented non-interactive source), **known** for a minute after
  a reading, then **stale** with its age. A different version, or a source
  without exactly one account, is flagged.
- A limit **event** reads `active` while its reset is ahead, `expired` once
  past, and `historical` when no reset time was reported. Only an active,
  fresh, same-account reading can make a role's fallback
  [skip that harness](../use-cases/advanced.md#skip-a-harness-whose-subscription-limit-is-used-up).
- **Observed use** over 5 hours, 7 days and 30 days is labelled *through Garuda
  only*: use outside Garuda draws on the same quota.
- **Native model loop** lists the default model and every `settings.yaml`
  alias with its endpoint and credential state: `ready` (a key variable is
  set, or the alias names an `api_base`), `missing_key` (with the variable to
  set), `subscription` (refused), or `unknown` (a provider whose credential
  Garuda cannot see, not refused). It reads whether a variable is set, never
  its value, and contacts nothing. The Chat page offers the same rows.
- **Refresh** (not in `--read-only`) re-runs the documented status reads and
  never sends a prompt.

## Connections

One page for every subscription Garuda can work with: Claude Code, Codex, Cursor, OpenCode,
Goose, Pi and oh-my-pi. Open `#/connections`.

- The first line says how many are logged in and which one needs you.
- Each card says **Logged in**, **Logged out** or **Unknown**, when that was last checked, which
  roles use it, whether work is running on it, and how much of its limit is left when the vendor
  tells.
- **Log in** opens a window that walks you through the vendor's own sign-in. **Log out** and
  **Switch account** are next to it on every card that is logged in.
  [What the window does](#log-in-to-a-runtime).
- **Check now** asks each tool again. Opening the page never does.
- Tools that are missing are listed under **Not on this computer** with the vendor's install
  command and a **Copy** button. **Its connector for Garuda is not installed** means the tool
  itself is there, and only the program Garuda starts it through is missing.
- **API keys** says whether the key of each model you set up for Garuda's own agent is set, and
  the line that sets it. Keys are never typed into the page.
- **Which model each role uses** lists your roles. Change them in `garuda.yaml`.

## Setup

`#/setup` is a read-only view of what is configured and what is wrong:

- **Diagnostics** for configuration, each harness your roles use, leases and
  unpublished worktrees, each with a code and a fix you can copy (the same
  as `garuda doctor`, except that a login shows its last recorded check and
  its age instead of running it; the version command of each harness your roles use
  does run, and no prompt is sent). Counts per level come first, errors are
  listed before warnings, and a code that repeats more than three times (one
  `lease.stale` per crashed run, say) folds into one expandable row.
- The **role table**: each role's harness, exact model, effort, permissions
  and write policy, harness mode (**by permissions** when the role names
  none), agent and fallback chain.
- The **flow list**, marking packaged flows and naming any role a flow needs
  that you haven't defined.
- **Where each value came from**: package, your file, the project's trusted
  file, or the command line, plus anything a project file asked for that is
  withheld until you trust it.
- **Consults**: who may consult whom, the limits, and which adapter versions
  proved the consult transport.
- **Agents**: each agent's source and `extends`, shadowing, the settings it
  declares and where each came from, its definition digest, and its static
  prompt digest with each section's size and estimated tokens. It never shows
  instruction or prompt text (use `garuda agent show NAME` for that). An agent
  that can't resolve is listed with a stable diagnostic code and no source
  text; run `garuda agent check NAME` locally for details.

To change anything, edit your `garuda.yaml` or run `garuda init`.

## Runtimes

The Runtimes board works with the trusted runtime catalog and saved sessions.
A dashboard chat can run on a ready harness from the Chat page's **Runtimes**
group (see [Chat on a runtime](#chat-on-a-runtime)); the board adds:

- runtime health, login state (the recorded login check and its age, the
  same reading Providers and Setup show; opening the board never runs it, and
  **Refresh login checks** renews it in write mode), version, capabilities,
  setup guidance, and
  vendor-reported quota where available, without inventing missing data. An
  unavailable row says why, for example `adapter not found: claude-agent-acp`:
  health is about the executable Garuda launches, which for Claude Code and
  Codex is an ACP adapter, while the login check runs the vendor CLI itself, so
  a harness can be logged in and still unavailable until you install its adapter;
- **Log in** and **Log out** on a runtime's row (see
  [Log in to a runtime](#log-in-to-a-runtime)), and **How to install** when its
  executable or adapter is missing;
- a preview and an explicit **prepare** step for a native-to-ACP handoff;
- the session's own changes, separated from changes that were already in the
  workspace; and
- recovery: classify a session, or run recovery.

The session fields suggest recent session ids and the target field suggests
runtime ids; clicking a runtime fills the target and updates an earlier automatic
selection. Editing the target keeps your value when you click another runtime;
the other session fields also keep what you typed.
Prepare and recovery controls are disabled in `--read-only`. See
[External harnesses](external-harnesses.md) for ownership, verification and
handoff failure semantics.

### Log in to a runtime
The **Log in** and **Log out** buttons on a runtime's row open the same window as the
[Connections](#connections) page. It runs the harness's own documented command, the one its
manifest names, on the machine the dashboard runs on:

| Runtime | Log in | Log out |
|---|---|---|
| `claude` | `claude auth login` | `claude auth logout` |
| `codex` | `codex login`, or `codex login --device-auth` with a code | `codex logout` |
| `cursor` | `agent login` | `agent logout` |
| `opencode` | `opencode auth login` | `opencode auth logout` |
| `omp` | `omp login` | `omp auth-broker logout` |

These are the commands each vendor's own `--help` documents. Goose and Pi have none that a page
can run: Goose signs in through its setup screen (`goose configure`) and Pi inside its own app
(`/login`, `/logout`). Their cards show those steps with a **Copy** button. The same goes for a
runtime of your own whose manifest names no `login.argv` or `login.logout_argv`.

What to expect from the window:

- A button opens the vendor's sign-in page, and **Copy link** copies its address. A device code is
  shown large with **Copy code**.
- When the command shows a menu, its options are buttons. When it waits for a code from the
  sign-in page, a field appears for it.
- Garuda never takes an API key or a password. When the command asks for one, the window says to
  answer it in a terminal.
- **Log out** asks first. It says which roles use the tool, that your terminal is signed out too
  (both share one login), and which flows are using it right now. **Switch account** logs out and
  then starts the login.
- When the command ends, Garuda runs the login check again and shows what the check says. A logout
  that changed nothing reads "Still logged in". Goose, Pi and omp have no check, so they read
  "Unknown".
- Claude Code and Codex are also checked before a run. The check of Cursor and OpenCode runs only
  when you press **Check now** and after a login or logout; it never stops a run.

The command stops when you press **Cancel**, leave the page or close the tab, after 10 minutes, or
when the dashboard stops; its whole process group is killed. One login per runtime runs at a time.
Logging in and out are write actions: a `--read-only` dashboard refuses them and says how to
start it without that flag.

## Grounding files and URLs

In a conversation, uploads and URL sources are saved under `grounding/` in the
selected workspace. The agent reads them with its normal tools instead of
placing the whole source in the first prompt. URL retrieval uses the same
SSRF-vetted fetcher as `web_fetch`.

Uploaded or fetched content is still untrusted input. It can't grant itself
tool authority, but its contents can reach the selected model when the agent
reads it.

## HTTP API

Every request passes the same `Host` and `Origin` checks. Every `/api/` route
also needs the dashboard token in the `X-Garuda-Token` header; the page shell
(`/`, `/index.html`, `/favicon.ico`) and `/static/*` are served without it by
design, because they carry no session data and must load before the page can
send the header.

Write routes are refused in `--read-only` (`503 read_only`, whose message names
what was refused: a conversation, Stop, an approval answer, a provider refresh
and so on).

<details class="note" markdown>
<summary>Request limits</summary>

The HTTP transport checks Host, Origin and token before reading request bodies.
`Content-Length` must contain only decimal digits. Invalid values, differing
duplicate lengths and any `Transfer-Encoding` receive HTTP 400; lengths above
12 MiB receive HTTP 413, without reading the body. Header refusals close the
connection so an unread body cannot become another request.

The dashboard allows up to 32 simultaneous connections, each with a 30-second
read timeout; one more is answered `503` with `Retry-After` and the message
*too many open dashboard connections; close some tabs*.

</details>

<details class="note" markdown>
<summary>Errors</summary>

Every API error is JSON, `{"error": {"code", "message"}}`, with the
same security headers as any response. `400 invalid_request` means the request
itself was wrong (a malformed session id, query parameter or JSON body). A
fault while serving a valid request is `500 internal_error`, logged with its
traceback on the server; the response carries no internal detail.

One damaged session is `409 session_unreadable` on its own routes (a session id
longer than 255 characters is malformed, not unreadable); one still being
written by a non-atomic writer is `503 session_being_written` with
`Retry-After`. An agent loop that does not answer in time is `504 unavailable`.

</details>

<details class="note" markdown>
<summary>List responses and runtime discovery</summary>

`/api/runs`, `/api/sessions`, `/api/inbox` and
`/api/overview` carry `unreadable_sessions: {"count", "ids", "being_written"}`
(at most 50 ids; the count is exact). The lists are served from an in-memory
index of session records only: queue positions, approvals, leases and flow
journals are read on every request.

A record is re-read when its `meta.json`, its session directory or its
publication policy record changes, and sessions created or deleted since the
last request are noticed. Listing never waits on a writer: a record locked
mid-publication shows its previous version, or with none is listed under
`being_written` and read again on the next request.

Records over 1 MiB are reported unreadable rather than read.
`/api/runs/<id>/buffers` and `/api/memory/proposals` take `limit` (default 200,
at most 1000) and report `total`; `/api/runs/<id>/raw` refuses a document over
16 MiB with `413 too_large`.

Every list route reads `limit` the same way: an integer >= 1, and anything else
(`0`, a negative number or a non-integer) is `400 invalid_request` rather than
an empty page or an ignored value. `/api/inbox` returns every pending approval
unless `limit` caps the rows (longest waiting first); its `total` counts them
all.

**Runtime discovery.** `/api/runtimes`, `/api/runtimes/<id>` and
`/api/providers` share one harness discovery for 30 seconds, so moving between
those pages doesn't re-run every harness's version and status checks. A
runtime's detail on its own checks only that runtime. **Refresh** on the
Providers page discards it.

</details>

The main routes:

| Route | Purpose |
|---|---|
| `GET /api/flows` | Every available flow for an allowlisted `workspace` index: source, file and trust, steps, roles, missing roles, typed `error`, `readiness`, `pipeline`, and `start` (`supported` and `reasons`), with `host` and recorded `logins`; a pure read, also read-only |
| `GET /api/flows/<name>` | One flow, the same fields; `404` when no flow has that name in the workspace |
| `GET /api/scenarios`, `GET /api/scenarios/<id>` | Installed starter library/detail and configured readiness; optional allowlisted `workspace` index |
| `POST /api/scenarios/preview` | Pure compilation: `starter_id`, bounded `inputs`, optional integer `workspace`; also available read-only |
| `POST /api/scenarios/start` | Write-mode Linux flow admission: exact `operation_id`, `starter_id`, `inputs`, `workspace`, `preview_digest`, and `authority_digest` |
| `POST /api/scenarios/resume` | Write-mode owned resume of a dashboard-started flow: exactly `operation_id` (a new UUIDv4, reused on a retry) and `session_id` (the flow session); answers like start (`201` new, `202` admission pending, `200` an existing operation) with the operation projection plus `kind: "resume"`, `session_id` and `resumes` (the start operation ID) |
| `GET /api/scenario-operations/<operation_id>` | Durable admission/flow projection for polling and approval-heartbeat refresh; a start a resume continued projects its own outcome with `resumed_by` |
| `GET /api/scenario-runs/<id>` | Shared selected-session evidence; `limit` 1–200 and non-negative `offset`, optional workspace index for names |
| `GET /api/runs`, `GET /api/runs/<id>` | Runs (`q`, `status`, `agent`, `model`; `limit` up to 500 and `offset` page the whole store; the reply carries the true `total` and every `agents` name) and one run's trace. `status` is an outcome, `running`, `waiting`, `queued`, `paused` or `no_outcome`; each run carries `run_state`, and a failed one's trace its `failure_evidence` |
| `GET /api/runs/<id>/tail` | Poll a run for new events |
| `GET /api/sessions` | Newest first: `limit` an integer >= 1 (default 100, capped at 500), `offset` >= 0, `q` (search) and `state` (a state label) filter across every session. `sessions` holds each row: the four facts, the derived `crashed` label, `pause` (why a stopped flow is paused on a resumable stop, or `null`), queue position, worker, approvals waiting (`approvals_pending`, of which `approvals_live` not expired), agent digest, resume provenance; with `total`, `matched`, `counts` (per state label, after the search), `next_offset` and `unreadable_sessions` |
| `GET /api/activity` | The Activity list, work going on now first: `q`, `status`, `flow`, `model` and `agent` filter the whole store; `limit` and `offset` page it; `fold=0` includes old runs without an outcome and `steps=1` the steps inside flows. `rows`, with `total`, `matched`, `counts`, `folded` (how many were left out), `next_offset`, the `flows`, `models` and `agents` to filter by, and `unreadable_sessions` |
| `GET /api/sessions/<id>` | One session, with pending approvals (counted as on its list row and in the inbox), `approval_summary` (every ask: `requested`, `allowed`, `denied`, `by_outcome`, and `pending` while one can still be answered), its stored `final_message`, `files_changed`, `ended_at`/`duration_ms`, `starter_origin` and, for a flow, its steps, attempts, review outcome and `flow_progress`; `flow.orchestrate` holds the task table of a flow with an `orchestrate` step and is absent otherwise |
| `GET /api/sessions/<id>/stream` | Live events as server-sent events (the run's page polls `/api/runs/<id>/tail` instead) |
| `GET /api/sessions/<id>/picture` | What the flow picture draws: steps, tasks, roles, harnesses and usage, unrecorded values as `null`. 404 for a session that is not a flow |
| `GET /api/sessions/<id>/conversation` | The Models used, links and lanes data |
| `POST /api/sessions/<id>/cancel` | Stop a background session (write) |
| `GET /api/overview` | Home's sessions, selected from every session: crashed, waiting and paused sessions (each list `items`, at most 50, and `total`), running sessions with a flow's in-flight step and `flow.steps` (each step's `id`, `state` and `tasks`), `recent` (the last 8 finished sessions), `finished` (the last 8 finished runs, without the sessions of flow steps and consults, and without paused flows), `resume_check` on the newest paused flows a dashboard started, and approval counts (`waiting` includes `live`, the asks this dashboard holds for flows it started) |
| `GET /api/today?since=<epoch seconds>` | Home's figures since the reader's day began (`since`, at most 27 hours ago): `finished`, `tokens` (`state` is `none`, `unknown`, `partial` or `known`), metered `cost`, the harnesses' own `reported_cost` kept apart, `no_tokens` and `no_cost` (the harnesses that left a figure out), and `still_open` |
| `GET /api/inbox` | Every pending approval across every session, with the digest an answer must bind (`approvals`, from the session files, as the CLI reads them), and `live`: the asks this dashboard holds for flows and runs it started, each with its `owner`, `digest`, operation, session and the broker's timeout and grace; listing them refreshes no heartbeat |
| `POST /api/sessions/<id>/approvals/<approval>` | Answer one: `{"allow": true, "digest": "…"}` (write) |
| `GET /api/usage?range=24h\|7d\|30d` | Usage statistics. `measures` and every table row carry `cache_read_tokens` (`null` when no call reported it), `cache_read_unknown` (calls that did not) and `cache_hit_rate`. `reported_cost` holds the external harnesses' own cost figures: `state` (`none`, `unknown`, `partial`, `known`), `known_usd`, `sessions` and `sessions_unknown`, in total and per `harness_model`, `daily`, `by_project` and `by_session`. For the page's first screen: `overview` (`lead`, and `tokens`, `metered` and `reported` with their state, in total, per model and per day or hour; `speed`), `active_sessions`, `limits` (the last recorded readings) and `ledger_empty` |
| `GET /api/usage/history` | All-time figures over what the ledger still keeps: `since`, `tokens`, `busiest_day`, `top_model`, `days_with_work` |
| `GET /api/usage/export?range=…&format=csv\|json` | Usage export |
| `GET /api/connections` | One card per harness: `state` (`ready`, `signed_out`, `unknown`, `not_installed`, `off`), `commands`, `manual` and `install` steps, limits, roles and the unfinished work that uses it; plus `keys` (names and whether they are set, never a value) and `roles`. Runs no login check |
| `GET /api/providers`, `POST /api/providers/refresh` | Provider cards and `native_models` (credential state per configured model); refresh (write) |
| `GET /api/setup` | The Setup view |
| `GET /api/memory/proposals` | Pending memory note proposals (read-only) |
| `GET /api/runtimes`, `GET /api/runtimes/<id>` | Runtime list and detail; each record also carries `login_command` and `logout_command` (the manifest's documented commands, or `null`) and `unavailable_reason` (`null` when available) |
| `POST /api/runtimes/<id>/login` | Run the runtime's documented command under a dashboard terminal (write). `action` is `login` (default), `logout` or `device-login`. `201` with its state, `400 no_login_command` when the manifest documents none, `409 login_in_progress` while one runs for that runtime, `409 runtime_in_use` for a logout while unfinished work uses it, unless the body has `"while_running": true` |
| `GET /api/runtimes/<id>/login?login_id=…` | The login's `state` (`running`, `checking`, `succeeded`, `failed`, `cancelled`, `timed_out`), redacted `output`, `links`, `sign_in_link`, `codes`, `prompt` (the question on its screen and its options), `awaiting_input`, `exit_code`, `error` and the re-run `login_check` (write); polling it is the login's heartbeat |
| `POST /api/runtimes/<id>/login/input`, `POST /api/runtimes/<id>/login/cancel` | Answer the command with `login_id` and exactly one of `text` (a line), `choose` (an option on its menu) or `search` (that menu's filter), or kill its process group (`login_id`) (write). A question for a key or password is refused with `409 secret_input` |
| `GET`, `POST /api/runs/<id>/handoff` | Preview and prepare a handoff |
| `GET /api/runs/<id>/diff` | Session workspace delta |
| `GET`, `POST /api/runs/<id>/recover` | Classify and run recovery |
| `GET /api/health`, `GET /api/config`, `GET /api/agents` | Version, mode and capabilities; what the chat form may offer (`native_models`: the default and each configured alias with its credential state; models this machine ran, modes, agents, allowlisted workspaces by index, permission modes up to the ceiling, `workspace_kind` and the `workspace_kinds` a request may ask for); agent list |
| `POST /api/chat`, `GET /api/chat`, `GET`, `DELETE /api/chat/<id>` | Open (`400 model_credential_missing` when the model has no usable credential, before anything opens; with `runtime`, a chat on an external harness, refused with `harness.*`/`role.*` codes when it is not ready), list, read (also the chat's heartbeat) and close a chat (write) |
| `GET /api/chat/runtimes` | The picker's **Runtimes** group: each external harness with its readiness, models and the permissions it can honour (write mode; runs no login check) |
| `GET /api/chat/<id>/transcript` | A harness chat's transcript in the tail shape (`?offset=`); kept only while the chat is open (write) |
| `POST /api/chat/<id>/turn`, `POST /api/chat/<id>/stop` | Send one turn (`{"task": "…"}`; `409 turn_in_flight` while one runs), or stop the turn in flight without ending the chat (write) |
| `GET`, `POST /api/chat/<id>/sources` | List, or add, a chat's grounding files and URLs (write) |
| `GET /api/approvals`, `POST /api/approvals/<ask>` | A chat's pending asks (polling them is the heartbeat), and answer one with `approved`, `owner` and `digest` (write) |
| `GET /api/jobs/<id>`, `POST /api/jobs/<id>/cancel` | One chat turn's job, and cancel it (write); `410 expired` once the job is no longer in memory (read its run instead) |

<details class="note" markdown>
<summary>Starter preview and start requests</summary>

Starter preview accepts field data, never runtime, flow or catalog definitions,
and cannot grant cross-project context access. Explicit Build and check uses
`remedy: "build-and-check"` with `starter_id: "build-review"` and optional
`checks`; it reuses the same role-run preview owner. Normal
source/private-store authorization and request body limits apply.

Start accepts exactly the fields in the table; `operation_id` is a canonical
UUIDv4 and both digests are lowercase SHA-256 values returned by the matching
preview. The server recompiles and derives current authority; browser-supplied
envelopes, paths, definitions and executables are never accepted as authority.

The same token, Host, Origin, workspace allowlist and body limits apply.
Read-only mode refuses both operation routes.

</details>

<details class="note" markdown>
<summary>The live stream</summary>

Each event's `id` is a byte offset into the session's log,
so reconnecting with `Last-Event-ID` continues with the next event. Both the
run tail and the session stream skip complete records larger than their 4 MiB
window by scanning to the next newline with bounded memory. The tail counts
these records in `malformed`; the stream reports a `skipped` event with a
`malformed` count. Later events remain available, and the persisted log is
unchanged. A torn final record keeps its cursor until its newline arrives,
including when it is oversized.

If reading the session fails mid-stream (its record is locked or damaged), the
stream sends an `error` event, `{"error": {"code": "stream_failed", …}}`, whose
`id` is the last delivered offset, and closes cleanly for the client to
reconnect.

The stream sends a heartbeat every 15 seconds, ends with an `end` event once
the session is finished and a poll delivers no records and makes no cursor
progress, including a torn final append, and closes after a minute for the
client to reconnect. A browser `EventSource` can't send the token header, so
read it with `fetch`.

</details>

<details class="note" markdown>
<summary>Jobs</summary>

A chat turn returns a `job_id`. `GET /api/jobs/<id>` answers
`job_id`, `session_id`, `task`, `state`, `done`, `error`, `success` and
`turns`. `state` is `queued`, `running`, `succeeded`, `failed` or `cancelled`.
`success` is `null` while the job is queued or running, `true` for `succeeded`,
`false` for `failed` (the run raised, or ended unsuccessfully), and `null` for
`cancelled`, which stopped before it reached a verdict.

Read `state` or `done` to tell a cancelled job from an unfinished one. `garuda
serve`'s `status` method uses the same rule.

</details>

Resume refusals are listed in [Resume a dashboard flow](#resume-a-dashboard-flow).

## The JSON-RPC service is separate

`garuda serve` is not the dashboard. It is a JSON-RPC 2.0 service over HTTP
POST for editors and scripts: bearer-token authentication (generated and
printed on loopback when you set none), `submit`/`status`/`events`/`result`/
`cancel` jobs, and the runtime list, inspect, handoff, recover and support
methods. Its jobs run Garuda's native agent with a model key; it does not start
flows or external harnesses. The main flags are `--host` and `--port` (default
`127.0.0.1:8765`), `--token` (or `GARUDA_SERVE_TOKEN`), `--workspace`,
`--agent`, `--allow-agent`, `--permission-ceiling` and `--max-jobs` (default
4). Requests, methods and limits:
[Call Garuda over HTTP](../use-cases/automate.md#call-garuda-over-http); every
flag: [CLI reference](../reference/cli.md).

## Safety model

| Control | Limits |
|---|---|
| Capability token | Who can call dashboard routes |
| Loopback bind | Network exposure |
| Workspace allowlist | Which directories conversations and starter previews can use |
| `--max-permission` | What a browser request can ask for, including any subagents it starts |
| `--web-workspace-kind` | The least confined workspace a conversation can run in |
| `--allow-agent` | Which agents a request can name; a request never sends a definition |

A browser request can ask for the `--max-permission` posture or a stricter
one, never a looser one, and subagents that run starts stay within the same
ceiling. External harnesses (Claude Code, Codex and others) are different:
Garuda launches the harness you logged in to and records its approvals,
session state, leases and workspace changes, but it does not enforce native
tool permissions or completion checks inside it. The harness edits and runs
commands with its own authority; read
[External harnesses](external-harnesses.md#native-and-acp-behavior-differ)
before using one on untrusted code.

**Runtime login.** **Log in** runs only the command the trusted manifest names
(`login.argv` or `login.logout_argv`); the browser sends a runtime id and an
action, never a command, and what you type is written to the command's terminal
as input, never placed on a command line or passed to a shell.

The command gets the login checks' minimal environment (`PATH`, `HOME`, `USER`,
`LANG`), not the dashboard's, so neither the dashboard token nor a provider key
reaches it.

Garuda never reads, writes or parses the credentials the vendor command stores:
success is decided by the runtime's existing login check. The output is kept in
memory only, redacted before it is sent, with your own input masked in its
echo; the server log records only that a login started and how it ended.

It needs write mode and passes the same token, Host and Origin checks as every
other write. A runtime disabled in global settings (`disabled_runtimes`) offers
no buttons and its login routes refuse with `409 runtime_disabled`.

Input is accepted only while the command is asking for it (`409
not_awaiting_input` otherwise), one line of at most 4095 bytes; a command that
stops reading its terminal gets `409 input_not_read` instead of holding the
request.

<details class="note" markdown>
<summary>Known limits of runtime login</summary>

- A process the command starts in a new session of its own (`setsid`) is
  outside its process group, so Cancel and the timeout don't reach it; and if
  the dashboard is killed outright (`SIGKILL`), a running login's process group
  is left behind.
- Masking what you typed is exact-substring: an echo the command reformats or
  splits is not masked.
- Redaction removes token-shaped text, not an OAuth callback's `code=` value; the
  transcript is shown only to the holder of the dashboard token and never
  logged.
- The process group is signalled by its id, so there is a small window in which
  a reused id could be signalled after the group has already exited.

</details>

See [Workspaces and sandboxes](../harness/workspaces.md) and
[Permissions](../harness/permissions.md) for workspace and permission
guidance. Run the opt-in real-browser checks in
[Browser checks](../development/browser-checks.md) after changing dashboard
behavior or presentation.

Closing a chat cancels and waits for its active turn before closing the
session, capturing final workspace evidence and releasing the workspace.
Cancellation of the close request does not abandon this cleanup; another chat
cannot acquire the workspace while the previous turn is still settling.

## Next steps

<div class="grid cards" markdown>

-   :material-monitor-dashboard: **A short tour of the pages**

    ---

    Watch background runs, worktrees and approvals together.

    [:octicons-arrow-right-24: Level 4](../use-cases/parallel.md#watch-it-all-in-the-dashboard)

-   :material-package-variant-closed: **Preview or start a Starter**

    ---

    The five packaged workflows, from the browser.

    [:octicons-arrow-right-24: Ready-to-use workflows](../use-cases/workflows.md#preview-or-start-in-the-dashboard)

-   :material-sitemap-outline: **What a flow page shows**

    ---

    Roles, steps, artifacts and reviews.

    [:octicons-arrow-right-24: Workflows](../workflows/index.md)

-   :material-shield-lock-outline: **Choose a workspace boundary**

    ---

    Decide how confined a run is before you allow write mode.

    [:octicons-arrow-right-24: Workspaces and sandboxes](../harness/workspaces.md)

</div>

More: [Sessions](../harness/sessions.md) explains what a session records.
