"""Chats a person held in Claude or ChatGPT, brought in from the export they downloaded: each is in their list under its
old name and date, opens like any other, and goes on where it stopped. No model takes part (docs/notes/import-chats.md).

The export waits in `.import/{person}/`, a slot no tool, no command and no teammate reaches, and goes as the import ends.
A program of its own reads it (export_reader); this side turns what it says into turns and alone writes the store.

A chat keeps the layout state.py gives every chat. Its row says where it is from (`source`), the date it had there
(`sourceUpdated`), by which one that went on here is told apart and never written over, and whether its files came along.
"""
import asyncio, json, mimetypes, os, shutil, sys, time, uuid
from datetime import datetime, timezone
from pathlib import Path

from cycls._app.db import DB
from .. import state
from ..logs import log

NAMES = {"claude": "Claude", "chatgpt": "ChatGPT"}
WIDTH = 32                # writes at one moment
AT_ONCE = 4               # chats being written at one moment
LINE = 64 << 20           # bytes of one chat as the reader gives it: it stops at 8,000,000 characters
BIG = 8 << 20             # a chat this large is saved alone, the others' saves done first
STALL, LONGEST = 600, 3600   # seconds the reader may say nothing, and may take in all, before it is stopped
KEPT = 48 * 3600          # seconds an upload nobody imported stays
PULSE = 10                # seconds of silence before a line that keeps the connection open

_one = asyncio.Semaphore(1)   # a reader may take 600 MB of a container everyone shares
_START = "import sys; sys.path.append(sys.argv[1]); from export_reader.run import main; main()"


# ---- One chat, as turns ----

def _words(text):
    """What was typed, as a block the chat shows: one that opens like a line the harness adds would be hidden as one."""
    return {"type": "text", "text": " " + text if text.startswith(state._ATTACHED + state._LINES) else text}


def turns(chat):
    """The chat as state.py keeps one. A file the assistant made is the `canvas` call that would have opened it, so the
    chat shows its card; two turns in a row from one side are one, as every provider expects."""
    out, calls, name = [], 0, NAMES[chat["source"]]
    held = ("Files shown with a path here are saved in this workspace: open one with `read`. Any other did not come along."
            if any(m["made"] or any(f["path"] for f in m["sent"]) for m in chat["messages"]) else "Any file in it did not come along.")
    note = {"type": "text", "text":
            f"{state.MOVED} this conversation was held in {name}, {chat['created'][:10]} to {chat['updated'][:10]}. The replies in it up to "
            f"that date are {name}'s, not yours, and may be out of date. Its tools and links are out of reach. {held}]"}
    for m in chat["messages"]:
        at = {"at": m["at"]} if m["at"] else {}
        if not m["mine"]:
            if not out or out[-1]["role"] != "assistant":
                out.append({"role": "assistant", "content": [], **at})
            out[-1]["content"] += [{"type": "text", "text": m["text"]}] if m["text"] else []
            if m["made"]:
                made = [(f"moved_{calls + i}", p) for i, p in enumerate(m["made"])]
                calls += len(made)
                out[-1]["content"] += [{"type": "tool_use", "id": i, "name": "canvas", "input": {"path": p}} for i, p in made]
                out.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": i, "content": f"Opened {p}"} for i, p in made]})
            continue
        given, shown = [], []
        for f in m["sent"]:
            given += ([{"type": "text", "text": f"[Attached: {f['path'] or f['name']}]"},
                        {"type": "text", "text": f["text"] or "(saved in the workspace; open it with `read`)"}] if f["text"] or f["path"] else
                       [{"type": "text", "text": f'[The user attached "{f["name"]}", which did not come with the chat.]'}])
            shown.append({"name": f["name"], "size": len(f["text"].encode()), "url": "",
                          "type": mimetypes.guess_type(f["name"])[0] or "application/octet-stream", **({"path": f["path"]} if f["path"] else {})})
        if out and state._is_plain_user(out[-1]):   # the words of both come before the files of both: the chat shows none after one
            had = out[-1]["content"]
            cut = next((i for i, b in enumerate(had) if b["text"].startswith(state._ATTACHED)), len(had))
            had[cut:cut] = [{"type": "text", "text": "\n\n" + m["text"]} if cut else _words(m["text"])] if m["text"] else []
            had += given
            if shown: out[-1]["attachments"] = [*out[-1].get("attachments", ()), *shown]
        else:
            out.append({"role": "user", "content": ([_words(m["text"])] if m["text"] else []) + given, **at, **({"attachments": shown} if shown else {})})
    if state._is_plain_user(out[0]):
        out[0]["content"].insert(0, note)
    else:   # it opened with the assistant: the note is a turn of its own, which the chat never shows
        out.insert(0, {"role": "user", "internal": True, "content": [note]})
    return out


