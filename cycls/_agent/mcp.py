"""cycls.MCP — a remote MCP server the agent connects to.

Client-side by default: the harness speaks Streamable HTTP itself, discovers
tools once (kept per url and token, refreshed behind a turn past DISCOVERY_TTL)
and opens a session only when a tool is called — so every provider gets MCP,
and a turn that uses no server costs nothing. `.server_side()` hands the server
to the Anthropic connector instead: fewer hops, one deploy-time bearer,
anthropic/* only. Immutable fluent, like cycls.LLM / cycls.Web / cycls.Image.
"""
import asyncio, time
from contextlib import asynccontextmanager
from typing import List, Optional
from .connectors import behind, not_connected, resolve

DISCOVERY_TTL = 600
_discovered = {}   # (url, token[, client factory]) -> (deadline, [Tool])
_prompts = {}      # (url, token) -> (deadline, [Prompt])
_asking = {}       # (url, token) -> the discovery under way: a turn and the warm-up share one handshake


def _ask(key, at, headers, opts=None):
    """The discovery under way for this address and token, else a new one. `opts`: the keywords a server sets
    (`client`, `limit`); none by default."""
    if not (task := _asking.get(key)):
        task = _asking[key] = behind(_list(at, headers, **(opts or {})))
        task.add_done_callback(lambda t: _settle(key, t))
    return task


def _settle(key, task):
    _asking.pop(key, None)
    if task.cancelled(): return
    if task.exception(): _discovered.pop(key, None)   # the next turn asks again, and can say why
    else: _discovered[key] = (time.monotonic() + DISCOVERY_TTL, task.result())


def _with(client):
    """The factory as a keyword, only when one is set — the default path calls exactly as it always did."""
    return {"client": client} if client else {}


@asynccontextmanager
async def _session(url, headers, client=None):
    """Owns the http client: `streamable_http_client` closes one it made itself,
    never one handed to it, so a call that returned — or was cancelled — would
    leave its pool open. A `client_factory` only chooses the client (and is told the
    address it is for); it is still entered, and closed, here."""
    import httpx2
    from mcp.client.streamable_http import streamable_http_client
    timeout = httpx2.Timeout(30.0, read=300.0)
    async with (client(url=url, headers=headers, timeout=timeout) if client
                else httpx2.AsyncClient(headers=headers, timeout=timeout)) as http:
        async with streamable_http_client(url, http_client=http) as streams:
            yield streams


async def _list(url, headers, client=None, limit=None):
    """Every page of the server's tools; with a `limit`, no more than that many, and no page beyond it is asked."""
    from mcp import ClientSession
    from mcp.types import PaginatedRequestParams
    tools, cursor = [], None
    async with _session(url, headers, client) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        while True:
            page = await s.list_tools(params=PaginatedRequestParams(cursor=cursor) if cursor else None)
            tools += page.tools
            if limit and len(tools) >= limit:
                return tools[:limit]
            if not (cursor := page.next_cursor):
                return tools


async def _list_prompts(url, headers, client=None):
    from mcp import ClientSession
    from mcp.types import PaginatedRequestParams
    prompts, cursor = [], None
    async with _session(url, headers, client) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        while True:
            page = await s.list_prompts(params=PaginatedRequestParams(cursor=cursor) if cursor else None)
            prompts += page.prompts
            if not (cursor := page.next_cursor):
                return prompts


async def _call(url, headers, name, args, client=None):
    from mcp import ClientSession
    async with _session(url, headers, client) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        return _shape(await s.call_tool(name, args))


def _shape(result):
    """Text blocks joined; `is_error` → `Error: …` so the loop and the model both see it."""
    blocks = getattr(result, "content", None) or []
    text = "\n".join(b.text for b in blocks if getattr(b, "text", None))
    if other := sum(1 for b in blocks if not getattr(b, "text", None)):
        text = f"{text}\n[{other} non-text block(s) omitted]".strip()
    if getattr(result, "is_error", False):
        return f"Error: {text or 'tool failed'}"
    return text or "(no output)"


