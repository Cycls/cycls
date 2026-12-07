import { Fragment, useEffect, useState, type ReactNode } from "react";
import { Show, useUser } from "@clerk/react";
import { usePlans, useSubscription, CheckoutButton, SubscriptionDetailsButton } from "@clerk/react/experimental";
import { t, tn, getLang } from "../lib/i18n";
import { track } from "../lib/analytics";
import { convertReferral } from "../lib/affiliate";
import { commerceProps } from "../lib/commerce";
import { cn } from "../lib/utils";
import { Icon } from "./icon";
import { CyclsLogo } from "./cycls-logo";
import type { AppConfig, Part } from "../hooks/use-chat";
import applePay from "../assets/pay/apple-pay.svg";
import googlePay from "../assets/pay/google-pay.svg";
import visa from "../assets/pay/visa.svg";
import mastercard from "../assets/pay/mastercard.svg";

type Money = { amount: number; currency: string } | null | undefined;
type Setup = NonNullable<AppConfig["plans"]>;
type Agent = { slug: string; title: string; title_ar?: string; icon_svg?: string };

// An agent's mark as the explore menu has it: its own SVG, a picture, or its first letter.
function Face({ agent }: { agent: Agent }) {
  if (agent.icon_svg?.startsWith("<")) return <span className="block size-full [&>svg]:size-full" dangerouslySetInnerHTML={{ __html: agent.icon_svg }} />;
  if (agent.icon_svg) return <img src={agent.icon_svg} alt="" className="size-full object-cover" />;
  return <span className="text-sm font-medium uppercase text-muted-foreground">{agent.title[0]}</span>;
}

const GLOW = "radial-gradient(closest-side at 32% 50%, rgb(49 113 246 / .35), transparent), radial-gradient(closest-side at 68% 50%, rgb(239 135 51 / .3), transparent)";

// Why one subscription, beside the choice on a computer and above it on a phone: the agents it opens, dealt like a
// hand of cards, the last a place for the ones to come, each named on hover; what that means; and the first three
// things the chosen plan includes. Marks, not names: it holds as agents are added.
function Story({ agents, includes, features }: { agents: Agent[]; includes: string; features: string[] }) {
  const [dealt, setDealt] = useState(false);
  useEffect(() => { const id = requestAnimationFrame(() => setDealt(true)); return () => cancelAnimationFrame(id); }, []);
  const ar = getLang() === "ar";
  const tiles = [...agents.slice(0, 3).map((a) => ({ key: a.slug, name: ((ar && a.title_ar) || a.title).replace(/ـ/g, ""), face: <Face agent={a} /> })),
                 { key: "more", name: t("plansMoreAgents"), face: null }];
  const mid = (tiles.length - 1) / 2, flip = ar ? -1 : 1;
  return (
    <div className="relative flex flex-col items-center gap-2 overflow-hidden border-b border-border bg-secondary/40 px-5 pb-[18px] pt-[22px] text-center lg:w-[300px] lg:shrink-0 lg:justify-center lg:gap-4 lg:border-b-0 lg:border-e lg:px-[30px] lg:pb-14 lg:pt-8">
      <div className="relative isolate flex h-14 items-center lg:h-16">
        <span aria-hidden className="absolute -inset-x-16 -inset-y-2 -z-10" style={{ background: GLOW }} />
        {tiles.map((tile, i) => (
          <span key={tile.key} role="img" aria-label={tile.name}
                className="group relative -ms-1.5 transition-transform duration-500 ease-out first:ms-0 hover:z-10 motion-reduce:transition-none"
                style={{ transitionDelay: `${i * 50}ms`, transform: dealt ? `translateY(${Math.abs(i - mid) * 3}px)` : `translateX(${(mid - i) * 34 * flip}px)` }}>
            <span className={cn("flex size-11 items-center justify-center overflow-hidden rounded-[13px] transition-transform duration-200 group-hover:[transform:translateY(-6px)]! lg:size-[50px] lg:rounded-[15px]",
                                tile.face ? "bg-background shadow-md ring-2 ring-background" : "border-[1.5px] border-dashed border-muted-foreground/40 bg-background text-muted-foreground")}
                  style={{ transform: dealt ? `rotate(${(i - mid) * 7 * flip}deg)` : undefined }}>
              {tile.face ?? <Icon name="plus" className="size-4 lg:size-[18px]" />}
            </span>
            <span aria-hidden className="pointer-events-none absolute left-1/2 top-full z-10 mt-2 -translate-x-1/2 whitespace-nowrap rounded-md bg-foreground px-2 py-0.5 text-[11.5px] font-semibold text-background opacity-0 transition-opacity group-hover:opacity-100">
              {tile.name}
            </span>
          </span>
        ))}
      </div>
      <h2 className="mt-1.5 font-display text-[19px] font-bold leading-snug text-foreground lg:mt-2.5 lg:text-[21px]">{t("plansAllAgents")}</h2>
      <p className="text-[13px] leading-relaxed text-muted-foreground lg:text-[13.5px]">{t("plansEveryAgent")}</p>
      {features.length > 0 && (
        <div className="mt-1 flex flex-wrap items-center justify-center gap-x-3 gap-y-1.5 text-[13px] text-foreground lg:w-[190px] lg:flex-col lg:items-start lg:gap-2 lg:border-t lg:border-border lg:pt-4 lg:text-[13.5px]">
          <span className="text-xs font-semibold text-muted-foreground">{includes}</span>
          {features.map((f) => (
            <span key={f} className="flex items-center gap-1.5 lg:gap-2">
              <Icon name="check" className="size-3 shrink-0 text-emerald-600 dark:text-emerald-400 lg:size-3.5" />
              <span dir="auto">{f}</span>
            </span>
          ))}
        </div>
      )}
      <CyclsLogo className="absolute bottom-[22px] h-[15px] fill-muted-foreground/70 max-lg:hidden" />
    </div>
  );
}

