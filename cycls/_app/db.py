"""Workspace + DB — per-tenant JSON KV over object storage.

`file://` (dev) and `gs://` (prod). `db.scan(...)` is the 1-round-trip
listing path: object storage uses LIST + custom-meta; FS uses `pathlib.glob`
+ body reads (no metadata channel locally). `meta=` on `db.put` is mostly an
object-storage perf hint — body is canonical on FS. The local store keeps it
beside the body (`<key>.json.meta`) for the one reader that needs it there:
`versions(meta=True)`, which says who last changed an app's data.
"""
import asyncio, hashlib, json, os, re, threading
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

# Workspace ids are namespaced: `u-{user_id}` personal, `t-{id}` team (see
# docs/workspaces.md). The prefix split means a team workspace can never
# be named to collide with someone's personal one.
_WS_ID = re.compile(r"^[ut]-[A-Za-z0-9_-]+$")


@dataclass(frozen=True)
class Workspace:
    root: Path
    path: str
    subject: str
    base: str | None = None
    ws: str | None = None

    @property
    def volume(self) -> Path:
        """The deployment volume this workspace lives under."""
        root = Path(self.root)
        return root.parents[2] if self.ws else root.parent


def workspace(target, volume, base=None, slot=".db", ws=None):
    """Derive a Workspace from a User, a subject string, or None (anonymous).

    `ws` (multi-workspace mode) adds a folder dimension below the org:
    root `{volume}/{org}/ws/{ws}`, DB path `{org}/ws/{ws}/{slot}/{user}`.
    Without it, legacy layout: root `{volume}/{org}`, path `{org}/{slot}/{user}`.
    """
    sub = ("local" if target is None
           else target if isinstance(target, str)
           else f"{target.org_id}:{target.id}" if getattr(target, "org_id", None)
           else target.id)
    org, _, user = sub.partition(":")
    for seg in (org, user):
        if seg and (seg in (".", "..") or "/" in seg or "\\" in seg):
            raise ValueError(f"invalid workspace subject: {sub!r}")
    if ws is not None and not _WS_ID.match(ws):
        raise ValueError(f"invalid workspace id: {ws!r}")
    if ws is not None and not user and ws == f"u-{org}":
        ws = None   # a solo account's personal workspace IS the account root
    parts = [org, "ws", ws] if ws else [org]
    path = "/".join([*parts, slot, user] if user else [*parts, slot])
    return Workspace(Path(volume).joinpath(*parts), path, sub, base, ws)


_METADATA_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
_gcs_client = None
_gcs_token = None
_gcs_token_expires = 0.0
_gcs_meta = None       # the token's own client: storage calls filling their pool can never hold up the token they need
_gcs_renewing = None   # the refresh in flight, which every caller waits for: one call to the metadata server, not one each


def _gcs_client_get():
    global _gcs_client
    if _gcs_client is None:
        import httpx
        _gcs_client = httpx.AsyncClient(timeout=30.0)
    return _gcs_client


async def _gcs_auth():
    global _gcs_renewing
    import asyncio, time
    if not _gcs_token or time.time() >= _gcs_token_expires - 60:
        if _gcs_renewing is None or _gcs_renewing.done() or _gcs_renewing.get_loop() is not asyncio.get_running_loop():
            _gcs_renewing = asyncio.ensure_future(_gcs_renew())
        await asyncio.shield(_gcs_renewing)
    return {"Authorization": f"Bearer {_gcs_token}"}


async def _gcs_renew():
    global _gcs_meta, _gcs_token, _gcs_token_expires
    import httpx, time
    if _gcs_meta is None:
        _gcs_meta = httpx.AsyncClient(timeout=10.0)
    r = await _gcs_meta.get(_METADATA_URL, headers={"Metadata-Flavor": "Google"})
    r.raise_for_status()
    data = r.json()
    _gcs_token, _gcs_token_expires = data["access_token"], time.time() + data.get("expires_in", 3600)


FETCH_WIDTH = 32   # concurrent reads behind one items() call


def _gen_of(data):
    """An opaque token that changes when the bytes do — the file store's generation."""
    return None if data is None else hashlib.sha256(data).hexdigest()[:16]


class Conflict(Exception):
    """A conditional write lost: `create=True` found the key there, or `gen=` no
    longer matches because someone else wrote first. Carries `written` so a caller
    part-way through a batch knows how far it got."""
    def __init__(self, key, written=0, stale=False):
        super().__init__(f"{key} changed since it was read" if stale else f"{key} already exists")
        self.key, self.written, self.stale = key, written, stale


_SWAP = threading.Lock()   # the file store's compare-and-swap, whole within one process


