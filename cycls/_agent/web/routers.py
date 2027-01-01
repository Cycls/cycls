"""HTTP routers for the agent's state surface — chats, files, share.

Chat metadata + message log and shares live in the workspace DB — see
`cycls._agent.state`. Files stay on the workspace filesystem (POSIX-shaped).
"""
import asyncio, base64, csv, hashlib, io, itertools, json, os, re, secrets, shutil, string, tempfile, time, unicodedata, uuid, zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlsplit, parse_qs
from fastapi import APIRouter, Depends, Request, Response, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse

from cycls._app.db import DB, Conflict, Workspace, workspace
from cycls._agent import catalog, connectors as oauth, credentials, spill, state, trash
from cycls._agent.web import office
from cycls._agent import activity, import_chats, inbox, routines
from cycls._agent.design import refresh as design_refresh
from cycls._agent.logs import log
from cycls._agent.tools import tool_step, detailed, excerpt, pdf, skills
from cycls._agent.connectors import approval_key
from cycls._agent.paths import _safe_filename
from cycls._agent.web.shared import _NO_CACHE, _free_rel, _safe_path, person, resolve_path
from cycls._agent.web.design_routes import _DESIGN_AS, _design_doc, _design_export, _design_response, design_router
from cycls._agent.web.video_routes import _VIDEO_HTML_LIMIT, _composition, _versioned, _video_response, video_router
from cycls._agent.web.office_routes import office_router, office_views

DEFAULT_MAX_UPLOAD_MB = 512   # per-file upload cap when not configured


# The OAuth error codes (RFC 6749 4.1.2.1, 5.2; OpenID Connect) a callback may name to the person, plus our own.
_OAUTH_ERRORS = frozenset({
    "invalid_request", "unauthorized_client", "access_denied", "unsupported_response_type", "invalid_scope", "server_error",
    "temporarily_unavailable", "invalid_client", "invalid_grant", "unsupported_grant_type", "interaction_required",
    "login_required", "consent_required", "account_selection_required", "exchange_failed"})


def _popup(en, ar, script, status_code=200):
    """The connect popup's last page: one line in each language, then the script that tells the page that opened it."""
    return HTMLResponse(f'<body style="font:16px system-ui,sans-serif;text-align:center;padding:3em 1em"><p>{en}</p>'
                        f'<p dir="rtl" lang="ar">{ar}</p><script>{script}</script></body>', status_code=status_code)

def _search_rows(body):
    """Citation rows out of a stored `web_search` tool_result. The tool writes
    its results as JSON, so this reads back exactly what the live stream sent
    as a `sources` event — one format, both paths."""
    if not isinstance(body, str):
        return []
    try:
        data = json.loads(body)
    except Exception:
        return []
    rows = (data or {}).get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("url")]


def _call_window(usage):
    """When a model call began and ended, in epoch ms, as `at` stamps for the parts it wrote: its thinking and text
    from the start, its tool calls at the end. The chat times a stretch of work by them. None for a call saved
    without timing."""
    try:
        end = int(datetime.fromisoformat(usage["at"]).timestamp() * 1000)
        return {"at": end - int(usage.get("ms") or 0)}, {"at": end}
    except (TypeError, KeyError, ValueError):
        return {}, {}


