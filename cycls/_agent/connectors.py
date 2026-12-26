"""Connectors — a grant a person makes for themselves or a workspace, and their policy over the tools that use it.

`Key` keeps a pasted key. `OAuth2` runs authorization-code with PKCE against a registered app, or against an
MCP server that publishes its authorization server and registers clients on the fly. `bearer` hands a live
token to a tool and refreshes it when stale. The state that rides through the provider is signed with the
credential store's key and names the user and workspace — the callback carries no JWT. Secrets are
`cycls.env("NAME")` references, resolved when used, never pickled. An org admin can switch a connector off;
each person sets allow / ask / never per tool, and `ask` stops the model with a confirm card.
"""
import asyncio, base64, hashlib, hmac, json, os, re, secrets, time
from dataclasses import dataclass
from urllib.parse import urlencode, urlparse
from . import credentials, state
from .._app.db import Conflict
from .logs import log


@dataclass(frozen=True)
class Env:
    name: str

    def get(self):
        try:
            return os.environ[self.name]
        except KeyError:
            raise RuntimeError(f"{self.name} is not set in this deployment's environment") from None


def env(name):
    """A deployment secret by name; the value is read from the environment when used."""
    return Env(name)


def _val(x):
    return x.get() if isinstance(x, Env) else x


def relay_url():
    """Where providers send the code, when this deployment goes through the connect relay. One
    registered redirect for every agent, so a provider allowlists one host instead of a growing list."""
    return (os.environ.get("CYCLS_RELAY_URL") or "").rstrip("/") or None


def state_key():
    """The relay and the agents either side of it must read the same state, so it is signed with a
    key they share. Without a relay the state never leaves this deployment: its own key is enough."""
    k = os.environ.get("CYCLS_RELAY_SECRET")
    return hashlib.sha256(k.encode()).digest() if k else credentials.key()


def relay_origins():
    """Agent origins this relay will hand a code to — an explicit list, from deployment config."""
    return {o.strip().rstrip("/") for o in (os.environ.get("CYCLS_RELAY_ORIGINS") or "").split(",") if o.strip()}


def relay_target(payload, origins):
    """Where a relayed code goes: the origin named in the signed state, and only if it is on the list.
    Never a wildcard — anyone can deploy a *.cycls.ai subdomain, so "one of ours" is a different
    question from "may use our registered OAuth apps"."""
    origin, connector = (payload.get("o") or "").rstrip("/"), payload.get("c") or ""
    if origin not in origins:
        raise ValueError("unknown origin")
    if urlparse(origin).scheme != "https":
        raise ValueError("bad origin")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", connector):
        raise ValueError("bad connector")
    return f"{origin}/connectors/{connector}/callback"


def sign(payload, ttl=600, key=None):
    body = base64.urlsafe_b64encode(json.dumps({**payload, "exp": int(time.time()) + ttl}).encode()).decode().rstrip("=")
    return f"{body}.{_mac(body, key)}"


def verify(state, key=None):
    body, _, mac = state.rpartition(".")
    if not hmac.compare_digest(mac, _mac(body, key)):
        raise ValueError("bad state")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    if payload["exp"] < time.time():
        raise ValueError("state expired")
    return payload


def _mac(body, key=None):
    return hmac.new(key or credentials.key(), body.encode(), hashlib.sha256).hexdigest()[:32]


def not_connected(name):
    """What a tool returns when no grant resolves: the connect card for the user, a stop for the model."""
    return offer([name])


def offer(names):
    """The connect card for the ones that fit, in the agent's message (`connector`, the first, for a client that shows
    one); the model is told to end its turn."""
    return {"type": "ui", "action": "connect", "connector": names[0], "connectors": list(names),
            "ack": f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} not connected. A card is asking the user "
                   f"to connect {'it' if len(names) == 1 else 'one'} — end your turn now."}


def _orgdb(ws):
    return state.org_db(ws.subject.partition(":")[0], ws.volume, ws.base)


async def blocked(ws):
    """Connector names an org admin switched off — one row under the org's `.org` slot."""
    return set(((await _orgdb(ws).get("connectors")) or {}).get("blocked") or [])


async def set_blocked(ws, name, off):
    names = (await blocked(ws) - {name}) | ({name} if off else set())
    await _orgdb(ws).put("connectors", {"blocked": sorted(names)})


