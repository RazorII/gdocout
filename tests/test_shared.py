"""Folders shared by link: reading Google's page of one, copying it, and coming back to it."""

import hashlib
import json
import os
import threading
from pathlib import Path

import pytest
from conftest import folder_page, item
from test_run import fast_pacer

from gdocout import cli, fetch, google, gui, report, run, shared
from gdocout.selection import Selection

ROOT = "rootfolder1aaaa"
LINK = "https://drive.google.com/drive/folders/" + ROOT
JPG = b"\xff\xd8" + b"x" * 200_000


@pytest.fixture
def folder(fake_google):
    f = fake_google
    f.folders[ROOT] = ("Club papers", [
        item("document", "okdoc1aaaaaa", "Minutes"), item("spreadsheet", "oksheet1aaaa", "Dues & fees"), item("image/jpeg", "photo1aaaaaa", "Harbour.JPG"),
        item("folder", "subfolder1aaa", "Older"), item("folder", "emptyfolder1a", "Empty"), item("document", "dloff1aaaaaa", "Locked"),
        item("form", "form1aaaaaaa", "Survey"), item("folder", "shortcut1aaaa", "Shortcut to a folder", target="elsewhere1aaa"),
        item("shortcut", "shortcut2aaaa", "Shortcut to a file")])
    f.folders["subfolder1aaa"] = ("Older", [item("presentation", "okslides1aaa", "Talk"), item("application/pdf", "pdf1aaaaaaaa", "Leaflet.pdf")])
    f.folders["emptyfolder1a"] = ("Empty", [])
    f.folders["elsewhere1aaa"] = ("Elsewhere", [item("document", "okdoc9aaaaaa", "Far away")])
    f.files["photo1aaaaaa"] = ("Harbour.JPG", JPG)
    f.files["pdf1aaaaaaaa"] = ("Leaflet.pdf", b"%PDF-1.7 leaflet")
    return f


def options(http, dest, source=LINK, **kw):
    return run.Options(source=source, dest=dest, http=http, pacer=kw.pop("pacer", fast_pacer()), retry_wait=0, say=kw.pop("say", lambda m: None), **kw)


def rels(found):
    return sorted(e.rel for e in found.inventory.entries)


# -- links -----------------------------------------------------------------
@pytest.mark.parametrize("url, want", [
    (LINK, (ROOT, "")), (LINK + "?usp=sharing", (ROOT, "")), (LINK + "?resourcekey=0-abc_DEF", (ROOT, "0-abc_DEF")),
    (f"https://drive.google.com/drive/u/1/folders/{ROOT}", (ROOT, "")), (f"drive.google.com/drive/mobile/folders/{ROOT}/", (ROOT, "")),
    (f"https://drive.google.com/embeddedfolderview?id={ROOT}#list", (ROOT, "")), (f"https://drive.google.com/folderview?id={ROOT}", (ROOT, "")),
    ("https://drive.google.com/drive/folders/", None), ("https://drive.google.com/drive/folders/../x", None),
    (f"https://drive.google.com.example.com/drive/folders/{ROOT}", None), (f"https://example.com/drive/folders/{ROOT}", None),
    (f"https://drive.google.com/file/d/{ROOT}/view", None), ("https://[broken/drive/folders/x", None),
    ("https://drive.google.com/drive/my-drive", None)])
def test_which_links_are_folders(url, want):
    assert google.folder_link(url) == want
    if want:
        assert google.parse_link(url) is None


def test_a_link_stays_a_link_on_the_command_line():
    parse = cli.build_parser().parse_args
    assert parse(["copy", LINK, "--dest", "x"]).source == LINK
    assert parse(["scan", "drive.google.com/drive/folders/" + ROOT]).source == "drive.google.com/drive/folders/" + ROOT
    assert parse(["scan", "some/folders/x"]).source == cli.Path("some/folders/x")


# -- Google's page ---------------------------------------------------------
def test_the_list_has_every_file_once_with_its_kind(folder, http):
    found = shared.look(http, (ROOT, ""))
    assert found.name == "Club papers" and sorted(found.inventory.dirs) == ["Empty", "Older", "Shortcut to a folder"]
    assert rels(found) == ["Dues & fees.gsheet", "Harbour.JPG", "Locked.gdoc", "Minutes.gdoc", "Older/Leaflet.pdf", "Older/Talk.gslides",
                           "Shortcut to a file", "Shortcut to a folder/Far away.gdoc", "Survey.gform"]
    by = {e.rel: e for e in found.inventory.entries}
    assert (by["Harbour.JPG"].kind, by["Harbour.JPG"].ext, by["Harbour.JPG"].is_online) == ("file", ".jpg", True)
    assert by["Minutes.gdoc"].gid == "okdoc1aaaaaa" and not by["Minutes.gdoc"].is_online
    assert by["Survey.gform"].status == "no_offline_format"
    assert by["Shortcut to a file"].status == "link" and "deleted" in by["Shortcut to a file"].note


