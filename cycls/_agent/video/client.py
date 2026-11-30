"""Video for Cycls agents: a thin client to the cycls-video service.

The service (its own repo, cycls-video, on Modal) checks a composition, shows its frames, builds its
live preview and renders it to MP4 on a GPU. This module only talks to it; the files live in the
calling agent's workspace.

Configured by the env an agent sets:
  VIDEO_URL      the service's door, https://<workspace>--cycls-video-web.modal.run
  VIDEO_SECRET   the key every request carries (X-Video-Key)
  VIDEO_ORGS     who may use it: organisation ids (or a person's id for a personal account),
                 comma separated. Empty means nobody, "*" everybody. An agent that admits anyone
                 who signs in must not switch Video on for all of them by setting a URL.

Unset VIDEO_URL and the tool is simply not offered.

Renders outlive a request: Modal cuts a web request at 150 s with a redirect, so a job is
submitted, then collected by long-polling, and the MP4 is streamed to disk. A redirect is never
followed: the only host this client talks to is the one in VIDEO_URL.
"""
import asyncio
import hashlib
import json
import os
import time
import uuid
import weakref
from pathlib import Path

import httpx

PROTO = 5          # 2: sound (audio files with word timings, voice-overs, the sound map); 3: footage; 5: motion;
                   # 4: the editor (at() given to the page, offsets within the scene, tracks)
_TIMEOUT = httpx.Timeout(60.0, connect=15.0)
# A clip goes to the door in pieces of this size (the door takes up to 40 MiB). Small enough that a
# slow link finishes one well inside its timeout and a call that runs out of time has lost little.
_PIECE = 8 * 1024 * 1024
_WAIT = 25                  # seconds the door holds a poll open; it never holds one longer than 30
# A deploy of the service swaps its containers under requests in flight: a dropped connection or a
# front-end 502/503 is tried again, twice. Only for calls that change nothing when made twice
# (reads, and job submissions, which carry an idempotency key).
_RETRY_WAITS = (1, 3)
_GONE = (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)
# One client per event loop, its connections kept between requests: a new TCP + TLS connection for every request
# cost ~0.45 s each (2026-11-29, laptop to the door: ~0.7 s new against ~0.25 s reused), and a footage call makes
# about ten. Kept only briefly, so the door's front end rarely closes one under us; when it has (the server
# disconnected before any answer), the request goes again at once on a new connection.
_POOL = weakref.WeakKeyDictionary()     # event loop -> its client
_KEEPALIVE_S = 20.0
_STALE = (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)


def _client():
    """The running loop's client, made on first use through httpx.AsyncClient (so a test's stand-in for it holds)."""
    loop = asyncio.get_running_loop()
    client = _POOL.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(follow_redirects=False, timeout=_TIMEOUT,
                                   limits=httpx.Limits(max_keepalive_connections=8, keepalive_expiry=_KEEPALIVE_S))
        _POOL[loop] = client
    return client


def reset_pool():
    """Forget every loop's client (tests: a stand-in for httpx.AsyncClient set after one was made)."""
    _POOL.clear()


class Unavailable(RuntimeError):
    """The service is not configured, unreachable, paused, or refused the key."""


class OverAllowance(Unavailable):
    """Today's GPU allowance is used up (the organisation's or the person's). The door says so only
    after lint passed: a preview still works, frames and renders wait until midnight UTC."""


class Refused(RuntimeError):
    """The door refused a job before any GPU work: the composition has errors to fix first."""

    def __init__(self, message, findings, sound=None):
        super().__init__(message)
        self.findings = findings
        self.sound = sound


class TooLong(Refused):
    """A clip too long to use whole (an hour's video): the parts a video needs are cut from it (cut_clip)."""

    def __init__(self, message, duration, longest):
        super().__init__(message, [])
        self.duration, self.longest = duration, longest


def configured():
    return bool(os.environ.get("VIDEO_URL"))


def _allowed():
    return {s.strip() for s in os.environ.get("VIDEO_ORGS", "").replace(";", ",").split(",") if s.strip()}


def _org(workspace):
    subject = str(getattr(workspace, "subject", "") or "")
    return subject.partition(":")[0] or "local"


