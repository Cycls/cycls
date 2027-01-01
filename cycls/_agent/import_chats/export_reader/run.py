"""One import's reading: the job as JSON on stdin, what it found on stdout, a JSON line each.

    {"of": 152}                      how many chats there are, before the first
    {"chat": {...}}                  one to save
    {"left": "already_here"}         one that needs nothing, and why
    {"skipped": "its name"}          one that can't be read
    {"end": {...}}                   the files, and what an export holds that has no place here
    {"problem": {"code": ...}}       nothing was brought: the client says what to do
"""
import json, os, re, sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import chatgpt, claude, files
from .files import CutOff, Problem, Skipped
from .model import Paper, clean, file_name, title_of

MEMORY = 600 << 20
INLINE = 20_000             # characters of a sent file's text its message carries; a longer one is a file of its own
TEXT_MAX = 400_000          # characters of one message
CHAT_MAX = 8_000_000        # characters of one chat, everything in it: the server holds a few at once
COPY_MAX, COPIES = 200 << 20, 4 << 30   # one file, and all of them: a zip can claim any size
NAMES = {"claude": "Claude", "chatgpt": "ChatGPT"}
PLAIN = {"md", "txt", "csv", "tsv", "json", "html", "htm", "css", "js", "jsx", "ts", "tsx", "py", "sql", "xml", "yaml", "yml", "svg", "mmd", "sh"}
WORDS = {"en": {"projects": "Projects", "files": "Other files", "artifacts": "Artifacts", "work": "Working files", "memory": "Memory", "rules": "Custom instructions",
                "links": "Artifact links", "about": "Instructions", "knew": "What Claude remembered", "picture": "picture",
                "gone": "not moved", "save": "Claude's export has the links of these, not their content. Save the ones you need before you close your account."},
         "ar": {"projects": "المشاريع", "files": "ملفات أخرى", "artifacts": "المستندات", "work": "ملفات العمل", "memory": "الذاكرة", "rules": "التعليمات المخصصة",
                "links": "روابط المستندات", "about": "التعليمات", "knew": "ما تذكّره Claude", "picture": "صورة",
                "gone": "لم يُنقل", "save": "في ملف التصدير روابط هذه المستندات فقط دون محتواها. احفظ ما تحتاجه منها قبل إغلاق حسابك."}}


def say(**row):
    sys.stdout.buffer.write(json.dumps(row, ensure_ascii=False).encode("utf-8", "replace") + b"\n")
    sys.stdout.buffer.flush()


def _new(path):
    """A file made here, never one there already nor through a link."""
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644), "wb")


class Folder:
    """Where the files go. One already there is never written over: the same bytes are the same file, others get a new name.
    Nothing goes through a link or out of `root`: the person's own commands can leave a link in their folder."""
    def __init__(self, root):
        self.root, self.count, self.bytes, self.left = Path(root).resolve(), 0, 0, 0

    def _inside(self, folder):
        if folder.resolve() != folder or not folder.is_relative_to(self.root): raise OSError("a link on the way")

    def _place(self, folder, name, same):
        stem, dot, ext = name.rpartition(".")
        if not dot: stem, ext = name, ""
        for n in range(1, 1000):
            rel = f"{folder}/{name if n == 1 else f'{stem} ({n}){dot}{ext}'}"
            path = self.root / rel
            self._inside(path.parent)
            if not os.path.lexists(path):
                path.parent.mkdir(parents=True, exist_ok=True)
                self._inside(path.parent)   # and once made: a link put there meanwhile
                return rel, path, False
            if not path.is_symlink() and path.is_file() and same(path): return rel, path, True
        raise OSError("too many files of one name")

    def write(self, folder, name, text):
        """Its path, or "" when it can't be written there."""
        data = text.encode("utf-8", "replace")
        try:
            rel, path, there = self._place(folder, name, lambda p: p.stat().st_size == len(data) and p.read_bytes() == data)
            if not there:
                with _new(path) as f: f.write(data)
        except OSError:
            self.left += 1
            return ""
        self.count += 1
        return rel

    def copy(self, folder, name, member):
        """The path of a file of the export, or "" when it is too large to bring."""
        if member.size > COPY_MAX or self.bytes + member.size > COPIES:
            self.left += 1
            return ""
        def same(p):
            if p.stat().st_size != member.size: return False
            with member.open() as a, open(p, "rb") as b:
                while True:
                    x, y = a.read(files.CHUNK), b.read(files.CHUNK)
                    if x != y: return False
                    if not x: return True
        try:
            rel, path, there = self._place(folder, name, same)
            if not there:
                part = path.with_name(f".{path.name}.part")
                try:
                    with member.open() as src, _new(part) as dst:
                        room = COPY_MAX
                        while chunk := src.read(files.CHUNK):
                            room -= len(chunk)
                            if room < 0: raise OSError("larger than it said")
                            dst.write(chunk)
                    part.replace(path)
                finally:
                    part.unlink(missing_ok=True)
        except files.DAMAGED:
            self.left += 1
            return ""
        self.count += 1
        self.bytes += member.size
        return rel


