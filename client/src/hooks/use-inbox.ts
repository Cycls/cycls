import { useCallback, useEffect, useRef, useState } from "react";
import { chime } from "../lib/chime";
import { askPush } from "../lib/notifications";
import { someoneHere } from "../lib/here";

// What concerns the person, from every workspace they are in (GET /inbox).
export interface InboxItem {
  id: string;
  kind: "mention" | "reply" | "away" | "routine";
  state?: "done" | "asks" | "approve" | "failed" | "stuck" | "paused";   // away: how the task ended; a routine's trouble
  by?: { id: string; name?: string; image?: string };
  ws?: string;
  chat?: string;
  turn?: string;
  title?: string;
  text?: string;
  at: string;
}

type Api = (path: string, init?: RequestInit & { silent?: boolean; json?: unknown }) => Promise<Response>;

const EVERY = 15000;

// The bell's side: how many came since it was last opened, read every 15 seconds while someone is there, as a chat
// opens (opening it read what the bell had about it) and as a push arrives, and the list when it opens. Something new
// sounds once while the app is in view, unless it is about the chat in front of the person: that is read as it comes.
// A first mention is a moment to ask for push.
export function useInbox(api: Api, on: boolean, chatOpen?: string | null) {
  const [items, setItems] = useState<InboxItem[]>([]);
  const [unread, setUnread] = useState(0);
  const heard = useRef<string | null>(null);   // the newest known; null before the first look, which sounds nothing
  const here = useRef(chatOpen);
  here.current = chatOpen;

  const look = useCallback(async () => {
    const r = await (await api("/inbox?limit=1", { silent: true })).json();
    const newest: InboxItem | undefined = r.items?.[0];
    let unread = r.unread || 0;
    if (heard.current !== null && newest && newest.at > heard.current) {
      if (newest.chat && newest.chat === here.current && document.hasFocus())
        unread = (await (await api("/inbox/seen", { method: "POST", json: { chat: newest.chat }, silent: true })).json()).unread ?? unread;
      else if (document.visibilityState === "visible") chime();
      if (newest.kind === "mention" || newest.kind === "reply") askPush("mention");
    }
    heard.current = newest?.at ?? heard.current ?? "";
    setUnread(unread);
  }, [api]);

  useEffect(() => {
    if (!on) return;
    void look().catch(() => {});
    const id = setInterval(() => { if (someoneHere()) look().catch(() => {}); }, EVERY);
    return () => clearInterval(id);
  }, [on, look, chatOpen]);

  useEffect(() => {   // a push just came: the bell looks now (the app's worker says so)
    if (!on || typeof navigator === "undefined" || !navigator.serviceWorker) return;
    const got = (e: MessageEvent) => { if (e.data?.type === "cycls:push") look().catch(() => {}); };
    navigator.serviceWorker.addEventListener("message", got);
    navigator.serviceWorker.startMessages?.();
    return () => navigator.serviceWorker.removeEventListener("message", got);
  }, [on, look]);

  const open = useCallback(async () => {
    const r = await (await api("/inbox", { silent: true })).json();
    setItems(r.items || []);
    setUnread(0);
    await api("/inbox/seen", { method: "POST", silent: true });
  }, [api]);

  return { items, unread, open };
}
