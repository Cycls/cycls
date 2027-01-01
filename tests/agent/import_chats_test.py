"""Chats from a Claude or ChatGPT export: uploaded, read and saved with no model, in the person's own list under their old
names and dates, opened and gone on with like any other, never twice, never over what was said here since."""
import asyncio, json, re, zipfile
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from cycls._agent import import_chats, state
from cycls._agent.import_chats.export_reader import files as reader_files
from cycls._agent.import_chats.export_reader import run as reader
from cycls._agent.web.routers import install_routers
from cycls._app.db import DB, workspace
from tests.agent import made_exports as ex
from tests.agent.team_chats_test import OMAR, SARA, _team

ME = "11111111-aaaa-4aaa-8aaa-000000000001"


class App:
    """The app's routes, and what an import left in the workspace."""
    def __init__(self, tmp_path, ws=None, on=True, max_upload=512):
        config = SimpleNamespace(workspaces="member", max_upload=max_upload, import_chats=on)
        app, self.headers = FastAPI(), {"X-Workspace": ws} if ws else {}
        def auth(request: Request):
            return OMAR if request.headers.get("x-test-user") == "omar" else SARA
        install_routers(SimpleNamespace(prod=False, _auth_provider=None, config=config), app, Depends(auth), tmp_path, f"file://{tmp_path}")
        self.http = TestClient(app, headers=self.headers)
        self.ws = workspace(SARA, tmp_path, base=f"file://{tmp_path}", ws=ws or f"u-{SARA.id}")

    def send(self, name, files):
        data = files if isinstance(files, bytes) else ex.zipped(files) if name.endswith(".zip") else json.dumps(files).encode()
        r = self.http.put(f"/import-chats/{name}", content=data)
        assert r.status_code == 200, r.text

    def bring(self, *exports, **body):
        """The last line of the import: its result, or the problem."""
        for i, e in enumerate(exports): self.send(f"export-{i}.zip", e)
        lines = [json.loads(x) for x in self.http.post("/import-chats", json=body).text.splitlines()]
        steps = [x for x in lines[:-1] if "done" in x]
        assert [x["done"] for x in steps] == sorted(x["done"] for x in steps)
        return lines[-1].get("result") or lines[-1]["problem"]

    def chats(self):
        return self.http.get("/chats").json()

    def named(self, title):
        return next(c["id"] for c in self.chats() if c["title"] == title)

    def turns(self, chat_id):
        return asyncio.run(state.load_messages(self.ws, chat_id))

    def text(self):
        """Every word the import left: in the chats, and in the files."""
        out = [json.dumps(self.turns(c["id"]), ensure_ascii=False) for c in self.chats()]
        return "\n".join(out + [p.read_bytes().decode("utf-8", "replace") for p in self.files().values()])

    def files(self):
        root = self.ws.root
        return {p.relative_to(root).as_posix(): p for d in ("Claude", "ChatGPT") for p in (root / d).rglob("*") if p.is_file()}


def _tokens(source, kind):
    return set(re.findall(rf"{kind}-\d{{6}}", json.dumps(source, ensure_ascii=False, default=lambda b: b.decode("utf-8", "replace"))))


def _arrived(app, source):
    """Every word the person saw is there, and none they didn't."""
    text = app.text()
    assert _tokens(source, "SEEN") - set(re.findall(r"SEEN-\d{6}", text)) == set()
    assert set(re.findall(r"HIDE-\d{6}", text)) == set()
    return text


def _claude(*chats):
    return {"conversations.json": list(chats)}


def _plain(name="Offer", **kw):
    return ex.cl_plain(name, ME, **kw)


# ---- The services ----

