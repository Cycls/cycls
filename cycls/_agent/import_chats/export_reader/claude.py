"""Claude's export: conversations, projects and memory.

A message has `content` blocks and a `text` made from them. The blocks are read first: `text` puts a placeholder
sentence where thinking and tools were. The text of a document Claude wrote is not listed anywhere, but the calls that
wrote it are in the chat, so its last version is rebuilt from them. The tools have had several names; they are known by
what they are given, a path and a text.
"""
import re

from .model import PICTURES, Chat, Message, Paper, clean, title_of, when

_PLACEHOLDER = re.compile(r"`{0,3}\s*This block is not supported on your current device yet\.?\s*`{0,3}")
_THINKING = re.compile(r"<antThinking>.*?</antThinking>", re.S)
_ARTIFACT = re.compile(r"<antArtifact\b([^>]*)>(.*?)</antArtifact>", re.S)
_ATTR = re.compile(r'(\w+)="([^"]*)"')
_EXT = {"text/html": "html", "image/svg+xml": "svg", "application/vnd.ant.react": "jsx", "application/vnd.ant.mermaid": "mmd"}
_ROOT = "00000000-0000-4000-8000-000000000000"


def _base(path):
    return str(path or "").replace("\\", "/").rsplit("/", 1)[-1]


def _dicts(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


class _Papers:
    """The documents a chat wrote, each at its last version and in the message that wrote it."""
    def __init__(self):
        self.all, self.at, self.given, self.message = {}, {}, set(), None   # given: what was handed to the person

    def write(self, key, title, text, kind=""):
        old = self.all.get(key)
        self.all[key] = Paper(title or (old.name if old else "") or key, clean(text),
                              ext=_EXT.get(str(kind or ""), "") or (old.ext if old else ""))
        self.at[key] = self.message

    def change(self, key, old, new, every=False):
        paper = self.all.get(key)   # an edit to a file this chat never wrote says nothing on its own
        if paper and old and clean(old) in paper.text:
            paper.text = paper.text.replace(clean(old), clean(new or ""), -1 if every else 1)
            self.at[key] = self.message

    def tool(self, name, inp):
        """Takes a tool call that wrote, changed or handed over a document."""
        if name == "artifacts":
            key = str(inp.get("id") or "artifact")
            self.given.add(key)
            if inp.get("command") == "update":
                self.change(key, inp.get("old_str"), inp.get("new_str"))
            elif isinstance(inp.get("content"), str):
                self.write(key, inp.get("title"), inp["content"], inp.get("type"))
            return
        path = str(inp.get("path") or inp.get("file_path") or "")
        text = next((inp[k] for k in ("file_text", "content") if isinstance(inp.get(k), str)), None)
        old = next((k for k in ("old_str", "old_string") if k in inp), None)
        if path and text is not None:
            self.write(path, _base(path), text)
            if name == "Projects":   # saved into a project of the person's
                self.given.add(_base(path))
        elif path and old:
            self.change(path, inp[old], inp.get(old.replace("old", "new")), bool(inp.get("replace_all")))
        elif path and name == "Artifact":
            self.given.add(_base(path))
        for key in ("filepaths", "files"):   # shown to the person, or published
            for f in inp.get(key) if isinstance(inp.get(key), list) else []:
                self.given.add(_base(f.get("path") if isinstance(f, dict) else f))
        doc = inp.get("container")   # a Claude doc: later edits name its blocks and can't be replayed
        doc = doc.get("create") if isinstance(doc, dict) else None
        body = doc.get("doc") if isinstance(doc, dict) else None
        if isinstance(body, dict) and str(body.get("markdown") or "").strip():
            key = str(doc.get("name") or "document")
            self.write(key, key, body["markdown"])
            self.given.add(key)

    def hand_over(self):
        """Puts each document the person was given on its message. Returns (their names, what the assistant kept to itself)."""
        names, work = set(), []
        for key, p in self.all.items():
            if not p.text.strip(): continue
            if key in self.given or _base(key) in self.given:
                self.at[key].files.append(p)
                names.add(p.name)
            else:
                work.append(p)
        return names, work


def _shown(name, inp):
    """What a tool call put in front of the person: a drafted message, or a card of questions."""
    out = [str(inp["message"])] if name == "SendUserMessage" and inp.get("message") else []
    for v in _dicts(inp.get("variants")):
        if v.get("body"):
            out.append("\n".join(str(v[k]) for k in ("label", "subject", "body") if v.get(k)))
    for q in _dicts(inp.get("questions")):
        if q.get("question"):
            options = [o.get("label") if isinstance(o, dict) else o for o in q.get("options") or []]
            out.append("\n".join([str(q["question"]), *(f"- {o}" for o in options if o)]))
    return "\n\n".join(out)


def _tags(text, papers):
    """Older chats carry artifacts and thinking as tags in the text."""
    def keep(m):
        attrs = dict(_ATTR.findall(m.group(1)))
        key = attrs.get("identifier") or attrs.get("title") or "artifact"
        papers.write(key, attrs.get("title"), m.group(2).strip("\n"), attrs.get("type"))
        papers.given.add(key)
        return ""
    return _ARTIFACT.sub(keep, _THINKING.sub("", text)) if "<ant" in text else text


def _said(message, papers):
    """What the person saw in a message, without the thinking and the tools."""
    blocks = message.get("content")
    if isinstance(blocks, str):
        blocks = [{"type": "text", "text": blocks}]
    parts = []
    for b in _dicts(blocks):
        kind = b.get("type")
        if kind == "text":
            parts.append(str(b.get("text") or ""))
        elif kind == "voice_note":
            parts.append("\n".join(str(b[k]) for k in ("title", "text") if b.get(k)))
        elif kind == "tool_use" and isinstance(b.get("input"), dict):
            papers.tool(b.get("name"), b["input"])
            parts.append(_shown(b.get("name"), b["input"]))
    text = "\n\n".join(p for p in parts if p.strip())
    if not text:
        text = _PLACEHOLDER.sub("", str(message.get("text") or ""))
    return clean(_tags(text, papers)).strip()


def _path(messages):
    """The messages on the branch last used."""
    by_id = {m.get("uuid"): m for m in messages if m.get("uuid")}
    if len(by_id) < len(messages) or not any(m.get("parent_message_uuid") for m in messages):
        return messages
    parents = {m.get("parent_message_uuid") for m in messages}
    leaves = [m for m in messages if m["uuid"] not in parents]
    if not leaves:
        return messages
    node, line = max(leaves, key=lambda m: str(m.get("created_at") or "")), []
    while node is not None and len(line) <= len(messages):
        line.append(node)
        up = node.get("parent_message_uuid")
        if up and up != _ROOT and up not in by_id:
            return messages   # the chain is broken: keep everything, in the order it came
        node = by_id.get(up)
    return line[::-1]


def chat(obj):
    out, papers = Chat("claude", str(obj.get("uuid") or ""), "", when(obj.get("created_at")), when(obj.get("updated_at"))), _Papers()
    for m in _path(_dicts(obj.get("chat_messages"))):
        message = papers.message = Message(m.get("sender") in ("human", "user"), "", when(m.get("created_at")), str(m.get("uuid") or ""))
        message.text = _said(m, papers)
        for a in _dicts(m.get("attachments")):
            message.files.append(Paper(str(a.get("file_name") or "").strip() or "pasted text.txt", clean(a.get("extracted_content") or "").strip()))
        named = {p.name for p in message.files}
        for f in _dicts(m.get("files")):
            name = str(f.get("file_name") or "").strip()
            if name and name not in named and (message.mine or name.rpartition(".")[2].lower() not in PICTURES):   # its own screenshots
                message.files.append(Paper(name))
                named.add(name)
                if not message.mine: papers.given.add(name)
        out.messages.append(message)
    made, out.work = papers.hand_over()
    for m in out.messages:   # a file handed over by name, whose text is there too, is one file
        if not m.mine: m.files = [p for p in m.files if p.text or p.name not in made]
    out.messages = [m for m in out.messages if m.text or m.files]
    out.title = title_of(obj.get("name"))
    return out


# ---- Projects, memory, artifacts ----

def _rows(data):
    return _dicts(data if isinstance(data, list) else [data])


def projects(data):
    """[(id, name, about, instructions, [Paper])], without the samples Claude adds and the empty ones."""
    out = []
    for p in _rows(data):
        docs = [Paper(str(d.get("filename") or "document"), clean(d["content"])) for d in _dicts(p.get("docs"))
                if str(d.get("content") or "").strip()]
        about, rules = clean(p.get("description") or "").strip(), clean(p.get("prompt_template") or "").strip()
        if not p.get("is_starter_project") and (docs or about or rules):
            out.append((str(p.get("uuid") or ""), title_of(p.get("name")) or "Project", about, rules, docs))
    return out


def memory(data):
    """(what Claude remembered in general, {project id: what it remembered there})."""
    general, by_project = [], {}
    for row in _rows(data):
        if str(row.get("conversations_memory") or "").strip():
            general.append(clean(row["conversations_memory"]).strip())
        notes = row.get("project_memories")
        for pid, text in (notes.items() if isinstance(notes, dict) else ()):
            if str(text or "").strip():
                by_project[str(pid)] = clean(text).strip()
        for f in _dicts(row.get("memory_files")):
            if not (text := clean(f.get("content") or "").strip()):
                continue
            place = re.search(r"projects/([0-9a-f-]{36})/", str(f.get("path") or ""))
            if place:
                by_project[place.group(1)] = (by_project.get(place.group(1), "") + "\n\n" + text).strip()
            else:
                general.append(text)
    return "\n\n".join(general), by_project


def artifacts(data):
    """The person's artifacts the export has only the names and links of, last used first."""
    rows = [a for d in _rows(data) for a in _dicts(d.get("artifacts")) if a.get("link")]
    return sorted(rows, key=lambda a: str(a.get("last_used_on") or a.get("updated_at") or a.get("created_at") or ""), reverse=True)


def people(data):
    return {str(u["uuid"]) for u in _rows(data) if u.get("uuid")}
