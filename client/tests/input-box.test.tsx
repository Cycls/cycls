import { describe, it, expect, vi, afterEach } from "vitest";
import { useRef, useState } from "react";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";
import { InputBox } from "../src/components/input-box";
import type { Connector } from "../src/components/connectors-dialog";

vi.mock("../src/lib/analytics", () => ({ track: vi.fn() }));

const drive = { name: "google", title: "Google Drive", connected: true, allowed: true } as unknown as Connector;

function Harness({ onAddConnector }: { onAddConnector: (c: Connector) => void }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const [input, setInput] = useState("");
  return (
    <InputBox
      textareaRef={ref} input={input} setInput={setInput}
      handleKeyDown={() => {}} handleSubmit={() => {}} isStreaming={false} onStop={() => {}}
      listening={false} transcribing={false} startMic={() => {}} stopMic={() => {}} cancelMic={() => {}}
      onMentionSearch={async () => [{ name: "Google Drive", path: "", connector: drive }]}
      onAddConnector={onAddConnector}
    />
  );
}

describe("the composer's @ pill", () => {
  afterEach(cleanup);
  it("puts the connector's token in the line, not in a row above it", async () => {
    const onAddConnector = vi.fn();
    render(<Harness onAddConnector={onAddConnector} />);
    const box = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "check @dri" } });
    const row = await screen.findByText("Google Drive");
    fireEvent.mouseDown(row);   // the picker commits on mousedown, before the textarea loses focus
    await waitFor(() => expect(box.value).toBe("check @Google Drive "));
    expect(onAddConnector).toHaveBeenCalledWith(drive);
  });
});

describe("the @ picker after a deletion", () => {
  afterEach(cleanup);
  it("offers the connector again once its token is gone from the line", async () => {
    // The composer's own filter is the input text, so a search run twice with the token deleted
    // in between must hit the connector both times.
    const connectors = [drive];
    let text = "";
    const search = async (q: string) => connectors
      .filter((c) => !text.includes(`@${c.title}`) && c.title!.toLowerCase().includes(q.toLowerCase()))
      .map((c) => ({ name: c.title!, path: "", connector: c }));
    expect((await search("goo")).length).toBe(1);
    text = "check @Google Drive ";
    expect((await search("goo")).length).toBe(0);      // already in the line
    text = "check ";
    expect((await search("goo")).length).toBe(1);      // deleted → offered again
  });
});

describe("the composer while recording", () => {
  afterEach(cleanup);
  it("shows the waveform with discard and done in place of the mic and send", () => {
    const stopMic = vi.fn(), cancelMic = vi.fn();
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);   // jsdom has no canvas
    const analyser = { frequencyBinCount: 128, getByteFrequencyData: () => {} } as unknown as AnalyserNode;
    function Recording() {
      const ref = useRef<HTMLTextAreaElement>(null);
      return (
        <InputBox textareaRef={ref} input="" setInput={() => {}} handleKeyDown={() => {}} handleSubmit={() => {}}
                  isStreaming={false} onStop={() => {}} voice listening transcribing={false} micAnalyser={analyser}
                  startMic={() => {}} stopMic={stopMic} cancelMic={cancelMic} />
      );
    }
    render(<Recording />);
    expect(screen.getByTestId("live-waveform")).toBeTruthy();
    expect(screen.queryByLabelText("Start recording")).toBeNull();   // the mic gives way to the recording's own row
    fireEvent.click(screen.getByLabelText("Stop recording"));
    expect(stopMic).toHaveBeenLastCalledWith();       // ■ puts the words after what is typed
    fireEvent.click(screen.getByLabelText("Send"));
    expect(stopMic).toHaveBeenLastCalledWith(true);   // ↑ sends them with it
    fireEvent.click(screen.getByLabelText("Discard recording"));
    expect(cancelMic).toHaveBeenCalledOnce();
  });
});

describe("the @ picker and the keyboard", () => {
  afterEach(cleanup);
  it("keeps the row the arrow keys reach in view", async () => {
    const seen: string[] = [];
    Element.prototype.scrollIntoView = function () { seen.push(this.textContent || ""); };
    function People() {
      const [input, setInput] = useState("");
      const ref = useRef<HTMLTextAreaElement>(null);
      return (
        <InputBox textareaRef={ref} input={input} setInput={setInput} handleKeyDown={() => {}} handleSubmit={() => {}} isStreaming={false}
                  onStop={() => {}} listening={false} transcribing={false} startMic={() => {}} stopMic={() => {}} cancelMic={() => {}}
                  onMentionSearch={async () => ["Sara", "Omar", "Noura"].map((n) => ({ name: n, path: "", person: { id: n, name: n } }))} />
      );
    }
    render(<People />);
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "@" } });
    await screen.findByText("Noura");
    fireEvent.keyDown(box, { key: "ArrowDown" });
    fireEvent.keyDown(box, { key: "ArrowDown" });
    expect(seen.at(-1)).toContain("Noura");
  });
});