def offered(workspace):
    """Is Video on for this workspace's organisation? The URL alone does not switch it on."""
    if not configured():
        return False
    allowed = _allowed()
    if "*" in allowed:
        return True
    subject = str(getattr(workspace, "subject", "") or "")
    org, _, user = subject.partition(":")
    return bool(allowed & {org, user, getattr(workspace, "ws", None)} - {"", None})


def _hash(kind, value):
    return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()[:32]


def _headers(workspace=None):
    h = {"X-Video-Proto": str(PROTO)}
    if secret := os.environ.get("VIDEO_SECRET"):
        h["X-Video-Key"] = secret
    if workspace is not None:
        h["X-Video-Tenant"] = _hash("tenant", _org(workspace))
        h["X-Video-User"] = _hash("user", getattr(workspace, "subject", "") or "local")
    return h


def _url(path):
    url = os.environ.get("VIDEO_URL")
    if not url:
        raise Unavailable("video is not configured (VIDEO_URL)")
    return url.rstrip("/") + path


async def _request(method, path, *, workspace=None, retry=False, timeout=_TIMEOUT, headers=None, **kw):
    headers = {**_headers(workspace), **(headers or {})}
    gone = None
    waits = (0, *_RETRY_WAITS) if retry else (0,)
    fresh = False                     # a kept connection found closed has had its one immediate second go
    attempt = 0
    while attempt < len(waits):
        if waits[attempt]:
            await asyncio.sleep(waits[attempt])
        try:
            resp = await _client().request(method, _url(path), headers=headers, timeout=timeout, **kw)
        except _STALE as e:
            if not fresh:             # the server closed a kept connection before any answer: once more, at once
                fresh = True
                continue
            gone = e
            attempt += 1
            continue
        except _GONE as e:
            gone = e
            attempt += 1
            continue
        except httpx.HTTPError as e:
            raise Unavailable(f"the video service is unreachable: {type(e).__name__}") from e
        # The platform's own failures, not the door's (which carry {"error"}): a request that met a
        # container as it stopped came back as a bare 500 after half a minute (2026-10-10); a piece of a clip
        # whose body the edge gave up waiting for, a bare 408 "Missing request, possibly due to expiry or
        # cancellation", and three stock clips failed with it (2026-11-17). A piece carries its offset, so
        # sending it again is safe (the door answers 409 with where it is).
        if resp.status_code in (408, 500, 502, 503, 504) and not _ours(resp):
            gone = RuntimeError(f"video service {resp.status_code} (no answer from the service itself)")
            attempt += 1
            continue
        break
    else:
        raise Unavailable(f"the video service is unreachable after {len(waits)} tries: {gone}") from gone
    # 304 is "unchanged" for a request that sent If-None-Match (the contract), not a redirect: read as one, every
    # contract fetch past the first was "the service could not be reached" (found on a live door, 2026-11-29).
    if 300 <= resp.status_code < 400 and resp.status_code != 304:
        raise Unavailable(f"the video service answered a redirect ({resp.status_code}); it is not followed")
    if resp.status_code == 401:
        raise Unavailable("the video service refused the key (VIDEO_SECRET)")
    if resp.status_code == 503 and _ours(resp):
        raise Unavailable(_body(resp).get("error") or "the video service is paused")
    return resp


def _ours(resp):
    return isinstance(_body(resp), dict) and "error" in _body(resp)


def _body(resp):
    try:
        return resp.json()
    except Exception:  # noqa: BLE001
        return None


def _error(resp):
    data = _body(resp)
    detail = data.get("error") if isinstance(data, dict) else None
    return RuntimeError(detail or f"video service {resp.status_code}: {resp.text[:200]}")


async def get_contract(etag=None):
    """The signed contract with the formats, fonts and limits; None when unchanged (304)."""
    headers = {"If-None-Match": etag} if etag else {}
    resp = await _request("GET", "/v1/contract", retry=True, headers=headers, timeout=httpx.Timeout(30.0, connect=10.0))
    if resp.status_code == 304:
        return None
    if resp.status_code != 200:
        raise _error(resp)
    return {**resp.json(), "etag": resp.headers.get("etag")}


