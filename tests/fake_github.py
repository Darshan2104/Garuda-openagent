"""A stand-in ``gh`` first on PATH, and the GitHub behind it, for GitHub triggers (#1280).

``gh api graphql --include`` answers from a JSON file as GitHub does: newest or oldest
first, in pages with a cursor, open ones only when asked, with GitHub's own clock in the
``Date`` header. :meth:`GitHub.limit` and :meth:`GitHub.offline` break it. A local bare
repository serves the commits: the clone's config sends github.com's address there.
"""

import datetime as dt
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO = "owner/name"

SCRIPT = r'''#!{python}
import json, re, sys, time
from email.utils import formatdate
state = json.load(open({state!r}))
args = sys.argv[1:]
with open({log!r}, "a") as fh:
    fh.write(json.dumps(args) + "\n")
if args[:2] == ["auth", "git-credential"]:
    sys.exit(0)
assert args[:5] == ["api", "graphql", "--hostname", "github.com", "--include"], args
fields = dict(value.split("=", 1) for flag, value in zip(args[5::2], args[6::2])
              if flag == "--raw-field")
broken = state["broken"].pop(0) if state["broken"] else None
json.dump(state, open({state!r}, "w"))
if broken == "offline":
    sys.exit("error connecting to api.github.com")
def answer(status, body, **headers):
    print("HTTP/2.0 " + status)
    for name, value in dict(headers, Date=formatdate(state["clock"], usegmt=True)).items():
        print(name.replace("_", "-") + ": " + str(value))
    print()
    print(json.dumps(body), end="")
    if status != "200 OK" or "errors" in body:
        sys.exit("gh: " + json.dumps(body))
    sys.exit(0)
if broken:
    answer(broken["status"], broken["body"], **broken["headers"])
query = fields["query"]
assert fields["owner"] + "/" + fields["name"] == "owner/name"
kind = "pull" if "pullRequests(" in query else "issue"
order, way = re.search(r"orderBy:\{{field:(\w+),direction:(\w+)\}}", query).groups()
field = {{"CREATED_AT": "createdAt", "UPDATED_AT": "updatedAt"}}[order]
rows = [row for row in state["entries"] if row["kind"] == kind
        and ("states:OPEN" not in query or row["state"] == "OPEN")]
place = lambda row: [row[field], row["number"]]
rows.sort(key=place, reverse=way == "DESC")
if "after" in fields:
    last = json.loads(fields["after"])
    rows = [row for row in rows if (place(row) < last if way == "DESC" else place(row) > last)]
size = int(re.search(r"first:(\d+),after", query)[1])
page = rows[:size]
for row in page:
    events = [e for e in row.pop("events") if e["createdAt"] >= fields.get("since", "")]
    row["labels"] = {{"nodes": [{{"name": name}} for name in row["labels"]]}}
    if "timelineItems" in query:
        row["timelineItems"] = {{"pageInfo": {{"hasPreviousPage": len(events) > 100}},
                                "nodes": events[-100:]}}
answer("200 OK", {{"data": {{"repository": {{"entries": {{"nodes": page, "pageInfo": {{
    "hasNextPage": len(rows) > size,
    "endCursor": json.dumps(place(page[-1])) if page else None}}}}}}}}}})
'''


def stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(folder, *args) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(folder), *args],
        check=True, capture_output=True, text=True).stdout.strip()


class GitHub:
    def __init__(self, folder: Path, monkeypatch, clock: float = 1_800_000_000):
        folder.mkdir()
        self.state, self.log, self.clock = folder / "state.json", folder / "calls.log", clock
        self.entries: dict[int, dict] = {}
        self._ids = 0
        self._save()
        script = folder / "bin" / "gh"
        script.parent.mkdir()
        script.write_text(SCRIPT.format(python=sys.executable, state=str(self.state),
                                        log=str(self.log)))
        script.chmod(0o755)
        monkeypatch.setenv("PATH", str(script.parent), prepend=":")
        assert shutil.which("gh") == str(script)  # never the real one

    def _save(self, broken=None):
        if broken is None:  # what the script has not used up
            broken = json.loads(self.state.read_text())["broken"] if self.state.exists() else []
        self.state.write_text(json.dumps({"clock": self.clock, "broken": broken,
                                          "entries": list(self.entries.values())}))

    def calls(self) -> list[list[str]]:
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def later(self, seconds: float = 60):
        self.clock += seconds
        self._save()

    def _touch(self, number: int, **changes):
        self.entries[number].update(changes, updatedAt=stamp(self.clock))
        self._save()

    def open(self, number: int, *, kind="pull", by="alice", commit="a" * 40, fork=False, body="Body.",
             title="Title", base="b" * 40):
        self.entries[number] = {
            "kind": kind, "number": number, "title": title, "body": body, "state": "OPEN",
            "createdAt": stamp(self.clock), "labels": [], "events": [],
            "author": by and {"__typename": "Bot" if by.endswith("[bot]") else "User",
                              "login": by.removesuffix("[bot]")}}
        if kind == "pull":
            self.entries[number].update(isCrossRepository=fork, headRefOid=commit, baseRefOid=base,
                                        headRefName="topic", baseRefName="main")
        self._touch(number)

    def push(self, number: int, commit: str):
        self._touch(number, headRefOid=commit)

    def comment(self, number: int):
        self._touch(number)

    def close(self, number: int):
        self._touch(number, state="CLOSED")

    def reopen(self, number: int):
        self._touch(number, state="OPEN")

    def label(self, number: int, name: str):
        self._ids += 1
        row = self.entries[number]
        row["events"].append({"id": f"LE_{self._ids}", "createdAt": stamp(self.clock),
                              "label": {"name": name}})
        self._touch(number, labels=[*row["labels"], name])

    def unlabel(self, number: int, name: str):
        self._touch(number, labels=[x for x in self.entries[number]["labels"] if x != name])

    def _break(self, times, what):
        self._save([what] * times)

    def offline(self, times=1):
        self._break(times, "offline")

    def limit(self, status="403 Forbidden", times=1, message="You have exceeded a secondary rate limit",
              **headers):
        body = ({"data": None, "errors": [{"type": "RATE_LIMITED", "message": message}]}
                if status == "200 OK" else {"message": message})
        self._break(times, {"status": status, "body": body, "headers": headers})


class Repository:
    """The user's clone, and GitHub's copy with one pull request's commits in it."""

    def __init__(self, folder: Path):
        folder.mkdir()
        self.remote, self.clone, self.author = (folder / n for n in ("name.git", "clone", "author"))
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        git(self.remote, "config", "uploadpack.allowAnySHA1InWant", "true")
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.author)], check=True)
        self.base = self.commit("main", {"a.txt": "a\n"})
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.clone)], check=True)
        git(self.clone, "remote", "set-url", "origin", f"git@github.com:{REPO}.git")
        git(self.clone, "config", f"url.file://{self.remote}.insteadOf",
            f"https://github.com/{REPO}.git")

    def commit(self, branch: str, files: dict[str, str]) -> str:
        """Push a commit with ``files`` to ``branch`` of GitHub's copy; its id."""
        if branch != "main":
            git(self.author, "checkout", "-q", "-B", branch)
        for name, text in files.items():
            path = self.author / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(0o755)
        git(self.author, "add", "-A")
        git(self.author, "commit", "-q", "-m", "change")
        git(self.author, "push", "-q", "--force", str(self.remote), f"HEAD:refs/heads/{branch}")
        return git(self.author, "rev-parse", "HEAD")
