import { useState, useCallback, useEffect, useRef } from "react";
import { useApi, reasonOf } from "./use-api";
import { encPath } from "./use-files";
import type { DesignSelection } from "../components/design-editor-view";
import { track } from "../lib/analytics";
import { webSearchEnabled, autoApprove } from "../lib/utils";
import { useToast } from "../lib/toast";
import { fetchAuthed } from "./use-auth-headers";
import { reference, calloutText } from "../lib/errors";
import { someoneHere } from "../lib/here";

// The connection as the composer's banner shows it. `held` is what waits on it: a send that never left (it
// goes again) or a run that kept going without us (it is read back). `tries` widens the wait between attempts.
export type ConnectionPhase = "online" | "dropped" | "reconnecting" | "resumed";
export type Connection = { phase: ConnectionPhase; held?: "send" | "run"; tries: number };

// The request never got through: the browser says it is offline, or the network failed under it. Fetch says so
// with a TypeError worded per browser ("Failed to fetch", "Load failed", "NetworkError…", "network error"); a
// TypeError from our own code is a bug with a reference, not a connection to wait on.
const unreachable = (err: unknown) => !navigator.onLine ||
  (err instanceof TypeError && /fetch|network|load failed|offline|connection|stream/i.test(err.message));
// Another conversation on screen: a message held for the last one is not this one's to send.
const unheld = (c: Connection): Connection => (c.held === "send" ? { ...c, held: undefined } : c);

// One search result, as the search engine returned it. A citation chip only
// ever renders from one of these, so a URL the model invented can't pose as a
// source — it stays an ordinary link.
export interface Source {
  title: string;
  url: string;
  snippet?: string;
  // Any tool may say more about what it cites: the chip's words in place of the site's name, the words
  // cited as the source has them, a short state ("In force"), and one line of context.
  label?: string;
  quote?: string;
  status?: string;
  note?: string;
}

// A chart part's series and markers (parts/chart-part.tsx): candles are [time, open, high, low, close], the rest
// [time, value]; time is "YYYY-MM-DD" for days, epoch seconds for intraday.
export interface ChartSeries {
  name?: string;
  kind?: "candles" | "line" | "area" | "histogram";
  pane?: number;
  color?: string;
  data: (string | number)[][];
}
export interface ChartMarker {
  time: string | number;
  text?: string;
  position?: "aboveBar" | "belowBar" | "inBar";
  shape?: "circle" | "square" | "arrowUp" | "arrowDown";
  color?: string;
  series?: number;
}

// An agent the turn handed work to, as the step that started it carries it (cycls/_agent/tools/agent.py)
export interface AgentState {
  label: string;
  brief: string;
  status: "working" | "done" | "failed" | "stopped";
  started: string;
  ended?: string;
  steps: { id?: string; tool_name?: string; step?: string; ok?: boolean }[];
  report?: string;
}

// The chat's record of its agents, on load and while polling: live, each comes with its step.
const withAgents = (ms: Message[], agents?: Record<string, AgentState>) => !agents ? ms : ms.map((m) =>
  m.parts?.some((p) => p.id && agents[p.id])
    ? { ...m, parts: m.parts.map((p) => (p.id && agents[p.id] ? { ...p, agent: agents[p.id] } : p)) } : m);

export interface Part {
  type: string;
  text?: string;
  thinking?: string;
  code?: string;   // a code part's source; on a callout, the name it is worded by (lib/errors.ts calloutText)
  language?: string;
  headers?: string[];
  rows?: string[][];
  row?: string[];
  step?: string;
  tool_name?: string;
  ok?: boolean; // false when the tool call errored (refetch projection)
  id?: string;       // tool-call id — threads ToolStart → step_arg → final step
  args?: string;     // accumulated tool-call input (partial JSON), for the live preview
  at?: number;       // when this tab first saw the step (not stored), for its elapsed time
  connector?: string; // a connector's tool: the name whose logo heads the call block
  icon?: string;     // a custom tool's own image, from `.on(icon=…)`
  picture?: string;  // a tool that makes a picture, from `.on(picture=…)`: its shape ("16:9")
  plain?: boolean;   // a tool with a `.on(title=…)`: its step is a sentence in plain words, never name(input)
  i18n?: Record<string, { tool_name?: string; step?: string }>;   // those words in each UI language
  result?: string;   // a connector call's outcome, bounded — the block's Response
  agent?: AgentState;
  delegate?: { agent: string; names?: Record<string, string>; icon?: string; task?: string; ms?: number; report?: string };   // another agent asked: its face, the question, its answer
  delta?: string;    // a step_arg chunk on the wire (not stored)
  status?: string;
  callout?: string;
  style?: string;
  error_id?: string;   // a run that crashed: the reference it showed, and the key to the server's error log
  title?: string;
  src?: string;
  alt?: string;
  caption?: string;
  chat_id?: string;
  first?: boolean;   // chat_id event: the account's first chat in this workspace
  action?: string;
  sources?: Source[];
  card?: Record<string, unknown>;   // a confirm card, standing in the conversation where its step was
  state?: string;   // its answer: waiting · approved · done · failed · declined · skipped
  remembered?: boolean;   // answered with "Don't ask again"
  used?: number;     // a `usage` part: how much of a limit is used, of how much, per what ("month"), and the day it comes back
  limit?: number;
  per?: string;
  resets?: string;
  series?: ChartSeries[];   // a `chart` part: what it draws, its markers, the URL that moves its last point, its labels
  markers?: ChartMarker[];
  live?: { url: string; every?: number };
  subtitle?: string;
  source?: string;
  as_of?: string;
  currency?: string;
  precision?: number;
}

export type UIAction = { action: string } & Record<string, unknown>;
export type SendExtra = {
  approvals?: string[]; declined?: string[]; connectors?: string[]; selection?: DesignSelection;
  folder?: string;   // the folder open in Files: where the agent saves a design named without one
  app?: string;      // the slug of the app open beside the chat: the turn says so to the agent
  replay?: "regenerate" | "retry";   // the server runs the turn it saved again, not this copy of it
  team?: boolean;   // a new chat is the team's
  post?: boolean;   // to the team alone: kept, and nothing runs
  reply?: Quote;    // a team chat's message that answers another
};
// What a team chat's reply answers: its key (a message's id, `<id>.re` for the agent's answer to it), whose it is
// (no `by`: the agent's) and how it begins. The server quotes the chat as saved; this copy only shows it till then.
export type Quote = { id: string; by?: string; name?: string; text: string };
// What was sent: what retry sends again, and what Stop gives back to the composer.
export type Sent = { text: string; attachments?: Attachment[]; origin?: string; extra?: SendExtra };
export type UIHandler = (ev: UIAction) => void;

export interface Attachment {
  name: string;
  size: number;
  type: string;
  url: string;
  path?: string;
  status?: "uploading" | "error";
}

