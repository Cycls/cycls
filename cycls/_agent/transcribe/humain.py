"""HUMAIN Voice, for the microphone (Web.voice) and the Transcribe tool (LLM.transcribe) alike: Arabic and English,
mixed in one sentence too. A clip of up to 3 minutes is answered at once; a longer one, another container (Firefox's
webm) or one whose voices are told apart is a job, read until it is done. Any other language comes back as nonsense."""
import asyncio
import json
import os
import time
import uuid

import httpx

KEY = "HUMAIN_VOICE_API_KEY"
TO_A_JOB = ("ASR_UNSUPPORTED_CODEC", "AUDIO_DURATION_EXCEEDED")   # what the quick route leaves to a job


def key_of(setting):
    return setting.get("api_key") or os.environ.get(KEY)


def _failed(r):
    try:
        d = r.json()
    except ValueError:
        d = {}
    e = RuntimeError(f"HTTP {r.status_code}: {d.get('code') or ''} {d.get('detail') or d.get('message') or r.text[:200]}")
    e.code = d.get("code")
    return e


async def _post(client, path, params, name, audio):
    """Sent again only when nothing was started: the key's rate (5 a second, 60 a minute), or the service asking."""
    for wait in (1, 3, None):
        r = await client.post(path, params=params, files={"file": (name, audio, "application/octet-stream")})
        if r.status_code == 200:
            return r
        if wait is None or r.status_code not in (429, 503):
            raise _failed(r)
        after = r.headers.get("retry-after", "")
        await asyncio.sleep(min(int(after) if after.isdigit() else wait, 10))


async def hear(setting, audio, name, *, language="auto", names=(), speakers=False, timeout=120):
    """`language` and `names` are not used: it hears both languages at once, and takes no hints.
    → {language, duration, words: [{text, start, end, speaker?}], unheard}, as the Transcribe function answers."""
    model = setting["model"].split("/", 1)[1]
    headers = {**({"x-api-key": key} if (key := key_of(setting)) else {}), **(setting.get("headers") or {})}
    async with httpx.AsyncClient(base_url=setting["base_url"].rstrip("/"), headers=headers,
                                 timeout=httpx.Timeout(timeout, connect=15)) as client:
        if not speakers:
            try:
                r = await _post(client, "/realtime/http/stt", {"id": str(uuid.uuid4()), "language": "codeswitch", "asr": model}, name, audio)
                return _heard([w for line in r.iter_lines() if line.strip() for w in _words(line)])
            except RuntimeError as e:
                if getattr(e, "code", None) not in TO_A_JOB:
                    raise
        r = await _post(client, "/v1/transcribe/codeswitch", {"asr": model, "diarization": int(speakers)}, name, audio)
        return await _job(client, r.json()["jobId"], time.monotonic() + timeout)


def _words(line):
    return json.loads(line).get("words") or []


async def _job(client, job, until):
    wait = 1.0
    while time.monotonic() < until:
        r = await client.get(f"/v1/transcribe/{job}")   # without save_result: read once, the service clears it
        if r.status_code == 200:
            d = r.json()["data"]
            if d["status"] == "done":
                return _heard(d.get("final_word_segments") or [], d.get("diarization_segments") or [], d.get("audio_duration"))
            if d["status"] not in ("queued", "processing"):
                raise RuntimeError(f"the job ended as {d['status']}")
        elif r.status_code != 429 and r.status_code < 500:
            raise _failed(r)
        await asyncio.sleep(wait)
        wait = min(wait * 1.3, 5)
    raise RuntimeError("the job took too long")


def _heard(raw, segments=(), duration=None):
    words = [{"text": w["word"], "start": w["start_time"], "end": w["end_time"]} for w in raw if w.get("word")]
    voices = {}
    if segments:
        for w in words:   # the voice whose stretch the word's middle is in, or is nearest to
            mid = (w["start"] + w["end"]) / 2
            s = min(segments, key=lambda s: max(s["start_time"] - mid, mid - s["end_time"], 0))
            w["speaker"] = voices.setdefault(s["speaker"], len(voices) + 1)
    arabic = sum(any("\u0600" <= c <= "\u06ff" for c in w["text"]) for w in words)
    return {"language": ("ar" if arabic * 4 >= len(words) else "en") if words else None, "words": words,
            "duration": duration or (words[-1]["end"] if words else 0),
            "unheard": [] if words else [[s["start_time"], s["end_time"]] for s in segments]}
