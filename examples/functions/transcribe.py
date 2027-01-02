# Speech to text on CPU: a recording's bytes in, its words with their times out. Arabic (dialects included)
# and English; the language is found by itself. The model is tinyasr (Apache-2.0, ~30 MB a language).
# The agents' Transcribe tool calls this deployment by name (CYCLS_TRANSCRIBE, unset: cycls-transcribe).
#
#   uv run cycls deploy examples/functions/transcribe.py
#   python -c 'import cycls; print(cycls.remote("cycls-transcribe")(open("note.m4a", "rb").read()))'
import cycls

COMMIT = "c2e03f26442ab2e4b9e14c3919a85eede2f86d84"   # the code and the models, as measured: docs/notes/transcribe.md
HOME = "/opt/tinyasr"
MODELS = {"ar": "ar", "en": "en-ru-uk"}
RATE, MAX_HOURS = 16000, 3
FORMATS = "mov,mp4,m4a,3gp,mp3,wav,w64,ogg,matroska,webm,flac,aac,caf,amr,aiff"

image = (
    cycls.Image().pip("numpy").apt("ffmpeg", "git", "curl", "ca-certificates", "gcc", "libc6-dev")
    .run(f"set -eu; export RUSTUP_HOME=/tmp/rustup CARGO_HOME=/tmp/cargo; "
         f"curl -fsSL https://sh.rustup.rs | sh -s -- -y --no-modify-path --profile minimal --default-toolchain 1.101.0; "
         f"git init -q /tmp/src; cd /tmp/src; git remote add origin https://github.com/dkaraush/tinyasr; "
         f"git sparse-checkout set --no-cone /src /include /Cargo.toml /Cargo.lock "
         f"{' '.join(f'/models/{m}.tzf.gz' for m in MODELS.values())} /models/tinylid.bin.gz /models/silero_vad.onnx.gz; "
         f"git fetch -q --depth 1 --filter=blob:none origin {COMMIT}; git checkout -q FETCH_HEAD; "
         f"/tmp/cargo/bin/cargo rustc --release --features c-api --crate-type cdylib; "
         f"gunzip models/*.gz; mkdir -p {HOME}; cp models/* target/release/libtinyasr.so {HOME}/; "
         f"rm -rf /tmp/src /tmp/rustup /tmp/cargo")
)


def load():
    """The library and its models, through the C API (include/tinyasr.h, include/tinylid.h)."""
    import ctypes as C, os, pathlib, types
    home = pathlib.Path(HOME)
    lib, P, S, N, F = C.CDLL(str(home / "libtinyasr.so")), C.c_void_p, C.c_char_p, C.c_size_t, C.POINTER(C.c_float)
    def fn(name, returns, *takes):
        f = getattr(lib, name)
        f.restype, f.argtypes = returns, takes
        return f
    t = types.SimpleNamespace(
        C=C, F=F, models={},
        new=fn("tinyasr_file_new", P, P, S, C.c_uint32, S, N), push=fn("tinyasr_file_push", None, P, F, N),
        finish=fn("tinyasr_file_finish", None, P), next=fn("tinyasr_file_next", S, P), free=fn("tinyasr_file_free", None, P),
        context=fn("tinyasr_file_set_context", None, P, S, S, S, C.c_float),
        speech=fn("tinylid_speech", C.c_int64, P, F, N, F), predict=fn("tinylid_predict_parallel", C.c_int32, P, F, N, C.c_uint32, C.c_int32, F))
    vad, lid = (home / "silero_vad.onnx").read_bytes(), (home / "tinylid.bin").read_bytes()
    err, cores = C.create_string_buffer(512), os.cpu_count() or 1
    for lang, name in MODELS.items():
        m = fn("tinyasr_load_file", P, S, S, S, N)(str(home / f"{name}.tzf").encode(), str(home / "silero_vad.onnx").encode(), err, 512)
        if not m: raise RuntimeError(err.value.decode())
        fn("tinyasr_set_threads", None, P, C.c_uint32)(m, cores)
        t.models[lang] = m
    t.lid = fn("tinylid_load", P, S, N)(lid, len(lid))
    if not t.lid or fn("tinylid_set_vad", C.c_int32, P, S, N)(t.lid, vad, len(vad)): raise RuntimeError("tinylid did not load")
    fn("tinylid_set_threads", None, P, C.c_uint32)(t.lid, cores)
    code = fn("tinylid_language", S, P, C.c_uint32)
    t.langs = [code(t.lid, i).decode() for i in range(fn("tinylid_num_languages", C.c_uint32, P)(t.lid))]
    return t


