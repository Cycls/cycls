"""Tests for cycls.DB — async JSON KV over object storage at any URL.

Each test opens a real DB at a tmp path (file:// backend), exercising the
substrate that everything else depends on.
"""
import asyncio
from pathlib import Path

import pytest

from cycls._app import db
from cycls._app.db import DB


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def workspace(tmp_path):
    return db.workspace("tenant", tmp_path, base=f"file://{tmp_path}")


# ---------------------------------------------------------------------------
# URL composition
# ---------------------------------------------------------------------------

def test_workspace_personal_data_path(tmp_path):
    ws = db.workspace("user", tmp_path, base=f"file://{tmp_path}")
    assert ws.path == "user/.db"


def test_workspace_org_data_path(tmp_path):
    ws = db.workspace("org:member_1", tmp_path, base=f"file://{tmp_path}")
    assert ws.path == "org/.db/member_1"


def test_workspace_url_with_bucket(tmp_path):
    ws = db.workspace("user", tmp_path, base="gs://cycls-ws-myagent")
    assert ws.path == "user/.db"
    assert ws.base == "gs://cycls-ws-myagent"


def test_workspace_url_with_bucket_org(tmp_path):
    ws = db.workspace("org:member_1", tmp_path, base="gs://cycls-ws-myagent")
    assert ws.path == "org/.db/member_1"
    assert ws.base == "gs://cycls-ws-myagent"


def test_workspace_volume_property(tmp_path):
    assert db.workspace("org:member_1", tmp_path).volume == tmp_path
    assert db.workspace("user", tmp_path).volume == tmp_path


# ---------------------------------------------------------------------------
# Multi-workspace mode (ws=) — docs/workspaces.md
# ---------------------------------------------------------------------------

def test_workspace_ws_org_personal(tmp_path):
    ws = db.workspace("org:member_1", tmp_path, base=f"file://{tmp_path}", ws="u-member_1")
    assert ws.root == tmp_path / "org" / "ws" / "u-member_1"
    assert ws.path == "org/ws/u-member_1/.db/member_1"
    assert ws.ws == "u-member_1"
    assert ws.volume == tmp_path


def test_workspace_ws_solo_user_is_the_root(tmp_path):
    """A solo account's personal workspace collapses to the account root —
    the legacy layout; solo data never migrates for the workspaces flag."""
    ws = db.workspace("user", tmp_path, ws="u-user")
    assert ws.root == tmp_path / "user"
    assert ws.path == "user/.db"
    assert ws.volume == tmp_path


def test_workspace_ws_team_id(tmp_path):
    ws = db.workspace("org:member_1", tmp_path, ws="t-abc123")
    assert ws.root == tmp_path / "org" / "ws" / "t-abc123"
    assert ws.path == "org/ws/t-abc123/.db/member_1"


def test_workspace_ws_invalid_id_raises(tmp_path):
    for bad in ("..", "u-", "t-", "shared", "u-a/b", "u-a.b", "x-abc", "u-../evil", ""):
        with pytest.raises(ValueError):
            db.workspace("org:member_1", tmp_path, ws=bad)


def test_workspace_subject_traversal_raises(tmp_path):
    for bad in ("..", ".", "../evil", "a/b", "org:..", "org:a/b", "..\\evil"):
        with pytest.raises(ValueError):
            db.workspace(bad, tmp_path)


# ---------------------------------------------------------------------------
# Basic ops
# ---------------------------------------------------------------------------

def test_put_get_round_trip(workspace):
    async def t():
        db = DB(workspace)
        await db.put("test/k", {"a": 1})
        assert await db.get("test/k") == {"a": 1}
    _run(t())


def test_get_missing_returns_none(workspace):
    async def t():
        db = DB(workspace)
        assert await db.get("nope") is None
    _run(t())


def test_get_missing_returns_default(workspace):
    async def t():
        db = DB(workspace)
        assert await db.get("nope", default={"x": 0}) == {"x": 0}
    _run(t())


def test_delete(workspace):
    async def t():
        db = DB(workspace)
        await db.put("k", 1)
        await db.delete("k")
        assert await db.get("k") is None
    _run(t())


def test_json_roundtrip_preserves_types(workspace):
    async def t():
        db = DB(workspace)
        for v in [{"a": 1}, [1, 2, 3], "string", 42, True, False, None]:
            await db.put("k", v)
            assert await db.get("k") == v
    _run(t())