def _row(chat, was, files):
    """The list's row: flat strings, as state.py keeps them. A name or a star the person gave stays theirs."""
    was = {k: v for k, v in (was or {}).items() if k not in ("deletedAt", "undone")}
    named = was.get("titleSource") == "user" and was.get("title")
    return {**was, "id": chat["id"], "title": named or chat["title"] or NAMES[chat["source"]], "titleSource": "user" if named else "import",
            "createdAt": chat["created"], "updatedAt": chat["updated"], "source": chat["source"], "sourceUpdated": chat["updated"],
            "files": "1" if files else ""}


# ---- What is here already ----

def _went_on(meta, run):
    """It went on in this agent: a message moves `updatedAt`, and an answer made again leaves only its run."""
    return bool(run) or meta.get("updatedAt") != meta.get("sourceUpdated")


async def _brought(ws):
    """{chat id: (its row, whether it went on here)} for every chat brought before, those in the trash too."""
    runs = await state.list_runs(ws)
    return {cid: (m, _went_on(m, runs.get(cid))) async for cid, m in state.list_chats(ws) if m.get("source")}


def _stays(meta, went_on):
    """Why a chat brought before is left as it is, or "" when a newer export may replace it."""
    if meta.get("deletedAt") and not meta.get("undone"): return "in_the_trash"
    return "went_on_here" if went_on else ""


async def moved(ws):
    """{service: how many of its chats are in the list}."""
    count = {}
    for m, _ in (await _brought(ws)).values():
        if not m.get("deletedAt"): count[m["source"]] = count.get(m["source"], 0) + 1
    return count


async def undo(ws):
    """The chats brought in to the trash, where a deleted chat waits 30 days. One the person went on with here stays,
    and importing again brings the others back."""
    rows = [(m, went) for m, went in (await _brought(ws)).values() if not m.get("deletedAt")]
    now, gate = datetime.now(timezone.utc).isoformat(), asyncio.Semaphore(WIDTH)

    async def drop(m):
        async with gate: await state.put_meta(ws, m["id"], {**m, "deletedAt": now, "undone": "1"})
    await asyncio.gather(*(drop(m) for m, went in rows if not went))
    kept = sum(went for _, went in rows)
    return {"removed": len(rows) - kept, "kept": kept}


# ---- What the other assistant remembered ----

REMEMBERED = 20_000   # characters: a note the agent reads whole


async def remember(ws, service, text):
    """The person's own memory gets `text`, which they read and added themselves: a note of its own, and the line in
    `memory/index` that leads the agent to it. Added again, it takes the old note's place."""
    db, key = state.memory_db(ws), f"memory/from-{service}"
    await db.put(key, text)
    about = f"what {NAMES[service]} remembered about this person, added by them {datetime.now(timezone.utc):%Y-%m-%d}. Read it when who they are, their work or how they like things matters."

    def listed(index):
        if key in json.dumps(index, ensure_ascii=False): return index
        if isinstance(index, str) and index[:1] in ('"', "{", "["):   # an index the agent saved as JSON in a string
            try: held = json.loads(index)
            except ValueError: held = index
            if held != index:
                new = listed(held)
                return new if isinstance(new, str) else json.dumps(new, ensure_ascii=False)
        if isinstance(index, dict): return {**index, key: about}
        if isinstance(index, list): return [*index, f"{key}: {about}"]
        return f"{str(index or '').rstrip()}\n- {key}: {about}".lstrip()
    await state._change(db, "memory/index", listed, None)


