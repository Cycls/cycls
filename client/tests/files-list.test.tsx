import { render, screen, fireEvent, within, cleanup } from "@testing-library/react";
import { test, expect, vi, afterEach } from "vitest";
import { Files } from "../src/components/files";

// Files as a file manager has it: a header the rows line up under (a folder's size a dash, so every row has the same
// cells), a column clicked to sort, and a search of the whole workspace.

afterEach(cleanup);

const entries = [
  { name: "reports", type: "directory", size: 0, modified: "2026-11-01T00:00:00Z" },
  { name: "b.md", type: "file", size: 2048, modified: "2026-11-02T00:00:00Z" },
  { name: "a.md", type: "file", size: 10, modified: "2026-11-03T00:00:00Z" },
];
const base = { entries, path: "", loading: false, onNavigate: vi.fn(), onReload: vi.fn(), onUpload: vi.fn(), onMkdir: vi.fn(),
               onRename: vi.fn(), onDelete: vi.fn(), onOpenFile: vi.fn(async () => ""), onOpenInCanvas: vi.fn() };

test("every row has the header's cells, a folder's size a dash, and a column sorts when clicked", () => {
  render(<Files {...(base as never)} />);
  for (const h of ["Name ↑", "Modified", "Size"]) expect(screen.getByRole("button", { name: h })).toBeTruthy();
  const row = (name: string) => screen.getByTitle(name).closest("[draggable]") as HTMLElement;
  expect(within(row("reports")).getByText("—")).toBeTruthy();
  expect(within(row("b.md")).getByText("2.0 KB")).toBeTruthy();
  const order = () => screen.getAllByTitle(/^(reports|a\.md|b\.md)$/).map((e) => e.getAttribute("title"));
  expect(order()).toEqual(["reports", "a.md", "b.md"]);           // folders first, then by name
  fireEvent.click(screen.getByRole("button", { name: "Size" }));   // the largest first
  expect(order()).toEqual(["reports", "b.md", "a.md"]);
});

test("the search reads the whole workspace, and a hit says the folder it is in", async () => {
  const searchFiles = vi.fn(async () => [{ name: "عقد أحمد.docx", path: "contracts/2026/عقد أحمد.docx", size: 100, modified: "2026-11-30T00:00:00Z" }]);
  render(<Files {...(base as never)} searchFiles={searchFiles} />);
  fireEvent.change(screen.getByPlaceholderText("Search files…"), { target: { value: "احمد" } });
  expect(await screen.findByText("contracts/2026")).toBeTruthy();
  expect(searchFiles).toHaveBeenCalledWith("احمد", 100);
  expect(screen.queryByTitle("reports")).toBeNull();   // the folder steps aside while searching
  fireEvent.click(screen.getByLabelText("Close"));
  expect(screen.getByTitle("reports")).toBeTruthy();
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
