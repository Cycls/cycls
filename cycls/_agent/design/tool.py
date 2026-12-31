"""The Design tool's definition, and the short form a chat carries until it designs
(`DESIGN_INSTRUCTIONS=on-demand`). The executor is run.py."""
import contextvars, re
from .skill import SKILLS, catalog

_SKILLS_TEXT = (
    "BEFORE THE FIRST RENDER: (1) What the person asked for is the design: a colour, font, theme, style, layout, size "
    "or reference is used exactly, even against anything below, and the words are in the language they wrote in unless they ask for another; if it will hurt, do it and say so in one line, and write \"asked\":true on that text, its `style` op or the spec so "
    "the layout check reports it and leaves it. A "
    "brand kit sets what they left open; past that there is no house style. (2) When this chat has `web_search`, "
    "research every new design, and any edit that adds new content or pictures: two or three searches in one message "
    "(the subject's real facts and places; how this kind of piece is done well), then `web_fetch` the one or two "
    "pages that matter. Search the public subject, never private names or figures. A company found by name may be "
    "a different one: use only what clearly ties to this person. Pictures: theirs first, then licensed ones "
    "(`stock`, `asset`), with queries written from what you found. The `design-direction` skill has the detail.\n\n"
    "SKILLS — this tool carries its own: how to choose a look that isn't the same every time, and how to lay out "
    "each kind of work well in few calls. Before the FIRST design of a kind in a chat, load what it needs in ONE "
    "call — the look and the kind: {\"action\": \"skill\", \"skill\": [\"design-direction\", \"graphic-design\"]} "
    "(nothing is made; the text stays with the chat):\n" + catalog() + "\n\n")

