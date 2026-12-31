"""Agent — App flavor that serves the Cycls chat product.

Wraps a streaming chat handler in a full FastAPI service: themes, Clerk JWT auth,
sessions, share links, OG images, transcription. Subclasses App and composes its
chat-product ASGI app via the existing extra_routers hook.
"""
import importlib.resources
from pathlib import Path

from fastapi import APIRouter

from cycls._app.main import App, _make_decorator, _serve
from .web.routers import install_routers
from .web import Web, web, Config
from .web.server import PassMetadata
from .tools import TRASH_MOUNT, SHIMS_MOUNT

CYCLS_PATH = importlib.resources.files('cycls')


class _Routes:
    """agent.server — route registrations as plain data, replayed onto a real
    APIRouter where the app is built, so no fastapi instances cross the pickle boundary."""
    _methods = {"api_route", "get", "post", "put", "delete", "patch",
                "head", "options", "trace", "websocket"}

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name not in self._methods:
            raise AttributeError(name)
        def decorator(*args, **kwargs):
            def register(fn):
                self.calls.append((name, args, kwargs, fn))
                return fn
            return register
        return decorator

    def replay(self, router):
        for name, args, kwargs, fn in self.calls:
            getattr(router, name)(*args, **kwargs)(fn)
        return router


class Agent(App):
    _base_pip = [*App._base_pip, "resvg-py", "anthropic", "openai", "python-dotenv", "mcp==2.1.1",
                 # what every agent's bash reaches for (746 chats read, 2026-11-26), pinned to the set tested together;
                 # anything rarer installs on demand, under the pip stand-in's limit; SVG to PNG is resvg-py's
                 "python-docx==1.2.0", "openpyxl==3.1.5", "python-pptx==1.0.2", "pymupdf==2.2", "pdfplumber==0.11.11",
                 "pypdf==7.2.0", "weasyprint==70.0", "markdown==3.11.4", "pillow==13.0.0", "pillow-heif==1.9.0",
                 "beautifulsoup4==4.15.0", "requests==2.34.2", "pyyaml==6.0.4", "pandas==3.1.1",
                 "arabic-reshaper==3.1.0", "python-bidi==0.6.12", "hijridate==2.6.0", "hijri-converter==2.3.1"]
    _base_apt = [*App._base_apt, "fonts-noto-core", "fonts-inter", "poppler-utils", "ripgrep", "jq", "curl",
                 "file", "unzip", "zip", "procps", "libpango-1.0-0", "libpangoft2-1.0-0", "fontconfig"]
    _base_run = [f"mkdir -p {TRASH_MOUNT} {SHIMS_MOUNT}"]   # bwrap can't mkdir bind targets inside its ro root

    def __init__(self, func, name, web=None, image=None, memory="1Gi", volumes=None,
                 cpu=None, concurrency=None, timeout=3600, max_instances=None):
        if not volumes or "/workspace" not in volumes:
            raise ValueError(
                "agents keep chat state on a volume mounted at '/workspace' — add "
                "volumes={'/workspace': cycls.Volume('<name>')} to the decorator "
                "(existing agents: the volume shown by `cycls volume ls`)")
        if web is None:
            web = Web()
        if web._workspaces and web._auth is None:
            raise ValueError("Web().workspaces() requires Web().auth(...) — "
                             "workspaces are keyed on the authenticated user")
        self.theme = web._theme
        self.copy_public = web._copy_public
        self.server = _Routes()
        brand = {loc: PassMetadata(name=d.get("name", ""), description=d.get("description", ""),
                                   logo=d.get("logo", ""), brand=d.get("brand", ""))
                 for loc, d in web._brand.items()} or None
        self.config = Config(
            name=name, title=web._title, pass_metadata=brand,
            auth=web._auth is not None, cms=web._cms, analytics=web._analytics,
            notifications=web._notifications, routines=web._routines,
            import_chats=web._import_chats and web._auth is not None,
            suggestions=web._suggestions, affiliate=web._affiliate, mobile_app=web._mobile_app, plans=web._plans,
            transcription=web._voice,
            max_upload=web._max_upload, workspaces=web._workspaces,
            seo=web._seo, head=web._head, favicon=web._favicon, og=web._og_url, accent=web._accent,
            colors=web._colors, explore=web._explore,
            explore_enabled=bool(web._explore or (web._cms or {}).get("explore")),
            examples=web._examples, examples_enabled=bool(web._examples or (web._cms or {}).get("examples")),
            apps_catalog=bool(web._apps), delegation=web._delegation,
        )
        self.config._og_image = web._og_bytes
        self.config._fonts = web._fonts
        self._iap = web._iap
        self._on_run = web._on_run
        self.connectors = web._connectors
        self.apps_folder = web._apps

        # Merge Web's copy_public files under public/. App.__init__ adds
        # the cycls source tree on top.
        image = dict(image or {})
        image["copy"] = {**image.get("copy", {}), **{f: f"public/{f}" for f in self.copy_public}}
        if web._apps and not web._apps.startswith("/"):   # beside the agent: shipped where the server reads it
            image["copy"].setdefault(web._apps, web._apps)

        super().__init__(
            func=func,
            name=name,
            image=image,
            memory=memory,
            auth=web._auth,
            volumes=volumes,
            cpu=cpu, concurrency=concurrency, timeout=timeout, max_instances=max_instances,
        )
        self.config.name = self.name

    def _sync_config_pk(self, prod):
        if self._auth_provider is None:
            return
        resolved = self._auth_provider.resolve(prod)
        if "pk" in resolved:
            self.config.pk = resolved["pk"]
            self.config.one_tap = bool(resolved.get("one_tap"))

    def _routers(self):
        """State routers (chats, files, share) require auth to be meaningful.
        Agents without auth skip them entirely — no silent 401s on unused endpoints."""
        server = self.server
        routers = [lambda app, auth: app.include_router(server.replay(APIRouter()))]
        if self._auth_provider is not None:
            cycls_app = self
            volume = Path(self.config.volume)
            routers.insert(0, lambda app, auth: install_routers(
                cycls_app, app, auth, volume, cycls_app.storage))
        return routers

    def _prepare_func(self, prod):
        self.prod = prod
        self._sync_config_pk(prod)
        self.config.set_prod(prod)
        self.config.public_path = f"cycls/_agent/web/themes/{self.theme}"
        user_func, config, name = self.user_func, self.config, self.name
        routers = self._routers()
        provider = self._auth_provider
        iap = self._iap
        on_run = self._on_run   # bound as a local: the runner closure ships by value

        def runner(port):
            from dotenv import load_dotenv
            load_dotenv()
            print(f"\n🔨 {name} => http://localhost:{port}\n")
            _serve(web(user_func, config, extra_routers=routers, auth=provider, iap=iap,
                       on_run=on_run), port)

        self.func = runner

    def remote(self, *args, **kwargs):
        from cycls._function.remote import RemoteError
        raise RemoteError("live cloud dev for agents isn't wired yet — "
                          "use `cycls run` (Docker) or `cycls deploy`")

    def _local(self, port=8080):
        print(f"Starting local server at localhost:{port}")
        self.prod = False
        self._sync_config_pk(False)
        self.config.set_prod(False)
        self.config.public_path = str(CYCLS_PATH.joinpath(f"_agent/web/themes/{self.theme}"))
        import uvicorn
        uvicorn.run(web(self.user_func, self.config, extra_routers=self._routers(),
                        auth=self._auth_provider, iap=self._iap, on_run=self._on_run),
                    host="0.0.0.0", port=port)


agent = _make_decorator(Agent)
