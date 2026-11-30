"""The Video tool as the model is given it.

Every request carries the SHORT form (about 870 characters): what Video is for, that `guide`
comes first and its skills next. The contract (how a composition is written, fetched from the
service and verified, contract.py) joins the description from the first Video call of a chat on:
the harness swaps the tool through tools/ondemand.py, read back from the transcript each turn.

Unlike Design's on-demand form, a call made before the guide is never discarded: losing a
composition costs minutes of writing. It runs, and its reply says the instructions are now loaded.
"""
import contextvars

from .skill import SKILLS, catalog as _skill_catalog

# What the model was shown when it made a call: True the whole tool, False the short form (the
# harness swaps it in after this call), None when no harness swaps it (a custom loop): then `guide`
# answers with the instructions themselves.
VIDEO_LOADED = contextvars.ContextVar("video_loaded", default=None)
ACTIONS = ("guide", "write", "edit", "template", "look", "render", "restore", "voice", "music", "footage", "cut",
           "subtitles", "dub", "editor", "lottie", "motion", "skill", "kit", "film")
# Has this chat loaded the tool's skills? Set by the loop before its tools run; a first save without
# them says which to load. Unset (a test, a caller with no chat) counts as loaded: nothing is said.
VIDEO_SKILLED = contextvars.ContextVar("video_skilled", default=True)

_PURPOSE = (
    "Video: make short videos that move — explainers, reels and stories, announcements, animated stats and "
    "charts, a deck or design made a video, on-screen text and captions — with a voice-over in Arabic "
    "or English and music when the person wants sound. It also cuts the person's own clips (an interview, a "
    "phone video) and stock footage, captioned from what is said. "
    "Stills, posters, slides and documents are Design. "
    "Each video is one file, videos/<name>.video.html; `render` makes videos/<name>.mp4 and opens it for the user."
)

_SHORT = _PURPOSE + (
    "\n\nSHORT form: how a video is written is not in it. Call {\"action\": \"guide\"} first (it loads them and "
    "warms the renderer), then its skills in one call, {\"action\": \"skill\", \"skill\": [\"video-direction\", "
    "\"motion-design\", <kind>]} (kinds and styles: " + ", ".join(n for n in SKILLS if n not in ("video-direction", "motion-design"))
    + "), then write the video."
)

