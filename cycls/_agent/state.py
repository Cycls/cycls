"""Agent state primitives — chat (index + turns + Session), shares, and the
LLM-facing database tool. All built on cycls._app.db.DB.

Chat layout — one folder per chat:
    chat/{id}/index           — chat metadata (title, updatedAt, createdAt)
    chat/{id}/{turn:06d}      — one file per message, ordered

The `index` file is the sidebar's enumeration target: `db.scan(glob=
"chat/*/index")` returns one entry per chat in a single LIST round-trip.
Delete is a single subtree wipe of `chat/{id}/` — catches the index AND
every turn in one operation.

Keys:
    chat/{id}/index           — chat metadata (sidebar target)
    chat/{id}/{turn:06d}      — turns (append-only; the full transcript)
    chat/{id}/compaction      — compaction marker (summary, first_kept, cleared)
    chat/{id}/agents          — the agents its runs started, by the call that started each (tools/agent.py)

A team chat (`team-…`) keeps the same layout in its team workspace's `.team` slot, read and written by every member.
    share/{token}             — opaque share tokens (RFC003)
    <.database/ slot>         — agent-controlled KV exposed to the LLM
    <.org/ slot>              — workspaces registry + ACL (docs/workspaces.md)
"""
import asyncio, hashlib, json, os, re, secrets, shutil, time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from cycls._app.db import DB, Conflict, workspace, _store
from .logs import log
from . import trash


# ---- Chat metadata ----

# Whitelist: alphanumeric + `_` / `-`. Rejects path separators, glob metachars
# (`*?[]{}`), dot-prefixed names, unicode tricks. UUIDs fit comfortably.
_CHAT_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _validate(chat_id):
    if not _CHAT_ID.match(chat_id or ""):
        raise ValueError(f"Invalid chat id: {chat_id!r}")


TEAM = "team-"


def is_team(chat_id):
    return (chat_id or "").startswith(TEAM)


def chats_of(ws, chat_id):
    """Where *chat_id* is kept. A team chat is its team workspace's, shared by the members; a run in it keeps the
    asker's files, keys and memory, which come from `subject`, not `path`. LookupError outside a team workspace."""
    if not is_team(chat_id):
        return ws
    if not (ws.ws or "").startswith("t-"):
        raise LookupError(chat_id)
    return replace(ws, path=workspace(ws.subject.partition(":")[0], ws.volume, base=ws.base, slot=".team", ws=ws.ws).path)


def team_chats(ws):
    """The team workspace's chats, or None in a personal one."""
    return chats_of(ws, TEAM) if (ws.ws or "").startswith("t-") else None


async def get_meta(workspace, chat_id):
    _validate(chat_id)
    return await DB(workspace).get(f"chat/{chat_id}/index")


async def put_meta(workspace, chat_id, data):
    _validate(chat_id)
    await DB(workspace).put(f"chat/{chat_id}/index", data, meta=data)


# ---- Run record: `chat/{id}/run`, one object beside the turns ----
#
# Its own object, not a key on the index: the index has six writers, `put_meta`
# hands the whole dict to the object store's metadata channel (which takes only
# strings), and a heartbeat racing `add_cost` there would lose billing.

RUN_STALE = 30   # a heartbeat older than this means the container is gone


async def get_run(workspace, chat_id):
    _validate(chat_id)
    return await DB(workspace).get(f"chat/{chat_id}/run")


async def marked(workspace, chat_id):
    """(meta, run, their versions). Every turn but a run's own is followed by a write to one of them, so a look that
    finds the versions it left with, and no run, has no new turns to list."""
    _validate(chat_id)
    db = DB(workspace)
    (meta, a), (row, b) = await asyncio.gather(db.get_gen(f"chat/{chat_id}/index"), db.get_gen(f"chat/{chat_id}/run"))
    return meta, row, f"{a}.{b}"


async def put_run(workspace, chat_id, row):
    """Flat strings only — the row rides the metadata channel so `list_runs`
    reads a whole workspace in one listing."""
    _validate(chat_id)
    row = {k: str(v) for k, v in row.items() if v is not None}
    await DB(workspace).put(f"chat/{chat_id}/run", row, meta=row)


async def list_runs(workspace):
    """chat_id -> row, in one listing. Locally the body stands in for metadata."""
    return {k.split("/")[1]: row async for k, row in DB(workspace).scan(glob="chat/*/run")}


