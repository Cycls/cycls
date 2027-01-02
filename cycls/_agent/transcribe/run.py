"""The Transcribe tool's executor: a recording in the workspace → what is said in it.

A deployed Cycls function hears it (examples/functions/transcribe.py: tinyasr on CPU, Arabic and English, the
language found by itself), called by name as `read` calls the parser, or the service LLM.transcribe names
(humain.py). The microphone is not heard here: its
engines are client.py's. The transcript is written beside the recording:

  <name>.transcript.md   the text, a [mm:ss] mark at each paragraph: what a person reads
  <name>.words.json      every word with its time, and the sha256 of the recording it belongs to

`<name>.words.json` has the shape of a Video footage transcript, so a clip transcribed here is not
heard again when it is cut into a video, and the other way round. A transcript already there for
the same bytes is kept as it is (someone may have corrected it) unless `fresh` asks for a new one.
"""
import asyncio
import hashlib
import json
import os
import time
from pathlib import Path

from ..design.store import write_fig
from ..logs import log
from ..paths import _resolve_path
from . import services, usage
from .elevenlabs import keyterms, sentences
from .tool import AUDIO_TYPES, LANGUAGES

# The function that hears, by its deployment's name; point it at your own, or set it empty for no Transcribe tool.
FUNCTION = os.environ.get("CYCLS_TRANSCRIBE", "cycls-transcribe")
TIMEOUT = 1200                  # seconds, the function's own limit; a small file is given up on sooner
MAX_BYTES = 100 * 1024 * 1024   # sent whole, so held in memory: an agent's container is small
REPLY_CHARS = 20000
SIDECAR = Path(".cache") / "transcribe"
LANGUAGE_NAMES = {"ar": "Arabic", "en": "English", "fr": "French", "ur": "Urdu", "hi": "Hindi", "fa": "Persian",
                  "tr": "Turkish", "es": "Spanish", "de": "German", "zh": "Chinese", "ru": "Russian", "tl": "Tagalog"}
ENGINE = "cycls-transcribe"
PARAGRAPH_GAP_S = 1.5
PARAGRAPH_WORDS = 80


def _setting(setting):
    """LLM.transcribe's; unset, the function CYCLS_TRANSCRIBE names."""
    return setting or {"model": f"cycls/{FUNCTION}"}


def offered(setting=None):
    """Can the tool be used here? (It and the hint on an attached recording are offered on this.)"""
    return services.ready(_setting(setting))


def _err(text):
    return f"Error: {text}"


def clock(seconds):
    s = int(max(0, seconds))
    h, m, s = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def paths_for(full):
    stem = full.name.rsplit(".", 1)[0]
    return full.with_name(stem + ".transcript.md"), full.with_name(stem + ".words.json")


# -- each recording's hash -------------------------------------------------------------------------