async def off(ws):
    """Connector names this person switched off — the grant is kept, the tools stay out of every turn.
    Their own row, so it follows them into every workspace and every chat until they switch it back on."""
    return set(((await credentials.get(ws, "_off")) or {}).get("connectors") or [])


async def set_off(ws, name, value):
    names = (await off(ws) - {name}) | ({name} if value else set())
    await credentials.put(ws, "_off", {"connectors": sorted(names)})


# ---- Directory copy from a CMS: bilingual, and whatever the code declares wins ----
CMS_TTL = 300   # how long a container serves the connector copy it last read
CMS_RETRY = 10  # how soon it tries again after a read that did not land
_copy = {"at": 0.0, "tried": 0.0, "rows": {}, "task": None}


async def _cms_read(url, headers):
    import httpx2
    _copy["tried"] = time.time()
    try:
        async with httpx2.AsyncClient(timeout=10) as h:
            r = await h.get(url, headers=headers)
        if r.status_code == 200:
            _copy["rows"] = {c["name"]: c for c in (r.json().get("connectors") or []) if c.get("name")}
            _copy["at"] = time.time()   # only a read that landed starts the clock
    except Exception:
        pass   # a CMS that is down leaves the page rendering what the code declares


async def cms_rows(url, headers=None):
    """The CMS's records by connector name. The first caller waits, so the first directory is already
    right; after that a stale copy is served as it stands and re-read behind the request.

    A read that fails leaves the clock at zero. A CMS that scales to zero costs more than the timeout
    to wake and this read is usually what wakes it, so stamping the clock on the attempt would serve
    code-only copy for a whole TTL — the page half the team sees with no story on it. `tried` is the
    other half: a CMS that is really down is retried every CMS_RETRY, not on every request."""
    if not url:
        return {}
    now = time.time()
    if now - _copy["at"] < CMS_TTL or now - _copy["tried"] < CMS_RETRY:
        return _copy["rows"]
    if _copy["at"]:
        _copy["task"] = asyncio.create_task(_cms_read(url, headers or {}))   # held: a task nobody keeps can be collected mid-flight
    else:
        await _cms_read(url, headers or {})
    return _copy["rows"]


def copy_of(o):
    """A connector's name and blurb for the loop — what the code declared, else the copy this container
    last read from the CMS. The directory renders those rows; the model's connector index is built from
    the same cache, so a connector the catalog only names still reaches the model described."""
    row = _copy["rows"].get(o.name) or {}

    def one(v):
        return v if isinstance(v, str) else ((v or {}).get("en") or (v or {}).get("ar") or "")

    return o.title or one(row.get("title")), o.description or one(row.get("description"))


def bilingual(*values):
    """The first value anyone declared, as {en, ar}. A CMS field is already a pair; a string from code is
    the same in both languages, which is what a developer who wrote one means."""
    for v in values:
        if isinstance(v, dict) and (v.get("en") or v.get("ar")):
            return {"en": v.get("en") or v.get("ar") or "", "ar": v.get("ar") or v.get("en") or ""}
        if isinstance(v, str) and v.strip():
            return {"en": v, "ar": v}
    return None


def links_of(row, o):
    """`label: url` lines from the CMS, else the four the connector declared — those keep their own
    translated labels on the page, so they are sent as they always were."""
    out = []
    for line in (row.get("links") or "").splitlines():
        label, _, url = line.partition(":")
        if label.strip() and url.strip():
            out.append({"label": label.strip(), "url": url.strip()})
    return out


# ---- Tool permissions: allow / ask / never, per user, per connector ----
MODES = ("allow", "ask", "never")
RELAY_KEY = "_relay"   # reserved: the app relay's own allow / read_only / never, stored beside the tool choices
RELAY_MODES = ("allow", "read_only", "never")   # `read_only`: GET only
_WRITES = re.compile(r"^(create|write|update|delete|remove|send|post|put|patch|upload|copy|move|rename|set|add|insert|share|publish|execute|run|edit|modify|trash|archive|cancel|refund)")


