import { memo, useEffect, useState } from "react";
import { cn } from "../../lib/utils";
import { Icon, type IconName } from "../icon";
import { Favicon } from "./sources-part";
import { GlowStar, Star } from "../cycls-star";
import { tileExt, tintTile, tintLabel } from "../canvas-utils";
import { stepText, t } from "../../lib/i18n";

// A built-in tool wears its own glyph, the way a connector wears its logo: the shimmer stopping is what
// says it finished, and a red tint is what says it didn't.
export const GLYPHS: Record<string, IconName> = {
  "Web Search": "globe",
  Fetching: "link",
  Reading: "doc",
  Editing: "pencil",
  Database: "database",
  Transcribing: "audio",
  Browser: "pointer",
  "Finding tools": "search",
  Ask: "question",
  Suggest: "bulb",
};

// A built-in tool's row in plain words and the UI's language: the server names the tool, the row says what it does.
const NAMES = {
  Bash: "stepTask", Reading: "stepReading", Editing: "stepEditing", "Web Search": "stepWebSearch", Fetching: "stepPage",
  Canvas: "stepShowing", Design: "stepDesigning", Video: "stepVideo", Sheets: "stepSheet", Docs: "stepDoc",
  Transcribing: "stepTranscribing", Browser: "stepBrowsing", Agent: "stepBackground", Skill: "stepSkill",
  "Building app": "stepApp", "Finding tools": "stepFindTool", Ask: "stepQuestion", Suggest: "stepSuggestion",
} as const;

// The database keeps an app's data under apps/<app>/, and its own memory everywhere else.
export const appData = (key = "") => /^apps\/([^/]+)\/?(.*)$/.exec(key);

export function stepWords(toolName = "", step = ""): [string, string] {
  if (toolName === "Database") {
    const app = appData(step);
    return app ? [t("stepAppData"), app[2] ? `${app[1]}: ${app[2]}` : app[1]] : [t("stepMemory"), step];
  }
  const key = NAMES[toolName as keyof typeof NAMES];
  return [key ? t(key) : toolName, step];
}

// The kind of document a tool makes wears that document's tile.
const KINDS: Record<string, string> = { Design: "a.fig", Video: "a.video.html", Sheets: "a.xlsx", Docs: "a.docx" };

const pageUrl = (s?: string) => {
  const first = s?.trim().split(/\s/)[0] ?? "";
  return /^https?:\/\//.test(first) ? first : null;
};

const fileName = (s?: string) => {
  const first = s?.trim().split(/\s/)[0] ?? "";
  return /\.[a-z0-9]{1,6}$/i.test(first) ? first.split("/").pop()! : null;
};

// Reading or writing a file wears the tinted extension tile the canvas and the file cards give it (and a file in a
// row as small: the panel's, a menu's).
export const SmallFileTile = ({ name, live }: { name: string; live?: boolean }) => {
  const kind = tileExt(name), long = kind.length > 3;   // "xlsx", "design": the whole word, smaller
  return (
    <span className="relative flex size-5 shrink-0 items-center justify-center overflow-hidden rounded-[6px] bg-secondary" style={tintTile(name)}>
      <span className="text-[7px] font-semibold uppercase leading-none tracking-tighter text-muted-foreground"
            style={{ ...tintLabel(name), ...(long && { fontSize: 26 / kind.length }) }}>{kind}</span>
      {live && <span className="logo-shimmer absolute inset-y-0 -inset-x-full" />}
    </span>
  );
};

