# Transcribe

**Since 2027-01-01 the tool and the mic are heard apart.** The `Transcribe` tool calls a deployed Cycls function,
`cycls-transcribe` (`examples/functions/transcribe.py`: tinyasr on CPU), by name as `read` calls the parser. The
microphone stays on the speech API, with the GPU service behind it. All below the next section is the record of
the engines the tool used before, which are now the mic's alone; `names` go to the function, `speakers` only
relabels a transcript the speech API wrote.

## Set from the SDK (2027-01-02)

`LLM.transcribe(...)` names what hears the tool and `Web.voice(...)` what hears the mic, in the same shape
(`vendor/model`, `base_url`, `api_key`). `Web.voice`, when set, is the mic's only engine: the environment's engines
are read only without it. `transcribe/services.py` holds what both can name: a deployed function (`cycls/<name>`), the
speech API the mic already had, and a second service (`transcribe/humain.py`), here against the function:

| | the service | the function |
|---|---|---|
| Saudi with English words (45 clips): WER | 14.8 % | 39.4 % |
| Gulf + Omani dialect (4 clips): CER | 7.0 % | 7.7 % |
| English: WER | 2.7 % | 3.9 % |
| A 17-minute recording | 7 s | about a minute |
| Speakers | yes | no |
| Another language | nonsense, or nothing | named, nothing written |
| Where the recording goes | to the service | stays with us |

Its quick route takes 3 minutes of mp4, mp3, wav, flac or aac; anything longer, webm and ogg (Firefox), and the tool,
which wants the voices, go as a job (up to 4 hours, 2 with voices), whose result the service clears once read. A key
is allowed 5 requests a second and 60 a minute, shared by every agent that uses it.

## The function: tinyasr on CPU

tinyasr (Apache-2.0, pinned to `c2e03f26` and built from source in the image): int4 models of about
30 MB a language, one language a pass. It has no automatic mode, so the function adds one.

**Finding the language.** `tinylid`, its detector, gives each language a share, over up to eight half-minutes of speech spread over
the recording. The likeliest is the wrong rule: English words pull Arabic speech to `en`, `ur`, `am`. But speech in
any other language gives `ar` almost nothing (at most 0.025, over 631 clips in 15 languages). So: Arabic when its
share is 0.03 or more and at least a sixth of English's; else English; else the language is named and nothing is
written. Right on single clips of about 6 s (a longer recording has more to go by):

| | likeliest | the rule |
|---|---|---|
| Egyptian with English words (300) | 225 | 284 |
| Saudi with English words (300) | 295 | 300 |

**A change of language.** A pass leaves out speech in another language without a word. So each gap of 1.5 s or more
with speech in it is heard again on its own, in the language it sounds like; what still gives no words is `unheard`,
with its times. Arabic, English, Arabic in one file: English errors 100 % → 3 %.

**Accuracy** (the 22 clips below, scored the same way, through the function, language not given): Arabic WER / CER
14.8 / 5.3 %, English WER 3.9 %. Alone: Gulf + Omani dialect CER 7.7 % (the speech API 7.5, our Cohere model 9.0), MSA 4.4 %.

**English inside an Arabic sentence is its weak side**: spelled in Arabic letters («كود ريفيو»), sometimes misheard
(feature → «فيوتشر»). On Perle-ai/ASR_Code_Switch (300 clips each, arXiv 2605.19069) WER is 37 % on Saudi and 50 % on
Egyptian, language found by its own detector; the paper gives the speech API 21.3 % and 13.1 %. The Arabic words around
them are right 86 % of the time on Saudi. The reply tells the model to write such words in English when it quotes them.

