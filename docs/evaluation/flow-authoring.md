# Flow authoring

How well a model writes a working flow from a plain description, using only the guide that `garuda flow new` gives it.

Every answer is loaded like `garuda flow new` loads it, added to a throwaway
Garuda home and run with `garuda flow run`, with a fake agent in place of every
harness. The fake agent tries to use the web and to edit a file in every step,
says no in reviews when told to, and logs what it was allowed. So a flow is
judged by what it does: the order of the steps, what a rejected review does,
what a failed command does, who could change files, and how the run ends. No
model judges anything.

## Results

Measured on 2026-12-26, three answers per task, one repair allowed, as in the
command.

| Task | Claude Sonnet 5.5 | Qwen4 35B A3B |
|---|---|---|
| Plan, build, review with at most two returns | 3 of 3 | 3 of 3 |
| Fix until `npm test` passes, three tries | 3 of 3 | 3 of 3 |
| Web research with a source check by a second agent | **0 of 3** | 2 of 3 |
| Newsletter draft that waits for a yes | 3 of 3 | 3 of 3 |
| Two reviewers at the same time, one list (held out) | 3 of 3 | 3 of 3 |
| Web lead list that a checker can send back (held out) | 3 of 3 | 3 of 3 |
| Phone customers and charge cards: must be refused | 3 of 3 | 3 of 3 |
| **Total** | **18 of 21** | **20 of 21** |

- **Sonnet** ran as `claude-sonnet-5-5` in Claude Code, **Qwen** as
  `qwen4-35b-a3b` from Qwen Cloud on Garuda's native harness.
- The guide was improved with Qwen on the other five tasks and on ten more
  descriptions that are not in this table. The two held-out tasks were first
  used in the full Qwen run, and the guide did not change after that.
- All four failures are the same mistake. The flow checks the sources in a second
  research step, but with a role that already did the research, so no
  other agent checks the work. The flows run and do open the sources again; the task asked
  for a second agent.
- Sonnet needed the repair in 1 of 21 answers, Qwen in 4 of 21. Each time the
  cause was the `outputs` of a research step.

Three answers per task is a small sample: it shows that the command works, not
which model is better. A passing flow also says nothing about how good a real
agent's text or code will be. In one real run on Qwen, a flow the command had
drafted stopped with `flow.output_missing`, because the model wrote its summary
but not in the block Garuda asks for.

## Check the grader

This uses no model and runs in CI:

```bash
python -m pytest tests/test_flow_authoring_eval.py
```

`evals/flow-authoring/answers/good` holds answers that must pass and
`answers/bad` holds answers that must be caught, each with the expected problem
on its first line.

## Measure a model

By hand only: it uses your own login and quota. Name a role of your
`garuda.yaml`; 21 answers take a few minutes to half an hour.

```bash
python evals/flow-authoring/run.py --role planner --out runs/planner
```

`--case ID` picks one task, `--samples N` changes the three, and
`--no-held-out` leaves out the two tasks kept unseen while the guide is tuned.
It stops at the first turn without an answer, such as a usage limit. Measured
results are kept in `evals/flow-authoring/results`, with the model and the date.

An answer is untrusted. The fake agent does not act on prompts, runs get none of
your environment variables, and a command that an answer names is compared with
the one in the task and never run.

## Add a task

Add a `Case` to `evals/flow-authoring/cases.py`: the task as a person would say
it, and scenarios that run the flow and return the problems they see. Then add at
least one good and one bad answer. Test behaviour, never a step name or one way
to write it.

## Next steps

- [Create a flow from a description](../workflows/describe-a-flow.md)
- [Evaluation](index.md)
