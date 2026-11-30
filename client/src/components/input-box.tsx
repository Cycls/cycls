import React, { useState, useEffect, useRef } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { t, getLang, setLang } from "../lib/i18n";
import { track } from "../lib/analytics";
import { Icon } from "./icon";
import { cn } from "../lib/utils";
import { ConnectorIcon, Switch, connectorLabel, type Connector } from "./connectors-dialog";
import { AgentMark, Face } from "./file-details";

// `person`: in a team chat, a member, everyone (`all`) or (no id) the agent itself.
export type MentionHit = { name: string; path: string; connector?: Connector; person?: { id: string; name: string; image?: string; logo?: string } };
const hitKind = (h: MentionHit) => (h.person ? "teamChats" : h.connector ? "connectors" : "files");   // its group's heading
import { AttachmentBody } from "./attachment-body";
import { LiveWaveform } from "./live-waveform";
import { Quoted } from "./message";
import { extTint } from "./canvas-utils";
import type { Attachment } from "../hooks/use-chat";
import type { DesignSelection } from "./design-editor-view";
import { SelectionChip } from "./selection-chip";
import { dirOf } from "../lib/bidi";

const MENTION_DEBOUNCE_MS = 150;

// `(?:^|\s)` not `\b`: \b matches between the "f" and "@" of "mf@cycls.com" and
// would open the picker on every email address. Spaces are allowed in the query
// so multi-word filenames are searchable; a double space ends the session.
export function mentionAt(value: string, caret: number) {
  const m = value.slice(0, caret).match(/(?:^|\s)@([^\n@]{0,64})$/);
  if (!m || m[1].includes("  ")) return null;
  return { query: m[1], start: caret - m[1].length - 1 };
}

// A dead session swallows anything that extends the query it died on. A blank
// dead query therefore shuts the session outright — correct for Esc, fatal if
// reached by searching "".
export const mentionSuppressed = (
  mention: { start: number; query: string } | null,
  dead: { start: number; query: string } | null,
) => !!(mention && dead && mention.start === dead.start && mention.query.startsWith(dead.query));

