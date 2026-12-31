"""The Design tool's `import` action: a PowerPoint deck the person brought, opened as a design to change.

The service (cycls-design `POST /import`) reads the .pptx into a design — every slide a frame, drawn as
PowerPoint draws it, every shape named after its PowerPoint shape — up to 60 slides a call. The parts are
asked for here, not by the model, and the design is written only when the whole deck is in. A file already
brought in points at its design instead of making a second one: an import asked for again is no new work."""
import asyncio, base64, hashlib, json, pathlib
from ..paths import _resolve_path
from .images import _DESIGN_QA_MAX, _DESIGN_QA_SLIDES

DECK_SUFFIXES = (".pptx", ".pptm", ".ppsx", ".ppsm", ".potx", ".potm")   # PowerPoint's own (OOXML) files
_SERVICE_BODY = 30 << 20     # the service's request limit (cycls-design LIMITS.body)
_IMPORT_MAX = 22 << 20       # a deck, base64 in one request, under that
_IMPORT_PARTS = 8            # requests for one deck: up to 480 slides at 60 a part
_INDEX = (".cache", "design", "imports.json")   # a deck's sha256 → the design it was brought in as


def _fits(*parts):
    """Whether these go in one request, base64, under the service's limit (a megabyte kept for the rest)."""
    return sum(map(len, parts)) * 4 // 3 + (1 << 20) <= _SERVICE_BODY


def _index_path(root):
    return pathlib.Path(root, *_INDEX)


def _imported_as(root, sha):
    """The design a file with this sha256 was brought in as, while it is still there; else None."""
    try:
        rel = json.loads(_index_path(root).read_text(encoding="utf-8")).get(sha, {}).get("fig")
    except (OSError, ValueError, AttributeError):
        return None
    return rel if isinstance(rel, str) and (pathlib.Path(root) / rel).is_file() else None


def _remember(root, sha, fig_rel, src):
    path = _index_path(root)
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
        index = index if isinstance(index, dict) else {}
    except (OSError, ValueError):
        index = {}
    index[sha] = {"fig": fig_rel, "source": src}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.part")
    tmp.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


_ORIGINALS = (".cache", "design", "decks")   # each deck brought in, as it came: <sha256>.pptx


def _keep_original(root, sha, data):
    """The file as it came in, kept where the person's moving or deleting their upload doesn't reach it: a
    PowerPoint export of its design is that file with the changes written in (cycls-design writeback)."""
    path = pathlib.Path(root, *_ORIGINALS, f"{sha}.pptx")
    if path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.part")
    tmp.write_bytes(data)
    tmp.replace(path)


async def original_for(root, fig, user_id=None):
    """The file an imported design came from (its record names its sha256), to export it back into; None for a
    design that wasn't imported, whose file isn't kept, or that with it would be over what one request carries.
    A workspace that never imported a deck asks the service nothing."""
    from cycls._agent import design
    store = pathlib.Path(root, *_ORIGINALS)
    if not await asyncio.to_thread(lambda: store.is_dir() and any(store.glob("*.pptx"))):
        return None
    try:
        sha = ((await design.outline(fig, user_id=user_id)).get("keep") or {}).get("imported", {}).get("sha256")
    except Exception:            # (the export that follows says what is wrong with the service, if anything is)
        return None
    path = store / f"{sha}.pptx" if isinstance(sha, str) and sha.isalnum() else None
    if not path or not await asyncio.to_thread(path.is_file):
        return None
    data = await asyncio.to_thread(path.read_bytes)
    return data if _fits(data, fig) else None


def written_said(written, fmt="pptx"):
    """What the service said of a PowerPoint export (`written`), for the model: the person's own file with the
    changes written in, or the deck written anew and why."""
    if not written:
        return ""
    why = "; ".join(str(w) for w in (written.get("why") or [])[:6])
    if written.get("rebuilt"):
        return (f" It was written anew from the design, not into the person's own file, because {why or 'of a change'} "
                f"— what came in from their file and what was changed are in it, but its masters and animations are "
                f"the design's. Say so if they need their own file.")
    nums = lambda key: ", ".join(map(str, written.get(key) or []))
    bits = [f"slides {nums('changed')} changed" if written.get("changed") else "",
            f"slides {nums('copies')} copies" if written.get("copies") else "",
            f"{written['removed']} slide{'s' if written.get('removed') != 1 else ''} deleted" if written.get("removed") else ""]
    done = "; ".join(b for b in bits if b) or "nothing changed"
    remade = (f" Slides {nums('remade')} are made anew from the design inside it ({why}): their own drawing, laid on "
              f"their layout with the background graphics hidden, its shapes partly pictures and their animations gone "
              f"— tell the person which, in a line." if written.get("remade") else "")
    return (f" It is the person's own file with the changes written in ({done}); every other slide, its masters, "
            f"animations and fonts are exactly as they brought them.{remade}")


