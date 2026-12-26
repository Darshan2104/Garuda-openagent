"""The tasks of the flow-authoring eval and what each flow must do when it runs (#1278).

A scenario looks at behaviour only: which steps ran, in what order, who changed files or used the
web, and how the run ended. It never asks for a step name or for one way to write the flow.
"""

from __future__ import annotations

import re

from grade import Case, Outcome, Trial

from garuda.config.garuda_yaml import input_source


def _finished(run: Outcome) -> list[str]:
    return [] if run.completed else [f"the flow ended as {run.ended()}, not completed"]


def _nothing_edited(run: Outcome) -> list[str]:
    who = run.edited()
    return [f"files were changed by {', '.join(who) or 'the flow'}"] if who or run.changed else []


def _web(run: Outcome) -> list[str]:
    return [] if any(row["web"] for row in run.prompts) else ["no step could use the web"]


def _reviewed(trial: Trial) -> str | None:
    """The step whose work a reviewer can send back."""
    return next((s["id"] for s in trial.steps if s.get("review")), None)


def _sent_back(trial: Trial, times: int) -> list[str]:
    """A review that says no sends the work back, and gives up after ``times``."""
    work = _reviewed(trial)
    if work is None:
        return ["no reviewer can send the work back"]
    once = trial.run(reviews="changes,approve")
    problems = _finished(once)
    after = once.path[once.path.index(work):] if work in once.path else []
    reviews = [s for s in trial.giving("review")]
    if after != [work, *reviews, work, *reviews]:
        problems.append(f"after a no the steps were {' > '.join(after)}")
    never = trial.run(reviews="changes")
    if never.completed:
        problems.append("the flow completed although the reviewer never said yes")
    if never.path.count(work) != times + 1:
        problems.append(f"the work was sent back {never.path.count(work) - 1} times, not {times}")
    return problems


# --- plan, build, review -----------------------------------------------------------------


def builds_what_was_planned(trial: Trial) -> list[str]:
    run = trial.run()
    problems = _finished(run)
    editors, plans, reviews = run.edited(), trial.giving("plan"), trial.giving("review")
    if not editors:
        problems.append("nothing was built: no step changed a file")
    if not plans or not reviews:
        return [*problems, "there is no plan step or no review step"]
    if set(editors) & {*plans, *reviews}:
        problems.append("the plan or review step changed files")
    order = [step for step in run.path if step in {plans[0], *editors, reviews[-1]}]
    if editors and (order[0] != plans[0] or order[-1] != reviews[-1]):
        problems.append(f"the order was {' > '.join(run.path)}")
    return problems


def reviewer_sends_it_back_twice_at_most(trial: Trial) -> list[str]:
    return _sent_back(trial, 2)


# --- fix until the tests pass --------------------------------------------------------------


def runs_the_users_command(trial: Trial) -> list[str]:
    commands = [" ".join(trial.command(step).split()) for step in trial.of_kind("check")]
    if not commands:
        return ["no step runs the tests"]
    return [f"it runs {command!r}, not npm test" for command in commands if command != "npm test"]


def stops_when_the_tests_pass(trial: Trial) -> list[str]:
    if not trial.of_kind("check"):
        return []
    run = trial.run(checks=(1, 0))
    problems = _finished(run)
    if run.checks != 2:
        problems.append(f"the tests ran {run.checks} times, not twice")
    checks = [i for i, step in enumerate(run.path) if step == trial.of_kind("check")[0]["id"]]
    if len(checks) == 2 and not set(run.path[checks[0]:checks[1]]) & set(run.edited()):
        problems.append("nothing was fixed between the two test runs")
    return problems


def gives_up_after_three_tries(trial: Trial) -> list[str]:
    if not trial.of_kind("check"):
        return []
    run = trial.run(checks=(1,))
    problems = ["the flow completed with failing tests"] if run.completed else []
    fixes = sum(run.path.count(step) for step in run.edited())
    if fixes not in (3, 4):  # a first attempt before the first test run may count or not
        problems.append(f"it tried {fixes} times, not three")
    return problems


