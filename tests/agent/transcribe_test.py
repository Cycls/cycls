"""The Transcribe tool over its deployed function (the executor: files written beside the recording, a saved
transcript kept, another language named), the hint on an attached recording, and the microphone on its own
engines with the /transcribe route and its OpenAI fallback. Pure logic: nothing is contacted (the function
and httpx are stand-ins)."""
import asyncio
import hashlib
import importlib.resources
import json
import types

import httpx
import pytest

from cycls._agent import transcribe
from cycls._agent.harness.main import _ingest
from cycls._agent.tools import _TOOLS, build_tools
from cycls._agent.transcribe import client
from cycls._agent.transcribe import run as trun

THEME_PATH = str(importlib.resources.files("cycls").joinpath("_agent/web/themes/dev"))


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("TRANSCRIBE_URL", "TRANSCRIBE_SECRET", "OPENAI_API_KEY", "ELEVENLABS_API_KEY", "TRANSCRIBE_ENGINE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CYCLS_API_KEY", "ck_test")


def _on(monkeypatch):
    monkeypatch.setenv("TRANSCRIBE_URL", "https://transcribe.test/")
    monkeypatch.setenv("TRANSCRIBE_SECRET", "k" * 40)


def _ws(tmp_path, subject="org1:user1"):
    return types.SimpleNamespace(root=tmp_path, subject=subject, ws=None)


def _said(text="مرحبا بكم. اليوم نتكلم عن الميزانية.", lang="ar", start=0.5, unheard=()):
    """What the deployed function answers."""
    words, t = [], start
    for w in text.split():
        words.append({"text": w, "start": round(t, 2), "end": round(t + 0.4, 2)})
        t += 0.5
    return {"language": lang, "duration": round(t + 1, 2), "words": words, "unheard": [list(u) for u in unheard]}


# ---- offered -----------------------------------------------------------------------------------

def test_offered_when_a_function_is_named_and_there_is_a_key_to_call_it(monkeypatch):
    monkeypatch.setattr(trun, "FUNCTION", "")
    assert [t["name"] for t in build_tools(["Transcribe"], None)] == []
    monkeypatch.setattr(trun, "FUNCTION", "cycls-transcribe")
    monkeypatch.setattr("cycls.api_key", None)
    monkeypatch.delenv("CYCLS_API_KEY")
    assert [t["name"] for t in build_tools(["Transcribe"], None)] == []
    monkeypatch.setenv("CYCLS_API_KEY", "ck_test")
    tools = build_tools(["Transcribe", "Bash"], None)
    assert [t["name"] for t in tools] == ["transcribe", "bash"]
    schema = tools[0]["input_schema"]
    assert schema["required"] == ["path"] and set(schema["properties"]["language"]["enum"]) == {"auto", "ar", "en"}
    assert _TOOLS["transcribe"].step({"path": "notes/call.m4a"}) == {"tool_name": "Transcribing", "step": "notes/call.m4a"}


# ---- the client over a mocked door -------------------------------------------------------------

_REAL_CLIENT = httpx.AsyncClient


def _transport(monkeypatch, handler):
    seen = []

    def wrapped(request):
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(client.httpx, "AsyncClient",
                        lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(wrapped), **kw))
    monkeypatch.setattr(client, "_RETRY_WAITS", (0, 0))
    return seen


def test_headers_carry_the_key_and_hashes_never_the_names(monkeypatch):
    _on(monkeypatch)
    seen = _transport(monkeypatch, lambda r: httpx.Response(200, json={"text": ""}))
    asyncio.run(transcribe.short(b"x", subject="org1:user1"))
    h = seen[0].headers
    assert h["x-transcribe-key"] == "k" * 40 and h["x-transcribe-proto"] == str(client.PROTO)
    assert h["x-transcribe-tenant"] == hashlib.sha256(b"tenant:org1").hexdigest()[:32]
    assert h["x-transcribe-user"] == hashlib.sha256(b"user:org1:user1").hexdigest()[:32]
    assert "org1" not in json.dumps(dict(h)) and str(seen[0].url) == "https://transcribe.test/v1/transcribe"


def test_the_mics_person_is_named_as_a_workspace_would_be():
    assert client.subject_of(None) == "local"
    assert client.subject_of(types.SimpleNamespace(id="u1", org_id="o1")) == "o1:u1"
    assert client.subject_of(types.SimpleNamespace(id="u1", org_id=None)) == "u1"


