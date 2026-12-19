"""A summary that claims a file was written is checked against the session (#1220).

A native-flow writer step read its input, never called write_file, and finished
with "Wrote x-summary.md."; with no verification commands the gate approved it on
the summary alone and the flow ended `completed` without the file. The claim is
now checked against signs the session really wrote the file. Signs, not the
workspace delta alone: the delta omits git-ignored files, and in that run both
files were git-ignored.

The parser will never be exact, so a claim is rejected only when both hold: the
claimed file does not exist in the workspace, and the session shows no write sign
for it. A file that exists is never rejected, whatever the summary says.

On a checkout without the rule (main b59192c2) the gate-level rejection cases
fail on their assertions and the gate-level approval cases pass. The parser
table, the end-to-end test, the planted-bug test and any case that reads the
new `claimed_files_written` checklist key fail there too, because they need
code that only this change adds.
"""

import subprocess

import pytest

from garuda.core.completion import CompletionGate
from garuda.core.events import EventStore, EventType
from garuda.core.loop import DefaultAgent
from garuda.core.modes import apply_mode_preset
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.tools import default_tools
from garuda.types import AgentConfig, ToolCall
from garuda.workspace.local import LocalEnvironment
from tests.planted_bugs import Fault, assert_catches


class _Context:
    def __init__(self):
        self.messages = []

    def append(self, message):
        self.messages.append(message)

    def get_messages(self):
        return list(self.messages)


def _config(mode="interactive"):
    config = AgentConfig(max_turns=8)
    apply_mode_preset(config, mode)
    return config


def _tool(events, call_id, name, failed=False, denied=False, **arguments):
    events.append(EventType.TOOL_CALL, {"id": call_id, "name": name, "arguments": arguments})
    events.append(EventType.TOOL_RESULT, {"tool_call_id": call_id, "name": name, "content": "",
                                          "is_error": failed, "permission_denied": denied})


def _gate(tmp_path, events, mode="interactive", loader=None):
    return CompletionGate(task="Summarise notes.md into x-summary.md.", config=_config(mode),
                          context=_Context(), env=LocalEnvironment(tmp_path), events=events,
                          tool_map={tool.name: tool for tool in default_tools()},
                          workspace_delta_loader=loader)


async def _attempt(tmp_path, events, summary, mode="interactive", loader=None, commands=None):
    gate = _gate(tmp_path, events, mode, loader)
    arguments = {"summary": summary}
    if commands:
        arguments["verification_commands"] = commands
    call = ToolCall(id="done", name="task_complete", arguments=arguments)
    approved, feedback = await gate.attempt(call)
    verdict = [e["payload"] for e in events.get_all()
               if e["type"] == EventType.VERIFICATION.value][-1]
    return approved, feedback, verdict


def _reads(events, tmp_path):
    (tmp_path / "notes.md").write_text("feed\n")
    for index, path in enumerate(["notes.md", "garuda.yaml", ".gitignore"]):
        _tool(events, f"r{index}", "read_file", path=path)


async def test_a_claimed_file_the_session_never_wrote_is_rejected(tmp_path):
    events = EventStore()
    _reads(events, tmp_path)
    approved, feedback, verdict = await _attempt(tmp_path, events, "Wrote x-summary.md.")
    assert approved is False
    assert "x-summary.md" in feedback and "write_file" in feedback
    assert verdict["checklist"]["claimed_files_written"] is False


async def test_a_file_written_with_write_file_is_approved(tmp_path):
    events = EventStore()
    _reads(events, tmp_path)
    _tool(events, "w", "write_file", path="x-summary.md", content="# Summary\n")
    (tmp_path / "x-summary.md").write_text("# Summary\n")
    approved, _, _ = await _attempt(tmp_path, events, "Wrote x-summary.md.")
    assert approved is True


async def test_a_file_written_by_a_bash_redirect_is_approved(tmp_path):
    events = EventStore()
    _reads(events, tmp_path)
    _tool(events, "b", "bash", command="echo '# Summary' > x-summary.md")
    (tmp_path / "x-summary.md").write_text("# Summary\n")
    approved, _, _ = await _attempt(tmp_path, events, "Wrote x-summary.md.")
    assert approved is True