async def fill_template(workspace, template, variables):
    """A template filled with the model's variables → the composition's HTML, or Refused saying what
    to change."""
    resp = await _request("POST", "/v1/templates/fill", workspace=workspace, retry=True,
                          json={"template": template, "vars": variables}, timeout=httpx.Timeout(60.0, connect=15.0))
    if resp.status_code == 422:
        raise Refused((_body(resp) or {}).get("error") or "the variables do not fit the template", [])
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()["html"]


async def warm(workspace=None):
    """Ask for a renderer to start. Never raises: warming is a hint."""
    try:
        resp = await _request("POST", "/v1/warm", workspace=workspace, timeout=httpx.Timeout(20.0, connect=10.0))
        return resp.json() if resp.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return {}


def _parts(meta, files):
    parts = [("meta", (None, json.dumps(meta)))]
    for name, data in (files or {}).items():
        parts.append((name, (name, data, "application/octet-stream")))
    return parts


def _footage_meta(footage):
    """`footage` is {workspace path: {"sha", "words"?}} (media.collect_footage): what the door is told."""
    if not footage:
        return {}
    said = {path: f["words"] for path, f in footage.items() if f.get("words")}
    return {"footage": {path: f["sha"] for path, f in footage.items()}, **({"footage_words": said} if said else {})}


async def compile(workspace, html, images=None, files=None, *, preview=False, audio=None, words=None, footage=None,
                  fonts=None, lotties=None):
    """Prepare and lint on CPU; with `preview`, the page the canvas plays. `fonts`: the brand fonts
    the composition names ({hashed file: {family, weight, style, arabic}}, video/fonts.py)."""
    meta = {"html": html, "images": images or {}, "preview": preview, "audio": audio or {}, "words": words or {},
            **_footage_meta(footage), **({"fonts": fonts} if fonts else {}), **({"lotties": lotties} if lotties else {})}
    resp = await _request("POST", "/v1/compile", workspace=workspace, retry=True, files=_parts(meta, files),
                          timeout=httpx.Timeout(120.0, connect=15.0))
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def submit(workspace, kind, html, images=None, files=None, *, params=None, key=None, audio=None, words=None,
                 footage=None, fonts=None, lotties=None):
    """Start a review, look or render. → {token, eta_s, times, sound}. A repeated `key` returns the same job."""
    meta = {"kind": kind, "html": html, "images": images or {}, "params": params or {}, "audio": audio or {},
            "words": words or {}, **_footage_meta(footage), **({"fonts": fonts} if fonts else {}),
            **({"lotties": lotties} if lotties else {})}
    headers = {"Idempotency-Key": key} if key else {}
    resp = await _request("POST", "/v1/jobs", workspace=workspace, retry=bool(key), files=_parts(meta, files),
                          headers=headers, timeout=httpx.Timeout(120.0, connect=15.0))
    if resp.status_code == 422:
        data = _body(resp) or {}
        raise Refused(data.get("error") or "the composition has errors", data.get("findings") or [], data.get("sound"))
    if resp.status_code == 429 and _ours(resp):
        raise OverAllowance(_body(resp)["error"])
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def piece(workspace, html, piece_name, at, variables):
    """A motion piece (lower-third, logo-reveal, chart, kinetic-title, end-card) put into a composition by the
    service. → {html, id, moved?, colours? (the video's own, taken where no colour was named), look?; the end card's
    start, length, duration (the video's new length) and sting}; ValueError says what is wrong with the variables."""
    resp = await _request("POST", "/v1/piece", workspace=workspace, retry=True,
                          json={"html": html, "piece": piece_name, "at": at, "vars": variables},
                          timeout=httpx.Timeout(60.0, connect=15.0))
    if resp.status_code in (400, 422):
        raise ValueError((_body(resp) or {}).get("error") or "the piece could not be made")
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def voice(workspace, text, *, language=None, voice_id=None, key=None, speed=None, sample=None):
    """Start a voice-over: the script read aloud on the organisation's GPU. → {token, eta_s}. `speed` 0.75 to
    1.25 (slower below 1). `sample` (bytes, type): read in that voice, a brand's own (consent kept by the brand kit),
    speaking as `voice_id` says. Refused (with the reason) when the script is empty or too long, the voice unknown,
    or the sample not audio."""
    import hashlib
    parts = {}
    if sample:
        data, ext = sample
        parts[f"{hashlib.sha256(data).hexdigest()[:32]}.{ext}"] = data
    meta = {"kind": "voice", "voice": {"text": text, "language": language, "voice": voice_id or "default",
                                       **({"speed": speed} if speed and speed != 1 else {}),
                                       **({"sample": next(iter(parts))} if parts else {})}}
    headers = {"Idempotency-Key": key} if key else {}
    resp = await _request("POST", "/v1/jobs", workspace=workspace, retry=bool(key), files=_parts(meta, parts),
                          headers=headers, timeout=httpx.Timeout(60.0, connect=15.0))
    if resp.status_code == 422:
        raise Refused((_body(resp) or {}).get("error") or "the script was refused", [])
    if resp.status_code == 429 and _ours(resp):
        raise OverAllowance(_body(resp)["error"])
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def dub(workspace, slots, *, language, voice_id=None, key=None):
    """Start a dub: each sentence said in `language` in its slot on the video's clock (the service's
    voice.dub), one voice job. → {token, eta_s, slots}. Refused (with the reason) for bad slots."""
    meta = {"kind": "voice", "voice": {"slots": slots, "language": language, "voice": voice_id or "default"}}
    headers = {"Idempotency-Key": key} if key else {}
    resp = await _request("POST", "/v1/jobs", workspace=workspace, retry=bool(key), files=_parts(meta, {}),
                          headers=headers, timeout=httpx.Timeout(60.0, connect=15.0))
    if resp.status_code == 422:
        why = (_body(resp) or {}).get("error") or "the dub was refused"
        if why.startswith("There is no script"):      # a service from before dubbing
            why = "this video service cannot dub yet"
        raise Refused(why, [])
    if resp.status_code == 429 and _ours(resp):
        raise OverAllowance(_body(resp)["error"])
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def clip_state(workspace, sha, *, sheet=False):
    """Does the door hold this clip (named by the sha256 of its bytes)? → {"state": none | partial |
    uploaded | ready, "at": bytes it has, "info": its facts when ready, "sheet": its frames when asked for}."""
    resp = await _request("GET", f"/v1/assets/{sha}", workspace=workspace, retry=True, params={"sheet": 1} if sheet else None)
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


