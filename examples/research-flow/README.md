# Research a question with parallel subagents

The packaged `research` flow answers a question from the web in one delegate
step. An Opus lead plans and writes one task per subagent; up to four Sonnet
researchers search and fetch public pages at the same time and return notes
with their sources; the lead reads the notes and either starts one more round
or writes the summary; then a Sonnet citer adds a citation from the notes after
each claim of the summary. This folder holds only the roles: the flow ships
with Garuda.

## Prerequisites

- Claude Code set up as in [single-agent-claude](../single-agent-claude/README.md),
  with web search and web fetch available on your plan.
- A small directory to run in. No session works in it, but a flow needs a
  workspace, and Garuda compares it before and after the research step. It
  does not have to be a Git repository.

## Set up

```bash
mkdir -p ~/.agent
cp -n examples/research-flow/garuda.yaml ~/.agent/garuda.yaml
garuda config check --probe
garuda flow list
garuda config show --flow research
mkdir -p ~/research && cd ~/research
```

`garuda flow list` shows `research` as packaged, with no undefined roles once
your file defines `lead`, `researcher` and `citer`.

## Run it

```bash
garuda flow run research -t "How do the EU AI Act's obligations for general-purpose AI models differ from the US approach as of 2026?"
garuda flow show latest
```

Run it from a terminal and without `--check`: a checked or dashboard-started
flow refuses a delegate step (`flow.delegate_verification_unavailable`) unless
`approvals.owned_delegate: true` is set in your user `garuda.yaml`.

## What each role may do

All three roles run inside the delegate step, on the host, each session in its
own empty scratch directory, in Claude's `default` mode whatever the role says,
and without the role's `approvals.allow`:

- `lead`: every request is denied. It plans, writes tasks and the summary.
- `researcher`: web searches and fetches of public `http`/`https` URLs are
  approved; everything else is denied.
- `citer`: every request is denied. It works only from the summary and the
  notes Garuda puts in its prompt.

All three must be `claude` roles with `permissions: smart`, or the flow stops
before anything runs (`flow.delegate_role_unsupported`). This is a guardrail,
not a sandbox; read [the guardrail](../../docs/workflows/research-flows.md#the-guardrail)
before you run it.

## Cost

With the packaged settings (`max_workers: 4`, `max_rounds: 2`) one run starts
up to 3 lead turns and the citation pass (each a fresh session, plus one repair
session when a reply cannot be used) and up to 8 researcher sessions, and each
session starts with Claude Code's own context. Expect it to cost many times a
single `garuda run`. To spend less, copy the flow with
`garuda config show --flow research` into your file and lower `max_workers`
or `max_rounds`.

## Expected result

`garuda flow show latest` prints, under the research step's attempt, one line
per round, the lead's final decision and the citation pass. These lines come
from Garuda's test suite, which drives this flow with a scripted launcher (no
model ran): two tasks in round 1, one in round 2, then the summary and its
citations:

```text
round 1: 2 workers, 2 done, 0 failed
round 2: 1 worker, 1 done, 0 failed
lead: summary on turn 3
citations: done
```

A failed worker is named with Garuda's reason, for example
`round 1: 2 workers, 1 done, 1 failed (r1-us: ran past its deadline)`. The
step's `summary` artifact is the cited summary; the lead's uncited one is kept
in the attempt's record.

## Verified

`garuda config check`, `garuda flow list` and `garuda config show --flow
research` were run on this file. `tests/test_examples.py` runs the packaged
flow with these roles through Garuda's flow engine with a scripted launcher in
place of Claude, in a directory that is not a Git repository. No real research
run was made.