def test_a_claude_export(tmp_path):
    app, source = App(tmp_path), ex.claude_single(ME)
    got = app.bring(source)
    assert (got["of"], got["added"], got["empty"], got["projects"]) == (18, 17, 1, 2) and "skipped" not in got
    text = _arrived(app, source)
    assert "OLD-ONE" not in text and "not supported on your current device" not in text and "PRICE-NEW PRICE-NEW" in text and "QUJDQUJD" not in text
    files = app.files()
    assert {"Claude/صفحة الهبوط/Landing page.html", "Claude/Agent work/report.html", "Claude/Agent work/Living doc.md",
            "Claude/Projects/إطلاق المتجر/أسعار.pdf.txt", "Claude/Memory.md"} <= {f.replace("=", "") for f in files}
    assert sorted(f for f in files if f.endswith(".py")) == ["Claude/Working files/Agent work/build.py", "Claude/Working files/Agent work/check.py"]
    chat = app.http.get(f"/chats/{app.named('Agent work')}").json()["messages"]
    assert [a["name"] for a in chat[0]["attachments"]] == ["brief.pdf"] and "path" not in chat[0]["attachments"][0]   # not in the export
    cards = [p["step"] for p in chat[1]["parts"] if p.get("tool_name") == "Canvas"]
    assert cards == ["Claude/Agent work/report.html", "Claude/Agent work/Living doc.md", "Claude/Agent work/summary.md"] and "[deck.pptx: not moved]" in json.dumps(chat[1]) and "screenshot" not in json.dumps(chat)
    assert [p.name for p in (app.ws.root / ".import").rglob("*")] == ["sara"] or not (app.ws.root / ".import" / "sara").exists()   # the upload is gone


def test_a_claude_export_in_parts(tmp_path):
    app, (zips, manifest) = App(tmp_path), ex.claude_sharded(ME)
    app.send("manifest.json", manifest)
    assert app.bring() == {"code": "only_a_list", "file": "manifest.json"}
    for i, (name, data) in enumerate(zips.items()):   # as a browser saves them: a mark in front, a second copy's number
        if name != "projects-000.zip": app.send(f"0000000{i}-{name.replace('.zip', ' (1).zip') if i == 1 else name}", data)
    got = app.bring()
    assert (got["added"], got["missing"], got["design_chats"]) == (18, ["projects-000.zip"], 1)
    files = app.files()
    assert "last version" in files["Claude/Artifacts/لوحة المبيعات.html"].read_text("utf-8")
    links = files["Claude/Artifact links.md"].read_text("utf-8")
    assert links.index("example.com/newer") < links.index("example.com/older")
    app.send("projects-000.zip", zips["projects-000.zip"])   # the one that was missing, on its own: no chats in it
    assert app.bring()["code"] == "no_chats"


@pytest.mark.parametrize("layout", ["single", "shards", "portal"])
def test_a_chatgpt_export(tmp_path, layout):
    app, source = App(tmp_path), {"single": ex.chatgpt_single, "shards": ex.chatgpt_shards, "portal": ex.chatgpt_portal}[layout]()
    got = app.bring(source, lang="ar")
    assert (got["of"], got["added"], got["copies"], got["empty"]) == (22, 20, 1, 1)
    text = _arrived(app, source) if layout != "portal" else app.text()
    assert "LISBON-NAME" in text and not re.search("[\ue200-\ue206]|\u3010|turn0search|:::|SWAPME", text)
    files, asked = app.files(), app.http.get(f"/chats/{app.named('عرض السعر')}").json()["messages"]
    rules = files["ChatGPT/التعليمات المخصصة.md"].read_text("utf-8")
    assert "ABOUT-ME accountant" in rules and "ANSWER formal Arabic" in rules and "ABOUT-ME" not in json.dumps(asked)
    assert app.turns(app.named("عرض السعر"))[0]["at"][:10] == "2022-04-15" and "ChatGPT/عرض السعر/Offer.md" in files
    sent = {a["name"]: a.get("path") for a in asked[0]["attachments"]}
    if layout == "single":
        assert got["group_chats"] == 1
        assert sent == {"عرض السعر.pdf": "ChatGPT/عرض السعر/عرض السعر.pdf", "lost.docx": None, "photo.png": "ChatGPT/عرض السعر/photo.png"}
        assert files["ChatGPT/عرض السعر/عرض السعر.pdf"].read_bytes() == b"%PDF-1.7 a document"
    if layout == "shards":
        assert {"ChatGPT/ملفات أخرى/0a1b.pdf", "ChatGPT/ملفات أخرى/خطة.pdf"} <= set(files)