_ACTIONS_TEXT = """ACTIONS
- guide: load these instructions (done) and start the renderer; lists the formats, fonts and the videos already here.
- skill {skill: [names]}: load this tool's skills — the craft of a video that looks made by a studio, not a template: its story and look, how things move, and each kind of video. Before writing a new video, load video-direction, motion-design and the skill for its kind, in ONE call: {"action": "skill", "skill": ["video-direction", "motion-design", "promo-reel"]}. They stay with the chat; nothing is made. The skills:
""" + _skill_catalog() + """
- write {name, html}: save the whole composition as videos/<name>.video.html and check it. When the workspace has a brand kit (the guide names it), every video uses its colours, fonts and logo unless the person asks otherwise. Or {name, path} to adopt a composition you wrote with the editor. Saved even when the checks find errors.
- edit {name, changes: [{old, new, all?}]}: exact find and replace in the saved composition; every change applies or none does. Same checks as write. Prefer it to rewriting the whole file.
- template {name, template, vars}: make the composition from one of the templates above with your words, numbers and images (the brand kit fills the colours and fonts you leave out), then the same checks as write.
- look {name, at?: [seconds], zoom?, size?}: the frames at those times (up to 9), zoom a CSS selector or "x,y,w,h" to look closely; size: one of the video's sizes alone (SEVERAL SIZES above). With no times, the file on disk is checked again.
- render {name, quality?: "final" | "draft", fps?: 30 | 60}: the MP4 (at 30 fps by default: a final of up to 30 s where something moves fast is drawn with motion blur, as a camera sees it; fps 60 only when the person asks for 60 fps, or for a screen recording or a UI demo: smoother, no blur, twice as long to render), videos/<name>.mp4 (and videos/<name>.<size>.mp4 for each other size the root lists), opened for the user; when something is said in it, subtitle files beside it (videos/<name>.srt and .vtt, and videos/<name>.<lang>.srt and .vtt for each language it is translated into). Refused while the checks report errors. It takes a minute or two; if the reply says it is still rendering, call render again to collect it — never start over. For "a vertical version" or more platforms, add the sizes to the root's data-sizes (SEVERAL SIZES) and render again rather than writing a second file.
- subtitles {name} then {name, to, lines}: what is said in the video, in another language. The first call lists its sentences, numbered; translate them yourself and send them back in order with the language code (to: "ar", "en", …). The translation is kept with the words and follows the cut. It makes subtitle files (videos/<name>.<to>.srt and .vtt, beside the MP4: a captions track platforms take, nothing on the picture), captions on the video (the data-cap-lang box in the instructions; the reply gives the line), and a dub. When the person asks for subtitles or captions in a language, give them the files, and put the translation on the video too when the video shows captions or they ask for it there.
- dub {name, to, lines?}: the video said in another language — to: "ar" (Standard Arabic), "ar-SA" (Arabic in the Saudi voice: use it whenever the person asks for Saudi) or "en" — made as a new video, videos/<name>-<to>.video.html: each sentence spoken in that language where the original says it (sped up a little when it runs long), a voice-over replaced, a person's own voice in footage kept quietly under, the captions in the new language. It needs the translation kept with the words: the first call lists the sentences and how long each is said; translate each FOR SPEAKING, about as long as the original, and call dub again with lines (one string per sentence, in order). The reply says which sentences were sped up and which do not fit even so: shorten those and call dub with all the lines again. On-screen titles are not translated for you: translate them with `edit` on the new video, then look and render it. The dub's voice is a built-in voice (Standard Arabic, or Saudi with to: "ar-SA"), never the person's own: say so if they might expect it.
- editor {path} or {name}: open the video editor for the person. With path (a clip of theirs: MP4, MOV, WebM), the clip is made ready and videos/<name>.video.html is written holding the clip alone, whole (its first 10 minutes when longer), and opened in the editor, where they trim it, cut parts out, split it, set its volume, fix or cut words in its transcript, cut its pauses, add captions, a text, music, or a picture, logo or clip from their files, make other sizes, ask for a translation, and render it; the same clip again opens the same video. Use it when the person wants to edit a clip themselves, rather than writing a video for them. With name, a video already here opens in the editor.
- restore {name}: put back the version before the last save.
- voice {name, text, voice?: "default" | "saudi" | "brand", language?: "ar" | "en", speed?: 0.75-1.25}: read the script aloud (speed below 1 reads slower: 0.85 is calm; use it when the person asks for a slower voice) as videos/voice/<name>.m4a, with when each sentence and word is spoken; the reply gives the <audio> line to use. Call it before writing the scenes. The same name and text again is the same take; a changed text replaces it (the old take kept as a version). If the reply says it is still reading, call it again to collect it.
- kit {sample?, speaks?, music?, intro?, outro?, folder?}: set the brand's video kit, kept in brand/brand.yaml and used by every video for the brand: its own voice (sample: the workspace path of 10-30 s of one person speaking clearly, no music; speaks: standard or saudi). A voice needs its owner's consent IN THEIR OWN WORDS: the first call with a sample keeps nothing and gives the question to ask; ask it, END YOUR TURN, and call kit again after the person replies: it keeps the voice only if their own reply agrees. Never answer for them, never use a voice taken from a video or someone else's recording. Its music (mood words or track ids), intro (logo: every video opens on the logo; none by default), outro (logo, the default: every video ends on it) and folder (the brand's own clips, used before stock). Use it when the person asks for their voice, music or logo in every video. voice {voice: "brand"} then reads in that voice.
- film {name, style, shots, end, type?, sound?, music?, seconds?, size?, product?, agreed?, redo?}: a short film from DESIGNED PICTURES, when the guide says they are on: you write a storyboard (what is seen, what is said) and the pictures, their movement, the placing of the words, the cuts on the beat and the sound are made for you, as a composition you can then `edit`. For a promo, a launch, a greeting or a brand film with NO footage of its own: offer it to the person in one line first (the pictures are AI-made), and load the skill film-direction before writing the storyboard. Call it with the whole storyboard; it asks for the person's yes when it has none (agreed: their own words, when they already said they want AI or designed pictures). The same name again goes on from where it stopped, remakes only a shot whose see changed or that redo names, and re-edits changed words without a new picture. Pictures cost money: never call it again just to look.
- music {query?, length?}: the library's tracks for a mood or a few words, the best fit first, each with the id to use as src="music:<id>", its beat and good places to start, on the beat; the reply names a pick and its start. Its moods: calm, upbeat, tech, corporate, inspiring, playful, warm-acoustic, minimal-piano, middle-eastern (the look names the ones that suit it). With length (the video's seconds) the pick starts where the track covers the video, and the reply gives its beat grid: scene lengths on the beat and where to end on a bar. ONE call: take the pick (you cannot hear the tracks, so searching again tells you nothing new).
- lottie {query}: the animation library's accents and animated emoji for a few words ("check", "underline", "confetti", "fire emoji"), each with the id to use as data-lottie="lottie:<id>", its length, its shape and whether it loops (ANIMATIONS in the instructions).
- motion {name, piece, start, vars}: put a motion piece into the saved video at `start` seconds (MOTION PIECES in the instructions): piece "lower-third" (vars {name, role?, place?: "high"}: it sits just above two lines of captions; place "high" puts it in the upper part of the frame when a scene's own text sits low), "logo-reveal" ({logo?, title?}), "chart" ({kind: "bars" | "donut", title?, items: [{label, value}], suffix?}), "kinetic-title" ({text}) or "end-card" ({line?: the call to action, logo?, name?, link?, extend?}: how the video signs off, in the look's own card, after the last scene — no start needed; the video gets that much longer and the logo, name and website come from the brand kit; a video whose length is set (the person asked for 6 seconds) keeps it with extend: false, the card then covering its last seconds — use the piece either way, rather than building a card by hand) or "note" ({text: the line as said, its key words starred, style: "highlighter" | "marker" | "red-pen" | "impact" | "spec", mark_at?: when the starred words are said, label?: for spec}: a line over someone speaking, its key words marked as they are said); vars may also set accent, background, font and duration. The brand kit fills the accent, the font and the logo you leave out; with no kit, the piece takes the video's own accent and dark colour. The same checks as write; the reply names the piece's id.
- footage {path} or {stock: "a few words" | ["a few words", …], pick?, orientation?}: make a clip ready for video — one of the person's, by its workspace path (MP4, MOV, WebM; up to 512 MB and 10 minutes: a longer one is cut first, with cut), or a stock clip found for those words and saved in the workspace. Several stock clips go in ONE call, as a list of up to 4 searches ({"stock": ["barista pouring latte", "coffee beans roasting", "cafe interior morning"]}): they are fetched and made ready side by side, and the reply describes each. One search per shot the video needs (a 15 s reel: three or four), all in that one call; then write with what came back: a clip near enough is trimmed, pushed or cropped into place, and the look grades them to match. Search again only for a shot that is plainly wrong (another subject, a watermark, words burnt in). The reply is what you cannot see or hear: the clip's length and shape, where its shots change, a sheet of its frames, what is said in it sentence by sentence with times, the <video> line to use, and whether a face in it can be followed (data-reframe). Call it before writing a video that uses the clip; calling it again for the same clip is free. A long clip takes a minute or two: if the reply says it is still sending or reading, call footage again with the same path. With as: "reference" (and brief, what they want made from it) a video the person gave you to say "make one like this" is read shot by shot (what is on screen, the words, the layout, how it moves, the hook and pace, the closest look) for you to rebuild in their brand, words and pictures, never using its frames. With tidy: true the reply also gives the clip tidied — its long pauses cut, every word kept — as <video> pieces to put back to back: use it when the person asks to tighten, clean up or shorten a talking clip.
- cut {path, parts: [{from, to, name}]}: the moments of a clip too long to use whole (an hour's YouTube video), each cut out as a clip of its own, videos/footage/<name>.mp4, and made ready as footage makes a clip ready: the reply describes each (its sheet, what is said in it and when). Up to 6 parts in one call, each at most 10 minutes; from and to as the clip runs (seconds, mm:ss or h:mm:ss), with 10–20 s of room either side to trim in the composition. A part begins on a key frame, a second or two before its from.

A reply shows lint errors with their fixes, or the browser check and ONE sheet of frames, each labelled with its time, the pieces of footage as you placed them, and the sound map when there is sound. Look at the sheet before you render. An `edit` that only changes words and inline styles of elements already there is quicker: lint and a frame of each scene it touched; the browser check it skips runs beside the render, whose reply says what it found.

THE PERSON'S EDITS
The person can open a video in the editor (Edit on the canvas) and change it by hand, and add captions, a text or library music, cut pauses or words, or set the other sizes from it; their saves are kept as versions. When they select something there and ask you, their message carries a line such as [Selected in videos/launch.video.html at 4.2 s: title (h1) "Ready when you are"]: the video, where the playhead was, and each selected element by its id or name, its tag and its text. Change that element (find it by its id in the file) and keep what they did by hand. After they edit, read the file before you `edit` it: a save from the editor writes the file afresh, so text you remember may no longer match exactly."""


