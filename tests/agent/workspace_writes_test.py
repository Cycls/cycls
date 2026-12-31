"""Design files are written only inside the workspace, whatever links the sandbox has planted in it (paths.py)."""
import asyncio, os

import pytest

from cycls._agent import paths
from cycls._agent.design import store
from cycls._agent.design.files import _create_design, _free_design, _write_beside
from cycls._agent.design.powerpoint import _keep_original, _remember

HELD = os.open in os.supports_dir_fd   # POSIX: folders are held open; Windows (local runs) only checks them


def _link(at, to):
    try:
        at.symlink_to(to, target_is_directory=to.is_dir())
    except OSError:
        pytest.skip("this system doesn't let the tests make links")


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "out").mkdir()
    return tmp_path / "ws"


def _outside(ws):
    return sorted(p.name for p in (ws.parent / "out").iterdir())


def test_a_dangling_link_holds_its_name_and_is_never_written_through(ws):
    _link(ws / "launch.fig", ws.parent / "out" / "stolen.fig")
    assert _free_design(ws, "launch") == "launch-2"
    assert _create_design(ws, "launch", b"FIG") == "launch-2"
    assert (ws / "launch-2.fig").read_bytes() == b"FIG" and _outside(ws) == []


def test_names_go_on_as_before_and_a_design_is_never_written_over(ws):
    assert [_create_design(ws, "a/launch", b"1"), _create_design(ws, "a/launch", b"2")] == ["a/launch", "a/launch-2"]
    with pytest.raises(FileExistsError):
        paths.create(ws, "a/launch.fig", b"3")
    assert (ws / "a" / "launch.fig").read_bytes() == b"1"


def test_a_name_taken_between_looking_and_writing_is_passed_over(ws, monkeypatch):
    real = paths.create

    def raced(root, rel, data):
        if rel == "launch.fig":
            (ws / rel).write_bytes(b"theirs")
        real(root, rel, data)
    monkeypatch.setattr("cycls._agent.design.files.create", raced)
    assert _create_design(ws, "launch", b"FIG") == "launch-2" and (ws / "launch.fig").read_bytes() == b"theirs"


def test_a_folder_linked_outside_is_refused_and_one_linked_inside_still_works(ws):
    _link(ws / "away", ws.parent / "out")
    (ws / "real").mkdir()
    _link(ws / "alias", ws / "real")
    for write in (lambda: _create_design(ws, "away/x", b"F"), lambda: paths.put(ws, "away/x.fig", b"F"),
                  lambda: paths.put(ws, "x.fig", b"F", scratch="away"),
                  lambda: paths.put(ws, "../x.fig", b"F")):
        with pytest.raises(ValueError):
            write()
    assert _create_design(ws, "alias/x", b"F") == "alias/x" and (ws / "real" / "x.fig").read_bytes() == b"F"
    assert _outside(ws) == []


def test_links_planted_where_records_and_scratch_go_reach_nothing(ws):
    _link(ws / ".cache", ws.parent / "out")
    _link(ws / ".tmp", ws.parent / "out")
    with pytest.raises(ValueError):
        _remember(ws, "a" * 64, "x.fig", "x.pptx")
    with pytest.raises(ValueError):
        _keep_original(ws, "a" * 64, b"PK")
    with pytest.raises(ValueError):
        asyncio.run(store.write_fig(ws, "x.fig", b"F"))
    assert _outside(ws) == []


def test_writing_over_a_link_replaces_the_link_not_what_it_points_at(ws):
    (ws.parent / "out" / "theirs").write_bytes(b"theirs")
    _link(ws / "x.png", ws.parent / "out" / "theirs")
    asyncio.run(_write_beside(ws, "x.png", b"PNG"))
    assert (ws / "x.png").read_bytes() == b"PNG" and not (ws / "x.png").is_symlink()
    assert (ws.parent / "out" / "theirs").read_bytes() == b"theirs"


@pytest.mark.skipif(not HELD, reason="folders are held open on POSIX only")
def test_a_folder_swapped_for_a_link_mid_write_takes_nothing_outside(ws, monkeypatch):
    (ws / "a").mkdir()
    real = os.open

    def swapping(path, flags, *a, **k):
        if flags & os.O_EXCL:   # the folder is already held: swap it under the write
            (ws / "a").rename(ws / "moved")
            (ws / "a").symlink_to(ws.parent / "out", target_is_directory=True)
        return real(path, flags, *a, **k)
    monkeypatch.setattr(os, "open", swapping)
    monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {swapping})
    paths.create(ws, "a/x.fig", b"F")
    assert (ws / "moved" / "x.fig").read_bytes() == b"F" and _outside(ws) == []


def test_a_write_that_fails_leaves_nothing_behind(ws, monkeypatch):
    def full(*a, **k):
        raise OSError("no space left")
    monkeypatch.setattr(os, "replace", full)
    with pytest.raises(OSError):
        paths.put(ws, "x.fig", b"F", scratch=".tmp")
    assert [p for p in ws.rglob("*") if p.is_file()] == []