export interface Message {
  role: "user" | "assistant";
  content: string;
  parts?: Part[];
  attachments?: Attachment[];
  selection?: DesignSelection;   // a user message's attached design selection (shown as a chip)
  by?: { id: string; name?: string; image?: string; you?: boolean };   // in a team chat, who wrote it
  id?: string;   // a team chat's: what a reaction or an edit names (a reply's is its question's, `.re`)
  at?: string;
  edited?: string;
  deleted?: string;
  reply?: Quote;
  routine?: { id: string; name: string; at: string };   // a routine's run began with this turn: its line, not its text
}

// A team chat's live side, read with each look at it: reactions (message id → emoji → who), who is typing, what
// the team said while a run has the chat (`held`, saved after it), and whose request that run is.
type Person = { id: string; name?: string; image?: string; you?: boolean };
export type Live = { reactions: Record<string, Record<string, string[]>>; typing: Person[]; held: Message[]; asker?: Person };
type LiveIn = Partial<Live> & { edits?: Record<string, { content?: string; edited?: string; deleted?: string }> };
const PAGE = 60;   // turns a chat opens on; scrolling up reads the ones before, as many again

export const isTeamChat = (id?: string | null) => !!id?.startsWith("team-");

export interface PassMetadata {
  name: string;
  description: string;
  logo: string;    // agent icon — chat hero
  brand?: string;  // brand wordmark — nav bar
}

export interface AppConfig {
  name?: string;
  pass_metadata?: { en: PassMetadata; ar: PassMetadata };
  auth?: boolean;
  voice?: boolean;
  pk?: string;
  one_tap?: boolean;
  analytics?: { provider: string; events?: string[]; [k: string]: unknown }[] | null;
  notifications?: { provider: string; [k: string]: unknown }[] | null;   // push plugins
  routines?: { name: string; name_ar?: string; prompt: string; prompt_ar?: string; icon?: string }[] | null;   // on, with these examples
  import_chats?: boolean;   // Web.import_chats: a button that brings chats from Claude or ChatGPT
  suggestions?: boolean;
  affiliate?: string;
  mobile_app?: { ios?: string; android?: string } | null;   // store links for the phone banner
  // Web.plans: the ways checkout takes payment (official marks), a local currency at a fixed rate, and plan and
  // feature words in other languages by their billing slug.
  plans?: { pay?: string[]; currency?: [string, number] | null;
            words?: Record<string, Record<string, { name?: string; description?: string }>> | null;
            agents?: boolean } | null;   // one subscription covers every agent in the explore menu: the window shows them
  max_upload?: number;   // per-file upload cap in MB
  iap?: { names?: Record<string, string> } | null;   // Web.iap: an iOS subscriber's saved Apple purchase is sent, their plan named as the agent names its product
  explore_enabled?: boolean;
  explore?: { slug: string; title: string; title_ar?: string; description: string; description_ar?: string; icon_svg?: string; link: string }[] | null;
  examples_enabled?: boolean;   // curated example gallery on the empty screen (cards from GET /examples)
  apps_catalog?: boolean;       // Web.apps(): the Apps panel offers ready-made apps, and the window has their gallery
  workspaces?: string | null;   // multi-workspace mode: null off, else team-create policy ("member"|"admin")
  video_editor?: boolean;      // the video editor is configured (VIDEO_EDITOR_URL); POST /video/editor says if it is offered
  sheets_editor?: boolean;     // Cycls Sheets is configured (OFFICE_URL); GET /office/sheets says if it is offered
  voice_warm?: boolean;        // the mic goes to the cycls-transcribe service: warm a listener as recording starts
  design_editor_url?: string;   // base URL of the embedded design editor for .fig files (env DESIGN_EDITOR_URL)
}

// How a message is named to the server: by regenerate, retry, and a stopped prompt taken back.
async function sha256Hex(text: string): Promise<string | null> {
  try {
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
    return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
  } catch {
    return null;   // no WebCrypto (an insecure origin)
  }
}

// A user message as the server takes it: its files by where they were uploaded.
function wire(m: Message) {
  const withPaths = m.attachments?.filter((a) => a.path);
  const id = m.id ? { id: m.id } : {};
  if (!withPaths?.length) return { role: m.role, content: m.content as string | Record<string, string>[], attachments: m.attachments, ...id };
  const parts: Record<string, string>[] = m.content ? [{ type: "text", text: m.content }] : [];   // a file sent on its own has no words
  for (const att of withPaths) parts.push(att.type.startsWith("image/") ? { type: "image", image: att.path! } : { type: "file", file: att.path! });
  return { role: m.role, content: parts, attachments: m.attachments, ...id };
}

// A confirm card's parts, changed where they stand.
const withCards = (msgs: Message[], change: (p: Part) => Part) =>
  msgs.map((m) => (m.parts?.some((p) => p.type === "card") ? { ...m, parts: m.parts.map((p) => (p.type === "card" ? change(p) : p)) } : m));
// A card still waiting when the person typed something else was skipped; the server reads it the same way.
const skipWaiting = (msgs: Message[]) => withCards(msgs, (p) => (p.state === "waiting" ? { ...p, state: "skipped" } : p));
// After an approval's run, its card reads how the call went: the step made again, by the same name and words.
const settle = (msgs: Message[], keys: string[], ran: Part[]) => withCards(msgs, (p) => {
  if (p.state !== "approved" || !keys.includes(String(p.card?.key))) return p;
  const step = ran.find((s) => s.type === "step" && s.tool_name === p.card?.tool_name && s.step === p.card?.step);
  return step ? { ...p, state: step.ok === false ? "failed" : "done" } : p;
});

