"""Tool schemas, execution, and dispatch. Each built-in is stored in Anthropic
API shape (`type` / `name` / `description` / `input_schema`) and registered in
`_BUILTINS`; `build_tools` emits them as-is. User-supplied custom tools come
through `_normalize_tool` (accepts the camelCase `inputSchema` form too)."""
import asyncio, base64, html, inspect, ipaddress, json, os, pathlib, posixpath, re, socket, time, uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import NamedTuple
from . import pdf, skills
from .agent import TOOL as _AGENT_TOOL
from ..connectors import approval_key
from ..logs import log
from ..state import _exec_database, app_shelf, apps_db, db_refusal
from .. import credentials, delegation, spill, trash
from ..paths import _TMP_ERROR, MANAGED, _resolve_path, _safe_filename
# the Design tool lives in cycls/_agent/design; its names are re-exported here
from ..design.tool import (DESIGN_LOADED, _DESIGN_SHORT, _DESIGN_TOOL, _DESIGN_TOOL_SHORT, _DESIGN_WORDS,
    _DESIGN_WORDS_AR, _GUIDE_LOADED, _GUIDE_NOT_RUN, _design_short, design_called, design_tool, design_wanted)
from ..design.brand import (_BRAND_COLOR_KEYS, _HEX, _brand_palette, _contrast, _first_color, _load_brand,
    _luminance, _norm_hex, _readable_on)
from ..design.images import (_BRAND_LOGOS, _DESIGN_IMAGES_MAX, _DESIGN_IMAGE_MAX, _DESIGN_QA_MAX,
    _DESIGN_QA_SLIDES, _DESIGN_QA_TYPES, _DESIGN_SVG_MAX, _exif_orientation, _image_size, _image_slot,
    _jpeg_size, _no_such_image, _place_image)
from ..design.prepare import (_DECK_THEMES, _DESIGN_SIZES, _NUMERIC, _OP_NUMERIC, _PAPER, _SHEET_ROWS,
    _block_data, _brand_theme, _frame_size, _mend_json_tail, _num, _number, _prepare_deck, _prepare_document,
    _prepare_ops, _prepare_pages, _prepare_slide, _prepare_spec, _sheet)
from ..design.extract import (_DIRECTION_MARKS, _PDF_CUT_DPI, _PDF_LOOK_DPI, _PDF_PICTURES, _PDF_PICTURE_MIN,
    _PDF_TABLE_ROWS, _PDF_TEXT_ALL, _PDF_TEXT_PAGE, _SHAPED, _SHAPED_ARABIC, _laid_out_tables, _pdf_page,
    _pdf_parts, _run_tool)
from ..design.report import _OUTLINE_STYLE, _edit_names, _layout_check, _outline_text, _page_changes
from ..design.files import (_DECK_EXTS, _DESIGN_EXTS, _designs_there, _find_design, _free_design, _rendered_copy,
    _save_pages, _stem_of, _write_beside)
from ..design.actions import (_BLOCK_KINDS, _DOCUMENT_ACTIONS, _FILE_ACTIONS, _SLIDE_ACTIONS, _document_source,
    _edits_hold, _edits_since_render, _exec_design_file, _exec_document, _exec_slides, _render_document,
    _sections_text, _seen_pages, _to_the_room)
from ..design.run import _design_step, _exec_design
# The Video tool lives in cycls/_agent/video: the client to the cycls-video service, the tool as the
# model is given it (short until a chat uses it; tools/ondemand.py swaps in the whole form), and
# the executor.
from ..video.tool import VIDEO_PROMPT, video_tool
# The Transcribe tool lives in cycls/_agent/transcribe: the client to the cycls-transcribe service,
# the tool's schema and its executor.
from ..transcribe.tool import TRANSCRIBE_TOOL, transcribe_step
from ..transcribe.run import exec_transcribe
from ..video.run import _exec_video, _video_step
from ..office.docs import DOCS_PROMPT, DOCS_TOOL, docs_step, exec_docs
from ..office.sheets import PRINT_SHEET_TOOL, SHEETS_PROMPT, SHEETS_TOOL, exec_print_sheet, exec_sheets, print_step, sheets_step

TRASH_MOUNT, SHIMS_MOUNT = "/workspace-trash", "/opt/cycls-bin"   # created by the image (Agent._base_run)

MAX_OUTPUT = 2_000_000   # memory ceiling; the loop spills anything large to .tmp/
BASH_MAX = 300           # seconds a command may ask for (the default is the LLM's `.bash_timeout`, 120)
_UNATTENDED = {"PYTHONUNBUFFERED": "1",   # a stopped command's output is not lost in a buffer
               "PIP_NO_INPUT": "1", "PIP_NO_CACHE_DIR": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
               "DEBIAN_FRONTEND": "noninteractive", "GIT_TERMINAL_PROMPT": "0"}   # no prompt nobody answers
READ_MAX = 50_000        # chars per read (~25k tokens) — attachments inline through read

_IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp"}
_DOC_EXTS = {"pdf"}

# Documents are read as text by a deployed Cycls function (Cycls/cycls-parser); point it at your own, or set it
# empty to read them as before — which is also what `read` does whenever the parser is unavailable.
PARSER = os.environ.get("CYCLS_PARSER", "cycls-parser")
_PARSED_EXTS = {"pdf", "doc", "docx", "docm", "ppt", "pptx", "pptm", "pps", "ppsx", "ppsm",
                "xls", "xlsx", "xlsm", "xlsb", "odt", "ods", "odp", "rtf", "epub"}
_PARSE_MAX = 50 * 1024 * 1024
_PARSE_TIMEOUT = 120   # seconds — a 200-page PDF takes about 10
_PAGE_TIMEOUT = 30     # one page takes 1-3; past this its picture is read instead
_PAGE_ONE = re.compile(r"\bpage 1\b")   # how the parser names a page read on its own

_BASH_TOOL = {
    "type": "custom",
    "name": "bash",
    "description": (
        "Execute a shell command in the workspace sandbox.\n\n"
        "Usage:\n"
        "- Working directory is /workspace. Never prefix commands with `cd /workspace`.\n"
        "- Scratch goes in `.tmp/`: downloads, intermediate data, anything the user should not see in their files — it "
        "is hidden and cleaned up. Files the user "
        "keeps go in the workspace root. Never /tmp: every command gets its own, gone when it exits.\n"
        "- Installed: python-docx, openpyxl, python-pptx, pymupdf, pdfplumber, pypdf, weasyprint, pillow, pillow-heif, "
        "numpy, pandas, resvg_py (SVG to PNG: `svg_to_bytes(svg_string=...)`), arabic-reshaper, python-bidi, hijridate, "
        "beautifulsoup4, requests, pyyaml, markdown; and rg, jq, curl, file, unzip, zip, ps, pdftoppm. "
        "`pip install` adds others, up to 50 MB.\n"
        "- Use `rg` or `rg --files` for searching — it's faster than grep.\n"
        "- Use `jq` to extract fields from JSON.\n"
        "- Use the `read` tool (not cat/head/tail) for viewing files.\n"
        "- Use the `edit` tool to create OR modify files — never `cat >`, `echo >`, heredocs, or `sed`/`awk`. Bash for files bypasses safety checks and blows the output-token budget on long content.\n"
        "- Always quote paths containing spaces with double quotes.\n"
        "- Large output is saved to `.tmp/` with a preview — analyse it with jq, rg or python.\n"
        "- Default timeout is 120s, at most 300s (`timeout`, in milliseconds). Split a longer job into steps.\n"
        "- Avoid destructive commands (`rm -rf`) unless the user explicitly asks.\n"
        "- When issuing multiple independent commands, send multiple bash tool calls in parallel rather than chaining with &&."
    ),
    "input_schema": {"type": "object", "properties": {
        "command": {"type": "string", "description": "The shell command to execute."},
        "timeout": {"type": "integer", "description": "Timeout in milliseconds (default: 120000, max: 300000)."},
        "description": {"type": "string", "description": "What this command does in 5 to 10 plain words, in the language of the person's latest message. They see it, so no code. Example: 'Convert the report to PDF', 'Count the rows in the sheet'."},
    }, "required": ["command", "description"]}
}

_READ_TOOL = {
    "type": "custom",
    "name": "read",
    "description": (
        "Read a file from the workspace.\n\n"
        "Usage:\n"
        "- Reads text files with line numbers (cat -n format, 1-indexed).\n"
        "- Reads images (PNG, JPG, GIF, WebP) visually — you will see their contents.\n"
        "- Reads documents (PDF, Word, PowerPoint, Excel, OpenDocument, RTF, EPUB) as Markdown text. "
        "A long one shows its beginning and keeps the full text in .tmp/, to continue with offset or search with rg.\n"
        "- `pages` (e.g. pages='1-5') reads PDF pages by number, each marked [page N]; a scanned page, or one whose "
        "text is garbled, is read off its picture. Maximum 20 pages per read. Add `picture: true` to see the pages "
        "as images instead: a chart, a stamp, the layout.\n"
        "- Returns up to 50,000 characters per call; a longer file ends with the offset to continue from.\n"
        "- When you already know which part of the file you need, use offset and limit to read only that part.\n"
        "- Only reads files, not directories. Use `ls` via bash for directories.\n"
        "- If you need to read a file the user mentioned, always use this tool — assume the path is valid.\n"
        "- It is okay to read a file that does not exist; an error will be returned."
    ),
    "input_schema": {"type": "object", "properties": {
        "path": {"type": "string", "description": "Relative path to read (e.g. src/main.py)"},
        "offset": {"type": "integer", "description": "Start line, 1-indexed (default: 1)"},
        "limit": {"type": "integer", "description": "Max lines to read. Omit to read as much as fits."},
        "pages": {"type": "string", "description": "PDF pages to read, e.g. '1-5' or '3'. Max 20 pages."},
        "picture": {"type": "boolean", "description": "With pages: see them as images instead of reading their text."},
    }, "required": ["path"]}
}

_DATABASE_TOOL = {
    "type": "custom",
    "name": "database",
    "description": (
        "Persistent key-value store with two shelves, picked by the key:\n"
        "- Your own memory: any key not under `apps/`. PER USER — no other member and no app sees "
        "it. Notes, preferences, task progress across turns and chats.\n"
        "- An app's data: `apps/<slug>/<key>` is exactly what the app at apps/<slug>/ reads and "
        "writes with `cycls.get`/`cycls.set`, shared by the workspace. This tool is the only way to "
        "it — it is not a file, so bash and the file tools cannot reach it. "
        "`scan` with prefix `apps/<slug>/` lists an app's keys.\n"
        "Atomic per-key writes, prefix scans. Anything a teammate must read goes in a workspace "
        "file or an app's data, not your memory.\n\n"
        "Commands:\n"
        "- get:    read a value at `key`. Returns the stored JSON or 'not found'.\n"
        "- put:    write `value` (any JSON-serializable type) at `key`. On an app's key, put only what you "
        "read with `get` (or `scan`) in this conversation, changed: it is refused if you never read the value, or "
        "if someone changed it in the app since — then `get` it again and apply your change to what is there.\n"
        "- delete: remove `key`. Trailing slash wipes a namespace (`notes/` removes everything under it); in an "
        "app's data only a group below the slug (`apps/<slug>/<group>/`), never the whole app at once.\n"
        "- scan:   list {key, value} pairs whose key starts with `prefix`. "
        "Truncates at `limit` (default 100) so a huge prefix won't blow the context.\n\n"
        "Keys are slash-separated (e.g. `tasks/<id>`). Cannot start with `/` or contain `..`."
    ),
    "input_schema": {"type": "object", "properties": {
        "command": {"type": "string", "enum": ["get", "put", "delete", "scan"]},
        "key": {"type": "string", "description": "Key to operate on (get, put, delete)."},
        "value": {"description": "Value to store (put only): the JSON value itself — a list or object as it "
                                 "is, never a string holding JSON."},
        "prefix": {"type": "string", "description": "Key prefix (scan only). Empty = all keys."},
        "limit": {"type": "integer", "description": "Max results returned by scan (default 100)."},
    }, "required": ["command"]}
}