def test_refusals_are_told_apart(monkeypatch):
    _on(monkeypatch)
    answers = {"status": 401, "body": {"error": "unauthorised"}}
    _transport(monkeypatch, lambda r: httpx.Response(answers["status"], json=answers["body"]))
    with pytest.raises(transcribe.Unavailable, match="refused the key"):
        asyncio.run(transcribe.short(b"x", subject="o:u"))
    answers.update(status=429, body={"error": "You have transcribed today's allowance"})
    with pytest.raises(transcribe.OverAllowance, match="allowance"):
        asyncio.run(transcribe.short(b"x", subject="o:u"))
    answers.update(status=504, body={"error": "too slow", "busy": True})
    with pytest.raises(transcribe.Busy):
        asyncio.run(transcribe.short(b"x", subject="o:u"))
    answers.update(status=422, body={"error": "not audio", "refused": "unreadable"})
    with pytest.raises(transcribe.Refused) as e:
        asyncio.run(transcribe.short(b"x", subject="o:u"))
    assert e.value.code == "unreadable"
    answers.update(status=503, body={"error": "paused for maintenance", "paused": True})
    with pytest.raises(transcribe.Unavailable, match="maintenance"):
        asyncio.run(transcribe.short(b"x", subject="o:u"))
    answers.update(status=302, body={})
    with pytest.raises(transcribe.Unavailable, match="redirect"):
        asyncio.run(transcribe.short(b"x", subject="o:u"))


def test_a_short_recording_is_never_sent_twice(monkeypatch):
    _on(monkeypatch)
    seen = _transport(monkeypatch, lambda r: httpx.Response(502, text="bad gateway"))
    with pytest.raises(transcribe.Unavailable):
        asyncio.run(transcribe.short(b"x", subject="o:u"))        # heard twice costs twice
    assert len(seen) == 1


# ---- the executor ------------------------------------------------------------------------------

@pytest.fixture
def heard(monkeypatch):
    """The deployed function's stand-in: what it was called with, and what it answers (`heard.answer`)."""
    import cycls
    f = types.SimpleNamespace(calls=[], answer=_said())

    def remote(name, timeout):
        def call(audio, **kw):
            f.calls.append({"name": name, "timeout": timeout, "audio": audio, **kw})
            if isinstance(f.answer, Exception):
                raise f.answer
            return f.answer
        return call

    monkeypatch.setattr(cycls, "remote", remote)
    return f


def _run(inp, ws, chat="c1"):
    return asyncio.run(trun.exec_transcribe(inp, ws, types.SimpleNamespace(chat_id=chat)))


def test_a_recording_is_transcribed_and_kept_beside_it(heard, tmp_path):
    (tmp_path / "calls").mkdir()
    (tmp_path / "calls" / "client.m4a").write_bytes(b"audio" * 100)
    out = _run({"path": "calls/client.m4a"}, _ws(tmp_path))
    assert out.startswith("Transcript of calls/client.m4a (00:") and "Arabic" in out and "Cycls Transcribe" in out
    assert "[00:00] مرحبا بكم. اليوم نتكلم عن الميزانية." in out and "calls/client.transcript.md" in out
    assert "in Arabic letters" in out                                         # كود ريفيو is code review
    assert heard.calls == [{"name": "cycls-transcribe", "timeout": httpx.Timeout(120, connect=15, write=15), "audio": b"audio" * 100, "language": "auto", "names": []}]
    md = (tmp_path / "calls" / "client.transcript.md").read_text(encoding="utf-8")
    assert md.startswith("# Transcript: client.m4a") and "[00:00] مرحبا بكم." in md
    words = json.loads((tmp_path / "calls" / "client.words.json").read_text(encoding="utf-8"))
    assert words["sha"] == hashlib.sha256(b"audio" * 100).hexdigest() and words["clip"] == "calls/client.m4a"
    assert words["words"][0]["text"] == "مرحبا" and [s["text"] for s in words["sentences"]] == ["مرحبا بكم.", "اليوم نتكلم عن الميزانية."]
    # Asked again: the saved transcript, nothing heard.
    assert "saved earlier" in _run({"path": "calls/client.m4a"}, _ws(tmp_path)) and len(heard.calls) == 1
    # A word corrected by hand in the words file is kept; `fresh` hears it again.
    words["words"][0]["text"] = "أهلاً"
    (tmp_path / "calls" / "client.words.json").write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "calls" / "client.transcript.md").unlink()
    _run({"path": "calls/client.m4a"}, _ws(tmp_path))
    assert "أهلاً" in (tmp_path / "calls" / "client.words.json").read_text(encoding="utf-8")
    assert (tmp_path / "calls" / "client.transcript.md").is_file() and len(heard.calls) == 1
    _run({"path": "calls/client.m4a", "fresh": True, "language": "ar"}, _ws(tmp_path))
    assert len(heard.calls) == 2 and heard.calls[1]["language"] == "ar"


def test_new_bytes_under_the_same_name_are_heard_again(heard, tmp_path):
    rec = tmp_path / "memo.mp3"
    rec.write_bytes(b"one")
    _run({"path": "memo.mp3"}, _ws(tmp_path))
    rec.write_bytes(b"two two")
    _run({"path": "memo.mp3"}, _ws(tmp_path))
    assert [c["audio"] for c in heard.calls] == [b"one", b"two two"]


def test_another_language_is_named_and_nothing_is_written(heard, tmp_path):
    heard.answer = {"error": "it is in a language this does not write", "language": "ur", "duration": 9.0}
    (tmp_path / "a.mp3").write_bytes(b"x")
    out = _run({"path": "a.mp3"}, _ws(tmp_path))
    assert out.startswith("Error: a.mp3 sounds like Urdu") and "call again with that language" in out
    assert [f.name for f in tmp_path.glob("a.*")] == ["a.mp3"]
    heard.answer = {"error": "it has no sound"}
    assert _run({"path": "a.mp3"}, _ws(tmp_path)) == "Error: a.mp3 could not be transcribed: it has no sound."


