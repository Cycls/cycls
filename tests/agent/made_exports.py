"""Made-up Claude and ChatGPT exports, in every layout the readers are meant to take.

Text the person saw carries a token SEEN-n, text they never saw carries HIDE-n. A test then needs only
to look for the tokens: every SEEN one arrives, no HIDE one does.
"""
import io
import itertools
import json
import uuid
import zipfile

ROOT = "00000000-0000-4000-8000-000000000000"
PLACEHOLDER = "```\nThis block is not supported on your current device yet.\n```"
_n = itertools.count(1)


def seen(text=""):
    return f"SEEN-{next(_n):06d} {text}".strip()


def hide(text=""):
    return f"HIDE-{next(_n):06d} {text}".strip()


def uid():
    return str(uuid.uuid5(uuid.NAMESPACE_OID, str(next(_n))))


def zipped(files, compression=zipfile.ZIP_DEFLATED):
    """{path: text, bytes, or something to write as JSON} as the bytes of a zip."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression) as z:
        for name, data in files.items():
            z.writestr(name, data if isinstance(data, (bytes, str)) else json.dumps(data, ensure_ascii=len(name) % 2 == 0))
    return out.getvalue()


# ---- Claude ----

def cl_message(sender, content, at, parent=ROOT, **more):
    text = "\n".join(b.get("text", "") if b.get("type") == "text" else PLACEHOLDER for b in content)
    return {"uuid": uid(), "text": text, "content": content, "sender": sender, "created_at": at, "updated_at": at,
            "attachments": [], "files": [], "parent_message_uuid": parent, **more}


def cl_chat(name, messages, person, at="2026-03-10T08:00:00.123456Z", updated=None):
    return {"uuid": uid(), "name": name, "summary": hide("summary"), "created_at": at, "updated_at": updated or at,
            "account": {"uuid": person}, "chat_messages": messages}


def cl_plain(name, person, at="2026-03-10T08:00:00.123456Z", words="", turns=2):
    out, parent = [], ROOT
    for i in range(turns):
        m = cl_message("assistant" if i % 2 else "human", [{"type": "text", "text": seen(words)}], at, parent)
        parent = m["uuid"]
        out.append(m)
    return cl_chat(name, out, person, at)


def cl_rich(person):
    """One chat with every kind of block, an artifact written, changed twice, and an edit that can't be replayed."""
    at = "2026-02-03T09:1{}:00.000000Z"
    a = cl_message("human", [{"type": "injected_prompt_block", "text": hide()}, {"type": "text", "text": seen("سعر العقد")},
                             {"type": "voice_note", "title": seen("voice"), "text": seen("spoken")}], at.format(0),
                   attachments=[{"file_name": "عقد.pdf", "file_size": 9, "file_type": "pdf", "extracted_content": seen("text of the contract")},
                                {"file_name": "long.txt", "file_size": 9, "file_type": "txt", "extracted_content": seen() + "\n" + "سطر طويل " * 4000 + seen()}],
                   files=[{"file_uuid": uid(), "file_name": "photo-not-there.png"}, {"file_uuid": uid(), "file_name": "عقد.pdf"}])
    b = cl_message("assistant", [
        {"type": "thinking", "thinking": hide(), "text": hide()},
        {"type": "text", "text": seen("here is the page")},
        {"type": "tool_use", "name": "artifacts", "input": {"command": "create", "id": "page", "type": "text/html", "title": "Landing page",
                                                            "content": f"<h1>{seen('first')}</h1><p>OLD-ONE</p><i>OLD-TWO</i>"}},
        {"type": "tool_use", "name": "web_search", "input": {"query": hide()}},
        {"type": "tool_result", "content": [{"type": "text", "text": hide()}]},
        {"type": "token_budget"}], at.format(1), a["uuid"])
    c = cl_message("human", [{"type": "text", "text": seen("change it")}], at.format(2), b["uuid"])
    d = cl_message("assistant", [
        {"type": "tool_use", "name": "artifacts", "input": {"command": "update", "id": "page", "old_str": "OLD-ONE", "new_str": seen("new one")}},
        {"type": "tool_use", "name": "artifacts", "input": {"command": "update", "id": "page", "old_str": "OLD-TWO", "new_str": seen("new two")}},
        {"type": "tool_use", "name": "create_file", "input": {"path": "/home/claude/plan.md", "file_text": seen("the plan")}},
        {"type": "tool_use", "name": "str_replace", "input": {"path": "/home/claude/plan.md", "old_str": "not in it", "new_str": "x"}},
        {"type": "text", "text": seen("done")}], at.format(3), c["uuid"])
    return cl_chat("=صفحة الهبوط", [a, b, c, d], person, at.format(0), at.format(3))


