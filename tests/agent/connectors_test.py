"""cycls.OAuth2: a signed state that names its user, PKCE end to end, a bearer
that refreshes itself, and routes that store the grant where its scope says."""
import asyncio, sys, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse
import httpx
import pytest
import cycls
from cycls._agent import connectors as c, credentials
from cycls._app.db import workspace


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("CYCLS_SECRET_KEY", "k1")
    monkeypatch.setenv("GID", "cid")
    monkeypatch.setenv("GSECRET", "shh")


def _google(scope="user"):
    return c.OAuth2("google", authorize="https://accounts.google.com/o/oauth2/v2/auth",
                    token="https://oauth2.googleapis.com/token", client_id=c.env("GID"), secret=c.env("GSECRET"),
                    scopes=["https://www.googleapis.com/auth/drive.file"], scope=scope,
                    extra={"access_type": "offline", "prompt": "consent"})


def test_state_round_trips_and_rejects_tampering_and_age():
    s = c.sign({"c": "google", "n": "x"})
    assert c.verify(s)["n"] == "x"
    with pytest.raises(ValueError, match="bad state"):
        c.verify(s[:-1] + ("a" if s[-1] != "a" else "b"))
    with pytest.raises(ValueError, match="expired"):
        c.verify(c.sign({"c": "google"}, ttl=-1))


def test_authorize_url_carries_pkce_state_and_resolved_client_id():
    g = _google()
    url = g.authorize_url(asyncio.run(g.client(None, "http://h/cb")), "http://h/cb", "st", "verifier-xyz")
    q = parse_qs(urlparse(url).query)
    assert q["client_id"] == ["cid"] and q["state"] == ["st"] and q["code_challenge_method"] == ["S256"]
    assert q["access_type"] == ["offline"] and "verifier-xyz" not in url


def test_bearer_refreshes_a_stale_grant_and_writes_it_back(tmp_path):
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    g = _google()
    asyncio.run(credentials.put(ws, "google", {"access_token": "old", "refresh_token": "r", "expires_at": time.time() - 1}))
    fresh = {"access_token": "new", "refresh_token": None, "expires_at": time.time() + 3600}
    with patch.object(c.OAuth2, "_token", AsyncMock(return_value=fresh)) as tok:
        assert asyncio.run(g.bearer(ws)) == "new"
    tok.assert_awaited_once_with({"token": g.token, "client_id": c._val(g.client_id), "resource": None}, grant_type="refresh_token", refresh_token="r")   # an old grant: the fixed app's
    assert asyncio.run(credentials.get(ws, "google"))["refresh_token"] == "r"   # kept when the provider omits it
    assert asyncio.run(g.bearer(workspace("org:u2", tmp_path, base=f"file://{tmp_path}"))) is None


def test_one_refresh_at_a_time_and_it_saves_even_if_the_turn_stops(tmp_path):
    """A refresh token may work once (GitHub's does): turns that find the grant stale together share one refresh, a
    turn stopped while it runs does not lose the token it brings, and a grant another container refreshed is used."""
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    g = _google()
    asyncio.run(credentials.put(ws, "google", {"access_token": "old", "refresh_token": "r1", "expires_at": time.time() - 1}))
    sent = []
    async def token(self, client, **form):
        sent.append(form["refresh_token"])
        await asyncio.sleep(0.05)
        return {"access_token": "new", "refresh_token": "r2", "expires_at": time.time() + 3600}
    async def turns():
        stopped = asyncio.ensure_future(g.bearer(ws))
        await asyncio.sleep(0.01)
        stopped.cancel()                                    # Stop, while the refresh is out
        return await asyncio.gather(*(g.bearer(ws) for _ in range(4)))
    with patch.object(c.OAuth2, "_token", token):
        assert asyncio.run(turns()) == ["new"] * 4
    assert sent == ["r1"] and asyncio.run(credentials.get(ws, "google"))["refresh_token"] == "r2" and not c._renewing

    asyncio.run(credentials.put(ws, "google", {"access_token": "theirs", "refresh_token": "r3", "expires_at": time.time() + 3600}))
    with patch.object(c.OAuth2, "_token", AsyncMock()) as tok:
        assert asyncio.run(g._renew(ws))["access_token"] == "theirs" and not tok.await_count


def test_mcp_handler_uses_the_grant_or_asks_to_connect(tmp_path):
    from cycls._agent import mcp as m
    from cycls._agent.tools import ToolContext
    m._discovered.clear()
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    tool = SimpleNamespace(name="search_files", description="d", input_schema={"type": "object"})
    with patch.object(m, "_list", AsyncMock(return_value=[tool])) as listed, \
         patch.object(m, "_call", AsyncMock(return_value="found")) as called:
        _, handlers, _ = asyncio.run(m.MCP("https://drivemcp.googleapis.com/mcp/v1").name("drive").connector(_google()).discover())
        h = handlers["drive_search_files"]
        assert asyncio.run(h({}, ToolContext(None, ws)))["action"] == "connect"
        asyncio.run(credentials.put(ws, "google", {"access_token": "tok", "refresh_token": "r", "expires_at": time.time() + 3600}))
        assert asyncio.run(h({"q": "x"}, ToolContext(None, ws))) == "found"
    listed.assert_awaited_once_with("https://drivemcp.googleapis.com/mcp/v1", {})   # anonymous discovery
    called.assert_awaited_once_with("https://drivemcp.googleapis.com/mcp/v1", {"Authorization": "Bearer tok"}, "search_files", {"q": "x"})


def _app(tmp_path, *oauths, user=None, ws_id=None):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from cycls._app.auth import User
    from cycls._agent.web.routers import connectors_router, tools_router
    user = user or User(id="u1")
    ws = workspace(user, tmp_path, base=f"file://{tmp_path}", ws=ws_id)
    app = FastAPI()
    app.include_router(connectors_router(SimpleNamespace(connectors=list(oauths)), Depends(lambda: ws),
                                         Depends(lambda: user), tmp_path, f"file://{tmp_path}"))
    app.include_router(tools_router(Depends(lambda: ws), Depends(lambda: user)))
    return TestClient(app), ws


def test_routes_connect_list_and_disconnect(tmp_path):
    client, ws = _app(tmp_path, _google())
    assert client.get("/connectors").json() == [{"name": "google", "kind": "oauth", "hint": None, "scope": "user",
                                                 "title": None, "description": None, "category": None,
                                                 "about": None, "story": None, "icon": None, "prompts": [],
                                                 "showcase": "prompts", "gallery": [], "actions": [], "gradient": None, "links": [],
                                                 "use_cases": [], "skills": [],
                                                 "developer": None, "website": None,
                                                 "privacy": None, "terms": None, "docs": None, "team": None,
                                                 "admin": False, "allowed": True, "org_admin": False, "connected": False,
                                                 "on": True, "connected_as": None}]
    url = client.post("/connectors/google/authorize").json()["url"]
    q = parse_qs(urlparse(url).query)
    assert q["redirect_uri"] == ["http://testserver/connectors/google/callback"]
    grant = {"access_token": "tok", "refresh_token": "r", "expires_at": time.time() + 3600}
    with patch.object(c.OAuth2, "exchange", AsyncMock(return_value=grant)) as ex:
        r = client.get("/connectors/google/callback", params={"code": "the-code", "state": q["state"][0]})
    assert r.status_code == 200 and "Connected" in r.text and "cycls:connected" in r.text
    ex.assert_awaited_once()
    assert ex.await_args.args[1:3] == ("the-code", q["redirect_uri"][0])
    assert asyncio.run(credentials.get(ws, "google")) == grant
    assert client.get("/connectors").json()[0]["connected"] is True
    assert client.put("/connectors/google/key", json={"key": "k"}).json()["detail"] == "This connector signs in with OAuth"
    r = client.get("/connectors/google/callback", params={"code": "again", "state": q["state"][0]})
    assert r.status_code == 400                                                  # a state is spent once
    assert client.delete("/connectors/google").json() == {"ok": True}
    assert asyncio.run(credentials.get(ws, "google")) is None


def test_connect_and_disconnect_are_audited(tmp_path):
    client, _ = _app(tmp_path, _google())
    state = parse_qs(urlparse(client.post("/connectors/google/authorize").json()["url"]).query)["state"][0]
    grant = {"access_token": "tok", "refresh_token": "r", "expires_at": time.time() + 3600}
    lines = []
    with patch.object(c.OAuth2, "exchange", AsyncMock(return_value=grant)), \
         patch("cycls._agent.web.routers.log", lambda level, **f: lines.append((level, f))):
        client.get("/connectors/google/callback", params={"code": "c", "state": state})
        client.delete("/connectors/google")
    assert [(l, f["action"], f["connector"]) for l, f in lines if l == "connector"] == \
        [("connector", "connected", "google"), ("connector", "disconnected", "google")]