@pytest.mark.parametrize("page", [
    b"", b"<html><title>Something new</title><body>Welcome</body></html>",
    folder_page("X", [item("document", "okdoc1aaaaaa", "A").replace("flip-entry-title", "title-of-entry")]),
    folder_page("X", [item("document", "okdoc1aaaaaa", "A").replace('id="entry-', 'id="e-')]),
    folder_page("X", [item("document", "okdoc1aaaaaa", "A").replace("href=", "data-href=")])])
def test_a_page_it_cannot_read_is_an_error_never_an_empty_folder(folder, http, tmp_path, page):
    folder.folders["subfolder1aaa"] = page
    with pytest.raises(shared.FolderError, match="isn't what gdocout expects"):
        shared.look(http, (ROOT, ""))
    with pytest.raises(run.RunError, match="isn't what gdocout expects") as err:
        run.copy_library(options(http, tmp_path / "Copy"))
    assert err.value.code == run.EXIT_FAILED


@pytest.mark.parametrize("gid, why", [("private1aaaa", "isn't shared"), ("nothing1aaaa", "no folder with this ID")])
def test_a_folder_that_cannot_be_opened_says_why(fake_google, http, gid, why):
    with pytest.raises(shared.FolderError, match=why):
        shared.look(http, (gid, ""))


def test_a_folder_inside_that_cannot_be_opened_is_named(folder, http):
    folder.folders[ROOT][1].append(item("folder", "private2aaaa", "Board only"))
    by = {e.rel: e for e in shared.look(http, (ROOT, "")).inventory.entries}
    assert by["Board only"].status == "unreadable" and "isn't shared" in by["Board only"].note and "Minutes.gdoc" in by


def test_a_page_cut_short_is_an_error(folder, http, monkeypatch):
    monkeypatch.setattr(shared, "MOST", 1500)
    with pytest.raises(shared.FolderError, match="more files than"):
        shared.look(http, (ROOT, ""))


def test_it_waits_when_google_asks_and_gives_up_in_the_end(folder, http):
    waits = []
    folder.throttle_next = 2
    assert len(shared.look(http, (ROOT, ""), wait=waits.append).inventory.entries) == 9 and waits == [2.0, 8.0]
    folder.throttle_next = 99
    with pytest.raises(shared.FolderError, match="slow down") as err:
        shared.look(http, (ROOT, ""), wait=waits.append)
    assert err.value.throttled


def test_folders_inside_each_other_end(folder, http):
    folder.folders["subfolder1aaa"] = ("Older", [item("folder", ROOT, "Round"), item("folder", "subfolder1aaa", "Itself"),
                                                 item("document", "okdoc3aaaaaa", "Note")])
    found = shared.look(http, (ROOT, ""))
    notes = {e.rel: e.note for e in found.inventory.entries}
    assert notes["Older/Round"] == "the same folder as the one being copied; not copied twice"
    assert notes["Older/Itself"] == "the same folder as Older, where its files are; not copied twice" and found.inventory.dirs == ["Empty", "Older", "Shortcut to a folder"]
    assert "Older/Note.gdoc" in rels(found) and len([h for h in folder.hits if "embeddedfolderview" in h]) == 4


def test_resource_keys_go_along(folder, http, tmp_path):
    folder.folders[ROOT] = ("K", [item("folder", "subfolder1aaa", "Older", key="0-folder"), item("image/jpeg", "photo1aaaaaa", "a.jpg", key="0-photo")])
    run.copy_library(options(http, tmp_path / "Copy", source=LINK + "?resourcekey=0-root"))
    for gid, key in ((ROOT, "0-root"), ("subfolder1aaa", "0-folder"), ("photo1aaaaaa", "0-photo")):
        assert any(gid in hit and "resourcekey=" + key in hit for hit in folder.hits), gid


