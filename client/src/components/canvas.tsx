import { useState, useEffect, useRef, useMemo, useCallback, lazy, Suspense } from "react";
import type { FileCheck, OfficeEditorApi, VideoEditorApi, WriteFile } from "../hooks/use-files";
import type { TrashRow } from "./trash-view";
import { track } from "../lib/analytics";
import { viewer, workspacePeople } from "../lib/people";
import { createPortal } from "react-dom";
import { motion, AnimatePresence } from "framer-motion";
import { Icon, type IconName } from "./icon";
import { AppIcon } from "./app-icon";
import { LoadingBar } from "./loading-bar";
import { MakeGlyph, MoveDialog } from "./files";
import { Popover } from "./popover";
import { ShareDialog } from "./share-dialog";
import { TextPart } from "./parts/text-part";
import { HighlightedCode } from "./parts/code-part";
import { isHtml, isMd, isPdf, embedsPdf, isImage, isAudio, isVideo, isSpreadsheet, isDocx, isPresentation, isOffice, isDesignEditor, isComposition, is3d, codeLang, tintTile, tintLabel, tileExt, saveBlob, shownName } from "./canvas-utils";
import { SpreadsheetView } from "./spreadsheet-view";
import { DocsOrPreview, SheetsOrPreview } from "./sheets-editor-view";
import { CanvasHeaderSlot } from "./canvas-header-slot";
import { DocxView } from "./docx-view";
import { SlidesView } from "./slides-view";
import { DesignPresenceRow } from "./design-presence";
import { VideoEditorView, canEditVideo, flushVideoEditor, videoEditorOpen, watchVideoEditors } from "./video-editor-view";
import { DesignEditorView, canFullscreen, designEditorComments, designEditorPresents, designInRoom, designPage, designPages, flushDesignEditor, fullscreenDesignEditor, reloadDesignEditors, showDesignPage, showDesignSlideAfterLoad, useDesignPages, type DesignHost } from "./design-editor-view";
import { VersionHistory } from "./version-history";
import { CommentButtons, CommentLayer, CommentsList } from "./comments";
import { DeckView, EditPreviewSwitch, PageTabs, parseDeck, type DeckManifest, type DeckOp } from "./deck-view";
import { PresentMode } from "./present-mode";
import type { ShareLinks } from "./share-dialog";
import type { PollApi } from "../lib/polls";
import { attachBridge, appScope } from "./app-bridge";
import { injectShim } from "./app-shim";
import { SaveDialog } from "./save-dialog";
import { usePaneWidth } from "../hooks/use-pane-width";
import { slide, cn } from "../lib/utils";
import { t, tn, getLang } from "../lib/i18n";
import { uiDir } from "./routine-card";
import { SmallFileTile } from "./parts/step-part";
import { DESIGN_PRESETS } from "./canvas-utils";
import type { AppInfo } from "../hooks/use-apps";

// Renderer choice comes from the PATH, never the display name: an app's tab
// is titled by its manifest ("Sales Portfolio"), which has no extension, and
// every type check would fall through to the unsupported-file card.
export const fileKind = (file: { path: string; name: string }) => file.path || file.name;