export const StepDot = ({ live, toolName, step, ok }: { live?: boolean; toolName?: string; step?: string; ok?: boolean }) => {
  const file = ["Reading", "Editing", "Canvas"].includes(toolName ?? "") ? fileName(step) : KINDS[toolName ?? ""] ?? null;
  if (file) return <SmallFileTile name={file} live={live} />;
  const page = toolName === "Fetching" ? pageUrl(step) : null;   // a fetched page shows its own favicon
  if (page) {
    return (
      <span className="relative flex size-5 shrink-0 items-center justify-center overflow-hidden rounded">
        <Favicon url={page} className="size-4" />
        {live && <span className="logo-shimmer absolute inset-y-0 -inset-x-full" />}
      </span>
    );
  }
  const glyph = toolName && GLYPHS[toolName];
  if (glyph) {
    return (
      <span className="flex size-5 shrink-0 items-center justify-center">
        <Icon name={glyph} strokeWidth={1} className={cn("size-[18px]", live ? "icon-shimmer" : ok === false ? "text-destructive" : "text-muted-foreground")} />
      </span>
    );
  }
  // Every other step wears the Cycls star: the brand's colours sweep through it while it works, then it is grey.
  return (
    <span className="flex size-5 shrink-0 items-center justify-center text-foreground/70">
      {live ? <GlowStar /> : <Star hollow size={16} className={ok === false ? "text-destructive" : "text-muted-foreground"} />}
    </span>
  );
};

// The string value a streaming tool input is on, so a minutes-long input doesn't look stuck.
export function writingNow(args?: string): string {
  if (!args) return "";
  const tail = args.slice(-400);
  const start = tail.lastIndexOf('": "');
  if (start < 0) return "";
  let text = tail.slice(start + 4);
  for (let i = 0; i < text.length; i++) {            // up to the value's closing quote, if it has closed
    if (text[i] === "\\") i++;
    else if (text[i] === '"') { text = text.slice(0, i); break; }
  }
  text = text.replace(/\\u[0-9a-fA-F]{0,3}$|\\$/, "");   // an escape cut off by the stream
  try { text = JSON.parse(`"${text}"`); } catch { text = text.replace(/\\[nrt]/g, " ").replace(/\\(.)/g, "$1"); }
  return text.replace(/\s+/g, " ").trim().slice(-80);
}

// A duration as the chat says it: 42s, 1m 05s.
export const clock = (secs: number) =>
  secs < 60 ? `${secs}s` : `${Math.floor(secs / 60)}m ${String(secs % 60).padStart(2, "0")}s`;

// Now, every second while `live`.
export function useNow(live: boolean | undefined): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    const h = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(h);
  }, [live]);
  return now;
}

function useElapsed(at: number | undefined, live: boolean | undefined): string | null {
  const now = useNow(live && !!at);
  if (!live || !at) return null;
  const secs = Math.floor((now - at) / 1000);
  return secs < 5 ? null : clock(secs);
}

export const StepPart = memo(function StepPart({
  step,
  toolName,
  isStreaming,
  ok,
  args,
  at,
  plain,
}: {
  step: string;
  toolName?: string;
  isStreaming?: boolean;
  ok?: boolean;
  args?: string;   // partial JSON input, previewed until the label arrives
  at?: number;     // when the step appeared
  plain?: boolean; // its tool says what it does in plain words: a sentence, not name(input), and no input preview
}) {
  const elapsed = useElapsed(at, isStreaming);
  const writing = isStreaming && toolName && !step && !plain ? writingNow(args) : "";
  const [name, detail] = stepWords(toolName, step);
  return (
    <div className="flex items-center gap-2 py-1 text-sm text-muted-foreground">
      <StepDot live={isStreaming} toolName={toolName} step={step} ok={ok} />
      <span className="text-[13px] truncate" dir="auto">
        {plain ? (
          step || toolName
        ) : toolName ? (
          <>
            <span className="font-medium text-foreground">{name}</span>
            {detail && <><span className="mx-1.5 text-muted-foreground/60">·</span><bdi>{detail}</bdi></>}
            {isStreaming && !step && args && (
              <span data-testid="step-writing"> · {t("writingInput")}{writing && <> “{writing}”</>}</span>
            )}
          </>
        ) : (
          stepText(step)
        )}
      </span>
      {elapsed && <span data-testid="step-elapsed" className="shrink-0 text-xs tabular-nums text-muted-foreground/60">{elapsed}</span>}
    </div>
  );
});
