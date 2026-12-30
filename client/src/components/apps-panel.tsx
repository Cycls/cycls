import { useRef, useState, type ReactNode } from "react";
import { AppTile } from "./app-icon";
import { LoadingBar } from "./loading-bar";
import { ContextMenu, InlineInput } from "./files";
import { EmojiPicker } from "./emoji-picker";
import { Icon } from "./icon";
import { GlowStar } from "./cycls-star";
import { Popover } from "./popover";
import { getLang, t } from "../lib/i18n";
import type { AppInfo } from "../hooks/use-apps";

export function AppsPanel({ apps, loading, agent, onNew, onOpen, onShare, onRename, onSetIcon, onUploadIcon, onDelete, gallery, mark }: {
  apps: AppInfo[];
  agent: string;
  mark?: ReactNode;   // the agent's own mark beside its name
  onNew: (prompt?: string) => void;   // the agent builds it: a new chat, the request in its composer
  loading: boolean;
  onOpen: (app: AppInfo) => void;
  onShare?: (app: AppInfo) => void;
  onRename?: (app: AppInfo, name: string) => void;
  onSetIcon?: (app: AppInfo, icon: string) => void;
  onUploadIcon?: (app: AppInfo, file: File) => void;
  onDelete?: (app: AppInfo) => void;   // admins only — the server enforces it too
  gallery?: ReactNode;   // ready-made apps (apps-store.tsx): from New app, and the page itself while the workspace has none
}) {
  const [menu, setMenu] = useState<{ x: number; y: number; app: AppInfo } | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [iconFor, setIconFor] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const uploadFor = useRef<AppInfo | null>(null);
  const [browsing, setBrowsing] = useState(false);
  const [newAt, setNewAt] = useState<DOMRect | null>(null);
  if (loading) return <LoadingBar />;
  const inGallery = !!gallery && (browsing || !apps.length);
  // New app: the gallery or the agent; with no gallery, straight to the agent
  const newApp = (e: React.MouseEvent<HTMLElement>) => (gallery ? setNewAt(e.currentTarget.getBoundingClientRect()) : onNew());
  const itemsFor = (app: AppInfo) => [
    ...(onShare ? [{ label: t("share"), onClick: () => onShare(app) }] : []),
    ...(onRename ? [{ label: t("rename"), onClick: () => setRenaming(app.slug) }] : []),
    ...(onSetIcon ? [{ label: t("changeIcon"), onClick: () => setIconFor(app.slug) }] : []),
    ...(onUploadIcon ? [{ label: t("uploadIcon"), onClick: () => { uploadFor.current = app; fileInput.current?.click(); } }] : []),
    ...(onDelete ? [{ label: t("delete"), danger: true, divider: true,
                      onClick: () => { if (confirm(t("deleteAppConfirm").replace("{name}", app.name))) onDelete(app); } }] : []),
  ];

  return (
    <div className="flex flex-1 min-h-0 flex-col">
      <input
        ref={fileInput} type="file" accept="image/*" className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0]; const app = uploadFor.current;
          e.target.value = "";
          if (f && app && onUploadIcon) onUploadIcon(app, f);
        }}
      />
      <div className="flex-1 overflow-y-auto px-4 pb-20 sm:px-6">
        {/* What apps are, as Routines says (Back to yours in the gallery), and New app */}
        <div className="flex h-14 items-center gap-3">
          {inGallery && apps.length ? (
            <button onClick={() => setBrowsing(false)} className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground">
              <Icon name="arrow-right" className={`size-4 shrink-0 ${getLang() === "ar" ? "" : "-scale-x-100"}`} />{t("yourApps")}
            </button>
          ) : <p className="min-w-0 flex-1 text-sm text-muted-foreground">{t("appsLead").replace("{agent}", agent)}</p>}
          <button onClick={newApp} aria-haspopup={gallery ? "menu" : undefined} className="flex h-9 shrink-0 cursor-pointer items-center gap-1.5 rounded-full bg-foreground px-4 text-sm font-medium text-background transition-opacity hover:opacity-85">
            <Icon name="plus" className="size-4" />{t("newApp")}
          </button>
        </div>
        {newAt && (
          <Popover open onClose={() => setNewAt(null)} className="w-72 rounded-[14px] border border-border bg-background p-1.5"
                   style={{ top: newAt.bottom + 6, left: Math.max(8, getLang() === "ar" ? newAt.left : newAt.right - 288) }}>
            <div dir={getLang() === "ar" ? "rtl" : "ltr"} role="menu">
              {[{ icon: <Icon name="grid" className="size-4" />, label: t("appsExplore"), sub: t("appsExploreSub"), go: () => setBrowsing(true) },
                { icon: mark ?? <GlowStar size={16} />, label: t("appsScratch").replace("{agent}", agent), sub: t("appsScratchSub"), go: () => onNew() }].map((m) => (
                <button key={m.label} role="menuitem" onClick={() => { setNewAt(null); m.go(); }}
                        className="flex w-full cursor-pointer items-start gap-3 rounded-lg p-2.5 text-start transition-colors hover:bg-secondary">
                  <span className="mt-0.5 flex size-4 shrink-0 items-center justify-center text-muted-foreground">{m.icon}</span>
                  <span className="min-w-0">
                    <span className="block text-sm text-foreground">{m.label}</span>
                    <span className="block text-xs leading-5 text-muted-foreground">{m.sub}</span>
                  </span>
                </button>
              ))}
            </div>
          </Popover>
        )}
        {inGallery ? <div className="py-4">{gallery}</div>
          : apps.length === 0 ? <NoApps agent={agent} onNew={onNew} /> : (<>
          {/* A phone's home screen: an app opens on a click, its menu on a right-click, what it does on hover */}
          <div className="grid grid-cols-[repeat(auto-fill,minmax(104px,1fr))] gap-x-2 gap-y-6 py-4">
            {apps.map((app, i) => (
              <div
                key={app.slug}
                role="button"
                onClick={() => { if (!renaming && !iconFor) onOpen(app); }}
                onContextMenu={(e) => { if (!itemsFor(app).length) return; e.preventDefault(); setMenu({ x: e.clientX, y: e.clientY, app }); }}
                className="group relative flex cursor-pointer flex-col items-center gap-1.5 px-1"
              >
                <span className="relative">
                  <AppTile app={app} className="size-14 transition-transform group-hover:scale-105" textClassName="text-3xl" />
                  {iconFor === app.slug && onSetIcon && (
                    <span onClick={(e) => e.stopPropagation()}>
                      <EmojiPicker
                        align="start"
                        onPick={(e) => { setIconFor(null); onSetIcon(app, e); }}
                        onClear={app.icon ? () => { setIconFor(null); onSetIcon(app, ""); } : undefined}
                        onClose={() => setIconFor(null)}
                      />
                    </span>
                  )}
                </span>
                {renaming === app.slug && onRename ? (
                  <span className="w-full" onClick={(e) => e.stopPropagation()}>
                    <InlineInput
                      initial={app.name}
                      onSubmit={(v) => { setRenaming(null); if (v.trim() && v.trim() !== app.name) onRename(app, v.trim()); }}
                      onCancel={() => setRenaming(null)}
                    />
                  </span>
                ) : (
                  <span dir="auto" className="line-clamp-2 w-full text-center text-xs leading-4 text-foreground">{app.name}</span>
                )}
                {/* under its icon, kept inside the panel: the first column's flush left, the last's flush right */}
                {app.description && renaming !== app.slug && (
                  <span dir="auto" className={`pointer-events-none absolute top-full z-20 mt-1.5 w-52 rounded-xl border border-white/40 bg-background/60 p-3 text-start text-xs leading-5 text-foreground opacity-0 shadow-lg backdrop-blur-xl backdrop-saturate-150 transition-opacity delay-0 group-hover:opacity-100 group-hover:delay-300 dark:border-white/10 ${["left-0", "left-1/2 -translate-x-1/2", "right-0"][i % 3]}`}>
                    {app.description}
                  </span>
                )}
              </div>
            ))}
          </div>
        </>)}
      </div>
      {menu && <ContextMenu x={menu.x} y={menu.y} items={itemsFor(menu.app)} onClose={() => setMenu(null)} />}
    </div>
  );
}

// None yet (and no gallery): a home screen waiting for its first, which the + asks the agent for
function NoApps({ agent, onNew }: { agent: string; onNew: () => void }) {
  return (
    <div className="flex flex-col items-center pb-10 pt-14 text-center">
      <div className="flex items-center gap-3">
        <span aria-hidden="true" className="size-12 rounded-[24%] bg-secondary" />
        <button onClick={onNew} aria-label={t("newApp")}
                className="flex size-14 cursor-pointer items-center justify-center rounded-[24%] border-[1.5px] border-foreground/20 text-muted-foreground transition-colors hover:border-foreground/60 hover:text-foreground">
          <Icon name="plus" className="size-6" strokeWidth={1.5} />
        </button>
        <span aria-hidden="true" className="size-12 rounded-[24%] bg-secondary" />
      </div>
      <p className="mt-6 text-base font-medium text-foreground">{t("noApps")}</p>
      <p className="mt-1 max-w-sm text-sm text-muted-foreground">{t("noAppsSub").replace("{agent}", agent)}</p>
    </div>
  );
}