# -- names -----------------------------------------------------------------
@pytest.mark.parametrize("name, want", [
    ("a/b\\c", "a_b_c"), ("../../etc/passwd", ".._.._etc_passwd"), ("..", "_"), (".", "_"), ("  ", "_"), ("a\x00b\nc", "a_b_c"),
    ("Ann & Bo <3", "Ann & Bo <3"), ("x" * 300 + ".pdf", "x" * 196 + ".pdf"), ("é" * 300, "é" * 100), ("x" * 199 + " y", "x" * 199)])
def test_names_are_made_safe(monkeypatch, name, want):
    monkeypatch.setattr(shared.sys, "platform", "darwin")
    assert shared.clean(name) == want


@pytest.mark.parametrize("name, want", [("a:b?.txt", "a_b_.txt"), ("end. ", "end"), ("con.txt", "_con.txt"), ("x" * 199 + "." + "y" * 30, "x" * 199), ("Console.txt", "Console.txt")])
def test_names_windows_refuses(monkeypatch, name, want):
    monkeypatch.setattr(shared.sys, "platform", "win32")
    assert shared.clean(name) == want


def test_no_name_leaves_the_copy(folder, http, tmp_path):
    folder.folders[ROOT] = ("..", [item("image/jpeg", "photo1aaaaaa", "../../out.jpg"), item("folder", "subfolder1aaa", "../up"),
                                   item("document", "okdoc1aaaaaa", "/etc/x")])
    assert run.copy_library(options(http, tmp_path / "in" / "Copy")).code == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in"] and [p.name for p in (tmp_path / "in").iterdir()] == ["Copy"]
    assert (tmp_path / "in/Copy/.._.._out.jpg").read_bytes() == JPG and (tmp_path / "in/Copy/.._up/Leaflet.pdf").exists()


def test_files_with_one_name_all_arrive_and_keep_their_names(folder, http, tmp_path):
    folder.files.update({"scan1aaaaaaa": ("Scan.pdf", b"one"), "scan2aaaaaaa": ("Scan.pdf", b"two"), "scan3aaaaaaa": ("scan.PDF", b"three")})
    items = [item("application/pdf", "scan2aaaaaaa", "Scan.pdf"), item("application/pdf", "scan1aaaaaaa", "Scan.pdf"),
             item("application/pdf", "scan3aaaaaaa", "scan.PDF"), item("document", "okdoc1aaaaaa", "Minutes"), item("document", "okdoc2aaaaaa", "Minutes")]
    folder.folders[ROOT] = ("Twins", items)
    dest = tmp_path / "Copy"
    assert run.copy_library(options(http, dest)).code == 0
    first = {p.name: p.read_bytes() for p in dest.iterdir() if p.is_file()}
    assert (first["Scan.pdf"], first["Scan (2).pdf"], first["scan (3).PDF"]) == (b"one", b"two", b"three")
    assert {"Minutes.docx", "Minutes (2).docx"} <= set(first)
    items.reverse()
    assert run.copy_library(options(http, dest)).summary["counts"] == {"copied": 3, "converted": 2}
    assert {p.name for p in dest.iterdir() if p.is_file()} == set(first)


def test_a_new_file_with_the_same_name_loses_nothing(folder, http, tmp_path):
    folder.files.update({"mmm1aaaaaaa": ("Scan.pdf", b"first"), "aaa1aaaaaaa": ("Scan.pdf", b"later")})
    folder.folders[ROOT] = ("Twins", [item("application/pdf", "mmm1aaaaaaa", "Scan.pdf")])
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest))
    folder.folders[ROOT][1].append(item("application/pdf", "aaa1aaaaaaa", "Scan.pdf"))
    assert run.copy_library(options(http, dest)).summary["counts"] == {"copied": 2}
    assert sorted(p.read_bytes() for p in dest.glob("Scan*.pdf")) == [b"first", b"later"]


@pytest.fixture
def twins(folder):
    """Two PDFs, two Docs and two folders, each pair with one name; the first of each pair has the lower ID."""
    folder.files.update({"aaa1aaaaaaa": ("Scan.pdf", b"first"), "bbb1aaaaaaa": ("Scan.pdf", b"second"),
                         "inside1aaaaa": ("a.txt", b"in folder 1"), "inside2aaaaa": ("a.txt", b"in folder 2")})
    folder.folders["folder1aaaaa"] = ("Photos", [item("text/plain", "inside1aaaaa", "a.txt")])
    folder.folders["folder2aaaaa"] = ("Photos", [item("text/plain", "inside2aaaaa", "a.txt")])
    items = [item("application/pdf", "aaa1aaaaaaa", "Scan.pdf"), item("document", "okdoc1aaaaaa", "Notes"), item("folder", "folder1aaaaa", "Photos"),
             item("application/pdf", "bbb1aaaaaaa", "Scan.pdf"), item("document", "okdoc2aaaaaa", "Notes"), item("folder", "folder2aaaaa", "Photos")]
    folder.folders[ROOT] = ("Twins", items)
    folder.items = items
    return folder