def run_status(row):
    """What a reader sees. A heartbeat that stopped means the container died
    mid-run, whatever the stored status still says — so no chat is left reading
    `running` forever."""
    if not row:
        return None
    if row.get("status") != "running":
        return row.get("status")
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(row["heartbeat"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return "interrupted"
    return "running" if age < RUN_STALE else "interrupted"


async def mark_first_use(user, volume, base, mode):
    """The account's first agent use, as a durable marker in the user's
    personal workspace — the one workspace every user always has, whichever
    one is active. True exactly once per account; also leaves an activated-at
    timestamp the server can consult later."""
    personal = workspace(user, volume, base=base, ws=f"u-{user.id}" if mode else None)
    db = DB(personal)
    key = "activation/first_use_at"
    if await db.get(key) is not None:
        return False
    await db.put(key, datetime.now(timezone.utc).isoformat())
    return True


async def list_chats(workspace):
    """Yield (chat_id, {title, updatedAt}) for every chat. One LIST via
    object storage; one glob+read on local FS. Rows whose custom-meta channel
    was wiped (any gcsfuse move drops it — e.g. an operator CLI migration) are
    self-healed from the body, which is canonical."""
    db = DB(workspace)
    async for key, meta in db.scan(glob="chat/*/index"):
        if not meta.get("updatedAt"):
            body = await db.get(key)
            if isinstance(body, dict) and body.get("updatedAt"):
                meta = body
                await db.put(key, body, meta={k: v for k, v in body.items() if isinstance(v, str)})
        yield key.split("/")[1], meta


_COST_LOCKS = {}   # one writer per chat: a run's agents add their cost at once


async def add_cost(workspace, chat_id, delta):
    """Increment the chat's running cost total (USD). Stored as a stringified
    decimal in the index so it rides on the str:str meta contract."""
    if delta <= 0: return
    _validate(chat_id)
    async with _COST_LOCKS.setdefault((workspace.root, chat_id), asyncio.Lock()):
        existing = (await get_meta(workspace, chat_id)) or {}
        current = float(existing.get("cost") or 0)
        existing["cost"] = f"{current + delta:.6f}"
        await put_meta(workspace, chat_id, existing)


async def get_agents(workspace, chat_id):
    _validate(chat_id)
    return await DB(workspace).get(f"chat/{chat_id}/agents") or {}


async def put_agents(workspace, chat_id, agents):
    _validate(chat_id)
    await DB(workspace).put(f"chat/{chat_id}/agents", agents)


def _first_line(text, most=80):
    """A title from what the person wrote, until a better one: cut at a word, with "…", not mid-word."""
    text = " ".join(text.split())
    if len(text) <= most:
        return text
    return (text[:most].rsplit(" ", 1)[0] or text[:most]) + "…"


def pairs(s):
    """`id=value id=value`, as a chat's index keeps a value per person (it holds strings only)."""
    return dict(x.split("=", 1) for x in (s or "").split())


def unpair(d):
    return " ".join(f"{k}={v}" for k, v in d.items() if v) or None


async def touch_meta(workspace, chat_id, content, mentions=()):
    """Stamp `updatedAt` for chat-list ordering; on the first turn also derive
    title from the user message and set createdAt. Sole writer of chat meta —
    the FE shouldn't PUT this back. A new chat's title is its first line until the
    run names it (`titleSource`: "first", then "auto"; a rename makes it "user")."""
    existing = (await get_meta(workspace, chat_id)) or {}
    now = datetime.now(timezone.utc).isoformat()
    meta = {**existing, "id": chat_id, "updatedAt": now}
    if mentions:   # a team chat's: who was named last when, `all` for everyone
        meta["mentions"] = unpair({**pairs(existing.get("mentions")), **dict.fromkeys(mentions, now)})
    if "createdAt" not in meta:
        meta["createdAt"] = now
        meta["titleSource"] = "first"
    if not meta.get("title"):
        if (title := _first_line(user_text({"content": content}))):
            meta["title"] = title
    await put_meta(workspace, chat_id, meta)


# ---- Chat message log ----

def normalize(messages):
    """Return a copy of *messages* that satisfies all provider API pairing
    invariants. Strips blocks/messages that can't be repaired in place.
    The single safety net — runs at load time and before every provider
    send, so the API never sees a half-written turn regardless of how
    persistence got there.

    Invariants enforced:
      1. Assistant `tool_use` (client-side) blocks must be paired with a
         matching `tool_result` in the next user message.
      2. User `tool_result` blocks must point to a `tool_use` in the prior
         assistant message.
      3. Assistant `server_tool_use` blocks must have a matching
         `*_tool_result` block in the same content list (server-side
         tools like web_search return both blocks within one turn).

    Messages that become empty after stripping are dropped entirely.
    """
    out = []
    n = len(messages)
    for i, m in enumerate(messages):
        role = m.get("role")
        content = m.get("content")

        if role == "assistant":
            if not isinstance(content, list):
                out.append(m); continue
            next_msg = messages[i+1] if i+1 < n else None
            new_content = _normalize_assistant_blocks(content, next_msg)
            if new_content:
                out.append({**m, "content": new_content})
            continue

        if role == "user":
            if not isinstance(content, list):
                out.append(m); continue
            prior = out[-1] if out else None
            new_content = _normalize_user_blocks(content, prior)
            if new_content:
                out.append({**m, "content": new_content})
            continue

        # Unknown role: drop
    return out


def _normalize_assistant_blocks(blocks, next_msg):
    # Server-side pairing (intra-message): server_tool_use ↔ *_tool_result
    server_uses = {b["id"] for b in blocks
                   if isinstance(b, dict) and b.get("type") == "server_tool_use" and "id" in b}
    server_results = {b.get("tool_use_id") for b in blocks
                      if isinstance(b, dict)
                      and isinstance(b.get("type"), str)
                      and b["type"].endswith("_tool_result")
                      and b["type"] != "tool_result"}
    paired_server = server_uses & server_results

    # Client-side pairing: assistant tool_use ↔ tool_result in NEXT user message
    next_result_ids = set()
    if next_msg and next_msg.get("role") == "user":
        nc = next_msg.get("content")
        if isinstance(nc, list):
            next_result_ids = {b.get("tool_use_id") for b in nc
                               if isinstance(b, dict) and b.get("type") == "tool_result"}
    client_uses = {b["id"] for b in blocks
                   if isinstance(b, dict) and b.get("type") == "tool_use" and "id" in b}
    paired_client = client_uses & next_result_ids

    def keep(b):
        if not isinstance(b, dict): return True
        t = b.get("type")
        if t == "tool_use": return b.get("id") in paired_client
        if t == "server_tool_use": return b.get("id") in paired_server
        if isinstance(t, str) and t.endswith("_tool_result") and t != "tool_result":
            return b.get("tool_use_id") in paired_server
        return True

    return [b for b in blocks if keep(b)]


def _normalize_user_blocks(blocks, prior):
    prior_use_ids = set()
    if prior and prior.get("role") == "assistant":
        pc = prior.get("content")
        if isinstance(pc, list):
            prior_use_ids = {b["id"] for b in pc
                             if isinstance(b, dict) and b.get("type") == "tool_use" and "id" in b}

    def keep(b):
        if not isinstance(b, dict): return True
        if b.get("type") == "tool_result":
            return b.get("tool_use_id") in prior_use_ids
        return True

    return [b for b in blocks if keep(b)]


async def load_messages(workspace, chat_id):
    """All messages for *chat_id* in turn order, normalized to satisfy provider
    pairing invariants.

    Normalization is in memory and stays there. Nothing writes a repair back:
    renumbering turn files moves slots a live run is still appending to, which is
    how two production chats lost turns (docs/notes/runs.md), and a run killed
    mid-tool-batch now leaves an unpaired turn routinely, so that path would fire
    constantly instead of never. The writer appends past the end of disk instead
    — see `Session.open`."""
    return normalize(await _turns(workspace, chat_id))


async def _turns(workspace, chat_id):
    """The turn files as written, in turn order. Glob `[0-9]*` selects them (000000, 000001, ...) — index excluded."""
    _validate(chat_id)
    return [msg async for _, msg in DB(workspace).items(glob=f"chat/{chat_id}/[0-9]*")]


def _answered(turns):
    """A run killed while its tools ran leaves its last turn calling them with no result. Its next run answers them
    as a stop does, in a turn after it: unanswered, normalizing strips the turn, and the model runs the step again —
    often the command that took the container down."""
    last = turns[-1] if turns else {}
    calls = [b for b in last.get("content") or [] if isinstance(b, dict) and b.get("type") == "tool_use"] \
        if last.get("role") == "assistant" else []
    if not calls: return []
    from .tools import interrupted_note
    return [{"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
         "content": interrupted_note(b["name"], "cut off when its server stopped, as a command using too much memory can do")}
        for b in calls]}]


async def turn_end(workspace, chat_id):
    """The next free turn index. Not `len()`: a chat can have holes, and two in
    production did."""
    _validate(chat_id)
    keys = await DB(workspace).keys(glob=f"chat/{chat_id}/[0-9]*")
    return max((int(k.rsplit("/", 1)[1]) for k in keys), default=-1) + 1


async def load_tail(workspace, chat_id, since):
    """Turns from index *since* on, raw. Returns (turns, end), or (None, end) if
    the caller is ahead of us and should reload from scratch.

    No normalization: a window is a view, not a provider payload. Normalizing one
    would strip a `tool_result` whose `tool_use` sits before it, or an assistant
    turn whose result lands after it, and silently blank the poll."""
    _validate(chat_id)
    db = DB(workspace)
    idx = sorted(int(k.rsplit("/", 1)[1]) for k in await db.keys(glob=f"chat/{chat_id}/[0-9]*"))
    end = idx[-1] + 1 if idx else 0
    if since > end:
        return None, end
    want = [f"chat/{chat_id}/{i:06d}" for i in idx if i >= since]
    return [m for m in await asyncio.gather(*[db.get(k) for k in want]) if m is not None], end


