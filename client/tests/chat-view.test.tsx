import { render, screen, act, cleanup, waitFor, fireEvent, within } from "@testing-library/react";
import { test, expect, afterEach, vi } from "vitest";
import { useChat, type ChatApi } from "../src/hooks/use-chat";
import { Chat } from "../src/components/chat";
import { ToastProvider } from "../src/lib/toast";

// The chat view, rendered whole. A long chat opens on its newest page: it shows before its pictures arrive, and reaching
// the top reads the page before. A team workspace's people sit at the top of every chat on a computer, and who is
// typing shows as faces and dots. Search reaches every workspace, and a workspace switch shows what was there at once.

afterEach(() => { cleanup(); vi.unstubAllGlobals(); window.history.replaceState({}, "", "/"); sessionStorage.clear(); });
const browser = (desktop = false) => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: desktop && q.includes("min-width"), addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  URL.revokeObjectURL = () => {};
  Element.prototype.scrollIntoView = () => {};
};

test("a chat opened again still reads its older messages at the top, and shows before its pictures", async () => {
  const watched: [Element, IntersectionObserverCallback][] = [];
  vi.stubGlobal("IntersectionObserver", class {
    constructor(private cb: IntersectionObserverCallback) {}
    observe(el: Element) { watched.push([el, this.cb]); }
    disconnect() {}
  });
  browser();
  const asked: string[] = [];
  const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  global.fetch = vi.fn(async (url: string) => {
    asked.push(String(url));
    if (String(url).includes("/files/")) return new Promise<Response>(() => {});   // a picture still on its way
    if (String(url).includes("before=")) return json({ messages: [{ role: "user", content: "the first one" }], start: 0 });
    if (!String(url).includes("/chats/c1")) return json([]);
    return json({ title: "General", start: 40, next: 60, run: null, messages: [
      { role: "user", content: "the newest", attachments: [{ name: "a.png", type: "image/png", url: "", size: 1, path: "attachments/a.png" }] }] });
  }) as unknown as typeof fetch;
  let chat!: ChatApi;
  const Harness = () => { chat = useChat(""); return <Chat chat={chat} />; };
  render(<Harness />);

  act(() => { void chat.loadChat("c1"); });
  await screen.findByText("the newest");
  act(() => { void chat.loadChat("c1"); });
  await waitFor(() => expect(chat.chatLoading).toBe(false));
  const [top, seen] = watched.filter(([el]) => el.isConnected).at(-1)!;
  act(() => seen([{ isIntersecting: true, target: top } as IntersectionObserverEntry], {} as IntersectionObserver));
  await screen.findByText("the first one");
  expect(asked.some((u) => u.includes("before=40"))).toBe(true);
});

test("a team workspace's people head its menu, folded to their faces, you first; who is typing shows as faces and dots", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  global.fetch = vi.fn(async (url: string) => new Response(JSON.stringify(!String(url).includes("/chats/team-1") ? [] :
    { title: "Launch", next: 1, run: null, messages: [{ role: "user", content: "hi", id: "m00001", by: { id: "u_sara", name: "Sara" } }],
      live: { typing: [{ id: "u_sara", name: "Sara" }] } }), { headers: { "Content-Type": "application/json" } })) as unknown as typeof fetch;
  const general = { id: "t-shared", name: "General", type: "team" as const, role: "admin", builtin: "general" };
  const workspaces = { active: general, items: [general], canCreate: false, isOrgAdmin: true,
    orgMembers: [{ id: "u_me", name: "Mohammed" }, { id: "u_sara", name: "Sara" }], fetchMembers: async () => [] };
  let chat!: ChatApi;
  const Harness = () => { chat = useChat(""); return <Chat chat={chat} config={{ name: "super" } as never}
    account={{ user: { id: "u_me" }, workspaces } as never} />; };
  render(<Harness />);
  expect(screen.queryByText("Members")).toBeNull();   // not in the top bar
  act(() => { void chat.loadChat("team-1"); });
  expect((await screen.findByRole("status")).getAttribute("title")).toBe("Sara is typing…");

  fireEvent.click(screen.getByRole("button", { name: "Workspaces" }));
  const people = screen.getByText("Members").closest("button")!;
  expect(people.getAttribute("aria-expanded")).toBe("false");
  expect(within(people).getByText("2")).toBeTruthy();   // how many, folded
  fireEvent.click(people);
  const list = within(screen.getByText("Manage people").parentElement!);   // the button is an admin's
  expect(list.getAllByText(/^(super|Mohammed|Sara)$/).map((e) => e.textContent)).toEqual(["Mohammed", "Sara"]);   // people only
  expect(list.getByText("Everyone in the organization")).toBeTruthy();
});

