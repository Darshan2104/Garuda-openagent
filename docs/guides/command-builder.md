# Command builder

Click through five choices and copy a ready `garuda run` command.

This page builds a single `garuda run` command for you, for anyone who knows
what they want done but not yet which flags do it. Pick what you want to do and
where it should run. The command updates as you click, and the copy button
copies it as shown.

## How to use it

<div class="gd-steps" markdown>

1.  **Pick what you want to do**

    For example **Fix a bug**. The task text in step 5 fills in with an
    example you can replace.

2.  **Pick where commands run and which agent does the work**

    **My machine** and **Garuda (native)** are the defaults. Choose
    **Claude Code** or **Codex** to use that subscription login; choices that
    only the native harness supports are then switched off.

3.  **Add extras, write your task and copy**

    Each choice adds its flags to the command and a line below it explaining
    them. Paste the command in a terminal in your project directory.

</div>

## Build your command

<div class="gb" data-garuda-builder data-command="garuda run" markdown>

<div class="gb-step">
<p class="gb-label">1 · What do you want to do?</p>
<div class="gb-options" data-group="goal">
<button data-args="--mode readonly" data-task="Explain how this project is organized and where the entry points are" data-explain="--mode readonly blocks Garuda's file-writing tools and any shell command that isn't a plain inspection command. It is a guardrail with known gaps, not a sandbox.">Understand code</button>
<button data-args="--agent reviewer --mode readonly" data-task="Review the changes in review.diff and list concrete problems" data-explain="--agent reviewer uses the built-in read-only reviewer profile." data-note="Read-only runs can't call git. Save the diff first: git diff HEAD &gt; review.diff">Review changes</button>
<button data-args="--agent plan" data-task="Plan how to add input validation to the signup form" data-explain="--agent plan can read and inspect, but its profile denies file edits.">Plan a change</button>
<button data-args="" data-task="Find and fix the failing test" data-explain="The default build profile can edit files and run commands. Dangerous commands are refused, and actions that need approval are denied in a headless run (use garuda chat to approve them).">Fix a bug</button>
<button data-args="--mode rigorous" data-task="Fix the failing tests and show evidence that they pass" data-explain="--mode rigorous adds planning, critique and repair, plus acceptance and evidence checks before Garuda accepts the result. It makes extra model calls." data-note="Rigorous mode costs noticeably more model calls than the default.">Fix and prove it</button>
</div>
</div>

<div class="gb-step">
<p class="gb-label">2 · Where should commands run?</p>
<div class="gb-options" data-group="where">
<button data-args="" data-explain="Commands run on your machine as you, in the current directory.">My machine</button>
<button data-args="--workspace-kind sandbox" data-native-only data-explain="--workspace-kind sandbox uses the OS sandbox (Bubblewrap or macOS Seatbelt) to limit writes and network. It does not stop the agent reading host files." data-note="The sandbox refuses to start if no OS backend is available.">OS sandbox</button>
<button data-args="--workspace-kind docker --no-network" data-native-only data-explain="--workspace-kind docker runs commands in a container with the project mounted at /workspace; --no-network turns off container networking." data-note="Needs a running Docker daemon. The default image is ubuntu:22.04; add --docker-image python:3.12 (or similar) when you need a toolchain.">Docker, no network</button>
<button data-args="--workspace-kind docker" data-native-only data-explain="--workspace-kind docker runs commands in a container with the project mounted at /workspace and bridged networking." data-note="Needs a running Docker daemon.">Docker with network</button>
</div>
</div>

<div class="gb-step">
<p class="gb-label">3 · Which agent does the work?</p>
<div class="gb-options" data-group="engine">
<button data-args="" data-explain="Garuda's own agent loop does the work, with Garuda's tools, permission rules and completion checks.">Garuda (native)</button>
<button data-args="--runtime claude" data-external data-explain="--runtime claude starts Claude Code through ACP, using your own Claude Code login." data-note="External harnesses run as their own process on your machine with their own permissions. Garuda records the session and workspace changes, but it does not verify the result, and its run modes, permission rules and workspace kinds do not apply. Install and log in to the vendor CLI first.">Claude Code</button>
<button data-args="--runtime codex" data-external data-explain="--runtime codex starts Codex through ACP, using your own Codex login." data-note="External harnesses run as their own process on your machine with their own permissions. Garuda records the session and workspace changes, but it does not verify the result, and its run modes, permission rules and workspace kinds do not apply. Install and log in to the vendor CLI first.">Codex</button>
<button data-args="--runtime opencode --permission-mode auto" data-external data-explain="--runtime opencode starts OpenCode through ACP, using OpenCode's own configuration. --permission-mode auto is needed because OpenCode starts in its build mode, which runs tools by your OpenCode permission rules; a smart run refuses." data-note="External harnesses run as their own process on your machine with their own permissions. Garuda records the session and workspace changes, but it does not verify the result, and its run modes, permission rules and workspace kinds do not apply. Install and log in to the vendor CLI first.">OpenCode</button>
<button data-args="--runtime cursor --permission-mode yolo" data-external data-explain="--runtime cursor starts Cursor Agent through ACP, using your own Cursor login. --permission-mode yolo is required because Garuda does not classify Cursor's permission modes yet, so Cursor runs in its own mode, unchecked." data-note="External harnesses run as their own process on your machine with their own permissions. Garuda records the session and workspace changes, but it does not verify the result, and its run modes, permission rules and workspace kinds do not apply. Install and log in to the vendor CLI first.">Cursor</button>
<button data-args="--runtime pi --permission-mode yolo" data-external data-explain="--runtime pi starts Pi through ACP, using your own Pi login. --permission-mode yolo is required because Garuda does not classify Pi's permission modes yet, so Pi runs in its own mode, unchecked." data-note="External harnesses run as their own process on your machine with their own permissions. Garuda records the session and workspace changes, but it does not verify the result, and its run modes, permission rules and workspace kinds do not apply. Install and log in to the vendor CLI first.">Pi</button>
<button data-args="--runtime goose --permission-mode yolo" data-external data-explain="--runtime goose starts Goose through ACP, using Goose's own configuration. --permission-mode yolo is required because Garuda does not classify Goose's permission modes yet, so Goose runs in its own mode, unchecked." data-note="External harnesses run as their own process on your machine with their own permissions. Garuda records the session and workspace changes, but it does not verify the result, and its run modes, permission rules and workspace kinds do not apply. Install and log in to the vendor CLI first.">Goose</button>
</div>
</div>

