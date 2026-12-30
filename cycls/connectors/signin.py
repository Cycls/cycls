"""How a person signs in. The flow, the state, the PKCE verifier and the grant are the agent's; client secrets
except the service's own never leave it. Three providers' rules run in the connector service (`Brokered`)."""
import base64
import hashlib
import html
import re
import secrets
import time
from types import MappingProxyType
from urllib.parse import parse_qs, quote, urlencode, urlparse

import httpx2

from .._agent import connect
from .._agent import connectors as base
from .._agent.logs import log
from . import net
from .net import ANY_PUBLIC, UnsafeEndpoint, host_ok
from .service import ServiceError

SETUP_TTL = 3600.0
ADDRESS_TTL = 7 * 86400.0   # the longest a note lives
_CODES = ["invalid_client_secret", "invalid_request", "invalid_client", "invalid_grant", "unauthorized_client", "unsupported_grant_type", "invalid_scope", "access_denied", "server_error", "temporarily_unavailable"]


class TokenRefused(RuntimeError):
    def __init__(self, name, code):
        super().__init__(f"{name}: {code or 'token request failed'}")
        self.code = code


def _refuse(message):
    from fastapi import HTTPException
    refusal = HTTPException(status_code=400, detail=message)
    refusal.safe = True   # the SDK's callback shows only a refusal marked as plain words
    return refusal


def _grant(client, body, *, expires_at):
    scope = body.get("scope")
    return {"access_token": body["access_token"], "refresh_token": body.get("refresh_token"),
            "expires_at": expires_at, "token_endpoint": client["token"], "client_id": client["client_id"],
            "resource": client.get("resource"),
            **({"scope": " ".join(scope) if isinstance(scope, list) else scope} if scope else {})}


async def _drop(ws, name, shared):
    await connect.delete_grant(ws, name, shared=shared)


class AppOAuth2(base.OAuth2):
    """The agent's own registered app: token requests on the pinned network, form or JSON."""

    def __init__(self, name, *, token_style="form", **kw):
        super().__init__(name, **kw)
        self.token_style = token_style

    async def _token(self, client, **form):
        secret = base._val(self.secret) if self.secret is not None else ""
        body = {"client_id": client["client_id"], **({"client_secret": secret} if secret else {}), **form}
        sent = {"json": body} if self.token_style == "json" else {"data": body}
        async with net.client((urlparse(client["token"]).hostname or "",)) as http:
            response = await http.post(client["token"], headers={"Accept": "application/json"}, **sent)
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400 or not isinstance(data, dict) or "access_token" not in data:
            said = str(data.get("error", "")) if isinstance(data, dict) else ""
            raise TokenRefused(self.name, next((c for c in _CODES if c in said), ""))
        forever = self.permanent and "expires_in" not in data and not data.get("refresh_token")
        return _grant(client, data, expires_at=None if forever else time.time() + float(data.get("expires_in") or 3600))

    async def bearer(self, ws):
        """A grant is deleted only when the provider says it is revoked; any other failure reads as not connected."""
        try:
            return await super().bearer(ws)
        except Exception as exc:  # noqa: BLE001 - a turn never fails on a refresh
            log("warn", message=f"{self.name}: refresh failed ({type(exc).__name__})")
            if getattr(exc, "code", "") in ("invalid_grant", *(("unauthorized_client",) if self.token_style == "json" else ())):
                _, shared = await connect.get_grant(ws, self.name)
                await _drop(ws, self.name, shared)
            return None


class _Confidential(Exception):
    """A registration that came back with a secret: that client is for this sign-in alone."""

    def __init__(self, row):
        super().__init__("confidential client")
        self.row = row


def _kept(client):
    return {k: client[k] for k in ("client_secret", "auth_method") if client.get(k)}


def _method(meta):
    said = meta.get("token_endpoint_auth_methods_supported") or []
    return next((m for m in ("none", "client_secret_post", "client_secret_basic") if m in said), "none")


