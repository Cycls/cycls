import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { t, getLang, timeAgo } from "../lib/i18n";
import { Icon } from "./icon";
import { FileTile } from "./parts/file-part";
import { shownName, isImage, isMd, ext } from "./canvas-utils";
import { ExamplesGallery } from "./examples";
import { GlowStar } from "./cycls-star";
import { useEscape } from "../hooks/use-escape";
import { AgentHand } from "./agent-dock";
import type { PassAgent } from "./chat";

// A greeting and a question, never the person's name (an account's name is often not theirs): Saudi words for the hour,
// a different pair each visit, the Saudi calendar's days first (the Islamic month by Umm al-Qura, Friday), and a first
// visit or a return after two weeks
const pick = <T,>(xs: T[]) => xs[Math.floor(Math.random() * xs.length)];
const HELLO = {
  morning: [["صبحه بالخير", "Good morning"], ["صبّحك الله بالخير", "Good morning"], ["صباح الخير", "Morning"], ["صباح النور", "Good morning"],
    ["يا هلا والله", "Hello there"]],
  day: [["يا هلا والله", "Hello there"], ["هلا ومسهلا", "Welcome"], ["حيّاك الله", "Good to see you"], ["مرحبا ألف", "Hello"],
    ["يا هلا بالغالي", "Welcome back, friend"], ["حيّ الله من جانا", "Good to have you"]],
  evening: [["مسه بالخير", "Good evening"], ["مسّاك الله بالخير", "Good evening"], ["مساء الخير", "Good evening"], ["مساء النور", "Evening"],
    ["هلا ومسهلا", "Welcome"], ["يا هلا بالغالي", "Welcome back, friend"], ["حيّ الله من جانا", "Good to have you"]],
  night: [["مسه بالخير", "Good evening"], ["مسّاك الله بالخير", "Good evening"], ["هلا بالسهران", "Up late?"], ["يا هلا والله", "Hello there"],
    ["حيّاك الله", "Good to see you"]],
};
const ASK = {
  morning: [["وش خطتك اليوم؟", "What's the plan today?"], ["وش في بالك اليوم؟", "What's on your mind today?"], ["من وين نبدأ؟", "Where shall we start?"],
    ["بشّر وش عندك اليوم؟", "What have you got today?"], ["وش نخلّص اليوم؟", "What shall we get done today?"]],
  day: [["وش في بالك اليوم؟", "What's on your mind today?"], ["وش نشتغل عليه؟", "What shall we work on?"], ["كيف أقدر أساعدك؟", "How can I help?"],
    ["بشّر وش عندك؟", "What have you got?"], ["وش ودّك نسوي؟", "What would you like to do?"]],
  evening: [["وش في بالك الليلة؟", "What's on your mind tonight?"], ["وش نشتغل عليه؟", "What shall we work on?"], ["كيف أقدر أساعدك؟", "How can I help?"],
    ["بشّر وش عندك؟", "What have you got?"], ["وش ودّك نسوي؟", "What would you like to do?"]],
  night: [["وش شاغل بالك الليلة؟", "What's on your mind tonight?"], ["وش نخلّص الليلة؟", "What shall we finish tonight?"], ["بشّر وش عندك؟", "What have you got?"],
    ["وش ودّك نسوي؟", "What would you like to do?"]],
  late: [["وش تبي نمر عليه الليلة؟", "What shall we go over tonight?"], ["وش تبي نسمر عليه الليلة؟", "What shall we work on tonight?"],
    ["وش شاغل بالك الليلة؟", "What's on your mind tonight?"], ["بشّر وش عندك؟", "What have you got?"]],
};
export function greeting(now: Date, ar: boolean, last: number | null): string {
  const say = ([a, e]: string[]) => (ar ? a : e);
  const parts = new Intl.DateTimeFormat("en-u-ca-islamic-umalqura", { month: "numeric", day: "numeric" }).formatToParts(now);
  const hm = Number(parts.find((p) => p.type === "month")?.value), hd = Number(parts.find((p) => p.type === "day")?.value);
  const h = now.getHours();
  const time = h >= 4 && h < 12 ? "morning" : h < 17 && h >= 12 ? "day" : h >= 17 && h < 21 ? "evening" : h >= 21 ? "night" : "late";
  const hello = (hm === 10 && hd <= 3) || (hm === 12 && hd >= 10 && hd <= 13) ? ["عيدكم مبارك", "Eid Mubarak"]
    : hm === 9 ? ["رمضان كريم", "Ramadan Kareem"]
    : last === null ? ["حيّاك الله", "Welcome"]
    : now.getTime() - last > 14 * 864e5 ? ["نوّرتنا", "Welcome back"]
    : now.getDay() === 5 && h >= 4 && h < 17 ? ["جمعة مباركة", "Jumu'ah Mubarak"]
    : pick(HELLO[time === "late" ? "night" : time]);   // very late, the night's words
  const first = say(hello);
  return `${first}${ar ? "، " : first.endsWith("?") ? " " : ". "}${say(pick(ASK[time]))}`;
}