def _schema():
    return {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(ACTIONS),
                   "description": "guide (first), skill (the craft: load before writing a new video), film (a short film from designed pictures), write, edit, "
                                  "template, look, render, subtitles, dub, restore, voice, music, footage, cut (moments "
                                  "of a clip too long to use whole), lottie, motion, "
                                  "editor (the person edits a clip or a video by hand), kit (the brand's video kit)."},
        "skill": {"type": ["string", "array"], "items": {"type": "string"},
                  "description": "skill: the skills to load, in one call — " + ", ".join(SKILLS) + "."},
        "name": {"type": "string",
                 "description": "The video's name: videos/<name>.video.html, rendered to videos/<name>.mp4. "
                                "Lowercase words and hyphens, e.g. launch-reel."},
        "html": {"type": "string", "description": "write: the whole composition, a full HTML document."},
        "path": {"type": "string",
                 "description": "write: a composition already in the workspace to adopt instead of passing html. "
                                "footage, cut and editor: the clip's workspace path, e.g. uploads/interview.mp4."},
        "parts": {"type": "array", "items": {"type": "object", "properties": {
            "from": {"type": ["string", "number"]}, "to": {"type": ["string", "number"]}, "name": {"type": "string"}}},
                  "description": "cut: the moments to cut from a long clip, up to 6, each at most 10 minutes: "
                                 "from and to as the clip runs (seconds, mm:ss or h:mm:ss), name for its file."},
        "changes": {"type": "array", "description": "edit: exact replacements, applied in order.",
                    "items": {"type": "object", "properties": {
                        "old": {"type": "string", "description": "Text that occurs exactly once (or set all)."},
                        "new": {"type": "string"},
                        "all": {"type": "boolean", "description": "Replace every occurrence."},
                        "line": {"type": "integer", "description": "When the old text occurs more than once: the "
                                                                   "line of the one you mean (an error lists them)."}},
                        "required": ["old", "new"]}},
        "template": {"type": "string", "description": "template: which template (they are listed in the instructions)."},
        "vars": {"type": "object", "description": "template: its variables, as the instructions list them. "
                                                  "motion: the piece's (name, role, title, items, text, accent, …)."},
        "piece": {"type": "string", "enum": ["lower-third", "logo-reveal", "chart", "kinetic-title", "end-card", "note"],
                  "description": "motion: which piece."},
        "start": {"type": "number", "description": "motion: when the piece starts, in seconds."},
        "speed": {"type": "number", "description": "voice: 0.75 (slower) to 1.25 (faster); 0.85 reads calmly."},
        "at": {"type": "array", "items": {"type": "number"},
               "description": "look: times in seconds, up to 9."},
        "zoom": {"type": "string", "description": "look: a CSS selector or x,y,w,h to look at closely."},
        "size": {"type": "string", "enum": ["vertical", "portrait", "square", "wide"],
                 "description": "film: its shape (vertical when left out). look: one of the video's sizes (its main size, or one in the root's data-sizes) alone."},
        "quality": {"type": "string", "enum": ["final", "draft"],
                    "description": "render: final (default) or draft (faster, larger file, softer)."},
        "fps": {"type": "integer", "enum": [30, 60],
                "description": "render: 30 (default; a final up to 30 s with fast moves carries motion blur) for promos, footage, motion graphics and talking; 60 only when the person asks for it, or for a screen recording or a UI demo."},
        "text": {"type": "string", "description": "voice: the script to read aloud; figures, prices and dates are read out."},
        "voice": {"type": "string", "enum": ["default", "saudi", "brand"],
                  "description": "voice and dub: default (any language) or saudi (Saudi dialect). voice also: brand (the "
                                 "brand kit's own voice, when the guide names one)."},
        "sample": {"type": "string", "description": "kit: the workspace path of the brand's own voice (M4A, MP3 or WAV, "
                                                    "10-30 s of one person speaking clearly, no music); none removes it."},
        "speaks": {"type": "string", "enum": ["standard", "saudi"],
                   "description": "kit: how the brand's voice speaks: standard (Standard Arabic, English) or saudi."},
        "consent": {"type": "string", "description": "kit, outside a chat only: the owner's agreement. In a chat the "
                                                     "person's own reply to the consent question is what is kept."},
        "music": {"type": "string", "description": "film: its music, a mood in a word or two, a track id, or none. kit: the brand's "
                                                   "music, mood words or track ids (music with no query starts from it)."},
        "intro": {"type": "string", "enum": ["none", "logo"], "description": "kit: logo opens every video on the logo."},
        "outro": {"type": "string", "enum": ["logo", "none"], "description": "kit: logo ends every video on the logo."},
        "folder": {"type": "string", "description": "kit: a workspace folder of the brand's own clips, used before stock."},
        "language": {"type": "string", "enum": ["ar", "en"],
                     "description": "voice: the script's language, when not plain from it. footage: the language spoken "
                                    "in the clip, when you know it."},
        "query": {"type": "string", "description": "music: a mood — calm, upbeat, tech, corporate, inspiring, playful, "
                                                   "warm-acoustic, minimal-piano, middle-eastern — or a few words. lottie: a few "
                                                   "words, e.g. checkmark, confetti, fire emoji."},
        "length": {"type": "number", "description": "music: the video's length in seconds, for the pick's start and its beat grid."},
        "as": {"type": "string", "enum": ["reference"],
               "description": "footage: \"reference\" reads a video the person gave you to say make one like this: "
                              "its shots described, to rebuild for them (never put in the video)."},
        "brief": {"type": "string", "description": "footage with as reference: what the person wants made from it."},
        "stock": {"type": ["string", "array"], "items": {"type": "string"},
                  "description": "footage: a few words to find a stock clip, e.g. waves at sunset; or a list of up to 4 "
                                 "such searches to fetch several clips in ONE call, side by side."},
        "pick": {"type": "integer", "description": "footage with stock: which result to fetch (0 is the first)."},
        "orientation": {"type": "string", "enum": ["landscape", "portrait", "square"],
                        "description": "footage with stock: the shape of clip to look for — the video's own: portrait for "
                                       "a vertical video (Reels, TikTok, Shorts), landscape for a wide one. A wide clip "
                                       "cropped into a vertical video is enlarged almost twice and looks soft. Left out, "
                                       "the shape of the video this chat is making."},
        "tidy": {"type": "boolean", "description": "footage: also give the clip with its long pauses cut, as pieces."},
        "style": {"type": "string", "description": "film: one paragraph for every shot: the place, the one light, the colours, the lens, the mood (English)."},
        "shots": {"type": "array", "description": "film: 4 to 6 shots in order; the last is the end.", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "see": {"type": "string", "description": "What the picture shows, as a photographer is told it (English, 2-4 sentences)."},
            "word": {"type": "string", "description": "The one or two huge words; *so* for the part in the accent colour. Most shots have none."},
            "line": {"type": "string", "description": "One short line under the word."},
            "move": {"type": "string", "enum": ["still", "reveal", "offer", "push", "pull", "drift", "rise"]},
            "steam": {"type": "boolean"}, "pour": {"type": "boolean"}, "beats": {"type": "integer"}}, "required": ["see"]}},
        "end": {"type": "object", "description": "film: what the last shot closes on.", "properties": {
            "name": {"type": "string"}, "line": {"type": "string"}, "link": {"type": "string"}}},
        "type": {"type": "string", "enum": ["heritage", "classic", "modern", "bold", "friendly", "loud"], "description": "film: how its words are set."},
        "sound": {"type": "string", "enum": ["gulf", "soft", "big", "none"], "description": "film: the sounds on its words and cuts."},
        "seconds": {"type": "number", "description": "film: how long, when the person says."},
        "product": {"type": "string", "description": "film: the workspace path of the person's own product photo, to show the real one."},
        "agreed": {"type": "string", "description": "film: the person's own words agreeing to AI or designed pictures, quoted exactly."},
        "redo": {"type": "array", "items": {"type": "string"}, "description": "film: ids of shots to make another picture of."},
        "to": {"type": "string", "description": "subtitles: the language code of the translation, e.g. ar or en. "
                                                "dub: ar (Standard Arabic voice), ar-SA (the Saudi voice) or en."},
        "lines": {"type": "array", "items": {"type": "string"},
                  "description": "subtitles and dub: the translation, one string per sentence listed, in order."},
    }, "required": ["action"]}


