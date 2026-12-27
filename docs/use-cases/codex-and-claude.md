# Worked example: Codex and Claude Code together

Run every packaged workflow and three flows of your own on two small projects, using only your Codex (ChatGPT) and Claude Code subscription logins.

A bigger Codex model plans and reviews, and a smaller one scouts and codes.
Claude Sonnet plans, builds or reviews across vendors. Each section shows the
command, what happened when it ran, and where to see it in the dashboard.

The read-only roles on this page (scouts, planners and reviewers) need
Docker, or the
[`readonly_without_docker: copy`](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier)
opt-in. [Your first flow](../workflows/first-flow.md) is the path that needs
neither.

<span class="gd-pill gd-pill--brand">No API key</span> <span class="gd-pill">Docker</span> <span class="gd-pill">About 45 minutes</span> <span class="gd-pill">macOS or Linux</span>

```mermaid
flowchart LR
  task(["Task"]) --> plan["plan<br/>Claude"]
  plan -- "plan" --> build["build<br/>Codex"]
  build -- "patch" --> review["review<br/>Codex"]
  review -- "findings" --> build
  review -- "approved" --> result(["Result"])
```

The diagram shows `cross-vendor-build`, one of the three flows you define in
section 1: Claude Sonnet plans (role `claude-planner`), the smaller Codex
model builds (`coder`) and the bigger Codex model reviews (`reviewer`). When
the review requests changes, its findings go back to the coder; when it
approves, the changes are in your working tree. The other two flows swap who
plans, builds and reviews.