const MdEditor = lazy(() => import("./md-editor"));
const CompositionView = lazy(() => import("./composition-view"));
// A document's image paths are relative to its folder, as markdown means them; agents sometimes
// write them from the workspace root, so that is the fallback. Silent: a miss beside it is normal.
export const mediaResolver = (docPath: string, openFile: (path: string, silent?: boolean) => Promise<string>) => {
  const folder = docPath.slice(0, docPath.lastIndexOf("/") + 1);
  return (p: string) => (folder ? openFile(folder + p, true).catch(() => openFile(p, true)) : openFile(p, true));
};
// Markdown the rich editor can't carry through a save, math written \( \) or \[ \], edits as plain text.
export const PLAIN_MD = /\\\(|\\\[/;

export interface CanvasFile {
  path: string;
  name: string;
  // Apps carry their manifest identity; files fall back to the ext tint dot.
  icon?: string;      // emoji
  iconSrc?: string;   // image (data: or blob:)
  letter?: string;    // first letter of the app name
  writable?: boolean; // a document written here (the instructions): missing opens empty, Edit sits in the header
  live?: boolean;     // a design the agent is working on: in the editor while it does, then its preview
  content?: string;   // given, not read: a ready-made app seen before it is installed (apps-store.tsx)
  install?: () => void;
  page?: string;      // a place the side panel opened (Files, Apps…): the host draws it (renderPage), not a file
  glyph?: IconName;   // its icon on the tab
}

// `content` of a design whose editor reads the file itself (useFileContent's `designByEditor`): not a URL. It
// carries the reload count, so a file rewritten (or only now written) reaches an editor that couldn't open it.
export const DESIGN_BY_EDITOR = "cycls:design-by-editor";
const byEditor = (content: string | null) => !!content && content.startsWith(DESIGN_BY_EDITOR);

// Fetch a file's content for the canvas. pdf → blob URL (native viewer);
// other types → source text. Revokes the blob URL on change/unmount. Pass
// file=null to fetch nothing (e.g. unrenderable file shown as a download card).
export function useFileContent(
  file: CanvasFile | null,
  readFile: (p: string, silent?: boolean) => Promise<string>,
  openFile: (p: string, silent?: boolean) => Promise<string>,
  reloadKey: number = 0,   // bump to re-fetch: the agent rewrote the file
  designAsPictures: boolean = false,   // no .fig editor (a shared page): fetch its slide manifest
  designByEditor: boolean = false,     // the .fig editor reads the file itself, with its version: nothing to fetch here
) {
  const [content, setContent] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const [gone, setGone] = useState(false);   // not there: deleted before it opened, or since (a 404, unlike a failure)
  const shown = useRef<string | null>(null);
  const loaded = useRef(false);   // this file has shown content — a failed refetch keeps it

  useEffect(() => {
    if (!file) { setContent(null); setError(false); setGone(false); shown.current = null; return; }
    if (file.content !== undefined) { setContent(file.content); setError(false); setGone(false); shown.current = file.path; return; }
    const fresh = shown.current !== file.path;
    shown.current = file.path;
    let cancelled = false;
    let blobUrl: string | null = null;
    // Only blank for a DIFFERENT file. A refetch used to unmount the document — so every
    // agent turn destroyed an open app, taking its scroll, its form state and any write
    // still inside the shim's debounce. Unchanged content now re-renders to the same
    // srcDoc and the frame is never touched.
    if (fresh) { setContent(null); setError(false); setGone(false); loaded.current = false; }
    // Only formats we render from source fetch as text. Everything else — pdf,
    // media, spreadsheets — fetches bytes, so a binary is never handed to a
    // text renderer. Office docs fetch the server's on-demand PDF render of
    // themselves (?as=pdf) and ride the PDF viewer.
    const kind = fileKind(file);
    // Office ?as=pdf / ?as=slides is fetched silently — if the converter is down
    // it throws, we set error, and CanvasDoc shows the download card (no toast).
    // Presentations fetch the slide manifest as text; .docx and spreadsheets
    // fetch their raw bytes (a blob URL) for the native renderer; other office
    // files fetch the server's PDF render.
    // Editor-less designs fetch their slide manifest; a Video composition the page the video
    // service builds of it (always a JSON answer).
    // A design its editor reads itself (with its version, as the editor starts) isn't downloaded here first: the
    // editor waited for this download before it began to load (0.8 s of a 5.4 s open, measured on super-dev).
    const load = (designByEditor && isDesignEditor(kind))
      ? Promise.resolve(`${DESIGN_BY_EDITOR}#${reloadKey}`)
      : (designAsPictures && isDesignEditor(kind))
      ? readFile(`${file.path}?as=slides`, true)
      : isComposition(kind)
      ? readFile(`${file.path}?as=player`, true)
      : isMd(kind) || isHtml(kind) || codeLang(kind) != null
      ? readFile(file.path, true)
      : isPresentation(kind)
      ? readFile(`${file.path}?as=slides`, true)
      : (isOffice(kind) ? openFile(`${file.path}?as=pdf`, true) : openFile(file.path, true))
          .then((url) => { blobUrl = url; return url; });
    // A success clears an earlier failure; a failed refetch keeps what's shown, but a file deleted since is gone. The
    // canvas says either in its own words, so the server's are not toasted.
    load.then((v) => { if (!cancelled) { setContent(v); setError(false); setGone(false); loaded.current = true; } })
        .catch((e) => {
          if (cancelled) return;
          const missing = e?.status === 404;
          if (file.writable && missing) setContent("");
          else { setGone(missing); if (missing || !loaded.current) setError(true); }
        });
    return () => { cancelled = true; if (blobUrl) URL.revokeObjectURL(blobUrl); };
  }, [file?.path, file?.name, file?.writable, readFile, openFile, reloadKey, designAsPictures, designByEditor]);

  return { content, setContent, error, gone };
}

// Read-only body — renders a loaded file by type. `shared` tightens the html
// sandbox (drop allow-popups) for content that's untrusted to the viewer.
interface PendingSave {
  name: string;
  content: string;
  resolve: (path: string | null) => void;
}

// Without readFile (shared pages have no workspace) this is a plain sandboxed doc.
function HtmlDoc({ file, content, shared, readFile, writeFile, listFolders, fetchConnector, appData }: {
  file: CanvasFile;
  content: string;
  shared: boolean;
  readFile?: (path: string, silent?: boolean) => Promise<string>;
  writeFile?: WriteFile;
  listFolders?: () => Promise<{ name: string; path: string }[]>;
  fetchConnector?: (name: string, path: string, init: { method: string; headers: Record<string, string>; body?: string }) => Promise<{ status: number; body: string; contentType: string }>;
  appData?: (slug: string, op: Record<string, unknown>) => Promise<unknown>;
}) {
  const ref = useRef<HTMLIFrameElement>(null);
  const [pending, setPending] = useState<PendingSave | null>(null);
  const [crash, setCrash] = useState<string | null>(null);
  // Only an app gets workspace access; every other html is just a document.
  const isApp = appScope(file.path) !== null;
  const canSave = isApp && !shared && !!writeFile && !!listFolders;
  // A shared view has no workspace, but it still needs the shim: without it the app has no
  // localStorage polyfill and white-screens on the first library that touches storage. So it
  // gets a bridge that answers, and refuses.
  const readForApp = readFile ?? (shared
    ? () => Promise.reject(new Error("not available in a shared view"))
    : undefined);

  useEffect(() => {
    if (!ref.current || !readForApp || !isApp) return;
    setCrash(null);
    return attachBridge({
      frame: ref.current,
      appPath: file.path,
      onError: setCrash,
      // Silent: the app is told what failed over the bridge and decides what it
      // means. A missing key-value file on first open is not a host-level error.
      readFile: (p) => readForApp(p, true),
      writeFile: shared || !writeFile ? undefined : async (p, text) => { await writeFile(p, text, true); },
      // One dialog per save: the app never holds standing permission to write
      // outside its own folder.
      requestSave: canSave
        ? (name, body) => new Promise<string | null>((resolve) =>
            setPending({ name, content: body, resolve }))
        : undefined,
      fetchConnector: shared ? undefined : fetchConnector,
      appData: shared ? undefined : appData,
      // Who is using it: nobody, on a shared link.
      people: shared ? undefined : workspacePeople,
      context: {
        // Dark mode lives on document.body (lib/utils applyTheme), not <html>.
        theme: document.body.classList.contains("dark") ? "dark" : "light",
        locale: document.documentElement.lang || "en",
        user: shared ? null : viewer(),
      },
    });
  }, [file.path, readForApp, writeFile, shared, canSave, isApp, appData]);

  const doc = useMemo(() => (readForApp && isApp ? injectShim(content) : content), [content, readForApp, isApp]);

  const settle = async (path: string | null) => {
    if (!pending) return;
    const { content: body, resolve } = pending;
    setPending(null);
    if (!path) return resolve(null);
    try {
      await writeFile!(path, body);
      resolve(path);
    } catch {
      resolve(null);
    }
  };

  return (
    <div className="relative h-full w-full">
      <iframe
        ref={ref}
        sandbox={shared ? "allow-scripts" : "allow-scripts allow-popups"}
        srcDoc={doc}
        title={file.name}
        className="h-full w-full border-0 bg-white"
      />
      {crash && (
        <div className="absolute inset-x-0 bottom-0 border-t border-border bg-card px-4 py-2 text-xs text-destructive">
          {t("appCrashed")}: {crash}
        </div>
      )}
      {pending && listFolders && (
        <SaveDialog
          name={pending.name}
          bytes={new Blob([pending.content]).size}
          listFolders={listFolders}
          onConfirm={(path) => void settle(path)}
          onCancel={() => void settle(null)}
        />
      )}
    </div>
  );
}

// Extension tile + download/share — shown for a file with no in-browser
// renderer, and when an Office file's PDF conversion is unavailable.
const fileTile = (file: CanvasFile) => (
  <>
    <div className="flex size-16 items-center justify-center rounded-2xl bg-secondary text-xs font-bold text-muted-foreground" style={tintTile(fileKind(file))}>
      <span style={tintLabel(fileKind(file))}>{(tileExt(fileKind(file)) || "file").slice(0, 4).toUpperCase()}</span>
    </div>
    <p className="text-sm font-medium text-foreground">{shownName(file.name)}</p>
  </>
);

function NoPreviewCard({ file, onDownload, onShare, open }: {
  file: CanvasFile;
  onDownload?: () => void;
  onShare?: () => void;
  open?: string | null;   // a file the browser can show on its own page: opened there
}) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 px-6 text-center">
      {fileTile(file)}
      {!open && <p className="text-xs text-muted-foreground">{t("noPreview")}</p>}
      {(open || onDownload || onShare) && (
        <div className="mt-1 flex gap-2">
          {open && (
            <a href={open} target="_blank" rel="noopener noreferrer"
               className="rounded-lg bg-foreground px-4 py-2 text-sm font-medium text-background hover:opacity-90 transition-opacity">
              {t("openInTab")}
            </a>
          )}
          {onDownload && (
            <button onClick={onDownload} className={open
              ? "rounded-lg border border-border px-4 py-2 text-sm font-medium text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
              : "rounded-lg bg-foreground px-4 py-2 text-sm font-medium text-background hover:opacity-90 transition-opacity cursor-pointer"}>
              {t("download")}
            </button>
          )}
          {onShare && (
            <button onClick={onShare} className="rounded-lg border border-border px-4 py-2 text-sm font-medium text-foreground hover:bg-secondary/80 transition-colors cursor-pointer">
              {t("share")}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

// A file deleted before its tab opened, or while it was open: said in our words, with Restore while the trash keeps it
// (its own entry, or its folder's) and Close
function FileGone({ file, check, onRestore, onClose }: {
  file: CanvasFile;
  check?: (path: string) => Promise<FileCheck>;
  onRestore?: (row: TrashRow) => void;
  onClose: () => void;
}) {
  const [row, setRow] = useState<TrashRow | null>(null);
  useEffect(() => { check?.(file.path).then((r) => setRow(r.trash ?? null), () => {}); }, [file.path, check]);
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 px-6 text-center">
      {fileTile(file)}
      <p className="text-xs text-muted-foreground">{t("fileGone")}</p>
      <div className="mt-1 flex gap-2">
        {row && onRestore && (
          <button onClick={() => onRestore(row)} className="rounded-lg bg-foreground px-4 py-2 text-sm font-medium text-background hover:opacity-90 transition-opacity cursor-pointer">
            {t("restore")}
          </button>
        )}
        <button onClick={onClose} className="rounded-lg border border-border px-4 py-2 text-sm font-medium text-foreground hover:bg-secondary/80 transition-colors cursor-pointer">
          {t("close")}
        </button>
      </div>
    </div>
  );
}

const pageQuery = (page?: string) => (page ? `&page=${encodeURIComponent(page)}` : "");

// What a design is, from its slide manifest: "Deck · 8 slides", "Document · 6 pages", "Post".
export function designKind(manifest: string | null): { label: string; several: boolean } | null {
  const deck = manifest ? parseDeck(manifest) : null;
  if (!deck?.count) return null;
  const n = deck.count, many = (what: "pages" | "slides") => tn(what, n);
  const label = deck.kind === "document" ? `${t("kindDocument")} · ${many("pages")}`
    : (deck.pages?.length ?? 0) > 1 ? `${t("kindDesign")} · ${tn("pages", deck.pages!.length)}`
    : deck.kind === "carousel" || (n > 1 && deck.kind === "post") ? `${t("kindCarousel")} · ${many("slides")}`
    : deck.kind === "deck" || n > 1 ? `${t("kindDeck")} · ${many("slides")}`
    : t("kindPost");
  return { label, several: n > 1 || deck.kind === "deck" || deck.kind === "document" };
}

// A design without its editor (a preview, a shared page), one page at a time.
function DesignPages({ file, data, readFile, openFile, downloads, tabs = true, onPage, onReload, onSlideOp, pollsFor }: {
  file: CanvasFile;
  data: string;
  tabs?: boolean;                      // its own page tabs (false: the canvas shows them above)
  readFile?: (path: string, silent?: boolean) => Promise<string>;   // fetches another page (none: the one given)
  openFile?: (path: string, silent?: boolean) => Promise<string>;
  downloads?: boolean;                 // the picture's own Download buttons (where no menu has them)
  onPage?: (page: string) => void;
  onReload?: () => void;
  onSlideOp?: (op: DeckOp) => Promise<void>;
  pollsFor?: (deck: string) => PollApi;   // live polls when it is presented (the owner's)
}) {
  const [shown, setShown] = useState(data);
  const [want, setWant] = useState<string | null>(null);   // the page being fetched
  useEffect(() => { setShown(data); setWant(null); }, [data]);
  const deck = parseDeck(shown);
  const pages = deck?.pages ?? [];
  const several = pages.length > 1;
  const page = several ? deck?.page : undefined;
  const pick = async (name: string) => {
    if (!readFile) return;
    setWant(name);
    onPage?.(name);
    try {
      setShown(await readFile(`${file.path}?as=slides${pageQuery(name)}`, true));
    } catch { /* what's shown stays */ } finally {
      setWant((w) => (w === name ? null : w));
    }
  };
  if (!deck) return null;
  return (
    <div className="flex h-full flex-col">
      {tabs && several && readFile && <PageTabs pages={pages.map((p) => p.name)} page={want ?? page ?? ""} onPick={(name) => void pick(name)} />}
      <div className="min-h-0 flex-1">
        {deck.count > 1
          // Slide ops apply only to the first page (a deck is one page).
          ? <DeckView data={shown} path={file.path} openFile={openFile} onReload={onReload} pollsFor={pollsFor}
                      onSlideOp={!page || page === pages[0]?.name ? onSlideOp : undefined}
                      onPage={readFile ? (name) => void pick(name) : undefined} />
          : deck.count === 1
            ? <DesignPicture file={file} src={deck.slides[0]} openFile={downloads ? openFile : undefined} page={page}
                             size={deck.sizes?.[0]} name={deck.names?.[0]} pages={pages.map((p) => p.name)}
                             onPage={readFile ? (name) => void pick(name) : undefined} />
            : <div className="flex h-full items-center justify-center text-sm text-muted-foreground" data-testid="page-empty">{t("pageEmpty")}</div>}
      </div>
    </div>
  );
}

// A one-frame design with no editor: its picture and downloads.
function DesignPicture({ file, src, openFile, page, size, name, pages, onPage }: {
  file: CanvasFile;
  src: string;
  openFile?: (path: string, silent?: boolean) => Promise<string>;
  page?: string;
  size?: number[];                     // the frame's own size: comments pin in its pixels
  name?: string;
  pages?: string[];
  onPage?: (page: string) => void;     // show another page (a comment is on it)
}) {
  const picture = useRef<HTMLImageElement>(null);
  const names = useMemo(() => [name ?? ""], [name]);
  const stem = file.name.replace(/\.fig$/i, "") + (page ? `-${page}` : "");
  const save = (as: "png" | "pdf") => openFile?.(`${file.path}?as=${as}${pageQuery(page)}&download=1`).then((url) => saveBlob(url, `${stem}.${as}`)).catch(() => {});
  const pill = "cursor-pointer rounded-full border border-border bg-background/90 px-4 py-2 text-xs font-medium text-foreground shadow-lg backdrop-blur transition-colors hover:bg-secondary";
  return (
    <div className="relative flex h-full items-center justify-center overflow-auto bg-secondary/40 p-4">
      <img ref={picture} src={src} alt={file.name} data-testid="design-picture" className="max-h-full max-w-full object-contain shadow-sm" />
      {/* Comments, where this page can comment. */}
      <CommentLayer path={file.path} picture={picture} size={size} frame={0} names={names} page={page} pages={pages} />
      <CommentButtons path={file.path} className="absolute end-3 top-3 z-10 rounded-lg border border-border bg-background/90 p-0.5 shadow backdrop-blur" />
      <CommentsList path={file.path} names={names} page={page} pages={pages} onPage={onPage} />
      {openFile && (
        <div className="absolute bottom-4 end-4 flex gap-2">
          <button onClick={() => save("png")} className={pill}>{t("downloadImage")}</button>
          <button onClick={() => save("pdf")} className={pill}>{t("downloadPdf")}</button>
          <button onClick={() => openFile(`${file.path}?download=1`).then((url) => saveBlob(url, `${stem}.fig`)).catch(() => {})} className={pill}>{t("downloadFig")}</button>
        </div>
      )}
    </div>
  );
}

// A video on the canvas: the preview player, and Edit into the video editor (a full-page overlay)
// where it is offered and there is room for it. Done brings the preview back, fetched again.
function VideoComposition({ file, content, openFile, onDownload, onReload, videoEditor, writeFile }: {
  file: CanvasFile;
  content: string;
  openFile?: (path: string, silent?: boolean) => Promise<string>;
  onDownload?: () => void;
  onReload?: () => void;
  videoEditor?: VideoEditorApi;
  writeFile?: WriteFile;
}) {
  const [editing, setEditing] = useState(false);
  const [aside, setAside] = useState(false);     // stepped aside for Ask Cycls, still open
  const canEdit = !!videoEditor && !!writeFile && canEditVideo();
  return (
    <>
      <Suspense fallback={<LoadingBar />}>
        <CompositionView data={content} name={file.name} openFile={openFile} onDownload={onDownload}
                         editOpen={editing && aside}
                         onEdit={canEdit ? () => { setEditing(true); setAside(false); } : undefined} />
      </Suspense>
      {editing && videoEditor && writeFile && (
        <VideoEditorView path={file.path} name={file.name} api={videoEditor} writeFile={writeFile}
                         aside={aside} onAside={() => setAside(true)} onBack={() => setAside(false)}
                         onClose={() => { setEditing(false); setAside(false); onReload?.(); }} />
      )}
    </>
  );
}

// A markdown document, read. A link to another workspace file opens it in the canvas, read as markdown means it:
// beside the document. Agents sometimes write paths from the workspace root, so a plain one missing beside it
// opens from there, as its pictures do.
function MdDoc({ path, content, shared, readFile, resolveMedia, onOpenFile }: {
  path: string;
  content: string;
  shared?: boolean;
  readFile?: (path: string, silent?: boolean) => Promise<string>;
  resolveMedia?: (path: string) => Promise<string>;
  onOpenFile?: (path: string) => void;
}) {
  const folder = path.slice(0, path.lastIndexOf("/") + 1);
  const open = useCallback((p: string) => {
    const root = folder && p.startsWith(folder) ? p.slice(folder.length) : "";
    if (!root || !readFile) return onOpenFile?.(p);
    readFile(p, true).then(() => onOpenFile?.(p), () => onOpenFile?.(root));
  }, [folder, readFile, onOpenFile]);
  return (
    <div className="h-full overflow-y-auto px-6 py-5 sm:px-8">
      {/* a shared page gives it the whole screen: keep the lines a reading width */}
      <div className={shared ? "mx-auto max-w-3xl py-6" : undefined}>
        <TextPart text={content} resolveMedia={resolveMedia} folder={folder} onOpenFile={onOpenFile && open} />
      </div>
    </div>
  );
}

export function CanvasDoc({ file, content, error, shared = false, readFile, openFile, resolveMedia, writeFile, listFolders, fetchConnector, appData, designEditorUrl, designHost, videoEditor, officeEditor, reloadFile, onReload, onDownload, onShare, onOpenFile }: {
  file: CanvasFile;
  resolveMedia?: (path: string) => Promise<string>;
  content: string | null;
  error: boolean;
  shared?: boolean;
  readFile?: (path: string, silent?: boolean) => Promise<string>;
  openFile?: (path: string, silent?: boolean) => Promise<string>;   // authed blob URL (a deck's downloads, its .fig)
  writeFile?: WriteFile;
  listFolders?: () => Promise<{ name: string; path: string }[]>;
  fetchConnector?: (name: string, path: string, init: { method: string; headers: Record<string, string>; body?: string }) => Promise<{ status: number; body: string; contentType: string }>;
  appData?: (slug: string, op: Record<string, unknown>) => Promise<unknown>;
  designEditorUrl?: string;   // when set, .fig opens the embedded editor
  designHost?: DesignHost;
  videoEditor?: VideoEditorApi;   // when set, a video has Edit (the video editor)
  officeEditor?: OfficeEditorApi;   // when set, an .xlsx may open in Cycls Sheets and a .docx in Cycls Docs (asked per file)
  onReload?: () => void;          // fetch the file again (a video's preview after its editor closes)
  reloadFile?: () => Promise<string>;   // fresh blob URL of this file (the .fig editor re-opens on it)
  onDownload?: () => void;
  onShare?: () => void;
  onOpenFile?: (path: string) => void;   // another workspace file, opened beside this one
}) {
  const lang = codeLang(fileKind(file));
  if (content == null && !error) return <LoadingBar />;
  if (error) {
    // A failed Office conversion / render (service down, unconvertible, parse
    // error) degrades to the download card rather than a dead error — same as an
    // unrenderable file.
    if (isOffice(fileKind(file)) || isDocx(fileKind(file)) || isPresentation(fileKind(file)) || isDesignEditor(fileKind(file)) || isComposition(fileKind(file)))
      return <NoPreviewCard file={file} onDownload={onDownload} onShare={onShare} />;
    return <div className="flex h-full items-center justify-center text-sm text-muted-foreground">{t("fileLoadFailed")}</div>;
  }
  // A Video composition → the sandboxed player (composition-view.tsx), never the page itself. On a
  // shared page it is a download: the share route will not serve it to be played.
  if (isComposition(fileKind(file))) {
    if (shared) return <NoPreviewCard file={file} onDownload={onDownload} onShare={onShare} />;
    return content ? (
      <VideoComposition file={file} content={content} openFile={openFile} onDownload={onDownload} onReload={onReload}
                        videoEditor={videoEditor} writeFile={writeFile} />
    ) : null;
  }
  if (isHtml(fileKind(file))) {
    return <HtmlDoc file={file} content={content ?? ""} shared={shared} readFile={readFile} writeFile={writeFile} listFolders={listFolders} fetchConnector={fetchConnector} appData={appData} />;
  }
  // Word .docx renders natively as formatted HTML (docx-preview) from its raw
  // bytes — a document view, not a flat PDF — unless it opens in Cycls Docs (asked per file).
  if (isDocx(fileKind(file))) {
    if (!content) return null;
    return officeEditor?.docs && (!shared || officeEditor.readonly)
      ? <DocsOrPreview path={file.path} name={file.name} api={officeEditor} onDownload={onDownload} live={file.live} contentKey={content} preview={<DocxView url={content} />} />
      : <DocxView url={content} />;
  }
  // Presentations render as a slide viewer from the ?as=slides manifest (per-
  // slide images), not a flat PDF. `content` here is that JSON, fetched as text.
  if (isPresentation(fileKind(file))) {
    return content ? <SlidesView data={content} /> : null;
  }
  // A .fig → the embedded editor when one is configured; else `content` is its slide
  // manifest, shown read-only.
  if (isDesignEditor(fileKind(file))) {
    if (content && designEditorUrl) {
      return <DesignEditorView url={byEditor(content) ? "" : content} refresh={byEditor(content) ? content : undefined} path={file.path} name={file.name}
                               editorUrl={designEditorUrl} writeFile={writeFile ?? (async () => {})}
                               reload={reloadFile} host={shared ? undefined : designHost} />;
    }
    const pictures = content ? parseDeck(content) : null;
    if (!pictures?.count && !((pictures?.pages?.length ?? 0) > 1)) return <NoPreviewCard file={file} onDownload={onDownload} onShare={onShare} />;
    return <DesignPages file={file} data={content!} readFile={readFile} openFile={openFile} downloads />;
  }
  // Office docs arrive here as a converted-PDF blob URL, so they ride the same
  // native PDF viewer (search / zoom / print, mobile open-in-tab).
  if (isPdf(fileKind(file)) || isOffice(fileKind(file))) {
    // No viewer of the browser's own (Chrome on Android): its card, opened in a tab, not a blob's placeholder.
    if (!embedsPdf()) return <NoPreviewCard file={file} open={content} onDownload={onDownload} onShare={onShare} />;
    // Desktop's native inline viewer is the best PDF UX (search, zoom, print).
    // Phones can't EMBED PDFs (iOS iframes render page 1 only) but render them
    // fine on direct navigation — so on small screens the iframe doubles as a
    // first-page preview with an open button on top. Zero dependencies.
    return (
      <div className="relative h-full w-full">
        <iframe src={content ?? ""} title={file.name} className="h-full w-full border-0" />
        <a
          href={content ?? ""}
          target="_blank"
          rel="noopener noreferrer"
          className="sm:hidden absolute bottom-6 left-1/2 -translate-x-1/2 rounded-full border border-border bg-background/90 px-4 py-2 text-sm font-medium text-foreground shadow-lg backdrop-blur transition-colors hover:bg-secondary"
        >
          {t("openInTab")}
        </a>
      </div>
    );
  }
  if (isImage(fileKind(file))) {
    return (
      <div className="flex h-full items-center justify-center overflow-auto p-4">
        <img src={content ?? ""} alt={file.name} className="max-h-full max-w-full object-contain" />
      </div>
    );
  }
  if (isVideo(fileKind(file))) {
    return (
      <div className="flex h-full items-center justify-center bg-black">
        <video src={content ?? ""} controls className="max-h-full max-w-full" />
      </div>
    );
  }
  if (isAudio(fileKind(file))) {
    return (
      <div className="flex h-full items-center justify-center p-6">
        <audio src={content ?? ""} controls className="w-full max-w-xl" />
      </div>
    );
  }
  if (isSpreadsheet(fileKind(file))) {
    if (!content) return null;
    return officeEditor && (!shared || officeEditor.readonly)
      ? <SheetsOrPreview path={file.path} name={file.name} api={officeEditor} onDownload={onDownload} live={file.live} contentKey={content} preview={<SpreadsheetView url={content} name={file.name} />} />
      : <SpreadsheetView url={content} name={file.name} />;
  }
  if (is3d(fileKind(file))) {
    // model-viewer from CDN inside our own iframe shell — no npm dependency.
    // No sandbox: the srcDoc is our template, and an opaque origin couldn't
    // fetch the parent's blob URL.
    return content ? (
      <iframe
        srcDoc={`<!doctype html><html><head><meta charset="utf-8">
<script type="module" src="https://unpkg.com/@google/model-viewer/dist/model-viewer.min.js"></script>
<style>html,body{margin:0;height:100%;overflow:hidden}
model-viewer{width:100vw;height:100vh;background:radial-gradient(ellipse at center,#1a1a1a 0%,#0a0a0a 100%)}</style>
</head><body><model-viewer src="${content}" camera-controls auto-rotate shadow-intensity="1" exposure="1.1" environment-image="neutral"></model-viewer></body></html>`}
        title={file.name}
        className="h-full w-full border-0"
      />
    ) : null;
  }
  if (isMd(fileKind(file))) {
    return <MdDoc path={file.path} content={content ?? ""} shared={shared} readFile={readFile} resolveMedia={resolveMedia} onOpenFile={onOpenFile} />;
  }
  if (lang == null) {
    return <NoPreviewCard file={file} onDownload={onDownload} onShare={onShare} />;
  }
  return (
    <div className="h-full overflow-auto">
      <HighlightedCode code={content ?? ""} language={lang} />
    </div>
  );
}

// Open files as tabs, docked (desktop split pane) or as the overlay drawer.
// A tab's mark, as its tab shows it: its own glyph, an app's icon, else the file's tinted extension tile, as everywhere. `big`: as large
// as the icons of the bar it sits in (the top bar's).
export function TabGlyph({ file: f, big }: { file: CanvasFile; big?: boolean }) {
  const size = big ? "size-4.5" : "size-4";
  return f.glyph ? <Icon name={f.glyph} className={`${size} shrink-0`} />
    : f.icon || f.iconSrc || f.letter ? <AppIcon app={f} className={`${size} rounded-[4px]`} textClassName="text-[13px]" />
    : <SmallFileTile name={f.page ? f.path : f.name} />;
}

export const HEAD_BTN = "flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground";
// A tab that is not a file yet: a design, its size still to choose
export const NEW_DESIGN = ":new-design.fig";
export type MakeItem = { kind: "doc" | "sheet" | "note" | "page" | "design"; label: string; onClick: () => void };

export function Canvas({ tabs, active, docked, hidden, expanded, onToggleExpand, toggleRoom, onSelectTab, onCloseTab, onHide, onAddFile, searchFiles, apps, onAddApp, make, onNewDesign, onAsk, askLabel, askMark, agentName, checkFile, onRestoreFile, readFile, openFile, writeFile, uploadFile, deckOp, pollsFor, listFolders, fetchConnector, appData, org, onShareFile, shareLinks, railWidth = 0, reloadKey, working, designEditorUrl, designHost, videoEditor, officeEditor, renderPage, onBack, backLabel, actions, onCollapse, fileOps }: {
  tabs: CanvasFile[];
  active: string | null;
  docked: boolean;
  hidden?: boolean;
  expanded: boolean;
  working?: string[];   // paths being written — skeleton instead of content
  onToggleExpand: () => void;
  onSelectTab?: (path: string) => void;
  onCloseTab: (path: string) => void;
  onHide: () => void;
  toggleRoom?: boolean;   // the folded side panel's toggle sits over the head's start
  onAddFile?: (path: string) => void;
  searchFiles?: (q: string) => Promise<{ name: string; path: string }[]>;   // + : another file in a tab
  apps?: AppInfo[];
  onAddApp?: (app: AppInfo) => void;
  make?: MakeItem[];   // + : something new, as Files offers it
  onNewDesign?: (preset: string) => void;   // a size chosen in the new design's tab
  onAsk?: (path: string) => void;   // the agent asked about the file in view
  askLabel?: string;
  askMark?: React.ReactNode;   // the agent's own mark beside its name
  agentName?: string;
  checkFile?: (path: string) => Promise<FileCheck>;   // a tab whose file is gone: can the trash bring it back?
  onRestoreFile?: (path: string, row: TrashRow) => Promise<string | null>;   // brought back and opened: where it is now
  readFile: (path: string) => Promise<string>;   // authed text fetch (md/html/code source)
  openFile: (path: string, silent?: boolean) => Promise<string>;    // authed blob URL (pdf / download / media)
  writeFile: WriteFile;  // overwrite (editor); binary for the .fig editor
  uploadFile?: (dir: string, file: File) => Promise<void>;   // images and videos dropped into the editor
  deckOp?: (path: string, body: DeckOp) => Promise<unknown>;     // a deck's slide moves / copies / deletes (→ {added?})
  pollsFor?: (deck: string) => PollApi;   // live polls in a presented deck (the owner's)
  listFolders?: () => Promise<{ name: string; path: string }[]>;  // app save dialog
  fetchConnector?: (name: string, path: string, init: { method: string; headers: Record<string, string>; body?: string }) => Promise<{ status: number; body: string; contentType: string }>;
  appData?: (slug: string, op: Record<string, unknown>) => Promise<unknown>;   // an app's live call to a connector API
  org?: { id: string; name: string } | null;   // lets the share dialog offer the org audience
  onShareFile?: (path: string, audience: string) => Promise<string>;
  shareLinks?: ShareLinks;   // existing links: the Share popover shows one instead of making another
  railWidth?: number;   // the side panel's width, kept clear of the canvas's widest
  onBack?: () => void;   // the file came from a page (Files, Apps): back to it
  backLabel?: string;
  actions?: React.ReactNode;   // what the page it came from offers beside the file
  onCollapse?: () => void;   // put away, the file kept: its toggle at the pane's outer corner, as the side panel's
  reloadKey?: number;  // bump to re-fetch the open document
  designEditorUrl?: string;   // embedded .fig editor base URL (config.design_editor_url)
  videoEditor?: VideoEditorApi;   // the video editor (config.video_editor): Edit on a video
  officeEditor?: OfficeEditorApi;   // Cycls Sheets (config.sheets_editor)
  designHost?: DesignHost;
  renderPage?: (page: string) => React.ReactNode;   // a tab that is a place of the side panel
  fileOps?: FileOps;   // a workspace file's Rename, Duplicate, Move to and Delete, in its ⋯
}) {
  const file = hidden ? null : tabs.find((f) => f.path === active) ?? tabs[tabs.length - 1] ?? null;
  // A design editor left behind stays mounted, hidden, until it has flushed. Noted
  // during render, not in an effect, so it never leaves the tree.
  const [draining, setDraining] = useState<CanvasFile[]>([]);
  // A video whose editor is open stays mounted too, hidden, while another tab is shown (the agent
  // opened the MP4 it rendered, or a page it wrote): the editor is a full-page overlay of its own,
  // still open — stepped aside, its Back to the editor still there — until Done. A video tab closed
  // meanwhile drains like a design.
  const [held, setHeld] = useState<CanvasFile[]>([]);
  const [shown, setShown] = useState<CanvasFile | null>(file);
  if ((file?.path ?? null) !== (shown?.path ?? null)) {
    setShown(file);
    if (shown && file && designEditorUrl && isDesignEditor(fileKind(shown))) {
      setDraining((d) => [...d.filter((x) => x.path !== shown.path), shown]);
    }
    if (shown && file && videoEditorOpen(shown.path)) {
      if (tabs.some((x) => x.path === shown.path)) setHeld((h) => [...h.filter((x) => x.path !== shown.path), shown]);
      else setDraining((d) => [...d.filter((x) => x.path !== shown.path), shown]);
    }
  }
  const closed = held.filter((f) => !tabs.some((x) => x.path === f.path));
  if (closed.length) {
    setHeld((h) => h.filter((f) => tabs.some((x) => x.path === f.path)));
    setDraining((d) => [...d.filter((x) => !closed.some((c) => c.path === x.path)), ...closed]);
  }
  useEffect(() => watchVideoEditors(() => setHeld((h) => {
    const open = h.filter((f) => videoEditorOpen(f.path));
    return open.length === h.length ? h : open;
  })), []);
  const flushing = useRef(new Set<string>());
  const seen = useRef<Record<string, number | undefined>>({});   // the reloadKey each tab last showed
  useEffect(() => {
    for (const f of draining) {
      if (flushing.current.has(f.path)) continue;
      flushing.current.add(f.path);
      void Promise.all([flushDesignEditor(f.path, 5000), flushVideoEditor(f.path, 5000)]).finally(() => {
        flushing.current.delete(f.path);
        setDraining((d) => d.filter((x) => x.path !== f.path));
      });
    }
  }, [draining]);
  // An editor full screen (a design, a workbook, a document) whose tab stops being the one shown — the agent
  // opened another file — would leave a blank screen: full screen ends with it.
  useEffect(() => {
    const tab = typeof document !== "undefined" ? document.fullscreenElement?.closest("[data-canvas-tab]") : null;
    if (tab && tab.getAttribute("data-canvas-tab") !== file?.path) void document.exitFullscreen?.().catch(() => {});
  }, [file?.path]);
  // The last tab unmounts the canvas, leaving nothing to drain: its design or video editor flushes first.
  const closeTab = (path: string) => {
    if (tabs.length === 1 && (designEditorUrl || videoEditorOpen(path)))
      void Promise.all([flushDesignEditor(path, 1500), flushVideoEditor(path, 1500)]).then(() => onCloseTab(path));
    else onCloseTab(path);
  };
  const isAr = getLang() === "ar";
  const { width, startResize, resizing } = usePaneWidth("cycls_canvas_width", 560, 380, 420, railWidth, undefined, 1, 0.25, isAr ? "left" : "right");
  // The canvas stands on the far side, mirrored by the language: its outer edge the screen's, the handle on its inner edge

  // Each tab's ⋯ is its file view's, drawn into the tab (CanvasFileView's menuSlot)
  const slotRefs = useRef(new Map<string, (el: HTMLElement | null) => void>());
  const [menuSlots, setMenuSlots] = useState<Record<string, HTMLElement | null>>({});
  const slotFor = (path: string) => {
    let ref = slotRefs.current.get(path);
    if (!ref) { ref = (el) => setMenuSlots((m) => (m[path] === el ? m : { ...m, [path]: el })); slotRefs.current.set(path, ref); }
    return ref;
  };

  // Rename in the tab itself (its name without the extension, which stays); Move to in Files' folder picker
  const [renaming, setRenaming] = useState<string | null>(null);
  const [moving, setMoving] = useState<string | null>(null);
  const kept = useRef(true);   // Escape leaves the name as it was
  const rename = (f: CanvasFile, v: string) => {
    setRenaming(null);
    const ext = f.name.match(/(.)(\.[^.]+)$/)?.[2] ?? "", stem = f.name.slice(0, f.name.length - ext.length), name = v.trim();
    if (kept.current && name && name !== stem && !name.includes("/")) void fileOps?.rename(f.path, f.path.slice(0, f.path.length - f.name.length) + name + ext);
  };
  const manageable = (f: CanvasFile) => !!fileOps && !f.page && f.content === undefined && !f.writable && !f.live && !f.icon && !f.iconSrc && !f.letter
    && !f.path.startsWith(".preview/");

  const inner = file && (
    <>
      {/* One row, as claude.ai's: Back to the page it came from, the tabs (the one in view with its ⋯ and ×), +, and at
          the far end what the page offers, the whole screen and the toggle that puts the canvas away */}
      <div dir={uiDir()} className={cn("flex h-12 shrink-0 items-center gap-1 border-b border-border pe-2 ps-2", toggleRoom && expanded && "ps-14")}>
        {onBack && (
          <button onClick={onBack} className="me-1 flex h-8 shrink-0 cursor-pointer items-center gap-1 rounded-lg ps-1.5 pe-2.5 text-sm text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground">
            <Icon name="arrow-right" className={cn("size-4", !isAr && "-scale-x-100")} />{backLabel}
          </button>
        )}
        <div role="tablist" className="no-scrollbar flex min-w-0 items-center gap-0.5 overflow-x-auto">
          {tabs.map((f) => {
            const on = f.path === file.path;
            return (
              <div key={f.path} role="tab" aria-selected={on} title={f.page || f.letter ? undefined : f.path} onClick={() => onSelectTab?.(f.path)}
                   className={cn("group flex h-8 max-w-56 shrink-0 cursor-pointer items-center gap-2 rounded-lg pe-1 ps-2 text-[13px] transition-colors",
                     on ? "bg-secondary text-foreground" : "text-muted-foreground hover:text-foreground")}>
                <TabGlyph file={f} />
                {renaming === f.path ? (
                  <input autoFocus defaultValue={f.name.replace(/(.)\.[^.]+$/, "$1")} dir="auto" aria-label={t("rename")}
                         onFocus={(e) => { kept.current = true; e.currentTarget.select(); }} onClick={(e) => e.stopPropagation()}
                         onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); if (e.key === "Escape") { kept.current = false; e.currentTarget.blur(); } }}
                         onBlur={(e) => rename(f, e.currentTarget.value)}
                         className="w-40 min-w-0 rounded-md bg-background px-1.5 py-0.5 text-[13px] text-foreground outline-none ring-1 ring-border" />
                ) : <span className="min-w-0 truncate"><bdi>{f.page || f.letter ? f.name : f.name.replace(/(.)\.[^.]+$/, "$1")}</bdi></span>}
                <span ref={slotFor(f.path)} className={cn("flex empty:hidden", !on && "hidden")} />
                <button onClick={(e) => { e.stopPropagation(); closeTab(f.path); }} aria-label={t("close")} title={t("close")}
                        className={cn("flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md transition-colors hover:bg-foreground/10",
                          !on && "opacity-0 group-hover:opacity-100")}>
                  <Icon name="x" className="size-3.5" />
                </button>
              </div>
            );
          })}
        </div>
        {onAddFile && searchFiles && <AddTab onAdd={onAddFile} searchFiles={searchFiles} apps={apps} onAddApp={onAddApp} make={make} />}
        <span className="flex-1" />
        {actions}
        {/* From a page it already has the whole screen, and Show chat is the way back beside a chat */}
        {!onBack && (
          <button onClick={onToggleExpand} className={HEAD_BTN} aria-label={expanded ? t("collapse") : t("expand")} title={expanded ? t("collapse") : t("expand")}>
            <Icon name={expanded ? "collapse" : "expand"} className="size-4" />
          </button>
        )}
        {onCollapse && docked && !onBack && (
          <button onClick={onCollapse} aria-label={t("collapse")} title={t("collapse")} className={HEAD_BTN}>
            <Icon name="sidebar" className="size-4.5 rtl:-scale-x-100" />
          </button>
        )}
      </div>
      <div className="relative flex min-h-0 flex-1 flex-col">
        {/* Every open tab stays mounted, hidden, so going back to one finds it as it was. In path order,
            never tab order: a reorder must not move a frame in the DOM, which reloads it. A closed tab
            whose design or video editor still has to save stays too (draining) until it has. */}
        {[...tabs, ...draining.filter((d) => !tabs.some((t) => t.path === d.path))].sort((a, b) => (a.path < b.path ? -1 : 1)).map((f) => {
          const on = f.path === file.path;
          // A hidden tab catches up on the agent's writes when it is shown, not at every turn's end.
          const reload = on ? (seen.current[f.path] = reloadKey) : (seen.current[f.path] ??= reloadKey);
          return (
            <div key={f.path} inert={!on} aria-hidden={on ? undefined : true} data-canvas-tab={f.path}
                 className={on ? "flex min-h-0 flex-1 flex-col" : "pointer-events-none invisible absolute inset-0 flex flex-col"}>
              {f.page === "new-design" ? <NewDesign onPick={(preset) => onNewDesign?.(preset)} />
                : f.page ? renderPage?.(f.page) : on && working?.includes(f.path) ? <CanvasWorking name={f.name} /> : (
                <CanvasFileView
                  file={f}
                  checkFile={checkFile}
                  onRestoreFile={onRestoreFile}
                  onClose={() => onCloseTab(f.path)}
                  readFile={readFile}
                  openFile={openFile}
                  writeFile={writeFile}
                  uploadFile={uploadFile}
                  deckOp={deckOp}
                  pollsFor={pollsFor}
                  listFolders={listFolders}
                  fetchConnector={fetchConnector}
                  appData={appData}
                  org={org}
                  onShareFile={onShareFile}
                  shareLinks={shareLinks}
                  reloadKey={reload}
                  designEditorUrl={designEditorUrl}
                  designHost={designHost}
                  videoEditor={videoEditor}
                  officeEditor={officeEditor}
                  onOpenFile={onAddFile}
                  menuSlot={menuSlots[f.path] ?? null}
                  onAsk={onAsk && (() => onAsk(f.path))}
                  askLabel={askLabel}
                  askMark={askMark}
                  agentName={agentName}
                  manage={fileOps && manageable(f) ? { rename: () => setRenaming(f.path), duplicate: () => void fileOps.duplicate(f.path),
                    move: listFolders ? () => setMoving(f.path) : undefined, remove: () => void fileOps.remove(f.path) } : undefined}
                />
              )}
            </div>
          );
        })}
      </div>
      {moving && listFolders && (() => {
        const name = moving.split("/").pop()!, dir = moving.slice(0, -name.length - 1);
        return <MoveDialog names={[name]} currentDir={dir} listFolders={listFolders} onClose={() => setMoving(null)}
                           onMove={(dest) => { setMoving(null); void fileOps?.rename(moving, dest ? `${dest}/${name}` : name); }} />;
      })()}
    </>
  );

  if (docked) {
    return (
      <AnimatePresence initial={false}>
        {file && (
          <motion.aside
            key="canvas"
            dir="ltr"
            initial={{ width: 0 }}
            animate={expanded ? { width: "100%" } : { width }}
            exit={{ width: 0 }}
            transition={resizing ? { duration: 0 } : slide}
            className={cn("relative overflow-hidden", expanded ? "min-w-0 flex-1" : "shrink-0")}
          >
            <div
              className={cn("flex flex-col overflow-hidden bg-background",
                            expanded ? "h-full w-full" : cn("absolute inset-y-0", isAr ? "left-0" : "right-0"))}
              style={expanded ? undefined : { width }}
            >
              {!expanded && (
                <div
                  onMouseDown={startResize}
                  className={cn("absolute bottom-0 top-0 z-20 w-1.5 cursor-ew-resize hover:bg-accent/30", isAr ? "right-0" : "left-0")}
                  aria-label="Resize canvas"
                />
              )}
              {inner}
            </div>
          </motion.aside>
        )}
      </AnimatePresence>
    );
  }

  if (file && expanded) {
    return (
      <>
        <div className="fixed inset-0 z-[55] bg-black/30 backdrop-blur-[2px]" onClick={onHide} />
        <div dir="ltr" className="fixed inset-2 z-[60] flex flex-col overflow-hidden rounded-xl border border-border bg-background">
          {inner}
        </div>
      </>
    );
  }

  return (
    <AnimatePresence>
      {file && (
        <>
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.15 }}
            className="fixed inset-0 z-[55] bg-black/30 backdrop-blur-[2px]"
            onClick={onHide}
          />
          <motion.div
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", damping: 25, stiffness: 200 }}
            className="fixed bottom-1 right-1 top-1 z-[60] flex w-[calc(100%-0.5rem)] flex-col overflow-hidden rounded-xl border border-border bg-background sm:w-[720px] lg:w-[60vw] lg:max-w-[960px]"
            dir="ltr"
          >
            {inner}
          </motion.div>
        </>
      )}
    </AnimatePresence>
  );
}