_EDIT_TOOL = {
    "type": "custom",
    "name": "edit",
    "description": (
        "Edit or create files in the workspace.\n\n"
        "Usage:\n"
        "- You MUST read a file with the `read` tool before editing it.\n"
        "- When using text from read output, preserve exact indentation (tabs/spaces) as shown after the line number.\n"
        "- The edit will FAIL if old_str is not unique in the file. Provide enough surrounding context to make it unique.\n"
        "- ALWAYS prefer editing existing files. NEVER create new files unless explicitly required.\n"
        "- Only use emojis if the user explicitly requests it.\n\n"
        "Commands:\n"
        "- str_replace: Replace old_str with new_str (old_str must appear exactly once).\n"
        "- create: Create a new file with file_text as content.\n"
        "- insert: Insert new_str after line insert_line (0 = the top of the file)."
    ),
    "input_schema": {"type": "object", "properties": {
        "path": {"type": "string", "description": "Relative path to edit"},
        "command": {"type": "string", "enum": ["str_replace", "create", "insert"]},
        "old_str": {"type": "string", "description": "Exact string to replace (must be unique in file)"},
        "new_str": {"type": "string", "description": "Replacement string or text to insert"},
        "file_text": {"type": "string", "description": "Full file content (create only)"},
        "insert_line": {"type": "integer", "description": "Line number to insert after, as `read` numbers them; 0 inserts at the top (insert only)"},
    }, "required": ["path", "command"]}
}

_CANVAS_TOOL = {
    "type": "custom",
    "name": "canvas",
    "description": (
        "Show a FINISHED file to the person in the canvas (a side panel). Renders markdown, HTML, PDF, "
        "images, audio/video, code/text, CSV, Excel (xlsx/xls/ods) and 3D models (glb/gltf); other types "
        "offer a download.\n\n"
        "Call it once, when a deliverable you made is complete. A file that is open updates by itself after "
        "your edits. `docs`, `sheets` and `design` open a file on the canvas when they create it: don't call "
        "`canvas` after them, except to show an existing file of theirs that this chat hasn't opened yet.\n"
        "Never for scratch: scripts, notes, drafts, helper or config files, or anything you are still "
        "editing. Give the workspace-relative path; link any other file in your reply."
    ),
    "input_schema": {"type": "object", "properties": {
        "path": {"type": "string", "description": "Relative path of the file to display (e.g. report.xlsx)."},
    }, "required": ["path"]}
}

# Portable web tools (Brave search + a generic fetch), client-side so they run
# on any provider. `WebSearch` enables the pair; `web_search="native"` swaps in
# the provider's own server-side search instead (Anthropic only, for now).
_WEB_SEARCH_TOOL = {
    "type": "custom",
    "name": "web_search",
    "description": (
        "Search the web with Brave. Returns JSON — `{query, results: [{title, "
        "url, snippet}]}` — ranked, each snippet holding the most relevant "
        "passages from the page. One call is usually enough; when a result's "
        "snippet isn't sufficient, follow up with `web_fetch` on its URL.\n"
        "Search BEFORE answering — never from memory — whenever:\n"
        "- the answer could have changed since training: news, prices, versions, "
        "people's roles, laws, schedules\n"
        "- the question involves niche or specialized detail — small entities, "
        "local info, fan wikis, fiction/lore, regulations. Your memory of "
        "specifics is unreliable even when the topic feels familiar.\n"
        "- the user names a source (a wiki, site, or publication) — consulting it "
        "is mandatory, never answer on its behalf\n"
        "- the user disputes something you said — verify before re-answering; "
        "confidence is not a reason to skip\n"
        "- getting a small detail wrong is costly\n"
        "Keep queries short and specific (1-6 words), in the language of the "
        "likely best sources; if results miss, reformulate with different terms "
        "rather than repeating.\n"
        "Cite only URLs this tool or `web_fetch` returned — the user sees them "
        "as source chips, so a URL you invented is visibly unbacked. Never "
        "attribute a claim to a source you did not retrieve; if results don't "
        "contain the answer, say so — don't fill the gap.\n"
        "Do NOT end your answer with a 'Sources:' list — the client already "
        "shows every result the search returned, as chips under your answer. "
        "Link inline only where a specific claim needs its source named."
    ),
    "input_schema": {"type": "object", "properties": {
        "query": {"type": "string", "description": "The search query."},
        "count": {"type": "integer", "description": "Number of results (default 5, max 20)."},
        "country": {"type": "string", "description": "2-letter country code (e.g. 'sa', 'us') — biases ranking toward that region. Set it when regional or local results matter; omit for global topics."},
        "search_lang": {"type": "string", "description": "2-letter language code (e.g. 'ar', 'en') — restricts result language. Set it only when sources must be in that language; omit to let the query language decide."},
    }, "required": ["query"]}
}
_WEB_FETCH_TOOL = {
    "type": "custom",
    "name": "web_fetch",
    "description": (
        "Fetch a web page by URL and return its readable text. Use after "
        "`web_search` when you need the full page, not just the passages — and "
        "ALWAYS when the user gives a URL or points at a specific page. "
        "Give the exact http(s) URL."
    ),
    "input_schema": {"type": "object", "properties": {
        "url": {"type": "string", "description": "The full http(s) URL to fetch."},
        "max_chars": {"type": "integer", "description": "Max characters to return (default 20000)."},
    }, "required": ["url"]}
}
_NATIVE_WEB_SEARCH = {"type": "web_search_20250305", "name": "web_search"}

# Full browser automation, backed by the shared real-Chrome service (see
# cycls/_agent/browser). Enabled by "Browser" in allowed_tools, but only offered
# to the model when the service is configured — else it's silently absent, like
# an unconfigured office-render. The page persists BETWEEN calls in a turn, so
# the model works step by step; it acts on elements by the number `read` prints.
_SCREENS = {"phone": (390, 844), "tablet": (820, 1180), "laptop": (1280, 800), "desktop": (1920, 1080)}
_BROWSER_TOOL = {
    "type": "custom",
    "name": "browser",
    "description": (
        "Drive a REAL web browser for things a plain fetch can't do: pages "
        "behind JavaScript, logins, search boxes, forms, multi-step flows. The "
        "page stays OPEN between calls this turn — work step by step:\n"
        "- open {url,size?}  go to a web page, drawn at a laptop's size unless `size` says phone, tablet or "
        "desktop. A page you made (its workspace .html path) only to look into a problem the person reported; "
        "it has no localStorage there. The browser runs on another machine and gets only that file, so its "
        "images must be inlined. Never an app (apps/<slug>/)\n"
        "- read              get the page text + a NUMBERED list of the "
        "clickable/typable elements\n"
        "- click {ref}       click element number `ref` from the last read\n"
        "- type {ref,text}   type text into element `ref`\n"
        "- press {key}       press a key, e.g. 'Enter'\n"
        "- back              go back\n"
        "- screenshot {path?} a picture of the page, for you: nothing is shown to the person. To show them a "
        "page, give `path` in their files (e.g. screenshots/home.png) and put it in your reply as an image\n"
        "- download {ref|url} save a file the page offers into the workspace — "
        "a download button/link `ref` (from the last read), or a direct file "
        "`url` (uses the page's session, so files behind a login work); then "
        "open it with bash/python (e.g. pandas for .xlsx)\n"
        "- evaluate {script} run JavaScript in the page and get its return value "
        "— for SCRAPING structured data the `read` text truncates (e.g. every row "
        "of a table). `script` is a JS expression or arrow function returning "
        "JSON-serializable data, e.g. "
        "\"[...document.querySelectorAll('table tr')].map(r=>[...r.cells].map(c=>c.innerText))\"\n"
        "Always `read` first to learn the element numbers, then act by number. "
        "After each click/type the page is re-read for you — use the fresh "
        "numbers. Prefer this over web_fetch whenever a site needs interaction "
        "or renders its content with JavaScript."
    ),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string",
                   "enum": ["open", "read", "click", "type", "press", "back",
                            "screenshot", "download", "evaluate"],
                   "description": "What to do."},
        "url": {"type": "string", "description": "For `open`: an http(s) URL, or the path of a page you made that the person reported a problem with. For `download`: the full http(s) URL."},
        "size": {"type": "string", "enum": list(_SCREENS), "description": "For `open`: the screen to draw the page at: phone (390 wide), tablet (820), laptop (1280, the default) or desktop (1920)."},
        "path": {"type": "string", "description": "For `screenshot`: where in the person's files to save it, only to show it to them (e.g. screenshots/home.png)."},
        "ref": {"type": "integer", "description": "For `click`/`type`/`download`: the element number from the last `read`."},
        "text": {"type": "string", "description": "For `type`: the text to enter."},
        "key": {"type": "string", "description": "For `press`: the key, e.g. 'Enter'."},
        "script": {"type": "string", "description": "For `evaluate`: JavaScript returning JSON-serializable data."},
    }, "required": ["action"]}
}


_BUILD_APP_TOOL = {
    "type": "custom",
    "name": "build_app",
    "description": (
        "Bundle a source folder into one self-contained HTML file and install it as an app the "
        "user opens from the Apps tab. Write the source with the editor first — `index.html` is the "
        "entry — and pass the folder; never paste source here. It stays, so you can rebuild.\n"
        "Everything is inlined under a CSP: no external script or font, and the app cannot fetch. "
        "React 19.2.8 (`createRoot`), Tailwind v4 via `@import \"tailwindcss\"`, and: "
        "@base-ui/react, @dnd-kit/core, @dnd-kit/modifiers, @dnd-kit/sortable, @dnd-kit/utilities, @hookform/resolvers, @radix-ui/react-slot, @tanstack/react-table, @tanstack/react-virtual, class-variance-authority, clsx, cmdk, date-fns, embla-carousel-react, input-otp, lucide-react, motion, radix-ui, react-day-picker, react-dom, react-hook-form, recharts, sonner, tailwind-merge, tailwind-variants, tw-animate-css, vaul, zod. "
        "Nothing else — you cannot add a dependency.\n"
        "In the app: `cycls.read`/`write` reach files in `data/` in its own folder, `cycls.get`/`set` "
        "a key-value store the workspace shares (you read and write it with `database` at "
        "`apps/<slug>/<key>`), `cycls.onChange(fn)` runs when that data or those files changed under "
        "the app (you, a teammate) so it can read them again, `cycls.ctx.user` is who is viewing "
        "({id, name, role}), `await cycls.people()` the workspace's members with their pictures, "
        "`await cycls.who(key)` who last changed a shared key and when (store people's ids, never their "
        "names), `cycls.save(name, content)` asks where to put a file anywhere, and "
        "`await cycls.connector(name).json(path, init)` calls a connected connector's REST API with "
        "the credential attached server-side — so a dashboard stays live and holds no key. Never put "
        "an API key in app source. The app follows the chat's light or dark mode by itself (the `dark` class "
        "on <html>, and `cycls.onTheme(fn)`): give it no theme toggle and store no theme.\n"
        "On failure the build log comes back."
    ),
    "input_schema": {"type": "object", "properties": {
        "slug": {"type": "string", "description": "Folder under apps/, lowercase, e.g. `burnup`."},
        "source": {"type": "string", "description": "Folder holding the source, e.g. `apps/burnup/src`."},
        "name": {"type": "string", "description": "Display name in the Apps tab."},
        "description": {"type": "string", "description": "One line on what it is for; a later session reads this."},
        "icon": {"type": "string", "description": "An emoji, or an image file in the app's folder."},
    }, "required": ["slug", "source"]}
}