test("a chat brought from Claude is like any other in the list; opened, a line at its top says where it was held", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  sessionStorage.setItem("cycls_panel", "1");
  sessionStorage.setItem("cycls_panel_tab", "chats");
  global.fetch = vi.fn(async (url: string) => new Response(JSON.stringify(
    String(url).includes("/chats/claude-1") ? { title: "Trip to Abha", next: 1, run: null, messages: [{ role: "user", content: "hi", id: "m00001" }] }
    : String(url).includes("/chats") ? [{ id: "claude-1", title: "Trip to Abha", source: "claude", updatedAt: "2026-05-01T09:00:00Z" }] : []),
    { headers: { "Content-Type": "application/json" } })) as unknown as typeof fetch;
  let chat!: ChatApi;
  const Harness = () => { chat = useChat(""); return <Chat chat={chat} view="held" account={{ user: { id: "u_me" } } as never} />; };
  render(<Harness />);
  expect(await screen.findByText("Trip to Abha")).toBeTruthy();
  expect(screen.queryByText(/Claude/)).toBeNull();
  act(() => { void chat.loadChat("claude-1"); });
  expect(await screen.findByText("This chat was held in Claude")).toBeTruthy();
});

test("bringing chats over is offered where the list is empty, and in Settings; never in More", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  sessionStorage.setItem("cycls_panel", "1");
  sessionStorage.setItem("cycls_panel_tab", "chats");
  let list: unknown[] = [];
  global.fetch = vi.fn(async (url: string) => new Response(JSON.stringify(/\/chats(\?|$)/.test(String(url)) ? list
    : String(url).includes("/import-chats") ? { files: [], moved: {}, remembered: [] } : []),
    { headers: { "Content-Type": "application/json" } })) as unknown as typeof fetch;
  const Harness = ({ on, view }: { on: boolean; view: string }) => <Chat key={view} view={view} chat={useChat("")} config={{ name: "super", import_chats: on } as never}
    account={{ user: { id: "u_me" } } as never} />;
  const { rerender } = render(<Harness on view="import:none" />);
  fireEvent.click(await screen.findByRole("button", { name: "Bring your chats" }));
  expect(await screen.findByRole("dialog", { name: "Import chats" })).toBeTruthy();
  rerender(<Harness on={false} view="import:off" />);   // an agent that doesn't have it
  await screen.findByText("No chats yet");
  expect(screen.queryByText("Bring your chats")).toBeNull();
  list = [{ id: "c1", title: "Launch plan", updatedAt: "2026-11-20T10:00:00Z" }];
  rerender(<Harness on view="import:some" />);
  await screen.findByText("Launch plan");
  expect(screen.queryByText("Bring your chats")).toBeNull();
  fireEvent.click(screen.getAllByRole("button", { name: "More" })[0]);
  expect(await screen.findByText("Shared links")).toBeTruthy();
  expect(screen.queryByText("Import chats")).toBeNull();
});

const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });

test("search reaches every workspace you're in: a hit from another says where it lives, and opens there as it loads", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  global.fetch = vi.fn(async () => json([])) as unknown as typeof fetch;
  const research = { id: "t-research", name: "Research", icon: "🔬", type: "team" as const, role: "editor" };
  const found = { workspaces: [{ id: "u-u_me", name: "Personal" }, research], chats: [], apps: [],
    files: [{ name: "plan.md", path: "docs/plan.md", ws: "t-research" }] };
  const switched: (string | null)[] = [];
  const files = { entries: [], path: "", onNavigate() {}, readFile: async () => "# Plan", onOpenFile: async () => "", searchFiles: async () => [] };
  const Harness = ({ at }: { at: typeof research | null }) => <Chat key={at?.id} view={`search:${at?.id}`} chat={useChat("")} files={files as never}
    account={{ user: { id: "u_me" }, workspaces: { active: at, items: [research], canCreate: false, isOrgAdmin: false, orgMembers: [],
      fetchMembers: async () => [], onSwitch: (id: string | null) => switched.push(id), search: async () => found } } as never} />;
  const { rerender } = render(<Harness at={null} />);
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  fireEvent.change(screen.getByPlaceholderText("Search chats, files and apps…"), { target: { value: "plan" } });
  expect(await screen.findByText("docs")).toBeTruthy();   // Research / docs, under its name
  fireEvent.click(screen.getByText("Research"));
  expect(switched).toEqual(["t-research"]);
  expect(window.location.search).toBe("?file=docs%2Fplan.md");
  rerender(<Harness at={research} />);   // App remounts Chat on the workspace switched to
  expect((await screen.findAllByText("plan")).length).toBeGreaterThan(0);   // its canvas tab, named without ".md"
  expect(window.location.search).toBe("");
});

