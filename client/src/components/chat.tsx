import type { PollApi } from "../lib/polls";
import { Face, setAgentLabel } from "./file-details";
import { CommentsContext, type CommentsApi, type CommentsHost } from "../lib/comments";
import { Fragment, useState, useRef, useEffect, useLayoutEffect, useCallback, useMemo, useId } from "react";
import { motion, LayoutGroup, AnimatePresence } from "framer-motion";
import { useStickToBottom } from "use-stick-to-bottom";
import { MessageBubble, quoteName } from "./message";
import { Files, InlineInput, DropdownMenu, type MenuItem } from "./files";
import { Canvas, NEW_DESIGN, type CanvasFile, type MakeItem } from "./canvas";
import { APP_DATA_EVENT, TURN_END_EVENT, appScope } from "./app-bridge";
import { editWorkingPath, ext, isDesignEditor, saveBlob, shownName } from "./canvas-utils";
import { AppsPanel } from "./apps-panel";
import { TrashView, type TrashRow } from "./trash-view";
import { SearchDialog, type Kind } from "./search-dialog";
import { InboxBell } from "./inbox";
import { useInbox } from "../hooks/use-inbox";
import { useApps, parseManifest, type AppInfo } from "../hooks/use-apps";
import { AppsGallery, type Catalog, type Offered, type StoreActions } from "./apps-store";
import { setLook, type Look } from "../lib/app-look";
import { Popover } from "./popover";
import { Icon, IconButton, Spinner, type IconName } from "./icon";
import { ConnectContext } from "./connect-card";
import { RoutinesContext, uiDir, type Routine } from "./routine-card";
import { RoutineDialog, RoutinesPanel, RoutinesStart } from "./routines-panel";
import { ApprovalCard, ApprovalContext, waitingCard, type Answer } from "./approval-card";
import { ConnectorsContext } from "./parts/tool-call";
import { FileActions } from "./parts/file-part";
import { IMAGE_FILE } from "./parts/gallery";
import { ConnectorsDialog, connectorLabel, openAuth, type Connector } from "./connectors-dialog";
import { CyclsLogo } from "./cycls-logo";
import { GlowStar, Star } from "./cycls-star";
import { LoadingBar } from "./loading-bar";
import { InputBox } from "./input-box";
import { ShareDialog, type ShareLink, type ShareLinks } from "./share-dialog";
import { PricingCards } from "./pricing-cards";
import { UserMenu, type UserInfo, type PlanInfo } from "./user-menu";
import { SettingsDialog } from "./settings-dialog";
import { ImportChatsDialog, SERVICES } from "./import-chats";
import { WorkspaceMenu, type People, type WorkspacesMenu } from "./workspace-switcher";
import { isTeamChat, type Attachment, type ChatApi, type Message, type AppConfig, type SendExtra, type Part, type Connection, type Quote } from "../hooks/use-chat";
import { UpgradeContext, UsageLine, nearLimit, usedUp, firstTime, useLimitOpensPlans } from "./usage";
import type { BrandKit, DesignVersion, FetchVersioned, FileChange, FileCheck, FileEntry, FileInfo, OfficeEditorApi, VideoEditorApi, WriteFile } from "../hooks/use-files";
import { designCommandDetail, designSelection, detachDesignEditorsUnder, flushAllDesignEditors, flushDesignEditor, flushDesignEditorsUnder, type DesignHost, type DesignLive, type DesignSelection } from "./design-editor-view";
import { docsCommandDetail, flushAllSheetsEditors, sheetsCommandDetail, sheetsEditorsOpen } from "./sheets-editor-view";
import { detachVideoEditorsUnder, flushAllVideoEditors, flushVideoEditorsUnder, refreshVideoEditors, reloadVideoEditors } from "./video-editor-view";
import { t, getLang, setLang, useLang, stepText, langOf, timeAgo } from "../lib/i18n";
import { blankDocx, blankXlsx } from "../lib/blank-office";
import { track } from "../lib/analytics";
import { useWarmService } from "../lib/warm";
import { someoneHere } from "../lib/here";
import { toggleDark, cn, followUpsEnabled, askEnabled, slide } from "../lib/utils";
import { useToast } from "../lib/toast";
import { useSpeechRecognition } from "../hooks/use-speech";
import { useUrlParam } from "../hooks/use-url-param";
import { useMediaQuery } from "../hooks/use-media-query";
import { usePaneWidth } from "../hooks/use-pane-width";
import { useEscape, useEscapeFallback } from "../hooks/use-escape";
import { useHeldSend, uploading } from "../hooks/use-held-send";
import { SUGGESTIONS } from "./suggestions-data";
import { useExampleComposer } from "./examples";
import { Welcome } from "./welcome";
import { FileTile } from "./parts/file-part";
import { AgentDock } from "./agent-dock";
import { setPushApi } from "../lib/notifications";
import { AskCard, type AskQuestion } from "./ask-card";
import { Surfaces } from "./surfaces";
import { SurveyStrip, useSurvey } from "./survey-strip";
import { AppBanner } from "./app-banner";
import type { DeckOp } from "./deck-view";

export interface PassAgent {
  slug: string;
  title: string;
  title_ar?: string;
  description: string;
  description_ar?: string;
  link: string;
  icon_svg?: string;
}

// The places the side panel opens, each a tab of the canvas beside the chat: the chat always stays.
type Page = "files" | "apps" | "routines" | "team" | "shared" | "trash";

export interface AccountInfo {
  user: UserInfo;
  plan?: PlanInfo;
  freePlan?: boolean;   // the top bar's Subscribe: billing on for this agent, the payer on a free plan
  apple?: "live" | "lapsed";   // an iOS subscriber's Apple purchase, as their profile keeps it: in force, or past its end
  org?: { id: string; name: string } | null;
  activeOrg?: { id: string; name: string; imageUrl?: string; role?: string };   // role: the person's in it (org:admin, org:member)
  orgs?: { id: string; name: string; imageUrl: string }[];
  onSignOut: () => void;
  onManageAccount: () => void;
  onCreateOrg: () => void;
  onManageOrg: () => void;
  onSwitchOrg: (orgId: string | null) => void;
  workspaces?: WorkspacesMenu;
}

const isUnder = (path: string, prefix: string) => path === prefix || path.startsWith(`${prefix}/`);

// A file found across the workspace (a search, Recent): where it is, and its size and date for the columns.
export type FileHit = { name: string; path: string; kind?: string; size?: number; modified?: string };

// A file the open chat made or changed, was sent or named: where it is, and who and when.
export type ChatFile = FileChange & { path: string };

export interface FilesPanelProps {
  chatFiles?: ChatFile[] | null;
  make?: MakeItem[];   // Files' "Make something new"
  entries: FileEntry[];
  path: string;
  loading: boolean;
  onNavigate: (dir: string) => void;
  // Re-list bypassing the server's catalog cache; use after our own writes.
  onReload: (dir: string) => void;
  onUpload: (dir: string, file: File) => Promise<void>;
  onUploadBatch?: (dir: string, files: { rel: string; file: File }[]) => Promise<void>;
  onMkdir: (dir: string, name: string) => Promise<void>;
  onRename: (from: string, to: string) => Promise<void>;
  onDelete: (path: string) => Promise<{ trash_id: string; kind: string } | void>;   // a move into the trash
  onListTrash?: () => Promise<TrashRow[]>;
  onRestoreTrash?: (id: string, kind: string, method: string) => Promise<string>;
  onPurgeTrash?: (id: string, kind: string) => Promise<void>;
  onEmptyTrash?: () => Promise<void>;
  onOpenFile: (path: string, silent?: boolean) => Promise<string>;
  readFile: (path: string) => Promise<string>;
  writeFile: WriteFile;   // binary too — the .fig editor writes raw bytes
  writeNew?: (path: string, data: BlobPart) => Promise<string>;  // never overwrites: the server picks a free name
  newDesign?: (body: { name?: string; size?: string | [number, number]; background?: string }) => Promise<{ path: string; name: string; size: [number, number] }>;
  exportDesign?: (path: string, format: "pdf" | "png", page?: string) => Promise<string>;   // a PDF / PNG beside the design
  brand?: () => Promise<BrandKit | null>;                        // for the design editor
  fetchVersioned?: FetchVersioned;                               // a design with its version (its saves' base)
  videoEditor?: VideoEditorApi;                                  // the video editor's routes (sessions, renders)
  officeEditor?: OfficeEditorApi;                                // Cycls Sheets: may a file open in the editor
  designLive?: (path: string) => Promise<DesignLive | null>;     // a design's live room + this person's pass (null: it opens alone)
  listVersions?: (path: string) => Promise<DesignVersion[]>;
  versionBlob?: (path: string, id: string) => Promise<Blob>;
  versionPreview?: (path: string, id: string) => Promise<Blob>;
  restoreVersion?: (path: string, id: string) => Promise<{ version: string }>;
  onNewDesign?: () => void;
  deckOp?: (path: string, body: DeckOp) => Promise<unknown>;    // the deck viewer's slide moves / copies / deletes
  pollsFor?: (deck: string) => PollApi;                         // live polls when the owner presents a deck
  comments?: CommentsApi;
  fetchConnector?: (name: string, path: string, init: { method: string; headers: Record<string, string>; body?: string }) => Promise<{ status: number; body: string; contentType: string }>;
  appData?: (slug: string, op: Record<string, unknown>) => Promise<unknown>;
  searchFiles?: (query: string, limit?: number) => Promise<FileHit[]>;
  recentFiles?: (limit?: number) => Promise<FileHit[]>;   // the workspace's newest files, for Files' Recent
  listFolders: () => Promise<{ name: string; path: string }[]>;
  fileInfo?: (path: string) => Promise<FileInfo>;
  checkFile?: (path: string) => Promise<FileCheck>;   // still there, or the trash entry it can come back from
  onOpenChat?: (id: string) => void;
  onShareFile?: (path: string, audience: string) => Promise<string>;
  shareLinks?: ShareLinks;   // what's already shared, for the Share popover
  shared?: Record<string, string>;   // a shared file's path → who can open it, for its mark
  onSharesChanged?: () => void;
  onOpenInCanvas?: (path: string, name: string) => void;
  maxUpload?: number;   // per-file cap (MB) for the client pre-check
  org?: { id: string; name: string } | null;
}

// A message composed while the agent was still working, waiting its turn.
interface Queued {
  extra?: SendExtra;
  id: string;
  text: string;
  attachments?: Attachment[];
  origin: string;
}

// The side panel's toggle: filled as a hover fills a button, glowing under the pointer; 34px, its icon 18px
const TOGGLE = "text-foreground hover:bg-transparent [&>svg]:size-4.5 ltr:[&>svg]:-scale-x-100";
const CANVAS_TOGGLE = "text-foreground hover:bg-transparent [&>svg]:size-4.5 rtl:[&>svg]:-scale-x-100";   // its pane on the other side: the icon mirrored   // the side panel's toggle: the icon alone, no fill, no glow

type ChatRow = { id: string; title: string; updatedAt: string; favoritedAt?: string; run?: string | null; team?: boolean; unread?: boolean; mention?: boolean;
                 waiting?: boolean;   // a card in it waits on you: an approval, a question
                 source?: string };   // the assistant it was held in, before it was brought here
// Switching workspace remounts Chat: each one keeps what it showed — the open chat, the canvas tabs, the chat list, its
// people — and shows it again at once when it's back, while the fresh copy loads.
const kept = new Map<string, { chat: string | null; tabs: CanvasFile[]; active: string | null; hidden: boolean; chats: ChatRow[]; members: People["members"] }>();

