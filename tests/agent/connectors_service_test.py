"""cycls.connectors: the public client of the private connector service, against a made-up catalog and a fake
service. What it must hold: approval before any write, once; only listed tools; public approved hosts only; the
Cycls key and the refresh token never sent; nothing offered, and nothing lost, when the service is down."""
import asyncio
import copy
import json
from types import SimpleNamespace

import cloudpickle
import httpx2
import pytest

from cycls import connectors as cc
from cycls._agent import connect
from cycls._app.db import workspace
from cycls.connectors import net, service
from cycls.connectors import tools as rules

KEY = "cycls-key-that-must-not-travel"


def _schema():
    return {"type": "object", "properties": {"q": {"type": "string"}}}


def _tool(name):
    return {"name": name, "description": "d", "inputSchema": _schema()}


CATALOG = {
    "protocol": 1,
    "read_words": {"write": ["create", "delete"], "read": ["get", "list"], "compound": ["and"]},
    "connectors": {
        "tracker": {
            "card": {"title": "Tracker"},
            "auth": {"kind": "app", "client_id_env": "TRACKER_CLIENT_ID", "secret_env": "TRACKER_CLIENT_SECRET",
                     "authorize": "https://id.example.com/authorize", "token": "https://id.example.com/token"},
            "guidance": "g",
            "service": {"tools": [_tool("search"), _tool("create")], "writes": ["create"]},
        },
        "board": {
            "card": {"title": "Board"},
            "auth": {"kind": "pinned", "mcp": "https://mcp.example.com/mcp"},
            "guidance": "",
            "vendor": {"url": "https://mcp.example.com/mcp", "policy": "allowlist", "hosts": ["mcp.example.com"],
                       "reads": ["read_it"], "writes": ["change_it"]},
        },
    },
}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("CYCLS_SECRET_KEY", "k1")
    monkeypatch.setenv("CYCLS_API_KEY", KEY)
    monkeypatch.setenv("TRACKER_CLIENT_ID", "cid")
    monkeypatch.setenv("TRACKER_CLIENT_SECRET", "shh")
    monkeypatch.setattr("cycls._function.main._get_api_key", lambda: KEY)


def _bundle(**settings):
    return cc.load_connectors(["tracker", "board"], settings=cc.Settings(catalog=copy.deepcopy(CATALOG), **settings))


def _ctx(tmp_path, *, approvals=(), user="u1", chat="c1"):
    return SimpleNamespace(workspace=workspace(user, tmp_path, base=f"file://{tmp_path}"), user=user, chat_id=chat,
                           approvals=set(approvals), connectors_strict=False)


class Fake:
    """The service: records what reaches it, and answers as told."""

    def __init__(self, monkeypatch, answer=None):
        self.requests, self.answer = [], answer or (lambda r: httpx2.Response(200, json={"result": "done"}))
        monkeypatch.setattr(service, "transport", httpx2.MockTransport(self))

    def __call__(self, request):
        self.requests.append(request)
        return self.answer(request)


async def _handlers(bundle, name, ctx):
    server = next(s for s, n in zip(bundle.mcp_servers, bundle.names) if n == name)
    _, handlers, _ = await server.discover("at-1")
    return handlers


def _gated(tmp_path, inner=None, *, write=True):
    calls = []

    async def ran(inp, ctx):
        calls.append(inp)
        return "created"

    handler = rules.guarded("tracker", "tracker", "create", inner or ran, write=write)
    return handler, calls


def test_a_write_asks_first_then_runs_once(tmp_path):
    async def go():
        handler, calls = _gated(tmp_path)
        card = await handler({"q": "a"}, _ctx(tmp_path))
        assert card["action"] == "confirm" and calls == []
        approved = _ctx(tmp_path, approvals=[card["key"]])
        assert await handler({"q": "a"}, approved) == "created"
        assert await handler({"q": "a"}, approved) == rules.USED
        assert (await handler({"q": "b"}, approved))["action"] == "confirm"   # changed arguments ask again
        assert calls == [{"q": "a"}]

    asyncio.run(go())


def test_a_key_the_person_was_never_shown_runs_nothing(tmp_path):
    async def go():
        handler, calls = _gated(tmp_path)
        forged = _ctx(tmp_path, approvals=[connect.approval_key("tracker_create", {"q": "a"})])
        assert (await handler({"q": "a"}, forged))["action"] == "confirm" and calls == []

    asyncio.run(go())