test("back in a workspace, its chats show at once while the fresh list loads, the panel still open", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  sessionStorage.setItem("cycls_panel", "1");
  sessionStorage.setItem("cycls_panel_tab", "chats");
  let listed: Promise<Response> = Promise.resolve(json([{ id: "c1", title: "Launch plan", updatedAt: "2026-11-20T10:00:00Z" }]));
  global.fetch = vi.fn(async (url: string) => (String(url).includes("/chats") ? (await listed).clone() : json([]))) as unknown as typeof fetch;
  const Harness = ({ view }: { view: string }) => <Chat key={view} view={view} chat={useChat("")} account={{ user: { id: "u_me" } } as never} />;
  const { rerender } = render(<Harness view="back:a" />);
  await screen.findByText("Launch plan");
  listed = Promise.resolve(json([{ id: "c2", title: "Hiring", updatedAt: "2026-11-21T10:00:00Z" }]));
  rerender(<Harness view="back:b" />);
  await screen.findByText("Hiring");
  listed = new Promise(() => {});   // the fresh list never comes
  rerender(<Harness view="back:a" />);
  expect(screen.getByText("Launch plan")).toBeTruthy();
  expect(screen.queryByText("Hiring")).toBeNull();
});

test("in a team workspace, a routine starts as a chat with the agent, even after a team chat", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  localStorage.setItem("cycls_panel", "1");
  const sent: Record<string, unknown>[] = [];
  global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (/\/chat(\?|$)/.test(String(url))) { sent.push(JSON.parse(String(init?.body))); return new Promise<Response>(() => {}); }
    return json(String(url).includes("/chats/team-1") ? { title: "Launch", next: 1, run: null, messages: [{ role: "user", content: "hi", id: "m1", by: { id: "u_sara", name: "Sara" } }] } : []);
  }) as unknown as typeof fetch;
  const general = { id: "t-shared", name: "General", type: "team" as const, role: "admin", builtin: "general" };
  const workspaces = { active: general, items: [general], canCreate: false, isOrgAdmin: true, orgMembers: [{ id: "u_me", name: "Mohammed" }], fetchMembers: async () => [] };
  let chat!: ChatApi;
  const files = { entries: [], path: "", onNavigate() {}, readFile: async () => "", onOpenFile: async () => "" };   // the canvas the Routines page opens in
  const Harness = () => { chat = useChat(""); return <Chat chat={chat} config={{ name: "super", routines: [] } as never} files={files as never}
    account={{ user: { id: "u_me" }, workspaces } as never} />; };
  render(<Harness />);
  act(() => { void chat.loadChat("team-1"); });
  await screen.findByText("hi");
  fireEvent.click(await screen.findByRole("button", { name: "Routines" }));   // the panel's place: its page in the canvas
  fireEvent.click(await screen.findByText("New routine"));
  const box = await screen.findByPlaceholderText("Describe a routine…");
  fireEvent.change(box, { target: { value: "Every morning, the news on AI" } });
  fireEvent.keyDown(box, { key: "Enter" });
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]).not.toHaveProperty("team");
  expect(sent[0]).not.toHaveProperty("post");
});

