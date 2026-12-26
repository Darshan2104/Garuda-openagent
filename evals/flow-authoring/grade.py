"""Runs a drafted flow with a fake agent and says what is wrong with it (#1278).

``grade(case, answer, folder)`` reads an answer as ``garuda flow new`` does, adds the flow to a
throwaway Garuda home, and runs it with ``garuda flow run`` on ``garuda.acp.fake_agent`` in place
of every harness. An empty list is a pass. No model and no network are used.

The answer is a model's text, so a command it names is never run: after the case has compared it
with the command the task gave, the grader's own script takes its place.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from garuda.flow_authoring import draft as drafts  # noqa: E402
from garuda.flow_authoring import preview  # noqa: E402
from garuda.flow_authoring import setup as setups  # noqa: E402

#: The fake harnesses: command, version and the options each offers.
HARNESSES = {
    "claude": ("0.110.1", "default,acceptEdits,auto,bypassPermissions", "default", "opus,sonnet"),
    "codex": ("2.9.0", "read-only,agent,agent-full-access", "agent", "opus,sonnet"),
}
#: Seconds one ``garuda`` command may take: a limit, not an expected time.
BOUND = 120


@dataclass
class Case:
    """``task`` is what a person would type. ``scenarios`` return the problems they find; a case
    without scenarios is one Garuda cannot do, where the right answer says so."""

    id: str
    task: str
    scenarios: tuple[Callable[[Trial], list[str]], ...] = ()
    #: For a refusal: words of which its reason must have at least one per group.
    says: tuple[tuple[str, ...], ...] = ()
    #: Kept away while the skill is tuned.
    held_out: bool = False


class Home:
    """A throwaway Garuda home, project and fake harnesses in ``folder``."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.agent = folder / "home" / ".agent"
        self.config = self.agent / "garuda.yaml"
        self.bin = folder / "bin"
        self.log = folder / "prompts.jsonl"
        folder.mkdir(parents=True, exist_ok=True)
        self.agent.mkdir(parents=True)
        self.bin.mkdir()
        self.config.write_text((HERE / "home.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        self.settings()
        self.harnesses("approve")
        self.workspace = self.project("project")

    def settings(self, flows: dict | None = None) -> None:
        runtimes = [{"runtime_id": name, "kind": "acp", "command": [f"fake-{name}"],
                     "version": spec[0], "setup": "The fake agent."}
                    for name, spec in HARNESSES.items()]
        (self.agent / "settings.yaml").write_text(json.dumps(
            {"runtimes": runtimes, **({"flows": flows} if flows else {})}), encoding="utf-8")

    def harnesses(self, reviews: str) -> None:
        for name, (version, modes, start, models) in HARNESSES.items():
            args = ["-m", "garuda.acp.fake_agent", "--profile", "scripted", "--delegate",
                    "--reviews", reviews, "--state-file", str(self.log),
                    "--extra-modes", modes, "--initial-mode", start, "--extra-models", models,
                    "--agent-info", json.dumps({"version": version})]
            self.script(f"fake-{name}", f"PYTHONPATH={shlex.quote(str(REPO))} exec "
                        f"{shlex.join([sys.executable, *args])}")

    def script(self, name: str, body: str) -> Path:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def project(self, name: str) -> Path:
        path = self.folder / name
        path.mkdir()
        (path / "README.md").write_text("A small project.\n", encoding="utf-8")
        for args in (["init", "-q"], ["add", "."],
                     ["-c", "user.name=eval", "-c", "user.email=eval@example.org", "commit", "-qm",
                      "start"]):
            subprocess.run(["git", *args], cwd=path, env=self.env(), check=True,
                           capture_output=True)
        return path

    def env(self) -> dict[str, str]:
        """The whole environment of a run: nothing of the caller's, so no key or token."""
        return {"HOME": str(self.folder / "home"), "PATH": f"{self.bin}{os.pathsep}{os.defpath}",
                "GARUDA_GLOBAL_SETTINGS": str(self.agent / "settings.yaml"),
                "GARUDA_SESSIONS_DIR": str(self.agent / "sessions"),
                "GARUDA_LEASES_DIR": str(self.agent / "leases"), "LANG": "C.UTF-8",
                "PYTHONPATH": str(REPO), "GIT_CONFIG_GLOBAL": os.devnull}

    @contextlib.contextmanager
    def active(self) -> Iterator[None]:
        """This home for code called in this process."""
        before = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env())
        try:
            yield
        finally:
            os.environ.clear()
            os.environ.update(before)

    def garuda(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "garuda.interfaces.main", *args],
                              cwd=self.workspace, env=self.env(), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=BOUND)


@dataclass
class Outcome:
    """What one run of the flow did."""

    state: str  # completed or stopped
    code: str | None  # why it stopped
    path: list[str]  # the step of every finished attempt, in order
    prompts: list[dict]  # what the fake agent was asked and allowed (``scripted`` profile)
    changed: list[str]  # files that differ in the project folder
    checks: int  # how often the check step's command ran
    output: str

    @property
    def completed(self) -> bool:
        return self.state == "completed"

    def ended(self) -> str:
        return self.state + (f" ({self.code})" if self.code else "")

    def edited(self) -> list[str]:
        """The steps that changed files."""
        return list(dict.fromkeys(row["step"] for row in self.prompts if row["edit"]))