| Section | What you do | Changes files? |
|---|---|---|
| [1. Set up once](#1-set-up-once) | Install the adapters, save one `garuda.yaml`, check the roles | No |
| [2. Get the two example projects](#2-get-the-two-example-projects) | Create a retry client and a word counter with a real bug | Creates two folders |
| [3. The packaged workflows](#3-the-packaged-workflows) | Ask a role, plan a change, build and review it | Yes |
| [4. Custom flows](#4-custom-flows-codex-and-claude-working-together) | One vendor builds, the other reviews and can send it back | Yes |
| [5. Switch harness modes](#5-switch-harness-modes) | See what each harness mode allows | Yes |
| [6. Watch it in the dashboard](#6-watch-it-in-the-dashboard) | Open runs, flows and usage in a browser | No |
| [7. Inspect and recover](#7-inspect-and-recover) | Resume a stopped flow, undo a step's edits | Optional |

!!! note "Tested with"
    The results on this page were recorded on macOS with an older adapter
    pair: Codex adapter `@agentclientprotocol/codex-acp` 2.1.1 (`gpt-6.1-sol`
    as the bigger model and `gpt-5.6-sol` as the smaller one, effort `high`)
    and Claude Code adapter `@agentclientprotocol/claude-agent-acp` 0.85.0
    (`sonnet`, which ran as Sonnet 5.5). The commands and the `garuda.yaml`
    below use the current pair, 2.9.0 and 0.110.1: the versions Garuda's
    other pages install and its code lists as supported for role options.
    On 2.9.0 the bigger Codex model is `gpt-6.2-sol`. Models write different
    code on every run; the results below are examples, not fixtures.
    Garuda now runs the read-only steps inside a Docker image you provide;
    section 1 sets that up.

## Before you start

- Garuda installed: `garuda --version` prints a version. See
  [Install](../guides/getting-started.md).
- The Codex CLI and the Claude Code CLI installed and logged in with your
  subscriptions. Garuda uses those logins; it never reads or copies them.
- Node.js with `npm`, to install the two ACP adapters.
- Git and Python with `pytest`, for the two example projects.
- Docker, and one image per harness that you build yourself, for the roles
  that must change nothing (scout, planner, reviewer). No image? Step 2 below
  shows the opt-in alternative.

Don't set `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` when you mean to use the
subscriptions.

## 1. Set up once

<div class="gd-steps" markdown>

1.  **Install the adapters and check both logins**

    ```bash
    npm install -g @agentclientprotocol/claude-agent-acp@0.110.1
    npm install -g @agentclientprotocol/codex-acp@2.9.0
    codex login status
    claude auth status
    garuda doctor --runtime codex
    garuda doctor --runtime claude
    ```

    `garuda doctor` should show `codex 2.9.0 … logged in` and
    `claude 0.110.1 … logged in`. Garuda reads only the status commands'
    answers, never either login. A mistyped `--runtime` id fails
    `garuda doctor` with `harness.unknown`, which lists the harness ids
    Garuda knows.

    ??? note "Which adapter versions to install"
        Install adapter versions on which Garuda has proven it can set a
        role's model, effort and
        [harness mode](../workflows/roles.md#a-roles-harness-mode): Codex
        ACP 2.9.0 or 2.1.1, and Claude Code adapter 0.110.1 or 0.85.0. This
        page installs 2.9.0 and 0.110.1, as the rest of these docs do.

        Codex ACP 2.9.0 offers `gpt-6.2-sol`. Version 2.1.1 does not, but it
        is the only Codex adapter with proof for quota-bound recovery and
        consult forwarding. So install `codex-acp@2.1.1` instead if you want
        flows to
        [continue after a quota reset](automate.md#continue-quota-stopped-codex-and-claude-flows),
        and write `gpt-6.1-sol` where the file below says `gpt-6.2-sol`
        (this walkthrough ran on 2.1.1).

        Claude Code adapter 0.110.1 offers Haiku 5.5 with effort levels and
        `auto`; this walkthrough ran on 0.85.0, which remains proven for role
        options. Garuda refuses explicit role options on unproven versions
        before prompting (`role.options_unproven`).

2.  **Save the roles and flows**

    Save the file below as your user `garuda.yaml`. `garuda doctor` prints
    the path it reads: normally `~/.agent/garuda.yaml`, or
    `~/.garuda/garuda.yaml` when only that folder exists.

    ```yaml title="garuda.yaml"
    version: 1
    defaults: {role: coder}
    harnesses:
      codex:
        allowed_models: [gpt-6.2-sol, gpt-5.6-sol]
        confinement: {image: my-codex-acp:latest}    # your image, for the no-edits roles
      claude:
        allowed_models: [sonnet]
        confinement: {image: my-claude-acp:latest}
    roles:
      # Codex: the bigger model plans and reviews, the smaller one scouts and codes.
      scout:    {harness: codex, model_id: gpt-5.6-sol, effort: high, permissions: smart,
                 write_policy: no-edits, agent: read-only}
      planner:  {harness: codex, model_id: gpt-6.2-sol, effort: high, permissions: smart,
                 write_policy: no-edits, agent: read-only}
      coder:    {harness: codex, model_id: gpt-5.6-sol, effort: high, permissions: auto}
      reviewer: {harness: codex, model_id: gpt-6.2-sol, effort: high, permissions: smart,
                 write_policy: no-edits, agent: read-only}
      # Claude Code: a second vendor that plans, builds or reviews.
      claude-planner:  {harness: claude, model_id: sonnet, effort: high, permissions: smart,
                        write_policy: no-edits, agent: read-only}
      claude-coder:    {harness: claude, model_id: sonnet, effort: high, permissions: smart}
      claude-reviewer: {harness: claude, model_id: sonnet, effort: high, permissions: smart,
                        write_policy: no-edits, agent: read-only}
    flows:
      scout-fix-review:
        description: Codex scouts and fixes, Claude reviews and can send it back.
        steps:
          - {id: scout, role: scout, write_policy: no-edits, outputs: [notes]}
          - {id: fix, role: coder, inputs: [notes], outputs: [patch],
             review: {by: claude-reviewer, max_rounds: 2}}
          - {id: review, role: claude-reviewer, write_policy: no-edits, inputs: [patch], outputs: [review]}
      cross-vendor-build:
        description: Claude plans, Codex builds, a bigger Codex model reviews and can send it back.
        steps:
          - {id: plan, role: claude-planner, write_policy: no-edits, outputs: [plan]}
          - {id: build, role: coder, inputs: [plan], outputs: [patch],
             review: {by: reviewer, max_rounds: 2}}
          - {id: review, role: reviewer, write_policy: no-edits, inputs: [plan, patch], outputs: [review]}
      claude-builds:
        description: Codex plans, Claude builds, Codex reviews and can send it back.
        steps:
          - {id: plan, role: planner, write_policy: no-edits, outputs: [plan]}
          - {id: build, role: claude-coder, inputs: [plan], outputs: [patch],
             review: {by: reviewer, max_rounds: 2}}
          - {id: review, role: reviewer, write_policy: no-edits, inputs: [plan, patch], outputs: [review]}
    ```

    What the file says:

    - **`harnesses`** lists the models each harness may run and the Docker
      image its read-only roles run in.
    - **`roles`** gives each job a harness, an exact model, an effort and what
      it may do. Claude Code takes aliases (`sonnet`, `opus`, `haiku`) or a
      full id; this page uses `sonnet`. Codex takes exact model ids: this
      page uses `gpt-6.2-sol` as the bigger model and `gpt-5.6-sol` as the
      smaller one. Pick models your plan offers; `garuda config check --probe`
      (step 4) shows what each harness offers.
    - **`flows`** chains roles into steps. A `review` on a step names the
      reviewer and how many more rounds it may ask for.

    Each reviewer runs on a different harness or model from the role it
    reviews (Garuda compares the harness and model pair), so every review is
    [independent](teams.md#run-a-plan-build-review-flow).

    The scouts, planners and reviewers are `write_policy: no-edits`. On an
    external harness that means Docker: each of those steps runs the harness
    inside the `confinement` image you name, with your workspace mounted
    read-only, and Garuda proves that boundary before the harness starts.
    Build each image yourself with the adapter installed and logged in inside
    it; Garuda passes no host login in. See
    [Read-only external harnesses run in Docker](../workflows/roles.md#read-only-roles-run-in-docker).
    Without an image, a no-edits step refuses with
    `workspace.readonly_unenforced` and never falls back to the host, and
    `garuda starter list` shows every starter except `run-with-role` as
    `needs-setup`. The coders run on the host with your own logins.

    ??? question "I have no Docker image. Can I still run the read-only steps?"
        Yes, with a weaker, opt-in tier. In your user `garuda.yaml`, leave
        out the harness's `confinement` image and set
        `readonly_without_docker: copy` on that harness:

        ```yaml title="garuda.yaml"
        harnesses:
          claude:
            allowed_models: [sonnet]
            readonly_without_docker: copy
        ```

        A read-only flow step or reviewer on that harness then runs on the
        host against a throwaway copy of your workspace, in the harness's
        read-only mode, and Garuda compares your workspace before and after.
        `garuda flow show` labels such a step
        `read-only: separated (a throwaway copy, not confined)`. This is
        separation, not confinement: the agent can still read any file your
        user can read. What it does and does not protect is in
        [Read-only steps without Docker](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier).

3.  **Save the read-only agent definition**

    The no-edits roles use a small
    [agent definition](../harness/agent-definitions.md). Save it as
    `read-only.yaml` in the `agents/` folder next to your `garuda.yaml`:

    ```yaml title="agents/read-only.yaml"
    version: 1
    description: Investigate or review without writing anything in the workspace
    instructions:
      mode: append
      text: |
        This step must leave the workspace byte-for-byte unchanged, including
        ignored files and caches. Read files and diffs instead of running commands.
        If you must run tests, make them write nothing, for example
        `PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider`.
        Never run builds, formatters, installers or git commands that write.
    ```

    Why it's needed: inside the confinement image Garuda allows the harness's
    one-time requests to run, read, search or fetch, but the workspace is
    mounted read-only, so a command that writes there (a test run that
    updates `.pytest_cache/`, a formatter) fails. A request to edit, delete or
    move a file is denied; Codex then ends its turn, and the step fails with
    `flow.step_failed: … after Garuda denied: …` and the note that the agent
    attempted to change files in a read-only step. After the step, Garuda
    also checks that the workspace is unchanged. Reading instead of running
    keeps the review.

4.  **Check the roles before the first run**

    ```bash
    garuda config check
    ```

    ```text title="What you should see"
    [not-checked] claude-coder: claude sonnet — settable on a proven adapter; run with --probe to check what the installed harness offers
    [not-checked] claude-planner: claude sonnet — read-only: runs in its Docker confinement image, which is not probed
    ...
    ```

    `--probe` also asks each host harness which models and efforts it
    offers, without sending a prompt. `garuda config check` also prints
    [design advice](../workflows/defining-flows.md#design-advice) (lines that
    start with `[advice]`) about a flow that is valid but weak, such as a step
    with no silence limit or deadline. Advice never changes the exit code.

</div>

No role names a `harness_mode`, so each runs in the mode its step allows: a
Claude coder in `acceptEdits`, the Codex coder in `agent` (its
`permissions: auto` lets Codex run tests without asking), and every no-edits
step in Claude's `default` or Codex's `read-only`. Under `permissions: smart`
a Codex coder would run in `workspace-write` and be refused the test runs it
asks for. Section 5 shows how to switch.

## 2. Get the two example projects

The reconnect project ships with Garuda:

```bash
garuda starter example reconnect ~/garuda-reconnect
```

The second is a word counter with a real bug: `The` and `the`, and `cat.` and
`cat`, are counted as different words.

```bash
mkdir ~/garuda-wordfreq && cd ~/garuda-wordfreq
cat > wordfreq.py <<'EOF'
"""Print the most common words in a text file."""
import argparse
import sys
from collections import Counter


def words(text):
    return text.split()


def top_words(text, n=10):
    return Counter(words(text)).most_common(n)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path")
    parser.add_argument("-n", type=int, default=10, help="how many words to show")
    args = parser.parse_args(argv)
    with open(args.path, encoding="utf-8") as handle:
        for word, count in top_words(handle.read(), args.n):
            print(f"{count}\t{word}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
EOF
cat > test_wordfreq.py <<'EOF'
from wordfreq import top_words


def test_counts_repeated_words():
    assert top_words("a b a", 1) == [("a", 2)]


def test_limits_results():
    assert len(top_words("a b c d", 2)) == 2
EOF
printf 'The cat sat. The cat ran!\nthe end.\n' > sample.txt
printf '__pycache__/\n.pytest_cache/\n' > .gitignore
git init -q && git add . && git commit -qm "wordfreq example"
python wordfreq.py sample.txt
```

Commit each workflow's result before starting the next one, as you would in
your own work.

## 3. The packaged workflows

Run these in `~/garuda-reconnect`. `garuda starter list` should show all five
starters as `ready`. For a starter that shows `needs-setup`, preview it to see
what it needs, for example `garuda starter run plan-change --goal "Add reconnect status" --preview`.

```bash
cd ~/garuda-reconnect
garuda starter list
```

| Workflow | Roles that ran | What happened |
|---|---|---|
| Ask a role | reviewer (bigger Codex model) | Answered from `client.py` with line citations, and pointed out that the question used the wrong method name. Nothing changed. |
| Plan a change | scout (smaller Codex model) → planner (bigger) | Notes, then a plan with a transition table and test list. Nothing changed. |
| Build and review the plan | coder (smaller) ⇄ reviewer (bigger) | Status tracking implemented, 6 → 21 tests, approved in round 1. |
| Plan from feedback | scout → planner | A plan to expose the last failure reason and attempt count. |
| Run with a role | coder (smaller Codex model) | Asked one clarifying question; a follow-up implemented it with tests. |
| Plan, build, review | planner → coder ⇄ reviewer | `--json` output for wordfreq, 11 tests, approved in round 1. |

**Ask a role** (read-only; the default `reviewer`):

```bash
garuda starter run ask-role --question "What does reconnect() do when every attempt fails, and how many attempts are made by default?" --source client.py
```

**Plan a change**, then implement that exact plan with an independent review:

```bash
garuda starter run plan-change --goal "Add reconnect status using the current client" --requirements "Expose disconnected/reconnecting/connected status; cover every transition with deterministic tests" --exclude "Transport rewrite" --constraints "Preserve retry attempts and delays" --source client.py
garuda starter result FLOW_ID --json
garuda starter run build-review --variant pair --plan-artifact FLOW_ID:plan:1
```

The first command ends by printing the `build-review` command with your
`FLOW_ID` filled in. Planning changes nothing; implementation starts only when
you run that command.

**Plan from feedback:**

```bash
garuda starter run plan-feedback --feedback "Users cannot tell why the client stays disconnected after retries run out" --current "Status becomes disconnected with no reason" --desired "Expose the last failure reason and attempt count after exhaustion" --constraints "Preserve retry attempts, delays and the status values" --source client.py
```

**Run with a role**, and answer a question the agent asks:

```bash
cd ~/garuda-wordfreq
garuda starter run run-with-role --goal "Add a --min-length N option that ignores words shorter than N characters" --requirements "Default keeps every word; add tests" --constraints "Keep the default output unchanged" --source wordfreq.py
garuda run --resume SESSION_ID -t "Yes: count length after normalization. Implement it now with tests; no more questions."
```

Codex's own skills can make it ask before editing. The follow-up continues on
Codex through a brief of the first session.

**Plan, build, review** as a single flow:

```bash
garuda flow run plan-build-review -t "Add a --json flag that prints the top words as a JSON list of {\"word\": ..., \"count\": ...} objects in the same order, keep the default tab-separated output unchanged, and add tests for both outputs."
```

## 4. Custom flows: Codex and Claude working together

In a flow, roles pass typed artifacts to each other: notes, a plan, a patch,
then a review. When a review asks for changes, its findings go back to the
coder, and the reviewer looks again, up to `max_rounds` more times.

| Flow | Who did what | What happened |
|---|---|---|
| `scout-fix-review` | Codex scouts and fixes, Claude reviews | Fixed the counting bug; Claude approved in round 1 with real minor findings |
| `cross-vendor-build` | Claude plans, Codex builds, Codex reviews | Round 1 requested changes (a real bug); fixed; approved in round 2 |
| `claude-builds` | Codex plans, Claude builds in `acceptEdits`, Codex reviews | `--stopwords` option, 23 tests, approved in round 1 |
| `plan-build-review` | Codex plans, builds, reviews | Three rounds of floating-point findings, then `flow.review_changes_requested` |

**Codex fixes, Claude reviews** (in `~/garuda-wordfreq`):

```bash
garuda flow run scout-fix-review -t "Bug report: wordfreq counts 'The' and 'the' as different words, and keeps punctuation, so 'cat.' and 'cat' are counted separately. Fix the counting so case and surrounding punctuation are ignored, keep apostrophes inside words (don't), and add tests."
```

The Codex scout found the cause and Codex fixed `words()`. Claude approved in
round 1 with one minor and two nit findings. The minor one: `string.punctuation`
covers ASCII only, so curly quotes and em dashes are still counted. The output
became `3 the`, `2 cat`.

**Claude plans, Codex builds, Codex reviews** (in `~/garuda-reconnect`):

```bash
garuda flow run cross-vendor-build -t "After retries run out, expose why: record the last connection failure reason and the number of attempts made, reset both on the next successful connect, and add deterministic tests. Preserve retry attempts, delays and the existing status values."
```

This flow needed two rounds. In round 1 the Codex reviewer requested changes
with a `[major]` finding: the diagnostics were cleared before a successful
connection, contrary to the plan. The coder fixed that and added a test, and
round 2 approved.

**Codex plans, Claude builds, Codex reviews** (in `~/garuda-wordfreq`):

```bash
garuda flow run claude-builds -t "Add a --stopwords FILE option: words listed in FILE (one per line, compared after the same normalization) are not counted. Default behavior is unchanged. Add tests."
```

Claude edited the files itself in `acceptEdits` mode, and the Codex reviewer
approved in round 1.

**When the reviewer keeps asking.** A reviewer is not obliged to approve. In
this run on `~/garuda-reconnect`, the Codex reviewer found a new floating-point
edge case in each of three rounds, and the flow stopped:

```bash
garuda flow run plan-build-review -t "Add a max_total_delay option: reconnect() stops retrying once the sum of delays would exceed it, records 'gave up after max_total_delay' as the failure reason, and leaves other behaviour unchanged. Add deterministic tests."
```

```text title="What you should see"
[garuda] review_changes_requested after 3 round(s) (a review, not verification)
{"flow_session": "…", "state": "stopped", "code": "flow.review_changes_requested"}
```

The changes stay in your working tree for you to finish or discard. Review
approval is not verification either way: to have Garuda run your tests against
the result, add `--check "python -m pytest -q"`. That needs the Linux supervisor;
see [Level 5](teams.md#run-a-plan-build-review-flow).

## 5. Switch harness modes

Name a mode on the role, or switch it for one run with `--harness-mode`. These
were run in `~/garuda-wordfreq`:

```bash
garuda run --role claude-coder -t "Create a file NOTE.txt containing the word hello. Do nothing else."
garuda run --role claude-coder --harness-mode default -t "Create a file NOTE.txt containing the word hello. Do nothing else."
garuda run --role coder --harness-mode agent-full-access -t "…"
```

- The first ran in `acceptEdits` and wrote the file.
- The second ran in Claude Code's ask-first `default`. A headless run answers
  no approvals, so `Write NOTE.txt` was denied and no file was written. Run it
  in an interactive terminal to answer the request yourself.
- The third refused before launch: `role.mode_exceeds_permissions:
  agent-full-access on codex needs permissions: yolo or higher, more than
  permissions: auto allows`.

To keep a mode, put it on the role:

```yaml title="garuda.yaml"
roles:
  careful-coder: {harness: claude, model_id: sonnet, effort: high, harness_mode: default}
```

See [A role's harness mode](../workflows/roles.md#a-roles-harness-mode)
for every mode, what it needs and the defaults.

## 6. Watch it in the dashboard

```bash
garuda web --read-only --allow-workspace ~/garuda-reconnect
```

Open the printed token URL.

- **Activity** lists every run, with its runtime, role and model,
  such as `codex · role coder · acp:codex/gpt-5.6-sol`. A flow's page shows
  each step and attempt, the artifacts passed between them, whether each
  attempt changed the workspace, every recorded identity, and the review
  outcome, such as **approved after 2 rounds**. Its **Picture** tab draws the
  whole flow.
- **A Codex or Claude run's page** shows **What Garuda recorded** in its timeline:
  harness and adapter version, role, model, effort, the harness mode that
  ran, the write policy, per-turn counts of message events, tool calls, tool
  results, approval requests and errors, and each approval with its outcome.
  **Models used**, under **Details**, shows the context snapshot each turn reported. For Claude,
  that includes the model that actually ran (`claude-sonnet-5-5`) and its
  estimated cost. These snapshots were recorded on the older adapter pair
  (see the "Tested with" note at the top); whether 0.110.1 and 2.9.0 report them
  is not yet confirmed.
- **Setup**, under **Connections**, shows each role's permissions and write policy, harness mode and
  agent.
- **Usage** counts these snapshots as left out, because they report
  occupancy, not billable usage.

Garuda never stores Codex's or Claude's own messages or tool calls, only their
counts. To keep that trail for one run:

```bash
garuda run --role claude-reviewer --no-edits --trajectory trail.jsonl -t "In one sentence, what does client.py do?"
```

## 7. Inspect and recover

Every `garuda flow run` ends with a line such as
`{"flow_session": "…", "state": "completed"}`, or `"state": "stopped"` with a
stop `code`. Use that ID:

```bash
garuda flow show FLOW_ID
garuda flow resume FLOW_ID
```

A resume continues after the last finished step and never replays a step
blind. A reviewed step counts as finished only when its review approved it;
an unresolved review stops the resume with `flow.review_unresolved`, and you
start a new flow. What a resume may run again (a step stopped by a limit, a
checked flow's interrupted step) is in
[Run a plan → build → review flow](teams.md#run-a-plan-build-review-flow).

**When a subscription limit stops a step.** A Claude step that hits its usage
limit stops the flow with `flow.quota_wait` and records the reset Claude
reported; `garuda flow show FLOW_ID` prints the window and reset time. Run
`garuda flow resume FLOW_ID` after the reset; before it, the resume refuses
with `flow.quota_wait`. To have Garuda continue such flows by itself, run
`garuda recovery enable` once before starting them: an hourly check resumes
each enrolled flow after its limit resets, and `garuda recovery status` shows
what is waiting. Codex flows are enrolled only on the host Codex adapter
2.1.1. See
[Continue quota-stopped Codex and Claude flows](automate.md#continue-quota-stopped-codex-and-claude-flows).

**When Garuda itself was killed.** A step that was running is quarantined, and
`garuda flow resume` refuses with the step, attempt and next command, so you
can look at the workspace first. A flow started with `--check` runs each step
under a Linux supervisor; there, `flow resume` continues after a hard kill
when Garuda can prove the step's processes are gone. See
[Interruptions](../workflows/recovery.md#interruptions-and-quarantine).

**To undo a step's edits,** start the flow in its own worktree:

```bash
garuda flow run claude-builds --isolation worktree -t "…"
garuda flow show FLOW_ID
garuda flow rollback FLOW_ID --to 1
```

```text title="What you should see"
  worktree: ~/.agent/worktrees/…/FLOW_ID (branch garuda/FLOW_ID)
  checkpoint 1: plan attempt 1; 222d276514ff; 2026-12-05T19:18:03+00:00
  checkpoint 2: build attempt 1; 4cafca4c205e; 2026-12-05T19:18:06+00:00
[garuda] restored ~/.agent/worktrees/…/FLOW_ID to checkpoint 1; the state before it is checkpoint 2 (`garuda flow rollback 943ac1fd --to 2` undoes this)
```

Your checkout is not touched. Garuda checkpoints the worktree after each step
attempt. `flow rollback` refuses while the flow is running, and it records the
current state first, so the command it prints undoes it. When you are happy,
`garuda sessions merge FLOW_ID --check "python -m pytest -q"` checks the result
and merges it into your branch. See
[Worktree flows and checkpoints](../workflows/long-running-steps.md#worktree-isolation-and-checkpoints).

## When something goes wrong

Every refusal and stop prints a code. These are the ones this walkthrough can
produce.

| You see | What it means | What to do |
|---|---|---|
| `harness.unknown` | The `--runtime` id is mistyped | Use an id from the list the message prints |
| `role.options_unproven` | The installed adapter version is not one Garuda has proven for setting a role's model, effort or mode | Install a version from [step 1](#1-set-up-once) |
| `workspace.readonly_unenforced` | A no-edits step has no Docker confinement image | Name an image under `harnesses`, or opt in to the [separated tier](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier) |
| `flow.step_failed: … after Garuda denied: …` | A read-only step asked to change a file, or an ask-first mode had nobody to answer | Keep the `read-only` agent on no-edits roles; pick a mode that fits ([section 5](#5-switch-harness-modes)) |
| `role.mode_exceeds_permissions` | The harness mode needs more than the role's `permissions` allow | Choose a lower mode or raise the role's `permissions` |
| `flow.review_changes_requested` | The reviewer still had findings after the last round | Finish or discard the changes in your working tree, then start a new flow |
| `flow.review_unresolved` | You resumed a flow whose review never approved | Start a new flow |
| `flow.quota_wait` | A subscription usage limit stopped a step | Resume after the reset `garuda flow show FLOW_ID` prints, or enable [scheduled recovery](../features/scheduled-recovery.md) |
| `flow.verification_unavailable` | `--check` on a flow needs the Linux supervisor | Run the flow on Linux, or run your tests yourself afterwards |

More help: [what to do when a flow stops](../workflows/recovery.md#what-to-do-when-a-flow-stops)
and [common first-run failures](../features/diagnostics.md#common-first-run-failures).

## What to watch for

- **Readonly ACP requires Docker.** Readonly permissions and no-edits policies
  require a configured [Docker image](teams.md#keep-a-role-from-changing-anything).
  Garuda proves the read-only workspace mount before starting the harness.
- **Bound long steps.** A step can carry `limits` (`deadline_min`,
  `silence_min`, `tool_silence_min`) so a stuck harness is stopped instead of
  holding the flow, and `long_run` keeps one step prompting the same harness
  over many turns. See
  [Let one step work for hours](teams.md#let-one-step-work-for-hours) and
  [Step limits](../workflows/long-running-steps.md#step-limits).
- **Asking modes need someone to answer.** In a flow or headless run, every
  request is denied. Codex then ends its turn, and the step fails with the
  denied action named.
- **Linux only:** acceptance checks on a flow (`garuda flow run … --check`;
  elsewhere it refuses with `flow.verification_unavailable` before any step) and starting flows, background
  runs or worktrees from the dashboard. The CLI's `--bg` and
  `--isolation worktree` work on macOS too.
- **Not available with subscriptions alone:** recipes run on the native harness, and
  consults are started by native roles. Both need a configured native model.

## Next steps

<div class="grid cards" markdown>

-   :material-pencil-ruler: **Write your own flow**

    ---

    Every flow and step option, with examples.

    [:octicons-arrow-right-24: Level 5](teams.md#write-your-own-flow)

-   :material-package-variant-closed: **Ready-to-use workflows**

    ---

    What each starter does and needs.

    [:octicons-arrow-right-24: Starters](workflows.md)

-   :material-clock-check-outline: **Continue after a usage limit**

    ---

    Let a flow resume by itself once a subscription limit resets.

    [:octicons-arrow-right-24: Scheduled recovery](../features/scheduled-recovery.md)

-   :material-monitor-dashboard: **Web dashboard**

    ---

    Watch sessions, flows, approvals and usage in a browser.

    [:octicons-arrow-right-24: Open the guide](../guides/web-dashboard.md)

</div>
