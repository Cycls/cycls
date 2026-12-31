import { act, render, screen, cleanup, fireEvent, waitFor, within } from "@testing-library/react";
import { test, expect, afterEach, beforeEach, vi } from "vitest";
import { ImportChatsDialog } from "../src/components/import-chats";
import { setLang } from "../src/lib/i18n";

// The window that brings chats from Claude or ChatGPT: the export picked and sent, one button, how far it got, how it
// ended, and the way back. The server's side is tests/agent/import_chats_test.py.

vi.mock("../src/lib/analytics", () => ({ track: vi.fn() }));
beforeEach(() => setLang("en"));
afterEach(() => { cleanup(); vi.useRealTimers(); });

type Answer = unknown[] | (() => Response);
// The server: what waits there and what is here; each POST gives the next of `runs`, a JSON line a step.
function server({ files = [], moved = {}, remembered = [], off = false, runs = [] }: { files?: { name: string; size: number }[]; moved?: Record<string, number>; remembered?: string[]; off?: boolean; runs?: Answer[] } = {}) {
  const calls: { path: string; method: string; json?: unknown }[] = [];
  const api = vi.fn(async (path: string, init: { method?: string; json?: unknown; signal?: AbortSignal } = {}) => {
    const method = init.method ?? "GET";
    calls.push({ path, method, json: init.json });
    if (method === "PUT") files = [...files.filter((f) => f.name !== decodeURIComponent(path.slice(14))), { name: decodeURIComponent(path.slice(14)), size: 5 }];
    if (method === "DELETE" && path !== "/import-chats") files = files.filter((f) => f.name !== decodeURIComponent(path.slice(14)));
    if (method === "DELETE" && path === "/import-chats") { moved = {}; return Response.json({ removed: 2, kept: 1 }); }
    if (path === "/import-chats/memory") return Response.json({ ok: true, off });
    if (method === "POST") {
      const run = runs.shift()!;
      return typeof run === "function" ? run() : new Response(run.map((x) => JSON.stringify(x) + "\n").join(""));
    }
    return Response.json(method === "GET" ? { files, moved, remembered } : { ok: true });
  });
  return { api: api as never, calls };
}

const show = (s: ReturnType<typeof server>, more = {}) => {
  const onDone = vi.fn(), onClose = vi.fn();
  render(<ImportChatsDialog api={s.api} team={false} maxUpload={1} onDone={onDone} onClose={onClose} {...more} />);
  return { onDone, onClose };
};
const pick = (...files: File[]) => fireEvent.change(screen.getByTestId("import-files"), { target: { files } });
const start = () => screen.getByRole("button", { name: "Import" }) as HTMLButtonElement;

test("the files are sent, Import brings them, and it says what happened", async () => {
  const s = server({ runs: [[{ done: 0, of: 0 }, { done: 1, of: 3 }, { result: { of: 3, services: ["claude"], added: 2, already_here: 1, files: 12, skipped: 1, skipped_chats: ["Broken"], missing: ["projects-000.zip"], group_chats: 4 } }]] });
  const { onDone } = show(s);
  expect(start().disabled).toBe(true);
  pick(new File(["x"], "بيانات.zip"), new File(["x"], "b.zip"));
  await waitFor(() => expect(start().disabled).toBe(false));
  expect(s.calls.filter((c) => c.method === "PUT").map((c) => decodeURIComponent(c.path))).toEqual(["/import-chats/بيانات.zip", "/import-chats/b.zip"]);
  fireEvent.click(start());
  const done = await screen.findByRole("status");
  expect(within(done).getByText("3 chats are in your list")).toBeTruthy();
  const said = done.textContent!.replace(/[\u2068\u2069]/g, "");
  for (const line of ["1 of them was already here.", "12 files were saved in Files, under Claude.", "1 chat could not be moved: «Broken»", "not uploaded: projects-000.zip", "Not moved: group chats (4)"]) expect(said).toContain(line);
  expect(s.calls.find((c) => c.method === "POST")!.json).toEqual({ files: true, lang: "en" });
  expect(onDone).toHaveBeenCalled();
});

