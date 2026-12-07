# Coder and reviewer loop

The smallest reviewed flow: a coder (Sonnet) builds, an independent reviewer
(Opus) reviews, and requested changes go back to the coder. `max_rounds: 2`
allows up to three build rounds in all. The loop ends when the reviewer
approves or the rounds run out.

```text
build (coder · sonnet) ──▶ review (reviewer · opus) ──▶ approved
        ▲                           │
        └──── changes requested ────┘   (at most max_rounds times)
```

## Prerequisites

Claude Code set up as in [single-agent-claude](../single-agent-claude/README.md).

## Set up

```bash
mkdir -p ~/.agent
cp -n examples/review-loop/garuda.yaml ~/.agent/garuda.yaml
garuda config check --probe
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
```

## Run

```bash
garuda flow run reviewed-build -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
garuda flow show latest
```

## Expected output

A first-round approval:

```text
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: unavailable
{"flow_session": "<uuid>", "state": "completed"}
```

When the reviewer requests changes, the coder runs again with the findings
and the reviewer looks again:

```text
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] build (attempt 2): done
[garuda] review (attempt 2): done
[garuda] review_approved after 2 round(s) (a review, not verification)
```

If the last round still requests changes, the flow stops with
`flow.review_changes_requested` and exit status `3`.

## The rules a review loop follows

- `review` is written on the step being reviewed; `by` names the role of the
  flow's **last** step, which must output `review`.
- `max_rounds` is 0 to 10 (default 1): how many extra rounds the coder gets.
- The reviewer must not run as the same harness and model as the coder, one
  of its fallbacks, or a role it may consult (`flow.review_not_independent`).
  `review: {independent: false}` turns that check off.
- An approved review is not verification. Add `--check "python -m pytest -q"`
  (Linux) to have your tests decide.

More in [Reviews](../../docs/workflows/defining-flows.md#review-loops).

## Verified

Config validated with `garuda config check`; the flow ran end to end on the
fake harness, and `tests/test_examples.py` repeats that run.
