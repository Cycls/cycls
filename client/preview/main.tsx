// A local look at the side panel: the real <Chat>, its server answered here. Not shipped; deleted once approved.
// ?lang=en, ?space=personal (no Team), ?plan=free|pro (default: an iOS subscriber), ?limit (a reply uses the last free
// message), ?org=none (in no organization; else in two, the first in use). Serve it with preview/vite.config.ts.
import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import "../src/index.css";
import { ToastProvider } from "../src/lib/toast";
import { applyTheme } from "../src/lib/utils";
import { setLang } from "../src/lib/i18n";
import { useChat } from "../src/hooks/use-chat";
import { useFiles } from "../src/hooks/use-files";
import { Chat } from "../src/components/chat";
import { account as billed, setup } from "./billing";
import namaaLogo from "./namaa.svg";
import haseefLogo from "./haseef.svg";

const q = new URLSearchParams(location.search);
const ar = q.get("lang") !== "en";
setLang(ar ? "ar" : "en");
applyTheme();
const say = (a: string, e: string) => (ar ? a : e);
const ago = (h: number) => new Date(Date.now() - h * 36e5).toISOString();
let teamWs = q.get("space") !== "personal";
// A search's results as Brave sends them (the words it matched in <strong>, characters escaped), in "Riyadh market study"
const SOURCES = [
  { title: say("سوق التجزئة في الرياض &amp; توقعات 2027", "Riyadh&#x27;s retail market &amp; the 2027 outlook"), url: "https://www.knightfrank.com/research",
    snippet: say("نمت مساحات <strong>التجزئة</strong> في <strong>الرياض</strong> بنسبة 8٪ خلال 2026، مع طلب متزايد على المراكز المجتمعية &quot;الصغيرة&quot;.",
                 "<strong>Riyadh</strong> retail space grew 8% in 2026, with rising demand for &quot;community&quot; centres and a <strong>market</strong> that favours mixed use.") },
  { title: "Saudi Vision 2030", url: "https://www.vision2030.gov.sa/en", snippet: "The <strong>Riyadh</strong> region leads non-oil growth." },
];

// Another agent asked (?id=c16, or a message naming Namaa): the faces their /config publishes
const NAMAA = { agent: "namaa", names: { en: "Namaa", ar: "نماء" }, icon: namaaLogo };
const HASEEF = { agent: "haseef", names: { en: "Haseef", ar: "حصيف" }, icon: haseefLogo };
const ASK_NAMAA = say("ما وضع أرامكو للتوزيعات مقارنة بنظيراتها في تاسي؟", "How does Aramco's dividend compare with its TASI peers?");
const NAMAA_SAYS = say("**عائد التوزيع ٦٫٢٪**، الأعلى بين شركات الطاقة المدرجة.\n\n| الشركة | العائد |\n|---|---|\n| أرامكو | ٦٫٢٪ |\n| سابك | ٤٫١٪ |\n| بترو رابغ | — |\n\nالتوزيع الأساسي ثابت منذ ٢٠٢٣، وتوزيع الأداء خُفّض في الربع الثاني.",
  "**Dividend yield 6.2%**, the highest among listed energy companies.\n\n| Company | Yield |\n|---|---|\n| Aramco | 6.2% |\n| SABIC | 4.1% |\n| Petro Rabigh | — |\n\nThe base dividend has held since 2023; the performance dividend was cut in Q2.");
const ASK_HASEEF = say("ما المخاطر النظامية في بند الإنهاء من عقد التوريد؟", "What are the legal risks in the supply contract's termination clause?");
const HASEEF_SAYS = say("البند ١٤ يتيح الإنهاء **دون إشعار** للمورّد وحده، وهذا لا يتوافق مع نظام المعاملات المدنية (المادة ١٠٧). يُقترح إشعار مدته ٦٠ يومًا للطرفين.",
  "Clause 14 lets the supplier alone terminate **without notice**, which conflicts with the Civil Transactions Law (Article 107). Suggest 60 days' notice for both sides.");