async def load_window(workspace, chat_id, last, before=None):
    """The last *last* turns, or the *last* before index *before*: (turns, first index, end). A long team chat
    opens on its newest and reads back as it is scrolled up. A window starts on a person's turn where it has one,
    so no reply is split between two."""
    _validate(chat_id)
    db = DB(workspace)
    idx = sorted(int(k.rsplit("/", 1)[1]) for k in await db.keys(glob=f"chat/{chat_id}/[0-9]*"))
    want = [i for i in idx if before is None or i < before][-last:]
    got = list(zip(want, await asyncio.gather(*[db.get(f"chat/{chat_id}/{i:06d}") for i in want])))
    if want and want[0] != idx[0]:
        got = got[next((n for n, (_, m) in enumerate(got) if m and _is_plain_user(m)), 0):]
    return [m for _, m in got if m is not None], (got[0][0] if got else 0), (idx[-1] + 1 if idx else 0)


async def append_messages(workspace, chat_id, messages, start_idx, *, create=True):
    """Append *messages* starting at turn index *start_idx*; returns how many
    landed.

    `create=True` refuses to overwrite an existing turn. A slot that is already
    taken means this caller's idea of the next index is stale — someone else
    wrote the chat — and overwriting is how turns were lost before; failing is
    how the caller finds out in time to re-read.

    Sequential rather than gathered: `asyncio.gather` propagates the first
    failure while its siblings keep writing, so the count would be a guess. Any
    exception carries `written` — cancellation included, since the caller still
    has to know which slots are spent."""
    _validate(chat_id)
    if not messages:
        return 0
    db = DB(workspace)
    written = 0
    for i, msg in enumerate(messages):
        try:
            await db.put(f"chat/{chat_id}/{(start_idx + i):06d}", msg, create=create)
        except BaseException as e:
            e.written = written
            raise
        written += 1
    return written


async def get_compaction(workspace, chat_id):
    """The chat's compaction marker `{summary, first_kept, cleared}`, or None. Raw turns
    stay on disk; this marker projects the model's context over them."""
    _validate(chat_id)
    return await DB(workspace).get(f"chat/{chat_id}/compaction")


async def put_compaction(workspace, chat_id, data):
    _validate(chat_id)
    await DB(workspace).put(f"chat/{chat_id}/compaction", data)


def _is_plain_user(msg):
    """A real user turn — not harness scaffolding and not a tool-result batch."""
    if msg.get("role") != "user" or msg.get("internal"):
        return False
    c = msg.get("content")
    if isinstance(c, list):
        return not all(isinstance(b, dict) and b.get("type") == "tool_result" for b in c)
    return True


# What the harness adds to what was typed (`_ingest`, `_with_mention`, `_with_selection`, `_with_line`): an
# attached file's name with its contents after it, and a line each for an @-mention, a selection, an open app and
# a team chat's author; the design a chat works on (design.run.design_now), and what a first task fetched before it
# could start (harness.main._first_task_context, design.run.design_preload).
MOVED = "[Moved from another assistant:"   # opens a chat brought from one (import_chats): where it was held, and when
GIVEN = ("[The design this chat is working on", "[Your memory of this person", "[This workspace's top level", MOVED,
         "[The Design skills for this request")   # context the harness gives a turn: not what the person said
_ATTACHED, _LINES = ("[Attached: ", "[The user attached "), ("[Using: ", "[Selected in ", "[Open beside the chat: ", "[From: ", *GIVEN)
_MENTION = re.compile(r"(?:(?:\n\n)?\[(?:Using|From): [^\n]*\])+\Z")   # on a turn sent as a string


def user_text(msg):
    """What the person typed in a user turn, without what the harness added to it."""
    c = msg.get("content")
    if isinstance(c, list):
        typed = []
        for b in c:
            t = b.get("text", "") if isinstance(b, dict) and b.get("type") == "text" else None
            if t is None or t.startswith(_LINES): continue
            if t.startswith(_ATTACHED): break   # files come after the text, each with its contents
            typed.append(t)
        c = "".join(typed)
    return _MENTION.sub("", c) if isinstance(c, str) else ""


def _signed(content, by):
    """A team chat's turn with who wrote it, one line the model reads (the chat shows a face)."""
    line = f"[From: {by['name']}]"
    if isinstance(content, list):
        return [*content, {"type": "text", "text": line}]
    return f"{content}\n\n{line}" if content else line


_FROM = re.compile(r"(?:\A|\n\n)\[From: ([^\n]*)\]\Z")


def _unsigned(content):
    """A team turn and the name `_signed` put after it, apart: (content, name), the name None when it has none."""
    if isinstance(content, list) and content and isinstance(content[-1], dict) and (f := _FROM.search(content[-1].get("text", ""))):
        return content[:-1], f[1]
    if isinstance(content, str) and (f := _FROM.search(content)):
        return content[:f.start()], f[1]
    return content, None


def _led(msg):
    """A person's turn as the model reads it: who wrote it, and what it answers, before what they wrote. A name
    after each turn reads as the next one's when several are joined."""
    content, name = _unsigned(msg.get("content"))
    if name is None:
        return msg
    head = f"[From: {name}]"
    if q := msg.get("reply"):
        head += f'\n[Replying to {q.get("name") or "your message"}: "{q.get("text", "")}"]'
    return {**msg, "content": f"{head}\n{content}" if isinstance(content, str) else [{"type": "text", "text": head}, *content]}


def _joined(messages):
    """People in a team chat write several turns in a row: a provider is given them as one, each led by who wrote it."""
    blocks = lambda c: c if isinstance(c, list) else [{"type": "text", "text": c}]
    out = []
    for m in messages:
        if not _is_plain_user(m):
            out.append(m)
        elif out and _is_plain_user(out[-1]):
            out[-1] = {**out[-1], "content": [*blocks(out[-1]["content"]), *blocks(_led(m)["content"])]}
        else:
            out.append(_led(m))
    return out


def _stamp(msg, by, typed=True):
    """A team chat's turn: who wrote it, its own id (what a reaction, an edit or a reply names), when, and the message
    it answers. An approval is no one's typing: it takes a fresh id and no reply."""
    return {**msg, "by": by["id"], "id": (typed and by.get("turn")) or secrets.token_hex(6),
            "at": datetime.now(timezone.utc).isoformat(), **({"reply": by["reply"]} if typed and by.get("reply") else {})}


QUOTE_REACH = 400   # turns looked back for the message a reply names: a run's tool turns count too


