"""What hears speech, named in the code: LLM.transcribe (the tool) and Web.voice (the mic) take the same names, and each
answers {language, duration, words: [{text, start, end, speaker?}], unheard}, or {error, language?}."""
import asyncio

import httpx

from . import elevenlabs, humain

SERVICES = {"humain": humain, "elevenlabs": elevenlabs}   # each with its KEY in the environment and its `hear`
NAMED = ("cycls", *SERVICES)                              # cycls/<function>: a function deployed under your key


def split(setting):
    return setting["model"].split("/", 1)


def check(what, model, base_url):
    vendor, _, name = str(model).partition("/")
    if vendor not in NAMED or not name:
        raise ValueError(f'{what} is "cycls/<function>", "humain/<model>" or "elevenlabs/<model>"; got {model!r}')
    if vendor != "cycls" and not base_url:
        raise ValueError(f"{what} {model!r}: give base_url, the service's address")


def ready(setting):
    """Is its key there?"""
    from cycls._function import _get_api_key
    vendor, name = split(setting)
    if vendor == "cycls":
        return bool(name and _get_api_key())
    return bool(SERVICES[vendor].key_of(setting) or setting.get("headers"))


async def hear(setting, audio, name, *, language="auto", names=(), speakers=False, timeout=120):
    vendor, model = split(setting)
    if vendor == "cycls":
        import cycls
        call = cycls.remote(model, timeout=httpx.Timeout(timeout, connect=15, write=15))
        ask = lambda: call(audio, language=language, names=list(names))
        try:
            return await asyncio.to_thread(ask)
        except httpx.WriteTimeout:   # the upload stalled on the way: nothing was heard, so it is sent once more
            return await asyncio.to_thread(ask)
    return await SERVICES[vendor].hear(setting, audio, name, language=language, names=names, speakers=speakers, timeout=timeout)