let chats: { id: string; title: string; updatedAt: string; favoritedAt?: string | null; team?: boolean; unread?: boolean; mention?: boolean; waiting?: boolean }[] = [
  { id: "c1", title: say("خطة إطلاق المنتج الجديد", "New product launch plan"), updatedAt: ago(0.3), favoritedAt: ago(1) },
  { id: "c2", title: say("تحليل مبيعات الربع الثالث", "Q3 sales analysis"), updatedAt: ago(2), unread: true },
  { id: "c3", title: say("عرض تقديمي للمستثمرين", "Investor pitch deck"), updatedAt: ago(5), favoritedAt: ago(30) },
  { id: "c4", title: say("مراجعة عقد التوريد", "Supply contract review"), updatedAt: ago(26), waiting: true },
  { id: "c5", title: say("ملخص اجتماع مجلس الإدارة", "Board meeting summary"), updatedAt: ago(30) },
  { id: "c6", title: say("رسالة للعملاء عن التحديث الجديد", "Customer email about the update"), updatedAt: ago(50), unread: true },
  { id: "c7", title: say("مهام الأسبوع القادم", "Next week's tasks"), updatedAt: ago(75), favoritedAt: ago(80) },
  { id: "c8", title: say("أفكار لحملة رمضان", "Ramadan campaign ideas"), updatedAt: ago(100) },
  { id: "c9", title: say("مقارنة عروض الموردين", "Supplier quotes compared"), updatedAt: ago(150) },
  { id: "c10", title: say("ترجمة دليل المستخدم", "User guide translation"), updatedAt: ago(200) },
  { id: "c11", title: say("خطة توظيف فريق المبيعات", "Sales hiring plan"), updatedAt: ago(300) },
  { id: "c12", title: say("تقرير الأداء الشهري", "Monthly performance report"), updatedAt: ago(400) },
  { id: "c13", title: say("ميزانية العام القادم", "Next year's budget"), updatedAt: ago(1000) },
  { id: "c14", title: say("دراسة السوق في الرياض", "Riyadh market study"), updatedAt: ago(1100) },
  { id: "c15", title: say("خطة المحتوى لوسائل التواصل", "Social media content plan"), updatedAt: ago(2600) },
  { id: "c16", title: say("قرار عقد التوريد مع أرامكو", "Aramco supply contract decision"), updatedAt: ago(0.1) },
  { id: "team-1", title: say("اجتماع الفريق الأسبوعي", "Weekly team sync"), updatedAt: ago(1), team: true, unread: true },
  { id: "team-2", title: say("خطة التسويق للربع القادم", "Next quarter marketing"), updatedAt: ago(20), team: true, mention: true },
  { id: "team-3", title: say("متابعة المشاريع", "Project follow-ups"), updatedAt: ago(60), team: true },
];
const entries = [
  { name: say("التقارير", "Reports"), type: "directory", size: 0, modified: ago(5),
    edited: { by: { id: "u_khalid", name: say("خالد", "Khalid") }, at: ago(5), action: "uploaded" } },
  { name: say("العروض التقديمية", "Decks"), type: "directory", size: 0, modified: ago(30) },
  { name: say("خطة الإطلاق.pdf", "Launch plan.pdf"), type: "file", size: 482113, modified: ago(1),   // the agent, asked by you
    edited: { by: { id: "u_me", name: say("محمد", "Mohammed"), you: true }, at: ago(1), agent: "Super", action: "created",
              chat: { id: "c1", title: say("خطة إطلاق المنتج الجديد", "New product launch plan") } } },
  { name: say("المبيعات.xlsx", "Sales.xlsx"), type: "file", size: 91234, modified: ago(3),   // a teammate, by hand
    edited: { by: { id: "u_sara", name: say("سارة", "Sara") }, at: ago(3), action: "edited" } },
];
const connector = (name: string, title: string, connected: boolean) => ({
  name, scope: "user", kind: "oauth", hint: null, connected, connected_as: connected ? "user" : null, admin: false, allowed: true, on: true,
  org_admin: false, team: null, title: { en: title, ar: title }, description: { en: "", ar: "" }, category: { en: "", ar: "" }, story: null,
  about: null, icon: null, prompts: [], showcase: "prompts", gallery: [], gradient: null, links: [], use_cases: [], skills: [],
  developer: null, website: null, privacy: null, terms: null, docs: null,
});

