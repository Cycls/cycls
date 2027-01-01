"""Tests for the Agent loop in cycls/_agent.

Mocks the Anthropic streaming API to test incremental history saving
and crash recovery without hitting a real LLM.
"""
import asyncio, json, os, re
import sys
import types
from pathlib import Path
import contextlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from cycls._agent.harness import providers as _providers
from cycls._agent.harness.main import (_run, MAX_RETRIES, MAX_CONTINUATIONS, MAX_PAUSES, MAX_DROPPED, _dropped, _stream_with_retry,
                                      STREAK_WARN, STREAK_STOP,
                                      _is_retryable, _ingest, DEFAULT_WINDOW, DEFAULT_MAX_TOKENS)


@pytest.fixture(autouse=True)
def _clear_client_cache():
    """The harness caches one SDK client per vendor. Tests patch the anthropic
    module per-test, so the cache must be reset between them."""
    _providers._clients.clear()
    yield
    _providers._clients.clear()
from cycls._agent.harness.compact import COMPACT_AT, COMPACT_BUFFER, compact
from cycls._agent.harness.main import _chat_title as _named   # the real one: tests stub it (conftest)
from cycls._agent.harness.events import Turn, to_ui
from cycls._agent.tools import MAX_OUTPUT, _exec_bash, _exec_read, _exec_edit, _resolve_path, skills
from cycls._agent.state import load_messages, load_tail
from cycls._app.db import workspace


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _read_history(ctx):
    """Sync test helper around the async load_messages."""
    return asyncio.run(load_messages(ctx.workspace, ctx.chat_id))


def _make_context(ws):
    ctx = types.SimpleNamespace()
    ws = Path(ws)
    ctx.workspace = workspace(ws.name, ws.parent, base=f"file://{ws.parent}")
    ctx.chat_id = "test-chat"
    user = types.SimpleNamespace()
    ctx.user = user
    ctx.messages = types.SimpleNamespace()
    ctx.messages.raw = [{"role": "user", "content": "do stuff"}]
    return ctx


def _tool_use_block(tool_id, name="bash", inp=None):
    b = MagicMock()
    b.type = "tool_use"
    b.name = name
    b.id = tool_id
    b.input = inp or {"command": "echo hi"}
    b.model_dump.return_value = {
        "type": "tool_use", "id": tool_id, "name": name, "input": b.input,
    }
    return b


def _text_block(text="Done!"):
    b = MagicMock()
    b.type = "text"
    b.text = text
    b.model_dump.return_value = {"type": "text", "text": text}
    return b


def _usage(inp=500, out=100):
    u = MagicMock()
    u.input_tokens = inp
    u.output_tokens = out
    u.cache_read_input_tokens = 0
    u.cache_creation_input_tokens = 0
    return u


def _make_response(content_blocks, stop_reason="end_turn", usage=None):
    resp = MagicMock()
    resp.content = content_blocks
    resp.stop_reason = stop_reason
    resp.usage = usage or _usage()
    return resp


class FakeStream:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def __aiter__(self):
        return
        yield

    async def get_final_message(self):
        return self._response


async def _drain(gen):
    """Drain the loop's typed events into the FE-shaped dicts/strings the
    agent body would yield — `_run` emits Events, the body to_ui's them."""
    return [to_ui(ev) async for ev in gen]


def _is_summary(kw):
    return "Summarize the conversation above" in str(kw["messages"][-1])


def _stream(responses, summary="<summary>Summary here</summary>", calls=None):
    """A `messages.stream` mock: a summary request gets `summary` (an Exception raises),
    every other call takes the next of `responses`."""
    def stream(**kw):
        if calls is not None: calls.append(kw)
        if not _is_summary(kw): return FakeStream(next(responses))
        if isinstance(summary, Exception): raise summary
        return FakeStream(_make_response([_text_block(summary)]))
    return stream


@contextlib.contextmanager
def _mock_anthropic(client):
    """A fake anthropic module that returns *client*, in place of that one entry of sys.modules. patch.dict would
    restore all of sys.modules, dropping what the run imported first (pydantic's lazy root_model, through mcp)."""
    mod = types.ModuleType("anthropic")
    mod.AsyncAnthropic = lambda: client
    real = sys.modules.get("anthropic")
    sys.modules["anthropic"] = mod
    try:
        yield
    finally:
        if real is None:
            sys.modules.pop("anthropic", None)
        else:
            sys.modules["anthropic"] = real


def _history_tool_ids(history):
    """Extract (tool_use_ids, tool_result_ids) from a history list."""
    use_ids, result_ids = [], []
    for msg in history:
        content = msg.get("content", [])
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_use":
                use_ids.append(block["id"])
            elif block.get("type") == "tool_result":
                result_ids.append(block["tool_use_id"])
    return use_ids, result_ids


@pytest.fixture
def agent_env(tmp_path):
    """Create workspace + context for agent tests. Returns (ws, ctx) — the
    chat lives in the workspace DB keyed under `chat/{chat_id}/`."""
    ws_root = tmp_path / "tenant"
    ws_root.mkdir()
    ws = str(ws_root)
    return ws, _make_context(ws)


# ---------------------------------------------------------------------------
# Incremental save tests
# ---------------------------------------------------------------------------

def test_history_saved_after_each_tool_round(agent_env):
    """Two tool rounds then final text — all six messages should be on disk."""
    ws, ctx = agent_env

    round1 = _make_response([_tool_use_block("t1")], stop_reason="tool_use")
    round2 = _make_response([_tool_use_block("t2")], stop_reason="tool_use")
    final = _make_response([_text_block("All done")])
    responses = iter([round1, round2, final])

    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))

    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_bash", new_callable=lambda: AsyncMock(return_value="ok")):
        asyncio.run(_drain(_run(context=ctx)))

    history = _read_history(ctx)
    roles = [m["role"] for m in history]
    assert roles == ["user", "assistant", "user", "assistant", "user", "assistant"]


def test_a_replay_runs_the_saved_turn_not_the_request(agent_env):
    """Regenerate: the model gets the turn as it was saved, its attachment read when it was
    sent, not the request's copy of the message, and the turn is not saved twice."""
    from cycls._agent.state import append_messages
    ws, ctx = agent_env
    saved = {"role": "user", "content": [{"type": "text", "text": "summarize"},
                                         {"type": "text", "text": "[Attached: attachments/n.txt]"},
                                         {"type": "text", "text": "     1\tTHE FILE"}],
             "attachments": [{"name": "n.txt", "path": "attachments/n.txt"}]}
    asyncio.run(append_messages(ctx.workspace, ctx.chat_id, [saved], 0))
    ctx.replay = True
    ctx.messages.raw = [{"role": "user", "content": "summarize"}]
    calls, client = [], MagicMock()
    client.messages.stream = _stream(iter([_make_response([_text_block("a new answer")])]), calls=calls)

    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx)))

    assert "THE FILE" in json.dumps(calls[0]["messages"]), "the model was not given the saved turn"
    history = _read_history(ctx)
    assert [m["role"] for m in history] == ["user", "assistant"]
    assert history[0] == saved


def test_a_run_after_a_container_died_mid_tool_tells_the_model(agent_env):
    """A container killed while a tool ran: the next message's run gives the model that call, answered as a stop
    answers it, before the person's words — so it checks rather than runs the step again."""
    from cycls._agent.state import append_messages
    ws, ctx = agent_env
    asyncio.run(append_messages(ctx.workspace, ctx.chat_id, [
        {"role": "user", "content": "read the scan"},
        {"role": "assistant", "content": [{"type": "text", "text": "Running OCR."},
                                          {"type": "tool_use", "id": "t9", "name": "bash", "input": {"command": "python ocr.py"}}]}], 0))
    ctx.messages.raw = [{"role": "user", "content": "كمل"}]
    calls, client = [], MagicMock()
    client.messages.stream = _stream(iter([_make_response([_text_block("Checking first.")])]), calls=calls)

    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx)))

    sent = json.dumps(calls[0]["messages"], ensure_ascii=False)
    assert '"t9"' in sent and "server stopped" in sent and sent.index("server stopped") < sent.index("كمل")
    assert [m["role"] for m in _read_history(ctx)] == ["user", "assistant", "user", "user", "assistant"]


def test_history_survives_crash_after_first_tool_round(agent_env):
    """Crash during round 2 streaming — round 1 history should already be on disk."""
    ws, ctx = agent_env

    round1 = _make_response([_tool_use_block("t1")], stop_reason="tool_use")
    call_count = 0

    def stream_side_effect(**kw):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return FakeStream(round1)
        raise ConnectionError("Lost connection to API")

    mock_client = MagicMock()
    mock_client.messages.stream = stream_side_effect

    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_bash", new_callable=lambda: AsyncMock(return_value="ok")):
        # Harness re-raises after rollback; the encoder owns the user-facing
        # callout + structured log. Test asserts on the raised exception.
        with pytest.raises(ConnectionError, match="Lost connection"):
            asyncio.run(_drain(_run(context=ctx)))

    # Round 1 messages survived on disk
    history = _read_history(ctx)
    assert len(history) >= 3  # user + assistant(tool) + user(result)
    assert history[0]["role"] == "user"
    assert history[1]["role"] == "assistant"
    assert history[2]["role"] == "user"


def test_assistant_turn_is_on_disk_before_its_tools_run(agent_env):
    """A kill mid-batch must not lose the turn that asked for the tools — the
    next run would re-decide and redo every tool it already ran. The spy reads
    the transcript at the moment the tool executes."""
    ws, ctx = agent_env
    seen = {}

    responses = iter([_make_response([_tool_use_block("t1")], stop_reason="tool_use"),
                      _make_response([_text_block("done")])])
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))

    async def _spy(*a, **kw):
        # Raw turn files, not load_messages: normalization drops a trailing
        # unpaired tool_use, which is exactly the turn under test.
        turns, _end = await load_tail(ctx.workspace, ctx.chat_id, 0)
        seen["roles"] = [m["role"] for m in turns]
        return "ok"

    with _mock_anthropic(mock_client), patch("cycls._agent.tools._exec_bash", new=_spy):
        asyncio.run(_drain(_run(context=ctx)))

    assert seen["roles"] == ["user", "assistant"]   # the turn asking for t1 is durable


def test_error_recovery_saves_incrementally(agent_env):
    """When tool execution raises during dispatch, the except handler patches
    error tool_results. Those should be saved incrementally."""
    ws, ctx = agent_env

    # Round 1: edit tool with missing keys → _exec_edit raises KeyError
    bad_edit = _tool_use_block("t1", name="edit", inp={"path": "x.txt"})
    round1 = _make_response([bad_edit], stop_reason="tool_use")
    # After error recovery injects error tool_results, the loop retries and gets final text.
    final = _make_response([_text_block("Recovered")])
    responses = iter([round1, final])

    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))

    history = _read_history(ctx)
    # Should have: user + assistant(bad tool_use) + user(error result) + assistant(final)
    assert len(history) >= 3
    # The error recovery tool_result should be on disk
    error_results = [m for m in history if m["role"] == "user"
                     and isinstance(m.get("content"), list)
                     and any("Error:" in str(r.get("content", "")) for r in m["content"])]
    assert len(error_results) >= 1


def test_no_history_without_session(tmp_path):
    """No chat_id → nothing saved to disk."""
    ws = str(tmp_path / "workspace")
    Path(ws).mkdir()

    ctx = types.SimpleNamespace()
    ctx.workspace = types.SimpleNamespace(root=Path(ws), volume=Path(ws).parent, ws=None)
    ctx.chat_id = None
    ctx.user = None
    ctx.messages = types.SimpleNamespace()
    ctx.messages.raw = [{"role": "user", "content": "hi"}]

    final = _make_response([_text_block("Hello!")])
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(final)

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))

    # `.json`, not `.jsonl` — the store writes the former, so the old glob
    # matched nothing and passed regardless. `add_user` now checkpoints on every
    # session, so this is the only guard that the anonymous one stays in memory.
    assert not list(tmp_path.glob("**/*.json"))


# ---------------------------------------------------------------------------
# File reading tests (replaces editor view tests)
# ---------------------------------------------------------------------------

def test_exec_read_text_file(tmp_path):
    """Read a text file — should return line-numbered output."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "hello.txt").write_text("line1\nline2\nline3")

    result = asyncio.run(_exec_read({"path": "hello.txt"}, str(ws)))
    assert "line1" in result
    assert "line2" in result
    assert "line3" in result


def test_exec_read_with_offset_and_limit(tmp_path):
    """Read with offset and limit should return only the requested range."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "lines.txt").write_text("\n".join(f"line{i}" for i in range(1, 11)))

    result = asyncio.run(_exec_read({"path": "lines.txt", "offset": 3, "limit": 2}, str(ws)))
    assert "line3" in result
    assert "line4" in result
    assert "line2" not in result
    assert "line5" not in result


def test_exec_read_caps_a_large_file_and_says_where_to_continue(tmp_path):
    from cycls._agent.tools import READ_MAX
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "deck.html").write_text("\n".join(f"<p>slide {i}</p>" for i in range(100_000)))

    result = asyncio.run(_exec_read({"path": "deck.html"}, str(ws)))
    assert len(result) < READ_MAX + 100 and "of 100000" in result
    nxt = int(result.rsplit("offset=", 1)[1].rstrip(".]"))
    again = asyncio.run(_exec_read({"path": "deck.html", "offset": nxt}, str(ws)))
    assert again.lstrip().startswith(f"{nxt}\t<p>slide {nxt - 1}</p>")