// Each brand's own artwork, unaltered. Apple's and Google's marks carry their frame; a card brand sits in one of
// the same height, so no mark is smaller than another.
const MARKS: Record<string, { src: string; alt: string; framed?: boolean }> = {
  apple_pay: { src: applePay, alt: "Apple Pay", framed: true },
  google_pay: { src: googlePay, alt: "Google Pay", framed: true },
  visa: { src: visa, alt: "Visa" },
  mastercard: { src: mastercard, alt: "Mastercard" },
};

const money = (amount: number, currency: string, whole = false) =>
  new Intl.NumberFormat(getLang() === "ar" ? "ar" : "en-US", {
    style: "currency", currency, currencyDisplay: "narrowSymbol",
    minimumFractionDigits: whole || amount % 1 === 0 ? 0 : 2, maximumFractionDigits: whole ? 0 : 2,
  }).format(amount);
const price = (m: Money) => (m ? money(m.amount / 100, m.currency) : "");
// The riyal's own sign (2025), which fonts don't draw yet: drawn as cycls.com draws it (lucide's saudi-riyal)
const Riyal = () => (
  <svg viewBox="0 0 24 24" className="size-[0.8em] shrink-0 self-center" fill="none" stroke="currentColor" strokeWidth={2}
       strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    <path d="M10 2.977v13.19a2 2 0 01-1.23 1.846L4 19.999M14 4v9.523a1 1 0 001.371.928L19 13M19 18l-5 2M19 8L4 14" />
  </svg>
);
// The same in the deployment's own currency, at its fixed rate, a whole number: the price as its people think of it
// (riyals, for an agent most of whose people are Saudi), riyals by their sign left of the number in either language.
// Checkout still charges the plan's own, said beside it.
const local = (m: Money, setup?: Setup | null): ReactNode => {
  if (!m || !setup?.currency) return "";
  const [code, rate] = setup.currency, n = Math.round((m.amount / 100) * rate);
  return code !== "SAR" ? money(n, code, true) : (
    <bdi dir="ltr" className="inline-flex items-baseline gap-[0.18em] whitespace-nowrap">
      <Riyal />{n.toLocaleString("en-US")}<span className="sr-only"> {t("riyals")}</span>
    </bdi>
  );
};
const shown = (m: Money, setup?: Setup | null) => local(m, setup) || price(m);
const fill = (s: string, price: ReactNode) => { const [a, b] = s.split("{price}"); return <>{a}{price}{b}</>; };
// Isolated, so a dollar price inside Arabic keeps its order (and each part of a line its own).
const iso = (s: string) => `⁨${s}⁩`;
const atCheckout = (m: Money, setup?: Setup | null) => (local(m, setup) ? t("plansAtCheckout").replace("{price}", iso(price(m))) : "");