// The server, answered here
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
const stream = (events: object[], done: () => void) => {
  const enc = new TextEncoder();
  let i = 0;
  return new Response(new ReadableStream({ async pull(c) {
    await new Promise((r) => setTimeout(r, 400));
    if (i < events.length) c.enqueue(enc.encode(`data: ${JSON.stringify(events[i++])}\n\n`));
    else { done(); c.enqueue(enc.encode("data: [DONE]\n\n")); c.close(); }
  } }), { headers: { "Content-Type": "text/event-stream" } });
};
let made = 0, goneBack = false;
const real = window.fetch.bind(window);
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(input instanceof Request ? input.url : String(input), location.href);
  const p = url.pathname, method = init?.method ?? "GET";
  if (url.origin !== location.origin || /^\/(@|node_modules|src|preview|__)/.test(p)) return real(input, init);
  await new Promise((r) => setTimeout(r, 40));   // a network's round trip: the page renders its loading states, as it does live
  if (p === "/chats") return json(chats.filter((c) => teamWs || !c.team));
  const one = p.match(/^\/chats\/([^/]+)$/)?.[1];
  if (one && method === "PUT") { const patch = JSON.parse(String(init?.body ?? "{}")); chats = chats.map((c) => (c.id === one ? { ...c, ...patch } : c)); return json({}); }
  if (one && method === "DELETE") { chats = chats.filter((c) => c.id !== one); return json({}); }
  if (one && url.searchParams.has("since")) return new Response(null, { status: 204 });   // a catch-up: nothing new, as the server says
  if (one) {
    const c = chats.find((x) => x.id === one);
    if (one === "c16") return json({ title: c?.title ?? "", start: 0, next: 2, run: null, messages: [
      { role: "user", content: say("هل نوقّع عقد التوريد؟ راجع وضع أرامكو في السوق ومخاطر العقد.", "Should we sign the supply contract? Check Aramco's market position and the contract's risks.") },
      { role: "assistant", content: "", parts: [
        { type: "step", id: "w1", tool_name: "Web Search", step: "Aramco supply contract 2026" },
        { type: "step", id: "d1", tool_name: "Namaa", step: ASK_NAMAA, ok: true, delegate: { ...NAMAA, task: ASK_NAMAA, ms: 18400, report: NAMAA_SAYS } },
        { type: "step", id: "d2", tool_name: "Haseef", step: ASK_HASEEF, ok: false, delegate: { ...HASEEF, task: ASK_HASEEF, ms: 90000 } },
        { type: "sources", id: "d1", sources: SOURCES },
        { type: "text", text: say("وضع أرامكو المالي قوي، لكن بند الإنهاء يحتاج تعديلًا قبل التوقيع.", "Aramco's finances are strong, but the termination clause needs changing before you sign.") }] }] });
    return json({ title: c?.title ?? "", start: 0, next: 2, run: null, messages: c?.team
      ? [{ role: "user", id: "m1", content: say("صباح الخير، أين وصلنا في خطة التسويق؟", "Morning! Where are we on the marketing plan?"), by: { id: "u_sara", name: say("سارة", "Sara") } }]
      : [{ role: "user", content: c?.title ?? "" },
         { role: "assistant", content: "", parts: [{ type: "text", text: say("هذه مسودة أولى، ويمكنني تفصيل أي جزء منها.", "Here is a first draft. I can expand any part of it.")
             + (one === "c14" ? say(" وهذه [المسودة القديمة](gone.md).", " Here's [the old draft](gone.md).") : "") },
           ...(one === "c14" ? [{ type: "sources", sources: SOURCES }] : [])] }] });
  }
  if (p === "/chat" && method === "POST") {
    const id = `p${++made}`, body = JSON.parse(String(init?.body ?? "{}"));
    const last = body.messages?.at?.(-1)?.content;
    const title = (typeof last === "string" ? last : say("محادثة جديدة", "New chat")).split(/\s+/).slice(0, 5).join(" ");
    if (typeof last === "string" && /namaa|haseef|نماء|حصيف/i.test(last)) {   // a live consult: asking, then the answers
      const ask = (f: object, task: string) => ({ type: "step", tool_name: "", step: task, delegate: { ...f, task } });
      return stream([{ type: "chat_id", chat_id: id }, { ...ask(NAMAA, ASK_NAMAA), id: "d1" }, { ...ask(HASEEF, ASK_HASEEF), id: "d2" },
                     ...Array(8).fill({ type: "ping" }),
                     { type: "step", id: "d1", ok: true, delegate: { ...NAMAA, task: ASK_NAMAA, ms: 4100, report: NAMAA_SAYS } },
                     ...Array(4).fill({ type: "ping" }),
                     { type: "step", id: "d2", ok: true, delegate: { ...HASEEF, task: ASK_HASEEF, ms: 5800, report: HASEEF_SAYS } },
                     { type: "text", text: say("وضع أرامكو المالي قوي، لكن بند الإنهاء يحتاج تعديلًا.", "Aramco's finances are strong, but the termination clause needs changing.") }],
                    () => { chats = [{ id, title, updatedAt: new Date().toISOString() }, ...chats]; });
    }
    return stream([{ type: "chat_id", chat_id: id }, { type: "text", text: say("حاضر، ", "On it, ") }, { type: "text", text: say("هذه البداية.", "here is a start.") },
                   ...(q.has("limit") ? [{ type: "usage", used: 14, limit: 14, per: "month", resets: "2027-01-01" }] : [])],   // ?limit: the free messages run out
                  () => { chats = [{ id, title, updatedAt: new Date().toISOString() }, ...chats]; });
  }
  if (p === "/connectors") return json([connector("gmail", "Gmail", true), connector("github", "GitHub", false), connector("notion", "Notion", false)]);
  if (p === "/files") return json(url.searchParams.get("path") ? [] : entries);
  if (p.startsWith("/files-info/")) {   // a file's record: who made it and who changed it since
    const e = entries.find((x) => x.name === decodeURIComponent(p).split("/").pop()) as { edited?: { action?: string } } | undefined;
    const made = { by: { id: "u_me", name: say("محمد", "Mohammed"), you: true }, at: ago(50), action: "uploaded" };
    return json(!e?.edited ? { activity: [] } : e.edited.action === "created" ? { created: e.edited, activity: [e.edited] }
      : { created: made, edited: e.edited, activity: [e.edited, made] });
  }
  // gone.md: deleted since "Riyadh market study" named it, in the trash until restored (?file=gone.md opens its tab)
  if (p.startsWith("/files-check/")) return json(decodeURIComponent(p.slice(13)) !== "gone.md" || goneBack ? { exists: true }
    : { exists: false, trash: { id: "t1", path: "gone.md", kind: "file", by: "user", deleted_at: ago(2) } });
  if (p === "/trash/t1/restore") { goneBack = true; return json({ ok: true, path: "gone.md" }); }
  if (p === "/files/gone.md") return goneBack ? new Response(say("# المسودة القديمة\n\nعادت من سلة المحذوفات.", "# The old draft\n\nBack from the trash."))
    : new Response(JSON.stringify({ detail: "File not found" }), { status: 404 });
  if (p.startsWith("/inbox")) return json({ items: [], unread: 0 });
  if (p === "/explore") return real("https://cms.cycls.ai/agents");   // the real list: one subscription covers them
  return json([]);
};