def _mb(n):
    return f"{n / 1048576:.1f}".rstrip("0").rstrip(".")


def _how_to_change(fig_rel, name):
    return (f"It is the person's own deck, drawn as PowerPoint draws it, and every shape on it is named after its "
            f"PowerPoint shape: `inspect {{\"name\": {json.dumps(name, ensure_ascii=False)}}}` lists them, slide by slide, "
            f"with their text. Change what they ask with `edit` — ops by those names, `frame` the slide from 0 — and "
            f"its slides with add_slide (laid out in the deck's own colours and fonts) / move_slide / duplicate_slide / "
            f"delete_slide / update_slide {{number, notes|title}}. update_slide with a `slide` replaces that slide with "
            f"one of Design's layouts: only when they want it redesigned. {fig_rel} is the deck from now on — don't "
            f"import the file again.")


def _looked_at(r, unit):
    """An import's first frames as image blocks, the rest small on contact sheets, within what one reply carries."""
    blocks, total = [], 0
    def add(label, jpg):
        blocks.extend([{"type": "text", "text": label},
                       {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.b64encode(jpg).decode()}}])
    for n, jpg in enumerate(r["previews"][:_DESIGN_QA_SLIDES], 1):
        if blocks and total + len(jpg) > _DESIGN_QA_MAX:
            break
        total += len(jpg)
        add(f"{unit} {n}:", jpg)
    for span, jpg in zip(r.get("sheet_pages", []), r.get("sheets", [])):
        if total + len(jpg) > _DESIGN_QA_MAX:
            break
        total += len(jpg)
        add(f"{unit}s {span[0]}–{span[1]}, small:", jpg)
    return blocks


