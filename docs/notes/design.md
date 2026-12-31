# Agent-native design for Cycls agents

**Status: implemented.** A Cycls agent can **create social-media posts, slide decks
and documents** (reports, CVs, newsletters — flowing pages, as a PDF) and show them
on the canvas — with **no design engine in the agent image**.
The heavy part (the design engine, a headless vector engine on
Skia/CanvasKit) runs **once, in a shared service**; the
SDK ships only a thin client (`cycls/_agent/design`) and the built-in `Design`
tool. Same split as office-render and the browser tool: the heavy dependency lives
in one service, not in every image.

The agent and the human meet at one shared file — `<name>.fig`, wherever it belongs in
the workspace. The agent **generates** it (and can **edit** it live), and the human
**hand-edits** the same file in the editor embedded in the canvas — see
[Editing](#editing--the-in-canvas-editor) below.

**A design is one file** (since 21 October 2026). Nothing is written beside the `.fig`:
- **What it is** is kept in it: the render's `keep` — `{kind: post | carousel | deck | document |
  design, deck?: its settings, document?: its source}` — goes into the `.fig` as plugin data on
  the first page's frames (cycls-design, "the caller's record"), and `inspect`, `/slides` and
  `/apply` give it back. So a slide added to a one-slide deck is laid out in the deck's theme, a
  section action reads the document's source from the file, and the viewer knows a document.
  (Before, a second file did this — `designs/<name>.deck.json` — and exports were kept beside the
  design and re-exported on every save; both are gone, and what is written below of them is history.)
- **Anywhere.** `name` is the design's path without `.fig`: a bare name is saved in the folder the
  person has open in Files (the chat request's `folder`, `DESIGN_FOLDER`), else at the top; an old
  design is still found in `designs/`. A new design from Files is made in the folder in view.
- **Downloads are made on demand** (`?as=pdf|pptx|images|png`, and the `.fig` itself); `export` writes
  a file only when the agent needs one to send — a copy, over nothing.
- **People see the name and what it is** ("Launch · Deck · 8 slides"), never `.fig`. A design opens as
  its preview; Edit loads the editor. While the agent's turn is working on it the tab is the editor
  (`live`), where its changes land; when the turn ends it is the preview again — unless the person
  clicked into the editor meanwhile.
- **The preview is made ready** after each save (`design/refresh.py`: debounced, the slide manifest
  into the cache), sized to ~1920 px on the long side by the service (`/slides` `fit`).

Enable it by putting `"Design"` in an agent's `allowed_tools` and pointing
`DESIGN_URL` (+ optional `DESIGN_SECRET`) at a deployed `cycls-design` service; set
`DESIGN_EDITOR_URL` too for the in-canvas editor. Validated end-to-end: the client
renders a spec through the service to a 2160² PNG + editable `.fig`; a real Kimi-K3
agent turn chose the tool, wrote a spec, and the post opened on the canvas; a
model-authored 3-slide deck exported to a real `.pptx`; and — with the editor
configured — the human edited that same design in the embedded editor while the
agent's live `edit` changed it under their cursor.

## Why this shape

- **Generate programmatically, NOT from HTML.** The engine's HTML `import` is a
  structural converter, not a browser — in testing it dropped gradients and didn't
  lay out CSS (a 1080² post came back near-blank). The **Figma plugin API** path
  (explicit geometry + fills + fonts) renders faithfully headless. So the service
  compiles a declarative spec to plugin-API calls; it does not import HTML.
- **The engine is heavy and Bun-native.** Its CLI uses Bun globals and
  pulls `canvaskit-wasm` (~8 MB); baking that into every agent image would tax
  100% of turns for a <5% capability (the office-render argument). → a **service**.
- **The SDK ships the client; the service is deployed once.** → the office-render
  precedent, reused verbatim.

## Non-goals

- Not bundling a design engine into agent images.
- Not a shared session with the agent. The agent and a person share the `.fig`
  *file*: the agent renders and edits it headlessly and over the live `edit` bridge,
  the person hand-edits it in the embedded editor, and both persist to the same
  workspace file. *People* in one design at once do share a live session — see
  [Together](#together--several-people-in-one-design) — and the agent's edits are
  handed into it.
- Not invite links, guests, or a viewer role: people work together because a team
  workspace lets them both in. A shared link stays read-only.

## Architecture

```
   agent container (tiny)                   shared cycls-design service
   ─────────────────────                    ───────────────────────────
   Design tool + client (httpx)             Bun + the engine (headless,
        │                                    CanvasKit-WASM, no display)
        │  POST /render {spec}  ───────────▶  compile spec → Figma plugin API
        │  POST /eval   {script}             → export png/jpg/webp/svg/pptx/pdf
        ▼                                     → return image + editable .fig
   save <name>.fig (what it is kept in it) ◀──  (stateless: files live in the
   open_canvas → user sees it                  agent's workspace)
```

## The spec

`render` takes a declarative design; coordinates are pixels from the top-left:

```jsonc
{
  "size": [1080, 1080],
  "fill": { "gradient": ["#4f46e5", "#db2777"], "angle": 135 },  // solid "#hex" or a gradient
  "nodes": [
    { "type": "ellipse", "x": 600, "y": -160, "w": 640, "h": 640,
      "fill": "#ffffff", "opacity": 0.08 },                       // soft flair, bleeds off the edge
    { "type": "text", "text": "NEW RELEASE", "x": 90, "y": 150,
      "font": "Inter Bold", "size": 26, "color": "#ffffff",
      "letterSpacing": 6, "opacity": 0.85 },                      // tracked eyebrow
    { "type": "text", "text": "Design that ships itself.",
      "x": 90, "y": 205, "w": 900,                                // wrap width → auto height
      "font": "Inter Bold", "size": 96, "color": "#ffffff", "lineHeight": 100 },
    { "type": "rect", "x": 90, "y": 780, "w": 340, "h": 100,
      "radius": 50, "fill": "#ffffff",
      "shadow": { "blur": 44, "y": 18, "opacity": 0.28 } },        // pill (radius=h/2) + drop shadow
    { "type": "text", "text": "Try it free", "x": 90, "y": 810, "w": 340,
      "font": "Inter Bold", "size": 36, "color": "#4f46e5", "align": "center" }
  ]
}
```

A **paint** — any `fill`, or a text `color` — is a solid `"#4f46e5"` or a linear
gradient `{ "gradient": ["#a", "#b", …], "angle": deg }` (even stops, or placed
`[["#a",0],["#b",0.6]]`; `angle` 0 = →, 45 = ↘, 90 = ↓ default, 135 = ↙). A colour
may carry alpha as `#rrggbbaa`, so a gradient can fade to transparent — the scrim
that darkens a photo behind text without a hard edge. **Node types**: `text`, `rect`
(`radius`, `stroke`/`strokeWeight`), `ellipse` (a circle when `w == h`), `line` (a
thin divider, `h` defaults to 2), and `image` (below). A shape given `color` but no
`fill` takes it as the fill, as text reads either. Every node also takes `opacity`
(0–1) and `shadow` (`true` or `{ blur, x, y, spread, color, opacity }`), so a
design has depth and overlays, not just flat rectangles. Text opacity is applied
as fill alpha (setting a text node's own opacity collapses its auto-width box).

**Fonts: any Google Font.** A text `font` is a family plus a style —
`"Playfair Display Bold"`, `"Montserrat Extra Bold Italic"` — or `{family, style}`,
with optional `weight` (100–900) and `italic`. The renderer (the engine's core) takes
Inter and Noto Naskh Arabic from its bundle and everything else from Google Fonts /
Fontsource at export; the editor in a browser loads the same families from
Fontsource. The service's `fonts.ts` makes that dependable before every render:

- **Parsing.** Style words are peeled off the *end*, so `"Noto Sans"` stays one
  family and `"Black Ops One"` keeps its "Black". (The old builder split at the first
  space — `"Playfair Display Bold"` became family "Playfair" — which is why every
  multi-word family rendered blank and fonts were wrongly believed to be Inter-only.)
- **Figma style names, with spaces.** The engine's `fontName` setter maps only
  `"Semi Bold"` / `"Extra Bold"` / `"Extra Light"`; `"SemiBold"` silently became 400.
  Every resolved style is the spaced form, in the service and the builder.
- **Open twins.** Arial / Helvetica → Arimo, Times → Tinos, Courier → Cousine,
  Georgia → Gelasio, Calibri → Carlito, … (noted to the model).
- **Arabic.** Arabic text keeps an Arabic-capable face (Cairo, Tajawal, Almarai, IBM
  Plex Sans Arabic, Amiri, Noto Kufi Arabic, …); anything else becomes Noto Naskh
  Arabic, since a Latin face would render the Arabic blank in the editor.
- **RTL alignment.** The renderer reads LEFT/RIGHT as start/end in the paragraph's own
  direction, so an Arabic line set `align: "right"` landed on the left. The builder
  swaps the two for a paragraph whose first strong letter is Arabic/Hebrew, so `align`
  means the visual side. (Edit scripts set `textAlignHorizontal` raw — the tool
  description tells the model it follows the text's direction there.)
- **Availability.** Each face is checked with the renderer's own `WebFontResolver`
  (cached per process). A weight the family lacks falls back to its Regular with a
  note; an unknown family is a 422 naming it — never blank text. `/apply` checks the
  fonts an edit leaves on the page the same way.
- **A workspace's own fonts.** The `.ttf` / `.otf` files in `brand/fonts/` — and any one a design
  names by its path, as a `font` or a theme's `heading` / `body` (`run._font_files`) — reach the
  service (`POST /fonts`) on a Design call, as the editor opens a design (`GET /brand`) and as a
  preview is made (`design_routes._give_fonts`): their sha256 first, once a process (an unchanged
  file isn't read again), and the file itself only when the service has never had it. The service
  reads the family and the style the file gives (else its weight class: BR Omny's Thin declares the
  Light weight) and keeps it beside its baked faces, on a volume, so renders, PDFs and the editor's
  `/font` find it like any other; one on Google Fonts is refused. The first call to give a font
  tells the model its family name.

The service returns `notes` for what it changed; the SDK appends them to the ack.

**The editor draws with the export's fonts.** In a browser the editor fetches a web font
as Fontsource *subset* files registered under one family name, and an Arabic web font
(Cairo, Tajawal…) drew blank there while the export was right (default Arabic — the
bundled Noto Naskh — was fine). The bridge replaces the font manager's remote loader with
one that asks the service's `GET /font` first: one complete file per face, fetched with
the renderer's own resolver — so the editor and the PNG shape text from the same file. It
also drops cached text pictures whenever the font set changes, so text drawn before a
late font arrived re-shapes. `/font` and a saved design's render find a face the same way:
however its style is spelled (Figma's "SemiBold"), an added family's nearest weight for one it
lacks. A face the service hasn't got is asked for again after ten seconds and on every design
opened, and `/font` keeps no miss: an editor that once asked before a workspace's fonts had
arrived drew stand-ins for the session while the preview was right.

**A file made in Figma.** Figma means a text's left and right as the sides of its box; the
engine reads them, on right-to-left text, as that text's start and end, so a Figma file's
left-aligned Arabic drew on the right. The service and the editor swap the two on
right-to-left text as they open a file Figma wrote (`figma-import.ts`, told by its
`meta.json`), the same swap the builder makes for a spec's `align`; what they save is the
engine's own file and isn't swapped again.

`size` is `[W, H]` or a **preset** the SDK
resolves before the request: `square` 1080², `post-portrait` 1080×1350, `story` /
`reel` 1080×1920, `slide` / `wide` 1920×1080, `x-post` 1600×900, `a4-poster`
1240×1754 (150dpi, so the default @2x render is print-ready 300dpi). An unknown
preset is an error back to the model, never a guessed size. `size` also takes `"1080x1920"`, `{w, h}`, or `width`/`height` on the frame; left out, it is written as the renderer's 1080² default so SDK and service agree.

**Layout guards.** Two silent pile-ups seen on a live prod turn: coordinates quoted as strings (`"y": "1300"`) reach the builder's text clamp as strings, whose bounds check then concatenates and pulls *every* text box to the bottom edge; and a story laid out in a frame left at 1080² gets everything below 1080 clamped to the bottom. So numeric fields (`x y w h size radius lineHeight letterSpacing opacity strokeWeight rotation`) are coerced from `"1500"` / `"96px"` and anything else is an error, and a text or image node that *starts* outside its frame is an error naming the frame size — the clamp is for a box that overruns an edge, not a layout built for another size. (The model had blamed the tool and rebuilt the post in Pillow, losing the editable `.fig`.) The tool description
carries the same vocabulary plus design guidance (hierarchy, tight palette,
margins, depth) so the model produces something intentional, not a wireframe.

**Brand.** When the workspace has a brand kit (`brand/brand.yaml`, the brand-kit
skill's file), `_exec_design` fills what the spec **left out**: a frame `fill` →
the brand primary, a shape `fill` → the accent. It never overrides a value the
model set, and reads only the two colours (flat `primary_color`/`accent_color`,
or the older nested `colors: primary/accent`) with a pattern — the SDK carries no
YAML dependency. Brand fonts (`font_heading`, `font_body`, or nested `fonts:`) fill a text node with no `font` — the heading face at display sizes (≥ 48px), the body face below; a fonts-only kit applies no colours. With a kit present, the ack says what it filled, or flags a design that uses
neither brand colour. Independently of brand, text with no `color` gets white or
near-black by WCAG luminance against its frame's fill, so a forgotten colour is
never black-on-navy.

**Images.** `{ "type": "image", "src": "attachments/photo.jpg", x, y, w?, h?,
"fit"?: "cover" | "contain", radius?, opacity?, shadow?, stroke? }` places a PNG /
JPEG / WebP / GIF that is already in the workspace. Or the model names a photo to
find — `"stock": "coffee beans on wood"` (and `pick` for another result) in place of
`src`, on a node, a deck slide's `image`, a team `photo` or a `replace_image` op:
`design/stock.py` searches Pexels (`PEXELS_API_KEY`), saves the photo to
`attachments/stock/<query>-<id>.jpg`, remembers the query in
`attachments/stock/.index.json` so it's found once, puts the path in as `src` and
credits the photographer in the ack — everything after sees an ordinary workspace
file. Without the key, `stock` is an error asking for a saved photo. `_exec_design` resolves `src`
with `_resolve_path` (no traversal, no reserved dirs; URLs and SVG are errors
naming the fix), reads the pixel size from the file header, and ships the bytes
as base64 inside the spec — the service stays stateless and the `.fig` archives
them, so the editor shows the photo too. `cover` (default) fills the box and
crops; `contain` is done by **geometry** — the box shrinks to the image's aspect
and centres — because the renderer's own FIT scales non-uniformly (upstream bug;
its STRETCH also falls through to FILL, and the `.fig` codec has no CROP). Give
`w`, `h` or both; a missing side follows the aspect. The renderer honours a JPEG's
EXIF rotation, so a quarter-turn (orientation 5–8) swaps the header's width and
height — without that every portrait phone photo would be mis-sized. No imaging
library in the SDK, so no resize: an image over 5 MB, or 8 MB across a design, is
an error asking for a smaller copy. A round avatar is a square image with
`radius = w/2`; a full-bleed photo is an image at 0,0 the frame's size, first in
`nodes`, with a gradient scrim and explicitly light text over it (the automatic
text colour only knows the frame's fill).

**The media library.** A third way to bring a picture: name one the design service
keeps — `"asset": "paper texture"` (a few plain words) or `"asset":
"texture/ambientcg/paper006"` (an id), wherever `src` or `stock` goes. The library is a
read-only volume on the service (`cycls-media-assets`, its `v1/` set: textures,
patterns, 3D emoji and icons, illustrations, museum ornament, each a row of
`catalog.json` with its kind, tags, size, colours and licence), so every agent that
has Design has it and nothing is configured here. `{"action": "assets", "query"?,
"kind"?}` lists what it holds (ids, sizes, colours, tags) and makes nothing.
`design/assets.py` resolves a named asset the way `stock.py` resolves a photo: one
`POST /assets` to the service for the row and the bytes, saved to
`attachments/assets/<id>.<ext>` and remembered in `attachments/assets/.index.json`,
the path put in as `src` — everything after sees an ordinary workspace file, and a
document's stored source keeps that path. What the asset IS decides the node: a
texture, an emoji, an icon or a museum picture is an `image` (a cut-out one defaults
to `fit: "contain"`), an illustration an `svg`, a pattern a `pattern` — a node written
as another of the three is read as the one its asset is; `asset` on anything else, and
a pattern in a layout's picture slot or a `replace_image`, are errors naming the fix.
The ack says which asset words resolved to, the credit when the licence asks one
(Hero Patterns, CC BY), and that a picture drawn past 1.6× its own pixels will look
soft (the 3D emoji are 256 px).

What it holds (3,779 files, 1.4 GB, since 2026-10-13): 1,412 textures at 2K (Poly
Haven, ambientCG — a designer's cut of each: paper, cloth, leather, marble, plaster,
concrete, wood, metal, and a short shelf of ground and stone), 87 patterns (Hero
Patterns, the one source that asks a credit), 1,595 3D emoji (Microsoft Fluent — every
emoji it draws, a person in the default skin tone), 480 3D icons (3dicons' 120 objects
in four finishes: `rocket`, `rocket-clay`, `rocket-gradient`, `rocket-premium`), 125
illustrations (Open Peeps, Open Doodles) and 80 museum pieces (The Met's Islamic art,
each looked at; nothing of the Qur'an, and the few with writing tagged `inscription`).
Words are matched by the
service (`src/assets.ts` there): the most words found, then where — the kind, a title,
a tag — then the fuller title, then the catalogue's own order, which puts the likeliest
first. Two things follow for the model, and the tool says both: a material alone can
name an emoji (`"wood"` is the log emoji; `"wood texture"` is the texture), and a
finish is a word (`"rocket clay"`).

Since 2026-10-14 a row's tags BEGIN with what a brief asks for — an occasion (ramadan,
eid, adha, national day, founding day, wedding, graduation …), a subject (business,
sale, education …), a mood (luxury, minimal, rustic …) and the colours read from its
pixels — hand-picked in the library's working copy (`scripts/uses.py` there), because
the `assets` listing shows the model only a row's first six tags (`_row_line`). A
picture carries an occasion only when it is a sign of it; `inscription`, `alcohol` and
`pork` mark what stays out of a Gulf brief. The tool says the words can be an occasion
or a mood. A texture named with no `w`/`h` fills its frame (`_place` marks it,
`_prepare_spec` sizes it, like a pattern); a cut-out object with no box is still an
error, since drawn frame-wide it would be soft and huge.

A **`pattern`** node — `{type: "pattern", asset | src | svg, color?, opacity?, scale?,
x?, y?, w?, h?}` — is one SVG tile the service repeats over the node's box and hands
on as an image (`prepare.ts`, drawn once with CanvasKit at up to 2 px a design px), so
every export and the editor see a picture. With no box it covers the frame; with no
`color` it takes white or near-black, whichever reads on the frame's fill; with no
`opacity`, 0.12 — it is finish behind the text. Added by an edit it needs `w` and `h`.

**Self-QA.** Every render comes back to the model as an image beside the ack,
with a short rubric — headline dominant, ~8–10% margins, legible text, nothing
overlapping or cut off, exact copy, on-brand — and the instruction to fix anything
off with `edit` (the same design, checked and saved by the service) before
presenting. The image is the service's `preview`: a @1x JPEG of the frame (~50–150
KB) exported beside the render, since a photo-heavy @2x PNG runs several MB and a
PPTX is no image at all. A deck attaches **every** slide's preview (up to 12, each
labelled "Slide N:", within 3 MB), with a rubric that adds consistency across
slides. Against a service without previews it falls back to the render itself when
it is a raster within `read`'s 3 MB. The tool does this rather than a prompt rule: a
"read your render" instruction competing with the tool's own ack gets narrated,
not acted on.

**Decks** are a list of frames — one per slide, all one size:

```jsonc
{ "frames": [ { "size": "slide", "fill": …, "nodes": […],
                "id"?: "cover", "title"?: "Cover", "notes"?: "…", "transition"?: "fade|slide|none" }, … ] }
```

- `format: "pptx"` — one PowerPoint file, a slide per frame. Each slide's speaker
  `notes` and `transition` are written in (the engine's exporter writes neither; the
  service post-processes the file). Text, rects, ellipses and lines stay native and
  editable; **charts and tables are PowerPoint's own** — the builder keeps each one's
  data on its frame, and the export swaps the drawn shapes for a native chart (its
  own chart part and embedded workbook: the data edits in PowerPoint) or a native
  table in the same box (cycls-design `src/native.ts`); right-to-left text keeps its
  side (the exporter's logical alignment is swapped back to PowerPoint's absolute
  one, and the paragraph marked rtl). Gradients, icons, SVG, photos and blurs are
  pictures — one element each, never the whole slide: bleeding plain rects are trimmed
  to the slide, and the slides export unclipped so other bleed hangs off the slide
  and PowerPoint crops it in the show.
- `format: "pdf"` — one page per slide, each the slide's own render (Arabic and web
  fonts exactly as in the PNG), with the slide's words laid over it invisibly — every
  line as the renderer laid it out, in its own embedded font — so they search,
  select and copy; pages are PowerPoint's size (13.333 in wide).
- `format: "png" | "jpg" | "webp"` — a **carousel**: every slide downloads as its own
  image (`?as=images`, `<name>-slide-1.png`, `-slide-2.png`, … in a zip).
- Mixed frame sizes are refused (PowerPoint takes the first slide's size and
  letterboxes the rest).

A slide's `id` names its frame; its title, notes and transition ride on the frame
as plugin data in the `.fig`, so they survive edits, reorders and re-exports, and
`inspect` lists them. What the design is — and, for a deck of layouts, the settings its
added slides are laid out with — is kept in the `.fig` too (see "A design is one file").

**Decks of layouts** are the normal way to make a presentation. The model fills slots;
the service (`cycls-design/src/layouts.js`) lays them out:

```jsonc
{ "deck": { "theme": "editorial", "footer": { "text": "Brewly · Seed 2026" },
    "slides": [ { "layout": "title", "title": "…", "subtitle": "…", "notes": "…" },
                { "layout": "stats", "title": "…", "items": [ { "value": "3×", "label": "…" } ] },
                { "layout": "custom", "nodes": [ … ] } ] } }
```

Fifteen layouts — title, section, agenda, bullets, two-column, image-left / -right,
image (full-bleed), quote, stats, timeline, table, chart, team, closing — plus `custom`
(hand-built nodes). A slide sent without `layout` gets the one its slots name. Every
content slide shares the title place (titles shrink to fit two lines), margins,
footer and page numbers; hero slides (title, section, closing) take the theme's hero
background and the deck logo. Eight themes (`src/themes.js`) or an override object on
a base; with a brand kit and no theme, the SDK builds a brand theme (`_brand_theme`:
the primary as the hero, the accent where it reads on white, the brand fonts,
`brand/logo.*`). Layouts are drawn left-to-right and mirrored whole for a right-to-left
slide: a slide whose words are two-thirds Arabic is right-to-left, two-thirds Latin
left-to-right, and a bilingual slide (an Arabic headline over English bullets) or one of
only numbers follows the deck's `dir` — the model's, else what most of the deck's words
are. The service writes that `dir` into the deck's kept settings, so a slide added or
rebuilt later turns the same way as the rest. The SDK
(`_prepare_deck`) resolves image slots — a slide's `image`, a team member's `photo`,
the deck and footer logos — from workspace paths to bytes, and keeps the deck's
settings (images back to paths, its `look` too) in the file so a later slide matches. Each
frame keeps its layout `source` (image bytes out), which `inspect` shows. A test
renders a compact deck in every theme and fails on any layout-check finding.

**Looks.** A theme is colours and faces only, so every deck — and every document — came out
the same shape whatever its theme ("the same style every time", the user's word,
2026-10-18). `look` (cycls-design `looks.js`) composes the slides or pages: `classic` (as
before, held by the service's golden images), `editorial`, `swiss`, `bold`, `soft`,
`minimal`; a slide's or a block's `style` draws its kind another way. The SDK
(`_settle_look` in `prepare.py`) checks the look and, when there is none, writes in the one
the piece calls for (`_look_for`) and says why in the reply: a theme named for a look gives it
(`_THEME_LOOKS`: editorial, tech-dark → swiss, warm → soft, mono → minimal, bold-gradient →
bold); else what the piece says it is — a document's `kind`, eyebrow, title, subtitle; a deck's
title slide and footer — matched against `_PIECE_LOOKS` (a proposal or pitch → bold, a report
or newsletter → editorial, a guide, CV or invoice → swiss, a brochure or training → soft, a
letter → minimal; English and Arabic words); else a custom theme's base; else a document's
shape (columns or chapter pages → editorial, no cover → swiss); else one picked by the
title's CRC. Never classic unless asked: the first version fell back to classic for
`minimal-light`, `corporate` and the brand kit, and a live proposal on 2026-10-17 came out in
the old shape that way. A custom theme's base ranks below the piece because the skills'
example themes sit on `editorial`. For a deck it lands
in the deck document's `settings` (`settings_of`), so later slides match. For a document it
is written into the kept source on a new render only (`_render_document`, not `kept`): a
document rendered before there were looks has none in its source and stays classic through
its section changes. The tool description and the `deck-design`, `document-design` and
`design-direction` skills teach choosing one per piece.

**Slide actions** change a deck's structure on the saved `.fig`, through the
service's `/apply` like an `edit`: `add_slide {slide, at?}` (or several in one call,
`{slides: [...], at?}`: one change, one `/apply` of several `slide_add` ops),
`update_slide {number, slide}` (or just `notes` / `title` / `transition`), `move_slide
{number, to}`, `duplicate_slide`, `delete_slide` — slides numbered from 1. A new slide is
laid out with the deck's settings; after any change the slides are re-placed and their page
numbers follow (`relayoutDeck`). What comes back to the model: added slides as their layout
check, with a picture only of a slide it still flags; a rebuilt slide as its picture; a
move, a copy or a deletion, neither. The result replays in an open editor or refreshes an open viewer
(`design_command`), and opens nothing: a deck that isn't open stays closed. It used to
send `open_canvas` as well, which pulled the canvas back to the deck and put another file
card in the chat on every slide of a long deck. Changes to one design are
serialized (`design/deck.py` `lock`): the model calls tools in parallel, and two slide
actions in one turn each read the same `.fig` — the later write dropped the other's
change until they queued. The deck viewer's own changes — drag-to-reorder, duplicate,
delete, a slide added, a slide's notes — go through `POST /deck/<deck>` and the same
code (`deck.apply_ops(…, by="user")`: what they replace is kept as the person's
version, "Before a slide change: add a slide", not as an agent edit).

## Pages

A design's **pages** are its variants — a post, a story and a banner of one campaign; a
light and a dark version — in one `.fig`. They are the engine's own pages (the editor's
Pages panel), and Cycls works on **one page at a time**, named by its name:

- **Making them.** `render {spec: {pages: [{name, size, fill, nodes}, …]}}` makes one
  design of several pages (`_prepare_pages`: each prepared as a design of its own — its
  own size, a carousel's frames one size); an `edit` adds, copies, renames or removes
  one with the `page_add {name, spec}` / `page_duplicate` / `page_rename` /
  `page_delete` ops; or the person adds one in the editor. A deck of layouts is not a
  page — it is a design of its own.
- **The agent.** `inspect {name, page?}` and `edit {name, page?, ops}` are about one
  page (the first when none is named); a design of several lists them in every
  outline. A render of several pages comes back with every page to look at, each
  labelled, and a layout check whose findings name their page. "Add selection" says
  which page the person is on (`[Selected in x.fig page "Story" › …]`).
- **The files.** One `<name>.fig`; each page downloads on its own.
- **The routes.** `?as=slides|pptx|pdf|images|png` take `&page=<name>` — the first page
  without it — cached per page beside the design's other renders (a save drops them
  all); the slides manifest carries `pages: [{name, frames}]` and `page`. A named
  page's download is `<name>-<page>.<ext>`. `POST /design/export {path, format, page?}`
  writes the page's own file (`<name>-<page>.<fmt>`, over nothing). A page that is gone is a 404.
- **The canvas.** The editor says which pages a design has and the one in view (`pages`,
  below); a design opens on the page it was left on (this browser's `localStorage`).
  **Preview** is of the page in view, with the pages as tabs when there are several —
  a tab shows that page and takes the editor to it, so Edit comes back on the same
  page; a page of several frames is its slides, an empty one says so. ⋮ › Download PNG /
  PDF, Export in the editor's menus and a shared design's downloads are all of the page
  in view; a shared design shows its pages the same way.
- **An agent's edit, live.** The `design_command` event carries `page` — the page the
  edit is made on — and the editor shows that page before replaying it. An edit that
  changes the pages themselves is not replayed: the event says `reload`, and the editor
  re-opens the saved file on the page the edit ended on.

## Documents

A **document** is what is read on paper-sized pages and handed over as a PDF: a report,
a proposal, a white paper, a guide, a brochure, a CV. It differs from everything else
the tool makes in one way: nothing is placed. The agent writes **content, in order**, and
the pages make themselves.

- **Making one.** `render {spec: {document: {title, sections: [{title, blocks: […]}],
  …}}}`. A block is `{<kind>: …}` — `lead`, `p` (or a bare string; `**bold**`,
  `*italic*`, `[links](…)`), `h2`, `h3`, `bullets`, `numbered`, `callout`, `quote`,
  `stats`, `chart`, `table`, `image`, `columns`, `cards`, `pairs`, `note`, `nodes` (a
  hand-built area), `break`. `size` is the paper (`a4` by default, `letter`, `a5`,
  `landscape`), `cover.style` is `full`, `band`, `minimal`, `split` (the title on a dark
  panel beside a full-height photo) or `type` (the whole page in the accent), `openers`
  is `plain`, `band` (each section opens on a band of the dark colour) or `page` (a
  chapter page of its own: number, title, the section's `summary`), `columns` is 1 or 2
  (the text in two columns, evened out, with what is wide spanning them), `pages` are hand-built
  full pages, `back` a closing page. The service (cycls-design `document.js` + `flow.js`)
  designs and paginates it: text runs from page to page, a heading never ends a page, a
  figure that doesn't fit waits for the next page while the text after it moves up, a
  long table goes on under its header, and the contents page, running header and page
  numbers are added. Arabic content is laid out right-to-left.
- **The look.** Open, by the user's choice: a theme named in the spec (or one with its
  accent or fonts overridden) stands; with none, the workspace **brand kit** is the
  theme and `brand/logo.*` the logo (`_prepare_document`, as a deck); with no kit, the
  tool description tells the agent to pick a theme that fits the subject. The page's
  composition is the `look` (see "Looks" above), its theme's when none is given.
- **`_prepare_document`.** Reads every image from the workspace wherever it sits — the
  cover's, the logo, an `image` block's (also inside `columns`), a `nodes` area's and a
  hand-built page's — into slots that carry the image's own size (`w`, `h`: the page
  sizes a figure from its shape). `"stock": "<query>"` works as everywhere else.
- **The file.** `<name>.fig` — its pages, editable — keeps `kind: "document"` and
  `document`: the source as the agent wrote it (paths, not image bytes). The PDF is what
  the person downloads (`?as=pdf`), made from the `.fig` as it is.
- **Changing one.** A small fix on one page — a word, a colour — is an ordinary `edit`
  (ops with `frame`: the page, from 0). Anything that changes the length is made on the
  document itself — **`update_section {name, number, section}`** (just the keys that
  change: `{blocks}` rewrites it, `{title}` renames it), **`add_section {name, section,
  at?}`** (or several, laid out once: `sections: [...]`), **`move_section {name, number, to}`**, **`delete_section {name, number}`**,
  **`update_document {name, document}`** (its title, theme, cover… — `null` removes a
  key): the SDK changes the kept source (`_exec_document`) and renders it again in place,
  so the model sends the part that changes, not the whole document; `inspect` lists the
  sections by number. Nothing is saved unless the render succeeds. Or the whole
  `render` again with **`replace: true`**: the same name, the earlier `.fig` kept as a
  version (History restores it), and what is open follows: a `design_command` with
  `reload` (an open editor re-opens the file, the viewer fetches its pages), and no
  `open_canvas`: a design opens when it is made, not on each change. Without `replace`,
  the same name makes `<name>-2`, as any render does. A page edited by hand does not
  re-flow the pages after it; the tool's reply says so.
- **Arguments as text.** Some models hand a large nested argument over as a JSON string;
  `spec`, `ops` and `slide` given that way are read as the object (seen on prod with a
  document's spec — it used to cost a refused call).
- **Hand edits are not laid out over.** A document's pages are made from its source, so
  a re-render (`replace`, or any section action) would drop what was changed on them
  since — by hand in the editor, or by an `edit`. A copy of the `.fig` as it was rendered
  is kept in `.cache/design/<hash>.rendered.fig` (its pages' hashes beside it, `.rendered.json`,
  what the model has seen). Before a re-render the tool compares: the same bytes
  → render. Different → the two saves are outlined with every text whole (`/inspect
  {full}`) and compared (`_edits_since_render`, `_page_changes`): a text's new wording
  (shown from where it parts from the old), the nodes moved or restyled, the ones added or
  removed, page by page. The tool then **does not render** and says so; the model folds
  the wording into what it sends, tells the user what can't be kept, and repeats with
  `discard_edits: true` — the edited pages are kept as a version either way. A save that
  changed nothing (the editor writing the file again) is not an edit; one whose pages
  can't be compared still holds, without the details; a document with no kept copy has
  nothing to compare with and renders as before.
- **No cover.** `"cover": false` for a one-page CV, a letter, an invoice, a brief: a
  title block heads page 1 (`kind`, `title`, `subtitle`, `meta`), sections run on under
  compact headings, a single page has no page number, and a few lines too many for the
  page are set a little tighter to fit (cycls-design `document.js` / `flow.js`).
  `"max_pages": N` makes it fit N pages by setting its type smaller, down to 85% — or
  says how much too long it is; an `h2` / `h3` takes `aside` at the end of its line (a
  role's dates); a key a block doesn't read comes back as a note. These exist because a
  real agent's first one-page CV took five renders: it wrote dates in a key nothing read,
  then cut content four times to get back to one page.
- **Richer content.** A `p` takes `aside` (a note in the margin); `[^key]` cites the
  document's `footnotes: {key: text}` (numbered, set at the section's end); `numbering:
  true` numbers figures and tables, and `figures: true` lists them with their pages
  after the contents; the text can be set in 2 or 3 `columns`; links are links in the
  PDF, which carries the document's title, author, subtitle and language (`lang`, or
  known to be Arabic) as its own — a reader's window, a search and a screen reader go
  by them, and with no cover the title was the first section's. Arabic in a PDF is
  found and copied as written (it was not: Chrome, Edge and Firefox each read خلال as
  "خالل" and scattered tashkeel, so no search found a word with لا in it — the
  service now draws a right-to-left run as shapes and sets its letters over it
  unseen; its README, "Arabic and Hebrew are written twice"). Still off: a mark that
  ends a word is put one place along by a reader. A chart or a table can
  read a workspace spreadsheet instead of carrying its data — `"chart": {kind, "from":
  "data/sales.csv", x?, y?: [columns]}`, `"table": {"from": "data/sales.csv", columns?,
  limit?}` (`_sheet` / `_block_data`: `.csv`, `.tsv`, and `.xlsx` when the agent's image
  has openpyxl; the kept source names the file, so a re-render reads it again).
- **From an existing PDF.** `extract {path, name?}` takes a PDF apart to be redesigned
  (`_pdf_parts`, poppler's `pdftotext` and `pdfimages`): its text page by page (capped —
  the Read tool shows the rest) and its pictures — photographs and figures of 200 px or
  more, each once — saved into `<name>-assets/` beside the PDF (or where `name` says). The model then writes it as a
  document that uses them. What real PDFs taught it (a two-column paper, a tax form, an
  Arabic declaration made in Word, a scan):
  - **Reading order.** The words are read in reading order. "As laid out" set a
    two-column page's columns side by side on every line and spent most of a page's
    allowance on the gap. A **table**, though, only stays in rows as laid out — so a
    page's tables are found in that reading (`_laid_out_tables`: runs of lines three or
    more cells apart, two of them figures) and added under the page, cells joined by ` | `.
  - **Drawn figures.** A chart or diagram drawn in the PDF is not a picture in it (the
    paper had none to take). `extract {path, page: N}` draws that page for the model to
    look at; with `area: [left, top, width, height]` (parts of the page, 0 to 1) the
    figure is cut out at 200 to the inch, saved as `<name>-assets/figure-<n>.png` and
    shown back to be checked (`_pdf_page`, `pdftoppm`).
  - **Text that can't be trusted.** Arabic saved as the glyphs it was drawn with
    (presentation forms) is put back into letters, the reader's direction marks are
    dropped, and the reply says the wording must be taken from the pages themselves —
    letters come out doubled and lines out of order in such files.
  - **A scan** is said to be one, and its page images are not offered as pictures to
    reuse; its pages are read with `extract {path, page: N}`.
  - **A reply's worth at a time.** The harness files any tool reply of 20,000 characters
    or more and shows the model its first lines (`spill.SPILL_AT`). `extract` allowed
    60,000 — so a real agent redesigning a 12-page paper got a 600-character preview and
    read the file back with five shell commands. A reply now holds about 16,000
    characters of the PDF (three pages of a dense paper) and says how to read on:
    `extract {path, pages: "4-12"}`. Reading on takes text and tables only; the pictures
    were taken the first time.
- **QA.** Every page comes back to the model, with the layout check — text sized for
  paper, not a slide — and the service's notes in words: a block taller than a page, a
  page a section left nearly empty. Up to twelve pages come as a preview each. Past
  twelve the tool asks the service for contact sheets (`design.render(…, sheets=True)`):
  the first four pages to read, and every other page small, twelve to a JPEG, each over
  its number — so a 33-page report is seen whole (it was shown its first twelve pages and
  nothing after), for less than twelve previews cost, and renders a quarter faster.
- **Rendered again, it is looked at where it changed.** After a section was rewritten the
  model was shown every page again, though it had looked at all but one or two a moment
  before. The service answers a fingerprint a page (`Rendered.hashes`), kept in the deck
  document (`hashes`); a re-render — a section action, `replace` — sends them back
  (`design.render(…, known=…)`) and gets previews of the pages that differ only
  (`preview_of`). The reply says which changed and that the others are as last seen, or
  that nothing changed. A page that only moved down by one is not a changed page; a new
  theme changes them all and is looked at whole. On a 10-page report, one section
  rewritten came back as one page (145 KB of images where there were 1,287).
- **Arabic.** A document in Arabic is laid out from the right by the service. Three
  things it does that the agent need not: a phone number, an IBAN's digits or a
  reference like `2026-0412` inside Arabic text is kept reading left to right (the
  direction rules alone drew `0000 000 5 966+`); the items of a contact line stay in the
  order they were given; and a bullet or a table cell that opens with a Latin word
  (`Figma و…`) still reads from the right. The PDF's text copies whole — two letters
  drawn as one glyph are both there — and without the direction marks.
- **The canvas.** Its preview is the **page viewer** — the deck viewer, told
  `kind: "document"` by the slides manifest (the file's own record): "Pages", **PDF first**
  in Download, and no moving, duplicating or deleting a page (its number and the contents
  would be wrong). Edit opens the pages in the design editor, as for a deck.
- **The PDF.** Real text in its own embedded fonts, A4 (or the paper asked for), a few
  KB a text page, an outline of the sections, a contents page whose rows are links.
  `?as=pdf` writes it from the `.fig`, so it is what was last saved.

## A PowerPoint deck brought in

Asked to change a deck someone uploaded, the agent had no way to: `read` gives a .pptx's
text, the Design tool opened none, and the pptx skill's python-pptx scripts could not be
checked by eye — the `render_file` tool they look with was never built — so a turn wrote a
script, ran it, could not see the result and wrote another, each a little different and so
past the harness's repeated-call guard. The service has read a .pptx into a design since
2026-10-27 (cycls-design `POST /import`: every slide a frame, drawn as PowerPoint draws it,
each shape named after its PowerPoint shape); `import {path, name?}` is the tool's door to it
(`design/powerpoint.py`).

- **One design, written whole.** The service brings in up to 60 slides a call, fewer when
  they hold many shapes, and says where the rest start (`next`). The parts are asked for
  in `_import_deck`, never by the model: each later one goes with the design so far, without
  previews, and the `.fig` is written only once the whole deck is in — a deck that fails
  half-way leaves nothing to be mistaken for it. A deck still unfinished after eight parts,
  or whose pictures would fill a request (the service takes 30 MB, the .pptx and the design
  so far both base64 in it), is refused, and so is one over 22 MB to begin with.
- **Where.** Named after the file (`attachments/Q3 pitch.pptx` → `Q3 pitch.fig`), in the
  folder the person has open, like a render — not beside the upload; `name` says otherwise.
  A name taken gets a fresh one (`-2`).
- **Once.** The file's sha256 goes in the design's record (`keep.imported: {source, sha256}`,
  beside what the service adds: its slide count, its size in EMU, which open font stands
  for which of its own) and in the workspace's `.cache/design/imports.json`. The same file
  imported again points at its design and makes nothing; two imports of it at once (the
  model calls tools in parallel) are one, under the file's lock. `replace: true` brings it in
  again over its design, the earlier version kept in its history.
- **What the model is told.** That the design is the deck from now on: change it with `edit`
  by the names `inspect` lists and with the slide actions (`add_slide` lays a new slide out
  in the deck's own colours and fonts — the service keeps them as the deck's `look`); a
  slide is rebuilt with `update_slide {slide}` only when the person wants it redesigned. What
  didn't come in (the service's `report`: animations, some effects, a font that isn't open)
  is said once, in a line. Its slides come back to look at (the first twelve whole, or four
  and the rest on contact sheets), not to be checked against our layout rules: the service's
  layout check leaves an imported slide alone.
- **Back into their own file.** The file as it came in is kept at
  `.cache/design/decks/<sha256>.pptx`, out of reach of the person moving or deleting their
  upload. A PowerPoint export of the design — the `export` action, the canvas's download —
  sends it along (`powerpoint.original_for`: found by the sha256 the design's own record
  keeps, so a renamed or copied design finds it too; a workspace that never imported a deck
  asks the service nothing), and gets back that file with the changes written in: new words,
  paragraphs or shapes taken out, speaker notes, slides moved, copied, deleted; every other
  slide byte for byte (cycls-design README, "Back into the person's own file"). A slide whose
  change can't be written into its own XML — a node restyled, moved or added, a slide made in
  Design — is made anew from the design inside their file, the rest still theirs; what is made
  anew names the deck's own fonts. The service's `written` says which slides (`remade`, and
  why), and `export` tells the model (`written_said`). What no slide made anew helps (slides
  moved in a deck with sections, a deck of another size) writes the whole deck anew, as before;
  so does the original with the design over one request's 30 MB.
- **A refusal is final.** Every error says that nothing was saved and, where it is so, that
  importing again won't change it — a .ppt (asked to be saved as .pptx), a file the service
  can't read, a deck too large (a copy with compressed pictures comes in).
- **The attachment says so.** With Design offered, an attached deck is introduced as one
  (`harness/main.py` `_ingest`): its text below, and the `import` call that changes it — also
  when its text couldn't be read.
- **A Figma design is the same action.** `import` of a `.figma.zip` (`figma.py`; a Figma
  connector writes it — the SDK knows only the file) sends it whole to `/import {figma}`,
  which builds the design from Figma's REST data, not from a picture of it. Once by sha256,
  like a deck; the reply relays the service's report as kinds and counts, never the file's
  own layer names. A bundle in `.cache/figma/` is a connector's hand-over file and is removed
  once imported; one the person keeps elsewhere stays. The `.fig` is theirs. The model gets
  previews and, through `inspect`, layer names and text; never the raw JSON from this action.
  It needs a design service with `/import {figma}`: deploy that before an SDK with this.
  Tests: `tests/agent/design_import_test.py`.

## Two smaller things

- **A renamed design is its file moved.** `PATCH /files/<x>.fig` moves the `.fig`, its
  history and its comments; there is nothing beside it to follow (a file with a name
  like it is someone's own).
- **A deploy of the service is not a failed design.** For a few minutes after
  cycls-design is deployed its instances are swapped under the requests in flight: a
  connection is dropped with no answer ("Server disconnected…"), or refused, or the
  platform's front end answers 502 / 503 for a service that isn't there yet. The client
  (`design/client.py` `_post`) makes such a request again — after 1 s, then 3 s — and
  only then calls the service unreachable. The service keeps no state, so a request made
  twice changes nothing. Not tried again: a timeout (a render that takes too long would
  take as long again) and anything the service itself answered.
- **A stale token is asked again.** In a tab left in the background the browser
  throttles Clerk's token refresh, and the first request on coming back was a bare
  "HTTP 401". `fetchAuthed` (client `use-auth-headers.ts`, used by `useApi` and the chat
  send) asks once more with a token fetched afresh (`getToken({skipCache: true})`).

## Two channels + the canvas

`_exec_design` (`_agent/design/run.py`) saves the render as `<name>.fig` — what it is
kept in it — then returns the two-channel result the loop already understands: the
model reads a short ack (plus the render itself, for self-QA), and the client gets an
`open_canvas` event for the `.fig` (the same event the Canvas tool and browser
screenshots use).

A design opens when it is made. A change to it (an `edit`, a slide action, a document
section, a render with `replace`) sends `design_command` only: it lands live where the
design is open and opens nothing that isn't. A name that is taken makes `<name>-2`;
`replace: true` renders the design again in place, its earlier version kept in its
history, so another round of the same design (the person's feedback, a redo) is the same
file and never a `-v2` copy. On 2026-10-25 one teaser went teaser → teaser-2 → teaser-v2
→ teaser-v3 over three rounds, and each slide added to the last pulled the canvas back to it.

**A design's tab** opens as its preview; **Edit | Preview** in its header swaps in the
design editor (loaded the first time it is wanted, then kept under the preview). A
design the agent opens or edits during its turn is `live`: the tab is the editor while
the turn runs, and the preview when it ends — unless the person clicked into the editor
meanwhile. The header says what it is ("· Deck · 8 slides", from the manifest's `kind`
and count), and ⋮ downloads a deck as PDF, PowerPoint or images, a single design as PNG
or PDF, and the design file itself last.

**A deck previews in the deck viewer** (`DeckView`, `client/src/components/deck-view.tsx`): a
filmstrip beside the current slide and its speaker notes, or a grid of every slide;
**Present**; **Download** — the whole deck as PowerPoint or PDF, or every slide as a
PNG in one zip (`<name>-slide-<n>.png`; listed first for a carousel, which is posted
as images), exported on demand. The owner also shapes the deck here, without the editor or the agent:
drag a card in the grid to move it, **Duplicate**, **Delete**, **Add slide** (`+` in
the toolbar: after the slide in view; "Add slide after" in a card's menu) and the
**speaker notes**, written in the box under the stage and saved on leaving it (Escape
leaves them as they were; the keys that page the deck stay in the box). An added slide
is one to start from, made the way the deck's own are (`_new_slide_op`): a deck of
layouts — its file keeps the deck's settings — gets a `bullets` slide in the deck's
theme, titled "New slide" in the person's language; a hand-built deck has no theme
to follow, so it gets a blank slide the colour of the slide before it, its title in
a colour that shows on it. A document's pages are not changed one by one (they are
numbered, and listed in its contents), and a shared deck is read-only: neither has
these. Its content is
the slide manifest from `GET /files/<x>.fig?as=slides` — the server asks the service's
`/slides` for every slide as a JPEG (its long side fitted to ~1920 px) plus its name /
title / notes / transition and the file's record, and caches the manifest in
`.cache/design/` keyed by the `.fig`'s path + mtime + size, so an edit is a fresh render —
made ready in the background after each save (`refresh.py`), and one render however many
ask for it at once. `?as=pptx` / `?as=pdf` / `?as=images` (the zip) / `?as=png` (the first
frame) export the same way; a file share of the `.fig` serves them all, so a shared deck
presents. An agent `edit` of the deck while the viewer (not the editor)
is open refetches the manifest.

**A design where there is no editor** — a shared page, an examples card, a deployment
without `DESIGN_EDITOR_URL` — shows as what it looks like. The canvas fetches the
`.fig`'s slide manifest (`?as=slides`) instead of its bytes (`useFileContent`'s
`designAsPictures`): one frame is a picture with **Download image** (`?as=png`), several
are the read-only deck viewer. With the design service down it is the download card. `.fig` files are
kind `design` in the Files panel, shown by name (no `.fig`) on a design tile, so they open
rather than download on click.

**Present mode** (`present-mode.tsx`) is a portal on `document.body` that asks for
real fullscreen: one slide at a time, each entering with its own transition (fade /
slide / none), click or ←/→/Space/PageUp/PageDown/Home/End to move, **N** notes,
**G** grid, **P** a presenter window (current + next slide, notes, a timer — a React
root rendered into the popup from the presenting page, so its buttons drive the deck).
It takes every key in the capture phase, so chat's global Escape — which closes the
whole canvas — never sees the Escape that ends a presentation. (The same rule for
everything else that opens over the canvas — menus, popovers, the version history,
the save-a-copy and conflict dialogs: `hooks/use-escape.ts`. An open layer registers
with `useEscape` and the newest takes the key; chat's own Escape, `useEscapeFallback`,
acts only when no layer and no field did.) ←, ↑, PageUp and Backspace all step back —
from the end screen, to the last slide. Office presentations
(`SlidesView`) present the same way.

**Live polls.** A `poll` slide (`{layout: "poll", question, options}`, 2–6 options)
draws the question, each option over an empty track and a join card — what every
export shows. The service keeps the poll on the frame (plugin data `cycls.poll`: the
question and options, where each track and the join card are — mirrored on an Arabic
slide, whose bars fill from the right — and the colours), `/slides` returns it, and
the manifest carries `polls[i]`. When the deck's owner presents it:

- the slide opens its poll (`POST /polls {deck, slide, question, options}` — a fresh
  session), `poll-overlay.tsx` polls `GET /polls/results` every 1.5 s and fills the
  slide's own tracks (an SVG over the slide in its coordinates, `object-contain` like
  the image, so they line up), with each option's share and count and the total; the
  presenter window lists the counts; **R** restarts it; leaving the slide closes it;
- the join card shows a QR of the deck's **public share link** with `?vote=1` — an
  existing public share of the deck, or, the first time, a button that makes one (no
  link is made without that click);
- a phone on that link gets `AudienceView` (`audience-view.tsx`, anonymous): it
  follows whatever poll is open (`GET /share/<user>/<token>/poll`, every 2 s), votes
  once (`POST …/poll/vote {session, option, voter}` — a random voter id the phone
  keeps), then shows the room's results.

The server runs on several instances, so nothing is pushed or held in memory: each
vote is its own record in the owner's store (`polls/<deck key>/<session>/v/<voter>`),
written create-only — a second vote from the same voter is a 409 — and the tally is
one listing of a session's votes, cached for a second. Votes are throttled per address
(`POLL_VOTES_PER_MINUTE`, per instance); the share's audience check applies, and a
link that isn't a deck has no poll. A shared deck presents its poll slides as drawn
— only the owner runs polls.

## Editing — the in-canvas editor

Generation is half of it. When `DESIGN_EDITOR_URL` is set, a `.fig` on the canvas
opens the **editor embedded in an iframe** (`DesignEditorView`), so the
human edits the exact design the agent rendered. The editor is a static app on its
**own origin** (a patched editor build, loaded with `?embed=cycls`); the SDK
ships only the small React embed component and threads the `design_editor_url`
config value to it. Two directions meet at the shared `<name>.fig`:

- **Human edits** — the canvas fetches the `.fig` bytes, posts them into the editor
  (`load`), and writes the editor's saved bytes back to the workspace
  (`PUT /files`) after each change. Runs entirely in the browser (CanvasKit/WASM) —
  no service call. The agent picks up the human's edits on its next turn. One editor
  edits **one design** — see "One design, in the workspace" below.
- **Agent edits** — the `edit` action first runs the script on the saved
  `<name>.fig` through the service's `POST /apply` (the same engine
  plugin API, headless). A script that throws — a node it looks up isn't there —
  is the model's error, verbatim, and nothing changes; a success is written back
  to the `.fig` (its preview made ready, `design/refresh`), whether or not an
  editor is open. Only then does the `design_command` UI event go out: the FE
  relays the script over `postMessage` to the open editor, which *replays* it on
  the live canvas the human is watching (the Super cursor). If that replay fails
  in the browser, the bridge posts `commandError` and the host re-opens the editor
  on the saved file (a fresh fetch — the canvas's copy may predate the edit), so
  a stale document can never auto-save over the agent's change. This replaced a
  fire-and-forget path where a throwing script failed silently in the browser
  (surfacing only as a misleading "Couldn't save" pill), a closed editor dropped
  the edit entirely, and the model said "done" either way. Use `edit` to tweak a
  design ("bigger headline", "make the button green"); use `render` / `script` to
  *create* one.

```
Tool `edit` ──▶ {_ui:{action:"design_command", path, script}}
   │             (two-channel; no render-service call)
   ▼
chat.tsx ──▶ CustomEvent("cycls:design-command") ──▶ DesignEditorView
                                                        │  postMessage
                                                        ▼  (target/source:"cycls-editor")
                              editor iframe (own origin, ?embed=cycls)
                                 load .fig in  ·  apply script live  ·  save .fig back
                                                        │  PUT /files
                                                        ▼
                                         <name>.fig (workspace)
                                                        │  design/refresh (debounced)
                                                        ▼  POST /slides {fig, fit}
                                         its preview, cached in .cache/design/
```

Nothing is written beside the `.fig` (it used to keep its image, slides and PDF beside it,
re-exported on every save): a person downloads what they need from the canvas, made from
the file as it is, and the agent `export`s a copy when it needs a file to send.

### One design, in the workspace

The editor is a Cycls surface, not a standalone app: it edits the one design the
Cycls tab opened, and everything it makes lands in the workspace.

- **One document per editor.** The bridge binds the document it loads (`host.ts`),
  and every save, export, copy and agent command acts on that one — never on "the
  active tab". The standalone editor's tab bar and Home screen are gone; a second
  `load` replaces the document. Before this, the editor's own "+", File › New or
  Open, or closing its only tab made the next auto-save write *that* document over
  the workspace file.
- **Its pages.** `load` may name the `page` to open on; the editor reports `pages
  {doc, page, pages}` whenever its pages or the one in view change, and shows one on
  `page {name}` (feature `"pages"`). It gives every page a name of its own — Cycls and
  the agent name pages — and a page shown for the first time is fitted to the editor.
- **Saves are confirmed.** Protocol 2: each `load` carries a `doc` tag; the editor's
  `saved {doc, id}` is written to the tab's path and answered with `written {id, ok}`,
  after which the document counts as saved (no dirty dot, no "Leave site?"). A save
  tagged with an older load, or from a file being deleted, is refused. Ctrl+S /
  File › Save save at once; otherwise 1.2 s after an edit stops. An editor from
  before protocol 2 still works: its saves count as done once posted.
- **New design** — the canvas `+` (with size presets: square, portrait, story,
  slide, X post, A4 poster), the Files panel's menu, or File › New design in the
  editor (`newDesign {size}` → the current frame's size). `POST /design/new` renders
  one blank frame through the service and writes `<name>.fig` in the folder in view,
  like a render — the agent edits it by name.
  It opens in its own Cycls tab. (Ctrl/⌘+N rarely reaches the page: browsers keep it.)
- **Exports and copies go to the workspace.** The editor's exports (File › Export
  selection, the Export panel, Ctrl+Shift+E — PNG, JPG, WebP, SVG, PDF) come to
  Cycls as `export {files}`, one file each, written beside the design as
  `<design>-<export name>` with `PUT /files?dedupe=1`: never over an existing file.
  "Save a copy…" asks for a name and writes a new `.fig` beside
  it, then opens it. No downloads or file pickers from inside the editor.
- **Edit | Preview.** A design open in the canvas has one switch in its header
  (`EditPreviewSwitch`, `deck-view.tsx`): **Edit** is the editor; **Preview** is what the
  design looks like without the editor around it — its picture, or for several frames
  the slides (filmstrip, grid, notes, Present, downloads). Preview saves what's unsaved
  first, then reads the slide manifest (`?as=slides`); the editor stays mounted
  underneath, hidden and inert, so Edit is back at once with nothing reloaded, and an
  agent edit made meanwhile shows in the preview. A design opens on Preview, and the
  editor is loaded the first time Edit is pressed — or the agent works on it (`live`).
- **A PDF is made by Cycls.** The editor's own PDF is SVG → jsPDF with no fonts
  embedded, so Arabic and web fonts come out wrong; the design service's is each page's
  own render with a text layer. So File › Export selection › **PDF** (and **Export PDF**
  in the docked pane's menu) sends `exportAs {doc, format}`: the host flushes the
  editor and calls `POST /design/export {path, format: "pdf" | "png"}`, which exports
  the saved file through the service and writes it beside the design under a free name,
  and a toast offers to open it. The canvas ⋮ menu of a design downloads a deck as **PDF**,
  **PowerPoint** or **images**, a single design as **PNG** or **PDF**, and the `.fig` last
  (`?as=…`, after a flush); the no-editor view has its downloads too.
- **Brand kit.** With each `load`, Cycls sends `GET /brand` — the named colours of
  `brand/brand.yaml` (primary, secondary, accent, background, text, neutral; only
  those it names) and its heading/body fonts. The editor adds them as a **Brand**
  variable collection and loads the fonts, so a person editing by hand uses the same
  brand as the agent. Created when missing, and set only when the brand changed since
  the last sync (recorded on the first frame: a `.fig` keeps neither a variable's
  description nor a page's plugin data), so a colour changed by hand stands.
- **Full screen.** The button beside a design's ⋮ puts the editor's own box full
  screen: the same iframe, so nothing reloads and saves go on. The design is fitted to
  the bigger box: when the editor's box changes size by more than 15% (full screen, the
  canvas expanded over the chat) the host posts `fit`, and the editor fits the design
  again unless the person has zoomed or panned since the last fit (an editor that
  lists the `fit` feature; before it the design stayed small in a corner). A fit is
  to what the editor's own bars leave of the canvas: the editor fits a page to the
  whole canvas with a margin that shrinks as it zooms out, and its toolbar floats
  over the foot of it — in a docked pane (its narrow layout, with a drawer under the
  toolbar) a page as tall as paper ended beneath them (the bridge's `fitPage`). **Esc leaves
  it**, as on any full-screen page, and an Exit button stays at the top middle the whole
  time — named for the first moments, then a small icon. (It was built with a keyboard
  lock that kept Esc for the editor — hold it to leave — and a button that hid after
  2.5 s behind a thin hover strip: in practice there was no way out.) Toasts show inside it (`data-toasts`), and a
  new design, a copy or an export's Open leaves full screen first, since each opens
  another canvas tab.
- **Switching, closing, renaming, deleting.** A design tab switched away from or
  closed stays mounted, hidden, until its editor has flushed (`flush` → `flushed`, or
  5 s); closing the last tab, hiding the canvas and Close all flush first (up to
  1.5 s), since the canvas goes with them. A renamed or moved file flushes,
  then its tabs follow it; a deleted one stops writing first (a late save would bring
  it back), then its tabs close. Light/dark follows Cycls live (`theme`).
- **No save overwrites what it didn't see** (`cycls/_agent/design/store.py`). A
  design's version is the first 16 hex of the sha256 of its bytes; `GET /files`
  serves a `.fig` with it (`X-Version`, from the bytes served), and every load reads
  it (`host.fetchVersioned`). A save names it (`PUT ?base=`) and gets the new one
  back; a save over a newer file is refused — 412 with the version now, nothing
  written. Every `.fig` write goes through `write_fig` — the editor's saves, the
  agent's `edit` and slide actions (which compare too: a save made while the service
  worked means the edit is applied again, to that save, once), a restore — under a
  short per-file lock, never `deck.lock` (held across the service call, minutes).
  - **An agent edit** is saved on the server first, so a save the editor posted before
    replaying it is expected to be refused: `design_command` carries the edit's
    version, the edits replay one at a time (the next after `applied`), and on
    `applied` the base moves to the edit's version and the refused work is flushed
    again. None is sent before the editor says `loaded` — one that arrived while it
    was loading used to get `commandError: no document is open`, and a second load:
    an edit made before the editor's `ready` is in the file it is about to read;
    of those that arrive while it loads, the one whose version the load read (and
    every one before it) is in the document already, and the rest replay.
  - **Anything else** — another tab, another person, a script — after 3 s (the
    agent's event travels apart from the save's answer) asks: **Load the latest**,
    **Keep mine** (`?force=1`: written over, the other kept as a version), or **Save
    mine as a copy**. Nothing is written while the dialog is open.
  - Known limit: each instance's gcsfuse metadata cache (60 s) is a window between
    instances no file-level check closes. Session affinity was to keep a person on one,
    and doesn't: on 2026-10-25 one person's saves landed on three instances within
    minutes. A file another instance has just rewritten reads as a stale handle
    (Errno 116) for a second or so; 43 saves in a week failed with a 500 on it.
    `read_fig` reads again after 1 s and 2 s, and the editor retries a failed save
    (after 2 s, then 4, 8, up to 30) until one lands; it used to say "will retry" and
    wait for the next change.
- **Version history** (`cycls/_agent/versions.py`). What a write replaces is kept:
  `.versions/<path>/<id>` and one `index.json` (`{id, at, by, reason, intent?, size}`).
  Autosaves keep one per five minutes per file (an editing session's start, then its
  progress); an agent edit, a restore and a keep-mine always keep one; 50 per file,
  30 days. ⋮ › **Version history** lists them by what replaced each ("Before an agent
  edit: move slide 4"); **Restore** saves an open editor first, restores (keeping
  what it replaces — a restore is undone by restoring) and reopens it; **Open as
  copy** makes it a new design. **Preview** shows a version before it is restored: a
  row says only when it was replaced and by whom, which does not tell two saves
  apart, so its picture — the first slide or page, 640 px wide, made by the service
  from the version's own bytes when asked for — opens in the row, over its Restore
  (kept while the panel is open; a version never changes, so the browser may keep it
  too). Routes: `GET /versions/<path>` (`?id=` one's bytes, `?id=…&as=png` its
  picture), `POST /versions/<path>?restore=<id>`. `.versions` is managed by cycls: refused by
  the files routes and the agent's tools, masked in the bash sandbox; a rename
  carries a file's history (copied, where the mount can't rename a directory — gcsfuse;
  a history that can't follow is logged and never fails the rename), a purged trash
  entry ends it. A bash `cp` over a `.fig`
  bypasses it.
- **Add selection.** The editor reports what's selected (`selection {doc, frame,
  nodes:[{name, type, text?}]}`, by name — ids change on save), and the composer
  offers **Add selection** while that design is the visible canvas tab. The chip goes
  with the message (its editor saving first, so the agent reads what the person
  sees): the request's `selection` becomes one "[Selected in designs/x.fig › slide:
  headline (TEXT) "…", …]" block the model reads, stored on the message, which the
  chat shows as a chip instead. Nothing is sent without the button.
- **Arabic.** With Cycls in Arabic the editor's menus and panels are in Arabic
  (`?lang=ar`, then `locale` on every load and on a change; the translation is
  `editor/patches/locales/ar`). The layout stays left to right — the canvas, rulers
  and panels where a designer expects them — and each Arabic label reads right to
  left inside it (`unicode-bidi: plaintext`).
- **What's gone.** The AI chat and its provider keys (Cycls has its own agent), the
  settings dialog, the probe of a local MCP server on every load, the Share button
  and room links (working together is Cycls's to start — below), the S3 storage
  workspace and sync, the library manager, crash-recovery copies
  in the browser, vectorize, the Display-P3 and File-API banners, the service worker,
  the theme and language menus (Cycls sets both), the profiler and dev tools — at the
  source, desktop and the narrow (mobile) layout alike. Kept: the Code tab,
  Variables, Split view.

The embedded editor is a **patched** open-source build: replacements for its app
shell (`main.ts`, `App.vue`, `WorkspaceView.vue`, `pwa.ts`, `aliases.ts`), the
bridge (`cycls-bridge.ts` + `host.ts`), stubs aliased over upstream modules (save,
export, tabs, menus, AI), and exact edits (`edits.json`) — each must match, and the
upstream files they rely on are pinned by hash, so a new upstream version fails
the build until it is reviewed. The patches, the build and their tests live in the
service repo (`cycls-design/editor/`); [the hand-off note](design-editor-handoff.md)
is the short reference for what Cycls and the editor say to each other.

### Together — several people in one design

Two or three people of a team workspace open the same design; each sees the others'
cursors with their names, what they have selected, and their changes as they make
them. Built on the editor's own co-editing (one shared document, a map
a node, "awareness" for cursors and selections), which the Cycls build had switched
off — carried by a relay Cycls runs instead of the peer-to-peer room upstream uses
(public brokers and a public TURN server are not somewhere a team's design should
go; the editor build fails if one is in the bundle).

- **Who.** `GET /design/live?path=` (`web/design_routes.py`) answers `{live: {room, url,
  ticket, epoch}}` for a design in a **team** workspace — the room everyone the
  workspace lets in meets in (keyed with the secret: not guessable, not derivable
  from the path), the relay's address, this person's pass (`design/live.py`
  `ticket`: `{room, user, exp}` signed, ten minutes — asked for again on every
  connection) and the file's version — and `{live: null}` for a personal workspace
  or with no relay set up. Being let into the workspace is the only permission
  there is; the route sits behind the same check as the files. The client puts it
  in the editor's `load` with who this is (`host.me`, a colour from their id).
- **The relay** (`cycls-design-live`, the service repo's `live/`). It passes bytes
  inside a room and never reads them; it knows who is in which room and who came
  first. One instance (rooms are in memory), HTTP/1.1 (a WebSocket). A restart
  loses nothing — the document is in every open editor and in the file — and the
  editors connect again by themselves, as they do when the platform cuts a long
  connection. A connection that dies without a word (a laptop asleep) is found out
  from both ends: the editor asks the relay "are you there", the relay asks the
  editor, and silence is the answer.
- **Who has the document.** A file's node ids are minted anew on every load, so two
  people who each loaded the file would hold two different documents. The first
  into an empty room opens the file and gives the room its document (`epoch` = the
  version it came from); everyone after takes the document from the people in it,
  never from the file. New nodes are numbered in a space of the person's own, so
  two people drawing at once never mint the same id. The relay names the document
  a room is given (`gen`), and a room that starts over forgets the name: someone
  who comes back holding another — they were out of reach while the file was
  written anew — is told so by it, sends nothing of their copy, and opens the file
  again. A relay that was started again takes the first one back at their word —
  unless it knows the file was written anew since that document was given.
- **The layer tree.** A parent's children are the nodes that name it as their
  parent — in the order its shared list has them, then any it does not name yet, by
  id. Every editor settles it that way, so two people adding to one frame at the same
  moment both keep their layer (`editor/patches/collab/yjs-sync.ts`, replacing
  upstream's plain lists; upstream's own fix came after 0.15.1 and is far too large
  to carry back). Two people typing in the same text at once: the last one's stands.
- **One saver.** With everyone holding the same document, one save is enough and
  several would refuse each other. The one who has been in the design longest
  saves (auto-save, as before); the others don't, and ask it to when they press
  Save. When it leaves, the next takes over and saves what it holds at once. Out
  of reach of the others
  for a moment (the relay restarting, a network that blinks), the one who was
  saving goes on and the rest wait; past twenty seconds everyone is on their own,
  and when they meet again their documents merge and one of them saves.
- **No save overwrites what its room didn't see.** A save still names the version
  it goes on from ("No save overwrites what it didn't see"), and the one who saves
  next has to name what the last one wrote — which they may, only if what they
  hold has everything in it. So every save is *said to the room* just before it is
  written (the editor names the bytes as the server will: `sayItIsBeingSaved`,
  `liveBase`); whoever hears it already has every change that went into it, for
  those came down the same connection first; and whoever comes in is told the
  line so far. The page keeps what its editor heard (`known`): a save refused over
  a version the room said goes again on it and nobody is asked; one refused over
  a version *nobody in the room said* is a change from outside it — someone whose
  editor could not reach the relay, an agent's edit that never got to the room,
  the work of the others while this person's laptop slept — and the person is
  asked, as when alone. "Load the latest" is then for everyone (`liveReset`: the
  room starts over from the file); alone it would only be handed the room's again.
- **The agent.** Its `edit` (and slide actions) write the file first, as always,
  then hand the edit to the room (`design/actions.py` `_to_the_room` →
  `live.notify`): ONE editor makes it and it reaches everyone through the shared
  document, with "Super"'s cursor drawn for all of them. The relay offers it first
  — to the one who saves, then to whoever came next — and gives it only to an
  editor that answers (a connection that died without a word would take the edit
  with it), preferring one that is being looked at; an answer that comes late gets
  nothing, so it is never made twice. The chat's own editor is told not to make it
  again (`live: true` on `design_command`); given to nobody, it makes it itself and
  says so to the room. An edit the editor could not make starts the room over from
  the file, which has it. A change
  that writes the file anew — pages added or removed, a document rendered again, a
  version restored, a slide moved in the deck viewer — is told to the room as
  `reload`: everyone opens the file again and the room starts over from it.
- **Who is here.** The editor tells its page (`presence`); a row of initials ringed
  in each person's colour sits beside Edit | Preview (`design-presence.tsx`).
  Clicking one follows their view; again stops.
- **Without it.** No `DESIGN_LIVE_URL`, a personal workspace, an older editor, a
  relay that doesn't answer: the design opens alone, exactly as before.

Not in this round: a drag is seen when it is dropped, not while it moves; brand
colours and variables are each editor's own; a guest, a viewer, or a link that
lets someone in.

### Comments — pins on a design

Anyone the workspace lets in says what they think of a design where they mean it: a pin
on a spot of a slide, a thread under it — replies, resolve and reopen, the words changed
or removed by their author — and a list of every thread. The agent reads them, answers
and resolves (`comments`), so "address the comments on the deck" is one request.

- **Kept by Cycls, not in the `.fig`** (`cycls/_agent/design/comments.py`). The editor
  grew comments of its own a day before this was built (upstream #981: threads as plugin
  data on the document, so they travel in the file). Not taken: there a comment is a
  save of the design — a version kept, the image exported again, one more thing for the
  one who saves to hand over; it exists only inside the editor, and most of where a
  design is looked at has none (a preview, a deck's slides, a document's pages); a
  document rendered again from its source would drop every one; and it is 222 commits
  past the editor's pin. The shape is kept close to theirs (a thread, its replies,
  resolved, where it is pinned) so the two can be mapped if the pin moves.
- **One record a design, in the workspace's own shelf** (`.comments`, per workspace and
  not per person — a person's `.db` is theirs alone, which is why polls and shares are
  invisible to a teammate). Every change reads the record and writes it back only if
  nobody wrote in between (`gen`), and tries again on what they wrote: two people
  commenting at one moment both land, on a server of several instances that hold
  nothing. `.comments` is managed like `.versions`: refused by the files routes and the
  agent's file tools, masked in the bash sandbox.
- **Where a pin is.** `{page?, frame, frame_name, x, y}`: the slide — its place on the
  page and its name — and a point in the slide's own pixels, so it is the same spot
  however large the picture is drawn. A node's id is no anchor (a `.fig` numbers its
  nodes anew on every save). The name finds the slide (`comments.place`, `placeOf` in the
  client): the service names a slide once (`slide-3`, or its `id`) and never renames it —
  moved, it keeps its name, and so its comments; rebuilt by `update_slide`, it keeps its
  name; a copy is `<name>-copy`. A name no slide has is a slide that was deleted: the
  thread stays in the list ("Its slide was removed") and is on no slide — not on
  whichever took its place. A design of one page has all its threads whatever its page
  is called now; so has a page of one slide.
- **The routes** (`web/design_routes.py`). `GET /comments/<design>` → `{threads,
  version, me}`; asked again with `?v=<version>` → `{unchanged, version}`. `POST
  /comments/<design>` `{text, frame, x, y, page?, frame_name?, name?}` pins one; with
  `?id=<thread>`, `{op: reply | resolve | reopen | edit | delete | move, …}` changes it.
  The author's id is the signed-in person's, never the request's; their name is what
  the browser calls them (the server has no directory of names). Anyone in the
  workspace answers, resolves and reopens — an answer reopens a resolved thread; the
  words and the pin are their author's. A thread keeps its number for good (`n`: "#3"
  is #3 after #1 is removed).
- **Nothing is pushed.** Outside a chat turn the server has no way to reach a browser,
  so an open design asks every five seconds, naming the version it has, and is told
  "unchanged" nearly always (`CommentStore`, `client/src/lib/comments.ts`): one read of
  one record. It asks at once when the tab is looked at again and when an agent edit
  lands. What a person writes shows at once from the route's answer, and the list is
  then read whole *from the version the page had* — taking the newer version on the
  strength of one thread would skip what a teammate wrote in between.
- **In the app** (`client/src/components/comments.tsx`). One store a design, shared by
  whatever shows it. Pins lie over the slide's picture (`CommentLayer`: the layer
  measures where the picture sits on its stage and places each pin in the slide's
  pixels); **Comment** (or `C`) makes the next click on the slide pin one; a pin opens
  its thread beside it — under it where the pane is too narrow for both, never on it;
  the list (`CommentsList`) goes to a thread's slide and opens it. A deck's toolbar, a
  single design's preview and a document's pages all have them; the filmstrip and the
  grid mark the slides with open comments. A shared page has none: there is nobody to
  comment as. Escape closes the comment being written, then comment mode, and never
  reaches the canvas (`useEscape`).
- **In the editor** (cycls-design `editor/patches/comments.ts`; feature `comments`).
  The editor is another origin: the app cannot see where the design is on its canvas,
  and a layer of the app's over the frame would trail every pan. So the pins are the
  editor's — elements of its page over the canvas, as the names beside cursors are,
  placed again on every repaint (a hand-tool pan and a page switch raise no
  `viewport:changed`) — and everything else stays Cycls's. The app gives the editor
  what to draw (`comments`: the page's pins, each on the slide it is on *now* — the
  editor says its slides by name, `frames`, and `placeOf` finds each thread's —
  comment mode, the open pin, the comment being written); the editor says where a
  click of comment mode landed (`commentAt`: taken before the canvas hears it, so it
  selects and draws nothing; moving, scrolling and pinching still reach the design),
  which pin was clicked (`commentOpen`), where the open pin is on screen
  (`commentPlace`) and that Escape was pressed (`commentEscape`). The card is the same
  component as over a slide's picture, laid over the frame beside that point
  (`OpenComment`) — inside the box that goes full screen. A thread picked from the list
  whose pin is out of view is brought into it. With an editor from before it draws
  comments (`designEditorComments` false), Comment and the list open the design's
  preview instead. The editor keeps nothing: pinning a comment saves no file.
- **The agent.** `inspect` ends with the open comments of the page it shows, each where
  it is now and on what — `#1 slide 2 on headline — Sara: "Make it bigger" · 1 reply`:
  the part under the pin is read from the same outline (`comments.node_at`: the last
  node in paint order whose box holds the point), so the model is told what the person
  pointed at, not a coordinate. `comments {name}` lists them whole with the resolved
  ones; with `number` it answers (`reply`) and closes or reopens (`resolve`), as itself
  (`author.agent`; the app shows the agent's own name). "Ask … to address them" in the
  list puts the request in the composer (`cycls:compose`), to be sent or changed.
- **Where the design goes, they go.** Filed under the design's path, as its versions
  are. A rename carries them (`move` — the files route's and the agent's). A design
  moved to the trash takes them along under its trash entry (`shelve`), so a new design
  given the same name starts with none; restored, they come back to wherever it was
  put (`unshelve`); purged, they go (`drop`). Not carried: a folder moved or deleted
  whole, and a bash `rm` or `mv` of a `.fig` — as with a design's versions.

Not in this round: a PDF that is not a design
(the app shows one in the browser's own viewer, which gives nothing to pin on), people
who only have a share link, mentions and notifications, a pin dragged to another spot
(the route takes `move`; the app has no handle for it yet). In the editor's split view
the pins are drawn for its first pane, as the cursor names are.

## Skills — how to design well, carried by the tool

The tool's description says how a design is WRITTEN; it said one thing about how it should
LOOK — a gradient, a big headline, one accent, a soft ellipse — so every design came out
alike, and the calls that failed in production were mostly the same few slips (a guessed
node name, `backdropBlur: true`, a re-render where an edit was meant, a document's section
change held because the agent had edited its pages first). The tool now carries skills of
its own, markdown files in `cycls/_agent/design/skills/`, so every agent that has Design has
them and none needs its own copy:

| skill | what it holds |
|---|---|
| `design-direction` | the four decisions before a render (the idea, a direction, its system, one signature move); ten directions with their palettes, fonts (Latin and Arabic — each name checked to render) and the media-library finish that suits them; colour and type rules; showing two or three directions as the pages of one design |
| `graphic-design` | sizes and safe areas, a copy budget, ten compositions with coordinates, Arabic posts, carousels, a campaign in several sizes; working fast (one render with every part named, one edit with every fix, `export` for another format) and the shapes that cost a refused call |
| `deck-design` | built-in themes and a theme of one's own (every key the service's `themes.js` takes), the looks and slide styles, rhythm and action titles, which layout for which content, slot budgets, custom slides on the deck's grid, charts, notes, Arabic decks; one render for the deck, slide actions after it |
| `document-design` | the settings each kind takes (report, proposal, white paper, guide, newsletter, brochure, CV, letter, invoice) and the looks that suit it, block styles, which block for which content, screenshots, a page budget (~400–450 words an A4 page, measured); sections first, page `edit`s last — the hand-edit hold explained |

`design {"action": "skill", "skill": ["design-direction", "graphic-design"]}` returns the
skills asked for (`skill.load`); the description lists each with its one line (`skill.catalog`,
from the file's frontmatter), first the look, then each kind. It runs on the short form too
(`DESIGN_INSTRUCTIONS=on-demand`) and then says the whole instructions are loaded — any
Design call makes the chat's next request carry them. Like the `skill` tool's, its result is
instructions, not history (`tools.skills.loads_skill`): never spilled to a file (two skills
run past `SPILL_AT`) and never stubbed by compaction.

Every ```json example in a skill is a test (`design_test.py`): it goes through
`_exec_design` as written, the media library and the service faked, so an example can't drift
from what the tool takes. Written against the local service, each was rendered and looked at.
Two service changes came with them (cycls-design `builder-lib.js` `faint`, `lint.ts`): text at
under 35% strength is decoration — a watermark word, a numeral cut by the frame's edge — so the
builder no longer pulls it inside the frame and the layout check no longer reports it. Not in
the skills, because they don't work: a `stroke` on text outlines its box, not its letters; a
`shadow` on a cut-out 3D picture is a dark square.

**What the first live test changed (2026-10-14, four real briefs on super-dev).** The skills
were loaded unprompted in three chats of four; the report's wasn't (it rendered four pages
for two). The deck wrote its own theme as `deck-design` shows and both its renders came out
in the default — never reproduced (the same theme renders right locally and on production);
the button of the post took six calls: it was a pill and its label in a horizontal stack (side
by side, the label's `y` unread), then the label moved onto the pill was drawn under it.
So now:
- a deck's reply names its theme (`The deck's theme: editorial with your bg, accent, …`), or
  says it has none and is minimal-light; keys a deck doesn't read are said; a `theme` (or any
  deck key) written beside `deck` — in the spec or at the tool's level — is read as the deck's,
  and a document's keys beside `document` (a `title`, failed twice in production) likewise;
- a stack child given its own x / y is said, with how to put a label on a shape;
- a text with `h` takes `"valign": "center" | "bottom"` (cycls-design `builder.js`), and the
  tool text says a button is a rect and a text in the same box, never a stack;
- a node moved out of a stack is drawn on top (cycls-design `ops.js` `__unstack` clears the
  position key it kept from inside the stack — quirks #23);
- a render in a chat that hasn't loaded a design skill ends with which to load (`_skill_for`:
  document-design, deck-design or graphic-design, with design-direction). The loop sets
  `DESIGN_SKILLED` from the transcript just before its tools run, so a skill loaded in the
  same turn counts; unset — a test, a caller with no chat — counts as loaded.

## Where the code is

The Design tool was written into `cycls/_agent/tools/__init__.py` (it grew to two thirds
of that file) and its routes into the files router. Both have a place of their own now;
every name is still importable from where it used to be.

| In `cycls/_agent/design/` | |
|---|---|
| `tool.py` | The tool as the model is given it — its definition, and the short form a chat carries until it designs. |
| `skill.py` · `skills/` | The tool's own skills (markdown, one a file) and the `skill` action that loads them. |
| `run.py` | The executor, `_exec_design`: render, script, edit, inspect, extract, import. Registered in `tools/` as the `design` tool. |
| `actions.py` | Slide actions, a document's section actions, the file actions (export, rename, copy, delete, versions), and a document rendered. |
| `prepare.py` | What the model wrote, made ready for the service: a spec and its pages, a deck of layouts, a document, a slide, an edit's ops. With `brand.py` (colours, the brand kit) and `images.py` (a workspace image placed; the bounds on what is sent and shown). |
| `extract.py` | A PDF taken apart to be made again as a document. |
| `powerpoint.py` | A PowerPoint deck the person brought, opened as a design to change (`import`): the service asked part by part, the deck written once whole, the same file brought in once. |
| `report.py` · `files.py` | What the model is told (the outline, what an edit touched, the layout check) · a design's file (its name as a path, a free one, the canvas opening it). |
| `client.py` | The HTTP client to the service — what `from cycls._agent import design` gives. |
| `deck.py` · `store.py` · `refresh.py` · `live.py` · `stock.py` · `assets.py` | Slide ops on a saved deck (its settings read from the file) · versions and the base a save names · a design's preview made ready after a save · rooms and passes · stock photos · the media library (a named asset fetched and placed; the `assets` listing). |
| `comments.py` | What people pinned on a design: the record, its changes, where a pin is now, and where the record goes when the design does. |

`cycls/_agent/web/design_routes.py` holds a design as the app is served it (its slides
and exports, cached against the `.fig`) and `design_router`: `/deck`, `/design/*`,
`/brand`, `/versions`, `/comments`. The files routes stay in `routers.py` and ask it for `?as=…`;
what both need (a path kept inside the workspace, a free name, the no-cache header) is
`web/shared.py`. A path as a *tool* was given it is `cycls/_agent/paths.py`.

A limit a test overrides is patched where it is read — `design.run._DESIGN_QA_MAX`,
`design.images._DESIGN_IMAGE_MAX`, `design.prepare._DESIGN_IMAGES_MAX`,
`design.extract._run_tool` — since a module that imports a name holds its own.

## Implementation notes

- **The `.fig` codec renumbers node ids on save.** The builder logs an in-memory
  `__FRAME__<id>` only as a "script ran" sentinel — the service resolves the real
  export id from the *saved* fig via the engine CLI's `find --type frame … --json`, then
  exports `--node <id>` for raster/vector (a `pptx` export is whole-document, so it
  needs no id). Relying on the logged id exported the wrong node.
- **Whole-document pptx = only the design.** The builder drops the scratch base
  doc's pages so a deck's `.pptx` contains exactly the design frames (N frames → N
  slides), not the loadable-base scratch page.
- **Engine 0.14.0 packaging fix.** Every engine package's `exports`
  map declares a `bun` condition pointing at unpublished `./src/**/*.ts`; the
  service strips those on install so Bun falls back to the shipped `dist` builds.
- **Nodes join their frame before they're positioned.** The engine's `appendChild`
  keeps a node's page position, so a node placed first and appended after landed
  outside any frame not at the origin — every deck slide after the first rendered
  blank until the builder switched the order (golden `deck.2`).
- **Pixel spacing, radial glows.** `letterSpacing` / `lineHeight` are pixel numbers
  (a Figma-style `{value, unit}` object saved as NaN); a `figma-compat` prelude runs
  ahead of every script — service `eval` and the editor bridge alike — so an agent's
  Figma-style edit works too. Radial gradients take `center` + `radius`.
- The service keeps a registry of every engine quirk, its guard and the test that
  pins it: `cycls-design/docs/quirks.md`. Goldens (Linux renders) cover each one.
- **Stacks and the layout check.** The service measures text while the builder runs
  (one `job.ts` process per render), so a `stack` node lays its children out from
  their real sizes — the model no longer guesses y for wrapped text. A stack of text,
  shapes and photos is an auto-layout frame named after its `id` (the builder still
  places each child itself, and the layout lands them on the same pixels): it moves
  as one in the editor, a line typed longer pushes the rest down, `move`/`duplicate`
  take the stack's id, and a child moved on its own leaves it. A stack holding a
  frame — a list, icon, chart, table, QR or another stack — is laid out as separate
  nodes, because after a load the engine keeps a frame child where it was saved while
  the text around it reflows (quirks #27); and every save drops the loaded file's copy
  of the auto-layout fields, which the .fig writer would otherwise write back over an
  edit (#28 — the service before a save, the editor bridge on `save`). Every render
  returns `lint` (overlapping text, off/crowded edges, too-small text, low contrast on
  what's behind it); `_exec_design` turns it into the ack's "Layout check" line, next
  to the QA image. Nodes carry names from the spec's `id`.
- **What the check puts right itself** (2026-10-26). Two findings need no eye: text too
  small for its frame, and a colour that doesn't read on the plain colour behind it. The
  service fixes them before it saves: the size raised to the least that reads, the colour
  taken toward white or black, a twentieth at a time, until it reads (`lint.ts`
  `readable`), as `style` ops on what the job made (every frame of a render, the frames an
  edit touched), only on a node its name finds alone, and never resizing a document's
  page (its flow lays it out). The ops are added to the script the live editor replays,
  so the open editor and the file agree; the reply's `fixed` lists them, and the ack says
  "The layout check put right by itself: …". Overlaps and edges are still the model's.
  Why: in one chat (fb6b062f) a twelve-page piece took eleven fix steps, 30–60 s each, two
  of them only raising small text and contrast.
- **Contact sheets for a look at the whole.** `inspect` asks the service for `sheets`:
  a deck, a document or a carousel comes back with every frame small on sheets of twelve,
  numbered as in the design. An `edit` asks too: more than two slides changed come back
  on one sheet (`sheet_frames`: their numbers) instead of a picture each. The skills build
  a deck in batches and look once, at the end, on this sheet.
- **Edits by name.** `inspect` returns a design's outline (frames, named nodes with
  box/text/font/colour); `edit` takes `ops` — set_text, style, move, resize, delete,
  duplicate, replace_image, add, and background (the slide's own fill) — which the
  service compiles with the builder's own code and applies to the saved .fig. The
  reply's compiled script is what the live editor replays (`design_command`), so both
  copies change identically; the edited design comes back to the model with a layout
  check. A raw `script` still works as the escape hatch.
- **An edit finds the part it names** (the service's `ops.js`). Of the 30 Design
  calls that failed on production from 17 Sep to 8 Oct 2026, 13 were an edit naming a
  part the tool could not find. What was wrong, and what it is now:
  - *Only a stack could be named.* An icon, an SVG, a QR code, an arrow, a list, a
    table and a chart are frames, and `inspect` listed them — but no op could point
    at one. Each is now ONE part: moved, copied, removed and recoloured whole; a
    mark is resized by scaling its paths; a list, table or chart says it is laid out
    when it is built (delete and add). `inspect` shows a mark as one line — which
    icon, its colour — not the paths it is drawn with.
  - *Names.* An icon was named by its Iconify name and every unnamed image `image`:
    they are `icon-N` and `image-N`. Names were numbered on across pages (the story's
    line was `line-4`, and was edited as the post's `line-1`): they are counted page
    by page. What an `add` or a copy makes takes a name the page doesn't have.
  - *A name that isn't one* is read as what it plainly means (`__resolve`): the slide
    (its fill is styled by its name; the rest are slide ops, and the error says
    which); an icon by its Iconify name; the only one of its kind ("qr"); in a design
    from before parts were numbered, the n-th of its kind; a name written another
    way; a text by what it says. The reply says which part it was (`resolved`).
  - *One error, not one a call.* Every name an edit gets wrong is said at once,
    before anything is changed, with what the design has — each text's first words,
    each icon's icon. And the reply to an edit that worked names what it `changed`
    and `added`, so the next edit needs no `inspect`.
- **Shapes read as what they meant** (`_exec_design`, `_prepare_spec`, `stock.py` —
  the rest of those 30). A picture *described* where a file goes (`src`, a slide's
  `image`, a `replace_image`) is found as a stock photo and said. A `spec` that came
  as text closed with the wrong brackets is read as closed where its content ends
  (`_mend_json_tail`; cut off inside its content, or wrong anywhere else, it is still
  refused with where). A design written beside the action is its spec; an error for no
  spec says what did come. A gradient written as a node is a rect over the frame with
  that fill. A list's `items` as one text, as `{text}` objects, or with their markers
  typed are its points. Several pages asked for as a PDF are rendered as their images.
- **A saved design as another file, and a design as a file** (`_exec_design_file`).
  "Send me this as a PDF" had no action of its own: the model rendered the design
  again from the spec it remembered — a second design (`launch-2`), without what had
  been changed by hand since. `export {name, format, page?}` makes the file from the
  saved `.fig` as it is (a deck as png / jpg: an image a slide; `page`: that page's
  file), beside the design, over nothing — a copy, not kept in step. And the tool handles a
  design as a file: `rename` (a bare new name stays in its folder; a path moves it),
  `duplicate` (a copy to change freely), `delete` (to the trash, restorable), `versions`
  and `restore` (what the design is now is kept first; people in it together open it
  again). A design is one file, so its history and comments are all that follow it.
- **The tool's instructions, only when a chat designs** (`DESIGN_INSTRUCTIONS=on-demand`;
  off unless set). The Design tool's definition is 28,800 characters — nearly half of
  the fixed part of every request, in every chat. On production over three weeks, 76
  chats of 134 never designed, and they made 1,926 of the 2,541 model calls. On
  demand, a chat carries a SHORT form (2,200 characters: what the tool is for, every
  parameter by name, and "call `guide` first") until it designs — which
  `tools.design_wanted` reads back from the transcript each turn, as connectors are
  found: the chat has called the tool, the person names a `.fig` or
  has part of one selected, or their words ask for one (English and Arabic; wide on
  purpose — a chat that matches and never designs pays what every chat paid before).
  Otherwise the model asks: `design {action: "guide"}` loads it, and any other call
  made on the short form is not run (`DESIGN_LOADED`, a context variable the harness
  sets beside the definition it sends) — it loads the instructions and is made again.
  Whole, it is the definition as it always was, byte for byte: a chat that designs is
  told exactly what it was. It is swapped in place (`harness/main.py` `request`), so
  the prompt cache misses once, on the turn a chat starts to design. Not yet measured
  against the model: whether a design takes more calls this way.
- **Nothing left out in silence.** A deck past twelve slides: twelve to read and the
  rest on contact sheets (`lead`), where eight slides of twenty were never shown. An
  edit of a deck shows the slides it changed, not the first. A layout that holds four
  figures and was given six says so, on a render and on a slide action. An outline
  that stops at its cap says how many parts it left out.
- **More primitives, bigger photos.** icon (Iconify), svg (a file or markup), qr,
  line (from/to, arrowheads), list, chart (column/bar/stacked/line/area/pie/donut),
  table, rich-text `runs`, blur / backdropBlur, image `shape`/`focus`/`crop`. The
  service's job prepares them (fits photos to their box, fetches icons, draws QR/SVG
  as paths), so photos up to 15 MB each / 20 MB per render go through.

## Configuration

| Env                 | Meaning                                                     |
|---------------------|-------------------------------------------------------------|
| `DESIGN_URL`        | render-service base URL, e.g. `https://cycls-design.cycls.ai`. Gates the whole `Design` tool. |
| `DESIGN_SECRET`     | shared render-service secret (Bearer). A local dev instance may run open; the deployed service requires it (its `deploy.py` refuses to deploy without one, since the render API runs caller-written scripts). |
| `DESIGN_LIVE_URL`   | the live relay, e.g. `https://cycls-design-live.cycls.ai` — with `DESIGN_LIVE_SECRET`, people of a team workspace work in one design together. Unset → every design opens alone. |
| `DESIGN_LIVE_SECRET`| the relay's secret (its `LIVE_SECRET`): signs room passes and lets the agent speak into a room. |
| `DESIGN_INSTRUCTIONS` | `on-demand`: a chat carries a short form of the Design tool until it designs (below). Unset: the whole definition with every request, as always. |
| `DESIGN_EDITOR_URL` | the embedded editor's own origin (a static editor build). Injected into `/config` as `design_editor_url`. Unset → `.fig` files show the download card and there is no open editor for `edit` to drive; generation (`render` / `script`) is unaffected. |

Unset `DESIGN_URL` and `design.configured()` is false: the `Design` tool is never
offered and the feature is simply absent — **no regression**, exactly the
office-render / browser behaviour. (The tool is gated on the render service, so an
agent can call `edit` whenever `DESIGN_URL` is set; without `DESIGN_EDITOR_URL`
there is simply no open editor for the command to reach.)

## The service

Lives in its own repo (`cycls-design`), deployed once — the SDK ships only the
client. It's a Bun HTTP server wrapping the engine's headless CLI:

- `GET  /health`
- `POST /render { spec, format?, scale?, preview?, every? }` — the primary, safe path (declarative)
- `POST /eval   { script, format?, scale? }` — a raw Figma-API escape hatch
- `POST /apply  { fig, ops | script, preview?, sheets? }` — an edit, checked and applied headless
- `POST /inspect { fig, sheets? }` — the outline: frames (with title / notes / transition) and named nodes;
  with `sheets`, every frame small on contact sheets
- `POST /export { fig, format?, scale?, width?, every? }` — re-export an edited `.fig`
- `POST /slides { fig, scale?, format? }` — every slide's image, size and metadata (the deck viewer)
- `POST /assets { q?, kind?, limit? }` — what the media library holds, by words; `{ id, pick?, kind? }` — one asset's row and its bytes

A render returns `{ ok, frameId, frames, format, image_base64, fig_base64, slides,
lint, fixed?, notes? }` plus `preview_base64` / `previews_base64` (a @1x JPEG of the first /
every frame) when asked and `images_base64` (every frame) with `every`. It's
stateless (state is the caller's workspace), so it scales horizontally.

It guards itself (`cycls-design/src/guard.ts`): 30 MB per request; 100 frames, 1500
nodes, 5000 characters per text; caller-written scripts (`script`, `edit`) parsed and
screened to the `figma` API; a per-user rate limit (429 + retry-after, which the
client turns into a sentence); and the engine's child process gets no secrets and 90 s
per step.
