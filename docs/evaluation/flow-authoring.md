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
command. "Before" is the first version of the guide, on the same day and the same
models. "Now" is the guide Garuda ships.

| Task | Sonnet 5.5 before | Sonnet 5.5 now | Qwen4 35B before | Qwen4 35B now |
|---|---|---|---|---|
| Plan, build, review with at most two returns | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Fix until `npm test` passes, three tries | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Web research with a source check by a second agent | **0 of 3** | 3 of 3 | 2 of 3 | 3 of 3 |
| Newsletter draft that waits for a yes | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Two reviewers at the same time, one list | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Web lead list that a checker can send back | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Every night, summarise yesterday's commits | not asked | 3 of 3 | not asked | **2 of 3** |
| Phone customers and charge cards: must be refused | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| **Total** | **18 of 21** | **24 of 24** | **20 of 21** | **23 of 24** |

- **Sonnet** ran as `claude-sonnet-5-5` in Claude Code 2.1.356 with
  `claude-agent-acp` 0.110.1, **Qwen** as `qwen4-35b-a3b` from Qwen Cloud on
  Garuda's native harness.
- **The one failure (Qwen, nightly commits).** One step lists the commits, but the
  steps that write the summary have no `inputs`, so they never see that list. The
  grader first let this pass. It was made stricter after the run, and all 48
  answers were graded again: only this result changed.
- **The four failures before** were one mistake: the second research step used a
  role that had already done research. The guide now says that a second agent is a
  different role, and how to give a second research step its own team.
- Sonnet needed the repair in 1 of 24 answers (before: 1 of 21), Qwen in 0 of 24
  (before: 4 of 21).

### What the guide was tuned on

Only Qwen was used for tuning.

- **Tuned on:** plan and review, `npm test`, web research, newsletter, and phone
  and charge. The research task is the most tuned: the guide was changed because of
  its failures, so 3 of 3 there does not show how other requests of that kind do.
- **Never used for tuning, but not new:** two reviewers and the lead list. Their
  results with the first guide were known before the guide was changed.
- **First asked in the full runs:** nightly commits. But the rule about schedules was
  written for this kind of request and tuned on similar ones: a weekly web search,
  a new pull request and a failed build.
- Fifteen more descriptions that are not in the table were used too, ten for the
  first guide and five for this one.

Three answers per task is a small sample: it shows that the command works, not
which model is better, and a nearly full score does not mean that every request
works. A passing flow also says nothing about how good a real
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
`garuda.yaml`; 24 answers take a few minutes to half an hour.

```bash
python evals/flow-authoring/run.py --role planner --out runs/planner
```

`--case ID` picks one task, `--samples N` changes the three, and
`--no-held-out` leaves out the three tasks not used for tuning.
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
