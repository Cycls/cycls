"""One agent consulting another (cycls/_agent/delegation.py, docs/rfc-delegation.md): the caller asks with the Cycls key's
token and shows the agent's face on a card; the asked agent answers only callers it names, read-only, in time."""
import asyncio, base64, json
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from cycls._agent import delegation
from cycls._agent.delegation import AgentRef
from cycls._agent.harness.llm import LLM
from cycls._agent.state import load_messages
from cycls._agent.web.routers import to_ui_messages
from cycls._agent.web.server import Config, web
from cycls._function.remote import token_for
from agent_test import FakeStream, _make_context, _make_response, _text_block, _tool_use_block
from web_test import THEME_PATH

KEY = "test-key"
LOGO = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("CYCLS_API_KEY", KEY)
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)   # web search is then the native one: one tool
    delegation._faces.clear()


def _namaa(tmp_path, func, **d):
    return TestClient(web(func, Config(public_path=THEME_PATH, name="namaa", volume=str(tmp_path),
                                       delegation={"callers": ["super"], "tools": [], "timeout": 5, **d})))


def _ask(client, caller="super", token=None, **headers):
    return client.post("/consult", json={"task": "Aramco's dividend?", "context": "for a supply deal", "person": "ab12", "plan": "u:pro"},
                       headers={"x-cycls-caller": caller, "x-cycls-token": token or token_for(KEY, "namaa"), **headers})


def test_the_asked_agent_answers_named_callers_holding_the_key_with_what_it_says_last(tmp_path):
    seen = []

    async def namaa(context):
        seen.append(context)
        yield "Let me look it up."
        yield {"type": "step", "id": "t1", "tool_name": "market"}
        yield {"type": "text", "text": "Aramco yields 6.2%."}
        yield {"type": "sources", "sources": [{"title": "Tadawul", "url": "https://saudiexchange.sa"}]}

    client = _namaa(tmp_path, namaa)
    assert _ask(client, token="wrong").status_code == 403
    assert _ask(client, caller="khitabik").status_code == 403
    got = _ask(client).json()
    assert got == {"report": "Aramco yields 6.2%.", "sources": [{"title": "Tadawul", "url": "https://saudiexchange.sa"}]}
    ctx = seen[-1]
    assert ctx.delegation == {"caller": "super", "tools": []} and ctx.chat_id is None
    assert (ctx.user.id, ctx.user.plan) == ("a2a-super-ab12", "u:pro")
    said = ctx.messages.raw[-1]["content"]
    assert "The super agent consults you" in said and "Aramco's dividend?" in said and "for a supply deal" in said
    assert "Make no files, documents, charts or designs" in said   # super makes the deliverable, from what this finds
    assert "delegation" not in client.get("/config").json()   # who may ask stays server-side


def test_no_list_no_consults_and_a_slow_answer_is_cut_at_the_wait(tmp_path):
    async def slow(context):
        await asyncio.sleep(5)
        yield "late"

    plain = TestClient(web(slow, Config(public_path=THEME_PATH, name="namaa", volume=str(tmp_path))))
    assert _ask(plain).status_code in (404, 405)
    assert _ask(_namaa(tmp_path, slow), **{"x-cycls-wait": "0.2"}).status_code == 504


def _model(*responses, seen=None):
    client, it = MagicMock(), iter(responses)
    def stream(**kw):
        if seen is not None: seen.append(kw)
        return FakeStream(next(it))
    client.messages.stream = stream
    return client


def test_a_consulted_run_keeps_web_search_and_the_tools_it_lists_and_never_consults(tmp_path):
    seen = []
    ctx = _make_context(tmp_path / "ws")
    ctx.chat_id, ctx.delegation = None, {"caller": "super", "tools": ["market"]}
    tools = [{"name": n, "description": n, "input_schema": {"type": "object"}} for n in ("market", "save_note")]
    llm = (LLM().model("anthropic/claude-test").allowed_tools(["WebSearch", "Bash", "Agent"]).tools(tools)
           .on("market", lambda inp: "6.2%").on("save_note", lambda inp: "saved").agents(AgentRef("haseef", "Saudi law.")))
    client = _model(_make_response([_tool_use_block("b1", "bash", {"command": "rm -rf x"})], stop_reason="tool_use"),
                    _make_response([_text_block("6.2%")]), seen=seen)
    asyncio.run(_drain(llm.run(context=ctx, client=client)))
    assert {t["name"] for t in seen[0]["tools"]} == {"web_search", "market"}
    result = seen[1]["messages"][-1]["content"][0]["content"]
    assert result.startswith("Error: `bash` is not available here.")   # called anyway, it never runs


async def _drain(gen):
    return [ev async for ev in gen]


def _namaa_service(asked, status=200):
    def handle(request):
        if request.url.path == "/config":
            return httpx.Response(200, json={"pass_metadata": {"en": {"name": "Namaa", "logo": LOGO}, "ar": {"name": "نمـــاء", "logo": LOGO}}})
        asked.append(request)
        return httpx.Response(status, json={"report": "Aramco yields **6.2%**.", "sources": [{"title": "Tadawul", "url": "https://saudiexchange.sa"}]})
    return handle