async def quote(workspace, chat_id, key):
    """What a reply quotes, read from the chat as saved, never from the sender's tab: whose message and how it
    begins. `<id>.re` is the agent's answer to message `<id>`, as the chat names it. None when it is not there."""
    _validate(chat_id)
    db, mid = DB(workspace), key.removesuffix(".re")
    idx = sorted((int(k.rsplit("/", 1)[1]) for k in await db.keys(glob=f"chat/{chat_id}/[0-9]*")), reverse=True)[:QUOTE_REACH]
    answer = None   # walking back: the agent's first words after `mid`
    for n in range(0, len(idx), 40):
        for m in await asyncio.gather(*[db.get(f"chat/{chat_id}/{i:06d}") for i in idx[n:n + 40]]):
            if not m:
                continue
            if m.get("id") == mid:
                if m.get("deleted"):
                    return None
                if key.endswith(".re"):
                    return {"id": key, "text": answer} if answer else None
                text = user_text(m) or next((a.get("name", "") for a in m.get("attachments") or ()), "")
                return {"id": key, "by": m.get("by"), "name": _unsigned(m.get("content"))[1], "text": _first_line(text, 100)}
            c = m.get("content")
            if m.get("role") == "assistant" and (said := c if isinstance(c, str) else next(
                    (b["text"] for b in c or () if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip()), "")):
                answer = _first_line(said, 100)
            elif _is_plain_user(m):
                answer = None
    return None


def _to_team(incoming, by):
    """A message to the team alone as a turn. Its files go as where they are kept, which the model can open."""
    content = incoming.get("content") or ""
    if isinstance(content, list):
        content = [b if b.get("type") == "text" else {"type": "text", "text": f"[Attached: {b.get('image') or b.get('file')}]"}
                   for b in content if isinstance(b, dict)]
    return _stamp({"role": "user", "content": _signed(content, by),
                   **({"attachments": incoming["attachments"]} if incoming.get("attachments") else {})}, by)


async def _change(db, key, fn, default):
    """Read, change, write: done again on the newer value when someone else wrote first. Returns (was, now)."""
    for attempt in range(8):
        was, gen = await db.get_gen(key, default)
        now = fn(was)
        try:
            await db.put(key, now, **({"gen": gen} if gen else {"create": True}))
            return was, now
        except Conflict:
            if attempt == 7: raise


async def _append(workspace, chat_id, messages):
    """Turns added after whatever is there now: two people writing at once each get their own."""
    for attempt in range(5):
        try:
            return await append_messages(workspace, chat_id, messages, await turn_end(workspace, chat_id))
        except Conflict as e:
            messages = messages[e.written:]
            if attempt == 4: raise


async def post(workspace, chat_id, incoming, by):
    """A message to the team alone, with no run: the next turn that asks the agent reads it."""
    msg = _to_team(incoming, by)
    await flush_held(workspace, chat_id)
    await _append(workspace, chat_id, [msg])
    await asyncio.gather(touch_meta(workspace, chat_id, msg["content"], by.get("mentions")), typed(workspace, chat_id, by["id"]))


async def held(workspace, chat_id):
    return await DB(workspace).get(f"chat/{chat_id}/held") or []


async def hold(workspace, chat_id, incoming, by):
    """A message to the team while a run has the chat: kept beside it, read by everyone with the chat, and saved
    into it when the run ends. Written between the run's own turns it would split a tool call from its result."""
    msg = _to_team(incoming, by)
    await _change(DB(workspace), f"chat/{chat_id}/held", lambda waiting: [*waiting, msg], [])
    await asyncio.gather(touch_meta(workspace, chat_id, msg["content"], by.get("mentions")), typed(workspace, chat_id, by["id"]))


async def flush_held(workspace, chat_id):
    """What was held saved into the chat after the run, in the order it was sent. One writer takes it, so two
    flushes at once save it once."""
    db, key = DB(workspace), f"chat/{chat_id}/held"
    if await db.get(key):   # most often nothing is held: one read
        waiting, _ = await _change(db, key, lambda _: [], [])
        if waiting:
            await _append(workspace, chat_id, waiting)


# ---- A team chat's live side: reactions and the last edit (`live`), who is typing, what each member has read ----

async def get_live(workspace, chat_id):
    return await DB(workspace).get(f"chat/{chat_id}/live") or {}


async def react(workspace, chat_id, mid, emoji, me):
    """Your reaction to a message, put on or taken off. Returns every message's reactions."""
    def toggle(live):
        on = dict(live.get("reactions", {}).get(mid, {}))
        who = on.get(emoji, [])
        on[emoji] = [p for p in who if p != me] if me in who else [*who, me]
        return {**live, "reactions": {**live.get("reactions", {}), mid: {e: ps for e, ps in on.items() if ps}}}
    _, live = await _change(DB(workspace), f"chat/{chat_id}/live", toggle, {})
    return live["reactions"]


EDITS = 50   # the latest edits `live` carries to chats already showing the old text; a chat opened reads its turns


async def rewrite(workspace, chat_id, mid, by, text=None):
    """A member's own message said again (`text`), or taken back. The model reads it as it now is from the next
    run; the others' chats patch it from `live`. Returns the message as it was, None when it is not theirs."""
    db, now = DB(workspace), datetime.now(timezone.utc).isoformat()
    for key in sorted(await db.keys(glob=f"chat/{chat_id}/[0-9]*"), reverse=True):   # newest first: what is edited is recent
        if (msg := await db.get(key)) is None or msg.get("id") != mid:
            continue
        if msg.get("by") != by["id"]:
            return None
        was, c = msg, msg.get("content")
        if text is None:
            msg, change = {**{k: v for k, v in msg.items() if k not in ("attachments", "reply")}, "content": _signed("(deleted)", by), "deleted": now}, {"deleted": now}
        else:   # its files stay
            kept = [b for b in c if not (b.get("type") == "text" and not b.get("text", "").startswith(_ATTACHED))] if isinstance(c, list) else []
            msg, change = {**msg, "content": _signed([{"type": "text", "text": text}, *kept] if kept else text, by), "edited": now}, {"content": text, "edited": now}
        await db.put(key, msg)
        await _change(db, f"chat/{chat_id}/live", lambda live: {**live, "edits": dict(
            [*((k, v) for k, v in live.get("edits", {}).items() if k != mid), (mid, change)][-EDITS:])}, {})
        return was
    return None


TYPING = 6   # seconds a keystroke's ping says someone is typing


async def typing(workspace, chat_id, me=None):
    """Who is typing in a team chat. With `me`, a ping from their keystrokes; without, the ones still fresh."""
    db, now = DB(workspace), time.time()
    fresh = {k: v for k, v in (await db.get(f"chat/{chat_id}/typing") or {}).items() if now - v < TYPING}
    if me:
        await db.put(f"chat/{chat_id}/typing", {**fresh, me: now})
    return fresh


async def typed(workspace, chat_id, me):
    """Their message is in: they are no longer typing."""
    db, key = DB(workspace), f"chat/{chat_id}/typing"
    if me in (now := await db.get(key) or {}):
        await db.put(key, {k: v for k, v in now.items() if k != me})


async def seen(workspace):
    """{team chat: when its member last read it}, kept in their own store."""
    return await DB(workspace).get("chat-seen") or {}


async def see(workspace, chat_id, updated):
    """A member has read a team chat to now."""
    if (was := await seen(workspace)).get(chat_id, "") < updated:
        await DB(workspace).put("chat-seen", {**was, chat_id: datetime.now(timezone.utc).isoformat()})


