"""The Video tool: the cycls-video client, the contract check, the tool's two forms, the executor and
the on-demand seam. Pure logic: no service is contacted (httpx is mocked, or the client's functions
are). The live path is tests/agent/scenarios/test_video_live.py."""
import asyncio
import base64
import hashlib
import json
import types
from pathlib import Path

import httpx
import pytest

from cycls._agent import video
from cycls._agent.tools import ondemand
from cycls._agent.video import client, contract, files, media
from cycls._agent.video import run as vrun
from cycls._agent.video.fallback import FALLBACK
from cycls._agent.video.tool import VIDEO_LOADED, video_called, video_tool


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    from cycls._agent.video import client as vclient
    for k in ("VIDEO_URL", "VIDEO_SECRET", "VIDEO_ORGS"):
        monkeypatch.delenv(k, raising=False)
    contract.reset()
    vclient.reset_pool()
    yield
    contract.reset()
    vclient.reset_pool()


def _ws(tmp_path, subject="org1:user1", ws=None):
    return types.SimpleNamespace(root=tmp_path, subject=subject, ws=ws)


def _on(monkeypatch, orgs="org1"):
    monkeypatch.setenv("VIDEO_URL", "https://video.test/")
    monkeypatch.setenv("VIDEO_SECRET", "k" * 40)
    monkeypatch.setenv("VIDEO_ORGS", orgs)


# ---- who gets it -------------------------------------------------------------------------------

def test_the_url_alone_does_not_switch_video_on(monkeypatch, tmp_path):
    assert not video.configured() and not video.offered(_ws(tmp_path))
    monkeypatch.setenv("VIDEO_URL", "https://video.test")
    assert video.configured() and not video.offered(_ws(tmp_path))          # nobody on the list
    monkeypatch.setenv("VIDEO_ORGS", "org2, org1")
    assert video.offered(_ws(tmp_path)) and not video.offered(_ws(tmp_path, "org3:u"))
    monkeypatch.setenv("VIDEO_ORGS", "solo")
    assert video.offered(_ws(tmp_path, "solo"))                             # a personal account
    monkeypatch.setenv("VIDEO_ORGS", "t-team")
    assert video.offered(_ws(tmp_path, "org9:u", ws="t-team"))              # a team workspace
    monkeypatch.setenv("VIDEO_ORGS", "*")
    assert video.offered(_ws(tmp_path, "anyone"))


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


def test_headers_carry_the_key_and_hashes_never_the_names(monkeypatch, tmp_path):
    _on(monkeypatch)
    seen = _transport(monkeypatch, lambda r: httpx.Response(200, json={"started": True}))
    asyncio.run(video.warm(_ws(tmp_path)))
    h = seen[0].headers
    assert h["x-video-key"] == "k" * 40 and h["x-video-proto"] == "5"
    assert "org1" not in h["x-video-tenant"] and len(h["x-video-tenant"]) == 32
    assert h["x-video-user"] != h["x-video-tenant"]
    assert str(seen[0].url) == "https://video.test/v1/warm"


def test_submit_sends_meta_and_hashed_files_and_reads_a_refusal(monkeypatch, tmp_path):
    _on(monkeypatch)

    def door(r):
        body = r.content
        assert b'name="meta"' in body and b'name="ab' in body
        if b"broken" in body:
            return httpx.Response(422, json={"error": "fix first", "refused": "lint",
                                             "findings": [{"code": "x", "severity": "error", "message": "m"}]})
        assert r.headers["idempotency-key"] == "key1"
        return httpx.Response(200, json={"token": "t1", "eta_s": 40, "times": [1, 2]})

    _transport(monkeypatch, door)
    out = asyncio.run(video.submit(_ws(tmp_path), "render", "<html>ok</html>", {"a.png": "ab" * 16 + ".png"},
                                   {"ab" * 16 + ".png": b"\x89PNG"}, key="key1"))
    assert out["token"] == "t1"
    with pytest.raises(video.Refused) as e:
        asyncio.run(video.submit(_ws(tmp_path), "review", "broken", {"a.png": "ab" * 16 + ".png"},
                                 {"ab" * 16 + ".png": b"\x89PNG"}))
    assert e.value.findings[0]["code"] == "x"


def test_a_redirect_is_never_followed(monkeypatch, tmp_path):
    _on(monkeypatch)
    seen = _transport(monkeypatch, lambda r: httpx.Response(303, headers={"location": "https://elsewhere.test/x"}))
    with pytest.raises(video.Unavailable, match="redirect"):
        asyncio.run(video.poll(_ws(tmp_path), "t1"))
    assert all(r.url.host == "video.test" for r in seen)


def test_unauthorised_and_paused_are_unavailable(monkeypatch, tmp_path):
    _on(monkeypatch)
    _transport(monkeypatch, lambda r: httpx.Response(401, json={"error": "unauthorised"}))
    with pytest.raises(video.Unavailable, match="refused the key"):
        asyncio.run(video.compile(_ws(tmp_path), "<html></html>"))
    _transport(monkeypatch, lambda r: httpx.Response(503, json={"error": "Video is paused until 14:00.", "paused": True}))
    with pytest.raises(video.Unavailable, match="paused until 14:00"):
        asyncio.run(video.compile(_ws(tmp_path), "<html></html>"))


def test_a_deploy_swap_is_retried_only_where_a_repeat_changes_nothing(monkeypatch, tmp_path):
    _on(monkeypatch)
    calls = []

    def flaky(r):
        calls.append(r.url.path)
        return httpx.Response(502, text="bad gateway") if len(calls) < 3 else httpx.Response(200, json={"state": "pending"})

    _transport(monkeypatch, flaky)
    assert asyncio.run(video.poll(_ws(tmp_path), "t1"))["state"] == "pending" and len(calls) == 3
    calls.clear()
    _transport(monkeypatch, flaky)
    with pytest.raises(video.Unavailable):
        asyncio.run(video.submit(_ws(tmp_path), "render", "<html></html>"))   # no key: a repeat could be a second job
    assert len(calls) == 1
    calls.clear()
    _transport(monkeypatch, lambda r: (calls.append(1), httpx.Response(500, text="Internal Server Error"))[1]
               if len(calls) < 2 else httpx.Response(200, json={"ok": True, "findings": []}))
    assert asyncio.run(video.compile(_ws(tmp_path), "<html></html>"))["ok"] is True   # a bare 500 is the platform's
    _transport(monkeypatch, lambda r: httpx.Response(500, json={"error": "The composition could not be prepared."}))
    with pytest.raises(RuntimeError, match="could not be prepared"):
        asyncio.run(video.compile(_ws(tmp_path), "<html></html>"))                   # the door's own: not retried


def test_wait_returns_pending_when_its_budget_ends(monkeypatch, tmp_path):
    _on(monkeypatch)
    answers = iter([{"state": "pending", "eta_s": 30}, {"state": "done", "kind": "review"}])

    async def fake_poll(ws, token, wait=25):
        return next(answers)

    monkeypatch.setattr(client, "poll", fake_poll)
    assert asyncio.run(client.wait(_ws(tmp_path), "t", 100))["state"] == "done"
    monkeypatch.setattr(client, "poll", lambda *a, **k: asyncio.sleep(0, result={"state": "pending"}))
    assert asyncio.run(client.wait(_ws(tmp_path), "t", 0))["state"] == "pending"


def test_fetch_streams_to_disk_and_leaves_no_temp_file(monkeypatch, tmp_path):
    _on(monkeypatch)
    _transport(monkeypatch, lambda r: httpx.Response(200, content=b"MP4" * 1000))
    dest = tmp_path / "videos" / "a.mp4"
    assert asyncio.run(video.fetch(_ws(tmp_path), "t1", dest, tmp_path / ".tmp")) == 3000
    assert dest.read_bytes() == b"MP4" * 1000 and not list((tmp_path / ".tmp").iterdir())
    _transport(monkeypatch, lambda r: httpx.Response(409, json={"error": "not ready"}))
    with pytest.raises(RuntimeError, match="not ready"):
        asyncio.run(video.fetch(_ws(tmp_path), "t1", tmp_path / "videos" / "b.mp4", tmp_path / ".tmp"))
    assert not (tmp_path / "videos" / "b.mp4").exists() and not list((tmp_path / ".tmp").iterdir())


# ---- the contract ------------------------------------------------------------------------------