export function Chat({ chat, onShare, files, account, config, view = "" }: {
  chat: ChatApi;
  onShare?: (audience: string, id?: string) => Promise<string>;   // the open chat, or the one named
  files?: FilesPanelProps;
  account?: AccountInfo | null;
  config?: AppConfig | null;
  view?: string;   // the account, org and workspace, which `kept` is keyed by
}) {
  const { messages, isStreaming, attached, runsEnded, runStatus, runStartedAt, chatLoading, chatId, markCard, send: onSend, retry: onRetry, connection, reconnect: onReconnect, regenerate: onRegenerate, stop: onStop, clear: onClear, listShares: onListShares, deleteShare: onDeleteShare, listChats: onListChats, loadChat: onLoadChat, deleteChat: onDeleteChat, moveToTeam: onMoveToTeam, older, loadOlder: onLoadOlder, live, react: onReact, rewrite: onRewrite, typing: onTyping, markRead: onMarkRead, renameChat: onRenameChat, setFavorite: onSetFavorite, uploadFile, authHeaders, api, setUIHandler, setRestoreHandler } = chat;
  const { user, plan, freePlan, apple, org, activeOrg, orgs, onSignOut, onManageAccount, onCreateOrg, onManageOrg, onSwitchOrg, workspaces } = account ?? ({} as Partial<AccountInfo>);
  const { name, pass_metadata: passMetadata, voice, suggestions, examples_enabled: examplesEnabled } = config ?? {};

  const lang = useLang();
  const { error: toastError, info: toastInfo, undo: toastUndo, action: toastAction } = useToast();
  const isAr = lang === "ar";
  // logo and brand inherit from en; name/description stay per-locale.
  const _active = passMetadata?.[isAr ? "ar" : "en"];
  const _en = passMetadata?.en;
  const meta = _active
    ? { ..._active, logo: _active.logo || _en?.logo || "", brand: _active.brand || _en?.brand || "" }
    : _en;
  setAgentLabel((id) => (id === name && meta?.name) || id.charAt(0).toUpperCase() + id.slice(1));
  // A team workspace has two kinds of chat, the agent's (each person's own) and the team's; the open one says which.
  const teamWs = workspaces?.active?.type === "team";
  const [chatKind, setChatKind] = useState<"agent" | "team">("agent");
  useEffect(() => { if (chatId) setChatKind(isTeamChat(chatId) ? "team" : "agent"); }, [chatId]);
  // "+ New routine": a new chat whose empty screen is the routines one, the agent's examples and the message box. A
  // routine is the agent's to make, so what is sent there is a chat with the agent, whichever kind was open before.
  const [routineStart, setRoutineStart] = useState(false);
  const inTeam = teamWs && !routineStart && (chatId ? isTeamChat(chatId) : chatKind === "team");
  const agentNames = [meta?.name, passMetadata?.en?.name, passMetadata?.ar?.name, name].filter(Boolean).map((n) => `@${n!.toLowerCase()}`);
  const [was] = useState(() => kept.get(view));
  // A chat about to open — the one kept here, or the address's — shows as loading, never the empty screen first.
  const [opening, setOpening] = useState(() => !!(was?.chat || (account && new URLSearchParams(window.location.search).has("id"))));
  useEffect(() => { if (chatLoading) setOpening(false); }, [chatLoading]);
  // The team workspace's people: on General everyone in the org but those it lists, elsewhere those it lists.
  const [members, setMembers] = useState<People["members"]>(was?.members ?? []);
  useEffect(() => {
    const w = workspaces?.active;
    if (w?.type !== "team") { setMembers([]); return; }
    workspaces!.fetchMembers(w.id).then((rows) => {
      const listed = new Set(rows.map((r) => r.user_id));
      setMembers(workspaces!.orgMembers.filter((m) => listed.has(m.id) !== !!w.builtin).map((m) => ({ ...m, you: m.id === user?.id })));
    }).catch(() => setMembers([]));
  }, [workspaces?.active?.id, workspaces?.orgMembers.length]);   // eslint-disable-line react-hooks/exhaustive-deps
  const team = useMemo(() => (inTeam ? { agent: meta?.name || name || "", logo: meta?.logo, names: [meta?.name || name || "", "all", ...members.map((m) => m.name)],
                                         people: Object.fromEntries(members.map((m) => [m.id, m.name])), me: user?.id } : undefined),
    [inTeam, meta?.name, meta?.logo, name, members, user?.id]);
  // A team chat reads like a conversation: a line where each day begins, and one person's messages in a row
  // (minutes apart) under one name and one face.
  const shown = useMemo(() => {
    const have = new Set(messages.flatMap((m) => (m.id ? [m.id] : [])));
    const held = live.held.filter((m) => !m.id || !have.has(m.id));
    return held.length ? [...messages, ...held] : messages;
  }, [messages, live.held]);
  // Someone else's request: the others see it worked on, may still write to the team, and only its asker stops it.
  const othersRun = !!(inTeam && runStatus === "running" && !attached && live.asker && !live.asker.you);
  const marks = useMemo(() => {
    if (!team) return null;
    const who = (m: Message) => (m.role === "user" ? (m.by && !m.by.you ? m.by.id : "") : null);
    const near = (a?: Message, b?: Message) => !!a && !!b && who(a) !== null && who(a) === who(b)
      && (!a.at || !b.at || Math.abs(Date.parse(b.at) - Date.parse(a.at)) < 5 * 60e3);
    let day = "";
    return shown.map((m, i) => {
      const d = m.at ? new Date(m.at).toDateString() : "";
      const begins = !!d && d !== day;
      if (d) day = d;
      return { day: begins ? m.at : undefined, first: begins || !near(shown[i - 1], m), last: !near(m, shown[i + 1]) };
    });
  }, [team, shown]);
  const inputPlaceholder = inTeam ? t("teamPlaceholder").replace("{agent}", meta?.name || name || "")
    : meta ? (isAr ? `اسأل ${meta.name}` : `Ask ${meta.name}`)
    : undefined;
  // A prompt drafted before sign-in (public shell, example card) survives the
  // auth round-trip here — consumed once, so later remounts start clean.
  const [input, setInput] = useState(() => {
    const draft = sessionStorage.getItem("cycls_draft");
    if (draft) sessionStorage.removeItem("cycls_draft");
    return draft || "";
  });
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [exploreOpen, setExploreOpen] = useState(false);
  const [exploreAgents, setExploreAgents] = useState<PassAgent[]>([]);
  const [exploreLoading, setExploreLoading] = useState(false);
  // The side panel: open or folded as it was left on this computer, open the first time (as ChatGPT's sidebar), and so
  // through the remount a workspace or org switch makes. A phone's starts closed: it opens over the chat.
  const wide = () => window.matchMedia("(min-width: 1024px)").matches;
  const [filesOpen, _setFilesOpen] = useState(() => wide() && localStorage.getItem("cycls_panel") !== "0");
  const setFilesOpen = useCallback((v: boolean | ((p: boolean) => boolean)) => {
    _setFilesOpen((prev) => {
      const next = typeof v === "function" ? v(prev) : v;
      if (wide()) localStorage.setItem("cycls_panel", next ? "1" : "0");
      return next;
    });
  }, []);
  const [moreAt, setMoreAt] = useState<DOMRect | null>(null);   // the panel's More, open beside its row: the team, connectors, instructions, shared links, the trash
  useEffect(() => setMoreAt(null), [lang]);   // the panel moves to the other side: its menu closes rather than float where it was
  // The agent's `suggest` tool offers ONE follow-up message at a time — a
  // chip above the composer; click sends it, ArrowUp pulls it in to edit.
  const [followUp, setFollowUp] = useState<string | null>(null);
  const [followUpsOn, setFollowUpsOn] = useState(followUpsEnabled);
  // Messages composed while the agent is still working. They flush one at a
  // time when a run ends on its own; an explicit Stop *holds* the queue
  // instead, so interrupting a run that went wrong doesn't immediately fire
  // the next message into it.
  const [queued, setQueued] = useState<Queued[]>([]);
  // `queuedRef` is the source of truth every writer updates in the same tick,
  // so a click can't race the stream-end flush on a stale copy; `queued` is
  // just its rendered shadow.
  const queuedRef = useRef<Queued[]>([]);
  const heldRef = useRef(false);
  const wasStreamingRef = useRef(false);
  // The agent's `ask` tool — up to three questions on one card above the
  // composer. The options are shortcuts, not a constraint: typing any reply
  // answers it too.
  const [ask, setAsk] = useState<{ questions: AskQuestion[] } | null>(null);
  // The directory: what the deployment offers, refreshed whenever a grant changes.
  const [connectors, setConnectors] = useState<Connector[] | null>(null);
  const [connectorsOpen, setConnectorsOpen] = useState<{ name?: string; tab?: "skills" | "apps" } | null>(null);
  // @-pills: connectors this message is about. They ride the request and clear on send.
  const [pills, setPills] = useState<Connector[]>([]);
  const pillsRef = useRef<Connector[]>([]);
  useEffect(() => { pillsRef.current = pills; }, [pills]);
  const typedRef = useRef(0);   // the others are told you are typing, every few seconds while you do
  useEffect(() => {
    if (!inTeam || !chatId || !input.trim() || Date.now() - typedRef.current < 3000) return;
    typedRef.current = Date.now();
    onTyping?.();
  }, [input]);   // eslint-disable-line react-hooks/exhaustive-deps
  // The composer's text, read by the mention search without making it a dependency — a callback that
  // changed per keystroke would restart the picker's debounce.
  const inputRef = useRef(input);
  useEffect(() => { inputRef.current = input; }, [input]);
  const addPill = (c: Connector, source: string) => {
    setPills((ps) => (ps.some((p) => p.name === c.name) ? ps : [...ps, c]));
    track("connector_mentioned", { connector: c.name, source });
  };
  const loadConnectors = useCallback(() => {
    if (account) api("/connectors", { silent: true }).then((r) => r.json()).then(setConnectors).catch(() => setConnectors([]));
  }, [account?.activeOrg?.id]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { loadConnectors(); }, [loadConnectors]);
  const openConnectors = (source: string, name?: string, tab?: "skills" | "apps") => {
    track("connector_directory_opened", { source, tab: tab ?? "connectors" });
    loadConnectors();
    setConnectorsOpen({ name, tab });
  };
  useEffect(() => {   // the callback tab reports success: the card goes away, the directory refreshes
    const done = (e: MessageEvent) => {
      if (e.origin !== window.location.origin) return;
      if (e.data?.type === "cycls:connected") { loadConnectors(); goOn.current(e.data.connector); }
      else if (e.data?.type === "cycls:connect_failed") loadConnectors();   // the popup says why; the card stays, the directory shows it unconnected
    };
    window.addEventListener("message", done);
    return () => window.removeEventListener("message", done);
  }, [loadConnectors]);
  // Typing takes over: the moment the user starts composing, the agent's
  // chip and card yield — their own words beat our prompts.
  const prevInputRef = useRef(input);
  useEffect(() => {
    const started = !prevInputRef.current.trim() && !!input.trim();
    prevInputRef.current = input;
    if (!started) return;
    setFollowUp(null);
    setHushed(true);
    setAsk((cur) => {
      if (cur) track("ask_dismissed", { chat_id: chatId, method: "typed" });
      return null;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [input]);
  useEffect(() => {
    const sync = () => {
      setFollowUpsOn(followUpsEnabled());
      if (!followUpsEnabled()) setFollowUp(null);
      if (!askEnabled()) setAsk(null);
    };
    window.addEventListener("followupschange", sync);
    window.addEventListener("askchange", sync);
    return () => {
      window.removeEventListener("followupschange", sync);
      window.removeEventListener("askchange", sync);
    };
  }, []);
  useEffect(() => {
    setFollowUp(null);
    setAsk(null);
    setPills([]);
    setReplyTo(null);
    queuedRef.current = [];
    setQueued([]);
    heldRef.current = false;
  }, [chatId]);
  // Prompts and surveys wait for a finished turn: nobody is asked anything
  // before the product has done something for them.
  const [turnsDone, setTurnsDone] = useState(0);
  const wasStreaming = useRef(false);
  useEffect(() => {
    if (wasStreaming.current && !isStreaming && messages.length) setTurnsDone((n) => n + 1);
    wasStreaming.current = isStreaming;
  }, [isStreaming, messages.length]);
  const [survey, setSurvey] = useSurvey(turnsDone > 0);
  // Typing hushes every surface — prompt, tip, survey — until the next turn.
  const [hushed, setHushed] = useState(false);
  useEffect(() => { setHushed(false); }, [turnsDone]);
  const [canvasTabs, setCanvasTabs] = useState<CanvasFile[]>(() => (was?.tabs ?? []).filter((f) => !f.page));
  const [canvasActive, setCanvasActive] = useState<string | null>(was?.active ?? null);
  const [canvasHidden, setCanvasHidden] = useState(was?.hidden ?? false);
  const [page, setPage] = useState<Page | null>(null);   // a place in the chat's place
  const [from, setFrom] = useState<Page | null>(null);   // the place the file in the canvas was opened from, the whole screen
  // "Add selection": the visible design's selection, and the one attached to the draft.
  const activeDesign = canvasHidden ? null : (canvasActive ?? canvasTabs[canvasTabs.length - 1]?.path ?? null);
  const [designSel, setDesignSel] = useState<DesignSelection | null>(null);
  const [attachedSel, setAttachedSel] = useState<DesignSelection | null>(null);
  const [replyTo, setReplyTo] = useState<Quote | null>(null);   // a team chat's message the next one answers
  useEffect(() => {
    setDesignSel(activeDesign ? designSelection(activeDesign) : null);
    const onSelection = (e: Event) => {
      const sel = (e as CustomEvent).detail as DesignSelection;
      if (sel?.path === activeDesign) setDesignSel(sel.nodes.length ? sel : null);
    };
    window.addEventListener("cycls:design-selection", onSelection);
    return () => window.removeEventListener("cycls:design-selection", onSelection);
  }, [activeDesign]);
  // "Ask Cycls" in the video editor: the selection is attached to the message, and the composer is
  // the next thing typed into.
  useEffect(() => {
    const onAsk = (e: Event) => {
      const sel = (e as CustomEvent).detail as DesignSelection;
      if (!sel?.nodes?.length) return;
      setAttachedSel(sel);
      requestAnimationFrame(() => textareaRef.current?.focus());
    };
    window.addEventListener("cycls:ask-selection", onAsk);
    return () => window.removeEventListener("cycls:ask-selection", onAsk);
  }, []);
  const [rightExpanded, setRightExpanded] = useState(false);
  const isDesktop = useMediaQuery("(min-width: 1024px)");
  // Folded on a desktop, the panel is its toggle alone in the corner, as claude.ai's sidebar: the pointer resting on it
  // brings the panel over the page, gone when the pointer leaves it, and a click keeps it. Folded under the pointer, it
  // waits for the pointer to leave the toggle first. Kept from a peek, it stays over the page until it is docked.
  const [peek, setPeek] = useState(false);
  const peekTimer = useRef(0), quiet = useRef(false), peeked = useRef(false);
  const peekTo = (on: boolean) => { clearTimeout(peekTimer.current); peekTimer.current = window.setTimeout(() => setPeek(on), on ? 80 : 200); };
  const peeking = isDesktop && peek && !filesOpen;
  useEffect(() => { peeked.current = peeking; });
  useEffect(() => { if (!filesOpen) setPeek(false); }, [filesOpen]);

  const openFileInCanvas = useCallback((path: string, name?: string, ident?: Partial<CanvasFile>) => {
    setCanvasTabs((tabs) => (tabs.some((f) => f.path === path) ? (ident ? tabs.map((f) => (f.path === path ? { ...f, ...ident } : f)) : tabs)
      : [...tabs, { ...ident, path, name: name || path.split("/").pop() || path }]));
    setCanvasActive(path);
    setCanvasHidden(false);
  }, []);

  // The agent's turn is over: the designs it worked on show as their previews again.
  useEffect(() => {
    if (!isStreaming) setCanvasTabs((tabs) => (tabs.some((f) => f.live) ? tabs.map((f) => (f.live ? { ...f, live: false } : f)) : tabs));
  }, [isStreaming]);

  // A deliverable being written opens the canvas in a working state — the
  // path arrives in the live edit step's streamed args. Desktop only.
  const [workingPaths, setWorkingPaths] = useState<string[]>([]);
  useEffect(() => {
    if (!isStreaming) { setWorkingPaths((ws) => (ws.length ? [] : ws)); return; }
    if (!isDesktop) return;
    const last = messages[messages.length - 1];
    if (last?.role !== "assistant") return;
    for (const p of last.parts || []) {
      if (p.type !== "step" || p.tool_name !== "Editing") continue;
      const path = editWorkingPath(p.step, p.args);
      if (path && !workingPaths.includes(path)) {
        setWorkingPaths((ws) => (ws.includes(path) ? ws : [...ws, path]));
        openFileInCanvas(path);
        track("canvas_loader_shown", { path });
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messages, isStreaming, isDesktop]);
  const closeCanvasTab = useCallback((path: string) => {
    setCanvasTabs((tabs) => tabs.filter((f) => f.path !== path));
    setCanvasActive((a) => (a === path ? null : a));
  }, []);
  // Hiding or closing the canvas unmounts its design and video editors: flush them first.
  const hideCanvas = useCallback(() => { void Promise.all([flushAllDesignEditors(1500), flushAllVideoEditors(1500)]).then(() => setCanvasHidden(true)); }, []);
  const { apps, loading: appsLoading, refresh: refreshApps } = useApps();
  // The UI handler resolves an app by path without re-subscribing on every load.
  const appsRef = useRef<AppInfo[]>([]);
  useEffect(() => { appsRef.current = apps; }, [apps]);
  const openApp = useCallback((app: AppInfo) => {
    openFileInCanvas(app.entry, app.name, {
      icon: app.icon, iconSrc: app.iconSrc, letter: app.letter,
    });
  }, [openFileInCanvas]);
  const { width: panelWidth, startResize, resizing: railResizing } = usePaneWidth("cycls_rail_width", 320, 240, 80, 0,
    () => setFilesOpen(false), 0.5, 0, isAr ? "right" : "left");
  const [searchOpen, setSearchOpen] = useState(false);
  // Survives the ChatApp remount on org/workspace switch (App keys by org), so
  // changing context inside the settings dialog doesn't close it.
  const [importing, setImporting] = useState(false);   // chats from Claude or ChatGPT
  const [settingsOpen, _setSettingsOpen] = useState(() => sessionStorage.getItem("cycls_settings") === "1");
  // A workspace is managed in Settings: the navbar's members button opens it there, on that workspace.
  const [settingsWs, setSettingsWs] = useState<string | null>(null);
  const setSettingsOpen = useCallback((v: boolean) => {
    _setSettingsOpen(v);
    if (v) sessionStorage.setItem("cycls_settings", "1");
    else { sessionStorage.removeItem("cycls_settings"); setSettingsWs(null); }
  }, []);
  const wsNav = workspaces && { ...workspaces, onManage: (id: string) => { setSettingsWs(id); setSettingsOpen(true); } };
  // A team workspace's people, at the top in every chat of it, not only its team chats, on a phone too.
  const ws = workspaces?.active;
  const people = teamWs && members.length > 0 && ws ? { members, ws,
    onManage: ["owner", "admin"].includes(ws.role ?? "") ? () => wsNav!.onManage(ws.id) : undefined } : undefined;
  // A search hit in another workspace: that workspace opens, and it opens the hit as it loads (?id= ?file= ?app=).
  const here = ws?.id ?? `u-${user?.id}`;
  const openHit = (kind: Kind, key: string, at?: string) => {
    if (!isDesktop) setFilesOpen(false);   // a phone's panel, where search and the bell are, makes way for what opens
    if (wsNav && at && at !== here) {
      wsNav.onSwitch(at.startsWith("u-") ? null : at);
      window.history.replaceState({}, "", `?${{ chats: "id", files: "file", apps: "app" }[kind]}=${encodeURIComponent(key)}`);
    } else if (kind === "chats") onLoadChat?.(key);
    else if (kind === "files") void openNamed(key);
    else { const app = apps.find((a) => a.slug === key); if (app) openApp(app); }
  };
  const inbox = useInbox(api, !!account, chatId);
  // Push: the provider reaches our server as the signed-in person, and a notification clicked opens its chat here.
  useEffect(() => { setPushApi(account ? api : null); }, [api, account?.user?.id]);   // eslint-disable-line react-hooks/exhaustive-deps
  const openRef = useRef(openHit);
  openRef.current = openHit;
  useEffect(() => {
    if (!navigator.serviceWorker) return;
    const got = (e: MessageEvent) => { if (e.data?.type === "cycls:open" && e.data.chat) openRef.current("chats", e.data.chat, e.data.ws); };
    navigator.serviceWorker.addEventListener("message", got);
    return () => navigator.serviceWorker.removeEventListener("message", got);
  }, []);
  useUrlParam("ws", (at) => {   // a push's link: the chat, in its own workspace
    const id = new URLSearchParams(window.location.search).get("id");
    if (wsNav && at !== here) {
      wsNav.onSwitch(at.startsWith("u-") ? null : at);
      if (id) window.history.replaceState({}, "", `?id=${encodeURIComponent(id)}`);
    }
  });
  useUrlParam("file", openFileInCanvas);
  useUrlParam("app", (slug) => { const app = apps.find((a) => a.slug === slug); if (app) openApp(app); }, !appsLoading);
  const [shares, setShares] = useState<{ token: string; path: string; audience: string; title: string; shared_at: string; url: string }[]>([]);
  // What this person has shared, for the marks in Chats and Files: a chat's id or a file's path → who can open it.
  const loadShares = () => { if (onListShares && account) onListShares().then(setShares).catch(() => {}); };
  const sharedOf = (kind: "chat" | "file") =>
    Object.fromEntries(shares.filter((s) => s.path.startsWith(`${kind}/`)).map((s) => [s.path.slice(kind.length + 1), s.audience || "public"]));
  const [sharingChat, setSharingChat] = useState<{ id: string; title: string; at?: DOMRect } | null>(null);   // at: what it opens beside
  const [chats, setChats] = useState<ChatRow[]>(was?.chats ?? []);
  useEffect(() => { kept.set(view, { chat: chatId, tabs: canvasTabs, active: canvasActive, hidden: canvasHidden, chats, members }); },
    [view, chatId, canvasTabs, canvasActive, canvasHidden, chats, members]);
  const [chatsLoading, setChatsLoading] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const examples = useExampleComposer(input, setInput, textareaRef);   // the empty screen's gallery and the composer
  const fileInputRef = useRef<HTMLInputElement>(null);
  const { scrollRef, contentRef, scrollToBottom } = useStickToBottom();
  // A chat opens on its newest: reaching the top reads the page before, and the view stays where it was.
  const topRef = useRef<HTMLDivElement>(null);
  const fromBottomRef = useRef<number | null>(null);
  useEffect(() => {
    const el = topRef.current;
    if (!el || !older) return;
    const seen = new IntersectionObserver(([e]) => {
      const box = scrollRef.current;
      if (!e.isIntersecting || !box) return;
      fromBottomRef.current = box.scrollHeight - box.scrollTop;
      void onLoadOlder?.();
    }, { root: scrollRef.current });
    seen.observe(el);
    return () => seen.disconnect();
  }, [older, chatId, chatLoading]);   // eslint-disable-line react-hooks/exhaustive-deps
  useLayoutEffect(() => {
    const box = scrollRef.current, from = fromBottomRef.current;
    if (box && from != null) { box.scrollTop = box.scrollHeight - from; fromBottomRef.current = null; }
  }, [messages]);   // eslint-disable-line react-hooks/exhaustive-deps

  const handleSubmitRef = useRef<(overrideText?: string, origin?: string, extra?: SendExtra) => void>(() => {});
  const peekDock = useRef(() => {});
  // The connect card in the agent's message: Connect signs in; once a connector its last message waits on is linked,
  // the agent carries on by itself; Not now tells it to go on without.
  const labelOf = (name: string) => connectorLabel(connectors?.find((c) => c.name === name) ?? { name });
  const goOn = useRef<(name?: string) => void>(() => {});
  goOn.current = (name) => {
    const last = messages[messages.length - 1];
    const waits = last?.role === "assistant" && last.parts?.some((p) => p.type === "card" && p.card?.action === "connect"
      && ((p.card.connectors as string[] | undefined) ?? [p.card.connector]).includes(name));
    if (name && waits && !isStreaming) handleSubmitRef.current(t("connectedGoOn").replace("{name}", labelOf(name)), "connect");
  };
  // A routine's card in the agent's message: Set up, Save and Delete are the person's; Run now opens the run to watch.
  const [routineList, setRoutineList] = useState<Routine[] | null>(null);
  const loadRoutines = useCallback(() => {
    if (config?.routines && account) api("/routines", { silent: true }).then((r) => r.json()).then(setRoutineList).catch(() => {});
  }, [api, config?.routines, account?.activeOrg?.id]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { loadRoutines(); }, [loadRoutines]);
  const routinesCtx = {
    routines: routineList,
    connectors: connectors ?? undefined,
    make: async (r: Routine) => { await api("/routines", { method: "POST", json: r }); track("routine_set_up", { every: r.when.every }); loadRoutines(); },
    save: async (id: string, patch: Partial<Routine>) => { await api(`/routines/${id}`, { method: "PATCH", json: patch }); loadRoutines(); },
    remove: async (id: string) => { await api(`/routines/${id}`, { method: "DELETE" }); track("routine_deleted", {}); loadRoutines(); },
    now: async (id: string) => {
      const { chat: run } = await (await api(`/routines/${id}/now`, { method: "POST" })).json();
      track("routine_run_now", {});
      loadRoutines();
      onLoadChat?.(run);
    },
    edit: (routine: Routine, onSave: (r: Routine) => Promise<void> | void) => setEditing({ routine, onSave }),
    open: (path: string) => { openFileInCanvas(path); if (!isDesktop) setFilesOpen(false); },
    connect: (name: string) => void connectCard.connect(name),
  };
  const [editing, setEditing] = useState<{ routine: Routine; onSave: (r: Routine) => Promise<void> | void } | null>(null);
  const newRoutine = () => { onClear?.(); setRoutineStart(true); if (!isDesktop) setFilesOpen(false); };
  const connectCard = {
    connectors: connectors ?? undefined,
    connect: async (name: string) => {
      track("connector_connect_clicked", { connector: name, source: "card", chat_id: chatId });
      if (connectors?.find((c) => c.name === name)?.kind === "key") return openConnectors("card", name);
      const { url } = await (await api(`/connectors/${name}/authorize`, { method: "POST" })).json();
      openAuth(url, loadConnectors);
    },
    skip: (names: string[]) => {
      track("connector_dismissed", { connector: names.join(",") });
      handleSubmitRef.current(t("goOnWithout").replace("{name}", names.map(labelOf).join(", ")), "connect");
    },
  };
  // Send pressed while a file uploads: held, shown, and sent by itself when the uploads finish.
  const { held: heldSend, request: holdSend, cancel: cancelHeld } = useHeldSend({
    input, attachments, send: (origin, extra) => handleSubmitRef.current(undefined, origin, extra),
  });
  const [pricingFor, setPricingFor] = useState<"user" | "organization" | null>(null);
  const [pricingWhy, setPricingWhy] = useState<string | undefined>();   // "limit" when the agent's limit opened it
  const openPricing = useCallback((payer: "user" | "organization", source: string, why?: string) => {
    setPricingFor(payer);
    setPricingWhy(why);
    track("plan_modal_opened", { payer_type: payer, source, ...(why ? { why } : {}) });
  }, []);
  const upgrade = useCallback(() => openPricing(activeOrg ? "organization" : "user", "usage", usedUp(usageRef.current) ? "limit" : undefined),
    [openPricing, activeOrg]);
  const upgradeWith = useMemo(() => ({ upgrade, agent: meta?.name || name }), [upgrade, meta?.name, name]);
  // The agent's limit, as its last reply reported it. The ref is read by the same stream's plans event.
  const [usage, setUsage] = useState<Part | null>(null);
  const usageRef = useRef<Part | null>(null);
  const closePricing = useCallback((method: string) => {
    setPricingFor((cur) => {
      if (cur) track("plan_modal_closed", { payer_type: cur, method });
      return null;
    });
  }, []);

  useUrlParam("plans", (plans) => {
    if (plans === "b2c") openPricing("user", "url_param");
    else if (plans === "b2b") activeOrg ? openPricing("organization", "url_param") : onCreateOrg?.();
  });

  const limitPlans = useCallback(() => {
    track("paywall_shown", { reason: "limit" });
    openPricing(activeOrg ? "organization" : "user", "agent_event", "limit");
  }, [openPricing, activeOrg]);
  useLimitOpensPlans(name, usage, isStreaming, limitPlans);

  useEffect(() => {
    if (!setUIHandler) return;
    setUIHandler((ev) => {
      if (ev.action === "usage") {
        usageRef.current = ev as unknown as Part;
        setUsage(usageRef.current);
      } else if (ev.action === "open_plan_modal") {
        // The agent blocked the user — a paywall, not a curious plans click.
        if (ev.reason === "limit") track("limit_reached", {});
        const u = usageRef.current;
        if (ev.reason === "limit" && usedUp(u) && !firstTime(name, u)) return;
        track("paywall_shown", { reason: ev.reason || "unspecified" });
        openPricing(activeOrg ? "organization" : "user", "agent_event", typeof ev.reason === "string" ? ev.reason : undefined);
      } else if (ev.action === "open_canvas" && typeof ev.path === "string") {
        const done = ev.path;
        track("artifact_completed", { path: done, kind: ext(done) });
        setWorkingPaths((ws) => ws.filter((x) => x !== done));
        const app = appsRef.current.find((a) => a.entry === ev.path);
        if (app) openApp(app);
        // A picture shows in the chat; a click opens it here.
        // A design the agent is making opens live: the person watches it in the editor until the turn ends.
        else if (!IMAGE_FILE.test(ev.path)) openFileInCanvas(ev.path, typeof ev.name === "string" ? ev.name : undefined, isDesignEditor(ev.path) ? { live: true } : undefined);
      } else if (ev.action === "design_command" && typeof ev.path === "string" && typeof ev.script === "string") {
        // A live agent edit of an open design: DesignEditorView replays it, in the editor while the agent works.
        const live = ev.path;
        setCanvasTabs((tabs) => (tabs.some((f) => f.path === live && !f.live) ? tabs.map((f) => (f.path === live ? { ...f, live: true } : f)) : tabs));
        window.dispatchEvent(new CustomEvent("cycls:design-command", { detail: designCommandDetail(ev) }));
        track("ui_action", { action: "design_command" });
      } else if (ev.action === "sheets_command" && typeof ev.path === "string") {
        // A `sheets` edit, already in the file: an open Sheets editor replays it (read-only until the
        // turn ends); a preview of the file fetches it again.
        const live = ev.path;
        setCanvasTabs((tabs) => (tabs.some((f) => f.path === live && !f.live) ? tabs.map((f) => (f.path === live ? { ...f, live: true } : f)) : tabs));
        window.dispatchEvent(new CustomEvent("cycls:sheets-command", { detail: sheetsCommandDetail(ev) }));
        window.dispatchEvent(new CustomEvent("cycls:canvas-refresh", { detail: { path: ev.path } }));
        track("ui_action", { action: "sheets_command" });
      } else if (ev.action === "docs_command" && typeof ev.path === "string") {
        // A `docs` edit, already in the file: an open Docs editor takes it in at once (read-only until the turn
        // ends), the paragraphs it changed marked; a preview of the file fetches it again.
        const live = ev.path;
        setCanvasTabs((tabs) => (tabs.some((f) => f.path === live && !f.live) ? tabs.map((f) => (f.path === live ? { ...f, live: true } : f)) : tabs));
        window.dispatchEvent(new CustomEvent("cycls:docs-command", { detail: docsCommandDetail(ev) }));
        window.dispatchEvent(new CustomEvent("cycls:canvas-refresh", { detail: { path: ev.path } }));
        track("ui_action", { action: "docs_command" });
      } else if (ev.action === "app_data" && typeof ev.slug === "string") {
        // The agent changed an app's data: an app open on it reads it again now, not when it is reopened.
        window.dispatchEvent(new CustomEvent(APP_DATA_EVENT, { detail: ev }));
      } else if (ev.action === "refresh_canvas" && typeof ev.path === "string") {
        // The agent changed a file that may be open (a Video edit): its view fetches it again now.
        window.dispatchEvent(new CustomEvent("cycls:canvas-refresh", { detail: { path: ev.path } }));
        // An editor open on that video takes the new file in, after what is unsaved there went out.
        reloadVideoEditors(ev.path, typeof ev.version === "string" ? ev.version : undefined);
        track("ui_action", { action: "refresh_canvas" });
      } else if (ev.action === "suggest" && typeof ev.text === "string") {
        if (followUpsEnabled()) {
          setFollowUp(ev.text);
          track("ui_action", { action: "suggest" });   // denominator for followup_accepted
        }
      } else if (ev.action === "ask") {
        // The flat singular keys are the same event's back-compat tail.
        const raw = Array.isArray(ev.questions) ? ev.questions
                  : typeof ev.question === "string" ? [ev] : [];
        const questions = (raw as Record<string, unknown>[])
          .filter((q) => q && typeof q.question === "string")
          .map((q) => {
            const options = Array.isArray(q.options)
              ? (q.options as { label?: unknown; description?: unknown }[])
                  .filter((o) => o && typeof o.label === "string")
                  .map((o) => ({ label: o.label as string,
                                 description: typeof o.description === "string" ? o.description : undefined }))
              : [];
            return { question: q.question as string,
                     header: typeof q.header === "string" ? q.header : undefined,
                     options, multi: q.multi_select === true && options.length > 1 };
          });
        if (questions.length && askEnabled()) {
          setAsk({ questions });
          track("ui_action", { action: "ask", questions: questions.length });
        }
      } else if (ev.action === "connect" && typeof ev.connector === "string") {
        track("ui_action", { action: "connect", connector: ev.connector });   // the card is part of the agent's message
      } else if (ev.action === "confirm" && typeof ev.tool === "string") {
        track("ui_action", { action: "confirm", tool: ev.tool });   // the card itself is a part of the agent's message
      } else if (ev.action === "title" && typeof ev.title === "string" && typeof ev.chat_id === "string") {
        // A new chat named while its first reply was made: the list says so without a reload.
        const id = ev.chat_id, title = ev.title;
        setChats((prev) => (prev.some((x) => x.id === id) ? prev.map((x) => (x.id === id ? { ...x, title } : x))
                                                          : [{ id, title, updatedAt: new Date().toISOString() }, ...prev]));
        track("chat_title_generated", { source: "auto", length: title.length, language: langOf(title) });
      } else if (ev.action === "compacted") {
        track("context_compacted", { tier: ev.tier, reason: ev.reason, tokens: ev.tokens, ok: ev.ok });
      } else {
        track("ui_action", { action: ev.action, handled: false });
      }
    });
    return () => setUIHandler(null);
  }, [setUIHandler, activeOrg, openPricing, openFileInCanvas, openApp]);

  // The words go after what is typed (the box stays editable while recording): kept there to add to, or, when the
  // person pressed send, sent with it at once. As the phone app does.
  const onSpeechEnd = useCallback((text: string, send: boolean) => {
    const now = inputRef.current;
    const said = text ? (now && !/\s$/.test(now) ? `${now} ` : now) + text : now;
    if (send && said.trim()) {
      handleSubmitRef.current(said, text ? "voice" : undefined);
      textareaRef.current?.blur();
    } else if (text) {
      setInput(said);
      textareaRef.current?.focus();
    }
  }, []);
  const { listening, transcribing, analyser: micAnalyser, start: startMic, stop: stopMic, cancel: cancelMic } = useSpeechRecognition({ onEnd: onSpeechEnd, authHeaders, warm: !!config?.voice_warm });
  useWarmService(config?.design_editor_url);   // the design editor's service, awake before a design opens (lib/warm.ts)

  const handleFilesAdded = useCallback(async (incoming: File[]) => {
    // Reject oversized files up front (server enforces the same cap).
    const maxMb = config?.max_upload ?? 512;
    const newFiles = incoming.filter((f) => f.size <= maxMb * 1024 * 1024);
    const skipped = incoming.length - newFiles.length;
    if (skipped) toastError(`${skipped === 1 ? "File" : `${skipped} files`} over the ${maxMb} MB limit ${skipped === 1 ? "was" : "were"} skipped.`);
    if (!newFiles.length) return;
    if (uploadFile) {
      // Add placeholders immediately — blob URL is a stable key per file
      const placeholders: Attachment[] = newFiles.map((f) => ({
        name: f.name,
        size: f.size,
        type: f.type,
        url: URL.createObjectURL(f),
        status: "uploading" as const,
      }));
      setAttachments((prev) => [...prev, ...placeholders]);

      // Upload each file and update in place by matching blob URL
      placeholders.forEach((placeholder, i) => {
        uploadFile(newFiles[i]).then((result) => {
          setAttachments((prev) => prev.map((att) =>
            att.url === placeholder.url ? { ...att, path: result.path, status: undefined } : att
          ));
        }).catch(() => {
          setAttachments((prev) => prev.map((att) =>
            att.url === placeholder.url ? { ...att, status: "error" as const } : att
          ));
        });
      });
    } else {
      const newAttachments = newFiles.map((f) => ({
        name: f.name,
        size: f.size,
        type: f.type,
        url: URL.createObjectURL(f),
      }));
      setAttachments((prev) => [...prev, ...newAttachments]);
    }
  }, [uploadFile, config?.max_upload, toastError]);

  const removeFile = useCallback((index: number) => {
    cancelHeld();   // the message changed: a held send waits for a fresh press
    setAttachments((prev) => prev.filter((_, i) => i !== index));
  }, [cancelHeld]);

  const openFilePicker = useCallback(() => {
    fileInputRef.current?.click();
  }, []);

  // Auto-resize textarea
  useEffect(() => {
    if (!textareaRef.current) return;
    textareaRef.current.style.height = "auto";
    textareaRef.current.style.height = `${textareaRef.current.scrollHeight}px`;
  }, [input]);

  // Focus on mount
  useEffect(() => {
    textareaRef.current?.focus();
  }, []);

  const searchFiles = files?.searchFiles;
  // Connected connectors rank above files when the query matches a name. Memoised: the picker's debounce
  // depends on this callback, and a new closure per streamed token would restart it.
  const searchMentions = useCallback(async (q: string) => {
    const needle = q.toLowerCase();
    // Hidden only while its token is still in the line — delete the token and the connector is offered again.
    const hits = (connectors ?? [])
      .filter((c) => c.connected && c.allowed && c.on && connectorLabel(c).toLowerCase().includes(needle)
        && !inputRef.current.includes(`@${connectorLabel(c)}`))
      .map((c) => ({ name: connectorLabel(c), path: "", connector: c }));
    // In a team chat the agent and the members come first: naming the agent asks it.
    const people = team ? [{ id: "", name: team.agent, logo: team.logo }, { id: "all", name: "all" }, ...members.filter((m) => !m.you)]
      .filter((m) => m.name.toLowerCase().includes(needle) && !inputRef.current.includes(`@${m.name}`))
      .map((m) => ({ name: m.name, path: "", person: m })) : [];
    return [...people, ...(account ? hits : []), ...(searchFiles ? await searchFiles(q) : [])];
  }, [account, connectors, searchFiles, team, members]);

  // When Stop gives a prompt back, Send takes Stop's place: a double click must not send it again.
  const givenBackRef = useRef(0);
  const handleSubmit = useCallback((overrideText?: string, origin: string = "keyboard", extra?: SendExtra) => {
    const text = (overrideText ?? input).trim();
    if ((!text && !attachments.length) || Date.now() - givenBackRef.current < 600) return;
    // A file still uploading holds the send (useHeldSend), in the composer where it can be
    // seen and edited; it comes back through here when the uploads finish.
    if (uploading(attachments)) {
      if (overrideText !== undefined) setInput(text);
      holdSend(text, origin, extra);
      return;
    }
    peekDock.current();
    const sendAttachments = attachments.length > 0 ? [...attachments] : undefined;
    const mentioned = pillsRef.current.filter((p) => text.includes(`@${connectorLabel(p)}`)).map((p) => p.name);
    if (mentioned.length) { extra = { ...extra, connectors: mentioned }; setPills([]); }
    const selection = attachedSel;
    if (selection) { extra = { ...extra, selection }; setAttachedSel(null); }
    if (files?.path) extra = { ...extra, folder: files.path };   // where a design named without a folder is saved
    // In a team chat the agent answers when it is named; anything else is to the team alone.
    if (inTeam) {
      const asks = !["keyboard", "voice"].includes(origin) || agentNames.some((n) => text.toLowerCase().includes(n));
      extra = { ...extra, team: true, ...(asks ? {} : { post: true }), ...(replyTo ? { reply: replyTo } : {}) };
      setReplyTo(null);
    }
    // The app open beside the chat, so "this" in the message points at it and the agent reads its data first.
    const app = activeDesign ? appScope(activeDesign)?.split("/")[1] : undefined;
    if (app) extra = { ...extra, app };
    setInput("");
    setAttachments([]);
    setFollowUp(null);
    setAsk(null);
    // Sending mid-run queues instead: the agent's tool loops are long, and a
    // thought the user has now shouldn't wait on them. So does one written while a message waits on the connection.
    if ((isStreaming && !(extra?.post && !attached)) || connection.held === "send") {
      const next = [...queuedRef.current,
                    { id: crypto.randomUUID(), text, attachments: sendAttachments, origin, extra }];
      queuedRef.current = next;
      setQueued(next);
      track("message_queued", { chat_id: chatId, origin, queue_depth: next.length });
      return;
    }
    heldRef.current = false;
    // Save the selected design first, so the agent reads what the person sees.
    const go = () => { onSend(text, sendAttachments, origin, extra); setTimeout(() => scrollToBottom(), 0); };
    // Unsaved edits in an open Sheets editor too.
    const saving = [selection && flushDesignEditor(selection.path, 1500), sheetsEditorsOpen() && flushAllSheetsEditors(1500)].filter(Boolean);
    if (saving.length) void Promise.all(saving).then(go);
    else go();
  }, [input, isStreaming, connection.held, onSend, attachments, scrollToBottom, chatId, attachedSel, holdSend, files?.path, inTeam, activeDesign, replyTo]);   // eslint-disable-line react-hooks/exhaustive-deps

  // The card the last reply left waiting is asked over the message box, where the agent's other questions are.
  const approval = useMemo(() => waitingCard(messages), [messages]);
  // A confirm card's answer is a turn of its own, carrying the card's key: the model reads it, the chat shows
  // no bubble for it, and the card's line in the chat says how it went. "Don't ask again" is Always allow for that tool.
  const answerCard = useCallback<Answer>((card, yes, remember, title) => {
    track(yes ? "confirm_approved" : "confirm_dismissed", { tool: card.tool, chat_id: chatId, remember });
    markCard(card.key, { state: yes ? "approved" : "declined", ...(remember ? { remembered: true } : {}) });
    if (yes && remember) {
      track("connector_permissions_changed", { connector: card.connector ?? "_builtin", scope: "card", to: "allow" });
      api(card.connector ? `/connectors/${card.connector}/tools/${card.tool}` : `/tools/${card.tool}`,
          { method: "PUT", json: { mode: "allow" } }).catch(() => {});
    }
    handleSubmit(`${t(yes ? "approved" : "cardNotNow")}: ${title}`, "confirm", yes ? { approvals: [card.key] } : { declined: [card.key] });
  }, [chatId, markCard, api, handleSubmit]);

  // Drain on the falling edge of `isStreaming` — one message per edge, and the
  // send it triggers raises the flag again, so the rest follow in order.
  useEffect(() => {
    const ended = wasStreamingRef.current && !isStreaming;
    wasStreamingRef.current = isStreaming;
    if (!ended || heldRef.current) return;
    const [next, ...rest] = queuedRef.current;
    if (!next) return;
    queuedRef.current = rest;
    setQueued(rest);
    track("queued_message_sent", { chat_id: chatId, remaining: rest.length });
    onSend(next.text, next.attachments, "queued", next.extra);
    setTimeout(() => scrollToBottom(), 0);
  }, [isStreaming, onSend, scrollToBottom, chatId]);

  // A picture in a message is a workspace file, fetched with the person's credentials. Silent: a picture since
  // deleted shows its placeholder, not an error.
  const openFileQuiet = files?.onOpenFile;

  // A file card's quick actions. Download takes a design as its PDF, what people know, and any other file as it is;
  // Share opens the file's share dialog, as the canvas does.
  const [sharingFile, setSharingFile] = useState<{ path: string; at?: DOMRect } | null>(null);
  const openFileLoud = files?.onOpenFile;
  const shareFileFn = files?.onShareFile;
  const fileActions = useMemo(() => openFileLoud ? {
    download: (path: string) => {
      const name = path.split("/").pop() || path;
      const design = isDesignEditor(name);
      track("file_downloaded", { source: "card", ext: ext(name) });
      openFileLoud(design ? `${path}?as=pdf&download=1` : `${path}?download=1`)
        .then((url) => saveBlob(url, design ? `${shownName(name)}.pdf` : name)).catch(() => {});
    },
    share: shareFileFn ? (path: string) => setSharingFile({ path }) : undefined,
    save: files?.writeNew ? (path: string, text: string) => {
      files.writeNew!(path, text)
        .then((saved) => toastAction(t("savedTo").replace("{name}", saved), t("open"), () => openFileInCanvas(saved, saved.split("/").pop() || saved)))
        .catch(() => toastError(t("saveFailed")));
    } : undefined,
  } : null, [openFileLoud, shareFileFn, files?.writeNew, toastAction, toastError, openFileInCanvas]);
  const resolveMedia = useMemo(() => (openFileQuiet ? (p: string) => openFileQuiet(p, true) : undefined), [openFileQuiet]);

  // Newest step on the transcript — a run this tab never streamed still has one.
  const currentStep = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      const parts = (messages[i] as { parts?: { type: string; step?: string }[] }).parts;
      if (!parts) continue;
      for (let j = parts.length - 1; j >= 0; j--) {
        if (parts[j].type === "step" && parts[j].step) return parts[j].step as string;
      }
    }
    return null;
  }, [messages]);

  // The list's `run` is read once: the open chat's row follows its run here, never while another chat is opening,
  // which would mark the chat just left, still working in the background, as done. A run begun answers its card.
  useEffect(() => {
    if (!chatId || chatLoading) return;
    const run = isStreaming ? "running" : runStatus;
    setChats((prev) => prev.map((x) => (x.id === chatId && x.run !== run ? { ...x, run, ...(run === "running" ? { waiting: false } : {}) } : x)));
  }, [chatId, runStatus, isStreaming, chatLoading]);
  // A chat begun here is listed as it starts, running, in the person's own words until the agent names it.
  useEffect(() => {
    if (!chatId || !account || !isStreaming || chats.some((c) => c.id === chatId)) return;
    const first = (messages.find((m) => m.role === "user")?.content || "").trim().split("\n")[0].slice(0, 80);
    setChats((prev) => (prev.some((c) => c.id === chatId) ? prev
      : [{ id: chatId, title: first, updatedAt: new Date().toISOString(), run: "running", ...(isTeamChat(chatId) ? { team: true } : {}) }, ...prev]));
  }, [chatId]);   // eslint-disable-line react-hooks/exhaustive-deps

  // Stop holds the queue rather than draining into a run the user just killed.
  const handleStop = useCallback(() => {
    heldRef.current = true;
    onStop();
  }, [onStop]);

  // Pull a queued message back into the composer for editing — the same
  // gesture as accepting a follow-up, and the only way to send one while the
  // queue is held.
  const editQueued = useCallback((id: string) => {
    const hit = queuedRef.current.find((m) => m.id === id);
    if (!hit) return;
    queuedRef.current = queuedRef.current.filter((m) => m.id !== id);
    setQueued(queuedRef.current);
    setInput((cur) => (cur ? `${cur} ${hit.text}` : hit.text));
    if (hit.attachments?.length) setAttachments((cur) => [...cur, ...hit.attachments!]);
    requestAnimationFrame(() => textareaRef.current?.focus());
    track("queued_message_edited", { chat_id: chatId });
  }, [chatId]);

  // Stopped before the reply began: the prompt comes back to the composer, after anything typed
  // since, with its files, its selection and its @-pills.
  useEffect(() => {
    setRestoreHandler((sent) => {
      givenBackRef.current = Date.now();
      setInput((cur) => (cur ? `${cur} ${sent.text}` : sent.text));
      if (sent.attachments?.length) setAttachments((cur) => [...cur, ...sent.attachments!]);
      if (sent.extra?.selection) setAttachedSel(sent.extra.selection);
      if (sent.extra?.reply) setReplyTo(sent.extra.reply);
      const named = sent.extra?.connectors ?? [];
      if (named.length) setPills((ps) => [...ps, ...(connectors ?? []).filter((c) => named.includes(c.name) && !ps.some((p) => p.name === c.name))]);
      requestAnimationFrame(() => textareaRef.current?.focus());
    });
    return () => setRestoreHandler(null);
  }, [setRestoreHandler, connectors]);

  const dropQueued = useCallback((id: string) => {
    queuedRef.current = queuedRef.current.filter((m) => m.id !== id);
    setQueued(queuedRef.current);
    track("queued_message_dropped", { chat_id: chatId });
  }, [chatId]);

  handleSubmitRef.current = handleSubmit;

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    const isMobile = window.matchMedia("(pointer: coarse)").matches;
    if (e.key === "Enter" && !e.shiftKey && !isMobile) {
      e.preventDefault();
      handleSubmit();
    }
    // Escape takes a held send back (and so doesn't also close the side pane).
    if (e.key === "Escape" && heldSend) {
      e.preventDefault();
      cancelHeld();
    }
    // Shell-style accept: ArrowUp in an empty composer pulls the suggested
    // follow-up in for editing; Enter then sends it.
    if (e.key === "ArrowUp" && !input && followUp) {
      e.preventDefault();
      setInput(followUp);
      setFollowUp(null);
      track("followup_accepted", { method: "arrow" });
    }
  };

  const isEmpty = messages.length === 0;
  useEffect(() => { if (!isEmpty) setRoutineStart(false); }, [isEmpty]);

  // Static config, then the 1h localStorage cache, then the network.
  const loadExplore = useCallback(async (): Promise<PassAgent[]> => {
    if (config?.explore?.length) return config.explore;  // static: no network
    const CACHE_KEY = "cycls_explore";
    try {
      const cached = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
      if (cached && Date.now() - cached.at < 3_600_000 && cached.agents?.length) return cached.agents;
    } catch { /* ignore */ }
    const res = await fetch("/explore");
    const data = await res.json();
    localStorage.setItem(CACHE_KEY, JSON.stringify({ at: Date.now(), agents: data.agents || [] }));
    return data.agents || [];
  }, [config]);

  // The agents one subscription covers, the explore menu's, for the plans window
  useEffect(() => {
    if (pricingFor && config?.plans?.agents && !exploreAgents.length) loadExplore().then(setExploreAgents).catch(() => {});
  }, [pricingFor, config, exploreAgents.length, loadExplore]);

  const [dockOpen, setDockOpen] = useState(false);
  // The first message of a visit sends the agents' dock out and back: another agent is a click away, there
  const [dockPeek, setDockPeek] = useState(false);
  peekDock.current = () => {
    if (!isDesktop || !account || exploreAgents.length < 2 || sessionStorage.getItem("cycls_dock_peek")) return;
    sessionStorage.setItem("cycls_dock_peek", "1");
    setTimeout(() => setDockPeek(true), 700);
    setTimeout(() => setDockPeek(false), 2600);
  };
  useEffect(() => { if (account && !exploreAgents.length) loadExplore().then(setExploreAgents).catch(() => {}); }, [account?.user.id]);   // eslint-disable-line react-hooks/exhaustive-deps
  const ownMark = meta?.logo || exploreAgents.find((a) => a.slug === name)?.icon_svg;
  const agentMark = ownMark ? (ownMark.startsWith("<") ? <span dangerouslySetInnerHTML={{ __html: ownMark }} /> : <img src={ownMark} alt="" className="object-cover" />) : undefined;
  // The agent named in a button («اسأل سوبر», «ابنِ مع سوبر»): its own mark beside the name, never a generic glyph
  const agentBadge = agentMark ? <span className="size-4 shrink-0 overflow-hidden rounded-[4px] [&>*]:size-full [&_svg]:size-full">{agentMark}</span>
    : <Face c={{ by: { id: name || "", name: meta?.name || name || "" }, at: "" }} size={16} />;
  const openExplore = async () => {
    setExploreOpen(true);
    track("explore_opened", { cached: exploreAgents.length > 0 });
    if (exploreAgents.length > 0) return;
    setExploreLoading(true);
    try { setExploreAgents(await loadExplore()); } catch { /* silent */ }
    setExploreLoading(false);
  };

  // What this agent's panel offers.
  const has: Record<Page, boolean> = { files: !!files, apps: !!files, routines: !!(config?.routines && account),
    team: teamWs && !!account, shared: !!(account && onListShares), trash: !!files?.onListTrash };
  // A place is a page in the chat's place, read again as it opens; on a phone the panel makes way. A file or an app opened
  // from it fills the screen, with Back to it (`from`); leaving the page for another lets that file go.
  const openPage = (p: Page) => {
    if (page === p) refreshPlaces(p);   // already in view: chosen again, read again
    if (from) hideCanvas();
    setPage(p); setFrom(null); setRightExpanded(false);
    if (!isDesktop) setFilesOpen(false);
  };
  // Back to a chat from a page: the chat's own file, if one is open beside it, shows again
  const leavePage = () => { if (from) hideCanvas(); setPage(null); setFrom(null); setRightExpanded(false); };
  // Every place open as a tab keeps up, since it stays open: read again as its tab shows, when a run ends (here or in
  // a chat left working) and when the browser tab comes back. `only`: that place alone.
  const refreshPlaces = (only?: Page) => {
    const open = (p: Page) => (only ? only === p : page === p);
    if (open("files") && files) { files.onReload(files.path); loadShares(); }
    if (open("apps")) void refreshApps();
    if (open("routines")) loadRoutines();
    if (open("team")) onListChats?.().then(setChats).catch(() => {});
    if (open("shared")) loadShares();
    if (open("trash")) loadTrash();
  };
  const refreshRef = useRef(refreshPlaces);
  refreshRef.current = refreshPlaces;
  // A run ended, here or in a chat left working: the list (its shimmer stops, its title arrives) and the open places.
  useEffect(() => {
    if (!runsEnded) return;
    if (account) onListChats?.().then(setChats).catch(() => {});
    refreshRef.current();
  }, [runsEnded]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {   // back to this browser tab: what a teammate or another device changed meanwhile, at most every few seconds
    let last = 0;
    const back = () => {
      if (document.visibilityState !== "visible" || Date.now() - last < 5000) return;
      last = Date.now();
      if (account) onListChats?.().then(setChats).catch(() => {});
      refreshRef.current();
    };
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, [account?.activeOrg?.id]);   // eslint-disable-line react-hooks/exhaustive-deps
  // The panel's lists, read again as it opens, and its chats as it peeks: folded since the page loaded, it has not read them.
  const readChats = () => {
    if (!onListChats) return;
    setChatsLoading(true);
    onListChats().then(setChats).catch(() => {}).finally(() => setChatsLoading(false));
  };
  const openPanel = () => {
    readChats();
    loadTrash();   // More's count; the listing is also the 30-day sweep
    setFilesOpen(true);
  };
  useEffect(() => { if (peeking) readChats(); }, [peeking]);   // eslint-disable-line react-hooks/exhaustive-deps

  // Restored (workspace/org switch remounts Chat): the panel's lists, as the click path would have read them, and the
  // chat that was open here.
  useEffect(() => {
    if (filesOpen) openPanel();
    if (was?.chat && !new URLSearchParams(window.location.search).has("id")) onLoadChat(was.chat).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ---- Trash: deletes are moves; Undo (toast or ⌘Z, 10s) restores the last one ----
  const [trashRows, setTrashRows] = useState<TrashRow[]>([]);
  const [trashLoading, setTrashLoading] = useState(false);
  const loadTrash = useCallback(() => {
    if (!files?.onListTrash) return;
    setTrashLoading(true);
    files.onListTrash().then(setTrashRows).catch(() => {}).finally(() => setTrashLoading(false));
  }, [files]);
  const wsMenu = account?.workspaces;
  const canPurge = !wsMenu || !wsMenu.active || ["owner", "admin"].includes(wsMenu.active.role || "") || !!wsMenu.isOrgAdmin;
  const undoRef = useRef<{ id: string; kind: string; name: string; at: number }[]>([]);
  const afterRestore = useCallback((kind: string) => {
    if (kind === "chat") { if (onListChats) onListChats().then(setChats).catch(() => {}); }
    else if (files) { files.onReload(files.path); if (kind === "app") void refreshApps(); }
    loadTrash();
  }, [files, onListChats, refreshApps, loadTrash]);
  // A deleted file brought back from the trash and opened: from its own entry, or with the folder it went in. Its new
  // path when the old one was taken since; null when it could not come back.
  const restoreFile = useCallback(async (path: string, row: TrashRow) => {
    try {
      const back = await files!.onRestoreTrash!(row.id, row.kind, "gone_file");
      const now = row.path === path ? back : back + path.slice(row.path.length);
      afterRestore(row.kind);
      if (now !== path) closeCanvasTab(path);
      openFileInCanvas(now);
      return now;
    } catch { toastError(t("restoreFailed")); return null; }
  }, [files, afterRestore, closeCanvasTab, openFileInCanvas, toastError]);
  // A file a chat or a search names may have been deleted since: asked first, a gone one opens no canvas but says so,
  // with Restore while the trash keeps it. When the asking fails, it opens as before.
  const openNamed = useCallback(async (path: string) => {
    const there = await files?.checkFile?.(path).catch(() => null);
    if (!there || there.exists) return openFileInCanvas(path);
    const row = there.trash;
    if (row && files?.onRestoreTrash) toastAction(t("fileGone"), t("restore"), () => void restoreFile(path, row));
    else toastInfo(t("fileGone"));
  }, [files, openFileInCanvas, restoreFile, toastAction, toastInfo]);
  const undoLast = useCallback((method: string) => {
    const last = undoRef.current.pop();
    if (!last || !files?.onRestoreTrash) return;
    files.onRestoreTrash(last.id, last.kind, method)
      .then(() => { toastInfo(t("restored").replace("{name}", last.name)); afterRestore(last.kind); })
      .catch(() => toastError(t("restoreFailed")));
  }, [files, toastInfo, toastError, afterRestore]);
  const trashed = useCallback((id: string, kind: string, name: string) => {
    undoRef.current.push({ id, kind, name, at: Date.now() });
    toastUndo(t("deleted").replace("{name}", name), t("undo"), () => undoLast("toast"));
  }, [toastUndo, undoLast]);
  const deleteWithUndo = useCallback(async (path: string) => {
    const r = await files!.onDelete(path);
    if (r && r.trash_id) trashed(r.trash_id, r.kind, path.split("/").pop() || path);
    return r;
  }, [files, trashed]);
  // Detach editors before a delete (a late save would bring the file back); flush before a rename.
  const deleteFromFiles = useCallback(async (path: string) => {
    const reattachDesigns = detachDesignEditorsUnder(path), reattachVideos = detachVideoEditorsUnder(path);
    const reattach = () => { reattachDesigns(); reattachVideos(); };
    try {
      const r = await deleteWithUndo(path);
      setCanvasTabs((tabs) => tabs.filter((f) => !isUnder(f.path, path)));
      setCanvasActive((a) => (a && isUnder(a, path) ? null : a));
      return r;
    } catch (e) {
      reattach();
      throw e;
    }
  }, [deleteWithUndo]);

  // Ready-made apps (Web.apps, apps-store.tsx): what the agent offers here, the one being installed, the look they wear.
  const offersApps = !!(config?.apps_catalog && account);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [installing, setInstalling] = useState<string | null>(null);
  const [look, setLookChoice] = useState<Look | null>(null);
  const loadCatalog = useCallback(() => {
    if (offersApps) api("/apps/catalog", { silent: true }).then((r) => r.json()).then(setCatalog).catch(() => {});
  }, [offersApps]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (page === "apps" || connectorsOpen?.tab === "apps") loadCatalog(); }, [page, connectorsOpen?.tab, loadCatalog]);
  useEffect(() => {   // every app the canvas opens wears it (lib/app-look); none set, each its own
    if (!offersApps) { setLook(null); return; }
    api("/apps/look", { silent: true }).then((r) => r.json()).then((d) => { setLookChoice(d.look); setLook(d.look); }).catch(() => setLook(null));
  }, [offersApps]);   // eslint-disable-line react-hooks/exhaustive-deps
  const titleOf = (a: Offered) => (getLang() === "ar" ? a.title.ar || a.title.en : a.title.en || a.title.ar);
  const fromPage = (open: () => void) => (page ? openFull(page, open) : open());   // from a page, the whole screen, Back to it
  const installApp = async (a: Offered) => {
    setInstalling(a.slug);
    try {
      const r = await (await api("/apps/install", { method: "POST", json: { slug: a.slug } })).json();
      track("app_installed", { app: a.slug, update: a.state === "update" });
      closeCanvasTab(`.preview/${a.slug}.html`);
      setConnectorsOpen(null);
      fromPage(() => openApp(parseManifest(a.slug, JSON.stringify(r.app))));   // the install's own answer: a list read now may not see it yet
      void refreshApps();
      loadCatalog();
    } catch { /* the api's own toast says what failed */ } finally { setInstalling(null); }
  };
  // Seen before it is installed: the bundle as it ships, with no bridge, so it shows its own example data.
  const peekApp = async (a: Offered) => {
    try {
      const html = await (await api(`/apps/catalog/${a.slug}/preview`)).text();
      setConnectorsOpen(null);
      fromPage(() => openFileInCanvas(`.preview/${a.slug}.html`, titleOf(a), {
        content: html, letter: [...titleOf(a)][0],
        install: catalog?.admin && (a.state === "available" || a.state === "update") ? () => void installApp(a) : undefined,
      }));
      if (!isDesktop) setFilesOpen(false);
    } catch { /* the api's own toast says what failed */ }
  };
  // The request in the composer, its blank chosen, as «Make one like this» does: from a page, a new chat's
  const askBuild = (prompt: string) => {
    setConnectorsOpen(null);
    if (page) newChat("agent");
    examples.makeLike(prompt);
    if (!isDesktop) setFilesOpen(false);
  };
  const buildApp = (idea?: string) => askBuild(idea ? t("appsBuildFor").replace("{idea}", idea) : t("appsBuildPrompt"));
  const storeActions: StoreActions = { agent: meta?.name || name || "", mark: agentBadge, busy: installing, onPeek: (a) => void peekApp(a),
    onInstall: (a) => void installApp(a), onBuild: buildApp };
  // The gallery: the Apps page's second tab, and the window's beside connectors and skills (with its headline)
  const gallery = (hero: boolean) => catalog && (
    <AppsGallery catalog={catalog} actions={storeActions} look={look} hero={hero}
      onOpen={(a) => { setConnectorsOpen(null); const app = apps.find((x) => x.slug === a.slug); if (app) fromPage(() => openApp(app)); }}
      onRemove={(a) => { if (confirm(t("deleteAppConfirm").replace("{name}", titleOf(a)))) void deleteWithUndo(`apps/${a.slug}`).then(() => { void refreshApps(); loadCatalog(); }); }}
      onLook={async (l) => {
        try {
          const d = await (await api("/apps/look", { method: "PUT", json: l })).json();
          setLookChoice(d.look); setLook(d.look); track("app_look_saved", { look: d.look.look });
        } catch { /* the api's own toast says what failed */ }
      }} />
  );
  const renameFromFiles = useCallback(async (from: string, to: string) => {
    await Promise.all([flushDesignEditorsUnder(from, 3000), flushVideoEditorsUnder(from, 3000)]);
    await files!.onRename(from, to);
    const moved = (p: string) => (isUnder(p, from) ? to + p.slice(from.length) : p);
    setCanvasTabs((tabs) => tabs.map((f) => (isUnder(f.path, from)
      ? { ...f, path: moved(f.path), name: moved(f.path).split("/").pop() || f.name } : f)));
    setCanvasActive((a) => (a ? moved(a) : a));
  }, [files]);
  // A copy beside it, under the next free name, opened in its own tab (an editor's unsaved changes in it first)
  const duplicateFile = useCallback(async (path: string) => {
    if (!files?.writeNew) return;
    const name = path.split("/").pop()!, dot = name.lastIndexOf("."), ext = dot > 0 ? name.slice(dot) : "";
    try {
      await Promise.all([flushDesignEditorsUnder(path, 3000), flushVideoEditorsUnder(path, 3000), sheetsEditorsOpen() && flushAllSheetsEditors(1500)]);
      const url = await files.onOpenFile(path);
      const blob = await (await fetch(url)).blob();
      URL.revokeObjectURL(url);
      const made = await files.writeNew(`${path.slice(0, path.length - name.length)}${name.slice(0, name.length - ext.length)} ${t("copySuffix")}${ext}`, blob);
      files.onReload(files.path);
      openFileInCanvas(made);
    } catch { toastError(t("duplicateFailed")); }
  }, [files]);   // eslint-disable-line react-hooks/exhaustive-deps
  // A blank design in designs/, opened in its own tab.
  const createDesign = useCallback(async (size: string | [number, number] | undefined, source: "canvas" | "files" | "editor") => {
    if (!files?.newDesign) return;
    try {
      const made = await files.newDesign({ size: size ?? "square" });
      track("design_created", { source, size: Array.isArray(size) ? `${size[0]}x${size[1]}` : size ?? "square" });
      files.onReload(files.path);
      openFileInCanvas(made.path);
      return made.path;
    } catch {
      toastError(t("newDesignFailed"));
      return null;
    }
  }, [files, openFileInCanvas, toastError]);
  const designHost = useMemo<DesignHost | undefined>(() => (files?.writeNew && files.newDesign && files.brand ? {
    newDesign: async (size) => { await createDesign(size, "editor"); },
    writeNew: files.writeNew,
    brand: files.brand,
    openInCanvas: (p) => openFileInCanvas(p),
    refreshFiles: () => files.onReload(files.path),
    fetchVersioned: files.fetchVersioned,
    listVersions: files.listVersions,
    versionBlob: files.versionBlob,
    versionPreview: files.versionPreview,
    restoreVersion: files.restoreVersion,
    exportDesign: files.exportDesign,
    live: files.designLive,
    me: account?.user.id ? { id: account.user.id, name: account.user.name || account.user.email } : undefined,
  } : undefined), [files, createDesign, openFileInCanvas, account?.user.id, account?.user.name, account?.user.email]);
  // Comment authors' names come from here: the server knows only an id.
  const commentsApi = files?.comments;
  const commentsHost = useMemo<CommentsHost | null>(() => (commentsApi ? {
    api: commentsApi,
    me: account?.user.id ? { id: account.user.id, name: account.user.name || account.user.email, image: account.user.imageUrl } : undefined,
    agent: meta?.name || name,
  } : null), [commentsApi, account?.user.id, account?.user.name, account?.user.email, account?.user.imageUrl, meta?.name, name]);
  // Text handed to the composer from elsewhere on the page (a design's comments list).
  useEffect(() => {
    const onCompose = (e: Event) => {
      const text = (e as CustomEvent<{ text?: string }>).detail?.text;
      if (typeof text !== "string" || !text) return;
      setInput((cur) => (cur.trim() ? `${cur.trimEnd()} ${text}` : text));
      textareaRef.current?.focus();
    };
    window.addEventListener("cycls:compose", onCompose);
    return () => window.removeEventListener("cycls:compose", onCompose);
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "z" || e.shiftKey) return;
      const el = document.activeElement as HTMLElement | null;
      const tag = (el?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || el?.isContentEditable) return;   // native text undo
      const last = undoRef.current[undoRef.current.length - 1];
      if (!last || Date.now() - last.at > 10_000) return;
      e.preventDefault();
      undoLast("shortcut");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [undoLast]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== "k") return;
      e.preventDefault();
      setSearchOpen((o) => !o);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => {   // the chat open here missing from the list, which names it in the top bar: a team chat begun by a message to
    // the team (no title event adds it), or one opened while the folded panel never read the list. A chat begun here is listed as it starts
    if (chatId && account && (isTeamChat(chatId) || !isStreaming) && !chats.some((c) => c.id === chatId)) onListChats?.().then(setChats).catch(() => {});
  }, [chatId]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {   // a team workspace's list keeps up with what the others write
    if (!teamWs || !account) return;
    const id = setInterval(() => { if (someoneHere()) onListChats?.().then(setChats).catch(() => {}); }, 15000);
    return () => clearInterval(id);
  }, [teamWs, account?.activeOrg?.id]);   // eslint-disable-line react-hooks/exhaustive-deps
  useLayoutEffect(() => {   // the chat open here is read as it comes, before a dot is painted, and its reply said read
    const open = chats.find((c) => c.id === chatId);
    if (!open || !(open.unread || open.mention)) return;
    setChats((prev) => prev.map((c) => (c.id === chatId ? { ...c, unread: false, mention: false } : c)));
    if (open.unread) onMarkRead?.(open.id);
  }, [chatId, chats]);   // eslint-disable-line react-hooks/exhaustive-deps
  // Search finds what the sidebar lists, fresh each time it opens
  useEffect(() => {
    if (!searchOpen) return;
    if (account && onListChats) onListChats().then(setChats).catch(() => {});
    if (files) void refreshApps();
  }, [searchOpen]);   // eslint-disable-line react-hooks/exhaustive-deps

  // App identity lives in its manifest; the slug (folder) stays immutable.
  const updateApp = useCallback(async (app: AppInfo, patch: { name?: string; icon?: string }) => {
    if (!files) return;
    const path = `apps/${app.slug}/app.json`;
    let manifest: Record<string, unknown> = {};
    try { manifest = JSON.parse(await files.readFile(path)); } catch { manifest = {}; }
    const next: Record<string, unknown> = { ...manifest, ...patch };
    if (patch.icon === "") delete next.icon;
    await files.writeFile(path, JSON.stringify(next, null, 2));
    track("app_updated", { field: Object.keys(patch)[0] });
    await refreshApps();
  }, [files, refreshApps]);

  // An image icon lives beside the app as `icon.<ext>`; the manifest names it.
  const uploadAppIcon = useCallback(async (app: AppInfo, file: File) => {
    if (!files) return;
    const ext = (file.name.match(/\.(png|jpe?g|svg|webp|gif|avif)$/i)?.[1] ?? "png").toLowerCase();
    if (file.size > 2 * 1024 * 1024) { toastError(t("iconTooLarge")); return; }
    await files.onUpload(`apps/${app.slug}`, new File([file], `icon.${ext}`, { type: file.type }));
    await updateApp(app, { icon: `icon.${ext}` });
  }, [files, updateApp, toastError]);

  const canvasShowing = canvasTabs.length > 0 && !canvasHidden;
  const canvasAway = isDesktop && canvasTabs.length > 0 && canvasHidden && !page;   // a file open but put away (a page has the whole screen)
  // The last tab closed: nothing left to fill the screen
  useEffect(() => { if (!canvasTabs.length) { setRightExpanded(false); setFrom(null); } }, [canvasTabs.length]);
  // Put away on a desktop, the canvas waits in the top bar: the tab it showed, and how many more, a click from coming back
  useEffect(() => { if (page) refreshRef.current(page); }, [page]);
  const rightOpen = filesOpen || canvasShowing;
  // The open chat's files, for Files: read as it opens on them, and again when a file is sent or a run ends.
  const [chatFiles, setChatFiles] = useState<ChatFile[] | null>(null);
  const [filesChip, setFilesChip] = useState(false);
  useEffect(() => { setChatFiles(null); }, [chatId]);
  const sentFiles = messages.filter((m) => m.attachments?.length).length;
  useEffect(() => {
    if (!chatId || !files || attached) return;
    api(`/chats/${encodeURIComponent(chatId)}/files`, { silent: true }).then((r) => r.json()).then((f) => setChatFiles(Array.isArray(f) ? f : null)).catch(() => {});
  }, [chatId, attached, runStatus, sentFiles]);   // eslint-disable-line react-hooks/exhaustive-deps
  // The panel as ChatGPT has its sidebar: New chat, Files, Routines and the team's chats, then the chats; the rest waits
  // under More. A place opens as a tab of the canvas and is lit while it is the tab in view.
  const onPage = (p: Page) => page === p;
  // What More holds: the team's chats as a view of their own (what waits on you there counted on More too), connectors,
  // the agent's instructions, shared links, the trash
  const offersImport = !!(config?.import_chats && account);
  const teamWaiting = has.team ? chats.filter((c) => c.team && (c.unread || c.mention)).length : 0;
  const moreItems: (Place | false)[] = [
    has.team && { id: "team", icon: "users", label: t("teamChats"), badge: teamWaiting, onClick: () => openPage("team"), active: onPage("team") },
    !!(account && connectors?.length) && { id: "connectors", icon: "link", label: t("connectors"), onClick: () => openConnectors("panel") },
    !!files && { id: "instructions", icon: "doc", label: t("instructions"), onClick: () => {
      openFileInCanvas("AGENT.md", t("instructions"), { writable: true });
      if (isDesktop) setRightExpanded(true); else setFilesOpen(false);   // writing wants the room
    }, active: canvasShowing && canvasActive === "AGENT.md" },
    has.shared && { id: "shared", icon: "share", label: t("sharedLinks"), onClick: () => openPage("shared"), active: onPage("shared") },
    has.trash && { id: "trash", icon: "trash", label: t("trash"), count: trashRows.length, onClick: () => openPage("trash"), active: onPage("trash") },
  ];
  const places: (Place | false)[] = [
    !!account && { id: "new", icon: "plus", label: t("newChat"), onClick: () => newChat("agent"), primary: true },
    !!(files || account) && { id: "search", icon: "search", label: t("search"), onClick: () => setSearchOpen(true), kbd: /Mac|iP/.test(navigator.platform) ? "⌘K" : "Ctrl K" },
    has.files && { id: "files", icon: "folder", label: t("files"), onClick: () => openPage("files"), active: onPage("files"), tint: "#3171F6" },
    has.routines && { id: "routines", icon: "clock", label: t("routines"), onClick: () => openPage("routines"), active: onPage("routines"), tint: "#EF8733" },
    has.apps && { id: "apps", icon: "grid", label: t("apps"), onClick: () => openPage("apps"), active: onPage("apps"), tint: "#8E5CF7" },
    moreItems.some(Boolean) && { id: "more", icon: "dots", label: t("more"), badge: teamWaiting, active: !!moreAt || moreItems.some((p) => p && p.active),
                                 onClick: (e) => setMoreAt(moreAt ? null : e.currentTarget.getBoundingClientRect()) },
  ];
  // "Make something new", in Files and the canvas's +: an untitled doc, sheet, note or page made at once, in the folder Files is in, and
  // opened (from Files, the whole screen, the chat a click away); a design opens on its sizes first
  const openMade = (path: string, name?: string, ident?: Partial<CanvasFile>) =>
    page === "files" ? openFull("files", () => openFileInCanvas(path, name, ident)) : openFileInCanvas(path, name, ident);
  const makeFile = async (ext: "md" | "html" | "docx" | "xlsx") => {
    if (!files?.writeNew) return;
    const name = `${t("untitled")}.${ext}`, rtl = getLang() === "ar";
    try {
      const path = await files.writeNew(files.path ? `${files.path}/${name}` : name, ext === "docx" ? blankDocx(rtl) : ext === "xlsx" ? blankXlsx(rtl) : "");
      files.onReload(files.path);
      track("file_made", { kind: ext });
      openMade(path);
    } catch { toastError(t("uploadFailed")); }
  };
  const makeNew: MakeItem[] = files?.writeNew ? [
    { kind: "doc", label: t("makeDoc"), onClick: () => void makeFile("docx") },
    { kind: "sheet", label: t("makeSheet"), onClick: () => void makeFile("xlsx") },
    { kind: "note", label: t("makeNote"), onClick: () => void makeFile("md") },
    { kind: "page", label: t("makePage"), onClick: () => void makeFile("html") },
    ...(config?.design_editor_url && files.newDesign ? [{ kind: "design" as const, label: t("makeDesign"),
                                                          onClick: () => openMade(NEW_DESIGN, t("newDesign"), { page: "new-design" }) }] : []),
  ] : [];
  const newChat = (kind: "agent" | "team") => {
    setChatKind(kind); setRoutineStart(false); onClear(); leavePage();
    if (!isDesktop) setFilesOpen(false);
    setTimeout(() => textareaRef.current?.focus(), 0);
  };  // A file or an app from a page: the whole screen on a desktop, Back to the page
  const openFull = (p: Page, open: () => void) => {
    open();
    if (isDesktop) { setFrom(p); setRightExpanded(true); } else setFilesOpen(false);
  };
  // What the file's page offers: a file from Files, the chat it was made in; an app from Apps, the agent, in a new chat
  // with the app beside it and named in the box, as a file picked with @ is
  const canvasFile = canvasTabs.find((f) => f.path === canvasActive) ?? canvasTabs[canvasTabs.length - 1];
  const [fileChat, setFileChat] = useState<{ id: string; title?: string } | null>(null);
  useEffect(() => {
    setFileChat(null);
    if (from !== "files" || !canvasFile || !files?.fileInfo) return;
    let dead = false;
    files.fileInfo(canvasFile.path).then((i) => { if (!dead) setFileChat(i.created?.chat ?? i.edited?.chat ?? i.activity.find((a) => a.chat)?.chat ?? null); }).catch(() => {});
    return () => { dead = true; };
  }, [from, canvasFile?.path]);   // eslint-disable-line react-hooks/exhaustive-deps
  const beside = () => { setPage(null); setFrom(null); setRightExpanded(false); };   // the file stays, beside the chat
  const ACTION = "flex h-8 shrink-0 cursor-pointer items-center gap-1.5 rounded-lg px-2.5 text-sm text-foreground transition-colors hover:bg-secondary";
  const askLabel = isAr ? `اسأل ${meta?.name || name}` : `Ask ${meta?.name || name}`;
  // A file in the composer, as a design's selection is: what the next message is about
  const attachFile = (f: { path: string; name: string }) => {
    setAttachedSel({ path: f.path, frame: null, nodes: [{ name: shownName(f.name), type: "file" }] });
    setTimeout(() => textareaRef.current?.focus(), 0);
  };
  // Show chat, as claude.ai has it: the file beside the chat it was made in, or beside a new one about it
  const showChat = (ask?: boolean) => {
    const f = canvasFile;
    if (!f) return;
    const chatOf = from === "files" ? fileChat : null;
    beside();
    if (chatOf) { void onLoadChat?.(chatOf.id); if (ask) attachFile(f); }
    else { setChatKind("agent"); setRoutineStart(false); onClear(); attachFile(f); }
  };
  // Ask {agent} from the file itself (a note's bar, an empty page): the chat beside it, the file in the composer
  const askAbout = (path: string) => {
    const f = canvasTabs.find((x) => x.path === path);
    if (!f) return;
    if (from) return showChat(true);
    setRightExpanded(false);
    attachFile(f);
  };
  const canvasActions = from === "files" && canvasFile ? (
    <button onClick={() => showChat()} className={ACTION}>
      <Icon name="collapse" className="size-4" />{t("showChat")}
    </button>
  ) : from === "apps" && canvasFile && apps.some((a) => a.entry === canvasFile.path) ? (
    <button onClick={() => {
      const app = apps.find((a) => a.entry === canvasFile.path)!;
      beside(); setChatKind("agent"); setRoutineStart(false); onClear();
      setAttachedSel({ path: app.entry, frame: null, nodes: [{ name: app.name, type: "app" }] });
      setTimeout(() => textareaRef.current?.focus(), 0);
    }} className={ACTION}>
      {agentBadge}{askLabel}
    </button>
  ) : undefined;

  const [reloadKey, setReloadKey] = useState(0);
  useEffect(() => {
    if (isStreaming) return;
    setReloadKey((k) => k + 1);
    window.dispatchEvent(new Event(TURN_END_EVENT));   // an open app checks what the turn changed in its data
    void refreshVideoEditors();              // an open video editor, if a file tool changed its video
  }, [isStreaming]);
  const railPx = isDesktop && filesOpen ? panelWidth : 0;
  const putAway = () => { hideCanvas(); setRightExpanded(false); };   // the canvas out of the way, its tabs kept as they were
  const closeRight = () => {   // a phone's: whatever is over the chat; a desktop's Escape: the canvas alone, the panel left as it is
    putAway();
    if (!isDesktop) setFilesOpen(false);
  };
  // Existing links, so the Share popover shows one instead of making another.
  const shareLinks = useMemo<ShareLinks>(() => ({
    find: async (path) => ((await onListShares()) as (ShareLink & { path?: string })[])
      .filter((s) => s.path === path && s.token && s.url),
    revoke: (token) => onDeleteShare(token),
    change: async (token, audience) => { await api(`/share/${token}`, { method: "PATCH", json: { audience } }); },
  }), [onListShares, onDeleteShare, api]);
  // Escape closes the side pane only when nothing inside it handled the key (useEscape).
  useEscapeFallback(closeRight, isDesktop ? canvasShowing : rightOpen);

  const openRight = () => {   // a phone's: the panel over the chat, or the canvas it had hidden
    if (canvasTabs.length > 0) setCanvasHidden(false);
    if (!canvasTabs.length || !filesOpen) openPanel();
  };

  const inputProps = {
    textareaRef, input, setInput, handleKeyDown, handleSubmit, isStreaming: isStreaming && !othersRun, onStop: handleStop,
    working: (runStatus === "running" && !attached && !othersRun ? "background" : undefined) as "background" | undefined,
    onOpenFilePicker: openFilePicker,
    onOpenFiles: files ? () => openPage("files") : undefined,
    attachments,
    onRemoveFile: removeFile,
    held: heldSend,
    onCancelHeld: cancelHeld,
    listening, transcribing, micAnalyser, startMic, stopMic, cancelMic, voice,
    onFilesAdded: handleFilesAdded,
    onMentionSearch: account || searchFiles ? searchMentions : undefined,
    connectors: connectors?.filter((c) => c.connected),
    onOpenConnectors: account && connectors?.length ? () => openConnectors("plus") : undefined,
    onOpenSkills: account ? () => openConnectors("plus", undefined, "skills") : undefined,
    onToggleConnector: (c: Connector, on: boolean) => {
      setConnectors((prev) => prev?.map((x) => (x.name === c.name ? { ...x, on } : x)) ?? prev);
      track("connector_toggled", { connector: c.name, to: on ? "on" : "off", level: "user" });
      api(`/connectors/${c.name}`, { method: "PATCH", json: { on } }).catch(loadConnectors);
    },
    onAddConnector: (c: Connector) => addPill(c, "picker"),
    placeholder: (isEmpty && examples.hint) || inputPlaceholder,
    selection: attachedSel,
    onAddSelection: designSel && !attachedSel ? () => {
      setAttachedSel(designSel);
      track("design_selection_attached", { nodes: designSel.nodes.length });
    } : undefined,
    onRemoveSelection: () => setAttachedSel(null),
    reply: replyTo && { name: quoteName(replyTo, team), text: replyTo.text },
    onCancelReply: () => setReplyTo(null),
  };

  // Search, the notifications and the person's menu: in the side panel, open or folded on a desktop, over the chat on a
  // phone (search and the notifications at its head, the person at its foot, with their name and plan, the menu opening
  // above). A phone's top bar keeps the panel's toggle alone, as claude.ai's; a dot on the toggle when something waits in
  // the panel, the bell's or the team's.
  const inPanel = !!(files || account);
  const news = (inbox.unread > 0 || chats.some((c) => c.team && (c.unread || c.mention))) &&
    <span className="pointer-events-none absolute -end-[3px] top-[7px] size-2 rounded-full bg-[#3171F6] ring-2 ring-background" />;
  const bell = account && <InboxBell inbox={inbox} workspaces={wsNav?.items} here={here} onOpen={(i) => i.chat && openHit("chats", i.chat, i.ws)} />;
  const avatarAt = (look?: "row") => user && <UserMenu user={user} onSignOut={onSignOut} onManageAccount={onManageAccount} onOpenSettings={account ? () => setSettingsOpen(true) : undefined} onCreateOrg={onCreateOrg} onManageOrg={onManageOrg} onSwitchOrg={onSwitchOrg} activeOrg={activeOrg} orgs={orgs} plan={plan} onOpenPlans={() => openPricing(activeOrg ? "organization" : "user", "user_menu")} look={look} />;
  const avatar = avatarAt();
  const brandMark = meta?.brand ? (meta.brand.startsWith("<")
    ? <span className="flex h-5 items-center [&>svg]:h-5 [&>svg]:w-auto" dangerouslySetInnerHTML={{ __html: meta.brand }} />
    : <img src={meta.brand} alt="" className="h-5 w-auto object-contain" />) : <CyclsLogo className="h-5 fill-foreground" />;
  // What both lists of chats do, the panel's and the Team page's: a chat opened, shared beside its row, moved to the team,
  // deleted with an undo, renamed, starred.
  const chatList: Omit<React.ComponentProps<typeof ChatsPanel>, "chats" | "places" | "team" | "onLoad"> = {
    loading: chatsLoading,
    activeId: chatId,
    onShare: onShare ? (id, title, at) => setSharingChat({ id, title, at }) : undefined,
    onMoveToTeam: teamWs && onMoveToTeam ? (id) => {
      onMoveToTeam(id).then((moved) => {
        setChats((prev) => prev.map((x) => (x.id === id ? { ...x, id: moved, team: true } : x)));
        setChatKind("team");
        if (chatId === id) void onLoadChat?.(moved);
        toastInfo(t("movedToTeam"));
      }).catch(() => {});
    } : undefined,
    onDelete: (id) => {
      const name = chats.find((x) => x.id === id)?.title || t("untitled");
      setChatsLoading(true);
      onDeleteChat?.(id)
        .then(() => { setChats((prev) => prev.filter((x) => x.id !== id)); trashed(`chat:${id}`, "chat", name); })
        .finally(() => setChatsLoading(false));
    },
    onRename: async (id, title) => {
      await onRenameChat?.(id, title);
      setChats((prev) => prev.map((x) => x.id === id ? { ...x, title } : x));
    },
    onToggleFavorite: async (id, on) => {
      await onSetFavorite?.(id, on);
      setChats((prev) => prev.map((x) => x.id === id ? { ...x, favoritedAt: on ? new Date().toISOString() : "" } : x));
    },
  };
  const openRow = account ? chats.find((c) => c.id === chatId) : undefined;   // the chat open here, named in a desktop's top bar
  const madeHere = chatFiles?.map((f) => ({ path: f.path, name: f.path.split("/").pop() || f.path, at: f.at }));
  const chatTitle = openRow && <>
    <ChatTitle row={openRow} onRename={chatList.onRename} actions={{ ...chatList, onShare: isStreaming ? undefined : chatList.onShare }} />
    {isDesktop && !!madeHere?.length && (   // on a phone the top bar is the name alone: its files are in the chat and Files
      <span className="relative shrink-0">
        <button onClick={() => setFilesChip((o) => !o)} aria-expanded={filesChip}
                className={cn("flex h-7.5 cursor-pointer items-center gap-1.5 rounded-full px-2.5 text-[13px] font-medium transition-colors",
                              filesChip ? "bg-foreground text-background" : "bg-secondary text-foreground hover:bg-secondary/70")}>
          <Icon name="paperclip" className="size-3.5" strokeWidth={2} />{isAr ? (madeHere.length === 1 ? "ملف واحد" : madeHere.length === 2 ? "ملفان" : `${madeHere.length} ${madeHere.length <= 10 ? "ملفات" : "ملفًا"}`) : `${madeHere.length} file${madeHere.length === 1 ? "" : "s"}`}
        </button>
        <ChatFilesMenu open={filesChip} files={madeHere} shown={canvasShowing ? canvasTabs[0]?.path : undefined} onClose={() => setFilesChip(false)}
                       onOpen={(f) => openFileInCanvas(f.path, f.name)} onAll={() => openPage("files")} />
      </span>
    )}
  </>;
  // A place's page, in its canvas tab (which keeps it as it was left while another tab shows).
  const pageOf = (v: string) => v === "team" ? (
    <ChatsPanel chats={chats} team {...chatList}
                places={<div className="pt-2"><Places items={[{ id: "new", icon: "plus", label: t("newTeamChat"), active: isEmpty && inTeam,
                                                               onClick: () => { newChat("team"); if (!isDesktop) hideCanvas(); } }]} /></div>}
                onLoad={(id) => { leavePage(); onLoadChat?.(id); if (!isDesktop) hideCanvas(); }} />
  ) : v === "files" && files ? (
    <Files {...files} chatFiles={chatFiles} make={makeNew} shareLinks={shareLinks} shared={sharedOf("file")} onSharesChanged={loadShares} onDelete={deleteFromFiles} onRename={renameFromFiles}
           onOpenChat={(id) => { leavePage(); onLoadChat?.(id); }} onOpenInCanvas={(path, name) => openFull("files", () => openFileInCanvas(path, name))} maxUpload={config?.max_upload}
           onNewDesign={config?.design_editor_url && files.newDesign ? () => void createDesign("square", "files") : undefined} />
  ) : v === "apps" ? (
    <AppsPanel
      apps={apps}
      loading={appsLoading}
      agent={storeActions.agent}
      mark={agentBadge}
      onNew={(prompt) => (prompt ? askBuild(prompt) : buildApp())}
      onOpen={(x) => openFull("apps", () => openApp(x))}
      onShare={shareFileFn ? (a) => setSharingFile({ path: a.entry }) : undefined}
      onRename={files ? (a, name) => { void updateApp(a, { name }); } : undefined}
      onSetIcon={files ? (a, icon) => { void updateApp(a, { icon }); } : undefined}
      onUploadIcon={files ? (a, f) => { uploadAppIcon(a, f).catch(() => toastError(t("uploadFailed"))); } : undefined}
      onDelete={canPurge && files ? (a) => { void deleteWithUndo(`apps/${a.slug}`).then(() => refreshApps()); } : undefined}
      gallery={offersApps && catalog?.apps.length ? gallery(false) : undefined}
    />
  ) : v === "routines" ? (
    <RoutinesContext.Provider value={routinesCtx}>
      <RoutinesPanel routines={routineList} examples={config?.routines ?? undefined} onOpenChat={(id) => { leavePage(); onLoadChat?.(id); if (!isDesktop) setFilesOpen(false); }}
                     onNew={newRoutine} onUse={(prompt) => { newRoutine(); examples.makeLike(prompt); }} />
    </RoutinesContext.Provider>
  ) : v === "shared" ? (
    <SharedLinks shares={shares} org={org?.name}
                 onOpen={(x, at) => (x.path.startsWith("chat/") ? setSharingChat({ id: x.path.slice(5), title: x.title, at }) : setSharingFile({ path: x.path.slice(5), at }))} />
  ) : v === "trash" && files ? (
    <TrashView
      rows={trashRows}
      loading={trashLoading}
      canPurge={canPurge}
      onRestore={(r) => {
        const name = r.kind === "chat" ? r.path : r.path.split("/").pop() || r.path;
        files.onRestoreTrash?.(r.id, r.kind, "trash_tab")
          .then(() => { toastInfo(t("restored").replace("{name}", name)); afterRestore(r.kind); })
          .catch(() => toastError(t("restoreFailed")));
      }}
      onPurge={(r) => { files.onPurgeTrash?.(r.id, r.kind).then(loadTrash).catch(() => {}); }}
      onEmpty={() => { files.onEmptyTrash?.().then(loadTrash).catch(() => {}); }}
    />
  ) : null;

  // The plans window: whose plans they are (an org's, by name); given the agents, why one subscription, beside the choice
  const plansStory = !!config?.plans?.agents;
  const whosePlans = pricingFor === "organization" && (activeOrg ? (
    <>
      <span>{t("orgPlansFor")}</span>
      <span className="inline-flex min-w-0 items-center gap-1.5 rounded-lg bg-secondary px-2.5 py-1 font-medium text-foreground">
        {activeOrg.imageUrl && (
          <div className="size-4 shrink-0 rounded-full bg-secondary" style={{ backgroundImage: `url(${activeOrg.imageUrl})`, backgroundSize: "cover" }} />
        )}
        <span className="truncate">{activeOrg.name}</span>
      </span>
    </>
  ) : t("orgPlans"));

  return (
    <div className="h-dvh flex overflow-hidden">
      {/* More, a menu beside the panel, toward the page: to the panel's left in Arabic, its right in English */}
      <Popover open={!!moreAt} onClose={() => setMoreAt(null)} className="w-60 rounded-[14px] border border-border bg-background pt-1.5"
               style={moreAt ? besideRow(moreAt, isAr) : undefined}>
        <div dir={uiDir()}><Places items={moreItems.map((p) => p && { ...p, onClick: (e) => { setMoreAt(null); p.onClick(e); } })} /></div>
      </Popover>
      {isDesktop && account && exploreAgents.length > 1 && (
        <AgentDock agents={exploreAgents} current={name || ""} open={dockOpen} peek={dockPeek} onOpen={() => setDockOpen(true)} onClose={() => setDockOpen(false)} />
      )}
      {connectorsOpen && (
        <ConnectorsDialog
          api={api}
          items={connectors}
          reload={loadConnectors}
          initial={connectorsOpen.name}
          initialTab={connectorsOpen.tab}
          onClose={() => setConnectorsOpen(null)}
          onUsePrompt={(text, c) => { setInput(text); addPill(c, "prompt"); textareaRef.current?.focus(); }}
          onAsk={(text) => { setInput(text); textareaRef.current?.focus(); }}
          apps={offersApps ? gallery(true) || <></> : undefined}
        />
      )}
      <div className={cn("flex h-full min-w-0 flex-1 flex-col", isDesktop && rightExpanded && canvasShowing && "hidden")}>
      <header className="relative z-30 h-13.5 shrink-0" dir={uiDir()}>
        <div className={cn("mx-auto flex h-full max-w-full items-center justify-between gap-2 px-4 sm:px-6", isDesktop && inPanel && !filesOpen && "ps-16 sm:ps-16",
                          canvasAway && "pe-[15px] sm:pe-[15px]")}>   {/* the canvas's toggle where it sits open */}
          {inPanel ? (
            <div className="flex min-w-0 items-center gap-1">
              {!isDesktop && (
                <div className="relative flex h-13.5 items-center">
                  <IconButton name="sidebar" onClick={() => (rightOpen ? closeRight() : openRight())} label={rightOpen ? t("collapse") : t("expand")} className={TOGGLE} />
                  {news}
                </div>
              )}
              {!page && openRow && chatTitle}
            </div>
          ) : (
          <div className="flex min-w-0 items-center gap-2" dir="ltr">
          {meta?.brand ? (
            <span className="flex h-6.5 items-center">
              {meta.brand.startsWith("<") ? (
                <span className="flex h-6.5 items-center [&>svg]:h-6.5 [&>svg]:w-auto" dangerouslySetInnerHTML={{ __html: meta.brand }} />
              ) : (
                <img src={meta.brand} alt="" className="h-6.5 w-auto object-contain" />
              )}
            </span>
          ) : (
            // On a phone the agent's name alone: the room is the people's and the actions'.
            <a href="https://cycls.ai" className={cn("flex items-center gap-2 text-foreground hover:opacity-80 transition-opacity", name && "max-sm:hidden")}>
              <CyclsLogo className="h-5.5 fill-muted-foreground" />
            </a>
          )}
          {name && (
            <div className="flex min-w-0 items-center gap-2 text-base text-muted-foreground">
              <span className={cn("text-muted-foreground/40", !meta?.brand && "max-sm:hidden")}>|</span>
              {config?.explore_enabled ? (
                <button
                  onClick={openExplore}
                  className="font-display flex items-center gap-1 text-foreground font-medium capitalize hover:opacity-70 transition-opacity cursor-pointer"
                >
                  {meta?.name || name}
                  <Icon name="chevron-down" className="size-3.5 text-muted-foreground" />
                </button>
              ) : (
                <span className="font-display text-foreground font-medium capitalize">{meta?.name || name}</span>
              )}
              {/* Super / Research / the chat open: the workspace read as part of the agent, the chat as part of it, as claude.ai
                  reads a project's. The workspace's people are in its menu */}
              {user && wsNav && <><span className="text-muted-foreground/40">/</span><WorkspaceMenu workspaces={wsNav} people={people} /></>}
              {openRow && <><span className="text-muted-foreground/40">/</span>{chatTitle}</>}
            </div>
          )}
          </div>
          )}
          <div className="flex items-center gap-1">
            {user && freePlan && <SubscribeButton onClick={() => openPricing(activeOrg ? "organization" : "user", "header")} />}
            {messages.length > 0 && !inPanel && (   // with a side panel, New chat is its first place
              <button
                onClick={() => { onClear(); setTimeout(() => textareaRef.current?.focus(), 0); }}
                className="text-muted-foreground hover:text-foreground hover:bg-secondary/80 rounded-lg p-2 transition-colors cursor-pointer"
                aria-label="New chat"
              >
                <Icon name="plus" className="size-4.5" />
              </button>
            )}
            {!user && (
              <>
                <IconButton name="moon" onClick={() => toggleDark("header")} label="Toggle theme" className="[&>svg]:size-4.5" />
                <button
                  onClick={() => {
                    const next = isAr ? "en" : "ar";
                    setLang(next);
                    track("language_changed", { to: next, source: "header" });
                  }}
                  className="text-muted-foreground hover:text-foreground hover:bg-secondary/80 rounded-lg p-2 transition-colors cursor-pointer"
                  aria-label="Toggle language"
                >
                  <span className="text-[13px] font-medium size-4.5 flex items-center justify-center">{isAr ? "En" : "ع"}</span>
                </button>
              </>
            )}
            {isDesktop && !page && openRow && !openRow.team && chatList.onShare && !isStreaming && (   // a phone's is in the name's menu
              <button onClick={(e) => chatList.onShare!(openRow.id, openRow.title || "", e.currentTarget.getBoundingClientRect())}
                      className="me-1 flex h-8 cursor-pointer items-center gap-1.5 rounded-full border border-border px-3 text-[13px] font-medium text-foreground transition-colors hover:bg-secondary">
                <Icon name="share" className="size-3.5" />{t("share")}
              </button>
            )}
            {inPanel && isDesktop && bell}
            {canvasAway && <IconButton name="sidebar" label={t("showCanvas")} onClick={() => setCanvasHidden(false)} className={CANVAS_TOGGLE} />}
            {!inPanel && avatar && <div className="ml-1">{avatar}</div>}
          </div>
        </div>
      </header>
      <AppBanner />
      <Surfaces config={config ?? null} ready={turnsDone > 0} active={!isStreaming && !ask && !hushed} />

      {/* Explore agents dropdown */}
      <Popover open={exploreOpen} onClose={() => setExploreOpen(false)} className="left-4 sm:left-6 top-13.5 mt-1 w-72 rounded-lg border border-border bg-background shadow-lg overflow-hidden">
        <div dir={isAr ? "rtl" : "ltr"}>
          <div className="px-3 py-2 border-b border-border">
            <p className="text-xs font-medium text-muted-foreground">{t("explore")}</p>
          </div>
          {exploreLoading ? (
            <div className="flex items-center justify-center py-6">
              <div className="size-4 border-2 border-muted-foreground/30 border-t-foreground rounded-full animate-spin" />
            </div>
          ) : (
            <div className="max-h-80 overflow-y-auto py-1">
              {exploreAgents.map((agent) => {
                const agentTitle = (isAr && agent.title_ar) || agent.title;
                const agentDesc = (isAr && agent.description_ar) || agent.description;
                const href = agent.link.startsWith("http") ? agent.link : `https://${agent.link}`;
                return (
                  <a
                    key={agent.slug}
                    href={href}
                    onClick={() => track("explore_agent_clicked", {
                      agent_slug: agent.slug,
                      agent_title: agent.title,
                      agent_link: href,
                    })}
                    className="flex items-start gap-3 px-3 py-2.5 text-sm hover:bg-secondary/80 transition-colors cursor-pointer"
                  >
                    {agent.icon_svg ? (
                      agent.icon_svg.startsWith("<") ? (
                        <div className="size-8 shrink-0 rounded-md overflow-hidden" dangerouslySetInnerHTML={{ __html: agent.icon_svg }} />
                      ) : (
                        <img src={agent.icon_svg} alt="" className="size-8 shrink-0 rounded-md object-cover" />
                      )
                    ) : (
                      <div className="size-8 shrink-0 rounded-md bg-secondary flex items-center justify-center text-xs font-medium uppercase text-muted-foreground">
                        {agentTitle?.[0]}
                      </div>
                    )}
                    <div className="min-w-0 flex-1">
                      <p className="font-display text-sm font-medium text-foreground truncate">{agentTitle}</p>
                      <p className="text-xs text-muted-foreground line-clamp-2 mt-0.5">{agentDesc}</p>
                    </div>
                  </a>
                );
              })}
            </div>
          )}
        </div>
      </Popover>

      {/* Stable file input — lives outside LayoutGroup so it survives remounts */}
      <input
        ref={fileInputRef}
        type="file"
        multiple
        className="hidden"
        onChange={(e) => {
          if (e.target.files?.length) {
            handleFilesAdded(Array.from(e.target.files));
            e.target.value = "";
          }
        }}
      />

      {/* rtl:flex-row-reverse keeps the canvas on the right in Arabic */}
      <div className="flex min-h-0 flex-1 rtl:flex-row-reverse">
      <div className="relative flex h-full min-w-0 flex-1 flex-col">
      {page && <div dir={uiDir()} className="flex min-h-0 flex-1 flex-col overflow-hidden"><div className="mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col">
        <h1 className="font-greeting shrink-0 px-4 pb-1 pt-4 text-[30px] leading-tight text-foreground sm:px-6">{t(TITLES[page])}</h1>
        {pageOf(page)}
      </div></div>}
      <UpgradeContext.Provider value={upgradeWith}>
      <div className={page ? "hidden" : "contents"}>
      <LayoutGroup>
        <LoadingBar active={chatLoading || opening} />
        {!chatLoading && !opening && (isEmpty ? (
          routineStart && config?.routines ? (
            <RoutinesStart name={meta?.name} examples={config.routines} connectors={connectors ?? undefined} onUse={examples.makeLike}>
              <InputBox {...inputProps} placeholder={t("describeRoutine")} />
            </RoutinesStart>
          ) : (
            <Welcome agent={meta?.name || (name ? name.charAt(0).toUpperCase() + name.slice(1) : "")} mark={agentMark}
                     composer={<>
                       <InputBox {...inputProps} />
                       {suggestions && (
                         <div className="relative">
                           <div className="absolute inset-x-0 top-0">
                             <Suggestions onSelect={(text) => handleSubmit(text, "suggestion")} onPreview={(text) => setInput(text)} input={input} />
                           </div>
                         </div>
                       )}
                     </>}
                     recentFiles={files?.recentFiles} readFile={files?.readFile} fileUrl={files?.onOpenFile}
                     onOpenFile={(path, fname) => openFileInCanvas(path, fname)} onAllFiles={files ? () => openPage("files") : undefined}
                     agents={exploreAgents} current={name || ""}
                     onUsePrompt={examplesEnabled ? examples.makeLike : undefined} onFormat={examples.setFormat} />
          )
        ) : (
          <>
            <div ref={scrollRef} className="isolate relative flex-1 overflow-y-auto" dir="ltr">
              <div className="pointer-events-none sticky top-0 z-10 h-6 -mb-6 bg-[linear-gradient(to_bottom,var(--color-background)_0%,var(--color-background)_20%,transparent_100%)]" />
              <div ref={contentRef} className="flex w-full flex-col items-center py-4">
                <ConnectorsContext.Provider value={connectors ?? []}>
                <FileActions.Provider value={fileActions}>
                {older && <div ref={topRef} className="h-px w-full" />}
                {!older && openRow?.source && !openRow.team && <Line>{t("heldIn").replace("{name}", SERVICES[openRow.source] ?? openRow.source)}</Line>}
                <ConnectContext.Provider value={connectCard}>
                <RoutinesContext.Provider value={routinesCtx}>
                <ApprovalContext.Provider value={{ agent: meta?.name || "" }}>{shown.map((msg, i) => {
                  const isLast = i === messages.length - 1;
                  const hasError = msg.role === "assistant" && msg.parts?.some((p) => p.type === "callout" && p.style === "error");
                  // A reply is named by the message it answers, which is how a reaction finds it before a reload.
                  const key = msg.id ?? (msg.role === "assistant" && shown[i - 1]?.id ? `${shown[i - 1].id}.re` : undefined);
                  const day = marks?.[i].day;
                  return (
                    <Fragment key={i}>
                    {day && <DayLine at={day} />}
                    <MessageBubble
                      message={msg}
                      team={team}
                      anchor={key && `m-${key}`}
                      first={marks?.[i].first}
                      last={marks?.[i].last}
                      reactions={key ? live.reactions[key] : undefined}
                      onReact={team && key ? (emoji) => void onReact(key, emoji).catch(() => {}) : undefined}
                      onReply={team && key && !msg.deleted ? () => {
                        const said = msg.role === "user" ? msg.content || msg.attachments?.[0]?.name || ""
                          : msg.parts?.find((p) => p.type === "text" && p.text?.trim())?.text || "";
                        setReplyTo({ id: key, ...(msg.role === "user" ? { by: msg.by?.id ?? user?.id, name: msg.by?.name } : {}),
                                     text: said.split(/\s+/).join(" ").slice(0, 100) });
                        textareaRef.current?.focus();
                      } : undefined}
                      onRewrite={team && msg.id ? (text) => onRewrite(msg.id!, text) : undefined}
                      isStreaming={
                        isStreaming &&
                        isLast &&
                        msg.role === "assistant"
                      }
                      onRetry={isLast && hasError && !isStreaming ? onRetry : undefined}
                      onRegenerate={
                        isLast && msg.role === "assistant" && !hasError && !isStreaming && !chatLoading
                          ? onRegenerate : undefined
                      }
                      onOpenFile={openNamed}
                      resolveMedia={resolveMedia}
                    />
                    </Fragment>
                  );
                })}
                {team && (   // its place is kept while no one types: someone starting or stopping never moves the chat
                  <div className="flex h-11 w-full max-w-3xl items-end px-6 pb-2">
                    {live.typing.length > 0 && (
                      <div className="flex items-end gap-2.5" role="status"
                           title={live.typing.length === 1 ? t("isTyping").replace("{name}", live.typing[0].name || t("someone"))
                             : t("areTyping").replace("{names}", live.typing.map((p) => p.name || t("someone")).join(", "))}>
                        <span className="flex shrink-0">
                          {live.typing.slice(0, 3).map((p, i) => (
                            <span key={p.id} className="rounded-full ring-2 ring-background" style={{ marginInlineStart: i ? -10 : 0 }}><Face c={{ by: p, at: "" }} size={28} /></span>
                          ))}
                        </span>
                        <span className="flex h-9 items-center gap-1 rounded-3xl bg-secondary px-4">
                          {[0, 1, 2].map((i) => <span key={i} className="size-1.5 rounded-full bg-muted-foreground animate-[typing_1.2s_infinite]" style={{ animationDelay: `${i * 0.15}s` }} />)}
                        </span>
                      </div>
                    )}
                  </div>
                )}
                {(runStatus === "interrupted" || messages[messages.length - 1]?.parts?.some((p) => p.type === "callout" && p.code === "cut_off"))
                  && !isStreaming && (
                  <ContinueLine onContinue={() => handleSubmit(t("continueRun"), "continue")} />
                )}</ApprovalContext.Provider>
                </RoutinesContext.Provider>
                </ConnectContext.Provider>
                </FileActions.Provider>
                </ConnectorsContext.Provider>
              </div>
              <div className="pointer-events-none sticky bottom-0 z-10 h-6 -mt-6 bg-[linear-gradient(to_top,var(--color-background)_0%,var(--color-background)_20%,transparent_100%)]" />
            </div>
            <div className="shrink-0 px-6 pb-2 pt-1">
              <div className="max-w-3xl mx-auto">
                {approval && !isStreaming && (
                  <ConnectorsContext.Provider value={connectors ?? []}>
                    <ApprovalCard key={String(approval.card?.key)} part={approval} agent={meta?.name || ""} answer={answerCard} />
                  </ConnectorsContext.Provider>
                )}
                {ask && (
                  <AskCard
                    key={ask.questions.map((q) => q.question).join("|")}
                    questions={ask.questions}
                    onSubmit={(lines) => {
                      track("ask_answered", { method: "option", chat_id: chatId,
                                              questions: ask.questions.length,
                                              multi: ask.questions.some((q) => q.multi),
                                              count: lines.length });
                      handleSubmit(lines.join("\n"), "ask");
                    }}
                    onDismiss={() => {
                      track("ask_dismissed", { chat_id: chatId });
                      setAsk(null);
                    }}
                  />
                )}
                {!ask && !approval && survey && !hushed && !isStreaming && (
                  <SurveyStrip survey={survey} onDone={() => setSurvey(null)} />
                )}
                <AnimatePresence initial={false}>
                  {queued.length > 0 && (
                    <MessageQueue items={queued} held={heldRef.current} onEdit={editQueued} onDrop={dropQueued} />
                  )}
                </AnimatePresence>
                <AnimatePresence initial={false}>
                  {runStatus === "running" && !attached && (
                    <RunIndicator step={othersRun ? null : currentStep} startedAt={runStartedAt} onStop={othersRun ? undefined : handleStop}
                                  label={othersRun ? t("workingFor").replace("{agent}", team?.agent || "").replace("{name}", live.asker?.name || t("someone")) : undefined} />
                  )}
                </AnimatePresence>
                <AnimatePresence initial={false}>
                  {connection.phase !== "online" && <ConnectionState connection={connection} onReconnect={onReconnect} />}
                </AnimatePresence>
                {followUpsOn && followUp && !isStreaming && !ask && !approval && (
                  <FollowUpChip
                    text={followUp}
                    onAccept={() => {
                      track("followup_accepted", { method: "click" });
                      handleSubmit(followUp, "follow_up");
                    }}
                    onDismiss={() => setFollowUp(null)}
                  />
                )}
                {nearLimit(usage) && <UsageLine usage={usage} />}
                <InputBox {...inputProps} />
              </div>
            </div>
          </>
        ))}
      </LayoutGroup>
      </div>
      </UpgradeContext.Provider>

      {pricingFor && (
        <Popover open onClose={() => closePricing("backdrop")} dim className="inset-0 flex items-end justify-center pointer-events-none sm:items-center">
          <div className={cn("pointer-events-auto relative flex max-h-[92vh] w-full flex-col rounded-t-2xl border border-border bg-background pb-[env(safe-area-inset-bottom)] shadow-xl sm:w-[440px] sm:rounded-2xl sm:pb-0",
                             plansStory && "overflow-hidden lg:w-[780px]")}>
            <div className={cn("flex items-center justify-between gap-3", plansStory ? "absolute end-3 top-3 z-10 lg:end-4 lg:top-4" : "px-5 pt-4")}>
              {!plansStory && <h2 className="flex min-w-0 items-center gap-2 text-sm font-medium text-muted-foreground">{whosePlans}</h2>}
              <button onClick={() => closePricing("dismiss")} aria-label={t("close")}
                      className={cn("shrink-0 cursor-pointer text-muted-foreground transition-colors hover:text-foreground", plansStory && "grid size-8 place-items-center rounded-lg hover:bg-secondary")}>
                <Icon name="x" className="size-4" />
              </button>
            </div>
            <div className={cn("overflow-y-auto", !plansStory && "px-5 pb-5 pt-1")}>
              <PricingCards payerType={pricingFor} why={pricingWhy} usage={usage} agent={meta?.name || name} setup={config?.plans}
                            agents={plansStory ? exploreAgents : undefined} head={plansStory ? whosePlans : undefined}
                            apple={pricingFor === "user" ? apple : undefined} planName={plan?.name}
                            onSelect={() => closePricing("select")} onLater={() => closePricing("not_now")} />
            </div>
          </div>
        </Popover>
      )}
      {editing && <RoutineDialog routine={editing.routine} connectors={connectors ?? undefined} onSave={editing.onSave} onClose={() => setEditing(null)} />}
      {searchOpen && (files || account) && (
        <SearchDialog
          chats={account ? chats : undefined}
          apps={files ? apps : undefined}
          searchFiles={files?.searchFiles}
          everywhere={wsNav?.search}
          here={here}
          onOpen={openHit}
          onClose={() => setSearchOpen(false)}
        />
      )}
      {sharingFile && shareFileFn && (
        <ShareDialog
          onClose={() => { setSharingFile(null); loadShares(); }}
          mode="file"
          subtitle={apps.find((a) => a.entry === sharingFile.path)?.name || sharingFile.path.split("/").pop()}
          org={files?.org}
          onShare={(audience) => shareFileFn(sharingFile.path, audience)}
          path={`file/${sharingFile.path}`}
          anchor={sharingFile.at}
          links={shareLinks}
        />
      )}
      {sharingChat && onShare && (
        <ShareDialog
          onClose={() => { setSharingChat(null); loadShares(); }}
          subtitle={sharingChat.title}
          org={org}
          onShare={(audience) => onShare(audience, sharingChat.id)}
          path={`chat/${sharingChat.id}`}
          anchor={sharingChat.at}
          links={shareLinks}
        />
      )}
      {settingsOpen && account && (
        <SettingsDialog account={account} plans={config?.plans} workspace={settingsWs} onClose={() => setSettingsOpen(false)}
                        onOpenConnectors={connectors?.length ? () => { setSettingsOpen(false); openConnectors("settings"); } : undefined}
                        onOpenSkills={() => { setSettingsOpen(false); openConnectors("settings", undefined, "skills"); }}
                        onImportChats={offersImport ? () => { setSettingsOpen(false); setImporting(true); } : undefined} />
      )}
      {importing && (
        <ImportChatsDialog api={api} team={!!teamWs} maxUpload={config?.max_upload ?? 512} onClose={() => setImporting(false)}
                           onDone={() => { onListChats?.().then(setChats).catch(() => {}); files?.onReload(files.path); }} />
      )}
      </div>
      </div>
      </div>
      {/* The canvas: the whole height beside the panel, one surface with it, a place's page or a file in each tab */}
      <div className={cn("order-last flex min-h-0 overflow-hidden", isDesktop && canvasShowing && !rightExpanded && "border-s border-border", isDesktop && rightExpanded && "min-w-0 flex-1",
                      page && !rightExpanded && "hidden")}>
      {files && (
        <CommentsContext.Provider value={commentsHost}>
        <Canvas
          working={workingPaths}
          tabs={canvasTabs}
          active={canvasActive}
          docked={isDesktop}
          hidden={canvasHidden}
          expanded={rightExpanded}
          onToggleExpand={() => setRightExpanded((e) => !e)}
          onSelectTab={setCanvasActive}
          onCloseTab={closeCanvasTab}
          onHide={putAway}
          onAddFile={openFileInCanvas}
          searchFiles={files.searchFiles}
          apps={apps}
          onAddApp={openApp}
          make={makeNew}
          onNewDesign={(preset) => void createDesign(preset, from ? "files" : "canvas").then((made) => { if (made) closeCanvasTab(NEW_DESIGN); })}
          onAsk={askAbout}
          askLabel={askLabel}
          askMark={agentBadge}
          agentName={meta?.name || name}
          checkFile={files.checkFile}
          onRestoreFile={files.onRestoreTrash ? restoreFile : undefined}
          readFile={files.readFile}
          openFile={files.onOpenFile}
          writeFile={files.writeFile}
          uploadFile={(dir, f) => files.onUpload(dir, f).catch((e) => { toastError(t("uploadFailed")); throw e; })}
          deckOp={files.deckOp}
          pollsFor={files.pollsFor}
          fetchConnector={files.fetchConnector}
          appData={files.appData}
          listFolders={files.listFolders}
          org={files.org}
          onShareFile={files.onShareFile}
          shareLinks={shareLinks}
          railWidth={railPx}
          toggleRoom={isDesktop && !filesOpen}
          reloadKey={reloadKey}
          designEditorUrl={config?.design_editor_url}
          designHost={designHost}
          videoEditor={config?.video_editor ? files?.videoEditor : undefined}
          officeEditor={config?.sheets_editor ? files?.officeEditor : undefined}
          renderPage={pageOf}
          onCollapse={() => { setRightExpanded(false); hideCanvas(); }}
          fileOps={files ? { rename: async (from, to) => { await renameFromFiles(from, to); files.onReload(files.path); }, duplicate: duplicateFile, remove: deleteFromFiles } : undefined}
          onBack={from && rightExpanded ? () => { hideCanvas(); setRightExpanded(false); setFrom(null); } : undefined}
          backLabel={from ? t(TITLES[from]) : undefined}
          actions={canvasActions}
        />
        </CommentsContext.Provider>
      )}
      </div>
      {/* The side panel, the whole height on the right as ChatGPT has its sidebar: New chat and the places, then the chats.
          One toggle, always in the top corner: in the panel's head while it is open, alone in the corner once folded on a
          desktop, where resting on it brings the panel over the page. A place opens in the canvas beside it, the chat always there.
          On a phone the panel comes over the chat. Hidden, it stays as it was. */}
      <AnimatePresence initial={false}>
        {filesOpen && !isDesktop && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.15 }}
            className="fixed inset-0 z-50 bg-black/30 backdrop-blur-[2px]"
            onClick={() => setFilesOpen(false)}
          />
        )}
      </AnimatePresence>
      {(files || account) && (
        <motion.div
          key={isDesktop ? "docked" : "over"}
          initial={false}
          animate={isDesktop ? { width: filesOpen ? panelWidth : 0 }
            : filesOpen ? { x: 0, visibility: "visible" } : { x: isAr ? "100%" : "-100%", transitionEnd: { visibility: "hidden" } }}
          transition={railResizing ? { duration: 0 } : slide}
          onAnimationComplete={() => { if (filesOpen) setPeek(false); }}
          inert={!isDesktop && !filesOpen}
          dir="ltr"
          className={isDesktop ? cn("relative order-first shrink-0", filesOpen && !peek ? "overflow-hidden" : "z-30 overflow-visible")
            : cn("fixed top-1 bottom-1 z-50 w-[calc(100%-0.5rem)] max-w-[calc(100%-0.5rem)] overflow-hidden rounded-xl border border-border bg-background", isAr ? "right-1" : "left-1")}
        >
          {isDesktop && filesOpen && (
            <div
              onMouseDown={startResize}
              className={cn("absolute top-2 bottom-2 z-20 w-1.5 cursor-ew-resize", isAr ? "left-0.5" : "right-0.5")}
              aria-label="Resize panel"
            />
          )}
          {/* Its own width while it folds, so nothing in it reflows on the way; folded, it waits unseen as it was, and comes
              over the page from there to peek */}
          <motion.div inert={isDesktop && !filesOpen && !peeking} initial={false}
                      animate={!isDesktop || filesOpen || peeking ? { opacity: 1, x: 0, visibility: "visible" } : { opacity: 0, x: isAr ? 12 : -12, transitionEnd: { visibility: "hidden" } }}
                      transition={peeking || peeked.current ? { duration: 0.18, ease: [0.32, 0.72, 0, 1] } : { duration: 0 }}
                      onMouseEnter={() => { if (peeking) peekTo(true); }} onMouseLeave={() => { if (peeking) peekTo(false); }}
                      className={cn("absolute flex flex-col", isDesktop ? cn("inset-y-2 overflow-hidden rounded-2xl border border-border bg-card", isAr ? "right-2" : "left-2") : "inset-0",
                                    peek && "z-10")}
                      style={isDesktop ? { width: panelWidth - 16 } : undefined}>
            <div dir={uiDir()} className={cn("flex shrink-0 items-center gap-1 ps-3.5 pe-1.5", isDesktop ? "h-9" : "h-13.5")}>   {/* on a desktop its toggle on the top bar's line */}
              <span className="flex min-w-0 items-center">{brandMark}</span>
              <span className="flex-1" />
              {!isDesktop && bell}   {/* a phone's, here rather than in its top bar */}
              <IconButton name="sidebar" label={t(filesOpen ? "collapse" : "expand")} className={TOGGLE}
                          onClick={() => { if (filesOpen) { quiet.current = true; setFilesOpen(false); } else { clearTimeout(peekTimer.current); openPanel(); } }} />
            </div>
            {user && wsNav && <div dir={uiDir()} className="shrink-0 px-2 pb-2 pt-2"><WorkspaceMenu workspaces={wsNav} people={people} card /></div>}
            <ChatsPanel chats={account ? chats : undefined} places={<Places items={places} />} {...chatList}
                        onImport={offersImport ? () => setImporting(true) : undefined}
                        onLoad={(id) => { leavePage(); onLoadChat?.(id); if (!isDesktop) setFilesOpen(false); }} />
            {inPanel && avatar && (   // the account, and beside it light or dark and the language at a click
              <div dir={uiDir()} className="flex shrink-0 items-center gap-0.5 border-t border-border/60 p-2">
                <div className="min-w-0 flex-1">{avatarAt("row")}</div>
                <QuickToggles />
              </div>
            )}
          </motion.div>
          {isDesktop && !filesOpen && (
            <div className={cn("absolute top-0 flex h-13.5 items-center", isAr ? "right-[15px]" : "left-[15px]")}
                 onMouseEnter={() => { if (!quiet.current) peekTo(true); }} onMouseLeave={() => { quiet.current = false; peekTo(false); }}>
              <IconButton name="sidebar" onClick={() => { clearTimeout(peekTimer.current); openPanel(); }} label={t("expand")} className={TOGGLE} />
              {news}
            </div>
          )}
        </motion.div>
      )}
    </div>
  );
}