def writes(tool):
    """Does the tool change something? The server's annotation when it gives one, else its name."""
    a = getattr(tool, "annotations", None)
    if a is not None and a.read_only_hint is not None:
        return not a.read_only_hint
    return bool(getattr(a, "destructive_hint", None)) or bool(_WRITES.match(tool.name.lower()))


def mode(server, tool, chosen):
    """What the user picked, else the default: read-only runs, anything that writes asks — a one-tool
    server with a per-call classifier does both, so it asks."""
    return chosen.get(f"{server.label}_{tool.name}") or ("ask" if server._writes or writes(tool) or tool.name in getattr(server, "_confirm", ()) else "allow")


async def permissions(ws, name):
    return ((await credentials.get(ws, f"_permissions/{name}")) or {}).get("tools") or {}


async def set_permissions(ws, name, tools):
    await credentials.put(ws, f"_permissions/{name}", {"tools": tools})


_DESTRUCTIVE = re.compile(r"\b(delete|remove|trash|cancel|refund)")


def destructive(tool):
    """Auto still pauses for these: the server's annotation, else the name."""
    return bool(getattr(getattr(tool, "annotations", None), "destructive_hint", None)) or bool(_DESTRUCTIVE.search(tool.name.lower()))


_NARRATION = ("description", "context", "reason")   # the model's prose about a call, not the call


def approval_key(tool, inp):
    """What one Approve covers: this tool with these arguments. Narration is excluded — the model rewrites
    it on a retry, and an approval that a reworded sentence invalidates is an approval that asks forever."""
    args = {k: v for k, v in (inp or {}).items() if k not in _NARRATION}
    return f"{tool}:{hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()[:12]}"


APPROVAL_TTL = 1800   # a confirm card's approval is good this long, and once
_UNVERIFIED = "Error: this approval could not be checked, so nothing was done. Try again, and tell the user if it repeats."


def _bound(tool, connector, inp, ctx):
    """What one approval is for: this person's call of this tool, with these arguments, in this workspace and chat."""
    return {"t": approval_key(tool, inp), "o": connector, "u": str(getattr(ctx.user, "id", ctx.user)),
            "w": ctx.workspace.path, "c": ctx.chat_id}


def issue_approval(tool, inp, ctx, connector):
    """The key of a `MCP.confirm` card: what the call is (`approval_key`) and a signed, expiring ticket bound to it
    and to who is asking, with a nonce of its own, so two cards for the same call are two approvals."""
    return f"{approval_key(tool, inp)}|{sign({**_bound(tool, connector, inp, ctx), 'n': secrets.token_hex(8)}, APPROVAL_TTL, key=state_key())}"


async def _consume(tool, inp, ctx, connector):
    """Whether `ctx.approvals` holds an unused, unexpired ticket issued for exactly this call, and if so, use it up:
    the org store's create-only write makes that one winner across processes, turns and concurrent requests."""
    want = _bound(tool, connector, inp, ctx)
    for a in ctx.approvals:
        ticket = str(a).partition("|")[2]
        try:
            got = verify(ticket, key=state_key())
        except Exception:   # not ours, forged or expired
            continue
        if any(got.get(k) != v for k, v in want.items()):
            continue
        try:
            await _orgdb(ctx.workspace).put(f"approvals/{got['n']}", {"at": time.time()}, create=True)
        except Conflict:   # used already
            continue
        return True
    return False