const WORKING_WORDS = {
  en: ["Writing", "Crafting", "Brewing", "Weaving", "Sculpting", "Conjuring", "Cooking", "Polishing"],
  ar: ["أكتب", "أشتغل", "أصمّم", "أتفنن", "أبني", "أظبّط", "أنسّق", "ألمّع"],
} as const;

function CanvasWorking({ name }: { name: string }) {
  const widths = ["45%", "92%", "84%", "88%", "62%", "", "78%", "86%", "70%", "40%"];
  const words = WORKING_WORDS[getLang()] || WORKING_WORDS.en;
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setTick((n) => n + 1), 1600);
    return () => clearInterval(id);
  }, []);
  const word = words[tick % words.length];
  return (
    <div className="flex h-full flex-col">
      <LoadingBar active />
      <div className="flex flex-1 flex-col items-center justify-center gap-10 px-8">
        <div className="w-full max-w-md space-y-3.5">
          {widths.map((w, i) => (w === ""
            ? <div key={i} className="h-2" />
            : <div key={i} className="h-3 animate-pulse rounded bg-secondary" style={{ width: w, animationDelay: `${i * 140}ms` }} />))}
        </div>
        <div className="flex flex-col items-center gap-1 text-center">
          <div className="h-8 overflow-hidden">
            <AnimatePresence mode="popLayout" initial={false}>
              <motion.div
                key={word}
                initial={{ y: 18, opacity: 0 }}
                animate={{ y: 0, opacity: 1 }}
                exit={{ y: -18, opacity: 0 }}
                transition={{ duration: 0.3, ease: "easeOut" }}
                className="text-xl font-medium text-foreground"
              >
                {word}
              </motion.div>
            </AnimatePresence>
          </div>
          <span className="text-sm text-muted-foreground" dir="auto">{name}</span>
        </div>
      </div>
    </div>
  );
}

