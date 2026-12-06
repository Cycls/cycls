import { useEffect, useState } from "react";

const VIDEO = /\.(mp4|webm|mov|m4v|ogv)(?:[?#]|$)/i;
// The agent's scratch: its .tmp/, swept after two days, and a command's own /tmp, gone when the command ends.
export const SCRATCH = /^(?:(?:\.\/|\/?workspace\/|\/)*\.tmp|\/tmp)\//;

// An image or video in markdown: `![demo](media/clip.mp4)` plays, anything else is a picture.
// A path without a scheme is a workspace file, fetched with the person's credentials by `resolve`.
// In the chat (`chat`), a scratch picture and one that won't load show nothing; elsewhere a broken one is its words.
export function Media({ src, alt, resolve, chat }: { src: string; alt?: string; resolve?: (path: string) => Promise<string>; chat?: boolean }) {
  const local = !!resolve && !/^([a-z][a-z0-9+.-]*:|\/\/)/i.test(src);
  const hidden = chat && SCRATCH.test(src);
  const [url, setUrl] = useState(local ? "" : src);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    setFailed(false);
    if (!local) { setUrl(src); return; }
    if (hidden) return;
    let blob = "", gone = false;
    resolve!(src.replace(/^(\.\/|\/?workspace\/|\/)+/, ""))
      .then((u) => { blob = u; if (!gone) setUrl(u); })
      .catch(() => { if (!gone) setFailed(true); });
    return () => { gone = true; if (blob) URL.revokeObjectURL(blob); };
  }, [src, local, hidden, resolve]);
  const cls = "my-2 block max-h-[28rem] max-w-full rounded-lg";
  if (hidden || (failed && chat)) return null;
  if (failed) return <span className="my-2 block text-xs text-muted-foreground" dir="auto">{alt || src}</span>;
  if (!url) return <span className="my-2 block h-40 w-full max-w-md animate-pulse rounded-lg bg-secondary" />;
  return VIDEO.test(src)
    ? <video src={url} controls preload="metadata" className={cls} onError={() => setFailed(true)} />
    : <img src={url} alt={alt ?? ""} className={cls} onError={() => setFailed(true)} />;
}
