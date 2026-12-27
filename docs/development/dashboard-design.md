# Dashboard design

The web dashboard (`garuda web`) has one stylesheet,
`garuda/interfaces/web/static/app.css`, and one visual language. This page is that
language: the tokens, the components and the rules a new page follows so it looks like the
others without rules of its own. The user-facing summary of the state colours is in the
[web dashboard guide](../guides/web-dashboard.md#how-state-is-drawn).

Constraints that shape everything: plain `<script>` files and no build step; a strict CSP
(no inline `style` attributes, no external hosts; `data:` images only), so JavaScript never
sets a colour or a size, it emits classes and `data-*` attributes; and the product's honesty
rules, which the design must make visible rather than smooth over.

## The direction: the wing

The redesign (epic #1266, merged on 2026-12-27) follows one idea. **A flow is drawn
as a wing**: one line that fans out into the agents working on it and folds back into one
result. The same drawing is the live picture, the strip on Home, the shape on a flow's card
in Start, the empty page and the logo mark.

Home, Start, Activity, Usage, Connections, the run page and the flow picture are built this
way. If the direction changes, this section and the tokens change with it.

Five rules carry the look. When a choice is open, pick the one that keeps them true.

1. **One lead per page.** Every page opens with one large sentence or one large figure that
   answers its question ("1 flow is working. 3 things need you.", "14.2M"). Nothing else on the
   page comes near its size.
2. **Colour means state.** Buttons, links and finished lines are petrol ink. A bright colour
   is a state, or a model in a chart, and nothing else.
3. **Lit means working.** The only solid colour block is the step or task being worked on now.
   When nothing is working, nothing is lit.
4. **Tone, not boxes.** A panel is a lighter area without a border or a shadow, and never holds
   another panel. Things that are over are rows on the page itself, split by hairlines.
5. **Few words.** Plain sentences, sentence case, no uppercase labels. Say it once; put the
   explanation under Details.

Pages not rebuilt yet (Flows, Starters, Chat, Numbers, Approvals, Setup, Providers and
Runtimes) keep their old components (`.card`, `.tile`, `.pill`, `.chip`), which
read the same tokens. A rebuilt page uses the new parts for what is on the surface and may
keep old components under Details.

## Principles

- **State is drawn one way everywhere.** A marker with its own colour *and* shape, and the
  word. Pills, state chips, pipeline markers, row stripes and Home's attention rows
  all read the same variables, so "waiting" looks the same on every page.
- **Unknown is visibly unknown.** A hollow grey ring and the word "unknown" or "not
  recorded"; never green, never zero, never blank.
- **Outcome and verification are two indicators**, and a review has its own chip that is
  never styled or worded as verification. An adapter-reported cost says so.
- **Calm metadata, loud state.** One accent (petrol ink) for interaction; status colours only for
  state. Chips are borderless `key: value` text with a quiet key; tags (flow, consult,
  example) are outlined with no marker so they are not mistaken for states.
- **Text does not change for style.** Browser checks read `innerText`; restyling keeps every
  word, and a chip stays inline so `verification: unavailable` stays on one line.

## Tokens

Every value is a custom property. `:root` is the light theme; the dark theme is one block of
literal values written twice, under `@media (prefers-color-scheme: dark)` as
`:root:not([data-theme="light"])` (so the toggle's light choice wins) and as
`html[data-theme="dark"]` (the toggle's dark choice). The two must match;
`tests/test_web_contrast.py` checks that, resolves the derived tokens and checks every
text/background pair at 4.5:1 and every meaningful mark at 3:1 in both themes.

Derived tokens are defined once, in `:root`, from the theme's literals: `--ok`, `--warn`,
`--err` and `--focus` are aliases; the eight state tints are
`--st-<state>-bg: color-mix(in srgb, var(--st-<state>-dot) var(--tint), var(--surface))`, with
`--tint` 10% light and 14% dark; `--halo` is the focus colour at 30%.

### Surfaces and text

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#edf2f1` | `#0a1113` | page canvas |
| `--surface` | `#ffffff` | `#121b1e` | panels, cards, tables, inputs |
| `--surface-2` | `#f3f7f6` | `#182327` | table headers, code, hover rows, quiet panels |
| `--surface-3` | `#e3eae9` | `#213035` | pressed, meter track, skeleton |
| `--border` | `#d5dfdd` | `#283639` | hairlines (decorative) |
| `--border-strong` | `#708484` | `#6a7e83` | input and button edges (3:1 on every surface) |
| `--text` / `--muted` | `#11201f` / `#4b5e60` | `#e4eceb` / `#9bacaf` | text; secondary text (still AA) |
| `--accent` | `#0f4c55` | `#9bd5d8` | links, primary button, active tab, focus |
| `--accent-strong` / `--accent-tint` | `#093840` / `#dfeeed` | `#c2e8ea` / `#15353a` | hover; selected row, active menu item |
| `--lit` / `--on-lit` | `#0a62b4` / `#ffffff` | `#4b9cf2` / `#0a1113` | the step or task working now, and the text on it |

### States

Each state has a text colour (`--st-<s>`), a marker colour (`--st-<s>-dot`), a derived tint
(`--st-<s>-bg`) and a marker shape. The word is always printed.

| State | `<s>` | Shape | Used for |
|---|---|---|---|
| running | `run` | solid dot with a halo (pulses unless reduced motion) | working, live, the step in flight |
| waiting on you | `wait` | solid dot with a halo | waiting sessions, approvals, the nav count |
| queued | `queue` | ring with a solid edge | queued sessions and runs |
| completed | `done` | solid dot | completed, done, passed |
| failed | `fail` | solid dot | failed, refused, errors |
| crashed | `crash` | diamond (a square marker for a quarantined step) | crashed sessions |
| paused | `pause` | two bars | a flow stopped on a resumable pause |
| unknown | `unknown` | hollow ring | unknown, not recorded, anything unrecognised |

Cancelled and stopped (a known end that is neither) use the unknown colours with a solid dot.
Tool families (`--fam-read`, `--fam-write`, `--fam-exec`, `--fam-net`, `--fam-subagent`,
`--fam-gate`, `--fam-plan`, `--fam-other`) say what kind of call a row was, never whether it
worked. Charts on pages not rebuilt yet use `--chart-1` … `--chart-5`.

### Models and harnesses in charts

`--series-1` … `--series-5` say *which* model or harness, never how it went. They are checked
for colour-blind readers when used in this order, next to each other, in both themes. Give a
model its colour once per page, in order of size, and keep it when a filter changes. A sixth
model and beyond are added together as "Other" in `--series-rest`. A chart of one thing (tokens
per day) uses `--accent`. Every split bar has a `.key` with the names and numbers, so colour is
never the only way to read it.

### Type, space, shape, motion

- System stacks only: `--sans`, and `--mono` for ids, paths, commands, code and raw payloads,
  never for labels or states. Numbers use `tabular-nums`.
- New pages, sizes: `--fs-figure` (56 to 104) for the one large number, `--fs-lead` (30 to 50)
  for the one large sentence, `--fs-stat` 28 for figures in a row, `--fs-section` 17/600 for
  section titles, body 14, `--fs-small` 12.5 for labels and notes. Nothing smaller than 11.5,
  and that only in the phone's bottom bar. Large text is weight 520 to 560 with tight spacing,
  never bold.
- Pages not rebuilt yet: page title 22/650; stat value 26/650; card title 15/600; body 14; tables 13;
  meta 12.5; pills, chips, table headers 12; eyebrow labels (`.block-label`,
  `.section-label`, `.eyebrow`) 11/600 uppercase.
- Spacing on a 4 px grid: `--s1` 4 · `--s2` 8 · `--s3` 12 · `--s4` 16 · `--s5` 20 ·
  `--s6` 24 · `--s8` 32 · `--s10` 40 · `--s12` 48 · `--s16` 64. Between the sections of a new
  page: 40 (32 on a phone). Page gutter 32 (16 at ≤ 900 px); card padding 16×20 (14×16 on a
  phone); 16 between cards.
- Radius: `--radius-sm` 4 (code), `--radius` 7 (buttons, inputs, notices), `--radius-lg` 12
  (cards, tables, approval cards), `--radius-xl` 18 (panels and other new parts), 999 (pills, filter chips). `--shadow-1` on cards,
  `--shadow-2` only on floating things (phone menu, keyboard help, toast).
- Motion: `--fast` 120 ms, `--slow` 220 ms, `--flow-pace` 1.1 s, `--breath` 2.6 s. Only live
  things move by themselves: the line into the working step runs, the working station breathes,
  a clock ticks. Nothing slides in, counts up or bounces, and a refresh never animates.
  `prefers-reduced-motion` stops every animation; state stays readable from colour, shape and
  word.

## Parts of the new look

The shared rules are one block in `app.css` ("new look: shared parts"). Reuse the markup; do
not copy the rules. Sizes that depend on data are SVG attributes, because the CSP forbids
inline styles.

**Lead.** First thing in the page. A second `<span>` starts a new line; `.quiet` is for
supporting words, never for something that needs the user.

```html
<header class="lead">
  <h1 class="lead-line"><span>1 flow is working.</span><span>3 things need you.</span></h1>
  <p class="lead-sub">One line, only if the sentence needs it.</p>
</header>
<header class="lead"><div class="lead-figure">14.2M</div>
  <p class="lead-unit">tokens recorded in the last 7 days</p></header>
```

The lead figure must be true of most of what it counts. When a measure is unknown for most
sessions, another one leads (`observability/usage_overview.py`), and a figure that leaves
something out says so in a `.lead-sub` under it.

A page with a figure still has an `h1` with the page's name, at `--fs-section` size.

**Facts.** Two to four figures in a row, without boxes; metered and reported cost take
one each, and are never added. The note is where partial or reported
figures say so. An unknown figure is the word "unknown" with `data-unknown`.

```html
<dl class="facts"><div><dt>metered cost</dt><dd>$18.42</dd></div>
  <div><dt>reported cost</dt><dd>$13.28</dd><dd class="fact-note">at least</dd></div>
  <div><dt>cost</dt><dd data-unknown>unknown</dd></div></dl>
```

**Panel and section title.**

```html
<section class="panel"><div class="section-head"><h2>Limits</h2>
  <span class="meta">checked 3 min ago</span></div> … </section>
```

**State word.** `<span class="state" data-state="running">Working</span>`: marker and word, no
fill. States: `running` `waiting` `queued` `completed` `failed` `crashed` `paused` `cancelled`;
anything else is drawn as unknown. Outcome and verification are always two of these, each with
its own label. A review uses `data-state="unknown"` with its words ("Approved in round 2").

**Need.** Something only the user can do, with the button on it. An approval is the only
tinted one. After an answer, replace the content of the same `<li>` and keep focus in it.

```html
<ul class="needs">
  <li class="need" data-kind="approval"><p class="need-title">Allow this command?</p>
    <p class="need-from">Refresh the docs, step Check links, asked 2 minutes ago</p>
    <pre>npm run linkcheck</pre>
    <div class="need-actions"><button class="btn btn-allow">Allow</button>
      <button class="btn btn-danger">Deny</button></div></li>
  <li class="need" data-size="row"><div><p class="need-title">OpenCode is logged out</p>
    <p class="need-from">The researcher role uses it.</p></div><a class="btn">Log in</a></li>
</ul>
```

**Rows.** `ul.row-list > li > a.row-item` with a `.state`, a `.row-name` (holding a `.row-note`)
and a `.row-end`. For finished work and every list on Activity.

**Choices and buttons.** `.segments` holds links or buttons; mark the chosen one with
`aria-current`, `aria-pressed` or `aria-selected`. `.btn-large` is for the page's main action
(one `.btn-primary` per page), `.btn-quiet` for the least important one.

**Drawn figures.** `svg.fig` with `.s1` … `.s5`, `.s-rest` (split bar: 40 high, 2 px gaps),
`.fig-fill` on `.fig-track` in `svg.fig.meter` (limit: 8 high, `.fig-low` under 25% left),
`.fig-axis`, `.fig-value`. What was not measured is a dashed `.fig-unknown` box of fixed width
with a "?" and a line in the key: never a zero, never drawn to scale. Bars start at zero; label
only the largest and the unknown ones, and show the others on hover, on focus and in the table
under Details.

### The flow picture

Two drawings share edges and markers: `svg.wing` (the full picture) and `svg.flowline` (the
strip). #1270 owns `static/flow_picture.js` and gives both to the other pages:

- `flowline(steps, width, opts)` returns the strip as a string. `steps` is a list of groups;
  a group is the steps that run at the same time: `[{name, state, tasks: [state, …]}]`.
  `opts.bare` draws only the shape (Start's cards), `opts.label` is its accessible name (without
  it, one is made: "Step 3 of 5, Build, working, 7 of 12 tasks done"). The same input gives the
  same string: replace a strip only when its string changed, so its motion does not restart.
- `wing(flow, width, opts)` returns the full picture; `wingUpdate(svg, flow, opts)` changes it in
  place. `flow` is the answer of `GET /api/sessions/<id>/picture`
  (`garuda/interfaces/web/flow_picture.py` describes it). `opts.picked` is the followed node,
  `opts.since` the seconds since the answer came, for the clocks.
- `flowSteps(flow)` makes the strip's `steps` from the same answer, so both drawings agree.

`static/views_flow.js` is the Picture tab around it: figures, details panel, phone list, polling.
What nobody recorded is `null` in the answer and "unknown" on the page. A sum with a gap has a
`+` in a node and "at least" in words. Metered and reported cost are never added: two facts, and two figures
in a node and in the details, each with its own "at least" (`flowCosts`).

A page that lands before that file calls it only when `typeof flowline === "function"`, and
shows "step 3 of 5, Build" as text otherwise.

Layout of the full picture, left to right: a spine with one station per group of steps, then
**Steps**, **Tasks**, **Roles**, **Harness and model**. Steps that run together leave the same
station. Each role and each harness-and-model pair is drawn once, however many steps use it.

- Compute positions from the width the page gives, and draw at that size: text is never scaled.
- Step and role nodes are 44 high, tasks 27 in two columns, harness nodes 64, or 80 when one has both tokens and
  a cost to show. The space a row
  of tasks takes is 32. Column widths are shares of the width with a minimum; the gap before
  Roles is the widest, because lines cross there.
- A line from a step without tasks runs level past the Tasks column and bends after it, so it
  never crosses the task block.
- An orchestrate step puts its tasks in one `.wing-group` titled "7 of 12 done", with one line
  per role, not per task. Up to 4 tasks take one column, so their names fit. Above
  24 tasks, the finished ones become one node, "18 done", and so do three or more that wait
  their turn; picking it lists them. A failed task always keeps its own node.
- The order of roles and harnesses is the one whose lines cross least.
- Every node shows a marker, a name, and its time; harness nodes also show tokens or cost, or
  "not reported". When there is no room, leave out the time of a finished task (it stays in the
  details and the accessible name).

```html
<svg class="wing" role="group" aria-label="Flow picture: …">
  <path class="wing-edge" data-state="running" d="…"/>
  <g class="wing-node" role="button" tabindex="0" data-kind="task" data-state="running"
     aria-pressed="false" aria-label="task Progress bar, Working, 0:48">
    <rect class="w-ring" …/><rect class="w-box" …/>
    <circle class="w-mark" data-state="running" …/><text class="w-task" …>Progress bar</text></g>
</svg>
```

`data-kind` is `step`, `task`, `role` or `harness`. Steps and tasks that are working are solid;
a role or harness in use is only tinted. A line has the state of the work it leads to.

- **Following.** Enter, Space or a click selects a node: set `data-following` on the svg and
  `data-on` on what is connected. The details panel is always there (beside the picture above
  1240 px, under it below), and lists who is working when nothing is selected, so selecting
  never moves the picture. Escape clears the selection and leaves focus on the node.
- **Live updates.** Keep the svg and its `<g>` elements. Change `data-state`, the label and the
  node's children; redraw everything only when the set of nodes or the width changes. A clock
  only changes its own text. Do not replace the details panel while focus is inside it.
- **Phone (under 860 px).** An ordered list with the same facts: a card per step, "2 steps at
  the same time" above parallel ones, working and waiting tasks listed, finished ones folded.

### Loading, empty, error

| State | Markup | Rule |
|---|---|---|
| Loading | `.lead > svg.bone` with `rect`s, and "Loading" in `.visually-hidden` inside `role="status"` | The blocks have the shape of what is coming. Only on the first load: a refresh keeps the old content. |
| Empty | `.blank` with the waiting `flowline`, `h2`, `p`, `.blank-actions` | Says what will appear here and offers the one next action as `.btn-primary.btn-large`. |
| Error | `.blank[data-kind="error"]` | The plain problem as the headline, what it does and does not affect, then "Try again". One failed part of a page fails alone, in its own panel. |

### Shell

- Five places: Home, Start, Activity, Usage, Connections. A flow or a run belongs to the place
  its list is in, and that place stays marked with `aria-current="page"`.
- Approvals is a button in the top bar on every page and width: solid waiting colour with the
  count, a quiet "No approvals", or only "Approvals" when the last check failed. It opens a sheet with the same `.need` items and a link to
  `#/inbox`.
- Search is a `dialog` opened by Cmd/Ctrl+K and a button: a combobox over pages, flows and
  recent runs; arrows move, Enter opens, Escape closes.
- Phone: the five places are a bar fixed at the bottom with an icon and a word each; the top
  bar keeps the mark, approvals, search and theme. A parent with `backdrop-filter` traps a
  fixed child, so the top bar has none on a phone. The mode badge hides below 960 px; Help
  (`?`) always says the mode in words.
- `--topbar`, `--bottombar` (0 above phone width) and `--subnav` are the heights the shell
  takes; anything sticky or full-height subtracts them.
- A single-key shortcut never acts while search or the sheet is open.

`index.html` is the one table of places and pages; the bar, the marks, the number keys, the help
and search all read it. A `.place` link names in `data-owns` the route sections (`#/<section>`)
that belong to it, and in `data-words` other words search finds it by. A `.subnav` holds one
`.nav-link` per page inside a place.

#### Rules for a place's page

Every place opens a page of its own (`views_start.js`, `views_activity.js`,
`views_connections.js`, ...), and the pages inside a place link back to it (`#/activity`).

- Keep the routes of older pages: `#/sessions` and `#/runs` open Activity, and `#/sessions/<id>`
  and `#/runs/<id>` still open that run. `check_navigation.py` lists them (`ROUTES`).
- While a page loads, its skeleton holds an element with the class `loading` (it may be visually
  hidden): the browser checks wait for it to go.
- `#nav-chat` must exist for as long as `views_chat.js` marks waiting chats on it.

### Logging in and out from any page

`openLogin(runtimeId, {action, onDone, name})` in `static/login_dialog.js` is the one way to
offer a login. It opens a modal window over the current page, runs the harness's own documented
command and ends in plain words. Any page that reports a logged-out harness calls it:

```js
openLogin("codex", { action: "login", onDone: function () { reloadMyRows(); } });
```

- `action`: `"login"` (default), `"logout"` (asks first) or `"switch"` (out, then in).
- `onDone(session)` runs when a command ended and the login was checked again. Read your data
  again there; do not infer the state from the session.
- It needs no element on the page, and handles read-only mode, a missing program and a harness
  without a command itself, so the caller shows one **Log in** button and nothing else.
- `loginBusy()` says whether a command is running. Leaving the page stops it.
- `commandLine(text)` and `copyButton(text, label)` in the same file draw a command with **Copy**;
  one listener serves every `[data-copy-value]` button.

A state on Connections is what the last check said. A harness without a check reads "Unknown",
never logged in or out, and a logout counts only when the check agrees.

### A page that updates under the user's hand

Home (`views_home.js`) is the example; use the same rules on any page that polls.

- Change nodes in place and keep the element for what is still the same thing (`homeMorph`).
  Two controls that do different things are never turned into each other.
- While a control is hovered or has the keyboard's focus, nothing changes place. New items go
  last, and one that is over stays, with its buttons off and a sentence that says so.
- When nothing is held but the page is scrolled, scroll by what was added above.
- After an action, its card stays in its place for a few seconds and says how it ended; the
  focus is on the card.
- An action on Home runs the code of the page it comes from: `answerInboxApproval`,
  `requestFlowResume`, `openLogin`. Do not add a second request for the same thing.
- Buttons for an approval say **Allow** and **Deny** everywhere.
- After a good read, a failed one keeps the page and says from when it is.

### Page layouts

Page width up to 1440 with a 32 gutter. Below 900 px every layout is one column.

| Page | Order on a laptop | On a phone |
|---|---|---|
| Home | Lead and facts on the left, needs (500 wide) on the right; working flows as full-width strips with a 28 px clock; finished rows | Lead, needs, working, facts, finished |
| Flow | Name, facts and actions in one row; picture; details panel (292) | The list form |
| Usage | Figure left, facts right; split bar and key; limits and tokens per day side by side; all-time line; Details | Same order |
| Run | Lead sentence, result, actions on the left; outcome, verification, review and cost in one panel (340) on the right; tabs Timeline, Picture, Files, Details | Same order |
| Run that failed | "It did not finish." and why, then a tinted "What to do" with the fix first | Same order |
| Activity | Filters, then rows | Same order |
| Start | Task field first, then flow cards drawn with their shape; what is ready, Start and the command in a panel (340) | The panel comes last |
| Connections | Lead ("3 of 4 are logged in."), what needs a login first; two columns; model per role below | One column |

### The run page

`views_run.js` is the one page of a run (`#/sessions/<id>`, `#/runs/<id>`). It owns the top, the
tabs, the summary timeline, Files and Details, and mounts parts of the other files:
`views_trajectory.js` draws every turn, `views_sessions.js` the flow's attempts, the step in
flight and the evidence blocks, `views_flow.js` the picture.

- The top is one read of the session's row. `runStatus` gives the one status word Activity uses;
  `runHeadline` says it; `runFactsHtml` keeps outcome and verification as two `data-fact` entries.
- `runWhy` is the only place that explains a failure. `RUN_CAUSES` maps recorded codes to a
  sentence, a fix and a page to open. Add a code there only when Garuda records it
  (`tests/test_web_run_page.py` checks that). With no recorded reason the page says so.
- `runLogRows` groups the turns: calls of one kind in a row are one row, a failure never joins one.
- Every update goes through `morphInto`, which keeps the nodes. What the reader opened, the tab
  and the view are kept in `STATE.sessionPage`, the tab and view also in the address.
- A tab that is closed is not drawn (Files, Picture) or keeps its nodes (Timeline, Details).

### Who owns what

The pages were built at the same time, each in its own files and in its own block of
`app.css` (between the `begin` and `end` lines, media queries included). Keep a change to a
page inside its block and files.

| Issue | Block in `app.css` | Files |
|---|---|---|
| #1268 | `#1268` | `index.html`, `router.js`, `core.js`, `quick_search.js`, `approvals_sheet.js` |
| #1269 | `#1269` | `views_home.js` |
| #1270 | `#1270` | `flow_picture.js`, `views_flow.js`, `views_orchestrate.js` |
| #1272 | `#1272` | `views_usage.js` |
| #1273 | `#1273` | `views_activity.js`, `views_run.js`, `views_runs.js`, `views_sessions.js`, `views_trajectory.js` |
| #1274 | `#1274` | `views_start.js`, `views_connections.js`, `login_dialog.js`, `views_flows.js`, `views_scenarios.js`, `views_runtimes.js` |

- A new file needs one `<script>` line in `index.html`, in the same change.
- The names of the places, the old links and the shortcuts belong to the #1268 files; a page's
  own route belongs to the page.
- Tokens and shared parts change in their own small commit, with this page and
  `tests/test_web_contrast.py`, and every open branch merges it.
- Prefix page classes with the page (`home-`, `usage-`, `run-`, …). `.mark`, `.bar`, `.ev` and
  `.card label` already mean something else.
- An issue removes the old rules of a page only when nothing uses them any more
  (`tests/browser/css_audit.py` shows that).

## Components

These are the parts of the pages not rebuilt yet, and of Details on the new ones. All styled by class, so reusing the markup is enough.

| Component | Markup | Notes |
|---|---|---|
| Page head | `.page-head > h1`, then `.meta`, links, `.btn`s | The first button pushes the actions right; a leading `<a>` is a breadcrumb. Put a `.page-lede` or `.stat-sub` under it to say what the page is for. |
| Card | `.card` (`> h2` title) | `.grid.cols-2` / `.grid.cols-4` lay cards out; `.card.table-wrap` lets a table reach the card's edges. |
| Stat tile | `.card[data-tile]` or `.tile` with `.stat-label`/`.tile-label`, `.stat-value`/`.tile-value`, `.stat-sub` | A qualifier inside a value goes in `.tile-qual` (set under the number). |
| State pill | `.pill` + `running` · `success` · `failed` · `paused` · `unknown` | Or `data-state` / `data-status` with the raw word (`queued`, `waiting`, `crashed`, `cancelled`). With no class it is unknown. |
| Chip | `chip(label, value, cls)` in `views_sessions.js` | Renders `<span class="chip" data-chip="label"><span class="chip-k">label:</span> value</span>`; `chip-on`, `chip-bad`, `chip-pause`, `chip-off`. State chips (outcome, verification, review, status, …) get the marker; others are plain metadata. Several chips go in a `.chips` row. |
| Tag | `.pill.unknown` inside `.s-name`, `.origin-pill`, … | Outlined, no marker. |
| Notice / banner | `.notice` + `err` · `warn` · `approval` · `paused`, with `.notice-title`, `.notice-body` | A tinted box with a state stripe. `.conn-banner` is the app-wide one. |
| Buttons | `.btn`, `.btn-primary`, `.btn-danger`, `.btn-small` | `aria-busy="true"` shows a spinner; Approve/Deny are told apart by `data-approve`/`data-deny`/`data-act`/`data-flow-approval` (filled green ✓ vs outlined red ✕). |
| Form | inputs, `select`, `textarea`; `.card label` stacks label over field | Focus: an accent border and a `--halo` ring. `.starter-form` / `.starter-result` lay out a form and its result; `.starter-preview` is the preview panel under a form. |
| Table | `table` in `.table-wrap`; `th.num`/`td.num` right-align numbers; `tfoot` totals | Add `.table-stack` and `data-th="Column"` on each cell: at ≤ 760 px each row becomes a card of labelled values (the first cell is its title). |
| Flow pipeline | `ol.pipeline > li.pipe-step.pipe-{done,failed,current,pending}` with `.pipe-head` (`.pipe-no`, `strong`, `.pill`), `ul.attempts > li.attempt` | `data-status` (the last attempt's status) and `data-pause` (its pause kind) on the step draw a paused or quarantined step; `data-pause` on an attempt draws its stop as a pause. `.flow-callout` holds review/quota lines, `.pipe-pass` and `.flow-edges` what it passed on. |
| Approval card | `ul.approvals > li.approval-item` | The requested action (`pre`) is the largest thing; `data-state` after an answer recolours the stripe. |
| Empty / loading | `.empty` (`strong` + `p`), `.loading`, `p.loading` | A skeleton of the shape about to arrive; the words stay. |
| Trace page | `.trace-page` column of regions; `.turn`, `.step.step-<family>`, `.block`, `.gate` | Spacing is the column gap, so an empty region takes no room. |

## Adding a page

1. Build it from the parts of the new look: a `.lead`, `.facts`, `.panel`s, `.row-list`s, and
   design its loading, empty and error states with it.
2. If it needs rules, put them in **one marked block** under `/* ===== pages */`
   (`/* --- <Page> --- */`), scoped by the page's root id or a page class, using tokens only:
   no hex values, no pixel colours, no new spacing values off the grid.
3. A new state word maps to an existing state (by class or `data-state`); never invent a
   colour. If it is genuinely new, add a token pair to all three theme blocks, a shape, a row
   to the tables here and in the guide, and pairs to `tests/test_web_contrast.py`.
4. Phone: nothing may scroll sideways at 390 px. Tables stack with `.table-stack`; long ids
   and paths wrap (`overflow-wrap: anywhere`) or are shown by their tail with the full value
   in a `title`.
5. Every interactive element keeps the global `:focus-visible` ring; do not set
   `outline: none` without a replacement.
6. Add the page's route to `ROUTES` in `tests/browser/check_design.py`, run
   `python tests/test_web_contrast.py` if tokens changed, and the browser suite.

The Flows page (`static/views_flows.js`) reuses the pipeline, card, form, preview and banner
classes this way; its own rules live in its one marked block.

## Checks

- `tests/test_web_contrast.py`: every token pair, resolved from the real file, both themes.
- `tests/browser/check_design.py`: on every route, no sideways scroll at 390 px, no unstyled
  pill, chips on one line, a focus ring on everything Tab reaches, and a paused flow drawn as
  paused.
- `tests/browser/check_navigation.py`: every old link opens its page with its place marked, every
  page is reached by clicking, search by keyboard alone with slow and failed reads, the sheet.
- `tests/test_web_static.py`: the CSP and the static file list.