def record(dest):
    st = run.State(dest / ".gdocout/state.db")
    try:
        return st.load()
    finally:
        st.close()


@pytest.mark.parametrize("flat", [False, True])
def test_when_one_of_two_with_the_same_name_goes_the_other_keeps_its_place(twins, http, tmp_path, flat):
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest, flat=flat))
    before = {p.relative_to(dest).as_posix(): p.read_bytes() for p in dest.rglob("*") if p.is_file() and ".gdocout" not in p.parts and p.name != run.REPORT_NAME}
    ids = {rel: (e.gid, e.out_rel) for rel, e in record(dest).items()}
    assert before["Scan.pdf"] == b"first" and before["Scan (2).pdf"] == b"second" and len(before) == 6
    del twins.items[:3]
    s = run.copy_library(options(http, dest, flat=flat)).summary
    assert s["counts"] == {"converted": 1, "copied": 2, "source_gone": 3}
    assert {n: (dest / n).read_bytes() for n in before} == before and {rel: (e.gid, e.out_rel) for rel, e in record(dest).items()} == ids
    # and a third one, wherever Google lists it, gets a name nobody had, also when it's refused
    twins.files["0aa1aaaaaaa"] = ("Scan.pdf", b"third")
    twins.items[:0] = [item("application/pdf", "0aa1aaaaaaa", "Scan.pdf"), item("application/pdf", "0dloff1aaaa", "Scan.pdf")]
    twins.files["0dloff1aaaa"] = (200, HTML, b"<html><title>Google Drive - Can&#39;t download file</title></html>")
    run.copy_library(options(http, dest, flat=flat))
    got = record(dest)
    assert {n: (dest / n).read_bytes() for n in before} == before and got["Scan.pdf"].status == "source_gone"
    assert sorted((got[f"Scan ({n}).pdf"].gid, got[f"Scan ({n}).pdf"].status) for n in (3, 4)) == [("0aa1aaaaaaa", "copied"), ("0dloff1aaaa", "download_off")]


def test_a_renamed_file_comes_under_its_new_name(twins, http, tmp_path):
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest))
    twins.items[0] = item("application/pdf", "aaa1aaaaaaa", "Contract.pdf")
    run.copy_library(options(http, dest))
    assert (dest / "Contract.pdf").read_bytes() == b"first" and (dest / "Scan.pdf").read_bytes() == b"first" and (dest / "Scan (2).pdf").read_bytes() == b"second"


def test_names_gdocout_needs_itself_are_not_given_away(folder, http, tmp_path):
    folder.files["state1aaaaaa"] = ("state.db", b"not a record")
    folder.folders["subfolder1aaa"] = (".gdocout", [item("application/pdf", "state1aaaaaa", "state.db")])
    folder.folders[ROOT] = ("X", [item("folder", "subfolder1aaa", ".gdocout"), item("text/html", "pdf1aaaaaaaa", run.REPORT_NAME)])
    dest = tmp_path / "Copy"
    assert run.copy_library(options(http, dest)).summary["counts"] == {"copied": 2}
    assert (dest / ".gdocout (2)/state.db").read_bytes() == b"not a record" and (dest / ".gdocout/state.db").read_bytes() != b"not a record"
    assert (dest / run.REPORT_NAME).read_bytes() != b"%PDF-1.7 leaflet"


