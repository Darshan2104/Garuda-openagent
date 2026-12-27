import os
from pathlib import Path

# Compatibility seam for the fail-closed startup gate tests.  The native
# binding path resolves profiles in shared setup rather than this entry point.
from garuda.agents.loader import load_profile  # noqa: F401
from garuda.core.events import EventStore
from garuda.core.modes import MODE_CHOICES
from garuda.interfaces.cli import chat_loop
from garuda.interfaces.runner import (
    cleanup_workspace,
    resolve_environment,
)
from garuda.interfaces.runner import (
    run_agent_task as run_agent_task,
)
from garuda.interfaces.web.live import DEFAULT_MAX_PERMISSION as WEB_DEFAULT_MAX_PERMISSION
from garuda.interfaces.web.security import DEFAULT_PORT as WEB_DEFAULT_PORT
from garuda.tools import build_toolkit  # noqa: F401
from garuda.workspace.factory import WORKSPACE_KINDS
from garuda.workspace.paths import workspace_refusal  # noqa: F401  (moved, #798)

#: Kinds for entry points without --container: attaching is `garuda run` only.
_UNATTACHED_KINDS = [kind for kind in WORKSPACE_KINDS if kind != "container"]


def _add_model_flags(parser) -> None:
    """Role-model flags shared by every task-starting subcommand.

    Defaults are None (never the built-in): an omitted flag must stay
    distinguishable from an explicit one, or the parser default would mask
    profile, project, and global bindings below it. `--model` is the legacy
    explicit reasoning alias; `--reasoning-model` is its new spelling.
    """
    parser.add_argument(
        "--model",
        default=None,
        help="Reasoning model (alias for --reasoning-model; explicit beats env/bindings)",
    )
    parser.add_argument(
        "--reasoning-model",
        default=None,
        help="Reasoning model: owns the controller loop and all mutations",
    )
    parser.add_argument(
        "--collection-model",
        default=None,
        help="Optional collection model for bounded read-only investigation jobs",
    )
    parser.add_argument(
        "--no-collection",
        action="store_true",
        help="Disable the collection role even when a collection model resolves",
    )


def _add_tag_flags(parser) -> None:
    """`--with`, `--with-id` and the cross-project grant (B.7 session tags)."""
    parser.add_argument(
        "--with",
        dest="with_sessions",
        action="append",
        default=[],
        metavar="NAME",
        help="Attach the brief of a session in this project (repeatable)",
    )
    parser.add_argument(
        "--with-id",
        dest="with_ids",
        action="append",
        default=[],
        metavar="FULL_ID",
        help="Attach the brief of a session by full id; another project's needs a grant",
    )
    parser.add_argument(
        "--allow-cross-project-context",
        action="store_true",
        help="Grant --with-id sessions from other projects (headless; otherwise you are asked)",
    )


def _session_record(args) -> dict | None:
    """What a native run records about its resume and role before it starts."""
    record = {}
    if getattr(args, "_resume_plan", None):
        record.update(args._resume_plan.record())
    if getattr(args, "_role_plan", None):
        record["role"] = args._role_plan.record()
    if getattr(args, "starter_record", None) is not None:
        record["starter"] = args.starter_record
    return record or None


def _plan_resume(args, catalog):
    """`--resume`/`--as` as a :class:`ResumePlan`, echoed; ``None`` without one."""
    import os
    import sys

    resume = getattr(args, "resume", None)
    if getattr(args, "as_runtime", None) and not resume:
        from garuda.runtime.resume import ResumeRefused

        raise ResumeRefused("session.as_needs_resume", "--as continues a session; add --resume")
    if not resume:
        return None
    from garuda.core.sessions import SessionStore
    from garuda.runtime.resume import plan_resume

    plan = plan_resume(
        SessionStore(), resume, workspace=os.path.realpath(args.workspace),
        all_projects=getattr(args, "all_projects", False),
        runtime=args.runtime, as_runtime=getattr(args, "as_runtime", None),
        model=getattr(args, "model", None), agent=getattr(args, "agent", None),
        catalog=catalog,
    )
    out = sys.stderr if getattr(args, "json", False) else sys.stdout
    how = {"native": "its transcript", "acp": f"{plan.runtime_id}'s own session reload",
           "brief": "a brief"}[plan.mode]
    print(f"[garuda] resuming {plan.source[:8]} on {plan.runtime_id} through {how}"
          + (f" ({plan.reason})" if plan.reason else ""), file=out)
    return plan


def _session_tags(args, task: str, *, exclude: str | None = None):
    """Resolve a run's session tags (B.7), echo them, or refuse before any prompt."""
    import os
    import sys

    from garuda.context.tags import attach_for_cli
    from garuda.interfaces.cli import confirm_cross_project

    return attach_for_cli(
        os.path.realpath(getattr(args, "workspace", ".")),
        task,
        with_refs=getattr(args, "with_sessions", None) or [],
        with_ids=getattr(args, "with_ids", None) or [],
        allow_cross_project=getattr(args, "allow_cross_project_context", False),
        confirm=confirm_cross_project,
        out=sys.stderr if getattr(args, "json", False) else sys.stdout,
        exclude=exclude,
        store=getattr(args, "_store", None),
    )


def version_text() -> str:
    """``garuda <version>``, plus the commit when running from a git checkout."""
    import subprocess

    from garuda import __version__

    text = f"garuda {__version__}"
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return text  # an installed wheel: the package version is the whole story
    try:
        done = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return text
    commit = done.stdout.strip()
    return f"{text} (git {commit})" if done.returncode == 0 and commit else text


# Groups whose bare form is a command of its own: `garuda sessions` lists sessions.
_BARE_GROUPS = frozenset({"sessions"})


def missing_subcommand(parser, args):
    """The deepest command group named without its required subcommand, or None.

    Every such group answers alike: its help on stderr and exit status 2, the
    status argparse uses for any other incomplete command line.
    """
    import argparse

    current, path = parser, []
    while True:
        groups = [action for action in current._actions if isinstance(action, argparse._SubParsersAction)]
        if not groups:
            return None
        chosen = getattr(args, groups[0].dest, None)
        if chosen is None:
            return None if path and path[-1] in _BARE_GROUPS else current
        path.append(chosen)
        current = groups[0].choices[chosen]


def _harness_model_arg(value: str) -> str:
    """An ``init --model`` value: ``HARNESS=ID`` with both parts non-empty."""
    import argparse

    harness, sep, model = value.partition("=")
    if not sep or not harness.strip() or not model.strip():
        raise argparse.ArgumentTypeError(f"must be HARNESS=ID (for example claude=haiku), got {value!r}")
    return value


def _port_arg(value: str) -> int:
    """A ``--port`` value: a whole number 0-65535 (0 lets the system choose).

    Checked at parse time, so an out-of-range port is a usage error rather than an
    ``OverflowError`` traceback from the socket layer.
    """
    import argparse

    try:
        port = int(value)
    except ValueError:
        port = -1
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"must be a port number from 0 to 65535, got {value!r}")
    return port


