"""The copy as a place that can't always be written to: locked and read-only files, closed folders, a full disk."""

import errno
import json
import os
import shutil
import sqlite3
import stat
import threading

import pytest
from conftest import stub
from test_run import EDIT, LEFT_ALONE, WORD_AND_PDF, Away, Library, every_route, in_place, quick_goodbye

from gdocout import cli, fetch, inventory, placeholders, report, run

pytestmark = pytest.mark.usefixtures(quick_goodbye.__name__)

FULL = "The destination ran out of space. Free some up, then run the same command again to continue."
KEPT = "couldn't replace {} in the copy ({}). If it's locked, unlock it, then run the same command again."
CLOSED = "gdocout can't write into {} ({}). Check its permissions, then run the same command again."

can_close = pytest.mark.skipif(os.name == "nt" or not os.geteuid(), reason="a folder's mode doesn't stop Windows or root")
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


def test_a_copy_the_user_made_read_only_stays(lib, like_windows):
    lib.run()
    read_only(lib.dest / lib.name)
    lib.new_version()
    s = lib.run()
    lib.expect(old=1)
    assert s["counts"] == {"failed": 1} and not (lib.dest / lib.name).stat().st_mode & stat.S_IWRITE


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


# -- one file, or one folder --

@can_lock
@every_route
def test_a_locked_copy_fails_by_itself_and_the_original_is_not_blamed(lib):
    (lib.src / "Another.txt").write_bytes(b"version 1")
    lib.run()
    lock(lib.dest / lib.name)
    lib.new_version()
    (lib.src / "Another.txt").write_bytes(b"version 22")
    for _ in range(2):  # and the next run tries again
        for p in lib.dl.iterdir():
            p.unlink()
        s = lib.run()
        why = lib.row()["extra"]["pdf"] if lib.extra else {"st": lib.row()["status"], "n": lib.row()["note"]}
        said = KEPT.format(lib.name, os.strerror(errno.EPERM))
        if lib.via_browser:
            said += f" The download is still in {lib.dl}."
            assert len(list(lib.dl.iterdir())) == 1
        assert why["st"] == "failed" and why["n"] == said
        assert lib.files()[lib.name] == 1 and lib.files()["Another.txt"] == 22
        assert lib.res.code == run.EXIT_FAILED or lib.extra and "extra_failed" in s["attention"]
    os.chflags(lib.dest / lib.name, 0)
    for p in lib.dl.iterdir():
        p.unlink()
    lib.run()
    (lib.dest / "Another.txt").unlink()
    lib.expect(old=2)


@pytest.mark.parametrize("how", [pytest.param("locked", marks=can_lock), "read-only"])
def test_a_locked_copy_is_no_trouble_when_only_the_originals_date_moved(lib, request, how):
    copy = lib.dest / lib.name
    lib.run()
    if how == "locked":
        lock(copy)
    else:
        request.getfixturevalue("like_windows")
        read_only(copy)
    os.utime(lib.src / lib.rel, (lib.time + 3600, lib.time + 3600))
    s = lib.run()
    assert s["counts"] == {"copied": 1} and lib.res.code == run.EXIT_OK and lib.row()["note"] == ""
    assert lib.row()["mtime"] == lib.time + 3600
    assert "copied" not in lib.run()["this_run"]  # the new date is in the record, so there's nothing to do
    lib.new_version()
    assert lib.run()["counts"] == {"failed": 1} and lib.res.code == run.EXIT_FAILED
    lib.expect(old=1)
    os.chflags(copy, 0) if how == "locked" else os.chmod(copy, stat.S_IREAD | stat.S_IWRITE)
    lib.run()
    lib.expect(old=2)