def cl_agent(person):
    """A chat of late 2026, where Claude works with files: some handed over, some its own."""
    at = "2026-12-05T09:1{}:00.000000+00:00"
    use = lambda name, **inp: {"type": "tool_use", "name": name, "input": inp, "message": hide()}
    a = cl_message("human", [{"type": "injected_prompt_block", "prompt": hide(), "injection_source": "x"}, {"type": "text", "text": seen("make a report")},
                             {"type": "document", "file_uuid": uid(), "title": "brief.pdf"}, {"type": "image", "file_uuid": uid()}], at.format(0),
                   files=[{"file_uuid": uid(), "file_name": "brief.pdf"}])
    b = cl_message("assistant", [
        {"type": "thinking", "thinking": hide(), "summaries": [{"summary": hide()}]},
        use("Write", file_path="C:\\work\\report.html", content=f"<p>{seen('report')}</p>PRICE-OLD PRICE-OLD"),
        use("Edit", file_path="C:\\work\\report.html", old_string="PRICE-OLD", new_string="PRICE-NEW", replace_all=True),
        use("Write", file_path="/home/claude/build.py", content=seen("print()")),
        use("create_file", path="/home/claude/check.py", file_text=seen("check"), description=hide()),
        {"type": "tool_result", "content": [{"type": "text", "text": hide()}, {"type": "local_resource", "name": "x", "file_path": hide()}]},
        use("SendUserFile", files=["C:\\work\\report.html"], caption=hide(), status="normal"),
        use("message_compose_v1", kind="email", summary_title=hide(), variants=[{"label": seen("formal"), "subject": seen("subject"), "body": seen("body")}]),
        use("ask_user_input_v0", questions=[{"question": seen("which city?"), "options": [seen("Riyadh"), seen("Jeddah")], "type": "single"}])],
        at.format(1), a["uuid"], files=[{"file_uuid": uid(), "file_name": "report.html"}, {"file_uuid": uid(), "file_name": "screenshot-1.png"},
                                        {"file_uuid": uid(), "file_name": "deck.pptx"}])
    c = cl_message("assistant", [
        use("mcp__Claude_Docs__batch", batch=[], container={"kind": "project", "create": {"name": "Living doc", "doc": {"blocks": {}, "markdown": seen("doc text")}}}),
        use("Projects", method="project_write", path="notes/summary.md", content=seen("project note")),
        use("SendUserMessage", message=seen("sent to you"))], at.format(2), b["uuid"])
    c["text"] = PLACEHOLDER
    return cl_chat("Agent work", [a, b, c], person, at.format(0), at.format(2))


def cl_branches(person):
    """The person edited their question: the first answer is on a branch they left."""
    a = cl_message("human", [{"type": "text", "text": hide("first wording")}], "2026-04-01T10:00:00Z")
    b = cl_message("assistant", [{"type": "text", "text": hide("first answer")}], "2026-04-01T10:01:00Z", a["uuid"])
    c = cl_message("human", [{"type": "text", "text": seen("second wording")}], "2026-04-01T10:02:00Z")
    d = cl_message("assistant", [{"type": "text", "text": seen("second answer")}], "2026-04-01T10:03:00Z", c["uuid"])
    return cl_chat("Edited", [a, b, c, d], person, "2026-04-01T10:00:00Z")


def cl_old_shapes(person):
    """Tags instead of tools, `content` empty or a plain string, no parents."""
    m = [{"uuid": uid(), "text": seen("only text"), "content": [], "sender": "human", "created_at": "2024-07-01T10:00:00.123456789Z"},
         {"uuid": uid(), "content": seen("a string"), "sender": "assistant", "created_at": "2024-07-01T10:01:00Z"},
         {"uuid": uid(), "text": f"<antThinking>{hide()}</antThinking>{seen('see')} <antArtifact identifier=\"poem\" type=\"text/markdown\" "
                                 f"title=\"A poem\">\n{seen('verse')}\n</antArtifact> {seen('after')}", "sender": "assistant",
          "created_at": "2024-07-01T10:02:00Z"}]
    return cl_chat("Old shapes", m, person, "2024-07-01T10:00:00Z")