def test_overwrite(workspace):
    async def t():
        db = DB(workspace)
        await db.put("k", "first")
        await db.put("k", "second")
        assert await db.get("k") == "second"
    _run(t())


# ---------------------------------------------------------------------------
# Iteration
# ---------------------------------------------------------------------------

def test_items_returns_all(workspace):
    async def t():
        db = DB(workspace)
        await db.put("a", 1)
        await db.put("b", 2)
        await db.put("c", 3)
        items = sorted([(k, v) async for k, v in db.items()])
        assert items == [("a", 1), ("b", 2), ("c", 3)]
    _run(t())


def test_items_returns_full_keys(workspace):
    """Keys come back as stored — no automatic prefix stripping."""
    async def t():
        db = DB(workspace)
        await db.put("sessions/abc", "value")
        keys = [k async for k, _ in db.items(prefix="sessions/")]
        assert keys == ["sessions/abc"]
    _run(t())


def test_items_filtered_by_prefix(workspace):
    async def t():
        db = DB(workspace)
        await db.put("foo/1", 1)
        await db.put("foo/2", 2)
        await db.put("bar/1", 3)
        items = sorted([(k, v) async for k, v in db.items(prefix="foo/")])
        assert items == [("foo/1", 1), ("foo/2", 2)]
    _run(t())


def test_items_empty(workspace):
    async def t():
        db = DB(workspace)
        items = [i async for i in db.items()]
        assert items == []
    _run(t())


def test_prefix_isolation(workspace):
    """Prefixes are caller convention; same suffix under two prefixes never collides."""
    async def t():
        db = DB(workspace)
        await db.put("sessions/k", "session-value")
        await db.put("usage/k", "usage-value")
        assert await db.get("sessions/k") == "session-value"
        assert await db.get("usage/k") == "usage-value"
        s = sorted([k async for k, _ in db.items(prefix="sessions/")])
        u = sorted([k async for k, _ in db.items(prefix="usage/")])
        assert s == ["sessions/k"] and u == ["usage/k"]
    _run(t())


# ---------------------------------------------------------------------------
# create=True — a write that refuses to clobber (docs/notes/runs.md)
# ---------------------------------------------------------------------------

def test_create_refuses_to_overwrite_and_leaves_the_value(workspace):
    async def t():
        d = DB(workspace)
        await d.put("chat/c/000000", {"turn": "first"}, create=True)
        with pytest.raises(db.Conflict) as e:
            await d.put("chat/c/000000", {"turn": "second"}, create=True)
        assert e.value.key == "chat/c/000000"
        assert await d.get("chat/c/000000") == {"turn": "first"}
    _run(t())


def test_put_still_overwrites_by_default(workspace):
    """put_meta and the KV tool rewrite in place."""
    async def t():
        d = DB(workspace)
        await d.put("k", "one")
        await d.put("k", "two")
        assert await d.get("k") == "two"
    _run(t())


def test_concurrent_creates_leave_exactly_one_winner(workspace):
    """The duplicate-POST case: whoever loses gets Conflict, not a torn file."""
    async def t():
        d = DB(workspace)
        results = await asyncio.gather(
            *[d.put("chat/c/000000", {"writer": i}, create=True) for i in range(8)],
            return_exceptions=True)
        won = [r for r in results if not isinstance(r, BaseException)]
        assert len(won) == 1 and isinstance(won[0], str), results   # the winner gets its new version
        assert all(isinstance(r, db.Conflict) for r in results if isinstance(r, BaseException))
        assert (await d.get("chat/c/000000"))["writer"] in range(8)
    _run(t())


def test_keys_lists_a_file_it_cannot_decode(workspace):
    """`scan` reads bodies and drops what it cannot parse; `keys` must not, or a
    torn file's slot is handed out again: `turn_end` counts every slot taken."""
    async def t():
        d = DB(workspace)
        await d.put("chat/c/000000", {"ok": True})
        torn = Path(workspace.base[7:]) / workspace.path / "chat" / "c" / "000001.json"
        torn.write_bytes(b"{not json")
        assert await d.keys(glob="chat/c/[0-9]*") == ["chat/c/000000", "chat/c/000001"]
        scanned = sorted([k async for k, _ in d.scan(glob="chat/c/[0-9]*")])
        assert scanned == ["chat/c/000000"], "scan is body-parsing, as documented"
    _run(t())