// Where a team chat's day begins: Today, Yesterday, else the day itself.
// More's menu: beside its row, or under it on a phone, where the panel fills the screen
function besideRow(row: DOMRect, rtl: boolean): React.CSSProperties {
  const room = (rtl ? row.left : innerWidth - row.right) >= 260;
  const x = room ? (rtl ? innerWidth - row.left : row.right) + 14 : rtl ? innerWidth - row.right : row.left;
  return { top: Math.min(room ? row.top - 6 : row.bottom + 4, innerHeight - 280), [rtl ? "right" : "left"]: x };
}

function DayLine({ at }: { at: string }) {
  const d = new Date(at), today = new Date();
  const ago = Math.round((new Date(today.toDateString()).getTime() - new Date(d.toDateString()).getTime()) / 864e5);
  const label = ago === 0 ? t("dayToday") : ago === 1 ? t("dayYesterday")
    : d.toLocaleDateString(getLang(), { weekday: "long", month: "short", day: "numeric", ...(d.getFullYear() !== today.getFullYear() ? { year: "numeric" } : {}) });
  return <Line>{label}</Line>;
}

const Line = ({ children }: { children: React.ReactNode }) => (
  <div className="flex w-full max-w-3xl items-center gap-3 px-6 py-3 text-xs font-medium text-muted-foreground">
    <span className="h-px flex-1 bg-border" /><span dir="auto">{children}</span><span className="h-px flex-1 bg-border" />
  </div>
);

