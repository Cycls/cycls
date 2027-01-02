"""A thin client to the cycls-transcribe service (its own repo, on Modal): speech to text, strong on
Gulf Arabic (Cohere Transcribe Arabic for Arabic and English, Whisper for every other language, our
own aligner for word times).

Configured by the env an agent sets:
  TRANSCRIBE_URL      the service's door, https://<workspace>--cycls-transcribe-web.modal.run
  TRANSCRIBE_SECRET   the key every request carries (X-Transcribe-Key)
  ELEVENLABS_API_KEY  ElevenLabs Scribe, the other engine (elevenlabs.py)
  TRANSCRIBE_ENGINE   which hears first, `elevenlabs` or `cycls`; the other, when set up, is the fallback.
                      Unset: the service when TRANSCRIBE_URL is set, else ElevenLabs.

These hear the chat microphone alone; the Transcribe tool is heard by a deployed function (run.py). With
neither engine, the microphone uses OpenAI (when OPENAI_API_KEY is set). Who may use the service is the service's to say: it keeps a daily
allowance per organisation and per person, and answers 429 past it.

`short()` sends a recording of up to 25 MB / 10 minutes in one request and gets its transcript back.
A redirect is never followed: the only host this client talks to is TRANSCRIBE_URL.
"""
import asyncio
import hashlib
import os

import httpx

PROTO = 1
_TIMEOUT = httpx.Timeout(60.0, connect=15.0)
SHORT_BYTES = 25 * 1024 * 1024
SHORT_SECONDS = 600
# A deploy swaps the service's containers under requests in flight: a dropped connection or a bare
# 502/503 is tried again, twice — only for calls that change nothing when made twice.
_RETRY_WAITS = (1, 3)
_GONE = (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)


class Unavailable(RuntimeError):
    """The service is not configured, unreachable, paused, or refused the key."""


class Busy(Unavailable):
    """The listeners did not start in time for a short recording (the microphone falls back)."""


class OverAllowance(Unavailable):
    """Today's allowance (hours of audio) is used up, the organisation's or the person's."""


