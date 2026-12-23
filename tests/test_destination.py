"""The copy as a place that can't always be written to: locked and read-only files, closed folders, a full disk."""

import os
import stat

import pytest
from test_run import Library, quick_goodbye  # noqa: F401

from gdocout import run

can_lock = pytest.mark.skipif(not hasattr(os, "chflags"), reason="only macOS and BSD lock files like Finder does")


@pytest.fixture
def lib(request, tmp_path, fake_google, monkeypatch):
    return Library(tmp_path, fake_google, monkeypatch, getattr(request, "param", "copied"))


@pytest.fixture(autouse=True)
def open_again(tmp_path):
    """Whatever a test locked or closed, so that it can be cleaned up."""
    yield

    def unlock(path):
        if hasattr(os, "chflags"):
            os.chflags(path, 0, follow_symlinks=False)
        if not os.path.islink(path):
            os.chmod(path, 0o755 if os.path.isdir(path) else 0o644)

    unlock(tmp_path)
    for root, dirs, files in os.walk(tmp_path):  # from the top, so a closed folder is open before its turn comes
        for name in (*dirs, *files):
            unlock(os.path.join(root, name))


def lock(path, how=getattr(stat, "UF_IMMUTABLE", 0)):
    os.chflags(path, how)


@can_lock
@pytest.mark.parametrize("how", [stat.UF_IMMUTABLE, stat.UF_APPEND], ids=["locked", "append-only"])
def test_a_locked_original_is_copied_and_the_copy_is_not_locked(lib, how):
    original, copy = lib.src / lib.rel, lib.dest / lib.name
    lock(original, how)
    s = lib.run()
    assert s["counts"] == {"copied": 1} and lib.res.code == run.EXIT_OK
    assert [p.name for p in lib.dest.iterdir() if "partial" in p.name] == []
    assert os.stat(copy).st_flags & run.LOCKS == 0 and os.stat(original).st_flags & run.LOCKS == how
    assert copy.stat().st_mtime == original.stat().st_mtime
    os.chflags(original, 0)
    lib.new_version()
    lib.run()
    lib.expect(old=2)


@can_lock
def test_a_locked_leftover_of_an_older_version_goes(lib):
    lib.run()
    left = lib.dest / "Report.txt.gdocout-partial"
    left.write_bytes(b"version 1.")
    lock(left)
    lib.run()
    assert not left.exists()
    lib.expect(old=1)
