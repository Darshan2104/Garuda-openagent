# Browser tool

Let a native agent read and operate pages in a real browser. The optional
`browser` tool talks to a local browser bridge (today: Kimi WebBridge), which
drives **your own browser, signed in to your accounts**.

!!! warning "The agent acts as you"
    Anything the agent does in that browser, it does as you: it can read your
    mail, post, buy or delete. Pages are untrusted input, and a page can try to
    instruct the agent. Treat turning the tool on like handing over your
    logged-in laptop.

## When to use it

- A task needs a page that `web_fetch` cannot read: one behind your login, or
  one that only renders with JavaScript.
- You want the agent to fill a form or click through a site, with your
  approval for each action.

## Quick example

Start the bridge and its browser extension, then turn the tool on in your
**global** settings:

```yaml
# ~/.agent/settings.yaml
browser:
  bridge: kimi-webbridge
  url: http://127.0.0.1:10086
```

Give it to an agent. A browsing agent needs no `bash`:

```yaml
# ~/.agent/agents/browse.yaml
version: 1
extends: garuda/build
tools:
  preset: none
  add: [browser, read_file, write_file, task_complete]
```

```bash
garuda chat --agent browse --workspace .
```

## How to use it

### Settings

| Key | Meaning |
|---|---|
| `browser.bridge` | Required. The bridge protocol; `kimi-webbridge` is the only one |
| `browser.url` | Bridge address (default `http://127.0.0.1:10086`). Plain `http://` on `127.0.0.1`, `::1` or `localhost`, with no path |
| `browser.timeout` | Seconds one bridge call may take (default 30, at most 300) |
| `browser.max_output_bytes` | Largest result returned to the model (default 16000, at most 200000); longer output is cut with a note |

- Off by default. Only the global settings file (`~/.agent/settings.yaml`, or
  `GARUDA_GLOBAL_SETTINGS`) can turn it on. A `browser` key in a project's
  settings is ignored with the warning `agent.untrusted_project_browser`.
- An agent gets the tool only when the setting is present **and** its tools
  name `browser`. `preset: all` does not include it, and an agent with no tool
  list does not get it.
- An invalid entry (`browser.non_loopback_url`, `browser.invalid`) fails the
  run of an agent that asks for the tool, and `garuda doctor` reports it.
  Agents that don't ask are unaffected.

### Actions

The tool takes one `action` argument.

| Kind | Actions |
|---|---|
| Read | `navigate`, `read_page`, `snapshot`, `find`, `wait`, `screenshot`, `list_tabs`, `scroll` |
| Act | `click`, `fill`, `send_keys`, `evaluate`, `upload`, `cdp`, `network` |

Selectors are `@e` references from `snapshot` or `find`, or CSS. `scroll` is a
fixed snippet Garuda owns, not page code from the model. Any other action is
refused.

### Permissions

| Permission mode | Read actions | Act actions |
|---|---|---|
| `readonly` | allowed | denied, even with a tool rule |
| `smart` | allowed | ask; with nobody to approve (`garuda run`, flows) that is a refusal |
| `auto`, `yolo` | allowed | allowed |

Tool rules refine this. `browser: allow|ask|deny` covers every action;
`browser:<action>` covers one and wins over `browser`:

```yaml
permissions:
  rules:
    tools:
      "browser:click": allow     # a smart agent clicks without asking
      "browser:evaluate": deny   # no page JavaScript, even under yolo
```

A misspelt action in a rule refuses the definition. `upload` takes files inside
the workspace only, and path rules screen them as reads.

### What happens during a run

- Each Garuda session uses its own bridge session, `garuda-<session id>`. The
  first page a run opens is always a new tab, so the agent never takes over
  the tab you are using.
- When the run ends, Garuda cleans up each bridge session it used: with
  tab-lifecycle support it calls `finish_browser_work`, which closes the tabs
  the run opened and keeps borrowed and handoff tabs; otherwise
  `close_session`. Neither closes a tab the agent did not open. Cleanup is best
  effort and never fails the run.
- Screenshots go to a new private directory under the system temp directory
  (`garuda-browser-*`, mode 0700), never to the workspace or a path the model
  picks. The bridge writes the file, so the path is on the bridge's machine.
  Garuda leaves the files there; delete them when you are done.
- Results are cut to `browser.max_output_bytes`; secrets, cookies and
  authorization headers are redacted like other tool output.

### Errors

| Code | Meaning |
|---|---|
| `browser.daemon_unreachable` | The bridge daemon isn't running |
| `browser.extension_disconnected` | The browser extension isn't connected |
| `browser.bridge_error` | The bridge refused the command |
| `browser.timeout` | A call took longer than `browser.timeout` |
| `browser.bad_reply` | Something else answers on that address |
| `browser.invalid_arguments` | The action's arguments were wrong |

## In a workflow

A native role whose agent names `browser` can use it in a flow step. A
no-edits or read-only step gets the read actions only, and in an unattended
step every act action that would ask is refused. External harnesses never get
this tool; they use their own browser integrations if any. See
[Workflows](../workflows/index.md).

## Limits and gotchas

- If Garuda runs on another host and reaches the bridge through a reverse SSH
  tunnel, a screenshot path does not exist on Garuda's host.
- The loopback rule means the bridge must listen on the same machine (or a
  tunnel to it).
- The tool's declared effect is an external side effect, so collection
  workers never receive it and `tools.preset: read-only` does not include it.

## See also

- [Configuration reference: `browser`](../reference/configuration.md#browser-in-settingsyaml)
- [CLI reference](../reference/cli.md#garuda-chat)
- [Permissions](permissions.md), [Built-in tools](tools.md),
  [Agent definitions](agent-definitions.md#tools)