async def seen_reply(workspace, chat_id, me):
    """The reply its asker had not seen (the run record's `unseen`) is seen by *me*, if they asked. A record a run
    wrote meanwhile is that run's, and stays as it is."""
    _validate(chat_id)
    db, key = DB(workspace), f"chat/{chat_id}/run"
    row, gen = await db.get_gen(key)
    if not row or not row.get("unseen") or (is_team(chat_id) and row.get("user") != me):
        return
    row = {k: v for k, v in row.items() if k != "unseen"}
    try: await db.put(key, row, meta=row, gen=gen)
    except Conflict: pass


async def truncate_last_exchange(workspace, chat_id, expect=None, keep=False, alone=False):
    """Drop the last user turn and everything after it — with `keep`, only what came after
    it. Returns that turn, or None when there is none, it is not `expect` (the sha256 of
    what was typed in it), or with `alone` something came after it.

    `keep` is a replay: `/chat` with `regenerate` or `retry` runs the saved turn again
    rather than a copy of it. `alone` is Stop taking a prompt back, which must not take
    a reply or a tool call with it. Only the tail is deleted. Nothing before it is
    rewritten and nothing renumbers, since `Session.open` appends at `turn_end`, past
    whatever is left. The cut lands on a plain user turn, so no `tool_result` is orphaned."""
    _validate(chat_id)
    db = DB(workspace)
    turns = [(k, m) async for k, m in db.items(glob=f"chat/{chat_id}/[0-9]*")]
    cut = next((i for i in range(len(turns) - 1, -1, -1) if _is_plain_user(turns[i][1])), None)
    if cut is None or (alone and cut < len(turns) - 1):
        return None
    turn = turns[cut][1]
    if expect is not None and hashlib.sha256(user_text(turn).encode("utf-8")).hexdigest() != expect:
        return None
    # The turns read, not a fresh listing: nothing this did not see is deleted.
    await asyncio.gather(*(db.delete(k) for k, _ in turns[cut + int(keep):]))
    # `first_kept` and `cleared` index the message list. Session clamps on load,
    # but the marker on disk must shrink too: a stale value past the cut would
    # re-clamp past the turn sent after it (or the one kept to run again) and
    # silently hide it from the model's context on the following run.
    at = len(normalize([m for _, m in turns[:cut]]))
    marker = await get_compaction(workspace, chat_id)
    keys = ("first_kept", "cleared")
    if marker and any(int(marker.get(k, 0)) > at for k in keys):
        await put_compaction(workspace, chat_id, {**marker, **{k: min(int(marker.get(k, 0)), at) for k in keys}})
    return turn


async def delete_chat(workspace, chat_id):
    """Delete the chat — index and all turns in one subtree wipe."""
    _validate(chat_id)
    await DB(workspace).delete(f"chat/{chat_id}/")


# ---- Session ----

def _ephemeralize(messages):
    """Strip any persisted `cache_control` markers from history. The provider
    re-applies cache breakpoints fresh each turn (system + last tool + last
    user message); persisted markers would risk exceeding Anthropic's 4-
    breakpoint cap."""
    for msg in messages:
        c = msg.get("content")
        if isinstance(c, list):
            for b in c:
                if isinstance(b, dict):
                    b.pop("cache_control", None)
    return messages


class Session:
    """The working message list plus its persistence. The loop appends to
    `.messages` and calls `.checkpoint()` whenever the list is consistent (a
    complete turn or tool-result batch) and `.rollback()` after an error that
    may have left a half-written turn. An anonymous request — no chat_id or no
    signed-in user — gets a pure in-memory session: checkpoint/rollback are
    no-ops and nothing touches disk.

    `add_user` is itself a checkpoint: the person's turn is on disk when it
    returns, so `rollback()` can only drop the assistant tail. Custom loops
    (`.loop(fn)`) get this for free, and inherit the same contract."""

    @classmethod
    async def open(cls, context):
        persist = bool(context.chat_id and context.user)
        if not persist:
            return cls(context.workspace, None, [])
        # Append-only: the normalized list can be shorter than disk, so writes
        # go past every existing slot rather than over one — the answer to calls
        # a killed run left open among them, written with the run's first turn.
        turns = await _turns(context.workspace, context.chat_id)
        answer = _answered(turns)
        messages = _ephemeralize(normalize(turns + answer))
        marker = await get_compaction(context.workspace, context.chat_id) or {}
        session = cls(context.workspace, context.chat_id, messages,
                      summary=marker.get("summary"), first_kept=int(marker.get("first_kept", 0)),
                      cleared=int(marker.get("cleared", 0)),
                      next_idx=await turn_end(context.workspace, context.chat_id),
                      replay=bool(getattr(context, "replay", False)), by=getattr(context, "by", None),
                      routine=getattr(context, "routine", None))
        session._saved -= len(answer)
        return session

    def __init__(self, workspace, chat_id, messages, summary=None, first_kept=0, next_idx=None, cleared=0,
                 replay=False, by=None, routine=None):
        self.workspace, self.chat_id, self.messages = workspace, chat_id, messages
        self.by = by   # a team chat's: who writes the turns added here
        self.routine = routine   # a routine's run: its first turn says so
        self.replay = replay   # `regenerate` / `retry`: the person's turn is the last one saved, and runs again
        self.summary, self.first_kept = summary, min(first_kept, len(messages))
        self.cleared = min(cleared, len(messages))
        # Two counters, deliberately: `_saved` indexes `.messages`, `_next_idx`
        # names the next turn file. They diverge whenever normalization dropped a
        # turn the files still hold, so never re-derive either from the other —
        # a turn missing from the list does not free the slot it owns on disk.
        self._saved = len(messages)
        self._next_idx = len(messages) if next_idx is None else next_idx

    def context(self):
        """The model's view: the summary (once compacted) standing in for the folded
        prefix, tool results and long arguments before `cleared` stubbed, a tool's newest
        pictures and only as many pictures as fit one request, the rest verbatim."""
        from .harness.compact import prefix, clear, recent
        k = max(self.first_kept, self.cleared)
        view = recent([*(prefix(self.summary) if self.summary is not None else []),
                       *clear(self.messages[self.first_kept:k]), *self.messages[k:]])
        return _joined(view) if is_team(self.chat_id) else view

    async def clear(self, keep, enough):
        """Stub tool results older than the recent `keep` tokens — the cheap tier.
        False when that frees under `enough`, so the caller summarizes instead."""
        from .harness.compact import clear_to
        cut, freed = clear_to(self.messages[self.first_kept:], max(self.cleared - self.first_kept, 0), keep)
        if freed < enough: return False
        self.cleared = self.first_kept + cut
        await self._mark()
        return True

    async def compact(self, provider, keep=20_000, max_tokens=8_192, request=None):
        """Fold the projected context into a summary marker — raw turns on disk
        are never touched, so the full transcript survives for the UI."""
        from .harness.compact import compact
        result = await compact(provider, self.context(), keep, max_tokens, request)
        self.summary = result[0]["content"]
        self.first_kept = len(self.messages) - (len(result) - 2)
        await self._mark()

    async def _mark(self):
        if self.chat_id:
            await put_compaction(self.workspace, self.chat_id,
                                 {"summary": self.summary, "first_kept": self.first_kept, "cleared": self.cleared})

    async def add_user(self, content, *, attachments=None, internal=False, selection=None, connectors=None,
                       approvals=(), declined=()):
        """`internal` marks a turn the person did not type — a confirm card's approval or "Not now",
        which it also keeps, so the card reads its state after a reload. The model reads it, the chat
        never shows it, and it never becomes the chat's title.

        The turn is durable when this returns. It used to reach disk only at the
        first checkpoint, after the first tool batch, so a run that died before
        then lost what the person typed. Shielded because this runs outside the loop's
        try, where a disconnect cancels at the nearest await.

        On a replay it adds nothing: the turn is already the last one saved, so a custom
        loop that always calls this needs no special case."""
        if self.replay:
            self.replay = False
            return
        internal = internal or bool(approvals or declined)
        msg = {"role": "user", "content": _signed(content, self.by) if self.by and not internal else content}
        if self.by:
            msg = _stamp(msg, self.by, not internal)
        if internal:
            msg["internal"] = True
        if approvals:
            msg["approvals"] = list(approvals)
        if declined:
            msg["declined"] = list(declined)
        if attachments:
            msg["attachments"] = attachments
        if selection:   # the chat shows it as a chip
            msg["selection"] = selection
        if connectors:   # @-mentioned: a replay loads them up front, as this turn did
            msg["connectors"] = list(connectors)
        if self.routine and not internal:
            msg["routine"] = self.routine
        self.messages.append(msg)
        # Before the meta touch: a turn with no index is recoverable (the next
        # touch_meta fills the title, add_cost and the chat-list self-heal both
        # write one), an index with no turn is the loss we are closing.
        await asyncio.shield(self.checkpoint())
        if self.chat_id and not internal:
            try:
                await touch_meta(self.workspace, self.chat_id, msg["content"], (self.by or {}).get("mentions"))
                if self.by: await typed(self.workspace, self.chat_id, self.by["id"])
            except Exception as e: print(f"[WARN] meta touch failed: {e}")

    async def checkpoint(self):
        """Flush the unsaved tail of `.messages` to disk."""
        if not self.chat_id:
            self._saved = len(self.messages)
            return
        pending = self.messages[self._saved:]
        if not pending:
            return
        try:
            n = await append_messages(self.workspace, self.chat_id, pending, self._next_idx)
        except BaseException as e:
            # Bank whatever landed, on any failure including cancellation, so a
            # later write does not re-use a spent slot. A Conflict means another
            # writer owns the chat — loud, because silent overwriting is the bug
            # this replaces.
            n = getattr(e, "written", 0)
            self._saved += n
            self._next_idx += n
            if isinstance(e, Conflict):
                log("error", chat_id=self.chat_id, kind="turn_conflict",
                    key=e.key, written=n, next_idx=self._next_idx)
            raise
        self._saved += n
        self._next_idx += n

    def rollback(self):
        """Drop any tail not yet flushed by `checkpoint()`."""
        del self.messages[self._saved:]