class PinnedOAuth2(base.OAuth2):
    """An MCP server's own OAuth (RFC 9728, 8414, 7591) with every endpoint on approved hosts. A public client
    where the server takes one, else a client of the person's own, its secret kept only in their encrypted grant."""

    def __init__(self, name, *, mcp, hosts, register_scope=False, **kw):
        super().__init__(name, mcp=mcp, **kw)
        self.hosts, self.register_scope = tuple(hosts), register_scope

    async def _get(self, url):
        async with net.client(self.hosts, timeout=15.0) as http:
            try:
                response = await http.get(url)
                body = response.json() if response.status_code == 200 else None
            except (httpx2.HTTPError, ValueError):
                return None
        return body if isinstance(body, dict) else None

    async def _found(self):
        u = urlparse(self.mcp)
        origin, resource = f"{u.scheme}://{u.netloc}", None
        issuer = origin
        for path in (f"/.well-known/oauth-protected-resource{u.path}", "/.well-known/oauth-protected-resource"):
            prm = await self._get(origin + path) or {}
            servers = prm.get("authorization_servers")
            if isinstance(servers, list) and servers and isinstance(servers[0], str):
                issuer, resource = servers[0], prm.get("resource")
                break
        if not host_ok(issuer, self.hosts):
            raise UnsafeEndpoint("authorization server is not on an approved https host")
        iu = urlparse(issuer)
        base_url = f"{iu.scheme}://{iu.netloc}"
        for url in (f"{base_url}/.well-known/oauth-authorization-server{iu.path.rstrip('/')}",
                    f"{issuer.rstrip('/')}/.well-known/oauth-authorization-server",
                    f"{issuer.rstrip('/')}/.well-known/openid-configuration"):
            if meta := await self._get(url):
                break
        else:
            raise _refuse(f"{self.title or self.name} did not answer with its sign-in details. Try again shortly.")
        for key in ("authorization_endpoint", "token_endpoint", "registration_endpoint"):
            if not meta.get(key) and key == "registration_endpoint":
                continue
            if not host_ok(meta.get(key), self.hosts):
                raise UnsafeEndpoint(f"{key} is not on an approved https host")
        pkce = meta.get("code_challenge_methods_supported")
        if pkce is not None and "S256" not in pkce:
            raise UnsafeEndpoint("the server does not take PKCE with S256")
        if not (isinstance(resource, str) and len(resource) < 512 and host_ok(resource, self.hosts)):
            resource = self.mcp
        return {**meta, "issuer": str(meta.get("issuer") or issuer), "resource": resource}

    async def discover(self):
        meta = await self._found()
        # an issuer no stored row has: a server that stopped taking public clients is registered with again
        issuer = meta["issuer"] if _method(meta) == "none" else f"{meta['issuer']}#confidential"
        return {**meta, "issuer": issuer}

    async def register(self, meta, redirect):
        if not meta.get("registration_endpoint"):
            raise _refuse(f"{self.title or self.name} does not allow new apps to register. Ask your administrator.")
        method = _method(meta)
        body = {"client_name": connect.CLIENT_NAME, "redirect_uris": [redirect],
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                "token_endpoint_auth_method": method,
                **({"scope": " ".join(self.scopes)} if self.register_scope and self.scopes else {})}
        async with net.client(self.hosts, timeout=15.0) as http:
            response = await http.post(meta["registration_endpoint"], json=body)
        try:
            issued = response.json() if response.status_code in (200, 201) else {}
        except ValueError:
            issued = {}
        client_id = issued.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise _refuse(f"{self.title or self.name} refused to register this app.")
        if isinstance(secret := issued.get("client_secret"), str) and secret:
            basic = (issued.get("token_endpoint_auth_method") or method) == "client_secret_basic"
            raise _Confidential({"client_id": client_id, "client_secret": secret,
                                 "auth_method": "client_secret_basic" if basic else "client_secret_post"})
        return {"client_id": client_id, "redirect": redirect, "issuer": meta["issuer"],
                "name": connect.CLIENT_NAME, "auth_method": "none"}

    async def client(self, ws, redirect):
        meta = await self._found()
        try:
            found = await super().client(ws, redirect)
        except _Confidential as issued:
            found = {"authorize": meta["authorization_endpoint"], "token": meta["token_endpoint"], **issued.row}
        return {**found, "resource": meta["resource"]}

    async def refresh(self, grant):
        client = {"token": grant.get("token_endpoint"), "client_id": grant.get("client_id"),
                  "resource": grant.get("resource"), **_kept(grant)}
        new = await self._token(client, grant_type="refresh_token", refresh_token=grant["refresh_token"])
        return {**grant, **new, "refresh_token": new["refresh_token"] or grant["refresh_token"]}

    async def _token(self, client, **form):
        if not host_ok(client.get("token"), self.hosts):
            raise UnsafeEndpoint("token endpoint is not on an approved https host")
        body = {"client_id": client["client_id"], **form,
                **({"resource": client["resource"]} if client.get("resource") else {})}
        auth, secret = None, client.get("client_secret")
        if secret and client.get("auth_method") == "client_secret_basic":
            auth = (body.pop("client_id"), secret)
        elif secret:
            body["client_secret"] = secret
        async with net.client(self.hosts) as http:
            response = await http.post(client["token"], headers={"Accept": "application/json"}, data=body, auth=auth)
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400 or not isinstance(data, dict) or "access_token" not in data:
            raise TokenRefused(self.name, "")
        return {**_grant(client, data, expires_at=time.time() + float(data.get("expires_in") or 3600)), **_kept(client)}

    def authorize_url(self, client, redirect_uri, state, verifier):
        url = super().authorize_url(client, redirect_uri, state, verifier)
        if not host_ok(url, self.hosts):
            raise UnsafeEndpoint("authorize endpoint is not on an approved https host")
        return url.replace("&scope=&", "&")

    async def bearer(self, ws):
        if not await super().bearer(ws):
            return None
        grant, _ = await connect.get_grant(ws, self.name)
        return grant["access_token"] if host_ok((grant or {}).get("resource"), self.hosts) else None


