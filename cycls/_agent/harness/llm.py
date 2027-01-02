"""cycls.LLM — fluent immutable builder for agent loop configuration.

Holds all settings that define how an agent runs: model, system prompt, tools,
allowed builtins, token limits, provider credentials, runtime knobs. Call
`.run(context=...)` to execute the loop — `context` is the only runtime input.

`.run` yields typed `Event`s (see `cycls._agent.harness.events`): the agent body
`to_ui`s them through, or pattern-matches first to hook the loop. `.loop(fn)`
swaps in a different loop entirely (the building blocks — `make_provider`,
`Session`, `build_tools`, `dispatch`, `compact`, `events` — live in
`cycls._agent.harness`).

Everything else lives on the builder. State is where you built it, not where
you invoked it.
"""


class Subagent:
    """An agent the main one can hand work to by name (the `Agent` builtin, `LLM.subagents`), following the
    developer's fixed `instructions` instead of the main agent's system prompt. `description` tells the main agent
    when to pick it. `loop=False` gives it no tools, so it answers once from its instructions and the brief:
    translating, reviewing, summarising."""
    def __init__(self, name, description, instructions, *, loop=True):
        if not (name and description and instructions):
            raise ValueError("cycls.Subagent needs a name, a description and instructions")
        self.name, self.description, self.instructions, self.loop = name, description, instructions, loop