test("a chat begun here is listed at once, its title shimmering while it works, and read again as its run ends", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  let open!: () => void, ended = false;
  const gate = new Promise<void>((r) => { open = r; });
  global.fetch = vi.fn(async (url: string) => {
    const u = String(url);
    if (/\/chat(\?|$)/.test(u)) {
      const chunks = ['data: {"type":"chat_id","chat_id":"new1"}\n\n', 'data: {"type":"text","text":"On it"}\n\n'];
      let i = 0;
      return { ok: true, body: { getReader: () => ({ read: async () => {
        if (i < chunks.length) return { done: false, value: new TextEncoder().encode(chunks[i++]) };
        if (i++ === chunks.length) { await gate; ended = true; return { done: false, value: new TextEncoder().encode("data: [DONE]\n\n") }; }
        return { done: true, value: undefined };
      } }) } } as unknown as Response;
    }
    if (/\/chats(\?|$)/.test(u)) return json(ended ? [{ id: "new1", title: "Launch plan", updatedAt: "2026-12-01T00:00:00Z", run: null }] : []);
    return json([]);
  }) as unknown as typeof fetch;
  let chat!: ChatApi;
  const Harness = () => { chat = useChat(""); return <Chat chat={chat} config={{ name: "super" } as never} account={{ user: { id: "u_me" } } as never} />; };
  render(<Harness />);
  await act(async () => { void chat.send("Plan the launch of our new product"); await new Promise((r) => setTimeout(r, 20)); });
  const working = () => document.querySelector('[aria-busy="true"] bdi')?.textContent;
  await waitFor(() => expect(working()).toBe("Plan the launch of our new product"));   // listed as it starts, in its own words
  expect(document.querySelector('[aria-busy="true"]')?.className).toContain("text-shimmer");
  await act(async () => { open(); await new Promise((r) => setTimeout(r, 30)); });
  await waitFor(() => expect(screen.getAllByText("Launch plan")).toHaveLength(2));   // its run over: named, in the list and the top bar, no longer shimmering
  expect(working()).toBeUndefined();
});

test("the open chat is named in the top bar, after its workspace: a click renames it there, its chevron opens its menu", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  const puts: [string, unknown][] = [];
  global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (init?.method === "PUT") { puts.push([u, JSON.parse(String(init.body))]); return json({}); }
    if (/\/chats\/c1(\?|$)/.test(u)) return json({ title: "Launch plan", start: 0, next: 2, run: null,
      messages: [{ role: "user", content: "Plan the launch" }, { role: "assistant", content: "", parts: [{ type: "text", text: "A first draft" }] }] });
    if (/\/chats(\?|$)/.test(u)) return json([{ id: "c1", title: "Launch plan", updatedAt: "2026-12-01T00:00:00Z" }]);
    return json([]);
  }) as unknown as typeof fetch;
  let chat!: ChatApi;
  const Harness = () => { chat = useChat(""); return <Chat chat={chat} view="title" onShare={async () => "https://x/s/1"} config={{ name: "super" } as never} account={{ user: { id: "u_me" } } as never} />; };
  render(<Harness />);
  await act(async () => { await chat.loadChat("c1"); });
  const name = await screen.findByRole("button", { name: "Launch plan" });   // read from the list, which the folded panel never loaded
  expect(screen.getByRole("button", { name: "Share" })).toBeTruthy();   // Share beside it, and in its menu
  fireEvent.click(within(name.parentElement!).getByRole("button", { name: "More" }));
  const menu = ["Add to favorites", "Share", "Rename", "Delete"];
  expect(menu.every((m) => screen.getAllByRole("button").some((b) => b.textContent === m))).toBe(true);
  fireEvent.keyDown(window, { key: "Escape" });
  fireEvent.click(name);   // a click on the name renames it, as on claude.ai
  const input = screen.getByDisplayValue("Launch plan");
  fireEvent.change(input, { target: { value: "Launch day" } });
  fireEvent.submit(input.closest("form")!);
  await waitFor(() => expect(puts).toContainEqual([expect.stringMatching(/\/chats\/c1$/), { title: "Launch day" }]));
  expect(await screen.findByRole("button", { name: "Launch day" })).toBeTruthy();
});