function formatShortDate(iso: string) {
  return new Date(iso).toLocaleDateString(getLang(), { month: "short", day: "numeric" });
}

const TITLES = { files: "files", apps: "apps", routines: "routines", team: "teamChats", shared: "sharedLinks", trash: "trash" } as const;

// The panel foot's light/dark and language, a click each (the avatar's menu has both too)
function QuickToggles() {
  const [dark, setDark] = useState(() => document.body.classList.contains("dark"));
  const ar = getLang() === "ar", btn = "flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground";
  return (
    <>
      <button onClick={() => { toggleDark("panel"); setDark(document.body.classList.contains("dark")); }} className={btn}
              aria-label={t(dark ? "lightMode" : "darkMode")} title={t(dark ? "lightMode" : "darkMode")}>
        <Icon name={dark ? "sun" : "moon"} className="size-4" />
      </button>
      <button onClick={() => { const next = ar ? "en" : "ar"; setLang(next); track("language_changed", { to: next, source: "panel" }); }} className={btn}
              aria-label={ar ? "English" : "العربية"} title={ar ? "English" : "العربية"}>
        <span className="text-[13px] font-medium">{ar ? "En" : "ع"}</span>
      </button>
    </>
  );
}

type Place = { id: string; icon: IconName; label: string; onClick: (e: React.MouseEvent<HTMLButtonElement>) => void; active?: boolean; count?: number; badge?: number; primary?: boolean; kbd?: string; tint?: string };

