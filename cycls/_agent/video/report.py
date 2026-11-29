"""What the model is told after a Video call: one text and at most one sheet of frames.

Bounded on purpose. On Kimi K3 a tool's images arrive unlabelled in a later message, so the times
are burned into the sheet; compaction counts base64 at four characters a token, so there is one
small sheet per reply; and the text stays well under the 20,000 characters past which a result is
filed away and only previewed.
"""

MAX_FINDINGS = 25
MAX_TEXT = 12_000


def _finding(f):
    where = []
    if f.get("line"):
        where.append(f"line {f['line']}")
    if f.get("time") is not None:
        where.append(f"at {f['time']} s")
    if f.get("selector"):
        where.append(f"on {f['selector']}")
    head = f"{f.get('code', 'issue')}" + (f" ({', '.join(where)})" if where else "")
    text = f"- {head}: {str(f.get('message') or '').strip()}"
    if f.get("fixHint"):
        text += f" Fix: {str(f['fixHint']).strip()}"
    return text[:900]


# What the look did on purpose, said by the service as a finding of severity info (cycls-video quirks.FACE_NOTE): told
# apart from the findings, so nothing reads it as a fault to fix (the render reply asks for a fix when there are any).
NOTES = {"kept_off_face"}


def _note(f):
    said = str(f.get("message") or "").strip()
    where = f" (on {f['selector']})" if f.get("selector") and f["selector"] not in said else ""
    text = f"- {said}{where}"
    if f.get("fixHint"):
        text += f" {str(f['fixHint']).strip()}"
    return text[:900]


def findings_text(findings, *, title):
    notes = [f for f in findings if f.get("code") in NOTES]
    findings = [f for f in findings if f.get("code") not in NOTES]
    errors = [f for f in findings if f.get("severity") == "error"]
    rest = [f for f in findings if f.get("severity") != "error"]
    shown = (errors + rest)[:MAX_FINDINGS]
    lines = []
    if shown:
        lines = [f"{title}: {len(errors)} error{'s' if len(errors) != 1 else ''}, "
                 f"{len(rest)} warning{'s' if len(rest) != 1 else ''}."]
        lines += [_finding(f) for f in shown]
        if len(findings) > len(shown):
            lines.append(f"(and {len(findings) - len(shown)} more)")
    elif notes:
        lines = [f"{title}: no issues."]
    if notes:
        lines.append("Done on purpose by the look, not issues:")
        lines += [_note(f) for f in notes[:6]]
    return "\n".join(lines)