def decode(audio, folder):
    """Any recording, or a video's sound, as 16 kHz mono samples kept in a file: three hours are not held in memory."""
    import numpy as np, subprocess
    src, out = f"{folder}/in", f"{folder}/pcm"
    with open(src, "wb") as f: f.write(audio)
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-format_whitelist", FORMATS, "-i", src,
                        "-map", "0:a:0", "-t", str(MAX_HOURS * 3600 + 1), "-ac", "1", "-ar", str(RATE), "-f", "s16le", out],
                       capture_output=True, text=True, env={"PATH": "/usr/local/bin:/usr/bin:/bin"})
    import os
    if not os.path.exists(out) or not os.path.getsize(out):
        return None, "it has no sound" if "matches no streams" in r.stderr else "it is not a recording that can be read"
    pcm = np.memmap(out, "<i2", "r")
    return (None, f"it is longer than {MAX_HOURS} hours") if len(pcm) > MAX_HOURS * 3600 * RATE else (pcm, None)


def floats(pcm):
    import numpy as np
    return np.ascontiguousarray(pcm, np.float32) / np.float32(32768)


def sounds_like(t, pcm):
    """(seconds of speech, each language's share of it), from up to eight half-minutes spread over the audio:
    the first minute of a recording is often a greeting in the other language."""
    import numpy as np
    span, n = 30 * RATE, len(pcm)
    starts = [0] if n <= span else np.linspace(0, n - span, min(8, -(-n // span))).astype(int)
    spoken, share = 0, np.zeros(len(t.langs), np.float32)
    for s in starts:
        x = floats(pcm[s:s + span])
        said, p = np.empty_like(x), np.zeros(len(t.langs), np.float32)
        k = t.speech(t.lid, x.ctypes.data_as(t.F), len(x), said.ctypes.data_as(t.F))
        if k < RATE // 4: continue
        t.predict(t.lid, said.ctypes.data_as(t.F), k, RATE, 1, p.ctypes.data_as(t.F))
        spoken, share = spoken + k, share + p * k
    return spoken / RATE, dict(zip(t.langs, (share / spoken).tolist())) if spoken else {}


def pick(p):
    """Which model hears it, or the other language it is in. Not simply the likeliest: English words pull Arabic
    speech away from `ar`, while speech in any other language gives `ar` next to nothing (under 0.03 in 600 clips)."""
    ar, en = p.get("ar", 0), p.get("en", 0)
    if ar >= 0.03 and ar >= en / 6: return "ar"
    top = max((l for l in p if l not in ("other", "nospeech")), key=p.get)
    return "en" if top == "en" or en >= 0.3 else top


def hear(t, pcm, lang, names, at=0.0):
    """The words of one stretch, in one language. What is said in another is left out, or spelled in this one's letters."""
    import json
    err = t.C.create_string_buffer(512)
    f = t.new(t.models[lang], lang.encode(), 0, err, 512)
    if not f: raise RuntimeError(err.value.decode())
    words = []
    def drain():
        while (said := t.next(f)) is not None:
            for w in json.loads(said):
                text = w["text"].strip()
                if text and w.get("join") and words: words[-1].update(text=words[-1]["text"] + text, end=round(w["end"] + at, 3))
                elif text: words.append({"text": text, "start": round(w["start"] + at, 3), "end": round(w["end"] + at, 3)})
    try:
        if names: t.context(f, ", ".join(names).encode(), None, None, 0)
        for i in range(0, len(pcm), 10 * RATE):
            x = floats(pcm[i:i + 10 * RATE])
            t.push(f, x.ctypes.data_as(t.F), len(x))
            drain()
        t.finish(f)
        drain()
    finally:
        t.free(f)
    return words


@cycls.function(name="cycls-transcribe", image=image, cpu=2, memory="2Gi", timeout=1200, concurrency=1)
def transcribe(audio, language="auto", names=(), _kept={}):
    """{language, duration, words: [{text, start, end}], unheard: [[start, end]]}, or {error, language?}."""
    import tempfile
    t = _kept.get("t") or _kept.setdefault("t", load())
    with tempfile.TemporaryDirectory() as folder:
        pcm, why = decode(audio, folder)
        if why: return {"error": why}
        duration = round(len(pcm) / RATE, 3)
        said = {"language": None, "duration": duration, "words": [], "unheard": []}
        main = language if language in t.models else None
        if not main:
            spoken, p = sounds_like(t, pcm)
            if not spoken: return said
            main = pick(p)
            if main not in t.models: return {"error": "it is in a language this does not write", "language": main, "duration": duration}
        words = hear(t, pcm, main, names)
        # Where there is speech and no words, the speaker changed language, or the pass lost them: heard again on its own.
        edges = [0.0, *(x for w in words for x in (w["start"], w["end"])), duration]
        again, unheard = [], []
        for a, b in zip(edges[::2], edges[1::2]):
            if b - a < 1.5: continue
            part = pcm[int(a * RATE):int(b * RATE)]
            spoken, p = sounds_like(t, part)
            if spoken < 0.8: continue
            lang = pick(p)
            if lang not in t.models and spoken < 5: lang = main   # too short to name another language by
            found = hear(t, part, lang, names, a) if lang in t.models else []
            if found: again += found
            else: unheard.append([round(a, 2), round(b, 2)])
        return {**said, "language": main, "words": sorted(words + again, key=lambda w: w["start"]), "unheard": unheard}
