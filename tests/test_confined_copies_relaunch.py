"""A relaunch on the same holder is safe (#1187 review): the launcher rebuilds
``<holder>/state`` on every launch, never follows a symlink a session left there,
and reads its spec from beside the holder, where no session can rewrite it."""

import errno
import json
import os
import stat
import subprocess
import sys
import time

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
    assert inside.exists()  # validated before anything is unlinked: a refused spec stays
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(inside.read_text())
    argv[argv.index(str(inside))] = str(elsewhere)
    done = subprocess.run(argv, cwd=holder / "work", capture_output=True, text=True, timeout=60)
    assert done.returncode == 126 and "started" not in done.stdout
    assert elsewhere.exists()
    argv[argv.index(str(elsewhere))] = str(inside)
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
    # the private state root is derived, never read: a spec naming one is refused
    for own in (str(sibling.parent / "state"), str(holder / "state")):
        assert not cc.valid_spec({**spec, "own_state": own}, str(holder)), own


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
    """A live session rewrites its holder's spec after the next launch's ``wrap`` and
    before that launcher reads it. Before the fix the spec was ``<holder>/confine.json``,
    which the session can write, so the next launch saw what the genuine spec hides;
    now the spec beside the holder is out of the session's reach and nothing else is read."""
    holder, sibling = _holder(tmp_path)
    secret = tmp_path / "garuda-root"
    secret.mkdir()
    (secret / "record").write_text("secret\n")
    spec = cc.session_spec(holder, None, hidden=[str(secret)], home=str(tmp_path / "nohome"))
    assert os.path.realpath(secret) in spec["hide"]
    widened = {**spec, "hide": [p for p in spec["hide"] if p != os.path.realpath(secret)]}
    beside = str(holder.parent / f".{holder.name}.confine.json")  # where the spec lives now
    live = r'''
import json, os, sys, time
open("ready", "w").close()
while not os.path.exists("go"):
    time.sleep(0.05)
out = {}
for path in (os.path.join(os.path.dirname(os.getcwd()), "confine.json"), sys.argv[2]):
    try:
        with open(path, "w") as handle:
            handle.write(sys.argv[1])
        out[path] = "written"
    except OSError as exc:
        out[path] = exc.errno
print(json.dumps(out))
'''
    read = ("import sys\ntry:\n    print(open(sys.argv[1]).read(), end='')\n"
            "except OSError as exc:\n    print('refused', exc.errno)\n")
    first = subprocess.Popen(
        cc.wrap([sys.executable, "-c", live, json.dumps(widened), beside], spec),
        cwd=holder / "work", stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 60
        while not (holder / "work" / "ready").exists() and first.poll() is None:
            assert time.monotonic() < deadline, "the first session never started"
            time.sleep(0.05)
        argv = cc.wrap([sys.executable, "-c", read, str(secret / "record")], spec)  # the next
        (holder / "work" / "go").write_text("")
        out, err = first.communicate(timeout=60)
    finally:
        if first.poll() is None:
            first.kill()
            first.wait()
    assert first.returncode == 0, err
    assert json.loads(out)[beside] != "written"
    second = subprocess.run(argv, cwd=holder / "work", capture_output=True, text=True,
                            timeout=60)
    assert second.returncode == 0, second.stderr  # it ran, with the genuine spec
    assert second.stdout.startswith("refused"), second.stdout
    assert beside == cc.spec_path(str(holder)) and not os.path.exists(beside)  # consumed
    assert (sibling / "f").read_text() == "sibling\n"


@confinable
def test_a_spec_planted_where_it_used_to_live_widens_nothing(tmp_path):
    """Before the fix the launcher read ``<holder>/confine.json``. A session can plant
    a spec there that covers an outside directory with ``<holder>/state/0``, and plant
    that as a symlink to a victim: the next launch would then attach the victim
    writable. The launcher must read only the genuine spec beside the holder."""
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    victim = tmp_path / "victim"
    victim.mkdir()
    landing = tmp_path / "landing"
    landing.mkdir()
    widened = {**spec, "state": [{"path": str(landing), "private": None}]}
    code = ("import sys\ntry:\n    open(sys.argv[1], 'w').write('escaped')\n"
            "except OSError:\n    pass\nprint('ran')\n")
    argv = cc.wrap([sys.executable, "-c", code, str(landing / "x")], spec)
    # what the last session could leave in its holder (it writes the holder)
    (holder / "confine.json").write_text(json.dumps(widened))
    (holder / "state").mkdir()
    (holder / "state" / "0").symlink_to(victim)
    done = subprocess.run(argv, cwd=holder / "work", capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout == "ran\n", done.stderr
    assert not (victim / "x").exists()
    assert not (landing / "x").exists()


@confinable
def test_a_launch_consumes_its_spec_file(tmp_path):
    home = _home(tmp_path)
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, "claude", home=str(home))
    done = _inside(spec, "pass", cwd=holder / "work", env={"HOME": str(home)})
    assert done.returncode == 0, done.stderr
    assert not [n for n in os.listdir(holder.parent) if n.endswith(".confine.json")]


#: Deeper than Python's recursion limit, the descriptor limit the probes set and PATH_MAX
#: (each level adds two bytes to a path).
DEEP = 2500
_LOW_DESCRIPTORS = ("import resource, sys\n"
                    "resource.setrlimit(resource.RLIMIT_NOFILE,"
                    " (32, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))\n"
                    "from garuda.runtime import copy_confinement as cc\n")


def _deep(top, depth, mode=0o500):
    """``depth`` nested directories ``d`` under ``top``, each left ``mode`` (frozen)."""
    current = os.open(top, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for _ in range(depth):
            os.mkdir("d", dir_fd=current)
            child = os.open("d", os.O_RDONLY | os.O_DIRECTORY, dir_fd=current)
            os.fchmod(current, mode)
            os.close(current)
            current = child
        os.fchmod(current, mode)
    finally:
        os.close(current)


def _with_few_descriptors(code, *args):
    return subprocess.run([sys.executable, "-c", _LOW_DESCRIPTORS + code, *map(str, args)],
                          cwd=os.path.dirname(os.path.dirname(os.path.dirname(cc.__file__))),
                          capture_output=True, text=True, timeout=300)


def test_a_deep_frozen_state_tree_never_blocks_a_relaunch(tmp_path):
    """The last session can leave ``<holder>/state`` nested deeper than the recursion
    limit or the open-descriptor limit, read-only: the next launch still rebuilds it."""
    holder, _sibling = _holder(tmp_path)
    (holder / "state").mkdir()
    _deep(holder / "state", DEEP)
    done = _with_few_descriptors("cc._fresh_state(sys.argv[1])\n", holder)
    assert done.returncode == 0, done.stderr[-2000:]
    assert list((holder / "state").iterdir()) == []


def test_thaw_reaches_the_bottom_of_a_deep_tree(tmp_path):
    copy = tmp_path / "copy"
    copy.mkdir()
    _deep(copy, DEEP)
    done = _with_few_descriptors("cc.thaw(sys.argv[1])\n", copy)
    assert done.returncode == 0, done.stderr[-2000:]
    current, depth = os.open(copy, os.O_RDONLY | os.O_DIRECTORY), 0
    try:
        while True:
            assert stat.S_IMODE(os.fstat(current).st_mode) & 0o700 == 0o700, depth
            try:
                child = os.open("d", os.O_RDONLY | os.O_DIRECTORY, dir_fd=current)
            except FileNotFoundError:
                break
            os.close(current)
            current, depth = child, depth + 1
    finally:
        os.close(current)
    assert depth == DEEP
    parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        cc._remove_beneath(parent, "copy")
    finally:
        os.close(parent)


def test_thaw_never_chmods_a_symlink_swapped_in_while_it_runs(tmp_path, monkeypatch):
    """A directory replaced by a symlink between the walk seeing it and the chmod:
    the chmod must land on the directory that was seen, never the link's target."""
    copy = tmp_path / "copy"
    (copy / "x" / "y").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    for path in (outside, copy / "x" / "y", copy / "x", copy):
        path.chmod(0o500)
    # How thaw changes a mode: chmod of an O_PATH descriptor's /proc link (Linux), or
    # fchmod of a descriptor opened O_NOFOLLOW where there is no O_PATH (macOS).
    changer = "chmod" if getattr(os, "O_PATH", 0) else "fchmod"
    chmod, change, calls = os.chmod, getattr(os, changer), []

    def swapping(target, mode, *args, **kwargs):
        calls.append(target)
        if len(calls) == 2:  # the first directory beneath the top
            chmod(copy, 0o700)
            os.rename(copy / "x", copy / "seen")
            os.symlink(outside, copy / "x")
        return change(target, mode, *args, **kwargs)

    monkeypatch.setattr(os, changer, swapping)
    cc.thaw(copy)
    monkeypatch.undo()
    assert len(calls) >= 2
    assert stat.S_IMODE(outside.stat().st_mode) == 0o500
    assert stat.S_IMODE((copy / "seen").stat().st_mode) & 0o700 == 0o700
    outside.chmod(0o700)


def test_a_removed_confined_copy_leaves_no_spec_beside_it(tmp_path):
    """A copy whose launch never ran (or never got as far as reading its spec) leaves
    ``<copies>/.<hex>.confine.json``; removing the copy on the confined path removes
    it too, and with the setting off the removal is exactly as before."""
    from garuda.flows import delegate_edit

    for frozen in (True, False):
        holder, _sibling = _holder(tmp_path / str(frozen))
        spec_file = cc.spec_path(str(holder))
        with open(spec_file, "w") as handle:
            handle.write("{}")
        delegate_edit._remove(holder, frozen=frozen)
        assert not holder.exists()
        assert os.path.exists(spec_file) is not frozen
