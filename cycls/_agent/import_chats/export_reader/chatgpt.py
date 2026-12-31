"""ChatGPT's export: a chat is a tree of messages, and the one the person saw is the line from `current_node` up through
`parent`. `children` is not used: newer exports leave it out."""
import json, re

from .model import Chat, Message, Paper, clean, title_of, when

# Marks ChatGPT leaves in its text for sources and names, written with private-use letters.
_OPEN, _SHUT, _NEXT = chr(0xE200), chr(0xE201), chr(0xE202)
_MARKED = re.compile(f"{_OPEN}([A-Za-z_]+)((?:{_NEXT}[^{_OPEN}{_SHUT}{_NEXT}]*)*){_SHUT}")
_LEFT = re.compile("[" + chr(0xE200) + "-" + chr(0xE206) + "]")
_BARE = re.compile(r"cite(?:turn\d+[a-z_]+\d+(?:L\d+-L\d+)?)+")
_SOURCE = re.compile("\u3010" + r"\d+(?:†[^" + "\u3011" + r"]{0,80})?" + "\u3011")
_WRITING = re.compile(r"^:::(?:writing\{[^}\n]*\})?[ \t]*$", re.M)
_ABOUT = "The user provided the following information about themselves"

_HIDDEN = {"thoughts", "reasoning_recap", "execution_output", "code", "tether_quote", "tether_browsing_display",
           "sonic_webpage", "system_error", "computer_output", "model_editable_context"}


def _dict(value):
    return value if isinstance(value, dict) else {}


def _mark(m):
    parts = [p for p in m.group(2).split(_NEXT) if p]
    if m.group(1) == "entity" and parts:
        try:
            row = json.loads(parts[0])
            return str(row[1]) if isinstance(row, list) and len(row) > 1 else ""
        except ValueError:
            return ""
    if m.group(1) == "url" and parts and not re.match(r"turn\d", parts[0]):
        return parts[0]
    return ""


def _plain(text):
    """An answer without its source marks; the words the person saw stay."""
    if _OPEN in text:
        text = _LEFT.sub("", _MARKED.sub(_mark, text))
    if "citeturn" in text:
        text = _BARE.sub("", text)
    if "\u3010" in text:
        text = _SOURCE.sub("", text)
    return _WRITING.sub("", text) if ":::" in text else text


def _asset(pointer):
    """file-service://file-abc and sediment://file_abc name the same thing the export's files start with."""
    return re.sub(r"^[a-z-]+://", "", str(pointer or "")).split("#")[0].split("?")[0]


def _pictures(content):
    parts = content.get("parts")
    return [_asset(p["asset_pointer"]) for p in (parts if isinstance(parts, list) else []) if isinstance(p, dict) and p.get("asset_pointer")
            and "image" in str(p.get("content_type") or "image")]


def _said(content):
    if content.get("content_type") in _HIDDEN:
        return ""
    parts = content.get("parts")
    if isinstance(parts, list):
        out = [p if isinstance(p, str) else str(p.get("text") or "") if isinstance(p, dict) else "" for p in parts]
        return "\n\n".join(p for p in out if p.strip())
    return next((content[k] for k in ("text", "result", "content") if isinstance(content.get(k), str)), "")


def _line(mapping, current):
    """The nodes the person saw, first to last."""
    nodes = {k: n for k, n in mapping.items() if isinstance(n, dict)}
    if current not in nodes:
        parents = {n.get("parent") for n in nodes.values()}

        def at(k):
            return t.timestamp() if (t := when(_dict(nodes[k].get("message")).get("create_time"))) else 0
        current = max((k for k in nodes if k not in parents and nodes[k].get("message")), key=at, default=None)
    line, seen = [], set()
    while current in nodes and current not in seen:
        seen.add(current)
        line.append(nodes[current])
        current = nodes[current].get("parent")
    return line[::-1]


