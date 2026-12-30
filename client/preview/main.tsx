// A local look at the side panel: the real <Chat>, its server answered here. Not shipped; deleted once approved.
// ?lang=en, ?shared=chat|file (a share link's page; &path= picks the file), ?apps=none (no app yet), ?space=personal (no Team), ?plan=free|pro (default: an iOS subscriber), ?limit (a reply uses the last free
// message), ?org=none (in no organization; else in two, the first in use). Serve it with preview/vite.config.ts.
import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import "../src/index.css";
// Fatimah from the brand folder beside this repo as the primary font, as an agent attaches it with .brand(fonts=)
import fatimah from "../../../brand/fonts/itf-fatimah-arabic/itfFatimahArabic-Bold-salt-ss01.otf?url";
document.head.insertAdjacentHTML("beforeend", `<style>@font-face { font-family: "cycls-primary"; font-weight: 700; src: url("${fatimah}") format("opentype");
  unicode-range: U+0600-06FF, U+0750-077F, U+08A0-08FF, U+FB50-FDFF, U+FE70-FEFF; } :root { --font-primary: "cycls-primary", var(--font-display); }</style>`);   // as an agent's server sets it
import { ToastProvider } from "../src/lib/toast";
import { applyTheme, markScrolling } from "../src/lib/utils";
import { setLang } from "../src/lib/i18n";
import { useChat } from "../src/hooks/use-chat";
import { useFiles } from "../src/hooks/use-files";
import { SharedView } from "../src/components/shared-view";
import { Chat } from "../src/components/chat";
import { account as billed, setup } from "./billing";
import namaaLogo from "./namaa.svg";
import haseefLogo from "./haseef.svg";

const q = new URLSearchParams(location.search);
const ar = q.get("lang") !== "en";
setLang(ar ? "ar" : "en");
applyTheme();
markScrolling();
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
// Files made in chats, each naming the chat it came from (a file's page opens it; a chat lists its own)
const me = { id: "u_me", name: say("محمد", "Mohammed"), you: true };
const madeIn = (id: string, title: string, h: number) => ({ by: me, at: ago(h), agent: "Super", action: "created", chat: { id, title } });
const CONTRACT = say("عقد التوريد - النسخة الثانية.md", "Supply contract v2.md");
const BOARD = say("ملخص اجتماع مجلس الإدارة.md", "Board meeting summary.md");
const SALES = say("مبيعات الربع الثالث.csv", "Q3 sales.csv");
entries.push(
  { name: CONTRACT, type: "file", size: 6120, modified: ago(0.5), edited: madeIn("c4", say("مراجعة عقد التوريد", "Supply contract review"), 0.5) },
  { name: BOARD, type: "file", size: 3410, modified: ago(30), edited: madeIn("c5", say("ملخص اجتماع مجلس الإدارة", "Board meeting summary"), 30) },
  { name: SALES, type: "file", size: 2210, modified: ago(2), edited: madeIn("c2", say("تحليل مبيعات الربع الثالث", "Q3 sales analysis"), 2) },
);
const DOCS: Record<string, string> = {
  [CONTRACT]: say("# اتفاقية توريد\n\nالنسخة الثانية\n\n## 1. النطاق\n\nيورّد الطرف الثاني المواد المذكورة في الملحق (أ) وفق المواصفات المعتمدة.\n\n## 2. شروط السداد\n\nيُسدَّد المبلغ خلال **60 يومًا** من تاريخ استلام الفاتورة.\n\n## 3. التسليم\n\nيتم التسليم إلى مستودعات الطرف الأول في الرياض خلال 14 يومًا من أمر الشراء.\n\n## 4. غرامة التأخير\n\nنصف بالمئة من قيمة الدفعة عن كل يوم تأخير، بحد أقصى 10٪.",
    "# Supply Agreement\n\nVersion 2\n\n## 1. Scope\n\nThe supplier delivers the goods in Annex A to the approved specification.\n\n## 2. Payment terms\n\nThe amount is paid within **60 days** of receiving the invoice.\n\n## 3. Delivery\n\nTo the buyer's Riyadh warehouses within 14 days of each purchase order.\n\n## 4. Late payment\n\nHalf a percent of the instalment for each day late, up to 10%."),
  [BOARD]: say("# ملخص اجتماع مجلس الإدارة\n\n- اعتماد ميزانية 2027\n- توسعة فرع جدة في الربع الثاني\n- مراجعة عقود التوريد قبل نهاية يناير", "# Board meeting summary\n\n- 2027 budget approved\n- Jeddah branch expands in Q2\n- Supply contracts reviewed before the end of January"),
  [SALES]: say("المنطقة,الربع الثاني,الربع الثالث\nالرياض,4.2,4.9\nجدة,3.1,3.4\nالدمام,2.0,2.3", "Region,Q2,Q3\nRiyadh,4.2,4.9\nJeddah,3.1,3.4\nDammam,2.0,2.3"),
};