# offered only when the design service is configured — else silently absent
_DESIGN_TOOL = {
    "type": "custom",
    "name": "design",
    "description": (
        "Create a visual design — a social-media post or a slide — and show it to "
        "the user on the canvas. You describe the design; the service renders it to "
        "an image and to an editable design file saved in the workspace.\n\n"
        + _SKILLS_TEXT +
        "Two ways to call:\n"
        "- render {spec, name, format?} — the normal way. `spec` is a JSON design:\n"
        "    {\"size\": [W, H] | \"<preset>\", \"fill\": <paint>, \"nodes\": [ ... ]}\n"
        "  Place every block with a `pin` (below) — never work out an x / y. x / y are pixels from the top-left, "
        "for a deliberate effect only (a word or photo cut by the edge, a full-bleed band). `size` takes a preset name instead of "
        "[W, H]: square 1080×1080, post-portrait 1080×1350, story / reel 1080×1920, "
        "slide / wide 1920×1080, x-post 1600×900, a4-poster 1240×1754 (print-ready at the "
        "default @2x).\n"
        "  A <paint> (any `fill`, or a text `color`) is a solid \"#4f46e5\" OR a "
        "gradient {\"gradient\":[\"#4f46e5\",\"#db2777\"], \"angle\":135} — even stops, "
        "angle 0=→ 45=↘ 90=↓ 135=↙ (or placed stops [[\"#a\",0],[\"#b\",0.6],[\"#c\",1]]). "
        "A radial gradient: {\"gradient\":[\"#fde68a\",\"#b4530900\"],\"type\":\"radial\","
        "\"center\":[0.7,0.3],\"radius\":0.6} (centre and radius are fractions of the box). "
        "A colour may carry alpha as #rrggbbaa. A flat ground in the right colour beats an effect: a "
        "gradient only when asked for or when the concept is about light, sky, heat or motion.\n"
        "  Node types (every node needs its `type`):\n"
        "    text    {\"type\":\"text\",\"text\":\"…\",\"x\":,\"y\":,\"w\"?:,\"size\":,"
        "\"font\"?:\"Playfair Display Bold\"|{\"family\":,\"style\":},\"weight\"?:100-900,\"italic\"?:bool,"
        "\"color\":<paint>,"
        "\"align\"?:\"left|center|right\",\"lineHeight\"?:px,\"letterSpacing\"?:px,\"opacity\"?:0-1,"
        "\"h\"?:,\"fit\"?:\"shrink\",\"valign\"?:\"center|bottom\"}  (with `h`, fit:\"shrink\" steps the size down until it "
        "fits the box, and valign sets the text in that box — a label on a shape)\n"
        "    rect    {\"type\":\"rect\",\"x\":,\"y\":,\"w\":,\"h\":,\"radius\"?:,\"fill\":<paint>,"
        "\"stroke\"?:\"#hex\",\"strokeWeight\"?:,\"dash\"?:[on,off],\"opacity\"?:,\"shadow\"?:}\n"
        "    ellipse {\"type\":\"ellipse\",\"x\":,\"y\":,\"w\":,\"h\":,\"fill\":<paint>,\"stroke\"?:,\"dash\"?:[on,off],\"shadow\"?:}  (a circle when w==h; "
        "only a `stroke` and no `fill` = an outline ring)\n"
        "    line    {\"type\":\"line\",\"x\":,\"y\":,\"w\":,\"h\"?:2,\"fill\":\"#hex\"}  a thin divider\n"
        "    image   {\"type\":\"image\",\"src\":\"attachments/photo.jpg\",\"x\":,\"y\":,\"w\"?:,\"h\"?:,"
        "\"fit\"?:\"cover|contain\",\"radius\"?:,\"opacity\"?:,\"shadow\"?:}\n"
        "    stack   {\"type\":\"stack\",\"pin\":\"top-left|top|top-right|left|center|right|bottom-left|bottom|bottom-right\" "
        "(or \"x\":,\"y\":),\"in\"?:\"<card id>\",\"margin\"?:,\"w\"?:,\"gap\"?:24,\"direction\"?:\"vertical|horizontal\","
        "\"align\"?:\"start|center|end\",\"anchor\"?:\"top|center|bottom\",\"children\":[nodes without x/y]}\n"
        "    icon    {\"type\":\"icon\",\"name\":\"lucide:rocket\",\"x\":,\"y\":,\"size\":64,\"color\"?:}  any Iconify icon "
        "(sets: lucide, tabler, mdi, ph, heroicons, ri…)\n"
        "    svg     {\"type\":\"svg\",\"src\":\"brand/logo.svg\"|\"svg\":\"<svg…>\",\"x\":,\"y\":,\"w\":,\"h\"?:,\"color\"?:}  a logo or mark\n"
        "    pattern {\"type\":\"pattern\",\"asset\":\"moroccan\",\"color\"?:,\"opacity\"?:0.12,\"scale\"?:1,\"x\"?:,\"y\"?:,\"w\"?:,\"h\"?:}  "
        "one tile of the media library repeated over its box (no box: the whole frame) — FIRST in `nodes`, behind the text\n"
        "    qr      {\"type\":\"qr\",\"text\":\"https://…\",\"x\":,\"y\":,\"size\":240}\n"
        "    line    {\"type\":\"line\",\"from\":[x,y],\"to\":[x,y],\"color\":,\"width\"?:4,\"dash\"?:[on,off],\"end\"?:\"arrow\",\"start\"?:\"arrow\"}  "
        "(a connector, a pointer, a dotted line to write on; the old x/y/w form is a divider)\n"
        "    list    {\"type\":\"list\",\"items\":[\"…\"],\"marker\"?:\"•|1.|—|none\",\"x\":,\"y\":,\"w\":,\"size\":,\"color\"?:}  "
        "bullets or steps with a hanging indent (right-to-left for Arabic)\n"
        "    chart   {\"type\":\"chart\",\"kind\":\"column|bar|stacked|line|area|pie|donut\",\"x\":,\"y\":,\"w\":,\"h\":,"
        "\"data\":{\"labels\":[…],\"series\":[{\"name\":,\"values\":[…],\"color\"?:}]},\"values\"?:true,"
        "\"prefix\"?:\"$\",\"suffix\"?:\"%\",\"short\"?:true}  real data → a clean chart\n"
        "    table   {\"type\":\"table\",\"x\":,\"y\":,\"w\":,\"columns\":[…],\"rows\":[[…]],\"widths\"?:[fractions],"
        "\"headerFill\"?:,\"zebra\"?:}  rows sized to their text\n"
        "  A text takes \"runs\":[{\"text\":\"Grow \"},{\"text\":\"3×\",\"color\":\"#f59e0b\",\"font\":\"Playfair Display Bold\"}] "
        "instead of `text` for mixed styles in one line. Any node takes `blur`, and `backdropBlur` "
        "(frosted glass: a translucent card, e.g. fill \"#ffffff26\", over a photo). An image takes "
        "shape:\"circle\" (an avatar), `focus`:[x,y] (0–1, what stays in frame when cover crops) and "
        "`crop`:[x,y,w,h] (fractions). Photos up to 15 MB are fine — they're fitted to their box.\n"
        "  A STACK lays its children out one after another, `gap` apart, from their REAL "
        "measured sizes — a headline that wraps to three lines pushes the subtitle down. "
        "Use one for every block of text (eyebrow → headline → subtitle → button): no y to "
        "guess, nothing overlaps. In a vertical stack a text child without `w` wraps to the "
        "stack's width and takes its `align`; `anchor`:\"bottom\" makes `y` the stack's "
        "bottom edge (a caption block over a photo). A stack of text, shapes and photos stays "
        "ONE block named by its `id`: `move` or `duplicate` it by that name, and a line edited "
        "longer pushes the rest down, in the editor too. Give any node an `id` (\"headline\") "
        "— it's the node's name in the file, for edits and the layout check.\n"
        "  PIN, don't place: `pin` sets a block where its words say, inside the margin (`margin`, default 8% of the "
        "frame's short side), as wide as the frame less both margins unless it says `w`; left / center / right also "
        "set its `align`. Any node takes a `pin` — a shape and its label pinned alike with the same `w`, `h` land on "
        "each other (a button, a badge). A pinned part STAYS pinned: when an edit makes something in it bigger or "
        "longer, a block pinned to the bottom grows upwards and stays on the margin, and nothing else moves. So "
        "\"a bigger headline\" is the one op style {node:\"headline\", size:120} — never move the other parts to "
        "make room. A pinned part you `move` is placed by hand from then on. `in` pins it inside a card, a panel "
        "or a band instead of the frame (\"in\": \"card-1\", an `id` built before it), in that part's own margin "
        "(8% of its short side) — a card's copy is pinned in the card, so nothing in it is placed by hand either.\n"
        "  DECORATION that needs many positions — rings, rays, ticks, a circle or row of dots, a grid of marks — is ONE "
        "`svg` node (circles, lines; ticks are one circle with a dashed stroke), pinned or placed as one piece, or a "
        "`pattern`: never positions worked out one by one, in your head or with a script.\n"
        "  An image is any photo IN the workspace (an upload, a file you made or saved, brand/logo.png): "
        "JPEG, PNG, WebP, GIF, a phone's HEIC, AVIF, BMP or TIFF, at any size — `src` is its path. `src` may also be "
        "a link the person gave you. Use the photos they bring, where they belong in the piece. Or NAME a photo to find: \"stock\":\"coffee beans on wood\" in place of `src` "
        "(a deck slide's image: {\"stock\":\"…\"}) — a stock photo is found, saved to "
        "attachments/stock/ and credited in the result; `pick`:1 takes the next one. `cover` (default) fills the w×h box and crops the overflow; `contain` fits the "
        "whole image inside it (logos). Give w, h or both — a missing one follows the image's "
        "aspect. A full-bleed photo background = an image at 0,0 the frame's size FIRST in "
        "`nodes`, then a SCRIM behind where the text sits — a rect whose gradient fades from "
        "transparent to dark, e.g. fill {\"gradient\":[\"#00000000\",\"#000000cc\"],\"angle\":90} "
        "over the lower half (no hard edge across the photo) — and text with an explicit light "
        "`color` on top; the auto text colour only knows the frame's fill, not a photo. "
        "A round avatar = a square image with radius = w/2.\n"
        "  Or NAME a picture of the MEDIA LIBRARY: \"asset\":\"paper texture\" in place of `src` — a few plain words, or "
        "an id from {\"action\":\"assets\",\"query\":\"marble\"}, which lists what there is (`kind` narrows it). It "
        "holds TEXTURES (over a thousand — paper, fabric, leather, marble, terrazzo, plaster, concrete, wood, metal, tiles, "
        "sand…: a full-bleed image first in `nodes`, or over a colour at `opacity` 0.2–0.5 for grain); 3D EMOJI (nearly "
        "every emoji, no country flags: rocket, trophy, gift, mosque, crescent, camel…) and 3D ICONS (120 objects, each also \"<name> clay\" — matt "
        "white, sits with any brand colour — \"gradient\" and \"premium\", black and gold); these are cut-out PNGs only "
        "256–400 px: ONE accent beside a headline, up to ~400 px, never a background; ILLUSTRATIONS (hand-drawn people and "
        "scenes — an svg node); PATTERNS (a pattern node) and museum ORNAMENT (Islamic tiles, carpets, textiles, carved "
        "panels — photos with their own background: `crop` them). A material alone can name an emoji (\"wood\" is a log): "
        "say \"wood texture\". Words can also be what the design is FOR — an occasion (ramadan, eid, national day, founding "
        "day, wedding, graduation), a subject (business, sale, education) or a mood (luxury, minimal, rustic) — and a row's "
        "first tags say it; `inscription` (writing on it), `alcohol` and `pork` stay out of a brief for the Gulf. A texture "
        "given no `w`/`h` fills the frame. It is saved to attachments/assets/; the result says which asset was taken "
        "and, when its licence asks one, the credit to keep with the design. `pick`:1 takes the next match. These are finish, "
        "not content: at most one texture or pattern and one or two objects in a design.\n"
        "  `shadow` is true or {\"blur\":40,\"y\":16,\"opacity\":0.25,\"color\"?,\"x\"?,\"spread\"?} "
        "— a drop shadow that lifts a card or button off the background.\n"
        "  DESIGN — every piece is new (`design-direction` is how): a concept found in THIS content (its objects, "
        "places, numbers, words), a direction taken as a starting point, a palette and type pair chosen for this "
        "piece, a composition the concept suggests and ONE signature detail — never a recipe, never what this "
        "workspace made last time (the skills and each render's reply list it). The floor under that: a strong "
        "hierarchy (a big headline 72–120px, a small eyebrow ~24px — letterSpacing 4–6 on Latin capitals only — "
        "a subtitle ~32px), a tight palette (a ground + a text colour + ONE accent), generous margins (~8–10% of "
        "the width). Not the stock AI look unless the person asks for it or the concept needs it: a soft glow or big faint ellipse in a "
        "corner, a dark field with one neon accent, a centred headline on a purple gradient, glass cards on a "
        "dark field. "
        "A pill button = a rect with radius = h/2, then a text with the SAME `pin` (or x, y), w, h and \"align\":\"center\", "
        "\"valign\":\"center\" — two nodes in one box, never a stack (a stack sets its children one after another, "
        "never on top of each other).\n"
        "  FONTS: any Google Font by its exact family name plus a style — \"Playfair Display "
        "Bold\", \"DM Sans Medium\", \"Montserrat Extra Bold Italic\", \"Bebas Neue\" — or "
        "{\"family\":\"Poppins\",\"style\":\"Semi Bold\"}; `weight` and `italic` work too; the "
        "default is Inter. A font file in the workspace works too, by its path (a `font`, or a theme's "
        "`heading` / `body`: \"events/gala/Rakkas-Bold.otf\"): that design is set in it; the brand's own "
        "fonts (brand/fonts) are ready by their family name. Pair a characterful headline face (a serif or display font) with a "
        "clean sans for body copy. Arabic text needs an Arabic font — Cairo, Tajawal, Almarai, "
        "IBM Plex Sans Arabic, Amiri, Noto Kufi Arabic, Readex Pro; any other face falls back "
        "to Noto Naskh Arabic. Arial / Helvetica / Times are swapped for their open twins. A "
        "font that doesn't exist is an error; a weight the family lacks falls back to Regular "
        "— the result tells you either way.\n"
        "  BRAND: if the workspace has a brand kit (brand/brand.yaml), what you leave out comes "
        "from it: a background `fill` → the brand primary, a shape `fill` → the accent, a text "
        "`font` → the brand heading face (display sizes, ≥48px) or body face — or write the "
        "brand's colours and fonts yourself. Text with no `color` gets white or near-black, "
        "whichever reads on its background.\n"
        "  LAYOUT: put text blocks in a stack. Text outside one needs room to WRAP — "
        "give any multi-word text a `w` and put the next node below the whole wrapped "
        "block. Every render and change comes back with a LAYOUT CHECK (overlapping text, text off or "
        "crowding an edge, text too small, low contrast on what's behind it). Text too small, and a colour "
        "that doesn't read on a plain colour behind it, it puts right by itself and says so; fix what "
        "else it lists before you present. Don't work out positions, contrast or minimum text sizes in your "
        "head — the check measures them after the render; fix what it reports, all in one edit. Look at a first "
        "render ONCE: when the check reports nothing and you see no fault (cut, overlapping, unreadable, off its "
        "margin, a typo), present it — no touch-up round for taste; \"could be better\" is not a fault.\n"
        "  RTL: for Arabic / Hebrew pin the block to the right (`top-right`, `right`, `bottom-right`), which "
        "sets its text `align` to the right edge — never the small `x` you'd use for left-aligned English (that "
        "runs the text off the right edge). Shaping, bidi "
        "(mixed digits / Latin) and diacritics are automatic, so write the text naturally "
        "— but skip `letterSpacing` on Arabic.\n"
        "- A presentation DECK: pass a deck of LAYOUTS — the normal way. You fill each slide's "
        "slots; the service lays them out, so every slide shares margins, title position, type "
        "scale, footer and page numbers, and nothing is placed by hand:\n"
        "    {\"deck\": {\"theme\": \"editorial\", \"look\"?: \"swiss\", \"footer\"?: {\"text\": \"Brewly · Seed 2026\"}, \"slides\": [\n"
        "      {\"layout\": \"title\", \"eyebrow\"?:, \"title\":, \"subtitle\"?:, \"meta\"?:, \"image\"?: \"attachments/hero.jpg\", \"notes\": \"…\"},\n"
        "      {\"layout\": \"bullets\", \"title\":, \"bullets\": [\"…\"], \"image\"?:, \"notes\": \"…\"}, … ]}}\n"
        "  Layouts and slots: title {eyebrow?, title, subtitle?, meta?, image? (full-bleed), align?:\"center\"} · "
        "section {number?, title, subtitle?} · agenda {title, items} · bullets {eyebrow?, title, subtitle?, "
        "bullets, image?} · two-column {title, left:{heading?, text|bullets}, right:{…}} · image-left / "
        "image-right {eyebrow?, title, text|bullets, image} · image {image, title?, caption?} (full-bleed "
        "photo) · quote {quote, author?, role?, image?} · stats {eyebrow?, title?, items:[{value, label}] "
        "(1–4)} · timeline {title, items:[{date, title, text?}] (2–6)} · table {title, columns, rows, "
        "caption?} · chart {title, chart:{kind, data, …chart keys}, caption?, takeaway?:{value?, text}} · "
        "team {title, people:[{name, role?, photo?}] (≤8)} · closing {title, subtitle?, cta?, contact?, "
        "qr?:\"https://…\"} · poll {question, options (2–6)} (a LIVE poll: when the deck is "
        "presented the audience votes from their phones — the presenter shows a join QR — and the bars "
        "fill live; exports show the empty poll) · custom {nodes, fill?, footer?} (a hand-built slide, for what no "
        "layout fits; `footer: true` gives it the deck's running head and page number, where every other slide has "
        "them — keep that band free and never draw your own). Every "
        "slide also takes notes, transition, id. Images are workspace paths.\n"
        "  Themes: minimal-light, minimal-dark, bold-gradient, editorial, corporate, tech-dark, warm, mono, "
        "\"brand\" (the workspace brand kit — the default when one exists), or overrides on a base: "
        "{\"base\":\"minimal-dark\",\"accent\":\"#f59e0b\",\"heading\":\"Sora Bold\"}.\n"
        "  LOOK — the theme is colours and faces; \"look\" is how the slides are COMPOSED, and it is what keeps "
        "one deck from being the same shape as the last: classic (titles at the head, a list, figures on cards) · "
        "editorial (large titles under a running head, hairlines, numbered rows, figures set as type, a centred "
        "quote) · swiss (each title in a column of its own beside the content, heavy rules, big numbers) · bold "
        "(big type, the accent laid on as fields: accent tiles, section and quote slides in the accent, a split "
        "title slide) · soft (centred titles, rounded cards, pills) · minimal (small titles, wide margins, "
        "hairlines, title slides on the paper). None given: a theme named for one gives it (editorial, tech-dark → "
        "swiss, warm → soft, mono → minimal, bold-gradient → bold), else what the piece says it is (a pitch → bold, "
        "a report → editorial, a guide → swiss, a training → soft) — but choose it yourself: classic only when "
        "asked for. A slide's \"style\" draws it another way "
        "than its look — vary them for rhythm: bullets list|rows|numbers|cards|plain · stats "
        "dividers|ruled|tiles|plain · two-column cards|ruled|contrast · quote mark|center|big|panel|card · "
        "agenda list|rows|tiles · timeline line|ruled|steps · table band|rules|soft. An Arabic slide is laid out "
        "right-to-left and an English one left-to-right, automatically; a slide mixing both (an Arabic "
        "headline over English bullets) follows the deck's `dir` — set \"dir\":\"rtl\" on an "
        "Arabic-first bilingual deck (else the language with more words decides). Keep slide text short — titles shrink to fit their place, "
        "and the layout check names anything that still doesn't fit.\n"
        "- A deck of hand-built frames (or a carousel), when you need full control:\n"
        "    {\"frames\": [ {\"size\":\"slide\", \"fill\":…, \"nodes\":[…], \"id\"?:\"cover\", "
        "\"title\"?:\"Cover\", \"notes\"?:\"what the presenter says\", \"transition\"?:\"fade|slide|none\"}, … ]}\n"
        "  one object per slide, every slide the SAME size. format \"pptx\" is one PowerPoint "
        "file — each slide's speaker `notes` and `transition` are written into it, and its text, "
        "rects, ellipses and lines stay editable there, charts and tables are PowerPoint's own "
        "(their data edits there), Arabic keeps its side (gradients, icons, SVG, photos and "
        "blurs become pictures, one element each; decor bleeding off a slide "
        "is cropped by the slide in the show). \"pdf\" is one page per slide, its words searchable. png / jpg / webp "
        "make it a carousel (an Instagram carousel: every slide downloads as its own image). The format says what it is "
        "and what the person downloads first — every design downloads as PowerPoint, PDF and images alike. "
        "Write notes for a talk deck. Every slide comes back to you to QA.\n"
        "  PAGES — one design, several VARIANTS of the same piece of work (a post, a story and a "
        "banner of one campaign; a light and a dark version): spec = {\"pages\":[{\"name\":\"Post\","
        "\"size\":\"square\",\"fill\":…,\"nodes\":[…]}, {\"name\":\"Story\",\"size\":\"story\",…}]} — each page "
        "a design of its own (its own size; or {\"name\", \"frames\":[…]} for a carousel), under a "
        "name no other page has. It is ONE file (<name>.fig) whose pages the user switches "
        "between in the editor, previews and downloads one at a time. Use pages when the user "
        "asks for the same thing in several formats or versions — not separate renders, and not "
        "for a deck's slides (those are `frames` / a `deck`). Lay each page out for ITS size: "
        "never the same coordinates on another shape.\n"
        "  A PDF COMPOSED PAGE BY PAGE (an activity book, a worksheet, a planner, a certificate, a menu, a programme) is `frames`, "
        "one per page at [1240,1754]: one design file, editable, downloaded as a PDF. Never a script or HTML for it.\n"
        "  A DOCUMENT — a report, a proposal, a white paper, a guide, a brochure, a CV: anything that "
        "is read on paper-sized pages as text that flows and comes out as a PDF — is spec = {\"document\": {\"title\", "
        "\"subtitle\"?, \"author\"?, \"date\"?, \"organization\"?, \"size\"?: \"a4\"|\"letter\"|\"a5\" "
        "(\"landscape\": true), \"theme\"?, \"look\"?: \"editorial\"|\"swiss\"|\"bold\"|\"soft\"|\"minimal\"|\"classic\", "
        "\"align\"?: \"start\"|\"justify\", \"measure\"?: \"full\"|\"set-in\"|\"hang\"|\"narrow\"|\"center\", \"paragraphs\"?: \"spaced\"|\"indent\", \"lines\"?: true|false, \"headings\"?: {\"weight\", \"size\": \"small\"|\"regular\"|\"large\", \"caps\", \"color\": \"ink\"|\"accent\"}, "
        "\"cover\"?: {\"style\": \"full\"|\"band\"|\"minimal\"|\"split\"|\"type\", "
        "\"eyebrow\"?, \"image\"?}, \"openers\"?: \"plain\"|\"band\"|\"page\", \"columns\"?: 1|2|3, "
        "\"sections\": [{\"title\", \"summary\"?, \"blocks\": […]}], \"back\"?: {\"title\", "
        "\"text\", \"contact\"}}}. You write the CONTENT, in order; the pages make themselves: text flows "
        "from page to page, a heading never ends a page, the contents page, running header and page "
        "numbers are added. A block is {\"<kind>\": …}: \"lead\" (the opening paragraph) · \"p\" (or a "
        "bare string; takes **bold**, *italic*, [links](https://…)) · \"h2\" · \"h3\" · \"bullets\" / "
        "\"numbered\": [..] · \"callout\": {title?, text, tone?} · \"quote\" + \"by\" · \"stats\": "
        "[{value, label}] · \"chart\": {kind, data} + \"title\", \"caption\" · \"table\": {columns, rows} + \"title\" "
        "/ \"caption\" · \"image\": \"path\" (or {\"stock\": \"query\"} / {\"asset\": \"…\"}) + \"caption\" — a photo is cropped "
        "to a band, a diagram or screenshot shown whole (\"fit\": \"cover\"|\"contain\" to say) · "
        "\"columns\": [[blocks],[blocks]] · "
        "\"cards\": [{icon?, title, text}] · \"pairs\": [[label, value]] · \"note\" (a source) · "
        "\"nodes\": [spec nodes] + \"h\" (a hand-built area) · \"break\". A `p` takes \"aside\": a short "
        "note in the margin beside it — and an h2 / h3 takes it at the far end of its line (a role's dates: "
        "{\"h3\": \"Lead designer — Brewly\", \"aside\": \"2021 – now\"}); a key a block doesn't read is said "
        "in the reply, not kept; `[^key]` in any text cites the document's \"footnotes\": {key: text} "
        "(numbered, set at the end of the section); \"numbering\": true numbers figures and tables, and \"figures\": true lists them with "
        "their pages after the contents (a long report with many of them); a chart "
        "or table can read a workspace spreadsheet instead of carrying its data — \"chart\": {kind, "
        "\"from\": \"data/sales.csv\", x?, y?: [columns]} · \"table\": {\"from\": \"data/sales.csv\", columns?, "
        "limit?} (.csv, .tsv, .xlsx). A section opens a new page, or runs on under a few lines left over "
        "(\"break\": \"page\" forces one, \"none\" never). Write it as a real document: "
        "open each section with what it found, real numbers, a caption on every chart and table, short "
        "paragraphs. The LOOK is yours to choose unless the user says: a theme — the workspace brand kit when "
        "there is one (the default), else one that fits the subject, its accent or fonts "
        "overridden ({base, accent, heading, body}) when that fits better — and a \"look\", how the pages are "
        "composed (choose it for this brief): classic (callouts, stats and cards on the surface) · editorial (numbers in small "
        "capitals, large quotes, unfilled cards) · swiss (a large section number, nothing filled) · bold (sections open on a "
        "field of the accent, accent tiles, filled callouts, dark cards) · soft (rounded panels with icons) · "
        "minimal (wide margins, small-capital headings, outlined callouts, no running head). A new document's text runs the "
        "page's full width from its normal edge with no indent: `align`, `measure` and `paragraphs` change that only when the "
        "person asks. `lines` and `headings` are tools, like a look or a cover: use them or not, differently each time, as this brief calls for. A callout, quote, "
        "stats, cards or table block takes \"style\" to be drawn another way: callout box|rules|top|fill|soft|outline "
        "· quote bar|pull|big|card|plain · stats cards|ruled|tiles|plain · cards fill|ruled|dark|soft|outline · "
        "table band|rules|accent|zebra. The cover sets the tone (the look's when none is given): "
        "\"full\" (the theme's dark colour — or a photo, \"image\" — the title at the foot), \"split\" (the "
        "title on a dark panel beside a full-height photo), \"type\" (the whole page in the accent, the "
        "title large: no photo needed), \"band\", \"minimal\" (quiet: a letterhead, a legal paper); and "
        "\"openers\": \"band\" opens each section on a band of the dark colour — for a report meant to "
        "look designed, where \"plain\" is the sober choice — and \"openers\": \"page\" gives each section "
        "a chapter page of its own (its number, its title, and its \"summary\": one line of what it holds): "
        "for a long report or a book-like document, not a short one. \"columns\": 2 sets the text in two "
        "columns — a newsletter, a magazine piece, a paper (3 for a dense bulletin or a reference sheet); what is "
        "wide (a section's opening, its lead, charts, tables, stats) spans them, and the columns are evened out by "
        "themselves. The PDF carries the document's title, `author` (else `organization`) and subtitle as its own; "
        "give \"lang\" (\"en\", \"fr\", …) for its language — Arabic is known without. It is ONE file, <name>.fig, "
        "its source kept in it, and the person downloads it as a PDF; every page comes back to you to QA (past twelve pages: the first "
        "four to read, the rest small on contact sheets — look at how each is laid out). A small fix on one page is "
        "an `edit` (ops with `frame`: the page, from 0). Anything that changes the length is made on the "
        "document itself, and only the part that changes is sent: update_section {name, number, section: "
        "{title?, blocks?}} · add_section {name, section, at?} (several in one call, in order: sections: [section, …]) · "
        "move_section {name, number, to} · "
        "delete_section {name, number} · update_document {name, document: {title?, theme?, cover?, …}} — "
        "`inspect` lists its sections; it is rendered again in place (the earlier version is kept). Or "
        "the whole render again with \"replace\": true. Never a new name for a change. If the user edited "
        "its pages by hand since the last render, the tool says what they changed instead of rendering: keep "
        "their wording in what you send, tell them what can't be kept, then repeat with \"discard_edits\": true. "
        "A one-page CV, a letter, an invoice, a brief has no cover page: \"cover\": false — its title heads "
        "page 1 (\"kind\": a small label over it; \"meta\": a line under it, e.g. contact details), sections "
        "run on under compact headings, and a few lines too many for the page are set a little tighter to fit. "
        "When it must fit a number of pages — a one-page CV — say \"max_pages\": 1: its type is set smaller, "
        "down to 85%, until it does, and the reply says if even that isn't enough (then cut content, once).\n"
        "- extract {path, name?} — an EXISTING PDF taken apart to be redesigned: its text page by page "
        "(in reading order, its tables as they are laid out; a long one a few pages at a time — the reply "
        "says how to read on: \"pages\": \"5-12\"), and its pictures saved into "
        "<name>-assets/ beside it to use again; then write it as a document. A chart or diagram drawn in "
        "the PDF is not among its pictures: extract {path, page: N} shows that page, and with "
        "\"area\": [left, top, width, height] (parts of the page, 0 to 1) cuts the figure out and saves it. "
        "A scan, or text the reply says can't be trusted, is read from its pages the same way.\n"
        "- import {path, name?} — a PowerPoint deck the person BROUGHT (.pptx) opened as a design to change: every "
        "slide drawn as PowerPoint draws it and every shape named after its PowerPoint shape (inspect lists them), "
        "saved as ONE file, <name>.fig (the deck's own name when none is given), open on the canvas. Then change it "
        "with `edit` and the slide actions, as any deck. Use it whenever they want an uploaded deck edited, "
        "translated, restyled, extended or fixed — never rebuild it with render; a script over the .pptx only "
        "when they need their own file kept exactly as it was apart from the change. The reply says what didn't come through (animations, some effects, fonts that aren't open): tell "
        "them once. The same file imported again only points at its design; \"replace\": true brings it in again over it.\n"
        "  A Figma design saved as <name>.figma.zip (what a Figma export tool writes) imports the same way, as an "
        "editable copy of its pages and layers: never rebuild one from a description or a picture of it.\n"
        "- script {script, name, format?} — escape hatch: a raw Figma "
        "plugin-API script for what the spec can't express. It MUST end with "
        "`console.log('__FRAME__'+frame.id)` naming the frame to export. It MAKES A NEW design — it never "
        "reads or changes one: to look at a design use `inspect`, to change it `edit`.\n"
        "- Change a DECK's slides (name = the deck): add_slide {name, slide, at?}, or several in one call, "
        "in order: {name, slides: [slide, …], at?} · update_slide {name, number, slide} (rebuild it: take "
        "its layout `source` from inspect and change what you need) or {name, number, notes?|title?|transition?} "
        "· move_slide {name, number, to} · duplicate_slide {name, number} · delete_slide {name, number}. "
        "Slides are numbered from 1; a new slide takes the deck's theme and footer, and page numbers follow "
        "any change. Added slides come back as their layout check, with a picture only of a slide it still "
        "flags; a rebuilt slide comes back as a picture. Use these, not a re-render, to change a deck's "
        "structure; `edit` ops still tweak nodes on a slide.\n"
        "- inspect {name, page?} — the design's frames and every node by name (its `id`, else "
        "text-1, rect-2…), with its box, text, font and colour. Do this before an edit you "
        "can't name from the spec you wrote. A deck, a document or a carousel comes back with every "
        "slide or page as well, small on one sheet: the whole of it at a glance. A design with several pages "
        "lists them, and shows ONE: `page` (its name), the first when you give none. A message that carries "
        "\"[Selected in <name>.fig › <frame>: <node> (<type>), …]\" is the person "
        "pointing: \"this\" / \"the selection\" means those nodes — edit them by those names "
        "(\"[… page \"Story\" › …]\" says which page they are on: pass it as `page`).\n"
        "- export {name, format, page?, slide?} — a design you ALREADY have, as another file: pdf, pptx, png, jpg, "
        "webp or svg, made from its saved .fig as it is now — with everything changed since, by you or by "
        "hand in the editor. When the user wants the same design in another format (\"send me this as a "
        "PDF\", \"I need the slides as images\"), use this, NOT render: a render makes a second design from "
        "the spec, without those changes. A deck as png / jpg is an image a slide; `slide` (from 1) exports that slide "
        "alone; `page` exports one page. "
        "Export only when the person asks for a file (or you must attach or send one) — never to deliver, and never "
        "\"so they have a PNG to post\": the design is already open on the canvas, and the person downloads every "
        "format from there. Each export is a wait, again after every edit to keep it in step. Exporting again "
        "replaces the earlier copy.\n"
        "- A design as a file (name = the design): rename {name, new_name} · duplicate {name, new_name?} — a "
        "copy to change freely (a variant in another language, a second direction) · delete {name} — to the "
        "trash, where the user can restore it · versions {name} — its earlier versions (every edit and save "
        "keeps one) · restore {name, version} — go back to one (what it is now is kept as a version). A design "
        "is ONE file: nothing beside it moves with it.\n"
        "- comments {name} — what the people working on a design pinned on it: each comment's number, the "
        "slide and point it is on, who wrote it, the replies. With `number`: answer it (`reply`: your words) "
        "and/or close it (`resolve`: true; false opens it again). `inspect` lists the open ones of a page, "
        "each with the part it sits on. Asked to address the comments: read them, make each change (`edit`, "
        "or a slide / section action), then reply saying what you did and resolve it — one that needs the "
        "person's decision gets a reply and stays open.\n"
        "- edit {ops, name, page?, intent?} — change a design you rendered (<name>.fig) with "
        "named operations, applied in order: "
        "[{\"op\":\"set_text\",\"node\":\"headline\",\"text\":\"New\"}, "
        "{\"op\":\"style\",\"node\":\"headline\",\"color\":\"#f5a623\",\"font\":\"Playfair Display Bold\"}, "
        "{\"op\":\"move\",\"node\":\"cta\",\"dy\":40}, {\"op\":\"add\",\"node\":{…a spec node…}}] — "
        "the full list is in the `ops` field. Ops paint, set fonts and lay out exactly as a "
        "render does. A node is named as `inspect` lists it — an icon, an SVG, a QR code, a "
        "list, a table and a chart are each ONE part (icon-1, qr-1, chart-1): moved, copied, "
        "removed and recoloured whole; an icon or QR is resized with `resize`. The edit is "
        "applied to the saved design first: names that don't exist are ONE error naming all "
        "of them and listing the parts that do, and nothing changes; on success the "
        ".fig is saved, and the edited design comes back to you to "
        "check (more than two slides changed: small, on one sheet), with a layout check. If the design is open, the user WATCHES a labeled "
        "'Super' cursor replay the change live — pass a short `intent` ('making the "
        "headline gold') shown on it. Use `edit` to tweak a design ('bigger headline', "
        "'move the button down'); `render` to CREATE one. A chart's or table's DATA (values, "
        "labels, rows) changes by rebuilding it — update_slide with the new data, or a new render "
        "— never by moving its bars one by one (that chart then goes into PowerPoint as shapes). "
        "`name` is the design's name, as its render's reply gave it. An edit is made on ONE page — `page`, the first when absent; the same "
        "node name on another page is another node. Page ops (in `ops`) change the pages "
        "themselves: page_add {name, spec} (a new variant, `spec` as in render), page_duplicate "
        "{page?, name?} (a copy to restyle — the ops after it in the same edit land on the copy), "
        "page_rename {page?, name}, page_delete {page?}.\n"
        "  For what ops can't do, `edit` also takes a raw `script` instead: a Figma "
        "plugin-API snippet mutating the document (figma.currentPage.findOne(…)); set "
        "`figma.currentPage.selection` to what you change. Fonts there are "
        "{family:'Poppins',style:'Semi Bold'} (spaced style names); `textAlignHorizontal` "
        "follows the text's direction (on Arabic 'LEFT' is the right side).\n\n"
        "`format` is png (default), jpg, webp, svg, pptx (PowerPoint) or pdf — pptx or pdf "
        "for a deck. `name` is the design's path without `.fig`: `launch` saves launch.fig in the folder the "
        "person has open (else at the top of the workspace), `clients/acme/pitch` saves it there — put it where "
        "it belongs, beside the work it is part of. A design is ONE file, `<name>.fig`, and it opens on the "
        "canvas: the person watches it being made, then sees it as a preview to page through, present and "
        "download (PowerPoint, PDF, images or the design file); nothing is written beside it. Every render "
        "also comes back to YOU as an image (a deck: every slide) — look at it and "
        "fix what's off before you present it. A fresh "
        "`render`/`script` never overwrites an earlier design: if the name is taken it gets a numeric suffix "
        "(`launch-2`). Another round of the SAME design (the user's feedback, a redo) is that design, not a new "
        "file: change it with `edit`, or render it again under its name with \"replace\": true. Every version of "
        "it is kept in its history, so never a `-2` or `-v2` copy to keep the old one; `duplicate` only when the "
        "user wants both. A CHANGE THE PERSON ASKS FOR is fast: ONE `edit` with every op it needs — the design as "
        "it is now comes with their message, so no `inspect` first; colours are `recolor`, a bigger or longer part "
        "is one `style` / `set_text` (pinned parts stay pinned: never move the others to make room); never render "
        "it again for a change an edit can make. Then stop, unless the edit's layout check reports a fault."
    ),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["render", "script", "edit", "inspect", "add_slide", "update_slide", "move_slide", "duplicate_slide", "delete_slide",
                                              "add_section", "update_section", "move_section", "delete_section", "update_document", "extract",
                                              "import", "export", "rename", "duplicate", "delete", "versions", "restore", "comments", "assets", "skill"],
                   "description": "`render` a JSON spec (normal), run a raw `script` (escape hatch), `inspect` a rendered design (its frames and named nodes; a document's sections), `edit` it (checked, saved, replayed live in the editor), change a deck's slides: add_slide / update_slide / move_slide / duplicate_slide / delete_slide, change a document: add_section / update_section / move_section / delete_section / update_document, `extract` an existing PDF's text and pictures, `import` a PowerPoint deck the person brought to change it, `export` a saved design as another file, handle a design as a file: rename / duplicate / delete / versions / restore, or read and answer the `comments` people pinned on it; `assets` lists the media library's pictures (`query`, `kind`) and `skill` loads this tool's skills (`skill`) — nothing is made."},
        "skill": {"type": ["string", "array"], "items": {"type": "string"}, "description": f"For `skill`: the skills to load, in one call — {', '.join(SKILLS)}."},
        "query": {"type": "string", "description": "For `assets`: words to look for in the media library — a thing (paper, marble, rocket, people…), an occasion (ramadan, national day…) or a mood (luxury, minimal…); none lists all of a `kind`."},
        "kind": {"type": "string", "description": "For `assets`: one kind only — texture, pattern, emoji-3d, icon-3d, illustration or art."},
        "new_name": {"type": "string", "description": "For `rename`: the design's new name. For `duplicate`: the copy's name (default <name>-copy)."},
        "version": {"type": ["string", "integer"], "description": "For `restore`: the version to go back to — its id from `versions`, or its place there (1 = the newest)."},
        "section": {"type": "object", "description": "For add_section / update_section: the section {title, blocks: […]}. update_section takes just the keys that change — {blocks} rewrites it, {title} renames it."},
        "sections": {"type": "array", "items": {"type": "object"}, "description": "For add_section: several sections added in one call, in order, each as `section` is; the document is laid out once. With `at`, the first lands there and the rest follow it."},
        "document": {"type": "object", "description": "For update_document: the document's own keys that change — title, subtitle, author, date, theme, look, cover, size, footnotes, numbering… (null removes one). Not its sections."},
        "path": {"type": "string", "description": "For `extract`: the PDF in the workspace, e.g. attachments/report.pdf. For `import`: the PowerPoint file, e.g. attachments/pitch.pptx, or a .figma.zip."},
        "page": {"type": ["string", "integer"], "description": "For `inspect` / `edit` on a design with several pages: the page's name (default: the first page). For `extract`: the PDF's page to look at, a number from 1."},
        "area": {"type": "array", "items": {"type": "number"}, "description": "For `extract` with `page`: the part of that page to cut out and save as a picture — [left, top, width, height], each a part of the page from 0 to 1."},
        "pages": {"type": ["string", "integer"], "description": "For `extract`: read on in a long PDF — the pages whose text to show, e.g. \"5-12\" (the reply says which are left)."},
        "replace": {"type": "boolean", "description": "For `render`: render the design again under its SAME name, in place of a new one beside it; the earlier version is kept in its history. For `import`: bring the deck in again over the design `name`."},
        "discard_edits": {"type": "boolean", "description": "For a document's re-render (`replace`, or a section action) after the tool said its pages were edited by hand since the last render: true once those edits are accounted for — their wording put into what you send, the user told what can't be kept."},
        "slide": {"type": "object", "description": "For add_slide / update_slide: the slide — a layout slide {layout, …slots, notes?} laid out with the deck's own theme and footer, or a hand-built one {nodes, fill?}. update_slide replaces the slide whole: start from its `source` in inspect and change what you need."},
        "slides": {"type": "array", "items": {"type": "object"}, "description": "For add_slide: several slides added in one call, in order, each as `slide` is. With `at`, the first lands there and the rest follow it."},
        "number": {"type": "integer", "description": "For update_slide / move_slide / duplicate_slide / delete_slide: the slide's number, from 1. For update_section / move_section / delete_section: the section's. For `comments`: the comment's (its #)."},
        "reply": {"type": "string", "description": "For `comments` with `number`: your answer to that comment — what you changed, or what you need to know."},
        "resolve": {"type": "boolean", "description": "For `comments` with `number`: true closes the comment (its change is made), false opens it again."},
        "to": {"type": "integer", "description": "For move_slide / move_section: the position it moves to, from 1."},
        "at": {"type": "integer", "description": "For add_slide / add_section: the position of the new one, from 1 (default: the end)."},
        "notes": {"type": "string", "description": "For update_slide without `slide`: the slide's new speaker notes (also `title`, `transition`)."},
        "title": {"type": "string", "description": "For update_slide without `slide`: the slide's title (its name in the deck viewer)."},
        "transition": {"type": "string", "enum": ["fade", "slide", "none"], "description": "For update_slide without `slide`: how the slide enters when presented."},
        "ops": {"type": "array", "items": {"type": "object"},
                "description": "For `edit`: operations by node name (see `inspect`), applied in order — set_text {node,text}; style {node, color?, fill?, font?, size?, weight?, italic?, opacity?, radius?, align?, valign?, letterSpacing?, lineHeight?, stroke?, strokeWeight?}; move {node, x?, y?, dx?, dy?} (a stack's id moves the whole block; a node in a stack moved on its own leaves it); resize {node, w?, h?, valign?} (on a text, `h` with valign \"center\" or \"bottom\" is the box it is set in — a label on its band, given the band's y and h; without valign a text's height follows its words; a text set in a box keeps it through a resize); delete {node}; duplicate {node, dx?, dy?, id?} (in a stack, the copy is its next item); replace_image {node, src} (or `stock` / `asset` in place of `src`); add {node:<spec node>, frame?}; background {fill, frame?} — the slide's OWN fill: a colour, {\"gradient\": [...]} or \"none\" (never cover a slide with a full-size rect); recolor {from, to, frame?} — every use of one colour (fills, outlines, text and its runs, gradient stops, the slide's own fill) becomes another: a palette change (\"a deep green background\", an accent that reads on it) is a few recolor ops, never the design rendered again. `frame` (slide index from 0) narrows a name to one slide. Pages: page_add {name, spec}; page_duplicate {page?, name?}; page_rename {page?, name}; page_delete {page?}."},
        "spec": {"type": "object", "description": "For `render`: a single design {size, fill, nodes}; several variants of one design as pages {pages:[{name, size, fill, nodes}]}; a document (a report or any PDF that flows over pages) {document:{title, sections:[{title, blocks:[…]}]}}; a presentation as a deck of layouts {deck:{theme, look?, footer?, slides:[{layout, …slots, style?, notes}]}} (the normal way for decks); or hand-built frames {frames:[...]} (one per slide, all one size, each with optional id/title/notes/transition; export pptx or pdf, or png for a carousel); size is [W,H] or a preset (square, post-portrait, story, reel, slide, wide, x-post, a4-poster). Nodes are text/rect/ellipse/line/image/stack (image `src` = a workspace file; a stack lays out `children` from their measured sizes); a fill or text color is a solid \"#hex\" or a gradient {gradient:[...],angle}; nodes take opacity, shadow, and shapes take stroke/strokeWeight."},
        "script": {"type": "string",
                   "description": "For `script`: a Figma plugin-API script ending in console.log('__FRAME__'+id). For `edit`: a snippet mutating the open doc that also sets figma.currentPage.selection to the changed node(s). Scripts may use only `figma` (and `console`): no `this`, globals, network, eval/Function or `.constructor` — anything else is refused before it runs."},
        "intent": {"type": "string",
                   "description": "For `edit`: a short label of the change (e.g. 'making the headline gold') shown on the live 'Super' cursor."},
        "name": {"type": "string", "description": "The design's path without `.fig`: `launch` (in the folder the person has open) or `clients/acme/pitch`. For a design you made, its name as the reply gave it."},
        "format": {"type": "string", "enum": ["png", "jpg", "webp", "svg", "pptx", "pdf"],
                   "description": "What it is (default png): pptx or pdf for a deck, png for a post or a carousel. For `export`: the file written."},
        "scale": {"type": "integer", "description": "For `export`: raster scale for png/jpg/webp (default 2 = @2x)."},
    }, "required": ["action"]}
}

