<!-- Interactive explainer "How Garuda fits together".
     Embed it with the snippets include line for docs/_snippets/fit-together.md.
     Embed it only on a page that sits directly in docs/ (the home page, docs/index.md):
     the link targets at the end of this file are relative to the page that embeds it.
     They are reference-style links so that they are checked where they are used, by
     the strict site build of the embedding page, and not from this folder.
     Behaviour: docs/assets/javascripts/explainers.js. Styles: docs/assets/stylesheets/explainers.css.
     With scripts off, the map and all three explanations are shown. -->
<div class="gd-ex gd-fit" data-gd-explainer="fit-together" markdown>

<div class="gd-ex__bar" data-gd-controls hidden>
<span class="gd-ex__label">Show me</span>
<div class="gd-ex__choices" data-gd-group="path" role="group" aria-label="Which way of working to show">
<button type="button" data-gd-value="one">One agent</button>
<button type="button" data-gd-value="team">A team of agents</button>
<button type="button" data-gd-value="both">Both together</button>
</div>
</div>

<div class="gd-fit__map" markdown>

<div class="gd-fit__end gd-fit__you" markdown>

**You**

A task in plain words

</div>

<div class="gd-fit__lanes" markdown>

<div class="gd-fit__lane" data-gd-lit="path:one|both" markdown>

[**Native harness**][gd-fit-harness] <span class="gd-pill">API key or local model</span>

<div class="gd-fit__parts" markdown>

- [One agent][gd-fit-harness-run-and-chat]
- [Garuda's tools][gd-fit-harness-tools]
- [Permission screening][gd-fit-harness-permissions]
- [Workspace][gd-fit-harness-workspaces]

</div>

</div>

<div class="gd-fit__bridge" data-gd-lit="path:both" markdown>

A role can run on the native harness: [`harness: native`][gd-fit-guides-harness-and-workflows]

</div>

<div class="gd-fit__lane" data-gd-lit="path:team|both" markdown>

[**Workflow**][gd-fit-workflows] <span class="gd-pill gd-pill--brand">Your subscriptions, no API key</span>

<div class="gd-fit__parts gd-fit__parts--chain" markdown>

- [Planner][gd-fit-workflows-roles]
- [Coder][gd-fit-workflows-roles]
- [Reviewer][gd-fit-workflows-roles]
- [Review rounds][gd-fit-workflows-defining-flows]
- [Your checks][gd-fit-workflows-checked-flows]

</div>

Each role runs on a harness: [Claude Code, Codex and others][gd-fit-guides-external-harnesses].

</div>

</div>

<div class="gd-fit__end gd-fit__out" markdown>

[**Sessions**][gd-fit-harness-sessions]

Every run and every step is saved. Read them in the terminal or the [dashboard][gd-fit-guides-web-dashboard].

</div>

</div>

<div class="gd-ex__panels" data-gd-live markdown>

<div class="gd-ex__panel" data-gd-when="path:one" markdown>

**One agent: the native harness**

- One model works on your task in Garuda's own agent loop, with Garuda's tools.
- Garuda screens every tool call (allow, ask or deny) and runs commands in the workspace you choose.
- It needs a provider API key or a local model.

```bash
garuda run -t "Fix the failing date parser test"
```

Read next: [Run and chat][gd-fit-harness-run-and-chat]

</div>

<div class="gd-ex__panel" data-gd-when="path:team" markdown>

**A team of agents: a workflow**

- You name roles in `garuda.yaml`: a planner, a coder, a reviewer. Each runs on a harness such as Claude Code or Codex, with that tool's own login.
- A flow chains the roles. The reviewer can send the work back to the coder for a set number of rounds.
- Your checks, such as your tests, decide whether the result is verified. A review alone does not.

```bash
garuda flow run plan-build-review -t "Add a /health endpoint with a test"
```

Read next: [Your first flow][gd-fit-workflows-first-flow]

</div>

<div class="gd-ex__panel" data-gd-when="path:both" markdown>

**Both together**

- A role with `harness: native` runs on Garuda's own harness inside a flow, next to roles on Claude Code or Codex.
- A role also runs one task on its own, without a flow. That is the quickest way to try a role.
- Either way, each run and each flow step is a session you can inspect and resume.

```bash
garuda run --role coder -t "Fix the failing date parser test"
```

Read next: [Harness and workflows together][gd-fit-guides-harness-and-workflows]

</div>

</div>

</div>

[gd-fit-guides-external-harnesses]: guides/external-harnesses.md
[gd-fit-guides-harness-and-workflows]: guides/harness-and-workflows.md
[gd-fit-guides-web-dashboard]: guides/web-dashboard.md
[gd-fit-harness]: harness/index.md
[gd-fit-harness-permissions]: harness/permissions.md
[gd-fit-harness-run-and-chat]: harness/run-and-chat.md
[gd-fit-harness-sessions]: harness/sessions.md
[gd-fit-harness-tools]: harness/tools.md
[gd-fit-harness-workspaces]: harness/workspaces.md
[gd-fit-workflows]: workflows/index.md
[gd-fit-workflows-checked-flows]: workflows/checked-flows.md
[gd-fit-workflows-defining-flows]: workflows/defining-flows.md
[gd-fit-workflows-first-flow]: workflows/first-flow.md
[gd-fit-workflows-roles]: workflows/roles.md