def test_routes_refuse_a_bad_state_and_a_non_admin_on_shared(tmp_path):
    from cycls._app.auth import User
    member = User(id="m", org_id="o1", org_role="member")
    client, _ = _app(tmp_path, _google("workspace"), user=member, ws_id="t-shared")
    assert client.get("/connectors/google/callback", params={"code": "c", "state": "nope.bad"}).status_code == 400
    with patch("cycls._agent.web.routers._admin", AsyncMock(return_value=False)):
        assert client.post("/connectors/google/authorize?scope=workspace").status_code == 403
        assert client.delete("/connectors/google?scope=workspace").status_code == 403
    solo = _app(tmp_path, _google("workspace"), user=member)[0]                  # personal workspace: nothing to share with
    assert solo.post("/connectors/google/authorize?scope=workspace").status_code == 400


def test_an_org_admin_switches_a_connector_off_for_everyone(tmp_path):
    from cycls._app.auth import User
    admin, member = User(id="a", org_id="o1", org_role="admin"), User(id="m", org_id="o1", org_role="member")
    boss, lines = _app(tmp_path, _google(), user=admin)[0], []
    with patch("cycls._agent.web.routers.log", lambda level, **f: lines.append((level, f))):
        assert boss.patch("/connectors/google", json={"allowed": False}).json() == {"allowed": False}
    row = boss.get("/connectors").json()[0]
    assert (row["allowed"], row["org_admin"]) == (False, True)                    # the admin still sees it, greyed
    assert boss.post("/connectors/google/authorize").status_code == 403           # and nobody can connect it
    peer = _app(tmp_path, _google(), user=member)[0]
    assert peer.get("/connectors").json() == []                                   # members never see it
    assert peer.patch("/connectors/google", json={"allowed": True}).status_code == 403
    assert boss.patch("/connectors/google", json={"allowed": True}).json() == {"allowed": True}
    assert peer.get("/connectors").json()[0]["allowed"] is True
    assert [f["action"] for l, f in lines if l == "connector"] == ["blocked"]
    solo = _app(tmp_path, _google())[0]                                           # no org: nothing to switch
    assert solo.patch("/connectors/google", json={"allowed": False}).status_code == 403


def test_either_scope_lets_an_admin_share_and_a_member_keep_their_own(tmp_path):
    from cycls._app.auth import User
    o, grant = _google("either"), {"access_token": "team", "refresh_token": "r", "expires_at": time.time() + 3600}
    admin = User(id="a", org_id="o1", org_role="admin")
    alone = _app(tmp_path, o, user=admin)[0]                                     # a personal workspace: nothing to share with
    assert alone.post("/connectors/google/authorize?scope=workspace").status_code == 400
    boss, _ = _app(tmp_path, o, user=admin, ws_id="t-shared")
    with patch.object(c.OAuth2, "exchange", AsyncMock(return_value=grant)):
        q = parse_qs(urlparse(boss.post("/connectors/google/authorize?scope=workspace").json()["url"]).query)
        boss.get("/connectors/google/callback", params={"code": "c", "state": q["state"][0]})
    row = boss.get("/connectors").json()[0]
    assert (row["connected_as"], row["admin"], row["team"]) == ("workspace", True, "t-shared")   # the split button, named
    peer, pws = _app(tmp_path, o, user=User(id="m", org_id="o1", org_role="member"), ws_id="t-shared")
    assert peer.get("/connectors").json()[0]["connected_as"] == "workspace"       # the team grant reaches everyone
    with patch("cycls._agent.web.routers._admin", AsyncMock(return_value=False)):
        assert peer.delete("/connectors/google?scope=workspace").status_code == 403   # but only an admin removes it
        assert peer.post("/connectors/google/authorize?scope=workspace").status_code == 403
    with patch.object(c.OAuth2, "exchange", AsyncMock(return_value={**grant, "access_token": "mine"})):
        q = parse_qs(urlparse(peer.post("/connectors/google/authorize").json()["url"]).query)
        peer.get("/connectors/google/callback", params={"code": "c", "state": q["state"][0]})
    assert peer.get("/connectors").json()[0]["connected_as"] == "user"            # their own wins
    assert asyncio.run(credentials.get(pws, "google"))["access_token"] == "mine"
    assert peer.delete("/connectors/google").json() == {"ok": True}
    assert asyncio.run(credentials.get(pws, "google"))["access_token"] == "team"  # and the team's is still there
    assert boss.post("/connectors/google/authorize?scope=nope").status_code == 400


def test_tool_permissions_read_write_and_gate_the_turn(tmp_path):
    from cycls._agent.tools import ToolContext
    tools = [SimpleNamespace(name="search_files", title="Search files", description="d", annotations=None),
             SimpleNamespace(name="create_file", title=None, description="d", annotations=None)]
    server = SimpleNamespace(label="drive", tools=AsyncMock(return_value=tools), _connector=None, _url="https://x/mcp", _writes=None,
                             prompts=AsyncMock(return_value=[SimpleNamespace(name="weekly_review", title=None, description="p")]))
    o = _google(); o.servers, server._connector = [server], o
    client, ws = _app(tmp_path, o)
    assert client.get("/connectors/google/prompts").json() == [{"name": "weekly_review", "title": "weekly review", "description": "p"}]
    rows = client.get("/connectors/google/tools").json()
    assert [(r["name"], r["title"], r["writes"], r["mode"]) for r in rows] == \
        [("drive_search_files", "Search files", False, "allow"), ("drive_create_file", "create file", True, "ask")]
    assert client.put("/connectors/google/tools", json={"tools": {"drive_create_file": "sometimes"}}).status_code == 400
    assert client.put("/connectors/google/tools", json={"tools": {"drive_create_file": "allow", "drive_search_files": "never"}}).json() == {"ok": True}
    assert [r["mode"] for r in client.get("/connectors/google/tools").json()] == ["never", "allow"]
    assert client.put("/connectors/google/tools/drive_search_files", json={"mode": "allow"}).json() == {"ok": True}   # one tool; the rest kept
    assert [r["mode"] for r in client.get("/connectors/google/tools").json()] == ["allow", "allow"]
    asyncio.run(c.set_permissions(ws, "google", {"drive_create_file": "allow", "drive_search_files": "never"}))

    async def run(inp, ctx): return "ran"
    schemas = [{"name": "drive_search_files"}, {"name": "drive_create_file"}]
    names = {"drive_search_files": "drive · search_files", "drive_create_file": "drive · create_file"}
    server.discover = AsyncMock(return_value=(schemas, {"drive_search_files": run, "drive_create_file": run}, names))
    kept, fns, *_ = asyncio.run(c.tools_for(server, ws))
    assert [s["name"] for s in kept] == ["drive_create_file"]                # never: gone from the turn
    assert asyncio.run(fns["drive_create_file"](None, ToolContext(None, ws))) == "ran"   # allow: runs
    asyncio.run(c.set_permissions(ws, "google", {}))
    kept, fns, *_ = asyncio.run(c.tools_for(server, ws))
    assert asyncio.run(fns["drive_create_file"]({"name": "q3.xlsx"}, ToolContext(None, ws))) == "ran"   # auto: a write runs
    card = asyncio.run(fns["drive_create_file"]({"name": "q3.xlsx"}, ToolContext(None, ws, auto=False)))
    assert (card["action"], card["tool"], card["connector"], card["args"]) == ("confirm", "drive_create_file", "google", {"name": "q3.xlsx"})   # manual: the card
    ok = ToolContext(None, ws, approvals=frozenset({card["key"]}), auto=False)
    assert asyncio.run(fns["drive_create_file"]({"name": "q3.xlsx"}, ok)) == "ran"                     # approved: this call
    assert asyncio.run(fns["drive_create_file"]({"name": "q4.xlsx"}, ok))["action"] == "confirm"        # not another
    asyncio.run(c.set_permissions(ws, "google", {"drive_create_file": "ask"}))
    _, fns, *_ = asyncio.run(c.tools_for(server, ws))
    assert asyncio.run(fns["drive_create_file"]({"name": "q3.xlsx"}, ToolContext(None, ws)))["action"] == "confirm"   # the person said ask: auto defers


def test_auto_still_pauses_for_a_destructive_tool(tmp_path):
    from cycls._agent.tools import ToolContext
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    asyncio.run(credentials.put(ws, "google", {"access_token": "tok", "refresh_token": "r", "expires_at": time.time() + 3600}))
    async def run(inp, ctx): return "ran"
    tools = [SimpleNamespace(name="create_file", annotations=None), SimpleNamespace(name="delete_file", annotations=None)]
    server = SimpleNamespace(label="drive", _connector=_google(), _writes=None, tools=AsyncMock(return_value=tools),
                             discover=AsyncMock(return_value=([{"name": "drive_create_file"}, {"name": "drive_delete_file"}],
                                                              {"drive_create_file": run, "drive_delete_file": run}, {"drive_create_file": "c", "drive_delete_file": "d"})))
    _, fns, *_ = asyncio.run(c.tools_for(server, ws))
    assert asyncio.run(fns["drive_create_file"]({"name": "a"}, ToolContext(None, ws))) == "ran"
    assert asyncio.run(fns["drive_delete_file"]({"name": "a"}, ToolContext(None, ws)))["action"] == "confirm"
    assert c.destructive(SimpleNamespace(name="update_row", annotations=SimpleNamespace(destructive_hint=True)))   # the server's word


