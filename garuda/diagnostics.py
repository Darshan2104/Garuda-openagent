"""Stable diagnostic codes and their fixes (plan task C.4, #158).

Every refusal or warning a person may act on has one code from
:data:`REGISTRY`, a message that says what happened, and a fix that says what
to do. Codes are the contract — tests and tools match codes, never message
text — and every code has a fix template.
"""

from __future__ import annotations

from dataclasses import dataclass

#: code -> fix template. Templates use ``str.format`` fields from the call.
REGISTRY: dict[str, str] = {
    # configuration (C.1–C.3)
    "config.invalid": "Fix {path} in {file}; `garuda config show` prints what Garuda read.",
    "config.conflict": "Remove the conflicting value at {path}; keep each setting in one place.",
    "config.unsupported_version": "Set `version: 1` in {file}.",
    "config.project_widening": "Narrow {path} in the project file, or set it in your user file.",
    "config.project_untrusted": "Review the project file with `garuda config trust`.",
    "config.trust_requires_terminal": "Run `garuda config trust` in an interactive terminal.",
    # A flow's opt-in step kinds; the message already names the setting (#1254).
    "config.orchestrate_disabled": "Set `flows: {{orchestrate: true}}` in your user-level "
                                   "settings.yaml, or remove {path} from {file}.",
    "config.signoff_disabled": "Set `approvals: {{signoff_steps: true}}` in your user "
                               "garuda.yaml, or remove {path} from {file}.",
    "config.parallel_edits_disabled": "Set `approvals: {{parallel_edits: true}}` in your user "
                                      "garuda.yaml, or remove {path} from {file}.",
    "config.branching_signoff_unsupported": "Use two flows: one that branches, one with the "
                                            "sign-off step at {path}.",
    "flow.branching_disabled": "Set `flows: {{branching: true}}` in your user-level settings.yaml.",
    "flow.check_steps_disabled": "Set `flows: {{branching: true, check_steps: true}}` in your "
                                 "user-level settings.yaml.",
    "fork.role_not_native": "Fork with a role on the native runtime, or drop --role.",
    "config.missing": "Create one with `garuda init`.",
    "config.ok": "Nothing to do.",
    "settings.invalid": "Fix {path} in {file} using the reported requirement; rerun `garuda doctor`.",
    "notify.off": "Optional: add `notify` to your global settings.yaml to be told when a flow "
                  "stops or waits.",
    "notify.configured": "Nothing to do; `garuda notify test` sends a test event.",
    "triggers.off": "Optional: `garuda triggers enable` turns on the triggers in your global "
                    "settings.yaml.",
    "triggers.ok": "Nothing to do; `garuda triggers list` shows each trigger.",
    "triggers.timer_broken": "Run `garuda triggers enable` again to repair the timer, or "
                             "`garuda triggers disable` to turn it off.",
    "triggers.tick_stale": "Wait a minute if the computer was just turned on; otherwise run "
                           "`garuda triggers enable` again and read `triggers/triggers.log` "
                           "beside your settings.yaml.",
    "triggers.tick_problem": "Fix what the message names; `garuda triggers list` shows the "
                             "result of the next tick.",
    "triggers.attention": "Read `garuda triggers history {name}`; `garuda triggers resume {name}` "
                          "turns a paused trigger on again.",
    "triggers.project_file": "Remove `triggers` from {file}; write the ones you want in your own "
                             "global settings.yaml.",
    "keep_awake.available": "Nothing to do; `flows.keep_awake` in settings.yaml turns it on or off.",
    "keep_awake.unavailable": "Install {tool} to keep the machine awake during flows, or leave "
                              "`flows.keep_awake` off.",
    "harness.path_differs_from_pin": "Nothing to do for flows, which launch the pinned {version}; "
                                      "remove or upgrade the PATH copy if other tools should agree.",
    "readonly.separated": "Nothing to do; read-only flow steps on {harness} run on a throwaway "
                          "copy, not confined. Configure harnesses.{harness}.confinement.image "
                          "for Docker confinement.",
    "readonly.docker": "Nothing to do; harnesses.{harness}.readonly_without_docker has no effect "
                       "while a confinement image is configured.",
    "readonly.separated_unsupported": "Configure harnesses.{harness}.confinement.image; "
                                      "{harness} cannot use readonly_without_docker.",
    "harness.unpinned": "Optional: pin a version with `garuda runtime install {runtime} VERSION`.",
    "tree_cleanup.survivor": "Pid {pid} outlived `runtime.tree_cleanup` for session {session}; "
                             "check what it is (`ps -p {pid}`) and stop it if it is yours.",
    "tree_cleanup.unreadable": "Garuda could not identify pid {pid} (session {session}), so it "
                               "did not signal it; check it with `ps -p {pid}`.",
    "role.options_unproven": "Remove model_id/effort from the role, or use a proven adapter.",
    "role.model_unavailable": "Pick a model id the agent offers; `garuda config check --probe` "
                              "lists them, or add a `fallback:` entry.",
    "role.model_not_allowed": "Add the model to harnesses.{harness}.allowed_models, or change it.",
    "role.adapter_mismatch": "Reinstall one adapter version so `--version` and the agent agree.",
    "role.mode_unenforced": "Use a proven adapter version, or a role whose permissions cover "
                            "the mode the agent reports.",
    "role.option_not_applied": "Choose a model that supports the option, or the permissions "
                               "the message suggests.",
    # agent definitions (H.1–H.2)
    "agent.ok": "Nothing to do.",
    "agent.legacy_warning": "Fix the key, or run `garuda agent migrate PATH`.",
    "agent.unknown_field": "Remove or rename {path}; `garuda agent show` lists the fields.",
    "agent.unknown_tool": "Use a registered tool name in {path}.",
    "agent.unknown_skill": "Add the skill, or remove it from {path}.",
    "agent.unknown_mcp_server": "Configure the server, or remove it from {path}.",
    "agent.unknown_tool_option": "Use an option the tool declares in {path}; "
                                 "`garuda agent show` lists them.",
    "agent.output_schema_invalid": "Fix the schema file named by {path}.",
    "agent.output_schema_unsupported": "Remove the keyword from the schema; see the configuration guide for what is supported.",
    "agent.output_schema_ref": "Use only same-file references (#/$defs/...) in the schema.",
    "agent.output_schema_too_large": "Shrink the schema (size, depth, references).",
    "agent.output_invalid": "Ask the agent for a result matching the schema, or relax the schema.",
    "agent.unknown_subagent": "Define the agent, or remove it from {path}.",
    "agent.mcp_tools_unknown": "Start a run to see the tools {servers} provide.",
    "agent.instruction_file_missing": "Create the file named in {path}, or remove it.",
    "agent.extends_cycle": "Break the cycle at {path}; extend garuda/<name> for a packaged agent.",
    "agent.extends_too_deep": "Flatten the chain at {path} to at most four levels.",
    "agent.unsupported_field": "Remove {path} until the release that supports it.",
    "agent.unsupported_version": "Set `version: 1`.",
    "agent.invalid_value": "Fix the value at {path}.",
    "agent.invalid_name": "Use a plain name, or garuda/, user/ or project/<name>.",
    "agent.not_found": "Check the name with `garuda agent list`, or the path to the definition file.",
    "agent.invalid_budget": "Adjust {path} so the budgets fit.",
    "agent.invalid_yaml": "Simplify the YAML (fewer aliases, less nesting).",
    "agent.required_gate": ("Remove {path} from the project file, or move the file to your "
                            "user agents directory; --no-verifier skips the verifier for one run."),
    "agent.path_escapes": "Keep {path} inside the agent's own directory or repository.",
    "agent.ambiguous_instructions": "Use either the Markdown body or instructions.text.",
    "agent.too_large": "Keep the definition under 256 KiB.",
    "agent.project_widening": "Lower the permissions in the project file, or pass "
                              "--permission-mode for one run.",
    "skill.tool_not_granted": "Grant {tools} to the agent, or expect skill {skill} to work "
                              "without them (allowed-tools is advisory).",
    "skill.invalid_frontmatter": ("Fix the front matter of {file} (quote a value that "
                                  "contains ': '; name must be text), or remove the skill."),
    # harnesses
    "harness.ok": "Nothing to do.",
    "harness.cli_missing": "Install it: {setup}",
    "harness.disabled": "Remove {runtime} from disabled_runtimes in settings.yaml to use it.",
    "harness.logged_out": "Log in with the harness's own CLI: {login}",
    "harness.limit_reached": "Wait for the reset time, or use another harness in the role's fallback chain.",
    "harness.login_unknown": "Garuda cannot check this harness's login; run it once to see.",
    "harness.login_probe_failed": "Run `{argv}` yourself to see why it failed.",
    "harness.login_timeout": "Run `{argv}` yourself; it did not answer within {timeout}s.",
    "harness.login_unrecognized": "Run `{argv}` yourself; its answer was not one Garuda knows.",
    "harness.not_checked": "Check it with `garuda doctor --runtime {runtime}`.",
    "harness.unknown": "Use a known harness id: {known}.",
    # sessions and workspaces
    "lease.unreadable": "Inspect the leases directory; a corrupt lease blocks its workspace.",
    "lease.held": "Wait for session {session} to finish, or stop it.",
    "lease.stale": "Its owner is dead; `garuda runtime recover --session {session}` releases it "
                   "once it proves no process the run started survives. If it refuses, do what its "
                   "reason says (stop the process it names, or restore `ps`) and run it again.",
    "lease.overdue": "Its owner (pid {pid}) is still running; wait for it or stop session {session}.",
    "lease.unknown": "Garuda cannot tell whether its owner (pid {pid}) is alive; check that pid, "
                     "and use `--isolation worktree` meanwhile.",
    "lease.quarantined": "Session {session} kept it on purpose (cleanup or a phase was not reconciled); "
                         "see `garuda sessions show {session}` and use `--isolation worktree` meanwhile.",
    "capacity.unreadable": "Inspect the capacity directory; a corrupt record blocks its runtime.",
    "capacity.stale": "Its owner is dead; `garuda runtime recover --session {session}` releases it "
                      "once it proves no process the run started survives. If it refuses, do what its "
                      "reason says (stop the process it names, or restore `ps`) and run it again.",
    "capacity.held": "Its owner (pid {pid}) is still running; the slot frees when it ends.",
    "capacity.retained": "The slot is not released automatically ({reason}); see "
                         "`garuda sessions show {session}`.",
    "worktree.unpublished": "Merge it (`garuda sessions merge {session} --check COMMAND`), or "
                            "discard it with `garuda sessions remove-worktree {session} --force`.",
    "session.project_key_missing": "Run `garuda doctor --recover-project-ids`.",
    "verification.no_trusted_check": "Add a check to garuda.yaml, or pass --check COMMAND.",
}


@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    fix: str
    level: str = "info"  # info | warning | error

    def to_dict(self) -> dict:
        return {"code": self.code, "level": self.level, "message": self.message, "fix": self.fix}

    def render(self) -> str:
        mark = {"error": "✗", "warning": "!", "info": "·"}[self.level]
        return f"{mark} {self.code}: {self.message}\n    fix: {self.fix}"


#: The fix of a code this registry does not know: its message still reaches the user.
UNREGISTERED_FIX = "Do what the message says; `garuda config check` repeats it."


def diagnostic(code: str, message: str, *, level: str = "info", **fields) -> Diagnostic:
    """A diagnostic with its registered fix.

    An unregistered code is a programming error that the tests catch
    (``test_every_raised_config_code_is_registered``); here it keeps its message under a
    general fix, because `garuda doctor` and the Setup page must never crash on the very
    problem they should explain."""
    template = REGISTRY.get(code)
    if template is None:
        return Diagnostic(code=code, message=message, fix=UNREGISTERED_FIX, level=level)
    try:
        fix = template.format(**fields)
    except KeyError as exc:
        raise KeyError(f"diagnostic {code} needs field {exc}") from exc
    return Diagnostic(code=code, message=message, fix=fix, level=level)
