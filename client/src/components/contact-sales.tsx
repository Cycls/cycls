import { Popover } from "./popover";
import { Icon } from "./icon";
import { Star, ThreeStars } from "./cycls-star";
import { t, getLang } from "../lib/i18n";

// Organizations are set up with the Cycls team, not made in the app: asking for one opens the way to sales, in the
// website's own words and look (cycls.com/contact-sales).
export function ContactSales({ onClose }: { onClose: () => void }) {
  const ar = getLang() === "ar";
  return (
    <Popover open onClose={onClose} dim className="inset-0 flex items-end justify-center pointer-events-none sm:items-center">
      <div className="pointer-events-auto relative w-full overflow-hidden rounded-t-2xl border border-border bg-background px-7 pt-9 pb-[max(1.75rem,env(safe-area-inset-bottom))] shadow-xl sm:w-[460px] sm:rounded-2xl sm:pb-7">
        <Star size={300} outline className="pointer-events-none absolute -end-24 -top-24 text-foreground/[0.08]" />
        <button onClick={onClose} aria-label={t("close")}
                className="absolute end-4 top-4 flex size-8 cursor-pointer items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground">
          <Icon name="x" className="size-4" />
        </button>
        <p className="relative flex items-center gap-2 text-[13px] font-medium text-muted-foreground">
          <ThreeStars size={11} />{t("salesEyebrow")}
        </p>
        <h2 className="relative mt-4 max-w-[340px] text-balance font-display text-[28px] font-medium leading-[1.15] tracking-[-0.03em] text-foreground rtl:leading-[1.4] rtl:tracking-normal">
          {t("salesTitle")}
        </h2>
        <p className="relative mt-3 text-[15px] leading-7 text-muted-foreground">{t("salesSub")}</p>
        {/* What the Team plan brings, as the website tells it */}
        <ul className="relative mt-6 space-y-3.5">
          {([["chat", "teamCollab"], ["folder", "teamSpaces"], ["lock", "teamAdmin"], ["doc", "teamBilling"]] as const).map(([icon, k]) => (
            <li key={k} className="flex items-start gap-3">
              <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-secondary text-foreground">
                <Icon name={icon} className="size-4" strokeWidth={1.8} />
              </span>
              <span className="min-w-0">
                <span className="block text-sm font-medium text-foreground">{t(k)}</span>
                <span className="block text-[13px] leading-5 text-muted-foreground">{t(`${k}Sub`)}</span>
              </span>
            </li>
          ))}
        </ul>
        <a href={ar ? "https://cycls.com/ar/contact-sales" : "https://cycls.com/contact-sales"} target="_blank" rel="noopener noreferrer" onClick={onClose}
           className="relative mt-7 flex h-11 items-center justify-center gap-2 rounded-xl bg-foreground text-sm font-medium text-background transition-opacity hover:opacity-85">
          {t("contactSales")}
          <Icon name="arrow-up-right" className="size-4 rtl:-scale-x-100" />
        </a>
        <p className="relative mt-4 text-center text-[13px] text-muted-foreground">
          {t("salesMail")} <a href="mailto:sales@cycls.com" dir="ltr" className="font-medium text-foreground underline-offset-4 hover:underline">sales@cycls.com</a>
        </p>
      </div>
    </Popover>
  );
}
