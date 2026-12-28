"""The connector-facing seams: MCP.client_factory / MCP.hooks, the cycls.connect surface, and the OAuth
callback's handling of a provider's refusal."""
import asyncio
import time
import types
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse
import pytest
import cycls
from cycls._agent import connectors as c, credentials, mcp as m
from cycls._app.db import workspace

from connectors_test import _app, _google


def _tool(name): return SimpleNamespace(name=name, description="d", title=None, input_schema={"type": "object"}, annotations=None)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    m._discovered.clear(); m._asking.clear()
    monkeypatch.setenv("CYCLS_SECRET_KEY", "k1")
    monkeypatch.setenv("GID", "cid"); monkeypatch.setenv("GSECRET", "shh")


# --- MCP transport ---------------------------------------------------------------------------

def test_default_transport_is_called_exactly_as_before():
    listed, called = AsyncMock(return_value=[_tool("a")]), AsyncMock(return_value="ok")
    with patch.object(m, "_list", listed), patch.object(m, "_call", called):
        _, handlers, _ = asyncio.run(m.MCP("https://x/mcp").name("s").discover())
        asyncio.run(handlers["s_a"]({}, None))
    listed.assert_awaited_once_with("https://x/mcp", {})
    called.assert_awaited_once_with("https://x/mcp", {}, "a", {})


def test_client_factory_serves_discovery_calls_and_prompts_and_survives_copies():
    f = lambda **kw: None
    listed, called, prompts = AsyncMock(return_value=[_tool("a")]), AsyncMock(return_value="ok"), AsyncMock(return_value=[])
    with patch.object(m, "_list", listed), patch.object(m, "_call", called), patch.object(m, "_list_prompts", prompts):
        srv = m.MCP("https://x/mcp").name("s").client_factory(f).token("t")   # a later copy keeps it
        _, handlers, _ = asyncio.run(srv.discover())
        asyncio.run(handlers["s_a"]({"q": 1}, None))
        asyncio.run(srv.prompts())
    h = {"Authorization": "Bearer t"}
    listed.assert_awaited_once_with("https://x/mcp", h, client=f)
    called.assert_awaited_once_with("https://x/mcp", h, "a", {"q": 1}, client=f)
    prompts.assert_awaited_once_with("https://x/mcp", h, client=f)


def test_the_sdk_enters_and_closes_the_factory_client_even_when_the_call_fails():
    events = []

    class Client:
        async def __aenter__(self): events.append("open"); return self
        async def __aexit__(self, *a): events.append("close")

    def factory(*, url, headers, timeout):
        events.append(("factory", url, headers["Authorization"], timeout.read))
        return Client()

    def boom(*a, **k): raise RuntimeError("no transport")
    with patch("mcp.client.streamable_http.streamable_http_client", boom):
        with pytest.raises(RuntimeError):
            asyncio.run(m._list("https://x/mcp", {"Authorization": "Bearer t"}, factory))
    assert events == [("factory", "https://x/mcp", "Bearer t", 300.0), "open", "close"]


def test_two_servers_discovered_at_once_each_use_their_own_client():
    seen = {}

    async def fake(url, headers, client=None):
        await asyncio.sleep(0)
        seen[url] = client
        return [_tool("a")]

    async def go():
        a = m.MCP("https://a/mcp").client_factory("fa")
        b = m.MCP("https://b/mcp").client_factory("fb")
        await asyncio.gather(a.tools(), b.tools())

    with patch.object(m, "_list", fake):
        asyncio.run(go())
    assert seen == {"https://a/mcp": "fa", "https://b/mcp": "fb"}


# --- MCP hooks -------------------------------------------------------------------------------

def test_tool_hooks_filter_and_allow_still_applies():
    with patch.object(m, "_list", AsyncMock(return_value=[_tool("a"), _tool("b"), _tool("c")])):
        srv = m.MCP("https://x/mcp").name("s").allow("a", "b").hooks(tools=lambda ts, **_: [t for t in ts if t.name != "a"])
        assert [t.name for t in asyncio.run(srv.tools())] == ["b"]
        m._discovered.clear()
        wide = m.MCP("https://x/mcp").name("s").allow("a").hooks(tools=lambda ts, **_: ts)   # a hook cannot widen `.allow`
        assert [t.name for t in asyncio.run(wide.tools())] == ["a"]


def test_a_handler_hook_sits_inside_the_connector_grant_and_per_tool_policy(tmp_path):
    """Policy wraps what discovery built, so a custom handler runs only after the person's per-tool choice:
    `never` removes the tool; `ask` stops before the hook is reached; `allow` runs the hook."""
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    asyncio.run(credentials.put(ws, "google", {"access_token": "tok", "refresh_token": "r", "expires_at": 9e12}))
    ran = []

    def wrap(raw, call):
        async def hooked(inp, ctx):
            ran.append(raw)
            return await call(inp, ctx)
        return hooked

    srv = m.MCP("https://x/mcp").name("s").connector(_google()).hooks(handler=wrap)
    from cycls._agent.tools import ToolContext
    ctx = ToolContext("u", ws, "c")
    with patch.object(m, "_list", AsyncMock(return_value=[_tool("a"), _tool("b"), _tool("gone")])), \
         patch.object(m, "_call", AsyncMock(return_value="ok")) as called:
        asyncio.run(c.set_permissions(ws, "google", {"s_a": "ask", "s_gone": "never", "s_b": "allow"}))
        schemas, fns, *_ = asyncio.run(c.tools_for(srv, ws))
        assert {s["name"] for s in schemas} == {"s_a", "s_b"} and set(fns) == {"s_a", "s_b"}   # `never` still drops it
        asked = asyncio.run(fns["s_a"]({}, ctx))
        assert ran == [] and not called.await_count and asked != "ok"   # Ask stopped it before the hook ran
        assert asyncio.run(fns["s_b"]({}, ctx)) == "ok" and ran == ["b"]


