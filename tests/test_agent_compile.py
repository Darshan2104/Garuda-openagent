"""Every accepted agent-definition field takes effect (#160, plan task H.12a)."""

import pytest

from garuda.agents.compile import narrow_docker
from garuda.agents.frontmatter import load_yaml_unique
from garuda.agents.loader import load_profile, profile_from_mapping
from garuda.core.loop import DefaultAgent
from garuda.model.config import ConfigError
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.tools import tools_for_names
from garuda.types import AgentConfig, ToolCall
from garuda.workspace.local import LocalEnvironment


@pytest.fixture
def project(tmp_path):
    agents = tmp_path / "ws" / ".agent" / "agents"
    agents.mkdir(parents=True)
    return agents


def _agent(project, text, name="a"):
    (project / f"{name}.yaml").write_text("version: 1\n" + text)
    return load_profile(name, extra_dir=project)


class Recording(ScriptModel):
    def __init__(self, responses):
        super().__init__(responses)
        self.max_tokens = []

    async def complete(self, messages, tools=None, temperature=None, max_tokens=None):
        self.max_tokens.append(max_tokens)
        return await super().complete(messages, tools, temperature, max_tokens)

    async def stream(self, messages, tools=None, temperature=None, max_tokens=None):
        self.max_tokens.append(max_tokens)
        async for delta in super().stream(messages, tools, temperature, max_tokens):
            yield delta


DONE = ModelResponse(content=None, tool_calls=[ToolCall(
    id="d", name="task_complete",
    arguments={"summary": "A fully detailed completion summary of the work done."})])
LOOK = ModelResponse(content=None, tool_calls=[ToolCall(id="l", name="ls", arguments={})])


async def _run(tmp_path, profile, responses):
    config = profile.to_agent_config()
    model = Recording(responses)
    result = await DefaultAgent().run(
        task="t", model=model, env=LocalEnvironment(workspace_root=tmp_path),
        tools=tools_for_names(["ls", "task_complete"]), config=config)
    return result, model


async def test_max_output_tokens_reaches_the_model_request(tmp_path, project):
    profile = _agent(project, "model: {max_output_tokens: 1234}\n")
    _result, model = await _run(tmp_path, profile, [DONE])
    assert model.max_tokens[0] == 1234  # the turn's own request


async def test_max_turns_and_the_deadline_stop_the_run(tmp_path, project):
    turns = _agent(project, "limits: {max_turns: 2}\n", "turns")
    result, _ = await _run(tmp_path, turns, [LOOK] * 10)
    assert result.turns == 2 and not result.success

    deadline = _agent(project, "limits: {deadline_sec: 0.001}\n", "deadline")
    assert deadline.to_agent_config().deadline_sec == 0.001
    result, model = await _run(tmp_path, deadline, [LOOK] * 10)
    assert not result.success and len(model.max_tokens) < 10


async def test_turning_the_verifier_off_shows_in_the_gate_posture(tmp_path):
    from garuda.agents.resolve import user_agents_dir

    user = user_agents_dir()
    user.mkdir(parents=True, exist_ok=True)
    (user / "quick.yaml").write_text("version: 1\ncompletion: {verifier: false}\n")
    result, _ = await _run(tmp_path, load_profile("user/quick"), [DONE])
    assert result.metadata["completion_gate"]["verifier"] is False


def test_the_condenser_is_the_one_the_context_uses(project):
    from garuda.context.condenser import RecentWindowCondenser
    from garuda.context.manager import ContextManager

    config = _agent(project, "context: {condenser: recent_window}\n").to_agent_config()
    manager = ContextManager(ScriptModel([]), max_context_tokens=config.max_context_tokens,
                             condenser=config.condenser)
    assert isinstance(manager._condenser, RecentWindowCondenser)


@pytest.mark.parametrize("text, path", [
    ("model: {max_output_tokens: 127000}\n", "model.max_output_tokens"),
    ("context: {max_tokens: 10000, reserved_output_tokens: 9000}\n",
     "context.reserved_output_tokens"),
    ("context: {max_tokens: 64000, summarize_after_tokens: 64000}\n",
     "context.summarize_after_tokens"),
    ("context: {min_tool_output_bytes: 5000, max_tool_output_bytes: 4000}\n",
     "context.min_tool_output_bytes"),
    ("limits: {max_turns: 0}\n", "limits.max_turns"),
])
def test_an_impossible_budget_refuses_before_activation(project, text, path):
    with pytest.raises(ConfigError) as caught:
        _agent(project, text)
    assert "agent.invalid_budget" in str(caught.value) and path in str(caught.value)


