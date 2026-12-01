"""The Video tool's executor. `_exec_video(inp, workspace, ctx)` reads a call and makes it:
guide, skill, write, edit, template, look, render, restore, for sound voice and music, and for the
person's clips and stock video footage. `skill` gives the tool's own skills (skill.py), text only. Registered in cycls/_agent/tools as the `video` tool.

The SDK owns the schema, the argument checks, every write to the workspace and the report; the
service owns the contract, the checks, the frames, the preview and the render.
"""
import asyncio
import contextvars
import difflib
import hashlib
import json
import re
import time
from pathlib import Path

from .. import trash, versions
from ..design.deck import lock
from ..design.store import Stale, version_of, write_fig
from ..paths import _resolve_path
from . import contract as contract_mod
from . import dubbing, files, media, quick, report, skill
from .tool import ACTIONS, VIDEO_HEARD, VIDEO_LOADED, VIDEO_SKILLED

# How long a call waits for the service before it answers anyway. The harness has no per-tool
# limit, so the client keeps its own: a save with its frames, a look, a render.
BUDGET = {"check": 300, "look": 180, "render": 900, "voice": 300, "dub": 420, "send": 240, "footage": 420, "film": 420}
MAX_HTML = 400_000
# The chat a call runs for, so its checks' log lines say which chat they belong to (a check started beside a
# render inherits it): without it a check could not be set against its render (2026-11-29).
_CHAT = contextvars.ContextVar("video_chat", default=None)

_LOADED_NOTE = ("\n\nVideo's full instructions were not loaded when you made this call; they are now in this tool's "
                "description. Read them before your next change.")


def _err(text):
    return f"Error: {text}"


def _read_changes(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        return None
    out = []
    for c in raw:
        if not isinstance(c, dict) or not isinstance(c.get("old"), str) or not isinstance(c.get("new"), str) or not c["old"]:
            return None
        out.append(c)
    return out


# An old text not found exactly is looked for again, each time more loosely, the way models miss it:
# any run of whitespace as one space; then quotes, dashes and Arabic or Latin punctuation as one; then
# without Arabic marks (harakat, superscript alef, tatweel) and with alef, yeh and teh marbuta in one
# form. Each table maps a character to one character or to none, so what is found is still a span of
# the composition's own text. Nothing looser: no fuzzy match is ever applied.
_PUNCTUATION = {**dict.fromkeys("\"'“”„‟‘’‚‛«»′″", '"'),
                **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),  # hyphens, dashes, minus
                "،": ",", "؛": ";", "؟": "?"}
_ARABIC = {**dict.fromkeys([chr(c) for c in range(0x064B, 0x0653)] + ["\u0670", "\u0640"], ""),
           **dict.fromkeys("أإآٱ", "ا"), "ى": "ي", "ة": "ه"}
_TIERS = (("", None), ("spaces", {}), ("spaces and punctuation", str.maketrans(_PUNCTUATION)),
          ("spaces, punctuation and Arabic marks", str.maketrans({**_PUNCTUATION, **_ARABIC})))


def apply_changes(html, changes):
    """Every change or none. → (new html, None, note) or (None, why, ""). `note` names the changes found
    only by a looser match, with the text the file had there, so the next old text is exact."""
    out, notes = html, []
    for i, c in enumerate(changes, 1):
        for how, table in _TIERS:
            spans = _spans(out, c["old"], table)
            if spans:
                break
        else:
            return None, (f"change {i}: the old text is not in the composition, even ignoring {_TIERS[-1][0]} "
                          f"(nothing was changed).{_closest(out, c['old'])}"), ""
        if len(spans) > 1 and not c.get("all"):
            at = _occurrences(out, spans)
            line = c.get("line")
            if isinstance(line, (int, float)) and not isinstance(line, bool):
                k = min(range(len(at)), key=lambda j: (abs(at[j][0] - line), j))
                if at[k][0] == int(line):
                    spans = [spans[k]]
            if len(spans) > 1:
                where = "; ".join(f"line {ln}: {text!r}" for ln, text in at[:6])
                seen = f"is not in the composition as written; ignoring {how} it occurs" if how else "occurs"
                return None, (f"change {i}: the old text {seen} {len(spans)} times (nothing was changed) — {where}. "
                              "Send the changes again with \"line\" on this one (the line where the one you mean is, "
                              "as listed here), or more of the surrounding text so it occurs once, or all to replace "
                              "every one."), ""
        new = c["new"]
        if how:
            start, end = spans[0]
            notes.append(f"Change {i} matched only ignoring {how} (the file had {out[start:end][:80]!r}).")
            new = _edges_kept(c["old"], new)
        out = _replace(out, spans, new)
    return out, None, (" " + " ".join(notes) + " Copy old exactly from the file next time." if notes else "")


def _folded(text, table):
    """`text` with `table` applied and each run of whitespace made one space."""
    return re.sub(r"\s+", " ", text.translate(table) if table else text)


def _where(text, table):
    """For each character of `_folded(text, table)`, its offset in `text`; last, the length of `text`."""
    where, space = [], False
    for i, ch in enumerate(text):
        ch = table.get(ord(ch), ch)
        if not ch or (space and ch.isspace()):
            continue
        space = ch.isspace()
        where.append(i)
    where.append(len(text))
    return where


def _spans(html, old, table):
    """Where `old` is in `html`, in order and apart → [(start, end)]. With a `table` both are folded by
    it first and old's own edge whitespace is not looked for; the spans are still of `html`, and one
    ends where the next character kept begins, so the marks its last letter carries are inside it."""
    text, want = (html, old) if table is None else (_folded(html, table), _folded(old, table).strip())
    found, at = [], text.find(want) if want else -1
    while at >= 0:
        found.append((at, at + len(want)))
        at = text.find(want, at + len(want))
    if found and table is not None:
        where = _where(html, table)
        found = [(where[start], where[end]) for start, end in found]
    return found


def _edges_kept(old, new):
    """`new` without the whitespace `old` starts or ends with, where `new` has the same: a looser match
    leaves the composition's own whitespace around the text it found."""
    lead, tail = old[:len(old) - len(old.lstrip())], old[len(old.rstrip()):]
    if lead and new.startswith(lead):
        new = new[len(lead):]
    if tail and new.endswith(tail):
        new = new[:len(new) - len(tail)]
    return new


def _replace(html, spans, new):
    """`html` with each span (in order, apart) made `new`."""
    parts, last = [], 0
    for start, end in spans:
        parts += [html[last:start], new]
        last = end
    return "".join(parts) + html[last:]


def _occurrences(html, spans):
    """Where each span is in the composition → [(its line, from 1; that line, trimmed)]."""
    found = []
    for at, _ in spans:
        start = html.rfind("\n", 0, at) + 1
        end = html.find("\n", at)
        found.append((html.count("\n", 0, at) + 1, html[start:end if end >= 0 else len(html)].strip()[:160]))
    return found


def _closest(html, old):
    """The lines most like old's first line (compared folded), for a change that matched nothing."""
    loosest = _TIERS[-1][1]
    lines = {}
    for k, ln in enumerate(html.splitlines(), 1):
        key = _folded(ln, loosest).strip()
        if key:
            lines.setdefault(key, (k, ln.strip()))
    first = next((ln for ln in old.splitlines() if ln.strip()), old)
    near = difflib.get_close_matches(_folded(first, loosest).strip(), list(lines), n=3, cutoff=0.5)
    if not near:
        return ""
    listed = "; ".join(f"line {lines[x][0]}: {lines[x][1][:160]!r}" for x in near)
    return f" The closest lines: {listed}. Copy old exactly from the one you mean."


def _sha(html, images_files, words=None, footage=None):
    """What makes two jobs the same: the composition, the files it sends (hashed names carry their
    bytes), the word timings its captions and ducking are made from, and its clips (each by the
    hash of its bytes, with what is said in it)."""
    h = hashlib.sha256(html.encode("utf-8"))
    for name in sorted(images_files):
        h.update(name.encode())
    if words:
        h.update(json.dumps(words, sort_keys=True).encode("utf-8"))
    if footage:
        h.update(json.dumps(footage, sort_keys=True).encode("utf-8"))
    return h.hexdigest()


def _media(html, root):
    """The images, audio, footage, brand fonts and Lottie files a composition names, ready to send.
    → (images, audio, files, words, footage, problems, extra), `extra` {fonts, lotties} for the request."""
    from . import fonts as kit_fonts

    images, image_files, problems = media.collect(html, root)
    audio, audio_files, words, more = media.collect_audio(html, root)
    footage, clips = media.collect_footage(html, root)
    fonts, font_files = kit_fonts.for_html(root, html)
    lotties, lottie_files, animations = media.collect_lotties(html, root)
    return (images, audio, {**image_files, **audio_files, **font_files, **lottie_files}, words, footage,
            problems + more + clips + animations, {"fonts": fonts, "lotties": lotties})


def _fonts_kw(extra):
    """The brand fonts and Lottie files for a request, only those there are (video/fonts.py, media.py)."""
    return {k: v for k, v in (extra or {}).items() if v}


async def _save(root, chat, name, html, reason):
    """Write the composition under this chat's name for it. → (name, rel, note)."""
    asked = name
    name = files.claim(root, chat, name)
    rel = files.composition(name)
    async with lock(root / rel):
        await write_fig(root, rel, html.encode("utf-8"), by="agent", reason=reason)
    files.remember(root, chat, name)
    note = (f" It is named '{name}' because a video called '{asked}' was already here and is not this chat's."
            if name != asked else "")
    return name, rel, note


def _root_text(root_info):
    if not root_info:
        return ""
    d, w, h = root_info.get("duration"), root_info.get("width"), root_info.get("height")
    return f"{d:g} s, {w}x{h}" if d and w and h else ""


def _digest(html):
    return hashlib.sha256(html.encode("utf-8")).hexdigest()


def _timed(kind, label, r, t0, t_media, t_lint):
    """Where a check's time went, without its content: gathering what it sends, lint at the door,
    then the wait (the GPU's own parts in `gpu`, its start in `start_s` and `cold`)."""
    from ..logs import log

    start = r.get("start") or {}
    log("video_check", chat_id=_CHAT.get(), kind=kind, size=bool(label), state=r.get("state"),
        media_ms=round((t_media - t0) * 1000),
        lint_ms=round((t_lint - t_media) * 1000), wait_ms=round((time.monotonic() - t_lint) * 1000),
        gpu=r.get("ms"), start_s=start.get("wait_s"), cold=start.get("cold"))


async def _check(workspace, root, rel, html, *, kind="review", params=None, budget=None, again=True, label=None,
                 quiet=False):
    """Lint at the door, then (when clean) the browser check and a sheet, or the frames asked for.
    `label` names the sheet (a size of the video); `quiet` leaves out what every size shares (the
    sound map, the reminder to look). → (text, sheet blocks, lint passed)."""
    from cycls._agent import video

    t0 = time.monotonic()
    images, audio, sent, words, footage, problems, fonts = await asyncio.to_thread(_media, html, root)
    if problems:
        return "The images, sound and clips could not all be sent:\n" + "\n".join(f"- {p}" for p in problems), [], False
    t_media = time.monotonic()
    # Keyed, so a retry after a dropped connection is the same job, not a second one.
    key = hashlib.sha256(f"{getattr(workspace, 'subject', '')}|{kind}|{_sha(html, sent, words, footage)}|"
                         f"{json.dumps(params or {}, sort_keys=True)}".encode()).hexdigest()
    try:
        job = await video.submit(workspace, kind, html, images, sent, params=params, key=key, audio=audio, words=words,
                                 footage=footage, **_fonts_kw(fonts))
    except video.Refused as e:
        text = report.findings_text(e.findings, title="Lint")
        sound = report.sound_text(dubbing.for_reading(e.sound, dubbing.dubbed_ids(html)))
        return ((text or str(e)) + ("\n" + sound if sound else "")
                + "\nFix them with `edit`; the file is saved as it is."), [], False
    except video.OverAllowance as e:
        # Said only after lint passed: the file is good to preview; frames and the MP4 wait.
        return (f"Lint clean. {e} The file is saved and its preview works; the browser check, frames and "
                "the MP4 wait until then — tell the person so."), [], True
    t_lint = time.monotonic()
    shape = _root_text(job.get("root"))
    head = f"Lint clean ({shape})." if shape else "Lint clean."
    if job.get("warnings"):     # what the service saw that does not stop it: a flash cut, silence left in the talk
        head += "\n" + report.findings_text(job["warnings"], title="Warnings")
    sound = "" if quiet else report.sound_text(dubbing.for_reading(job.get("sound"), dubbing.dubbed_ids(html)))
    if sound:
        head += "\n" + sound
    matched = "" if quiet else report.matched_text(job.get("matched"))
    if matched:
        head += "\n" + matched
    r = await video.wait(workspace, job["token"], budget or BUDGET["check"])
    state = r.get("state")
    _timed(kind, label, r, t0, t_media, t_lint)
    if state == "done" and kind == "review" and label is None:
        await asyncio.to_thread(files.mark_checked, root, rel, _digest(html))
    if state == "gone" and again:   # the service restarted under the job: ask once more
        return await _check(workspace, root, rel, html, kind=kind, params=params, budget=budget, again=False,
                            label=label, quiet=quiet)
    if state == "pending":
        what = "the frames" if kind == "look" else "the browser check and the frames"
        return (f"{head} The renderer is still starting or busy, so {what} are not ready yet (about "
                f"{r.get('eta_s', 60)} s more).{report.queue_text([(None, r)])} Call `look` for them."), [], True
    if state != "done":
        return f"{head} The check could not run: {r.get('error') or state}.", [], True
    parts = [head]
    if kind == "review":
        if r.get("browser_skipped") or r.get("not_ready"):
            parts.append("The browser check did not run to the end (the page was not ready in time): treat it as "
                         "not checked, and look at the frames.")
        found = report.findings_text(r.get("findings") or [], title="Browser check")
        parts.append(found or "Browser check: no issues.")
    elif r.get("not_ready"):
        parts.append("The page was not ready in time for these frames: they may show it before it settled.")
    times = job.get("times") or []
    blocks = report.sheet_blocks(r.get("sheet"), times, label or rel)
    if blocks and not quiet:
        parts.append(report.LOOK_AT_IT)
    return "\n".join(parts), blocks, True