def _sidecar(root, name):
    return Path(root) / SIDECAR / name


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def sha_of(root, rel, full):
    """The recording's sha256, remembered by its path, size and time so a long one is read once."""
    st = full.stat()
    index_path = _sidecar(root, "shas.json")
    index = _load(index_path)
    hit = index.get(rel)
    if isinstance(hit, dict) and hit.get("size") == st.st_size and hit.get("mtime") == st.st_mtime_ns and hit.get("sha"):
        return hit["sha"]
    h = hashlib.sha256()
    with open(full, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    index[rel] = {"size": st.st_size, "mtime": st.st_mtime_ns, "sha": h.hexdigest()}
    _save(index_path, index)
    return index[rel]["sha"]


def kept(words_full, sha):
    """The transcript beside a recording, when it is this recording's (its bytes may have changed)."""
    try:
        w = json.loads(words_full.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(w, dict) or not isinstance(w.get("words"), list) or w.get("sha") not in (None, sha):
        return None
    return w


# -- the transcript as a person reads it -----------------------------------------------------------

def paragraphs(t):
    """[(start seconds, text, speaker)]: sentences joined into paragraphs at long pauses, a change of
    speaker, or every ~80 words. `speaker` is None unless the engine told voices apart."""
    out, cur, start, n, last_end, who = [], [], None, 0, None, None
    for s in t.get("sentences") or []:
        if cur and (s["start"] - last_end >= PARAGRAPH_GAP_S or n >= PARAGRAPH_WORDS or s.get("speaker") != who):
            out.append((start, " ".join(cur), who))
            cur, n = [], 0
        if not cur:
            start, who = s["start"], s.get("speaker")
        cur.append(s["text"])
        n += len(s["text"].split())
        last_end = s["end"]
    if cur:
        out.append((start, " ".join(cur), who))
    if not out and t.get("text"):
        out.append((0.0, t["text"], None))
    return out


def _who(t, who):
    """A voice's name: the one the person gave (`speaker_names`), else Speaker N."""
    return (t.get("speaker_names") or {}).get(str(who)) or f"Speaker {who}"


def _line(t, at, text, who):
    """One paragraph as a person reads it: its time, and who speaks when there are several voices."""
    return f"[{clock(at)}] {_who(t, who)}: {text}" if who is not None and (t.get("speakers") or 0) > 1 else f"[{clock(at)}] {text}"


def _named(raw):
    """{"1": "Khalfan", ...} from what the model sent: voice numbers to names, the empty left out."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        num = "".join(ch for ch in str(k) if ch.isdigit())
        name = " ".join(str(v or "").split())[:60]
        if num and name:
            out[str(int(num))] = name
    return out


def _engine(t):
    asr = str((t.get("engine") or {}).get("asr") or "")
    name = asr.split("@")[0].split("/")[-1]
    if asr.startswith("humain/"):
        return "HUMAIN Voice"
    return {"cohere-transcribe-arabic-07-2026": "Cohere Transcribe Arabic",
            "whisper-large-v3-turbo": "Whisper large-v3-turbo",
            "scribe_v2": "ElevenLabs Scribe v2", ENGINE: "Cycls Transcribe"}.get(name, name or "the service")


def _language(code):
    return LANGUAGE_NAMES.get(code or "", code or "unknown language")


def markdown(rel, t):
    lines = [f"# Transcript: {Path(rel).name}", "",
             f"- Recording: {rel} ({clock(t.get('duration') or 0)})",
             f"- Language: {_language(t.get('language'))}"
             + (f" · {t['speakers']} speakers" if (t.get("speakers") or 0) > 1 else ""),
             f"- Written down by {_engine(t)}, {time.strftime('%Y-%m-%d', time.gmtime())}. Names, numbers and "
             "dialect words can be misheard.", ""]
    if not t.get("words") and not t.get("unheard"):
        lines.append(t.get("note") or "Nobody is heard speaking in it.")
    for at, text, who in paragraphs(t):
        lines += [_line(t, at, text, who), ""]
    if t.get("unheard"):
        spans = ", ".join(f"{clock(a)}–{clock(b)}" for a, b in t["unheard"])
        lines += [f"Not written down (speech in another language, or too unclear to make out): {spans}.", ""]
    return "\n".join(lines).rstrip() + "\n"


def reply(rel, t, md_rel, words_rel, *, reused=False):
    if not t.get("words") and not t.get("unheard"):
        return (f"Nobody is heard speaking in {rel} ({clock(t.get('duration') or 0)}): no transcript. "
                + ("(Saved as before.)" if reused else ""))
    head = (f"{'Transcript of' if not reused else 'Transcript of (saved earlier)'} {rel} "
            f"({clock(t.get('duration') or 0)}, {_language(t.get('language'))}, {len(t['words']):,} words"
            + (f", {t['speakers']} speakers" if (t.get("speakers") or 0) > 1 else "") + "; "
            f"written down by {_engine(t)}). Saved as {md_rel} (with times) and {words_rel} (each word timed).")
    body, used = [], 0
    for at, text, who in paragraphs(t):
        line = _line(t, at, text, who)
        if used + len(line) > REPLY_CHARS:
            body.append(f"… the rest is in {md_rel}: read it to go on.")
            break
        body.append(line)
        used += len(line) + 1
    tail = ""
    if t.get("unheard"):
        tail = ("\nNot written down (speech in another language, or too unclear to make out): "
                + ", ".join(f"{clock(a)}–{clock(b)}" for a, b in t["unheard"]) + ".")
    if (t.get("speakers") or 0) > 1 and len(t.get("speaker_names") or {}) < (t.get("speakers") or 0):
        tail += ("\nIf you know who is speaking (the person said, or they name each other), call transcribe again with "
                 "the same path and speakers {\"1\": \"name\", ...}: the transcript is relabelled, not heard again.")
    if t.get("language") == "ar" and (t.get("engine") or {}).get("asr") == ENGINE:
        tail += ("\nEnglish said inside an Arabic sentence is spelled in Arabic letters (كود ريفيو is code review): write "
                 "such words in English when you quote, summarise or translate.")
    if str((t.get("engine") or {}).get("asr")).startswith("humain/"):
        tail += ("\nOnly Arabic and English are written right: if the words make no sense, the recording is probably in "
                 "another language. Say so, and don't work from them.")
    return head + "\n\n" + "\n".join(body) + tail + ("\nNames, numbers and dialect words can be misheard: check "
                                                     "them where they matter.")


async def _write(root, rel, text):
    await write_fig(root, rel, text.encode("utf-8"), by="agent", reason="transcribe")


async def exec_transcribe(inp, workspace, ctx=None):
    root = Path(workspace.root)
    path = inp.get("path")
    if not isinstance(path, str) or not path.strip():
        return _err("transcribe needs path: a recording in the workspace.")
    language = inp.get("language") or "auto"
    if language not in LANGUAGES:
        return _err(f"language: one of {', '.join(LANGUAGES)}.")
    try:
        full = _resolve_path(path.strip(), str(root))
    except ValueError as e:
        return _err(str(e))
    if not full.is_file():
        return _err(f"{path} is not a file in the workspace.")
    rel = full.relative_to(root.resolve()).as_posix()
    if full.suffix.lower().lstrip(".") not in AUDIO_TYPES:
        return _err(f"{rel} is not a recording this tool reads ({', '.join(sorted(AUDIO_TYPES))}).")
    size = full.stat().st_size
    if size > MAX_BYTES:
        return _err(f"{rel} is {size / 1048576:.0f} MB; a recording is at most {MAX_BYTES // 1048576} MB. "
                    "Export it smaller (a compressed m4a or mp3 is plenty for speech).")
    setting = _setting(getattr(ctx, "transcribe", None))
    if not offered(setting):
        return _err("transcription is not set up for this agent (LLM.transcribe and its key).")
    md_full, words_full = paths_for(full)
    md_rel, words_rel = (p.relative_to(root.resolve()).as_posix() for p in (md_full, words_full))
    sha = await asyncio.to_thread(sha_of, str(root), rel, full)
    names = _named(inp.get("speakers"))
    if not inp.get("fresh") and (t := kept(words_full, sha)) is not None:
        if names:          # naming the voices: the saved transcript relabelled, nothing heard again
            t = {**t, "speaker_names": {**(t.get("speaker_names") or {}), **names}}
            await _write(root, words_rel, json.dumps(t, ensure_ascii=False, indent=1))
            await _write(root, md_rel, markdown(rel, t))
        elif not md_full.is_file():
            await _write(root, md_rel, markdown(rel, t))
        return reply(rel, t, md_rel, words_rel, reused=True)
    store = usage.store_of(workspace)
    if store is not None:
        try:
            if reason := await usage.refusal(*store):
                return _err(reason)
        except Exception:  # noqa: BLE001 - an unreadable count never blocks a transcription
            pass
    t0 = time.monotonic()
    try:
        # An answer lost on the way is not waited for 20 minutes: 30 s a MB is ample for the most compressed speech.
        heard = await services.hear(setting, await asyncio.to_thread(full.read_bytes), f"recording{full.suffix.lower()}",
                                    language=language, speakers=True, timeout=min(TIMEOUT, 120 + 30 * size // 1048576),
                                    names=keyterms(inp["names"]) if isinstance(inp.get("names"), list) else [])
    except Exception as e:  # noqa: BLE001 - whatever stopped it, the model hears that it did
        log("warn", chat_id=getattr(ctx, "chat_id", None), message=f"transcribe failed: {type(e).__name__}: {str(e)[:300]}")
        return _err("transcription is unavailable right now. Try once more; if it fails again, say so.")
    if heard.get("error"):
        lang = heard.get("language")
        return _err(f"{rel} sounds like {_language(lang)}, and only Arabic and English can be written down. Tell the person; if "
                    "it is Arabic or English after all, call again with that language." if lang
                    else f"{rel} could not be transcribed: {heard['error']}.")
    asr = ENGINE if setting["model"].startswith("cycls/") else setting["model"]
    voices = len({w.get("speaker") for w in heard["words"]} - {None})
    t = {"version": 1, "kind": "audio", "language": heard["language"], "duration": heard["duration"],
         "text": " ".join(w["text"] for w in heard["words"]), "sentences": sentences(heard["words"]),
         "words": heard["words"], "engine": {"asr": asr}, **({"speakers": voices} if voices else {}),
         **({"unheard": heard["unheard"]} if heard["unheard"] else {})}
    if store is not None:
        await usage.charge(*store, seconds=t["duration"], engine=asr, via="tool",
                           ms=round((time.monotonic() - t0) * 1000), user=getattr(ctx, "user", None),
                           chat_id=getattr(ctx, "chat_id", None))
    said = {**t, "sha": sha, "clip": rel}
    await _write(root, words_rel, json.dumps(said, ensure_ascii=False, indent=1))
    await _write(root, md_rel, markdown(rel, t))
    return reply(rel, t, md_rel, words_rel)
