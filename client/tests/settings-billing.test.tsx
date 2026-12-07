import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { SettingsDialog } from "../src/components/settings-dialog";
import { setLang, t } from "../src/lib/i18n";
import type { AccountInfo } from "../src/components/chat";

// Settings' billing: an iOS subscriber's plan is Apple's, with no checkout, and a plan billing also charges them
// stays, to cancel; Switch plan offers the plans as the plans window does; statuses read in the person's language.

const billing = vi.hoisted(() => ({ items: [] as unknown[] }));
vi.mock("@clerk/react", () => {
  const user = { id: "u1", imageUrl: "", getPaymentMethods: async () => ({ data: [] }) };
  const clerk = { billing: {
    getSubscription: async () => ({ subscriptionItems: billing.items }),
    getStatements: async () => ({ data: [] }),
    getPaymentAttempts: async () => ({ data: [] }),
  } };
  return {
    useUser: () => ({ user }), useClerk: () => clerk, useReverification: (fn: unknown) => fn,
    useOrganization: () => ({ organization: null, membership: null }),
    Show: ({ children }: { children: unknown }) => children,
  };
});
vi.mock("@clerk/react/experimental", () => ({
  usePlans: () => ({ isLoading: false, data: [{ id: "p_pro", slug: "pro", name: "Pro", description: "", publiclyVisible: true, hasBaseFee: true,
                                               fee: { amount: 2000, currency: "USD" }, features: [] }] }),
  useSubscription: () => ({ data: null }),
  CheckoutButton: ({ children }: { children: unknown }) => children,
  SubscriptionDetailsButton: ({ children }: { children: unknown }) => children,
  PaymentElementProvider: ({ children }: { children: unknown }) => children,
  PaymentElement: () => null,
  usePaymentElement: () => ({}),
}));
vi.mock("../src/lib/analytics", () => ({ track: vi.fn() }));

const usd = (amount: number) => ({ amount, amountFormatted: (amount / 100).toFixed(2), currency: "USD", currencySymbol: "$" });
const item = (name: string, amount: number, status = "active") =>
  ({ id: `si_${name}`, plan: { id: `p_${name}`, name, hasBaseFee: amount > 0 }, status, amount: usd(amount), planPeriod: "month", createdAt: new Date() });
const person = (more: Partial<AccountInfo>): AccountInfo => ({
  user: { name: "Sara", email: "sara@example.com" }, orgs: [],
  onSignOut() {}, onManageAccount() {}, onCreateOrg() {}, onManageOrg() {}, onSwitchOrg() {}, ...more,
});
const openBilling = async (account: AccountInfo, plans?: { currency: [string, number] }) => {
  render(<SettingsDialog account={account} plans={plans} onClose={() => {}} />);
  fireEvent.click(screen.getAllByRole("button", { name: t("billing") })[0]);
  await screen.findByText(t("paymentMethods"));   // billing loaded
};
const ios = { plan: { name: "Max (iOS)", paid: true }, apple: "live" as const };

afterEach(() => { cleanup(); setLang("en"); billing.items = []; });

describe("Settings' billing", () => {
  it("for an iOS subscriber is Apple's plan and note, with no checkout, where billing has only its free plan", async () => {
    billing.items = [item("Free", 0)];
    await openBilling(person(ios));
    expect(screen.getByText("Max (iOS)")).toBeTruthy();
    expect(screen.getByText(/managed by Apple/)).toBeTruthy();
    expect(screen.queryByText("$0.00/mo")).toBeNull();
    expect(screen.queryByText("Manage subscription")).toBeNull();
    expect(screen.queryByText("Switch plan")).toBeNull();
  });

  it("keeps a plan billing also charges an iOS subscriber, to cancel, and offers no other", async () => {
    billing.items = [item("Free", 0), item("Pro", 2000)];
    await openBilling(person(ios));
    expect(screen.getByText(/managed by Apple/)).toBeTruthy();
    expect(screen.getByText("Pro")).toBeTruthy();
    expect(screen.getByText("Manage subscription")).toBeTruthy();
    expect(screen.queryByText("Switch plan")).toBeNull();
  });

  it("offers the plans in the deployment's currency, as the plans window does", async () => {
    billing.items = [item("Free", 0)];
    await openBilling(person({ plan: { name: "Free", paid: false } }), { currency: ["SAR", 3.75] });
    fireEvent.click(screen.getByText("Switch plan"));
    // riyals by their sign (a picture), and the word a screen reader says
    expect(screen.getAllByText((_, el) => el?.tagName === "BDI" && el.textContent === "75 riyals" && !!el.querySelector("svg")).length).toBeGreaterThan(0);
  });

  it("reads a plan's status in the person's language", async () => {
    setLang("ar");
    billing.items = [item("Pro", 2000, "past_due")];
    await openBilling(person({ plan: { name: "Pro", paid: true } }));
    expect(screen.getByText("متأخر السداد")).toBeTruthy();
  });
});