@can_close
@pytest.mark.parametrize("lib", ["copied", "converted", "browser"], indirect=True)
def test_a_closed_folder_in_the_copy_fails_only_its_own_files(lib):
    (lib.src / "Notes").mkdir()
    lib.run()
    os.chmod(lib.dest / "Notes", 0o555)
    name = "Notes/Plan" + os.path.splitext(lib.rel)[1]
    if lib.google:
        stub(lib.src / name, lib.gid if lib.via_browser else "okdoc2aaaaaa")
    else:
        (lib.src / name).write_bytes(b"a plan")
    (lib.src / "Notes/Empty").mkdir()
    lib.new_version()
    asked, said = len(lib.fake.hits), []
    real = run.copy_library
    lib.mp.setattr(run, "copy_library", lambda o: real(run.replace(o, say=said.append)))
    s = lib.run()
    closed = CLOSED.format((lib.dest / "Notes").resolve(), os.strerror(errno.EACCES))
    assert lib.row(name)["status"] == "failed" and lib.row(name)["note"] == closed
    assert s["counts"]["failed"] == 1 and lib.res.code == run.EXIT_FAILED and said.count(closed) == 1
    assert lib.files() == {lib.name: 2}
    assert lib.via_browser or not [h for h in lib.fake.hits[asked:] if "okdoc2" in h]  # Google isn't bothered for nothing
    os.chmod(lib.dest / "Notes", 0o755)
    assert "failed" not in lib.run()["counts"] and lib.res.code == run.EXIT_OK
    assert len(lib.files()) == 2 and (lib.dest / "Notes/Empty").is_dir()


@can_close
@pytest.mark.parametrize("mode", [0o000, 0o444])
@pytest.mark.parametrize("changed", ["while it was closed", "afterwards"])
@pytest.mark.parametrize("lib", ["copied", "converted", "extra"], indirect=True)
def test_a_folder_that_was_closed_for_a_while_is_not_an_empty_one(lib, changed, mode):
    """What's in it can't be seen, so nothing is known about it: not that it's gone either."""
    name = "Notes/Plan" + os.path.splitext(lib.rel)[1]
    (lib.src / "Notes/Deep").mkdir(parents=True)

    def plan():
        if lib.google:
            stub(lib.src / name, "okdoc2aaaaaa")
        else:
            (lib.src / name).write_bytes(b"version %d" % lib.version)
        os.utime(lib.src / name, (lib.time, lib.time))

    plan()
    lib.run()
    names = set(lib.files())
    os.chmod(lib.dest / "Notes", mode)
    lib.run()
    assert lib.res.code == run.EXIT_OK and "copied" not in lib.res.summary["this_run"]
    if changed == "while it was closed":
        lib.new_version()
        plan()
        for _ in range(2):
            lib.run()
            assert lib.res.code == run.EXIT_FAILED and lib.res.summary["counts"]["failed"] == 1
    os.chmod(lib.dest / "Notes", 0o755)
    if changed == "afterwards":
        lib.new_version()
        plan()
    s = lib.run()
    assert set(lib.files()) == names and set(lib.files().values()) == {2} and s["attention"] == {}
    assert sorted(p.name for p in lib.dest.rglob("Deep*")) == ["Deep"]


@can_close
def test_what_is_in_a_closed_folder_is_not_missing_when_its_place_was_forgotten(lib):
    it = Away(lib)
    it.forget()
    os.chmod(lib.dest / "P (2)", 0)
    s = lib.run(formats=WORD_AND_PDF)
    assert lib.res.code == run.EXIT_OK and not {"copied", "converted"} & set(s["this_run"])
    assert s["counts"] == {"copied": 3, "converted": 1, "source_gone": 1} and lib.row("P/a.txt")["out_rel"] == "P (2)/a.txt"
    os.chmod(lib.dest / "P (2)", 0o755)
    assert it.run() == {"P": b"the file", **in_place("P (2)")}


@can_close
def test_an_edited_file_in_a_folder_that_was_closed_is_still_known(lib):
    (lib.src / "Notes").mkdir()
    (lib.src / "Notes/Plan.txt").write_bytes(b"version 1")
    lib.run()
    lib.edit("Notes/Plan.txt")
    (lib.src / "Notes/Plan.txt").write_bytes(b"version 22")
    lib.run()
    note, attention = lib.row("Notes/Plan.txt")["note"], lib.res.summary["attention"]
    assert note.endswith(LEFT_ALONE.format("Plan (2).txt")) and attention["edited_copies"]["count"] == 1
    for mode in (0o000, 0o755):
        os.chmod(lib.dest / "Notes", mode)
        assert lib.run()["attention"] == attention and lib.row("Notes/Plan.txt")["note"] == note


