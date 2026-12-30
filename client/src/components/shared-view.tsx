import { useEffect, useState, useCallback, useMemo } from "react";
import { MessageBubble } from "./message";
import { CyclsLogo } from "./cycls-logo";
import { Icon } from "./icon";
import { useFileContent, CanvasDoc, designKind, TabGlyph, HEAD_BTN, type CanvasFile } from "./canvas";
import { isHtml, isComposition, isDesignEditor, isRenderable, saveBlob, shownName } from "./canvas-utils";
import { FileTile } from "./parts/file-part";
import { SmallFileTile } from "./parts/step-part";
import { uiDir } from "./routine-card";
import { AppBanner } from "./app-banner";
import type { Message } from "../hooks/use-chat";
import { encPath, type OfficeEditorApi, type SheetsOpened } from "../hooks/use-files";
import { useMediaQuery } from "../hooks/use-media-query";
import { t, getLang } from "../lib/i18n";
import { track } from "../lib/analytics";
import { cn } from "../lib/utils";

interface Author {
  author_name?: string;
  author_image_url?: string;
  author_org_name?: string;
  author_org_image_url?: string;
  shared_at?: string;
}

interface ChatShare extends Author {
  type: "chat";
  id: string;
  title: string;
  messages: Message[];
}

interface FileShare extends Author {
  type: "file";
  path: string;
  url: string;
}