def test_without_the_files(tmp_path):
    """What a chat holds stays in the chat: a document the assistant wrote is in the message, and nothing is in the files."""
    app, source = App(tmp_path), {"conversations.json": ex.claude_chats(ME)}
    got = app.bring(source, files=False)
    assert app.files() == {} and "files" not in got
    text = json.dumps(app.turns(app.named("Agent work")), ensure_ascii=False)
    assert "**report.html**" in text and "```\\n<p>SEEN" in text and '"canvas"' not in text
    again = app.bring(source, files=True)   # asked for later: the same chats, with them
    assert again["updated"] == 17 and app.files() and len(app.chats()) == 17
    assert app.bring(source, files=False)["already_here"] == 17


# ---- The chat ----

def test_it_opens_and_goes_on_like_any_other(tmp_path):
    app = App(tmp_path)
    app.bring(_claude(_plain("عرض لنور", at="2026-03-04T10:00:00Z"), _plain("", at="2026-02-01T00:00:00Z", words="First words")))
    [new, old] = app.chats()
    assert (new["title"], new["source"], new["updatedAt"][:10], new["unread"], new["run"]) == ("عرض لنور", "claude", "2026-03-04", False, None)
    assert old["title"].endswith("First words")   # no name: its first line, as a chat here gets
    shown = app.http.get(f"/chats/{new['id']}").json()["messages"]
    assert [m["role"] for m in shown] == ["user", "assistant"] and state.MOVED not in json.dumps(shown)   # what the model is told never shows
    assert app.http.get("/search?q=نور").json()["chats"][0]["id"] == new["id"]
    session = asyncio.run(state.Session.open(SimpleNamespace(workspace=app.ws, chat_id=new["id"], user=SARA)))
    assert "held in Claude, 2026-03-04 to 2026-03-04" in session.context()[0]["content"][0]["text"]
    asyncio.run(session.add_user("Now shorter"))
    assert app.chats()[0]["updatedAt"] > "2026-12"
    # a later export never writes over what was said here
    later = _plain("عرض لنور", at="2026-12-01T00:00:00Z")
    assert app.bring(_claude({**later, "uuid": new["id"][7:]}))["went_on_here"] == 1
    assert app.http.get(f"/chats/{new['id']}").json()["messages"][-1]["content"] == "Now shorter"


def _chat(*messages, **more):
    return {"id": "claude-c1", "source": "claude", "title": "t", "created": "2026-03-01T09:00:00+00:00", "updated": "2026-03-01T09:00:00+00:00",
            "messages": [{"mine": m, "text": t, "at": "", "sent": s if m else [], "made": [] if m else s} for m, t, s in messages], **more}


def test_its_turns():
    out = import_chats.turns(_chat(
        (True, "Look", [{"name": "a.pdf", "path": "", "text": "Unit 40"}, {"name": "b.png", "path": "Claude/b.png", "text": ""}, {"name": "c.xlsx", "path": "", "text": ""}]),
        (True, "[Attached: x] mine", []), (False, "Here", ["Claude/o.md"]), (False, "And", []), (True, "Thanks", [])))
    assert [t["role"] for t in out] == ["user", "assistant", "user", "assistant", "user"]
    assert [b["text"] for b in out[0]["content"][1:]] == ["Look", "\n\n[Attached: x] mine", "[Attached: a.pdf]", "Unit 40", "[Attached: Claude/b.png]",
        "(saved in the workspace; open it with `read`)", '[The user attached "c.xlsx", which did not come with the chat.]']
    assert state.user_text(out[0]) == "Look\n\n[Attached: x] mine"   # typed, so it shows
    typed = import_chats.turns(_chat((True, "[Attached: x] mine", [])))[0]
    assert state.user_text(typed).strip() == "[Attached: x] mine"
    call = out[1]["content"][1]
    assert call["name"] == "canvas" and out[2]["content"][0]["tool_use_id"] == call["id"]
    assert state.normalize(out) == out
    # one that opened with the assistant has the note in a turn of its own, which never shows
    first, second = import_chats.turns(_chat((False, "Hello", [])))
    assert first["internal"] and second["role"] == "assistant"