// The chat's files under its pill, as drawn: each with its tile and when it changed, the one in view ticked, and every
// file at the end. It opens from the pill's start edge, the right in Arabic.
function ChatFilesMenu({ open, files, shown, onOpen, onAll, onClose }: {
  open: boolean; files: { path: string; name: string; at?: string }[]; shown?: string;
  onOpen: (f: { path: string; name: string }) => void; onAll: () => void; onClose: () => void;
}) {
  useEscape(onClose, open);
  const row = "flex w-full cursor-pointer items-center gap-2.5 rounded-lg px-2 text-start transition-colors hover:bg-secondary/70";
  return (
    <AnimatePresence>
      {open && <>
        <div className="fixed inset-0 z-40" onClick={onClose} />
        <motion.div initial={{ opacity: 0, y: -4, scale: 0.98 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: -4, scale: 0.98 }}
                    transition={{ duration: 0.16, ease: [0.32, 0.72, 0, 1] }}
                    className="absolute start-0 top-full z-50 mt-1.5 flex w-[310px] origin-top flex-col rounded-[14px] border border-border bg-background p-1.5">
          <p className="px-2 pb-1 pt-1.5 text-xs font-medium text-muted-foreground">{getLang() === "ar" ? "ملفات هذه المحادثة" : "This chat's files"}</p>
          {files.map((f) => (
            <button key={f.path} onClick={() => { onClose(); onOpen(f); }} className={cn(row, "h-12")}>
              <FileTile name={f.name} className="size-7.5" />
              <span className="flex min-w-0 flex-1 flex-col leading-snug">
                <span className="truncate text-sm text-foreground"><bdi>{shownName(f.name)}</bdi></span>
                {f.at && <span className="text-xs text-muted-foreground">{timeAgo(f.at)}</span>}
              </span>
              {f.path === shown && <Icon name="check" className="size-4 shrink-0" strokeWidth={2.4} />}
            </button>
          ))}
          <button onClick={() => { onClose(); onAll(); }} className={cn(row, "mt-1 h-10 text-sm font-medium text-foreground")}>
            <Icon name="folder" className="size-4.5 shrink-0" strokeWidth={1.8} />{getLang() === "ar" ? "كل الملفات" : "All files"}
          </button>
        </motion.div>
      </>}
    </AnimatePresence>
  );
}