_SUGGEST_TOOL = {
    "type": "custom",
    "name": "suggest",
    "description": (
        "Offer ONE follow-up message as a one-tap chip above the composer, written as the "
        "user would send it."
    ),
    "input_schema": {"type": "object", "properties": {
        "text": {"type": "string", "description": "The follow-up, in the user's voice and language. Under 80 characters."},
    }, "required": ["text"]}
}

_ASK_MAX_QUESTIONS = 3

_ASK_TOOL = {
    "type": "custom",
    "name": "ask",
    "description": (
        "Ask the user up to 3 questions on one card above the composer, and stop. "
        "A question with options also gets a line to write their own answer in, so never "
        "add an 'Other' option, and never write 'choose one of the following'. "
        "Everything in the user's language."
    ),
    "input_schema": {"type": "object", "properties": {
        "questions": {"type": "array", "minItems": 1, "maxItems": _ASK_MAX_QUESTIONS,
                      "description": "1-3 questions, asked together on one card.",
                      "items": {
            "type": "object", "properties": {
                "question": {"type": "string", "description": "One sentence."},
                "header": {"type": "string", "description": "1-2 words labelling the answer, e.g. 'Format'."},
                "options": {"type": "array", "maxItems": 4,
                            "description": "2-4 answers. Omit for an open question.", "items": {
                    "type": "object", "properties": {
                        "label": {"type": "string", "description": "The answer, as the user would say it."},
                        "description": {"type": "string", "description": "One line on what it implies."},
                    }, "required": ["label"]}},
                "multi_select": {"type": "boolean",
                                 "description": "Several of THIS question's options can hold at once."},
            }, "required": ["question"]}},
    }, "required": ["questions"]}
}

# Attached to the `Tool` rows below, so enabling a tool is the only switch.

SUGGEST_GUIDANCE = """## Suggested follow-up
After a substantive answer with an obvious next step, call `suggest` once, as the last action of the turn — it ends there, so say everything first. Steer toward a finished artifact the user keeps ("Turn this into a document", "Make this a web page") over open-ended exploration. Skip it when you asked a question, or when the turn already delivered the artifact."""

ASK_GUIDANCE = """## Asking the user
Call `ask` only when you cannot resolve a choice from the request, the workspace or a sensible default, AND the readings lead to materially different work — not to confirm the obvious or to ask permission for work already requested. Make routine calls yourself and say which you made; do everything that does not depend on the answers first.
Ask once per turn, as the last action: the turn ends there and the user's next message carries the answers. Put every question into that one call — each costs a full round-trip. Read their reply as an answer to what you asked, not as a fresh request."""


_BUILTINS = {
    "Bash":     [_BASH_TOOL],
    "Editor":   [_READ_TOOL, _EDIT_TOOL],
    "DataBase": [_DATABASE_TOOL],
    "Canvas":   [_CANVAS_TOOL],
    "Apps":     [_BUILD_APP_TOOL],
    "Suggest":  [_SUGGEST_TOOL],
    "Ask":      [_ASK_TOOL],
    "Agent":    [_AGENT_TOOL],
}


def _web_search_tools(vendor, mode):
    """`native` → the provider's server-side search (Anthropic only, for now);
    otherwise our portable Brave search + fetch. `brave` without a
    BRAVE_API_KEY falls back to native where the provider has one."""
    native_ok = vendor in (None, "anthropic")
    if mode == "native" or (native_ok and not os.environ.get("BRAVE_API_KEY")):
        return [_NATIVE_WEB_SEARCH] if native_ok else []
    return [_WEB_SEARCH_TOOL, _WEB_FETCH_TOOL]


def vendor_skips(allowed_tools, vendor, web_search="brave"):
    """Requested tools the active vendor can't run — native search off Anthropic."""
    if "WebSearch" in allowed_tools and web_search == "native" and vendor not in (None, "anthropic"):
        return ["WebSearch"]
    return []


def _normalize_tool(spec):
    """User-supplied custom tool → Anthropic shape. Accepts `inputSchema` too."""
    if spec.get("type"):  # already provider-native (web_search, etc.)
        return spec
    return {"type": "custom", "name": spec["name"],
            "description": spec.get("description", ""),
            "input_schema": spec.get("inputSchema", spec.get("input_schema", {}))}


def build_tools(allowed_tools, custom, vendor=None, web_search="brave"):
    """Provider-neutral list. The Anthropic provider attaches a `cache_control`
    breakpoint to the last tool at request time."""
    tools = []
    for name in allowed_tools:
        if name == "WebSearch":
            tools += _web_search_tools(vendor, web_search)
        elif name == "Browser":
            # Only offered when the shared browser service is wired — else the
            # tool is silently absent, exactly like an unconfigured office-render.
            from cycls._agent import browser as _browser
            if _browser.configured():
                tools.append(_BROWSER_TOOL)
        elif name == "Design":
            # like Browser: offered only when the service is configured (DESIGN_URL)
            from cycls._agent import design as _design
            if _design.configured():
                tools.append(_DESIGN_TOOL)
        elif name == "Video":
            # Offered short — the contract joins it on first use (tools/ondemand.py) — and only when
            # the cycls-video service is configured (VIDEO_URL). Who may use it (VIDEO_ORGS) is
            # decided per run, where the organisation is known (harness/main.py).
            from cycls._agent import video as _video
            if _video.configured():
                tools.append(video_tool(False))
        elif name == "Transcribe":
            # like Design: offered only when the service is configured (TRANSCRIBE_URL); its daily
            # allowance per organisation and person is the service's to keep
            from cycls._agent import transcribe as _transcribe
            if _transcribe.configured():
                tools.append(TRANSCRIBE_TOOL)
        elif name == "Sheets":
            # like Video: offered when the office service is configured (OFFICE_URL); who may use it
            # (SHEETS_ORGS) is decided per run, where the organisation is known (harness/main.py)
            from cycls._agent.office import client as _office
            if _office.configured():
                tools += [SHEETS_TOOL, PRINT_SHEET_TOOL]
        elif name == "Docs":
            # the same for Cycls Docs: offered with the office service; who may use it is DOCS_ORGS
            from cycls._agent.office import client as _office
            if _office.configured():
                tools.append(DOCS_TOOL)
        else:
            tools += _BUILTINS.get(name, [])
    tools += [_normalize_tool(t) for t in (custom or [])]
    return tools

# ---- Tool execution ----

async def _exec_bash(command, cwd, timeout=120, network=False, catalog=None):
    from cycls._app.sandbox import Sandbox
    path = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    lang = os.environ.get("LANG", "C.UTF-8")
    # The trash is masked inside /workspace (the model never sees it) and bound
    # beside it, where the rm shim writes; the shims dir goes first on PATH so
    # `rm`/`rmdir` move to the trash instead of unlinking.
    trash_dir = os.path.join(cwd, trash.DIR)
    os.makedirs(trash_dir, exist_ok=True)
    shims = str(pathlib.Path(__file__).parent / "shims")
    env = {"PATH": f"{SHIMS_MOUNT}:{path}", "LANG": lang, "CYCLS_WORKSPACE": "/workspace", "CYCLS_TRASH": TRASH_MOUNT,
           "CYCLS_PIP_LIMIT_MB": os.environ.get("CYCLS_PIP_LIMIT_MB", "50"), **_UNATTENDED}
    sb = Sandbox().bind(cwd, "/workspace")
    for name in MANAGED:   # chats, memory, app data, secrets, settings…: each reached only by its own tool
        sb = sb.tmpfs(f"/workspace/{name}")
    sb = (sb
          .bind(trash_dir, TRASH_MOUNT)
          .ro_bind(shims, SHIMS_MOUNT)
          .tmpfs("/app")
          .chdir("/workspace")
          .setenv(**env)
          .network(network).timeout(timeout))
    if (binds := skills.mounts(catalog)) and os.path.isdir(skills.MOUNT):   # a missing mount point fails every command
        sb = sb.tmpfs(skills.MOUNT)   # each skill's files, read-only, wherever it is kept
        for src, dst in binds:
            sb = sb.ro_bind(src, dst)
    # bwrap's own environ stays PATH/LANG; the trash vars reach only the inner shell (--setenv).
    started = time.monotonic()
    result = await sb.run(["bash", "-c", command], env={"PATH": env["PATH"], "LANG": lang}, merge=True, cap=MAX_OUTPUT)
    out = result.output
    for note in re.findall(r"^\[cycls-pip\] (.+)$", out, re.M)[:5]:   # the pip stand-in's word: logged, not shown
        try:   # anything can print this line, so it sets three fields and no others
            d = json.loads(note)
            log("pip", packages=[str(p)[:80] for p in d["packages"][:20]], mb=float(d["mb"]), installed=bool(d["installed"]))
        except (ValueError, KeyError, TypeError): pass
    out = re.sub(r"^\[cycls-pip\] .*\n?", "", out, flags=re.M)
    if len(out) > MAX_OUTPUT:
        h = MAX_OUTPUT // 2
        out = out[:h] + "\n... (truncated) ...\n" + out[-h:]
    out = out.strip() or "(no output)"
    if result.timed_out:
        return (f"Error: timed out after {timeout:g}s; the command and everything it started were stopped. "
                f"Split the work or make it faster. What it printed:\n{out}")
    return f"{out}\n[exit {result.code} · {time.monotonic() - started:.1f}s]"

def _brave_text(s):
    """Brave's words as they read: the ones a search matched (it marks them <strong>) in bold, any other tag dropped,
    entities as their characters. The model reads them so, and the chat's source cards draw the bold."""
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</?strong>", "**", s or "")))


async def _exec_web_search(inp):
    """Brave web search — one call, native-parity. Each result carries its
    clean passages (description + extra_snippets), so no second fetch is needed
    for most queries. Key from `BRAVE_API_KEY`; `BRAVE_COUNTRY` and
    `BRAVE_SEARCH_LANG` set deployment-wide defaults the model can override
    per query."""
    key = os.environ.get("BRAVE_API_KEY")
    if not key: return "Error: web search is unavailable (BRAVE_API_KEY not set)."
    query = (inp.get("query") or "").strip()
    if not query: return "Error: query is required."
    count = min(max(int(inp.get("count") or 5), 1), 20)
    params = {"q": query, "count": count}
    for k in ("country", "search_lang"):
        if v := str(inp.get(k) or os.environ.get(f"BRAVE_{k.upper()}") or "").strip().lower():
            params[k] = v
    import httpx
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get("https://api.search.brave.com/res/v1/web/search",
                                  params=params,
                                  headers={"X-Subscription-Token": key, "Accept": "application/json"})
        r.raise_for_status()
        results = ((r.json().get("web") or {}).get("results") or [])[:count]
    except Exception as e:
        return f"Error: web search failed ({e})."
    if not results: return f"No results for {query!r}."
    rows = []
    for x in results:
        url = (x.get("url") or "").strip()
        if not url: continue
        rows.append({
            "title": _brave_text(x.get("title")).strip()[:200],
            "url": url,
            "snippet": _brave_text(" ".join([x.get("description", ""), *x.get("extra_snippets", [])])).strip()[:400],
        })
    if not rows: return f"No results for {query!r}."
    # Two channels: the model reads JSON, the client gets the same rows as a
    # `sources` part. The tool_result IS the JSON, so `to_ui_messages` can
    # rebuild the citations on refetch from the same source of truth the live
    # stream used — one format, both paths, no prose to re-parse.
    return {
        "_model": json.dumps({"query": query, "results": rows}, ensure_ascii=False),
        "_ui": {"type": "sources", "sources": rows},
    }


