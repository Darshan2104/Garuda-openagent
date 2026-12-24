# Publish a flow and follow its pull request

Push an approved flow's work as a branch, open a pull request, and send CI failures and review comments back to the coder.

<p class="gd-facts" markdown>Before you start: a flow that ran with `isolation: worktree`
and ends with a review step · the [GitHub CLI](https://cli.github.com/) logged
in (`gh auth login`) · `publish.enabled: true` in your user settings</p>

## Quick example

Use this when a reviewed change should reach GitHub as a pull request.

```yaml title="~/.agent/settings.yaml"
publish:
  enabled: true
```

```bash
garuda flow run plan-build-review -t "Fix the rounding error in the invoice total" --isolation worktree
garuda flow publish latest
garuda flow follow latest --once
```

`flow publish` shows what it will push and asks `[y/N]` before it pushes.
`flow follow --once` reads the pull request one time and starts at most one
round.

```mermaid
flowchart TD
  run["garuda flow run<br/>in a worktree"] -- "review approved" --> publish["garuda flow publish"]
  publish -- "pushes the branch,<br/>opens the pull request" --> follow["garuda flow follow"]
  follow -- "CI failed, or a comment<br/>from an allowed author" --> round["round: coder fixes,<br/>reviewer reviews"]
  round -- "fresh approval:<br/>push, keep following" --> follow
  follow -- "merged or closed" --> done(["follow ends"])
  click publish "#publish-an-approved-flow" "Publish an approved flow"
  click follow "#follow-the-pull-request" "Follow the pull request"
```

!!! note "Garuda never merges a pull request"
    You merge it yourself. Publishing is never a flow step: each command is
    one you run, for one flow.

## What the two commands do

A worktree flow ends with a local result: a review verdict and, for a checked
flow, the result of its checks. Two opt-in commands take it further. Each is
one you run yourself, for one flow:

- `garuda flow publish FLOW_ID` pushes the approved work as a branch and opens
  a pull request with the `gh` CLI you are logged in to.
- `garuda flow follow FLOW_ID` watches that pull request. A failing required
  CI check, or a new comment from someone you allow, starts a **round**: the
  coder gets the failure or the comment as fenced data, a reviewer reviews the
  new candidate, and only a fresh approval is pushed.

## Turn it on

Publishing is off until your **user** settings file turns it on. A project
file can't: a `publish` or `follow` key in a project's `settings.yaml` is not
read, and in a `garuda.yaml` it is refused with `config.conflict`.

```yaml title="~/.agent/settings.yaml"
# or the file GARUDA_GLOBAL_SETTINGS names
publish:
  enabled: true
  remote: origin                 # where the branch is pushed
  allowed_commenters: [octocat]  # whose comments start a round; default: only you
follow:
  max_rounds: 3                  # rounds per pull request
  poll_sec: 60                   # seconds between polls
```

With it off, both commands refuse with `publish.disabled` and touch neither
Git nor `gh`. All keys are described in the
[configuration reference](../reference/configuration.md#publish-and-follow-in-settingsyaml).

You need the [GitHub CLI](https://cli.github.com/) logged in (`gh auth login`).
Garuda runs `gh` and `git push` as you, with your credential helper and your
Git hooks; it never reads or stores a token.

## Publish an approved flow

Run a flow in its own worktree, with a review step (and checks, if you want
them):

```bash
garuda flow run plan-build-review -t "Fix the total" --isolation worktree --check "pytest -q"
garuda flow publish latest
```

`publish` prints exactly what it will push and where: the remote and its URL,
the new branch `garuda/<flow id>`, the parent commit, the tree and every
changed file. It then asks `[y/N]`. Without a terminal it refuses with
`publish.confirmation_required` unless you pass `--yes`. `--title` sets the
pull request title and `--base` the branch it targets (default: the branch
your checkout is on).

It refuses, and pushes nothing, when:

| Code | Why |
|---|---|
| `publish.not_worktree` | The flow did not run in its own worktree, or the worktree is gone or replaced. |
| `publish.not_approved` | The flow did not complete, or no review approved it. |
| `publish.unverified` | A checked flow whose checks did not pass. |
| `publish.candidate_changed` | The worktree is no longer the exact candidate the review approved. |
| `publish.no_change` | The approved tree is the commit the flow started from. |
| `publish.already_published` | This flow already has a pull request; follow it instead. |
| `publish.no_remote`, `publish.no_base`, `publish.no_identity` | No such remote, no branch to target (pass `--base`), or no Git identity for the commit. |
| `publish.gh_missing`, `publish.gh_failed`, `publish.git_failed` | `gh` is missing, or a `gh` or `git` call failed. |

If `gh` fails after the push (for example while opening the pull request),
the branch is pushed and recorded but has no pull request yet. Run
`garuda flow publish FLOW_ID` again: it re-checks that the worktree is still
the approved candidate, pushes the same commit (no new one), reuses a pull
request the first run already opened for the branch, or opens it.

The commit holds the worktree's files as the review approved them, on top of
the commit the flow started from. Your checkout, the worktree's own branch and
its `HEAD` are not moved. The push is fast-forward only, never forced.

## Follow the pull request

```bash
garuda flow follow FLOW_ID          # poll every follow.poll_sec until merged or closed
garuda flow follow FLOW_ID --once   # poll once, run at most one round, exit
```

`FLOW_ID` may also name a round flow (as `latest` does right after a round):
it stands for the flow it is a round of.

Each poll reads the pull request:

- merged or closed: the follow ends (exit 0);
- its head is not the commit Garuda pushed: it stops with `follow.head_changed`
  (Garuda only pushes on top of its own commit);
- a required check failed on that head, or there is a new comment (issue
  comment, review comment or review body, read across every page) from an
  allowed author: a round starts with all of them.

Comments from anyone not in `allowed_commenters` start nothing. A round is a
new flow with the same name, task and checks, run in the published flow's
worktree. Its reviewed step's first attempt gets the failing check's name and
the last 4,000 characters of its failed-step log, or the comments, redacted and
fenced as `pull-request-feedback`. When the reviewed step is a
[parallel editing](defining-flows.md#review-rounds-on-a-parallel-editing-step)
step, its lead gets the feedback and its workers get only the lead's tasks.
The whole block is at most 16,000 characters. The reviewer never sees it. It reviews the new candidate from a
fresh review packet as in any flow, and a checked flow runs its checks again.
Only a round that completes with a fresh approval (and passing checks) is
committed on top of the last pushed commit and pushed.

A follow stops (exit 2) with a code it records and tells you. Run
`garuda flow follow FLOW_ID` again to continue from the record:

| Code | Why | What to do |
|---|---|---|
| `follow.max_rounds` | `follow.max_rounds` rounds ran. | Raise it, or take over by hand. |
| `follow.no_change` | The round's approved tree is what was already pushed. | Look at the failure yourself. |
| `follow.round_stopped` | The round flow did not complete with an approval. | If `garuda flow resume ROUND` can continue it, the message names that command; the next follow pushes the round once it is approved. A round without checks continues after any interruption, a resumable step stop (a failed step, a missing output, a deadline, a usage limit) or its step's settled refusal; a checked round only from its resume checkpoint, a crashed step or an interrupted check phase. Otherwise (its review requested changes, it was quarantined) the round is set aside as `abandoned`: nothing is pushed, its items stay handled, and the next follow goes on. |
| `follow.head_changed` | Someone else pushed to the branch. | Garuda won't push over it. |
| `follow.workspace_changed` | The worktree is not the last pushed tree: edited by hand, or holding an abandoned round's changes. | Restore it as the message says (`git -C WORKTREE restore --source=COMMIT --staged --worktree :/`, then `git -C WORKTREE clean -fd`), then follow again. |

## Design

The first version is deliberately small.

- **GitHub only, through `gh`.** No provider interface yet.
- **A round is a new flow linked to the first.** Review, the fresh packet,
  checks and the approval record all run through the ordinary engine. The
  round flow's meta carries `flow_follow: {origin, round}`. A completed flow's
  journal and receipts are never reopened.
- **Records.** Records live in `<flow session>/publish/`: `publish.json` (remote,
  branch, pull request number and URL, commit, tree, `packet_digest`) and
  `follow.json` (rounds, pushed commits with their `packet_digest`, handled
  trigger keys, the last stop code). They hold no log text, no comment bodies
  and no token. Each pushed commit is also pinned locally as
  `refs/garuda/publish/<flow>/<round>`. `publish.json` is written right after
  the push, with no pull request yet, so a publish that fails at `gh` is
  finished by the next one rather than stranding the branch.
- **Feedback text.** The fenced feedback is not in the task, the inputs or the
  review packet. In a checked round (or one that can wait out a usage limit),
  it is saved, like any text the coder step was given, in the round flow's own
  metadata (`flow_continuation`) while the first review is open, so a resumed
  round still gives it to the coder; the engine drops it once the review
  approves or asks for changes. `publish/*.json` never holds it.
- **Binding.** Every push re-derives its tree from the flow id. The flow
  completed, a valid `review_approved` record's workspace version equals the
  worktree's fingerprint now, and a checked flow's verification passed. Callers
  cannot hand it a commit.
- **Triggers.** A trigger is marked handled once its round is started and
  recorded. A failed check is keyed by the head commit, so a new push re-arms
  it.

This is a guardrail on what Garuda pushes, not a sandbox: your own Git hooks
and credentials apply to the push, and the coder in a round can do whatever
its role allows in the worktree.

Not in this version:

- other providers than GitHub;
- [notifications](run-watch-resume.md#get-told-when-a-flow-stops-or-waits)
  for follow events;
- waiting out a usage limit during a long follow (a round stopped on a limit is
  `follow.round_stopped`; resume it, then follow again);
- a dashboard or SDK surface, or a background or daemon watch;
- pull requests from a fork;
- flows that are approved other than by a terminal review step;
- re-running failed CI.

Within a round, only the reviewed step's first attempt gets the feedback, and
a round re-runs the whole flow, earlier steps such as a planner included,
without it.

## Next steps

<div class="grid cards" markdown>

-   :material-source-branch: **Worktree isolation**

    ---

    Run a flow in its own worktree and merge it yourself.

    [:octicons-arrow-right-24: Read](long-running-steps.md#worktree-isolation-and-checkpoints)

-   :material-check-decagram: **Checked flows**

    ---

    Publish only work whose checks passed.

    [:octicons-arrow-right-24: Add checks](checked-flows.md)

-   :material-view-grid-outline: **Examples gallery**

    ---

    A complete flow that publishes a pull request.

    [:octicons-arrow-right-24: Open the example](examples.md#publish-a-pull-request)

-   :material-cog-outline: **Settings reference**

    ---

    Every `publish` and `follow` key.

    [:octicons-arrow-right-24: Look up](../reference/configuration.md#publish-and-follow-in-settingsyaml)

</div>
