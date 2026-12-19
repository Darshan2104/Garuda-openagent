# Read-only steps: a resume never accepts a stray change

**Status: implemented, 2026-12-18.** Design record for
[#1217](https://github.com/Darshan2104/Garuda-openagent/issues/1217).

## Problem

A read-only (`no-edits`) step asks to edit, is refused, and writes the file
anyway. Garuda compares the workspace before and after the step
(`NoEditsGuard`), stops the flow with `flow.no_edits_changed` and withholds the
step's output. Nothing is reverted: the changes are left for the user to
inspect. But `garuda flow resume` ran the step again with a fresh guard whose
baseline already held the stray file, so the rerun was recorded `done` and the
next steps built on a workspace the read-only step had changed.

## Options weighed

**(a) The resume refuses while the stray change is still there, naming the
paths.** The stopped attempt's receipt records, per changed path, what it was
before (absent, or its type and mode) and a digest of what the step left. A
resume reads the current workspace before any step runs: a path the step added
must be gone, a path it removed must be back, a path it changed must no longer
be in the state the step left. While any is still there the resume stops again
with `flow.no_edits_changed`, launches nothing and names the paths; once the
user has removed or restored them the resume runs the step as before.

**(b) The rerun takes its no-edits baseline from the stopped attempt.** The
rerun's guard compares against the first attempt's manifest, so it still sees
the stray change and stops again.

**Choice: (a).**

- (b) can only fail *after* running the step again: every resume spends a
  model run before saying what is wrong, and it keeps failing until the
  workspace matches the old manifest exactly.
- The manifest records inode and change times. A user who deletes a stray file
  in a subdirectory, or restores a changed file with `git checkout`, changes
  those facts for good, so under (b) a cleaned workspace would never match the
  old baseline again and the flow could never resume. (a) asks only that the
  step's own change is gone, which a user can always achieve.
- (b) needs the whole manifest (up to 200,000 entries) persisted per attempt;
  (a) keeps a short per-path record in the receipt the attempt already writes.
- (a) matches the documented promise: the changes are left for the user to
  inspect, and the user decides what happens to them. Garuda never deletes or
  reverts the user's files.

## Rules

- The check runs on every resume kind (unchecked CLI, dashboard-owned,
  checked, crash continuation), before the first step of the resume, for each
  step whose latest attempt stopped with `flow.no_edits_changed` and which has
  no later `done` attempt. Checked flows and dashboard flows without checks do
  not resume from `flow.no_edits_changed` today; the check is defence in depth
  there, and their stop message says to start a new flow.
- A directory that existed before the step and still exists with its mode is
  never a stray change by itself: deleting the stray file inside it changes its
  timestamps, and its contents are tracked by their own entries.
- A workspace that cannot be listed completely on resume refuses (never read
  as clean).
- A receipt written before this change has no per-path record: its resume
  behaves as before.
- Automatic retries never follow `flow.no_edits_changed` (it is not in
  `RETRYABLE_STOPS`, and #1210's read-only retry uses the same set), so a retry
  cannot accept a stray change; a test pins that.

## Messages

The first stop names the changed paths (added, removed, changed; the first 20
and a count), says Garuda reverted nothing, and gives the next step: remove or
restore the paths (`git status` in the workspace, named in full for a worktree
flow), then `garuda flow resume FLOW_ID`; a checked or dashboard flow says to
start a new flow. A refused resume names the paths still there and the same
next step.
