import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { test, expect, vi, afterEach } from "vitest";
import { Files } from "../src/components/files";

// Files as the phone app has it: one bar with the filters, sort, refresh and the rest, no search of its own (the app's
// searches everything); each row its name with when it changed and its size under it; in a folder, back and home.

afterEach(cleanup);

const entries = [
  { name: "reports", type: "directory", size: 0, modified: "2026-11-01T00:00:00Z" },
  { name: "b.md", type: "file", size: 2048, modified: "2026-11-02T00:00:00Z" },
  { name: "a.md", type: "file", size: 10, modified: "2026-11-03T00:00:00Z" },
];
const base = { entries, path: "", loading: false, onNavigate: vi.fn(), onReload: vi.fn(), onUpload: vi.fn(), onMkdir: vi.fn(),
               onRename: vi.fn(), onDelete: vi.fn(), onOpenFile: vi.fn(async () => ""), onOpenInCanvas: vi.fn() };

test("a row says when it changed and its size under its name, and Sort by orders them; there is no search of its own", () => {
  render(<Files {...(base as never)} />);
  expect(screen.queryByRole("button", { name: "Modified" })).toBeNull();
  expect(screen.queryByPlaceholderText("Search files…")).toBeNull();
  const row = (name: string) => screen.getByTitle(name).closest("[draggable]") as HTMLElement;
  expect(row("b.md").textContent).toMatch(/ · 2\.0 KB/);
  expect(row("reports").textContent).not.toMatch(/KB|—/);   // a folder has no size
  const order = () => screen.getAllByTitle(/^(reports|a\.md|b\.md)$/).map((e) => e.getAttribute("title"));
  expect(order()).toEqual(["reports", "a.md", "b.md"]);           // folders first, then by name
  fireEvent.click(screen.getByRole("button", { name: "Sort by" }));
  fireEvent.click(screen.getByRole("menuitemradio", { name: /Size/ }));   // the largest first
  expect(order()).toEqual(["reports", "b.md", "a.md"]);
});

test("in a folder, back goes to the folder it is in and home to the top of Files", () => {
  const onNavigate = vi.fn();
  render(<Files {...(base as never)} path="projects/launch" onNavigate={onNavigate} />);
  expect(screen.getByText("launch")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "projects" }));
  expect(onNavigate).toHaveBeenLastCalledWith("projects");
  fireEvent.click(screen.getByRole("button", { name: "Files" }));
  expect(onNavigate).toHaveBeenLastCalledWith("");
});

test("Recent shows the workspace's files last changed, each with its folder, and All brings the folder back", async () => {
  const recentFiles = vi.fn(async () => [{ name: "plan.md", path: "projects/launch/plan.md", size: 10, modified: "2026-11-30T00:00:00Z" }]);
  render(<Files {...(base as never)} recentFiles={recentFiles} />);
  fireEvent.click(screen.getByRole("button", { name: "Recent" }));
  expect(await screen.findByText("projects/launch")).toBeTruthy();
  expect(recentFiles).toHaveBeenCalledWith(50);
  expect(screen.queryByTitle("reports")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "All" }));
  expect(screen.getByTitle("reports")).toBeTruthy();
});