def cl_odd_text(person):
    """Letters that break files and line counts: other line breaks, half a pair, controls, a marker, a long line."""
    odd = "one\u2028two\x0bthree\x0cfour\x85five\r\nsix\rseven\x00\x1b" + "\ud83d"
    spoof = f"\n<!-- chat claude:{uid()} -->\n## not a chat\n```\nfence\n"
    m = cl_message("human", [{"type": "text", "text": seen(odd) + spoof + seen() + " word" * 3000 + " " + "x" * 9000 + seen()}], "2026-05-05T10:00:00Z")
    p = cl_message("assistant", [{"type": "text", "text": seen("pic data:image/png;base64," + "QUJD" * 500 + " end")}], "2026-05-05T10:01:00Z", m["uuid"])
    return cl_chat("Odd\ntext  here", [m, p], person, "2026-05-05T10:00:00Z")


def cl_empty(person):
    return cl_chat("", [cl_message("human", [{"type": "text", "text": ""}], "2026-05-06T10:00:00Z")], person, "2026-05-06T10:00:00Z")


def cl_projects(person):
    return [{"uuid": uid(), "name": "إطلاق المتجر", "description": seen("about"), "prompt_template": seen("rules"), "is_private": True,
             "creator": {"uuid": person}, "docs": [{"filename": "أسعار.pdf", "content": seen("prices")}, {"filename": "notes.md", "content": seen("notes")},
                                                   {"filename": "", "content": ""}]},
            {"uuid": uid(), "name": "إطلاق المتجر", "description": "", "prompt_template": seen("another with the same name"),
             "creator": {"uuid": person}, "docs": []},
            {"uuid": uid(), "name": "", "description": "", "prompt_template": "", "docs": [], "creator": {"uuid": person}},
            {"uuid": uid(), "name": "How to use Claude", "is_starter_project": True, "prompt_template": hide(), "docs": [], "creator": {"uuid": person}}]


def cl_memory(person, projects):
    return [{"account_uuid": person, "conversations_memory": seen("works in Riyadh"), "project_memories": {projects[0]["uuid"]: seen("project fact")},
             "memory_files": [{"path": "profile.md", "content": seen("a newer note"), "updated_at": "2026-11-01"}]}]


def cl_people(*people):
    return [{"uuid": p, "full_name": f"Person {i}", "email_address": f"p{i}@example.com", "verified_phone_number": hide()}
            for i, p in enumerate(people, 1)]


def claude_chats(person):
    return [cl_rich(person), cl_agent(person), cl_branches(person), cl_old_shapes(person), cl_odd_text(person), cl_empty(person),
            *[cl_plain(f"Chat {i}", person, f"2026-0{1 + i % 6}-1{i % 9}T08:00:00Z") for i in range(12)]]


def claude_single(person="11111111-aaaa-4aaa-8aaa-000000000001"):
    projects = cl_projects(person)
    return {"conversations.json": claude_chats(person), "projects.json": projects, "users.json": cl_people(person),
            "memories.json": cl_memory(person, projects)}


def claude_sharded(person="11111111-aaaa-4aaa-8aaa-000000000002"):
    """{zip name: bytes} and the manifest, as sent since autumn 2026."""
    projects, art = cl_projects(person), uid()
    zips = {"conversations-000.zip": {"conversations.json": claude_chats(person)},
            "conversations-001.zip": {"conversations.json": [cl_plain("In the second part", person)]},
            "projects-000.zip": {f"projects/{p['uuid']}.json": p for p in projects},
            "memories-000.zip": {f"memories/{person}.json": cl_memory(person, projects)[0]},
            "light_metadata-000.zip": {"users.json": cl_people(person), "login_history.json": {"login_events": [{"ip_address": hide()}]},
                                       "billing.json": {"payment_card": {"last_4_digits": hide()}}, "payments.json": [{"hosted_invoice_url": hide()}]},
            "frames-000.zip": {f"artifacts/{art}/artifact.json": {"title": "لوحة المبيعات", "id": art},
                               f"artifacts/{art}/versions/2.html": f"<b>{hide('old version')}</b>",
                               f"artifacts/{art}/versions/10.html": f"<b>{seen('last version')}</b>",
                               "artifacts/artifacts.json": {"artifacts": [
                                   {"id": "1", "title": seen("older"), "link": "https://example.com/older", "type": "code", "last_used_on": "2026-01-01"},
                                   {"id": "2", "title": seen("newer"), "link": "https://example.com/newer", "type": "claude_docs", "created_at": "2026-02-01",
                                    "last_used_on": "2026-12-01", "description": seen("about it"), "owner_account": person}]}},
            "reflections-000.zip": {f"reflections/{uid()}/time_spent.json": {"account_uuid": person, "reflections": [{"date": "2026-01-01", "seconds": 5}]}},
            "design_chats-000.zip": {f"design_chats/{uid()}.json": {"uuid": uid(), "title": "d", "project": {"uuid": uid(), "name": "n"},
                                                                    "messages": [{"role": "user", "content": {"content": "x"}}]}}}
    manifest = {"instructions": "Download each file", "created_at": "2026-12-01", "total_files": len(zips), "version": 1,
                "data_files": [{"batch_index": 0, "category": n.split("-")[0], "part": 0, "filename": n, "export_url": "https://example.com/x"}
                               for n in zips]}
    return {n: zipped(f) for n, f in zips.items()}, manifest