class _FileStore:
    def __init__(self, url):
        self.root = Path(url[7:])

    def _path(self, key): return self.root / f"{key}.json"

    async def read(self, key):
        def _do():
            try: return self._path(key).read_bytes()
            except FileNotFoundError: return None
        return await asyncio.to_thread(_do)

    async def read_gen(self, key):
        data = await self.read(key)
        return data, _gen_of(data)

    async def write(self, key, data, meta=None, create=False, gen=None):
        def _do():
            p = self._path(key)
            if gen is not None:
                # Compare-then-replace under `_SWAP`: whole for one process (dev and
                # test), not across several. GCS does it properly.
                try: current = p.read_bytes()
                except FileNotFoundError: current = None
                if _gen_of(current) != gen: raise Conflict(key, stale=True)
            p.parent.mkdir(parents=True, exist_ok=True)
            # Unique tmp name: a shared one lets two concurrent writers interleave
            # their bytes and leave a torn file that every later read raises on.
            tmp = p.with_suffix(f".json.{uuid4().hex}.tmp")
            tmp.write_bytes(data)
            try:
                if not create:
                    tmp.replace(p)
                else:
                    # link() is the POSIX create-if-absent: it fails rather than
                    # clobber, where replace() would overwrite silently.
                    try:
                        os.link(tmp, p)
                    except FileExistsError:
                        raise Conflict(key)
                    except OSError:
                        # gcsfuse has no hard links (ENOSYS), and `--remote` dev
                        # services run this store over one. O_EXCL reserves the name
                        # just as atomically; the write that follows is not atomic,
                        # but gcsfuse only publishes the object on close.
                        try:
                            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                        except FileExistsError:
                            raise Conflict(key)
                        with os.fdopen(fd, "wb") as f:
                            f.write(data)
            finally:
                tmp.unlink(missing_ok=True)
            # The metadata, beside the body; a write without any clears it, as a new object has none.
            side = self._meta_path(key)
            if meta: side.write_text(json.dumps(meta), encoding="utf-8")
            else: side.unlink(missing_ok=True)
        def _swap():
            with _SWAP: _do()
        await asyncio.to_thread(_do if gen is None else _swap)
        return _gen_of(data)

    def _meta_path(self, key): return self.root / f"{key}.json.meta"

    async def remove(self, key):
        def _do():
            self._path(key).unlink(missing_ok=True)
            self._meta_path(key).unlink(missing_ok=True)
        await asyncio.to_thread(_do)

    async def remove_prefix(self, prefix):
        if not prefix: raise ValueError("remove_prefix requires non-empty prefix")
        def _do():
            target = self.root / prefix
            if target.is_dir():
                import shutil
                shutil.rmtree(target)
        await asyncio.to_thread(_do)

    def _walk(self, *, prefix=None, glob=None):
        """Yield (key, path) for matching .json files."""
        if not self.root.exists(): return
        if glob is not None:
            paths = self.root.glob(f"{glob}.json")
        else:
            target = self.root / (prefix or "")
            paths = (target if target.is_dir() else self.root).rglob("*.json")
        for p in paths:
            key = str(p.relative_to(self.root).with_suffix("")).replace(os.sep, "/")
            if prefix and not key.startswith(prefix): continue
            yield key, p

    async def list_keys(self, *, prefix=None, glob=None):
        return await asyncio.to_thread(lambda: [k for k, _ in self._walk(prefix=prefix, glob=glob)])

    async def list_metas(self, *, prefix=None, glob=None):
        def _do():
            out = []
            for k, p in self._walk(prefix=prefix, glob=glob):
                try: out.append((k, json.loads(p.read_bytes())))
                except (json.JSONDecodeError, FileNotFoundError): pass
            return out
        return await asyncio.to_thread(_do)

    async def list_versions(self, *, prefix=None, meta=False):
        """Hashes the bytes, as `read_gen` does, so the two agree. Dev and test only."""
        def _do():
            out = {}
            for k, p in self._walk(prefix=prefix):
                try: v = _gen_of(p.read_bytes())
                except FileNotFoundError: continue
                if not meta:
                    out[k] = v
                    continue
                try: m = json.loads(self._meta_path(k).read_text(encoding="utf-8"))
                except (FileNotFoundError, ValueError): m = {}
                out[k] = (v, m if isinstance(m, dict) else {})
            return out
        return await asyncio.to_thread(_do)

    async def page(self, prefix, after=None, limit=50):
        def _do():
            keys = sorted(k for k, _ in self._walk(prefix=prefix) if after is None or k > after)
            out = []
            for k in keys[:limit]:
                try: out.append((k, json.loads((self.root / f"{k}.json").read_bytes())))
                except (json.JSONDecodeError, FileNotFoundError): pass
            return out, (keys[limit - 1] if len(keys) > limit else None)
        return await asyncio.to_thread(_do)