def _read_piece(path, at, size):
    with open(path, "rb") as f:
        f.seek(at)
        return f.read(size)


async def send_clip(workspace, path, sha, *, at=0, budget=240):
    """Send a clip to the door in pieces, in order, from byte `at`; a piece the door says does not
    follow on is resumed from where the door is. Stops when `budget` seconds have passed.
    → (bytes the door has, whether that is all of it)."""
    size = Path(path).stat().st_size
    deadline, gaps = time.monotonic() + budget, 0
    while at < size:
        if time.monotonic() > deadline:
            return at, False
        data = await asyncio.to_thread(_read_piece, path, at, _PIECE)
        last = at + len(data) >= size
        resp = await _request("PUT", f"/v1/assets/{sha}", workspace=workspace, retry=True, content=data,
                              params={"offset": at, "last": int(last)}, headers={"Content-Type": "application/octet-stream"},
                              timeout=httpx.Timeout(300.0, connect=15.0))
        if resp.status_code == 409 and gaps < 5:
            at, gaps = int((_body(resp) or {}).get("at") or 0), gaps + 1
            continue
        if resp.status_code in (413, 422):
            raise Refused((_body(resp) or {}).get("error") or "the clip was refused", [])
        if resp.status_code != 200:
            raise _error(resp)
        body = resp.json()
        if body.get("state") in ("uploaded", "ready"):
            return size, True
        at = int(body.get("at") or at + len(data))
    return at, True


