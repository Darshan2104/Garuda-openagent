"""GitHub: a pull request or an issue was opened, updated or labelled (#1280).

Every poll asks GitHub's GraphQL API through the ``gh`` command the user is logged in
to (``gh api graphql``, an argument list, no shell). Garuda never sees the token.

**Nothing is missed and nothing old starts.** The state holds:

- ``start``: GitHub's own clock when the trigger began to look. Older things only
  count as already there;
- ``since``: how far a complete look has come. A look reads back from the newest entry
  to a little before ``since``. When a burst is longer than one poll may take, ``scan``
  keeps the page to go on from and ``since`` stays, so the next poll reads the rest;
- ``floor`` (``opened``): the highest number that existed at the start;
- ``heads`` (``updated``): the last commit seen of every open pull request;
- ``wait``: until when GitHub asked us not to call it again.

An entry read twice has the same key, so it counts once.

Everything in an answer except ids, numbers and commits is text from strangers. It goes
only into ``Event.data``. A pull request's commit reaches Git only after it is checked to
be 40 hex digits.
"""

from __future__ import annotations

import copy
import datetime as _dt
import json
import re
import time
from dataclasses import dataclass

from garuda.triggers.sources import Event, Poll, Source

EVENTS = ("pull_request.opened", "pull_request.updated", "pull_request.labeled",
          "issue.opened", "issue.labeled")
_FIELDS = ("repo", "event", "label", "authors", "forks")
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}")
_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}(?:\[bot\])?")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_NODE_ID = re.compile(r"[A-Za-z0-9_=+/-]{1,200}")

#: One poll's own limit; the shared code allows 30 seconds.
POLL_SEC = 25
#: No new page is asked for with less time than this left.
_PAGE_SEC = 8
PAGE = 50
#: How far behind ``since`` a look reads again: GitHub's answers can lag a little.
OVERLAP_SEC = 120
#: Waits when GitHub limits us without saying for how long; doubled each time.
BACKOFF_SEC = (60, 3600)

_PULL = "isCrossRepository headRefOid baseRefOid headRefName baseRefName"
_QUERY = """query($owner:String!,$name:String!,$after:String%(vars)s){
 repository(owner:$owner,name:$name){entries:%(kind)s(first:%(page)d,after:$after%(args)s){
  pageInfo{hasNextPage endCursor}
  nodes{number title body createdAt updatedAt state author{__typename login} %(fields)s}}}}"""
_LABELS = """labels(first:100){nodes{name}}
 timelineItems(last:100,itemTypes:[LABELED_EVENT],since:$since){pageInfo{hasPreviousPage}
  nodes{... on LabeledEvent{id createdAt label{name}}}}"""


@dataclass(frozen=True)
class Spec:
    repo: str
    kind: str  # pull_request or issue
    action: str  # opened, updated or labeled
    authors: tuple[str, ...]
    label: str | None = None
    forks: bool = False


class GitHubError(Exception):
    """GitHub or ``gh`` did not give a usable answer; the next poll asks again."""


class _Limited(Exception):
    def __init__(self, seconds: float | None):
        super().__init__("GitHub's rate limit")
        self.seconds = seconds