class _TextExtractor(HTMLParser):
    """Minimal HTML → text: drop scripts/styles/nav, keep visible text. Zero deps."""
    _SKIP = {"script", "style", "noscript", "template", "svg", "head"}
    def __init__(self):
        super().__init__()
        self.parts, self._skip = [], 0
    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP: self._skip += 1
    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip: self._skip -= 1
    def handle_data(self, data):
        if not self._skip and (t := data.strip()): self.parts.append(t)


def _html_to_text(html):
    p = _TextExtractor()
    try: p.feed(html)
    except Exception: pass
    return "\n".join(p.parts)


_FETCH_MAX_BYTES = 2_000_000
_FETCH_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; CyclsAgent/1.0)"}


def _is_public_host(host):
    """web_fetch runs in the server process, not the bash sandbox — refuse
    hosts that resolve to loopback/private/link-local addresses (SSRF)."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        return all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)
    except (OSError, ValueError):
        return False


async def _exec_web_fetch(inp):
    """Fetch a URL and return readable text — the model's on-demand 'read the
    full page' step after web_search."""
    url = (inp.get("url") or "").strip()
    if not url.startswith(("http://", "https://")): return "Error: a full http(s) URL is required."
    limit = min(max(int(inp.get("max_chars") or 20_000), 500), 100_000)
    import httpx
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            for _ in range(5):  # redirect hops, each host re-checked
                if not await asyncio.to_thread(_is_public_host, httpx.URL(url).host):
                    return "Error: URL resolves to a private or unreachable address."
                async with client.stream("GET", url, headers=_FETCH_HEADERS) as r:
                    if r.is_redirect:
                        url = str(httpx.URL(url).join(r.headers.get("location", "")))
                        continue
                    r.raise_for_status()
                    total, chunks = 0, []
                    async for chunk in r.aiter_bytes():
                        chunks.append(chunk)
                        total += len(chunk)
                        if total >= _FETCH_MAX_BYTES: break
                    body = b"".join(chunks).decode(r.encoding or "utf-8", "replace")
                    ctype = r.headers.get("content-type", "")
                    break
            else:
                return "Error: too many redirects."
    except Exception as e:
        return f"Error: fetch failed ({e})."
    text = (_html_to_text(body) if "html" in ctype else body).strip()
    return (text[:limit] + "\n... (truncated)") if len(text) > limit else (text or "(no readable text)")


async def _parse(data, name, chat_id, timeout=_PARSE_TIMEOUT):
    """The parser's reading of a document — its result, with `content` — or None when there is none to be had."""
    import cycls
    try:
        parse = cycls.remote(PARSER, timeout=timeout)
        doc = await asyncio.to_thread(lambda: parse(data, name, mode="markdown"))
        doc["content"] = doc["content"].strip()
    except Exception as e:
        log("parser", chat_id=chat_id, error=f"{type(e).__name__}: {e}"[:300])
        return None
    return None if doc.get("error") else doc


async def _parsed(path, workspace, chat_id):
    """A document as the parser reads it: Markdown, its warnings first, a long one kept whole in .tmp/; a scan
    is read by pages. None when the parser is unavailable or finds nothing, and `read` goes on as before."""
    if not (doc := await _parse(path.read_bytes(), path.name, chat_id)): return None
    pdf_ = path.suffix.lower() == ".pdf"
    if not doc["content"]:
        return (f"[{doc['page_count']} pages and no text layer: a scan. Read it by pages, e.g. pages='1-20', "
                "20 at most a read; each page is read off its picture.]" if pdf_ and doc["page_count"] else None)
    return _shown("".join(f"[{w}]\n" for w in doc["warnings"]) + (
        f"[{doc['page_count']} pages. Read any by number with pages='3-5' (a scanned page too: it comes back as text); "
        "add picture: true to see them.]\n\n" if pdf_ else "") + doc["content"], path.stem, workspace, chat_id)


def _shown(text, stem, workspace, chat_id):
    """*text* whole, or past the spill size its beginning, with the whole kept in .tmp/ to continue from."""
    if len(text) <= spill.SPILL_AT: return text
    shown = text[:max(text.rfind("\n", 0, spill.SPILL_AT), 0) or spill.SPILL_AT]
    lines = shown.count("\n") + 1
    if not (kept := spill.save(text, workspace, chat_id, f"{stem}-{uuid.uuid4().hex[:6]}.md")):
        return f"{shown}\n\n[Showing {len(shown):,} of {len(text):,} characters.]"
    return (f"{shown}\n\n[Showing {len(shown):,} of {len(text):,} characters, the first {lines:,} lines. The full text is "
            f"in {kept.relative_to(workspace)}: continue with read at offset={lines + 1}, or search it with rg.]")


async def _pages(path, first, last, workspace, chat_id, look):
    """PDF pages by number, as text: each as the parser reads it, or, when it is a scan or its text layer is
    garbled, as the model reads it off the page's picture."""
    if err := pdf.check(first, last): return err
    if (count := await pdf.page_count(path)) and first > count: return f"Error: the PDF has {count} pages"
    split = await pdf.split(path, first, min(last, count or last))
    if isinstance(split, str): return split
    async def text(n, data):
        doc = await _parse(data, f"{path.stem}-{n}.pdf", chat_id, _PAGE_TIMEOUT) if PARSER else None
        if doc and (t := doc["content"]) and t.count("\ufffd") * 100 < len(t):   # under 1% unreadable
            notes = "".join(f"[{_PAGE_ONE.sub(f'page {n}', w)}]\n" for w in doc["warnings"])   # it saw page 1 of 1
            return f"[page {n}]\n{notes}" + t.replace("[Image: page 1,", f"[Image: page {n},")
    numbers = range(first, first + len(split))
    texts = await asyncio.gather(*map(text, numbers, split))
    tmp, prefix = pathlib.Path(workspace) / spill.DIR / str(chat_id), _kept(path)
    room = [pdf.SCANS_PER_DOCUMENT - (sum(f.name.startswith(prefix) for f in tmp.iterdir()) if tmp.is_dir() else 0)]
    # the rest read off their pictures, started in page order: past the document's limit, the last are the ones left
    seen = iter(await asyncio.gather(*(_seen(path, n, workspace, chat_id, look, room)
                                       for n, t in zip(numbers, texts) if not t)))
    return _shown("\n\n".join(t or next(seen) for t in texts), path.stem, workspace, chat_id)


def _kept(path):
    """How a chat's .tmp/ names this document's pages read off their pictures, before each page's "{n}.md"."""
    st = path.stat()
    return f"{path.stem}-{st.st_size:x}{int(st.st_mtime):x}-p"


async def _seen(path, n, workspace, chat_id, look, room):
    """Page n as the model reads it off its picture, kept in .tmp/ so a chat reads each page once; `room` holds
    how many more of the document's pages may be read so."""
    name = f"{_kept(path)}{n}.md"
    if chat_id and (kept := pathlib.Path(workspace) / spill.DIR / chat_id / name).is_file():
        return f"[page {n}, read off its picture]\n{kept.read_text()}"
    if not look: return f"[page {n}: a picture, and this model can't read pictures]"
    if room[0] <= 0:
        return (f"[page {n}: not read. At most {pdf.SCANS_PER_DOCUMENT} pages of a document are read off their "
                "pictures; tell the person]")
    room[0] -= 1
    strips = await pdf.strips(path, n)
    if isinstance(strips, str): return f"[page {n}: {strips}]"
    read = await asyncio.gather(*(look(s) for s in strips), return_exceptions=True)
    if failed := next((r for r in read if isinstance(r, Exception)), None):
        log("warn", chat_id=chat_id, message=f"page {n} not read off its picture: {type(failed).__name__}: {failed}"[:300])
        return f"[page {n}: it couldn't be read off its picture this time; read it again]"
    text = "\n".join(r for r in read if r) or "(Nothing is written on it.)"
    spill.save(text, workspace, chat_id, name)
    return f"[page {n}, read off its picture]\n{text}"


async def _read_noted(inp, ws, ctx):
    """A file read in a team workspace starts with who last edited it (activity.note)."""
    out = await _exec_read(inp, ws.root, getattr(ctx, "skills", None), getattr(ctx, "chat_id", None),
                           getattr(ctx, "look", None))
    if isinstance(out, str) and not out.startswith("Error") and getattr(ws, "subject", None):
        from .. import activity
        try: rel = _resolve_path(str(inp.get("path") or ""), ws.root).relative_to(pathlib.Path(ws.root).resolve()).as_posix()
        except ValueError: return out
        return await activity.note(ws, rel) + out
    return out


async def _exec_read(inp, workspace, catalog=None, chat_id=None, look=None):
    try: path = skills.resolve_path(inp["path"], catalog) or _resolve_path(inp["path"], workspace)
    except ValueError as e: return f"Error: {e}"
    if not path.exists(): return f"Error: {inp['path']} does not exist"
    if path.is_dir(): return f"Error: {inp['path']} is a directory"
    ext, size = path.suffix.lower().lstrip("."), path.stat().st_size

    if PARSER and ext in _PARSED_EXTS and not inp.get("pages") and size <= _PARSE_MAX:
        if text := await _parsed(path, workspace, chat_id): return text

    if ext == "pdf" and (inp.get("pages") or size > pdf.EXTRACT_SIZE_THRESHOLD):   # pages by number, at any size
        if not (pages_spec := inp.get("pages")):
            count = await pdf.page_count(path)
            hint = f"{count} pages" if count else "unknown page count"
            return (f"Error: PDF is {size//1024//1024}MB ({hint}). Provide pages='1-5'. "
                    f"Max {pdf.MAX_PAGES_PER_READ} pages per read.")
        parsed = pdf.parse_pages(pages_spec)
        if not parsed: return f"Error: invalid pages '{pages_spec}'. Use '1-5' or '3'."
        if inp.get("picture"): return await pdf.extract(path, *parsed)
        return await _pages(path, *parsed, workspace, chat_id, look)

    from ..design import photos                         # a phone's HEIC, or any picture past 512 KB, is seen at the model's size
    if (ext in photos.OTHER_EXTS or (ext in _IMAGE_EXTS and size > 512 * 1024)) and size <= photos.MAX_FILE and photos.available():
        try:
            jpg, mt = await asyncio.to_thread(photos.preview, path.read_bytes(), inp["path"])
        except ValueError as e:
            return f"Error: {e}"
        return [{"type": "image", "source": {"type": "base64", "media_type": mt, "data": base64.b64encode(jpg).decode()}}]

    if size > 3 * 1024 * 1024:
        return f"Error: file too large (>3 MB). Use bash (head/grep/jq) on `{inp['path']}`."

    if ext in _IMAGE_EXTS or ext in _DOC_EXTS:
        kind = "image" if ext in _IMAGE_EXTS else "document"
        mt = ("image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}") if ext in _IMAGE_EXTS else f"application/{ext}"
        return [{"type": kind, "source": {"type": "base64", "media_type": mt,
                                          "data": base64.b64encode(path.read_bytes()).decode()}}]

    try: lines = path.read_text().splitlines()
    except UnicodeDecodeError: return f"Error: {inp['path']} is a binary file"
    start = max(1, inp.get("offset", 1))
    sliced = lines[start-1 : start-1 + inp["limit"]] if inp.get("limit") else lines[start-1:]
    text = "\n".join(f"{i:6}\t{l[:2000]}" for i, l in enumerate(sliced, start))
    if len(text) <= READ_MAX: return text
    text = text[:text.rfind("\n", 0, READ_MAX)]
    nxt = start + text.count("\n") + 1
    return f"{text}\n\n[Stopped at line {nxt - 1} of {len(lines)}. Continue with offset={nxt}.]"

