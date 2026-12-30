import { useEffect, useRef, useState, type CSSProperties } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { t, getLang, setLang, useLang } from "../lib/i18n";
import { track } from "../lib/analytics";
import { cn, toggleDark } from "../lib/utils";
import { useDarkMode } from "../hooks/use-dark-mode";
import { Popover } from "./popover";
import { Icon } from "./icon";
import { GlowStar } from "./cycls-star";

export interface UserInfo {
  id?: string;      // who is signed in — the name on their cursor when a design is edited together
  name: string;
  email: string;
  imageUrl?: string;
}

// The plan in force: one with a fee by its name (an iOS subscription's as the agent names it), a free one as Free
export interface PlanInfo {
  name: string;
  paid: boolean;
}

// This menu's own marks; the rest are the shared ones
const SUN = "M12 3v2.25m6.364.386l-1.591 1.591M21 12h-2.25m-.386 6.364l-1.591-1.591M12 18.75V21m-4.773-4.227l-1.591 1.591M5.25 12H3m4.227-4.773L5.636 5.636M15.75 12a3.75 3.75 0 11-7.5 0 3.75 3.75 0 017.5 0z";
const GEAR = "M9.594 3.94c.09-.542.56-.94 1.11-.94h2.593c.55 0 1.02.398 1.11.94l.213 1.281c.063.374.313.686.645.87.074.04.147.083.22.127.324.196.72.257 1.075.124l1.217-.456a1.125 1.125 0 011.37.49l1.296 2.247a1.125 1.125 0 01-.26 1.431l-1.003.827c-.293.24-.438.613-.431.992a6.759 6.759 0 010 .255c-.007.378.138.75.43.99l1.005.828c.424.35.534.954.26 1.43l-1.298 2.247a1.125 1.125 0 01-1.369.491l-1.217-.456c-.355-.133-.75-.072-1.076.124a6.57 6.57 0 01-.22.128c-.331.183-.581.495-.644.869l-.213 1.28c-.09.543-.56.941-1.11.941h-2.594c-.55 0-1.02-.398-1.11-.94l-.213-1.281c-.062-.374-.312-.686-.644-.87a6.52 6.52 0 01-.22-.127c-.325-.196-.72-.257-1.076-.124l-1.217.456a1.125 1.125 0 01-1.369-.49l-1.297-2.247a1.125 1.125 0 01.26-1.431l1.004-.827c.292-.24.437-.613.43-.992a6.932 6.932 0 010-.255c.007-.378-.138-.75-.43-.99l-1.004-.828a1.125 1.125 0 01-.26-1.43l1.297-2.247a1.125 1.125 0 011.37-.491l1.216.456c.356.133.751.072 1.076-.124.072-.044.146-.087.22-.128.332-.183.582-.495.644-.869l.214-1.28zM15 12a3 3 0 11-6 0 3 3 0 016 0z";
const OUT = "M15.75 9V5.25A2.25 2.25 0 0013.5 3h-6a2.25 2.25 0 00-2.25 2.25v13.5A2.25 2.25 0 007.5 21h6a2.25 2.25 0 002.25-2.25V15m3 0l3-3m0 0l-3-3m3 3H9";
const glyph = (d: string, className?: string) => (
  <svg className={cn("size-4 shrink-0", className)} fill="none" stroke="currentColor" strokeWidth={1.75} viewBox="0 0 24 24" aria-hidden>
    <path strokeLinecap="round" strokeLinejoin="round" d={d} />
  </svg>
);

// Rows set apart by space, never a rule: a mark in one column, words from one edge, what a row holds at the far end
const ROW = "group flex h-9 w-full cursor-pointer items-center gap-3 rounded-lg px-2.5 text-start text-[13.5px] text-foreground transition-colors hover:bg-secondary/70";
const MARK = "size-4 shrink-0 text-muted-foreground transition-colors group-hover:text-foreground";
const END = "ms-auto flex min-w-0 shrink-0 items-center gap-1.5 text-xs text-muted-foreground";

