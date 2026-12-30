"""Context compaction — stub old tool results first, summarize old turns when that frees too little."""
import asyncio, json, re
from .events import Turn
from .prompts import COMPACT_PROMPT
from ..tools.skills import loads_skill

COMPACT_AT = 0.7          # compact past this share of the window
KEEP_RECENT = 0.3         # keep this share of the window verbatim
CLEAR_AT_LEAST = 0.25     # stubbing a warm cache must free this share, or the summary runs instead
CLEAR_COLD = 0.1          # ... and this share after a pause, when the provider cache is gone anyway
COLD_AFTER = 1_200        # idle seconds until the cache is mostly gone (K3: 94% cached at 5–10 min, 19% at 20–40)
COMPACT_BUFFER = 30_000   # headroom past input + max_tokens
SUMMARY_TIMEOUT = 300     # seconds before the summary counts as failed
PICTURE_TOKENS = 1_600    # what a model reads a picture as (Claude up to ~1.6k, the DeepSeek hosts ~1k), whatever its base64 weighs

_SUMMARY_REQUEST = (
    "Summarize the conversation above following the structured format. "
    "Use <analysis> to think through everything, then <summary> for the final output. "
    "Recent messages will be preserved separately — focus on the older context."
)
_LEDGER = "Files touched so far: "
_LEDGER_RE = re.compile(re.escape(_LEDGER) + r"(.+)")
_ACK = "Understood. I have the full context. Recent messages follow."
DROPPED = "(Earlier conversation could not be summarized; it was dropped to free up context.)"


def prefix(summary):
    """The two internal messages that stand in for the folded-away turns."""
    return [
        {"role": "user", "internal": True, "content": summary},
        {"role": "assistant", "internal": True, "content": _ACK},
    ]


def _tokens(content):
    """~4 chars/token over the JSON form, a picture at PICTURE_TOKENS (its base64 is not text) — sizes cuts, never bills."""
    if isinstance(content, str): return len(content) // 4
    pictures = 0

    def bare(x):
        nonlocal pictures
        if isinstance(x, list): return [bare(v) for v in x]
        if not isinstance(x, dict): return x
        if x.get("type") == "image":
            pictures += 1
            return None
        return {k: bare(v) for k, v in x.items()}
    return len(json.dumps(bare(content), default=str, ensure_ascii=False)) // 4 + pictures * PICTURE_TOKENS


def _is_tool_result(m):
    c = m.get("content")
    return isinstance(c, list) and bool(c) and all(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in c)


def _cut(messages, keep):
    """Index where the recent window starts: walk back `keep` tokens,
    then snap forward to a real user turn — never inside a tool_use/tool_result
    pair, and roles alternate after our ack."""
    total, cut = 0, len(messages)
    for i in range(len(messages) - 1, 0, -1):
        total += _tokens(messages[i].get("content"))
        cut = i
        if total >= keep: break
    start = cut
    while cut < len(messages) and (messages[cut].get("role") != "user" or _is_tool_result(messages[cut])):
        cut += 1
    if cut == len(messages):
        # No plain user turn after the cut (one request, many tool rounds) —
        # fall back to an assistant boundary so the recent window survives.
        cut = start
        while cut < len(messages) and messages[cut].get("role") != "assistant":
            cut += 1
    return cut


def _ledger(messages):
    """Files read/edited so far, accumulated from tool calls + any prior line."""
    files = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            if hit := _LEDGER_RE.search(c):
                files += [f.strip() for f in hit.group(1).split(",") if f.strip()]
        elif isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in ("read", "edit"):
                    if p := (b.get("input") or {}).get("path"): files.append(p)
    return list(dict.fromkeys(files))


def _stub(b):
    """What a cleared turn shows the model. Its own thinking stays whole: emptied, it redid what it had decided."""
    t = isinstance(b, dict) and b.get("type")
    if t == "tool_result": return {**b, "content": "[Old tool result cleared]"}
    if t == "tool_use":   # long arguments (an app's code, an edit's text) go too; paths and commands stay
        return {**b, "input": {k: "[Old input cleared]" if isinstance(v, str) and len(v) > 1_000 else v
                               for k, v in (b.get("input") or {}).items()}}
    return b


