"""The rules around a connector's tools, all enforced in the agent: what is offered, what asks, what runs once."""
import asyncio
import contextvars
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlparse

from mcp.types import ToolAnnotations

from .._agent import connect
from .._agent.logs import log
from .net import UnsafeEndpoint

DELETES = re.compile(r"(delete|remove|trash|cancel|refund|revoke|disconnect|destroy)")
APPROVAL_TTL, DONE_TTL, UNKNOWN_TTL = 1800.0, 600.0, 7 * 86400.0
TOOL_LIMIT = 500

NOT_SELECTED = ("Error: the user selected other providers for this request, so this one is not used. Do not use it, "
                "and do not look for another provider: say which selected provider is unavailable.")
USED = ("Error: this approval was already used, so nothing was done again. Check the result of that call before "
        "asking for the same change again.")
UNVERIFIED = "Error: the approval could not be checked, so nothing was done. Try again in a moment."
DONE = "Already done: this exact change was just made. Do not repeat it."
UNKNOWN = ("Unconfirmed: an identical earlier request did not return a result: it may or may not have been applied. "
           "Do not repeat it. Look it up with a read tool and tell the user what you found.")
BLOCKED = "Error: this endpoint is not allowed, nothing was sent."

RESULT_CAP = 1_500_000
FAILED_WINDOW, READ_WINDOW = 120.0, 60.0
RECOVER = (" Do not send this same request again. Compare it with the tool's required arguments and send every "
           "required value together; if it still fails, tell the user plainly what could not be retrieved.")
REFUSED = "Error: the provider already refused this exact request, so it was not sent again." + RECOVER
REPEATED = ("This exact request was already answered a moment ago and nothing has changed. Use that result (a long one "
            "was saved to a file), or change the page, cursor or filter.")
_seen = {}   # a read just answered or refused: (who, chat, tool, arguments) -> (what to say, until)

selection = contextvars.ContextVar("cycls_connectors_selection", default=frozenset())


def not_selected(name):
    chosen = selection.get()
    return bool(chosen) and name not in chosen