_SHORT_TOOL = {"type": "custom", "name": "video", "description": _SHORT, "input_schema": _schema()}
_full_cache = {}


def full_description(contract_text):
    return f"{_PURPOSE}\n\nHOW A VIDEO IS WRITTEN (contract)\n{contract_text.strip()}\n\n{_ACTIONS_TEXT}"


def video_tool(loaded=False, contract_text=None):
    """The tool as a chat carries it: short until the chat uses Video, then whole. The whole form
    is the same dict for the same contract, so the prompt cache holds across turns."""
    if not loaded:
        return _SHORT_TOOL
    if contract_text is None:
        from .fallback import FALLBACK
        contract_text = FALLBACK["text"]
    if contract_text not in _full_cache:
        _full_cache.clear()
        _full_cache[contract_text] = {"type": "custom", "name": "video",
                                      "description": full_description(contract_text), "input_schema": _schema()}
    return _full_cache[contract_text]


def video_skills_loaded(messages):
    """Has this chat loaded any of the Video tool's skills?"""
    for m in messages or []:
        if m.get("role") != "assistant" or not isinstance(m.get("content"), list):
            continue
        if any(isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "video"
               and str((b.get("input") or {}).get("action") or "").lower() == "skill" for b in m["content"]):
            return True
    return False