def build_parser():
    import argparse
    import os

    class PublicSubparsers(argparse._SubParsersAction):
        def _get_subactions(self):
            # Retain SUPPRESS metadata for tooling that discovers public commands.
            return [action for action in super()._get_subactions() if action.help != argparse.SUPPRESS]

    class PublicArgumentParser(argparse.ArgumentParser):
        def _check_value(self, action, value):
            if isinstance(action, PublicSubparsers) and value not in action.choices:
                hidden = {item.dest for item in action._choices_actions
                          if item.help == argparse.SUPPRESS}
                choices = ", ".join(repr(name) for name in action.choices if name not in hidden)
                raise argparse.ArgumentError(action, f"invalid choice: {value!r} (choose from {choices})")
            super()._check_value(action, value)

    class VersionAction(argparse.Action):
        def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS, help=None):
            super().__init__(option_strings, dest=dest, default=default, nargs=0, help=help)

        def __call__(self, parser, namespace, values, option_string=None):
            # Computed only when asked: the git lookup never slows other commands.
            print(version_text())
            parser.exit()

    parser = PublicArgumentParser(prog="garuda", description="Garuda Open Agent harness")
    parser.register("action", "parsers", PublicSubparsers)
    parser.add_argument("--version", action=VersionAction,
                        help="Print the Garuda version (and git commit from a checkout) and exit")
    subparsers = parser.add_subparsers(dest="command")
    from garuda.interfaces.scenario_cli import add_parser as add_starter_parser

    add_starter_parser(subparsers)

    run_parser = subparsers.add_parser("run", help="Run a single agent task (headless)")
    run_parser.add_argument("-t", "--task", help="Task description")
    run_parser.add_argument("-f", "--file", help="Read task from file")
    _add_model_flags(run_parser)
    run_parser.add_argument("--workspace", default=".", help="Workspace root directory")
    run_parser.add_argument(
        "--workspace-kind",
        choices=list(WORKSPACE_KINDS),
        default="local",
        help="Execution environment type",
    )
    run_parser.add_argument("--docker-image", default="ubuntu:22.04")
    run_parser.add_argument("--docker-host", help="Remote Docker daemon host (DOCKER_HOST)")
    run_parser.add_argument(
        "--container", metavar="NAME_OR_ID",
        help="With --workspace-kind container: the running container every tool acts in. "
        "Garuda attaches only; it never creates, stops or removes it",
    )
    run_parser.add_argument(
        "--container-workdir", metavar="PATH",
        help="Working directory inside the --container (default: the image's WORKDIR, else /)",
    )
    run_parser.add_argument(
        "--allow-network",
        action="store_true",
        help="Allow network egress inside the OS sandbox (sandbox kind denies it by default)",
    )
    run_parser.add_argument(
        "--no-network",
        action="store_true",
        help="Disable network egress for docker/remote containers (default: bridged)",
    )
    run_parser.add_argument(
        "--allow-unsandboxed",
        action="store_true",
        help="Run --workspace-kind sandbox unconfined if no OS sandbox backend is available "
        "(default: fail loudly)",
    )
    run_parser.add_argument("--docker-memory", default="2g", help="Container memory limit (e.g. 2g)")
    run_parser.add_argument("--docker-cpus", default="2", help="Container CPU limit (e.g. 2)")
    run_parser.add_argument("--agent", help="Agent definition name (native default: build)")
    run_parser.add_argument(
        "--agent-file", metavar="PATH",
        help="Run a definition file instead of a named agent. It selects a source and grants "
        "no trust: a file inside the repository stays under the project ceiling.",
    )
    run_parser.add_argument(
        "--runtime",
        default=None,
        help="Trusted global runtime id or project alias. Naming one (including "
        "`native`) pins it; omitted, routing rules may choose and native is the default",
    )
    run_parser.add_argument("--agents-dir", help="Directory with custom agent YAML profiles")
    run_parser.add_argument(
        "--mcp-config",
        help="Path to MCP servers config (YAML or JSON); auto-discovered from "
        ".agent/mcp.json|yaml, .garuda/mcp.json|yaml or .cursor/mcp.json when omitted",
    )
    run_parser.add_argument(
        "--load-project-tools",
        action="store_true",
        default=None,
        help="Import custom tools from .agent/tools/*.py (runs repo code; "
        "overrides the load_project_tools setting)",
    )
    run_parser.add_argument("--permission-mode", choices=["auto", "smart", "readonly", "yolo"])
    run_parser.add_argument(
        "--mode",
        choices=list(MODE_CHOICES),
        default=None,
        help=(
            "Run posture, which picks a coherent set of completion gates. "
            "interactive (default): no gates that cost a model call. "
            "eval: full gate stack — LLM judge, acceptance contract, "
            "discriminating + stable evidence (~2 extra model calls per completion "
            "attempt); this is the benchmark configuration. "
            "rigorous: eval gates plus a plan/execute/critic agent. "
            "readonly: interactive gates with permissions forced read-only. "
            "Read-only ACP runs require Docker confinement. "
            "standard is an alias for interactive. Omit to honor the profile's own."
        ),
    )
    run_parser.add_argument("--max-turns", type=int)
    run_parser.add_argument(
        "--deadline-sec",
        type=float,
        default=None,
        help=(
            "Wall-clock budget for the run. The agent paces itself against it and "
            "reserves turns to finish, which a turn count cannot express when one "
            "command may block for minutes."
        ),
    )
    run_parser.add_argument(
        "--max-run-tokens",
        type=int,
        default=None,
        help=(
            "Token budget shared by the whole native run tree: main calls, summaries, "
            "verifier/critic and subagents. Calls reserve their estimate before sending."
        ),
    )
    run_parser.add_argument(
        "--max-run-cost-usd",
        type=float,
        default=None,
        help=(
            "Stop admitting model calls once provider-reported spend reaches this. "
            "Not a prepaid maximum; unreported cost stops admission unless "
            "--max-run-tokens is also set."
        ),
    )
    run_parser.add_argument(
        "--reasoning-effort",
        choices=["minimal", "low", "medium", "high"],
        help="Enable extended thinking at this effort (cross-provider)",
    )
    run_parser.add_argument(
        "--thinking-budget",
        type=int,
        help="Anthropic extended-thinking budget in tokens (enables thinking)",
    )
    run_parser.add_argument(
        "--persistent-shell",
        action="store_true",
        help="Keep one shell alive across bash calls so cwd/env/venv persist (local env)",
    )
    run_parser.add_argument(
        "--no-post-edit-diagnostics",
        action="store_true",
        help="Disable the syntax check run after edit/write_file",
    )
    run_parser.add_argument(
        "--no-post-edit-lint",
        action="store_true",
        help="Disable the fast semantic lint (Python/ruff) run after edit/write_file",
    )
    run_parser.add_argument(
        "--no-bootstrap",
        action="store_true",
        help="Skip the session-start environment probe (cold start; the agent "
        "discovers the environment itself)",
    )
    run_parser.add_argument("--no-verifier", action="store_true")
    run_parser.add_argument("--no-three-step-summary", action="store_true")
    run_parser.add_argument("--json", action="store_true", help="Print JSONL events to stdout")
    run_parser.add_argument("--no-stream", action="store_true", help="Disable live assistant and subagent previews in a terminal")
    run_parser.add_argument("--quiet", action="store_true", help="Suppress native model notices and live output")
    run_parser.add_argument("--trajectory", help="Save event trajectory to JSONL file")
    run_parser.add_argument(
        "--resume",
        metavar="ID",
        help="Resume a saved session (full id, unique prefix, or 'latest' for this "
        "project's newest)",
    )
    run_parser.add_argument("--fork", metavar="SESSION", help="Fork a saved native session's context into a new session")
    run_parser.add_argument("--fork-at", type=int, metavar="MESSAGE_INDEX",
                            help="With --fork, retain through this zero-based saved message index (inclusive); context rewind only")
    run_parser.add_argument(
        "--all-projects",
        action="store_true",
        help="With --resume latest or --fork latest, select the newest session from any project",
    )
    run_parser.add_argument(
        "--name",
        help="Name this session (unique in the project); resume or tag it by name later",
    )
    run_parser.add_argument(
        "--as",
        dest="as_runtime",
        metavar="RUNTIME",
        help="With --resume, continue on another runtime: a new linked session that "
        "starts from the resumed session's brief",
    )
    _add_tag_flags(run_parser)
    run_parser.add_argument(
        "--bg",
        action="store_true",
        help="Queue the run and return at once: a detached worker waits for its turn, runs "
        "it, and releases its slot on every way out. Follow it with `garuda sessions`; "
        "stop it with `garuda sessions cancel`",
    )
    run_parser.add_argument(
        "--harness-mode",
        metavar="MODE",
        help="Run the selected external role in this mode of its harness for this run, such "
        "as Claude Code's acceptEdits or Codex's read-only; it must fit the role's "
        "permissions (needs --role or defaults.role)",
    )
    run_parser.add_argument(
        "--no-edits",
        action="store_true",
        help="Run with read-only permissions and compare the workspace afterwards. "
        "Changes withhold output. ACP runs require Docker confinement.",
    )
    run_parser.add_argument(
        "--check",
        dest="checks",
        action="append",
        default=[],
        metavar="COMMAND",
        help="An acceptance check to run after the session (repeatable); its result is "
        "the session's verification",
    )
    run_parser.add_argument(
        "--role",
        help="Run as a garuda.yaml role: its harness, exact model, effort and permissions",
    )
    run_parser.add_argument(
        "--isolation",
        choices=["shared", "worktree", "auto"],
        # None: omitted, so garuda.yaml `sessions.isolation` (else shared) decides.
        default=None,
        help="Where the session edits: the workspace itself (shared), its own Git "
        "worktree and garuda/<session> branch (worktree), or a worktree only when "
        "another session is editing (auto). A worktree is not confinement. "
        "Default: garuda.yaml sessions.isolation, else shared.",
    )

    chat_parser = subparsers.add_parser("chat", help="Interactive agent session with permission prompts")
    _add_model_flags(chat_parser)
    chat_parser.add_argument("--workspace", default=".")
    chat_parser.add_argument(
        "--workspace-kind",
        choices=_UNATTACHED_KINDS,
        default="local",
    )
    chat_parser.add_argument("--docker-image", default="ubuntu:22.04")
    chat_parser.add_argument("--docker-host")
    chat_parser.add_argument("--agent", default="build")
    chat_parser.add_argument("--agent-file", metavar="PATH",
                             help="Chat with a definition file instead of a named agent")
    _add_tag_flags(chat_parser)
    chat_parser.add_argument("--agents-dir")
    chat_parser.add_argument("--mcp-config")
    chat_parser.add_argument(
        "--mode",
        choices=list(MODE_CHOICES),
        default=None,
        help="Run posture (see `garuda run --help`); defaults to interactive.",
    )
    # No default, so an unset flag stays None and the profile/preset decides. Chat
    # is the interface built around permission prompts, so not being able to pick
    # the mode here was the one place the flag was most obviously missing.
    chat_parser.add_argument(
        "--permission-mode",
        choices=["auto", "smart", "readonly", "yolo"],
        default=None,
        help="Permission posture; overrides the profile and --mode.",
    )
    chat_parser.add_argument("--json", action="store_true")
    chat_parser.add_argument("--no-stream", action="store_true", help="Disable live assistant and subagent previews in a terminal")

    serve_parser = subparsers.add_parser("serve", help="Start JSON-RPC HTTP server for IDE integrations")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=_port_arg, default=8765)
    _add_model_flags(serve_parser)
    serve_parser.add_argument("--agent", default="build")
    serve_parser.add_argument(
        "--allow-agent", action="append", metavar="NAME",
        help="An agent a request may select by name; repeatable. Without it any agent the "
        "operator's directories define may be named. A request never supplies a definition.",
    )
    serve_parser.add_argument(
        "--permission-ceiling", choices=["readonly", "smart", "auto", "yolo"], default=None,
        help="The loosest permission mode a request's agent may run with "
        "(default: that of --agent).",
    )
    serve_parser.add_argument("--workspace", default=".")
    serve_parser.add_argument(
        "--workspace-kind",
        choices=_UNATTACHED_KINDS,
        default="local",
    )
    serve_parser.add_argument("--docker-image", default="ubuntu:22.04")
    serve_parser.add_argument("--docker-host")
    serve_parser.add_argument("--agents-dir")
    serve_parser.add_argument("--mcp-config")
    serve_parser.add_argument(
        "--token",
        default=os.environ.get("GARUDA_SERVE_TOKEN"),
        help="Bearer token required on requests (or set GARUDA_SERVE_TOKEN)",
    )
    serve_parser.add_argument(
        "--max-jobs",
        type=int,
        default=4,
        help="Max concurrent jobs for submit/status/result (default 4)",
    )
    serve_parser.add_argument(
        "--model-max-concurrency",
        type=int,
        default=0,
        help="Cap concurrent model calls per provider across jobs (0 = unlimited)",
    )

    # `web`, aliased `dashboard`: the name people reach for, while the module stays
    # `interfaces/web` so it does not collide with `garuda.eval.dashboard` (the
    # markdown cost table). Both spellings must be accepted in the dispatch below.
    web_parser = subparsers.add_parser(
        "web",
        aliases=["dashboard"],
        help="Serve the local web dashboard: read past runs and talk to an agent",
    )
    # No --host: the bind address is 127.0.0.1 and not configurable. See
    # interfaces/web/http.py::BIND_HOST for why.
    web_parser.add_argument("--port", type=_port_arg, default=WEB_DEFAULT_PORT)
    web_parser.add_argument(
        "--sessions-dir", help="Read runs from here instead of the configured sessions root"
    )
    web_parser.add_argument("--agents-dir", help="Directory with custom agent YAML profiles")
    web_parser.add_argument(
        "--read-only",
        action="store_true",
        help="Show every page and change nothing. Without this the dashboard can also talk to an "
        "agent, which runs tools as you — bounded by --max-permission, which defaults to "
        "asking before anything destructive.",
    )
    # Accepted and ignored: talking to an agent is the default now. Kept so an alias or a
    # shell history entry carrying it does not fail, rather than out of any real ambiguity.
    web_parser.add_argument("--allow-run", action="store_true", help=argparse.SUPPRESS)
    web_parser.add_argument(
        "--allow-workspace",
        action="append",
        default=[],
        metavar="DIR",
        help="A directory the agent may work in; repeatable. "
        "Defaults to the current directory. Requests name these by index, never by path.",
    )
    web_parser.add_argument(
        "--max-permission",
        choices=["readonly", "smart", "auto", "yolo"],
        default=WEB_DEFAULT_MAX_PERMISSION,
        help="The loosest permission posture a browser request may ask for "
        f"(default: {WEB_DEFAULT_MAX_PERMISSION}). A request may ask for this or stricter.",
    )
    web_parser.add_argument(
        "--web-model",
        default=None,
        help="Default model for dashboard conversations (reasoning role; unset honors bindings)",
    )
    web_parser.add_argument(
        "--web-agent", default="build", help="Default agent profile for dashboard conversations"
    )
    web_parser.add_argument(
        "--allow-agent", action="append", metavar="NAME",
        help="An agent a request may select by name; repeatable. A request never supplies a "
        "definition, and every run is held to --max-permission.",
    )
    web_parser.add_argument(
        "--web-workspace-kind",
        choices=_UNATTACHED_KINDS,
        default="local",
        help=("Workspace kind for dashboard conversations (default: local); a browser "
              "request may only ask for this kind or a more confined one"),
    )
    web_parser.add_argument(
        "--no-browser", action="store_true", help="Do not open a browser automatically"
    )

    doctor_parser = subparsers.add_parser("doctor", help="Diagnose and repair local Garuda state")
    doctor_parser.add_argument("--workspace", default=".")
    doctor_parser.add_argument(
        "--runtime", action="append", default=[], metavar="ID",
        help="Also check this harness (by default only those your roles use are probed)",
    )
    doctor_parser.add_argument("--json", action="store_true")

    init_parser = subparsers.add_parser(
        "init", help="Propose a garuda.yaml (roles, or with --project the project's checks)"
    )
    init_parser.add_argument("--workspace", default=".")
    init_parser.add_argument("--project", action="store_true",
                             help="Propose the project file: checks from marker files")
    init_parser.add_argument("--model", action="append", default=[], metavar="HARNESS=ID",
                             type=_harness_model_arg,
                             help="Exact model id to use for a harness (repeatable; with "
                             "--flows, a second model for the same harness is the reviewer's)")
    init_parser.add_argument("--flows", metavar="NAME[,NAME...]",
                             help="Also propose every role and opt-in setting these packaged "
                             "flows need, with independent reviewers where possible (all: every "
                             "packaged flow)")
    init_parser.add_argument("--yes", action="store_true",
                             help="Confirm without asking (not for --project, which needs trust)")
    doctor_parser.add_argument(
        "--recover-project-ids",
        action="store_true",
        help="Rebuild session project ids after the project key was lost",
    )

    from garuda.core.sessions import session_limit_arg

    sessions_parser = subparsers.add_parser("sessions", help="List recent saved sessions")
    sessions_parser.add_argument("--limit", type=session_limit_arg, default=20,
                                 help="Most recent sessions to list; an integer >= 1 (default 20)")
    sessions_parser.add_argument("--json", action="store_true",
                                 help="The shared read model the dashboard serves, as JSON")
    sessions_sub = sessions_parser.add_subparsers(dest="sessions_command")
    sessions_merge = sessions_sub.add_parser(
        "merge",
        help="Check a worktree session's work merged into a branch and publish it "
        "as refs/garuda/integration/<session>; never changes your checkout",
    )
    sessions_merge.add_argument("session", help="Session id, unique prefix, or name")
    sessions_merge.add_argument("--into", help="Destination branch (default: current branch)")
    sessions_merge.add_argument(
        "--check",
        action="append",
        default=[],
        metavar="COMMAND",
        help="Check to run in Docker against the merged tree (repeatable; required)",
    )
    sessions_merge.add_argument(
        "--image", default="python:3.12-slim", help="Docker image for the checks"
    )
    sessions_merge.add_argument("--timeout", type=float, default=600)
    sessions_merge.add_argument("--workspace", default=".")
    sessions_show = sessions_sub.add_parser(
        "show", help="One session in full: state, queue, approvals, flow")
    sessions_show.add_argument("session", help="Session id, unique prefix, or name")
    sessions_show.add_argument("--json", action="store_true")
    sessions_show.add_argument("--workspace", default=".")
    fork_preview = sessions_sub.add_parser(
        "fork-preview", help="Validate a context fork without launching work or restoring files")
    fork_preview.add_argument("session", help="Session id, unique prefix, or name")
    fork_preview.add_argument("--at", type=int, required=True, help="Inclusive zero-based checkpoint message index")
    fork_preview.add_argument("--workspace", default=".")
    fork_preview.add_argument("--all-projects", action="store_true",
                              help="Select across projects; with latest, select the newest session anywhere")
    fork_preview.add_argument("--json", action="store_true")
    workers_cleanup = sessions_sub.add_parser(
        "cleanup-workers", help="Retire proven settled editing-worker repositories without losing changes")
    workers_cleanup.add_argument("session", help="Parent session id, unique prefix, or name")
    workers_cleanup.add_argument("--workspace", default=".")
    workers_discard = sessions_sub.add_parser(
        "discard-worker", help="Explicitly discard one proven-orphan editing-worker repository")
    workers_discard.add_argument("session", help="Parent session id, unique prefix, or name")
    workers_discard.add_argument("candidate", help="Exact editing-worker candidate id")
    workers_discard.add_argument("--workspace", default=".")
    sessions_cancel = sessions_sub.add_parser(
        "cancel", help="Stop a background session: remove it from the queue, or stop its worker"
    )
    sessions_cancel.add_argument("session", help="Session id, unique prefix, or name")
    sessions_cancel.add_argument("--workspace", default=".")
    sessions_remove = sessions_sub.add_parser(
        "remove-worktree", help="Remove a worktree session's worktree once its work is published"
    )
    sessions_remove.add_argument("session", help="Session id, unique prefix, or name")
    sessions_remove.add_argument(
        "--force", action="store_true", help="Remove even if the work was never published"
    )
    sessions_remove.add_argument("--workspace", default=".")

    worker_parser = subparsers.add_parser("__worker", help=argparse.SUPPRESS)
    worker_parser.add_argument("session")
    subparsers.add_parser("_consult-mcp", help=argparse.SUPPRESS)  # an ACP adapter launches this

    config_parser = subparsers.add_parser("config", help="The garuda.yaml configuration")
    config_sub = config_parser.add_subparsers(dest="config_command")
    config_migrate = config_sub.add_parser(
        "migrate",
        help="Preview (or --write) the user garuda.yaml that carries settings.yaml's "
        "runtimes and capacity; never removes anything",
    )
    config_migrate.add_argument("--write", action="store_true",
                                help="Write it, keeping a backup of any existing file")
    config_show = config_sub.add_parser(
        "show", help="The effective garuda.yaml and where each value came from"
    )
    config_show.add_argument("--workspace", default=".")
    config_show.add_argument("--flow", metavar="NAME",
                             help="Print one flow (packaged or yours) to copy into garuda.yaml")
    config_show.add_argument("--json", action="store_true",
                             help="Print the effective config, provenance and withheld keys as JSON "
                             "(with --flow: that flow's name, source, roles and definition)")
    config_trust = config_sub.add_parser(
        "trust",
        help="Trust this project's garuda.yaml checks and native models (exact bytes; "
        "asks in a terminal)",
    )
    config_trust.add_argument("--workspace", default=".")
    config_check = config_sub.add_parser(
        "check",
        help="Check each role and fallback before a run: model, effort and the mode its "
        "permissions select (--probe asks each external harness, without a prompt)",
    )
    config_check.add_argument("--workspace", default=".")
    config_check.add_argument("--probe", action="store_true",
                              help="Launch each external harness once, without a prompt, and check "
                              "what it offers for the role model")
    config_check.add_argument("--json", action="store_true")

    agent_parser = subparsers.add_parser("agent", help="Agent definitions")
    agent_sub = agent_parser.add_subparsers(dest="agent_command")
    agent_list = agent_sub.add_parser("list", help="Agents, where each comes from, and shadowing")
    agent_list.add_argument("--workspace", default=".")
    agent_list.add_argument("--json", action="store_true")
    agent_show = agent_sub.add_parser(
        "show", help="An agent's effective fields, each with its source (secrets redacted)")
    agent_show.add_argument("name")
    agent_show.add_argument("--workspace", default=".")
    agent_show.add_argument("--json", action="store_true")
    agent_show.add_argument("--raw", action="store_true", help="Show text unredacted (local only)")
    agent_show.add_argument("--instruction-sources", action="store_true",
                            help="Inspect instruction discovery and loading without importing configuration")
    agent_prompt = agent_sub.add_parser(
        "prompt", help="The static system prompt, section by section, with sizes and a digest")
    agent_prompt.add_argument("name")
    agent_prompt.add_argument("--workspace", default=".")
    agent_prompt.add_argument("--json", action="store_true")
    agent_prompt.add_argument("--raw", action="store_true", help="Show text unredacted (local only)")
    agent_check = agent_sub.add_parser("check", help="Every diagnostic for an agent or file")
    agent_check.add_argument("target", help="Agent name or definition file path")
    agent_check.add_argument("--workspace", default=".")
    agent_check.add_argument("--json", action="store_true")
    agent_new = agent_sub.add_parser("new", help="Write a minimal definition (never overwrites)")
    agent_new.add_argument("name")
    agent_new.add_argument("--from", dest="from_agent", default="garuda/build")
    agent_new.add_argument("--project", action="store_true",
                           help="Write it into this project's .agent/agents instead of yours")
    agent_new.add_argument("--workspace", default=".")
    agent_migrate = agent_sub.add_parser(
        "migrate", help="Preview (or --write) a legacy profile as a version 1 definition"
    )
    agent_migrate.add_argument("path")
    agent_migrate.add_argument("--write", action="store_true",
                               help="Replace the file, keeping a backup")
    agent_migrate.add_argument("--accept-tightening", action="store_true",
                               help="Write even where version 1 is stricter than the old file")
    agent_migrate.add_argument("--workspace", default=".",
                               help="The project the file is judged in (a file inside it is "
                                    "project content)")

    memory_parser = subparsers.add_parser(
        "memory", help="Review notes agents have proposed (only you accept them)")
    memory_sub = memory_parser.add_subparsers(dest="memory_command")
    memory_list = memory_sub.add_parser("list", help="Pending proposals for this project")
    memory_list.add_argument("--workspace", default=".")
    memory_list.add_argument("--json", action="store_true")
    memory_review = memory_sub.add_parser(
        "review", help="Accept, edit or reject each pending proposal (needs a terminal)")
    memory_review.add_argument("--workspace", default=".")
    memory_search = memory_sub.add_parser("search", help="Search accepted notes in this project")
    memory_search.add_argument("query")
    memory_search.add_argument("--workspace", default=".")
    memory_search.add_argument("--max-chars", type=int, default=2000,
                               help="Output character budget, 256–4000 (default 2000)")
    memory_search.add_argument("--limit", type=int, default=5,
                               help="Maximum notes, 1–10 (default 5)")

    flow_parser = subparsers.add_parser("flow", help="Run a garuda.yaml flow of role steps")
    flow_sub = flow_parser.add_subparsers(dest="flow_command")
    from garuda.interfaces import flow_new_cli

    flow_new_cli.add_parsers(flow_sub)
    flow_list = flow_sub.add_parser(
        "list", help="Flows available here: packaged, user and project, with steps and roles")
    flow_list.add_argument("--workspace", default=".")
    flow_list.add_argument("--json", action="store_true")
    flow_run = flow_sub.add_parser("run", help="Run a flow by name")
    flow_run.add_argument("name")
    flow_run.add_argument("-t", "--task", help="Task description")
    flow_run.add_argument("-f", "--file", help="Read task from file")
    flow_run.add_argument("--workspace", default=".")
    flow_run.add_argument(
        "--check", dest="checks", action="append", default=[], metavar="COMMAND",
        help="An acceptance check to run under the flow's retained workspace owner "
             "(repeatable; Linux only)",
    )
    flow_run.add_argument(
        "--isolation", choices=("shared", "worktree"), default=None,
        help="Run in your checkout (shared) or in the flow's own Git worktree from HEAD; "
             "default: the flow's `isolation`, else shared")
    flow_show = flow_sub.add_parser(
        "show", help="A flow session's steps and receipts; without an id, this project's "
                     "recent flow sessions and their state, newest first")
    flow_show.add_argument("flow_session", nargs="?", default=None,
                           help="Flow session id, unique prefix, name or 'latest'; omit it to "
                                "list recent flow sessions (find a running flow's id)")
    flow_show.add_argument("--limit", type=session_limit_arg, default=20,
                           help="Without an id: most recent flow sessions to list (default 20)")
    flow_show.add_argument("--workspace", default=".",
                           help="Project whose sessions a prefix, name or 'latest' is looked up in")
    flow_show.add_argument(
        "--json", action="store_true",
        help="Print the whole trajectory: each attempt's role, runtime, model, timings, "
             "outputs, session outcome and usage")
    flow_export = flow_sub.add_parser(
        "export", help="Write a flow's trajectory, with each step session's events, as JSONL")
    flow_export.add_argument("flow_session", help="Flow session id, unique prefix, name or 'latest'")
    flow_export.add_argument("--out", required=True, metavar="FILE",
                             help="JSONL file to write (mode 0600), or '-' for standard output")
    flow_export.add_argument("--workspace", default=".",
                             help="Project whose sessions a prefix, name or 'latest' is looked up in")
    flow_resume = flow_sub.add_parser(
        "resume", help="Continue a flow after its last receipted step (never replays one)"
    )
    flow_resume.add_argument("flow_session", help="Flow session id, unique prefix, name or 'latest'")
    flow_resume.add_argument("--workspace", default=".")
    flow_signoff = flow_sub.add_parser(
        "signoff", help="Show the artifact a flow waits on at a sign-off step, or approve or "
                        "reject it (then `garuda flow resume`)")
    flow_signoff.add_argument("flow_session", help="Flow session id, unique prefix, name or 'latest'")
    answer = flow_signoff.add_mutually_exclusive_group()
    answer.add_argument("--approve", action="store_true", help="Approve the artifact shown")
    answer.add_argument("--reject", action="store_true",
                        help="Reject it; with --note the producing step runs again with the note")
    flow_signoff.add_argument("--note", default=None,
                              help="Why it is rejected (with --reject; sent back fenced, "
                                   "as untrusted text)")
    flow_signoff.add_argument("--digest", default=None,
                              help="Answer only if the waiting artifact still has this sha256")
    flow_signoff.add_argument("--workspace", default=".",
                              help="Project whose sessions a prefix, name or 'latest' is looked up in")
    flow_rollback = flow_sub.add_parser(
        "rollback", help="Restore a stopped worktree flow's files to one of its checkpoints")
    flow_rollback.add_argument("flow_session", help="Flow session id, unique prefix, name or 'latest'")
    flow_rollback.add_argument("--to", dest="to", type=int, required=True, metavar="N",
                               help="Checkpoint number, as `garuda flow show` lists it")
    flow_rollback.add_argument("--workspace", default=".",
                               help="Project whose sessions a prefix, name or 'latest' is looked up in")

    flow_publish = flow_sub.add_parser(
        "publish", help="Push an approved worktree flow's branch and open a pull request with "
                        "gh (off unless publish.enabled in your settings.yaml)")
    flow_publish.add_argument("flow_session", help="Flow session id, unique prefix, name or 'latest'")
    flow_publish.add_argument("--yes", action="store_true",
                              help="Push without asking (the plan is still printed)")
    flow_publish.add_argument("--title", default=None, help="Pull request title")
    flow_publish.add_argument("--base", default=None,
                              help="Branch to open the pull request into (default: the "
                                   "checkout's current branch)")
    flow_publish.add_argument("--workspace", default=".",
                              help="Project whose sessions a prefix, name or 'latest' is looked up in")
    flow_follow = flow_sub.add_parser(
        "follow", help="Watch a published flow's pull request; a failing required check or a "
                       "comment from an allowed author starts a reviewed round")
    flow_follow.add_argument("flow_session", help="Flow session id, unique prefix, name or 'latest'")
    flow_follow.add_argument("--once", action="store_true",
                             help="Poll once (running at most one round) and exit")
    flow_follow.add_argument("--workspace", default=".",
                             help="Project whose sessions a prefix, name or 'latest' is looked up in")

    recovery_parser = subparsers.add_parser(
        "recovery", help="Automatically continue Codex flows after a quota reset")
    recovery_sub = recovery_parser.add_subparsers(dest="recovery_command")
    for command, help_text in (
        ("enable", "Install hourly quota recovery in your user crontab"),
        ("disable", "Disable automatic dispatch and remove its hourly cron entry"),
        ("status", "Show the schedule and saved flow continuations"),
        ("tick", "Check quota and continue at most one eligible flow"),
        ("cancel", "Cancel a waiting continuation"),
    ):
        command_parser = recovery_sub.add_parser(command, help=help_text)
        command_parser.add_argument("--root", help="Private recovery store (operator override)")
        if command == "enable":
            command_parser.add_argument(
                "--backend", choices=("cron", "launchd"), default="cron",
                help="Scheduler backend (launchd is opt-in and requires macOS)")
        if command == "cancel":
            command_parser.add_argument("flow_session")

    from garuda.interfaces import triggers_cli

    triggers_cli.add_parser(subparsers)

    notify_parser = subparsers.add_parser(
        "notify", help="Flow notifications set by `notify` in your settings.yaml")
    notify_sub = notify_parser.add_subparsers(dest="notify_command")
    notify_sub.add_parser("test", help="Send a notify.test event to every configured sink")

    approvals_parser = subparsers.add_parser(
        "approvals", help="List or answer a running session's parked approvals"
    )
    approvals_sub = approvals_parser.add_subparsers(dest="approvals_command")
    approvals_list = approvals_sub.add_parser("list", help="Parked approvals of a session")
    approvals_list.add_argument("session", help="Session id, unique prefix, or name")
    approvals_list.add_argument("--workspace", default=".")
    approvals_list.add_argument("--json", action="store_true", help="Print pending request records")
    approvals_answer = approvals_sub.add_parser(
        "answer", help="Answer one parked approval (bound to that exact request)"
    )
    approvals_answer.add_argument("session", help="Session id, unique prefix, or name")
    approvals_answer.add_argument("approval_id")
    decision = approvals_answer.add_mutually_exclusive_group(required=True)
    decision.add_argument("--allow", action="store_true")
    decision.add_argument("--deny", action="store_true")
    approvals_answer.add_argument("--workspace", default=".")
    approvals_answer.add_argument(
        "--digest", help="Refuse unless the pending request has this digest (from `approvals list`)")

    mcp_parser = subparsers.add_parser("mcp", help="Inspect MCP server configuration")
    mcp_sub = mcp_parser.add_subparsers(dest="mcp_command")
    mcp_list = mcp_sub.add_parser(
        "list", help="Show resolved MCP config path(s) and the tools each server exposes"
    )
    mcp_list.add_argument("--workspace", default=".")
    mcp_list.add_argument(
        "--mcp-config", help="Explicit config path (skips auto-discovery/merge)"
    )
    mcp_list.add_argument(
        "--no-connect",
        action="store_true",
        help="Only show configured servers; do not connect to enumerate tools",
    )
    mcp_trust = mcp_sub.add_parser(
        "trust",
        help="Review and trust MCP servers that this project's own config defines",
    )
    mcp_trust.add_argument("names", nargs="*", help="Server names (default: every untrusted one)")
    mcp_trust.add_argument("--workspace", default=".")
    mcp_trust.add_argument(
        "--mcp-config",
        help="A project config file to review instead of the discovered ones "
        "(for example one a project profile names)",
    )
    mcp_trust.add_argument(
        "--yes",
        action="store_true",
        help="Trust the listed servers without asking (you have reviewed them)",
    )

    lsp_parser = subparsers.add_parser(
        "lsp", help="Inspect trusted language-server configuration (starts nothing)")
    lsp_sub = lsp_parser.add_subparsers(dest="lsp_command")
    lsp_list = lsp_sub.add_parser(
        "list", help="Show configured language servers, where each command resolves, "
        "and ignored project entries")
    lsp_list.add_argument("--workspace", default=".")

    recipe_parser = subparsers.add_parser("recipe", help="Run YAML workflow recipes")
    recipe_sub = recipe_parser.add_subparsers(dest="recipe_command")
    recipe_run = recipe_sub.add_parser("run", help="Execute a recipe file")
    recipe_run.add_argument("recipe", help="Path to recipe YAML")
    _add_model_flags(recipe_run)
    recipe_run.add_argument("--workspace", default=".")
    recipe_run.add_argument(
        "--workspace-kind",
        choices=_UNATTACHED_KINDS,
        default="local",
    )
    recipe_run.add_argument("--docker-image", default="ubuntu:22.04")
    recipe_run.add_argument("--docker-host")
    recipe_run.add_argument("--agents-dir")
    recipe_run.add_argument("--mcp-config")
    recipe_run.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Recipe parameter (repeatable)",
    )

    eval_parser = subparsers.add_parser("eval", help="Build and inspect evaluation evidence")
    eval_sub = eval_parser.add_subparsers(dest="eval_command")
    dual_model = eval_sub.add_parser(
        "dual-model", help="Build paired evidence from completed native sessions"
    )
    dual_sub = dual_model.add_subparsers(dest="dual_model_command")
    dual_report = dual_sub.add_parser(
        "report", help="Write a reproducible paired-trial report without running providers"
    )
    dual_report.add_argument(
        "--baseline", action="append", default=[], metavar="TASK=SESSION", help="Baseline trial"
    )
    dual_report.add_argument(
        "--candidate", action="append", default=[], metavar="TASK=SESSION", help="Candidate trial"
    )
    dual_report.add_argument(
        "--sessions-dir", help="Root containing persisted Garuda session directories"
    )
    dual_report.add_argument(
        "--task-mix", required=True, help="JSON manifest assigning every task to a mix category"
    )
    dual_report.add_argument(
        "--model-version",
        action="append",
        default=[],
        metavar="ROLE=VERSION",
        help="Pinned model version provenance (repeatable; reasoning required)",
    )
    dual_report.add_argument("--price-source", required=True, help="Provider invoice or pinned price source")
    dual_report.add_argument("--prompt-revision", required=True, help="Pinned prompt revision identifier")
    dual_report.add_argument("--evidence-scores", help="Optional JSON independent quality scores")
    dual_report.add_argument("--output", required=True, help="Destination JSON report")
    dual_report.add_argument("--overwrite", action="store_true", help="Replace an existing report")
    dual_report.add_argument(
        "--require-passing-gates",
        action="store_true",
        help="Exit nonzero after writing if release gates do not pass",
    )

    runtime_parser = subparsers.add_parser("runtime", help="Select and inspect runtimes")
    runtime_sub = runtime_parser.add_subparsers(dest="runtime_command")
    runtime_list = runtime_sub.add_parser("list", help="List configured runtimes")
    runtime_list.add_argument("--json", action="store_true", help="Print JSON health records")
    runtime_list.add_argument(
        "--workspace", default=".", help="Workspace whose project runtime refs apply"
    )
    runtime_inspect = runtime_sub.add_parser("inspect", help="Inspect one runtime")
    runtime_inspect.add_argument("runtime_id", help="Runtime id or alias")
    runtime_inspect.add_argument("--json", action="store_true", help="Print JSON health record")
    runtime_inspect.add_argument(
        "--workspace", default=".", help="Workspace whose project runtime refs apply"
    )
    runtime_handoff = runtime_sub.add_parser("handoff", help="Preview or execute a handoff")
    runtime_handoff.add_argument("--session", required=True, help="Source session id")
    runtime_handoff.add_argument("--to", required=True, help="Target runtime id")
    runtime_handoff.add_argument(
        "--workspace",
        default=None,
        help="Workspace root (default: the session's recorded workspace)",
    )
    runtime_handoff.add_argument(
        "--confirm",
        action="store_true",
        help="Execute the handoff transaction. Without it, only a preview prints.",
    )
    runtime_resume = runtime_sub.add_parser("resume", help="Resume a persisted session")
    runtime_resume.add_argument("--session", required=True, help="Session id to resume")
    runtime_resume.add_argument("-t", "--task", required=True, help="Continuation task")
    runtime_resume.add_argument("--workspace", default=".", help="Workspace root")
    runtime_resume.add_argument("--agent", default="build", help="Agent profile")
    _add_model_flags(runtime_resume)
    runtime_recover = runtime_sub.add_parser("recover", help="Classify and recover a session")
    runtime_recover.add_argument("--session", required=True, help="Session id")
    runtime_recover.add_argument("--json", action="store_true", help="Print JSON report")
    runtime_reclaim = runtime_sub.add_parser(
        "reclaim", help="Return a handed-off session whose target stopped to native"
    )
    runtime_reclaim.add_argument("--session", required=True, help="Session id")
    runtime_install = runtime_sub.add_parser(
        "install", help="Install and pin a harness version (needs harnesses.managed_versions)"
    )
    runtime_install.add_argument("runtime_id", help="Harness id (claude, codex, ...) or codex-cli")
    runtime_install.add_argument("version", help="Exact version, for example 0.110.1")
    runtime_install.add_argument("--package", help="npm package, for a harness Garuda has none for")
    runtime_install.add_argument(
        "--workspace", default=".", help="Workspace whose project runtime refs apply"
    )
    runtime_support = runtime_sub.add_parser("support", help="Print a redacted support bundle")
    runtime_support.add_argument("--session", required=True, help="Session id")
    runtime_support.add_argument(
        "--select",
        help="Comma-separated diagnostic categories: causes,identities,workspace,approvals,review,acceptance",
    )
    support_mode = runtime_support.add_mutually_exclusive_group()
    support_mode.add_argument("--preview", action="store_true", help="Preview selected diagnostic JSON")
    support_mode.add_argument("--capture", action="store_true", help="Capture a confirmed selected preview")
    support_mode.add_argument("--export", action="store_true", help="Export selected diagnostic JSON")
    runtime_support.add_argument(
        "--confirm-digest", help="Exact digest returned by --preview; required by --capture"
    )

    # argparse renders SUPPRESS literally for subparser help. Keep the parsers
    # addressable by Garuda's subprocesses while limiting discovery to public commands.
    hidden = {action.dest for action in subparsers._choices_actions if action.help == argparse.SUPPRESS}
    subparsers.metavar = "{" + ",".join(name for name in subparsers.choices if name not in hidden) + "}"
    return parser