// A shared page is laid out as the app is, mirrored by the reader's language: in Arabic the chat on the right and the
// canvas on the left, the bar's logo on the right; the text inside (messages, documents, names) takes its own direction.
export function SharedView({ getToken, signedIn, onSignIn, agent }: {
  getToken?: () => Promise<string | null>;
  signedIn?: boolean;
  onSignIn?: () => void;
  agent?: string;   // the agent's name in the reader's language, for the way in
} = {}) {
  const [data, setData] = useState<ChatShare | FileShare | null>(null);
  const [error, setError] = useState<{ message: string; signIn: boolean } | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    // /shared/<user>/<token> is the SPA route; JSON lives at /share/<user>/<token>/data.
    // Org-scoped shares need the viewer's bearer so the backend can match `audience: "org:<id>"`
    // against the requester's org_id. Public shares ignore the bearer.
    // Re-runs when the viewer signs in, so a 401 recovers without a reload.
    let cancelled = false;
    setError(null);
    setLoading(true);
    (async () => {
      try {
        const headers: Record<string, string> = {};
        if (getToken) {
          const token = await getToken();
          if (token) headers.Authorization = `Bearer ${token}`;
        }
        const res = await fetch(
          `${window.location.pathname.replace("/shared/", "/share/")}/data${window.location.search}`,
          { headers },
        );
        // 401 is the recoverable one: the link is fine, we just don't know who
        // you are. 403 means we do, and it isn't for you.
        // Signed in already, a 401 is no reason to ask again.
        if (res.status === 401 && !signedIn) throw new Error("SIGN_IN");
        if (res.status === 401 || res.status === 403) throw new Error(t("shareNotYours"));
        if (res.status === 404) throw new Error(t("shareNotFound"));
        if (!res.ok) throw new Error(t("shareLoadFailed"));
        const d = (await res.json()) as ChatShare | FileShare;
        if (cancelled) return;
        setData(d);
        if (d.type === "chat") {
          document.title = d.title ? `Cycls | ${d.title}` : "Cycls";
        } else {
          document.title = `Cycls | ${shownName(d.path.split("/").pop() || d.path)}`;
        }
        track("share_viewed", {
          type: d.type,
          chat_id: d.type === "chat" ? d.id : undefined,
          file: d.type === "file" ? d.path : undefined,
          // Gallery traffic (?example=1) vs organic user-to-user shares.
          example: new URLSearchParams(window.location.search).has("example"),
          artifacts: d.type === "chat" ? canvasArtifacts(d.messages).length : 1,
          signed_in: !!signedIn,
          share_url: window.location.href,
          author_name: d.author_name,
          org_name: d.author_org_name,
          referrer: document.referrer || null,
        });
      } catch (err) {
        if (cancelled) return;
        const msg = err instanceof Error ? err.message : String(err);
        setError(msg === "SIGN_IN"
          ? { message: t("shareSignInToView"), signIn: true }
          : { message: msg, signIn: false });
        track("share_view_failed", { share_url: window.location.href, error: msg });
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [getToken, signedIn]);

  if (loading) {
    return (
      <ShareFrame header={<ShareHeader signedIn={signedIn} agent={agent} onSignIn={onSignIn} />}>
        <div className="flex flex-1 items-center justify-center text-muted-foreground text-sm">{t("loading")}</div>
      </ShareFrame>
    );
  }

  if (error) {
    return (
      <ShareFrame header={<ShareHeader signedIn={signedIn} agent={agent} onSignIn={onSignIn} />}>
      <div className="flex flex-1 flex-col items-center justify-center gap-3 px-6 text-center">
        <div className="text-muted-foreground text-sm">{error.message}</div>
        {error.signIn && onSignIn && (
          <button
            onClick={onSignIn}
            className="cursor-pointer rounded-lg bg-foreground px-3 py-1.5 text-sm font-medium text-background"
          >
            {t("signIn")}
          </button>
        )}
      </div>
      </ShareFrame>
    );
  }

  if (!data) return null;
  if (data.type === "file") return <SharedFile share={data} getToken={getToken} signedIn={signedIn} agent={agent} onSignIn={onSignIn} />;
  return <SharedChat share={data} getToken={getToken} signedIn={signedIn} agent={agent} onSignIn={onSignIn} />;
}

// Canvas artifacts the conversation produced, in order — same derivation the
// live chat uses for file cards (message.tsx groupKind).
export function canvasArtifacts(messages: Message[]) {
  const out: string[] = [];
  for (const m of messages)
    for (const p of m.parts || [])
      if (p.type === "step" && p.tool_name === "Canvas" && p.step && p.ok !== false && !out.includes(p.step))
        out.push(p.step);
  return out;
}

// Chat share: the conversation with its output, as the app shows it: the chat with one bar over it (the logo, the
// chat's name, who shared it, the way in), every artifact open as a tab of the canvas beside it (the last one in view),
// and where the app's message box is, the one way to go on: continue this conversation.
function SharedChat({ share, getToken, signedIn, agent, onSignIn }: { share: ChatShare; getToken?: () => Promise<string | null>; signedIn?: boolean; agent?: string; onSignIn?: () => void }) {
  const params = new URLSearchParams(window.location.search);
  // Curated example (?example=1): product showcase, not user content — no
  // author chrome. Regular shares keep their attribution.
  const isExample = params.has("example");
  const isDesktop = useMediaQuery("(min-width: 1024px)");
  const artifacts = useMemo(() => canvasArtifacts(share.messages), [share.messages]);
  const [tabs, setTabs] = useState<string[]>(artifacts);
  // ?open= deep-links a file (activates everywhere); otherwise the final
  // artifact is active on desktop, and mobile keeps the transcript first
  // (file cards open the pane).
  const [active, setActive] = useState<string | null>(() =>
    params.get("open")
    || (window.matchMedia("(min-width: 1024px)").matches ? artifacts[artifacts.length - 1] || null : null));

  const openFromCard = (p: string) => {
    setTabs((ts) => (ts.includes(p) ? ts : [...ts, p]));
    setActive(p);
  };
  // Browser-tab semantics: closing the active tab activates its neighbor;
  // closing the last one hides the pane (cards in the transcript reopen it).
  const closeTab = (p: string) => {
    setTabs((ts) => {
      const rest = ts.filter((x) => x !== p);
      setActive((a) => (a === p ? rest[rest.length - 1] ?? null : a));
      return rest;
    });
  };

  const fork = () => {
    const userToken = window.location.pathname.replace(/^\/shared\//, "") + window.location.search;
    track("share_fork_clicked", { share_url: window.location.href, example: isExample });
    window.location.href = `/?fork=${encodeURIComponent(userToken)}`;
  };

  const pane = active && (
    <SharedCanvas
      tabs={tabs}
      active={active}
      getToken={getToken}
      onSelectTab={setActive}
      onCloseTab={closeTab}
      onClose={() => setActive(null)}
    />
  );

  return (
    <ShareFrame header={<ShareHeader author={isExample ? undefined : share} signedIn={signedIn} agent={agent} onSignIn={onSignIn} />}>
      <div className="flex min-w-0 flex-1 flex-col">
        <CardRow><span className="min-w-0 truncate text-sm font-medium text-foreground" dir="auto">{share.title || t("sharedChat")}</span></CardRow>
        {/* The transcript as the chat lays it out (its column left to right, each reply reading its own way) */}
        <div dir="ltr" className="relative min-h-0 flex-1 overflow-y-auto scrollbar-none">
          <div className="pointer-events-none sticky top-0 z-10 h-6 -mb-6 bg-[linear-gradient(to_bottom,var(--color-background)_0%,var(--color-background)_20%,transparent_100%)]" />
          <div className="flex w-full flex-col items-center py-4">
            {share.messages.map((msg, i) => (
              <MessageBubble key={i} message={msg} isStreaming={false} onOpenFile={openFromCard} />
            ))}
          </div>
        </div>
        <div className="shrink-0 px-4 pb-3 sm:px-6">
          <button onClick={fork} className="group mx-auto flex w-full max-w-3xl cursor-pointer items-center gap-3 rounded-3xl bg-secondary py-3 pe-3 ps-5 text-start transition-colors hover:bg-secondary/70">
            <span className="min-w-0 flex-1 truncate text-[15px] text-muted-foreground">{t("continueConversation")}</span>
            <span className="flex size-8 shrink-0 items-center justify-center rounded-full bg-foreground text-background">
              <Icon name="arrow-right" className="size-4 -rotate-90" strokeWidth={2.2} />
            </span>
          </button>
        </div>
      </div>

      {pane && (isDesktop ? (
        <div className="w-[52%] max-w-[880px] min-h-0 shrink-0 border-s border-border">{pane}</div>
      ) : (
        <div className="fixed inset-0 z-40 bg-background">{pane}</div>
      ))}
    </ShareFrame>
  );
}

// A request under this share (/share/{user}/{token}/…): the viewer's bearer when signed in (an org share needs it),
// and the share's own ?ws= merged in with & when `rest` has a query already.
function useShareFetch(getToken?: () => Promise<string | null>) {
  const shareBase = window.location.pathname.replace("/shared/", "/share/");
  const shareQuery = window.location.search;   // carries ?ws= for team-minted shares
  return useCallback(async (rest: string) => {
    const headers: Record<string, string> = {};
    if (getToken) { const tk = await getToken(); if (tk) headers.Authorization = `Bearer ${tk}`; }
    const q = shareQuery && rest.includes("?") ? shareQuery.replace(/^\?/, "&") : shareQuery;
    const res = await fetch(`${shareBase}/${rest}${q}`, { headers });
    if (!res.ok) throw new Error(t("fileLoadFailed"));
    return res;
  }, [getToken, shareBase, shareQuery]);
}

// Cycls Sheets and Cycls Docs on a shared page: the editor the owner sees, view only, over the share's token (the
// server opens only files the share covers, where the owner's organisation has the editor; else the preview).
export function shareOffice(get: (rest: string) => Promise<Response>): OfficeEditorApi {
  const check = (product: string) => async (path: string) =>
    (await get(`office/${product}?path=${encodeURIComponent(path)}`)).json();
  const open = (product: string) => async (path: string): Promise<SheetsOpened> => {
    const res = await get(`office/${product}/open?path=${encodeURIComponent(path)}`);
    const body = (await res.json()) as SheetsOpened;
    return { ...body, modified: res.headers.get("X-Modified") ?? body.modified };
  };
  const viewOnly = async (): Promise<never> => { throw new Error("view only"); };
  return {
    readonly: true,
    sheets: check("sheets"), sheetsOpen: open("sheets"), sheetsSave: viewOnly,
    docs: check("docs"), docsOpen: open("docs"), docsSave: viewOnly,
    pdf: async (path) => URL.createObjectURL(await (await get(`file/${encPath(path)}?as=pdf`)).blob()),
  };
}

// Read-only canvas card over the token-scoped /share/.../file/ transport —
// the same viewer (and the same tab strip) the owner sees, minus the workspace.
function SharedCanvas({ tabs, active, getToken, onSelectTab, onCloseTab, onClose }: {
  tabs: string[];
  active: string;
  getToken?: () => Promise<string | null>;
  onSelectTab: (path: string) => void;
  onCloseTab: (path: string) => void;
  onClose: () => void;
}) {
  const path = active;
  const name = path.split("/").pop() || path;
  const file = useMemo<CanvasFile>(() => ({ path, name }), [path, name]);
  const renderable = isRenderable(name) && !isComposition(name);   // a shared composition is a download
  const get = useShareFetch(getToken);
  const authedFetch = useCallback((p: string) => get(`file/${p}`), [get]);
  const office = useMemo(() => shareOffice(get), [get]);
  const readFile = useCallback(async (p: string) => (await authedFetch(p)).text(), [authedFetch]);
  const openFile = useCallback(async (p: string) => URL.createObjectURL(await (await authedFetch(p)).blob()), [authedFetch]);

  const { content, error } = useFileContent(renderable ? file : null, readFile, openFile, 0, true);
  const download = () => openFile(path).then((url) => saveBlob(url, name)).catch(() => {});
  const openInTab = () => {
    if (content == null) return;
    window.open(URL.createObjectURL(new Blob([content], { type: "text/html" })), "_blank");
  };

  return (
    <div dir={uiDir()} className="flex h-full min-h-0 flex-col overflow-hidden bg-background">
      {/* The app's canvas row (canvas.tsx): a tab per artifact (its tile, its name; the one in view with ×), then what
          the file offers and the toggle that puts the canvas away */}
      <div className="flex h-12 shrink-0 items-center gap-1 border-b border-border px-2">
        <div role="tablist" className="no-scrollbar flex min-w-0 items-center gap-0.5 overflow-x-auto">
          {tabs.map((p) => {
            const tabName = p.split("/").pop() || p;
            const on = p === path;
            return (
              <div key={p} role="tab" aria-selected={on} title={p} onClick={() => onSelectTab(p)}
                   className={cn("group flex h-8 max-w-56 shrink-0 cursor-pointer items-center gap-2 rounded-lg pe-1 ps-2 text-[13px] transition-colors",
                     on ? "bg-secondary text-foreground" : "text-muted-foreground hover:text-foreground")}>
                <TabGlyph file={{ path: p, name: tabName }} />
                <span className="min-w-0 truncate"><bdi>{tabName.replace(/(.)\.[^.]+$/, "$1")}</bdi></span>
                <button onClick={(e) => { e.stopPropagation(); onCloseTab(p); }} aria-label={t("close")} title={t("close")}
                        className={cn("flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md transition-colors hover:bg-foreground/10",
                          !on && "opacity-0 group-hover:opacity-100")}>
                  <Icon name="x" className="size-3.5" />
                </button>
              </div>
            );
          })}
        </div>
        <span className="flex-1" />
        {isHtml(name) && !isComposition(name) && content != null && (
          <button onClick={openInTab} className={HEAD_BTN} aria-label={t("openInTab")} title={t("openInTab")}>
            <Icon name="arrow-up-right" className="size-4" />
          </button>
        )}
        <button onClick={download} className={HEAD_BTN} aria-label={t("download")} title={t("download")}>
          <Icon name="download" className="size-4" />
        </button>
        <button onClick={onClose} className={HEAD_BTN} aria-label={t("collapse")} title={t("collapse")}>
          <Icon name="sidebar" className="size-4.5 rtl:-scale-x-100" />
        </button>
      </div>
      <div className="flex-1 overflow-hidden">
        {renderable ? (
          <CanvasDoc file={file} content={content} error={error} shared openFile={openFile} officeEditor={office} />
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
            <FileTile name={name} className="size-14 rounded-xl" />
            <p className="text-sm text-foreground">{name}</p>
            <button
              onClick={download}
              className="mt-1 rounded-lg bg-secondary px-4 py-2 text-sm font-medium text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
            >
              {t("download")} {name}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

// File share — render through the same canvas viewer the owner sees, but
// read-only and over the token-scoped /share/.../file/ transport (public =
// no bearer; org = viewer's bearer). Unrenderable types (docx/xlsx/zip) get a
// name-preserving download instead of a corrupt blob.
function SharedFile({ share, getToken, signedIn, agent, onSignIn }: { share: FileShare; getToken?: () => Promise<string | null>; signedIn?: boolean; agent?: string; onSignIn?: () => void }) {
  const name = share.path.split("/").pop() || share.path;
  const file = useMemo<CanvasFile>(() => ({ path: share.path, name }), [share.path, name]);
  const renderable = isRenderable(name) && !isComposition(name);   // a shared composition is a download
  // A design is its preview, as its owner sees it: it downloads from its viewer in the formats people open
  // (PDF, PowerPoint, images; a picture), never as the .fig, which nothing outside Cycls opens.
  const design = isDesignEditor(name);
  // `?ws=` names the workspace that minted the share — without it the server
  // has to guess, and a share from a team workspace isn't found at all.
  const get = useShareFetch(getToken);
  const authedFetch = useCallback((p: string) => get(`file/${p}`), [get]);
  const office = useMemo(() => shareOffice(get), [get]);

  const readFile = useCallback(async (p: string) => (await authedFetch(p)).text(), [authedFetch]);
  const openFile = useCallback(async (p: string) => URL.createObjectURL(await (await authedFetch(p)).blob()), [authedFetch]);

  // Fetch only renderable files; unrenderable just offer download.
  const { content, error } = useFileContent(renderable ? file : null, readFile, openFile, 0, true);
  const download = () => openFile(share.path).then((url) => saveBlob(url, name)).catch(() => {});

  // A shared page renders HTML in a sandboxed iframe sized to this layout; the
  // new tab gives it a full window and its own browsing context.
  const openInTab = () => {
    if (content == null) return;
    window.open(URL.createObjectURL(new Blob([content], { type: "text/html" })), "_blank");
  };
  const action = HEAD_BTN;

  // The file is the page, on the frame's card
  return (
    <ShareFrame header={<ShareHeader what="file" author={share} signedIn={signedIn} agent={agent} onSignIn={onSignIn} />}>
      <div className="flex min-w-0 flex-1 flex-col">
      <CardRow>
        <SmallFileTile name={name} />
        <span className="min-w-0 truncate text-sm font-medium text-foreground" dir="auto">
          {name.replace(/(.)\.[^.]+$/, "$1")}{design && designKind(content) && <span className="font-normal text-muted-foreground"> · {designKind(content)!.label}</span>}
        </span>
        <span className="flex-1" />
        {isHtml(name) && !isComposition(name) && content != null && (
          <button onClick={openInTab} className={action} title={t("openInTab")}>
            <Icon name="arrow-up-right" className="size-4" />
          </button>
        )}
        {!design && (
          <button onClick={download} className={action} aria-label={t("download")} title={t("download")}>
            <Icon name="download" className="size-4" />
          </button>
        )}
      </CardRow>
      <div className="min-h-0 flex-1 overflow-hidden">
        {renderable ? (
          <CanvasDoc file={file} content={content} error={error} shared openFile={openFile} officeEditor={office} />
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
            <FileTile name={name} className="size-14 rounded-xl" />
            <p className="text-sm text-foreground">{name}</p>
            <p className="text-xs text-muted-foreground">{t("noPreview")}</p>
            <button
              onClick={download}
              className="mt-1 rounded-lg bg-secondary px-4 py-2 text-sm font-medium text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
            >
              {t("download")} {name}
            </button>
          </div>
        )}
      </div>
      </div>
    </ShareFrame>
  );
}

const CTA = "shrink-0 rounded-full bg-foreground px-3.5 py-1.5 text-xs font-medium text-background hover:opacity-90 transition-opacity";

// A shared page is a view held in a frame: one small header on grey (the logo, "Shared conversation", its name, who
// shared it and when, the way into Cycls at the far end), and under it the conversation and its files on a card, so
// no one takes it for their own workspace. No theme toggle: a shared page follows the system.
function ShareFrame({ header, children }: { header: React.ReactNode; children: React.ReactNode }) {
  return (
    <div dir={uiDir()} className="flex h-dvh flex-col bg-secondary">
      {header}
      <AppBanner />
      <div className="min-h-0 flex-1 px-2 pb-2 sm:px-3 sm:pb-3">
        <div className="flex h-full overflow-hidden rounded-2xl border border-border bg-background">{children}</div>
      </div>
    </div>
  );
}

// The header says it in one line: who shared it with the reader, and when; the logo at the start, the way into Cycls
// at the end ("Sign in" for a visitor, back to this share; "Go to <agent>" once signed in)
function ShareHeader({ author, what = "chat", signedIn, agent, onSignIn }: {
  author?: Author; what?: "chat" | "file"; signedIn?: boolean; agent?: string; onSignIn?: () => void;
}) {
  const who = author?.author_name;
  const date = author?.shared_at && new Date(author.shared_at).toLocaleDateString(getLang() === "ar" ? "ar" : "en", { month: "short", day: "numeric", year: "numeric" });
  const clicked = () => track("share_cta_clicked", { share_url: window.location.href, signed_in: !!signedIn });
  return (
    <header className="flex h-14 shrink-0 items-center gap-3 px-4 sm:px-5">
      <a href="https://cycls.ai" className={cn("shrink-0 text-foreground transition-opacity hover:opacity-80", who && "max-sm:hidden")} aria-label="Cycls">
        <CyclsLogo className="h-5 fill-foreground" />
      </a>
      <span className="flex min-w-0 items-center gap-2 text-sm text-muted-foreground">
        {who && <Faces author={author!} size={24} />}
        <span className="min-w-0 leading-tight sm:truncate">   {/* on a phone, who on one line and what they shared under it */}
          {who ? <><bdi className="font-medium text-foreground max-sm:block max-sm:truncate">{who}</bdi> <span className="max-sm:block max-sm:truncate max-sm:text-[13px]">{t(what === "chat" ? "sharedChatWithYou" : "sharedFileWithYou")}</span></>
            : t(what === "chat" ? "sharedChat" : "sharedFile")}
          {date && <span className="hidden sm:inline"> · {date}</span>}
        </span>
      </span>
      <span className="flex-1" />
      {signedIn || !onSignIn ? (
        <a href="/" onClick={clicked} className={CTA}>{t(signedIn ? "goToAgent" : "tryAgent").replace("{name}", agent || "Cycls")}</a>
      ) : (
        <button onClick={() => { clicked(); onSignIn(); }} className={cn(CTA, "cursor-pointer")}>{t("signIn")}</button>
      )}
    </header>
  );
}

// The card's top row, as high as the canvas's tab row beside it: what is in view under it
function CardRow({ children }: { children: React.ReactNode }) {
  return <div className="flex h-12 shrink-0 items-center gap-2 border-b border-border px-4">{children}</div>;
}

// Who shared it: the org's avatar and the person's, overlapping, each naming itself on hover (an initial when there
// is no photo).
function Faces({ author, size }: { author: Author; size: number }) {
  const faces = ([[author.author_org_image_url, author.author_org_name], [author.author_image_url, author.author_name]] as const)
    .filter(([img, who]) => img || who);
  return (
    <span dir="ltr" className="flex shrink-0 items-center">
      {faces.map(([img, who], i) => (
        <span key={i} title={who} style={{ width: size, height: size, fontSize: size * 0.5, marginInlineStart: i ? -size / 3 : 0, ...(img ? { backgroundImage: `url("${img}")` } : {}) }}
              className="flex items-center justify-center rounded-full bg-background bg-cover font-medium text-foreground ring-2 ring-secondary">
          {!img && who?.trim().charAt(0).toUpperCase()}
        </span>
      ))}
    </span>
  );
}
