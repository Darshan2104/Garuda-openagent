"""Fake vendor CLIs and one configuration for the Connections and Start checks (#1274).

    GARUDA_GLOBAL_SETTINGS=<file> python seed_connections.py ROOT [--fresh]

Writes ROOT/bin with a stand-in for each harness (never a real vendor command; run the
dashboard with that directory, /usr/bin and /bin as its whole PATH and ROOT/home as HOME),
the user's roles beside the settings file, and one flow at work on Codex in ROOT/sessions.
With ``--fresh`` only the stand-ins are written: no roles, limits or runs.
Each stand-in keeps "logged in" as an empty marker file in HOME. How each one behaves:

* claude: logged in; its login prints a link and asks for the code (``demo-ok``).
* codex: logged in; its login waits for a browser that never comes back, ``--device-auth``
  prints a code and finishes by itself; with ``~/codex-stuck`` present its logout ends well
  and changes nothing.
* opencode: logged out; login and logout are arrow-key menus, and "API key" asks for a key.
* cursor (agent): logged out; its login fails.
* omp: login and logout by number, and no command that tells who is logged in.
* goose: only its own setup screen. pi: not installed.
"""

from __future__ import annotations

import sys
from pathlib import Path

CLAUDE = """#!/bin/sh
m="$HOME/claude-in"
case "$1 $2" in
  "--version ") echo "2.1.356 (Claude Code)"; exit 0 ;;
  "-p /usage")  # what Garuda runs before the status command (acp/login_refresh.json)
    if [ -f "$m" ]; then
      echo '{"local_command": "usage", "result": "You are currently using your subscription to power your Claude Code usage"}'
      exit 0
    fi
    echo "Not logged in"; exit 1 ;;
  "auth status") if [ -f "$m" ]; then echo '{"loggedIn": true}'; exit 0; fi
    echo '{"loggedIn": false}'; exit 1 ;;
  "auth login")
    echo "Opening browser to sign in..."
    echo "If the browser didn't open, visit: https://claude.example.test/oauth/authorize?code=true"
    printf "Paste code here if prompted > "; read answer
    if [ "$answer" = "demo-ok" ]; then touch "$m"; echo "Login successful."; exit 0; fi
    echo "Invalid code. Please make sure the full code was copied"; exit 1 ;;
  "auth logout") rm -f "$m"; echo "Successfully logged out"; exit 0 ;;
esac
exit 2
"""

CODEX = """#!/bin/sh
m="$HOME/codex-in"
case "$1 $2" in
  "--version ") echo "codex-cli 0.171.0"; exit 0 ;;
  "login status") if [ -f "$m" ]; then echo "Logged in using ChatGPT"; exit 0; fi
    echo "Not logged in"; exit 1 ;;
  "login --device-auth")
    echo "Follow these steps to sign in with ChatGPT using device code authorization:"
    echo "1. Open this link in your browser and sign in to your account"
    echo "   https://auth.example.test/codex/device"
    echo "2. Enter this one-time code (expires in 15 minutes)"
    echo "   Q7RT-9KDMP"
    until [ -f "$HOME/codex-code-entered" ]; do sleep 0.2; done
    rm -f "$HOME/codex-code-entered"; touch "$m"; echo "Successfully logged in"; exit 0 ;;
  "login ")
    echo "Starting local login server on http://localhost:1455."
    echo "If your browser did not open, navigate to this URL to authenticate:"
    echo "https://auth.example.test/oauth/authorize?client_id=demo"
    sleep 300 ;;
  "logout ") [ -f "$HOME/codex-stuck" ] || rm -f "$m"; echo "Successfully logged out"; exit 0 ;;
esac
exit 2
"""

AGENT = """#!/bin/sh
case "$1" in
  --version) echo "2026.03.11"; exit 0 ;;
  status) echo "Not logged in"; exit 0 ;;
  login) echo "Could not reach the sign-in service: connection refused"; exit 1 ;;
  logout) echo "Not logged in"; exit 0 ;;
esac
exit 2
"""

OMP = """#!/bin/sh
case "$1 $2" in
  "--version ") echo "omp/18.16.0"; exit 0 ;;
  "login ") echo "Select a provider:"; echo "  1. Anthropic"; echo "  2. OpenAI"; echo
    printf "Enter number (1-2): "; read n; echo "Logged in to provider $n."; exit 0 ;;
  "auth-broker logout") echo "Select a provider to logout:"; echo "  1. Anthropic"; echo
    printf "Enter number (1-1): "; read n; echo "Logged out of provider $n."; exit 0 ;;
esac
exit 2
"""