# --- cycls.connect ---------------------------------------------------------------------------

def test_connect_surface_is_narrow_and_aliases_the_sdk(tmp_path):
    assert set(cycls.connect.__all__) == {"CLIENT_NAME", "approval_key", "verify_state", "open_workspace", "notes",
                                          "get_grant", "put_secret", "delete_grant"}
    assert cycls.connect.approval_key is c.approval_key
    assert cycls.connect.verify_state(c.sign({"c": "x"}, 600, key=c.state_key()))["c"] == "x"   # the state the SDK signed
    with pytest.raises(ValueError):
        cycls.connect.verify_state(c.sign({"c": "x"}, -1, key=c.state_key()))
    ws = cycls.connect.open_workspace("org:u1", tmp_path, base=f"file://{tmp_path}")

    async def go():
        await cycls.connect.put_secret(ws, "n", {"k": 1})
        got = await cycls.connect.get_grant(ws, "n")
        await cycls.connect.delete_grant(ws, "n")
        return got, await cycls.connect.get_grant(ws, "n")

    assert asyncio.run(go()) == (({"k": 1}, False), (None, False))
    for name in ("_permissions/gmail", "_notes/gmail/x", "_pending/x", "a/b", "../x", ""):   # the SDK's own rows, or no name
        with pytest.raises(ValueError):
            asyncio.run(cycls.connect.put_secret(ws, name, {}))
        with pytest.raises(ValueError):
            asyncio.run(cycls.connect.get_grant(ws, name))


def _ws(tmp_path, ws_id=None):
    return workspace("org:u1", tmp_path, base=f"file://{tmp_path}", ws=ws_id)


def _files(tmp_path):
    return sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*.json"))


def test_a_connectors_notes_stay_in_its_own_corner_encrypted(tmp_path):
    notes = cycls.connect.notes(_ws(tmp_path), "gmail")
    asyncio.run(notes.put("confirm/7f2a", {"state": "s3cret"}, ttl=600))
    assert asyncio.run(notes.get("confirm/7f2a")) == {"state": "s3cret"}
    assert _files(tmp_path) == ["org/.secrets/u1/_notes/gmail/confirm/7f2a.json"]     # in the person's own folder
    assert "s3cret" not in (tmp_path / _files(tmp_path)[0]).read_text()               # encrypted like a sign-in
    for bad in ("../x", "/x", "a/../b", ".hidden", "a//b", "x" * 200, "a/b/c/d/e"):
        with pytest.raises(ValueError):
            asyncio.run(notes.get(bad))
    for bad in ("../gmail", "_permissions", "a/b", ""):
        with pytest.raises(ValueError):
            cycls.connect.notes(_ws(tmp_path), bad)
    for ttl in (0, -1, 8 * 86400):                                                    # every note ends, within a week
        with pytest.raises(ValueError):
            asyncio.run(notes.put("k", 1, ttl=ttl))
    with pytest.raises(TypeError):
        asyncio.run(notes.put("k", 1))


def test_notes_are_gone_by_their_time_and_a_write_clears_the_expired(tmp_path):
    notes = cycls.connect.notes(_ws(tmp_path), "gmail")
    asyncio.run(notes.put("old", 1, ttl=600))
    asyncio.run(notes.put("older", 2, ttl=600))
    with patch.object(credentials.time, "time", return_value=time.time() + 601):
        assert asyncio.run(notes.get("old")) is None                                  # past its time: absent, and removed
        asyncio.run(notes.put("new", 3, ttl=600))                                     # a write sweeps the rest
    assert _files(tmp_path) == ["org/.secrets/u1/_notes/gmail/new.json"]


def test_a_claim_has_one_winner_until_it_is_let_go_or_runs_out(tmp_path):
    notes = cycls.connect.notes(_ws(tmp_path), "gmail")

    async def race():
        return await asyncio.gather(*(notes.claim("used/n1", ttl=600) for _ in range(5)))

    assert sorted(asyncio.run(race())) == [False] * 4 + [True]
    assert asyncio.run(notes.get("used/n1")) == {}
    asyncio.run(notes.delete("used/n1"))
    assert asyncio.run(notes.claim("used/n1", ttl=0.2))                               # let go: takeable again
    time.sleep(0.25)
    assert asyncio.run(notes.claim("used/n1", ttl=600))                               # ran out: taken over
    assert not asyncio.run(notes.claim("used/n1", ttl=600))


def test_shared_notes_sit_with_the_teams_sign_ins_and_go_when_the_connector_disconnects(tmp_path):
    ws = _ws(tmp_path, ws_id="t-abc")
    asyncio.run(cycls.connect.put_secret(ws, "hubspot", {"k": 1}, shared=True))
    asyncio.run(cycls.connect.notes(ws, "hubspot", shared=True).put("x", 1, ttl=600))
    asyncio.run(cycls.connect.notes(ws, "slack").put("y", 2, ttl=600))
    assert "org/ws/t-abc/.connectors/_notes/hubspot/x.json" in _files(tmp_path)
    asyncio.run(cycls.connect.delete_grant(ws, "hubspot", shared=True))
    assert _files(tmp_path) == ["org/.secrets/u1/_notes/slack/y.json"]                # its sign-in and notes gone, slack's kept


