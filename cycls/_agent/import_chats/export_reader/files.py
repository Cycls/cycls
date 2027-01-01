"""An export's files, without unpacking them.

An export can be several GB and its server has 2 for everyone on it, so nothing here loads a whole file: a zip member is
read as a stream and its chats are handed over one at a time. Files are recognised by what is in them, because both
services rename and split theirs.
"""
import codecs, hashlib, json, re, shutil, sys, zipfile, zlib
from dataclasses import dataclass, field
from pathlib import Path

from .model import PICTURES

CHUNK = 1 << 20
MAX_ITEM = 80 << 20       # one chat, as JSON; a larger one is skipped and named
MAX_SMALL = 24 << 20      # a JSON file that is read whole (projects, memory, the lists)
MAX_NESTED = 600 << 20    # a zip inside a zip
MAX_ZIPS = 20             # zips inside zips, in all
MAX_UNPACKED = 8 << 30    # every file of the export as its zips say they unpack, and no zip unpacks more than it says
MAX_DEPTH = 3
DAMAGED = (zipfile.BadZipFile, zlib.error, EOFError, OSError)

DOCUMENTS = {"pdf", "doc", "docx", "xls", "xlsx", "csv", "ppt", "pptx", "txt", "md", "rtf", "odt", "ods",
             "odp", "epub", "html", "htm", "xml", "tsv", "py", "js", "ts", "sql", "ipynb", "tex"}
SOUNDS = {"wav", "mp3", "m4a", "ogg", "opus", "webm", "mp4", "mov", "aac", "flac"}
# The services' own pages and lists: nothing of the person's work is only in them.
OWN = {"chat.html", "index.html", "report.html", "message_feedback.json", "user_settings.json", "ads.json",
       "login_history.json", "billing.json", "payments.json", "time_spent.json", "routine_runs.json", "sectioned_conversations.json"}


class Problem(Exception):
    """The import can't start as it is. `code` is the client's to put in words."""
    def __init__(self, code, file="", **more):
        super().__init__(code)
        self.facts = {"code": code, **({"file": file} if file else {}), **more}


@dataclass
class Member:
    """One file of an export, wherever it is: loose, in a zip, or in a zip inside a zip."""
    zip: str              # the uploaded file it is in, as the person knows it
    path: str             # its path inside
    size: int
    open: object
    kind: str = ""        # what classify() made of it
    chats: int = 0        # chats counted in it, without the JSON parser
    people: set = field(default_factory=set)   # Claude: the accounts its chats are of
    data: object = None   # a small file's JSON
    real: str = ""        # an upload's own name: the export may call it file-abc.dat

    @property
    def name(self):
        return self.path.replace("\\", "/").rsplit("/", 1)[-1]

    @property
    def ext(self):
        return self.name.rpartition(".")[2].lower() if "." in self.name else ""

    @property
    def upload(self):
        """Something the person sent, not a list of the export's own. It can be a .json file too."""
        return self.ext != "json" or bool(_UPLOAD.match(self.name.lower()))

    @property
    def code(self):
        """What the chats call an upload by."""
        found = re.match(r"file[-_][0-9A-Za-z]+", self.name)
        return found.group() if found else self.name.rsplit(".", 1)[0]


# ---- Files, zips, and zips inside zips ----

def members(paths, scratch):
    """(every file inside `paths`, the names of the zips). Problem when one can't be read."""
    found, zips, room = [], [], {"zips": MAX_ZIPS, "bytes": MAX_UNPACKED}
    for p in map(Path, paths):
        with open(p, "rb") as f:
            head = f.read(4)
        ext = p.suffix.lower().lstrip(".")
        if ext == "zip" or (head[:2] == b"PK" and ext not in DOCUMENTS):   # a Word file is a zip too
            _zip(p, p.name, p.name, found, zips, scratch, 1, room)
        else:
            found.append(Member(p.name, p.name, p.stat().st_size, lambda p=p: open(p, "rb")))
    return found, zips