const GO = "flex min-h-[52px] w-full cursor-pointer items-center justify-center rounded-2xl bg-foreground px-5 text-base font-semibold text-background transition hover:opacity-90";

// The plans window: why it opened, one button, how to pay, then the choice of plan and what it includes. Opened by
// an agent's limit it thanks the person first; the plan on offer is already chosen, so the button can lead. Given
// the agents, why one subscription goes beside it, and the choice comes before the button.
export function PricingCards({ payerType = "user", why, usage, agent, agents, head, setup, apple, planName, onSelect, onLater }: {
  payerType?: "user" | "organization";
  why?: string;              // "limit": the agent's limit opened it
  usage?: Part | null;       // that limit, for the thank-you
  agent?: string;
  agents?: Agent[];          // every agent the subscription covers (Web.plans(agents=True): the explore menu's)
  head?: ReactNode;          // beside them, over the choice: whose plans these are
  setup?: Setup | null;      // Web.plans: the ways to pay, a local currency, plan words in other languages
  apple?: "live" | "lapsed"; // a person's iOS subscription: Apple's to change, or past its end until the app refreshes it
  planName?: string;         // the plan in force, as the profile names it: Apple's note sits under it
  onSelect: () => void;      // checkout or a plan's details opened: the window steps aside
  onLater?: () => void;      // "Not now"
}) {
  const { data: plansData, isLoading } = usePlans({ for: payerType });
  const { data: sub } = useSubscription({ for: payerType });
  const { user } = useUser();
  const [period, setPeriod] = useState<"month" | "annual">("month");
  const [picked, setPicked] = useState<string | null>(null);

  const plans = plansData?.filter((p) => p.publiclyVisible) ?? [];
  const activePlanId = sub?.subscriptionItems?.[0]?.plan?.id;
  const previousPlan = sub?.subscriptionItems?.[0]?.plan?.name ?? null;
  const offer = plans.find((p) => p.hasBaseFee && p.id !== activePlanId) ?? plans[0];   // the first paid plan they don't have
  const plan = plans.find((p) => p.id === picked) ?? offer;
  const lang = getLang();
  const say = (slug: string | undefined, key: "name" | "description", own: string) =>
    (slug && setup?.words?.[slug]?.[lang]?.[key]) || own;
  const name = (p: { slug?: string; name: string }) => say(p.slug, "name", p.name);
  const TITLE = cn("font-display text-[22px] font-bold leading-tight text-foreground", agents && "lg:pe-7");   // clear of the window's ×
  const story = (column: ReactNode, chosen?: typeof plan) => !agents ? column : (
    <div className="flex flex-col lg:flex-row">
      <Story key={agents.length} agents={agents} includes={chosen ? t("plansIncludes").replace("{plan}", name(chosen)) : ""}
             features={chosen?.features.slice(0, 3).map((f) => say(f.slug, "name", f.name)) ?? []} />
      <div className="grid min-w-0 flex-1 content-start gap-3.5 px-5 pb-5 pt-[18px] lg:px-7 lg:pt-[26px]">
        {head && <h2 className="flex min-w-0 items-center gap-2 pe-8 text-sm font-medium text-muted-foreground">{head}</h2>}
        {column}
      </div>
    </div>
  );

  if (apple === "live") return story(
    <div className="grid gap-1.5">
      {planName && <h2 className={TITLE}>{planName}</h2>}
      <p dir="auto" className="text-sm leading-relaxed text-muted-foreground">{t("appleManaged")}</p>
    </div>
  );

  if (isLoading) return story(
    <div className="flex items-center justify-center py-12">
      <div className="size-5 border-2 border-muted-foreground/30 border-t-foreground rounded-full animate-spin" />
    </div>
  );

  if (!plan) return story(null);

  const yearly = period === "annual" && !!plan.annualFee;
  const charged = yearly ? plan.annualFee : plan.fee;
  const save = plan.fee?.amount && plan.annualMonthlyFee ? Math.round((1 - plan.annualMonthlyFee.amount / plan.fee.amount) * 100) : 0;
  const limited = why === "limit";
  const per = usage?.per === "month" ? t("usageThisMonth") : usage?.per === "quarter" ? t("usageThisQuarter") : t("usageYour");
  const fine = plan.hasBaseFee ? [
    name(plan),
    plan.freeTrialEnabled && plan.freeTrialDays ? tn("trialDays", plan.freeTrialDays) : "",
    fill(t(yearly ? "plansAYear" : "plansAMonth"), shown(charged, setup)),
    atCheckout(charged, setup),
    t("cancelAnytime"),
  ].filter(Boolean) : [];
  const cards = !!agents && plans.length === 2;   // beside the story, on a phone the two sit side by side

  const lapsed = apple === "lapsed" && <p dir="auto" className="text-sm leading-relaxed text-muted-foreground">{t("appleRefresh")}</p>;

  const intro = (
    <div className="grid gap-1.5">
      <h2 dir="auto" className={TITLE}>
        {limited ? (agent ? t("usageThanks").replace("{agent}", agent) : t("usageThanksPlain")) : t("plansChoose")}
      </h2>
      <p dir="auto" className="text-sm leading-relaxed text-muted-foreground">
        {limited && usage?.limit
          ? t("usageUsedUp").replace("{period}", per).replace("{limit}", String(usage.limit))
          : say(plan.slug, "description", plan.description || "")}
      </p>
    </div>
  );

  const buy = (
    <div className="grid gap-2.5">
      <Show when="signed-in">
        {plan.id === activePlanId ? (
          <SubscriptionDetailsButton for={payerType}>
            <button
              onClick={() => {
                track("plan_manage_clicked", { plan_id: plan.id, plan_name: plan.name, payer_type: payerType });
                onSelect();
              }}
              className={GO}
            >
              {t("managePlan")}
            </button>
          </SubscriptionDetailsButton>
        ) : (
          <CheckoutButton
            planId={plan.id}
            planPeriod={period}
            for={payerType}
            onSubscriptionComplete={() => {
              // A paid checkout is a purchase; a free plan is not revenue. transaction_id dedupes a double-fired callback.
              if (plan.hasBaseFee) track("purchase", {
                ...commerceProps(plan, period, payerType, previousPlan),
                transaction_id: `${user?.id || "anon"}-${plan.id}-${period}-${new Date().toISOString().slice(0, 10)}`,
              });
              // Affiliate referral attribution, paid plans only. The email must match the Stripe customer (Clerk uses
              // the user's primary email). No-op if affiliate isn't enabled.
              const email = user?.primaryEmailAddress?.emailAddress;
              if (plan.hasBaseFee && email) convertReferral(email);
              onSelect();
            }}
          >
            <button
              onClick={() => {
                track("checkout_start", { ...commerceProps(plan, period, payerType, previousPlan), why: why || "menu" });
                onSelect();
              }}
              className={GO}
            >
              {!plan.hasBaseFee ? t("getStarted") : limited ? t("subscribeKeepGoing") : t("subscribe")}
            </button>
          </CheckoutButton>
        )}
      </Show>
      {fine.length > 0 && (
        <p dir="auto" className="text-center text-[12.5px] text-muted-foreground">
          {fine.map((x, i) => <Fragment key={i}>{i > 0 && " · "}<bdi>{x}</bdi></Fragment>)}
        </p>
      )}
    </div>
  );

  const marks = plan.hasBaseFee && !!setup?.pay?.length && (
    <div className="flex flex-wrap items-center justify-center gap-2">
      {setup.pay.map((k) => {
        const m = MARKS[k];
        if (!m) return null;
        return m.framed
          ? <img key={k} src={m.src} alt={m.alt} className="h-[26px] w-auto" />
          : <span key={k} className="flex h-[26px] items-center rounded-[5px] border border-[#d0d0d5] bg-white px-1"><img src={m.src} alt={m.alt} className="h-[22px] w-auto" /></span>;
      })}
      <span className={cn("flex items-center justify-center gap-1 text-xs text-muted-foreground", agents ? "ms-1" : "w-full")}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" className="size-3" aria-hidden>
          <rect x="4" y="11" width="16" height="10" rx="2" /><path d="M8 11V7a4 4 0 0 1 8 0v4" />
        </svg>
        {t("securePayment")}
      </span>
    </div>
  );

  const choice = (plans.length > 1 || plans.some((p) => p.annualFee)) && (
    <div className={cn("grid gap-2.5", !agents && "border-t border-border pt-4")}>
      {plans.some((p) => p.annualFee) && (
        <div className="flex w-fit gap-0.5 rounded-full bg-secondary p-1">
          {(["month", "annual"] as const).map((p) => (
            <button
              key={p}
              onClick={() => setPeriod(p)}
              aria-pressed={period === p}
              className={cn("flex cursor-pointer items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[13px] font-medium transition-colors",
                            period === p ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}
            >
              {t(p === "month" ? "monthly" : "annual")}
              {p === "annual" && save > 0 && (
                <span className="rounded-full bg-emerald-500/10 px-1.5 py-0.5 text-[11px] font-semibold text-emerald-700 dark:text-emerald-400">
                  {t("plansSave").replace("{n}", String(save))}
                </span>
              )}
            </button>
          ))}
        </div>
      )}
      {plans.length > 1 && (
        <div role="radiogroup" className={cn("grid gap-2", cards && "grid-cols-2 lg:grid-cols-1")}>
          {plans.map((p) => {
            const on = p.id === plan.id;
            const each = period === "annual" && p.annualMonthlyFee ? p.annualMonthlyFee : p.fee;
            return (
              <button
                key={p.id}
                role="radio"
                aria-checked={on}
                onClick={() => setPicked(p.id)}
                className={cn("grid cursor-pointer items-center rounded-2xl border text-start transition-colors",
                              cards ? "content-start gap-0.5 px-3 py-2.5 lg:grid-cols-[auto_1fr_auto] lg:gap-3 lg:px-4 lg:py-3" : "grid-cols-[auto_1fr_auto] gap-3 px-4 py-3",
                              on ? "border-foreground ring-1 ring-foreground" : "border-border hover:bg-secondary/50")}
              >
                <span className={cn("size-4 rounded-full border", cards && "max-lg:hidden", on ? "border-[5px] border-foreground" : "border-muted-foreground/40")} />
                <span className="flex flex-wrap items-center gap-2 text-[15px] font-semibold text-foreground">
                  {name(p)}
                  {p.id === offer.id && p.id !== activePlanId && (
                    <span className="rounded-full bg-foreground px-2 py-0.5 text-[11px] font-semibold text-background">{t("plansRecommended")}</span>
                  )}
                  {p.id === activePlanId && (
                    <span className="rounded-full bg-secondary px-2 py-0.5 text-[11px] font-medium text-muted-foreground">{t("active")}</span>
                  )}
                </span>
                <span className={cn("tabular-nums", cards ? "lg:text-end" : "text-end")}>
                  <span className="text-[15px] font-semibold text-foreground">{p.hasBaseFee ? shown(each, setup) : t("free")}</span>
                  {p.hasBaseFee && <span className="text-xs text-muted-foreground"> {t("perMonth")}</span>}
                  {p.hasBaseFee && atCheckout(each, setup) && (
                    <span className={cn("block text-xs text-muted-foreground", cards && "max-lg:hidden")}>{atCheckout(each, setup)}</span>
                  )}
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );

  const features = plan.features.length > 0 && (
    <div className="grid gap-2">
      <p className="text-[13px] font-semibold text-foreground">{t("plansIncludes").replace("{plan}", name(plan))}</p>
      <ul className="grid gap-1.5">
        {plan.features.map((f) => (
          <li key={f.id} className="flex items-start gap-2 text-[13.5px] text-foreground/90">
            <Icon name="check" className="mt-0.5 size-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
            <span dir="auto">{say(f.slug, "name", f.name)}</span>
          </li>
        ))}
      </ul>
    </div>
  );

  const later = onLater && (
    <button onClick={onLater} className="cursor-pointer justify-self-center rounded-full px-3 py-2 text-[13.5px] text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground">
      {t("notNow")}
    </button>
  );

  return agents
    ? story(<>{lapsed}{intro}{choice}{buy}{marks}{later}</>, plan)
    : <div className="grid gap-4">{lapsed}{intro}{buy}{marks}{choice}{features}{later}</div>;
}