def test_silence_says_nobody_speaks(heard, tmp_path):
    heard.answer = {"language": None, "duration": 12.0, "words": [], "unheard": []}
    (tmp_path / "room.wav").write_bytes(b"x")
    assert _run({"path": "room.wav"}, _ws(tmp_path)).startswith("Nobody is heard speaking in room.wav (00:12)")
    assert "Nobody is heard" in (tmp_path / "room.transcript.md").read_text(encoding="utf-8")


def test_speech_that_was_not_written_is_said_so(heard, tmp_path):
    heard.answer = {**_said("Hello there.", "en"), "unheard": [[600.0, 640.0]]}
    (tmp_path / "a.mp3").write_bytes(b"x")
    out = _run({"path": "a.mp3"}, _ws(tmp_path))
    assert "Not written down" in out and "10:00–10:40" in out and "in Arabic letters" not in out
    heard.answer = {**heard.answer, "words": []}                              # somebody spoke: not "nobody is heard"
    (tmp_path / "b.mp3").write_bytes(b"y")
    assert "Nobody" not in _run({"path": "b.mp3"}, _ws(tmp_path))
    assert "Nobody" not in (tmp_path / "b.transcript.md").read_text(encoding="utf-8")


def test_a_long_transcript_is_given_in_part_with_where_the_rest_is(heard, tmp_path):
    heard.answer = {**_said(" ".join(f"word{i}" + "." * (i % 10 == 9) for i in range(8000)), "en")}
    (tmp_path / "lecture.mp3").write_bytes(b"x")
    out = _run({"path": "lecture.mp3"}, _ws(tmp_path))
    assert len(out) < trun.REPLY_CHARS + 2000 and "the rest is in lecture.transcript.md" in out and "1:06:41" in out
    md = (tmp_path / "lecture.transcript.md").read_text(encoding="utf-8")
    assert "word7999." in md and md.count("\n[") > 10


def test_what_the_tool_refuses(monkeypatch, heard, tmp_path):
    (tmp_path / "notes.txt").write_text("hi")
    (tmp_path / "a.m4a").write_bytes(b"x")
    assert _run({}, _ws(tmp_path)).startswith("Error: transcribe needs path")
    assert "not a recording" in _run({"path": "notes.txt"}, _ws(tmp_path))
    assert "not a file" in _run({"path": "gone.mp3"}, _ws(tmp_path))
    assert "escapes" in _run({"path": "../../etc/passwd.mp3"}, _ws(tmp_path))
    assert "language" in _run({"path": "a.m4a", "language": "fr"}, _ws(tmp_path))
    with monkeypatch.context() as m:
        m.setattr(trun, "MAX_BYTES", 0)
        assert "at most" in _run({"path": "a.m4a"}, _ws(tmp_path))
    monkeypatch.setattr(trun, "FUNCTION", "")
    assert "not set up" in _run({"path": "a.m4a"}, _ws(tmp_path))
    assert heard.calls == []


def test_a_function_that_is_down_is_an_error_without_its_words(heard, tmp_path):
    heard.answer = RuntimeError("cycls-transcribe: 503 Traceback secret")
    (tmp_path / "a.m4a").write_bytes(b"x")
    out = _run({"path": "a.m4a"}, _ws(tmp_path))
    assert out.startswith("Error: transcription is unavailable") and "Traceback" not in out


def test_the_language_is_found_from_every_share_not_the_likeliest():
    from cycls._function.remote import _load_module
    pick = _load_module("examples/functions/transcribe.py").pick
    assert pick({"ar": 0.9, "en": 0.02}) == "ar" and pick({"ar": 0.001, "en": 0.93}) == "en"
    assert pick({"ur": 0.5, "en": 0.2, "ar": 0.06}) == "ar"                  # Arabic with English words in it
    assert pick({"en": 0.35, "ar": 0.1, "am": 0.4}) == "ar" and pick({"en": 0.9, "ar": 0.05}) == "en"
    assert pick({"tl": 0.97, "ar": 0.001, "en": 0.0}) == "tl" and pick({"other": 0.8, "ur": 0.1, "hi": 0.05}) == "ur"


# ---- an attached recording ---------------------------------------------------------------------