def _zip(path, name, top, found, zips, scratch, depth, room):
    zips.append(name)
    try:
        z = zipfile.ZipFile(path)
    except DAMAGED:
        raise Problem("damaged", top)
    for info in z.infolist():
        inner = info.filename.replace("\\", "/")
        base = inner.rsplit("/", 1)[-1]
        if info.is_dir() or not base or base.startswith("._") or "__MACOSX/" in inner or base in (".DS_Store", "Thumbs.db"):
            continue
        if info.flag_bits & 1:
            raise Problem("password", top)
        room["bytes"] -= info.file_size
        if room["bytes"] < 0:   # a zip that claims more than any export: reading it is all the work
            raise Problem("too_large", top)
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            raise Problem("damaged", top)
        if base.lower().endswith(".zip"):
            room["zips"] -= 1
            if depth >= MAX_DEPTH or info.file_size > MAX_NESTED or room["zips"] < 0:
                raise Problem("nested", top, inside=base)
            # copied out once: reading it needs to jump around in it
            out = scratch / f"{hashlib.sha1(f'{top}|{inner}|{depth}'.encode('utf-8', 'replace')).hexdigest()[:16]}.zip"
            scratch.mkdir(parents=True, exist_ok=True)
            try:
                with z.open(info) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst, CHUNK)
            except DAMAGED:
                raise Problem("damaged", top)
            _zip(out, base, top, found, zips, scratch, depth + 1, room)
            continue
        found.append(Member(top, inner, info.file_size, lambda z=z, info=info: z.open(info)))


# ---- What a file is ----

_CHATGPT = re.compile(rb'"current_node"\s*:')
_MAPPING = re.compile(rb'"mapping"\s*:')
_CLAUDE = re.compile(rb'"chat_messages"\s*:')
_ACCOUNT = re.compile(rb'"account"\s*:\s*\{\s*"uuid"\s*:\s*"([^"\\]{1,64})"')
_UPLOAD = re.compile(r"file[-_][0-9a-z]{8,}")          # how ChatGPT names an uploaded file
_ARTIFACT = re.compile(r"(?:^|/)artifacts/([^/]+)/")   # Claude's newer artifacts, each in a folder
_TAIL = 256


def _scan(member):
    """Counts the chats of a JSON file by their keys, without parsing it: what the progress bar runs to, and the second
    count that shows whether one was dropped. Text inside a chat can't match: its quotes are escaped."""
    counts, people, carry = {"node": 0, "map": 0, "claude": 0}, set(), b""
    with member.open() as f:
        while chunk := f.read(CHUNK):
            data, edge = carry + chunk, len(carry)
            for key, rx in (("node", _CHATGPT), ("map", _MAPPING), ("claude", _CLAUDE)):
                counts[key] += sum(m.end() > edge for m in rx.finditer(data))
            people.update(m.group(1).decode("ascii", "replace") for m in _ACCOUNT.finditer(data))
            carry = data[-_TAIL:]
    return max(counts["node"], counts["map"]), counts["claude"], people