function Face({ user, className }: { user: UserInfo; className?: string }) {
  return (
    <span aria-hidden className={cn("flex shrink-0 select-none items-center justify-center rounded-full bg-secondary font-medium text-foreground", className)}
          style={user.imageUrl ? { backgroundImage: `url(${user.imageUrl})`, backgroundSize: "cover" } : undefined}>
      {!user.imageUrl && (user.name?.charAt(0) || user.email?.charAt(0) || "?").toUpperCase()}
    </span>
  );
}

// An organization's mark: its logo, or its first letter, square where a person's face is round
function Mark({ org, className }: { org: { name: string; imageUrl?: string }; className?: string }) {
  return (
    <span aria-hidden className={cn("flex shrink-0 select-none items-center justify-center rounded-md bg-background font-semibold text-foreground", className)}
          style={org.imageUrl ? { backgroundImage: `url(${org.imageUrl})`, backgroundSize: "cover" } : undefined}>
      {!org.imageUrl && org.name.charAt(0).toUpperCase()}
    </span>
  );
}

export function UserMenu({ user, onSignOut, onManageAccount, onOpenSettings, onCreateOrg, onManageOrg, onSwitchOrg, activeOrg, orgs, plan, onOpenPlans, look }: {
  user: UserInfo;
  onSignOut?: () => void;
  onManageAccount?: () => void;
  onOpenSettings?: () => void;
  onCreateOrg?: () => void;
  onManageOrg?: () => void;
  onSwitchOrg?: (orgId: string | null) => void;
  activeOrg?: { id: string; name: string; imageUrl?: string; role?: string };
  orgs?: { id: string; name: string; imageUrl: string }[];
  plan?: PlanInfo;
  onOpenPlans?: () => void;
  look?: "row";   // a row at the side panel's foot (the face, then the name with the plan under it)
}) {
  const [open, setOpen] = useState(false);
  const [accounts, setAccounts] = useState(false);   // the accounts open under the card
  const [box, setBox] = useState<DOMRect | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const dark = useDarkMode();
  const lang = useLang();
  // A change of language moves the panel, and the avatar with it, to the other side: the open menu follows
  useEffect(() => {
    if (!open) return;
    const f = requestAnimationFrame(() => setBox(trigger.current?.getBoundingClientRect() ?? null));
    return () => cancelAnimationFrame(f);
  }, [lang]);   // eslint-disable-line react-hooks/exhaustive-deps
  const planName = plan?.paid ? plan.name : t("free");   // a free plan reads as Free in the UI's language
  const wide = look === "row";
  const me = user.name || user.email;
  // Someone in an organization has accounts to move between: their own and each organization's
  const list = orgs?.length ? orgs : activeOrg ? [{ ...activeOrg, imageUrl: activeOrg.imageUrl || "" }] : [];
  const switchable = !!onSwitchOrg && list.length > 0;
  const role = activeOrg?.role === "org:admin" ? t("orgAdmin") : activeOrg?.role ? t("orgMember") : "";
  const close = () => { setOpen(false); setAccounts(false); };
  // Over the row at the panel's foot and as wide as it; under a face in a corner, on the face's side
  const place: CSSProperties | undefined = box ? (wide
    ? { left: box.left, width: box.width, bottom: innerHeight - box.top + 6 }
    : { top: box.bottom + 6, width: 264, ...(box.left + box.width / 2 > innerWidth / 2 ? { right: innerWidth - box.right } : { left: box.left }) }) : undefined;

  // The account in use, on a card of its own: the person, or the organization they act for and who they are in it. In an
  // organization the card is the switch, the accounts open under it with a tick on this one, and the plan moves to Plans.
  const head = (
    <>
      {activeOrg ? <Mark org={activeOrg} className="size-10 rounded-[10px] text-[15px]" /> : <Face user={user} className="size-10 bg-background text-[15px]" />}
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-semibold text-foreground"><bdi>{activeOrg ? activeOrg.name : me}</bdi></p>
        {(activeOrg || user.name) && (
          <p className="truncate text-xs text-muted-foreground">
            {activeOrg ? <><bdi>{me}</bdi>{role && ` · ${role}`}</> : <bdi>{user.email}</bdi>}
          </p>
        )}
      </div>
      {plan && !switchable && (
        <span className={cn("flex shrink-0 items-center gap-1 rounded-full bg-background px-2 py-0.5 text-[11px] font-semibold",
                            plan.paid ? "text-foreground shadow-sm" : "text-muted-foreground")}>
          {plan.paid && <GlowStar size={11} />}<bdi>{planName}</bdi>
        </span>
      )}
      {switchable && <Icon name="chevron-down" className={cn("size-4 shrink-0 text-muted-foreground transition-transform duration-200", accounts && "rotate-180")} />}
    </>
  );
  const card = !switchable ? <div className="flex items-center gap-3 rounded-[10px] bg-secondary/60 p-3">{head}</div> : (
    <div className="rounded-[10px] bg-secondary/60">
      <button onClick={() => setAccounts(!accounts)} aria-expanded={accounts}
              className="flex w-full cursor-pointer items-center gap-3 rounded-[10px] p-3 text-start transition-colors hover:bg-secondary">
        {head}
      </button>
      <AnimatePresence initial={false}>
        {accounts && (
          <motion.div initial={{ height: 0, opacity: 0 }} animate={{ height: "auto", opacity: 1 }} exit={{ height: 0, opacity: 0 }}
                      transition={{ duration: 0.18, ease: [0.32, 0.72, 0, 1] }} className="overflow-hidden">
            <div className="px-1.5 pb-1.5">
              {[{ id: null as string | null, name: t("personal"), imageUrl: "" }, ...list].map((o) => {
                const on = (activeOrg?.id ?? null) === o.id;
                return (
                  <button key={o.id ?? ""} aria-current={on || undefined} onClick={() => { close(); if (!on) onSwitchOrg?.(o.id); }}
                          className="flex h-9 w-full cursor-pointer items-center gap-3 rounded-lg px-1.5 text-start text-[13.5px] text-foreground transition-colors hover:bg-background/70 dark:hover:bg-background/40">
                    {o.id ? <Mark org={o} className="size-6 text-[11px]" /> : <Face user={user} className="size-6 bg-background text-[11px]" />}
                    <span className="truncate"><bdi>{o.name}</bdi></span>
                    {on && <Icon name="check" className="ms-auto size-4 shrink-0" />}
                  </button>
                );
              })}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );

  const main = (
    <>
      {card}
      <div className="mt-1.5">
        {plan && onOpenPlans && (
          <button onClick={() => { close(); onOpenPlans(); }} className={ROW}>
            {plan.paid ? <Icon name="star" className={MARK} strokeWidth={1.75} /> : <span className="grid size-4 shrink-0 place-items-center"><GlowStar size={15} /></span>}
            <span className={cn(!plan.paid && "font-medium")}>{plan.paid ? t("plans") : t("subscribe")}</span>
            {switchable && plan.paid && <span className={END}><bdi className="max-w-32 truncate">{planName}</bdi></span>}
          </button>
        )}
        <button
          onClick={() => {
            close();
            if (onOpenSettings) onOpenSettings();
            else activeOrg && onManageOrg ? onManageOrg() : onManageAccount?.();
          }}
          className={ROW}
        >
          {glyph(GEAR, MARK)}
          <span>{onOpenSettings ? t("settings") : activeOrg ? t("manageOrg") : t("manageAccount")}</span>
        </button>
        {onCreateOrg && !switchable && (
          <button onClick={() => { close(); onCreateOrg(); }} className={ROW}>
            <Icon name="users" className={MARK} strokeWidth={1.75} />
            <span>{t("forTeams")}</span>
          </button>
        )}
      </div>
      <div className="mt-1.5">
        <div className={cn(ROW, "cursor-default hover:bg-transparent")}>
          <svg className={MARK} viewBox="0 0 24 24" aria-hidden>
            <circle cx="12" cy="12" r="8.25" fill="none" stroke="currentColor" strokeWidth={1.75} />
            <path d="M12 3.75a8.25 8.25 0 010 16.5z" fill="currentColor" />
          </svg>
          <span>{t("appearance")}</span>
          <span role="group" aria-label={t("appearance")} className="ms-auto flex rounded-full bg-secondary p-0.5">
            {[false, true].map((d) => (
              <button key={String(d)} onClick={() => { if (dark !== d) toggleDark("user_menu"); }} aria-label={t(d ? "darkMode" : "lightMode")} aria-pressed={dark === d}
                      className={cn("grid h-6 w-7 cursor-pointer place-items-center rounded-full transition-colors",
                                    dark === d ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}>
                {d ? <Icon name="moon" className="size-3.5" strokeWidth={1.75} /> : glyph(SUN, "size-3.5")}
              </button>
            ))}
          </span>
        </div>
        <div className={cn(ROW, "cursor-default hover:bg-transparent")}>
          <Icon name="globe" className={MARK} strokeWidth={1.75} />
          <span>{t("languageRow")}</span>
          <span role="group" aria-label={t("languageRow")} className="ms-auto flex rounded-full bg-secondary p-0.5">
            {(["ar", "en"] as const).map((l) => (
              <button key={l} onClick={() => { if (lang !== l) { setLang(l); track("language_changed", { to: l, source: "user_menu" }); } }}
                      aria-pressed={lang === l} lang={l}
                      className={cn("grid h-6 w-7 cursor-pointer place-items-center rounded-full text-[11.5px] font-semibold transition-colors",
                                    lang === l ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}>
                {l === "ar" ? "ع" : "En"}
              </button>
            ))}
          </span>
        </div>
        <a href={getLang() === "ar" ? "https://cycls.com/ar/contact" : "https://cycls.com/contact"} target="_blank" rel="noopener noreferrer"
           onClick={close} className={ROW}>
          <Icon name="question" className={MARK} strokeWidth={1.75} />
          <span>{t("help")}</span>
          <span className={END}><Icon name="arrow-up-right" className="size-3.5 rtl:-scale-x-100" /></span>
        </a>
      </div>
      {onSignOut && (
        <button onClick={() => { close(); onSignOut(); }} className={cn(ROW, "mt-1.5 text-muted-foreground hover:text-foreground")}>
          {glyph(OUT, cn(MARK, "rtl:-scale-x-100"))}
          <span>{t("signOut")}</span>
        </button>
      )}
    </>
  );

  return (
    <div className={wide ? "relative w-full" : "relative"}>
      <button
        ref={trigger}
        onClick={() => { setBox(trigger.current?.getBoundingClientRect() ?? null); setOpen(!open); setAccounts(false); }}
        className={wide ? cn("flex w-full cursor-pointer items-center gap-2.5 rounded-lg px-2 py-1.5 text-start transition-colors hover:bg-secondary/60", open && "bg-secondary/60")
          : "flex items-center justify-center rounded-lg hover:opacity-80 transition-opacity cursor-pointer px-1 h-9"}
        aria-label="Profile"
        aria-expanded={open}
      >
        <span className="flex items-center -space-x-2">
          {activeOrg?.imageUrl && (
            <span
              className="size-7 shrink-0 rounded-full bg-secondary ring-2 ring-background"
              style={{ backgroundImage: `url(${activeOrg.imageUrl})`, backgroundSize: "cover" }}
            />
          )}
          <Face user={user} className="size-7 text-[13px] ring-2 ring-background" />
        </span>
        {wide && (
          <span className="min-w-0 flex-1">
            {/* beside the face in either language: the row's direction, each name kept in its own */}
            <span className="block truncate text-sm font-medium text-foreground"><bdi>{user.name || user.email}</bdi></span>
            <span className="block truncate text-xs text-muted-foreground"><bdi>{planName}</bdi></span>
          </span>
        )}
      </button>
      <Popover open={open} onClose={close} style={place} className="outline-none">
        <motion.div dir={getLang() === "ar" ? "rtl" : "ltr"}
                    initial={{ opacity: 0, y: wide ? 6 : -6, scale: 0.98 }} animate={{ opacity: 1, y: 0, scale: 1 }}
                    transition={{ duration: 0.16, ease: [0.32, 0.72, 0, 1] }} style={{ transformOrigin: wide ? "bottom" : "top" }}
                    className="select-none rounded-2xl border border-border/70 bg-background p-1.5 shadow-[0_18px_50px_-12px_rgb(0_0_0/0.25)] dark:bg-card dark:shadow-[0_18px_50px_-12px_rgb(0_0_0/0.85)]">
          {main}
        </motion.div>
      </Popover>
    </div>
  );
}
