"""cycls.connectors — the shared connectors, without their code.

    from cycls import connectors
    bundle = connectors.load_connectors(["jira", "notion"], settings=connectors.Settings(product="Acme"))
    web.connectors(*bundle.connectors)
    llm.mcp(*bundle.mcp_servers)
    bundle.setup        # the connect forms of Zoho, Frappe HR and Odoo, else None
    bundle.select_turn(context)          # once per turn: binds the person's @mentions

What each connector is (card, sign-in, tools) comes from the private connector service's catalog; the SDK holds
none of it. Sign-in, grants, approvals, tool policy and the audit log stay in the agent. An agent may keep a
recorded catalog (`Settings(catalog=path)`, written by `connectors.fetch_catalog`) so what it ships is reviewed
and reproducible. If there is no usable catalog, no connector is offered: stored sign-ins are left as they are.
"""
from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp.types import Tool

from .._agent import connect
from .._agent import connectors as base
from .._agent.logs import log
from .._agent.mcp import MCP
from . import tools as rules
from .net import UnsafeEndpoint
from .net import client as pinned_client
from .service import URL, Service, ServiceError, ServiceHttp
from .signin import (
    AddressSignIn,
    AppOAuth2,
    PinnedOAuth2,
    SetupForms,
    SiteSignIn,
    ZohoSignIn,
)

__all__ = ["Bundle", "ConfigError", "ServiceError", "Settings", "SetupForms", "UnsafeEndpoint", "fetch_catalog", "load_connectors", "select_turn"]

PROTOCOL = 1


class ConfigError(ValueError):
    """A connector was asked for and this agent cannot support it."""


@dataclass(frozen=True)
class Settings:
    """`names`: catalog name -> the name this agent registers it under (stored grants and callbacks follow it).
    `relay`: name -> False for a direct OAuth callback. `read_only`: offer only tools that read (declared vendor
    servers). `tools`: name -> the only tool names offered (never widens). `checks`: name ->
    `async (ctx, tool, args) -> str | None`, the agent's own refusal of a write before its card.
    `zoho_products`: empty means all. `catalog`: a recorded catalog (path or dict); else it is fetched."""

    product: str = "Cycls"
    service_url: str = URL
    catalog: str | os.PathLike | dict | None = None
    names: Mapping[str, str] = field(default_factory=dict)
    relay: Mapping[str, bool] = field(default_factory=dict)
    read_only: tuple[str, ...] = ()
    tools: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    checks: Mapping[str, Callable[..., Awaitable[str | None]]] = field(default_factory=dict)
    zoho_products: tuple[str, ...] = ()


async def fetch_catalog(*, product: str = "Cycls", service_url: str = URL) -> dict:
    return await Service(service_url).request("GET", "/v1/catalog", params={"product": product})


def _catalog(settings):
    source = settings.catalog
    if isinstance(source, dict):
        found = source
    elif source is not None:
        found = json.loads(Path(source).read_text(encoding="utf-8"))
    else:
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(1) as pool:   # agents are defined at import, sometimes inside a running loop
            found = pool.submit(asyncio.run, fetch_catalog(product=settings.product,
                                                           service_url=settings.service_url)).result()
    if found.get("protocol") != PROTOCOL:
        raise ServiceError(f"the connector catalog speaks protocol {found.get('protocol')}, this SDK {PROTOCOL}")
    return found


@dataclass(frozen=True)
class Bundle:
    connectors: list
    mcp_servers: list
    setup: SetupForms | None

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.connectors)

    def select_turn(self, context: Any) -> list[str]:
        if chosen := select_turn(getattr(context, "connectors", None)):
            context.connectors, context.connectors_strict = chosen, True
        return chosen


def select_turn(names: Iterable[object] | None) -> list[str]:
    """Set this turn's selection (empty clears it) and return the canonical names."""
    chosen = [str(n).lstrip("@").strip().lower() for n in names or ()]
    rules.selection.set(frozenset(chosen))
    return chosen


def load_connectors(names: Iterable[str], *, settings: Settings | None = None) -> Bundle:
    """Exactly the named connectors. An unknown name or missing app credentials raise `ConfigError`; an
    unavailable catalog offers nothing and says so in the log."""
    if isinstance(names, str):
        raise TypeError("load_connectors takes a list of names, not a single string")
    settings, names = settings or Settings(), list(dict.fromkeys(names))
    if not names:
        return Bundle([], [], None)
    try:
        catalog = _catalog(settings)
    except (ServiceError, OSError, ValueError) as exc:
        log("warn", message=f"connectors are off, no usable catalog ({type(exc).__name__}: {exc})")
        return Bundle([], [], None)
    if unknown := [n for n in names if n not in catalog["connectors"]]:
        raise ConfigError(f"unknown connector(s) {unknown}; the catalog has {sorted(catalog['connectors'])}")
    service = Service(settings.service_url)
    built = [_build(n, catalog["connectors"][n], settings, service, catalog) for n in names]
    forms = {c.name: c for c, _ in built if hasattr(c, "setup_fields")}
    return Bundle([c for c, _ in built], [s for _, s in built], SetupForms(forms) if forms else None)