class GitHubSource(Source):
    name = "github"

    def parse(self, raw) -> Spec:
        if not isinstance(raw, dict):
            raise ValueError("must be a mapping with repo, event and authors")
        unknown = sorted(str(key) for key in raw if key not in _FIELDS)
        if unknown:
            raise ValueError(f"unknown key(s) {', '.join(unknown)}; use {', '.join(_FIELDS)}")
        repo, event = raw.get("repo"), raw.get("event")
        if not isinstance(repo, str) or not _REPO.fullmatch(repo) or repo.endswith(".git"):
            raise ValueError("repo must be owner/name, as in github.com/owner/name")
        if event not in EVENTS:
            raise ValueError(f"event must be one of {', '.join(EVENTS)}")
        kind, action = event.split(".")
        authors = raw.get("authors")
        if (not isinstance(authors, list) or not 0 < len(authors) <= 100
                or any(not isinstance(a, str) or not _LOGIN.fullmatch(a) for a in authors)):
            raise ValueError("authors is required: a list of the GitHub logins whose pull requests "
                             "or issues may start the flow, such as [alice, bob]")
        label = raw.get("label")
        if (action == "labeled") != ("label" in raw):
            raise ValueError("label is required for the labeled events and used only there")
        if label is not None and (not isinstance(label, str) or not label.strip()
                                  or len(label) > 50 or not label.isprintable()):
            raise ValueError("label must be the label's name, at most 50 characters")
        if action == "labeled" and label is None:
            raise ValueError("label is required for the labeled events")
        forks = raw.get("forks", False)
        if type(forks) is not bool or ("forks" in raw and kind != "pull_request"):
            raise ValueError("forks must be true or false, and is only for pull requests")
        return Spec(repo, kind, action, tuple(a.lower() for a in authors), label, forks)

    def describe(self, spec: Spec) -> str:
        return (f"{_noun(spec)} {spec.action} in {spec.repo}"
                + (f", label {spec.label}" if spec.label else "")
                + f", by {', '.join(spec.authors)}" + (", forks too" if spec.forks else ""))

    def poll(self, spec: Spec, state: dict | None, now: float) -> Poll:
        state = copy.deepcopy(state or {})  # the caller compares its own with the saved one
        wait = state.get("wait")
        if wait and 0 < wait["until"] - now <= 2 * BACKOFF_SEC[1]:
            return Poll(state=state, note=_waiting(wait["until"]))
        look = _Look(spec, state, time.monotonic() + POLL_SEC)
        note = None
        try:
            look.run()
        except _Limited as limit:
            step = min(max(BACKOFF_SEC[0], 2 * (wait or {}).get("step", 0)), BACKOFF_SEC[1])
            seconds = min(max(limit.seconds or step, 1), BACKOFF_SEC[1] + 60)
            state["wait"] = {"until": now + seconds, "step": step}
            note = _waiting(now + seconds)
        except GitHubError:
            if not look.pages:
                raise  # nothing was learned: the state stays as it was
            note = "GitHub stopped answering; the next look goes on from there"
        else:
            state.pop("wait", None)
            if state.get("scan"):
                note = "more to read than fits in one look; the next one goes on from there"
        found = sorted(look.events, key=lambda pair: pair[0])
        return Poll(tuple(event for _, event in found), state, note)

    def docker_only(self, spec: Spec, event: Event) -> bool:
        # Anything but a clear "not a fork" is treated as one.
        return spec.kind == "pull_request" and event.facts.get("fork") is not False

    def workspace(self, spec: Spec, event: Event, workspace: str) -> str:
        facts = event.facts
        if not facts:
            raise ValueError(f"a GitHub trigger runs for {_noun(spec, one=True)}, so it cannot be "
                             "started by hand; it starts when GitHub has a new event")
        if spec.kind == "issue":
            return workspace
        if self.docker_only(spec, event) and not spec.forks:
            raise ValueError("the pull request is from a fork, and `forks` is not true")
        from garuda.workspace.pull_requests import checkout

        return checkout(workspace, spec.repo, facts["number"], facts["commit"], facts["base"])


def _noun(spec: Spec, *, one: bool = False) -> str:
    noun = spec.kind.replace("_", " ")
    return (f"{'an' if noun == 'issue' else 'a'} {noun}") if one else noun


def _waiting(until: float) -> str:
    return "rate limited by GitHub until " + time.strftime("%H:%M", time.localtime(until))


# -- one look ------------------------------------------------------------------------------

