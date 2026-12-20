"""Multi-workspace Phase 2 — registry, ACL, team workspaces, admin lifecycle.

Spec: docs/workspaces.md. The stub app mounts the real routers with a
header-switched fake auth (`X-Test-User`) so one client can act as several
org members: a regular member, a second member, an org admin, and an
outsider from another org.
"""
import asyncio, json

from cycls._agent import state
from cycls._app.auth import User

USERS = {
    "user_1": User(id="user_1", org_id="org_1"),
    "user_2": User(id="user_2", org_id="org_1"),
    "admin_1": User(id="admin_1", org_id="org_1", org_role="admin"),
    "outsider": User(id="outsider", org_id="org_2"),
    "solo": User(id="solo"),   # no org
}


def _run(coro):
    return asyncio.run(coro)


def _orgdb(tmp_path, org="org_1"):
    return state.org_db(org, tmp_path, f"file://{tmp_path}")


def _client(tmp_path, workspaces="member"):
    from types import SimpleNamespace
    from fastapi import Depends, FastAPI, Request
    from fastapi.testclient import TestClient
    from cycls._agent.web.routers import install_routers

    def fake_auth(request: Request):
        return USERS[request.headers.get("x-test-user", "user_1")]

    stub = SimpleNamespace(prod=False, _auth_provider=None,
                           config=SimpleNamespace(workspaces=workspaces, max_upload=512))
    fapp = FastAPI()
    install_routers(stub, fapp, Depends(fake_auth), tmp_path, f"file://{tmp_path}")
    return TestClient(fapp)


def _mk_team(client, name="Research", as_user="user_1"):
    r = client.post("/workspaces", json={"name": name}, headers={"X-Test-User": as_user})
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---------------------------------------------------------------------------
# state.resolve_role — the access matrix
# ---------------------------------------------------------------------------

def test_resolve_role_personal_owner_only(tmp_path):
    orgdb = _orgdb(tmp_path)
    assert _run(state.resolve_role(USERS["user_1"], "u-user_1", orgdb)) == "owner"
    assert _run(state.resolve_role(USERS["user_2"], "u-user_1", orgdb)) is None
    # org admin gets NO content role on someone else's personal workspace
    assert _run(state.resolve_role(USERS["admin_1"], "u-user_1", orgdb)) is None


def test_resolve_role_team_membership(tmp_path):
    orgdb = _orgdb(tmp_path)
    row = _run(state.create_team_ws(orgdb, "Research", "user_1"))
    ws_id = row["id"]
    assert _run(state.resolve_role(USERS["user_1"], ws_id, orgdb)) == "owner"
    assert _run(state.resolve_role(USERS["user_2"], ws_id, orgdb)) is None
    # org admin: implicit admin on any registered team workspace
    assert _run(state.resolve_role(USERS["admin_1"], ws_id, orgdb)) == "admin"
    # unknown team: nothing, even for the admin
    assert _run(state.resolve_role(USERS["admin_1"], "t-unknown", orgdb)) is None


def test_member_of_scans_across_teams(tmp_path):
    orgdb = _orgdb(tmp_path)
    a = _run(state.create_team_ws(orgdb, "A", "user_1"))["id"]
    b = _run(state.create_team_ws(orgdb, "B", "user_2"))["id"]
    _run(orgdb.put(f"members/{b}/user_1", {"role": "editor"}))
    assert sorted(_run(state.member_of(orgdb, "user_1"))) == sorted([a, b])
    assert _run(state.member_of(orgdb, "outsider")) == []


# ---------------------------------------------------------------------------
# /workspaces — create, list, rename
# ---------------------------------------------------------------------------