def gated(fn, tool, label, connector, classify=None, hard=False, allowed=False, danger=False, single=False):
    """Runs with the person's approval for this exact call, or under Auto or Always allow unless the call is
    hard (the person set Ask) or destroys something: a delete asks even after Always allow. With a classifier,
    a call it deems a read passes. Otherwise the confirm card, and the model stops. Every decision but a read
    is an audit line."""
    async def call(inp, ctx):
        key, args = approval_key(tool, inp), inp or {}
        risky = danger or bool(classify and _DESTRUCTIVE.search(json.dumps(args).lower()))
        if single:   # `MCP.confirm`: only a ticket this server issued for exactly this call, used once, runs it
            try:
                how = "approved" if ctx.approvals and await _consume(tool, inp, ctx, connector) else "asked"
            except Exception:   # no way to establish that it is unused: nothing runs
                return _UNVERIFIED
        else:
            how = ("approved" if key in ctx.approvals else "read" if classify and not classify(tool, args)
                   else "auto" if (ctx.auto or allowed) and not hard and not risky else "asked")
        if how != "read":
            log("approval", user=ctx.user, chat_id=ctx.chat_id, tool=tool, connector=connector, how=how)
        if how in ("approved", "auto"):
            from . import activity
            try: await activity.acted(ctx, tool, connector, how)
            except Exception as e: log("warn", message=f"connector action not in the audit log: {e}")
        if how != "asked":
            return await fn(inp, ctx)
        from .tools import tool_step   # the tools module imports this one
        if single:
            try: key = issue_approval(tool, inp, ctx, connector)
            except Exception: return _UNVERIFIED
        return {**tool_step(tool, inp), "type": "ui", "action": "confirm", "tool": tool, "key": key,
                "connector": connector, "label": label, "args": inp, "risk": "destructive" if risky else "write",
                "ack": f"{label} needs the user's approval — a card is asking them. End your turn now. "
                       "If they approve, make this call again with exactly the same arguments: the approval covers "
                       "this call, so any change to the arguments asks them a second time."}
    return call


REFUSED_TTL = 600   # a refusal is asked again after this, behind a turn
_refused = {}       # url -> deadline: an OAuth server that would not list for someone not connected
_behind = set()     # work started beside a turn, held until it ends
_renewing = {}      # (connector, the grant's refresh token) -> its refresh in flight, which the rest wait for


def behind(job):
    """Run `job` beside the turn instead of before it."""
    task = asyncio.get_running_loop().create_task(job)
    _behind.add(task)
    task.add_done_callback(_behind.discard)
    return task


async def _anonymous(server, url, at):
    """What a server lists for someone not connected; a refusal is noted for everyone here who isn't."""
    try:
        found = await server.discover(token=None, url=url)
    except Exception:
        if at: _refused[at] = time.monotonic() + REFUSED_TTL
        return [], {}, {}
    _refused.pop(at, None)
    return found


async def warm(server):
    """Ask a server before any turn does. A key connector, or a per-person address, has nothing to show without one."""
    o = server._connector
    if not o:
        await server.discover()
    elif o.kind != "key" and server._url not in _refused:
        await _anonymous(server, None, server._url)


async def resolve(o, ws):
    """(token, address) for one caller. The address is read, then the token, then the address again: a connector
    that changed address in between yields neither, never a token for the old address sent to the new. Both come
    from this workspace's own storage, and an addressed connector's `bearer` answers only for its current address."""
    url = await o.endpoint(ws) if o.addressed else None
    token = await o.bearer(ws)
    if o.addressed and await o.endpoint(ws) != url:
        return None, None
    return token, url


async def tools_for(server, ws):
    """One server's tools for the caller, and whether they hold a token for it: discovered with their grant, then
    their policy — `never` drops a tool, `ask` gates it. A key connector with no key contributes nothing, silently;
    an OAuth server still lists anonymously so the connect card can appear. A refusal is asked again behind a turn,
    never in front of one: most people have connected nothing, and six refusals in a row were ~3.5 s a turn."""
    o = server._connector
    token, url = await resolve(o, ws) if o else (None, None)
    if o and o.kind == "key" and token is None and url is None:
        return [], {}, {}, False
    at = url or getattr(server, "_url", None)
    if o and token is None:
        if at in _refused:
            if _refused[at] < time.monotonic():
                _refused[at] = time.monotonic() + REFUSED_TTL   # one re-ask at a time
                behind(_anonymous(server, url, at))
            return [], {}, {}, False
        schemas, fns, names = await _anonymous(server, url, at)
    else:
        schemas, fns, names = await server.discover(token=token, url=url)
    if not o or not schemas:
        return schemas, fns, names, bool(token)
    chosen = await permissions(ws, o.name)
    found = {f"{server.label}_{t.name}": t for t in await server.tools(token, url)}
    modes = {k: mode(server, t, chosen) for k, t in found.items()}

    def policy(k, f):   # Ask gates; Always allow gates a tool that writes too, so a delete still asks; `.confirm()` always asks
        t, m = found.get(k), modes.get(k)
        sure = bool(t and t.name in getattr(server, "_confirm", ()))
        if m == "ask" or (m == "allow" and t and (server._writes or writes(t) or sure)):
            return gated(f, k, names[k], o.name, server._writes, hard=sure or chosen.get(k) == "ask",
                         allowed=m == "allow", danger=bool(t and destructive(t)), single=sure)
        return f
    return ([s for s in schemas if modes.get(s["name"]) != "never"],
            {k: policy(k, f) for k, f in fns.items() if modes.get(k) != "never"},
            names, bool(token))


