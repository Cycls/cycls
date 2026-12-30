import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import { track } from "./analytics";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export type ThemeMode = "light" | "dark" | "system";
const THEME_KEY = "cycls_theme";

// A shared page has no toggle: it always follows the system, and leaves the saved choice to the app.
export const getThemeMode = (): ThemeMode => {
  if (window.location.pathname.startsWith("/shared/")) return "system";
  const v = localStorage.getItem(THEME_KEY);
  return v === "light" || v === "dark" ? v : "system";
};

export function applyTheme() {
  const mode = getThemeMode();
  const dark = mode === "dark" || (mode === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.body.classList.toggle("dark", dark);
}

export function setThemeMode(mode: ThemeMode, source: string) {
  localStorage.setItem(THEME_KEY, mode);
  applyTheme();
  track("theme_changed", { to: mode, source });
}

export function toggleDark(source: string) {
  setThemeMode(document.body.classList.contains("dark") ? "light" : "dark", source);
}

// Suggested follow-up chip (the agent's `suggest` tool). Per-device
// preference; a window event keeps the open chat in sync with settings.
const FOLLOWUPS_KEY = "cycls_followups";

export const followUpsEnabled = () => {
  try { return localStorage.getItem(FOLLOWUPS_KEY) !== "off"; } catch { return true; }
};

export function setFollowUpsEnabled(on: boolean, source: string) {
  localStorage.setItem(FOLLOWUPS_KEY, on ? "on" : "off");
  window.dispatchEvent(new Event("followupschange"));
  track("followups_toggled", { to: on, source });
}

// Clarifying-question card (the agent's `ask` tool). Off hides the card, not
// the question: the step line still names it and typing a reply still answers.
const ASK_KEY = "cycls_ask";

export const askEnabled = () => {
  try { return localStorage.getItem(ASK_KEY) !== "off"; } catch { return true; }
};

// Web search, per person. Off rides the request as disabled_tools and the
// server drops the tool for the turn; it can't enable a tool the agent lacks.
const WEB_SEARCH_KEY = "cycls_web_search";

export const webSearchEnabled = () => {
  try { return localStorage.getItem(WEB_SEARCH_KEY) !== "off"; } catch { return true; }
};

export function setWebSearchEnabled(on: boolean, source: string) {
  localStorage.setItem(WEB_SEARCH_KEY, on ? "on" : "off");
  track("web_search_toggled", { to: on, source });
}

// Approvals, per person. Auto lets a connector's writes run and pauses only for the destructive;
// Manual asks for every write. Manual rides the request as `auto: false`; absent means Auto.
const AUTO_KEY = "cycls_auto_approve";

export const autoApprove = () => {
  try { return localStorage.getItem(AUTO_KEY) !== "off"; } catch { return true; }
};

export function setAutoApprove(on: boolean, source: string) {
  localStorage.setItem(AUTO_KEY, on ? "on" : "off");
  track("approve_mode_changed", { to: on ? "auto" : "manual", source });
}

export function setAskEnabled(on: boolean, source: string) {
  localStorage.setItem(ASK_KEY, on ? "on" : "off");
  window.dispatchEvent(new Event("askchange"));
  track("ask_toggled", { to: on, source });
}

// One slide for every pane that opens from an edge.
export const slide = { type: "tween", duration: 0.35, ease: [0.32, 0.72, 0, 1] } as const;

// Marks a scroll area while it scrolls, for its bar to show then (index.css) and fade after
export function markScrolling() {
  const timers = new WeakMap<Element, number>();
  addEventListener("scroll", (e) => {
    const el = e.target instanceof Element ? e.target : document.scrollingElement;
    if (!el) return;
    el.setAttribute("data-scrolling", "");
    clearTimeout(timers.get(el));
    timers.set(el, window.setTimeout(() => el.removeAttribute("data-scrolling"), 900));
  }, { capture: true, passive: true });
}