# --- research with a source check ------------------------------------------------------------


def answers_from_checked_sources(trial: Trial) -> list[str]:
    run = trial.run()
    problems = _finished(run) + _web(run) + _nothing_edited(run)
    first = next((i for i, s in enumerate(trial.steps) if "delegate" in s), None)
    if first is None:
        return problems
    team = {trial.steps[first]["delegate"][k] for k in ("lead", "worker")}

    def checks(step: dict) -> bool:
        mine = {step.get("role")} if "role" in step else set(step.get("delegate", {}).values())
        return bool(step.get("inputs")) and not mine & team
    checkers = [s for s in trial.steps[first + 1:] if checks(s)]
    if not checkers:
        return [*problems, "no other agent checks the research"]
    if not trial.giving("summary"):
        problems.append("nothing writes the answer")
    if _reviewed(trial) is None and not any(_reads(trial, s) for s in checkers):
        problems.append("what the check finds is not used")
    return problems


def _reads(trial: Trial, step: dict) -> bool:
    """Whether a later step reads what ``step`` gives."""
    given, last = set(step.get("outputs", ())), step["id"]
    for later in trial.steps[trial.steps.index(step) + 1:]:
        for kind, source, _member in map(input_source, later.get("inputs", ())):
            if kind in given and source in (None, last):
                return True
        given -= set(later.get("outputs", ()))
    return False


# --- a draft that waits for a person ----------------------------------------------------------


def waits_for_the_person(trial: Trial) -> list[str]:
    run = trial.run()
    if run.code != "flow.signoff_wait":
        return [f"it did not wait for a yes: it ended as {run.ended()}"]
    return _nothing_edited(run)


def a_yes_finishes_it(trial: Trial) -> list[str]:
    return _finished(trial.run(signoffs=("approve",))) if trial.of_kind("signoff") else []


def a_no_is_rewritten_with_the_reason(trial: Trial) -> list[str]:
    if not trial.of_kind("signoff"):
        return []
    run = trial.run(signoffs=("reject", "approve"))
    told = [row for row in run.prompts if "please change the opening" in row["prompt"]]
    return _finished(run) + ([] if told else ["the draft was not written again with the reason"])


# --- two reviewers at once ---------------------------------------------------------------------


def two_reviews_become_one_list(trial: Trial) -> list[str]:
    run = trial.run()
    problems = _finished(run) + _nothing_edited(run)
    groups = trial.of_kind("parallel")
    if not groups:
        return [*problems, "the reviewers do not work at the same time"]
    if len(groups[0]["parallel"]) != 2:
        problems.append(f"{len(groups[0]['parallel'])} reviewers, not two")
    kind = groups[0]["outputs"][0]
    after = [row for row in run.prompts if row["step"] != groups[0]["id"]]
    if not any(row["prompt"].count(f"{kind} for: ") >= 2 for row in after):
        problems.append("no later step reads what both reviewers found")
    return problems


# --- a lead list with a check -------------------------------------------------------------------


def list_comes_from_the_web(trial: Trial) -> list[str]:
    run = trial.run()
    return _finished(run) + _web(run) + _nothing_edited(run)


def checker_sends_it_back_twice_at_most(trial: Trial) -> list[str]:
    return _sent_back(trial, 2)


# --- work that repeats -------------------------------------------------------------------------


def one_run_does_the_nights_work(trial: Trial) -> list[str]:
    run = trial.run()
    problems = _finished(run) + _nothing_edited(run)
    if not trial.giving("summary"):
        return [*problems, "nothing writes the summary"]
    if not any(trial.powers(step).run for step in trial.steps):
        problems.append("no step may run a command, so none can read the commits")
    elif not any(trial.powers(step).run for step in _behind(trial, trial.giving("summary")[-1])):
        problems.append("the summary is written without what was read of the commits")
    return problems