def api_schema(o):
    """One tool for a connector with a REST base and no MCP server — without it a stored key is
    unreachable, because the loop only ever walks a connector's servers."""
    title, desc = copy_of(o)
    return {"type": "custom", "name": f"{o.name}_request",
            "description": (f"Call the {title or o.name} REST API at {o.api}. "
                            f"{(desc or '').strip()}\n"
                            "The credential is attached server-side; never ask the user for it, "
                            "and never put it in an argument. Paths are relative to the base."),
            "input_schema": {"type": "object", "required": ["path"], "properties": {
                "method": {"type": "string", "enum": list(RELAY_METHODS), "description": "Default GET."},
                "path": {"type": "string", "description": "Path under the base, e.g. `v1/orders?limit=10`."},
                "body": {"type": "string", "description": "JSON request body, as a string. Omit for GET."},
                "context": {"type": "string", "description": "One short line on what this call is for."}}}}


RELAY_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_API_WRITES = ("POST", "PUT", "PATCH", "DELETE")


def api_tool(o):
    """(schema, handler, label, writes) — the handler is the same `relay` an app uses."""
    name = f"{o.name}_request"

    async def call(inp, ctx):
        method, sent = str((inp or {}).get("method") or "GET").upper(), (inp or {}).get("body")
        status, body, _ = await relay(o, ctx.workspace, (inp or {}).get("path") or "", method=method, body=sent,
                                      headers={"content-type": "application/json"} if sent else None)   # Graph refuses a body that does not say it is JSON
        if status == 401:
            return not_connected(o.name)
        text = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
        return text if status < 400 else f"Error: {o.name} {status}: {text[:2000]}"

    def writes(tool, args):
        return str((args or {}).get("method") or "GET").upper() in _API_WRITES

    return api_schema(o), call, f"{o.name} · request", writes


RELAY_HEADERS = ("content-type", "accept")   # the app sets these; Authorization is ours alone
RELAY_MAX_BYTES = 5_000_000


async def relay(o, ws, path, *, method="GET", headers=None, body=None, timeout=30.0):
    """One call from an app to a connector's REST API. The grant is resolved here, per call, so a
    refreshed token is inherited and the page never holds one; `api` bounds the host."""
    import httpx2
    if not o.api:
        return 400, b'{"error":"this connector has no API base"}', "application/json"
    if o.api_allows and not o.api_allows(str(method or "GET").upper(), str(path or "").lstrip("/")):
        return 403, b'{"error":"this connector does not allow that path"}', "application/json"
    if not (token := await o.bearer(ws)):
        return 401, b'{"error":"not connected"}', "application/json"
    path = str(path or "")
    route = path.split("?", 1)[0]   # only this part can climb or name a host: a query value may hold `..` or a url
    if ".." in route or "\\" in route or "\0" in path or "://" in route or route.startswith("//"):
        return 400, b'{"error":"bad path"}', "application/json"
    url = f"{o.api}/{path.lstrip('/')}"
    if not url.startswith(o.api + "/") or urlparse(url).netloc != urlparse(o.api).netloc:
        return 400, b'{"error":"path escapes the connector"}', "application/json"
    if (method := str(method or "GET").upper()) not in RELAY_METHODS:
        return 405, b'{"error":"method not allowed"}', "application/json"
    send = {k: v for k, v in (headers or {}).items() if str(k).lower() in RELAY_HEADERS}
    send.update(o.api_headers)          # what the API requires of every caller
    params = None
    kind, field = o.auth, o.auth_name
    if kind == "basic":
        send["Authorization"] = "Basic " + base64.b64encode(f"{token}:".encode()).decode()
    elif kind == "header":
        send[field] = token
    elif kind == "query":
        params = {field: token}
    else:
        send["Authorization"] = f"Bearer {token}"
    async with httpx2.AsyncClient(timeout=timeout, follow_redirects=False) as c:
        r = await c.request(method, url, headers=send, content=body, params=params)
    out = r.content[:RELAY_MAX_BYTES]
    return r.status_code, out, r.headers.get("content-type", "application/octet-stream")