def test_exec_read_image_returns_base64(tmp_path):
    """Reading a .png file should return an image content block."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)

    result = asyncio.run(_exec_read({"path": "photo.png"}, str(ws)))
    assert isinstance(result, list)
    assert result[0]["type"] == "image"
    assert result[0]["source"]["media_type"] == "image/png"


def test_exec_read_sends_a_picture_past_512_kb_as_a_smaller_copy(tmp_path, monkeypatch):
    """A picture past 512 KB reaches the model through the preview (the model's size); a smaller one goes as it is."""
    from cycls._agent.design import photos
    monkeypatch.setattr(photos, "available", lambda: True)
    monkeypatch.setattr(photos, "preview", lambda data, name: (b"small", "image/jpeg"))
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "big.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (600 * 1024))
    (ws / "small.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (100 * 1024))
    big = asyncio.run(_exec_read({"path": "big.png"}, str(ws)))[0]["source"]
    small = asyncio.run(_exec_read({"path": "small.png"}, str(ws)))[0]["source"]
    assert (big["media_type"], big["data"]) == ("image/jpeg", "c21hbGw=")
    assert small["media_type"] == "image/png" and len(small["data"]) > 100 * 1024


def test_the_smaller_copy_is_1568_px_at_most_and_the_file_is_untouched(tmp_path):
    PIL = pytest.importorskip("PIL.Image")
    import base64, io, os
    ws = tmp_path / "workspace"
    ws.mkdir()
    PIL.frombytes("RGB", (2000, 1600), os.urandom(2000 * 1600 * 3)).save(ws / "photo.png")
    before = (ws / "photo.png").read_bytes()
    src = asyncio.run(_exec_read({"path": "photo.png"}, str(ws)))[0]["source"]
    seen = PIL.open(io.BytesIO(base64.b64decode(src["data"])))
    assert src["media_type"] == "image/jpeg" and seen.size == (1568, 1254)
    assert len(src["data"]) * 3 // 4 < len(before) / 4 and (ws / "photo.png").read_bytes() == before


def test_exec_read_jpeg_extension(tmp_path):
    """Both .jpg and .jpeg should return image/jpeg."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "photo.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * 20)

    result = asyncio.run(_exec_read({"path": "photo.jpg"}, str(ws)))
    assert result[0]["source"]["media_type"] == "image/jpeg"


def test_exec_read_pdf_returns_document(tmp_path):
    """Reading a .pdf should return a document content block."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "doc.pdf").write_bytes(b"%PDF-1.4" + b"\x00" * 20)

    result = asyncio.run(_exec_read({"path": "doc.pdf"}, str(ws)))
    assert isinstance(result, list)
    assert result[0]["type"] == "document"
    assert result[0]["source"]["media_type"] == "application/pdf"


def test_exec_read_nonexistent_file(tmp_path):
    """Reading a missing file should return an error string."""
    ws = tmp_path / "workspace"
    ws.mkdir()

    result = asyncio.run(_exec_read({"path": "nope.txt"}, str(ws)))
    assert "Error" in result
    assert "does not exist" in result


def test_exec_read_binary_file(tmp_path):
    """Reading a file with invalid UTF-8 should return a binary error."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    # Write bytes that will trigger UnicodeDecodeError on .read_text()
    (ws / "data.bin").write_bytes(b"\x80\x81\x82\x83" * 100)

    result = asyncio.run(_exec_read({"path": "data.bin"}, str(ws)))
    assert "Error" in result
    assert "binary" in result


def _parser(monkeypatch, reply):
    """The deployed parser, stubbed: `reply` is its result dict, or an exception it raises."""
    import cycls
    from cycls._agent import tools
    calls = []
    def parse(data, filename, mode):
        calls.append((filename, mode))
        if isinstance(reply, Exception): raise reply
        return {"mode": mode, "page_count": 3, "warnings": [], "error": None, **reply}
    monkeypatch.setattr(tools, "PARSER", "cycls-parser")
    monkeypatch.setattr(cycls, "remote", lambda name, **_: parse)
    return calls


def test_exec_read_parses_documents_to_markdown(tmp_path, monkeypatch):
    """Word, PowerPoint, Excel and PDFs come back as the parser's Markdown, its warnings first."""
    calls = _parser(monkeypatch, {"content": "# التقرير\n\n| a | b |", "warnings": ["page 2: verify"]})
    (tmp_path / "report.docx").write_bytes(b"PK")
    (tmp_path / "report.pdf").write_bytes(b"%PDF-1.4")

    assert asyncio.run(_exec_read({"path": "report.docx"}, str(tmp_path))) == "[page 2: verify]\n# التقرير\n\n| a | b |"
    pdf = asyncio.run(_exec_read({"path": "report.pdf"}, str(tmp_path)))
    assert "3 pages" in pdf and "pages='3-5'" in pdf and "picture: true" in pdf and pdf.endswith("| a | b |")
    assert calls == [("report.docx", "markdown"), ("report.pdf", "markdown")]


def test_exec_read_keeps_a_long_document_in_tmp(tmp_path, monkeypatch):
    """Past the spill size the model gets the beginning, and the whole text waits in .tmp/ to continue from."""
    body = "\n".join(f"line {i} " + "x" * 90 for i in range(1, 501))
    _parser(monkeypatch, {"content": body})
    (tmp_path / "book.epub").write_bytes(b"PK")

    out = asyncio.run(_exec_read({"path": "book.epub"}, str(tmp_path), chat_id="c1"))
    assert len(out) < len(body) and out.startswith("line 1 ")
    kept = next((tmp_path / ".tmp" / "c1").glob("book-*.md"))
    assert kept.read_text() == body and str(kept.relative_to(tmp_path)) in out
    nxt = int(out.rsplit("offset=", 1)[1].split(",")[0])
    assert asyncio.run(_exec_read({"path": str(kept.relative_to(tmp_path)), "offset": nxt, "limit": 1}, str(tmp_path))) \
        .split("\t", 1)[1].startswith(f"line {nxt} ")


def test_exec_read_falls_back_when_the_parser_cannot_help(tmp_path, monkeypatch):
    """Unavailable or failing: `read` does what it did before the parser. A PDF it finds no text in is a scan,
    read by pages."""
    (tmp_path / "scan.pdf").write_bytes(b"%PDF-1.4" + b"\x00" * 20)
    (tmp_path / "notes.docx").write_bytes(b"\x80\x81" * 50)
    for reply in (OSError("unreachable"), {"content": "", "error": "malformed document"}, {"content": "  "}):
        _parser(monkeypatch, reply)
        assert "binary" in asyncio.run(_exec_read({"path": "notes.docx"}, str(tmp_path)))
        out = asyncio.run(_exec_read({"path": "scan.pdf"}, str(tmp_path)))
        if isinstance(reply, dict) and not reply.get("error"):
            assert "a scan" in out and "pages='1-20'" in out
        else:
            assert out[0]["type"] == "document"


def test_exec_read_pages_as_pictures(tmp_path, monkeypatch):
    """`picture: true` shows the pages as images, at any size."""
    from cycls._agent.tools import pdf
    seen = []
    async def extract(path, first, last):
        seen.append((path.name, first, last)); return [{"type": "image", "source": {}}]
    monkeypatch.setattr(pdf, "extract", extract)
    (tmp_path / "small.pdf").write_bytes(b"%PDF-1.4" + b"\x00" * 20)
    out = asyncio.run(_exec_read({"path": "small.pdf", "pages": "1-2", "picture": True}, str(tmp_path)))
    assert out[0]["type"] == "image" and seen == [("small.pdf", 1, 2)]


def test_exec_read_pages_read_each_page_as_text(tmp_path, monkeypatch):
    """`pages` reads each page as the parser does, its page number put right; a scan, or a page whose text
    layer is garbled, is read off its picture — once a chat, then from .tmp/, and of one document so many."""
    import cycls
    from cycls._agent import tools
    from cycls._agent.tools import pdf
    replies = {"3": {"content": "Revenue [Image: page 1, 600×300]", "warnings": ["page 1: verify the numbers on this page"]},
               "4": {"content": "", "warnings": ["1 of 1 page(s) need OCR (page 1)"]},
               "5": {"content": "ا\ufffdمادة ا\ufffdخامسة", "warnings": []}}
    monkeypatch.setattr(tools, "PARSER", "cycls-parser")
    monkeypatch.setattr(cycls, "remote", lambda name, **_: lambda data, filename, mode: {"error": None, "warnings": [], **replies.get(data.decode(), {"content": ""})})
    async def count(path): return 9
    async def split(path, first, last): return [str(n).encode() for n in range(first, last + 1)]
    async def strips(path, n): return [f"{n}a".encode(), f"{n}b".encode()]
    for name, fn in (("page_count", count), ("split", split), ("strips", strips)): monkeypatch.setattr(pdf, name, fn)
    looked = []
    async def look(jpeg):
        looked.append(jpeg); return f"read {jpeg.decode()}"
    (tmp_path / "mixed.pdf").write_bytes(b"%PDF-1.4")
    read = lambda pages, **kw: asyncio.run(_exec_read({"path": "mixed.pdf", "pages": pages}, str(tmp_path), **kw))

    out = read("3-5", chat_id="c1", look=look)
    assert out == ("[page 3]\n[page 3: verify the numbers on this page]\nRevenue [Image: page 3, 600×300]\n\n"
                   "[page 4, read off its picture]\nread 4a\nread 4b\n\n"
                   "[page 5, read off its picture]\nread 5a\nread 5b")
    assert read("3-5", chat_id="c1", look=look) == out and len(looked) == 4
    assert "can't read pictures" in read("4", chat_id="c2")
    assert read("10-12") == "Error: the PDF has 9 pages"

    monkeypatch.setattr(pdf, "SCANS_PER_DOCUMENT", 3)   # c1 has read two of its pages off their pictures
    out = read("6-8", chat_id="c1", look=look)
    assert "read 6a" in out and "[page 7: not read." in out and "[page 8: not read." in out
    assert "read 4a" in read("4", chat_id="c1", look=look)   # one already read is never refused


def test_reader_reads_a_picture_and_bills_it():
    """`look` is one call to the run's own model, the picture and the ask alone, its cost put on the chat."""
    import base64
    from cycls._agent.harness.main import _reader
    from cycls._agent.harness.events import Turn
    sent, billed = [], []
    class Provider:
        async def stream(self, **kw):
            sent.append(kw)
            yield Turn(content=[{"type": "text", "text": " words \n"}], stop_reason="end_turn", input=1030, output=500)
    async def bill(u, **tag): billed.append((u, tag))
    look = _reader(Provider(), bill, max_tokens=8192, thinking="adaptive")
    assert asyncio.run(look(b"jpeg")) == "words"
    assert billed == [((1030, 500, 0, 0), {"picture": True})]
    picture = sent[0]["messages"][0]["content"][0]
    assert picture["type"] == "image" and picture["source"]["data"] == base64.b64encode(b"jpeg").decode()
    assert sent[0]["tools"] == [] and sent[0]["thinking"] == "adaptive"

    class OutOfTokens:   # thinking that used the whole budget leaves no words: a failure, never a blank part
        async def stream(self, **kw):
            yield Turn(content=[], stop_reason="max_tokens", input=1030, output=8192)
    with pytest.raises(RuntimeError):
        asyncio.run(_reader(OutOfTokens(), bill)(b"jpeg"))
    assert billed[-1] == ((1030, 8192, 0, 0), {"picture": True})


# ---------------------------------------------------------------------------
# File editing tests (replaces editor edit tests)
# ---------------------------------------------------------------------------

def test_exec_edit_str_replace(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "f.txt").write_text("hello world")

    result = _exec_edit({"path": "f.txt", "command": "str_replace", "old_str": "hello", "new_str": "goodbye"}, str(ws))
    assert "Replaced" in result
    assert (ws / "f.txt").read_text() == "goodbye world"


def test_edits_to_one_file_in_one_step_all_land(tmp_path):
    from cycls._agent.tools import _TOOLS
    ws = types.SimpleNamespace(root=str(tmp_path))
    (tmp_path / "page.html").write_text("\n".join(f"MARK{i}:old" + "x" * 60000 for i in range(6)))

    async def step():
        calls = [_TOOLS["edit"].run({"path": "page.html", "command": "str_replace", "old_str": f"MARK{i}:old",
                                     "new_str": f"MARK{i}:NEW"}, ws) for i in range(6)]
        return await asyncio.gather(*[asyncio.create_task(c) for c in calls])

    for _ in range(5):
        out = asyncio.run(step())
        assert all(o.startswith("Replaced") for o in out)
        text = (tmp_path / "page.html").read_text()
        assert all(f"MARK{i}:NEW" in text for i in range(6))
        (tmp_path / "page.html").write_text(text.replace(":NEW", ":old"))


def test_exec_edit_create(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()

    result = _exec_edit({"path": "new.txt", "command": "create", "file_text": "fresh file"}, str(ws))
    assert "Created" in result
    assert (ws / "new.txt").read_text() == "fresh file"


def test_exec_edit_insert(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "f.txt").write_text("line1\nline2\n")

    result = _exec_edit({"path": "f.txt", "command": "insert", "insert_line": 1, "new_str": "inserted\n"}, str(ws))
    assert "Inserted" in result
    assert (ws / "f.txt").read_text() == "line1\ninserted\nline2\n"      # after line 1, as the schema says


def test_exec_edit_insert_at_the_top_and_after_a_last_line_without_newline(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "f.txt").write_text("a\nb")

    _exec_edit({"path": "f.txt", "command": "insert", "insert_line": 0, "new_str": "top"}, str(ws))
    assert (ws / "f.txt").read_text() == "top\na\nb"
    _exec_edit({"path": "f.txt", "command": "insert", "insert_line": 3, "new_str": "c"}, str(ws))
    assert (ws / "f.txt").read_text() == "top\na\nb\nc\n"                 # not "bc"


def test_exec_edit_str_replace_not_unique(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "f.txt").write_text("aaa aaa")

    result = _exec_edit({"path": "f.txt", "command": "str_replace", "old_str": "aaa"}, str(ws))
    assert "Error" in result
    assert "2 times" in result


# ---------------------------------------------------------------------------
# Path traversal tests
# ---------------------------------------------------------------------------

def test_resolve_path_blocks_traversal(tmp_path):
    """Paths escaping the workspace must be rejected."""
    ws = tmp_path / "workspace"
    ws.mkdir()

    with pytest.raises(ValueError, match="escapes"):
        _resolve_path("../../etc/passwd", str(ws))


def test_resolve_path_allows_valid(tmp_path):
    """Normal relative paths within workspace must work."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "hello.txt").write_text("world")

    path = _resolve_path("hello.txt", str(ws))
    assert path.exists()
    assert path.name == "hello.txt"


def test_resolve_path_strips_workspace_prefix(tmp_path):
    """Paths prefixed with /workspace/ should work."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "hello.txt").write_text("world")

    path = _resolve_path("/workspace/hello.txt", str(ws))
    assert path.name == "hello.txt"


def test_resolve_path_rejects_tmp_with_a_reason(tmp_path):
    """Every other absolute path is read as workspace-relative, so a /tmp write
    would surface one step later as "does not exist" — pointing at the download
    rather than at the path. The error names the real rule instead."""
    ws = tmp_path / "workspace"
    ws.mkdir()

    for raw in ("/tmp", "/tmp/report.pdf"):
        with pytest.raises(ValueError, match="not shared"):
            _resolve_path(raw, str(ws))

    # A workspace directory that happens to be called tmp is untouched.
    assert _resolve_path("sub/tmp/x", str(ws)).is_relative_to(ws)


def test_resolve_path_expands_home(tmp_path):
    """HOME is /workspace in the sandbox, so `~/x` names a workspace file —
    it used to land in a literal `~` directory."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "hello.txt").write_text("world")

    assert _resolve_path("~/hello.txt", str(ws)) == (ws / "hello.txt").resolve()


def test_exec_read_surfaces_the_tmp_reason(tmp_path):
    """The tools return the reason to the model, so it can correct itself."""
    ws = tmp_path / "workspace"
    ws.mkdir()

    out = asyncio.run(_exec_read({"path": "/tmp/report.pdf"}, str(ws)))
    assert out.startswith("Error:") and "workspace" in out


def test_bash_tool_warns_about_tmp():
    """The model composes the download inside the bash tool, so the rule has to
    be there — the write itself succeeds, so nothing else corrects it in time."""
    from cycls._agent.tools import build_tools

    (bash,) = build_tools(["Bash"], None)
    assert "/tmp" in bash["description"]


def test_exec_read_blocks_path_traversal(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()

    result = asyncio.run(_exec_read({"path": "../../etc/passwd"}, str(ws)))
    assert "Error" in result

    result = asyncio.run(_exec_read({"path": "/etc/passwd"}, str(ws)))
    assert "Error" in result


# ---------------------------------------------------------------------------
# Tool history corruption tests
# ---------------------------------------------------------------------------

def test_tool_result_always_follows_tool_use_on_crash(agent_env):
    """Every tool_use id in history must have a matching tool_result,
    even when tool execution crashes mid-way."""
    ws, ctx = agent_env

    bad_edit = _tool_use_block("crash-1", name="edit", inp={"path": "x.txt"})
    round1 = _make_response([bad_edit], stop_reason="tool_use")
    final = _make_response([_text_block("Recovered")])
    responses = iter([round1, final])

    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))

    history = _read_history(ctx)
    use_ids, result_ids = _history_tool_ids(history)
    assert use_ids == result_ids


def test_tool_result_present_after_bash_timeout(agent_env):
    """Simulates a bash timeout. The tool_result with the timeout error
    must be saved so follow-up messages don't trigger 400 errors."""
    ws, ctx = agent_env

    bash_block = _tool_use_block("timeout-1", name="bash",
                                  inp={"command": "pip install heavy-package"})
    round1 = _make_response([bash_block], stop_reason="tool_use")
    final = _make_response([_text_block("Sorry about the timeout")])
    responses = iter([round1, final])

    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))

    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_bash",
               new_callable=lambda: AsyncMock(return_value="Error: Command timed out after 300s")):
        asyncio.run(_drain(_run(context=ctx)))

    history = _read_history(ctx)
    use_ids, result_ids = _history_tool_ids(history)
    assert use_ids == result_ids
    timeout_result = [b for m in history for b in (m.get("content") or [])
                      if isinstance(b, dict) and b.get("tool_use_id") == "timeout-1"]
    assert len(timeout_result) == 1
    assert "timed out" in timeout_result[0]["content"]


def test_multiple_tool_calls_all_get_results(agent_env):
    """When the LLM issues multiple parallel tool calls and one fails,
    ALL tool_use ids must still have matching tool_results."""
    ws, ctx = agent_env

    block_ok = _tool_use_block("ok-1", inp={"command": "echo ok"})
    block_fail = _tool_use_block("fail-1", inp={"command": "pip install heavy"})
    round1 = _make_response([block_ok, block_fail], stop_reason="tool_use")
    final = _make_response([_text_block("Done")])
    responses = iter([round1, final])

    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))

    async def mock_bash(cmd, cwd, **kw):
        if "heavy" in cmd:
            return "Error: Command timed out after 300s"
        return "ok"

    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_bash", side_effect=mock_bash):
        asyncio.run(_drain(_run(context=ctx)))

    history = _read_history(ctx)
    use_ids, result_ids = _history_tool_ids(history)
    assert sorted(use_ids) == sorted(result_ids)


# ---------------------------------------------------------------------------
# Bash timeout tests (_exec_bash directly)
# ---------------------------------------------------------------------------

def _proc(out=b"", code=0):
    """What `Sandbox.run` reads of a process: its output and return code (None: still running). No such group."""
    stdout = asyncio.StreamReader()
    stdout.feed_data(out)
    stdout.feed_eof()
    return types.SimpleNamespace(pid=2**22 + 7, returncode=code, stdout=stdout, stderr=None)


def test_exec_bash_returns_error_on_timeout(tmp_path):
    """_exec_bash must return a timeout error string when the process hangs."""
    ws = str(tmp_path / "workspace")
    Path(ws).mkdir()

    async def run():
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_proc(b"halfway", None))):   # never exits
            return await _exec_bash("sleep 60", ws, timeout=0.2)

    result = asyncio.run(run())

    assert result.startswith("Error: timed out after 0.2s") and result.endswith("halfway")


# ---------------------------------------------------------------------------
# Bash output truncation tests
# ---------------------------------------------------------------------------

def test_exec_bash_truncates_large_output(tmp_path):
    """Output exceeding MAX_OUTPUT chars must be truncated with marker."""
    ws = str(tmp_path / "workspace")
    Path(ws).mkdir()

    big_output = ("x" * (MAX_OUTPUT + 10000)).encode()

    async def run():
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_proc(big_output))):
            return await _exec_bash("echo big", ws)

    result = asyncio.run(run())
    assert len(result) < MAX_OUTPUT + 1000
    assert "truncated" in result


# ---------------------------------------------------------------------------
# API error recovery tests
# ---------------------------------------------------------------------------

def test_api_400_after_tool_results_shows_error(agent_env):
    """When the API rejects tool_results (e.g. oversized content), and the last
    message is tool_results (not unresolved tool_use), the error is shown to the
    user since recovery only handles unresolved tool_use blocks."""
    ws, ctx = agent_env

    read_block = _tool_use_block("v1", name="read", inp={"path": "big.pdf"})
    round1 = _make_response([read_block], stop_reason="tool_use")

    call_count = 0

    def stream_side_effect(**kw):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return FakeStream(round1)
        # After tool_results are appended, API rejects them
        raise Exception("messages.1.content.0.tool_result: content too large")

    mock_client = MagicMock()
    mock_client.messages.stream = stream_side_effect

    (Path(ws) / "big.pdf").write_bytes(b"%PDF-1.4" + b"\x00" * 20)

    with _mock_anthropic(mock_client):
        # Harness re-raises; encoder owns user-facing rendering.
        with pytest.raises(Exception, match="content too large"):
            asyncio.run(_drain(_run(context=ctx)))


# ---------------------------------------------------------------------------
# Ingest tests (attachment resolution)
# ---------------------------------------------------------------------------

def test_ingest_plain_string_passthrough(tmp_path):
    ws = str(tmp_path / "workspace")
    Path(ws).mkdir()
    result = asyncio.run(_ingest("just a string", ws))
    assert result == "just a string"


def test_ingest_image_becomes_content_block(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)

    parts = [
        {"type": "text", "text": "what is this?"},
        {"type": "image", "image": "photo.png"},
    ]
    result = asyncio.run(_ingest(parts, str(ws)))
    assert result[0] == {"type": "text", "text": "what is this?"}
    assert result[1] == {"type": "text", "text": "[Attached: photo.png]"}  # filename framing
    assert result[2]["type"] == "image"
    assert result[2]["source"]["media_type"] == "image/png"