async def ingest(workspace, sha, *, language=None, key=None, transcribe=True):
    """Have a clip the door holds made ready (read on the organisation's GPU). → {token, eta_s}, or
    {ready: True, info} when it already is. `transcribe=False`: what is said in it is not written down
    (a stock clip: its sound is ambience or music)."""
    meta = {"kind": "ingest", "asset": sha, "language": language, **({} if transcribe else {"transcribe": False})}
    headers = {"Idempotency-Key": key} if key else {}
    resp = await _request("POST", "/v1/jobs", workspace=workspace, retry=bool(key), files=_parts(meta, {}),
                          headers=headers, timeout=httpx.Timeout(60.0, connect=15.0))
    if resp.status_code == 422:
        body = _body(resp) or {}
        if body.get("refused") == "footage_long":
            raise TooLong(body.get("error") or "the clip is too long to use whole", float(body.get("duration") or 0),
                          float(body.get("longest") or 600))
        raise Refused(body.get("error") or "the clip was refused", [])
    if resp.status_code == 429 and _ours(resp):
        raise OverAllowance(_body(resp)["error"])
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def cut_clip(workspace, sha, start, end, dest, scratch):
    """A part of a clip the door holds whole (one too long to use: an hour's video), cut there without
    re-encoding and saved to `dest` by way of a temp file in `scratch`. → {"sha", "from" (where it begins in
    the clip: the key frame at or before `start`), "duration" (the whole clip's), "bytes"}. Refused saying why
    that part cannot be cut."""
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    tmp = scratch / f"cut-{uuid.uuid4().hex}.part"
    try:
        size, got = 0, {}
        for again in (False, True):
            try:
                async with _client().stream("POST", _url(f"/v1/assets/{sha}/cut"), headers=_headers(workspace),
                                            json={"start": round(float(start), 3), "end": round(float(end), 3)},
                                            timeout=httpx.Timeout(300.0, connect=15.0)) as resp:
                    if resp.status_code != 200:
                        await resp.aread()
                        if resp.status_code in (409, 413, 422):
                            raise Refused((_body(resp) or {}).get("error") or "that part could not be cut", [])
                        raise _error(resp)
                    got = {"sha": resp.headers.get("x-piece-sha", ""),
                           "from": float(resp.headers.get("x-piece-from") or start),
                           "duration": float(resp.headers.get("x-clip-duration") or 0)}
                    with open(tmp, "wb") as f:
                        async for chunk in resp.aiter_bytes(1 << 20):
                            f.write(chunk)
                            size += len(chunk)
                break
            except _STALE:
                if again or size:      # once, and only before any byte came: a kept connection the door had closed
                    raise
                continue
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, dest)
        return {**got, "bytes": size}
    finally:
        tmp.unlink(missing_ok=True)


async def reference(workspace, sha, brief=""):
    """A ready clip read as a reference ("make one like this", protocol 5): its shots described by the service's
    vision model from stills of it. → the reading {summary, hook, pace, style, palette, brand, closest_look, shots}, or
    Refused saying why it could not be read."""
    resp = await _request("POST", f"/v1/assets/{sha}/reference", workspace=workspace, retry=True,
                          json={"brief": str(brief or "")[:600]}, timeout=httpx.Timeout(150.0, connect=15.0))
    if resp.status_code in (409, 422, 503):
        raise Refused((_body(resp) or {}).get("error") or "the reference could not be read", [])
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()["reference"]


class Gone(RuntimeError):
    """The door no longer holds what a request named (it was restarted): send it again from the workspace."""