def test_disconnecting_clears_the_connectors_notes(tmp_path):
    client, ws = _app(tmp_path, _google())
    asyncio.run(credentials.put(ws, "google", {"access_token": "a", "refresh_token": "r", "expires_at": 9e12}))
    asyncio.run(cycls.connect.notes(ws, "google").put("x", 1, ttl=600))
    assert client.delete("/connectors/google").json() == {"ok": True}
    assert asyncio.run(cycls.connect.notes(ws, "google").get("x")) is None and asyncio.run(credentials.get(ws, "google")) is None


# --- OAuth callback --------------------------------------------------------------------------

def _state(client):
    return parse_qs(urlparse(client.post("/connectors/google/authorize").json()["url"]).query)["state"][0]


def test_provider_refusal_spends_the_state_tells_the_opener_and_stores_nothing(tmp_path):
    client, ws = _app(tmp_path, _google())
    st = _state(client)
    r = client.get("/connectors/google/callback", params={"error": "access_denied", "error_description": "<script>x</script>", "state": st})
    assert r.status_code == 400 and "cycls:connect_failed" in r.text and "access_denied" in r.text
    assert "<script>x" not in r.text and "location.origin" in r.text   # provider text never echoed; posted to our own origin
    assert asyncio.run(credentials.get(ws, "google")) is None
    assert client.get("/connectors/google/callback", params={"code": "c", "state": st}).status_code == 400   # spent


def test_refusal_with_a_forged_state_or_free_text_reason(tmp_path):
    client, _ = _app(tmp_path, _google())
    assert client.get("/connectors/google/callback", params={"error": "access_denied", "state": "nope.bad"}).status_code == 400
    r = client.get("/connectors/google/callback", params={"error": "x'+alert(1)+'", "state": _state(client)})
    assert r.status_code == 400 and 'reason:"error"' in r.text and "alert" not in r.text


def test_a_callback_with_neither_code_nor_error_fails_closed(tmp_path):
    client, ws = _app(tmp_path, _google())
    assert client.get("/connectors/google/callback", params={"state": _state(client)}).status_code == 400
    assert asyncio.run(credentials.get(ws, "google")) is None


# --- cache isolation -------------------------------------------------------------------------

def test_default_cache_key_is_unchanged_and_standard_servers_still_share_a_listing():
    listed = AsyncMock(return_value=[_tool("a")])
    with patch.object(m, "_list", listed):
        asyncio.run(m.MCP("https://x/mcp").token("t").tools())
        asyncio.run(m.MCP("https://x/mcp").name("other").token("t").tools())
    assert list(m._discovered) == [("https://x/mcp", "t")] and listed.await_count == 1


def test_servers_with_different_client_factories_never_share_a_listing():
    seen = []

    async def fake(url, headers, client=None):
        seen.append(client)
        return [_tool(f"via_{client}")]

    with patch.object(m, "_list", fake):
        a = m.MCP("https://x/mcp").token("t").client_factory("fa")
        b = m.MCP("https://x/mcp").token("t").client_factory("fb")
        plain = m.MCP("https://x/mcp").token("t")
        assert [t.name for t in asyncio.run(a.tools())] == ["via_fa"]
        assert [t.name for t in asyncio.run(b.tools())] == ["via_fb"]
        assert [t.name for t in asyncio.run(plain.tools())] == ["via_None"]
        assert [t.name for t in asyncio.run(a.name("again").tools())] == ["via_fa"]   # same factory, a copy: shared
    assert seen == ["fa", "fb", None]


def test_prompt_listings_are_isolated_by_factory():
    async def fake(url, headers, client=None):
        return [f"p-{client}-1", f"p-{client}-2"]

    m._prompts.clear()
    with patch.object(m, "_list_prompts", fake):
        a = m.MCP("https://x/mcp").client_factory("fa")
        b = m.MCP("https://x/mcp").client_factory("fb")
        assert asyncio.run(a.prompts()) == ["p-fa-1", "p-fa-2"] and asyncio.run(b.prompts()) == ["p-fb-1", "p-fb-2"]


def test_a_tool_hook_does_not_poison_the_shared_listing():
    listed = AsyncMock(return_value=[_tool("a"), _tool("b")])
    with patch.object(m, "_list", listed):
        narrow = m.MCP("https://x/mcp").hooks(tools=lambda ts, **_: ts[:1])
        assert [t.name for t in asyncio.run(narrow.tools())] == ["a"]
        assert [t.name for t in asyncio.run(m.MCP("https://x/mcp").tools())] == ["a", "b"] and listed.await_count == 1


# --- hooks and the public surface keep the grant, the approval and the person's own credentials ---

def _hooked(tmp_path, names):
    ws1 = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    ws2 = workspace("org:u2", tmp_path, base=f"file://{tmp_path}")
    for ws, tok in ((ws1, "tok-1"), (ws2, "tok-2")):
        asyncio.run(credentials.put(ws, "google", {"access_token": tok, "refresh_token": "r", "expires_at": 9e12}))
    srv = m.MCP("https://x/mcp").name("s").connector(_google()).hooks(handler=lambda raw, call: call)
    return ws1, ws2, srv


