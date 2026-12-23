"""The copy as a place that can't always be written to: locked and read-only files, closed folders, a full disk."""

import errno
import json
import os
import sqlite3
import stat

import pytest
from test_run import EDIT, Library, quick_goodbye  # noqa: F401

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


@pytest.fixture
def like_windows(monkeypatch):
    """Windows doesn't put a file in the place of a read-only one. Elsewhere that's no obstacle, so it's acted out."""
    replace = os.replace

    def refuse(a, b):
        if os.path.exists(b) and not os.stat(b).st_mode & stat.S_IWRITE:
            raise PermissionError(errno.EACCES, "Access is denied", str(a), None, str(b))
        replace(a, b)

    monkeypatch.setattr(os, "replace", refuse)


def read_only(path):
    os.chmod(path, stat.S_IREAD)


@pytest.mark.parametrize("still", [True, False], ids=["and-is-again", "and-is-not-any-more"])
def test_the_original_was_read_only_and_then_changed(lib, like_windows, still):
    original, copy = lib.src / lib.rel, lib.dest / lib.name
    read_only(original)
    lib.run()
    assert not copy.stat().st_mode & stat.S_IWRITE
    for version in (2, 3):
        os.chmod(original, stat.S_IREAD | stat.S_IWRITE)
        lib.new_version()
        if still:
            read_only(original)
        lib.run()
        lib.expect(old=version)
        assert lib.res.code == run.EXIT_OK and bool(copy.stat().st_mode & stat.S_IWRITE) is not still


def test_a_read_only_copy_of_an_older_version_is_replaced_while_the_original_is_read_only_too(lib, like_windows):
    original = lib.src / lib.rel
    read_only(original)
    lib.run()
    forget(lib, "ro")  # 0.1.4 didn't note it
    os.chmod(original, stat.S_IREAD | stat.S_IWRITE)
    lib.new_version()
    read_only(original)
    lib.run()
    lib.expect(old=2)


def test_a_read_only_copy_the_user_edited_stays(lib, like_windows):
    original, copy = lib.src / lib.rel, lib.dest / lib.name
    read_only(original)
    lib.run()
    os.chmod(copy, stat.S_IREAD | stat.S_IWRITE)
    lib.edit()
    read_only(copy)
    os.chmod(original, stat.S_IREAD | stat.S_IWRITE)
    lib.new_version()
    lib.run()
    lib.expect(old=EDIT, new=2)
    assert not copy.stat().st_mode & stat.S_IWRITE


def forget(lib, *names):
    """Take facts out of the record, as if an older version had written it."""
    con = sqlite3.connect(str(lib.dest / ".gdocout/state.db"))
    for rel, text in con.execute("SELECT rel, facts FROM files").fetchall():
        facts = {k: v for k, v in json.loads(text).items() if k not in names}
        con.execute("UPDATE files SET facts = ? WHERE rel = ?", (json.dumps(facts), rel))
    con.commit()
    con.close()
