# Session recordings

Short, real turns of Claude Code and Codex, saved once and replayed in every test run, so a change in Garuda that breaks a real harness fails a test first.

The test is `tests/test_acp_session_replay.py`. It needs no harness, login,
network or model, and takes about two seconds.

```bash
pytest tests/test_acp_session_replay.py -q
```

## How it works

1. **Record.** `scripts/record_acp_session.py` runs one small turn through
   Garuda's real adapter code and saves every message in both directions.
2. **Replay.** `garuda/acp/replay_agent.py` plays the harness's side of the
   recording. If Garuda sends something else than it did then, the replay stops
   and says what differs.
3. **Compare.** What Garuda made of the turn (events, reply, approvals, usage and
   how it stopped) is compared with a stored result.

The files are in `tests/fixtures/acp_sessions/<harness>-<adapter version>/`:
`<scenario>.jsonl` is the recording and `<scenario>.expected.json` the stored result.

## What is recorded

| Scenario | Claude Code (adapter 0.110.1) | Codex (adapter 2.9.0) |
|---|---|---|
| `plain-reply` | Yes | No |
| `edit-allowed`: a file edit that Garuda allows | Yes | Yes |
| `command-allowed`: a shell command that Garuda allows | No | Yes |
| `command-rejected`: a shell command that Garuda denies | Yes | No |
| `tool-fails`: a command that fails | Yes | No |
| `cancelled`: Garuda cancels in the middle of a reply | Yes | Yes |
| `artifact-reply`: a reply with an artifact block | Yes | No |

`command-rejected` was tried twice with Codex. Both times Codex ran the command in
its own sandbox, where it failed, and never asked, so there was nothing to reject.
A real usage limit can't be produced on demand, so those tests stay with the fake
agent.

## Record a new adapter version

Do this when Garuda starts to support a new adapter version.

!!! warning "This uses your own login"
    Each `record` sends one real prompt and uses a little of your plan. It is never
    run in CI.

1. Install the adapter version and log in to the harness as usual.
2. Record each scenario. Use a cheap model, and a mode in which the harness asks
   before it edits:

    ```bash
    python scripts/record_acp_session.py record --harness claude --scenario edit-allowed \
        --option model=haiku --option mode=default -- claude-agent-acp

    python scripts/record_acp_session.py record --harness codex --scenario edit-allowed \
        --option model=gpt-6-luna --option reasoning_effort=low --option mode=read-only -- codex-acp
    ```

    The turn runs in a new, throwaway git repository. If the model did not do what the
    scenario is for (for example, it never asked), nothing is written: run it again.

3. **Read the whole recording yourself**, every line. The script redacts paths,
   e-mail addresses, token-shaped text, ids, your account and its limits, your own
   commands and skills, and the models you did not use. It refuses to write a file that
   still holds a secret pattern, a home path, your user name or your computer's name,
   and prints where. A pattern can't know everything that is private, so this step is
   not optional. When you find something, add a rule to the script and record again.
4. Run the test and commit both files. Keep the older version's folder for as long as
   Garuda supports that version.

For a harness whose modes Garuda does not know, add `--permission yolo`. It only
turns off the check of the harness's own mode; each question still gets the
scenario's answer.

## When a replay fails

- **You changed Garuda on purpose.** Rewrite the stored results and read the diff in
  your pull request. This runs no harness:

    ```bash
    python scripts/record_acp_session.py update                              # all of them
    python scripts/record_acp_session.py update claude-0.110.1/edit-allowed  # one
    ```

- **Garuda now sends something different** ("Garuda sent something different at
  frame ..."). `update` can't fix that, because the harness never saw the new message.
  Record again, or accept the difference.
- **You did not expect it.** Then it is most likely a real bug.

To accept a difference, add it to `tests/fixtures/acp_sessions/allowed-differences.json`:

```json
[{"recording": "claude-0.110.1/*",
  "where": "sent.initialize.params.clientInfo.version",
  "reason": "Garuda now sends its real version; the adapter does not read it."}]
```

`where` starts with `sent.` and the method for a message to the harness, or with
`result.` for the stored result; `*` matches anything. An entry that matches nothing
in a recording it names fails the test, so the list can't go stale.

## Limits

A recording proves that Garuda still handles what that adapter version sent. It does
not notice a new adapter version: someone has to record it. Times are not kept, only
the order. What a harness sends after a cancel is in the recording, but Garuda stops
the harness at that point and never reads it.