def _digest(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def gate(name, label, raw, inner):
    """Every write asks, whatever Auto or Always allow says: one card, one Approve, one run."""
    tool = f"{label}_{raw}"

    async def call(inp, ctx):
        if not_selected(name):
            return NOT_SELECTED
        key = connect.approval_key(tool, inp)
        try:
            ws = ctx.workspace
            store = connect.notes(ws, name)
            record = "approval/" + _digest(str(ctx.user), ws.ws, str(ctx.chat_id), name, key)
            row = await store.get(record) if key in (ctx.approvals or ()) else None
            if row:
                if not await store.claim(f"used/{row['n']}", ttl=APPROVAL_TTL):
                    return USED
            else:
                await store.put(record, {"n": secrets.token_hex(16)}, ttl=APPROVAL_TTL)
        except Exception as exc:  # noqa: BLE001 - no way to establish it: nothing runs
            log("warn", message=f"{name}: approval not verified ({type(exc).__name__})")
            return UNVERIFIED
        if row:
            return await inner(inp, ctx)
        shown = f"{label} · {raw}"
        return {"type": "ui", "action": "confirm", "tool": tool, "key": key, "connector": name, "label": shown,
                "tool_name": tool, "step": shown, "args": inp,
                "risk": "destructive" if DELETES.search(raw.lower()) else "write",
                "ack": f"{shown} needs the user's approval — a card is asking them. End your turn now. If they "
                       "approve, make this call again with exactly the same arguments: the approval covers this call, "
                       "so any change to the arguments asks them a second time."}

    return call


def once(name, label, raw, inner):
    """An approved write runs at most once for this person and these arguments: claimed before it is sent, and the
    claim is kept while the outcome is unknown."""

    async def call(inp, ctx):
        store = connect.notes(ctx.workspace, name)
        key = "writes/" + _digest(str(ctx.user), ctx.workspace.ws, label, raw, inp or {})
        if not await store.claim(key, ttl=UNKNOWN_TTL):
            row = await store.get(key)
            return DONE if row and row.get("state") == "done" else UNKNOWN
        try:
            result = await inner(inp, ctx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if _refused_before_sending(exc):
                await store.delete(key)
                return BLOCKED
            log("warn", message=f"{name}: a write's outcome is unknown ({type(exc).__name__})")
            return UNKNOWN
        if isinstance(result, dict) or (isinstance(result, str) and result.startswith("Error")):
            await store.delete(key)   # a card, or nothing was applied
        elif not (isinstance(result, str) and result.startswith("Unconfirmed")):
            await store.put(key, {"state": "done"}, ttl=DONE_TTL)
        return result

    return call


def _refused_before_sending(exc):
    if isinstance(exc, BaseExceptionGroup):
        return all(_refused_before_sending(e) for e in exc.exceptions)
    return isinstance(exc, UnsafeEndpoint)


def guarded(name, label, raw, inner, *, write, check=None, mark=None):
    """One call's rules: the turn's selection, a sanitised failure, an untrusted-content mark; a write behind the
    agent's own check, then approval, then the one-time claim."""

    async def provider(inp, ctx):
        if not_selected(name):
            return NOT_SELECTED
        if not write:
            now = time.monotonic()
            for stale in [k for k, (_, until) in _seen.items() if until < now]:
                del _seen[stale]
            seen = _digest(str(ctx.user), ctx.workspace.path, str(ctx.chat_id), label, raw, inp or {})
            if seen in _seen:
                return _seen[seen][0]
        try:
            result = await inner(inp, ctx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - no URL, header or message text leaves here
            if write:
                raise
            log("warn", message=f"{name}: call failed ({type(exc).__name__})")
            return BLOCKED if _refused_before_sending(exc) else "Error: the provider could not be reached."
        if not isinstance(result, str):
            return result
        result = mark(result) if mark else result
        if write:
            return result
        if result.startswith("Error"):
            _seen[seen] = (REFUSED, time.monotonic() + FAILED_WINDOW)
            return result + RECOVER
        _seen[seen] = (REPEATED, time.monotonic() + READ_WINDOW)
        return fit(result)

    if not write:
        return provider
    gated = gate(name, label, raw, once(name, label, raw, provider))
    if check is None:
        return gated

    async def checked(inp, ctx):
        return await check(ctx, raw, inp or {}) or await gated(inp, ctx)

    return checked


def fit(text, cap=RESULT_CAP):
    """A read past the cap is cut with a note, so partial coverage is never silent."""
    if len(text) <= cap:
        return text
    cut = text.rfind("\n", 0, cap)
    cut = cut if cut > 0 else cap
    return f"{text[:cut]}\n[Cycls: output cut at {cut:,} of {len(text):,} characters.]"


def pin(tool, *, write):
    """A write is never read only, so the SDK treats it as a write; only a delete is worded as destructive."""
    hint = ToolAnnotations(read_only_hint=not write,
                           destructive_hint=write and bool(DELETES.search(tool.name.lower())))
    return tool.model_copy(update={"annotations": hint, "description": (tool.description or "")[:1000]})


def is_read(tool, words):
    """Fail closed: not marked destructive, no write word in its name; with no annotation, a plain read verb."""
    ann = getattr(tool, "annotations", None)
    hint = getattr(ann, "read_only_hint", None)
    said = set(re.split(r"[^a-z]+", tool.name.lower()))
    if getattr(ann, "destructive_hint", None) or said & set(words["write"]):
        return False
    if hint is not None:
        return bool(hint)
    return bool(said & set(words["read"])) and not said & set(words["compound"])


_schemas = {}


def allowlisted(found, label, url, reads, writes, *, strict):
    """Only the listed tools, each pinned read or write. A tool without an object schema is dropped; a write whose
    schema changed since it was first seen here is dropped. `strict`: a read needs the server's own readOnlyHint."""
    host, out = urlparse(url or "").hostname or "", []
    for t in found:
        if t.name not in reads and t.name not in writes:
            continue
        write = t.name in writes
        ann = getattr(t, "annotations", None)
        destructive = getattr(ann, "destructive_hint", None) is True
        if strict and (destructive if write else destructive or getattr(ann, "read_only_hint", None) is not True):
            continue
        schema = t.input_schema
        if not isinstance(schema, dict) or schema.get("type") != "object":
            continue
        if _schemas.setdefault((label, host, t.name), _digest(schema)) != _digest(schema) and write:
            log("warn", message=f"{label}: a write tool's schema changed and it is not offered")
            continue
        out.append(pin(t, write=write))
    return out


def envelope(spec):
    """TikTok-style replies: a non-zero `code` is a refusal with a fixed message, anything else is marked as
    untrusted content."""
    def mark(text):
        try:
            body = json.loads(text)
        except ValueError:
            return text
        if not isinstance(body, dict):
            return text
        code = body.get("code")
        if isinstance(code, int) and code != 0:
            return f"Error: provider code {code}. {spec['errors'].get(str(code), spec['unmapped'])}"
        return json.dumps({"_untrusted_content": spec["untrusted"], **body}, ensure_ascii=False)

    return mark