def test_a_hooked_call_carries_only_its_own_callers_grant(tmp_path):
    from cycls._agent.tools import ToolContext
    ws1, ws2, srv = _hooked(tmp_path, ["a"])
    sent = []

    async def fake_call(url, headers, name, args, client=None):
        sent.append(headers["Authorization"])
        return "ok"

    with patch.object(m, "_list", AsyncMock(return_value=[_tool("a")])), patch.object(m, "_call", fake_call):
        _, fns1, *_ = asyncio.run(c.tools_for(srv, ws1))
        _, fns2, *_ = asyncio.run(c.tools_for(srv, ws2))
        async def both():
            await asyncio.gather(fns1["s_a"]({}, ToolContext("u1", ws1, "c")), fns2["s_a"]({}, ToolContext("u2", ws2, "c")))
        asyncio.run(both())
    assert sorted(sent) == ["Bearer tok-1", "Bearer tok-2"]
    assert asyncio.run(cycls.connect.get_grant(ws1, "google"))[0]["access_token"] == "tok-1"   # the public read is per workspace too


def test_a_hooked_ask_tool_runs_once_approved_and_the_grant_check_stays_inside_the_hook(tmp_path):
    from cycls._agent.tools import ToolContext
    ws1, ws2, srv = _hooked(tmp_path, ["a"])
    ran = []
    srv = srv.hooks(handler=lambda raw, call: (lambda inp, ctx: (ran.append(raw), call(inp, ctx))[1]))
    stranger = workspace("org:u3", tmp_path, base=f"file://{tmp_path}")   # holds no grant
    with patch.object(m, "_list", AsyncMock(return_value=[_tool("a")])), patch.object(m, "_call", AsyncMock(return_value="ok")):
        asyncio.run(c.set_permissions(ws1, "google", {"s_a": "ask"}))
        _, fns, *_ = asyncio.run(c.tools_for(srv, ws1))
        key = c.approval_key("s_a", {})
        assert asyncio.run(fns["s_a"]({}, ToolContext("u1", ws1, "c", frozenset({key})))) == "ok" and ran == ["a"]
        out = asyncio.run(srv._handler("a")({}, ToolContext("u3", stranger, "c")))   # the hook wraps the SDK's call: the grant check inside it still answers with the card
    assert out["action"] == "connect" and ran == ["a", "a"]


# --- addressed OAuth: a person's own address and their own token, together -------------------------

class _Addressed(c.OAuth2):
    """A customer-hosted MCP behind OAuth: the address is per person, and so is the token. `bearer` answers only
    for the grant's own address, as a connector must."""
    addressed = True

    async def endpoint(self, ws):
        row, _ = await credentials.find(ws, f"_address/{self.name}")
        return (row or {}).get("url")

    async def bearer(self, ws):
        url, (grant, _) = await self.endpoint(ws), await credentials.find(ws, self.name)
        return grant["access_token"] if url and grant and grant.get("mcp") == url else None


def _addressed():
    return _Addressed("acme", authorize="a", token="t", client_id="i", secret="s", mcp="https://address.invalid/mcp")


def _person(tmp_path, who, url, token=None):
    ws = workspace(who, tmp_path, base=f"file://{tmp_path}")
    if url:
        asyncio.run(credentials.put(ws, "_address/acme", {"url": url}))
    if token:
        asyncio.run(credentials.put(ws, "acme", {"access_token": token, "refresh_token": "r", "expires_at": 9e12, "mcp": url}))
    return ws


def _ctx(ws, user="u"):
    from cycls._agent.tools import ToolContext
    return ToolContext(user, ws, "c")


def test_an_addressed_oauth_call_sends_each_persons_token_to_their_own_address_only(tmp_path):
    one = _person(tmp_path, "org:u1", "https://one.example/mcp", "tok-1")
    two = _person(tmp_path, "org:u2", "https://two.example/mcp", "tok-2")
    sent = []

    async def fake_call(url, headers, name, args, client=None):
        await asyncio.sleep(0)
        sent.append((url, headers["Authorization"]))
        return "ok"

    srv = m.MCP().name("acme").connector(_addressed())
    handler = srv._handler("search")
    with patch.object(m, "_call", fake_call):
        async def both():
            await asyncio.gather(handler({}, _ctx(one, "u1")), handler({}, _ctx(two, "u2")))
        asyncio.run(both())
    assert sorted(sent) == [("https://one.example/mcp", "Bearer tok-1"), ("https://two.example/mcp", "Bearer tok-2")]


def test_an_addressed_oauth_call_needs_both_an_address_and_a_token(tmp_path):
    sent = AsyncMock(return_value="ok")
    srv = m.MCP().name("acme").connector(_addressed())
    with patch.object(m, "_call", sent):
        no_address = _person(tmp_path, "org:a", None)
        no_token = _person(tmp_path, "org:b", "https://b.example/mcp")
        for ws in (no_address, no_token):
            assert asyncio.run(srv._handler("search")({}, _ctx(ws)))["action"] == "connect"
    assert not sent.await_count   # nothing was sent, and above all no address-only request


def test_a_token_never_follows_an_address_that_changed_between_the_two_reads(tmp_path):
    ws = _person(tmp_path, "org:u1", "https://old.example/mcp", "tok-old")
    o, reads = _addressed(), []

    async def moving(_ws):   # the first read is the old address, every later one the new
        reads.append(1)
        return "https://old.example/mcp" if len(reads) == 1 else "https://new.example/mcp"

    o.endpoint = moving
    assert asyncio.run(c.resolve(o, ws)) == (None, None)
    sent, srv = AsyncMock(return_value="ok"), m.MCP().name("acme").connector(o)
    reads.clear()
    with patch.object(m, "_call", sent):
        assert asyncio.run(srv._handler("search")({}, _ctx(ws)))["action"] == "connect"
    assert not sent.await_count