<div class="gb-step">
<p class="gb-label">4 · Extras (optional, pick any)</p>
<div class="gb-options" data-group="extras" data-multi>
<button data-args="--deadline-sec 900" data-explain="--deadline-sec 900 gives the run a 15-minute wall-clock budget.">15-minute limit</button>
<button data-args="--max-turns 30" data-native-only data-explain="--max-turns 30 stops the loop after 30 agent turns. External harnesses run their own loop, so they refuse it.">30-turn limit</button>
<button data-args="--check &quot;python -m pytest -q&quot;" data-explain="--check runs your test command after the session; its result becomes the session's verification (passed or failed). Repeat the flag for more checks." data-note="Replace python -m pytest -q with your own test command.">Verify with my tests</button>
<button data-id="bg" data-conflicts="resume trajectory" data-args="--bg" data-explain="--bg queues the run and returns at once with the session ID; follow it with garuda sessions and stop it with garuda sessions cancel." data-note="A background run has nobody to approve risky actions, so they are denied.">Run in the background</button>
<button data-args="--isolation worktree" data-explain="--isolation worktree edits a separate Git worktree on its own garuda/&lt;session&gt; branch, for Garuda and external harnesses alike; merge it later with garuda sessions merge. A worktree is a separate place to edit, not confinement." data-note="The worktree starts from your last commit; uncommitted changes are not carried over.">Own Git worktree</button>
<button data-args="--name my-task" data-explain="--name my-task names the session, so you can refer to it later as @my-task or with --resume my-task.">Name the session</button>
<button data-id="resume" data-conflicts="bg" data-args="--resume latest" data-native-only data-explain="--resume latest continues your most recent session as a new, linked session.">Continue last session</button>
<button data-args="--json" data-explain="--json prints JSONL events instead of the human-readable result.">JSON output</button>
<button data-id="trajectory" data-conflicts="bg" data-args="--trajectory run.jsonl" data-explain="--trajectory run.jsonl also saves the run's events to run.jsonl (for an external harness, the trail Garuda recorded of it).">Save trajectory</button>
</div>
</div>

<div class="gb-step">
<p class="gb-label">5 · Your task</p>
<input class="gb-task" type="text" aria-label="Task text" spellcheck="false">
</div>

<p class="gb-label">Your command</p>

<div class="gb-output" markdown>

```bash
garuda run --mode readonly -t "Explain how this project is organized and where the entry points are"
```

</div>

<ul class="gb-explain"></ul>
<p class="gb-note"></p>

</div>

!!! tip "Before you run it"
    - Run from the project directory, or add `--workspace /path/to/project`.
    - Native runs need a model credential. See [Install and first run](getting-started.md#3-connect-a-model).
    - Check the selected model printed at startup. Model calls can cost money.
    - For untrusted code, choose **Docker, no network**. See
      [Workspaces and sandboxes](../harness/workspaces.md).

## What the builder does not cover

The builder only produces `garuda run` commands. For everything else:

| You want to… | Go to |
|---|---|
| Talk to the agent and approve risky actions yourself | [`garuda chat`](../use-cases/change-code.md#chat-and-approve-risky-actions-yourself) |
| Run as a role, or a plan → build → review flow | [Level 5 · Build a team of roles](../use-cases/teams.md) |
| Merge a worktree session after checks pass | [`garuda sessions merge`](../use-cases/parallel.md#check-and-merge-a-worktree-session) |
| Browse runs, answer approvals or start a flow in a browser | [Web dashboard](web-dashboard.md) |
| Install and log in to Claude Code, Codex or OpenCode | [Vendor setup](external-harnesses.md#vendor-setup) |
| Hand a session to Claude Code, Codex, … | [Hand off a session](../use-cases/advanced.md#hand-off-a-garuda-session-to-an-external-harness) |
| Script Garuda from Python or HTTP | [Level 6 · Automate](../use-cases/automate.md) |
| See every flag | [CLI reference](../reference/cli.md) or `garuda run --help` |

## Next steps

<div class="grid cards" markdown>

-   :material-cog-outline: **How Garuda works**

    ---

    What runtimes, profiles, modes and workspace kinds mean.

    [:octicons-arrow-right-24: Read the overview](how-garuda-works.md)

-   :material-rocket-launch: **Your first flow**

    ---

    Go from one command to a team of roles.

    [:octicons-arrow-right-24: Start](../workflows/first-flow.md)

-   :material-school: **Tutorials**

    ---

    Short recipes ordered from easy to hard.

    [:octicons-arrow-right-24: Browse](../use-cases/index.md)

</div>
