# Cycls Tutorial

Cycls is the deep-stack AI SDK for Python. Every layer of an AI agent (container, UI, LLM, storage) is a composable primitive. Write an agent in one file, deploy it with one command.

## Prerequisites

- Python 3.10+
- Docker running
- A Cycls API key from [cloud.cycls.com](https://cloud.cycls.com) (for deployment)

## Installation

```bash
pip install cycls
```

---

## Quick Start

```python
import cycls

llm = (
    cycls.LLM()
    .model("anthropic/claude-sonnet-4-6")
    .system("You are a helpful assistant.")
)


@cycls.agent(volumes={"/workspace": cycls.Volume("hello-chats")})
async def hello(context):
    async for ev in llm.run(context=context):
        yield ev
```

Run it:

```bash
cycls run hello.py     # local Docker + hot-reload
cycls deploy hello.py  # production
```

You now have a streaming chat interface backed by Claude, live at `http://localhost:8080` (or `https://hello.cycls.ai` for the deploy).

Agents keep chat state on a [volume](volume.md) mounted at `/workspace`. The decorator requires one. Locally `cycls run` ignores volumes (your code sees the local filesystem); in the cloud the named volume is created on first deploy and outlives the deployment.

---

## The Primitives

Every Cycls agent is composed from fluent immutable builders:

```python
image = cycls.Image().pip("numpy").copy(".env")

web = (
    cycls.Web()
    .auth(cycls.Clerk())
    .title("My Agent")
    .analytics(True)
)

llm = (
    cycls.LLM()
    .model("anthropic/claude-sonnet-4-6")
    .system("You are a helpful assistant.")
    .tools(TOOLS)
    .on("render_image", render_image)
    .allowed_tools(["Bash", "Editor", "WebSearch"])
)


@cycls.agent(image=image, web=web,
             volumes={"/workspace": cycls.Volume("my-agent")})
async def my_agent(context):
    async for ev in llm.run(context=context):
        yield ev
```

- **`cycls.Image`**: container build config (pip, apt, copy, run commands)
- **`cycls.Web`**: UI, auth, branding, CMS, analytics
- **`cycls.LLM`**: model, system prompt, tools, handlers, allowed builtins, sandbox
- **`cycls.Volume`**: named persistent storage, attached by mount path
- **`cycls.DB`**: per-user JSON store over the workspace (see [Free-tier quota recipe](#free-tier-quota-recipe))

Each decorator accepts exactly the primitives it needs:

- `@cycls.function(image=, volumes=, schedule=)`: non-blocking compute
- `@cycls.app(image=, volumes=)`: blocking ASGI service
- `@cycls.agent(image=, web=, volumes=)`: managed chat product (LLM is consumed inside the body; a `/workspace` volume is required)

---

## The Context Object

Every agent body receives a `context`:

```python
async def my_agent(context):
    context.messages      # [{"role": ..., "content": ...}]
    context.messages.raw  # full data with all parts
    context.last_message  # shortcut: last user message text
    context.user          # User(id, org_id, plan, features, ...) when auth is set
    context.chat_id       # current chat session id
    context.prod          # True when running via .deploy(), False on .local(); gate billing/analytics
    context.workspace     # per-user file scope on the /workspace volume
    context.disabled_tools  # tools the person switched off in Settings, e.g. ["WebSearch"]; LLM.run() drops them for the turn
```

---

## Streaming Components

Agent bodies yield strings or structured dicts. Strings render as markdown text. Dicts unlock rich components.

### Text

```python
yield "# Heading\n\n"
yield "This is **bold** and *italic*.\n"
```

### Thinking bubbles

Multiple `thinking` yields append to the same bubble until a different type is yielded. Provider reasoning deltas (Claude extended thinking, OpenAI `delta.reasoning`) automatically map here, so you get thinking bubbles for free when using `llm.run()`.

```python
yield {"type": "thinking", "thinking": "Let me "}
yield {"type": "thinking", "thinking": "analyze this..."}
yield "Here's my answer."
```

### Code blocks

```python
yield {
    "type": "code",
    "code": "def fib(n):\n    return n if n <= 1 else fib(n-1) + fib(n-2)",
    "language": "python",
}
```

### Streaming tables

```python
yield {"type": "table", "headers": ["Server", "Status", "CPU"]}
yield {"type": "table", "row": ["web-1", "Online", "45%"]}
yield {"type": "table", "row": ["web-2", "Online", "62%"]}
```

### Charts

Labels and their values, drawn in the chat itself (no library): `column`, `bar` (horizontal), `stacked`, `line`,
`area`, `pie`, `donut` and `treemap`. A tool can return the same dict and it stays in the chat after a reload. The
agent's replies draw one too, from a fenced block of the same JSON with the language `chart`. A person can draw it
another way, see it as a table, and save it to their files, as a picture or as its numbers (CSV).

```python
yield {"type": "chart", "kind": "column", "title": "Sales by month", "prefix": "SAR ", "short": True,
       "data": {"labels": ["Jan", "Feb", "Mar"],
                "series": [{"name": "Riyadh", "values": [120000, 150000, 90000]},
                           {"name": "Jeddah", "values": [80000, 95000, 110000]}]}}
```

A reply draws a flowchart (a process, an org chart, a mind map) from a fenced block with the language `flowchart`,
laid out in the chat, also with no library:

```json
{"title": "Refund request", "direction": "down",
 "nodes": [{"id": "a", "label": "Request arrives", "shape": "start"},
           {"id": "b", "label": "Within 14 days?", "shape": "decision"},
           {"id": "c", "label": "Refund", "shape": "end"}],
 "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "c", "label": "Yes"}]}
```

### Callouts, status, images

```python
yield {"type": "callout", "callout": "Operation completed!", "style": "success"}
yield {"type": "status", "status": "Connecting to database..."}
yield {"type": "image", "src": "/public/chart.png", "alt": "Chart"}
yield {"type": "usage", "used": 11, "limit": 14, "per": "month", "resets": "2026-11-01"}   # a limit: a line near its end; the reply that uses it up opens the plans, one it refuses is a note
```

### UI actions

Fire-and-forget client-side triggers. Nothing is rendered in the conversation and nothing is persisted in session history. Use these to drive the chat UI from agent logic.

```python
# Free-tier hit their limit? Pop the plan modal.
if over_quota(context.user):
    yield {"type": "callout", "callout": "Free tier limit reached.", "style": "warning"}
    yield {"type": "ui", "action": "open_plan_modal"}
    return
```

Supported actions:

| Action | Fields | Behavior |
|--------|--------|----------|
| `open_plan_modal` |, | Opens the pricing modal. FE auto-picks `user` vs `organization` based on the active Clerk org. |
| `open_canvas` | `path`, `name?` | Opens a workspace file in the canvas viewer; a picture shows in the chat instead, and a click opens it there. An `apps/<slug>/index.html` path opens under its manifest name and icon. |
| `suggest` | `text` | One follow-up chip above the composer; click sends it, `↑` in an empty composer edits it. Users switch the chips off in Settings. |
| `ask` | `questions` | A question card above the composer (up to 3 questions, each with `options` and optional `header`/`multi_select`). Answers arrive as the next user message; the options are shortcuts, not a gate, and typing any reply answers too. Users switch the card off in Settings. |

The `Canvas`, `Suggest` and `Ask` builtins fire these for you; yield them
directly only from a custom loop. Unlike the rest, `ask` also **ends the turn**
when the builtin fires it. See [notes/tool-rows.md](notes/tool-rows.md).

### Component reference

| Component | Required keys | Behavior |
|-----------|---------------|----------|
| `text` | `text` | Accumulates |
| `thinking` | `thinking` | Accumulates in a bubble |
| `code` | `code`, `language` | Accumulates |
| `table` | `headers` or `row` | Row by row |
| `callout` | `callout`, `style` | Single |
| `status` | `status` | Replaces previous |
| `image` | `src` | Single |
| `sources` | `sources` | Citation chips from `[{title, url, snippet}]`. Emitted by `WebSearch`; a link in the answer matching one of these URLs becomes a chip too |
| `ui` | `action` | Fire-and-forget client action |

HTML strings pass through for custom styling.

---

## `cycls.Image`, Container Build Config

`cycls.Image` is a fluent dict-builder. Chain methods to declare packages, files, and build commands; pass it to any decorator via `image=`.

```python
image = (
    cycls.Image()
    .pip("openai", "pandas", "numpy")
    .apt("ffmpeg", "imagemagick")
    .copy("./utils.py")
    .copy("./models/", "app/models/")
    .run("curl -fsSL https://example.com/install.sh | sh")
    .rebuild()   # force Docker cache bust
)

@cycls.function(image=image)
def my_func(x):
    from utils import helper
    ...
```

| Method | Purpose |
|---|---|
| `.pip(*pkgs)` | Install Python packages |
| `.apt(*pkgs)` | Install system packages |
| `.copy(src, dst=None)` | Bundle local files/directories (dst defaults to src) |
| `.run(cmd)` | Run a shell command during build |
| `.rebuild()` | Force Docker cache bust |

Cycls hashes image config to create deterministic Docker tags. Same inputs = instant rebuild from cache. Changed inputs = rebuild only what changed.

### Splitting secrets by audience

A common pattern is to split a project `.env` into two files so CLI-only tokens never end up in the shipped image:

```
.env              # CYCLS_API_KEY, UV_PUBLISH_TOKEN (stays on your machine)
.providers.env    # OPENAI_API_KEY, ANTHROPIC_API_KEY (ships inside the container)
```

```python
image = cycls.Image().copy(".providers.env", ".env")
```

`.copy(src, dst)` renames during copy, so `.providers.env` on disk becomes `.env` inside the container. The agent's `python-dotenv` loader finds it at the expected name; your CLI auth token and publish token never enter the image.

---

## `cycls.Volume`, Persistent Storage

```python
data = cycls.Volume("training-data")

@cycls.function(volumes={"/data": data})
def crunch(day):
    import pandas as pd
    return pd.read_parquet(f"/data/events-{day}.parquet").sum()
```

Named storage attached to any deployment at any mount path, created on first reference, shared by name across deployments, and alive until you explicitly `cycls volume delete` it. `.read_only()` and `.sub_path("a/b")` restrict a mount. Agents require one at `/workspace` (chat state lives there); `cycls rm` detaches volumes but never deletes their data. Seed and extract data with `cycls volume put/get`. Full story: [volume.md](volume.md).

---

## `cycls.Web`, UI, Auth, Branding

```python
web = (
    cycls.Web()
    .auth(cycls.Clerk())
    .title("My Agent")
    .theme("default")
    .cms(brand="https://cms.cycls.ai/agents/my-agent")
    .analytics(True)
    .copy_public("./assets/logo.png", "./downloads/")
)
```

| Method | Purpose |
|---|---|
| `.auth(provider)` | Set auth provider (`cycls.Clerk()` or `cycls.JWT(...)`) |
| `.auth(cycls.Clerk(one_tap=True))` | Google One Tap on the signed-out page: the "Continue as …" card. Needs Google enabled in Clerk with **custom credentials**, and each agent origin in that OAuth client's authorized JavaScript origins |
| `.title(str)` | Browser tab + app title |
| `.brand(locale=, name=, description=, logo=, brand=, og=, favicon=, accent=, fonts=)` | Static branding per locale. `logo` is the agent icon (chat hero); `brand` is the wordmark shown in the nav bar (falls back to the Cycls logo when unset); `og`/`favicon` are global. The cards the agent draws for its public links (and its own, without `og`) carry its icon, names and wordmark, in `accent` (the colour rising from below) and `fonts`: font files read at build time, a Latin face and one for Arabic headlines (else Inter and IBM Plex Sans Arabic), so a licensed font ships with the agent alone. The same faces are the page's primary font: the agent's name and its greeting on the welcome screen |
| `.theme(name)` | `"default"` or `"dev"` |
| `.colors(primary=, secondary=, primary_dark=, secondary_dark=)` | Theme accent colors (any CSS color). `primary` drives highlights and active states, `secondary` chips and bubbles; the `_dark` variants override dark mode |
| `.cms(brand=, explore=, connectors=, examples=, apps=, token=)` | Pull branding, the explore menu, the connector directory copy, the example gallery and/or what the apps gallery says about each ready-made app from any CMS: plain GET URLs returning the contract JSON (`cms.cycls.ai/site/examples/{agent}` for the gallery, `cms.cycls.ai/site/apps/{agent}` for the apps), optional bearer `token`. Static `.brand()`/`.explore()`/`.examples()` win, piece by piece. A brand's `card` is the agent's social card (unless `.brand(og=)`), and its `accent` the glow on the cards the agent draws for its public links (unless `.brand(accent=)`) |
| `.apps(folder)` | Ready-made apps a workspace admin installs from the Apps panel and its gallery: a folder of built bundles, one per slug, as `build_app` writes them. A relative folder ships in the image; a volume's mount path (`"/apps"`, the volume mounted read-only) is read live, so an app put there needs no redeploy. Each app's name, line, category, icon and picture come from `.cms(apps=)`, else its `app.json`. An update never writes over an app changed in the workspace. An admin also picks the look the workspace's apps wear |
| `.explore(*agents)` | Static explore menu (the agents dropdown): `{"name", "url", "logo"?, ...}` entries. Overrides the CMS list; with neither, the menu is hidden |
| `.seo(title=, description=)` | Page/SEO copy when it should differ from the brand: the `<title>` tag, meta and og description |
| `.head(html)` | Append raw HTML to `<head>` for site verification or custom meta. Repeatable |
| `.suggestions(on=True)` | Show prompt-starter suggestions on the empty-chat screen. Off by default |
| `.affiliate(api_key)` | Affiliate/referral tracking (e.g. a Rewardful key); the FE loads the tracker and reports conversions on checkout |
| `.mobile_app(ios=, android=)` | Store links for the Cycls app. Each browser's own way comes first: the App Store link adds Apple's `apple-itunes-app` tag, so Safari shows its banner, and the Play link adds a web manifest naming the app, so Open on Android Chrome brings up Google's install sheet. Everywhere else (Chrome on iPhone, in-app browsers) a glass bar under the header, as wide as the composer, links to the store. Dismissing it or tapping Open rests it for two weeks. Off when unset |
| `.plans(pay=, currency=, words=, agents=)` | The plans window. `pay` lists the ways checkout takes payment, shown under its button as each brand's official mark (`"apple_pay"`, `"google_pay"`, `"visa"`, `"mastercard"`); list only what it takes. `currency=("SAR", 3.75)` shows each price also in a local currency at that fixed rate. `words` gives plan and feature names and one-liners in other languages, by the billing slug: `{"pro": {"ar": {"name": "برو"}}}`. `agents=True` says one subscription covers every agent in the explore menu: beside the choice, the window shows their marks (each named on hover), a place for the ones to come, and the chosen plan's first three features |
| `.max_upload(mb)` | Per-file upload cap in MB (default 512). Enforced server-side, pre-checked client-side |
| `.voice(model, base_url=, api_key=, headers=)` | The model that makes the mic's recordings words, run on the server: the browser gets only the text. It takes what `LLM.transcribe` takes (see Transcribe): `"humain/<model>"`, `"elevenlabs/<model>"`, or `"cycls/<function>"`, one you deployed. Or any service that speaks OpenAI's audio transcriptions API, set as `cycls.LLM` is: `"groq/whisper-large-v3-turbo"` with `base_url="https://api.groq.com/openai/v1"`; the key is `api_key`, else `GROQ_API_KEY` (the vendor's) from the environment. Unset, it is `openai/gpt-4o-transcribe` whenever `OPENAI_API_KEY` is there; `False` hides the mic |
| `.analytics(bool)` | Enable usage metrics |
| `.notifications(cycls.WebPush(), cycls.OneSignal(app_id))` | Push as plugins; the permission card is ours, on by default (docs/notes/engagement.md). The server pushes a mention, a reply, a task that ended while its owner was away, a routine's news (docs/rfc-notifications.md): `cycls.WebPush()` to the browsers people turn it on in, from its own key pair (`VAPID_PRIVATE_KEY`, no provider); `cycls.OneSignal` (with `ONESIGNAL_API_KEY`) to phones, and to browsers too when it is alone |
| `.import_chats()` | People bring their chats from Claude or ChatGPT: they upload the export under Settings > General (an empty chat list links to it), and each chat joins their list. No model takes part (docs/notes/import-chats.md) |
| `.routines(*examples)` | Routines: the agent does a job on its own, on a schedule, each run its owner's message in a new chat (docs/rfc-routines.md). Examples `{name, name_ar, prompt, prompt_ar, icon}` start one (a few general ones without); a run is signed with `CYCLS_SECRET_KEY`; something must call `POST /routines/tick` every five minutes (examples/agents/super_new_clock.py) |
| `.suggestions(bool)` | Prompt-starter suggestions on the empty-chat screen (default off) |
| `.copy_public(*files)` | Static files served at `/public` |
| `.workspaces(create="member")` | Multi-workspace mode: every user gets a personal workspace, teams are shared with role-based access, selected per request via the `X-Workspace` header. Requires `.auth(...)`. `create` sets who may create team workspaces (`"member"` or `"admin"`). See [docs/workspaces.md](workspaces.md) |
| `.iap(cycls.AppleIAP(...))` | Apple In-App Purchase entitlements: a StoreKit 2 signed transaction (JWS) in a header is verified offline against the bundled Apple root cert and, when valid, upgrades the request's `user.plan`. See below |

Static files land at `https://your-app.cycls.ai/public/logo.png`.

### Office files on the canvas

Office files can't render in a browser directly, so the canvas renders each in
the form that fits it (read-only):

- **Spreadsheets** (`csv/xls/xlsx/ods`) → an interactive grid with sheet tabs.
- **Word** (`.docx`) → a formatted document (pages, fonts, tables, images).
- **Presentations** (`.pptx/.odp`) → a slide viewer (big slide + thumbnail rail).
- Everything else (`doc/rtf/odt/epub`) → a read-only PDF.

Spreadsheets and `.docx` render in the browser from the raw bytes; presentations
and the PDF fallback go through LibreOffice on `cycls-office`, the service behind
Cycls Sheets and Cycls Docs, wired by the same env (unset → those two fall back to
the download card, grid/docx still work):

```
OFFICE_URL=https://cycls-office.cycls.ai
OFFICE_SECRET=<the office service's key>
```

A failed render always falls back to the download card, never a broken page.
Details: [docs/notes/office-preview.md](notes/office-preview.md).

### Browser automation

Give an agent a **real browser**: open pages behind JavaScript, read them, click,
fill forms, log in, run multi-step flows and screenshot, all without shipping Chromium
in the image. The heavy part (real Chrome) runs in a shared service the agent
calls over HTTP; the SDK ships only the client and the built-in `Browser` tool.

Enable it by adding `"Browser"` to `allowed_tools` and pointing two env vars at a
browser service:

```python
llm = cycls.LLM().model(...).allowed_tools(["Bash", "Editor", "Browser"])
```
```
BROWSER_PROVIDER=cycls
BROWSER_URL=https://cycls-browser.cycls.ai   # your deployed browser service
BROWSER_SECRET=<the shared service secret>
```

The model drives one stateful `browser` tool step by step, `open` a url (at a phone's, tablet's, laptop's or
desktop's size), `read`
it (returns the page text + a numbered list of clickable/typable elements), then
`click`/`type` by number, `press`, `back`, or `screenshot` (the picture comes back to the
model; the person sees it only in the model's reply). The page persists between calls in the turn, so logins and forms work.
Unset the env and the tool isn't offered at all, with no crash, exactly like the
office fallback.

The service is a small FastAPI + Playwright app deployed **as a cycls function**
(the office-render sibling), so it ships with your `CYCLS_API_KEY` and no separate
cloud creds. Real Chromium lives in it, not in any agent image. Deploy it once,
pinned to a single instance (sessions are in-memory):

```bash
python browser_service.py        # → https://cycls-browser.cycls.ai
```

(Self-hosted **Steel Browser** over CDP is an alternative backing: set
`BROWSER_PROVIDER=steel`.) Details: [docs/notes/browser.md](notes/browser.md).

### Design (posts & slides)

Let an agent **create graphics and presentations** — social posts, stories, posters,
carousels and slide decks — and show them on the canvas, with no design engine in the
image. The agent describes a design as JSON; a shared headless service
renders it to an image, a real `.pptx` or a `.pdf`, plus an editable `.fig` source. Same
split as browser/office: the SDK ships only the client and the built-in `Design` tool.

Enable it by adding `"Design"` to `allowed_tools` and pointing env at the service:

```python
llm = cycls.LLM().model(...).allowed_tools(["Bash", "Editor", "Design"])
```
```
DESIGN_URL=https://cycls-design.cycls.ai        # your deployed render service
DESIGN_SECRET=<the shared service secret>       # the deployed service requires it
DESIGN_EDITOR_URL=https://cycls-design.cycls.ai # optional; the in-canvas editor
```

The model calls one `design` tool:

- **`render {spec}`** — a single design `{size, fill, nodes:[…]}`: text (any Google
  Font, rich runs, fit-to-box), shapes, gradients and glows, photos from the workspace
  (cover / contain, crop, focus) or stock photos found by a query (`"stock": "coffee
  beans"`, with `PEXELS_API_KEY`), pictures of the service's media library named by a
  few words (`"asset": "paper texture"` — textures, patterns, 3D emoji and icons,
  illustrations; `{action: "assets"}` lists them), stacks that lay text out from its measured size,
  icons, SVG logos, QR codes, arrows, lists, charts and tables. `size` takes presets
  (`square`, `story`, `slide`, `a4-poster`, …). Formats: png (default), jpg, webp, svg,
  pptx, pdf.
- **A deck of layouts** — `{deck: {theme, footer?, slides: [{layout, …slots, notes}]}}`.
  The model fills each slide's slots (`title`, `bullets`, `stats`, `chart`, `table`,
  `image-left`, `quote`, `timeline`, `team`, `closing`, …); the service lays them out
  so every slide shares margins, title position, footer and page numbers. Eight themes
  (`editorial`, `minimal-dark`, `tech-dark`, …) or overrides on one; the workspace
  brand kit is the default theme. Arabic slides are laid out right-to-left; a slide mixing Arabic and English follows the deck's `dir`.
- **Several hand-built frames** `{frames:[…]}` — a deck with full control, or, as
  png, a carousel (`designs/<name>-slide-N.png`).
- **Several pages** `{pages:[{name, size, fill, nodes}, …]}` — one design in several
  variants (a post, a story and a banner of one campaign), each page its own size. One
  `.fig` whose pages the person switches between in the editor, previews and downloads
  one at a time; `inspect` and `edit` take `page`, and the `page_add` / `page_duplicate`
  / `page_rename` / `page_delete` ops change the pages themselves.
- **A document** `{document: {title, sections: [{title, blocks: […]}]}}` — a report, a
  proposal, a guide, a CV: anything read on paper pages and handed over as a **PDF**.
  The agent writes content, in order — paragraphs, headings, bullets, callouts, stats,
  charts, tables, images, quotes, columns, cards — and the pages make themselves: text
  flows from page to page, with a cover, a contents page, running headers and page
  numbers. The look is the workspace brand kit, or a theme the user or the agent picks.
  It saves `designs/<name>.pdf` (A4 by default; real, searchable text, working links) and
  opens in the page viewer. To change it the agent sends only what changes —
  `update_section` / `add_section` / `move_section` / `delete_section` /
  `update_document` — and it is rendered again in place, the earlier version kept. A
  chart or table can read a workspace spreadsheet (`"from": "data/sales.csv"`); `extract
  {path}` takes an existing PDF's text and pictures apart to be redesigned. `"cover":
  false` makes a one-page CV, letter, invoice or brief, headed by its title. Pages the
  user edited by hand are never laid out again without a word: the agent is told what
  they changed first.
- **`import {path}`** — a PowerPoint deck the person uploaded (.pptx), opened as a design
  to change: every slide as PowerPoint draws it, every shape named after its PowerPoint
  shape, so `edit` and the slide actions work on it as on any deck. The reply says what
  didn't come through (animations, some effects, fonts that aren't open). The same file
  imported again points at its design.

Every render comes back to the model as an image (a deck: every slide) with a layout
check — overlapping text, text off an edge, too small, low contrast — to fix before it
presents. A deck's `.pptx` carries each slide's speaker notes and transition; its text
and shapes stay editable in PowerPoint.

**Decks open in the deck viewer**: a filmstrip with speaker notes or a grid, Download
(PowerPoint / PDF), Edit (the design editor on the deck's `.fig`), and **Present** —
fullscreen, with transitions, notes (N), a grid (G) and a presenter window (P). The
owner can drag slides to reorder them, duplicate or delete them; a shared deck
presents too. A `poll` slide (`question`, `options`) runs **live** when its owner
presents: the audience scans a QR of the deck's public link, votes on their phones,
and the bars fill as they do.

**Changing a design.** `inspect {name}` lists a design's slides and named nodes;
`edit {name, ops}` changes it by name (`set_text`, `style`, `move`, `add`, …), checked
and saved by the service first. A deck's structure changes with `add_slide`,
`update_slide`, `move_slide`, `duplicate_slide` and `delete_slide` — a new slide takes
the deck's theme and footer, and page numbers follow. A raw plugin-API `script` stays
as the escape hatch. With `DESIGN_EDITOR_URL` set, a `.fig` opens as the full
design editor on the canvas, the human edits the same design, and the agent's
edits replay live there (a "Super" cursor). Exports beside a `.fig` re-export
whenever it changes. The editor edits that one file and saves every change back to
it; **New design** (the canvas `+`, the Files panel, File › New design) makes a blank
`designs/<name>.fig` in a chosen size, and the editor's exports and "Save a copy" land
in the workspace beside the design. The workspace brand kit shows up in the editor as
a **Brand** variable collection, with its fonts loaded.

Unset `DESIGN_URL` and the tool simply isn't offered — no crash, like the office
fallback. The render service is a small Bun app in its own repo
(`cycls-design`). Details: [docs/notes/design.md](notes/design.md).


### Video (reels, explainers, animated decks)

Let an agent **make short videos that move** — reels and stories, explainers, announcements,
animated stats, a deck turned into a video — and show them on the canvas, with no video engine in
the image. The agent writes a video as one HTML composition (the HyperFrames format, animated with
the Web Animations API); a shared service on Modal GPUs checks it, shows the model its frames and
renders the MP4. A video can have a voice-over (Arabic or English), music from a bundled library and
captions on the spoken words, and it can be cut from the person's own clips or stock footage, which
the service reads first (shots, a sheet of frames, what is said and when).

```python
llm = cycls.LLM().model(...).max_tokens(64_000).allowed_tools(["Editor", "Canvas", "Video"])
```
```
VIDEO_URL=https://<workspace>--cycls-video-web.modal.run   # the deployed service
VIDEO_SECRET=<the service key>
VIDEO_ORGS=org_123,org_456                                 # who may use it; "*" for everyone
```

The model calls one `video` tool: `guide` first (its instructions load into the tool, and a GPU
starts warming), then `write {name, html}`, `edit {name, changes}`, `look {name, at}`,
`render {name}` and `restore {name}`; for sound `voice {name, text}` and `music {query}`; for
footage `footage {path}` or `footage {stock}`. A save comes back with lint errors to fix, or with the
browser check and one sheet of frames labelled with their times; the composition plays live on
the canvas in a sandboxed player and refreshes as the agent edits it; `render` writes
`videos/<name>.mp4` and opens it. See `docs/notes/video.md`.

With `VIDEO_EDITOR_URL` set too (the service's editor), a video on the canvas has **Edit**: the
person retimes and trims scenes and clips, moves and restyles titles, fixes a caption word, swaps or
lowers the music, renders — or selects something and asks the agent about it. Their saves are
versions of the file, like a design's; the agent reads the file again before it edits after them.

### Transcribe (voice notes, calls, meetings)

Let an agent **write down what is said in a recording**: a voice note, a phone call, a meeting, a
lecture, or the sound of a video, in Arabic (Gulf dialects included) and English. A deployed function
hears it, `examples/functions/transcribe.py`: a small open model on CPU, so no GPU, no vendor and no bill
by the minute. Deploy it once and every agent on the same Cycls key uses it.

```bash
uv run cycls deploy examples/functions/transcribe.py      # as cycls-transcribe
```
```python
llm = cycls.LLM().model(...).allowed_tools(["Editor", "Transcribe"])
```

What hears it is set on the LLM, as the model is. `Web().voice(...)` takes the same for the microphone:

```python
llm.transcribe("cycls/cycls-transcribe")                  # a function you deployed, answering as the example does
llm.transcribe("humain/bayan_cs_ar_en",                   # key: HUMAIN_VOICE_API_KEY
               base_url="https://api.voice.humain.com")
llm.transcribe("elevenlabs/scribe_v2",                    # key: ELEVENLABS_API_KEY
               base_url="https://api.elevenlabs.io")
```

Unset, it is the function `cycls-transcribe` (`CYCLS_TRANSCRIBE` in the environment names another; empty: no
Transcribe tool). The two services also tell voices apart and write English words inside an Arabic sentence in
English letters; your recordings go to them. The first hears Arabic and English only, and writes any other language as
nonsense instead of naming it; the second hears most languages and uses `names`.
What follows is the function.

The model calls one `transcribe` tool with a recording's path (mp3, wav, m4a, ogg, opus, webm, flac,
aac, mp4, mov; up to 100 MB and 3 hours). **The language is found by itself**, from up to eight half-minutes
spread over the recording; where the speaker changes between Arabic and English, each stretch is written in
its own. Speech in another language is not written: the reply names the language, so the agent can say so.
`language` (`ar` or `en`) settles it by hand. English words inside an Arabic sentence come out in Arabic
letters («كود ريفيو»), and the model is told to write them in English when it quotes them.

The reply is the transcript with a `[mm:ss]` mark at each paragraph, and what could not be written is named by
its times. It is saved beside the recording as `<name>.transcript.md` and `<name>.words.json` (every word
timed; the same shape as a Video footage transcript, so neither tool hears a clip twice). A recording attached
in chat points the model at the tool; asking again for the same bytes costs nothing. `names` (people,
companies, places likely said) come out spelled right more often. Voices are not told apart. Each
transcription counts against a daily allowance per organisation and per person, in hours of audio
(`TRANSCRIBE_DAILY_HOURS_ORG`, default 24; `TRANSCRIBE_DAILY_HOURS_USER`, default 6; 0 = no limit), and is
logged (`level: "transcribe"`). See `docs/notes/transcribe.md`.

The **microphone** is heard apart from the tool, by what `Web().voice(...)` names. Unset, the environment can set up a
speech API or the cycls-transcribe service on GPUs:

```
ELEVENLABS_API_KEY=sk_...                                            # a speech API
TRANSCRIBE_URL=https://<the service>                                 # the cycls-transcribe service
TRANSCRIBE_SECRET=<the service key>
TRANSCRIBE_ENGINE=elevenlabs        # which hears first; the other, when set up, is the fallback
```

`POST /transcribe` answers from the first, then the other, then OpenAI's model when its key is there. When the service hears
first, the browser warms a GPU as recording starts.

### Apple IAP entitlements

For agents that sell subscriptions through Apple In-App Purchase, `.iap(...)`
verifies the buyer on every request without a round-trip to Apple. The iOS
client sends its current StoreKit 2 transaction (a JWS Apple signed) in a
header; `cycls.AppleIAP` validates the certificate chain against the bundled
Apple Root CA G3, checks the product and expiry, and confirms the purchase's
`appAccountToken` binds to the authenticated user (so it can't be replayed by
another account). A valid entitlement upgrades that request's `user.plan`.

The web gets the same purchase from the person's Clerk profile: the iOS client
saves it to `unsafe_metadata.apple` whenever it holds a newer one, and the
browser sends it in the same header while its end date is ahead, so the plan
holds on the web too and the plans window says Apple manages it. The person can
edit that field, which is fine: only Apple's signature counts, and each purchase
is checked once per server. `names` is how the web shows each product's plan, on
the person's profile and in Billing; a product without one reads "Apple
subscription".

```python
iap = cycls.AppleIAP(
    bundle_id="com.example.app",
    products={"com.example.app.pro.monthly": "u:pro"},   # each product grants its plan
    names={"com.example.app.pro.monthly": "Pro (iOS)"},  # and the web shows it so
    namespace="<uuid the client also uses>",   # UUIDv5 namespace for appAccountToken
)
web = cycls.Web().auth(cycls.Clerk()).iap(iap)
```

Gate features on the upgraded plan inside the agent via `context.user.plan`.

---

## `cycls.LLM`, Model, Tools, Loop

```python
llm = (
    cycls.LLM()
    .model("anthropic/claude-sonnet-4-6")
    .system("You are a helpful assistant.")
    .tools(TOOLS)                              # custom tool schemas
    .on("render_image", render_image)          # handler for a custom tool
    .allowed_tools(["Bash", "Editor", "WebSearch"])
    .context(200_000)                          # model context window (default 1M)
    .max_tokens(16384)
    .price(input=3, output=15, cache_read=0.30, cache_write=6)  # USD/1M, cost tracking
)

async for ev in llm.run(context=context):
    yield ev
```

| Method | Purpose |
|---|---|
| `.model(str)` | `provider/model` string: `anthropic/...`, `openai/...`, `groq/...`, etc. |
| `.system(str, base=True)` | System prompt, after the harness's own; `base=False` uses it alone |
| `.tools(list)` | Custom tool JSON schemas |
| `.defer(name, tools, about=)` | Custom tools kept out of every request until a chat needs them: one index line (`name`, `about`), `find_tools` loads them for the rest of the chat (matched on `name` and `about` only); a call to one loads it too. Handlers are registered with `.on` as usual |
| `.on(name, fn, label=)` | Register async handler for a custom tool; `label` (input → str) renders the step line in the UI, like `Bash(command)`; the default is the input's first string value |
| `.allowed_tools(names)` | Enable Cycls-provided builtins (`Bash`, `Editor`, `WebSearch`, `Browser`, `Design`, `Video`, `Transcribe`, `DataBase`, `Canvas`, `Apps`, `Suggest`, `Ask`, `Agent`). A tool brings its own prompt guidance, so enabling it is the only switch; `Ask` (up to 3 questions on one card) ends the turn once the card reaches the user. `Browser`, `Design`, `Video` and `Transcribe` are offered only when their service is configured (see below) |
| `.subagents(*kinds, at_once=)` | The agents `Agent` hands work to in the background: how many work at once (default 4), and `cycls.Subagent`s with fixed instructions the main agent picks by name, next to the general one (see *Subagents* below) |
| `.agents(*refs)` | Other Cycls agents this one may consult (`cycls.AgentRef`), all through one `consult` tool (see *Consulting other agents* below) |
| `.instructions(path)` | Workspace instructions file auto-loaded into the system prompt (default `AGENT.md`; `None` disables) |
| `.skills(*dirs)` | Ship skills with the agent (dirs of `<name>/SKILL.md` folders; `None` disables skills) |
| `.context(n)` | Model context window in tokens; sets when compaction kicks in (default 1M; set it for smaller models) |
| `.max_tokens(n)` | Max output tokens per request (default 8k) |
| `.price(input=, output=, cache_read=, cache_write=)` | Token prices in USD per 1M for cost tracking; unset → costs report as $0 |
| `.thinking(spec)` | Unified reasoning level: `"low"`/`"medium"`/`"high"`, `"adaptive"` (default), or `None`. Translated to each vendor's dialect (OpenAI/Gemini/Grok/Mistral `reasoning_effort`, GLM/DeepSeek toggles, Qwen budgets, Kimi tiers, OpenRouter `reasoning`) |
| `.extra_body(params)` | Vendor-specific request extras sent with every model call, merged after the built-in thinking mapping, so your keys win. The escape hatch for unmapped vendors/params; `None` clears |
| `.vision(bool)` | Whether the model accepts base64 media (images, PDFs). Default on; pass `False` for text-only models (GLM, most local); attachments then stay in the workspace and the model gets a note naming the file, instead of the provider rejecting the request |
| `.transcribe(model, base_url=, api_key=, headers=)` | What hears the Transcribe tool: `"cycls/<function>"`, `"humain/<model>"` or `"elevenlabs/<model>"` (see Transcribe) |
| `.web_search(mode)` | `"brave"` (default, any model, needs `BRAVE_API_KEY`) or `"native"` (Anthropic server-side) |
| `.mcp(*servers)` | Remote MCP servers via `cycls.MCP` (Anthropic models only) |
| `.bash_timeout(secs)` | Bash sandbox timeout (default 120 s; a command may ask for up to 300) |
| `.sandbox(network=False)` | Cut bash off from the network (`curl`, `pip`, `git`). Default on |
| `.base_url(url)` | Custom endpoint (Groq, vLLM, HUMAIN, self-hosted) |
| `.api_key(key)` | Override API key |
| `.connectors(*objs)` | Offer a connector's tools (see [Connectors](#connectors) below) |
| `.headers(mapping)` | Extra HTTP headers on every model request, for proxy-authenticated endpoints |
| `.loop(fn)` | Replace the built-in loop (see *Hooking the loop* below) |

### Subagents

With `"Agent"` allowed, the agent can hand parts of the work to agents of its own. Each works in the background from
a brief the main agent writes, and its report comes back as a message. The general one follows that brief alone, with
the main agent's system prompt and tools. Define your own with fixed instructions, and the main agent picks one by
name when the work fits its description:

```python
reviewer = cycls.Subagent("reviewer", "Checks a draft for mistakes and tone",
                          instructions="You are a strict editor. List each mistake, then the fixed text.",
                          loop=False)   # no tools: it answers once from its instructions and the brief
researcher = cycls.Subagent("researcher", "Researches a question across sources",
                            instructions="Check every figure in two sources and cite both.")

llm = (cycls.LLM().model(...).allowed_tools(["Bash", "Editor", "WebSearch", "Agent"])
       .subagents(reviewer, researcher, at_once=3))
```

A subagent's instructions take the place of the main agent's system prompt; the workspace's `AGENT.md` and skills
still apply. With `loop=True` (the default) it works step by step with the main agent's tools, except starting agents
or asking the person. `at_once` caps how many work at the same time; a call over it is refused until a report arrives.

### Consulting other agents

One agent can ask another deployed agent a question and wait for its report, as Super asks Namaa about the Saudi
market. Both hold the same Cycls key, which signs the call the way `cycls.remote` signs a function's. The chat shows
the other agent's logo and name on a card, then its answer.

```python
# super: whom it may ask, and when
llm = cycls.LLM().model(...).agents(
    cycls.AgentRef("namaa", "Saudi stock market: prices, financials, news."),
    cycls.AgentRef("haseef", "Saudi law: regulations, contracts, legal risk."))

# namaa: who may ask it (required), and which of its own tools such a run may use besides web search
web = cycls.Web()...delegation(callers=["super"], tools=["market", "news"])
```

The asked agent finds things out; the asking one makes the deliverable. A consulted run gets web search and the tools
it lists (list only tools that return data, never ones that make files or charts), no files kept, no approvals,
connectors or skills, and it never consults another agent itself. It is told to reply with its findings and their
sources, and to make nothing. It runs as its own account for the person the caller serves, with that person's plan
(`context.delegation` is set, so the agent's code can tell).

The model picks how long to wait, from 30 seconds to the agent's `AgentRef(timeout=)` (300 by default; 90 when it does
not say), and the asked agent stops at the smaller of that and its own `Web.delegation(timeout=)`. It also stops the
moment the caller hangs up, as when the person stops the run. A failed or refused consult reaches the model as an
error. See [rfc-delegation.md](rfc-delegation.md).

The Bash tool runs inside a `bubblewrap` sandbox with the workspace bound at `/workspace` and a sanitized environ. Network is on by default so `curl`/`pip`/`git` just work, but a prompt-injected bash could exfiltrate anything it can read, so pass `.sandbox(network=False)` when the agent doesn't need it. See [sandbox-security.md](notes/sandbox-security.md) for the full threat model.

### Hooking the loop

`llm.run()` yields the same dicts the body streams (`text`, `thinking`, `step`,
`callout`, `tool_call`, `ui`) plus bare strings for text deltas. Check the type to
react, then pass the event through:

```python
async for ev in llm.run(context=context):
    if isinstance(ev, dict):
        if ev.get("type") == "step" and ev.get("tool_name") == "web_search":
            log_search(ev["step"])
        if ev.get("type") == "callout" and ev.get("style") == "error":
            alert_ops(ev["callout"])
    yield ev
```

`cycls.to_ui(ev)` appears in older examples. It is now an identity function kept
for backwards compatibility, so `yield ev` and the older
`yield cycls.to_ui(ev)` do the same thing.

Need more than a hook? `.loop(fn)` swaps the loop entirely. `fn` is an async generator with the default loop's signature that yields events. The building blocks live in `cycls._agent.harness`: `default_loop`, `make_provider`, `Session` (the message log and its persistence; `add_user` checkpoints, so the person's turn is durable before the model is called, and adds nothing on a regenerate or retry, where that turn is already saved and runs again; `rollback()` drops only the assistant tail), `build_tools`, `dispatch`, `compact`, `events`.

### Multi-provider

Cycls has one Anthropic-native path and one OpenAI Chat Completions adapter. The adapter covers every OpenAI-compatible endpoint via `base_url`:

```python
cycls.LLM().model("anthropic/claude-sonnet-4-6")   # Anthropic native
cycls.LLM().model("openai/gpt-5.4")                # OpenAI
cycls.LLM().model("groq/llama-3.3-70b").base_url("https://api.groq.com/openai/v1")
cycls.LLM().model("humain/jais").base_url("https://inference.humain.ai/v1")
cycls.LLM().model("local/qwen").base_url("http://localhost:8000/v1")
```

Thinking/reasoning events, tool calls, and streaming are unified across providers.

### Custom tools

Tool schemas are bare JSON dicts. Handlers are plain async functions registered via `.on()`. The handler's return value is used as BOTH the UI stream event AND the `tool_result` content the LLM sees, one return, both destinations.

```python
TOOLS = [
    {
        "name": "render_image",
        "description": "Display an image to the user.",
        "inputSchema": {
            "type": "object",
            "properties": {"src": {"type": "string"}, "alt": {"type": "string"}},
            "required": ["src"],
        },
    }
]


async def render_image(args):
    return {"type": "text", "text": f"![{args.get('alt', '')}]({args['src']})"}


llm = cycls.LLM().tools(TOOLS).on("render_image", render_image)
```

A tool that makes a picture says so with `picture=` (input → its shape, like `"16:9"`): the chat holds a frame of that shape while it runs, and shows the picture the tool opens (`open_canvas`) in its place. A tool can also cite what it used, the way web search does: return `{"_model": ..., "_ui": {"type": "sources", "sources": [...]}}`, each source a `title` and `url` with optional `label` (the chip's words), `quote`, `status` and `note`. A link to one of those URLs in the answer becomes its chip.

### Workspace instructions and skills

**AGENT.md**, every turn, the harness reads `AGENT.md` from the user's workspace root (if present) and appends it to the system prompt, fenced as user preferences subordinate to your `.system()` prompt. Users edit it via the files panel or by asking the agent. Capped at 24KB (truncated beyond that); binary or unreadable files are ignored. Rename via `.instructions("NOTES.md")` or disable with `.instructions(None)`.

**Skills** are packs of task-specific instructions the model loads on demand: only each skill's name + description sit in the system prompt; the full body enters context when the model calls the `skill` tool (a reserved tool name). A skill is a folder with a `SKILL.md`:

```markdown
---
name: pdf-reports
description: Generate branded PDF reports from CSV data. Use when the user asks for a PDF report, invoice, or printable summary.
---
# Full instructions... (up to 48KB loaded on demand)
```

`name` is lowercase-hyphen, at most 64 characters (falls back to the folder name); `description` decides when the model reaches for it, so say *when to use* (max 1KB). Support files (scripts, templates, reference docs) live beside `SKILL.md`.

Skills come from four places:

- **Shipped with the agent**: put a `skills/` dir in your project, include it in the image, and register it:

  ```python
  image = cycls.Image().copy("skills/")
  llm = cycls.LLM().skills("skills")
  ```

  Shipped skills are read-only; each mounts at `/skills/<name>/` inside the bash sandbox, so the model runs `python /skills/pdf-reports/scripts/render.py` and scripts read their own templates from there. They version with your deploys.

- **The org's own**: its admins publish them for every workspace in the org.
- **A team workspace's own**: its owners and admins publish them for every member.
- **A person's own**: they publish them for themselves, and they follow them into every workspace.

  The agent writes a skill in `skill-drafts/<name>/` and publishes it with the `skill` tool (`action: publish`, `scope: org`, `workspace` or `me`), which keeps it as a new version in the workspace's `.skills` slot (hidden from bash and the file tools). A person's own wins a name collision over the workspace's, which wins over the org's, which wins over a shipped one. An org admin can switch a skill off for everyone, and each person for themselves (docs/notes/skills.md). Every skill mounts at `/skills/<name>/`, wherever it is kept. Plain `skills/` folders in a workspace no longer load.

---

### Connectors and MCP

A connector is a grant a person makes, for themselves or for a workspace, plus
the policy over the tools that use it. Declare it on both builders: `cycls.Web`
serves the directory and the connect routes, `cycls.LLM` decides whose tools the
loop may offer.

```python
notion = cycls.OAuth2(
    "notion",
    authorize="https://api.notion.com/v1/oauth/authorize",
    token="https://api.notion.com/v1/oauth/token",
    client_id=cycls.env("NOTION_CLIENT_ID"),
    secret=cycls.env("NOTION_CLIENT_SECRET"),
    scopes=["read_content", "update_content"],
    api="https://api.notion.com",                       # gives the loop a {name}_request tool
    api_headers={"Notion-Version": "2022-06-28"},
    scope="either",                                     # "user", "workspace" or "either"
)

web = cycls.Web().auth(cycls.Clerk()).connectors(notion)
llm = cycls.LLM().model("anthropic/claude-sonnet-4-6").connectors(notion)
```

Three kinds of grant:

- **`cycls.OAuth2`**: authorization code with PKCE against a registered app, or
  against an MCP server that publishes its own authorization server.
- **`cycls.Key`**: a key the person pastes, with `hint=` as the field placeholder.
- **`cycls.Endpoint`**: a private URL that is itself the credential, bounded by
  `host=` so a typo or an internal address is refused.

Secrets in a declaration are `cycls.env("NAME")` references, resolved from the
deployment environment when used and never pickled. Storing a grant needs
`CYCLS_SECRET_KEY` in the container.

A name keys a connector's grants and settings, so it is letters, digits, `-` and
`_` (up to 64, starting with a letter or digit), and two connectors may not share
one: `Web.connectors` refuses the second. With `Web.cms(connectors=…)` the
directory's words (title, description, category, icon, prompts) come from the
CMS, in both languages; what the code declares fills in where the CMS has none.

**MCP servers.** `cycls.MCP` connects a remote MCP server. The harness speaks
Streamable HTTP itself, so every provider gets MCP, not only Anthropic. Tools are
discovered once per url and token and cached; a session opens only when a tool is
called.

```python
server = (
    cycls.MCP("https://mcp.example.com/mcp")
    .name("example")
    .token(cycls.env("EXAMPLE_TOKEN"))   # or .connector(notion) to act with a user's grant
    .allow("search", "create_issue")
)

llm = cycls.LLM().mcp(server)
```

`.server_side()` hands the server to the Anthropic connector instead, which is
anthropic/* only.

**Loading on demand.** A connector contributes one index line (about fifteen
tokens) to the system prompt, and the model calls `find_tools` to pull in the
schemas it needs. Loaded tools stay for the rest of the conversation.

**Approvals.** Every tool call is classified: reads always run, writes follow the
composer's Auto switch, destructive calls ask in both modes. An approval binds to
the exact arguments on the card, so a changed call asks again. Each person can
set allow / ask / never per tool, and an org admin can switch a connector off for
everyone.

**Choosing one connector.** An `@`-mention preloads a connector; the others stay
findable through `find_tools`. Send `"connectors_strict": true` with the turn's
`connectors` (or set `context.connectors_strict = True` in a custom agent) and the
others never enter the turn: no tools, no `find_tools` match, no Connect card, and a
picked connector that isn't connected gets its own card, never another's tools.

**For packages that ship connectors.** A package can harden or extend an `MCP` server without
touching how the SDK runs it: the SDK still owns the session, discovery, the bearer, the
caller's grant, the approval card and the person's allow / ask / never.

- `MCP.client_factory(fn)` picks the http client for the tool list, the prompts and every
  call: `fn(url=, headers=, timeout=)` returns an `httpx2.AsyncClient`, `url` being the
  address it is for (a person's own, when the connector carries one). The SDK enters and
  closes it and adds the bearer. A listing is kept per client, so two servers that reach the
  same address differently never share a catalogue, and the factory must be hashable (a function
  or a frozen dataclass).
- `MCP.hooks(tools=, prompts=, handler=)`. `tools(found, *, url, connected)` filters what
  discovery found (`.allow()` still applies after), told the address it came from and
  whether the caller holds a grant, never the token. `prompts=False` asks the server for
  no prompt templates. `handler(raw_name, call) -> call` wraps a call;
  approvals, per-tool policy and the grant wrap the result, so a hook cannot skip them.
- `MCP.limit(n)` keeps at most `n` tools from a listing and asks for no page past them.
  `MCP.anonymous(False)` is for a server that answers only a signed-in person: a caller
  with no grant sees none of its tools and nothing is sent to it for them.
- `MCP.local(tools, run, grant=True)` serves tools the package implements itself, a REST
  API with no MCP server or one action the agent runs, through the same pipeline. `tools`
  are `mcp.types.Tool` objects and `run(name, inp, ctx, token, url)` is awaited with what the
  connector holds for the caller. With `grant=True` the SDK checks the grant first: someone
  with none gets the Connect card, `run` is never reached and the tool is not listed to
  them. `grant=False` is for an action that needs no credential (saving an address, signing
  out). A local tool shadows a remote one of the same name; `MCP()` with no url is enough.
- An addressed OAuth connector (`addressed = True`, `kind == "oauth"`) is called with both its
  address and the caller's token. `endpoint(ws)` and `bearer(ws)` are read as a pair for one
  caller, and a connector whose address changed in between yields neither, so a token is
  never sent to an address other than the one it was read with. `bearer` must answer only for
  the connector's current address.
- `cycls.connect` is the supported surface for the rest: `verify_state`, `approval_key`,
  `get_grant` / `put_secret` / `delete_grant` (a sign-in, kept under its connector's name),
  `notes`, `open_workspace`, `CLIENT_NAME`. Anything else under `cycls._agent` is internal.
- `cycls.connect.notes(ws, connector, shared=False)` is a connector's own corner for short-lived
  records, beside its sign-ins and encrypted like them: the caller's, or the workspace's with
  `shared`. `get`, `put(key, value, ttl=)`, `claim(key, ttl=)` (create-only: one caller wins
  until it lets go or the time runs out) and `delete`. Every note says how long it lives, a week
  at most; past that it reads as absent, and a write clears the corner's expired ones.
  Disconnecting removes them with the sign-in. No key reaches outside the corner.
- An `OAuth2(mcp=…)` subclass overrides `discover()` and `register(meta, redirect)` to choose how
  the server is reached (a pinned client, say); the SDK keeps the registered client. A grant is
  refreshed once across every container: the others wait for the token it saves.

**Provider refusals.** If a provider sends the person back with `?error=…`, the callback
checks the signed state, spends it, stores nothing, and tells the opening page with a
`cycls:connect_failed` message (reason code only, to the page's own origin); the popup stays open to say so.

**Declaration hygiene.** Connector objects are built on your machine and pickled
into the deployment, so a file of declarations must hold no functions and no
module-level values a callable would close over. A `.writes()` classifier or a
tool handler lives in the file you deploy, not in an imported module.

---


## Authentication

Auth providers are first-class objects. Both `cycls.Clerk` and `cycls.JWT` support dev/prod dual-mode out of the box, Cycls picks the right JWKS URL at serve time.

```python
# Cycls's hosted Clerk (default), dual-mode
web = cycls.Web().auth(cycls.Clerk())

# Custom Clerk tenant
web = cycls.Web().auth(cycls.Clerk(
    jwks_url="https://clerk.mycompany.com/.well-known/jwks.json",
    dev_jwks_url="https://dev-clerk.mycompany.com/.well-known/jwks.json",
))

# Generic OIDC (Auth0, WorkOS, Okta, Supabase, Firebase)
web = cycls.Web().auth(cycls.JWT(
    jwks_url="https://my-prod.auth0.com/.well-known/jwks.json",
    dev_jwks_url="https://my-dev.auth0.com/.well-known/jwks.json",
    issuer="https://my-prod.auth0.com/",
))
```

### User object

When auth is set, `context.user` is populated:

| Property | Description |
|---|---|
| `user.id` | Unique user ID |
| `user.org_id` | Organization ID (if set) |
| `user.org_slug` | Organization slug |
| `user.org_role` | Role in org |
| `user.org_permissions` | List of permissions |
| `user.plan` | Subscription plan |
| `user.features` | Feature flags |

---

## Analytics and Monetization

```python
web = (
    cycls.Web()
    .auth(cycls.Clerk())
    .analytics(True)
    .cms(brand="https://cms.cycls.ai/agents/my-agent")
)
```

`.cms(...)` pulls branding from the Cycls CMS, which drives wallet-pass UI and [Cycls Pass](https://cycls.com) monetization.

`context.user.plan` exposes the authenticated user's subscription tier, set by your auth provider's JWT claim. The Cycls-hosted Clerk app emits values like `"u:free_user"` / `"o:free_org"` (user-plan / org-plan prefixes) and `"cycls_pass"` for paid subscribers. Gate features by inspecting the value:

```python
if context.user.plan == "cycls_pass":
    yield "Premium features unlocked."
else:
    yield "Upgrade for full access."
```

### Free-tier quota recipe

Block free orgs (b2b) and rate-limit free users (b2c) with a per-user counter. `cycls.DB` stores it on the workspace volume; the key is the month, so history accumulates and resets happen naturally.

```python
from datetime import datetime, timezone
import cycls

FREE_MONTHLY_LIMIT = 10

@cycls.agent(image=image, web=web,
             volumes={"/workspace": cycls.Volume("my-agent")})
async def my_agent(context):
    user = context.user
    exempt = not context.prod   # local dev is never blocked

    if user.plan == "o:free_org" and not exempt:
        cycls.log("cap_hit", user=user, chat_id=context.chat_id, kind="org_free")
        yield {"type": "callout", "callout": "This workspace needs a paid plan.", "style": "error"}
        yield {"type": "ui", "action": "open_plan_modal"}
        return

    db = cycls.DB(context.workspace)
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    entry = await db.get(f"usage/{month}", {"count": 0})

    if user.plan == "u:free_user" and entry["count"] >= FREE_MONTHLY_LIMIT and not exempt:
        cycls.log("cap_hit", user=user, chat_id=context.chat_id,
                  kind="user_free_monthly", count=entry["count"])
        yield {"type": "callout",
               "callout": f"Free tier limit reached ({FREE_MONTHLY_LIMIT}/mo).",
               "style": "warning"}
        yield {"type": "ui", "action": "open_plan_modal"}
        return

    entry["count"] += 1
    await db.put(f"usage/{month}", entry)

    async for ev in llm.run(context=context):
        yield ev
```

`cycls.DB(context.workspace)` is a per-user JSON store persisted on the `/workspace` volume: `await db.get(key, default)`, `await db.put(key, value)`, `db.items(prefix=...)`, `db.delete(...)`. `cycls.log(level, user=, chat_id=, **fields)` emits one structured line the log backend captures, queryable later via `cycls logs -q` and `cycls sql`.

---

## HTTP Extension

Agents expose a FastAPI-style router via `.server` for webhooks, health checks, OAuth callbacks, and any custom routes. Registrations are recorded and replayed onto the real `APIRouter` inside the container, so the decorators (`.get`, `.post`, `.api_route`, `.websocket`, ...) work as usual. Use `Depends(my_agent.auth)` to protect routes with the same Clerk JWT the chat endpoint uses.

```python
from fastapi import Depends


@cycls.agent(web=cycls.Web().auth(cycls.Clerk()),
             volumes={"/workspace": cycls.Volume("my-agent")})
async def my_agent(context):
    async for ev in llm.run(context=context):
        yield ev


@my_agent.server.api_route("/webhook", methods=["POST"])
async def stripe_webhook(request):
    payload = await request.json()
    ...
    return {"ok": True}


@my_agent.server.api_route("/profile", methods=["GET"])
async def profile(user = Depends(my_agent.auth)):
    return {"id": user.id}
```

---

## Running

### CLI (recommended)

```bash
cycls init [name]           # scaffold a starter file
cycls run my_agent.py       # local Docker + hot-reload
cycls run func.py --remote  # cloud dev: warm executor / live dev-URL hot-swap
cycls deploy my_agent.py    # production
cycls shell my_agent.py     # bash inside the built image
cycls ls                    # list deployments
cycls rm <name>             # delete a deployment
cycls logs <name> -f        # tail logs (-q for structured filters)
cycls cost <name>           # aggregate LLM spend
cycls sql [QUERY]           # SQL over logs + billing
cycls volume ls             # manage volumes (create, put, get, rm, delete)
```

Full reference: [cli.md](cli.md).

### Programmatic

```python
my_agent.local()             # local Docker + hot-reload
my_agent.local(watch=False)  # local Docker, no watch
my_agent.deploy()            # production deploy
```

For script-mode execution (`python my_agent.py`), wrap in the standard Python idiom:

```python
if __name__ == "__main__":
    my_agent.local()
```

---

## `@cycls.function`, Containerized Compute

For batch jobs, data processing, and services without a chat UI.

```python
@cycls.function(image=cycls.Image().pip("numpy"))
def compute(x, y):
    import numpy
    return (y * numpy.arange(x)).tolist()


print(compute.run(5, 2))   # [0, 2, 4, 6, 8]
```

Running a service:

```python
@cycls.function(image=cycls.Image().pip("fastapi", "uvicorn"))
def api_server(port):
    from fastapi import FastAPI
    import uvicorn

    app = FastAPI()

    @app.get("/")
    async def root():
        return {"message": "hello from a containerized FastAPI service"}

    uvicorn.run(app, host="0.0.0.0", port=port)


api_server.run(port=8000)
```

### Scheduling

Bare functions deploy as remote-callable endpoints (`cycls.remote("name")(...)`). Add `schedule=` and the platform calls the deployed function on a cron, pair it with a volume so output lands somewhere durable:

```python
@cycls.function(schedule=cycls.Cron("0 3 * * *", timezone="Asia/Riyadh"),
                volumes={"/reports": cycls.Volume("daily-reports")})
def nightly():
    ...
```

Details: [function.md](function.md), [cron.md](cron.md).

### Function vs Agent

| | `@cycls.function` | `@cycls.agent` |
|---|---|---|
| Input | Function args | `context` (messages, user) |
| Output | Return value | Yielded stream |
| Web UI | No | Yes |
| LLM loop | No | Yes (via `llm.run()`) |
| Use case | Batch jobs, services, cron | Chat interfaces |

### Function methods

| Method | Description |
|---|---|
| `.run(*args, **kwargs)` | Execute locally in Docker and return result |
| `.remote(*args, **kwargs)` | Execute on Cycls Cloud with current code |
| `.watch(*args, **kwargs)` | Run with file watching |
| `.build(*args, **kwargs)` | Build standalone Docker image |
| `.deploy(*args, **kwargs)` | Deploy to Cycls cloud |

---

## API Endpoints

Every agent exposes these HTTP endpoints:

```
POST /                     # Cycls streaming protocol (SSE); /chat is an alias
POST /chat/completions     # OpenAI-compatible format
GET  /config               # App config (title, plan, auth flag, ...)
POST /transcribe           # Voice input → text (the cycls-transcribe service, or OpenAI)
POST /transcribe/warm      # The mic started recording: warm a listener (a hint)
GET  /og.png               # Social-preview image

# Authenticated:
GET    /chats                 # List chats
GET    /chats/<id>            # Get chat
PUT    /chats/<id>            # Create or update
DELETE /chats/<id>            # Delete

GET    /files                 # List files (?path=subdir)
GET    /files/<path>          # Download (?download for header)
PUT    /files/<path>          # Upload (multipart)
PATCH  /files/<path>          # Rename (body: {"to": "new/path"})
POST   /files/<path>          # Create directory
DELETE /files/<path>          # Delete

POST   /share                 # Create a share link for a chat
GET    /share                 # List share links
DELETE /share/<token>         # Revoke
GET    /shared/<user>/<token> # Public share page (+ /data, /file/<path>, /fork; /card.png: its social card)
GET    /shared/<code>         # Its short link (POST /share's `short`): goes on to the page above
```

Sessions and files are per-user under `/workspace/<user_id>/`. Path traversal is blocked. State routers (chats, files, share) are only installed when auth is configured.

---

## Environment Variables

| Variable | Purpose |
|---|---|
| `CYCLS_API_KEY` | Cycls deploy API key |
| `CYCLS_BASE_URL` | Cycls API base URL (defaults to `https://api.cycls.ai`) |
| `ANTHROPIC_API_KEY` | Anthropic API key (auto-picked by adapter) |
| `OPENAI_API_KEY` | OpenAI API key (auto-picked by adapter) |
| `CYCLS_TRANSCRIBE` | The function the `Transcribe` tool calls (default `cycls-transcribe`; empty: no tool) |
| `TRANSCRIBE_URL` / `TRANSCRIBE_SECRET` | The cycls-transcribe service, for the microphone |
| `ELEVENLABS_API_KEY` | The speech API's key, for the microphone |
| `TRANSCRIBE_ENGINE` | `elevenlabs` or `cycls`: which engine hears the microphone first (default: the service when `TRANSCRIBE_URL` is set) |
| `TRANSCRIBE_DAILY_HOURS_ORG` / `TRANSCRIBE_DAILY_HOURS_USER` | Transcription allowance a day, in hours of audio (24 / 6; 0 = no limit) |
| `VITE_CLERK_PUBLISHABLE_KEY` | Frontend Clerk publishable key (optional override) |

---

## Troubleshooting

**Docker not running**

```bash
# macOS/Windows: start Docker Desktop
# Linux:
sudo systemctl start docker
```

**Missing API key**

```bash
export CYCLS_API_KEY=your_key
```

**Port already in use**

```python
my_agent.local(port=3000)
```

**Force rebuild Docker image**

```python
image = cycls.Image().pip("numpy").rebuild()
```

---

## Next Steps

- [function.md](function.md), the full remote-execution story
- [volume.md](volume.md), persistent storage in depth
- [cron.md](cron.md), scheduled functions
- [cli.md](cli.md), every CLI verb
- Explore the [examples](../examples/) directory for working code
- Read the [README](../README.md) for the architectural overview
- Visit [cloud.cycls.com](https://cloud.cycls.com) for deploys and billing
- Full documentation at [docs.cycls.com](https://docs.cycls.com)