def test_an_attached_recording_points_at_the_tool(tmp_path):
    (tmp_path / "voice.m4a").write_bytes(b"x")
    (tmp_path / "clip.webm").write_bytes(b"x")
    msg = [{"type": "file", "file": "voice.m4a"}, {"type": "text", "text": "summarise this"}]
    out = asyncio.run(_ingest(msg, str(tmp_path), transcribe=True))
    assert "call the Transcribe tool with this path" in out[0]["text"] and out[1]["text"] == "summarise this"
    # A clip goes to Video when it is on (and the note names Transcribe for its words alone).
    out = asyncio.run(_ingest([{"type": "file", "file": "clip.webm"}], str(tmp_path), video=True, transcribe=True))
    assert "`footage`" in out[0]["text"] and "Transcribe tool writes it down" in out[0]["text"]
    # With Video off, a clip is a recording too.
    out = asyncio.run(_ingest([{"type": "file", "file": "clip.webm"}], str(tmp_path), transcribe=True))
    assert "call the Transcribe tool" in out[0]["text"]
    # Without the tool, nothing changes.
    out = asyncio.run(_ingest([{"type": "file", "file": "voice.m4a"}], str(tmp_path)))
    assert "Transcribe" not in json.dumps(out)


# ---- the microphone ----------------------------------------------------------------------------

def _app():
    from fastapi.testclient import TestClient

    from cycls._agent.web import Config, web
    return TestClient(web(lambda context: iter(()), Config(public_path=THEME_PATH, auth=False)))


def test_the_mic_goes_to_the_service_when_it_is_configured(monkeypatch):
    _on(monkeypatch)
    calls = []

    async def short(data, **kw):
        calls.append(kw)
        return {"text": "مرحبا", "language": "ar", "words": []}

    monkeypatch.setattr(client, "short", short)
    c = _app()
    r = c.post("/transcribe", files={"file": ("voice.webm", b"x" * 2000, "audio/webm")})
    assert r.json() == {"text": "مرحبا", "language": "ar", "engine": "cycls"}
    assert calls[0]["filename"] == "voice.webm" and calls[0]["language"] == "auto" and calls[0]["subject"] == "local"
    assert calls[0]["timeout"] == 130.0                      # no OpenAI behind it: wait for a cold listener
    cfg = c.get("/config").json()
    assert cfg["voice"] is True and cfg["voice_warm"] is True