def test_concurrent_approved_calls_run_once(tmp_path):
    async def go():
        handler, calls = _gated(tmp_path)
        card = await handler({"q": "a"}, _ctx(tmp_path))
        approved = _ctx(tmp_path, approvals=[card["key"]])
        results = await asyncio.gather(*(handler({"q": "a"}, approved) for _ in range(5)))
        assert results.count("created") == 1 and len(calls) == 1

    asyncio.run(go())


def test_an_unknown_outcome_is_never_repeated(tmp_path):
    async def go():
        async def lost(inp, ctx):
            raise service.ServiceError("no answer", unknown=True)

        handler, _ = _gated(tmp_path, lost)
        for expected in (rules.UNKNOWN, rules.UNKNOWN):
            card = await handler({"q": "a"}, _ctx(tmp_path, chat=expected[:3] + str(id(expected))))
            key = connect.approval_key("tracker_create", {"q": "a"})
            ctx = _ctx(tmp_path, chat=expected[:3] + str(id(expected)), approvals=[key])
            assert card["action"] == "confirm"
            assert await handler({"q": "a"}, ctx) == expected

    asyncio.run(go())


def test_the_service_gets_the_token_and_nothing_else_secret(tmp_path, monkeypatch):
    fake = Fake(monkeypatch)

    async def go():
        ctx = _ctx(tmp_path)
        await connect.put_secret(ctx.workspace, "tracker",
                                 {"access_token": "at-1", "refresh_token": "rt-secret", "expires_at": None})
        handlers = await _handlers(_bundle(), "tracker", ctx)
        assert await handlers["tracker_search"]({"q": "x"}, ctx) == "done"

    asyncio.run(go())
    sent = fake.requests[0]
    wire = str(sent.headers) + sent.content.decode()
    assert sent.headers["authorization"] == "Bearer at-1" and len(sent.headers[service.HEADER]) == 64
    assert KEY not in wire and "rt-secret" not in wire and "shh" not in wire
    assert json.loads(sent.content)["approval"] is None


def test_a_write_reaches_the_service_only_after_approval(tmp_path, monkeypatch):
    fake = Fake(monkeypatch)

    async def go():
        ctx = _ctx(tmp_path)
        await connect.put_secret(ctx.workspace, "tracker", {"access_token": "at-1", "expires_at": None})
        handlers = await _handlers(_bundle(), "tracker", ctx)
        card = await handlers["tracker_create"]({"q": "x"}, ctx)
        assert card["action"] == "confirm" and fake.requests == []
        approved = _ctx(tmp_path, approvals=[card["key"]])
        assert await handlers["tracker_create"]({"q": "x"}, approved) == "done"
        assert json.loads(fake.requests[0].content)["approval"] == connect.approval_key("create", {"q": "x"})

    asyncio.run(go())


@pytest.mark.parametrize("failure", [httpx2.ConnectError, httpx2.ReadTimeout])
def test_an_unreachable_service_fails_safely(tmp_path, monkeypatch, failure):
    def broken(request):
        raise failure("boom")

    Fake(monkeypatch, broken)

    async def go():
        ctx = _ctx(tmp_path)
        await connect.put_secret(ctx.workspace, "tracker", {"access_token": "at-1", "expires_at": None})
        handlers = await _handlers(_bundle(), "tracker", ctx)
        assert (await handlers["tracker_search"]({}, ctx)).startswith("Error:")
        card = await handlers["tracker_create"]({}, ctx)
        said = await handlers["tracker_create"]({}, _ctx(tmp_path, approvals=[card["key"]]))
        # nothing sent: say so. Sent with no answer: may have happened, never repeat
        assert said.startswith("Error:") if failure is httpx2.ConnectError else said == rules.UNKNOWN
        grant, _ = await connect.get_grant(ctx.workspace, "tracker")
        assert grant["access_token"] == "at-1"

    asyncio.run(go())


def test_no_catalog_means_no_connectors_and_a_working_agent(monkeypatch):
    Fake(monkeypatch, lambda r: httpx2.Response(503, json={"error": "down"}))
    bundle = cc.load_connectors(["tracker"])
    assert bundle.connectors == [] and bundle.mcp_servers == [] and bundle.setup is None


def test_a_catalog_of_another_protocol_is_not_used():
    bundle = cc.load_connectors(["tracker"], settings=cc.Settings(catalog={**CATALOG, "protocol": 2}))
    assert bundle.connectors == []