NOTES_PAGE = "Notes/Plan (Google Docs link).html"


def with_a_page_in_notes(lib, of_013=False):
    stub(lib.src / "Notes/Plan.gdoc", "private1aaaa")
    os.utime(lib.src / "Notes/Plan.gdoc", (lib.time, lib.time))
    lib.run()
    page = lib.dest / NOTES_PAGE
    if of_013:
        forget(lib, "page")
        page.write_bytes(page.read_bytes().replace(b"gdocout " + run.__version__.encode(), b"gdocout 0.1.3"))
    return page


@can_close
@pytest.mark.parametrize("of_013", [False, True], ids=["now", "0.1.3"])
@pytest.mark.parametrize("why", ["the file came", "the original is gone"])
@pytest.mark.parametrize("mode", [0o000, 0o555])
def test_a_link_page_in_a_closed_folder_goes_later(lib, why, mode, of_013):
    page, plan = with_a_page_in_notes(lib, of_013), lib.src / "Notes/Plan.gdoc"
    os.chmod(page.parent, mode)
    if why == "the original is gone":
        plan.unlink()
    else:
        stub(plan, "okdoc2aaaaaa")
    for _ in range(2):
        lib.run()
    os.chmod(page.parent, 0o755)
    assert page.exists()
    lib.run()
    assert not page.exists() and lib.res.code == run.EXIT_OK
    assert (lib.dest / "Notes/Plan.docx").exists() is (why == "the file came")


@can_close
def test_a_link_page_in_a_closed_folder_stays_if_the_user_wrote_on_it(lib):
    page = with_a_page_in_notes(lib)
    page.write_bytes(EDIT)
    (lib.src / "Notes/Plan.gdoc").unlink()
    for mode in (0o000, 0o755, 0o755):
        os.chmod(page.parent, mode)
        lib.run()
    assert page.read_bytes() == EDIT


@can_close
def test_a_new_link_page_is_not_taken_for_the_one_that_has_to_go(lib):
    page, plan = with_a_page_in_notes(lib), lib.src / "Notes/Plan.gdoc"
    os.chmod(page.parent, 0)
    plan.unlink()
    lib.run()
    stub(plan, "private1aaaa")
    lib.run()
    os.chmod(page.parent, 0o755)
    for _ in range(2):
        lib.run()
        assert [p.name for p in page.parent.glob("Plan*")] == [page.name] and lib.row("Notes/Plan.gdoc")["link_rel"] == NOTES_PAGE


@can_close
def test_a_link_page_that_a_file_has_again_is_not_the_one_that_has_to_go(lib):
    """The run that wanted to remove it was killed right after noting that, and now the original is back, as a placeholder."""
    page, plan = with_a_page_in_notes(lib), lib.src / "Notes/Plan.gdoc"
    plan.rename(lib.src.parent / "aside")
    stub(lib.src / "Z.gdoc", "private2aaaa")
    os.chmod(page.parent, 0o555)
    lib.killed(after_pages=True)
    os.chmod(page.parent, 0o755)
    (lib.src.parent / "aside").rename(plan)
    lib.mp.setattr(inventory, "is_placeholder", lambda st: st.st_ino == plan.stat().st_ino)
    lib.mp.setattr(placeholders, "fetch_all", lambda todo, **_: [(False, "") for _ in todo])
    for _ in range(2):
        assert lib.run()["counts"]["not_on_disk"] == 1 and page.exists() and lib.row("Notes/Plan.gdoc")["link_rel"] == NOTES_PAGE