# ---- Again, and halfway ----

def test_never_twice_and_a_later_export_brings_what_is_new(tmp_path):
    app = App(tmp_path)
    a, b = _plain("A", turns=12), _plain("B")
    app.bring(_claude(a, b))
    app.http.put(f"/chats/claude-{a['uuid']}", json={"title": "My name for it", "favoritedAt": "2026-12-01T00:00:00Z"})
    assert app.bring(_claude(a, b)) == {"of": 2, "already_here": 2, "services": ["claude"]}
    shorter = {**a, "chat_messages": a["chat_messages"][:2], "updated_at": "2026-04-01T00:00:00Z"}
    got = app.bring(_claude(shorter, {**b, "updated_at": "2025-01-01T00:00:00Z"}, _plain("C")))
    assert (got["updated"], got["already_here"], got["added"]) == (1, 1, 1)
    chat = app.http.get(f"/chats/claude-{a['uuid']}").json()
    assert len(chat["messages"]) == 2 and chat["title"] == "My name for it" and chat["favoritedAt"]   # none of the old turns left
    assert len(app.chats()) == 3


def test_an_answer_made_again_here_is_kept_too(tmp_path):
    app, a = App(tmp_path), _plain("A")
    app.bring(_claude(a))
    asyncio.run(state.put_run(app.ws, f"claude-{a['uuid']}", {"status": "done"}))   # `regenerate` leaves `updatedAt` as it was
    assert app.bring(_claude({**a, "updated_at": "2026-12-01T00:00:00Z"}))["went_on_here"] == 1


def test_a_stop_halfway_leaves_no_half_chat_and_the_next_one_ends_it(tmp_path, monkeypatch):
    app, source, put, left = App(tmp_path), _claude(*(_plain(f"Chat {i}") for i in range(12))), DB.put, {"n": 20}

    async def dying(self, key, value, **kw):
        left["n"] -= 1
        if left["n"] < 0: raise asyncio.CancelledError
        return await put(self, key, value, **kw)
    monkeypatch.setattr(DB, "put", dying)
    app.send("export-0.zip", source)

    async def go():
        async for _ in import_chats.bring(app.ws): pass
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    monkeypatch.setattr(DB, "put", put)
    whole = app.chats()
    assert 0 < len(whole) < 12 and all(len(app.turns(c["id"])) == 2 for c in whole)
    assert [f["name"] for f in app.http.get("/import-chats").json()["files"]] == ["export-0.zip"]   # still there to go on from
    got = app.bring()
    assert (got["already_here"], got["added"], len(app.chats())) == (len(whole), 12 - len(whole), 12)


def test_the_page_closes_and_nothing_goes_on_behind_it(tmp_path):
    app = App(tmp_path)
    app.send("export-0.zip", _claude(*(_plain(f"Chat {i}") for i in range(40))))

    async def go():
        events = import_chats.bring(app.ws)
        await events.__anext__()
        await events.aclose()
        await asyncio.sleep(0.2)
        return len(asyncio.all_tasks())
    assert asyncio.run(go()) == 1 and not import_chats._one.locked()
    assert app.bring()["of"] == 40


