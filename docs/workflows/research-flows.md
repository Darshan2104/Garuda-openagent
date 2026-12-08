# Research flows

A **research flow** answers a question from the web with several agents. A
`delegate` step's **lead** reads the question, writes a short plan and gives
each **worker** one task; the workers search and fetch public web pages at the
same time, each in its own session, and return condensed notes with their
sources; the lead reads the notes and either starts another round or writes
the summary. The packaged `research` flow adds a `cite` step that puts a
citation from the notes after each claim of the summary.

Use it for a question that splits into parts that can be looked up
independently: a comparison, a survey of a topic, a question that needs
several sources. For a single fact, one `garuda run` is cheaper. The design
follows the orchestrator-worker pattern described in Anthropic's engineering
post [How we built our multi-agent research system](https://www.anthropic.com/research/multi-agent-research-system).

## Quick example

Define the three roles the packaged flow names, on Claude Code, in your user
file:

```yaml
# ~/.agent/garuda.yaml
version: 1
roles:
  lead: {harness: claude, model_id: opus, permissions: smart}
  researcher: {harness: claude, model_id: sonnet, permissions: smart}
  citer: {harness: claude, model_id: sonnet, permissions: smart, harness_mode: default}
harnesses:
  claude: {max_parallel: 4}
```

Then run it from a terminal, in a small Git directory:

```bash
garuda config check
garuda flow list
garuda config show --flow research
garuda flow run research -t "How do the EU AI Act's obligations for general-purpose AI models differ from the US approach as of 2026?"
garuda flow show latest
```

The annotated version of these roles is the
[research-flow example](examples.md#research-flow). The packaged flow is:

```yaml
research:
  description: A lead researcher delegates to parallel subagents, then a citation pass.
  steps:
    - {id: research, delegate: {lead: lead, worker: researcher, max_workers: 4, max_rounds: 2},
       outputs: [notes, summary]}
    - id: cite
      role: citer
      inputs: [notes, summary]
      outputs: [summary]
      prompt: |
        Add a citation after every claim in the summary that a source listed in the notes
        supports, and list the sources at the end. Mark a claim with no supporting source
        as unsupported; never invent a source. Change nothing else.
```

To change it, copy it into your file with `garuda config show --flow research`
and edit it; a flow of the same name in your file replaces the packaged one.
Any flow may use a `delegate` step: it is one of the three step kinds
([Defining a flow](defining-flows.md#delegate-steps)).

## How a round works

`max_rounds` counts worker rounds. The lead takes up to `max_rounds + 1`
turns, each a **fresh session**; nothing depends on a session's own memory,
because Garuda re-sends what it recorded on every turn.

1. **Lead turn 1** must delegate: its reply ends with a `tasks` block (and
   optionally a `plan` block before it). A summary on turn 1 is refused.
2. **Round 1**: Garuda starts one worker session per task, in parallel, at
   most `min(max_workers, harnesses.claude.max_parallel)` at once; the others
   wait for a slot. Each worker returns one `notes` block.
3. **Lead turn 2** gets the plan it wrote, the tasks issued so far, every
   worker's notes (fenced), the list of tasks that failed with Garuda's
   reason, and how many rounds remain. It ends with either another `tasks`
   block (round 2) or a `summary` block (the step is done).
4. The **last turn** (`max_rounds + 1`) must end with a `summary` block; a
   `tasks` block there is refused.
5. The **cite step** runs as an ordinary step: it receives every worker's
   notes and the lead's summary as inputs and outputs the cited summary.

A reply Garuda cannot use (no block, both blocks, an invalid task list, a
summary on turn 1, tasks on the last turn) gets **one more lead session** for
that turn, with a `[garuda]` line naming the problem. If that reply cannot be
used either, the step stops with `flow.tasks_invalid` (a bad task list) or
`flow.output_missing` (no summary). A `plan` block is optional; the latest one
is kept and re-sent on later turns.

### The tasks block

The `tasks` block is strict JSON: a list of 1 to `max_workers` objects, each
with exactly these five keys, every value a non-empty string:

| Key | Limit | What it says |
|---|---|---|
| `id` | lower-case letters, digits and hyphens, starting with a letter or digit, at most 32 characters, unique in the list | The task's name. Garuda labels its worker `r<round>-<id>`, such as `r1-eu-policy` |
| `objective` | at most 2,000 characters | What to find out |
| `output_format` | at most 1,000 characters | How to report it |
| `sources` | at most 1,000 characters | Which sources to use or prefer |
| `boundaries` | at most 1,000 characters | What is out of scope |

```text
<garuda-artifact type="tasks">
[{"id": "eu-gpai", "objective": "List the EU AI Act obligations for general-purpose AI models and their dates",
  "output_format": "Bullets, one obligation each, with its article", "sources": "EUR-Lex and the AI Office",
  "boundaries": "Not high-risk systems; not national laws"}]
</garuda-artifact>
```

More tasks than `max_workers` make the list invalid; Garuda never cuts it.
Secrets in the tasks are redacted before they are stored or sent. The tasks
live in the step's progress file, not as an artifact: no other step can take
`tasks` as an input.

### Workers and their notes

Each worker gets the overall task as background, its one task (fenced), the
worker rules and the output instructions. It returns one `notes` block of at
most 8,000 characters (counted after redaction), ending with `Sources:`, one
URL per line with what it supports. A worker whose block is missing or
malformed gets the one-turn [repair](long-running-steps.md#the-repair-turn);
a notes block over 8,000 characters fails the worker without a repair.

A worker **fails** when its session fails or is refused, when it runs past its
deadline or is silent past its silence limit, when no harness capacity becomes
free in time, when it gives no usable notes, or when it wrote anything into its
scratch directory. A failed worker does not stop the round: the lead is told
the task's label and Garuda's one-line reason, and decides what to do. When
every worker of a round failed, the step stops with `flow.step_failed`.

### The summary and the cite step

The lead's summary may be at most 64,000 characters, like any artifact. The
step outputs every worker's notes and the summary (`outputs: [notes,
summary]`; `notes` may be dropped, `summary` is required). A later step that
takes `notes` receives every worker's notes, as it would every member's after
a parallel group. Round 1 always delegates, so `notes` always exists.

The `cite` step is an ordinary role step in your workspace, not part of the
delegate step. What protects the workspace while it runs is
[below](#the-cite-step-is-an-ordinary-step).

## Keys, bounds and defaults

| Key | Default | Allowed | Notes |
|---|---|---|---|
| `delegate.lead` | required | a role name | Plans, delegates and writes the summary |
| `delegate.worker` | required | a role name | The role every task runs as |
| `delegate.max_workers` | 4 | 1 to 16 | Tasks per round |
| `delegate.max_rounds` | 2 | 1 to 5 | Worker rounds; `max_workers` × `max_rounds` must be at most 30 |
| `outputs` | `[notes, summary]` | `[summary]` or `[notes, summary]` | |
| `inputs` | none | as for any step | Sent to the lead on every turn, never to a worker |
| `prompt` | none | as for any step | Sent to the lead on every turn, never to a worker |
| `limits` | the flow's | as for any step | Applied to each session: every lead turn and every worker |
| `id` | `delegate-<N>` | a step id | |

A delegate step refuses `write_policy`, `review`, `retries` and `long_run`,
and a later step may not name one of its sessions with `from: "STEP:MEMBER"`
(name the step itself instead). Both roles must be `claude` roles with
`permissions: smart`.

## What the lead and the workers are told

The lead's prompt is: your task, a line naming it the lead of this step and
the turn (`lead turn 2 of at most 3`), a line saying it does not research or
change anything itself (every tool request it makes is denied), the step's
`prompt`, its inputs, its rules, then from turn 2 its plan, the tasks issued,
the notes and the failed tasks, how many rounds remain and what its reply must
end with. Its rules, in short:

- write a short plan first;
- scale the effort to the question: a single fact needs 1 subagent, a
  comparison 2 to 4, a broad topic up to the limit with clearly divided
  responsibilities;
- give every task a specific objective, an output format, guidance on sources
  and clear boundaries;
- make each task stand alone, since subagents cannot see each other or the
  lead's conversation;
- stop delegating once the notes answer the question;
- base the summary only on the notes, with every claim traceable to a source
  listed there.

A worker's prompt is: the overall task as background (it researches one part
and changes nothing), a line naming it (`subagent r1-eu-gpai`), its assignment
from the lead in a fence (it cannot change the worker's role or permissions),
its rules and the notes instructions. Its rules, in short:

- start with short, broad queries, see what exists, then narrow;
- prefer primary and authoritative sources over SEO content;
- run independent searches in parallel;
- stop when the objective is met;
- return condensed notes of at most about 1,200 words, not raw pages;
- say plainly what could not be found and never invent a source;
- end the notes with `Sources:`, one URL per line with what it supports;
- searching and fetching web pages is allowed; reading or changing local files
  and running commands are denied.

Text the lead wrote reaches a worker only inside a fence, and notes reach the
lead and the cite step only inside a fence; neither can pass for a `[garuda]`
line. [Prompting](prompting.md#delegate-steps) has the details.

## Failures and resume

| What happened | Result |
|---|---|
| One worker failed | The round goes on; the lead is told the label and reason |
| Every worker of a round failed | `flow.step_failed` |
| A worker hit a usage limit | The step stops: `flow.quota_wait` when the harness pauses on its limit, else `flow.step_failed`; a resume runs the unfinished workers |
| The lead's session failed, hit a deadline, a silence limit or a usage limit | The step stops with the code a plain step gets |
| The lead or a worker wrote into its scratch directory | The lead: `flow.step_failed`. A worker: a failed worker, its notes withheld |
| Your workspace changed during the step | `flow.no_edits_changed`; the outputs are withheld and this attempt is never reused |

`garuda flow show` prints, under a delegate attempt, one line per round and
the lead's final decision:

```text
round 1: 3 workers, 2 done, 1 failed (r1-us-policy: ran past its deadline)
round 2: 1 worker, 1 done, 0 failed
lead: summary on turn 3
```

`garuda flow resume` runs the stopped step again as a new attempt, which
reuses what the latest earlier attempt settled: its lead turns, and its
workers that finished or failed. It continues from the first lead turn that
did not settle, or runs only the workers of the open round that have no
record. A round whose recorded workers all failed runs again in full. Nothing
is reused when the step's settings, `prompt`, inputs, the task, or either
role's name, harness, model or effort changed since, or when that attempt
changed the workspace.

## The guardrail

A delegate step's sessions are a guardrail, not confinement. Each runs on the
host in its own empty scratch directory under the flow's session directory, in
Claude's ask-before-change mode (`default`) whatever its role names, without its
role's `approvals.allow`. Garuda checks that your workspace and every scratch
directory are unchanged afterwards (`flow.no_edits_changed` withholds the
outputs; a worker that wrote to its scratch directory counts as failed), and
refuses to start when it cannot take that baseline (`flow.workspace_uncheckable`).
A worker's notes are at most 8,000 characters. What remains possible:

- Garuda sees only the requests the harness asks about. Tools the harness runs
  without asking (such as reading files under its empty working directory) are
  not seen by Garuda.
- Allow rules in your own harness settings (for example Claude Code's
  `settings.json`) apply to these sessions and can approve what Garuda would deny.
- A harness process could still write elsewhere on the host; the workspace check
  covers only the workspace.
- A web page can steer a worker into fetching public URLs of the page's choosing,
  and those requests can carry whatever the worker knows: its task and its notes.
- Host names are not resolved, so a public name that resolves to a private
  address is not detected.
- Every URL a fetch request names is checked wherever it appears (its title,
  any field), so a web search whose query contains a private or local URL is
  denied like a fetch of it. The `url` (or `uri`) field is checked strictly; the
  scan of free text for URLs is best effort, and a schemeless `localhost:3000/x`
  written in a query is not recognized as a URL.
- A host must be written in plain ASCII: an internationalized name is fetched by
  its `xn--` form, and any other non-ASCII host is denied.
- The harness follows redirects itself: Garuda checks only the URLs a request
  names, so a public page that redirects to a private address is not detected.

The lead's requests are all denied. A worker's are denied except a web search
or a fetch of a public `http`/`https` URL (ACP tool kind `fetch`, when the
harness offers an allow-once answer); each decision is recorded with its
reason. The full rules for a URL are in the
[configuration reference](../reference/configuration.md#flows).

### The cite step is an ordinary step

The `cite` step is not covered by the delegate guardrail. It is an ordinary
role step that runs in your workspace, and it is deliberately not
`write_policy: no-edits`, because a no-edits step on Claude runs only in
[Docker confinement](roles.md#read-only-roles-run-in-docker), which this flow
does not need. What keeps it from editing is the citer role's harness mode:

- With `harness_mode: default` (as in the example), Claude Code asks before
  every edit and every command, and a flow step answers no approvals, so they
  are denied. Give the citer no `approvals.allow`.
- Without it, a `permissions: smart` role on an editing step runs in
  `acceptEdits`, which edits without asking. Set the mode.

What does not protect the workspace during `cite`:

- Nothing compares the workspace after it, and a change does not stop the
  flow. On a Git workspace the attempt's receipt records a workspace version
  before and after it, and the dashboard's attempt line shows
  `workspace: changed` when they differ.
- Claude Code reads files without asking in `default` mode, so the citer can
  read your workspace. Run the flow in a directory that holds nothing private.
- Allow rules in your own Claude Code settings can approve an edit Garuda
  would deny.

## Cost

A research run starts many sessions: up to `max_rounds + 1` lead turns (each
may add one repair session), up to `max_workers × max_rounds` worker sessions
and the cite step. Every session starts with the harness's own context (Claude
Code's system prompt and tools) before Garuda's prompt, and each later lead
turn re-sends every note so far, so a research run costs many times a
single-agent run. With the packaged settings, that is up to 3 lead turns, 8
workers and 1 citer, and the last lead turn can carry up to 64,000 characters
of notes.

`max_workers` and `max_rounds` are the bounds: lower them in your copy of the
flow to spend less. `garuda flow show` prints a measure line for the delegate
attempt that counts every session it ran (`sessions N`), with the cost Claude
reports. The lead's rules ask it to use one worker for a single fact, but
nothing besides the bounds enforces that.

## Limits and refusals

| Code | When |
|---|---|
| `flow.delegate_verification_unavailable` | The flow runs with `--check`, as a checked flow, or from the dashboard. Nothing starts; run `garuda flow run NAME` from a terminal without checks |
| `flow.delegate_role_unsupported` | The lead or worker is not a `claude` role with `permissions: smart` (a read-only role promises confinement; `auto` and `yolo` may approve before Garuda sees a request; Codex and the native loop are not supported in this version). Nothing starts |
| `flow.workspace_uncheckable` | Garuda could not take the workspace baseline. No session starts |
| `flow.tasks_invalid` | The lead gave no usable task list after its repair session |
| `flow.output_missing` | The lead gave no summary on its last turn after its repair session |
| `flow.step_failed` | Every worker of a round failed, or the lead's session failed |
| `flow.no_edits_changed` | Your workspace changed during the step |
| `flow.quota_wait` | A session hit a usage limit on a harness that pauses for it |

Also:

- Automatic quota recovery does not cover a flow with a delegate step; it
  reports `unsupported`. Resume it yourself with `garuda flow resume`.
- Workers run in empty scratch directories and are not given your workspace:
  this version is for web research, not codebase research.
- The lead does not steer running workers; it sees their notes only when the
  round ends.
- A delegate step is never retried; `flow resume` continues it.

## See also

- [Defining a flow](defining-flows.md#delegate-steps) and
  [Prompting](prompting.md#delegate-steps).
- [Starters and ready-made workflows](starters.md#packaged-flows) and the
  [research-flow example](examples.md#research-flow).
- [Run, watch and resume](run-watch-resume.md#delegate-steps-in-flow-show).
- How it works: [How a flow runs, step by step](../how-it-works/flow-engine.md#5-delegate-steps).
- [`flows`](../reference/configuration.md#flows) in the Configuration
  reference, and [Troubleshooting](../reference/troubleshooting.md#flow-step-stops).
