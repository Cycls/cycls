"""cycls.connect — the narrow, supported surface for packages that ship connectors (a provider's MCP server,
its grants, its approvals) on top of the SDK. Each name is a thin alias over what the SDK already runs;
nothing here has a second implementation. Anything not listed is internal and may change."""
from . import credentials as _credentials, connectors as _c
from .._app.db import workspace as open_workspace   # (subject, volume, base=, ws=): the workspace a signed state names

__all__ = ["CLIENT_NAME", "approval_key", "verify_state", "open_workspace", "org_db", "get_grant", "put_secret", "delete_grant"]

CLIENT_NAME = _c.CLIENT_NAME            # what a provider's consent screen calls us
approval_key = _c.approval_key          # what one Approve covers: this tool with these arguments


def verify_state(state: str) -> dict:
    """Its payload; ValueError when forged, tampered or expired."""
    return _c.verify(state, key=_c.state_key())


def org_db(workspace):
    """The workspace's org-level store (where dynamically registered clients are kept)."""
    return _c._orgdb(workspace)


async def get_grant(workspace, name):
    """(value, shared) — the person's own grant for *name*, else the workspace's shared one; (None, False) when none."""
    return await _credentials.find(workspace, name)


async def put_secret(workspace, name, value, *, shared=False):
    await _credentials.put(workspace, name, value, shared=shared)


async def delete_grant(workspace, name, *, shared=False):
    await _credentials.delete(workspace, name, shared=shared)