test("starred chats lead the panel's list, a star before their titles, and a row's menu stars another", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  const starred: [string, unknown][] = [];
  global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "PUT") { starred.push([String(url), JSON.parse(String(init.body)).favoritedAt]); return json({}); }
    return json(/\/chats(\?|$)/.test(String(url)) ? [
      { id: "a", title: "Hiring", updatedAt: "2026-12-02T00:00:00Z" },
      { id: "b", title: "Launch plan", updatedAt: "2026-12-01T00:00:00Z", favoritedAt: "2026-12-01T00:00:00Z" },
    ] : []);
  }) as unknown as typeof fetch;
  const Harness = () => <Chat chat={useChat("")} config={{ name: "super" } as never} account={{ user: { id: "u_me" } } as never} />;
  render(<Harness />);
  await screen.findByText("Hiring");
  const titles = () => [...document.querySelectorAll("bdi")].map((b) => b.textContent).filter((x) => x === "Hiring" || x === "Launch plan");
  expect(titles()).toEqual(["Launch plan", "Hiring"]);   // starred first, though older
  const row = (title: string) => screen.getByText(title).closest(".group") as HTMLElement;
  expect(row("Launch plan").querySelector("[data-star]")).toBeTruthy();
  expect(row("Hiring").querySelector("[data-star]")).toBeNull();
  expect(screen.queryByRole("button", { name: "Add to favorites" })).toBeNull();   // no star to click on a row: its menu has it
  fireEvent.click(within(row("Hiring")).getByRole("button", { name: "More" }));
  fireEvent.click(screen.getByText("Add to favorites"));
  await waitFor(() => expect(titles()).toEqual(["Hiring", "Launch plan"]));   // both starred: newest first
  expect(starred).toHaveLength(1);
  expect(starred[0][0]).toContain("/chats/a");
  expect(starred[0][1]).toBeTruthy();
});

test("Recent's filter keeps the unread alone or groups by date, remembered, and a dot says what waits", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  localStorage.removeItem("cycls_recents");
  const day = (n: number) => new Date(Date.now() - n * 864e5).toISOString();
  global.fetch = vi.fn(async (url: string) => json(/\/chats(\?|$)/.test(String(url)) ? [
    { id: "a", title: "Hiring", updatedAt: day(0), unread: true },
    { id: "b", title: "Launch plan", updatedAt: day(1), waiting: true },
    { id: "c", title: "Budget", updatedAt: day(40) },
  ] : [])) as unknown as typeof fetch;
  const Harness = () => <Chat chat={useChat("")} config={{ name: "super" } as never} account={{ user: { id: "u_me" } } as never} />;
  render(<Harness />);
  await screen.findByText("Hiring");
  expect(screen.getByRole("img", { name: "Unread" })).toBeTruthy();
  expect(screen.getByRole("img", { name: "Waiting for you" })).toBeTruthy();
  const choose = (option: string) => { fireEvent.click(screen.getByRole("button", { name: "Filter" })); fireEvent.click(screen.getByRole("menuitemradio", { name: option })); };
  choose("Unread");   // what waits on you stays
  expect(screen.queryByText("Budget")).toBeNull();
  expect(screen.getByText("Launch plan")).toBeTruthy();
  choose("All");
  choose("Date");
  expect(screen.getByText("Today")).toBeTruthy();
  expect(screen.getByText("Yesterday")).toBeTruthy();
  expect(screen.getByText("Budget")).toBeTruthy();
  expect(JSON.parse(localStorage.getItem("cycls_recents")!)).toEqual({ unread: false, byDate: true });
  fireEvent.click(screen.getByRole("button", { name: "Filter" }));   // each choice in sight under its name, the one made ticked
  expect(screen.getByText("Show")).toBeTruthy();
  expect(screen.getByRole("menuitemradio", { name: "All" }).getAttribute("aria-checked")).toBe("true");
  expect(screen.getByRole("menuitemradio", { name: "Date" }).getAttribute("aria-checked")).toBe("true");
  expect(screen.getByRole("menuitemradio", { name: "None" }).getAttribute("aria-checked")).toBe("false");
  localStorage.removeItem("cycls_recents");
});

test("Favorites and Recent are sections of their own, each folded by its heading, remembered", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  localStorage.removeItem("cycls_shut");
  global.fetch = vi.fn(async (url: string) => json(/\/chats(\?|$)/.test(String(url)) ? [
    { id: "a", title: "Hiring", updatedAt: "2026-12-02T00:00:00Z" },
    { id: "b", title: "Launch plan", updatedAt: "2026-12-01T00:00:00Z", favoritedAt: "2026-12-01T00:00:00Z" },
  ] : [])) as unknown as typeof fetch;
  const Harness = () => <Chat chat={useChat("")} config={{ name: "super" } as never} account={{ user: { id: "u_me" } } as never} />;
  const { unmount } = render(<Harness />);
  const favorites = await screen.findByRole("button", { name: "Favorites" }), recent = screen.getByRole("button", { name: "Recent" });
  expect(favorites.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(favorites);   // folded: its chats go, Recent's stay
  expect(favorites.getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByText("Launch plan")).toBeNull();
  expect(screen.getByText("Hiring")).toBeTruthy();
  fireEvent.click(recent);
  expect(screen.queryByText("Hiring")).toBeNull();
  expect(JSON.parse(localStorage.getItem("cycls_shut")!)).toEqual(["favorites", "recent"]);
  unmount();
  render(<Harness />);   // as it was left
  expect((await screen.findByRole("button", { name: "Favorites" })).getAttribute("aria-expanded")).toBe("false");
  expect(screen.getByRole("button", { name: "Recent" }).getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByText("Hiring")).toBeNull();
  localStorage.removeItem("cycls_shut");
});