@can_close
def test_the_place_of_a_folder_is_remembered_inside_a_closed_one(lib):
    """It can't be seen while its original is a file, but it isn't gone, so no new folder gets it."""
    inner = lib.src / "Notes/P"
    inner.parent.mkdir()
    inner.write_bytes(b"the file")
    lib.run()
    inner.unlink()
    inner.mkdir()
    (inner / "a.txt").write_bytes(b"a")
    lib.run()
    shutil.rmtree(inner)
    inner.write_bytes(b"the file")
    os.chmod(lib.dest / "Notes", 0)
    lib.run()
    os.chmod(lib.dest / "Notes", 0o755)
    (lib.src / "Notes/P (2)").mkdir()
    (lib.src / "Notes/P (2)/a.txt").write_bytes(b"another a")
    for _ in range(2):
        lib.run()
        assert lib.files() == {lib.name: 1, "Notes/P": b"the file", "Notes/P (2)/a.txt": b"a", "Notes/P (2) (2)/a.txt": b"another a"}


@can_close
@pytest.mark.parametrize("edited", [False, True], ids=["nobody touched it", "the user wrote on it"])
def test_a_page_of_013_first_met_in_a_closed_folder(lib, edited, monkeypatch):
    page = with_a_page_in_notes(lib, of_013=True)
    if edited:
        page.write_bytes(page.read_bytes() + EDIT)
    before = page.read_bytes()
    os.chmod(page.parent, 0)
    for _ in range(2):
        lib.run()
    os.chmod(page.parent, 0o755)
    monkeypatch.setattr(run.time, "strftime", lambda f: "2027-01-01")
    lib.run()
    assert (page.read_bytes() == before) is edited and (b"2027-01-01" in page.read_bytes()) is not edited
    stub(lib.src / "Notes/Plan.gdoc", "okdoc2aaaaaa")
    lib.run()
    assert page.exists() is edited and (lib.dest / "Notes/Plan.docx").exists()


@can_close
def test_a_link_page_that_never_was_written_is_not_remembered(lib):
    (lib.src / "Notes").mkdir()
    lib.run()
    stub(lib.src / "Notes/Form.gform", "form1aaaaaaa")
    os.chmod(lib.dest / "Notes", 0)
    lib.run()
    assert lib.row("Notes/Form.gform")["link_rel"] == ""
    os.chmod(lib.dest / "Notes", 0o755)
    lib.run()
    assert (lib.dest / lib.row("Notes/Form.gform")["link_rel"]).is_file()


@pytest.mark.parametrize("trouble, status, says", [
    ("opening the original", "unreadable", "permission denied (Not today)"),
    ("reading the original", "unreadable", "permission denied (Not today)"),
    ("writing the copy", "failed", "gdocout can't write into {dest} (Not today). Check its permissions"),
], ids=["opening", "reading", "writing"])
def test_reading_and_writing_are_told_apart(lib, trouble, status, says):
    real, original = open, str(lib.src.resolve() / lib.rel)

    def no(*a):
        raise PermissionError(errno.EACCES, "Not today")

    def fake_open(path, *a, **kw):
        is_original = str(path) == original
        if trouble == ("opening the original" if is_original else "writing the copy") and "Report" in str(path):
            no()
        f = real(path, *a, **kw)
        return Unwilling(f, no) if is_original and trouble == "reading the original" else f

    lib.mp.setattr(run, "open", fake_open, raising=False)
    s = lib.run()
    assert s["counts"] == {status: 1} and lib.row()["note"].startswith(says.format(dest=lib.dest.resolve()))
    assert lib.files() == {}


class Unwilling:
    """An open file that can't be read."""

    def __init__(self, file, read):
        self.file, self.read = file, read

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.file.close()


# -- the whole destination --

def said_by(lib, capsys, *args, command="copy"):
    """What the command says, and its exit code."""
    where = [str(lib.src), "--dest", str(lib.dest)] if command == "copy" else [str(lib.dest)]
    code = cli.main([command, *where, *args])
    out = capsys.readouterr()
    assert "Traceback" not in out.err
    return code, out.err.strip().splitlines()[-1]