# ---- Share tokens (RFC003) ----

async def find_share(workspace, token):
    """The share row, audience unchecked — callers gate with `share_allows` so
    'no such share' stays distinguishable from 'not yours to see'."""
    return await DB(workspace).get(f"share/{token}")


def share_allows(row, requester):
    aud = (row or {}).get("audience", "public")
    if aud == "public":
        return True
    return aud.startswith("org:") and getattr(requester, "org_id", None) == aud[4:]


async def resolve(workspace, token, requester=None):
    row = await find_share(workspace, token)
    return row if row and share_allows(row, requester) else None


# ---- Workspaces registry + ACL (docs/workspaces.md) ----
#
# Org-level rows under the `.org` slot — OUTSIDE every workspace root, so
# they are never bind-mounted into a sandbox and unreachable by path tools:
#     workspaces/{ws_id}            — team registry {id, name, type, created_by, created_at}
#     members/{ws_id}/{user_id}     — ACL row {role, added_by, added_at}
# Personal workspaces (`u-{user_id}`) have no rows: owner-only by construction,
# and org admins get lifecycle (list/delete), never content.

def org_of(user):
    """Org segment for a User — mirrors workspace() subject derivation."""
    return getattr(user, "org_id", None) or user.id


def org_db(org, volume, base):
    """DB over the org-level `.org` tree (registry + ACL)."""
    return DB(workspace(org, volume, base=base, slot=".org"))


async def create_team_ws(orgdb, name, creator_id, icon=None):
    ws_id = f"t-{secrets.token_urlsafe(8)}"   # urlsafe alphabet ⊂ [A-Za-z0-9_-]
    now = datetime.now(timezone.utc).isoformat()
    row = {"id": ws_id, "name": name, "type": "team",
           "created_by": creator_id, "created_at": now}
    if icon: row["icon"] = icon
    member = {"role": "owner", "added_by": creator_id, "added_at": now}
    # Rows are flat str:str so they ride object-store custom-meta (O(1) scan).
    await orgdb.put(f"workspaces/{ws_id}", row, meta=row)
    await orgdb.put(f"members/{ws_id}/{creator_id}", member, meta=member)
    return row


async def resolve_role(user, ws_id, orgdb):
    """`user`'s role in `ws_id`, or None (no access — callers 404, not 403).

    Personal: owner-only; even org admins get None (lifecycle-only access to
    other people's personal workspaces goes through the explicit lifecycle
    endpoints, never through content routes). Team: the member row wins;
    org admins hold implicit `admin` on any registered team workspace; a
    `builtin: org` registry row (the org's default General workspace) makes
    every org member an editor without per-user rows."""
    if ws_id == f"u-{user.id}":
        return "owner"
    if not ws_id.startswith("t-"):
        return None
    reg = await orgdb.get(f"workspaces/{ws_id}")
    if reg and reg.get("builtin") == "org":
        # Builtin (General): everyone in the org is a member by default; the
        # only member row honored is an `excluded` marker (org admins may
        # remove people). Role rows are otherwise ignored — a stray row could
        # downgrade an org admin. Admins are immune to exclusion.
        if getattr(user, "org_role", None) == "admin":
            return "admin"
        if not getattr(user, "org_id", None):
            return None
        row = await orgdb.get(f"members/{ws_id}/{user.id}")
        if row and row.get("role") == "excluded":
            return None
        return "editor"
    row = await orgdb.get(f"members/{ws_id}/{user.id}")
    if row:
        return row.get("role")
    if reg and getattr(user, "org_role", None) == "admin":
        return "admin"
    return None


async def member_of(orgdb, user_id):
    """Team workspace ids `user_id` belongs to — one glob LIST round-trip."""
    return [k.split("/")[1] async for k, _ in orgdb.scan(glob=f"members/*/{user_id}")]


async def wipe_workspace(org, ws_id, volume, base):
    """Delete a workspace's file tree and object-store subtree, then its
    registry + ACL rows. Trusted-code only — authorization happens in the
    router. Idempotent: missing trees are fine. Deriving the root through
    workspace() revalidates org and ws_id before anything is destroyed."""
    root = Path(workspace(org, volume, base=base, ws=ws_id).root)
    if root.exists():
        await asyncio.to_thread(shutil.rmtree, root, True)
    # Prod files ride gcsfuse but DB objects are written via the GCS API —
    # sweep the object-store prefix too so no .json rows survive the rmtree.
    await _store(f"{str(base).rstrip('/')}/{org}").remove_prefix(f"ws/{ws_id}/")
    orgdb = org_db(org, volume, base)
    await orgdb.delete(f"workspaces/{ws_id}")
    await orgdb.delete(f"members/{ws_id}/")