def test_a_grant_for_another_address_is_not_sent_to_the_current_one(tmp_path):
    ws = _person(tmp_path, "org:u1", "https://old.example/mcp", "tok-old")
    asyncio.run(credentials.put(ws, "_address/acme", {"url": "https://new.example/mcp"}))   # moved; the grant is the old one's
    sent = AsyncMock(return_value="ok")
    with patch.object(m, "_call", sent):
        assert asyncio.run(m.MCP().name("acme").connector(_addressed())._handler("s")({}, _ctx(ws)))["action"] == "connect"
    assert not sent.await_count


def test_a_key_style_address_and_a_plain_oauth_server_are_called_as_before(tmp_path):
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    asyncio.run(credentials.put(ws, "zid", {"key": "https://mcp.zid.sa/s/abc"}))
    asyncio.run(credentials.put(ws, "google", {"access_token": "g", "refresh_token": "r", "expires_at": 9e12}))
    called = AsyncMock(return_value="ok")
    with patch.object(m, "_call", called):
        asyncio.run(m.MCP().name("z").connector(c.Endpoint("zid", host="zid.sa"))._handler("t")({}, _ctx(ws)))
        asyncio.run(m.MCP("https://x/mcp").name("g").connector(_google())._handler("t")({}, _ctx(ws)))
    assert called.await_args_list[0].args[:2] == ("https://mcp.zid.sa/s/abc", {})   # the address is the credential: no header
    assert called.await_args_list[1].args[:2] == ("https://x/mcp", {"Authorization": "Bearer g"})


def test_the_factory_is_told_the_per_person_address_it_serves(tmp_path):
    told = []

    def factory(*, url, headers, timeout):
        told.append((url, headers.get("Authorization")))
        raise RuntimeError("stop")

    ws = _person(tmp_path, "org:u1", "https://one.example/mcp", "tok-1")
    srv = m.MCP().name("acme").connector(_addressed()).client_factory(factory)
    with pytest.raises(RuntimeError):
        asyncio.run(srv._handler("search")({}, _ctx(ws)))
    assert told == [("https://one.example/mcp", "Bearer tok-1")]


# --- hooks get the context they need, not the token ---------------------------------------------

def test_a_tools_hook_is_told_the_address_and_whether_the_caller_is_connected_never_the_token():
    seen = []

    def hook(found, *, url, connected):
        seen.append((url, connected))
        return found

    srv = m.MCP().name("acme").connector(_addressed()).hooks(tools=hook)
    with patch.object(m, "_list", AsyncMock(return_value=[_tool("a")])):
        asyncio.run(srv.tools("SECRET-TOKEN", "https://one.example/mcp"))
        asyncio.run(srv.tools(None, "https://one.example/mcp"))
    assert seen == [("https://one.example/mcp", True), ("https://one.example/mcp", False)]
    assert "SECRET-TOKEN" not in repr(seen)


def test_a_tools_hook_runs_for_a_server_with_no_address_yet():
    seen = []
    srv = m.MCP().name("acme").hooks(tools=lambda found, *, url, connected: seen.append((found, url, connected)) or [])
    assert asyncio.run(srv.tools()) == [] and seen == [([], None, False)]


# --- no anonymous discovery, no prompt discovery, a listing limit ---------------------------------

def test_an_authenticated_server_asks_nothing_for_a_caller_with_no_grant(tmp_path):
    listed, prompts = AsyncMock(return_value=[_tool("a")]), AsyncMock(return_value=["p"])
    srv = m.MCP("https://x/mcp").name("s").connector(_google()).anonymous(False)
    stranger = workspace("org:nobody", tmp_path, base=f"file://{tmp_path}")
    with patch.object(m, "_list", listed), patch.object(m, "_list_prompts", prompts):
        assert asyncio.run(srv.tools()) == [] and asyncio.run(srv.prompts()) == []
        assert asyncio.run(c.tools_for(srv, stranger))[0] == []
        asyncio.run(c.warm(srv))
        assert not listed.await_count and not prompts.await_count   # not one request
        asyncio.run(credentials.put(stranger, "google", {"access_token": "g", "refresh_token": "r", "expires_at": 9e12}))
        assert [s["name"] for s in asyncio.run(c.tools_for(srv, stranger))[0]] == ["s_a"] and listed.await_count == 1


def test_a_server_lists_anonymously_unless_told_not_to(tmp_path):
    listed = AsyncMock(return_value=[_tool("a")])
    stranger = workspace("org:nobody", tmp_path, base=f"file://{tmp_path}")
    with patch.object(m, "_list", listed):
        got = asyncio.run(c.tools_for(m.MCP("https://x/mcp").name("s").connector(_google()), stranger))
    assert [s["name"] for s in got[0]] == ["s_a"]


def test_prompt_discovery_can_be_switched_off_and_is_then_never_asked():
    prompts = AsyncMock(return_value=["p"])
    with patch.object(m, "_list_prompts", prompts):
        assert asyncio.run(m.MCP("https://x/mcp").hooks(prompts=False).prompts("tok")) == []
        assert not prompts.await_count
        assert asyncio.run(m.MCP("https://x/mcp").prompts("tok")) == ["p"]   # the default is unchanged