def _visible(message):
    return (_dict(message.get("author")).get("role") in ("user", "assistant")
            and not _dict(message.get("metadata")).get("is_visually_hidden_from_conversation")
            and message.get("recipient") in (None, "", "all"))


class _Canvas:
    """Older exports hold a canvas document as the calls that wrote it."""
    def __init__(self):
        self.paper = self.on = None

    def take(self, message, here):
        to, content = str(message.get("recipient") or ""), _dict(message.get("content"))
        if not to.startswith("canmore."):
            return
        text = content.get("text") or "".join(p for p in content.get("parts") or [] if isinstance(p, str))
        try:
            call = json.loads(text)
        except (ValueError, TypeError):
            return
        if to.endswith("create_textdoc") and str(_dict(call).get("content") or "").strip():
            self.paper, self.on = Paper(str(call.get("name") or "canvas document"), clean(call["content"])), here
            here.files.append(self.paper)
        elif to.endswith("update_textdoc") and self.paper:
            for change in _dict(call).get("updates") or []:
                pattern, new = str(change.get("pattern") or ""), clean(change.get("replacement") or "")
                if pattern in (".*", "(?s).*"):
                    self.paper.text = new
                elif self.paper.text.count(pattern) == 1:   # a plain sentence; a real pattern is not run
                    self.paper.text = self.paper.text.replace(pattern, new)
            self.on.files.remove(self.paper)   # its card is where it was last changed
            here.files.append(self.paper)
            self.on = here


def _instructions(message):
    """Custom instructions, in the three shapes they have had."""
    content, data = _dict(message.get("content")), _dict(_dict(message.get("metadata")).get("user_context_message_data"))
    pairs = [("About me", content.get("user_profile") or data.get("about_user_message")),
             ("How to answer", content.get("user_instructions") or data.get("about_model_message"))]
    text = "\n\n".join(f"## {name}\n\n{clean(value).strip()}" for name, value in pairs if str(value or "").strip())
    if not text and (content.get("content_type") == "user_editable_context" or _ABOUT in str(content.get("text") or "")):
        text = clean(content.get("text") or "").strip()
    return text


def chat(obj):
    """(the chat, the custom instructions it was held under or "")."""
    out = Chat("chatgpt", str(obj.get("conversation_id") or obj.get("id") or ""), "", when(obj.get("create_time")), when(obj.get("update_time")))
    rules, canvas = "", _Canvas()
    for node in _line(_dict(obj.get("mapping")), obj.get("current_node")):
        m = node.get("message")
        if not isinstance(m, dict):
            continue
        if found := _instructions(m):
            rules = found
            continue
        role, content = _dict(m.get("author")).get("role"), _dict(m.get("content"))
        message = Message(role == "user", "", when(m.get("create_time")), str(m.get("id") or node.get("id") or ""))
        canvas.take(m, message)
        if _visible(m):
            text = clean(_said(content))
            message.text = (text if message.mine else _plain(text)).strip()
            for a in _dict(m.get("metadata")).get("attachments") or []:
                if isinstance(a, dict) and (a.get("id") or a.get("name")):
                    message.files.append(Paper(str(a.get("name") or ""), asset=_asset(a.get("id"))))
        if _visible(m) or role == "tool":   # a tool's picture is one ChatGPT made
            have = {p.asset for p in message.files}
            message.files += [Paper("", asset=code) for code in dict.fromkeys(_pictures(content)) if code not in have]
        out.messages.append(message)
    out.messages = [m for m in out.messages if m.text or m.files]
    out.title = title_of(obj.get("title"))
    return out, rules


def names(data):
    """{an upload's code: its real name}, from the lists that say it."""
    out = {str(k).rsplit(".", 1)[0]: str(v) for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
    for row in data if isinstance(data, list) else []:
        if isinstance(row, dict) and row.get("file_id") and row.get("file_name"):
            out[str(row["file_id"])] = str(row["file_name"])
    return out