export function useChat(baseUrl: string = "") {
  const [messages, _setMessages] = useState<Message[]>([]);
  const setMessages = useCallback((updater: Message[] | ((prev: Message[]) => Message[])) => {
    _setMessages((prev) => {
      const next = typeof updater === "function" ? updater(prev) : updater;
      messagesRef.current = next;
      return next;
    });
  }, []);
  // Which conversation the view is showing. A run captures it when it starts and
  // writes nothing once it no longer matches — the chat id is not enough, since a
  // run can learn its id after the user has already moved on.
  const viewRef = useRef(0);
  // Two facts, not one. `attached` is "a stream is feeding this tab"; `runStatus`
  // is "the server says the run is alive". They diverge the moment a run outlives
  // its connection, which is the whole point of the design.
  // A stream belongs to the view (the chat) it was started in: another chat opened, or a new one, leaves it running
  // in the background, feeding nothing here, and the composer is free. Each run's end is counted, for the lists.
  const [attachedView, setAttachedView] = useState<number | null>(null);
  const attached = attachedView !== null && attachedView === viewRef.current;
  const [runsEnded, setRunsEnded] = useState(0);
  const [runStatus, setRunStatus] = useState<string | null>(null);
  const [runStartedAt, setRunStartedAt] = useState<string | null>(null);
  const isStreaming = attached || runStatus === "running";
  const [connection, _setConnection] = useState<Connection>(() => ({ phase: navigator.onLine ? "online" : "dropped", tries: 0 }));
  const connRef = useRef(connection);
  const setConnection = useCallback((f: (c: Connection) => Connection) => {
    _setConnection((c) => (connRef.current = f(c)));
  }, []);
  // A send outranks a run: what is held only grows until the connection is back.
  const lost = useCallback((held?: "send" | "run") => {
    const was = connRef.current.phase;   // a try that failed is the same drop
    if (was === "online" || was === "resumed") track("connection_lost", { held, offline: !navigator.onLine });
    setConnection((c) => ({ phase: "dropped", held: c.held === "send" ? "send" : held ?? c.held, tries: c.tries }));
  }, [setConnection]);
  // Reached the server again. A poll that hears back leaves a held send waiting for its own try.
  const back = useCallback((what?: "send" | "run") => setConnection((c) =>
    c.phase === "online" ? c
      : c.held === "send" && what !== "send" ? { ...c, phase: "dropped" }
      : { phase: "resumed", tries: 0 }), [setConnection]);
  const [chatId, setChatId] = useState<string | null>(null);
  const [chatLoading, setChatLoading] = useState(false);
  const chatIdRef = useRef<string | null>(null);
  const messagesRef = useRef<Message[]>([]);
  const abortRef = useRef<AbortController | null>(null);
  const abortView = useRef<number | null>(null);   // the view whose stream abortRef holds: Stop never reaches another chat's
  const lastRequestRef = useRef<Sent | null>(null);  const cursorRef = useRef<number | null>(null);   // server-reported turn index, never messages.length
  const startRef = useRef(0);                         // the first turn on screen: older ones are read as it is scrolled up
  const markRef = useRef("");                         // what the last look found: unchanged, the next one lists no turns
  const [older, setOlder] = useState(false);
  const [live, setLive] = useState<Live>({ reactions: {}, typing: [], held: [] });
  const openRef = useRef<string | null>(null);     // role of the last rendered message
  const pollingRef = useRef(false);
  const uiHandlerRef = useRef<UIHandler | null>(null);
  const setUIHandler = useCallback((h: UIHandler | null) => {
    uiHandlerRef.current = h;
  }, []);
  // Where Stop gives a prompt back: the composer, registered by the chat that owns it.
  const restoreRef = useRef<((sent: Sent) => void) | null>(null);
  const setRestoreHandler = useCallback((h: ((sent: Sent) => void) | null) => {
    restoreRef.current = h;
  }, []);
  const { api, authHeaders, setGetToken } = useApi(baseUrl);
  const { error: toastError } = useToast();

  // The chat this view now shows, in the address bar too so it can be bookmarked and shared.
  const adopt = useCallback((id: string) => {
    chatIdRef.current = id;
    setChatId(id);
    const u = new URL(window.location.href);
    u.searchParams.set("id", id);
    window.history.replaceState({}, "", u.toString());
  }, []);

  const uploadFile = useCallback(
    async (file: File): Promise<Attachment> => {
      const h = await authHeaders();
      const id = crypto.randomUUID().slice(0, 8);
      const uploadPath = `attachments/${id}-${file.name}`;
      // Raw body, not multipart — auth runs before the body is read, so slow uploads can't outlive the JWT.
      const res = await fetch(`${baseUrl}/files/${uploadPath}`, {
        method: "PUT",
        headers: h,
        body: file,
      });
      if (!res.ok) {
        track("file_upload_failed", {
          file_name: file.name,
          file_type: file.type,
          file_size: file.size,
          status: res.status,
        });
        toastError(await reasonOf(res));
        throw new Error(`Upload failed: ${res.status}`);
      }
      track("file_uploaded", {
        file_name: file.name,
        file_type: file.type,
        file_size: file.size,
        context: "chat_attachment",
      });
      return { name: file.name, size: file.size, type: file.type, url: "", path: uploadPath };
    },
    [baseUrl, authHeaders, toastError],
  );

  // Fold a window of new turns onto what is on screen. The server merges
  // consecutive assistant turns into one bubble, so the first message of a window
  // may be a continuation of the last one rendered — `open` is how we know.
  const applyTail = useCallback((data: {
    messages?: Message[]; next?: number; open?: string | null; reset?: boolean;
  }, replace = false) => {
    const tail = data.messages || [];
    if (data.reset || (replace && tail.length)) setMessages(tail);
    else if (tail.length) setMessages((prev) => {
      const have = new Set(prev.flatMap((m) => (m.id ? [m.id] : [])));
      const fresh = tail.filter((m) => !m.id || !have.has(m.id));   // a team chat's message sent here, read back before its send returned
      if (!fresh.length) return prev;
      const out = [...prev];
      const last = out[out.length - 1];
      let i = 0;
      if (openRef.current === "assistant" && fresh[0].role === "assistant" && last?.role === "assistant") {
        out[out.length - 1] = { ...last, content: last.content + fresh[0].content,
                                parts: [...(last.parts || []), ...(fresh[0].parts || [])] };
        i = 1;
      }
      return [...out, ...fresh.slice(i)];
    });
    if (typeof data.next === "number") cursorRef.current = data.next;
    if (tail.length && data.open !== undefined) openRef.current = data.open;
  }, [setMessages]);

  // Edits patch the messages they name; the rest is kept as it came, unchanged when nothing changed.
  const applyLive = useCallback((l?: LiveIn) => {
    const next = { reactions: l?.reactions || {}, typing: l?.typing || [], held: l?.held || [], asker: l?.asker };
    setLive((prev) => (JSON.stringify(prev) === JSON.stringify(next) ? prev : next));
    const edits = l?.edits || {};
    if (Object.keys(edits).length) setMessages((ms) => {
      const out = ms.map((m) => {
        const e = m.id ? edits[m.id] : undefined;
        if (!e || (e.deleted ? m.deleted : m.edited === e.edited)) return m;
        return e.deleted ? { ...m, content: "", deleted: e.deleted, attachments: undefined } : { ...m, content: e.content ?? m.content, edited: e.edited };
      });
      return out.some((m, i) => m !== ms[i]) ? out : ms;
    });
  }, [setMessages]);

  // Auth on /files/{path} is header-only, so an attached picture is fetched with it and shown from a blob, once
  // per chat: the address it was sent with is the sender's own tab's.
  const pictures = useRef(new Map<string, string>());
  const withPictures = useCallback(async (msgs: Message[]) => {
    const refs = msgs.flatMap((m) => (m.attachments || []).filter((a) => a.path && a.type.startsWith("image/")));
    await Promise.all(refs.map(async (att) => {
      const known = pictures.current.get(att.path!);
      if (known) { att.url = known; return; }
      try {
        att.url = URL.createObjectURL(await (await api(`/files/${encPath(att.path!)}`)).blob());
        pictures.current.set(att.path!, att.url);
      } catch (e) { console.warn(`attachment fetch failed: ${att.path}`, e); }
    }));
    return refs.length > 0;
  }, [api]);

  // Watch a run we are not streaming. The run outlives its request, so a stream
  // that ended is not a turn that ended — only the record says that.
  // `dropped`: this tab's stream for the run ended early, so its ending is this tab's to report.
  // `watch`: a team chat open here, read for what the others write; their runs are not this tab's to report.
  const pollRun = useCallback(async (id: string, dropped = false, watch = false) => {
    if (pollingRef.current) return;
    pollingRef.current = true;
    const view = viewRef.current;
    // An ending is reported once: a run this poll saw running, or one whose stream just dropped —
    // never the last run's status, which every refocus of a finished chat reads again.
    let ours = dropped;
    let heard = false;
    try {
      for (;;) {
        if (viewRef.current !== view) return;
        if (!navigator.onLine) throw new TypeError("offline");   // not a sign-in that waits out its own retries first
        const asked = cursorRef.current;
        const full = asked == null;
        const q = full ? `?last=${PAGE}` : `?since=${asked}&v=${encodeURIComponent(markRef.current)}`;
        const res = await api(`/chats/${encodeURIComponent(id)}${q}`);
        back("run");
        if (res.status === 204) return;
        const data = await res.json();
        heard = true;
        await withPictures([...(data.messages || []), ...(data.live?.held || [])]);
        if (viewRef.current !== view) return;
        if (cursorRef.current !== asked) return;   // a send moved it meanwhile: this answer is already behind
        applyTail(data, full);
        markRef.current = data.v ?? "";
        if (full) { startRef.current = data.start ?? 0; setOlder(startRef.current > 0); }
        applyLive(data.live);
        if (data.agents) setMessages((ms) => withAgents(ms, data.agents));
        setRunStatus(data.run ?? null);
        setRunStartedAt(data.run_started ?? null);
        if (data.run !== "running") {
          if (data.run && ours) {
            track("turn_completed", { chat_id: id, status: data.run, detached: true });
            if (data.run === "failed" || data.run === "interrupted")
              track("run_failed", { chat_id: id, status: data.run, reason: data.run_reason, error_id: data.run_error, via: "poll" });
          }
          return;
        }
        ours = !watch;
        await new Promise((r) => setTimeout(r, 2000));
      }
    } catch (e) {
      // The banner says so, and the connection coming back reads the run again.
      if (unreachable(e) && viewRef.current === view) lost(ours ? "run" : undefined);
    } finally {
      pollingRef.current = false;
      // A run only assumed alive (its stream dropped, the server never answered) is not left on running.
      if (dropped && !heard && viewRef.current === view) setRunStatus((s) => (s === "running" ? null : s));
    }
  }, [api, applyTail, applyLive, withPictures, back, lost]);

  // Edge does not sleep a tab holding a Web Lock and Chrome does not freeze one,
  // and a locked screen is where most mobile-web drops come from. This is the only
  // part of the design that reduces how often a connection drops at all.
  useEffect(() => {
    if (!isStreaming) return;
    let done = false;
    const release: (() => void)[] = [];
    const locks = navigator as Navigator & {
      locks?: { request: (n: string, f: () => Promise<void>) => Promise<void> };
      wakeLock?: { request: (t: "screen") => Promise<{ release: () => Promise<void> }> };
    };
    locks.locks?.request("cycls-run", () => new Promise<void>((r) => {
      if (done) r(); else release.push(r);
    })).catch(() => {});
    locks.wakeLock?.request("screen")
      .then((w) => { if (done) void w.release(); else release.push(() => void w.release()); })
      .catch(() => {});
    return () => { done = true; release.forEach((f) => f()); };
  }, [isStreaming]);

  const send = useCallback(
    async (text: string, attachments?: Attachment[], origin: string = "keyboard", extra?: SendExtra) => {
      if (isStreaming && !(extra?.post && !attached)) return;   // to the team, during someone else's run, it goes

      const team = isTeamChat(chatIdRef.current) || !!extra?.team;   // its messages carry an id and a time from the start
      const userMessage: Message = { role: "user", content: text, attachments, ...(extra?.selection ? { selection: extra.selection } : {}),
                                     ...(team ? { id: crypto.randomUUID().slice(0, 13), at: new Date().toISOString() } : {}),
                                     ...(extra?.reply ? { reply: extra.reply } : {}) };
      const reply = extra?.reply ? { reply: extra.reply.id } : {};
      const view = viewRef.current;
      if (extra?.post) {   // nothing runs: the message is kept, and the next look at the chat reads it back
        setMessages((prev) => [...prev, userMessage]);
        try {
          const id = chatIdRef.current;
          const res = await api(id ? `/chat?id=${encodeURIComponent(id)}` : "/chat",
                                { method: "POST", json: { messages: [wire(userMessage)], post: true, team: true, ...reply } });
          const { chat_id } = await res.json();
          if (viewRef.current === view) { if (!id) adopt(chat_id); cursorRef.current = null; }
          track("team_message_posted", { chat_id, message_length: text.length });
        } catch {
          if (viewRef.current === view) setMessages((prev) => prev.filter((m) => m !== userMessage));
          restoreRef.current?.({ text, attachments, origin, extra });
        }
        return;
      }
      const assistantMessage: Message = {
        role: "assistant",
        content: "",
        parts: [],
        ...(team ? { at: new Date().toISOString() } : {}),
      };

      // An approval carried back from a confirm card is machinery, not something the person typed —
      // it goes to the model and the server stores it `internal`, so the chat shows no bubble for it.
      const silent = origin === "confirm";
      const mine = () => viewRef.current === view;
      setMessages((prev) => [...(silent ? prev : skipWaiting(prev)), ...(silent ? [] : [userMessage]), assistantMessage]);
      setAttachedView(view);
      setRunStartedAt((prev) => prev ?? new Date().toISOString());
      const sentAt = Date.now();

      track("message_sent", {
        message_length: text.length,
        has_attachments: !!(attachments && attachments.length),
        attachment_count: attachments?.length || 0,
        is_new_chat: !chatIdRef.current,
        chat_id: chatIdRef.current,
        origin,
      });

      // Store for retry
      lastRequestRef.current = { text, attachments, origin, extra };

      let receivedData = false;
      let sawDone = false;   // the server's end marker; its absence means the run may live on
      let crashed: string | undefined;   // the run failed while this tab watched: the reference it was shown
      let ours: AbortController | null = null;   // this stream's own, whatever another chat's stream has since put in abortRef

      const doFetch = async () => {
        const controller = new AbortController();
        ours = controller;
        abortRef.current = controller;
        abortView.current = view;
        // Offline it never goes: a sign-in token alone would wait out its own retries first.
        if (!navigator.onLine) throw new TypeError("offline");

        const headers: Record<string, string> = { "Content-Type": "application/json" };

        // Server loads history from disk; only ship the new user message —
        // the one built above, NOT a re-read of messagesRef. The ref only
        // catches up when React runs the updater, so a send right after a
        // rewind (retry, regenerate) could otherwise read past the end of the
        // rewound list and throw before ever reaching fetch.
        const requestMessage = { ...wire(userMessage), parts: userMessage.parts };

        const url = chatIdRef.current
          ? `${baseUrl}/chat?id=${encodeURIComponent(chatIdRef.current)}`
          : `${baseUrl}/chat`;
        // A replay names the saved turn by a hash of what was typed; "" (no WebCrypto) names none.
        const replay = extra?.replay ? { [extra.replay]: (await sha256Hex(text)) ?? "" } : {};
        const response = await fetchAuthed(url, {
          method: "POST",
          headers,
          body: JSON.stringify({ messages: [requestMessage],
                                 ...(webSearchEnabled() ? {} : { disabled_tools: ["WebSearch"] }),
                                 detach: true,   // we poll, and we stop through the endpoint
                                 marks_read: true,   // a reply that ends in view is said read here (markRead), one left working is not
                                 ...(autoApprove() ? {} : { auto: false }),
                                 ...(extra?.approvals?.length ? { approvals: extra.approvals } : {}),
                                 ...(extra?.declined?.length ? { declined: extra.declined } : {}),
                                 ...(extra?.connectors?.length ? { connectors: extra.connectors } : {}),
                                 ...(extra?.selection ? { selection: extra.selection } : {}),
                                 ...(extra?.folder ? { folder: extra.folder } : {}),
                                 ...(extra?.team ? { team: true } : {}),
                                 ...(extra?.app ? { app: extra.app } : {}),
                                 ...reply, ...replay }),
          signal: controller.signal,
        });

        back("send");   // the server answered: whatever it says, the connection is not the problem
        if (!response.ok) {
          const err = new Error(
            response.status === 409 ? await reasonOf(response) : `HTTP ${response.status}`,
          ) as Error & { status?: number };
          err.status = response.status;
          throw err;
        }

        const reader = response.body!.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let currentPart: Part | null = null;
        const parts: Part[] = [];

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          receivedData = true;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() || "";

          for (const line of lines) {
            if (!line.startsWith("data: ")) continue;
            const data = line.slice(6);
            if (data === "[DONE]") { sawDone = true; continue; }

            try {
              const item: Part = JSON.parse(data);
              const type = item.type;
              if (type === "callout" && item.error_id) crashed = item.error_id;

              // The loop's keep-alive while a tool runs: not a part. Taken as one, it ended the
              // live tool row after 15 s, so a long call (a render) looked finished while it ran.
              if (type === "ping") continue;
              // A custom tool's own result (a dict with no `type`) is the agent body's to see, not the
              // chat's: it renders nothing, and kept as a part it split a run of steps while it streamed
              // but not after a reload.
              if (!type) continue;

              // Capture chat_id from server, don't add as part
              if (type === "chat_id" && item.chat_id) {
                // The server knows whether this account had any chat before —
                // a browser flag can't (existing users on a new device).
                if (item.first) track("first_agent_use", {});
                if (!mine()) continue;   // the view moved on before the id arrived
                adopt(item.chat_id);
                continue;
              }

              // Agent-driven UI action — dispatch to handler, don't add as part. A confirm card is the
              // one that stays: it stands in the conversation, in the place of the step it holds back.
              if (type === "ui" && item.action) {
                const ev = item as unknown as UIAction;
                uiHandlerRef.current?.(ev);
                if (ev.action !== "confirm" && ev.action !== "connect" && ev.action !== "routine") continue;
                const held = parts.findIndex((p) => p.type === "step" && p.id === ev.id);
                if (held >= 0) parts.splice(held, 1);
                currentPart = { type: "card", card: ev, state: "waiting" };
                parts.push(currentPart);
              // Tool-call argument stream — fold the partial JSON into the
              // step it belongs to (a live preview of what the model is writing).
              } else if (type === "step_arg" && item.id) {
                const t = parts.find((p) => p.type === "step" && p.id === item.id);
                if (t) t.args = (t.args || "") + (item.delta || "");
              } else if (type === "step" && item.id) {
                // Tool-call step — thread by id so ToolStart, its arg chunks,
                // and the final detail all land on one line, not three.
                const existing = parts.find((p) => p.type === "step" && p.id === item.id);
                if (existing) {
                  Object.assign(existing, item);
                  currentPart = existing;
                } else {
                  currentPart = { ...item, at: Date.now() };
                  parts.push(currentPart);
                }
              } else if (currentPart && currentPart.type === type && item.row && currentPart.rows) {
                currentPart.rows.push(item.row);
              } else if (currentPart && currentPart.type === type && type !== "step" && typeof item[type as keyof Part] === "string") {
                // A string under the part's own name is a delta: text, thinking and code stream in pieces.
                // Anything else is a whole part, and the next of a kind (two images, two searches) is its own.
                const key = type as keyof Part;
                // eslint-disable-next-line @typescript-eslint/no-explicit-any
                (currentPart as any)[key] = ((currentPart[key] as string) || "") + (item[key] as string);
              } else {
                if (type === "usage") uiHandlerRef.current?.({ ...item, action: "usage" } as unknown as UIAction);
                // New part, stamped when it appeared: the chat times a stretch of work by it
                currentPart = { at: Date.now(), ...item };
                if (item.headers) currentPart.rows = [];
                parts.push(currentPart);
              }

              // Update state
              if (!mine()) continue;
              setMessages((prev) => {
                const updated = [...prev];
                const last = updated[updated.length - 1];
                if (last?.role === "assistant") {
                  updated[updated.length - 1] = {
                    ...last,
                    parts: [...parts],
                  };
                }
                return updated;
              });
            } catch {
              // skip parse errors
            }
          }
        }

        // Clean up: filter empty text parts, set content
        const finalParts = parts.filter(
          (p) => p.type !== "text" || p.text?.trim(),
        );
        const contentText = finalParts
          .filter((p) => p.type === "text")
          .map((p) => p.text)
          .join("");

        if (mine()) {
          setMessages((prev) => {
            const updated = [...prev];
            const last = updated[updated.length - 1];
            if (last?.role === "assistant") {
              updated[updated.length - 1] = {
                ...last,
                content: contentText,
                parts: finalParts,
              };
            }
            return updated;
          });
        }
        if (mine() && extra?.approvals?.length) setMessages((prev) => settle(prev, extra.approvals!, finalParts));

        // Success — clear retry ref
        lastRequestRef.current = null;
      };

      try {
        await doFetch();
      } catch (err) {
        // 409: the chat already has a run. Never retry — if it finishes in the
        // meantime the retry succeeds and sends the message twice.
        if ((err as Error & { status?: number }).status === 409) {
          track("run_busy", { chat_id: chatIdRef.current });
          if (chatIdRef.current) void pollRun(chatIdRef.current);
          if (mine()) setMessages((prev) => {
            const updated = [...prev];
            const last = updated[updated.length - 1];
            if (last?.role === "assistant") {
              updated[updated.length - 1] = { ...last, parts: [
                { type: "callout", callout: (err as Error).message, style: "warning" }] };
            }
            return updated;
          });
        // Only retry a pre-stream failure; once bytes flowed the server has
        // the turn and resubmitting would double-run it.
        } else if ((err as Error).name !== "AbortError" && !receivedData && mine()) {
          try {
            setMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last?.role === "assistant") {
                updated[updated.length - 1] = { ...last, content: "", parts: [] };
              }
              return updated;
            });
            if (!navigator.onLine) throw err;   // no second try into no network: the banner holds it
            await new Promise((r) => setTimeout(r, 1000));
            await doFetch();
          } catch (retryErr) {
            if ((retryErr as Error).name === "AbortError") {
              // stopped: nothing to say
            } else if (unreachable(retryErr)) {
              // It never got through. The message stays, the banner says why, and it goes again when it can.
              if (mine()) {
                setMessages((prev) => (prev[prev.length - 1]?.role === "assistant" ? prev.slice(0, -1) : prev));
                lost("send");
              }
            } else {
              // Our words and a reference; the error's own text goes to analytics under it. Not one to hold.
              const status = (retryErr as Error & { status?: number }).status;
              const ref = reference("message_failed", retryErr, { chat_id: chatIdRef.current, status });
              const code = status === 401 ? "signed_out" : status === 429 ? "too_many"
                : status && status >= 502 && status <= 504 ? "busy" : undefined;
              back("send");
              if (mine()) setMessages((prev) => {
                const updated = [...prev];
                const last = updated[updated.length - 1];
                if (last?.role === "assistant") {
                  updated[updated.length - 1] = {
                    ...last,
                    parts: [
                      {
                        type: "callout",
                        callout: calloutText({ code, error_id: ref, style: "error" }),
                        style: "error",
                        error_id: ref,
                        ...(code ? { code } : {}),
                      },
                    ],
                  };
                }
                return updated;
              });
            }
          }
        }
      } finally {
        // No end marker means the stream stopped before the run did — the record
        // is the only thing that knows which. Also covers a clean-looking read
        // that simply ran out, which is what a parked tab produces.
        cursorRef.current = null;   // nothing advanced it while streaming
        const stopped = !!(ours as AbortController | null)?.signal.aborted;
        if (!sawDone && chatIdRef.current && mine()) {
          // Until the poll answers, a dropped stream is a run still going: idle here, the queue would
          // drain into it, the server refuse each message (409), and the reload lose them.
          if (receivedData && !stopped) setRunStatus("running");
          void pollRun(chatIdRef.current, receivedData);
        }
        setAttachedView((v) => (v === view ? null : v));   // its own, never a stream since started in another chat
        if (abortRef.current === ours) abortRef.current = null;
        setRunsEnded((n) => n + 1);
        // Server is the sole writer of chat metadata. The harness stamps
        // updatedAt + first-turn title during the stream — no FE save needed.

        // One event per turn carrying the shape of the work — capability
        // usage without per-tool-call volume (the server logs those). Only when
        // the stream carried the turn to its end: otherwise it would measure how
        // long this tab stayed attached, and the poll reports the real ending.
        const last = messagesRef.current[messagesRef.current.length - 1];
        if (sawDone && last?.role === "assistant") {
          const tools: Record<string, number> = {};
          let calls = 0;
          for (const p of last.parts || []) {
            if (p.type === "step" && p.tool_name) { tools[p.tool_name] = (tools[p.tool_name] || 0) + 1; calls++; }
          }
          track("turn_completed", {
            chat_id: chatIdRef.current,
            duration_s: Math.round((Date.now() - sentAt) / 1000),
            tool_calls: calls,
            tools,
            produced_artifact: (last.parts || []).some((p) => p.type === "step" && p.tool_name === "Canvas" && p.ok !== false),
            errored: (last.parts || []).some((p) => p.type === "callout" && p.style === "error"),
            stopped,
            origin,
            detached: false,
          });
        }
        if (sawDone && crashed)
          track("run_failed", { chat_id: chatIdRef.current, status: "failed", reason: "error", error_id: crashed, via: "stream" });
      }
    },
    // `messages` is read via messagesRef inside; keeping it out of deps
    // means `send`'s identity doesn't change on every streamed token
    // (and downstream `useEffect([send])` callers don't re-fire).
    [isStreaming, baseUrl, authHeaders, back, lost, api],
  );

  // A team chat open here: what the others write comes in on its own.
  useEffect(() => {
    if (!isTeamChat(chatId) || attached) return;
    const id = setInterval(() => {
      if (someoneHere() && connRef.current.phase === "online") void pollRun(chatId!, false, true);
    }, 3000);
    return () => clearInterval(id);
  }, [chatId, attached, pollRun]);

  // What was last sent: the request itself while this tab holds it, else the last message on
  // screen (a server-side failure ends the stream cleanly and clears the stored request).
  const lastSent = useCallback((): Sent | null => {
    if (lastRequestRef.current) return lastRequestRef.current;
    const msgs = messagesRef.current;
    let i = msgs.length - 1;
    while (i >= 0 && msgs[i].role !== "user") i--;
    if (i < 0) return null;
    const { content: text, attachments, selection } = msgs[i];
    return { text, attachments, origin: "retry", ...(selection ? { extra: { selection } } : {}) };
  }, []);

  // Send the failed turn again. If the server saved it and its run did not finish, it runs that
  // turn again in place (`retry`); otherwise the request never arrived, and this is it. A failed
  // regenerate is retried as one. An approval is not a turn a replay names: it goes again as it was.
  const retry = useCallback(() => {
    if (isStreaming) return;
    const request = lastSent();
    if (!request) return;
    const { text, attachments, origin, extra } = request;
    track("message_retried", { chat_id: chatIdRef.current });
    // send() puts the message back; a silent send (an approval) has no bubble, so only the reply goes.
    const msgs = messagesRef.current;
    let i = msgs.length - 1;
    while (i >= 0 && msgs[i].role !== "user") i--;
    const shown = i >= 0 && msgs[i].content === text && origin !== "confirm";
    setMessages(shown ? msgs.slice(0, i) : msgs[msgs.length - 1]?.role === "assistant" ? msgs.slice(0, -1) : msgs);
    return send(text, attachments, origin, { ...extra, replay: origin === "confirm" ? undefined : extra?.replay ?? "retry" });
  }, [isStreaming, send, setMessages, lastSent]);

  // Try again what waits on the connection: the send that never left, else the run, else only the network.
  const recover = useCallback(() => {
    const c = connRef.current;
    if (c.phase !== "dropped") return;
    setConnection((x) => ({ ...x, phase: "reconnecting", tries: x.tries + 1 }));
    if (c.held === "send" && retry()) return;
    if (chatIdRef.current && !attached) void pollRun(chatIdRef.current, c.held === "run");
    else if (navigator.onLine) back();
    else lost();
  }, [retry, pollRun, attached, back, lost, setConnection]);

  // Coming back is the common case the whole design exists for: the tab was
  // parked or the phone was locked, and the run kept going without us.
  useEffect(() => {
    const check = () => {
      if (document.visibilityState !== "visible") return;
      if (connRef.current.phase === "dropped") recover();
      else if (chatIdRef.current && !attached) void pollRun(chatIdRef.current);
    };
    const offline = () => lost();
    document.addEventListener("visibilitychange", check);
    window.addEventListener("online", check);
    window.addEventListener("offline", offline);
    return () => {
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("online", check);
      window.removeEventListener("offline", offline);
    };
  }, [attached, pollRun, recover, lost]);

  // Out of reach while the browser says it is online (the server, not the network): try again on a widening
  // wait, 2 s to 30 s. Offline, the browser's `online` is the cue. Back, the banner says so for two seconds.
  useEffect(() => {
    if (connection.phase === "resumed") {
      const id = setTimeout(() => setConnection((c) => (c.phase === "resumed" ? { phase: "online", tries: 0 } : c)), 2000);
      return () => clearTimeout(id);
    }
    if (connection.phase !== "dropped" || !navigator.onLine) return;
    const id = setTimeout(recover, Math.min(30_000, 2000 * 2 ** connection.tries));
    return () => clearTimeout(id);
  }, [connection, recover, setConnection]);

  // Run the last exchange again: one request, and the server runs the turn it saved again rather
  // than a copy rebuilt from the screen, replacing only the reply after it. A second click, or
  // another tab, meets the chat's run lock like a second send.
  const regenerate = useCallback(() => {
    if (isStreaming) return;
    const msgs = messagesRef.current;
    let i = msgs.length - 1;
    while (i >= 0 && msgs[i].role !== "user") i--;
    if (i < 0) return;
    const { content, attachments, selection } = msgs[i];
    track("message_regenerated", { chat_id: chatIdRef.current, message_count: msgs.length });
    setMessages(msgs.slice(0, i));
    return send(content, attachments, "regenerate", { replay: "regenerate", ...(selection ? { selection } : {}) });
  }, [isStreaming, send, setMessages]);

  const stop = useCallback(async () => {
    const id = chatIdRef.current;
    track("generation_stopped", { chat_id: id });
    // Nothing of the reply shown yet (thinking aside, which is never kept): the prompt goes
    // straight back to the composer, and the run drops it as it ends if it kept nothing either.
    const msgs = messagesRef.current;
    const last = msgs[msgs.length - 1];
    const sent = lastSent();
    const shown = (last?.parts || []).some((p) => (p.type === "text" && p.text?.trim()) || (p.type === "step" && p.tool_name));
    const back = id && sent && sent.origin !== "confirm" && last?.role === "assistant" && !shown && restoreRef.current
      ? sent : null;
    const ownStream = abortView.current === viewRef.current;   // not a stream left running in another chat
    if (back) {
      viewRef.current += 1;   // the stopped run writes nothing more here
      if (ownStream) abortRef.current?.abort();
      cursorRef.current = openRef.current = null;
      setRunStatus("stopped");
      setMessages((prev) => {
        let j = prev.length - 1;
        while (j >= 0 && prev[j].role !== "user") j--;
        return j >= 0 && prev[j].content === back.text ? prev.slice(0, j) : prev;
      });
      restoreRef.current?.(back);
    }
    // Dropping the connection is no longer a stop — the run would keep going.
    // The endpoint is the only thing that cancels; it reaches a run on another
    // container too, through the record.
    let taken = false;
    if (id) {
      try {
        const expect = back && await sha256Hex(back.text);
        const res = await api(`/chats/${encodeURIComponent(id)}/stop`,
                              { method: "POST", ...(expect ? { json: { take_back: expect } } : {}) });
        taken = !!(await res.json()).taken_back;
      } catch { /* it may already have finished; the poll below settles it */ }
    }
    if (back) {
      track("prompt_restored", { chat_id: id, taken_back: taken });
      if (!taken) void pollRun(id!);   // it kept a reply, or never had the prompt: show the chat as it is
      return;
    }
    const streaming = ownStream && !!abortRef.current;
    if (streaming) abortRef.current?.abort();   // let go of the reader, for immediate feedback
    if (id && !streaming) void pollRun(id);   // a stream settles itself above
  }, [api, pollRun, lastSent, setMessages]);

  const clear = useCallback(() => {
    track("chat_cleared", { chat_id: chatIdRef.current });
    viewRef.current += 1;
    setConnection(unheld);
    cursorRef.current = openRef.current = null;
    startRef.current = 0;
    setOlder(false);
    applyLive();
    setRunStatus(null);
    setRunStartedAt(null);
    setMessages([]);
    setChatId(null);
    chatIdRef.current = null;
    // Drop ?id= from URL on clear
    const u = new URL(window.location.href);
    u.searchParams.delete("id");
    window.history.replaceState({}, "", u.toString());
  }, [setConnection]);

  // Replace the conversation with a single system message — used to show fork
  // progress / errors on a fresh page load (the chat is empty at that point).
  const notify = useCallback((part: Part) => {
    setMessages([{ role: "assistant", content: "", parts: [part] }]);
  }, []);

  const share = useCallback(async (audience: string = "public", authorFields: {
    author_name?: string;
    author_image_url?: string;
    author_org_name?: string;
    author_org_image_url?: string;
  } = {}, id?: string) => {   // the open chat, or the one a row in the list shares
    const chatId = id ?? chatIdRef.current;
    if (!chatId) throw new Error("No chat to share");
    let res: Response;
    try {
      res = await api("/share", { method: "POST", json: { path: `chat/${chatId}`, audience, ...authorFields } });
    } catch (err) {
      track("share_create_failed", { status: (err as Error & { status?: number }).status });
      throw err;
    }
    const { url } = await res.json();
    const shareUrl = `${window.location.origin}${url}`;
    track("share_created", {
      chat_id: chatId,
      share_url: shareUrl,
      message_count: messagesRef.current.length,
    });
    return shareUrl;
  }, [api]);

  const listShares = useCallback(async () => {
    try { return await (await api("/share")).json(); } catch { return []; }
  }, [api]);

  const deleteShare = useCallback(async (token: string) => {
    await api(`/share/${token}`, { method: "DELETE" });
    track("share_deleted", { token });
  }, [api]);

  const forkShare = useCallback(async (userToken: string) => {
    // `<user>/<token>` with an optional `?ws=` — reattach it after /fork
    const [path, query] = userToken.split("?");
    const { id } = await (await api(`/share/${path}/fork${query ? `?${query}` : ""}`, { method: "POST" })).json();
    track("share_forked", { source: userToken, new_chat_id: id });
    return id as string;
  }, [api]);

  const listChats = useCallback(async () => {
    try { return await (await api("/chats")).json(); } catch { return []; }
  }, [api]);

  const loadChat = useCallback(async (id: string) => {
    viewRef.current += 1;   // whatever is streaming stops writing here
    setConnection(unheld);
    setChatLoading(true);
    let loaded: Message[] = [];
    try {
      const chat = await (await api(`/chats/${id}?last=${PAGE}`)).json();
      loaded = withAgents(chat.messages || [], chat.agents);
      startRef.current = chat.start ?? 0;
      setOlder(startRef.current > 0);
      applyLive(chat.live);

      setMessages(loaded);
      setChatId(id);
      chatIdRef.current = id;
      pictures.current.clear();
      // Seed the poll's cursor from the server, never from the array length:
      // the projection merges assistant turns and hides tool batches.
      cursorRef.current = typeof chat.next === "number" ? chat.next : null;
      markRef.current = chat.v ?? "";
      openRef.current = chat.open ?? (loaded.length ? loaded[loaded.length - 1].role : null);
      setRunStatus(chat.run ?? null);
      setRunStartedAt(chat.run_started ?? null);
      if (chat.run === "running") void pollRun(id);   // opened a chat that is still working
      const u = new URL(window.location.href);
      u.searchParams.set("id", id);
      window.history.replaceState({}, "", u.toString());

      track("chat_loaded", { chat_id: id, message_count: loaded.length });
    } finally {
      setChatLoading(false);
    }
    // Auth on /files/{path} is header-only by design (no ?token= URL
    // fallback — JWTs in URLs leak through history/logs/Referer). So
    // <img src> can't load directly. Fetch each attachment with the
    // bearer header and turn it into a blob URL the browser can render.
    // The chat shows first; its pictures fill in as they arrive.
    if (await withPictures(loaded) && chatIdRef.current === id) setMessages((ms) => [...ms]);
  }, [api, pollRun, setMessages, setConnection, applyLive, withPictures]);

  // The page before the first one on screen, put above it.
  const loadingOlderRef = useRef(false);
  const loadOlder = useCallback(async () => {
    const id = chatIdRef.current, view = viewRef.current;
    if (!id || !startRef.current || loadingOlderRef.current) return;
    loadingOlderRef.current = true;
    try {
      const page = await (await api(`/chats/${encodeURIComponent(id)}?last=${PAGE}&before=${startRef.current}`)).json();
      await withPictures(page.messages || []);
      if (viewRef.current !== view) return;
      startRef.current = page.start ?? 0;
      setOlder(startRef.current > 0);
      setMessages((ms) => [...(page.messages || []), ...ms]);
    } finally {
      loadingOlderRef.current = false;
    }
  }, [api, setMessages]);   // eslint-disable-line react-hooks/exhaustive-deps

  // A team chat's message: a reaction put on or taken off, your own said again or taken back, and the ping that
  // tells the others you are typing.
  const react = useCallback(async (mid: string, emoji: string) => {
    const id = chatIdRef.current;
    if (!id) return;
    const reactions = await (await api(`/chats/${encodeURIComponent(id)}/reactions`, { method: "POST", json: { id: mid, emoji } })).json();
    if (chatIdRef.current === id) setLive((l) => ({ ...l, reactions }));
    track("team_message_reacted", { chat_id: id, emoji });
  }, [api]);
  const rewrite = useCallback(async (mid: string, text?: string) => {
    const id = chatIdRef.current;
    if (!id) return;
    await api(`/chats/${encodeURIComponent(id)}/messages/${encodeURIComponent(mid)}`, text === undefined ? { method: "DELETE" } : { method: "PUT", json: { content: text } });
    const at = new Date().toISOString();
    applyLive({ ...live, edits: { [mid]: text === undefined ? { deleted: at } : { content: text, edited: at } } });
    track(text === undefined ? "team_message_deleted" : "team_message_edited", { chat_id: id });
  }, [api, applyLive, live]);
  const typing = useCallback(() => {
    const id = chatIdRef.current;
    if (isTeamChat(id)) api(`/chats/${encodeURIComponent(id!)}/typing`, { method: "POST", silent: true }).catch(() => {});
  }, [api]);
  // The reply the open chat ended with, read: the list's dot goes on every device.
  const markRead = useCallback((id: string) => {
    api(`/chats/${encodeURIComponent(id)}/read`, { method: "POST", silent: true }).catch(() => {});
  }, [api]);

  const deleteChat = useCallback(async (id: string) => {
    // Stop first: a detached run would otherwise keep working, and keep
    // heartbeating, into a chat the person just deleted.
    try { await api(`/chats/${encodeURIComponent(id)}/stop`, { method: "POST" }); } catch { /* none running */ }
    await api(`/chats/${id}`, { method: "DELETE" });
    track("chat_deleted", { chat_id: id });
    if (chatIdRef.current === id) {
      if (abortView.current === viewRef.current) abortRef.current?.abort();   // its own stream, not one running elsewhere
      viewRef.current += 1;
      setConnection(unheld);
      cursorRef.current = openRef.current = null;
      setRunStatus(null);
      setRunStartedAt(null);
      setMessages([]);
      setChatId(null);
      chatIdRef.current = null;
      const u = new URL(window.location.href);
      u.searchParams.delete("id");
      window.history.replaceState({}, "", u.toString());
    }
  }, [api, setConnection]);

  // A chat of yours, moved to the team workspace's chats: it comes back under its new id.
  const moveToTeam = useCallback(async (id: string) => {
    const { id: moved } = await (await api(`/chats/${encodeURIComponent(id)}/team`, { method: "POST" })).json();
    track("chat_moved_to_team", { chat_id: id });
    return moved as string;
  }, [api]);

  const renameChat = useCallback(async (id: string, title: string) => {
    await api(`/chats/${id}`, { method: "PUT", json: { title } });
    track("chat_renamed", { chat_id: id });
  }, [api]);

  const setFavorite = useCallback(async (id: string, on: boolean) => {
    const favoritedAt = on ? new Date().toISOString() : null;
    await api(`/chats/${id}`, { method: "PUT", json: { favoritedAt } });
    track("chat_favorited", { chat_id: id, on });
  }, [api]);

  // A confirm card's answer, shown at once; the turn that carries it saves it.
  const markCard = useCallback((key: string, patch: Partial<Part>) =>
    setMessages((prev) => withCards(prev, (p) => (p.card?.key === key ? { ...p, ...patch } : p))), []);

  return {
    messages,
    markCard,
    isStreaming,
    attached,    // a stream is feeding this chat right now
    runsEnded,   // how many runs have ended, here or in the background: lists read again when it moves
    runStatus,   // "running" while the server still has work, even with no stream
    runStartedAt,
    connection,  // the banner over the message box: lost, coming back, back
    reconnect: recover,
    chatLoading,
    chatId,
    send,
    retry,
    regenerate,
    stop,
    clear,
    notify,
    share,
    listShares,
    deleteShare,
    forkShare,
    listChats,
    loadChat,
    deleteChat,
    moveToTeam,
    older,       // there are messages above the first one on screen
    loadOlder,
    live,
    react,
    rewrite,
    typing,
    markRead,
    renameChat,
    setFavorite,
    setGetToken,
    uploadFile,
    authHeaders,
    api,
    setUIHandler,
    setRestoreHandler,
  };
}

export type ChatApi = ReturnType<typeof useChat>;