def test_a_key_connector_stores_the_pasted_key_and_hands_it_to_its_servers(tmp_path):
    ph = c.Key("posthog", hint="phx_…", scope="either", website="https://posthog.com")
    async def listing(token=None, url=None):
        if not token:
            raise RuntimeError("401")
        return [SimpleNamespace(name="insight_get", title=None, description="d", annotations=None)]
    server = SimpleNamespace(label="posthog", _connector=ph, _url="https://mcp.posthog.com/mcp", _writes=None,
                             tools=AsyncMock(side_effect=listing), prompts=AsyncMock(return_value=[]))
    ph.servers = [server]
    client, ws = _app(tmp_path, ph)
    row = client.get("/connectors").json()[0]
    assert (row["kind"], row["hint"], row["connected"]) == ("key", "phx_…", False)
    assert client.get("/connectors/posthog/tools").json() == []                       # nothing lists until a key exists
    assert client.post("/connectors/posthog/authorize").status_code == 400             # keys don't do OAuth
    assert client.put("/connectors/posthog/key", json={"key": "  "}).json()["detail"] == "A key is required"
    assert client.put("/connectors/posthog/key", json={"key": "phx_abc"}).json() == {"ok": True}
    assert asyncio.run(ph.bearer(ws)) == "phx_abc"
    assert [r["name"] for r in client.get("/connectors/posthog/tools").json()] == ["posthog_insight_get"]
    server.tools.assert_awaited_with("phx_abc", None)
    assert client.get("/connectors").json()[0]["connected_as"] == "user"
    assert client.delete("/connectors/posthog").json() == {"ok": True}
    assert asyncio.run(ph.bearer(ws)) is None


def test_discovery_uses_the_callers_grant_and_skips_a_keyless_key_connector(tmp_path):
    from cycls._app.auth import User
    ws = workspace(User(id="u1"), tmp_path, base=f"file://{tmp_path}")
    ph = c.Key("posthog")
    found = ([{"name": "posthog_s"}], {"posthog_s": 1}, {"posthog_s": "n"})
    server = SimpleNamespace(_connector=ph, label="posthog", _writes=None, tools=AsyncMock(return_value=[]), discover=AsyncMock(return_value=found))
    assert asyncio.run(c.tools_for(server, ws)) == ([], {}, {}, False)                # no key: nothing, and no error
    server.discover.assert_not_awaited()
    asyncio.run(credentials.put(ws, "posthog", {"key": "phx_1"}))
    assert asyncio.run(c.tools_for(server, ws)) == (*found, True)
    server.discover.assert_awaited_with(token="phx_1", url=None)
    gs = SimpleNamespace(_connector=_google(), discover=AsyncMock(return_value=([], {}, {})))
    asyncio.run(c.tools_for(gs, ws))
    gs.discover.assert_awaited_with(token=None, url=None)                                        # OAuth lists anonymously: the card can appear


def test_a_one_tool_server_asks_only_for_the_calls_that_write():
    from cycls._agent.tools import ToolContext
    async def run(inp, ctx): return "ran"
    is_write = lambda tool, args: args.get("command", "").startswith("call flag-")
    g = c.gated(run, "posthog_exec", "posthog · exec", "posthog", is_write)
    assert asyncio.run(g({"command": "info query-trends"}, ToolContext(None, None, auto=False))) == "ran"   # a read passes
    assert asyncio.run(g({"command": "call flag-update {}"}, ToolContext(None, None, auto=False)))["action"] == "confirm"
    assert asyncio.run(g({"command": "call flag-update {}"}, ToolContext(None, None))) == "ran"             # auto: a write runs
    assert asyncio.run(g({"command": "call flag-delete {}"}, ToolContext(None, None)))["action"] == "confirm"   # unless it destroys
    key = c.approval_key("posthog_exec", {"command": "call flag-update {}"})
    assert asyncio.run(g({"command": "call flag-update {}"}, ToolContext(None, None, approvals=frozenset({key}), auto=False))) == "ran"
    t, plain, mixed = SimpleNamespace(name="exec", annotations=None), SimpleNamespace(label="posthog", _writes=None), SimpleNamespace(label="posthog", _writes=is_write)
    assert c.mode(plain, t, {}) == "allow" and c.mode(mixed, t, {}) == "ask"


def test_always_allow_runs_a_write_but_a_delete_still_asks():
    """The confirm card's "Don't ask again" is Always allow. For a REST connector one tool does everything,
    so Always allow there would otherwise let a delete through without a word."""
    from cycls._agent.tools import ToolContext
    async def run(inp, ctx): return "ran"
    writes = lambda tool, args: str(args.get("method") or "GET").upper() != "GET"
    g = c.gated(run, "outlook_request", "outlook · request", "outlook", writes, allowed=True)
    manual = ToolContext(None, None, auto=False)
    assert asyncio.run(g({"method": "POST", "path": "/me/sendMail"}, manual)) == "ran"   # Always allow runs it, even in Manual
    card = asyncio.run(g({"method": "DELETE", "path": "/me/messages/1"}, manual))
    assert (card["action"], card["risk"], card["connector"]) == ("confirm", "destructive", "outlook")
    ask = c.gated(run, "outlook_request", "outlook · request", "outlook", writes)
    assert asyncio.run(ask({"method": "POST", "path": "/me/sendMail"}, manual))["risk"] == "write"
    hard = c.gated(run, "notion_delete_page", "notion · delete", "notion", allowed=True, danger=True)
    assert asyncio.run(hard({"id": "p1"}, ToolContext(None, None)))["risk"] == "destructive"   # a destructive tool, allowed


class _Resp:
    def __init__(self, data): self._d = data
    def raise_for_status(self): pass
    def json(self): return self._d


class _HTTP:
    """A stand-in for httpx2.AsyncClient that records token requests."""
    calls = []
    def __init__(self, **kw): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): pass
    async def post(self, url, data=None, json=None, headers=None):
        _HTTP.calls.append((url, data or json))
        return _Resp({"access_token": f"at{len(_HTTP.calls)}", "refresh_token": "rt", "expires_in": 100})


def test_an_mcp_server_registers_its_own_client_once_per_org_and_refreshes_without_a_secret(tmp_path):
    salla = c.OAuth2("salla", mcp="https://mcp.x/mcp", scopes=["offline_access"])
    meta = {"issuer": "https://mcp.x", "authorization_endpoint": "https://mcp.x/authorize",
            "token_endpoint": "https://mcp.x/token", "registration_endpoint": "https://mcp.x/register"}
    reg = AsyncMock(return_value={"client_id": "dyn1", "redirect": "http://testserver/connectors/salla/callback",
                                  "issuer": "https://mcp.x", "name": c.CLIENT_NAME})
    _HTTP.calls.clear()
    with patch.object(c, "_auth_server", AsyncMock(return_value=meta)), patch.object(c, "_register", reg), patch("httpx2.AsyncClient", _HTTP):
        client, ws = _app(tmp_path, salla)
        u1, u2 = (urlparse(client.post("/connectors/salla/authorize").json()["url"]) for _ in range(2))
        q = parse_qs(u1.query)
        assert (u1.netloc, u1.path, q["client_id"], q["resource"]) == ("mcp.x", "/authorize", ["dyn1"], ["https://mcp.x/mcp"])
        assert reg.await_count == 1                                                    # registered once, remembered per org
        assert client.get("/connectors/salla/callback", params={"code": "c", "state": parse_qs(u2.query)["state"][0]}).status_code == 200
        grant = asyncio.run(credentials.get(ws, "salla"))
        assert (grant["client_id"], grant["token_endpoint"], grant["access_token"]) == ("dyn1", "https://mcp.x/token", "at1")
        assert _HTTP.calls[0][0] == "https://mcp.x/token" and "client_secret" not in _HTTP.calls[0][1]
        assert _HTTP.calls[0][1]["resource"] == "https://mcp.x/mcp"
        asyncio.run(credentials.put(ws, "salla", {**grant, "expires_at": time.time() - 1}))
        assert asyncio.run(salla.bearer(ws)) == "at2"                                  # refreshed at the grant's own endpoint
        assert _HTTP.calls[-1][0] == "https://mcp.x/token" and "client_secret" not in _HTTP.calls[-1][1]
        assert asyncio.run(credentials.get(ws, "salla"))["client_id"] == "dyn1"        # and the client survives the refresh


def test_oauth2_needs_an_app_or_an_mcp_server():
    with pytest.raises(ValueError):
        c.OAuth2("x")


def test_discovery_is_silent_for_an_unconnected_server_that_only_lists_for_the_signed_in(tmp_path):
    from cycls._app.auth import User
    ws = workspace(User(id="u1"), tmp_path, base=f"file://{tmp_path}")
    g = _google()
    server = SimpleNamespace(_connector=g, discover=AsyncMock(side_effect=RuntimeError("401")))
    assert asyncio.run(c.tools_for(server, ws)) == ([], {}, {}, False)
    asyncio.run(credentials.put(ws, "google", {"access_token": "t", "refresh_token": "r", "expires_at": time.time() + 3600}))
    with pytest.raises(RuntimeError):                                                    # connected and still failing: say so
        asyncio.run(c.tools_for(server, ws))


