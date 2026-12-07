// Someone is here: the tab is shown and was touched in the last five minutes. What asks the server again and again
// waits for it, so a tab left open overnight asks nothing and its agent can sleep; the next look after a touch asks.
const IDLE_MS = 5 * 60_000;
let touched = Date.now();
const touch = () => { touched = Date.now(); };
if (typeof window !== "undefined") {
  for (const e of ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"]) window.addEventListener(e, touch, { capture: true, passive: true });
  document.addEventListener("visibilitychange", touch);
}

export const someoneHere = () => document.visibilityState !== "hidden" && Date.now() - touched < IDLE_MS;