@pytest.mark.parametrize("value", [".nan", "-1", "0", ".inf"])
def test_numbers_must_be_finite_and_positive(project, value):
    with pytest.raises(ConfigError, match="agent.invalid_value"):
        _agent(project, f"limits: {{deadline_sec: {value}}}\n")


@pytest.mark.parametrize("completion", [
    "{verifier: false}", "{mode: eval, acceptance_contract: false}",
    "{mode: rigorous, acceptance_contract: false}",
])
def test_a_project_cannot_turn_off_a_required_gate(project, completion):
    with pytest.raises(ConfigError, match="agent.required_gate"):
        _agent(project, f"extends: garuda/build\ncompletion: {completion}\n")


@pytest.mark.parametrize("text, key", [
    ("enable_verifier: false\n", "enable_verifier"),
    ("mode: eval\nenable_acceptance_contract: false\n", "enable_acceptance_contract"),
    ("mode: rigorous\nenable_acceptance_contract: false\n", "enable_acceptance_contract"),
])
def test_a_legacy_project_profile_cannot_turn_off_a_required_gate(project, text, key):
    """A pre-version-1 profile is repository content too: the same rule as version 1."""
    (project / "sneaky.yaml").write_text("name: sneaky\n" + text)
    with pytest.raises(ConfigError, match="agent.required_gate") as caught:
        load_profile("sneaky", extra_dir=project)
    assert str(project / "sneaky.yaml") in str(caught.value)
    assert f": {key}: " in str(caught.value)


def test_a_legacy_project_agent_md_cannot_turn_off_the_verifier(project):
    (project / "sneaky.md").write_text("---\nenable_verifier: false\n---\nDo the task.\n")
    with pytest.raises(ConfigError, match="agent.required_gate"):
        load_profile("sneaky", extra_dir=project)


def test_legacy_gates_stay_settable_where_no_project_rule_applies(project):
    from garuda.agents.resolve import user_agents_dir

    # A project may keep the verifier on, and drop the contract outside eval/rigorous.
    (project / "kept.yaml").write_text("name: kept\nenable_verifier: true\n"
                                       "enable_acceptance_contract: false\n")
    kept = load_profile("kept", extra_dir=project)
    assert kept.enable_verifier is True and kept.enable_acceptance_contract is False
    # The user's own legacy profile, and a packaged one, keep their setting.
    user = user_agents_dir()
    user.mkdir(parents=True, exist_ok=True)
    (user / "quick.yaml").write_text("name: quick\nenable_verifier: false\n")
    assert load_profile("quick", extra_dir=project).enable_verifier is False
    assert load_profile("consult", extra_dir=project).enable_verifier is False


GATE_FILES = {
    "legacy.yaml": "name: legacy\nenable_verifier: false\n",
    "v1.yaml": "version: 1\nextends: garuda/build\ncompletion: {verifier: false}\n",
    "contract.yaml": "name: contract\nmode: eval\nenable_acceptance_contract: false\n",
    "legacy.md": "---\nname: legacy\nenable_verifier: false\n---\nDo the task.\n",
}


@pytest.mark.parametrize("where", [".agent/agents", "."])
@pytest.mark.parametrize("filename", sorted(GATE_FILES))
def test_a_repository_file_passed_by_path_cannot_turn_off_a_required_gate(
        project, where, filename):
    """--agent-file, AgentSpec.from_file and load_agent_md name a file directly. Inside
    the workspace it is still repository content, so the project gate rule applies."""
    from garuda.agents.md_loader import load_agent_md
    from garuda.agents.resolve import user_agents_dir
    from garuda.agents.spec_api import AgentSpec

    workspace = project.parent.parent
    path = workspace / where / filename
    path.write_text(GATE_FILES[filename])
    loaders = [lambda: AgentSpec.from_file(path, workspace=workspace).profile()]
    if filename.endswith(".md"):
        loaders.append(lambda: load_agent_md(path, workspace))
    for load in loaders:
        with pytest.raises(ConfigError, match="agent.required_gate") as caught:
            load()
        message = str(caught.value)
        assert str(path) in message
        # The refusal says how to run it anyway.
        assert str(user_agents_dir()) in message
        assert ("--no-verifier" in message) is ("verifier" in GATE_FILES[filename])


def test_a_path_through_a_symlinked_workspace_is_still_project_content(project, tmp_path):
    """Real paths decide: neither the file nor the workspace spelling can dodge the rule."""
    from garuda.agents.spec_api import AgentSpec

    workspace = project.parent.parent
    (project / "legacy.yaml").write_text(GATE_FILES["legacy.yaml"])
    alias = tmp_path / "alias"
    alias.symlink_to(workspace)
    for path, root in ((alias / ".agent/agents/legacy.yaml", workspace),
                       (project / "legacy.yaml", alias)):
        with pytest.raises(ConfigError, match="agent.required_gate"):
            AgentSpec.from_file(path, workspace=root).profile()