test("folded, the panel is its toggle alone, which brings it over the page while the pointer rests on it; a click keeps it, and one that folds it waits for the pointer to leave", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  localStorage.setItem("cycls_panel", "0");
  global.fetch = vi.fn(async (url: string) => json(/\/chats(\?|$)/.test(String(url)) ? [{ id: "a", title: "Hiring", updatedAt: "2026-12-02T00:00:00Z" }] : [])) as unknown as typeof fetch;
  const Harness = () => <Chat chat={useChat("")} config={{ name: "super" } as never} account={{ user: { id: "u_me" } } as never} />;
  render(<Harness />);
  const panel = screen.getByText("Recent").closest(".inset-y-2") as HTMLElement;
  const toggle = () => screen.getAllByRole("button", { name: "Expand", hidden: true }).at(-1)!.parentElement!;   // the corner's, after the panel's own
  const shut = () => panel.hasAttribute("inert");
  expect(shut()).toBe(true);
  expect(screen.queryByRole("button", { name: "New chat" })).toBeNull();   // no strip of places: the toggle alone
  fireEvent.mouseEnter(toggle());
  await waitFor(() => expect(shut()).toBe(false));   // over the page…
  await screen.findByText("Hiring");                 // …its chats read as it comes
  expect(localStorage.getItem("cycls_panel")).toBe("0");
  fireEvent.mouseLeave(panel);
  await waitFor(() => expect(shut()).toBe(true));    // the pointer gone, so is the peek
  fireEvent.mouseEnter(toggle());
  await waitFor(() => expect(shut()).toBe(false));
  fireEvent.click(await within(panel).findByRole("button", { name: "Expand" }));   // kept
  expect(localStorage.getItem("cycls_panel")).toBe("1");
  fireEvent.mouseLeave(panel);
  await new Promise((r) => setTimeout(r, 300));
  expect(shut()).toBe(false);
  fireEvent.click(await within(panel).findByRole("button", { name: "Collapse" }));   // folded under the pointer…
  fireEvent.mouseEnter(toggle());
  await new Promise((r) => setTimeout(r, 200));
  expect(shut()).toBe(true);                         // …it waits for the pointer to leave first
  fireEvent.mouseLeave(toggle());
  fireEvent.mouseEnter(toggle());
  await waitFor(() => expect(shut()).toBe(false));
  localStorage.removeItem("cycls_panel");
});

test("the canvas put away keeps its tabs, the top bar brings it back, and Escape puts it away leaving the panel open", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  localStorage.setItem("cycls_panel", "1");
  window.history.replaceState({}, "", "/?file=notes.md");
  global.fetch = vi.fn(async () => json([])) as unknown as typeof fetch;
  const files = { entries: [], path: "", onNavigate() {}, readFile: async () => "# Notes", onOpenFile: async () => "" };
  const Harness = () => <Chat view="canvas" chat={useChat("")} config={{ name: "super", routines: [] } as never} files={files as never} account={{ user: { id: "u_me" } } as never} />;
  render(<Harness />);
  const tab = () => screen.queryByRole("tab", { name: /notes/ });   // the canvas's tabs are there only while it shows
  const reopen = () => screen.queryByRole("button", { name: "Reopen" });
  await waitFor(() => expect(tab()).toBeTruthy());
  expect(reopen()).toBeNull();
  fireEvent.click(within(tab()!.closest("[role=tablist]")!.parentElement!).getByRole("button", { name: "Collapse" }));
  await waitFor(() => expect(tab()).toBeNull());
  fireEvent.click(await screen.findByRole("button", { name: "Reopen" }));   // waiting in the top bar
  await waitFor(() => expect(tab()).toBeTruthy());   // back as it was
  expect(reopen()).toBeNull();
  fireEvent.keyDown(window, { key: "Escape" });
  await waitFor(() => expect(tab()).toBeNull());
  expect(reopen()).toBeTruthy();
  expect(localStorage.getItem("cycls_panel")).toBe("1");   // the panel left open
  localStorage.removeItem("cycls_panel");
});