// The panel's places: an icon and a name each, lit while its page is the canvas tab in view. New chat is a soft grey block,
// as the workspace above it is; Files, Routines and Apps carry their colour on a light wash (as a file's tile does), the rest stay plain.
function Places({ items }: { items: (Place | false)[] }) {
  const mark = (p: Place, w = 1.7) => (
    <span className="flex size-6 shrink-0 items-center justify-center rounded-md" style={p.tint ? { backgroundColor: p.tint + "1f", color: p.tint } : undefined}>
      <Icon name={p.icon} className="size-4" strokeWidth={w} />
    </span>
  );
  return (
    <div className="px-2 pb-2">
      {items.map((p) => p && (p.primary ? (
        <button key={p.id} onClick={p.onClick}
                className="mb-1.5 flex h-10 w-full cursor-pointer items-center gap-2 rounded-xl bg-foreground/[.05] px-3 text-sm font-medium text-foreground transition-colors hover:bg-foreground/[.08]">
          <Icon name={p.icon} className="size-4.5 shrink-0" strokeWidth={2} />
          <span className="min-w-0 flex-1 truncate text-start">{p.label}</span>
        </button>
      ) : (
        <button key={p.id} onClick={p.onClick} aria-current={p.active ? "page" : undefined}
                aria-label={p.kbd ? p.label : undefined} aria-keyshortcuts={p.kbd ? "Meta+K Control+K" : undefined}
                className={`mb-0.5 flex h-8 w-full cursor-pointer items-center gap-2 rounded-lg px-1 text-sm text-foreground transition-colors ${p.active ? "bg-secondary" : "hover:bg-secondary/60"}`}>
          {mark(p)}
          <span className="min-w-0 flex-1 truncate text-start">{p.label}</span>
          {p.badge ? <span className="min-w-5 rounded-full bg-[#3171F6] px-1.5 text-center text-[11px] font-semibold leading-5 text-white tabular-nums">{p.badge > 99 ? "99+" : p.badge}</span>
            : !!p.count && <span className="text-xs tabular-nums text-muted-foreground">{p.count > 99 ? "99+" : p.count}</span>}
          {p.kbd && <kbd dir="ltr" className="rounded-md border border-border px-1.5 font-sans text-[11px] text-muted-foreground max-lg:hidden">{p.kbd}</kbd>}
        </button>
      )))}
    </div>
  );
}