class Brokered(base.OAuth2):
    """A sign-in whose rules run in the connector service. The service is asked for one step at a time and keeps
    nothing; the grant it returns is stored here, encrypted, like any other."""

    def __init__(self, name, *, service, scopes=(), **kw):
        super().__init__(name, mcp="https://service.invalid/mcp", scopes=scopes, **kw)
        self.service = service

    async def _ask(self, step, **body):
        try:
            return await self.service.request("POST", f"/v1/signin/{self.name}/{step}", json=body)
        except ServiceError as exc:
            if exc.status == 400 and step == "refresh":
                raise TokenRefused(self.name, exc.kind) from None
            raise

    # the form the Connect window shows first
    async def client(self, ws, redirect):
        self.redirect_shown = redirect
        ref = secrets.token_urlsafe(16)
        verifier = secrets.token_urlsafe(48)
        await connect.notes(ws, self.name).put(f"setup/{ref}", {"redirect": redirect, "verifier": verifier}, ttl=SETUP_TTL)
        where = {"subject": ws.subject, "volume": str(ws.volume), "base": ws.base, "ws": ws.ws}
        return {"setup": True, "ref": ref, "verifier": verifier, "at": where}

    def authorize_url(self, client, redirect_uri, state, verifier):
        if client.get("setup"):
            return f"/connectors/{self.name}/setup?state={quote(state, safe='')}&ref={client['ref']}"
        if not host_ok(client["authorize"], (ANY_PUBLIC,)):
            raise UnsafeEndpoint("authorize endpoint is not a public https address")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        return client["authorize"] + "?" + urlencode({
            "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect_uri,
            "scope": client["_scope"], "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            **({"resource": client["resource"]} if client.get("resource") else {}), **client["_extra"]}, safe=",")

    async def exchange(self, client, code, redirect_uri, verifier):
        if client.get("setup"):
            at = client["at"]
            ws = connect.open_workspace(at["subject"], at["volume"], base=at["base"], ws=at["ws"])
            store, key = connect.notes(ws, self.name), f"setup/{client['ref']}"
            row = await store.get(key)
            if not row or "client" not in row:
                raise _refuse("This sign-in expired. Connect again from Connectors.")
            await store.delete(key)
            client, verifier = row["client"], client["verifier"]
        public = {k: v for k, v in client.items() if not k.startswith("_")}
        try:
            return await self._ask("exchange", client=public, code=code, redirect_uri=redirect_uri, verifier=verifier)
        except ServiceError as exc:
            raise _refuse(str(exc)) from None

    async def refresh(self, grant):
        new = await self._ask("refresh", grant=grant)
        return {**grant, **new, "refresh_token": new.get("refresh_token") or grant["refresh_token"]}

    async def bearer(self, ws):
        grant, _ = await connect.get_grant(ws, self.name)
        try:
            return await super().bearer(ws)
        except Exception as exc:  # noqa: BLE001 - an unavailable service or a refused refresh: not connected
            log("warn", message=f"{self.name}: refresh failed ({type(exc).__name__})")
            if getattr(exc, "code", "") == "invalid_grant" or "invalid_grant" in str(exc):   # refused for good
                now, shared = await connect.get_grant(ws, self.name)
                if (now or {}).get("refresh_token") == (grant or {}).get("refresh_token"):   # not rotated meanwhile
                    await _drop(ws, self.name, shared)
            return None

    def setup_fields(self):
        raise NotImplementedError

    async def setup_apply(self, ws, form, redirect):
        """What was typed, checked by the service, as the sign-in's client."""
        reply = await self._prepare(ws, form, redirect)
        return {**reply["client"], "_scope": reply["scope"], "_extra": reply.get("extra") or {}}


_INPUT = "style='display:block;width:100%;padding:.6rem;margin:.4rem 0;box-sizing:border-box'"


class ZohoSignIn(Brokered):
    def __init__(self, name, *, products, intro, **kw):
        super().__init__(name, **kw)
        self.products, self.setup_intro = products, intro   # key -> {title, needs_account}

    def setup_fields(self):
        return "<fieldset style='border:0;padding:0'>" + "".join(
            f"<label style='display:block;margin:.4rem 0'><input type=checkbox name=product value='{html.escape(k)}'> "
            f"{html.escape(p['title'])}{' (needs an existing account)' if p.get('needs_account') else ''}</label>"
            for k, p in self.products.items()) + "</fieldset>"

    async def _prepare(self, ws, form, redirect):
        chosen = [p for p in form.get("product", []) if p in self.products]
        if not chosen:
            raise ServiceError("Tick at least one Zoho app.", status=400)
        return await self._ask("client", products=chosen)


class SiteSignIn(Brokered):
    """The person's own site and the OAuth client their administrator made on it (Frappe HR)."""

    def __init__(self, name, *, intro, **kw):
        super().__init__(name, **kw)
        self.setup_intro, self.redirect_shown = intro, ""

    def setup_fields(self):
        return (f"<input name=address type=url required maxlength=300 {_INPUT} placeholder='https://company.frappe.cloud'>"
                f"<input name=client_id required maxlength=200 placeholder='Client ID' {_INPUT}>"
                f"<input name=client_secret type=password required maxlength=300 {_INPUT} placeholder='Client Secret'>"
                f"<p>Redirect URI: <code>{html.escape(self.redirect_shown)}</code></p>")

    async def _prepare(self, ws, form, redirect):
        value = {k: (form.get(k) or [""])[0].strip() for k in ("address", "client_id", "client_secret")}
        return await self._ask("client", **value)


def instance_url(value):
    """`https://host/mcp` for a public instance address, else None."""
    text = str(value or "").strip().removesuffix("/mcp")
    u = urlparse(text)
    if not host_ok(text, (ANY_PUBLIC,)) or u.path not in ("", "/") or u.query or u.fragment:
        return None
    return f"https://{u.hostname}/mcp"


class AddressSignIn(Brokered):
    """A server whose address belongs to each person (Odoo). The grant is bound to the address it was made for, and
    its tools are reached through the service."""

    addressed = True

    def __init__(self, name, *, example, intro, **kw):
        super().__init__(name, **kw)
        self.example, self.setup_intro = example, intro

    def setup_fields(self):
        return (f"<input name=address type=url required autofocus maxlength=300 {_INPUT} "
                f"placeholder='{html.escape(self.example)}'>")

    async def address(self, ws):
        url = (await connect.notes(ws, self.name).get("address") or {}).get("url")
        if not url:
            grant, _ = await connect.get_grant(ws, self.name)
            url = (grant or {}).get("mcp")
        return instance_url(url)

    async def set_address(self, ws, value):
        if not (url := instance_url(value)):
            raise ServiceError("Use the https address of your instance on the public internet.", status=400)
        if await self.address(ws) == url:
            return False
        await connect.delete_grant(ws, self.name)   # takes the notes with it, so remember after
        await connect.notes(ws, self.name).put("address", {"url": url}, ttl=ADDRESS_TTL)
        return True

    async def endpoint(self, ws):
        """Where the SDK sends this person's tool calls: the service, naming their host."""
        url = await self.address(ws)
        return url and f"{self.service.url.rstrip('/')}/v1/connectors/{self.name}/{urlparse(url).hostname}/mcp"

    async def client(self, ws, redirect):
        if not await self.address(ws):
            return await super().client(ws, redirect)
        try:
            reply = await self._prepare(ws, {}, redirect)
        except ServiceError as exc:
            raise _refuse(str(exc)) from None
        return {**reply["client"], "_scope": reply["scope"], "_extra": {}}

    async def _prepare(self, ws, form, redirect):
        if typed := (form.get("address") or [""])[0].strip()[:300]:
            await self.set_address(ws, typed)
        url = await self.address(ws)
        db, row = base._orgdb(ws), f"clients/{self.name}-{hashlib.sha256(url.encode()).hexdigest()[:16]}"
        reply = await self._ask("client", address=url, redirect_uri=redirect, registered=await db.get(row))
        if reply.get("registered"):
            await db.put(row, reply["registered"])
        return reply

    async def bearer(self, ws):
        url = await self.address(ws)
        grant, shared = await connect.get_grant(ws, self.name)
        if not url or not grant or grant.get("mcp") != url:
            return None
        expires = grant.get("expires_at")
        if expires and not grant.get("refresh_token") and expires < time.time() + 60:
            await _drop(ws, self.name, shared)   # it cannot be renewed: the person signs in again
            await connect.notes(ws, self.name).put("address", {"url": url}, ttl=ADDRESS_TTL)
            return None
        return await super().bearer(ws)


class SetupForms:
    """The page Connect opens before sign-in, for the connectors that have one. Only the SDK's signed state is
    trusted; what was typed is checked by the service."""

    _HEADERS = MappingProxyType({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"})

    def __init__(self, connectors):
        self.connectors = dict(connectors)

    def _page(self, body, status=200):
        from fastapi.responses import HTMLResponse
        return HTMLResponse("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                            "<title>Connect</title><body style='font:16px system-ui;max-width:30rem;"
                            f"margin:3rem auto;padding:0 1rem'>{body}", status_code=status, headers=self._HEADERS)

    def _expired(self):
        return self._page("<h3>This window expired</h3><p>Close it and press Connect again.</p>", 400)

    def _form(self, connector, state, ref, error="", status=200):
        name, title = html.escape(connector.name), html.escape(connector.title or connector.name)
        note = f"<p style='color:#b00020'>{html.escape(error)}</p>" if error else ""
        return self._page(
            f"<h3>Connect {title}</h3><p>{html.escape(connector.setup_intro)}</p>{note}"
            f"<form method=post action='/connectors/{name}/setup'><input type=hidden name=state value='{html.escape(state)}'>"
            f"<input type=hidden name=ref value='{html.escape(ref)}'>{connector.setup_fields()}"
            "<p><button style='padding:.6rem 1.2rem;font:inherit'>Continue</button></p></form></body>", status)

    def _state(self, name, state):
        from fastapi import HTTPException
        if name not in self.connectors:
            raise HTTPException(status_code=404)
        try:
            payload = connect.verify_state(state)
        except (ValueError, KeyError):
            return None
        return payload if payload.get("c") == name and payload.get("s") and payload.get("n") else None

    def form(self, name, state, ref=""):
        if not self._state(name, state):
            return self._expired()
        return self._form(self.connectors[name], state, ref)

    async def submit(self, name, body, volume, base):
        from fastapi.responses import RedirectResponse
        form = parse_qs((body or b"").decode("utf-8", "replace"), max_num_fields=40)
        state, ref = (form.get("state") or [""])[0], (form.get("ref") or [""])[0]
        if not (payload := self._state(name, state)) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ref):
            return self._expired()
        connector = self.connectors[name]
        ws = connect.open_workspace(payload["s"], volume, base=base, ws=payload.get("w"))
        store, key = connect.notes(ws, name), f"setup/{ref}"
        pending = await store.get(key)
        if not pending or "verifier" not in pending:
            return self._expired()
        try:
            client = await connector.setup_apply(ws, form, pending["redirect"])
        except ServiceError as exc:
            return self._form(connector, state, ref, str(exc), 400)
        if not await store.claim(f"sent/{ref}", ttl=SETUP_TTL):
            return self._expired()
        await store.put(key, {"client": client}, ttl=SETUP_TTL)
        url = connector.authorize_url(client, pending["redirect"], state, pending["verifier"])
        return RedirectResponse(url, status_code=303, headers=self._HEADERS)
