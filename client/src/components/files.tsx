import { useState, useEffect, useLayoutEffect, useCallback, useMemo, useRef } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { t, useLang, getLang } from "../lib/i18n";
import { LoadingBar } from "./loading-bar";
import { Icon, Spinner, type IconName } from "./icon";
import { ShareDialog } from "./share-dialog";
import { Face, FileDetails } from "./file-details";
import { FileTile } from "./parts/file-part";
import { isDesignEditor, isRenderable, saveBlob, shownName, tintTile, tintLabel, tileExt } from "./canvas-utils";
import { useToast } from "../lib/toast";
import { useEscape } from "../hooks/use-escape";
import type { FileHit, FilesPanelProps } from "./chat";

const MOVE_TYPE = "application/x-cycls-move";   // internal drag payload (vs OS file drops)

export const FolderIcon = ({ className = "size-5" }: { className?: string }) =>
  <Icon name="folder" className={className} strokeWidth={1.5} />;

const IMAGE_EXT = new Set(["jpg", "jpeg", "png", "gif", "webp", "svg", "bmp", "ico", "avif"]);
function isImage(name: string) {
  const ext = name.split(".").pop()?.toLowerCase() || "";
  return IMAGE_EXT.has(ext);
}

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDate(iso: string) {
  if (!iso) return "";   // empty folders have no meaningful date
  // As a file manager shows it, short enough for its column: today the time, else the day, with the year when it isn't
  // this one. In the UI's language.
  const d = new Date(iso), now = new Date();
  return d.toDateString() === now.toDateString() ? d.toLocaleTimeString(getLang(), { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString(getLang(), { month: "short", day: "numeric", ...(d.getFullYear() !== now.getFullYear() ? { year: "numeric" } : {}) });
}

// hint: its setting now, at the end; heading: the name over a set of choices; checked: whether this is the choice made
export type MenuItem = { label: string; icon?: IconName; hint?: string; danger?: boolean; divider?: boolean; heading?: boolean; checked?: boolean; onClick?: () => void };

// Dropdown menu (anchored under a trigger).
// Measured against its trigger and drawn in a portal: every pane it opens from clips its own overflow,
// which used to cut the menu off at the bottom of a list and — in Arabic, where `end-0` flips — hide the
// labels past the pane's edge. Fixed coordinates escape that, flipping above the trigger when the
// bottom is tight and staying inside the viewport on both sides.
// Under what opened it, its end lined up with the opener's (start: its start, for an opener on the left)
export function DropdownMenu({ items, onClose, align = "end" }: { items: MenuItem[]; onClose: () => void; align?: "start" | "end" }) {
  const here = useRef<HTMLSpanElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const [at, setAt] = useState<{ top: number; left: number } | null>(null);
  useEscape(onClose);

  useLayoutEffect(() => {
    const anchor = here.current?.previousElementSibling ?? here.current?.parentElement;
    if (!anchor || !menu.current) return;
    const a = anchor.getBoundingClientRect(), m = menu.current.getBoundingClientRect(), gap = 4;
    const below = a.bottom + gap;
    setAt({
      top: below + m.height > window.innerHeight - 8 ? Math.max(8, a.top - m.height - gap) : below,
      left: Math.min(Math.max(8, align === "start" ? a.left : a.right - m.width), window.innerWidth - m.width - 8),
    });
  }, []);

  return (
    <>
      <span ref={here} className="hidden" />
      {createPortal(
        <>
          <div className="fixed inset-0 z-40" onClick={onClose} />
          <div
            ref={menu}
            dir={getLang() === "ar" ? "rtl" : "ltr"}
            style={{ top: at?.top ?? 0, left: at?.left ?? 0, visibility: at ? undefined : "hidden" }}
            className="fixed z-50 min-w-[140px] rounded-lg border border-border bg-background shadow-lg py-1"
          >
            {items.map((item, i) => item.heading ? (
              <p key={i} className={`px-3 pb-1 pt-1.5 text-xs text-muted-foreground ${item.divider ? "mt-1 border-t border-border pt-2.5" : ""}`}>{item.label}</p>
            ) : (
              <button
                key={i}
                role={item.checked === undefined ? undefined : "menuitemradio"}
                aria-checked={item.checked}
                onClick={(e) => { e.stopPropagation(); item.onClick?.(); onClose(); }}
                className={`flex w-full items-center px-3 py-1.5 text-sm transition-colors cursor-pointer ${
                  item.divider ? "mt-1 border-t border-border pt-2" : ""
                } ${
                  item.danger ? "text-red-500 hover:bg-red-50 dark:hover:bg-red-950/20" : "text-foreground hover:bg-secondary/80"
                }`}
              >
                {item.icon && <Icon name={item.icon} className="me-2.5 size-4 shrink-0" strokeWidth={1.75} />}
                {item.label}
                {item.hint && <span className="ms-auto ps-6 text-muted-foreground">{item.hint}</span>}
                {item.checked && <span className="ms-auto ps-6"><Icon name="check" className="size-3.5" /></span>}
              </button>
            ))}
          </div>
        </>,
        document.body,
      )}
    </>
  );
}

// Context menu pinned at cursor coordinates (right-click).
export function ContextMenu({ x, y, items, onClose }: { x: number; y: number; items: MenuItem[]; onClose: () => void }) {
  useEscape(onClose);
  return (
    <>
      <div className="fixed inset-0 z-50" onClick={onClose} onContextMenu={(e) => { e.preventDefault(); onClose(); }} />
      <div
        className="fixed z-50 min-w-[160px] rounded-lg border border-border bg-background shadow-lg py-1"
        style={{ top: Math.min(y, window.innerHeight - 8 - items.length * 34), left: Math.min(x, window.innerWidth - 176) }}
      >
        {items.map((item) => (
          <button
            key={item.label}
            onClick={(e) => { e.stopPropagation(); item.onClick?.(); onClose(); }}
            className={`flex w-full items-center px-3 py-1.5 text-sm transition-colors cursor-pointer ${
              item.divider ? "mt-1 border-t border-border pt-2" : ""
            } ${
              item.danger ? "text-red-500 hover:bg-red-50 dark:hover:bg-red-950/20" : "text-foreground hover:bg-secondary/80"
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>
    </>
  );
}

// Destination picker for "Move to…" — touch-friendly (no drag needed).
function MoveDialog({ names, currentDir, listFolders, onMove, onClose }: {
  names: string[];
  currentDir: string;
  listFolders: () => Promise<{ name: string; path: string }[]>;
  onMove: (dest: string) => void;
  onClose: () => void;
}) {
  const [folders, setFolders] = useState<{ name: string; path: string }[] | null>(null);
  const [q, setQ] = useState("");
  useEffect(() => { listFolders().then(setFolders); }, [listFolders]);

  // Can't move into where they already are, into themselves, or a descendant.
  const moved = names.map((n) => (currentDir ? `${currentDir}/${n}` : n));
  const blocked = (dest: string) => dest === currentDir || moved.some((m) => dest === m || dest.startsWith(`${m}/`));
  const list = [{ name: "", path: "" }, ...(folders || [])]
    .filter((f) => !blocked(f.path) && f.path.toLowerCase().includes(q.toLowerCase()));

  return (
    <>
      <div className="fixed inset-0 z-[60] bg-black/30 backdrop-blur-[2px]" onClick={onClose} />
      <div className="fixed left-1/2 top-1/2 z-[60] flex max-h-[70vh] w-[calc(100%-2rem)] max-w-sm -translate-x-1/2 -translate-y-1/2 flex-col rounded-xl border border-border bg-background shadow-xl" dir="ltr">
        <div className="border-b border-border px-4 py-3 text-sm font-medium text-foreground">
          {t("moveTo")} <span className="text-muted-foreground">({names.length})</span>
        </div>
        <div className="border-b border-border p-2">
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder={t("sortName")}
            className="h-8 w-full rounded-md border border-border bg-background px-2 text-sm text-foreground focus:outline-none focus:ring-1 focus:ring-accent"
          />
        </div>
        <div className="flex-1 overflow-y-auto py-1">
          {folders === null ? (
            <LoadingBar />
          ) : list.length === 0 ? (
            <div className="px-4 py-6 text-center text-sm text-muted-foreground">—</div>
          ) : list.map((f) => (
            <button
              key={f.path || "/"}
              onClick={() => onMove(f.path)}
              className="flex w-full items-center gap-2 px-4 py-2 text-sm text-foreground hover:bg-secondary/80 cursor-pointer"
            >
              <FolderIcon className="size-4 text-muted-foreground shrink-0" />
              <span className="truncate">{f.path || t("workspace")}</span>
            </button>
          ))}
        </div>
      </div>
    </>
  );
}

// Rename / New folder inline dialog. Exported for reuse in ChatsPanel.
export function InlineInput({ initial, onSubmit, onCancel }: {
  initial: string;
  onSubmit: (value: string) => void;
  onCancel: () => void;
}) {
  const [value, setValue] = useState(initial);
  const ref = useRef<HTMLInputElement>(null);

  useEffect(() => {
    ref.current?.focus();
    ref.current?.select();
  }, []);

  return (
    <form
      onSubmit={(e) => { e.preventDefault(); if (value.trim()) onSubmit(value.trim()); }}
      className="flex items-center gap-2"
      onClick={(e) => e.stopPropagation()}
    >
      <input
        ref={ref}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Escape") { e.preventDefault(); onCancel(); } }}
        onBlur={onCancel}
        className="h-7 rounded-md border border-border bg-background px-2 text-sm text-foreground focus:outline-none focus:ring-1 focus:ring-accent w-48"
      />
      <button
        type="submit"
        className="text-xs text-muted-foreground hover:text-foreground transition-colors cursor-pointer shrink-0"
        onMouseDown={(e) => e.preventDefault()}
      >
        Save
      </button>
    </form>
  );
}

type SortKey = "name" | "size" | "modified" | "type";

const fileExt = (name: string) => (name.includes(".") ? name.split(".").pop()!.toLowerCase() : "");

const Dot = () => <span className="inline-block size-1.5 shrink-0 rounded-full bg-[#3171F6]" />;

export function Files({ entries, path, loading, onNavigate, onReload, onUpload, onUploadBatch, onMkdir, onRename, onDelete, onOpenFile, onShareFile, shareLinks, shared, onSharesChanged, onOpenInCanvas, onNewDesign, listFolders, fileInfo, onOpenChat, maxUpload, org, chatFiles, searchFiles, recentFiles }: FilesPanelProps) {
  useLang();
  const { error: toastError } = useToast();
  const [menuOpen, setMenuOpen] = useState<string | null>(null);
  const [ctx, setCtx] = useState<{ x: number; y: number; items: MenuItem[] } | null>(null);
  const [moveDialog, setMoveDialog] = useState<{ names: string[] } | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [creatingFolder, setCreatingFolder] = useState(false);
  const [shareDialog, setShareDialog] = useState<{ path: string; name: string; at?: DOMRect } | null>(null);   // at: what it opens beside
  const menuAt = useRef<DOMRect | undefined>(undefined);   // the row whose menu is open, or the point right-clicked
  const [details, setDetails] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);           // OS file drag → upload overlay
  const [dropDir, setDropDir] = useState<string | null>(null); // folder/crumb under an internal move
  const [uploading, setUploading] = useState<string[]>([]);
  const [thumbUrls, setThumbUrls] = useState<Record<string, string>>({});
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [anchor, setAnchor] = useState<string | null>(null);
  const [sortKey, setSortKey] = useState<SortKey>("name");
  const [sortAsc, setSortAsc] = useState(true);
  const [menu, setMenu] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);
  const dragCounter = useRef(0);

  const segments = path ? path.split("/") : [];
  const fullPath = useCallback((name: string) => (path ? `${path}/${name}` : name), [path]);
  // The open chat's files: a dot on each, and on each folder holding them, and those first; the filter shows them alone.
  const [onlyChat, setOnlyChat] = useState(false);
  const only = onlyChat && !!chatFiles?.length;
  const [sharedOnly, setSharedOnly] = useState(false);   // what you shared, from any folder
  // A search of the whole workspace, a moment after typing stops: the server reads Arabic as it is typed.
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<FileHit[] | null>(null);
  const searching = !!query.trim() && !!searchFiles;
  useEffect(() => {
    const q = query.trim();
    setHits(null);
    if (!q || !searchFiles) return;
    let live = true;
    const h = setTimeout(() => searchFiles(q, 100).then((r) => { if (live) setHits(r); }).catch(() => { if (live) setHits([]); }), 200);
    return () => { live = false; clearTimeout(h); };
  }, [query, searchFiles]);
  // Recent: the workspace's files last changed, as Drive's; read again each time it is chosen.
  const [recentOnly, setRecentOnly] = useState(false);
  const [recent, setRecent] = useState<FileHit[] | null>(null);
  useEffect(() => {
    if (!recentOnly || !recentFiles) return;
    setRecent(null);
    recentFiles(50).then(setRecent).catch(() => setRecent([]));
  }, [recentOnly, recentFiles]);
  // A flat list across the workspace in the folder's stead, each file with the folder it is in: a search, or Recent.
  const flat = searching ? hits : recentOnly ? recent : undefined;
  useEffect(() => { setSharedOnly(false); setRecentOnly(false); }, [path]);
  const mark = (p: string, name: string) => shared?.[p] && (
    <button onClick={(e) => { e.stopPropagation(); setShareDialog({ path: p, name, at: e.currentTarget.getBoundingClientRect() }); }} aria-label={t("share")}
            title={t(shared[p] === "public" ? "anyoneWithLink" : "anyoneInOrg")}
            className="flex size-6 shrink-0 items-center justify-center rounded-md text-[#3171F6] hover:bg-secondary cursor-pointer">
      <Icon name={shared[p] === "public" ? "globe" : "org"} className="size-3.5" />
    </button>
  );
  const fromChat = useMemo(() => {
    const paths = (chatFiles || []).map((f) => f.path);
    return (name: string, isDir: boolean) => {
      const ep = path ? `${path}/${name}` : name;
      return isDir ? paths.filter((p) => p.startsWith(`${ep}/`)).length : paths.includes(ep) ? 1 : 0;
    };
  }, [chatFiles, path]);

  // Reset transient state when the directory changes.
  useEffect(() => { setSelected(new Set()); setAnchor(null); setMenuOpen(null); }, [path]);

  // Resolve thumbnail URLs for image files
  useEffect(() => {
    const images = entries.filter((e) => e.type === "file" && isImage(e.name));
    if (!images.length) { setThumbUrls({}); return; }
    const fp = (name: string) => (path ? `${path}/${name}` : name);
    Promise.all(images.map((e) => onOpenFile(fp(e.name)).then((url) => [e.name, url] as const)))
      .then((pairs) => setThumbUrls(Object.fromEntries(pairs)));
  }, [entries, path, onOpenFile]);

  const navigate = useCallback((dir: string) => {
    setMenuOpen(null);
    setRenaming(null);
    setCreatingFolder(false);
    onNavigate(dir);
  }, [onNavigate]);

  const handleUpload = useCallback(async (files: FileList | File[], dir = path) => {
    const maxMb = maxUpload ?? 512;
    const all = Array.from(files);
    const list = all.filter((f) => f.size <= maxMb * 1024 * 1024);
    const skipped = all.length - list.length;
    if (skipped) toastError(`${skipped === 1 ? "File" : `${skipped} files`} over the ${maxMb} MB limit ${skipped === 1 ? "was" : "were"} skipped.`);
    if (!list.length) return;
    // Folder uploads carry webkitRelativePath (e.g. "folder/sub/a.txt"); preserve
    // the structure by uploading each file into its sub-directory.
    const relOf = (f: File) => (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name;
    const names = list.map(relOf);
    setUploading((prev) => [...prev, ...names]);
    const uploadOne = async (f: File) => {
      const rel = relOf(f);
      const sub = rel.includes("/") ? rel.slice(0, rel.lastIndexOf("/")) : "";
      try { await onUpload([dir, sub].filter(Boolean).join("/"), f); } catch {}
    };
    // Zip small files into ≤64MB batches — one request instead of hundreds; big files go individually.
    const SMALL = 8 * 1024 * 1024, GROUP = 64 * 1024 * 1024;
    const small = list.filter((f) => f.size <= SMALL);
    const rest = onUploadBatch && small.length > 1 ? list.filter((f) => f.size > SMALL) : list;
    if (onUploadBatch && small.length > 1) {
      const groups: File[][] = [[]];
      let size = 0;
      for (const f of small) {
        if (size + f.size > GROUP && groups[groups.length - 1].length) { groups.push([]); size = 0; }
        groups[groups.length - 1].push(f); size += f.size;
      }
      for (const g of groups) {
        try { await onUploadBatch(dir, g.map((f) => ({ rel: relOf(f), file: f }))); } catch {}
      }
    }
    // Cap concurrency so a large folder doesn't fan out into hundreds of requests.
    let i = 0;
    await Promise.all(Array.from({ length: Math.min(4, rest.length) }, async () => {
      while (i < rest.length) await uploadOne(rest[i++]);
    }));
    setUploading((prev) => prev.filter((n) => !names.includes(n)));
    onReload(path);
  }, [path, onUpload, onUploadBatch, onReload, maxUpload, toastError]);

  // Move selected entries (or a single one) into destDir.
  const moveInto = useCallback(async (names: string[], destDir: string) => {
    const moves = names.filter((n) => {
      const src = path ? `${path}/${n}` : n;
      const dest = destDir ? `${destDir}/${n}` : n;
      return src !== dest && src !== destDir;   // skip no-op and folder-into-itself
    });
    if (!moves.length) return;
    for (const n of moves) {
      try { await onRename(path ? `${path}/${n}` : n, destDir ? `${destDir}/${n}` : n); } catch {}
    }
    setSelected(new Set());
    onReload(path);
  }, [path, onRename, onReload]);

  // ---- selection ----
  const sorted = [...entries].sort((a, b) => {
    if (a.type !== b.type) return a.type === "directory" ? -1 : 1;   // folders first
    const ma = fromChat(a.name, a.type === "directory") > 0, mb = fromChat(b.name, b.type === "directory") > 0;
    if (ma !== mb) return ma ? -1 : 1;   // then the open chat's
    let cmp = 0;
    if (sortKey === "name") cmp = a.name.localeCompare(b.name);
    else if (sortKey === "size") cmp = a.size - b.size;
    else if (sortKey === "type") cmp = fileExt(a.name).localeCompare(fileExt(b.name)) || a.name.localeCompare(b.name);
    else cmp = (a.modified ? new Date(a.modified).getTime() : 0) - (b.modified ? new Date(b.modified).getTime() : 0);
    return sortAsc ? cmp : -cmp;
  });

  const selectRow = (e: React.MouseEvent, name: string) => {
    if (e.metaKey || e.ctrlKey) {
      setSelected((p) => { const n = new Set(p); n.has(name) ? n.delete(name) : n.add(name); return n; });
      setAnchor(name);
    } else if (e.shiftKey && anchor) {
      const names = sorted.map((s) => s.name);
      const i1 = names.indexOf(anchor), i2 = names.indexOf(name);
      if (i1 >= 0 && i2 >= 0) {
        const [lo, hi] = [Math.min(i1, i2), Math.max(i1, i2)];
        setSelected(new Set(names.slice(lo, hi + 1)));
      }
    } else {
      setSelected(new Set([name]));
      setAnchor(name);
    }
  };

  const toggleSelect = (name: string) => {
    setSelected((p) => { const n = new Set(p); n.has(name) ? n.delete(name) : n.add(name); return n; });
    setAnchor(name);
  };

  const open = (name: string, isDir: boolean, kind?: string, ep = fullPath(name)) => {
    if (isDir) return navigate(ep);
    if (isRenderable(name, kind) && onOpenInCanvas) return onOpenInCanvas(ep, name);
    onOpenFile(`${ep}?download=1`).then((url) => saveBlob(url, name));
  };

  const deleteNames = useCallback(async (names: string[]) => {
    for (const n of names) { try { await onDelete(fullPath(n)); } catch {} }
    setSelected(new Set());
    onReload(path);
  }, [fullPath, onDelete, onReload, path]);

  // Delete / Escape on the selection (ignore while typing in an input, and while the panel is hidden: it stays as it was).
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!selected.size) return;
    const onKey = (e: KeyboardEvent) => {
      const tag = (document.activeElement?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || root.current?.closest("[inert]")) return;
      if (e.key === "Escape") { e.preventDefault(); setSelected(new Set()); }   // the key is used: the pane stays
      else if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); deleteNames([...selected]); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selected, deleteNames]);

  // Per-row menu (⋯ and right-click): a Select toggle + single-row actions.
  // Bulk actions live in the selection bar. The Select item is the phone-
  // friendly way to multi-select (no modifier keys needed).
  const itemsFor = (name: string, isDir: boolean): MenuItem[] => {
    const ep = fullPath(name);
    return [
      { label: selected.has(name) ? t("deselect") : t("select"), onClick: () => toggleSelect(name) },
      { label: t("download"), onClick: () => onOpenFile(`${ep}?download=1`).then((u) => saveBlob(u, isDir ? `${name}.zip` : name)) },
      ...(!isDir && onShareFile ? [{ label: t("share"), onClick: () => setShareDialog({ path: ep, name, at: menuAt.current }) }] : []),
      { label: t("fileDetails"), onClick: () => setDetails(name) },
      { label: t("moveTo"), onClick: () => setMoveDialog({ names: selected.has(name) ? [...selected] : [name] }) },
      { label: t("rename"), onClick: () => setRenaming(name) },
      { label: t("delete"), danger: true, onClick: () => deleteNames([name]) },
    ];
  };

  // Download a file (or a folder as <name>.zip).
  const downloadEntry = (name: string, isDir: boolean) =>
    onOpenFile(`${fullPath(name)}?download=1`).then((u) => saveBlob(u, isDir ? `${name}.zip` : name)).catch(() => {});

  // ---- OS file drag (upload) on the whole panel ----
  const isFileDrag = (e: React.DragEvent) => e.dataTransfer.types.includes("Files");
  const isMoveDrag = (e: React.DragEvent) => e.dataTransfer.types.includes(MOVE_TYPE);

  return (
    <div
      ref={root}
      className="flex flex-1 min-h-0 flex-col"
      onDragEnter={(e) => { if (!isFileDrag(e)) return; e.preventDefault(); dragCounter.current++; setDragging(true); }}
      onDragOver={(e) => { if (isFileDrag(e)) e.preventDefault(); }}
      onDragLeave={(e) => { if (!isFileDrag(e)) return; e.preventDefault(); dragCounter.current--; if (dragCounter.current <= 0) { dragCounter.current = 0; setDragging(false); } }}
      onDrop={(e) => { if (!isFileDrag(e)) return; e.preventDefault(); dragCounter.current = 0; setDragging(false); if (e.dataTransfer.files.length) handleUpload(e.dataTransfer.files); }}
    >
      <input
        ref={fileInputRef}
        type="file"
        multiple
        className="hidden"
        onChange={(e) => { if (e.target.files?.length) { handleUpload(e.target.files); e.target.value = ""; } }}
      />
      <input
        ref={folderInputRef}
        type="file"
        multiple
        className="hidden"
        {...({ webkitdirectory: "", directory: "" } as Record<string, string>)}
        onChange={(e) => { if (e.target.files?.length) { handleUpload(e.target.files); e.target.value = ""; } }}
      />

      {/* Toolbar */}
      <div className="flex h-12 shrink-0 items-center justify-between border-b border-border px-4 sm:px-6">
        {/* Breadcrumb — crumbs are move drop-targets */}
        <nav className="flex items-center gap-1 text-sm min-w-0 overflow-hidden">
          <button
            onClick={() => { setSharedOnly(false); navigate(""); }}
            onDragOver={(e) => { if (isMoveDrag(e)) { e.preventDefault(); setDropDir(""); } }}
            onDragLeave={() => setDropDir((d) => (d === "" ? null : d))}
            onDrop={(e) => { if (!isMoveDrag(e)) return; e.preventDefault(); setDropDir(null); moveInto(JSON.parse(e.dataTransfer.getData(MOVE_TYPE)), ""); }}
            className={`shrink-0 rounded px-1 transition-colors cursor-pointer ${dropDir === "" ? "bg-accent/20 text-foreground" : path ? "text-muted-foreground hover:text-foreground" : "text-foreground font-medium"}`}
          >
            {t("workspace")}
          </button>
          {sharedOnly && (
            <span className="flex min-w-0 items-center gap-1">
              <span className="text-muted-foreground/40 shrink-0">/</span>
              <span className="flex items-center gap-1.5 truncate px-1 font-medium text-foreground"><Icon name="link" className="size-3.5 shrink-0 text-[#3171F6]" />{t("sharedFilter")}</span>
            </span>
          )}
          {!sharedOnly && segments.map((seg, i) => {
            const segPath = segments.slice(0, i + 1).join("/");
            const isLast = i === segments.length - 1;
            return (
              <span key={segPath} className="flex items-center gap-1 min-w-0">
                <span className="text-muted-foreground/40 shrink-0">/</span>
                <button
                  onClick={() => navigate(segPath)}
                  onDragOver={(e) => { if (isMoveDrag(e)) { e.preventDefault(); setDropDir(segPath); } }}
                  onDragLeave={() => setDropDir((d) => (d === segPath ? null : d))}
                  onDrop={(e) => { if (!isMoveDrag(e)) return; e.preventDefault(); setDropDir(null); moveInto(JSON.parse(e.dataTransfer.getData(MOVE_TYPE)), segPath); }}
                  className={`truncate rounded px-1 transition-colors cursor-pointer ${dropDir === segPath ? "bg-accent/20 text-foreground" : isLast ? "text-foreground font-medium" : "text-muted-foreground hover:text-foreground"}`}
                >
                  {seg}
                </button>
              </span>
            );
          })}
        </nav>

        {/* Actions — the search, refresh stays on the bar; the rest collapse into one menu */}
        <div className="flex items-center gap-1 shrink-0 ml-2">
          {searchFiles && (
            <label className="flex h-8 w-36 items-center gap-1.5 rounded-lg bg-secondary/60 px-2 text-xs text-muted-foreground transition-[width] focus-within:w-52 focus-within:bg-secondary">
              <Icon name="search" className="size-3.5 shrink-0" />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("searchFilesPlaceholder")} dir="auto"
                     onKeyDown={(e) => { if (e.key === "Escape" && query) { e.stopPropagation(); setQuery(""); } }}
                     className="min-w-0 flex-1 bg-transparent text-foreground outline-none placeholder:text-muted-foreground" />
              {query && (
                <button type="button" onClick={() => setQuery("")} aria-label={t("close")} className="shrink-0 cursor-pointer hover:text-foreground">
                  <Icon name="x" className="size-3" />
                </button>
              )}
            </label>
          )}
          <button
            onClick={() => onReload(path)}
            className="flex size-8 items-center justify-center rounded-lg text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
            aria-label={t("refresh")} title={t("refresh")}
          >
            <svg className="size-4" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" d="M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0l3.181 3.183a8.25 8.25 0 0013.803-3.7M4.031 9.865a8.25 8.25 0 0113.803-3.7l3.181 3.182" />
            </svg>
          </button>
          <div className="relative">
            <button
              onClick={() => setMenu((o) => !o)}
              className="flex size-8 items-center justify-center rounded-lg text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
              aria-label={t("more")} title={t("more")}
            >
              <svg className="size-4" viewBox="0 0 24 24" fill="currentColor">
                <circle cx="12" cy="5" r="1.5" /><circle cx="12" cy="12" r="1.5" /><circle cx="12" cy="19" r="1.5" />
              </svg>
            </button>
            {menu && (
              <DropdownMenu
                onClose={() => setMenu(false)}
                items={[
                  ...(onNewDesign ? [{ label: t("newDesign"), onClick: onNewDesign }] : []),
                  { label: t("newFolder"),    onClick: () => setCreatingFolder(true) },
                  { label: t("uploadFile"),   onClick: () => fileInputRef.current?.click() },
                  { label: t("uploadFolder"), onClick: () => folderInputRef.current?.click() },
                  // Sort options keep their ↑/↓ marker; divider separates them from the actions.
                  ...([["name", t("sortName")], ["type", t("sortType")], ["modified", t("sortDate")], ["size", t("sortSize")]] as [SortKey, string][]).map(([k, label], i) => ({
                    label: `${sortKey === k ? (sortAsc ? "↑ " : "↓ ") : ""}${label}`,
                    divider: i === 0,
                    onClick: () => { if (sortKey === k) setSortAsc((v) => !v); else { setSortKey(k); setSortAsc(true); } },
                  })),
                ]}
              />
            )}
          </div>
        </div>
      </div>

      {/* The filters, as the phone app has them: one at a time, the row there once there is more than All */}
      {(!!recentFiles || !!chatFiles?.length || !!Object.keys(shared || {}).length) && !searching && (
        <div className="flex shrink-0 flex-wrap gap-1 border-b border-border px-4 py-2 sm:px-6">
          {([["all", t("all")], ...(recentFiles ? [["recent", t("recent")]] : []),
             ...(chatFiles?.length ? [["chat", `${t("fromThisChat")} · ${chatFiles.length}`]] : []),
             ...(Object.keys(shared || {}).length ? [["shared", t("sharedFilter")]] : [])] as [string, string][]).map(([k, label]) => {
            const on = k === (recentOnly ? "recent" : only ? "chat" : sharedOnly ? "shared" : "all");
            return (
              <button key={k} onClick={() => { setRecentOnly(k === "recent"); setOnlyChat(k === "chat"); setSharedOnly(k === "shared"); }} aria-pressed={on}
                      className={`h-7 cursor-pointer rounded-full px-3 text-xs transition-colors ${on ? "bg-secondary font-medium text-foreground" : "text-muted-foreground hover:text-foreground"}`}>
                {label}
              </button>
            );
          })}
        </div>
      )}

      {/* Selection bar */}
      {selected.size > 0 && (
        <div className="flex items-center gap-3 border-b border-border bg-secondary/30 px-4 py-1.5 sm:px-6 text-xs">
          <span className="text-foreground font-medium">{selected.size} {t("selected")}</span>
          <div className="flex-1" />
          <button
            onClick={() => [...selected].forEach((n) => { const e = entries.find((x) => x.name === n); if (e) downloadEntry(n, e.type === "directory"); })}
            className="text-muted-foreground hover:text-foreground cursor-pointer"
          >
            {t("download")}
          </button>
          <button onClick={() => setMoveDialog({ names: [...selected] })} className="text-muted-foreground hover:text-foreground cursor-pointer">{t("moveTo")}</button>
          <button onClick={() => deleteNames([...selected])} className="text-red-500 hover:underline cursor-pointer">{t("delete")}</button>
          <button onClick={() => setSelected(new Set())} className="text-muted-foreground hover:text-foreground cursor-pointer">✕</button>
        </div>
      )}

      {/* Content */}
      <div className="flex-1 min-h-0 overflow-y-auto relative pb-20">
        {/* OS-file drag overlay */}
        <AnimatePresence>
          {dragging && (
            <motion.div
              initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.15 }}
              className="absolute inset-0 z-30 flex items-center justify-center bg-background/80 border-2 border-dashed border-accent/40 rounded-lg m-2"
            >
              <div className="text-center">
                <Icon name="upload" className="size-8 mx-auto mb-2 text-muted-foreground" strokeWidth={1.5} />
                <p className="text-sm text-muted-foreground">Drop files to upload</p>
              </div>
            </motion.div>
          )}
        </AnimatePresence>

        <LoadingBar active={loading && entries.length > 0} />

        {loading && entries.length === 0 ? (
          <LoadingBar />
        ) : (
          // Columns follow the pane's width, not the window's. A header the rows line up under, each cell the width of
          // its column on every row, as a file manager has them; clicked, a column sorts (the newest and largest first).
          <div className="@container divide-y divide-border">
            {!only && !sharedOnly && (
              <div className="sticky top-0 z-10 flex items-center gap-3 bg-background px-4 py-1.5 text-[11px] font-medium text-muted-foreground sm:px-6">
                <span className="w-8 shrink-0" />
                {([["name", t("sortName"), "min-w-0 flex-1 text-start"], ["modified", t("sortDate"), "hidden w-28 shrink-0 text-start @lg:block"],
                   ["size", t("sortSize"), "hidden w-16 shrink-0 text-end @lg:block"]] as [SortKey, string, string][]).map(([k, label, cls]) => (
                  flat !== undefined ? <span key={k} className={cls}>{label}</span> : (
                    <button key={k} onClick={() => { if (sortKey === k) setSortAsc((v) => !v); else { setSortKey(k); setSortAsc(k === "name"); } }}
                            className={`cursor-pointer truncate transition-colors hover:text-foreground ${sortKey === k ? "text-foreground" : ""} ${cls}`}>
                      {label}{sortKey === k ? (sortAsc ? " ↑" : " ↓") : ""}
                    </button>
                  )))}
                <span className="w-12 shrink-0" />
              </div>
            )}
            {flat !== undefined && (flat === null ? <LoadingBar /> : !flat.length ? (
              <p className="px-6 py-6 text-sm text-muted-foreground">{t(searching ? "noResults" : "noFiles")}</p>
            ) : flat.map((h) => {
              const dir = h.path.slice(0, h.path.length - h.name.length).replace(/\/$/, "");
              return (
                <div key={h.path} onClick={() => open(h.name, false, h.kind, h.path)}
                     className="flex cursor-pointer items-center gap-3 px-4 py-2.5 transition-colors hover:bg-secondary/50 sm:px-6">
                  <FileTile name={h.name} className="size-8" />
                  <div className="min-w-0 flex-1">
                    <span dir="auto" className="block truncate text-sm text-foreground" title={h.path}>{shownName(h.name)}</span>
                    <span dir="auto" className="block truncate text-xs text-muted-foreground">{dir || t("workspace")}</span>
                  </div>
                  <span className="hidden w-28 shrink-0 truncate whitespace-nowrap text-xs text-muted-foreground @lg:block">{h.modified ? formatDate(h.modified) : ""}</span>
                  <span className="hidden w-16 shrink-0 whitespace-nowrap text-end text-xs tabular-nums text-muted-foreground @lg:block">{h.size != null ? formatSize(h.size) : ""}</span>
                  <span className="w-12 shrink-0" />
                </div>
              );
            }))}
            {flat === undefined && <>
            {/* Back row — move drop-target */}
            {path && (
              <button
                onClick={() => navigate(segments.slice(0, -1).join("/"))}
                onDragOver={(e) => { if (isMoveDrag(e)) { e.preventDefault(); setDropDir("//up"); } }}
                onDragLeave={() => setDropDir((d) => (d === "//up" ? null : d))}
                onDrop={(e) => { if (!isMoveDrag(e)) return; e.preventDefault(); setDropDir(null); moveInto(JSON.parse(e.dataTransfer.getData(MOVE_TYPE)), segments.slice(0, -1).join("/")); }}
                className={`flex w-full items-center gap-3 px-4 py-2.5 sm:px-6 text-sm text-muted-foreground transition-colors cursor-pointer ${dropDir === "//up" ? "bg-accent/20" : "hover:bg-secondary/50"}`}
              >
                <span className="flex size-8 shrink-0 items-center justify-center"><Icon name="chevron-left" className="size-4" /></span>
                <span>..</span>
              </button>
            )}

            {/* New folder input */}
            {creatingFolder && (
              <div className="flex items-center gap-3 px-4 py-2.5 sm:px-6">
                <span className="flex size-8 shrink-0 items-center justify-center"><FolderIcon className="size-5 text-muted-foreground" /></span>
                <InlineInput
                  initial=""
                  onSubmit={async (name) => { setCreatingFolder(false); await onMkdir(path, name); onReload(path); }}
                  onCancel={() => setCreatingFolder(false)}
                />
              </div>
            )}

            {/* Uploading indicators */}
            {uploading.map((name) => (
              <div key={name} className="flex items-center gap-3 px-4 py-2.5 sm:px-6 opacity-50">
                <div className="bg-secondary flex size-8 shrink-0 items-center justify-center rounded-lg" style={tintTile(name)}>
                  <span className="text-[10px] font-medium text-muted-foreground uppercase" style={tintLabel(name)}>{tileExt(name)}</span>
                </div>
                <span className="text-sm text-foreground truncate flex-1">{name}</span>
                <Spinner className="size-4 text-muted-foreground shrink-0" />
              </div>
            ))}

            {/* The open chat's files alone, newest first, each with the folder it is in */}
            {only && chatFiles!.map((f) => {
              const name = f.path.split("/").pop()!, dir = f.path.slice(0, f.path.length - name.length);
              return (
                <div key={f.path} onClick={() => open(name, false, undefined, f.path)}
                     className="flex items-center gap-3 px-4 py-2.5 sm:px-6 transition-colors cursor-pointer hover:bg-secondary/50">
                  <FileTile name={name} className="size-8" />
                  <div className="min-w-0 flex-1">
                    <span className="block truncate text-sm text-foreground" title={f.path}>{shownName(name)}</span>
                    <span className="block truncate text-xs text-muted-foreground">{[dir || t("workspace"), formatDate(f.at)].join(" · ")}</span>
                  </div>
                  <Face c={f} />
                </div>
              );
            })}

            {/* What you shared, from any folder, each with the folder it is in and who can open it */}
            {sharedOnly && !only && Object.entries(shared || {}).map(([p]) => {
              const name = p.split("/").pop()!, dir = p.slice(0, p.length - name.length);
              return (
                <div key={p} onClick={() => open(name, false, undefined, p)}
                     className="flex items-center gap-3 px-4 py-2.5 sm:px-6 transition-colors cursor-pointer hover:bg-secondary/50">
                  <FileTile name={name} className="size-8" />
                  <div className="min-w-0 flex-1">
                    <span className="block truncate text-sm text-foreground" title={p}>{shownName(name)}</span>
                    <span className="block truncate text-xs text-muted-foreground">{dir || t("workspace")}</span>
                  </div>
                  {mark(p, name)}
                </div>
              );
            })}
            {sharedOnly && !only && !Object.keys(shared || {}).length && <p className="px-6 py-4 text-sm text-muted-foreground">{t("noShares")}</p>}

            {/* File list */}
            {!only && !sharedOnly && sorted.map((entry) => {
              const entryPath = fullPath(entry.name);
              const isDir = entry.type === "directory";
              const isSel = selected.has(entry.name);
              const isDropTarget = isDir && dropDir === entryPath;

              return (
                <div
                  key={entry.name}
                  draggable={renaming !== entry.name}
                  onDragStart={(e) => {
                    const names = isSel ? [...selected] : [entry.name];
                    if (!isSel) { setSelected(new Set([entry.name])); }
                    e.dataTransfer.setData(MOVE_TYPE, JSON.stringify(names));
                    e.dataTransfer.effectAllowed = "move";
                  }}
                  // Folders accept moves and OS-file drops.
                  onDragOver={isDir ? (e) => { if (isMoveDrag(e) || isFileDrag(e)) { e.preventDefault(); e.stopPropagation(); setDropDir(entryPath); } } : undefined}
                  onDragLeave={isDir ? () => setDropDir((d) => (d === entryPath ? null : d)) : undefined}
                  onDrop={isDir ? (e) => {
                    if (isMoveDrag(e)) { e.preventDefault(); e.stopPropagation(); setDropDir(null); moveInto(JSON.parse(e.dataTransfer.getData(MOVE_TYPE)), entryPath); }
                    else if (isFileDrag(e) && e.dataTransfer.files.length) { e.preventDefault(); e.stopPropagation(); setDropDir(null); setDragging(false); dragCounter.current = 0; handleUpload(e.dataTransfer.files, entryPath); }
                  } : undefined}
                  onClick={(e) => {
                    if (renaming) return;
                    // Modifier-click always selects (desktop). Once a selection
                    // exists we're in "select mode" → a tap toggles instead of
                    // opening. With nothing selected, a plain tap opens (the only
                    // thing that works well on touch).
                    if (e.metaKey || e.ctrlKey || e.shiftKey) selectRow(e, entry.name);
                    else if (selected.size > 0) toggleSelect(entry.name);
                    else open(entry.name, isDir, entry.kind);
                  }}
                  onContextMenu={(e) => {
                    e.preventDefault();
                    menuAt.current = new DOMRect(e.clientX, e.clientY, 0, 0);
                    setCtx({ x: e.clientX, y: e.clientY, items: itemsFor(entry.name, isDir) });
                  }}
                  className={`group relative flex items-center gap-3 px-4 py-2.5 sm:px-6 transition-colors cursor-pointer ${
                    isDropTarget ? "bg-accent/20 ring-1 ring-accent/40 ring-inset" : isSel ? "bg-secondary" : "hover:bg-secondary/50"
                  }`}
                >
                  {isDir ? (
                    <span className="flex size-8 shrink-0 items-center justify-center"><FolderIcon className="size-5 text-muted-foreground" /></span>
                  ) : thumbUrls[entry.name] ? (
                    <img src={thumbUrls[entry.name]} alt={entry.name} className="size-8 rounded object-cover shrink-0" draggable={false} />
                  ) : (
                    <FileTile name={entry.name} className="size-8" />
                  )}

                  <div className="flex-1 min-w-0">
                    {renaming === entry.name ? (
                      <InlineInput
                        initial={shownName(entry.name)}
                        onSubmit={async (typed) => {
                          setRenaming(null);
                          // A design keeps its .fig: the person names it, not its extension.
                          const newName = isDesignEditor(entry.name) && !isDesignEditor(typed) ? `${typed}.fig` : typed;
                          if (newName === entry.name) return;
                          // Reload either way: a rename that failed part-way has still changed the folder.
                          try { await onRename(entryPath, fullPath(newName)); } catch { /* the toast said why */ }
                          onReload(path);
                        }}
                        onCancel={() => setRenaming(null)}
                      />
                    ) : (
                      <>
                        <span className="flex items-center gap-1.5 text-sm text-foreground select-none" title={shownName(entry.name)}>
                          {fromChat(entry.name, isDir) > 0 && <Dot />}<span className="truncate">{shownName(entry.name)}</span>{!isDir && mark(entryPath, entry.name)}
                        </span>
                        {isDir && fromChat(entry.name, true) > 0 && (
                          <span className="block truncate text-xs text-[#3171F6] select-none">{t("fromThisChatCount").replace("{n}", String(fromChat(entry.name, true)))}</span>
                        )}
                        {/* Too narrow for their columns: the size and date under the name */}
                        <span className="@lg:hidden block truncate text-xs text-muted-foreground select-none">
                          {[isDir ? "" : formatSize(entry.size), formatDate(entry.modified)].filter(Boolean).join(" · ")}
                        </span>
                      </>
                    )}
                  </div>

                  {/* Modified, then size: a folder's size a dash, so every row has both cells and they line up */}
                  <span className="hidden w-28 shrink-0 truncate whitespace-nowrap text-xs text-muted-foreground @lg:block">{formatDate(entry.modified)}</span>
                  <span className="hidden w-16 shrink-0 whitespace-nowrap text-end text-xs tabular-nums text-muted-foreground @lg:block">{isDir ? "—" : formatSize(entry.size)}</span>
                  {/* Who changed it last */}
                  <span className="flex w-5 shrink-0 justify-end">
                    {entry.edited && (
                      <button type="button" onClick={(e) => { e.stopPropagation(); setDetails(entry.name); }}
                              aria-label={t("fileDetails")} className="flex cursor-pointer rounded-full transition-opacity hover:opacity-80">
                        <Face c={entry.edited} />
                      </button>
                    )}
                  </span>

                  {/* More menu */}
                  <div className="relative shrink-0">
                    <button
                      onClick={(e) => { e.stopPropagation(); menuAt.current = e.currentTarget.closest("[draggable]")?.getBoundingClientRect(); setMenuOpen(menuOpen === entry.name ? null : entry.name); }}
                      className="flex size-7 items-center justify-center rounded-md text-muted-foreground [@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover:opacity-100 focus-visible:opacity-100 hover:text-foreground hover:bg-secondary transition-all cursor-pointer"
                      aria-label="Actions"
                    >
                      <svg className="size-4" fill="currentColor" viewBox="0 0 24 24">
                        <circle cx="12" cy="5" r="1.5" /><circle cx="12" cy="12" r="1.5" /><circle cx="12" cy="19" r="1.5" />
                      </svg>
                    </button>
                    {menuOpen === entry.name && (
                      <DropdownMenu onClose={() => setMenuOpen(null)} items={itemsFor(entry.name, isDir)} />
                    )}
                  </div>
                </div>
              );
            })}

            {/* Empty state */}
            {sorted.length === 0 && !creatingFolder && uploading.length === 0 && (
              <div className="flex flex-col items-center justify-center py-20 text-muted-foreground">
                <FolderIcon className="size-10 mb-3 opacity-30" />
                <p className="text-sm">{t("noFiles")}</p>
                <p className="text-xs mt-1">{t("noFilesSub")}</p>
              </div>
            )}
            </>}
          </div>
        )}
      </div>

      {ctx && <ContextMenu x={ctx.x} y={ctx.y} items={ctx.items} onClose={() => setCtx(null)} />}

      {(() => {
        const e = details && entries.find((x) => x.name === details);
        return e && <FileDetails entry={e} path={fullPath(e.name)} size={e.type === "directory" ? "—" : formatSize(e.size)}
                                 onClose={() => setDetails(null)} onNavigate={navigate} onOpenChat={onOpenChat} fileInfo={fileInfo} />;
      })()}

      {moveDialog && (
        <MoveDialog
          names={moveDialog.names}
          currentDir={path}
          listFolders={listFolders}
          onMove={(dest) => { moveInto(moveDialog.names, dest); setMoveDialog(null); }}
          onClose={() => setMoveDialog(null)}
        />
      )}

      {shareDialog && onShareFile && (
        <ShareDialog
          onClose={() => { setShareDialog(null); onSharesChanged?.(); }}
          mode="file"
          subtitle={shareDialog.name}
          org={org}
          onShare={(audience) => onShareFile(shareDialog.path, audience)}
          path={`file/${shareDialog.path}`}
          anchor={shareDialog.at}
          links={shareLinks}
        />
      )}
    </div>
  );
}