def test_a_listing_stops_at_its_limit_and_asks_for_no_further_page():
    pages = [types.SimpleNamespace(tools=[_tool(f"t{i}") for i in range(p * 4, p * 4 + 4)], next_cursor=f"c{p + 1}") for p in range(10)]
    asked = []

    class Session:
        def __init__(self, r, w): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def initialize(self): ...
        async def list_tools(self, params=None):
            asked.append(getattr(params, "cursor", None))
            return pages[len(asked) - 1]

    @asynccontextmanager
    async def session(url, headers, client=None):
        yield None, None

    with patch("mcp.ClientSession", Session), patch.object(m, "_session", session):
        got = asyncio.run(m._list("https://x/mcp", {}, limit=10))
    assert [t.name for t in got] == [f"t{i}" for i in range(10)] and len(asked) == 3   # 4 + 4 + 4 asked, cut to 10


def test_the_limit_reaches_the_discovery_and_is_part_of_the_cache_key():
    seen = []

    async def fake(url, headers, client=None, limit=None):
        seen.append(limit)
        return [_tool("a")]

    with patch.object(m, "_list", fake):
        asyncio.run(m.MCP("https://x/mcp").limit(500).tools("t"))
        asyncio.run(m.MCP("https://x/mcp").tools("t"))   # no limit: its own listing, and called as before
    assert seen == [500, None] and ("https://x/mcp", "t", 500) in m._discovered and ("https://x/mcp", "t") in m._discovered


# --- local tools ----------------------------------------------------------------------------------

def _local_tool(name="crm_leads"):
    from mcp.types import Tool
    return Tool(name=name, description="d", inputSchema={"type": "object"})


def _local_server(ran, grant=True):
    async def run(name, inp, ctx, token, url):
        ran.append((name, token, url))
        return f"{name}:ok"

    return m.MCP().name("z").connector(_google()).local([_local_tool()], run, grant=grant)


def _member(tmp_path, who="org:u1", token="tok"):
    ws = workspace(who, tmp_path, base=f"file://{tmp_path}")
    asyncio.run(credentials.put(ws, "google", {"access_token": token, "refresh_token": "r", "expires_at": 9e12}))
    return ws


def test_a_local_tool_is_listed_and_run_only_for_a_caller_holding_the_grant(tmp_path):
    ran = []
    srv = _local_server(ran)
    stranger = workspace("org:nobody", tmp_path, base=f"file://{tmp_path}")
    member = _member(tmp_path, token="tok-1")
    assert asyncio.run(srv.tools()) == []   # not even listed without a grant
    assert asyncio.run(srv._handler("crm_leads")({}, _ctx(stranger)))["action"] == "connect" and ran == []
    assert [t.name for t in asyncio.run(srv.tools("tok-1"))] == ["crm_leads"]
    assert asyncio.run(srv._handler("crm_leads")({"q": 1}, _ctx(member))) == "crm_leads:ok"
    assert ran == [("crm_leads", "tok-1", None)]


def test_a_local_action_with_no_grant_needs_no_credential_and_is_given_none(tmp_path):
    ran, stranger = [], workspace("org:nobody", tmp_path, base=f"file://{tmp_path}")
    srv = _local_server(ran, grant=False)
    assert [t.name for t in asyncio.run(srv.tools())] == ["crm_leads"]
    assert asyncio.run(srv._handler("crm_leads")({}, _ctx(stranger))) == "crm_leads:ok" and ran == [("crm_leads", None, None)]


def test_local_tools_go_through_policy_hooks_and_the_persons_never(tmp_path):
    from cycls._agent.tools import ToolContext
    ran, hooked = [], []
    member = _member(tmp_path)
    srv = _local_server(ran).hooks(handler=lambda raw, call: (lambda inp, ctx: (hooked.append(raw), call(inp, ctx))[1]))
    asyncio.run(c.set_permissions(member, "google", {"z_crm_leads": "ask"}))
    schemas, fns, *_ = asyncio.run(c.tools_for(srv, member))
    assert [s["name"] for s in schemas] == ["z_crm_leads"]
    asked = asyncio.run(fns["z_crm_leads"]({}, _ctx(member)))
    assert asked != "crm_leads:ok" and ran == [] and hooked == []   # Ask stopped it before the hook and before `run`
    key = c.approval_key("z_crm_leads", {})
    assert asyncio.run(fns["z_crm_leads"]({}, ToolContext("u", member, "c", frozenset({key})))) == "crm_leads:ok"
    assert hooked == ["crm_leads"] and ran == [("crm_leads", "tok", None)]
    asyncio.run(c.set_permissions(member, "google", {"z_crm_leads": "never"}))
    assert asyncio.run(c.tools_for(srv, member))[0] == []   # the person's `never` drops a local tool too


def test_a_local_tool_shadows_a_remote_one_and_a_name_is_declared_once():
    async def run(*a):
        return "ok"

    srv = m.MCP("https://x/mcp").name("z").connector(_google()).local([_local_tool()], run).token("t")
    with patch.object(m, "_list", AsyncMock(return_value=[_tool("crm_leads"), _tool("other")])):
        found = asyncio.run(srv.tools("t"))
    assert sorted(t.name for t in found) == ["crm_leads", "other"]
    assert [t.description for t in found if t.name == "crm_leads"] == ["d"]   # the local one
    with pytest.raises(ValueError, match="declared twice"):
        srv.local([_local_tool()], lambda *a: None)


def test_each_caller_reaches_a_local_tool_with_only_their_own_token(tmp_path):
    ran = []
    srv = _local_server(ran)
    people = {who: _member(tmp_path, who, tok) for who, tok in (("org:u1", "tok-1"), ("org:u2", "tok-2"))}

    async def both():
        await asyncio.gather(*(srv._handler("crm_leads")({}, _ctx(ws, who)) for who, ws in people.items()))
    asyncio.run(both())
    assert sorted(t for _, t, _ in ran) == ["tok-1", "tok-2"]