def test_ingest_no_vision_image_becomes_note(tmp_path):
    """vision=False: the image stays in the workspace; history gets a note
    naming the file so the model can extract it with tools — no base64 block
    that a text-only provider would reject."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)

    parts = [
        {"type": "text", "text": "what is this?"},
        {"type": "image", "image": "photo.png"},
    ]
    result = asyncio.run(_ingest(parts, str(ws), vision=False))
    assert result[0] == {"type": "text", "text": "what is this?"}
    assert len(result) == 2
    assert '"photo.png"' in result[1]["text"] and "can't see pictures" in result[1]["text"]
    assert all(b["type"] == "text" for b in result)


def test_ingest_no_vision_text_file_still_inlined(tmp_path):
    """vision=False only gates base64 media — plain text attachments inline."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "notes.txt").write_text("hello world")

    result = asyncio.run(_ingest([{"type": "file", "file": "notes.txt"}], str(ws), vision=False))
    assert result[0] == {"type": "text", "text": "[Attached: notes.txt]"}
    assert "hello world" in result[1]["text"]


def test_ingest_unreadable_attachment_names_the_file(tmp_path):
    """Binary/missing attachments must tell the model WHAT was attached — a
    bare error string reads as 'no document', which is what users see."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "report.docx").write_bytes(b"PK\x03\x04\xff\xfe")

    for fname in ("report.docx", "nope.txt"):
        result = asyncio.run(_ingest([{"type": "file", "file": fname}], str(ws)))
        assert len(result) == 1
        assert f'"{fname}"' in result[0]["text"] and "propose a way" not in result[0]["text"]


def test_ingest_video_clip_points_at_footage_only_when_video_is_offered(tmp_path):
    """An attached clip, with Video offered, is sent to `footage` — not to "propose a way to
    extract" it, which once had the model install a recogniser in its sandbox."""
    ws = tmp_path / "workspace"
    (ws / "uploads").mkdir(parents=True)
    # bytes no text codec reads (not UTF-8, nor Windows' cp1252), as in any real clip
    (ws / "uploads" / "Talk.MOV").write_bytes(b"\x00\x00\x00\x18ftypqt  \x81\x8d\x8f\x90\x9d\xff" + b"\x00" * 64)

    offered = asyncio.run(_ingest([{"type": "file", "file": "uploads/Talk.MOV"}], str(ws), video=True))
    assert len(offered) == 1
    assert '"uploads/Talk.MOV"' in offered[0]["text"] and "`footage`" in offered[0]["text"]
    assert "propose a way" not in offered[0]["text"]

    plain = asyncio.run(_ingest([{"type": "file", "file": "uploads/Talk.MOV"}], str(ws)))
    assert '"uploads/Talk.MOV"' in plain[0]["text"] and "footage" not in plain[0]["text"]

    missing = asyncio.run(_ingest([{"type": "file", "file": "uploads/gone.mp4"}], str(ws), video=True))
    assert "footage" not in missing[0]["text"]


def test_ingest_empty_file_ref_passes_through(tmp_path):
    ws = str(tmp_path / "workspace")
    Path(ws).mkdir()
    parts = [{"type": "file"}]  # no fname
    result = asyncio.run(_ingest(parts, ws))
    assert result == parts


# ---------------------------------------------------------------------------
# Context compaction tests
# ---------------------------------------------------------------------------

def test_compaction_triggers_when_approaching_window(agent_env):
    """When input tokens approach context window and enough messages exist, compaction fires."""
    ws, ctx = agent_env

    window = DEFAULT_WINDOW
    high_usage = _usage(inp=int(window * COMPACT_AT) + 1)

    # Build a few tool rounds so the message list clears the compaction guard
    rounds = []
    for i in range(6):
        rounds.append(_make_response([_tool_use_block(f"t{i}")], stop_reason="tool_use", usage=high_usage))
    rounds.append(_make_response([_text_block("Done")], usage=high_usage))
    responses = iter(rounds)

    mock_client = MagicMock()
    mock_client.messages.stream = _stream(responses)

    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_bash", new_callable=lambda: AsyncMock(return_value="ok")):
        items = asyncio.run(_drain(_run(context=ctx)))

    steps = [i for i in items if isinstance(i, dict) and i.get("step") == "Summarizing earlier messages to keep this chat going..."]
    assert len(steps) >= 1


def test_no_compaction_when_under_threshold(agent_env):
    """When input tokens are well under window, no compaction happens."""
    ws, ctx = agent_env

    low_usage = _usage(inp=1000)
    final = _make_response([_text_block("Done")], usage=low_usage)

    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(final)

    with _mock_anthropic(mock_client):
        items = asyncio.run(_drain(_run(context=ctx)))

    steps = [i for i in items if isinstance(i, dict) and i.get("step") == "Summarizing earlier messages to keep this chat going..."]
    assert len(steps) == 0

    history = _read_history(ctx)
    roles = [m["role"] for m in history]
    assert roles == ["user", "assistant"]


def test_compact_returns_internal_summary_pair_plus_recent():
    """compact() asks with the caller's request (system, tools) over the OLD slice + a
    summary-request user message, parses <summary>, strips <analysis>, and returns
    [user(summary, internal), assistant(understood, internal), *recent]."""
    old = [{"role": "user", "content": "older q"},
           {"role": "assistant", "content": [{"type": "text", "text": "older a"}]}]
    # ~100 tokens each ⇒ the 250-token budget keeps these 3, cuts after `old`.
    recent = [{"role": "user", "content": "x" * 400} for _ in range(3)]
    messages = old + recent

    seen = {}
    class FakeProvider:
        async def stream(self, *, messages, max_tokens, **request):
            seen["messages"], seen["max_tokens"], seen["request"] = messages, max_tokens, request
            yield Turn(content=[{"type": "text", "text": "<analysis>scratch work</analysis><summary>User asked about X.</summary>"}],
                       stop_reason="end_turn")

    request = {"system": "the agent's own prompt", "tools": [{"name": "bash"}]}
    result = asyncio.run(compact(FakeProvider(), messages, 250, 8192, request))

    assert [m["role"] for m in result[:2]] == ["user", "assistant"]
    assert result[0].get("internal") is True and result[1].get("internal") is True
    assert "User asked about X." in result[0]["content"]
    assert "scratch work" not in result[0]["content"]  # <analysis> stripped
    assert "Understood" in result[1]["content"]
    assert result[2:] == recent  # recent slice passes through verbatim

    assert seen["max_tokens"] == 8192 and seen["request"] == request
    assert seen["messages"][:-1] == old and seen["messages"][-1]["role"] == "user"
    assert "summary" in seen["messages"][-1]["content"].lower()


def test_compaction_failure_still_saves_history(agent_env):
    """If compaction API call fails, the conversation must still be saved."""
    ws, ctx = agent_env

    window = DEFAULT_WINDOW
    high_usage = _usage(inp=window - DEFAULT_MAX_TOKENS - COMPACT_BUFFER + 1)

    round1 = _make_response([_tool_use_block("t1")], stop_reason="tool_use", usage=high_usage)
    final = _make_response([_text_block("Important answer")])
    responses = iter([round1, final])

    mock_client = MagicMock()
    mock_client.messages.stream = _stream(responses, summary=Exception("API down"))

    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_bash", new_callable=lambda: AsyncMock(return_value="ok")):
        items = asyncio.run(_drain(_run(context=ctx)))

    assert any(isinstance(i, dict) and i.get("action") == "compacted" and i["ok"] is False for i in items)
    history = _read_history(ctx)
    assert len(history) >= 2
    # The actual answer must not be lost
    last = history[-1]["content"]
    text = last[0]["text"] if isinstance(last, list) else last
    assert "Important answer" in text


def test_compaction_appends_marker_and_keeps_raw_history(agent_env):
    """Compaction writes a marker and leaves the raw transcript intact — the
    full history survives for the UI; only the model's projected view shrinks."""
    ws, ctx = agent_env
    from cycls._agent.state import get_compaction

    window = DEFAULT_WINDOW
    high_usage = _usage(inp=window - DEFAULT_MAX_TOKENS - COMPACT_BUFFER + 1)

    rounds = [_make_response([_tool_use_block(f"t{i}")], stop_reason="tool_use", usage=high_usage)
              for i in range(6)]
    rounds.append(_make_response([_text_block("Final answer")], usage=high_usage))
    responses = iter(rounds)

    mock_client = MagicMock()
    mock_client.messages.stream = _stream(responses)

    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_bash", new_callable=lambda: AsyncMock(return_value="ok")):
        asyncio.run(_drain(_run(context=ctx)))

    history = _read_history(ctx)
    assert not any(m.get("internal") for m in history)  # raw transcript, no scaffolding
    assert "Final answer" in "".join(str(m.get("content")) for m in history)
    marker = asyncio.run(get_compaction(ctx.workspace, ctx.chat_id))
    assert marker and marker["summary"].startswith("This session continues") and marker["first_kept"] >= 0
    assert "Summary here" in marker["summary"]


def test_a_run_that_ends_past_the_trigger_compacts_before_it_closes(agent_env):
    """The summary runs while the answer is read, not when the next message waits on it."""
    ctx = _seeded_env(agent_env)
    high = _usage(inp=int(DEFAULT_WINDOW * COMPACT_AT) + 1)
    calls = []
    mock_client = MagicMock()
    mock_client.messages.stream = _stream(iter([_make_response([_text_block("big")], usage=high)]), calls=calls)
    with _mock_anthropic(mock_client):
        items = asyncio.run(_drain(_run(context=ctx)))

    assert [_is_summary(c) for c in calls] == [False, True]   # one answer, then the summary
    # The loop's own request, so the provider serves the summary's prefix from its cache.
    assert calls[1]["system"] == calls[0]["system"] and calls[1]["tools"] == calls[0]["tools"]
    assert calls[1]["messages"][:-1] == calls[0]["messages"][:len(calls[1]["messages"]) - 1]
    assert [i for i in items if isinstance(i, dict) and i.get("action") == "compacted"] == [
        {"type": "ui", "action": "compacted", "tier": 2, "reason": "trigger", "tokens": int(DEFAULT_WINDOW * COMPACT_AT) + 1, "ok": True}]
    assert [i for i in items if isinstance(i, dict) and i.get("step") == "Summarizing earlier messages to keep this chat going..."]
    assert not [i for i in items if isinstance(i, dict) and i.get("type") == "callout"]


def test_max_tokens_autocontinues(agent_env):
    """A cut answer stitches itself back: internal user continuation turn,
    no warning shown."""
    ws, ctx = agent_env
    responses = iter([_make_response([_text_block("part one")], stop_reason="max_tokens"),
                      _make_response([_text_block("part two")])])
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))
    with _mock_anthropic(mock_client):
        items = asyncio.run(_drain(_run(context=ctx)))

    assert not [i for i in items if isinstance(i, dict) and i.get("type") == "callout"]
    history = _read_history(ctx)
    text = str(history)
    assert "part one" in text and "part two" in text
    assert any(m.get("internal") and m["role"] == "user" and "cut off" in str(m["content"])
               for m in history)


def test_max_tokens_continuation_is_bounded(agent_env):
    """Endless cuts stop after MAX_CONTINUATIONS with a visible warning."""
    ws, ctx = agent_env
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(
        _make_response([_text_block("x")], stop_reason="max_tokens"))
    with _mock_anthropic(mock_client):
        items = asyncio.run(_drain(_run(context=ctx)))

    steps = [i for i in items if isinstance(i, dict) and i.get("step") == "Continuing the reply..."]
    assert len(steps) == MAX_CONTINUATIONS
    # not an error: the line the web chat shows a cut-off reply with, and its Continue
    assert [i for i in items if isinstance(i, dict) and i.get("type") == "callout"] == [
        {"type": "callout", "callout": "Stopped before it finished.", "style": "info", "code": "cut_off"}]


def test_a_refusal_says_so_in_plain_words(agent_env):
    """A request the model won't answer: our words and a code for the web chat, never `Stopped: refusal`."""
    ws, ctx = agent_env
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(_make_response([_text_block("")], stop_reason="refusal"))
    with _mock_anthropic(mock_client):
        items = asyncio.run(_drain(_run(context=ctx)))

    assert [i for i in items if isinstance(i, dict) and i.get("type") == "callout"] == [
        {"type": "callout", "callout": "This request couldn't be answered. Try rewording it.", "style": "warning",
         "code": "declined"}]


def test_pause_turn_resume_is_bounded(agent_env):
    """pause_turn resends until the turn completes — but a provider stuck on
    pause_turn stops after MAX_PAUSES instead of looping (and billing) forever."""
    ws, ctx = agent_env
    calls = {"n": 0}
    def stream(**kw):
        calls["n"] += 1
        return FakeStream(_make_response([_text_block("x")], stop_reason="pause_turn"))
    mock_client = MagicMock()
    mock_client.messages.stream = stream
    with _mock_anthropic(mock_client):
        items = asyncio.run(_drain(_run(context=ctx)))

    assert calls["n"] == MAX_PAUSES + 1
    assert any(isinstance(i, dict) and i.get("code") == "cut_off" for i in items)   # Continue picks it up


def _failing_rounds(ctx, command, out="Error: old_str not found in videos/a.video.html", good=lambda i: False):
    """A model that keeps calling bash, round after round (up to 60): `command(i)` is the call,
    `good(i)` whether it works. Returns (rounds the model was given, the turn's events, tool results)."""
    calls = {"n": 0}
    def stream(**kw):
        calls["n"] += 1
        i = calls["n"]
        if i > 60: return FakeStream(_make_response([_text_block("gave up")]))
        return FakeStream(_make_response([_tool_use_block(f"t{i}", inp={"command": command(i)})], stop_reason="tool_use"))
    async def bash(*a, **k):
        return "ok" if good(calls["n"]) else out
    mock_client = MagicMock()
    mock_client.messages.stream = stream
    with _mock_anthropic(mock_client), patch("cycls._agent.tools._exec_bash", new=bash):
        items = asyncio.run(_drain(_run(context=ctx)))
    results = [b["content"] for m in _read_history(ctx) if m["role"] == "user" and isinstance(m["content"], list)
               for b in m["content"] if b.get("type") == "tool_result"]
    return calls["n"], items, results


def test_the_same_failing_call_is_told_then_stops_the_turn(agent_env):
    """A suite turn sent the same failing `edit` 394 times: a failing call sent again as it is gets the same
    answer, so it is the same answer again's (_REPEATED) — told the 3rd and 5th time, the turn stopped at
    the 8th — and carries no second note about failures in a row."""
    from cycls._agent.harness.main import _REPEATED
    ws, ctx = agent_env
    out = "Error: old_str not found in videos/a.video.html"
    rounds, items, results = _failing_rounds(ctx, lambda i: "sed -i s/a/b/ a.html", out=out)
    stop = max(_REPEATED)
    assert rounds == stop
    assert results[0] == results[1] == out
    assert results[2].endswith(_REPEATED[3].format(n=3)) and results[4].endswith(_REPEATED[5].format(n=5))
    assert results[-1].endswith(_REPEATED[stop].format(n=stop))
    assert any(isinstance(i, dict) and "kept giving the same result" in str(i.get("callout", "")) for i in items)


def test_failures_in_a_row_stop_the_turn_even_when_each_call_differs(agent_env):
    ws, ctx = agent_env
    rounds, items, results = _failing_rounds(ctx, lambda i: f"sed -i s/{i}/b/ a.html")
    assert rounds == STREAK_STOP
    assert "in a row have failed" not in results[STREAK_WARN - 2]
    assert f"{STREAK_WARN} tool calls in a row have failed" in results[STREAK_WARN - 1]
    assert "The turn was stopped here" in results[-1]


def test_a_call_that_works_resets_the_failures_in_a_row(agent_env):
    """Every fourth call works: a long, productive turn is not cut off."""
    ws, ctx = agent_env
    rounds, items, results = _failing_rounds(ctx, lambda i: f"sed -i s/{i}/b/ a.html", good=lambda i: i % 4 == 0)
    assert rounds == 61                                   # ran until the model itself stopped
    assert not any("in a row have failed" in r or "stopped here" in r for r in results)
    assert not any(isinstance(i, dict) and "kept failing" in str(i.get("callout", "")) for i in items)


def _seeded_env(agent_env):
    """Run one normal turn so the chat has history to fold, then reset clients."""
    ws, ctx = agent_env
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(_make_response([_text_block("first")]))
    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))
    _providers._clients.clear()
    return ctx


def test_context_overflow_stop_reason_compacts_and_retries(agent_env):
    ctx = _seeded_env(agent_env)
    responses = iter([_make_response([_text_block("partial")], stop_reason="model_context_window_exceeded"),
                      _make_response([_text_block("Recovered")])])
    mock_client = MagicMock()
    mock_client.messages.stream = _stream(responses)
    with _mock_anthropic(mock_client):
        items = asyncio.run(_drain(_run(context=ctx)))

    assert any(isinstance(i, dict) and i.get("step") == "Summarizing earlier messages to keep this chat going..." for i in items)
    history = _read_history(ctx)
    assert "Recovered" in str(history[-1]["content"])
    assert "partial" not in str(history)  # the failed turn was dropped, not saved