SEEN = "[picture: seen when it came back]"
AWAY = "[picture: out of view to keep the request small; read the file again to see it]"
PICTURES = 6   # a tool's newest pictures that stay in the model's view
PICTURE_BYTES = 20_000_000   # every picture in one request together: the hosts refuse one past 30 MB


def recent(messages, keep=PICTURES, budget=PICTURE_BYTES):
    """A tool's newest `keep` pictures stay in the model's view and a line stands in for each older one,
    so a check over a few pages sees them together. A picture costs time on every call it rides, and
    when one drops out the host reads again what came after it: a few steps, not the chat. Every
    picture, the person's included, also counts toward `budget` bytes, newest first; past it the older
    ones give way to a line too, their files still in the workspace to read again."""
    left, room = keep, budget

    def swap(x, tool=False):
        nonlocal left, room
        if not (isinstance(x, dict) and x.get("type") == "image"): return x
        if tool:
            left -= 1
            if left < 0: return {"type": "text", "text": SEEN}
        room -= len((x.get("source") or {}).get("data") or "") * 3 // 4
        return x if room >= 0 else {"type": "text", "text": SEEN if tool else AWAY}

    def block(b):
        if isinstance(b, dict) and b.get("type") == "tool_result" and isinstance(b.get("content"), list):
            return {**b, "content": [swap(x, True) for x in reversed(b["content"])][::-1]}
        return swap(b)

    return [{**m, "content": [block(b) for b in reversed(m["content"])][::-1]} if isinstance(m.get("content"), list)
            else m for m in reversed(messages)][::-1]


def clear(messages):
    """Copies with tool results and long tool arguments stubbed — the transcript keeps the originals.
    A loaded skill is instructions, not history, so its result stays."""
    skills = {b.get("id") for m in messages if isinstance(m.get("content"), list) for b in m["content"]
              if isinstance(b, dict) and b.get("type") == "tool_use" and loads_skill(b)}
    return [{**m, "content": [b if isinstance(b, dict) and b.get("tool_use_id") in skills else _stub(b)
                              for b in m["content"]]} if isinstance(m.get("content"), list) else m
            for m in messages]


def clear_to(messages, start, keep):
    """Where stubbing stops short of the recent `keep` tokens, and ~the tokens it frees from `start`."""
    cut = _cut(messages, keep)
    old = messages[start:cut]
    return cut, sum(_tokens(m.get("content")) for m in old) - sum(_tokens(m.get("content")) for m in clear(old))


async def _summarize(provider, old, max_tokens, request):
    """Asked as the loop's own next turn — its system prompt, tools and message prefix — so the
    provider serves `old` from its cache instead of reading it all again."""
    from ..state import normalize
    async def ask():
        turn = None
        async for ev in provider.stream(messages=normalize(old) + [
                {"role": "user", "content": COMPACT_PROMPT + "\n\n" + _SUMMARY_REQUEST}], max_tokens=max_tokens, **request):
            if isinstance(ev, Turn): turn = ev
        return turn
    turn = await asyncio.wait_for(ask(), SUMMARY_TIMEOUT)
    provider.last_usage = (turn.input, turn.output, turn.cached, turn.cache_create)
    raw = "".join(b.get("text", "") for b in turn.content if b.get("type") == "text")
    raw = re.sub(r"<analysis>[\s\S]*?</analysis>", "", raw)
    m = re.search(r"<summary>([\s\S]*?)</summary>", raw)
    if not (summary := (m.group(1) if m else raw).strip()):
        raise ValueError("empty summary")   # a reasoning model can spend the whole budget thinking
    return summary


async def compact(provider, messages, keep, max_tokens, request=None):
    """Old turns → one summary; recent turns kept verbatim. Always shrinks —
    a failed summary drops the old turns instead, so the next request fits."""
    cut = _cut(messages, keep)
    files = _ledger(messages)
    old, recent = messages[:cut], messages[cut:]
    try:
        summary = await _summarize(provider, old, max_tokens, request or {"system": COMPACT_PROMPT, "tools": []})
    except Exception:
        summary = DROPPED
    head = "This session continues from a previous conversation. Summary of earlier work:\n\n" + summary
    if files:
        head += "\n\n" + _LEDGER + ", ".join(files)
    return [*prefix(head), *recent]