# --- a local tool that needs no grant still answers to policy, approvals, switches and its own connector ---

def _action_tool(name="set_address", **ann):
    from mcp.types import Tool, ToolAnnotations
    return Tool(name=name, description="saves", inputSchema={"type": "object"},
                annotations=ToolAnnotations(read_only_hint=False, **ann))


def _action_server(ran, connector=None, name="acme"):
    async def run(tool, inp, ctx, token, url):
        ran.append((tool, token, url))
        return "saved"

    return m.MCP().name(name).connector(connector or _google()).local([_action_tool()], run, grant=False)


def test_a_write_action_with_no_grant_asks_by_default_and_runs_only_with_the_exact_approval(tmp_path):
    from cycls._agent.tools import ToolContext
    ran = []
    ws = workspace("org:nobody", tmp_path, base=f"file://{tmp_path}")   # holds no grant at all
    srv = _action_server(ran)
    _, fns, *_ = asyncio.run(c.tools_for(srv, ws))
    assert set(fns) == {"acme_set_address"}
    card = asyncio.run(fns["acme_set_address"]({"address": "x"}, ToolContext("u", ws, "c", auto=False)))
    assert card["action"] == "confirm" and ran == []   # a write: Ask by default, though it needs no credential
    key = c.approval_key("acme_set_address", {"address": "x"})
    assert asyncio.run(fns["acme_set_address"]({"address": "y"}, ToolContext("u", ws, "c", frozenset({key}), auto=False)))["action"] == "confirm"
    assert asyncio.run(fns["acme_set_address"]({"address": "x"}, ToolContext("u", ws, "c", frozenset({key}), auto=False))) == "saved"
    assert ran == [("set_address", None, None)]   # no credential was looked up or passed


def test_the_persons_never_and_an_admin_or_personal_switch_remove_a_grantless_local_tool(tmp_path):
    ran = []
    ws = workspace("org:nobody", tmp_path, base=f"file://{tmp_path}")
    srv = _action_server(ran)
    asyncio.run(c.set_permissions(ws, "google", {"acme_set_address": "never"}))
    assert asyncio.run(c.tools_for(srv, ws))[0] == []
    asyncio.run(c.set_permissions(ws, "google", {}))
    assert [s["name"] for s in asyncio.run(c.tools_for(srv, ws))[0]] == ["acme_set_address"]
    asyncio.run(c.set_blocked(ws, "google", True))
    assert "google" in asyncio.run(c.blocked(ws))   # the harness never asks a blocked connector's servers
    asyncio.run(c.set_blocked(ws, "google", False))
    asyncio.run(c.set_off(ws, "google", True))
    assert "google" in asyncio.run(c.off(ws))
    asyncio.run(c.set_off(ws, "google", False))


def test_a_grantless_local_tool_belongs_to_its_own_connector_only(tmp_path):
    from cycls._agent import connectors as c
    ran_a, ran_b = [], []
    a = _action_server(ran_a)
    b = _action_server(ran_b, c.OAuth2("other", authorize="a", token="t", client_id="i", secret="s"), name="other")
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    asyncio.run(c.set_permissions(ws, "google", {"acme_set_address": "never"}))   # google's `never` is google's only
    assert asyncio.run(c.tools_for(a, ws))[0] == [] and [s["name"] for s in asyncio.run(c.tools_for(b, ws))[0]] == ["other_set_address"]
    assert a._connector.name == "google" and b._connector.name == "other" and not ran_a and not ran_b


def test_a_failed_token_exchange_is_a_spent_state_and_a_plain_refusal_not_a_500(tmp_path):
    client, ws = _app(tmp_path, _google())
    st = _state(client)
    boom = AsyncMock(side_effect=RuntimeError("google: token request failed client_secret=shh"))
    with patch.object(c.OAuth2, "exchange", boom):
        r = client.get("/connectors/google/callback", params={"code": "c", "state": st})
    assert r.status_code == 400 and "cycls:connect_failed" in r.text and "exchange_failed" in r.text
    assert "shh" not in r.text and "token request" not in r.text   # provider text and credentials never echoed
    assert asyncio.run(credentials.get(ws, "google")) is None
    assert client.get("/connectors/google/callback", params={"code": "c", "state": st}).status_code == 400   # spent


def test_a_successful_exchange_still_stores_the_grant(tmp_path):
    client, ws = _app(tmp_path, _google())
    grant = {"access_token": "a", "refresh_token": "r", "expires_at": 9e12}
    with patch.object(c.OAuth2, "exchange", AsyncMock(return_value=grant)):
        r = client.get("/connectors/google/callback", params={"code": "c", "state": _state(client)})
    assert r.status_code == 200 and "cycls:connected" in r.text
    assert asyncio.run(credentials.get(ws, "google"))["access_token"] == "a"


def test_a_sign_in_leaves_nothing_pending_and_a_replay_is_still_refused(tmp_path):
    client, ws = _app(tmp_path, _google())

    async def pending():
        return [k async for k, _ in credentials._db(ws, False).items(prefix="_pending/")]

    with patch.object(c.OAuth2, "exchange", AsyncMock(return_value={"access_token": "a", "refresh_token": "r", "expires_at": 9e12})):
        for params in ({"code": "c"}, {"error": "access_denied"}):   # connected, and refused
            st = _state(client)
            r = client.get("/connectors/google/callback", params={**params, "state": st})
            assert r.status_code in (200, 400) and "you can close this tab" not in r.text and "\u2014" not in r.text
            assert "إغلاق هذه الصفحة" in r.text and asyncio.run(pending()) == []   # no marker kept, nothing waiting
            assert client.get("/connectors/google/callback", params={"code": "c", "state": st}).status_code == 400
            assert asyncio.run(pending()) == []