def _sniff(member):
    """The type of a file that came without one, by how it starts."""
    try:
        with member.open() as f:
            head = f.read(16)
    except DAMAGED:
        return ""
    if head[:4] == b"RIFF":
        return "webp" if head[8:12] == b"WEBP" else "wav"
    return next((ext for start, ext in ((b"%PDF", "pdf"), (b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif"),
                                        (b"OggS", "ogg"), (b"ID3", "mp3")) if head.startswith(start)), "")


def _real(member, names):
    """The name an upload had, always with an extension."""
    name = names.get(member.code) or (member.name[len(member.code):].lstrip("-_ ") if member.name.startswith("file") else "")
    name = (name or member.name).replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, ext = name.rpartition(".")
    if dot and stem and ext.lower() != "dat":
        return name
    if dot and not stem:   # only ".png" is left of file-abc.png
        return member.code + name
    return f"{stem or name}.{_sniff(member) or 'dat'}"


def classify(member, names):
    """Sets the member's kind, its chat count and, for a small file, its JSON. `names`: {code: an upload's real name}."""
    name = member.name.lower()
    if name in OWN or name.startswith("telemetry"):
        member.kind = "own"
    elif member.ext != "json" and _ARTIFACT.search(member.path):
        member.kind = "claude_artifact"
    elif member.upload:
        member.real = _real(member, names)
        ext = member.real.rpartition(".")[2].lower()
        member.kind = "picture" if ext in PICTURES else "sound" if ext in SOUNDS else "document"
    else:
        try:
            chatgpt, claude, people = _scan(member)
            if claude or chatgpt:
                member.kind, member.chats, member.people = ("claude", claude, people) if claude >= chatgpt else ("chatgpt", chatgpt, set())
            elif member.size > MAX_SMALL:
                member.kind = "unknown"
            else:
                with member.open() as f:
                    member.data = json.loads(f.read().decode("utf-8-sig", "replace"))
                member.kind = _shape(name, member.path.lower(), member.data)
        except (*DAMAGED, ValueError, RecursionError):
            raise Problem("damaged", member.zip)
    return member


def artifact_of(member):
    found = _ARTIFACT.search(member.path)
    return found.group(1) if found else ""


def _shape(name, path, data):
    first = data[0] if isinstance(data, list) and data else data
    keys = set(first) if isinstance(first, dict) else set()
    if "data_files" in keys:
        return "claude_manifest"
    if keys & {"logical_files", "export_files"}:
        return "own"
    if keys & {"conversations_memory", "memory_files", "project_memories"}:
        return "claude_memory"
    if "prompt_template" in keys or keys >= {"docs", "name"}:
        return "claude_project"
    if keys & {"email_address", "full_name"} and "uuid" in keys:
        return "claude_users"
    if "design_chats/" in path or keys >= {"messages", "project"}:
        return "design_chat"
    if isinstance(first, dict) and isinstance(first.get("artifacts"), list):
        return "claude_artifact_list"
    if name == "artifact.json" or "/artifacts/" in f"/{path}":
        return "claude_artifact"
    if name in ("conversation_asset_file_names.json", "library_files.json") or keys >= {"file_id", "file_name"}:
        return "chatgpt_names"
    if name == "group_chats.json":
        return "group_chats"
    return "own"


# ---- One chat at a time ----

class Skipped:
    """Stands where a chat could not be read. `start`: how it begins, for its name."""
    def __init__(self, start=""):
        self.start = start


class CutOff(Exception):
    """The file ends in the middle of a chat."""


_SPACE = re.compile(r"[\s,]*")
_MARK = re.compile(r'\\.|["{}\[\]]', re.S)


def items(stream):
    """Each object of a JSON list, or Skipped for one too large. A file holding one object gives that object."""
    decode = codecs.getincrementaldecoder("utf-8")("replace")
    state = {"buf": "", "pos": 0, "end": False}   # buf[pos:] is unread

    def more(step=CHUNK):
        if state["end"]:
            return False
        try:
            chunk = stream.read(step)
        except DAMAGED as e:
            raise CutOff(str(e)) from e
        state["end"] = not chunk
        state["buf"], state["pos"] = state["buf"][state["pos"]:] + decode.decode(chunk, not chunk), 0
        return True

    def skip_space():
        while True:
            state["pos"] = _SPACE.match(state["buf"], state["pos"]).end()
            if state["pos"] < len(state["buf"]) or not more():
                return state["pos"] < len(state["buf"])

    parse = json.JSONDecoder().raw_decode
    more()
    state["buf"] = state["buf"].lstrip("\ufeff")
    if not skip_space():
        return
    single = state["buf"][state["pos"]] != "["
    state["pos"] += not single
    while True:
        if not skip_space():
            if single:
                return
            raise CutOff("the list has no end")
        if state["buf"][state["pos"]] == "]" and not single:
            return
        step = CHUNK
        while True:
            try:
                value, state["pos"] = parse(state["buf"], state["pos"])
                break
            except (MemoryError, RecursionError):
                value = _over(state, more)
                break
            except ValueError:
                # letters outside Latin take two or four bytes each in memory
                if len(state["buf"]) - state["pos"] > MAX_ITEM or sys.getsizeof(state["buf"]) > 2.5 * MAX_ITEM:
                    value = _over(state, more)
                    break
                if state["end"]:
                    raise CutOff("the file ends in the middle of a chat") from None
                more(step)
                step = min(step * 2, CHUNK * 16)
        yield value
        value = None   # the next chat is read without this one beside it
        if single:
            return


def _over(state, more):
    """Goes past one object without parsing it, holding only a little of it."""
    head, depth, quoted, first = state["buf"][state["pos"]:state["pos"] + 4000], 0, False, True
    while True:
        text = state["buf"]
        # a backslash at the very end escapes a letter that is not here yet
        stop = len(text) - (len(text) - len(text.rstrip("\\"))) % 2 if not state["end"] else len(text)
        for m in _MARK.finditer(text, state["pos"], stop):
            c = m.group()
            if c == '"':
                quoted = not quoted
            elif quoted or len(c) > 1:
                continue
            elif c in "{[":
                depth += 1
                first = False
            else:
                depth -= 1
                if depth == 0 and not first:
                    state["pos"] = m.end()
                    return Skipped(head)
        state["pos"] = stop
        if not more():
            raise CutOff("the file ends in the middle of a chat")