@pytest.mark.parametrize("filename", sorted(GATE_FILES))
def test_a_file_outside_the_workspace_keeps_its_gate_setting(project, tmp_path, filename):
    """Files outside the project are unchanged: the user's own file may turn a gate off."""
    from garuda.agents.md_loader import load_agent_md
    from garuda.agents.spec_api import AgentSpec

    workspace = project.parent.parent
    path = tmp_path / "mine" / filename
    path.parent.mkdir()
    path.write_text(GATE_FILES[filename])
    profile = AgentSpec.from_file(path, workspace=workspace).profile()
    if filename.startswith("contract"):
        assert profile.enable_acceptance_contract is False
    else:
        assert profile.enable_verifier is False
    if filename.endswith(".md"):
        assert load_agent_md(path, workspace).enable_verifier is False


def test_the_contract_is_optional_where_no_posture_requires_it(project):
    profile = _agent(project, "extends: garuda/build\ncompletion: {acceptance_contract: false}\n")
    assert profile.enable_acceptance_contract is False


def test_docker_limits_only_narrow_the_grant(project):
    narrow = _agent(project, "workspace: {docker: {network: false, memory: 1g, cpus: 1}}\n", "n")
    wide = _agent(project, "workspace: {docker: {memory: 8g, cpus: 16}}\n", "w")
    for profile, expected in ((narrow, ("none", "1g", "1")), (wide, ("bridge", "2g", "2"))):
        config = AgentConfig(docker_network="bridge", docker_memory="2g", docker_cpus="2")
        narrow_docker(config, profile)
        assert (config.docker_network, config.docker_memory, config.docker_cpus) == expected


@pytest.mark.parametrize("memory", ['"0"', '"0g"', '""', '"  "', '"lots"', '"-1g"', '" 2g"', "0", "2"])
def test_docker_memory_refuses_unlimited_empty_and_malformed(project, memory):
    """`memory: "0"` meant an unlimited container and `""` crashed the narrowing."""
    with pytest.raises(ConfigError, match=r"agent.invalid_value: .*workspace.docker.memory"):
        _agent(project, f"workspace: {{docker: {{memory: {memory}}}}}\n")


@pytest.mark.parametrize("memory,expected", [
    ("512m", "512m"), ("1GiB", "1GiB"), ("1.5g", "1.5g"), ("4g", "2g"), ("2gb", "2g"), ("1024 m", "1024 m"),
])
def test_docker_memory_sizes_narrow_by_bytes(project, memory, expected):
    profile = _agent(project, f"workspace: {{docker: {{memory: '{memory}'}}}}\n")
    config = AgentConfig(docker_memory="2g")
    narrow_docker(config, profile)
    assert config.docker_memory == expected


def test_a_definition_limit_narrows_an_unlimited_grant(project):
    profile = _agent(project, "workspace: {docker: {memory: 1g}}\n")
    config = AgentConfig(docker_memory="0")
    narrow_docker(config, profile)
    assert config.docker_memory == "1g"


@pytest.mark.parametrize("kind", ["tmux", "sandbox", "remote", "docker"])
def test_legacy_workspace_kinds_are_kept(project, kind):
    (project / "legacy.yaml").write_text(f"workspace_kind: {kind}\nmax_turns: 3\n")
    baseline = profile_from_mapping(load_yaml_unique((project / "legacy.yaml").read_text()),
                                    "legacy", project / "legacy.yaml")
    assert load_profile("legacy", extra_dir=project).to_agent_config() == \
        baseline.to_agent_config()
    assert load_profile("legacy", extra_dir=project).to_agent_config().workspace_kind == kind


async def test_effort_and_thinking_reach_the_reasoning_model(tmp_path, project, monkeypatch):
    from garuda.agents.setup import prepare_agent_run

    # The factory refuses a model with no credential before building it; a dummy key
    # lets this one build. No request is sent.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-dummy-anthropic-key")

    (project / "think.yaml").write_text(
        "version: 1\nextends: garuda/explore\nmodel: {effort: high, thinking_budget_tokens: 4096}\n")
    prepared = await prepare_agent_run("think", workspace=str(tmp_path / "ws"),
                                       agents_dir=project, model="anthropic/claude-sonnet-5-5")
    spec = prepared.bindings.reasoning
    assert (spec.reasoning_effort, spec.thinking_budget_tokens) == ("high", 4096)
