import { render, screen, fireEvent } from "@testing-library/react";
import { test, expect, vi } from "vitest";
import { Files } from "../src/components/files";

// The side panel stays mounted while hidden (inert), so it opens again as it was left. What it holds stays, a selection
// too, but the keys that act on a selection wait for the panel to be seen: Backspace in the chat deletes no file.

test("a hidden panel keeps its selection, and Delete leaves it alone until the panel is back", async () => {
  const entries = [{ name: "notes.md", type: "file", size: 5, modified: "2026-11-02T00:00:00Z" }];
  const props = { entries, path: "", loading: false, onNavigate: vi.fn(), onReload: vi.fn(), onUpload: vi.fn(), onMkdir: vi.fn(),
                  onRename: vi.fn(), onDelete: vi.fn(async () => {}), onOpenFile: vi.fn(async () => ""), onOpenInCanvas: vi.fn() };
  const { rerender } = render(<div><Files {...(props as never)} /></div>);
  fireEvent.click(screen.getByTitle("notes.md"), { metaKey: true });
  rerender(<div inert><Files {...(props as never)} /></div>);
  fireEvent.keyDown(window, { key: "Backspace" });
  expect(props.onDelete).not.toHaveBeenCalled();
  rerender(<div><Files {...(props as never)} /></div>);
  fireEvent.keyDown(window, { key: "Backspace" });
  await vi.waitFor(() => expect(props.onDelete).toHaveBeenCalledWith("notes.md"));
});