// Render composer text with inserted file mentions and connector pills painted in place. Lives behind a
// transparent textarea as an aligned backdrop — a <textarea> can't style substrings itself — so only
// colour may change here: padding or weight would shift the text off the real caret.
function highlightMentions(text: string, mentions: string[], pills: string[]) {
  const all = [...new Set([...pills, ...mentions])].sort((a, b) => b.length - a.length);  // longest first
  if (!all.length) return text;
  const re = new RegExp(`(${all.map((m) => m.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "g");
  return text.split(re).map((p, i) =>
    pills.includes(p) ? <span key={i} className="rounded-full bg-[#3171F6]/15 text-[#3171F6]">{p}</span>
      : mentions.includes(p) ? <span key={i} className="rounded bg-muted">{p}</span>
      : <span key={i}>{p}</span>,
  );
}

export function InputBox({
  textareaRef,
  input,
  setInput,
  handleKeyDown,
  handleSubmit,
  isStreaming,
  working,
  onStop,
  onOpenFilePicker,
  onOpenFiles,
  attachments,
  onRemoveFile,
  listening,
  transcribing,
  micAnalyser,
  startMic,
  stopMic,
  cancelMic,
  voice,
  onFilesAdded,
  onMentionSearch,
  connectors,
  onOpenConnectors,
  onOpenSkills,
  onToggleConnector,
  onAddConnector,
  placeholder,
  selection,
  onAddSelection,
  onRemoveSelection,
  held,
  onCancelHeld,
  reply,
  onCancelReply,
}: {
  textareaRef: React.RefObject<HTMLTextAreaElement | null>;
  input: string;
  setInput: (v: string) => void;
  handleKeyDown: (e: React.KeyboardEvent<HTMLTextAreaElement>) => void;
  handleSubmit: (overrideText?: string) => void;
  isStreaming: boolean;
  working?: "background";   // running with no stream attached
  onStop: () => void;
  onOpenFilePicker?: () => void;
  onOpenFiles?: () => void;
  attachments?: Attachment[];
  onRemoveFile?: (index: number) => void;
  selection?: DesignSelection | null;   // attached with "Add selection": sent with the message
  onAddSelection?: () => void;          // a design is open with something selected
  onRemoveSelection?: () => void;
  listening: boolean;
  transcribing: boolean;
  micAnalyser?: AnalyserNode | null;   // the mic's live level while recording
  startMic: () => void;
  stopMic: (send?: boolean) => void;
  cancelMic: () => void;
  voice?: boolean;
  onFilesAdded?: (files: File[]) => void;
  onMentionSearch?: (query: string) => Promise<MentionHit[]>;
  connectors?: Connector[];
  onOpenConnectors?: () => void;
  onOpenSkills?: () => void;
  onToggleConnector?: (c: Connector, on: boolean) => void;   // the person's own on/off, kept across chats
  onAddConnector?: (c: Connector) => void;
  placeholder?: string;
  held?: boolean;               // send was pressed while a file uploads: it goes when the uploads finish
  onCancelHeld?: () => void;
  reply?: { name: string; text: string } | null;   // a team chat's message this one answers
  onCancelReply?: () => void;
}) {
  const [dragOver, setDragOver] = useState(false);

  const sendable = !!input.trim() || !!attachments?.length;   // a file goes on its own too

  // ---- @-mention file picker ----
  const [mention, setMention] = useState<{ query: string; start: number } | null>(null);
  // The query that came back with nothing, and the "@" it belonged to. Anything
  // extending it is dead too, so typing a sentence containing "@" costs one
  // request rather than one per character — but backspacing to a shorter query
  // that did have hits revives the picker. An empty query means the whole
  // session is shut (Esc).
  const [dead, setDead] = useState<{ start: number; query: string } | null>(null);
  const [results, setResults] = useState<MentionHit[]>([]);
  const [activeIdx, setActiveIdx] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {   // the row the arrow keys moved to stays in view
    listRef.current?.querySelector<HTMLElement>(`[data-i="${activeIdx}"]`)?.scrollIntoView?.({ block: "nearest" });
  }, [activeIdx]);
  const [mentions, setMentions] = useState<string[]>([]);   // inserted paths → highlighted
  const [pills, setPills] = useState<string[]>([]);         // inserted @Connector tokens → painted as pills
  const backdropRef = useRef<HTMLDivElement>(null);

  // Drop highlights whose text no longer appears (edited/sent). Deleting the token is how a pill is removed.
  useEffect(() => {
    setMentions((ms) => ms.filter((m) => input.includes(m)));
    setPills((ps) => ps.filter((p) => input.includes(p)));
  }, [input]);

  const detectMention = (value: string, caret: number) => {
    const next = mentionAt(value, caret);
    setMention((prev) =>
      !next ? null
        : prev && prev.start === next.start && prev.query === next.query ? prev
        : next);
  };

  const suppressed = mentionSuppressed(mention, dead);

  useEffect(() => {
    if (!mention || suppressed) setResults([]);
  }, [mention, suppressed]);

  useEffect(() => {
    if (!mention || suppressed || !onMentionSearch) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      onMentionSearch(mention.query).then((r) => {
        if (cancelled) return;
        setResults(r);
        setActiveIdx(0);
        // Only a query that actually searched for something may latch. Latching
        // on "" would suppress the whole session, since every query extends it.
        if (!r.length && mention.query.trim()) setDead({ start: mention.start, query: mention.query });
      });
    }, MENTION_DEBOUNCE_MS);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [mention?.query, mention?.start, suppressed, onMentionSearch]);

  const selectMention = (hit: MentionHit) => {
    if (!mention) return;
    const caret = textareaRef.current?.selectionStart ?? input.length;
    if (hit.connector || hit.person) {   // a scope or a name, not content: the token stays in the line, painted as a pill
      const token = `@${hit.name}`;
      setInput(input.slice(0, mention.start) + token + " " + input.slice(caret));
      setPills((ps) => (ps.includes(token) ? ps : [...ps, token]));
      if (hit.connector) onAddConnector?.(hit.connector);
      setDead(null); setMention(null); setResults([]);
      const at = mention.start + token.length + 1;
      requestAnimationFrame(() => {
        textareaRef.current?.focus();
        textareaRef.current?.setSelectionRange(at, at);
      });
      return;
    }
    const file = hit;
    const next = input.slice(0, mention.start) + file.path + " " + input.slice(caret);
    setInput(next);
    setMentions((ms) => (ms.includes(file.path) ? ms : [...ms, file.path]));
    setDead(null);
    setMention(null);
    setResults([]);
    const pos = mention.start + file.path.length + 1;
    requestAnimationFrame(() => {
      textareaRef.current?.focus();
      textareaRef.current?.setSelectionRange(pos, pos);
    });
  };

  const onChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    setInput(e.target.value);
    detectMention(e.target.value, e.target.selectionStart ?? e.target.value.length);
  };

  const onSelect = (e: React.SyntheticEvent<HTMLTextAreaElement>) => {
    const el = e.currentTarget;
    detectMention(el.value, el.selectionStart ?? el.value.length);
  };

  // Intercept nav keys while the picker is open; otherwise normal handling.
  const onKeyDownInternal = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (mention && results.length) {
      if (e.key === "ArrowDown") { e.preventDefault(); setActiveIdx((i) => (i + 1) % results.length); return; }
      if (e.key === "ArrowUp") { e.preventDefault(); setActiveIdx((i) => (i - 1 + results.length) % results.length); return; }
      if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); selectMention(results[activeIdx]); return; }
      if (e.key === "Escape") { e.preventDefault(); setDead({ start: mention.start, query: "" }); setMention(null); return; }
    }
    handleKeyDown(e);
  };

  // Paste images / files from the clipboard → attach them.
  const onPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    if (!onFilesAdded) return;
    const files = Array.from(e.clipboardData.items)
      .filter((it) => it.kind === "file")
      .map((it) => it.getAsFile())
      .filter((f): f is File => !!f);
    if (files.length) { e.preventDefault(); onFilesAdded(files); }
  };

  return (
    <motion.div
      layoutId="chat-input"
      // A flat light grey (dark grey in the dark), no line until you type
      className={`border rounded-3xl p-2 cursor-text transition-colors duration-200 bg-[#f2f2f2] hover:bg-[#ededed] dark:bg-[#1e1e1e] dark:hover:bg-[#232323] ${dragOver ? "border-primary" : "border-transparent focus-within:border-black/10 dark:focus-within:border-white/[.12]"}`}
      onClick={() => textareaRef.current?.focus()}
      transition={{ type: "spring", stiffness: 200, damping: 25 }}
      onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
      onDragLeave={() => setDragOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragOver(false);
        if (onFilesAdded && e.dataTransfer.files.length) {
          onFilesAdded(Array.from(e.dataTransfer.files));
        }
      }}
    >
      {reply && <div className="mb-1.5"><Quoted name={reply.name} text={reply.text} onClose={onCancelReply} /></div>}
      {/* File previews */}
      <AnimatePresence initial={false}>
        {attachments && attachments.length > 0 && (
          <motion.div
            key="files-list"
            initial={{ height: 0 }}
            animate={{ height: "auto" }}
            exit={{ height: 0 }}
            transition={{ type: "spring", duration: 0.2, bounce: 0 }}
            className="overflow-hidden"
          >
            <div className="flex flex-row overflow-x-auto px-2 pt-3 pb-2 gap-2">
              <AnimatePresence initial={false}>
                {attachments.map((file, index) => (
                  <motion.div
                    key={file.name + index}
                    initial={{ width: 0, opacity: 0 }}
                    animate={{ width: 180, opacity: 1 }}
                    exit={{ width: 0, opacity: 0 }}
                    transition={{ type: "spring", duration: 0.2, bounce: 0 }}
                    className="relative shrink-0"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <div className={`flex w-full items-center gap-3 rounded-2xl p-2 pr-3 transition-colors border ${file.status === "error" ? "border-red-400/60 bg-red-50 dark:bg-red-950/20" : "border-border bg-background hover:bg-secondary/50"}`}>
                      <AttachmentBody attachment={file} />
                    </div>
                    {onRemoveFile && (
                      <button
                        type="button"
                        onClick={() => onRemoveFile(index)}
                        className="absolute top-0 right-0 z-10 flex size-5 translate-x-1/4 -translate-y-1/4 items-center justify-center rounded-full border-2 border-background bg-foreground text-background transition cursor-pointer"
                        aria-label="Remove file"
                      >
                        <Icon name="x" className="size-3" strokeWidth={2.5} />
                      </button>
                    )}
                  </motion.div>
                ))}
              </AnimatePresence>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* A send held for an upload — says so, and can be taken back */}
      {held && (
        <div role="status" data-testid="held-send" dir={getLang() === "ar" ? "rtl" : "ltr"}
             className="flex items-center gap-2 px-3 pb-1 text-xs text-muted-foreground">
          <span>{t("sendsAfterUpload")}</span>
          {onCancelHeld && (
            <button type="button" onClick={onCancelHeld}
                    className="cursor-pointer underline-offset-2 hover:text-foreground hover:underline">
              {t("cancel")}
            </button>
          )}
        </div>
      )}

      {/* Design selection chip, or "Add selection" */}
      {(selection || onAddSelection) && (
        <div className="flex flex-wrap items-center gap-2 px-3 pt-3" onClick={(e) => e.stopPropagation()}>
          {selection ? (
            <SelectionChip selection={selection} onRemove={onRemoveSelection} />
          ) : (
            <button type="button" onClick={onAddSelection} title={t("addSelectionHint")} data-testid="add-selection"
                    className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-dashed border-border px-2.5 py-1 text-xs text-muted-foreground hover:bg-secondary/60 hover:text-foreground">
              <svg className="size-3.5" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" d="M4 4l7 17 2.5-7.5L21 11 4 4z" />
              </svg>
              {t("addSelection")}
            </button>
          )}
        </div>
      )}

      <div className="relative">
        {/* @-mention file picker — floats above the textarea */}
        <AnimatePresence>
          {mention && results.length > 0 && (
            <motion.div
              initial={{ opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: 6 }}
              transition={{ duration: 0.12 }}
              dir="ltr"
              onClick={(e) => e.stopPropagation()}
              ref={listRef}
              className="absolute bottom-full left-2 right-2 mb-2 z-50 max-h-56 overflow-y-auto rounded-xl border border-border bg-background shadow-lg py-1"
            >
              {results.map((f, i) => (
                <React.Fragment key={f.person ? `p:${f.person.id || f.name}` : f.connector ? `c:${f.connector.name}` : f.path}>
                  {(i === 0 || hitKind(results[i - 1]) !== hitKind(f)) && (
                    <div className="px-3 pb-1 pt-1 text-[10px] font-medium uppercase tracking-wide text-muted-foreground/70">{t(hitKind(f))}</div>
                  )}
                  <button
                    type="button"
                    data-i={i}
                    onMouseEnter={() => setActiveIdx(i)}
                    onMouseDown={(e) => { e.preventDefault(); selectMention(f); }}
                    className={`flex w-full items-center gap-2 px-3 py-1.5 text-sm cursor-pointer ${i === activeIdx ? "bg-secondary text-foreground" : "text-muted-foreground hover:bg-secondary/60"}`}
                  >
                    {f.person
                      ? (!f.person.id ? <AgentMark logo={f.person.logo} size={18} />
                        : f.person.id === "all" ? <span className="flex size-[18px] items-center justify-center rounded-full bg-secondary text-[10px] font-semibold text-foreground">@</span>
                        : <Face c={{ by: f.person, at: "" }} size={18} />)
                      : f.connector
                      ? <ConnectorIcon c={f.connector} className="size-4" />
                      : <span className="size-1.5 shrink-0 rounded-full" style={{ backgroundColor: extTint(f.name) || "var(--color-muted-foreground)" }} />}
                    <span className="truncate">
                      {!f.connector && !f.person && f.path.lastIndexOf("/") >= 0 && (
                        <span className="text-muted-foreground/60">{f.path.slice(0, f.path.lastIndexOf("/") + 1)}</span>
                      )}
                      {f.name}
                    </span>
                  </button>
                </React.Fragment>
              ))}
            </motion.div>
          )}
        </AnimatePresence>

        {/* Backdrop that paints the mention highlights, aligned behind the
            transparent-background textarea. Same box metrics so text lines up. */}
        <div
          ref={backdropRef}
          aria-hidden
          dir={input ? dirOf(input) : getLang() === "ar" ? "rtl" : "ltr"}
          className="pointer-events-none absolute inset-0 z-0 overflow-hidden whitespace-pre-wrap break-words px-3 py-2.5 leading-6 text-transparent"
        >
          {highlightMentions(input, mentions, pills)}
        </div>
        <textarea
          ref={textareaRef}
          dir={input ? dirOf(input) : getLang() === "ar" ? "rtl" : "ltr"}
          value={input}
          onChange={onChange}
          onSelect={onSelect}
          onKeyDown={onKeyDownInternal}
          onPaste={onPaste}
          onScroll={(e) => { if (backdropRef.current) backdropRef.current.scrollTop = e.currentTarget.scrollTop; }}
          placeholder={working === "background" ? t("workingInBackground") : (placeholder || t("sendMessage"))}
          rows={1}
          className="relative z-10 w-full min-h-[44px] max-h-[240px] resize-none bg-transparent px-3 py-2.5 leading-6 text-foreground placeholder:text-muted-foreground focus:outline-none overflow-y-auto"
        />
      </div>

      {/* Actions row: paperclip left, send right */}
      <div className="flex items-center justify-between px-1 pt-1" dir="ltr">
        <div className="relative flex items-center gap-0.5">
          {(onOpenFilePicker || onOpenFiles) && (
            <AttachMenu onOpenFilePicker={onOpenFilePicker} onOpenFiles={onOpenFiles} connectors={connectors} onOpenConnectors={onOpenConnectors} onOpenSkills={onOpenSkills} onToggleConnector={onToggleConnector} />
          )}
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              const next = getLang() === "en" ? "ar" : "en";
              setLang(next);
              track("language_changed", { to: next, source: "composer" });
            }}
            className="flex h-8 cursor-pointer items-center justify-center rounded-full px-2.5 text-xs font-semibold text-muted-foreground transition hover:bg-secondary hover:text-foreground"
            aria-label="Toggle language"
          >
            {getLang() === "en" ? "عربي" : "En"}
          </button>
        </div>
        {voice && (listening || transcribing) ? (
          // As the phone app: ✕ drops the recording, ■ puts its words after what is typed, ↑ sends the two together.
          // What is typed stays in view and editable, and the row stays while the words come back.
          <div className="flex min-w-0 flex-1 items-center justify-end gap-2 ps-3">
            <button type="button" onClick={(e) => { e.stopPropagation(); cancelMic(); }} aria-label="Discard recording"
                    className="flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full bg-secondary text-foreground transition hover:opacity-80">
              <Icon name="x" />
            </button>
            {transcribing ? (
              <div className="flex h-8 min-w-0 max-w-56 flex-1 items-center justify-center text-muted-foreground">
                <svg className="size-4 animate-spin" viewBox="0 0 24 24" fill="none">
                  <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="3" />
                  <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
                </svg>
              </div>
            ) : micAnalyser ? <LiveWaveform analyser={micAnalyser} className="h-8 min-w-0 max-w-56 flex-1 text-foreground" /> : null}
            <button type="button" onClick={(e) => { e.stopPropagation(); stopMic(); }} disabled={transcribing} aria-label="Stop recording"
                    className="flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full bg-secondary text-foreground transition hover:opacity-80 disabled:cursor-default disabled:opacity-40">
              <svg className="size-3.5" viewBox="0 0 24 24" fill="currentColor"><rect x="5" y="5" width="14" height="14" rx="2.5" /></svg>
            </button>
            <button type="button" onClick={(e) => { e.stopPropagation(); stopMic(true); }} disabled={transcribing} aria-label="Send"
                    className="flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full bg-foreground text-background transition hover:opacity-80 disabled:cursor-default disabled:opacity-40">
              <svg className="size-5" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" d="M5 12l7-7 7 7M12 5v14" />
              </svg>
            </button>
          </div>
        ) : (
        <div className="flex items-center gap-1">
          {voice && <MicButton listening={listening} transcribing={transcribing} onStart={startMic} onStop={stopMic} onCancel={cancelMic} />}
          {/* A filled composer stays sendable mid-run — the message queues and
              fires when the reply finishes — so send and stop sit side by
              side while streaming. Empty composer, streaming: stop only.
              While a file uploads, send stays pressable too: it holds the
              message until the uploads finish. Held, it spins; pressing it
              again changes nothing. */}
          {(!isStreaming || sendable) && (
            <button
              type="button"
              onClick={(e) => { e.stopPropagation(); handleSubmit(); }}
              disabled={!sendable}
              className={`flex size-8 items-center justify-center rounded-full transition disabled:opacity-30 ${isStreaming ? "border border-border text-foreground" : "bg-foreground text-background"} ${held ? "cursor-default opacity-60" : isStreaming ? "cursor-pointer hover:bg-secondary" : "cursor-pointer hover:opacity-80"}`}
              aria-label={held ? t("sendsAfterUpload") : isStreaming ? t("queueMessage") : "Send"}
              title={held ? t("sendsAfterUpload") : isStreaming ? t("queueMessage") : undefined}
            >
              {held ? (
                <svg className="size-4 animate-spin" viewBox="0 0 24 24" fill="none">
                  <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="3" />
                  <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
                </svg>
              ) : (
                <svg className="size-5" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" d="M5 12l7-7 7 7M12 5v14" />
                </svg>
              )}
            </button>
          )}
          {isStreaming && (
            <button
              type="button"
              onClick={(e) => { e.stopPropagation(); onStop(); }}
              className="flex size-8 items-center justify-center rounded-full bg-foreground text-background hover:opacity-80 transition cursor-pointer"
              aria-label="Stop"
            >
              <svg className="size-5" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2" /></svg>
            </button>
          )}
        </div>
        )}
      </div>
    </motion.div>
  );
}