def test_a_store_that_fails_is_tried_again_then_said(tmp_path, monkeypatch):
    app, a, b, put, fails = App(tmp_path), _plain("A"), _plain("B"), DB.put, {"n": 2}

    async def shaky(self, key, value, **kw):
        if a["uuid"] in key and fails["n"]:
            fails["n"] -= 1
            raise OSError("503")
        if b["uuid"] in key: raise OSError("503")
        return await put(self, key, value, **kw)
    monkeypatch.setattr(DB, "put", shaky)
    real = asyncio.sleep
    monkeypatch.setattr(import_chats.asyncio, "sleep", lambda s: real(0))
    got = app.bring(_claude(a, b))
    assert (got["added"], got["skipped"], got["skipped_chats"]) == (1, 1, ["B"])
    monkeypatch.setattr(DB, "put", put)
    assert app.bring()["added"] == 1   # the upload stayed, so one more try ends it


def test_a_file_of_the_persons_is_never_written_over(tmp_path):
    app, source = App(tmp_path), {"conversations.json": [ex.cl_agent(ME)]}
    app.bring(source)
    mine = app.files()["Claude/Agent work/report.html"]
    mine.write_text("my own change", "utf-8")
    chat = source["conversations.json"][0]
    chat["updated_at"] = "2026-12-09T00:00:00Z"
    app.bring(source)
    assert mine.read_text("utf-8") == "my own change" and "Claude/Agent work/report (2).html" in app.files()
    app.bring({"conversations.json": [{**chat, "updated_at": "2026-12-10T00:00:00Z"}]})
    assert "Claude/Agent work/report (3).html" not in app.files()   # the same bytes are the same file


def test_taking_it_back(tmp_path):
    app, rows = App(tmp_path), [_plain(n) for n in "abc"]
    app.bring(_claude(*rows))
    app.http.put("/chats/mine", json={"title": "Held here"})
    a, b, c = (f"claude-{r['uuid']}" for r in rows)
    asyncio.run(asyncio.run(state.Session.open(SimpleNamespace(workspace=app.ws, chat_id=a, user=SARA))).add_user("go on"))
    app.http.delete(f"/chats/{b}")   # the person's own delete
    assert app.http.get("/import-chats").json() == {"files": [], "moved": {"claude": 2}, "remembered": []}
    assert app.http.delete("/import-chats").json() == {"removed": 1, "kept": 1}
    assert {r["id"] for r in app.chats()} == {a, "mine"} and {f"chat:{b}", f"chat:{c}"} <= {r["id"] for r in app.http.get("/trash").json()}
    got = app.bring(_claude(*rows))
    assert (got["went_on_here"], got["in_the_trash"], got["updated"]) == (1, 1, 1)   # what they deleted stays deleted
    assert c in {r["id"] for r in app.chats()} and app.bring(_claude(*rows))["already_here"] == 1


# ---- What it refuses ----