def test_a_refusal_is_asked_again_behind_a_turn_never_in_front_of_one(tmp_path):
    """Six OAuth servers refusing someone who had connected nothing cost ~3.5 s before every super-dev turn. A
    refusal is noted; past the note the turn still goes on at once, and the server is asked again behind it.
    Connecting asks with the grant at once."""
    from cycls._app.auth import User
    ws = workspace(User(id="u1"), tmp_path, base=f"file://{tmp_path}")
    server = SimpleNamespace(_connector=_google(), _url="https://refuses/mcp", discover=AsyncMock(side_effect=RuntimeError("401")))
    assert asyncio.run(c.tools_for(server, ws)) == ([], {}, {}, False)
    assert asyncio.run(c.tools_for(server, ws)) == ([], {}, {}, False)
    assert server.discover.await_count == 1                                              # the next turn did not ask

    async def turn():
        got = await c.tools_for(server, ws)
        assert server.discover.await_count == 1                                          # the turn did not wait for it
        await asyncio.gather(*c._behind)
        return got
    c._refused["https://refuses/mcp"] = time.monotonic() - 1                             # the note ran out
    assert asyncio.run(turn()) == ([], {}, {}, False)
    assert server.discover.await_count == 2 and c._refused["https://refuses/mcp"] > time.monotonic()   # asked, noted again
    asyncio.run(credentials.put(ws, "google", {"access_token": "t", "refresh_token": "r", "expires_at": time.time() + 3600}))
    server.discover = AsyncMock(return_value=([], {}, {}))
    assert asyncio.run(c.tools_for(server, ws)) == ([], {}, {}, True)                     # connected: asked with the grant
    server.discover.assert_awaited_once_with(token="t", url=None)


def test_warm_up_asks_before_the_first_turn_and_skips_a_key_connector(tmp_path):
    from cycls._app.auth import User
    ws = workspace(User(id="u1"), tmp_path, base=f"file://{tmp_path}")
    oauth = SimpleNamespace(_connector=_google(), _url="https://refuses/mcp", discover=AsyncMock(side_effect=RuntimeError("401")))
    key = SimpleNamespace(_connector=c.Key("posthog"), _url="https://ph/mcp", discover=AsyncMock())
    asyncio.run(c.warm(oauth)); asyncio.run(c.warm(oauth)); asyncio.run(c.warm(key))   # a page loaded again: known
    key.discover.assert_not_awaited()                                                    # nothing to show without a key
    assert asyncio.run(c.tools_for(oauth, ws)) == ([], {}, {}, False)
    assert oauth.discover.await_count == 1                                               # the first turn did not ask


def test_a_server_that_lists_anonymously_is_not_taken_for_a_refusal(tmp_path):
    from cycls._app.auth import User
    ws = workspace(User(id="u1"), tmp_path, base=f"file://{tmp_path}")
    server = SimpleNamespace(_connector=_google(), _url="https://lists/mcp", discover=AsyncMock(return_value=([], {}, {})))
    asyncio.run(c.tools_for(server, ws))
    asyncio.run(c.tools_for(server, ws))
    assert server.discover.await_count == 2 and not c._refused                           # its own cache (mcp) keeps the list


def test_a_builtin_allow_needs_no_secret_key(tmp_path, monkeypatch):
    """The card's *Always allow* and Settings write plain rows in the person's `.settings`; the gate
    reads them once a turn. Encrypted, they failed every message once a deployment lost its key."""
    from cycls._agent import state
    from cycls._agent.tools import ToolContext, _gate
    monkeypatch.delenv("CYCLS_SECRET_KEY")
    client, ws = _app(tmp_path)
    assert client.put("/tools/bash", json={"mode": "sometimes"}).status_code == 400
    assert client.put("/tools/bash", json={"mode": "allow"}).json() == {"ok": True}
    modes = asyncio.run(state.settings_db(ws).get("tools"))
    assert modes == {"bash": "allow"}
    step = {"tool_name": "Bash", "step": "wipe"}
    hard, write = {"command": "git clean -fdx"}, {"command": "mkdir out"}
    assert _gate("bash", write, ToolContext(None, ws, auto=False), step) is not None             # without it: asks
    assert _gate("bash", write, ToolContext(None, ws, auto=False, modes=modes), step) is None    # with it: runs
    assert _gate("bash", hard, ToolContext(None, ws, auto=False, modes=modes), step) is not None  # a delete still asks
    assert client.get("/tools").json() == {"bash": "allow"}                                      # the panel reads it back
    assert client.delete("/tools/bash").json() == {"ok": True}
    assert client.get("/tools").json() == {}                                                     # and clears it to Auto
    assert _gate("bash", hard, ToolContext(None, ws, auto=False, modes={"bash": "ask"}), step) is not None   # explicit ask



def test_a_person_can_switch_a_connector_off_without_losing_the_grant(tmp_path):
    """Their own switch: the connector stays connected and listed, its tools stay out of every turn,
    and it holds across chats because it is stored on the person, not the conversation."""
    client, ws = _app(tmp_path, _google())
    asyncio.run(credentials.put(ws, "google", {"access_token": "tok", "refresh_token": "r", "expires_at": time.time() + 3600}))
    assert client.patch("/connectors/google", json={"on": False}).json() == {"on": False}
    row = client.get("/connectors").json()[0]
    assert (row["on"], row["connected"], row["allowed"]) == (False, True, True)   # off, but still connected and allowed
    assert asyncio.run(c.off(ws)) == {"google"}
    assert asyncio.run(credentials.get(ws, "google"))["access_token"] == "tok"    # the grant is untouched
    assert client.patch("/connectors/google", json={"on": True}).json() == {"on": True}
    assert asyncio.run(c.off(ws)) == set()


def test_the_cms_fills_the_page_and_the_code_still_wins(tmp_path):
    """Bilingual copy from the CMS, overridden field by field by whatever the agent declared — and a CMS
    that is unreachable leaves the page rendering what the code says."""
    from types import SimpleNamespace as NS
    o = c.OAuth2("salla", mcp="https://mcp.x/mcp", title="Salla")   # title declared in code, the rest is the CMS's
    record = {"name": "salla", "title": {"en": "Salla Store", "ar": "سلة"},
              "description": {"en": "Orders and products", "ar": "الطلبات والمنتجات"},
              "category": {"en": "Commerce", "ar": "تجارة"},
              "story": {"en": "<p>What it does</p>", "ar": "<p>ما تفعله</p>"},
              "prompts": [{"en": "Top products?", "ar": "أفضل المنتجات؟"}],
              "icon": "https://cdn/salla.png", "showcase": "gallery",
              "gallery": [{"image": "https://cdn/1.png"}], "gradient": ["#111", "#222", "#333"],
              "links": "Website: https://salla.sa\nDocs: https://docs.salla.dev\nbroken line",
              "developer": "Salla"}

    async def fake(url, headers=None): return {"salla": record}
    with patch.object(c, "cms_rows", fake):
        client, _ = _app(tmp_path, o)
        row = client.get("/connectors").json()[0]
    assert row["title"] == {"en": "Salla", "ar": "Salla"}                     # code wins, both languages
    assert row["description"]["ar"] == "الطلبات والمنتجات"                    # the CMS fills what code left out
    assert row["story"]["en"] == "<p>What it does</p>" and row["about"] is None
    assert row["prompts"] == [{"en": "Top products?", "ar": "أفضل المنتجات؟"}]
    assert (row["showcase"], row["gradient"], row["icon"]) == ("gallery", ["#111", "#222", "#333"], "https://cdn/salla.png")
    assert row["links"] == [{"label": "Website", "url": "https://salla.sa"},
                            {"label": "Docs", "url": "https://docs.salla.dev"}]   # a line without a url is dropped


