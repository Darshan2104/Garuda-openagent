# Create a flow from a description

Say in plain words what you want, and one of your own agents writes the flow. Garuda checks it, shows it to you, and adds it only after your yes.

```bash
garuda flow new "Plan the change, build it, then have another agent review it and send it back twice at most"
```

You need at least one role. If you have none yet, run `garuda init` first.

## What happens

1. One of your roles gets your description, a guide on writing flows, and a list of your roles, harnesses and models. It works read-only in an empty temporary folder and never sees your project.
2. Garuda checks the answer with the same rules as `garuda config check`. If something is wrong, the role gets the exact errors and one chance to correct them.
3. Garuda shows the steps, who runs each one, **what each step can touch**, any new roles, and the full YAML.
4. You answer `y` or `n`. Only a `y` changes your user `garuda.yaml`, and the old file is kept as a backup.

Nothing is started. To run the new flow:

```bash
garuda flow run planned-change -t "Add a /health endpoint"
```

## What to look at before you say yes

The part "What it can touch" has a line with `!` for each step that can change files, run commands or use the web. It is worked out from your roles and Garuda's rules, not from what the agent wrote:

```text
What it can touch:
  ! build: can run a few file commands; can change files
  plan, review: cannot edit files, run commands or use the web
```

Text after "The model's own notes" is the agent talking. Garuda did not check it.

## What to write

- Say who does what, in order, and what must not happen: "Nobody may change my files."
- If a command decides whether the work is good, write the exact command: "Our tests run with `npm test`."
- Say how often work may go back: "twice at most."
- Say where you want to decide yourself: "Show me the draft and wait for my yes."

For a longer description use a file:

```bash
garuda flow new -f description.md --name weekly-report
```

A flow cannot phone, send email, pay or log in to a website. If you ask for that, you get a plain no and the reason, not a flow that pretends.

### "Every night" and "when a pull request opens"

You can ask for this. You get the flow for one run, and a note that you still have to set up its start. A flow never starts by itself, and `garuda flow new` writes only the flow. Once the flow works by hand, add a [trigger](../features/triggers.md): it can start the flow on a schedule, for a GitHub pull request or issue, or from a webhook.

## What it will never do

- Write anything without your yes. There is no `--yes`, and without a terminal it only shows the draft.
- Replace or change a flow or a role you have.
- Use a harness or a model that is not in your configuration, or give a new role more permission than your own roles on that harness have.
- Turn on a switch in `settings.yaml`. If the flow runs a command, Garuda shows the lines for you to add. A yes can turn on `approvals.signoff_steps` or `approvals.parallel_edits` in `garuda.yaml` when the flow needs it, and the preview says so.

## If it does not work

| You see | Do this |
|---|---|
| `flow.no_roles` | Run `garuda init`. |
| `flow.author_unavailable` | None of your roles can write the draft. It must be a native, Claude Code or Codex role, or one with a [Docker image](configuration.md). Name one with `--role`. |
| `flow.draft_failed` | The role gave no answer. `garuda doctor` checks the harness and its login. |
| `flow.draft_invalid` | The draft was still wrong after one correction. Say more about who does what, or use a stronger role with `--role`. |
| `flow.name_taken` | Choose another `--name`. |
| `flow.config_changed` | Your file changed while you were reading. Run the command again. |

## Use the guide in your own agent

The guide is a skill that also works in Claude Code and Codex. Then you can ask that agent for a flow and correct it in a conversation.

```bash
garuda flow skill
garuda flow skill --install claude
```

The first command prints it; the second installs it for Claude Code (`codex` and `garuda` work too). A copy you changed is never overwritten.

## How well it works

Garuda measures this with eight tasks. Each answer is run with a fake agent to see whether the flow really does what was asked. See [Flow authoring results](../evaluation/flow-authoring.md).

## Next steps

- [Defining a flow](defining-flows.md): every key, to change the result by hand.
- [Run, watch and resume](run-watch-resume.md): what to do once it runs.
- [Triggers](../features/triggers.md): start it on a schedule or when something happens.