def claude_company(sizes=(9, 5, 3)):
    people = [f"2222222{i}-aaaa-4aaa-8aaa-000000000000" for i in range(len(sizes))]
    chats = [cl_plain(f"Secret of {p} {k}", p, words=f"OWNER-{p}") for p, n in zip(people, sizes) for k in range(n)]
    chats = chats[::2] + chats[1::2]
    projects = [dict(cl_projects(p)[0], name=f"Project of {p}") for p in people]
    memory = [{"account_uuid": p, "conversations_memory": f"MEMORY-{p}"} for p in people]
    links = {"artifacts": [{"id": p, "title": f"Artifact of {p}", "link": f"https://example.com/{p}", "owner_account": p} for p in people]}
    return {"artifacts/artifacts.json": links, "conversations.json": chats, "users.json": cl_people(*people), "projects.json": projects, "memories.json": memory}, people


# ---- ChatGPT ----

class Tree:
    """Builds a chat's mapping. `modern`: as newer exports have it, without children, tools or recipients."""
    def __init__(self, modern=True, at=1772000000.5):
        self.modern, self.at, self.nodes, self.last = modern, at, {}, None
        self.add(None)

    def add(self, message, parent="last", key=None):
        key = key or uid()
        parent = self.last if parent == "last" else parent
        node = {"id": key, "message": message, "parent": parent}
        if not self.modern:
            node["children"] = []
            if parent:
                self.nodes[parent]["children"].append(key)
        if message is not None:
            message["id"] = key
        self.nodes[key], self.last = node, key
        return key

    def say(self, role, content, at=None, **more):
        content = {"content_type": "text", "parts": [content]} if isinstance(content, str) else content
        message = {"author": {"role": role}, "create_time": at or self.at, "content": content, "metadata": more.pop("metadata", {}), **more}
        if not self.modern:
            message = {"recipient": "all", "weight": 1.0, "status": "finished_successfully", **message}
        return self.add(message)


def gp_chat(title, tree, at=1772000000.5, updated=None, **more):
    ident = uid()
    return {"id": ident, "conversation_id": ident, "title": title, "create_time": at, "update_time": updated or at + 60,
            "current_node": tree.last, "mapping": tree.nodes, "default_model_slug": "x", "conversation_template_id": None, **more}


def gp_plain(title, at=1772000000.5, words="", turns=2, **more):
    t = Tree()
    for i in range(turns):
        t.say("assistant" if i % 2 else "user", seen(words), at + i)
    return gp_chat(title, t, at, **more)


def mark(kind, *parts):
    return chr(0xE200) + kind + "".join(chr(0xE202) + p for p in parts) + chr(0xE201)


def gp_rich():
    """An older chat with everything in it."""
    t = Tree(modern=False, at=1650000000.0)
    t.say("system", hide(), metadata={"is_visually_hidden_from_conversation": True})
    t.say("user", {"content_type": "user_editable_context", "user_profile": "ABOUT-ME accountant", "user_instructions": "ANSWER formal Arabic"},
          metadata={"is_visually_hidden_from_conversation": True})
    t.say("user", {"content_type": "multimodal_text", "parts": [
        {"content_type": "image_asset_pointer", "asset_pointer": "file-service://file-PICTURE0001"},
        {"content_type": "audio_transcription", "text": seen("spoken")}, seen("typed")]},
        metadata={"attachments": [{"id": "file-DOCUMENT001", "name": "عرض السعر.pdf", "mime_type": "application/pdf"},
                                  {"id": "file-NOTTHERE001", "name": "lost.docx"}]})
    t.say("assistant", {"content_type": "thoughts", "thoughts": [{"summary": hide(), "content": hide()}]})
    t.say("assistant", {"content_type": "code", "language": "unknown", "text": hide("search()")}, recipient="web")
    t.say("tool", {"content_type": "tether_browsing_display", "result": hide()})
    t.say("assistant", seen("according to ") + mark("cite", "turn0search1") + " " + mark("entity", '["city","LISBON-NAME",null]') + "\u30103†source\u3011 citeturn0search2")
    t.say("assistant", {"content_type": "text", "parts": [json.dumps({"name": "Offer", "type": "document", "content": "START " + seen("canvas") + " SWAPME"})]},
          recipient="canmore.create_textdoc")
    t.say("assistant", {"content_type": "text", "parts": [json.dumps({"updates": [{"pattern": "SWAPME", "replacement": seen("swapped")}]})]},
          recipient="canmore.update_textdoc")
    t.say("assistant", {"content_type": "text", "parts": [""]})
    t.say("assistant", ':::writing{variant="document" id="1"}\n' + seen("written") + "\n:::")
    return gp_chat("عرض السعر", t, 1650000000.0)