class _Reader:
    """Stands in for the CMS read: the calls are counted, and each one answers as told."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    async def __call__(self, url, headers=None):
        self.calls += 1
        ok = self.answers[min(self.calls - 1, len(self.answers) - 1)]
        c._copy["tried"] = time.time()
        if ok:
            c._copy["rows"], c._copy["at"] = {"salla": {"name": "salla"}}, time.time()


@pytest.fixture(autouse=True)
def _fresh_copy():
    """The copy cache is one dict per container, so a test that fills it would leak into the next."""
    c._copy.update({"at": 0.0, "tried": 0.0, "rows": {}, "task": None})
    yield
    c._copy.update({"at": 0.0, "tried": 0.0, "rows": {}, "task": None})


def test_a_read_that_fails_is_retried_rather_than_serving_code_only_copy_for_a_ttl():
    """The bug this guards: stamping the clock on the attempt meant one timeout — a CMS scaled to zero
    is usually woken by this very read — left the directory with no story on it for five minutes, on
    that container only, so the page rendered for some people and not others."""
    read = _Reader(False, True)
    with patch.object(c, "_cms_read", read):
        assert asyncio.run(c.cms_rows("https://cms/connectors")) == {}   # the read did not land
        c._copy["tried"] = 0.0                                          # the retry gate, a moment later
        assert asyncio.run(c.cms_rows("https://cms/connectors")) == {"salla": {"name": "salla"}}
    assert read.calls == 2


def test_a_cms_that_is_down_is_not_read_on_every_request():
    """The other half: retrying at once must not mean every request waits on a dead CMS."""
    read = _Reader(False)
    with patch.object(c, "_cms_read", read):
        for _ in range(5):
            assert asyncio.run(c.cms_rows("https://cms/connectors")) == {}
    assert read.calls == 1   # one attempt, then the gate holds until CMS_RETRY


def test_a_copy_in_hand_is_served_while_it_is_re_read_behind_the_request():
    read = _Reader(True)
    with patch.object(c, "_cms_read", read):
        assert asyncio.run(c.cms_rows("https://cms/connectors")) == {"salla": {"name": "salla"}}

        async def stale():
            c._copy["at"] = c._copy["tried"] = time.time() - c.CMS_TTL - 1
            rows = await c.cms_rows("https://cms/connectors")
            await c._copy["task"]      # held on the dict, so it cannot be collected mid-flight
            return rows

        assert asyncio.run(stale()) == {"salla": {"name": "salla"}}   # served as it stands, never awaited
    assert read.calls == 2


def test_the_model_reads_the_same_copy_the_page_does():
    """catalog.py names a connector and the CMS describes it, so the index the model routes on has to
    come from the CMS row too — not from the code's empty title."""
    o = c.OAuth2("salla", mcp="https://mcp.x/mcp")
    assert c.copy_of(o) == ("", "")                                   # nothing read yet, nothing declared
    assert c.index_line(o, 12) == "- salla: salla (12 tools)"
    c._copy["rows"] = {"salla": {"name": "salla", "title": {"en": "Salla", "ar": "سلة"},
                                 "description": {"en": "Orders, products and customers", "ar": "الطلبات"}}}
    assert c.copy_of(o) == ("Salla", "Orders, products and customers")
    assert c.index_line(o, 12) == "- salla: Salla — Orders, products and customers (12 tools)"
    o.title, o.description = "Salla Store", "What the code says"       # code still wins where it speaks
    assert c.copy_of(o) == ("Salla Store", "What the code says")


def test_bilingual_prefers_what_came_first_and_fills_the_other_language():
    assert c.bilingual("Drive", {"en": "x", "ar": "y"}) == {"en": "Drive", "ar": "Drive"}
    assert c.bilingual(None, {"en": "", "ar": "سلة"}) == {"en": "سلة", "ar": "سلة"}
    assert c.bilingual(None, None) is None


def _relay_ws(tmp_path):
    return workspace("relay", tmp_path, base=f"file://{tmp_path}")


def _fake_httpx(captured):
    """Stands in for httpx.AsyncClient so the relay's request is inspectable."""
    class R:
        status_code, content, headers = 200, b'{"ok":true}', {"content-type": "application/json"}

    class C:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def request(self, method, url, headers=None, content=None, params=None):
            captured.update(method=method, url=url, headers=headers, content=content, params=params)
            return R()
    return SimpleNamespace(AsyncClient=lambda **kw: C())


def test_an_app_reaches_a_connector_api_with_the_workspace_grant(key, tmp_path):
    """The app names a connector and a path; the live token is attached here, so a refreshed
    grant is inherited and the page never holds one."""
    import sys
    o, ws, got = c.Key("posthog", api="https://us.posthog.com"), _relay_ws(tmp_path), {}
    asyncio.run(credentials.put(ws, "posthog", {"key": "phx_live"}))
    with patch.dict(sys.modules, {"httpx2": _fake_httpx(got)}):
        status, body, ctype = asyncio.run(c.relay(o, ws, "/api/projects/1/query/", method="POST",
                                                  headers={"content-type": "application/json",
                                                           "authorization": "Bearer attacker",
                                                           "x-forwarded-for": "1.2.3.4"},
                                                  body=b'{"query":"select 1"}'))
    assert (status, body, ctype) == (200, b'{"ok":true}', "application/json")
    assert got["url"] == "https://us.posthog.com/api/projects/1/query/"
    assert got["headers"]["Authorization"] == "Bearer phx_live"      # ours, not the caller's
    assert "x-forwarded-for" not in {k.lower() for k in got["headers"]}


def test_the_relay_will_not_leave_the_connectors_host(key, tmp_path):
    """`api` is the boundary: a path that climbs out, or an absolute url, is refused before
    any request is made — the grant would otherwise be handed to whatever host was named."""
    o, ws = c.Key("posthog", api="https://us.posthog.com"), _relay_ws(tmp_path)
    asyncio.run(credentials.put(ws, "posthog", {"key": "phx_live"}))
    import sys
    with patch.dict(sys.modules, {"httpx2": _fake_httpx({})}):   # a leak would show as 200, never a live call
        for path in ("../../evil", "/api/../../evil", "https://evil.example/x", "//evil.example/x"):
            assert asyncio.run(c.relay(o, ws, path))[0] == 400, path


def test_the_relay_says_not_connected_rather_than_calling_anonymously(key, tmp_path):
    o, ws = c.Key("posthog", api="https://us.posthog.com"), _relay_ws(tmp_path)
    assert asyncio.run(c.relay(o, ws, "/api/x"))[0] == 401
    assert asyncio.run(c.relay(c.Key("nope"), ws, "/api/x"))[0] == 400   # no api base declared


def test_a_connector_can_limit_what_is_sent_under_its_api(key, tmp_path):
    """One hook, asked with the method and the path as it will be sent, before the grant is even read."""
    import sys
    asked, got = [], {}
    def allows(method, path):
        asked.append((method, path))
        return path.startswith("api/")
    o, ws = c.Key("svc", api="https://svc.dev", api_allows=allows), _relay_ws(tmp_path)
    with patch.dict(sys.modules, {"httpx2": _fake_httpx(got)}):
        assert asyncio.run(c.relay(o, ws, "/admin?x=1", method="post"))[0] == 403   # not connected: still 403
        asyncio.run(credentials.put(ws, "svc", {"key": "k"}))
        assert asyncio.run(c.relay(o, ws, "/admin"))[0] == 403 and not got
        assert asyncio.run(c.relay(o, ws, "/api/x?y=1"))[0] == 200
        _, call, _, _ = c.api_tool(o)   # the model's tool takes the same road
        assert "403" in asyncio.run(call({"path": "admin"}, SimpleNamespace(workspace=ws)))
    assert got["url"] == "https://svc.dev/api/x?y=1"
    assert asked == [("POST", "admin?x=1"), ("GET", "admin"), ("GET", "api/x?y=1"), ("GET", "admin")]


def test_an_api_base_must_be_https():
    with pytest.raises(ValueError):
        c.Key("posthog", api="http://us.posthog.com")


def test_a_connector_can_require_headers_of_every_caller(key, tmp_path):
    """Notion refuses a request without its version header, and an app cannot set one — the
    allowlist drops it. The connector declares it once and the relay sends it every time."""
    import sys
    o = c.OAuth2("notion", mcp="https://mcp.notion.com/mcp", api="https://api.notion.com",
                 api_headers={"Notion-Version": "2022-06-28"})
    ws, got = _relay_ws(tmp_path), {}
    asyncio.run(credentials.put(ws, "notion", {"access_token": "t", "expires_at": 9e12}))
    with patch.dict(sys.modules, {"httpx2": _fake_httpx(got)}):
        asyncio.run(c.relay(o, ws, "/v1/search", method="POST",
                            headers={"notion-version": "1999-01-01"}, body=b"{}"))
    assert got["headers"]["Notion-Version"] == "2022-06-28"   # the connector's, not the app's


def test_a_pasted_link_can_be_the_credential(tmp_path):
    """Zid gives each merchant a private MCP link and calls it a password. It rides the same paste
    field a key uses, but it addresses the server instead of being sent to one."""
    from cycls._app.auth import User
    zid = c.Endpoint("zid", host="zid.sa", hint="https://…zid.sa/…", title="Zid")
    ws = workspace(User(id="u1"), tmp_path, base=f"file://{tmp_path}")
    found = ([{"name": "zid_orders"}], {"zid_orders": 1}, {"zid_orders": "n"})
    server = SimpleNamespace(_connector=zid, label="zid", _writes=None,
                             tools=AsyncMock(return_value=[]), discover=AsyncMock(return_value=found))
    assert zid.kind == "key"                                   # the directory already knows how to draw this
    assert asyncio.run(c.tools_for(server, ws)) == ([], {}, {}, False)   # no link yet: nothing, and no error
    server.discover.assert_not_awaited()

    for bad in ("https://evil.example/mcp", "http://mcp.zid.sa/s/a", "https://evil-zid.sa/s/a",
                "https://zid.sa.evil.com/s/a", "https://u:p@mcp.zid.sa/s/a"):
        assert zid.validate(bad), bad                          # a link from anywhere else is refused
    assert zid.validate("https://mcp.zid.sa/s/abc") is None    # any subdomain of theirs is fine
    asyncio.run(credentials.put(ws, "zid", {"key": "https://mcp.zid.sa/s/abc"}))
    assert asyncio.run(c.tools_for(server, ws)) == (*found, False)   # a link, not a token
    server.discover.assert_awaited_with(token=None, url="https://mcp.zid.sa/s/abc")   # addressed, never sent
    assert asyncio.run(zid.bearer(ws)) is None