@can_close
@pytest.mark.parametrize("before", ["never copied", "copied"])
def test_a_closed_destination(lib, capsys, before):
    if before == "copied":
        lib.run()
        lib.new_version()
    lib.dest.mkdir(exist_ok=True)
    os.chmod(lib.dest, 0o555)
    closed = (2, "gdocout: " + CLOSED.format(lib.dest.resolve(), os.strerror(errno.EACCES)))
    assert said_by(lib, capsys) == closed
    if before == "copied":
        assert said_by(lib, capsys, command="report") == closed
        assert lib.files() == {lib.name: 1}


@can_close
def test_a_destination_in_a_closed_folder(lib, capsys):
    (lib.src.parent / "Shelf").mkdir(mode=0o555)
    lib.dest = lib.src.parent / "Shelf/a/b"
    assert said_by(lib, capsys) == (2, "gdocout: " + CLOSED.format((lib.src.parent / "Shelf").resolve(), os.strerror(errno.EACCES)))


@can_close
@pytest.mark.parametrize("mode", [0o555, 0o000])
def test_a_closed_folder_around_the_record(lib, capsys, mode):
    lib.run()
    os.chmod(lib.dest / ".gdocout", mode)
    code, said = said_by(lib, capsys)
    assert code == 2 and said.startswith("gdocout: gdocout can't write into ") and said.endswith(
        "Check its permissions, then run the same command again.")


@can_lock
@pytest.mark.parametrize("name", ["gdocout-report.html", ".gdocout/files.jsonl", ".gdocout/summary.json"])
def test_a_locked_file_of_gdocouts_own(lib, capsys, name):
    lib.run()
    lib.new_version()
    lock(lib.dest / name)
    assert said_by(lib, capsys) == (2, "gdocout: " + KEPT.format(name.split("/")[-1], os.strerror(errno.EPERM)))
    lib.expect(old=2)  # the files are done, and the record says so
    assert not list(lib.dest.rglob("*.tmp"))
    os.chflags(lib.dest / name, 0)
    assert lib.run()["this_run"].get("copied") is None


def test_the_totals_are_right_in_a_report_made_after_one_that_could_not_be_written(lib, monkeypatch, capsys):
    lib.run()
    (lib.src / "Another.txt").write_bytes(b"version 1")

    def locked(*a):
        raise PermissionError(errno.EPERM, "Not today")

    with monkeypatch.context() as mp:
        mp.setattr(run.report, "write", locked)
        assert said_by(lib, capsys) == (2, "gdocout: " + KEPT.format("gdocout-report.html", "Not today"))
    assert cli.main(["report", str(lib.dest)]) == 0
    page = (lib.dest / "gdocout-report.html").read_text(encoding="utf-8")
    data = json.loads(page.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0])
    assert data["summary"]["counts"] == {"copied": 2} and len(data["rows"]) == 2


@can_lock
@pytest.mark.parametrize("lib", ["browser"], indirect=True)
def test_a_locked_link_page_stays_this_files_page(lib):
    lib.signed_in = False
    lib.run()
    page = "Report (Google Docs link).html"
    lock(lib.dest / page)
    for _ in range(2):
        assert lib.run()["counts"] == {"not_shared": 1} and lib.res.code == run.EXIT_OK
        assert lib.row()["link_rel"] == page and [p.name for p in lib.dest.glob("*link*")] == [page]


def full(*a, **kw):
    raise OSError(errno.ENOSPC, "No space left on device")