async def _checks(workspace, root, rel, html, *, size=None, **kw):
    """`_check` at the main size and, at once, at each other size the root lists (data-sizes,
    sizes.py); `size` checks that one alone. → (text, sheet blocks, lint passed at the main size)."""
    from . import sizes

    shapes, problems = sizes.declared(html)
    main = sizes.shape_of(sizes.main_size(html) or ())
    label = lambda s: f"{rel} at {s} {sizes.SHAPES[s][0]}x{sizes.SHAPES[s][1]}"  # noqa: E731
    if size:
        asked = sizes.ALIASES.get(str(size).lower(), str(size).lower())
        if asked not in sizes.SHAPES:
            return f"size: one of {', '.join(sizes.SHAPES)}.", [], False
        if asked != main and asked not in shapes:
            return (f"{rel} is not made in {asked}: add it to the root's data-sizes first "
                    f"(data-sizes=\"{' '.join(shapes + [asked])}\")."), [], False
        if asked != main:
            return await _check(workspace, root, rel, sizes.variant(html, asked), label=label(asked), **kw)
        shapes = []
    runs = [_check(workspace, root, rel, html, **kw)]
    runs += [_check(workspace, root, rel, sizes.variant(html, s), quiet=True, label=label(s), **kw) for s in shapes]
    results = await asyncio.gather(*runs)
    text, blocks, clean = results[0]
    if problems:
        text = "\n".join(problems) + "\n" + text
    if not clean or not shapes:
        return text, blocks, clean
    name = Path(rel).name[: -len(files.SUFFIX)]
    for s, (t, b, _) in zip(shapes, results[1:]):
        w, h = sizes.SHAPES[s]
        text += (f"\n\nAt {s} {w}x{h} (rendered as {sizes.mp4(name, s)}; rules for this size alone: "
                 f"#root[data-shape=\"{s}\"] ...):\n{t}")
        blocks = blocks + b
    return text, blocks, clean


def _hand_edited(root, rel):
    """When the file was last saved by the person (the editor), a failed match is said to be why."""
    history = versions.listing(root, rel)
    if history and history[0].get("by") == "user":
        return (" The person changed this video in the editor since you last read it, and a save from the editor "
                "writes the file afresh (attribute order, characters): read the file again before you edit it.")
    return ""


def _shown(rel, name, clean, version=None):
    """What the canvas is told after a save: refresh the composition wherever it is open (an open
    editor takes the new `version` in), and open it once it lints clean (with errors it would only
    show why it cannot play)."""
    ui = [{"type": "ui", "action": "refresh_canvas", "path": rel, **({"version": version} if version else {})}]
    if clean:
        ui.insert(0, {"type": "ui", "action": "open_canvas", "path": rel, "name": f"{name}.video.html"})
    return ui


def _catalogue():
    """The contract's fonts and templates as last fetched, or the built-in copy's fonts."""
    from .contract import cached
    from .fallback import FALLBACK

    c = cached() or {}
    return c.get("fonts") or FALLBACK.get("fonts") or [], c.get("templates")


def _with_brand(root, template, given):
    """The workspace brand kit for the colours, fonts and logo the model left out (brand.py): the
    template's own defaults stay where the kit says nothing, or names a font the catalogue lacks."""
    from . import brand

    fonts, templates = _catalogue()
    k = brand.kit(root, fonts)
    if not k:
        return given
    takes = next((t["vars"] for t in templates or [] if t.get("id") == template), None)
    arabic = str(given.get("lang") or "").startswith("ar") or str(given.get("dir") or "").lower() == "rtl"
    return {**brand.template_vars(k, takes, fonts, arabic), **given}


def _branded(root, html):
    """The kit over the composition's look, data-look="brand" made the brand's look (brand.apply). → (html, what
    the reply says, the look to keep as the brand's or None)."""
    from . import brand
    from .contract import cached
    from .fallback import FALLBACK

    looks = ((cached() or {}).get("data") or {}).get("looks") or (FALLBACK.get("data") or {}).get("looks") or []
    return brand.apply(html, root, _catalogue()[0], looks)


_AGREE = re.compile(r"\b(i\s+agree|agreed|yes)\b|أوافق|موافق|موافقة|اوافق|نعم", re.I)
_REFUSE = re.compile(r"\bdisagree|\b(do\s*not|don'?t|not|never)\s+(agree|consent)|\brefuse|^\s*no\b|لا\s*[أا]وافق|"
                     r"(مو|غير|مب)\s*موافق|ما\s*[أا]وافق|رافض|^\s*لا\b", re.I)
CONSENT_QUESTION = ("Is this recording your own voice, or do you have the permission of the person speaking in it? Do you "
                    "agree to Cycls reading your videos in this voice? If so, reply \"I agree\" (or «أوافق») with your "
                    "full name.")


def _voice_consent(root, chat, full, given):
    """Whether the person agreed to their voice being kept: asked by the tool, answered in their own words, in a
    message after the question (so a model cannot answer for them in the same turn). → "agreed:<what is kept>", or
    the reply that asks or refuses. Outside a chat (no messages: a script, a test) `given` is taken as the consent."""
    import datetime
    heard = VIDEO_HEARD.get()
    digest = hashlib.sha256(full.read_bytes()).hexdigest()[:16]
    today = datetime.date.today().isoformat()
    if heard is None:
        given = str(given or "").strip()
        if len(given) < 12:
            return _err("consent: the person's own agreement, with their name and the date.")
        return f"agreed:{given}"
    path = root / files.SIDECAR / "consent.json"
    try:
        asked = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        asked = {}
    key = f"{chat or ''}|{digest}"
    at = asked.get(key)
    if at is None or at > len(heard):
        asked[key] = len(heard)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asked), encoding="utf-8")
        return ("Not kept yet: a voice is kept only when the person it belongs to agrees, in their own words. Ask them "
                "now, in their language, and END YOUR TURN to wait for their reply — never answer for them:\n"
                f"«{CONSENT_QUESTION}»\nWhen they have replied, call kit again with the same sample and speaks; it reads "
                "their reply.")
    if len(heard) <= at:
        return ("Waiting for the person's own reply to the consent question: end your turn and let them answer; then "
                "call kit again.")
    reply = heard[-1]
    if _REFUSE.search(reply) or not _AGREE.search(reply):
        asked.pop(key, None)
        path.write_text(json.dumps(asked), encoding="utf-8")
        return (f"The person did not agree (their reply: «{reply[:200]}»), so the voice is not kept. Use the built-in "
                "voices (default or saudi).")
    asked.pop(key, None)
    path.write_text(json.dumps(asked), encoding="utf-8")
    return f"agreed:the person's own reply in chat {chat or '?'} on {today}, to «{CONSENT_QUESTION[:60]}…»: «{reply[:200]}»"


async def _kit(root, inp, chat=None):
    """The brand's video kit set (brand.VIDEO_KEYS in brand/brand.yaml) → what the reply says. A voice is kept only with
    the consent of the person it belongs to, in their own words (_voice_consent)."""
    from . import brand

    values, said = {}, []
    sample = inp.get("sample")
    if sample is not None:
        if str(sample).strip().lower() in ("", "none", "off"):
            values.update({"voice": None, "voice_speaks": None, "voice_consent": None})
            said.append("the brand's own voice removed")
        else:
            try:
                full = _resolve_path(str(sample).strip(), root)
            except ValueError as e:
                return _err(f"sample: {e}")
            ext = full.suffix.lower().lstrip(".")
            if not full.is_file() or ext not in brand.SAMPLE_TYPES:
                return _err("sample: the workspace path of an M4A, MP3 or WAV file: 10-30 s of one person speaking "
                            "clearly, with no music.")
            if full.stat().st_size > brand.SAMPLE_BYTES:
                return _err("sample: at most 2 MB (an M4A or MP3 of 30 s is well under it; a WAV that large holds about 20 s).")
            speaks = str(inp.get("speaks") or "standard").strip().lower()
            if speaks not in ("saudi", "standard"):
                return _err("speaks: saudi (the voice speaks Saudi dialect) or standard (Standard Arabic and English).")
            rel = full.relative_to(root.resolve()).as_posix()
            consent = _voice_consent(root, chat, full, inp.get("consent"))
            if not consent.startswith("agreed:"):
                return consent
            consent = consent[len("agreed:"):]
            values.update({"voice": rel, "voice_speaks": speaks, "voice_consent": consent})
            said.append(f"the brand's own voice ({rel}, speaking {speaks}; consent: {consent})")
    if inp.get("music") is not None:
        music = str(inp.get("music") or "").strip()[:80]
        values["music"] = music or None
        said.append(f"its music: {music}" if music else "its music removed")
    for key in ("intro", "outro"):
        if inp.get(key) is not None:
            v = str(inp.get(key)).strip().lower()
            if v not in ("logo", "none"):
                return _err(f"{key}: logo or none.")
            values[key] = v
            said.append(f"{key}: {v}")
    if inp.get("folder") is not None:
        folder = str(inp.get("folder") or "").strip().strip("/")
        if folder:
            try:
                full = _resolve_path(folder, root)
            except ValueError as e:
                return _err(f"folder: {e}")
            if not full.is_dir():
                return _err(f"folder: {folder} is not a folder in the workspace.")
        values["footage"] = folder or None
        said.append(f"its own clips: {folder}" if folder else "its clips folder removed")
    if not values:
        return _err("kit needs at least one of: sample (with speaks and consent), music, intro, outro, folder.")
    text = brand.set_video(root, values)
    await write_fig(root, "brand/brand.yaml", text.encode("utf-8"), by="agent", reason="video-brand-kit")
    return ("Saved in the brand kit (brand/brand.yaml): " + "; ".join(said) + ". Every video for this brand uses it. "
            + (brand.video_note(root) or ""))


async def _keep_brand_look(root, look):
    """The brand's look kept in brand/brand.yaml (video_look) → what the reply says, or ""."""
    from . import brand

    text = brand.keep_look(root, look)
    if not text:
        return ""
    try:
        await write_fig(root, "brand/brand.yaml", text.encode("utf-8"), by="agent", reason="video-brand-look")
    except Exception:  # noqa: BLE001 - the video is saved; the look is kept next time
        return ""
    return (f" Kept {look} as this brand's look (brand/brand.yaml video_look): later videos for it name "
            'data-look="brand".')


def _brand_hint(root, html):
    """A save that leaves the workspace's brand kit out is told so (brand.hint); one of a brand whose videos end
    on its end card, with none, is told how to add it (brand.end_hint)."""
    from . import brand

    fonts = _catalogue()[0]
    line = brand.hint(root, html, fonts) or brand.end_hint(root, html, fonts)
    return f"\n{line}" if line else ""


def _skill_hint(html):
    """A save in a chat that has loaded none of the tool's skills says which to load (VIDEO_SKILLED, set by the loop)."""
    if VIDEO_SKILLED.get():
        return ""
    want = json.dumps(skill.suggested(skill.kind_of(html)))
    return (f"\nNo video skill is loaded in this chat: {{\"action\": \"skill\", \"skill\": {want}}} holds the looks, the "
            "motion and how this kind of video is built and paced. Load them in one call, then make this video better "
            "with `edit` before you render.")


def _result(text, blocks, note="", ui=None):
    text = report.clip(text + note)
    if not blocks and ui is None:
        return text
    out = {"_model": [*blocks, {"type": "text", "text": text}] if blocks else text}
    if ui is not None:
        out["_ui"] = ui
    return out


async def _guide(workspace, root, loaded):
    from cycls._agent import video

    asyncio.ensure_future(video.warm(workspace))
    c = await contract_mod.get(30)
    fonts = ", ".join(f["family"] + (" (Arabic)" if "arabic" in f.get("scripts", []) else "") for f in c["fonts"])
    formats = ", ".join(f"{k} {v[0]}x{v[1]}" for k, v in c["formats"].items())
    have = files.existing(root)
    lines = [f"Video's instructions are loaded (contract {c['version']}); the renderer is starting up.",
             f"Formats: {formats}.", f"Fonts: {fonts}."]
    if c.get("fallback"):
        lines.append(f"(The service's contract could not be used — {c['fallback']} — so the built-in copy is.)")
    lines.append("Videos here: " + (", ".join(f"{n}{' (rendered)' if mp4 else ''}" for n, mp4 in have) if have else "none yet."))
    from . import brand
    kit = brand.note(brand.kit(root, c["fonts"]), c["fonts"])
    if kit:
        lines.append(kit)
    video_kit = brand.video_note(root)
    if video_kit:
        lines.append(video_kit)
    if c.get("pictures"):
        lines.append("Designed pictures are ON. For a promo, a launch, a greeting or a brand film with NO footage of its own, the first "
                     "thing you do is OFFER a film: call `film` with only a name (and product: the photo's path, when they sent one). "
                     "It gives you the one question to ask; ask it and end your turn. When they say yes: load the skill "
                     "film-direction and call `film` with the whole storyboard (it takes a few minutes). When they say no, or the "
                     "video is of another kind, `write` it.")
    if not VIDEO_SKILLED.get():
        lines.append("Before you write a new video, load its skills in one call — the craft that makes it look made, "
                     "not templated: {\"action\": \"skill\", \"skill\": [\"video-direction\", \"motion-design\", "
                     f"<one of {', '.join(skill._KINDS)}>]}}.")
    if loaded is None:   # no harness swaps this tool's description: the instructions come in the reply
        lines.append("\n" + c["text"])
    else:
        lines.append("They are in this tool's description now: read them, then `write` the video.")
    return "\n".join(lines)