def test_context_overflow_error_text_compacts_and_retries(agent_env):
    """Most providers overflow as an error, not a stop_reason."""
    ctx = _seeded_env(agent_env)
    calls = 0
    def stream_side_effect(**kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise Exception("prompt is too long: 1200000 tokens > 1000000 maximum")
        return FakeStream(_make_response([_text_block("Recovered")]))
    mock_client = MagicMock()
    mock_client.messages.stream = stream_side_effect
    with _mock_anthropic(mock_client):
        items = asyncio.run(_drain(_run(context=ctx)))

    assert any(isinstance(i, dict) and i.get("step") == "Summarizing earlier messages to keep this chat going..." for i in items)
    assert "Recovered" in str(_read_history(ctx))


class _FakeSummarizer:
    content = [{"type": "text", "text": "<summary>ok</summary>"}]
    async def stream(self, **kw):
        yield Turn(content=self.content, stop_reason="end_turn")


class _BrokenSummarizer:
    async def stream(self, **kw):
        raise RuntimeError("summarizer down")
        yield


class _EmptySummarizer(_FakeSummarizer):   # a reasoning model that spent its whole budget thinking
    content = [{"type": "text", "text": "<analysis>still thinking</analysis>"}]


class _ToolSummarizer(_FakeSummarizer):   # the request carries the tools now; a tool call is not a summary
    content = [{"type": "tool_use", "id": "t", "name": "bash", "input": {"command": "ls"}}]


def test_compact_shrinks_and_recent_starts_with_user():
    """Result is shorter than the input, and `recent` begins with a user
    message so roles stay alternating after the internal assistant ack."""
    messages = []
    for _ in range(10):
        messages.append({"role": "user", "content": "u" * 400})
        messages.append({"role": "assistant", "content": [{"type": "text", "text": "a" * 400}]})

    result = asyncio.run(compact(_FakeSummarizer(), messages, 200, 8192))

    assert len(result) < len(messages)
    assert result[0]["role"] == "user" and result[0].get("internal") is True
    assert result[1]["role"] == "assistant" and result[1].get("internal") is True
    assert result[2]["role"] == "user"  # alternation preserved across the cut


def test_compact_cut_never_splits_a_tool_pair():
    """The cut lands on a real user turn — never on a tool_result whose
    tool_use would be summarized away, orphaning it."""
    messages = [
        {"role": "user", "content": "u" * 800},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "a"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "r"}]},
        {"role": "user", "content": "next question"},
    ]

    result = asyncio.run(compact(_FakeSummarizer(), messages, 100, 8192))

    assert result[2:] == [{"role": "user", "content": "next question"}]  # pair stayed in `old`


def test_compact_keeps_recent_tool_rounds_without_a_user_turn():
    """One user request + many tool rounds has no plain user turn to cut at —
    the fallback cuts at an assistant boundary instead of folding everything."""
    messages = [{"role": "user", "content": "analyze the files"}]
    for i in range(20):
        messages.append({"role": "assistant", "content": [
            {"type": "tool_use", "id": f"t{i}", "name": "read", "input": {"path": f"f{i}.py"}}]})
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": "r" * 400}]})

    result = asyncio.run(compact(_FakeSummarizer(), messages, 300, 8192))

    recent = result[2:]
    assert recent, "recent window must survive a tool-only tail"
    assert len(recent) < len(messages)
    assert recent[0]["role"] == "assistant"  # cut at a tool_use, its result follows
    assert recent[1]["content"][0]["tool_use_id"] == recent[0]["content"][0]["id"]


def test_compact_shrinks_even_when_summary_fails():
    """A failed, empty or tool-calling summary still shrinks — old turns are dropped, not raised."""
    messages = [{"role": "user", "content": "u" * 400} for _ in range(10)]

    for summarizer in (_BrokenSummarizer(), _EmptySummarizer(), _ToolSummarizer()):
        result = asyncio.run(compact(summarizer, messages, 200, 8192))
        assert len(result) < len(messages)
        assert "could not be summarized" in result[0]["content"]


def test_compact_accumulates_file_ledger():
    """Files from read/edit calls and a prior ledger line carry forward."""
    messages = [
        {"role": "user", "internal": True, "content": "Summary.\n\nFiles touched so far: a.py"},
        {"role": "assistant", "content": [{"type": "tool_use", "name": "edit", "input": {"path": "b.py"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "ok"}]},
        {"role": "user", "content": "x" * 400},
    ]

    result = asyncio.run(compact(_FakeSummarizer(), messages, 50, 8192))

    assert "Files touched so far: a.py, b.py" in result[0]["content"]


def test_cheap_tier_stubs_old_tool_results_instead_of_summarizing(agent_env):
    """Past the trigger with bulky tool calls, the loop stubs the old results and long
    arguments in the model's view — no summary call — and the transcript keeps them.
    A loaded skill is instructions, so its result is never stubbed."""
    ws, ctx = agent_env
    from cycls._agent.state import append_messages, get_compaction
    history = [{"role": "user", "content": "use the deck skill"},
               {"role": "assistant", "content": [{"type": "tool_use", "id": "s0", "name": "skill", "input": {"name": "deck"}}]},
               {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "s0", "content": "[skill: deck]\n\nTitles are 35pt."}]},
               {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}]
    for i in range(12):   # ~50k tokens of tool result per round
        history += [{"role": "user", "content": f"q{i}"},
                    {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": "edit",
                                                        "input": {"path": "f", "new": "n" * 5_000}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": "r" * 200_000}]},
                    {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}]
    asyncio.run(append_messages(ctx.workspace, ctx.chat_id, history, 0))

    high = _usage(inp=int(DEFAULT_WINDOW * COMPACT_AT) + 1)
    responses = iter([_make_response([_tool_use_block("t")], stop_reason="tool_use", usage=high),
                      _make_response([_text_block("Done")])])
    calls = []
    mock_client = MagicMock()
    mock_client.messages.stream = _stream(responses, calls=calls)
    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_bash", new_callable=lambda: AsyncMock(return_value="ok")):
        items = asyncio.run(_drain(_run(context=ctx)))

    assert not any(_is_summary(c) for c in calls)
    assert not [i for i in items if isinstance(i, dict) and i.get("step") == "Summarizing earlier messages to keep this chat going..."]
    blocks = [b for m in calls[-1]["messages"] if isinstance(m["content"], list) for b in m["content"]]
    results = [b["content"] for b in blocks if b.get("type") == "tool_result"]
    inputs = [b["input"] for b in blocks if b.get("type") == "tool_use" and b["name"] == "edit"]
    assert results[0] == "[skill: deck]\n\nTitles are 35pt."
    assert results[1] == "[Old tool result cleared]" and results[-2] == "r" * 200_000
    assert inputs[0] == {"path": "f", "new": "[Old input cleared]"} and inputs[-1]["new"] == "n" * 5_000
    marker = asyncio.run(get_compaction(ctx.workspace, ctx.chat_id))
    assert marker["summary"] is None and marker["cleared"] > 0
    assert "cleared]" not in str(_read_history(ctx))
    assert [i for i in items if isinstance(i, dict) and i.get("action") == "compacted"] == [
        {"type": "ui", "action": "compacted", "tier": 1, "reason": "trigger", "tokens": int(DEFAULT_WINDOW * COMPACT_AT) + 1, "ok": True}]


def test_a_chat_back_after_a_pause_is_cleared_before_its_first_call(agent_env):
    """Idle past COLD_AFTER, the provider cache is gone, so stubbing costs no miss — it runs
    before the first call, at the lower bar. A chat idle for a minute keeps its cache warm."""
    from datetime import datetime, timedelta, timezone
    from cycls._agent.state import append_messages
    ws, ctx = agent_env
    for minutes, cold in ((120, True), (1, False)):
        ctx.chat_id = f"idle-{minutes}"
        history = []
        for i in range(12):
            history += [{"role": "user", "content": f"q{i}"},
                        {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": "read", "input": {"path": "f"}}]},
                        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": "r" * 200_000}]},
                        {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}]
        history[-1]["usage"] = {"input": 1_000, "cached": 600_000,
                                "at": (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()}
        asyncio.run(append_messages(ctx.workspace, ctx.chat_id, history, 0))
        sent = []
        mock_client = MagicMock()
        mock_client.messages.stream = lambda **kw: sent.append(kw["messages"]) or FakeStream(_make_response([_text_block("Done")]))
        with _mock_anthropic(mock_client):
            items = asyncio.run(_drain(_run(context=ctx)))
        _providers._clients.clear()

        assert ("[Old tool result cleared]" in str(sent[0])) is cold
        assert ([i for i in items if isinstance(i, dict) and i.get("action") == "compacted"]
                == ([{"type": "ui", "action": "compacted", "tier": 1, "reason": "cold", "tokens": 601_000, "ok": True}] if cold else []))


def test_pictures_past_one_requests_budget_give_way_newest_first():
    """Every picture, the person's included, counts toward one request's size, newest first: past it the older
    ones give way to a line, the name of an attached one still beside it; a chat under it is sent as it is."""
    from cycls._agent.harness.compact import AWAY, PICTURE_BYTES, recent
    pic = lambda kb: {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "A" * (kb * 1024 * 4 // 3)}}
    msgs = [{"role": "user", "content": [{"type": "text", "text": "[Attached: a.jpg]"}, pic(400)]},
            {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
            {"role": "user", "content": [{"type": "text", "text": "[Attached: b.jpg]"}, pic(400)]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "c.png"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": [pic(400)]}]}]
    assert recent(msgs, budget=2_000_000) == msgs
    out = recent(msgs, budget=1_000_000)
    assert out[0]["content"] == [{"type": "text", "text": "[Attached: a.jpg]"}, {"type": "text", "text": AWAY}]
    assert out[2:] == msgs[2:]
    out = recent(msgs, budget=500_000)
    assert out[2]["content"][1]["text"] == AWAY and out[4] == msgs[4]
    chat = [{"role": "user", "content": [pic(850)]} for _ in range(30)] + [{"role": "user", "content": [pic(1700)]} for _ in range(6)]
    kept = [b for m in recent(chat) for b in m["content"] if b["type"] == "image"]   # the Super chat's 35 MB, Dec 29
    assert sum(len(b["source"]["data"]) * 3 // 4 for b in kept) <= PICTURE_BYTES and recent(chat)[-1] == chat[-1]


def test_a_tools_newest_pictures_stay_in_view(agent_env):
    """A tool's newest pictures stay in the model's view, so a check over a few pages sees them together; a
    line stands in for each older one. A picture the person attached stays, and the transcript keeps all."""
    import base64
    from cycls._agent.harness.compact import PICTURES, SEEN
    from cycls._agent.state import append_messages
    ws, ctx = agent_env
    for i in range(PICTURES + 1):
        (Path(ws) / f"p{i}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([48 + i]) * 64)
    attached = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    asyncio.run(append_messages(ctx.workspace, ctx.chat_id, [
        {"role": "user", "content": [{"type": "text", "text": "this logo"}, attached]},
        {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}], 0))
    read = lambda i: _tool_use_block(f"t{i}", name="read", inp={"path": f"p{i}.png"})
    responses = iter([*(_make_response([read(i)], stop_reason="tool_use") for i in range(PICTURES + 1)),
                      _make_response([_text_block("Done")])])
    calls, client = [], MagicMock()
    client.messages.stream = _stream(responses, calls=calls)
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx)))

    def pictures(call):
        results = [b for m in call["messages"] if isinstance(m["content"], list) for b in m["content"]
                   if b.get("type") == "tool_result"]
        return [[x.get("type") if x.get("type") == "image" else x.get("text") for x in r["content"]] for r in results]
    assert pictures(calls[PICTURES]) == [["image"]] * PICTURES
    assert pictures(calls[PICTURES + 1]) == [[SEEN]] + [["image"]] * PICTURES
    assert attached in calls[PICTURES + 1]["messages"][0]["content"]
    saved = [b for m in _read_history(ctx) if isinstance(m["content"], list) for b in m["content"]
             if b.get("type") == "tool_result"]
    assert [x["type"] for r in saved for x in r["content"]] == ["image"] * (PICTURES + 1)
    assert base64.b64decode(saved[0]["content"][0]["source"]["data"]).startswith(b"\x89PNG")


def _notes(ctx):
    """The repeat notes the tool results carried, in order, as (call index, count)."""
    from cycls._agent.harness.main import _REPEATED
    results = [b for m in _read_history(ctx) if isinstance(m["content"], list) for b in m["content"]
               if b.get("type") == "tool_result"]
    return [(i, n) for i, r in enumerate(results) for n, note in _REPEATED.items()
            if note.format(n=n) in json.dumps(r["content"])]


def test_the_same_answer_again_is_noted_then_the_run_stops(agent_env):
    """The same call answered the same way is no news: a note the 3rd and 5th time, and the run stops at the 8th.
    Counted anywhere in the run, so reading two files in turn (chat a9d536c4's 1, 2, 3, 1, 2…) is caught."""
    ws, ctx = agent_env
    (Path(ws) / "a.txt").write_text("a")
    (Path(ws) / "b.txt").write_text("b")
    read = lambda i: _tool_use_block(f"t{i}", name="read", inp={"path": "ab"[i % 2] + ".txt"})
    responses = iter([*(_make_response([read(i)], stop_reason="tool_use") for i in range(20)),
                      _make_response([_text_block("Done")])])
    calls, client = [], MagicMock()
    client.messages.stream = _stream(responses, calls=calls)
    with _mock_anthropic(client):
        items = asyncio.run(_drain(_run(context=ctx)))
    assert _notes(ctx) == [(4, 3), (5, 3), (8, 5), (9, 5), (14, 8)]   # b.txt's 8th would have been call 15
    assert len(calls) == 15
    assert any(isinstance(i, dict) and i.get("type") == "callout" for i in items)


def test_a_call_made_again_after_a_change_is_not_a_repeat(agent_env):
    """Reading a file again after it changed gets a new answer: never noted, the run goes on."""
    ws, ctx = agent_env

    def responses():
        for i in range(6):
            (Path(ws) / "a.txt").write_text(f"version {i}")
            yield _make_response([_tool_use_block(f"t{i}", name="read", inp={"path": "a.txt"})], stop_reason="tool_use")
        yield _make_response([_text_block("Done")])
    calls, client = [], MagicMock()
    client.messages.stream = _stream(responses(), calls=calls)
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx)))
    assert _notes(ctx) == [] and len(calls) == 7


def test_a_new_chat_is_named_beside_the_reply_once_and_a_rename_wins(agent_env, monkeypatch):
    """A new chat is named from the person's words by a call made beside the reply, written as the run ends with
    a `title` event. A greeting alone waits for more; a chat is named once; a rename made meanwhile wins; an older
    chat (no `titleSource`) keeps the title it has."""
    from cycls._agent.harness import main
    from cycls._agent.state import get_meta, put_meta
    seen = []

    async def named(provider, said, **kw):
        seen.append(said)
        return "Riyadh trip plan"
    monkeypatch.setattr(main, "_chat_title", named)
    ws, ctx = agent_env

    def run(text):
        ctx.messages.raw = [{"role": "user", "content": text}]
        client = MagicMock()
        client.messages.stream = lambda **kw: FakeStream(_make_response([_text_block("Sure")]))
        with _mock_anthropic(client):
            return asyncio.run(_drain(_run(context=ctx)))
    meta = lambda: asyncio.run(get_meta(ctx.workspace, ctx.chat_id))
    titled = lambda out: [e for e in out if isinstance(e, dict) and e.get("action") == "title"]

    assert titled(run("hi")) == [] and seen == []
    assert (meta()["title"], meta()["titleSource"]) == ("hi", "first")
    out = run("Plan a trip to Riyadh next week")
    assert seen == ["hi\n\nPlan a trip to Riyadh next week"]
    assert titled(out) == [{"type": "ui", "action": "title", "chat_id": ctx.chat_id, "title": "Riyadh trip plan"}]
    assert (meta()["title"], meta()["titleSource"]) == ("Riyadh trip plan", "auto")
    run("and book the hotel too")
    assert len(seen) == 1

    ctx.chat_id = "renamed-meanwhile"

    async def renamed(provider, said, **kw):
        now = await get_meta(ctx.workspace, ctx.chat_id)
        await put_meta(ctx.workspace, ctx.chat_id, {**now, "title": "Mine", "titleSource": "user"})
        return "Riyadh trip plan"
    monkeypatch.setattr(main, "_chat_title", renamed)
    assert titled(run("Plan a trip to Riyadh next week")) == [] and meta()["title"] == "Mine"

    ctx.chat_id = "older"
    asyncio.run(put_meta(ctx.workspace, "older", {"id": "older", "createdAt": "2026-01-01T00:00:00+00:00",
                                                  "title": "the first line"}))
    seen.clear()
    monkeypatch.setattr(main, "_chat_title", named)
    run("Plan a trip to Riyadh next week")
    assert seen == [] and meta()["title"] == "the first line" and "titleSource" not in meta()


def test_a_new_chats_first_line_is_cut_at_a_word_until_it_is_named(agent_env):
    """Until the run names it, a new chat is called by its first line, cut at a word with "…", never mid-word."""
    from cycls._agent.state import get_meta, touch_meta
    ws, ctx = agent_env
    said = "Please prepare a detailed quarterly report on the specialty coffee market in Riyadh with all the numbers"
    asyncio.run(touch_meta(ctx.workspace, "fresh", said))
    meta = asyncio.run(get_meta(ctx.workspace, "fresh"))
    assert meta["titleSource"] == "first" and meta["title"].endswith("…") and len(meta["title"]) <= 81
    assert said.startswith(meta["title"][:-1]) and said[len(meta["title"]) - 1] == " "


def test_a_chats_title_is_the_first_line_the_model_writes_without_quotes_or_a_full_stop():
    """The title call goes to the agent's own model with its settings, and keeps what it wrote first, bare."""
    class Model:
        async def stream(self, **kw):
            self.kw = kw
            yield "x"
            yield Turn(content=[{"type": "thinking", "thinking": "..."},
                                {"type": "text", "text": '"خطة رحلة إلى الرياض."\nIt names the trip.'}], stop_reason="end_turn")
    model = Model()
    assert asyncio.run(_named(model, "أبي أخطط رحلة للرياض", max_tokens=100, thinking="adaptive")) == "خطة رحلة إلى الرياض"
    assert model.kw["tools"] == [] and model.kw["thinking"] == "adaptive" and "أبي أخطط رحلة للرياض" in str(model.kw["messages"])

    class Down:
        async def stream(self, **kw):
            raise RuntimeError("503")
            yield
    assert asyncio.run(_named(Down(), "plan a trip please")) == ""


# ---------------------------------------------------------------------------
# Auto-retry tests
# ---------------------------------------------------------------------------

def test_is_retryable_detects_status_codes():
    """Status code-based detection should work."""
    e429 = MagicMock()
    e429.status_code = 429
    assert _is_retryable(e429)

    e529 = MagicMock()
    e529.status_code = 529
    assert _is_retryable(e529)

    e500 = MagicMock()   # model-server capacity failures (CUDA OOM) are plain 500s
    e500.status_code = 500
    assert _is_retryable(e500)

    e400 = MagicMock()
    e400.status_code = 400
    e400.__str__ = lambda self: "invalid request"
    assert not _is_retryable(e400)


def test_is_retryable_detects_string_fallback():
    """String-based fallback should still work."""
    assert _is_retryable(Exception("overloaded"))
    assert _is_retryable(Exception("rate limit exceeded"))
    assert not _is_retryable(Exception("invalid api key"))


def test_auto_retry_on_overloaded(agent_env):
    """Transient API errors should be retried, not shown as errors."""
    ws, ctx = agent_env

    call_count = 0
    final = _make_response([_text_block("Done")])

    def stream_side_effect(**kw):
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            raise Exception("overloaded")
        return FakeStream(final)

    mock_client = MagicMock()
    mock_client.messages.stream = stream_side_effect

    with _mock_anthropic(mock_client), \
         patch("asyncio.sleep", new_callable=lambda: AsyncMock(return_value=None)):
        items = asyncio.run(_drain(_run(context=ctx)))

    # No error callouts — retries handled it
    callouts = [i for i in items if isinstance(i, dict) and i.get("type") == "callout"]
    assert not callouts
    assert call_count == 3
    # The attempts are one line in plain words: they share a step id.
    notices = [i for i in items if isinstance(i, dict) and i.get("type") == "step" and "busy" in i.get("step", "")]
    assert [re.sub(r"in [\d.]+s", "in Xs", n["step"]) for n in notices] == [
        f"The service is busy, retrying in Xs... (attempt {n}/{MAX_RETRIES})" for n in (1, 2)]
    assert notices[0]["id"] == notices[1]["id"] and notices[0]["id"].startswith("retry-")


def test_a_dropped_connection_is_told_apart_from_a_refusal():
    class APIConnectionError(Exception): pass
    class RemoteProtocolError(Exception): pass
    class ReadTimeout(Exception): pass
    try:
        try:
            raise RemoteProtocolError("peer closed connection without sending complete message body")
        except RemoteProtocolError as inner:
            raise APIConnectionError("Connection error.") from inner
    except APIConnectionError as e:
        wrapped = e
    assert _dropped(wrapped)
    assert _dropped(Exception("Decode transfer failed for request rank=0 ... KVTransferError timed out after 300.0s"))
    assert _dropped(ReadTimeout())
    assert not _dropped(Exception("invalid api key"))
    assert not _dropped(Exception("Error code: 400 - Could not decode image"))


class _Flaky:
    """A provider whose stream goes as `plan` says, call after call: (events to yield, error to raise or None)."""
    def __init__(self, plan):
        self.plan, self.calls = list(plan), 0

    async def stream(self, **kw):
        evs, err = self.plan[min(self.calls, len(self.plan) - 1)]
        self.calls += 1
        for ev in evs:
            yield ev
        if err:
            raise err


def _through_retry(provider):
    async def go():
        return [ev async for ev in _stream_with_retry(provider)]
    with patch("asyncio.sleep", new_callable=lambda: AsyncMock(return_value=None)):
        return asyncio.run(go())


def test_a_connection_dropped_before_the_answer_is_tried_again():
    """Production super's "Connection error." turns: nothing had reached the person, so it tries again."""
    class APIConnectionError(Exception): pass
    done = Turn(content=[{"type": "text", "text": "hi"}], stop_reason="end_turn")
    p = _Flaky([([], APIConnectionError("Connection error.")), (["hi", done], None)])
    out = _through_retry(p)
    assert p.calls == 2 and out[-1] is done and "hi" in out
    assert any(isinstance(e, dict) and re.fullmatch(rf"The service is busy, retrying in [\d.]+s\.\.\. \(attempt 1/{MAX_DROPPED}\)", e.get("step", ""))
               for e in out)


def test_a_connection_dropped_mid_answer_is_not_tried_again():
    """Text had reached the person: another attempt would show it twice, so the turn fails as before."""
    class APIConnectionError(Exception): pass
    p = _Flaky([(["Hel"], APIConnectionError("Connection error.")), (["Hello"], None)])
    with pytest.raises(APIConnectionError):
        _through_retry(p)
    assert p.calls == 1


def test_an_attempt_that_hung_before_dropping_is_not_tried_again():
    """SGLang's decode hand-off gives up after 300 s: a person who waited that long is not made to wait again."""
    class APIConnectionError(Exception): pass
    p = _Flaky([([], APIConnectionError("Connection error.")), (["hi"], None)])
    with patch("cycls._agent.harness.main.DROPPED_WITHIN", -1), pytest.raises(APIConnectionError):
        _through_retry(p)
    assert p.calls == 1


def test_a_connection_that_keeps_dropping_gives_up_after_max_dropped():
    class APIConnectionError(Exception): pass
    p = _Flaky([([], APIConnectionError("Connection error."))])
    with pytest.raises(APIConnectionError):
        _through_retry(p)
    assert p.calls == MAX_DROPPED + 1


def test_auto_retry_exhausted_shows_error(agent_env):
    """After MAX_RETRIES, the error should surface to the user."""
    ws, ctx = agent_env

    mock_client = MagicMock()
    mock_client.messages.stream = MagicMock(side_effect=Exception("overloaded"))

    with _mock_anthropic(mock_client), \
         patch("asyncio.sleep", new_callable=lambda: AsyncMock(return_value=None)):
        with pytest.raises(Exception, match="overloaded"):
            asyncio.run(_drain(_run(context=ctx)))


# ---------------------------------------------------------------------------
# AGENT.md + skills injection tests
# ---------------------------------------------------------------------------

def _capture_stream(final):
    """(captured_kwargs, stream_fn) — captures what the loop sends the API."""
    captured = {}
    def stream(**kw):
        captured.update(kw)
        return FakeStream(final)
    return captured, stream


def _system_text(captured):
    system = captured["system"]
    return system[0]["text"] if isinstance(system, list) else system


def test_agent_md_injected_into_system(agent_env):
    ws, ctx = agent_env
    (Path(ws) / "AGENT.md").write_text("Answer in pirate speak.")
    captured, stream = _capture_stream(_make_response([_text_block()]))
    mock_client = MagicMock()
    mock_client.messages.stream = stream

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))

    assert "<workspace_instructions>" in _system_text(captured)
    assert "Answer in pirate speak." in _system_text(captured)


def test_base_false_sends_the_agents_prompt_alone(agent_env):
    from cycls._agent.harness.prompts import DEFAULT_SYSTEM
    ws, ctx = agent_env
    captured, stream = _capture_stream(_make_response([_text_block()]))
    mock_client = MagicMock()
    mock_client.messages.stream = stream

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx, system="Only mine.", base=False)))

    assert "Only mine." in _system_text(captured)
    assert DEFAULT_SYSTEM[:40] not in _system_text(captured)