def full_from(monkeypatch, what):
    """No room any more for this, and for nothing after it."""
    write, mkdir, save = report.Path.write_text, run.Path.mkdir, run.State.save
    if what == "the report":
        monkeypatch.setattr(report.Path, "write_text", lambda p, *a, **kw: full() if "report" in p.name else write(p, *a, **kw))
    elif what == "the manifest":
        monkeypatch.setattr(report.Path, "write_text", lambda p, *a, **kw: full() if "jsonl" in p.name else write(p, *a, **kw))
    elif what == "a link page":
        monkeypatch.setattr(run.Path, "write_bytes", full)
    elif what == "a folder":
        monkeypatch.setattr(run.Path, "mkdir", lambda p, *a, **kw: full() if p.name == "Notes" else mkdir(p, *a, **kw))
    else:
        left = [{"the record at first": 0, "the record later": 1}[what]]

        def save_until_full(self, entries):
            if left[0] <= 0:
                raise sqlite3.OperationalError("database or disk is full")
            left[0] -= 1
            save(self, entries)

        monkeypatch.setattr(run.State, "save", save_until_full)


@pytest.mark.parametrize("what", ["the report", "the manifest", "a link page", "a folder", "the record at first", "the record later"])
def test_a_full_disk(lib, fake_google, monkeypatch, capsys, what):
    (lib.src / "Notes").mkdir()
    stub(lib.src / "Form.gform", "form1aaaaaaa")
    with monkeypatch.context() as mp:
        full_from(mp, what)
        assert said_by(lib, capsys) == (1, "gdocout: " + FULL)
        assert not list(lib.dest.rglob("*.tmp")) + list(lib.dest.rglob("*-partial"))
    assert said_by(lib, capsys)[0] == 0
    assert lib.files()[lib.name] == 1 and (lib.dest / "Notes").is_dir() and len(list(lib.dest.glob("Form*"))) == 1


@pytest.mark.skipif(not hasattr(errno, "EDQUOT"), reason="this system has no such error")
@pytest.mark.parametrize("what", ["the report", "the manifest", "a link page", "a folder", "a file"])
def test_a_quota_that_is_used_up_is_a_full_disk(lib, monkeypatch, capsys, what):
    def used_up(*a, **kw):
        raise OSError(errno.EDQUOT, "Disc quota exceeded")

    (lib.src / "Notes").mkdir()
    stub(lib.src / "Form.gform", "form1aaaaaaa")
    monkeypatch.setitem(globals(), "full", used_up)
    if what == "a file":
        monkeypatch.setattr(run, "_copy_hashed", used_up)
    else:
        full_from(monkeypatch, what)
    code, said = said_by(lib, capsys)
    assert code == 1 and (said == "gdocout: " + FULL or what == "a file")
    if what == "a file":
        assert json.loads((lib.dest / ".gdocout/summary.json").read_text(encoding="utf-8"))["stopped"] == FULL


@pytest.mark.skipif(not hasattr(errno, "EDQUOT"), reason="this system has no such error")
@pytest.mark.parametrize("lib", ["converted", "browser"], indirect=True)
def test_a_quota_that_is_used_up_when_a_google_file_comes(lib, monkeypatch):
    ready, looks = run._ready, [1, 2] if lib.via_browser else [1]  # Google is asked without a browser first

    def used_up(path):
        if path.name == lib.name and looks.pop() == 1:
            raise OSError(errno.EDQUOT, "Disc quota exceeded")
        ready(path)

    monkeypatch.setattr(run, "_ready", used_up)
    s = lib.run()
    assert s["stopped"] == FULL and lib.res.code == run.EXIT_FAILED and "failed" not in s["counts"]


