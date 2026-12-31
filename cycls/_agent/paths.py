"""A tool's path resolved inside the workspace, shared by cycls/_agent/tools and cycls/_agent/design."""
import contextlib, os, pathlib, uuid
from . import credentials


# The slots cycls keeps in a workspace. Each has its own way in — app data is the `database` tool
# at apps/<slug>/<key>, skills the `skill` tool — so no file tool, no bash command and no /files
# request reaches one.
MANAGED = (".db", ".database", ".apps", ".skills", ".trash", ".versions", ".comments", ".settings", ".files", ".org", ".team",
           credentials.USER, credentials.SHARED)

_TMP_ERROR = ("/tmp is not shared — every bash command gets its own, discarded when it "
              "exits, and the file tools cannot see it. Use .tmp/ for scratch and the workspace "
              "root for files the user keeps")


def _resolve_path(raw_path, workspace):
    ws = pathlib.Path(workspace).resolve()
    # Every other absolute path is silently read as workspace-relative, which
    # turns a /tmp write into a confusing "does not exist" one step later.
    if raw_path == "/tmp" or raw_path.startswith("/tmp/"):
        raise ValueError(_TMP_ERROR)
    # HOME is /workspace in the sandbox, so `~/x` names a workspace file.
    rel = raw_path.removeprefix("~/").removeprefix("/workspace/").lstrip("/")
    path = (ws / rel).resolve()
    if not path.is_relative_to(ws): raise ValueError("path escapes workspace")
    for name in MANAGED:
        reserved = ws / name
        if path == reserved or path.is_relative_to(reserved):
            raise ValueError(f"{name}/ is managed by cycls")
    return path


def _safe_filename(name, default="download"):
    """A filename safe to write under the workspace: basename only (no path
    traversal via `/`, `\\`, or `..`), trimmed, with a fallback."""
    base = os.path.basename((name or "").replace("\\", "/")).strip().strip(".")
    return base or default


# The sandbox can put a link anywhere in its workspace, at any moment, so a path that was checked is not a path
# that is safe to write. These hold the folder open and name the file from it, following no link on the way.

@contextlib.contextmanager
def held(workspace, folder="", make=True):
    """A folder of the workspace, held open → (prefix, dir_fd): name a file as `prefix / name` with `dir_fd`.
    A link in `folder` is followed only as far as it stays in the workspace (ValueError otherwise)."""
    ws = pathlib.Path(workspace).resolve()
    target = (ws / folder).resolve()
    if not target.is_relative_to(ws): raise ValueError("path escapes workspace")
    if make: ws.mkdir(parents=True, exist_ok=True)
    if os.open not in os.supports_dir_fd:      # Windows, local runs only: checked above, not held
        if make: target.mkdir(parents=True, exist_ok=True)
        yield target, None
        return
    fd = os.open(ws, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for step in target.relative_to(ws).parts:
            if make:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(step, dir_fd=fd)
            inner = os.open(step, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = inner
        yield pathlib.Path(), fd
    finally:
        os.close(fd)


def _new_file(path, fd, data):
    """`data` in a file that isn't there (a link counts as there); a write that fails leaves none."""
    f = open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o666, dir_fd=fd))
    try:
        with f:
            f.write(data)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(path, dir_fd=fd)
        raise


def create(workspace, rel, data):
    """A new file `rel` in the workspace; FileExistsError when anything holds the name."""
    rel = pathlib.PurePath(rel)
    with held(workspace, rel.parent) as (to, fd):
        _new_file(to / rel.name, fd, data)


def put(workspace, rel, data, scratch=None):
    """`data` as `rel` in the workspace, whole or not at all, over what is there (a link there is replaced,
    not written through). `scratch`: the folder it is written in first, else its own."""
    rel = pathlib.PurePath(rel)
    with held(workspace, rel.parent) as (to, to_fd), \
         held(workspace, rel.parent if scratch is None else scratch) as (at, at_fd):
        part = at / f".{uuid.uuid4().hex}.part"
        try:
            _new_file(part, at_fd, data)
            os.replace(part, to / rel.name, src_dir_fd=at_fd, dst_dir_fd=to_fd)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(part, dir_fd=at_fd)


def move(workspace, src, rel):
    """File `src` (already resolved in the workspace) to `rel` in it."""
    rel = pathlib.PurePath(rel)
    with held(workspace, rel.parent) as (to, fd):
        os.replace(src, to / rel.name, dst_dir_fd=fd)
