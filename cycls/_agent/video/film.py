"""A film made from designed pictures: the model says what is seen and what is said (a storyboard), and the rest is made.

    film {name, style, shots: [{id, see, word?, line?, move?, steam?, pour?, beats?}], end: {name, line?, link?}, type?,
          sound?, music?, seconds?, size?, product?, agreed?}

Each shot's picture is made by the service's picture model (the first one first: it sets the look the others are matched
to), looked at there and made again when it came out wrong; moved on the organisation's GPU (depth, parallax, steam, a
pour), with what stands in front of its words; and all of it put together by the service into an ordinary composition,
cut on the music's beat, the words placed where each picture is calm. Nothing here asks the model for a pixel or a second.

Everything made is kept in the workspace and remembered for the chat (.cache/video/film-<chat>.json), each thing under a
key of what it was made from: the same storyboard again makes nothing again, a changed word is a new edit of the same
pictures, a changed shot is one new picture. A call cut off half-way goes on from where it was.

Pictures are made only once the person has agreed, in their own words, to AI-made pictures (and to their product photo
going to the picture company, when the film shows it): _agreed, as a brand's own voice is kept (run._voice_consent).
"""
import asyncio
import hashlib
import json
import re
import time
from pathlib import Path

from ..design.store import write_fig
from ..paths import _resolve_path
from . import files
from .tool import VIDEO_HEARD

DIR = "videos/film"
MOVES = ("push", "pull", "drift", "rise", "offer", "reveal", "still")
TYPES = ("heritage", "modern", "bold", "classic", "friendly", "loud")
SOUNDS = ("gulf", "soft", "big", "none")
SIZES = {"vertical": (1080, 1920), "portrait": (1080, 1350), "square": (1080, 1080), "wide": (1920, 1080)}
MOST_SHOTS, LEAST_SHOTS = 8, 2
BUDGET = {"picture": 300, "move": 240}
AT_ONCE = 2
PHOTO = (".png", ".jpg", ".jpeg", ".webp")
PHOTO_BYTES = 8 * 1024 * 1024

# Someone who asked for AI pictures themselves: only words that can mean nothing else.
_SAID = re.compile(r"\b(ai|a\.i\.|artificial intelligence|ai[- ]generated)\b|ذكاء\s*[اإ]?ا?صطناعي|الذكاء", re.I)


class Wrong(ValueError):
    """The storyboard needs a change; the message says which."""


# ── the storyboard ───────────────────────────────────────────────────────────

def _text(v, most):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:most]