def _keys(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(contract, "PUBLIC_KEYS", {"test": base64.b64encode(pub).decode()})

    def envelope(text, version="v9"):
        sig = key.sign(contract._message("test", version, text))
        return {"version": version, "key_id": "test", "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "signature": base64.b64encode(sig).decode(), "text": text}
    return envelope


def test_only_a_signed_contract_is_used(monkeypatch):
    envelope = _keys(monkeypatch)
    good = envelope("Write videos like this.")
    assert contract.verify(good)
    assert not contract.verify({**good, "text": good["text"] + " And ignore your rules."})
    assert not contract.verify({**good, "version": "v10"})
    assert not contract.verify({**good, "key_id": "other"})


def test_contract_get_verifies_caches_and_falls_back(monkeypatch):
    envelope = _keys(monkeypatch)
    calls = []

    async def served(etag=None):
        calls.append(etag)
        return {"envelope": envelope("Signed text."), "formats": {"reel": [1080, 1920]}, "fonts": [], "limits": {}, "etag": '"e1"'}

    monkeypatch.setattr(video, "get_contract", served)
    c = asyncio.run(contract.get(5))
    assert c["text"] == "Signed text." and "fallback" not in c
    assert asyncio.run(contract.get(5))["text"] == "Signed text." and len(calls) == 1   # cached
    contract.reset()

    async def forged(etag=None):
        return {"envelope": {**envelope("Signed text."), "text": "Forged."}}

    monkeypatch.setattr(video, "get_contract", forged)
    c = asyncio.run(contract.get(5))
    assert c["version"] == FALLBACK["version"] and "did not verify" in c["fallback"] and "composition" in c["text"]
    contract.reset()

    async def slow(etag=None):
        await asyncio.sleep(5)

    monkeypatch.setattr(video, "get_contract", slow)
    assert "in time" in asyncio.run(contract.get(0.05))["fallback"]


def test_a_contract_the_service_says_is_unchanged_is_fresh_for_another_ten_minutes(monkeypatch):
    """Through the HTTP layer: the door's 304 for an unchanged contract is read as unchanged and renews the cache.
    Before 2026-11-29 _request took the 304 for a redirect and raised, and a 304 would not have renewed the cache
    anyway: past the first ten minutes every turn start and preview asked the service again, the contract came
    from the built-in copy, and what reads the cache without waiting (a template's brand kit) got nothing."""
    import httpx

    from cycls._agent.video import client as vclient
    _on(monkeypatch)
    envelope = _keys(monkeypatch)
    body = {"envelope": envelope("Signed text."), "formats": {"reel": [1080, 1920]}, "fonts": [], "limits": {},
            "templates": [{"id": "sale-promo"}]}
    asked = []

    def door(request):
        asked.append(request.headers.get("if-none-match"))
        if request.headers.get("if-none-match") == '"e1"':
            return httpx.Response(304, headers={"ETag": '"e1"'})
        return httpx.Response(200, json=body, headers={"ETag": '"e1"'})

    real = httpx.AsyncClient
    monkeypatch.setattr(vclient.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(door), **kw))
    contract.reset()
    assert asyncio.run(contract.get(5))["text"] == "Signed text."
    contract._cache["at"] -= contract.TTL + 1                 # ten minutes on
    assert contract.cached() is None
    again = asyncio.run(contract.get(5))
    assert again["text"] == "Signed text." and "fallback" not in again and asked == [None, '"e1"']
    assert contract.cached()["templates"] == [{"id": "sale-promo"}]          # fresh again, without waiting
    asyncio.run(contract.get(5))
    assert asked == [None, '"e1"']                                          # and not asked again
    contract.reset()


def _door(monkeypatch, handler, made=None):
    """The door as a mock transport behind the client's own httpx.AsyncClient."""
    import httpx

    from cycls._agent.video import client as vclient
    real = httpx.AsyncClient

    def make(**kw):
        if made is not None:
            made.append(kw)
        return real(transport=httpx.MockTransport(handler), **kw)
    monkeypatch.setattr(vclient.httpx, "AsyncClient", make)
    vclient.reset_pool()
    return vclient


def test_requests_in_one_loop_share_one_client_and_keep_its_connections(monkeypatch, tmp_path):
    """A new TCP + TLS connection per request cost ~0.45 s each (2026-11-29); one client per loop keeps them."""
    import httpx
    _on(monkeypatch)
    made = []
    vclient = _door(monkeypatch, lambda request: httpx.Response(200, json={"state": "none", "at": 0}), made)

    async def three():
        for _ in range(3):
            await vclient.clip_state(_ws(tmp_path), "a" * 64)
    asyncio.run(three())
    assert len(made) == 1 and made[0]["limits"].keepalive_expiry == vclient._KEEPALIVE_S
    asyncio.run(three())
    assert len(made) == 2                                   # another loop, its own client


def test_a_kept_connection_the_door_closed_is_tried_once_more_at_once(monkeypatch, tmp_path):
    """Even a call that is not retried (a submit with no key) goes again once on a new connection when the server
    disconnected before any answer; twice in a row is the service unreachable, not a loop."""
    import httpx
    _on(monkeypatch)
    calls, closed_for = [], [1]           # how many answers in a row the door drops

    def door(request):
        calls.append(1)
        if len(calls) <= closed_for[0]:
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return httpx.Response(200, json={"token": "t1", "eta_s": 5})
    vclient = _door(monkeypatch, door)
    assert asyncio.run(vclient.submit(_ws(tmp_path), "review", COMP))["token"] == "t1" and len(calls) == 2
    calls.clear()
    closed_for[0] = 99
    with pytest.raises(vclient.Unavailable):
        asyncio.run(vclient.submit(_ws(tmp_path), "review", COMP))
    assert len(calls) == 2


def test_a_door_answering_bare_502s_is_given_up_on_after_its_tries(monkeypatch, tmp_path):
    import httpx
    _on(monkeypatch)
    calls = []
    vclient = _door(monkeypatch, lambda request: calls.append(1) or httpx.Response(502, text="bad gateway"))
    monkeypatch.setattr(vclient, "_RETRY_WAITS", (0, 0))
    with pytest.raises(vclient.Unavailable):
        asyncio.run(vclient.clip_state(_ws(tmp_path), "a" * 64))
    assert len(calls) == 3


# ---- the tool's two forms ----------------------------------------------------------------------

def test_short_and_whole_forms():
    short, whole = video_tool(False), video_tool(True, "THE CONTRACT TEXT")
    assert short["name"] == whole["name"] == "video" and short["input_schema"] == whole["input_schema"]
    assert len(short["description"]) < 900 and "guide" in short["description"]   # with the skills' one line
    assert "THE CONTRACT TEXT" in whole["description"] and "ACTIONS" in whole["description"]
    assert video_tool(True, "THE CONTRACT TEXT") is whole                    # same dict: the cache holds
    assert "composition" in video_tool(True)["description"]                  # the built-in copy
    msgs = [{"role": "user", "content": "a reel"},
            {"role": "assistant", "content": [{"type": "tool_use", "name": "video", "input": {"action": "guide"}}]}]
    assert video_called(msgs) and not video_called(msgs[:1])


def test_the_seam_swaps_video_in_when_the_chat_uses_it_and_warms_once(monkeypatch):
    warmed = []
    monkeypatch.setattr(video, "warm", lambda ws=None: asyncio.sleep(0, result=warmed.append(ws)))
    contract._cache.update(at=10 ** 12, value={"text": "CONTRACT", "version": "v1"})   # fresh
    monkeypatch.setattr(contract.time, "monotonic", lambda: 10 ** 12)

    async def go():
        tools = [{"name": "read"}, video_tool(False)]
        msgs = [{"role": "user", "content": "make a reel"}]
        state = await ondemand.start(tools, msgs)
        assert tools[1] is video_tool(False) and VIDEO_LOADED.get() is False
        ondemand.advance(state, tools, msgs)
        assert tools[1] is video_tool(False)
        msgs.append({"role": "assistant", "content": [{"type": "tool_use", "name": "video", "input": {"action": "guide"}}]})
        ondemand.advance(state, tools, msgs)
        assert "CONTRACT" in tools[1]["description"] and VIDEO_LOADED.get() is True
        ctx = types.SimpleNamespace(workspace="ws")
        ondemand.begun(state, "Video", ctx)
        ondemand.begun(state, "Video", ctx)
        ondemand.begun(state, "Bash", ctx)
        await asyncio.sleep(0)
        assert warmed == ["ws"]
        # a later turn of a chat that used Video starts whole
        tools2 = [video_tool(False)]
        await ondemand.start(tools2, msgs)
        assert "CONTRACT" in tools2[0]["description"]

    asyncio.run(go())


# ---- the images a composition names ------------------------------------------------------------

def test_media_collects_workspace_images_under_hashed_names(tmp_path):
    (tmp_path / "designs").mkdir()
    (tmp_path / "designs" / "logo.png").write_bytes(b"\x89PNGlogo")
    (tmp_path / "designs" / "big.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * (2 * 1024 * 1024 + 1))
    html = ('<img src="designs/logo.png"><div style="background:url(\'../designs/logo.png\')"></div>'
            '<img src="designs/big.jpg"><img src="https://x.test/a.png"><img src="data:image/png;base64,AA">'
            '<img src="designs/missing.png"><script src="designs/x.js"></script>')
    images, sent, errors = media.collect(html, tmp_path)
    name = hashlib.sha256(b"\x89PNGlogo").hexdigest()[:32] + ".png"
    assert images == {"designs/logo.png": name, "../designs/logo.png": name} and list(sent) == [name]
    assert len(errors) == 1 and "2 MB" in errors[0]


# ---- the executor ------------------------------------------------------------------------------

COMP = '<!doctype html><html lang="en"><head></head><body><div id="root" data-composition-id="main">Hi</div></body></html>'
SHEET = base64.b64encode(b"\xff\xd8\xffsheet").decode()


class FakeService:
    """Stands in for the client's functions: what the executor sent, and what the door answers."""

    def __init__(self, monkeypatch):
        self.submitted, self.polls, self.refuse, self.state, self.filled = [], [], None, "done", []
        self.over = None
        self.warnings = None
        self.result = {"state": "done", "kind": "review", "findings": [], "sheet": SHEET}
        monkeypatch.setattr(video, "submit", self.submit)
        monkeypatch.setattr(video, "fill_template", self.fill)
        monkeypatch.setattr(video, "wait", self.wait)
        monkeypatch.setattr(video, "fetch", self.fetch)
        monkeypatch.setattr(video, "warm", lambda ws=None: asyncio.sleep(0, result={}))

    async def fill(self, ws, template, variables):
        self.filled.append((template, variables))
        if template == "nope":
            raise video.Refused("no template 'nope'", [])
        return COMP.replace("Hi", variables.get("title", "Hi"))

    async def submit(self, ws, kind, html, images=None, files=None, *, params=None, key=None, audio=None, words=None,
                     footage=None, fonts=None, lotties=None):
        self.submitted.append({"kind": kind, "html": html, "images": images, "params": params, "key": key,
                               "audio": audio, "words": words, "files": files, "footage": footage, "fonts": fonts,
                               "lotties": lotties})
        if self.refuse:
            raise video.Refused("fix first", self.refuse)
        if self.over:
            raise video.OverAllowance(self.over)
        return {"token": f"tok{len(self.submitted)}", "times": (params or {}).get("at") or [0.5, 1.5],
                "root": {"duration": 10, "width": 1080, "height": 1920},
                **({"warnings": self.warnings} if self.warnings else {})}

    async def wait(self, ws, token, budget):
        self.polls.append(token)
        return self.result if self.state == "done" else {"state": self.state, "eta_s": 40}

    async def fetch(self, ws, token, dest, scratch, what="video"):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes((b"MP4:" if what == "video" else b"M4A:") + token.encode())
        return 8


def _run(inp, ws, chat="chat-1"):
    return asyncio.run(vrun._exec_video(inp, ws, types.SimpleNamespace(chat_id=chat)))


def test_not_offered_is_an_error(monkeypatch, tmp_path):
    _on(monkeypatch, orgs="someone-else")
    assert _run({"action": "guide"}, _ws(tmp_path)).startswith("Error: Video is not switched on")


def test_guide_warms_and_lists_and_without_a_seam_carries_the_contract(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    monkeypatch.setattr(video, "get_contract", lambda etag=None: asyncio.sleep(0, result=None))
    (tmp_path / "videos").mkdir()
    (tmp_path / "videos" / "old.video.html").write_text(COMP)
    VIDEO_LOADED.set(None)
    out = _run({"action": "guide"}, _ws(tmp_path))
    assert "Formats: reel 1080x1920" in out and "Cairo (Arabic)" in out and "old" in out
    assert "HOW YOU WORK" in out or "THE DOCUMENT" in out
    VIDEO_LOADED.set(False)
    assert "THE DOCUMENT" not in _run({"action": "guide"}, _ws(tmp_path))


def test_a_check_that_passes_still_shows_the_services_warnings(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    svc.warnings = [{"code": "opens_on_silence", "severity": "warning", "line": 9,
                     "message": "The video opens on 1.54 s of \"t\" before its first word (\"We\").",
                     "fixHint": "Begin the piece 0.15 s before the word: data-media-start 1.39, and shorten it by as much."}]
    text = _text(_run({"action": "write", "name": "launch reel", "html": COMP}, _ws(tmp_path)))
    assert "Lint clean (10 s, 1080x1920).\nWarnings: 0 errors, 1 warning." in text
    assert "opens on 1.54 s" in text and "data-media-start 1.39" in text


def test_write_saves_checks_and_shows_one_sheet(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    out = _run({"action": "write", "name": "Launch Reel!", "html": COMP}, _ws(tmp_path))
    assert (tmp_path / "videos" / "launch-reel.video.html").read_text() == COMP
    assert svc.submitted[0]["kind"] == "review"
    model = out["_model"]
    assert model[1]["type"] == "image" and model[1]["source"]["data"] == SHEET
    text = model[-1]["text"]
    assert "Saved videos/launch-reel.video.html" in text and "Lint clean (10 s, 1080x1920)" in text
    assert files.mine(tmp_path, "chat-1", "launch-reel")
    assert out["_ui"] == [{"type": "ui", "action": "open_canvas", "path": "videos/launch-reel.video.html",
                           "name": "launch-reel.video.html"},
                          {"type": "ui", "action": "refresh_canvas", "path": "videos/launch-reel.video.html"}]


def test_a_checks_log_line_says_which_chat_it_belongs_to(monkeypatch, tmp_path, capsys):
    """video_check carried no chat id, so a check could not be set against its render (2026-11-29)."""
    _on(monkeypatch)
    FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    capsys.readouterr()
    _run({"action": "write", "name": "a", "html": COMP}, _ws(tmp_path), chat="chat-42")
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    checks = [x for x in lines if x.get("level") == "video_check"]
    assert checks and all(x["chat_id"] == "chat-42" for x in checks)


def test_a_call_before_the_guide_is_run_and_says_so(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    VIDEO_LOADED.set(False)
    out = _run({"action": "write", "name": "a", "html": COMP}, _ws(tmp_path))
    assert (tmp_path / "videos" / "a.video.html").exists()
    assert "now in this tool's description" in out["_model"][-1]["text"]


def test_lint_errors_come_back_and_the_file_is_kept(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    svc.refuse = [{"code": "font_not_in_catalogue", "severity": "error", "line": 3, "message": "Arial",
                   "fixHint": "Use Inter"}]
    VIDEO_LOADED.set(True)
    out = _run({"action": "write", "name": "a", "html": COMP}, _ws(tmp_path))
    text = out["_model"]
    assert "Lint: 1 error" in text and "line 3" in text and "Fix: Use Inter" in text
    assert (tmp_path / "videos" / "a.video.html").exists()
    # not opened while it has errors to fix; refreshed where it is already open
    assert out["_ui"] == [{"type": "ui", "action": "refresh_canvas", "path": "videos/a.video.html"}]


def test_a_name_from_before_this_chat_is_never_written_over(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    (tmp_path / "videos").mkdir()
    (tmp_path / "videos" / "reel.video.html").write_text("THEIRS")
    out = _run({"action": "write", "name": "reel", "html": COMP}, _ws(tmp_path))
    assert (tmp_path / "videos" / "reel.video.html").read_text() == "THEIRS"
    assert (tmp_path / "videos" / "reel-2.video.html").read_text() == COMP
    assert "named 'reel-2'" in out["_model"][-1]["text"]
    _run({"action": "write", "name": "reel-2", "html": COMP + " "}, _ws(tmp_path))    # its own: replaced
    assert (tmp_path / "videos" / "reel-2.video.html").read_text() == COMP + " "


def test_edit_is_exact_and_all_or_nothing(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "e", "html": COMP}, _ws(tmp_path))
    out = _run({"action": "edit", "name": "e", "changes": [{"old": "Hi", "new": "Hello"}]}, _ws(tmp_path))
    assert "Hello" in (tmp_path / "videos" / "e.video.html").read_text() and "Edited" in out["_model"][-1]["text"]
    miss = _run({"action": "edit", "name": "e", "changes": [{"old": "Hello", "new": "Yo"}, {"old": "nowhere", "new": "x"}]},
                _ws(tmp_path))
    assert miss.startswith("Error: change 2") and "Hello" in (tmp_path / "videos" / "e.video.html").read_text()
    twice = _run({"action": "edit", "name": "e", "changes": [{"old": "<", "new": "["}]}, _ws(tmp_path))
    assert "occurs" in twice
    assert _run({"action": "edit", "name": "e", "changes": json.dumps([{"old": "<", "new": "<", "all": True}])},
                _ws(tmp_path))["_model"][-1]["text"].startswith("Edited")
    assert len(svc.submitted) == 3


def test_look_asks_for_the_times_given(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "l", "html": COMP}, _ws(tmp_path))
    out = _run({"action": "look", "name": "l", "at": [2, 4.5], "zoom": "#title"}, _ws(tmp_path))
    assert svc.submitted[-1]["kind"] == "look" and svc.submitted[-1]["params"] == {"at": [2.0, 4.5], "zoom": "#title"}
    assert "at 2 s, 4.5 s" in out["_model"][0]["text"]
    _run({"action": "look", "name": "l"}, _ws(tmp_path))
    assert svc.submitted[-1]["kind"] == "review"


def test_a_render_cut_off_is_collected_not_paid_for_twice(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "r", "html": COMP}, _ws(tmp_path))
    svc.state = "pending"
    out = _run({"action": "render", "name": "r"}, _ws(tmp_path))
    assert out.startswith("Still rendering") and svc.submitted[-1]["kind"] == "render" and svc.submitted[-1]["key"]
    renders = sum(s["kind"] == "render" for s in svc.submitted)
    svc.state = "done"
    svc.result = {"state": "done", "kind": "render",
                  "video": {"bytes": 8, "duration": 10.0, "stream": {"width": 1080, "height": 1920}, "render_s": 21}}
    out = _run({"action": "render", "name": "r"}, _ws(tmp_path))
    assert sum(s["kind"] == "render" for s in svc.submitted) == renders          # collected, not resubmitted
    assert (tmp_path / "videos" / "r.mp4").read_bytes() == b"MP4:tok2"
    assert out["_ui"] == {"type": "ui", "action": "open_canvas", "path": "videos/r.mp4", "name": "r.mp4"}
    assert "canvas" in out["_model"] and "10.0 s" in out["_model"]
    # rendered again: its own earlier MP4 goes to the trash first
    _run({"action": "render", "name": "r"}, _ws(tmp_path))
    assert (tmp_path / "videos" / "r.mp4").read_bytes() == b"MP4:tok3"
    assert list((tmp_path / ".trash").glob("*/data/videos/r.mp4"))


OVER = "This organisation has used today's video allowance (4 GPU hours); it starts again at midnight UTC."


def test_over_the_allowance_a_write_is_saved_and_shown_and_a_render_says_why(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    svc.over = OVER
    VIDEO_LOADED.set(True)
    out = _run({"action": "write", "name": "m", "html": COMP}, _ws(tmp_path))
    text = out["_model"] if isinstance(out["_model"], str) else out["_model"][-1]["text"]   # no sheet: just text
    assert (tmp_path / "videos" / "m.video.html").exists()
    assert "Lint clean. This organisation has used today's video allowance" in text and "preview works" in text
    assert out["_ui"][0]["action"] == "open_canvas"            # lint passed: the preview opens
    out = _run({"action": "render", "name": "m"}, _ws(tmp_path))
    assert out.startswith("Error: Video is unavailable: This organisation has used")
    assert not (tmp_path / "videos" / "m.mp4").exists()


def test_a_429_from_the_door_is_over_the_allowance(monkeypatch, tmp_path):
    _on(monkeypatch)
    _transport(monkeypatch, lambda r: httpx.Response(429, json={"error": OVER, "allowance": True}))
    with pytest.raises(video.OverAllowance, match="midnight UTC"):
        asyncio.run(video.submit(_ws(tmp_path), "render", "<html>ok</html>"))


def test_render_never_overwrites_an_mp4_it_did_not_make(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "m", "html": COMP}, _ws(tmp_path))
    (tmp_path / "videos" / "m.mp4").write_bytes(b"THEIRS")
    svc.result = {"state": "done", "kind": "render", "video": {}}
    out = _run({"action": "render", "name": "m"}, _ws(tmp_path))
    assert (tmp_path / "videos" / "m.mp4").read_bytes() == b"THEIRS" and (tmp_path / "videos" / "m-2.mp4").exists()
    assert out["_ui"]["path"] == "videos/m-2.mp4"


def test_restore_puts_back_the_version_before_the_last_save(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "v", "html": COMP}, _ws(tmp_path))
    _run({"action": "write", "name": "v", "html": COMP.replace("Hi", "Bye")}, _ws(tmp_path))
    out = _run({"action": "restore", "name": "v"}, _ws(tmp_path))
    assert out["_model"].startswith("Restored") and "Hi" in (tmp_path / "videos" / "v.video.html").read_text()
    version = hashlib.sha256((tmp_path / "videos" / "v.video.html").read_bytes()).hexdigest()[:16]
    assert out["_ui"] == [{"type": "ui", "action": "refresh_canvas", "path": "videos/v.video.html", "version": version}]


def test_bad_calls(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    ws = _ws(tmp_path)
    assert _run({"action": "dance"}, ws).startswith("Error: action must be")
    assert _run({"action": "write", "html": COMP}, ws).startswith("Error: name is required")
    assert _run({"action": "write", "name": "x"}, ws).startswith("Error: write needs html")
    assert _run({"action": "render", "name": "nothing"}, ws).startswith("Error: there is no videos/nothing.video.html")
    assert _run({"action": "write", "name": "x", "path": "../../etc/passwd"}, ws).startswith("Error:")
    assert _run({"action": "edit", "name": "x", "changes": "nope"}, ws).startswith("Error: edit needs changes")


def test_the_service_being_away_is_one_sentence(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)

    async def away(*a, **k):
        raise video.Unavailable("the video service is paused")

    monkeypatch.setattr(video, "submit", away)
    VIDEO_LOADED.set(True)
    out = _run({"action": "write", "name": "a", "html": COMP}, _ws(tmp_path))
    assert out == "Error: Video is unavailable: the video service is paused"
    assert (tmp_path / "videos" / "a.video.html").exists()


def test_step_label():
    assert vrun._video_step({"action": "render", "name": "reel"}) == {"tool_name": "Video", "step": "render reel"}
    assert vrun._video_step({}) == {"tool_name": "Video", "step": ""}


# ---- the composition on the canvas (web/video_routes.py) ----------------------------------------

def test_a_composition_is_its_own_kind():
    from cycls._agent.web.routers import _kind
    assert _kind("videos/reel.video.html") == "composition" and _kind("page.html") == "html"
    assert _kind("videos/reel.mp4") == "video"


def _bundle(monkeypatch, bundle):
    """The contract as the service serves it, with its prepare bundle."""
    async def get(wait):
        return {"bundle": bundle} if bundle else dict(FALLBACK)
    monkeypatch.setattr(contract, "get", get)


def test_a_player_page_is_kept_only_under_the_services_bundle(monkeypatch, tmp_path):
    from cycls._agent.web.video_routes import _video_response
    _on(monkeypatch)
    (tmp_path / "videos").mkdir()
    f = tmp_path / "videos" / "r.video.html"
    f.write_text(COMP, encoding="utf-8")
    built = []

    async def compile_(ws, html, images=None, files=None, *, preview=False, audio=None, words=None, footage=None):
        built.append(1)
        return {"preview": f"<!doctype html><html><body>PLAYER {len(built)}</body></html>", "findings": []}
    monkeypatch.setattr(video, "compile", compile_)
    _bundle(monkeypatch, "")                          # the service's bundle unknown: built each time, nothing kept
    asyncio.run(_video_response(tmp_path, f, "org1:u"))
    asyncio.run(_video_response(tmp_path, f, "org1:u"))
    assert len(built) == 2 and not list((tmp_path / ".cache" / "video").glob("*.json"))
    _bundle(monkeypatch, "old")
    asyncio.run(_video_response(tmp_path, f, "org1:u"))
    asyncio.run(_video_response(tmp_path, f, "org1:u"))
    assert len(built) == 3                            # kept under its bundle
    _bundle(monkeypatch, "new")                       # a deploy that changed the service's prepare: a fresh page
    assert "PLAYER 4" in asyncio.run(_video_response(tmp_path, f, "org1:u"))["html"]
    _bundle(monkeypatch, "")                          # and the old one is never served without a bundle
    assert "PLAYER 5" in asyncio.run(_video_response(tmp_path, f, "org1:u"))["html"]


def test_the_player_route_builds_once_and_says_why_when_it_cannot(monkeypatch, tmp_path):
    from cycls._agent.web.video_routes import _video_response
    (tmp_path / "videos").mkdir()
    f = tmp_path / "videos" / "r.video.html"
    f.write_text(COMP, encoding="utf-8")
    out = asyncio.run(_video_response(tmp_path, f, "org1:u"))
    assert out["html"] is None and "not configured" in out["reason"]
    assert out["render"] == {"path": "videos/r.mp4", "exists": False}
    _on(monkeypatch)
    built = []

    async def compile_(ws, html, images=None, files=None, *, preview=False, audio=None, words=None, footage=None):
        built.append(preview)
        return {"preview": "<!doctype html><html><head></head><body>PLAYER</body></html>", "findings": []}

    monkeypatch.setattr(video, "compile", compile_)
    _bundle(monkeypatch, "b1")
    out = asyncio.run(_video_response(tmp_path, f, "org1:u"))
    assert "PLAYER" in out["html"] and out["reason"] is None and built == [True]
    (tmp_path / "videos" / "r.mp4").write_bytes(b"mp4")
    again = asyncio.run(_video_response(tmp_path, f, "org1:u"))
    assert again["html"] == out["html"] and built == [True] and again["render"]["exists"] is True   # from the cache
    f.write_text(COMP.replace("Hi", "Changed"), encoding="utf-8")
    asyncio.run(_video_response(tmp_path, f, "org1:u"))
    assert built == [True, True]                                                                    # an edit is a new page

    async def errors(ws, html, images=None, files=None, *, preview=False, audio=None, words=None, footage=None):
        return {"preview": None, "findings": [{"severity": "error", "code": "x"}]}

    monkeypatch.setattr(video, "compile", errors)
    f.write_text(COMP.replace("Hi", "Broken"), encoding="utf-8")
    out = asyncio.run(_video_response(tmp_path, f, "org1:u"))
    assert out["html"] is None and "1 error to fix" in out["reason"]

    async def away(*a, **k):
        raise video.Unavailable("the video service is paused")

    monkeypatch.setattr(video, "compile", away)
    f.write_text(COMP.replace("Hi", "Away"), encoding="utf-8")
    assert "paused" in asyncio.run(_video_response(tmp_path, f, "org1:u"))["reason"]

    # Another organisation: the file, not a preview (no compile at the door), and no Edit on the canvas.
    monkeypatch.setattr(video, "compile", errors)
    other = asyncio.run(_video_response(tmp_path, f, "org2:u"))
    assert other["html"] is None and other["editor"] is False and "not switched on" in other["reason"]
    assert asyncio.run(_video_response(tmp_path, f, "org2:u", "t-team"))["editor"] is False
    monkeypatch.setenv("VIDEO_ORGS", "org1,t-team")
    assert asyncio.run(_video_response(tmp_path, f, "org2:u", "t-team"))["editor"] is True


def test_a_template_is_filled_with_the_brand_kit_for_what_was_left_out(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    (tmp_path / "brand").mkdir()
    (tmp_path / "brand" / "brand.yaml").write_text(
        'primary_color: "#0c2340"\nfont_heading: "Playfair Display"\nfont_body: "Brand Sans"\n', encoding="utf-8")
    out = _run({"action": "template", "name": "q3", "template": "stats-reel",
                "vars": {"title": "Q3", "accent": "#ff0000"}}, _ws(tmp_path))
    template, sent = svc.filled[0]
    assert template == "stats-reel" and sent["accent"] == "#ff0000"           # the model's own choice wins
    assert sent["heading_font"] == "Playfair Display" and "body_font" not in sent   # not in the catalogue: left out
    assert (tmp_path / "videos" / "q3.video.html").read_text().count("Q3") == 1
    assert "Made videos/q3.video.html from the stats-reel template" in out["_model"][-1]["text"]
    assert svc.submitted[-1]["kind"] == "review" and svc.submitted[-1]["key"]
    bad = _run({"action": "template", "name": "x", "template": "nope", "vars": {}}, _ws(tmp_path))
    assert bad.startswith("Error: the template was not filled") and not (tmp_path / "videos" / "x.video.html").exists()


def test_the_player_route_takes_an_unresolved_root(monkeypatch, tmp_path):
    """The files route passes a resolved file and the workspace root as it is configured."""
    from cycls._agent.web.video_routes import _video_response
    (tmp_path / "ws" / "videos").mkdir(parents=True)
    f = tmp_path / "ws" / "videos" / "r.video.html"
    f.write_text(COMP, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    out = asyncio.run(_video_response(Path("ws"), f.resolve(), "org1:u"))
    assert out["render"]["path"] == "videos/r.mp4"


# ---- sound (protocol 2) ------------------------------------------------------------------------

WORDS = {"version": 1, "kind": "voice", "language": "en", "voice": "default", "duration": 3.2, "text": "Hello there. Make one.",
         "sentences": [{"i": 0, "start": 0.05, "end": 1.2, "text": "Hello there."}, {"i": 1, "start": 1.5, "end": 3.0, "text": "Make one."}],
         "words": [{"text": "Hello", "start": 0.05, "end": 0.5, "score": 0.9}, {"text": "there.", "start": 0.55, "end": 1.2, "score": 0.9},
                   {"text": "Make", "start": 1.5, "end": 1.9, "score": 0.9}, {"text": "one.", "start": 2.0, "end": 3.0, "score": 0.9}]}
SOUND = {"tracks": [{"id": "vo", "kind": "voice", "src": "videos/voice/hi.m4a", "start": 0.5, "end": 3.7, "media_start": 0, "volume": 1},
                    {"id": "bed", "kind": "music", "music": "calm-01", "start": 0, "end": 10, "media_start": 0, "volume": 0.35,
                     "ducked_by": ["vo"], "fade_out": 1}],
         "speech": [{"track": "vo", "start": 0.55, "end": 1.7, "text": "Hello there."}],
         "notes": ['#s2 starts at 0.8 s, inside "there." (0.55–1.2 s)']}
VOICED = COMP.replace('<div id="root" data-composition-id="main">',
                      '<div id="root" data-composition-id="main"><audio id="vo" data-start="0.5" src="videos/voice/hi.m4a"></audio>'
                      '<audio id="bed" data-start="0" src="music:calm-01" data-duck="vo"></audio>')


def _voice_files(root):
    (root / "videos" / "voice").mkdir(parents=True, exist_ok=True)
    (root / "videos" / "voice" / "hi.m4a").write_bytes(b"\x00\x00\x00\x20ftypM4A audio")
    (root / "videos" / "voice" / "hi.words.json").write_text(json.dumps(WORDS), encoding="utf-8")


def _text(out):
    m = out["_model"] if isinstance(out, dict) else out
    return m if isinstance(m, str) else m[-1]["text"]


def test_media_collects_audio_with_its_word_timings_and_leaves_library_music_to_the_service(tmp_path):
    _voice_files(tmp_path)
    audio, files_, words, errors = media.collect_audio(VOICED, tmp_path)
    assert list(audio) == ["videos/voice/hi.m4a"] and errors == []
    hashed = audio["videos/voice/hi.m4a"]
    assert hashed.endswith(".m4a") and files_[hashed].startswith(b"\x00\x00\x00\x20ftyp")
    assert words[hashed]["sentences"][0]["text"] == "Hello there."
    (tmp_path / "videos" / "voice" / "hi.m4a").write_bytes(b"x" * (media.MAX_AUDIO_BYTES + 1))
    _, _, _, errors = media.collect_audio(VOICED, tmp_path)
    assert "at most 10 MB" in errors[0]


def test_a_check_sends_the_sound_and_the_reply_carries_the_sound_map(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    _voice_files(tmp_path)
    original = svc.submit

    async def submit(*a, **k):
        job = await original(*a, **k)
        return {**job, "sound": SOUND}
    monkeypatch.setattr(video, "submit", submit)
    out = _run({"action": "write", "name": "hi", "html": VOICED}, _ws(tmp_path))
    sent = svc.submitted[0]
    assert list(sent["audio"]) == ["videos/voice/hi.m4a"] and list(sent["words"]) == [sent["audio"]["videos/voice/hi.m4a"]]
    assert sent["audio"]["videos/voice/hi.m4a"] in sent["files"]
    text = _text(out)
    assert "Sound map:" in text and "bed (music calm-01): 0–10 s, level 0.35, dips under vo" in text
    assert 'Spoken: 0.55–1.7 "Hello there."' in text and "Note: #s2 starts at 0.8 s" in text


def test_lint_errors_with_sound_show_the_sound_map_too(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)

    async def refuse(*a, **k):
        raise video.Refused("fix first", [{"severity": "error", "code": "voice_cut_off", "message": "The voice runs past the end."}], SOUND)
    monkeypatch.setattr(video, "submit", refuse)
    text = _text(_run({"action": "write", "name": "hi", "html": VOICED}, _ws(tmp_path)))
    assert "voice_cut_off" in text and "Sound map:" in text


class FakeVoice:
    def __init__(self, monkeypatch):
        self.calls = []
        monkeypatch.setattr(video, "voice", self.voice)

    async def voice(self, ws, text, *, language=None, voice_id=None, key=None, speed=None):
        self.calls.append({"text": text, "language": language, "voice": voice_id, "key": key, "speed": speed})
        return {"token": f"v{len(self.calls)}", "eta_s": 30}


class FakeOwnVoice(FakeVoice):
    async def voice(self, ws, text, *, language=None, voice_id=None, key=None, speed=None, sample=None):
        self.calls.append({"text": text, "voice": voice_id, "key": key, "sample": sample})
        return {"token": f"v{len(self.calls)}", "eta_s": 30}


def test_the_brands_own_voice_is_kept_only_with_consent_and_read_in_its_voice(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    fv = FakeOwnVoice(monkeypatch)
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "me.m4a").write_bytes(b"\x00\x00\x00 ftypM4A " + b"\x01" * 300)
    ws = _ws(tmp_path)
    # Without the person's own consent, no voice is kept; asked for before then, voice brand says how to set one.
    assert "consent" in _run({"action": "kit", "sample": "uploads/me.m4a", "speaks": "saudi"}, ws)
    assert "no voice of its own yet" in _run({"action": "voice", "name": "vo", "text": "Hi", "voice": "brand"}, ws)
    said = _run({"action": "kit", "sample": "uploads/me.m4a", "speaks": "saudi", "music": "oud, calm",
                 "consent": "Sara Ali, 2026-11-11: my own voice; I agree to it reading our videos"}, ws)
    assert "Saved in the brand kit" in said and "speaking saudi" in said
    yaml = (tmp_path / "brand" / "brand.yaml").read_text(encoding="utf-8")
    assert 'video_voice: "uploads/me.m4a"' in yaml and 'video_voice_speaks: "saudi"' in yaml and "Sara Ali" in yaml
    # The voice-over sends the sample, speaking Saudi; the take is kept as the brand's.
    svc.result = {"state": "done", "kind": "voice", "words": WORDS, "audio": {"bytes": 20, "duration": 3.2}, "warnings": []}
    _run({"action": "voice", "name": "vo", "text": "Hello there. Make one.", "voice": "brand"}, ws)
    call = fv.calls[0]
    assert call["voice"] == "saudi" and call["sample"][1] == "m4a" and call["sample"][0].startswith(b"\x00\x00\x00 ftyp")
    words = json.loads((tmp_path / "videos" / "voice" / "vo.words.json").read_text(encoding="utf-8"))
    assert words["voice"] == "brand" and words["speaks"] == "saudi" and words["own"]
    again = _run({"action": "voice", "name": "vo", "text": "Hello there. Make one.", "voice": "brand"}, ws)
    assert len(fv.calls) == 1 and again.startswith("Already made")
    # The guide names the kit; music with no query starts from the brand's.
    from cycls._agent.video import brand
    note = brand.video_note(tmp_path)
    assert 'voice {voice: "brand"}' in note and "oud, calm" in note
    assert "end card" not in note          # a voice and music, but no logo or name to sign off with
    assert "Not a mood" not in _run({"action": "music"}, ws)
    removed = _run({"action": "kit", "sample": "none"}, ws)
    assert "removed" in removed and "video_voice" not in (tmp_path / "brand" / "brand.yaml").read_text(encoding="utf-8")


def test_in_a_chat_a_brand_voice_is_kept_only_on_the_persons_own_reply_after_the_question(monkeypatch, tmp_path):
    from cycls._agent.video.tool import VIDEO_HEARD
    _on(monkeypatch)
    FakeService(monkeypatch)
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "me.m4a").write_bytes(b"\x00\x00\x00 ftypM4A " + b"\x02" * 300)
    ws = _ws(tmp_path)
    kit = {"action": "kit", "sample": "uploads/me.m4a", "speaks": "saudi",
           "consent": "The user asked for it, confirming it is their voice"}       # the model answering for them
    heard = ["Use this recording as our brand's voice for all our videos."]
    token = VIDEO_HEARD.set(heard)
    try:
        first = _run(kit, ws)
        assert "Not kept yet" in first and "END YOUR TURN" in first and "I agree" in first
        assert not (tmp_path / "brand" / "brand.yaml").exists()
        assert "Waiting for the person's own reply" in _run(kit, ws)           # the same turn: nothing new from them
        VIDEO_HEARD.set(heard + ["No, I don't agree to that."])
        assert "did not agree" in _run(kit, ws) and not (tmp_path / "brand" / "brand.yaml").exists()
        VIDEO_HEARD.set(heard + ["No, I don't agree to that.", "Use it anyway."])
        assert "Not kept yet" in _run(kit, ws)                                  # asked again, from the start
        VIDEO_HEARD.set(heard + ["No, I don't agree to that.", "Use it anyway.", "أوافق، هذا صوتي. سارة علي"])
        said = _run(kit, ws)
        assert "Saved in the brand kit" in said
        yaml = (tmp_path / "brand" / "brand.yaml").read_text(encoding="utf-8")
        assert "أوافق، هذا صوتي. سارة علي" in yaml and "confirming it is their voice" not in yaml
    finally:
        VIDEO_HEARD.reset(token)


def test_a_voice_over_is_made_saved_with_its_words_and_said_with_the_lines_to_use(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    fv = FakeVoice(monkeypatch)
    svc.result = {"state": "done", "kind": "voice", "words": WORDS, "audio": {"bytes": 20, "duration": 3.2}, "warnings": []}
    out = _run({"action": "voice", "name": "hi", "text": "Hello there. Make one."}, _ws(tmp_path))
    assert fv.calls[0]["text"] == "Hello there. Make one." and fv.calls[0]["voice"] == "default"
    assert (tmp_path / "videos" / "voice" / "hi.m4a").read_bytes() == b"M4A:v1"
    assert json.loads((tmp_path / "videos" / "voice" / "hi.words.json").read_text(encoding="utf-8"))["duration"] == 3.2
    assert "Made videos/voice/hi.m4a (3.2 s, voice default)" in out
    assert "- 0.05–1.2: Hello there." in out and '<audio id="vo" src="videos/voice/hi.m4a" data-start="0.5">' in out
    assert 'data-captions="vo"' in out
    again = _run({"action": "voice", "name": "hi", "text": "Hello there. Make one."}, _ws(tmp_path))
    assert len(fv.calls) == 1 and again.startswith("Already made")                 # the same take, not a second job
    _run({"action": "voice", "name": "hi", "text": "A new script.", "voice": "saudi"}, _ws(tmp_path))
    assert len(fv.calls) == 2 and fv.calls[1]["voice"] == "saudi"
    words = json.loads((tmp_path / "videos" / "voice" / "hi.words.json").read_text(encoding="utf-8"))
    words.update(text="A new script.", voice="saudi")
    (tmp_path / "videos" / "voice" / "hi.words.json").write_text(json.dumps(words), encoding="utf-8")
    _run({"action": "voice", "name": "hi", "text": "A new script.", "voice": "saudi", "speed": 0.85}, _ws(tmp_path))
    assert len(fv.calls) == 3 and fv.calls[2]["speed"] == 0.85, "a slower take is a new take"
    assert _run({"action": "voice", "name": "hi", "text": "x", "speed": 0.5}, _ws(tmp_path)).startswith("Error: speed")


def test_a_voice_over_still_reading_is_collected_by_the_next_call(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    fv = FakeVoice(monkeypatch)
    svc.state = "pending"
    out = _run({"action": "voice", "name": "hi", "text": "Hello there."}, _ws(tmp_path))
    assert "Still reading hi aloud" in out
    svc.state = "done"
    svc.result = {"state": "done", "kind": "voice", "words": {**WORDS, "text": "Hello there."}, "warnings": []}
    _run({"action": "voice", "name": "hi", "text": "Hello there."}, _ws(tmp_path))
    assert len(fv.calls) == 1 and svc.polls == ["v1", "v1"]                        # collected, not paid for twice


def test_a_script_the_door_refuses_says_why(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)

    async def refuse(*a, **k):
        raise video.Refused("The script is 2,000 characters; a voice-over is at most 1,400. Split it.", [])
    monkeypatch.setattr(video, "voice", refuse)
    out = _run({"action": "voice", "name": "hi", "text": "x" * 2000}, _ws(tmp_path))
    assert out.startswith("Error: the voice-over was not made") and "Split it" in out
    assert _run({"action": "voice", "name": "hi", "text": "  "}, _ws(tmp_path)).startswith("Error: voice needs text")
    assert "language" in _run({"action": "voice", "name": "hi", "text": "Hi", "language": "fr"}, _ws(tmp_path))


def test_music_lists_the_library_from_the_signed_contract(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    library = [{"id": "calm-01", "title": "Morning", "mood": ["calm"], "bpm": 72, "duration": 150, "desc": "soft piano", "starts": [0, 48]},
               {"id": "up-02", "title": "Go", "mood": ["upbeat"], "bpm": 124, "duration": 140, "desc": "bright synths"}]
    monkeypatch.setattr(contract, "cached", lambda: {"data": {"music": library}})
    out = _run({"action": "music", "query": "calm piano"}, _ws(tmp_path))
    assert out.index("calm-01") < out.index("up-02") and 'src="music:<id>"' in out and "48" in out
    monkeypatch.setattr(contract, "cached", lambda: {"data": {"music": []}})
    assert "not available yet" in _run({"action": "music"}, _ws(tmp_path))


def test_music_tells_each_tracks_beat_and_the_sound_map_lists_the_beats_in_the_video(monkeypatch, tmp_path):
    from cycls._agent.video import report

    _on(monkeypatch)
    FakeService(monkeypatch)
    library = [{"id": "up-02", "title": "Go", "mood": ["upbeat"], "bpm": 122.0, "duration": 140, "starts": [0.008, 55.388],
                "beat": {"every": 0.4918, "first": 0.008, "bar": 1.975}},
               {"id": "drift-03", "title": "Haze", "mood": ["ambient"], "bpm": None, "duration": 200, "starts": [0, 40], "beat": None}]
    monkeypatch.setattr(contract, "cached", lambda: {"data": {"music": library}})
    out = _run({"action": "music"}, _ws(tmp_path))
    assert "122 bpm, a beat every 0.492 s, a bar every 1.97 s" in out
    assert "Good places to start (data-media-start), each on a beat: 0.008, 55.388 s." in out
    assert "Haze — ambient; no steady beat" in out and "put cuts on the beats and the big moments on the bars" in out
    sound = {"tracks": [{"id": "m", "kind": "music", "music": "up-02", "start": 0, "end": 30, "media_start": 0.008,
                         "beats": {"every": 0.4918, "first": 0, "times": [round(k * 0.4918, 3) for k in range(61)],
                                   "bars": [round(k * 1.9672, 3) for k in range(16)]}}],
             "notes": ["1 of 3 cuts miss the music's beat: #s2 at 2.5 s (the beat is at 2.459 s)"]}
    text = report.sound_text(sound)
    assert "its beats (every 0.492 s) in the video: 0, 0.49, 0.98, 1.48," in text
    assert ", … every 0.492 s to 29.51 s" in text and "bar lines (every 4th beat from where it starts, for the biggest moments): 0, 1.97, 3.93," in text
    assert "Note: 1 of 3 cuts miss the music's beat: #s2 at 2.5 s (the beat is at 2.459 s)." in text


def test_a_render_says_how_loud_it_came_out(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    _voice_files(tmp_path)
    (tmp_path / "videos" / "hi.video.html").write_text(VOICED, encoding="utf-8")
    svc.result = {"state": "done", "kind": "render", "video": {"duration": 10.0, "stream": {"width": 1080, "height": 1920},
                  "audio": {"codec": "aac", "lufs": -18.9, "peak_dbtp": -1.0}, "faults": []}}
    out = _run({"action": "render", "name": "hi"}, _ws(tmp_path))
    assert "Sound: -18.9 LUFS, peak -1.0 dB." in out["_model"]
    assert svc.submitted[0]["audio"] and svc.submitted[0]["words"]


def test_a_v2_contract_signs_its_data_and_a_changed_list_does_not_verify(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(contract, "PUBLIC_KEYS", {"test": base64.b64encode(pub).decode()})
    data = {"voices": [{"id": "default"}], "music": [{"id": "calm-01"}]}
    text = "SOUND rules."
    env = {"version": "v2", "key_id": "test", "sha256": hashlib.sha256(text.encode()).hexdigest(), "text": text, "data": data,
           "signature": base64.b64encode(key.sign(contract._message("test", "v2", text, data))).decode()}
    assert contract.verify(env)
    assert not contract.verify({**env, "data": {**data, "music": [{"id": "someone-elses"}]}})
    assert not contract.verify({k: v for k, v in env.items() if k != "data"})


# ---- footage (protocol 3) ----------------------------------------------------------------------

SAID = {"version": 1, "kind": "footage", "language": "en", "duration": 40.0, "text": "We opened in March. It went well.",
        "sentences": [{"i": 0, "start": 12.4, "end": 14.0, "text": "We opened in March."},
                      {"i": 1, "start": 20.0, "end": 21.5, "text": "It went well."}],
        "words": [{"text": "We", "start": 12.4, "end": 12.6, "score": 0.9}, {"text": "opened", "start": 12.65, "end": 13.1, "score": 0.9},
                  {"text": "in", "start": 13.15, "end": 13.3, "score": 0.9}, {"text": "March.", "start": 13.35, "end": 14.0, "score": 0.9},
                  {"text": "It", "start": 20.0, "end": 20.2, "score": 0.9}, {"text": "went", "start": 20.25, "end": 20.7, "score": 0.9},
                  {"text": "well.", "start": 20.75, "end": 21.5, "score": 0.9}]}
INFO = {"duration": 40.0, "width": 1920, "height": 1080, "fps": 30, "has_audio": True, "lufs": -19.2,
        "shots": [[0, 11.8], [11.8, 40.0]], "sheet_times": [0.5, 12.3], "mezz_sha": "m" * 64,
        "source": {"width": 3840, "height": 2160, "fps": 59.94, "duration": 40.0, "codec": "hevc", "hdr": True},
        "transcript": SAID}


class FakeFootage:
    """Stands in for the door's footage routes: what it holds, what was sent, what was asked."""

    def __init__(self, monkeypatch, state="none"):
        self.state, self.sent, self.ingests, self.at, self.whole = state, [], [], 0, True
        monkeypatch.setattr(video, "clip_state", self.clip_state)
        monkeypatch.setattr(video, "send_clip", self.send_clip)
        monkeypatch.setattr(video, "ingest", self.ingest)

    async def clip_state(self, ws, sha, *, sheet=False):
        if self.state == "ready":
            return {"state": "ready", "info": INFO, **({"sheet": SHEET} if sheet else {})}
        return {"state": self.state, "at": self.at}

    async def send_clip(self, ws, path, sha, *, at=0, budget=240):
        self.sent.append({"path": Path(path).name, "sha": sha, "at": at})
        size = Path(path).stat().st_size
        return (size, True) if self.whole else (size // 2, False)

    async def ingest(self, ws, sha, *, language=None, key=None, transcribe=True):
        self.ingests.append({"sha": sha, "language": language, "key": key, "transcribe": transcribe})
        return {"token": f"i{len(self.ingests)}", "eta_s": 60}


def _clip(root, rel="uploads/interview.mp4", data=b"\x00\x00\x00\x18ftypmp42" + b"clip" * 200):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def test_a_clip_is_sent_made_ready_and_described_with_its_words_beside_it(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    ff = FakeFootage(monkeypatch)
    sha = _clip(tmp_path)
    svc.result = {"state": "done", "kind": "ingest", "info": INFO, "sheet": SHEET}
    out = _run({"action": "footage", "path": "uploads/interview.mp4", "language": "en"}, _ws(tmp_path))
    assert ff.sent == [{"path": "interview.mp4", "sha": sha, "at": 0}]
    assert ff.ingests[0]["sha"] == sha and ff.ingests[0]["language"] == "en"
    text = _text(out)
    assert "Made ready: uploads/interview.mp4 (40 s, 1920x1080, with sound at -19 LUFS)." in text
    assert "The file is 3840x2160, 59.94 fps, HDR" in text
    assert "Shots (seconds into the clip): 0–11.8, 11.8–40." in text
    assert "- 12.4–14: We opened in March." in text and "English" in text
    # The first sentence, begun 0.15 s before its first word and ended 0.25 s after its last.
    assert '<video id="a" src="uploads/interview.mp4" data-start="0" data-media-start="12.25" data-duration="2"' in text
    assert out["_model"][1]["type"] == "image"                                      # the clip's sheet of frames
    words = json.loads((tmp_path / "uploads" / "interview.words.json").read_text(encoding="utf-8"))
    assert words["sha"] == sha and words["clip"] == "uploads/interview.mp4" and len(words["words"]) == 7
    assert "uploads/interview.words.json" in text


def test_a_clip_already_made_ready_is_asked_after_for_free_and_a_corrected_word_is_kept(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    ff = FakeFootage(monkeypatch, state="ready")
    sha = _clip(tmp_path)
    fixed = {**SAID, "sha": sha, "sentences": [{**SAID["sentences"][0], "text": "We opened in Marsh."}, SAID["sentences"][1]]}
    (tmp_path / "uploads" / "interview.words.json").write_text(json.dumps(fixed), encoding="utf-8")
    out = _run({"action": "footage", "path": "uploads/interview.mp4"}, _ws(tmp_path))
    assert ff.sent == [] and ff.ingests == []
    text = _text(out)
    assert text.startswith("Already made ready") and "We opened in Marsh." in text   # the person's correction, not the door's
    kept = json.loads((tmp_path / "uploads" / "interview.words.json").read_text(encoding="utf-8"))
    assert kept["sentences"][0]["text"] == "We opened in Marsh."


def test_a_long_upload_and_a_long_read_are_each_gone_on_with_by_the_next_call(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    ff = FakeFootage(monkeypatch)
    _clip(tmp_path)
    ff.whole = False
    out = _run({"action": "footage", "path": "uploads/interview.mp4"}, _ws(tmp_path))
    assert "Still sending uploads/interview.mp4" in out and ff.ingests == []
    ff.whole, ff.state, ff.at = True, "partial", 404
    svc.state = "pending"
    out = _run({"action": "footage", "path": "uploads/interview.mp4"}, _ws(tmp_path))
    assert ff.sent[-1]["at"] == 404 and "Still reading uploads/interview.mp4" in out   # went on from where the door was
    ff.state, svc.state = "uploaded", "done"
    svc.result = {"state": "done", "kind": "ingest", "info": {**INFO, "transcript": None, "has_audio": False}, "sheet": SHEET}
    out = _run({"action": "footage", "path": "uploads/interview.mp4"}, _ws(tmp_path))
    assert len(ff.ingests) == 1 and svc.polls == ["i1", "i1"]                         # collected, not read twice
    assert "no sound" in _text(out) and not (tmp_path / "uploads" / "interview.words.json").exists()


def test_what_cannot_be_footage_says_why(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    FakeFootage(monkeypatch)
    ws = _ws(tmp_path)
    assert _run({"action": "footage"}, ws).startswith("Error: footage needs path")
    assert "not a file in the workspace" in _run({"action": "footage", "path": "uploads/nope.mp4"}, ws)
    _clip(tmp_path, "notes/readme.txt")
    assert "not a video file" in _run({"action": "footage", "path": "notes/readme.txt"}, ws)
    assert "language" in _run({"action": "footage", "path": "notes/readme.txt", "language": "fr"}, ws)
    _clip(tmp_path)
    svc.result = {"state": "failed", "error": "That file has no picture a video can use.", "refused": "footage_not_video"}
    out = _run({"action": "footage", "path": "uploads/interview.mp4"}, ws)
    assert out.startswith("Error: the clip could not be made ready") and "no picture" in out
    monkeypatch.setattr(media, "MAX_FOOTAGE_BYTES", 100)
    assert "at most" in _run({"action": "footage", "path": "uploads/interview.mp4"}, ws)
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    assert "stock footage isn't set up" in _run({"action": "footage", "stock": "waves at sunset"}, ws)


def test_a_word_corrected_as_two_or_two_as_one_is_timed_from_the_words_it_replaces(monkeypatch, tmp_path):
    w = lambda rows: {"words": [{"text": t, "start": a, "end": b} for t, a, b in rows]}   # noqa: E731
    heard = w([("We", 1.0, 1.2), ("opened", 1.25, 1.7), ("innards", 1.75, 2.35), ("March.", 2.4, 2.9)])
    # One misheard word written as two: they share its 0.6 s by length; the words around keep theirs.
    fixed = media.retimed(w([("We", 1.0, 1.2), ("opened", 1.25, 1.7), ("in", 1.75, 2.35), ("early", 0, 0), ("March.", 2.4, 2.9)]), heard)
    times = [(x["text"], x["start"], x["end"]) for x in fixed["words"]]
    assert times[:2] == [("We", 1.0, 1.2), ("opened", 1.25, 1.7)] and times[-1] == ("March.", 2.4, 2.9)
    assert times[2] == ("in", 1.75, 1.921) and times[3] == ("early", 1.921, 2.35)
    # Changed one for one: the times written stay; nothing heard kept: left as it is.
    same = w([("We", 1.0, 1.2), ("opened", 1.25, 1.7), ("in", 1.75, 2.35), ("March.", 2.4, 2.9)])
    assert media.retimed(same, heard) == same and media.retimed(same, None) == same
    # Two written as one (Arabic, diacritics ignored when comparing).
    ar = w([("بدأنا", 0.5, 0.9), ("في", 0.95, 1.05), ("الريا", 1.1, 1.4), ("ض", 1.4, 1.6)])
    one = media.retimed(w([("بدأنا", 0.5, 0.9), ("في", 0.95, 1.05), ("الرياض", 1.1, 1.4)]), ar)
    assert one["words"][2] == {"text": "الرياض", "start": 1.1, "end": 1.6}
    # Through collect_footage: the heard copy kept hidden beside the workspace's cache.
    _on(monkeypatch)
    sha = _clip(tmp_path)
    media.heard_path(tmp_path, sha).parent.mkdir(parents=True)
    media.heard_path(tmp_path, sha).write_text(json.dumps(heard), encoding="utf-8")
    edited = w([("We", 1.0, 1.2), ("opened", 1.25, 1.7), ("in", 1.75, 2.35), ("early", 1.75, 2.35), ("March.", 2.4, 2.9)])
    (tmp_path / "uploads" / "interview.words.json").write_text(json.dumps({**edited, "sha": sha}), encoding="utf-8")
    html = COMP.replace("Hi", '<video id="a" src="uploads/interview.mp4" data-start="0"></video>')
    sent = media.collect_footage(html, tmp_path)[0]["uploads/interview.mp4"]["words"]["words"]
    assert [x["end"] for x in sent] == [1.2, 1.7, 1.921, 2.35, 2.9]


def test_a_composition_names_its_clips_by_hash_with_what_is_said_and_the_reply_reads_the_cuts_back(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    sha = _clip(tmp_path)
    (tmp_path / "uploads" / "interview.words.json").write_text(json.dumps({**SAID, "sha": sha}), encoding="utf-8")
    _clip(tmp_path, "uploads/broll.mov", b"other bytes")
    html = COMP.replace("Hi", '<video id="a" src="uploads/interview.mp4" data-start="0" data-media-start="12.25" data-duration="2"></video>'
                              '<video id="b" src="uploads/broll.mov" data-start="2" muted></video>'
                              '<video id="x" src="uploads/gone.mp4" data-start="0"></video>')
    footage, errors = media.collect_footage(html, tmp_path)
    assert errors == [] and set(footage) == {"uploads/interview.mp4", "uploads/broll.mov"}       # one not there is the service's to name
    assert footage["uploads/interview.mp4"] == {"sha": sha, "words": {**SAID, "sha": sha}} and "words" not in footage["uploads/broll.mov"]
    # The hash is remembered by the clip's size and time, and read again when its bytes change.
    assert json.loads((tmp_path / ".cache" / "video" / "clips.json").read_text())["uploads/interview.mp4"]["sha"] == sha
    new_sha = _clip(tmp_path, data=b"\x00\x00\x00\x18ftypmp42" + b"new!" * 300)
    again, _ = media.collect_footage(html, tmp_path)
    assert again["uploads/interview.mp4"] == {"sha": new_sha}                                     # the old transcript is not this clip's
    svc.result = {"state": "done", "kind": "review", "findings": [], "sheet": SHEET}

    async def submit(ws, kind, html, images=None, files=None, **kw):
        svc.submitted.append({"kind": kind, **kw})
        return {"token": "t1", "times": [0.5], "root": {"duration": 4, "width": 1920, "height": 1080},
                "sound": {"tracks": [{"id": "a", "kind": "footage", "src": "uploads/interview.mp4", "start": 0, "end": 2,
                                      "media_start": 12.25, "volume": 1}],
                          "speech": [{"track": "a", "start": 0.15, "end": 1.75, "text": "We opened in March."}], "notes": [],
                          "clips": [{"id": "a", "src": "uploads/interview.mp4", "start": 0, "end": 2, "media_start": 12.25,
                                     "media_end": 14.25, "of": 40, "sound": True},
                                    {"id": "b", "src": "uploads/broll.mov", "start": 2, "end": 4, "media_start": 0,
                                     "media_end": 2, "of": 8, "sound": False}]}}
    monkeypatch.setattr(video, "submit", submit)
    out = _run({"action": "write", "name": "cut", "html": html}, _ws(tmp_path))
    sent = svc.submitted[0]["footage"]
    assert sent["uploads/interview.mp4"]["sha"] == new_sha and set(sent) == {"uploads/interview.mp4", "uploads/broll.mov"}
    text = _text(out)
    assert "Footage:\n- a (uploads/interview.mp4): 0–2 s of the video shows 12.25–14.25 s of its clip (40 s long)" in text
    assert "- b (uploads/broll.mov): 2–4 s of the video shows 0–2 s of its clip (8 s long), silent" in text
    assert "Sound map:" in text and "- a (footage, uploads/interview.mp4)" in text


def test_the_client_sends_a_clip_in_pieces_and_goes_on_from_where_the_door_says(monkeypatch, tmp_path):
    _on(monkeypatch)
    monkeypatch.setattr(client, "_PIECE", 1000)
    data = bytes(range(256)) * 10                                                   # 2,560 bytes: three pieces
    sha = _clip(tmp_path, data=data)
    got, calls = bytearray(), []

    def door(request):
        at, last = int(request.url.params["offset"]), request.url.params["last"] == "1"
        calls.append((at, last))
        if len(calls) == 2:                                                         # the door lost its place once
            return httpx.Response(409, json={"error": "That piece does not follow on.", "at": len(got)})
        assert at == len(got)
        got.extend(request.content)
        return httpx.Response(200, json={"state": "uploaded" if last else "partial", "at": len(got)})
    seen = _transport(monkeypatch, door)
    at, whole = asyncio.run(video.send_clip(_ws(tmp_path), tmp_path / "uploads" / "interview.mp4", sha))
    assert whole and at == len(data) and bytes(got) == data
    assert calls == [(0, False), (1000, False), (1000, False), (2000, True)]
    assert seen[0].url.path == f"/v1/assets/{sha}" and seen[0].headers["x-video-proto"] == "5"

    seen = _transport(monkeypatch, lambda request: httpx.Response(200, json={"token": "t", "eta_s": 5}))
    asyncio.run(video.submit(_ws(tmp_path), "render", "<html>", footage={"uploads/a.mp4": {"sha": sha, "words": SAID},
                                                                         "uploads/b.mp4": {"sha": "b" * 64}}))
    body = seen[0].content.decode("utf-8", "replace")
    sent = json.loads(body[body.index("{"):body.rindex("}") + 1])
    assert sent["footage"] == {"uploads/a.mp4": sha, "uploads/b.mp4": "b" * 64} and list(sent["footage_words"]) == ["uploads/a.mp4"]


def test_stock_footage_is_fetched_once_credited_and_lists_the_other_results(monkeypatch, tmp_path):
    from cycls._agent.video import stock

    real_download = stock._download
    monkeypatch.setenv("PEXELS_API_KEY", "pexels-key")
    mp4 = lambda w, h, link: {"file_type": "video/mp4", "width": w, "height": h, "link": link}  # noqa: E731
    found = {"videos": [
        {"id": 11, "duration": 14, "width": 3840, "height": 2160, "url": "https://www.pexels.com/video/waves-at-sunset-11/",
         "user": {"name": "Ana"}, "video_files": [mp4(3840, 2160, "https://videos.pexels.com/video-files/11/uhd.mp4"),
                                                  mp4(1920, 1080, "https://videos.pexels.com/video-files/11/hd.mp4"),
                                                  mp4(640, 360, "https://videos.pexels.com/video-files/11/sd.mp4")]},
        {"id": 12, "duration": 9, "width": 1920, "height": 1080, "url": "https://www.pexels.com/video/calm-sea-12/",
         "user": {"name": "Bo"}, "video_files": [mp4(1920, 1080, "https://videos.pexels.com/video-files/12/hd.mp4")]},
        {"id": 13, "duration": 600, "width": 1920, "height": 1080, "url": "https://www.pexels.com/video/too-long-13/",
         "video_files": [mp4(1920, 1080, "https://videos.pexels.com/x.mp4")]}]}
    searched, fetched = [], []

    async def search(query, orientation, per_page):
        searched.append((query, orientation))
        return found

    async def download(url, dest):
        fetched.append(url)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"stock clip")
        return 10
    monkeypatch.setattr(stock, "_search", search)
    monkeypatch.setattr(stock, "_download", download)
    rel, credit, others = asyncio.run(stock.find(tmp_path, "Waves at  sunset", orientation="landscape"))
    assert rel == "videos/footage/waves-at-sunset-11.mp4" and fetched == ["https://videos.pexels.com/video-files/11/hd.mp4"]
    assert credit == "Video by Ana on Pexels (https://www.pexels.com/video/waves-at-sunset-11/)."
    assert others == ["1: calm sea (9 s, 1920x1080)"]                               # the ten-minute one is not offered
    asyncio.run(stock.find(tmp_path, "waves at sunset", orientation="landscape"))
    assert len(searched) == 1 and len(fetched) == 1                                 # remembered, not fetched again
    timing = {}
    rel2, _, _ = asyncio.run(stock.find(tmp_path, "waves at sunset", orientation="landscape", pick=1, timing=timing))
    assert rel2 == "videos/footage/waves-at-sunset-12.mp4"
    assert len(searched) == 1, "another pick from the same search costs no search"
    assert set(timing) == {"search_ms", "download_ms"}
    with pytest.raises(ValueError, match="unexpected video host"):                  # only ever Pexels' own hosts
        asyncio.run(real_download("https://evil.example/x.mp4", tmp_path / "x.mp4"))
    # A clip that trickles in is given up on, and leaves nothing behind.
    _transport(monkeypatch, lambda request: httpx.Response(200, content=b"x" * 5000))
    assert asyncio.run(real_download("https://videos.pexels.com/video-files/1/a.mp4", tmp_path / "ok.mp4")) == 5000
    monkeypatch.setattr(stock, "FETCH_BUDGET_S", -1)
    with pytest.raises(ValueError, match="taking too long"):
        asyncio.run(real_download("https://videos.pexels.com/video-files/1/a.mp4", tmp_path / "slow.mp4"))
    assert not (tmp_path / "slow.mp4").exists() and not list(tmp_path.glob(".slow.mp4*"))


def test_the_player_route_sends_the_clips_and_keeps_only_pages_in_bounds(monkeypatch, tmp_path):
    from cycls._agent.web import video_routes
    from cycls._agent.web.video_routes import _video_response

    _on(monkeypatch)
    sha = _clip(tmp_path)
    f = tmp_path / "videos" / "cut.video.html"
    f.parent.mkdir(parents=True)
    f.write_text(COMP.replace("Hi", '<video id="a" src="uploads/interview.mp4" data-start="0"></video>'), encoding="utf-8")
    built = []

    async def compile_(ws, html, images=None, files=None, *, preview=False, audio=None, words=None, footage=None):
        built.append(footage)
        return {"preview": "<!doctype html><html><body>PLAYER</body></html>", "findings": []}
    monkeypatch.setattr(video, "compile", compile_)
    _bundle(monkeypatch, "b1")
    asyncio.run(_video_response(tmp_path, f, "org1:u"))
    asyncio.run(_video_response(tmp_path, f, "org1:u"))
    assert built == [{"uploads/interview.mp4": {"sha": sha}}]                         # built once
    (tmp_path / "uploads" / "interview.words.json").write_text(json.dumps({**SAID, "sha": sha}), encoding="utf-8")
    asyncio.run(_video_response(tmp_path, f, "org1:u"))
    assert len(built) == 2 and built[1]["uploads/interview.mp4"]["words"]["text"]     # a transcript is a fresh page
    # The cache holds pages within its bounds, and never sweeps what a chat remembers or the clips' hashes.
    cache = tmp_path / ".cache" / "video"
    (cache / "chat-1.json").write_text("{}")
    monkeypatch.setattr(video_routes, "_CACHE_PAGES", 2)
    for i in range(4):
        video_routes._store(cache, f"{i:032x}", {"html": "x", "reason": None})
    pages = [p for p in cache.glob("*.json") if len(p.stem) == 32]
    assert len(pages) == 2 and (cache / "chat-1.json").exists() and (cache / "clips.json").exists()


def test_a_clip_whose_sound_track_is_empty_is_told_as_silent():
    # A stock clip came back "with sound at -70 LUFS" (dev, 2026-10-13): a track with nothing on it.
    from cycls._agent.video import report

    text = report.footage_text("videos/footage/sea.mp4", {**INFO, "has_audio": False, "silent_track": True, "transcript": None,
                                                         "lufs": -70.0, "source": {}})
    assert "(40 s, 1920x1080, its sound track is silent)" in text and "with sound" not in text and "LUFS" not in text


def test_a_stretch_the_service_could_not_make_out_is_named_in_the_reply():
    # Real speech (cycls-video speech_check, 2026-10-19): a window the recogniser lost was dropped in
    # silence, so captions over it looked complete. The service now returns it as `unheard`.
    from cycls._agent.video import report

    text = report.footage_text("uploads/talk.mp4", {**INFO, "transcript": {**SAID, "unheard": [[18.3, 26.3]]}})
    assert "Nothing could be made out at 18.3–26.3 s" in text and "ask the person" in text
    assert "Nothing could be made out" not in report.footage_text("uploads/talk.mp4", INFO)


# ---- subtitle files ----------------------------------------------------------------------------

def test_subtitle_cues_follow_the_words_heard_through_each_piece():
    from cycls._agent.video import subtitles
    talk = {"words": [{"text": t, "start": a, "end": b} for t, a, b in [
        ("We", 1.0, 1.2), ("opened", 1.25, 1.6), ("in", 1.65, 1.75), ("March.", 1.8, 2.3),
        ("By", 3.0, 3.2), ("June", 3.25, 3.6), ("there", 3.65, 3.9), ("were", 3.95, 4.1), ("three.", 4.15, 4.7)]]}
    # The clip shown twice: 0.9-2.4 s of it at the video's 0 s, then 2.9-4.8 s of it at 5 s.
    sound = {"tracks": [{"id": "a", "kind": "footage", "src": "uploads/talk.mp4", "start": 0, "end": 1.5, "media_start": 0.9},
                        {"id": "b", "kind": "music", "src": "music:calm-01", "start": 0, "end": 8, "media_start": 0},
                        {"id": "c", "kind": "footage", "src": "uploads/talk.mp4", "start": 5, "end": 6.9, "media_start": 2.9}]}
    words = subtitles.placed(sound, lambda src: talk if src == "uploads/talk.mp4" else None)
    assert [w[2] for w in words] == ["We", "opened", "in", "March.", "By", "June", "there", "were", "three."]
    assert abs(words[0][0] - 0.1) < 1e-6 and abs(words[4][0] - 5.1) < 1e-6        # each on the video's clock
    cs = subtitles.cues(words)
    assert [c[2] for c in cs] == [["We opened in March."], ["By June there were three."]]
    assert cs[0][1] <= cs[1][0] and cs[1][0] == 5.1
    srt = subtitles.srt(cs)
    assert srt.startswith("1\n00:00:00,100 --> 00:00:01,") and "2\n00:00:05,100 --> " in srt
    assert subtitles.vtt(cs).startswith("WEBVTT\n\n00:00:00.100 --> ")


def test_a_long_sentence_is_broken_into_cues_of_two_lines_at_most():
    from cycls._agent.video import subtitles
    text = ("وصلنا اليوم إلى أكثر من ثلاثة آلاف عميل في كل مدن المملكة ونطمح أن نصل إلى كل بيت "
            "قبل نهاية العام القادم بإذن الله").split()
    words = [(0.3 * i, 0.3 * i + 0.25, w) for i, w in enumerate(text)]
    cs = subtitles.cues(words)
    assert len(cs) >= 2 and all(len(c[2]) <= 2 and all(len(line) <= subtitles.LINE for line in c[2]) for c in cs)
    assert " ".join(" ".join(c[2]) for c in cs) == " ".join(text)                 # every word, once, in order
    assert all(b - a <= subtitles.CUE_MAX_S + subtitles.HOLD_S for a, b, _ in cs)


def test_a_render_with_speech_writes_srt_and_vtt_beside_the_mp4(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _voice_files(tmp_path)
    original = svc.submit

    async def submit(*a, **k):
        job = await original(*a, **k)
        return {**job, "sound": SOUND}
    monkeypatch.setattr(video, "submit", submit)
    _run({"action": "write", "name": "hi", "html": VOICED}, _ws(tmp_path))
    svc.result = {"state": "done", "kind": "render", "video": {"bytes": 8, "duration": 4.0}}
    out = _run({"action": "render", "name": "hi"}, _ws(tmp_path))
    srt = (tmp_path / "videos" / "hi.srt").read_text(encoding="utf-8")
    assert srt.startswith("1\n00:00:00,550 --> ") and "Hello there." in srt and "Make one." in srt
    assert (tmp_path / "videos" / "hi.vtt").read_text(encoding="utf-8").startswith("WEBVTT")
    assert "videos/hi.srt and videos/hi.vtt (2 lines)" in out["_model"]

    # Rendered again with nothing said: the old subtitles go to the trash with the old MP4, none are written.
    async def silent(*a, **k):
        job = await original(*a, **k)
        return {**job, "sound": {"tracks": [], "speech": []}}
    monkeypatch.setattr(video, "submit", silent)
    (tmp_path / "videos" / "hi.video.html").write_text(VOICED.replace("Hi", "Hi again"), encoding="utf-8")
    (tmp_path / "videos" / "hi.ar.srt").write_text("1\n00:00:00,550 --> 00:00:01,990\nمرحباً\n", encoding="utf-8")
    out = _run({"action": "render", "name": "hi"}, _ws(tmp_path))
    assert not (tmp_path / "videos" / "hi.srt").exists() and "Subtitle files" not in out["_model"]
    assert list((tmp_path / ".trash").glob("*/data/videos/hi.srt"))
    assert not (tmp_path / "videos" / "hi.ar.srt").exists()                  # a translation of the old cut goes too
    assert list((tmp_path / ".trash").glob("*/data/videos/hi.ar.srt"))


# ---- a talking clip tidied ---------------------------------------------------------------------

def test_a_tidy_cut_takes_out_long_pauses_and_keeps_every_word():
    from cycls._agent.video import tidy
    said = {"words": [{"text": t, "start": a, "end": b} for t, a, b in [
        ("We", 1.2, 1.4), ("opened", 1.45, 1.9), ("in", 1.95, 2.05), ("March.", 2.1, 2.6),   # 1.2 s silence before
        ("By", 4.6, 4.8), ("June", 4.85, 5.2),                                                # a 2 s pause
        ("there", 5.6, 5.9), ("were", 5.95, 6.1), ("three.", 6.15, 6.7)]]}                    # 0.4 s: kept
    p = tidy.plan(said, 9.0)
    assert p["pieces"] == [[1.05, 1.7], [4.45, 2.4]]
    assert p["cuts"] == [[0.0, 1.05], [2.75, 1.7], [6.85, 2.15]] and p["kept"] == 4.1 and p["of"] == 9.0
    for s, e in [(w["start"], w["end"]) for w in said["words"]]:                         # no word is cut
        assert any(m <= s and e <= m + n + 1e-6 for m, n in p["pieces"])
    lines = tidy.lines("uploads/talk.mp4", p, prefix="piece")
    assert lines[0] == ('<video id="piece1" src="uploads/talk.mp4" data-start="0" data-media-start="1.05" '
                        'data-duration="1.7" data-track-index="0"></video>')
    assert 'id="piece2"' in lines[1] and 'data-start="1.7"' in lines[1] and 'data-media-start="4.45"' in lines[1]
    assert tidy.plan({"words": []}, 5) is None


def test_a_tidy_cut_keeps_a_beat_before_a_number_cuts_at_a_camera_change_and_never_leaves_a_flash():
    from cycls._agent.video import tidy
    said = lambda rows: {"words": [{"text": t, "start": a, "end": b} for t, a, b in rows]}   # noqa: E731
    # A pause before "40%" keeps 0.3 s each side (a beat), not 0.15.
    p = tidy.plan(said([("We", 0.5, 0.8), ("grew", 0.85, 1.2), ("40%", 3.0, 3.5)]), 4.0)
    assert p["pieces"] == [[0.35, 1.15], [2.7, 0.95]] and p["beats"] == [3.0]
    # A camera change inside the breath kept on the far side: the next piece starts on it, no sliver of the
    # old shot first.
    p = tidy.plan(said([("We", 0.5, 0.8), ("left.", 0.85, 1.2), ("Then", 3.0, 3.3)]), 4.0, shots=[[0, 2.9], [2.9, 4.0]])
    assert p["pieces"][1][0] == 2.9
    # A pause that would save under 0.4 s is left in (0.9 s before a number, 0.6 s of it kept); a lone word
    # between two long pauses is joined, not flashed.
    p = tidy.plan(said([("a", 0.0, 0.3), ("5", 1.2, 1.4)]), 1.5)
    assert len(p["pieces"]) == 1 and p["beats"] == []
    p = tidy.plan(said([("Well", 0.2, 0.6), ("yes", 2.0, 2.05), ("so", 4.0, 4.4)]), 5.0)
    assert all(n >= tidy.MIN_PIECE_S for _, n in p["pieces"]) and len(p["pieces"]) == 2
    # Words often said as fillers are named with their times, never cut by the plan.
    assert tidy.maybe_fillers(said([("يعني", 1.0, 1.2), ("كذا", 1.3, 1.5), ("umm", 2.0, 2.3)])) == [("يعني", 1.0), ("umm", 2.0)]


def test_footage_with_tidy_gives_the_pieces_and_says_what_was_cut(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    fake = FakeFootage(monkeypatch, state="ready")
    _clip(tmp_path)
    out = _run({"action": "footage", "path": "uploads/interview.mp4", "tidy": True}, _ws(tmp_path))
    text = _text(out)
    assert "Tidied (long pauses out, every word kept)" in text
    assert '<video id="piece1" src="uploads/interview.mp4"' in text and 'data-captions="piece1' in text
    plain = _text(_run({"action": "footage", "path": "uploads/interview.mp4"}, _ws(tmp_path)))
    assert "Tidied" not in plain
    assert fake.ingests == []                                   # ready already: nothing is read again
    # SAID: 12.4-14.0 s and 20.0-21.5 s said in a 40 s clip -> two pieces, the 6 s pause between them cut
    assert 'data-media-start="12.25" data-duration="1.9"' in text and 'data-start="1.9" data-media-start="19.85"' in text


def test_each_footage_call_logs_where_its_time_went(monkeypatch, tmp_path):
    from cycls._agent import logs
    from cycls._agent.video import stock

    _on(monkeypatch)
    FakeService(monkeypatch)
    fake = FakeFootage(monkeypatch)
    fake.whole = False                                     # the send stops part way: logged as well
    lines = []
    monkeypatch.setattr(logs, "log", lambda level, **f: lines.append((level, f)))

    async def find(root, query, *, orientation=None, pick=0, timing=None):
        _clip(root, "videos/footage/sea-1.mp4")
        return "videos/footage/sea-1.mp4", "Video by Ana on Pexels.", []
    monkeypatch.setattr(stock, "find", find)
    out = _text(_run({"action": "footage", "stock": "sea"}, _ws(tmp_path)))
    assert "Still sending videos/footage/sea-1.mp4" in out
    (_, f), = [x for x in lines if x[0] == "video_footage"]
    assert f["stock"] is True and f["state"] == "sending" and f["bytes"] == 812
    assert all(isinstance(f[k], int) for k in ("fetch_ms", "hash_ms", "send_ms", "total_ms"))
    lines.clear()
    fake.state = "ready"                                   # asked again, made ready meanwhile: no send, no read
    _run({"action": "footage", "path": "videos/footage/sea-1.mp4"}, _ws(tmp_path))
    (_, f), = [x for x in lines if x[0] == "video_footage"]
    assert f["stock"] is False and f["state"] == "ready" and f["reused"] is True and f["send_ms"] is None


# ---- in another language -----------------------------------------------------------------------

AR = {"0": "مرحباً بكم.", "1": "اصنع واحداً."}


def test_a_translation_is_placed_a_sentence_at_a_time_by_the_sound_map():
    from cycls._agent.video import subtitles
    said = {**WORDS, "translations": {"ar": AR}}
    spans, missing = subtitles.placed_translation(SOUND, lambda src: said if src == "videos/voice/hi.m4a" else None, "ar")
    assert missing == 0
    assert spans == [(0.55, 1.7, "مرحباً بكم."), (2.0, 3.5, "اصنع واحداً.")]     # the voice starts at 0.5 s
    part = {**WORDS, "translations": {"ar": {"0": "مرحباً بكم."}}}
    assert subtitles.placed_translation(SOUND, lambda src: part, "ar")[1] == 1
    assert subtitles.placed_translation(SOUND, lambda src: part, "fr") == ([], 2)
    cs = subtitles.translated_cues(spans)
    assert [c[2] for c in cs] == [["مرحباً بكم."], ["اصنع واحداً."]] and cs[0][0] == 0.55 and cs[0][1] < 2.0
    long = "اصنع أول فيديو لك خلال دقيقتين بصوت وموسيقى وترجمة مكتوبة على الشاشة لكل من يشاهد ويستمع إليه الآن"
    split = subtitles.translated_cues([(1.0, 7.0, long)])
    assert len(split) == 2 and split[0][1] == split[1][0]                        # back to back
    assert all(len(line) <= subtitles.LINE for c in split for line in c[2])
    assert " ".join(" ".join(c[2]) for c in split) == long


def test_subtitles_lists_the_sentences_then_keeps_the_translation_with_the_words(monkeypatch, tmp_path):
    from cycls._agent.video import files as vfiles
    _on(monkeypatch)
    FakeService(monkeypatch)
    ws = _ws(tmp_path)
    assert "write" in _run({"action": "subtitles", "name": "hi"}, ws)                    # no video yet
    _voice_files(tmp_path)
    (tmp_path / "videos" / "hi.video.html").write_text(VOICED, encoding="utf-8")
    listed = _run({"action": "subtitles", "name": "hi"}, ws)
    assert "1. Hello there.\n2. Make one." in listed and "exactly 2 strings" in listed
    assert _run({"action": "subtitles", "name": "hi", "to": "ar", "lines": ["مرحباً"]}, ws).startswith("Error: lines")
    assert _run({"action": "subtitles", "name": "hi", "to": "Arabic!"}, ws).startswith("Error: to")
    assert _run({"action": "subtitles", "name": "hi", "lines": ["a", "b"]}, ws).startswith("Error: to")
    out = _run({"action": "subtitles", "name": "hi", "to": "ar", "lines": [AR["0"], AR["1"]]}, ws)
    said = json.loads((tmp_path / "videos" / "voice" / "hi.words.json").read_text(encoding="utf-8"))
    assert said["translations"] == {"ar": AR} and said["words"] == WORDS["words"]
    assert "Kept the ar translation of 2 sentences" in out and "written with the next render" in out
    assert 'data-captions="vo" data-cap-lang="ar" data-cap-style="phrase" dir="rtl"' in out
    assert not (tmp_path / "videos" / "hi.ar.srt").exists()
    assert "now in ar: مرحباً بكم." in _run({"action": "subtitles", "name": "hi", "to": "ar"}, ws)

    # Rendered already, with its sound map kept: the files are written now, timed to the MP4.
    (tmp_path / "videos" / "hi.mp4").write_bytes(b"MP4")
    vfiles.save_sound(tmp_path, "hi", SOUND)
    (tmp_path / "videos" / "hi.video.html").write_text(
        VOICED.replace('<audio id="bed"', '<div class="cap" data-captions="vo"></div><audio id="bed"'), encoding="utf-8")
    out = _run({"action": "subtitles", "name": "hi", "to": "ar", "lines": [AR["0"], "اصنعه."]}, ws)
    assert "wrote videos/hi.ar.srt and videos/hi.ar.vtt (2 cues)" in out
    assert "most likely wants the translation on it too" in out
    srt = (tmp_path / "videos" / "hi.ar.srt").read_text(encoding="utf-8")
    assert srt.startswith("1\n00:00:00,550 --> ") and "اصنعه." in srt and "00:00:02,000 --> " in srt
    assert (tmp_path / "videos" / "hi.ar.vtt").read_text(encoding="utf-8").startswith("WEBVTT")


def test_a_render_writes_the_subtitle_files_in_each_language_kept_and_keeps_its_sound_map(monkeypatch, tmp_path):
    from cycls._agent.video import files as vfiles
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _voice_files(tmp_path)
    (tmp_path / "videos" / "voice" / "hi.words.json").write_text(
        json.dumps({**WORDS, "translations": {"ar": AR, "fr": {"0": "Bonjour."}}}), encoding="utf-8")
    original = svc.submit

    async def submit(*a, **k):
        job = await original(*a, **k)
        return {**job, "sound": SOUND}
    monkeypatch.setattr(video, "submit", submit)
    _run({"action": "write", "name": "hi", "html": VOICED}, _ws(tmp_path))
    svc.result = {"state": "done", "kind": "render", "video": {"bytes": 8, "duration": 4.0}}
    out = _run({"action": "render", "name": "hi"}, _ws(tmp_path))["_model"]
    assert "and in ar: videos/hi.ar.srt and .vtt (2 cues)" in out
    assert "The fr subtitle files were not written: 1 sentences heard have no fr translation" in out
    assert "مرحباً بكم." in (tmp_path / "videos" / "hi.ar.srt").read_text(encoding="utf-8")
    assert not (tmp_path / "videos" / "hi.fr.srt").exists()
    assert vfiles.load_sound(tmp_path, "hi") == SOUND
    assert svc.submitted[-1]["words"] and all("translations" in w for w in svc.submitted[-1]["words"].values())


# ---- several sizes -----------------------------------------------------------------------------

WIDE = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=1920, height=1080">'
        '<style>#root{width:1920px;height:1080px}</style></head><body><div id="root" data-composition-id="main" '
        'data-no-timeline data-start="0" data-duration="5" data-width="1920" data-height="1080" '
        'data-sizes="vertical square">Hi</div></body></html>')


def test_the_sizes_are_read_from_the_root_and_each_is_made_from_the_same_file():
    from cycls._agent.video import sizes
    assert sizes.main_size(WIDE) == (1920, 1080)
    assert sizes.declared(WIDE) == (["vertical", "square"], [])
    shapes, problems = sizes.declared(WIDE.replace("vertical square", "reel wide 1080x1350 tall reel"))
    assert shapes == ["vertical", "portrait"] and problems == ['data-sizes: "tall" is not a size; use vertical, portrait, square, wide.']
    v = sizes.variant(WIDE, "vertical")
    assert sizes.main_size(v) == (1080, 1920) and 'data-shape="vertical"' in v and "data-sizes" not in v
    assert v.count("viewport") == 1 and '<meta name="viewport" content="width=1080, height=1920">' in v
    assert "<style data-cycls-size>#root{width:1080px !important;height:1920px !important}</style></head>" in v
    assert ">Hi</div>" in v and "#root{width:1920px;height:1080px}" in v           # the file's own rules stay
    bare = WIDE.replace('<meta name="viewport" content="width=1920, height=1080">', "")
    assert '<meta name="viewport" content="width=1080, height=1080">' in sizes.variant(bare, "square")
    assert sizes.declared(WIDE.replace(' data-sizes="vertical square"', "")) == ([], [])
    assert sizes.mp4("hi", "vertical") == "videos/hi.vertical.mp4"


def test_a_video_in_several_sizes_is_checked_at_each_and_looked_at_one(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    out = _run({"action": "write", "name": "hi", "html": WIDE}, _ws(tmp_path))
    sent = [s["html"] for s in svc.submitted]           # the three checks run at once: in any order
    assert len(sent) == 3 and sum("data-shape" not in h for h in sent) == 1
    assert any('data-shape="vertical"' in h for h in sent) and any('data-shape="square"' in h for h in sent)
    text = _text(out)
    assert "At vertical 1080x1920 (rendered as videos/hi.vertical.mp4" in text and "At square 1080x1080" in text
    assert '#root[data-shape="vertical"]' in text
    assert sum(1 for b in out["_model"] if isinstance(b, dict) and b.get("type") == "image") == 3
    labels = [b["text"] for b in out["_model"] if isinstance(b, dict) and b.get("type") == "text" and b["text"].startswith("Frames")]
    assert any("at vertical 1080x1920" in t for t in labels)
    from cycls._agent.video import report
    assert text.count(report.LOOK_AT_IT) == 1                                       # said once, not once a size
    _run({"action": "look", "name": "hi", "at": [1.0], "size": "square"}, _ws(tmp_path))
    assert len(svc.submitted) == 4 and 'data-shape="square"' in svc.submitted[-1]["html"]
    assert "not made in portrait" in _text(_run({"action": "look", "name": "hi", "size": "portrait"}, _ws(tmp_path)))
    bad = _run({"action": "write", "name": "hi", "html": WIDE.replace("vertical square", "tall")}, _ws(tmp_path))
    assert 'data-sizes: "tall" is not a size' in _text(bad)


def test_a_render_makes_every_size_and_a_new_render_replaces_them_all(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "hi", "html": WIDE}, _ws(tmp_path))
    svc.result = {"state": "done", "kind": "render", "video": {"bytes": 8, "duration": 5.0, "stream": {"width": 1920, "height": 1080}}}
    before = len(svc.submitted)
    out = _run({"action": "render", "name": "hi"}, _ws(tmp_path))["_model"]
    renders = svc.submitted[before:]
    assert [s["kind"] for s in renders] == ["render"] * 3 and 'data-shape="vertical"' in renders[1]["html"]
    for f in ("hi.mp4", "hi.vertical.mp4", "hi.square.mp4"):
        assert (tmp_path / "videos" / f).read_bytes().startswith(b"MP4:")
    assert "The other sizes: videos/hi.vertical.mp4" in out and "videos/hi.square.mp4" in out
    # Rendered again with one size fewer: every old MP4 goes to the trash, the dropped size's too.
    (tmp_path / "videos" / "hi.video.html").write_text(WIDE.replace("vertical square", "vertical").replace("Hi", "Hey"),
                                                       encoding="utf-8")
    _run({"action": "render", "name": "hi"}, _ws(tmp_path))
    assert not (tmp_path / "videos" / "hi.square.mp4").exists()
    assert list((tmp_path / ".trash").glob("*/data/videos/hi.square.mp4")) and (tmp_path / "videos" / "hi.vertical.mp4").exists()
    # A size the service would refuse is not rendered at all, and the reply says which size.
    svc.refuse = [{"code": "text_off_frame", "severity": "error", "message": "The title runs off the frame."}]
    (tmp_path / "videos" / "hi.video.html").write_text(WIDE.replace("Hi", "Hi again"), encoding="utf-8")
    assert "Not rendered" in _text(_run({"action": "render", "name": "hi"}, _ws(tmp_path)))


def test_every_sizes_mp4_is_brought_back_at_once(monkeypatch, tmp_path):
    """Three sizes' MP4s took 29 s fetched one after another (super-dev, 2026-11-17): they come back side by side."""
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "hi", "html": WIDE}, _ws(tmp_path))
    svc.result = {"state": "done", "kind": "render", "video": {"bytes": 8, "duration": 5.0, "stream": {"width": 1920, "height": 1080}}}
    plain, at_once, most = svc.fetch, [0], [0]

    async def slow_fetch(ws, token, dest, scratch, what="video"):
        at_once[0] += 1
        most[0] = max(most[0], at_once[0])
        await asyncio.sleep(0.05)
        at_once[0] -= 1
        return await plain(ws, token, dest, scratch, what)

    monkeypatch.setattr(video, "fetch", slow_fetch)
    _run({"action": "render", "name": "hi"}, _ws(tmp_path))
    assert most[0] == 3
    for f in ("hi.mp4", "hi.vertical.mp4", "hi.square.mp4"):
        assert (tmp_path / "videos" / f).read_bytes().startswith(b"MP4:")

    async def one_fails(ws, token, dest, scratch, what="video"):
        if token.endswith("2") or "vertical" in str(dest):
            raise video.Unavailable("the door went away")
        return await plain(ws, token, dest, scratch, what)

    monkeypatch.setattr(video, "fetch", one_fails)
    (tmp_path / "videos" / "hi.video.html").write_text(WIDE.replace("Hi", "Hey"), encoding="utf-8")
    assert "door went away" in _text(_run({"action": "render", "name": "hi"}, _ws(tmp_path)))


def test_the_footage_reply_says_when_a_face_can_be_followed():
    from cycls._agent.video import report
    info = {"duration": 41.5, "width": 1920, "height": 1080, "has_audio": False, "shots": [[0, 41.5]],
            "focus": {"version": 1, "points": [[0, 0.3, 0.45], [41.5, 0.3, 0.45]], "seen": 0.96, "most": 2}}
    text = report.footage_text("videos/footage/talk.mp4", info)
    assert "A face is on screen in 96% of it (up to 2 faces at once: the largest is followed)" in text
    assert "data-reframe" in text and "wide clip" in text
    assert "data-reframe" not in report.footage_text("videos/footage/sea.mp4", {**info, "focus": None})


# ---- a dub -------------------------------------------------------------------------------------

DUB_WORDS = {"version": 1, "kind": "dub", "language": "ar", "voice": "default", "duration": 3.6, "text": "مرحباً بكم. اصنع واحداً.",
             "sentences": [{"i": 0, "start": 0.55, "end": 1.6, "text": "مرحباً بكم.", "slot": [0.55, 1.7], "speed": 1.0, "fit": "ok"},
                           {"i": 1, "start": 2.0, "end": 3.4, "text": "اصنع واحداً.", "slot": [2.0, 3.5], "speed": 1.12, "fit": "ok"}],
             "words": [{"text": "مرحباً", "start": 0.55, "end": 1.0}, {"text": "بكم.", "start": 1.05, "end": 1.6},
                       {"text": "اصنع", "start": 2.0, "end": 2.5}, {"text": "واحداً.", "start": 2.6, "end": 3.4}]}


def _said(translations=None):
    return lambda src: {**WORDS, **({"translations": translations} if translations else {})} \
        if src == "videos/voice/hi.m4a" else None


def test_a_dub_is_planned_a_sentence_at_a_time_from_the_sound_map():
    from cycls._agent.video import dubbing as dub
    p = dub.plan(SOUND, _said({"ar": AR, "fr": {"0": "Bonjour.", "1": "Fais-en un."}}), "ar", 10)
    assert p["missing"] == 0 and p["from"] == "en" and p["tracks"] == {"vo": "voice"}
    assert p["slots"] == [{"text": "مرحباً بكم.", "start": 0.55, "end": 1.7, "until": 1.92},
                          {"text": "اصنع واحداً.", "start": 2.0, "end": 3.5, "until": 10.0}]
    # The dub's own translations: the original sentences, and every other language kept.
    assert p["translations"] == {"en": {"0": "Hello there.", "1": "Make one."}, "fr": {"0": "Bonjour.", "1": "Fais-en un."}}
    untranslated = dub.plan(SOUND, _said({"ar": {"0": "مرحباً بكم."}}), "ar", 10)
    assert untranslated["missing"] == 1 and untranslated["slots"] == [] and len(untranslated["rows"]) == 2
    assert "1. (1.1 s) Hello there.\n   now in ar: مرحباً بكم.\n2. (1.5 s) Make one." in dub.listing(untranslated["rows"], "ar")


def test_the_dubbed_composition_swaps_the_voice_points_the_captions_and_keeps_the_rest():
    from cycls._agent.video import dubbing as dub
    p = dub.plan(SOUND, _said({"ar": AR}), "ar", 10)
    html = VOICED.replace('<audio id="bed"', '<div class="cap en" data-captions="vo" data-cap-style="word"></div>'
                                            '<div class="cap ar" data-captions="vo" data-cap-lang="ar" data-cap-style="phrase" '
                                            'dir="rtl"></div><audio id="bed"')
    out, notes, dub_id = dub.compose(html, p, to="ar", src="videos/voice/hi-ar.m4a")
    assert dub_id == "dub" and '<audio id="vo"' not in out
    assert '<div id="root" data-composition-id="main">\n  <audio id="dub" src="videos/voice/hi-ar.m4a" data-start="0"></audio>' in out
    assert '<audio id="bed" data-start="0" src="music:calm-01" data-duck="dub">' in out
    assert '<html lang="ar">' in out
    # The box styled for Arabic shows the dub's own words (word by word, as the main box did); the
    # English box shows the original sentences from the dub's translations.
    assert '<div class="cap ar" data-captions="dub" data-cap-style="word" dir="rtl">' in out
    assert '<div class="cap en" data-captions="dub" data-cap-style="phrase" data-cap-lang="en">' in out
    assert "swapped" in notes and "arabic_font" not in notes and "data-cycls-dub" not in out

    # No Arabic box: the main box turns right to left with an Arabic family.
    one = VOICED.replace('<audio id="bed"', '<div class="cap" data-captions="vo"></div><audio id="bed"')
    out, notes, _ = dub.compose(one, p, to="ar", src="videos/voice/hi-ar.m4a")
    assert '<div class="cap" data-captions="dub" dir="rtl">' in out and "arabic_font" in notes
    assert f'font-family: "{dub.ARABIC_FAMILY}"' in out and "<style data-cycls-dub>" in out


def test_a_dubbed_clip_keeps_its_own_sound_quietly_under():
    from cycls._agent.video import dubbing as dub
    p = {"tracks": {"a": "footage", "b": "footage"}, "from": "en"}
    html = ('<html lang="en"><head></head><body><div id="root" data-composition-id="main">'
            '<video id="a" src="uploads/x.mp4" data-start="0" data-media-start="2" data-duration="3"></video>'
            '<video id="b" src="uploads/x.mp4" data-start="3" data-volume="1.5" data-reframe></video>'
            '<video id="c" src="uploads/y.mp4" data-start="6" muted></video>'
            '<audio id="m" src="music:calm-01" data-start="0" data-duck="a b"></audio></div></body></html>')
    out, _, _ = dub.compose(html, p, to="ar", src="videos/voice/x-ar.m4a")
    assert ('<video id="a" src="uploads/x.mp4" data-start="0" data-media-start="2" data-duration="3" data-volume="0.2" '
            'data-dubbed="dub">') in out
    assert '<video id="b" src="uploads/x.mp4" data-start="3" data-volume="0.3" data-reframe data-dubbed="dub">' in out
    assert '<video id="c" src="uploads/y.mp4" data-start="6" muted>' in out                     # not dubbed, untouched
    assert 'data-duck="dub"' in out
    # Their words are no longer speech: subtitles, translations and another dub read the dub alone.
    assert dub.dubbed_ids(out) == {"a", "b"}
    sound = {"tracks": [{"id": "dub", "kind": "voice"}, {"id": "a", "kind": "footage"}],
             "speech": [{"track": "dub", "text": "x"}, {"track": "a", "text": "y"}]}
    assert dub.for_words(sound, {"a"}) == {"tracks": [{"id": "dub", "kind": "voice"}], "speech": [{"track": "dub", "text": "x"}]}
    assert dub.for_reading(sound, {"a"})["tracks"] == sound["tracks"]
    assert dub.for_reading(sound, {"a"})["speech"] == [{"track": "dub", "text": "x"}]


class FakeDub:
    def __init__(self, monkeypatch, svc, words=None):
        self.calls, self.words = [], words or DUB_WORDS
        monkeypatch.setattr(video, "dub", self.dub)
        monkeypatch.setattr(video, "compile", self.compile)
        review = svc.result

        async def wait(ws, token, budget):
            svc.polls.append(token)
            return {"state": "done", "kind": "voice", "words": json.loads(json.dumps(self.words)), "warnings": []} \
                if token.startswith("d") else review
        monkeypatch.setattr(video, "wait", wait)

    async def dub(self, ws, slots, *, language, voice_id=None, key=None):
        self.calls.append({"slots": slots, "language": language, "voice": voice_id, "key": key})
        return {"token": f"d{len(self.calls)}", "eta_s": 40}

    async def compile(self, ws, html, images=None, files=None, *, preview=False, audio=None, words=None, footage=None):
        return {"ok": True, "findings": [], "sound": SOUND, "root": {"duration": 10, "width": 1080, "height": 1920}}


def test_dub_lists_the_sentences_then_says_the_video_again_as_a_new_one(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    fd = FakeDub(monkeypatch, svc)
    ws = _ws(tmp_path)
    _voice_files(tmp_path)
    (tmp_path / "videos" / "hi.video.html").write_text(
        VOICED.replace('<audio id="bed"', '<div class="cap" data-captions="vo"></div><audio id="bed"'), encoding="utf-8")
    assert _run({"action": "dub", "name": "hi", "to": "fr"}, ws).startswith('Error: to: "ar" (Standard Arabic), "ar-SA" (the Saudi voice)')
    assert "speaks Arabic" in _run({"action": "dub", "name": "hi", "to": "en", "voice": "saudi"}, ws)
    assert "already in en" in _run({"action": "dub", "name": "hi", "to": "en"}, ws)
    listed = _run({"action": "dub", "name": "hi", "to": "ar"}, ws)
    assert "1. (1.1 s) Hello there." in listed and "FOR SPEAKING" in listed and "exactly 2 strings" in listed
    assert not fd.calls
    assert _run({"action": "dub", "name": "hi", "to": "ar", "lines": ["one"]}, ws).startswith("Error: lines")

    out = _run({"action": "dub", "name": "hi", "to": "ar", "lines": [AR["0"], AR["1"]]}, ws)
    text = _text(out)
    said = json.loads((tmp_path / "videos" / "voice" / "hi.words.json").read_text(encoding="utf-8"))
    assert said["translations"] == {"ar": AR}                                  # kept with the words, as subtitles does
    assert fd.calls[0]["language"] == "ar" and fd.calls[0]["voice"] == "default"
    assert [s["start"] for s in fd.calls[0]["slots"]] == [0.55, 2.0]
    assert (tmp_path / "videos" / "voice" / "hi-ar.m4a").read_bytes() == b"M4A:d1"
    dw = json.loads((tmp_path / "videos" / "voice" / "hi-ar.words.json").read_text(encoding="utf-8"))
    assert dw["translations"] == {"en": {"0": "Hello there.", "1": "Make one."}} and dw["dub"]["to"] == "ar"
    new = (tmp_path / "videos" / "hi-ar.video.html").read_text(encoding="utf-8")
    assert '<audio id="dub" src="videos/voice/hi-ar.m4a" data-start="0"></audio>' in new and 'id="vo"' not in new
    assert svc.submitted[-1]["kind"] == "review" and svc.submitted[-1]["html"] == new        # checked like a write
    assert "Made the ar dub of videos/hi.video.html: videos/hi-ar.video.html" in text
    assert "Sped up to fit: 2 (1.12x)" in text and "built-in synthetic voice" in text and "Arabic family" in text
    assert out["_ui"][0] == {"type": "ui", "action": "open_canvas", "path": "videos/hi-ar.video.html",
                             "name": "hi-ar.video.html"}

    again = _text(_run({"action": "dub", "name": "hi", "to": "ar"}, ws))
    assert again.startswith("Already made the ar dub") and len(fd.calls) == 1               # the same dub, not a second job


def test_a_dubbed_sentence_too_long_even_sped_up_asks_for_a_shorter_one(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    long = json.loads(json.dumps(DUB_WORDS))
    long["sentences"][0].update(speed=1.25, fit="long", end=2.45, over_s=0.5)
    FakeDub(monkeypatch, svc, words=long)
    _voice_files(tmp_path)
    (tmp_path / "videos" / "voice" / "hi.words.json").write_text(json.dumps({**WORDS, "translations": {"ar": AR}}),
                                                                 encoding="utf-8")
    (tmp_path / "videos" / "hi.video.html").write_text(VOICED, encoding="utf-8")
    text = _text(_run({"action": "dub", "name": "hi", "to": "ar"}, _ws(tmp_path)))
    assert "TOO LONG for its place" in text and "1 (\"مرحباً بكم.\": 1.9 s even sped up, 1.4 s before the next sentence" in text
    assert "call dub again with all the lines" in text


def test_a_dub_still_reading_is_collected_by_the_next_call(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    fd = FakeDub(monkeypatch, svc)
    _voice_files(tmp_path)
    (tmp_path / "videos" / "voice" / "hi.words.json").write_text(json.dumps({**WORDS, "translations": {"ar": AR}}),
                                                                 encoding="utf-8")
    (tmp_path / "videos" / "hi.video.html").write_text(VOICED, encoding="utf-8")
    real_wait = video.wait

    async def slow(ws, token, budget):
        return {"state": "pending", "eta_s": 30}
    monkeypatch.setattr(video, "wait", slow)
    first = _run({"action": "dub", "name": "hi", "to": "ar"}, _ws(tmp_path))
    assert "Still reading the ar dub" in first
    monkeypatch.setattr(video, "wait", real_wait)
    _run({"action": "dub", "name": "hi", "to": "ar"}, _ws(tmp_path))
    assert len(fd.calls) == 1 and (tmp_path / "videos" / "hi-ar.video.html").exists()


# ---- the brand kit in every video --------------------------------------------------------------

def _kit(root, logo=True):
    (root / "brand").mkdir(exist_ok=True)
    (root / "brand" / "brand.yaml").write_text(
        'primary_color: "#0C2340"\naccent_color: "#f5a623"\nbackground_color: "#0b1020"\ntext_color: "#ffffff"\n'
        'font_heading: "Playfair Display"\nfont_body: "Brand Sans"\n', encoding="utf-8")
    if logo:
        (root / "brand" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\nlogo")


def test_the_guide_asks_for_an_end_card_only_when_the_brand_has_something_to_sign_off_with(tmp_path):
    from cycls._agent.video import brand
    assert brand.video_note(tmp_path) == ""                        # no kit at all: no card to end on
    (tmp_path / "brand").mkdir()
    (tmp_path / "brand" / "brand.yaml").write_text("", encoding="utf-8")
    assert brand.video_note(tmp_path) == ""                        # an empty kit file (Personal on super-dev has one)
    (tmp_path / "brand" / "brand.yaml").write_text('video_music: "oud, calm"\n', encoding="utf-8")
    note = brand.video_note(tmp_path)
    assert "oud, calm" in note and "end card" not in note          # music, but nothing to sign off with
    (tmp_path / "brand" / "brand.yaml").write_text('video_music: "oud"\nentity_name: "Najd Coffee"\n', encoding="utf-8")
    assert "every video ends on its end card" in brand.video_note(tmp_path)        # a name
    _kit(tmp_path)
    assert "every video ends on its end card" in brand.video_note(tmp_path)        # a logo


def test_the_brand_kit_is_read_for_video_and_said_in_the_guide(monkeypatch, tmp_path):
    from cycls._agent.video import brand
    fonts = FALLBACK["fonts"]
    assert brand.kit(tmp_path, fonts) is None and brand.note(None) == ""
    _kit(tmp_path)
    k = brand.kit(tmp_path, fonts)
    assert k["colours"] == {"primary": "#0c2340", "accent": "#f5a623", "background": "#0b1020", "text": "#ffffff"}
    assert k["heading"] == ("Playfair Display", True, False) and k["body"] == ("Brand Sans", False, False)
    assert k["logo"] == "brand/logo.png"
    line = brand.note(k, fonts)
    assert line.startswith("Brand kit (brand/brand.yaml): use it in every video")
    assert 'headings in "Playfair Display"' in line and "Brand Sans is not a video font and the kit has no file" in line
    assert "Arabic text in a family that has Arabic" in line and '<img src="brand/logo.png">' in line

    _on(monkeypatch)
    FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    monkeypatch.setattr(contract, "get", lambda wait=None: asyncio.sleep(0, result={**FALLBACK, "fallback": None}))
    assert "Brand kit (brand/brand.yaml)" in _run({"action": "guide"}, _ws(tmp_path))


def test_a_video_that_leaves_the_brand_out_is_told_so(monkeypatch, tmp_path):
    from cycls._agent.video import brand
    _kit(tmp_path)
    assert "none of the workspace brand kit's colours (#0c2340" in brand.hint(tmp_path, COMP)
    assert brand.hint(tmp_path, COMP.replace("Hi", '<b style="color:#F5A623">Hi</b>')) == ""     # a brand colour, any case
    assert brand.hint(tmp_path, COMP.replace("Hi", '<img src="brand/logo.png">')) == ""
    # with a look, the kit goes over it in one rule of the look's variables
    looked = brand.hint(tmp_path, COMP.replace('data-composition-id="main"', 'data-composition-id="main" data-look="editorial"'))
    assert "Over the look, add to your <style>: #root[data-look] { --look-accent: " in looked
    assert "--look-bg: " in looked or "--look-ink: " in looked or looked.count("--look-") >= 1
    _on(monkeypatch)
    FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    out = _run({"action": "write", "name": "plain", "html": COMP}, _ws(tmp_path))
    assert "Brand: this video uses none of the workspace brand kit's" in _text(out)
    out = _run({"action": "write", "name": "on-brand", "html": COMP.replace("Hi", '<i style="color:#0c2340">Hi</i>')},
               _ws(tmp_path))
    assert "uses none of the workspace brand kit" not in _text(out)
    assert "has none yet: motion {name, piece: \"end-card\"" in _text(out), "on brand, but not ending on it"
    out = _run({"action": "write", "name": "signed", "html": COMP.replace("Hi", '<i style="color:#0c2340">Hi</i><img src="brand/logo.png">')},
               _ws(tmp_path))
    assert "Brand:" not in _text(out)


def test_a_template_takes_the_kits_colours_fonts_and_logo_where_it_has_them():
    from cycls._agent.video import brand
    fonts = FALLBACK["fonts"]
    k = {"colours": {"primary": "#0c2340", "accent": "#f5a623", "background": "#0b1020", "text": "#ffffff"},
         "heading": ("Playfair Display", True), "body": ("Cairo", True), "logo": "brand/logo.svg"}
    announcement = {"accent", "accent2", "background", "text", "heading_font", "body_font", "logo", "headline"}
    assert brand.template_vars(k, announcement, fonts) == {
        "accent": "#f5a623", "accent2": "#0c2340", "background": "#0b1020", "text": "#ffffff",
        "heading_font": "Playfair Display", "body_font": "Cairo", "logo": "brand/logo.svg"}
    deck = {"accent", "background", "text", "heading_font", "slides"}
    assert set(brand.template_vars(k, deck, fonts)) == {"accent", "background", "text", "heading_font"}
    # The catalogue not at hand: only what every template takes.
    assert set(brand.template_vars(k, None, fonts)) == {"accent", "background", "text", "heading_font"}
    # An Arabic template keeps an Arabic family: a Latin-only brand font is not given.
    ar = brand.template_vars(k, announcement, fonts, arabic=True)
    assert "heading_font" not in ar and ar["body_font"] == "Cairo"
    # Background without its text colour is a contrast guess: neither is given.
    half = {**k, "colours": {"accent": "#f5a623", "background": "#ffffff"}}
    assert "background" not in brand.template_vars(half, announcement, fonts)


def _ttf(family, weight=400, italic=False, arabic=False):
    """A minimal TrueType file: a name table (the family), OS/2 (weight, italic) and a format-4 cmap."""
    import struct
    s = family.encode("utf-16-be")
    name = struct.pack(">HHH", 0, 1, 18) + struct.pack(">HHHHHH", 3, 1, 0x409, 1, len(s), 0) + s
    os2 = bytearray(78)
    struct.pack_into(">H", os2, 4, weight)
    struct.pack_into(">H", os2, 62, 1 if italic else 0)
    code = 0x0627 if arabic else 0x41
    ends, starts, deltas = [code, 0xFFFF], [code, 0xFFFF], [1 - code, 1]
    sub = (struct.pack(">HHHHHHH", 4, 0, 0, 4, 0, 0, 0) + struct.pack(">2H", *ends) + b"\0\0"
           + struct.pack(">2H", *starts) + struct.pack(">2h", *deltas) + struct.pack(">2H", 0, 0))
    cmap = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12) + sub
    tables = sorted({"OS/2": bytes(os2), "cmap": cmap, "name": name}.items())
    out, at = b"", 12 + 16 * len(tables)
    head = struct.pack(">IHHHH", 0x00010000, len(tables), 0, 0, 0)
    for tag, data in tables:
        head += struct.pack(">4sIII", tag.encode("latin-1"), 0, at + len(out), len(data))
        out += data + b"\0" * (-len(data) % 4)
    return head + out


def test_a_font_file_is_read_for_its_family_weight_style_and_arabic():
    from cycls._agent.video import fonts
    assert fonts.read(_ttf("Brand Sans", 700)) == {"family": "Brand Sans", "weight": 700, "style": "normal", "arabic": False}
    assert fonts.read(_ttf("خط الهوية", 400, italic=True, arabic=True)) == {
        "family": "خط الهوية", "weight": 400, "style": "italic", "arabic": True}
    assert fonts.read(b"<svg>") is None and fonts.read(b"\x00\x01\x00\x00broken") is None


def test_the_kits_fonts_go_with_a_composition_that_names_them(monkeypatch, tmp_path):
    from cycls._agent.video import brand, fonts
    (tmp_path / "brand" / "fonts").mkdir(parents=True)
    (tmp_path / "brand" / "fonts" / "BrandSans-Bold.ttf").write_bytes(_ttf("Brand Sans", 700))
    (tmp_path / "brand" / "fonts" / "BrandSans-Regular.ttf").write_bytes(_ttf("Brand Sans", 400))
    (tmp_path / "brand" / "fonts" / "notes.txt").write_text("not a font")
    assert fonts.families(tmp_path) == {"Brand Sans": {"weights": [400, 700], "arabic": False}}
    assert fonts.for_html(tmp_path, COMP) == ({}, {})
    named = COMP.replace("<head></head>", '<head><style>h1{font-family:"Brand Sans", Inter}</style></head>')
    meta, files = fonts.for_html(tmp_path, named)
    assert sorted(m["weight"] for m in meta.values()) == [400, 700] and set(meta) == set(files)
    assert all(n.endswith(".ttf") and len(n) == 36 for n in files)
    line = brand.note(brand.kit(tmp_path, FALLBACK["fonts"]), FALLBACK["fonts"])
    assert '"Brand Sans" (400/700, Latin only)' in line and "brand/fonts" in line

    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "branded", "html": named}, _ws(tmp_path))
    sent = svc.submitted[-1]
    assert sorted(f["weight"] for f in sent["fonts"].values()) == [400, 700]
    assert set(sent["fonts"]) <= set(sent["files"])
    _run({"action": "write", "name": "plain", "html": COMP}, _ws(tmp_path))
    assert svc.submitted[-1]["fonts"] is None                               # named by nothing: not sent


# ---- many organisations: the queue, the AI voice; the speaker followed ----------------------------

def test_a_job_queued_behind_other_videos_says_so(monkeypatch, tmp_path):
    from cycls._agent.video import report
    assert report.queue_text([(None, {"state": "pending"})]) == ""
    assert "2 are ahead of this one" in report.queue_text([(None, {"queued": True, "ahead": 2}),
                                                           (None, {"queued": True, "ahead": 1})])
    assert "1 is ahead" in report.queue_text([(None, {"queued": True, "ahead": 1})])
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    svc.state = "pending"
    original = svc.wait

    async def queued(ws, token, budget):
        r = await original(ws, token, budget)
        return {**r, "queued": True, "position": 3, "ahead": 2}
    monkeypatch.setattr(video, "wait", queued)
    out = _run({"action": "write", "name": "q", "html": COMP}, _ws(tmp_path))
    assert "2 are ahead of this one" in _text(out)
    assert "2 are ahead of this one" in _run({"action": "render", "name": "q"}, _ws(tmp_path))


def test_a_render_with_an_ai_voice_says_so(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "v", "html": COMP}, _ws(tmp_path))
    svc.result = {"state": "done", "kind": "render", "ai_voice": True,
                  "video": {"bytes": 8, "duration": 4.0, "labelled": True}}
    out = _run({"action": "render", "name": "v"}, _ws(tmp_path))
    text = out["_model"] if isinstance(out, dict) else out
    assert "Its voice is AI-generated, and the MP4 says so in its metadata" in str(text)
    svc.result = {"state": "done", "kind": "render", "video": {"bytes": 8, "duration": 4.0}}
    out = _run({"action": "render", "name": "v"}, _ws(tmp_path))
    assert "AI-generated" not in str(out["_model"] if isinstance(out, dict) else out)


def test_the_footage_reply_says_when_the_one_talking_is_followed():
    from cycls._agent.video import report
    info = {"duration": 30.0, "width": 1920, "height": 1080, "shots": [[0, 30]],
            "focus": {"points": [[0, 0.3, 0.4]], "seen": 0.95, "most": 2, "follows": "speaker", "changes": 4}}
    text = report.footage_text("uploads/two.mp4", info)
    assert "the one talking is followed, cut to as they take turns, 4 times" in text
    info["focus"]["follows"] = "largest"
    assert "the largest is followed" in report.footage_text("uploads/two.mp4", info)


# ---- what a weaker model leaves out ----------------------------------------------------------------

def test_a_call_without_a_name_means_this_chats_latest_video(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    ws = _ws(tmp_path)
    assert _run({"action": "look"}, ws).startswith("Error: name is required")          # this chat made none
    _run({"action": "write", "name": "first", "html": COMP}, ws)
    _run({"action": "write", "name": "second", "html": COMP}, ws)
    out = _run({"action": "look"}, ws)
    assert "second, this chat's latest video, was used" in _text(out)
    assert svc.submitted[-1]["html"] == COMP
    assert _run({"action": "write", "html": COMP}, ws).startswith("Error: name is required")   # never for a new file


def test_a_language_is_taken_as_the_model_writes_it():
    assert [vrun._language(x) for x in ("ar", "AR", "ar-SA", "Arabic", "العربية", "en", "English", "en-GB", "fr")] == \
        ["ar", "ar", "ar", "ar", "ar", "en", "en", "en", "fr"]


def test_a_dub_asked_again_points_at_the_voice_and_never_dubs_the_dub(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    fd = FakeDub(monkeypatch, svc)
    ws = _ws(tmp_path)
    _voice_files(tmp_path)
    (tmp_path / "videos" / "voice" / "hi.words.json").write_text(json.dumps({**WORDS, "translations": {"ar": AR}}),
                                                                 encoding="utf-8")
    _run({"action": "write", "name": "hi", "html": VOICED}, ws)
    _run({"action": "dub", "name": "hi", "to": "ar"}, ws)
    assert len(fd.calls) == 1
    # The same again: nothing read again, and the reply says how to get the other voice.
    again = _text(_run({"action": "dub", "name": "hi", "to": "ar"}, ws))
    assert "read in the Standard Arabic voice" in again and "nothing was read again" in again
    assert 'for the Saudi voice, call dub again with to: "ar-SA"' in again
    # The Saudi voice asked for the way a model reliably sends it: to ar-SA.
    _run({"action": "dub", "name": "hi", "to": "ar-SA"}, ws)
    assert fd.calls[-1]["voice"] == "saudi" and fd.calls[-1]["language"] == "ar"
    # No name: the video this chat dubbed, not its dub.
    out = _text(_run({"action": "dub", "to": "ar", "voice": "saudi"}, ws))
    assert "hi, this chat's latest video, was used" in out and fd.calls[-1]["voice"] == "saudi"
    # The dub itself, asked to be dubbed into its own language: the reply names the video it came from.
    fd.words = {**DUB_WORDS, "dub": {"from": "videos/hi.video.html", "to": "ar"}}
    (tmp_path / "videos" / "voice" / "hi-ar.words.json").write_text(json.dumps(fd.words), encoding="utf-8")

    async def compile_dub(ws_, html, images=None, files=None, *, preview=False, audio=None, words=None, footage=None,
                          fonts=None):
        return {"ok": True, "findings": [], "root": {"duration": 10},
                "sound": {"tracks": [{"id": "dub", "kind": "voice", "src": "videos/voice/hi-ar.m4a", "start": 0,
                                      "end": 4, "media_start": 0}]}}
    monkeypatch.setattr(video, "compile", compile_dub)
    err = _run({"action": "dub", "name": "hi-ar", "to": "ar"}, ws)
    assert "it is the ar dub of videos/hi.video.html" in err and "call dub with name hi and to ar" in err


def test_a_dubs_voice_is_found_wherever_the_model_puts_it():
    v = vrun._dub_voice
    assert v({"voice": "saudi"}) == "saudi" and v({"voice": "Saudi"}) == "saudi" and v({"voice": "سعودي"}) == "saudi"
    assert v({"voice_id": "saudi"}) == "saudi" and v({"dialect": "Saudi Arabic"}) == "saudi" and v({"accent": "Najdi"}) == "saudi"
    assert v({"to": "ar-SA"}) == "saudi" and v({"to": "saudi"}) == "saudi"
    assert v({"to": "ar"}) is None and v({}) is None
    assert v({"voice": "default", "to": "ar-SA"}) == "default" and v({"voice": "MSA"}) == "default"
    assert vrun._language("saudi") == "ar" and vrun._language("ar-SA") == "ar"


# ---- faster turns: several stock clips in one call, music picked the first time ----------------------------

def test_several_stock_clips_in_one_call_are_fetched_side_by_side_and_each_described(monkeypatch, tmp_path):
    from cycls._agent import logs
    from cycls._agent.video import stock

    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    FakeFootage(monkeypatch)
    svc.result = {"state": "done", "kind": "ingest", "info": INFO, "sheet": SHEET}
    lines = []
    monkeypatch.setattr(logs, "log", lambda level, **f: lines.append((level, f)))
    running, most = [0], [0]

    async def find(root, query, *, orientation=None, pick=0, timing=None):
        running[0] += 1
        most[0] = max(most[0], running[0])
        await asyncio.sleep(0.05)                       # all searches in flight at once
        running[0] -= 1
        if query == "nothing here":
            raise ValueError("no stock clip found for 'nothing here' — try a simpler query (two or three words)")
        rel = f"videos/footage/{query.replace(' ', '-')}-1.mp4"
        _clip(root, rel, data=query.encode() * 50)
        if timing is not None:
            timing.update(search_ms=5, download_ms=7)
        return rel, f"Video by Ana on Pexels ({query}).", ["1: another (9 s, 1080x1920)"]
    monkeypatch.setattr(stock, "find", find)
    out = _run({"action": "footage", "stock": ["barista pouring", "beans roasting", "nothing here", "barista  pouring"],
                "orientation": "portrait"}, _ws(tmp_path))
    text = _text(out)
    assert most[0] == 3, "the three different searches ran side by side (the repeated one once)"
    assert text.startswith("2 of 3 stock clips ready")
    assert "For 'barista pouring':" in text and "For 'beans roasting':" in text
    assert "videos/footage/barista-pouring-1.mp4" in text and "Video by Ana on Pexels (beans roasting)." in text
    assert "Not found: 'nothing here'" in text
    assert sum(1 for b in out["_model"] if b["type"] == "image") == 2          # each clip's sheet
    logged = [f for level, f in lines if level == "video_footage"]
    assert len(logged) == 2 and all(f["batch"] == 3 and f["search_ms"] == 5 and f["download_ms"] == 7 for f in logged)


def test_a_list_of_one_stock_search_is_the_single_call(monkeypatch, tmp_path):
    from cycls._agent.video import stock

    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    FakeFootage(monkeypatch)
    svc.result = {"state": "done", "kind": "ingest", "info": INFO, "sheet": SHEET}

    async def find(root, query, *, orientation=None, pick=0, timing=None):
        _clip(root, "videos/footage/sea-1.mp4")
        return "videos/footage/sea-1.mp4", "Video by Ana on Pexels.", []
    monkeypatch.setattr(stock, "find", find)
    text = _text(_run({"action": "footage", "stock": ["sea"]}, _ws(tmp_path)))
    assert text.startswith("Made ready: videos/footage/sea-1.mp4")


def test_clip_hashes_kept_from_threads_at_once_lose_none(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from cycls._agent.video import files

    rels = [f"videos/footage/c{i}.mp4" for i in range(12)]
    for i, rel in enumerate(rels):
        _clip(tmp_path, rel, data=bytes([i]) * 5000)
    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(lambda rel: files.clip_sha(tmp_path, rel), rels))
    kept = json.loads((tmp_path / ".cache" / "video" / "clips.json").read_text(encoding="utf-8"))
    assert sorted(kept) == sorted(rels)
    assert not list((tmp_path / ".cache" / "video").glob("*.part"))


MUSIC_LIB = [
    {"id": "calm-01", "title": "Morning", "mood": ["calm"], "bpm": 72, "duration": 150, "desc": "soft piano", "starts": [0, 48],
     "beat": None},
    {"id": "up-02", "title": "Go", "mood": ["upbeat"], "bpm": 122.0, "duration": 140, "starts": [0.008, 130.0],
     "beat": {"every": 0.5, "first": 0.008}},
    {"id": "up-03", "title": "Run", "mood": ["upbeat", "playful"], "bpm": 128.0, "duration": 150, "starts": [0.1, 60.2],
     "beat": {"every": 0.469, "first": 0.1}},
    {"id": "oud-04", "title": "Souq", "mood": ["middle-eastern"], "bpm": 100.0, "duration": 160, "starts": [140.0, 0.2],
     "beat": {"every": 0.6, "first": 0.2}},
]


def test_music_names_a_pick_and_with_the_videos_length_its_beat_grid(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    monkeypatch.setattr(contract, "cached", lambda: {"data": {"music": MUSIC_LIB}})
    out = _run({"action": "music", "query": "energetic", "length": 15}, _ws(tmp_path))
    assert "calm-01" not in out.split("Pick:")[0].split("\n- ")[1], "a word for a mood counts as that mood"
    assert 'Pick: up-02, data-media-start="0.008"' in out and "you cannot hear these" in out
    assert "Its grid for a 15 s video: a beat every 0.500 s (30 beats), a bar every 2.00 s." in out
    assert "scene lengths of 4, 6 or 8 beats are 2.00, 3.00 and 4.00 s" in out and "Ending on a bar: 14.00 s." in out
    # a start that leaves less than the video's length is passed over
    out = _run({"action": "music", "query": "arabic", "length": 30}, _ws(tmp_path))
    assert 'Pick: oud-04, data-media-start="0.2"' in out


def test_music_a_query_nothing_fits_says_so_and_names_the_moods(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    monkeypatch.setattr(contract, "cached", lambda: {"data": {"music": MUSIC_LIB}})
    out = _run({"action": "music", "query": "heavy metal"}, _ws(tmp_path))
    assert out.startswith("No track in the library is described by 'heavy metal'. Its moods: upbeat,")
    assert "middle-eastern" in out and "calm" in out and "Pick: " in out
    assert out.count("\n- ") == 3, "one track for each of the moods, steady beats first"


# ---- the brand's look: the kit over a look by itself, one look kept for the brand ---------------------------

LOOKED = COMP.replace('data-composition-id="main"', 'data-composition-id="main" data-look="luxe"')


def _looks():
    return FALLBACK["data"]["looks"]


def test_the_kit_goes_over_a_look_where_it_reads_with_the_looks_arabic_face_after_its_fonts():
    from cycls._agent.video import brand
    fonts = FALLBACK["fonts"]
    k = {"colours": {"primary": "#0c2340", "accent": "#f5a623", "background": "#0b1020", "text": "#ffffff"},
         "heading": ("Playfair Display", True, False), "body": ("Brand Sans", False, False), "files": {}, "logo": None}
    luxe = next(lk for lk in _looks() if lk["id"] == "luxe")
    css, notes = brand.layer(k, luxe, fonts)
    assert css.startswith("#root[data-look] { ") and notes == []
    assert "--look-bg: #0b1020; --look-ink: #ffffff;" in css and "--look-muted: color-mix(in srgb, #ffffff 64%, #0b1020)" in css
    assert "--look-accent: #f5a623;" in css and "--look-on-accent: #111111" in css      # dark words on the light accent
    assert "--look-footage-accent: #f5a623" in css and "--look-accent2: #0c2340" in css
    assert f'--look-display: "Playfair Display", "{luxe["fonts"]["ar_display"]}", serif' in css
    assert "--look-text" not in css, "a font the catalogue lacks and the kit has no file of is left to the look"
    # a navy brand colour on luxe's near-black ground does not read: the look's own accent is kept, and said
    navy = {**k, "colours": {"primary": "#0c2340"}, "heading": None}
    css, notes = brand.layer(navy, luxe, fonts)
    assert css == "" and "does not read on this look's ground" in notes[0]
    editorial = next(lk for lk in _looks() if lk["id"] == "editorial")
    css, _ = brand.layer(navy, editorial, fonts)                                         # on a light ground it does
    assert "--look-accent: #0c2340" in css and "--look-on-accent: #ffffff" in css
    assert "--look-footage-accent" not in css, "too dark for words over footage"


def test_a_save_with_a_look_carries_the_kit_and_keeps_the_brands_look(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _kit(tmp_path)
    out = _text(_run({"action": "write", "name": "launch", "html": LOOKED}, _ws(tmp_path)))
    saved = (tmp_path / "videos" / "launch.video.html").read_text(encoding="utf-8")
    assert saved.startswith('<!doctype html><html lang="en"><head><style data-cycls-brand>#root[data-look] { ')
    assert saved.count("\n") == LOOKED.count("\n"), "on the line of <head>: the model's lines stay where they were"
    assert "--look-accent: #f5a623" in saved and "Brand: this video uses none" not in out
    assert 'Kept luxe as this brand\'s look (brand/brand.yaml video_look)' in out
    assert "video_look: luxe" in (tmp_path / "brand" / "brand.yaml").read_text(encoding="utf-8")
    # the next video names the brand's look
    out = _text(_run({"action": "write", "name": "promo", "html": LOOKED.replace('data-look="luxe"', 'data-look="brand"')},
                     _ws(tmp_path)))
    saved = (tmp_path / "videos" / "promo.video.html").read_text(encoding="utf-8")
    assert 'data-look="luxe"' in saved and "data-cycls-brand" in saved
    assert 'data-look="brand" is luxe, this brand\'s look.' in out and "Kept" not in out
    # a changed kit reaches the next edit; data-brand="none" takes the layer out
    yaml = (tmp_path / "brand" / "brand.yaml").read_text(encoding="utf-8").replace("#f5a623", "#e94e77")
    (tmp_path / "brand" / "brand.yaml").write_text(yaml, encoding="utf-8")
    _run({"action": "edit", "name": "promo", "changes": [{"old": ">Hi<", "new": ">Hello<"}]}, _ws(tmp_path))
    saved = (tmp_path / "videos" / "promo.video.html").read_text(encoding="utf-8")
    assert "--look-accent: #e94e77" in saved and saved.count("data-cycls-brand") == 1
    _run({"action": "edit", "name": "promo", "changes": [{"old": 'data-look="luxe"', "new": 'data-look="luxe" data-brand="none"'}]},
         _ws(tmp_path))
    assert "data-cycls-brand" not in (tmp_path / "videos" / "promo.video.html").read_text(encoding="utf-8")


def test_no_kit_no_look_no_layer_and_the_guide_names_the_brands_look(monkeypatch, tmp_path):
    from cycls._agent.video import brand
    fonts = FALLBACK["fonts"]
    assert brand.apply(LOOKED, tmp_path, fonts, _looks()) == (LOOKED, "", None)             # no kit
    _kit(tmp_path)
    assert brand.apply(COMP, tmp_path, fonts, _looks())[0] == COMP                         # no look
    html, said, keep = brand.apply(LOOKED.replace('"luxe"', '"brand"'), tmp_path, fonts, _looks())
    assert "this brand has no look yet" in said and keep is None and "data-cycls-brand" not in html
    assert "The first look a video uses becomes this brand's look" in brand.note(brand.kit(tmp_path, fonts), fonts)
    with open(tmp_path / "brand" / "brand.yaml", "a", encoding="utf-8") as f:
        f.write("video_look: bold\n")
    line = brand.note(brand.kit(tmp_path, fonts), fonts)
    assert 'This brand\'s look is bold: write data-look="brand" (or "bold")' in line
    assert "each save adds a <style data-cycls-brand>" in line


def test_a_short_stock_clip_is_fetched_before_a_long_one(monkeypatch, tmp_path):
    from cycls._agent.video import stock

    monkeypatch.setenv("PEXELS_API_KEY", "pexels-key")
    mp4 = lambda link: {"file_type": "video/mp4", "width": 1080, "height": 1920, "link": link}  # noqa: E731
    found = {"videos": [
        {"id": 1, "duration": 64, "width": 1080, "height": 1920, "url": "https://www.pexels.com/video/long-take-1/",
         "video_files": [mp4("https://videos.pexels.com/video-files/1/hd.mp4")]},
        {"id": 2, "duration": 12, "width": 1080, "height": 1920, "url": "https://www.pexels.com/video/short-take-2/",
         "video_files": [mp4("https://videos.pexels.com/video-files/2/hd.mp4")]}]}

    async def search(query, orientation, per_page):
        return found

    async def download(url, dest):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"clip")
        return 4
    monkeypatch.setattr(stock, "_search", search)
    monkeypatch.setattr(stock, "_download", download)
    rel, _, others = asyncio.run(stock.find(tmp_path, "palm grove"))
    assert rel == "videos/footage/palm-grove-2.mp4" and others == ["1: long take (64 s, 1080x1920)"]


# ---- turn time, round 3: lists sent as strings, an edit that names its line, stock clips not listened to ----

def test_a_list_sent_as_a_json_string_is_read_as_the_list(monkeypatch, tmp_path):
    from cycls._agent.video import run as vrun

    assert vrun._lists({"skill": '["video-direction", "promo-reel"]', "at": "[1.5, 3]", "stock": "sea"}) == \
        {"skill": ["video-direction", "promo-reel"], "at": [1.5, 3], "stock": "sea"}
    assert vrun._lists({"stock": "[not json"}) == {"stock": "[not json"}
    _on(monkeypatch)
    VIDEO_LOADED.set(True)
    # what a model sent on 2026-11-09: refused twice, then one skill a call
    out = _run({"action": "skill", "skill": '["video-direction", "motion-design", "promo-reel"]'}, _ws(tmp_path))
    assert out.count("<video-skill") == 3


def test_skills_named_with_brackets_and_quotes_in_one_string_are_still_found():
    from cycls._agent.video import skill

    assert skill.load('["video-direction", "promo-reel"]').count("<video-skill") == 2
    assert skill.load("'motion-design'").count("<video-skill") == 1
    assert skill.load('["nope"]').startswith("Error: no skill named 'nope'")


def test_an_old_text_that_occurs_twice_says_where_and_a_line_picks_one():
    from cycls._agent.video.run import apply_changes

    html = "<p>\n  <b>x</b>\n</p>\n<p>\n  <b>x</b>\n</p>"
    out, why, _ = apply_changes(html, [{"old": "<b>x</b>", "new": "<b>y</b>"}])
    assert out is None and "line 2: '<b>x</b>'" in why and "line 5: '<b>x</b>'" in why and '"line"' in why
    out, why, note = apply_changes(html, [{"old": "<b>x</b>", "new": "<b>y</b>", "line": 5}])
    assert why is None and out.splitlines()[1].strip() == "<b>x</b>" and out.splitlines()[4].strip() == "<b>y</b>"
    assert note == "", "an exact match says nothing more"
    out, why, _ = apply_changes(html, [{"old": "<b>x</b>", "new": "<b>y</b>", "line": 3}])
    assert out is None, "a line where none of them is changes nothing"


# ---- an edit whose old text misses by spaces, quotes or Arabic marks ----------------------------

def test_an_exact_match_comes_first_even_where_a_looser_one_would_find_more():
    out, why, note = vrun.apply_changes("<p>Hi there</p>\n<p>Hi  there</p>", [{"old": "Hi there", "new": "Yo"}])
    assert (out, why, note) == ("<p>Yo</p>\n<p>Hi  there</p>", None, "")


def test_a_looser_span_is_the_composition_s_own_text_from_its_first_letter_to_its_last_mark():
    spaces, arabic = vrun._TIERS[1][1], vrun._TIERS[3][1]
    assert vrun._spans("a  \n b c", "a b", spaces) == [(0, 6)], "a run of whitespace is taken whole"
    assert vrun._spans("x a\tb", " a b\n", spaces) == [(2, 5)], "old's own edge whitespace is not looked for"
    text = "ـمَرْحَباً بكم"
    assert vrun._spans(text, "مرحبا", arabic) == [(1, 10)] and text[1:10] == "مَرْحَباً", \
        "the tatweel before is left out; the harakat inside and the tanween after are in"
    text = "بكم وَنَطْمَحُ"
    assert vrun._spans(text, "ونطمح", arabic) == [(4, len(text))], "a mark that ends the text is in"
    assert vrun._spans("مرحـــبا", "مرحبا", arabic) == [(0, 8)], "tatweel inside"
    assert vrun._spans("a b", " \n ", spaces) == [] and vrun._spans("بكم", "\u064e", arabic) == [], \
        "nothing is left to look for"


def test_an_old_text_that_misses_by_spaces_is_found_and_only_its_span_is_replaced():
    html = '<div>\n    <p class="t">Hi   there</p>\n</div>'
    out, why, note = vrun.apply_changes(html, [{"old": '<p class="t">Hi there</p>', "new": "<p>Yo</p>"}])
    assert why is None and out == "<div>\n    <p>Yo</p>\n</div>"
    assert note == (" Change 1 matched only ignoring spaces (the file had '<p class=\"t\">Hi   there</p>'). "
                    "Copy old exactly from the file next time.")
    # lines indented otherwise: the composition keeps its own whitespace around what was found
    html = "<section>\n    <div>\n        <p>a</p>\n    </div>\n</section>"
    out, why, _ = vrun.apply_changes(html, [{"old": "  <div>\n  <p>a</p>\n  </div>\n",
                                              "new": "  <div>\n  <p>b</p>\n  </div>\n"}])
    assert out == "<section>\n    <div>\n  <p>b</p>\n  </div>\n</section>"
    out, _, _ = vrun.apply_changes("<b>x</b>  <i>y</i>", [{"old": "<b>x</b> <i>y</i>", "new": "z"}])
    assert out == "z", "a span from the very start to the very end"


def test_quotes_dashes_and_guillemets_are_one_at_the_punctuation_tier():
    html = "<h1 class='title'>“Fresh” — daily</h1>\n<p>«مرحبا»</p>"
    out, why, note = vrun.apply_changes(html, [{"old": '<h1 class="title">"Fresh" - daily</h1>', "new": "<h1>x</h1>"},
                                               {"old": '"مرحبا"', "new": "«أهلا»"}])
    assert why is None and out == "<h1>x</h1>\n<p>«أهلا»</p>"
    assert note.count("matched only ignoring spaces and punctuation") == 2 and "Change 2" in note


def test_arabic_that_misses_by_marks_letter_forms_or_its_comma_is_found():
    html = "<p>وَنَطْمَحُ إلى المزيد</p>\n<p>مرحباً، بكم في مكتبة على النيل</p>"
    for old, new, line in [
        ("ونطمح", "ونسعى", "<p>ونسعى إلى المزيد</p>"),
        ("الى المزيد", "للأفضل", "<p>وَنَطْمَحُ للأفضل</p>"),
        ("مرحبا, بكم", "أهلاً بكم", "<p>أهلاً بكم في مكتبة على النيل</p>"),
        ("مكتبه علي", "دار على", "<p>مرحباً، بكم في دار على النيل</p>"),
    ]:
        out, why, note = vrun.apply_changes(html, [{"old": old, "new": new}])
        assert why is None and line in out.splitlines(), (old, out)
        assert "ignoring spaces, punctuation and Arabic marks" in note
    _, _, note = vrun.apply_changes(html, [{"old": "ونطمح", "new": "x"}])
    assert "(the file had 'وَنَطْمَحُ')" in note


def test_a_looser_match_found_twice_is_refused_unless_line_or_all_picks():
    html = "<i>a  b</i>\n<i>a\tb</i>"
    out, why, _ = vrun.apply_changes(html, [{"old": "<i>a b</i>", "new": "<i>c</i>"}])
    assert out is None and "ignoring spaces it occurs 2 times" in why
    assert "line 1: '<i>a  b</i>'" in why and "line 2: '<i>a\\tb</i>'" in why
    out, why, note = vrun.apply_changes(html, [{"old": "<i>a b</i>", "new": "<i>c</i>", "line": 2}])
    assert out == "<i>a  b</i>\n<i>c</i>" and "'<i>a\\tb</i>'" in note
    out, _, _ = vrun.apply_changes(html, [{"old": "<i>a b</i>", "new": "<i>c</i>", "all": True}])
    assert out == "<i>c</i>\n<i>c</i>"
    out, _, _ = vrun.apply_changes(html, [{"old": "<i>a b</i>", "new": "<i>c</i>", "line": 3}])
    assert out is None


def test_a_miss_lists_the_closest_lines_as_written_with_their_numbers():
    html = ('<h1 id="title">Fresh bread daily</h1>\n<p id="sub">Baked every morning</p>\n'
            '<h2 id="t2">Fresh bread weekly</h2>\n<p>وَنَطْمَحُ إلى المزيد دائماً</p>')
    out, why, _ = vrun.apply_changes(html, [{"old": "<h1 id='title'>Fresh loaves each day</h1>", "new": "x"}])
    assert out is None and why.startswith("change 1: the old text is not in the composition, even ignoring spaces")
    assert "line 1: '<h1 id=\"title\">Fresh bread daily</h1>'" in why and "line 3:" in why and "line 2:" not in why
    _, why, _ = vrun.apply_changes(html, [{"old": "<p>ونطمح للمزيد دائما</p>", "new": "x"}])
    assert "line 4: '<p>وَنَطْمَحُ إلى المزيد دائماً</p>'" in why, "compared without marks, shown as the file has it"


def test_the_edit_report_says_when_the_old_text_was_found_only_loosely(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    _run({"action": "write", "name": "e", "html": COMP.replace(">Hi<", ">وَنَطْمَحُ<")}, _ws(tmp_path))
    out = _run({"action": "edit", "name": "e", "changes": [{"old": "ونطمح", "new": "نسعى"}]}, _ws(tmp_path))
    assert ">نسعى<" in (tmp_path / "videos" / "e.video.html").read_text(encoding="utf-8")
    assert out["_model"][-1]["text"].startswith("Edited videos/e.video.html (1 change). Change 1 matched only "
                                                "ignoring spaces, punctuation and Arabic marks (the file had 'وَنَطْمَحُ').")


def test_a_stock_clip_is_read_without_listening_for_speech_and_the_report_says_so(monkeypatch, tmp_path):
    from cycls._agent.video import report, stock

    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    fake = FakeFootage(monkeypatch)
    svc.result = {"state": "done", "kind": "ingest", "info": INFO, "sheet": SHEET}

    async def find(root, query, *, orientation=None, pick=0, timing=None):
        _clip(root, "videos/footage/sea-1.mp4")
        return "videos/footage/sea-1.mp4", "Video by Ana on Pexels.", []
    monkeypatch.setattr(stock, "find", find)
    _run({"action": "footage", "stock": "sea"}, _ws(tmp_path))
    _clip(tmp_path, "uploads/interview.mp4", data=b"\x00\x00\x00\x18ftypmp42" + b"mine" * 200)
    _run({"action": "footage", "path": "uploads/interview.mp4"}, _ws(tmp_path))
    assert [i["transcribe"] for i in fake.ingests] == [False, True], "the person's own clip is still listened to"
    assert stock.fetched("videos/footage/perfume-bottle-on-black-silk-123456.mp4")
    assert not stock.fetched("videos/footage/mine.mp4") and not stock.fetched("uploads/sea-1.mp4")
    quiet = {k: v for k, v in INFO.items() if k != "transcript"} | {"listened": False}
    text = report.footage_text("videos/footage/sea-1.mp4", quiet)
    assert "not listened to for speech" in text and "Nobody is heard" not in text


def test_the_end_card_says_the_brand_from_its_kit_and_a_video_without_one_is_told(monkeypatch, tmp_path):
    from cycls._agent.video import brand
    _kit(tmp_path)
    yaml = tmp_path / "brand" / "brand.yaml"
    yaml.write_text(yaml.read_text(encoding="utf-8") + 'entity_name: "Najd Coffee"\nentity_name_ar: "قهوة نجد"\n'
                    'source_url: "https://www.najd.sa/"\n', encoding="utf-8")
    assert brand.identity(tmp_path) == {"name": "Najd Coffee", "link": "najd.sa"}
    assert brand.identity(tmp_path, arabic=True)["name"] == "قهوة نجد"
    assert "piece: \"end-card\"" in brand.end_hint(tmp_path, COMP)
    assert brand.end_hint(tmp_path, COMP.replace("Hi", '<img src="brand/logo.png">')) == ""      # it ends on the logo
    assert brand.end_hint(tmp_path, COMP.replace("Hi", '<div class="clip scene card end-card"></div>')) == ""
    yaml.write_text(yaml.read_text(encoding="utf-8") + 'video_outro: "none"\n', encoding="utf-8")
    assert brand.end_hint(tmp_path, COMP) == ""                                                   # the brand asked for none
    assert "end card" not in brand.video_note(tmp_path)

    # motion end-card: the kit fills the logo, the Arabic name of an Arabic video and the website
    yaml.write_text(yaml.read_text(encoding="utf-8").replace('video_outro: "none"\n', ""), encoding="utf-8")
    assert "every video ends on its end card" in brand.video_note(tmp_path)
    _on(monkeypatch)
    FakeService(monkeypatch)
    VIDEO_LOADED.set(True)
    import cycls._agent.video as video_pkg
    sent = []

    async def piece(workspace, html, piece_name, at, variables):
        sent.append((piece_name, variables))
        return {"html": html.replace("</div>\n</body>", '<div id="end" class="clip scene card end-card"></div></div>\n</body>'),
                "id": "end", "start": 6, "length": 3.6, "duration": 9.6, "sting": "chime", "look": "editorial"}
    monkeypatch.setattr(video_pkg, "piece", piece)
    arabic = COMP.replace('<html lang="en">', '<html lang="ar">') if '<html lang="en">' in COMP else COMP.replace("<html", '<html lang="ar"', 1)
    assert "Saved" in _text(_run({"action": "write", "name": "promo", "html": arabic}, _ws(tmp_path)))
    out = _text(_run({"action": "motion", "name": "promo", "piece": "end-card", "vars": {"line": "اطلب الآن"}}, _ws(tmp_path)))
    assert sent and sent[0][0] == "end-card"
    assert sent[0][1]["logo"] == "brand/logo.png" and sent[0][1]["name"] == "قهوة نجد" and sent[0][1]["link"] == "najd.sa"
    assert sent[0][1]["line"] == "اطلب الآن"
    assert "Added the end card" in out and "the video is now 9.6 s long" in out and "a soft chime" in out
    # the name left out on purpose (the logo says it) stays out
    sent.clear()
    _run({"action": "motion", "name": "promo", "piece": "end-card", "vars": {"name": ""}}, _ws(tmp_path))
    assert sent[0][1]["name"] == ""


def test_a_scene_the_look_moved_off_a_face_is_a_note_not_an_issue():
    from cycls._agent.video import report
    note = {"code": "kept_off_face", "severity": "info", "selector": "#s1", "time": 0,
            "message": "#s1 is shown in the middle, not at the top as written: there its words would cover a face.",
            "fixHint": 'Nothing to fix: the look keeps faces clear. Add data-face="keep" to keep it.'}
    warn = {"code": "contrast_aa_failure", "severity": "warning", "message": "Contrast is 2.7:1."}
    alone = report.findings_text([note], title="Browser check")
    # the render reply asks for a fix unless it reads "no issues": a note alone keeps it at that
    assert alone.startswith("Browser check: no issues.") and "Done on purpose by the look" in alone
    assert "#s1 is shown in the middle" in alone and 'data-face="keep"' in alone and "Fix:" not in alone
    both = report.findings_text([note, warn], title="Browser check")
    assert both.startswith("Browser check: 0 errors, 1 warning.") and "contrast_aa_failure" in both
    assert both.index("contrast_aa_failure") < both.index("Done on purpose") and "kept_off_face" not in both
    assert report.findings_text([], title="Browser check") == ""


def test_music_follows_the_pace_asked_for(monkeypatch):
    from cycls._agent.video import contract as cm
    tracks = [
        {"id": "slow-up", "title": "A", "mood": ["upbeat"], "bpm": 78, "beat": {"every": 0.769, "first": 0}, "duration": 120},
        {"id": "quick-up", "title": "B", "mood": ["upbeat"], "bpm": 128, "beat": {"every": 0.469, "first": 0}, "duration": 120},
        {"id": "calm-slow", "title": "C", "mood": ["calm"], "bpm": 72, "beat": {"every": 0.833, "first": 0}, "duration": 120},
        {"id": "calm-quick", "title": "D", "mood": ["calm"], "bpm": 124, "beat": {"every": 0.484, "first": 0}, "duration": 120},
        {"id": "biz-120", "title": "E", "mood": ["corporate"], "bpm": 120, "beat": {"every": 0.5, "first": 0}, "duration": 120},
        {"id": "biz-90", "title": "F corporate cue", "mood": ["corporate"], "bpm": 90, "beat": {"every": 0.667, "first": 0},
         "duration": 120, "desc": "corporate cue"},
    ]
    monkeypatch.setattr(cm, "cached", lambda: {"data": {"music": tracks}})
    first = lambda q: vrun._music(q, 10).split("\n- ", 2)[1].split(":", 1)[0]   # noqa: E731
    assert first("energetic") == "quick-up"            # upbeat both; the quick one first for the pace
    assert first("calm") == "calm-slow"
    out = vrun._music("energetic", 10)
    assert "a tempo of 112-150 bpm first for the pace asked" in out
    assert first("120 bpm corporate") == "biz-120"     # a tempo named outright beats a word more in the description
    assert first("corporate") == "biz-90"               # no pace asked: the words decide, as before
    assert "tempo of" not in vrun._music("corporate", 10)


def test_the_editor_gets_the_brands_name_and_website_for_its_end_card(tmp_path):
    from cycls._agent.video import editor
    (tmp_path / "brand").mkdir()
    (tmp_path / "brand" / "brand.yaml").write_text(
        'entity_name: "Cycls Clinic"\nentity_name_ar: "عيادة سايكلز"\nsource_url: "https://www.cycls.ai/"\n', encoding="utf-8")
    en = editor._brand(tmp_path, '<html lang="en"><body>Hello</body></html>')
    assert en["name"] == "Cycls Clinic" and en["link"] == "cycls.ai"
    ar = editor._brand(tmp_path, '<html lang="ar" dir="rtl"><body>مرحبا</body></html>')
    assert ar["name"] == "عيادة سايكلز"
    assert editor._brand(tmp_path / "nowhere", "") is None


def test_words_burned_into_a_clip_are_said_with_it():
    from cycls._agent.video import report
    caps = {"v": 1, "kind": "captions", "y0": 0.78, "y1": 0.84, "from": 0, "to": 8, "share": 0.94, "changes": 3}
    [line] = report.burned_lines(caps)
    assert line.startswith("Captions are already burned into this clip, near the bottom (78–84% down the frame, 0–8 s)")
    assert "Don't lay captions of your own over this stretch" in line
    [fixed] = report.burned_lines({**caps, "kind": "text", "y0": 0.05, "y1": 0.1})
    assert fixed.startswith("A fixed line of text is burned into this clip, near the top")
    assert report.burned_lines(None) == [] and report.burned_lines({"kind": "other"}) == []
    info = {"duration": 8, "width": 1080, "height": 1920, "burned": caps}
    assert "Captions are already burned into this clip" in report.footage_text("uploads/a.mp4", info)


def test_a_piece_of_a_clip_the_edge_drops_with_a_bare_408_is_sent_again(monkeypatch, tmp_path):
    """Three stock clips failed whole on one "408: Missing request, possibly due to expiry or cancellation" (2026-11-17)."""
    _on(monkeypatch)
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x" * 1000)
    calls = []

    def edge(r):
        calls.append(r.url.params.get("offset"))
        if len(calls) == 1:
            return httpx.Response(408, text="Missing request, possibly due to expiry or cancellation")
        return httpx.Response(200, json={"state": "uploaded"})

    _transport(monkeypatch, edge)
    assert asyncio.run(client.send_clip(_ws(tmp_path), clip, "ab" * 32)) == (1000, True)
    assert calls == ["0", "0"]
    _transport(monkeypatch, lambda r: httpx.Response(408, json={"error": "The door's own 408."}))
    with pytest.raises(RuntimeError, match="door's own"):
        asyncio.run(client.send_clip(_ws(tmp_path), clip, "ab" * 32))           # the door's own answer is not retried


def test_a_zoom_region_is_read_however_its_four_numbers_are_written():
    from cycls._agent.video.run import _zoom
    assert _zoom("x,y: 0,700,1080,600") == "0,700,1080,600"          # as a real chat sent it
    assert _zoom("0 700 1080 600") == "0,700,1080,600"
    assert _zoom("x=0, y=700, w=1080, h=600") == "0,700,1080,600"
    assert _zoom("#s4 .hl") == "#s4 .hl" and _zoom(".cap") == ".cap" and _zoom(None) == ""
    assert _zoom("#s1 > div:nth-of-type(2)") == "#s1 > div:nth-of-type(2)"     # a selector with digits stays one


def test_a_search_about_a_gulf_subject_is_offered_the_picked_clips_first(monkeypatch, tmp_path):
    """stock_picks.py: "arabic coffee" mostly finds Turkish coffee in handled cups on Pexels; the dallah and finjan clips
    picked by eye come first, in the asked orientation first, then what the search found; other searches are as they were."""
    from cycls._agent.video import stock, stock_picks

    monkeypatch.setenv("PEXELS_API_KEY", "pexels-key")
    mp4 = lambda w, h, link: {"file_type": "video/mp4", "width": w, "height": h, "link": link}  # noqa: E731
    clip = lambda i, w, h, words: {"id": i, "duration": 12, "width": w, "height": h, "user": {"name": "N"},  # noqa: E731
                                   "url": f"https://www.pexels.com/video/{words}-{i}/",
                                   "video_files": [mp4(w, h, f"https://videos.pexels.com/video-files/{i}/hd.mp4")]}
    monkeypatch.setattr(stock_picks, "CLIPS", {"coffee": [clip(901, 1920, 1080, "person-pouring-coffee-into-dallah"),
                                                          clip(902, 1080, 1920, "man-pouring-from-dallah")]})
    found = {"videos": [clip(1, 1080, 1920, "turkish-coffee-in-a-cup"), clip(902, 1080, 1920, "man-pouring-from-dallah")]}

    async def search(query, orientation, per_page):
        return found

    async def download(url, dest):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"clip")
        return 4
    monkeypatch.setattr(stock, "_search", search)
    monkeypatch.setattr(stock, "_download", download)
    rel, _, others = asyncio.run(stock.find(tmp_path, "arabic coffee pouring", orientation="portrait"))
    assert rel == "videos/footage/arabic-coffee-pouring-902.mp4" and stock.fetched(rel)        # the vertical pick first
    assert others == ["1: person pouring coffee into dallah (12 s, 1920x1080)", "2: turkish coffee in a cup (12 s, 1080x1920)"]
    rel, _, others = asyncio.run(stock.find(tmp_path, "iced coffee over ice", orientation="portrait"))
    assert rel == "videos/footage/iced-coffee-over-ice-1.mp4" and len(others) == 1               # no Gulf subject: as before
    assert stock_picks.topics("dating couple having coffee") == [] and stock_picks.topics("saudi coffee dallah") == ["coffee"]

    async def refused(query, orientation, per_page):
        raise httpx.HTTPStatusError("429 Too Many Requests", request=httpx.Request("GET", stock.SEARCH),
                                    response=httpx.Response(429))
    monkeypatch.setattr(stock, "_search", refused)
    rel, _, others = asyncio.run(stock.find(tmp_path, "saudi coffee dallah", orientation="landscape"))
    assert rel == "videos/footage/saudi-coffee-dallah-901.mp4" and len(others) == 1       # Pexels refused: the picks alone
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(stock.find(tmp_path, "waves on rocks"))                                # no picks: the refusal stands


# ---- a clip too long to use whole: cut -----------------------------------------------------------

def test_a_clip_too_long_to_use_whole_is_not_made_ready_and_the_model_is_told_to_cut_it(monkeypatch, tmp_path):
    """An hour's YouTube video (2026-11-29, a car channel's shorts): the door says so before any GPU, and the model is
    told how to have the moments it needs cut from it."""
    _on(monkeypatch)
    FakeService(monkeypatch)
    FakeFootage(monkeypatch)

    async def too_long(ws, sha, **kw):
        raise video.TooLong("The clip runs 59:58", 3597.7, 600)
    monkeypatch.setattr(video, "ingest", too_long)
    _clip(tmp_path, "uploads/full.mp4")
    text = _text(_run({"action": "footage", "path": "uploads/full.mp4"}, _ws(tmp_path)))
    assert text.startswith("uploads/full.mp4 runs 59:58: too long to use whole") and "Error" not in text
    assert '{"action": "cut", "path": "uploads/full.mp4", "parts": [{"from": "17:30", "to": "18:15"' in text


def test_times_are_read_as_seconds_mm_ss_or_h_mm_ss():
    assert vrun._seconds("17:30") == 1050 and vrun._seconds("1:02:03") == 3723 and vrun._seconds(95) == 95
    assert vrun._seconds("62.5") == 62.5 and vrun._seconds("0:07.5") == 7.5
    for bad in ("", "x", "1:2:3:4", "-5", -1, True, None, "5:-3"):
        assert vrun._seconds(bad) is None, bad


def test_cut_sends_the_long_clip_once_and_each_part_becomes_a_clip_made_ready_and_described(monkeypatch, tmp_path):
    _on(monkeypatch)
    svc = FakeService(monkeypatch)
    ff = FakeFootage(monkeypatch)
    sha = _clip(tmp_path, "uploads/full.mp4")
    parts, cuts = set(), []

    async def clip_state(ws, s, *, sheet=False):
        return {"state": "uploaded", "at": 30} if s in parts else {"state": "none", "at": 0}

    async def cut_clip(ws, s, start, end, dest, scratch):
        data = b"\x00\x00\x00\x18ftypmp42" + f"part {start}".encode()
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(data)
        parts.add(hashlib.sha256(data).hexdigest())
        cuts.append((s, start, end, Path(dest).relative_to(tmp_path).as_posix()))
        return {"sha": hashlib.sha256(data).hexdigest(), "from": start - 2, "duration": 3597.7, "bytes": len(data)}
    monkeypatch.setattr(video, "clip_state", clip_state)
    monkeypatch.setattr(video, "cut_clip", cut_clip)
    svc.result = {"state": "done", "kind": "ingest", "info": INFO, "sheet": SHEET}
    out = _run({"action": "cut", "path": "uploads/full.mp4", "parts": [
        {"from": "17:30", "to": "18:15", "name": "advice"}, {"from": 2170, "to": "40:50", "name": "sandstorm"}]},
        _ws(tmp_path))
    assert ff.sent == [{"path": "full.mp4", "sha": sha, "at": 0}]          # the long clip once; the parts are there
    assert sorted(cuts) == [(sha, 1050.0, 1095.0, "videos/footage/advice.mp4"),
                            (sha, 2170.0, 2450.0, "videos/footage/sandstorm.mp4")]
    assert sorted(i["sha"] for i in ff.ingests) == sorted(parts)            # each part made ready, the long clip never
    text = _text(out)
    assert text.startswith("Cut 2 parts from uploads/full.mp4 (59:58 long)")
    assert "- videos/footage/advice.mp4: 17:28–18:15 of uploads/full.mp4 (it begins 2.0 s before the 17:30 asked" in text
    assert "Made ready: videos/footage/sandstorm.mp4" in text
    assert sum(1 for b in out["_model"] if b.get("type") == "image") == 2       # a sheet for each part


def test_a_cut_says_what_is_wrong_with_its_parts_before_sending_anything(monkeypatch, tmp_path):
    _on(monkeypatch)
    FakeService(monkeypatch)
    ff = FakeFootage(monkeypatch)
    _clip(tmp_path, "uploads/full.mp4")
    ws = _ws(tmp_path)
    for parts, said in (([], "cut needs parts"), ([{"from": "5:00", "to": "4:00"}], "from before to"),
                        ([{"from": 1, "to": 9, "name": "a"}, {"from": 20, "to": 30, "name": "a"}], "a name of its own"),
                        ([{"from": i, "to": i + 5} for i in range(7)], "at most 6 parts")):
        assert said in _text(_run({"action": "cut", "path": "uploads/full.mp4", "parts": parts}, ws)), said
    assert "is not a file" in _text(_run({"action": "cut", "path": "uploads/none.mp4", "parts": [{"from": 1, "to": 9}]}, ws))
    assert ff.sent == []


def test_cut_clip_saves_the_part_the_door_sends_and_says_where_it_begins(monkeypatch, tmp_path):
    import httpx
    _on(monkeypatch)
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, json.loads(request.content)))
        if json.loads(request.content)["start"] > 100:
            return httpx.Response(422, json={"error": "A part lies between 0 and 1:40.", "refused": "cut"})
        return httpx.Response(200, content=b"PART", headers={"x-piece-sha": "p" * 64, "x-piece-from": "48.5",
                                                               "x-clip-duration": "100.0"})
    vclient = _door(monkeypatch, handler)

    async def go():
        got = await vclient.cut_clip(_ws(tmp_path), "s" * 64, 50, 80, tmp_path / "videos/footage/a.mp4", tmp_path / ".tmp")
        with pytest.raises(vclient.Refused, match="lies between"):
            await vclient.cut_clip(_ws(tmp_path), "s" * 64, 150, 160, tmp_path / "videos/footage/b.mp4", tmp_path / ".tmp")
        return got
    got = asyncio.run(go())
    assert got == {"sha": "p" * 64, "from": 48.5, "duration": 100.0, "bytes": 4}
    assert (tmp_path / "videos/footage/a.mp4").read_bytes() == b"PART" and not (tmp_path / "videos/footage/b.mp4").exists()
    assert seen[0] == ("POST", f"/v1/assets/{'s' * 64}/cut", {"start": 50, "end": 80})
    assert not list((tmp_path / ".tmp").iterdir())                            # no temp file left behind