// The workspace's apps (apps/<slug>/app.json and index.html), as an app the agent built is kept
// an app's icon is a file beside it (icon.svg), as a ready-made app's is
const LINE = (d: string, bg: string) => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><rect width="48" height="48" rx="12" fill="${bg}"/><g transform="translate(12 12)" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></g></svg>`;
const APPS = [
  { slug: "project-board", name: "Project board", name_ar: "لوحة المشاريع", icon: LINE("M4 5h4v14H4zM10 5h4v9h-4zM16 5h4v6h-4z", "#0a0a0a"),
    description: "Tasks by stage", description_ar: "المهام حسب المرحلة",
    cols: [[say("للعمل", "To do"), [say("تصميم الحملة", "Campaign design"), say("عرض المستثمرين", "Investor deck")]], [say("قيد التنفيذ", "Doing"), [say("مراجعة عقد التوريد", "Supply contract review")]], [say("تم", "Done"), [say("ميزانية 2027", "2027 budget"), say("ترجمة الدليل", "Guide translation")]]] },
  { slug: "sales-dashboard", name: "Sales dashboard", name_ar: "لوحة المبيعات", icon: LINE("M4 20V10M10 20V4M16 20v-7M22 20H2", "#3171F6"),
    description: "Sales by region", description_ar: "المبيعات حسب المنطقة",
    cols: [[say("الرياض", "Riyadh"), ["4.9M"]], [say("جدة", "Jeddah"), ["3.4M"]], [say("الدمام", "Dammam"), ["2.3M"]]] },
  { slug: "tender-board", name: "Tender board", name_ar: "لوحة المنافسات", icon: LINE("M6 3h9l4 4v14H6zM14 3v5h5M9 13h7M9 17h5", "#EF8733"),
    description: "Tenders and deadlines", description_ar: "المنافسات ومواعيدها",
    cols: [[say("مفتوحة", "Open"), [say("توريد أجهزة حاسب", "Laptops supply"), say("صيانة المباني", "Building upkeep")]], [say("مقدَّمة", "Submitted"), [say("خدمات النقل", "Transport services")]], [say("مُرساة", "Awarded"), [say("أثاث مكتبي", "Office furniture")]]] },
] as const;
const appHtml = (a: (typeof APPS)[number] | (typeof MORE)[number]) => `<!doctype html><html dir="${ar ? "rtl" : "ltr"}"><head><meta charset="utf-8"><style>
body{margin:0;font-family:"IBM Plex Sans Arabic",system-ui,sans-serif;background:#fafafa;color:#0a0a0a}
h1{font-size:20px;margin:0}header{padding:22px 26px 6px}p{margin:4px 0 0;color:#737373;font-size:13px}
main{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;padding:18px 26px}
section{background:#fff;border:1px solid #e5e5e5;border-radius:14px;padding:14px}h2{font-size:13px;margin:0 0 10px;color:#525252}
div.c{border:1px solid #ececec;border-radius:10px;padding:10px 12px;margin-bottom:8px;font-size:14px;background:#fff}div.big{font-size:28px;font-weight:700}
</style></head><body><header><h1>${ar ? a.name_ar : a.name}</h1><p>${ar ? a.description_ar : a.description}</p></header><main>${
  a.cols.map(([h, xs]) => `<section><h2>${h}</h2>${(xs as readonly string[]).map((x) => `<div class="c${/M$/.test(x) ? " big" : ""}">${x}</div>`).join("")}</section>`).join("")}</main></body></html>`;

// The gallery's ready-made apps (Web.apps): the three above, installed (none with ?apps=none), and four more to install
const MORE = [
  { slug: "expense-tracker", name: "Expense tracker", name_ar: "متتبع المصروفات", icon: LINE("M3 7h18v12H3zM16 13h2M6 7l2-3h8l2 3", "#16a34a"),
    description: "Daily spending and each month's total", description_ar: "المصروفات اليومية ومجموع كل شهر",
    cols: [[say("هذا الشهر", "This month"), ["18.4K"]], [say("الأكبر", "Largest"), [say("الإيجار", "Rent"), say("الرواتب", "Salaries")]], [say("الأخيرة", "Latest"), [say("قرطاسية", "Stationery")]]] },
  { slug: "client-log", name: "Client log", name_ar: "سجل العملاء", icon: LINE("M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM2 21a7 7 0 0 1 14 0M17 3a4 4 0 0 1 0 8M22 21a7 7 0 0 0-4-6.3", "#8b5cf6"),
    description: "Contacts and when you last spoke", description_ar: "بيانات العملاء وآخر تواصل معهم",
    cols: [[say("نشط", "Active"), [say("شركة النخبة", "Northwind"), say("مؤسسة الأفق", "Horizon")]], [say("بانتظار الرد", "Waiting"), [say("مجموعة الريادة", "Acme Group")]], [say("جديد", "New"), [say("دار التقنية", "Tech House")]]] },
  { slug: "leave-requests", name: "Leave requests", name_ar: "طلبات الإجازة", icon: LINE("M4 5h16v15H4zM4 10h16M9 3v4M15 3v4", "#0ea5e9"),
    description: "Who is away, and who approves", description_ar: "من في إجازة، ومن يعتمدها",
    cols: [[say("بانتظار الاعتماد", "Pending"), [say("سارة · 3 أيام", "Sara · 3 days")]], [say("معتمدة", "Approved"), [say("خالد · أسبوع", "Khalid · a week")]], [say("هذا الشهر", "This month"), ["4"]]] },
  { slug: "price-quotes", name: "Price quotes", name_ar: "عروض الأسعار", icon: LINE("M6 3h9l4 4v14H6zM9 12h6M9 16h6M9 8h3", "#e11d48"),
    description: "Quotes for clients, totalled with VAT", description_ar: "عروض أسعار للعملاء بإجماليها مع الضريبة",
    cols: [[say("مسودة", "Draft"), [say("أثاث مكتبي", "Office furniture")]], [say("مُرسلة", "Sent"), [say("صيانة سنوية", "Yearly upkeep")]], [say("مقبولة", "Accepted"), ["62K"]]] },
] as const;
const OFFERED = [...APPS, ...MORE];
const CATEGORY: Record<string, [string, string]> = { "project-board": ["Projects", "المشاريع"], "sales-dashboard": ["Sales", "المبيعات"], "tender-board": ["Tenders", "المنافسات"],
  "expense-tracker": ["Finance", "المالية"], "client-log": ["Sales", "المبيعات"], "leave-requests": ["People", "الموارد البشرية"], "price-quotes": ["Sales", "المبيعات"] };
const installed = new Set<string>(q.get("apps") === "none" ? [] : APPS.map((a) => a.slug));
// A picture of the app as a page: its title, then its three columns of cards in its colour
const shot = (c: string) => `data:image/svg+xml;utf8,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 200"><rect width="320" height="200" rx="8" fill="#fff"/><rect x="18" y="18" width="90" height="10" rx="5" fill="#0a0a0a"/><rect x="18" y="34" width="140" height="6" rx="3" fill="#d4d4d4"/>${
  [0, 1, 2].map((i) => `<rect x="${18 + i * 98}" y="56" width="88" height="126" rx="8" fill="#f5f5f5"/><rect x="${26 + i * 98}" y="66" width="40" height="6" rx="3" fill="${c}"/>${
    [0, 1, 2].slice(0, 3 - i).map((j) => `<rect x="${26 + i * 98}" y="${82 + j * 30}" width="72" height="22" rx="5" fill="#fff" stroke="#e5e5e5"/>`).join("")}`).join("")}</svg>`)}`;
const catalog = () => ({ admin: true, apps: OFFERED.map((a) => ({
  slug: a.slug, title: { en: a.name, ar: a.name_ar },   // its icon as the gallery's are: the lines alone, drawn in the text's colour
  icon: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${a.icon.match(/ d="([^"]+)"/)![1]}"/></svg>`, description: { en: a.description, ar: a.description_ar },
  category: { en: CATEGORY[a.slug][0], ar: CATEGORY[a.slug][1] }, picture: shot(a.icon.match(/fill="(#[0-9a-fA-F]+)"/)![1]),
  featured: a.slug === "expense-tracker", state: installed.has(a.slug) ? "installed" : "available" })) });

// Routines: each person's, a run a chat of its own
const ROUTINES = [
  { id: "r1", name: say("تقرير المبيعات الأسبوعي", "Weekly sales report"), prompt: say("لخّص مبيعات الأسبوع من ملف المبيعات وأرسل أبرز ثلاث ملاحظات", "Summarise the week's sales and send the top three notes"),
    when: { every: "days", days: ["sun"], time: "09:00", tz: "Asia/Riyadh" }, on: true, next: ago(-60),
    runs: [{ at: ago(108), chat: "c12", ok: true, said: say("ارتفعت المبيعات 12٪", "Sales up 12%") }, { at: ago(276), chat: "c2", ok: true }] },
  { id: "r2", name: say("متابعة المنافسات الجديدة", "New tenders watch"), prompt: say("ابحث عن منافسات اعتماد الجديدة في مجال التقنية", "Find new Etimad tenders in technology"),
    when: { every: "day", time: "07:30", tz: "Asia/Riyadh" }, on: true, next: ago(-14), runs: [{ at: ago(10), chat: "c9", ok: true }] },
  { id: "r3", name: say("تذكير بتجديد العقود", "Contract renewals reminder"), prompt: say("ذكّرني بالعقود التي تنتهي خلال 30 يومًا", "Remind me of contracts ending within 30 days"),
    when: { every: "month", day: 1, time: "10:00", tz: "Asia/Riyadh" }, on: false, next: null, runs: [] },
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
// Files written here (a note made in Files, its edits): kept in memory, a new one under the next free name, as the server does
const written: Record<string, Blob | string> = {};
const binned: Record<string, (typeof entries)[number]> = {};
const freeName = (name: string) => {
  const taken = (n: string) => n in written || entries.some((e) => e.name === n);
  const dot = name.lastIndexOf("."), base = dot > 0 ? name.slice(0, dot) : name, ext = dot > 0 ? name.slice(dot) : "";
  let n = 1, out = name;
  while (taken(out)) out = `${base}-${++n}${ext}`;
  return out;
};
const addEntry = (name: string, size: number) => {
  if (!entries.some((e) => e.name === name))
    entries.unshift({ name, type: "file", size, modified: new Date().toISOString(), edited: { by: me, at: new Date().toISOString(), action: "created" } } as never);
};
// A one-page PDF, so a PDF opens as one (its words in Helvetica: Latin only)
const PDF = (() => {
  const text = "BT /F1 26 Tf 72 742 Td (Launch plan) Tj ET BT /F1 12 Tf 72 712 Td (Q1 2027: goals, timeline and budget) Tj ET";
  const objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
    `<< /Length ${text.length} >>\nstream\n${text}\nendstream`, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"];
  let out = "%PDF-1.4\n";
  const at = objs.map((o, i) => { const n = out.length; out += `${i + 1} 0 obj\n${o}\nendobj\n`; return n; });
  const xref = out.length;
  return out + `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n${at.map((n) => `${String(n).padStart(10, "0")} 00000 n \n`).join("")}`
    + `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF`;
})();
// ?shared=chat|file: the page a share link opens, for someone outside (a chat with the files it made, or one file)
const sharer = { author_name: say("محمد العقيل", "Mohammed Alogayyil"), author_org_name: say("شركة الريادة", "Acme Inc"), shared_at: ago(20) };
const SHARES = {
  file: { type: "file", path: q.get("path") ?? CONTRACT, url: "", ...sharer },
  chat: { type: "chat", id: "c4", title: say("مراجعة عقد التوريد", "Supply contract review"), ...sharer, messages: [
    { role: "user", content: say("راجع عقد التوريد واكتب لي نسخة ثانية بشروط سداد أفضل", "Review the supply contract and write a second version with better payment terms") },
    { role: "assistant", content: "", parts: [
      { type: "step", id: "s1", tool_name: "Reading", step: say("عقد التوريد.pdf", "Supply contract.pdf"), ok: true },
      { type: "text", text: say("رفعتُ مهلة السداد إلى **60 يومًا** وأضفت حدًا أقصى لغرامة التأخير. هذه النسخة الثانية:", "I raised the payment window to **60 days** and capped the late fee. Here is version two:") },
      { type: "step", id: "s2", tool_name: "Canvas", step: CONTRACT, ok: true }] },
    { role: "user", content: say("وأضف جدول المبيعات حسب المنطقة", "And add the sales by region") },
    { role: "assistant", content: "", parts: [
      { type: "text", text: say("هذه مبيعات الربعين الثاني والثالث لكل منطقة:", "Here are Q2 and Q3 sales for each region:") },
      { type: "step", id: "s3", tool_name: "Canvas", step: SALES, ok: true }] }] },
};
const real = window.fetch.bind(window);
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(input instanceof Request ? input.url : String(input), location.href);
  const p = url.pathname, method = init?.method ?? "GET";
  if (url.origin === location.origin && p.startsWith("/preview.html/")) {   // ?shared=: what a share link's page asks its server
    const rest = decodeURIComponent(p.slice(14));
    if (rest === "data") return json(SHARES[q.get("shared") === "file" ? "file" : "chat"]);
    const f = rest.replace(/^file\//, "");
    return DOCS[f] ? new Response(DOCS[f]) : /\.pdf$/i.test(f) ? new Response(PDF, { headers: { "Content-Type": "application/pdf" } }) : new Response("", { status: 404 });
  }
  if (url.protocol === "blob:" || url.origin !== location.origin || /^\/(@|node_modules|src|preview|__)/.test(p)) return real(input, init);
  await new Promise((r) => setTimeout(r, 40));   // a network's round trip: the page renders its loading states, as it does live
  if (p === "/examples") return real(input, init);   // through the preview server, to the live agent's
  if (p === "/chats") return json(chats.filter((c) => teamWs || !c.team));
  const own = p.match(/^\/chats\/([^/]+)\/files$/)?.[1];   // a chat's own files
  if (own) return json(entries.filter((e) => e.edited?.chat?.id === own).map((e) => ({ ...e.edited, path: e.name })));
  if (p === "/routines") return json(method === "GET" ? ROUTINES : {});
  const fpath = decodeURIComponent(p);
  if (p === "/files" && url.searchParams.get("path") === "apps") return json(OFFERED.filter((a) => installed.has(a.slug)).map((a) => ({ name: a.slug, type: "directory", size: 0, modified: ago(10) })));
  if (p === "/apps/catalog") return json(catalog());
  const peek = p.match(/^\/apps\/catalog\/([^/]+)\/preview$/)?.[1];
  if (peek) return new Response(appHtml(OFFERED.find((a) => a.slug === peek)!), { headers: { "Content-Type": "text/html" } });
  if (p === "/apps/look") return json({ look: method === "PUT" ? JSON.parse(String(init?.body ?? "null")) : null });
  if (p === "/apps/install" && method === "POST") {
    const a = OFFERED.find((x) => x.slug === JSON.parse(String(init?.body ?? "{}")).slug)!;
    installed.add(a.slug);
    return json({ app: { name: a.name, name_ar: a.name_ar, icon: "icon.svg", description: a.description, description_ar: a.description_ar } });
  }
  const appFile = fpath.match(/^\/files\/apps\/([^/]+)\/(app\.json|index\.html|icon\.svg)$/);
  if (appFile) {
    const a = OFFERED.find((x) => x.slug === appFile[1]);
    if (!a) return new Response("", { status: 404 });
    if (appFile[2] === "icon.svg") return new Response(a.icon, { headers: { "Content-Type": "image/svg+xml" } });
    return appFile[2] === "app.json" ? json({ name: a.name, name_ar: a.name_ar, icon: "icon.svg", description: a.description, description_ar: a.description_ar })
      : new Response(appHtml(a), { headers: { "Content-Type": "text/html" } });
  }
  const wpath = fpath.startsWith("/files/") ? fpath.slice(7) : null;
  if (wpath && method === "PUT") {
    const name = url.searchParams.has("dedupe") ? freeName(wpath) : wpath;
    const body = init?.body instanceof Blob ? init.body : String(init?.body ?? "");
    written[name] = body;
    addEntry(name, typeof body === "string" ? body.length : body.size);
    return json({ path: name, version: String(Date.now()) });
  }
  if (wpath && method === "PATCH") {   // a rename or a move: its row and its words follow it (out of the top folder: gone from it)
    const to = String(JSON.parse(String(init?.body ?? "{}")).to), i = entries.findIndex((e) => e.name === wpath);
    if (i >= 0) { if (to.includes("/")) entries.splice(i, 1); else entries[i] = { ...entries[i], name: to }; }
    if (wpath in written) { written[to] = written[wpath]; delete written[wpath]; }
    if (DOCS[wpath]) DOCS[to] = DOCS[wpath];
    return json({});
  }
  if (wpath && method === "DELETE") {   // to the trash, its Undo bringing it back
    const i = entries.findIndex((e) => e.name === wpath), id = `t${Date.now()}`;
    if (i >= 0) binned[id] = entries.splice(i, 1)[0];
    return json({ trash_id: id, kind: "file" });
  }
  if (binned[p.split("/")[2]] && p.endsWith("/restore")) {
    const e = binned[p.split("/")[2]]; delete binned[p.split("/")[2]]; entries.unshift(e);
    return json({ ok: true, path: e.name });
  }
  if (wpath && wpath in written) return new Response(written[wpath]);
  if (wpath && /\.pdf$/i.test(wpath)) return new Response(PDF, { headers: { "Content-Type": "application/pdf" } });
  if (p === "/design/new" && method === "POST") {   // a blank design, opened in the stub editor beside this page
    const name = freeName(`${say("بدون عنوان", "Untitled")}.fig`);
    written[name] = "";
    addEntry(name, 0);
    return json({ path: name, name, size: [1080, 1080] });
  }
  const doc = DOCS[fpath.replace(/^\/files\//, "")];
  if (doc) return new Response(doc);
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
  if (p === "/files" && url.searchParams.get("recursive")) return json(entries.map((e) => ({ ...e, path: e.name })));   // every file, for the recent ones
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
    onListTrash: f.listTrash, onRestoreTrash: f.restoreTrash, onPurgeTrash: f.purgeTrash, onEmptyTrash: f.emptyTrash, org: null, onShareFile: async () => `${location.origin}/s/preview`,
  };
  const account = {
    user: { id: "u_me", name: people[0].name, email: "you@example.com" }, ...billed, org: null,
    onSignOut() {}, onManageAccount() {}, onCreateOrg() {}, onManageOrg() {}, onSwitchOrg,
    activeOrg: org ? { ...ORGS.find((o) => o.id === org)!, role: "org:admin" } : undefined, orgs: ORGS,
    workspaces: org && q.get("ws") !== "off" ? { active: ws ? general : null, items: [general], canCreate: true, isOrgAdmin: true, orgMembers: people, orgMembersComplete: true,
      onSwitch, onCreate: async () => general, onUpdate: async () => general, onDelete: async () => {}, fetchMembers: async () => [],
      onSetMember: async () => {}, onRemoveMember: async () => {} } : undefined,
  };
  return <Chat chat={chat} onShare={async () => `${location.origin}/s/preview`} files={files as never} account={account as never} config={{ name: "super", examples_enabled: true, apps_catalog: true, design_editor_url: "/preview/design-stub", pass_metadata: { en: { name: "Super" }, ar: { name: "سوبر" } }, plans: setup, routines: [
    { name: "Morning brief", name_ar: "موجز الصباح", prompt: "Every morning at 8, summarise my unread email", prompt_ar: "كل صباح الساعة 8، لخّص بريدي غير المقروء" },
    { name: "Weekly report", name_ar: "التقرير الأسبوعي", prompt: "Every Sunday, write the week's sales report", prompt_ar: "كل أحد، اكتب تقرير مبيعات الأسبوع" }] } as never} view={`u_me:${ws}`} />;
}

function Preview() {
  if (q.has("shared")) return <SharedView agent={say("سوبر", "Super")} signedIn={false} onSignIn={() => {}} />;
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
