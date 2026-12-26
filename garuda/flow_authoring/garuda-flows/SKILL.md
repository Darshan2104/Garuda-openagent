---
name: garuda-flows
description: Write or change a Garuda flow (the `flows:` section of `garuda.yaml`) - a fixed sequence of agent steps with reviews, checks, web research or human sign-off. Use when someone describes a multi-step or multi-agent workflow in plain words and wants a Garuda flow that runs, or when a flow is refused by `garuda config check`.
---

# Garuda flows

A flow is a list of steps. Garuda runs them in order, in one folder, each as its own agent session. A step knows only the task the user typed, its own `prompt`, and the artifacts it lists in `inputs`. The task (`garuda flow run NAME -t "TASK"`) reaches every step, so write prompts for any task of this kind, not for one example.

## Is a flow the right thing?

- One agent can do it in one go: no flow is needed, but a one-step flow is allowed.
- The steps are known before you start: write a fixed flow. This is the usual answer.
- Nobody can say beforehand who does what: an `orchestrate` step, where a lead agent decides turn by turn. Only when the setup says these steps are on.

A flow can: read and change files in the project folder, run commands, search and read public web pages, have agents review each other, and wait for a person's yes. It cannot send email or messages, make calls, pay, log in to websites, or start another flow. If the main thing asked for is on that second list, say so. Do not write a flow that only pretends.

**When it starts is not part of a flow.** A flow runs once each time something starts it. The user can start it by hand, or set up a *trigger* that starts it at set times, when a GitHub pull request or issue is opened or labelled, when a pull request gets new commits, or when another service calls a webhook. So when a request says "every ...", "at ...", "when ... happens", do not refuse it:

