import { describe, it, expect, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { StepGroup } from "../src/components/parts/step-group";
import { DelegateCall } from "../src/components/parts/delegate-call";
import type { Part } from "../src/hooks/use-chat";

const LOGO = "data:image/svg+xml;base64,PHN2Zy8+";
const call = (delegate: object, extra: object = {}): Part =>
  ({ type: "step", id: "c1", tool_name: "Atlas", step: "Is X legal?", delegate: { agent: "atlas", title: "Atlas", icon: LOGO, ...delegate }, ...extra } as Part);

describe("DelegateCall", () => {
  afterEach(cleanup);
  it("says Consulting while the agent works, with its own name and logo", () => {
    const { container } = render(<DelegateCall p={call({})} live />);
    expect(screen.getByTestId("delegate-call").getAttribute("data-state")).toBe("running");
    expect(screen.getByText("Atlas").tagName).toBe("SPAN");
    expect(screen.getByRole("button").textContent).toContain("Consulting Atlas");
    expect(container.querySelector("img")?.getAttribute("src")).toBe(LOGO);
    expect(container.querySelector(".logo-shimmer")).toBeTruthy();
  });
  it("says Consulted when it finished, with the duration, and stops shimmering", () => {
    const { container } = render(<DelegateCall p={call({ status: "completed", ms: 1840 })} />);
    expect(screen.getByRole("button").textContent).toContain("Consulted Atlas");
    expect(screen.getByTestId("delegate-duration").textContent).toBe("1.8s");
    expect(container.querySelector(".logo-shimmer")).toBeNull();
  });
  it("a failure and a stopped run each say so", () => {
    render(<DelegateCall p={call({ status: "failed", code: "timeout" })} />);
    expect(screen.getByText("Failed")).toBeTruthy();
    expect(screen.getByRole("button").textContent).toContain("Couldn't consult Atlas");
    cleanup();
    render(<DelegateCall p={call({})} />);
    expect(screen.getByRole("button").textContent).toContain("Stopped consulting Atlas");
  });
  it("opens onto the task, the answer, its sources and how long it took; citations are not mixed into the name", () => {
    const sources = [{ title: "Art. 5", url: "https://example.com/law/5", snippet: "" }];
    render(<DelegateCall p={call({ status: "completed", ms: 62000, task: "Is X legal?", response: "Yes, with substantiation." }, { sources })} />);
    expect(screen.queryByText("Task")).toBeNull();
    fireEvent.click(screen.getByText("Atlas"));
    expect(screen.getByText("Task")).toBeTruthy();
    expect(screen.getByText("Is X legal?")).toBeTruthy();
    expect(screen.getByText("Yes, with substantiation.")).toBeTruthy();
    expect(screen.getByText("Sources")).toBeTruthy();
    expect(screen.getByText("Art. 5")).toBeTruthy();
    expect(screen.getByText(/Duration/).textContent).toContain("1m 02s");
  });
  it("an agent with no logo still gets a face", () => {
    const { container } = render(<DelegateCall p={call({ icon: undefined, status: "completed" })} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("svg")).toBeTruthy();
  });
  it("is chosen by the step group for any agent, and not for other tools", () => {
    render(<StepGroup items={[call({ status: "completed", ms: 900 })]} />);
    expect(screen.getByTestId("delegate-call")).toBeTruthy();
    cleanup();
    render(<StepGroup items={[{ type: "step", id: "b", tool_name: "Bash", step: "ls" } as Part]} />);
    expect(screen.queryByTestId("delegate-call")).toBeNull();
  });
});