def storyboard(inp):
    """The model's arguments as a storyboard, checked. Raises Wrong, naming everything to change at once."""
    wrong = []
    shots = inp.get("shots")
    if isinstance(shots, str):
        try:
            shots = json.loads(shots)
        except ValueError:
            shots = None
    if not isinstance(shots, list) or not LEAST_SHOTS <= len(shots) <= MOST_SHOTS or not all(isinstance(s, dict) for s in shots):
        raise Wrong(f"shots: {LEAST_SHOTS} to {MOST_SHOTS} shots, each {{see, word?, line?, move?}}, in order.")
    if _copied({**inp, "shots": shots}):
        wrong.append("this is the skill's example: its words and its world belong to another brand. Find this one's own idea in its "
                     "subject (section 1 of film-direction), then its own place, light and words.")
    style = _text(inp.get("style"), 1200)
    if len(style) < 40:
        wrong.append("style: one paragraph for the whole film, the same for every shot: the place, the light and where it comes "
                     "from, the colours, the lens, the mood (at least a sentence or two)")
    size = str(inp.get("size") or "vertical").lower()
    if size not in SIZES:
        wrong.append(f"size: one of {', '.join(SIZES)}")
    out, seen = [], set()
    for i, s in enumerate(shots):
        sid = files.clean_name(s.get("id") or f"s{i + 1}")[:20] or f"s{i + 1}"
        while sid in seen:
            sid += "x"
        seen.add(sid)
        see, word, line = _text(s.get("see"), 1600), _text(s.get("word"), 60), _text(s.get("line"), 80)
        move = str(s.get("move") or "").lower()
        if len(see) < 40:
            wrong.append(f"shot {sid}: see needs the picture in words, as a photographer would be told it (what, doing what, how near, "
                         "lit from where)")
        if len(word.replace("*", "")) > 22:
            wrong.append(f"shot {sid}: word is the one or two big words (22 letters at most); the rest is its line or another shot")
        if len(line) > 46:
            wrong.append(f"shot {sid}: line is one short line (46 letters at most)")
        if word.count("*") % 2:
            wrong.append(f"shot {sid}: word has a star with no pair (*so* marks the part in the accent colour)")
        if move and move not in MOVES:
            wrong.append(f"shot {sid}: move is one of {', '.join(MOVES)}")
        if not move:
            move = "still" if word else ("push", "drift", "pull")[i % 3]
        beats = s.get("beats")
        out.append({"id": sid, "see": see, "word": word, "line": line, "move": move, "steam": bool(s.get("steam")), "pour": bool(s.get("pour")),
                    "beats": int(beats) if isinstance(beats, (int, float)) and 1 <= beats <= 8 else None, "end": False})
    out[-1]["end"] = True
    end = inp.get("end")
    if isinstance(end, str):
        try:
            end = json.loads(end)
        except ValueError:
            end = {"name": end}
    end = end if isinstance(end, dict) else {}
    end = {"name": _text(end.get("name"), 26), "line": _text(end.get("line"), 40), "link": _text(end.get("link"), 40)}
    if not end["name"]:
        wrong.append("end: {name, line?, link?}: the name the last shot closes on, what to do, where")
    out[-1]["word"] = out[-1]["line"] = ""
    if out[-1]["move"] not in ("still", "reveal"):
        out[-1]["move"] = "reveal"
    if not any(s["word"] for s in out):
        wrong.append("no shot has a word: give two or three of them the words the film is about")
    kind = str(inp.get("type") or "modern").lower()
    sound = str(inp.get("sound") or "soft").lower()
    if kind not in TYPES:
        wrong.append(f"type: one of {', '.join(TYPES)}")
    if sound not in SOUNDS:
        wrong.append(f"sound: one of {', '.join(SOUNDS)}")
    if wrong:
        raise Wrong("\n".join("- " + w for w in wrong))
    secs = inp.get("seconds")
    return {"style": style, "size": size, "shots": out, "end": end, "type": kind, "sound": sound,
            "seconds": float(secs) if isinstance(secs, (int, float)) and 4 <= secs <= 60 else None,
            "music": _text(inp.get("music"), 80), "redo": [files.clean_name(x) for x in (inp.get("redo") or []) if isinstance(x, str)]}


# ── what is remembered ───────────────────────────────────────────────────────

def _book_path(root, chat):
    return Path(root) / files.SIDECAR / f"film-{re.sub(r'[^A-Za-z0-9_-]', '_', chat or 'none')}.json"


