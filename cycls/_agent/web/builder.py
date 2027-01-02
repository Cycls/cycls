"""cycls.Web — fluent immutable builder for chat UI / web surface config.

Holds auth, title, theme, billing plan, analytics, and public static files.
Passed to `@cycls.agent(web=...)` as a single composed object, or equivalent
fields can be passed directly on `@cycls.agent` for the simple case —
`web=` and direct chat kwargs are mutually exclusive.
"""
import base64
import mimetypes
import re
from pathlib import Path
from typing import List, Optional

from cycls._app.auth import JWT


THEMES = ["default", "dev"]
PAY_MARKS = {"apple_pay", "google_pay", "visa", "mastercard"}   # the official marks the plans window ships


class PostHog:
    """Analytics provider: PostHog product analytics. `events` narrows which
    canonical events reach it (default: all); `key`/`host` override the
    built-in project."""
    def __init__(self, key: Optional[str] = None, host: Optional[str] = None,
                 events: Optional[list] = None):
        self.spec = {"provider": "posthog"}
        if key: self.spec["key"] = key
        if host: self.spec["host"] = host
        if events: self.spec["events"] = list(events)


class GTM:
    """Analytics provider: Google Tag Manager. Injects the container into
    every page; the chat client pushes the routed events to the dataLayer
    under their canonical names."""
    def __init__(self, container_id: str, events: Optional[list] = None):
        if not re.fullmatch(r"GTM-[A-Z0-9]{4,10}", container_id):
            raise ValueError(f"not a GTM container id: {container_id!r}")
        self.spec = {"provider": "gtm", "id": container_id}
        if events: self.spec["events"] = list(events)


class OneSignal:
    """Push provider: OneSignal web push. The permission prompt is the SDK's
    own corner card; when it shows is the platform's call
    (docs/notes/engagement.md)."""
    def __init__(self, app_id: str):
        if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", app_id):
            raise ValueError(f"not a OneSignal app id: {app_id!r}")
        self.spec = {"provider": "onesignal", "app_id": app_id}


class WebPush:
    """Push provider: Web Push from the agent's own server, to the browsers people turn it on in. No provider: the key
    pair is VAPID_PRIVATE_KEY's (docs/rfc-notifications.md, Devices). Listed first, it reaches the browsers; a phone
    app's provider after it (cycls.OneSignal) reaches phones only."""
    def __init__(self):
        self.spec = {"provider": "webpush"}


def _font(path) -> bytes:
    """A font file's bytes, read at build time; a missing file or one that isn't a font fails the build."""
    from cycls._agent.video.fonts import read
    p = Path(path).expanduser()
    if not p.is_file() or not read(p.read_bytes()):
        raise ValueError(f"not a TrueType or OpenType font: {path}")
    return p.read_bytes()


def _asset(value: str) -> str:
    """Inline an image at build time: SVG paths as markup, PNG/JPG/WebP paths
    as data URIs (keep raster logos small — they ride the page config). Raw
    markup, URLs, and data: URIs pass through. Missing paths fail the build."""
    if value.lstrip().startswith("<") or value.startswith(("http://", "https://", "data:")):
        return value
    p = Path(value)
    if not p.is_file():
        raise ValueError(f"asset not found: {value}")
    if p.suffix.lower() == ".svg":
        return p.read_text(encoding="utf-8")
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode()}"