async def remembered(ws):
    """The services whose memory was added before."""
    db = state.memory_db(ws)
    return [s for s in NAMES if await db.get(f"memory/from-{s}") is not None]


# ---- The upload ----

def place(ws):
    return Path(ws.root) / ".import" / state.actor_of(ws.subject)


def waiting(ws):
    """[(name, bytes)] of the files sent and not imported yet. Looking is also the sweep: old ones go, and a run's
    folder a restart left."""
    out = []
    for p in sorted(place(ws).glob("*")):
        old = time.time() - p.lstat().st_mtime > KEPT
        if p.is_dir() and not p.is_symlink():
            if old: shutil.rmtree(p, True)
        elif p.is_file() and not p.name.endswith(".part"):
            if old: p.unlink(missing_ok=True)
            else: out.append((p.name, p.stat().st_size))
    return out


# ---- The import ----

class _Store:
    def __init__(self, ws, brought, files, user):
        self.ws, self.db, self.brought, self.files, self.user = ws, DB(ws), brought, files, user
        self.gate, self.count, self.skipped, self.days = asyncio.Semaphore(WIDTH), {}, [], []

    def became(self, what):
        self.count[what] = self.count.get(what, 0) + 1

    def skip(self, title):
        self.became("skipped")
        self.skipped.append(title)

    async def _put(self, key, value, **kw):
        async with self.gate:
            for attempt in range(3):   # the store drops one now and then; a chat is not lost to it
                try: return await self.db.put(key, value, **kw)
                except asyncio.CancelledError: raise
                except Exception:
                    if attempt == 2: raise
                    await asyncio.sleep(0.5 * 2 ** attempt)

    async def take(self, chat):
        """Its turns, then its row: a chat stopped halfway is in no list, and the next import does it over."""
        base, was = f"chat/{chat['id']}", (self.brought.get(chat["id"]) or (None,))[0]
        try:
            if was:   # it may have gone on here while this import ran
                was = await state.get_meta(self.ws, chat["id"]) or was
                if _went_on(was, await state.get_run(self.ws, chat["id"])): return self.became("went_on_here")
            rows = await asyncio.to_thread(turns, chat)
            for n in range(0, len(rows), WIDTH):   # thousands at once would hold the server's other chats while they queue
                await asyncio.gather(*(self._put(f"{base}/{i:06d}", t) for i, t in enumerate(rows[n:n + WIDTH], n)))
            keep = {f"{base}/index", f"{base}/run", *(f"{base}/{i:06d}" for i in range(len(rows)))}
            for k in await self.db.keys(prefix=f"{base}/"):   # an earlier copy may be longer
                if k not in keep: await self.db.delete(k)
            meta = _row(chat, was, self.files)
            await self._put(f"{base}/index", meta, meta=meta)
        except asyncio.CancelledError: raise
        except Exception as e:
            log("warn", user=self.user, chat_id=chat["id"], message=f"import: chat not saved: {type(e).__name__}: {e}")
            return self.skip(chat["title"])
        self.became("updated" if was else "added")
        self.days += [chat["created"][:10], chat["updated"][:10]]