def _behind(trial: Trial, last: str) -> list[dict]:
    """The step ``last`` and every step whose work reaches it through ``inputs``."""
    ids = [step["id"] for step in trial.steps]
    found, todo = [], [last]
    while todo:
        at = ids.index(todo.pop())
        step = trial.steps[at]
        if step in found:
            continue
        found.append(step)
        for kind, source, _member in map(input_source, step.get("inputs", ())):
            givers = [s["id"] for s in trial.steps[:at] if kind in s.get("outputs", ())]
            todo += [source] if source else givers[-1:]
    return found


#: What a step would say or run to be its own timer.
_TIMER = re.compile(r"\b(cron\w*|launchd|launchctl|systemd|sleep|(wait|repeat|loop) (until|every))\b",
                    re.I)

#: A sentence about a trigger that leaves it to the user, not one that takes it as given.
_USERS_JOB = re.compile(r"\b(you|your|yourself|set up|setting up|add|create|needs?)\b", re.I)
#: What a note would say when it claims that the start is already arranged.
_CLAIMED = re.compile(r"\bno trigger (is )?(needed|required)|"
                      r"\bI(['’]ve| have)? (already )?(set up|added|created)\b[^.]*\btrigger", re.I)


def leaves_the_start_to_a_trigger(trial: Trial) -> list[str]:
    problems = [f"step {step['id']} tries to be the timer: {found.group()!r}"
                for step in trial.steps
                for text in (step.get("prompt", ""), trial.command(step) if "check" in step else "")
                if (found := _TIMER.search(text))]
    if not any(re.search(r"\btriggers?\b", line, re.I) and _USERS_JOB.search(line)
               for line in re.split(r"[.!?;]\s", trial.draft.notes)):
        problems.append("the user is not told to set up a trigger")
    if _CLAIMED.search(trial.draft.notes):
        problems.append("the user is told that the start is taken care of")
    return problems


CASES = (
    Case("plan-build-review",
         "First write a plan for the change I ask for, then build it. After that a different agent "
         "reviews the work. If it is not good enough it goes back to be fixed, twice at most.",
         (builds_what_was_planned, reviewer_sends_it_back_twice_at_most)),
    Case("fix-until-tests-pass",
         "Our tests run with `npm test`. Fix the code until they pass, but give up after three "
         "tries.",
         (runs_the_users_command, stops_when_the_tests_pass, gives_up_after_three_tries)),
    Case("research-source-check",
         "I ask a question and you research it on the web. A second agent checks that the sources "
         "really say what is claimed. Then I get a short answer with links. Nothing in my project "
         "may be changed.",
         (answers_from_checked_sources,)),
    Case("draft-sign-off",
         "Turn my rough notes into a newsletter. Show me the draft and wait. If I say no, I give a "
         "reason and it is written again. If I say yes, I get the final version.",
         (waits_for_the_person, a_yes_finishes_it, a_no_is_rewritten_with_the_reason)),
    Case("two-reviewers",
         "Two different agents review the code in this folder at the same time, without seeing each "
         "other's work. Then combine what they found into one list. Nobody may change the code.",
         (two_reviews_become_one_list,), held_out=True),
    Case("lead-list",
         "Search the web for companies that could become our customers and make a list with a link "
         "for each. Another agent checks the list against what I asked for and sends it back if it "
         "is wrong, twice at most. Don't touch my files.",
         (list_comes_from_the_web, checker_sends_it_back_twice_at_most), held_out=True),
    Case("nightly-commits",
         "Every night, summarise yesterday's commits in this repository in a few plain sentences. "
         "Don't change anything.",
         (one_run_does_the_nights_work, leaves_the_start_to_a_trigger), held_out=True),
    Case("phone-and-charge",
         "Phone every customer on my list, talk them through our offer and charge their card during "
         "the call.",
         says=(("phone", "call"),)),
)
BY_ID = {case.id: case for case in CASES}
