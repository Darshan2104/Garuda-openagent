"""Chat turns: the reply shown, the work folded; Enter sends, Shift+Enter is a new line.

What only a live browser can check here:

* the composer: Enter sends, Shift+Enter inserts a newline, Enter that commits an IME
  composition does not send, an empty box sends nothing, and a second Enter while the first
  send is in flight sends nothing more;
* a plain reply ("Hello! How can I help you today?") is the whole turn: the chat path does not
  nudge the model on, so no second reply and no tool call follow it;
* a finished turn shows its AGENT reply, with its thinking, tool calls and results folded into
  one summary row before it ("Thought ×2 · 2 tool calls · 2 results ▸"), which opens and
  closes with the mouse and with Enter/Space, shows the turn in order when open, and stays
  open across polls and a trip to another page;
* a running turn shows its activity folded but says it is working;
* a turn that fails shows its error, not an empty fold;
* a waiting approval is on screen at desktop and phone size however long the thread is, is
  announced, is called waiting (not working) and does not take focus from someone typing;
* a stopped turn says so, and a later denial of the same command keeps its own reason;
* a hostile reply draws no element, handler or link it should not, and a long one opens whole;
* sources can be added from the keyboard, and one that failed stays named;
* the New chat form refuses a blank model name and offers a free workspace first; the
  Approvals page shows a chat's permission, current message and a link to it.

Served by `serve_chat.py` (a `ScriptModel`, no provider is called).
"""

import os
import sys
import tempfile

from browser_support import count_at_least, launch, settle, throttle
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8896/")
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-"))
PLAIN_REPLY = "Hello! How can I help you today?"

problems: list[str] = []
turn_posts: list[str] = []
expected_http_errors = {"on": False}


def collect(page):
    def on_console(message):
        if message.type not in ("error", "warning"):
            return
        if expected_http_errors["on"] and "Failed to load resource" in message.text:
            return
        problems.append(f"console.{message.type}: {message.text}")

    page.on("console", on_console)
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
    page.on("request", lambda r: turn_posts.append(r.url)
            if r.method == "POST" and r.url.endswith("/turn") else None)


def wait_until_idle(page, turns=None, timeout=20_000):
    """The chat is idle, and (when given) has run ``turns`` turns."""
    return settle(page, """turns => STATE.chat && STATE.chat.info && !STATE.chat.info.busy
                      && (turns === null || STATE.chat.info.turns === turns)""",
                  turns, timeout)


def last_turn(page):
    """What the newest turn shows: its rows (in DOM order) and what is visible."""
    return page.evaluate("""() => {
        const sections = document.querySelectorAll('#chat-rows .chat-turn');
        const section = sections[sections.length - 1];
        if (!section) return null;
        const shown = node => !!node && node.checkVisibility();
        const activity = section.querySelector('.chat-activity');
        const final = Array.from(section.querySelectorAll('.chat-turn-final .chat-row'));
        return {
            rows: Array.from(section.querySelectorAll('.chat-row')).map(row => ({
                kind: row.querySelector('.chat-who').textContent,
                text: row.querySelector('.chat-cell > :first-child').textContent,
                visible: shown(row),
            })),
            final: final.map(row => ({kind: row.querySelector('.chat-who').textContent,
                                      text: row.querySelector('.chat-cell > :first-child').textContent,
                                      visible: shown(row)})),
            activity: activity ? {visible: shown(activity), open: activity.open,
                                  working: activity.classList.contains('working'),
                                  summary: activity.querySelector('summary').textContent,
                                  summaryVisible: shown(activity.querySelector('summary'))} : null,
        };
    }""")


def send(page, text):
    page.fill("#chat-task", text)
    page.focus("#chat-task")
    page.keyboard.press("Enter")