class _Look:
    """Reads pages into ``events`` and moves ``state`` after each page that was read."""

    def __init__(self, spec: Spec, state: dict, deadline: float):
        self.spec, self.state, self.deadline = spec, state, deadline
        self.events: list[tuple[int, Event]] = []
        self.pages = 0

    def run(self) -> None:
        state, spec = self.state, self.spec
        if "since" not in state:
            if spec.action != "updated":
                entries, clock = self._page(None, None)
                numbers = [entry["number"] for entry in entries["nodes"]]
                state.update(start=clock, since=clock, floor=max(numbers, default=0))
                return
            # The commits of all open pull requests, over as many polls as it takes.
            state.setdefault("heads", {})
            self._scan(None, lambda entry: state["heads"].update(
                {str(entry["number"]): entry["commit"]}))
            return
        self._scan(state["since"] - OVERLAP_SEC, self._entry)

    def _scan(self, bound: int | None, use) -> None:
        """Use every entry newer than ``bound``, or leave the rest in ``scan`` for the next poll.

        ``bound`` None reads the open pull requests, oldest first: the start of ``updated``.
        """
        state = self.state
        while True:
            scan = state.get("scan") or {"after": None, "top": None}
            entries, clock = self._page(bound, scan["after"])
            top = scan["top"] or clock
            state.setdefault("start", top)
            field = "updated" if self.spec.action != "opened" else "created"
            more = entries["more"]
            for entry in entries["nodes"]:
                if bound is not None and entry[field] < bound:
                    more = False
                    break
                use(entry)
            if not more:
                state.pop("scan", None)
                state["since"] = max(top, state.get("since", 0))
                return
            state["scan"] = {"after": entries["cursor"], "top": top}
            if self.deadline - time.monotonic() < _PAGE_SEC:
                return

    def _page(self, bound: int | None, after: str | None) -> tuple[dict, int]:
        spec = self.spec
        starting = spec.action == "updated" and bound is None
        order = ("CREATED_AT", "ASC") if starting else (
            "CREATED_AT" if spec.action == "opened" or bound is None else "UPDATED_AT", "DESC")
        labels = spec.action == "labeled" and bound is not None
        query = _QUERY % {
            "vars": ",$since:DateTime" if labels else "", "page": PAGE,
            "kind": "pullRequests" if spec.kind == "pull_request" else "issues",
            "args": f",orderBy:{{field:{order[0]},direction:{order[1]}}}"
                    + (",states:OPEN" if starting else ""),
            "fields": " ".join([_PULL if spec.kind == "pull_request" else "",
                                _LABELS if labels else ""])}
        owner, name = spec.repo.split("/")
        fields = {"owner": owner, "name": name, "query": query}
        if after is not None:
            fields["after"] = after
        if labels:
            fields["since"] = _dt.datetime.fromtimestamp(bound, _dt.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        data, clock = _ask(fields, self.deadline - time.monotonic())
        try:
            entries = data["repository"]["entries"]
            info = entries["pageInfo"]
            page = {"nodes": [_checked(node, spec) for node in entries["nodes"]],
                    "more": info["hasNextPage"] is True, "cursor": info["endCursor"]}
            if page["more"] and not isinstance(page["cursor"], str):
                raise ValueError("no cursor")
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise GitHubError(f"GitHub's answer is not as expected: {exc!r}") from None
        self.pages += 1
        return page, clock

    # -- what happened to one entry

    def _entry(self, entry: dict) -> None:
        getattr(self, f"_{self.spec.action}")(entry)

    def _opened(self, entry: dict) -> None:
        if entry["number"] > self.state["floor"]:
            self._add(entry, "opened", entry["created"])

    def _updated(self, entry: dict) -> None:
        heads, number = self.state["heads"], str(entry["number"])
        last = heads.get(number)
        if entry["open"]:
            heads[number] = entry["commit"]
        else:
            heads.pop(number, None)
        if last is None:
            if entry["open"] and entry["created"] <= self.state["start"]:
                self._add(entry, f"updated:{entry['commit']}", entry["updated"], (
                    "reopened", "it was opened again; its next new commit starts a run"))
        elif last != entry["commit"]:
            self._add(entry, f"updated:{entry['commit']}", entry["updated"])

    def _labeled(self, entry: dict) -> None:
        wanted = self.spec.label.casefold()
        added = [e for e in entry["label_events"]
                 if e["label"].casefold() == wanted and e["at"] > self.state["start"]]
        if entry["labels_cut"]:
            self._add(entry, f"labels-cut:{entry['label_events'][0]['id']}", entry["updated"], (
                "too_many_labels", "over 100 labels were added at once; some were not looked at"))
        for event in added:
            gone = event is not added[-1] or wanted not in entry["labels"]
            self._add(entry, f"labeled:{event['id']}", event["at"], (
                "label_removed", "the label was taken off again before this was seen")
                if gone else None)

    def _add(self, entry: dict, what: str, at: int, refused: tuple[str, str] | None = None) -> None:
        spec, number, author = self.spec, entry["number"], entry["author"]
        pull = spec.kind == "pull_request"
        if author is None or author.lower() not in spec.authors:
            refused = ("author_not_listed", f"{author or 'the author'} is not in `authors`")
        elif pull and entry["fork"] and not spec.forks:
            refused = ("fork", "it comes from a fork, and `forks` is not true")
        elif refused is None and not entry["open"]:
            refused = ("closed", "it was closed before this was seen")
        summary = (f"{_noun(spec)} {spec.repo}#{number} {spec.action}, by {author or 'unknown'}"
                   + (f", commit {entry['commit'][:12]}" if pull else ""))
        facts = {"number": number}
        if pull:
            facts.update(commit=entry["commit"], base=entry["base"], fork=entry["fork"])
        self.events.append((at, Event(
            f"{spec.repo.lower()}#{number}:{what}", summary, refused=refused, facts=facts,
            data=None if refused else _data(spec, entry))))


def _data(spec: Spec, entry: dict) -> str:
    pull = spec.kind == "pull_request"
    lines = [f"Event: {_noun(spec)} {spec.action}" + (f" ({spec.label})" if spec.label else ""),
             f"URL: https://github.com/{spec.repo}/{'pull' if pull else 'issues'}/{entry['number']}",
             f"Author: {entry['author']}"]
    if pull:
        lines += [f"Commit: {entry['commit']} (checked out in this folder)",
                  f"Base commit: {entry['base']}", f"From a fork: {'yes' if entry['fork'] else 'no'}",
                  f"Branches: {_flat(entry['head_name'])} into {_flat(entry['base_name'])}"]
    return "\n".join([*lines, f"Title: {_flat(entry['title'])}", "", entry["body"]])


def _flat(text: str) -> str:
    return " ".join(text.split())


# -- answers -------------------------------------------------------------------------------

def _checked(node: dict, spec: Spec) -> dict:
    """One entry with every field we rely on checked; anything odd is a ``ValueError``."""
    if type(node["number"]) is not int or node["number"] <= 0:
        raise ValueError("a number")
    author = node["author"]  # null when the account is gone
    login = None
    if author is not None:
        # An app and a person may have the same name; only the app's ends in [bot].
        login = author["login"] + ("[bot]" if author["__typename"] == "Bot" else "")
        login = login if _LOGIN.fullmatch(login) else None
    entry = {"number": node["number"], "title": str(node["title"] or ""),
             "body": str(node["body"] or ""), "created": _epoch(node["createdAt"]),
             "updated": _epoch(node["updatedAt"]), "open": node["state"] == "OPEN",
             "author": login}
    if spec.kind == "pull_request":
        for commit in (node["headRefOid"], node["baseRefOid"]):
            if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
                raise ValueError("a commit id")
        entry.update(commit=node["headRefOid"], base=node["baseRefOid"],
                     fork=node["isCrossRepository"] is not False,
                     head_name=str(node["headRefName"]), base_name=str(node["baseRefName"]))
    if "timelineItems" in node:
        items = node["timelineItems"]
        events = [item for item in items["nodes"] if item and item.get("label")]
        if any(not _NODE_ID.fullmatch(item["id"]) for item in events):
            raise ValueError("a label event id")
        entry.update(
            labels={label["name"].casefold() for label in node["labels"]["nodes"]},
            labels_cut=items["pageInfo"]["hasPreviousPage"] is True and bool(events),
            label_events=[{"id": item["id"], "at": _epoch(item["createdAt"]),
                           "label": item["label"]["name"]} for item in events])
    return entry


def _epoch(text: str) -> int:
    return int(_dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
               .replace(tzinfo=_dt.timezone.utc).timestamp())


def _ask(fields: dict[str, str], seconds: float) -> tuple[dict, int]:
    """``(data, GitHub's clock)`` of one GraphQL call that may take ``seconds``."""
    from garuda.flows import publish

    argv = ["api", "graphql", "--hostname", "github.com", "--include"]
    for name, value in fields.items():
        argv += ["--raw-field", f"{name}={value}"]
    try:
        # cwd: a repository's own settings must have no say in what is asked.
        result = publish._gh_run(argv, cwd="/", timeout=max(seconds, 1))
    except publish.PublishError as exc:
        raise GitHubError(str(exc).removeprefix(f"{exc.code}: ")) from None
    head, _, body = result.stdout.replace("\r\n", "\n").partition("\n\n")
    status = re.match(r"HTTP/\S+ (\d{3})", head)
    if status is None:  # no network, or not logged in
        raise GitHubError("gh api failed: " + (publish._bounded(result.stderr)
                                               or f"exit {result.returncode}"))
    headers = {name.strip().lower(): value.strip() for name, _, value in
               (line.partition(":") for line in head.splitlines()[1:])}
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    answer = answer if isinstance(answer, dict) else {}
    errors = answer.get("errors") or ([answer] if answer.get("message") else [])
    clock = _clock(headers.get("date"))
    _refuse_limits(int(status[1]), headers, errors, clock)
    if status[1] != "200" or errors or not isinstance(answer.get("data"), dict):
        said = "; ".join(str(e.get("message")) for e in errors if isinstance(e, dict))
        raise GitHubError(f"GitHub answered {status[1]}: "
                          + (publish._bounded(said) or "nothing usable"))
    if clock is None:
        raise GitHubError("GitHub's answer has no date")
    return answer["data"], clock


def _clock(text: str | None) -> int | None:
    from email.utils import parsedate_to_datetime

    try:
        return int(parsedate_to_datetime(text).timestamp())
    except (TypeError, ValueError):
        return None


def _refuse_limits(status: int, headers: dict, errors: list, clock: int | None) -> None:
    said = " ".join(f"{e.get('type')} {e.get('message')}" for e in errors
                    if isinstance(e, dict)).lower()
    limited = status == 429 or "rate limit" in said or "rate_limited" in said or (
        status == 403 and ("retry-after" in headers or headers.get("x-ratelimit-remaining") == "0"))
    if not limited:
        return
    if headers.get("retry-after", "").isdigit():
        raise _Limited(int(headers["retry-after"]))
    if (headers.get("x-ratelimit-remaining") == "0" and clock is not None
            and headers.get("x-ratelimit-reset", "").isdigit()):
        # Against GitHub's clock, because this computer's may be wrong.
        raise _Limited(max(int(headers["x-ratelimit-reset"]) - clock, 1))
    raise _Limited(None)


SOURCE = GitHubSource()
