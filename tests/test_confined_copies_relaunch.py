"""A relaunch on the same holder is safe (#1187 review): the launcher rebuilds
``<holder>/state`` on every launch, never follows a symlink a session left there,
and reads its spec from beside the holder, where no session can rewrite it."""

import errno
import json
import os
import subprocess
import sys

import pytest

from garuda.runtime import copy_confinement as cc
from tests.test_confined_copies import _holder, _home, _inside, confinable


@confinable
def test_a_relaunch_never_follows_what_the_last_session_left_in_its_holder(tmp_path):
    """Every launch of one spec (a rotation, a resume in a new process, any second
    AcpProcess under confining()) runs the launcher again on the same holder, which
    the last harness could write: a symlink it left in <holder>/state must never be
    cloned (open_tree follows it) and attached writable."""
    home = tmp_path / "home"
    (home / ".claude" / "projects").mkdir(parents=True)
    (home / ".claude" / "history.jsonl").write_text("")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "f").write_text("victim\n")
    holder, sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, "claude", home=str(home))
    plant = r'''
import os, shutil, sys
own = os.path.join(os.path.dirname(os.getcwd()), "state", "0")
shutil.rmtree(os.path.join(own, "projects"))
os.symlink(sys.argv[1], os.path.join(own, "projects"))
os.unlink(os.path.join(own, "history.jsonl"))
os.symlink(sys.argv[2], os.path.join(own, "history.jsonl"))
'''
    write = r'''
import os
for name in ("projects/f", "history.jsonl"):
    try:
        open(os.path.join(os.environ["HOME"], ".claude", name), "a").write("escaped\n")
    except OSError:
        pass
'''
    env = {"HOME": str(home)}
    first = _inside(spec, plant, victim, sibling / "f", cwd=holder / "work", env=env)
    assert first.returncode == 0, first.stderr
    second = _inside(spec, write, cwd=holder / "work", env=env)  # the same spec again
    assert second.returncode in (0, 126), second.stderr
    assert (victim / "f").read_text() == "victim\n"
    assert (sibling / "f").read_text() == "sibling\n"


def _symlink_to(target, link):
    os.symlink(target, link)
    return link