// Chats by when they last moved, in the order they come: Today, Yesterday, the week, the month, then each month before.
function byDay(rows: ChatRow[]): [string, ChatRow[]][] {
  const out = new Map<string, ChatRow[]>(), now = new Date(), today = new Date(now.toDateString()).getTime();
  for (const c of rows) {
    const d = new Date(c.updatedAt), ago = Math.round((today - new Date(d.toDateString()).getTime()) / 864e5);
    const key = ago <= 0 ? t("dayToday") : ago === 1 ? t("dayYesterday") : ago < 7 ? t("last7Days") : ago < 30 ? t("last30Days")
      : d.toLocaleDateString(getLang(), { month: "long", ...(d.getFullYear() !== now.getFullYear() ? { year: "numeric" } : {}) });
    out.set(key, [...(out.get(key) ?? []), c]);
  }
  return [...out];
}

type ChatActions = Pick<React.ComponentProps<typeof ChatsPanel>, "onShare" | "onMoveToTeam" | "onDelete" | "onToggleFavorite">;

// One chat's actions, the same from its row's ⋯ and from the top bar's chevron; at: what a share opens beside.
function chatMenu(s: ChatRow, a: ChatActions, rename: () => void, at: () => DOMRect | undefined): MenuItem[] {
  const fav = !!s.favoritedAt, share = a.onShare, move = a.onMoveToTeam;
  return [
    { icon: "favorite", label: t(fav ? "removeFavorite" : "addFavorite"), onClick: () => void a.onToggleFavorite(s.id, !fav) },
    ...(share && !s.team ? [{ icon: "share" as const, label: t("share"), onClick: () => share(s.id, s.title || "", at()) }] : []),
    { icon: "pencil", label: t("rename"), onClick: rename },
    ...(move && !s.team ? [{ icon: "users" as const, label: t("moveToTeam"), onClick: () => move(s.id) }] : []),
    { icon: "trash", label: t("delete"), danger: true, divider: true, onClick: () => a.onDelete(s.id) },
  ];
}

// The open chat's name in the top bar, after its workspace's, as claude.ai has it: a click renames it in place, its
// chevron opens the chat's menu under it. On a phone the menu alone, behind ⋯.
function ChatTitle({ row, actions, onRename }: { row: ChatRow; actions: ChatActions; onRename: (id: string, title: string) => Promise<void> }) {
  const [renaming, setRenaming] = useState(false), [menu, setMenu] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  if (renaming) return (
    <InlineInput initial={row.title || ""} onCancel={() => setRenaming(false)}
                 onSubmit={(title) => { setRenaming(false); if (title !== row.title) void onRename(row.id, title); }} />
  );
  const hover = "cursor-pointer rounded-lg transition-colors hover:bg-secondary/80";
  return (<>
    <div ref={box} className="flex min-w-0 items-center">
      <button onClick={() => setRenaming(true)} title={t("rename")} dir="auto"
              className={cn("h-7 min-w-0 max-w-72 truncate px-1.5 text-[15px] text-foreground", hover)}>
        {row.title || t("untitled")}
      </button>
      <button onClick={() => setMenu((o) => !o)} aria-label={t("more")} aria-haspopup="menu" aria-expanded={menu}
              className={cn("-ms-1 flex size-7 shrink-0 items-center justify-center text-muted-foreground", hover)}>
        <Icon name="chevron-down" className="size-3.5" />
      </button>
    </div>
    {menu && <DropdownMenu align="start" onClose={() => setMenu(false)}
                           items={chatMenu(row, actions, () => setRenaming(true), () => box.current?.getBoundingClientRect())} />}
  </>);
}