**Limits.** 100 MB (the file is sent whole, held in the agent's memory) and 3 hours. No speakers.

## Before: the engines that are now the mic's

Speech in, text out, for every Cycls agent: a recording in the workspace (the `Transcribe` tool) or the
chat microphone, written down by a shared service on our GPUs. Strong on Gulf Arabic first, MSA and
English next; other languages work too.

Status (2026-10-20): built, tested, and **deployed to dev with Cohere's model**
(key and URL in
`~/.cycls/cycls-transcribe-dev.env`). On cycls-video's 22 real-speech clips, through the same service:

| | Whisper turbo | Cohere Transcribe Arabic |
|---|---|---|
| Arabic, all: WER / CER | 21.2 % / 7.8 % | 16.0 % / 4.8 % |
| Gulf + Omani dialect (4 clips): WER / CER | 30.2 % / 13.8 % | 26.3 % / 9.0 % |
| English: WER | 3.1 % | 2.8 % |

On dialect Whisper writes MSA («عشان» → «لكي», «ما يجي» → «لا يأتي»); Cohere writes what was said.
The go/no-go target (Gulf CER 12 % or less) is met; the dialect set is small (4 clips, about 2 minutes),
so real recordings of ours are the next check. Through the SDK a 30 s Emirati voice note (m4a) is
transcribed and saved in 7.5 s; the mic's path answers a 12 s webm in 2.4 s (both measured on the
Whisper deploy; Cohere's speed is the same). Branch `feat/audio-transcription`; the service is its
own repo, https://github.com/Cycls/cycls-transcribe (private).

**On super-dev** since 2026-10-20 (`super-dev-00096-hhp` = SDK `850a1d0e`, with the dev service's
`TRANSCRIBE_URL` / `TRANSCRIBE_SECRET` in its `.providers.env` and `Transcribe` in its tools). Checked in
the app (Cycls org, Personal): an 85 s Emirati voice note attached with "transcribe it, then a short
summary in Arabic" → the model called `transcribe` by itself (20 s, a cold listener), saved
`attachments/065ef7fd-voice-note.transcript.md`, and summarised all three topics right (it noticed
they were unrelated clips); the turn took 50 s and $0.13, no errors. The microphone's route on the
same site: the same recording through `POST /transcribe` in 5.2 s, `engine: cycls`, Arabic.

**The service in production** since 2026-10-20 (`cycls-transcribe`,
key and URL in
`~/.cycls/cycls-transcribe-prod.env`; the real-speech check gives dev's numbers), and **super-dev on it**
(`super-dev-00097-fkx` = SDK `0f42f188`; `.providers.env` points at production). Checked again in the
app: a 53 s WhatsApp-style ogg (Omani dialect + MSA) asked in Gulf Arabic → `transcribe` (19 s, a
cold listener), the transcript with times and the dialect as said, the points right, the reply in
Gulf Arabic; the turn 44 s, $0.08, no errors. The mic's route: 3.4 s, `engine: cycls`. Production's
ledger shows the Cycls organisation's 2 jobs (106 s of audio, 17 GPU seconds).

## Two engines (since 2026-10-20)

After a comparison of providers on the same 22 clips (the team doc "Arabic speech-to-text: providers
compared"; cycls-transcribe `docs/quirks.md`), the tool and the mic take either engine:

| | the speech API | cycls-transcribe (Cohere) |
|---|---|---|
| Gulf dialect, character errors | 7.5 % | 9.0 % |
| MSA clean / noisy | 6.3 % / 5.0 % | 2.2 % / 3.2 % |
| English, word errors | 1.9 % | 2.8 % |
| Cost | $0.22 per audio hour | ~$0.035 per audio hour + idle GPU (~$0.035 a separate use after tuning); $0 unused |
| Speakers | yes | not yet |
| Data | the vendor's (US by default) | ours |

At our volume (far under the ~470 audio hours a month where our GPU pays for itself) the speech API is
cheaper and better on dialect, so super-dev hears first on the speech API (`TRANSCRIBE_ENGINE` set to it)
with the service behind it — live since `super-dev-00099-tpd` (SDK `88a4d569`). Checked in the app: a
55 s two-speaker recording (Emirati, then Omani) → `transcribe` in 4.2 s (19–20 s on a cold GPU of
ours), "who said what" written as Speaker 1 / Speaker 2 and told apart right, the whole turn 21 s; the
mic's route 4.9 s, the speech API, no GPU warm-up; our service's ledger untouched by either. The
service was tuned the same day (a listener stops 1 minute after its last part, 2 cores / 12 GiB; the door
1 core / 2 GiB / 5 minutes): dev and production redeployed, same accuracy. `client.engine()` / `fallback()` pick them; `hear_short()` is the mic's
router; its adapter turns the speech API's reply into our transcript shape (words with `speaker`, sentences
broken at a change of speaker, `speakers`); the tool's `[mm:ss] Speaker N:` lines come from that. `Web.voice`'s model is
only the mic's last resort, and a small one: the vendor's larger model returned only the first
sentence of clips with pauses.

## Allowance, names, speakers (2026-10-20)

- **Allowance** (`usage.py`): the speech API keeps no ledger of ours, so the SDK counts seconds of audio per
  organisation and per person per day (UTC) in the organisation's `.usage` store, whatever engine heard
  it; past `TRANSCRIBE_DAILY_HOURS_ORG` (24) or `TRANSCRIBE_DAILY_HOURS_USER` (6) the tool answers an
  Error and the mic 429, until midnight UTC. Checked before, charged the real length after (so one
  recording can run past it). A saved transcript read back costs nothing. Each transcription is a log
  line `level: "transcribe"` (engine, via tool|mic, audio_s, ms) for `cycls sql`.
- **Names** (`names` on the tool): sent to the speech API as `keyterms`, repeated form fields (a JSON list is
  refused), each under 50 characters and 5 words, none of `<>{}[]\`, at most 100 (past 100 the speech API bills a
  20 s minimum; key terms add 20 % to the hour). The service ignores them (Cohere's model takes none).
- **Speakers** (`speakers` on the tool): `{"1": "Khalfan"}` renames voices in the saved transcript
  (`speaker_names` in the words file) without hearing it again; a reply with unnamed voices says how.

## Why this model

Cohere Transcribe Arabic (07-2026; 2.07B parameters, BF16, Apache-2.0, gated on Hugging Face), self-hosted:

- Cohere's own figures (word error rate, lower is better): Gulf 24.4 against Whisper large-v3's 46.1;
  Najdi 26.2 / 45.0; Hijazi 16.2 / 30.6; Arabic–English mixed 27.8 / 36.9. First on the open Arabic
  leaderboard among models we could check (25.9 average).
- Our own baseline to beat, measured by cycls-video on real speech: Whisper large-v3-turbo, Gulf CER
  17.0% pooled (8.8–30.5% per clip; it writes MSA spellings), MSA CER 5.1%, English WER 3.1%.
- Self-hosted: no per-minute bill, no rate limit, nobody's audio leaves Cycls. Cohere's own API takes no
  m4a or webm and its production tier is a dedicated instance through sales.

What the model does not do, and what covers it:

| Gap | Cover |
|---|---|
| No timestamps | Our CTC aligner (wav2vec2 Arabic + English, from cycls-video) times every word |
| Invents words over silence and noise | The loudness gate in front and the guard behind (`listen.py`, from cycls-video) |
| No language detection | Whisper large-v3-turbo names it (11 of 11 on cycls-video's real speech) |
| Arabic and English only, here | Whisper writes every other language |
| At most ~35 s a piece | Windows of at most 24 s, cut at the quietest moment |
| No speakers | Not yet (pyannote community-1 later) |

## The service: cycls-transcribe

Copied from cycls-video's proven pieces (the loudness gate, windows, guard and halves heard again;
the aligner; the number reader; the job tokens; the door's key and hashed headers; the ledger).

- **Two GPU apps**: `cycls-transcribe-dev`, `cycls-transcribe`. Each has a **door** (CPU, FastAPI,
  the only secret `TRANSCRIBE_SECRET`) and **listeners** (`gpu=["L4", "A10G"]` — BF16 needs Ampere —
  no network, no access to the host, no secrets, at most 3, each stopping 5 minutes after its last part).
- **Decoding on the door**: our static ffmpeg (cycls-video's pinned build) as its own user with an
  empty environment, local files only (`-protocol_whitelist file`), audio demuxers only
  (`-format_whitelist`), stopped at 3 hours. Measured: m4a, mp3, ogg, opus, webm, flac, aac, wav, mp4,
  mkv, caf and amr all decode; a text file and a playlist naming a URL are refused.
- **Parts**: the samples go to a listener in parts of at most 5 minutes (9.6 MB; a restricted GPU input
  is at most 64 MiB), cut at the quietest 20 ms of each part's last 30 s. With `auto`, the first part
  names the language and the rest are heard in it; two parts at a time.
- **Routes**: `POST /v1/transcribe` (one request, up to 25 MB and 10 minutes, 504 `busy` past 110 s —
  the mic), `PUT /v1/assets/{sha}` in pieces + `POST /v1/jobs` + `GET /v1/jobs/{token}?wait=25`
  (long recordings), `POST /v1/warm`, `GET /v1/ledger`, `GET /health`.
- **Allowance**: per organisation 24 hours of audio a day, per person 6 (settings Dict overrides);
  past it, 429 with one sentence.
- **Output**: `{version, kind: "audio", language, duration, text, sentences, words: [{text, start, end,
  score}], engine, unheard?}` — the shape of a Video footage transcript.
- **Without Cohere's weights** (no deployment secret `cycls-transcribe-hf` at deploy) the image has Whisper
  only, and it writes Arabic and English too; `/health` says `"cohere": false`.

Deploy: `uv run python scripts/deploy.py dev` (creates the dev secret on first run and writes
`~/.cycls/cycls-transcribe-dev.env` with `TRANSCRIBE_URL` + `TRANSCRIBE_SECRET`; then 401 checks,
health, warm, a short recording and a job). Production only on the user's go.

## The SDK

- `cycls/_agent/transcribe/client.py`: `configured()`, the headers (the key; the organisation and
  the person as hashes, never raw ids), `short()` for the mic, `state` / `send` / `start` / `poll` /
  `wait` for a long recording, `warm()`. Retries only what is safe to repeat. Errors: `Unavailable`,
  `Busy` (the mic falls back), `OverAllowance`, `Refused`.
- `cycls/_agent/transcribe/tool.py`: the schema the model sees — `transcribe {path, language?: auto |
  ar | en, fresh?}`.
- `cycls/_agent/transcribe/run.py`: the executor. Sends the recording by its sha256 (remembered in
  `.cache/transcribe/shas.json`), hears it as a job (the token kept per chat; "still transcribing, call
  again" past 300 s), writes `<name>.transcript.md` (paragraphs with `[mm:ss]`) and `<name>.words.json`
  (with `sha` and `clip`) beside the recording, both as versions. The same bytes again → the saved
  transcript, no GPU; a corrected words file is kept; `fresh` hears it again.
- `tools/__init__.py`: offered when `TRANSCRIBE_URL` is set and the author lists `Transcribe`.
- `harness/main.py` `_ingest`: an attached recording (mp3, m4a, wav, ogg, opus, flac, aac, …) points the
  model at the tool; a clip (mp4, mov, webm) goes to Video's `footage` when Video is on (the note names
  Transcribe for its words alone), and to Transcribe when it is not.
- The mic: `POST /transcribe` uses the service when configured (`Web.voice` with a 45 s cut when a key is set
  behind it, 130 s without); `POST /transcribe/warm`; `config.voice_warm` tells the browser to warm a
  listener as recording starts; `mic_transcribed.engine` says which engine heard it. The mic sends no
  language: Whisper names it (the app's language would be wrong for an Arabic interface spoken to in
  English).

## Open

1. Real recordings of ours (voice notes, calls, a meeting, mixed Arabic–English) with correct text:
   `scripts/speech_check.py dev --own DIR` (each `<name>.<ext>` beside `<name>.txt`).
2. The Hugging Face token was pasted into a chat on 2026-10-20: rotate it, then update the deployment secret
   `cycls-transcribe-hf` (it is read at build time only).
3. A press of the real microphone button in the app (the route is checked; the button needs a person).
4. Other agents (the production `super`): `Transcribe` in their tools and the production service's
   `TRANSCRIBE_URL` / `TRANSCRIBE_SECRET` in their env; the SDK change has to reach the SDK they run.
   Docs at docs.cycls.com.
5. Later: speakers, subtitles from `words`, Video's footage on the same service, live transcription.