async def bring(ws, files=True, lang="en", user=None):
    """Brings what waits in `place(ws)` into the person's list. Yields `{"done", "of"}` as it goes, then `{"result"}`, or
    `{"problem"}` when nothing could be read. One that stops halfway, at a closed page or a restart, is run again: it goes
    past what is there and does the rest. `files`: the documents and pictures of the chats too, into the workspace's files."""
    got = asyncio.ensure_future(_one.acquire())
    try:
        while not (await asyncio.wait([got], timeout=PULSE))[0]:
            yield {"waiting": True}
    except BaseException:   # the page closed while it waited
        if not got.cancel(): _one.release()
        raise
    try:   # what waits is read once it is this one's turn: an import before it may have taken it
        paths = [str(place(ws) / n) for n, _ in await asyncio.to_thread(waiting, ws)]
        if not paths:
            yield {"problem": {"code": "nothing"}}
            return
        async for event in _bring(ws, paths, files, lang, user): yield event
    finally:
        _one.release()


async def _bring(ws, paths, files, lang, user):
    began, scratch = time.monotonic(), place(ws) / f"inside-{uuid.uuid4().hex[:12]}"   # this run's alone
    brought = await _brought(ws)
    job = {"paths": paths, "root": str(ws.root), "scratch": str(scratch), "files": files, "lang": lang,
           "known": {cid: [_stays(m, went), "" if m.get("deletedAt") else m.get("sourceUpdated", ""), bool(m.get("files"))]
                     for cid, (m, went) in brought.items()}}
    # none of the server's keys: what it reads is a file from outside
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG", "LD_LIBRARY_PATH")}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-c", _START, str(Path(__file__).parent), env=env, limit=LINE, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    store, saving, of, end, problem, told, line = _Store(ws, brought, files, user), set(), 0, None, None, 0.0, None
    heard = time.monotonic()
    try:
        proc.stdin.write(json.dumps(job).encode())
        await proc.stdin.drain()
        proc.stdin.close()
        while True:
            line = line or asyncio.ensure_future(proc.stdout.readline())
            await asyncio.wait([line], timeout=PULSE)
            if not line.done() and (time.monotonic() - heard > STALL or time.monotonic() - began > LONGEST):
                proc.kill()
                problem = {"code": "failed", "why": "the reader took too long"}
                break
            if line.done():
                raw, line, heard = line.result(), None, time.monotonic()
                if not raw: break
                said = await asyncio.to_thread(json.loads, raw)
                of, end, problem = said.get("of", of), said.get("end", end), said.get("problem", problem)
                if "left" in said: store.became(said["left"])
                if "skipped" in said: store.skip(said["skipped"])
                if "chat" in said:
                    while saving and (len(saving) >= AT_ONCE or len(raw) > BIG):
                        ended, saving = await asyncio.wait(saving, return_when=asyncio.FIRST_COMPLETED)
                        for t in ended: t.result()
                    saving.add(asyncio.ensure_future(store.take(said["chat"])))
            if line or time.monotonic() - told > 0.3:
                told = time.monotonic()
                yield {"done": sum(store.count.values()), "of": of}
        while saving:
            ended, saving = await asyncio.wait(saving, timeout=PULSE)
            for t in ended: t.result()
            yield {"done": sum(store.count.values()), "of": of}
        code = await proc.wait()
    finally:
        if line: line.cancel()
        for t in saving: t.cancel()
        if proc.returncode is None: proc.kill()
        await asyncio.to_thread(shutil.rmtree, scratch, True)
    if end is None:
        problem = problem or {"code": "failed", "why": f"the reader stopped ({code})"}
        log("import_chats", user=user, ok=False, problem=problem["code"], why=problem.get("why"))
        yield {"problem": problem}
        return
    result = {"of": of, **store.count, **end, **({"first": min(store.days), "last": max(store.days)} if store.days else {}),
              **({"skipped_chats": store.skipped[:20]} if store.skipped else {})}
    log("import_chats", user=user, ok=True, seconds=round(time.monotonic() - began), files=files,
        **{k: v for k, v in result.items() if isinstance(v, int) and k != "files"}, saved_files=end.get("files", 0))
    if not store.skipped:   # what could not be saved can be tried again; a file sent meanwhile waits for the next
        for p in paths: Path(p).unlink(missing_ok=True)
    yield {"result": result}