def test_only_known_connectors_with_their_credentials_load(monkeypatch):
    with pytest.raises(cc.ConfigError):
        cc.load_connectors(["nope"], settings=cc.Settings(catalog=CATALOG))
    monkeypatch.delenv("TRACKER_CLIENT_ID")
    with pytest.raises(cc.ConfigError):
        cc.load_connectors(["tracker"], settings=cc.Settings(catalog=CATALOG))


def test_a_bundle_pickles_without_any_secret():
    blob = cloudpickle.dumps(_bundle())
    assert KEY.encode() not in blob and b"shh" not in blob


def test_the_service_is_https_only():
    with pytest.raises(ValueError):
        service.Service("http://cycls-connectors.cycls.ai")


def test_a_read_is_not_resent_and_a_long_one_is_cut(tmp_path):
    async def go():
        sent = []

        async def answer(inp, ctx):
            sent.append(inp)
            return "Error: no such board" if inp["q"] == "bad" else "x" * (rules.RESULT_CAP + 5)

        handler, _ = _gated(tmp_path, answer, write=False)
        ctx = _ctx(tmp_path)
        assert (await handler({"q": "bad"}, ctx)).endswith(rules.RECOVER)
        assert await handler({"q": "bad"}, ctx) == rules.REFUSED
        assert "output cut at" in await handler({"q": "ok"}, ctx)
        assert await handler({"q": "ok"}, ctx) == rules.REPEATED and len(sent) == 2

    asyncio.run(go())


def test_only_listed_vendor_tools_are_offered():
    listed = [SimpleNamespace(name=n, description="d", input_schema=_schema(), annotations=None,
                              model_copy=lambda update, n=n: SimpleNamespace(name=n, **update))
              for n in ("read_it", "change_it", "drop_everything")]
    found = rules.allowlisted(listed, "board", "https://mcp.example.com/mcp", {"read_it"}, {"change_it"}, strict=False)
    assert [t.name for t in found] == ["read_it", "change_it"]
    assert [t.annotations.read_only_hint for t in found] == [True, False]


def test_the_turns_selection_refuses_other_connectors(tmp_path):
    async def go():
        _bundle().select_turn(SimpleNamespace(connectors=["@board"], connectors_strict=False))
        handler, calls = _gated(tmp_path)
        assert await handler({}, _ctx(tmp_path)) == rules.NOT_SELECTED and calls == []

    try:
        asyncio.run(go())
    finally:
        rules.selection.set(frozenset())


@pytest.mark.parametrize("url", [
    "http://mcp.example.com/x", "https://evil.example.net/x", "https://mcp.example.com:8443/x",
    "https://u:p@mcp.example.com/x", "https://127.0.0.1/x", "https://[::1]/x", "https://169.254.169.254/x",
])
def test_an_unapproved_address_is_never_dialled(monkeypatch, url):
    seen = []
    monkeypatch.setattr(net, "transport", httpx2.MockTransport(lambda r: seen.append(r) or httpx2.Response(200)))

    async def go():
        async with net.client(("mcp.example.com",)) as http:
            with pytest.raises(net.UnsafeEndpoint):
                await http.get(url)

    asyncio.run(go())
    assert seen == []


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.1", "192.168.1.1", "172.16.0.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
    "::1", "fe80::1", "fd00:ec2::254", "::ffff:127.0.0.1", "64:ff9b::a9fe:a9fe", "2002:7f00:1::1", "::127.0.0.1",
])
def test_a_name_that_resolves_inward_is_refused(monkeypatch, address):
    async def resolved(host):
        return {"8.8.8.8", address}

    monkeypatch.setattr(net, "_resolve", resolved)
    monkeypatch.setattr(net, "transport", httpx2.MockTransport(lambda r: httpx2.Response(200)))

    async def go():
        async with net.client(("mcp.example.com",)) as http:
            with pytest.raises(net.UnsafeEndpoint):
                await http.get("https://mcp.example.com/x")

    asyncio.run(go())


