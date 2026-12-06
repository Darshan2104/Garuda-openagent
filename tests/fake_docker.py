"""A stand-in ``docker`` executable for docker-mode check tests.

It logs each argv as a JSON line, answers ``image inspect`` (an image named
``missing*`` is absent, ``down*`` means the daemon does not answer), accepts
``rm``, and runs ``run``'s command on the host in the directory the
``/workspace`` mount maps ``-w`` to, with only the ``-e`` environment. It does
not confine anything: the real-Docker tests prove the confinement.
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
    sys.exit(0)
assert args[0] == "run", args
valued = {{"--name", "--pull", "--network", "--user", "--cap-drop", "--security-opt",
          "--tmpfs", "-e", "-v", "-w"}}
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
    docker.write_text(SCRIPT.format(python=sys.executable, log=str(log)))
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return log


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