class _GCSStore:
    _STORAGE = "https://storage.googleapis.com"

    def __init__(self, url):
        bucket, _, prefix = url[5:].partition("/")
        self.bucket = bucket
        self.prefix = (prefix.rstrip("/") + "/") if prefix else ""

    def _name(self, key): return f"{self.prefix}{key}.json"
    def _obj(self, key): return quote(self._name(key), safe="")

    async def _req(self, method, url, **kw):
        kw.setdefault("headers", {}).update(await _gcs_auth())
        return await _gcs_client_get().request(method, url, **kw)

    async def read(self, key):
        return (await self.read_gen(key))[0]

    async def read_gen(self, key):
        r = await self._req("GET", f"{self._STORAGE}/storage/v1/b/{self.bucket}/o/{self._obj(key)}?alt=media")
        if r.status_code == 404: return None, None
        r.raise_for_status()
        return r.content, r.headers.get("x-goog-generation")

    async def write(self, key, data, meta=None, create=False, gen=None):
        info = {"name": self._name(key)}
        if meta: info["metadata"] = meta
        body = b"\r\n".join([
            b"--cycls", b"Content-Type: application/json; charset=UTF-8", b"",
            json.dumps(info).encode(),
            b"--cycls", b"Content-Type: application/json", b"",
            data,
            b"--cycls--", b"",
        ])
        # ifGenerationMatch=0 is "only if absent" — appended to the URL, not
        # passed as params=, which httpx would use to replace uploadType.
        url = f"{self._STORAGE}/upload/storage/v1/b/{self.bucket}/o?uploadType=multipart"
        if create: url += "&ifGenerationMatch=0"
        elif gen is not None: url += f"&ifGenerationMatch={gen or 0}"
        r = await self._req("POST", url,
            headers={"Content-Type": "multipart/related; boundary=cycls"}, content=body)
        if r.status_code == 412: raise Conflict(key, stale=gen is not None)
        r.raise_for_status()
        # The new object's generation, which `read_gen` reports as x-goog-generation. A reply without
        # it costs only that: the write has landed either way.
        try: return str(r.json().get("generation") or "") or None
        except Exception: return None

    async def remove(self, key):
        r = await self._req("DELETE", f"{self._STORAGE}/storage/v1/b/{self.bucket}/o/{self._obj(key)}")
        if r.status_code not in (200, 204, 404): r.raise_for_status()

    async def remove_prefix(self, prefix):
        if not prefix: raise ValueError("remove_prefix requires non-empty prefix")
        keys = await self.list_keys(prefix=prefix)
        await asyncio.gather(*[self.remove(k) for k in keys])

    async def _list(self, fields, *, prefix=None, glob=None):
        items, page_token = [], None
        while True:
            params = {"fields": fields}
            if glob is not None:
                params["matchGlob"] = f"{self.prefix}{glob}.json"
            else:
                params["prefix"] = f"{self.prefix}{prefix or ''}"
            if page_token: params["pageToken"] = page_token
            r = await self._req("GET", f"{self._STORAGE}/storage/v1/b/{self.bucket}/o", params=params)
            r.raise_for_status()
            data = r.json()
            items.extend(it for it in data.get("items", []) if it["name"].endswith(".json"))
            page_token = data.get("nextPageToken")
            if not page_token: break
        return items

    async def list_keys(self, *, prefix=None, glob=None):
        p, n = len(self.prefix), -len(".json")
        return [it["name"][p:n] for it in await self._list("items(name),nextPageToken", prefix=prefix, glob=glob)]

    async def list_metas(self, *, prefix=None, glob=None):
        p, n = len(self.prefix), -len(".json")
        return [(it["name"][p:n], it.get("metadata") or {})
                for it in await self._list("items(name,metadata),nextPageToken", prefix=prefix, glob=glob)]

    async def list_versions(self, *, prefix=None, meta=False):
        p, n = len(self.prefix), -len(".json")
        fields = "items(name,generation,metadata),nextPageToken" if meta else "items(name,generation),nextPageToken"
        items = await self._list(fields, prefix=prefix)
        if not meta:
            return {it["name"][p:n]: str(it.get("generation") or "") for it in items}
        return {it["name"][p:n]: (str(it.get("generation") or ""), it.get("metadata") or {}) for it in items}

    async def page(self, prefix, after=None, limit=50):
        params = {"fields": "items(name,metadata)", "prefix": f"{self.prefix}{prefix}", "maxResults": limit + 2}
        if after: params["startOffset"] = f"{self.prefix}{after}.json"   # inclusive: `after` itself is dropped below
        r = await self._req("GET", f"{self._STORAGE}/storage/v1/b/{self.bucket}/o", params=params)
        r.raise_for_status()
        p, n = len(self.prefix), -len(".json")
        items = [(it["name"][p:n], it.get("metadata") or {}) for it in r.json().get("items", [])
                 if it["name"].endswith(".json") and (after is None or it["name"][p:n] > after)]
        return items[:limit], (items[limit - 1][0] if len(items) > limit else None)


