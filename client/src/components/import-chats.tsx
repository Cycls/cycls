import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Icon } from "./icon";
import { useEscape } from "../hooks/use-escape";
import type { ChatApi } from "../hooks/use-chat";
import { getLang, t, tn } from "../lib/i18n";
import { uiDir } from "./routine-card";
import { track } from "../lib/analytics";
import { cn } from "../lib/utils";

// Chats from Claude or ChatGPT: the person picks the export they downloaded there, and the server brings each chat into
// their list (cycls/_agent/import_chats). No model takes part, and nothing is sent before Import is pressed on it.

export const SERVICES: Record<string, string> = { claude: "Claude", chatgpt: "ChatGPT" };

type Sent = { name: string; size: number; at: "sending" | "ready" | "failed"; why?: string };
type Result = { of: number; services?: string[]; added?: number; updated?: number; already_here?: number; went_on_here?: number; in_the_trash?: number;
                files?: number; skipped?: number; skipped_chats?: string[]; missing?: string[]; unreadable_files?: number;
                group_chats?: number; design_chats?: number; recordings?: number; large_files?: number;
                projects?: number; memory?: string;   // what Claude remembered about the person
                sent_gone?: number; sent_text?: number; made_gone?: number; links?: number };   // what the export itself leaves out
type Problem = { code: string; file?: string; people?: number };
type Step = { done?: number; of?: number; waiting?: boolean; result?: Result; problem?: Problem };

// Each JSON line of the answer as it comes; the last one back.
async function steps(res: Response, onStep: (s: Step) => void): Promise<Step | null> {
  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "", last: Step | null = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return last;
    const lines = (rest + value).split("\n");
    rest = lines.pop()!;
    for (const line of lines) if (line) onStep(last = JSON.parse(line));
  }
}

const PROBLEMS = { nothing: "importNoFiles", damaged: "importDamaged", password: "importPassword", nested: "importNested", too_large: "importTooLarge", only_a_list: "importOnlyList",
                   no_chats: "importNoChats", company: "importCompany", lost: "importLost", failed: "importFailed" } as const;