def test_folders_too_deep_for_this_computer_fail_by_name(folder, http, tmp_path):
    windows = os.name == "nt"  # GitHub's has long paths turned on, so there the end comes later
    levels = (32_767 if windows else os.pathconf(tmp_path, "PC_PATH_MAX")) // 190 + 2
    for i in range(levels):
        folder.folders[f"deep{i}aaaaaaa"] = ("d", [item("folder", f"deep{i + 1}aaaaaaa", "x" * 190), item("image/jpeg", "photo1aaaaaa", "a.jpg")])
    folder.folders[f"deep{levels}aaaaaaa"] = ("d", [])
    folder.folders[ROOT] = ("Deep", [item("folder", "deep0aaaaaaa", "Top"), item("document", "okdoc1aaaaaa", "Minutes")])
    said = []
    if windows:
        with pytest.raises(run.RunError, match="too long for Windows: Top/xxx.*With --flat"):
            run.copy_library(options(http, tmp_path / "Copy"))
        return
    res = run.copy_library(options(http, tmp_path / "Copy", say=said.append))
    assert res.code == run.EXIT_FAILED and res.summary["counts"]["failed"] >= 1 and (tmp_path / "Copy/Minutes.docx").exists()
    assert res.summary["counts"]["copied"] >= 2 and any("xxx" in m for m in said)


def test_a_path_too_long_for_windows_is_an_error_before_anything_is_copied(folder, http, tmp_path, monkeypatch):
    monkeypatch.setattr(run, "LONGEST", len(str(tmp_path / "Copy")) + 100)
    folder.folders[ROOT][1].append(item("folder", "deepfolder1aa", "x" * 101))
    folder.folders["deepfolder1aa"] = ("d", [])
    with pytest.raises(run.RunError, match="too long for Windows: xxx.*With --flat"):
        run.copy_library(options(http, tmp_path / "Copy"))
    assert not list((tmp_path / "Copy").rglob("*.docx"))
    assert run.copy_library(options(http, tmp_path / "Flat", flat=True)).code == run.EXIT_OK
    monkeypatch.setattr(run, "LONGEST", len(str(tmp_path / "Copy")) + 101 + 1)
    assert run.copy_library(options(http, tmp_path / "Fits")).code == run.EXIT_OK


def test_a_folder_whose_link_cannot_be_read_is_an_error(folder, http):
    folder.folders[ROOT][1].append(item("folder", "subfolder2aaa", "New kind").replace("/drive/folders/", "/drive/somewhere/"))
    with pytest.raises(shared.FolderError, match="isn't what gdocout expects"):
        shared.look(http, (ROOT, ""))


# -- a whole copy ----------------------------------------------------------
def test_a_whole_folder(folder, http, tmp_path):
    dest = tmp_path / "Copy"
    res = run.copy_library(options(http, dest))
    s = res.summary
    assert res.code == run.EXIT_OK and s["finished"] and s["source"] == LINK
    assert s["counts"] == {"converted": 4, "copied": 2, "download_off": 1, "no_offline_format": 1, "link": 1}
    assert (dest / "Harbour.JPG").read_bytes() == JPG and (dest / "Older/Leaflet.pdf").read_bytes() == b"%PDF-1.7 leaflet"
    assert (dest / "Minutes.docx").exists() and (dest / "Dues & fees.xlsx").exists() and (dest / "Older/Talk.pptx").exists()
    assert (dest / "Empty").is_dir() and (dest / "Locked (Google Docs link).html").exists()
    assert int(os.stat(dest / "Harbour.JPG").st_mtime) == 1798348848
    assert not list(dest.rglob("*" + fetch.PARTIAL))
    rows = {r["rel"]: r for r in map(json.loads, (dest / ".gdocout/files.jsonl").read_text(encoding="utf-8").splitlines())}
    assert rows["Harbour.JPG"]["out_size"] == len(JPG) and rows["Harbour.JPG"]["facts"]["sha256"] == hashlib.sha256(JPG).hexdigest()


def test_the_report_shows_the_size_and_the_link(folder, http, tmp_path):
    run.copy_library(options(http, tmp_path / "Copy"))
    st = run.State(tmp_path / "Copy/.gdocout/state.db")
    try:
        row = next(r for r in report.rows(st.load().values()) if r["p"] == "Harbour.JPG")
    finally:
        st.close()
    assert row["s"] == len(JPG) and row["u"].endswith("photo1aaaaaa") and row["o"] == "Harbour.JPG"


def test_a_second_run_fetches_only_whats_new_and_keeps_edits(folder, http, tmp_path):
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest))
    (dest / "Older/Leaflet.pdf").write_bytes(b"my notes")
    folder.folders["subfolder1aaa"][1].append(item("text/plain", "text1aaaaaaa", "New.txt"))
    folder.files["text1aaaaaaa"] = ("New.txt", b"new")
    folder.folders[ROOT][1].pop(0)  # "Minutes" was taken out of the folder
    folder.hits.clear()
    s = run.copy_library(options(http, dest)).summary
    assert (dest / "Older/New.txt").read_bytes() == b"new" and (dest / "Older/Leaflet.pdf").read_bytes() == b"my notes"
    assert (dest / "Minutes.docx").exists() and s["counts"]["source_gone"] == 1
    assert [h for h in folder.hits if h.startswith("/usercontent")] == [h for h in folder.hits if "text1aaaaaaa" in h]