class Web:
    def __init__(self):
        self._auth: Optional[JWT] = None
        self._iap = None
        self._title: Optional[str] = None
        self._theme: str = "default"
        self._cms: Optional[dict] = None
        self._analytics: Optional[list] = None
        self._notifications: Optional[list] = None
        self._routines: Optional[list] = None
        self._import_chats: bool = False
        self._on_run = None
        self._suggestions: bool = False
        self._affiliate: Optional[str] = None
        self._mobile_app: Optional[dict] = None
        self._plans: Optional[dict] = None
        self._voice = None
        self._max_upload: int = 512
        self._copy_public: List[str] = []
        self._workspaces: Optional[str] = None
        self._brand: dict = {}                    # locale → {name, description, logo}
        self._seo: Optional[dict] = None
        self._head: Optional[str] = None
        self._explore: Optional[list] = None
        self._examples: Optional[dict] = None
        self._gtm: Optional[str] = None
        self._og_bytes: Optional[bytes] = None
        self._og_url: Optional[str] = None
        self._favicon: Optional[str] = None
        self._accent: Optional[str] = None
        self._fonts: list = []
        self._colors: Optional[dict] = None
        self._connectors: list = []
        self._apps: Optional[str] = None
        self._delegation: Optional[dict] = None

    def _copy(self, **updates):
        new = Web.__new__(Web)
        new.__dict__ = {**self.__dict__, **updates}
        return new

    def iap(self, config):
        """Apple In-App Purchase entitlements (see cycls.AppleIAP)."""
        return self._copy(_iap=config)

    def auth(self, provider: Optional[JWT]):
        if provider is not None and not isinstance(provider, JWT):
            raise TypeError(
                f"auth must be a cycls.JWT instance or None; got {type(provider).__name__}"
            )
        return self._copy(_auth=provider)

    def title(self, text: str):
        return self._copy(_title=text)

    def theme(self, name: str):
        if name not in THEMES:
            raise ValueError(f"Unknown theme: {name}. Available: {THEMES}")
        return self._copy(_theme=name)

    def cms(self, *, brand: Optional[str] = None, explore: Optional[str] = None,
            connectors: Optional[str] = None, examples: Optional[str] = None, apps: Optional[str] = None,
            token: Optional[str] = None):
        """Pull branding, the explore menu, the connector directory copy and/or the example gallery from
        any CMS: plain GET URLs returning the contract JSON (title/title_ar/description/description_ar/
        icon_svg; {"agents": [...]} for explore; {"connectors": [...]} for connectors; {"pills": [{"label":
        {"en", "ar"}, "cards": [{"share"} | {"video", "title"}]}]} for examples, what
        cms.cycls.ai/site/examples/{agent} serves; a card may describe itself instead — {share, title, prompt, kind,
        template, thumbnail}, what cms.cycls.ai/site/gallery/{agent} serves from its library; {"apps": [{slug, title,
        description, category, icon, picture, featured}]} for `.apps()`'s gallery, what cms.cycls.ai/site/apps/{agent}
        serves), optional bearer `token`. What the code declares wins,
        piece by piece — `.brand()`, `.explore()`, `.examples()`, and each field a cycls.OAuth2/cycls.Key
        sets for itself."""
        cms = {k: v for k, v in (("brand", brand), ("explore", explore), ("connectors", connectors),
                                 ("examples", examples), ("apps", apps), ("token", token)) if v}
        return self._copy(_cms=cms or None)

    def brand(self, locale="en", *, name=None, description=None, logo=None, brand=None, og=None, favicon=None,
              accent=None, fonts=None):
        """Static branding, from code instead of a CMS. `name`, `description`,
        `logo` (the agent icon shown in the chat hero) and `brand` (the wordmark
        shown in the nav bar; falls back to the Cycls logo when unset) are per
        locale — repeat with `locale="ar"` for Arabic. `og` (social card, path
        or URL) and `favicon` apply globally. Image paths are read at build time
        (SVG inlined, PNG/JPG as data URIs), so assets don't need to ship with
        the container. The cards the agent draws for its public links (and its
        own, without `og`) carry its icon, names and wordmark, in `accent` (the
        colour rising from below) and `fonts`: font files, read at build time
        too, one face for Latin and one for Arabic headlines (else Inter and
        IBM Plex Sans Arabic) — so a licensed font ships with the agent alone.
        The same faces are the page's primary font: the agent's name and its
        greeting on the welcome screen."""
        cur = {**self._brand.get(locale, {})}
        if name is not None: cur["name"] = name
        if description is not None: cur["description"] = description
        if logo is not None: cur["logo"] = _asset(logo)
        if brand is not None: cur["brand"] = _asset(brand)
        updates = {"_brand": {**self._brand, locale: cur}}
        if og is not None:
            if og.startswith(("http://", "https://")):
                updates["_og_url"] = og
            else:
                p = Path(og)
                if not p.is_file(): raise ValueError(f"og image not found: {og}")
                updates["_og_bytes"] = p.read_bytes()
        if favicon is not None: updates["_favicon"] = _asset(favicon)
        if accent is not None: updates["_accent"] = accent
        if fonts is not None: updates["_fonts"] = [_font(f) for f in fonts]
        return self._copy(**updates)

    def colors(self, *, primary=None, secondary=None, primary_dark=None, secondary_dark=None):
        """Theme accent colors (any CSS color). `primary` drives highlights and
        active states, `secondary` chips and bubbles; the `_dark` variants
        override dark mode (default: same as light)."""
        cur = {**(self._colors or {})}
        for k, v in (("primary", primary), ("secondary", secondary),
                     ("primary_dark", primary_dark), ("secondary_dark", secondary_dark)):
            if v is not None: cur[k] = v
        return self._copy(_colors=cur)

    def seo(self, *, title=None, description=None):
        """Page/SEO copy when it should differ from the brand — the <title>
        tag, meta + og description. Defaults derive from the `en` brand."""
        cur = {**(self._seo or {})}
        if title is not None: cur["title"] = title
        if description is not None: cur["description"] = description
        return self._copy(_seo=cur)

    def head(self, html: str):
        """Append raw HTML to <head> — site verification, custom meta,
        anything the other knobs don't cover. Repeatable."""
        return self._copy(_head=(self._head or "") + html)

    def explore(self, *agents: dict):
        """Static explore menu (the agents dropdown). Each entry:
        {"name", "url", "logo"?, "name_ar"?, "description"?, "description_ar"?}.
        Overrides the CMS list; with neither, the menu is hidden."""
        out = []
        for a in agents:
            out.append({
                "slug": a.get("slug") or (a.get("name") or a.get("title", "")).lower().replace(" ", "-"),
                "title": a.get("name") or a.get("title", ""),
                "title_ar": a.get("name_ar") or a.get("title_ar"),
                "description": a.get("description", ""),
                "description_ar": a.get("description_ar"),
                "icon_svg": _asset(a["logo"]) if a.get("logo") else None,
                "link": a.get("url") or a.get("link", ""),
            })
        return self._copy(_explore=out)

    def examples(self, shares):
        """Curated example gallery on the empty-chat screen — share URLs of
        real conversations minted by this agent, grouped by category pill:
        `{"Landing pages": [share_url, ...], ...}`, or a flat list for a
        single uncategorized grid. A tuple key gives the pill both locales:
        `{("Data analysis", "تحليل البيانات"): [...]}` — (en, ar), same as
        the explore menu's title/title_ar. Resolved server-side at
        GET /examples (title, prompt, artifact); the FE renders each card's
        artifact through the canvas. Requires auth (shares live in
        workspaces)."""
        if isinstance(shares, (list, tuple)):
            shares = {"": list(shares)}
        if not isinstance(shares, dict) or not all(
                isinstance(v, (list, tuple)) for v in shares.values()):
            raise TypeError("examples takes {category: [share_url, ...]} or [share_url, ...]")

        def entry(e):
            # Two kinds of card: a share URL (artifact card — Use prompt /
            # View), or {"video": url, "title": ...} (tutorial card — a muted
            # looping preview with one Watch action playing it in-page). The
            # video is a direct mp4/webm URL, e.g. /public/... or a CDN. Either
            # may name a `thumbnail`: the picture the card shows instead.
            if isinstance(e, str):
                return {"share": e}
            pic = {"thumbnail": e["thumbnail"]} if isinstance(e, dict) and isinstance(e.get("thumbnail"), str) else {}
            if isinstance(e, dict) and isinstance(e.get("video"), str) and "share" not in e:
                out = {"video": e["video"], **pic}
                if isinstance(e.get("title"), str):
                    out["title"] = e["title"]
                return out
            if isinstance(e, dict) and isinstance(e.get("share"), str) and "video" not in e:
                return {"share": e["share"], **pic}
            raise TypeError(
                "an example entry is a share URL (artifact card) or "
                f"{{'video': url, 'title': ...}} (tutorial card), not both; got {e!r}")

        out = []
        for k, v in shares.items():
            label, label_ar = k if isinstance(k, tuple) else (k, None)
            out.append({"label": label, "label_ar": label_ar, "urls": [entry(e) for e in v]})
        return self._copy(_examples=out or None)

    def connectors(self, *oauths):
        """Connectors the directory offers and the connect routes serve (cycls.OAuth2). A name is the key of its
        grants and settings, so two connectors may not share one."""
        out = {o.name: o for o in self._connectors}
        for o in oauths:
            if out.setdefault(o.name, o) is not o:
                raise ValueError(f"two connectors are named {o.name!r}: give one of them another name")
        return self._copy(_connectors=list(out.values()))

    def delegation(self, callers, *, tools=(), timeout=300):
        """Other Cycls agents that may consult this one, by deployment name (required: no list, no consults), and
        which of its own tools such a run may use besides web search: read-only ones. A consult stops at `timeout`
        seconds, or sooner when its caller waits less or hangs up. The callers hold the same Cycls key; see
        `cycls.AgentRef` for their side."""
        if isinstance(callers, str) or not callers:
            raise ValueError("Web.delegation needs the agents allowed to consult this one, e.g. callers=['super']")
        return self._copy(_delegation={"callers": list(callers), "tools": list(tools), "timeout": timeout})

    def apps(self, folder: str):
        """Ready-made apps a workspace admin installs from the Apps panel (docs/notes/apps.md, "Ready-made apps"): a
        folder of built bundles, one per slug, as build_app writes them. A relative folder ships in the image; a
        volume's mount path ("/apps") is read live, so an app put there needs no redeploy. What the gallery says
        about each comes from `.cms(apps=…)`, else from its app.json."""
        if not isinstance(folder, str) or not folder.strip() or ".." in Path(folder).parts:
            raise ValueError(f'apps(folder) is a folder beside the agent or a volume\'s mount path, like "/apps": got {folder!r}')
        return self._copy(_apps=Path(folder).as_posix())   # a str: the agent is pickled where it is deployed

    def analytics(self, *providers):
        """Analytics as plugins: one canonical event pipe in the client,
        fanned out to provider objects (cycls.PostHog, cycls.GTM), each
        optionally scoped to an `events` allowlist. `.analytics(True)` is
        shorthand for the PostHog default; `False`/empty disables."""
        if providers == (True,):
            return self._copy(_analytics=[PostHog().spec])
        if providers in ((), (False,)):
            return self._copy(_analytics=None)
        specs = [p.spec if hasattr(p, "spec") else dict(p) for p in providers]
        return self._copy(_analytics=specs or None)

    def on_run(self, fn):
        """Called once when a run ends, with the run record plus `chat_id`. Fires
        on every terminal status — a run that finished, was stopped, was
        interrupted or failed. What happens next is yours: push, email, a webhook,
        a row in a table. Exceptions are logged and never reach the run."""
        return self._copy(_on_run=fn)

    def notifications(self, *providers):
        """Push notifications as plugins (cycls.WebPush, cycls.OneSignal). The SDK owns the
        prompt UI and the subscription handshake; who gets pushed, and when,
        is the platform's job. Empty or False disables."""
        if providers in ((), (False,)):
            return self._copy(_notifications=None)
        specs = [p.spec if hasattr(p, "spec") else dict(p) for p in providers]
        return self._copy(_notifications=specs or None)

    def routines(self, *examples: dict):
        """Routines (docs/rfc-routines.md): the agent does a job on its own, on a schedule, in a new chat each run. Each
        example: {"name", "name_ar", "prompt", "prompt_ar", "icon"}, its prompt put in the message box ([a blank]
        selected first), its icon a connector's name for its logo or one of the client's icons; with none, a few
        general ones. Off by default."""
        keys = ("name", "name_ar", "prompt", "prompt_ar", "icon")
        return self._copy(_routines=[{k: str(e[k]) for k in keys if e.get(k)} for e in examples] or [
            {"name": "News on a topic", "name_ar": "أخبار موضوع", "icon": "globe",
             "prompt": "Every morning at 8, send me what is new about [topic].",
             "prompt_ar": "كل صباح الساعة 8 أرسل لي الجديد عن [الموضوع]"},
            {"name": "Weekly files summary", "name_ar": "ملخص الملفات الأسبوعي", "icon": "folder",
             "prompt": "Every Sunday, sum up what changed in my files last week.",
             "prompt_ar": "كل أحد لخّص لي ما تغيّر في ملفاتي خلال الأسبوع الماضي"}])

    def suggestions(self, on: bool = True):
        """Show the prompt-starter suggestions on the empty-chat screen. Off by default."""
        return self._copy(_suggestions=on)

    def affiliate(self, api_key: str):
        """Enable affiliate/referral tracking with this provider API key (e.g.
        a Rewardful key). Injected into the page config; the FE loads the tracker
        and reports conversions on checkout. Off when unset."""
        return self._copy(_affiliate=api_key)

    def mobile_app(self, *, ios: Optional[str] = None, android: Optional[str] = None):
        """Point phone visitors to the Cycls app, each browser's own way first: Safari's
        banner (App Store link), Chrome's install sheet (Play link, via a web manifest),
        and a bar under the header everywhere else. Store URLs."""
        links = {k: v for k, v in (("ios", ios), ("android", android)) if v}
        for v in links.values():
            if not v.startswith("https://"):
                raise ValueError(f"not a store link: {v!r}")
        return self._copy(_mobile_app=links or None)

    def plans(self, *, pay=(), currency=None, words=None, agents=False):
        """How the plans window shows what checkout sells. `pay`: the ways checkout takes payment, shown
        under its button as each brand's official mark, in this order: "apple_pay", "google_pay", "visa",
        "mastercard". List only what it takes. `currency`: ("SAR", 3.75) shows each price also in a local
        currency, at that fixed rate. `words`: names, one-liners and features in other languages, by the
        billing provider's slug for each plan and feature: {"pro": {"ar": {"name": "برو", "description": ...}}}.
        `agents`: True when one subscription covers every agent in the explore menu (they share one billing
        account): beside the choice the window shows their marks, each named on hover, a place for the ones
        to come, and the first three features of the plan chosen."""
        unknown = set(pay) - PAY_MARKS
        if unknown:
            raise ValueError(f"no mark for {sorted(unknown)}; known: {sorted(PAY_MARKS)}")
        if currency is not None and not (isinstance(currency[0], str) and len(currency[0]) == 3 and currency[1] > 0):
            raise ValueError(f'currency is ("SAR", 3.75): a code and a positive rate; got {currency!r}')
        return self._copy(_plans={"pay": list(pay), "currency": list(currency) if currency else None, "words": words or None,
                                  "agents": bool(agents)})

    def voice(self, model, *, base_url: Optional[str] = None, api_key: Optional[str] = None,
              headers: Optional[dict] = None):
        """The model that makes the mic's recordings words, on the server: the browser sends the audio and gets
        back only the text. What LLM.transcribe takes ("humain/<model>", "elevenlabs/<model>", or "cycls/<function>",
        one you deployed), or any service that speaks OpenAI's audio transcriptions API, set as cycls.LLM is: "vendor/model", `base_url` for any but OpenAI, `api_key` (else VENDOR_API_KEY from the server's
        environment) and `headers` for an endpoint that authenticates otherwise. Unset, it is
        "openai/gpt-4o-transcribe" whenever OPENAI_API_KEY is there; False turns the mic off."""
        if model is False:
            return self._copy(_voice=False)
        if not (isinstance(model, str) and "/" in model):
            raise ValueError(f'voice is "vendor/model", like "openai/gpt-4o-transcribe"; got {model!r}')
        if base_url is None and not model.startswith(("openai/", "cycls/")):
            raise ValueError(f"voice {model!r}: give base_url, the service's address")
        return self._copy(_voice={"model": model, "base_url": base_url, "api_key": api_key,
                                  "headers": dict(headers) if headers else None})

    def import_chats(self):
        """A button that brings a person's chats from Claude or ChatGPT (docs/notes/import-chats.md): they upload the
        export they downloaded there, and each chat is in their list under its old name and date. No model takes part.
        Off by default. Requires `auth(...)`: the chats are kept for one person."""
        return self._copy(_import_chats=True)

    def workspaces(self, create: str = "member"):
        """Enable multi-workspace mode (docs/workspaces.md): every user gets a
        personal workspace, orgs get shared team workspaces with role-based
        access; the active one is selected per request via the `X-Workspace`
        header. Requires `auth(...)`. `create` sets who may create team
        workspaces: "member" (default) or "admin" (org admins only)."""
        if create not in ("member", "admin"):
            raise ValueError(f'workspaces create must be "member" or "admin"; got {create!r}')
        return self._copy(_workspaces=create)

    def max_upload(self, mb: int):
        """Per-file upload cap in MB (default 512). Enforced server-side and
        pre-checked client-side so oversized files fail fast."""
        return self._copy(_max_upload=mb)

    def copy_public(self, *files: str):
        return self._copy(_copy_public=list(files))