const size = (bytes: number) => bytes < 1 << 20 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / (1 << 20)).toFixed(1)} MB`;

export function ImportChatsDialog({ api, team, maxUpload, onDone, onClose }: {
  api: ChatApi["api"];
  team: boolean;       // a team workspace: its files are open to everyone in it, a person's chats are not
  maxUpload: number;   // MB a file
  onDone: () => void;  // the chat list and the files changed
  onClose: () => void;
}) {
  const [from, setFrom] = useState("claude");
  const [sent, setSent] = useState<Sent[]>([]);
  const [moved, setMoved] = useState<Record<string, number>>({});
  const [remembered, setRemembered] = useState<string[]>([]);   // the services whose memory was added before
  const [files, setFiles] = useState(!team);
  const [step, setStep] = useState<Step | null>(null);   // the import under way, then how it ended
  const [undo, setUndo] = useState<"ask" | "busy" | { removed: number; kept: number } | null>(null);
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null), stop = useRef<AbortController | null>(null);

  const look = () => api("/import-chats", { silent: true }).then((r) => r.json()).then((d) => {
    setMoved(d.moved);
    setRemembered(d.remembered ?? []);
    setSent((s) => [...s, ...d.files.filter((f: Sent) => !s.some((x) => x.name === f.name)).map((f: Sent) => ({ ...f, at: "ready" as const }))]);
  }).catch(() => {});
  useEffect(() => { look(); return () => stop.current?.abort(); }, []);   // eslint-disable-line react-hooks/exhaustive-deps

  const running = !!step && !step.result && !step.problem;
  const sending = sent.some((f) => f.at === "sending");
  const ready = sent.filter((f) => f.at === "ready");
  const close = () => { if (!running && !sending) onClose(); };   // a click beside the window doesn't end an import; × does
  useEscape(close);

  const add = async (list: FileList | File[]) => {
    const picked = [...list];
    if (!picked.length) return;
    setStep(null);
    const why = (f: File) => !/\.(zip|json)$/i.test(f.name) ? t("importNotZip") : f.size > maxUpload << 20 ? t("importTooBig").replace("{n}", String(maxUpload)) : undefined;
    const rows = picked.map((f): Sent => ({ name: f.name, size: f.size, at: why(f) ? "failed" : "sending", why: why(f) }));
    setSent((s) => [...s.filter((x) => !rows.some((r) => r.name === x.name)), ...rows]);
    for (const f of picked) {
      if (why(f)) continue;
      const at = await api(`/import-chats/${encodeURIComponent(f.name)}`, { method: "PUT", body: f, silent: true }).then(() => "ready" as const, () => "failed" as const);
      setSent((s) => s.map((x) => x.name === f.name ? { ...x, at, why: at === "failed" ? t("uploadFailed") : undefined } : x));
    }
  };
  const drop = (f: Sent) => {
    setSent((s) => s.filter((x) => x.name !== f.name));
    setStep(null);
    if (f.at === "ready") api(`/import-chats/${encodeURIComponent(f.name)}`, { method: "DELETE", silent: true }).catch(() => {});
  };

  const bring = async () => {
    const stopped = stop.current = new AbortController();
    setStep({});
    setUndo(null);
    track("import_chats_started", { files: ready.length, with_files: files });
    let last: Step | null = null;
    for (let i = 0; i < 4 && !last?.result && !last?.problem; i++) {   // a connection that broke: asked again, it goes on
      if (i) await new Promise((r) => setTimeout(r, 1000 * 2 ** i));
      if (stopped.signal.aborted) break;
      last = await api("/import-chats", { method: "POST", json: { files, lang: getLang() }, silent: true, signal: stopped.signal }).then((r) => steps(r, setStep)).catch(() => null);
    }
    if (stopped.signal.aborted) { onDone(); return; }
    if (!last?.result && !last?.problem) last = { problem: { code: "lost" } };
    setStep(last);
    track("import_chats_ended", { ok: !!last.result, problem: last.problem?.code, chats: last.result?.of, added: last.result?.added });
    if (last.result) setSent([]);
    onDone();
    look();
  };
  const takeBack = async () => {
    setUndo("busy");
    const got = await api("/import-chats", { method: "DELETE" }).then((r) => r.json()).catch(() => null);
    setUndo(got);
    track("import_chats_undone", { removed: got?.removed });
    onDone();
    look();
  };

  const here = Object.values(moved).reduce((a, b) => a + b, 0);
  const names = (list: string[]) => list.map((s) => SERVICES[s] ?? s).join(getLang() === "ar" ? " و" : " and ");
  return createPortal(
    <div dir={uiDir()}>
      <div className="fixed inset-0 z-[80] bg-black/40" onClick={close} />
      <div role="dialog" aria-label={t("importChats")} className="fixed inset-0 z-[80] flex flex-col overflow-y-auto bg-card p-5 text-sm text-foreground sm:inset-auto sm:left-1/2 sm:top-1/2 sm:max-h-[88vh] sm:w-[min(560px,94vw)] sm:-translate-x-1/2 sm:-translate-y-1/2 sm:rounded-2xl sm:border sm:border-border sm:shadow-2xl">
        <div className="mb-4 flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="font-display text-lg font-semibold">{t("importChats")}</h2>
            <p className="mt-0.5 text-muted-foreground">{t("importLead")}</p>
          </div>
          <button onClick={() => { stop.current?.abort(); onClose(); }} aria-label={t("close")} className="cursor-pointer rounded-lg p-1 text-muted-foreground hover:bg-secondary hover:text-foreground"><Icon name="x" className="size-5" /></button>
        </div>

        {running ? <Running step={step} /> : step?.result ? (
          <>
            <Outcome r={step.result} names={names} />
            {(step.result.services ?? []).map((s) => <Remembered key={s} api={api} service={s} found={s === "claude" ? step.result!.memory ?? "" : ""} before={remembered.includes(s)} />)}
            <button onClick={onClose} className={cn(BUTTON, "mt-5 self-end")}>{t("done")}</button>
          </>
        ) : (
          <>
            <div className="rounded-2xl border border-border bg-background p-4">
              <div className="mb-3 flex w-fit rounded-lg border border-border bg-secondary p-0.5">
                {Object.entries(SERVICES).map(([k, name]) => (
                  <button key={k} onClick={() => setFrom(k)} aria-pressed={from === k}
                          className={cn("cursor-pointer rounded-md px-3 py-1 text-xs transition-colors", from === k ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}>{name}</button>
                ))}
              </div>
              <ol className="list-decimal space-y-1.5 ps-5 leading-relaxed text-muted-foreground marker:text-muted-foreground/60">
                {(from === "claude" ? ["importClaude1", "importClaude2", "importClaude3"] as const : ["importChatgpt1", "importChatgpt2", "importChatgpt3"] as const).map((k) => <li key={k}>{t(k)}</li>)}
              </ol>
            </div>

            <button onClick={() => input.current?.click()}
                    onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
                    onDrop={(e) => { e.preventDefault(); setOver(false); add(e.dataTransfer.files); }}
                    className={cn("mt-3 flex w-full cursor-pointer flex-col items-center gap-1.5 rounded-2xl border border-dashed px-4 py-6 transition-colors",
                                  over ? "border-foreground bg-secondary" : "border-border hover:bg-secondary/50")}>
              <Icon name="upload" className="size-5 text-muted-foreground" />
              <span className="font-medium">{t("importChoose")}</span>
              <span className="text-xs text-muted-foreground">{t("importChooseSub").replace("{n}", String(maxUpload))}</span>
            </button>
            <input ref={input} type="file" multiple accept=".zip,.json" hidden data-testid="import-files"
                   onChange={(e) => { const list = [...(e.target.files ?? [])]; e.target.value = ""; add(list); }} />

            {sent.length > 0 && (
              <ul className="mt-3 divide-y divide-border rounded-2xl border border-border bg-background px-3">
                {sent.map((f) => (
                  <li key={f.name} className="flex items-center gap-3 py-2.5">
                    {f.at === "sending" ? <span className="size-4 shrink-0 animate-spin rounded-full border-2 border-border border-t-foreground" />
                      : <Icon name={f.at === "ready" ? "check" : "x"} className={cn("size-4 shrink-0", f.at === "ready" ? "text-emerald-600" : "text-red-500")} />}
                    <span className="min-w-0 flex-1">
                      <bdi className="block truncate">{f.name}</bdi>
                      {f.why && <span className="block text-xs text-red-500">{f.why}</span>}
                    </span>
                    <span className="shrink-0 text-xs text-muted-foreground" dir="ltr">{size(f.size)}</span>
                    {f.at !== "sending" && <button onClick={() => drop(f)} aria-label={t("remove")} className="cursor-pointer text-muted-foreground hover:text-foreground"><Icon name="x" className="size-4" /></button>}
                  </li>
                ))}
              </ul>
            )}

            {step?.problem && (
              <p role="alert" className="mt-3 rounded-2xl bg-red-500/10 px-4 py-3 leading-relaxed text-red-600 dark:text-red-400">
                {t(PROBLEMS[step.problem.code as keyof typeof PROBLEMS] ?? "importFailed").replace("{file}", `\u2068${step.problem.file ?? ""}\u2069`).replace("{n}", String(step.problem.people ?? ""))}
              </p>
            )}

            <label className="mt-4 flex cursor-pointer items-start gap-3">
              <input type="checkbox" checked={files} onChange={(e) => setFiles(e.target.checked)} className="mt-0.5 size-4 accent-foreground" />
              <span>{t("importWithFiles")}<span className="block text-xs leading-relaxed text-muted-foreground">{t(team ? "importWithFilesTeam" : "importWithFilesSub")}</span></span>
            </label>

            {Object.keys(moved).filter((s) => moved[s] > 0).map((s) => <Remembered key={s} api={api} service={s} later before={remembered.includes(s)} />)}

            <div className="mt-5 flex items-center justify-between gap-3">
              <span className="min-w-0 text-xs text-muted-foreground">
                {undo && typeof undo === "object" ? <>{tn("importRemoved", undo.removed)}{undo.kept > 0 && <> {tn("importKept", undo.kept)}</>}</>
                  : here > 0 && (undo === "ask" ? (
                    <>{tn("importUndoAsk", here)}{" "}
                      <button onClick={takeBack} className="cursor-pointer font-medium text-red-500">{t("importToTrash")}</button>{" · "}
                      <button onClick={() => setUndo(null)} className="cursor-pointer">{t("cancel")}</button></>
                  ) : undo === "busy" ? t("loading") : (
                    <>{tn("importHere", here).replace("{name}", names(Object.keys(moved)))}{" "}
                      <button onClick={() => setUndo("ask")} className="cursor-pointer underline underline-offset-2 hover:text-foreground">{t("importUndo")}</button></>
                  ))}
              </span>
              <button onClick={bring} disabled={!ready.length || sending} className={BUTTON}>{t("importStart")}</button>
            </div>
          </>
        )}
      </div>
    </div>,
    document.body,
  );
}

const BUTTON = "shrink-0 cursor-pointer rounded-full bg-foreground px-5 py-2 text-sm font-medium text-background transition hover:opacity-80 disabled:cursor-default disabled:opacity-40";

function Running({ step }: { step: Step }) {
  const { done = 0, of = 0 } = step;
  return (
    <div className="rounded-2xl border border-border bg-background px-4 py-6">
      <p className="font-medium" aria-live="polite">{step.waiting ? t("importWaiting") : of ? t("importProgress").replace("{done}", String(done)).replace("{of}", String(of)) : t("importReading")}</p>
      <div role="progressbar" aria-valuemin={0} aria-valuemax={of || undefined} aria-valuenow={of ? done : undefined} className="mt-3 h-1.5 overflow-hidden rounded-full bg-secondary">
        <div className={cn("h-full rounded-full bg-foreground transition-[width] duration-300", !of && "w-1/4 animate-pulse")} style={of ? { width: `${Math.min(100, (done / of) * 100)}%` } : undefined} />
      </div>
      <p className="mt-3 text-xs text-muted-foreground">{t("importKeepOpen")}</p>
    </div>
  );
}

// How it ended: what is here, then only what the person may miss.
function Outcome({ r, names }: { r: Result; names: (list: string[]) => string }) {
  const comma = getLang() === "ar" ? "، " : ", ";
  const here = (r.added ?? 0) + (r.updated ?? 0) + (r.already_here ?? 0) + (r.went_on_here ?? 0);
  const before = (r.already_here ?? 0) + (r.went_on_here ?? 0);
  const left = ([["importGroupChats", r.group_chats], ["importDesignChats", r.design_chats], ["importRecordings", r.recordings], ["importLargeFiles", r.large_files]] as const)
    .filter(([, n]) => n).map(([k, n]) => `${t(k)} (${n})`);
  const lines = [
    before > 0 && tn("importBefore", before),
    !!r.files && tn("importFiles", r.files).replace("{name}", names(r.services ?? [])),
    !!r.projects && tn("importProjects", r.projects),
    !!r.in_the_trash && tn("importTrashed", r.in_the_trash),
    !!r.skipped && `${tn("importSkipped", r.skipped)} ${(r.skipped_chats ?? []).filter(Boolean).map((c) => `«\u2068${c}\u2069»`).join(comma)}`,
    !!r.missing?.length && `${t("importMissing")} ${r.missing.map((f) => `\u2068${f}\u2069`).join(comma)}`,
    !!r.unreadable_files && t("importCutOff"),
    left.length > 0 && `${t("importNotMoved")} ${left.join(comma)}`,
  ].filter(Boolean) as string[];
  const gone = [
    !!r.sent_gone && tn("importSentGone", r.sent_gone),
    !!r.sent_text && tn("importSentText", r.sent_text),
    !!r.made_gone && tn("importMadeGone", r.made_gone),
    !!r.links && tn("importLinks", r.links),
  ].filter(Boolean) as string[];
  return (
    <div className="rounded-2xl border border-border bg-background px-4 py-5" role="status">
      <p className="flex items-center gap-2 text-base font-medium"><Icon name="check" className="size-5 shrink-0 text-emerald-600" />{tn("importDone", here)}</p>
      {lines.length > 0 && <ul className="mt-3 space-y-1.5 leading-relaxed text-muted-foreground">{lines.map((l) => <li key={l}>{l}</li>)}</ul>}
      {gone.length > 0 && (
        <div className="mt-4 border-t border-border pt-3 leading-relaxed">
          <p className="font-medium">{t("importGone")}</p>
          <ul className="mt-1 list-disc space-y-1 ps-5 text-muted-foreground marker:text-muted-foreground/60">{gone.map((l) => <li key={l}>{l}</li>)}</ul>
        </div>
      )}
    </div>
  );
}

const MEMORY_MAX = 20_000;   // import_chats.REMEMBERED

// What the other assistant remembered about the person. It would shape every answer here, so they read it and add it
// themselves; an export without it leaves a place to paste it, there later too for one whose chats are already here.
function Remembered({ api, service, found = "", later, before }: { api: ChatApi["api"]; service: string; found?: string; later?: boolean; before: boolean }) {
  const [text, setText] = useState(found);
  const [open, setOpen] = useState(!!found);
  const [at, setAt] = useState<"busy" | "failed" | "added" | "off" | null>(null);
  const say = (k: Parameters<typeof t>[0]) => t(k).replace(/\{name\}/g, SERVICES[service] ?? service);
  const long = text.trim().length > MEMORY_MAX;
  const add = async () => {
    setAt("busy");
    const got = await api("/import-chats/memory", { method: "POST", json: { service, text: text.trim() }, silent: true }).then((r) => r.json()).catch(() => null);
    setAt(!got ? "failed" : got.off ? "off" : "added");
    if (got) track("import_chats_memory_added", { service, pasted: !found });
  };
  if (at === "added" || at === "off") return (
    <p className="mt-3 flex items-start gap-2 rounded-2xl border border-border bg-background px-4 py-3 leading-relaxed" aria-live="polite">
      <Icon name="check" className="mt-0.5 size-4 shrink-0 text-emerald-600" /><span>{say("importMemoryAdded")}{at === "off" && <> {t("importMemoryOff")}</>}</span>
    </p>
  );
  if (!open) return (
    <p className="mt-3 px-1 text-xs leading-relaxed text-muted-foreground">
      {say(before ? "importMemoryBefore" : later ? "importMemoryHere" : "importMemoryNone")}{" "}
      <button onClick={() => setOpen(true)} className="cursor-pointer underline underline-offset-2 hover:text-foreground">{t("importMemoryPaste")}</button>
    </p>
  );
  return (
    <section aria-label={say("importMemory")} className="mt-3 rounded-2xl border border-border bg-background p-4">
      <h3 className="font-medium">{say("importMemory")}</h3>
      <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">{!found && <>{say("importMemoryHow")} </>}{t("importMemorySub")}{before && <> {say("importMemoryAgain")}</>}</p>
      <textarea value={text} onChange={(e) => { setText(e.target.value); setAt(null); }} rows={found ? 8 : 5} dir="auto" aria-label={say("importMemory")}
                className="mt-3 block w-full resize-y rounded-xl border border-border bg-transparent px-3 py-2.5 leading-relaxed focus:border-foreground/25 focus:outline-none" />
      <div className="mt-3 flex items-center justify-between gap-3">
        <span role={long || at === "failed" ? "alert" : undefined} className="min-w-0 text-xs text-red-500">{long ? t("importMemoryLong").replace("{n}", MEMORY_MAX.toLocaleString("en")) : at === "failed" ? t("saveFailed") : ""}</span>
        <button onClick={add} disabled={!text.trim() || long || at === "busy"} className={cn(BUTTON, "bg-secondary text-foreground")}>{t("importMemoryAdd")}</button>
      </div>
    </section>
  );
}