@pytest.mark.parametrize("why", ["ENOSPC", pytest.param("EDQUOT", marks=pytest.mark.skipif(not hasattr(errno, "EDQUOT"), reason="no such error here"))])
@pytest.mark.parametrize("command", ["copy", "link"])
@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_a_disk_that_fills_up_during_a_download(lib, fake_google, monkeypatch, capsys, command, why):
    """It isn't the connection that broke off, so one try is enough, and nothing else would fit either."""
    real, real_http = open, fetch.Http
    more = 6 if command == "copy" else 0

    def full():
        raise OSError(getattr(errno, why), "No space left on device")

    for i in range(more):
        stub(lib.src / f"More {i}.gdoc", f"okdoc{i}bbbbbb")
    monkeypatch.setattr(cli, "_pause", lambda s: pytest.fail("tried again"))
    with monkeypatch.context() as mp:
        mp.setattr(fetch, "open", lambda p, *a, **kw: full() if str(p).startswith(str(lib.dest.resolve())) else real(p, *a, **kw), raising=False)
        if command == "copy":
            s = lib.run()
            assert s["counts"] == {"pending": more + 1} and s["stopped"] == FULL and lib.res.code == run.EXIT_FAILED
        else:
            mp.setattr(cli.fetch, "Http", lambda **kw: real_http(timeout=10, rewrite=fake_google.rewrite, **kw))
            assert cli.main(["link", f"https://docs.google.com/document/d/{lib.gid}/edit", "--dest", str(lib.dest.resolve()), "--json"]) == 1
            assert json.loads(capsys.readouterr().out)["results"][0]["note"] == "couldn't save it (No space left on device)"
    asked = len([h for h in fake_google.hits if "export" in h])
    assert 1 <= asked <= (2 if more else 1) and not list(lib.dest.rglob("*-partial"))  # a run begins with two at once
    if more:
        assert lib.run()["counts"] == {"converted": more + 1} and lib.res.code == run.EXIT_OK


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_what_was_on_its_way_when_the_disk_filled_up_is_kept(lib, monkeypatch):
    """One file finds no room; the other one, already downloaded by then, is put in place and noted."""
    stub(lib.src / "Big.gdoc", "okdoc2aaaaaa")
    ready, export, small, no_room = run._ready, run.fetch.export, threading.Event(), threading.Event()

    def full_for_big(path):
        if path.name == "Big.docx":
            assert small.wait(20)
            no_room.set()
            full()
        ready(path)

    def slow(http, e, dest, place):
        small.set()
        assert no_room.wait(20)
        return export(http, e, dest, place)

    with monkeypatch.context() as mp:
        mp.setattr(run, "_ready", full_for_big)
        mp.setattr(run.fetch, "export", slow)
        s = lib.run()
    assert s["counts"] == {"converted": 1, "pending": 1} and s["stopped"] == FULL
    assert lib.files() == {lib.name: 1} and lib.row()["facts"]["sha256"]


def test_sqlites_own_words_for_a_full_disk(lib, monkeypatch, capsys):
    """The other tests act it out; here SQLite itself runs out of pages, and says so as it does for a disk."""
    for i in range(600):  # many short names: a long one with its folders can be more than Windows takes
        (lib.src / f"{i}.txt").write_bytes(b"x")
    init = run.State.__init__

    def small(self, path):
        init(self, path)
        self.db.execute("PRAGMA max_page_count = 8")

    monkeypatch.setattr(run.State, "__init__", small)
    assert said_by(lib, capsys) == (1, "gdocout: " + FULL)


@pytest.mark.parametrize("why, says", [
    ("attempt to write a readonly database", CLOSED),
    ("database is locked", "{} is in use ({}). If gdocout is already working on this copy, let it finish, then run the same command again."),
    ("disk I/O error", "gdocout can't use its record of this copy, {} ({}). If running the same command again doesn't help, choose a new destination."),
], ids=["read-only", "in-use", "other"])
def test_other_trouble_with_the_record(lib, monkeypatch, capsys, why, says):
    def refuse(self, entries):
        raise sqlite3.OperationalError(why)

    monkeypatch.setattr(run.State, "save", refuse)
    where = (lib.dest / ".gdocout").resolve()
    assert said_by(lib, capsys) == (2, "gdocout: " + says.format(where if says == CLOSED else where / "state.db", why))


def test_the_record_is_free_while_gdocout_looks_through_the_folder(lib, monkeypatch):
    """That can take minutes, and another run that wants to save something meanwhile gives up after five seconds."""
    walk, looked = run.inventory.walk, []

    def look(source):
        other = sqlite3.connect(str(lib.dest / ".gdocout/state.db"), timeout=0)
        other.execute("BEGIN IMMEDIATE")
        other.close()
        looked.append(source)
        return walk(source)

    monkeypatch.setattr(run.inventory, "walk", look)
    for _ in range(2):
        lib.run()
    assert len(looked) == 2


