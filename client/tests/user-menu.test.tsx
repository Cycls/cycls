import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { UserMenu } from "../src/components/user-menu";

// The avatar's menu: someone in no organization is offered Cycls for teams; someone in one has the card on top as the
// switch between their own account and each organization's, with who they are there.

const sara = { name: "Sara", email: "sara@example.com" };
const ORGS = [{ id: "o1", name: "Acme", imageUrl: "" }, { id: "o2", name: "Northwind", imageUrl: "" }];

afterEach(cleanup);

describe("the avatar's menu", () => {
  it("in no organization, offers Cycls for teams, which asks sales, and no organization row", () => {
    const sales = vi.fn();
    render(<UserMenu user={sara} look="row" orgs={[]} onSwitchOrg={() => {}} onCreateOrg={sales} />);
    fireEvent.click(screen.getByRole("button", { name: "Profile" }));
    expect(screen.queryByText("Organization")).toBeNull();
    expect(screen.queryByRole("button", { expanded: false, name: /Sara/ })).toBeNull();   // the card is no switch
    fireEvent.click(screen.getByRole("button", { name: "Cycls for teams" }));
    expect(sales).toHaveBeenCalled();
  });

  it("in an organization, the card names it and who they are there, and opens the accounts, a tick on the one in use", () => {
    const to = vi.fn();
    render(<UserMenu user={sara} look="row" orgs={ORGS} activeOrg={{ ...ORGS[0], role: "org:admin" }} onSwitchOrg={to}
                     onCreateOrg={() => {}} plan={{ name: "Team", paid: true }} onOpenPlans={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Profile" }));
    expect(screen.queryByText("Cycls for teams")).toBeNull();
    expect(screen.getByRole("button", { name: /Plans\s*Team/ })).toBeTruthy();   // the plan moves to its row
    const card = screen.getByRole("button", { expanded: false, name: /Acme\s*Sara · Admin/ });
    fireEvent.click(card);
    expect(card.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getAllByRole("button", { current: true }).map((b) => b.textContent?.slice(1))).toEqual(["Acme"]);   // after its mark
    fireEvent.click(screen.getByRole("button", { name: "Personal" }));
    expect(to).toHaveBeenCalledWith(null);
  });
});