def test_agent_md_lowercase_fallback(agent_env):
    """Users write agent.md as often as AGENT.md — the loader tolerates it
    (prod filesystems are case-sensitive)."""
    ws, ctx = agent_env
    (Path(ws) / "agent.md").write_text("Answer in haiku.")
    captured, stream = _capture_stream(_make_response([_text_block()]))
    mock_client = MagicMock()
    mock_client.messages.stream = stream

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))

    assert "Answer in haiku." in _system_text(captured)


def test_agent_md_absent_or_disabled_leaves_system_clean(agent_env):
    ws, ctx = agent_env
    captured, stream = _capture_stream(_make_response([_text_block()]))
    mock_client = MagicMock()
    mock_client.messages.stream = stream

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))
    assert "<workspace_instructions>" not in _system_text(captured)

    # File present but instructions=None → still clean
    (Path(ws) / "AGENT.md").write_text("Ignored.")
    ctx2 = _make_context(ws)
    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx2, instructions=None)))
    assert "<workspace_instructions>" not in _system_text(captured)


def test_agent_md_binary_ignored_loop_completes(agent_env):
    ws, ctx = agent_env
    (Path(ws) / "AGENT.md").write_bytes(b"\x00\x01binary")
    captured, stream = _capture_stream(_make_response([_text_block("Done")]))
    mock_client = MagicMock()
    mock_client.messages.stream = stream

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))
    assert "<workspace_instructions>" not in _system_text(captured)


def test_user_skill_adds_catalog_and_tool(agent_env):
    ws, ctx = agent_env
    skills.store(ws, "haiku", {"SKILL.md": b"---\nname: haiku\ndescription: Writes haikus.\n---\n5-7-5 always."})
    captured, stream = _capture_stream(_make_response([_text_block()]))
    mock_client = MagicMock()
    mock_client.messages.stream = stream

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))

    assert "- haiku: Writes haikus." in _system_text(captured)
    assert any(t.get("name") == "skill" for t in captured["tools"])


def test_no_skills_no_catalog_but_the_tool_that_makes_one(agent_env):
    ws, ctx = agent_env
    captured, stream = _capture_stream(_make_response([_text_block()]))
    mock_client = MagicMock()
    mock_client.messages.stream = stream

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))
    assert "<skills>" not in _system_text(captured)
    assert any(t.get("name") == "skill" for t in captured["tools"])

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=_make_context(ws), skills=None)))
    assert not any(t.get("name") == "skill" for t in (captured.get("tools") or []))


def test_skill_tool_call_returns_body_in_history(agent_env):
    ws, ctx = agent_env
    skills.store(ws, "haiku", {"SKILL.md": b"---\nname: haiku\ndescription: Writes haikus.\n---\n5-7-5 always."})

    round1 = _make_response([_tool_use_block("s1", name="skill", inp={"name": "haiku"})],
                            stop_reason="tool_use")
    final = _make_response([_text_block("A haiku")])
    responses = iter([round1, final])
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))

    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx)))

    history = _read_history(ctx)
    results = [b for m in history for b in (m.get("content") or [])
               if isinstance(b, dict) and b.get("tool_use_id") == "s1"]
    assert len(results) == 1
    assert "5-7-5 always." in results[0]["content"]
    assert "files in /skills/haiku/" in results[0]["content"]




def test_web_search_yields_sources_and_stores_json(agent_env):
    """The two-channel return: the client gets a `sources` event mid-stream and
    the model's tool_result is the JSON those same rows came from — so the
    refetch projection can rebuild identical citations."""
    import json as _json
    ws, ctx = agent_env

    rows = [{"title": "Non-oil GDP up", "url": "https://reuters.com/a", "snippet": "Expanded 4.9%"}]
    round1 = _make_response(
        [_tool_use_block("s1", name="web_search", inp={"query": "saudi gdp"})],
        stop_reason="tool_use")
    final = _make_response([_text_block("It grew 4.9%.")])
    responses = iter([round1, final])

    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))

    search = AsyncMock(return_value={
        "_model": _json.dumps({"query": "saudi gdp", "results": rows}),
        "_ui": {"type": "sources", "sources": rows},
    })
    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_web_search", new=search):
        items = asyncio.run(_drain(_run(context=ctx, allowed_tools=["WebSearch"])))

    assert {"type": "sources", "sources": rows, "id": "s1"} in items   # the id threads them onto the search's own step

    history = _read_history(ctx)
    batch = next(m for m in history if m["role"] == "user" and isinstance(m["content"], list))
    result = next(b for b in batch["content"] if b.get("type") == "tool_result")
    assert _json.loads(result["content"])["results"] == rows
    assert batch["ui"] == [{"type": "sources", "id": "s1", "sources": rows}]   # kept, so any tool's come back


def test_two_channel_tool_without_ui_still_answers_the_model(agent_env):
    """`_ui` is optional — a tool may use the envelope purely to keep its
    model-facing payload separate, and the loop must not emit a bare event."""
    ws, ctx = agent_env

    round1 = _make_response(
        [_tool_use_block("s1", name="web_search", inp={"query": "q"})], stop_reason="tool_use")
    final = _make_response([_text_block("ok")])
    responses = iter([round1, final])

    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))

    with _mock_anthropic(mock_client), \
         patch("cycls._agent.tools._exec_web_search",
               new=AsyncMock(return_value={"_model": "plain result"})):
        items = asyncio.run(_drain(_run(context=ctx, allowed_tools=["WebSearch"])))

    assert not any(isinstance(i, dict) and i.get("type") == "sources" for i in items)
    history = _read_history(ctx)
    result = next(b for m in history if m["role"] == "user" and isinstance(m["content"], list)
                  for b in m["content"] if b.get("type") == "tool_result")
    assert result["content"] == "plain result"


# ---------------------------------------------------------------------------
# Terminal tools — `ask` hands control to the user
# ---------------------------------------------------------------------------

def _capturing_client(responses):
    """A mock client that records every request it is asked to stream."""
    calls, it = [], iter(responses)
    client = MagicMock()

    def stream(**kw):
        calls.append(kw)
        return FakeStream(next(it))

    client.messages.stream = stream
    return client, calls


def test_ask_ends_the_turn(agent_env):
    """`ask` is terminal: once the card is with the user the loop stops instead
    of letting the model keep working against a question it hasn't heard back
    on. The second response is queued and should never be requested."""
    ws, ctx = agent_env
    asked = _make_response(
        [_tool_use_block("t1", name="ask", inp={"questions": [{"question": "Which format?"}]})],
        stop_reason="tool_use")
    never = _make_response([_text_block("should not be reached")])
    client, calls = _capturing_client([asked, never])

    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Ask"])))

    assert len(calls) == 1, "the loop asked the model for another turn after ask"
    # Recorded and checkpointed before the break, so the transcript still pairs.
    history = _read_history(ctx)
    assert [m["role"] for m in history] == ["user", "assistant", "user"]
    use_ids, result_ids = _history_tool_ids(history)
    assert use_ids == result_ids == ["t1"]


def test_suggest_ends_the_turn(agent_env):
    """`suggest` is terminal too: it's documented as the turn's last action, and
    a model asked for "one more response" after the ack can restart the whole
    task — a Kimi run re-wrote and re-opened the same article twice. Once the
    chip is with the user the loop stops; the never-response stays unrequested."""
    ws, ctx = agent_env
    suggested = _make_response(
        [_text_block("Done — here is the article."),
         _tool_use_block("t1", name="suggest", inp={"text": "Turn this into a document"})],
        stop_reason="tool_use")
    never = _make_response([_text_block("should not be reached")])
    client, calls = _capturing_client([suggested, never])

    with _mock_anthropic(client):
        events = asyncio.run(_drain(_run(context=ctx, allowed_tools=["Suggest"])))

    assert len(calls) == 1, "the loop asked the model for another turn after suggest"
    chips = [e for e in events if isinstance(e, dict) and e.get("action") == "suggest"]
    assert [c["text"] for c in chips] == ["Turn this into a document"]
    history = _read_history(ctx)
    assert [m["role"] for m in history] == ["user", "assistant", "user"]   # paired and checkpointed


def test_ask_that_errors_does_not_end_the_turn(agent_env):
    """Terminal means "the human has it", not "the tool ran". A malformed ask
    never reached the user, so the model gets another turn to fix it."""
    ws, ctx = agent_env
    bad = _make_response(
        [_tool_use_block("t1", name="ask", inp={"questions": []})], stop_reason="tool_use")
    final = _make_response([_text_block("Fixed")])
    client, calls = _capturing_client([bad, final])

    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Ask"])))

    assert len(calls) == 2


def test_second_ask_in_one_batch_is_refused_by_the_loop(agent_env):
    """Two cards in one turn would leave the user answering only the second, so
    the loop runs the first and hands the model an error for the rest."""
    ws, ctx = agent_env
    both = _make_response([
        _tool_use_block("t1", name="ask", inp={"questions": [{"question": "A?"}]}),
        _tool_use_block("t2", name="ask", inp={"questions": [{"question": "B?"}]}),
    ], stop_reason="tool_use")
    client, calls = _capturing_client([both, _make_response([_text_block("x")])])

    with _mock_anthropic(client):
        events = asyncio.run(_drain(_run(context=ctx, allowed_tools=["Ask"])))

    assert len(calls) == 1                      # the first ask is still terminal
    cards = [e for e in events if isinstance(e, dict) and e.get("action") == "ask"]
    assert len(cards) == 1 and cards[0]["questions"][0]["question"] == "A?"
    history = _read_history(ctx)
    results = [b for m in history if m["role"] == "user" and isinstance(m["content"], list)
               for b in m["content"] if b.get("type") == "tool_result"]
    assert len(results) == 2                    # both tool_use blocks stay paired
    assert results[1]["content"].startswith("Error")


def test_mcp_tools_reach_the_model_and_dispatch(agent_env):
    """Client-side MCP: the discovered schema is in the request's tools and a
    call to it runs through the handler path — on whatever provider, with
    nothing handed to the Anthropic connector."""
    from cycls._agent import mcp as m
    ws, ctx = agent_env
    m._discovered.clear()
    tool = types.SimpleNamespace(name="orders", description="d", input_schema={"type": "object"})
    call = _make_response([_tool_use_block("t1", name="salla_orders", inp={"since": "2026-08"})],
                          stop_reason="tool_use")
    client, calls = _capturing_client([call, _make_response([_text_block("done")])])

    with _mock_anthropic(client), \
         patch.object(m, "_list", AsyncMock(return_value=[tool])), \
         patch.object(m, "_call", AsyncMock(return_value="3 orders")):
        asyncio.run(_drain(_run(context=ctx, mcp_servers=[m.MCP("https://x/mcp").name("salla")])))

    assert "salla_orders" in [t["name"] for t in calls[0]["tools"]]
    assert "mcp_servers" not in calls[0].get("extra_body", {})
    result = next(b for msg in _read_history(ctx) if msg["role"] == "user" and isinstance(msg["content"], list)
                  for b in msg["content"] if b.get("type") == "tool_result")
    assert result["content"] == "3 orders"