# What the person wrote in this chat, oldest first: a brand's own voice is kept only on their own words (run._kit).
# Set by the loop before its tools run; None outside a chat (a test, a script), where kit takes `consent` as given.
VIDEO_HEARD = contextvars.ContextVar("video_heard", default=None)


def person_said(messages):
    """The person's own messages in this chat, as text, oldest first: tool results and empty turns left out."""
    out = []
    for m in messages or []:
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, str):
            text = c
        elif isinstance(c, list):
            text = " ".join(str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text")
        else:
            continue
        if text.strip():
            out.append(text.strip())
    return out


def video_called(messages):
    """Has this chat called the Video tool — the guide included?"""
    for m in messages or []:
        if m.get("role") != "assistant" or not isinstance(m.get("content"), list):
            continue
        if any(isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "video" for b in m["content"]):
            return True
    return False


VIDEO_PROMPT = (
    "Video and Design: anything that moves — a reel, a story, an animated explainer, a deck or a design turned "
    "into a video — is Video; still images, posters, slides and documents are Design. To turn a deck into a "
    "video, export its slides as JPEG with Design first, then write a video that shows those files. Video can "
    "add a voice-over (Arabic or English) and music; add sound only when the person asks for it or agrees. "
    "A video file the person attaches (an interview, a product clip) is cut, captioned and titled with Video too: "
    "its `footage` action reads the clip first. When the person wants to edit the clip by hand themselves, "
    "`editor {path}` opens it in the video editor instead. For a promo, a launch, a greeting or a brand film with no footage "
    "of its own, offer in one line to make it as a short film from designed pictures (they are AI-made) and wait for the "
    "person's yes: Video's `film` action makes it, when its guide says designed pictures are on."
)