def _parse_params(pairs: list[str]) -> dict[str, str]:
    params: dict[str, str] = {}
    for item in pairs:
        if "=" not in item:
            raise ValueError(f"Invalid --param (expected KEY=VALUE): {item}")
        key, value = item.split("=", 1)
        params[key.strip()] = value.strip()
    return params


def run_doctor(args) -> int:
    """`garuda doctor`: the C.4 report, or `--recover-project-ids`."""
    import sys

    if not args.recover_project_ids:
        return run_doctor_report(args)
    from garuda.core.project_recovery import RecoveryRefused, recover_project_ids
    from garuda.core.sessions import SessionStore

    try:
        report = recover_project_ids(SessionStore().root)
    except RecoveryRefused as exc:
        print(f"Error: recovery refused: {exc}", file=sys.stderr)
        return 2
    if report.noop:
        print("The project key is present; there is nothing to recover.")
        return 0
    print(f"Recovered {len(report.mapped)} project(s); updated {report.sessions_updated} session(s).")
    if report.unmapped:
        print(
            f"{len(report.unmapped)} project(s) could not be verified (moved, replaced or "
            "missing) and keep their old ids; their sessions still resolve by full id."
        )
    return 0


def run_doctor_report(args) -> int:
    import json

    from garuda.interfaces.onboarding import doctor_report

    report = doctor_report(getattr(args, "workspace", "."), runtimes=getattr(args, "runtime", []))
    if getattr(args, "json", False):
        print(json.dumps([d.to_dict() for d in report], indent=2))
    else:
        for item in report:
            print(item.render())
    return 1 if any(d.level == "error" for d in report) else 0


def _interactive() -> bool:
    import sys

    try:
        return sys.stdin.isatty() and sys.stderr.isatty()
    except (AttributeError, ValueError):
        return False