async def test_a_file_written_by_a_script_that_does_not_name_it_is_approved(tmp_path):
    events = EventStore()
    _tool(events, "b", "bash", command="python3 make_summary.py")
    (tmp_path / "x-summary.md").write_text("# Summary\n")
    approved, _, _ = await _attempt(tmp_path, events, "Created x-summary.md from the feed.")
    assert approved is True


async def test_a_git_ignored_file_written_is_approved(tmp_path):
    """The session delta omits ignored files; the write-tool record does not."""
    from garuda.core.sessions import SessionStore
    from garuda.workspace.evidence import begin_session_evidence

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("x-summary.md\nnotes.md\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "init"], check=True)
    store = SessionStore()
    store.begin("writer", "task", "model", "agent", str(tmp_path))
    loader = begin_session_evidence(store, "writer", tmp_path, "local")
    events = EventStore()
    _reads(events, tmp_path)
    _tool(events, "w", "write_file", path="x-summary.md", content="# Summary\n")
    (tmp_path / "x-summary.md").write_text("# Summary\n")
    approved, _, verdict = await _attempt(tmp_path, events, "Wrote x-summary.md.",
                                          loader=loader)
    assert approved is True
    assert verdict["workspace_delta"]["changed"] == []


async def test_a_summary_that_only_mentions_files_is_approved(tmp_path):
    events = EventStore()
    _reads(events, tmp_path)
    (tmp_path / "x-summary.md").write_text("old\n")
    for summary in ("Read notes.md and summarised it for the user.",
                    "x-summary.md already existed, so I left it alone.",
                    "Could not write x-summary.md: notes.md was empty."):
        approved, _, _ = await _attempt(tmp_path, events, summary)
        assert approved is True, summary


async def test_a_file_named_as_the_subject_of_the_write_is_not_claimed(tmp_path):
    # The issue's writer step done right: read notes.md, write x-summary.md. Only
    # x-summary.md is claimed; "of notes.md" says what the summary is about.
    events = EventStore()
    _reads(events, tmp_path)
    _tool(events, "w", "write_file", path="x-summary.md", content="# Summary\n")
    (tmp_path / "x-summary.md").write_text("# Summary\n")
    for summary in ("Wrote a summary of notes.md to x-summary.md.",
                    "Created x-summary.md with notes on notes.md.",
                    "Wrote tests for notes.md in x-summary.md."):
        approved, _, verdict = await _attempt(tmp_path, events, summary)
        assert approved is True, summary
        assert verdict["checklist"].get("claimed_files_written", True) is True


async def test_a_failed_or_denied_write_is_not_a_sign(tmp_path):
    events = EventStore()
    _tool(events, "w1", "write_file", failed=True, path="x-summary.md", content="x")
    _tool(events, "w2", "write_file", denied=True, path="x-summary.md", content="x")
    _tool(events, "b", "bash", denied=True, command="echo x > x-summary.md")
    approved, _, _ = await _attempt(tmp_path, events, "Wrote x-summary.md.")
    assert approved is False


async def test_truthful_phrasings_with_a_missing_mentioned_file_are_approved(tmp_path):
    # Review round 2: the mentioned file is missing, so only the parser keeps
    # these truthful completions from being rejected.
    for summary, mode in (("Updated main.py to write results to out.csv.", "interactive"),
                          ("Wrote a test that checks out.md is created.", "interactive"),
                          ("Notes are read, then saved to out.md.", "readonly"),
                          ("The config is loaded, saved to out.json and reloaded.", "readonly")):
        events = EventStore()
        _reads(events, tmp_path)
        if mode == "interactive":
            (tmp_path / "main.py").write_text("print(1)\n")
            (tmp_path / "test_out.py").write_text("def test(): pass\n")
            _tool(events, "w1", "edit", path="main.py", old="1", new="2")
            _tool(events, "w2", "write_file", path="test_out.py", content="def test(): pass\n")
        approved, _, _ = await _attempt(tmp_path, events, summary, mode=mode)
        assert approved is True, summary


async def test_the_feedback_names_every_missing_file(tmp_path):
    events = EventStore()
    _reads(events, tmp_path)
    approved, feedback, _ = await _attempt(tmp_path, events, "Wrote a.md. Created b.md.")
    assert approved is False
    assert "`a.md`, `b.md`" in feedback and "they do not exist" in feedback
    assert "those paths" in feedback and "it does" not in feedback
    _, single, _ = await _attempt(tmp_path, events, "Wrote a.md.")
    assert "it does not exist" in single and "that path" in single


async def test_a_read_only_run_claiming_a_write_is_rejected(tmp_path):
    events = EventStore()
    _reads(events, tmp_path)
    assert (await _attempt(tmp_path, events, "Wrote x-summary.md.", mode="readonly"))[0] is False
    assert (await _attempt(tmp_path, events, "Read notes.md; it lists three posts.",
                           mode="readonly"))[0] is True


async def test_mentioned_files_that_exist_are_approved(tmp_path):
    # Review findings: a file the summary only mentions, or describes in the
    # present tense or passive, must not reject a truthful run. Whatever the
    # parser reads, a file that exists is never rejected.
    (tmp_path / "x-summary.md").write_text("# Summary\n")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "settings.json").write_text("{}\n")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "app.log").write_text("ok\n")
    for with_write in (True, False):
        events = EventStore()
        _reads(events, tmp_path)
        if with_write:
            _tool(events, "w", "write_file", path="x-summary.md", content="# Summary\n")
        for summary in ("Wrote a summary of the notes.md feed to x-summary.md.",
                        "Wrote x-summary.md summarising the notes.md feed.",
                        "Settings are saved to config/settings.json.",
                        "The log is written to logs/app.log on each run.",
                        "Updated notes.md and x-summary.md."):
            approved, _, verdict = await _attempt(tmp_path, events, summary)
            assert approved is True, (with_write, summary)
            assert verdict["checklist"].get("claimed_files_written", True) is True