def _book(root, chat):
    try:
        got = json.loads(_book_path(root, chat).read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _keep(root, chat, book):
    files._write_json(_book_path(root, chat), book)


def _hash(*parts):
    return hashlib.sha256("\n".join(json.dumps(p, sort_keys=True, ensure_ascii=False) if not isinstance(p, str) else p
                                    for p in parts).encode("utf-8")).hexdigest()


# The skill's worked example: a weaker model hands it back as its own storyboard (seen 2026-12-01, word for word).
EXAMPLE_WORDS = ("خيط *واحد*", "ما *ينقطع*", "من أول ورقة", "كل ملزمة تمسك أختها", "تجليد بالإبرة")
EXAMPLE_STYLE = ("A bookbinder's bench at night in an old Jeddah house. Dark walnut worn smooth, shelves of cloth rolls far behind. One light only: a low lamp from the left, close to the bench, the rest falling into blue-black. Cream paper, oxblood red, brass, blue-black. 100mm macro, shallow focus. Cotton paper with a torn edge, waxed linen thread, iron. Patient, exact.")


def _copied(inp):
    """Whether a storyboard is the skill's example again: two of its lines, or most of its world in the same words."""
    said = {_norm(v) for s in inp.get("shots") or [] if isinstance(s, dict) for v in (s.get("word"), s.get("line")) if v}
    end = inp.get("end") if isinstance(inp.get("end"), dict) else {}
    said |= {_norm(end.get("line"))}
    if sum(_norm(w) in said for w in EXAMPLE_WORDS) >= 2:
        return True
    words = _norm(inp.get("style")).split()
    threes = {tuple(words[i:i + 3]) for i in range(len(words) - 2)}
    ex = _norm(EXAMPLE_STYLE).split()
    return len(threes) >= 8 and sum(tuple(ex[i:i + 3]) in threes for i in range(len(ex) - 2)) > 0.4 * (len(ex) - 2)


# ── the person's agreement ───────────────────────────────────────────────────

QUESTION = ("I can make this as a short film from pictures designed for you. The pictures are made by AI (not filmed), and the "
            "video's details say so. Shall I go ahead? Reply yes (or «موافق»).")
QUESTION_PRODUCT = ("I can make this as a short film from pictures designed for you, showing your real product. The pictures are made by "
                    "AI (not filmed), the video's details say so, and your photo ({photo}) is sent to the company that makes them. Shall I "
                    "go ahead? Reply yes (or «موافق»).")


def _norm(t):
    return re.sub(r"[\W_]+", " ", str(t or "").lower()).strip()


# A yes as people write it (Gulf ones too); anything negative beside it, and it is not one.
_YES = re.compile(r"\b(yes|yeah|yep|ok(ay)?|sure|go ahead|do it|please do|sounds good)\b|\b([اإأ]يه|[اإأ]ي|[اإأ]يو[هةا]|[اأ]كيد|[اأ]وكي?ه?|"
                  r"تمام|يلا|[اأ]بد[اأ]|سوّ?(ه|ها|يه|يها)?|طيب|زين|توكل|كمّ?ل|م[ا]?شي)\b", re.I)
_NO = re.compile(r"\b(no|not|nope|don'?t|do not|never|without|instead|another way|other way|rather)\b|\b(لا|مو|مب|مهب|موب|مش|بدون|بلا|بدال|"
                 r"غير|[اأ]فضّ?ل)\b|من\s+(غير|دون)|\bما\s*[اأ]?(بي|بغى|بغا|ريد|حب)|طريقة\s+(ثانية|ثانيه|اخرى|أخرى)", re.I)
_NO_AI = re.compile(r"(\b(no|not|without|don'?t (use|want)|do not (use|want)|never)\b|\b(بدون|بلا|لا|مو|مب|مش|ما\s*[اأ]?(بي|بغى|بغا|ريد))\b|من\s+(غير|دون))"
                    r"[^.!?؟،,\n]{0,40}(\bai\b|a\.i\.|artificial intelligence|ذكاء|الذكاء)", re.I)


def _agreed(root, chat, quote, photo, photo_sha):
    """None once the person has agreed, else what the model is told: ask, wait, or that they said no. Their own words
    only, from this chat: a quote they did not write is no agreement, and nobody answers for them in the same turn."""
    from .run import _AGREE, _REFUSE

    heard = VIDEO_HEARD.get()
    if heard is None:                # no chat to read (a script, a test): the agreement is given outright, or there is none
        if len(str(quote or "").strip()) >= (12 if photo else 3):
            return None
        return "Error: outside a chat, agreed: the person's own agreement to AI-made pictures" + (" and to their photo being sent" if photo else "") + "."
    book = _book(root, chat)
    mine = book.setdefault("agreed", {})
    key = f"photo:{photo_sha[:16]}" if photo else "pictures"
    if heard and _NO_AI.search(heard[-1]):        # they changed their mind: what they agreed to before no longer counts
        mine.clear()
        book.get("asked", {}).clear()
        _keep(root, chat, book)
        return (f"The person does not want AI pictures (they wrote: «{heard[-1][:160]}»): make the video from footage and graphics, "
                "and do not offer a film again.")
    if mine.get(key) or (not photo and any(k.startswith("photo:") for k in mine)):
        return None
    # they already said so themselves: "make it with AI pictures", or yes to the offer (never enough for their photo)
    if not photo and len(_norm(quote)) >= 2:
        for said in heard:
            if _norm(quote) in _norm(said) and not _REFUSE.search(said) and not _NO_AI.search(said) and _SAID.search(said):
                mine[key] = said[:200]
                _keep(root, chat, book)
                return None
    ask = (QUESTION_PRODUCT.format(photo=photo) if photo else QUESTION)
    asked = book.setdefault("asked", {})
    at = asked.get(key)
    if at is None or at > len(heard):
        asked[key] = len(heard)
        _keep(root, chat, book)
        return ("Nothing was made yet: designed pictures are made only when the person agrees, in their own words. Ask them now, in "
                "their language, with one line on the film's idea, and END YOUR TURN to wait for their reply:\n"
                f"«{ask}»\nWhen they have replied, call film again with the same storyboard; it reads their reply.")
    if len(heard) <= at:
        return "Waiting for the person's own reply about the designed pictures: end your turn and let them answer, then call film again."
    reply = heard[-1]
    yes, no = _AGREE.search(reply) or _YES.search(reply), _REFUSE.search(reply) or _NO.search(reply)
    if not yes or no:
        asked.pop(key, None)
        _keep(root, chat, book)
        if yes:                      # "fine, but without ...": nobody's yes to the whole of it
            return (f"Their reply is not a plain yes («{reply[:160]}»), and nothing was made: say in one line what you understood, ask "
                    "what they would like, and END YOUR TURN.")
        return (f"The person did not agree (their reply: «{reply[:160]}»): make the video the other way, from footage and graphics, or "
                "ask them what they would like instead.")
    mine[key] = reply[:200]
    asked.pop(key, None)
    _keep(root, chat, book)
    return None


_CLIP = re.compile(r"\.(mp4|mov|m4v|webm|mkv)\b", re.I)


def offer_first(root, chat, action, inp):
    """What a chat that reaches for a promo's skills or for stock clips is told, once, before it has offered a film: the
    guide says so too, and a model reads "shots of coffee" as a wish for real footage and goes past it (2026-12-01). "" = go
    on: it was offered, they sent a clip of their own or want no AI, or this was said already (then the video is of another
    kind, and the model has said so by calling again)."""
    if action == "skill":
        want = inp.get("skill") if inp.get("skill") is not None else inp.get("name")
        if "promo-reel" not in str(want or ""):
            return ""
    elif not (action == "footage" and inp.get("stock")):
        return ""
    heard = VIDEO_HEARD.get()
    if heard is None or not chat or any(_CLIP.search(h) or _NO_AI.search(h) for h in heard):
        return ""
    book = _book(root, chat)
    if book.get("asked") or book.get("agreed"):
        return ""
    at = book.get("offer_first")
    if isinstance(at, (int, float)) and not 0 <= time.time() - at < 8:       # calls sent side by side are told the same
        return ""
    if at is None:
        book["offer_first"] = time.time()
        _keep(root, chat, book)
    return ("Nothing was loaded or fetched yet. Is this a promo, a launch, a greeting or a brand film, and did they send NO clip of "
            "their own? Then offer a film first: call `film` with only a name (and product, when they sent a photo of it), ask the "
            "question it gives you, and end your turn. Words like \"shots of coffee\" or «لقطات قهوة» say what they want to SEE; "
            "designed pictures show exactly that, and stock rarely has it. For a video of another kind, or when they asked for real "
            "or stock footage in so many words, make this call again.")


# ── the music ────────────────────────────────────────────────────────────────

def _track(query, seconds):
    """A library track for the film and where it starts → {id, start, beat}, or None (no music)."""
    from .contract import cached
    from .fallback import FALLBACK

    q = (query or "").strip().lower()
    if q in ("none", "no", "silent", "بدون"):
        return None
    tracks = ((cached() or {}).get("data") or FALLBACK.get("data") or {}).get("music") or []
    steady = [t for t in tracks if (t.get("beat") or {}).get("every")]
    if not steady:
        return None
    words = [w for w in re.split(r"[\s,/]+", q or "calm") if w]

    def score(t):
        tags = [m.lower() for m in t.get("mood") or []]
        hay = " ".join([t.get("title", ""), t.get("desc", "")]).lower()
        return (10 if t["id"].lower() == q else 0) + 3 * sum(1 for w in words if w in tags) + sum(1 for w in words if w in hay)

    best = max(steady, key=lambda t: (score(t), -abs((t.get("bpm") or 0) - 84)))
    starts = [x for x in best.get("starts") or [0] if (best.get("duration") or 0) - x >= (seconds or 20) + 1] or [0]
    return {"id": best["id"], "start": starts[1] if len(starts) > 1 else starts[0], "beat": best["beat"]["every"], "title": best.get("title", "")}


# ── making it ────────────────────────────────────────────────────────────────

async def _bytes(workspace, root, chat, token, what, dest):
    from cycls._agent import video
    tmp = Path(root) / ".tmp" / (chat or "video")
    part = tmp / f"{dest.name}.part"
    await video.fetch(workspace, token, part, tmp, what=what)
    data = part.read_bytes()
    part.unlink(missing_ok=True)
    return data


def _ext(data):
    return ".jpg" if data[:3] == b"\xff\xd8\xff" else ".webp" if data[:4] == b"RIFF" else ".png"


async def _picture(workspace, root, chat, name, story, s, rec, like, product, deadline):
    """The shot's picture made (or the one it already has) → "done", "pending", or a sentence saying why not."""
    from cycls._agent import video

    key = _hash("picture", story["style"], s["see"], story["size"], bool(s["word"] or s["end"]), product[1] if product else "", rec.get("again", 0))
    if rec.get("picture_key") == key and rec.get("picture") and (Path(root) / rec["picture"]).is_file():
        return "done"
    if rec.get("picture_job") != key or not rec.get("picture_token"):
        ask = dict(words=bool(s["word"] or s["end"]), product=product[2] if product else None,
                   key=_hash(key, name, chat or "", str(rec.get("failures", 0))))
        try:
            job = await video.make_picture(workspace, s["see"], story["style"], SIZES[story["size"]], like=like and like.get("picture_kept"), **ask)
        except video.Gone:                 # the door was restarted: the look goes with the picture itself, never without it
            data = (Path(root) / like["picture"]).read_bytes()
            job = await video.make_picture(workspace, s["see"], story["style"], SIZES[story["size"]],
                                           like_file=(hashlib.sha256(data).hexdigest()[:32] + _ext(data), data), **ask)
        rec.update(picture_job=key, picture_token=job["token"])
    r = await video.wait(workspace, rec["picture_token"], max(5, min(BUDGET["picture"], deadline - time.monotonic())))
    if r.get("state") == "pending":
        return "pending"
    if r.get("state") != "done":
        rec.pop("picture_token", None)
        rec["failures"] = int(rec.get("failures") or 0) + 1        # asked for again, it is a new picture
        if r.get("state") in ("gone", "expired"):
            return "pending"
        return r.get("error") or "the picture was not made"
    data = await _bytes(workspace, root, chat, rec["picture_token"], "picture", Path(f"{name}-{s['id']}.picture"))
    rel = f"{DIR}/{name}-{s['id']}{_ext(data)}"
    await write_fig(root, rel, data, by="agent", reason="film-picture")
    p = r.get("picture") or {}
    rec.update(picture_key=key, picture=rel, picture_kept=rec["picture_token"], note=p.get("note") or "", tries=p.get("tries") or 1,
               cost=round(float(rec.get("cost") or 0) + float(p.get("cost") or 0), 4), new=True)
    return "done"


async def _moved(workspace, root, chat, name, story, s, rec, seconds, deadline):
    """The shot made from its picture: its plate in videos/footage, what stands before its words beside the picture."""
    from cycls._agent import video

    key = _hash("move", rec["picture_key"], s["move"], s["steam"], s["pour"], story["size"])
    plate, front = f"videos/footage/{name}-{s['id']}.mp4", f"{DIR}/{name}-{s['id']}-front.webp"
    if rec.get("move_key") == key and float(rec.get("seconds") or 0) >= seconds - 0.02 and (Path(root) / plate).is_file() and (Path(root) / front).is_file():
        return "done"
    long = round(min(8.0, seconds + 0.35), 2)
    jobkey = _hash(key, long)
    if rec.get("move_job") != jobkey or not rec.get("move_token"):
        params = {"seconds": long, "move": s["move"], "steam": s["steam"], "pour": s["pour"], "ai": True}
        try:
            job = await video.move_picture(workspace, SIZES[story["size"]], params, picture=rec.get("picture_kept"), key=_hash(jobkey, name, chat or "", str(rec.get("failures", 0))))
        except video.Gone:                   # the door was restarted: the picture is sent from the workspace instead
            data = (Path(root) / rec["picture"]).read_bytes()
            job = await video.move_picture(workspace, SIZES[story["size"]], params, file=(_ext(data), data), key=_hash(jobkey, name, chat or "", str(rec.get("failures", 0)), "file"))
        rec.update(move_job=jobkey, move_token=job["token"])
    r = await video.wait(workspace, rec["move_token"], max(5, min(BUDGET["move"], deadline - time.monotonic())))
    if r.get("state") == "pending":
        return "pending"
    if r.get("state") != "done":
        rec.pop("move_token", None)
        rec["failures"] = int(rec.get("failures") or 0) + 1
        if r.get("state") in ("gone", "expired"):
            return "pending"
        return r.get("error") or "the shot was not made"
    token = rec["move_token"]
    data = await _bytes(workspace, root, chat, token, "plate", Path(f"{name}-{s['id']}.mp4"))
    await write_fig(root, plate, data, by="agent", reason="film-shot")
    await write_fig(root, front, await _bytes(workspace, root, chat, token, "front", Path(f"{name}-{s['id']}-front.webp")), by="agent", reason="film-shot")
    shot = r.get("shot") or {}
    rec.update(move_key=key, seconds=float(shot.get("seconds") or long), quiet=shot.get("quiet"), facts=shot.get("facts") or {})
    return "done"


def _why(e):
    return str(e)[:300]


async def make(workspace, root, chat, name, inp, product=None, budget=420):
    """The storyboard made into a film → {"html", "name", "lines": what the reply says, "pending": [...], "failed": {...}}."""
    from cycls._agent import video

    story = storyboard(inp)
    deadline = time.monotonic() + budget
    book = _book(root, chat)
    film = book.setdefault("films", {}).setdefault(name, {"shots": {}})
    recs = film["shots"]
    for sid in story["redo"]:
        if sid in recs:
            recs[sid]["again"] = int(recs[sid].get("again") or 0) + 1
    shots = story["shots"]
    for s in shots:
        recs.setdefault(s["id"], {})["new"] = False
    # the track first: its beat is how long each shot is held
    music = _track(story["music"], story["seconds"])
    wire = {"width": SIZES[story["size"]][0], "height": SIZES[story["size"]][1], "type": story["type"], "sound": story["sound"], "end": story["end"],
            "seconds": story["seconds"], **({"music": music} if music else {})}
    plan = await video.build_film(workspace, wire, [{k: s[k] for k in ("word", "end", "beats") if s.get(k)} for s in shots], plan=True)
    lengths = plan["lengths"]
    failed, pending = {}, []
    gate = asyncio.Semaphore(AT_ONCE)

    async def one(s, like):
        async with gate:
            try:
                got = await _picture(workspace, root, chat, name, story, s, recs[s["id"]], like, product, deadline)
            except (video.Refused, video.OverAllowance) as e:
                got = _why(e)
            finally:
                _keep(root, chat, book)
            if got == "pending":
                pending.append(s["id"])
            elif got != "done":
                failed[s["id"]] = got

    # the first picture sets the look; the others are matched to it
    lead = film.get("lead") if film.get("lead") in recs and recs[film["lead"]].get("picture") else shots[0]["id"]
    first = next((s for s in shots if s["id"] == lead), shots[0])
    await one(first, None)
    if first["id"] not in failed and first["id"] not in pending:
        film["lead"] = first["id"]
        like = recs[first["id"]]
        await asyncio.gather(*(one(s, like) for s in shots if s["id"] != first["id"]))

    async def two(s, seconds):
        async with gate:
            try:
                got = await _moved(workspace, root, chat, name, story, s, recs[s["id"]], seconds, deadline)
            except (video.Refused, video.OverAllowance) as e:
                got = _why(e)
            finally:
                _keep(root, chat, book)
            if got == "pending":
                pending.append(s["id"])
            elif got != "done":
                failed[s["id"]] = got

    ready = [(s, n) for s, n in zip(shots, lengths) if recs[s["id"]].get("picture") and s["id"] not in failed and s["id"] not in pending]
    await asyncio.gather(*(two(s, n) for s, n in ready))
    _keep(root, chat, book)
    out = {"story": story, "pending": sorted(set(pending)), "failed": failed, "recs": {s["id"]: recs[s["id"]] for s in shots}, "music": music,
           "cost": round(sum(float(recs[s["id"]].get("cost") or 0) for s in shots), 2)}
    if out["pending"] or failed:
        return out
    built = await video.build_film(workspace, wire, [
        {"id": s["id"], "file": f"videos/footage/{name}-{s['id']}.mp4", "front": f"{DIR}/{name}-{s['id']}-front.webp", "clip_seconds": recs[s["id"]]["seconds"],
         "move": s["move"], "quiet": recs[s["id"]]["quiet"], "accent": (recs[s["id"]].get("facts") or {}).get("accent") or "#d8a04a",
         **{k: s[k] for k in ("word", "line", "end", "beats") if s.get(k)}} for s in shots])
    return {**out, "built": built}


def photo_of(root, path):
    """The person's product photo as it is sent → (workspace path, its sha256, (name, bytes)), or the sentence that says why not."""
    try:
        full = _resolve_path(str(path), root)
    except ValueError as e:
        return str(e)
    if not full.is_file() or full.suffix.lower() not in PHOTO:
        return f"product: {path} is not a PNG, JPEG or WebP photo in the workspace."
    data = full.read_bytes()
    if len(data) > PHOTO_BYTES:
        return f"product: {path} is over 8 MB; save a smaller copy and name that."
    sha = hashlib.sha256(data).hexdigest()
    rel = full.resolve().relative_to(Path(root).resolve()).as_posix()
    return rel, sha, (sha[:32] + full.suffix.lower(), data)


def said(name, got):
    """The reply's lines about what was made."""
    story, recs, built = got["story"], got["recs"], got.get("built")
    lines = []
    for s in story["shots"]:
        r = recs[s["id"]]
        bits = [r.get("picture") or "not made yet"]
        if r.get("note"):
            bits.append(f"LOOK AT IT: {r['note']}. Reword its see (or redo: [\"{s['id']}\"]) if it shows")
        lines.append(f"- {s['id']} ({'the end' if s['end'] else s['word'].replace('*', '') or 'no words'}, {s['move']}): " + "; ".join(bits))
    if built:
        hidden = [p["word"] for p in built["placed"] if p.get("behind")]
        lines.append(f"Held {', '.join(str(b) for b in built['beats'])} beats: {built['seconds']:g} s."
                     + (f" Behind what stands in front: {', '.join(hidden)}." if hidden else "")
                     + (f" Music: {got['music']['id']} from {got['music']['start']:g} s, every cut on its beat." if got["music"] else " No music."))
    if got["cost"]:
        lines.append(f"Pictures so far: about ${got['cost']:.2f}.")
    return "\n".join(lines)