test("the open chat's reply is said read for every device, and a run begun in it answers the card it waited on", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  const posts: [string, unknown][] = [];
  global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (init?.method === "POST") posts.push([u, init.body ? JSON.parse(String(init.body)) : null]);
    if (/\/chat(\?|$)/.test(u)) {   // the answer's run, still going
      let first = true;
      return { ok: true, body: { getReader: () => ({ read: async () => {
        if (!first) return new Promise(() => {});
        first = false;
        return { done: false, value: new TextEncoder().encode('data: {"type":"chat_id","chat_id":"b"}\n\n') };
      } }) } } as unknown as Response;
    }
    if (u.endsWith("/read")) return new Response(null, { status: 204 });
    if (/\/chats\/b(\?|$)/.test(u)) return json({ title: "Launch plan", start: 0, next: 2, run: null, messages: [
      { role: "user", content: "Send the deck to the board" }, { role: "assistant", content: "Shall I send it?", parts: [{ type: "text", text: "Shall I send it?" }] }] });
    return json(/\/chats(\?|$)/.test(u) ? [
      { id: "a", title: "Hiring", updatedAt: "2026-12-02T00:00:00Z", unread: true },
      { id: "b", title: "Launch plan", updatedAt: "2026-12-01T00:00:00Z", unread: true, waiting: true },
    ] : []);
  }) as unknown as typeof fetch;
  let chat!: ChatApi;
  const Harness = () => { chat = useChat(""); return <Chat chat={chat} config={{ name: "super" } as never} account={{ user: { id: "u_me" } } as never} />; };
  render(<Harness />);
  await screen.findByText("Hiring");
  act(() => { void chat.loadChat("b"); });
  await screen.findByText("Shall I send it?");
  await waitFor(() => expect(posts.some(([u]) => u.endsWith("/chats/b/read"))).toBe(true));
  expect(screen.getByRole("img", { name: "Waiting for you" })).toBeTruthy();
  await act(async () => { void chat.send("Yes, send it"); await new Promise((r) => setTimeout(r, 20)); });
  expect(screen.queryByRole("img", { name: "Waiting for you" })).toBeNull();
  expect(screen.getAllByRole("img", { name: "Unread" })).toHaveLength(1);   // Hiring's: the open chat's was read
  expect(posts.find(([u]) => /\/chat(\?|$)/.test(u))?.[1]).toMatchObject({ marks_read: true });
});

test("a chat's link to a file deleted since opens no canvas but says so, and Restore brings the file back and opens it", async () => {
  browser(true);
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
  const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  global.fetch = vi.fn(async (url: string) => json(String(url).includes("/chats/c1") ? { title: "Plan", start: 0, next: 2, run: null, messages: [
    { role: "user", content: "the plan" }, { role: "assistant", content: "", parts: [{ type: "text", text: "Here's [the old draft](gone.md)." }] }] } : [])) as unknown as typeof fetch;
  const row = { id: "t1", path: "gone.md", kind: "file", by: "user", deleted_at: "2026-12-01T00:00:00Z" };
  let back = false;
  const files = { entries: [], path: "", onNavigate() {}, onReload() {}, onListTrash: async () => [], readFile: async () => "# Back", onOpenFile: async () => "",
                  checkFile: vi.fn(async () => (back ? { exists: true } : { exists: false, trash: row })),
                  onRestoreTrash: vi.fn(async () => { back = true; return "gone.md"; }) };
  let chat!: ChatApi;
  const Harness = () => { chat = useChat(""); return (
    <ToastProvider><Chat chat={chat} config={{ name: "super", routines: [] } as never} files={files as never} account={{ user: { id: "u_me" } } as never} /></ToastProvider>); };
  render(<Harness />);
  act(() => { void chat.loadChat("c1"); });
  fireEvent.click(await screen.findByText("the old draft"));
  expect(await screen.findByText("This file no longer exists")).toBeTruthy();
  expect(files.checkFile).toHaveBeenCalledWith("gone.md");
  expect(screen.queryByRole("tab", { name: /gone/ })).toBeNull();   // no canvas tab for it
  fireEvent.click(screen.getByRole("button", { name: "Restore" }));
  expect(await screen.findByRole("tab", { name: /gone/ })).toBeTruthy();   // back, and open
  expect(files.onRestoreTrash).toHaveBeenCalledWith("t1", "file", "gone_file");
});