test("a file that can't be an export is told apart before it is sent", async () => {
  const s = server();
  show(s);
  pick(new File(["x"], "photo.png"), new File([new Uint8Array(2 << 20)], "big.zip"));
  expect(await screen.findByText("Not an export: choose the .zip")).toBeTruthy();
  expect(screen.getByText(/^Larger than 1 MB\./)).toBeTruthy();
  expect(s.calls.some((c) => c.method === "PUT")).toBe(false);
  expect(start().disabled).toBe(true);
});

test("a problem is said in words, with the file still there to take out", async () => {
  const s = server({ files: [{ name: "a.zip", size: 9 }], runs: [[{ problem: { code: "damaged", file: "a.zip" } }]] });
  show(s);
  await screen.findByText("a.zip");
  fireEvent.click(start());
  expect((await screen.findByRole("alert")).textContent).toContain("is damaged or did not finish downloading");
  fireEvent.click(screen.getByRole("button", { name: "Remove" }));
  await waitFor(() => expect(s.calls.at(-1)).toMatchObject({ path: "/import-chats/a.zip", method: "DELETE" }));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a connection that breaks is asked again, and it goes on", async () => {
  const s = server({ files: [{ name: "a.zip", size: 9 }], runs: [[{ done: 80, of: 152 }], () => { throw new Error("network"); }, [{ result: { of: 152, added: 72, already_here: 80 } }]] });
  show(s);
  await screen.findByText("a.zip");
  vi.useFakeTimers();
  fireEvent.click(start());
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  expect(screen.getByText("152 chats are in your list")).toBeTruthy();
  expect(s.calls.filter((c) => c.method === "POST")).toHaveLength(3);
});

test("while it runs, a click beside it leaves it open and × ends it", async () => {
  let signal: AbortSignal | undefined;
  const s = server({ files: [{ name: "a.zip", size: 9 }] });
  const api = ((path: string, init: { method?: string; signal?: AbortSignal } = {}) => {
    if (init.method !== "POST") return (s.api as (p: string, i: object) => Promise<Response>)(path, init);
    signal = init.signal;
    return Promise.resolve(new Response(new ReadableStream({ start: (c) => c.enqueue(new TextEncoder().encode('{"done":80,"of":152}\n')) })));
  }) as never;
  const { onClose } = show({ ...s, api });
  await screen.findByText("a.zip");
  fireEvent.click(start());
  expect(await screen.findByText("80 of 152 chats")).toBeTruthy();
  expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("80");
  fireEvent.keyDown(window, { key: "Escape" });
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalled();
  expect(signal!.aborted).toBe(true);
});

test("in a team workspace the files stay out unless asked for", async () => {
  const s = server({ files: [{ name: "a.zip", size: 9 }], runs: [[{ result: { of: 1, added: 1 } }]] });
  show(s, { team: true });
  await screen.findByText("a.zip");
  expect(screen.getByText(/Everyone in this workspace can open its files/)).toBeTruthy();
  fireEvent.click(start());
  await screen.findByText("1 chat is in your list");
  expect(s.calls.find((c) => c.method === "POST")!.json).toEqual({ files: false, lang: "en" });
});

test("an import is taken back only after it is asked", async () => {
  const s = server({ moved: { claude: 2, chatgpt: 1 } });
  const { onDone } = show(s);
  expect(await screen.findByText(/3 chats from Claude and ChatGPT are here/)).toBeTruthy();
  fireEvent.click(screen.getByText("Undo the import"));
  expect(s.calls.some((c) => c.method === "DELETE")).toBe(false);
  fireEvent.click(screen.getByText("Move to Trash"));
  expect(await screen.findByText(/2 chats were moved to the Trash. 1 stayed, because you went on with it here./)).toBeTruthy();
  expect(onDone).toHaveBeenCalled();
});