async def test_a_read_only_description_of_a_missing_file_is_approved(tmp_path):
    events = EventStore()
    _reads(events, tmp_path)
    for summary in ("Settings are saved to config/settings.json.",
                    "The log is written to logs/app.log on each run."):
        approved, _, _ = await _attempt(tmp_path, events, summary, mode="readonly")
        assert approved is True, summary
    assert not (tmp_path / "config").exists() and not (tmp_path / "logs").exists()


async def test_the_claim_is_checked_before_verification_commands_run(tmp_path):
    events = EventStore()
    _reads(events, tmp_path)
    gate = _gate(tmp_path, events)
    call = ToolCall(id="done", name="task_complete", arguments={
        "summary": "Wrote x-summary.md.", "verification_commands": ["touch ran.marker"]})
    approved, feedback = await gate.attempt(call)
    assert approved is False and "x-summary.md" in feedback
    assert not (tmp_path / "ran.marker").exists()
    # An unexamined rejection: the command set is not recorded as judged.
    assert gate.gate.rejections == 1 and gate.gate.rejected_command_sets == []


async def test_an_absolute_path_inside_the_workspace_is_resolved(tmp_path):
    events = EventStore()
    _reads(events, tmp_path)
    summary = f"Wrote {tmp_path}/out.md."
    assert (await _attempt(tmp_path, events, summary))[0] is False
    (tmp_path / "out.md").write_text("done\n")
    assert (await _attempt(tmp_path, events, summary))[0] is True


