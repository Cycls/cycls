"""A chat as both services' readers hand it over, and the cleaning its text needs."""
import hashlib, re
from dataclasses import dataclass, field
from datetime import datetime, timezone

PICTURES = {"png", "jpg", "jpeg", "webp", "gif", "heic", "heif", "bmp", "svg", "avif"}


@dataclass
class Paper:
    """A file of a chat: one the person sent, or one the assistant made. Its text, or where the export has it, or neither."""
    name: str
    text: str = ""
    ext: str = ""       # when the name has none
    asset: str = ""     # what the export calls it


@dataclass
class Message:
    mine: bool
    text: str
    at: datetime | None = None
    id: str = ""
    files: list = field(default_factory=list)


@dataclass
class Chat:
    source: str
    key: str
    title: str = ""
    created: datetime | None = None
    updated: datetime | None = None
    messages: list = field(default_factory=list)
    work: list = field(default_factory=list)   # Paper: what the assistant wrote for itself and never handed over

    @property
    def id(self):
        """The chat's id here, made from the service's own: the same chat brought twice is the same chat."""
        plain = re.fullmatch(r"[A-Za-z0-9_-]{1,80}", self.key)
        key = self.key or "|".join(f"{m.at}{m.text}" for m in self.messages[:3])
        return f"{self.source}-{key if plain else hashlib.sha256(key.encode('utf-8', 'replace')).hexdigest()[:32]}"

    @property
    def mark(self):
        """The same messages give the same mark: the copy an account merge leaves under another id."""
        ids = [m.id for m in self.messages]
        return "|".join(ids) if all(ids) else ""


def when(value):
    """A date from either service: seconds, milliseconds, or ISO text of any precision."""
    if isinstance(value, bool) or value in (None, "", 0):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc)
        text = str(value).strip().replace("Z", "+00:00")
        if re.fullmatch(r"\d+(\.\d+)?", text):
            return when(float(text))
        text = re.sub(r"(\.\d{6})\d+", r"\1", text)   # nine digits of a second
        text = re.sub(r"\.(\d{1,5})(?=\D|$)", lambda m: "." + m.group(1).ljust(6, "0"), text)
        out = datetime.fromisoformat(text)
        return out.astimezone(timezone.utc) if out.tzinfo else out.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


_CONTROL = re.compile("[" + "".join(chr(c) for c in range(32) if c not in (9, 10)) + chr(0x7F) + "]")
_PICTURE = re.compile(r"data:[\w.+-]+/[\w.+-]+;base64,[A-Za-z0-9+/=\s]{200,}")


def clean(text):
    """Text a request can carry: no control characters, no half of a letter's pair, no picture written as letters."""
    text = _CONTROL.sub("", str(text).replace("\r\n", "\n").replace("\r", "\n")).encode("utf-8", "replace").decode()
    return _PICTURE.sub("[picture]", text) if "base64," in text else text


def title_of(text):
    line = " ".join(clean(text or "").split())
    return (line[:117] + "...") if len(line) > 120 else line


def file_name(text, limit=80):
    """A name any system takes, Arabic kept."""
    text = " ".join(re.sub(r'[\\/:*?"<>|#%]+', " ", clean(text)).split()).strip(". ")
    stem, dot, ext = text.rpartition(".")
    if dot and 0 < len(ext) <= 5 and stem:
        return stem[:limit].rstrip(". ") + "." + ext
    return text[:limit].rstrip(". ") or "file"