class Reader:
    def __init__(self, job):
        self.known, self.with_files = job.get("known") or {}, bool(job.get("files"))
        self.words, self.folder = WORDS.get(job.get("lang"), WORDS["en"]), Folder(job["root"])
        self.now = datetime.now(timezone.utc)
        self.members, self.zips = files.members(job["paths"], Path(job["scratch"]))
        names = {}
        for m in sorted(self.members, key=lambda m: m.upload):   # the lists of names before the files they name
            files.classify(m, names)
            if m.kind == "chatgpt_names": names.update(chatgpt.names(m.data))
        self.assets = {m.code: m for m in self.of("document", "picture", "sound")}
        self.used, self.marks, self.rules = set(), set(), (self.now.replace(year=1970), "")
        self.projects = self.trouble = 0
        self.gone, self.remembered, self.notes = Counter(), "", {}

    def of(self, *kinds):
        return [m for m in self.members if m.kind in kinds]

    # ---- May it start ----

    def check(self):
        chats, lists = self.of("claude", "chatgpt"), self.of("claude_manifest")
        if not chats and lists and len(self.members) == len(lists):
            raise Problem("only_a_list", lists[0].zip)
        if not chats:
            raise Problem("no_chats", missing=self.missing()[:20])
        people = set().union(*(m.people for m in chats), *(claude.people(m.data) for m in self.of("claude_users")))
        if len(people) > 1:   # a company's: everyone's chats would land in one person's list
            raise Problem("company", people=len(people))
        return sum(m.chats for m in chats)

    def missing(self):
        """The zips Claude's list names and nobody uploaded. A browser renames a second copy: 'x (1).zip'."""
        def plain(name):
            return re.sub(r"\s*\(\d+\)(?=\.zip$)", "", str(name).rsplit("/", 1)[-1].lower())
        have = {re.sub(r"^[0-9a-f]{8}-", "", plain(z)) for z in self.zips} | {plain(z) for z in self.zips}
        rows = [row for m in self.of("claude_manifest") for d in (m.data if isinstance(m.data, list) else [m.data]) for row in d.get("data_files") or []]
        return [n for row in rows if (n := str(row.get("filename") or "")).lower().endswith(".zip") and plain(n) not in have]

    # ---- The chats ----

    def chats(self):
        for m in sorted(self.of("claude", "chatgpt"), key=lambda m: (m.zip, m.path)):
            try:
                with m.open() as f:
                    for value in files.items(f):
                        self.one(value, m.kind)
            except (CutOff, *files.DAMAGED):
                self.trouble += 1   # what came before that place was brought

    def one(self, value, kind):
        if isinstance(value, Skipped):
            named = re.search(r'"(?:name|title)"\s*:\s*"((?:[^"\\]|\\.){1,150})"', value.start)
            return say(skipped=json.loads(f'"{named.group(1)}"') if named else "")
        try:
            chat, rules = (claude.chat(value), "") if kind == "claude" else chatgpt.chat(value)
            if rules and (at := chat.updated or self.rules[0]) >= self.rules[0]: self.rules = (at, rules)
            row = self.row(chat)
        except (MemoryError, AttributeError, KeyError, TypeError, ValueError, IndexError):
            named = title_of(value.get("title") or value.get("name")) if isinstance(value, dict) else ""
            return say(skipped=named)
        say(**({"left": row} if isinstance(row, str) else {"chat": row}))

    def row(self, chat):
        """The chat as the server saves it, or why it needs nothing."""
        if not chat.messages: return "empty"
        if chat.mark and chat.mark in self.marks and self.known.get(chat.id) is None: return "copies"
        self.marks.add(chat.mark)
        times = [m.at for m in chat.messages if m.at]
        updated = min(chat.updated or max(times, default=None) or chat.created or self.now, self.now)
        created = min(chat.created or min(times, default=updated), min(times, default=updated), updated)
        if was := self.known.get(chat.id):   # [why it stays as it is, the date it had, with its files]
            if was[0]: return was[0]
            if was[1] >= updated.isoformat() and (was[2] or not self.with_files): return "already_here"
        first = next((m.text for m in chat.messages if m.mine and m.text), "")
        title = chat.title or title_of(first.split("\n", 1)[0])
        row = {"id": chat.id, "source": chat.source, "title": title, "created": created.isoformat(), "updated": updated.isoformat(),
               "messages": []}
        name, size = file_name(title, 60) if title else chat.id, 0
        folder = f"{NAMES[chat.source]}/{name}"
        for m in chat.messages:
            sent, made, text = [], [], m.text if len(m.text) <= TEXT_MAX else m.text[:TEXT_MAX] + "\n[…]"
            for p in m.files:
                if m.mine: sent.append(self.sent(p, folder))
                else: text = self.made(p, folder, made, text)
            row["messages"].append({"mine": m.mine, "text": text, "at": m.at.isoformat() if m.at else "", "sent": sent, "made": made})
            size += len(text) + sum(len(f["text"]) for f in sent)
            if self.with_files: self.gone.update("sent_text" if f["text"] else "sent_gone" for f in sent if not f["path"])
        if size > CHAT_MAX: raise ValueError("too large")
        for p in chat.work if self.with_files else ():
            self.folder.write(f"{NAMES[chat.source]}/{self.words['work']}/{name}", self.text_file(p), p.text)
        self.known[chat.id] = ["", updated.isoformat(), self.with_files]   # the same chat again, in another file of the export
        return row

    def bring(self, p, folder):
        """(the name, the path) of a chat's file that the export holds, or (its name, "")."""
        member = self.assets.get(p.asset) if p.asset else None
        name = file_name(p.name or (member.real if member else "") or f"{self.words['picture']}.png")
        if member: self.used.add(member.code)
        if not member or not self.with_files or member.kind == "sound": return name, ""
        if "." not in name: name += f".{member.real.rpartition('.')[2]}"
        path = self.folder.copy(folder, name, member)
        return path.rsplit("/", 1)[-1] or name, path

    def text_file(self, p):
        """What a file whose words alone are known is called: a PDF's text is no PDF."""
        name = file_name(p.name)
        ext = name.rpartition(".")[2].lower() if "." in name else ""
        return name if ext in PLAIN else f"{name}.{p.ext or ('txt' if ext else 'md')}"

    def sent(self, p, folder):
        name, path = self.bring(p, folder)
        if not path and self.with_files and len(p.text) > INLINE and (path := self.folder.write(folder, self.text_file(p), p.text)):
            return {"name": path.rsplit("/", 1)[-1], "path": path, "text": ""}
        return {"name": name, "path": path, "text": "" if path else p.text[:TEXT_MAX]}

    def made(self, p, folder, made, text):
        """A document the assistant made: a file with its card, or its words in the message when files stay out."""
        if p.text and self.with_files and (path := self.folder.write(folder, self.text_file(p), p.text)):
            made.append(path)
        elif p.text:
            fence = "" if self.text_file(p).endswith((".md", ".txt")) else "`" * max(3, 1 + max(map(len, re.findall("`+", p.text)), default=0))
            text = f"{text}\n\n**{p.name}**\n\n{fence}\n{p.text[:TEXT_MAX]}\n{fence}".strip()
        else:
            name, path = self.bring(p, folder)
            if path: made.append(path)
            else:
                text = f"{text}\n\n[{name}: {self.words['gone']}]".strip()
                if self.with_files: self.gone["made_gone"] += 1
        return text

    # ---- What is in no chat ----

    def memory(self):
        """What Claude remembered: in general, which the window offers for the person's own memory, and by project."""
        general = []
        for m in self.of("claude_memory"):
            text, by_project = claude.memory(m.data)
            general.append(text)
            self.notes.update(by_project)
        self.remembered = "\n\n".join(filter(None, general))

    def rest(self):
        """Projects, memory, instructions and loose files, each a file in the service's folder."""
        w, claudes, notes = self.words, NAMES["claude"], self.notes
        for m in self.of("claude_project"):
            for pid, name, about, rules, docs in claude.projects(m.data):
                folder = f"{claudes}/{w['projects']}/{file_name(name, 60)}"
                body = [*([about] if about else []), *([f"## {w['about']}", rules] if rules else []), *([f"## {w['knew']}", notes[pid]] if pid in notes else [])]
                if body: self.folder.write(folder, f"{w['about']}.md", "\n\n".join([f"# {name}", *body]) + "\n")
                for d in docs: self.folder.write(folder, self.text_file(d), d.text)
                self.projects += 1
        if self.remembered:
            self.folder.write(claudes, f"{w['memory']}.md", f"# {w['knew']}\n\n{self.remembered}\n")
        if self.rules[1]:
            self.folder.write(NAMES["chatgpt"], f"{w['rules']}.md", f"# {w['rules']}\n\n{self.rules[1]}\n")
        self.artifacts()
        for code, m in self.assets.items():
            if code not in self.used and m.kind != "sound":
                service = NAMES[next((c.kind for c in self.of("claude", "chatgpt") if c.zip == m.zip), "chatgpt")]
                self.folder.copy(f"{service}/{w['files']}", file_name(m.real), m)

    def artifacts(self):
        """Claude's newer artifacts, each at its last version, and a page of links to those the export only names."""
        w, found = self.words, {}
        for m in self.of("claude_artifact"):
            about, versions = found.setdefault(files.artifact_of(m), ({}, []))
            if m.name == "artifact.json" and isinstance(m.data, dict): about.update(m.data)
            elif "/versions/" in m.path: versions.append(m)
        for key, (about, versions) in found.items():
            if not versions: continue
            versions.sort(key=lambda m: [int(x) if x.isdigit() else 0 for x in re.split(r"(\d+)", m.name)])
            wanted = str(about.get("current_version") or about.get("latest_version") or about.get("version") or "")
            last = next((m for m in versions if wanted and m.name.rsplit(".", 1)[0] == wanted), versions[-1])
            self.folder.copy(f"{NAMES['claude']}/{w['artifacts']}", f"{file_name(str(about.get('title') or about.get('name') or key))}.{last.ext or 'html'}", last)
        if rows := [a for m in self.of("claude_artifact_list") for a in claude.artifacts(m.data)]:
            self.gone["links"] = len(rows)
            lines = [f"- [{(title_of(a.get('title')) or '…').translate({91: ' ', 93: ' '})}]({str(a['link']).split()[0]}) · {str(a.get('last_used_on') or a.get('created_at') or '')[:10]}" for a in rows]
            self.folder.write(NAMES["claude"], f"{w['links']}.md", "\n".join([f"# {w['links']}", "", w["save"], "", *lines, ""]))

    def end(self):
        groups = sum(len(m.data.get("chats") or []) if isinstance(m.data, dict) else len(m.data or []) for m in self.of("group_chats"))
        out = {"services": sorted({m.kind for m in self.of("claude", "chatgpt")}), "files": self.folder.count, "projects": self.projects, "missing": self.missing()[:20], "unreadable_files": self.trouble,
               "group_chats": groups, "design_chats": len(self.of("design_chat")), "recordings": len(self.of("sound")) if self.with_files else 0,
               "large_files": self.folder.left, "memory": self.remembered[:TEXT_MAX], **self.gone}
        return {k: v for k, v in out.items() if v}


def main():
    job = json.loads(sys.stdin.buffer.read())
    try:   # a mistake here ends this import, not the server's other chats, and it never works before them
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
        os.nice(10)
    except (ImportError, ValueError, OSError):
        pass
    try:
        reader = Reader(job)
        say(of=reader.check())
        reader.chats()
        reader.memory()
        if reader.with_files: reader.rest()
        say(end=reader.end())
    except Problem as e:
        say(problem=e.facts)
    except Exception as e:   # its type and place: what it says may quote the person's chats
        at = e.__traceback__
        while at.tb_next: at = at.tb_next
        say(problem={"code": "failed", "why": f"{type(e).__name__} at {Path(at.tb_frame.f_code.co_filename).name}:{at.tb_lineno}"})