def _confirmed(prompt: str, *, yes: bool) -> bool:
    import sys

    if yes:
        return True
    if not _interactive():
        return False
    print(f"{prompt} [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        return input().strip().lower() in ("y", "yes")
    except EOFError:
        return False


def run_init(args) -> int:
    """`garuda init [--project | --flows NAME,...]`: propose, then write only after confirmation."""
    import sys

    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.config import garuda_yaml as gy
    from garuda.config import project_trust as pt
    from garuda.interfaces.onboarding import init_proposal, project_proposal, write_file

    text = None
    if args.flows is not None and args.project:
        print("Error: init.flows_project: --flows proposes roles and settings for your user "
              "garuda.yaml; the settings it turns on are user-only, so it does not apply to "
              "--project", file=sys.stderr)
        return 2
    if args.project:
        doc, lines = project_proposal(args.workspace)
        target = gy.project_path(args.workspace)
    else:
        from garuda.acp.catalog import RuntimeSettingsError
        from garuda.interfaces.onboarding import available_harnesses
        from garuda.runtime.registry import RegistryError

        models = dict(m.split("=", 1) for m in args.model)
        flows = None
        if args.flows is not None:
            from garuda.interfaces.onboarding import FlowsRefused, parse_flows

            try:
                flows = parse_flows(args.flows)
            except FlowsRefused as exc:
                print(f"Error: {exc.code}: {exc}", file=sys.stderr)
                return 2
            model_lists: dict[str, list[str]] = {}
            for value in args.model:
                harness, model = value.split("=", 1)
                if model not in model_lists.setdefault(harness, []):
                    model_lists[harness].append(model)
            extra = sorted(h for h, ids in model_lists.items() if len(ids) > 2)
            if extra:
                print(f"Error: init.model_unused: --model names more than two models for "
                      f"{', '.join(extra)}; init uses one for the roles and a second for the "
                      "reviewer", file=sys.stderr)
                return 2
        try:  # an unreadable settings.yaml is a refusal, as for `garuda run`
            catalog = prepare_runtime_catalog(args.workspace)
        except (RegistryError, RuntimeSettingsError) as exc:
            return _print_runtime_refusal(exc)
        found = available_harnesses(catalog)
        # With no harness found every role runs on the native loop, so
        # `--model native=...` is the one name that is used then.
        unused = sorted(set(models) - (set(found) or {"native"}))
        if unused:
            # Silently dropping a typo'd harness would write roles on the
            # harness default model the user meant to replace.
            print(f"Error: init.model_unused: --model names {', '.join(unused)}, not a harness "
                  f"init found (found: {', '.join(found) or 'none, so only native'})", file=sys.stderr)
            return 2
        try:  # the current file says whether a confinement image is configured
            existing = gy.load_file(gy.user_path())
        except gy.GarudaConfigError:
            existing = None
        if flows is None:
            doc, lines = init_proposal(catalog, models=models, existing=existing)
        else:
            from garuda.interfaces.onboarding import FlowsRefused, flows_proposal

            try:
                doc, lines, text = flows_proposal(catalog, flows, models=model_lists,
                                                  existing=existing)
            except FlowsRefused as exc:
                print(f"Error: {exc.code}: {exc}", file=sys.stderr)
                return 2
        used = sorted({role.get("harness") for role in (doc.get("roles") or {}).values()} - {None})
        idle = sorted(set(models) - set(used))
        if idle:
            # Found but given no role (every role is on Claude when it is installed).
            print(f"Error: init.model_unused: --model names {', '.join(idle)}, which no proposed "
                  f"role uses (roles use: {', '.join(used)})", file=sys.stderr)
            return 2
        if flows is not None:
            chosen = {(r["harness"], r.get("model_id")) for r in doc["roles"].values()}
            unchosen = sorted(f"{h}={ids[1]}" for h, ids in model_lists.items()
                              if len(ids) > 1 and (h, ids[1]) not in chosen)
            if unchosen:
                print(f"Error: init.model_unused: --model names a second model ({', '.join(unchosen)}), "
                      "which no proposed role uses: it is the reviewer's only when a chosen flow "
                      "needs an independent reviewer on that harness", file=sys.stderr)
                return 2
        target = gy.user_path()
    text = text if text is not None else gy.dump(doc)
    print(f"[garuda] proposed {target}:")
    for line in lines or ["nothing detected"]:
        print(f"  {line}")
    print(text.rstrip())
    # Without a terminal nothing can be confirmed, so nothing is written: that
    # is a failure, not a decline. A "no" typed in a terminal still exits 0.
    if args.project:
        if not _interactive():
            print("Error: config.trust_requires_terminal: not written; writing a project "
                  "file creates trust, which needs a yes in a terminal (--yes does not "
                  "apply to --project)", file=sys.stderr)
            return 2
        if not _confirmed("Write it and trust exactly these bytes?", yes=False):
            print("[garuda] not written")
            return 0
    elif not args.yes and not _interactive():
        print("Error: init.requires_confirmation: not written; no terminal to confirm in. "
              "Pass --yes to write it without asking", file=sys.stderr)
        return 2
    elif not _confirmed("Write it?", yes=args.yes):
        print("[garuda] not written")
        return 0
    backup = write_file(target, text)
    if backup is not None:
        print(f"[garuda] backed up the old file to {backup}")
    if args.project:
        project = pt.read_project_file(args.workspace)
        if project is None or project.data != text.encode():
            print("Error: the project file changed while it was written; not trusted",
                  file=sys.stderr)
            return 2
        pt.grant(project)
        print(f"[garuda] wrote and trusted {target}")
    else:
        print(f"[garuda] wrote {target}")
        print("[garuda] next: `garuda doctor` checks the harnesses these roles use; then "
              "`garuda run -t \"<task>\"` runs the default role")
    return 0


def run_sessions(args) -> int:
    from garuda.core.sessions import SessionStore

    if getattr(args, "sessions_command", None) == "fork-preview":
        import json
        import os
        import sys

        from garuda.core.project_identity import ProjectIdentityError
        from garuda.core.session_fork import preview_context_fork

        try:
            preview = preview_context_fork(
                SessionStore(), args.session, args.at, workspace=os.path.realpath(args.workspace),
                all_projects=args.all_projects,
            )
        except (ProjectIdentityError, OSError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(preview, indent=2))
        else:
            print(f"Context fork: {preview['forked_from']} through message {preview['fork_at']} "
                  f"(requested {preview['fork_requested_at']})")
            if preview["fork_adjustment"]:
                print(f"Adjustment: {preview['fork_adjustment']}")
            print(f"Retained messages: {preview['retained_messages']}")
            print("Context rewind only; files and processes are unchanged. Inherited evidence is stale.")
            print(f"Admission: {preview['admission']}")
            print(f"Artifact inheritance: {preview['artifact_inheritance']}")
            print(f"Source SHA-256: {preview['source_digest']}")
        return 0

    if getattr(args, "sessions_command", None) in {"cleanup-workers", "discard-worker"}:
        return run_sessions_workers(args)
    if getattr(args, "sessions_command", None) == "cancel":
        return run_sessions_cancel(args)
    if getattr(args, "sessions_command", None) in ("merge", "remove-worktree"):
        return run_sessions_merge(args)
    import json as _json

    from garuda.core import read_model
    from garuda.runtime.queue import QueueStore

    store = SessionStore()
    try:
        queue = QueueStore()
    except Exception:
        queue = None
    if getattr(args, "sessions_command", None) == "show":
        import os
        import sys

        try:
            session_id = store.resolve(args.session, workspace=os.path.realpath(args.workspace))
            row = read_model.session(store, session_id, queue=queue)
        except (OSError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(_json.dumps(row, indent=2, default=str))
        else:
            from garuda.consult.view import shown_line
            from garuda.observability.usage import reported_usage_line

            consults = row.get("consults") or {}
            shown = {**row, "consults": shown_line(consults.get("line"), consults.get("exposure")),
                     "acp_session": read_model.offered_acp_session(row.get("acp_session"))}
            if shown.get("trace_detail") is None:
                shown["trace_detail"] = "unknown (not recorded)"
            reported = shown.pop("reported_usage", None)
            steps_reported = shown.pop("step_reported_usage", None)
            if reported:
                for key in ("usage", "cost"):
                    if shown.get(key) == "unknown":
                        shown[key] = "unknown (not metered by Garuda; see Reported usage)"
            from garuda.interfaces.text_fields import render_fields

            print(render_fields({k: v for k, v in shown.items() if k != "spend"}))
            if reported:
                print(f"Reported usage: {reported_usage_line(reported)}")
            if steps_reported is not None:
                from garuda.flows.trajectory import steps_reported_usage_line

                print(f"Step sessions' reported usage: {steps_reported_usage_line(steps_reported)}")
            from garuda.core.approval_outcome import approval_summary_line

            if (denied := approval_summary_line(row.get("approval_summary"))) is not None:
                print(f"Approvals: {denied}")
            spend = row["spend"]
            if spend is None:
                print("Spend: not recorded")
            elif spend["state"] == "unreadable":
                print("Spend: unreadable (unknown)")
            else:
                token_cap = spend["max_tokens"] if spend["max_tokens"] is not None else "none"
                dollar_cap = spend["max_cost_usd"] if spend["max_cost_usd"] is not None else "none"
                cost = (f"unknown; known settled USD (lower bound): {spend['settled_cost_usd']}"
                        if spend["cost_status"] == "unknown" else f"settled USD: {spend['settled_cost_usd']}")
                print(f"Spend: {spend['scope']}; caps: tokens={token_cap}, USD={dollar_cap}; "
                      f"settled tokens: {spend['settled_tokens']}; reserved tokens: {spend['reserved_tokens']}; "
                      f"cost: {cost}")
                print("  " + "; ".join(f"{k}: {spend[k]}" for k in (
                    "cost_unknown_calls", "prior_spend_unknown", "interrupted_calls", "unknown_outcome_calls",
                    "unreported_failed_attempts", "estimated_token_calls", "refused")))
                if spend["inherited"] is not None:
                    inherited = spend["inherited"]
                    tokens = inherited.get("inherited_tokens")
                    print(f"  inherited: {inherited['source']}; tokens: "
                          f"{tokens if tokens is not None else 'unknown'}")
        return 0
    # A damaged record (a meta.json that is not an object, an unreadable file, a field the
    # row cannot be built from) is left out and counted, as the dashboard's lists do.
    unreadable: list[str] = []
    rows = read_model.sessions(store, limit=args.limit, queue=queue, unreadable=unreadable)
    skipped = sorted(set(unreadable))
    if getattr(args, "json", False):
        print(_json.dumps({"sessions": rows, "unreadable_sessions": {
            "count": len(skipped), "ids": [name[:128] for name in skipped[:50]]}},
            indent=2, default=str))
        return 0
    if skipped:
        import sys

        shown = ", ".join(_visible(name[:128]) for name in skipped[:10])
        more = f" and {len(skipped) - 10} more" if len(skipped) > 10 else ""
        print(f"{len(skipped)} session(s) could not be read and are not listed: {shown}{more}",
              file=sys.stderr)
    if not rows:
        print("No saved sessions.")
        return 0
    print(f"{'ID':<10} {'NAME':<24} {'STATE':<10} {'QUEUE':<8} {'UPDATED':<32} TASK")
    for row in rows:
        task = _visible(" ".join((row.get("task") or "").split()))
        if len(task) > 60:
            task = task[:57] + "..."
        queue_cell = (f"#{row['queue']['position']}" if (row["queue"] or {}).get("state") == "queued"
                      else "-")
        print(
            f"{row['session_id'][:8]:<10} "
            f"{_visible((row.get('name') or '-')[:24]):<24} "
            f"{row['label']:<10} "
            f"{queue_cell:<8} "
            f"{row.get('updated_at') or '':<32} "
            f"{task}"
        )
    return 0


def run_config_trust(args) -> int:
    """`garuda config trust`: an interactive, hash-bound grant (C.2)."""
    import sys

    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.config import project_trust as pt
    from garuda.config.garuda_yaml import load_text
    from garuda.model.config import ConfigError

    try:
        if not (sys.stdin.isatty() and sys.stderr.isatty()):
            print("Error: config.trust_requires_terminal: trust is granted interactively; "
                  "a headless run cannot create it", file=sys.stderr)
            return 2
    except (AttributeError, ValueError):
        return 2
    try:
        project = pt.read_project_file(args.workspace)
        if project is None:
            print("No garuda.yaml in this project.")
            return 0
        doc = load_text(project.data.decode("utf-8"), source=str(project.path))
        registry = prepare_runtime_catalog(args.workspace).registry
        paths = pt.needs_trust(doc, registry=registry)
    except (ConfigError, UnicodeDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if not paths:
        print(f"[garuda] {project.path} asks for nothing that needs trust")
        return 0
    if pt.is_trusted(project):
        print(f"[garuda] {project.path} is already trusted as it is now")
        return 0
    print(f"[garuda] {project.path} (sha256 {project.digest[:16]}) would run:", file=sys.stderr)
    for check in doc.get("checks", []):
        run = check["run"] if isinstance(check["run"], str) else " ".join(check["run"])
        print(f"  check: {run}" + (f"  (in {check['cwd']})" if check.get("cwd") else ""),
              file=sys.stderr)
    for name, flow in doc.get("flows", {}).items():
        for i, step in enumerate(flow.get("steps", [])):
            if f"flows.{name}.steps[{i}].check" in paths:
                run = step["check"]["run"]
                run = run if isinstance(run, str) else " ".join(run)
                print(f"  check step in flow {name}: {run}", file=sys.stderr)
    for name, role in doc.get("roles", {}).items():
        if f"roles.{name}.model_id" in paths:
            print(f"  native model for role {name}: {role['model_id']}", file=sys.stderr)
    print("Trust exactly this file? Any later change needs trust again. [y/N] ", end="",
          file=sys.stderr, flush=True)
    try:
        answer = input().strip().lower()
    except EOFError:
        answer = ""
    if answer not in ("y", "yes"):
        print("[garuda] not trusted")
        return 1
    pt.grant(project)
    print(f"[garuda] trusted {project.path} at sha256 {project.digest[:16]}")
    return 0


def run_config(args) -> int:
    """`garuda config migrate [--write]` (C.1), `garuda config trust` (C.2) and
    `garuda config check` (#714)."""
    import datetime as _dt
    import sys

    if args.config_command == "trust":
        return run_config_trust(args)
    if args.config_command == "check":
        from garuda.interfaces.config_check import run as run_config_check

        return run_config_check(args)
    if args.config_command == "show":
        from garuda.config.garuda_yaml import GarudaConfigError
        from garuda.interfaces.onboarding import config_show

        try:
            if getattr(args, "flow", None):
                from garuda.config.garuda_yaml import load_effective
                from garuda.flows import packaged

                try:
                    resolved = load_effective(args.workspace)
                    if getattr(args, "json", False):
                        import json

                        print(json.dumps(packaged.shown(args.flow, resolved), indent=2,
                                         default=str))
                    else:
                        print(packaged.show(args.flow, resolved))
                except KeyError:
                    print(f"Error: flow.unknown: no flow named {args.flow!r}", file=sys.stderr)
                    return 2
                return 0
            if getattr(args, "json", False):
                import json

                from garuda.interfaces.onboarding import config_show_json

                print(json.dumps(config_show_json(args.workspace), indent=2, default=str))
                return 0
            print("\n".join(config_show(args.workspace)))
        except GarudaConfigError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        return 0

    from garuda.acp.catalog import RuntimeSettingsError, load_trusted_runtime_settings
    from garuda.config import garuda_yaml as gy

    target = gy.user_path()
    try:
        # The strict loader: settings.yaml that cannot be read is a refusal,
        # not an empty file to migrate from.
        try:
            settings = dict(load_trusted_runtime_settings())
        except RuntimeSettingsError as exc:
            raise gy.GarudaConfigError("config.invalid", "settings.yaml", str(exc)) from exc
        existing = gy.load_file(target)
        proposed = gy.migrate(settings, existing)
    except gy.GarudaConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    changes = gy.semantic_diff(existing, proposed)
    if not changes:
        print(f"[garuda] {target} already carries everything settings.yaml says; nothing to do")
        return 0
    print(f"[garuda] {'writing' if args.write else 'would write'} {target}:")
    for line in changes:
        print(f"  {line}")
    if not args.write:
        print("[garuda] preview only; run with --write to apply (settings.yaml is not changed)")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = target.with_name(f"garuda.yaml.bak-{stamp}")
        backup.write_bytes(target.read_bytes())
        print(f"[garuda] backed up the old file to {backup}")
    tmp = target.with_name(f".garuda.yaml.{os.getpid()}.tmp")
    tmp.write_text(gy.dump(proposed), encoding="utf-8")
    os.replace(tmp, target)
    return 0


def task_text(args) -> str | None:
    """The task from ``-t`` or ``-f`` (the file wins), or ``None`` when it is
    empty or only whitespace: such a task is refused before any agent starts."""
    task = getattr(args, "task", None)
    if getattr(args, "file", None):
        try:
            task = Path(args.file).read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            # Raised as the OSError every caller already reports as
            # ``task.file_unreadable``, not a ValueError traceback.
            raise OSError(f"{args.file} is not UTF-8 text ({exc.reason})") from exc
    return task if task and task.strip() else None


TASK_REQUIRED = "task.missing: provide -t/--task or -f/--file"


def check_garuda_config(args):
    """Validate garuda.yaml layering before anything starts (C.1); raises on
    refusal. Returns the effective configuration, or ``None`` without one."""
    import sys

    from garuda.config.garuda_yaml import load_effective

    model = getattr(args, "model", None) or getattr(args, "reasoning_model", None)
    resolved = load_effective(getattr(args, "workspace", "."),
                              cli_role=getattr(args, "role", None),
                              cli_runtime=getattr(args, "runtime", None), cli_model=model,
                              cli_checks=getattr(args, "checks", None) or (),
                              # --as names the continuation's runtime: skip defaults.role (#654)
                              default_role=not getattr(args, "as_runtime", None))
    if resolved is not None and resolved.withheld:
        print("[garuda] config.project_untrusted: this project's garuda.yaml is not trusted "
              f"as it is now; ignoring {', '.join(resolved.withheld)} "
              "(review it with `garuda config trust`)", file=sys.stderr)
    return resolved


#: Where an omitted ``garuda run --isolation`` comes from.
ISOLATION_SETTING = "garuda.yaml sessions.isolation"


def apply_isolation_default(args, resolved) -> None:
    """Fill an omitted ``--isolation`` from garuda.yaml ``sessions.isolation``.

    An explicit flag wins; without either the run is ``shared``. A resumed
    session keeps the workspace it ran in, so the setting is not a request to
    move it: ``--resume`` takes no default. When the value came from garuda.yaml,
    ``args.isolation_source`` says so, and a refusal the flag would get names
    the setting instead (no leading underscore: a queued ``--bg`` run freezes it
    with the rest of its arguments).
    """
    if getattr(args, "isolation", None) is not None:
        return
    configured = None
    if resolved is not None and not getattr(args, "resume", None):
        configured = (resolved.config.get("sessions") or {}).get("isolation")
    args.isolation = configured or "shared"
    if args.isolation != "shared":
        args.isolation_source = ISOLATION_SETTING


def isolation_refusal(args, message: str) -> str:
    """``message``, naming garuda.yaml when the run's isolation came from it."""
    if getattr(args, "isolation_source", None) is None or args.isolation == "shared":
        return message
    return (f"{message} (isolation {args.isolation} comes from {args.isolation_source}; "
            "pass --isolation shared for this run)")


def _require_in_place(args) -> None:
    from garuda.config.garuda_yaml import GarudaConfigError

    if getattr(args, "isolation", None) in (None, "shared"):
        return
    if getattr(args, "isolation_source", None) is not None:
        raise GarudaConfigError(
            "config.conflict", "sessions.isolation",
            f"a no-edits run is checked in place, but {ISOLATION_SETTING} is "
            f"{args.isolation}; pass --isolation shared for this run")
    raise GarudaConfigError("config.conflict", "--isolation",
                            "a no-edits run is checked in place; drop --isolation")


def _no_edits_requested(args) -> bool:
    plan = getattr(args, "_role_plan", None)
    return bool(getattr(args, "no_edits", False) or (plan and plan.write_policy == "no-edits"))


def _finish_no_edits(args, guard, session_id: str | None):
    """Compare the workspace after a no-edits run and record what was found (C.10)."""
    import sys

    from garuda.core.sessions import SessionStore

    result = guard.check()
    if session_id:
        try:
            (getattr(args, "_store", None) or SessionStore()).update_meta(session_id, {"no_edits": result.record(),
                                                    "outputs_withheld": not result.unchanged})
        except Exception:
            pass
    print(f"[garuda] {result.summary()}", file=sys.stderr)
    for path in result.changed[:20]:
        print(f"  changed: {path}", file=sys.stderr)
    return result


def _accept_session(args, session_id: str | None) -> None:
    """Run the acceptance checks for a finished session and say what they found (C.5)."""
    import sys

    from garuda.core.acceptance import accept, checks_with_authority
    from garuda.core.sessions import SessionStore

    if not session_id:
        return
    store = getattr(args, "_store", None) or SessionStore()
    try:
        workspace = store.load_meta(session_id).get("workspace") or args.workspace
    except Exception:
        return
    from garuda.config.garuda_yaml import check_limits

    resolved = getattr(args, "_config", None)
    checks = checks_with_authority(resolved)
    verification = accept(store, session_id, workspace, checks,
                          timeout=check_limits(resolved)["timeout_sec"])
    out = sys.stderr if getattr(args, "json", False) else sys.stdout
    if checks:
        print(f"[garuda] verification: {verification['status']}"
              + (f" ({verification['authority']})" if verification.get("authority") else "")
              + (f" [{verification['code']}]" if verification.get("code") else ""), file=out)
        try:
            receipts = store.load_meta(session_id).get("acceptance_receipts") or []
        except Exception:
            receipts = []
        for receipt in receipts:  # a check that never ran says why (e.g. no Docker)
            if isinstance(receipt, dict) and receipt.get("status") == "refused":
                code = f"{receipt['code']}: " if receipt.get("code") else ""
                print(f"[garuda] check refused: {code}{receipt.get('reason', '')}", file=out)


def _save_external_trajectory(args, session_id: str) -> None:
    """An external harness's trajectory is the trail Garuda recorded of it: event kinds,
    turns and request digests, never the harness's own messages. A failed copy is
    reported, not raised: the run itself is already over."""
    import shutil
    import sys

    from garuda.core.sessions import SessionStore
    from garuda.observability import event_log

    # A size-rotated trail is several files; the saved trajectory is all of them, in order.
    parts = event_log.part_paths((getattr(args, "_store", None) or SessionStore()).session_dir(
        session_id))
    try:
        if parts:
            with open(args.trajectory, "wb") as out:
                for part in parts:
                    with part.open("rb") as source:
                        shutil.copyfileobj(source, out)
    except OSError as exc:
        print(f"[garuda] trajectory not saved to {args.trajectory}: {exc.strerror or exc}",
              file=sys.stderr)


def _apply_role(args, resolved, catalog):
    """Turn the selected role into the run's runtime, model, effort and
    permissions (C.3); returns the plan, or ``None`` without a role."""
    import sys

    from garuda.config.garuda_yaml import PERMISSIONS
    from garuda.runtime.roles import RoleRefused, acp_permission, harness_mode, plan_role

    plan = plan_role(resolved, catalog) if resolved is not None else None
    requested_mode = getattr(args, "harness_mode", None)
    if plan is None:
        if requested_mode:
            raise RoleRefused("role.mode_needs_role",
                              "--harness-mode applies to a role; select one with --role")
        return None
    continuation = getattr(args, "as_runtime", None)
    target = None
    if continuation and getattr(args, "resume", None):
        # With --as, only an explicit --role yields a plan (#654); it must name a role on the
        # continuation's harness, or the banner, meta and options would describe another one.
        target = catalog.registry.get(continuation).runtime_id
        if target != plan.runtime_id:
            raise RoleRefused("config.conflict",
                              f"--as {target} contradicts role {plan.role} ({plan.runtime_id}); "
                              "drop --role or name a role on that harness")
    if requested_mode:
        from dataclasses import replace

        plan = replace(plan, harness_mode=requested_mode)
    from garuda.agents.fallbacks import choose

    workspace_kind = getattr(args, "workspace_kind", "local")
    plan = choose(plan, resolved, catalog, mode=getattr(args, "mode", None),
                  no_edits=getattr(args, "no_edits", False),
                  ceiling=getattr(args, "permission_mode", None), workspace_kind=workspace_kind)
    plan.require_workspace_kind(workspace_kind)  # a single, unchained ACP role refuses here
    if target is not None and plan.runtime_id != target:
        # The role's fallback chain took another harness, yet the run would go to --as.
        raise RoleRefused("config.conflict",
                          f"--as {target} contradicts role {plan.role}: {target} was skipped "
                          f"and its fallback is {plan.runtime_id}; drop --role or --as")
    from garuda.agents import role_agent

    # The role's agent, resolved for the harness that will actually run (H.10): its digest joins
    # the plan's identity; an external harness gets only what it can honour, or a refusal.
    agent_name = getattr(args, "agent", None)
    agent_file = getattr(args, "agent_file", None)
    plan = role_agent.bind(plan, args.workspace, getattr(args, "agents_dir", None),
                           agent_name=agent_name, agent_file=agent_file)
    admitted_agent = getattr(args, "_background_agent_digest", None)
    if admitted_agent is not None and admitted_agent != plan.agent_digest:
        raise RoleRefused("config.conflict",
                          f"role {plan.role}: the agent definition changed after queue admission")
    args.runtime = args.runtime or plan.runtime_id
    if plan.kind == "native":
        if plan.model_id and not getattr(args, "model", None):
            args.model = plan.model_id
        if plan.effort and not getattr(args, "reasoning_effort", None):
            args.reasoning_effort = plan.effort
        if plan.profile:
            args.agent = plan.profile
    if plan.write_policy == "no-edits":
        _require_in_place(args)
        args.permission_mode = "readonly"
    if plan.permissions:
        given = getattr(args, "permission_mode", None)
        args.permission_mode = plan.permissions if given is None else min(
            given, plan.permissions, key=PERMISSIONS.index)
    if requested_mode:
        no_edits = bool(getattr(args, "no_edits", False))
        ceiling = getattr(args, "permission_mode", None)
        if plan.kind != "acp" or acp_permission(
                plan, mode=getattr(args, "mode", None), no_edits=no_edits,
                ceiling=ceiling) != "readonly":
            harness_mode(plan, no_edits=no_edits, ceiling=ceiling)
    out = sys.stderr if getattr(args, "json", False) else sys.stdout
    detail = " · ".join(str(v) for v in (plan.model_id, plan.effort, plan.harness_mode) if v)
    print(f"[garuda] role {plan.role}: {plan.runtime_id}" + (f" ({detail})" if detail else ""),
          file=out)
    for skipped in (plan.fallback or {}).get("skipped", []):
        print(f"[garuda] skipped {skipped['harness']}: {skipped['reason']}", file=out)
    return plan


def run_agent(args) -> int:
    """`garuda agent list|show|prompt|check|new|migrate` (H.1, H.2)."""
    import json
    import sys

    from garuda.agents import inspect, migrate, resolve
    from garuda.model.config import ConfigError

    command = args.agent_command
    try:
        if command == "list":
            rows = inspect.list_agents(args.workspace)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for r in rows:
                    shadow = f"  (shadowed by {r['shadowed_by']})" if r["shadowed_by"] else ""
                    ext = f" extends {r['extends']}" if r["extends"] else ""
                    print(f"{r['qualified']:<28} {r['source']:<9}{ext} {r['description']}{shadow}")
            return 0
        if command == "show":
            data = inspect.show(args.name, args.workspace, raw=args.raw,
                                instruction_sources=args.instruction_sources)
            if args.json or args.instruction_sources:
                print(json.dumps(data, indent=2, default=str))
            else:
                print(f"{data['name']}  ({data['source']}: {data['path']})")
                print(f"chain: {' -> '.join(data['chain'])}")
                for path, item in sorted(data["fields"].items()):
                    flag = "" if item.get("supported", True) else "  [unsupported]"
                    value = item["value"]
                    if isinstance(value, str) and len(value) > 70:
                        value = value[:67] + "..."
                    print(f"  {path:<34} {value!r:<40} {item['source']}{flag}")
            return 0
        if command == "prompt":
            data = inspect.prompt(args.name, args.workspace, raw=args.raw)
            if args.json:
                print(json.dumps(data, indent=2))
            else:
                for section in data["sections"]:
                    print(f"--- {section['section']} ({section['source']}; {section['bytes']} "
                          f"bytes, {section['chars']} chars, ~{section['tokens']} tokens "
                          f"by {data['estimator']})")
                    print(section["text"])
                print(f"--- static digest {data['digest']} ({data['note']})")
            return 0
        if command == "check":
            report = inspect.check(args.target, args.workspace)
            if args.json:
                print(json.dumps([d.to_dict() for d in report], indent=2))
            else:
                for item in report:
                    print(item.render())
            return 1 if any(d.level == "error" for d in report) else 0
        if command == "new":
            path = inspect.new(args.name, args.workspace, from_agent=args.from_agent,
                               project=args.project)
            print(f"[garuda] wrote {path}; check it with `garuda agent check {args.name}`")
            return 0
    except FileExistsError as exc:
        print(f"Error: {exc.filename} already exists; not overwritten", file=sys.stderr)
        return 2
    except resolve.AgentNotFound as exc:
        print(f"Error: {exc.code}: {exc}", file=sys.stderr)
        return 2
    except (ConfigError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        plan = migrate.plan(args.path, args.workspace)
    except (ConfigError, OSError, UnicodeDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if plan.text is None:
        print(f"[garuda] {plan.path} is already a version 1 definition; nothing to do")
        return 0
    print(f"[garuda] {plan.path} as version 1:")
    print(plan.text.rstrip())
    for line in plan.dropped:
        print(f"[garuda] dropped: {line}")
    for line in plan.diff:
        print(f"[garuda] changes behaviour: {line}")
    for line in plan.tightening:
        print(f"[garuda] safety tightening: {line}")
    if not plan.diff and not plan.tightening:
        print("[garuda] it resolves to exactly the same agent")
    if plan.refused:
        # Both forms meet the same refusal here: migrating would not make it run.
        print(f"Error: {plan.refused}", file=sys.stderr)
        if args.write:
            print("Error: not written; the file is refused where it is, in either form",
                  file=sys.stderr)
        return 2
    if not args.write:
        print("[garuda] preview only; --write replaces the file and keeps a backup")
        return 0
    if plan.diff:
        print("Error: agent.migrate_changes_behaviour: not written", file=sys.stderr)
        return 2
    if plan.tightening and not args.accept_tightening:
        print("Error: version 1 is stricter here; review it and pass --accept-tightening",
              file=sys.stderr)
        return 2
    try:
        backup = migrate.write(plan)
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(f"[garuda] wrote {plan.path} (backup: {backup})")
    return 0


def _resolve_flow_session(store, ref: str, workspace: str, *,
                          protected_meta: bool = False) -> tuple[str | None, dict | None]:
    """Resolve a flow reference like the session commands do, or print a typed refusal.

    Returns ``(session_id, meta)``; ``(None, None)`` after printing the error.
    With ``protected_meta`` (resume), metadata strict storage cannot read is
    left to the flow service, which reports it as a reconciliation stop.
    """
    import sys

    from garuda.flows import lookup

    try:
        return lookup.resolve(store, ref, workspace, protected_meta=protected_meta)
    except lookup.FlowLookupError as exc:
        print(f"Error: {exc.code}: {exc.message}", file=sys.stderr)
        return None, None


def _export_flow(store, flow_session: str, meta: dict, out: str) -> int:
    """`garuda flow export`: the trajectory as JSONL, written owner-only (#726)."""
    import json
    import sys

    from garuda.flows.trajectory import export_records

    try:
        lines = [json.dumps(record, sort_keys=True, default=str)
                 for record in export_records(store, flow_session, meta)]
    except (OSError, ValueError) as exc:
        print(f"Error: flow.export_unavailable: {exc}", file=sys.stderr)
        return 2
    text = "".join(line + "\n" for line in lines)
    if out == "-":
        sys.stdout.write(text)
        return 0
    try:
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        print(f"Error: flow.export_failed: {exc}", file=sys.stderr)
        return 2
    print(f"[garuda] wrote {len(lines)} records for flow {flow_session} to {out}")
    return 0


def _flow_live_lines(live: dict | None) -> list[str]:
    """`flow show`'s live status of the current step attempt (read model ``in_flight``)."""
    if not isinstance(live, dict):
        return []

    def text(value, limit=200):
        return " ".join(str(value).split())[:limit]

    lines = []
    # `running` (absent from an older view: then an unsettled attempt is the live one).
    running = live.get("running", live.get("paused") is None)
    if live.get("step") and (live.get("started_at") or live.get("session_id")):
        # Nothing runs for a stopped or paused flow (or a dead process): its last attempt.
        head = f"  {'live' if running else 'last attempt'}: step {text(live['step'], 80)}"
        if live.get("attempt") is not None:
            head += f" (attempt {live['attempt']})"
        if not running:
            head += f", {text(live.get('state') or 'not running', 40)}"
            if live.get("process"):
                head += f" (process {text(live['process'], 20)})"
        if live.get("turns") is not None:
            head += (f", turn {live['turns']} in {live.get('harness_sessions') or 1} harness "
                     f"session(s), {live.get('rotations') or 0} rotation(s), "
                     f"{live.get('continuations') or 0} continuation(s)")
        else:
            # Turn counts here come only from a long step's progress records. A plain step
            # writes none, yet its measured attempt below may say "turns 1, tool calls 5":
            # say what is missing, never that no turn finished.
            head += (", no turn progress recorded yet" if running
                     else ", no turn progress recorded")
        lines.append(head)
        detail = []
        if live.get("session_id"):
            detail.append(f"session {live['session_id']}")
        if live.get("started_at"):
            detail.append(f"started {live['started_at']}")
        if live.get("idle_sec") is not None:
            detail.append(f"last activity {live['idle_sec']}s ago ({live.get('last_activity_at')})")
        if detail:
            lines.append("    " + "; ".join(detail))
        detail = []
        if live.get("last_decision"):
            why = f" (stop reason {text(live['last_stop_reason'], 40)})" if live.get("last_stop_reason") else ""
            detail.append(f"last turn: {text(live['last_decision'], 20)}{why}")
        if type(live.get("context_used")) is int and type(live.get("context_size")) is int \
                and live["context_size"] > 0:
            detail.append(f"context {live['context_used']}/{live['context_size']} "
                          f"({100 * live['context_used'] // live['context_size']}%)")
        if live.get("deadline_at"):
            detail.append(f"deadline {live['deadline_at']}")
        if detail:
            lines.append("    " + "; ".join(detail))
        if live.get("silence_state"):
            lines.append("    " + _flow_silence_line(live))
        if live.get("process") == "missing" and live.get("state") == "running":
            lines.append("    its flow process is gone: `garuda flow resume` continues a checked "
                         "flow when its step's process tree is proved gone")
    checkpoint = live.get("last_checkpoint")
    if isinstance(checkpoint, dict) and checkpoint.get("n") is not None:
        lines.append(f"  last checkpoint: {checkpoint['n']} ({text(checkpoint.get('label') or '', 120)})"
                     + (f" at {checkpoint['at']}" if checkpoint.get("at") else ""))
    paused = live.get("paused")
    if isinstance(paused, dict) and paused.get("code") and live.get("step") \
            and live.get("attempt") is not None:
        # The stop line above already gives the code and reason; say where it paused.
        line = f"  paused after step {text(live['step'], 80)} (attempt {live['attempt']})"
        if type(paused.get("reset_at")) is int:
            from garuda.acp.protocol import reset_time_text

            line += f"; the limit resets at {reset_time_text(paused['reset_at'])}"
        lines.append(line)
    return lines


def _flow_silence_line(live: dict) -> str:
    """`flow show`'s one silence line for a running step (#856)."""
    state = str(live["silence_state"])[:20]
    tool = bool(live.get("tool_in_flight"))
    limit = live.get("tool_silence_limit_sec") if tool else live.get("silence_limit_sec")
    line = f"silence: {state}"
    if state == "approval_parked":
        return line + " (a parked approval never counts as silence)"
    sessions = live.get("session_silence")
    if isinstance(sessions, dict):  # an orchestrate step: each session has its own (#1252)
        parts = [f"{sessions[key]:g}s{what}" for key, what in (
            ("silence_sec", ""), ("tool_silence_sec", " during a tool call"))
            if type(sessions.get(key)) in (int, float)]
        who = "external harness session" if sessions.get("external_only") else "lead and agent session"
        return line + f" (limit for each {who}: {', '.join(parts)})"
    if type(limit) in (int, float) and live.get("idle_sec") is not None:
        line += (f" (idle {live['idle_sec']}s of {limit:g}s"
                 + (" tool-call limit" if tool else " limit") + ")")
    elif tool:
        line += " (a tool call is running; no silence limit)"
    else:
        line += " (no silence limit)" if limit is None else ""
    return line


def _flow_stop_line(stop) -> str | None:
    """The recorded stop reason of a stopped flow (`meta.json` `flow_stop`), on one line."""
    if not isinstance(stop, dict) or not stop.get("code"):
        return None

    def text(value, limit):
        return " ".join(str(value).split())[:limit]

    step = f" at step {text(stop['step'], 80)}" if stop.get("step") else ""
    code = text(stop["code"], 120)
    # The recorded message already starts with the code; print the code once (#749).
    message = text(stop["message"], 500).removeprefix(f"{code}:").strip() if stop.get("message") else ""
    line = f"  stopped{step}: {code}" + (f": {message}" if message else "")
    cause = stop.get("cause")
    if isinstance(cause, dict) and (cause.get("code") or cause.get("detail")):
        why = ": ".join(text(cause[key], limit) for key, limit in (("code", 120), ("detail", 500))
                        if cause.get(key))
        line += f"\n  cause: {why}"
    if isinstance(cause, dict) and isinstance(cause.get("limit"), dict):
        from garuda.acp.protocol import rate_limit_fields, reset_time_text

        # A usage limit's window and reset (#834), validated again before printing.
        limit = rate_limit_fields(cause["limit"], validated=True)
        if limit:
            window = limit.get("rate_limit_type") or "usage"
            resets = (f"resets at {reset_time_text(limit['resets_at'])}"
                      if "resets_at" in limit else "reset not reported")
            line += f"\n  limit: {window}; {resets}"
    return line


def _signoff_lines(store, flow_session: str, meta: dict) -> list[str]:
    """A pending sign-off and every recorded answer (#1053); never a review approval."""
    from garuda.flows import signoff

    def clip(value, limit=80) -> str:
        return " ".join(str(value).split())[:limit]

    try:
        waiting = signoff.pending(store, flow_session, meta)
        answers = signoff.decisions(store, flow_session)
    except (OSError, ValueError, signoff.SignoffError) as exc:
        return [f"  sign-off records unreadable: {clip(exc, 200)}"]
    lines = []
    if waiting is not None:
        artifact = waiting.get("artifact") or {}
        lines.append(f"  sign-off pending at {clip(waiting['step'])}: "
                     f"{clip(artifact.get('type'))} from {clip(artifact.get('producer_step'))} "
                     f"(sha256 {clip(waiting['digest'], 64)}); answer with "
                     f"`garuda flow signoff {flow_session}`"
                     + (f"; expires {clip(waiting['expires_at'])}" if waiting.get("expires_at")
                        else ""))
    for record in answers:
        lines.append(f"  sign-off at {clip(record.get('step'))}: {clip(record.get('decision'))} "
                     f"by {clip(record.get('by'))} at {clip(record.get('at'))} "
                     f"(sha256 {clip(record.get('digest'), 12)})")
    return lines


def _signoff_flow(store, flow_session: str, meta: dict, args) -> int:
    """`garuda flow signoff`: show the pending artifact, or record an answer (#1053)."""
    import sys

    from garuda.flows import artifacts as art
    from garuda.flows import engine, signoff

    if args.note is not None and not args.reject:
        print("Error: signoff.note_invalid: --note goes with --reject", file=sys.stderr)
        return 2
    if args.approve or args.reject:
        try:
            record = signoff.answer(store, flow_session, meta, approve=args.approve,
                                    note=args.note, digest=args.digest)
        except (OSError, ValueError) as exc:
            print(f"Error: signoff.invalid: {exc}", file=sys.stderr)
            return 2
        except signoff.SignoffError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(f"sign-off at {record['step']}: {record['decision']} by {record['by']} at "
              f"{record['at']} (sha256 {record['digest']})")
        print(f"Next: `garuda flow resume {flow_session}`")
        return 0
    try:
        waiting = signoff.pending(store, flow_session, meta)
    except (OSError, ValueError, signoff.SignoffError) as exc:
        print(f"Error: signoff.invalid: {exc}", file=sys.stderr)
        return 2
    if waiting is None:
        stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
        hint = (f"; its sign-off is answered, so run `garuda flow resume {flow_session}`"
                if meta.get("flow_state") == "stopped" and stop.get("code") == signoff.WAIT_STOP
                else "")
        print(f"Error: signoff.not_pending: flow {flow_session} is not waiting for a "
              f"sign-off{hint}", file=sys.stderr)
        return 2
    try:
        ref = art.ArtifactRef.from_dict(waiting["artifact"])
        text = art.load(engine.flow_dir(store, flow_session), ref,
                        workspace_version=ref.workspace_version)
    except (art.ArtifactError, KeyError, TypeError, ValueError) as exc:
        print(f"Error: signoff.invalid: the artifact cannot be shown: {exc}", file=sys.stderr)
        return 2
    print(f"sign-off at {waiting['step']}: {ref.type} from {ref.producer_step} "
          f"(attempt {ref.attempt})")
    print(f"  sha256: {ref.digest}")
    print(f"  requested: {waiting.get('requested_at')}"
          + (f"; expires: {waiting['expires_at']}" if waiting.get("expires_at") else ""))
    print("-----")
    print(text)
    print("-----")
    print(f"Approve: garuda flow signoff {flow_session} --approve --digest {ref.digest}")
    print(f"Reject:  garuda flow signoff {flow_session} --reject --digest {ref.digest} "
          "--note \"why\"")
    return 0


def _review_approval_lines(meta: dict) -> list[str]:
    """Each recorded review approval, and whether its packet covered the whole change set."""
    approvals = meta.get("review_approvals")
    lines = []
    for step, approval in sorted(approvals.items()) if isinstance(approvals, dict) else ():
        if not isinstance(approval, dict) or approval.get("status") != "review_approved":
            continue
        coverage = approval.get("coverage")
        note = {"partial": " (the review packet did not cover every changed file or diff; "
                           "the approval rests on part of the change)",
                "unknown": " (whether the review packet covered the whole change is unknown)"}
        lines.append(f"  review of {' '.join(str(step).split())[:80]}: approved"
                     + (f"; packet coverage: {coverage}{note.get(coverage, '')}"
                        if coverage in ("complete", "partial", "unknown") else "")
                     + ("; reviewer ran separated on a throwaway copy, not confined"
                        if approval.get("readonly_tier") == "separated" else ""))
    return lines


def _reported_model_lines(meta: dict) -> list[str]:
    """The review's reported-model facts (#1049): mismatches, matches, unknowns."""
    review = meta.get("review") if isinstance(meta.get("review"), dict) else {}
    independence = review.get("independence") if isinstance(review.get("independence"), dict) else {}
    reported = independence.get("reported")
    if not isinstance(reported, dict):
        return []

    def clip(value) -> str:
        return " ".join(str(value).split())[:80]

    def models(side) -> str:
        found = side.get("reported")
        return ", ".join(clip(m) for m in found[:4]) if isinstance(found, list) else "unknown"

    lines = []
    sides = [("reviewer", reported.get("reviewer"))] + [
        (f"reviewed attempt {clip(side.get('attempt'))}", side)
        for side in (reported.get("reviewed") or []) if isinstance(side, dict)]
    for label, side in sides:
        if isinstance(side, dict) and side.get("model_mismatch"):
            lines.append(f"  model_mismatch: {label} configured {clip(side.get('configured'))}, "
                         f"harness reported {models(side)}")
    effect = ("refused the review" if reported.get("verify")
              else "recorded only; review.verify_reported_model is off")
    for match in reported.get("matched") or []:
        if isinstance(match, dict):
            lines.append(f"  reported model match: reviewer {clip(match.get('reviewer_model'))} "
                         f"and reviewed attempt {clip(match.get('attempt'))} "
                         f"{clip(match.get('reviewed_model'))} on {clip(match.get('runtime'))} "
                         f"({effect})")
    if reported.get("check") == "not_possible":
        unknown = [label for label, side in sides
                   if isinstance(side, dict) and not isinstance(side.get("reported"), list)]
        lines.append("  reported model check: not possible (reported: unknown for "
                     + (", ".join(unknown) or "every session") + ")")
    return lines


def _flow_verification_lines(store, flow_session: str, meta: dict) -> list[str]:
    """A checked flow's verdict and each check's outcome, read only (#752)."""
    from garuda.flows.trajectory import verification

    checked = verification(store, flow_session, meta)
    if checked["coverage"] == "none":
        return []
    authority = f" ({checked['authority']})" if checked.get("authority") else ""
    code = f"; {checked['code']}" if checked.get("code") else ""
    lines = [f"  verification: {checked['status']}{authority}{code}"]
    if checked["coverage"] == "unreadable":
        lines.append(f"    check records unreadable: {checked['reason']}")
    for check in checked["checks"]:
        parts = [check["status"]]
        if check.get("mode"):
            parts.append(check["mode"])
        if check.get("exit_code") is not None:
            parts.append(f"exit {check['exit_code']}")
        if isinstance(check.get("duration_s"), (int, float)):
            parts.append(f"{check['duration_s']:.1f}s")
        command = " ".join(str(check.get("command") or "").split())
        command = command[:117] + "..." if len(command) > 120 else command
        lines.append(f"    check {check['index'] + 1}: {', '.join(parts)}"
                     + (f": {command}" if command else ""))
    return lines


def _recorded_interruption(store, announced: list[str]) -> dict | None:
    """The ``flow.interrupted`` or ``flow.quarantined`` stop an interrupted unchecked
    run recorded (#1218), or None."""
    from garuda.runtime.strict_store import StorageError

    if not announced:
        return None
    try:
        stop = store.load_meta(announced[-1]).get("flow_stop")
    except (OSError, ValueError, KeyError, StorageError):
        return None
    if isinstance(stop, dict) and stop.get("code") in ("flow.interrupted", "flow.quarantined"):
        return stop
    return None


async def _terminable(start, terminated: list[bool]):
    """Run a flow coroutine so SIGTERM cancels it like Ctrl-C does (#760).

    Without this, SIGTERM (``timeout``, ``systemctl stop``, a CI cancel) killed
    the process outright: no step was cancelled, nothing settled, and the
    workspace lease and capacity slot stayed held by a dead owner.
    """
    import asyncio
    import signal

    task = asyncio.ensure_future(start())
    loop = asyncio.get_running_loop()

    def _terminate() -> None:
        terminated.append(True)
        task.cancel()

    try:
        loop.add_signal_handler(signal.SIGTERM, _terminate)
    except (NotImplementedError, RuntimeError, ValueError):  # pragma: no cover - not main thread / Windows
        return await task
    try:
        return await task
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


def _list_flows(args) -> int:
    """`garuda flow list`: packaged flows and the user's and project's own."""
    import json
    import sys

    from garuda.config.garuda_yaml import GarudaConfigError, load_effective
    from garuda.flows import packaged

    try:
        rows = packaged.listing(load_effective(args.workspace))
    except GarudaConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if getattr(args, "json", False):
        print(json.dumps(rows, indent=2))
        return 0
    width = max(len(row["name"]) for row in rows)
    for row in rows:
        missing = (f"; undefined roles: {', '.join(row['missing_roles'])}"
                   if row["missing_roles"] else "")
        missing += "".join(f"; needs {name}: true"
                           f"{' in settings.yaml' if name in packaged.SETTINGS_YAML else ''}"
                           f" ({'on' if on else 'off'})"
                           for name, on in row.get("settings", {}).items())
        print(f"{row['name']:<{width}}  {row['source']:<8}  {row['steps']} step(s)  "
              f"roles: {', '.join(row['roles'])}{missing}")
    return 0


def _list_flow_sessions(store, args) -> int:
    """`garuda flow show` without an id: this project's recent flow sessions (#981).

    Newest first, with each flow's state as `garuda sessions` reports it (a flow
    whose process died reads as such, not as running), so a running flow's id can
    be found without it.
    """
    import json
    import sys

    from garuda.flows import lookup

    try:
        rows = lookup.recent(store, args.workspace, args.limit)
    except lookup.FlowLookupError as exc:
        print(f"Error: {exc.code}: {exc.message}", file=sys.stderr)
        return 2
    if getattr(args, "json", False):
        print(json.dumps({"flows": rows}, indent=2, default=str))
        return 0
    if not rows:
        print("No flow sessions in this project.")
        return 0
    print(f"{'ID':<36}  {'FLOW':<16} {'STATE':<10} {'UPDATED':<32} TASK")
    for row in rows:
        task = _visible(" ".join(str(row.get("task") or "").split()))
        task = task[:57] + "..." if len(task) > 60 else task
        print(f"{row['flow_session'] or '':<36}  {_visible(str(row['flow'] or '-'))[:16]:<16} "
              f"{row['state']:<10} {row.get('updated_at') or '':<32} {task}")
    return 0


def _flow_worktree_lines(store, flow_session: str, meta: dict) -> list[str]:
    """A worktree flow's worktree and checkpoints for `flow show`; none for shared flows."""
    from garuda.flows import engine
    from garuda.flows.checkpoints import listing

    if meta.get("isolation") != "worktree":
        return []
    lines = [f"  worktree: {meta.get('worktree')} (branch {meta.get('branch')})"]
    rows = listing(engine.flow_dir(store, flow_session))
    if not rows:
        lines.append("  checkpoints: none")
    for row in rows:
        where = (f"{row['step']} attempt {row['attempt']}" if row.get("step") is not None
                 else str(row.get("label") or "-"))
        state = "; pruned" if row["pruned"] else ""
        back = (f"; rolled back to {row['rolled_back_to']}" if row.get("rolled_back_to") is not None
                else "")
        lines.append(f"  checkpoint {row['n']}: {where}; {str(row['commit'])[:12]}; "
                     f"{row.get('at')}{state}{back}")
    return lines


def _print_flow_worktree_note(store, flow_session: str) -> None:
    """Where a worktree flow worked and the existing merge step that integrates it."""
    try:
        meta = store.load_meta(flow_session)
    except Exception:
        return
    if meta.get("isolation") != "worktree":
        return
    print(f"[garuda] flow worked in worktree {meta.get('worktree')} on branch "
          f"{meta.get('branch')}; your checkout is unchanged (a separate checkout, not a sandbox)")
    if meta.get("dirty_source"):
        print("[garuda] uncommitted changes in the source checkout were not carried over")
    print(f"[garuda] to integrate: garuda sessions merge {flow_session[:8]} --check 'COMMAND'")


def _rollback_flow(store, flow_session: str, meta: dict, n: int) -> int:
    """`garuda flow rollback FLOW --to N`: only a worktree flow that is not running."""
    import sys

    from garuda.flows import engine
    from garuda.flows.checkpoints import CheckpointError, rollback
    from garuda.workspace.lease import LeaseError, LeaseStore

    if meta.get("isolation") != "worktree" or not meta.get("worktree"):
        print("Error: flow.rollback_shared: this flow ran in your checkout (shared isolation); "
              "rollback restores only a flow's own worktree", file=sys.stderr)
        return 2
    if meta.get("flow_state") == "running":
        print(f"Error: flow.running: flow {flow_session} is running; stop it first (if its "
              f"process was killed, `garuda runtime recover --session {flow_session}`)",
              file=sys.stderr)
        return 2
    leases = LeaseStore()
    try:
        # The flow's own lease: refused while any step or check still holds it.
        leases.acquire(meta["worktree"], flow_session, "mutating")
    except LeaseError as exc:
        print(f"Error: flow.running: the flow's worktree is held: {exc}", file=sys.stderr)
        return 2
    try:
        record = rollback(engine.flow_dir(store, flow_session), meta["worktree"], n)
    except CheckpointError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    finally:
        leases.release(meta["worktree"], flow_session)
    print(f"[garuda] restored {meta['worktree']} to checkpoint {n}; the state before it is "
          f"checkpoint {record['before']} (`garuda flow rollback {flow_session[:8]} "
          f"--to {record['before']}` undoes this)")
    return 0


def run_flow(args) -> int:
    """`garuda flow new|skill|list|run|show|resume|export|rollback|publish|follow` (C.6a)."""
    if args.flow_command == "list":
        return _list_flows(args)
    if args.flow_command in ("new", "skill"):
        from garuda.interfaces import flow_new_cli

        return flow_new_cli.run(args, confirmed=_confirmed, interactive=_interactive)
    if args.flow_command in ("publish", "follow"):
        from garuda.interfaces.publish_cli import run_publish_command

        return run_publish_command(args)
    import asyncio
    import json
    import sys

    from garuda.config.garuda_yaml import GarudaConfigError
    from garuda.core.acceptance_work import AcceptanceWorkError
    from garuda.core.sessions import SessionStore
    from garuda.flows import engine
    from garuda.flows.service import FlowExecutionService
    from garuda.runtime.process_supervision import CleanupUncertain
    from garuda.runtime.strict_store import StorageError
    from garuda.workspace.lease import LeaseError

    if args.flow_command == "run":
        # Inputs are refused before any session, lease or agent exists (#774, #775).
        try:
            args.task = task_text(args)
        except OSError as exc:
            print(f"Error: task.file_unreadable: {exc}", file=sys.stderr)
            return 2
        if args.task is None:
            print(f"Error: {TASK_REQUIRED}", file=sys.stderr)
            return 1
        refusal = workspace_refusal(args.workspace)
        if refusal:
            print(f"Error: {refusal}", file=sys.stderr)
            return 2
    store = SessionStore()
    if args.flow_command == "show" and args.flow_session is None:
        return _list_flow_sessions(store, args)
    if args.flow_command in ("show", "resume", "export", "rollback", "signoff"):
        flow_session, meta = _resolve_flow_session(
            store, args.flow_session, getattr(args, "workspace", "."),
            protected_meta=args.flow_command == "resume")
        if flow_session is None:
            return 2
        args.flow_session = flow_session
    if args.flow_command == "export":
        return _export_flow(store, args.flow_session, meta, args.out)
    if args.flow_command == "rollback":
        return _rollback_flow(store, args.flow_session, meta, args.to)
    if args.flow_command == "signoff":
        return _signoff_flow(store, args.flow_session, meta, args)
    if args.flow_command == "show" and getattr(args, "json", False):
        from garuda.flows import lookup

        print(json.dumps(lookup.shown(store, args.flow_session, meta), indent=2, default=str))
        return 0
    if args.flow_command == "show":
        flow_meta = meta.get("flow")
        name = flow_meta.get("name") if isinstance(flow_meta, dict) else None
        print(f"flow {name}: {meta.get('flow_state')}")
        if isinstance(started_by := meta.get("trigger"), dict):
            print(_visible(f"  started by trigger {started_by.get('name')}: "
                           f"{started_by.get('summary')} (event {started_by.get('event')})"))
        stop_line = _flow_stop_line(meta.get("flow_stop"))
        if stop_line:
            print(stop_line)
        from garuda.core.read_model import flow_pause

        pause = flow_pause(meta)
        if isinstance(pause, dict) and pause.get("kind") == "quota":
            # A usage-limit pause (a checked flow's limit stop included): when, and what next.
            from garuda.acp.protocol import reset_time_text

            reset = pause.get("reset_at")
            print("  paused on a usage limit until "
                  + (reset_time_text(int(reset)) if type(reset) in (int, float)
                     else "its reset (time not reported)")
                  + f"; {pause.get('action')}")
        from garuda.core.read_model import flow_in_flight

        for line in _flow_live_lines(flow_in_flight(store, args.flow_session, meta)):
            print(line)
        recovery = meta.get("quota_recovery")
        if recovery:
            print(f"  quota recovery: {recovery.get('state')}; {recovery.get('reason', '')}")
            if recovery.get("next_check"):
                print(f"  next quota check (epoch): {recovery['next_check']}")
            if recovery.get("quota_source") == "claude" and recovery.get("reset_at"):
                from garuda.acp.protocol import reset_time_text

                window = recovery.get("rate_limit_type") or "usage"
                print(f"  Claude {window} limit resets at {reset_time_text(int(recovery['reset_at']))}")
        from garuda.flows import protections as flow_protections

        if (protections_line := flow_protections.show_line(meta)) is not None:
            print(protections_line)
        for line in _flow_verification_lines(store, args.flow_session, meta):
            print(line)
        for line in _review_approval_lines(meta):
            print(line)
        for line in _signoff_lines(store, args.flow_session, meta):
            print(line)
        for line in _reported_model_lines(meta):
            print(line)
        from garuda.flows.branching import path_line

        if (branch_path := path_line(meta.get("flow_branch"))) is not None:
            print(branch_path)  # the steps a branching flow took (#1054)
        from garuda.consult import view as consult_view
        from garuda.flows import measure
        from garuda.flows.check_step import status_text

        measured_receipts: list[dict] = []
        for receipt in engine.receipts(store, args.flow_session):
            outs = ", ".join(o["type"] for o in receipt.get("outputs", [])) or "-"
            plan = receipt.get("role_plan") if isinstance(receipt.get("role_plan"), dict) else {}
            ran = "/".join(str(v) for v in (plan.get("runtime_id"), plan.get("model_id")) if v)
            took = receipt.get("duration_ms")
            extra = (f"; {ran}" if ran else "") + (f"; {took / 1000:.1f}s" if type(took) is int else "")
            if type(receipt.get("turns")) is int:  # a long step's turns or a repair (#819)
                repairs = receipt.get("repairs") if isinstance(receipt.get("repairs"), list) else []
                extra += (f"; {receipt['turns']} turns, {receipt.get('rotations', 0)} rotations"
                          + "".join(f", repair {r.get('outcome')}" for r in repairs
                                    if isinstance(r, dict)))
                if receipt.get("turn_loop_source") == "progress":
                    # Interrupted: the last known counts, not a finished loop's report.
                    last = receipt.get("last_turn_decision")
                    extra += (f", {receipt.get('continuations', 0)} continuations (recovered "
                              "from progress records"
                              + (f"; last turn {' '.join(str(last).split())[:20]}"
                                 + (f" at {receipt['last_turn_at']}"
                                    if isinstance(receipt.get("last_turn_at"), str) else "")
                                 if last else "") + ")")
            if (type(receipt.get("continuations")) is int and receipt["continuations"] > 0
                    and not receipt.get("progress") and receipt.get("turn_loop_source") != "progress"):
                n = receipt["continuations"]  # a cut-off step's (#1205)
                extra += f", {n} continuation" + ("" if n == 1 else "s")
            if (isinstance(receipt.get("stop"), dict)
                    and receipt["stop"].get("code") == "flow.step_cut_off"):
                extra += "; stop flow.step_cut_off"
            if receipt.get("change") in ("changed", "unchanged", "unknown"):
                extra += f"; change: {receipt['change']}"  # Garuda's measure of a patch (#1205)
            repeated = receipt.get("repeated_failure")  # a call that kept failing (#1206)
            if isinstance(repeated, list) and repeated and isinstance(repeated[-1], dict) \
                    and type(repeated[-1].get("count")) is int \
                    and isinstance(repeated[-1].get("call"), str):
                from garuda.flows.long_step import repeat_line

                # Redacted again before the bound: the receipt may be hand-edited or old.
                extra += (f"; repeated failure: {repeated[-1]['count']}x "
                          f"{repeat_line(repeated[-1]['call'], 300)}")
            if receipt.get("readonly_tier") == "separated":  # the opt-in tier (#1137)
                extra += "; read-only: separated (a throwaway copy, not confined)"
            print(f"  {receipt['step']} (attempt {receipt['attempt']}): "
                  f"{status_text(receipt)}; outputs: {outs}{extra}")
            if receipt.get("kind") == "delegate":
                from garuda.flows.delegate import round_lines

                for line in round_lines(receipt):
                    print(f"    {line}")
            if receipt.get("kind") == "orchestrate":
                from garuda.flows.orchestrate import table_lines

                for line in table_lines(receipt):
                    print(f"    {line}")  # who did what, on what (#1237)
            from garuda.flows.requirements import show_lines as requirement_lines

            for line in requirement_lines(receipt):
                print(f"    {line}")  # a parallel group's combined table (#1174)
            if (measured := measure.line(receipt)) is not None:
                print(f"    {measured}")
            for line in consult_view.step_exposure_lines(store, receipt):
                print(f"    {line}")  # an inert consult grant, once per attempt (#927)
            measured_receipts.append(receipt)
        if any(isinstance(r.get("measure"), dict) for r in measured_receipts):
            print(f"  {measure.total_line(measure.flow_total(measured_receipts))}")
        for line in _flow_worktree_lines(store, args.flow_session, meta):
            print(line)
        from garuda.runtime.managed_harnesses import show_lines

        for line in show_lines(meta):
            print(line)
        return 0
    terminated: list[bool] = []

    def quota_waiting(pause) -> None:
        if getattr(pause, "kind", None) == "infra":
            # A flow with infra_wait waits out a network, provider or harness failure (#1051).
            print(f"[garuda] {pause.step} (attempt {pause.attempt}): infrastructure failure; "
                  f"this process waits {pause.delay_sec}s (wait {pause.n}) and then runs the "
                  "step again. If it stops, `garuda flow resume "
                  f"{pause.flow_session}` continues it.", file=sys.stderr, flush=True)
            return
        # A checked flow waits out its Claude usage limit in this process.
        from garuda.acp.protocol import reset_time_text

        window = f"Claude {pause.rate_limit_type} limit" if pause.rate_limit_type else "Claude usage limit"
        print(f"[garuda] {pause.step} (attempt {pause.attempt}): paused on the {window} until "
              f"{reset_time_text(pause.reset_at)}; this process waits and then continues the "
              "flow under its original checks. If it stops, `garuda flow resume "
              f"{pause.flow_session}` continues it.", file=sys.stderr, flush=True)

    waits = {"wait_for_quota": True, "on_quota_wait": quota_waiting}
    # Receipts carry no run id, so the attempts recorded before this resume are
    # what marks a line "(earlier run)" (#661). Cosmetic: a bad store is resume's
    # to report, so a read error here leaves the set empty.
    earlier: set = set()
    if args.flow_command == "resume":
        try:
            earlier = {(r.get("step"), r.get("attempt"))
                       for r in engine.receipts(store, args.flow_session)}
        except (OSError, ValueError):
            earlier = set()
    announced: list[str] = []
    trigger = getattr(args, "trigger_link", None)  # garuda.triggers.runner's (#1279)

    def flow_started(flow_session: str) -> None:
        # The id as soon as the flow is admitted, before its first step, so it can be
        # watched while it runs (#981). stderr: stdout's last line stays the JSON.
        if flow_session not in announced:  # once, not again after a quota wait
            announced.append(flow_session)
            if trigger is not None:
                trigger.started(flow_session)
            print(f"[garuda] flow {flow_session} started (watch: garuda flow show "
                  f"{flow_session})", file=sys.stderr, flush=True)

    try:
        service = FlowExecutionService(store)
        service.on_started = flow_started
        if args.flow_command == "resume":
            outcome = asyncio.run(_terminable(lambda: service.resume(args.flow_session, **waits),
                                              terminated))
        else:
            outcome = asyncio.run(_terminable(lambda: service.run(
                args.name, args.task, args.workspace, checks=tuple(args.checks),
                # Only when asked: without the flag the call is the one it always was.
                **({"isolation": args.isolation} if getattr(args, "isolation", None) else {}),
                **({"trigger": trigger.record} if trigger is not None else {}),
                # Checks from garuda.yaml `checks:` make the flow checked as `--check`
                # does, so it waits out a usage limit the same way; a flow without
                # checks never has a stop to wait out (checked_quota.pending).
                **waits),
                terminated))
    except asyncio.CancelledError:
        # SIGTERM reached a point with no settled stop: the engine recorded the
        # flow `interrupted` and released what it proved closed (#760). An
        # unchecked run that settled its interrupted attempt (#1218) says how.
        stop = _recorded_interruption(store, announced)
        if stop is not None:
            print(f"Error: {stop['code']}: {stop.get('message')}", file=sys.stderr)
        else:
            print("Error: flow.interrupted: the flow was terminated before its step settled; "
                  "`garuda flow show` says what was kept", file=sys.stderr)
        return 143
    except KeyboardInterrupt:
        # Ctrl-C: asyncio.run cancelled the flow as SIGTERM does, then re-raises
        # KeyboardInterrupt. A settled interruption (#1218) is printed like SIGTERM's;
        # anything else ends as it always did.
        stop = _recorded_interruption(store, announced)
        if stop is None:
            raise
        print(f"Error: {stop['code']}: {stop.get('message')}", file=sys.stderr)
        return 130
    except (GarudaConfigError, LeaseError, engine.FlowStopped, OSError, ValueError,
            KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (AcceptanceWorkError, StorageError):
        print("Error: flow.verification_reconciliation_required: protected flow evidence is unavailable",
              file=sys.stderr)
        return 2
    except CleanupUncertain as exc:
        stop = getattr(exc, "stop", None)  # a known cause, e.g. the 1 h backstop of a checked step
        print(f"Error: flow.cleanup_unproved: {stop['message']}" if isinstance(stop, dict)
              else "Error: flow.cleanup_unproved: owned flow work did not settle", file=sys.stderr)
        return 2
    from garuda.consult import view as consult_view

    result = outcome.flow
    if trigger is not None:
        trigger.settled(result)
    from garuda.flows.check_step import status_text

    for receipt in result.receipts:
        mark = " (earlier run)" if (receipt.get("step"), receipt.get("attempt")) in earlier else ""
        print(f"[garuda] {receipt['step']} (attempt {receipt.get('attempt', '?')}){mark}: "
              f"{status_text(receipt)}"
              + (" (read-only: separated, not confined)"
                 if receipt.get("readonly_tier") == "separated" else ""))
        for line in consult_view.step_exposure_lines(store, receipt):  # inert grant (#927)
            print(f"[garuda] {receipt['step']} (attempt {receipt.get('attempt', '?')}){mark}: "
                  f"{line}")
        if receipt.get("kind") == "orchestrate" and not mark:
            from garuda.flows.orchestrate import summary_lines

            for line in summary_lines(store, result.flow_session, receipt):
                print(line)  # the lead's final answer (#1236)
    review = outcome.review
    if review:
        print(f"[garuda] {review['status']} after {review['rounds']} round(s) "
              "(a review, not verification"
              + ("; the reviewer ran separated on a throwaway copy, not confined"
                 if review.get("readonly_tier") == "separated" else "") + ")")
    from garuda.flows.branching import path_line

    # A branching flow's receipts print by step; the path says the order they ran in (#1054).
    try:
        branch_path = path_line(store.load_meta(result.flow_session).get("flow_branch"))
    except (OSError, ValueError):
        branch_path = None  # cosmetic: `garuda flow show` prints it too
    if branch_path:
        print("[garuda] " + branch_path.strip())
    if outcome.state:
        verification = outcome.state.get("verification") or {"status": "unavailable"}
        authority = f" ({verification['authority']})" if verification.get("authority") else ""
        print(f"[garuda] verification: {verification.get('status', 'unavailable')}{authority}")
    _print_flow_worktree_note(store, result.flow_session)
    if result.stopped:
        print(f"[garuda] flow stopped: {result.stopped}", file=sys.stderr)
        # The id `garuda flow show` and `garuda flow resume` need.
        print(json.dumps({"flow_session": result.flow_session, "state": "stopped",
                          "code": result.stopped.code}))
        return 143 if terminated else 3
    print(json.dumps({"flow_session": result.flow_session, "state": "completed"}))
    return 0


def run_approvals(args) -> int:
    """`garuda approvals list|answer` over the session's file channel (B.8)."""
    import json
    import sys

    from garuda.acp.approval_channel import (
        AnswerRefused,
        ChannelError,
        FileApprovalChannel,
        OwnerGone,
        RequestExpired,
        StaleRequest,
        UnsafeApprovalId,
        owner_gone,
        write_answer,
    )
    from garuda.core.project_identity import ProjectIdentityError
    from garuda.core.sessions import SessionStore

    store = SessionStore()
    try:
        session_id = store.resolve(args.session, workspace=os.path.realpath(args.workspace))
    except (ProjectIdentityError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    directory = store.session_dir(session_id) / "approvals"
    if args.approvals_command == "answer":
        try:
            write_answer(directory, session_id, args.approval_id, allow=args.allow,
                         expect_digest=getattr(args, "digest", None))
        except FileNotFoundError:
            # No parked request by that id (#797): typed, and never the internal path.
            print(f"Error: approval.not_found: no parked approval {args.approval_id!r} "
                  f"for session {session_id}", file=sys.stderr)
            return 2
        except FileExistsError:
            print(f"Error: approval.answered: approval {args.approval_id!r} already has an answer",
                  file=sys.stderr)
            return 2
        except UnsafeApprovalId as exc:
            # Refused before any path is touched: the id could leave the approvals directory.
            print(f"Error: approval.invalid_id: {exc}", file=sys.stderr)
            return 2
        except ChannelError as exc:
            print(f"Error: approval.unavailable: cannot answer {args.approval_id!r}: {exc}",
                  file=sys.stderr)
            return 2
        except StaleRequest as exc:
            print(f"Error: approval.stale_request: cannot answer {args.approval_id!r}: {exc}",
                  file=sys.stderr)
            return 2
        except RequestExpired as exc:
            print(f"Error: approval.expired: cannot answer {args.approval_id!r}: {exc}",
                  file=sys.stderr)
            return 2
        except OwnerGone as exc:
            # The run that parked it is dead: nothing would consume the answer (#807).
            print(f"Error: approval.owner_gone: cannot answer {args.approval_id!r}: {exc}",
                  file=sys.stderr)
            return 2
        except (AnswerRefused, ValueError) as exc:
            # A refused or unreadable request file; these messages name no path.
            print(f"Error: approval.refused: cannot answer {args.approval_id!r}: {exc}",
                  file=sys.stderr)
            return 2
        except OSError as exc:
            # The OS error's text carries the absolute path; keep only its reason (#797).
            print(f"Error: approval.unavailable: cannot answer {args.approval_id!r}: "
                  f"{exc.strerror or type(exc).__name__}", file=sys.stderr)
            return 2
        print(f"[garuda] answered {args.approval_id}: {'allow' if args.allow else 'deny'} "
              "(the session decides once; a late or mismatched answer is a denial)")
        return 0
    pending = FileApprovalChannel(directory, session_id).pending()
    for request in pending:
        # Not answerable: the run that parked it has exited (#807).
        request["owner_gone"] = owner_gone(request)
    if getattr(args, "json", False):
        print(json.dumps(pending, indent=2))
        return 0
    if not pending:
        print("No parked approvals.")
        return 0
    for request in pending:
        requester = request.get("requester")
        label = ""
        if isinstance(requester, dict):
            worker = str(requester.get("session_id") or "unknown")[:12]
            label = (f"  worker {worker} agent {requester.get('agent', 'unknown')} "
                     f"depth {requester.get('depth', 'unknown')}")
        if request["owner_gone"]:
            label += "  (owner gone: not answerable; `garuda runtime recover` withdraws it)"
        # The action is the requested command: shown escaped, so it cannot hide
        # part of itself from the person approving it.
        print(f"{request['approval_id']}  {request['family']:<10} {_visible(str(request['action']))}"
              f"  digest={request.get('digest')}{label}")
    return 0


def run_background(args) -> int:
    """`garuda run --bg`: queue the session, start its worker, print the id."""
    import sys

    from garuda.interfaces.bg_sessions import BackgroundRefused, launch
    from garuda.model.config import ConfigError

    try:
        # Resolved before the launch is frozen: the queued run keeps the
        # isolation garuda.yaml gave it when it was submitted.
        apply_isolation_default(args, check_garuda_config(args))
        session_id = launch(args)
    except (BackgroundRefused, ConfigError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(session_id)
    print(f"[garuda] queued in the background; follow it with `garuda sessions`, stop it with "
          f"`garuda sessions cancel {session_id[:8]}`", file=sys.stderr)
    return 0


def run_sessions_cancel(args) -> int:
    """`garuda sessions cancel`: remove a queued session or stop its worker."""
    import os
    import sys

    from garuda.core.sessions import SessionStore
    from garuda.interfaces.bg_sessions import BackgroundRefused, cancel

    store = SessionStore()
    try:
        session_id = store.resolve(args.session, workspace=os.path.realpath(args.workspace))
        print(f"[garuda] {cancel(store, session_id)}")
    except (BackgroundRefused, OSError, ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


def run_sessions_workers(args) -> int:
    """Explicit local repository recovery; inspection never invokes this path."""
    import json
    import os
    import sys

    from garuda.core.sessions import SessionStore
    from garuda.runtime.capacity import CapacityError
    from garuda.runtime.strict_store import StorageError
    from garuda.workspace.editing_workers import EditingWorkerRepositories
    from garuda.workspace.lease import LeaseError
    from garuda.workspace.snapshot_proto import SnapshotRefused
    from garuda.workspace.worktrees import WorktreeError

    try:
        session_id = SessionStore().resolve(args.session, workspace=os.path.realpath(args.workspace))
        repositories = EditingWorkerRepositories()
        if args.sessions_command == "discard-worker":
            result = repositories.discard(session_id, args.candidate)
        else:
            result = repositories.recover(session_id)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, StorageError, CapacityError, LeaseError, SnapshotRefused, WorktreeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


def _refuse_unsettled_flow_merge(meta: dict) -> None:
    """A worktree flow merges only once it stopped running, and a checked one once its checks passed."""
    from garuda.workspace.worktrees import WorktreeError

    if meta.get("kind") != "flow":
        return
    if meta.get("flow_state") in {"running", "quarantined"}:
        raise WorktreeError("integration.flow_unsettled",
                            f"the flow is {meta.get('flow_state')}; merge it once it has settled")
    policy = meta.get("publication_policy")
    if isinstance(policy, dict) and policy.get("kind") == "flow-verification":
        verification = (meta.get("state") or {}).get("verification") or {}
        if meta.get("flow_state") != "completed" or verification.get("status") != "passed":
            raise WorktreeError(
                "integration.flow_unverified",
                "this checked flow's checks have not passed "
                f"(verification: {verification.get('status', 'unavailable')}); "
                "merge it only after `garuda flow resume` completes them")


def run_sessions_merge(args) -> int:
    """`garuda sessions merge` and `remove-worktree`."""
    import os
    import sys

    from garuda.core.project_identity import ProjectIdentityError
    from garuda.core.sessions import SessionStore
    from garuda.workspace.worktrees import WorktreeError, merge_session, remove_worktree

    store = SessionStore()
    try:
        session_id = store.resolve(args.session, workspace=os.path.realpath(args.workspace))
        if args.sessions_command == "remove-worktree":
            meta = store.load_meta(session_id)
            remove_worktree(meta, force=args.force)
            print(f"[garuda] removed {meta.get('worktree') or 'nothing (shared session)'}")
            return 0
        meta = store.load_meta(session_id)
        _refuse_unsettled_flow_merge(meta)
        result = merge_session(
            meta,
            checks=args.check,
            image=args.image,
            destination=args.into,
            timeout=args.timeout,
        )
    except (WorktreeError, ProjectIdentityError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        failed = getattr(exc, "check", None)
        if isinstance(failed, dict):  # why the check failed: its redacted, bounded output
            print("[garuda] the check timed out" if failed.get("timed_out") else
                  f"[garuda] the check exited {failed.get('exit_code')}; its output "
                  "(last 2000 characters, redacted):", file=sys.stderr)
            if failed.get("output_tail"):
                print(failed["output_tail"].rstrip("\n"), file=sys.stderr)
        return 2
    for check in result.checks:
        print(f"[garuda] check passed in Docker: {check['command']}")
    print(f"[garuda] integration commit {result.commit} published as "
          f"refs/garuda/integration/{session_id}")
    print(f"[garuda] to apply it, with {result.destination} checked out:")
    print(f"  {result.apply_command}")
    return 0


def run_dual_model_report(args) -> int:
    """Build evidence from persisted sessions; this path never creates a model."""
    import sys

    from garuda.core.sessions import SessionStore
    from garuda.eval.dual_model import format_comparison
    from garuda.eval.paired_report import (
        PairedReportError,
        build_paired_report,
        load_evidence_scores,
        load_task_manifest,
        parse_model_versions,
        parse_trial_reference,
        write_paired_report,
    )

    try:
        baselines = [parse_trial_reference(value, trial="baseline") for value in args.baseline]
        candidates = [parse_trial_reference(value, trial="candidate") for value in args.candidate]
        report = build_paired_report(
            store=SessionStore(args.sessions_dir),
            baselines=baselines,
            candidates=candidates,
            task_manifest=load_task_manifest(args.task_mix),
            model_versions=parse_model_versions(args.model_version),
            price_source=args.price_source,
            prompt_revision=args.prompt_revision,
            evidence_scores=load_evidence_scores(args.evidence_scores),
        )
        target = write_paired_report(args.output, report, overwrite=args.overwrite)
    except PairedReportError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(f"wrote paired report: {target}")
    print(format_comparison(report.comparison))
    if args.require_passing_gates and not report.release_gates_passed:
        return 3
    return 0


def _print_mcp_states(states: list[dict]) -> None:
    """One line per server: lifecycle state, required/optional, and why it failed."""
    print("Server status:")
    for state in states:
        need = "required" if state["required"] else "optional"
        reason = f": {state['reason']}" if state["reason"] else ""
        print(f"  - {state['name']} [{need}] {state['state']}{reason} ({state['tools']} tool(s))")


async def run_mcp_list(args) -> int:
    """Show which MCP config file(s) resolve and the tools each server exposes."""
    import sys

    from garuda.mcp.client import McpStartupError
    from garuda.mcp.config import partition_mcp_servers, resolve_mcp_config_paths
    from garuda.model.config import ConfigError

    paths = resolve_mcp_config_paths(args.workspace, args.mcp_config)
    if not paths:
        print(
            "No MCP config found (looked for .agent/mcp.json|yaml, .garuda/mcp.json|yaml, "
            ".cursor/mcp.json, and the global ~/.agent/mcp.json)."
        )
        return 0

    print("Resolved MCP config path(s):")
    for path in paths:
        print(f"  {path}")

    user_paths = [args.mcp_config] if args.mcp_config else []
    try:
        servers, untrusted = partition_mcp_servers(
            paths, workspace=args.workspace, user_paths=user_paths
        )
    except ConfigError as exc:
        # The same bounded, named refusal `garuda run` gives for this file.
        print(f"Error: mcp.config_invalid: {exc}", file=sys.stderr)
        return 2
    if not servers and not untrusted:
        print("\nNo servers defined in the resolved config.")
        return 0

    print(f"\n{len(servers) + len(untrusted)} server(s) configured:")
    for server in servers:
        target = server.url or f"{server.command} {' '.join(server.args)}".strip()
        required = "  (required)" if server.required else ""
        print(f"  - {server.name} [{server.transport}] {target}{required}")
    for server in untrusted:
        target = server.url or f"{server.command} {' '.join(server.args)}".strip()
        print(
            f"  - {server.name} [{server.transport}] {target}  "
            f"(project server, not trusted: run `garuda mcp trust {server.name}`)"
        )

    if args.no_connect:
        return 0

    print("\nConnecting to enumerate tools...")
    try:
        tools, manager = await build_toolkit(
            [], paths, workspace=args.workspace, mcp_user_paths=user_paths
        )
    except McpStartupError as exc:
        _print_mcp_states(exc.states)
        print(f"\nError: {exc}")
        return 1
    except ConfigError as exc:
        print(f"Error: mcp.config_invalid: {exc}", file=sys.stderr)
        return 2
    try:
        _print_mcp_states(manager.server_states() if manager is not None else [])
        print("Tools:")
        mcp_tools = [t for t in tools if t.name.startswith("mcp__")]
        if not mcp_tools:
            print("  (no tools registered — see the server status above)")
        for tool in mcp_tools:
            print(f"  {tool.name}")
    finally:
        if manager is not None:
            await manager.close()
    return 0


def run_lsp_list(args) -> int:
    """Show the language servers a run here may use. Reads configuration only."""
    from garuda.lsp.config import load_language_servers, locate_executable

    settings = load_language_servers(args.workspace)
    if settings.servers:
        print(f"Language servers (from {settings.source}):")
        for server in settings.servers:
            found = locate_executable(server)
            extensions = ", ".join("." + e for e in server.extensions)
            print(f"  - {server.name} [{extensions}] {server.command_line}")
            print(f"    executable: {found or 'NOT FOUND (the lsp tool will report it as failed)'}")
        print("Each starts on its first lsp request in a local workspace and stops with the run.")
    else:
        print(f"No language servers configured in {settings.source}; runs offer no lsp tool.")
    for problem in settings.problems:
        print(f"  ! {problem}")
    return 0


def run_mcp_trust(args, *, ask=input) -> int:
    """Show each untrusted project MCP server and record the user's trust in it.

    A grant binds this exact entry and identified repository launch files to
    this repository. Unresolved code is explicitly labelled before consent.
    """
    import sys

    from garuda.mcp.config import partition_mcp_servers, resolve_mcp_config_paths
    from garuda.mcp.trust import TrustError, describe, grant_key, repository_identity, trust_key

    explicit = getattr(args, "mcp_config", None)
    paths = [explicit] if explicit else resolve_mcp_config_paths(args.workspace)
    from garuda.model.config import ConfigError

    try:
        _, untrusted = partition_mcp_servers(paths, workspace=args.workspace)
    except ConfigError as exc:
        print(f"Error: mcp.config_invalid: {exc}", file=sys.stderr)
        return 2
    wanted = set(args.names or [])
    candidates = [s for s in untrusted if not wanted or s.name in wanted]
    unknown = sorted(wanted - {s.name for s in untrusted})
    if unknown:
        print(
            "Not an untrusted project server here: " + ", ".join(unknown),
            file=sys.stderr,
        )
    if not candidates:
        print("No untrusted project MCP servers.")
        return 1 if unknown else 0
    if not args.yes and not sys.stdin.isatty():
        print(
            "Refusing to trust project MCP servers without a terminal; review them and "
            "pass --yes.",
            file=sys.stderr,
        )
        return 2
    repository = repository_identity(args.workspace)
    status = 1 if unknown else 0
    for server in candidates:
        try:
            key = trust_key(server, args.workspace)
        except (TrustError, OSError) as exc:
            print(f"Cannot bind MCP server {server.name!r}: {exc}", file=sys.stderr)
            status = 2
            continue
        print(f"\n{server.name}  (from {server.source_path})")
        print(f"  This would {describe(server)}")
        print("  Binds the configuration and identified repository launch files.")
        for tree in key.bound_trees:
            print(f"  Binds directory tree {tree}/ (excluding __pycache__, .pyc and .pyo; file limits apply).")
        if not key.code_pinned:
            print("  WARNING: code not pinned; this grant covers configuration and identified files only.")
            for reason in key.unpinned_reasons:
                print(f"    {reason}")
        if server.env:
            print(f"  with environment variables: {', '.join(sorted(server.env))}")
        if not args.yes:
            answer = ask(f"Trust {server.name!r} for {repository}? [y/N] ").strip().lower()
            if answer not in ("y", "yes"):
                print("  skipped")
                continue
        try:
            grant_key(key)
        except (TrustError, OSError) as exc:
            print(f"Cannot grant MCP server {server.name!r}: {exc}", file=sys.stderr)
            status = 2
            continue
        print("  trusted")
    return status


def _configured_catalog(workspace: str = "."):
    """The single trusted runtime catalog for CLI runtime commands."""
    from garuda.interfaces.runtime_cli import configured_catalog

    return configured_catalog(workspace)


def _runtime_install(args) -> int:
    """`garuda runtime install ID VERSION`: a managed, pinned harness copy (#1056)."""
    import sys

    from garuda.runtime import managed_harnesses as mh

    bin_name = None
    if args.runtime_id != mh.CODEX_CLI:
        manifest = next((m for m in _configured_catalog(args.workspace).registry.manifests
                         if m.runtime_id == args.runtime_id), None)
        if manifest is None or manifest.kind.value != "acp" or not manifest.command:
            print(f"Error: {args.runtime_id!r} is not a configured ACP harness", file=sys.stderr)
            return 2
        bin_name = manifest.command[0]
    try:
        path = mh.install(args.runtime_id, args.version, package=args.package, bin_name=bin_name)
    except mh.ManagedHarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(f"{args.runtime_id} {args.version} pinned at {path}; running and paused flows "
          "keep the copy they were admitted with")
    return 0


def _print_runtime_refusal(exc: Exception) -> int:
    import sys

    print(f"Error: runtime selection refused: {exc}", file=sys.stderr)
    print(
        "Check `runtimes`/`disabled_runtimes` in your global settings and the "
        "project's `runtime_refs`, or pass `--runtime native` to pin the native runtime.",
        file=sys.stderr,
    )
    return 2


async def run_runtime_command(args) -> int:
    """Dispatch `garuda runtime ...`. Preview paths never mutate."""
    from garuda.acp.catalog import RuntimeSettingsError
    from garuda.runtime.registry import RegistryError

    try:
        return await _run_runtime_command(args)
    except (RegistryError, RuntimeSettingsError) as exc:
        return _print_runtime_refusal(exc)


async def _run_runtime_command(args) -> int:
    import sys

    from garuda.context.pack import ContextPackManager
    from garuda.core.sessions import SessionStore
    from garuda.interfaces.runtime_cli import (
        HandoffRefused,
        cmd_handoff_confirm,
        cmd_handoff_preview,
        cmd_inspect_registry,
        cmd_list_registry,
        cmd_reclaim,
        cmd_recover,
        session_record_refusal,
    )
    from garuda.runtime.registry import RegistryError

    command = args.runtime_command
    if command == "install":
        return _runtime_install(args)
    if command == "list":
        catalog = _configured_catalog(args.workspace)
        print(
            cmd_list_registry(
                catalog.registry, as_json=args.json, project_disabled=catalog.project_disabled
            ),
            end="",
        )
        return 0
    if command == "inspect":
        catalog = _configured_catalog(args.workspace)
        try:
            print(
                cmd_inspect_registry(
                    catalog.registry,
                    args.runtime_id,
                    as_json=args.json,
                    project_disabled=catalog.project_disabled,
                ),
                end="",
            )
        except KeyError as exc:
            # On stderr, so `--json` stdout is never human text; the message
            # itself, not the KeyError repr with its extra quotes.
            import sys

            print(f"Error: {exc.args[0]}; `garuda runtime list` shows the runtimes",
                  file=sys.stderr)
            return 2
        return 0
    store = SessionStore()
    if command in {"handoff", "resume", "reclaim", "recover", "support"}:
        try:
            if command == "support":
                from garuda.core.session_records import BoundedSessionRecords

                # A session name is looked up in the current project (#661).
                session_id = BoundedSessionRecords(
                    store.root, byte_budget=16 * 1024 * 1024
                ).resolve_ref(args.session, workspace=os.getcwd())
            else:
                try:
                    session_id = store.resolve(args.session)
                except FileNotFoundError:
                    # A session name is looked up in the current project (#676).
                    session_id = store.resolve(args.session, workspace=os.getcwd(),
                                               read_only=True)
        except (FileNotFoundError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
    if command in {"handoff", "reclaim", "recover"}:
        # A torn, missing or non-record meta.json is one typed line, not a
        # traceback (#1037); these commands all need the unified record.
        refusal = session_record_refusal(store, session_id)
        if refusal is not None:
            print(refusal, file=sys.stderr)
            return 2
    if command == "handoff":
        if not args.confirm:
            try:
                print(
                    cmd_handoff_preview(store, session_id, args.to, workspace=args.workspace),
                    end="",
                )
            except HandoffRefused as exc:
                print(f"Error: {exc.code}: {exc}", file=sys.stderr)
                return 2
            return 0
        from garuda.interfaces.run_guard import interactive_approval

        manager = ContextPackManager(store.session_dir(session_id))
        try:
            print(
                await cmd_handoff_confirm(
                    store,
                    session_id,
                    args.to,
                    workspace=args.workspace,
                    pack_manager=manager,
                    approval=interactive_approval(),
                ),
                end="",
            )
        except RegistryError:
            raise
        except HandoffRefused as exc:
            print(f"Error: {exc.code}: {exc}", file=sys.stderr)
            return 2
        except Exception as exc:
            print(f"Error: {exc}")
            return 1
        return 0
    if command == "resume":
        from garuda.agents.setup import prepare_agent_run
        from garuda.interfaces.runtime_cli import cmd_resume
        from garuda.model.config import ConfigError

        try:
            prepared = await prepare_agent_run(
                args.agent,
                workspace=args.workspace,
                model=args.model,
                reasoning_model=args.reasoning_model,
                collection_model=args.collection_model,
                no_collection=args.no_collection,
            )
        except ConfigError as exc:
            print(f"Error: {exc}")
            return 2
        profile, config, permissions, tools, agent, mcp_manager = prepared
        model = prepared.reasoning
        try:
            print(
                await cmd_resume(
                    store=store,
                    session_id=session_id,
                    task=args.task,
                    model=model,
                    agent=agent,
                    tools=tools,
                    config=config,
                    permissions=permissions,
                    workspace=args.workspace,
                    mcp_manager=mcp_manager,
                    collection_model=prepared.collection,
                    collection_policy=prepared.collection_policy,
                ),
                end="",
            )
        except Exception as exc:
            print(f"Error: {exc}")
            return 1
        finally:
            if mcp_manager is not None:
                try:
                    await mcp_manager.close()
                except Exception:
                    pass
        return 0
    if command == "reclaim":
        from garuda.runtime.recovery import RecoveryError
        from garuda.workspace.lease import LeaseStore

        try:
            print(cmd_reclaim(store, session_id, leases=LeaseStore()), end="")
        except RecoveryError as exc:
            print(f"Error: reclaim refused: {exc}", file=sys.stderr)
            return 1
        return 0
    if command == "recover":
        from garuda.runtime.recovery import RecoveryError

        try:
            print(cmd_recover(store, session_id, as_json=args.json), end="")
        except RecoveryError as exc:
            print(f"Error: recovery refused: {exc}", file=sys.stderr)
            return 1
        return 0
    if command == "support":
        from garuda.interfaces.runtime_cli import cmd_support_bundle

        try:
            categories = [item.strip() for item in (args.select or "").split(",") if item.strip()]
            mode = "capture" if args.capture else "preview" if args.preview else \
                "export" if args.export else "support"
            if mode == "capture" and (not categories or not args.confirm_digest):
                raise ValueError("--capture requires --select and --confirm-digest")
            print(cmd_support_bundle(
                store,
                session_id,
                mode=mode,
                categories=categories or None,
                preview_digest=args.confirm_digest,
            ), end="")
        except ValueError as exc:
            print(f"Error: {exc}")
            return 2
        return 0
    build_parser().parse_args(["runtime", "--help"])
    return 1


def _strict_json_key(key) -> str:
    """Convert a dict key the way `json.dumps` does, so coercion keeps key names."""
    if isinstance(key, str):
        return key
    if key is None:
        return "null"
    if key is True:
        return "true"
    if key is False:
        return "false"
    if isinstance(key, int):
        return int.__repr__(key)
    if isinstance(key, float):
        if key != key:
            return "NaN"
        if key in (float("inf"), float("-inf")):
            return "Infinity" if key > 0 else "-Infinity"
        return float.__repr__(key)
    return str(key)


def _strict_json_value(value):
    """Coerce a value to strict JSON: non-finite floats become null, unknown types strings."""
    import math

    if isinstance(value, dict):
        return {_strict_json_key(key): _strict_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_strict_json_value(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def _acp_event_json(event) -> str:
    """One strict JSONL record; an unserializable payload never loses the run."""
    import json

    record = {
        "session_id": event.session_id, "kind": event.kind.value, "turn": event.turn,
        "seq": event.seq, "payload": event.payload,
    }
    try:
        return json.dumps(record, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        pass
    try:
        payload = _strict_json_value(event.payload)
        return json.dumps({**record, "payload": payload, "payload_coerced": True}, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return json.dumps({**record, "payload": None, "payload_coerced": True}, allow_nan=False)


def _visible(text: str) -> str:
    """Stored text (a task, an agent's message, a requested command) for a terminal.

    Escape and control characters are shown as ``\\xNN`` rather than sent raw, so
    recorded text can neither restyle, retitle or clear the terminal nor hide part
    of itself; newlines and tabs are kept.
    """
    return "".join(ch if ch.isprintable() or ch in "\n\t"
                   else f"\\x{ord(ch):02x}" if ord(ch) < 0x100 else f"\\u{ord(ch):04x}"
                   for ch in text)


def _one_line(value: object, limit: int = 200) -> str:
    """A scalar as one bounded terminal line; containers never become a repr."""
    if isinstance(value, (dict, list, tuple, set)) or value is None:
        return ""
    text = "".join(ch if ch.isprintable() else " " for ch in str(value))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _diff_counts(old_text: object, new_text: object) -> tuple[int, int]:
    """Added and removed line counts of a diff; the text itself is never kept."""
    import difflib

    old = old_text.splitlines() if isinstance(old_text, str) else []
    new = new_text.splitlines() if isinstance(new_text, str) else []
    added = removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return added, removed


def _plan_count(plan: dict, key: str) -> int:
    """A plan summary count; anything but a non-negative int reads as zero."""
    value = plan.get(key)
    return value if type(value) is int and value >= 0 else 0


def _acp_events_text(events) -> list[str]:
    """Human lines for a batch of ACP events (the non-``--json`` run output).

    Consecutive message chunks of one turn become one text block and thoughts one
    ``[thought]`` line; each tool call is one line; a diff is its path with +/- line
    counts; a plan update is one ``[plan]`` summary line (counts by status and the
    in-progress step); a lifecycle line carries its bounded one-line ``detail``.
    Tool output and diff text are never printed, nor any payload repr, nor the
    task text on ``started``; internal updates are dropped. ``--json`` keeps the
    full events.
    """
    from garuda.runtime.events import RuntimeEventKind as Kind

    lines: list[str] = []
    titles: dict[str, str] = {}
    buffer: list[str] = []
    buffer_kind = ""  # "text" or "thought"
    buffer_turn = -1
    last_error = ""

    def flush() -> None:
        nonlocal buffer_kind
        if buffer:
            joined = "".join(buffer)
            if buffer_kind == "thought":
                thought = _one_line(joined)
                if thought:
                    lines.append(f"[thought] {thought}")
            else:
                joined = joined[:-1] if joined.endswith("\n") else joined
                # Agent text goes to a terminal: no escape or control sequences.
                joined = "".join(ch if ch.isprintable() or ch in "\n\t"
                                 else "" if ch == "\r" else " " for ch in joined)
                if joined.strip():
                    lines.append(joined)
        buffer.clear()
        buffer_kind = ""

    def add(kind: str, turn: int, text: str) -> None:
        nonlocal buffer_kind, buffer_turn
        if buffer and (kind != buffer_kind or turn != buffer_turn):
            flush()
        buffer_kind, buffer_turn = kind, turn
        buffer.append(text)

    def label(payload: dict) -> str:
        call_id = payload.get("tool_call_id")
        title = _one_line(payload.get("title"))
        if title and isinstance(call_id, str):
            titles[call_id] = title
        return title or titles.get(call_id, "") or _one_line(call_id) or "tool"

    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        kind = event.kind
        if kind is Kind.MESSAGE:
            if isinstance(payload.get("chunk"), str):
                content_type = _one_line(payload.get("content_type"), 40)
                if content_type and not payload["chunk"]:
                    flush()
                    lines.append(f"[{content_type} content]")
                else:
                    add("text", event.turn, payload["chunk"])
                continue
            if isinstance(payload.get("thought"), str):
                add("thought", event.turn, payload["thought"])
                continue
            usage = payload.get("usage") if payload.get("acp_update") == "usage_update" else None
            if isinstance(usage, dict) and usage:
                parts = []
                if "context_used" in usage or "context_size" in usage:
                    parts.append(f"context {_one_line(usage.get('context_used', '?'), 20)}"
                                 f"/{_one_line(usage.get('context_size', '?'), 20)}")
                if isinstance(usage.get("cost_usd"), (int, float)):
                    parts.append(f"cost ${usage['cost_usd']:.4f}")
                if usage.get("model"):
                    parts.append(f"model {_one_line(usage['model'], 128)}")
                if parts:
                    flush()
                    lines.append("[usage] " + ", ".join(parts))
            plan = payload.get("plan") if payload.get("acp_update") == "plan" else None
            if isinstance(plan, dict):
                total = _plan_count(plan, "total")
                parts = [f"{n} {name}" for n, name in ((_plan_count(plan, "completed"), "done"),
                                                        (_plan_count(plan, "in_progress"), "in progress"),
                                                        (_plan_count(plan, "pending"), "pending")) if n]
                line = f"[plan] {total} step{'' if total == 1 else 's'}"
                line += f": {', '.join(parts)}" if parts else ""
                current = _one_line(plan.get("current"))
                flush()
                lines.append(line + (f" - {current}" if current else ""))
            # Other updates (commands, modes, session info) are internal.
            continue
        if kind is Kind.OUTBOUND_PROMPT:
            continue
        flush()
        if kind is Kind.TOOL_CALL:
            details = ", ".join(part for part in (_one_line(payload.get("kind"), 40),
                                                  _one_line(payload.get("status"), 40)) if part)
            lines.append(f"[tool] {label(payload)}" + (f" ({details})" if details else ""))
        elif kind is Kind.TOOL_RESULT:
            status = _one_line(payload.get("status"), 40)
            if status == "diff":
                added, removed = _diff_counts(payload.get("old_text"), payload.get("new_text"))
                path = _one_line(payload.get("path")) or "?"
                lines.append(f"[diff] {path} (+{added} -{removed})")
            elif status:
                lines.append(f"[tool] {label(payload)} {status}")
        elif kind is Kind.LIFECYCLE and payload.get("state") == "approval_settled":
            outcome = {"allow": "allowed", "deny": "denied"}.get(payload.get("outcome"), "settled")
            reason = _one_line(payload.get("reason"))
            lines.append(f"[approval] {outcome}" + (f" ({reason})" if reason else ""))
        elif kind is Kind.LIFECYCLE:
            extra = [_one_line(payload.get(key)) for key in ("stop_reason", "outcome", "reason")]
            state = _one_line(payload.get("state"), 60) or "update"
            line = " ".join(["[lifecycle]", state, *(part for part in extra if part)])
            # A failed turn already printed its detail as the preceding error.
            detail = _one_line(payload.get("detail"))
            lines.append(line + (f": {detail}" if detail and detail != last_error else ""))
        elif kind is Kind.ERROR:
            code = _one_line(payload.get("code"), 60)
            message = _one_line(payload.get("message"), 500)
            last_error = _one_line(payload.get("message"))
            lines.append(f"[error] {code + ': ' if code else ''}{message}".rstrip())
        elif kind is Kind.APPROVAL_REQUEST:
            subject = (_one_line(payload.get("title")) or _one_line(payload.get("tool_kind"), 60)
                       or label(payload))
            lines.append(f"[approval] {subject}")
        else:
            lines.append(f"[{_one_line(getattr(kind, 'value', kind), 40)}]")
    flush()
    return lines


async def run_acp_command(args, task: str, catalog) -> int:
    """Run one task on a named ACP runtime via loud, explicit selection."""
    import sys

    from garuda.interfaces.run_guard import interactive_approval
    from garuda.interfaces.runtime_cli import NativeStartupFallback, run_acp_task
    from garuda.workspace.no_edits import NoEditsGuard, deny_all

    no_edits = _no_edits_requested(args)
    guard = NoEditsGuard(args.workspace) if no_edits else None
    json_output = getattr(args, "json", False)
    summary_output = sys.stderr if json_output else sys.stdout
    held: list[str] = []
    try:
        summary = await run_acp_task(
            task,
            runtime_id=args.runtime,
            workspace=args.workspace,
            catalog=catalog,
            # The ACP launch selects its approval policy after confinement proof.
            approval=deny_all if no_edits else interactive_approval(),
            mode=getattr(args, "mode", None),
            no_edits=no_edits,
            # An explicit --permission-mode sets a role-less run's permission;
            # a role stays the authority and the flag may only lower it.
            permission=getattr(args, "permission_mode", None),
            permission_ceiling=getattr(args, "permission_mode", None),
            emit=held.append if no_edits else print,
            format_event=_acp_event_json if json_output else None,
            format_events=None if json_output else _acp_events_text,
            initial_selection=getattr(args, "_initial_selection", None),
            initial_plan=getattr(args, "_initial_plan", None),
            attached=getattr(args, "_attached", None),
            name=getattr(args, "name", None),
            resume_plan=getattr(args, "_resume_plan", None),
            role_plan=getattr(args, "_role_plan", None),
            consult_host=_acp_consult_host(args),
            session_id=getattr(args, "_session_id", None),
            store=getattr(args, "_store", None),
            starter_record=getattr(args, "starter_record", None),
            isolation=getattr(args, "isolation", "shared"),
            deadline_sec=getattr(args, "deadline_sec", None),
        )
    except NativeStartupFallback:
        raise
    except Exception as exc:
        print(f"Error: {exc}", file=summary_output)
        return 1
    args._completed_session_id = summary["session_id"]
    if guard is not None:
        if not _finish_no_edits(args, guard, summary.get("session_id")).unchanged:
            return 3
        for line in held:
            print(line)
    if getattr(args, "trajectory", None):
        _save_external_trajectory(args, summary["session_id"])
    print(
        f"session {summary['session_id']}: {summary['status']} "
        f"(turn {summary['turn']}, {summary['events']} normalized events; "
        "the ACP result is not verified by Garuda)",
        file=summary_output,
    )
    from garuda.core.approval_outcome import approval_summary_line

    if (denied := approval_summary_line(summary.get("approvals"))) is not None:
        print(f"[garuda] warning: {denied}", file=summary_output)
    if (ran := _model_mismatch_line(getattr(args, "_store", None), summary.get("session_id"),
                                    args.runtime)) is not None:
        print(f"[garuda] warning: {ran}", file=summary_output)
    _accept_session(args, summary.get("session_id"))
    return 0 if summary["status"] == "completed" else 1


def _model_mismatch_line(store, session_id, runtime_id) -> str | None:
    """``<harness> ran <model>, not the requested <model>`` when they differ (#1149)."""
    from garuda.core.read_model import model_mismatch
    from garuda.core.sessions import SessionStore

    try:
        found = model_mismatch((store or SessionStore()).load_meta(session_id))
    except Exception:
        return None
    if not found:
        return None
    return (f"{_one_line(runtime_id, 60) or 'the harness'} ran "
            f"{_one_line(found['reported'], 200)}, not the requested "
            f"{_one_line(found['requested'], 200)}")


async def run_task(args) -> int:
    from garuda.interfaces.role_execution import run_task as execute

    return await execute(args)


def _print_consult_line(store, session_id: str) -> None:
    """One line about the consults this run asked for; nothing when there were none (G.4)."""
    from garuda.consult import view
    from garuda.core.sessions import SessionStore

    try:
        line = view.line(view.entries(store or SessionStore(), session_id))
    except Exception:
        return
    if line:
        print(f"[garuda] {line}")


def _print_worktree_note(store, session_id: str) -> None:
    from garuda.core.sessions import SessionStore

    try:
        meta = (store or SessionStore()).load_meta(session_id)
    except Exception:
        return
    if meta.get("isolation") != "worktree":
        return
    print(f"[garuda] worked in worktree {meta['worktree']} on branch {meta['branch']} "
          "(a separate checkout, not a sandbox)")
    if meta.get("dirty_source"):
        print("[garuda] uncommitted changes in the source checkout were not carried over")
    print(f"[garuda] to integrate: garuda sessions merge {session_id[:8]} --check 'COMMAND'")


async def run_recipe_command(args) -> int:
    import sys

    from garuda.config.agent_home import resolve_agents_dirs
    from garuda.config.recipes import (
        RecipeError,
        check_recipe_agents,
        load_recipe,
        resolve_recipe_params,
        run_recipe,
    )

    try:
        params = _parse_params(args.param)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    agents_dir = resolve_agents_dirs(args.workspace, args.agents_dir)
    # The whole recipe is checked before a workspace is prepared or any step runs.
    try:
        recipe = load_recipe(args.recipe)
        resolve_recipe_params(recipe, params, allow_undeclared=False)
        check_recipe_agents(recipe, args.workspace, agents_dir)
    except RecipeError as exc:
        print(f"Error: {exc.code}: {exc}", file=sys.stderr)
        return 2
    env, handle = await resolve_environment(
        args.workspace_kind,
        args.workspace,
        args.docker_image,
        docker_host=args.docker_host,
    )
    from garuda.plugins.hooks import HookConfigError

    events = EventStore()
    try:
        results = await run_recipe(
            recipe,
            params,
            model=getattr(args, "model", None),
            reasoning_model=getattr(args, "reasoning_model", None),
            collection_model=getattr(args, "collection_model", None),
            no_collection=getattr(args, "no_collection", False),
            env=env,
            workspace=args.workspace,
            events=events,
            agents_dir=agents_dir,
            mcp_config_path=args.mcp_config,
        )
    except HookConfigError as exc:
        # A malformed guard refuses the recipe rather than run it unguarded (#1025).
        print(f"Error: recipe refused to start: {exc}", file=sys.stderr)
        return 2
    finally:
        await cleanup_workspace(handle)

    for index, result in enumerate(results, start=1):
        print(f"--- Step {index} ({'ok' if result.success else 'failed'}) ---")
        print(result.final_message)
    # `run_recipe` stops at the first failed step. Say so, and name what did not run:
    # otherwise the output ends on a failed step and a 3-step recipe that stopped at
    # step 1 looks identical to a 1-step recipe that failed.
    skipped = len(recipe.steps) - len(results)
    if skipped > 0:
        print(
            f"--- Recipe stopped at step {len(results)}; {skipped} later step(s) "
            f"were not run ---",
            file=sys.stderr,
        )
    return 0 if results and results[-1].success else 1


async def run_serve(args) -> int:
    from garuda.interfaces.server import ServerConfig, serve

    config = ServerConfig(
        host=args.host,
        port=args.port,
        model=getattr(args, "model", None),
        reasoning_model=getattr(args, "reasoning_model", None),
        collection_model=getattr(args, "collection_model", None),
        no_collection=getattr(args, "no_collection", False),
        agent=args.agent,
        workspace=args.workspace,
        workspace_kind=args.workspace_kind,
        docker_image=args.docker_image,
        docker_host=args.docker_host,
        agents_dir=args.agents_dir,
        mcp_config=args.mcp_config,
        token=args.token,
        max_jobs=getattr(args, "max_jobs", 4),
        model_max_concurrency=getattr(args, "model_max_concurrency", 0),
        allowed_agents=getattr(args, "allow_agent", None) or None,
        permission_ceiling=getattr(args, "permission_ceiling", None),
    )
    await serve(config)
    return 0


async def run_web(args) -> int:
    """Serve the dashboard until interrupted."""
    from garuda.interfaces.web import DashboardConfig, serve_dashboard

    config = DashboardConfig(
        port=args.port,
        sessions_dir=Path(args.sessions_dir) if args.sessions_dir else None,
        agents_dir=Path(args.agents_dir) if args.agents_dir else None,
        allow_run=not args.read_only,
        workspaces=tuple(Path(p) for p in (args.allow_workspace or [])),
        max_permission=args.max_permission,
        model=args.web_model or "",
        agent=args.web_agent,
        allowed_agents=getattr(args, 'allow_agent', None) or None,
        workspace_kind=args.web_workspace_kind,
        open_browser=not args.no_browser,
    )
    try:
        await serve_dashboard(config)
    except KeyboardInterrupt:  # pragma: no cover - interactive
        pass
    return 0


def _run_web_until_interrupted(args) -> int:
    """``garuda web`` until Ctrl-C, which ends it with one line and no traceback.

    ``asyncio.run`` turns the first SIGINT into a cancellation of ``serve_dashboard``,
    whose ``finally`` stops the HTTP server and drains the flow and chat operations it
    owns; once that completes, ``asyncio.run`` re-raises ``KeyboardInterrupt``. A second
    Ctrl-C during the drain interrupts it the same way. Either is the normal way to stop
    a server, so it exits 0.
    """
    import asyncio
    import sys

    try:
        return asyncio.run(run_web(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nGaruda dashboard stopped.", file=sys.stderr, flush=True)
        return 0
    except OSError as exc:
        # No port could be bound (all busy, or not permitted): a refusal to
        # start, printed as one line rather than a traceback.
        print(f"Error: {exc}", file=sys.stderr)
        return 2


def _run_serve_until_interrupted(args) -> int:
    """``garuda serve`` until Ctrl-C, which ends it with one line and no traceback.

    A refusal to start (a non-loopback host without a token, a busy port) is one
    ``Error:`` line and exit 2, not a traceback.
    """
    import asyncio
    import sys

    try:
        return asyncio.run(run_serve(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nGaruda JSON-RPC server stopped.", file=sys.stderr, flush=True)
        return 0
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


def _enable_consults(args, config) -> None:
    """Give a role the user granted consult targets the ``consult`` tool (G.2).

    The grant is read from the effective ``garuda.yaml`` (user file; a project can only
    narrow it); without a selected role, or without targets, there is no tool."""
    resolved = getattr(args, "_config", None)
    plan = getattr(args, "_role_plan", None)
    if resolved is None or plan is None or plan.kind != "native":
        return
    targets = list((resolved.config.get("roles", {}).get(plan.role) or {}).get("consult", []))
    if not targets:
        return
    from garuda.consult.service import ConsultService
    from garuda.core.sessions import SessionStore

    config.consult_service = ConsultService(SessionStore(), resolved)
    config.consult_targets = targets


def _acp_consult_host(args):
    """The consult offer for an ACP asker (G.3): present only for a role with granted targets;
    whether the tool is actually exposed is decided per adapter identity at connection time."""
    resolved = getattr(args, "_config", None)
    plan = getattr(args, "_role_plan", None)
    if resolved is None or plan is None or plan.kind != "acp":
        return None
    targets = list((resolved.config.get("roles", {}).get(plan.role) or {}).get("consult", []))
    if not targets:
        return None
    from garuda.consult.handshake import AcpConsultHost
    from garuda.consult.service import ConsultService
    from garuda.core.sessions import SessionStore

    return AcpConsultHost(ConsultService(SessionStore(), resolved), targets=targets,
                          workspace=os.path.abspath(args.workspace))


def agent_selection(args):
    """The agent a command runs: ``--agent-file`` (resolved, not trusted) or ``--agent``."""
    path = getattr(args, "agent_file", None)
    plan = getattr(args, "_role_plan", None)
    if plan is not None and plan.kind == "native" and plan.profile:
        from garuda.agents import role_agent

        return role_agent.native_spec(plan, args.workspace, getattr(args, "agents_dir", None),
                                      agent_file=path)
    if not path:
        return args.agent
    from garuda.agents.spec_api import AgentSpec

    return AgentSpec.from_file(path, args.workspace, getattr(args, "agents_dir", None))


#: Why a signal stopped `garuda run`; recorded on the cancelled session (#807, #808).
RUN_STOP_REASONS = {"SIGINT": "interrupted by the user (Ctrl-C)",
                    "SIGTERM": "terminated by SIGTERM"}


async def _interruptible(start, stopped: list[str]):
    """Run ``start()`` so SIGINT and SIGTERM cancel it like a turn cancel (#807, #808).

    The first signal cancels the run with its reason; the run's own cancel path
    withdraws a parked approval, settles the session ``cancelled`` and releases
    the lease. Later signals are recorded but do not interrupt that cleanup.
    """
    import asyncio
    import signal

    task = asyncio.ensure_future(start())
    loop = asyncio.get_running_loop()
    installed = []

    def _stop(name: str) -> None:
        if not stopped:
            task.cancel(msg=RUN_STOP_REASONS[name])
        stopped.append(name)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _stop, sig.name)
            installed.append(sig)
        except (NotImplementedError, RuntimeError, ValueError):  # pragma: no cover - not main thread / Windows
            pass
    try:
        return await task
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)


def _run_with_runtime_gate(args) -> int:
    """`garuda run`, with a refused runtime selection as a message, not a traceback.

    Ctrl-C and SIGTERM end the run as a cancel, not a traceback (#807, #808):
    exit 130 for Ctrl-C and 143 for SIGTERM, as `flow run` and background
    workers already do.
    """
    import asyncio
    import sys

    stopped: list[str] = []
    code = None
    try:
        code = asyncio.run(_interruptible(lambda: run_task_guarded(args), stopped))
    except asyncio.CancelledError:
        if not stopped:
            raise
    except KeyboardInterrupt:
        # No loop handler could be installed; the default handler fired.
        stopped.append("SIGINT")
    if not stopped:
        return code
    print(f"[garuda] run.cancelled: {RUN_STOP_REASONS[stopped[0]]}; the session was recorded "
          "cancelled and any parked approval withdrawn", file=sys.stderr)
    return 130 if stopped[0] == "SIGINT" else 143


async def run_task_guarded(args) -> int:
    """`run_task` with refusals turned into messages (shared with the background worker)."""
    from garuda.acp.catalog import RuntimeSettingsError
    from garuda.config.garuda_yaml import GarudaConfigError
    from garuda.context.brief import BriefBudgetExceeded
    from garuda.context.tags import TagError
    from garuda.runtime.capacity import CapacityError
    from garuda.runtime.registry import RegistryError
    from garuda.runtime.resume import ResumeRefused
    from garuda.runtime.roles import RoleRefused
    from garuda.runtime.selection import SelectionError
    from garuda.runtime.strict_store import CorruptRecord, StorageError
    from garuda.workspace.diff import BaselineError
    from garuda.workspace.factory import WorkspaceStartError
    from garuda.workspace.lease import LeaseError
    from garuda.workspace.worktrees import WorktreeError

    try:
        return await run_task(args)
    except (RegistryError, RuntimeSettingsError) as exc:
        return _print_runtime_refusal(exc)
    except WorkspaceStartError as exc:
        # The session was already settled failed and its lease released; the
        # message carries its own `workspace.start_failed` code (#671).
        import sys

        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except BaselineError as exc:
        # The workspace's starting state could not be recorded (for example a
        # missing workspace directory): refused before any prompt.
        import sys

        print(f"Error: workspace.baseline_failed: {exc}", file=sys.stderr)
        return 2
    except StorageError as exc:
        # Strict storage already failed closed (nothing was changed); report it, typed.
        import sys

        code = "storage.corrupt_record" if isinstance(exc, CorruptRecord) else "storage.unavailable"
        print(f"Error: {code}: session store unavailable: {exc}", file=sys.stderr)
        return 2
    except RoleRefused as exc:
        # A role (or a named runtime, e.g. a logged-out harness, #739) that
        # cannot run: a typed refusal, not a crash. A queued run's session
        # records the same code and reason (#739).
        import sys

        from garuda.interfaces.role_execution import _settle_background_refusal

        _settle_background_refusal(args, str(exc), exc.code)
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except SelectionError as exc:
        # No runtime satisfies an explicit request (#739): refused, typed.
        import sys

        from garuda.interfaces.role_execution import _settle_background_refusal

        message = f"runtime.selection_refused: {exc}"
        _settle_background_refusal(args, message, "runtime.selection_refused")
        print(f"Error: {message}", file=sys.stderr)
        return 2
    except WorktreeError as exc:
        # No worktree could be made: say so when garuda.yaml asked for one.
        import sys

        print(f"Error: {isolation_refusal(args, str(exc))}", file=sys.stderr)
        return 2
    except (LeaseError, CapacityError, TagError, BriefBudgetExceeded,
            ResumeRefused, GarudaConfigError) as exc:
        # The workspace is held by another run or the runtime is at its
        # capacity: a refusal, not a crash.
        import sys

        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        # After the typed refusals above: GarudaConfigError is a ValueError too.
        if getattr(args, "fork", None) is None and getattr(args, "fork_at", None) is None:
            raise
        import sys

        print(f"Error: {exc}", file=sys.stderr)
        return 2


def run_notify_test(args) -> int:
    """``garuda notify test``: 0 all sinks ok, 1 a sink failed, 2 not configured or invalid."""
    import sys
    import uuid

    from garuda.flows import notify

    try:
        settings = notify.load_settings(strict=True)
    except Exception as exc:
        print(f"Error: notify setting is invalid: {notify._bounded(exc, None)}", file=sys.stderr)
        return 2
    if settings is None:
        print("notify is not configured; add `notify` to your global settings.yaml",
              file=sys.stderr)
        return 2
    body = notify.payload(notify.TEST, f"test-{uuid.uuid4()}", flow_name="notify-test",
                          flow_state="test")
    failed = False
    for result in notify.deliver(settings, body):
        failed = failed or not result["ok"]
        print(f"{result['sink']}: ok" if result["ok"]
              else f"{result['sink']}: failed: {result['error']}")
    return 1 if failed else 0


def main() -> None:
    import asyncio
    import sys

    parser = build_parser()
    args = parser.parse_args()
    if (group := missing_subcommand(parser, args)) is not None:
        group.print_help(sys.stderr)
        raise SystemExit(2)
    if args.command == "_consult-mcp":
        from garuda.interfaces.consult_mcp import main as consult_mcp_main

        raise SystemExit(consult_mcp_main())
    if args.command == "__worker":
        from garuda.interfaces.bg_sessions import run_worker

        raise SystemExit(run_worker(args.session))
    if args.command == "starter":
        from garuda.interfaces.scenario_cli import run as run_starter

        raise SystemExit(run_starter(args))
    if args.command == "run":
        if getattr(args, "bg", False):
            raise SystemExit(run_background(args))
        raise SystemExit(_run_with_runtime_gate(args))
    if args.command == "chat":
        raise SystemExit(asyncio.run(chat_loop(args)))
    if args.command == "serve":
        raise SystemExit(_run_serve_until_interrupted(args))
    if args.command in ("web", "dashboard"):
        raise SystemExit(_run_web_until_interrupted(args))
    if args.command == "runtime":
        raise SystemExit(asyncio.run(run_runtime_command(args)))
    if args.command == "doctor":
        raise SystemExit(run_doctor(args))
    if args.command == "sessions":
        raise SystemExit(run_sessions(args))
    if args.command == "init":
        raise SystemExit(run_init(args))
    if args.command == "config":
        raise SystemExit(run_config(args))
    if args.command == "agent":
        raise SystemExit(run_agent(args))
    if args.command == "memory":
        from garuda.interfaces.memory_cli import run_memory

        raise SystemExit(run_memory(args))
    if args.command == "flow":
        raise SystemExit(run_flow(args))
    if args.command == "recovery":
        from garuda.interfaces.recovery_cli import run_recovery

        raise SystemExit(run_recovery(args))
    if args.command == "triggers":
        from garuda.interfaces.triggers_cli import run_triggers

        raise SystemExit(run_triggers(args))
    if args.command == "approvals":
        raise SystemExit(run_approvals(args))
    if args.command == "notify" and args.notify_command == "test":
        raise SystemExit(run_notify_test(args))
    if args.command == "eval" and args.dual_model_command == "report":
        raise SystemExit(run_dual_model_report(args))
    if args.command == "mcp" and args.mcp_command == "list":
        raise SystemExit(asyncio.run(run_mcp_list(args)))
    if args.command == "mcp" and args.mcp_command == "trust":
        raise SystemExit(run_mcp_trust(args))
    if args.command == "lsp" and args.lsp_command == "list":
        raise SystemExit(run_lsp_list(args))
    if args.command == "recipe" and args.recipe_command == "run":
        raise SystemExit(asyncio.run(run_recipe_command(args)))
    parser.print_help(sys.stderr)
    raise SystemExit(2)


if __name__ == "__main__":
    main()
