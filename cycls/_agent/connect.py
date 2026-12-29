"""cycls.connect — the narrow, supported surface for packages that ship connectors (a provider's MCP server,
its grants, its approvals) on top of the SDK. Each name is a thin alias over what the SDK already runs;
nothing here has a second implementation. Anything not listed is internal and may change."""
from . import credentials as _credentials, connectors as _c
from .._app.db import workspace as open_workspace   # (subject, volume, base=, ws=): the workspace a signed state names

__all__ = ["CLIENT_NAME", "approval_key", "verify_state", "open_workspace", "notes", "get_grant", "put_secret", "delete_grant"]

CLIENT_NAME = _c.CLIENT_NAME            # what a provider's consent screen calls us
approval_key = _c.approval_key          # what one Approve covers: this tool with these arguments


def verify_state(state: str) -> dict:
    """Its payload; ValueError when forged, tampered or expired."""
    return _c.verify(state, key=_c.state_key())


def notes(workspace, connector, *, shared=False):
    """This connector's own short-lived records for the caller (`shared`: for the workspace), beside its sign-ins and
    as private: get / put(ttl=) / claim(ttl=) / delete. Each is gone by its time, and with the connector's sign-in
    when it disconnects; no key reaches outside `_notes/{connector}/`."""
    return _credentials.Notes(workspace, connector, shared)


def _sign_in(name):
    if not _credentials.NAME.fullmatch(str(name)):
        raise ValueError(f"{name!r} is not a connector's name: a sign-in is kept under its connector's name, anything else in notes()")
    return name


async def get_grant(workspace, name):
    """(value, shared) — the person's own grant for *name*, else the workspace's shared one; (None, False) when none."""
    return await _credentials.find(workspace, _sign_in(name))


async def put_secret(workspace, name, value, *, shared=False):
    await _credentials.put(workspace, _sign_in(name), value, shared=shared)


async def delete_grant(workspace, name, *, shared=False):
    """The sign-in, and every note its connector kept beside it."""
    await _credentials.forget(workspace, _sign_in(name), shared=shared)
