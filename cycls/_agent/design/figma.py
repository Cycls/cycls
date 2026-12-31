"""The Design tool's `import` action for a Figma design: the `<name>.figma.zip` a Figma connector (or anyone) saved —
Figma's REST reply and its pictures — opened as a design to change. The service (cycls-design `POST /import`) builds
it from that data, not from a picture of it; the model never reads the file."""
import asyncio, contextlib, hashlib, json, os, pathlib

from ..paths import held
from .powerpoint import _IMPORT_MAX, _imported_as, _looked_at, _mb, _remember


def _said(report):
    """What didn't come through, in one line: kinds and counts, not the file's own layer names."""
    bits = [f"{what} ×{int(row.get('count') or 0)}" for key in ("unsupported", "degraded")
            for what, row in (report.get(key) or {}).items()]
    if missing := len(report.get("missingAssets") or []):
        bits.append(f"{missing} picture{'s' if missing != 1 else ''} missing")
    return "; ".join([*bits, *(str(n) for n in report.get("fonts") or [])])


def _drop(root, name):
    """A hand-over file removed from `.cache/figma`, and nowhere a link swapped in there since would lead."""
    with contextlib.suppress(OSError, ValueError), held(root, ".cache/figma", make=False) as (folder, fd):
        os.unlink(folder / name, dir_fd=fd)


async def _import_figma(inp, workspace, name, path, src):
    from cycls._agent import design
    from .deck import lock
    from .files import _create_design, _opened, _render_again, _replacing
    root, subject = pathlib.Path(workspace.root), getattr(workspace, "subject", None)
    async with lock(path):
        data = await asyncio.to_thread(path.read_bytes)
        if len(data) > _IMPORT_MAX:
            return (f"Error: {src} is {_mb(len(data))} MB — a Figma design comes in at up to {_mb(_IMPORT_MAX)} MB. "
                    f"Nothing was done. Tell the person: a single page or frame of it (its link, with node-id) comes in.")
        sha = hashlib.sha256(data).hexdigest()
        handed_over = path.parent == root.resolve() / ".cache" / "figma"
        replacing = _replacing(root, name, inp)
        if not replacing and (there := await asyncio.to_thread(_imported_as, root, sha)):
            if handed_over:
                await asyncio.to_thread(_drop, root, path.name)
            ack, ui = _opened(there, f"{src} is already in as {there}")
            return {"_model": f"{ack} Nothing new was made.", "_ui": ui}
        try:
            r = await design.import_figma(data, keep={"kind": "deck", "imported": {"source": src, "sha256": sha}},
                                          user_id=subject)
        except design.Unavailable as e:
            return f"Error: design unavailable — {e}"
        except Exception as e:
            return f"Error: {src} couldn't be brought in — {e}. Nothing was saved."
        requested = name
        name = name if replacing else await asyncio.to_thread(_create_design, root, name, r["fig"])
        fig_rel = f"{name}.fig"
        if replacing:
            again = await _render_again(workspace, fig_rel, r["fig"], {"intent": f"brought in again from {path.name}"})
        await asyncio.to_thread(_remember, root, sha, fig_rel, src)
        # A connector's hand-over file has done its job: the design is the person's copy. One they keep elsewhere stays.
        if handed_over:
            await asyncio.to_thread(_drop, root, path.name)
    from cycls._agent.design import refresh
    refresh.schedule(workspace.root, fig_rel, subject)
    named = f", named '{name}' so it doesn't overwrite the existing '{requested}'" if name != requested else ""
    what = f"{src} brought in from Figma ({r['frames']} frame{'s' if r['frames'] != 1 else ''} on its first page{named})"
    ack, ui = (f"{what}, over {fig_rel}: its earlier version is kept in its history.", again) if replacing \
        else _opened(fig_rel, what)
    ack += (f" It is an editable copy of the person's Figma design (their Figma file is untouched): layers keep their "
            f"Figma names — `inspect {{\"name\": {json.dumps(name, ensure_ascii=False)}}}` lists them; change what they "
            f"ask with `edit`. {fig_rel} is the design from now on — don't import the file again, or rebuild it.")
    if said := _said(r["report"]):
        ack += f" What did not come through as it was — tell the person what matters of it, in a line: {said}."
    blocks = _looked_at(r, "Frame")
    return {"_model": [*blocks, {"type": "text", "text": ack}] if blocks else ack, "_ui": ui}