# ---- On-demand instructions ----
# The definition is ~29k chars; with DESIGN_INSTRUCTIONS=on-demand a chat carries the short form
# until `design_wanted`, then the full one byte for byte (swapped in harness/main.py).
# DESIGN_LOADED is which form the model saw; `_exec_design` reads it.

DESIGN_LOADED = contextvars.ContextVar("design_loaded", default=True)
# Has this chat loaded the tool's skills? Set by the loop before its tools run; a render without
# them says which to load. Unset (a test, a caller with no chat) counts as loaded: nothing is said.
DESIGN_SKILLED = contextvars.ContextVar("design_skilled", default=True)


def design_skills_loaded(messages):
    """Has this chat loaded any of the Design tool's skills — by a `skill` call, or given with a message
    (design.run.design_preload)?"""
    for m in messages:
        content = m.get("content")
        if m.get("role") == "user":
            texts = [content] if isinstance(content, str) else [
                b.get("text") or "" for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
            if any('<design-skill name="' in t for t in texts):
                return True
            continue
        if m.get("role") != "assistant" or not isinstance(content, list):
            continue
        if any(isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "design"
               and str((b.get("input") or {}).get("action") or "").lower() == "skill" for b in content):
            return True
    return False


# The skills given with a message in this chat (set by the loop): a `skill` call for them is answered in a line, not
# with their whole text again. Only these: a skill a call returned may since have been cleared from an old result.
DESIGN_GIVEN = contextvars.ContextVar("design_given", default=frozenset())
_GIVEN_SKILL = re.compile(r'<design-skill name="([\w-]+)">')


def design_skills_given(messages):
    """The names of the Design skills given with the person's messages in this chat (design.run.design_preload)."""
    names = set()
    for m in messages:
        content = m.get("content")
        if m.get("role") != "user" or not isinstance(content, list):
            continue
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text" and str(b.get("text", "")).startswith("[The Design skills"):
                names.update(_GIVEN_SKILL.findall(b["text"]))
    return frozenset(names)


# What the person wrote in this chat (set by the loop): a theme they name, or its glow, is theirs to keep.
DESIGN_HEARD = contextvars.ContextVar("design_heard", default="")
_ATTACHED = re.compile(r"\[(?:Attached:|The user attached)[^\]]*\]")


def person_words(messages):
    """The person's own messages, as text: not the tool results the loop hands back as user turns."""
    out = []
    for m in messages or []:
        c = m.get("content")
        if m.get("role") != "user":
            continue
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, list) and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            out += [str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
    return _ATTACHED.sub("", "\n".join(out)).strip()      # a file's name isn't something they said (an Arabic name, an English brief)


# The person's latest message, what a new design is held against (brief.py).
DESIGN_ASK = contextvars.ContextVar("design_ask", default="")
DESIGN_CHECKED = contextvars.ContextVar("design_checked", default=True)


def person_last(messages):
    """The person's latest message, as text."""
    for m in reversed(messages or []):
        said = person_words([m]) if m.get("role") == "user" else ""
        if said.strip():
            return said
    return ""


def design_checked(messages):
    """Nothing to hold: this turn was held once already (never twice: it is theirs to overrule), or the chat made a design
    in an earlier turn, whose language and names are settled (a new size of an Arabic post asked for in English)."""
    this_turn = True
    for m in reversed(messages):
        content = m.get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if this_turn:
            if m.get("role") == "user" and not any(b.get("type") == "tool_result" for b in blocks):
                this_turn = False
            elif any(b.get("type") == "tool_result" and "Not run: check it against the brief" in str(b.get("content")) for b in blocks):
                return True
        elif any(b.get("type") == "tool_use" and b.get("name") == "design"
                 and str((b.get("input") or {}).get("action") or "render").lower() not in ("skill", "guide") for b in blocks):
            return True
    return False


# Has this turn looked up what it is about to design? Set by the loop, read by `_exec_design`: a new design is
# held once until it has, and a search that fails or finds nothing never stops the work.
DESIGN_RESEARCHED = contextvars.ContextVar("design_researched", default=True)
_RESEARCH_FIRST = (
    "Not run: research first. Nothing was made. Make two or three `web_search` calls now, in one message: the "
    "subject's real facts and places, how this kind of piece is done well, and what its audience expects. Then call "
    "`design` again with this design made better by what you found. Search the public subject only, never private "
    "names or figures, and keep everything the person asked for exactly as they asked: their names spelled as they "
    "wrote them, even if a similar company turns up, and the words in their language. Put no figure, address, date or "
    "result on it that neither they nor a source you read gave. If the search fails or finds nothing, render anyway: "
    "this note comes once a turn.")

# Said where the design instructions are loaded, in a turn that hasn't searched: the agent planned a whole post
# (49 s, its coordinates and all) and only then searched, and planned it again from what it found.
_SEARCH_NOW = (
    "Search FIRST, before you plan this design: make your two or three `web_search` calls now, in one message (the "
    "subject's real facts, how this kind of piece is done well), then plan it ONCE from what you found. A new design "
    "rendered before a search is held anyway, so a plan made before the search is made twice.")


def design_researched(messages, tools):
    """Is a new design clear to render: no search tool here, or this turn has searched, or been told to once?"""
    if not any(isinstance(t, dict) and t.get("name") == "web_search" for t in tools):
        return True
    for m in reversed(messages):
        content = m.get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if m.get("role") == "user" and not any(b.get("type") == "tool_result" for b in blocks):
            return False                                      # the person's message: this turn starts here
        for b in blocks:
            if b.get("type") in ("tool_use", "server_tool_use") and b.get("name") in ("web_search", "web_fetch"):
                return True
            if b.get("type") == "tool_result" and "Not run: research first" in str(b.get("content")):
                return True
    return False


# The folder the person has open in Files: where a design named without a folder is saved.
DESIGN_FOLDER = contextvars.ContextVar("design_folder", default="")

_DESIGN_SHORT = (
    "Design: make and change visual work, shown to the user on the canvas — a social post, a poster, a "
    "banner, a carousel; a slide deck (PowerPoint / PDF); a document that flows over pages (a report, a "
    "proposal, a CV, a newsletter — as a PDF); several variants of one design; and edits to any design "
    "already made (a .fig: text, colours, layout, slides, sections). It can also take an existing PDF apart "
    "to redesign it, and open a PowerPoint deck the person brought (.pptx) to change it.\n\n"
    "This is the SHORT form of the tool — how a design is written is not in it. Before your first use of it "
    "in a chat, call it with {\"action\": \"guide\"}: its full instructions load into this description. Then "
    "make the call you meant. (A call made before that is not run — it loads the instructions and asks you "
    "to call again.) Its skills — " + ", ".join(SKILLS) + " — load with {\"action\": \"skill\", \"skill\": "
    "[…]}, which loads the full instructions too."
)
_GUIDE_LOADED = ("Design's instructions are loaded: this tool's description now holds them in full — how a "
                 "design is written, deck layouts and themes, documents, edits and the rest. Read them, then "
                 "call `design` again with what you want made. Nothing was made or changed by this call.")
_GUIDE_NOT_RUN = "Not run — this call was made before the tool's instructions were loaded. " + _GUIDE_LOADED

# wide on purpose: a false match costs the full definition, a miss one extra `guide` call
_DESIGN_WORDS = re.compile(
    r"\b(design\w*|redesign\w*|poster|flyer|banner|infographic|brochure|logo|mock-?up|thumbnail|carousel|"
    r"slides?|deck|presentation|pitch|powerpoint|pptx|keynote|pdf|report|proposal|white ?paper|one[- ]pager|"
    r"newsletter|cv|resume|résumé|certificate|invitation|business card|social (?:media )?post|instagram|linkedin post)\b",
    re.I)
_DESIGN_WORDS_AR = ("تصميم", "صمم", "صمّم", "بوستر", "ملصق", "بانر", "إنفوجرافيك", "انفوجرافيك", "بروشور", "كتيب", "شعار",
                    "عرض تقديمي", "شرائح", "شريحة", "عرضا", "عرض ", "تقرير", "مقترح", "سيرة ذاتية", "السيرة الذاتية",
                    "شهادة", "دعوة", "منشور", "كاروسيل", "بي دي اف", "بوربوينت", "باوربوينت")


def design_called(messages):
    """Has this chat called the Design tool — the guide included?"""
    for m in messages:
        if m.get("role") != "assistant" or not isinstance(m.get("content"), list):
            continue
        if any(isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "design" for b in m["content"]):
            return True
    return False


def design_wanted(messages):
    """Does this chat design? A Design call, a `.fig` path, or design words in the transcript."""
    if design_called(messages):
        return True
    for m in messages:
        if m.get("role") != "user":
            continue
        content = m.get("content")
        texts = [content] if isinstance(content, str) else [
            b.get("text") or "" for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
        for text in texts:
            if ".fig" in text or _DESIGN_WORDS.search(text) or any(w in text for w in _DESIGN_WORDS_AR):
                return True
    return False


def _design_short():
    """The short form: every parameter kept by name and type, so no call is unknown to the schema."""
    props = {}
    for key, schema in _DESIGN_TOOL["input_schema"]["properties"].items():
        props[key] = {k: schema[k] for k in ("type", "enum", "items") if k in schema}
    props["action"]["description"] = (
        "guide — load this tool's full instructions (first). Then: render, edit, inspect, extract, import, script, "
        "add_slide, update_slide, move_slide, duplicate_slide, delete_slide, add_section, update_section, "
        "move_section, delete_section, update_document, export, rename, duplicate, delete, versions, restore, comments, assets, "
        "skill (loads this tool's skills, and its instructions with them).")
    return {**{k: v for k, v in _DESIGN_TOOL.items() if k not in ("description", "input_schema")},
            "description": _DESIGN_SHORT,
            "input_schema": {"type": "object", "properties": props, "required": ["action"]}}


_DESIGN_TOOL_SHORT = _design_short()


def design_tool(loaded=True):
    """The Design tool as a chat carries it: whole, or — until it designs — short."""
    return _DESIGN_TOOL if loaded else _DESIGN_TOOL_SHORT