@pytest.mark.parametrize("command", ["copy", "report"])
def test_a_record_that_is_something_else(lib, capsys, command):
    lib.run()
    for p in (lib.dest / ".gdocout").glob("state.db*"):
        p.unlink()
    (lib.dest / ".gdocout/state.db").write_bytes(b"not a record at all " * 100)
    code, said = said_by(lib, capsys, command=command)
    assert code == 2 and said.startswith("gdocout: gdocout can't use its record of this copy, ") and "not a database" in said


@pytest.mark.parametrize("command, damage", [(c, d) for c in ("copy", "report") for d in (
    "files SET facts = '{bad'", "files SET extra = '[]'", "files SET warnings = '3'", "files SET mtime = 'soon'",
    "meta SET value = '{bad' WHERE key = '%s'" % {"copy": "moved", "report": "summary"}[c])])
def test_a_damaged_value_in_the_record(lib, capsys, command, damage):
    lib.run()
    con = sqlite3.connect(str(lib.dest / ".gdocout/state.db"))
    con.execute("UPDATE " + damage)
    con.commit()
    con.close()
    db = (lib.dest / ".gdocout/state.db").resolve()
    assert said_by(lib, capsys, command=command) == (2, f"gdocout: gdocout can't use its record of this copy, {db} (something in it is "
                                                     "damaged). If running the same command again doesn't help, choose a new destination.")
    lib.expect(old=1)


@pytest.mark.parametrize("what", ["the record", "a link page"])
@pytest.mark.parametrize("lib", ["copied", "converted"], indirect=True)
def test_trouble_while_saving_does_not_hide_a_ctrl_c(lib, monkeypatch, what):
    stub(lib.src / "Form.gform", "form1aaaaaaa")

    def ctrl_c(*a, **kw):
        full_from(monkeypatch, "the record at first" if what == "the record" else what)
        raise KeyboardInterrupt

    if lib.google:  # it comes when the download is done and not saved yet
        monkeypatch.setattr(run._Run, "_progress", lambda self, **kw: ctrl_c() if kw.get("done") else None)
    else:
        monkeypatch.setattr(run._Run, "_copy_one", ctrl_c)
    with pytest.raises(run.RunError) as e:
        lib.run()
    assert e.value.code == run.EXIT_INTERRUPTED and str(e.value) == FULL


@pytest.mark.parametrize("inside", ["Copy", "a/b"])
def test_a_destination_inside_a_file(lib, capsys, inside):
    wall = lib.src.parent / "file.txt"
    wall.write_bytes(b"mine")
    lib.dest = wall / inside
    assert said_by(lib, capsys) == (2, f"gdocout: {wall.resolve()} exists and isn't a folder.")
    assert wall.read_bytes() == b"mine"


@pytest.mark.parametrize("command", ["copy", "link"])
@pytest.mark.parametrize("inside", ["", "Backup/Copy"])
def test_a_drive_that_is_not_connected(lib, monkeypatch, capsys, command, inside):
    volumes = lib.src.parent.resolve() / "Volumes"
    (volumes / "Here").mkdir(parents=True)
    monkeypatch.setattr(run, "VOLUMES", volumes)
    monkeypatch.setattr(run.sys, "platform", "darwin")
    first = str(lib.src) if command == "copy" else "https://example.com/not-a-google-link"
    assert cli.main([command, first, "--dest", str(volumes / "USB" / inside)]) == 2
    assert capsys.readouterr().err == f"gdocout: {volumes / 'USB'} isn't there. Connect the drive, then run the same command again.\n"
    assert [p.name for p in volumes.iterdir()] == ["Here"]
    if command == "copy":
        assert cli.main(["copy", first, "--dest", str(volumes / "Here/Backup")]) == 0
        monkeypatch.setattr(run.sys, "platform", "linux")  # there it's a folder like any other
        assert cli.main(["copy", first, "--dest", str(volumes / "USB/Backup")]) == 0