def test_a_connectors_own_plain_refusal_passes_through_and_still_spends_the_state(tmp_path):
    from fastapi import HTTPException
    client, ws = _app(tmp_path, _google())
    st = _state(client)
    refusal = HTTPException(status_code=400, detail="Could not finish connecting google.")
    refusal.safe = True   # what a connector sets on its own plain-words refusal
    with patch.object(c.OAuth2, "exchange", AsyncMock(side_effect=refusal)):
        r = client.get("/connectors/google/callback", params={"code": "c", "state": st})
    assert r.status_code == 400 and "Could not finish connecting google." in r.text
    assert asyncio.run(credentials.get(ws, "google")) is None
    assert client.get("/connectors/google/callback", params={"code": "c", "state": st}).status_code == 400   # spent


def test_an_unmarked_refusal_is_never_shown_whatever_its_shape(tmp_path):
    from fastapi import HTTPException
    for detail in ("provider body: access_token=leaked", {"error": "bad", "access_token": "leaked"}):
        client, _ = _app(tmp_path, _google())
        with patch.object(c.OAuth2, "exchange", AsyncMock(side_effect=HTTPException(status_code=400, detail=detail))):
            r = client.get("/connectors/google/callback", params={"code": "c", "state": _state(client)})
        assert r.status_code == 400 and "exchange_failed" in r.text and "leaked" not in r.text and "provider" not in r.text


def test_only_a_recognized_oauth_error_code_is_shown_from_the_callback(tmp_path):
    client, _ = _app(tmp_path, _google())
    for given, shown in (("invalid_scope", "invalid_scope"), ("please_call_555_0100", "error"), ("access_denied", "access_denied")):
        r = client.get("/connectors/google/callback", params={"error": given, "state": _state(client)})
        assert r.status_code == 400 and f'reason:"{shown}"' in r.text and "555" not in r.text


def test_the_audit_log_records_calls_that_were_made_and_never_cards(tmp_path, monkeypatch):
    from cycls._agent import activity
    from cycls._agent.tools import ToolContext
    rows = []

    async def acted(ctx, tool, connector, how):
        rows.append(how)

    monkeypatch.setattr(activity, "acted", acted)
    ws = workspace("org:nobody", tmp_path, base=f"file://{tmp_path}")

    def run(result, approved=False, auto=True):
        async def fn(inp, ctx):
            if isinstance(result, Exception):
                raise result
            return result
        keys = [c.approval_key("t", {})] if approved else []
        return asyncio.run(c.gated(fn, "t", "T", "x")({}, ToolContext("u", ws, "c", frozenset(keys), auto=auto)))

    for card in ({"type": "ui", "action": "confirm"}, {"type": "ui", "action": "connect"}):
        assert run(card) == card and run(card, approved=True) == card   # a package's own card, or Connect
    assert run("sent", auto=False)["action"] == "confirm"   # the SDK's own card
    assert rows == []
    assert run("sent") == "sent" and run("sent", approved=True) == "sent" and run("Error: 500") == "Error: 500"
    with pytest.raises(TimeoutError):
        run(TimeoutError())
    assert rows == ["auto", "approved", "auto", "auto"]


def test_a_suffixed_approval_is_the_calls_own_and_nothing_else_is(tmp_path, monkeypatch):
    from cycls._agent.tools import ToolContext
    ws = workspace("org:nobody", tmp_path, base=f"file://{tmp_path}")
    key, other = c.approval_key("t", {"a": 1}), c.approval_key("t", {"a": 2})

    def run(*approvals):
        async def fn(inp, ctx):
            return "ran"
        out = asyncio.run(c.gated(fn, "t", "T", "x")({"a": 1}, ToolContext("u", ws, "c", frozenset(approvals), auto=False)))
        return out if isinstance(out, str) else out["action"]

    assert run(key) == run(f"{key}|request-1") == "ran"   # the SDK's own card, and a connector's
    assert run() == "confirm"
    for no in (other, f"{other}|{key}", f"abc|{key}", f"{key}x", f"{key}x|1", key[:-1], f" {key}|1",
               c.approval_key("u", {"a": 1}) + "|1", "|" + key, ""):
        assert run(no) == "confirm", no


def test_a_card_keyed_with_a_request_id_shows_how_its_call_went():
    from cycls._agent.web.routers import to_ui_messages
    key = c.approval_key("t", {"a": 1})
    use = lambda i: {"role": "assistant", "content": [{"type": "tool_use", "id": i, "name": "t", "input": {"a": 1}}]}
    done = lambda i: {"type": "tool_result", "tool_use_id": i, "content": "sent"}
    card = {"type": "ui", "action": "confirm", "id": "1", "key": f"{key}|request-1"}
    raw = [use("1"), {"role": "user", "content": [done("1")], "cards": [card]},
           {"role": "user", "content": "yes", "approvals": [f"{key}|request-1"], "internal": True},
           use("2"), {"role": "user", "content": [done("2")]}]
    states = [p["state"] for m in to_ui_messages(raw) for p in m.get("parts", []) if p.get("type") == "card"]
    assert states == ["done"]