def to_ui_messages(raw):
    """Stored API messages → FE shape `{role, content: str, parts?, attachments?}`.
    Drops harness scaffolding — messages tagged `internal` (compaction summary,
    output-limit resume prompt) and user messages that are purely tool_result —
    and merges consecutive assistant messages: a model turn is several
    assistant/tool-result round-trips on disk but one bubble in the UI, the same
    shape the live stream produces."""
    # tool_use id → its result errored. Lets the FE downgrade failed canvas
    # calls from a file card back to a plain step.
    errored, results = set(), {}   # tool_use id → its stored result, for a connector step's Response
    search_ids = set()   # client-side `web_search` calls, by tool_use id
    # A confirm card's state comes from what followed it: the turn that carried its approval or "Not now",
    # then the same call made again and how it went. Keys are hashed, so only a carded tool's calls are keyed.
    carded = {k.split(":")[0] for m in raw for card in (m.get("cards") or []) if (k := card.get("key"))}
    decided, calls = {}, {}   # key → "approved" | "declined"; key → its calls' ids, in order
    for msg in raw:
        c = msg.get("content")
        for k in msg.get("approvals") or ():
            decided[k] = "approved"
        for k in msg.get("declined") or ():
            decided[k] = "declined"
        if msg.get("role") == "assistant" and isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "web_search":
                    search_ids.add(b.get("id"))
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in carded:
                    calls.setdefault(approval_key(b["name"], b.get("input")), []).append(b.get("id"))
        if msg.get("role") == "user" and isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    body = results[b.get("tool_use_id")] = b.get("content")
                    if b.get("is_error") or (isinstance(body, str) and body.startswith("Error")):
                        errored.add(b.get("tool_use_id"))

    def card_state(card):
        answer = decided.get(card.get("key"))
        if answer != "approved":
            return answer or "waiting"
        ids = calls.get(card.get("key")) or []
        after = ids[ids.index(card["id"]) + 1:] if card.get("id") in ids else ids[1:]
        return ("failed" if after[0] in errored else "done") if after else "approved"

    out = []
    for msg in raw:
        role, c = msg.get("role"), msg.get("content")
        if msg.get("internal"):
            continue
        if role == "user":
            if isinstance(c, list):
                if all(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
                    # The batch itself stays hidden, but a `web_search` result in
                    # it carries the sources the answer cites — attach them to the
                    # assistant turn that ran the search, where the live stream
                    # put them (after the search step, before the answer).
                    if out and out[-1]["role"] == "assistant":
                        kept = [p for p in msg.get("ui") or () if isinstance(p, dict)]   # any tool's sources and files
                        stored = {p.get("id") for p in kept}
                        for b in c:   # a search saved before the batch kept its own
                            if b.get("tool_use_id") not in search_ids or b.get("tool_use_id") in stored or b.get("is_error"):
                                continue
                            if rows := _search_rows(b.get("content")):
                                out[-1]["parts"].append({"type": "sources", "sources": rows, "id": b.get("tool_use_id")})
                        steps = {p.get("id"): p for p in out[-1]["parts"] if p.get("type") == "step"}
                        for p in kept:   # a consult's card is its call's step, finished
                            if p.get("type") == "step" and p.get("id") in steps: steps[p["id"]].update(p)
                            else: out[-1]["parts"].append(p)
                    # A run that ended waiting on the person: the card is stored
                    # on the batch, because `ui` events never reach the
                    # transcript. Without this a reload shows a finished-looking
                    # chat with nothing to approve.
                    if msg.get("cards") and out and out[-1]["role"] == "assistant":
                        held = {card["id"] for card in msg["cards"] if card.get("id")}   # the card stands where its step was
                        out[-1]["parts"] = [p for p in out[-1]["parts"] if not (p.get("type") == "step" and p.get("id") in held)]
                        out[-1]["parts"] += [{"type": "card", "card": card,
                                              **({"state": card_state(card)} if card.get("action") == "confirm" else {})}
                                             for card in msg["cards"]]
                    continue
            elif not isinstance(c, str):
                continue
            ui = {"role": "user", "content": state.user_text(msg)}
            if msg.get("routine"):   # a routine's run began here: the chat shows its line, not the instruction
                ui["routine"] = msg["routine"]
            if msg.get("by"):   # a team chat's: the face beside it, and what a reaction or an edit names
                ui.update({k: msg[k] for k in ("by", "id", "at", "edited", "deleted", "reply") if msg.get(k)})
                if msg.get("deleted"): ui["content"] = ""
            if msg.get("attachments"):
                # with no address: the one it was sent with is the sender's tab's own, gone for anyone else
                ui["attachments"] = [{**a, "url": ""} for a in msg["attachments"]]
            if msg.get("selection"):   # the model read it as a line; the person sees a chip
                ui["selection"] = msg["selection"]
            out.append(ui)
        elif role == "assistant":
            blocks = c if isinstance(c, list) else [{"type": "text", "text": c}] if isinstance(c, str) else []
            parts, texts = [], []
            began, ended = _call_window(msg.get("usage"))
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                t = b.get("type")
                if t == "text":
                    parts.append({"type": "text", "text": b.get("text", ""), **began}); texts.append(b.get("text", ""))
                elif t == "thinking":
                    parts.append({"type": "thinking", "thinking": b.get("thinking", ""), **began})
                elif t == "tool_use":
                    part = {"type": "step", "id": b.get("id"), **tool_step(b.get("name", ""), b.get("input")), **ended}
                    if b.get("id") in errored:
                        part["ok"] = False
                    if detailed(b.get("name", "")):
                        part["args"] = json.dumps(b.get("input") or {}, ensure_ascii=False)
                        if b.get("id") in results:
                            part["result"] = excerpt(results[b["id"]])
                    parts.append(part)
                elif t == "web_search_tool_result":
                    # Anthropic's server-side search stores its rows right here,
                    # so citations survive a reload for free. No snippet in this
                    # shape — the card degrades to domain + title.
                    # An error comes back as a dict, not a list of results.
                    body = b.get("content")
                    rows = [{"title": (r.get("title") or "").strip(), "url": r["url"], "snippet": ""}
                            for r in (body if isinstance(body, list) else [])
                            if isinstance(r, dict) and r.get("type") == "web_search_result" and r.get("url")]
                    if rows:
                        parts.append({"type": "sources", "sources": rows, "id": b.get("tool_use_id")})
                elif t == "server_tool_use":
                    # Server-side tools (web_search etc.) run Anthropic-side. The live
                    # provider stream yields a Step for these at content_block_stop;
                    # mirror it on refetch so search history doesn't vanish on reload.
                    parts.append({"type": "step", "id": b.get("id"), **tool_step(b.get("name", ""), b.get("input"))})
            if out and out[-1]["role"] == "assistant":
                out[-1]["content"] += "".join(texts); out[-1]["parts"] += parts
            else:
                out.append({"role": "assistant", "content": "".join(texts), "parts": parts,
                            **({"id": f"{out[-1]['id']}.re"} if out and out[-1].get("id") else {})})
    for m in out:   # what a tool showed (a chart, a file) appeared when its results came back: as the next call began
        after = None
        for p in reversed(m.get("parts") or []):
            if "at" in p: after = p["at"]
            elif after is not None and p.get("type") in ("chart", "step", "sources", "image"): p["at"] = after
    waiting = []   # a card still waiting when the person typed something else was skipped
    for m in out:
        if m["role"] == "assistant":
            waiting += [p for p in m["parts"] if p.get("type") == "card" and p.get("state") == "waiting"]
        else:
            for p in waiting:
                p["state"] = "skipped"
            waiting = []
    return out


def canvas_files(messages):
    """Workspace files produced by the conversation's successful Canvas calls
    (UI shape from `to_ui_messages`), in order of appearance. These are part
    of a chat's shareable surface, same as its attachments: a shared chat
    serves them, a fork copies them."""
    out = []
    for m in messages:
        for p in (m.get("parts") or []):
            if p.get("type") == "step" and p.get("tool_name") == "Canvas" \
                    and p.get("step") and p.get("ok") is not False and p["step"] not in out:
                out.append(p["step"])
    return out


# ---- Workspace selection (multi-workspace mode) ----

async def resolve_ws_id(user, header, mode, volume, base):
    """`X-Workspace` header → workspace id the user may enter, or None in
    legacy mode. Personal (`u-{user.id}`) is the default and needs no lookup;
    team ids are checked against the ACL (member row, or implicit org-admin).
    Everything else — a teammate's personal id, an unknown team, garbage —
    is 404, not 403, so ids don't leak existence (docs/workspaces.md)."""
    if not mode or user is None:
        return None
    await state.ensure_general(user, volume, base)
    ws_id = header or f"u-{user.id}"
    if ws_id == f"u-{user.id}":
        return ws_id
    if ws_id.startswith("t-"):
        orgdb = state.org_db(state.org_of(user), volume, base)
        if await state.resolve_role(user, ws_id, orgdb) is not None:
            return ws_id
    raise HTTPException(404, "Workspace not found")


def personal_ws(subject):
    """Personal workspace id for a `org:user` / `user` subject string."""
    org, _, user = subject.partition(":")
    return f"u-{user or org}"


# ---- Emoji check (workspace icons) ----

_EMOJI_MODIFIERS = {0x200D, 0xFE0E, 0xFE0F, 0x20E3}   # ZWJ, variation selectors, keycap


def _is_emoji(s):
    """True iff `s` is one emoji: a pictograph, flag pair, or keycap, possibly
    a ZWJ sequence (family, professions) with skin tones. Codepoint-range
    check — no emoji dependency; ranges cover Unicode's emoji blocks."""
    cps = [ord(c) for c in s]
    base = [c for c in cps if c not in _EMOJI_MODIFIERS and not 0x1F3FB <= c <= 0x1F3FF]
    if not base or len(base) > 4:   # longest common ZWJ sequence: family of four
        return False
    def ok(c):
        return (0x1F000 <= c <= 0x1FAFF      # emoji, symbols, supplemental
                or 0x2600 <= c <= 0x27BF     # misc symbols, dingbats
                or 0x2B00 <= c <= 0x2BFF     # stars, arrows
                or 0x2190 <= c <= 0x21FF or 0x2300 <= c <= 0x23FF
                or 0x1F1E6 <= c <= 0x1F1FF   # regional indicators (flags)
                or c in (0x00A9, 0x00AE, 0x203C, 0x2049, 0x2122, 0x2139,
                         0x3030, 0x303D, 0x3297, 0x3299)
                or (0x20E3 in cps and (0x30 <= c <= 0x39 or c in (0x23, 0x2A))))  # keycap digit/#/*
    return all(ok(c) for c in base)


# ---- Chats ----

def _chats(ws, chat_id):
    """The store *chat_id* is kept in; a team chat named outside its team workspace is not found."""
    try: return state.chats_of(ws, chat_id)
    except LookupError: raise HTTPException(status_code=404, detail="Chat not found")


def chats_router(ws_dep):
    r = APIRouter()

    @r.get("/chats")
    async def list_chats(ws: Workspace = ws_dep):
        """Yours, then in a team workspace its team chats, marked `team`, each with your own favorite. `unread`: a
        reply you asked for and have not seen, and in a team chat what was written since you last read it, with `mention`
        if it named you; `waiting`: a card the reply you asked for waits on you with."""
        items, me = [], state.actor_of(ws.subject)
        read = await state.seen(ws) if state.team_chats(ws) else {}
        for w in filter(None, (ws, state.team_chats(ws))):
            runs = await state.list_runs(w)   # one listing for the whole workspace
            async for cid, data in state.list_chats(w):
                if data.get("deletedAt") or data.get("routine"):   # in the trash; a routine's run, on its page
                    continue
                row, team = runs.get(cid) or {}, w is not ws
                asked = not team or row.get("user") == me   # the run's reply and its card are its asker's
                items.append({
                    "id": data.get("id", cid),
                    "title": data.get("title", ""),
                    "updatedAt": data.get("updatedAt", ""),
                    "favoritedAt": state.pairs(data.get("favoritedBy")).get(me, "") if team else data.get("favoritedAt", ""),
                    "cost": data.get("cost", "0"),
                    **({"source": data["source"]} if data.get("source") else {}),   # the assistant it was brought from
                    "run": state.run_status(runs.get(cid)),
                    "unread": bool(asked and row.get("unseen")) or (team and data.get("updatedAt", "") > read.get(cid, "")),
                    "waiting": bool(asked and row.get("waiting")),
                    **({"team": True,
                        "mention": max((m := state.pairs(data.get("mentions"))).get(me, ""), m.get("all", "")) > read.get(cid, "")}
                       if team else {}),
                })
        items.sort(key=lambda s: s.get("updatedAt", ""), reverse=True)
        return items

    @r.get("/chats/{chat_id}")
    async def get_chat(chat_id: str, since: Optional[int] = None, last: Optional[int] = None, before: Optional[int] = None,
                       v: Optional[str] = None, ws: Workspace = ws_dep):
        """`last` opens a chat on its newest turns, and with `before` (the `start` it gave) reads the ones before them.
        A team chat's turns carry who wrote each (`by`, a face), and `live`: reactions, edits since, who is typing.
        `since` returns only the turns after that index — the poll runs every
        2s and a whole chat is one object read per turn. `next` is the cursor to
        come back with; `open` is the role of the last projected message, which is
        how a client knows whether to fold the window into its trailing bubble
        (consecutive assistant turns collapse into one). `v` is the mark the last look returned: with it unchanged and
        no run, there are no new turns, and none are listed."""
        me, mine, ws = state.actor_of(ws.subject), ws, _chats(ws, chat_id)
        meta, row, mark = await state.marked(ws, chat_id)
        # 204 (not 404) for a missing chat: the FE auto-restores `?id=` on
        # cold load, and a stale id is normal — 404s clutter the dev console.
        if meta is None:
            return Response(status_code=204)
        if since is None and before is None:   # opened: what the bell has about it is read
            await inbox.opened(mine, chat_id)
        if row and row.get("unseen") and (not state.is_team(chat_id) or row.get("user") == me):   # looked at by its asker
            await state.seen_reply(ws, chat_id, me)
        # `run` tells the client whether to keep polling: a run outlives the
        # request that started it, so a finished stream is not a finished run.
        run = state.run_status(row)
        mark = f"{mark}.{run}"
        quiet = since is not None and v == mark and run != "running"   # nothing written since the last look
        turns, end, start = None, None, None
        if since is not None:
            turns, end = ([], since) if quiet else await state.load_tail(ws, chat_id, max(since, 0))
        if since is None and last:
            turns, start, end = await state.load_window(ws, chat_id, min(max(last, 1), 200), before)
        reset = since is not None and turns is None
        if turns is None:   # full load, or the client is ahead of us
            turns = await state.load_messages(ws, chat_id)
            end = end if end is not None else await state.turn_end(ws, chat_id)
        ui, live = to_ui_messages(turns), None
        if state.is_team(chat_id):
            faces = await activity.people(ws)
            for m in ui:
                if m.get("by"): m["by"] = activity._who(m["by"], faces, me)
            side, typing, held, _ = await asyncio.gather(state.get_live(ws, chat_id), state.typing(ws, chat_id),
                                                         state.held(ws, chat_id), state.see(mine, chat_id, meta.get("updatedAt", "")))
            held = to_ui_messages(held)
            for m in held:
                m["by"] = activity._who(m["by"], faces, me)
            # `held`: what the team said while a run has the chat, saved after it; `asker`: whose request that run is
            live = {**side, "typing": [activity._who(p, faces, me) for p in typing if p != me], "held": held,
                    **({"asker": activity._who(row["user"], faces, me)} if run == "running" and row and row.get("user") else {})}
        agents = None if quiet else await state.get_agents(ws, chat_id)
        return {**meta, "messages": ui, "run": run, "next": end, "v": mark, **({"agents": agents} if agents else {}),
                **({"start": start} if start is not None else {}), **({"live": live} if live else {}),
                **({"run_started": row.get("started")} if run == "running" and row else {}),
                # Why a run didn't finish: its reason, or "lost" when its heartbeat stopped (the container died).
                **({"run_reason": row.get("reason") or ("lost" if row.get("status") == "running" else None),
                    "run_error": row.get("error_id")} if run in ("failed", "interrupted") and row else {}),
                "open": ui[-1]["role"] if ui else None,
                **({"reset": True} if reset else {})}

    @r.put("/chats/{chat_id}")
    async def put_chat(chat_id: str, request: Request, ws: Workspace = ws_dep):
        """Partial update — merges into existing meta. Send `field: null` to remove a key.
        `updatedAt` is NOT bumped on metadata edits (rename, favorite, …) — it tracks
        message activity only, owned by `touch_meta` on new messages."""
        ws, me = _chats(ws, chat_id), state.actor_of(ws.subject)
        patch = await request.json()
        patch.pop("messages", None)
        patch.pop("run", None)   # the run record is its own object, not chat meta
        existing = (await state.get_meta(ws, chat_id)) or {}
        if state.is_team(chat_id) and "favoritedAt" in patch:   # a team chat's favorite is each member's own
            patch["favoritedBy"] = state.unpair({**state.pairs(existing.get("favoritedBy")), me: patch.pop("favoritedAt")})
        merged = {**existing}
        for k, v in patch.items():
            if v is None: merged.pop(k, None)
            else: merged[k] = v
        if patch.get("title"):
            merged["titleSource"] = "user"   # a name the person gave is never written over
        now = datetime.now(timezone.utc).isoformat()
        merged["id"] = chat_id
        merged.setdefault("createdAt", now)
        merged.setdefault("updatedAt", now)
        await state.put_meta(ws, chat_id, merged)
        return merged

    @r.delete("/chats/{chat_id}/last-exchange")
    async def truncate_last_exchange(chat_id: str, expect: Optional[str] = None, ws: Workspace = ws_dep):
        """Drop the last user turn and everything after it: the web takes back a prompt
        stopped before its reply began; the mobile app regenerates by re-sending after it
        (the web replays instead, `/chat` with `regenerate`). `?expect=<sha256 of what was
        typed>` drops only that turn, and not one that ended well; else `{ok: false}`."""
        ws = _chats(ws, chat_id)
        if (await state.get_meta(ws, chat_id)) is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        # Under a live run this would delete the turns it is appending
        # (docs/notes/runs.md).
        status = state.run_status(await state.get_run(ws, chat_id))
        if status == "running":
            raise HTTPException(status_code=409, detail="This chat is still working on your last message.")
        if expect is not None and status == "done":
            return {"ok": False}
        removed = await state.truncate_last_exchange(ws, chat_id, expect)
        return {"ok": removed is not None}

    @r.delete("/chats/{chat_id}")
    async def delete_chat(chat_id: str, ws: Workspace = ws_dep):
        """A tombstone, not a wipe — the chat lives on in the trash for
        TTL_DAYS (see files_router's /trash routes for restore and purge)."""
        ws = _chats(ws, chat_id)
        meta = await state.get_meta(ws, chat_id)
        if meta is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        meta["deletedAt"] = datetime.now(timezone.utc).isoformat()
        await state.put_meta(ws, chat_id, meta)
        return {"ok": True, "trash_id": f"chat:{chat_id}"}

    async def _team(ws, chat_id):
        if not state.is_team(chat_id) or await state.get_meta(team := _chats(ws, chat_id), chat_id) is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        return team

    @r.get("/chats/{chat_id}/files")
    async def chat_files(chat_id: str, ws: Workspace = ws_dep):
        """The files a chat is about, newest first: made or changed in it (their records say), sent in it, or named in
        it. Only those still in the workspace, each with who and when, as a folder's listing has them."""
        chats, me = _chats(ws, chat_id), state.actor_of(ws.subject)
        if await state.get_meta(chats, chat_id) is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        (entries, _), found, turns, faces = await asyncio.gather(
            _catalog_get(ws.root), activity.of_chat(ws, chat_id), state.load_messages(chats, chat_id), activity.people(ws))
        there = {e["path"]: e.get("modified") or "" for e in entries if e["type"] == "file"}
        for t in filter(state._is_plain_user, turns):
            said = {"by": t.get("by") or me, **({"at": t["at"]} if t.get("at") else {})}
            for a in t.get("attachments") or []:
                found.setdefault(a.get("path"), {**said, "action": "uploaded"})
            for word in state.user_text(t).split():   # a file named with @ is its path in the line
                found.setdefault(word.strip(".,;:!?()\"'"), said)
        out = [{"path": p, **activity._out({"at": there[p], **c}, faces, me)} for p, c in found.items() if p in there]
        return sorted(out, key=lambda f: f["at"], reverse=True)

    @r.post("/chats/{chat_id}/reactions")
    async def react(chat_id: str, request: Request, ws: Workspace = ws_dep):
        """Your reaction to a team chat's message, on or off (`{id, emoji}`): every message's reactions back."""
        body = await request.json()
        mid, emoji = body.get("id"), body.get("emoji")
        if not (isinstance(mid, str) and 0 < len(mid) <= 64 and isinstance(emoji, str) and _is_emoji(emoji)):
            raise HTTPException(status_code=400, detail="A message id and one emoji")
        return await state.react(await _team(ws, chat_id), chat_id, mid, emoji, state.actor_of(ws.subject))

    @r.api_route("/chats/{chat_id}/messages/{mid}", methods=["PUT", "DELETE"])
    async def rewrite(chat_id: str, mid: str, request: Request, ws: Workspace = ws_dep):
        """Your own message in a team chat, said again (`{content}`) or deleted, the files uploaded with it to the trash."""
        text = (await request.json()).get("content") if request.method == "PUT" else None
        if request.method == "PUT" and not (isinstance(text, str) and text.strip()):
            raise HTTPException(status_code=400, detail="Nothing to say")
        team, me = await _team(ws, chat_id), state.actor_of(ws.subject)
        by = {"id": me, "name": (await activity.people(team)).get(me, {}).get("name") or "A teammate"}
        if not (was := await state.rewrite(team, chat_id, mid, by, text and text.strip())):
            raise HTTPException(status_code=404, detail="Message not found")
        for att in was.get("attachments") or [] if text is None else []:
            rel = att.get("path") or ""
            if rel.startswith("attachments/") and _safe_path(ws.root, rel).is_file():   # an upload, never a file the workspace had
                meta = await asyncio.to_thread(trash.trash_path, ws.root, rel, "user")
                await _kept(activity.trashed(ws, rel, meta["id"], activity.change(ws, "deleted")))
                _catalog_drop(ws.root)
        return Response(status_code=204)

    @r.post("/chats/{chat_id}/typing")
    async def typing(chat_id: str, ws: Workspace = ws_dep):
        """A keystroke's ping: you are typing in this team chat, for a few seconds."""
        await state.typing(await _team(ws, chat_id), chat_id, state.actor_of(ws.subject))
        return Response(status_code=204)

    @r.post("/chats/{chat_id}/read")
    async def read_chat(chat_id: str, ws: Workspace = ws_dep):
        """The reply you asked for, seen where it ended in view: said by a client that says so itself (`marks_read`)."""
        await state.seen_reply(_chats(ws, chat_id), chat_id, state.actor_of(ws.subject))
        return Response(status_code=204)

    @r.post("/chats/{chat_id}/team")
    async def to_team(chat_id: str, ws: Workspace = ws_dep):
        """A chat of yours, moved to the team workspace's chats under a new id, its turns signed as yours."""
        team = state.team_chats(ws)
        if team is None or state.is_team(chat_id) or (meta := await state.get_meta(ws, chat_id)) is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        if state.run_status(await state.get_run(ws, chat_id)) == "running":
            raise HTTPException(status_code=409, detail="This chat is still working on your last message.")
        new = f"{state.TEAM}{uuid.uuid4()}"
        me, src = state.actor_of(ws.subject), DB(ws)
        async for key, value in src.items(prefix=f"chat/{chat_id}/"):
            name = key.rsplit("/", 1)[1]
            if name == "index" or name == "run":
                continue
            if name.isdigit() and state._is_plain_user(value):
                value = {**value, "by": me, "id": value.get("id") or secrets.token_hex(6)}
            await DB(team).put(f"chat/{new}/{name}", value)
        fav = meta.pop("favoritedAt", None)
        await state.put_meta(team, new, {**meta, "id": new, **({"favoritedBy": f"{me}={fav}"} if fav else {})})
        await state.delete_chat(ws, chat_id)
        return {"id": new}

    return r


# ---- Files ----
#
# The file browser reads the one folder it shows. The @-picker, the flat listing
# and "Move to…" need the whole tree, and are served from one cached walk of it;
# matching/ordering/render-class are decided here rather than once per client.

_LIST_CAP = 2000          # flat-listing response cap
_SEARCH_CAP = 12          # @-picker results per query
_CATALOG_MAX = 10000      # entries in one cached walk
_CATALOG_WORKSPACES = 8   # workspaces one instance keeps warm

# Serving is serverless, so this cache is per-instance: `_catalog_drop` marks
# only the instance that handled the write, and agent writes go through the
# sandbox rather than these routes and so never invalidate at all. The TTL is
# what bounds both.
_CATALOG_TTL = 5.0        # how long a walk is reused, from when it ended
_CATALOG_WAIT = 0.5       # how long a reader waits for a re-walk before taking the last one
_CATALOG_SLOW = 2.0       # a walk slower than this is logged

# str(root) -> {tree, began, ended, dropped, walk}; a tree is current only if began > dropped (`_tick`s)
_catalog = {}
_tick = itertools.count(1)


# Arabic as people type it: any alef with a hamza or madda is ا, ى is ي, ة is ه, ؤ is و, ئ is ي, the marks and the
# tatweel go, and Arabic-Indic digits are digits: «احمد» finds «أحمد», «مدرسه» finds «مدرسة», «٢٠٢٦» finds «2026».
_AR_FOLD = str.maketrans({**dict.fromkeys("أإآٱ", "ا"), "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
                          **dict.fromkeys(map(chr, [*range(0x064B, 0x0656), 0x0670, 0x0640])),
                          **{chr(0x0660 + i): str(i) for i in range(10)}, **{chr(0x06F0 + i): str(i) for i in range(10)}})


def _norm(text):
    """Casefolded NFC, Arabic folded — a typed query and a name off the mount can arrive in
    different normal forms, or spellings, and never compare equal. Routine in Arabic."""
    return unicodedata.normalize("NFC", text).casefold().translate(_AR_FOLD)


def _iso(mtime):
    return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()


# Union of what the web and mobile canvases can each display.
_KINDS = (
    ("image",    {"png", "jpg", "jpeg", "gif", "webp", "heic", "heif", "bmp", "svg", "ico", "avif"}),
    ("pdf",      {"pdf"}),
    ("csv",      {"csv", "tsv"}),          # delimited text: any client can render it
    ("sheet",    {"numbers"}),             # binary spreadsheet a client parses in-browser
    # Office documents render by converting to PDF on demand (LibreOffice, via
    # the office service) and showing them in the PDF viewer. The ext
    # set is single-sourced from the converter so labelling and conversion
    # can't disagree. Binary spreadsheets (xls/xlsx/ods) route here too.
    ("office",   set(office.CONVERTIBLE)),
    ("audio",    {"mp3", "wav", "ogg", "oga", "m4a", "aac", "flac", "opus", "weba"}),
    ("video",    {"mp4", "webm", "mov", "m4v", "ogv"}),
    ("model3d",  {"glb", "gltf"}),
    ("markdown", {"md", "markdown"}),
    ("html",     {"html", "htm"}),
    ("code",     {"py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "json", "sh", "bash", "zsh",
                  "rb", "go", "rs", "java", "c", "h", "cc", "cpp", "cs", "php", "swift", "kt",
                  "sql", "yaml", "yml", "toml", "css", "scss", "less", "xml", "ipynb"}),
    ("text",     {"txt", "text", "log", "env", "conf", "cfg", "ini"}),
    ("design",   {"fig"}),                 # a design: the in-canvas editor
)
_KIND_BY_EXT = {ext: kind for kind, exts in _KINDS for ext in exts}
_SORTS = ("name", "size", "modified", "type")
_PUBLIC = ("name", "path", "type", "size", "modified", "kind", "created", "edited")


def _kind(name):
    if _composition(name):
        return "composition"               # a Video composition: the player (?as=player), not a page
    return _KIND_BY_EXT.get(name.rpartition(".")[2].lower() if "." in name else "", "opaque")


def _public(entry):
    return {k: entry[k] for k in _PUBLIC if k in entry}


# Converted-PDF cache for the Office preview. Hidden (dot-prefixed) so the
# catalog walk skips it, keyed by source path+mtime+size so a rewritten source
# is a fresh entry and prior renders of the same file are swept on the miss.
_OFFICE_CACHE = ".cache/office"
# Which converter made a cached render: a new one (cycls-office, with the fonts Office files ask for) makes
# the renders office-render left behind a miss, so they are made again instead of served in its fonts.
_OFFICE_RENDERER = "co1"


def _write_office_cache(cache_dir, stem, dst, pdf):
    """Persist a rendered PDF into the workspace cache and return the served
    path. On a read-only workspace (e.g. a share) fall back to a temp file so
    the preview still works, just uncached — matching how folder zips serve."""
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        for old in cache_dir.glob(f"{stem}-*.pdf"):   # sweep prior renders of this file
            try: old.unlink()
            except OSError: pass
        tmp = cache_dir / f".{stem}-{uuid.uuid4().hex}.part"
        tmp.write_bytes(pdf)
        tmp.replace(dst)                              # atomic swap into place
        return dst
    except OSError:
        tmp = Path(tempfile.gettempdir()) / f"office-{uuid.uuid4().hex}.pdf"
        tmp.write_bytes(pdf)
        return tmp


async def _office_pdf(root, src, user_id):
    """A cached PDF render of one office file, converting on a miss via the
    office service (cycls-office). Raises office.Unavailable so the caller can fall
    back to the download card."""
    root = Path(root).resolve()   # src is already resolved (resolve_path), so match it
    st = src.stat()
    stem = hashlib.sha1(src.relative_to(root).as_posix().encode("utf-8")).hexdigest()[:16]
    cache_dir = root / _OFFICE_CACHE
    dst = cache_dir / f"{stem}-{st.st_mtime_ns}-{st.st_size}-{_OFFICE_RENDERER}.pdf"
    if dst.exists():
        return dst
    data = await asyncio.to_thread(src.read_bytes)
    pdf = await office.to_pdf(data, src.name, user_id)
    return await asyncio.to_thread(_write_office_cache, cache_dir, stem, dst, pdf)


def _write_office_slides(cache_dir, stem, dst, payload):
    """Persist the rendered-slides JSON into the workspace cache; fall back to a
    temp file on a read-only workspace (a share), same as the PDF cache."""
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        for old in cache_dir.glob(f"{stem}-*.slides.json"):
            try: old.unlink()
            except OSError: pass
        tmp = cache_dir / f".{stem}-{uuid.uuid4().hex}.part"
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(dst)
        return dst
    except OSError:
        tmp = Path(tempfile.gettempdir()) / f"office-{uuid.uuid4().hex}.slides.json"
        tmp.write_text(payload, encoding="utf-8")
        return tmp


async def _office_slides(root, src, user_id):
    """A cached slide render of one presentation — a JSON manifest of per-slide
    PNG data-URIs the canvas shows in the slide viewer. Renders on a miss via the
    office service (cycls-office). Raises office.Unavailable so the caller can fall back
    to the download card."""
    root = Path(root).resolve()
    st = src.stat()
    stem = hashlib.sha1(src.relative_to(root).as_posix().encode("utf-8")).hexdigest()[:16]
    cache_dir = root / _OFFICE_CACHE
    dst = cache_dir / f"{stem}-{st.st_mtime_ns}-{st.st_size}-{_OFFICE_RENDERER}.slides.json"
    if dst.exists():
        return dst
    data = await asyncio.to_thread(src.read_bytes)
    pngs = await office.to_slides(data, src.name, user_id)
    slides = ["data:image/png;base64," + base64.b64encode(p).decode("ascii") for p in pngs]
    payload = json.dumps({"count": len(slides), "slides": slides})
    return await asyncio.to_thread(_write_office_slides, cache_dir, stem, dst, payload)


def _walk_catalog(root):
    """One pass over the tree, a single stat per entry. Folder times come from
    the newest child seen during the same walk — gcsfuse synthesizes directory
    mtimes off its cache-refresh clock, and correcting that per request cost a
    scan of every folder listed."""
    root = Path(root)
    entries, newest, truncated = [], {}, False
    for parent, subdirs, names in os.walk(root):
        subdirs[:] = sorted(d for d in subdirs if not d.startswith("."))
        p = Path(parent)
        # POSIX-shaped paths (forward slashes) so scoping/search compare equal on
        # Windows too — str(relative_to()) would emit backslashes there.
        rel_dir = "" if p == root else (p.relative_to(root)).as_posix()
        for d in subdirs:
            entries.append({"name": d, "path": (p / d).relative_to(root).as_posix(),
                            "type": "directory", "size": 0, "modified": "",
                            "kind": "folder", "_dir": rel_dir})
        for fn in sorted(names):
            if fn.startswith(".") or (p == root and fn.lower() == "agent.md"):   # AGENT.md has its own row
                continue
            try:
                st = (p / fn).stat()
            except OSError:      # vanished mid-walk, or unreadable
                continue
            entries.append({"name": fn, "path": (p / fn).relative_to(root).as_posix(),
                            "type": "file", "size": st.st_size,
                            "modified": _iso(st.st_mtime), "kind": _kind(fn),
                            "_dir": rel_dir})
            if st.st_mtime > newest.get(rel_dir, 0):
                newest[rel_dir] = st.st_mtime
        if len(entries) >= _CATALOG_MAX:
            truncated = True
            break
    for e in entries:
        if e["type"] == "directory" and (t := newest.get(e["path"])):
            e["modified"] = _iso(t)
    return entries, truncated


def _catalog_evict(keep):
    """One instance is reused across every workspace it serves, so an unbounded
    dict of walked trees leaks. The tree walked longest ago goes first."""
    while len(_catalog) > _CATALOG_WORKSPACES:
        victim = min((k for k in _catalog if k != keep),
                     key=lambda k: _catalog[k]["ended"], default=None)
        if victim is None:
            return
        del _catalog[victim]


def _catalog_slot(key):
    slot = _catalog.get(key)
    if slot is None:
        slot = _catalog[key] = {"tree": None, "began": 0, "ended": 0.0, "dropped": 0, "walk": None}
        _catalog_evict(key)
    return slot


def _catalog_walk(key, root, slot):
    """Walk `root` off the request → the task. Its tree replaces an older one."""
    began, started = next(_tick), time.monotonic()

    async def walk():
        try:
            tree = await asyncio.to_thread(_walk_catalog, root)
        except BaseException:
            if slot["tree"] is None and _catalog.get(key) is slot:
                del _catalog[key]      # a failed walk leaves nothing to serve
            raise
        finally:
            if slot["walk"] is task:
                slot["walk"] = None
        if began > slot["began"]:
            slot.update(tree=tree, began=began, ended=time.monotonic())
        if (took := time.monotonic() - started) > _CATALOG_SLOW:
            top = {}
            for e in tree[0]:
                head = e["path"].split("/", 1)[0] if "/" in e["path"] else "."
                top[head] = top.get(head, 0) + 1
            log("files", message=f"catalog walk took {took:.1f}s", entries=len(tree[0]), truncated=tree[1],
                largest=dict(sorted(top.items(), key=lambda kv: -kv[1])[:5]))
        return tree

    task = slot["walk"] = asyncio.ensure_future(walk())
    task.add_done_callback(lambda t: t.cancelled() or t.exception())   # nobody may be waiting on it
    return task


async def _catalog_get(root, fresh=False):
    """The workspace tree from a walk cached per workspace for _CATALOG_TTL. Past that or after
    a write, a reader waits _CATALOG_WAIT for the re-walk, then takes the last tree (a large
    gcsfuse workspace takes 30–40 s to walk). `fresh` waits for a walk begun after the call."""
    key = str(root)
    slot = _catalog_slot(key)
    last = slot["tree"]
    if (last is not None and not fresh and slot["began"] > slot["dropped"]
            and time.monotonic() - slot["ended"] < _CATALOG_TTL):
        return last
    walk = slot["walk"]
    if fresh or walk is None or walk.done():
        walk = _catalog_walk(key, root, slot)
    if last is None or fresh:
        return await asyncio.shield(walk)
    done, _ = await asyncio.wait({walk}, timeout=_CATALOG_WAIT)
    if done and not walk.cancelled() and walk.exception() is None:
        return walk.result()
    return last


def _catalog_warm(root):
    """Start a workspace's first walk on its first folder listing, so a search finds a tree."""
    key = str(root)
    if key not in _catalog:
        _catalog_walk(key, root, _catalog_slot(key))


def _catalog_drop(root):
    """Mark `root`'s tree stale (still served while it re-walks). Resolves the root as
    `_catalog_get` does; a mismatched key would silently never invalidate."""
    if slot := _catalog.get(str(Path(root).resolve())):
        slot["dropped"] = next(_tick)


def _search(entries, query, cap=_SEARCH_CAP):
    """Files whose path contains every whitespace-separated token, in any order.
    Tokenized rather than contiguous so a name with spaces doesn't have to be
    reproduced adjacently and in order. A blank query matches everything, so a
    bare "@" browses rather than returning nothing."""
    tokens = _norm(query).split()
    ranked = []
    for e in entries:
        if e["type"] != "file":
            continue
        path_n = _norm(e["path"])
        if not all(t in path_n for t in tokens):
            continue
        name_n = _norm(e["name"])
        ranked.append((
            0 if all(t in name_n for t in tokens) else 1,
            0 if tokens and name_n.startswith(tokens[0]) else 1,
            len(e["path"]),
            name_n,
            e,
        ))
    ranked.sort(key=lambda row: row[:4])
    return [row[4] for row in ranked[:cap]]


_FOUND_CAP = 30   # hits of a kind a search across the workspaces returns


def _apps_in(root):
    """A workspace's apps: each folder under apps/ with an index.html, named by its app.json, else by its folder."""
    out, apps = [], Path(root) / "apps"
    if not apps.is_dir():
        return out
    for d in sorted(apps.iterdir()):
        if not (d / "index.html").is_file():
            continue
        try:
            m = json.loads((d / "app.json").read_text()) if (d / "app.json").is_file() else {}
        except Exception:
            m = {}
        name = m.get("name") or re.sub(r"\b\w", lambda c: c.group().upper(), re.sub(r"[-_]+", " ", d.name))
        out.append({"slug": d.name, "name": str(name), "description": str(m.get("description") or "")})
    return out


def _sorted(entries, key, desc):
    """Folders first, then the requested key. `desc` never reverses the
    grouping."""
    def sort_key(e):
        if key == "size":
            return (e["size"], _norm(e["name"]))
        if key == "modified":
            return (e["modified"], _norm(e["name"]))
        if key == "type":
            return (e["kind"], _norm(e["name"]))
        return (_norm(e["name"]), "")
    groups = ([e for e in entries if e["type"] == "directory"],
              [e for e in entries if e["type"] == "file"])
    return [e for g in groups for e in sorted(g, key=sort_key, reverse=desc)]


async def _org_row(orgdb, user, action, target, ws_id, **extra):
    """An org's own change in its audit log: a workspace's or a member's. A personal account keeps no log."""
    if getattr(user, "org_id", None):
        await activity.log_org(orgdb, {"by": user.id, "at": datetime.now(timezone.utc).isoformat(), "action": action,
                                       "target": target, "ws": ws_id, **{("from" if k == "frm" else k): v for k, v in extra.items()}})


async def _kept(coro):
    """Who changed a file is recorded beside the change; a failure to record never fails the change."""
    try: await coro
    except Exception as e: log("warn", message=f"file activity not kept: {type(e).__name__}: {e}")


def _is_org_admin(user):
    return getattr(user, "org_role", None) == "admin"


async def _admin(cycls_app, user, ws, volume, base):
    """Owner/admin on a team workspace; everyone on their own personal one."""
    mode = getattr(getattr(cycls_app, "config", None), "workspaces", None)
    if not mode or not ws.ws or ws.ws.startswith("u-"):
        return True
    orgdb = state.org_db(state.org_of(user), volume, base)
    return (await state.resolve_role(user, ws.ws, orgdb)) in ("owner", "admin")


def _max_bytes(cycls_app):
    return (getattr(getattr(cycls_app, "config", None), "max_upload", None) or DEFAULT_MAX_UPLOAD_MB) * 1024 * 1024


def _fits(request, max_bytes):
    """A body that says it is too large is refused before any of it is read."""
    if int(request.headers.get("content-length") or 0) > max_bytes:
        raise HTTPException(413, f"File exceeds the {max_bytes // (1024 * 1024)} MB limit")


async def _spool(source, folder, max_bytes):
    """A body as a file in `folder`, for the caller to put in place. Its name is unique, and out of the way: a shared
    one lets two writers interleave into a torn file."""
    folder.mkdir(parents=True, exist_ok=True)
    tmp, size = folder / f"{uuid.uuid4().hex}.part", 0
    try:
        with open(tmp, "wb") as out:
            async for chunk in source:
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(413, f"File exceeds the {max_bytes // (1024 * 1024)} MB limit")
                out.write(chunk)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def files_router(cycls_app, ws_dep, user_dep, volume, base):
    r = APIRouter()
    max_bytes = _max_bytes(cycls_app)

    def _dir_mtime(path):
        """gcsfuse synthesizes directory mtimes (≈ its cache-refresh clock, so
        every folder 'changes' whenever anything is written) — report the
        newest direct child file instead; empty → ""."""
        try:
            times = [e.stat().st_mtime for e in os.scandir(path)
                     if not e.name.startswith(".") and e.is_file()]
        except OSError:
            times = []
        t = max(times, default=None)
        return datetime.fromtimestamp(t, tz=timezone.utc).isoformat() if t else ""

    def _scandir_slice(target, root):
        """One folder, read from the folder; subfolder times are scanned in parallel (a list call each on gcsfuse)."""
        out, dirs = [], []
        for entry in os.scandir(target):
            if entry.name.startswith(".") or Path(entry.path).relative_to(root).as_posix().lower() == "agent.md":
                continue
            try:
                st = entry.stat()
            except OSError:      # vanished mid-scan, or unreadable
                continue
            is_dir = entry.is_dir()
            out.append({
                "name": entry.name,
                "path": Path(entry.path).relative_to(root).as_posix(),
                "type": "directory" if is_dir else "file",
                "size": 0 if is_dir else st.st_size,
                "modified": "" if is_dir else _iso(st.st_mtime),
                "kind": "folder" if is_dir else _kind(entry.name),
            })
            if is_dir:
                dirs.append((out[-1], entry.path))
        if len(dirs) > 1:
            with ThreadPoolExecutor(max_workers=8) as pool:
                times = list(pool.map(_dir_mtime, [path for _, path in dirs]))
        else:
            times = [_dir_mtime(path) for _, path in dirs]
        for (row, _), modified in zip(dirs, times):
            row["modified"] = modified
        return out

    @r.get("/files")
    async def list_files(request: Request, response: Response, ws: Workspace = ws_dep):
        """One folder, the whole tree, or a search across it.

        One folder is read from the folder itself, never a walk. `search=q` backs the
        @-picker and returns files only; `recursive=1` still returns the flat tree,
        so clients predating `search` keep working. Both come from the cached walk,
        where `fresh=1` waits for a new one — for right after a client's own write,
        which another instance may have handled, and right after an agent turn.
        """
        q = request.query_params
        root = Path(ws.root).resolve()
        fresh = q.get("fresh") is not None
        target = _safe_path(ws.root, q.get("path", ""))
        rel = "" if target == root else target.relative_to(root).as_posix()
        under = lambda es: es if not rel else [e for e in es if e["path"].startswith(f"{rel}/")]

        if (search := q.get("search")) is not None:
            entries, _ = await _catalog_get(root, fresh)
            # Lets a client distinguish a filtered result from a server that
            # ignored ?search, rather than guessing from the response shape.
            response.headers["X-Files-Search"] = "1"
            cap = int(q["limit"]) if q.get("limit", "").isdigit() else _SEARCH_CAP   # the picker's dozen, or a list's more
            return [_public(e) for e in _search(under(entries), search, min(max(cap, 1), _LIST_CAP))]

        if q.get("recursive") is not None:
            entries, _ = await _catalog_get(root, fresh)
            return [_public(e) for e in under(entries)[:_LIST_CAP]]

        if not target.is_dir():
            return []
        sort_key = q.get("sort") if q.get("sort") in _SORTS else "name"
        desc = q.get("desc") is not None
        slice_ = _sorted(await asyncio.to_thread(_scandir_slice, target, root), sort_key, desc)
        _catalog_warm(root)
        try: slice_ = await activity.folder(ws, rel, slice_)
        except Exception as e: log("warn", message=f"file activity not read: {type(e).__name__}: {e}")
        return [_public(e) for e in slice_]

    @r.get("/files/{path:path}")
    async def get_file(path: str, request: Request, ws: Workspace = ws_dep):
        file_path = _safe_path(ws.root, path)
        if file_path.is_dir() or request.query_params.get("download") is not None:
            await _kept(activity.audit(ws, activity.change(ws, "downloaded", format=request.query_params.get("as")),
                                       file_path.relative_to(Path(ws.root).resolve()).as_posix()))
        if file_path.is_dir():
            return _zip_dir(file_path)   # folders download as <name>.zip
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        # a design (.fig): ?as=slides|pptx|pdf|images|png
        if request.query_params.get("as") in _DESIGN_AS and _design_doc(file_path.name):
            return await _design_response(ws.root, file_path, request.query_params["as"], ws.subject,
                                          request.query_params.get("page"))
        # A Video composition plays from the page the video service builds of it (video_routes.py).
        if request.query_params.get("as") == "player" and _composition(file_path.name):
            return JSONResponse(await _video_response(ws.root, file_path, ws.subject, getattr(ws, "ws", None)),
                                headers=_NO_CACHE)
        # ?as=slides previews a presentation as a slide viewer — a JSON manifest
        # of per-slide PNG data-URIs (the office service's /v1/render). The canvas shows
        # the deck slide-by-slide rather than as a flat PDF.
        if request.query_params.get("as") == "slides" and office.presentation(file_path.name):
            try:
                slides = await _office_slides(ws.root, file_path, ws.subject)
            except office.Unavailable as e:
                raise HTTPException(status_code=415, detail=str(e))
            return FileResponse(slides, media_type="application/json", headers=_NO_CACHE)
        # ?as=pdf previews an Office document (docx/xlsx/…) by converting it to
        # PDF and serving that inline, so the canvas renders it in the viewer it
        # already has. No filename → inline, not a download.
        if request.query_params.get("as") == "pdf" and office.convertible(file_path.name):
            try:
                pdf = await _office_pdf(ws.root, file_path, ws.subject)
            except office.Unavailable as e:
                raise HTTPException(status_code=415, detail=str(e))
            return FileResponse(pdf, media_type="application/pdf", headers=_NO_CACHE)
        if request.query_params.get("download") is not None:
            return FileResponse(file_path, filename=file_path.name, headers=_NO_CACHE)
        if _versioned(file_path.name):
            # X-Version of the very bytes served (a design, a video or its words): what a save names as its
            # `base`, read as the save checks it — from the bucket in production (design/store.py)
            from cycls._agent.design.store import load_fig
            data, version = await load_fig(file_path.parent, file_path.name)
            if data is None:
                raise HTTPException(status_code=404, detail="File not found")
            kind = ("application/octet-stream" if file_path.suffix.lower() == ".fig"
                    else "text/html; charset=utf-8" if _composition(file_path.name) else "application/json")
            return Response(data, media_type=kind, headers={**_NO_CACHE, "X-Version": version})
        return FileResponse(file_path, headers=_NO_CACHE)

    @r.put("/files/{path:path}")
    async def put_file(path: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """Streams the raw body to a .part temp, then renames. No File(...)
        param — that reads the whole body before auth runs, so uploads longer
        than the JWT lifetime 401 at the end. Multipart kept for old clients.
        `?dedupe=1` writes to the next free name (the reply's `path`). A `.fig`, a `.video.html` (at most
        400,000 bytes) and a `.words.json` go through `write_fig`: `?base=<X-Version>` must be current, else
        412; `?force=1` overrides; what it replaces is kept as a version."""
        dedupe = request.query_params.get("dedupe") is not None
        if dedupe:
            _safe_path(ws.root, path)
            path = _free_rel(ws.root, unicodedata.normalize("NFC", path))
        file_path = _safe_path(ws.root, path)
        existed = file_path.exists()
        design_file = _versioned(file_path.name) and not dedupe
        _fits(request, max_bytes)
        if request.headers.get("content-type", "").startswith("multipart/form-data"):
            form = await request.form()
            up = form.get("file")
            if up is None or isinstance(up, str):
                raise HTTPException(400, "multipart body missing 'file' field")
            async def _form_chunks(f=up):
                while chunk := await f.read(1 << 20):
                    yield chunk
            source = _form_chunks()
        else:
            source = request.stream()
        file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = await _spool(source, Path(ws.root) / ".tmp", max_bytes)
        if not design_file:
            tmp.replace(file_path)
        rel = file_path.relative_to(Path(ws.root).resolve()).as_posix()
        reply = {"ok": True, "path": rel}
        if design_file:
            from cycls._agent.design.store import Stale, write_fig
            data = await asyncio.to_thread(tmp.read_bytes)
            tmp.unlink(missing_ok=True)
            video_file = _composition(file_path.name)
            if video_file and len(data) > _VIDEO_HTML_LIMIT:
                raise HTTPException(413, f"A video is at most {_VIDEO_HTML_LIMIT:,} bytes")
            force = request.query_params.get("force") is not None
            try:
                reply["version"] = await write_fig(ws.root, rel, data, base=request.query_params.get("base") or None,
                                                   by="user", reason="keep" if force else "save", force=force,
                                                   who=person(user, ws))
            except Stale as e:
                what = "video" if video_file else "file" if file_path.name.endswith(".words.json") else "design"
                return JSONResponse(status_code=412, content={
                    "detail": f"This {what} changed since it was opened.", "version": e.current})
        _catalog_drop(ws.root)
        design_refresh.schedule(ws.root, rel, ws.subject)   # a design's preview, made ready
        await _kept(activity.record(ws, rel, activity.change(ws, "edited" if existed else "uploaded")))
        return reply

    @r.post("/files-batch/{path:path}")
    async def upload_batch(path: str, request: Request, ws: Workspace = ws_dep):
        """Zip batch from the FE — one request for a whole folder. Member
        paths pass the same traversal checks as any upload, all validated
        before anything is written."""
        _safe_path(ws.root, path)
        limit_msg = f"Upload exceeds the {max_bytes // (1024 * 1024)} MB limit"
        if int(request.headers.get("content-length") or 0) > max_bytes:
            raise HTTPException(413, limit_msg)
        size = 0
        with tempfile.NamedTemporaryFile(suffix=".zip") as tmp:
            async for chunk in request.stream():
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(413, limit_msg)
                tmp.write(chunk)
            tmp.flush()
            tmp.seek(0)
            try:
                # Read from the open handle, not tmp.name — reopening a
                # NamedTemporaryFile by name fails on Windows (the file is still
                # locked by this handle).
                zf = zipfile.ZipFile(tmp)
            except zipfile.BadZipFile:
                raise HTTPException(400, "Body is not a valid zip")
            with zf:
                infos = [i for i in zf.infolist() if not i.is_dir()]
                # Zip-bomb guard: the uncompressed total obeys the same cap.
                if sum(i.file_size for i in infos) > max_bytes:
                    raise HTTPException(413, limit_msg)
                targets = [(i, _safe_path(ws.root, f"{path}/{i.filename}" if path else i.filename))
                           for i in infos]
                existed = {d for _, d in targets if d.exists()}
                sem = asyncio.Semaphore(8)

                scratch = Path(ws.root) / ".tmp"
                scratch.mkdir(parents=True, exist_ok=True)

                async def _extract(info, dest):
                    def _do():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        tmp = scratch / f"{uuid.uuid4().hex}.part"
                        try:
                            with zf.open(info) as src, open(tmp, "wb") as out:
                                shutil.copyfileobj(src, out, 1 << 20)
                            tmp.replace(dest)
                        finally:
                            tmp.unlink(missing_ok=True)
                    async with sem:
                        await asyncio.to_thread(_do)

                await asyncio.gather(*(_extract(i, d) for i, d in targets))
        _catalog_drop(ws.root)
        root = Path(ws.root).resolve()
        for _, d in targets:
            await _kept(activity.record(ws, d.relative_to(root).as_posix(),
                                        activity.change(ws, "edited" if d in existed else "uploaded")))
        return {"ok": True, "files": len(targets)}

    @r.patch("/files/{path:path}")
    async def rename(path: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        src = _safe_path(ws.root, path)
        if not src.exists():
            raise HTTPException(status_code=404, detail="Not found")
        # a move out of apps/ removes an app as surely as a delete, and leaves no trash row
        rel = str(src.relative_to(Path(ws.root).resolve()))
        if trash.owned_by_app(rel) and not await _admin(cycls_app, user, ws, volume, base):
            raise HTTPException(status_code=403, detail="Only workspace admins can move apps")
        data = await request.json()
        dest = _safe_path(ws.root, data["to"])
        if dest.exists():
            raise HTTPException(status_code=409, detail="Destination already exists")
        dest.parent.mkdir(parents=True, exist_ok=True)
        # shutil.move (not rename) so directory moves work on the gcsfuse
        # workspace mount, which doesn't support renaming directories — it falls
        # back to recursive copy + delete.
        was_app = trash.kind_of(rel, src.is_dir()) == "app"
        was_file = src.is_file()
        shutil.move(str(src), str(dest))
        dst = str(dest.relative_to(Path(ws.root).resolve()))
        if was_file:   # a design's history follows it (directory moves don't carry it)
            from cycls._agent import versions
            try:
                await asyncio.to_thread(versions.move, ws.root, Path(rel).as_posix(), Path(dst).as_posix())
            except OSError as e:   # never fail a rename that already happened
                log("warn", message=f"history of {rel} did not follow it to {dst}: {type(e).__name__}: {e}")
            if _commentable(dest.name) and _commentable(rel) and Path(rel).suffix.lower() == dest.suffix.lower():
                await _comments(ws, "move", Path(rel).as_posix(), Path(dst).as_posix())   # …and what was said about it
        if was_app and trash.kind_of(dst, True) == "app":
            await _move_app_data(ws, rel.split("/")[1], dst.split("/")[1])
        _catalog_drop(ws.root)
        how = "renamed" if Path(rel).parent == Path(dst).parent else "moved"
        await _kept(activity.moved(ws, Path(rel).as_posix(), Path(dst).as_posix(), activity.change(ws, how, frm=Path(rel).as_posix())))
        return {"ok": True}

    @r.post("/files/{path:path}")
    async def mkdir(path: str, ws: Workspace = ws_dep):
        dir_path = _safe_path(ws.root, path)
        new = not dir_path.exists()
        dir_path.mkdir(parents=True, exist_ok=True)
        _catalog_drop(ws.root)
        if new:
            await _kept(activity.record(ws, dir_path.relative_to(Path(ws.root).resolve()).as_posix(), activity.change(ws, "created")))
        return {"ok": True}

    # ---- Trash: a delete is a move (docs/notes/trash.md) ----

    @r.delete("/files/{path:path}")
    async def delete_path(path: str, ws: Workspace = ws_dep, user: Any = user_dep):
        target = _safe_path(ws.root, path)
        if not target.exists():
            raise HTTPException(status_code=404, detail="Not found")
        rel = str(target.relative_to(Path(ws.root).resolve()))
        # Apps are shared team assets — only admins remove them.
        if trash.owned_by_app(rel) and not await _admin(cycls_app, user, ws, volume, base):
            raise HTTPException(status_code=403, detail="Only workspace admins can delete apps")
        meta = await asyncio.to_thread(trash.trash_path, ws.root, rel, "user")
        await _kept(activity.trashed(ws, Path(rel).as_posix(), meta["id"], activity.change(ws, "deleted")))
        if meta["kind"] == "file" and _commentable(rel):
            await _comments(ws, "shelve", Path(rel).as_posix(), meta["id"])   # a new file of that name starts with none
        _catalog_drop(ws.root)
        return {"ok": True, "trash_id": meta["id"], "kind": meta["kind"]}

    def _commentable(name):
        from cycls._agent.design import comments
        return comments.commentable(name)

    async def _comments(ws, what, *args):
        """A design's or workbook's comments follow it (comments.py: move, shelve, unshelve, drop); a failure only logs."""
        from cycls._agent.design import comments
        try:
            await getattr(comments, what)(ws, *args)
        except Exception as e:
            log("warn", message=f"comments did not {what} {args}: {type(e).__name__}: {e}")

    async def _move_app_data(ws, old, new):
        """Renaming an app renames its shelf: the slug is the only thing joining them."""
        db, src = state.apps_db(ws), state.app_shelf(old)
        try:
            dst = state.app_shelf(new)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        await db.delete(dst)   # the folder was free, so rows there are a dead app's
        async for k, v in db.items(prefix=src):
            await db.put(dst + k[len(src):], v)
        await db.delete(src)

    async def _drop_app_data(ws, metas):
        """An app's rows outlive its folder until the trash entry goes for good, unless an app of that name is
        there again: the rows are its now."""
        db = state.apps_db(ws)
        for m in metas:
            if m and m.get("kind") == "app" and not (Path(ws.root) / m["path"]).exists():
                await db.delete(state.app_shelf(m["path"].split("/")[1]))

    async def _trashed_chats(ws):
        rows = []
        for w in filter(None, (ws, state.team_chats(ws))):
            async for cid, data in state.list_chats(w):
                if at := data.get("deletedAt"):
                    rows.append({"id": f"chat:{cid}", "path": data.get("title") or cid, "kind": "chat",
                                 "by": "user", "deleted_at": at, "chat_id": cid})
        return rows

    @r.get("/trash")
    async def list_trash(ws: Workspace = ws_dep):
        """Files, apps and chats in one list, newest first. Listing is also the
        sweep: entries past TTL_DAYS go for good."""
        rows = await asyncio.to_thread(trash.list_trash, ws.root)
        cutoff = datetime.now(timezone.utc) - timedelta(days=trash.TTL_DAYS)
        for c in await _trashed_chats(ws):
            try:
                expired = datetime.fromisoformat(c["deleted_at"]) < cutoff
            except Exception:
                expired = True
            if expired:
                await state.delete_chat(state.chats_of(ws, c["chat_id"]), c["chat_id"])
            else:
                rows.append(c)
        rows.sort(key=lambda m: m["deleted_at"], reverse=True)
        return rows

    @r.post("/trash/{tid}/restore")
    async def restore_trash(tid: str, ws: Workspace = ws_dep, user: Any = user_dep):
        if row := await asyncio.to_thread(trash.take_row, ws.root, tid):   # an app's row the agent deleted, or a group of them
            meta, value = row
            rows = value if meta["path"].endswith("/") else {meta["path"]: value}

            async def back(key, v):   # never over a newer value: a row saved since keeps it
                db, k = state._route(ws, key)
                try: await db.put(k, v, meta=state.app_stamp(ws), create=True)
                except Conflict: return False
                return True
            try:
                await state._may_write_app(ws, user, meta["path"])
                put = await asyncio.gather(*(back(k, v) for k, v in rows.items()))
            except ValueError as e:
                raise HTTPException(status_code=403, detail=str(e))
            if not any(put):
                raise HTTPException(status_code=409, detail="Something new was saved there since, so this was not put back")
            await asyncio.to_thread(trash.purge, ws.root, tid)
            return {"ok": True, "path": meta["path"]}
        if tid.startswith("chat:"):
            cid = tid[5:]
            w = _chats(ws, cid)
            meta = await state.get_meta(w, cid)
            if meta is None:
                raise HTTPException(status_code=404, detail="Not found")
            meta.pop("deletedAt", None)
            await state.put_meta(w, cid, meta)
            return {"ok": True, "path": cid}
        try:
            path = await asyncio.to_thread(trash.restore, ws.root, tid)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Not found")
        if _commentable(path):
            await _comments(ws, "unshelve", tid, Path(path).as_posix())
        _catalog_drop(ws.root)
        await _kept(activity.restored(ws, tid, Path(path).as_posix(), activity.change(ws, "restored")))
        return {"ok": True, "path": path}

    @r.delete("/trash/{tid}")
    async def purge_trash(tid: str, ws: Workspace = ws_dep, user: Any = user_dep):
        if not await _admin(cycls_app, user, ws, volume, base):
            raise HTTPException(status_code=403, detail="Only workspace admins can delete forever")
        if tid.startswith("chat:"):
            await state.delete_chat(_chats(ws, tid[5:]), tid[5:])
            spill.purge(ws.root, tid[5:])
            return {"ok": True}
        try:
            meta = await asyncio.to_thread(trash.purge, ws.root, tid)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Not found")
        await _drop_app_data(ws, [meta])
        await _comments(ws, "drop", [tid])
        await _kept(activity.purged(ws, tid))
        await _kept(activity.audit(ws, activity.change(ws, "deleted_forever"), meta.get("path", "")))
        return {"ok": True}

    @r.delete("/trash")
    async def empty_trash(ws: Workspace = ws_dep, user: Any = user_dep):
        if not await _admin(cycls_app, user, ws, volume, base):
            raise HTTPException(status_code=403, detail="Only workspace admins can delete forever")
        gone = await asyncio.to_thread(trash.empty, ws.root)
        await _drop_app_data(ws, gone)
        await _comments(ws, "drop", [m["id"] for m in gone if m.get("id")])
        for c in await _trashed_chats(ws):
            await state.delete_chat(state.chats_of(ws, c["chat_id"]), c["chat_id"])
        await _kept(activity.purged(ws))
        await _kept(activity.audit(ws, activity.change(ws, "trash_emptied", count=len(gone)), ""))
        return {"ok": True}

    # ---- Who changed what (docs/rfc-file-metadata.md) ----

    @r.get("/files-info/{path:path}")
    async def file_info(path: str, ws: Workspace = ws_dep):
        target = _safe_path(ws.root, path)
        return await activity.info(ws, target.relative_to(Path(ws.root).resolve()).as_posix())

    @r.get("/files-check/{path:path}")
    async def file_check(path: str, ws: Workspace = ws_dep):
        """Is the file still there? A chat's link asks before the canvas opens it. One deleted since names the trash
        entry it can come back from while the trash keeps it: its own, or a folder deleted with it inside."""
        target = _safe_path(ws.root, path)
        if await asyncio.to_thread(target.exists):
            return {"exists": True}
        rel = target.relative_to(Path(ws.root).resolve()).as_posix()
        rows = await asyncio.to_thread(trash.list_trash, ws.root)
        return {"exists": False, "trash": next((m for m in rows if m.get("kind") in ("file", "dir")
                                                and (rel == m["path"] or rel.startswith(m["path"] + "/"))), None)}

    @r.put("/people/me")
    async def put_me(request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        data = await request.json()
        await activity.put_person(ws, data.get("name") or getattr(user, "name", None),
                                  data.get("image") or getattr(user, "image_url", None))
        return {"ok": True}

    def _audit_or_403(user):
        if not getattr(user, "org_id", None) or not _is_org_admin(user):
            raise HTTPException(403, "The audit log is for organization admins")
        return state.org_db(state.org_of(user), volume, base)

    @r.get("/audit")
    async def audit_log(request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        orgdb = _audit_or_403(user)
        events, nxt = await activity.audit_page(orgdb, ws, after=request.query_params.get("after") or None)
        return {"events": events, "next": nxt}

    @r.get("/audit.csv")
    async def audit_csv(ws: Workspace = ws_dep, user: Any = user_dep):
        orgdb = _audit_or_403(user)
        await _org_row(orgdb, user, "audit_exported", "", None)
        async def rows():
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow(["time", "person", "person id", "action", "target", "from", "workspace", "agent", "connector",
                        "detail", "ip", "client"])
            after = None
            while True:
                events, after = await activity.audit_page(orgdb, ws, after=after, limit=500)
                for e in events:
                    detail = " ".join(f"{k}={e[k]}" for k in ("audience", "format", "role", "how", "count", "scope", "tools") if e.get(k))
                    w.writerow([e.get("at"), e["by"].get("name", ""), e["by"].get("id", ""), e.get("action"), e.get("target"),
                                e.get("from", ""), e.get("ws_name") or e.get("ws", ""), e.get("agent", ""),
                                e.get("connector", ""), detail, e.get("ip", ""), e.get("client", "")])
                yield out.getvalue()
                out.seek(0); out.truncate()
                if not after:
                    return
        return StreamingResponse(rows(), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'})

    return r


# ---- Share ----

APP_DATA_MAX = 1_000_000   # per row: a list reads every one of them, so a value is not a payload
APP_LIST_MAX = 10_000      # a backstop, not a policy: apps below it are never cut
APP_FILES_MAX = 500        # data/ files an app's change check looks at: a stat each, on gcsfuse


def app_catalog_router(cycls_app, ws_dep, user_dep, volume, base):
    """Ready-made apps (`Web().apps(folder)`, docs/notes/apps.md "Ready-made apps"): what a workspace may install, one
    seen before it is, the install, and the look the workspace's apps wear. Removing one is deleting the app. What
    the gallery says about each comes from `.cms(apps=…)`, as last read well, else from each bundle's app.json."""
    r = APIRouter()
    folder = getattr(cycls_app, "apps_folder", None)
    if not folder:
        return r
    cms = getattr(getattr(cycls_app, "config", None), "cms", None) or {}
    read = {"at": 0.0, "rows": []}

    async def offered():
        if not cms.get("apps"):
            found = await asyncio.to_thread(catalog.bundles, folder)
            return found, [catalog.own_copy(s, b) for s, b in found.items()]
        if time.monotonic() - read["at"] > EXAMPLES_TTL:
            read["at"] = time.monotonic()
            try:
                read["rows"] = (await _cms_get(cms["apps"], cms.get("token"))).get("apps") or []
            except Exception as e:
                log("warn", chat_id=None, message=f"apps: the CMS read failed: {type(e).__name__}: {e}")
        found = await asyncio.to_thread(catalog.bundles, folder, [a["slug"] for a in read["rows"] if a.get("slug")])
        return found, [{**a, "picture": urljoin(cms["apps"], a["picture"]) if a.get("picture") else ""}
                       for a in read["rows"] if a.get("slug") in found]

    @r.get("/apps/catalog")
    async def listing(ws: Workspace = ws_dep, user: Any = user_dep):
        found, rows = await offered()
        states = await asyncio.to_thread(catalog.states, ws.root, rows, found)
        return {"admin": await _admin(cycls_app, user, ws, volume, base), "apps": [{**a, "state": s} for a, s in zip(rows, states)]}

    @r.get("/apps/catalog/{slug}/preview")
    async def preview(slug: str, ws: Workspace = ws_dep):
        """The bundle as it ships, which the canvas runs with no bridge: it shows its own example data."""
        found, _ = await offered()
        if slug not in found:
            raise HTTPException(status_code=404, detail="No such app")
        return FileResponse(found[slug] / "index.html", media_type="text/html", headers={"Cache-Control": "no-store"})

    @r.post("/apps/install")
    async def install(request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """Install one, or update one the catalog installed that nobody has changed since."""
        slug = str((await request.json() or {}).get("slug") or "")
        found, rows = await offered()
        row = next((a for a in rows if a["slug"] == slug), None)
        if row is None:
            raise HTTPException(status_code=404, detail="No such app")
        if not await _admin(cycls_app, user, ws, volume, base):
            raise HTTPException(status_code=403, detail="Only workspace admins can install apps")
        st = await asyncio.to_thread(catalog.state, ws.root, slug, found[slug], row)
        if st in ("taken", "changed"):
            raise HTTPException(status_code=409, detail="An app here already has that name" if st == "taken"
                                else "This app was changed here, so an update would undo that")
        if st == "available":   # a reused slug must not inherit a dead app's rows, as build_app does
            await state.apps_db(ws).delete(state.app_shelf(slug))
        m = await asyncio.to_thread(catalog.install, ws.root, slug, found[slug], row,
                                    lambda rel: trash.trash_path(ws.root, rel, by="user", reason="update"))
        _catalog_drop(ws.root)
        log("app", user=user, action="installed" if st == "available" else "updated", app=slug)
        return {"slug": slug, "entry": f"apps/{slug}/index.html", "app": m}

    @r.get("/apps/look")
    async def get_look(ws: Workspace = ws_dep, user: Any = user_dep):
        look = await state.apps_db(ws).get(".look")   # no slug has a dot: build_app's alphabet. None: each app's own
        return {"look": look if isinstance(look, dict) else None, "admin": await _admin(cycls_app, user, ws, volume, base)}

    @r.put("/apps/look")
    async def put_look(request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        if not await _admin(cycls_app, user, ws, volume, base):
            raise HTTPException(status_code=403, detail="Only workspace admins can change how its apps look")
        try:
            look = catalog.clean_look(await request.json())
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        await state.apps_db(ws).put(".look", look)
        return {"look": look}

    return r


def apps_router(cycls_app, ws_dep, user_dep, volume, base):
    """App data: the workspace's shelf, the viewer's own, and — for admins — everyone's."""
    r = APIRouter()

    def _manifest(ws, slug):
        try:
            return json.loads((Path(ws.root) / "apps" / slug / "app.json").read_text())
        except Exception:
            return {}

    async def _elevated(user, ws):
        """May this caller read other people's rows? `_admin` answers "is anyone
        above you?", which is yes-by-default where no ACL is configured — right
        for deleting an app, wrong for reading a colleague's. With workspaces off
        an org has no admin to be, and a personal account is alone in there."""
        if not getattr(getattr(cycls_app, "config", None), "workspaces", None):
            return not getattr(user, "org_id", None)
        return await _admin(cycls_app, user, ws, volume, base)

    async def _scope(slug, who, user, ws):
        """`who` -> a key builder for that audience, once the role allows it."""
        if who and who != "me" and not await _elevated(user, ws):
            raise HTTPException(403, "Only workspace admins reach other members' app data")
        kw = ({} if not who else {"user": state.actor_of(ws.subject)} if who == "me"
              else {"everyone": True} if who == "all" else {"user": who})

        def key(k):
            try:
                return state.app_shelf(slug, k, **kw)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return key

    async def _may_write(slug, k, who, user, ws):
        if not k.strip("/"):
            raise HTTPException(400, "key required")
        if who or _manifest(ws, slug).get("write") != "admin":
            return
        if not await _admin(cycls_app, user, ws, volume, base):
            raise HTTPException(403, "Only workspace admins can write this app's shared data")

    @r.get("/apps/{slug}/data")
    async def list_data(slug: str, prefix: str = "", who: str = "", limit: int = APP_LIST_MAX,
                        ws: Workspace = ws_dep, user: Any = user_dep):
        # items() is one GET per row, so an uncapped list is one request fanning
        # out over the whole shelf. Narrow with `prefix`.
        key = await _scope(slug, who, user, ws)
        cap = max(1, min(limit, APP_LIST_MAX))
        root, out, seen = key(""), [], 0
        async for k, v in state.apps_db(ws).items(prefix=key(prefix), limit=cap + 1):
            seen += 1
            if seen > cap:
                break
            rel = k[len(root):]
            if not who and rel.split("/")[0] == state.USER_MARK:
                continue
            owner, _, rest = rel.partition("/")
            out.append({"user": owner, "key": rest, "value": v} if who == "all" else {"key": rel, "value": v})
        # `seen`, not len(out): a shared list drops u/ rows, and reporting on
        # what survived would call a truncated page complete.
        return {"rows": out, "truncated": seen > cap}

    @r.get("/apps/{slug}/data/{k:path}")
    async def get_data(slug: str, k: str, who: str = "",
                       ws: Workspace = ws_dep, user: Any = user_dep):
        key = await _scope(slug, who, user, ws)
        v, version = await state.apps_db(ws).get_gen(key(k))
        if v is None:
            raise HTTPException(404, "Not found")
        return {"value": v, "version": version}

    @r.put("/apps/{slug}/data/{k:path}")
    async def put_data(slug: str, k: str, request: Request, who: str = "",
                       version: Optional[str] = None,
                       ws: Workspace = ws_dep, user: Any = user_dep):
        body = await request.body()
        if len(body) > APP_DATA_MAX:
            raise HTTPException(413, "Value too large")
        key = await _scope(slug, who, user, ws)
        await _may_write(slug, k, who, user, ws)
        try:
            value = json.loads(body)
        except ValueError:
            raise HTTPException(400, "Body must be JSON")
        # No `version` is last-write-wins, which is what `set` means. With one,
        # the write lands only if nothing changed — "" meaning it must be new.
        cond = {} if version is None else ({"create": True} if version == "" else {"gen": version})
        try:
            # Who wrote it rides with the row, from the sign-in: the app cannot name anyone else.
            gen = await state.apps_db(ws).put(key(k), value, meta=state.app_stamp(ws), **cond)
        except Conflict:
            raise HTTPException(412, "changed since it was read")
        await _noted(ws, slug, who)
        # The new version, so an open app knows this change is its own and not someone else's.
        return {"ok": True, "version": gen}

    @r.delete("/apps/{slug}/data/{k:path}")
    async def delete_data(slug: str, k: str, who: str = "",
                          ws: Workspace = ws_dep, user: Any = user_dep):
        key = await _scope(slug, who, user, ws)
        await _may_write(slug, k, who, user, ws)
        await state.apps_db(ws).delete(key(k))
        await _noted(ws, slug, who)
        return {"ok": True}

    async def _noted(ws, slug, who):
        """The team's record of a change to shared data, or an admin's to a member's; a person's own rows stay theirs."""
        if who != "me":
            await _kept(activity.app_data(ws, slug))

    @r.get("/apps/{slug}/versions")
    async def data_versions(slug: str, ws: Workspace = ws_dep, user: Any = user_dep):
        """What an open app polls to learn that its data changed — by the agent, a teammate or
        another tab — without reading any of it: one listing of the shared shelf (no bodies), and
        the files under its data/ folder by size and time. Members' own rows are left out.
        `who` says, from the same listing, who last wrote each key and when (and the agent, when
        it wrote for them); a row written before rows carried it has none."""
        key = await _scope(slug, "", user, ws)
        root = key("")
        rows = await state.apps_db(ws).versions(prefix=root, meta=True)
        keys, who = {}, {}
        for k, (v, meta) in rows.items():
            rel = k[len(root):]
            if rel and rel.split("/")[0] != state.USER_MARK:
                keys[rel] = v
                if meta.get("by"):
                    who[rel] = {f: meta[f] for f in ("by", "at", "agent") if meta.get(f)}
        files, folder = {}, Path(ws.root) / "apps" / slug / "data"

        def walk():
            for dirpath, dirs, names in os.walk(folder):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for n in sorted(names):
                    if len(files) >= APP_FILES_MAX: return True
                    try: st = os.stat(os.path.join(dirpath, n))
                    except OSError: continue
                    rel = os.path.relpath(os.path.join(dirpath, n), folder.parent).replace(os.sep, "/")
                    files[rel] = f"{st.st_mtime_ns:x}-{st.st_size:x}"
            return False

        cut = await asyncio.to_thread(walk) if folder.is_dir() else False
        return {"keys": keys, "who": who, "files": files, "truncated": cut}

    return r


# ---- Live polls (a deck's poll slides, run in present mode) ----
#
# Several instances, so nothing lives in memory: each vote is a create-only record (a second
# is a 409), the tally one listing cached for a second. Polls live in the presenter's store.

POLL_VOTES_PER_MINUTE = 1000   # per address per instance: a hall on one Wi-Fi is one address
_poll_hits = {}
_poll_tallies = {}           # (store, deck, session) → (monotonic time, tally)


def _poll_key(deck):
    return "polls/" + hashlib.sha1(deck.encode()).hexdigest()[:16]


def _poll_deck(value):
    deck = str(value or "")
    if not deck.endswith(".fig") or ".." in deck.split("/") or deck.startswith("/") or len(deck) > 400:
        raise HTTPException(400, "deck must be a design's path")
    return deck


def _vote_budget(address):
    now = int(time.time() // 60)
    minute, n = _poll_hits.get(address, (now, 0))
    if minute != now: minute, n = now, 0
    _poll_hits[address] = (minute, n + 1)
    if len(_poll_hits) > 10_000: _poll_hits.clear()
    return n < POLL_VOTES_PER_MINUTE


async def _poll_tally(ws, deck, session, n, fresh=False):
    key = (getattr(ws, "path", ""), deck, session)
    hit = _poll_tallies.get(key)
    if hit and not fresh and time.monotonic() - hit[0] < 1:
        return hit[1]
    counts = [0] * n
    async for _, meta in DB(ws).scan(prefix=f"{_poll_key(deck)}/{session}/v/"):
        try:
            i = int((meta or {}).get("opt"))
        except (TypeError, ValueError):
            continue
        if 0 <= i < n:
            counts[i] += 1
    tally = {"session": session, "counts": counts, "total": sum(counts)}
    if len(_poll_tallies) > 2_000: _poll_tallies.clear()
    _poll_tallies[key] = (time.monotonic(), tally)
    return tally


EXAMPLES_TTL = 300   # seconds the gallery's resolved cards are served before the pills are read again


async def _cms_get(url, token=None):
    """One of the CMS's reads an agent names in `.cms(…)`: its example gallery, its apps."""
    import httpx
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    r.raise_for_status()
    return r.json()


async def find_share(user, token, ws_q, mode, volume, base):
    """Find the share row in whichever of the owner's workspaces minted it.
    Minted URLs carry `?ws=`; bare legacy links fall back to the owner's
    personal workspace, then General. Audience is NOT checked here."""
    candidates = [ws_q] if ws_q else ([personal_ws(user), "t-shared"] if mode else [None])
    for ws_id in candidates:
        try:
            ws_owner = workspace(user, volume, base=base, ws=ws_id)
        except ValueError:
            break
        row = await state.find_share(ws_owner, token)
        if row is not None:
            return ws_owner, row
    return None


async def public_share(user, token, ws_q, mode, volume, base):
    """A link anyone may open — its owner's workspace, its row and its title (the chat's, or the file's name) — else
    None: what the link's page and its social card may say to someone who isn't signed in."""
    found = await find_share(user, token, ws_q, mode, volume, base)
    if found is None or not state.share_allows(found[1], None):
        return None
    ws_owner, row = found
    if row["path"].startswith("file/"):
        return ws_owner, row, row["path"].rsplit("/", 1)[-1]
    meta = await state.get_meta(ws_owner, row["path"][5:])
    return None if meta is None else (ws_owner, row, meta.get("title", ""))


async def _picture(ws, path):
    """A file as one picture (PNG or JPEG bytes) for a social card, else None: a picture as it is; a PDF's, an Office
    file's or a design's first page, through their previews' caches."""
    try:
        src, ext = resolve_path(ws.root, path), path.rpartition(".")[2].lower()
        if ext in ("png", "jpg", "jpeg"):
            data = await asyncio.to_thread(src.read_bytes)
            return data if len(data) <= 5 << 20 else None
        if _design_doc(path):
            return (await _design_export(ws.root, src, "png", ws.subject))[0].read_bytes()
        if office.convertible(path):
            src = await _office_pdf(ws.root, src, ws.subject)
        elif ext != "pdf":
            return None
        page = await pdf.extract(src, 1, 1)
        return base64.b64decode(page[0]["source"]["data"]) if isinstance(page, list) else None
    except Exception:   # gone, or its preview's service down: the card shows the title instead
        return None


async def share_words(ws_owner, row):
    """What a public link's card shows besides its title: the question, and the shared file, else the last file the
    chat made that makes a picture, as one picture."""
    ask, files = "", [row["path"][5:]]
    if row["path"].startswith("chat/"):
        ui = to_ui_messages(await state.load_messages(ws_owner, row["path"][5:]))
        ask = next((m.get("content", "") for m in ui if m.get("role") == "user"), "")
        files = canvas_files(ui)[::-1]
    for f in files:
        if picture := await _picture(ws_owner, f):
            return ask, picture
    return ask, None


def share_router(cycls_app, ws_dep, user_dep, volume, base):
    r = APIRouter()
    bearer_scheme = HTTPBearer(auto_error=False)
    mode = getattr(getattr(cycls_app, "config", None), "workspaces", None)

    def _locate(user: str, token: str, ws_q=None):
        return find_share(user, token, ws_q, mode, volume, base)

    async def _resolve_or_403(user: str, token: str, bearer, ws_q=None):
        """404 no such share · 401 audience needs a viewer we couldn't identify
        (sign in) · 403 identified but outside the audience. The client needs
        these apart: 401 is recoverable by signing in, 403 never is."""
        from cycls._app.auth import authenticate
        requester = None
        if bearer and cycls_app._auth_provider is not None:
            try:
                requester = authenticate(cycls_app._auth_provider, cycls_app.prod, bearer.credentials)
            except Exception as e:
                # Silently dropping this made every cause look like a dead link.
                log("warn", chat_id=None, message=f"share token rejected: {type(e).__name__}: {e}")
        found = await _locate(user, token, ws_q)
        if found is None:
            raise HTTPException(404, "This link doesn't exist")
        ws_owner, row = found
        if not state.share_allows(row, requester):
            if requester is None:
                raise HTTPException(401, "Sign in to view this")
            raise HTTPException(403, "This link isn't shared with your account")
        return found

    # ---- Owner side ----

    @r.post("/share")
    async def create_share(request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        data = await request.json()
        path = data.get("path")
        if not (path and (path.startswith("chat/") or path.startswith("file/"))):
            raise HTTPException(400, "path must be 'chat/<id>' or 'file/<path>'")
        if path.startswith("chat/") and (await state.get_meta(ws, path[5:])) is None:
            raise HTTPException(404, "Chat not found")
        token = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(10))   # no _: chat apps can read it as italics
        url = _share_url(ws, token)
        await short_links(volume, base).put(token, {"url": url}, create=True)   # create: a code never points at two links
        row = {"path": path, "audience": data.get("audience", "public"),
               "shared_at": datetime.now(timezone.utc).isoformat(), "short": f"/shared/{token}"}
        # Author fields are flat str:str so the row stays meta-eligible (O(1) scan).
        for k in ("author_name", "author_image_url", "author_org_name", "author_org_image_url"):
            if (v := data.get(k)): row[k] = v
        await DB(ws).put(f"share/{token}", row, meta=row)
        await _kept(activity.audit(ws, {**activity.change(ws, "shared"), "audience": row["audience"]}, path))
        return {"token": token, "url": url, **row}

    @r.get("/share")
    async def list_shares(ws: Workspace = ws_dep):
        # Two LIST calls regardless of N: shares + chat indexes.
        db = DB(ws)
        chat_titles = {k.split("/")[1]: m.get("title", "")
                       async for k, m in db.scan(glob="chat/*/index")}
        out = []
        async for key, meta in db.scan(prefix="share/"):
            token = key[6:]
            if not meta.get("path"):   # meta channel wiped (gcsfuse move) — body is canonical
                body = await db.get(key)
                if isinstance(body, dict) and body.get("path"):
                    meta = body
                    await db.put(key, body, meta={k: v for k, v in body.items() if isinstance(v, str)})
            path = meta.get("path", "")
            if path.startswith("chat/"):
                title = chat_titles.get(path[5:], "")
            else:
                title = path[5:]
            out.append({"token": token, "url": _share_url(ws, token), "title": title, **meta})
        out.sort(key=lambda s: s.get("shared_at", ""), reverse=True)
        return out

    @r.patch("/share/{token}")
    async def change_share(token: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """Who can open it, changed: the link stays the same."""
        audience = (await request.json()).get("audience")
        if audience != "public" and audience != f"org:{getattr(user, 'org_id', None)}":
            raise HTTPException(400, "audience is 'public' or your organization's")
        row = await DB(ws).get(f"share/{token}")
        if not row:
            raise HTTPException(404, "No such link")
        row = {**row, "audience": audience}
        await DB(ws).put(f"share/{token}", row, meta={k: v for k, v in row.items() if isinstance(v, str)})
        await _kept(activity.audit(ws, {**activity.change(ws, "shared"), "audience": audience}, row.get("path")))
        return {"token": token, "url": _share_url(ws, token), **row}

    @r.delete("/share/{token}")
    async def revoke_share(token: str, ws: Workspace = ws_dep):
        row = await DB(ws).get(f"share/{token}")
        await DB(ws).delete(f"share/{token}")
        if row:
            await short_links(volume, base).delete(token)
            await _kept(activity.audit(ws, activity.change(ws, "unshared"), row.get("path")))
        return {"ok": True}

    # ---- Viewer side ----

    @r.get("/share/{user}/{token}/data")
    async def resolve_share(
        user: str, token: str, ws: Optional[str] = None,
        bearer: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ):
        ws_owner, row = await _resolve_or_403(user, token, bearer, ws)
        path = row["path"]
        common = {k: row[k] for k in
                  ("shared_at", "author_name", "author_image_url", "author_org_name", "author_org_image_url")
                  if k in row}
        suffix = f"?ws={ws_owner.ws}" if ws_owner.ws else ""
        if path.startswith("chat/"):
            chat_id = path[5:]
            meta = await state.get_meta(ws_owner, chat_id)
            if meta is None:
                raise HTTPException(404, "Chat not found")
            messages = to_ui_messages(await state.load_messages(ws_owner, chat_id))
            for m in messages:
                for att in m.get("attachments") or []:
                    if ap := att.get("path"):
                        att["url"] = f"/share/{user}/{token}/file/{ap}{suffix}"
            return {"type": "chat", "id": chat_id, "title": meta.get("title", ""),
                    "messages": messages, **common}
        return {"type": "file", "path": path[5:],
                "url": f"/share/{user}/{token}/file/{path[5:]}{suffix}", **common}

    async def _covered(user, token, file_path, bearer, ws_q):
        """The owner's workspace, when the share covers file_path: the share's file (file share), or part of its
        chat's shareable surface — an attachment, or a canvas artifact the conversation produced (the shared page
        shows the chat WITH its output)."""
        ws_owner, row = await _resolve_or_403(user, token, bearer, ws_q)
        path = row["path"]
        if path.startswith("file/"):
            if file_path != path[5:]:
                raise HTTPException(403, "Path not in this share")
        else:
            ui = to_ui_messages(await state.load_messages(ws_owner, path[5:]))
            allowed = {att.get("path") for m in ui
                       for att in (m.get("attachments") or []) if att.get("path")}
            allowed.update(canvas_files(ui))
            if file_path not in allowed:
                raise HTTPException(403, "Not an attachment of this share")
        return ws_owner

    # A shared workbook or Word document opens in Cycls Sheets / Docs, view only: whether it may (the owner's
    # organisation has the editor) and what the editor opens, the owner's routes' answers for a file the share
    # covers. The editor is never sent a save route; the read is cached by version, so viewers cost one read each.
    @r.get("/share/{user}/{token}/office/{product}")
    async def shared_office(
        user: str, token: str, product: str, path: str, ws: Optional[str] = None,
        bearer: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ):
        view = office_views().get(product)
        if view is None:
            raise HTTPException(404, "No such editor")
        return await view["check"](await _covered(user, token, path, bearer, ws), path)

    @r.get("/share/{user}/{token}/office/{product}/open")
    async def shared_office_open(
        user: str, token: str, product: str, path: str, ws: Optional[str] = None,
        bearer: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ):
        view = office_views().get(product)
        if view is None:
            raise HTTPException(404, "No such editor")
        return await view["open"](await _covered(user, token, path, bearer, ws), path, mirror=False)

    @r.get("/share/{user}/{token}/file/{file_path:path}")
    async def shared_attachment(
        user: str, token: str, file_path: str, request: Request, ws: Optional[str] = None,
        bearer: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ):
        ws_owner = await _covered(user, token, file_path, bearer, ws)
        # ?as=slides / ?as=pdf preview an Office file (read-only — shares aren't
        # editable). Same convert+cache path as get_file, over the owner's
        # workspace. Presentations get the slide viewer; everything else, PDF.
        as_ = request.query_params.get("as")
        # a shared deck presents like the owner's; the .fig it names stays in the owner's workspace
        if as_ in _DESIGN_AS and _design_doc(file_path):
            try:
                target = resolve_path(ws_owner.root, file_path)
            except ValueError:
                raise HTTPException(403, "Path traversal denied")
            if not target.is_file():
                raise HTTPException(404, "File not found")
            return await _design_response(ws_owner.root, target, as_, ws_owner.subject,
                                          request.query_params.get("page"))
        # A shared composition is a download: never run as a page on this origin, never sent
        # through the video service for someone else. To share a video, share its MP4.
        if _composition(file_path):
            try:
                target = resolve_path(ws_owner.root, file_path)
            except ValueError:
                raise HTTPException(403, "Path traversal denied")
            if not target.is_file():
                raise HTTPException(404, "File not found")
            return FileResponse(target, filename=target.name, media_type="application/octet-stream", headers=_NO_CACHE)
        if as_ in ("slides", "pdf") and office.convertible(file_path):
            try:
                target = resolve_path(ws_owner.root, file_path)
            except ValueError:
                raise HTTPException(403, "Path traversal denied")
            if not target.is_file():
                raise HTTPException(404, "File not found")
            try:
                if as_ == "slides" and office.presentation(file_path):
                    slides = await _office_slides(ws_owner.root, target, ws_owner.subject)
                    return FileResponse(slides, media_type="application/json", headers=_NO_CACHE)
                pdf = await _office_pdf(ws_owner.root, target, ws_owner.subject)
            except office.Unavailable as e:
                raise HTTPException(415, str(e))
            return FileResponse(pdf, media_type="application/pdf", headers=_NO_CACHE)
        return _serve_file(ws_owner.root, file_path)

    # ---- Examples (curated public shares — the empty-screen gallery) ----

    _examples_cache = {"at": 0.0, "data": None, "cms": None}

    async def _example_groups():
        """The gallery's pills: the code's (`.examples()`), else the CMS's (`.cms(examples=…)`), as last read
        well, so a CMS down for a while still shows a gallery. None while there is none to show."""
        cfg = getattr(cycls_app, "config", None)
        if groups := getattr(cfg, "examples", None):
            return groups
        cms = getattr(cfg, "cms", None) or {}
        if cms.get("examples"):
            try:
                _examples_cache["cms"] = [
                    {"label": (p.get("label") or {}).get("en", ""), "label_ar": (p.get("label") or {}).get("ar") or None,
                     "urls": [{**c, "thumbnail": urljoin(cms["examples"], c["thumbnail"])} if c.get("thumbnail") else c
                              for c in p.get("cards") or []]}   # a CMS upload is its /files/…: the CMS's own address
                    for p in (await _cms_get(cms["examples"], cms.get("token"))).get("pills") or []]
            except Exception as e:
                log("warn", chat_id=None, message=f"examples: the CMS read failed: {type(e).__name__}: {e}")
        return _examples_cache["cms"]

    async def _example_card(entry):
        """One configured entry → a gallery card, or None (bad URL, dead
        token, non-public, not a chat). A {video, title} entry is a tutorial
        card and needs no resolution — the FE previews the clip and plays it
        in-page. A card that describes itself (a CMS library's: its title,
        request, format and «Make one like this» template, each {en, ar}) is
        taken as it is, its chat never read. Author fields are deliberately
        absent: examples read as product showcase, not user content."""
        if isinstance(entry, str):
            entry = {"share": entry}
        pic = {"thumbnail": entry["thumbnail"]} if entry.get("thumbnail") else {}
        if entry.get("video"):
            return {"video": entry["video"], "title": entry.get("title", ""), **pic}
        if entry.get("title") and entry.get("share"):
            def en_ar(v):
                v = v if isinstance(v, dict) else {"en": v or ""}
                return (v.get("en") or v.get("ar") or ""), (v.get("ar") or None)
            (title, title_ar), (template, template_ar) = en_ar(entry["title"]), en_ar(entry.get("template"))
            share = entry["share"]
            return {"share": share + ("&" if "?" in share else "?") + "example=1", "title": title, "title_ar": title_ar,
                    "prompt": entry.get("prompt", ""), "kind": entry.get("kind"),
                    "template": template or None, "template_ar": template_ar, **pic}
        url = entry.get("share", "")
        parts = urlsplit(url)
        seg = parts.path.strip("/").split("/")
        if len(seg) == 2 and seg[0] == "shared" and (to := await short_links(volume, base).get(seg[1])):
            parts = urlsplit(to["url"])
            seg = parts.path.strip("/").split("/")
        if len(seg) != 3 or seg[0] != "shared":
            log("warn", chat_id=None, message=f"examples: not a share URL: {url}")
            return None
        user, token = seg[1], seg[2]
        ws_q = (parse_qs(parts.query).get("ws") or [None])[0]
        found = await _locate(user, token, ws_q)
        if found is None:
            log("warn", chat_id=None, message=f"examples: share not found: {url}")
            return None
        ws_owner, row = found
        if row.get("audience", "public") != "public" or not row.get("path", "").startswith("chat/"):
            log("warn", chat_id=None, message=f"examples: needs a public chat share: {url}")
            return None
        chat_id = row["path"][5:]
        meta = await state.get_meta(ws_owner, chat_id)
        if meta is None:
            return None
        messages = to_ui_messages(await state.load_messages(ws_owner, chat_id))
        prompt = next((m.get("content", "") for m in messages if m.get("role") == "user"), "")
        suffix = f"?ws={ws_owner.ws}" if ws_owner.ws else ""
        file = None
        if produced := canvas_files(messages):
            fp = produced[-1]   # the conversation's final artifact
            file = {"path": fp, "name": fp.split("/")[-1],
                    "url": f"/share/{user}/{token}/file/{fp}{suffix}"}
        sep = "&" if suffix else "?"
        return {"share": f"/shared/{user}/{token}{suffix}{sep}example=1",
                "title": meta.get("title", ""), "prompt": prompt, "file": file, **pic}

    @r.get("/examples")
    async def examples(response: Response):
        """Resolved example cards for the gallery. Public — this is what the
        signed-out empty screen renders. Cached like /explore: the cards only
        move when the operator re-curates (in code or the CMS) or the source chats change."""
        response.headers["Cache-Control"] = "public, max-age=300"
        if _examples_cache["data"] is None or time.time() - _examples_cache["at"] > EXAMPLES_TTL:
            groups = await _example_groups()
            if groups is None:   # none configured, or a CMS that hasn't answered yet: asked again next time
                return _examples_cache["data"] or {"categories": []}
            cats = []
            for g in groups:
                items = [c for u in g.get("urls", []) if (c := await _example_card(u))]
                if items:
                    cats.append({"label": g.get("label", ""), "label_ar": g.get("label_ar"),
                                 "items": items})
            _examples_cache.update(at=time.time(), data={"categories": cats})
        return _examples_cache["data"]

    @r.post("/share/{user}/{token}/fork")
    async def fork_share(user: str, token: str, ws: Optional[str] = None,
                         forker: Any = user_dep, ws_fork: Workspace = ws_dep):
        # `forker` is already authenticated (user_dep), so it IS the requester.
        found = await _locate(user, token, ws)
        if found is None:
            raise HTTPException(404, "This link doesn't exist")
        ws_source, row = found
        if not state.share_allows(row, forker):
            raise HTTPException(403, "This link isn't shared with your account")
        if not row["path"].startswith("chat/"):
            raise HTTPException(400, "Only chat shares can be forked")
        source_id = row["path"][5:]
        meta = await state.get_meta(ws_source, source_id)
        if meta is None:
            raise HTTPException(404, "Chat not found")
        raw = await state.load_messages(ws_source, source_id)
        new_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        await state.put_meta(ws_fork, new_id, {
            **{k: v for k, v in meta.items() if k not in ("id", "createdAt", "updatedAt")},
            "id": new_id, "createdAt": now, "updatedAt": now,
            "forked_from": f"{user}/{source_id}",
        })
        await state.append_messages(ws_fork, new_id, raw, 0)
        # The fork gets the conversation's whole surface: attachments AND the
        # canvas artifacts it produced, so "continue" lands with the output
        # sitting in the forker's workspace, ready to iterate on.
        ui = to_ui_messages(raw)
        paths = [ap for m in ui for att in (m.get("attachments") or []) if (ap := att.get("path"))]
        paths += canvas_files(ui)
        for ap in dict.fromkeys(paths):
            try:
                src = resolve_path(ws_source.root, ap)
                dst = resolve_path(ws_fork.root, ap)
                # a fork only ADDS: overwriting is an arbitrary write from a public link, and
                # AGENT.md reaches the system prompt, so it is never copied at all
                if not src.is_file() or dst.exists() or Path(ap).name.lower() == "agent.md":
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            except Exception:
                pass
        return {"id": new_id}

    # ---- Live polls: the presenter ----

    @r.post("/polls")
    async def open_poll(request: Request, ws: Workspace = ws_dep):
        """Open (or restart) a deck's poll: a fresh session, so earlier votes don't count."""
        data = await request.json()
        deck = _poll_deck(data.get("deck"))
        question = str(data.get("question") or "").strip()[:300]
        options = [str(o).strip()[:120] for o in (data.get("options") or []) if str(o).strip()][:6]
        if not question or len(options) < 2:
            raise HTTPException(400, "a poll needs a question and 2–6 options")
        current = {"deck": deck, "slide": int(data.get("slide") or 0), "question": question, "options": options,
                   "session": secrets.token_hex(8), "open": True, "opened_at": datetime.now(timezone.utc).isoformat()}
        await DB(ws).put(f"{_poll_key(deck)}/current", current)
        return current

    @r.post("/polls/close")
    async def close_poll(request: Request, ws: Workspace = ws_dep):
        """Close the poll `session` names — never one opened since, which a late close would end."""
        data = await request.json()
        key = f"{_poll_key(_poll_deck(data.get('deck')))}/current"
        current, gen = await DB(ws).get_gen(key)
        if current and current.get("open") and data.get("session") in (None, current.get("session")):
            try:
                await DB(ws).put(key, {**current, "open": False}, gen=gen)
            except Conflict:
                pass   # a poll opened meanwhile: it stays open
        return {"ok": True}

    @r.get("/polls/results")
    async def poll_results(deck: str, session: str, ws: Workspace = ws_dep):
        deck = _poll_deck(deck)
        current = await DB(ws).get(f"{_poll_key(deck)}/current") or {}
        if current.get("session") != session:
            raise HTTPException(404, "no such poll")
        return await _poll_tally(ws, deck, session, len(current.get("options") or []))

    # ---- Live polls: the audience, through the deck's share link ----

    def _shared_deck(row):
        path = (row or {}).get("path", "")
        if not (path.startswith("file/") and path.endswith(".fig")):
            raise HTTPException(404, "This link isn't a deck")
        return path[5:]

    @r.get("/share/{user}/{token}/poll")
    async def shared_poll(
        user: str, token: str, ws: Optional[str] = None,
        bearer: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ):
        """The poll the presenter has open on this deck, if any."""
        ws_owner, row = await _resolve_or_403(user, token, bearer, ws)
        current = await DB(ws_owner).get(f"{_poll_key(_shared_deck(row))}/current")
        if not current or not current.get("open"):
            return {"open": False}
        return {k: current[k] for k in ("open", "session", "question", "options", "slide")}

    @r.post("/share/{user}/{token}/poll/vote")
    async def shared_vote(
        request: Request, user: str, token: str, ws: Optional[str] = None,
        bearer: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ):
        """One vote per voter per session — create-only, so a second is a 409."""
        if not _vote_budget(request.client.host if request.client else "?"):
            raise HTTPException(429, "Too many votes from here — wait a minute")
        raw = await request.body()
        if len(raw) > 2048:
            raise HTTPException(413, "vote too large")
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise HTTPException(400, "not JSON")
        ws_owner, row = await _resolve_or_403(user, token, bearer, ws)
        deck = _shared_deck(row)
        current = await DB(ws_owner).get(f"{_poll_key(deck)}/current")
        if not current or not current.get("open") or data.get("session") != current.get("session"):
            raise HTTPException(409, "This poll has closed")
        option, voter = data.get("option"), str(data.get("voter") or "")
        if not isinstance(option, int) or isinstance(option, bool) or not 0 <= option < len(current["options"]):
            raise HTTPException(400, "pick one of the options")
        if not re.fullmatch(r"[0-9a-f]{32}", voter):
            raise HTTPException(400, "bad voter")
        try:
            await DB(ws_owner).put(f"{_poll_key(deck)}/{current['session']}/v/{voter}", {"opt": option},
                                   meta={"opt": str(option)}, create=True)
        except Conflict:
            raise HTTPException(409, "You've already voted")
        return await _poll_tally(ws_owner, deck, current["session"], len(current["options"]), fresh=True)

    @r.get("/share/{user}/{token}/poll/results")
    async def shared_poll_results(
        user: str, token: str, session: str, ws: Optional[str] = None,
        bearer: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    ):
        ws_owner, row = await _resolve_or_403(user, token, bearer, ws)
        deck = _shared_deck(row)
        current = await DB(ws_owner).get(f"{_poll_key(deck)}/current") or {}
        if current.get("session") != session:
            raise HTTPException(404, "no such poll")
        return await _poll_tally(ws_owner, deck, session, len(current.get("options") or []))

    return r


def _share_url(ws, token):
    """Viewer URL for a share — carries the minting workspace so the viewer
    endpoints can find the row without guessing."""
    return f"/shared/{ws.subject}/{token}" + (f"?ws={ws.ws}" if ws.ws else "")


def short_links(volume, base):
    """Where each short link (/shared/<code>) points, for the whole deployment: the long link made with it."""
    return DB(workspace("cycls", volume, base=base, slot=".links"))


def _serve_file(root, file_path):
    try:
        target = resolve_path(root, file_path)
    except ValueError:
        raise HTTPException(403, "Path traversal denied")
    if not target.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(target, headers=_NO_CACHE)


def _zip_dir(dir_path):
    """Stream a directory back as a .zip (skips hidden/.db entries). Built to a
    temp file, then served and cleaned up — avoids holding it all in memory."""
    import zipfile, tempfile
    from starlette.background import BackgroundTask
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp.close()
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in dir_path.rglob("*"):
            if f.is_file() and not any(p.startswith(".") for p in f.relative_to(dir_path).parts):
                zf.write(f, f.relative_to(dir_path.parent))   # keep the folder as the top dir
    return FileResponse(tmp.name, filename=f"{dir_path.name}.zip", media_type="application/zip",
                        headers=_NO_CACHE, background=BackgroundTask(lambda: os.unlink(tmp.name)))


# ---- Workspaces (registry + members — docs/workspaces.md) ----

def workspaces_router(cycls_app, user_dep, volume, base):
    """Workspace lifecycle + member management. Content access control lives in
    `resolve_ws_id`; this router owns create/rename/delete and the ACL rows."""
    r = APIRouter()
    mode = getattr(getattr(cycls_app, "config", None), "workspaces", None)

    def _orgdb(user):
        return state.org_db(state.org_of(user), volume, base)

    def _name_or_400(data):
        name = (data.get("name") or "").strip()
        if not 1 <= len(name) <= 80:
            raise HTTPException(400, "name must be 1-80 characters")
        return name

    def _icon_or_400(data):
        """Workspace icon — exactly one emoji (ZWJ sequences, flags, skin
        tones, keycaps included). Validated server-side so every client shares
        one icon vocabulary regardless of its picker UI. Loosen deliberately
        if icons ever grow beyond emoji (e.g. uploaded image URLs)."""
        icon = data.get("icon")
        if icon and (not isinstance(icon, str) or len(icon) > 64 or not _is_emoji(icon)):
            raise HTTPException(400, "icon must be a single emoji")
        return icon

    async def _reserved_name_or_409(orgdb, name, exclude=None):
        """Team names are labels, not addresses: workspaces are id-addressed
        and visibility is membership-scoped, so duplicates are allowed (an
        org-wide check would also leak hidden workspaces' existence). Only
        the two names in everyone's list are reserved — Personal and the
        General workspace's current name. Casefold: Arabic has no case."""
        if name.casefold() == "personal":
            raise HTTPException(409, "A workspace with this name already exists")
        if exclude != "t-shared":
            general = await orgdb.get("workspaces/t-shared")
            if general and (general.get("name") or "").casefold() == name.casefold():
                raise HTTPException(409, "A workspace with this name already exists")

    async def _role_or_404(user, ws_id):
        role = await state.resolve_role(user, ws_id, _orgdb(user))
        if role is None:
            raise HTTPException(404, "Workspace not found")
        return role

    async def _manager_or_403(user, ws_id):
        if not ws_id.startswith("t-"):
            raise HTTPException(404, "Workspace not found")
        if await _role_or_404(user, ws_id) not in ("owner", "admin"):
            raise HTTPException(403, "Managing this workspace requires owner or admin")

    async def _mine(user):
        """The workspaces `user` may enter: Personal, the teams they are a member of, General unless excluded.
        Two LISTs total — my member rows and the registry — joined in memory; per-team gets would be 2K
        roundtrips on object storage."""
        orgdb = _orgdb(user)
        out = [{"id": f"u-{user.id}", "name": "Personal", "type": "personal", "role": "owner"}]
        members = {k.split("/")[1]: m async for k, m in orgdb.scan(glob=f"members/*/{user.id}")}
        regs = {k.split("/")[-1]: row async for k, row in orgdb.scan(prefix="workspaces/")}
        for ws_id, member in members.items():
            reg = regs.get(ws_id)
            if reg and not reg.get("builtin") and member.get("role") != "excluded":
                out.append({**reg, "role": member.get("role")})
        # General: every org member by default; admins immune to exclusion.
        if getattr(user, "org_id", None) and (reg := regs.get("t-shared")) and reg.get("builtin"):
            if _is_org_admin(user):
                out.append({**reg, "role": "admin"})
            elif members.get("t-shared", {}).get("role") != "excluded":
                out.append({**reg, "role": "editor"})
        return out

    @r.get("/workspaces")
    async def list_workspaces(request: Request, user: Any = user_dep):
        await state.ensure_general(user, volume, base)
        orgdb = _orgdb(user)
        out = [{"id": f"u-{user.id}", "name": "Personal", "type": "personal", "role": "owner"}]
        if _is_org_admin(user) and request.query_params.get("all") is not None:
            # Lifecycle view (offboarding): every team workspace + every personal
            # dir. Names/ids only — content stays behind the owner-only check.
            async for _, row in orgdb.scan(prefix="workspaces/"):
                out.append({**row, "role": "admin"})
            ws_dir = Path(volume) / state.org_of(user) / "ws"
            dirs = await asyncio.to_thread(
                lambda: [e.name for e in os.scandir(ws_dir) if e.is_dir()] if ws_dir.is_dir() else [])
            out += [{"id": d, "name": d[2:], "type": "personal", "role": None}
                    for d in sorted(dirs) if d.startswith("u-") and d != f"u-{user.id}"]
            return out
        return await _mine(user)

    @r.get("/search")
    async def search_everywhere(request: Request, user: Any = user_dep):
        """Chats by title, files by path, apps by name, in every workspace you may enter (or the one `ws` names, the
        list of workspaces still whole), each hit naming its workspace so opening it can go there; the one you're in
        (X-Workspace) first. Only what you can open: your
        own chats in each workspace and its team chats, never a teammate's own; each team workspace passes the
        same check every other request makes (resolve_ws_id). A blank query: the latest chats, and files and apps
        as they come. A workspace whose files aren't indexed yet is searched for them next time."""
        await state.ensure_general(user, volume, base)
        q = request.query_params.get("q", "")
        tokens = _norm(q).split()
        hit = lambda text: all(t in _norm(text or "") for t in tokens)
        here = request.headers.get("x-workspace") or f"u-{user.id}"
        only = request.query_params.get("ws")
        mine = []
        for w in await _mine(user):
            try:
                if await resolve_ws_id(user, w["id"], mode, volume, base) == w["id"]:
                    mine.append(w)
            except HTTPException:
                pass

        async def one(w):
            ws = workspace(user, volume, base=base, ws=w["id"])
            chats = [{"id": data.get("id", cid), "title": data.get("title", ""), "updatedAt": data.get("updatedAt", ""), "ws": w["id"]}
                     for store in filter(None, (ws, state.team_chats(ws)))
                     async for cid, data in state.list_chats(store)
                     if not data.get("deletedAt") and hit(data.get("title", ""))]
            root = Path(ws.root).resolve()
            if not root.is_dir():
                return chats, [], []
            try:   # a first walk can take a while: the others answer meanwhile
                entries, _ = await asyncio.wait_for(_catalog_get(root), timeout=3)
            except asyncio.TimeoutError:
                entries = []
            files = [{"name": e["name"], "path": e["path"], "ws": w["id"]}
                     for e in _search(entries, q) if not e["path"].startswith("apps/")]
            apps = [{**a, "ws": w["id"]} for a in await asyncio.to_thread(_apps_in, root)
                    if hit(f"{a['name']} {a['description']} {a['slug']}")]
            return chats, files, apps

        chats, files, apps = [], [], []
        for got in await asyncio.gather(*(one(w) for w in mine if not only or w["id"] == only), return_exceptions=True):
            if isinstance(got, BaseException):
                log("warn", message=f"search: a workspace was not searched: {type(got).__name__}: {got}")
                continue
            chats += got[0]; files += got[1]; apps += got[2]
        elsewhere = lambda h: h["ws"] != here
        chats.sort(key=lambda c: c["updatedAt"], reverse=True)
        return {"workspaces": [{k: w.get(k) for k in ("id", "name", "type", "icon")} for w in mine],
                **{k: sorted(v, key=elsewhere)[:_FOUND_CAP] for k, v in (("chats", chats), ("files", files), ("apps", apps))}}

    @r.post("/workspaces")
    async def create_workspace(request: Request, user: Any = user_dep):
        if mode == "admin" and not _is_org_admin(user):
            raise HTTPException(403, "Only org admins can create team workspaces")
        if not getattr(user, "org_id", None):
            raise HTTPException(400, "Team workspaces require an organization")
        data = await request.json()
        name = _name_or_400(data)
        await state.ensure_general(user, volume, base)
        orgdb = _orgdb(user)
        await _reserved_name_or_409(orgdb, name)
        row = await state.create_team_ws(orgdb, name, user.id, icon=_icon_or_400(data))
        await _org_row(orgdb, user, "workspace_created", name, row.get("id"))
        return row

    @r.patch("/workspaces/{ws_id}")
    async def update_workspace(ws_id: str, request: Request, user: Any = user_dep):
        await _manager_or_403(user, ws_id)
        data = await request.json()
        orgdb = _orgdb(user)
        row = {**(await orgdb.get(f"workspaces/{ws_id}") or {})}
        # On General, manager status derives solely from org membership
        # (resolve_role's builtin branch), so name/icon edits there are
        # org-admin-only without any extra check.
        if "name" in data:
            name = _name_or_400(data)
            await _reserved_name_or_409(orgdb, name, exclude=ws_id)
            if name != row.get("name"):
                await _org_row(orgdb, user, "workspace_renamed", name, ws_id, frm=row.get("name"))
            row["name"] = name
        if "icon" in data:
            if icon := _icon_or_400(data):
                row["icon"] = icon
            else:
                row.pop("icon", None)   # empty/null clears it, Notion-style
        await orgdb.put(f"workspaces/{ws_id}", row, meta=row)
        return row

    @r.delete("/workspaces/{ws_id}")
    async def delete_workspace(ws_id: str, user: Any = user_dep):
        if ws_id.startswith("u-"):
            # Personal: the owner themselves, or an org admin (lifecycle —
            # offboarding). Admins never gain content routes on it.
            if ws_id != f"u-{user.id}" and not _is_org_admin(user):
                raise HTTPException(404, "Workspace not found")
        elif await _role_or_404(user, ws_id) != "owner" and not _is_org_admin(user):
            raise HTTPException(403, "Deleting a team workspace requires its owner")
        builtin = await _is_builtin(user, ws_id)
        reg = await _orgdb(user).get(f"workspaces/{ws_id}") or {}
        await state.wipe_workspace(state.org_of(user), ws_id, volume, base)
        await _org_row(_orgdb(user), user, "workspace_deleted", reg.get("name") or ws_id, ws_id)
        if builtin:
            # Tombstone: blocks lazy re-provisioning — deleting General is permanent.
            row = {"id": ws_id, "deleted": datetime.now(timezone.utc).isoformat()}
            await _orgdb(user).put(f"workspaces/{ws_id}", row, meta=row)
        return {"ok": True}

    # ---- Members (team workspaces only) ----

    async def _is_builtin(user, ws_id):
        reg = await _orgdb(user).get(f"workspaces/{ws_id}")
        return bool(reg and reg.get("builtin"))

    @r.get("/workspaces/{ws_id}/members")
    async def list_members(ws_id: str, user: Any = user_dep):
        if not ws_id.startswith("t-"):
            raise HTTPException(404, "Workspace not found")
        await _role_or_404(user, ws_id)   # any member (or org admin) may look
        # On General the rows are exclusions — membership is the org minus these.
        return [{"user_id": key.rsplit("/", 1)[1], **row}
                async for key, row in _orgdb(user).scan(prefix=f"members/{ws_id}/")]

    @r.put("/workspaces/{ws_id}/members/{member_id}")
    async def put_member(ws_id: str, member_id: str, request: Request, user: Any = user_dep):
        await _manager_or_403(user, ws_id)
        role = (await request.json()).get("role", "editor")
        if role not in ("admin", "editor"):
            raise HTTPException(400, 'role must be "admin" or "editor"')
        orgdb = _orgdb(user)
        if await _is_builtin(user, ws_id):
            # Everyone is in General by default — "adding" clears an exclusion.
            await orgdb.delete(f"members/{ws_id}/{member_id}")
            return {"user_id": member_id, "role": "editor"}
        existing = await orgdb.get(f"members/{ws_id}/{member_id}")
        if existing and existing.get("role") == "owner":
            raise HTTPException(403, "The owner's role cannot be changed")
        row = {"role": role, "added_by": user.id,
               "added_at": datetime.now(timezone.utc).isoformat()}
        await orgdb.put(f"members/{ws_id}/{member_id}", row, meta=row)
        await _org_row(orgdb, user, "role_changed" if existing else "member_added", member_id, ws_id, role=role)
        return {"user_id": member_id, **row}

    @r.delete("/workspaces/{ws_id}/members/{member_id}")
    async def remove_member(ws_id: str, member_id: str, user: Any = user_dep):
        orgdb = _orgdb(user)
        builtin = await _is_builtin(user, ws_id)
        if member_id == user.id and not builtin:
            await _role_or_404(user, ws_id)   # leaving requires being in it
        else:
            await _manager_or_403(user, ws_id)   # on General: org admins only
        if builtin:
            # Membership of General is the org itself — removal writes an
            # exclusion marker instead. Org admins are immune (resolve_role
            # ignores the marker for them; they could reverse it anyway).
            row = {"role": "excluded", "added_by": user.id,
                   "added_at": datetime.now(timezone.utc).isoformat()}
            await orgdb.put(f"members/{ws_id}/{member_id}", row, meta=row)
            await _org_row(orgdb, user, "member_removed", member_id, ws_id)
            return {"ok": True}
        existing = await orgdb.get(f"members/{ws_id}/{member_id}")
        if existing and existing.get("role") == "owner":
            raise HTTPException(403, "The owner cannot be removed")
        await orgdb.delete(f"members/{ws_id}/{member_id}")
        await _org_row(orgdb, user, "member_removed", member_id, ws_id)
        return {"ok": True}

    return r


# ---- Connectors ----

RELAY_PER_MINUTE = 240   # per instance — bounds a runaway, not a determined caller
_relay_hits = {}


def _relay_budget(subject, name):
    """Under the per-minute cap? In memory: a shared counter is a round trip per call."""
    now, key = int(time.time() // 60), (subject, name)
    minute, n = _relay_hits.get(key, (now, 0))
    if minute != now: minute, n = now, 0
    _relay_hits[key] = (minute, n + 1)
    if len(_relay_hits) > 10_000: _relay_hits.clear()
    return n < RELAY_PER_MINUTE


def connectors_router(cycls_app, ws_dep, user_dep, volume, base):
    """Connect, list and disconnect grants. The callback is reached by the
    provider's redirect — no JWT — so it trusts the signed state, which names
    the user and workspace; the PKCE verifier waits in the user's own slot."""
    r = APIRouter()
    reg = {o.name: o for o in cycls_app.connectors}

    def _get(name):
        if name not in reg:
            raise HTTPException(status_code=404, detail="Unknown connector")
        return reg[name]

    def _org_admin(user):
        return bool(getattr(user, "org_id", None)) and _is_org_admin(user)

    def _team(ws):
        return bool(ws.ws) and not ws.ws.startswith("u-")

    cms = getattr(getattr(cycls_app, "config", None), "cms", None) or {}
    cms_headers = {"Authorization": f"Bearer {cms['token']}"} if cms.get("token") else {}

    @r.get("/connectors")
    async def list_connectors(ws: Workspace = ws_dep, user: Any = user_dep):
        admin = any(o.scope != "user" for o in reg.values()) and await _admin(cycls_app, user, ws, volume, base)
        off, org_admin = await oauth.blocked(ws), _org_admin(user)   # members never see what an admin switched off
        mine = await oauth.off(ws)   # what this person switched off: still listed, still connected, just not in a turn
        rows = await oauth.cms_rows(cms.get("connectors"), cms_headers)   # copy the team edits: it wins, the code's is the fallback
        team = None   # the team workspace's name — the button says where a shared grant lands
        if _team(ws):
            row = await state.org_db(state.org_of(user), volume, base).get(f"workspaces/{ws.ws}")
            team = (row or {}).get("name") or ws.ws
        out = []
        for n, o in reg.items():
            if n in off and not org_admin:
                continue
            grant, shared = await credentials.find(ws, n)
            row = rows.get(n, {})
            out.append({"name": n, "kind": o.kind, "hint": o.hint, "scope": o.scope,
                        "title": oauth.bilingual(row.get("title"), o.title),
                        "description": oauth.bilingual(row.get("description"), o.description),
                        "category": oauth.bilingual(row.get("category"), o.category),
                        "about": o.about, "story": oauth.bilingual(row.get("story")),   # plain from code, html from the CMS
                        "icon": row.get("icon") or o.icon or None,
                        "prompts": [p for p in (oauth.bilingual(x) for x in (row.get("prompts") or o.prompts or [])) if p],
                        "showcase": row.get("showcase") or "prompts", "gallery": row.get("gallery") or [],
                        "actions": [a for a in (row.get("actions") or []) if isinstance(a, dict)],   # the confirm card's words
                        "gradient": row.get("gradient") or None, "links": oauth.links_of(row, o),
                        "use_cases": o.use_cases, "skills": o.skills,
                        "developer": row.get("developer") or o.developer or None, "website": o.website,
                        "privacy": o.privacy, "terms": o.terms, "docs": o.docs, "team": team,
                        "admin": admin, "allowed": n not in off, "org_admin": org_admin, "connected": grant is not None,
                        "on": n not in mine, "connected_as": ("workspace" if shared else "user") if grant else None})
        return out

    async def _slot_or_4xx(o, scope, user, ws):
        try:
            chosen = o.slot(scope)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if chosen == "workspace" and not _team(ws):
            raise HTTPException(status_code=400, detail="No workspace to share with here")
        if chosen == "workspace" and not await _admin(cycls_app, user, ws, volume, base):
            raise HTTPException(status_code=403, detail="Only workspace admins can manage a team connection")
        return chosen

    async def _connect_slot(o, scope, user, ws):
        if o.name in await oauth.blocked(ws):
            raise HTTPException(status_code=403, detail="Switched off by an org admin")
        return await _slot_or_4xx(o, scope, user, ws)

    @r.patch("/connectors/{name}")
    async def allow(name: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """Two switches, one route: `allowed` is the org admin's, for everyone; `on` is the person's own,
        which keeps the grant and only keeps the tools out of their turns."""
        _get(name)
        data = await request.json()
        if "on" in data:
            on = bool(data["on"])
            await oauth.set_off(ws, name, not on)
            log("connector", user=user, action="on" if on else "off", connector=name)
            return {"on": on}
        if not _org_admin(user):
            raise HTTPException(status_code=403, detail="Only org admins can switch a connector off")
        allowed = bool(data.get("allowed"))
        await oauth.set_blocked(ws, name, not allowed)
        log("connector", user=user, action="allowed" if allowed else "blocked", connector=name)
        await _org_row(state.org_db(state.org_of(user), volume, base), user,
                       "connector_allowed" if allowed else "connector_blocked", name, None)
        return {"allowed": allowed}

    @r.post("/connectors/{name}/authorize")
    async def authorize(name: str, request: Request, scope: str | None = None, ws: Workspace = ws_dep, user: Any = user_dep):
        o = _get(name)
        if o.kind == "key":
            raise HTTPException(status_code=400, detail="This connector takes a key")
        chosen = await _connect_slot(o, scope, user, ws)
        nonce, verifier = secrets.token_urlsafe(16), secrets.token_urlsafe(48)
        here = f"{request.base_url}connectors/{name}/callback"
        # Through the relay the provider sends the code to one registered host, which reads the origin
        # out of the signed state and bounces it back here. The exchange must reuse whichever it was.
        via = oauth.relay_url() if o.relay else None
        redirect = via or here
        client = await o.client(ws, redirect)
        await credentials.put(ws, f"_pending/{nonce}", {"verifier": verifier, "redirect": redirect, "client": client})
        state_ = oauth.sign({"c": name, "s": ws.subject, "w": ws.ws, "n": nonce, "k": chosen,
                             **({"o": str(request.base_url).rstrip("/")} if via else {})},
                            key=oauth.state_key())
        return {"url": o.authorize_url(client, redirect, state_, verifier)}

    @r.get("/connectors/{name}/callback")
    async def callback(name: str, state: str, code: str | None = None, error: str | None = None):
        try:
            p = oauth.verify(state, key=oauth.state_key())
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if p["c"] != name:
            raise HTTPException(status_code=400, detail="bad state")
        o, ws = _get(name), workspace(p["s"], volume, base=base, ws=p["w"])
        claimed = f"_pending/{p['n']}.claimed"
        if not await credentials.claim(ws, claimed):   # a duplicate callback: the state is spent once, atomically
            raise HTTPException(status_code=400, detail="unknown or used state")
        pending = await credentials.get(ws, f"_pending/{p['n']}")
        await credentials.delete(ws, f"_pending/{p['n']}")
        await credentials.delete(ws, claimed)   # with the pending row gone, a late duplicate is refused all the same
        if not pending:
            raise HTTPException(status_code=400, detail="unknown or used state")
        grant = None
        if code and not error:
            try:
                grant = await o.exchange(pending["client"], code, pending["redirect"], pending["verifier"])
            except Exception as exc:   # the provider refused the code or was unreachable: never its text, never a 500
                if isinstance(exc, HTTPException) and getattr(exc, "safe", False):
                    raise   # a refusal the connector marked as its own plain words (`exc.safe = True`); nothing else is shown
                error = "exchange_failed"
        if not grant:   # the provider said no (access_denied…) or the exchange failed: a signed, spent state, and a popup that tells its opener
            reason = error if error in _OAUTH_ERRORS else "error"   # a recognized code, never the provider's free text
            log("connector", action="connect_failed", connector=name, reason=reason, subject=p["s"], ws=p["w"])
            return _popup("Couldn't connect. You can close this tab.", "تعذّر الربط، يمكنك إغلاق هذه الصفحة",   # stays open: it is where the person reads it failed
                          f"window.opener&&window.opener.postMessage({{type:'cycls:connect_failed',connector:{json.dumps(name)},reason:{json.dumps(reason)}}},location.origin)", 400)
        await credentials.put(ws, name, grant, shared=p["k"] == "workspace")
        log("connector", action="connected", connector=name, scope=p["k"], subject=p["s"], ws=p["w"])
        await _kept(activity.audit(ws, activity.change(ws, "connector_connected", scope=p["k"]), name))
        return _popup("Connected. You can close this tab.", "تم الربط، يمكنك إغلاق هذه الصفحة",
                      f"window.opener&&window.opener.postMessage({{type:'cycls:connected',connector:{json.dumps(name)}}},location.origin);window.close()")

    @r.delete("/connectors/{name}")
    async def disconnect(name: str, scope: str | None = None, ws: Workspace = ws_dep, user: Any = user_dep):
        chosen = await _slot_or_4xx(_get(name), scope, user, ws)
        await credentials.forget(ws, name, shared=chosen == "workspace")   # and its notes
        log("connector", user=user, action="disconnected", connector=name, scope=chosen)
        await _kept(activity.audit(ws, activity.change(ws, "connector_disconnected", scope=chosen), name))
        return {"ok": True}

    @r.put("/connectors/{name}/key")
    async def set_key(name: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        o, data = _get(name), await request.json()
        key = data.get("key")
        if o.kind != "key":
            raise HTTPException(status_code=400, detail="This connector signs in with OAuth")
        if not isinstance(key, str) or not key.strip():
            raise HTTPException(status_code=400, detail="A key is required")
        if err := o.validate(key.strip()):
            raise HTTPException(status_code=400, detail=err)
        chosen = await _connect_slot(o, data.get("scope"), user, ws)
        await credentials.put(ws, name, {"key": key.strip()}, shared=chosen == "workspace")
        log("connector", user=user, action="connected", connector=name, scope=chosen)
        await _kept(activity.audit(ws, activity.change(ws, "connector_connected", scope=chosen), name))
        return {"ok": True}

    @r.get("/connectors/{name}/tools")
    async def tools(name: str, ws: Workspace = ws_dep):
        o, chosen = _get(name), await oauth.permissions(ws, name)
        (token, url), out = await oauth.resolve(o, ws), []
        for s in o.servers:
            try:
                found = await s.tools(token, url)
            except Exception:
                continue   # a server that wants a key the caller hasn't saved yet lists nothing
            out += [{"name": f"{s.label}_{t.name}", "title": t.title or t.name.replace("_", " "), "description": t.description,
                     "writes": bool(s._writes) or oauth.writes(t), "mode": oauth.mode(s, t, chosen)} for t in found]
        return out

    @r.api_route("/connectors/{name}/fetch/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def fetch(name: str, path: str, request: Request, ws: Workspace = ws_dep):
        """An app's live call to a connector's API. The grant is resolved per call — a refreshed token
        is inherited and never reaches the page — and the same switches that hide a connector's tools
        close this too."""
        o = _get(name)
        if name in (await oauth.blocked(ws) | await oauth.off(ws)):
            raise HTTPException(status_code=403, detail="Connector is switched off")
        # the model's path is gated per tool; an app's is gated by the reserved `_relay` key
        if (await oauth.permissions(ws, name)).get(oauth.RELAY_KEY) == "never":
            raise HTTPException(status_code=403, detail="Apps may not use this connector")
        if not _relay_budget(ws.subject, name):
            raise HTTPException(status_code=429, detail="Too many connector calls from this app")
        # the query goes on as the app wrote it (filters, paging, dates); the log below keeps to the path
        query = request.url.query
        target = f"{path}{'&' if '?' in path else '?'}{query}" if query else path
        status, body, ctype = await oauth.relay(
            o, ws, target, method=request.method, headers=dict(request.headers),
            body=await request.body() if request.method != "GET" else None)
        log("relay", user=getattr(ws, "subject", None), connector=name, method=request.method,
            path=path[:200], status=status, bytes=len(body or b""))
        return Response(content=body, status_code=status, media_type=ctype)

    @r.get("/connectors/{name}/prompts")
    async def prompts(name: str, ws: Workspace = ws_dep):
        o = _get(name)
        token, url = await oauth.resolve(o, ws)
        return [{"name": p.name, "title": p.title or p.name.replace("_", " "), "description": p.description}
                for s in o.servers for p in await s.prompts(token, url)]

    @r.put("/connectors/{name}/tools")
    async def set_tools(name: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        _get(name)
        tools = (await request.json()).get("tools") or {}
        if not all(isinstance(k, str) and m in oauth.MODES for k, m in tools.items()):
            raise HTTPException(status_code=400, detail="each tool maps to allow, ask or never")
        kept = (await oauth.permissions(ws, name)).get(oauth.RELAY_KEY)   # the relay choice is not a tool: a save that omits it keeps it
        if kept is not None and oauth.RELAY_KEY not in tools: tools = {**tools, oauth.RELAY_KEY: kept}
        await oauth.set_permissions(ws, name, tools)
        log("connector", user=user, action="permissions", connector=name, tools=tools)
        await _kept(activity.audit(ws, activity.change(ws, "connector_permissions", tools=json.dumps(tools)), name))
        return {"ok": True}

    @r.put("/connectors/{name}/tools/{tool}")
    async def set_tool(name: str, tool: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        _get(name)
        m = (await request.json()).get("mode")
        if m not in oauth.MODES:
            raise HTTPException(status_code=400, detail="mode is allow, ask or never")
        await oauth.set_permissions(ws, name, {**await oauth.permissions(ws, name), tool: m})
        log("connector", user=user, action="permissions", connector=name, tools={tool: m})
        await _kept(activity.audit(ws, activity.change(ws, "connector_permissions", tools=json.dumps({tool: m})), name))
        return {"ok": True}

    return r


def tools_router(ws_dep, user_dep):
    """The builtins' own allow / ask / never, per person — what the card's *Always allow* and Settings write.
    Plain rows in the person's `.settings`, so they work on a deployment with no CYCLS_SECRET_KEY."""
    r = APIRouter()

    @r.get("/tools")
    async def builtin_modes(ws: Workspace = ws_dep):
        """Only what the person chose — a tool they never touched follows the composer switch."""
        return await state.settings_db(ws).get("tools", {})

    @r.delete("/tools/{tool}")
    async def clear_builtin(tool: str, ws: Workspace = ws_dep, user: Any = user_dep):
        db = state.settings_db(ws)
        await db.put("tools", {k: v for k, v in (await db.get("tools", {})).items() if k != tool})
        log("connector", user=user, action="permissions", connector="_builtin", tools={tool: None})
        return {"ok": True}

    @r.get("/memory")
    async def memory(ws: Workspace = ws_dep):
        """The person's memory: the `database` tool's own store, never the apps' shelf."""
        return [{"key": k, "value": v} async for k, v in state.memory_db(ws).items(limit=500)]

    @r.put("/memory/{key:path}")
    async def put_memory(key: str, request: Request, ws: Workspace = ws_dep):
        try: state._validate_db_key(key)
        except ValueError as e: raise HTTPException(status_code=400, detail=str(e))
        await state.memory_db(ws).put(key, (await request.json()).get("value"))
        return {"ok": True}

    @r.delete("/memory/{key:path}")
    async def delete_memory(key: str, ws: Workspace = ws_dep):
        await state.memory_db(ws).delete(key)
        return {"ok": True}

    @r.put("/tools/{tool}")
    async def set_builtin(tool: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        mode = (await request.json()).get("mode")
        if mode not in oauth.MODES:
            raise HTTPException(status_code=400, detail="mode is allow, ask or never")
        db = state.settings_db(ws)
        await db.put("tools", {**await db.get("tools", {}), tool: mode})
        log("connector", user=user, action="permissions", connector="_builtin", tools={tool: mode})
        return {"ok": True}

    return r


def skills_router(ws_dep, user_dep):
    """The Skills tab (docs/notes/skills.md): every skill a person's chats may load, with their own switch and
    the org's; a skill's page, its files and versions; and making, sharing and removing where they may."""
    r = APIRouter()

    def _org(ws):
        return state.org_db(ws.subject.partition(":")[0], ws.volume, ws.base)

    async def _place(ws, user, scope):
        if scope not in (places := skills.roots(ws)) or not await skills.may_publish(ws, user, scope):
            raise HTTPException(status_code=403, detail="You can't change the skills there")
        return places[scope]

    async def _skill(ws, name):
        if not (skill := (await asyncio.to_thread(skills.discover, ws)).get(name)):
            raise HTTPException(status_code=404, detail="No such skill")
        return skill

    async def _row(ws, user, skill, scopes, blocked, off):
        latest = (await asyncio.to_thread(skills.versions, skill) or [{}])[0]
        return {"name": skill.name, "description": skill.description, "source": skill.source, "version": skill.version,
                "title": skill.title, "title_ar": skill.title_ar, "description_ar": skill.description_ar,
                "updated": latest.get("at"), "who": latest.get("who"), "yours": latest.get("by") == getattr(user, "id", None),
                "on": skill.name not in off, "allowed": skill.name not in blocked, "manage": skill.source in scopes}

    async def _rows(ws, user):
        admin, blocked = _is_org_admin(user), (await _org(ws).get("skills") or {}).get("blocked", [])
        off = (await state.settings_db(ws).get("skills") or {}).get("off", [])
        scopes = [s for s in skills.roots(ws) if await skills.may_publish(ws, user, s)]
        return admin, scopes, blocked, off

    @r.get("/skills")
    async def list_skills(ws: Workspace = ws_dep, user: Any = user_dep):
        admin, scopes, blocked, off = await _rows(ws, user)
        catalog = await asyncio.to_thread(skills.discover, ws)
        return {"scopes": scopes, "org_admin": admin, "skills": [
            await _row(ws, user, s, scopes, blocked, off) for n, s in catalog.items() if admin or n not in blocked]}

    @r.get("/skills/{name}")
    async def skill_page(name: str, v: Optional[int] = None, ws: Workspace = ws_dep, user: Any = user_dep):
        """A skill's row, its versions, and the files of the version asked for (the one that loads by default)."""
        skill, (_, scopes, blocked, off) = await _skill(ws, name), await _rows(ws, user)
        d = skill.dir.parent / f"v{v}" if v and skill.source != "dev" else skill.dir
        return {**await _row(ws, user, skill, scopes, blocked, off), "versions": await asyncio.to_thread(skills.versions, skill),
                "files": await asyncio.to_thread(skills.files_in, d) if d.is_dir() else []}

    @r.get("/skills/{name}/file")
    async def skill_file(name: str, path: str, v: Optional[int] = None, ws: Workspace = ws_dep):
        skill = await _skill(ws, name)
        base = (skill.dir.parent / f"v{v}" if v and skill.source != "dev" else skill.dir).resolve()
        target = (base / path).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            raise HTTPException(status_code=404, detail="No such file")
        try:
            text, cut = await asyncio.to_thread(skills._read_text, target, skills.MAX_SKILL_BYTES)
        except ValueError:
            raise HTTPException(status_code=415, detail="A binary file")
        return Response(text + ("\n… (truncated)" if cut else ""), media_type="text/plain; charset=utf-8")

    @r.patch("/skills/{name}")
    async def switch(name: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """`on` is the person's own, in every workspace; `allowed` an org admin's, for everyone."""
        data = await request.json()
        if "on" in data:
            db, field, value = state.settings_db(ws), "off", not data["on"]
        elif _is_org_admin(user):
            db, field, value = _org(ws), "blocked", not data.get("allowed")
        else:
            raise HTTPException(status_code=403, detail="Only org admins can switch a skill off for everyone")
        row = await db.get("skills") or {}
        await db.put("skills", {**row, field: sorted((set(row.get(field, [])) - {name}) | ({name} if value else set()))})
        log("skill", user=user, action="switched", skill=name, **{field: value})
        return {"ok": True}

    async def _keep(ws, user, scope, files, name=None):
        root = await _place(ws, user, scope)
        try:
            name = skills.prepare(files, name)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        v = await asyncio.to_thread(skills.store, root, name, files, by=getattr(user, "id", None), who=getattr(user, "name", None))
        log("skill", user=user, action="published", skill=name, scope=scope, v=v)
        return {"name": name, "version": v}

    @r.post("/skills")
    async def upload(request: Request, scope: str = "me", ws: Workspace = ws_dep, user: Any = user_dep):
        """A .skill or .zip as the body: a new skill, or the next version of one."""
        data = b""
        async for chunk in request.stream():
            if len(data := data + chunk) > skills.MAX_PUBLISH:
                raise HTTPException(status_code=413, detail=f"A skill is at most {skills.MAX_PUBLISH >> 20} MB")
        try:
            files = skills.unzip(data)
        except (ValueError, zipfile.BadZipFile) as e:
            raise HTTPException(status_code=400, detail=str(e))
        return await _keep(ws, user, scope, files)

    @r.put("/skills/{name}")
    async def write(name: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """A skill from the form: its SKILL.md written from name, description and instructions. One that is
        already there keeps its other files and gets the next version."""
        data = await request.json()
        scope = data.get("scope") or "me"
        name = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        old = (await asyncio.to_thread(skills.discover, ws)).get(name)
        files = {p: (old.dir / p).read_bytes() for p in await asyncio.to_thread(skills.files_in, old.dir)} \
            if old and old.source == scope else {}
        files["SKILL.md"] = skills.skill_md(name, data.get("description") or "", data.get("body") or "",
                                            title=old.title if old else "", title_ar=data.get("title_ar") or "",
                                            description_ar=data.get("description_ar") or "")
        return await _keep(ws, user, scope, files, name)

    @r.post("/skills/{name}/move")
    async def move(name: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """Who a skill is for: its current version kept in the new place, then out of the old."""
        skill, to = await _skill(ws, name), (await request.json()).get("to")
        if to == skill.source:
            return {"name": name, "version": skill.version}
        old = await _place(ws, user, skill.source)
        files = {p: (skill.dir / p).read_bytes() for p in await asyncio.to_thread(skills.files_in, skill.dir)}
        kept = await _keep(ws, user, to, files, name)
        await asyncio.to_thread(skills.point, old, name, None)
        return kept

    @r.post("/skills/{name}/current")
    async def current(name: str, request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """A rollback: version `v` becomes the one that loads."""
        skill, v = await _skill(ws, name), (await request.json()).get("v")
        try:
            await asyncio.to_thread(skills.point, await _place(ws, user, skill.source), name, v)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        log("skill", user=user, action="current", skill=name, v=v)
        return {"ok": True}

    @r.delete("/skills/{name}")
    async def remove(name: str, ws: Workspace = ws_dep, user: Any = user_dep):
        skill = await _skill(ws, name)
        await asyncio.to_thread(skills.point, await _place(ws, user, skill.source), name, None)
        log("skill", user=user, action="removed", skill=name, scope=skill.source)
        return {"ok": True}

    @r.get("/skills/{name}/download")
    async def download(name: str, ws: Workspace = ws_dep):
        skill = await _skill(ws, name)
        if skill.source == "dev":   # the image's are the agent's own, not the person's to take
            raise HTTPException(status_code=404, detail="No such skill to download")
        return Response(await asyncio.to_thread(skills.bundle, skill), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})

    return r


# ---- Routines (docs/rfc-routines.md) ----

def routines_router(ws_dep):
    """A person's routines in a workspace: made from the agent's card, changed from the dialog or the routine's page.
    Each person sees only their own."""
    r = APIRouter()

    async def _or_400(do):
        try: return await do
        except ValueError as e: raise HTTPException(status_code=400, detail=str(e))

    @r.get("/routines")
    async def list_routines(ws: Workspace = ws_dep):
        return sorted(await routines.listing(ws), key=lambda x: x.get("made", ""))

    @r.post("/routines")
    async def make_routine(request: Request, ws: Workspace = ws_dep):
        """Set up, from the card the agent showed: the card's routine, as the person saw it."""
        return await _or_400(routines.make(ws, await request.json(), state.actor_of(ws.subject)))

    @r.patch("/routines/{rid}")
    async def change_routine(rid: str, request: Request, ws: Workspace = ws_dep):
        if (done := await _or_400(routines.change(ws, rid, await request.json()))) is None:
            raise HTTPException(status_code=404, detail="No such routine")
        return done

    @r.delete("/routines/{rid}")
    async def remove_routine(rid: str, ws: Workspace = ws_dep):
        if await routines.remove(ws, rid) is None:
            raise HTTPException(status_code=404, detail="No such routine")
        return {"ok": True}

    return r


# ---- Inbox ----

def inbox_router(user_dep, volume, base):
    r = APIRouter()

    @r.get("/inbox")
    async def get_inbox(limit: Optional[int] = None, user: Any = user_dep):
        """What concerns you, from every workspace you are in, newest first, and how many since you last looked. The
        app asks for `limit=1` every 15 seconds: the count, and the newest, to know whether to sound."""
        return await inbox.read(user, volume, base, limit)

    @r.post("/inbox/seen")
    async def inbox_seen(request: Request, user: Any = user_dep):
        """The bell was opened; with {"chat"}, that chat is the one in front of them. How many are left unread."""
        chat = (await request.json() if await request.body() else {}).get("chat")
        return {"ok": True, "unread": await inbox.seen(user, volume, base, chat if isinstance(chat, str) else None)}

    @r.post("/devices")
    async def add_device(request: Request, user: Any = user_dep):
        """This browser, to push to (Web Push): its subscription, its language, and where the app is, as it says."""
        try:
            await inbox.add_device(user, volume, base, await request.json(), request.headers.get("origin"))
        except (KeyError, TypeError, ValueError, AttributeError):
            raise HTTPException(400, "Not a push subscription")
        return {"ok": True}

    @r.delete("/devices")
    async def drop_device(request: Request, user: Any = user_dep):
        await inbox.drop_device(user, volume, base, str((await request.json()).get("endpoint") or ""))
        return {"ok": True}

    @r.get("/notifications")
    async def get_picks(user: Any = user_dep):
        """How each kind reaches you away from the app: `push` or `off`."""
        return await inbox.picks(user, volume, base)

    @r.patch("/notifications")
    async def set_picks(request: Request, user: Any = user_dep):
        return await inbox.picks(user, volume, base, await request.json())

    return r


# ---- Mount ----

# ---- Chats from Claude or ChatGPT (docs/notes/import-chats.md) ----

def import_chats_router(cycls_app, ws_dep, user_dep):
    """A person's export, sent file by file and then brought in. What is sent is theirs alone, in a team workspace too."""
    r, max_bytes = APIRouter(), _max_bytes(cycls_app)

    def _file(ws, name):
        name = _safe_filename(unicodedata.normalize("NFC", name))
        if not name.lower().endswith((".zip", ".json")):
            raise HTTPException(status_code=400, detail="An export is a .zip or a .json file")
        return import_chats.place(ws) / name

    @r.get("/import-chats")
    async def look(ws: Workspace = ws_dep):
        """What was sent and not brought in yet, and how many chats of each service are here."""
        files, moved, known = await asyncio.gather(asyncio.to_thread(import_chats.waiting, ws), import_chats.moved(ws), import_chats.remembered(ws))
        return {"files": [{"name": n, "size": s} for n, s in files], "moved": moved, "remembered": known}

    @r.post("/import-chats/memory")
    async def remember(request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """What the other assistant remembered, read by the person and added to their own memory here."""
        body = await request.json()
        service, text = body.get("service"), str(body.get("text") or "").strip()
        if service not in import_chats.NAMES or not text or len(text) > import_chats.REMEMBERED:
            raise HTTPException(status_code=400, detail=f"A service and up to {import_chats.REMEMBERED} characters")
        await import_chats.remember(ws, service, text)
        log("import_chats_memory", user=user, service=service, chars=len(text))
        return {"ok": True, "off": (await state.settings_db(ws).get("tools", {})).get("database") == "never"}

    @r.put("/import-chats/{name}")
    async def send(name: str, request: Request, ws: Workspace = ws_dep):
        path = _file(ws, name)
        _fits(request, max_bytes)
        (await _spool(request.stream(), path.parent, max_bytes)).replace(path)
        return {"ok": True, "name": path.name}

    @r.delete("/import-chats/{name}")
    async def drop(name: str, ws: Workspace = ws_dep):
        await asyncio.to_thread(_file(ws, name).unlink, True)
        return {"ok": True}

    @r.post("/import-chats")
    async def bring(request: Request, ws: Workspace = ws_dep, user: Any = user_dep):
        """Brings them in, a JSON line for each step (import_chats.bring). Called again after a break, it goes on."""
        body = await request.json()

        async def lines():
            async for event in import_chats.bring(ws, bool(body.get("files", True)), str(body.get("lang") or "en"), user):
                yield json.dumps(event, ensure_ascii=False) + "\n"
            _catalog_drop(ws.root)
        return StreamingResponse(lines(), media_type="application/x-ndjson", headers=_NO_CACHE)

    @r.delete("/import-chats")
    async def undo(ws: Workspace = ws_dep):
        return await import_chats.undo(ws)

    return r


def install_routers(cycls_app, app, required_auth, volume, base):
    mode = getattr(getattr(cycls_app, "config", None), "workspaces", None)

    async def _build_ws(request: Request, user: Any = required_auth):
        ws_id = await resolve_ws_id(user, request.headers.get("x-workspace"), mode, volume, base)
        return workspace(user, volume, base=base, ws=ws_id)
    ws_dep = Depends(_build_ws)
    app.include_router(chats_router(ws_dep))
    app.include_router(tools_router(ws_dep, required_auth))
    app.include_router(skills_router(ws_dep, required_auth))
    app.include_router(files_router(cycls_app, ws_dep, required_auth, volume, base))
    app.include_router(design_router(ws_dep, required_auth, _catalog_drop))
    app.include_router(video_router(ws_dep, _catalog_drop))
    app.include_router(office_router(ws_dep, required_auth, _catalog_drop))
    app.include_router(app_catalog_router(cycls_app, ws_dep, required_auth, volume, base))
    app.include_router(apps_router(cycls_app, ws_dep, required_auth, volume, base))
    app.include_router(share_router(cycls_app, ws_dep, required_auth, volume, base))
    app.include_router(inbox_router(required_auth, volume, base))
    if getattr(getattr(cycls_app, "config", None), "routines", None) is not None:
        app.include_router(routines_router(ws_dep))
    if getattr(getattr(cycls_app, "config", None), "import_chats", False):
        app.include_router(import_chats_router(cycls_app, ws_dep, required_auth))
    if mode:
        app.include_router(workspaces_router(cycls_app, required_auth, volume, base))
    if getattr(cycls_app, "connectors", None):
        app.include_router(connectors_router(cycls_app, ws_dep, required_auth, volume, base))