def test_a_stored_link_that_no_longer_matches_the_prefix_is_ignored(tmp_path):
    """The guard is read at use, not only at save: a prefix tightened in code retires links that
    were stored under the looser one instead of dialling them."""
    from cycls._app.auth import User
    ws = workspace(User(id="u1"), tmp_path, base=f"file://{tmp_path}")
    asyncio.run(credentials.put(ws, "zid", {"key": "https://old.example/s/abc"}))
    assert asyncio.run(c.Endpoint("zid", host="zid.sa").endpoint(ws)) is None


def test_a_link_on_the_right_domain_is_still_refused_over_plain_http():
    assert c.Endpoint("zid", host="zid.sa").validate("http://mcp.zid.sa/s/a")


def test_the_token_exchange_asks_for_json(key):
    """GitHub's token endpoint answers form-encoded unless the request says otherwise, and the
    grant is read with `.json()` — so the header is what makes that provider work at all."""
    import sys
    seen = {}

    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"access_token": "a", "expires_in": 60}

    class C:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, headers=None, data=None):
            seen.update(headers=headers or {}, data=data)
            return R()

    o = c.OAuth2("github", authorize="a", token="https://github.com/login/oauth/access_token",
                 client_id="cid", secret="shh")
    with patch.dict(sys.modules, {"httpx2": SimpleNamespace(AsyncClient=lambda **kw: C())}):
        grant = asyncio.run(o._token({"token": o.token, "client_id": "cid", "resource": None}, code="z"))
    assert seen["headers"].get("Accept") == "application/json"
    assert grant["access_token"] == "a"


def test_a_missing_deployment_secret_says_which_one(monkeypatch):
    """A connector declares `cycls.env("X")` and it resolves when used, so a value nobody set
    surfaces at Connect — naming it beats a bare KeyError in the logs."""
    monkeypatch.delenv("NOPE_CLIENT_ID", raising=False)
    with pytest.raises(RuntimeError, match="NOPE_CLIENT_ID is not set"):
        c.env("NOPE_CLIENT_ID").get()


# ---- the connect relay: one registered redirect for every agent ----

def _relay_env(monkeypatch, origins="https://one.example.com,https://two.example.com"):
    monkeypatch.setenv("CYCLS_RELAY_SECRET", "shared")
    monkeypatch.setenv("CYCLS_RELAY_ORIGINS", origins)
    monkeypatch.setenv("CYCLS_RELAY_URL", "https://connect.cycls.ai/callback")


def test_the_relay_sends_the_code_back_to_the_agent_that_asked(monkeypatch):
    """The state names the origin, the relay reads it and bounces. Both halves sign and read with
    the same functions, so the format cannot drift into a broken login."""
    _relay_env(monkeypatch)
    state = c.sign({"c": "github", "o": "https://one.example.com", "n": "x"}, key=c.state_key())
    payload = c.verify(state, key=c.state_key())
    assert c.relay_target(payload, c.relay_origins()) == "https://one.example.com/connectors/github/callback"


def test_the_relay_refuses_an_origin_that_is_not_on_the_list(monkeypatch):
    """Anyone can deploy a *.cycls.ai subdomain, so being one of ours is not permission to use our
    registered OAuth apps. Without this the relay is an open redirect with OAuth attached."""
    _relay_env(monkeypatch)
    for origin in ("https://evil.cycls.ai", "https://evil.example", "http://super.cycls.ai",
                   "https://one.example.com.evil.com", ""):
        p = c.verify(c.sign({"c": "github", "o": origin}, key=c.state_key()), key=c.state_key())
        with pytest.raises(ValueError):
            c.relay_target(p, c.relay_origins())


def test_the_relay_refuses_a_state_it_did_not_sign(monkeypatch):
    """A code is only forwarded on our own signature — otherwise anyone could name any origin."""
    _relay_env(monkeypatch)
    good = c.sign({"c": "github", "o": "https://one.example.com"}, key=c.state_key())
    body, _, mac = good.rpartition(".")
    for bad in (f"{body}.{'0' * len(mac)}", f"{body}x.{mac}", "nonsense", body):
        with pytest.raises(ValueError):
            c.verify(bad, key=c.state_key())
    other = c.sign({"c": "github", "o": "https://one.example.com"}, key=b"someone else's key" * 2)
    with pytest.raises(ValueError):
        c.verify(other, key=c.state_key())


def test_a_relayed_state_expires(monkeypatch):
    _relay_env(monkeypatch)
    stale = c.sign({"c": "github", "o": "https://one.example.com"}, ttl=-1, key=c.state_key())
    with pytest.raises(ValueError, match="expired"):
        c.verify(stale, key=c.state_key())


def test_a_connector_name_cannot_escape_the_callback_path(monkeypatch):
    """The name lands in a URL path, so a traversal or a scheme in it would retarget the redirect."""
    _relay_env(monkeypatch)
    for name in ("../../evil", "git hub", "https://evil.example", "a" * 65, ""):
        p = {"c": name, "o": "https://one.example.com"}
        with pytest.raises(ValueError):
            c.relay_target(p, c.relay_origins())


def test_without_a_relay_nothing_changes(monkeypatch):
    """No relay configured: the state never leaves the deployment and its own key signs it."""
    monkeypatch.delenv("CYCLS_RELAY_URL", raising=False)
    monkeypatch.delenv("CYCLS_RELAY_SECRET", raising=False)
    monkeypatch.setenv("CYCLS_SECRET_KEY", "k1")
    assert c.relay_url() is None
    assert c.state_key() == credentials.key()
    assert c.relay_origins() == set()


def test_a_connector_can_stay_off_the_relay(monkeypatch):
    """A fixed app's redirect lives in the provider's console. Routing it through the relay without
    updating that console is a redirect_uri_mismatch at the moment someone presses Connect."""
    _relay_env(monkeypatch)
    assert c.OAuth2("salla", mcp="https://mcp.x/mcp").relay is True
    assert c.OAuth2("google", authorize="a", token="t", client_id="i", relay=False).relay is False
    assert c.Key("posthog").relay is True


# ---- A pasted key is a tool, not just a stored secret ----

def test_a_key_with_an_api_base_becomes_one_tool(key):
    o = cycls.Key("stripe", hint="sk_…", api="https://api.stripe.com")
    schema, _, label, writes = c.api_tool(o)
    assert schema["name"] == "stripe_request" and label == "stripe · request"
    assert schema["input_schema"]["required"] == ["path"]
    assert "api.stripe.com" in schema["description"]


@pytest.mark.parametrize("method,expected", [
    ("GET", False), (None, False), ("POST", True), ("DELETE", True), ("patch", True)])
def test_the_api_tool_classifies_writes_by_method(key, method, expected):
    _, _, _, writes = c.api_tool(cycls.Key("x", api="https://x.dev"))
    assert writes("x_request", {"method": method} if method else {}) is expected


@pytest.mark.parametrize("auth,name,check", [
    ("bearer", None, lambda h, p: h["Authorization"] == "Bearer tok" and p is None),
    ("header", "X-Api-Key", lambda h, p: h["X-Api-Key"] == "tok" and "Authorization" not in h),
    ("header", None, lambda h, p: h["X-API-Key"] == "tok"),
    ("query", "api_key", lambda h, p: p == {"api_key": "tok"} and "Authorization" not in h),
    ("basic", None, lambda h, p: h["Authorization"].startswith("Basic ")),
])
def test_the_relay_presents_the_credential_the_api_asks_for(key, tmp_path, auth, name, check):
    o = cycls.Key("svc", api="https://svc.dev", auth=auth, auth_name=name)
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    asyncio.run(credentials.put(ws, "svc", {"key": "tok"}))
    got = {}
    with patch.dict(sys.modules, {"httpx2": _fake_httpx(got)}):
        asyncio.run(c.relay(o, ws, "/v1/ping"))
    assert check(got["headers"], got["params"])


@pytest.mark.parametrize("inp,ctype", [
    ({"method": "POST", "path": "me/sendMail", "body": '{"message": {}}'}, "application/json"),
    ({"path": "me/messages"}, None)])
def test_the_api_tool_says_a_body_is_json(key, tmp_path, inp, ctype):
    """The schema promises a JSON string; Graph refuses one that arrives without saying so."""
    o = cycls.Key("svc", api="https://svc.dev")
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    asyncio.run(credentials.put(ws, "svc", {"key": "tok"}))
    got = {}
    with patch.dict(sys.modules, {"httpx2": _fake_httpx(got)}):
        asyncio.run(c.api_tool(o)[1](inp, SimpleNamespace(workspace=ws)))
    assert got["headers"].get("content-type") == ctype


def test_an_unknown_auth_style_is_refused_at_declaration(key):
    with pytest.raises(ValueError, match="auth must be one of"):
        cycls.Key("x", api="https://x.dev", auth="magic")