// The menu is position:fixed from the button's rect so the pane's
// overflow-hidden can't clip it, and clamped to the window (the + sits near its edge).
const ADD_MENU_W = 288;   // w-72
export const addMenuLeft = (buttonLeft: number, viewport: number) =>
  Math.max(8, Math.min(buttonLeft, viewport - ADD_MENU_W - 8));
// Under what opened it, on the reader's side of it, kept inside the window
const under = (r: DOMRect, w: number) => ({ top: r.bottom + 6, left: getLang() === "ar" ? Math.max(8, r.right - w) : addMenuLeft(r.left, innerWidth) });
const HEAD = "px-2 pb-1 pt-2.5 text-xs font-medium text-muted-foreground";
const ROW = "flex h-9 w-full cursor-pointer items-center gap-2.5 rounded-lg px-2 text-start text-sm text-foreground transition-colors hover:bg-secondary";

// + : something new, or another file or app in a tab. A search, then each group under its name (new apart from the files
// there), nothing between them but space.
function AddTab({ onAdd, searchFiles, apps = [], onAddApp, make = [] }: {
  onAdd: (path: string) => void;
  searchFiles: (q: string) => Promise<{ name: string; path: string }[]>;
  apps?: AppInfo[];
  onAddApp?: (app: AppInfo) => void;
  make?: MakeItem[];
}) {
  const [at, setAt] = useState<DOMRect | null>(null);
  const [q, setQ] = useState("");
  const [results, setResults] = useState<{ name: string; path: string }[]>([]);
  const needle = q.trim().toLowerCase();
  const found = onAddApp && needle ? apps.filter((a) => a.name.toLowerCase().includes(needle) || a.slug.includes(needle)) : [];
  useEffect(() => {
    if (!at) return;
    let dead = false;
    searchFiles(q).then((r) => { if (!dead) setResults(r.slice(0, 8)); });
    return () => { dead = true; };
  }, [at != null, q, searchFiles]);   // eslint-disable-line react-hooks/exhaustive-deps
  const close = () => setAt(null);
  return (
    <>
      <button onClick={(e) => { if (at) return close(); setQ(""); setAt(e.currentTarget.getBoundingClientRect()); }} className={HEAD_BTN}
              aria-label={t("openAFile")} title={t("openAFile")}>
        <Icon name="plus" className="size-4" />
      </button>
      <Popover open={!!at} onClose={close} className="w-72 rounded-[14px] border border-border bg-background p-1.5" style={at ? under(at, ADD_MENU_W) : undefined}>
        <div dir={uiDir()}>
          <label className="flex h-9 items-center gap-2 rounded-lg bg-secondary px-2.5">
            <Icon name="search" className="size-4 shrink-0 text-muted-foreground" />
            <input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("searchFilesPlaceholder")}
                   className="min-w-0 flex-1 bg-transparent text-sm text-foreground placeholder:text-muted-foreground focus:outline-none" />
          </label>
          {!needle && make.length > 0 && (
            <div>
              <p className={HEAD}>{t("makeNew")}</p>
              {make.map((m) => <button key={m.kind} onClick={() => { close(); m.onClick(); }} className={ROW}><MakeGlyph kind={m.kind} small />{m.label}</button>)}
            </div>
          )}
          <div className="max-h-64 overflow-y-auto pt-1.5">
            {!needle && results.length > 0 && <p className={cn(HEAD, "pt-1")}>{t("latestFiles")}</p>}
            {found.map((a) => (
              <button key={a.slug} onClick={() => { close(); onAddApp?.(a); }} className={ROW}>
                <AppIcon app={a} className="size-5 rounded-[5px]" textClassName="text-[13px]" /><span className="truncate">{a.name}</span>
              </button>
            ))}
            {results.map((r) => (
              <button key={r.path} onClick={() => { close(); onAdd(r.path); }} className={ROW} title={r.path}>
                <SmallFileTile name={r.name} /><span className="min-w-0 truncate"><bdi>{shownName(r.name)}</bdi></span>
              </button>
            ))}
            {needle && !found.length && !results.length && <p className="px-2 py-3 text-center text-sm text-muted-foreground">{t("noResults")}</p>}
          </div>
        </div>
      </Popover>
    </>
  );
}