def test_a_second_run_that_cannot_see_the_folder_changes_nothing(folder, http, tmp_path):
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest))
    before = (dest / run.REPORT_NAME).read_bytes()
    good = folder.folders.pop(ROOT)
    with pytest.raises(run.RunError, match="no folder with this ID"):
        run.copy_library(options(http, dest))
    assert (dest / run.REPORT_NAME).read_bytes() == before
    folder.folders[ROOT] = good
    assert run.copy_library(options(http, dest)).summary["counts"]["converted"] == 4


def test_stopping_while_it_looks_leaves_the_record_alone(folder, http, tmp_path):
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest))
    stop = threading.Event()
    stop.set()
    with pytest.raises(run.RunError, match="Stopped before") as err:
        run.copy_library(options(http, dest, cancel=stop))
    assert err.value.code == run.EXIT_INTERRUPTED
    assert "source_gone" not in run.copy_library(options(http, dest)).summary["counts"]


def test_choices_hold_for_a_shared_folder_too(folder, http, tmp_path):
    s = run.copy_library(options(http, tmp_path / "A", selection=Selection(only=["pdf"]))).summary
    assert s["counts"]["copied"] == 1 and s["counts"]["skipped"] >= 4 and (tmp_path / "A/Older/Leaflet.pdf").exists()
    run.copy_library(options(http, tmp_path / "B", flat=True, formats={"document": ["pdf"]}))
    assert (tmp_path / "B/Leaflet.pdf").exists() and not (tmp_path / "B/Older").exists()


def test_another_folder_does_not_go_into_the_same_copy(folder, http, tmp_path):
    run.copy_library(options(http, tmp_path / "Copy"))
    with pytest.raises(run.RunError, match="a copy of a different folder"):
        run.copy_library(options(http, tmp_path / "Copy", source=LINK.replace(ROOT, "subfolder1aaa")))


@pytest.mark.parametrize("source", ["https://docs.google.com/document/d/okdoc1aaaaaa/edit", "https://example.com/folders/x"])
def test_another_link_is_not_taken_for_a_folder(http, tmp_path, source):
    with pytest.raises(run.RunError, match="isn't a link to a Google Drive folder"):
        run.copy_library(options(http, tmp_path / "Copy", source=source))
    with pytest.raises(run.RunError, match="isn't a link to a Google Drive folder"):
        run.scan(source, http=http)


def test_a_scan_tells_what_a_copy_would_do_and_writes_nothing(folder, http, tmp_path, monkeypatch, capsys):
    s = run.scan(LINK, http=http)
    assert (s["files"], s["to_download"], s["to_export"], s["to_copy"], s["folders"], s["name"]) == (9, 2, 5, 0, 3, "Club papers")
    monkeypatch.setattr(run.fetch, "Http", lambda **kw: http)
    assert cli.main(["scan", LINK]) == 0
    assert "2 ordinary files to download" in capsys.readouterr().out
    assert not list(tmp_path.iterdir()) and not any(h.startswith(("/usercontent", "/docs")) for h in folder.hits)


# -- one ordinary file -----------------------------------------------------
HTML = "text/html; charset=utf-8"


@pytest.mark.parametrize("answer, status, words", [
    ((200, HTML, b"<html><title>Google Drive - Can&#39;t download file</title></html>"), "download_off", "owner turned that off"),
    ((200, HTML, b"<html><title>Google Drive - Quota exceeded</title></html>"), "failed", "Quota exceeded"),
    ((200, HTML, b"<html><title>Google Drive - Virus scan warning</title></html>"), "failed", "Virus scan warning"),
    ((403, HTML, b"<html><title>Sorry</title></html>"), "failed", "answered 403"),
    ((404, HTML, b"<html></html>"), "not_found", "no file with this ID"),
    ((500, HTML, b"<html></html>"), "failed", "gave up after 3 tries"),
    ((200, "application/octet-stream", b"abc", {"Content-Length": "5000", "Content-Disposition": 'attachment; filename="a.jpg"'}), "failed", "broke off (3 of 5000 bytes)")])