def test_mcp_servers_are_asked_at_once_and_keep_their_order(agent_env):
    """Discovery runs for every server together — one after another, each handshake added up before the
    first model call. Here each server waits for the other to have started, which one after another could
    never do; a server that fails is still said, and the tools still come in the servers' order."""
    from cycls._agent import mcp as m
    ws, ctx = agent_env
    m._discovered.clear()
    started = {"a": asyncio.Event(), "b": asyncio.Event()}

    async def listing(url, headers):
        if "down" in url:
            raise ConnectionError("unreachable")
        me, other = ("a", "b") if "a.example" in url else ("b", "a")
        started[me].set()
        await asyncio.wait_for(started[other].wait(), 2)
        return [types.SimpleNamespace(name=f"t{me}", description="d", input_schema={"type": "object"})]

    client, calls = _capturing_client([_make_response([_text_block("done")])])
    servers = [m.MCP("https://a.example/mcp").name("a"), m.MCP("https://down.example/mcp").name("down"),
               m.MCP("https://b.example/mcp").name("b")]
    with _mock_anthropic(client), patch.object(m, "_list", listing):
        items = asyncio.run(_drain(_run(context=ctx, mcp_servers=servers)))
    names = [t["name"] for t in calls[0]["tools"]]
    assert "a_ta" in names and "b_tb" in names and names.index("a_ta") < names.index("b_tb")
    warned = [str(i) for i in items if isinstance(i, dict) and "Couldn't reach" in str(i)]
    assert len(warned) == 1 and "down" in warned[0]


def test_connector_calls_are_attributable_in_the_log(agent_env):
    """A call through a connector logs which grant it acted with, its scope, and
    the tool_use id that joins the line to the transcript."""
    from cycls._agent import mcp as m, connectors as c, credentials
    ws, ctx = agent_env
    m._discovered.clear()
    google = c.OAuth2("google", authorize="a", token="t", client_id="i", secret="s")
    tool = types.SimpleNamespace(name="search_files", description="d", input_schema={"type": "object"})
    call = _make_response([_tool_use_block("t1", name="drive_search_files", inp={"q": "x"})], stop_reason="tool_use")
    client, _ = _capturing_client([call, _make_response([_text_block("ok")])])
    lines = []
    with _mock_anthropic(client), patch.object(m, "_list", AsyncMock(return_value=[tool])), \
         patch.object(m, "_call", AsyncMock(return_value="found")), patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}), \
         patch("cycls._agent.harness.main.log", lambda level, **f: lines.append((level, f))):
        asyncio.run(credentials.put(ctx.workspace, "google", {"access_token": "tok", "refresh_token": "r", "expires_at": 9e12}))
        asyncio.run(_drain(_run(context=ctx, mcp_servers=[m.MCP("https://d/mcp").name("drive").connector(google)])))
    f = next(f for level, f in lines if level == "tool_call")
    assert (f["tool_use_id"], f["connector"], f["credential_scope"]) == ("t1", "google", "user")


def test_unconnected_connector_yields_the_card_and_stops_the_model(agent_env):
    """No grant → the loop forwards the connect event to the client and the
    model reads an ack telling it to end the turn, in the transcript."""
    from cycls._agent import mcp as m, connectors as c
    ws, ctx = agent_env
    m._discovered.clear()
    google = c.OAuth2("google", authorize="a", token="t", client_id="i", secret="s")
    tool = types.SimpleNamespace(name="search_files", description="d", input_schema={"type": "object"})
    call = _make_response([_tool_use_block("t1", name="drive_search_files", inp={"q": "x"})], stop_reason="tool_use")
    client, calls = _capturing_client([call, _make_response([_text_block("ok")])])

    with _mock_anthropic(client), patch.object(m, "_list", AsyncMock(return_value=[tool])), \
         patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        events = asyncio.run(_drain(_run(context=ctx, mcp_servers=[m.MCP("https://d/mcp").name("drive").connector(google)])))

    cards = [e for e in events if isinstance(e, dict) and e.get("action") == "connect"]
    assert cards == [{"type": "ui", "action": "connect", "connector": "google", "connectors": ["google"], "id": "t1"}]   # a card names the call it holds
    result = next(b for msg in _read_history(ctx) if msg["role"] == "user" and isinstance(msg["content"], list)
                  for b in msg["content"] if b.get("type") == "tool_result")
    assert "not connected" in result["content"] and "end your turn" in result["content"]


def _drive(name="search_files", description="search the user's files"):
    return types.SimpleNamespace(name=name, description=description, input_schema={"type": "object"})


def _google():
    from cycls._agent import connectors as c
    return c.OAuth2("google", title="Google Drive", description="Files and folders",
                    authorize="a", token="t", client_id="i", secret="s")


def _grant(ctx):
    from cycls._agent import credentials
    asyncio.run(credentials.put(ctx.workspace, "google", {"access_token": "tok", "refresh_token": "r", "expires_at": 9e12}))


def test_one_not_connected_is_seen_and_find_tools_offers_its_card(agent_env):
    """A REST connector gives the model nothing until it is connected: it is named in the system prompt instead, and
    `find_tools` asked for what it does answers with the card, the ones that fit, and the turn ends there."""
    from cycls._agent import connectors as c
    ws, ctx = agent_env
    outlook = c.OAuth2("outlook", authorize="a", token="t", client_id="i", secret="s", title="Outlook",
                       description="Read and send your email", api="https://graph.microsoft.com/v1.0")
    find = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "read my email"})], stop_reason="tool_use")
    client, calls = _capturing_client([find, _make_response([_text_block("ok")])])
    with _mock_anthropic(client), patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        events = asyncio.run(_drain(_run(context=ctx, api_connectors=[outlook])))
    system = calls[0]["system"][-1]["text"] if isinstance(calls[0]["system"], list) else calls[0]["system"]
    assert "find_tools" in [t["name"] for t in calls[0]["tools"]] and "outlook (Outlook)" in system
    assert [e.get("connectors") for e in events if isinstance(e, dict) and e.get("action") == "connect"] == [["outlook"]]
    assert len(calls) == 1   # the card ends the turn: the person connects, or carries on without


def test_one_connected_is_named_and_find_tools_points_at_its_tool(agent_env):
    """A connected REST connector's one tool is there from the start: the prompt names it as connected, and
    `find_tools` asked for what it does points at it, rather than saying nothing is left to load."""
    from cycls._agent import connectors as c, credentials
    ws, ctx = agent_env
    outlook = c.OAuth2("outlook", authorize="a", token="t", client_id="i", secret="s", title="Outlook",
                       description="Read and send your email", api="https://graph.microsoft.com/v1.0")
    slack = c.OAuth2("slack", authorize="a", token="t", client_id="i", secret="s", title="Slack",
                     description="Messages in your channels", api="https://slack.com/api")
    find = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "send an email"})], stop_reason="tool_use")
    client, calls = _capturing_client([find, _make_response([_text_block("ok")])])
    with _mock_anthropic(client), patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        asyncio.run(credentials.put(ctx.workspace, "outlook", {"access_token": "tok", "refresh_token": "r", "expires_at": 9e12}))
        asyncio.run(_drain(_run(context=ctx, api_connectors=[outlook, slack])))
    system = calls[0]["system"][-1]["text"] if isinstance(calls[0]["system"], list) else calls[0]["system"]
    assert "Connected, their tools already here: outlook (Outlook)" in system and "slack (Slack)" in system
    result = next(b for msg in _read_history(ctx) if msg["role"] == "user" and isinstance(msg["content"], list)
                  for b in msg["content"] if b.get("type") == "tool_result")
    assert result["content"].startswith("Already connected: outlook (outlook_request)")


def test_connector_schemas_are_absent_until_find_tools_matches(agent_env):
    """Decision 22: the turn opens with `find_tools` and a one-line index, not forty schemas.
    The model asks for what it needs and only then do the schemas enter the request."""
    from cycls._agent import mcp as m
    ws, ctx = agent_env
    m._discovered.clear()
    google = _google()
    find = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "search my files"})], stop_reason="tool_use")
    client, calls = _capturing_client([find, _make_response([_text_block("ok")])])

    with _mock_anthropic(client), patch.object(m, "_list", AsyncMock(return_value=[_drive()])), \
         patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        _grant(ctx)
        asyncio.run(_drain(_run(context=ctx, mcp_servers=[m.MCP("https://d/mcp").name("drive").connector(google)])))

    first = [t["name"] for t in calls[0]["tools"]]
    assert "drive_search_files" not in first and "find_tools" in first
    assert "Google Drive" in calls[0]["system"][-1]["text"] if isinstance(calls[0]["system"], list) else True
    assert "drive_search_files" in [t["name"] for t in calls[1]["tools"]]


def test_an_at_mention_loads_a_connector_without_a_find_tools_call(agent_env):
    """The person already chose, so the round-trip is waste: the tools are in the first request."""
    from cycls._agent import mcp as m
    ws, ctx = agent_env
    m._discovered.clear()
    google = _google()
    client, calls = _capturing_client([_make_response([_text_block("ok")])])

    with _mock_anthropic(client), patch.object(m, "_list", AsyncMock(return_value=[_drive()])), \
         patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        _grant(ctx)
        asyncio.run(_drain(_run(context=ctx, mentions=["google"],
                                mcp_servers=[m.MCP("https://d/mcp").name("drive").connector(google)])))

    names = [t["name"] for t in calls[0]["tools"]]
    assert "drive_search_files" in names and "find_tools" not in names


def test_discovery_sticks_for_the_rest_of_the_chat(agent_env):
    """The cache breakpoint sits on the last tool, so a connector is paid for once per chat.
    A transcript that already called its tools rebuilds the discovered set with no stored state."""
    from cycls._agent import mcp as m
    ws, ctx = agent_env
    m._discovered.clear()
    google = _google()
    server = m.MCP("https://d/mcp").name("drive").connector(google)
    looked_up = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "search my files"})], stop_reason="tool_use")
    first, _ = _capturing_client([looked_up, _make_response([_text_block("ok")])])
    second, later = _capturing_client([_make_response([_text_block("ok")])])

    with patch.object(m, "_list", AsyncMock(return_value=[_drive()])), \
         patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        _grant(ctx)
        with _mock_anthropic(first):
            asyncio.run(_drain(_run(context=ctx, mcp_servers=[server])))
        _providers._clients.clear()
        with _mock_anthropic(second):
            asyncio.run(_drain(_run(context=ctx, mcp_servers=[server])))

    names = [t["name"] for t in later[0]["tools"]]
    assert "drive_search_files" in names and "find_tools" not in names


def test_builtins_are_never_behind_discovery(agent_env):
    """`bash` and friends are used constantly — putting them behind a lookup would cost a
    round-trip on every turn for nothing."""
    from cycls._agent import mcp as m
    ws, ctx = agent_env
    m._discovered.clear()
    google = _google()
    client, calls = _capturing_client([_make_response([_text_block("ok")])])

    with _mock_anthropic(client), patch.object(m, "_list", AsyncMock(return_value=[_drive()])), \
         patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        _grant(ctx)
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Bash"],
                                mcp_servers=[m.MCP("https://d/mcp").name("drive").connector(google)])))

    assert "bash" in [t["name"] for t in calls[0]["tools"]]


def test_a_run_reads_tool_settings_without_the_secret_key(agent_env, monkeypatch):
    """A deployment that lost CYCLS_SECRET_KEY failed every message of anyone holding an encrypted
    *Always allow*. The settings are plain now: the old row is never read, and a saved `never` still holds."""
    from cycls._agent import credentials, state
    ws, ctx = agent_env
    with patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        asyncio.run(credentials.put(ctx.workspace, "_permissions/_builtin", {"tools": {"bash": "allow"}}))
    monkeypatch.delenv("CYCLS_SECRET_KEY", raising=False)
    asyncio.run(state.settings_db(ctx.workspace).put("tools", {"bash": "never"}))
    client, calls = _capturing_client([_make_response([_text_block("ok")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Bash", "Editor"])))
    names = [t["name"] for t in calls[0]["tools"]]
    assert "bash" not in names and "edit" in names


def test_find_tools_matches_on_what_the_tools_do(agent_env):
    """The index carries a connector's name and blurb; matching also reads the tool
    descriptions behind it, so "spreadsheet" finds Drive without naming it."""
    from cycls._agent import connectors as c
    catalog = {"google": ("Google Drive", "Files and folders", ["drive_search_files search spreadsheets and docs"]),
               "salla": ("Salla", "Your store", ["salla_orders_list list the store's orders"])}
    assert c.matches("find a spreadsheet", catalog) == ["google"]
    assert c.matches("how many orders today", catalog) == ["salla"]
    assert c.matches("salla", catalog)[0] == "salla"
    assert c.matches("nothing relevant here", catalog) == []
    assert c.matches("list the orders and files in salla", catalog) == ["salla"]   # one named comes alone


_TENDERS = {"tenders": ("Saudi government tenders on Etimad",
                        [{"name": "tender_search", "description": "Search open government tenders",
                          "input_schema": {"type": "object"}}])}


def _all_system(call):
    s = call["system"]
    return " ".join(b["text"] for b in s) if isinstance(s, list) else s


def test_the_agent_s_deferred_tools_wait_for_find_tools(agent_env):
    """`LLM.defer`: the agent's own tools take the connectors' road — one index line, no schema,
    until `find_tools` asks for them; then they are in the request and their handler answers."""
    ws, ctx = agent_env
    find = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "tenders"})], stop_reason="tool_use")
    call = _make_response([_tool_use_block("t2", name="tender_search", inp={"q": "roads"})], stop_reason="tool_use")
    client, calls = _capturing_client([find, call, _make_response([_text_block("ok")])])
    search = AsyncMock(return_value="3 tenders")

    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, deferred_tools=_TENDERS, handlers={"tender_search": search})))

    first = [t["name"] for t in calls[0]["tools"]]
    assert "tender_search" not in first and "find_tools" in first
    assert "- tenders: Saudi government tenders on Etimad (1 tools)" in _all_system(calls[0])
    assert "tender_search" in [t["name"] for t in calls[1]["tools"]]
    search.assert_awaited_once()


def test_a_deferred_tool_called_before_it_loads_loads_and_runs(agent_env):
    """A skill can name the tool, so the model may call it straight away: it loads and runs, as a connector's does."""
    ws, ctx = agent_env
    call = _make_response([_tool_use_block("t1", name="tender_search", inp={"q": "roads"})], stop_reason="tool_use")
    client, calls = _capturing_client([call, _make_response([_text_block("ok")])])
    search = AsyncMock(return_value="3 tenders")

    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, deferred_tools=_TENDERS, handlers={"tender_search": search})))

    search.assert_awaited_once()
    assert "tender_search" in [t["name"] for t in calls[1]["tools"]]


def test_a_connector_lookup_leaves_the_agent_s_deferred_tools_alone(agent_env):
    """`tender_search` says "search" too: a group is found by its name and `about`, so looking for
    Drive's files never loads it along."""
    from cycls._agent import mcp as m
    ws, ctx = agent_env
    m._discovered.clear()
    find = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "search my files"})], stop_reason="tool_use")
    client, calls = _capturing_client([find, _make_response([_text_block("ok")])])

    with _mock_anthropic(client), patch.object(m, "_list", AsyncMock(return_value=[_drive()])), \
         patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        _grant(ctx)
        asyncio.run(_drain(_run(context=ctx, deferred_tools=_TENDERS, handlers={},
                                mcp_servers=[m.MCP("https://d/mcp").name("drive").connector(_google())])))

    names = [t["name"] for t in calls[1]["tools"]]
    assert "drive_search_files" in names and "tender_search" not in names


def test_deferred_tools_stay_loaded_for_the_rest_of_the_chat(agent_env):
    """Read back from the transcript, like a connector: the next turn opens with them, and nothing left to find."""
    ws, ctx = agent_env
    find = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "tenders"})], stop_reason="tool_use")
    first, _ = _capturing_client([find, _make_response([_text_block("ok")])])
    second, later = _capturing_client([_make_response([_text_block("ok")])])

    with _mock_anthropic(first):
        asyncio.run(_drain(_run(context=ctx, deferred_tools=_TENDERS, handlers={})))
    _providers._clients.clear()
    with _mock_anthropic(second):
        asyncio.run(_drain(_run(context=ctx, deferred_tools=_TENDERS, handlers={})))

    names = [t["name"] for t in later[0]["tools"]]
    assert "tender_search" in names and "find_tools" not in names
    assert "- tenders:" not in _all_system(later[0])