def test_what_cannot_be_read_says_why_and_brings_nothing(tmp_path):
    app, whole = App(tmp_path), ex.zipped(ex.chatgpt_single(), zipfile.ZIP_STORED)
    bad = bytearray(whole)
    bad[whole.index(b"SEEN-"):whole.index(b"SEEN-") + 4] = b"SEXN"
    locked = bytearray(whole)
    for sig, at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):   # the bit that says a password is needed
        locked[locked.index(sig) + at] |= 1
    for data, code in ((whole[:len(whole) * 2 // 3], "damaged"), (bytes(bad), "damaged"), (bytes(locked), "password"),
                       (ex.zipped({"notes.txt": "hello", "x.json": {"a": 1}}), "no_chats"), (ex.zipped(ex.claude_company()[0]), "company")):
        app.send("a.zip", data)
        assert app.bring()["code"] == code
        assert app.chats() == [] and app.files() == {}
        assert app.http.get("/import-chats").json()["files"][0]["name"] == "a.zip"   # theirs to take out, or replace
    assert app.http.delete("/import-chats/a.zip").json() == {"ok": True} and app.bring() == {"code": "nothing"}


def test_one_odd_chat_does_not_stop_the_rest(tmp_path):
    rows = [_plain("Good"), {"uuid": "bad", "name": "Broken", "chat_messages": "?", "account": 5}, "junk",
            {"uuid": "../../up", "name": "Odd id", "chat_messages": [{"content": [{"type": "text", "text": "kept \ud83d"}], "sender": "human", "attachments": 7}]}]
    app = App(tmp_path)
    got = app.bring(_claude(*rows))
    assert (got["added"], got["empty"], got["skipped"]) == (2, 1, 1)
    odd = app.named("Odd id")
    assert state._CHAT_ID.match(odd) and "kept" in json.dumps(app.turns(odd))
    chats = json.dumps(_claude(*(_plain(f"n{i}") for i in range(9)))["conversations.json"])
    got = App(tmp_path / "b").bring({"conversations.json": chats[:len(chats) * 2 // 3]})   # cut off: what came before is brought, and it is said
    assert 0 < got["added"] < 9 and got["unreadable_files"] == 1


def test_a_chat_too_large_is_skipped_and_named(tmp_path, monkeypatch, capsysbinary):
    big, out = _plain('The huge \\" one'), []
    big["chat_messages"][0]["content"].append({"type": "tool_result", "content": '{"[\\' * 400_000})
    path = tmp_path / "a.zip"
    path.write_bytes(ex.zipped(_claude(_plain("a"), big, _plain("b"))))
    monkeypatch.setattr(reader_files, "MAX_ITEM", 600_000)
    monkeypatch.setattr(reader, "say", lambda **row: out.append(row))
    r = reader.Reader({"paths": [str(path)], "root": str(tmp_path / "w"), "scratch": str(tmp_path / "s"), "files": True})
    assert r.check() == 3
    r.chats()
    assert [next(iter(x)) for x in out] == ["chat", "skipped", "chat"] and "The huge" in out[1]["skipped"]


def test_names_cannot_leave_the_folder(tmp_path):
    app = App(tmp_path / "v")
    app.bring({**ex.chatgpt_single(), "../../file-ESCAPE00001-..%2f..%2fout.pdf": b"%PDF x", "file-ESCAPE00002-../../../up.pdf": b"%PDF y"})
    assert not [p for p in tmp_path.rglob("*.pdf") if app.ws.root / "ChatGPT" not in p.parents]
    for name in ("..%2F..%2Fx.zip", "a.exe", ".zip"):
        app.http.put(f"/import-chats/{name}", content=b"x")
    assert {p.name for p in tmp_path.rglob("*.zip")} <= {"x.zip", "zip"} and all(import_chats.place(app.ws) in p.parents for p in tmp_path.rglob("*.zip"))



def test_a_link_in_their_folder_takes_nothing_out(tmp_path):
    app, outside = App(tmp_path / "v"), tmp_path / "outside"
    (outside / "work").mkdir(parents=True)
    (outside / "report.html").write_text("theirs", "utf-8")
    (app.ws.root / "Claude" / "Agent work").mkdir(parents=True)
    (app.ws.root / "Claude" / "Agent work" / "report.html").symlink_to(outside / "report.html")   # a command of theirs left these
    (app.ws.root / "Claude" / "Working files").symlink_to(outside / "work")
    got = app.bring({"conversations.json": [ex.cl_agent(ME)]})
    assert got["added"] == 1 and (outside / "report.html").read_text("utf-8") == "theirs" and not any((outside / "work").iterdir())
    assert "Claude/Agent work/report (2).html" in app.files()


def test_a_zip_that_claims_too_much_or_holds_zips_in_zips_is_refused(tmp_path, monkeypatch):
    big = tmp_path / "big.zip"
    big.write_bytes(ex.zipped({"conversations.json": [_plain()], "a.bin": b"x" * 5000}))
    monkeypatch.setattr(reader_files, "MAX_UNPACKED", 4000)
    with pytest.raises(reader_files.Problem) as e: reader_files.members([str(big)], tmp_path / "s")
    assert e.value.facts == {"code": "too_large", "file": "big.zip"}
    inner = ex.zipped({"conversations.json": [_plain()]})
    many = tmp_path / "many.zip"
    many.write_bytes(ex.zipped({f"part-{i}.zip": inner for i in range(3)}))
    monkeypatch.setattr(reader_files, "MAX_ZIPS", 2)
    with pytest.raises(reader_files.Problem) as e: reader_files.members([str(many)], tmp_path / "s")
    assert e.value.facts["code"] == "nested"


def test_a_reader_that_hangs_is_stopped(tmp_path, monkeypatch):
    app = App(tmp_path)
    monkeypatch.setattr(import_chats, "_START", "import time; time.sleep(60)")
    monkeypatch.setattr(import_chats, "STALL", 0.5)
    monkeypatch.setattr(import_chats, "PULSE", 0.1)
    got = app.bring(_claude(_plain()))
    assert got == {"code": "failed", "why": "the reader took too long"} and not import_chats._one.locked()


def test_two_at_once_read_the_export_once_and_a_file_sent_meanwhile_waits(tmp_path):
    app = App(tmp_path)
    app.send("export-0.zip", _claude(*(_plain(f"Chat {i}") for i in range(6))))

    async def go():
        async def run(later=False):
            last = None
            async for last in import_chats.bring(app.ws):
                if later and "done" in last: (import_chats.place(app.ws) / "later.zip").write_bytes(b"PK")
            return last
        return await asyncio.gather(run(later=True), run())
    first, second = asyncio.run(go())
    # the second waited its turn, then read what was there by then: the file sent meanwhile, not the export brought before it
    assert first["result"]["added"] == 6 and second == {"problem": {"code": "damaged", "file": "later.zip"}}
    assert [f["name"] for f in app.http.get("/import-chats").json()["files"]] == ["later.zip"]

# ---- Whose it is ----

def test_in_a_team_workspace_only_its_person_sees_them(tmp_path):
    ws_id = _team(tmp_path)
    app, omar = App(tmp_path, ws_id), {"X-Test-User": "omar"}
    app.send("a.zip", _claude(_plain("Mine alone")))
    assert app.http.get("/import-chats", headers=omar).json() == {"files": [], "moved": {}, "remembered": []}
    assert app.http.get("/files/.import/sara/a.zip", headers=omar).status_code in (400, 403, 404)
    app.bring(files=False)
    [c] = app.chats()
    assert app.http.get("/chats", headers=omar).json() == [] and app.http.get(f"/chats/{c['id']}", headers=omar).status_code == 204


def test_the_reader_gets_none_of_the_servers_keys(tmp_path, monkeypatch):
    seen, real = {}, asyncio.create_subprocess_exec

    async def spy(*a, **kw):
        seen.update(kw["env"])
        return await real(*a, **kw)
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    monkeypatch.setattr(import_chats.asyncio, "create_subprocess_exec", spy)
    assert App(tmp_path).bring(_claude(_plain()))["added"] == 1
    assert "OPENROUTER_API_KEY" not in seen and "PATH" in seen


def test_the_switch(tmp_path):
    import cycls
    assert App(tmp_path, on=False).http.get("/import-chats").status_code == 404
    assert not cycls.Web()._import_chats and cycls.Web().import_chats()._import_chats
    app = App(tmp_path, max_upload=1)
    assert app.http.put("/import-chats/a.zip", content=b"x" * (2 << 20)).status_code == 413
    assert app.http.put("/import-chats/a.exe", content=b"x").status_code == 400


def test_the_model_is_told_whether_the_files_came_along():
    def note(made=(), path=""):
        sent = [{"name": "a.csv", "text": "", "path": path}]
        return import_chats.turns({"source": "claude", "created": "2026-01-01T09:00:00Z", "updated": "2026-01-02T09:00:00Z", "messages": [
            {"mine": True, "text": "Hi", "at": "", "sent": sent, "made": []}, {"mine": False, "text": "Hello", "at": "", "sent": [], "made": list(made)}]})[0]["content"][0]["text"]
    assert "saved in this workspace" in note(["Claude/x/page.html"]) and "saved in this workspace" in note(path="Claude/x/a.csv")
    assert "saved in this workspace" not in note() and "did not come along" in note()


# ---- What the other assistant remembered ----

def _memory(app, user=""):
    return {m["key"]: m["value"] for m in app.http.get("/memory", headers={**app.headers, "x-test-user": user}).json()}


def test_memory_is_handed_back_to_be_read_and_nothing_is_added_by_itself(tmp_path):
    app = App(tmp_path)
    got = app.bring(ex.claude_single(ME), files=False)   # with the files left out too: it is for the person alone
    assert "works in Riyadh" in got["memory"] and "a newer note" in got["memory"] and "project fact" not in got["memory"]
    assert _memory(app) == {} and app.http.get("/import-chats").json()["remembered"] == [] and app.files() == {}
    assert "memory" not in App(tmp_path / "2").bring(_claude(_plain()))


@pytest.mark.parametrize("index", [None, "# Index\n- memory/brand: colours", {"memory/brand": "colours"}, ["memory/brand: colours"],
                                   json.dumps({"memory/brand": "colours"}), json.dumps("- memory/brand: colours"), "[Index] - memory/brand: colours"])
def test_added_memory_is_a_note_the_index_leads_to(tmp_path, index):
    app = App(tmp_path)
    if index is not None: app.http.put("/memory/memory/index", json={"value": index})
    for text in ("Lives in Riyadh", "Lives in Jeddah"):   # added again, it takes the old one's place
        assert app.http.post("/import-chats/memory", json={"service": "claude", "text": f" {text} "}).json() == {"ok": True, "off": False}
    held = _memory(app)
    assert held["memory/from-claude"] == "Lives in Jeddah" and set(held) == {"memory/index", "memory/from-claude"}
    line = held["memory/index"]
    assert json.dumps(line).count("memory/from-claude") == 1 and "what Claude remembered" in json.dumps(line)
    assert index is None or "colours" in json.dumps(line)
    if isinstance(index, (dict, list)): assert type(line) is type(index)
    if isinstance(index, str) and index[0] == "{": assert "memory/from-claude" in json.loads(line)
    assert app.http.get("/import-chats").json()["remembered"] == ["claude"]


def test_memory_is_the_persons_alone_and_only_what_they_sent(tmp_path):
    app = App(tmp_path, ws=_team(tmp_path))
    app.http.put("/tools/database", json={"mode": "never"})
    assert app.http.post("/import-chats/memory", json={"service": "chatgpt", "text": "Likes short answers"}).json()["off"] is True
    assert "memory/from-chatgpt" in _memory(app) and _memory(app, "omar") == {}
    for bad in ({"service": "claude", "text": "  "}, {"service": "../x", "text": "a"}, {"text": "a"}, {"service": "claude", "text": "a" * 20_001}):
        assert app.http.post("/import-chats/memory", json=bad).status_code == 400
    assert set(_memory(app)) == {"memory/index", "memory/from-chatgpt"}


def test_the_result_says_what_the_export_left_out(tmp_path):
    gone, words = {"file_uuid": "x", "file_name": "logo.png"}, {"file_name": "a.pdf", "extracted_content": "prices"}
    one = ex.cl_message("human", [{"type": "text", "text": "Hi"}], "2026-05-01T09:00:00Z", ex.ROOT, files=[gone], attachments=[words])
    project = {"uuid": "p", "name": "Shop", "description": "", "prompt_template": "", "docs": [{"filename": "plan.md", "content": "Open in May"}]}
    source = {**_claude(ex.cl_chat("Files", [one], ME, "2026-05-01T09:00:00Z")), "projects.json": [project]}
    app = App(tmp_path)
    got = app.bring(source)
    assert (got["sent_gone"], got["sent_text"], got["projects"]) == (1, 1, 1) and "made_gone" not in got
    assert set(app.files()) == {"Claude/Projects/Shop/plan.md"}   # no page of instructions for a project without any
    assert not {"sent_gone", "sent_text"} & set(App(tmp_path / "2").bring(source, files=False))