async def make_picture(workspace, see, style, size, *, words=True, like=None, like_file=None, product=None, key=None):
    """A film's picture, made by the service's picture model (protocol 5). `like`: the token of this film's first
    picture, which the others are matched to; `like_file` ((name, bytes)) that picture itself, sent when the door no longer
    has it (Gone). `product`: (name, bytes), the person's own photo, sent only with their
    agreement. → {token, eta_s}. Refused says why; OverAllowance when the day's allowance is used."""
    meta = {"see": see, "style": style, "size": list(size), "words": bool(words),
            **({"like_file": like_file[0]} if like_file else {"like": like} if like else {}),
            **({"product": product[0]} if product else {})}
    sent = {p[0]: p[1] for p in (like_file, product) if p}
    headers = {"Idempotency-Key": key} if key else {}
    resp = await _request("POST", "/v1/pictures", workspace=workspace, retry=bool(key),
                          files=_parts(meta, sent), headers=headers,
                          timeout=httpx.Timeout(90.0, connect=15.0))
    if resp.status_code == 410:
        raise Gone((_body(resp) or {}).get("error") or "the film's first picture is no longer there")
    if resp.status_code in (422, 503) and _ours(resp):
        raise Refused((_body(resp) or {}).get("error") or "the picture was refused", [])
    if resp.status_code == 429 and _ours(resp):
        raise OverAllowance(_body(resp)["error"])
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def move_picture(workspace, size, params, *, picture=None, file=None, key=None):
    """A picture made to move on the organisation's GPU: a made picture (its token) or a file (extension, bytes).
    → {token, eta_s}; its result has `sha`, `info` and `shot`; fetch what="plate" and what="front"."""
    name = None
    if file:
        name = hashlib.sha256(file[1]).hexdigest()[:32] + file[0]
    meta = {"kind": "move", "size": list(size), "params": params, **({"picture": picture} if picture and not file else {"file": name})}
    headers = {"Idempotency-Key": key} if key else {}
    resp = await _request("POST", "/v1/jobs", workspace=workspace, retry=bool(key), files=_parts(meta, {name: file[1]} if file else {}),
                          headers=headers, timeout=httpx.Timeout(60.0, connect=15.0))
    if resp.status_code == 410:
        raise Gone((_body(resp) or {}).get("error") or "that picture is no longer there")
    if resp.status_code == 422:
        raise Refused((_body(resp) or {}).get("error") or "the picture was refused", [])
    if resp.status_code == 429 and _ours(resp):
        raise OverAllowance(_body(resp)["error"])
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def build_film(workspace, story, shots, *, plan=False):
    """A storyboard and its shots put together by the service → {html, seconds, beats, placed}; with `plan`, only how
    long each shot is held ({beats, lengths}), before any picture is made."""
    resp = await _request("POST", "/v1/film", workspace=workspace, retry=True,
                          json={"story": story, "shots": shots, **({"plan": True} if plan else {})}, timeout=httpx.Timeout(60.0, connect=15.0))
    if resp.status_code == 422:
        raise Refused((_body(resp) or {}).get("error") or "the storyboard was refused", [])
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def forget_clip(workspace, sha):
    """Have the door drop its copy of a clip. Never raises: the door drops it by itself in time."""
    try:
        await _request("DELETE", f"/v1/assets/{sha}", workspace=workspace, retry=True)
    except Exception:  # noqa: BLE001
        pass


async def poll(workspace, token, wait=_WAIT):
    resp = await _request("GET", f"/v1/jobs/{token}", workspace=workspace, retry=True, params={"wait": wait},
                          timeout=httpx.Timeout(wait + 30.0, connect=15.0))
    if resp.status_code in (404, 410):
        data = _body(resp) or {}
        return {"state": data.get("state") or "gone", "error": data.get("error") or "no such job"}
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def wait(workspace, token, budget):
    """Poll until the job ends or `budget` seconds pass. → the result, or the last pending state."""
    deadline = time.monotonic() + budget
    while True:
        left = deadline - time.monotonic()
        r = await poll(workspace, token, wait=max(1, min(_WAIT, int(left))))
        if r.get("state") != "pending" or time.monotonic() >= deadline - 1:
            return r


async def fetch(workspace, token, dest, scratch, what="video"):
    """Stream a finished render (or, with what="audio", a voice-over) to `dest`, by way of a temp
    file in `scratch` that never outlives the call. → bytes written."""
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    tmp = scratch / f"video-{uuid.uuid4().hex}.part"
    try:
        size = 0
        for again in (False, True):
            try:
                async with _client().stream("GET", _url(f"/v1/jobs/{token}/{what}"), headers=_headers(workspace),
                                            timeout=httpx.Timeout(300.0, connect=15.0)) as resp:
                    if resp.status_code != 200:
                        await resp.aread()
                        raise _error(resp)
                    with open(tmp, "wb") as f:
                        async for chunk in resp.aiter_bytes(1 << 20):
                            f.write(chunk)
                            size += len(chunk)
                break
            except _STALE:
                if again or size:      # once, and only before any byte came: a kept connection the door had closed
                    raise
                continue
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, dest)
        return size
    finally:
        tmp.unlink(missing_ok=True)
