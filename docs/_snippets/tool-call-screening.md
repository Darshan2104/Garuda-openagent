<!-- Interactive explainer "How a tool call is screened" (native harness).
     Embed it with the snippets include line for docs/_snippets/tool-call-screening.md.
     Its links start with ../ so embed it only on a page exactly one folder below
     docs/ (docs/harness/permissions.md).
     Every outcome below was taken from PermissionEngine.decide in
     garuda/core/permissions.py, for an agent with no rules of its own.
     Behaviour: docs/assets/javascripts/explainers.js. Styles: docs/assets/stylesheets/explainers.css.
     With scripts off, the stages and every outcome are shown as text. -->
<div class="gd-ex gd-screen" data-gd-explainer="tool-call-screening" markdown>

<div class="gd-screen__pickers" data-gd-controls hidden>
<div class="gd-ex__bar">
<span class="gd-ex__label">The agent wants to</span>
<div class="gd-ex__choices" data-gd-group="call" role="group" aria-label="Example tool call">
<button type="button" data-gd-value="read">Read a file</button>
<button type="button" data-gd-value="edit">Edit a file</button>
<button type="button" data-gd-value="test">Run the tests</button>
<button type="button" data-gd-value="rm">Delete a folder outside the workspace</button>
<button type="button" data-gd-value="home">Delete your home folder</button>
<button type="button" data-gd-value="fetch">Fetch a URL</button>
</div>
</div>
<div class="gd-ex__bar">
<span class="gd-ex__label">Permission mode</span>
<div class="gd-ex__choices" data-gd-group="mode" role="group" aria-label="Permission mode">
<button type="button" data-gd-value="smart">smart</button>
<button type="button" data-gd-value="readonly">readonly</button>
<button type="button" data-gd-value="auto">auto</button>
<button type="button" data-gd-value="yolo">yolo</button>
</div>
</div>
</div>

<div class="gd-screen__stages" markdown>

1. **The tool itself.** A tool rule for this tool, or the mode, can deny the tool outright.
2. **The arguments.** A shell command goes through the command screen. Every path goes through your path rules.
3. **Strictest wins.** Deny beats ask, and ask beats allow.
4. **Outcome.** <span class="gd-screen__out" data-gd-out="allow">Allowed: the call runs.</span> <span class="gd-screen__out" data-gd-out="ask">Asked: a person must approve it.</span> <span class="gd-screen__out" data-gd-out="deny">Denied: the model gets an error and the run continues.</span>

</div>

<div class="gd-ex__panels gd-screen__results" data-gd-live markdown>

<div class="gd-screen__call" data-gd-when="call:read" markdown>

**Read a file.** The model calls `read_file` with the path `src/app.py`.

</div>

<div class="gd-screen__result" data-gd-when="call:read mode:smart" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `smart`:</span> **Allowed.** No rule names `read_file` and no path rule matches `src/app.py`. A path rule you add, such as a deny on `.env`, changes this for the paths it names.

</div>

<div class="gd-screen__result" data-gd-when="call:read mode:readonly" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `readonly`:</span> **Allowed.** Reading is what `readonly` is for. Your path rules still apply.

</div>

<div class="gd-screen__result" data-gd-when="call:read mode:auto|yolo" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `auto` and `yolo`:</span> **Allowed.** Path rules are not checked in these modes. Only a tool rule could stop the call.

</div>

<div class="gd-screen__call" data-gd-when="call:edit" markdown>

**Edit a file in the workspace.** The model calls `edit` with the path `src/app.py`.

</div>

<div class="gd-screen__result" data-gd-when="call:edit mode:smart" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `smart`:</span> **Allowed.** Write tools are allowed in `smart` unless a rule says otherwise. A path rule such as `ask: ["src/**"]` would turn this into an ask.

</div>

<div class="gd-screen__result" data-gd-when="call:edit mode:readonly" data-gd-outcome="deny" data-gd-stage="tool" markdown>

<span class="gd-screen__mode">In `readonly`:</span> **Denied.** `edit` is one of the write tools that `readonly` denies, so the call stops at the first stage.

</div>

<div class="gd-screen__result" data-gd-when="call:edit mode:auto|yolo" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `auto` and `yolo`:</span> **Allowed.** Path rules are not checked in these modes, so even a deny rule on this path would not stop the edit.