_provisioned = set()
_provision_lock = None


async def ensure_general(user, volume, base):
    """Provision the builtin General registry row on an org's first touch.
    A tombstone row (admin deleted General — permanent) blocks re-creation.
    Data migration is operator-run via the CLI, never in-request; solo
    accounts need nothing — their personal workspace IS the account root."""
    global _provision_lock
    if not getattr(user, "org_id", None):
        return
    org = org_of(user)
    if org in _provisioned:
        return
    if _provision_lock is None:
        _provision_lock = asyncio.Lock()
    async with _provision_lock:
        if org not in _provisioned:
            orgdb = org_db(org, volume, base)
            if await orgdb.get("workspaces/t-shared") is None:
                row = {"id": "t-shared", "name": "General", "type": "team", "builtin": "org",
                       "created_by": "cycls", "created_at": datetime.now(timezone.utc).isoformat()}
                await orgdb.put("workspaces/t-shared", row, meta=row)
            _provisioned.add(org)


# ---- Agent KV (LLM-facing tool) ----
#
# A key under `apps/` addresses the workspace's app data; anything else is the
# agent's own memory. `u` is reserved under a slug — see docs/notes/apps.md.

APPS_SLOT, APPS_ROOT, USER_MARK = ".apps", "apps/", "u"


def actor_of(subject):
    """The person in a `{org}:{user}` subject — the org itself on a solo account."""
    org, _, user = subject.partition(":")
    return user or org


def apps_db(ws):
    """One shelf per workspace, not per person: target the org so `workspace()` adds no user."""
    return DB(workspace(ws.subject.partition(":")[0], ws.volume, base=ws.base, slot=APPS_SLOT, ws=ws.ws))


def app_shelf(slug, key="", *, user=None, everyone=False):
    """Store key for app data — the workspace's shelf, one member's, or the whole `u/` subtree."""
    if not slug or slug in (".", "..") or "/" in slug:
        raise ValueError(f"invalid app: {slug!r}")
    if key: _validate_db_key(key)
    if everyone: return f"{slug}/{USER_MARK}/{key}"
    if user:
        if "/" in user or user in (".", ".."): raise ValueError(f"invalid member: {user!r}")
        return f"{slug}/{USER_MARK}/{user}/{key}"
    if key.split("/")[0] == USER_MARK:
        raise ValueError(f"{USER_MARK!r} is reserved: a member's own app data is not reachable here")
    return f"{slug}/{key}"


def _validate_db_key(key):
    """Allow trailing slash (= subtree marker for delete); reject empty,
    leading '/', '..' segments, and empty middle segments."""
    if not key: raise ValueError("key required")
    parts = key.split("/")
    if key.startswith("/") or ".." in parts or "" in parts[:-1]:
        raise ValueError(f"invalid key: {key!r}")


def memory_db(ws):
    """The person's own `database` store in this workspace — no teammate or app reads it."""
    return DB(workspace(ws.subject, ws.volume, base=ws.base, slot=".database", ws=ws.ws))


def settings_db(ws):
    """The person's own settings, the same in every workspace. Preferences, not secrets: plain, no key needed."""
    return DB(workspace(ws.subject, ws.volume, base=ws.base, slot=".settings"))


def _route(ws, key, *, prefix=False):
    """(db, store key). `apps/<slug>/…` is the workspace's app shelf; anything else the agent's own."""
    if key.startswith(APPS_ROOT):
        slug, _, rest = key[len(APPS_ROOT):].partition("/")
        if not rest.strip("/") and not prefix:
            raise ValueError(f"app key needs apps/<slug>/<key>: {key!r}")
        return apps_db(ws), app_shelf(slug, rest)
    if not prefix: _validate_db_key(key)
    return memory_db(ws), key


async def _may_write_app(ws, user, key):
    """The /apps route's rule, for the tool too: an app whose app.json says `write: admin` takes
    shared writes from its workspace's owners and admins only. Personal workspaces are yours."""
    if not key.startswith(APPS_ROOT) or not ws.ws or ws.ws.startswith("u-"):
        return
    slug = key[len(APPS_ROOT):].partition("/")[0]
    try: manifest = json.loads((Path(ws.root) / "apps" / slug / "app.json").read_text())
    except Exception: manifest = {}
    if not isinstance(manifest, dict) or manifest.get("write") != "admin":
        return
    role = user and await resolve_role(user, ws.ws, org_db(org_of(user), ws.volume, ws.base))
    if role not in ("owner", "admin"):
        raise ValueError(f"only workspace admins can write {slug}'s shared data")


# What the agent last read of each app key, per conversation. A put on an app's data is checked against it,
# so the agent can neither write over a change someone made in the app since it read the value, nor write a
# value it never read (from memory) over one that is there: either way it is told to read it again.
# Bounded; a forgotten entry costs one more `get`.
_READ, _READ_MAX = {}, 5000


def _read_key(ws, chat, key):
    return (str(getattr(ws, "root", "")), chat or "", key)


def _saw(ws, chat, key, version):
    k = _read_key(ws, chat, key)
    _READ.pop(k, None)
    if version is not None:
        _READ[k] = version
    while len(_READ) > _READ_MAX:
        _READ.pop(next(iter(_READ)))


_UNREAD = ("Error: {key!r} holds data you have not read in this conversation. Nothing was {done}. `get` it, "
           "change what you got, and put that back — never write an app's data from memory.")
_MOVED = ("Error: {key!r} changed since you read it — someone edited it in the app. Nothing was {done}. `get` it "
          "again and apply your change to what is there now, keeping what they did.")


def _app_changed(key, said, version, deleted=False):
    """An app's data the agent just changed: the model reads `said`, and an app open on it hears at
    once (the `app_data` event) and reads it again — before, it showed what it had loaded until it was
    reopened. `version` is the row's new one, so the app's own change check does not count it twice;
    a whole subtree (`apps/x/` or `apps/x/a/`) names no one key, so the app reads everything again."""
    if not key.startswith(APPS_ROOT):
        return said
    slug, _, rest = key[len(APPS_ROOT):].partition("/")
    whole = not rest or rest.endswith("/")
    return {"_model": said, "_ui": {"type": "ui", "action": "app_data", "slug": slug,
                                    **({} if whole else {"key": rest, "version": version}),
                                    **({"deleted": True} if deleted and not whole else {})}}


