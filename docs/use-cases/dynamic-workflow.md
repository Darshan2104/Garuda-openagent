# Build a dynamic workflow

Write a small team, give it one task, and let a lead agent decide who does what.

<span class="gd-pill gd-pill--brand">No API key</span> <span class="gd-pill">About 15 minutes</span> <span class="gd-pill">macOS or Linux</span>

<p class="gd-facts" markdown>**Before you start:** [install Garuda](../guides/getting-started.md)
and log in to Claude Code or Codex
([how](../workflows/subscriptions.md#connect-a-harness)) · Git and `python3` ·
the agents' own time comes on top of the 15 minutes</p>

In a normal flow you write every step. In a **dynamic workflow** you write only
the team. A **lead** agent splits your task, hands the parts to the agents you
listed, reads what they return, and decides what comes next. In `garuda.yaml`
this is one step with the key `orchestrate`.

```mermaid
flowchart TD
  task(["your task"]) --> lead["lead<br/>splits the task"]
  lead -- "tasks" --> agents["coder, tester, writer<br/>each in its own copy"]
  agents -- "notes and changes" --> lead
  lead -- "summary" --> apply["Garuda applies the<br/>accepted changes once"]
  apply --> done(["changed files in<br/>your checkout"])
```

!!! warning "A team costs more than one agent"
    Expect about 3 to 10 times the cost of a single agent
    ([Cost](../workflows/orchestrate.md#cost)). The task on this page is small on
    purpose, so that you can see every part. For real work of this size, use one
    `garuda run`.

## Build and run the team

Steps 1 to 4 call no model. Steps 5 and 7 use your subscription.

<div class="gd-steps" markdown>

1.  **Make a practice project**

    A tiny Python project with one function, one test and a README:

    ```bash
    mkdir ~/team-practice
    cd ~/team-practice
    git init

    cat > distance.py <<'EOF'
    """Convert between units of distance."""


    def km_to_miles(km):
        return km * 0.621371
    EOF

    cat > test_distance.py <<'EOF'
    import unittest

    from distance import km_to_miles


    class DistanceTest(unittest.TestCase):
        def test_km_to_miles(self):
            self.assertAlmostEqual(km_to_miles(10), 6.21371)
    EOF

    printf '# Units\n\nSmall functions that convert units.\n' > README.md
    printf '__pycache__/\n' > .gitignore

    git add .
    git commit -m "Start the practice project"
    python3 -m unittest
    ```

    The last command should end with `OK`. The team works on copies of this
    Git repository, so Git is required.

2.  **Turn the setting on**

    Dynamic workflows are off by default. Add this to your **user** settings
    file. If the file already has a `flows:` key, add only the second line under
    it.

    ```yaml title="~/.agent/settings.yaml"
    flows:
      orchestrate: true
    ```

    A project's own settings file cannot turn it on.

3.  **Create the roles**

    A **role** says which harness and model does a job, and what it may do. This
    team needs two: a lead and a worker. Save them in `~/.agent/garuda.yaml`. If
    you already have that file, add the two roles under its `roles:` key.

    === "Claude Code"

        ```yaml title="~/.agent/garuda.yaml"
        version: 1
        roles:
          team-lead:                   # splits the task and writes the summary
            harness: claude
            model_id: sonnet
            permissions: smart
            approvals:
              allow: ["python3 -m unittest*"]
          team-worker:                 # does the tasks
            harness: claude
            model_id: sonnet
            permissions: auto          # nobody answers requests during the step
            approvals:
              allow: ["python3 -m unittest*"]
        ```

    === "Codex"

        ```yaml title="~/.agent/garuda.yaml"
        version: 1
        roles:
          team-lead:                   # splits the task and writes the summary
            harness: codex
            model_id: gpt-6.2-sol
            permissions: smart
            approvals:
              allow: ["python3 -m unittest*"]
          team-worker:                 # does the tasks
            harness: codex
            model_id: gpt-6.2-sol
            permissions: auto          # nobody answers requests during the step
            approvals:
              allow: ["python3 -m unittest*"]
        ```

    `approvals.allow` matters here. Nobody can answer a question while the team
    works, so a command that needs approval and is not on the list is denied.

4.  **Write the team and check it**

    Add this flow to the end of the same file. If the file already has a `flows:`
    key, add `practice-team` under it. Three agents share the one worker role;
    each has its own instructions.

    ```yaml title="~/.agent/garuda.yaml (add this)"
    flows:
      practice-team:
        description: A lead splits a small task between code, tests and docs.
        limits: {silence_min: 30}  # stop a session that is silent for 30 minutes
        steps:
          - id: solve
            orchestrate:
              lead: team-lead
              agents:
                coder:
                  role: team-worker
                  prompt: "Writes and changes code. Touch only the files you are given."
                tester:
                  role: team-worker
                  prompt: "Writes tests and runs them. Report failures with the output."
                writer:
                  role: team-worker
                  prompt: "Updates README.md to match the change."
              max_rounds: 2        # at most two rounds of tasks
              max_parallel: 2      # at most two tasks at once
    ```

    Now check the file. `--probe` also starts the harness, without a prompt, and
    asks which models it offers.

    ```bash
    garuda config check --probe
    garuda flow list
    ```

    ```text title="What you should see (Claude Code; other roles and flows left out)"
    [ok] team-lead: claude sonnet — claude 0.110.1 offers mode=acceptEdits, model=sonnet
    [ok] team-worker: claude sonnet — claude 0.110.1 offers mode=auto, model=sonnet
    [advice] flow practice-team, step solve: this step may edit and nothing after it reviews or checks the result (…) (advice.edit_unchecked)
    practice-team            user      1 step(s)  roles: team-lead, team-worker; needs flows.orchestrate: true in settings.yaml (on)
    ```

    Advice never blocks a run. This one is right: nothing reviews the result yet.
    You fix that in step 7.

    `config.orchestrate_disabled` instead means the setting from step 2 is not on.

5.  **Run it**

    ```bash
    cd ~/team-practice
    garuda flow run practice-team -t "Add temperature.py with c_to_f and f_to_c, tests for both in test_temperature.py, and a Temperature section in README.md"
    ```

    Leave the project alone while the team works. If a file in it changes, Garuda
    applies none of the team's work.

    ```text title="Example output"
    [garuda] flow baa86167-… started (watch: garuda flow show baa86167-…)
    [garuda] solve (attempt 1): done
    [garuda] solve (attempt 1) summary:
      Added c_to_f and f_to_c in temperature.py, with tests in test_temperature.py
      and a Temperature section in README.md. All tests pass.
    [garuda] verification: unavailable
    {"flow_session": "baa86167-…", "state": "completed"}
    ```

    The indented text is the lead's own summary. `verification: unavailable` means
    that Garuda ran no check of its own.

6.  **Read the result**

    See who did what:

    ```bash
    garuda flow show latest
    ```

    ```text title="Example output (last lines left out)"
    flow practice-team: completed
      solve (attempt 1): done; outputs: summary; claude/sonnet; 15.7s
        round  task       agent   runs on        status  files changed
        1      r1-code    coder   claude/sonnet  done    1: temperature.py
        1      r1-readme  writer  claude/sonnet  done    1: README.md
        2      r2-tests   tester  claude/sonnet  done    1: test_temperature.py
        lead: summary on turn 3
        sessions: 6
        combined: 3 file(s) applied to the workspace
    ```

    Read it from the top. In round 1 the coder and the writer worked at the same
    time. In round 2 the lead gave the tester a task that needed the new code. On
    its third turn the lead wrote the summary, and Garuda wrote all three files
    into your project at once.

    Then check the work yourself, and commit it:

    ```bash
    git status
    git diff
    python3 -m unittest
    git add .
    git commit -m "Add temperature conversions"
    ```

    To see the same run in the browser, start the dashboard, open **Sessions** and
    choose the newest row:

    ```bash
    garuda web --read-only
    ```

    The **Orchestrated tasks** card shows the lead's plan and summary, and every
    task by round. Open **Notes** to read what an agent reported, or **Agent's
    session** for that agent's full record. During a run the card updates by
    itself. Press Ctrl-C in the terminal to stop the dashboard.

7.  **Change one thing: add a reviewer**

    Let another model check the team's work. The reviewer must not run on the same
    harness and model as the lead or any agent.

    Add one role under `roles:`:

    === "Claude Code"

        ```yaml title="~/.agent/garuda.yaml (add under roles)"
          team-reviewer:
            harness: claude
            model_id: opus             # not the model the lead and the workers use
            permissions: smart
            harness_mode: default      # asks before every change, so it cannot edit in a flow
        ```

    === "Codex"

        ```yaml title="~/.agent/garuda.yaml (add under roles)"
          team-reviewer:
            harness: codex
            model_id: gpt-5.6-sol      # not the model the lead and the workers use
            permissions: smart
            harness_mode: read-only    # asks before every edit, so it cannot edit in a flow
        ```

    Then add the last two lines below to the flow: `review` on the team's step,
    and a last step for the reviewer.

    ```yaml title="~/.agent/garuda.yaml (the end of the flow)" hl_lines="3 4"
              max_rounds: 2        # at most two rounds of tasks
              max_parallel: 2      # at most two tasks at once
            review: {by: team-reviewer, max_rounds: 1}
          - {id: review, role: team-reviewer, inputs: [summary], outputs: [review]}
    ```

    Check the file and give the team a second task:

    ```bash
    garuda config check --probe
    garuda flow run practice-team -t "Add c_to_k and k_to_c for kelvin to temperature.py, with tests and a line in README.md"
    ```

    The output now also has these lines:

    ```text title="Example output (the new lines)"
    [garuda] review (attempt 1): done
    [garuda] review_approved after 1 round(s) (a review, not verification)
    ```

    The reviewer reads Garuda's own diff of the change. If it asks for changes,
    the whole team step runs once more with its findings, which can double the
    cost. `config check` still prints one `advice.edit_unchecked` line, now about
    the review step: it is kept from editing by its ask-first mode.

    On Linux you can let your tests decide too. Add
    `--check "python3 -m unittest"` to `garuda flow run`; the check runs after the
    approval. On macOS, run the tests yourself.

</div>

!!! note "Where the example output comes from"
    The output on this page comes from Garuda running this exact team with
    scripted stand-ins for the agents, so no model was used. With real agents the
    table looks the same, but the lead chooses the tasks, their names and the
    number of rounds, and a run takes much longer.

## What you built

| Line in the file | What it does |
|---|---|
| `lead: team-lead` | Names the role that splits the work and ends it with a summary |
| `agents:` | Lists who may get tasks. The prompt tells the lead and the agent what each one is for |
| `max_rounds: 2`, `max_parallel: 2` | Limits the team: at most 10 sessions for one pass of the step |
| `review: {by: team-reviewer, max_rounds: 1}` | Adds an independent review, and at most one more pass |

## Good to know

!!! warning "Watch the cost"
    The example run used 6 sessions. Each one starts with about 22,000 tokens of the
    harness's own context, before any work. To spend less, lower `max_rounds` and
    `max_parallel`, and give simple jobs to a role on a cheaper model.

!!! note "Copies are not a sandbox"
    Each agent works in its own copy of your project, but it runs on your machine
    as you. See [Limits to know about](../workflows/orchestrate.md#limits-to-know-about).

??? question "A task says `failed`. What now?"
    `garuda flow show latest` prints the reason under the table. A common one is a
    change outside the files the lead gave that task. The lead is told and can
    hand the work out again, so a failed task does not have to stop the run.

??? question "The flow stopped. Do I lose the work?"
    Often not. Fix the cause and run `garuda flow resume latest`: it keeps the
    rounds and tasks that finished, as long as your project and the team did not
    change. See
    [Resuming an orchestrate step](../workflows/recovery.md#resuming-an-orchestrate-step).

??? question "Can I skip writing the file?"
    Yes. The packaged [`orchestrate`](../workflows/starters.md#orchestrate) flow has
    the same shape: a lead, a coder, a tester, a writer and a reviewer.
    [Quick start](../workflows/orchestrate.md#quick-start) sets it up with
    `garuda init`.

??? question "How do I remove the practice team?"
    Delete the `practice-team` flow and the three `team-…` roles from
    `~/.agent/garuda.yaml`, and the folder `~/team-practice`. Before you turn the
    setting off again, remove every flow with an `orchestrate` step from the file:
    Garuda refuses the file otherwise (`config.orchestrate_disabled`).

## Next steps

<div class="grid cards" markdown>

-   :material-account-network: **Dynamic workflows, in full**

    ---

    Every key, how a run works, where it runs, limits, cost and error codes.

    [:octicons-arrow-right-24: Reference](../workflows/orchestrate.md)

-   :material-view-gallery: **Teams to copy**

    ---

    A feature team, a team on mixed harnesses, and a team that finds a bug and
    fixes it.

    [:octicons-arrow-right-24: Recipes](../workflows/examples.md#dynamic-teams)

-   :material-sign-direction: **Fixed steps or a dynamic team?**

    ---

    When a team is worth its cost, and when it is not.

    [:octicons-arrow-right-24: Decide](../overview/choose-your-path.md#fixed-steps-or-a-dynamic-team)

</div>