// A tab's ⋯: what can be done with the file, under the tab; groups apart by space (`gap`), never a line
type TabAction = { label: string; icon: IconName; onClick: () => void; gap?: boolean; danger?: boolean };
export type FileOps = {
  rename: (from: string, to: string) => Promise<void>;   // a new name, or another folder
  duplicate: (path: string) => Promise<void>;
  remove: (path: string) => Promise<unknown>;            // to the trash, with Undo
};
function TabMenu({ at, items, onClose }: { at: DOMRect; items: TabAction[]; onClose: () => void }) {
  return (
    <Popover open onClose={onClose} className="w-56 rounded-[14px] border border-border bg-background p-1.5" style={under(at, 224)}>
      <div dir={uiDir()}>
        {items.map((m) => (
          <button key={m.label} onClick={() => { onClose(); m.onClick(); }} className={cn(ROW, m.gap && "mt-2", m.danger && "text-red-600 dark:text-red-400")}>
            <Icon name={m.icon} className={cn("size-4 shrink-0", !m.danger && "text-muted-foreground")} strokeWidth={1.8} />{m.label}
          </button>
        ))}
      </div>
    </Popover>
  );
}

// A new design's tab: its size first, as each one is made at a size
function NewDesign({ onPick }: { onPick: (preset: string) => void }) {
  return (
    <div dir={uiDir()} className="flex h-full flex-col items-center justify-center overflow-y-auto px-6 py-10">
      <h2 className="text-base font-medium text-foreground">{t("pickDesignSize")}</h2>
      <div className="mt-6 grid w-full max-w-lg grid-cols-3 gap-3">
        {DESIGN_PRESETS.map((p) => {
          const [w, h] = p.size, k = 56 / Math.max(w, h);
          return (
            <button key={p.key} data-testid={`new-design-${p.key}`} onClick={() => onPick(p.key)}
                    className="flex cursor-pointer flex-col items-center rounded-xl border border-border px-2 pb-3 pt-4 transition-colors hover:border-foreground/25">
              <span className="flex size-16 items-center justify-center">
                <span className="rounded-[3px] border border-foreground/15 bg-foreground/[0.06]" style={{ width: w * k, height: h * k }} />
              </span>
              <span className="mt-2 text-sm text-foreground">{t(p.label)}</span>
              <span className="text-xs text-muted-foreground" dir="ltr">{w} × {h}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

// A page with nothing in it yet (one just made in Files): one plain line, and the agent who builds it
function EmptyPage({ agent, askLabel, askMark, onAsk }: { agent: string; askLabel: string; askMark?: React.ReactNode; onAsk: () => void }) {
  return (
    <div dir={uiDir()} className="flex h-full flex-col items-center justify-center px-6 text-center">
      <p className="text-base font-medium text-foreground">{t("emptyPage").replace("{agent}", agent)}</p>
      <button onClick={onAsk} className="mt-5 flex h-9 cursor-pointer items-center gap-2 rounded-xl bg-secondary px-4 text-sm font-medium text-foreground transition-colors hover:bg-secondary/70">
        {askMark ?? <Icon name="chat" className="size-4" strokeWidth={1.8} />}{askLabel}
      </button>
    </div>
  );
}

// Keyed by path from the parent: each open file keeps its own state.
function CanvasFileView({ file, checkFile, onRestoreFile, onClose, readFile, openFile, writeFile, uploadFile, deckOp, pollsFor, listFolders, fetchConnector, appData, org, onShareFile, shareLinks, reloadKey, designEditorUrl, designHost, videoEditor, officeEditor, onOpenFile, menuSlot, onAsk, askLabel, askMark, agentName, manage }: {
  file: CanvasFile;
  menuSlot: HTMLElement | null;   // its tab's ⋯ goes here
  manage?: { rename: () => void; duplicate: () => void; move?: () => void; remove: () => void };
  onAsk?: () => void;
  askLabel?: string;
  askMark?: React.ReactNode;
  agentName?: string;
  checkFile?: (path: string) => Promise<FileCheck>;
  onRestoreFile?: (path: string, row: TrashRow) => Promise<string | null>;
  onClose: () => void;
  onOpenFile?: (path: string) => void;   // a link in a document to another workspace file
  uploadFile?: (dir: string, file: File) => Promise<void>;
  readFile: (path: string, silent?: boolean) => Promise<string>;
  openFile: (path: string, silent?: boolean) => Promise<string>;
  writeFile: WriteFile;
  deckOp?: (path: string, body: DeckOp) => Promise<unknown>;
  pollsFor?: (deck: string) => PollApi;   // live polls in a presented deck (the owner's)
  listFolders?: () => Promise<{ name: string; path: string }[]>;
  fetchConnector?: (name: string, path: string, init: { method: string; headers: Record<string, string>; body?: string }) => Promise<{ status: number; body: string; contentType: string }>;
  appData?: (slug: string, op: Record<string, unknown>) => Promise<unknown>;
  org?: { id: string; name: string } | null;
  onShareFile?: (path: string, audience: string) => Promise<string>;
  shareLinks?: ShareLinks;
  reloadKey?: number;
  designEditorUrl?: string;
  videoEditor?: VideoEditorApi;
  officeEditor?: OfficeEditorApi;
  designHost?: DesignHost;
}) {
  const [bump, setBump] = useState(0);   // a document asked to refetch itself (a deck was edited)
  // The header's two places a document view may fill (canvas-header-slot.ts).
  const [slotStart, setSlotStart] = useState<HTMLElement | null>(null);
  const [slotEnd, setSlotEnd] = useState<HTMLElement | null>(null);
  const headerSlots = useMemo(() => ({ start: slotStart, end: slotEnd }), [slotStart, slotEnd]);
  const { content, setContent, error, gone } = useFileContent(file, readFile, openFile, (reloadKey ?? 0) + bump, !designEditorUrl,
                                                       !!designEditorUrl && !!designHost?.fetchVersioned);
  const onReload = useCallback(() => setBump((n) => n + 1), []);
  // The agent changed this file mid-turn (a Video edit): fetch it again now, not when the turn ends.
  useEffect(() => {
    const onRefresh = (e: Event) => {
      if ((e as CustomEvent<{ path?: string }>).detail?.path === file.path) setBump((n) => n + 1);
    };
    window.addEventListener("cycls:canvas-refresh", onRefresh);
    return () => window.removeEventListener("cycls:canvas-refresh", onRefresh);
  }, [file.path]);
  const resolveMedia = useMemo(() => mediaResolver(file.path, openFile), [file.path, openFile]);
  const [menuOpen, setMenuOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const menuAt = useRef<DOMRect | undefined>(undefined);   // the header's ⋯: Share opens beside it
  const [historyOpen, setHistoryOpen] = useState(false);
  const md = isMd(fileKind(file));
  const lang = codeLang(fileKind(file));
  const isText = md || lang != null;   // text-based: editable + copyable

  const copy = () => {
    if (content == null) return;
    void navigator.clipboard.writeText(content);
  };

  // A design opens in its editor — there is no preview first. ▶ Present, the slide tools and the speaker notes
  // are in the editor itself, which asks the app for what it can't do (below: "cycls:design-present",
  // "cycls:design-slide-op"). An older editor — no "present" in its `ready`, today's production one — keeps the
  // Edit / Preview switch and its preview, as before (and its end of the agent's turn: the preview again, unless
  // the person took to the editor meanwhile). While the editor starts (4–8 s the first time), a picture of the
  // design's first slide, so it is never blank.
  const design = isDesignEditor(fileKind(file)) && !!designEditorUrl;
  const [presents, setPresents] = useState<boolean | null>(() => designEditorPresents(file.path));
  useEffect(() => {
    setPresents(designEditorPresents(file.path));
    const onEditor = (e: Event) => {
      if ((e as CustomEvent<{ path?: string }>).detail?.path === file.path) setPresents(designEditorPresents(file.path));
    };
    window.addEventListener("cycls:design-editor", onEditor);
    return () => window.removeEventListener("cycls:design-editor", onEditor);
  }, [file.path]);
  const [previewing, setPreviewing] = useState(false);
  const [editorOn, setEditorOn] = useState(true);
  const [preview, setPreview] = useState<string | null>(null);     // its slide manifest
  const [previewFailed, setPreviewFailed] = useState(false);
  // With several pages, they are tabs above the design, in the editor and the preview alike.
  const pagesInfo = useDesignPages(file.path);
  const several = design && !!pagesInfo && pagesInfo.pages.length > 1;
  const previewPage = useRef<string | undefined>(undefined);
  const [shownPage, setShownPage] = useState<string | undefined>(undefined);
  // No default from the ref: falling back to the first page must not retry the failed one.
  const loadPreview = useCallback(async (page: string | undefined) => {
    previewPage.current = page;
    setShownPage(page);
    try {
      setPreview(await readFile(`${file.path}?as=slides${pageQuery(page)}`, true));
      setPreviewFailed(false);
    } catch {
      if (page) return loadPreview(undefined);   // a page renamed or removed since: the first one
      setPreviewFailed(true);
    }
  }, [readFile, file.path]);
  // The editor follows too, so Edit comes back on that page.
  const pickPage = (page: string) => {
    showDesignPage(file.path, page);
    if (previewing) void loadPreview(page);
  };
  const showPreview = async () => {
    setPreviewFailed(false);
    setPreviewing(true);
    track("design_previewed", {});
    await flushDesignEditor(file.path, 3000);   // what's unsaved is in the preview
    await loadPreview(designPage(file.path) ?? previewPage.current);
  };
  const edit = () => { setEditorOn(true); setPreviewing(false); };
  // Its slides as pictures, once: what it is ("Deck · 8 slides"), and its first slide while the editor starts.
  // Not for a design the agent is making (it is drawn in the editor as it is made).
  useEffect(() => { if (design && !file.live) void loadPreview(undefined); }, []);   // eslint-disable-line react-hooks/exhaustive-deps
  const [editorReady, setEditorReady] = useState(false);
  useEffect(() => {
    if (!design) return;
    const onLoaded = (e: Event) => {
      if ((e as CustomEvent<{ path?: string }>).detail?.path === file.path) setEditorReady(true);
    };
    window.addEventListener("cycls:design-loaded", onLoaded);
    const giveUp = window.setTimeout(() => setEditorReady(true), 30000);   // an editor that never opens says why itself
    return () => { window.removeEventListener("cycls:design-loaded", onLoaded); window.clearTimeout(giveUp); };
  }, [design, file.path]);
  const opening = design && presents !== false && !editorReady && !file.live && !previewing;
  const openingPicture = opening && preview ? parseDeck(preview)?.slides?.[0] ?? null : null;
  // The agent's turn (an older editor's): a person in the editor keeps it, and sees the changes land there; one on
  // the preview keeps the preview, which shows each change as it is saved (below). A design the agent is making
  // opens in the editor, to watch it built; when that turn ends, its preview — unless the person clicked into the
  // editor meanwhile (the window loses focus to its frame). With an editor that presents, it simply stays.
  const body = useRef<HTMLDivElement>(null);
  const handled = useRef(false);
  const wasLive = useRef(!!file.live);
  const agentsEditor = useRef(design && !!file.live);   // the editor is up because the agent opened the design in it
  useEffect(() => {
    if (!design) return;
    if (file.live && !wasLive.current) handled.current = false;
    if (!file.live && wasLive.current) {
      if (presents === false && (previewing || (agentsEditor.current && !handled.current))) void showPreview();
      agentsEditor.current = false;                       // from here on, where it is shown is the person's
    }
    wasLive.current = !!file.live;
  }, [file.live, design]);   // eslint-disable-line react-hooks/exhaustive-deps
  // ▶ Present in the editor: the deck as saved (what is unsaved is saved first), full screen, from that slide (by
  // name; its place, should the name be gone). The keys then drive the presenter, not the editor under it. Its
  // slides take the service a moment to draw (6–12 s measured): the screen goes to the presenter's black at once,
  // full screen while the click still counts, and says so.
  const [showing, setShowing] = useState<{ deck: DeckManifest; start: number } | "getting" | null>(null);
  const leavePresenting = () => {
    setShowing(null);
    if (document.fullscreenElement === document.documentElement) void document.exitFullscreen().catch(() => {});
  };
  const polls = useMemo(() => pollsFor?.(file.path), [pollsFor, file.path]);
  useEffect(() => {
    if (!design) return;
    const onPresent = async (e: Event) => {
      const d = (e as CustomEvent<{ path?: string; page?: string; slide?: string; index?: number }>).detail;
      if (d?.path !== file.path) return;
      if (document.activeElement instanceof HTMLIFrameElement) document.activeElement.blur();
      setShowing("getting");
      if (!document.fullscreenElement) void document.documentElement.requestFullscreen?.().catch(() => {});
      await flushDesignEditor(file.path, 3000);
      // The first page (or the only one) is asked for by no name: its manifest is the one a save draws in the
      // background (design/refresh.py) once saves go quiet. By name it was another entry in the cache, drawn
      // again on every Present (the editor always names its page).
      const pages = designPages(file.path)?.pages;
      const page = d.page && !(pages && (pages.length < 2 || d.page === pages[0])) ? d.page : undefined;
      try {
        const deck = parseDeck(await readFile(`${file.path}?as=slides${pageQuery(page)}`, true));
        if (!deck?.count) return leavePresenting();
        const byName = d.slide ? (deck.names ?? []).indexOf(d.slide) : -1;
        const start = byName >= 0 ? byName : Math.min(Math.max(0, d.index ?? 0), deck.count - 1);
        track("deck_presented", { slides: deck.count, from: start === 0 ? "start" : "current" });
        setShowing((now) => (now === "getting" ? { deck, start } : now));   // not if it was left meanwhile
      } catch {
        leavePresenting();   // nothing to present: the editor stays as it is
      }
    };
    window.addEventListener("cycls:design-present", onPresent);
    return () => window.removeEventListener("cycls:design-present", onPresent);
  }, [design, file.path, readFile]);
  // + Add slide in the editor: made by the service in the deck's theme, after the slide in view, and handed to the
  // editor as an agent's edit is (made in place; the editor then shows it). Undo in the editor doesn't take it back.
  useEffect(() => {
    if (!design || !deckOp) return;
    const onSlideOp = async (e: Event) => {
      const d = (e as CustomEvent<{ path?: string; op?: string; number?: number }>).detail;
      if (d?.path !== file.path || d.op !== "add") return;
      await flushDesignEditor(file.path, 3000);
      try {
        const r = (await deckOp(file.path, { op: "add", ...(typeof d.number === "number" ? { number: d.number } : {}) })) as
          { added?: number; script?: string; version?: string; live?: boolean } | undefined;
        track("deck_slide_added", {});
        if (r?.live) return;                                    // the room made it, this editor with it
        if (typeof r?.script === "string") {                    // made here as the agent's edits are: no reload
          window.dispatchEvent(new CustomEvent("cycls:design-command", {
            detail: { path: file.path, script: r.script, version: r.version, intent: "add a slide", reload: false, live: false } }));
          return;
        }
        if (typeof r?.added === "number") showDesignSlideAfterLoad(file.path, r.added - 1);
        if (!designInRoom(file.path)) reloadDesignEditors(file.path);   // in a room it reopens by itself
      } catch { /* the editor's "Adding…" gives up by itself */ }
    };
    window.addEventListener("cycls:design-slide-op", onSlideOp);
    return () => window.removeEventListener("cycls:design-slide-op", onSlideOp);
  }, [design, deckOp, file.path]);
  useEffect(() => {
    if (!file.live) return;
    const onBlur = () => setTimeout(() => { if (body.current?.contains(document.activeElement)) handled.current = true; });
    window.addEventListener("blur", onBlur);
    return () => window.removeEventListener("blur", onBlur);
  }, [file.live]);
  // What it is, said beside its name: "Deck · 8 slides".
  const kind = designKind(preview ?? (isDesignEditor(fileKind(file)) && !designEditorUrl ? content : null));
  useEffect(() => {   // an agent edit while previewing is already saved: show it
    if (!previewing) return;
    const onCommand = (e: Event) => {
      if ((e as CustomEvent<{ path?: string }>).detail?.path === file.path) void loadPreview(previewPage.current);
    };
    window.addEventListener("cycls:design-command", onCommand);
    return () => window.removeEventListener("cycls:design-command", onCommand);
  }, [previewing, file.path, loadPreview]);

  const download = () => openFile(`${file.path}?download=1`).then((url) => saveBlob(url, file.path.split('/').pop() || file.name)).catch(() => {});
  // Rendered from the saved file by the design service, so the editor flushes first.
  const downloadDesignAs = async (as: "png" | "pdf" | "pptx" | "images") => {
    await flushDesignEditor(file.path, 3000);
    track("design_exported", { format: as, files: 1 });
    const page = previewing ? previewPage.current : designPage(file.path);
    openFile(`${file.path}?as=${as}${pageQuery(page)}&download=1`)
      .then((url) => saveBlob(url, `${shownName(file.path.split("/").pop() || file.name)}${page ? `-${page}` : ""}.${as === "images" ? "zip" : as}`)).catch(() => {});
  };
  const reloadFile = useCallback(() => openFile(file.path), [openFile, file.path]);

  // Open HTML as a standalone page (its own browsing context) — a stable,
  // full-window render that doesn't reflow with the drawer, plus print/PDF.
  const openInTab = () => {
    if (content == null) return;
    window.open(URL.createObjectURL(new Blob([content], { type: "text/html" })), "_blank");
  };

  const startEdit = () => { setDraft(content ?? ""); setEditing(true); };
  // A note is written in place, as claude.ai's documents are: no Edit, no Save, each change saved a moment after it.
  // Lexical settling the file it opened is no change (`touched`); the file changed by the agent opens again.
  const liveMd = md && content != null && !PLAIN_MD.test(content) && file.content === undefined && !file.live && !gone;
  const savedMd = useRef<string | null>(null), draftMd = useRef<string | null>(null), touched = useRef(false), saveTimer = useRef(0);
  const [edKey, setEdKey] = useState(0);
  useEffect(() => {
    if (content == null || content === savedMd.current || content === draftMd.current) return;
    savedMd.current = draftMd.current = content;
    touched.current = false;
    setEdKey((k) => k + 1);
  }, [content]);
  const saveMd = useCallback(() => {
    clearTimeout(saveTimer.current);
    saveTimer.current = 0;
    const text = draftMd.current;
    if (text == null || text === savedMd.current) return;
    savedMd.current = text;
    void Promise.resolve(writeFile(file.path, text)).then(() => setContent(text), () => { savedMd.current = null; });
  }, [writeFile, file.path, setContent]);
  useEffect(() => () => { if (saveTimer.current) saveMd(); }, [saveMd]);
  const onMdChange = (text: string) => {
    if (!touched.current) return;
    draftMd.current = text;
    clearTimeout(saveTimer.current);
    saveTimer.current = window.setTimeout(saveMd, 600);
  };
  const uploadMedia = uploadFile && (async (f: File) => {
    const name = `${Date.now().toString(36)}-${f.name.replace(/[^\p{L}\p{N}._-]+/gu, "-")}`;   // nothing markdown reads as syntax
    await uploadFile(`${file.path.slice(0, file.path.lastIndexOf("/") + 1)}media`, new File([f], name, { type: f.type }));
    return `media/${name}`;   // beside the document, relative to it
  });

  const save = async () => {
    setSaving(true);
    try {
      await writeFile(file.path, draft);
      setContent(draft);
      setEditing(false);
    } finally {
      setSaving(false);
    }
  };

  // Tab inserts two spaces instead of moving focus.
  const onEditorKey = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== "Tab") return;
    e.preventDefault();
    const el = e.currentTarget;
    const s = el.selectionStart, en = el.selectionEnd;
    setDraft((d) => d.slice(0, s) + "  " + d.slice(en));
    requestAnimationFrame(() => { el.selectionStart = el.selectionEnd = s + 2; });
  };

  const headerBtn = "flex size-8 items-center justify-center rounded-lg text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer";
  const dl = (label: string, onClick: () => void): TabAction => ({ label, icon: "download", onClick });
  const actions: TabAction[] = file.content !== undefined ? [] : [
    ...(onShareFile ? [{ label: t("share"), icon: "share" as const, onClick: () => setShareOpen(true) }] : []),
    ...(isText && content != null ? [{ label: t("copy"), icon: "copy" as const, onClick: copy }] : []),
    ...(isText && !liveMd && content != null ? [{ label: t("edit"), icon: "pencil" as const, onClick: startEdit }] : []),
    // Not a composition: as a page in its own tab its script would run on this origin.
    ...(isHtml(fileKind(file)) && !isComposition(fileKind(file)) && content ? [{ label: t("openInTab"), icon: "arrow-up-right" as const, onClick: openInTab }] : []),
    ...(md ? [{ label: t("exportPdf"), icon: "doc" as const, onClick: () => window.print() }] : []),
    ...(isDesignEditor(fileKind(file)) && designEditorUrl && designHost?.listVersions
      ? [{ label: t("versionHistory"), icon: "clock" as const, onClick: () => setHistoryOpen(true) }] : []),
    // What people know first — a deck as PowerPoint, PDF or its images — and the design file last.
    ...(isDesignEditor(fileKind(file)) ? [
      ...(kind?.several ? [dl(t("downloadPdf"), () => void downloadDesignAs("pdf")), dl(t("downloadPptx"), () => void downloadDesignAs("pptx")),
                           dl(t("downloadImages"), () => void downloadDesignAs("images"))]
        : [dl(t("downloadPng"), () => void downloadDesignAs("png")), dl(t("downloadPdf"), () => void downloadDesignAs("pdf"))]),
      dl(t("downloadFig"), download),
    ] : [dl(t("download"), download)]),
    // The file itself, as Files offers it: its name, a copy, its folder; then away to the trash
    ...(manage ? [
      { label: t("rename"), icon: "rename" as const, onClick: manage.rename, gap: true },
      { label: t("makeCopy"), icon: "duplicate" as const, onClick: manage.duplicate },
      ...(manage.move ? [{ label: t("moveTo"), icon: "folder" as const, onClick: manage.move }] : []),
      { label: t("delete"), icon: "trash" as const, onClick: manage.remove, gap: true, danger: true },
    ] : []),
  ];

  return (
    <>
      {/* The file's ⋯, in its tab */}
      {menuSlot && actions.length > 0 && createPortal(
        <button onClick={(e) => { e.stopPropagation(); menuAt.current = e.currentTarget.getBoundingClientRect(); setMenuOpen((o) => !o); }}
                aria-label={t("more")} title={t("more")}
                className="flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-md transition-colors hover:bg-foreground/10">
          <Icon name="dots" className="size-3.5" />
        </button>, menuSlot)}
      {menuOpen && menuAt.current && <TabMenu at={menuAt.current} items={actions} onClose={() => setMenuOpen(false)} />}
      {/* What this kind of file offers besides (a design's people and comments, a document editor's, an app to install,
          a code edit's Save): a row of its own only when there is something in it */}
      <div dir={uiDir()} className="flex h-11 shrink-0 items-center gap-2 border-b border-border px-3 [&:not(:has(>:not(:empty)))]:hidden">
        {kind && <span className="shrink-0 text-xs text-muted-foreground" data-testid="design-kind">{kind.label}</span>}
        <span ref={setSlotStart} className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground empty:hidden" data-testid="canvas-header-start" />
        <div className="flex-1" />
        <div ref={setSlotEnd} className="flex shrink-0 items-center gap-2 empty:hidden" data-testid="canvas-header-end" />
        {editing ? (
          <>
            <button onClick={() => setEditing(false)} className="cursor-pointer px-2 py-1 text-xs text-muted-foreground transition-colors hover:text-foreground">
              {t("cancel")}
            </button>
            <button onClick={save} disabled={saving} className="cursor-pointer rounded-md bg-secondary px-3 py-1.5 text-xs font-medium text-foreground transition-colors hover:bg-secondary/80 disabled:opacity-50">
              {saving ? t("saving") : t("save")}
            </button>
          </>
        ) : (
          <>
            {file.content !== undefined && <span className="hidden text-xs text-muted-foreground sm:inline">{t("appExample")}</span>}
            {file.install && <button onClick={file.install} className="cursor-pointer rounded-full bg-foreground px-3.5 py-1.5 text-xs font-medium text-background hover:opacity-80">{t("appInstall")}</button>}
            {design && !previewing && <DesignPresenceRow path={file.path} />}
            {/* An older editor can't draw pins: comment on the preview instead. */}
            {design && !previewing && <CommentButtons path={file.path}
                                                      onComment={(adding) => { if (adding && !designEditorComments(file.path)) void showPreview(); }}
                                                      onList={() => { if (!designEditorComments(file.path)) void showPreview(); }} />}
            {/* Only an older editor's: one that presents has no preview. */}
            {design && presents === false && <EditPreviewSwitch previewing={previewing} onEdit={edit} onPreview={() => void showPreview()} />}
            {/* Invisible, not removed, in a preview so the switch beside it doesn't jump. */}
            {design && canFullscreen() && (
              <button onClick={() => fullscreenDesignEditor(file.path)} className={cn(headerBtn, previewing && "invisible")}
                      disabled={previewing} aria-hidden={previewing || undefined} tabIndex={previewing ? -1 : undefined}
                      aria-label={t("fullScreen")} title={t("fullScreen")}>
                <svg className="size-4" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" d="M3.75 8.25v-4.5h4.5m7.5 0h4.5v4.5m0 7.5v4.5h-4.5m-7.5 0h-4.5v-4.5" />
                </svg>
              </button>
            )}
          </>
        )}
      </div>

      {several && (
        <PageTabs pages={pagesInfo!.pages} page={(previewing ? shownPage : undefined) ?? pagesInfo!.page} onPick={pickPage} />
      )}

      {/* Body */}
      <div ref={body} className="relative flex-1 overflow-hidden">
        {historyOpen && designHost && (
          <VersionHistory path={file.path} host={designHost} onClose={() => setHistoryOpen(false)} />
        )}
        {gone ? (
          // back where it was, it loads again here; anywhere else it opens in a tab of its own
          <FileGone file={file} check={checkFile} onClose={onClose}
                    onRestore={onRestoreFile && ((row) => void onRestoreFile(file.path, row).then((now) => { if (now === file.path) setBump((n) => n + 1); }))} />
        ) : liveMd ? (
          <div className="h-full" onKeyDownCapture={() => { touched.current = true; }} onPointerDownCapture={() => { touched.current = true; }}
               onPasteCapture={() => { touched.current = true; }} onDropCapture={() => { touched.current = true; }}>
            <Suspense fallback={<LoadingBar />}>
              <MdEditor key={edKey} value={content} onChange={onMdChange} floating resolveMedia={resolveMedia} upload={uploadMedia}
                        placeholder={file.writable ? t("instructionsPlaceholder") : t("mdPlaceholder")}
                        ask={onAsk && askLabel ? { label: askLabel, mark: askMark, onClick: () => { saveMd(); onAsk(); } } : undefined} />
            </Suspense>
          </div>
        ) : isHtml(fileKind(file)) && !isComposition(fileKind(file)) && content === "" && onAsk && askLabel ? (
          <EmptyPage agent={agentName ?? ""} askLabel={askLabel} askMark={askMark} onAsk={onAsk} />
        ) : editing ? (
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onEditorKey}
            placeholder={file.writable ? t("instructionsPlaceholder") : undefined}
            spellCheck={false}
            className="h-full w-full resize-none border-0 bg-background px-4 py-4 sm:px-6 font-mono text-[13px] leading-relaxed text-foreground focus:outline-none"
          />
        ) : file.writable && content === "" ? (
          <div className="flex h-full flex-col items-center justify-center gap-4 px-6">
            <p className="max-w-sm whitespace-pre-line text-sm leading-relaxed text-muted-foreground" dir="auto">{t("instructionsPlaceholder")}</p>
            <button onClick={startEdit} className="rounded-md bg-secondary px-3 py-1.5 text-xs font-medium text-foreground transition-colors hover:bg-secondary/80 cursor-pointer">
              {t("edit")}
            </button>
          </div>
        ) : (
          <>
            {/* Hidden, not unmounted, under a preview once it has been opened: it keeps its state and saves. */}
            {editorOn && <div className={previewing ? "invisible absolute inset-0" : "h-full"} inert={previewing} aria-hidden={previewing || undefined}>
              <CanvasHeaderSlot.Provider value={headerSlots}>
              <CanvasDoc file={file} content={content} error={error} readFile={readFile} openFile={openFile} resolveMedia={resolveMedia} writeFile={writeFile} listFolders={listFolders}
                         fetchConnector={fetchConnector}
                         appData={appData}
                         designEditorUrl={designEditorUrl} designHost={designHost} videoEditor={videoEditor} officeEditor={officeEditor} reloadFile={reloadFile} onReload={onReload}
                         onDownload={download} onShare={onShareFile ? () => setShareOpen(true) : undefined} onOpenFile={onOpenFile} />
              </CanvasHeaderSlot.Provider>
            </div>}
            {openingPicture && (
              <div className="pointer-events-none absolute inset-0 z-[1] flex items-center justify-center bg-background p-6" data-testid="design-opening">
                <img src={openingPicture} alt="" className="max-h-full max-w-full object-contain shadow-lg" />
                <div className="absolute inset-x-0 top-0"><LoadingBar /></div>
              </div>
            )}
            {showing === "getting" && createPortal(
              <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black text-sm text-white/70" data-testid="present-getting"
                   role="status" onClick={leavePresenting}>{t("presentGetting")}</div>, document.body)}
            {showing && showing !== "getting" && <PresentMode deck={showing.deck} start={showing.start} polls={polls} onClose={leavePresenting} />}
            {previewing && (() => {
              const pictures = preview ? parseDeck(preview) : null;
              return (
                <div className="absolute inset-0 bg-background" data-testid="design-preview">
                  {previewFailed || (preview != null && !pictures?.count && !((pictures?.pages?.length ?? 0) > 1)) ? <NoPreviewCard file={file} onDownload={download} />
                    : !pictures ? <LoadingBar />
                    // Picking a page moves the editor too; downloads live in the ⋮ menu.
                    : <DesignPages file={file} data={preview!} readFile={readFile} openFile={openFile} tabs={!several}
                                   onPage={(page) => { previewPage.current = page; setShownPage(page); showDesignPage(file.path, page); }}
                                   onReload={() => void loadPreview(previewPage.current)}
                                   onSlideOp={deckOp ? (op) => deckOp(file.path, op).then(() => undefined) : undefined} pollsFor={pollsFor} />}
                </div>
              );
            })()}
          </>
        )}
      </div>

      {/* Print-only copy for Export PDF (md). Lives at body level so the drawer's
          fixed/transform layout doesn't distort it; hidden except when printing. */}
      {md && content != null && createPortal(
        <div className="print-root">
          <div className="prose mx-auto max-w-[46rem] p-8">
            <TextPart text={content} resolveMedia={resolveMedia} />
          </div>
        </div>,
        document.body,
      )}

      {shareOpen && onShareFile && (
        <ShareDialog
          onClose={() => setShareOpen(false)}
          mode="file"
          subtitle={file.name}
          org={org}
          onShare={(audience) => onShareFile(file.path, audience)}
          path={`file/${file.path}`}
          links={shareLinks}
          anchor={menuAt.current}
        />
      )}
    </>
  );
}