def test_tool_guidance_rides_with_the_enabled_tool(agent_env):
    """Opting into the tool is the only switch — no operator has to remember
    matching prompt copy, and a tool that isn't enabled contributes nothing."""
    ws, ctx = agent_env

    client, calls = _capturing_client([_make_response([_text_block("hi")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Ask"])))
    assert "## Asking the user" in calls[0]["system"][0]["text"]

    ctx2 = _make_context(ws)
    ctx2.chat_id = "other-chat"
    # The harness caches one SDK client per vendor; the second run needs its own
    # or it reuses the first mock, whose responses are spent.
    _providers._clients.clear()
    client, calls = _capturing_client([_make_response([_text_block("hi")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx2, allowed_tools=["Bash"])))
    assert "## Asking the user" not in calls[0]["system"][0]["text"]


def test_a_connector_result_reaches_the_model_but_never_the_chat(agent_env):
    """A custom `.on()` result streams to the chat (it may be a table); a connector's result is data for the model only."""
    ws, ctx = agent_env
    server = types.SimpleNamespace(_server_side=False, _connector=None, _guidance=None, label="x",
                             discover=AsyncMock(return_value=([{"type": "custom", "name": "x_t", "description": "", "input_schema": {"type": "object"}}],
                                                              {"x_t": AsyncMock(return_value="RAW CONNECTOR RESULT")}, {"x_t": "x · t"})))
    round1 = _make_response([_tool_use_block("t1", name="x_t", inp={}), _tool_use_block("t2", name="custom", inp={})], stop_reason="tool_use")
    final = _make_response([_text_block("done")])
    responses = iter([round1, final])
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))
    with _mock_anthropic(mock_client):
        events = asyncio.run(_drain(_run(context=ctx, mcp_servers=[server], handlers={"custom": AsyncMock(return_value="CUSTOM RESULT")})))
    texts = [e.get("text", "") if isinstance(e, dict) else str(e) for e in events]
    assert not any("RAW CONNECTOR RESULT" in t for t in texts)
    assert any("CUSTOM RESULT" in t for t in texts)
    assert {"type": "step", "id": "t1", "ok": True, "result": "RAW CONNECTOR RESULT"} in events   # the step's Response, not a bubble
    history = _read_history(ctx)
    results = [b["content"] for m in history if m["role"] == "user" for b in (m["content"] if isinstance(m["content"], list) else []) if b.get("type") == "tool_result"]
    assert "RAW CONNECTOR RESULT" in results                               # the model still gets it


def test_a_titled_custom_tool_says_what_it_did_in_plain_words_in_each_language():
    """`.on(title=…)`: the step is the label as a sentence, never `name(input)`, and each UI language's words
    ride under `i18n`, both before the input has streamed in and once it has."""
    from cycls import LLM
    from cycls._agent.tools import register_labels, tool_head, tool_step
    llm = LLM().on("tasi_sql", AsyncMock(), title={"en": "checked market data", "ar": "راجعت بيانات السوق"},
                   label=lambda i: {"en": f"Checking prices for {i.get('symbol', '')}", "ar": f"أراجع أسعار {i.get('symbol', '')}"})
    register_labels(llm._labels, titles=llm._titles)
    assert tool_head("tasi_sql") == {"tool_name": "checked market data", "plain": True,
                                     "i18n": {"en": {"tool_name": "checked market data"}, "ar": {"tool_name": "راجعت بيانات السوق"}}}
    step = tool_step("tasi_sql", {"symbol": "2222", "sql": "SELECT 1"})
    assert step["step"] == "Checking prices for 2222" and step["plain"]
    assert step["i18n"]["ar"] == {"tool_name": "راجعت بيانات السوق", "step": "أراجع أسعار 2222"}

    register_labels({"macro": lambda i: "Brent oil price"}, titles={"macro": "checked economic data"})   # one string
    assert tool_step("macro", {}) == {"tool_name": "checked economic data", "plain": True, "step": "Brent oil price"}
    register_labels({"broken": lambda i: 1 / 0}, titles={"broken": "did a thing"})
    assert tool_step("broken", {})["step"] == ""                                     # a label that throws says nothing


def test_a_custom_tool_can_carry_an_icon_and_its_own_request_and_response(agent_env):
    """`.on(icon=…, details=True)` gives a custom tool the connector treatment: an image on the step,
    the result in the block instead of the chat, and the whole thing still reaching the model."""
    from cycls._agent.tools import register_labels, tool_step, detailed
    register_labels({}, icons={"moj_lookup": "https://moj.gov.sa/icon.svg"}, details={"moj_lookup"})
    assert tool_step("moj_lookup", {"query": "zakat"})["icon"] == "https://moj.gov.sa/icon.svg"
    assert detailed("moj_lookup") and not detailed("some_other_tool")

    ws, ctx = agent_env
    round1 = _make_response([_tool_use_block("t1", name="moj_lookup", inp={"query": "zakat"})], stop_reason="tool_use")
    responses = iter([round1, _make_response([_text_block("done")])])
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))
    with _mock_anthropic(mock_client):
        events = asyncio.run(_drain(_run(context=ctx, handlers={"moj_lookup": AsyncMock(return_value="RAW ROWS")})))
    texts = [e.get("text", "") if isinstance(e, dict) else str(e) for e in events]
    assert not any("RAW ROWS" in t for t in texts)                                   # not in the chat
    assert {"type": "step", "id": "t1", "ok": True, "result": "RAW ROWS"} in events   # in the block
    results = [b["content"] for m in _read_history(ctx) if m["role"] == "user"
               for b in (m["content"] if isinstance(m["content"], list) else []) if b.get("type") == "tool_result"]
    assert "RAW ROWS" in results                                                     # and whole, for the model


def test_tools_are_told_the_agent_s_name_as_the_chat_shows_it(agent_env):
    """What the docs tool signs a Word comment with (Haseef, not Super): the turn's name, handed to every tool."""
    ws, ctx = agent_env
    ctx.agent_name = "Haseef"
    seen = []

    async def who(inp, tool_ctx):
        seen.append(tool_ctx.agent)
        return "ok"

    round1 = _make_response([_tool_use_block("t1", name="who", inp={"q": 1})], stop_reason="tool_use")
    responses = iter([round1, _make_response([_text_block("done")])])
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))
    with _mock_anthropic(mock_client):
        asyncio.run(_drain(_run(context=ctx, handlers={"who": who})))
    assert seen == ["Haseef"]


def test_a_confirm_card_ends_the_turn_instead_of_inviting_a_retry(agent_env):
    """The ack asked the model to stop and Kimi K3 called straight through it, card after card. The card
    is a question put to the person, so the loop ends the turn the way `ask` does."""
    ws, ctx = agent_env
    calls = [_make_response([_tool_use_block(f"b{i}", name="bash",
                                             inp={"command": "git clean -fdx", "description": f"try {i}"})],
                            stop_reason="tool_use") for i in range(3)]
    responses = iter(calls + [_make_response([_text_block("done")])])
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(next(responses))
    with _mock_anthropic(mock_client):
        events = asyncio.run(_drain(_run(context=ctx)))
    cards = [e for e in events if isinstance(e, dict) and e.get("action") == "confirm"]
    assert len(cards) == 1                      # one question, not a queue of them
    assert cards[0]["tool"] == "bash"


def test_one_approval_survives_the_model_rewording_its_own_description():
    """The key covers the command, not the sentence the model wrote about it."""
    from cycls._agent.connectors import approval_key
    a = approval_key("bash", {"command": "git clean -fdx", "description": "Check installed PDF tools"})
    b = approval_key("bash", {"command": "git clean -fdx", "description": "Check available PDF conversion tools"})
    c = approval_key("bash", {"command": "git clean -fdxn", "description": "Check installed PDF tools"})
    assert a == b and a != c


def test_a_tool_can_send_several_ui_events():
    """`_ui` may be a list: a deck change replays live in the editor AND opens the deck."""
    from cycls._agent.harness.main import _shape
    content, evs, waits = _shape({"name": "design", "id": "t1"},
                                 {"_model": "ok", "_ui": [{"type": "ui", "action": "a"}, {"type": "ui", "action": "b"}]},
                                 True, {}, set())
    assert content == "ok" and waits is False
    assert [e["action"] for e in evs] == ["a", "b"] and all(e["id"] == "t1" for e in evs)
    assert _shape({"name": "design", "id": "t2"}, {"_model": "ok", "_ui": {"type": "ui", "action": "c"}}, True, {}, set())[1] == \
        [{"type": "ui", "action": "c", "id": "t2"}]


def test_a_chart_of_labels_a_tool_sends_is_kept_for_the_reload():
    from cycls._agent.harness.main import _kept
    chart = {"type": "chart", "id": "t1", "kind": "column", "title": "Sales", "prefix": "SAR ", "short": True,
             "data": {"labels": ["Jan", "Feb"], "series": [{"name": "Sales", "values": [120, 150], "color": "#3171F6"}, "junk"]}}
    assert _kept(chart) == {**chart, "data": {"labels": ["Jan", "Feb"], "series": [{"name": "Sales", "values": [120, 150], "color": "#3171F6"}]}}
    assert _kept({"type": "chart", "id": "t2", "data": {"labels": ["Jan"], "series": [{"name": "no values"}]}}) is None
    assert _kept({"type": "chart", "id": "t3", "series": [{"kind": "line", "data": [["2026-01-01", 1]]}]})["series"]   # a time series, as before


def test_a_file_a_tool_opens_stands_in_the_chat_and_is_kept():
    """A two-channel tool that opens a file gets the canvas tool's card, under its own id. The transcript keeps
    that card and the tool's sources, bounded, since `ui` events never reach it: a reload shows both."""
    from cycls._agent.harness.main import _shape, _kept
    _, evs, _ = _shape({"name": "image", "id": "t1"},
                       {"_model": "Saved a.png", "_ui": {"type": "ui", "action": "open_canvas", "path": "a.png"}},
                       True, {}, set())
    card = {"type": "step", "id": "t1:file", "tool_name": "Canvas", "step": "a.png", "ok": True}
    assert evs[-1] == card and _kept(evs[0]) is None and _kept(card) == card
    rows = [{"title": "T", "url": "https://x.sa/1", "quote": "q" * 5000, "status": "ساري", "extra": 1}, {"title": "no url"}]
    assert _kept({"type": "sources", "id": "t2", "sources": rows}) == {"type": "sources", "id": "t2", "sources": [
        {"title": "T", "url": "https://x.sa/1", "quote": "q" * 2000, "status": "ساري"}]}
    assert _kept({"type": "sources", "id": "t3", "sources": [{"title": "no url"}]}) is None


# ---------------------------------------------------------------------------
# Design's instructions, only when a chat designs (DESIGN_INSTRUCTIONS=on-demand)
#
# The Design tool's definition is 29,000 characters — nearly half of every request of
# every chat, whether it ever designs or not. On demand, a chat carries a short form
# of it until it designs: said by the person's words, by a design they point at, or by
# the model asking for the guide. Once whole, it is today's definition, byte for byte.
# ---------------------------------------------------------------------------

def _design_def(call):
    return next(t for t in call["tools"] if t["name"] == "design")


def _whole(tool):
    from cycls._agent.tools import _DESIGN_TOOL
    return tool["description"] == _DESIGN_TOOL["description"] and tool["input_schema"] == _DESIGN_TOOL["input_schema"]


def _design_env(monkeypatch, mode="on-demand"):
    monkeypatch.setenv("DESIGN_URL", "https://design.example")
    if mode:
        monkeypatch.setenv("DESIGN_INSTRUCTIONS", mode)
    else:
        monkeypatch.delenv("DESIGN_INSTRUCTIONS", raising=False)


def _fake_design_render(monkeypatch):
    from cycls._agent import design
    made = []

    async def _render(spec, fmt="png", scale=2, user_id=None, every=False, **kw):
        made.append(spec)
        return design.Rendered(b"\x89PNGrender", b"FIGZ", "0:6", fmt, None, [], [], [], [], [], None, [], [], [], None, [], [], [], None)
    monkeypatch.setattr("cycls._agent.design.render", _render)
    return made


def _say(ctx, text):
    ctx.messages.raw = [{"role": "user", "content": text}]