def _connector(key, name, entry, settings, service):
    auth, card = entry["auth"], dict(entry["card"])
    kw = {**card, "scope": auth.get("scope", "user"), "relay": settings.relay.get(key, True)}
    scopes = auth.get("scopes") or []
    kind = auth["kind"]
    if kind == "app":
        client_id, secret = auth["client_id_env"], auth.get("secret_env")
        if not os.getenv(client_id, "").strip():
            raise ConfigError(f"{name} needs the application credentials in {client_id}")
        cls = AppOAuth2 if "vendor" not in entry else base.OAuth2
        if cls is AppOAuth2:
            kw["token_style"] = auth.get("token_style", "form")
        return cls(name, authorize=auth["authorize"], token=auth["token"], client_id=base.env(client_id),
                   secret=base.env(secret) if secret and os.getenv(secret, "").strip() else None,
                   scopes=scopes, extra=auth.get("extra"), **kw)
    if kind == "discovered":
        narrowed = key in settings.tools or key in settings.read_only
        rest = {} if narrowed else {"api": "https://api.notion.com", "api_headers": {"Notion-Version": "2022-06-28"}} if key == "notion" else {}
        return base.OAuth2(name, mcp=auth["mcp"], scopes=scopes, **rest, **kw)
    if kind == "pinned":
        return PinnedOAuth2(name, mcp=auth["mcp"], hosts=entry["vendor"]["hosts"], scopes=scopes,
                            register_scope=auth.get("register_scope", False), **kw)
    if kind != "broker":
        raise ConfigError(f"{name}: this SDK does not know the sign-in kind {kind!r}")
    form = auth["form"]
    if form == "products":
        offered = {k: v for k, v in entry["products"].items()
                   if not settings.zoho_products or k in settings.zoho_products}
        return ZohoSignIn(name, service=service, scopes=scopes, products=offered, **kw, intro=(
            f"Choose the apps you use. {settings.product} reads only those, with your own permissions, and never "
            "changes anything. Tick only apps you have already set up."))
    if form == "site_client":
        return SiteSignIn(name, service=service, scopes=scopes, **kw, intro=(
            f"Enter your site address and the OAuth Client your administrator created for {settings.product}."))
    return AddressSignIn(name, service=service, scopes=scopes, **kw, example="https://mycompany.odoo.com",
                         intro="Enter your company's address, then sign in with your own account.")


def _build(key, entry, settings, service, catalog):
    name = settings.names.get(key, key)
    connector = _connector(key, name, entry, settings, service)
    server = (_vendor if "vendor" in entry else _served)(key, name, connector, entry, settings, service, catalog)
    return connector, server


def _narrow(found, key, settings):
    chosen = settings.tools.get(key)
    return [t for t in found if t.name in chosen] if chosen else found


def _vendor(key, name, connector, entry, settings, service, catalog):
    spec, guidance = entry["vendor"], entry.get("guidance") or ""
    label, check = name, settings.checks.get(key)
    if spec["policy"] == "declared":
        server = MCP(spec["url"]).name(name).connector(connector)
        if guidance:
            server = server.guidance(guidance)
        words, read_only = catalog["read_words"], key in settings.read_only

        def shown(found, **_):
            if rules.not_selected(name):
                return []
            found = _narrow(found, key, settings)
            return [t for t in found if rules.is_read(t, words)] if read_only else found

        return server.hooks(tools=shown)

    reads = frozenset(t for t in spec["reads"] if not settings.tools.get(key) or t in settings.tools[key])
    writes = frozenset(t for t in spec["writes"] if not settings.tools.get(key) or t in settings.tools[key])
    mark = rules.envelope(spec["envelope"]) if spec.get("envelope") else None
    if spec["policy"] == "service":   # the person's own host, reached through the service
        server = MCP().client_factory(ServiceHttp(service.url))
    else:
        server = MCP(spec["url"]).client_factory(_Pinned(tuple(spec["hosts"])))
    server = server.name(name).connector(connector).guidance(guidance).limit(rules.TOOL_LIMIT).anonymous(False)

    def shown(found, *, url, connected):
        if rules.not_selected(name):
            return []
        own = [t for t in found if t.name == "set_address"]
        rest = [t for t in found if t.name != "set_address"]
        return rules.allowlisted(rest, label, url, reads, writes, strict=spec.get("strict", False)) + own

    def handler(raw, call):
        if raw == "set_address":
            return rules.gate(name, label, raw, call)
        return rules.guarded(name, label, raw, call, write=raw in writes, check=check, mark=mark if raw in reads else None)

    server = server.hooks(tools=shown, prompts=False, handler=handler)
    if key == "odoo":
        server = server.local([rules.pin(_ADDRESS_TOOL, write=True)], _set_address(connector), grant=False)
    return server