test("in Arabic", async () => {
  setLang("ar");
  show(server({ files: [{ name: "a.zip", size: 9 }], runs: [[{ result: { of: 11, services: ["claude"], added: 11, files: 3 } }]] }));
  await screen.findByText("a.zip");
  fireEvent.click(screen.getByRole("button", { name: "ابدأ النقل" }));
  expect(await screen.findByText("أصبحت 11 محادثة في قائمتك")).toBeTruthy();
  expect(screen.getByText("حُفظت 3 ملفات في الملفات، ضمن Claude.")).toBeTruthy();
});

const ended = async (s: ReturnType<typeof server>) => {
  show(s);
  await screen.findByText("a.zip");
  fireEvent.click(start());
  return (await screen.findByRole("status")).textContent!;
};
const A = { files: [{ name: "a.zip", size: 9 }] };

test("the result says how many projects came, and what the export itself left out", async () => {
  const said = await ended(server({ ...A, runs: [[{ result: { of: 1, services: ["claude"], added: 1, projects: 3, sent_gone: 238, sent_text: 48, made_gone: 44, links: 90 } }]] }));
  for (const line of ["3 projects are folders in Files.", "Left out by the export itself:", "238 files you had sent", "48 more files you had sent: only their text came", "44 files made for you", "90 artifacts."]) expect(said).toContain(line);
});

test("what Claude remembered is read, changed and then added by the person", async () => {
  const s = server({ ...A, off: true, runs: [[{ result: { of: 1, services: ["claude"], added: 1, memory: "Lives in Riyadh" } }]] });
  await ended(s);
  const box = screen.getByRole("textbox", { name: "What Claude remembered about you" }) as HTMLTextAreaElement;
  expect(box.value).toBe("Lives in Riyadh");
  expect(s.calls.some((c) => c.path === "/import-chats/memory")).toBe(false);
  const add = screen.getByRole("button", { name: "Add to my memory" }) as HTMLButtonElement;
  fireEvent.change(box, { target: { value: "x".repeat(20_001) } });
  expect(add.disabled).toBe(true);
  expect(screen.getByRole("alert").textContent).toBe("Too long: keep it under 20,000 characters.");
  fireEvent.change(box, { target: { value: " Lives in Jeddah " } });
  fireEvent.click(add);
  expect(await screen.findByText(/Added to your memory\. New chats here know what Claude knew about you\. Memory is off/)).toBeTruthy();
  expect(s.calls.find((c) => c.path === "/import-chats/memory")!.json).toEqual({ service: "claude", text: "Lives in Jeddah" });
});

test("an export without memory leaves a place to paste it", async () => {
  await ended(server({ ...A, remembered: ["chatgpt"], runs: [[{ result: { of: 1, services: ["chatgpt"], added: 1 } }]] }));
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(await screen.findByText(/You added what ChatGPT remembered before/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Paste it here" }));
  expect(screen.getByText(/Ask ChatGPT: “List everything you remember about me.”/).textContent).toContain("It takes the place of what you added from ChatGPT before.");
  expect((screen.getByRole("button", { name: "Add to my memory" }) as HTMLButtonElement).disabled).toBe(true);
});

test("one whose chats are already here adds what Claude remembered without importing again", async () => {
  const s = server({ moved: { claude: 152 } });
  show(s);
  expect(await screen.findByText(/You can add what Claude remembered about you too\./)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Paste it here" }));
  fireEvent.change(screen.getByRole("textbox", { name: "What Claude remembered about you" }), { target: { value: "Lives in Riyadh" } });
  fireEvent.click(screen.getByRole("button", { name: "Add to my memory" }));
  expect(await screen.findByText(/Added to your memory/)).toBeTruthy();
  expect(s.calls.filter((c) => c.method === "POST").map((c) => [c.path, c.json])).toEqual([["/import-chats/memory", { service: "claude", text: "Lives in Riyadh" }]]);
});

test("nothing about memory before any chat is here", async () => {
  show(server({ files: [{ name: "a.zip", size: 9 }] }));
  await screen.findByText("a.zip");
  expect(screen.queryByRole("button", { name: "Paste it here" })).toBeNull();
});