async def _exec_canvas(inp, workspace, ctx=None):
    """Resolve + validate the path, then return a UI event the loop forwards to
    the client to open the canvas. The model gets a short ack (see the loop)."""
    raw = inp.get("path", "")
    try: path = _resolve_path(raw, workspace)
    except ValueError as e: return f"Error: {e}"
    if not path.exists(): return f"Error: {raw} does not exist"
    if path.is_dir(): return f"Error: {raw} is a directory"
    rel = raw.removeprefix("/workspace/").lstrip("/")
    if path.relative_to(pathlib.Path(workspace).resolve()).parts[:1] == (spill.DIR,):
        return (f"Error: {spill.DIR}/ is your scratch, which the person never sees. To look at a file there "
                "yourself, `read` it; open only the finished work.")
    if ctx is not None:
        if ctx.shown and rel not in ctx.shown:
            return (f"Error: this reply already opened {next(iter(ctx.shown))}. Link any other file in your reply, "
                    "and put pictures in it as images.")
        ctx.shown.add(rel)
    return {"type": "ui", "action": "open_canvas", "path": rel,
            **_app_identity(path, path.name)}


async def _exec_suggest(inp):
    """No workspace effect — the suggestion drives the client (a one-tap chip
    above the composer). `ack` is what the model reads back (the loop strips
    it before forwarding the event)."""
    text = str(inp.get("text", "")).strip()
    if not text:
        return "Error: suggestion text is empty"
    return {"type": "ui", "action": "suggest", "text": text[:200],
            "ack": "Suggestion offered to the user."}


def _ask_options(raw):
    """Bare strings, blank labels and non-dicts all land on [{label, description?}]."""
    options = []
    for o in (raw or [])[:4]:
        if isinstance(o, str): o = {"label": o}
        if not isinstance(o, dict): continue
        label = str(o.get("label", "")).strip()
        if not label: continue
        opt = {"label": label[:80]}
        if desc := str(o.get("description", "")).strip():
            opt["description"] = desc[:160]
        options.append(opt)
    return options


async def _exec_ask(inp):
    """No workspace effect — the questions drive the client (one card above the
    composer). The turn ends here and the user's next message carries every
    answer. The singular `{question, options, ...}` shape is accepted too:
    models improvise, and pre-plural history still has to replay."""
    raw = inp.get("questions")
    if not isinstance(raw, list):
        raw = [inp] if str(inp.get("question", "")).strip() else []
    questions = []
    for q in raw[:_ASK_MAX_QUESTIONS]:
        if isinstance(q, str): q = {"question": q}
        if not isinstance(q, dict): continue
        text = str(q.get("question", "")).strip()
        if not text: continue
        options = _ask_options(q.get("options"))
        entry = {"question": text[:400], "options": options,
                 "multi_select": bool(q.get("multi_select")) and len(options) > 1}
        if header := str(q.get("header", "")).strip():
            entry["header"] = header[:24]
        questions.append(entry)
    if not questions:
        return "Error: no question given"
    n, dropped = len(questions), max(0, len(raw) - _ASK_MAX_QUESTIONS)
    ack = (f"Asked the user {n} question{'s' if n > 1 else ''}. "
           "End your turn now — their next message is the answer.")
    if dropped:
        ack = (f"Only the first {_ASK_MAX_QUESTIONS} questions were asked ({dropped} "
               f"dropped — the card takes at most {_ASK_MAX_QUESTIONS}). ") + ack
    return {"type": "ui", "action": "ask", "questions": questions,
            # The first question flattened onto the old singular keys: the mobile
            # client ships on its own cadence and reads that shape.
            "question": questions[0]["question"],
            "options": questions[0]["options"],
            "multi_select": questions[0]["multi_select"],
            "ack": ack}


def _app_identity(path, fallback):
    """An app opens under its manifest name and icon, not `index.html`."""
    if path.name != "index.html" or path.parent.parent.name != "apps":
        return {"name": fallback}
    try:
        manifest = json.loads((path.parent / "app.json").read_text(encoding="utf-8"))
    except Exception:
        manifest = {}
    if not isinstance(manifest, dict):
        manifest = {}
    name = manifest.get("name")
    icon = manifest.get("icon")
    out = {"name": (name if isinstance(name, str) and name.strip() else
                    path.parent.name.replace("-", " ").replace("_", " ").title())[:60]}
    if isinstance(icon, str) and icon.strip() and not icon.startswith("data:"):   # a picture is no label
        out["icon"] = icon.strip()[:8]
    return out


# The build runs as a deployed Cycls function; override to point at your own.
APP_BUILDER = os.environ.get("CYCLS_APP_BUILDER", "app-build")
_APP_SRC_MAX_FILES = 400
_APP_SRC_MAX_BYTES = 12_000_000
_APP_SRC_MAX_FILE = 2_000_000    # the builder's cap, mirrored so it fails here naming the file
_APP_BUILD_TIMEOUT = 420         # seconds — the build function itself is killed at 300+120
_APP_SLUG_OK = set("abcdefghijklmnopqrstuvwxyz0123456789-_")


def _collect_source(src_dir):
    """Text files under `src_dir`, keyed by relative path. Binaries and dot/
    node_modules folders are skipped — the bundler takes source, not assets."""
    files, total = {}, 0
    for p in sorted(src_dir.rglob("*")):
        if not p.is_file():
            continue
        parts = p.relative_to(src_dir).parts
        if any(part.startswith(".") or part == "node_modules" for part in parts):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        size = len(text.encode())
        if size > _APP_SRC_MAX_FILE:
            raise ValueError(f"{'/'.join(parts)} is {size // 1000} KB; the limit is "
                             f"{_APP_SRC_MAX_FILE // 1_000_000} MB per file — split it")
        total += size
        if len(files) >= _APP_SRC_MAX_FILES or total > _APP_SRC_MAX_BYTES:
            raise ValueError("source folder is too large to build")
        files["/".join(parts)] = text
    return files


# Fonts and images an app's source refers to. The builder takes text only, and `_collect_source` skips
# binaries, so a font in src/ never reached the bundle: the CSS kept url(./Inter.woff2), the sandbox could not
# load it, and every app fell back to the system font, its Arabic too. They are written into the text that
# refers to them as data: URLs, which the CSP allows (font-src data:, img-src data:).
_ASSET_TYPES = {".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf",
                ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp", ".avif": "image/avif", ".ico": "image/x-icon",
                ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4",
                ".mp4": "video/mp4", ".webm": "video/webm"}
_ASSET_MAX = 3_000_000   # one such file, before base64
_SCRIPT_EXTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
_CSS_URL = re.compile(r"""url\(\s*(['"]?)([^'")\s]+)\1\s*\)""")
_JS_IMPORT = re.compile(r"""import\s+([A-Za-z_$][\w$]*)\s+from\s+(['"])([^'"\n]+)\2\s*;?""")
_JS_NEW_URL = re.compile(r"""new\s+URL\(\s*(['"])([^'"\n]+)\1\s*,\s*import\.meta\.url\s*\)""")
_HTML_ATTR = re.compile(r"""(\s(?:src|href|poster)\s*=\s*)(['"])([^'"\n]+)\2""")
_LEFT_REF = re.compile(r"""url\(\s*['"]?((?:\.{1,2}/|/)?[\w./-]+\.(?:woff2?|ttf|otf|png|jpe?g|gif|webp|avif|ico))['"]?\s*\)""",
                       re.IGNORECASE)


def _inline_binaries(src_dir, files):
    """`files` ({path: text} from `_collect_source`) with each font, image or sound in `src_dir` that a text file
    refers to written in as a data: URL: CSS url(), `import x from "./a.png"`, `new URL("./a.png", import.meta.url)`
    and src/href in HTML. Raises ValueError naming what is too big."""
    src_dir = pathlib.Path(src_dir)
    cache = {}

    def data_url(ref, base):
        if ref.startswith(("data:", "http:", "https:", "//", "#", "blob:")):
            return None
        clean = ref.split("?", 1)[0].split("#", 1)[0]
        rel = posixpath.normpath(clean.lstrip("/") if clean.startswith("/")
                                 else posixpath.join(posixpath.dirname(base), clean))
        mime = _ASSET_TYPES.get(posixpath.splitext(rel)[1].lower())
        if not mime or rel.startswith("../") or rel in files:
            return None
        if rel not in cache:
            p = src_dir / rel
            if not p.is_file():
                return None
            data = p.read_bytes()
            if len(data) > _ASSET_MAX:
                raise ValueError(f"{rel} is {len(data) // 1000} KB; an app can carry a file of at most "
                                 f"{_ASSET_MAX // 1_000_000} MB")
            cache[rel] = f"data:{mime};base64,{base64.b64encode(data).decode()}"
        return cache[rel]

    def swap(group, render):
        def fn(m):
            url = data_url(m.group(group), path)
            return render(m, url) if url else m.group(0)
        return fn

    out = {}
    for path, text in files.items():
        ext = posixpath.splitext(path)[1].lower()
        if ext in (".css", ".scss", ".sass", ".less", ".html") or ext in _SCRIPT_EXTS:
            text = _CSS_URL.sub(swap(2, lambda m, u: f'url("{u}")'), text)
        if ext in _SCRIPT_EXTS:
            text = _JS_IMPORT.sub(swap(3, lambda m, u: f"const {m.group(1)} = {json.dumps(u)};"), text)
            text = _JS_NEW_URL.sub(swap(2, lambda m, u: f"new URL({json.dumps(u)})"), text)
        if ext == ".html":
            text = _HTML_ATTR.sub(swap(3, lambda m, u: f"{m.group(1)}{m.group(2)}{u}{m.group(2)}"), text)
        size = len(text.encode())
        if cache and size > _APP_SRC_MAX_FILE:
            raise ValueError(f"{path} is {size // 1000} KB with its fonts and images written in; the limit is "
                             f"{_APP_SRC_MAX_FILE // 1_000_000} MB per file — keep fewer font weights (woff2), "
                             "or smaller images")
        out[path] = text
    if sum(len(t.encode()) for t in out.values()) > _APP_SRC_MAX_BYTES:
        raise ValueError("source folder is too large to build with its fonts and images written in")
    return out


def _unresolved_assets(html):
    """Font or image files the built page still names by path: in the sandbox they never load."""
    return sorted({m.group(1) for m in _LEFT_REF.finditer(html)})


_APPS_TTL = 30.0
_apps_cache = {}   # root -> (deadline, text)


def app_catalog(root):
    """One line per app, so the model knows they exist without a scan per turn."""
    hit = _apps_cache.get(root)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    lines = []
    try:
        for d in sorted((pathlib.Path(root) / "apps").iterdir()):
            if not d.is_dir() or d.name.startswith("."):
                continue
            try: m = json.loads((d / "app.json").read_text(encoding="utf-8"))
            except Exception: m = {}
            m = m if isinstance(m, dict) else {}
            desc = str(m.get("description") or "").strip()[:100]
            lines.append(f"- {d.name}: {m.get('name') or d.name}" + (f" — {desc}" if desc else ""))
    except OSError:
        pass
    text = ("## Apps in this workspace\n"
            "Read apps/<slug>/README.md before changing one. What an app keeps with `cycls.get`/`set` "
            "is reached only with `database` at `apps/<slug>/<key>` (scan `apps/<slug>/`); "
            "its files are in apps/<slug>/data/. An app open beside the chat picks up what you change there "
            "by itself. A message sent while one is open says so on an \"[Open beside the chat: …]\" line.\n"
            + "\n".join(lines)) if lines else ""
    _apps_cache[root] = (time.monotonic() + _APPS_TTL, text)
    return text