- Write the flow for one run: the work to do each time it starts. No step waits, watches, repeats by the clock or sets up a timer. What the event was about reaches the flow with the task.
- Make this the first sentence for the user: the flow does not start by itself, and they still have to set up a trigger for that (`docs/features/triggers.md` in Garuda's docs). Never say or imply that the start is already arranged. When the request names no time and no event, leave triggers out.
- Refuse only if the work itself is something a flow cannot do, or if it must start from something no trigger covers and is useless when started by hand.

## Shape

```yaml
flows:
  change-with-review:
    description: Plan a change, build it, then an independent review.
    steps:
      - {id: plan, role: planner, outputs: [plan], prompt: "Write a short numbered plan. Change nothing."}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        prompt: Follow the plan. End with what you changed and why.
        review: {by: reviewer, max_rounds: 2}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review], prompt: "Check every item of the plan in the code."}
```

Keys of a flow: `description`, `steps`, and optionally `isolation: worktree` (work in a separate Git copy). A step has a unique `id` and exactly one kind: `role`, `parallel`, `delegate`, `signoff`, `check` or `orchestrate`.

## Artifacts: how steps pass work on

`outputs` and `inputs` take only these six words. There is no other type and no file name.

| Type | Use it for |
|---|---|
| `plan` | what to do |
| `patch` | a step that changed files (a short summary; Garuda adds the real diff) |
| `review` | a verdict: approve or send back. For the reviewer of a review loop |
| `findings` | problems someone found |
| `notes` | anything else: a list, a draft, research, an outline |
| `summary` | a finished text: an answer, a report, a final version |

- Every input must be an output of an earlier step. Give each step all it needs: the step that writes the final text needs the notes and the findings.
- When two earlier steps give the same type, a plain input takes the latest. To choose: `inputs: [{type: notes, from: STEP_ID}]`. For both, name both.
- `patch`, `review` and `findings` are about the files as they are now. After a later step changes files, they are out of date and cannot be read, except that a step that edits may still read an older `patch`. So a diagnosis that must still be read after the fix, for example by a reviewer, is `notes`.
- What a step finds is lost unless it is in its `outputs`.

## Roles and what they may do

Use the roles that exist, by name. Check what each may do before you give it a job: a role that asks before every change cannot edit in a flow, because nobody answers. The same goes for commands: only a role that may run commands can run tests or a build. When none can, let a `check` step run the command, or leave the running to the user and say so.

Define a new role only when no existing one fits, under a top-level `roles:` beside `flows:`, not inside the flow. Copy `harness` and `model_id` from an existing role; never write a model name that is not there. Set `permissions`: `readonly` (changes nothing), `smart` (may edit files) or `auto` (also runs commands and more on its own judgement).

To make a step read-only, use the first line that applies:
1. Its role already changes nothing: add nothing.
2. `write_policy: no-edits` on the step, if read-only steps work on that harness.
3. A new role on `claude` with `permissions: smart` and `harness_mode: default`.

**A second agent, another agent, someone else: always a different role.** The role that checks must not have done any part of the work it checks. A new step with the same role is the same agent looking at its own work. In a `delegate` step the lead, the worker and the citer all did the work, so none of them can be the checker. Before you answer, list the roles that did the work and the roles that check it: no name may be on both lists. If no other role can do the check, define a new one, with another model if the setup has one.

If the user says nothing may be changed, every step must be read-only and no step outputs `patch`.

## Step kinds

**`role`**: one agent. May set `inputs`, `outputs`, `prompt`, `write_policy`, `review`, `retries` (0-10).

**`parallel`**: several agents look at the same files at the same time, each alone.
`{id: looks, parallel: [role-a, role-b], outputs: [findings]}`
- For reading only, and only with roles that have `permissions: readonly`. Two different role names; define a second one if there is only one.
- It cannot have `prompt`, `review`, `retries` or `write_policy`. Every member gets the same instructions: the task and the inputs, nothing about its own focus.
- When each must look for something different, use `role` steps one after another instead, each with its own `prompt` and none reading the others' findings. Tell the user they run one after another.
- Follow it with a role step that reads `findings` and writes one `summary`.

**`delegate`**: research on the web. A lead splits the question, workers search in parallel, the lead writes it up.
`{id: research, delegate: {lead: ROLE, worker: ROLE, max_workers: 3, max_rounds: 2}, outputs: [notes, summary]}`
- `outputs` is `[notes, summary]` or `[summary]`, whatever the step is for: never `[findings]` and never `[notes]` alone. It may have `inputs` and `prompt`, but not `review`, `retries` or `write_policy`. Optional `citer: ROLE` adds source links.
- Its roles must be allowed as "lead, worker or citer of a research delegate step".
- On external harnesses this is the only kind of step that can open web pages. A later role step can check the notes against each other, but to open the sources again use a second `delegate` step.
- A second `delegate` step that checks the first one needs its own team: its lead, worker and citer are all roles that the first step does not use. Changing only the lead is not enough, because the worker opens the pages. So keep roles free for it: give the first step one role as both lead and worker, and the second step another role as both.
  `{id: recheck, delegate: {lead: ROLE-B, worker: ROLE-B, max_workers: 3, max_rounds: 1}, inputs: [{type: notes, from: research}], outputs: [summary], prompt: "Open each source again. Say for each claim whether the page supports it."}`
  The step that writes the final text then reads both: `inputs: [{type: notes, from: research}, {type: summary, from: recheck}]`.

**`signoff`**: waits until a person approves what the step before it wrote.
`{id: approve, signoff: {artifact: notes, max_rounds: 2}}`
- Only `id` and `signoff`. The step just before it must be a `role` step without `review` that outputs that artifact: `plan`, `notes` or `summary`.
- If the person rejects with a note, that step runs again, `max_rounds` times at most.

**`check`**: Garuda runs a command, no agent. It passes when the command exits with 0.
`{id: test, check: {run: "make test", timeout_min: 20}, outputs: [findings], on_result: {check.failed: fix}, max_hops: 3}`
- Use the exact command the user gave. Never make one up: if none is known, use a review instead.
- May set only `id`, `check`, `outputs: [findings]`, `on_result` and `max_hops`. Without `on_result`, a failure stops the flow.

**`orchestrate`**: `{id: solve, orchestrate: {lead: ROLE, agents: {writer: "What it does", checker: {role: ROLE, prompt: "What it does"}}, max_rounds: 3, max_parallel: 3}}`. It outputs `[summary]`.

## What goes together in one flow

First decide who has the last word, because one flow has room for one of these endings:

- **A command decides** (`check`, `on_result`): then no `review`, `parallel`, `delegate` or `signoff` anywhere in the flow.
- **An agent decides** (`review`, which must be the last step): a `signoff` may come earlier, for example on the plan or a draft. No `check`.
- **A person decides** (`signoff` at or near the end): agents can still read and criticise before it, through `findings`. No `check`, and no `review` on the step it waits for.

If the request wants two of them, take the one that matters most, let agents do the rest as plain steps, and tell the user what you left out.

## Send work back: the review loop

Put `review: {by: ROLE, max_rounds: N}` on the step whose work is judged. It works for text as well as for code. The rules:

- The **last step of the flow** is the reviewer: a `role` step with that same role and `outputs: [review]`. It reads the judged work through `inputs`.
- `max_rounds` is how many times the work can go back. After that the flow stops, not approved.
- Nothing can come after the review. The approved work is the result, so the judged step must already write the final text.
- A step does not review itself, and the reviewer needs another harness or model than the role it reviews. If the setup has only one harness and model, add `independent: false` to `review` and tell the user it is a weaker check.
- A `delegate` research step cannot be reviewed. Put a role step after it that writes the text, and review that one.

If a later step only has to read the criticism and use it, you need no loop: give `findings` and let the next step read them.

## Repeat until a command passes

```yaml
flows:
  lint-clean:
    description: Fix lint errors until the linter passes, at most three times.
    steps:
      - {id: tidy, role: coder, outputs: [patch], prompt: "Fix the problems the task names."}
      - id: lint
        check: {run: "npm run lint", timeout_min: 10}
        outputs: [findings]
        on_result: {check.failed: repair}
        max_hops: 3
      - id: repair
        role: coder
        inputs: [findings]
        outputs: [patch]
        prompt: Fix only what the findings show. Do not switch rules off.
        on_result: {done: lint}
```

`repair` runs only when the command failed, then the command runs again. The loop needs `max_hops`. When the command passes, the flow goes on to the next step that is not a repair step, or ends.

## Text work, with a person's yes

```yaml
flows:
  decision-memo:
    description: Turn meeting notes into a decision memo that you approve before it is finished.
    steps:
      - {id: extract, role: planner, outputs: [notes], prompt: "List the decisions, owners and open points in the task's notes. Invent nothing."}
      - {id: doubts, role: reviewer, inputs: [notes], outputs: [findings], prompt: "Name every point the notes do not support."}
      - {id: memo, role: planner, inputs: [notes, findings], outputs: [summary], prompt: "Write the memo in under 300 words. Leave out what the findings doubt."}
      - {id: approve, signoff: {artifact: summary, max_rounds: 2}}
      - {id: final, role: planner, inputs: [summary], outputs: [summary], prompt: "Give the approved memo with a one-line title. Change nothing else."}
```

## Mistakes that get a flow refused or make it useless

- An input no earlier step outputs, or a made-up type such as `report`, `draft` or `sources`.
- A step id as an input, such as `inputs: [draft-quiz]`. Write the type, or `{type: notes, from: draft-quiz}`.
- `check` in a flow that also has `review: {by: ...}`. See "What goes together".
- `review` on a step while the last step is not the reviewer, or the last step lacks `outputs: [review]`.
- Telling a role that cannot run commands to run the tests and report. It will be refused, or worse, guess.
- `outputs: [review]` on a last step while no step has `review: {by: ...}`. Its "send back" then sends nothing back. Add the loop, or give a `summary`.
- A check by a role that did part of the work, also as lead, worker or citer. See "Roles".
- A step that waits for a time or sets up a schedule. A trigger starts the flow, and the user sets it up.
- Asking for "send it back" and writing a plain second step that only comments: use a review loop.
- Two kinds in one step, such as `role` with `check`.
- `parallel` with roles that are not `permissions: readonly`.
- A loop without `max_hops`, or a repair step without `on_result: {done: ...}`.
- A step told to search the web that is not a `delegate` step, on a harness where only those can.
- Extra keys such as `name`, `type`, `depends_on`, `next`, `model` or `tools`. Garuda refuses keys it does not know.
- A prompt over 4,000 characters, or a prompt line that starts with `[garuda]`.
- In YAML, a text with `: ` or `#` in it needs quotes.

## When you edit the file yourself

The user's file is `~/.agent/garuda.yaml`; a project's is `garuda.yaml` at its root. Never change or remove what is already there. Then run `garuda config check`, fix every error it names, and show the user the steps before anyone runs `garuda flow run NAME -t "TASK"`. Sign-off steps need `approvals: {signoff_steps: true}` in the user's file; `check` and `on_result` need `flows: {branching: true, check_steps: true}` in `~/.agent/settings.yaml`. Ask before turning them on.