class LLM:
    def __init__(self):
        self._model = None
        self._system = ""
        self._tools = []
        self._deferred = {}
        self._allowed_tools = []
        self._max_tokens = None   # None = 8k default
        self._context = None      # None = 1M default
        self._price = None
        self._bash_timeout = 120
        self._bash_network = True
        self._base_url = None
        self._api_key = None
        self._headers = None
        self._handlers = {}
        self._labels = {}
        self._icons = {}
        self._pictures = {}
        self._titles = {}
        self._details = frozenset()
        self._mcp = []
        self._connectors = []
        self._loop = None
        self._thinking = "adaptive"
        self._vision = True
        self._web_search = "brave"
        self._transcribe = None
        self._instructions = "AGENT.md"
        self._skills = []
        self._extra_body = None
        self._subagents = ()
        self._at_once = None

    def _copy(self, **updates):
        new = LLM.__new__(LLM)
        new.__dict__ = {**self.__dict__, **updates}
        return new

    def __setstate__(self, state):
        """Unpickled where the agent runs, at boot: the skills it ships are known before its first turn, so the
        Skills tab lists them on a fresh instance too, and `warm_up` knows what to ready."""
        self.__dict__.update(state)
        _booted.append(self)
        if state.get("_skills"):
            from ..tools import skills
            skills.configure(state["_skills"])

    # ---- Fluent builders ----

    def model(self, name):          return self._copy(_model=name)
    def system(self, text, base=True):
        """The agent's prompt, after the harness's own; `base=False`: this prompt alone."""
        return self._copy(_system=text, _base=base)
    def tools(self, tools):         return self._copy(_tools=list(tools))
    def defer(self, name, tools, about=""):
        """Custom tools kept out of every request until a chat needs them, as a connector's are: one line in the
        system prompt, loaded by `find_tools` (matched on `name` and `about` alone, so `about` names the subject)
        or by a first call. Their handlers are registered with `.on` as usual."""
        return self._copy(_deferred={**getattr(self, "_deferred", {}), name: (about, list(tools))})
    def allowed_tools(self, names): return self._copy(_allowed_tools=list(names))
    def max_tokens(self, n):        return self._copy(_max_tokens=n)
    def context(self, n):
        """Model context window in tokens — sets when compaction kicks in."""
        return self._copy(_context=n)
    def price(self, *, input=0.0, output=0.0, cache_read=0.0, cache_write=0.0):
        """Token prices in USD per 1M, for cost tracking. Unset → costs report as $0."""
        return self._copy(_price=(input, output, cache_read, cache_write))
    def bash_timeout(self, secs):   return self._copy(_bash_timeout=secs)
    def sandbox(self, *, network=True):
        """Configure the bash sandbox. Network is ON by default; pass
        network=False when the agent doesn't need curl/pip/git — a
        prompt-injected bash can exfiltrate anything it can read."""
        return self._copy(_bash_network=network)
    def base_url(self, url):        return self._copy(_base_url=url)
    def api_key(self, key):         return self._copy(_api_key=key)
    def headers(self, mapping):
        """Extra HTTP headers sent with every model request — for endpoints
        that authenticate outside the bearer key (Modal proxy, Cloudflare
        Access, corporate gateways). None clears."""
        return self._copy(_headers=dict(mapping) if mapping else None)
    def on(self, name, handler, *, label=None, icon=None, details=False, picture=None, title=None):
        """Register an async handler for a custom tool by name. The handler's
        return value is both yielded to the stream (body sees it as a normal
        event) and packaged as the tool_result sent back to the model.
        `label` renders the step line in the UI from the tool input
        (input dict → str), like Bash(command) for builtins; without it the
        first string value of the input is shown.
        `icon` is an image url shown where a connector's logo goes.
        `details=True` gives the step the connector treatment — it opens into
        Request and Response — and the result then goes there instead of into
        the chat; the model still receives all of it.
        `picture` marks a tool that makes a picture: input → its shape ("16:9").
        The chat holds a frame of that shape while it runs, and shows the
        picture the tool opens (`open_canvas`) in its place.
        `title` is what the tool did, in plain words for people who don't read code ("checked live prices"): the
        collapsed line of steps says it, and the step line is then the label alone, as a sentence, never
        `name(input)`. It, and what `label` returns, can be one string or one per UI language
        ({"en": …, "ar": …})."""
        return self._copy(_handlers={**self._handlers, name: handler},
                          _labels={**self._labels, name: label} if label else self._labels,
                          _icons={**self._icons, name: icon} if icon else self._icons,
                          _pictures={**self._pictures, name: picture} if picture else self._pictures,
                          _titles={**getattr(self, "_titles", {}), name: title} if title else getattr(self, "_titles", {}),
                          _details=self._details | {name} if details else self._details)

    def instructions(self, path):
        """Workspace instructions file auto-loaded into the system prompt each
        turn (default "AGENT.md" at the workspace root, capped at 24KB).
        Pass None to disable."""
        return self._copy(_instructions=path)

    def skills(self, *sources):
        """Ship skills with the agent: each source is a directory of skill
        folders (<name>/SKILL.md + support files), or a single skill folder.
        Shipped skills are read-only — their dirs mount at /skills/<name> in
        the bash sandbox. A team workspace's own skills and each person's own
        (published with the `skill` tool, docs/notes/skills.md) join them and
        win name collisions. `.skills(None)` disables skills entirely. `skill`
        is a reserved tool name."""
        if sources == (None,): return self._copy(_skills=None)
        return self._copy(_skills=[*(self._skills or []), *sources])

    def extra_body(self, params):
        """Vendor-specific request extras sent with every model call, merged
        after the built-in thinking mapping — your keys win. The escape hatch
        for unmapped vendors/params, e.g. `.extra_body({"reasoning_effort":
        "low"})`. None clears."""
        return self._copy(_extra_body=dict(params) if params else None)

    def subagents(self, *kinds, at_once=None):
        """The agents the `Agent` builtin starts (on with `"Agent"` in `.allowed_tools`): `cycls.Subagent`s with
        fixed instructions, which the main agent picks by name next to the general one that follows its brief
        alone, and how many work at once (default 4)."""
        return self._copy(_subagents=(*getattr(self, "_subagents", ()), *kinds),
                          _at_once=at_once or getattr(self, "_at_once", None))

    def agents(self, *refs):
        """Other Cycls agents this one may consult (`cycls.AgentRef`), all through one `consult` tool, the agent's face
        on its card in the chat. Each must name this agent in its `Web.delegation(callers=)`."""
        return self._copy(_agents=(*getattr(self, "_agents", ()), *refs))

    def connectors(self, *os):
        """Connectors whose tools the loop should offer. A cycls.Key with `api=` and no MCP
        server becomes one `{name}_request` tool; declare the same objects on cycls.Web."""
        return self._copy(_connectors=[*self._connectors, *os])

    def mcp(self, *servers):
        """Connect to one or more remote MCP servers (cycls.MCP). Their tools
        run server-side via the Anthropic MCP connector — anthropic/* only."""
        return self._copy(_mcp=[*self._mcp, *servers])

    def thinking(self, spec):
        """Reasoning control, mapped per provider. `"adaptive"` (default) lets
        the model decide; `"low"|"medium"|"high"` sets a unified effort level
        (Anthropic `effort`, OpenAI/Gemini `reasoning_effort`); None disables
        where the provider allows it (GLM). An int is a legacy Anthropic
        token budget. Auto-disabled on models without thinking (Haiku)."""
        return self._copy(_thinking=spec)

    def vision(self, enabled=True):
        """Whether the model accepts base64 media (images, PDFs) in messages.
        ON by default. Pass False for text-only models (GLM, most local/vLLM):
        attached media then stays in the workspace and the model gets a note
        naming the file so it can extract the content with tools, instead of
        the provider rejecting the whole request."""
        return self._copy(_vision=enabled)

    def web_search(self, mode="brave"):
        """Web search backend when `WebSearch` is allowed. `"brave"` (default) is
        our portable search + fetch pair — works on any model and needs
        `BRAVE_API_KEY`; without the key it falls back to the provider's native
        search where one exists. `"native"` forces the provider's server-side
        search (Anthropic only, for now; skipped with a warning elsewhere)."""
        return self._copy(_web_search=mode)

    def transcribe(self, model, *, base_url=None, api_key=None, headers=None):
        """What hears the Transcribe tool: "cycls/<name>", a function deployed under your key that answers as
        examples/functions/transcribe.py does (unset: cycls/cycls-transcribe), or a service with its `base_url`,
        "humain/<model>" or "elevenlabs/<model>", which also tells voices apart; `api_key`, else
        HUMAIN_VOICE_API_KEY or ELEVENLABS_API_KEY from the environment. Web.voice takes the same for the mic."""
        from ..transcribe.services import check
        check("transcribe", model, base_url)
        return self._copy(_transcribe={"model": model, "base_url": base_url, "api_key": api_key,
                                       "headers": dict(headers) if headers else None})

    def loop(self, fn):
        """Run a custom loop instead of the built-in one. `fn` is an async
        generator with the default loop's signature (context, system, tools,
        allowed_tools, model, max_tokens, ..., handlers, mcp_servers,
        instructions, skills) that yields `Event`s — accept `**kw` to stay
        compatible as kwargs are added. Building blocks live in `cycls._agent.harness`:
        `default_loop`, `make_provider`, `Session`, `build_tools`, `dispatch`,
        `compact`, `events`."""
        return self._copy(_loop=fn)

    # ---- Execution ----

    async def run(self, *, context, client=None):
        """Run the agent loop with this LLM's configuration, yielding `Event`s.

        `context` is the per-invocation input (messages, user, session).
        `client` injects a pre-built SDK client — used by tests, and by
        deployments needing configuration the builder doesn't cover (custom
        transports, proxies, instrumented clients).
        """
        if self._model is None:
            raise ValueError("LLM.model(...) is required before .run()")
        import asyncio
        from .main import _run
        from ..tools import register_labels
        from ..delegation import READ_ONLY, asker, face, tool
        register_labels(self._labels, icons=self._icons, details=self._details,   # also read by the refetch projection
                        pictures=getattr(self, "_pictures", {}), titles=getattr(self, "_titles", {}))
        loop = self._loop or _run
        # A switch in Settings turns a tool off for this person; it never
        # turns one on the operator didn't allow.
        off = set(getattr(context, "disabled_tools", None) or [])
        kw = dict(
            system=self._system,
            tools=self._tools,
            allowed_tools=[t for t in self._allowed_tools if t not in off],
            model=self._model,
            max_tokens=self._max_tokens,
            bash_timeout=self._bash_timeout,
            bash_network=self._bash_network,
            client=client,
            base_url=self._base_url,
            api_key=self._api_key,
            headers=self._headers,
            handlers=self._handlers,
            mcp_servers=self._mcp,
            api_connectors=self._connectors,
            approvals=getattr(context, "approvals", None) or (), declined=getattr(context, "declined", None) or (),
            auto=getattr(context, "auto", True),
            mentions=getattr(context, "connectors", None) or (),
            thinking=self._thinking,
            vision=self._vision,
            web_search=self._web_search,
            instructions=self._instructions,
            skills=self._skills,
            price=self._price,
            context_window=self._context,
            extra_body=self._extra_body,
        )
        if loop is _run and not getattr(self, "_base", True): kw["base"] = False
        if getattr(context, "connectors_strict", False):   # only when set: a custom loop written before it still runs
            kw["strict_mentions"] = True
        if getattr(self, "_transcribe", None): kw["transcribe"] = self._transcribe   # likewise
        deferred = getattr(self, "_deferred", {})   # only when set: a custom loop written before it still runs
        if consult := getattr(context, "delegation", None):   # another agent asks: read-only, nothing needing the person
            keep = set(consult.get("tools") or ())
            kw.update(allowed_tools=[t for t in kw["allowed_tools"] if t in READ_ONLY or t in keep],
                      tools=[t for t in kw["tools"] if t.get("name") in keep],
                      handlers={k: v for k, v in kw["handlers"].items() if k in keep},
                      mcp_servers=None, api_connectors=(), skills=None, approvals=(), declined=(), mentions=())
            deferred = {}
        elif refs := getattr(self, "_agents", ()):   # depth one: a consulted agent never consults
            faces = await asyncio.gather(*(face(r) for r in refs))
            kw.update(tools=[*kw["tools"], tool(refs, faces)],
                      handlers={**kw["handlers"], "consult": asker(refs, getattr(context, "user", None))})
        team = None
        if loop is _run and "Agent" in kw["allowed_tools"]:
            from types import SimpleNamespace
            from ..tools.agent import BRIEFED, Team
            # An agent starts from its brief, without the tools that need the person or start more agents. One of
            # the developer's follows its own instructions, and with `loop=False` has no tools: it answers once.
            agent_kw = {**kw, "system": f"{kw['system']}\n\n{BRIEFED}" if kw["system"] else BRIEFED,
                        "allowed_tools": [t for t in kw["allowed_tools"] if t not in ("Agent", "Ask", "Suggest")],
                        "mcp_servers": None, "api_connectors": (), "approvals": (), "declined": (), "mentions": (),
                        **({"deferred_tools": deferred} if deferred else {})}
            setup = lambda k: {**agent_kw, "system": f"{k.instructions}\n\n{BRIEFED}",
                               **({} if k.loop else {"allowed_tools": [], "tools": [], "skills": None, "deferred_tools": None})}
            chat_id = getattr(context, "chat_id", None)
            spawn = lambda brief, call, kind=None: _run(context=SimpleNamespace(
                workspace=context.workspace, user=getattr(context, "user", None), chat_id=None, bill=chat_id,
                agent_name=getattr(context, "agent_name", ""),   # its Word comments are signed as the parent's are
                messages=SimpleNamespace(raw=[{"role": "user", "content": brief}])), team=team, me=call,
                **(setup(team.kinds[kind]) if kind else agent_kw))
            team = Team(context.workspace, chat_id, spawn, getattr(self, "_at_once", None), getattr(self, "_subagents", ()))
        try:
            async for ev in loop(context=context, **kw, **({"team": team} if team else {}),
                                 **({"deferred_tools": deferred} if deferred else {})):
                yield ev
        finally:
            if team: await team.close()