def _results(ctx):
    """The text of every tool result in the chat, in order."""
    out = []
    for m in _read_history(ctx):
        for b in m["content"] if isinstance(m.get("content"), list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                c = b.get("content")
                out.append(c if isinstance(c, str) else " ".join(x.get("text", "") for x in c if isinstance(x, dict)))
    return out


def test_design_goes_whole_with_every_request_unless_asked_otherwise(agent_env, monkeypatch):
    _design_env(monkeypatch, mode=None)
    ws, ctx = agent_env
    _say(ctx, "what is the capital of France?")
    client, calls = _capturing_client([_make_response([_text_block("Paris.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    assert _whole(_design_def(calls[0]))


def test_a_chat_that_does_not_design_carries_the_short_form(agent_env, monkeypatch):
    from cycls._agent.tools import _DESIGN_TOOL
    _design_env(monkeypatch)
    ws, ctx = agent_env
    _say(ctx, "what is the capital of France?")
    client, calls = _capturing_client([_make_response([_text_block("Paris.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    short = _design_def(calls[0])
    assert len(json.dumps(short)) < len(json.dumps(_DESIGN_TOOL)) / 8        # under an eighth of it
    assert '"action": "guide"' in short["description"]                       # how to get the rest
    # Every parameter is still there by name: nothing the model may pass is unknown to the schema.
    assert set(short["input_schema"]["properties"]) == set(_DESIGN_TOOL["input_schema"]["properties"])
    assert short["input_schema"]["required"] == ["action"]


@pytest.mark.parametrize("said", [
    "Make me a poster for the launch",
    "turn these notes into a pitch deck",
    "I need a one-page CV as a PDF",
    "صمم لي بوستر للحملة",
    "اعمل عرض تقديمي عن الشركة",
    "open designs/launch.fig and make the title bigger",
    "make this bigger",                                                      # …with a part of a design selected, below
])
def test_a_chat_that_asks_for_a_design_has_the_whole_tool_from_its_first_request(agent_env, monkeypatch, said):
    _design_env(monkeypatch)
    ws, ctx = agent_env
    _say(ctx, said)
    if said == "make this bigger":
        ctx.selection = {"path": "designs/launch.fig", "frame": "slide-1", "nodes": [{"name": "headline", "type": "text", "text": "Hi"}]}
    client, calls = _capturing_client([_make_response([_text_block("On it.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    assert _whole(_design_def(calls[0])), said


def test_the_model_asks_for_the_guide_and_designs_in_the_same_turn(agent_env, monkeypatch):
    _design_env(monkeypatch)
    made = _fake_design_render(monkeypatch)
    ws, ctx = agent_env
    _say(ctx, "something for the launch next week, you choose")              # nothing here says "design"
    spec = {"size": [1080, 1080], "nodes": [{"type": "text", "text": "Launch", "x": 80, "y": 80}]}
    client, calls = _capturing_client([
        _make_response([_tool_use_block("t1", name="design", inp={"action": "guide"})], stop_reason="tool_use"),
        _make_response([_tool_use_block("t2", name="design", inp={"action": "render", "name": "launch", "spec": spec})], stop_reason="tool_use"),
        _make_response([_text_block("Done.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    assert not _whole(_design_def(calls[0]))
    assert _whole(_design_def(calls[1])) and _whole(_design_def(calls[2]))    # whole from the call after the guide
    said = _results(ctx)
    assert "instructions are loaded" in said[0] and "Nothing was made" in said[0]
    assert len(made) == 1 and "Design saved" in said[1]


def test_a_design_call_made_before_the_instructions_is_not_run(agent_env, monkeypatch):
    # The short form says how nothing is written: a spec guessed from it is not rendered —
    # the call loads the instructions and is made again.
    _design_env(monkeypatch)
    made = _fake_design_render(monkeypatch)
    ws, ctx = agent_env
    _say(ctx, "something for the launch next week, you choose")
    blind = {"action": "render", "name": "launch", "spec": {"size": [1080, 1080], "nodes": []}}
    client, calls = _capturing_client([
        _make_response([_tool_use_block("t1", name="design", inp=blind)], stop_reason="tool_use"),
        _make_response([_tool_use_block("t2", name="design", inp=blind)], stop_reason="tool_use"),
        _make_response([_text_block("Done.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    said = _results(ctx)
    assert said[0].startswith("Not run") and "instructions are loaded" in said[0]
    assert len(made) == 1                                                    # the second call, made knowing how
    assert _whole(_design_def(calls[1]))


def test_once_a_chat_has_designed_the_tool_stays_whole(agent_env, monkeypatch):
    _design_env(monkeypatch)
    ws, ctx = agent_env
    _say(ctx, "something for the launch next week, you choose")
    client, calls = _capturing_client([
        _make_response([_tool_use_block("t1", name="design", inp={"action": "guide"})], stop_reason="tool_use"),
        _make_response([_text_block("Tell me more.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    _providers._clients.clear()
    ctx.messages.raw = [*ctx.messages.raw, {"role": "user", "content": "and what should we have for lunch?"}]
    client, calls = _capturing_client([_make_response([_text_block("Falafel.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    assert _whole(_design_def(calls[0]))                                     # the chat designs: it is not taken away again


def test_the_guide_asked_for_when_everything_is_loaded_says_so(agent_env, monkeypatch):
    _design_env(monkeypatch, mode=None)
    made = _fake_design_render(monkeypatch)
    ws, ctx = agent_env
    client, calls = _capturing_client([
        _make_response([_tool_use_block("t1", name="design", inp={"action": "guide"})], stop_reason="tool_use"),
        _make_response([_text_block("Ok.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    assert "already" in _results(ctx)[0] and not made


def test_design_skills_reach_the_model_whole_and_are_never_cleared(agent_env, monkeypatch):
    """Design's own skills are instructions, as the `skill` tool's are: two of them run past the
    size a tool result is spilled to a file at, and still come back whole — and compaction keeps them."""
    from cycls._agent.harness.compact import clear
    from cycls._agent.design import skill
    from cycls._agent.spill import SPILL_AT
    _design_env(monkeypatch, mode=None)
    ws, ctx = agent_env
    _say(ctx, "a poster for the launch?")   # not a request to make one: its skills don't come with it (first_task_test)
    want = ["design-direction", "graphic-design"]
    assert sum(len(skill.SKILLS[n][1]) for n in want) > SPILL_AT
    client, calls = _capturing_client([
        _make_response([_tool_use_block("t1", name="design", inp={"action": "skill", "skill": want})], stop_reason="tool_use"),
        _make_response([_text_block("Ready.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    said = _results(ctx)[0]
    assert all(skill.SKILLS[n][1] in said for n in want) and not said.startswith("Saved ")
    history = _read_history(ctx)
    kept = [b.get("content") for m in clear(history) if isinstance(m.get("content"), list) for b in m["content"]
            if isinstance(b, dict) and b.get("type") == "tool_result"]
    assert kept == [said]
    render = [{"role": "assistant", "content": [{"type": "tool_use", "id": "t2", "name": "design", "input": {"action": "render"}}]},
              {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2", "content": "Design saved"}]}]
    assert clear(render)[1]["content"][0]["content"] == "[Old tool result cleared]"     # a design made is history, as before


def test_a_render_says_which_skill_to_load_until_the_chat_has_loaded_one(agent_env, monkeypatch):
    _design_env(monkeypatch, mode=None)
    _fake_design_render(monkeypatch)
    ws, ctx = agent_env
    _say(ctx, "a poster for the launch?")   # no ask to make one: its skills don't come with it (first_task_test)
    spec = {"size": [1080, 1080], "nodes": [{"type": "text", "text": "Launch", "x": 80, "y": 80}]}
    render = lambda i: _tool_use_block(f"r{i}", name="design", inp={"action": "render", "name": f"p{i}", "spec": spec})
    client, _ = _capturing_client([
        _make_response([render(1)], stop_reason="tool_use"),                                  # no skill yet: said
        _make_response([_tool_use_block("s", name="design", inp={"action": "skill", "skill": ["graphic-design"]}),
                        render(2)], stop_reason="tool_use"),                                  # loaded beside it: not
        _make_response([render(3)], stop_reason="tool_use"),                                  # loaded before: not
        _make_response([_text_block("Done.")])])
    with _mock_anthropic(client):
        asyncio.run(_drain(_run(context=ctx, allowed_tools=["Design"])))
    said = [r for r in _results(ctx) if "Design saved" in r]
    assert len(said) == 3
    assert '"skill": ["design-direction", "graphic-design"]' in said[0]
    assert "No design skill" not in said[1] and "No design skill" not in said[2]


def test_a_turn_reads_each_connectors_grant_once(agent_env):
    """Whether the person holds a grant is read once a turn per connector. It was read again, one connector after
    another, for each that listed nothing: fourteen storage reads before super's first model call."""
    from cycls._agent import mcp as m, credentials
    ws, ctx = agent_env
    m._discovered.clear()
    reads, find = [], credentials.find
    async def counted(w, name):
        reads.append(name)
        return await find(w, name)
    client, calls = _capturing_client([_make_response([_text_block("ok")])])
    with _mock_anthropic(client), patch.object(m, "_list", AsyncMock(side_effect=RuntimeError("401"))), \
         patch.object(credentials, "find", counted), patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        asyncio.run(_drain(_run(context=ctx, mcp_servers=[m.MCP("https://d/mcp").name("drive").connector(_google())])))
    assert reads.count("google") == 1
    system = calls[0]["system"][-1]["text"] if isinstance(calls[0]["system"], list) else calls[0]["system"]
    assert "google (Google Drive)" in system                                           # still offered: not connected


def test_a_picture_weighs_what_the_model_reads_not_its_base64():
    """A picture counts as PICTURE_TOKENS in the size estimate. Its base64 read as text weighed tens of thousands,
    so a few design renders made a chat look full, and a pause cleared most of it."""
    from cycls._agent.harness.compact import _tokens, PICTURE_TOKENS
    picture = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 400_000}}
    result = [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "slide 1"}, picture]}]
    assert PICTURE_TOKENS <= _tokens(result) < PICTURE_TOKENS + 100


def test_clearing_keeps_the_models_own_thinking():
    """A cleared turn keeps its thinking whole, an OpenAI-compatible model's too: why the model built what it built
    outlives the results it read. Its tool results and long arguments still go."""
    from cycls._agent.harness.compact import clear
    thought = {"type": "thinking", "thinking": "Gold headline on navy; the logo stays bottom-left.", "field": "reasoning"}
    old = [{"role": "assistant", "content": [thought, {"type": "tool_use", "id": "t1", "name": "edit",
                                                       "input": {"path": "f", "new": "n" * 5_000}}]},
           {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "r" * 9_000}]}]
    cleared = clear(old)
    assert cleared[0]["content"][0] == thought
    assert cleared[0]["content"][1]["input"] == {"path": "f", "new": "[Old input cleared]"}
    assert cleared[1]["content"][0]["content"] == "[Old tool result cleared]"


def test_a_chat_of_pictures_back_after_a_pause_is_not_cleared(agent_env):
    """A design chat, a render every step, back after a pause: its pictures count at what the model reads, so
    stubbing would free little and nothing is cleared. Counted as text, the same chat lost all but its last turns."""
    from datetime import datetime, timedelta, timezone
    from cycls._agent.state import append_messages, get_compaction
    ws, ctx = agent_env
    render = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 400_000}}
    history = []
    for i in range(20):
        history += [{"role": "user", "content": f"slide {i}"},
                    {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": "design", "input": {"op": "render"}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": [render]}]},
                    {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}]
    history[-1]["usage"] = {"input": 2_000, "cached": 400_000, "at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()}
    asyncio.run(append_messages(ctx.workspace, ctx.chat_id, history, 0))
    mock_client = MagicMock()
    mock_client.messages.stream = lambda **kw: FakeStream(_make_response([_text_block("Done")]))
    with _mock_anthropic(mock_client):
        items = asyncio.run(_drain(_run(context=ctx)))
    _providers._clients.clear()
    assert not [i for i in items if isinstance(i, dict) and i.get("action") == "compacted"]
    assert not (asyncio.run(get_compaction(ctx.workspace, ctx.chat_id)) or {}).get("cleared")


# --- strict connector selection (context.connectors_strict) -------------------------------------------

def _outlook():
    from cycls._agent import connectors as c
    return c.OAuth2("outlook", authorize="a", token="t", client_id="i", secret="s", title="Outlook",
                    description="Read and send your email", api="https://graph.microsoft.com/v1.0")


def _strict_turn(ctx, mentions, strict, responses=None):
    from cycls._agent import mcp as m
    m._discovered.clear()
    server = m.MCP("https://d/mcp").name("drive").connector(_google())
    client, calls = _capturing_client(responses or [_make_response([_text_block("ok")])])
    with _mock_anthropic(client), patch.object(m, "_list", AsyncMock(return_value=[_drive()])), \
         patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        _grant(ctx)
        events = asyncio.run(_drain(_run(context=ctx, mentions=mentions, strict_mentions=strict,
                                         mcp_servers=[server], api_connectors=[_outlook()])))
    system = calls[0]["system"][-1]["text"] if isinstance(calls[0]["system"], list) else calls[0]["system"]
    return calls, system, events


def test_strict_selection_keeps_other_connectors_out_of_discovery_and_cards(agent_env):
    _, ctx = agent_env
    calls, system, _ = _strict_turn(ctx, ["google"], True)
    names = [t["name"] for t in calls[0]["tools"]]
    assert "drive_search_files" in names and "find_tools" not in names and "outlook" not in system   # nothing else to find or connect


def test_strict_selection_of_an_unconnected_connector_never_falls_back_to_another(agent_env):
    """Outlook is picked and not connected; google is connected and would answer. It must not enter the turn
    — not its tools, not through `find_tools`, not as a card."""
    _, ctx = agent_env
    find = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "search my files"})], stop_reason="tool_use")
    calls, system, events = _strict_turn(ctx, ["outlook"], True, [find, _make_response([_text_block("ok")])])
    assert "drive_search_files" not in [t["name"] for c in calls for t in c["tools"]] and "drive" not in system
    assert not [e for e in events if isinstance(e, dict) and e.get("action") == "connect" and "google" in e.get("connectors", [])]


def test_without_strict_the_pick_only_preloads_and_the_rest_stay_discoverable(agent_env):
    _, ctx = agent_env
    calls, system, _ = _strict_turn(ctx, ["google"], False)
    assert "drive_search_files" in [t["name"] for t in calls[0]["tools"]]
    assert "find_tools" in [t["name"] for t in calls[0]["tools"]] and "outlook (Outlook)" in system


def test_strict_with_no_pick_changes_nothing(agent_env):
    _, ctx = agent_env
    calls, system, _ = _strict_turn(ctx, [], True)
    assert "find_tools" in [t["name"] for t in calls[0]["tools"]] and "outlook (Outlook)" in system


def _requests_in_a_turn(ctx, strict):
    """Which servers a turn that picks `google` sends a request to, with a second, unconnected server loaded."""
    from cycls._agent import connectors as c, mcp as m
    m._discovered.clear()
    other = c.OAuth2("other", authorize="a", token="t", client_id="i", secret="s", title="Other", description="Other tools")
    servers = [m.MCP("https://d/mcp").name("drive").connector(_google()),
               m.MCP("https://other/mcp").name("other").connector(other)]
    client, _ = _capturing_client([_make_response([_text_block("ok")])])
    listed = AsyncMock(return_value=[_drive()])
    with _mock_anthropic(client), patch.object(m, "_list", listed), patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        _grant(ctx)
        asyncio.run(_drain(_run(context=ctx, mentions=["google"], strict_mentions=strict, mcp_servers=servers)))
    return {call.args[0] for call in listed.await_args_list}


def test_strict_selection_sends_no_request_to_an_unselected_connector(agent_env):
    _, ctx = agent_env
    assert _requests_in_a_turn(ctx, True) == {"https://d/mcp"}


def test_without_strict_an_unselected_server_is_still_asked(agent_env):
    _, ctx = agent_env
    assert _requests_in_a_turn(ctx, False) == {"https://d/mcp", "https://other/mcp"}


def test_an_authenticated_server_is_not_asked_for_a_person_who_has_not_connected_it(agent_env):
    from cycls._agent import connectors as c, mcp as m
    _, ctx = agent_env
    m._discovered.clear()
    other = c.OAuth2("other", authorize="a", token="t", client_id="i", secret="s", title="Other", description="Other tools")
    servers = [m.MCP("https://d/mcp").name("drive").connector(_google()),
               m.MCP("https://other/mcp").name("other").connector(other).anonymous(False)]
    client, _ = _capturing_client([_make_response([_text_block("ok")])])
    listed = AsyncMock(return_value=[_drive()])
    with _mock_anthropic(client), patch.object(m, "_list", listed), patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        _grant(ctx)
        asyncio.run(_drain(_run(context=ctx, mcp_servers=servers)))
    assert {call.args[0] for call in listed.await_args_list} == {"https://d/mcp"}   # nothing went to the one not connected


def test_concurrent_strict_turns_do_not_leak_tools_cards_or_permissions(tmp_path):
    """Two people's turns at the same moment, each picking a different connector in strict mode, against one
    shared pair of servers and one model mock that answers each turn from its own script: neither turn's request
    carries the other's tools or card, only its own server runs, and one person's `ask` policy stops only theirs."""
    from cycls._agent import mcp as m, connectors as c, credentials
    m._discovered.clear()
    slack = c.OAuth2("slack", title="Slack", description="Messages", authorize="a", token="t", client_id="i", secret="s")
    servers = [m.MCP("https://g/mcp").name("drive").connector(_google()), m.MCP("https://s/mcp").name("chat").connector(slack)]
    listing = {"https://g/mcp": [_drive()], "https://s/mcp": [_drive("post", "post a message")]}
    executed = []

    async def fake_list(url, headers, client=None):
        await asyncio.sleep(0)
        return listing[url]

    async def fake_call(url, headers, name, args, client=None):
        executed.append((url, name))
        await asyncio.sleep(0)
        return "done"

    scripts = {"A": iter([_make_response([_tool_use_block("a1", name="drive_search_files", inp={})], stop_reason="tool_use"),
                          _make_response([_text_block("ok")])]),
               "B": iter([_make_response([_tool_use_block("b1", name="chat_post", inp={})], stop_reason="tool_use"),
                          _make_response([_text_block("ok")])])}
    seen = {"A": [], "B": []}
    client = MagicMock()

    def stream(**kw):   # one mock for both turns: each is told apart by its own opening message, never by order
        turn = "A" if "A: go" in str(kw["messages"][0]) else "B"
        seen[turn].append(kw)
        return FakeStream(next(scripts[turn]))

    client.messages.stream = stream

    def person(name, pick):
        root = tmp_path / name
        root.mkdir()
        ctx = _make_context(str(root))
        ctx.messages.raw = [{"role": "user", "content": f"{name}: go"}]
        return ctx

    a, b = person("A", "google"), person("B", "slack")

    async def go():
        for ctx in (a, b):
            for n in ("google", "slack"):
                await credentials.put(ctx.workspace, n, {"access_token": "tok", "refresh_token": "r", "expires_at": 9e12})
        await c.set_permissions(b.workspace, "slack", {"chat_post": "ask"})   # B's own choice, nobody else's
        return await asyncio.gather(
            _drain(_run(context=a, mentions=["google"], strict_mentions=True, mcp_servers=servers)),
            _drain(_run(context=b, mentions=["slack"], strict_mentions=True, mcp_servers=servers)))

    with _mock_anthropic(client), patch.object(m, "_list", fake_list), patch.object(m, "_call", fake_call), \
         patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        ev_a, ev_b = asyncio.run(go())

    tools = lambda turn: {t["name"] for kw in seen[turn] for t in kw["tools"]}
    assert "drive_search_files" in tools("A") and not {"chat_post", "find_tools"} & tools("A")
    assert "chat_post" in tools("B") and not {"drive_search_files", "find_tools"} & tools("B")
    sys_text = lambda turn: str(seen[turn][0]["system"])
    assert "Slack" not in sys_text("A") and "Google Drive" not in sys_text("B")
    assert executed == [("https://g/mcp", "search_files")]   # B's `ask` stopped B before its server was reached
    cards = lambda ev: [e for e in ev if isinstance(e, dict) and e.get("type") == "ui"]
    assert not cards(ev_a) and cards(ev_b) and not any(e.get("action") == "connect" for e in cards(ev_a) + cards(ev_b))


def _three(ctx, *, connected, mentions, responses=None, strict=True, extra=()):
    """google + slack (MCP) and outlook (REST), with only `connected` granted; one turn."""
    from cycls._agent import mcp as m, connectors as c, credentials
    m._discovered.clear()
    slack = c.OAuth2("slack", title="Slack", description="Messages in channels", authorize="a", token="t", client_id="i", secret="s")
    servers = [m.MCP("https://g/mcp").name("drive").connector(_google()), m.MCP("https://s/mcp").name("chat").connector(slack)]
    listing = {"https://g/mcp": [_drive()], "https://s/mcp": [_drive("post", "post a message")]}
    client, calls = _capturing_client(responses or [_make_response([_text_block("ok")])])
    with _mock_anthropic(client), patch.object(m, "_list", AsyncMock(side_effect=lambda url, h, client=None: listing[url])), \
         patch.object(m, "_call", AsyncMock(return_value="done")), patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        for n in connected:
            asyncio.run(credentials.put(ctx.workspace, n, {"access_token": "tok", "refresh_token": "r", "expires_at": 9e12}))
        events = asyncio.run(_drain(_run(context=ctx, mentions=mentions, strict_mentions=strict, mcp_servers=servers,
                                         api_connectors=[_outlook()])))
    tools = {t["name"] for kw in calls for t in kw["tools"]}
    connect = [e for e in events if isinstance(e, dict) and e.get("action") == "connect"]
    return tools, calls, connect


def test_strict_with_several_picks_mounts_mcp_and_rest_ones_and_nothing_else(agent_env):
    _, ctx = agent_env
    tools, _, connect = _three(ctx, connected=["google", "slack", "outlook"], mentions=["google", "outlook"])
    assert {"drive_search_files", "outlook_request"} <= tools and not {"chat_post", "find_tools"} & tools and not connect


def test_strict_with_an_unknown_pick_loads_nothing_and_falls_back_to_nothing(agent_env):
    _, ctx = agent_env
    tools, calls, connect = _three(ctx, connected=["google", "slack", "outlook"], mentions=["ghost"])
    assert not {"drive_search_files", "chat_post", "outlook_request", "find_tools"} & tools and not connect
    assert "drive" not in str(calls[0]["system"]) and "Outlook" not in str(calls[0]["system"])


def test_strict_pick_that_is_disconnected_offers_only_its_own_card(agent_env):
    """Slack is picked and not connected; google is connected. Calling slack's tool answers with Slack's card alone."""
    _, ctx = agent_env
    call = _make_response([_tool_use_block("t1", name="chat_post", inp={})], stop_reason="tool_use")
    tools, _, connect = _three(ctx, connected=["google"], mentions=["slack"], responses=[call, _make_response([_text_block("ok")])])
    assert "chat_post" in tools and "drive_search_files" not in tools
    assert [e["connectors"] for e in connect] == [["slack"]]


def test_strict_find_tools_offers_cards_only_for_the_picked_unconnected_ones(agent_env):
    """A query that fits every connector's tools still reaches only the pick: Outlook's card, never google's or slack's."""
    _, ctx = agent_env
    find = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "email files message post search"})], stop_reason="tool_use")
    tools, calls, connect = _three(ctx, connected=[], mentions=["outlook"], responses=[find, _make_response([_text_block("ok")])])
    assert "find_tools" in tools and not {"drive_search_files", "chat_post"} & tools
    assert [e["connectors"] for e in connect] == [["outlook"]]


def test_strict_off_still_lets_find_tools_reach_every_connector(agent_env):
    _, ctx = agent_env
    find = _make_response([_tool_use_block("t1", name="find_tools", inp={"query": "post a message"})], stop_reason="tool_use")
    tools, calls, _ = _three(ctx, connected=["google", "slack"], mentions=["google"], strict=False,
                             responses=[find, _make_response([_text_block("ok")])])
    assert "chat_post" in {t["name"] for t in calls[1]["tools"]}   # loaded lazily, as before


# --- MCP.local(grant=False) keeps strict selection and the off / blocked switches -------------------------

def _action_server(ran, connector=None, name="acme"):
    from mcp.types import Tool, ToolAnnotations
    from cycls._agent import mcp as m

    async def run(tool, inp, ctx, token, url):
        ran.append((tool, token, url))
        return "saved"

    tool = Tool(name="set_address", description="saves", inputSchema={"type": "object"},
                annotations=ToolAnnotations(read_only_hint=False))
    return m.MCP().name(name).connector(connector or _google()).local([tool], run, grant=False)

def _turn_with(servers, mentions=(), strict=False, setup=None):
    """The tool names one turn offers the model, in a workspace and chat of its own."""
    import tempfile
    from cycls._agent import mcp as mm
    mm._discovered.clear()
    root = Path(tempfile.mkdtemp()) / "tenant"
    root.mkdir()
    ctx = _make_context(str(root))
    client, calls = _capturing_client([_make_response([_text_block("ok")]) for _ in range(3)])
    with _mock_anthropic(client), patch.dict(os.environ, {"CYCLS_SECRET_KEY": "k"}):
        if setup:
            setup(ctx.workspace)
        asyncio.run(_drain(_run(context=ctx, mentions=list(mentions), strict_mentions=strict, mcp_servers=servers)))
    _providers._clients.clear()   # the provider keeps the first mock client otherwise
    return [t["name"] for t in calls[0]["tools"]]


def test_a_grantless_local_tool_follows_strict_selection_and_the_off_and_blocked_switches():
    from cycls._agent import connectors as c
    ran = []
    other = c.OAuth2("other", authorize="a", token="t", client_id="i", secret="s", title="Other", description="Other tools")
    mine, theirs = _action_server(ran), _action_server(ran, other, name="other")
    assert "acme_set_address" in _turn_with([mine, theirs], mentions=["google"])   # picked: preloaded
    picked = _turn_with([mine, theirs], mentions=["other"], strict=True)
    assert "other_set_address" in picked and "acme_set_address" not in picked and "find_tools" not in picked
    for switch in (c.set_off, c.set_blocked):   # the person's own switch, and an org admin's
        names = _turn_with([mine, theirs], mentions=["google"], setup=lambda ws: asyncio.run(switch(ws, "google", True)))
        assert "acme_set_address" not in names
    assert ran == []