async def object_read(bucket, name):
    """An object's bytes and generation from the bucket itself, not a server's cached view of the
    volume: (None, None) when there is none."""
    r = await _gcs_client_get().get(f"{_GCSStore._STORAGE}/storage/v1/b/{bucket}/o/{quote(name, safe='')}?alt=media",
                                    headers=await _gcs_auth())
    if r.status_code == 404: return None, None
    r.raise_for_status()
    return r.content, r.headers.get("x-goog-generation")



def _store(url):
    if url.startswith("file://"): return _FileStore(url)
    if url.startswith("gs://"): return _GCSStore(url)
    raise ValueError(f"Unsupported URL: {url}")


class DB:
    def __init__(self, workspace, base=None):
        self._store = _store(f"{(base or workspace.base).rstrip('/')}/{workspace.path}")

    async def get(self, key, default=None):
        data = await self._store.read(key)
        return json.loads(data) if data is not None else default

    async def put(self, key, value, *, meta=None, create=False, gen=None):
        """`create=True` refuses to overwrite. `gen=` is compare-and-swap: the
        write lands only if the key is still at the version that was read, and
        raises `Conflict(stale=True)` otherwise. Both default off, so every
        existing caller keeps last-write-wins. Returns the new version, as
        `get_gen` would read it (None if the store did not say)."""
        if meta:
            bad = [(k, type(v).__name__) for k, v in meta.items() if not isinstance(v, str)]
            if bad: raise TypeError(f"meta values must be str; got non-string: {bad}")
        return await self._store.write(key, json.dumps(value).encode(), meta=meta, create=create, gen=gen)

    async def get_gen(self, key, default=None):
        """(value, version). Pass the version back to `put(gen=…)` to make the
        write conditional on nothing having changed. A missing key reads as
        version `""`, which only a `create` write satisfies."""
        data, gen = await self._store.read_gen(key)
        return (default if data is None else json.loads(data)), (gen or "")

    async def delete(self, target):
        if not target or target.startswith("/") or ".." in target.split("/"):
            raise ValueError(f"invalid delete target: {target!r}")
        if target.endswith("/"):
            await self._store.remove_prefix(target)
        else:
            await self._store.remove(target)

    async def items(self, *, prefix=None, glob=None, limit=None, where=None):
        """`where(key)` drops keys before `limit` counts them, so a skipped key never takes a kept one's place."""
        keys = sorted(await self._store.list_keys(prefix=prefix, glob=glob))
        if where is not None: keys = [k for k in keys if where(k)]
        if limit is not None: keys = keys[:limit]
        gate = asyncio.Semaphore(FETCH_WIDTH)   # a wide prefix is one GET per key
        async def _fetch(k):
            async with gate:
                data = await self._store.read(k)
            return None if data is None else (k, json.loads(data))
        for r in await asyncio.gather(*[_fetch(k) for k in keys]):
            if r is not None: yield r

    async def scan(self, *, prefix=None, glob=None):
        """Yield (key, meta) — `meta` is object-storage custom-meta or, on local
        FS, the body. `glob` uses `*` to match non-`/`."""
        for k, m in sorted(await self._store.list_metas(prefix=prefix, glob=glob)):
            yield k, m

    async def versions(self, *, prefix=None, meta=False):
        """{key: version} under `prefix` from one listing, no bodies read — how an open
        app finds out cheaply whether anything changed since it last looked. With `meta`,
        {key: (version, meta)}: what each row was written with, in the same listing."""
        return await self._store.list_versions(prefix=prefix, meta=meta)

    async def page(self, prefix, *, after=None, limit=50):
        """One page of `prefix`'s keys in key order, from just after `after`: ([(key, meta)], the next page's
        `after`, or None at the end). One LIST on object storage."""
        return await self._store.page(prefix, after, limit)

    async def keys(self, *, prefix=None, glob=None):
        """Key names only. Unlike `scan`, reads no bodies — so a file this
        process cannot decode is still listed, and still deletable."""
        return sorted(await self._store.list_keys(prefix=prefix, glob=glob))