class Refused(RuntimeError):
    """The service refused the recording itself: not audio, too large or too long."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


ENGINES = ("elevenlabs", "cycls")


def service_configured():
    """The cycls-transcribe service (our GPUs) is set: TRANSCRIBE_URL."""
    return bool(os.environ.get("TRANSCRIBE_URL"))


def _available(name):
    if name == "cycls":
        return service_configured()
    if name == "elevenlabs":
        return bool(os.environ.get("ELEVENLABS_API_KEY"))
    return False


def engine():
    """Which engine hears first: TRANSCRIBE_ENGINE when it names one that is set up, else the service when
    TRANSCRIBE_URL is set, else ElevenLabs when its key is. None = no transcription engine."""
    wanted = (os.environ.get("TRANSCRIBE_ENGINE") or "").strip().lower()
    if wanted in ENGINES and _available(wanted):
        return wanted
    return next((e for e in ("cycls", "elevenlabs") if _available(e)), None)


def fallback():
    """The other engine, when it is set up too: tried when the first is down or slow."""
    first = engine()
    return next((e for e in ENGINES if e != first and _available(e)), None)


def configured():
    """Is there any transcription engine? (The mic is offered on this.)"""
    return engine() is not None


def _hash(kind, value):
    return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()[:32]


def subject_of(user):
    """The subject a workspace would have for this person (cycls/_app/db.py): "org:user", "user", or "local"."""
    if user is None:
        return "local"
    return f"{user.org_id}:{user.id}" if getattr(user, "org_id", None) else str(user.id)


def _headers(subject=None):
    h = {"X-Transcribe-Proto": str(PROTO)}
    if secret := os.environ.get("TRANSCRIBE_SECRET"):
        h["X-Transcribe-Key"] = secret
    if subject is not None:
        subject = str(subject or "local")
        h["X-Transcribe-Tenant"] = _hash("tenant", subject.partition(":")[0] or "local")
        h["X-Transcribe-User"] = _hash("user", subject)
    return h


def _subject(workspace):
    return str(getattr(workspace, "subject", "") or "local") if workspace is not None else None


def _url(path):
    url = os.environ.get("TRANSCRIBE_URL")
    if not url:
        raise Unavailable("transcription is not configured (TRANSCRIBE_URL)")
    return url.rstrip("/") + path


def _body(resp):
    try:
        return resp.json()
    except Exception:  # noqa: BLE001
        return None


def _ours(resp):
    return isinstance(_body(resp), dict) and "error" in _body(resp)


def _error(resp):
    data = _body(resp)
    detail = data.get("error") if isinstance(data, dict) else None
    return RuntimeError(detail or f"transcription service {resp.status_code}: {resp.text[:200]}")


async def _request(method, path, *, workspace=None, subject=None, retry=False, timeout=_TIMEOUT, headers=None, **kw):
    headers = {**_headers(subject if subject is not None else _subject(workspace)), **(headers or {})}
    gone = None
    waits = (0, *_RETRY_WAITS) if retry else (0,)
    for wait in waits:
        if wait:
            await asyncio.sleep(wait)
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                resp = await client.request(method, _url(path), headers=headers, **kw)
        except _GONE as e:
            gone = e
            continue
        except httpx.HTTPError as e:
            raise Unavailable(f"the transcription service is unreachable: {type(e).__name__}") from e
        # The platform's own failures, not the door's (which carry {"error"}).
        if resp.status_code in (500, 502, 503, 504) and not _ours(resp):
            gone = RuntimeError(f"transcription service {resp.status_code} (no answer from the service itself)")
            continue
        break
    else:
        raise Unavailable(f"the transcription service is unreachable after {len(waits)} tries: {gone}") from gone
    if 300 <= resp.status_code < 400:
        raise Unavailable(f"the transcription service answered a redirect ({resp.status_code}); it is not followed")
    if resp.status_code == 401:
        raise Unavailable("the transcription service refused the key (TRANSCRIBE_SECRET)")
    if resp.status_code == 503 and _ours(resp):
        raise Unavailable(_body(resp).get("error") or "the transcription service is paused")
    if resp.status_code == 429 and _ours(resp):
        raise OverAllowance(_body(resp)["error"])
    return resp


async def warm(workspace=None, *, subject=None):
    """Ask for a listener to start (the microphone does as recording begins). Never raises."""
    try:
        resp = await _request("POST", "/v1/warm", workspace=workspace, subject=subject,
                              timeout=httpx.Timeout(20.0, connect=10.0))
        return resp.json() if resp.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return {}


async def short(data, *, filename="voice.m4a", language="auto", workspace=None, subject=None, timeout=130.0):
    """A recording of up to SHORT_BYTES / SHORT_SECONDS in one request → its transcript.
    Raises Busy when the listeners were too slow to start, Refused when it is not a short
    recording this service reads."""
    files = {"file": (filename or "voice.m4a", data, "application/octet-stream")}
    resp = await _request("POST", "/v1/transcribe", workspace=workspace, subject=subject, files=files,
                          data={"language": language or "auto"}, timeout=httpx.Timeout(timeout, connect=15.0))
    if resp.status_code == 504 and _ours(resp):
        raise Busy(_body(resp)["error"])
    if resp.status_code in (413, 422):
        data = _body(resp) or {}
        raise Refused(data.get("error") or "the recording was refused", data.get("refused"))
    if resp.status_code != 200:
        raise _error(resp)
    return resp.json()


async def hear_short(data, *, filename="voice.m4a", language="auto", subject=None, timeout=130.0):
    """A short recording (the microphone) through the first engine, then the other when the first is down or
    too slow. → the transcript with `engine_used`. Refused (not audio) and OverAllowance are not retried
    elsewhere: the recording, or today's allowance, is the problem, not the engine."""
    from . import elevenlabs

    tried, last = [], None
    for name in (engine(), fallback()):
        if name is None:
            continue
        try:
            if name == "elevenlabs":
                heard = await elevenlabs.transcribe(data=data, filename=filename, language=language)
            else:
                heard = await short(data, filename=filename, language=language, subject=subject, timeout=timeout)
            return {**heard, "engine_used": name, **({"fell_back_from": tried[0]} if tried else {})}
        except (Refused, OverAllowance):
            raise
        except (Unavailable, RuntimeError) as e:
            tried.append(name)
            last = e
    raise last or Unavailable("transcription is not configured")
