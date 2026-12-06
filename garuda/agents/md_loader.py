"""Load OpenCode-style agent.md profiles with YAML frontmatter."""

from pathlib import Path

from garuda.agents.loader import AgentProfile


def load_agent_md(path: str | Path, workspace: str | Path = ".") -> AgentProfile:
    """Parse one agent.md file through the resolver (H.1).

    Front matter holds the fields; the Markdown body is the instruction text.
    The file resolves on its own: an ``extends`` in it resolves against the
    packaged and user agents only. A file inside ``workspace`` is project
    content (``resolve.path_authority``), so it cannot turn off a required
    completion gate.
    """
    from garuda.agents import resolve

    target = Path(path)
    data = resolve._read(target, target.parent)
    source = resolve.file_source(target, data, workspace, qualified=f"project/{target.stem}",
                                 root=target.parent)
    return resolve.activate(resolve.resolve_source(source, data, []))
