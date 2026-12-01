import { useState } from "react";
import { t, getLang } from "../lib/i18n";
import { toggleDark } from "../lib/utils";
import { Popover } from "./popover";
import { Icon } from "./icon";

export interface UserInfo {
  id?: string;      // who is signed in — the name on their cursor when a design is edited together
  name: string;
  email: string;
  imageUrl?: string;
}

export interface PlanInfo {
  name: string;
  status: string;
  periodEnd: Date | null;
  canceledAt: Date | null;
  amount?: { amountFormatted: string; currencySymbol: string };
  planPeriod: string;
}

export function UserMenu({ user, onSignOut, onManageAccount, onOpenSettings, onCreateOrg, onManageOrg, onSwitchOrg, activeOrg, orgs, plan, onOpenPlans, at = "top-13.5 mt-2", look }: {
  user: UserInfo;
  onSignOut?: () => void;
  onManageAccount?: () => void;
  onOpenSettings?: () => void;
  onCreateOrg?: () => void;
  onManageOrg?: () => void;
  onSwitchOrg?: (orgId: string | null) => void;
  activeOrg?: { id: string; name: string; imageUrl?: string };
  orgs?: { id: string; name: string; imageUrl: string }[];
  plan?: PlanInfo;
  onOpenPlans?: () => void;
  at?: string;   // where the menu opens: under the top corner, or above the side panel's foot ("bottom-14")
  look?: "row" | "strip";   // a row at the side panel's foot (the face, then the name with the plan under it), or the folded panel's strip
}) {
  const [open, setOpen] = useState(false);
  const [showOrgs, setShowOrgs] = useState(false);
  const paid = !!plan && parseFloat(plan.amount?.amountFormatted ?? "0") > 0;   // a free plan reads as Free in the UI's language
  const wide = look === "row";
  const corner = look === "strip" && !!activeOrg?.imageUrl;   // the strip has no room for two faces side by side: the person's sits on the organization's corner

  return (
    <div className={wide ? "relative w-full" : "relative"}>
      <button
        onClick={() => { setOpen(!open); setShowOrgs(false); }}
        className={wide ? "flex w-full cursor-pointer items-center gap-2.5 rounded-lg px-2 py-1.5 text-start transition-colors hover:bg-secondary/60"
          : "flex items-center justify-center rounded-lg hover:opacity-80 transition-opacity cursor-pointer px-1 h-9"}
        aria-label="Profile"
      >
        <div className={corner ? "relative" : "flex items-center -space-x-2"}>
          {activeOrg?.imageUrl && (
            <div
              className="size-7 rounded-full bg-secondary shrink-0 ring-2 ring-background"
              style={{ backgroundImage: `url(${activeOrg.imageUrl})`, backgroundSize: "cover" }}
            />
          )}
          <div
            className={`${corner ? "absolute -bottom-1 -end-1 size-4 text-[9px]" : "size-7 text-[13px]"} rounded-full bg-secondary text-foreground flex items-center justify-center font-medium select-none ring-2 ring-background`}
            style={user.imageUrl ? { backgroundImage: `url(${user.imageUrl})`, backgroundSize: "cover" } : undefined}
          >
            {!user.imageUrl && (user.name?.charAt(0) || user.email?.charAt(0) || "?")}
          </div>
        </div>
        {wide && (
          <span className="min-w-0 flex-1">
            {/* beside the face in either language: the row's direction, each name kept in its own */}
            <span className="block truncate text-sm font-medium text-foreground"><bdi>{user.name || user.email}</bdi></span>
            <span className="block truncate text-xs text-muted-foreground"><bdi>{paid ? plan!.name : t("free")}</bdi></span>
          </span>
        )}
      </button>
      <Popover open={open} onClose={() => { setOpen(false); setShowOrgs(false); }} className={`right-2 ${at} w-56 rounded-lg border border-border bg-background shadow-lg`}>
        <div>
            {showOrgs ? (
              <>
                <button
                  onClick={() => setShowOrgs(false)}
                  className="flex w-full items-center gap-2 px-3 py-2.5 text-sm text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
                >
                  <Icon name="chevron-left" className="w-3.5 h-3.5 rtl:rotate-180" />
                  {t("back")}
                </button>
                <div className="border-t border-border" />
                <div className="py-1">
                  <button
                    onClick={() => { onSwitchOrg?.(null); setShowOrgs(false); }}
                    className={`flex w-full items-center gap-2 px-3 py-1.5 text-sm transition-colors cursor-pointer ${!activeOrg ? "text-foreground bg-secondary/60" : "text-muted-foreground hover:text-foreground hover:bg-secondary/80"}`}
                  >
                    {t("personal")}
                  </button>
                  {(orgs || []).map((org) => (
                    <button
                      key={org.id}
                      onClick={() => { onSwitchOrg?.(org.id); setShowOrgs(false); }}
                      className={`flex w-full items-center gap-2 px-3 py-1.5 text-sm transition-colors cursor-pointer ${activeOrg?.id === org.id ? "text-foreground bg-secondary/60" : "text-muted-foreground hover:text-foreground hover:bg-secondary/80"}`}
                    >
                      {org.name}
                    </button>
                  ))}
                </div>
                {onCreateOrg && (
                  <>
                    <div className="border-t border-border" />
                    <button
                      onClick={() => { setOpen(false); setShowOrgs(false); onCreateOrg(); }}
                      className="flex w-full items-center gap-2 px-3 py-2.5 text-sm text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
                    >
                      {t("createOrg")}
                    </button>
                  </>
                )}
              </>
            ) : (
              <>
                <div className="flex items-center gap-2.5 px-3 py-2.5">
                  <div
                    className="size-8 rounded-full bg-secondary text-foreground flex items-center justify-center text-sm font-medium select-none shrink-0"
                    style={user.imageUrl ? { backgroundImage: `url(${user.imageUrl})`, backgroundSize: "cover" } : undefined}
                  >
                    {!user.imageUrl && (user.name?.charAt(0) || user.email?.charAt(0) || "?")}
                  </div>
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-foreground truncate">{user.name}</p>
                    <p className="text-xs text-muted-foreground truncate">{user.email}</p>
                  </div>
                </div>
                <div className="border-t border-border" />
                <button
                  onClick={() => toggleDark("user_menu")}
                  className="flex w-full items-center gap-2 px-3 py-2.5 text-sm text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
                >
                  <Icon name="moon" />
                  {document.body.classList.contains("dark") ? t("lightMode") : t("darkMode")}
                </button>
                <a
                  href={getLang() === "ar" ? "https://cycls.com/ar/contact" : "https://cycls.com/contact"}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={() => setOpen(false)}
                  className="flex w-full items-center gap-2 px-3 py-2.5 text-sm text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
                >
                  <Icon name="question" />
                  {t("help")}
                </a>
                <div className="border-t border-border" />
                <p className="px-3 pt-2 pb-1 text-[8px] font-medium uppercase tracking-wider text-muted-foreground/40">{t("account")}</p>
                {plan && onOpenPlans && (
                  <button
                    onClick={() => { setOpen(false); onOpenPlans(); }}
                    className="flex w-full items-center justify-between px-3 py-2.5 text-sm text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
                  >
                    {t("plans")}
                    <span className="text-[10px] text-muted-foreground/60">{plan.name}</span>
                  </button>
                )}
                <button
                  onClick={() => {
                    setOpen(false);
                    if (onOpenSettings) onOpenSettings();
                    else activeOrg && onManageOrg ? onManageOrg() : onManageAccount?.();
                  }}
                  className="flex w-full items-center gap-2 px-3 py-2.5 text-sm text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
                >
                  {onOpenSettings ? t("settings") : activeOrg ? t("manageOrg") : t("manageAccount")}
                </button>
                {onSwitchOrg && (
                  <>
                  <div className="border-t border-border" />
                  <p className="px-3 pt-2 pb-1 text-[8px] font-medium uppercase tracking-wider text-muted-foreground/40">{t("organization")}</p>
                  <button
                    onClick={() => setShowOrgs(true)}
                    className="flex w-full items-center justify-between px-3 py-2.5 text-sm text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
                  >
                    <span className="flex items-center gap-2 truncate">
                      {activeOrg?.imageUrl && (
                        <div className="size-4 rounded-full shrink-0" style={{ backgroundImage: `url(${activeOrg.imageUrl})`, backgroundSize: "cover" }} />
                      )}
                      {activeOrg ? activeOrg.name : t("personal")}
                    </span>
                    <Icon name="chevron-right" className="w-3.5 h-3.5 rtl:rotate-180" />
                  </button>
                  </>
                )}
                {onSignOut && (
                  <>
                    <div className="border-t border-border" />
                    <button
                      onClick={() => { setOpen(false); onSignOut(); }}
                      className="flex w-full items-center gap-2 px-3 py-2.5 text-sm text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer"
                    >
                      {t("signOut")}
                    </button>
                  </>
                )}
              </>
            )}
        </div>
      </Popover>
    </div>
  );
}