FIND_TOOLS = {
    "type": "custom", "name": "find_tools",
    "description": "Load tools that are not loaded yet (a connector's, or a group the system prompt lists) "
                   "before you can call them. Search by what you want to do (\"list orders\", \"read a page\") "
                   "or by name. Matching tools join the conversation and stay for the rest of it. What you can "
                   "search is listed in the system prompt.",
    "input_schema": {"type": "object", "required": ["query"],
                     "properties": {"query": {"type": "string", "description": "What you need to do, in a few words."}}},
}


def index_line(o, count):
    """One line per connector — ~15 tokens against ~320 for a schema."""
    title, desc = copy_of(o)
    d = re.sub(r"\s+", " ", (desc or "").strip())[:70]
    return f"- {o.name}: {title or o.name}{' — ' + d if d else ''} ({count} tools)"


def matches(query, catalog):
    """Connector names whose tools answer *query*, best first; one the query names comes alone. `catalog` is name ->
    (title, description, [tool text])."""
    q = (query or "").lower()
    words = {w for w in re.findall(r"[a-z0-9]+", q) if len(w) > 2}
    scored, named = {}, set()
    for name, (title, desc, tools) in catalog.items():
        hay = " ".join([name, title or "", desc or "", *tools]).lower()
        score = sum(1 for w in words if w in hay)
        if name in q or (title and title.lower() in q):
            score += 5
            named.add(name)
        if score:
            scored[name] = score
    return sorted(named or scored, key=lambda n: -scored[n])


class Connector:
    """What the directory shows and where a grant lands — shared by every kind of connector."""
    kind = hint = None
    addressed = False   # True when the secret IS the server address, not a token sent to it

    AUTH = ("bearer", "basic", "header", "query")

    def __init__(self, name, *, scope="user", description=None, icon=None, prompts=(), developer=None, category=None,
                 website=None, title=None, about=None, use_cases=(), skills=(), privacy=None, terms=None, docs=None,
                 api=None, api_headers=None, relay=True, auth="bearer", auth_name=None, relay_mode="allow",
                 api_allows=None):
        if scope not in ("user", "workspace", "either"):
            raise ValueError(f'scope must be "user", "workspace" or "either"; got {scope!r}')
        if auth not in self.AUTH:
            raise ValueError(f"auth must be one of {self.AUTH}; got {auth!r}")
        if relay_mode not in RELAY_MODES:
            raise ValueError(f"relay_mode must be one of {RELAY_MODES}; got {relay_mode!r}")
        self.relay_mode = relay_mode   # what an app may do through the relay for a person who has made no `_relay` choice
        self.auth = auth
        self.auth_name = auth_name or ("X-API-Key" if auth == "header" else "api_key")
        if api and not str(api).startswith("https://"):
            raise ValueError(f"api must be an https base url; got {api!r}")
        self.relay = relay   # False for a fixed app whose console we would rather not touch — it keeps its own callback
        self.api = str(api).rstrip("/") if api else None   # REST base an app may reach through the relay
        self.api_headers = dict(api_headers or {})          # fixed headers that base requires, e.g. Notion-Version
        self.api_allows = api_allows   # fn(method, path with query) -> bool: what the relay may send under `api`; None, anything
        self.name, self.scope = name, scope
        self.description, self.icon, self.prompts = description, icon, list(prompts)   # the directory card and detail page
        self.developer, self.category, self.website = developer, category, website
        self.title, self.about, self.use_cases = title, about, [list(u) for u in use_cases]
        self.skills = [list(s) for s in skills]
        self.privacy, self.terms, self.docs = privacy, terms, docs
        self.servers = []   # the MCP servers acting with this grant — registered by MCP.connector()

    def slot(self, scope=None):
        """Where a grant goes: the connector's own scope, or the caller's pick for `either`."""
        if self.scope != "either":
            return self.scope
        if scope not in (None, "user", "workspace"):
            raise ValueError(f'scope must be "user" or "workspace"; got {scope!r}')
        return scope or "user"