async def _exec_build_app(inp, ws):
    import cycls

    workspace = ws.root

    slug = str(inp.get("slug", "")).strip().lower()
    if not slug or set(slug) - _APP_SLUG_OK:
        return "Error: slug must be lowercase letters, digits, - or _"

    try:
        src_dir = _resolve_path(inp.get("source", ""), workspace)
    except ValueError as e:
        return f"Error: {e}"
    if not src_dir.is_dir():
        return f"Error: {inp.get('source')} is not a folder"

    try:
        files = _inline_binaries(src_dir, _collect_source(src_dir))
    except ValueError as e:
        return f"Error: {e}"
    if "index.html" not in files:
        return f"Error: {inp.get('source')} has no index.html"

    try:
        build = cycls.remote(APP_BUILDER, timeout=_APP_BUILD_TIMEOUT)
        result = await asyncio.to_thread(build, files=files)
    except Exception as e:
        return f"Error: the build service is unavailable ({type(e).__name__}: {e})"

    if not isinstance(result, dict):
        return f"Build failed: the build service returned {type(result).__name__}, not a result."
    if not result.get("ok"):
        have = result.get("packages") or []
        return (f"Build failed: {result.get('error')}\n\n{result.get('log', '')}"[:MAX_OUTPUT]
                + (f"\n\nAvailable packages: {', '.join(have)}." if have else "")
                + "\n\nFix the source and call build_app again.")
    if not isinstance(result.get("html"), str):
        return "Build failed: the build service reported success but returned no html."

    app_dir = pathlib.Path(workspace) / "apps" / slug
    fresh = not app_dir.exists()
    app_dir.mkdir(parents=True, exist_ok=True)
    if fresh:   # a reused slug must not inherit the rows of the app that had it
        await apps_db(ws).delete(app_shelf(slug))
    entry = app_dir / "index.html"
    if entry.exists():   # a bad rebuild stays recoverable, as `edit` keeps an overwrite
        trash.trash_path(workspace, f"apps/{slug}/index.html", by="agent", reason="rebuild")
    entry.write_text(result["html"], encoding="utf-8")

    manifest_path = app_dir / "app.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            manifest = {}
    except Exception:
        manifest = {}
    if inp.get("name"):
        manifest["name"] = str(inp["name"])[:60]
    if inp.get("icon"):
        manifest["icon"] = str(inp["icon"])[:512]
    if inp.get("description"):
        manifest["description"] = str(inp["description"])[:200]
    manifest.setdefault("name", slug.replace("-", " ").replace("_", " ").title())
    manifest["built"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         "source": str(inp.get("source") or ""),
                         "builder": str(result.get("version") or "unknown")}
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    kb = (result.get("bytes") or len(result["html"].encode())) / 1024
    out = (f"Installed apps/{slug}/index.html ({kb:.0f} KB). It is in the Apps tab; open it for the person with "
           f"`canvas apps/{slug}/index.html`. This result is the check that it built: don't open it in the browser "
           f"or screenshot it.\n"
           f"Now write apps/{slug}/README.md describing each `cycls.get`/`set` key (reached with "
           f"`database` at apps/{slug}/<key>) and each file under apps/{slug}/data/, and their shape. "
           f"A later session updates that data without you — and without it, the only way to learn "
           f"the schema is to read the bundle.")
    if result.get("stray"):
        out += ("\nWARNING: these assets could not be inlined and will be blocked "
                f"when the app runs: {', '.join(result['stray'])}")
    if missing := _unresolved_assets(result["html"]):
        out += ("\nWARNING: the app names these files but they are not in it, so they never load (a font falls "
                f"back to the system one): {', '.join(missing)}. Put each file in the source folder, next to "
                "what refers to it, and build again.")
    return out


_EDIT_LOCKS = {}


async def _edit_in_turn(inp, root):
    # Edits to one file sent in the same step run one after another: in parallel, each read the file before the
    # others wrote it, and changes were lost while each answered "Replaced".
    try: key = (id(asyncio.get_running_loop()), str(_resolve_path(inp.get("path", ""), root)))
    except ValueError: return await asyncio.to_thread(_exec_edit, inp, root)
    async with _EDIT_LOCKS.setdefault(key, asyncio.Lock()):
        return await asyncio.to_thread(_exec_edit, inp, root)


def _exec_edit(inp, workspace):
    # Echo the model's own relative path back — resolved paths leak the
    # tenant dir and the model reuses them verbatim (e.g. in canvas calls).
    rel = inp.get("path", "")
    try: path = _resolve_path(inp["path"], workspace)
    except ValueError as e: return f"Error: {e}"
    cmd = inp["command"]
    if cmd != "create" and not path.exists(): return f"Error: {rel} does not exist"
    if path.exists() and path.is_dir(): return f"Error: {rel} is a directory"
    if cmd == "str_replace":
        text, old = path.read_text(), inp["old_str"]
        n = text.count(old)
        if n == 0: return f"Error: old_str not found in {rel}"
        if n > 1: return f"Error: old_str found {n} times, must be unique"
        path.write_text(text.replace(old, inp.get("new_str", ""), 1))
        return f"Replaced in {rel}"
    if cmd == "create":
        if path.exists():   # an overwrite deletes the old content — keep it recoverable
            trash.trash_path(workspace, str(path.relative_to(pathlib.Path(workspace).resolve())),
                             by="agent", reason="overwrite")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(inp["file_text"])
        return f"Created {rel}"
    if cmd == "insert":
        lines = path.read_text().splitlines(keepends=True)
        new = inp["new_str"].splitlines(keepends=True)
        if not new[-1:] or not new[-1].endswith("\n"): new.append("\n")
        pos = inp["insert_line"]
        if 0 < pos <= len(lines) and not lines[pos - 1].endswith("\n"):
            lines[pos - 1] += "\n"   # a last line without its newline would run into what follows
        lines[pos:pos] = new
        path.write_text("".join(lines))
        return f"Inserted at line {pos} in {rel}"
    return f"Error: unknown command {cmd}"

# ---- Registry & dispatch ----
#
# One `Tool` per harness tool. `run(inp, workspace, *, timeout, network)`
# returns the awaitable result, or is None for tools that execute elsewhere
# (web_search runs server-side; it's here only for the UI label). `step(inp)`
# renders the {tool_name, step} line, shared by the live dispatch path and the
# refetch path (to_ui_messages) so they agree.
#
# The flags are facts the loop acts on, so a tool's contract stops being a
# sentence the model is asked to honor. NamedTuple keeps `entry[0]` working.


class Tool(NamedTuple):
    """`once`: one call per batch. `terminal`: a successful call ends the turn.
    `prompt`: guidance appended while the tool is enabled. `interrupted`: what the
    model is told when the call is cancelled mid-flight."""
    run: object
    step: object
    once: bool = False
    terminal: bool = False
    prompt: str = ""
    interrupted: str = ""


def _run_bash(inp, workspace, *, timeout, network, ctx=None, **_):
    if isinstance(t := inp.get("timeout"), (int, float)) and t > 0:   # milliseconds, at most BASH_MAX (or a longer default)
        timeout = min(t / 1000, max(BASH_MAX, timeout))
    run = _exec_bash(inp.get("command", ""), workspace.root, timeout=timeout, network=network,
                     catalog=getattr(ctx, "skills", None))
    if not getattr(ctx, "office", None):
        return run
    # A Word / Excel file this command makes is the turn's own: later commands may open it (a skill's check).
    from ..office import guard
    before = guard.missing(str(inp.get("command") or ""), workspace.root)
    if not before:
        return run

    async def tracked():
        try:
            return await run
        finally:
            ctx.built.update(guard.made(before))
    return tracked()


def _ask_step(inp):
    """First question plus a count of the rest; the singular branch is replayed history."""
    qs = inp.get("questions")
    if isinstance(qs, list) and qs:
        first = qs[0]
        text = first.get("question", "") if isinstance(first, dict) else str(first)
        extra = len(qs) - 1
        return {"tool_name": "Ask", "step": f"{text} (+{extra})" if extra > 0 else text}
    return {"tool_name": "Ask", "step": inp.get("question", "")}


def _browser_snapshot_text(snap):
    """A page snapshot → the compact text the model reads: title/url, the
    visible text, then the numbered interactive elements it acts on by ref."""
    lines = [f"{snap['title']} — {snap['url']}"]
    if snap.get("text"):
        lines += ["", snap["text"] + (" …(truncated)" if snap.get("text_truncated") else "")]
    lines += ["", "Interactive elements (act by ref):"]
    for e in snap.get("refs", []):
        typ = f"({e['type']})" if e.get("type") else ""
        label = f' "{e["label"]}"' if e.get("label") else ""
        lines.append(f"[{e['ref']}] {e['tag']}{typ}{label}")
    if not snap.get("refs"):
        lines.append("(none)")
    elif snap.get("refs_truncated"):
        lines.append("… (more elements not shown — narrow the page or scroll)")
    return "\n".join(lines)


async def _browser_read(s):
    return _browser_snapshot_text(await s.snapshot())


# A workspace page in the remote browser: written into a blank tab (no site's origin, so none of its cookies),
# returning once the page has loaded, web fonts and scripts included, or after 15 s.
_WRITE_PAGE = ("() => new Promise((done) => { document.open(); document.write(%s); document.close(); "
               "if (document.readyState === 'complete') return done(); addEventListener('load', () => done()); "
               "setTimeout(done, 15000); })")
_PAGE_EXTS = {".html", ".htm", ".svg"}
_BROWSER_ON: dict = {}   # (subject, chat) → its last `open` was a page the agent made
_SIZED: set = set()      # sessions drawn at a size other than a laptop's


def _workspace_page(url, workspace):
    """The workspace file an `open` names (a path, /workspace/…, file://…), None for a web address, or an
    Error: the browser runs on another machine, so it can reach neither a file path nor this sandbox."""
    if url.startswith(("http://", "https://")):
        host = (url.split("//", 1)[1].split("/", 1)[0].rsplit("@", 1)[-1].split(":", 1)[0]).strip("[]")
        if host not in ("localhost", "127.0.0.1", "0.0.0.0", "::1"): return None
        return ("Error: the browser runs on another machine and cannot reach this sandbox. A page you made "
                "opens by its workspace path, e.g. deck.html.")
    raw = url.removeprefix("file://")
    try: path = _resolve_path(raw, workspace.root)
    except ValueError as e: return f"Error: {e}"
    if not path.is_file():
        named = url.startswith(("file:", "/")) or path.suffix.lower() in _PAGE_EXTS
        return f"Error: {raw} is not a file in the workspace" if named else None
    if path.suffix.lower() not in _PAGE_EXTS:
        return f"Error: only an .html or .svg page opens in the browser; use read for {path.name}"
    root = pathlib.Path(workspace.root).resolve()
    parts = path.resolve().relative_to(root).parts if path.resolve().is_relative_to(root) else ()
    if len(parts) >= 3 and parts[0] == "apps":
        # A model checking its work screenshotted the app it had just built: the person got a picture in their
        # files and on the canvas, in front of the app, and the picture was of an app with no data.
        return (f"Error: apps/{parts[1]}/ is an app. It runs only beside the chat, where the host connects it to "
                "its data; in this browser it would be an empty page. Don't check an app by opening or "
                "screenshotting it: build_app's result says whether it built, and the person sees it with "
                f"`canvas apps/{parts[1]}/index.html`.")
    return path