function MicButton({ listening, transcribing, onStart, onStop, onCancel }: { listening: boolean; transcribing: boolean; onStart: () => void; onStop: () => void; onCancel: () => void }) {
  return (
    <button
      type="button"
      onClick={(e) => { e.stopPropagation(); transcribing ? onCancel() : listening ? onStop() : onStart(); }}
      className={`flex size-8 items-center justify-center rounded-full transition ${listening ? "bg-foreground text-background animate-pulse cursor-pointer" : transcribing ? "text-muted-foreground hover:text-foreground cursor-pointer" : "text-muted-foreground hover:text-foreground hover:bg-secondary cursor-pointer"}`}
      aria-label={listening ? "Stop recording" : transcribing ? "Cancel transcription" : "Start recording"}
    >
      <svg className={`size-5${transcribing ? " animate-pulse [animation-duration:0.9s]" : ""}`} fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
        <path strokeLinecap="round" strokeLinejoin="round" d="M12 1a3 3 0 00-3 3v8a3 3 0 006 0V4a3 3 0 00-3-3z" />
        <path strokeLinecap="round" strokeLinejoin="round" d="M19 10v2a7 7 0 01-14 0v-2" />
        <line x1="12" y1="19" x2="12" y2="23" strokeLinecap="round" />
        <line x1="8" y1="23" x2="16" y2="23" strokeLinecap="round" />
      </svg>
    </button>
  );
}