class Key(Connector):
    """A connector that authenticates with a key the person pastes — PostHog, and most REST APIs."""
    kind = "key"

    def __init__(self, name, *, hint=None, **kw):
        super().__init__(name, **kw)
        self.hint = hint   # what a key looks like, e.g. "phx_…" — the field's placeholder

    def validate(self, value):
        """An error to show the person, or None. Runs before anything is stored."""
        return None

    async def bearer(self, ws):
        grant = await credentials.get(ws, self.name)
        return grant["key"] if grant else None


class Endpoint(Key):
    """A connector whose secret IS the address. Zid hands each merchant a private MCP link from
    their dashboard and says to treat it like a password, so there is nothing to send — the link
    is the credential. It reuses the paste field a key already has; `prefix` bounds what counts
    as one, so a typo or a pasted internal address is refused rather than dialled."""
    addressed = True

    def __init__(self, name, *, host, **kw):
        super().__init__(name, **kw)
        self.host = str(host).lower().lstrip("*")   # ".zid.sa" — any subdomain of it, and nothing else

    def _ok(self, url):
        """https, on the declared domain, with no credentials in it. Everything else is someone
        else's server — or an address inside our own network."""
        u = urlparse(str(url or ""))
        h = (u.hostname or "").lower()
        return bool(u.scheme == "https" and not u.username
                    and (h == self.host.lstrip(".") or h.endswith(self.host if self.host.startswith(".") else "." + self.host)))

    def validate(self, value):
        return None if self._ok(value) else f"That should be an https link on {self.host.lstrip('.')}"

    async def bearer(self, ws):
        return None   # nothing to send; the address carries the authority

    async def endpoint(self, ws):
        grant = await credentials.get(ws, self.name)
        url = (grant or {}).get("key")
        return url if self._ok(url) else None


_meta = {}   # mcp url -> its authorization server's metadata


async def _auth_server(mcp_url):
    """RFC 9728, then RFC 8414: the MCP server names its authorization server; that server publishes its endpoints."""
    if mcp_url in _meta:
        return _meta[mcp_url]
    import httpx2
    u = urlparse(mcp_url)
    origin = issuer = f"{u.scheme}://{u.netloc}"
    async with httpx2.AsyncClient(timeout=15) as h:
        for path in (f"/.well-known/oauth-protected-resource{u.path}", "/.well-known/oauth-protected-resource"):
            r = await h.get(origin + path)
            if r.status_code == 200 and r.json().get("authorization_servers"):
                issuer = r.json()["authorization_servers"][0]
                break
        for path in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
            r = await h.get(issuer.rstrip("/") + path)
            if r.status_code == 200:
                _meta[mcp_url] = r.json()
                return _meta[mcp_url]
    raise RuntimeError(f"{mcp_url}: no authorization server metadata")


CLIENT_NAME = "Cycls"   # what a provider's consent screen calls us; changing it re-registers on next connect


async def _register(meta, redirect, name):
    """Dynamic client registration (RFC 7591): a public client with PKCE and one redirect — no app to pre-register."""
    import httpx2
    async with httpx2.AsyncClient(timeout=15) as h:
        r = await h.post(meta["registration_endpoint"], json={
            "client_name": CLIENT_NAME, "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"})
    r.raise_for_status()
    return {"client_id": r.json()["client_id"], "redirect": redirect, "issuer": meta.get("issuer"), "name": CLIENT_NAME}


def _due(grant):
    """A grant that names its expiry and is within a minute of it; `expires_at: None` never expires."""
    return grant.get("expires_at") is not None and grant["expires_at"] < time.time() + 60