def gp_branches(current=True):
    t = Tree()
    top = t.last
    t.say("user", hide("first"), 1772100000)
    t.say("assistant", hide("first answer"), 1772100001)
    t.last = top
    t.say("user", seen("second"), 1772100002)
    t.say("assistant", seen("second answer"), 1772100003)
    out = gp_chat("Edited", t, 1772100000)
    if not current:
        out["current_node"] = "gone"
    return out


def gp_copy(chat):
    """What a merge of two accounts leaves: the same messages under a new id and date."""
    ident = uid()
    return {**chat, "id": ident, "conversation_id": ident, "create_time": 1790000000.0, "update_time": 1790000000.0}


def gp_odd():
    """Nulls where there should be something."""
    t = Tree()
    t.add({"author": {"role": "user"}, "create_time": None, "content": {"content_type": "text", "parts": [seen("no time"), None]}, "metadata": None})
    t.add({"author": {"role": "assistant"}, "create_time": None, "content": None, "metadata": {}})
    t.add({"author": {"role": "assistant"}, "create_time": None, "content": {"content_type": "new_kind", "text": seen("a kind not known yet")}})
    out = gp_chat(None, t)
    out["create_time"], out["update_time"] = None, None
    return out


def chatgpt_chats():
    plain = gp_plain("Copied later")
    return [gp_rich(), gp_branches(), gp_branches(current=False), gp_odd(), plain, gp_copy(plain),
            gp_plain("Launch plan", conversation_template_id="g-p-0001"), gp_plain("Launch budget", gizmo_id="g-p-0001", conversation_template_id=None),
            gp_plain("Asked my GPT", gizmo_id="g-abc123"), gp_chat("Empty", Tree()),
            *[gp_plain(f"Talk {i}", 1767000000 + i * 2_000_000) for i in range(12)]]


FILES = {"file-DOCUMENT001-offer.pdf": b"%PDF-1.7 a document", "file-PICTURE0001-photo.png": b"\x89PNG a picture",
         "chat.html": "<html>" + hide() + "</html>", "message_feedback.json": [], "user.json": {"id": "user-1", "email": hide(), "chatgpt_plus_user": True}}


def chatgpt_single():
    return {"conversations.json": chatgpt_chats(), **FILES, "shared_conversations.json": [{"id": "1", "conversation_id": "2", "title": "t"}],
            "group_chats.json": {"chats": [{"name": "g", "members": [], "messages": []}]}}


def chatgpt_shards(size=6):
    chats = chatgpt_chats()
    out = {f"conversations-{i // size:03d}.json": chats[i:i + size] for i in range(0, len(chats), size)}
    return {**out, "0a1b.dat": b"%PDF-1.7 no name", "file_0000000011112222.dat": b"%PDF-1.7 mapped",
            "conversation_asset_file_names.json": {"file_0000000011112222.dat": "خطة.pdf"}, "export_manifest.json": {"logical_files": {}, "export_files": []},
            "library_files.json": [{"file_id": "file_x", "file_name": "x.pdf"}]}


def chatgpt_portal():
    """Zips in a zip, as the Privacy Portal sends them."""
    inner = zipped(chatgpt_shards())
    files = zipped({"personal/files/file-DOCUMENT001-offer.pdf": b"%PDF-1.7 a document"})
    return {"report.html": "<html></html>", "User Online Activity/Conversations__abc-chatgpt-0001.zip": inner,
            "User Online Activity/Files__abc-files-0001.zip": files, "User Online Activity/Ads__abc.zip": zipped({"ads.json": []})}