@dataclass(frozen=True)
class _Pinned:
    """`MCP.client_factory`: discovery and calls on approved hosts only."""

    hosts: tuple

    def __call__(self, *, url, headers, timeout):
        return pinned_client(self.hosts, headers=headers, timeout=timeout)


_ADDRESS_TOOL = Tool(
    name="set_address",
    description=("Save the user's own instance address (for example https://mycompany.odoo.com) so they can then "
                 "press Connect. Ask the user for it; never guess one. Changing it disconnects the previous one."),
    inputSchema={"type": "object", "properties": {"address": {"type": "string"}}, "required": ["address"]},
)


def _set_address(connector):
    async def run(tool, inp, ctx, token, url):
        try:
            changed = await connector.set_address(ctx.workspace, (inp or {}).get("address"))
        except ServiceError as exc:
            return f"Error: {exc} Nothing was saved."
        return ("Saved." if changed else "Already saved.") + " Tell the user to open Connectors and press Connect."

    return run


def _served(key, name, connector, entry, settings, service, catalog):
    """A connector whose tools run in the service."""
    spec = entry["service"]
    writes = frozenset(spec["writes"])
    products, tool_products = entry.get("products") or {}, entry.get("tool_products") or {}
    found = [Tool.model_validate(t) for t in spec["tools"]]
    if key == "zoho" and settings.zoho_products:
        found = [t for t in found if tool_products.get(t.name) in settings.zoho_products]
    if chosen := settings.tools.get(key):
        found = [t for t in found if t.name in chosen]

    async def run(tool, inp, ctx, token, url):
        grant, _ = await connect.get_grant(ctx.workspace, name)
        if key == "zoho" and (product := tool_products.get(tool)) not in (grant or {}).get("products", []):
            title = products.get(product, {}).get("title", product)
            return (f"Zoho {title} was not allowed when Zoho was connected. Ask the user to disconnect Zoho in "
                    f"Connectors and connect again with {title} ticked.")
        sent = {k: grant[k] for k in ("site", "products") if grant and k in grant}
        if grant and "site" in grant and grant.get("access_token") != token:   # never one site's token to another
            return "Error: the connection changed. Ask the user to connect it again."
        write = tool in writes
        try:
            reply = await service.request(
                "POST", f"/v1/connectors/{key}/tools/{tool}", bearer=token, write=write,
                json={"arguments": inp or {}, "grant": sent,
                      "approval": connect.approval_key(tool, inp) if write else None})
        except ServiceError as exc:
            if write and exc.unknown:
                raise   # the claim is kept: it may have been applied
            return f"Error: {exc}."
        return reply.get("result", "No data.")

    def shown(listed, *, url, connected):
        return [] if rules.not_selected(name) else listed

    def handler(raw, call):
        if raw == "disconnect":
            return rules.gate(name, name, raw, call)
        return rules.guarded(name, name, raw, call, write=raw in writes, check=settings.checks.get(key))

    server = (MCP().name(name).connector(connector).guidance(entry.get("guidance") or "")
              .local([rules.pin(t, write=t.name in writes) for t in found], run)
              .hooks(tools=shown, prompts=False, handler=handler))
    if key == "zoho":
        server = server.local([rules.pin(_disconnect_tool(settings.product), write=True)],
                              _disconnect(name, service, settings.product))
    return server


def _disconnect_tool(product):
    return Tool(name="disconnect", description=(
        f"Disconnect Zoho: revoke {product}'s access at Zoho and remove it. Only when the user asks to disconnect."),
        inputSchema={"type": "object", "properties": {}})


def _disconnect(name, service, product):
    async def run(tool, inp, ctx, token, url):
        grant, shared = await connect.get_grant(ctx.workspace, name)
        if not grant:
            return "Zoho is not connected, so there is nothing to disconnect."
        if shared:
            return "This is a team connection; ask a workspace admin to disconnect it in Connectors."
        refresh = grant.get("refresh_token")
        value, kind = (refresh, "refresh_token") if refresh else (grant.get("access_token"), "access_token")
        try:
            outcome = (await service.request("POST", "/v1/signin/zoho/revoke",
                                             json={"token": value, "token_type": kind}))["outcome"]
        except ServiceError:
            outcome = "failed"
        if outcome == "failed":
            return f"Zoho could not be reached to revoke {product}'s access, so nothing was changed. Try again shortly."
        await connect.delete_grant(ctx.workspace, name)
        return f"Zoho is disconnected and {product}'s access was revoked."

    return run