class OAuth2(Connector):
    kind = "oauth"

    def __init__(self, name, *, authorize=None, token=None, client_id=None, secret=None, scopes=(), extra=None, mcp=None, permanent=False, **kw):
        super().__init__(name, **kw)
        if not mcp and not (authorize and token and client_id):
            raise ValueError("OAuth2 needs authorize, token and client_id — or mcp=<server url> to discover them")
        self.authorize, self.token = authorize, token
        self.client_id, self.secret, self.scopes = client_id, secret, list(scopes)
        self.permanent = permanent   # the provider documents tokens that never expire (GitHub OAuth apps): a sign-in naming no lifetime and no refresh token is kept as is
        self.extra, self.mcp = dict(extra or {}), mcp   # mcp: a server that publishes its auth server and registers clients on the fly

    async def client(self, ws, redirect):
        """The endpoints and client to use: the registered app's, or — for an MCP server — discovered from its
        metadata and registered once per org, the client remembered in the org's `.org` slot."""
        if not self.mcp:
            return {"authorize": self.authorize, "token": self.token, "client_id": _val(self.client_id), "resource": None}
        meta, db = await _auth_server(self.mcp), _orgdb(ws)
        row = await db.get(f"clients/{self.name}")
        if not row or row.get("redirect") != redirect or row.get("issuer") != meta.get("issuer") or row.get("name") != CLIENT_NAME:
            row = await _register(meta, redirect, self.name)
            await db.put(f"clients/{self.name}", row)
        return {"authorize": meta["authorization_endpoint"], "token": meta["token_endpoint"], "client_id": row["client_id"], "resource": self.mcp}

    def authorize_url(self, client, redirect_uri, state, verifier):
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        return client["authorize"] + "?" + urlencode({
            "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect_uri,
            "scope": " ".join(self.scopes), "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            **({"resource": client["resource"]} if client["resource"] else {}), **self.extra})

    async def _token(self, client, **form):
        import httpx2
        secret = None if self.mcp else _val(self.secret)   # a discovered client has none
        async with httpx2.AsyncClient(timeout=30) as h:
            # GitHub answers form-encoded unless asked otherwise, and `.json()` would throw on it.
            r = await h.post(client["token"], headers={"Accept": "application/json"},
                             data={"client_id": client["client_id"], **({"client_secret": secret} if secret else {}),
                                   **({"resource": client["resource"]} if client["resource"] else {}), **form})
        r.raise_for_status()
        t = r.json()
        if "access_token" not in t:   # Slack answers 200 with {"ok": false, "error": …} — a KeyError would hide why
            error = t.get("error")   # a code, never the provider's free text or body
            raise RuntimeError(f"{self.name}: {error if isinstance(error, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', error) else 'token request failed'}")
        unrenewable = self.permanent and "expires_in" not in t and not t.get("refresh_token") and form.get("grant_type") == "authorization_code"
        return {"access_token": t["access_token"], "refresh_token": t.get("refresh_token"), "expires_at": None if unrenewable else time.time() + t.get("expires_in", 3600),
                "token_endpoint": client["token"], "client_id": client["client_id"], "resource": client["resource"]}

    async def exchange(self, client, code, redirect_uri, verifier):
        return await self._token(client, grant_type="authorization_code", code=code, redirect_uri=redirect_uri, code_verifier=verifier)

    async def refresh(self, grant):
        client = {"token": grant.get("token_endpoint") or self.token, "client_id": grant.get("client_id") or _val(self.client_id),
                  "resource": grant.get("resource")}   # a grant from before these were stored: the fixed app's
        new = await self._token(client, grant_type="refresh_token", refresh_token=grant["refresh_token"])
        return {**grant, **new, "refresh_token": new["refresh_token"] or grant["refresh_token"]}

    async def bearer(self, ws):
        """A live access token for this workspace's caller, refreshed if stale; None when not connected. One refresh
        at a time per grant — a refresh token may work once (GitHub's does) — and it saves even if the turn that
        started it stops, so the new token is never lost."""
        grant, _ = await credentials.find(ws, self.name)
        if grant and _due(grant):
            if not grant.get("refresh_token"):
                return None   # nothing can renew it, and asking only fails: the person connects again
            key = (self.name, grant.get("refresh_token") or grant["access_token"])
            if not (job := _renewing.get(key)):
                job = _renewing[key] = asyncio.ensure_future(self._renew(ws))
                job.add_done_callback(lambda t: (_renewing.pop(key, None), t.cancelled() or t.exception()))
            grant = await asyncio.shield(job)
        return grant and grant["access_token"]

    async def _renew(self, ws):
        grant, shared = await credentials.find(ws, self.name)   # another container may have refreshed it already
        if grant and _due(grant):
            grant = await self.refresh(grant)
            await credentials.put(ws, self.name, grant, shared=shared)
        return grant
