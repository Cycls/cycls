import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { ContactSales } from "../src/components/contact-sales";
import { setLang } from "../src/lib/i18n";

// Organizations are set up with the Cycls team: asking for one sends a person to sales, on the website in their language.

describe("contact sales", () => {
  afterEach(() => { cleanup(); setLang("en"); });

  it("goes to the website's sales page in the person's language, and closes as it does", () => {
    const onClose = vi.fn();
    render(<ContactSales onClose={onClose} />);
    const go = screen.getByRole("link", { name: /Contact sales/ });
    expect(go.getAttribute("href")).toBe("https://cycls.com/contact-sales");
    expect(go.getAttribute("target")).toBe("_blank");
    expect(screen.getByRole("link", { name: "sales@cycls.com" }).getAttribute("href")).toBe("mailto:sales@cycls.com");
    fireEvent.click(go);
    expect(onClose).toHaveBeenCalled();
    cleanup();
    setLang("ar");
    render(<ContactSales onClose={onClose} />);
    expect(screen.getByRole("link", { name: /تواصل مع المبيعات/ }).getAttribute("href")).toBe("https://cycls.com/ar/contact-sales");
  });
});
