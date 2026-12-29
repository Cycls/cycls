"""Credentials, encrypted at rest. A user's own live at {org}/.secrets/{user}
and follow the user into every workspace; a workspace's shared ones live at
{workspace.root}/.connectors. Both are masked in the bash sandbox and rejected
by the path guards, like .db. A record that cannot be decrypted, because
CYCLS_SECRET_KEY rotated or is missing, reads as absent: re-auth, never a crash.
Beside a connector's sign-in, under _notes/{connector}/, its short-lived notes.
"""
import base64, hashlib, json, os, re, time
from cryptography.fernet import Fernet, InvalidToken
from cycls._app.db import DB, Conflict, workspace
from .logs import log

USER, SHARED = ".secrets", ".connectors"


def key():
    k = os.environ.get("CYCLS_SECRET_KEY")
    if not k:
        raise RuntimeError("CYCLS_SECRET_KEY is required to store credentials")
    return k.encode()


def _fernet():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key()).digest()))


def _db(ws, shared):
    if shared:
        return DB(workspace(ws.subject.partition(":")[0], ws.volume, base=ws.base, slot=SHARED, ws=ws.ws))
    return DB(workspace(ws.subject, ws.volume, base=ws.base, slot=USER))


async def find(ws, name):
    """(record, shared): the user's own first, else the workspace's, else (None, False)."""
    for shared in (False, True):
        if (row := await _db(ws, shared).get(name)) is not None:
            if not os.environ.get("CYCLS_SECRET_KEY"):
                log("warn", message=f"CYCLS_SECRET_KEY is not set, so the stored {name} reads as absent")
                return None, False
            try:
                return json.loads(_fernet().decrypt(row["v"].encode())), shared
            except InvalidToken:
                pass
    return None, False


async def get(ws, name):
    return (await find(ws, name))[0]


async def put(ws, name, value, *, shared=False):
    await _db(ws, shared).put(name, {"v": _fernet().encrypt(json.dumps(value).encode()).decode()})


async def claim(ws, name, *, shared=False):
    """Take `name` once: True for the one caller that creates it, False for every other (create-if-absent)."""
    try:
        await _db(ws, shared).put(name, {}, create=True)
    except Conflict:
        return False
    return True


async def delete(ws, name, *, shared=False):
    await _db(ws, shared).delete(name)


NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")   # a connector's name: its sign-in's key, and its corner of notes
_PART = r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}"
_KEY = re.compile(rf"{_PART}(/{_PART}){{0,3}}")
NOTE_MAX = 7 * 86400   # no note outlives a week


async def forget(ws, name, *, shared=False):
    """A sign-in, and every note its connector kept beside it."""
    await delete(ws, name, shared=shared)
    await _db(ws, shared).delete(f"_notes/{name}/")


class Notes:
    """A connector's own short-lived records, beside its sign-ins and as private: `_notes/{connector}/` in the
    caller's folder, or the workspace's with `shared`. Every write says how long it lives, at most NOTE_MAX; past
    that it reads as absent and goes, and each write clears the corner's expired ones. No key reaches outside it."""

    def __init__(self, ws, connector, shared=False):
        if not NAME.fullmatch(str(connector)):
            raise ValueError(f"not a connector's name: {connector!r}")
        self._db, self._at = _db(ws, shared), f"_notes/{connector}/"

    def _key(self, key):
        if not _KEY.fullmatch(str(key)):
            raise ValueError(f"a note's key is letters, digits and ._- in at most four /-parts; got {key!r}")
        return self._at + key

    @staticmethod
    def _until(ttl):
        if not 0 < ttl <= NOTE_MAX:
            raise ValueError(f"ttl is seconds, above 0 and at most {NOTE_MAX}; got {ttl!r}")
        return time.time() + ttl

    async def get(self, key):
        """The value (`{}` for a claim), or None when absent or past its time."""
        row = await self._db.get(k := self._key(key))
        if row is None or row["until"] < time.time():
            if row is not None: await self._db.delete(k)
            return None
        try:
            return json.loads(_fernet().decrypt(row["v"].encode())) if "v" in row else {}
        except InvalidToken:
            return None

    async def put(self, key, value, *, ttl):
        k, until = self._key(key), self._until(ttl)
        await self._sweep()
        await self._db.put(k, {"v": _fernet().encrypt(json.dumps(value).encode()).decode(), "until": until})

    async def claim(self, key, *, ttl):
        """True for the one caller that takes `key`, False while another holds it; one past its time is taken over."""
        k, until = self._key(key), self._until(ttl)
        await self._sweep()
        row, gen = await self._db.get_gen(k)
        if row is not None and row["until"] >= time.time():
            return False
        try:
            await self._db.put(k, {"until": until}, create=row is None, gen=gen if row is not None else None)
        except Conflict:
            return False
        return True

    async def delete(self, key):
        await self._db.delete(self._key(key))

    async def _sweep(self):
        now = time.time()
        async for k, row in self._db.items(prefix=self._at):
            if row.get("until", 0) < now:
                await self._db.delete(k)