class MCP:
    def __init__(self, url: str = None):
        self._url = url   # None when the connector carries a per-person address (cycls.Endpoint)
        self._name: Optional[str] = None
        self._token: Optional[str] = None
        self._allow: Optional[List[str]] = None
        self._server_side = False
        self._connector = None
        self._guidance: Optional[str] = None
        self._writes = None
        self._client = None
        self._hooks = {}
        self._limit = None       # most tools one listing keeps; None: all
        self._anonymous = True   # list for a caller with no grant (shows the Connect card's tools)
        self._local = ()         # ((Tool, ...), run, grant) this server implements itself
        self._confirm = frozenset()   # tools that ask every time, whatever Auto or Always allow says

    def _copy(self, **updates):
        new = MCP.__new__(MCP)
        new.__dict__ = {**self.__dict__, **updates}
        if o := new._connector:   # the connector keeps its servers; a chained copy replaces the one it came from
            o.servers[:] = [new if s is self else s for s in o.servers] if self in o.servers else [*o.servers, new]
        return new

    def name(self, alias: str):
        """Label for this server — prefixes its tools and heads their step lines (default `mcp`)."""
        return self._copy(_name=alias)

    def token(self, bearer: str):
        """Bearer token sent to the MCP server (e.g. a GitHub PAT)."""
        return self._copy(_token=bearer)

    def allow(self, *tool_names: str):
        """Expose only these tools from the server (omit to expose all)."""
        return self._copy(_allow=list(tool_names))

    def server_side(self):
        """Let the Anthropic connector run this server — fewer hops, one
        deploy-time bearer, `anthropic/*` only."""
        return self._copy(_server_side=True)

    def guidance(self, text: str):
        """What the model should know before it reaches for this server — the argument shapes, the
        recipes, what not to do. Joins the system prompt whenever the server's tools are in the turn,
        so a question costs one call instead of a schema hunt."""
        return self._copy(_guidance=text)

    def writes(self, fn):
        """For a server that funnels everything through one tool (PostHog's `exec`): fn(tool, args) -> bool
        says whether *this call* writes. The tool defaults to *Ask*, but reads pass; only writes stop."""
        return self._copy(_writes=fn)

    def client_factory(self, factory):
        """Choose the http client this server's discovery and calls use: `factory(url=, headers=, timeout=)`
        returns an `httpx2.AsyncClient`, `url` being the address it is for (a per-person one when the
        connector carries it). Only the client is yours — the SDK enters and closes it, adds the bearer
        and speaks MCP over it, for the tool list, the prompts and every call."""
        return self._copy(_client=factory)

    def limit(self, tools: int):
        """List at most this many tools from the server: past it no further page is asked."""
        return self._copy(_limit=int(tools))

    def anonymous(self, allowed: bool):
        """`False`: a caller with no grant sees none of the server's tools, and nothing is sent to it for them —
        for a server that answers only to a signed-in person. (Tools from `.local()` that need no grant stay.)"""
        return self._copy(_anonymous=bool(allowed))

    def confirm(self, *tool_names):
        """These tools always ask for the person's approval of the exact call — under Auto and Always allow too —
        and show an ordinary write card (not a deletion's). The person's Never still turns them off."""
        return self._copy(_confirm=self._confirm | frozenset(tool_names))

    def local(self, tools, run, *, grant=True):
        """Tools this server implements itself, listed and run through the same pipeline as its remote ones
        (policy, approvals, strict selection, hooks): for a connector whose API is plain REST, or one action
        the agent runs. `tools`: `mcp.types.Tool` objects. `run(name, inp, ctx, token, url)` is awaited with
        what the connector holds for the caller; with `grant=True` (the default) the SDK checks it first — a
        caller with none gets the Connect card, `run` is never reached, and the tool is not even listed to them.
        `grant=False`: no credential is needed or passed (setting an address, signing out). Callable again for
        another group; a local tool shadows a remote one of the same name."""
        tools = tuple(tools)
        if clash := {t.name for t in tools} & {n for ts, _, _ in self._local for n in (t.name for t in ts)}:
            raise ValueError(f"local tool(s) declared twice: {sorted(clash)}")
        return self._copy(_local=(*self._local, (tools, run, bool(grant))))

    def hooks(self, *, tools=None, prompts=None, handler=None):
        """Narrow what this server shows or wrap how its calls run, over the SDK's own pipeline.
        `tools(found, *, url, connected) -> list` filters what discovery found, `url` being the address
        it came from and `connected` whether the caller holds a grant (never the token); `.allow()` still applies
        after. `prompts(found) -> list` does the same for prompt templates; `prompts=False` asks for none at all.
        `handler(raw_name, call) -> call` wraps the SDK's call `async (inp, ctx)`. Approvals, per-tool policy and
        a connector's grant wrap the result, so a hook cannot skip them."""
        given = {k: v for k, v in (("tools", tools), ("prompts", prompts), ("handler", handler)) if v is not None}
        return self._copy(_hooks={**self._hooks, **given})

    def connector(self, oauth):
        """Send each call, and discovery, with the caller's grant for *oauth* (a cycls.Key or cycls.OAuth2).
        An OAuth server that lists anonymously shows its tools before anyone connects."""
        return self._copy(_connector=oauth)

    def _headers(self, token=None):
        tok = token or self._token
        return {"Authorization": f"Bearer {tok}"} if tok else {}

    def _key(self, at, token):
        """What a kept listing is filed under. A server with its own client factory adds it, so one that
        reaches the same address another way never reads the other's catalog; the default key is unchanged."""
        key = (at, token or self._token)
        return (*key, *(x for x in (self._client, self._limit) if x))

    def _at(self, url=None):
        """This server's address for this caller: their own, when the connector carries one, else the declared url."""
        return url or self._url

    def _signed(self, token, url):
        """Whether this caller holds what the connector needs: a token, or — for an address that is itself the
        credential (`cycls.Endpoint`) — the address."""
        o = self._connector
        return bool(token or self._token or (url and o and o.kind != "oauth"))

    def _reaches(self, token, url):
        """Whether the server is asked for this caller: it has an address, and either lists anonymously or the
        caller is signed in."""
        return bool(self._at(url)) and (self._anonymous or self._signed(token, url))

    def _opts(self):
        """The keywords a listing is asked with; only those set, so the default path calls as it always did."""
        return {**_with(self._client), **({"limit": self._limit} if self._limit else {})}

    async def prompts(self, token=None, url=None):
        """The server's prompt templates, if it offers any — cached like tools; a server without them reads as none."""
        if self._hooks.get("prompts") is False or not self._reaches(token, url):
            return []
        at = self._at(url)
        key = self._key(at, token)
        hit = _prompts.get(key)
        if not hit or hit[0] < time.monotonic():
            try:
                found = await _list_prompts(at, self._headers(token), **_with(self._client))
            except Exception:
                found = []
            _prompts[key] = hit = (time.monotonic() + DISCOVERY_TTL, found)
        h = self._hooks.get("prompts")   # after the cache: the kept list is the server's, never one hook's view of it
        return list(h(hit[1])) if h else hit[1]

    @property
    def label(self):
        return self._name or "mcp"

    async def tools(self, token=None, url=None):
        """This server's tools (the SDK objects), kept per address and token, so nobody reads another's catalog;
        past DISCOVERY_TTL the kept list serves the turn while a new one is fetched behind it. Then its `.local()`
        tools this caller may see, the `tools` hook, and `.allow()`."""
        at, found = self._at(url), []
        if self._reaches(token, url):
            key = self._key(at, token)
            if not (hit := _discovered.get(key)):
                found = await asyncio.shield(_ask(key, at, self._headers(token), self._opts()))
            else:
                found = hit[1]
                if hit[0] < time.monotonic():
                    _ask(key, at, self._headers(token), self._opts())
        mine = [(t, grant) for ts, _, grant in self._local for t in ts]
        if mine:
            shown = {t.name for t, _ in mine}
            found = [*(t for t in found if t.name not in shown),
                     *(t for t, grant in mine if not grant or self._signed(token, url))]
        if h := self._hooks.get("tools"):
            found = list(h(found, url=at, connected=self._signed(token, url)))
        return [t for t in found if not self._allow or t.name in self._allow]

    async def discover(self, token=None, url=None):
        """(schemas, handlers, names) for this server's tools, prefixed `{name}_`."""
        schemas, handlers, names = [], {}, {}
        for t in await self.tools(token, url):
            full = f"{self.label}_{t.name}"
            schemas.append({"type": "custom", "name": full, "description": t.description or "",
                            "input_schema": t.input_schema})
            handlers[full] = self._handler(t.name)
            names[full] = f"{self.label} · {t.name}"
        return schemas, handlers, names

    async def _credentials(self, ws):
        """(token, url) this caller's grant gives, or None when the connector holds none for them. An addressed
        OAuth connector needs both, read as a pair for this caller (`connectors.resolve`): the token is only
        ever sent to the address it was read with."""
        o = self._connector
        if not o:
            return None, self._url
        token, url = await resolve(o, ws)
        if o.addressed:   # an address alone is the credential of a key; an OAuth one needs its token too
            return None if not url or (o.kind == "oauth" and not token) else (token, url)
        return (token, self._url) if token else None

    def _handler(self, raw):
        local = next(((run, grant) for ts, run, grant in self._local if any(t.name == raw for t in ts)), None)

        async def call(inp, ctx):
            if local and not local[1]:   # an action that needs no grant: nothing is looked up for it
                return await local[0](raw, inp, ctx, None, None)
            got = await self._credentials(ctx.workspace) if self._connector else (None, self._url)
            if got is None:
                return not_connected(self._connector.name)
            token, url = got
            if local:
                return await local[0](raw, inp, ctx, token, url)
            return await _call(url, self._headers(token), raw, inp, **_with(self._client))
        h = self._hooks.get("handler")
        return h(raw, call) if h else call

    def _spec(self) -> dict:
        """The Anthropic MCP-connector entry for this server."""
        spec: dict = {"type": "url", "url": self._url, "name": self._name or "mcp"}
        if self._token:
            spec["authorization_token"] = self._token
        if self._allow:
            spec["tool_configuration"] = {"allowed_tools": self._allow}
        return spec