_booted = []         # the LLMs unpickled where the agent runs: what `warm_up` readies before a first turn
_warmed = float("-inf")


def warm_up():
    """Ready a first turn, beside whatever asked: each booted LLM's client with a connection open, its connectors'
    tool lists or refusals. Called as the instance starts and whenever a client loads the app; once a minute at most."""
    import time
    from .. import connectors
    global _warmed
    if not _booted or time.monotonic() - _warmed < 60:
        return
    _warmed = time.monotonic()
    connectors.behind(_warm())


async def _warm():
    import asyncio, importlib
    from . import providers
    from .. import connectors
    from ..delegation import face
    from ..logs import log
    servers = [s for llm in _booted for s in llm._mcp if not s._server_side]
    if servers:   # off the event loop: importing the MCP client is the slow part of a first discovery
        await asyncio.to_thread(importlib.import_module, "mcp.client.streamable_http")
    for r in await asyncio.gather(*(providers.warm(l._model, base_url=l._base_url, api_key=l._api_key, headers=l._headers)
                                    for l in _booted if l._model),
                                  *(connectors.warm(s) for s in servers),
                                  *(face(r) for l in _booted for r in getattr(l, "_agents", ())), return_exceptions=True):
        if isinstance(r, Exception):
            log("warn", message=f"warm-up: {type(r).__name__}: {r}")