VERSION = """#!/bin/sh
echo "{version}"
"""

#: Drawn the way the clack prompt library draws, which OpenCode uses.
OPENCODE = r'''#!{python}
import os, sys, termios, tty
MARK = os.path.expanduser("~/opencode-in")
def menu(title, options):
    at, old = 0, termios.tcgetattr(0)
    tty.setraw(0)
    def draw():
        rows = ["◆  " + title] + ["│  " + ("●" if i == at else "○") + " " + o for i, o in enumerate(options)] + ["└"]
        sys.stdout.write("\r\n".join(rows) + "\r\n"); sys.stdout.flush()
        return len(rows)
    lines = draw()
    try:
        while True:
            key = os.read(0, 8)
            if key == b"\r":
                return options[at]
            at = max(0, at - 1) if key == b"\x1b[A" else min(len(options) - 1, at + 1) if key == b"\x1b[B" else at
            sys.stdout.write("\x1b[%dA\x1b[J" % lines); lines = draw()
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, old)
args = sys.argv[1:]
if args == ["--version"]:
    print("2.3.2")
elif args == ["--standalone", "auth", "list"]:
    print("OpenAI  stored" if os.path.exists(MARK) else "No authenticated integrations")
elif args == ["auth", "login"]:
    menu("Select integration", ["OpenCode", "OpenAI", "GitHub Copilot"])
    if menu("Select login method", ["Sign in with an account", "API key"]) == "API key":
        print("◆  Enter your API key"); print("│  _"); print("└"); input()
    open(MARK, "w").close(); print("Done")
elif args == ["auth", "logout"]:
    menu("Select an account to log out", ["OpenAI"])
    os.path.exists(MARK) and os.remove(MARK); print("Done")
else:
    sys.exit(2)
'''

ROLES = {
    "planner": {"harness": "claude", "model_id": "opus", "fallback": [{"harness": "codex", "model_id": "gpt-codex"}]},
    "coder": {"harness": "codex", "model_id": "gpt-codex"},
    "reviewer": {"harness": "claude", "model_id": "opus"},
    "researcher": {"harness": "opencode", "model_id": "qwen3-coder"},
}
FLOW = "00000000-0000-0000-1274-000000000001"


def write_clis(root: Path) -> Path:
    bin_dir, home = root / "bin", root / "home"
    bin_dir.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    for name, body in {
        "claude": CLAUDE, "codex": CODEX, "agent": AGENT, "omp": OMP,
        "claude-agent-acp": VERSION.replace("{version}", "0.110.1"),
        "codex-acp": VERSION.replace("{version}", "@agentclientprotocol/codex-acp 2.9.0"),
        "goose": VERSION.replace("{version}", "1.14.0"),
        "opencode": OPENCODE.replace("{python}", sys.executable),
    }.items():
        path = bin_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    for mark in ("claude-in", "codex-in"):
        (home / mark).touch()
    return bin_dir


def write_config() -> None:
    from garuda.config import garuda_yaml as gy

    path = gy.user_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(gy.dump({"version": 1, "roles": ROLES}), encoding="utf-8")


def write_running_flow(sessions: Path, name: str = "pair") -> str:
    """A flow at work whose coder step runs on Codex."""
    from garuda.core.sessions import SessionStore
    from garuda.runtime import session_state

    store = SessionStore(sessions)
    store.begin(FLOW, task="Add CSV export to the reports page", model="flow", agent=f"flow:{name}",
                workspace="/tmp/project", name="csv-export")
    store.update_meta(FLOW, {"kind": "flow", "flow": {"name": name, "steps": ["build", "review"]},
                             "flow_state": "running", "state": session_state.started()})
    return FLOW


def write_limits() -> None:
    """Codex's last recorded limits: 18% of five hours and 81% of the week are left."""
    import time

    from garuda.observability.limits import LimitObservation, LimitStore, Window

    now = time.time()
    LimitStore().record(LimitObservation(
        harness="codex", harness_version="2.9.0", observed_at=now - 180, source="codex app-server",
        windows=(Window(name="primary", used_fraction=0.82, resets_at=now + 95 * 60, window_minutes=300),
                 Window(name="secondary", used_fraction=0.19, resets_at=now + 4 * 86400, window_minutes=10080))))


if __name__ == "__main__":
    root = Path(sys.argv[1])
    write_clis(root)
    if "--fresh" not in sys.argv:
        write_config()
        write_limits()
        write_running_flow(root / "sessions")