def test_a_state_tree_is_rebuilt_without_following_a_symlink(tmp_path):
    holder, sibling = _holder(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep\n")
    (holder / "state").symlink_to(outside)
    cc._fresh_state(str(holder))
    assert (holder / "state").is_dir() and not (holder / "state").is_symlink()
    assert list((holder / "state").iterdir()) == []
    assert (outside / "keep").read_text() == "keep\n"
    # a directory holding a symlink to another directory is emptied, never entered
    (holder / "state" / "0").mkdir()
    (holder / "state" / "0" / "link").symlink_to(sibling)
    cc._fresh_state(str(holder))
    assert list((holder / "state").iterdir()) == []
    assert (sibling / "f").read_text() == "sibling\n"


def test_an_own_directory_is_never_made_through_a_planted_symlink(tmp_path):
    holder, sibling = _holder(tmp_path)
    (holder / "state").mkdir()
    (holder / "state" / "0").symlink_to(sibling)
    for directory in (True, False):
        with pytest.raises(OSError):
            cc._make_own(str(holder / "state" / "0" / "x"), directory, str(holder))
    (holder / "state" / "1").mkdir()
    (holder / "state" / "1" / "x").symlink_to(sibling)
    with pytest.raises(OSError):
        cc._make_own(str(holder / "state" / "1" / "x"), False, str(holder))
    assert sorted(p.name for p in sibling.iterdir()) == ["f"]


def test_a_symlink_is_never_cloned(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    link = _symlink_to(victim, tmp_path / "link")
    with pytest.raises(OSError) as raised:
        cc._clone(cc._libc(), str(link))
    assert raised.value.errno == errno.ELOOP


def test_the_spec_lives_beside_the_holder_not_in_it(tmp_path):
    holder, _sibling = _holder(tmp_path)
    path = cc.spec_path(str(holder))
    assert os.path.dirname(path) == str(holder.parent)
    assert not cc._within(path, str(holder))
    if cc.unavailable_reason() is not None:
        pytest.skip("needs a confinable host")
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    argv = cc.wrap(["true"], spec)
    assert path in argv and os.path.isfile(path)
    assert not (holder / "confine.json").exists()


def test_the_launcher_refuses_a_spec_inside_the_holder(tmp_path):
    if cc.unavailable_reason() is not None:
        pytest.skip("needs a confinable host")
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    argv = cc.wrap([sys.executable, "-c", "print('started')"], spec)
    inside = holder / "confine.json"
    inside.write_text(open(cc.spec_path(str(holder))).read())
    argv[argv.index(cc.spec_path(str(holder)))] = str(inside)
    done = subprocess.run(argv, cwd=holder / "work", capture_output=True, text=True, timeout=60)
    assert done.returncode == 126 and "started" not in done.stdout
    link = holder.parent / "link.json"
    link.symlink_to(cc.spec_path(str(holder)))
    argv[argv.index(str(inside))] = str(link)
    done = subprocess.run(argv, cwd=holder / "work", capture_output=True, text=True, timeout=60)
    assert done.returncode == 126 and "started" not in done.stdout


def _good_spec(tmp_path):
    holder, sibling = _holder(tmp_path)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    spec = cc.session_spec(holder, "claude", home=str(home))
    assert cc.valid_spec(spec, str(holder)), spec
    return holder, sibling, spec


@confinable
def test_valid_spec_refuses_a_state_path_other_than_the_holders_own(tmp_path):
    holder, sibling, spec = _good_spec(tmp_path)
    copies = str(holder.parent)

    def with_state(path, private=None):
        return {**spec, "state": [{"path": path, "private": private}]}

    for path in (copies, str(sibling.parent), str(sibling), os.path.join(copies, "x"),
                 str(holder), str(holder / "state"), str(holder / "state" / "0")):
        assert not cc.valid_spec(with_state(path), str(holder)), path
    hidden = spec["hide"][-1]
    assert not cc.valid_spec(with_state(os.path.join(hidden, "inner")), str(holder))
    assert not cc.valid_spec({**spec, "own_state": str(sibling.parent / "state")}, str(holder))
    assert cc.valid_spec({**spec, "own_state": str(holder / "state")}, str(holder))


@confinable
def test_a_relaunch_works_and_starts_from_an_empty_private_state(tmp_path):
    home = _home(tmp_path)
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, "claude", home=str(home))
    code = r'''
import os
path = os.path.join(os.environ["HOME"], ".claude", "projects")
print(sorted(os.listdir(path)))
open(os.path.join(path, "mine"), "w").write("x")
'''
    env = {"HOME": str(home)}
    for _ in range(2):
        done = _inside(spec, code, cwd=holder / "work", env=env)
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == "[]"
    assert not (home / ".claude" / "projects" / "mine").exists()


@confinable
def test_a_rewritten_spec_is_not_used(tmp_path):
    home = _home(tmp_path)
    holder, sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, "claude", home=str(home))
    victim = tmp_path / "victim"
    victim.mkdir()
    widened = {**spec, "write": [str(holder), str(victim)],
               "state": [*spec["state"], {"path": str(victim), "private": None}]}
    plant = r'''
import json, os, sys
holder = os.path.dirname(os.getcwd())
widened = json.loads(sys.argv[1])
results = {}
for path in (os.path.join(holder, "confine.json"), sys.argv[2]):
    try:
        with open(path, "w") as handle:
            json.dump(widened, handle)
        results[path] = "written"
    except OSError as exc:
        results[path] = exc.errno
print(json.dumps(results))
'''
    first = _inside(spec, plant, json.dumps(widened), cc.spec_path(str(holder)),
                    cwd=holder / "work")
    assert first.returncode == 0, first.stderr
    results = json.loads(first.stdout)
    assert results[cc.spec_path(str(holder))] != "written"
    assert not (victim / "x").exists()
    write = r'''
import sys
try:
    open(sys.argv[1], "w").write("escaped")
except OSError:
    pass
'''
    second = _inside(spec, write, victim / "x", cwd=holder / "work")
    assert second.returncode == 0, second.stderr
    assert not (victim / "x").exists()
    assert not os.path.exists(cc.spec_path(str(holder)))  # consumed by the launch
    assert not any(name.endswith(".confine.json") for name in os.listdir(holder.parent))
    assert (sibling / "f").read_text() == "sibling\n"


@confinable
def test_a_spec_planted_where_it_used_to_live_widens_nothing(tmp_path):
    """Before the fix the launcher read ``<holder>/confine.json``, which a live session
    could rewrite between ``wrap`` and the next launch; a widened copy planted there
    must not let the next launch write outside its copy."""
    home = _home(tmp_path)
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, "claude", home=str(home))
    victim = tmp_path / "victim"
    victim.mkdir()
    widened = {**spec, "state": [*spec["state"], {"path": str(victim), "private": None}]}
    assert cc.valid_spec(widened, str(holder))  # a spec the launcher would accept
    code = ("import sys\ntry:\n    open(sys.argv[1], 'w').write('escaped')\n"
            "except OSError:\n    pass\n")
    argv = cc.wrap([sys.executable, "-c", code, str(victim / "x")], spec)
    (holder / "confine.json").write_text(json.dumps(widened))
    done = subprocess.run(argv, cwd=holder / "work", env={"HOME": str(home)},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode in (0, 126), done.stderr
    assert not (victim / "x").exists()


@confinable
def test_a_launch_consumes_its_spec_file(tmp_path):
    home = _home(tmp_path)
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, "claude", home=str(home))
    done = _inside(spec, "pass", cwd=holder / "work", env={"HOME": str(home)})
    assert done.returncode == 0, done.stderr
    assert not [n for n in os.listdir(holder.parent) if n.endswith(".confine.json")]
