"""Credentials, encrypted at rest. A user's own live at {org}/.secrets/{user}
and follow the user into every workspace; a workspace's shared ones live at
{workspace.root}/.connectors. Both are masked in the bash sandbox and rejected
by the path guards, like .db. A record that cannot be decrypted, because
CYCLS_SECRET_KEY rotated or is missing, reads as absent: re-auth, never a crash.
"""
import base64, hashlib, json, os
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