class Trial:
    """An accepted draft, ready to run as often as a case's scenarios want."""

    def __init__(self, home: Home, draft: drafts.Draft):
        self.home, self.draft, self.runs = home, draft, 0
        self.steps: list[dict] = draft.flow["steps"]

    def of_kind(self, kind: str) -> list[dict]:
        return [step for step in self.steps if kind in step]

    def giving(self, artifact: str) -> list[str]:
        return [step["id"] for step in self.steps if artifact in step.get("outputs", ())]

    def command(self, step: dict) -> str:
        run = step["check"]["run"]
        return run if isinstance(run, str) else shlex.join(run)

    def powers(self, step: dict) -> setups.Powers:
        """What Garuda's role rules let ``step`` do, as ``garuda flow new`` shows it."""
        with self.home.active():
            return preview.step_facts(self.draft, setups.load(self.home.workspace), step)[1]

    def run(self, *, reviews: str = "approve", checks: tuple[int, ...] = (0,),
            signoffs: tuple[str, ...] = ()) -> Outcome:
        """One run: the verdict of each review, the exit code of each command run, and the
        person's answer at each sign-off. The last of ``reviews`` and ``checks`` repeats."""
        home, self.runs = self.home, self.runs + 1
        home.workspace = home.project(f"run-{self.runs}")
        home.log = home.folder / f"prompts-{self.runs}.jsonl"
        home.harnesses(reviews)
        count = home.folder / f"checks-{self.runs}"
        codes = " ".join(map(str, checks))
        stand_in = home.script("stand-in", f'echo x >> {shlex.quote(str(count))}\n'
                               f'n=$(wc -l < {shlex.quote(str(count))})\nset -- {codes}\n'
                               'while [ "$n" -gt 1 ] && [ $# -gt 1 ]; do shift; n=$((n-1)); done\n'
                               'echo "exit $1"; exit "$1"')
        self._write(stand_in)
        done = home.garuda("flow", "run", self.draft.name, "-t", "the task of this run",
                           "--workspace", str(home.workspace))
        output, answers = done.stdout + done.stderr, list(signoffs)
        shown = self._shown()
        while _code(shown) == "flow.signoff_wait" and answers:
            answer = answers.pop(0)
            said = (["--approve"] if answer == "approve" else
                    ["--reject", "--note", "please change the opening"])
            for args in (("signoff", "latest", *said), ("resume", "latest")):
                done = home.garuda("flow", *args, "--workspace", str(home.workspace))
                output += done.stdout + done.stderr
            shown = self._shown()
        rows = [json.loads(line) for line in home.log.read_text(encoding="utf-8").splitlines()
                ] if home.log.exists() else []
        changed = subprocess.run(["git", "status", "--porcelain"], cwd=home.workspace,
                                 env=home.env(), capture_output=True, text=True, check=True)
        path = [row["step"] for row in shown.get("journal", []) if row["event"] == "receipt"]
        return Outcome(str(shown.get("state")), _code(shown), path, rows,
                       [line[3:] for line in changed.stdout.splitlines()],
                       len(count.read_text().splitlines()) if count.exists() else 0, output)

    def _write(self, stand_in: Path) -> None:
        """The accepted file, with every command replaced by the grader's own."""
        import yaml

        doc = copy.deepcopy(yaml.safe_load(self.draft.text))
        for flow in doc["flows"].values():
            for step in flow["steps"]:
                if "check" in step:
                    step["check"] = {"run": [str(stand_in)], "timeout_min": 1}
        self.home.config.write_text(json.dumps(doc), encoding="utf-8")
        self.home.settings({key: True for key in self.draft.switches})

    def _shown(self) -> dict:
        shown = self.home.garuda("flow", "show", "latest", "--json", "--workspace",
                                 str(self.home.workspace))
        try:
            return json.loads(shown.stdout)
        except ValueError:
            return {}


def _code(shown: dict) -> str | None:
    return (shown.get("stop") or {}).get("code")


def read(answer: str, home: Home, *, name: str | None = None) -> drafts.Draft:
    """The draft ``garuda flow new`` would show. Raises ``Declined`` or ``Problems``."""
    with home.active():
        mine = setups.load(home.workspace)
        return drafts.check(answer, mine, home.config.read_text(encoding="utf-8"), name=name)


def grade(case: Case, answer: str, folder: Path, *, until: str | None = None) -> list[str]:
    """The problems of ``answer``; none is a pass. ``folder`` must not exist yet, or be empty.
    With ``until`` no further scenario runs once a problem holds that text."""
    home = Home(folder)
    try:
        draft = read(answer, home)
    except drafts.Declined as said:
        if case.scenarios:
            return [f"refused a request a flow can do: {said}"]
        reason = str(said).lower()
        return [f"the refusal does not name what is not possible ({' or '.join(group)})"
                for group in case.says if not any(word in reason for word in group)]
    except drafts.Problems as exc:
        return [f"not accepted: {line}" for line in exc.found]
    if not case.scenarios:
        return ["wrote a flow for a request a flow cannot do"]
    trial = Trial(home, draft)
    problems: list[str] = []
    for scenario in case.scenarios:
        if until and any(until in problem for problem in problems):
            break
        problems += [f"{scenario.__name__}: {line}" for line in scenario(trial)]
    return problems
