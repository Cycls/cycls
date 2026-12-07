import { describe, it, expect, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { DelegateCard } from "../src/components/parts/delegate-card";
import { setLang } from "../src/lib/i18n";
import type { Part } from "../src/hooks/use-chat";

// Another agent consulted: its logo and name, the question under it, and its answer behind the chevron.
const face = { agent: "namaa", names: { en: "Namaa", ar: "نماء" }, icon: "data:image/svg+xml;base64,PHN2Zy8+", task: "Aramco's dividend?" };
const step = (more: Partial<Part> = {}, d = {}): Part => ({ type: "step", id: "c1", tool_name: "Namaa", delegate: { ...face, ...d }, ...more });

describe("DelegateCard", () => {
  afterEach(() => { cleanup(); setLang("en"); });

  it("asks with the agent's face, then opens into its answer", () => {
    const { container, rerender } = render(<DelegateCard p={step()} live />);
    expect(screen.getByTestId("delegate").dataset.state).toBe("running");
    expect(screen.getByRole("button").textContent).toContain("Consulting Namaa");
    expect(container.querySelector("img")?.getAttribute("src")).toBe(face.icon);
    expect(container.querySelector(".logo-shimmer")).not.toBeNull();
    rerender(<DelegateCard p={step({ ok: true }, { ms: 18_400, report: "Aramco yields **6.2%**." })} />);
    expect(screen.getByRole("button").textContent).toContain("Consulted Namaa");
    expect(screen.getByText("18s")).toBeTruthy();
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByText("6.2%").tagName).toBe("STRONG");
  });

  it("holds a blank tile until the model has named the agent", () => {
    const { container } = render(<DelegateCard p={{ type: "step", id: "c1", delegate: { agent: "" } }} live />);
    expect(screen.getByRole("button").textContent).toContain("Consulting …");
    expect(container.querySelector("img")).toBeNull();
  });

  it("says when it failed or was stopped, in the reader's language", () => {
    setLang("ar");
    render(<DelegateCard p={step({ ok: false })} />);
    expect(screen.getByRole("button").textContent).toContain("تعذّرت استشارة نماء");
    expect(screen.getByTestId("delegate").getAttribute("dir")).toBe("rtl");
    cleanup(); setLang("en");
    render(<DelegateCard p={step()} />);
    expect(screen.getByTestId("delegate").dataset.state).toBe("stopped");
    expect((screen.getByRole("button") as HTMLButtonElement).disabled).toBe(true);
  });
});
