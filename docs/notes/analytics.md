# Analytics — one pipe, plugin providers, the event contract, and queries

## Architecture

One canonical event stream; destinations are plugins; routing is config.
Call sites only ever call `track()` (`client/src/lib/analytics.ts`) — it
enriches once and fans out to the providers the operator configured:

```
track("sign_up", props)                ← canonical names, ONE schema
        │
   [enrich once: agent_name, agent_domain, theme, language]
        │
   [route: per-provider event allowlist]
        ├──► posthog plugin   (product analytics)
        ├──► gtm plugin      (dataLayer.push — same names, verbatim)
        └──► future: mixpanel / amplitude / webhook / server-side sink
```

Configured from the builder — providers are config objects, like auth:

```python
cycls.Web().analytics(True)                      # shorthand: PostHog defaults
cycls.Web().analytics(
    cycls.PostHog(),                             # everything
    cycls.GTM("GTM-XXXXXXX", events=[            # marketing subset only
        "sign_up_start", "sign_up", "first_agent_use",
        "checkout_start", "purchase"]),
)
```

Rules of the pipe:

- **Names never bend to a destination.** A provider that wants different
  names owns that mapping in its own tool. We adopted GA4-conventional
  names for the funnel events (`sign_up`, `checkout_start`, `purchase`) so
  in practice nothing needs mapping anywhere.
- **Adding a destination = one plugin factory** in `PLUGINS`
  (lib/analytics.ts) + a provider class in the builder. Zero call-site edits,
  ever.
- **Every event is a small API**: rename a feature or move a button and a
  dashboard silently flatlines. Update this page in the same commit that
  touches a call site.
- **Properties are ids and enums, never content** — no prompts, titles, or
  emails on events (identify carries person fields separately).
- Client-side loses ~10-20% to blockers. Directionally sound; never
  reconcile against billing. The server's `usage` / `tool_call` logs are
  the authoritative record of turns and tools.

### The GTM provider specifically