async def _import_deck(inp, workspace, name):
    """`import {path, name?, replace?}` → the deck as `<name>.fig`, open on the canvas, its first slides to look at."""
    from cycls._agent import design
    from .deck import lock
    from .files import _free_design, _opened, _render_again, _replacing
    src = inp.get("path") or inp.get("src")
    if not isinstance(src, str) or not src.strip():
        return 'Error: `import` needs `path` — the PowerPoint file in the workspace, e.g. "attachments/pitch.pptx".'
    src = src.strip()
    try:
        path = _resolve_path(src, workspace.root)
    except ValueError as e:
        return f"Error: {e}"
    if not path.is_file():
        gone = " It was removed once imported, or expired: export it from Figma again." if ".cache/figma/" in src else ""
        return f"Error: {src} doesn't exist in the workspace.{gone}"
    if path.name.lower().endswith(".figma.zip"):             # a Figma design (figma.py)
        from .figma import _import_figma
        return await _import_figma(inp, workspace, name, path, src)
    suffix = path.suffix.lower()
    if suffix == ".ppt":
        return (f"Error: {src} is an old PowerPoint file (.ppt), which can't be brought in. Nothing was done. "
                f"Ask the person to save it as .pptx (PowerPoint: File › Save As › PowerPoint Presentation) and send that.")
    if suffix not in DECK_SUFFIXES:
        return f"Error: {src} isn't a PowerPoint file — `import` brings in a .pptx. Nothing was done."
    root, subject = pathlib.Path(workspace.root), getattr(workspace, "subject", None)
    async with lock(path):                                   # the same deck asked for twice at once: once
        data = await asyncio.to_thread(path.read_bytes)
        if len(data) > _IMPORT_MAX:
            return (f"Error: {src} is {_mb(len(data))} MB — a deck comes in at up to {_mb(_IMPORT_MAX)} MB. Nothing was "
                    f"done, and importing it again won't change that. Tell the person: a copy with its pictures "
                    f"compressed (PowerPoint: File › Compress Pictures) comes in.")
        sha = hashlib.sha256(data).hexdigest()
        replacing = _replacing(root, name, inp)
        if not replacing and (there := await asyncio.to_thread(_imported_as, root, sha)):
            stem = there[:-4]
            ack, ui = _opened(there, f"{src} is already in as {there}")
            return {"_model": f"{ack} Nothing new was made. {_how_to_change(there, stem)} (To bring the file in "
                              f"again from scratch, over that design, import it with \"replace\": true and that "
                              f"`name` — its current version is kept in its history.)", "_ui": ui}
        keep = {"kind": "deck", "imported": {"source": src, "sha256": sha}}
        first, fig, start, parts, report = None, None, 0, 0, []
        try:
            while True:
                parts += 1
                if parts > _IMPORT_PARTS:
                    return (f"Error: {src} is too large to bring in — after {parts - 1} parts it still had slides from "
                            f"{start + 1} on. Nothing was saved, and importing it again won't change that. Tell the "
                            f"person: a shorter copy of the deck (the slides to change) comes in.")
                if fig is not None and not _fits(data, fig):
                    return (f"Error: {src} is too large to bring in whole — its pictures fill the request before its "
                            f"slides from {start + 1} on are in. Nothing was saved, and importing it again won't change "
                            f"that. Tell the person: a copy with its pictures compressed (PowerPoint: File › Compress "
                            f"Pictures) comes in.")
                r = await design.import_deck(data, start=start, fig=fig, keep=keep if fig is None else None,
                                             preview=fig is None, user_id=subject)
                first, fig = first or r, r["fig"]
                report += r["report"]
                if r["next"] is None:
                    break
                if r["next"] <= start:                       # a part that brought nothing in
                    return f"Error: {src} couldn't be brought in past slide {start + 1}. Nothing was saved."
                start = r["next"]
        except design.Unavailable as e:
            return f"Error: design unavailable — {e}"
        except Exception as e:
            return (f"Error: {src} couldn't be brought in — {e}. Nothing was saved, and importing it again won't "
                    f"change that: tell the person what is wrong with the file.")
        # Only the whole deck is written: a fresh name (pitch, pitch-2, …), or over its design with `replace`.
        requested = name
        name = name if replacing else await asyncio.to_thread(_free_design, root, name)
        fig_rel = f"{name}.fig"
        if replacing:
            again = await _render_again(workspace, fig_rel, fig, {"intent": f"brought in again from {path.name}"})
        else:
            await asyncio.to_thread((root / fig_rel).parent.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread((root / fig_rel).write_bytes, fig)
        await asyncio.to_thread(_remember, root, sha, fig_rel, src)
        await asyncio.to_thread(_keep_original, root, sha, data)
    from cycls._agent.design import refresh
    refresh.schedule(workspace.root, fig_rel, subject)        # its preview, made ready
    count = r["count"] or len(r["slides"]) or len(first["slides"])
    named = f", named '{name}' so it doesn't overwrite the existing '{requested}'" if name != requested else ""
    what = f"{src} brought in as a deck ({count} slide{'s' if count != 1 else ''}{named})"
    ack, ui = (f"{what}, over {fig_rel}: its earlier version is kept in its history.", again) if replacing \
        else _opened(fig_rel, what)
    ack += " " + _how_to_change(fig_rel, name)
    report = [*dict.fromkeys(report)]                         # each part says its own; once each
    if report:
        ack += (" What changed on the way in — tell the person once, in a line, what matters to them (not a list "
                "of it all): " + "; ".join(report) + ".")
    ack += (" Downloaded as PowerPoint, it is their own file with your changes written into it — new words, "
            "paragraphs or shapes taken out, speaker notes, slides moved, copied or deleted — and every other slide "
            "exactly as they brought it. A slide whose change can't be written into it (a node restyled, moved or "
            "added; a slide made with Design's layouts) is made anew from the design inside their file, the rest "
            "still theirs; `export` says which slides.")
    # The model looks at the deck it was given: its first slides, the rest small on contact sheets.
    blocks = _looked_at(first, "Slide")
    if not blocks:
        return {"_model": ack, "_ui": ui}
    ack += (" Its slides are attached as they came in (the first to read, any others small): look at them to know "
            "the deck before you change it. They are the person's design — not yours to QA against layout rules.")
    return {"_model": [*blocks, {"type": "text", "text": ack}], "_ui": ui}