def sheet_blocks(sheet_b64, times, rel):
    """The sheet as the model receives it: a line saying what it is, then the image."""
    if not sheet_b64:
        return []
    when = ", ".join(f"{t:g} s" for t in times or [])
    return [{"type": "text", "text": f"Frames of {rel}" + (f" at {when}" if when else "") +
             " — each cell is labelled with its number and time:"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": sheet_b64}}]


LOOK_AT_IT = ("Look at the sheet before you go on: every word on screen readable and inside the frame, nothing "
              "overlapping, numbers and counters showing their values (not stuck at 0), each scene's end state "
              "reached, Arabic joined and right to left, the frames consistent with each other. If anything is off, "
              "fix it with `edit`, or `look` at the moment more closely.")


def _t(x):
    return f"{x:.2f}".rstrip("0").rstrip(".") if isinstance(x, (int, float)) else "?"


def beats_text(b, *, most=32, most_bars=16):
    """A music track's beats in the video's time: where cuts and the big moments go."""
    times, bars, every = b["times"], b.get("bars"), b.get("every")
    shown = ", ".join(_t(x) for x in times[:most])
    if len(times) > most:
        shown += f", … every {every:.3f} s to {_t(times[-1])}" if every else ", …"
    text = f"its beats (every {every:.3f} s) in the video: {shown} s" if every else f"its beats in the video: {shown} s"
    if bars:
        text += ("; bar lines (every 4th beat from where it starts, for the biggest moments): " + ", ".join(_t(x) for x in bars[:most_bars])
                 + (", …" if len(bars) > most_bars else "") + " s")
    return text


def sound_text(sound):
    """The sound map, as the model reads it in place of hearing: the tracks, when each sentence is
    spoken, and the notes (a scene starting inside a word). '' for a silent video."""
    if not sound or not (sound.get("tracks") or sound.get("clips")):
        return ""
    lines = []
    # The pieces of footage, as placed: the model reads its cuts back, since it cannot watch them.
    for c in sound.get("clips") or []:
        if not lines:
            lines.append("Footage:")
        shows = (f"{_t(c.get('media_start'))}–{_t(c.get('media_end'))} s of its clip" if c.get("media_end") is not None
                 else f"its clip from {_t(c.get('media_start'))} s")
        lines.append(f"- {c.get('id') or '(no id)'} ({c.get('src')}): {_t(c.get('start'))}–{_t(c.get('end'))} s of the video "
                     f"shows {shows} ({_t(c.get('of'))} s long)" + ("" if c.get("sound") else ", silent"))
    if not sound.get("tracks"):
        return "\n".join(lines)
    lines.append("Sound map:")
    for t in sound["tracks"]:
        what = (f"music {t['music']}" if t.get("music") else f"sound effect {t['sfx']}" if t.get("sfx")
                else f"{t.get('kind', 'audio')}, {t.get('src')}")
        bits = [f"{_t(t.get('start'))}–{_t(t.get('end'))} s" if t.get("end") is not None else f"from {_t(t.get('start'))} s"]
        if t.get("hit") is not None:
            bits.append(f"hits at {_t(t['hit'])} s")
        if t.get("media_start"):
            bits.append(f"from {_t(t['media_start'])} s into its file")
        if t.get("volume", 1) != 1:
            bits.append(f"level {_t(t['volume'])}")
        if t.get("ducked_by"):
            bits.append(f"dips under {', '.join(t['ducked_by'])}")
        if t.get("fade_out"):
            bits.append(f"fades out over its last {_t(t['fade_out'])} s")
        lines.append(f"- {t.get('id') or '(no id)'} ({what}): {', '.join(bits)}")
        if (t.get("beats") or {}).get("times"):
            lines.append("  " + beats_text(t["beats"]))
    speech = sound.get("speech") or []
    if speech:
        lines.append("Spoken: " + " · ".join(f"{_t(s['start'])}–{_t(s['end'])} \"{s['text'][:80]}\"" for s in speech[:20]))
    for n in sound.get("notes") or []:
        lines.append(f"Note: {n}.")
    return "\n".join(lines)


def voice_text(words, rel, *, warnings=(), reused=False, voice_id="default"):
    """A voice-over's reply: the file, its length, when each sentence and word is spoken, and the
    lines to put in the composition."""
    name = rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    head = (f"{'Already made' if reused else 'Made'} {rel} ({_t(words.get('duration'))} s, voice {voice_id}); "
            f"its word timings are in {rel.rsplit('.', 1)[0]}.words.json.")
    lines = [head, "Sentences (seconds into the voice-over):"]
    for s in words.get("sentences") or []:
        lines.append(f"- {_t(s['start'])}–{_t(s['end'])}: {s['text']}")
    w = words.get("words") or []
    if w:
        lines.append("Words: " + " ".join(f"{_t(x['start'])} {x['text']}" for x in w[:160]) + (" …" if len(w) > 160 else ""))
    untimed = [x["text"] for x in w if x.get("untimed")]
    if untimed:
        lines.append(f"Not timed exactly (they share the gap around them): {' '.join(untimed[:12])}.")
    for x in warnings or []:
        lines.append(f"Warning: {x}")
    d = words.get("duration") or 0
    wps = len(w) / d if d else 0
    lines.append(
        f"Put it in the composition once (data-start = when the voice begins in the video; add that to the times above):\n"
        f"  <audio id=\"vo\" src=\"{rel}\" data-start=\"0.5\"></audio>\n"
        f"Captions, at the root: <div class=\"cap\" data-captions=\"vo\" data-cap-style=\"phrase\"></div> "
        f"(or \"word\"). Start scenes between sentences.")
    lines.append(
        f"Length: this take is {_t(d)} s ({wps:.1f} words a second), so the video should end about 1 s after it: "
        f"data-duration {_t(round(d + 1.5, 1))} with the voice at 0.5 s. A longer video needs a longer script — about "
        f"{max(1, round(wps))} more words for each extra second — read again with voice; otherwise the picture runs on "
        f"with nothing to hear, unless music plays under all of it.")
    if name:
        lines.append(f"To change the script, call voice again with name {name}: the old take is kept as a version.")
    return "\n".join(lines)


_LANGUAGES = {"ar": "Arabic", "en": "English"}
MAX_SENTENCES = 60
MAX_SHOTS = 24


def tidy_text(rel, info):
    """The clip tidied (tidy.py): its long pauses out, as the <video> lines to put back to back."""
    from . import tidy

    p = tidy.plan(info.get("transcript"), info.get("duration"), shots=info.get("shots"))
    if not p:
        return "It cannot be tidied: nothing said in it was made out."
    if not p["cuts"] or len(p["pieces"]) == 1 and p["of"] - p["kept"] < 0.5:
        return f"Nothing to tidy: no pause in it is longer than {tidy.PAUSE_S:g} s."
    longest = max(p["cuts"], key=lambda c: c[1])
    ids = [f"piece{i}" for i in range(1, len(p["pieces"]) + 1)]
    return "\n".join([
        f"Tidied (long pauses out, every word kept): {len(p['pieces'])} pieces, {p['kept']:g} s of the clip's "
        f"{p['of']:g} s; {len(p['cuts'])} pauses or silent ends cut (the longest {longest[1]:g} s, at {longest[0]:g} s).",
        "Put the pieces back to back as direct children of the root (never inside a scene), in place of one piece of "
        "this clip; shift data-start if the clip does not open the video:",
        *("  " + line for line in tidy.lines(rel, p, prefix="piece")),
        f"Captions across them: <div class=\"cap\" data-captions=\"{' '.join(ids)}\" data-cap-style=\"phrase\"></div>",
        *([f"A beat was kept before each number ({', '.join(f'{t:g} s' for t in p['beats'][:6])}), so it lands."]
          if p.get("beats") else []),
        *([("Often said as fillers, left in for you to judge (cut one only where it carries nothing): "
            + ", ".join(f"«{w}» at {t:g} s" for w, t in maybe) + ".")] if (maybe := tidy.maybe_fillers(info.get("transcript"))) else []),
        "A cut that feels abrupt is eased by lengthening that piece's data-duration (and moving the pieces after it); "
        "the clip itself is unchanged. Say to the user what was cut.",
    ])


_WEAK = {"fade": "fades in or out", "black": "is black", "shaky": "shakes", "soft": "is soft", "dark": "is dark",
         "blown": "is blown out", "whip": "whips past"}


def quality_lines(q):
    """A clip's best stretch, its weak ones and its light (cycls-video quality.py), as the footage reply says them."""
    if not isinstance(q, dict):
        return []
    lines, span = [], lambda a, b: f"{_t(a)}–{_t(b)} s"
    best = q.get("best") or []
    if best:
        b = best[0]
        lines.append(f"Best stretch: {span(b['start'], b['end'])}" + (f" ({', '.join(b['why'])})" if b.get("why") else "")
                     + ("; also " + ", ".join(span(x["start"], x["end"]) for x in best[1:3]) if len(best) > 1 else "")
                     + ". Start a piece there.")
    weak = [w for w in q.get("avoid") or [] if w.get("what") in _WEAK][:6]
    if weak:
        lines.append("Weak: " + "; ".join(f"{span(w['start'], w['end'])} {_WEAK[w['what']]}" for w in weak) + ".")
    if q.get("words"):
        lines.append(f"Light: {q['words']} (a video matches its clips to each other for you).")
    return lines


def burned_lines(b):
    """Words already burned into the clip (cycls-video burned.py): captions someone added before it was sent, or a
    fixed line of text. Said with the clip, so the video's own captions do not go over them and its text keeps
    clear of that strip."""
    if not isinstance(b, dict) or b.get("kind") not in ("captions", "text"):
        return []
    y0, y1 = float(b.get("y0", 0)), float(b.get("y1", 0))
    mid = (y0 + y1) / 2
    where = "near the top" if mid < 0.35 else "near the bottom" if mid > 0.65 else "across the middle"
    strip = f"{where} ({round(y0 * 100)}–{round(y1 * 100)}% down the frame, {_t(b.get('from'))}–{_t(b.get('to'))} s)"
    if b["kind"] == "captions":
        return [f"Captions are already burned into this clip, {strip}. Don't lay captions of your own over this "
                "stretch: two sets of words at once read as a mistake. Leave the video's captions off where it plays "
                "(or use another stretch, or a crop that leaves them out), and keep your own text out of that strip."]
    return [f"A fixed line of text is burned into this clip, {strip} (a title, a name, a watermark): keep your own "
            "text and captions out of that strip, or use a crop that leaves it out."]


def matched_text(matched):
    """The footage the service evened out (cycls-video match.mjs), as the check's reply says it, or ''."""
    if not isinstance(matched, list) or not matched:
        return ""
    def did(m):
        a = m.get("adjust") or {}
        parts = []
        if a.get("exposure"):
            parts.append(f"{'lifted' if a['exposure'] > 0 else 'darkened'} {abs(a['exposure']):.1f} stops")
        if a.get("temperature"):
            parts.append("warmed" if a["temperature"] > 0 else "cooled")
        if a.get("tint"):
            parts.append("less green" if a["tint"] > 0 else "less magenta")
        if a.get("saturation"):
            parts.append("more vivid" if a["saturation"] > 0 else "calmer in colour")
        if a.get("shadows"):
            parts.append("its shadows opened")
        name = (m.get("src") or "").split("/")[-1]
        dark = any("dark under the grade" in str(o) for o in m.get("off") or [])
        return f"{m.get('id')} ({name}) {', '.join(parts) or 'evened out'}" + (" (too dark under the look's grade)" if dark else "")
    text = "Footage evened out under the look: " + "; ".join(did(m) for m in matched[:6]) + "."
    limited = [m.get("id") for m in matched if m.get("limited")]
    if limited:
        text += (f" {', '.join(limited)} still stands out (the most it is moved): look at it, pick another clip (a darker "
                 "one under a dark look stays murky), or keep it as filmed with data-match=\"none\" if that is meant.")
    else:
        text += " data-match=\"none\" on a <video> keeps it as filmed."
    return text


def clock(s):
    """Seconds as a clip's time: 17:30, or 1:02:03 past an hour."""
    s = int(round(float(s)))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def too_long_text(rel, duration, longest):
    """What the model is told of a clip too long to use whole: cut the moments the video needs from it."""
    return (f"{rel} runs {clock(duration)}: too long to use whole (a clip in a video runs at most {clock(longest)}), "
            "so it is not made ready itself. Cut the moments the video needs from it, each a clip of its own: "
            '{"action": "cut", "path": "' + rel + '", "parts": [{"from": "17:30", "to": "18:15", "name": "advice"}]} — '
            f"up to 6 parts in one call, each at most {clock(longest)}, times as the clip runs (seconds, mm:ss or "
            "h:mm:ss). Take the times the person gave (YouTube chapters, analytics, \"the part where…\"); when they "
            "gave none, ask which moments they want. Give each part some room (10–20 s either side): you trim it "
            "in the composition.")


def footage_text(rel, info, *, words_rel=None, reused=False, credit=None):
    """A clip made ready, as the model reads it in place of watching: what the clip is, where its
    shots change, what is said in it and when, and the lines that put a piece of it in a video."""
    d, w, h = info.get("duration"), info.get("width"), info.get("height")
    sound = "its sound track is silent" if info.get("silent_track") else "no sound"
    if info.get("has_audio"):
        sound = "with sound" + (f" at {info['lufs']:.0f} LUFS" if isinstance(info.get("lufs"), (int, float)) else "")
    lines = [f"{'Already made ready' if reused else 'Made ready'}: {rel} ({_t(d)} s, {w}x{h}, {sound})."]
    src = info.get("source") or {}
    changed = []
    if src.get("width") and (src.get("width"), src.get("height")) != (w, h):
        changed.append(f"{src['width']}x{src['height']}")
    if src.get("fps") and abs(src["fps"] - 30) > 0.5:
        changed.append(f"{src['fps']:g} fps")
    if src.get("hdr"):
        changed.append("HDR")
    if changed:
        lines.append(f"The file is {', '.join(changed)}; a video uses it at {w}x{h}, 30 fps, in standard colour.")
    if credit:
        lines.append(credit)
    shots = info.get("shots") or []
    if len(shots) > 1:
        lines.append("Shots (seconds into the clip): " + ", ".join(f"{_t(a)}–{_t(b)}" for a, b in shots[:MAX_SHOTS])
                     + (f" … ({len(shots)} in all)" if len(shots) > MAX_SHOTS else "") + ".")
    else:
        lines.append("One shot, with no cut in it.")
    lines += quality_lines(info.get("quality"))
    lines += burned_lines(info.get("burned"))
    said = info.get("transcript") or {}
    sentences = said.get("sentences") or []
    first = None
    if sentences:
        lang = _LANGUAGES.get(said.get("language"), said.get("language") or "language not known")
        lines.append(f"What is said in it ({lang}; seconds into the clip):")
        for s in sentences[:MAX_SENTENCES]:
            lines.append(f"- {_t(s['start'])}–{_t(s['end'])}: {s['text']}")
        if len(sentences) > MAX_SENTENCES:
            lines.append(f"(and {len(sentences) - MAX_SENTENCES} more sentences" + (f", in {words_rel}" if words_rel else "") + ")")
        lines.append("A recogniser wrote this down: names, brands and dialect words may be misheard. Check a word that "
                     "matters with the person before it goes in a caption.")
        unheard = said.get("unheard") or []
        if unheard:
            # The service could not make out these stretches (cycls-video listen.py): music or noise,
            # or speech its recogniser lost. Said, so captions there are not taken as complete.
            lines.append("Nothing could be made out at " + ", ".join(f"{_t(a)}–{_t(b)} s" for a, b in unheard[:6])
                         + ": music or noise, or speech the recogniser lost. If someone speaks there, captions will "
                         "miss it: ask the person what is said, or keep captions off that stretch.")
        first = sentences[0]
    elif info.get("has_audio") and info.get("listened") is False:
        lines.append("Its sound was not listened to for speech (a stock clip): take it as ambience or music, and keep "
                     "it low or muted under the video's own sound.")
    elif info.get("has_audio"):
        why = f" ({info['transcript_note']})" if info.get("transcript_note") else ""
        lines.append(f"Nobody is heard speaking in it{why}: its sound is ambience or music.")
    best = (((info.get("quality") or {}).get("best")) or [None])[0]
    if first:
        start = round(max(0.0, first["start"] - 0.15), 2)
        length = round(first["end"] + 0.25 - start, 2)
    elif best:
        start, length = best["start"], round(best["end"] - best["start"], 2)
    else:
        start, length = 0, round(min(d or 5, 5), 2)
    lines.append(
        "Put a piece of it in the composition as a direct child of the root, never inside a scene:\n"
        f"  <video id=\"a\" src=\"{rel}\" data-start=\"0\" data-media-start=\"{_t(start)}\" data-duration=\"{_t(length)}\" "
        "data-track-index=\"0\"></video>\n"
        "data-media-start is where in the clip the piece begins, data-duration how long it shows"
        + (": that example is the first sentence, begun 0.15 s before its first word and ended 0.25 s after its last. "
           "Captions for it: <div class=\"cap\" data-captions=\"a\" data-cap-style=\"phrase\"></div>."
           if first else ": that example is its best stretch." if best else "."))
    focus = info.get("focus") or {}
    if focus.get("points"):
        w, h = info.get("width") or 0, info.get("height") or 0
        shape = "wide" if w > h else "upright" if h > w else "square"
        if (focus.get("most") or 0) > 1 and focus.get("follows") == "speaker":
            many = (f" (up to {focus['most']} faces at once: the one talking is followed, cut to as they take turns"
                    + (f", {focus['changes']} times" if focus.get("changes") else "") + ")")
        elif (focus.get("most") or 0) > 1:
            many = f" (up to {focus['most']} faces at once: the largest is followed)"
        else:
            many = ""
        lines.append(f"A face is on screen in {round(100 * (focus.get('seen') or 0))}% of it{many}. Add data-reframe to a "
                     "<video> of it and its crop follows that face (the frame moves with them, and jumps at a cut): use it "
                     f"whenever the video's shape crops this {shape} clip — a wide clip in a vertical or square video, or "
                     "in the other sizes of the video (data-sizes) — with object-fit: cover and the piece filling its box.")
    if info.get("sheet_times"):
        lines.append("The sheet shows the clip at " + ", ".join(f"{_t(t)}" for t in info["sheet_times"]) + " s: look at it "
                     "to choose what to show.")
    if words_rel and sentences:
        lines.append(f"The words and their times are in {words_rel}. To correct a misheard word, change its text there "
                     "and leave its times: the captions follow (a word written as two, or two as one, is timed from "
                     "the words it replaces).")
    return "\n".join(lines)


def queue_text(waiting):
    """Where a waiting job is, when the service says it is queued behind other videos: [(job, result)]."""
    ahead = [r.get("ahead") for _, r in waiting if r.get("queued") and isinstance(r.get("ahead"), int)]
    if not ahead:
        return ""
    n = max(ahead)
    return (f" Other videos are using the renderers: {n} {'is' if n == 1 else 'are'} ahead of this one, so it waits its "
            "turn; tell the person it is queued.")


def audio_facts(a):
    """A render's sound, measured: loudness and peak."""
    if not a:
        return ""
    bits = [f"{a['lufs']:.1f} LUFS" if a.get("lufs") is not None else "", f"peak {a['peak_dbtp']:.1f} dB" if a.get("peak_dbtp") is not None else ""]
    return "Sound: " + ", ".join(b for b in bits if b) + "." if any(bits) else "Sound: present."


def clip(text):
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n…"


def reference_text(rel, reading, info=None):
    """A video the person showed to say "make one like this", as the agent rebuilds from it: what it is and how it is
    made, shot by shot (read by the service's vision model, reference.py), and how to make it theirs. The clip itself
    stays out of the video: its pictures, logo, people and sound are someone else's."""
    r = reading or {}
    lines = [f"{rel} is a REFERENCE, read to be made again for the person: never put it (or a frame of it) in the video. "
             "Its pictures, logo, people and sound belong to someone else; take its structure and craft only.",
             f"What it is: {r.get('summary', '').strip()}",
             f"The hook (its first second): {r.get('hook', '').strip()}",
             f"Pace: {r.get('pace', '').strip()}. Style: {r.get('style', '').strip()}"]
    if r.get("palette"):
        lines.append("Its colours: " + ", ".join(r["palette"]) + " (use the person's brand colours instead when they have a kit).")
    if (r.get("brand") or "").strip():
        lines.append(f"Its brand: {r['brand'].strip()} — replace every sign of it with the person's own.")
    lines.append(f"{len(r.get('shots') or [])} shots, {float(r.get('duration') or 0):.1f} s, {r.get('width')}x{r.get('height')}:")
    for s in r.get("shots") or []:
        words = f" · on screen «{s['on_screen']}»" if s.get("on_screen") else ""
        lines.append(f"{s['shot']}. {s['start']:.1f}–{s['end']:.1f} s · {s.get('role')} · {s.get('kind')}{words} · "
                     f"picture: {s.get('picture')} · layout: {s.get('layout')} · motion: {s.get('motion')}")
    heard = (info or {}).get("transcript") or {}
    said = [x.get("text", "").strip() for x in (heard.get("sentences") or []) if isinstance(x, dict)] if isinstance(heard, dict) else []
    if said:
        lines.append("What is said in it: " + " ".join(said)[:1200])
    look = r.get("closest_look")
    lines.append(
        "Make it theirs: one scene per shot above (merge shots under a second into one beat), the same lengths scaled to "
        "the length asked, the same hook move, the same pace and the same way type comes in; "
        + (f"start from the {look} look (the closest to it); " if look else "")
        + "the person's words, products, offer and brand kit in place of the reference's; their own photos and clips, or "
        "stock found for the same roles (`footage {stock}`), where it shows footage. Never copy its words unless the person "
        "asks, never its brand name, logo or people. Say in one line what you kept from it and what you changed.")
    lines.append(
        "Products with prices: each product's picture, name and price are ONE unit, timed together — they come in and "
        "leave at the same moment, so a price never sits over another product's picture (a card that peeks in at the side "
        "is the next product; the centre card keeps its own price). Prices with the products' photos: start from a sale "
        "template (`template` sale-carousel for several products, sale-promo for one: the tool works out the numbers and "
        "keeps each photo with its price), then give it the reference's moves with `edit`.")
    return "\n".join(lines)
