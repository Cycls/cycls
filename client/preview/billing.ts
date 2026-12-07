// What billing knows in the preview, by ?plan=: ios (the default: Apple bills them, so billing has only the free plan),
// pro (paid on the web), free.
const q = new URLSearchParams(location.search);
export const kind = q.get("plan") === "free" ? "free" : q.get("plan") === "pro" ? "pro" : "ios";

const usd = (amount: number) => ({ amount, amountFormatted: (amount / 100).toFixed(2), currency: "USD", currencySymbol: "$" });
export const PLANS = [
  { id: "p_pro", slug: "pro", name: "Pro", description: "For professionals who use AI daily.", publiclyVisible: true, hasBaseFee: true,
    fee: usd(2000), annualFee: usd(20400), annualMonthlyFee: usd(1700), freeTrialEnabled: false,
    features: [{ id: "f1", slug: "memory", name: "Memory" }] },
  { id: "p_max", slug: "max", name: "Max", description: "For power users who need more.", publiclyVisible: true, hasBaseFee: true,
    fee: usd(10000), annualFee: usd(102000), annualMonthlyFee: usd(8500), freeTrialEnabled: false,
    features: [{ id: "f2", slug: "priority_support", name: "Priority support" }] },
];
export const setup = {
  pay: ["apple_pay", "google_pay", "visa", "mastercard"], currency: ["SAR", 3.75], agents: true,
  words: { pro: { ar: { name: "برو" } }, max: { ar: { name: "ماكس" } }, memory: { ar: { name: "الذاكرة" } }, priority_support: { ar: { name: "دعم أولوية" } } },
};

const day = (n: number) => new Date(Date.now() + n * 864e5);
export const subscription = kind === "pro"
  ? { subscriptionItems: [{ id: "si_pro", plan: { id: "p_pro", name: "Pro", hasBaseFee: true }, status: "active", amount: usd(2000),
                            planPeriod: "month", periodEnd: day(20), createdAt: day(-40) }],
      nextPayment: { amount: usd(2000), date: day(20) } }
  : { subscriptionItems: [{ id: "si_free", plan: { id: "p_free", name: "Free", hasBaseFee: false }, status: "active", amount: usd(0),
                            planPeriod: "month", createdAt: day(-90) }] };

// The account as App builds it for each
export const account = kind === "ios" ? { plan: { name: "Max (iOS)", paid: true }, apple: "live", freePlan: false }
  : kind === "pro" ? { plan: { name: "Pro", paid: true }, freePlan: false }
  : { plan: { name: "Free", paid: false }, freePlan: true };