async def _render(workspace, root, chat, name, quality, fps=30):
    """`_render_once`, with the browser check beside it when this version never had one: the last
    edits were small and checked by their frames alone (quick.py). It runs at the same time (an
    organisation's second GPU when free), so the render waits for nothing it did not already."""
    rel = files.composition(name)
    try:
        html = (root / rel).read_text(encoding="utf-8")
    except FileNotFoundError:
        html = None
    beside = None
    if html is not None and await asyncio.to_thread(files.checked, root, rel) != _digest(html):
        beside = asyncio.create_task(_check(workspace, root, rel, html, quiet=True))
    try:
        out = await _render_once(workspace, root, chat, name, quality, fps)
    except BaseException:
        if beside:
            beside.cancel()
        raise
    if beside is None:
        return out
    if not (isinstance(out, dict) and "_model" in out):
        beside.cancel()      # refused, failed or still rendering: the check is keyed, the next call collects it
        return out
    try:
        said, _, _ = await beside
    except Exception:  # noqa: BLE001 - the MP4 is made; a check that broke is said, not raised
        said = "The browser check could not run."
    first, _, rest = said.partition("\n")
    found = rest if first.startswith("Lint clean") and rest else said
    out["_model"] += ("\n\nThe browser check the last small edits left for the render, run beside it:\n" + found
                      + ("" if "Browser check: no issues." in found
                         else "\nFix what it found with `edit`, then render again before you hand it over."))
    return out


async def _render_once(workspace, root, chat, name, quality, fps=30):
    """The MP4 at the main size and at each other size the root lists, one job each, all at once.
    A job cut off (Stop, a dropped connection) is collected by the next call, never paid twice."""
    from cycls._agent import video
    from . import sizes

    rel = files.composition(name)
    try:
        html = (root / rel).read_text(encoding="utf-8")
    except FileNotFoundError:
        return _err(f"there is no {rel} to render; `write` it first.")
    shapes, problems = sizes.declared(html)
    if problems:
        return _err(" ".join(problems))
    t0 = time.monotonic()
    images, audio, sent, words, footage, problems, fonts = await asyncio.to_thread(_media, html, root)
    t_media = time.monotonic()
    if problems:
        return _err("the images, sound and clips could not all be sent:\n" + "\n".join(f"- {p}" for p in problems))
    jobs = []      # {shape, slot, sha, token, sound, collected}
    # what a render is asked for, as one name: a 60 fps render is never the 30 fps one collected
    asked = quality if fps == 30 else f"{quality}@{fps}"
    for shape, h in [(None, html)] + [(s, sizes.variant(html, s)) for s in shapes]:
        sha = _sha(h, sent, words, footage)
        slot = name if shape is None else f"{name}@{shape}"
        pending = files.render_pending(root, chat, slot)
        if pending and pending.get("sha") == sha and pending.get("quality") == asked:
            jobs.append({"shape": shape, "slot": slot, "sha": sha, "token": pending["token"],
                         "sound": pending.get("sound"), "collected": True})
            continue
        key = hashlib.sha256(f"{getattr(workspace, 'subject', '')}|{slot}|{sha}|{asked}".encode()).hexdigest()
        try:
            params = {"quality": quality, **({"fps": fps} if fps != 30 else {})}
            job = await video.submit(workspace, "render", h, images, sent, params=params, key=key,
                                     audio=audio, words=words, footage=footage, **_fonts_kw(fonts))
        except video.Refused as e:
            where = f" at {shape}" if shape else ""
            return (report.findings_text(e.findings, title=f"Not rendered{where} — lint")
                    + "\nFix them with `edit`, then render.")
        files.render_started(root, chat, slot, job["token"], sha, asked, sound=job.get("sound"))
        jobs.append({"shape": shape, "slot": slot, "sha": sha, "token": job["token"], "sound": job.get("sound"),
                     "collected": False})
    results = await asyncio.gather(*(video.wait(workspace, j["token"], BUDGET["render"]) for j in jobs))
    t_wait = time.monotonic()
    for j, r in zip(jobs, results):
        if r.get("state") in ("gone", "expired") and j["collected"]:
            files.render_done(root, chat, j["slot"], None)   # that job is lost; start it again
            return await _render_once(workspace, root, chat, name, quality, fps)
    waiting = [(j, r) for j, r in zip(jobs, results) if r.get("state") == "pending"]
    if waiting:
        left = ", ".join(j["shape"] or "the main size" for j, _ in waiting)
        eta = max(r.get("eta_s", 60) for _, r in waiting)
        return (f"Still rendering {rel} ({left}; about {eta} s more).{report.queue_text(waiting)} Call `render` again "
                "with the same name to collect it — it keeps running; do not change the composition meanwhile.")
    for j, r in zip(jobs, results):
        if r.get("state") != "done":
            files.render_done(root, chat, j["slot"], None)
            where = f" at {j['shape']}" if j["shape"] else ""
            return _err(f"the render{where} failed: {r.get('error') or r.get('state')}. "
                        + (f"Details: {r['log'][-600:]}" if r.get("log") else ""))
    target = name
    if (root / files.mp4(target)).exists():
        if files.rendered_by_me(root, chat, target):
            # the old MP4s go to the trash, every size, and the subtitle files with them (translations
            # too: timed to the old cut); this render writes its own
            olds = [files.mp4(target)] + [sizes.mp4(target, s) for s in sizes.SHAPES] + \
                [files.subtitles(target, e) for e in ("srt", "vtt")] + files.translations(root, target)
            for old in olds:
                if (root / old).exists():
                    await asyncio.to_thread(trash.trash_path, root, old, "agent", "re-render")
        else:
            n = 2
            while (root / files.mp4(f"{name}-{n}")).exists():
                n += 1
            target = f"{name}-{n}"
    async def collect(j, r):
        out = files.mp4(target) if j["shape"] is None else sizes.mp4(target, j["shape"])
        size = await video.fetch(workspace, j["token"], root / out, root / ".tmp" / (chat or "video"))
        files.render_done(root, chat, j["slot"], j["sha"])
        return out, r.get("video") or {}, size

    # (workspace path, the service's facts, bytes) of each size, every MP4 brought back at once: three sizes took
    # 29 s one after another (super-dev, 2026-11-17). All are waited for before a failure is raised.
    made = await asyncio.gather(*(collect(j, r) for j, r in zip(jobs, results)), return_exceptions=True)
    for m in made:
        if isinstance(m, BaseException):
            raise m
    if target != name:
        files.render_done(root, chat, target, jobs[0]["sha"])
    rel_mp4, v, size = made[0]
    # where a render's time goes, beside the call's own total (tool_call): sending, the service (its queue, its
    # renderer, its encode), and the MP4 brought back, for the next round of making videos faster
    _log_render(chat, sizes=len(jobs), collected=sum(1 for j in jobs if j["collected"]), quality=asked,
                media_ms=round((t_media - t0) * 1000), wait_ms=round((t_wait - t_media) * 1000),
                fetch_ms=round((time.monotonic() - t_wait) * 1000), render_s=v.get("render_s"),
                duration=v.get("duration"), bytes=sum(n for _, _, n in made))
    stream = v.get("stream") or {}
    facts = [f"{v['duration']:.1f} s" if v.get("duration") else "",
             f"{stream.get('width')}x{stream.get('height')}" if stream.get("width") else "",
             f"{size / 1048576:.1f} MB", f"rendered in {v['render_s']:.0f} s" if v.get("render_s") else ""]
    text = (f"Rendered {rel_mp4} ({', '.join(f for f in facts if f)}); it is open on the canvas for the user. "
            f"Now make one `canvas` call with path {rel_mp4}, so the video stays in the chat as a file card "
            "(after a reload, and in a shared chat).")
    if made[1:]:
        others = []
        for out, vv, n in made[1:]:
            st = vv.get("stream") or {}
            others.append(f"{out} ({st.get('width')}x{st.get('height')}, {n / 1048576:.1f} MB)" if st.get("width")
                          else f"{out} ({n / 1048576:.1f} MB)")
        text += (f" The other sizes: {', '.join(others)}: the same video, a file each; `canvas` each one the person "
                 "should see, and tell them which is for where (vertical for Reels, TikTok and Shorts; square and "
                 "portrait for feeds; wide for YouTube).")
    if target != name:
        text += f" It is named {target}.mp4 because {name}.mp4 was already here and is not this chat's render."
    if v.get("audio"):
        text += " " + report.audio_facts(v["audio"])
    if v.get("faults"):
        text += f" (The renderer noted: {', '.join(v['faults'])}.)"
    if results[0].get("ai_pictures"):
        text += (" Its pictures are AI-generated" + (", and the MP4 says so in its metadata" if v.get("labelled") else "")
                 + ": say so once when you hand it over; platforms ask for realistic AI pictures to be labelled.")
    if results[0].get("ai_voice"):
        text += (" Its voice is AI-generated" + (", and the MP4 says so in its metadata" if v.get("labelled") else "")
                 + ": when the person posts it, YouTube, TikTok and Instagram ask for a realistic AI voice to be "
                 "labelled — say so once when you hand it over.")
    sound = dubbing.for_words(jobs[0]["sound"], dubbing.dubbed_ids(html))
    if sound:
        await asyncio.to_thread(files.save_sound, root, target, sound)
    written, done, short = await asyncio.to_thread(_subtitles, root, target, sound, audio, words, footage)
    if written:
        also = "".join(f", and in {lang}: {files.subtitles(target, 'srt', lang)} and .vtt ({n} cues)"
                       for lang, n in done.items())
        text += (f" Subtitle files beside it, timed to the MP4: {files.subtitles(target, 'srt')} and "
                 f"{files.subtitles(target, 'vtt')} ({written} lines){also}. They are files for platforms that take a "
                 "captions track (YouTube, TikTok, LinkedIn), not text on the video; mention them to the user."
                 + (" They fit every size: the timing is the same." if made[1:] else ""))
        for lang, missing in short.items():
            text += (f" The {lang} subtitle files were not written: {missing} sentences heard have no {lang} "
                     f"translation; `subtitles` {{name: {target}, to: {lang}}} lists them.")
        if not done and not short:
            text += (f" `subtitles` with name {target} translates what is said into another language (Arabic or "
                     "English, say), as subtitle files and as captions on the video.")
    return {"_model": text, "_ui": {"type": "ui", "action": "open_canvas", "path": rel_mp4, "name": f"{target}.mp4"}}


_LANG = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")
_RTL = ("ar", "fa", "he", "ur")
_MEDIA_TAG = re.compile(r"<(audio|video)\b((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>", re.I)
_TAG_ATTR = re.compile(r"([\w:-]+)(?:\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s\"'>]+))?")