- `cycls.GTM("GTM-…")` injects the container script server-side into every
  page (id shape-checked — it's inlined into a script tag). No container →
  no `window.dataLayer` → the plugin no-ops. One container serves every
  agent plus the marketing site (installed there by hand).
- Page views need no code: GTM's built-in **Page View** trigger fires on
  every load, and the container only exists on agent pages — that IS
  `agent_open`.
- The agency owns everything inside GTM: GA4 tags reading the events
  verbatim, Google Ads conversions on `purchase`, and the
  cycls.com ↔ cycls.ai **cross-domain linker** (ads land on .com, checkout
  happens on .ai). `purchase` is account-level (one subscription unlocks
  all agents) and attributed to the agent-domain of conversion;
  `transaction_id` dedupes double-fires.

### Schema hygiene

- **`$`-prefixed events** (`$pageview`, `$pageleave`, `$identify`, `$set`,
  `$feature_flag_called`, `$survey_shown`…) are PostHog's own — the SDK
  emits them, they carry the PostHog icon, and they are not part of this
  contract. Everything else is ours.
- **PostHog owns any fact its SDK already observes** — page views,
  identity/session, flag evaluations, surveys. We own product facts it
  cannot know. A custom event that mirrors a `$` event is a duplicate by
  definition: there is no `agent_open` (that's `$pageview`) and no
  sign-in event (that's `$identify`). The contract test denylists the
  usual mirrors. If a *destination* ever needs one of those facts (say GA
  wants logins), emit a canonical event for it and route it only there —
  with an exclude on the PostHog provider so it still sees one event per
  fact.
- `client/tests/events-contract.test.ts` fails the build if the client
  emits an event this page doesn't list — the contract is enforced.
- In PostHog → Data management → Events: mark each event here *verified*
  with its one-line description; **hide** the stale names that linger after
  renames (`signup_completed`, `public_signin_gate`,
  `plan_checkout_clicked`, `plan_subscription_completed`,
  `first_artifact`, `first_artifact_completed`, `attachment_added`,
  `canvas_working_opened`, `agent_ui_action`, `followup_shown`,
  `ask_shown`, `ui_action_unknown`, `user_signed_up`, `user_signed_in`). Historical rows can't be deleted;
  hiding keeps them out of the pickers.
- Provider-native capabilities (identify, surveys) send provider events —
  the `$survey_*` family is PostHog's, sent by the PostHog plugin, never
  through the canonical pipe.

### Super and person properties

Every event carries these **super properties** (attached at the bus, so any
event filters by them):

| Property | Source |
| --- | --- |
| `agent_domain` | `window.location.hostname` |
| `agent_subdomain` | first DNS label |
| `agent_name` | agent config (`null` if unset) |
| `theme` | `"dark"` \| `"light"` — updates on toggle |
| `language` | `"en"` \| `"ar"` — updates on toggle |

Identified users also carry **person properties** (via identify): `email`,
`name`, `first_name`, `last_name`, `avatar_url`, `created_at`, `user_plan`, `user_is_paid`,
`org_plan`, `org_is_paid`, `org_id`, `org_name`, `language`. The plans are the token's plan claim,
which is the active workspace's: `u:…` sets the `user_` pair, `o:…` the `org_` pair, so each keeps
its last value while the other is active. Paid is any plan but `u:free_user` / `o:free_org`.

---

## Event contract

### Activation

| event | fires when | key props / question |
|---|---|---|
| `sign_up_start` | a visitor starts to sign up: sends or picks a suggestion in the public shell, or opens the sign-up form on the auth screen; once per visit, whichever comes first. The Sign in button alone doesn't count — returning users press it | `source` (`compose` / `suggestion` / `auth_screen`), `has_draft` — does the public shell convert? |
| `sign_up_attempted` / `sign_in_attempted` | auth form or OAuth submitted, named by the screen's mode | `method` (`password` / `email_code` / `oauth_google` / `oauth_apple`), `step` |
| `account_failed` | a sign-in, sign-up, reset, payment method or settings change failed in a way the person can't fix themselves; they were shown `Something went wrong. Reference: <error_id>` (a wrong password, a taken email and the like read in our words and fire nothing) | `where` (`sign_in`, `sign_in_code`, `sign_up`, `sign_up_code`, `reset`, `reset_code`, `oauth`, `settings`, `payment`), `code` (Clerk's), `detail`, `error_id`, `error_message`. A sign-in Clerk refuses because the browser is signed in already (`session_exists`) moves to that session and fires nothing |
| `sign_up` | account created — Clerk complete for password/code; OAuth inferred on first authed load (account < 5 min old); once per **account** (a browser can host many — a tester's own sign-in must not silence the next registration) | `method` (`password` / `email_code`, or the OAuth provider: `google` / `apple`) — gate → account conversion |
| `first_agent_use` | the account's first chat ever — the server keeps a per-account marker (`activation/first_use_at` in the personal workspace) and flags `first` on the `chat_id` event once (a browser flag would re-fire per device, a per-workspace check per workspace) | the marketing funnel's activation tick; GA can't derive "first" itself |
| `message_sent` | every send | `origin` (keyboard/suggestion/example/follow_up/ask/voice/regenerate/retry/url_param), `is_new_chat` — the funnel spine |
| `examples_shown` | gallery renders with cards | `categories`, `items` — denominator for the gallery |
| `example_category_selected` / `example_prompt_used` / `example_viewed` / `example_watched` | gallery interactions | which examples actually activate |
| `suggestion_category_selected` / `suggestion_prompt_clicked` | empty-state chips (no-examples fallback) | |

### Conversation

| event | fires when | key props / question |
|---|---|---|
| `turn_completed` | the run ends — from the stream when it carried the turn to the end (`detached: false`), otherwise from the poll (`detached: true`, `status`). Once per run: the poll reports only a run it saw running or one whose stream just dropped | `tools` {name: count}, `tool_calls`, `duration_s`, `produced_artifact`, `errored`, `stopped`, `origin` — the shape of the work, without per-tool-call volume. **2026-09-21 → 2026-10-12, web:** the poll re-reported the last run on every refocus of a finished chat (detached `done` ran ~10 per chat), so turn counts in that window are ~2.7× high — use `detached = false` there |
| `context_compacted` | the loop compacted the chat's context — its `ui` event `compacted` ([compaction.md](compaction.md)) | `tier` (1 old tool results stubbed, 2 summarized), `reason` (`trigger` / `cold` / `overflow`), `tokens` (the prompt that set it off), `ok` (false when the summary failed and old turns were dropped). The server logs the same as a `compaction` row, which also covers runs no client watched |
| `generation_stopped` | user hits stop mid-stream | impatience / runaway signal |
| `prompt_restored` | Stop before any of the reply showed: the prompt went straight back to the composer, and the run was asked to drop it from the chat | `taken_back` (false when the run kept a reply after all, or never saved the prompt). How often people stop to change what they asked |
| `message_retried` / `message_regenerated` / `message_failed` | recovery paths. `message_failed`: a send that failed for a reason other than the connection. The person reads what happened by `status`: signed out (401), too many messages (429), the service busy (502–504, with the reference), else `Something went wrong. Reference: <error_id>` | friction. `message_failed` carries `status`, `error_id` and `error_message` (the error's own text, never shown) |
| `connection_lost` | the connection dropped: a send that never got through, the browser going offline, or a run's poll out of reach. Once per drop; the banner over the message box says so, and coming back sends the held message again or reads the run back | `held` (`send`, `run`, or none), `offline` (the browser said so, rather than the server being out of reach). Not an error, and not `message_failed`: it would trip that event's alert |
| `run_failed` | a run ended `failed` or `interrupted` — seen live (`via: stream`) or found by the poll after the stream dropped (`via: poll`); once per run | `status`, `reason` (`error`; `budget` — the 45-minute cap; `shutdown`; `lost` — its heartbeat stopped, the container died), `error_id` — the reference the person was shown, and the `error_id` of the server's `error` log row with the stack. The real error rate; a dropped connection is not one (below) |
| `run_busy` | send refused with 409 — the chat already has a run, or a regenerate named a turn that is no longer the chat's last | a second tab, or a run whose disconnect the server hasn't noticed. Not `message_failed`: it would trip that event's alert |
| `message_queued` / `queued_message_sent` / `queued_message_edited` / `queued_message_dropped` | composing while the agent works | does queueing get used? |
| `chat_loaded` / `chat_cleared` / `chat_renamed` / `chat_favorited` / `chat_deleted` | sidebar chat ops | retention behavior |
| `team_message_reacted` / `team_message_edited` / `team_message_deleted` | a reaction put on or taken off a team chat's message (`chat_id`, `emoji`); your own message there said again, or taken back (`chat_id`) | whether a team chat is talked in, past asking the agent |
| `team_message_posted` / `chat_moved_to_team` | a message to a team chat's people alone, no run (`chat_id`, `message_length`); a chat of yours moved to the team's | whether teams talk in team chats, or only ask the agent there |
| `chat_title_generated` | a new chat named by the agent's model as its first reply ends (`source`, `length`, `language`) | whether named chats are renamed less: `chat_renamed` against `chat_loaded` |

### Deliverables

| event | fires when | key props / question |
|---|---|---|
| `artifact_completed` | agent's `canvas` call | `path`, `kind` — output per session |
| `canvas_loader_shown` | the canvas opens in its loader state during a live edit | do users see work happening? |
| `file_saved` / `file_shared` / `file_deleted` / `file_renamed` / `folder_created` | files panel & canvas ops | is the workspace a real home? |
| `file_downloaded` | a file taken from its card in the chat (`source: card`, `ext`); a design goes as its PDF | do people take the work away, and what kind |
| `file_uploaded` / `file_upload_failed` | uploads, `context` = `chat_attachment` or `files_panel` | `file_type`, `file_size` |
| `file_deleted` | a file/dir/app goes to the trash (never a real delete from the UI) | `kind`, `by: user`, `permanent: false` |
| `trash_restored` | something comes back from the trash | `kind`, `method` (`toast` / `shortcut` / `trash_tab`) — which undo affordance people actually use |
| `trash_purged` | delete-forever (admin) | `kind`, or `all: true` for empty-trash |
| `app_updated` | an app renamed or re-iconed from its ⋯ menu (manifest edit) | `field` (`name` / `icon`) |
| `app_installed` | a ready-made app installed from the Apps panel, the gallery or its preview (`Web().apps`) | `app` (its slug), `update` (true for an update) |
| `app_look_saved` | an admin picked the look a workspace's apps wear | `look` (`classic`, `ocean`, `palm`, `sand`, `rose` or `custom`) |
| `deck_opened` | a design of several slides opens in the deck viewer (its preview, from the canvas, Files or a share) | `slides` — are decks being made and looked at? |
| `deck_presented` | Present on a deck — in its preview, or ▶ Present in the design editor (or on an office presentation, `source: office`) | `slides`, `from` (`start` / `current`) — presented ÷ opened says whether decks are for showing or just for files |
| `deck_slide_added` | + Add slide in the design editor's slide list (the service makes it in the deck's theme) | — whether people build decks out themselves, not only through the agent |
| `poll_opened` | a poll slide comes up while its owner presents — its live poll opens | `options` — are decks used to ask the room, not just to show it? |
| `poll_voted` | someone in the audience votes, on the deck's public link (`?vote=1`) | `options` — votes ÷ polls opened is how many people answer |
| `deck_exported` | a deck downloaded from the deck viewer | `format` (`pptx` / `pdf` / `images` / `fig`) — which file people take away |
| `deck_slide_changed` | the owner changed the slides in the deck viewer: moved (drag), duplicated or deleted one, added one to start from, or wrote a slide's speaker notes | `op` (`move` / `duplicate` / `delete` / `add` / `notes`) — do people shape decks by hand, or ask the agent? |
| `design_created` | "New design" — the canvas `+`, the Files panel, or File › New design in the editor | `source` (`canvas` / `files` / `editor`), `size` (the preset or `WxH`) — do people start designs by hand, not only by asking? |
| `file_made` | "Make something new" — a Document, Spreadsheet, Note or Interactive page from Files or the canvas `+`, made untitled and opened | `kind` (`docx` / `xlsx` / `md` / `html`) — do people start files by hand, then ask about them? |
| `design_previewed` | the Edit \| Preview switch of a design in the canvas, to Preview (only an older editor has it: a current one presents itself) | — how often a design is looked at without the editor |
| `design_exported` | an export from the design editor, written into the workspace beside the design | `format`, `files` — which formats leave the editor |
| `design_copied` | "Save a copy" in the design editor | — do people branch designs? |
| `design_save_conflict` | a design save refused because the file changed elsewhere (another tab, person or script), then the choice made | `choice` (`shown` / `latest` / `mine` / `copy`) — how often do edits collide, and how do people settle it? |
| `design_version_restored` | a design restored from Version history | `reason` (what replaced the restored version: `save` / `agent` / `change` / `restore` / `keep`) — do people undo the agent? |
| `design_version_previewed` | "Preview" on a row of Version history: that version's picture, shown before restoring | `reason` (as above) — previews ÷ restores is how often people look before going back |
| `video_editor_opened` | Edit on a video: a video editor session opened | — do people change videos by hand, not only by asking? |
| `video_edited` | a change from the video editor written into the workspace | `kind` (`composition` / `words`) — timing, text and music, or a caption word? |
| `video_save_conflict` | a video save refused because the file changed elsewhere (an agent edit, another tab), then the choice made | `choice` (`shown` / `latest` / `mine`) — how often do the person and the agent collide? |
| `video_rendered_from_editor` | Render in the video editor finished, the MP4 beside the video | `quality` — do people render their own edits? |
| `design_selection_attached` | "Add selection" — what's selected in an open design, attached to a message | `nodes` (how many) — do people point at the design rather than describe it? |
| `design_comment_added` | a comment pinned on a design — a click on a slide in comment mode, then its words posted | — do people review designs here? |
| `design_comment_replied` | a reply posted under a comment | — replies ÷ comments is how much of a conversation a pin becomes |
| `design_comment_resolved` | a comment resolved, or opened again, from its thread | `resolved` (`true` / `false`) — are comments closed, or left |
| `design_comments_asked` | "Ask the agent to address them" in a design's list of comments: the request put in the composer | `open` (how many were open) — do comments go to the agent, or are they worked by hand? |

### Sharing loop (organic acquisition)

`share_created` → `share_viewed` → `share_fork_clicked` → `share_forked`

| event | fires when | key props / question |
|---|---|---|
| `share_created` / `share_create_failed` / `share_deleted` | owner mints/revokes | `message_count` |
| `share_viewed` / `share_view_failed` | share data loads on /shared/… (404s don't count) | `type`, `example` (gallery vs organic — two different funnels), `artifacts`, `signed_in`, `referrer` |
| `share_fork_clicked` | continue-this-conversation pill | |
| `share_cta_clicked` | the Try Cycls (or, signed in, Open Cycls) button on a shared file's bar | `signed_in` |
| `share_forked` | fork API succeeds | loop closed. Viewer is anonymous until sign-in — same-device journeys stitch, cross-device shows as two people |

### Agent interventions

| event | fires when | key props / question |
|---|---|---|
| `ui_action` | every minor agent `ui` event: `action` = `suggest`, `ask` (+ `questions`), `connect` (+ `connector`), `confirm` (+ `tool`), `design_command` (live design edit relayed to the open editor), `docs_command` (a Word edit opened in the open Docs editor, its paragraphs marked), `refresh_canvas` (an open file fetched again after the agent changed it — a Video edit), or anything unhandled (`handled: false`) | the denominator for the chips: `followup_accepted` ÷ `ui_action{suggest}`, `ask_answered` ÷ `ui_action{ask}`. Milestone actions fire their named event instead (`open_canvas` → `artifact_completed`, `open_plan_modal` → `paywall_shown`) |
| `ask_answered` / `ask_dismissed` | clarifying-question card resolved | answered ÷ shown decides the feature's fate |
| `confirm_approved` / `confirm_dismissed` / `connector_permissions_changed` | the confirm card was approved or waved off (+ `tool`, `remember`); a tool's mode changed on a connector's page or from the card's *Don't ask again* (`scope` = `tool`, `group` or `card`, `to`) | approved ÷ `ui_action{confirm}` says whether *ask* is a safety net or a nag |
| `client_crashed` | a render error was caught by the boundary; the crash screen showed `Reference: <error_id>`, never the error | should be zero; each one is a bug, `error_message` its text |
| `connector_connect_clicked` / `connector_dismissed` / `connector_disconnected` / `connector_directory_opened` / `connector_prompt_used` / `connector_toggled` / `connector_mentioned` | a connector was opened for connecting (`source` = `card` or `directory`; `kind` = `key` when a key was saved), declined from the card, or disconnected (+ `connector`); a connector was switched on or off (`level` = `org` for the admin's switch or `user` for the person's own, `to` = `on` or `off`); the directory was opened (`source` = `plus` or `settings`, `tab` = `connectors` or `skills`) or one of a connector's example prompts taken; an org admin switched one on or off (`to`, `level` = `org`); an @-pill was added (`source` = `picker` or `prompt`) | clicked ÷ `ui_action{connect}` is the connect rate; a high dismiss rate on one connector says its card isn't earning trust |
| `routine_set_up` / `routine_deleted` / `routine_run_now` | a routine the agent proposed was set up from its card (`every` = `once`, `day`, `days` or `month`), one was deleted from its card, or Run now was pressed (docs/rfc-routines.md) | set up ÷ `ui_action{routine}` is how often a proposal becomes a routine |
| `import_chats_started` / `import_chats_ended` / `import_chats_undone` / `import_chats_memory_added` | chats from Claude or ChatGPT were brought in (docs/notes/import-chats.md): `files` picked and `with_files`; then `ok`, `chats` in the export, `added`, or the `problem`'s code; or taken back (`removed`); or what the other assistant remembered was added to the person's memory (`service`, `pasted`) | how many people move here, and where it fails |
| `skill_uploaded` / `skill_written` / `skill_create_chat` | a skill was uploaded from the Skills tab (`scope`), written or edited in its form (`edit`), or a chat to create one was started | how teams bring their own skills, beside the agent's `skill` publishes in the logs |
| `followup_accepted` | follow-up chip taken | `method` (click/arrow) |
| `ask_toggled` / `followups_toggled` / `web_search_toggled` / `approve_mode_changed` | settings switches and the composer's Auto / Manual pill (`to`, `source`) | opt-out rate = annoyance meter; web search off rides the request as `disabled_tools` |
| `notification_prompt_shown` / `notification_prompt_answered` | our push-permission card (docs/notes/engagement.md) | `placement` (`corner`, or `settings` from the Turn on row), `result` (`allowed` / `denied` / `dismissed`), `reason` (`task` after the first finished turn, `routine` one just set up, `mention` a first mention). On by default; the `notification_prompt` flag's payload tunes when |
| `announcement_shown` / `announcement_clicked` / `announcement_dismissed` | a What's new modal or a corner tip from the `announcements` flag payload | `id`, `type` (`modal` / `corner`). Seen ids also land on the person as `announcement_seen/<id>` so a flag condition can exclude them |
| `app_banner_shown` / `app_banner_clicked` / `app_banner_dismissed` | a phone visitor sees the glass "Cycls App" bar (`Web().mobile_app`), taps Open, or waves it off. iPhone Safari never shows the bar (Apple's own banner is there, and reports nothing), so these count every other browser | `platform` (`ios` / `android`); on `clicked`, `via` = `prompt` (Google's install sheet on Android Chrome) or `store` (the store link). Shown once per page load; clicked ÷ shown is how many the web hands to the app. Either answer rests it for two weeks |
| *(PostHog-native)* `survey shown` / `survey sent` / `survey dismissed` | a PostHog survey answered in our strip above the composer | PostHog's own names and `$survey_*` props, sent to the PostHog plugin only — not on the pipe |

### Monetization

| event | fires when | key props / question |
|---|---|---|
| `paywall_shown` | the **agent** forces the plan modal; a limit opens it once a period on each device, as the reply that used the last of it ends or at the refusal after it, and after that the line and the note carry it | `reason` (`limit` / `plan_required`) — friction, not curiosity |
| `limit_reached` | free-tier cap specifically | |
| `plan_modal_opened` / `plan_modal_closed` | any plans view (superset of paywall); `source` `usage` is the limit's line or note, `header` the top bar's Subscribe (a free plan, on an agent that sells plans), `why` `limit` when the limit opened it; closed by `not_now`, `dismiss`, `backdrop` or `select` | `source`, `why`, `method` |
| `contact_sales_opened` | Create organization was asked for (`source` = `create_org`): organizations are set up with the Cycls team, so the way to sales opens instead | `source` |
| `checkout_start` | checkout clicked | `plan_name`, `plan_id`, `billing_period`, `value` (what the chosen period charges, Clerk's minor units ÷ 100 — annual is the annual total), `currency` (from Clerk), `payer_type`, `is_free`, `previous_plan` when switching plans, `why` (`limit` or `menu`: what opened the window) |
| `purchase` | Clerk confirms a **paid** checkout — a free plan is not revenue and never purchases | same, + `transaction_id` |
| `plan_manage_clicked` | manage-subscription | |

**A dropped connection is not an error.** A run outlives its request ([runs.md](runs.md)): a
parked tab, a locked phone or a network switch ends the stream, the server finishes the run, and
the poll catches up — a `turn_completed` with `detached: true`, not a failure. `stream_broken`
(web 2026-09-15 → 2026-10-12) fired on every stream end without the end marker, so it counted
Stop, requests that failed before a byte (already `message_failed` / `run_busy`) and background
tabs; of its mid-run cases, 85% were runs that finished `done`. Retired on the web; the app
still sends it until it moves to `run_failed`. Every run's outcome, watched or not, is the
server's `run` log row — `status`, `reason`, `error_id`, `ms` — and that is the complete count.

### Voice, settings, misc

`mic_started` / `mic_stopped` / `mic_cancelled` / `mic_transcribed` /
`mic_transcription_failed` / `mic_permission_denied` · `settings_opened` ·
`theme_changed` · `language_changed` · `explore_opened` /
`explore_agent_clicked` · `source_opened` · `user_signed_out`

`mic_permission_denied` is any mic that couldn't start; `reason` says which — `NotAllowedError`
(refused), `NotFoundError` (no mic), `NotSupportedError` (no format it can record). The recording
format is whichever the browser has: mp4 on Safari and Chrome, webm on Firefox.
`mic_transcribed.engine` says who wrote the words: the speech API by its name, `cycls` (the cycls-transcribe
service), or `openai` (no engine set, or both down).

---

## The mobile client

The Expo app (`~/Desktop/code/mobile-app`) posts to the same PostHog project
with the same event names, so one event answers for both surfaces. It emits 42
of these today against the web's ~88 — the gap is surfaces it does not have
yet (shares, trash, examples, surveys, announcements), not a second vocabulary.

**Same name, same fact.** `message_sent` (with `origin` and `is_new_chat`),
`turn_completed`, `run_busy`, `generation_stopped`,
`ui_action`, `ask_answered` / `ask_dismissed`, `confirm_approved` /
`confirm_dismissed`, `connector_*`, `artifact_completed`, `paywall_shown`,
`purchase`, `client_crashed`, `notification_prompt_shown` / `_answered`,
`file_uploaded` / `file_upload_failed`, `chat_deleted` / `chat_renamed` /
`chat_favorited`, `theme_changed`, `language_changed`, `approve_mode_changed`,
`mic_started` / `mic_permission_denied` / `mic_transcription_failed`,
`user_signed_out`. The app still sends `stream_broken`, retired on the web for `run_failed` (above).

**Deviations, and why.**

| event | why it differs |
|---|---|
| `app_opened` | mobile-only. The web gets `$pageview` from PostHog's SDK; an app has no page to view, and `session_start` is on the denylist for the same reason |
| `client_error` | mobile-only. The web toasts a server's own message; the app shows an eight-hex reference and this is the only record of what it stood for (`src/net/errors.ts`) |
| `session_lost` | mobile-only. A session that ended without the person asking. The web has no equivalent because a browser tab losing auth is not the same complaint |
| `token_cache_error` | mobile-only. The keychain read behind the session; `src/auth/tokenCache.ts` retries rather than deleting, and records when it still fails |
| `push_marketing_opt_in` / `push_marketing_opt_out` | mobile-only. The Settings switch, distinct from `notification_prompt_answered`, which is the OS prompt |
| `analytics_opt_in` / `analytics_opt_out` | mobile-only. The app ships an explicit consent switch; the web does not |
| `redeem_code_opened` | mobile-only. StoreKit's offer-code sheet was opened from the paywall — the only promo path iOS allows, since Clerk checkout cannot ship there |
| `checkout_start` / `purchase` | same names, same GA4 shape — `plan_id`, `plan_name`, `value`, `currency` — but StoreKit is the source, not Clerk. `billing_period` is always `month` because annual was cut on iOS, `payer_type` is always `user` because the store bills a person and not an org, and there is no `transaction_id` in Clerk's sense. `value` and `currency` come off the store product, so they are the storefront's, localised by StoreKit |
| `sign_up` | routed to the Firebase destination only, never through `track()`. PostHog observes the fact through `$identify`, and `user_signed_up` is on the denylist; Google Ads needs GA4's reserved name to import it as a conversion (`conversion()` in `src/net/analytics.ts`) |

**Not emitted yet**, because the surface does not exist on mobile: the sharing
loop, trash, examples and suggestions, surveys, announcements, `first_agent_use`,
`sign_up_start`, the queueing events, and the Clerk-side subscription events.

**Examples are a deliberate product difference**, not a gap: the app shows the
example gallery on the signed-out shell only, where the web shows the same empty
screen to everyone.

## Query cookbook (PostHog / HogQL)

Every query below can be scoped to one agent by adding
`WHERE properties.agent_domain = 'stock.cycls.ai'` (SQL) or the equivalent
property filter in the insight UI.

### Acquisition & auth

**Sign-up funnel by method** — what fraction of sign-up attempts complete,
and which method converts best?

Funnel insight: `sign_up_attempted` (grouped by `method`) → `sign_up`.

```sql
SELECT
  properties.method AS method,
  countIf(event = 'sign_up_attempted') AS attempts,
  countIf(event = 'sign_up')          AS completions,
  completions / nullIf(attempts, 0)   AS rate
FROM events
WHERE timestamp > now() - INTERVAL 30 DAY
  AND event IN ('sign_up_attempted', 'sign_up')
GROUP BY method
ORDER BY attempts DESC
```

Low rate on `oauth_google` vs `password` usually means the OAuth consent
screen is dropping people, or the return redirect is broken.

**Sign-in funnel by method** — same shape with `sign_in_attempted` →
`$identify` (PostHog's own event for "a known person appeared").

**OAuth attrition** — of users who click "Continue with Google/Apple", how
many come back signed in?

```sql
SELECT
  properties.method AS method,
  count() AS clicks,
  countIf(distinct_id IN (
    SELECT distinct_id FROM events
    WHERE event = '$identify' AND timestamp > now() - INTERVAL 1 DAY
  )) AS returned_signed_in
FROM events
WHERE event = 'sign_in_attempted'
  AND properties.step = 'oauth_redirect'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY method
```

If `returned_signed_in / clicks` drops, the OAuth round-trip is broken on
that provider — likely a Clerk domain / redirect URL config issue.

**New vs returning** — `sign_up` marks a new account (once per
account); returning sessions are `$identify` without a `sign_up`. For
long-horizon cohorts prefer PostHog's native `$first_seen` / cohorts.

### Engagement — messaging

**Daily / weekly active senders** — trend on `message_sent`, aggregate =
unique users.

**Messages per chat** — one-shot interactions or real conversations?

```sql
SELECT
  properties.chat_id AS chat_id,
  count() AS messages,
  any(properties.agent_domain) AS agent
FROM events
WHERE event = 'message_sent'
  AND properties.chat_id IS NOT NULL
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY chat_id
ORDER BY messages DESC
```

Histogram the `messages` column. A median of 1 is a red flag — either the
answer doesn't invite a follow-up, or the agent errors on turn 2.

**New-chat starts per day** — picking up old threads, or starting fresh?

```sql
SELECT
  toDate(timestamp) AS day,
  countIf(properties.is_new_chat = true)  AS new_chats,
  countIf(properties.is_new_chat = false) AS continued_chats
FROM events
WHERE event = 'message_sent'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY day
ORDER BY day
```

**Turn shape** — which capabilities do turns actually exercise?

```sql
SELECT
  properties.produced_artifact AS made_artifact,
  count()                      AS turns,
  avg(toFloat(properties.duration_s))  AS avg_s,
  avg(toFloat(properties.tool_calls))  AS avg_tools
FROM events
WHERE event = 'turn_completed'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY made_artifact
```

Cross-cut with retention: do artifact-producing turns retain better?

**Failure rate on send**

```sql
SELECT
  toDate(timestamp) AS day,
  countIf(event = 'message_sent')   AS sent,
  countIf(event = 'message_failed') AS failed,
  failed / nullIf(sent, 0)          AS failure_rate
FROM events
WHERE event IN ('message_sent', 'message_failed')
  AND timestamp > now() - INTERVAL 14 DAY
GROUP BY day
ORDER BY day
```

Alert if `failure_rate > 0.02` for a day — usually upstream LLM outage or a
bad deploy.

**Retry / stop behaviour** — trends for `generation_stopped`,
`message_retried`, `message_failed`: retries ≈ failures means recovery;
retries ≫ failures means dissatisfaction.

### Activation funnels

**Gallery → first message**: `examples_shown` → `example_prompt_used` →
`message_sent` (origin = `example`).

**Time to first artifact** — the aha metric. Not a materialized event:
PostHog derives it — Trends on `artifact_completed` with the *first time
performed* aggregation, or a funnel `sign_up` → `artifact_completed` with
the *first time for user* filter. A client-side "first" flag would be
per-browser and re-fire for existing users on a new device.

**Follow-up chip acceptance**: `followup_accepted` ÷ `ui_action` where
`action = suggest`, broken down by `method` (click vs arrow). Same shape for
the ask card: `ask_answered` ÷ `ui_action{ask}`, with `ask_dismissed` as the
negative signal.

### Suggestions funnel

Funnel: `suggestion_category_selected` → `suggestion_prompt_clicked` →
`message_sent` (same session).

```sql
SELECT
  properties.category AS category,
  properties.prompt   AS prompt,
  count()             AS clicks
FROM events
WHERE event = 'suggestion_prompt_clicked'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY category, prompt
ORDER BY clicks DESC
LIMIT 50
```

Cross-reference low-converting prompts to prune `suggestions-data.tsx`.

### Chat & share mechanics

**Chat revisit rate** — trend: `chat_loaded`, unique users. Compare to
`message_sent` uniques — a low ratio means the chat list isn't being used.

**Share creation → view conversion**

```sql
SELECT
  share_path,
  any(creator)                         AS creator,
  maxIf(timestamp, event='share_created') AS created_at,
  countIf(event='share_viewed')        AS views,
  uniqIf(distinct_id, event='share_viewed' AND distinct_id != creator)
                                       AS external_viewers
FROM (
  SELECT
    event,
    timestamp,
    distinct_id,
    properties.share_path AS share_path,
    argMinIf(distinct_id, timestamp, event='share_created') OVER (PARTITION BY properties.share_path) AS creator
  FROM events
  WHERE event IN ('share_created', 'share_viewed')
    AND timestamp > now() - INTERVAL 60 DAY
)
GROUP BY share_path
ORDER BY views DESC
```

Shares with high `views` but zero `external_viewers` are the creator
testing their own link — exclude before celebrating virality. Filter
`properties.example = false` to separate organic shares from gallery
traffic.

**Share referrers**

```sql
SELECT
  properties.referrer AS referrer,
  count() AS views,
  uniq(distinct_id) AS unique_viewers
FROM events
WHERE event = 'share_viewed'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY referrer
ORDER BY views DESC
```

Null referrers are direct-link opens (iMessage, WhatsApp, copy-paste).

**Share failures** — trend on `share_view_failed` grouped by `error`.

### Plan / monetization funnel

Funnel insight: `plan_modal_opened` → `checkout_start` → `purchase`.
Break step 1 down by `source` (`agent_event` vs `user_menu` vs `url_param`).

**Which plan do people pick?**

```sql
SELECT
  properties.plan_name AS plan,
  properties.billing_period AS period,
  properties.payer_type AS payer,
  count() AS subscriptions
FROM events
WHERE event = 'purchase'
  AND timestamp > now() - INTERVAL 90 DAY
GROUP BY plan, period, payer
ORDER BY subscriptions DESC
```

**Abandoned checkouts** — cohort: fired `checkout_start` but no `purchase`
within 24h. Hot re-engagement targets.

**Paywall conversion** — does the agent's "you've hit the limit" moment
convert better than browsing?

```sql
SELECT
  properties.source AS source,
  count() AS opens,
  uniq(distinct_id) AS users,
  countIf(distinct_id IN (
    SELECT distinct_id FROM events
    WHERE event = 'purchase'
      AND timestamp > now() - INTERVAL 7 DAY
  )) AS converted
FROM events
WHERE event = 'plan_modal_opened'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY source
ORDER BY opens DESC
```

`paywall_shown.reason` splits the forced opens further (`limit` vs
`plan_required`).

**Agent UI actions by kind**

```sql
SELECT
  properties.action AS action,
  count()           AS fires,
  countIf(properties.handled = false) AS unhandled
FROM events
WHERE event = 'ui_action'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY action
ORDER BY fires DESC
```

`unhandled > 0` means an agent is emitting a `ui` action the client hasn't
been taught yet.

**Close-method distribution**

```sql
SELECT properties.method AS how_closed, count()
FROM events
WHERE event = 'plan_modal_closed'
GROUP BY how_closed
```

`dismiss > select` by 10× means the pricing page isn't landing.

### Voice

**Mic adoption** — unique users of `mic_started` ÷ unique users of
`message_sent`.

**Share of messages by origin**

```sql
SELECT
  properties.origin AS origin,
  count()           AS messages,
  uniq(distinct_id) AS users
FROM events
WHERE event = 'message_sent'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY origin
ORDER BY messages DESC
```

`origin='voice' / total` is real voice adoption (`mic_started` only says
they tried). If `mic_started` is frequent but `origin='voice'` rare,
transcription is producing empty strings — cross-check `mic_transcribed.empty`.

**Transcription quality proxy**

```sql
SELECT
  countIf(properties.empty = true)  AS empty,
  countIf(properties.empty = false) AS transcribed,
  avgIf(toFloat(properties.audio_ms), properties.empty = false)      AS avg_audio_ms,
  avgIf(toFloat(properties.transcribe_ms), properties.empty = false) AS avg_transcribe_ms
FROM events
WHERE event = 'mic_transcribed'
  AND timestamp > now() - INTERVAL 14 DAY
```

Add `GROUP BY properties.engine` to compare the service with OpenAI, and to see how often the
service fell back (`engine = 'openai'` on an agent that sets `TRANSCRIBE_URL`).

**Mic failure breakdown** — stack `mic_permission_denied`, `mic_cancelled`,
`mic_transcription_failed`: friction at OS permission, UI intent, or
backend.

### Files

**Attachments vs files panel**

```sql
SELECT
  properties.context AS ctx,
  count()            AS uploads,
  uniq(distinct_id)  AS unique_users
FROM events
WHERE event = 'file_uploaded'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY ctx
```

**File-type mix**

```sql
SELECT
  properties.file_type AS mime,
  count()
FROM events
WHERE event = 'file_uploaded'
GROUP BY mime
ORDER BY 2 DESC
LIMIT 20
```

**Upload failure rate**

```sql
SELECT
  toDate(timestamp) AS day,
  countIf(event='file_uploaded')      AS ok,
  countIf(event='file_upload_failed') AS fail,
  fail / nullIf(ok + fail, 0)         AS rate
FROM events
WHERE event IN ('file_uploaded', 'file_upload_failed')
GROUP BY day
ORDER BY day
```

### Cross-agent discovery

Funnel: `explore_opened` → `explore_agent_clicked`.

```sql
SELECT
  properties.agent_domain AS discovered_from,
  properties.agent_slug   AS discovered_to,
  count()                 AS clicks
FROM events
WHERE event = 'explore_agent_clicked'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY discovered_from, discovered_to
ORDER BY clicks DESC
```

### Preferences

**Dark-vs-light across the fleet** (super property, so representative):

```sql
SELECT
  properties.theme AS theme,
  count()          AS events,
  uniq(distinct_id) AS users
FROM events
WHERE timestamp > now() - INTERVAL 14 DAY
GROUP BY theme
```

**Language mix per agent**

```sql
SELECT
  properties.agent_domain,
  properties.language,
  uniq(distinct_id) AS users
FROM events
WHERE event = 'message_sent'
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY 1, 2
ORDER BY 1, 3 DESC
```

**Toggle direction** — heavy correction of one language means
default-detection is wrong:

```sql
SELECT
  properties.to     AS switched_to,
  properties.source AS where,
  count()
FROM events
WHERE event IN ('theme_changed', 'language_changed')
  AND timestamp > now() - INTERVAL 30 DAY
GROUP BY switched_to, where
ORDER BY 3 DESC
```

### Business health dashboards

A useful starter dashboard per agent:

- Trend: DAU (unique `message_sent` senders)
- Trend: messages per day, broken down by `user_is_paid` and `org_is_paid`
- Funnel: `sign_up_start` → `sign_up` → `first_agent_use` → `artifact_completed` (first time for user)
- Funnel: `plan_modal_opened` → `checkout_start` → `purchase`
- Rates: `followup_accepted`/`ui_action{suggest}`, `ask_answered`/`ui_action{ask}`
- Table: top 10 `suggestion_prompt_clicked` prompts
- Table: shares created + views last 30 days (see Share query above)
- Retention: weekly, based on `message_sent`
