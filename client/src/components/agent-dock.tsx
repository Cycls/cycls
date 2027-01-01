import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { getLang } from "../lib/i18n";
import { track } from "../lib/analytics";
import { cn } from "../lib/utils";
import { useEscape } from "../hooks/use-escape";
import type { PassAgent } from "./chat";

const TILE = 44, SLOT = 56;

// The agents, a dock at the screen's far edge (the side panel's opposite): a slim handle there, the dock on hover or a
// click (or the welcome's agent name), over the page until the pointer leaves it, a click elsewhere or Escape. `peek`: it
// slides out and back on its own, nothing held behind it, to say where another agent is; a pointer on it keeps it open
export function AgentDock({ agents, current, open, peek, onOpen, onClose }: {
  agents: PassAgent[]; current: string; open: boolean; peek?: boolean; onOpen: () => void; onClose: () => void;
}) {
  const ar = getLang() === "ar";
  const left = ar;   // the far side, mirrored by the language
  const leave = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEscape(onClose, open);
  useEffect(() => () => clearTimeout(leave.current), []);
  return (
    <>
      <button aria-label={ar ? "الوكلاء" : "Agents"} onClick={onOpen}
              onMouseEnter={() => { clearTimeout(leave.current); leave.current = setTimeout(onOpen, 120); }}
              onMouseLeave={() => clearTimeout(leave.current)}
              className={cn("group fixed top-1/2 z-40 hidden h-24 w-4 -translate-y-1/2 cursor-pointer items-center justify-center lg:flex", left ? "left-0" : "right-0")}>
        <span className="h-10 w-1 rounded-full bg-foreground/15 transition-all group-hover:h-14 group-hover:bg-foreground/35" />
      </button>
      {open && <div className="fixed inset-0 z-40" onClick={onClose} />}
      <AnimatePresence>
        {(open || peek) && (
          <motion.div key="dock"
                      initial={{ opacity: 0, x: left ? -16 : 16 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: left ? -16 : 16 }}
                      transition={{ duration: 0.22, ease: [0.32, 0.72, 0, 1] }}
                      onMouseEnter={() => { clearTimeout(leave.current); if (!open) onOpen(); }} onMouseLeave={() => { leave.current = setTimeout(onClose, 260); }}
                      className={cn("fixed top-1/2 z-50 -translate-y-1/2", left ? "left-0 ps-2" : "right-0 pe-2")}>
            {/* its hover reaches the screen's edge, where the handle is: a pointer resting there keeps it open */}
            <div className="rounded-[22px] border border-border bg-card p-1.5">
              <Tiles agents={agents} current={current} left={left} ar={ar} onPick={onClose} />
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </>
  );
}

// The agents, the nearest to the pointer growing most as on the phone; on hover each says who it is and what it does
function Tiles({ agents, current, left, ar, onPick }: { agents: PassAgent[]; current: string; left: boolean; ar: boolean; onPick: () => void }) {
  const [y, setY] = useState<number | null>(null);
  const [named, setNamed] = useState<string | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const scale = (i: number) => y === null ? 1 : 1 + 0.3 * Math.max(0, 1 - Math.abs(y - (i * SLOT + SLOT / 2)) / (SLOT * 1.6));
  return (
    <div ref={list} className="flex flex-col"
         onMouseMove={(e) => setY(e.clientY - list.current!.getBoundingClientRect().top)} onMouseLeave={() => { setY(null); setNamed(null); }}>
      {agents.map((a, i) => {
        const title = (ar && a.title_ar?.replace(/ـ/g, "")) || a.title;
        const about = (ar && a.description_ar) || a.description;
        const here = a.slug === current;
        const href = a.link.startsWith("http") ? a.link : `https://${a.link}`;
        return (
          <div key={a.slug} className="relative flex items-center justify-center" style={{ height: SLOT, width: SLOT }}
               onMouseEnter={() => setNamed(a.slug)}>
            {here && <span className={cn("absolute top-1/2 size-1.5 -translate-y-1/2 rounded-full bg-foreground", left ? "-left-0.5" : "-right-0.5")} />}
            <a href={here ? undefined : href} aria-label={title} aria-current={here || undefined} className="cursor-pointer"
               onClick={(e) => { if (here) { e.preventDefault(); onPick(); } else track("explore_agent_clicked", { agent_slug: a.slug, agent_title: a.title, agent_link: href, source: "dock" }); }}>
              <motion.span animate={{ scale: scale(i) }} transition={{ type: "spring", stiffness: 420, damping: 30, mass: 0.5 }}
                           className="flex items-center justify-center overflow-hidden rounded-[13px]" style={{ width: TILE, height: TILE }}>
                {a.icon_svg?.startsWith("<") ? <span className="size-full [&>svg]:size-full" dangerouslySetInnerHTML={{ __html: a.icon_svg }} />
                  : a.icon_svg ? <img src={a.icon_svg} alt="" className="size-full object-cover" />
                  : <span className="flex size-full items-center justify-center bg-secondary text-sm font-semibold">{title[0]}</span>}
              </motion.span>
            </a>
            <AnimatePresence>
              {named === a.slug && (
                <motion.div dir={ar ? "rtl" : "ltr"} initial={{ opacity: 0, x: left ? -4 : 4 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0 }} transition={{ duration: 0.14 }}
                            className={cn("pointer-events-none absolute top-1/2 z-10 w-64 -translate-y-1/2 rounded-xl border border-border bg-background p-3 text-start",
                                          left ? "left-full ml-3" : "right-full mr-3")}>
                  <span className="flex items-center gap-2">
                    <span className="font-display text-sm font-semibold text-foreground">{title}</span>
                    {here && <span className="rounded-full bg-secondary px-2 text-[11px] leading-5 text-muted-foreground">{ar ? "تستخدمه الآن" : "In use"}</span>}
                  </span>
                  {about && <span className="mt-1 line-clamp-3 block text-xs leading-relaxed text-muted-foreground">{about}</span>}
                </motion.div>
              )}
            </AnimatePresence>
          </div>
        );
      })}
    </div>
  );
}

// The agents on the welcome, dealt like a hand of cards as the plans window deals them: the one in use in the middle,
// upright and larger, the others tilted beside it and faded, so the one in use stands out; a hover lifts one, in its colour,
// and says who it is and what it does, a click opens it
export function AgentHand({ agents, current }: { agents: PassAgent[]; current: string }) {
  const ar = getLang() === "ar";
  const [dealt, setDealt] = useState(false);
  const [named, setNamed] = useState<string | null>(null);
  useEffect(() => { const id = requestAnimationFrame(() => setDealt(true)); return () => cancelAnimationFrame(id); }, []);
  const here = agents.find((a) => a.slug === current);
  const others = agents.filter((a) => a !== here).slice(0, 4);
  const hand = [...others.filter((_, i) => i % 2).reverse(), ...(here ? [here] : []), ...others.filter((_, i) => !(i % 2))];
  const mid = here ? hand.indexOf(here) : (hand.length - 1) / 2, flip = ar ? -1 : 1;
  return (
    <div className="relative flex items-end justify-center" onMouseLeave={() => setNamed(null)}>
      {hand.map((a, i) => {
        const title = (ar && a.title_ar?.replace(/ـ/g, "")) || a.title;
        const about = (ar && a.description_ar) || a.description;
        const on = a === here, d = i - mid, up = named === a.slug;
        const href = a.link.startsWith("http") ? a.link : `https://${a.link}`;
        return (
          <div key={a.slug} className={cn("relative", on ? "z-10 mx-1" : "-mx-1.5", up && "z-20")}
               style={{ transition: "transform 500ms cubic-bezier(.2,.8,.2,1)", transitionDelay: `${Math.abs(d) * 60}ms`,
                        transform: dealt ? `translateY(${Math.abs(d) * 4}px)` : `translateX(${-d * 36 * flip}px)` }}
               onMouseEnter={() => setNamed(a.slug)}>
            <a href={on ? undefined : href} aria-label={title} aria-current={on || undefined}
               onClick={() => { if (!on) track("explore_agent_clicked", { agent_slug: a.slug, agent_title: a.title, agent_link: href, source: "welcome" }); }}
               className={cn("relative block overflow-hidden ring-2 ring-background transition-[transform,filter,opacity] duration-200", on ? "size-14 rounded-[16px]" : "size-11 cursor-pointer rounded-[13px]",
                             !on && !up && "opacity-[.42] saturate-[.6]")}
               style={{ transform: up ? "translateY(-6px) rotate(0deg)" : dealt && !on ? `rotate(${d * 9 * flip}deg)` : undefined }}>
              {a.icon_svg?.startsWith("<") ? <span className="block size-full [&>svg]:size-full" dangerouslySetInnerHTML={{ __html: a.icon_svg }} />
                : a.icon_svg ? <img src={a.icon_svg} alt="" className="size-full object-cover" />
                : <span className="flex size-full items-center justify-center bg-secondary text-sm font-semibold">{title[0]}</span>}
            </a>
            <AnimatePresence>
              {up && (
                <motion.div dir={ar ? "rtl" : "ltr"} initial={{ opacity: 0, y: -4 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }} transition={{ duration: 0.14 }}
                            className="pointer-events-none absolute left-1/2 top-full z-30 mt-3 w-64 -translate-x-1/2 rounded-xl border border-border bg-background p-3 text-start">
                  <span className="flex items-center gap-2">
                    <span className="font-display text-sm font-semibold text-foreground">{title}</span>
                    {on && <span className="rounded-full bg-secondary px-2 text-[11px] leading-5 text-muted-foreground">{ar ? "تستخدمه الآن" : "In use"}</span>}
                  </span>
                  {about && <span className="mt-1 line-clamp-3 block text-xs leading-relaxed text-muted-foreground">{about}</span>}
                </motion.div>
              )}
            </AnimatePresence>
          </div>
        );
      })}
    </div>
  );
}