def test_an_answer_that_isnt_the_file_is_never_saved_as_it(folder, http, tmp_path, answer, status, words):
    folder.files["photo1aaaaaa"] = answer
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest))
    st = run.State(dest / ".gdocout/state.db")
    try:
        e = st.load()["Harbour.JPG"]
    finally:
        st.close()
    assert e.status == status and words in e.note, e.note
    assert not (dest / "Harbour.JPG").exists() and not list(dest.rglob("*" + fetch.PARTIAL))
    assert (dest / "Harbour (Google Drive link).html").exists() == (status == "download_off")


def test_a_web_page_that_was_shared_as_a_file_is_saved(folder, http, tmp_path):
    folder.files["photo1aaaaaa"] = ("Harbour.JPG", b"<html><title>Google Drive - Can't download file</title></html>")
    assert run.copy_library(options(http, tmp_path / "Copy")).summary["counts"]["copied"] == 2


@pytest.mark.parametrize("header, want", [
    ('attachment; filename="a;b.pdf"', "a;b.pdf"), ('attachment; filename="say \\"hi\\".pdf"; size=3', 'say "hi".pdf'),
    ("attachment; filename=plain.pdf; x=1", "plain.pdf"), ("attachment; filename=\"_.pdf\"; filename*=UTF-8''%C3%A9%3B.pdf", "\u00e9;.pdf"),
    ("attachment", ""), ("", "")])
def test_the_name_a_download_comes_with(header, want):
    assert fetch._filename(header) == want


# -- the link command ------------------------------------------------------
@pytest.fixture
def link(tmp_path, folder, http, monkeypatch, capsys):
    monkeypatch.setattr(cli.fetch, "Http", lambda **kw: http)
    monkeypatch.setattr(cli, "_pause", lambda s: None)
    monkeypatch.setattr(run, "Pacer", lambda **kw: fast_pacer())

    def go(*urls, code=0, args=()):
        got = cli.main(["link", *urls, "--dest", str(tmp_path / "Saved"), "--json", *args])
        out = capsys.readouterr().out
        assert got == code, out
        return json.loads(out)["results"]
    go.dest = tmp_path / "Saved"
    return go


def test_link_takes_a_folder_and_continues_it(link, folder):
    [r] = link(LINK)
    assert r["file"] == str(link.dest / "Club papers") and "6 of 9 files saved" in r["note"] and r["status"] == "copied"
    assert (link.dest / "Club papers/Older/Leaflet.pdf").exists()
    folder.hits.clear()
    link(LINK)
    assert sorted(p.name for p in link.dest.iterdir()) == ["Club papers"] and not any(h.startswith("/usercontent") for h in folder.hits)


def test_a_folder_nothing_came_from_is_not_called_copied(link, folder):
    folder.folders[ROOT] = ("Locked", [item("document", "dloff1aaaaaa", "Locked")])
    [r] = link(LINK, code=1)
    assert r["status"] == "failed" and "0 of 1 file saved; 1 download turned off" in r["note"]


def test_two_shortcuts_are_not_called_one(link, folder):
    folder.folders[ROOT] = ("Mixed", [item("document", "okdoc1aaaaaa", "One"), item("shortcut", "shortcut3aaaa", "Two"),
                                      item("shortcut", "shortcut4aaaa", "Three")])
    assert "1 of 3 files saved; 2 shortcuts, not followed." in link(LINK)[0]["note"]


def test_an_empty_folder_is_no_failure(link, folder):
    folder.folders[ROOT] = ("Nothing", [])
    assert link(LINK)[0]["status"] == "copied"


def two_folders(folder):
    folder.folders["folder2aaaaa"] = ("Second", [item("document", "okdoc2aaaaaa", "Two")])
    return LINK, LINK.replace(ROOT, "folder2aaaaa")


def test_stopping_by_hand_stops_the_other_links_too(link, folder, monkeypatch):
    def stop(self, entries):
        raise KeyboardInterrupt
    monkeypatch.setattr(run._Run, "_export_stage", stop)
    assert len(link(*two_folders(folder), code=run.EXIT_INTERRUPTED)) == 1
    assert not any("folder2aaaaa" in h for h in folder.hits)


def test_when_google_asks_to_slow_down_no_other_link_is_tried(link, folder, monkeypatch):
    monkeypatch.setattr(shared, "WAITS", ())
    folder.throttle_next = 1
    r = link(*two_folders(folder), "https://docs.google.com/document/d/okdoc1aaaaaa/edit", code=run.EXIT_THROTTLED)
    assert ["slow down" in x["note"] for x in r] == [True] * 3 and len(folder.hits) == 1