// A list of chats as titles alone, under what starts one. The panel's: the person's own, in two sections as claude.ai
// has them, Favorites (the starred) and Recent, each folded by a click on its heading, remembered; Recent's filter shows
// on hover: the unread alone, or grouped by date. The Team page's: the team's chats, under New team chat, as the phone
// has them, the starred first. A starred row has its star before its title. A dot holds the menu's place until hover:
// blue, a reply unread; amber, a card waiting on you. The rest (star, share, rename, move, delete) is in the menu.
function ChatsPanel({ chats, places, team, loading, activeId, onImport, onShare, onMoveToTeam, onLoad, onDelete, onRename, onToggleFavorite }: {
  chats?: ChatRow[];   // none without an account: the places alone
  places: React.ReactNode;
  team?: boolean;      // the team's chats, not the person's own
  loading: boolean;
  activeId?: string | null;
  onImport?: () => void;   // chats from Claude or ChatGPT: offered while the list is empty, then in Settings alone
  onShare?: (id: string, title: string, at?: DOMRect) => void;   // at: the row, for the dialog to open beside
  onMoveToTeam?: (id: string) => void;
  onLoad: (id: string) => void;
  onDelete: (id: string) => void;
  onRename: (id: string, title: string) => Promise<void>;
  onToggleFavorite: (id: string, on: boolean) => Promise<void>;
}) {
  const [renaming, setRenaming] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState<string | null>(null);
  const rowAt = useRef<DOMRect | undefined>(undefined);   // the row whose menu is open: a share opens beside it
  const [view, setView] = useState<{ unread?: boolean; byDate?: boolean }>(() => { try { return JSON.parse(localStorage.getItem("cycls_recents") || "{}"); } catch { return {}; } });
  const [filtering, setFiltering] = useState(false);   // the filter's menu open
  const pick = (v: typeof view) => { setView(v); localStorage.setItem("cycls_recents", JSON.stringify(v)); };
  const [shut, setShut] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem("cycls_shut") || "[]"); } catch { return []; } });   // the sections folded
  const fold = (id: string) => { const v = shut.includes(id) ? shut.filter((x) => x !== id) : [...shut, id]; setShut(v); localStorage.setItem("cycls_shut", JSON.stringify(v)); };
  const open = (id: string) => !shut.includes(id);
  const mine = (chats ?? []).filter((c) => !!c.team === !!team);
  const starred = mine.filter((c) => c.favoritedAt);   // each in the list's order
  const rest = mine.filter((c) => !c.favoritedAt && (team || !view.unread || c.unread || c.mention || c.waiting));   // the filter is Recent's
  const groups: [string, ChatRow[]][] = view.byDate ? byDay(rest) : [["", rest]];
  const empty = team ? !mine.length && t("noTeamChats") : view.unread ? !rest.length && t("noUnread") : !mine.length && t("noChats");

  const row = (s: ChatRow) => {
    const fav = !!s.favoritedAt, on = activeId === s.id;
    return (
      <div key={s.id} onClick={() => onLoad(s.id)} aria-current={on ? "true" : undefined}
           className={`group relative mx-2 mb-0.5 flex h-8 cursor-pointer items-center gap-2 rounded-lg ps-2.5 pe-1 transition-colors ${on ? "bg-secondary" : "hover:bg-secondary/50"}`}>
        {fav && <span data-star className="flex shrink-0 text-foreground"><Star size={12} /></span>}
        {renaming === s.id ? (
          <div className="min-w-0 flex-1" onClick={(e) => e.stopPropagation()}>
            <InlineInput initial={s.title || ""} onCancel={() => setRenaming(null)}
                         onSubmit={async (title) => { setRenaming(null); if (title !== s.title) await onRename(s.id, title); }} />
          </div>
        ) : (
          // a run outlives the chat left: its title shimmers while it works, as on the phone, or leaving it would look
          // the same as the agent stopping
          <span className={`min-w-0 flex-1 truncate text-sm ${s.run === "running" ? "text-shimmer" : "text-foreground"} ${on || s.unread || s.mention ? "font-medium" : ""}`}
                aria-busy={s.run === "running" || undefined} onDoubleClick={(e) => { e.stopPropagation(); setRenaming(s.id); }}>
            <bdi>{s.title || t("untitled")}</bdi>
          </span>
        )}
        {s.mention && <span className="shrink-0 rounded-full bg-[#3171F6] px-1.5 text-[11px] font-semibold leading-5 text-white">@</span>}
        <div className="relative flex shrink-0 items-center">
          {(s.waiting || (s.unread && !s.mention)) && (   // in the menu's place until hover; beside it where nothing hovers
            <span role="img" aria-label={t(s.waiting ? "waitingOnYou" : "unread")}
                  className={cn("mx-1 size-1.5 shrink-0 rounded-full", s.waiting ? "bg-[#F5A524]" : "bg-[#3171F6]",
                                "[@media(hover:hover)]:pointer-events-none [@media(hover:hover)]:absolute [@media(hover:hover)]:end-[11px] [@media(hover:hover)]:mx-0 [@media(hover:hover)]:group-hover:opacity-0")} />
          )}
          <button onClick={(e) => { e.stopPropagation(); rowAt.current = e.currentTarget.closest("[aria-current], .group")?.getBoundingClientRect(); setMenuOpen(menuOpen === s.id ? null : s.id); }} aria-label={t("more")}
                  className="flex size-7 cursor-pointer items-center justify-center rounded-md text-muted-foreground transition-all hover:bg-secondary hover:text-foreground focus-visible:opacity-100 [@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover:opacity-100">
            <Icon name="dots" className="size-4" />
          </button>
          {menuOpen === s.id && (
            <DropdownMenu onClose={() => setMenuOpen(null)}
                          items={chatMenu(s, { onShare, onMoveToTeam, onDelete, onToggleFavorite }, () => setRenaming(s.id), () => rowAt.current)} />
          )}
        </div>
      </div>
    );
  };

  return (
    <div dir={uiDir()} className="flex min-h-0 flex-1 flex-col">
      <div className="no-scrollbar flex-1 overflow-y-auto pb-4">
        {places}
        {chats && <>
          {loading && !chats.length && <LoadingBar />}
          {team ? <div className="pt-2">{[...starred, ...rest].map(row)}</div> : <>
            {starred.length > 0 && (
              <div className="pt-3">
                <Heading label={t("favorites")} open={open("favorites")} onToggle={() => fold("favorites")} />
                {open("favorites") && starred.map(row)}
              </div>
            )}
            <div className={cn("group/recents", starred.length ? "pt-2" : "pt-3")}>
              <Heading label={t("recent")} open={open("recent")} onToggle={() => fold("recent")}>
                <button onClick={() => setFiltering(!filtering)} aria-label={t("filter")} title={t("filter")} aria-pressed={!!(view.unread || view.byDate)}
                        className={`flex size-7 cursor-pointer items-center justify-center rounded-md transition-all hover:bg-secondary hover:text-foreground focus-visible:opacity-100 ${
                          view.unread || view.byDate || filtering ? "text-foreground" : "text-muted-foreground [@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/recents:opacity-100"}`}>
                  <svg viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" aria-hidden><path d="M4 7h16M7 12h10M10 17h4" /></svg>
                </button>
                {filtering && <DropdownMenu onClose={() => setFiltering(false)} items={[
                  { label: t("show"), heading: true },
                  { label: t("all"), checked: !view.unread, onClick: () => pick({ ...view, unread: false }) },
                  { label: t("unread"), checked: !!view.unread, onClick: () => pick({ ...view, unread: true }) },
                  { label: t("groupBy"), heading: true, divider: true },
                  { label: t("none"), checked: !view.byDate, onClick: () => pick({ ...view, byDate: false }) },
                  { label: t("byDate"), checked: !!view.byDate, onClick: () => pick({ ...view, byDate: true }) },
                ]} />}
              </Heading>
              {open("recent") && groups.map(([label, rows]) => rows.length > 0 && (
                <Fragment key={label}>
                  {label && <p className="ps-4.5 pe-3 pb-0.5 pt-2 text-xs leading-5 text-muted-foreground/70">{label}</p>}
                  {rows.map(row)}
                </Fragment>
              ))}
            </div>
          </>}
          {empty && !loading && (team || open("recent")) && <p className="px-4.5 py-1 text-sm text-muted-foreground/70">{empty}</p>}
          {onImport && !team && !mine.length && !loading && open("recent") && (
            <p className="px-4.5 py-1 text-sm leading-relaxed text-muted-foreground/70">
              {t("importComing")}{" "}
              <button onClick={onImport} className="cursor-pointer text-foreground underline underline-offset-2">{t("importBring")}</button>
            </p>
          )}
        </>}
      </div>
    </div>
  );
}

// A section's heading as claude.ai has them: small and quiet, a click folds the section, its chevron saying which way.
// What else it holds (Recent's filter) sits at its end.
function Heading({ label, open, onToggle, children }: { label: string; open: boolean; onToggle: () => void; children?: React.ReactNode }) {
  return (
    <div className="mb-0.5 flex h-7 items-center ps-3.5 pe-3">
      <button onClick={onToggle} aria-expanded={open}
              className="flex h-7 cursor-pointer items-center gap-1 rounded-lg ps-1 pe-1.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-secondary/60">
        {label}
        <Icon name={open ? "chevron-down" : "chevron-right"} className={cn("size-3.5", !open && "rtl:-scale-x-100")} />
      </button>
      <span className="flex-1" />
      {children}
    </div>
  );
}

type Share = { token: string; path: string; audience: string; title: string; shared_at: string };

// What this person has shared, chats and files: one opens to change who can see it, or to stop sharing it.
function SharedLinks({ shares, org, onOpen }: { shares: Share[]; org?: string; onOpen: (s: Share, at: DOMRect) => void }) {
  const [kind, setKind] = useState<"all" | "chat" | "file">("all");
  const shown = shares.filter((s) => kind === "all" || s.path.startsWith(`${kind}/`));
  return (
    <div dir={uiDir()} className="flex min-h-0 flex-1 flex-col">
      <div className="flex shrink-0 gap-1 px-3 py-2">
        {(["all", "chat", "file"] as const).map((k) => (
          <button key={k} onClick={() => setKind(k)} aria-pressed={kind === k}
                  className={`h-7 cursor-pointer rounded-full px-3 text-xs transition-colors ${kind === k ? "bg-secondary font-medium text-foreground" : "text-muted-foreground hover:text-foreground"}`}>
            {t(k === "all" ? "all" : k === "chat" ? "chats" : "files")}
          </button>
        ))}
      </div>
      <div className="no-scrollbar flex-1 overflow-y-auto pb-4">
        {!shown.length && <p className="px-4 py-8 text-center text-sm text-muted-foreground">{t("noShares")}</p>}
        {shown.map((s) => {
          const chat = s.path.startsWith("chat/"), inOrg = s.audience?.startsWith("org:");
          return (
            <button key={s.token} onClick={(e) => onOpen(s, e.currentTarget.getBoundingClientRect())}
                    className="flex w-full cursor-pointer items-center gap-3 px-3 py-2 text-start transition-colors hover:bg-secondary/50">
              <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-secondary text-muted-foreground">
                <Icon name={chat ? "chat" : "doc"} className="size-4" strokeWidth={1.8} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm text-foreground"><bdi>{s.title || (chat ? t("untitled") : s.path.split("/").pop())}</bdi></span>
                <span className="flex items-center gap-1 text-xs text-muted-foreground">
                  <Icon name={inOrg ? "org" : "globe"} className={`size-3 shrink-0 ${inOrg ? "" : "text-[#3171F6]"}`} />
                  <span className="truncate">{inOrg ? `${t("anyoneInOrg")} ${org || ""}` : t("anyoneWithLink")}{s.shared_at ? ` · ${formatShortDate(s.shared_at)}` : ""}</span>
                </span>
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

// A message waiting on the current run. Dashed border marks it as not-yet-
// sent; clicking pulls it back into the composer (the same gesture that
// accepts a follow-up), which is also the only way to send one while an
// explicit Stop is holding the queue.
function RunIndicator({ step, startedAt, onStop, label }: {
  step: string | null;
  startedAt: string | null;
  onStop?: () => void;   // none for someone else's request in a team chat
  label?: string;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const h = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(h);
  }, []);
  const secs = startedAt ? Math.max(0, Math.floor((now - Date.parse(startedAt)) / 1000)) : null;
  const elapsed = secs == null ? null
    : secs < 60 ? `${secs}s` : `${Math.floor(secs / 60)}m ${String(secs % 60).padStart(2, "0")}s`;
  return (
    <motion.div
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: 4 }}
      transition={{ duration: 0.15 }}
      className="mb-2 px-1"
    >
      <div className="flex items-center gap-2 rounded-2xl border border-border bg-secondary/40 py-1.5 ps-3 pe-1.5">
        <span className="inline-block size-1.5 shrink-0 rounded-full bg-emerald-500 animate-pulse" />
        <span className="min-w-0 flex-1 truncate text-sm text-muted-foreground" dir="auto">
          {label || (step && stepText(step)) || t("working")}
          {elapsed && <span className="ms-2 tabular-nums text-muted-foreground/60">{elapsed}</span>}
        </span>
        {onStop && (
          <button
            onClick={onStop}
            className="shrink-0 rounded-full px-2.5 py-1 text-xs text-muted-foreground/80 hover:bg-secondary hover:text-foreground transition-colors cursor-pointer"
          >
            {t("stopRun")}
          </button>
        )}
      </div>
    </motion.div>
  );
}

// The top bar's way to the plans, for a payer on a free plan: from the first screen it says this is a paid service.
// Outlined, the one touch of colour its star in the brand's blue and orange.
function SubscribeButton({ onClick }: { onClick: () => void }) {
  const id = useId().replace(/\W/g, "");   // a url(#…) reference doesn't take useId's colons
  return (
    <button type="button" onClick={onClick} dir="auto" aria-label={t("subscribe")}
            className="me-1 inline-flex h-8 shrink-0 cursor-pointer items-center gap-1.5 rounded-full border border-border ps-3 pe-3.5 text-[13px] font-medium text-foreground transition-colors hover:bg-secondary max-sm:px-2.5">
      <svg viewBox="0 0 24 24" className="size-3.5 shrink-0" aria-hidden>
        <defs>
          <linearGradient id={id} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0.2" stopColor="#3171F6" /><stop offset="0.8" stopColor="#EF8733" />
          </linearGradient>
        </defs>
        <path fill={`url(#${id})`} d="M12 0l1.11 3.78c.98 3.43 3.68 6.12 7.11 7.12L24 11.98l-3.78 1.09c-3.43 1-6.13 3.69-7.11 7.12L12 24l-1.11-3.78c-.98-3.43-3.68-6.12-7.11-7.11L0 12.02l3.78-1.09c3.43-1 6.13-3.69 7.11-7.12L12 0z" />
      </svg>
      <span className="max-sm:hidden">{t("subscribe")}</span>   {/* a phone's top has room for its star alone */}
    </button>
  );
}

// The connection, over the message box, while it isn't simply there: lost (and what waits on it), coming back,
// back. Lost is not an error: a message that never left goes again by itself, and a run kept going without us
// wears the star a working step wears.
function ConnectionState({ connection: { phase, held }, onReconnect }: { connection: Connection; onReconnect: () => void }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: 4 }}
      transition={{ duration: 0.15 }}
      className="mb-2 px-1"
    >
      <div role="status" className="flex items-center gap-2.5 rounded-2xl border border-border bg-secondary/40 py-1.5 ps-3 pe-1.5">
        {phase === "dropped" && held === "run" && <GlowStar size={14} />}
        {phase === "dropped" && held !== "run" && (
          <svg className="size-3.5 shrink-0 text-amber-600 dark:text-amber-400" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" viewBox="0 0 24 24">
            <path d="m2 2 20 20M5.782 5.782A7 7 0 0 0 9 19h8.5a4.5 4.5 0 0 0 1.307-.193M21.532 16.5A4.5 4.5 0 0 0 17.5 10h-1.79A7.008 7.008 0 0 0 10 5.07" />
          </svg>
        )}
        {phase === "reconnecting" && <Spinner className="size-3.5 shrink-0 text-muted-foreground" />}
        {phase === "resumed" && <Icon name="check" className="size-3.5 shrink-0 text-emerald-500" strokeWidth={2} />}
        <span className="min-w-0 flex-1 py-1 text-sm text-muted-foreground" dir="auto">
          {t(phase === "reconnecting" ? "connReconnecting" : phase === "resumed" ? "connBack"
            : held === "send" ? "connPending" : held === "run" ? "connRun" : "connLost")}
        </span>
        {phase === "dropped" && (
          <button
            onClick={onReconnect}
            className="shrink-0 rounded-full px-2.5 py-1 text-xs text-muted-foreground/80 hover:bg-secondary hover:text-foreground transition-colors cursor-pointer"
          >
            {t("reconnect")}
          </button>
        )}
      </div>
    </motion.div>
  );
}

// Messages written while the agent works, in the order they'll go: each can be edited (tap it) or dropped. After
// Stop the queue holds until something is sent.
function MessageQueue({ items, held, onEdit, onDrop }: {
  items: { id: string; text: string }[];
  held: boolean;
  onEdit: (id: string) => void;
  onDrop: (id: string) => void;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: 4 }}
      transition={{ duration: 0.15 }}
      className="mb-2 rounded-2xl border border-dashed border-border bg-secondary/30 px-2 py-1.5"
    >
      <div className="flex items-center justify-between gap-3 px-1.5 pb-1 text-xs text-muted-foreground">
        <span>{t("queueCount").replace("{n}", String(items.length))}</span>
        <span className="truncate">{t(held ? "queueHeldNote" : "queueSendsAfter")}</span>
      </div>
      <ul className="flex flex-col">
        <AnimatePresence initial={false}>
          {items.map((m) => (
            <motion.li key={m.id} layout initial={{ opacity: 0, y: 4 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}
                       transition={{ duration: 0.15 }} className="flex items-center gap-1 rounded-xl py-0.5 ps-1.5 hover:bg-secondary/60">
              <Icon name="arrow-right" className="size-3 shrink-0 text-muted-foreground/70 rtl:-scale-x-100" />
              <button onClick={() => onEdit(m.id)} title={held ? t("queuedHeld") : t("queuedHint")} dir="auto"
                      className="min-w-0 flex-1 cursor-pointer truncate text-start text-sm text-foreground/80 transition-colors hover:text-foreground">
                {m.text}
              </button>
              <button onClick={() => onDrop(m.id)} aria-label={t("queueRemove")}
                      className="shrink-0 cursor-pointer rounded-full p-1.5 text-muted-foreground/60 transition-colors hover:bg-secondary hover:text-foreground">
                <Icon name="x" className="size-3" />
              </button>
            </motion.li>
          ))}
        </AnimatePresence>
      </ul>
    </motion.div>
  );
}

// A run the server lost before it finished (a deploy, a crash, its time cap) ends the chat here, not in silence.
function ContinueLine({ onContinue }: { onContinue: () => void }) {
  return (
    <div className="flex w-full max-w-3xl flex-wrap items-center gap-2.5 px-6 pb-4 text-[13px] text-muted-foreground">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" className="size-4" aria-hidden>
        <path d="M12 21a9 9 0 100-18 9 9 0 000 18zM10 15V9m4 6V9" />
      </svg>
      <span>{t("runCutOff")}</span>
      <button type="button" onClick={onContinue}
              className="cursor-pointer rounded-full border border-border px-3 py-1.5 text-foreground transition-colors hover:bg-secondary">
        {t("continueRun")}
      </button>
    </div>
  );
}

// The agent's `ask` tool — a question card above the composer. Options are
// shortcuts, never a gate: the composer stays live and typing any reply
// answers too.
//
// Several questions step one at a time rather than stacking. Stacked, a
// three-question card is a form the user has to scan before answering any of
// it, and it crowds the composer off small screens; one at a time keeps each
// question the only thing being asked.
//
// How a step commits depends on what it is. A single-select row IS the answer,
// so tapping it advances (and on the last step, sends) — a radio that never
// gets to show a checked state would be decoration. Multi-select and open
// questions can't know when you're done, so they get an explicit Next/Submit.
function FollowUpChip({ text, onAccept, onDismiss }: {
  text: string;
  onAccept: () => void;
  onDismiss: () => void;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.15 }}
      className="mb-2 flex justify-start px-1"
    >
      {/* Logical padding (ps/pe) so the text side keeps its inset in RTL;
          long suggestions wrap inside the composer's width. */}
      <div className="flex max-w-full items-center gap-0.5 rounded-2xl border border-border bg-background py-1.5 ps-3.5 pe-1.5 shadow-sm">
        <button
          onClick={onAccept}
          title={t("followUpHint")}
          className="min-w-0 text-start text-sm leading-snug break-words text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
          dir="auto"
        >
          {text}
        </button>
        <button
          onClick={onDismiss}
          className="shrink-0 rounded-full p-1 text-muted-foreground/60 hover:bg-secondary hover:text-foreground transition-colors cursor-pointer"
          aria-label="Dismiss"
        >
          <Icon name="x" className="size-3" />
        </button>
      </div>
    </motion.div>
  );
}

// The empty screen's brand hero. `absolute` floats it above the centered
// input (the classic layout); in flow it stacks over input + gallery. Also
// rendered by the signed-out public shell (App.tsx), same face both sides.
export function EmptyHero({ meta, absolute }: {
  meta: { name: string; description?: string; logo?: string };
  absolute?: boolean;
}) {
  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      transition={{ delay: 0.4 }}
      className={cn(
        "flex flex-col items-center gap-4 text-center",
        absolute ? "absolute bottom-full left-0 right-0 mb-10" : "mb-10",
      )}
    >
      {meta.logo && (meta.logo.startsWith("<") ? (
        <div className="size-16 rounded-xl overflow-hidden border border-border" dangerouslySetInnerHTML={{ __html: meta.logo }} />
      ) : (
        <img src={meta.logo} alt="" className="size-16 rounded-xl object-cover border border-border" />
      ))}
      <h2 className="font-display text-2xl font-semibold text-foreground">{meta.name}</h2>
      {meta.description && <p className="text-base text-muted-foreground max-w-lg">{meta.description}</p>}
    </motion.div>
  );
}

export function Suggestions({
  onSelect,
  onPreview,
  input,
}: {
  onSelect: (text: string) => void;
  onPreview: (text: string) => void;
  input: string;
}) {
  const [activeCategory, setActiveCategory] = useState<string | null>(null);
  const lang = getLang();
  const suggestions = SUGGESTIONS[lang] || SUGGESTIONS.en;

  // Reset active category when input is cleared
  useEffect(() => {
    if (!input && activeCategory) {
      setActiveCategory(null);
    }
  }, [input, activeCategory]);

  const activeSuggestion = suggestions.find((s) => s.label === activeCategory);

  return (
    <div className="mt-3 px-1">
      <AnimatePresence mode="wait">
        {!activeCategory ? (
          <motion.div
            key="categories"
            initial={{ opacity: 0, y: 4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.15 }}
            className="flex flex-wrap gap-2 justify-center max-h-10 overflow-hidden"
          >
            {suggestions.map((s, i) => (
              <motion.button
                key={s.label}
                initial={{ opacity: 0, scale: 0.95 }}
                animate={{ opacity: 1, scale: 1 }}
                transition={{ duration: 0.15, delay: i * 0.02 }}
                onClick={() => {
                  setActiveCategory(s.label);
                  onPreview(s.highlight);
                  track("suggestion_category_selected", { category: s.label });
                }}
                className="flex items-center gap-2 rounded-full border border-border px-3.5 py-2 text-sm text-muted-foreground hover:text-foreground hover:border-foreground/30 hover:bg-secondary/50 transition-colors cursor-pointer"
              >
                {s.icon}
                {s.label}
              </motion.button>
            ))}
          </motion.div>
        ) : (
          <motion.div
            key="items"
            initial={{ opacity: 0, y: 4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.15 }}
            className="flex flex-col gap-1"
          >
            {activeSuggestion?.items.map((item, i) => {
              const highlight = activeSuggestion.highlight;
              const idx = item.indexOf(highlight);
              return (
                <motion.button
                  key={item}
                  initial={{ opacity: 0, x: -8 }}
                  animate={{ opacity: 1, x: 0 }}
                  transition={{ duration: 0.15, delay: i * 0.05 }}
                  onClick={() => {
                    track("suggestion_prompt_clicked", {
                      category: activeSuggestion.label,
                      prompt: item,
                    });
                    onSelect(item);
                    setActiveCategory(null);
                  }}
                  className="w-full text-start px-3 py-2 rounded-xl text-sm text-muted-foreground hover:bg-secondary/50 transition-colors cursor-pointer"
                >
                  {idx >= 0 ? (
                    <>
                      {item.slice(0, idx)}
                      <span className="text-foreground font-medium">{highlight}</span>
                      {item.slice(idx + highlight.length)}
                    </>
                  ) : (
                    item
                  )}
                </motion.button>
              );
            })}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