def test_create_team_and_list(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    assert ws_id.startswith("t-")
    rows = client.get("/workspaces").json()
    assert rows[0] == {"id": "u-user_1", "name": "Personal", "type": "personal", "role": "owner"}
    team = next(r for r in rows if r["id"] == ws_id)
    assert team["name"] == "Research" and team["role"] == "owner"
    # user_2 is not a member — sees only their personal + the builtin General
    rows2 = client.get("/workspaces", headers={"X-Test-User": "user_2"}).json()
    assert [r["id"] for r in rows2] == ["u-user_2", "t-shared"]


def test_create_policy_admin_mode(tmp_path):
    client = _client(tmp_path, workspaces="admin")
    r = client.post("/workspaces", json={"name": "X"})
    assert r.status_code == 403
    r = client.post("/workspaces", json={"name": "X"}, headers={"X-Test-User": "admin_1"})
    assert r.status_code == 200


def test_create_requires_org(tmp_path):
    client = _client(tmp_path)
    r = client.post("/workspaces", json={"name": "X"}, headers={"X-Test-User": "solo"})
    assert r.status_code == 400


def test_create_validates_name(tmp_path):
    client = _client(tmp_path)
    assert client.post("/workspaces", json={"name": ""}).status_code == 400
    assert client.post("/workspaces", json={"name": "x" * 81}).status_code == 400


def test_workspace_names_duplicates_ok_reserved_blocked(tmp_path):
    """Names are labels, not addresses — unrelated teams may share one.
    Only the names in everyone's list are reserved: Personal and General's."""
    client = _client(tmp_path)
    ws_id = _mk_team(client, "Research")
    assert client.post("/workspaces", json={"name": "Research"}).status_code == 200   # duplicate allowed
    other = _mk_team(client, "Design")
    assert client.patch(f"/workspaces/{other}", json={"name": "research"}).status_code == 200
    assert client.patch(f"/workspaces/{ws_id}", json={"name": "Research"}).status_code == 200
    # reserved, case-insensitively
    assert client.post("/workspaces", json={"name": "Personal"}).status_code == 409
    assert client.post("/workspaces", json={"name": "personal"}).status_code == 409
    assert client.post("/workspaces", json={"name": "General"}).status_code == 409
    assert client.patch(f"/workspaces/{other}", json={"name": "general"}).status_code == 409
    # renaming General tracks the reservation: its new name becomes reserved
    admin = {"X-Test-User": "admin_1"}
    assert client.patch("/workspaces/t-shared", json={"name": "HQ"}, headers=admin).status_code == 200
    assert client.post("/workspaces", json={"name": "hq"}).status_code == 409
    assert client.post("/workspaces", json={"name": "General"}).status_code == 200   # freed


def test_workspace_icon_lifecycle(tmp_path):
    """Create with an emoji icon, see it in the list, PATCH a new one,
    clear it with icon: "" — old rows never grow an icon key."""
    client = _client(tmp_path)
    r = client.post("/workspaces", json={"name": "Launch", "icon": "🚀"})
    assert r.status_code == 200 and r.json()["icon"] == "🚀"
    ws_id = r.json()["id"]

    team = next(w for w in client.get("/workspaces").json() if w["id"] == ws_id)
    assert team["icon"] == "🚀"

    r = client.patch(f"/workspaces/{ws_id}", json={"icon": "🔬"})
    assert r.json()["icon"] == "🔬" and r.json()["name"] == "Launch"
    # rename alone leaves the icon in place
    assert client.patch(f"/workspaces/{ws_id}", json={"name": "Lab"}).json()["icon"] == "🔬"

    r = client.patch(f"/workspaces/{ws_id}", json={"icon": ""})
    assert "icon" not in r.json()
    assert "icon" not in next(w for w in client.get("/workspaces").json() if w["id"] == ws_id)

    # icon-less create stays icon-less; oversized icon is a 400
    plain = client.post("/workspaces", json={"name": "Plain"}).json()
    assert "icon" not in plain
    assert client.post("/workspaces", json={"name": "X", "icon": "x" * 65}).status_code == 400


def test_builtin_general_exclusions(tmp_path):
    """Everyone is in General by default; org admins may remove (exclude)
    anyone; re-adding clears the exclusion. Members can't remove."""
    client = _client(tmp_path)
    client.get("/workspaces")   # provisions General
    admin = {"X-Test-User": "admin_1"}
    u2 = {"X-Test-User": "user_2"}

    assert client.delete("/workspaces/t-shared/members/user_2").status_code == 403   # member can't
    assert client.delete("/workspaces/t-shared/members/user_2", headers=admin).status_code == 200

    # excluded: General gone from their list, content access 404s
    assert all(w["id"] != "t-shared" for w in client.get("/workspaces", headers=u2).json())
    assert client.get("/chats", headers={**u2, "X-Workspace": "t-shared"}).status_code == 404

    # the exclusion is visible in the member list; others keep access
    rows = client.get("/workspaces/t-shared/members", headers=admin).json()
    assert [(r["user_id"], r["role"]) for r in rows] == [("user_2", "excluded")]
    assert any(w["id"] == "t-shared" for w in client.get("/workspaces").json())

    # re-add restores the default
    assert client.put("/workspaces/t-shared/members/user_2", json={"role": "editor"}, headers=admin).status_code == 200
    assert any(w["id"] == "t-shared" for w in client.get("/workspaces", headers=u2).json())
    assert client.get("/workspaces/t-shared/members", headers=admin).json() == []

    # org admins are immune to exclusion
    client.delete("/workspaces/t-shared/members/admin_1", headers=admin)
    assert any(w["id"] == "t-shared" for w in client.get("/workspaces", headers=admin).json())


def test_builtin_roles_ignore_member_rows(tmp_path):
    """On General only the `excluded` marker matters — stray role rows must
    not change anyone's role (a row could otherwise downgrade an org admin)."""
    orgdb = _orgdb(tmp_path)
    _run(orgdb.put("workspaces/t-shared", {"id": "t-shared", "name": "General", "type": "team", "builtin": "org"}))
    _run(orgdb.put("members/t-shared/admin_1", {"role": "editor"}))   # would downgrade the admin
    _run(orgdb.put("members/t-shared/user_1", {"role": "admin"}))     # would elevate a member
    _run(orgdb.put("members/t-shared/user_2", {"role": "excluded"}))
    assert _run(state.resolve_role(USERS["admin_1"], "t-shared", orgdb)) == "admin"
    assert _run(state.resolve_role(USERS["user_1"], "t-shared", orgdb)) == "editor"
    assert _run(state.resolve_role(USERS["user_2"], "t-shared", orgdb)) is None
    assert _run(state.resolve_role(USERS["solo"], "t-shared", orgdb)) is None


def test_builtin_general_org_admin_only_edits(tmp_path):
    """General's name and icon are editable by org admins only — members 403
    (their builtin role is editor, never a manager role)."""
    client = _client(tmp_path)
    client.get("/workspaces")   # provisions General
    admin = {"X-Test-User": "admin_1"}
    r = client.patch("/workspaces/t-shared", json={"name": "HQ", "icon": "🏠"}, headers=admin)
    assert r.status_code == 200 and r.json()["name"] == "HQ" and r.json()["icon"] == "🏠"
    assert client.patch("/workspaces/t-shared", json={"name": "Ours"}).status_code == 403   # plain member
    assert client.patch("/workspaces/t-shared", json={"icon": "🚀"}).status_code == 403


def test_workspace_icon_emoji_only(tmp_path):
    """One shared icon vocabulary across clients: single emoji only —
    ZWJ sequences, flags, skin tones, keycaps pass; text and URLs 400."""
    client = _client(tmp_path)
    for i, good in enumerate(["🚀", "👨‍👩‍👧‍👦", "🇸🇦", "1️⃣", "👍🏽", "✍️", "⭐"]):
        r = client.post("/workspaces", json={"name": f"G{i}", "icon": good})
        assert r.status_code == 200, (good, r.text)
        assert r.json()["icon"] == good
    for bad in ["abc", "x", "https://x.com/a.png", "a🚀", "🚀🚀🚀🚀🚀", ":)"]:
        assert client.post("/workspaces", json={"name": "B", "icon": bad}).status_code == 400, bad


def test_rename_requires_manager(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    client.put(f"/workspaces/{ws_id}/members/user_2", json={"role": "editor"})
    r = client.patch(f"/workspaces/{ws_id}", json={"name": "New"},
                     headers={"X-Test-User": "user_2"})
    assert r.status_code == 403
    r = client.patch(f"/workspaces/{ws_id}", json={"name": "New"})
    assert r.status_code == 200 and r.json()["name"] == "New"


def test_admin_lifecycle_listing(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    # user_2 touches their personal workspace so its dir exists
    client.put("/files/hi.txt", files={"file": ("hi.txt", b"x")},
               headers={"X-Test-User": "user_2"})
    rows = client.get("/workspaces?all=1", headers={"X-Test-User": "admin_1"}).json()
    ids = {r["id"] for r in rows}
    assert {ws_id, "u-admin_1", "u-user_2"} <= ids
    # non-admins don't get the lifecycle view
    rows = client.get("/workspaces?all=1").json()
    assert "u-user_2" not in {r["id"] for r in rows}


# ---------------------------------------------------------------------------
# Team content access end-to-end (X-Workspace on chats/files)
# ---------------------------------------------------------------------------

def test_team_access_via_membership(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    h1 = {"X-Workspace": ws_id}
    h2 = {"X-Workspace": ws_id, "X-Test-User": "user_2"}

    # owner writes a file into the team workspace
    r = client.put("/files/plan.md", files={"file": ("plan.md", b"go")}, headers=h1)
    assert r.status_code == 200
    assert (tmp_path / "org_1" / "ws" / ws_id / "plan.md").read_bytes() == b"go"

    # non-member: 404 before, 200 after being added
    assert client.get("/files", headers=h2).status_code == 404
    client.put(f"/workspaces/{ws_id}/members/user_2", json={"role": "editor"})
    names = [f["name"] for f in client.get("/files", headers=h2).json()]
    assert names == ["plan.md"]

    # outsider from another org never resolves the team (their org has no row)
    r = client.get("/files", headers={"X-Workspace": ws_id, "X-Test-User": "outsider"})
    assert r.status_code == 404


def test_org_admin_gets_team_content_but_not_personal(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    admin = {"X-Test-User": "admin_1"}
    assert client.get("/files", headers={**admin, "X-Workspace": ws_id}).status_code == 200
    # lifecycle-only: someone else's personal content stays 404 for the admin
    client.put("/files/secret.txt", files={"file": ("secret.txt", b"s")})   # user_1 personal
    r = client.get("/files", headers={**admin, "X-Workspace": "u-user_1"})
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------

def test_member_management_and_owner_protection(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    client.put(f"/workspaces/{ws_id}/members/user_2", json={"role": "editor"})

    members = client.get(f"/workspaces/{ws_id}/members").json()
    assert {m["user_id"]: m["role"] for m in members} == {"user_1": "owner", "user_2": "editor"}

    # editors can't manage members
    r = client.put(f"/workspaces/{ws_id}/members/outsider", json={"role": "editor"},
                   headers={"X-Test-User": "user_2"})
    assert r.status_code == 403

    # the owner row is immutable
    assert client.put(f"/workspaces/{ws_id}/members/user_1",
                      json={"role": "editor"}).status_code == 403
    assert client.delete(f"/workspaces/{ws_id}/members/user_1").status_code == 403

    # members can leave; access drops immediately
    r = client.delete(f"/workspaces/{ws_id}/members/user_2", headers={"X-Test-User": "user_2"})
    assert r.status_code == 200
    r = client.get("/files", headers={"X-Workspace": ws_id, "X-Test-User": "user_2"})
    assert r.status_code == 404


def test_invalid_role_rejected(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    r = client.put(f"/workspaces/{ws_id}/members/user_2", json={"role": "owner"})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Delete / wipe
# ---------------------------------------------------------------------------

def test_delete_team_requires_owner(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    client.put(f"/workspaces/{ws_id}/members/user_2", json={"role": "admin"})
    # ws-level admin manages members, but delete stays with the owner (+ org admin)
    r = client.delete(f"/workspaces/{ws_id}", headers={"X-Test-User": "user_2"})
    assert r.status_code == 403

    client.put("/files/a.txt", files={"file": ("a.txt", b"a")}, headers={"X-Workspace": ws_id})
    assert client.delete(f"/workspaces/{ws_id}").status_code == 200
    assert not (tmp_path / "org_1" / "ws" / ws_id).exists()
    # registry + ACL rows are gone: the team resolves for nobody
    r = client.get("/files", headers={"X-Workspace": ws_id})
    assert r.status_code == 404
    assert _run(_orgdb(tmp_path).get(f"workspaces/{ws_id}")) is None


def test_org_admin_can_delete_team(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    r = client.delete(f"/workspaces/{ws_id}", headers={"X-Test-User": "admin_1"})
    assert r.status_code == 200


def test_personal_delete_lifecycle(tmp_path):
    client = _client(tmp_path)
    client.put("/files/mine.txt", files={"file": ("mine.txt", b"m")})   # user_1 personal
    root = tmp_path / "org_1" / "ws" / "u-user_1"
    assert root.exists()

    # another member can't delete it — 404, no existence leak
    r = client.delete("/workspaces/u-user_1", headers={"X-Test-User": "user_2"})
    assert r.status_code == 404

    # org admin can (offboarding), despite never having content access
    r = client.delete("/workspaces/u-user_1", headers={"X-Test-User": "admin_1"})
    assert r.status_code == 200
    assert not root.exists()


def test_workspaces_router_absent_in_legacy_mode(tmp_path):
    client = _client(tmp_path, workspaces=None)
    assert client.get("/workspaces").status_code == 404


# ---------------------------------------------------------------------------
# General provisioning (t-shared) + builtin org role
# ---------------------------------------------------------------------------

def _seed_legacy(tmp_path, org="org_1", user="user_1"):
    """A pre-workspaces tree: loose files + per-user chat DB at the org root."""
    from cycls._app.db import workspace
    root = tmp_path / org
    root.mkdir(parents=True, exist_ok=True)
    (root / "report.md").write_text("legacy")
    legacy_ws = workspace(f"{org}:{user}" if org != user else user,
                          tmp_path, base=f"file://{tmp_path}")
    _run(state.put_meta(legacy_ws, "c1", {"id": "c1", "title": "Old chat"}))
    _run(state.append_messages(legacy_ws, "c1", [{"role": "user", "content": "hi"}], 0))


def test_org_legacy_data_stays_until_cli_migration(tmp_path):
    """The SDK never moves data: legacy org content stays at the org root
    (invisible in workspace mode) until the operator migrates via the CLI.
    General is provisioned as an empty registry row."""
    _seed_legacy(tmp_path)
    client = _client(tmp_path)

    rows = client.get("/workspaces").json()
    shared = next(r for r in rows if r["id"] == "t-shared")
    assert shared["builtin"] == "org" and shared["role"] == "editor"
    assert (tmp_path / "org_1" / "report.md").exists()   # untouched
    h = {"X-Workspace": "t-shared"}
    assert client.get("/files", headers=h).json() == []
    assert client.get("/chats", headers=h).json() == []
    rows = client.get("/workspaces", headers={"X-Test-User": "admin_1"}).json()
    assert next(r for r in rows if r["id"] == "t-shared")["role"] == "admin"


def test_fresh_org_gets_general_once(tmp_path):
    client = _client(tmp_path)
    general = next(r for r in client.get("/workspaces").json() if r["id"] == "t-shared")
    assert general["name"] == "General" and general["role"] == "editor"
    row = _run(_orgdb(tmp_path).get("workspaces/t-shared"))
    state._provisioned.clear()   # restart: existing row is not overwritten
    client.get("/workspaces")
    assert _run(_orgdb(tmp_path).get("workspaces/t-shared")) == row


def test_deleting_general_is_permanent(tmp_path):
    client = _client(tmp_path)
    client.get("/workspaces")
    r = client.delete("/workspaces/t-shared", headers={"X-Test-User": "admin_1"})
    assert r.status_code == 200
    state._provisioned.clear()
    rows = client.get("/workspaces").json()   # tombstone blocks re-provisioning
    assert not any(w["id"] == "t-shared" for w in rows)
    assert client.get("/chats", headers={"X-Workspace": "t-shared"}).status_code == 404


def test_solo_user_gets_no_general(tmp_path):
    client = _client(tmp_path)
    client.get("/workspaces", headers={"X-Test-User": "solo"})
    assert _run(state.org_db("solo", tmp_path, f"file://{tmp_path}").get("workspaces/t-shared")) is None


def test_migration_never_moves_solo_data_into_an_org(tmp_path):
    """A bare-user tree is SOLO data. An org-context touch must leave it
    exactly where it is — it belongs to the user's personal (no-org)
    context, whatever org their token happens to carry. (Regression: a
    per-user migration leg once pulled these trees into General — personal
    chats vanished and personal files leaked to the org.)"""
    _seed_legacy(tmp_path, org="user_1", user="user_1")   # user_1's solo tree
    client = _client(tmp_path)
    client.get("/workspaces")   # user_1 arrives in ORG context (org_1 token)

    # solo tree untouched, nothing crossed into the org
    assert (tmp_path / "user_1" / "report.md").exists()
    assert not (tmp_path / "org_1" / "ws" / "t-shared" / "report.md").exists()
    assert client.get("/chats", headers={"X-Workspace": "t-shared"}).json() == []

    # the same user visiting in SOLO context gets their data, workspace-shaped
    USERS["user_1_solo"] = type(USERS["user_1"])(id="user_1")
    h = {"X-Test-User": "user_1_solo"}
    assert [f["name"] for f in client.get("/files", headers=h).json()] == ["report.md"]
    assert [c["id"] for c in client.get("/chats", headers=h).json()] == ["c1"]


def test_solo_data_readable_in_place_no_migration(tmp_path):
    """Solo personal workspace IS the account root: legacy data is readable
    immediately, nothing moves, no marker or General is provisioned."""
    _seed_legacy(tmp_path, org="solo", user="solo")
    client = _client(tmp_path)
    h = {"X-Test-User": "solo"}
    assert [f["name"] for f in client.get("/files", headers=h).json()] == ["report.md"]
    assert [c["id"] for c in client.get("/chats", headers=h).json()] == ["c1"]
    assert (tmp_path / "solo" / "report.md").exists()          # untouched
    assert not (tmp_path / "solo" / "ws").exists()             # no move
    orgdb = state.org_db("solo", tmp_path, f"file://{tmp_path}")
    assert _run(orgdb.get("workspaces/t-shared")) is None
    assert _run(orgdb.get("migrated")) is None                 # no marker either


def test_t_shared_is_per_org(tmp_path):
    """Every org's General shares the `t-shared` id, but the root derives from
    the requester's org — an outsider sees their own empty General, never
    another org's files."""
    _seed_legacy(tmp_path)
    client = _client(tmp_path)
    client.get("/workspaces")   # provision org_1's General
    h = {"X-Workspace": "t-shared", "X-Test-User": "outsider"}
    r = client.get("/files", headers=h)
    assert r.status_code == 200 and r.json() == []
    assert client.get("/files/report.md", headers=h).status_code == 404


# ---------------------------------------------------------------------------
# Shares carry the minting workspace
# ---------------------------------------------------------------------------

def test_share_url_carries_ws_and_resolves(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    h = {"X-Workspace": ws_id}
    client.put("/chats/c1", json={"title": "Team chat"}, headers=h)
    body = client.post("/share", json={"path": "chat/c1"}, headers=h).json()
    assert body["url"].endswith(f"?ws={ws_id}")

    r = client.get(f"/share/org_1:user_1/{body['token']}/data?ws={ws_id}")
    assert r.status_code == 200 and r.json()["title"] == "Team chat"
    # without the ws hint the fallbacks (personal, t-shared) don't have the row
    assert client.get(f"/share/org_1:user_1/{body['token']}/data").status_code == 404


def test_who_can_open_a_link_changes_and_the_link_stays(tmp_path):
    client = _client(tmp_path)
    client.put("/chats/c1", json={"title": "Mine"})
    made = client.post("/share", json={"path": "chat/c1", "audience": "public"}).json()
    changed = client.patch(f"/share/{made['token']}", json={"audience": "org:org_1"}).json()
    assert changed["url"] == made["url"] and changed["audience"] == "org:org_1"
    assert [(s["token"], s["audience"]) for s in client.get("/share").json()] == [(made["token"], "org:org_1")]
    assert client.patch(f"/share/{made['token']}", json={"audience": "org:someone_else"}).status_code == 400
    assert client.patch("/share/nope", json={"audience": "public"}).status_code == 404


def test_share_bare_link_falls_back_to_personal(tmp_path):
    client = _client(tmp_path)
    client.put("/chats/c1", json={"title": "Mine"})          # personal workspace
    body = client.post("/share", json={"path": "chat/c1"}).json()
    r = client.get(f"/share/org_1:user_1/{body['token']}/data")   # no ?ws=
    assert r.status_code == 200 and r.json()["title"] == "Mine"


def test_fork_team_share_lands_in_forker_personal(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    h = {"X-Workspace": ws_id}
    client.put("/chats/c1", json={"title": "Team chat"}, headers=h)
    from cycls._app.db import workspace as _workspace
    team_ws = _workspace("org_1:user_1", tmp_path, base=f"file://{tmp_path}", ws=ws_id)
    _run(state.append_messages(team_ws, "c1", [{"role": "user", "content": "hi"}], 0))
    token = client.post("/share", json={"path": "chat/c1"}, headers=h).json()["token"]

    r = client.post(f"/share/org_1:user_1/{token}/fork?ws={ws_id}",
                    headers={"X-Test-User": "user_2"})
    assert r.status_code == 200
    forked = client.get("/chats", headers={"X-Test-User": "user_2"}).json()
    assert [c["title"] for c in forked] == ["Team chat"]


def test_fork_copies_canvas_outputs(tmp_path):
    """Continue-this-conversation lands with the chat's canvas artifact in the
    forker's workspace — the fork copies the conversation's whole surface,
    not just attachments."""
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    h = {"X-Workspace": ws_id}
    client.put("/chats/c1", json={"title": "Team chat"}, headers=h)
    from cycls._app.db import workspace as _workspace
    team_ws = _workspace("org_1:user_1", tmp_path, base=f"file://{tmp_path}", ws=ws_id)
    _run(state.append_messages(team_ws, "c1", [
        {"role": "user", "content": "make a site"},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "t1", "name": "canvas", "input": {"path": "site.html"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "opened"}]},
    ], 0))
    team_ws.root.mkdir(parents=True, exist_ok=True)
    (team_ws.root / "site.html").write_text("<h1>site</h1>")
    token = client.post("/share", json={"path": "chat/c1"}, headers=h).json()["token"]

    r = client.post(f"/share/org_1:user_1/{token}/fork?ws={ws_id}",
                    headers={"X-Test-User": "user_2"})
    assert r.status_code == 200
    forker_ws = _workspace("org_1:user_2", tmp_path, base=f"file://{tmp_path}", ws="u-user_2")
    assert (forker_ws.root / "site.html").read_text() == "<h1>site</h1>"


def test_list_chats_heals_wiped_meta(tmp_path, monkeypatch):
    """gcsfuse moves drop GCS custom metadata; the sidebar listing must fall
    back to the canonical body and rewrite the meta channel."""
    from cycls._app import db as db_mod
    from cycls._app.db import workspace

    ws = workspace("u1", tmp_path, base=f"file://{tmp_path}")
    _run(state.put_meta(ws, "c1", {"id": "c1", "title": "هلا", "updatedAt": "2026-07-06"}))

    async def wiped_scan(self, *, prefix=None, glob=None):
        yield "chat/c1/index", {}
    monkeypatch.setattr(db_mod.DB, "scan", wiped_scan)

    async def collect():
        return [(cid, meta) async for cid, meta in state.list_chats(ws)]
    rows = _run(collect())
    assert rows == [("c1", {"id": "c1", "title": "هلا", "updatedAt": "2026-07-06"})]


def test_org_with_stale_migration_marker_still_gets_general(tmp_path):
    """Marker rows from the retired in-SDK migration are inert — provisioning
    keys off the registry row alone."""
    _run(_orgdb(tmp_path).put("migrated", {"at": "2026-07-06", "moved": "False"}))
    client = _client(tmp_path)
    rows = client.get("/workspaces").json()
    assert any(w["id"] == "t-shared" and w["name"] == "General" for w in rows)


# ---------------------------------------------------------------------------
# Trash — deletes are moves; admins delete forever
# ---------------------------------------------------------------------------

def test_file_delete_goes_to_trash_and_restores(tmp_path):
    client = _client(tmp_path)
    from cycls._app.db import workspace as _workspace
    root = _workspace("org_1:user_1", tmp_path, base=f"file://{tmp_path}", ws="u-user_1").root
    root.mkdir(parents=True, exist_ok=True)
    (root / "report.md").write_text("hello")

    r = client.delete("/files/report.md")
    assert r.status_code == 200 and r.json()["kind"] == "file"
    tid = r.json()["trash_id"]
    assert not (root / "report.md").exists()
    rows = client.get("/trash").json()
    assert [(x["path"], x["by"], x["kind"]) for x in rows] == [("report.md", "user", "file")]

    assert client.post(f"/trash/{tid}/restore").json()["path"] == "report.md"
    assert (root / "report.md").read_text() == "hello"
    assert client.get("/trash").json() == []


def test_a_files_check_says_where_a_deleted_file_can_come_back_from(tmp_path):
    """A chat's link asks before the canvas opens it: there, or the trash entry it can be restored from (its own, or
    its folder's), or gone for good."""
    client = _client(tmp_path)
    from cycls._app.db import workspace as _workspace
    root = _workspace("org_1:user_1", tmp_path, base=f"file://{tmp_path}", ws="u-user_1").root
    (root / "q3").mkdir(parents=True, exist_ok=True)
    (root / "report.md").write_text("hello")
    (root / "q3" / "sales.md").write_text("numbers")

    assert client.get("/files-check/report.md").json() == {"exists": True}
    tid = client.delete("/files/report.md").json()["trash_id"]
    gone = client.get("/files-check/report.md").json()
    assert gone["exists"] is False and gone["trash"]["id"] == tid and gone["trash"]["kind"] == "file"

    folder = client.delete("/files/q3").json()["trash_id"]
    assert client.get("/files-check/q3/sales.md").json()["trash"]["id"] == folder   # deleted with its folder
    assert client.post(f"/trash/{folder}/restore").json()["path"] == "q3"
    assert client.get("/files-check/q3/sales.md").json() == {"exists": True}

    assert client.get("/files-check/never.md").json() == {"exists": False, "trash": None}


def test_an_app_row_the_agent_deletes_waits_in_the_trash(tmp_path):
    """So that delete asks no one: the row comes back from the trash, but never over something saved since."""
    from cycls._agent.tools import _exec_database, risk
    from cycls._app.db import workspace as _workspace
    client = _client(tmp_path)
    ws = _workspace("org_1:user_1", tmp_path, base=f"file://{tmp_path}", ws="u-user_1")
    delete = lambda: [asyncio.run(_exec_database({"command": c, "key": "apps/tasks/t1"}, ws)) for c in ("get", "delete")][1]
    client.put("/apps/tasks/data/t1", json={"title": "Call the supplier"})
    assert delete()["_model"].endswith("it is in the trash for 30 days")
    (row,) = client.get("/trash").json()
    assert (row["kind"], row["path"], row["by"]) == ("row", "apps/tasks/t1", "agent")
    assert client.post(f"/trash/{row['id']}/restore").json()["path"] == "apps/tasks/t1"
    assert client.get("/apps/tasks/data/t1").json()["value"] == {"title": "Call the supplier"} and client.get("/trash").json() == []
    delete()
    client.put("/apps/tasks/data/t1", json={"title": "A new one"})
    (row,) = client.get("/trash").json()
    assert client.post(f"/trash/{row['id']}/restore").status_code == 409
    assert [risk("database", {"command": "delete", "key": k}) for k in ("apps/tasks/t1", "apps/tasks/", "notes")] == \
        ["write", "destructive", "destructive"]


def test_a_group_of_app_rows_the_agent_deletes_waits_in_the_trash_as_one_entry(tmp_path):
    """A group (apps/<slug>/<group>/) went for good: its rows now wait in the trash together and come back together,
    each never over something saved since."""
    from cycls._agent.tools import _exec_database
    from cycls._app.db import workspace as _workspace
    client = _client(tmp_path)
    ws = _workspace("org_1:user_1", tmp_path, base=f"file://{tmp_path}", ws="u-user_1")
    delete = lambda key: asyncio.run(_exec_database({"command": "delete", "key": key}, ws))
    for k, title in (("open/a", "Call"), ("open/b", "Email"), ("done/c", "Ship")):
        client.put(f"/apps/tasks/data/{k}", json={"title": title})
    assert delete("apps/tasks/open/")["_model"] == "Deleted 'apps/tasks/open/' (2 rows); they are in the trash for 30 days"
    assert client.get("/apps/tasks/data/open/a").status_code == 404
    assert client.get("/apps/tasks/data/done/c").json()["value"] == {"title": "Ship"}   # another group stays
    (row,) = client.get("/trash").json()
    assert (row["kind"], row["path"], row["by"]) == ("row", "apps/tasks/open/", "agent")
    client.put("/apps/tasks/data/open/b", json={"title": "A new one"})
    assert client.post(f"/trash/{row['id']}/restore").json()["path"] == "apps/tasks/open/"
    assert client.get("/apps/tasks/data/open/a").json()["value"] == {"title": "Call"}
    assert client.get("/apps/tasks/data/open/b").json()["value"] == {"title": "A new one"}   # saved since: kept
    assert client.get("/trash").json() == []
    assert delete("apps/tasks/none/") == "No keys with prefix 'apps/tasks/none/'" and client.get("/trash").json() == []


def test_app_delete_and_purge_are_admin_only(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    _run(_orgdb(tmp_path).put(f"members/{ws_id}/user_2", {"role": "editor"}))
    from cycls._app.db import workspace as _workspace
    root = _workspace("org_1:user_1", tmp_path, base=f"file://{tmp_path}", ws=ws_id).root
    (root / "apps" / "demo").mkdir(parents=True)
    (root / "apps" / "demo" / "index.html").write_text("<h1>")
    (root / "notes.md").write_text("n")
    h = {"X-Workspace": ws_id}

    # editor: ordinary files yes, apps no
    assert client.delete("/files/notes.md", headers={**h, "X-Test-User": "user_2"}).status_code == 200
    assert client.delete("/files/apps/demo", headers={**h, "X-Test-User": "user_2"}).status_code == 403
    # owner: yes, and it lands as an app
    r = client.delete("/files/apps/demo", headers=h)
    assert r.status_code == 200 and r.json()["kind"] == "app"
    tid = r.json()["trash_id"]
    # delete-forever is admin-only too; restore is for anyone who can edit
    assert client.delete(f"/trash/{tid}", headers={**h, "X-Test-User": "user_2"}).status_code == 403
    assert client.delete("/trash", headers={**h, "X-Test-User": "user_2"}).status_code == 403
    assert client.delete(f"/trash/{tid}", headers=h).status_code == 200
    assert [x["path"] for x in client.get("/trash", headers=h).json()] == ["notes.md"]
    assert client.delete("/trash", headers=h).status_code == 200
    assert client.get("/trash", headers=h).json() == []


def test_emptying_the_trash_spares_the_rows_of_an_app_made_again_at_that_name(tmp_path):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    from cycls._app.db import workspace as _workspace
    app = _workspace("org_1:user_1", tmp_path, base=f"file://{tmp_path}", ws=ws_id).root / "apps" / "crm"
    h = {"X-Workspace": ws_id}
    app.mkdir(parents=True)
    (app / "index.html").write_text("<h1>old")
    assert client.delete("/files/apps/crm", headers=h).status_code == 200
    app.mkdir(parents=True)
    (app / "index.html").write_text("<h1>new")
    client.put("/apps/crm/data/deal", json={"v": 2}, headers=h)
    assert client.delete("/trash", headers=h).status_code == 200
    assert client.get("/apps/crm/data/deal", headers=h).json()["value"] == {"v": 2}


def test_chat_delete_is_a_tombstone(tmp_path):
    client = _client(tmp_path)
    client.put("/chats/c1", json={"title": "Keep me"})
    r = client.delete("/chats/c1")
    assert r.status_code == 200 and r.json()["trash_id"] == "chat:c1"
    assert client.get("/chats").json() == []
    rows = client.get("/trash").json()
    assert [(x["id"], x["kind"], x["path"]) for x in rows] == [("chat:c1", "chat", "Keep me")]
    assert client.post("/trash/chat:c1/restore").status_code == 200
    assert [c["id"] for c in client.get("/chats").json()] == ["c1"]
    # purge for good
    client.delete("/chats/c1")
    assert client.delete("/trash/chat:c1").status_code == 200
    assert client.get("/trash").json() == [] and client.get("/chats").json() == []


# ---------------------------------------------------------------------------
# App data — the three audiences (docs/notes/apps.md)
# ---------------------------------------------------------------------------

def test_shared_shelf_is_one_copy_for_the_whole_workspace(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    client.put("/workspaces/%s/members/user_2" % ws, json={"role": "editor"})
    h1, h2 = {"X-Workspace": ws}, {"X-Workspace": ws, "X-Test-User": "user_2"}
    assert client.put("/apps/standup/data/entries/1", json="shipped it", headers=h1).status_code == 200
    assert client.get("/apps/standup/data/entries/1", headers=h2).json()["value"] == "shipped it"


def test_a_member_cannot_reach_another_members_shelf(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    client.put("/workspaces/%s/members/user_2" % ws, json={"role": "editor"})
    h1, h2 = {"X-Workspace": ws}, {"X-Workspace": ws, "X-Test-User": "user_2"}
    client.put("/apps/expenses/data/sep?who=me", json={"total": 40}, headers=h1)
    # user_2's own shelf is empty, and there is no parameter that reaches user_1's
    assert client.get("/apps/expenses/data/sep?who=me", headers=h2).status_code == 404
    assert client.get("/apps/expenses/data/sep?who=user_1", headers=h2).status_code == 403
    assert client.get("/apps/expenses/data?who=all", headers=h2).status_code == 403


def test_an_admin_sees_every_members_shelf(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    client.put("/workspaces/%s/members/user_2" % ws, json={"role": "editor"})
    for u in ("user_1", "user_2"):
        client.put("/apps/expenses/data/sep?who=me", json={"by": u},
                   headers={"X-Workspace": ws, "X-Test-User": u})
    admin = {"X-Workspace": ws, "X-Test-User": "admin_1"}
    rows = client.get("/apps/expenses/data?who=all", headers=admin).json()["rows"]
    assert sorted((r["user"], r["key"]) for r in rows) == [("user_1", "sep"), ("user_2", "sep")]
    # and may write into one
    assert client.put("/apps/expenses/data/sep?who=user_2", json={"approved": True},
                      headers=admin).status_code == 200
    assert client.get("/apps/expenses/data/sep?who=me",
                      headers={"X-Workspace": ws, "X-Test-User": "user_2"}
                      ).json()["value"] == {"approved": True}


def test_private_rows_stay_out_of_the_shared_listing(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.put("/apps/standup/data/entries/1", json="shared", headers=h)
    client.put("/apps/standup/data/draft?who=me", json="private", headers=h)
    assert client.get("/apps/standup/data", headers=h).json()["rows"] == [{"key": "entries/1", "value": "shared"}]


def test_u_and_traversal_are_rejected_on_the_shared_shelf(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    assert client.put("/apps/standup/data/u/user_2/draft", json="x", headers=h).status_code == 400
    assert client.put("/apps/standup/data/../../escape", json="x", headers=h).status_code in (400, 404)


def test_write_admin_apps_are_read_only_for_members(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    client.put("/workspaces/%s/members/user_2" % ws, json={"role": "editor"})
    h2 = {"X-Workspace": ws, "X-Test-User": "user_2"}
    client.post("/files/apps/holidays", headers={"X-Workspace": ws})
    client.put("/files/apps/holidays/app.json", content=json.dumps({"write": "admin"}),
               headers={"X-Workspace": ws})
    assert client.put("/apps/holidays/data/eid", json="10 Apr", headers=h2).status_code == 403
    admin = {"X-Workspace": ws, "X-Test-User": "admin_1"}
    assert client.put("/apps/holidays/data/eid", json="10 Apr", headers=admin).status_code == 200
    assert client.get("/apps/holidays/data/eid", headers=h2).json()["value"] == "10 Apr"


def test_renaming_an_app_renames_its_shelf(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.post("/files/apps/standup", headers=h)
    client.put("/apps/standup/data/entries/1", json="shipped", headers=h)
    client.put("/apps/standup/data/draft?who=me", json="half a sen", headers=h)
    assert client.patch("/files/apps/standup", json={"to": "apps/daily"}, headers=h).status_code == 200
    assert client.get("/apps/daily/data/entries/1", headers=h).json()["value"] == "shipped"
    assert client.get("/apps/daily/data/draft?who=me", headers=h).json()["value"] == "half a sen"
    assert client.get("/apps/standup/data", headers=h).json()["rows"] == []


def test_a_rename_does_not_inherit_a_dead_apps_rows(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.post("/files/apps/standup", headers=h)
    client.put("/apps/standup/data/keep", json="new", headers=h)
    client.put("/apps/daily/data/stale", json="from an app that is gone", headers=h)
    client.patch("/files/apps/standup", json={"to": "apps/daily"}, headers=h)
    assert client.get("/apps/daily/data", headers=h).json()["rows"] == [{"key": "keep", "value": "new"}]


def test_moving_an_app_out_of_apps_leaves_its_rows_alone(tmp_path):
    """Not a rename — the folder stops being an app, so the rows stay put rather
    than being deleted without a trash row to restore from."""
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.post("/files/apps/standup", headers=h)
    client.put("/apps/standup/data/keep", json="v", headers=h)
    client.patch("/files/apps/standup", json={"to": "archive/standup"}, headers=h)
    assert client.get("/apps/standup/data/keep", headers=h).json()["value"] == "v"


def test_a_list_is_capped(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    for i in range(5):
        client.put(f"/apps/big/data/k{i}", json=i, headers=h)
    assert len(client.get("/apps/big/data?limit=2", headers=h).json()["rows"]) == 2
    assert len(client.get("/apps/big/data", headers=h).json()["rows"]) == 5


def test_a_list_says_when_it_did_not_fit(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    for i in range(5):
        client.put(f"/apps/big/data/k{i}", json=i, headers=h)
    assert client.get("/apps/big/data?limit=2", headers=h).json()["truncated"] is True
    assert client.get("/apps/big/data", headers=h).json()["truncated"] is False


# Compare-and-swap: the write lands only if nothing moved under it. Without this
# a read-modify-write by two people silently keeps one and drops the other.
def test_a_stale_write_is_refused_and_the_value_survives(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.put("/apps/board/data/items", json=[1], headers=h)
    stale = client.get("/apps/board/data/items", headers=h).json()["version"]
    client.put("/apps/board/data/items", json=[1, 2], headers=h)          # someone else
    r = client.put(f"/apps/board/data/items?version={stale}", json=[1, 9], headers=h)
    assert r.status_code == 412
    assert client.get("/apps/board/data/items", headers=h).json()["value"] == [1, 2]


def test_a_fresh_version_lands(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.put("/apps/board/data/items", json=[1], headers=h)
    v = client.get("/apps/board/data/items", headers=h).json()["version"]
    assert client.put(f"/apps/board/data/items?version={v}", json=[1, 9], headers=h).status_code == 200
    assert client.get("/apps/board/data/items", headers=h).json()["value"] == [1, 9]


def test_an_empty_version_means_it_must_be_new(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    assert client.put("/apps/board/data/fresh?version=", json=1, headers=h).status_code == 200
    assert client.put("/apps/board/data/fresh?version=", json=2, headers=h).status_code == 412


def test_no_version_is_still_last_write_wins(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.put("/apps/board/data/x", json=1, headers=h)
    assert client.put("/apps/board/data/x", json=2, headers=h).status_code == 200


# A personal workspace is ws/u-<user>, and apps do run in one.

def test_app_data_works_in_a_personal_workspace(tmp_path):
    client = _client(tmp_path)
    h = {"X-Workspace": "u-user_1"}
    client.put("/apps/legal/data/registry", json={"n": 1}, headers=h)
    client.put("/apps/legal/data/filter?who=me", json="open", headers=h)
    assert client.get("/apps/legal/data/registry", headers=h).json()["value"] == {"n": 1}
    assert client.get("/apps/legal/data/filter?who=me", headers=h).json()["value"] == "open"
    # the owner of a personal workspace is its admin, so the whole-shelf view is theirs
    assert client.get("/apps/legal/data?who=all", headers=h).json()["rows"] == [
        {"user": "user_1", "key": "filter", "value": "open"}]


def test_nobody_else_reaches_a_personal_workspaces_app(tmp_path):
    client = _client(tmp_path)
    client.put("/apps/legal/data/registry", json={"n": 1}, headers={"X-Workspace": "u-user_1"})
    other = {"X-Workspace": "u-user_1", "X-Test-User": "user_2"}
    assert client.get("/apps/legal/data/registry", headers=other).status_code == 404
    admin = {"X-Workspace": "u-user_1", "X-Test-User": "admin_1"}
    assert client.get("/apps/legal/data/registry", headers=admin).status_code == 404


def test_app_data_works_for_a_solo_account_with_no_org(tmp_path):
    """No org segment at all: workspace() folds u-<id> back to the account root."""
    client = _client(tmp_path)
    h = {"X-Workspace": "u-solo", "X-Test-User": "solo"}
    client.put("/apps/notes/data/today", json="hi", headers=h)
    client.put("/apps/notes/data/draft?who=me", json="wip", headers=h)
    assert client.get("/apps/notes/data/today", headers=h).json()["value"] == "hi"
    assert client.get("/apps/notes/data/draft?who=me", headers=h).json()["value"] == "wip"
    assert client.get("/apps/notes/data", headers=h).json()["rows"] == [{"key": "today", "value": "hi"}]


# Identity, not workspace. Two kinds of account reach an agent: a personal one
# (`sub` is the user) and an org one (`sub` is `org:user`). Workspaces are off by
# default, and then there is no ACL to name an admin — which is fine for deleting
# an app and wrong for reading a colleague's private rows.

def test_a_personal_account_with_workspaces_off_is_alone_and_sees_everything(tmp_path):
    client = _client(tmp_path, workspaces=None)
    h = {"X-Test-User": "solo"}
    client.put("/apps/notes/data/pinned", json="a", headers=h)
    client.put("/apps/notes/data/draft?who=me", json="wip", headers=h)
    assert client.get("/apps/notes/data/draft?who=me", headers=h).json()["value"] == "wip"
    assert client.get("/apps/notes/data?who=all", headers=h).json()["rows"] == [
        {"user": "solo", "key": "draft", "value": "wip"}]


def test_an_org_with_workspaces_off_has_no_admin_to_be(tmp_path):
    """The legacy layout shares one root, so files are open to every member — but
    chats and the agent KV stay per-user there, and so must cycls.me."""
    client = _client(tmp_path, workspaces=None)
    client.put("/apps/hr/data/salary?who=me", json={"amount": 99}, headers={"X-Test-User": "user_1"})
    other = {"X-Test-User": "user_2"}
    assert client.get("/apps/hr/data?who=all", headers=other).status_code == 403
    assert client.get("/apps/hr/data/salary?who=user_1", headers=other).status_code == 403
    # an org admin is no different: the role exists only once workspaces are on
    assert client.get("/apps/hr/data?who=all", headers={"X-Test-User": "admin_1"}).status_code == 403
    # and each member still has their own shelf
    assert client.get("/apps/hr/data/salary?who=me", headers=other).status_code == 404
    assert client.get("/apps/hr/data/salary?who=me",
                      headers={"X-Test-User": "user_1"}).json()["value"] == {"amount": 99}


def test_the_shared_shelf_is_still_shared_with_workspaces_off(tmp_path):
    client = _client(tmp_path, workspaces=None)
    client.put("/apps/hr/data/policy", json="v1", headers={"X-Test-User": "user_1"})
    assert client.get("/apps/hr/data/policy",
                      headers={"X-Test-User": "user_2"}).json()["value"] == "v1"


# ---------------------------------------------------------------------------
# Working in one design together — who gets a pass to its live room
# ---------------------------------------------------------------------------

def _live_env(monkeypatch):
    """A relay set up — and woken without the network: → the list of times it was rung."""
    monkeypatch.setenv("DESIGN_LIVE_URL", "https://live.example.test")
    monkeypatch.setenv("DESIGN_LIVE_SECRET", "s3cret")
    rung = []

    async def wake():
        rung.append(1)
    monkeypatch.setattr("cycls._agent.design.live.wake", wake, raising=False)
    return rung


def _pass_of(ticket, secret="s3cret"):
    """What a pass says, once its signature is checked the way the relay checks it."""
    import base64, hashlib, hmac
    body, _, mac = ticket.rpartition(".")
    assert hmac.compare_digest(mac, hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest())
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def test_members_of_a_team_workspace_meet_in_one_room_for_a_design(tmp_path, monkeypatch):
    import time
    _live_env(monkeypatch)
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    client.put(f"/workspaces/{ws_id}/members/user_2", json={"role": "editor"})
    h1, h2 = {"X-Workspace": ws_id}, {"X-Workspace": ws_id, "X-Test-User": "user_2"}
    assert client.put("/files/designs/launch.fig", content=b"FIG", headers=h1).status_code == 200
    assert client.put("/files/designs/other.fig", content=b"OTHER", headers=h1).status_code == 200

    one = client.get("/design/live", params={"path": "designs/launch.fig"}, headers=h1).json()["live"]
    two = client.get("/design/live", params={"path": "designs/launch.fig"}, headers=h2).json()["live"]
    assert one["room"] == two["room"] and len(one["room"]) >= 32          # the same room, by a name nobody can guess
    assert "launch" not in one["room"] and ws_id not in one["room"]
    assert one["url"] == two["url"] == "wss://live.example.test"
    assert one["epoch"] == two["epoch"] == client.get("/files/designs/launch.fig", headers=h1).headers["x-version"]
    # each pass is that person's, for that room, for a short while
    p1, p2 = _pass_of(one["ticket"]), _pass_of(two["ticket"])
    assert (p1["user"], p2["user"]) == ("user_1", "user_2")
    assert p1["room"] == p2["room"] == one["room"]
    assert time.time() < p1["exp"] <= time.time() + 3600
    # another design is another room
    other = client.get("/design/live", params={"path": "designs/other.fig"}, headers=h1).json()["live"]
    assert other["room"] != one["room"]


def test_the_relay_is_woken_before_a_room_is_handed_out(tmp_path, monkeypatch):
    # The relay sleeps when nobody is in any room, and an editor gives it only a few
    # seconds to answer before it opens the design alone — so Cycls rings first, and
    # the first person of the morning still meets the second.
    rung = _live_env(monkeypatch)
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    h = {"X-Workspace": ws_id}
    assert client.put("/files/designs/launch.fig", content=b"FIG", headers=h).status_code == 200
    assert client.put("/files/designs/mine.fig", content=b"MINE").status_code == 200
    assert client.get("/design/live", params={"path": "designs/launch.fig"}, headers=h).json()["live"]
    assert rung == [1]
    assert client.get("/design/live", params={"path": "designs/mine.fig"}).json() == {"live": None}
    assert rung == [1]                                        # a design that opens alone rings nobody


def test_no_pass_for_someone_the_workspace_does_not_let_in(tmp_path, monkeypatch):
    _live_env(monkeypatch)
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    client.put("/files/designs/launch.fig", content=b"FIG", headers={"X-Workspace": ws_id})
    for who in ("user_2", "outsider"):      # same org but not a member; another org
        r = client.get("/design/live", params={"path": "designs/launch.fig"},
                       headers={"X-Workspace": ws_id, "X-Test-User": who})
        assert r.status_code == 404, who


def test_a_design_of_ones_own_or_one_with_no_relay_is_opened_alone(tmp_path, monkeypatch):
    client = _client(tmp_path)
    ws_id = _mk_team(client)
    client.put("/files/designs/launch.fig", content=b"FIG", headers={"X-Workspace": ws_id})
    client.put("/files/designs/mine.fig", content=b"FIG")
    # no relay set up: nobody is offered a room
    assert client.get("/design/live", params={"path": "designs/launch.fig"},
                      headers={"X-Workspace": ws_id}).json() == {"live": None}
    _live_env(monkeypatch)
    # a personal workspace has one person in it
    assert client.get("/design/live", params={"path": "designs/mine.fig"}).json() == {"live": None}
    # and a room is for a design that is there
    assert client.get("/design/live", params={"path": "designs/nope.fig"},
                      headers={"X-Workspace": ws_id}).status_code == 404
    assert client.get("/design/live", params={"path": "../../etc/passwd"},
                      headers={"X-Workspace": ws_id}).status_code in (400, 403, 404)


def test_the_same_design_name_in_two_workspaces_is_two_rooms(tmp_path, monkeypatch):
    _live_env(monkeypatch)
    client = _client(tmp_path)
    a, b = _mk_team(client, "Research"), _mk_team(client, "Marketing")
    rooms = []
    for ws_id in (a, b):
        client.put("/files/designs/launch.fig", content=b"FIG", headers={"X-Workspace": ws_id})
        rooms.append(client.get("/design/live", params={"path": "designs/launch.fig"},
                                headers={"X-Workspace": ws_id}).json()["live"]["room"])
    assert rooms[0] != rooms[1]


# ---------------------------------------------------------------------------
# Keeping an open app in step — the versions an app's change check compares
# ---------------------------------------------------------------------------

def test_a_write_answers_with_the_version_a_read_sees(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    put = client.put("/apps/standup/data/entries/1", json="shipped", headers=h).json()
    assert put["ok"] is True and put["version"]
    assert client.get("/apps/standup/data/entries/1", headers=h).json()["version"] == put["version"]


def test_versions_list_the_shared_keys_and_the_data_files_and_nothing_private(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    v = client.put("/apps/standup/data/entries/1", json="shared", headers=h).json()["version"]
    client.put("/apps/standup/data/draft?who=me", json="private", headers=h)
    client.post("/files/apps/standup/data", headers=h)
    assert client.put("/files/apps/standup/data/rows.json", content=b"[1]", headers=h).status_code == 200
    client.put("/files/apps/standup/app.json", content=b"{}", headers=h)   # not data: not listed
    got = client.get("/apps/standup/versions", headers=h).json()
    assert got["keys"] == {"entries/1": v}
    assert list(got["files"]) == ["data/rows.json"]
    assert got["truncated"] is False


def test_versions_move_when_the_data_does(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.put("/apps/standup/data/a", json=1, headers=h)
    client.put("/files/apps/standup/data/rows.json", content=b"[1]", headers=h)
    before = client.get("/apps/standup/versions", headers=h).json()
    client.put("/apps/standup/data/a", json=2, headers=h)
    client.put("/files/apps/standup/data/rows.json", content=b"[1, 2]", headers=h)
    client.delete("/apps/standup/data/a", headers=h)
    client.put("/apps/standup/data/b", json=3, headers=h)
    after = client.get("/apps/standup/versions", headers=h).json()
    assert list(after["keys"]) == ["b"]
    assert after["files"]["data/rows.json"] != before["files"]["data/rows.json"]


def test_versions_of_an_app_with_nothing_yet_are_empty_not_an_error(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    got = client.get("/apps/fresh/versions", headers={"X-Workspace": ws})
    assert got.status_code == 200 and got.json() == {"keys": {}, "who": {}, "files": {}, "truncated": False}


def test_versions_refuse_a_bad_slug(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    assert client.get("/apps/%2E%2E/versions", headers={"X-Workspace": ws}).status_code == 400


def test_versions_say_who_last_wrote_each_shared_key_and_the_value_stays_as_written(tmp_path):
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.put("/apps/standup/data/a", json=1, headers=h)
    client.put("/apps/standup/data/b", json=2, headers={**h, "X-Test-User": "admin_1"})
    client.put("/apps/standup/data/tab?who=me", json="x", headers=h)
    who = client.get("/apps/standup/versions", headers=h).json()["who"]
    assert set(who) == {"a", "b"} and (who["a"]["by"], who["b"]["by"]) == ("user_1", "admin_1") and who["a"]["at"]
    assert client.get("/apps/standup/data/a", headers=h).json()["value"] == 1


def test_a_teams_shared_app_data_reaches_the_audit_log_and_a_persons_own_rows_do_not(tmp_path):
    from cycls._agent import activity
    activity._app_seen.clear()
    client = _client(tmp_path)
    ws = _mk_team(client)
    h = {"X-Workspace": ws}
    client.put("/apps/standup/data/tab?who=me", json="x", headers=h)
    for i in range(3):
        client.put("/apps/standup/data/a", json=i, headers=h)
    client.delete("/apps/standup/data/a", headers=h)
    events = client.get("/audit", headers={**h, "X-Test-User": "admin_1"}).json()["events"]
    rows = [e for e in events if e["action"] == "app_data"]
    assert len(rows) == 1 and rows[0]["target"] == "apps/standup" and rows[0]["by"]["id"] == "user_1"


# ---------------------------------------------------------------------------
# Search across the workspaces
# ---------------------------------------------------------------------------

def _chat(tmp_path, user, ws_id, chat_id, title):
    from cycls._app.db import workspace
    ws = workspace(USERS[user], tmp_path, base=f"file://{tmp_path}", ws=ws_id)
    meta = {"id": chat_id, "title": title, "updatedAt": "2026-11-23T10:00:00"}
    _run(state.put_meta(state.chats_of(ws, chat_id), chat_id, meta))


def test_search_reaches_every_workspace_you_may_enter_and_no_other(tmp_path):
    """One search across Personal, your teams and General, each hit naming its workspace, the one you're in first.
    A teammate's own chats and files, a team you're not in, General once you're excluded and another org never
    show."""
    client = _client(tmp_path)
    client.get("/workspaces")   # provisions General
    research = _mk_team(client, "Research")
    secret = _mk_team(client, "Secret", as_user="user_2")   # user_1 is not in it

    def put(path, who="user_1", ws=None):
        h = {"X-Test-User": who, **({"X-Workspace": ws} if ws else {})}
        assert client.put(f"/files/{path}", files={"file": (path, b"x")}, headers=h).status_code == 200
    put("budget-mine.xlsx"); put("budget-plan.md", ws=research); put("budget-general.md", ws="t-shared")
    put("budget-theirs.xlsx", who="user_2"); put("budget-secret.md", who="user_2", ws=secret)
    app = tmp_path / "org_1" / "ws" / research / "apps" / "budget-tool"
    app.mkdir(parents=True)
    (app / "index.html").write_text("<p>app</p>")
    (app / "app.json").write_text(json.dumps({"name": "Budget Tool"}))
    _chat(tmp_path, "user_1", "u-user_1", "c1", "Budget review")
    _chat(tmp_path, "user_1", research, "team-1", "Budget launch")
    _chat(tmp_path, "user_2", research, "c3", "Budget notes of user 2")   # a teammate's own chat in the team
    _chat(tmp_path, "user_2", "u-user_2", "c2", "Budget of user 2")
    _chat(tmp_path, "user_2", secret, "team-2", "Budget secret")

    got = client.get("/search?q=budget", headers={"X-Workspace": research}).json()
    assert {w["id"] for w in got["workspaces"]} == {"u-user_1", research, "t-shared"}
    assert {(f["name"], f["ws"]) for f in got["files"]} == {
        ("budget-mine.xlsx", "u-user_1"), ("budget-plan.md", research), ("budget-general.md", "t-shared")}
    assert got["files"][0]["ws"] == research   # the workspace you're in, first
    assert {(c["title"], c["ws"]) for c in got["chats"]} == {("Budget review", "u-user_1"), ("Budget launch", research)}
    assert [(a["name"], a["ws"]) for a in got["apps"]] == [("Budget Tool", research)]

    # one workspace picked: its hits alone, the list of workspaces still whole; one you may not enter finds nothing
    got = client.get(f"/search?q=budget&ws={research}").json()
    assert len(got["workspaces"]) == 3
    assert {h["ws"] for k in ("chats", "files", "apps") for h in got[k]} == {research}
    got = client.get(f"/search?q=budget&ws={secret}").json()
    assert got["files"] == [] and got["chats"] == [] and got["apps"] == []

    # excluded from General: it leaves the search as it leaves the list
    client.delete("/workspaces/t-shared/members/user_1", headers={"X-Test-User": "admin_1"})
    got = client.get("/search?q=budget").json()
    assert "t-shared" not in {w["id"] for w in got["workspaces"]} | {f["ws"] for f in got["files"]}

    # another org's member finds nothing of this one
    got = client.get("/search?q=budget", headers={"X-Test-User": "outsider"}).json()
    assert got["files"] == [] and got["chats"] == [] and got["apps"] == []
    assert not {w["id"] for w in got["workspaces"]} & {"u-user_1", research, secret}