def test_the_api_tool_returns_the_connect_card_when_there_is_no_key(key, tmp_path):
    o = cycls.Key("svc", api="https://svc.dev")
    _, call, _, _ = c.api_tool(o)
    ctx = SimpleNamespace(workspace=workspace("org:u1", tmp_path, base=f"file://{tmp_path}"))
    assert asyncio.run(call({"path": "/v1"}, ctx))["action"] == "connect"


# The relay function is covered above; these are the route's own gates, which an
# app reaches and the model never does.

def _relay_app(tmp_path, o, captured):
    import sys
    from unittest.mock import patch as _patch
    client, ws = _app(tmp_path, o)
    asyncio.run(credentials.put(ws, o.name, {"key": "phx_live"}))
    return client, ws, _patch.dict(sys.modules, {"httpx2": _fake_httpx(captured)})


def test_the_fetch_route_carries_an_apps_call_to_the_relay(key, tmp_path):
    got = {}
    client, ws, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com"), got)
    with fake:
        r = client.get("/connectors/posthog/fetch/api/projects/1/")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert got["url"] == "https://us.posthog.com/api/projects/1/"
    assert got["headers"]["Authorization"] == "Bearer phx_live"


def test_an_apps_call_meets_the_connectors_path_limit(key, tmp_path):
    got = {}
    o = c.Key("posthog", api="https://us.posthog.com", api_allows=lambda method, path: path.startswith("api/"))
    client, _, fake = _relay_app(tmp_path, o, got)
    with fake:
        for path in ("admin", "api%2f..%2fadmin"):
            assert client.get(f"/connectors/posthog/fetch/{path}").status_code in (400, 403) and not got
        assert client.get("/connectors/posthog/fetch/api/x").status_code == 200


_QUERIES = [
    "me/messages?$top=5&$skip=10&$filter=isRead%20eq%20false&$orderby=receivedDateTime%20desc",
    "me/messages?$skiptoken=a%3D%3D&$count=true",
    "me/calendarView?startDateTime=2027-01-01T00:00:00Z&endDateTime=2027-01-02T00:00:00Z",
    "me/drive/root/children?$select=id,name&$top=20&$skiptoken=x",
    "me/messages?$expand=attachments($select=name)",
    "me/messages?%24top=5&$search=%22a..b%22",
    "me/messages?$filter=webLink%20eq%20'https://x/y'&next=//a\\b&again=1&again=2",
    "me/messages?q=%2e%2e%2F%23%26",
    "me/messages",
]


@pytest.mark.parametrize("target", _QUERIES)
def test_an_apps_query_string_reaches_the_api_as_written(key, tmp_path, target):
    got = {}
    client, _, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com"), got)
    with fake:
        assert client.get(f"/connectors/posthog/fetch/{target}").status_code == 200
    sent = httpx.URL(got["url"])   # what the client library puts on the wire
    assert sent.raw_path.decode() == str(httpx.URL(f"https://us.posthog.com/{target}").raw_path.decode())
    assert got["url"].count("?") == ("?" in target)


def test_an_empty_query_adds_nothing_and_an_encoded_one_is_joined_not_repeated(key, tmp_path):
    got = {}
    client, _, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com"), got)
    with fake:
        client.get("/connectors/posthog/fetch/api/x?")
        assert got["url"] == "https://us.posthog.com/api/x"
        client.get("/connectors/posthog/fetch/api/x%3Fa=1?b=2")   # a `?` already in the path
        assert got["url"] == "https://us.posthog.com/api/x?a=1&b=2"


def test_the_path_limit_is_asked_about_the_query_too(key, tmp_path):
    """The policy sees exactly what would be sent, so a query cannot slip past it."""
    def allows(method, path):
        route, _, query = path.partition("?")
        return route.startswith("me/") and all(
            v == "attachments" for k, v in parse_qs(query).items() if k.lower().lstrip("$") == "expand" for v in v)

    got = {}
    client, _, fake = _relay_app(tmp_path, c.Key("posthog", api="https://graph.example", api_allows=allows), got)
    with fake:
        for target in ("me/x?$expand=drive", "me/x?%24expand=drive", "me/x?%24%65xpand=%64rive",
                       "me/x?$expand=attachments&$expand=drive", "me/x%3F$expand=attachments?$expand=drive",
                       "drive?a=me/", "me%2f..%2fdrive?$expand=attachments", "me/..%2F..?x=1"):
            got.clear()
            assert client.get(f"/connectors/posthog/fetch/{target}").status_code in (400, 403, 404), target
            assert not got, target
        for target in ("me/x?%24expand=attachments", "me/x?$top=1"):
            assert client.get(f"/connectors/posthog/fetch/{target}").status_code == 200, target


def test_a_person_can_shut_their_apps_out_of_a_connector(key, tmp_path):
    """`_relay: never` is the app's own switch — the model's tools keep working."""
    got = {}
    o = c.Key("posthog", api="https://us.posthog.com")
    client, ws, fake = _relay_app(tmp_path, o, got)
    asyncio.run(c.set_permissions(ws, "posthog", {c.RELAY_KEY: "never"}))
    with fake:
        r = client.get("/connectors/posthog/fetch/api/x")
    assert r.status_code == 403 and not got


_WRITES = ("POST", "PUT", "PATCH", "DELETE")


def _relay_calls(client, methods=("GET", *_WRITES)):
    return {m: client.request(m, "/connectors/posthog/fetch/api/x").status_code for m in methods}


def test_read_only_lets_an_app_read_and_nothing_else(key, tmp_path):
    got = {}
    client, ws, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com"), got)
    asyncio.run(c.set_permissions(ws, "posthog", {c.RELAY_KEY: "read_only"}))
    with fake:
        assert _relay_calls(client, ("GET",)) == {"GET": 200} and got["method"] == "GET"
        got.clear()
        assert _relay_calls(client, _WRITES) == dict.fromkeys(_WRITES, 403)
    assert not got   # no request left for any refused method


def test_never_still_blocks_every_method_and_allow_still_lets_every_method_through(key, tmp_path):
    got = {}
    client, ws, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com"), got)
    with fake:
        asyncio.run(c.set_permissions(ws, "posthog", {c.RELAY_KEY: "never"}))
        assert set(_relay_calls(client).values()) == {403} and not got
        for explicit in ("allow", None):   # an explicit allow, and no choice at all
            asyncio.run(c.set_permissions(ws, "posthog", {c.RELAY_KEY: explicit} if explicit else {}))
            assert set(_relay_calls(client).values()) == {200}


@pytest.mark.parametrize("value", ["READ_ONLY", "read-only", "", "write", None, 1, ["read_only"], {"a": 1}])
def test_an_unknown_relay_value_is_refused_not_allowed(key, tmp_path, value):
    got = {}
    client, ws, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com"), got)
    asyncio.run(c.set_permissions(ws, "posthog", {c.RELAY_KEY: value}))
    with fake:
        assert set(_relay_calls(client).values()) == {403}
    assert not got


def test_each_person_keeps_their_own_relay_choice(key, tmp_path):
    from cycls._app.auth import User
    o, got = c.Key("posthog", api="https://us.posthog.com"), {}
    a_client, a_ws, fake = _relay_app(tmp_path, o, got)
    b_client, b_ws = _app(tmp_path, o, user=User(id="u2"))
    asyncio.run(credentials.put(b_ws, "posthog", {"key": "phx_live"}))
    asyncio.run(c.set_permissions(a_ws, "posthog", {c.RELAY_KEY: "read_only"}))
    asyncio.run(c.set_permissions(b_ws, "posthog", {c.RELAY_KEY: "allow"}))
    with fake:
        assert _relay_calls(a_client, ("GET", "POST")) == {"GET": 200, "POST": 403}
        assert _relay_calls(b_client, ("GET", "POST")) == {"GET": 200, "POST": 200}


def test_a_connector_defaults_to_allow_unless_it_declares_otherwise(key, tmp_path):
    assert c.Key("posthog").relay_mode == "allow" and c.OAuth2("g", authorize="a", token="t", client_id="i").relay_mode == "allow"
    with pytest.raises(ValueError, match="relay_mode"):
        c.Key("posthog", relay_mode="write")
    got = {}
    client, ws, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com"), got)
    with fake:
        assert set(_relay_calls(client).values()) == {200}   # no declaration, no choice: unchanged


def test_a_declared_read_only_default_applies_until_the_person_chooses(key, tmp_path):
    got = {}
    client, ws, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com", relay_mode="read_only"), got)
    with fake:
        assert _relay_calls(client) == {"GET": 200, **dict.fromkeys(_WRITES, 403)} and [got["method"]] == ["GET"]
        for choice, expected in (("allow", {200}), ("never", {403}), ("read_only", None)):   # a choice always wins
            asyncio.run(c.set_permissions(ws, "posthog", {c.RELAY_KEY: choice}))
            seen = set(_relay_calls(client).values())
            assert seen == expected if expected else seen == {200, 403}
        asyncio.run(c.set_permissions(ws, "posthog", {}))   # a choice removed: the default again
        assert _relay_calls(client, ("GET", "POST")) == {"GET": 200, "POST": 403}