async def _exec_browser(inp, workspace, chat_id=None):
    """Drive the shared browser service one action at a time. State lives in the
    remote page (which persists between calls), so every navigational action
    returns a fresh read — the numbered elements the model acts on next."""
    from cycls._agent import browser
    action = (inp.get("action") or "").lower()
    subject = getattr(workspace, "subject", None)
    # Forward the first navigation's URL so the service can route this session to
    # the proxy by domain (per-site routing). Only `open` carries a target URL.
    url = str(inp.get("url") or "")
    page = _workspace_page(url, workspace) if action == "open" and url else None
    if isinstance(page, str): return page
    # A page the agent made gets its own session, made with "about:blank" so the service skips the proxy (web fonts failed there).
    if action == "open" and url:
        _BROWSER_ON[(subject, chat_id)] = bool(page)
    own = _BROWSER_ON.get((subject, chat_id), False)
    nav_url = "about:blank" if page else url if action == "open" else None
    key = (subject, chat_id, own)
    try:
        async with await browser.session(subject, nav_url=nav_url,
                                         chat_id=f"{chat_id or '-'}:page" if own else chat_id) as s:
            if action == "open":
                if not url:
                    return "Error: `open` needs a `url`."
                size = inp.get("size") if inp.get("size") in _SCREENS else None
                if page:
                    await s.goto("about:blank")
                    await s.evaluate(_WRITE_PAGE % json.dumps(page.read_text(encoding="utf-8", errors="replace")))
                else:
                    await s.goto(url)
                note = ""
                if size or key in _SIZED:
                    try:
                        await s.viewport(*_SCREENS[size or "laptop"])
                        if size and size != "laptop": _SIZED.add(key)
                        else: _SIZED.discard(key)
                    except RuntimeError as e:
                        note = f"[{e}: it is drawn at a laptop's size]\n"
                return note + await _browser_read(s)
            if action == "read":
                return await _browser_read(s)
            if action == "click":
                if inp.get("ref") is None:
                    return "Error: `click` needs a `ref` (an element number from `read`)."
                await s.click_ref(inp["ref"])
                return await _browser_read(s)
            if action == "type":
                if inp.get("ref") is None or inp.get("text") is None:
                    return "Error: `type` needs a `ref` and `text`."
                await s.type_ref(inp["ref"], inp["text"])
                return await _browser_read(s)
            if action == "press":
                await s.press(inp.get("key") or "Enter")
                return await _browser_read(s)
            if action == "back":
                await s.back()
                return await _browser_read(s)
            if action == "screenshot":
                want = str(inp.get("path") or "").strip()
                try: dst = _resolve_path(want, workspace.root).with_suffix(".png") if want else None
                except ValueError as e: return f"Error: {e}"
                png = await s.screenshot(full_page=bool(inp.get("full_page")))
                dst = dst or pathlib.Path(workspace.root) / spill.DIR / "screenshots" / f"{uuid.uuid4().hex[:12]}.png"
                await asyncio.to_thread(dst.parent.mkdir, parents=True, exist_ok=True)
                await asyncio.to_thread(dst.write_bytes, png)
                rel = dst.resolve().relative_to(pathlib.Path(workspace.root).resolve()).as_posix()
                said = (f"Screenshot saved to {rel}. The person sees it only if you put it in your reply as an image."
                        if want else "Screenshot, for you; the person is shown nothing.")
                return {"_model": [{"type": "text", "text": said},
                                   {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                                "data": base64.b64encode(png).decode()}}]}
            if action == "download":
                ref, url = inp.get("ref"), inp.get("url")
                if ref is None and not url:
                    return ("Error: `download` needs a `ref` (a download button/link "
                            "from the last `read`) or a `url`.")
                fname, data = await s.download(ref=ref, url=url)
                rel = f"downloads/{_safe_filename(fname)}"
                dst = pathlib.Path(workspace.root) / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(dst.write_bytes, data)
                return (f"Downloaded {rel} ({len(data) // 1024} KB) — open it from the "
                        f"workspace (e.g. read it in bash/python; .xlsx via pandas).")
            if action == "evaluate":
                if not inp.get("script"):
                    return ("Error: `evaluate` needs a `script` (JS expression/function "
                            "returning JSON-serializable data).")
                out = await s.evaluate(inp["script"])
                text = out.get("result") or "(no result)"
                if out.get("truncated"):
                    text += "\n… (result truncated — narrow the script, e.g. slice/filter)"
                return text
            return f"Error: unknown browser action {action!r}."
    except browser.Unavailable as e:
        return f"Error: browser unavailable — {e}"
    except Exception as e:
        return f"Error: browser {action or '?'} failed — {type(e).__name__}: {e}"


def _browser_step(inp):
    a = inp.get("action", "")
    detail = (inp.get("url") or (f"[{inp['ref']}]" if inp.get("ref") is not None else "")
              or inp.get("key") or "")
    return {"tool_name": "Browser", "step": f"{a} {detail}".strip()}


_TOOLS = {
    "browser":    Tool(lambda inp, ws, ctx=None, **_: _exec_browser(inp, ws, getattr(ctx, "me", None) or getattr(ctx, "chat_id", None)), _browser_step,
                       interrupted="The page is still open but may have moved; re-read it "
                                   "before acting on any element ref."),
    "design":     Tool(lambda inp, ws, **_: _exec_design(inp, ws), _design_step),
    "video":      Tool(lambda inp, ws, ctx=None, **_: _exec_video(inp, ws, ctx), _video_step, prompt=VIDEO_PROMPT,
                       interrupted="The composition is saved as it was. A render that was started keeps running "
                                   "on the service: call render again with the same name to collect it."),
    "transcribe": Tool(lambda inp, ws, ctx=None, **_: exec_transcribe(inp, ws, ctx), transcribe_step,
                       interrupted="A transcription that was started keeps running on the service: call "
                                   "transcribe again with the same path to collect it."),
    "print_sheet": Tool(lambda inp, ws, ctx=None, **_: exec_print_sheet(inp, ws, ctx), print_step,
                        interrupted="The workbook is as it was before this call, or has the whole layout: read it "
                                    "before changing it again."),
    "sheets":     Tool(lambda inp, ws, ctx=None, **_: exec_sheets(inp, ws, ctx), sheets_step, prompt=SHEETS_PROMPT,
                       interrupted="The file is as it was before this call, or has the whole edit: read it "
                                   "before changing it again."),
    "docs":       Tool(lambda inp, ws, ctx=None, **_: exec_docs(inp, ws, ctx), docs_step, prompt=DOCS_PROMPT,
                       interrupted="The document is as it was before this call, or has the whole edit: read it "
                                   "before changing it again."),
    "bash":       Tool(_run_bash,
                       lambda inp: {"tool_name": "Bash", "step": inp.get("description") or inp.get("command", "")}),
    "read":       Tool(lambda inp, ws, ctx=None, **_: _read_noted(inp, ws, ctx),
                       lambda inp: {"tool_name": "Reading", "step": inp.get("path", "")}),
    "edit":       Tool(lambda inp, ws, **_: _edit_in_turn(inp, ws.root),
                       lambda inp: {"tool_name": "Editing", "step": inp.get("path", "")}),
    "database":   Tool(lambda inp, ws, ctx=None, **_: _exec_database(inp, ws, getattr(ctx, "user", None),
                                                                     getattr(ctx, "chat_id", None)),
                       lambda inp: {"tool_name": "Database", "step": inp.get("key") or inp.get("prefix") or ""}),
    "canvas":     Tool(lambda inp, ws, ctx=None, **_: _exec_canvas(inp, ws.root, ctx),
                       lambda inp: {"tool_name": "Canvas", "step": inp.get("path", "")}),
    "suggest":    Tool(lambda inp, ws, **_: _exec_suggest(inp),
                       lambda inp: {"tool_name": "Suggest", "step": inp.get("text", "")},
                       once=True, terminal=True, prompt=SUGGEST_GUIDANCE),
    "ask":        Tool(lambda inp, ws, **_: _exec_ask(inp), _ask_step,
                       once=True, terminal=True, prompt=ASK_GUIDANCE),
    "build_app":  Tool(lambda inp, ws, **_: _exec_build_app(inp, ws),
                       lambda inp: {"tool_name": "Building app", "step": inp.get("slug", "")}),
    "skill":      Tool(lambda inp, ws, ctx=None, **_: skills._exec_skill(inp, ws, ctx),
                       lambda inp: {"tool_name": "Skill", "step": " ".join(x for x in (inp.get("action"), inp.get("name")) if x and x != "load")}),
    "web_search": Tool(lambda inp, ws, **_: _exec_web_search(inp),
                       lambda inp: {"tool_name": "Web Search", "step": inp.get("query", "")}),
    "web_fetch":  Tool(lambda inp, ws, **_: _exec_web_fetch(inp),
                       lambda inp: {"tool_name": "Fetching", "step": inp.get("url", "")}),
    "agent":      Tool(lambda inp, ws, ctx=None, **_: ctx.team.start(inp, ctx) if getattr(ctx, "team", None)
                       else asyncio.sleep(0, result="Error: agents aren't available here."),
                       lambda inp: {"tool_name": "Agent", "step": inp.get("description", "")}),
    "routine":    Tool(lambda inp, ws, ctx=None, **_: _routines().tool(inp, ws, ctx),
                       lambda inp: {"tool_name": "Routine", "step": inp.get("name") or inp.get("action", "")}),
    "tell":       Tool(lambda inp, ws, ctx=None, **_: _routines().tell(inp, ws, ctx),
                       lambda inp: {"tool_name": "Telling", "step": str(inp.get("text") or "")[:80]}),
}


def _routines():
    from cycls._agent import routines   # it reaches the inbox and the store: loaded on first use
    return routines


def tool_prompts(tools_list):
    """Guidance for every enabled tool that ships some, in `tools_list` order —
    so a new tool with guidance never means editing the loop."""
    return [row.prompt for t in (tools_list or [])
            if (row := _TOOLS.get(t.get("name"))) and row.prompt]


def is_terminal(name):
    """Whether a successful call to *name* should end the turn."""
    row = _TOOLS.get(name)
    return bool(row and row.terminal)


def interrupted_note(name, reason):
    """What the model reads for a call cancelled mid-flight. It cannot be told the
    call did not happen: a thread-dispatched tool finishes regardless, and side
    effects outside the sandbox are already out there."""
    row = _TOOLS.get(name)
    return (f"Interrupted: the run was {reason}. This call may or may not have "
            f"completed — check before repeating it."
            + (f" {row.interrupted}" if row and row.interrupted else ""))


_custom_labels, _custom_names, _custom_owners, _custom_icons, _custom_pictures, _custom_titles = {}, {}, {}, {}, {}, {}
_detailed = {"build_app"}   # step row carries Request/Response, and can show a failure; MCP tools join at runtime


def register_labels(labels, names=None, owners=None, icons=None, details=(), pictures=None, titles=None):
    """UI step labels for custom tools: name → (input dict → str), an optional display name, the connector a tool
    acts with, an icon url, whether the row opens into request and response, the shape of a picture it makes, and
    what it did in plain words. Registered by LLM.run() and by MCP discovery so both live steps and the refetch
    projection render them."""
    _custom_labels.update(labels or {})
    _custom_titles.update(titles or {})
    _custom_names.update(names or {})
    _custom_owners.update(owners or {})
    _custom_icons.update(icons or {})
    _custom_pictures.update(pictures or {})
    _detailed.update(details)


def _picture(name, inp):
    """A tool that makes a picture: its shape, for the frame the chat holds while it runs."""
    if not (fn := _custom_pictures.get(name)):
        return {}
    try:
        return {"picture": str(fn(inp) or "1:1")}
    except Exception:
        return {"picture": "1:1"}


