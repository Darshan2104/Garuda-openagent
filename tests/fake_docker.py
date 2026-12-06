"""A stand-in ``docker`` executable for docker-mode check tests.

It logs each argv as a JSON line, answers ``image inspect`` (an image named
``missing*`` is absent, ``down*`` means the daemon does not answer), and runs
``run``'s command on the host in the directory the ``/workspace`` mount maps
``-w`` to, with only the ``-e`` environment. It does not confine anything: the
real-Docker tests prove the confinement. Containers a test seeds with
:func:`add_container` (a crashed Garuda's leftovers) are listed by
``container ls --filter label=K[=V]``, described by ``container inspect`` and
removed by ``rm``.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

LOCAL_IMAGE = "alpine:latest"

SCRIPT = r"""#!{python}
import json, os, sys
args = sys.argv[1:]
with open({log!r}, "a") as fh:
    fh.write(json.dumps(args) + "\n")
state = {state!r}
containers = json.load(open(state)) if os.path.exists(state) else []
if args[:2] == ["container", "ls"]:
    wanted = args[args.index("--filter") + 1].removeprefix("label=").split("=", 1)
    for row in containers:
        labels = row["Config"]["Labels"]
        if wanted[0] in labels and (len(wanted) == 1 or labels[wanted[0]] == wanted[1]):
            print(row["Id"])
    sys.exit(0)
if args[:2] == ["container", "inspect"]:
    print(json.dumps([row for row in containers if row["Id"] in args[2:]]))
    sys.exit(0)
if args[:2] == ["image", "inspect"]:
    if args[-1].startswith("missing"):
        sys.stderr.write("Error response from daemon: No such image: " + args[-1] + "\n")
        sys.exit(1)
    if args[-1].startswith("down"):
        sys.stderr.write("failed to connect to the docker API at unix:///x.sock\n")
        sys.exit(1)
    print("sha256:fake")
    sys.exit(0)
if args[:1] == ["rm"]:
    gone = set(args[1:])
    json.dump([row for row in containers if row["Id"] not in gone
               and row["Name"].lstrip("/") not in gone], open(state, "w"))
    sys.exit(0)
assert args[0] == "run", args
valued = {{"--name", "--pull", "--network", "--user", "--cap-drop", "--security-opt",
          "--tmpfs", "-e", "-v", "-w", "--label"}}
env, mounts, workdir, i = {{"PATH": os.environ.get("PATH", "")}}, {{}}, "/", 1
while i < len(args):
    arg = args[i]
    if arg in valued:
        value = args[i + 1]
        i += 2
        if arg == "-e":
            key, _, val = value.partition("=")
            env[key] = val
        elif arg == "-v":
            source, target = value.split(":")[:2]
            mounts[target] = source
        elif arg == "-w":
            workdir = value
    elif arg.startswith("-"):
        i += 1
    else:
        break
image, command = args[i], args[i + 1:]
for target, source in mounts.items():
    if workdir == target or workdir.startswith(target + "/"):
        os.chdir(source + workdir[len(target):])
env["FAKE_IMAGE"] = image
os.execvpe(command[0], command, env)
"""


def install(bin_dir: Path, monkeypatch) -> Path:
    """Put the fake first on PATH; returns the log of its argvs."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    log = bin_dir / "docker.log"
    docker = bin_dir / "docker"
    docker.write_text(
        SCRIPT.format(python=sys.executable, log=str(log), state=str(bin_dir / "containers.json"))
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return log


def add_container(bin_dir: Path, name: str, labels: dict) -> str:
    """Seed a container (as a crashed check left it) into the fake's daemon; its id."""
    state = bin_dir / "containers.json"
    rows = json.loads(state.read_text()) if state.exists() else []
    identity = f"{len(rows) + 1:064x}"
    rows.append({"Id": identity, "Name": f"/{name}", "Config": {"Labels": dict(labels)}})
    state.write_text(json.dumps(rows))
    return identity


def containers(bin_dir: Path) -> list[str]:
    """The names of the fake daemon's containers."""
    state = bin_dir / "containers.json"
    rows = json.loads(state.read_text()) if state.exists() else []
    return [row["Name"].lstrip("/") for row in rows]


def calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def real_image_available(image: str = LOCAL_IMAGE) -> bool:
    """Docker runs here and ``image`` is already local (tests never pull)."""
    from shutil import which

    docker = which("docker")
    if docker is None:
        return False
    try:
        return (
            subprocess.run([docker, "image", "inspect", image], capture_output=True, timeout=30).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