def _spoken(html, root):
    """The voice-overs and pieces of footage in a composition that have words, in the order they are
    heard: [{"id", "words": the words file's workspace path, "said": its JSON, "heard": [sentence
    index]}]. A sentence is heard when a word of it is inside the piece (the service's rule)."""
    from . import subtitles

    out = []
    for n, m in enumerate(_MEDIA_TAG.finditer(html)):
        attrs = {k.lower(): (v or "").strip("\"'") for k, v in _TAG_ATTR.findall(m.group(2))}
        if "data-dubbed" in attrs:      # its speech is said by a dub: heard quietly, not as words
            continue
        path = media._local(attrs.get("src") or "")
        if not path:
            continue
        try:
            _, full = media.resolve_clip(path, root)
        except ValueError:
            continue
        side = media.words_path(full)
        try:
            said = json.loads(side.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(said, dict) or not isinstance(said.get("words"), list):
            continue

        def num(key):
            try:
                return float(attrs[key])
            except (KeyError, ValueError):
                return None
        ms = num("data-playback-start")
        ms = (num("data-media-start") or 0) if ms is None else ms
        dur, video_tag = num("data-duration"), m.group(1).lower() == "video"
        idx, heard = subtitles.sentence_of(said), []
        for j, w in enumerate(said["words"]):
            a, b = w.get("start"), w.get("end")
            if a is None or b is None or idx[j] < 0 or idx[j] in heard:
                continue
            mid = (a + b) / 2
            if (mid >= ms and (dur is None or mid < ms + dur)) if video_tag else (b > ms and (dur is None or a < ms + dur)):
                heard.append(idx[j])
        out.append({"id": attrs.get("id") or "", "words": side.relative_to(Path(root).resolve()).as_posix(),
                    "said": said, "heard": heard, "at": num("data-start") or 0, "n": n})
    return sorted(out, key=lambda x: (x["at"], x["n"]))


def _words_beside(root, src):
    """A track's words JSON as it is now, by the src the sound map names, or None."""
    try:
        _, full = media.resolve_clip(media._local(src) or "", root)
        said = json.loads(media.words_path(full).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return said if isinstance(said, dict) and isinstance(said.get("words"), list) else None


def _write_translated(root, name, lang, sound, words_of):
    """videos/<name>.<lang>.srt and .vtt from the translation kept with the words, timed by the MP4's
    sound map. → (cues written, sentences heard untranslated); nothing is written unless every
    sentence heard has its translation."""
    from . import subtitles

    spans, missing = subtitles.placed_translation(sound, words_of, lang)
    if missing or not spans:
        return 0, missing
    cs = subtitles.translated_cues(spans)
    for ext, body in (("srt", subtitles.srt(cs)), ("vtt", subtitles.vtt(cs))):
        path = Path(root) / files.subtitles(name, ext, lang)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return len(cs), 0


async def _translate(root, name, to, lines):
    """`subtitles {name}`: what is said in the video, sentence by sentence, to translate. `subtitles
    {name, to, lines}`: that translation, kept with the words (each words file's "translations"), so
    captions on the video can show it and subtitle files in that language are made from it — now
    beside the MP4 when it is here, and at every render after. The translation is the model's own."""
    rel = files.composition(name)
    try:
        html = (root / rel).read_text(encoding="utf-8")
    except FileNotFoundError:
        return _err(f"there is no {rel}; `write` it first.")
    spoken = await asyncio.to_thread(_spoken, html, root)
    order, seen = [], set()
    for s in spoken:
        for k in s["heard"]:
            if (s["words"], k) not in seen:
                seen.add((s["words"], k))
                order.append((s["words"], k, s["said"]))
    if not order:
        return _err(f"nothing is said in {rel}: subtitles translate the words of a voice-over or a clip "
                    "(made with `voice` or `footage`).")
    to = str(to or "").strip()
    if to and not _LANG.match(to):
        return _err("to: the language code of the translation, e.g. ar or en.")

    def sentence(said, k):
        snts = said.get("sentences") or []
        return str(snts[k].get("text") or "") if k < len(snts) and isinstance(snts[k], dict) else ""

    def kept(said, k):
        tr = said.get("translations") if isinstance(said.get("translations"), dict) else {}
        return ((tr.get(to) or {}) if to else {}).get(str(k))

    if not lines:
        rows = []
        for i, (_, k, said) in enumerate(order, 1):
            rows.append(f"{i}. {sentence(said, k)}")
            if kept(said, k):
                rows.append(f"   now in {to}: {kept(said, k)}")
        return (f"What is said in {rel}, sentence by sentence ({len(order)}):\n" + "\n".join(rows) + "\n"
                "Translate each sentence as a caption says it (natural and short, the same meaning; numbers and "
                f"names kept), then call subtitles with name {name}, to (the language code: ar, en, fr…) and lines: "
                f"exactly {len(order)} strings, in this order, without the numbers.")
    if not to:
        return _err("to: the language code of the translation, e.g. ar or en.")
    if not isinstance(lines, list) or len(lines) != len(order) or \
            not all(isinstance(x, str) and x.strip() and len(x) <= 600 for x in lines):
        return _err(f"lines: exactly {len(order)} strings (each 600 characters at most), one for each sentence "
                    f"`subtitles` {{name: {name}}} lists, in its order.")
    by_file = {}
    for (wrel, k, _), t in zip(order, lines):
        by_file.setdefault(wrel, {})[str(k)] = " ".join(t.split())
    for wrel, given in by_file.items():
        async with lock(root / wrel):
            said = json.loads((root / wrel).read_text(encoding="utf-8"))     # read again, under the lock
            tr = said.get("translations") if isinstance(said.get("translations"), dict) else {}
            tr[to] = {**(tr.get(to) or {}), **given}
            said["translations"] = tr
            await write_fig(root, wrel, json.dumps(said, ensure_ascii=False, indent=1).encode("utf-8"),
                            by="agent", reason="video-translation")

    text = f"Kept the {to} translation of {len(order)} sentences with the words ({', '.join(by_file)})."
    sound = files.load_sound(root, name) if (root / files.mp4(name)).is_file() else None
    if sound:
        written, missing = await asyncio.to_thread(_write_translated, root, name, to, sound,
                                                   lambda src: _words_beside(root, src))
        if written:
            text += (f" Subtitle files: wrote {files.subtitles(name, 'srt', to)} and {files.subtitles(name, 'vtt', to)} "
                     f"({written} cues), timed to {files.mp4(name)}: files for platforms that take a captions track, "
                     "not text on the video; tell the user where they are.")
        else:
            text += (f" Subtitle files: not written yet, because {missing} sentences heard in {files.mp4(name)} have no "
                     f"translation (it was rendered from another cut); they are written with the next render.")
    else:
        text += (f" Subtitle files in {to} ({files.subtitles(name, 'srt', to)} and .vtt) are written with the next "
                 "render of this video.")
    found = re.search(r"data-captions\s*=\s*\"([^\"]*)\"", html)
    ids = (found.group(1) if found else "") or " ".join(dict.fromkeys(s["id"] for s in spoken if s["heard"] and s["id"])) \
        or "<the ids of the voice or the pieces>"
    if re.search(rf"data-cap-lang\s*=\s*\"{re.escape(to)}\"", html):
        text += f" The captions box in {to} on the video shows this translation from the next check and render."
    else:
        rtl = ' dir="rtl"' if to.split("-")[0] in _RTL else ""
        text += (f" Captions on the video: a captions box in that language shows the translation a sentence at a "
                 f"time, timed to what is said, and follows the cut: <div class=\"cap\" data-captions=\"{ids}\" "
                 f"data-cap-lang=\"{to}\" data-cap-style=\"phrase\"{rtl}></div> at the root, placed and styled by you "
                 "(beside the original captions, or instead of them). "
                 + ("This video shows captions, so the person most likely wants the translation on it too: add the box "
                    "with `edit`, look, then render." if found else
                    "Add it with `edit` when the person wants the translation on the video, then render."))
    return text


def _subtitles(root, name, sound, audio, words, footage):
    """What is said in the render, as SRT and WebVTT beside its MP4 (subtitles.py), and in each language
    a translation is kept for. → (cues written, {lang: cues}, {lang: sentences untranslated})."""
    from . import subtitles

    def words_of(src):
        if src in (audio or {}):
            return (words or {}).get(audio[src])
        clip = (footage or {}).get(src)
        return clip.get("words") if isinstance(clip, dict) else None

    cs = subtitles.cues(subtitles.placed(sound, words_of))
    if not cs:
        return 0, {}, {}
    for ext, body in (("srt", subtitles.srt(cs)), ("vtt", subtitles.vtt(cs))):
        path = Path(root) / files.subtitles(name, ext)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    langs = set()      # the languages a translation is kept in, of what is heard (a dubbed clip is not)
    for t in (sound or {}).get("tracks") or []:
        said = words_of(t.get("src") or "") if t.get("src") else None
        if isinstance(said, dict) and isinstance(said.get("translations"), dict):
            langs.update(k for k in said["translations"]
                         if isinstance(k, str) and _LANG.match(k) and k != said.get("language"))
    done, short = {}, {}
    for lang in sorted(langs):
        n, missing = _write_translated(root, name, lang, sound, words_of)
        if n:
            done[lang] = n
        elif missing:
            short[lang] = missing
    return len(cs), done, short


async def _voice(workspace, root, chat, name, text, voice_id, language, speed=1.0):
    """A voice-over: read on the organisation's GPU, saved as videos/voice/<name>.m4a and its word
    timings. The same name, script, voice and speed again is the same take, not a second job."""
    from cycls._agent import video

    if not isinstance(text, str) or not text.strip():
        return _err("voice needs text: the script to read aloud.")
    voice_id = voice_id or "default"
    sample, wire, own = None, voice_id, ""
    if voice_id == "brand":         # the brand's own voice: its sample sent with the script (brand kit, consent kept)
        from . import brand
        got = brand.voice_sample(root)
        if isinstance(got, str):
            return _err(f"voice brand: {got}")
        data, ext, wire = got
        sample = (data, ext)
        own = "|" + hashlib.sha256(data).hexdigest()[:16]
    rel, words_rel = files.voice_audio(name), files.voice_words(name)
    try:
        old = json.loads((root / words_rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    if old and old.get("text") == text and old.get("voice") == voice_id and float(old.get("speed") or 1) == speed \
            and (old.get("own") or "") == own.lstrip("|") and (root / rel).is_file():
        return report.voice_text(old, rel, reused=True, voice_id=voice_id)
    key = hashlib.sha256(f"{getattr(workspace, 'subject', '')}|voice|{name}|{voice_id}|{language}|{text}"
                         f"{'|' + str(speed) if speed != 1 else ''}{own}".encode()).hexdigest()
    pending = files.voice_pending(root, chat, name)
    if pending and pending.get("key") == key:
        token = pending["token"]
    else:
        try:
            job = await video.voice(workspace, text, language=language, voice_id=wire, key=key, speed=speed,
                                    **({"sample": sample} if sample else {}))
        except video.Refused as e:
            return _err(f"the voice-over was not made: {e}")
        token = job["token"]
        files.voice_started(root, chat, name, token, key)
    r = await video.wait(workspace, token, BUDGET["voice"])
    if r.get("state") == "pending":
        return (f"Still reading {name} aloud (about {r.get('eta_s', 30)} s more; the first voice-over of a session also "
                f"loads the voice).{report.queue_text([(None, r)])} Call voice again with the same name and text to "
                "collect it.")
    if r.get("state") != "done":
        files.voice_done(root, chat, name)
        return _err(f"the voice-over failed: {r.get('error') or r.get('state')}.")
    tmp = root / ".tmp" / (chat or "video")
    dest = tmp / f"{name}.m4a.part"
    await video.fetch(workspace, token, dest, tmp, what="audio")
    data = dest.read_bytes()
    dest.unlink(missing_ok=True)
    words = r.get("words") or {}
    if sample:            # kept as asked, so the same script in the brand's voice is the same take next time
        words = {**words, "voice": "brand", "speaks": wire, "own": own.lstrip("|")}
    async with lock(root / rel):
        await write_fig(root, rel, data, by="agent", reason="video-voice")
        await write_fig(root, words_rel, json.dumps(words, ensure_ascii=False, indent=1).encode("utf-8"),
                        by="agent", reason="video-voice")
    files.voice_done(root, chat, name)
    return report.voice_text(words, rel, warnings=r.get("warnings") or [], voice_id=voice_id)


_LANGUAGE_NAMES = {"arabic": "ar", "عربي": "ar", "العربية": "ar", "عربية": "ar", "saudi": "ar", "saudi arabic": "ar",
                   "سعودي": "ar", "english": "en", "انجليزي": "en",
                   "إنجليزي": "en", "الإنجليزية": "en", "الانجليزية": "en"}


def _language(raw):
    """A language as the model gives it — ar, AR, ar-SA, Arabic, العربية — as its code."""
    s = str(raw or "").strip().lower()
    return _LANGUAGE_NAMES.get(s) or (s.split("-")[0] if s.split("-")[0] in ("ar", "en") else s)


_SAUDI = ("saudi", "sa", "ar-sa", "saudi arabic", "najdi", "سعودي", "سعودية", "السعودية", "لهجة سعودية")


def _dub_voice(inp):
    """The voice a dub asks for, wherever the model put it: `voice` (or voice_id, dialect, accent), as a word
    ("Saudi", "سعودي"), or a Saudi `to` (ar-SA). None when it names none."""
    raw = next((inp.get(k) for k in ("voice", "voice_id", "dialect", "accent") if inp.get(k)), None)
    s = str(raw or "").strip().lower()
    if s in ("default", "standard", "msa", "fusha", "فصحى"):
        return "default"
    if s in _SAUDI or "saudi" in s or "سعود" in s:
        return "saudi"
    if not s and str(inp.get("to") or "").strip().lower() in _SAUDI:
        return "saudi"
    return s or None


async def _keep_lines(root, rows, to, lines):
    """A translation sent with `dub`, kept with the words like `subtitles` keeps one: rows are the
    sentences heard (dub.plan), the lines one for each, in their order. → why not, or None."""
    if not isinstance(lines, list) or len(lines) != len(rows) or \
            not all(isinstance(x, str) and x.strip() and len(x) <= 600 for x in lines):
        return (f"lines: exactly {len(rows)} strings (each 600 characters at most), one for each sentence the first "
                "`dub` call lists, in its order.")
    by_file = {}
    for r, t in zip(rows, lines):
        try:
            _, full = media.resolve_clip(media._local(r["src"]) or "", root)
        except ValueError:
            return f"the words of {r['src']} could not be found."
        rel = media.words_path(full).relative_to(Path(root).resolve()).as_posix()
        by_file.setdefault(rel, {})[str(r["k"])] = " ".join(t.split())
    for wrel, given in by_file.items():
        async with lock(root / wrel):
            said = json.loads((root / wrel).read_text(encoding="utf-8"))
            tr = said.get("translations") if isinstance(said.get("translations"), dict) else {}
            tr[to] = {**(tr.get(to) or {}), **given}
            said["translations"] = tr
            await write_fig(root, wrel, json.dumps(said, ensure_ascii=False, indent=1).encode("utf-8"),
                            by="agent", reason="video-translation")
    return None


async def _dub(workspace, root, chat, name, to, voice_id, lines, note=""):
    """`dub`: the video said in another language, as a new video beside it (dub.py)."""
    from cycls._agent import video


    rel = files.composition(name)
    try:
        html = (root / rel).read_text(encoding="utf-8")
    except FileNotFoundError:
        return _err(f"there is no {rel}; `write` it first.")
    to = _language(to)
    if to not in ("ar", "en"):
        return _err('to: "ar" (Standard Arabic), "ar-SA" (the Saudi voice) or "en", the language to dub the video into.')
    voice_id = voice_id or "default"
    if voice_id not in ("default", "saudi"):
        return _err("voice: default or saudi.")
    if voice_id == "saudi" and to != "ar":
        return _err("the saudi voice speaks Arabic: dub into ar, or use the default voice.")

    async def planned():
        images, audio, sent, words, footage, problems, fonts = await asyncio.to_thread(_media, html, root)
        if problems:
            return None, "The images, sound and clips could not all be sent:\n" + "\n".join(f"- {p}" for p in problems)
        c = await video.compile(workspace, html, images, sent, audio=audio, words=words, footage=footage,
                                **_fonts_kw(fonts))
        if not c.get("ok"):
            return None, (report.findings_text(c.get("findings") or [], title="Lint")
                          + f"\nFix {rel} with `edit` before dubbing it.")

        def words_of(src):
            return _words_beside(root, src)
        sound = dubbing.for_words(c.get("sound"), dubbing.dubbed_ids(html))
        return dubbing.plan(sound, words_of, to, (c.get("root") or {}).get("duration")), None

    p, why = await planned()
    if why:
        return why
    if not p["heard"]:
        return _err(f"nothing is said in {rel}: a dub says again the words of a voice-over or a clip (made with "
                    "`voice` or `footage`).")
    if p["from"] == to:
        made_from = next(((_words_beside(root, r["src"]) or {}).get("dub", {}).get("from") for r in p["rows"]
                          if (_words_beside(root, r["src"]) or {}).get("dub")), None)
        if made_from:
            source = Path(made_from).name[: -len(files.SUFFIX)]
            return _err(f"{rel} is already in {to}: it is the {to} dub of {made_from}. To make that dub again (another "
                        f"voice, other lines), call dub with name {source} and to {to} (or ar-SA for the Saudi voice).")
        return _err(f"{rel} is already in {to}.")
    if lines:
        why = await _keep_lines(root, p["rows"], to, lines)
        if why:
            return _err(why)
        p, why = await planned()
        if why:
            return why
    if p["missing"]:
        return (f"What is said in {rel}, sentence by sentence ({len(p['rows'])}), with how long each is said:\n"
                f"{dubbing.listing(p['rows'], to)}\n"
                f"Translate each into {to} FOR SPEAKING: natural, the same meaning, and about as long to say as the "
                "original (a little shorter is better than longer; numbers and names kept). Then call dub with name "
                f"{name}, to {to} and lines: exactly {len(p['rows'])} strings, in this order, without the numbers. "
                "The same translation is used for subtitles and captions in that language.")

    slots = p["slots"]
    dub_name = files.claim(root, chat, f"{name}-{to}")
    audio_rel, words_rel = files.voice_audio(dub_name), files.voice_words(dub_name)
    key = hashlib.sha256(f"{getattr(workspace, 'subject', '')}|dub|{name}|{to}|{voice_id}|"
                         f"{json.dumps(slots, sort_keys=True)}".encode()).hexdigest()
    try:
        old = json.loads((root / words_rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    if old and (old.get("dub") or {}).get("key") == key and (root / audio_rel).is_file():
        words, reused = old, True
    else:
        reused = False
        slot_name = f"dub:{dub_name}"
        pending = files.voice_pending(root, chat, slot_name)
        if pending and pending.get("key") == key:
            token = pending["token"]
        else:
            try:
                job = await video.dub(workspace, slots, language=to, voice_id=voice_id, key=key)
            except video.Refused as e:
                return _err(f"the dub was not made: {e}")
            token = job["token"]
            files.voice_started(root, chat, slot_name, token, key)
        r = await video.wait(workspace, token, BUDGET["dub"])
        if r.get("state") == "pending":
            return (f"Still reading the {to} dub of {name} ({len(slots)} sentences; about {r.get('eta_s', 60)} s more, and "
                    f"the first voice of a session also loads the voice).{report.queue_text([(None, r)])} Call dub again "
                    "with the same name and to to collect it.")
        if r.get("state") != "done":
            files.voice_done(root, chat, slot_name)
            return _err(f"the dub failed: {r.get('error') or r.get('state')}.")
        tmp = root / ".tmp" / (chat or "video")
        dest = tmp / f"{dub_name}.m4a.part"
        await video.fetch(workspace, token, dest, tmp, what="audio")
        data = dest.read_bytes()
        dest.unlink(missing_ok=True)
        words = r.get("words") or {}
        if p["translations"]:
            words["translations"] = p["translations"]
        words["dub"] = {"from": rel, "to": to, "key": key}
        async with lock(root / audio_rel):
            await write_fig(root, audio_rel, data, by="agent", reason="video-dub")
            await write_fig(root, words_rel, json.dumps(words, ensure_ascii=False, indent=1).encode("utf-8"),
                            by="agent", reason="video-dub")
        files.voice_done(root, chat, slot_name)

    new_html, notes, dub_id = dubbing.compose(html, p, to=to, src=audio_rel)
    dub_name, drel, named = await _save(root, chat, dub_name, new_html, "video-dub")
    text, blocks, clean = await _checks(workspace, root, drel, new_html)
    said = {"default": "the Standard Arabic voice", "saudi": "the Saudi voice"}.get(voice_id, f"voice {voice_id}") \
        if to == "ar" else f"voice {voice_id}"
    switch = ({"default": "for the Saudi voice, call dub again with to: \"ar-SA\"",
               "saudi": "for the Standard Arabic voice, call dub again with to: \"ar\" and voice: \"default\""}
              .get(voice_id) if to == "ar" else None)
    head = [f"{'Already made' if reused else 'Made'} the {to} dub of {rel}: {drel}, with its voice {audio_rel} "
            f"({len(slots)} sentences, read in {said}).{named}"
            + (" (The same lines and voice as before, so nothing was read again.)" if reused else "")
            + (f" If that is not the voice the person asked for: {switch}." if switch else ""),
            dubbing.fits_text(words.get("sentences") or [], slots)]
    changed = []
    voices = [i for i, k in p["tracks"].items() if k == "voice"]
    clips = [i for i, k in p["tracks"].items() if k == "footage"]
    if voices:
        changed.append(f"the voice-over ({', '.join(voices)}) is replaced by the dub (<audio id=\"{dub_id}\">)")
    if clips:
        changed.append(f"the clips' own sound ({', '.join(clips)}) plays quietly under it")
    if "captions" in notes:
        changed.append("the captions show the dub's words" + (f", and the box that showed the {to} translation now shows "
                                                               "the original language" if "swapped" in notes else ""))
    if "no_root" in notes:
        changed.append(f"the dub's <audio id=\"{dub_id}\" src=\"{audio_rel}\" data-start=\"0\"> could NOT be placed "
                       "(no root found): add it at the root with `edit`")
    head.append("In the new video: " + "; ".join(changed) + "; everything else is as it was.")
    if "arabic_font" in notes:
        head.append(f"The captions box was styled for the original language: it is now right to left with an Arabic "
                    f"family ({dubbing.ARABIC_FAMILY}, in <style data-cycls-dub>); restyle it if the brand calls for another.")
    head.append(f"On-screen text (titles, labels) is still in the original language: translate it with `edit` on "
                f"{dub_name} when the person wants the whole video in {to} (Arabic text needs dir=\"rtl\" and an Arabic "
                "family), look at the sheet, then render it. Tell the person the voice is a built-in synthetic voice, "
                "not the speaker's own.")
    return _result("\n".join(h for h in head if h) + "\n\n" + text, blocks, note, _shown(drel, dub_name, clean))


def _clip_file(root, path):
    """A clip the model named → (the file, its workspace path), or the error to answer with."""
    try:
        full = _resolve_path(path.strip(), root)
    except ValueError as e:
        return _err(str(e))
    if not full.is_file():
        return _err(f"{path} is not a file in the workspace.")
    rel = full.relative_to(Path(root).resolve()).as_posix()
    if full.suffix.lower().lstrip(".") not in media.FOOTAGE_TYPES:
        return _err(f"{rel} is not a video file this tool reads ({', '.join(sorted(media.FOOTAGE_TYPES))}).")
    size = full.stat().st_size
    if size > media.MAX_FOOTAGE_BYTES:
        return _err(f"{rel} is {size / 1048576:.0f} MB; a clip is at most {media.MAX_FOOTAGE_BYTES // 1048576} MB. "
                    "Cut it shorter, or export it smaller.")
    return full, rel


def _log_footage(chat, fetch_ms, full, r, seconds, timing=None, batch=None):
    """One line a footage call: where its time went (a stock clip's search and download, hashing, sending,
    reading on the service, and the service's own steps) — what to make faster comes from these. `batch`: how
    many clips the call fetched side by side."""
    from ..logs import log
    try:
        size = full.stat().st_size
    except OSError:
        size = None
    ms = r.get("ms") or {}
    timing = timing or {}
    service = (r.get("info") or {}).get("ms") if isinstance(r.get("info"), dict) else None
    log("video_footage", chat_id=chat, stock=fetch_ms is not None, fetch_ms=fetch_ms, bytes=size,
        search_ms=timing.get("search_ms"), download_ms=timing.get("download_ms"),
        hash_ms=ms.get("hash"), send_ms=ms.get("send"), read_ms=ms.get("read"), state=r.get("state"),
        reused=r.get("reused"), total_ms=round(seconds * 1000) + (fetch_ms or 0),
        **({"service_ms": service} if isinstance(service, dict) else {}), **({"batch": batch} if batch else {}))


async def _made_ready(workspace, root, chat, full, rel, language, again_with="footage", timed=None, batch=None):
    """clip.make_ready within this call's budgets → its result, or what to answer: still sending or
    reading (call again), or why it cannot be. `timed` (a stock fetch's ms, the file): a call that stops
    early is logged too."""
    import time

    from . import clip

    from . import stock

    t0 = time.monotonic()
    try:
        r = await clip.make_ready(workspace, root, full, rel, chat=chat, language=language,
                                  send_budget=BUDGET["send"], read_budget=BUDGET["footage"], by="agent",
                                  transcribe=not stock.fetched(rel))
    except clip.TooLong as e:
        return report.too_long_text(rel, e.duration, e.longest)
    except clip.NotReady as e:
        return _err(str(e))
    if timed and r["state"] != "ready":
        _log_footage(chat, timed[0], timed[1], r, time.monotonic() - t0, timed[2] if len(timed) > 2 else None, batch)
    if r["state"] == "sending":
        return (f"Still sending {rel} ({r['sent'] / 1048576:.0f} of {r['size'] / 1048576:.0f} MB so far). Call "
                f"{again_with} again with the same path: it goes on from there.")
    if r["state"] == "reading":
        return (f"Still reading {rel} (about {r['eta_s']} s more: it is being made ready and listened to). Call "
                f"{again_with} again with the same path to collect it.")
    return r


async def _editor(workspace, root, chat, inp, note=""):
    """The editor opened for the person on a clip of theirs (the clip made ready, and a video that is the
    clip alone written for it, clip.py) or on a video already here (`name`)."""
    from . import clip

    path = inp.get("path")
    if isinstance(path, str) and path.strip():
        got = _clip_file(root, path)
        if isinstance(got, str):
            return got
        full, rel = got
        comp = clip.composition_of(root, rel)
        if comp:
            return _result(f"{rel} was rendered from {comp}: that video is open in the editor for the person.", [],
                           note, _editing(comp))
        r = await _made_ready(workspace, root, chat, full, rel, inp.get("language"), again_with="editor")
        if isinstance(r, str):
            return r
        try:
            comp, made, notice = await clip.starter(root, rel, r["info"], by="agent")
        except clip.NotReady as e:
            return _err(str(e))
        files.remember(root, chat, Path(comp).name[: -len(files.SUFFIX)])
        lead = (f"Made {comp}: the clip alone, whole, as it is." if made else
                f"{comp} is the video made from this clip before, with any changes made to it since.")
        text = (f"{lead} It is open in the editor for the person, who can trim it, cut parts out, split it, set "
                "its volume, fix a word of what is said or cut words out in its transcript, cut the pauses, add captions, "
                "a text or music, make other sizes, and render "
                "it. Tell them so in a sentence, and leave the "
                "video as it is unless they ask for a change; when they do, read the file first (they may have "
                "changed it by hand)." + (f"\n{notice}" if notice else "") + "\n\n"
                + report.footage_text(rel, r["info"], words_rel=r["words_rel"], reused=r["reused"]))
        return _result(text, [], note, _editing(comp))
    name = files.clean_name(inp.get("name"))
    if not name:
        return _err("editor needs path (the person's clip, to edit by hand) or name (a video already here).")
    comp = files.composition(name)
    if not (root / comp).is_file():
        return _err(f"there is no {comp}.")
    return _result(f"{comp} is open in the editor for the person.", [], note, _editing(comp))


def _editing(comp):
    """The canvas told to open a video in its editor."""
    return [{"type": "ui", "action": "open_canvas", "path": comp, "name": Path(comp).name, "edit": True}]


def _chat_orientation(root, chat):
    """The shape of the video this chat is making (its latest composition's root), as stock search names it, or
    None. A stock clip asked for without an orientation then fits the video: a wide clip cropped into a vertical
    one is enlarged almost twice and comes out soft."""
    for name in reversed(files.load(root, chat).get("names", []) if chat else []):
        try:
            head = (Path(root) / files.composition(name)).read_text(encoding="utf-8")[:6000]
        except OSError:
            continue
        w = re.search(r'data-width\s*=\s*"(\d+)"', head)
        h = re.search(r'data-height\s*=\s*"(\d+)"', head)
        if w and h:
            w, h = int(w.group(1)), int(h.group(1))
            return "portrait" if h > w else "landscape" if w > h else "square"
    return None


async def _footage(workspace, root, chat, inp):
    """A clip made ready for video: sent to the service once (by the hash of its bytes, in pieces,
    going on from where an earlier call stopped), read there on the organisation's GPU, and
    described back — its shots, a sheet of its frames, what is said in it and when. The transcript
    is written beside the clip, where a misheard word can be corrected. A clip already made ready
    costs nothing to ask after again."""
    from . import stock

    import time

    wanted = inp.get("stock")
    if isinstance(wanted, list):
        wanted = list(dict.fromkeys(" ".join(q.split()) for q in wanted if isinstance(q, str) and q.strip()))
        if len(wanted) > 1:
            return await _footage_many(workspace, root, chat, inp, wanted[:STOCK_AT_ONCE])
        wanted = wanted[0] if wanted else None
    credit, others = None, []
    path = inp.get("path")
    fetch_ms, timing = None, {}
    if wanted:
        try:
            pick = inp.get("pick")
            t0 = time.monotonic()
            path, credit, others = await stock.find(root, wanted,
                                                    orientation=inp.get("orientation") or _chat_orientation(root, chat),
                                                    pick=int(pick) if isinstance(pick, (int, float)) and pick >= 0 else 0,
                                                    timing=timing)
            fetch_ms = round((time.monotonic() - t0) * 1000)
        except ValueError as e:
            return _err(str(e))
        except Exception as e:  # noqa: BLE001 - the network, or the stock service
            return _err(f"the stock clip could not be fetched ({type(e).__name__}); try again, or put a clip in the workspace.")
    if not isinstance(path, str) or not path.strip():
        return _err("footage needs path (a clip in the workspace) or stock (a few words to find one).")
    language = inp.get("language")
    if language not in (None, "", "ar", "en"):
        return _err("language: ar or en, or leave it out to have it found.")
    got = _clip_file(root, path)
    if isinstance(got, str):
        return got
    full, rel = got
    t_ready = time.monotonic()
    r = await _made_ready(workspace, root, chat, full, rel, language, timed=(fetch_ms, full, timing))
    if isinstance(r, str):
        return r
    _log_footage(chat, fetch_ms, full, r, time.monotonic() - t_ready, timing)
    info, sheet, words_rel = r["info"], r.get("sheet"), r["words_rel"]
    if inp.get("as") == "reference":
        # "make one like this": the clip read by the service's vision model, shot by shot, to be rebuilt (uploads only)
        from cycls._agent import video
        if wanted:
            return _err("a reference is a video the person gave you (a path in the workspace), not a stock clip.")
        try:
            reading = await video.reference(workspace, r["sha"], brief=str(inp.get("brief") or ""))
        except video.Refused as e:
            return _err(f"{rel} is ready, but it could not be read as a reference: {e}. Describe it from its sheet below "
                        "and what is said in it, and say so to the person.")
        return _result(report.reference_text(rel, reading, info), report.sheet_blocks(sheet, info.get("sheet_times"), rel))
    text = report.footage_text(rel, info, words_rel=words_rel, reused=r["reused"], credit=credit)
    if inp.get("tidy"):
        text += "\n" + report.tidy_text(rel, info)
    if others:
        text += ("\nOther clips that search found (footage {\"stock\": \"…\", \"pick\": n} fetches one): "
                 + "; ".join(others) + ".")
    return _result(text, report.sheet_blocks(sheet, info.get("sheet_times"), rel))


STOCK_AT_ONCE = 4
CUT_AT_ONCE = 6


def _seconds(v):
    """17.5, "17:30", "1:02:03" or "62.5" → seconds, or None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if v >= 0 else None
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        parts = [float(p) for p in v.strip().split(":")]
    except ValueError:
        return None
    if len(parts) > 3 or any(p < 0 for p in parts):
        return None
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total


async def _cut(workspace, root, chat, inp):
    """Parts of a clip too long to use whole (an hour's video): the clip sent to the service whole once, each part
    cut there without re-encoding and kept in videos/footage/ as a clip of its own, then all made ready side by
    side and each described, as footage describes a clip."""
    from cycls._agent import video

    path, parts = inp.get("path"), inp.get("parts")
    if not isinstance(path, str) or not path.strip():
        return _err("cut needs path: the long clip in the workspace.")
    if not isinstance(parts, list) or not parts:
        return _err('cut needs parts: [{"from": "17:30", "to": "18:15", "name": "advice"}, …].')
    if len(parts) > CUT_AT_ONCE:
        return _err(f"at most {CUT_AT_ONCE} parts in one cut; call it again for the rest.")
    got = _clip_file(root, path)
    if isinstance(got, str):
        return got
    full, rel = got
    wanted = []
    for p in parts:
        p = p if isinstance(p, dict) else {}
        start, end = _seconds(p.get("from")), _seconds(p.get("to"))
        if start is None or end is None or end <= start:
            return _err("each part needs from and to (seconds, mm:ss or h:mm:ss), from before to: "
                        + json.dumps(p, ensure_ascii=False)[:120])
        stamp = f"{int(start) // 60:02d}m{int(start) % 60:02d}s"
        name = files.clean_name(p.get("name")) or f"{files.clean_name(Path(rel).stem) or 'clip'}-{stamp}"
        wanted.append((start, end, name))
    if len({n for _, _, n in wanted}) < len(wanted):
        return _err("each part needs a name of its own.")
    sha = await asyncio.to_thread(files.clip_sha, root, rel, full)
    state = await video.clip_state(workspace, sha)
    if state.get("state") == "ready":
        return (f"{rel} is short enough to use whole: make it ready with footage, and trim it in the composition "
                "(data-media-start).")
    if state.get("state") != "uploaded":
        at = int(state.get("at") or 0) if state.get("state") == "partial" else 0
        try:
            at, whole = await video.send_clip(workspace, full, sha, budget=BUDGET["send"], at=at)
        except video.Refused as e:
            return _err(f"{rel} was not taken: {e}")
        if not whole:
            return (f"Still sending {rel} ({at / 1048576:.0f} of {full.stat().st_size / 1048576:.0f} MB so far). "
                    "Call cut again with the same parts: it goes on from there.")
    scratch = root / ".tmp" / (chat or "video")

    async def one(start, end, name):
        rel_part = f"{files.DIR}/footage/{name}.mp4"
        try:
            r = await video.cut_clip(workspace, sha, start, end, root / rel_part, scratch)
        except video.Refused as e:
            return {"rel": rel_part, "start": start, "end": end, "error": str(e)}
        part = _clip_file(root, rel_part)
        if isinstance(part, str):
            return {"rel": rel_part, "start": start, "end": end, "error": part}
        ready = await _made_ready(workspace, root, chat, part[0], rel_part, inp.get("language"), batch=len(wanted))
        return {"rel": rel_part, "start": start, "end": end, "from": r["from"], "duration": r["duration"], "r": ready}

    done = await asyncio.gather(*(one(*w) for w in wanted))
    whole = next((d["duration"] for d in done if d.get("duration")), None)
    lines = [f"Cut {len(done)} part{'s' if len(done) > 1 else ''} from {rel}"
             + (f" ({report.clock(whole)} long)" if whole else "")
             + ", each a clip of its own: name it in a composition like any clip. Times in a part run from its "
               "own start (0); its sheet and transcript below are the part's."]
    blocks = []
    for d in done:
        head = f"- {d['rel']}: {report.clock(d.get('from', d['start']))}–{report.clock(d['end'])} of {rel}"
        if "error" in d:
            lines.append(f"{head}: not cut — {d['error']}")
            continue
        early = d["start"] - d["from"]
        if early > 0.3:
            head += f" (it begins {early:.1f} s before the {report.clock(d['start'])} asked: cut on a key frame)"
        r = d["r"]
        if isinstance(r, str):
            lines.append(f"{head}. {r}")
            continue
        said = head + "\n" + report.footage_text(d["rel"], r["info"], words_rel=r["words_rel"], reused=r["reused"])
        if sum(map(len, lines)) + len(said) > report.MAX_TEXT - 1500:
            # the reply has room for so much: a part past it is described by footage, at no cost (it is ready)
            lines.append(f'{head}: ready. footage {{"path": "{d["rel"]}"}} gives its sheet and what is said in it '
                         "(nothing to wait for: it is ready).")
            continue
        lines.append(said)
        blocks += report.sheet_blocks(r.get("sheet"), r["info"].get("sheet_times"), d["rel"])
    return _result("\n".join(lines), blocks)


async def _footage_many(workspace, root, chat, inp, queries):
    """Several stock clips in one call: each searched, fetched and made ready side by side (the service reads
    two or more at once for an organisation), within the same budgets as one. → the clips that are ready, each
    described with its sheet; those still on their way, to collect by calling again with the same list (the
    ready ones then come back at once, from the workspace and the service)."""
    import time

    from . import stock

    orientation = inp.get("orientation") or _chat_orientation(root, chat)

    async def one(query):
        timing = {}
        t0 = time.monotonic()
        try:
            path, credit, others = await stock.find(root, query, orientation=orientation, timing=timing)
        except ValueError as e:
            return {"query": query, "error": str(e)}
        except Exception as e:  # noqa: BLE001 - the network, or the stock service
            return {"query": query, "error": f"it could not be fetched ({type(e).__name__}); try again, or other words"}
        fetch_ms = round((time.monotonic() - t0) * 1000)
        got = _clip_file(root, path)
        if isinstance(got, str):
            return {"query": query, "error": got}
        full, rel = got
        t1 = time.monotonic()
        r = await _made_ready(workspace, root, chat, full, rel, inp.get("language"), timed=(fetch_ms, full, timing),
                              batch=len(queries))
        if isinstance(r, str):
            return {"query": query, "pending": rel, "why": r}
        _log_footage(chat, fetch_ms, full, r, time.monotonic() - t1, timing, len(queries))
        return {"query": query, "rel": rel, "r": r, "credit": credit, "others": others}

    done = await asyncio.gather(*(one(q) for q in queries))
    ready = [d for d in done if "r" in d]
    parts, blocks = [], []
    parts.append((f"{len(ready)} of {len(queries)} stock clips ready" if len(ready) < len(queries)
                  else f"{len(queries)} stock clips ready, fetched together")
                 + ". Each is below with its sheet: pick the stretches you need from each, and write with "
                   "these — a clip near enough is trimmed, pushed or cropped into place, and the look grades them to "
                   "match. Fetch again only for a shot that is plainly wrong (another subject, a watermark, words "
                   "burnt in).")
    for d in ready:
        info = d["r"]["info"]
        text = f"For {d['query']!r}:\n" + report.footage_text(d["rel"], info, words_rel=d["r"]["words_rel"],
                                                              reused=d["r"]["reused"], credit=d["credit"])
        if d["others"]:
            text += ("\nIf this one is plainly wrong, other clips for these words (footage {\"stock\": \"" + d["query"]
                     + "\", \"pick\": n} fetches one): "
                     + "; ".join(d["others"]) + ".")
        parts.append(text)
        blocks += report.sheet_blocks(d["r"].get("sheet"), info.get("sheet_times"), d["rel"])
    pending = [d for d in done if "pending" in d]
    if pending:
        parts.append("Still on their way: " + ", ".join(f"{d['pending']} ({d['query']!r})" for d in pending)
                     + ". Call footage again with the same stock list to collect them; the ready ones come back at once.")
    failed = [d for d in done if "error" in d]
    if failed:
        parts.append("Not found: " + "; ".join(f"{d['query']!r}: {d['error']}" for d in failed) + ".")
    many = _fetched(chat, [d["rel"] for d in ready if not d["r"].get("reused")])
    if many >= PLENTY:
        parts.append(f"This chat has fetched {many} stock clips: a 15–30 s video uses three to six. Write the video "
                     "with the ones you have before fetching more.")
    return _result("\n\n".join(parts), blocks)


PLENTY = 8         # stock clips one chat has fetched before a reply says to write with them (a 15 s reel
_FETCHED = {}      # on production, 2026-11-09: 11 fetched in four calls for 4 shots, ~2 minutes of the turn)


def _fetched(chat, rels):
    """How many stock clips this chat has fetched (in this process: a nudge, not a limit)."""
    if not chat:
        return 0
    seen = _FETCHED.setdefault(chat, set())
    seen.update(rels)
    if len(_FETCHED) > 2000:
        _FETCHED.pop(next(iter(_FETCHED)))
    return len(seen)


# Words a person or a model uses for a mood, as the library tags it (a word that is a tag counts as itself).
MUSIC_WORDS = {
    "energetic": "upbeat", "energy": "upbeat", "festive": "upbeat", "celebration": "upbeat", "party": "upbeat", "happy": "playful", "fun": "playful", "fast": "upbeat", "dance": "upbeat",
    "chill": "calm", "relaxed": "calm", "soft": "calm", "ambient": "calm", "luxury": "minimal-piano", "elegant": "minimal-piano",
    "piano": "minimal-piano", "acoustic": "warm-acoustic", "guitar": "warm-acoustic", "folk": "warm-acoustic",
    "arabic": "middle-eastern", "oud": "middle-eastern", "ramadan": "middle-eastern", "eid": "middle-eastern",
    "gulf": "middle-eastern", "saudi": "middle-eastern", "khaleeji": "middle-eastern",
    "business": "corporate", "brand": "corporate", "electronic": "tech", "techno": "tech", "startup": "tech",
    "epic": "inspiring", "cinematic": "inspiring", "hopeful": "inspiring", "uplifting": "inspiring", "emotional": "inspiring",
}
MUSIC_SHOWN = 4
# A pace asked for in words, and the tempo band (bpm) a track at that pace sits in. The library's tempo is its steady
# grid's (beats.py keeps it within 70-140 bpm), so a brief that says "energetic" gets a quick track before a slow one
# that is merely tagged upbeat. "120 bpm" asks for that tempo itself.
PACE_WORDS = {
    "slow": {"slow", "calm", "chill", "relaxed", "soft", "gentle", "ambient", "peaceful", "dreamy", "lofi", "lo-fi",
             "unhurried", "spiritual", "emotional", "luxury", "elegant", "sentimental", "reflective"},
    "fast": {"fast", "energetic", "energy", "upbeat", "hype", "dance", "party", "sport", "sports", "action", "festive",
             "celebration", "punchy", "quick", "dynamic", "exciting", "workout", "drive", "driving"},
}
PACE_BPM = {"slow": (60, 96), "fast": (112, 150)}


def _music(query, length=None, chat=None):
    """The library's tracks for a mood or a few words, from the signed contract's data: a few, steady beats first,
    one of them named as the pick. `length` (the video's seconds): the pick's start covers it, and the reply gives
    the beat grid for that length. A query nothing fits says so and names the moods."""
    from .fallback import FALLBACK

    c = contract_mod.cached() or {}
    tracks = (c.get("data") or FALLBACK.get("data") or {}).get("music") or []
    if not tracks:
        return "The music library is not available yet: make this video without music, or with an audio file of the person's."
    moods = sorted({m for t in tracks for m in t.get("mood") or []}, key=lambda m: -sum(m in (t.get("mood") or []) for t in tracks))
    words = [w for w in str(query or "").lower().replace(",", " ").replace("/", " ").split() if w]
    tagged = {MUSIC_WORDS.get(w, w) for w in words} | {"-".join(words)} if words else set()
    length = float(length) if isinstance(length, (int, float)) and 1 <= length <= 600 else None
    asked = re.search(r"(\d{2,3})\s*bpm", str(query or "").lower())
    paces = {p for p, ws in PACE_WORDS.items() if ws & set(words)}
    band = ((int(asked.group(1)) - 8, int(asked.group(1)) + 8) if asked
            else PACE_BPM[next(iter(paces))] if len(paces) == 1 else None)

    def tempo(t):
        """0: in the pace asked for, 1: tempo unknown (no steady beat), 2: off it."""
        if not band:
            return 0
        bpm = t.get("bpm") if (t.get("beat") or {}).get("every") else None
        if not isinstance(bpm, (int, float)) or bpm <= 0:
            return 1
        return 0 if band[0] <= bpm <= band[1] else 2

    def score(t):
        tags = [m.lower() for m in t.get("mood") or []]
        hay = " ".join([t.get("title", ""), t.get("desc", ""), t.get("energy", "")]).lower()
        return 3 * sum(1 for m in tags if m in tagged) + sum(1 for w in words if w in hay)

    steady = lambda t: bool((t.get("beat") or {}).get("every"))  # noqa: E731
    # a tempo named outright ("120 bpm") comes before how many words match; a pace in words breaks ties
    ranked = sorted(tracks, key=(lambda t: (score(t) == 0, tempo(t), -score(t), not steady(t))) if asked
                    else (lambda t: (-score(t), tempo(t), not steady(t))))
    found = bool(words) and score(ranked[0]) > 0
    if words and not found:
        # one track for each of the first moods, steady beats first: something to start from
        ranked, seen = [], set()
        for t in sorted(tracks, key=lambda t: not steady(t)):
            m = (t.get("mood") or ["?"])[0]
            if m not in seen:
                seen.add(m)
                ranked.append(t)
    shown = ranked[:MUSIC_SHOWN]
    _log_music(query, found, length, chat)

    def start_of(t):
        """The first good place to start that leaves the video's length to play."""
        starts = t.get("starts") or [0]
        if length:
            fits = [x for x in starts if (t.get("duration") or 0) - x >= length + 1]
            if fits:
                return fits[0]
        return starts[0]

    if words and not found:
        lines = [f"No track in the library is described by {query!r}. Its moods: {', '.join(moods)}. One track of each "
                 "of the first moods, to start from (or ask again with one of those moods):"]
    else:
        lines = [f"Library tracks{' for ' + repr(query) if words else ''}, the best fit first (use one as src=\"music:<id>\"; "
                 "music only when the person wants it)"
                 + (f", a tempo of {band[0]}-{band[1]} bpm first for the pace asked" if band else "") + ":"]
    for t in shown:
        beat = t.get("beat") or {}
        every = beat.get("every")
        tempo = (f"{_num(t['bpm'])} bpm" if t.get("bpm") else "") + (
            f", a beat every {every:.3f} s" + (f", a bar every {4 * every:.2f} s" if beat.get("bar") is not None else "")
            if every else (", no steady beat" if "beat" in t else ""))
        bits = [", ".join(t.get("mood") or []), tempo.lstrip(", "), f"{int(t.get('duration', 0)) // 60}:"
                f"{int(t.get('duration', 0)) % 60:02d}" if t.get("duration") else ""]
        line = f"- {t['id']}: {t.get('title', '')} — {'; '.join(b for b in bits if b)}"
        if t.get("desc"):
            line += f". {str(t['desc']).rstrip('.')}."
        if t.get("starts") and (len(t["starts"]) > 1 or every):
            line += (f" Good places to start (data-media-start){', each on a beat' if every else ''}: "
                     f"{', '.join(_num(x) for x in t['starts'])} s.")
        lines.append(line)
    pick = shown[0]
    every = (pick.get("beat") or {}).get("every")
    at = start_of(pick)
    lines.append("")
    lines.append(f"Pick: {pick['id']}, data-media-start=\"{_num(at)}\". Take it unless the person asked for something "
                 "else: you cannot hear these, so another search will not tell you more.")
    if every and length:
        beats = length / every
        bar = 4 * every
        under, over = int(length // bar) * bar, (int(length // bar) + 1) * bar
        end = under if length - under <= over - length and under > 0 else over
        lines.append(f"Its grid for a {_num(length)} s video: a beat every {every:.3f} s ({beats:.0f} beats), a bar every "
                     f"{bar:.2f} s. Cut on every 2 beats ({2 * every:.2f} s) for a quick pace or on the bars ({bar:.2f} s) for "
                     f"a calm one; scene lengths of 4, 6 or 8 beats are {4 * every:.2f}, {6 * every:.2f} and {8 * every:.2f} s. "
                     f"Ending on a bar: {end:.2f} s.")
    elif every:
        lines.append("Start the music at one of its good places and its beats fall at its data-start, then every beat after "
                     "it (a scene of 4 beats at 0.5 s a beat is 2 s), and a bar every 4 beats from there: put cuts on the "
                     "beats and the big moments on the bars. Give music the video's length (length: seconds) for its grid.")
    if any(steady(t) for t in shown):
        lines.append("Once written, the sound map lists the beats and bars in the video's time, and a cut off the beat is "
                     "pointed out.")
    return "\n".join(lines)


def _log_render(chat, **facts):
    from ..logs import log
    log("video_render", chat_id=chat, **facts)


def _log_music(query, found, length, chat=None):
    from ..logs import log
    log("video_music", chat_id=chat, words=len(str(query or "").split()), found=found, length=length)


def _num(x):
    """A number as the model writes it back: 0.5, 12, 55.388."""
    return f"{x:.3f}".rstrip("0").rstrip(".") if isinstance(x, float) else str(x)


def _lottie(query):
    """The animation library's entries that fit the words asked for, from the signed contract's data."""
    from .fallback import FALLBACK

    c = contract_mod.cached() or {}
    rows = (c.get("data") or FALLBACK.get("data") or {}).get("lottie") or []
    if not rows:
        return "The animation library is not available yet: leave animations out, or use a Lottie file of the person's."
    words = [w for w in str(query or "").lower().replace(",", " ").split() if w]

    def score(r):
        hay = " ".join([r.get("id", ""), r.get("title", ""), " ".join(r.get("tags") or []), r.get("kind", "")]).lower()
        return sum(2 if w in (r.get("tags") or []) else 1 for w in words if w in hay)

    picked = sorted((r for r in rows if score(r)), key=lambda r: (-score(r), r.get("kind") != "accent")) if words else \
        [r for r in rows if r.get("kind") == "accent"]
    if not picked:
        accents = ", ".join(r["id"] for r in rows if r.get("kind") == "accent")
        return f"Nothing in the animation library for {query!r}. The accents: {accents}. Try other words for an emoji."
    lines = [f"Animations{' for ' + repr(query) if words else ''} (use one as data-lottie=\"lottie:<id>\"):"]
    for r in picked[:10]:
        bits = [r.get("kind", ""), f"{r.get('duration', 0):g} s", "loops" if r.get("loop") else "plays once",
                f"{r.get('w')}x{r.get('h')}" if r.get("w") else "", "data-color recolours it" if r.get("recolour") else ""]
        line = f"- {r['id']}: {r.get('title', '')} — {'; '.join(b for b in bits if b)}"
        if r.get("credit"):
            line += f". Credit (said in the MP4's details for you): {r['credit']}"
        lines.append(line)
    return "\n".join(lines)


PIECES = ("lower-third", "logo-reveal", "chart", "kinetic-title", "end-card", "note")


async def _film(workspace, root, chat, name, inp, note):
    """A film from designed pictures (film.py): the storyboard checked, the person's agreement read, then the pictures,
    the shots and the composition, as far as this call's time goes."""
    from cycls._agent import video
    from . import film

    c = await contract_mod.get(8)
    if not c.get("pictures"):
        return _err("designed pictures are not on in this service: make the video from footage and graphics (write), and do not "
                    "offer a film.")
    offer = not inp.get("shots")         # the name alone (and the photo): only the question, asked before a storyboard is written
    try:
        if not offer:
            film.storyboard(inp)
    except film.Wrong as e:
        return _err(f"the storyboard needs changes, and nothing was made:\n{e}\nThe skill film-direction shows how one is written.")
    product = None
    if inp.get("product"):
        product = film.photo_of(root, inp["product"])
        if isinstance(product, str):
            return _err(product)
    wait = await asyncio.to_thread(film._agreed, root, chat, inp.get("agreed"), product[0] if product else None, product[1] if product else "")
    if wait:
        return wait
    if offer:
        return ("They agreed. Load the skill film-direction if you have not, then call film again with the same name and the whole "
                "storyboard (style, shots, end" + (", product" if product else "") + "): nothing has been made yet.")
    name = files.claim(root, chat, name)
    t0 = time.monotonic()
    try:
        got = await film.make(workspace, root, chat, name, inp, product, budget=BUDGET["film"])
    except (video.Refused, video.OverAllowance) as e:
        return _err(f"the film was not made: {e}")
    from ..logs import log
    log("video_film", chat_id=chat, shots=len(got["story"]["shots"]), pending=len(got["pending"]), failed=len(got["failed"]),
        cost=got["cost"], ms=round((time.monotonic() - t0) * 1000), product=bool(product))
    said = film.said(name, got)
    if got["failed"]:
        why = "\n".join(f"- {k}: {v}" for k, v in got["failed"].items())
        return _result(f"The film {name} is not whole yet:\n{why}\nMade so far:\n{said}\nChange what is said there (a shot's see) and "
                       "call film again with the same name: what is made is kept. When it says the allowance or the account is used "
                       "up, tell the person and make the video another way.", [], note)
    if got["pending"]:
        return _result(f"Still making the film {name} ({', '.join(got['pending'])}). Call film again with the same storyboard to go on: "
                       f"nothing is made twice.\n{said}", [], note)
    html = got["built"]["html"]
    name, rel, named = await _save(root, chat, name, html, "video-film")
    text, blocks, clean = await _checks(workspace, root, rel, html)
    return _result(f"Made the film {rel} from {len(got['story']['shots'])} designed pictures.{named}\n{said}\n{text}\nIt is an ordinary "
                   "composition now. Change a word, the order or a shot with film (same name); nudge small things with edit. When it "
                   "is right, render it, and say once, as you hand it over, that its pictures are AI-made.", blocks, note,
                   _shown(rel, name, clean))


async def _motion(workspace, root, chat, name, rel, inp, note):
    """A motion piece put into the saved video by the service (motion pieces, protocol 5), then the checks."""
    from cycls._agent import video
    from . import brand as brand_mod

    piece = str(inp.get("piece") or "").strip()
    if piece not in PIECES:
        return _err("motion needs piece: lower-third, logo-reveal, chart, kinetic-title, end-card or note.")
    if not (root / rel).exists():
        return _err(f"there is no {rel}; `write` it first.")
    variables = dict(inp.get("vars") or {}) if isinstance(inp.get("vars"), dict) else {}
    try:
        kit = brand_mod.kit(root, _catalogue()[0])
    except Exception:  # noqa: BLE001 - a kit that cannot be read is no kit
        kit = None
    if kit:
        colours = kit.get("colours") or {}
        if piece != "note":     # a note's mark keeps its style's colour (the highlighter's yellow) unless one is named
            variables.setdefault("accent", colours.get("accent") or colours.get("primary"))
        if piece in ("logo-reveal", "chart") and colours.get("background"):
            variables.setdefault("background", colours.get("background"))
        heading = kit.get("heading") or kit.get("body")
        if heading and (heading[1] or heading[2]):
            variables.setdefault("font", heading[0])
        if piece in ("logo-reveal", "end-card") and kit.get("logo"):
            variables.setdefault("logo", kit["logo"])
    if piece == "end-card":
        # the brand's name (in Arabic for an Arabic video, when the kit has it) and its website, from brand.yaml
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
        arabic = bool(re.search(r"<html[^>]*\slang=[\"']?ar", text, re.I))
        for key, value in brand_mod.identity(root, arabic=arabic).items():
            variables.setdefault(key, value)
        if not variables.get("logo") and not variables.get("name"):
            return _err("end-card needs the brand's logo or name: the workspace has no brand kit with either. Give "
                        "vars.name (and vars.logo, a workspace image), or set up the brand kit first.")
    variables = {k: v for k, v in variables.items() if v is not None}
    start = inp.get("start", inp.get("at"))
    start = start[0] if isinstance(start, list) and start else start
    async with lock(root / rel):
        for attempt in (1, 2):
            data = (root / rel).read_bytes()
            try:
                made = await video.piece(workspace, data.decode("utf-8"), piece, start if isinstance(start, (int, float)) else 0,
                                         variables)
            except ValueError as e:
                return _err(f"{piece}: {e}")
            try:
                version = await write_fig(root, rel, made["html"].encode("utf-8"), base=version_of(data), by="agent",
                                          reason="video-motion")
                break
            except Stale:
                if attempt == 2:
                    return _err(f"{rel} changed while the piece was being added (the person is editing it); try again.")
    files.remember(root, chat, name)
    text, blocks, clean = await _checks(workspace, root, rel, made["html"])
    if piece == "end-card":
        s0, length = made.get("start"), made.get("length")
        said = [f"Added the end card to {rel}: its id is {made.get('id')}, from {s0:g} s for {length:g} s"
                if isinstance(s0, (int, float)) and isinstance(length, (int, float)) else f"Added the end card to {rel}"]
        if isinstance(made.get("duration"), (int, float)):
            said.append(f"the video is now {made['duration']:g} s long, the card after the last scene (music that ran to "
                        "the end runs on under it)")
        if made.get("sting"):
            said.append(f"a soft {made['sting']} as the logo lands, so the video does not end on silence")
        said.append("its words come in as the look times them and hold to the last frame")
        return _result("; ".join(said) + f".\n{text}", blocks, note, _shown(rel, name, clean, version))
    if piece == "note" and isinstance(made.get("mark_at"), (int, float)):
        said = (f"Added a {made.get('style') or 'highlighter'} note to {rel}: its id is {made.get('id')}, from {start or 0:g} s; "
                f"its key words are marked at {made['mark_at']:g} s (check that is when they are said, in the footage reply's "
                "word times, and move mark_at if not). Kept off the face like a lower third.")
        return _result(f"{said}\n{text}", blocks, note, _shown(rel, name, clean, version))
    where = {"up": " It sits higher than usual, above the scene's own text.",
             "down": " It sits lower than usual, below the scene's own text."}.get(made.get("moved"), "")
    own = made.get("colours") if isinstance(made.get("colours"), dict) else {}
    hues = " and ".join(f"{what} {own[k]}" for k, what in (("accent", "accent"), ("dark", "dark ground")) if own.get(k))
    if made.get("look"):
        where += f" It is set in the look's type and colours ({made['look']}): it already matches, nothing to re-style."
    elif hues:
        where += f" It takes the video's own colours ({hues}): it already matches, nothing to re-colour."
    return _result(f"Added a {piece} to {rel}: its id is {made.get('id')}, from {start or 0:g} s.{where}\n{text}", blocks,
                   note, _shown(rel, name, clean, version))


_LISTS = ("skill", "stock", "at", "lines", "changes")


def _zoom(raw):
    """A zoom as the model writes it: a CSS selector as it is, or a region however its four numbers are written
    ("x,y: 0,700,1080,600", "0 700 1080 600", "x=0 y=700 w=1080 h=600") as "x,y,w,h". A real chat sent the first
    (2026-11-17), and the renderer, given it as a selector, failed the job."""
    s = str(raw or "").strip()[:200]
    nums = re.findall(r"-?\d+(?:\.\d+)?", s)
    if len(nums) == 4 and re.fullmatch(r"[\sxywh,:=;()\[\]\-\d.]+", s, re.I):
        return ",".join(nums)
    return s


def _lists(inp):
    """A list argument some models send as a JSON string ('["video-direction", "motion-design"]', seen on
    2026-11-09: refused twice, then sent one name a call) → the list itself."""
    out = inp
    for k in _LISTS:
        v = inp.get(k)
        if isinstance(v, str) and v.strip()[:1] == "[":
            try:
                got = json.loads(v)
            except ValueError:
                continue
            if isinstance(got, list):
                out = {**out, k: got}
    return out


async def _exec_video(inp, workspace, ctx=None):
    from cycls._agent import video

    inp = _lists(inp if isinstance(inp, dict) else {})
    root = Path(workspace.root)
    chat = getattr(ctx, "chat_id", None)
    _CHAT.set(chat)
    action = str(inp.get("action") or "").lower().strip()
    loaded = VIDEO_LOADED.get()
    note = _LOADED_NOTE if loaded is False and action != "guide" else ""
    # What each call carried, without its content: argument names, and the few short choices that
    # change what is made (a voice or a language the model meant may be missing or misplaced).
    from ..logs import log
    log("video_call", chat_id=chat, action=action[:20], keys=sorted(str(k)[:20] for k in inp)[:20],
        voice=str(inp.get("voice"))[:20] if "voice" in inp else None, to=str(inp.get("to"))[:12] if "to" in inp else None,
        lines=len(inp["lines"]) if isinstance(inp.get("lines"), list) else None)
    if action not in ACTIONS:
        return _err(f"action must be one of {', '.join(ACTIONS)}.")
    if not video.offered(workspace):
        return _err("Video is not switched on for this organisation.")
    try:
        if action == "guide":
            return await _guide(workspace, root, loaded)
        if action in ("skill", "footage") and (contract_mod.cached() or {}).get("pictures"):
            from . import film
            first = await asyncio.to_thread(film.offer_first, root, chat, action, inp)
            if first:
                return first + note
        if action == "skill":     # text only: the craft, read beside the instructions
            return skill.load(inp.get("skill") if inp.get("skill") is not None else inp.get("name")) + note
        if action == "music":
            from . import brand
            query = inp.get("query") or inp.get("mood") or brand.video_kit(root).get("music")
            return _music(query, inp.get("length"), chat) + note
        if action == "kit":
            return await _kit(root, inp, chat) + note
        if action == "lottie":
            return _lottie(inp.get("query")) + note
        if action == "editor":
            out = await _editor(workspace, root, chat, inp, note)
            return out + note if isinstance(out, str) else out
        if action in ("footage", "cut"):
            out = await (_footage if action == "footage" else _cut)(workspace, root, chat, inp)
            if isinstance(out, str):
                return out + note
            if note:
                out["_model"][-1]["text"] += note
            return out
        name = files.clean_name(inp.get("name"))
        if not name and action not in ("write", "template"):
            # A call that leaves the name out (weaker models do, after a long `lines`) means this
            # chat's video when there is one: its latest.
            mine = files.load(root, chat).get("names") or []
            if action == "dub":     # a dub is made from a video, not from a dub of it
                lang = _language(inp.get("to"))
                mine = [n for n in mine if not n.endswith(f"-{lang}")] or mine
            if mine:
                name = mine[-1]
                note = f"\n(name was left out: {name}, this chat's latest video, was used.)" + note
        if not name:
            return _err("name is required: the video's name, e.g. launch-reel.")
        rel = files.composition(name)

        if action == "write":
            html = inp.get("html")
            if not html and inp.get("path"):
                try:
                    src = _resolve_path(str(inp["path"]), root)
                except ValueError as e:
                    return _err(str(e))
                if not src.is_file() or src.suffix.lower() not in (".html", ".htm"):
                    return _err(f"{inp['path']} is not an HTML file in the workspace.")
                html = src.read_text(encoding="utf-8")
            if not isinstance(html, str) or not html.strip():
                return _err("write needs html (the whole composition) or path (a composition to adopt).")
            if len(html.encode("utf-8")) > MAX_HTML:
                return _err(f"the composition is over {MAX_HTML:,} bytes; keep it to the scenes and their animations.")
            html, said, keep = _branded(root, html)
            name, rel, named = await _save(root, chat, name, html, "video-write")
            said = (" " + said if said else "") + (await _keep_brand_look(root, keep) if keep else "")
            text, blocks, clean = await _checks(workspace, root, rel, html)
            kb = len(html.encode("utf-8")) / 1024
            return _result(f"Saved {rel} ({kb:.1f} KB).{named}{said}\n{text}{_brand_hint(root, html)}{_skill_hint(html)}", blocks, note,
                           _shown(rel, name, clean))

        if action == "film":
            return await _film(workspace, root, chat, name, inp, note)

        if action == "voice":
            language = inp.get("language")
            if language not in (None, "", "ar", "en"):
                return _err("language: ar or en, or leave it out to have it found.")
            voice_id = inp.get("voice") or "default"
            speed = inp.get("speed", 1)
            if not isinstance(speed, (int, float)) or isinstance(speed, bool) or not 0.75 <= speed <= 1.25:
                return _err("speed: 0.75 (slower) to 1.25 (faster); leave it out for the voice's own pace.")
            out = await _voice(workspace, root, chat, name, inp.get("text"), voice_id, language or None, float(speed))
            return out + note if isinstance(out, str) else out

        if action == "template":
            which = inp.get("template")
            given = inp.get("vars")
            if isinstance(given, str):
                try:
                    given = json.loads(given)
                except ValueError:
                    return _err("vars must be an object of the template's variables.")
            if not isinstance(which, str) or not which.strip():
                return _err("template needs template (its name) and vars.")
            try:
                html = await video.fill_template(workspace, which.strip(), _with_brand(root, which, given or {}))
            except video.Refused as e:
                return _err(f"the template was not filled: {e}. Nothing was saved.")
            html, said, keep = _branded(root, html)
            name, rel, named = await _save(root, chat, name, html, "video-template")
            named += (" " + said if said else "") + (await _keep_brand_look(root, keep) if keep else "")
            text, blocks, clean = await _checks(workspace, root, rel, html)
            return _result(f"Made {rel} from the {which} template ({len(html) / 1024:.1f} KB).{named} It is an ordinary "
                           f"composition now: change it with `edit`.\n{text}{_brand_hint(root, html)}{_skill_hint(html)}", blocks, note,
                           _shown(rel, name, clean))

        if action == "edit":
            changes = _read_changes(inp.get("changes"))
            if changes is None:
                return _err("edit needs changes: [{old, new, all?}], each old a non-empty exact text.")
            if not files.mine(root, chat, name) and not (root / rel).exists():
                return _err(f"there is no {rel}; `write` it first.")
            # Against the version read: the person may save from the editor at the same moment (its
            # save takes the store's lock, not this one), so a stale write reads and applies once more.
            async with lock(root / rel):
                for attempt in (1, 2):
                    try:
                        data = (root / rel).read_bytes()
                    except FileNotFoundError:
                        return _err(f"there is no {rel}; `write` it first.")
                    new, why, loose = await asyncio.to_thread(apply_changes, data.decode("utf-8"), changes)
                    if why:
                        return _err(why + _hand_edited(root, rel))
                    new, said, keep = _branded(root, new)
                    try:
                        version = await write_fig(root, rel, new.encode("utf-8"), base=version_of(data), by="agent",
                                                  reason="video-edit")
                        break
                    except Stale:
                        if attempt == 2:
                            return _err(f"{rel} changed while it was being edited (the person is editing it); read "
                                        "it again, then edit.")
            files.remember(root, chat, name)
            said = (" " + said if said else "") + (await _keep_brand_look(root, keep) if keep else "")
            times = quick.moments(data.decode("utf-8"), new)
            if times:
                text, blocks, clean = await _checks(workspace, root, rel, new, kind="look", budget=BUDGET["look"],
                                                    params={"at": times, "zoom": ""})
                text = (f"A small change (no element added or removed; up to three scenes touched): lint, and a frame of what it touched at "
                        f"{', '.join(f'{t:g} s' for t in times)}. The browser check runs beside the render.\n{text}")
            else:
                text, blocks, clean = await _checks(workspace, root, rel, new)
            return _result(f"Edited {rel} ({len(changes)} change{'s' if len(changes) != 1 else ''}).{loose}{said}\n{text}"
                           f"{_brand_hint(root, new)}", blocks, note, _shown(rel, name, clean, version))

        if action == "motion":
            return await _motion(workspace, root, chat, name, rel, inp, note)

        if action == "look":
            try:
                html = (root / rel).read_text(encoding="utf-8")
            except FileNotFoundError:
                return _err(f"there is no {rel}; `write` it first.")
            at = inp.get("at")
            if isinstance(at, (int, float)):
                at = [at]
            if at:
                if not isinstance(at, list) or not all(isinstance(t, (int, float)) for t in at):
                    return _err("at: a list of times in seconds.")
                params = {"at": [float(t) for t in at][:9], "zoom": _zoom(inp.get("zoom"))}
                text, blocks, _ = await _checks(workspace, root, rel, html, kind="look", params=params,
                                                budget=BUDGET["look"], size=inp.get("size"))
            else:
                text, blocks, _ = await _checks(workspace, root, rel, html, budget=BUDGET["look"], size=inp.get("size"))
            return _result(text, blocks, note)

        if action == "render":
            quality = inp.get("quality") or "final"
            if quality not in ("final", "draft"):
                return _err("quality: final or draft.")
            try:
                fps = int(inp.get("fps") or 30)
            except (TypeError, ValueError):
                fps = 0
            if fps not in (30, 60):
                return _err("fps: 30 or 60.")
            out = await _render(workspace, root, chat, name, quality, fps)
            if note and isinstance(out, str):
                out += note
            return out

        if action == "subtitles":
            out = await _translate(root, name, _language(inp.get("to")) if inp.get("to") else None, inp.get("lines"))
            return out + note

        if action == "dub":
            out = await _dub(workspace, root, chat, name, inp.get("to"), _dub_voice(inp), inp.get("lines"), note)
            return out + note if isinstance(out, str) else out

        if action == "restore":
            history = versions.listing(root, rel)
            if not history:
                return _err(f"{rel} has no earlier version.")
            data = versions.read(root, rel, history[0]["id"])
            if data is None:
                return _err("that version could not be read.")
            async with lock(root / rel):
                version = await write_fig(root, rel, data, by="agent", reason="restore")
            return _result(f"Restored {rel} to the version from {history[0]['at'][:19]} UTC. Call `look` to see it.", [],
                           note, [{"type": "ui", "action": "refresh_canvas", "path": rel, "version": version}])
    except video.Unavailable as e:
        return _err(f"Video is unavailable: {e}")
    except RuntimeError as e:
        return _err(f"the video service said: {e}")
    return _err("nothing was done.")


def _video_step(inp):
    inp = inp or {}
    return {"tool_name": "Video", "step": f"{inp.get('action', '')} {inp.get('name', '')}".strip()}