def test_the_checked_address_is_the_one_dialled_and_redirects_are_not_followed(monkeypatch):
    seen = []

    async def resolved(host):
        return {"8.8.8.8"}

    monkeypatch.setattr(net, "_resolve", resolved)
    monkeypatch.setattr(net, "transport", httpx2.MockTransport(
        lambda r: seen.append(r) or httpx2.Response(302, headers={"location": "https://169.254.169.254/"})))

    async def go():
        async with net.client(("mcp.example.com",)) as http:
            assert (await http.get("https://mcp.example.com/x")).status_code == 302

    asyncio.run(go())
    assert [(r.url.host, r.headers["host"], r.extensions["sni_hostname"]) for r in seen] == [
        ("8.8.8.8", "mcp.example.com", "mcp.example.com")]


@pytest.mark.parametrize("methods", [["none"], ["client_secret_basic"]])
def test_a_vendor_sign_in_and_refresh_stay_on_approved_hosts(tmp_path, monkeypatch, methods):
    base_url, sent = "https://mcp.example.com", []

    def vendor(request):
        sent.append(request)
        path = request.url.path
        if "protected-resource" in path:
            return httpx2.Response(200, json={"authorization_servers": [base_url], "resource": base_url + "/mcp"})
        if "authorization-server" in path:
            return httpx2.Response(200, json={"issuer": base_url, "token_endpoint_auth_methods_supported": methods,
                                              "authorization_endpoint": base_url + "/authorize",
                                              "token_endpoint": base_url + "/token",
                                              "registration_endpoint": base_url + "/register"})
        if path == "/register":
            secret = {} if methods == ["none"] else {"client_secret": "its-own"}
            return httpx2.Response(201, json={"client_id": "dyn", **secret})
        return httpx2.Response(200, json={"access_token": "at", "refresh_token": "rt", "expires_in": 60})

    async def resolved(host):
        return {"8.8.8.8"}

    monkeypatch.setattr(net, "_resolve", resolved)
    monkeypatch.setattr(net, "transport", httpx2.MockTransport(vendor))

    async def go():
        board = _bundle().connectors[1]
        ws = _ctx(tmp_path).workspace
        client = await board.client(ws, "https://agent.example/connectors/board/callback")
        grant = await board.exchange(client, "code", "https://agent.example/connectors/board/callback", "v")
        assert grant["resource"] == base_url + "/mcp" and ("client_secret" in grant) is (methods != ["none"])
        assert (await board.refresh(grant))["access_token"] == "at"
        assert ("authorization" in sent[-1].headers) is (methods != ["none"])

    asyncio.run(go())


@pytest.mark.parametrize("kind, kept", [("invalid_grant", False), ("unreachable", True)])
def test_a_brokered_sign_in_is_dropped_only_when_revoked(tmp_path, monkeypatch, kind, kept):
    from cycls.connectors.signin import SiteSignIn
    Fake(monkeypatch, lambda r: httpx2.Response(400, json={"error": "plain words", "kind": kind}))
    site = SiteSignIn("site", service=service.Service(), intro="")

    async def go():
        ws = _ctx(tmp_path).workspace
        await connect.put_secret(ws, "site", {"access_token": "a", "refresh_token": "r", "expires_at": 1})
        assert await site.bearer(ws) is None
        grant, _ = await connect.get_grant(ws, "site")
        assert (grant is not None) is kept

    asyncio.run(go())


@pytest.mark.parametrize("value, ok", [
    ("https://company.odoo.com", True), ("https://company.odoo.com/mcp", True), ("https://localhost.local", False),
    ("https://10.0.0.1", False), ("https://metadata.google.internal", False), ("http://company.odoo.com", False),
    ("https://company.odoo.com/admin", False), ("https://[::1]", False),
])
def test_a_persons_address_must_be_public(value, ok):
    from cycls.connectors.signin import instance_url
    assert bool(instance_url(value)) is ok


def test_an_address_is_saved_and_an_expired_sign_in_keeps_it(tmp_path):
    from cycls.connectors.signin import AddressSignIn
    odoo = AddressSignIn("odoo", service=service.Service(), intro="", example="")

    async def go():
        ws = _ctx(tmp_path).workspace
        assert await odoo.set_address(ws, "https://acme.odoo.com") is True
        await connect.put_secret(ws, "odoo", {"access_token": "old", "expires_at": 1, "mcp": "https://acme.odoo.com/mcp"})
        assert await odoo.bearer(ws) is None
        assert (await connect.get_grant(ws, "odoo"))[0] is None
        assert await odoo.endpoint(ws) == service.URL + "/v1/connectors/odoo/acme.odoo.com/mcp"

    asyncio.run(go())
