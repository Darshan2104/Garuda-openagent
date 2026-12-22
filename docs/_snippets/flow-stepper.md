<!-- Interactive explainer "A flow, step by step".
     Embed it with the snippets include line for docs/_snippets/flow-stepper.md.
     Its links start with ../ so embed it only on a page exactly one folder below
     docs/ (docs/workflows/index.md, docs/guides/how-garuda-works.md).
     Behaviour: docs/assets/javascripts/explainers.js. Styles: docs/assets/stylesheets/explainers.css.
     With scripts off, every step is shown in order. -->
<div class="gd-ex gd-flow" data-gd-explainer="flow-stepper" data-gd-max-rounds="2" markdown>

<div class="gd-flow__intro" markdown>

This walks through the packaged `plan-build-review` flow. In this example the planner and the reviewer run on Claude Code and the coder runs on Codex; you choose the harness and model of each [role](../workflows/roles.md) in `garuda.yaml`.

```bash
garuda flow run plan-build-review -t "Add a /health endpoint with a test" --check "python -m pytest -q"
```

</div>

<div class="gd-flow__track" data-gd-controls hidden>
<button type="button" class="gd-flow__node" data-gd-goto="plan">Plan</button>
<button type="button" class="gd-flow__node" data-gd-goto="build">Build</button>
<button type="button" class="gd-flow__node" data-gd-goto="review">Review</button>
<div class="gd-flow__loop" data-gd-loop>changes requested: back to build</div>
<button type="button" class="gd-flow__node" data-gd-goto="checks">Your checks</button>
<button type="button" class="gd-flow__node" data-gd-goto="done">Done</button>
</div>

<div class="gd-ex__bar gd-flow__bar" data-gd-controls hidden>
<button type="button" data-gd-action="back">Back</button>
<button type="button" data-gd-action="next">Next</button>
<button type="button" data-gd-action="play" data-gd-label-on="Pause" aria-pressed="false">Play</button>
<span class="gd-flow__status" data-gd-status data-gd-template="Review round {n} of {max}"></span>
</div>

<div class="gd-ex__panels gd-flow__steps" data-gd-live markdown>

<div class="gd-ex__panel" data-gd-step="plan" data-gd-node="plan" markdown>

**1. Plan**

- **Who acts:** the `planner` role, on Claude Code. The step is `no-edits`: it may read the project but not change it.
- **What is produced:** a `plan`, which Garuda hands to the build step.
- **What Garuda records:** a line in the flow's journal before the step starts, and a receipt when it ends. The step is saved as its own session.

</div>

<div class="gd-ex__panel" data-gd-step="build" data-gd-node="build" markdown>

**2. Build**

- **Who acts:** the `coder` role, on Codex. It reads the plan and edits files in your workspace.
- **What is produced:** a `patch`: the coder's short summary of its change. Garuda adds its own diff of the change for the next step.
- **What Garuda records:** a receipt with what the step read, what it produced and the workspace version before and after.

</div>

<div class="gd-ex__panel" data-gd-step="review" data-gd-node="review" markdown>

**3. Review**

- **Who acts:** the `reviewer` role, on Claude Code. A reviewer on a different model from the coder gives an independent opinion. The step is `no-edits`.
- **What is produced:** a `review`. It either approves the change or requests changes and lists its findings.
- **What Garuda records:** the review and the exact version of the work it was given.

<div class="gd-flow__branch" data-gd-controls hidden>
<span class="gd-ex__label">What does the reviewer say?</span>
<button type="button" data-gd-action="approve">Approved</button>
<button type="button" data-gd-action="changes">Changes requested</button>
</div>

</div>

<div class="gd-ex__panel gd-ex__panel--branch" data-gd-step="rework" data-gd-node="build" markdown>

**Changes requested: back to build**

- **Who acts:** only the `coder` runs again, this time with the reviewer's findings. Then the `reviewer` reviews the new version.
- **How many times:** `max_rounds: 2` in this flow, so the coder may be sent back twice. [You set the limit](../workflows/defining-flows.md) on the reviewed step.
- **What Garuda records:** each round is a new attempt with its own receipt, so you can see what changed between rounds.

</div>

<div class="gd-ex__panel gd-ex__panel--stop" data-gd-step="stopped" data-gd-node="review" markdown>

**Round limit reached: the flow stops**

- **What happens:** the reviewer still requests changes after the last allowed round, so the flow stops with the code `flow.review_changes_requested`. The checks do not run.
- **What you have:** the coder's latest change is in your workspace, and the reviewer's findings are in the flow's record.
- **What Garuda records:** the flow's state is `stopped`, with the code, the step and the message.

```bash
garuda flow show latest
```

</div>

<div class="gd-ex__panel" data-gd-step="checks" data-gd-node="checks" markdown>

**4. Your checks**

- **Who acts:** Garuda, not an agent. It runs each command you passed with `--check`, here `python -m pytest -q`.
- **What is produced:** `verification: passed` or `verification: failed`. With no check, the flow reports `verification: unavailable`. An approved review is not verification.
- **What Garuda records:** each check's command, exit code, duration and result. [Checked flows](../workflows/checked-flows.md) need Linux.

</div>

<div class="gd-ex__panel" data-gd-step="done" data-gd-node="done" markdown>

**5. Done**

- **What happens:** every step has settled, so the flow's state is `completed`.
- **What you have:** the change in your workspace, ready for you to read with `git diff`.
- **What Garuda records:** the flow is a session, and so is each step. You can read, export or [resume](../workflows/run-watch-resume.md) them later.

```bash
garuda flow show latest
```

</div>

</div>

</div>