def app_stamp(ws, agent=None):
    """Who wrote an app's row and when, kept with the row as its metadata: the person, and the agent's name when
    it wrote for them. The value stays exactly what was written; an open app reads this beside it (`cycls.who`)."""
    return {"by": actor_of(ws.subject), "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **({"agent": str(agent)[:80]} if agent else {})}


def _agent_name():
    from . import activity   # activity imports this module
    return activity.ORIGIN.get().get("agent") or "agent"


async def _app_noted(ws, key, chat):
    """The agent changed an app's data: the team's record of it (activity.app_data). Never fails the change."""
    from . import activity
    try: await activity.app_data(ws, key[len(APPS_ROOT):].partition("/")[0], agent=_agent_name(), chat=chat)
    except Exception as e: log("warn", chat_id=chat, message=f"app change not recorded: {type(e).__name__}: {e}")


def _value(v):
    """A list or object some models send as a JSON string ('[{"id": 1}]'; seen 2026-11-11, and the app it was for
    got text where it wanted a list and stopped) -> the list or object itself. Any other string stays a string."""
    if isinstance(v, str) and v.strip()[:1] in ("[", "{"):
        try: got = json.loads(v)
        except ValueError: return v
        if isinstance(got, (list, dict)): return got
    return v


def _out(v):
    """A value as the model reads it: Arabic as Arabic, where `\\u0634` escapes cost it 3-5x the tokens. A value
    holding half a surrogate pair (an app that cut an emoji in two) stays escaped: the model's request could
    not be encoded with it, and the chat would fail on every turn after."""
    s = json.dumps(v, ensure_ascii=False)
    try:
        s.encode("utf-8")
        return s
    except UnicodeEncodeError:
        return json.dumps(v)


def _whole_app(key):
    """`apps/<slug>/` — an app's whole shelf, which holds its members' own rows too."""
    return key.startswith(APPS_ROOT) and key.endswith("/") and key[len(APPS_ROOT):-1].count("/") == 0


_WHOLE_APP = ("Error: an app's whole data can't be deleted at once, since it holds its members' own rows too. "
              "Delete its keys one at a time, or a group of them with apps/<slug>/<group>/: both go to the trash.")


def db_refusal(inp, ws):
    """What `_exec_database` would refuse a write with before touching anything, or None. The tool's dispatch
    asks it first, so the person is never shown an approval card for a call that cannot run."""
    cmd, key = inp.get("command"), inp.get("key")
    if cmd not in ("put", "delete"):
        return None
    key = "" if key is None else str(key)
    if cmd == "delete" and _whole_app(key):
        return _WHOLE_APP
    try:
        _route(ws, key)
    except ValueError as e:
        return f"Error: {e}"
    return None


async def _exec_database(inp, ws, user=None, chat=None):
    """All returns are strings — Anthropic tool_result.content accepts
    str or content-blocks (each with a `type`); raw dicts/lists from JSON
    values would 400. JSON-encode the data ones. `chat` keys what the agent
    has read of an app's data, which its writes are checked against."""
    inp = {k: v for k, v in (inp or {}).items() if v is not None}   # some models send a field they leave out as null
    cmd, key = inp.get("command"), str(inp.get("key", ""))
    try:
        app_key = key.startswith(APPS_ROOT) and not key.endswith("/")
        if cmd == "get":
            db, k = _route(ws, key)
            if not app_key:
                v = await db.get(k)
            else:
                v, version = await db.get_gen(k)
                _saw(ws, chat, key, version)   # "" when absent: a put may then create it
            return _out(v) if v is not None else f"Key {key!r} not found"
        if cmd == "put":
            db, k = _route(ws, key)
            await _may_write_app(ws, user, key)
            if not app_key:
                await db.put(k, inp.get("value"))
                return f"Stored {key!r}"
            seen = _READ.get(_read_key(ws, chat, key))
            if seen is None:
                if (await db.get_gen(k))[1]:
                    return _UNREAD.format(key=key, done="written")
                seen = ""
            try:
                version = await db.put(k, _value(inp.get("value")), meta=app_stamp(ws, _agent_name()),
                                       **({"create": True} if seen == "" else {"gen": seen}))
            except Conflict:
                _saw(ws, chat, key, None)
                return _MOVED.format(key=key, done="written")
            _saw(ws, chat, key, version)   # a second put in a row needs no second get
            await _app_noted(ws, key, chat)
            return _app_changed(key, f"Stored {key!r}", version)
        if cmd == "delete":
            if _whole_app(key):
                return _WHOLE_APP
            db, k = _route(ws, key)
            await _may_write_app(ws, user, key)
            rows = None
            if app_key:
                seen, now = _READ.get(_read_key(ws, chat, key)), (await db.get_gen(k))[1]
                if now and seen != now:
                    return (_MOVED if seen else _UNREAD).format(key=key, done="deleted")
                _saw(ws, chat, key, None)
                if (v := await db.get(k)) is not None:   # kept in the trash first, so this delete asks no one (tools.risk)
                    await asyncio.to_thread(trash.trash_row, ws.root, key, v)
            elif key.startswith(APPS_ROOT):   # a group of an app's rows: one trash entry holds them all
                if not (rows := {rk: v async for rk, v in db.items(prefix=k)}):
                    return f"No keys with prefix {key!r}"
                await asyncio.to_thread(trash.trash_row, ws.root, key, {APPS_ROOT + rk: v for rk, v in rows.items()})
            if rows: await asyncio.gather(*(db.delete(rk) for rk in rows))   # only what the trash holds: a row added since stays
            else: await db.delete(k)
            if key.startswith(APPS_ROOT):
                await _app_noted(ws, key, chat)
            said = f" ({len(rows)} rows); they are" if rows else "; it is" if app_key else ""
            return _app_changed(key, f"Deleted {key!r}" + (f"{said} in the trash for 30 days" if said else ""),
                                None, deleted=True)
        if cmd == "scan":
            prefix = str(inp.get("prefix", ""))
            if prefix == APPS_ROOT:
                folder = Path(ws.root) / "apps"
                names = sorted(p.name for p in folder.iterdir()
                               if p.is_dir() and not p.name.startswith(".")) if folder.is_dir() else []
                return (f"Apps in this workspace: {', '.join(names)}. Scan one at a time, with prefix apps/<slug>/."
                        if names else "No apps in this workspace yet.")
            db, p = _route(ws, prefix, prefix=True)
            app = prefix.startswith(APPS_ROOT)
            try: limit = max(1, int(inp.get("limit", 100)))
            except (TypeError, ValueError): return f"Error: limit must be a whole number, got {inp.get('limit')!r}"
            # Versions listed BEFORE the values are read: one older than its value only costs a refused put.
            versions = await db.versions(prefix=p) if app else {}
            # Members' own rows are skipped before the limit counts: counted, they took shared keys' places and
            # those keys went missing from a list that said it was whole.
            pairs = [{"key": APPS_ROOT + k if app else k, "value": v}
                     async for k, v in db.items(prefix=p, limit=limit + 1,
                                                where=(lambda rk: rk.split("/")[1:2] != [USER_MARK]) if app else None)]
            truncated = len(pairs) > limit
            if truncated: pairs = pairs[:limit]
            for x in pairs if app else ():   # only what the model is shown counts as read; the extra row it never saw
                if (v := versions.get(x["key"][len(APPS_ROOT):])) is not None:
                    _saw(ws, chat, x["key"], v)
            if not pairs: return f"No keys with prefix {prefix!r}"
            result = _out(pairs)
            return f"{result}\n[truncated at {limit}; use a narrower prefix or higher limit]" if truncated else result
        return f"Error: unknown command {cmd!r}"
    except ValueError as e:
        return f"Error: {e}"