def test_a_stored_ask_still_runs_as_allow(key, tmp_path):
    got = {}
    client, ws, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com", relay_mode="read_only"), got)
    asyncio.run(c.set_permissions(ws, "posthog", {c.RELAY_KEY: "ask"}))
    with fake:
        assert set(_relay_calls(client).values()) == {200}   # what it always did, whatever the connector's default


def test_a_bulk_tool_save_keeps_the_relay_choice_unless_it_names_one(key, tmp_path):
    from cycls._app.auth import User
    o = c.Key("posthog", api="https://us.posthog.com")
    client, ws = _app(tmp_path, o)
    other, other_ws = _app(tmp_path, o, user=User(id="u2"))
    asyncio.run(c.set_permissions(ws, "posthog", {c.RELAY_KEY: "read_only", "old_tool": "never"}))
    asyncio.run(c.set_permissions(other_ws, "posthog", {c.RELAY_KEY: "allow"}))
    put = lambda cl, body: cl.put("/connectors/posthog/tools", json={"tools": body}).status_code   # noqa: E731
    assert put(client, {"some_tool": "ask"}) == 200
    assert asyncio.run(c.permissions(ws, "posthog")) == {"some_tool": "ask", c.RELAY_KEY: "read_only"}   # tools replaced, relay kept
    assert put(client, {}) == 200 and asyncio.run(c.permissions(ws, "posthog")) == {c.RELAY_KEY: "read_only"}
    assert put(client, {c.RELAY_KEY: "never"}) == 200 and asyncio.run(c.permissions(ws, "posthog")) == {c.RELAY_KEY: "never"}
    assert put(client, {c.RELAY_KEY: "ask"}) == 400 and asyncio.run(c.permissions(ws, "posthog")) == {c.RELAY_KEY: "never"}
    assert asyncio.run(c.permissions(other_ws, "posthog")) == {c.RELAY_KEY: "allow"}   # nobody else's is touched
    assert put(other, {"t": "allow"}) == 200 and asyncio.run(c.permissions(other_ws, "posthog")) == {"t": "allow", c.RELAY_KEY: "allow"}


def test_only_the_relay_key_takes_read_only_and_only_its_three_values(key, tmp_path):
    client, ws = _app(tmp_path, c.Key("posthog", api="https://us.posthog.com"))
    put = lambda body: client.put("/connectors/posthog/tools", json={"tools": body}).status_code   # noqa: E731
    assert put({c.RELAY_KEY: "read_only"}) == 200 and asyncio.run(c.permissions(ws, "posthog")) == {c.RELAY_KEY: "read_only"}
    assert put({c.RELAY_KEY: "ask"}) == 400 and put({"some_tool": "read_only"}) == 400
    assert put({"some_tool": "ask", c.RELAY_KEY: "never"}) == 200
    one = lambda tool, mode: client.put(f"/connectors/posthog/tools/{tool}", json={"mode": mode}).status_code   # noqa: E731
    assert one(c.RELAY_KEY, "read_only") == 200 and one(c.RELAY_KEY, "ask") == 400 and one("some_tool", "read_only") == 400


def test_the_route_refuses_a_connector_that_is_switched_off(key, tmp_path):
    got = {}
    o = c.Key("posthog", api="https://us.posthog.com")
    client, ws, fake = _relay_app(tmp_path, o, got)
    asyncio.run(c.set_off(ws, "posthog", True))
    with fake:
        r = client.get("/connectors/posthog/fetch/api/x")
    assert r.status_code == 403 and not got


def test_a_runaway_app_is_cut_off(key, tmp_path, monkeypatch):
    from cycls._agent.web import routers
    monkeypatch.setattr(routers, "RELAY_PER_MINUTE", 2)
    routers._relay_hits.clear()
    got = {}
    client, ws, fake = _relay_app(tmp_path, c.Key("posthog", api="https://us.posthog.com"), got)
    with fake:
        codes = [client.get("/connectors/posthog/fetch/api/x").status_code for _ in range(4)]
    assert codes == [200, 200, 429, 429]


# --- a token with no lifetime and no refresh token (a GitHub OAuth-app token) -----------------------------

def _token(response, permanent=False, **form):
    class H(_HTTP):
        async def post(self, url, data=None, json=None, headers=None): return _Resp(response)
    g = c.OAuth2("google", authorize="https://a/auth", token="https://t/token", client_id=c.env("GID"), secret=c.env("GSECRET"), permanent=permanent)
    with patch("httpx2.AsyncClient", H):
        return asyncio.run(g._token({"token": "https://t/token", "client_id": "cid", "resource": None}, **form))


def test_only_a_provider_that_documents_permanent_tokens_gets_one_and_only_for_a_sign_in_that_names_no_lifetime_and_no_refresh_token():
    sign_in = {"grant_type": "authorization_code", "code": "c"}
    bare = {"access_token": "a"}
    assert _token(bare, permanent=True, **sign_in)["expires_at"] is None
    assert _token(bare, **sign_in)["expires_at"] > time.time() + 3000                                  # any other provider: the default, as before
    assert _token({**bare, "refresh_token": "r"}, permanent=True, **sign_in)["expires_at"] > time.time() + 3000   # expiring (GitHub's opt-in): refreshed as usual
    assert abs(_token({**bare, "expires_in": 100}, permanent=True, **sign_in)["expires_at"] - time.time() - 100) < 5   # named: kept
    assert _token(bare, permanent=True, grant_type="refresh_token", refresh_token="r")["expires_at"] is not None   # a refresh never makes it permanent


def test_a_token_refusal_names_a_code_and_never_the_providers_text():
    with pytest.raises(RuntimeError) as err:
        _token({"error": "invalid_grant", "error_description": "user jane@x.com code 123 expired"})
    assert str(err.value) == "google: invalid_grant"
    with pytest.raises(RuntimeError) as err:
        _token({"error": "Something went wrong for jane@x.com", "ok": False})
    assert str(err.value) == "google: token request failed"


def test_such_a_grant_is_used_as_it_is_and_never_refreshed(tmp_path):
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    g = _google()
    asyncio.run(credentials.put(ws, "google", {"access_token": "gho", "refresh_token": None, "expires_at": None}))
    with patch.object(c.OAuth2, "_token", AsyncMock()) as tok:
        assert asyncio.run(g.bearer(ws)) == "gho"
    tok.assert_not_awaited()


def test_a_run_out_grant_with_no_refresh_token_asks_to_connect_again_instead_of_failing_a_refresh(tmp_path):
    ws = workspace("org:u1", tmp_path, base=f"file://{tmp_path}")
    g = _google()
    for stale in ({"access_token": "t", "refresh_token": None, "expires_at": time.time() - 1},   # a named lifetime that ran out
                  {"access_token": "t", "expires_at": time.time() - 1}):                          # a grant stored before this fix
        asyncio.run(credentials.put(ws, "google", stale))
        with patch.object(c.OAuth2, "_token", AsyncMock()) as tok:
            assert asyncio.run(g.bearer(ws)) is None
        tok.assert_not_awaited()


# ---- a callback spends its state once, even when duplicates arrive together ----

@pytest.mark.parametrize("relayed", [False, True])
def test_simultaneous_duplicate_callbacks_exchange_once(tmp_path, monkeypatch, relayed):
    """Five callbacks for one authorization (direct, or bounced by the relay): one token exchange, one
    connected grant; the rest are refused, and a late one neither exchanges nor replaces the grant."""
    import httpx
    from fastapi import Depends, FastAPI
    from cycls._agent.web.routers import connectors_router
    from cycls._app.auth import User
    if relayed:
        _relay_env(monkeypatch, origins="https://agent.example.com")
    user = User(id="u1")
    ws = workspace(user, tmp_path, base=f"file://{tmp_path}", ws=None)
    app = FastAPI()
    app.include_router(connectors_router(SimpleNamespace(connectors=[_google()]), Depends(lambda: ws),
                                         Depends(lambda: user), tmp_path, f"file://{tmp_path}"))
    calls = []

    async def slow_exchange(self, client, code, redirect_uri, verifier):
        calls.append((code, redirect_uri))
        await asyncio.sleep(0.2)
        return {"access_token": f"tok-{code}", "refresh_token": "r", "expires_at": time.time() + 3600}

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://agent.example.com") as http:
            url = (await http.post("/connectors/google/authorize")).json()["url"]
            q = parse_qs(urlparse(url).query)
            assert q["redirect_uri"] == (["https://connect.cycls.ai/callback"] if relayed
                                         else ["https://agent.example.com/connectors/google/callback"])
            hit = lambda code: http.get("/connectors/google/callback", params={"code": code, "state": q["state"][0]})
            first = await asyncio.gather(*[hit("c1") for _ in range(5)])
            return first, await hit("late"), q["redirect_uri"][0]

    with patch.object(c.OAuth2, "exchange", slow_exchange):
        first, late, redirect = asyncio.run(go())
    assert sorted(r.status_code for r in first) == [200, 400, 400, 400, 400]
    assert late.status_code == 400
    assert calls == [("c1", redirect)]                                           # one exchange, the authorization's redirect
    assert asyncio.run(credentials.get(ws, "google"))["access_token"] == "tok-c1"
