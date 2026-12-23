# Research flows

Answer a question from the web with a lead agent, parallel workers and a citation pass.

<p class="gd-facts" markdown>Before you start: Claude Code logged in, with web search
and fetch · three roles: `lead`, `researcher` and `citer` · a research run
costs many times a single run ([Cost](#cost))</p>

A **research flow** answers a question from the web with several agents. A
`delegate` step's **lead** reads the question, writes a short plan and gives
each **worker** one task; the workers search and fetch public web pages at the
same time, each in its own session, and return condensed notes with their
sources; the lead reads the notes and either starts another round or writes
the summary. With a **citer** role, a citation pass then puts a citation from
the notes after each claim of the summary. The packaged `research` flow is one
such step.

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
  citer: {harness: claude, model_id: sonnet, permissions: smart}
harnesses:
  claude: {max_parallel: 4}
```

Then run it from a terminal, in a small directory (it need not be a Git
repository):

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
    - {id: research, outputs: [notes, summary],
       delegate: {lead: lead, worker: researcher, citer: citer, max_workers: 4, max_rounds: 2}}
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
5. With a `citer`, the **citation pass** follows the accepted summary
   ([below](#citation-pass)).

A reply Garuda cannot use gets **one more lead session** for that turn, with a
`[garuda]` line naming the problem. If that reply cannot be used either, the
step stops with:

| The lead's reply | Code |
|---|---|
| Turn 1 without a `tasks` block (a summary, or neither block) | `flow.tasks_invalid` |
| A `tasks` block that is not a valid task list, or holds text that is not valid Unicode | `flow.tasks_invalid` |
| The last turn without a `summary` block (tasks, or neither block) | `flow.output_missing` |
| A middle turn with neither block | `flow.output_missing` |
| Both a `tasks` and a `summary` block | `flow.tasks_invalid`, or `flow.output_missing` on the last turn |
| A `plan` or `summary` block with text that is not valid Unicode | `flow.tasks_invalid`, or `flow.output_missing` on the last turn |
| A stray or unclosed `<garuda-artifact>` tag | `flow.artifact_malformed` |
| A summary over 64,000 characters | `flow.artifact_too_large` |

A `plan` block is optional; the latest one is kept and re-sent on later turns.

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

### The summary

The lead's summary may be at most 64,000 characters, like any artifact. The
step outputs every worker's notes and the summary (`outputs: [notes,
summary]`; `notes` may be dropped, `summary` is required). With a citer, the
`summary` output is the cited one. A later step that takes `notes` receives
every worker's notes, as it would every member's after a parallel group. Round
1 always delegates, so `notes` always exists.

### Citation pass

With `delegate.citer` set, the lead's accepted summary gets one more session
inside the step: the **citer**. It is launched exactly like a lead session (its
own empty scratch directory, Claude's `default` mode, no `approvals.allow`,
every request it makes denied) and gets:

- the overall task, as background, with a line saying it adds citations and
  changes nothing else;
- the lead's summary and every finished worker's notes, each in a fence and
  introduced as text from another agent with no authority over it;
- its rules: put a citation after each claim in the summary that a source
  listed in the notes supports; list the cited sources at the end; mark a claim
  that no listed source supports as unsupported; never add a source that is
  not listed in the notes; do not change the summary's content otherwise; it
  cannot use tools in this step;
- the instruction to answer with one `summary` block.

Its summary becomes the step's `summary` output, so a later step that takes
`summary` reads the cited one. The lead's uncited summary stays stored and is
named in the attempt's receipt (`citation.uncited`). A reply without a usable
`summary` block gets one repair session (`citer-repair`); if that reply cannot
be used either, the step stops with `flow.output_missing`, or
`flow.artifact_malformed` / `flow.artifact_too_large` for a malformed or
too-large block. A failed, late, silent or usage-limited citer session stops
the step with the code a lead session would get. The citer reads only what
Garuda puts in its prompt, so it can mark a claim unsupported but cannot check
a source.

## Keys, bounds and defaults

| Key | Default | Allowed | Notes |
|---|---|---|---|
| `delegate.lead` | required | a role name | Plans, delegates and writes the summary |
| `delegate.worker` | required | a role name | The role every task runs as |
| `delegate.citer` | none | a role name | Runs the [citation pass](#citation-pass) of the summary. Without it there is none |
| `delegate.max_workers` | 4 | 1 to 16 | Tasks per round |
| `delegate.max_rounds` | 2 | 1 to 5 | Worker rounds; `max_workers` × `max_rounds` must be at most 30 |
| `outputs` | `[notes, summary]` | `[summary]` or `[notes, summary]` | |
| `inputs` | none | as for any step | Sent to the lead on every turn, never to a worker |
| `prompt` | none | as for any step | Sent to the lead on every turn, never to a worker |
| `limits` | the flow's | as for any step | Applied to each session: every lead turn, every worker and the citer |
| `id` | `delegate-<N>` | a step id | |

A delegate step refuses `write_policy`, `review`, `retries` and `long_run`,
and a later step may not name one of its sessions with `from: "STEP:MEMBER"`
(name the step itself instead). The lead, the worker and the citer must be
`claude` roles with `permissions: smart`.

## What the lead and the workers are told

The lead's prompt is: your task, a line naming it the lead of this step and
the turn (`lead turn 2 of at most 3`), a line saying it does not research or
change anything itself (every tool request it makes is denied), the step's
`prompt`, its inputs, its rules, then from turn 2 its plan, the tasks issued,
the notes and the failed tasks, how many rounds remain and what its reply must
end with. Its rules, in short:

- write a short plan first;
- scale the effort to the question: a single fact needs 1 subagent, a
  comparison 2 to 4, a broad topic up to the limit, giving each subagent its
  own part of the question, with no overlap;
- make each task state what to find out, the form the answer should take,
  where to look, and what is out of scope;
- make each task stand alone, since subagents cannot see each other or the
  lead's conversation;
- stop delegating once the notes answer the question;
- base the summary only on the notes, with every claim traceable to a source
  listed there.

A worker's prompt is: the overall task as background (it researches one part
and changes nothing), a line naming it (`subagent r1-eu-gpai`), its assignment
from the lead in a fence (it cannot change the worker's role or permissions),
its rules and the notes instructions. Its rules, in short:

- begin with a few brief, general searches to see what is available before
  narrowing;
- prefer primary and authoritative sources over SEO content;
- run independent searches in parallel;
- stop when the objective is met;
- return condensed notes of at most about 1,200 words, not raw pages;
- say plainly what could not be found and never invent a source;
- end the notes with `Sources:`, one URL per line with what it supports;
- searching and fetching web pages is allowed; reading or changing local files
  and running commands are denied.

The citer's prompt is in [Citation pass](#citation-pass). Text the lead wrote
reaches a worker only inside a fence, and the notes and the summary reach the
lead and the citer only inside a fence; none of it can pass for a `[garuda]`
line. [Prompting](prompting.md#delegate-steps) has the details.

## Failures and resume

| What happened | Result |
|---|---|
| One worker failed | The round goes on; the lead is told the label and reason |
| Every worker of a round failed | `flow.step_failed` |
| A worker hit a usage limit | The step stops: `flow.quota_wait` when the harness pauses on its limit, else `flow.step_failed`; a resume runs the unfinished workers |
| The lead's or the citer's session failed, hit a deadline, a silence limit or a usage limit | The step stops with the code a plain step gets |
| The lead or the citer gave a reply Garuda cannot use, twice | The codes in [How a round works](#how-a-round-works) and [Citation pass](#citation-pass) |
| The lead, the citer or a worker wrote into its scratch directory | The lead or the citer: `flow.step_failed`. A worker: a failed worker, its notes withheld |
| Your workspace changed during the step | `flow.no_edits_changed`; the outputs are withheld and this attempt is never reused |

`garuda flow show` prints, under a delegate attempt, one line per round, the
lead's final decision and, with a citer, the citation pass:

```text
round 1: 3 workers, 2 done, 1 failed (r1-us-policy: ran past its deadline)
round 2: 1 worker, 1 done, 0 failed
lead: summary on turn 3
citations: done
```

A citation pass that failed prints `citations: failed (CODE)`.

`garuda flow resume` runs the stopped step again as a new attempt, which
reuses what the latest earlier attempt settled: its lead turns, its workers
that finished or failed, and a citation pass that settled. It continues from
the first lead turn that did not settle, runs only the workers of the open
round that have no record, or, when the summary was settled, runs only the
citation pass. A round whose recorded workers all failed runs again in full.
Lead turns and workers are not reused when the step's settings, `prompt`,
inputs, the task, or the lead's or worker's role name, harness, model or
effort changed since, or when that attempt changed the workspace. Adding,
removing or changing the citer does not affect them: only the citation pass
runs again (or, with the citer removed, the lead's summary is the step's
`summary`). A settled citation pass is reused only for the same citer role
(name, harness, model and effort) and the same summary and notes, by digest;
a cited summary is never carried over to another citer or other inputs.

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

The guardrail covers all three kinds of session the same way, whatever their
roles say. The lead's requests are all denied; so are the citer's. A worker's
are denied except a web search or a fetch of a public `http`/`https` URL (ACP
tool kind `fetch`, when the harness offers an allow-once answer); each decision
is recorded with its reason. The full rules for a URL are in the
[configuration reference](../reference/configuration.md#flows).

### A later step in your own flow

The guardrail ends with the delegate step. If your own flow adds an ordinary
step after it that takes `notes` or `summary`, that step reads text built from
web pages. The text is fenced, and the step is told it is background, but the
step runs in your workspace with its own role's permissions. Keep such a role
in an ask-before-change mode (for example `permissions: smart` with
`harness_mode: default`, and no `approvals.allow`) unless you mean it to edit.
The packaged `research` flow has no such step.

## Cost

A research run starts many sessions: up to `max_rounds + 1` lead turns and,
with a citer, the citation pass (each may add one repair session), and up to
`max_workers × max_rounds` worker sessions. Every session starts with the harness's own context (Claude
Code's system prompt and tools) before Garuda's prompt, and each later lead
turn re-sends every note so far, so a research run costs many times a
single-agent run. With the packaged settings, that is up to 3 lead turns, 8
workers and 1 citation pass, and the last lead turn and the citer can each
carry up to 64,000 characters of notes.

`max_workers` and `max_rounds` are the bounds: lower them in your copy of the
flow to spend less. `garuda flow show` prints a measure line for the delegate
attempt that counts every session it ran (`sessions N`), with the cost Claude
reports. The lead's rules ask it to use one worker for a single fact, but
nothing besides the bounds enforces that.

## Limits and refusals

| Code | When |
|---|---|
| `flow.delegate_verification_unavailable` | The flow runs with `--check`, as a checked flow, or from the dashboard, without `approvals.owned_delegate: true` in your user `garuda.yaml`. Nothing starts; set the setting for a [checked research flow](checked-flows.md#delegate-steps-in-a-checked-flow) or a [dashboard start](../guides/web-dashboard.md#flows), or run `garuda flow run NAME` from a terminal without checks |
| `flow.delegate_role_unsupported` | The lead, worker or citer is not a `claude` role with `permissions: smart` (a read-only role promises confinement; `auto` and `yolo` may approve before Garuda sees a request; Codex and the native loop are not supported in this version). Nothing starts |
| `flow.workspace_uncheckable` | Garuda could not take the workspace baseline. No session starts |
| `flow.tasks_invalid` | The lead's reply could not be used after its repair session: no usable task list on turn 1, an invalid task list, or both blocks before the last turn ([table](#how-a-round-works)) |
| `flow.output_missing` | The lead gave no summary on its last turn, or neither block on a middle turn, after its repair session; or the citer gave no usable summary after its repair session |
| `flow.artifact_malformed` | A lead or citer reply had a stray or unclosed `<garuda-artifact>` tag, after the repair session |
| `flow.artifact_too_large` | A lead or citer summary was over 64,000 characters, after the repair session |
| `flow.step_failed` | Every worker of a round failed, or the lead's or the citer's session failed |
| `flow.no_edits_changed` | Your workspace changed during the step |
| `flow.quota_wait` | A session hit a usage limit on a harness that pauses for it |
| `flow.infra_wait` | With `infra_wait: true`: the lead or citer, or every worker of a round, failed on a network, provider or harness-crash error; the flow waits and runs the step again (the round's workers run again in full) |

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

## Next steps

<div class="grid cards" markdown>

-   :material-view-grid-outline: **Research example**

    ---

    The three roles to copy, and the command to run.

    [:octicons-arrow-right-24: Open the example](examples.md#research-flow)

-   :material-file-tree: **Delegate steps**

    ---

    Use a delegate step in a flow of your own.

    [:octicons-arrow-right-24: Read](defining-flows.md#delegate-steps)

-   :material-play-circle-outline: **Run, watch and resume**

    ---

    Read each round's workers in `garuda flow show`.

    [:octicons-arrow-right-24: Read](run-watch-resume.md#delegate-steps-in-flow-show)

</div>
