"""A stand-in for the ``docker`` client, for owned read-only sessions without a daemon.

:func:`install` writes an executable ``docker`` that knows the few commands
:mod:`garuda.workspace.owned_confinement` runs. A "container" is a JSON file under its
state folder, so it outlives the client that started it, as a daemon's would; ``start``
runs its command on the host in the mounted workspace. It isolates nothing: the opt-in
live tests prove that part. Files in the state folder steer it: ``down`` (no daemon),
``keep-run`` (a run container cannot be removed), ``hold-create`` and ``hold-start``
(the command says ``held-...`` and waits).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

MISSING = "not-here:local"

SCRIPT = '''#!{python}
import json, os, secrets, subprocess, sys, time
from pathlib import Path
state = Path({state!r})
args = sys.argv[1:]

def fail(text, code=1):
    print(text, file=sys.stderr)
    raise SystemExit(code)

def found(ref):
    for path in state.glob("*.json"):
        row = json.loads(path.read_text())
        if ref in (row["id"], row["name"]):
            return path, row
    fail("No such container: " + ref)

def save(path, row):
    # Whole or not at all: another client may read it at any moment.
    part = path.with_suffix("." + secrets.token_hex(4) + ".part")
    part.write_text(json.dumps(row))
    part.replace(path)

def hold(name):
    if (state / ("hold-" + name)).exists():
        (state / ("held-" + name)).touch()
        while (state / ("hold-" + name)).exists():
            time.sleep(.02)

if (state / "down").exists():
    fail("Cannot connect to the Docker daemon")
if args[:1] == ["version"]:
    print("29")
elif args[:2] == ["image", "inspect"]:
    if args[-1] == {missing!r}:
        fail("No such image")
    print("sha256:1")
elif args[:1] == ["create"]:
    hold("create")
    row, rest = {{"id": secrets.token_hex(32), "labels": {{}}, "started": False}}, args[1:]
    while rest[0].startswith("-"):
        option = rest.pop(0)
        if option in ("-i", "--read-only"):
            continue
        value = rest.pop(0)
        if option == "--name":
            row["name"] = value
        elif option == "--label":
            key, _, row["labels"][key] = value.partition("=")
        elif option == "-v" and value.endswith(":/workspace:ro"):
            row["workspace"] = value.removesuffix(":/workspace:ro")
    if rest[0] == {missing!r}:
        fail("No such image")
    row["command"] = rest[1:]
    save(state / (row["id"] + ".json"), row)
    print(row["id"])
elif args[:1] == ["start"]:
    path, row = found(args[-1])
    save(path, {{**row, "started": True}})
    if row["name"].endswith("-probe"):
        hold("start")
        raise SystemExit(0)
    os.chdir(row["workspace"])
    os.execvp(row["command"][0], row["command"])
elif args[:2] == ["container", "ls"]:
    wanted = [a.removeprefix("name=^/").removesuffix("$") for a in args if a.startswith("name=")]
    for path in state.glob("*.json"):
        row = json.loads(path.read_text())
        if row["name"] in wanted and (row["started"] or "status=running" not in args):
            print(row["id"])
elif args[:1] == ["inspect"]:
    print(json.dumps(found(args[-1])[1]["labels"]))
elif args[:1] == ["rm"]:
    path, row = found(args[-1])
    if row["name"].endswith("-run") and (state / "keep-run").exists():
        fail("the container is busy")
    path.unlink()
else:
    fail("unexpected: " + " ".join(args), 2)
'''


def install(root: Path, monkeypatch) -> Path:
    """Put the client first on ``PATH``; its state folder."""
    state = root / "docker-state"
    bin_dir = root / "docker-bin"
    state.mkdir(parents=True)
    bin_dir.mkdir()
    client = bin_dir / "docker"
    client.write_text(SCRIPT.format(python=sys.executable, state=str(state), missing=MISSING))
    client.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return state