def _wire(monkeypatch, handle):
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(delegation, "ME", "super")


def test_the_caller_asks_with_the_key_and_shows_the_agents_face_and_answer(tmp_path, monkeypatch):
    asked, seen = [], []
    _wire(monkeypatch, _namaa_service(asked))
    ctx = _make_context(tmp_path / "ws")
    ctx.user.id, ctx.user.plan = "user_123", "u:pro"
    llm = LLM().model("anthropic/claude-test").agents(AgentRef("namaa", "Saudi market data.", url="http://namaa.test", timeout=120),
                                                       AgentRef("haseef", "Saudi law.", url="http://haseef.test"))
    client = _model(_make_response([_tool_use_block("c1", "consult", {"agent": "namaa", "task": "Aramco's dividend?", "timeout": 999})],
                                   stop_reason="tool_use"),
                    _make_response([_text_block("Aramco pays 6.2%.")]), seen=seen)
    evs = asyncio.run(_drain(llm.run(context=ctx, client=client)))

    offered = next(t for t in seen[0]["tools"] if t["name"] == "consult")   # one tool for every agent, each by name
    assert offered["input_schema"]["properties"]["agent"]["enum"] == ["namaa", "haseef"]
    assert "- namaa (Namaa): Saudi market data." in offered["description"]
    assert offered["input_schema"]["properties"]["timeout"]["maximum"] == 300
    req = asked[0]
    assert (req.headers["x-cycls-token"], req.headers["x-cycls-caller"]) == (token_for(KEY, "namaa"), "super")
    assert req.headers["x-cycls-wait"] == "120"   # the model asked for more than namaa's limit
    body = json.loads(req.content)
    assert body["task"] == "Aramco's dividend?" and body["plan"] == "u:pro" and "user_123" not in req.content.decode()
    face = {"agent": "namaa", "names": {"en": "Namaa", "ar": "نماء"},
            "icon": "data:image/svg+xml;base64," + base64.b64encode(LOGO.encode()).decode()}
    cards = [e for e in evs if isinstance(e, dict) and e.get("id") == "c1" and e.get("type") == "step"]
    assert cards[0]["delegate"] == {**face, "task": "Aramco's dividend?"}
    assert cards[-1]["ok"] is True and cards[-1]["delegate"]["report"] == "Aramco yields **6.2%**."
    assert any(e.get("type") == "sources" and e.get("id") == "c1" for e in evs if isinstance(e, dict))
    told = seen[1]["messages"][-1]["content"][0]["content"]
    assert told.startswith('<agent-report from="namaa">\nAramco yields **6.2%**.\n</agent-report>') and delegation.NOTICE in told

    reloaded = to_ui_messages(asyncio.run(load_messages(ctx.workspace, ctx.chat_id)))[-1]["parts"]
    steps = [p for p in reloaded if p.get("type") == "step"]
    assert len(steps) == 1 and steps[0]["delegate"]["report"] == "Aramco yields **6.2%**." and steps[0]["delegate"]["names"]["ar"] == "نماء"


def test_a_refused_consult_is_an_error_to_the_model_and_a_failed_card(tmp_path, monkeypatch):
    seen = []
    _wire(monkeypatch, _namaa_service([], status=403))
    llm = LLM().model("anthropic/claude-test").agents(AgentRef("namaa", "Saudi market data.", url="http://namaa.test"))
    client = _model(_make_response([_tool_use_block("c1", "consult", {"agent": "namaa", "task": "Aramco?"}),
                                    _tool_use_block("c2", "consult", {"agent": "nobody", "task": "Hi?"})], stop_reason="tool_use"),
                    _make_response([_text_block("I couldn't reach Namaa.")]), seen=seen)
    evs = asyncio.run(_drain(llm.run(context=_make_context(tmp_path / "ws"), client=client)))
    refused, unknown = (r["content"] for r in seen[1]["messages"][-1]["content"])
    assert refused.startswith("Error: couldn't consult namaa: it does not take questions from this agent")
    assert unknown.startswith("Error: no agent named 'nobody'. Ask one of: namaa.")
    card = [e for e in evs if isinstance(e, dict) and e.get("id") == "c1" and "ok" in e][-1]
    assert card["ok"] is False and "report" not in card["delegate"]


def test_a_consult_never_outlives_its_caller_or_its_wait():
    async def work(log):
        try: await asyncio.sleep(10); log.append("finished")
        except asyncio.CancelledError: log.append("stopped"); raise

    async def go(wait, gone_after):
        log, start = [], asyncio.get_running_loop().time()
        async def gone(): return asyncio.get_running_loop().time() - start > gone_after
        try: await delegation.within(work(log), wait, gone)
        except TimeoutError: log.append("cut")
        return log

    assert asyncio.run(go(wait=5, gone_after=0.2)) == ["stopped", "cut"]   # the caller stopped: so does the run, at once
    assert asyncio.run(go(wait=0.3, gone_after=99)) == ["stopped", "cut"]  # its wait ran out
    async def quick(): return "6.2%"
    assert asyncio.run(delegation.within(quick(), 5, lambda: asyncio.sleep(0, result=False))) == "6.2%"