function AttachMenu({ onOpenFilePicker, onOpenFiles, connectors, onOpenConnectors, onOpenSkills, onToggleConnector }: {
  onOpenFilePicker?: () => void; onOpenFiles?: () => void; connectors?: Connector[]; onOpenConnectors?: () => void; onOpenSkills?: () => void;
  onToggleConnector?: (c: Connector, on: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const btnClass = "flex size-8 cursor-pointer items-center justify-center rounded-2xl text-muted-foreground transition hover:bg-secondary/80 hover:text-foreground";
  const item = "flex w-full items-center gap-2.5 px-3 py-2 text-sm text-muted-foreground hover:text-foreground hover:bg-secondary/80 transition-colors cursor-pointer";
  const pick = (fn?: () => void) => (e: React.MouseEvent) => { e.stopPropagation(); setOpen(false); fn?.(); };

  if (!onOpenFiles && !onOpenConnectors && !onOpenSkills) {
    return onOpenFilePicker ? (
      <button type="button" onClick={(e) => { e.stopPropagation(); onOpenFilePicker(); }} className={btnClass} aria-label="Attach file">
        <Icon name="paperclip" className="size-5" />
      </button>
    ) : null;
  }

  return (
    <>
      <button type="button" onClick={(e) => { e.stopPropagation(); setOpen(!open); }} className={btnClass} aria-label="Add">
        <Icon name="plus" className="size-5" />
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className="absolute start-0 bottom-full z-50 mb-2 w-52 rounded-lg border border-border bg-background shadow-lg py-1">
            {onOpenFilePicker && <button onClick={pick(onOpenFilePicker)} className={item}><Icon name="upload" className="size-4" />{t("uploadFile")}</button>}
            {onOpenFiles && <button onClick={pick(onOpenFiles)} className={item}><Icon name="folder" className="size-4" />{t("browseFiles")}</button>}
            {onOpenConnectors && (
              <>
                <div className="my-1 border-t border-border" />
                {/* Off keeps the connection and keeps the tools out of every turn, until it is switched back on. */}
                {connectors?.map((c) => (
                  <div key={c.name} className="flex items-center gap-2.5 px-3 py-2 text-sm text-foreground">
                    <ConnectorIcon c={c} className={cn("size-4", !c.on && "opacity-40")} />
                    <span className={cn("min-w-0 flex-1 truncate", !c.on && "text-muted-foreground")}>{connectorLabel(c)}</span>
                    <Switch on={c.on} onChange={(on) => onToggleConnector?.(c, on)} />
                  </div>
                ))}
                <button onClick={pick(onOpenConnectors)} className={item}>
                  <Icon name="link" className="size-4" />{t("manageConnectors")}<Icon name="chevron-right" className="ms-auto size-3.5" />
                </button>
              </>
            )}
            {onOpenSkills && (
              <button onClick={pick(onOpenSkills)} className={item}>
                <Icon name="star" className="size-4" />{t("skills")}<Icon name="chevron-right" className="ms-auto size-3.5" />
              </button>
            )}
          </div>
        </>
      )}
    </>
  );
}