</div>

<div class="gd-screen__call" data-gd-when="call:test" markdown>

**Run the tests.** The model calls `bash` with the command `python -m pytest -q`.

</div>

<div class="gd-screen__result" data-gd-when="call:test mode:smart" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `smart`:</span> **Allowed.** The command matches none of the built-in refusals and none of the built-in asks, so it runs. Your own command rules can change this.

</div>

<div class="gd-screen__result" data-gd-when="call:test mode:readonly" data-gd-outcome="deny" data-gd-stage="args" markdown>

<span class="gd-screen__mode">In `readonly`:</span> **Denied.** `readonly` runs only commands it recognises as inspection. Interpreters and test runners are refused, so the agent cannot run the tests in this mode.

</div>

<div class="gd-screen__result" data-gd-when="call:test mode:auto|yolo" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `auto` and `yolo`:</span> **Allowed.** Commands are not screened in these modes.

</div>

<div class="gd-screen__call" data-gd-when="call:rm" markdown>

**Delete a folder outside the workspace.** The model calls `bash` with the command `rm -rf ../old-build`.

</div>

<div class="gd-screen__result" data-gd-when="call:rm mode:smart" data-gd-outcome="ask" data-gd-stage="args" markdown>

<span class="gd-screen__mode">In `smart`:</span> **Asked.** Any recursive `rm` asks. In `garuda chat` you answer y or N in the terminal. In `garuda run` nobody is there to answer, so the call is denied.

</div>

<div class="gd-screen__result" data-gd-when="call:rm mode:readonly" data-gd-outcome="deny" data-gd-stage="args" markdown>

<span class="gd-screen__mode">In `readonly`:</span> **Denied.** `rm` is not an inspection command, and `readonly` runs nothing else.

</div>

<div class="gd-screen__result" data-gd-when="call:rm mode:auto|yolo" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `auto` and `yolo`:</span> **Allowed.** The command screen is skipped, so nothing asks. Use these modes only inside a boundary you trust, such as a Docker workspace.

</div>

<div class="gd-screen__call" data-gd-when="call:home" markdown>

**Delete your home folder.** The model calls `bash` with the command `rm -rf ~`.

</div>

<div class="gd-screen__result" data-gd-when="call:home mode:smart" data-gd-outcome="deny" data-gd-stage="args" markdown>

<span class="gd-screen__mode">In `smart`:</span> **Denied.** Recursive removal of your home folder is a built-in refusal. Nobody is asked, and an allow prefix cannot override it.

</div>

<div class="gd-screen__result" data-gd-when="call:home mode:readonly" data-gd-outcome="deny" data-gd-stage="args" markdown>

<span class="gd-screen__mode">In `readonly`:</span> **Denied.** `rm` is not an inspection command, and `readonly` runs nothing else.

</div>

<div class="gd-screen__result" data-gd-when="call:home mode:auto|yolo" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `auto` and `yolo`:</span> **Allowed.** The built-in refusals are skipped too. This is why `auto` and `yolo` belong inside a Docker workspace.

</div>

<div class="gd-screen__call" data-gd-when="call:fetch" markdown>

**Fetch a URL.** The model calls `web_fetch` with the URL `https://example.com/docs`.

</div>

<div class="gd-screen__result" data-gd-when="call:fetch mode:smart" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `smart`:</span> **Allowed.** No built-in rule covers `web_fetch`, so this depends on your configuration: a tool rule `web_fetch: ask` or `web_fetch: deny` changes the outcome.

</div>

<div class="gd-screen__result" data-gd-when="call:fetch mode:readonly" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `readonly`:</span> **Allowed.** `web_fetch` is not a write tool, so `readonly` does not deny it. A tool rule can.

</div>

<div class="gd-screen__result" data-gd-when="call:fetch mode:auto|yolo" data-gd-outcome="allow" data-gd-stage="none" markdown>

<span class="gd-screen__mode">In `auto` and `yolo`:</span> **Allowed.** Tool rules are the one screen that still applies in these modes, so `web_fetch: deny` would still hold.

</div>

</div>

<div class="gd-screen__note" markdown>

These outcomes are for an agent with no rules of its own. Your tool, path and command rules change them; the order they are checked in is in [How a tool call gets screened](../how-it-works/permissions.md).

</div>

</div>
