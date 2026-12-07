import { memo, useState } from "react";
import { cn } from "../../lib/utils";
import { Icon } from "../icon";
import { getLang, t } from "../../lib/i18n";
import type { Part } from "../../hooks/use-chat";
import { clock, useNow } from "./step-part";
import { TextPart } from "./text-part";
import { Results } from "./tool-call";

const STATE = { running: "consulting", done: "consulted", failed: "consultFailed", stopped: "consultStopped" } as const;

// Another agent asked for this reply: its face, what it was asked, and its answer behind the chevron.
export const DelegateCard = memo(function DelegateCard({ p, live }: { p: Part; live?: boolean }) {
  const [open, setOpen] = useState(false);
  const d = p.delegate!;
  const state = p.ok === false ? "failed" : d.report ? "done" : live ? "running" : "stopped";
  const now = useNow(state === "running");
  const name = d.names?.[getLang()] || d.names?.en || d.agent || "…";   // "…" until the model has named the agent
  const [before, after] = t(STATE[state]).split("{name}");
  const secs = d.ms !== undefined ? Math.round(d.ms / 1000) : state === "running" && p.at ? Math.floor((now - p.at) / 1000) : 0;
  const more = !!d.report || !!p.sources?.length;
  return (
    <div data-testid="delegate" data-state={state} dir={getLang() === "ar" ? "rtl" : "ltr"} className="overflow-hidden rounded-xl border border-border">
      <button type="button" disabled={!more} aria-expanded={open} onClick={() => setOpen((o) => !o)}
              className={cn("flex w-full items-center gap-3 px-3 py-2.5 text-start transition-colors", more && "cursor-pointer hover:bg-secondary/40")}>
        <span className="relative flex size-7 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-secondary text-xs font-medium text-muted-foreground">
          {d.icon ? <img src={d.icon} alt="" className="size-full object-cover" /> : d.agent && name.slice(0, 1).toUpperCase()}
          {state === "running" && <span className="logo-shimmer absolute inset-y-0 -inset-x-full" />}
        </span>
        <span className="min-w-0 flex-1">
          <span className={cn("block truncate text-sm", state === "failed" ? "text-destructive" : "text-muted-foreground")}>
            {before}<span className="font-medium text-foreground"><bdi>{name}</bdi></span>{after}
          </span>
          {d.task && <span dir="auto" className="block truncate text-xs text-muted-foreground/80">{d.task}</span>}
        </span>
        {secs >= 1 && <span className="shrink-0 text-xs tabular-nums text-muted-foreground/70">{clock(secs)}</span>}
        {more && <Icon name="chevron-down" className={cn("size-3 shrink-0 text-muted-foreground transition-transform", open && "rotate-180")} />}
      </button>
      {open && (
        <div className="grid gap-3 border-t border-border px-4 py-3">
          {d.task && <p dir="auto" className="whitespace-pre-wrap text-xs text-muted-foreground">{d.task}</p>}
          {d.report && <div className="max-h-96 overflow-y-auto text-sm"><TextPart text={d.report} /></div>}
          {!!p.sources?.length && <Results sources={p.sources} />}
        </div>
      )}
    </div>
  );
});