@pytest.fixture
def tabs(monkeypatch, tmp_path):
    """Every address opened in the browser; nothing ever arrives."""
    opened = []
    monkeypatch.setattr(cli.browser, "open_url", lambda url, *a, **kw: opened.append(url))
    monkeypatch.setattr(cli.browser, "wait_for_download", lambda *a, **kw: cli.browser.Download(None))
    return opened


def test_the_account_goes_along_for_a_folder(link, folder, tabs, tmp_path):
    folder.folders[ROOT] = ("Private", [item("document", "private1aaaa", "Secret"), item("document", "okdoc1aaaaaa", "Open")])
    link(LINK, args=["--browser", "--account", "me@example.org", "--downloads", str(tmp_path)])
    assert len(tabs) == 1 and "private1aaaa" in tabs[0] and "authuser=me%40example.org" in tabs[0].replace("@", "%40")


def test_an_account_makes_no_sense_for_a_folder_on_this_computer(tmp_path, capsys):
    assert cli.main(["copy", str(tmp_path), "--dest", str(tmp_path / "x"), "--account", "me@example.org"]) == 2
    assert "--account is for the link of a shared folder" in capsys.readouterr().err


def test_it_says_that_ordinary_files_do_not_come_through_the_browser(link, folder, http, tabs, tmp_path):
    folder.files["photo1aaaaaa"] = (200, HTML, b"<html><title>Google Drive - Can&#39;t download file</title></html>")
    said = []
    run.copy_library(options(http, tmp_path / "Copy", say=said.append, browser="default", downloads=tmp_path))
    assert any(m.startswith("1 ordinary file Google refused can't come through your browser") for m in said)
    [r] = link("https://drive.google.com/file/d/private1aaaa/view", code=1, args=["--browser", "--downloads", str(tmp_path)])
    assert r["status"] == "not_shared" and "download it in the browser yourself" in r["note"] and "this document" not in r["note"]


def test_link_takes_folders_files_and_docs_together(link):
    r = link(LINK, "https://drive.google.com/file/d/photo1aaaaaa/view?usp=sharing", "https://docs.google.com/document/d/okdoc1aaaaaa/edit",
             "https://drive.google.com/open?id=private1aaaa", LINK.replace(ROOT, "nothing1aaaa"), code=1)
    assert [x["status"] for x in r] == ["copied", "copied", "converted", "not_shared", "failed"]
    link("https://drive.google.com/file/d/pdf1aaaaaaaa/view", "https://docs.google.com/document/d/okdoc1aaaaaa/edit", code=0)
    assert (link.dest / "Harbour.JPG").read_bytes() == JPG and "no folder with this ID" in r[4]["note"]


def test_link_keeps_the_file_that_is_there(link):
    url = "https://drive.google.com/file/d/photo1aaaaaa/view"
    assert [Path(link(url)[0]["file"]).name for _ in range(2)] == ["Harbour.JPG", "Harbour (2).JPG"]


def test_a_link_that_only_has_an_id_still_finds_a_doc(link):
    [r] = link("https://drive.google.com/open?id=okdoc1aaaaaa")
    assert r["status"] == "converted" and r["file"].endswith(".docx")


# -- the window ------------------------------------------------------------
def test_the_window_scans_and_copies_a_shared_folder(folder, http, tmp_path, monkeypatch):
    monkeypatch.setattr(run.fetch, "Http", lambda **kw: http)
    monkeypatch.setattr(run, "Pacer", lambda **kw: fast_pacer())
    form = {"source": LINK, "dest": str(tmp_path / "Copy")}
    s = gui.scan_form(form)
    assert (s["name"], s["to_download"], s["to_export"]) == ("Club papers", 2, 5)
    job = gui.Job()
    gui.start_job(job, form)
    job.thread.join(timeout=60)
    assert job.code == 0 and not job.error and (tmp_path / "Copy/Older/Leaflet.pdf").exists()


def test_the_window_opens_with_a_link(monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(gui.webbrowser, "open", opened.append)
    monkeypatch.setattr(gui.threading.Event, "wait", lambda self, timeout=None: True)
    assert cli.main(["gui", "--source", LINK]) == 0
    assert opened[0].endswith("#" + gui.urlencode({"source": LINK}))