const general = { id: "t-shared", name: say("عام", "General"), type: "team" as const, role: "admin", builtin: "general" };
const people = [{ id: "u_me", name: say("محمد", "Mohammed") }, { id: "u_sara", name: say("سارة", "Sara") }, { id: "u_khalid", name: say("خالد", "Khalid") }];

const ORGS = q.get("org") === "none" ? [] : [{ id: "org_1", name: say("شركة الريادة", "Acme Inc"), imageUrl: "" }, { id: "org_2", name: say("مؤسسة النخبة", "Northwind"), imageUrl: "" }];

function Workspace({ ws, onSwitch, org, onSwitchOrg }: { ws: string | null; onSwitch: (id: string | null) => void; org: string | null; onSwitchOrg: (id: string | null) => void }) {
  const chat = useChat("");
  const restored = useRef(false);   // App.tsx's restore, once
  useEffect(() => { const id = new URLSearchParams(location.search).get("id"); if (id && !restored.current) { restored.current = true; chat.loadChat(id).catch(() => {}); } }, []);
  const f = useFiles("");
  const files = {
    entries: f.entries, path: f.path, loading: f.loading, onNavigate: f.list, onReload: f.reload, onUpload: f.upload, onUploadBatch: f.uploadBatch,
    onMkdir: f.mkdir, onRename: f.rename, onDelete: f.remove, onOpenFile: f.openFile, readFile: f.readFile, writeFile: f.writeFile,
    writeNew: f.writeNew, newDesign: f.newDesign, exportDesign: f.exportDesign, brand: f.brand, fetchVersioned: f.fetchVersioned,
    videoEditor: f.videoEditor, officeEditor: f.officeEditor, designLive: f.designLive, listVersions: f.listVersions, versionBlob: f.versionBlob,
    versionPreview: f.versionPreview, restoreVersion: f.restoreVersion, deckOp: f.deckOp, comments: f.comments, fetchConnector: f.fetchConnector,
    appData: f.appData, searchFiles: f.searchFiles, recentFiles: f.recentFiles, listFolders: f.listFolders, fileInfo: f.fileInfo, checkFile: f.checkFile,
    onListTrash: f.listTrash, onRestoreTrash: f.restoreTrash, onPurgeTrash: f.purgeTrash, onEmptyTrash: f.emptyTrash, org: null,
  };
  const account = {
    user: { id: "u_me", name: people[0].name, email: "you@example.com" }, ...billed, org: null,
    onSignOut() {}, onManageAccount() {}, onCreateOrg() {}, onManageOrg() {}, onSwitchOrg,
    activeOrg: org ? { ...ORGS.find((o) => o.id === org)!, role: "org:admin" } : undefined, orgs: ORGS,
    workspaces: org ? { active: ws ? general : null, items: [general], canCreate: true, isOrgAdmin: true, orgMembers: people, orgMembersComplete: true,
      onSwitch, onCreate: async () => general, onUpdate: async () => general, onDelete: async () => {}, fetchMembers: async () => [],
      onSetMember: async () => {}, onRemoveMember: async () => {} } : undefined,
  };
  return <Chat chat={chat} onShare={async () => `${location.origin}/s/preview`} files={files as never} account={account as never} config={{ name: "super", routines: [], plans: setup } as never} view={`u_me:${ws}`} />;
}

function Preview() {
  const [org, setOrg] = useState<string | null>(ORGS[0]?.id ?? null);
  const [ws, setWs] = useState<string | null>(teamWs && org ? general.id : null);
  const onSwitch = (id: string | null) => { teamWs = !!id; setWs(id); };
  return <Workspace key={`${org}:${ws ?? "personal"}`} ws={ws} onSwitch={onSwitch} org={org} onSwitchOrg={(id) => { setOrg(id); if (!id) onSwitch(null); }} />;
}

createRoot(document.getElementById("root")!).render(<StrictMode><ToastProvider><Preview /></ToastProvider></StrictMode>);

// ?tap=<label>,…: buttons pressed once the page settles, for screenshots
const taps = q.get("tap")?.split(",") ?? [];
setTimeout(function next() {
  const label = taps.shift();
  if (!label) return;
  [...document.querySelectorAll("button")].find((b) => [b.getAttribute("aria-label"), b.textContent?.trim(), b.firstChild?.textContent].includes(label))?.click();
  setTimeout(next, 400);
}, 1500);