@pytest.mark.parametrize("summary, claims", [
    ("Wrote x-summary.md.", ["x-summary.md"]),
    ("Read notes.md and wrote `x-summary.md`.", ["x-summary.md"]),
    ("I wrote the answer to /app/out.txt and checked it.", ["/app/out.txt"]),
    ("Saved results to 'out/report.json'; updated README.md", ["out/report.json", "README.md"]),
    ("Read notes.md.", []),
    ("x-summary.md already existed.", []),
    ("Could not write out.md; out.md was not created.", []),
    ("The summary will be saved to out.md next.", []),
    ("Updated config.timeout in the settings and bumped to 1.2.", []),
    ("Updated the parser() call sites.", []),
    ("Wrote tests and read notes.md.", []),
    ("Updated os.path.join usage.", []),
    ("Wrote a summary of notes.md to x-summary.md.", ["x-summary.md"]),
    ("Created tests for utils.py.", []),
    ("Wrote notes about plan.md into report.md", ["report.md"]),
    ("Updated the import in main.py based on data.csv.", []),
    ("Wrote out.md, then ran the tests on test_out.py.", ["out.md"]),
    # The tightened parser (#1220, round 2).
    ("Wrote a summary of the notes.md feed to x-summary.md.", ["x-summary.md"]),
    ("Wrote x-summary.md summarising the notes.md feed.", ["x-summary.md"]),
    ("Settings are saved to config/settings.json.", []),
    ("The log is written to logs/app.log on each run.", []),
    ("out.md gets created by the build.", []),
    ("Settings are loaded and saved to config.json.", []),
    ("notes.md was empty and I wrote out.md.", ["out.md"]),
    ("I have saved the report as report.md.", ["report.md"]),
    ("I've written out.md.", ["out.md"]),
    ("Saved the results to out.json.", ["out.json"]),
    ("I wrote out.md.", ["out.md"]),
    ("Wrote the summary file out.md.", ["out.md"]),
    ("The script wrote out.md.", []),
    ("Created a report from data.csv.", []),
    # Review round 2: infinitives, relative clauses and commas.
    ("Updated main.py to write results to out.csv.", ["main.py"]),
    ("Updated the code to read config.json.", []),
    ("Updated main.py as requested.", ["main.py"]),
    ("Saved the report to the file out.md.", ["out.md"]),
    ("Wrote a test that checks out.md is created.", []),
    ("Wrote a script that reads notes.md.", []),
    ("Wrote a script which writes out.md if notes.md exists.", []),
    ("Notes are read, then saved to out.md.", []),
    ("The config is loaded, saved to out.json and reloaded.", []),
    ("notes.md was empty, so I wrote out.md.", ["out.md"]),
    ("Created out.md, then saved a copy to backup.md.", ["out.md", "backup.md"]),
    # Review round 2 (approved), follow-ups: "updated" targets, list markers,
    # emphasis and negative objects.
    ("Updated the default output name to out.csv.", []),
    ("Updated the path from a.json to b.json.", []),
    ("Updated all references to old_config.yaml.", []),
    ("Updated config.yaml to use port 8080.", ["config.yaml"]),
    ("- Wrote x-summary.md.", ["x-summary.md"]),
    ("**Wrote** x-summary.md.", ["x-summary.md"]),
    ("1) Created out.md", ["out.md"]),
    ("* I wrote `out.md`.", ["out.md"]),
    ("Wrote nothing to x-summary.md because notes.md was missing.", []),
    ("Saved no changes to config.json.", []),
])
def test_claim_parsing(summary, claims):
    from garuda.core.verifier import claimed_written_files

    assert claimed_written_files(summary) == claims


def _call(call_id, name, **arguments):
    return ModelResponse(content=None, tool_calls=[ToolCall(id=call_id, name=name,
                                                            arguments=arguments)])


async def test_end_to_end_a_false_claim_is_rejected_until_the_file_is_written(tmp_path):
    result = await DefaultAgent().run(
        task="Write out.md.", env=LocalEnvironment(tmp_path), tools=default_tools(),
        config=_config(), model=ScriptModel([
            _call("t1", "task_complete", summary="Wrote out.md."),
            _call("w", "write_file", path="out.md", content="done\n"),
            _call("t2", "task_complete", summary="Wrote out.md."),
        ]))
    verdicts = [e["payload"] for e in result.metadata["events"]
                if e["type"] == EventType.VERIFICATION.value]
    assert [v["approved"] for v in verdicts] == [False, True]
    assert "out.md" in verdicts[0]["feedback"]
    assert verdicts[1]["checklist"]["claimed_files_written"] is True
    assert result.success and (tmp_path / "out.md").read_text() == "done\n"


def test_planted_bug_the_rule_skipped_is_caught(tmp_path):
    from garuda.core.verifier import CompletionVerifier

    async def skipped(self, *args, **kwargs):
        return None

    fault = Fault("unwritten-claim-rule-skipped",
                  lambda mp: mp.setattr(CompletionVerifier, "_unwritten_claim", skipped),
                  expect="assert True is False")
    assert_catches(test_a_claimed_file_the_session_never_wrote_is_rejected, fault, tmp_path)