def test_the_mic_falls_back_to_openai_when_the_service_is_slow(monkeypatch):
    _on(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    seen = {}

    async def short(data, **kw):
        seen["timeout"] = kw["timeout"]
        raise transcribe.Busy("The listeners took too long to start")

    async def post(self, url, **kw):
        seen["openai"] = url
        return httpx.Response(200, json={"text": "hello"})

    monkeypatch.setattr(client, "short", short)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    r = _app().post("/transcribe", files={"file": ("voice.m4a", b"x" * 2000, "audio/mp4")})
    assert r.json() == {"text": "hello"} and "openai.com" in seen["openai"] and seen["timeout"] == 45.0


def test_the_mic_says_why_when_it_cannot(monkeypatch):
    _on(monkeypatch)

    async def busy(data, **kw):
        raise transcribe.Busy("The listeners took too long to start")

    async def over(data, **kw):
        raise transcribe.OverAllowance("You have transcribed today's allowance")

    c = _app()
    monkeypatch.setattr(client, "short", busy)
    r = c.post("/transcribe", files={"file": ("voice.m4a", b"x" * 2000)})
    assert r.status_code == 503 and "too long to start" in r.text
    monkeypatch.setattr(client, "short", over)
    r = c.post("/transcribe", files={"file": ("voice.m4a", b"x" * 2000)})
    assert r.status_code == 429 and "allowance" in r.text
    r = c.post("/transcribe", files={"file": ("voice.m4a", b"x" * (client.SHORT_BYTES + 1))})
    assert r.status_code == 413


def test_the_mic_warms_a_listener_only_when_there_is_a_service(monkeypatch):
    warmed = []

    async def warm(workspace=None, *, subject=None):
        warmed.append(subject)
        return {"started": True}

    monkeypatch.setattr(transcribe, "warm", warm)
    c = _app()
    assert c.post("/transcribe/warm").json() == {"ok": True} and warmed == []
    assert "voice_warm" not in c.get("/config").json()
    _on(monkeypatch)
    assert c.post("/transcribe/warm").json() == {"ok": True}
    assert warmed == ["local"]


# ---- the mic's two engines: ElevenLabs and the service ---------------------------------------------------

from cycls._agent.transcribe import elevenlabs  # noqa: E402


def _el_on(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test")


def test_which_engine_hears_first(monkeypatch):
    assert transcribe.engine() is None and not transcribe.configured()
    _el_on(monkeypatch)
    assert transcribe.engine() == "elevenlabs" and transcribe.fallback() is None and transcribe.configured()
    _on(monkeypatch)
    assert transcribe.engine() == "cycls" and transcribe.fallback() == "elevenlabs"      # the service by default
    monkeypatch.setenv("TRANSCRIBE_ENGINE", "elevenlabs")
    assert transcribe.engine() == "elevenlabs" and transcribe.fallback() == "cycls"
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    assert transcribe.engine() == "cycls" and transcribe.fallback() is None                # asked for one not set up


_SCRIBE = {"language_code": "ara", "language_probability": 0.99, "audio_duration_secs": 12.5,
           "text": "مرحبا بكم. أهلاً وسهلاً",
           "words": [{"text": "مرحبا", "type": "word", "start": 0.5, "end": 0.9, "logprob": -0.05, "speaker_id": "speaker_0"},
                     {"text": " ", "type": "spacing", "start": 0.9, "end": 1.0, "speaker_id": "speaker_0"},
                     {"text": "بكم.", "type": "word", "start": 1.0, "end": 1.4, "logprob": -0.1, "speaker_id": "speaker_0"},
                     {"text": "(laughs)", "type": "audio_event", "start": 1.5, "end": 2.0},
                     {"text": "أهلاً", "type": "word", "start": 3.0, "end": 3.4, "logprob": -0.2, "speaker_id": "speaker_1"},
                     {"text": "وسهلاً", "type": "word", "start": 3.5, "end": 3.9, "logprob": -0.3, "speaker_id": "speaker_1"}]}


def test_a_scribe_reply_becomes_our_transcript():
    t = elevenlabs.to_transcript(_SCRIBE)
    assert t["language"] == "ar" and t["duration"] == 12.5 and t["speakers"] == 2 and t["kind"] == "audio"
    assert [w["text"] for w in t["words"]] == ["مرحبا", "بكم.", "أهلاً", "وسهلاً"]          # no spacing, no audio events
    assert t["words"][0]["speaker"] == 1 and t["words"][2]["speaker"] == 2 and 0.9 < t["words"][0]["score"] <= 1
    assert [(s["text"], s["speaker"]) for s in t["sentences"]] == [("مرحبا بكم.", 1), ("أهلاً وسهلاً", 2)]
    assert t["engine"]["asr"] == "elevenlabs/scribe_v2"
    assert elevenlabs.to_transcript({"words": [], "audio_duration_secs": 4})["note"]


def test_scribe_is_asked_as_the_tool_needs_and_its_refusals_are_told_apart(monkeypatch, tmp_path):
    _el_on(monkeypatch)
    seen = []
    answers = {"status": 200, "body": _SCRIBE}

    def handler(r):
        seen.append(r)
        return httpx.Response(answers["status"], json=answers["body"])

    monkeypatch.setattr(elevenlabs.httpx, "AsyncClient",
                        lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    rec = tmp_path / "a.m4a"
    rec.write_bytes(b"audio")
    t = asyncio.run(elevenlabs.transcribe(path=rec, filename="a.m4a", language="ar"))
    body = seen[0].content.decode("utf-8", "replace")
    assert seen[0].headers["xi-api-key"] == "sk_test" and str(seen[0].url) == elevenlabs.URL
    assert 'name="model_id"' in body and "scribe_v2" in body and 'name="diarize"' in body and 'name="language_code"' in body
    assert t["speakers"] == 2
    asyncio.run(elevenlabs.transcribe(data=b"x", filename="v.webm", language="auto"))
    assert 'name="language_code"' not in seen[1].content.decode("utf-8", "replace")             # left to Scribe
    for status, payload, exc in ((401, {"detail": {"status": "invalid_api_key", "message": "bad key"}}, transcribe.Unavailable),
                                 (402, {"detail": {"status": "quota_exceeded", "message": "quota"}}, transcribe.OverAllowance),
                                 (422, {"detail": {"message": "not audio"}}, transcribe.Refused),
                                 (503, {"detail": "busy"}, transcribe.Unavailable)):
        answers.update(status=status, body=payload)
        with pytest.raises(exc):
            asyncio.run(elevenlabs.transcribe(data=b"x", filename="v.webm"))
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    with pytest.raises(transcribe.Unavailable):
        asyncio.run(elevenlabs.transcribe(data=b"x"))


def test_the_mic_on_scribe_and_its_fallback(monkeypatch):
    _el_on(monkeypatch)

    async def scribe(**kw):
        return elevenlabs.to_transcript(_SCRIBE)

    monkeypatch.setattr(elevenlabs, "transcribe", scribe)
    c = _app()
    r = c.post("/transcribe", files={"file": ("voice.webm", b"x" * 2000, "audio/webm")})
    assert r.json() == {"text": "مرحبا بكم. أهلاً وسهلاً", "language": "ar", "engine": "elevenlabs"}
    cfg = c.get("/config").json()
    assert cfg["voice"] is True and "voice_warm" not in cfg                            # nothing of ours to warm
    _on(monkeypatch)
    monkeypatch.setenv("TRANSCRIBE_ENGINE", "elevenlabs")

    async def down(**kw):
        raise transcribe.Unavailable("ElevenLabs is unreachable")

    async def short(data, **kw):
        return {"text": "من الخدمة", "language": "ar", "words": []}

    monkeypatch.setattr(elevenlabs, "transcribe", down)
    monkeypatch.setattr(client, "short", short)
    r = _app().post("/transcribe", files={"file": ("voice.m4a", b"x" * 2000)})
    assert r.json() == {"text": "من الخدمة", "language": "ar", "engine": "cycls"}


def test_without_an_engine_the_mic_is_web_voices_model(monkeypatch):
    """No engine set up: the mic is Web.voice's service, unset its default (main's e87f8fde). Note: this
    branch had pinned gpt-4o-mini-transcribe — gpt-4o-transcribe dropped what followed a pause
    (cycls-transcribe docs/quirks.md, 2026-10-20); Web.voice now chooses it."""
    from cycls._agent.web.voice import resolve
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    sent = {}

    async def post(self, url, **kw):
        sent.update(kw.get("data") or {})
        return httpx.Response(200, json={"text": "hi"})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert _app().post("/transcribe", files={"file": ("voice.m4a", b"x" * 2000)}).json() == {"text": "hi"}
    assert sent["model"] == resolve(None)["model"].split("/", 1)[1]


# ---- the allowance, names and speakers ---------------------------------------------------------

from cycls._agent.transcribe import usage  # noqa: E402


def _real_ws(tmp_path, subject="org1:user1"):
    from cycls._app.db import workspace
    return workspace(subject, tmp_path, base=f"file://{tmp_path}")


def test_the_day_is_counted_per_organisation_and_person(monkeypatch, tmp_path):
    for k in ("TRANSCRIBE_DAILY_HOURS_ORG", "TRANSCRIBE_DAILY_HOURS_USER"):
        monkeypatch.delenv(k, raising=False)
    base = f"file://{tmp_path}"
    assert asyncio.run(usage.refusal("org1:user1", tmp_path, base)) is None
    asyncio.run(usage.charge("org1:user1", tmp_path, base, seconds=3 * 3600, engine="elevenlabs", via="tool"))
    asyncio.run(usage.charge("org1:user1", tmp_path, base, seconds=3 * 3600, engine="cycls", via="mic"))
    said = asyncio.run(usage.refusal("org1:user1", tmp_path, base))
    assert said and said.startswith("You have transcribed today's allowance (6 hours")
    assert asyncio.run(usage.refusal("org1:user2", tmp_path, base)) is None            # a teammate still can
    monkeypatch.setenv("TRANSCRIBE_DAILY_HOURS_ORG", "5")
    assert asyncio.run(usage.refusal("org1:user2", tmp_path, base)).startswith("This organisation has")
    assert asyncio.run(usage.refusal("org2:user9", tmp_path, base)) is None            # another organisation
    monkeypatch.setenv("TRANSCRIBE_DAILY_HOURS_ORG", "0")
    monkeypatch.setenv("TRANSCRIBE_DAILY_HOURS_USER", "0")
    assert asyncio.run(usage.refusal("org1:user1", tmp_path, base)) is None            # 0 = no limit
    row = asyncio.run(usage._db("org1:user1", tmp_path, base).get(f"transcribe/{usage.day()}/org"))
    assert row["jobs"] == 2 and row["by_engine"] == {"elevenlabs": 10800.0, "cycls": 10800.0}


def test_the_tool_counts_what_it_hears_and_stops_past_the_allowance(monkeypatch, heard, tmp_path):
    monkeypatch.setenv("TRANSCRIBE_DAILY_HOURS_USER", "0.01")      # 36 s
    heard.answer = {**_said(), "duration": 12.5}
    ws = _real_ws(tmp_path)
    ws.root.mkdir(parents=True, exist_ok=True)
    for i in range(3):
        (ws.root / f"n{i}.m4a").write_bytes(f"note {i}".encode())
        assert _run({"path": f"n{i}.m4a"}, ws).startswith("Transcript of")
    (ws.root / "n3.m4a").write_bytes(b"note 3")
    assert _run({"path": "n3.m4a"}, ws).startswith("Error: You have transcribed today's allowance")
    assert "saved earlier" in _run({"path": "n0.m4a"}, ws)          # a saved transcript costs nothing


def test_names_are_passed_on_as_they_can_be_used(heard, tmp_path):
    (tmp_path / "m.m4a").write_bytes(b"meeting")
    _run({"path": "m.m4a", "names": ["خلفان المنصوري", "Cycls", "cycls", "bad{x}", 7]}, _ws(tmp_path))
    assert heard.calls[0]["names"] == ["خلفان المنصوري", "Cycls", "7"]


def test_voices_of_an_earlier_transcript_are_named_without_hearing_again(heard, tmp_path):
    (tmp_path / "call.m4a").write_bytes(b"two voices")
    sha = hashlib.sha256(b"two voices").hexdigest()
    (tmp_path / "call.words.json").write_text(json.dumps({**elevenlabs.to_transcript(_SCRIBE), "sha": sha}), encoding="utf-8")
    first = _run({"path": "call.m4a"}, _ws(tmp_path))
    assert "ElevenLabs Scribe v2" in first and "Speaker 1: " in first and 'speakers {"1": "name"' in first
    named = _run({"path": "call.m4a", "speakers": {"1": "Khalfan", "Speaker 2": " Saeed ", "3": ""}}, _ws(tmp_path))
    assert "[00:00] Khalfan: مرحبا بكم." in named and "[00:03] Saeed: أهلاً وسهلاً" in named
    assert 'speakers {"1"' not in named and heard.calls == []
    words = json.loads((tmp_path / "call.words.json").read_text(encoding="utf-8"))
    assert words["speaker_names"] == {"1": "Khalfan", "2": "Saeed"}


def test_the_mic_stops_past_the_allowance(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from cycls._agent.web import Config, web

    _el_on(monkeypatch)
    monkeypatch.setenv("TRANSCRIBE_DAILY_HOURS_USER", "0.001")    # 3.6 s

    async def scribe(**kw):
        return elevenlabs.to_transcript(_SCRIBE)

    monkeypatch.setattr(elevenlabs, "transcribe", scribe)
    c = TestClient(web(lambda context: iter(()), Config(public_path=THEME_PATH, auth=False, volume=str(tmp_path))))
    assert c.post("/transcribe", files={"file": ("v.m4a", b"x" * 2000)}).json()["engine"] == "elevenlabs"
    r = c.post("/transcribe", files={"file": ("v.m4a", b"x" * 2000)})
    assert r.status_code == 429 and "allowance" in r.text


# ---- set from the SDK: LLM.transcribe and Web.voice ------------------------------------------------------

HUMAIN = {"model": "humain/bayan", "base_url": "https://voice.test/", "api_key": "hk", "headers": None}
_W = lambda text, a, b: {"word": text, "start_time": a, "end_time": b}


def _humain(monkeypatch, handler):
    from cycls._agent.transcribe import humain
    seen = []

    def on(r):
        seen.append(r)
        return handler(r)
    monkeypatch.setattr(humain.httpx, "AsyncClient", lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(on), **kw))

    async def now(_):
        pass
    monkeypatch.setattr(humain.asyncio, "sleep", now)
    return seen


def _job(r, done):
    if r.method == "POST":
        return httpx.Response(200, json={"jobId": "j1", "status": "queued"})
    return httpx.Response(200, json={"data": {"status": "done", "audio_duration": 9.0, **done}})


def test_what_hears_the_tool_is_set_on_the_llm(monkeypatch):
    import cycls
    from cycls._agent.harness import main as harness
    got = {}

    async def _fake(**kw):
        got.update(kw)
        yield "x"
    monkeypatch.setattr(harness, "_run", _fake)

    async def run(llm):
        got.clear()
        async for _ in llm.model("anthropic/x").run(context=types.SimpleNamespace(workspace=None)):
            pass
    asyncio.run(run(cycls.LLM()))
    assert "transcribe" not in got                                           # a custom loop written before it still runs
    asyncio.run(run(cycls.LLM().transcribe("humain/bayan", base_url="https://voice.test", api_key="hk")))
    assert got["transcribe"]["model"] == "humain/bayan" and got["transcribe"]["api_key"] == "hk"
    for bad in ("bayan", "groq/whisper", "cycls/"):
        with pytest.raises(ValueError, match="cycls/<function>"):
            cycls.LLM().transcribe(bad)
    with pytest.raises(ValueError, match="base_url"):
        cycls.LLM().transcribe("humain/bayan")
    monkeypatch.delenv("CYCLS_API_KEY")
    text = lambda s: [t["description"] for t in build_tools(["Transcribe"], [], transcribe=s)]
    assert "Voices are told apart" in text(HUMAIN)[0]                         # its own key is enough
    monkeypatch.delenv("HUMAIN_VOICE_API_KEY", raising=False)
    assert text({**HUMAIN, "api_key": None}) == []


def test_the_tool_on_another_function(heard, tmp_path):
    (tmp_path / "a.m4a").write_bytes(b"x")
    ctx = types.SimpleNamespace(chat_id="c", transcribe={"model": "cycls/my-hearing"})
    assert asyncio.run(trun.exec_transcribe({"path": "a.m4a"}, _ws(tmp_path), ctx)).startswith("Transcript of")
    assert heard.calls[0]["name"] == "my-hearing"


def test_the_tool_on_humain_tells_voices_apart(monkeypatch, tmp_path):
    (tmp_path / "call.m4a").write_bytes(b"two voices")
    seen = _humain(monkeypatch, lambda r: _job(r, {
        "final_word_segments": [_W("مرحبا", 0.2, 0.6), _W("team.", 0.7, 1.0), _W("أهلاً", 3.1, 3.5)],
        "diarization_segments": [{"start_time": 0.1, "end_time": 1.1, "speaker": "SPEAKER_2"},
                                 {"start_time": 3.0, "end_time": 3.6, "speaker": "SPEAKER_1"}]}))
    ctx = types.SimpleNamespace(chat_id="c", transcribe=HUMAIN)
    out = asyncio.run(trun.exec_transcribe({"path": "call.m4a"}, _ws(tmp_path), ctx))
    assert "[00:00] Speaker 1: مرحبا team." in out and "[00:03] Speaker 2: أهلاً" in out and "HUMAIN Voice" in out
    assert "another language" in out and "in Arabic letters" not in out
    assert seen[0].url.path == "/v1/transcribe/codeswitch" and dict(seen[0].url.params) == {"asr": "bayan", "diarization": "1"}
    assert seen[0].headers["x-api-key"] == "hk" and seen[1].url.path == "/v1/transcribe/j1"
    (tmp_path / "fr.m4a").write_bytes(b"french")                            # a voice, and no words for it
    _humain(monkeypatch, lambda r: _job(r, {"final_word_segments": [], "diarization_segments": [
        {"start_time": 1, "end_time": 6, "speaker": "SPEAKER_1"}]}))
    out = asyncio.run(trun.exec_transcribe({"path": "fr.m4a"}, _ws(tmp_path), ctx))
    assert "Not written down" in out and "unknown language, 0 words" in out


def test_the_mic_on_humain(monkeypatch):
    """Web.voice decides alone, whatever engines the environment sets up; a clip the quick route can't take is a job."""
    from fastapi.testclient import TestClient

    from cycls._agent.web import Config, web
    _on(monkeypatch)
    c = TestClient(web(lambda context: iter(()), Config(public_path=THEME_PATH, auth=False, transcription=HUMAIN)))
    cfg = c.get("/config").json()
    assert cfg["voice"] is True and "voice_warm" not in cfg and "humain" not in json.dumps(cfg)
    line = json.dumps({"words": [_W("أراجع", 0, 1), _W("notes", 1, 2)], "is_final": True})
    busy = [httpx.Response(429, json={"code": "RATE_LIMIT_EXCEEDED"}, headers={"retry-after": "1"})]
    seen = _humain(monkeypatch, lambda r: busy.pop() if busy else httpx.Response(200, text=line + "\n"))
    say = lambda name: c.post("/transcribe", files={"file": (name, b"x" * 2000)})
    assert say("voice.m4a").json() == {"text": "أراجع notes"} and len(seen) == 2       # the key's rate: asked again
    assert seen[1].url.path == "/realtime/http/stt" and seen[1].url.params["asr"] == "bayan"

    def webm(r):
        if "realtime" in r.url.path:
            return httpx.Response(400, json={"code": "ASR_UNSUPPORTED_CODEC"})
        return _job(r, {"final_word_segments": [_W("hi", 0, 1)]})
    _humain(monkeypatch, webm)
    assert say("voice.webm").json() == {"text": "hi"}
    _humain(monkeypatch, lambda r: httpx.Response(401, json={"code": "AUTH_UNAUTHORIZED", "message": "HUMAIN says no"}))
    r = say("voice.m4a")
    assert r.status_code == 502 and "HUMAIN" not in r.text


def test_elevenlabs_named_in_the_code_for_both(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from cycls._agent.web import Config, web
    seen = []

    def on(r):
        seen.append(r)
        return httpx.Response(200, json=_SCRIBE)
    monkeypatch.setattr(elevenlabs.httpx, "AsyncClient", lambda **kw: _REAL_CLIENT(transport=httpx.MockTransport(on), **kw))
    setting = {"model": "elevenlabs/scribe_v9", "base_url": "https://eu.test/", "api_key": "ek", "headers": None}
    (tmp_path / "call.m4a").write_bytes(b"two voices")
    ctx = types.SimpleNamespace(chat_id="c", transcribe=setting)
    out = asyncio.run(trun.exec_transcribe({"path": "call.m4a", "names": ["Khalfan"]}, _ws(tmp_path), ctx))
    body = seen[0].content.decode("utf-8", "replace")
    assert "Speaker 1: " in out and "Speaker 2: " in out and "probably in another language" not in out
    assert str(seen[0].url) == "https://eu.test/v1/speech-to-text" and seen[0].headers["xi-api-key"] == "ek"
    assert "scribe_v9" in body and "Khalfan" in body
    about = build_tools(["Transcribe"], [], transcribe=setting)[0]["description"]
    assert "most other languages" in about and "no other language" not in about and "Voices are told apart" in about
    c = TestClient(web(lambda context: iter(()), Config(public_path=THEME_PATH, auth=False, transcription=setting)))
    assert c.post("/transcribe", files={"file": ("voice.webm", b"x" * 2000)}).json() == {"text": "مرحبا بكم. أهلاً وسهلاً"}


def test_an_upload_that_stalls_is_sent_once_more(monkeypatch):
    import cycls
    from cycls._agent.transcribe import services
    left = [httpx.WriteTimeout("stalled"), _said()]

    def remote(name, timeout):
        def call(audio, **kw):
            if isinstance(a := left.pop(0), Exception):
                raise a
            return a
        return call
    monkeypatch.setattr(cycls, "remote", remote)
    assert asyncio.run(services.hear({"model": "cycls/f"}, b"x", "a.m4a"))["language"] == "ar" and left == []


def test_the_mic_on_a_deployed_function(heard):
    import cycls
    from fastapi.testclient import TestClient

    from cycls._agent.web import Config, web
    setting = cycls.Web().voice("cycls/cycls-transcribe")._voice                # no address: it is called by name
    c = TestClient(web(lambda context: iter(()), Config(public_path=THEME_PATH, auth=False, transcription=setting)))
    say = lambda: c.post("/transcribe", files={"file": ("voice.webm", b"x" * 2000)})
    assert say().json() == {"text": "مرحبا بكم. اليوم نتكلم عن الميزانية."}
    assert heard.calls[0]["name"] == "cycls-transcribe" and heard.calls[0]["language"] == "auto"
    heard.answer = {"error": "another language", "language": "tl"}
    assert say().status_code == 502
