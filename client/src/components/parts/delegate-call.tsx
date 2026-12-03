import { memo, useState } from "react";
import { cn } from "../../lib/utils";
import { Icon } from "../icon";
import { GlowStar, Star } from "../cycls-star";
import { PLATE } from "../connectors-dialog";
import { getLang, t } from "../../lib/i18n";
import type { Part } from "../../hooks/use-chat";
import { clock, useNow } from "./step-part";
import { Panel, Results } from "./tool-call";

const took = (ms: number) => (ms < 10_000 ? `${(ms / 1000).toFixed(1)}s` : clock(Math.round(ms / 1000)));

export const DelegateCall = memo(function DelegateCall({ p, live }: { p: Part; live?: boolean }) {
  const [open, setOpen] = useState(false);
  const d = p.delegate!;
  const state = d.status ?? (live ? "running" : "cancelled");
  const now = useNow(state === "running");
  const name = (getLang() === "ar" && d.title_ar) || d.title;
  const label = t(({ running: "consulting", completed: "consulted", failed: "consultFailed", cancelled: "consultCancelled" } as const)[state]).replace("{name}", name);
  const [head, ...rest] = label.split(name);
  const secs = state === "running" && p.at ? Math.floor((now - p.at) / 1000) : 0;
  const duration = d.ms !== undefined ? took(d.ms) : secs >= 5 ? clock(secs) : null;
  const sources = p.sources ?? [];
  return (
    <div data-testid="delegate-call" data-state={state}>
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-full cursor-pointer items-center gap-2 py-1 text-start text-sm text-muted-foreground">
        {d.icon ? (
          <span className={cn("relative flex size-5 shrink-0 items-center justify-center", PLATE)}>
            <img src={d.icon} alt="" className="size-[68%] object-contain" />
            {state === "running" && <span className="logo-shimmer absolute inset-y-0 -inset-x-full" />}
          </span>
        ) : (
          <span className="flex size-5 shrink-0 items-center justify-center text-foreground/70">
            {state === "running" ? <GlowStar /> : <Star hollow size={16} className={state === "failed" ? "text-destructive" : "text-muted-foreground"} />}
          </span>
        )}
        <span dir="auto" className="min-w-0 flex-1 truncate text-[13px]">
          {head}<span className="font-medium text-foreground">{name}</span>{rest.join(name)}
        </span>
        {duration && <span data-testid="delegate-duration" className="shrink-0 text-xs tabular-nums text-muted-foreground/60">{duration}</span>}
        {state === "failed" && <span className="shrink-0 text-xs text-destructive">{t("failed")}</span>}
        <Icon name="chevron-down" className={cn("size-3 shrink-0 transition-transform", open && "rotate-180")} />
      </button>
      {open && (
        <div className="mb-2 grid min-w-0 gap-2 ps-7">
          {d.task && <Panel label={t("delegateTask")} body={d.task} />}
          {(d.response || state === "running") && <Panel label={t("response")} body={d.response ?? "…"} />}
          {sources.length > 0 && <div className="grid gap-1"><div className="text-[11px] uppercase tracking-wide text-muted-foreground">{t("delegateSources")}</div><Results sources={sources} /></div>}
          {d.ms !== undefined && <div className="text-xs text-muted-foreground">{t("delegateTook")}: <span className="tabular-nums">{took(d.ms)}</span></div>}
        </div>
      )}
    </div>
  );
});