// The last visit, read once a page load: the greeting knows a first visit and a return after two weeks
let lastSeen: number | null | undefined;
const seen = () => {
  if (lastSeen === undefined) {
    const v = Number(localStorage.getItem("cycls_seen"));
    lastSeen = v || null;
    localStorage.setItem("cycls_seen", String(Date.now()));
  }
  return lastSeen;
};

type RecentFile = { name: string; path: string; modified?: string };
const TEXT = new Set(["md", "markdown", "txt", "csv", "json"]);

// A recent file as claude.ai shows a recent artifact: what it holds on top (a picture whole, a text's first lines as a
// page, else its tile), its name and when under it
function RecentCard({ file, readFile, fileUrl, onOpen }: { file: RecentFile; readFile?: (p: string) => Promise<string>;
  fileUrl?: (p: string) => Promise<string>; onOpen: () => void }) {
  const pic = isImage(file.name), text = TEXT.has(ext(file.name));
  const [url, setUrl] = useState<string | null>(null);
  const [lines, setLines] = useState<string[] | null>(null);
  useEffect(() => {
    let live = true;
    if (pic) fileUrl?.(file.path).then((u) => { if (live) setUrl(u); }).catch(() => {});
    else if (text) readFile?.(file.path).then((c) => {
      if (!live) return;
      const md = isMd(file.name);
      setLines(c.slice(0, 900).split("\n").map((l) => (md ? l.replace(/^[#>*\-\s|]+|[*_`|]/g, "") : l).trim()).filter(Boolean).slice(0, 9));
    }).catch(() => {});
    return () => { live = false; };
  }, [file.path]);   // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <button onClick={onOpen} className="group flex min-w-0 cursor-pointer flex-col overflow-hidden rounded-xl border border-border bg-background text-start transition-colors hover:border-foreground/20">
      <span className="relative block h-28 overflow-hidden border-b border-border bg-secondary">
        {url ? <img src={url} alt="" className="size-full object-cover" draggable={false} />
          : lines ? (
            <span dir="auto" className="absolute inset-x-5 bottom-0 top-4 overflow-hidden rounded-t-lg border border-b-0 border-border bg-background px-3 pt-2.5">
              <span className="block truncate text-[10px] font-bold leading-snug">{lines[0]}</span>
              {lines.slice(1).map((l, i) => <span key={i} className="block truncate text-[8px] leading-[1.5] text-muted-foreground">{l}</span>)}
            </span>
          ) : <span className="flex size-full items-center justify-center"><FileTile name={file.name} className="size-11" /></span>}
      </span>
      <span className="flex min-w-0 items-center gap-2 px-3 py-2.5">
        <span className="min-w-0 flex-1 truncate text-[13px] font-medium" dir="auto">{shownName(file.name)}</span>
        {file.modified && <span className="shrink-0 text-[11px] text-muted-foreground">{timeAgo(file.modified)}</span>}
      </span>
    </button>
  );
}

// The empty chat: the agent's mark and name (its menu opens the dock of agents), one greeting, the composer, ideas
// in a window of their own, and where the person left off
export function Welcome({ agent, mark, agents, current, composer, recentFiles, readFile, fileUrl, onOpenFile, onAllFiles, onUsePrompt, onFormat }: {
  agent: string;
  mark?: React.ReactNode;
  agents?: PassAgent[];   // more than one: dealt as a hand of cards, the one in use in the middle
  current?: string;
  composer: React.ReactNode;
  recentFiles?: () => Promise<RecentFile[]>;
  readFile?: (path: string) => Promise<string>;   // a text file's first lines, drawn as a page in its card
  fileUrl?: (path: string) => Promise<string>;   // a picture's, drawn whole
  onOpenFile: (path: string, name: string) => void;
  onAllFiles?: () => void;
  onUsePrompt?: (text: string) => void;
  onFormat?: (format: string | null) => void;
}) {
  const ar = getLang() === "ar";
  const [hello] = useState(() => greeting(new Date(), ar, seen()));
  const [files, setFiles] = useState<RecentFile[]>([]);
  const [ideas, setIdeas] = useState(false);
  useEffect(() => { recentFiles?.().then((f) => setFiles(f.slice(0, 3))).catch(() => {}); }, [recentFiles]);

  return (
    // The page fits the screen, never scrolled: the composer in its middle, what was recent under it as far as there is room
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <div dir={ar ? "rtl" : "ltr"} className="mx-auto flex h-full w-full max-w-3xl flex-col items-center px-6">
        <div className="flex min-h-0 w-full flex-1 flex-col items-center justify-end">
          <motion.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.35, ease: [0.32, 0.72, 0, 1] }}
                      className="mb-7 flex flex-col items-center">
            {agents && agents.length > 1 ? <AgentHand agents={agents} current={current ?? ""} />
              : mark && <span className="size-12 overflow-hidden rounded-[14px] [&>*]:size-full [&_svg]:size-full">{mark}</span>}
            <span className="font-greeting mt-2.5 text-lg text-muted-foreground">{agent}</span>
            <h1 className="font-greeting mt-3 text-center text-[34px] leading-tight text-foreground">
              {hello}
            </h1>
          </motion.div>
        </div>
        <div className="w-full shrink-0">{composer}</div>
        {onUsePrompt && (
          <button onClick={() => setIdeas(true)}
                  className="mt-4 flex shrink-0 cursor-pointer items-center gap-1.5 rounded-full border border-border px-3.5 py-1.5 text-sm text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground">
            <GlowStar size={15} />{ar ? "أمثلة تستلهم منها" : "Examples to inspire you"}
          </button>
        )}
        <div className="flex min-h-0 w-full flex-1 flex-col overflow-hidden pb-4 pt-10">
          {files.length > 0 && (
            <section className="[@media(max-height:620px)]:hidden">
              <div className="mb-2.5 flex items-center justify-between">
                <h2 className="text-[13px] font-medium text-muted-foreground">{t("latestFiles")}</h2>
                {onAllFiles && (
                  <button onClick={onAllFiles} className="cursor-pointer text-[13px] font-medium text-muted-foreground transition-colors hover:text-foreground">
                    {ar ? "عرض الكل" : "View all"}
                  </button>
                )}
              </div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 max-sm:[&>*:nth-child(3)]:hidden">
                {files.map((f) => <RecentCard key={f.path} file={f} readFile={readFile} fileUrl={fileUrl} onOpen={() => onOpenFile(f.path, f.name)} />)}
              </div>
            </section>
          )}
        </div>
      </div>
      <Ideas open={ideas} onClose={() => setIdeas(false)} agent={agent}
             onUsePrompt={(text) => { setIdeas(false); onUsePrompt?.(text); }} onFormat={onFormat} />
    </div>
  );
}

// The examples in a window over the page: the gallery with its filters, as it was under the composer
function Ideas({ open, onClose, agent, onUsePrompt, onFormat }: {
  open: boolean; onClose: () => void; agent: string; onUsePrompt: (text: string) => void; onFormat?: (format: string | null) => void;
}) {
  useEscape(onClose, open);
  const ar = getLang() === "ar";
  return createPortal(
    <AnimatePresence>
      {open && (
        <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.18 }}
                    onClick={onClose} className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-[2px] sm:p-8">
          <motion.div dir={ar ? "rtl" : "ltr"} onClick={(e) => e.stopPropagation()}
                      initial={{ opacity: 0, y: 12, scale: 0.985 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 8, scale: 0.99 }}
                      transition={{ duration: 0.24, ease: [0.32, 0.72, 0, 1] }}
                      className="flex max-h-[86dvh] w-full max-w-5xl flex-col overflow-hidden rounded-3xl border border-border bg-background">
            <div className="flex shrink-0 items-center justify-between px-6 pb-1 pt-5">
              <h2 className="font-greeting text-2xl">{ar ? "أمثلة تستلهم منها" : "Examples to inspire you"}</h2>
              <button onClick={onClose} aria-label={t("close")}
                      className="flex size-9 cursor-pointer items-center justify-center rounded-full text-muted-foreground hover:bg-secondary hover:text-foreground">
                <Icon name="x" className="size-4.5" />
              </button>
            </div>
            <div className="min-h-0 overflow-y-auto px-6 pb-8">
              <ExamplesGallery className="mt-3" name={agent} onUsePrompt={onUsePrompt} onFormat={onFormat} />
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>,
    document.body,
  );
}