def test_gcs_create_sends_the_precondition_and_maps_412(monkeypatch):
    """The prod backend. ifGenerationMatch=0 must ride the URL — passing it as
    httpx `params=` would replace uploadType=multipart and corrupt the upload."""
    store = db._GCSStore("gs://bucket/prefix")
    seen = {}

    class _Resp:
        def __init__(self, code): self.status_code = code
        def raise_for_status(self):
            if self.status_code >= 400: raise AssertionError("should not reach raise_for_status")

    async def fake_req(method, url, **kw):
        seen["url"] = url
        return _Resp(seen.pop("code", 200))

    monkeypatch.setattr(store, "_req", fake_req)
    _run(store.write("chat/c/000000", b"{}"))
    assert "ifGenerationMatch" not in seen["url"]

    _run(store.write("chat/c/000000", b"{}", create=True))
    assert seen["url"].endswith("?uploadType=multipart&ifGenerationMatch=0")

    seen["code"] = 412
    with pytest.raises(db.Conflict):
        _run(store.write("chat/c/000000", b"{}", create=True))


# ---- who last wrote a row: its metadata, read with the versions in one listing ----

def test_the_local_store_keeps_metadata_beside_the_body_and_clears_it(tmp_path):
    d = DB(db.workspace("tenant", tmp_path, base=f"file://{tmp_path}", slot=".apps"))
    va = _run(d.put("app/a", 1, meta={"by": "u1", "at": "2026-11-11T10:00:00+00:00"}))
    vb = _run(d.put("app/b", 2))
    assert _run(d.versions(prefix="app/", meta=True)) == {"app/a": (va, {"by": "u1", "at": "2026-11-11T10:00:00+00:00"}),
                                                          "app/b": (vb, {})}
    assert _run(d.versions(prefix="app/")) == {"app/a": va, "app/b": vb}
    assert sorted(_run(d.keys(prefix="app/"))) == ["app/a", "app/b"]   # the metadata is never a key
    _run(d.put("app/a", 3))   # a write without any clears it, as a new object has none
    assert _run(d.versions(prefix="app/", meta=True))["app/a"][1] == {}
    _run(d.put("app/a", 4, meta={"by": "u2"}))
    _run(d.delete("app/a"))
    assert not list(Path(tmp_path).rglob("*.meta"))


def test_gcs_versions_with_metadata_come_from_the_same_listing(monkeypatch):
    store = db._GCSStore("gs://bucket/prefix")
    asked = []

    async def fake_list(fields, *, prefix=None, glob=None):
        asked.append(fields)
        return [{"name": "prefix/app/a.json", "generation": "7", "metadata": {"by": "u1"}},
                {"name": "prefix/app/b.json", "generation": "8"}]

    monkeypatch.setattr(store, "_list", fake_list)
    assert _run(store.list_versions(prefix="app/", meta=True)) == {"app/a": ("7", {"by": "u1"}), "app/b": ("8", {})}
    assert _run(store.list_versions(prefix="app/")) == {"app/a": "7", "app/b": "8"}
    assert "metadata" in asked[0] and "metadata" not in asked[1]   # no metadata asked for when none is wanted


def test_the_storage_token_is_fetched_once_on_its_own_client_however_many_wait(monkeypatch):
    import asyncio, httpx
    from cycls._app import db as dbmod
    calls = []

    async def meta(self, url, headers=None):
        calls.append(self)
        await asyncio.sleep(0.01)
        return httpx.Response(200, json={"access_token": "t-1", "expires_in": 3600}, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx.AsyncClient, "get", meta)
    monkeypatch.setattr(dbmod, "_gcs_token", None)
    monkeypatch.setattr(dbmod, "_gcs_renewing", None)
    monkeypatch.setattr(dbmod, "_gcs_meta", None)

    async def many():
        return await asyncio.gather(*(dbmod._gcs_auth() for _ in range(50)))
    heads = asyncio.run(many())
    assert {h["Authorization"] for h in heads} == {"Bearer t-1"} and len(calls) == 1
    assert calls[0] is dbmod._gcs_meta and calls[0] is not dbmod._gcs_client   # never queued behind storage calls