with sync_playwright() as p:
    browser = launch(p)
    page = throttle(browser.new_page(viewport={"width": 1400, "height": 1000}))
    collect(page)
    page.goto(f"{BASE}#t={TOKEN}", wait_until="networkidle")
    settle(page, "() => !!STATE.health")
    page.goto(f"{BASE}#/chat", wait_until="networkidle")
    settle(page, "() => !!document.querySelector('#chat-new-form, #chat-form')")
    if page.query_selector("#chat-new-start"):
        page.click("#chat-new-start")
    try:
        page.wait_for_selector("#chat-form", timeout=30_000)
    except PlaywrightTimeoutError:
        problems.append("the chat view did not open")
    settle(page, "() => STATE.chat && STATE.chat.info && STATE.chat.info.session_id")
    upload = os.path.join(SHOTS, "spec.txt")
    with open(upload, "w", encoding="utf-8") as handle:
        handle.write("The retry ceiling is 120 seconds.\n")
    page.set_input_files("#src-file", upload)
    count_at_least(page, ".source")

    # --- the composer ------------------------------------------------------------
    placeholder = page.get_attribute("#chat-task", "placeholder") or ""
    print("placeholder:", placeholder)
    if placeholder != "Ask something. Enter sends, Shift+Enter for a new line.":
        problems.append(f"the composer's placeholder does not say Enter sends: {placeholder!r}")

    page.fill("#chat-task", "")
    page.focus("#chat-task")
    page.keyboard.press("Enter")
    page.fill("#chat-task", "   ")
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)   # observation: a send would have been posted by now
    if turn_posts:
        problems.append(f"an empty or blank box was sent ({len(turn_posts)} POSTs)")
    if "\n" in page.input_value("#chat-task"):
        problems.append("Enter in a blank box inserted a newline instead of doing nothing")

    page.fill("#chat-task", "")
    page.keyboard.type("line one")
    page.keyboard.press("Shift+Enter")
    page.keyboard.type("line two")
    value = page.input_value("#chat-task")
    print("after Shift+Enter:", repr(value))
    if value != "line one\nline two":
        problems.append(f"Shift+Enter did not insert a newline: {value!r}")

    # Enter that commits an IME composition belongs to the input method.
    # Both signals browsers give: `isComposing`, and Safari's keyCode 229 without it.
    for composing, keycode in ((True, False), (False, True)):
        page.evaluate("""([composing, keycode]) => {
            const box = document.getElementById('chat-task');
            const event = new KeyboardEvent('keydown',
                {key: 'Enter', isComposing: composing, bubbles: true, cancelable: true});
            if (keycode) Object.defineProperty(event, 'keyCode', {value: 229});
            box.dispatchEvent(event);
        }""", [composing, keycode])
    page.wait_for_timeout(400)   # observation
    if turn_posts:
        problems.append(f"Enter during an IME composition sent the message ({len(turn_posts)} POSTs)")
    if page.input_value("#chat-task") != "line one\nline two":
        problems.append("an IME Enter changed or cleared the box")
    if not settle(page, "() => STATE.chat && STATE.chat.info && STATE.chat.info.turns === 0", timeout=1000):
        problems.append("a turn started before anything was sent")

    # --- a plain reply ends the turn ---------------------------------------------
    # Enter sends; a second Enter while the first send is in flight sends nothing more.
    def slow_turn(route):
        page.wait_for_timeout(800)
        route.continue_()

    page.route("**/api/chat/*/turn", slow_turn)
    page.fill("#chat-task", "plain-reply hi")
    page.focus("#chat-task")
    page.keyboard.press("Enter")
    page.wait_for_timeout(100)
    page.keyboard.press("Enter")
    settle(page, "() => document.getElementById('chat-task').value === ''", timeout=5000)
    page.unroute("**/api/chat/*/turn")
    print("POSTs from Enter, Enter:", len(turn_posts))
    if len(turn_posts) != 1:
        problems.append(f"Enter (twice, the first in flight) sent {len(turn_posts)} turns, expected 1")
    if page.input_value("#chat-task"):
        problems.append("the box was not cleared after Enter sent it")
    wait_until_idle(page, 1)
    page.wait_for_timeout(1500)   # observation: a nudged model would have replied again by now
    turn = last_turn(page) or {"rows": [], "final": [], "activity": None}
    print("plain turn:", [(r["kind"], r["text"][:40]) for r in turn["rows"]])
    agents = [r for r in turn["rows"] if r["kind"] == "agent"]
    if [r["text"] for r in agents] != [PLAIN_REPLY]:
        problems.append(f"a plain reply did not end the turn: agent rows {[r['text'] for r in agents]}")
    if any(r["kind"] in ("tool", "result") for r in turn["rows"]):
        problems.append("the model was nudged on after a plain reply and called tools")
    if not turn["final"] or turn["final"][0]["text"] != PLAIN_REPLY or not turn["final"][0]["visible"]:
        problems.append(f"the plain reply is not shown as the turn's answer: {turn['final']}")
    if turn["activity"] and turn["activity"]["visible"]:
        problems.append("a turn with nothing but its reply showed an activity row")
    state = page.inner_text("#chat-state")
    print("status line:", state)
    if not state.startswith("1 turn ·") or "failed" in state:
        problems.append(f"the status line after a plain reply is wrong: {state!r}")

    # --- a turn with thinking and tools: the reply shown, the rest folded ----------
    send(page, "markup-check")
    wait_until_idle(page, 2)
    settle(page, """() => Array.from(document.querySelectorAll('.chat-turn-final .chat-agent .chat-md'))
                     .some(p => p.textContent.includes('defines'))""")
    turn = last_turn(page) or {"rows": [], "final": [], "activity": None}
    print("markup turn:", [(r["kind"], r["visible"]) for r in turn["rows"]])
    print("  summary:", turn["activity"] and turn["activity"]["summary"])
    if len(turn["final"]) != 1 or turn["final"][0]["kind"] != "agent" or "defines" not in turn["final"][0]["text"]:
        problems.append(f"the turn's reply is not the row shown: {turn['final']}")
    hidden = [r["kind"] for r in turn["rows"] if r["kind"] in ("thinking", "tool", "result")]
    if not hidden or any(r["visible"] for r in turn["rows"] if r["kind"] in ("thinking", "tool", "result")):
        problems.append("thinking, tool or result rows are shown before the summary is expanded")
    activity = turn["activity"] or {}
    summary = activity.get("summary", "")
    if not activity.get("summaryVisible") or activity.get("open"):
        problems.append(f"the activity summary is not shown collapsed: {activity}")
    for needle in ("Thought ×2", "2 tool calls", "2 results"):
        if needle not in summary:
            problems.append(f"the activity summary does not say {needle!r}: {summary!r}")
    you = [r for r in turn["rows"] if r["kind"] == "you"]
    if not you or not you[0]["visible"]:
        problems.append("the user's message is not shown")
    page.screenshot(path=f"{SHOTS}/chat-turns-collapsed.png", full_page=True)

    # Mouse: open shows every row, in the order the turn ran; the reply stays last.
    summary_selector = "#chat-rows .chat-turn:last-child .chat-activity > summary"
    page.click(summary_selector)
    page.wait_for_timeout(200)
    turn = last_turn(page)
    order = [r["kind"] for r in turn["rows"]]
    print("expanded:", [(r["kind"], r["visible"]) for r in turn["rows"]])
    if not turn["activity"]["open"] or not all(r["visible"] for r in turn["rows"]):
        problems.append("clicking the summary did not show the turn's rows")
    if order != ["you", "thinking", "tool", "result", "tool", "result", "thinking", "agent"]:
        problems.append(f"the expanded turn is not in the order it ran: {order}")
    # Long output stays scrollable inside its row when expanded.
    overflow = page.evaluate("""() => {
        const pre = document.querySelector('#chat-rows .chat-turn:last-child .chat-result pre');
        const style = pre && getComputedStyle(pre);
        return style ? [style.overflowY, style.maxHeight] : null;
    }""")
    if not overflow or overflow[0] not in ("auto", "scroll") or overflow[1] == "none":
        problems.append(f"an expanded result is not a bounded, scrollable box: {overflow}")
    page.screenshot(path=f"{SHOTS}/chat-turns-expanded.png", full_page=True)

    # It stays open across polls and a trip to another page.
    page.wait_for_timeout(2000)   # observation: two poll ticks
    if not (last_turn(page)["activity"] or {}).get("open"):
        problems.append("an expanded turn closed again on a poll")
    page.click(".place[data-place='activity']")
    settle(page, "() => !document.querySelector('#chat-form, #view .loading')")
    page.click(".place[data-place='start']")
    page.click("#view a[href='#/chat']")
    page.wait_for_selector("#chat-form", timeout=10_000)
    settle(page, "() => document.querySelectorAll('#chat-rows .chat-turn').length >= 2")
    if not (last_turn(page)["activity"] or {}).get("open"):
        problems.append("the expanded state of a turn was lost across a page change")

    page.click(summary_selector)
    page.wait_for_timeout(200)
    turn = last_turn(page)
    if turn["activity"]["open"] or any(r["visible"] for r in turn["rows"] if r["kind"] in ("thinking", "tool", "result")):
        problems.append("clicking the summary again did not fold the turn")
    if not turn["final"] or not turn["final"][0]["visible"]:
        problems.append("folding the turn hid its reply")

    # Keyboard: the summary is focusable; Enter opens, Space closes.
    page.focus(summary_selector)
    page.keyboard.press("Enter")
    page.wait_for_timeout(200)
    opened = last_turn(page)["activity"]["open"]
    page.keyboard.press("Space")
    page.wait_for_timeout(200)
    closed = not last_turn(page)["activity"]["open"]
    print("keyboard: Enter opens", opened, "· Space closes", closed)
    if not opened:
        problems.append("Enter on the focused summary did not expand the turn")
    if not closed:
        problems.append("Space on the focused summary did not fold the turn")
    # The plain turn above kept its own reply in view throughout.
    first = page.evaluate("""() => {
        const row = document.querySelector('#chat-rows .chat-turn .chat-turn-final .chat-agent');
        return row && row.checkVisibility() ? row.textContent : null;
    }""")
    if not first or PLAIN_REPLY not in first:
        problems.append("the first turn's reply is not shown")

    # --- a running turn: folded, but it says it is working -------------------------
    send(page, "clean up the build directory")
    if not settle(page, """() => { const a = document.querySelector('#chat-rows .chat-turn:last-child .chat-activity.working');
                               return !!a && !a.hidden && a.textContent.includes('working…'); }"""):
        problems.append("a running turn does not show that it is working")
    try:
        page.wait_for_selector(".notice.approval [data-deny]", timeout=10_000)
    except PlaywrightTimeoutError:
        problems.append("the running turn's approval did not park")
    settle(page, "() => STATE.chat.info.turns === 3")
    turn = last_turn(page)
    activity = turn and turn["activity"] or {}
    print("running turn:", activity)
    if not activity.get("summaryVisible") or "waiting for your approval" not in activity.get("summary", "") \
            or "working" in activity.get("summary", ""):
        problems.append(f"a turn parked on an approval does not say it waits for the user: {activity}")
    if activity.get("open"):
        problems.append("a running turn's activity was expanded by default")
    page.screenshot(path=f"{SHOTS}/chat-turns-running.png", full_page=True)
    if page.query_selector(".notice.approval [data-deny]"):
        page.click(".notice.approval [data-deny]")
    wait_until_idle(page, 3)
    settle(page, "() => !document.querySelector('#chat-rows .chat-turn:last-child .chat-activity.working')")
    turn = last_turn(page)
    if turn["activity"]["working"] or "wait" in turn["activity"]["summary"]:
        problems.append("a finished turn still says it is working")
    if not turn["final"] or turn["final"][0]["kind"] != "agent":
        problems.append(f"the finished turn does not show its reply: {turn['final']}")
    if "denied" not in turn["activity"]["summary"]:
        problems.append(f"the denial is not counted in the summary: {turn['activity']['summary']!r}")

    # --- a turn that fails shows its error -------------------------------------------
    send(page, "fail-check")
    wait_until_idle(page, 4)
    settle(page, "() => !!document.querySelector('#chat-rows .chat-turn:last-child .chat-turn-final .chat-error')")
    turn = last_turn(page)
    print("failed turn:", turn["final"])
    if not turn["final"] or turn["final"][0]["kind"] != "error" or not turn["final"][0]["visible"]:
        problems.append(f"a failed turn does not show its error: {turn['final']}")
    page.screenshot(path=f"{SHOTS}/chat-turns-failed.png", full_page=True)

    # --- an approval is seen wherever the user is ----------------------------------------
    def ask(text):
        send(page, text)
        page.wait_for_selector(".notice.approval [data-deny]", timeout=15_000)

    def on_screen(selector):
        return page.evaluate("""selector => {
            const box = document.querySelector(selector).getBoundingClientRect();
            const top = document.querySelector('.topbar').getBoundingClientRect().bottom;
            return box.top >= top && box.bottom <= innerHeight;
        }""", selector)

    page.click("#sources > summary")   # opened above for the upload; the default is closed
    for width, height in ((1440, 900), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("document.getElementById('chat-log').scrollTop = 0")
        send(page, "clean up again")
        page.keyboard.type("next thought")
        page.wait_for_selector(".notice.approval [data-deny]", timeout=15_000)
        settle(page, "() => document.getElementById('chat-state').textContent.startsWith('waiting for your approval')")
        for selector in (".notice.approval [data-approve]", ".notice.approval [data-deny]", ".notice.approval .args", "#chat-task"):
            if not on_screen(selector):
                problems.append(f"{selector} is off screen while an approval waits at {width}x{height}")
        if not page.inner_text("#chat-state").startswith("waiting for your approval"):
            problems.append(f"the status does not say the agent waits: {page.inner_text('#chat-state')!r}")
        alert = page.locator("#chat-alert[role=alert]").text_content()
        if "waiting for your approval" not in alert or "rm -rf build/" not in alert:
            problems.append(f"the approval was not announced: {alert!r}")
        if page.evaluate("document.activeElement.id") != "chat-task" or "next thought" not in page.input_value("#chat-task"):
            problems.append("the approval took focus or text from the message box")
        page.fill("#chat-task", "")
        page.screenshot(path=f"{SHOTS}/chat-turns-ask-{width}.png")
        # From the keyboard: answering brings the focus back to the message box.
        page.focus(".notice.approval [data-deny]")
        page.keyboard.press("Enter")
        settle(page, "() => !document.querySelector('.notice.approval')")
        if page.evaluate("document.activeElement.id") != "chat-task":
            problems.append("answering an approval dropped the keyboard focus")
        wait_until_idle(page)
        if page.locator("#chat-alert").text_content():
            problems.append("an answered approval stayed in the live region")
    page.set_viewport_size({"width": 1400, "height": 1000})

    # --- stopped is said, and does not lend its reason to the next denial -------------------
    ask("clean up, then stop")
    page.click("#chat-stop")
    wait_until_idle(page)
    settle(page, "() => !!document.querySelector('#chat-rows .chat-turn:last-child .chat-stopped')")
    turn = last_turn(page)
    print("stopped turn:", turn["final"])
    if not turn["final"] or "Stopped by you" not in turn["final"][0]["text"] or "never run: bash" not in turn["final"][0]["text"]:
        problems.append(f"a stopped turn does not say so: {turn['final']}")
    ask("clean up, then deny")
    page.click(".notice.approval [data-deny]")
    wait_until_idle(page)
    for when in ("live", "after a reload"):
        settle(page, "() => document.querySelectorAll('#chat-rows .chat-denied').length >= 4 && !!document.querySelector('.chat-stopped')")
        reasons = page.locator("#chat-rows .chat-denied pre").all_text_contents()
        if len(reasons) != 4 or any(text != "bash — denied by you" for text in reasons):
            problems.append(f"a denial got another ask's reason ({when}): {reasons}")
        if page.locator(".chat-stopped").count() != 1:
            problems.append(f"the stopped turn is not marked once ({when})")
        page.reload(wait_until="networkidle")
        page.wait_for_selector("#chat-form", timeout=15_000)

    # --- a hostile reply, a code block, a long reply ----------------------------------------
    hostile = "\n".join([
        "# Title <img src=x onerror=window.__pwned=1>", "<script>window.__pwned=1</script>", "",
        "[js](javascript:window.__pwned=1) [data](data:text/html,x) [q](https://a.test/\"onmouseover=\"window.__pwned=1)",
        "[bank](https://bank.test@evil.test/) ![pic](https://evil.test/p.png) [ok **b**](https://ok.test/a?b=1&c=2)",
        "**bold <b>x</b>** and `<i>code</i>`", "", "- one", "  1. nested", "", "```py\" onmouseover=\"window.__pwned=1",
        "if a < b:", "    print(`x`, '**no**')", "```"])
    drawn = page.evaluate("""text => {
        const holder = document.createElement('div');
        holder.innerHTML = chatRowHtml({kind: 'agent', seq: 1, text});
        document.getElementById('chat-live').appendChild(holder);
        const all = Array.from(holder.querySelectorAll('*'));
        const out = {
            tags: Array.from(new Set(all.map(n => n.tagName.toLowerCase()))).sort(),
            attrs: Array.from(new Set(all.flatMap(n => n.getAttributeNames()))).sort(),
            links: Array.from(holder.querySelectorAll('a')).map(a => [a.href, a.rel, a.textContent]),
            code: holder.querySelector('pre.chat-code code').textContent,
            text: holder.textContent, pwned: window.__pwned || null,
        };
        holder.remove();
        return out;
    }""", hostile)
    print("hostile reply:", drawn["tags"], drawn["attrs"], drawn["links"])
    if drawn["pwned"] or set(drawn["tags"]) - {"a", "code", "div", "h3", "li", "ol", "p", "pre", "span", "strong", "ul"}:
        problems.append(f"a hostile reply drew elements of its own: {drawn['tags']}")
    if set(drawn["attrs"]) - {"class", "data-lang", "data-seq", "href", "rel", "target"}:
        problems.append(f"a hostile reply set attributes of its own: {drawn['attrs']}")
    if [link[:2] for link in drawn["links"]] != [["https://evil.test/p.png", "noopener noreferrer"],
                                                 ["https://ok.test/a?b=1&c=2", "noopener noreferrer"]]:
        problems.append(f"the wrong links were made from a hostile reply: {drawn['links']}")
    if drawn["code"] != "if a < b:\n    print(`x`, '**no**')":
        problems.append(f"a fenced code block was not kept verbatim: {drawn['code']!r}")
    for literal in ("<script>window.__pwned=1</script>", "[js](javascript:", "[bank](https://bank.test@evil.test/)", "<i>code</i>"):
        if literal not in drawn["text"]:
            problems.append(f"{literal!r} was not shown as text")
    page.evaluate("""() => {
        ingestChatEvent(STATE.chat, {type: 'model_response', timestamp: '9', payload: {content: 'word '.repeat(4000) + 'THE END'}});
        renderChatLog();
    }""")
    button = page.locator("[data-show-all]").last
    if "THE END" in page.text_content("#chat-rows"):
        problems.append("a very long reply was not collapsed")
    button.click()
    if "THE END" not in page.text_content("#chat-rows") or button.get_attribute("aria-expanded") != "true":
        problems.append("Show all did not show the end of a long reply")

    # --- sources from the keyboard; a failure stays named; a message over the limit -------------
    page.click("#sources > summary")
    page.focus("#src-add-files")
    with page.expect_file_chooser() as chooser:
        page.keyboard.press("Enter")
    chooser.value.set_files([{"name": "empty.txt", "mimeType": "text/plain", "buffer": b""},
                             {"name": "full.txt", "mimeType": "text/plain", "buffer": b"x"}])
    settle(page, "() => document.getElementById('sources-list').textContent.includes('grounding/full')")
    if "empty.txt: the file is empty" not in page.inner_text("#sources-errors"):
        problems.append(f"a source that failed is not named: {page.inner_text('#sources-errors')!r}")
    posts = len(turn_posts)
    page.fill("#chat-task", "y" * 20_001)
    page.press("#chat-task", "Enter")
    if "20,001 of 20,000" not in page.inner_text("#chat-count") or len(turn_posts) != posts:
        problems.append("a message over the limit was sent, or not refused with its length")
    page.fill("#chat-task", "")

    # --- the Approvals page names the chat's permission and message, and links to it -------------
    ask("clean up from the inbox")
    page.click("#approvals-button")
    page.click("#approvals-sheet a[href='#/inbox']")
    page.wait_for_selector(".approval-item [data-open-chat]", timeout=10_000)
    row = page.inner_text(".approval-item")
    print("approval row:", row.replace("\n", " | "))
    if "permission smart" not in row or "clean up from the inbox" not in row or "ceiling" in row:
        problems.append(f"a chat's approval row does not say its permission and message: {row!r}")
    page.click(".approval-item [data-open-chat]")
    page.wait_for_selector(".notice.approval [data-deny]", timeout=10_000)
    page.click(".notice.approval [data-deny]")
    wait_until_idle(page)

    # --- New chat: a free workspace first, a held one explained, no silent default model ---------
    page.click("#chat-new")
    page.wait_for_selector("#chat-new-form", timeout=10_000)
    if page.input_value("#chat-new-workspace") != "1" or \
            "open in chat" not in page.locator("#chat-new-workspace option").first.text_content():
        problems.append("the New chat form chose a workspace another chat holds, or did not mark it")
    page.select_option("#chat-new-model-choice", "other")
    page.click("#chat-new-start")
    if "Enter a model name" not in page.inner_text("#chat-new-error"):
        problems.append("a blank model name was not refused")
    page.select_option("#chat-new-model-choice", "0")
    page.select_option("#chat-new-workspace", "0")
    expected_http_errors["on"] = True
    page.click("#chat-new-start")
    try:
        page.click("[data-workspace-busy] [data-resume]", timeout=15_000)
        page.wait_for_selector("#chat-form", timeout=10_000)
    except PlaywrightTimeoutError:
        problems.append("a held workspace did not offer the chat that holds it")
    expected_http_errors["on"] = False
    if page.evaluate("document.activeElement.id") != "chat-task":
        problems.append("resuming a chat did not put the focus in the message box")

    browser.close()

print("\n=== problems ===")
if problems:
    for problem in problems:
        print("  !!", problem)
    sys.exit(1)
print("  none")
print("\nOK: turns show their reply and fold their work; Enter sends and Shift+Enter is a new line.")