def detailed(name):
    """Does this tool's row open into its request and response? Its result is then the model's, not the chat's."""
    return name in _detailed


def excerpt(content, limit=3000):
    """What the chat shows of a tool's result: its text, cut to `limit`."""
    s = content if isinstance(content, str) else json.dumps(content, default=str, ensure_ascii=False)
    return s if len(s) <= limit else s[:limit] + "\n…"


def _langs(v):
    """Plain words given once or per UI language ({"en": …, "ar": …}): the English (else the first), and the map."""
    if isinstance(v, dict):
        return str(v.get("en") or next(iter(v.values()), "")), {k: str(x) for k, x in v.items() if x}
    return str(v or ""), {}


def tool_head(name):
    """A step before its input has streamed in: the tool's name, or what it does in plain words when it has a title."""
    if name == delegation.TOOL and delegation._faces:   # the card, its face once the agent named has streamed in
        return {"tool_name": "Consult", "delegate": {"agent": ""}}
    if name not in _custom_titles:
        return {"tool_name": tool_step(name, {})["tool_name"]}
    title, titles = _langs(_custom_titles[name])
    return {"tool_name": title, "plain": True, **({"i18n": {k: {"tool_name": v} for k, v in titles.items()}} if titles else {})}


def _plain_step(name, inp):
    """A titled tool's step: its label as a sentence, with each UI language's words under `i18n`."""
    out = tool_head(name)
    try:
        step, steps = _langs(fn(inp)) if (fn := _custom_labels.get(name)) else ("", {})
    except Exception:
        step, steps = "", {}
    i18n = out.pop("i18n", {})
    for k, v in steps.items():
        i18n.setdefault(k, {})["step"] = v
    return {**out, "step": step[:200], **({"i18n": i18n} if i18n else {}), **_picture(name, inp)}


def tool_step(name, input):
    inp = input or {}
    entry = _TOOLS.get(name)
    if entry:
        return entry.step(inp)
    if name == delegation.TOOL and (face := delegation.known(str(inp.get("agent") or ""))):
        task = str(inp.get("task") or "")
        return {"tool_name": face["names"].get("en", face["agent"]), "step": task[:200], "delegate": {**face, "task": task}}
    if name in _custom_titles:
        return _plain_step(name, inp)
    shown = _custom_names.get(name, name)
    if fn := _custom_labels.get(name):
        try:
            return {"tool_name": shown, "step": str(fn(inp)), **_picture(name, inp)}
        except Exception:
            pass
    # No label. A connector's tool (it registered a display name) shows the `context` line its server asks the model
    # for, never the raw arguments; a custom tool shows the first string, like Bash(command).
    if name in _custom_names:
        step = inp.get("context") if isinstance(inp.get("context"), str) else ""
    else:
        step = next((v for v in inp.values() if isinstance(v, str) and v.strip()), "")
    out = {"tool_name": shown, "step": step if len(step) <= 120 else step[:117] + "..."}
    if name in _custom_owners:
        out["connector"] = _custom_owners[name]
    if name in _custom_icons:
        out["icon"] = _custom_icons[name]
    return {**out, **_picture(name, inp)}


# ---- What a builtin risks (docs/notes/plugins-connectors.md, Approvals) ----
# `rm` and `rmdir` are not here: the sandbox shims them into the trash (30 days, restorable), so a
# delete is a move and Auto lets it run. These have no trash behind them.
_DESTRUCTIVE_CMD = re.compile(
    # Each has to be an invocation, not the word sitting in a filename, a quoted
    # string or a comment — `shredder.py` and `grep "truncate the list"` were both
    # asking for approval. `dd` is only a write when it names an `of=`.
    r"\bshred\s|\bmkfs(\.\w+)?\s|\btruncate\s+-|\bdd\s[^;|&]*\bof="
    r"|\bdrop\s+(table|database)\b"
    r"|\bgit\s+(push\s+(-f|--force)|reset\s+--hard|clean\s+-\w*[fdx])"
    r"|\bkillall\s"
    r"|\bfind\s[^\n]*\s-delete\b"   # unlinks by itself, so the rm shim never moves it to the trash
    # A redirect into a block device overwrites a disk. Outside the groups above on
    # purpose: a word boundary cannot sit between a space and `>`, so `> /dev/sda`
    # never matched while `2>/dev/null` did — the rule was inverted.
    r"|>\s*/dev/r?(sd|hd|vd|nvme|mmcblk|loop|disk)", re.I)


_READ_CMD = re.compile(r"^\s*(ls|cat|head|tail|wc|grep|rg|find|stat|file|du|df|pwd|echo|which|type|tree|sort|uniq|diff|awk|true|sed\s+-n)\b", re.I)


def _reads(cmd):
    """Every command in the line only reads, not just the first. Quoted text is data; a redirect into a file,
    a substitution or a `find` action is not a read."""
    if re.search(r"\$\(|`|[<>]\(", cmd):
        return False
    bare = re.sub(r"\d*>>?\s*/dev/null\b|&>>?\s*/dev/null\b|\d*>&[\d-]", " ", re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", "''", cmd))
    return ">" not in bare and all(_READ_CMD.match(s) and not re.search(r"\s-(delete|exec|execdir|ok|okdir|fprint0?|fprintf|fls)\b", s)
                                   for s in re.split(r"\|\||&&|[;|&\n]", bare) if s.strip())


def risk(name, inp):
    """None (a read — always runs), "write" (follows the composer switch) or "destructive" (asks in both modes,
    and even after Always allow)."""
    if name == "bash":
        cmd = str(inp.get("command") or "")
        return "destructive" if _DESTRUCTIVE_CMD.search(cmd) else None if _reads(cmd) else "write"
    if name == "database":   # one app row goes to the trash first (state._exec_database), so deleting it is a write
        key = str(inp.get("key") or "")
        one = key.startswith("apps/") and not key.endswith("/")
        return {"delete": "write" if one else "destructive", "put": "write"}.get(inp.get("command"))
    return "write" if name in ("edit", "build_app") or (name == "skill" and inp.get("action") == "publish") else None


def _gate(name, inp, ctx, step):
    """The card a builtin returns instead of running, or None to run — the builtin half of `connectors.gated`."""
    r = risk(name, inp)
    if r is None or ctx is None:
        return None
    key, chosen = approval_key(name, inp), (getattr(ctx, "modes", None) or {}).get(name)
    how = ("approved" if key in ctx.approvals else "allow" if chosen == "allow" and r != "destructive"
           else "asked" if chosen == "ask" else "auto" if getattr(ctx, "auto", True) and r != "destructive" else "asked")
    log("approval", user=ctx.user, chat_id=ctx.chat_id, tool=name, risk=r, how=how)
    if how != "asked":
        return None
    label = f"{step['tool_name']} · {step['step']}".strip(" ·")[:80]
    return {"type": "ui", "action": "confirm", "tool": name, "key": key, "label": label, "args": inp,
            "tool_name": step["tool_name"], "step": step["step"], "risk": r,
            "ack": f"{label} needs the user's approval — a card is asking them. End your turn now. "
                       "If they approve, make this call again with exactly the same arguments: the approval covers "
                       "this call, so any change to the arguments asks them a second time."}


@dataclass(frozen=True)
class ToolContext:
    """Who a custom tool acts for. Handlers that declare a second parameter
    receive it; one-argument handlers are called as before."""
    user: object
    workspace: object
    chat_id: str | None = None
    approvals: frozenset = frozenset()   # approval keys from the confirm card, this turn only
    auto: bool = True                    # the composer's switch: writes run on their own, destructive ones still ask
    modes: dict = None                   # the person's own allow/ask per builtin, read once a turn
    skills: dict = None                  # the turn's skill catalog: what `skill` loads and bash mounts
    office: frozenset = frozenset()      # "docs" / "sheets" when on this turn: bash keeps off their files (office/guard.py)
    built: set = field(default_factory=set)   # Word / Excel files a bash command made this turn (they may be opened)
    shown: set = field(default_factory=set)   # what `canvas` opened this turn: one deliverable a reply
    team: object = None                  # the run's agents (tools/agent.py)
    me: str | None = None                # the agent this run is, by the call that started it; None for the parent
    call: str | None = None              # the tool_use id being run
    agent: str = ""                      # the agent's name as people see it (its brand): what it signs comments with
    routine: dict = None                 # a routine's run: {id, name, at} — what `tell` tells about
    tz: str = ""                         # the person's time zone: a routine's when, unless they say otherwise
    look: object = None                  # a picture's words, read by the run's model (a scanned page); None: no vision
    only: frozenset = None               # a consult's run (delegation.py): the tools it was offered, and no others

    async def secret(self, name):
        return await credentials.get(self.workspace, name)


def _takes_ctx(fn):
    kinds = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    return sum(p.kind in kinds for p in inspect.signature(fn).parameters.values()) > 1


def dispatch(block, workspace, timeout, handlers=None, network=False, seen=None, ctx=None):
    """*block* is a tool_use content block (dict): {type, id, name, input}.
    Returns (step_event_dict, awaitable_result). The step carries the block's
    `id` so the FE can fold it into the `ToolStart`/`ToolArgs` it already showed.

    *seen* is the caller's per-batch set of dispatched `once` tools; omitting
    it (the default) dispatches every block. *ctx* is the `ToolContext` handed
    to handlers that take one."""
    bid, name, inp = block["id"], block["name"], block.get("input") or {}
    entry = _TOOLS.get(name)
    if ctx is not None and ctx.only is not None and name not in ctx.only:
        return {"type": "step", "id": bid, **tool_step(name, inp), "ok": False}, asyncio.sleep(0, result=f"Error: `{name}` is not available here.")
    if ctx is not None and ctx.team and (refused := ctx.team.refuse(name, inp, ctx.me)):
        return {"type": "step", "id": bid, **tool_step(name, inp), "ok": False}, asyncio.sleep(0, result=refused)
    if entry and entry.once and seen is not None:
        if name in seen:
            # Refused, but still a step and a tool_result — every tool_use keeps its pair.
            return ({"type": "step", "id": bid, **entry.step(inp), "ok": False},
                    asyncio.sleep(0, result=(
                        f"Error: `{name}` was already called this turn and only the first "
                        "call ran. Send everything in a single call.")))
        seen.add(name)
    if entry and entry.run:
        step = {"type": "step", "id": bid, **entry.step(inp)}
        # Before any approval card: a command opening a Word / Excel file that `docs` / `sheets` look after never runs.
        if name == "bash" and getattr(ctx, "office", None):
            from ..office import guard
            if refused := guard.refusal(str(inp.get("command") or ""), workspace.root, ctx.office, ctx.built):
                log("bash_refused", user=ctx.user, chat_id=ctx.chat_id, command=str(inp.get("command") or "")[:300])
                return {**step, "ok": False}, asyncio.sleep(0, result=refused)
        # A database write its own checks would refuse is refused here, before any approval card: the person was
        # asked to approve deleting a whole app's data, said yes, and then the call was refused anyway.
        if name == "database" and (refused := db_refusal(inp, workspace)):
            return {**step, "ok": False}, asyncio.sleep(0, result=refused)
        if card := _gate(name, inp, ctx, step):
            return step, asyncio.sleep(0, result=card)
        return step, entry.run(inp, workspace, timeout=timeout, network=network, ctx=ctx and replace(ctx, call=bid))
    if handlers and name in handlers:
        fn = handlers[name]
        return {"type": "step", "id": bid, **tool_step(name, inp)}, fn(inp, ctx) if _takes_ctx(fn) else fn(inp)
    return {"type": "tool_call", "id": bid, "tool": name, "args": inp}, asyncio.sleep(0, result=f"{name} executed")
