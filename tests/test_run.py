"""Whole runs against a fake Google: every outcome, pacing, resume and the safety checks."""

import json
import os
import re
import shutil
import socketserver
import sqlite3
import sys
import threading
import zipfile
from importlib import resources

import pytest
from conftest import make_docx, stub

from gdocout import cli, fetch, inventory, placeholders, run
from gdocout.pacing import Pacer
from gdocout.selection import Selection


@pytest.fixture(autouse=True)
def quick_goodbye(monkeypatch):
    """The fake Google looks every half second whether it should stop; with this many tests that adds up."""
    monkeypatch.setattr(socketserver.BaseServer.serve_forever, "__defaults__", (0.01,))


def fast_pacer(**kw):
    args = dict(start=2, maximum=4, ramp_every=2, first_pause=0.05, max_pause=0.2, give_up_after=3, min_gap=0, sleep_cap=0.01)
    args.update(kw)
    return Pacer(**args)


def options(src, dest, fake, **kw):
    return run.Options(source=src, dest=dest, http=fetch.Http(timeout=10, rewrite=fake.rewrite),
                       pacer=kw.pop("pacer", fast_pacer()), retry_wait=0, say=lambda m: None, **kw)


@pytest.fixture
def library(tmp_path):
    src = tmp_path / "Drive"
    stub(src / "Work/Plan.gdoc", "okdoc1aaaaaa")
    stub(src / "Work/Budget.gsheet", "oksheet1aaaa")
    stub(src / "Work/Deck.gslides", "okslides1aaa")
    stub(src / "Work/Locked.gdoc", "dloff1aaaaaa")
    stub(src / "Work/Secret.gdoc", "private1aaaa")
    stub(src / "Old/Deleted.gdoc", "gone1aaaaaaa")
    stub(src / "Old/Survey.gform", "form1aaaaaaa")
    stub(src / "Old/Places.gmap", "map1aaaaaaaa")
    stub(src / "Old/Report.docx.gdoc", "okdoc2aaaaaa")
    (src / "Old/Report.docx").write_bytes(b"a real Word file")
    (src / "photo.jpg").write_bytes(b"\xff\xd8" + b"x" * 5000)
    (src / "Empty").mkdir()
    (src / ".DS_Store").write_bytes(b"x")
    return src


def test_full_run(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    res = run.copy_library(options(library, dest, fake_google))
    s = res.summary
    assert res.code == run.EXIT_OK and s["finished"]
    assert s["counts"] == {"converted": 5, "copied": 2, "download_off": 1, "not_shared": 1, "not_found": 1,
                           "no_offline_format": 1, "ignored": 1}
    # outputs exist, are valid, and the structure is kept
    assert zipfile.ZipFile(dest / "Work/Plan.docx").testzip() is None
    assert (dest / "Work/Budget.xlsx").exists() and (dest / "Work/Deck.pptx").exists() and (dest / "Old/Places.kmz").exists()
    assert (dest / "Old/Report.docx").read_bytes() == b"a real Word file"
    assert (dest / "Old/Report (from Google Docs).docx").exists()
    assert (dest / "photo.jpg").read_bytes() == (library / "photo.jpg").read_bytes()
    assert (dest / "Empty").is_dir()
    assert not (dest / ".DS_Store").exists()
    # link pages stand in for what couldn't be saved, and only for those
    assert (dest / "Work/Locked (Google Docs link).html").exists()
    assert (dest / "Work/Secret (Google Docs link).html").exists()
    assert "no download of a form" in (dest / "Old/Survey (Google Forms link).html").read_text(encoding="utf-8")
    assert not list(dest.rglob("Deleted*"))
    # nothing half-written is left behind
    assert not list(dest.rglob("*" + fetch.PARTIAL))
    # report, manifest, summary
    html = (dest / "gdocout-report.html").read_text(encoding="utf-8")
    assert "Work/Locked.gdoc" in html and "/*__GDOCOUT_DATA__*/" not in html
    lines = (dest / ".gdocout/files.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 12 and all(json.loads(x)["rel"] for x in lines)
    assert s["attention"]["download_off"]["examples"] == ["Work/Locked.gdoc"]
    assert s["attention"]["not_shared"]["examples"] == ["Work/Secret.gdoc"]
    # facts read from the files
    rows = {json.loads(x)["rel"]: json.loads(x) for x in lines}
    assert rows["Work/Budget.gsheet"]["facts"]["sheets"] == 3
    assert rows["Work/Deck.gslides"]["facts"]["slides"] == 2
    assert rows["photo.jpg"]["facts"]["sha256"]


def test_second_run_asks_google_nothing(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    run.copy_library(options(library, dest, fake_google))
    before = len(fake_google.hits)
    res = run.copy_library(options(library, dest, fake_google))
    assert len(fake_google.hits) == before and res.code == run.EXIT_OK
    assert sorted(p.name for p in (dest / "Old").iterdir()) == [
        "Places.kmz", "Report (from Google Docs).docx", "Report.docx", "Survey (Google Forms link).html"]


def test_recheck_asks_again_about_refusals_only(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    run.copy_library(options(library, dest, fake_google))
    before = len(fake_google.hits)
    run.copy_library(options(library, dest, fake_google, recheck=True))
    asked = {h.split("/")[4] for h in fake_google.hits[before:]}
    assert asked == {"dloff1aaaaaa", "private1aaaa", "gone1aaaaaaa"}


def test_changed_source_file_is_copied_again(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    run.copy_library(options(library, dest, fake_google))
    (library / "photo.jpg").write_bytes(b"new picture")
    run.copy_library(options(library, dest, fake_google))
    assert (dest / "photo.jpg").read_bytes() == b"new picture"


def test_flat_layout(library, tmp_path, fake_google):
    dest = tmp_path / "Flat"
    res = run.copy_library(options(library, dest, fake_google, flat=True))
    assert res.code == run.EXIT_OK
    files = sorted(p.name for p in dest.iterdir() if p.is_file())
    assert "Plan.docx" in files and "Report (from Google Docs).docx" in files and "photo.jpg" in files
    assert not [p for p in dest.iterdir() if p.is_dir() and p.name != ".gdocout"]


def test_limit_takes_a_sample(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    res = run.copy_library(options(library, dest, fake_google, limit=2, selection=Selection(copy=False)))
    s = res.summary
    assert s["this_run"].get("converted", 0) + s["this_run"].get("download_off", 0) + s["this_run"].get("not_shared", 0) \
        + s["this_run"].get("not_found", 0) == 2
    assert not s["finished"] and s["counts"]["pending"] > 0
    res = run.copy_library(options(library, dest, fake_google))
    assert res.summary["finished"]


def test_throttling_slows_down_and_still_finishes(tmp_path, fake_google):
    src = tmp_path / "Drive"
    for i in range(6):
        stub(src / f"doc{i}.gdoc", f"okdoc{i}aaaaaaa")
    fake_google.throttle_next = 3  # like Google: the connection is slowed, not one file
    res = run.copy_library(options(src, tmp_path / "Copy", fake_google))
    assert res.code == run.EXIT_OK and res.summary["counts"] == {"converted": 6}
    assert res.summary["this_run"]["pauses"] >= 1


def test_gives_up_when_google_keeps_refusing_then_resumes(tmp_path, fake_google):
    src = tmp_path / "Drive"
    for i in range(4):
        stub(src / f"doc{i}.gdoc", f"okdoc{i}aaaaaaa")
    fake_google.always_429 = True
    res = run.copy_library(options(src, tmp_path / "Copy", fake_google))
    assert res.code == run.EXIT_THROTTLED and "half an hour" in res.summary["stopped"]
    assert res.summary["counts"] == {"pending": 4}
    fake_google.always_429 = False
    res = run.copy_library(options(src, tmp_path / "Copy", fake_google))
    assert res.code == run.EXIT_OK and res.summary["counts"] == {"converted": 4}


def test_flaky_answer_is_retried(tmp_path, fake_google):
    src = tmp_path / "Drive"
    stub(src / "a.gdoc", "flaky1aaaaaaa")
    res = run.copy_library(options(src, tmp_path / "Copy", fake_google))
    assert res.summary["counts"] == {"converted": 1}


def test_403_is_not_called_download_off(tmp_path, fake_google):
    src = tmp_path / "Drive"
    stub(src / "a.gdoc", "forbid1aaaaaa")
    res = run.copy_library(options(src, tmp_path / "Copy", fake_google))
    assert res.code == run.EXIT_FAILED and res.summary["counts"] == {"failed": 1}
    row = json.loads((tmp_path / "Copy/.gdocout/files.jsonl").read_text(encoding="utf-8"))
    assert "403" in row["note"] and "Download quota exceeded" in row["note"]


def test_web_page_instead_of_a_file_is_never_kept(tmp_path, fake_google):
    src = tmp_path / "Drive"
    stub(src / "a.gdoc", "webpage1aaaaa")
    dest = tmp_path / "Copy"
    res = run.copy_library(options(src, dest, fake_google))
    assert res.summary["counts"] == {"failed": 1}
    assert not (dest / "a.docx").exists()
    row = json.loads((dest / ".gdocout/files.jsonl").read_text(encoding="utf-8"))
    assert "web page" in row["note"] and "Something odd" in row["note"]


def test_destination_must_be_empty_or_an_earlier_copy(library, tmp_path, fake_google):
    dest = tmp_path / "Busy"
    dest.mkdir()
    (dest / "keep.txt").write_text("mine")
    with pytest.raises(run.RunError, match="isn't empty"):
        run.copy_library(options(library, dest, fake_google))


def test_destination_cannot_be_inside_the_source(library, fake_google):
    with pytest.raises(run.RunError, match="inside"):
        run.copy_library(options(library, library / "copy", fake_google))


def test_layout_cannot_change_halfway(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    run.copy_library(options(library, dest, fake_google, limit=1))
    with pytest.raises(run.RunError, match="Continue it the same way"):
        run.copy_library(options(library, dest, fake_google, flat=True))


def test_another_source_cannot_reuse_a_destination(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    run.copy_library(options(library, dest, fake_google, limit=1))
    other = tmp_path / "Other"
    other.mkdir()
    with pytest.raises(run.RunError, match="different folder"):
        run.copy_library(options(other, dest, fake_google))


def test_scan_writes_nothing(library, tmp_path):
    before = sorted(p for p in tmp_path.rglob("*"))
    s = run.scan(library)
    assert sorted(p for p in tmp_path.rglob("*")) == before
    assert s["to_export"] == 8 and s["to_copy"] == 2 and s["renamed"] == 1
    assert "pending" not in s["attention"] and s["attention"]["no_offline_format"]["count"] == 1


def test_pdf_in_addition(library, tmp_path, fake_google):
    pdf = b"%PDF-1.4\n1 0 obj<</Type /Page>>endobj\n%%EOF\n"
    real = fake_google.answer

    def answer(path):  # the fake answers PDF requests with a PDF
        if "format=pdf" in path or path.split("?")[0].endswith("/pdf"):
            code, ctype, body = real(path.replace("format=pdf", "format=docx").replace("/export/pdf", "/export/pptx"))
            return (200, "application/pdf", pdf) if code == 200 else (code, ctype, body)
        return real(path)

    fake_google.answer = answer
    dest = tmp_path / "Copy"
    res = run.copy_library(options(library, dest, fake_google, formats={"document": ["docx", "pdf"], "spreadsheet": ["xlsx", "pdf"]}))
    assert res.code == run.EXIT_OK
    assert (dest / "Work/Plan.docx").exists() and (dest / "Work/Plan.pdf").read_bytes().startswith(b"%PDF")
    assert (dest / "Work/Budget.pdf").exists() and not (dest / "Work/Deck.pdf").exists()
    assert res.summary["extra_formats"] == {"converted": 3, "download_off": 1, "not_shared": 1, "not_found": 1}
    # a refusal isn't asked twice: one export + one view request for Locked, none for its PDF
    assert sum("dloff1aaaaaa" in h for h in fake_google.hits) == 2


def test_pdf_added_on_a_later_run_downloads_only_the_pdfs(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    run.copy_library(options(library, dest, fake_google))
    before = len(fake_google.hits)
    res = run.copy_library(options(library, dest, fake_google, formats={"document": ["docx", "pdf"]}))
    asked = fake_google.hits[before:]
    assert asked and all("format=pdf" in h for h in asked)
    assert res.summary["counts"]["converted"] == 5


def test_only_some_types(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    res = run.copy_library(options(library, dest, fake_google, selection=Selection(only=["google-docs", "images"])))
    c = res.summary["counts"]
    assert (dest / "photo.jpg").exists() and (dest / "Work/Plan.docx").exists()
    assert not (dest / "Work/Budget.xlsx").exists() and not (dest / "Old/Report.docx").exists()
    assert c["skipped"] == 5  # Budget, Deck, Places, Survey and the real Report.docx
    assert res.summary["finished"]


def test_left_out_files_keep_their_names_for_later(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    run.copy_library(options(library, dest, fake_google, selection=Selection(copy=False)))
    assert (dest / "Old/Report (from Google Docs).docx").exists() and not (dest / "Old/Report.docx").exists()
    run.copy_library(options(library, dest, fake_google))
    assert (dest / "Old/Report.docx").read_bytes() == b"a real Word file"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_shortcut_is_named_and_not_followed(library, tmp_path, fake_google, capsys):
    """In a streamed Drive, a shortcut to a file or a folder is a link on the disk."""
    dest = tmp_path / "Copy"
    stub(tmp_path / "Team/Books/Novel.gdoc", "okdoc3aaaaaa")
    os.symlink(tmp_path / "Team/Books", library / "Books")
    os.symlink(tmp_path / "Team/Books/Novel.gdoc", library / "Work/Novel.gdoc")
    os.symlink(tmp_path / "Team/nothing.pdf", library / "Work/broken.pdf")
    said, names = [], ["Books", "Work/Novel.gdoc", "Work/broken.pdf"]
    for _ in range(2):
        s = run.copy_library(run.replace(options(library, dest, fake_google), say=said.append)).summary
        assert s["counts"]["link"] == 3 and s["counts"]["ignored"] == 1 and s["finished"]  # .DS_Store
        assert s["attention"]["link"] == {"label": "Shortcut, not followed", "count": 3, "examples": names, "hint": run.LINKED_FOLDER}
        assert s["google_by_kind"]["document"] == 5 and s["files"] == 15
        assert not [p for p in dest.rglob("*") if "Novel" in p.name or "Books" in p.name or "broken" in p.name]
    assert any("(system files, shortcuts that aren't followed, types with" in x for x in said)
    assert cli.main(["copy", str(library), "--dest", str(dest)]) == run.EXIT_OK
    out = capsys.readouterr().out
    assert "\nDone.\n" in out and "\nShortcut, not followed (3):\n  Books\n" in out
    assert run.LINKED_FOLDER == ("To copy a linked folder, run gdocout again with that folder as the source and a new destination.")
    assert f"\n  Work/broken.pdf\n{run.LINKED_FOLDER}\n" in out and out.count(run.LINKED_FOLDER) == 1
    page = (dest / "gdocout-report.html").read_text(encoding="utf-8")
    assert '"link":"Shortcut, not followed"' in page and '"link":"It points to a file or folder kept somewhere else' in page
    assert f'"n":"a link to another folder; not followed. {run.LINKED_FOLDER}"' in page and page.count("not followed. To copy") == 1
    # one that goes away is no lost file, and a file in its place is copied
    for name in names:
        (library / name).unlink()
    (library / "Work/broken.pdf").write_bytes(b"here now")
    s = run.copy_library(options(library, dest, fake_google)).summary
    assert not {"link", "source_gone"} & set(s["counts"]) and (dest / "Work/broken.pdf").read_bytes() == b"here now"
    # nor does `gdocout report` list one that's gone
    assert cli.main(["report", str(dest), "--json"]) == run.EXIT_OK
    assert json.loads(capsys.readouterr().out)["files"] == s["files"] == 13
    # not even one that was left out by its name
    for _ in range(2):
        os.symlink(tmp_path / "Team", library / "Books")
        assert run.copy_library(options(library, dest, fake_google, selection=Selection(exclude=["Books"]))).summary["files"] == 14
        (library / "Books").unlink()
        assert run.copy_library(options(library, dest, fake_google)).summary["files"] == 13
        assert cli.main(["report", str(dest), "--json"]) == run.EXIT_OK
        assert json.loads(capsys.readouterr().out)["files"] == 13


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize("route", ["copied", "converted", "extra", "browser", "browser extra"])
@pytest.mark.parametrize("between", ["nothing", "a run without it", "it was left out"])
def test_an_original_that_is_a_link_for_a_while_is_known_when_it_is_back(tmp_path, fake_google, monkeypatch, route, between):
    """A Drive that's switched from mirroring to streaming, and back."""
    lib = Library(tmp_path, fake_google, monkeypatch, route)
    lib.run()
    original, aside = lib.src / lib.rel, tmp_path / "aside"
    for _ in range(2):
        before = lib.files()
        original.rename(aside)
        os.symlink(tmp_path / "Team", original)
        for _ in range(2):
            assert lib.run()["counts"] == {"link": 1} and lib.res.summary["finished"] and lib.files() == before
            assert lib.row()["note"].startswith("a link to another file; not followed")
        if between == "it was left out":
            assert lib.run(selection=Selection(exclude=["Report*"]))["counts"] == {"skipped": 1}
        original.unlink()
        if between == "a run without it":
            assert lib.run()["counts"] == {"source_gone": 1} and lib.files() == before
        aside.rename(original)
        s = lib.run()  # nothing new, so nothing is done
        assert not {"copied", "converted", "converted (browser)"} & set(s["this_run"]) and lib.files() == before
        lib.new_version()
        lib.run()
        lib.expect(old=lib.version)
        assert LEFT_ALONE[:20] not in lib.row()["note"]
    lib.edit()
    original.rename(aside)
    os.symlink(tmp_path / "Team", original)
    lib.run()
    original.unlink()
    lib.new_version()
    lib.run()
    lib.expect(old=EDIT, new=lib.version)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_name_that_waits_behind_a_link_is_not_given_away(library, tmp_path, fake_google):
    dest, plan = tmp_path / "Copy", library / "Work/Plan.gdoc"
    run.copy_library(options(library, dest, fake_google))
    before = (dest / "Work/Plan.docx").read_bytes()
    plan.rename(tmp_path / "aside")
    os.symlink(tmp_path / "Team", plan)
    (library / "Work/Plan.docx").write_bytes(b"another one of that name")
    assert run.copy_library(options(library, dest, fake_google)).summary["attention"].get("edited_copies") is None
    assert (dest / "Work/Plan.docx").read_bytes() == before
    assert (dest / "Work/Plan (2).docx").read_bytes() == b"another one of that name"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize("seen", [False, True], ids=["at once", "after a run that saw the link"])
def test_a_copy_0_1_5_lost_sight_of_is_known_again(lib, tmp_path, seen):
    """0.1.5 called a link a system file, but its row still says what the copy is called and what's in it."""
    lib.run()
    original, aside = lib.src / lib.rel, tmp_path / "aside"
    original.rename(aside)
    os.symlink(tmp_path / "Team", original)
    facts = {"last": {"h": lib.row()["facts"]["sha256"], "s": aside.stat().st_size, "t": lib.time}}
    con = sqlite3.connect(str(lib.dest / ".gdocout/state.db"))
    con.execute("UPDATE files SET status = 'ignored', out_size = NULL, facts = ?", (json.dumps(facts),))
    con.commit()
    con.close()
    if seen:
        assert lib.run()["counts"] == {"link": 1}
    original.unlink()
    assert lib.run()["counts"] == {"source_gone": 1} and lib.row()["out_rel"] == lib.name
    aside.rename(original)
    lib.new_version()
    lib.run()
    lib.expect(old=lib.version)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_link_names_the_page_of_the_file_that_was_there(library, tmp_path, fake_google):
    dest, secret, name = tmp_path / "Copy", library / "Work/Secret.gdoc", "Work/Secret (Google Docs link).html"

    def look():
        run.copy_library(options(library, dest, fake_google))
        rows = [json.loads(line) for line in (dest / ".gdocout/files.jsonl").read_text(encoding="utf-8").splitlines()]
        return next((r["status"], r["link_rel"], (dest / name).exists()) for r in rows if r["rel"] == "Work/Secret.gdoc")

    assert look() == ("not_shared", name, True)
    secret.rename(tmp_path / "aside")
    os.symlink(tmp_path / "Team", secret)
    for _ in range(2):
        assert look() == ("link", name, True)
    assert '"was"' not in (dest / "gdocout-report.html").read_text(encoding="utf-8")  # that's only for gdocout itself
    secret.unlink()
    assert look() == ("source_gone", "", False)
    (tmp_path / "aside").rename(secret)
    assert look() == ("not_shared", name, True)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_shortcut_can_be_left_out_by_its_name(library, tmp_path, fake_google):
    os.symlink(tmp_path, library / "Books")
    os.symlink(tmp_path / "nothing.pdf", library / "Work/broken.pdf")

    def go(**choice):
        s = run.copy_library(options(library, tmp_path / "Copy", fake_google, selection=Selection(**choice))).summary
        return (s["attention"].get("link") or {}).get("examples")

    both = ["Books", "Work/broken.pdf"]
    assert go(only=["google-docs"], skip=["pdf"], copy=False) == both
    for choice, left in (({"exclude": ["books"]}, both[1:]), ({"include": ["Books"]}, both[:1]), ({"files": {"old"}}, None)):
        assert go(**choice) == left
        by_status = run.scan(library, selection=Selection(**choice))["by_status"]
        assert by_status.get("link", 0) == len(left or [])
    assert go() == both


def test_the_pages_know_every_status_that_needs_attention():
    page = resources.files("gdocout").joinpath("report_template.html").read_text(encoding="utf-8")
    assert f"const ATTN = new Set({json.dumps(run.ATTENTION, separators=(',', ':'))});" in page
    colours = page.split("const COLOR = {", 1)[1].split("}", 1)[0]
    assert set(re.findall(r"(\w+):", colours)) == set(run.LABELS)

def test_one_file_is_not_called_1_files(tmp_path, fake_google, monkeypatch, capsys):
    src, said, away = tmp_path / "Drive", [], []
    stub(src / "Work/Plan.gdoc", "private1aaaa")
    (src / "a.txt").write_bytes(b"a")
    monkeypatch.setattr(inventory, "is_placeholder", lambda st: st.st_ino in away)
    monkeypatch.setattr(placeholders, "fetch_all", lambda todo, **_: [(away.clear() or True, "") for _ in todo])

    def go(source, **kw):
        o = options(source, tmp_path / f"Copy of {source.name}", fake_google, formats=WORD_AND_PDF, **kw)
        return run.copy_library(run.replace(o, say=said.append)).summary

    away.append((src / "Work/Plan.gdoc").stat().st_ino)
    go(src, browser="default", downloads=tmp_path, opener=lambda url, bg: None, browser_timeout=0.01)
    stub(tmp_path / "One/Doc.gdoc", "okdoc1aaaaaa")
    s = go(tmp_path / "One", selection=Selection(files={"doc.gdoc"}))
    assert s["selection"] == "only the 1 listed path"
    said = "\n".join(said)
    for text in ("Asking Google Drive to download 1 file that is only a placeholder on this computer (", "2 files: 1 to copy (1 B), 1 Google file to download (+1 extra format), ",
                 "Copying 1 file (1 B)", "Downloading 1 Google file, starting", "Trying 1 Google file that isn't shared by link through your web browser, ",
                 "an account that can open it. Downloads", "1 file: 0 to copy", "Downloading 1 extra format …"):
        assert text in said, text
    assert cli.main(["scan", str(src), "--pdf", "also"]) == 0
    out = capsys.readouterr().out
    assert ": 2 files in 1 folder (" in out and "\n  1 ordinary file to copy (1 B)\n  1 Google file to download (+1 extra format) (" in out
    assert "for 2 Google downloads at" in out and "for 1 Google download at" in run.scan(src)["estimate_note"]


def test_the_pages_count_one_file_too():
    for name in ("gui.html", "report_template.html"):
        page = resources.files("gdocout").joinpath(name).read_text(encoding="utf-8")
        assert 'function num(n, what){ return n + " " + what + (n === 1 ? "" : "s"); }' in page
        assert re.findall(r'\+ " (?:Google |ordinary |extra |other )*(?:file|folder|format|download|word|picture|slide|page|place|sheet|pause|link|Form)s\b', page) == [], name

# -- what's already in the copy: edited files stay, missing ones come back -------------------------------------------

LEFT_ALONE = ("The file that was here was changed or isn't gdocout's, so it stays as it is. "
              "The new version is beside it: {}.")
WORD_AND_PDF = {"document": ["docx", "pdf"]}
EDIT = b"what the user wrote"
ROUTES = ["copied", "converted", "extra", "browser", "browser extra"]


class Library:
    """One file, copied along one route, that gets new versions; and what its copy looks like."""

    def __init__(self, tmp_path, fake, monkeypatch, route="copied"):
        self.src, self.dest, self.dl = tmp_path / "Drive", tmp_path / "Copy", tmp_path / "Downloads"
        self.src.mkdir()
        self.dl.mkdir()
        self.fake, self.mp, self.route, self.version = fake, monkeypatch, route, 0
        self.google, self.via_browser, self.extra = route != "copied", route.startswith("browser"), route.endswith("extra")
        self.rel = "Report.gdoc" if self.google else "Report.txt"
        self.name = {"copied": "Report.txt"}.get(route, "Report.pdf" if self.extra else "Report.docx")
        self.gid = "private1aaaa" if self.via_browser else "okdoc1aaaaaa"
        self.signed_in, self.refuse, self.res = True, False, None
        real = fake.answer

        def answer(path):
            if self.refuse:
                fake.hits.append(path)
                return 404, "text/html", b"<html><title>Page Not Found</title></html>"
            code, ctype, body = real(path)
            return (code, ctype, self.body(path)) if code == 200 and "/export" in path else (code, ctype, body)

        fake.answer = answer
        self.new_version()

    def body(self, url):
        if "format=pdf" in url:
            return f"%PDF-1.4\n%version {self.version}\n%%EOF\n".encode()
        return make_docx(f"version {self.version}")

    def new_version(self):
        self.version += 1
        path = self.src / self.rel
        if self.google:
            stub(path, self.gid)
        else:
            path.write_bytes(f"version {self.version}".encode() + b"." * self.version)  # a placeholder tells a change by its size
        os.utime(path, (self.time, self.time))

    @property
    def time(self):
        return 1_700_000_000 + 100_000 * self.version

    def opener(self, url, background):
        if self.signed_in:
            (self.dl / ("Report.pdf" if "format=pdf" in url else "Report.docx")).write_bytes(self.body(url))

    def run(self, **kw):
        if self.extra:
            kw.setdefault("formats", WORD_AND_PDF)
        if self.via_browser:
            self.mp.setattr("gdocout.browser.POLL", 0.01)
            self.mp.setattr("gdocout.browser._mark", lambda path: ["https://docs.google.com/d/" + self.gid])
            kw.update(browser="default", downloads=self.dl, opener=self.opener, browser_timeout=0.1)
        self.res = run.copy_library(options(self.src, self.dest, self.fake, **kw))
        return self.res.summary

    def killed(self, after_pages=False, before_beside=False, **kw):
        """A run that's killed right after it put its last file in place, or wrote its last link page, or just before
        it puts a file beside an edited one: the record holds what was saved until then."""
        replace, unhide, db = os.replace, fetch.unhide, self.dest / ".gdocout/state.db"
        kept = {}

        def look():
            con = sqlite3.connect(str(db))  # another connection sees only what's really saved
            kept["db"] = "\n".join(con.iterdump())
            con.close()

        def put(a, b):
            stop = before_beside and os.path.basename(b) == self.beside()
            if not stop:
                replace(a, b)
            if str(a).endswith(fetch.PARTIAL) and not after_pages:
                look()
            if stop:
                raise OSError("killed here")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(os, "replace", put)
            mp.setattr(fetch, "unhide", lambda p: (unhide(p), p.name.endswith("link).html") and after_pages and look()))
            self.run(**kw)
        for p in db.parent.glob("state.db*"):
            p.unlink()
        con = sqlite3.connect(str(db))
        con.executescript(kept["db"])
        con.close()

    def edit(self, name=None, data=EDIT, time=1_750_000_000):
        path = self.dest / (name or self.name)
        path.write_bytes(data)
        os.utime(path, (time, time))

    def beside(self, n=2):
        base, ext = os.path.splitext(self.name)
        return f"{base} ({n}){ext}"

    def files(self):
        """Name -> the version in it, or its bytes if gdocout never wrote them."""
        out = {}
        for p in self.dest.rglob("*"):
            rel = p.relative_to(self.dest).as_posix()
            if p.is_dir() or rel.startswith(".gdocout") or rel == "gdocout-report.html" or "Google Docs link" in rel:
                continue
            data = p.read_bytes()
            text = zipfile.ZipFile(p).read("word/document.xml") if data[:2] == b"PK" else data
            m = re.search(rb"version (\d+)", text)
            out[rel] = int(m.group(1)) if m else data
        return out

    def row(self, rel=None):
        rows = [json.loads(x) for x in (self.dest / ".gdocout/files.jsonl").read_text(encoding="utf-8").splitlines()]
        return {r["rel"]: r for r in rows}[rel or self.rel]

    def expect(self, **names):
        """The files there are now; the Word file beside an extra format is always the newest version."""
        want = {self.name: names["old"], **({self.beside(): names["new"]} if "new" in names else {})}
        if self.extra:
            want["Report.docx"] = self.version
        assert self.files() == want


@pytest.fixture
def lib(request, tmp_path, fake_google, monkeypatch):
    return Library(tmp_path, fake_google, monkeypatch, getattr(request, "param", "copied"))


every_route = pytest.mark.parametrize("lib", ROUTES, indirect=True)


@every_route
def test_an_edited_copy_stays_and_the_new_version_goes_beside_it(lib):
    lib.run()
    lib.expect(old=1)
    lib.edit()
    lib.new_version()
    s = lib.run()
    lib.expect(old=EDIT, new=2)
    assert s["attention"]["edited_copies"] == {"label": "Left alone: changed or not gdocout's", "count": 1, "examples": [lib.name]}
    assert lib.row()["note"].endswith(LEFT_ALONE.format(lib.beside()))
    assert "edited_copies" in (lib.dest / "gdocout-report.html").read_text(encoding="utf-8")
    asked = len(lib.fake.hits)
    s = lib.run()  # nothing new: nothing is touched, and it's still said
    lib.expect(old=EDIT, new=2)
    assert len(lib.fake.hits) == asked and s["attention"]["edited_copies"]["count"] == 1
    assert lib.row()["note"].count(LEFT_ALONE.format(lib.beside())) == 1
    lib.new_version()  # from now on the file beside it is the one gdocout keeps up to date
    s = lib.run()
    lib.expect(old=EDIT, new=3)
    assert s["attention"]["edited_copies"]["count"] == 1 and LEFT_ALONE.format(lib.beside()) in lib.row()["note"]
    (lib.dest / lib.name).unlink()  # the user is done with it
    s = lib.run()
    assert "edited_copies" not in s["attention"] and "stays as it is" not in lib.row()["note"]


def test_an_edited_copy_gets_nothing_beside_it_when_only_the_originals_date_moved(lib):
    lib.run()
    lib.edit()
    for hours in (1, 2):
        os.utime(lib.src / lib.rel, (lib.time + 3600 * hours, lib.time + 3600 * hours))
        s = lib.run()
        lib.expect(old=EDIT)
        assert s["counts"] == {"copied": 1} and s["attention"] == {} and lib.row()["note"] == ""
    s = lib.run()  # the new date is in the record, so there's nothing to do
    lib.expect(old=EDIT)
    assert "copied" not in s["this_run"]
    for version in (2, 3):  # and the hash too, so a real change is seen, and gets one file beside
        lib.new_version()
        s = lib.run()
        lib.expect(old=EDIT, new=version)
        assert s["attention"]["edited_copies"]["count"] == 1
    lib.edit(lib.beside(), b"edited as well")  # the same again, for the file beside it
    os.utime(lib.src / lib.rel, (lib.time + 3600, lib.time + 3600))
    for _ in range(2):
        lib.run()
        lib.expect(old=EDIT, new=b"edited as well")
        assert lib.row()["note"].endswith(LEFT_ALONE.format(lib.beside()))


@every_route
def test_an_edit_survives_a_run_that_was_killed(lib):
    lib.run()
    lib.edit()
    lib.new_version()
    lib.killed()
    for _ in range(2):
        lib.run()
        lib.expect(old=EDIT, new=2)  # the file it had already put beside is found again: no "(3)"
        assert lib.row()["note"].endswith(LEFT_ALONE.format(lib.beside()))


@every_route
def test_an_edit_survives_a_run_that_was_stopped_early(lib):
    lib.run()
    lib.edit()
    lib.new_version()
    stop = threading.Event()
    stop.set()
    lib.run(cancel=stop)
    for _ in range(2):
        lib.run()
        lib.expect(old=EDIT, new=2)


def unreadable(lib):
    """The original is there, but opening it fails."""
    real_open, original = open, str(lib.src.resolve() / lib.rel)

    def refuse(path, *a, **kw):
        if str(path) == original:
            raise PermissionError(13, "Permission denied")
        return real_open(path, *a, **kw)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(inventory, "open", refuse, raising=False)
        mp.setattr(run, "open", refuse, raising=False)
        assert lib.run()["counts"] == {"unreadable": 1}


def placeholder(lib):
    size = (lib.src / lib.rel).stat().st_size
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(inventory, "is_placeholder", lambda st: st.st_size == size)
        lib.run()


def placeholder_then_fetched(lib):
    size, state = (lib.src / lib.rel).stat().st_size, {"away": True}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(inventory, "is_placeholder", lambda st: state["away"] and st.st_size == size)
        lib.run()
        mp.setattr(placeholders, "fetch_all", lambda todo, **_: [(state.update(away=False) or True, "") for _ in todo])
        lib.run(fetch_placeholders=True)


def refused(lib):
    lib.refuse = True
    lib.run()
    lib.refuse = False


def never_arrived(lib):
    lib.signed_in = False
    lib.run()
    lib.signed_in = True


def away(lib):
    (lib.src / lib.rel).rename(lib.src.parent / "elsewhere")
    assert lib.run()["counts"] == {"source_gone": 1}
    (lib.src.parent / "elsewhere").rename(lib.src / lib.rel)


def left_out(lib):
    lib.run(selection=Selection(exclude=["Report*"]))


MISHAPS = [(r, m) for r in ROUTES for m in (unreadable, placeholder, placeholder_then_fetched, away, left_out)]
MISHAPS += [(r, refused) for r in ("converted", "extra")] + [(r, never_arrived) for r in ("browser", "browser extra")]
every_mishap = pytest.mark.parametrize("lib, mishap", MISHAPS, indirect=["lib"], ids=[f"{r}-{m.__name__}" for r, m in MISHAPS])


@every_mishap
def test_an_edit_survives_a_run_that_got_nothing(lib, mishap):
    lib.run()
    lib.edit()
    lib.new_version()
    mishap(lib)
    assert lib.files()[lib.name] == EDIT
    for _ in range(2):
        lib.run(recheck=True)
        lib.expect(old=EDIT, new=2)


@every_mishap
def test_after_a_run_that_got_nothing_an_unedited_copy_is_replaced_in_place(lib, mishap):
    lib.run()
    lib.new_version()
    mishap(lib)
    for _ in range(2):
        assert "edited_copies" not in lib.run(recheck=True)["attention"]
        lib.expect(old=2)


@every_route
def test_an_original_that_was_away_for_a_while_is_not_done_again(lib):
    lib.run()
    lib.edit()
    asked = len(lib.fake.hits)
    away(lib)
    s = lib.run()
    lib.expect(old=EDIT)
    assert len(lib.fake.hits) == asked and "source_gone" not in s["counts"] and s["attention"] == {}


def an_hour(lib):
    move_times(lib, 3600)


def a_second(lib):
    move_times(lib, 1)


def move_times(lib, seconds):
    for name in lib.files():
        st = (lib.dest / name).stat()
        os.utime(lib.dest / name, (st.st_atime, st.st_mtime + seconds))


@every_route
@pytest.mark.parametrize("what", [None, an_hour, a_second], ids=["nothing", "an-hour", "a-second"])
def test_when_only_the_original_changed_the_copy_is_replaced_in_place(lib, what):
    lib.run()
    if what:
        what(lib)
    lib.new_version()
    assert "edited_copies" not in lib.run()["attention"]
    lib.expect(old=2)
    assert "stays as it is" not in lib.row()["note"]


@every_route
def test_after_a_killed_run_an_unedited_copy_is_replaced_in_place(lib):
    lib.killed()  # the very first run
    lib.new_version()
    lib.killed()  # finds version 1, though nothing was ever noted about it
    lib.new_version()
    for _ in range(2):
        assert "edited_copies" not in lib.run()["attention"]
        lib.expect(old=3)


@every_route
def test_a_program_that_keeps_the_time_does_not_hide_an_edit(lib):
    lib.run()
    old = (lib.dest / lib.name).stat().st_mtime
    lib.edit()
    os.utime(lib.dest / lib.name, (old, old))
    lib.new_version()
    lib.run()
    lib.expect(old=EDIT, new=2)


@every_route
def test_an_edit_that_kept_the_time_and_the_size_stays(lib):
    """Only for what 0.1.3 converted do size and time have to do."""
    lib.run()
    st = (lib.dest / lib.name).stat()
    edit = b"x" * st.st_size
    lib.edit(data=edit)
    os.utime(lib.dest / lib.name, ns=(st.st_atime_ns, st.st_mtime_ns))
    lib.new_version()
    lib.run()
    lib.expect(old=edit, new=2)


@every_route
def test_an_edit_with_the_originals_new_time_stays(lib):
    """Something changed the original and the copy within a second or two."""
    lib.run()
    lib.new_version()
    lib.edit(time=lib.time + 1)
    for _ in range(2):
        assert lib.run()["attention"]["edited_copies"]["count"] == 1
        lib.expect(old=EDIT, new=2)


@every_route
def test_an_edit_that_kept_the_time_stays_when_the_original_changes_at_once(lib):
    lib.run()
    old = int((lib.dest / lib.name).stat().st_mtime)
    lib.edit(time=old)
    lib.new_version()
    os.utime(lib.src / lib.rel, (old + 1, old + 1))
    lib.run()
    lib.expect(old=EDIT, new=2)


@every_route
def test_an_edit_that_kept_the_time_survives_after_a_killed_run(lib):
    lib.killed()  # the very first run
    lib.edit(time=lib.time)
    for _ in range(2):
        lib.run()
        lib.expect(old=EDIT, new=1)


@every_route
def test_killed_runs_do_not_pile_up_files(lib):
    lib.run()
    lib.edit()
    for _ in range(3):
        lib.new_version()
        lib.killed()
        lib.expect(old=EDIT, new=lib.version)
    lib.run()
    lib.expect(old=EDIT, new=4)
    assert lib.row()["note"].count("stays as it is") == 1


@every_route
def test_a_run_stopped_just_before_a_file_is_put_in_place(lib):
    lib.run()
    lib.edit()
    lib.new_version()
    lib.killed(before_beside=True)
    assert lib.files()[lib.name] == EDIT and lib.beside() not in lib.files()
    for p in lib.dl.iterdir():  # a browser would call the next download "Report (1)"
        p.unlink()
    for _ in range(2):
        lib.run()
        lib.expect(old=EDIT, new=2)


@every_route
@pytest.mark.parametrize("when", ["read", "noted"])
def test_a_file_the_user_saves_while_gdocout_looks_at_it_stays(lib, when):
    """Between the look at the file and the moment it would be replaced."""
    lib.run()
    lib.new_version()
    look, commit, path, looked = run._is_ours, run.State.commit, (lib.dest / lib.name).resolve(), []

    def save():
        if looked:
            looked.clear()
            lib.edit()

    def is_ours(p, *a):
        got = look(p, *a)
        if p == path:
            looked.append(p)
            if when == "read":
                save()
        return got

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(run, "_is_ours", is_ours)
        if when == "noted":
            mp.setattr(run.State, "commit", lambda self: (save(), commit(self))[1])
        lib.run()
    lib.expect(old=EDIT, new=2)
    lib.run()
    lib.expect(old=EDIT, new=2)


@every_route
def test_the_new_version_moved_over_the_edit_is_gdocouts_again(lib):
    lib.run()
    lib.edit()
    lib.new_version()
    lib.run()
    (lib.dest / lib.beside()).replace(lib.dest / lib.name)  # the user takes the new version
    asked = len(lib.fake.hits)
    s = lib.run()
    lib.expect(old=2)
    assert len(lib.fake.hits) == asked and "edited_copies" not in s["attention"] and "stays as it is" not in lib.row()["note"]
    assert not lib.row()["renamed"]
    lib.new_version()
    lib.run()
    lib.expect(old=3)


@every_route
def test_the_new_version_moved_over_the_edit_just_before_the_next_one(lib):
    lib.run()
    lib.edit()
    lib.new_version()
    lib.run()
    (lib.dest / lib.beside()).replace(lib.dest / lib.name)
    lib.new_version()
    s = lib.run()
    lib.expect(old=3)
    assert "edited_copies" not in s["attention"]


@every_route
@pytest.mark.parametrize("at_once", [False, True], ids=["any-time", "the-originals-time"])
def test_a_file_of_the_users_own_under_a_name_gdocout_needs(lib, at_once):
    held = lib.src.parent / "held"
    (lib.src / lib.rel).rename(held)
    lib.run()
    lib.edit(time=lib.time if at_once else 1_750_000_000)  # nothing was ever copied to this name
    held.rename(lib.src / lib.rel)
    for _ in range(2):
        assert lib.run()["attention"]["edited_copies"]["examples"] == [lib.name]
        lib.expect(old=EDIT, new=1)


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_an_edited_copy_survives_an_ordinary_file_that_later_needs_its_name(lib):
    lib.run()
    lib.edit()
    lib.new_version()
    lib.run()
    (lib.src / "Report.docx").write_bytes(b"an ordinary Word file")
    for _ in range(2):
        s = lib.run()
        assert lib.files() == {"Report.docx": EDIT, "Report (2).docx": 2, "Report (3).docx": b"an ordinary Word file"}
        assert s["attention"]["edited_copies"]["count"] == 2


FOLDER_HERE = "A folder already has this name, so the file is beside it: {}."
FOLDER_MOVED = "The name of a folder was already taken in the copy, so this file is in {}."


def test_a_folder_in_the_way_is_left_alone(lib):
    lib.run()
    (lib.dest / lib.name).unlink()
    (lib.dest / lib.name).mkdir()
    (lib.dest / lib.name / "inside.txt").write_bytes(EDIT)
    lib.run()
    assert lib.files() == {"Report.txt/inside.txt": EDIT, "Report (2).txt": 1}
    assert lib.row()["note"] == FOLDER_HERE.format("Report (2).txt")


@pytest.mark.parametrize("whose", ["the user's", "gdocout's"])
def test_a_file_where_a_folder_is_needed(lib, whose):
    """Either the user's own, or the copy of an original that has become a folder since."""
    if whose == "gdocout's":
        (lib.src / "Notes").write_bytes(b"in the way")
    lib.run()
    if whose == "gdocout's":
        (lib.src / "Notes").unlink()
    (lib.dest / "Notes").write_bytes(b"in the way")
    (lib.src / "Notes/Deep").mkdir(parents=True)
    (lib.src / "Notes/a.txt").write_bytes(b"a")
    (lib.src / "Notes/Deep/b.txt").write_bytes(b"b")
    stub(lib.src / "Notes/Secret.gdoc", "private1aaaa")
    want = {"Report.txt": 1, "Notes": b"in the way", "Notes (2)/a.txt": b"a", "Notes (2)/Deep/b.txt": b"b"}
    for _ in range(2):
        lib.run()
        assert lib.res.code == run.EXIT_OK and lib.files() == want
        assert lib.row("Notes/Deep/b.txt")["note"] == FOLDER_MOVED.format("Notes (2)/Deep")
        assert (lib.dest / "Notes (2)/Secret (Google Docs link).html").exists()
    # it keeps that name, also for what comes later, and when a folder of that name comes along
    (lib.src / "Notes/c.txt").write_bytes(b"c")
    (lib.src / "Notes (2)").mkdir()
    (lib.src / "Notes (2)/a.txt").write_bytes(b"another a")
    (lib.dest / "Notes").unlink()
    del want["Notes"]
    for _ in range(2):
        lib.run()
        assert lib.files() == {**want, "Notes (2)/c.txt": b"c", "Notes (2) (2)/a.txt": b"another a"}


def test_a_folder_that_was_copied_and_is_a_file_now(lib):
    (lib.src / "Notes").mkdir()
    (lib.src / "Notes/a.txt").write_bytes(b"a")
    lib.run()
    shutil.rmtree(lib.dest / "Notes")
    (lib.dest / "Notes").write_bytes(EDIT)
    for _ in range(2):
        lib.run()
        assert lib.files() == {"Report.txt": 1, "Notes": EDIT, "Notes (2)/a.txt": b"a"}


@pytest.mark.parametrize("first, then", [("Notes", "Notes (2)"), ("Notes/Deep", "Notes")], ids=["same-folder-again", "the-one-around-it"])
def test_a_folder_that_has_to_move_again_takes_what_is_in_it_along(lib, first, then):
    (lib.src / first).parent.mkdir(exist_ok=True)
    (lib.src / first).write_bytes(b"in the way")
    lib.run()
    (lib.src / first).unlink()
    (lib.src / "Notes/Deep").mkdir(parents=True)
    (lib.src / "Notes/Deep/b.txt").write_bytes(b"b")
    lib.run()
    shutil.rmtree(lib.dest / then)
    (lib.dest / then).write_bytes(EDIT)
    for _ in range(3):
        lib.run()
        files = lib.files()
        assert files[then] == EDIT and [data for name, data in files.items() if name.endswith("/b.txt")] == [b"b"]


class Flipping:
    """An original that's a file, then a folder with another one in it, then a file again."""

    def __init__(self, lib):
        self.lib, self.path, self.version = lib, lib.src / "P", 0

    def flip(self, to):
        self.version += 1
        shutil.rmtree(self.path) if self.path.is_dir() else self.path.unlink() if self.path.exists() else None
        if to == "file":
            self.path.write_bytes(b"version %d" % self.version)
        else:
            (self.path / "Deep").mkdir(parents=True)
            (self.path / "a.txt").write_bytes(b"version %d" % self.version)
            (self.path / "Deep/b.txt").write_bytes(b"version %d" % self.version)
        self.lib.run()
        assert self.lib.res.code == run.EXIT_OK
        return {k: v for k, v in self.lib.files().items() if k != self.lib.name}


@pytest.mark.parametrize("first, then", [("file", "folder"), ("folder", "file")], ids=["a file first", "a folder first"])
def test_an_original_that_is_a_file_and_a_folder_by_turns(lib, first, then):
    it = Flipping(lib)
    file, folder = ("P", "P (2)") if first == "file" else ("P (2)", "P")
    it.flip(first)
    for _ in range(3):
        got = it.flip(then)
        assert set(got) == {file, f"{folder}/a.txt", f"{folder}/Deep/b.txt"} and it.version in got.values()
        got = it.flip(first)
        assert set(got) == {file, f"{folder}/a.txt", f"{folder}/Deep/b.txt"} and it.version in got.values()


@pytest.mark.parametrize("how", ["removed", "renamed", "a file now"])
def test_a_place_that_is_gone_is_not_remembered(lib, how):
    it = Flipping(lib)
    for to in ("file", "folder", "file"):
        it.flip(to)
    place = lib.dest / "P (2)"
    place.rename(lib.dest / "Mine") if how == "renamed" else shutil.rmtree(place)
    if how == "a file now":
        place.write_bytes(EDIT)
    lib.run()
    con = sqlite3.connect(str(lib.dest / ".gdocout/state.db"))
    assert con.execute("SELECT value FROM meta WHERE key = 'moved'").fetchone() == ("{}",)
    con.close()
    got = it.flip("folder")
    new = "P (3)" if how == "a file now" else "P (2)"
    assert got[f"{new}/a.txt"] == got[f"{new}/Deep/b.txt"] == 4 and got["P"] == 3 and got.get("P (2)") == (EDIT if new == "P (3)" else None)
    assert ("Mine/a.txt" in got) is (how == "renamed")


def test_a_new_folder_does_not_get_the_place_of_one_that_is_away(lib):
    it = Flipping(lib)
    for to in ("file", "folder", "file"):
        it.flip(to)
    (lib.src / "P (2)").mkdir()
    (lib.src / "P (2)/a.txt").write_bytes(b"another a")
    for _ in range(2):
        lib.run()
        assert lib.files()["P (2)/a.txt"] == 2 and lib.files()["P (2) (2)/a.txt"] == b"another a"
    got = it.flip("folder")
    assert got["P (2)/a.txt"] == 4 and got["P (2) (2)/a.txt"] == b"another a" and "P (3)" not in {k.split("/")[0] for k in got}


class Away:
    """A file whose original becomes a folder, and back, while nothing in either of them changes."""

    def __init__(self, lib):
        self.lib, self.path, self.aside = lib, lib.src / "P", lib.src.parent / "aside"
        stub(self.path / "Plan.gdoc", "okdoc2aaaaaa")
        (self.path / "Deep").mkdir()
        (self.path / "a.txt").write_bytes(b"a")
        (self.path / "Deep/b.txt").write_bytes(b"b")
        self.aside.mkdir()
        self.path.rename(self.aside / "folder")
        (self.aside / "file").write_bytes(b"the file")
        for to in ("file", "folder"):
            self.now(to)
            self.run()

    def now(self, what):
        if self.path.exists():
            self.path.rename(self.aside / ("folder" if self.path.is_dir() else "file"))
        (self.aside / what).rename(self.path)

    def run(self, **kw):
        """A run; what it says about each file has to be true."""
        self.lib.run(formats=WORD_AND_PDF, **kw)
        for line in (self.lib.dest / ".gdocout/files.jsonl").read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            for name, status in ((r["out_rel"], r["status"]), *((x["o"], x["st"]) for x in r["extra"].values())):
                assert status not in ("copied", "converted") or (self.lib.dest / name).is_file(), name
        return {k: v for k, v in self.lib.files().items() if k != self.lib.name}

    def forget(self):
        """0.1.5 doesn't remember the place of a folder that's a file at the moment."""
        self.now("file")
        self.run()
        con = sqlite3.connect(str(self.lib.dest / ".gdocout/state.db"))
        con.execute("UPDATE meta SET value = '{}' WHERE key = 'moved'")
        con.commit()
        con.close()
        self.now("folder")


def in_place(folder):
    return {f"{folder}/a.txt": b"a", f"{folder}/Deep/b.txt": b"b", f"{folder}/Plan.docx": 1, f"{folder}/Plan.pdf": 1}


@pytest.mark.parametrize("why", ["it was away", "0.1.5 forgot it"])
def test_a_folder_goes_back_to_the_place_where_its_files_are(lib, why):
    it = Away(lib)
    if why == "0.1.5 forgot it":
        it.forget()
    else:
        (lib.dest / "P (2)").rename(lib.dest / "elsewhere")
        it.now("file")
        it.run()
        (lib.dest / "elsewhere").rename(lib.dest / "P (2)")
        it.now("folder")
    for _ in range(2):
        assert it.run() == {"P": b"the file", **in_place("P (2)")}
        this_run = lib.res.summary["this_run"]
        assert not {"copied", "converted"} & set(this_run) and this_run["extra_formats"] == {}
        assert lib.row("P/a.txt")["note"] == FOLDER_MOVED.format("P (2)")


def test_a_folder_that_holds_only_folders_goes_back_to_its_place(lib):
    it = Away(lib)
    for name in ("a.txt", "Plan.gdoc"):
        (it.path / name).unlink()
    for name in ("a.txt", "Plan.docx", "Plan.pdf"):
        (lib.dest / "P (2)" / name).unlink()
    it.run()
    it.forget()
    for _ in range(2):
        assert it.run() == {"P": b"the file", "P (2)/Deep/b.txt": b"b"}
        assert not {"copied", "converted"} & set(lib.res.summary["this_run"])
    (it.path / "c.txt").write_bytes(b"c")  # what's new goes there too
    assert it.run() == {"P": b"the file", "P (2)/Deep/b.txt": b"b", "P (2)/c.txt": b"c"}


def test_nothing_counts_as_done_under_a_name_that_has_no_file(lib):
    """The place of a folder is another one's now, so what's in it has to be done again under its new name, at once."""
    it = Away(lib)
    it.forget()
    (lib.src / "P (2)").mkdir()
    (lib.src / "P (2)/c.txt").write_bytes(b"c")
    for _ in range(2):
        assert it.run() == {"P": b"the file", **in_place("P (2)"), "P (2)/c.txt": b"c", **in_place("P (3)")}


@pytest.mark.parametrize("gone", [["a.txt"], ["a.txt", "Plan.gdoc"]], ids=["one file", "all but what's in its folder"])
def test_a_folder_that_has_its_own_name_again_keeps_it(lib, gone):
    """Its earlier place comes back too, with files whose originals are gone."""
    it = Away(lib)
    (lib.dest / "P (2)").rename(lib.dest / "elsewhere")
    it.now("file")
    it.run()
    (lib.dest / "P").unlink()
    it.now("folder")
    for name in gone:
        (it.path / name).unlink()
    want = {k: v for k, v in in_place("P").items() if k != "P/a.txt" and (len(gone) == 1 or "Plan" not in k)}
    assert {k: v for k, v in it.run().items() if not k.startswith("elsewhere/")} == want
    (lib.dest / "elsewhere").rename(lib.dest / "P (2)")
    for _ in range(2):
        assert it.run() == {**want, **in_place("P (2)")} and lib.row("P/Deep/b.txt")["out_rel"] == "P/Deep/b.txt"


def test_folders_that_differ_only_in_case_get_different_places(tmp_path, fake_google):
    """Two folders on a disk that tells them apart, and a copy on one that doesn't, where a file has their name."""
    src, dst = tmp_path / "lib", tmp_path / "out"
    src.mkdir()
    dst.mkdir()
    (dst / "Foo").write_bytes(EDIT)
    r = run._Run(options(src, dst, fake_google), src, dst, run.State(dst / ".gdocout/state.db"))
    r.dirs, places = ["Foo", "foo"], []
    for _ in range(3):
        r._move_folders([])
        places.append([r.moved.get(d, d) for d in r.dirs])
        assert len({inventory.norm(x) for x in places[-1]}) == 2
    assert places[0] == places[1] == places[2]


@pytest.mark.parametrize("lib", ["copied", "converted"], indirect=True)
def test_a_name_from_a_moved_folder_is_not_given_twice(lib):
    """Google file and ordinary file of one name, the second one new, in a folder that has another name in the copy."""
    (lib.src / "Notes").mkdir()
    stub(lib.src / "Notes/Plan.gdoc", "okdoc2aaaaaa")
    lib.dest.mkdir()
    (lib.dest / ".gdocout").mkdir()
    sqlite3.connect(str(lib.dest / ".gdocout/state.db")).close()  # a copy that was begun
    (lib.dest / "Notes").write_bytes(EDIT)
    lib.run()
    (lib.src / "Notes/Plan.docx").write_bytes(b"an ordinary Word file")
    lib.run()
    got = {k: v for k, v in lib.files().items() if k.startswith("Notes (2)/")}
    assert got == {"Notes (2)/Plan.docx": 1, "Notes (2)/Plan (2).docx": b"an ordinary Word file"}


def test_a_new_name_is_never_one_another_file_owns(lib):
    """The other file's copy isn't there at the moment, and its name differs only in case."""
    (lib.src / "Same").mkdir()
    (lib.src / "Same/REPORT.txt").write_bytes(b"the other one")
    lib.run(flat=True)
    assert lib.files() == {"Report.txt": 1, "REPORT (2).txt": b"the other one"}
    lib.edit()
    (lib.dest / "REPORT (2).txt").unlink()
    lib.new_version()
    lib.run(flat=True, selection=Selection(exclude=["Same/*"]))
    assert lib.files() == {"Report.txt": EDIT, "Report (3).txt": 2}
    lib.run(flat=True)
    assert lib.files() == {"Report.txt": EDIT, "REPORT (2).txt": b"the other one", "Report (3).txt": 2}


def test_a_new_name_is_never_one_the_user_took(lib):
    lib.run()
    lib.edit()
    lib.edit("Report (2).txt", b"also the user's")
    lib.new_version()
    for _ in range(2):
        lib.run()
        assert lib.files() == {"Report.txt": EDIT, "Report (2).txt": b"also the user's", "Report (3).txt": 2}
        assert lib.row()["note"].endswith(LEFT_ALONE.format("Report (3).txt"))


def test_many_edited_copies_at_once_each_get_their_own_name(tmp_path, fake_google):
    src, dest = tmp_path / "Drive", tmp_path / "Copy"
    for i in range(12):
        stub(src / f"{i}/Report.gdoc", f"okdoc{i:02d}aaaaa")
    o = dict(flat=True, pacer=fast_pacer(start=8, maximum=8))
    run.copy_library(options(src, dest, fake_google, **o))
    names = sorted(p.name for p in dest.glob("*.docx"))
    for n in names:
        (dest / n).write_bytes(n.encode())
        os.utime(dest / n, (1_750_000_000, 1_750_000_000))
    for i in range(12):
        os.utime(src / f"{i}/Report.gdoc", (1_760_000_000 + 10 * i, 1_760_000_000 + 10 * i))
    run.copy_library(options(src, dest, fake_google, flat=True, pacer=fast_pacer(start=8, maximum=8)))
    assert len(names) == 12 and all((dest / n).read_bytes() == n.encode() for n in names)
    assert len(list(dest.glob("*.docx"))) == 24


def test_the_report_does_not_list_what_gdocout_remembers(lib):
    lib.run()
    lib.edit()
    lib.new_version()
    lib.run()
    assert lib.row()["facts"]["beside"] == [lib.name]
    page = (lib.dest / "gdocout-report.html").read_text(encoding="utf-8")
    assert '"beside"' not in page and '"sha256"' not in page


# A record as 0.1.3 wrote it: a hash for the copied file, none for the converted ones.
RECORD_013 = """
CREATE TABLE files (rel TEXT PRIMARY KEY, kind TEXT, ext TEXT, size INTEGER, mtime TEXT, gid TEXT, key TEXT, account TEXT,
 fmt TEXT, status TEXT, out_rel TEXT, extra TEXT, link_rel TEXT, renamed TEXT, note TEXT, facts TEXT, warnings TEXT,
 out_size TEXT, attempts INTEGER, seconds TEXT);
INSERT INTO "files" VALUES('Notes.txt','file','.txt',9,'1700000000.0','','','','','copied','Notes.txt','{}','','0','',
 '{"sha256": "b19f8edae2ee6c225b7278b289c2823ab9accfa225c5d67c4bef270b88ea55f0"}','[]','9',0,'0.0');
INSERT INTO "files" VALUES('Report.gdoc','document','.gdoc',STUB,'1700000000.0','okdoc1aaaaaa','','x@example.com','docx',
 'converted','Report.docx','{"pdf": {"o": "Report.pdf", "st": "converted", "n": "", "s": 26, "f": {}}}','','0','',
 '{"words": 3, "paragraphs": 1, "images": 0}','[]','DOCX',0,'0.003');
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
INSERT INTO "meta" VALUES('source','SOURCE');
INSERT INTO "meta" VALUES('flat','false');
INSERT INTO "meta" VALUES('version','0.1.3');
INSERT INTO "meta" VALUES('started','2026-11-01 10:00:00');
"""


@pytest.fixture
def from_013(tmp_path, fake_google):
    src, dest = tmp_path / "Drive", tmp_path / "Copy"
    (dest / ".gdocout").mkdir(parents=True)
    old = {"Notes.txt": b"version 1", "Report.docx": make_docx("version 1"), "Report.pdf": b"%PDF-1.4\n%version 1\n%%EOF\n"}
    stub(src / "Report.gdoc", "okdoc1aaaaaa")
    (src / "Notes.txt").write_bytes(old["Notes.txt"])
    for name, data in old.items():
        (dest / name).write_bytes(data)
    for p in (*src.iterdir(), *(dest / n for n in old)):
        os.utime(p, (1_700_000_000, 1_700_000_000))
    con = sqlite3.connect(str(dest / ".gdocout/state.db"))
    con.executescript(RECORD_013.replace("STUB", str((src / "Report.gdoc").stat().st_size)).replace("DOCX", str(len(old["Report.docx"])))
                      .replace("SOURCE", str(src.resolve()).replace("'", "''")))
    con.close()
    real = fake_google.answer
    fake_google.answer = lambda p: ((200, "application/pdf", b"%PDF-1.4\n%version 2\n%%EOF\n") if "format=pdf" in p else real(p))

    def change():
        (src / "Notes.txt").write_bytes(b"version 2")
        for p in src.iterdir():
            os.utime(p, (1_700_100_000, 1_700_100_000))

    return src, dest, old, change


def test_an_older_version_can_go_on_with_the_record(library, tmp_path, fake_google):
    """It reads these columns by name, and shows or drops facts it doesn't know."""
    def columns(con):
        return con.execute("PRAGMA table_info(files)").fetchall()

    dest, old = tmp_path / "Copy", sqlite3.connect(":memory:")
    old.executescript(RECORD_013.replace("STUB", "0").replace("DOCX", "0"))
    run.copy_library(options(library, dest, fake_google))
    new = sqlite3.connect(str(dest / ".gdocout/state.db"))
    assert columns(new) == columns(old)
    new.close()
    old.close()


def test_a_record_from_013_opens_and_nothing_is_done_again(from_013, fake_google):
    src, dest, old, _ = from_013
    res = run.copy_library(options(src, dest, fake_google, formats=WORD_AND_PDF))
    assert res.code == run.EXIT_OK and res.summary["counts"] == {"copied": 1, "converted": 1}
    assert not fake_google.hits and all((dest / n).read_bytes() == data for n, data in old.items())


@pytest.mark.parametrize("seconds_off", [0, 1])
def test_unedited_files_of_013_are_replaced_in_place(from_013, fake_google, seconds_off):
    src, dest, old, change = from_013
    for n in old:
        os.utime(dest / n, (1_700_000_000 + seconds_off, 1_700_000_000 + seconds_off))
    change()
    res = run.copy_library(options(src, dest, fake_google, formats=WORD_AND_PDF))
    assert res.summary["attention"] == {}
    assert sorted(p.name for p in dest.iterdir()) == [".gdocout", "Notes.txt", "Report.docx", "Report.pdf", "gdocout-report.html"]
    assert all((dest / n).read_bytes() != data for n, data in old.items())


def test_files_of_013_get_their_hash_once(from_013, fake_google, monkeypatch):
    """Then an edit that keeps the size and the time is seen as well."""
    src, dest, old, change = from_013
    real, hashed = run._sha256, []
    monkeypatch.setattr(run, "_sha256", lambda p: (hashed.append(p.name), real(p))[1])
    for _ in range(2):
        run.copy_library(options(src, dest, fake_google, formats=WORD_AND_PDF))
        assert sorted(hashed) == ["Report.docx", "Report.pdf"]
    edits = {n: data[:-1] + b"x" for n, data in old.items()}
    for n, data in edits.items():
        (dest / n).write_bytes(data)
        os.utime(dest / n, (1_700_000_000, 1_700_000_000))
    change()
    res = run.copy_library(options(src, dest, fake_google, formats=WORD_AND_PDF))
    assert all((dest / n).read_bytes() == data for n, data in edits.items())
    assert res.summary["attention"]["edited_copies"]["examples"] == ["Notes.txt", "Report.docx", "Report.pdf"]


@pytest.mark.parametrize("how", ["other size", "same size"])
def test_an_edited_file_of_013_gets_no_hash(from_013, fake_google, how):
    """A hash would call the edit gdocout's own. With the size unchanged, the time gives it away."""
    src, dest, old, change = from_013
    edits = {n: EDIT if how == "other size" else old[n][:-1] + b"x" for n in ("Report.docx", "Report.pdf")}
    for n, data in edits.items():
        (dest / n).write_bytes(data)
    run.copy_library(options(src, dest, fake_google, formats=WORD_AND_PDF))
    row = json.loads((dest / ".gdocout/files.jsonl").read_text(encoding="utf-8").splitlines()[1])
    assert row["rel"] == "Report.gdoc" and "sha256" not in row["facts"] and "sha256" not in row["extra"]["pdf"]["f"]
    change()
    run.copy_library(options(src, dest, fake_google, formats=WORD_AND_PDF))
    assert all((dest / n).read_bytes() == data for n, data in edits.items())


def test_a_file_of_013_that_is_only_a_placeholder_in_the_copy_is_not_read_for_its_hash(from_013, fake_google, monkeypatch):
    """The copy can be in a cloud folder too, and reading a file there would download it."""
    src, dest, old, _ = from_013
    away = {os.lstat(dest / n).st_ino for n in old}
    monkeypatch.setattr(inventory, "is_placeholder", lambda st: st.st_ino in away)
    monkeypatch.setattr(run, "_sha256", lambda p: pytest.fail(f"read {p.name}"))
    res = run.copy_library(options(src, dest, fake_google, formats=WORD_AND_PDF))
    assert res.code == run.EXIT_OK and res.summary["counts"] == {"copied": 1, "converted": 1}


@pytest.mark.parametrize("how", ["other size", "same size", "same time", "the original's new time"])
def test_edited_files_of_013_stay(from_013, fake_google, how):
    """Without a hash, the size or the time gives an edit away."""
    src, dest, old, change = from_013
    edits = {n: data + b"x" if how != "same size" else data[:-1] + b"x" for n, data in old.items()}
    for n, data in edits.items():
        (dest / n).write_bytes(data)
        when = {"same time": 1_700_000_000, "the original's new time": 1_700_100_000}.get(how, 1_750_000_000)
        os.utime(dest / n, (when, when))
    change()
    res = run.copy_library(options(src, dest, fake_google, formats=WORD_AND_PDF))
    assert all((dest / n).read_bytes() == data for n, data in edits.items())
    assert res.summary["attention"]["edited_copies"]["examples"] == ["Notes.txt", "Report.docx", "Report.pdf"]
    assert (dest / "Notes (2).txt").exists() and (dest / "Report (2).docx").exists() and (dest / "Report (2).pdf").exists()


@every_route
def test_a_deleted_copy_comes_back(lib):
    lib.run()
    before = {n: (lib.dest / n).read_bytes() for n in lib.files()}
    asked = len(lib.fake.hits)
    (lib.dest / lib.name).unlink()
    s = lib.run()
    lib.expect(old=1)
    assert s["finished"] and "edited_copies" not in s["attention"]
    others = set(before) - {lib.name}
    assert all((lib.dest / n).read_bytes() == before[n] for n in others)
    if lib.google:  # and only the missing one was asked for
        assert all(("format=pdf" in h) == lib.extra for h in lib.fake.hits[asked:] if "/export" in h)


@every_route
def test_a_deleted_copy_that_is_left_out_does_not_come_back(lib):
    lib.run()
    (lib.dest / lib.name).unlink()
    s = lib.run(selection=Selection(exclude=["Report*"]))
    assert lib.name not in lib.files() and s["finished"]
    lib.run()  # chosen again
    lib.expect(old=1)


@pytest.mark.parametrize("lib", ["extra", "browser extra"], indirect=True)
def test_a_deleted_extra_format_comes_back_only_if_asked_for(lib):
    lib.run()
    (lib.dest / "Report.pdf").unlink()
    asked = len(lib.fake.hits)
    s = lib.run(formats={})
    assert lib.files() == {"Report.docx": 1} and len(lib.fake.hits) == asked and s["finished"]
    lib.new_version()
    lib.run(formats={})
    assert lib.files() == {"Report.docx": 2}
    lib.run()
    lib.expect(old=2)


@pytest.mark.parametrize("lib", ["extra"], indirect=True)
def test_an_extra_format_that_failed_is_a_failure(lib, capsys):
    real = lib.fake.answer
    lib.fake.answer = lambda path: (403, "text/html", b"<title>Not now</title>") if "format=pdf" in path else real(path)
    s = lib.run()
    assert lib.res.code == run.EXIT_FAILED and s["finished"]
    cli.print_summary(s)
    said = capsys.readouterr().out
    assert said.split("\n")[1] == "Finished, but 1 file failed. Run the same command again to retry it." and "Done." not in said
    lib.fake.answer = real
    s = lib.run()
    assert lib.res.code == run.EXIT_OK
    cli.print_summary(s)
    assert capsys.readouterr().out.split("\n")[1] == "Done."


@pytest.mark.parametrize("lib", ["extra"], indirect=True)
def test_an_extra_format_that_failed_is_not_tried_again_unasked(lib):
    real = lib.fake.answer
    lib.fake.answer = lambda path: (200, "text/html", b"<!DOCTYPE html><title>Odd</title>") if "format=pdf" in path else real(path)
    assert "extra_failed" in lib.run()["attention"]
    lib.fake.answer = real
    asked = len(lib.fake.hits)
    s = lib.run(formats={})
    assert len(lib.fake.hits) == asked and s["attention"] == {} and lib.files() == {"Report.docx": 1}
    lib.run()
    lib.expect(old=1)


@pytest.mark.parametrize("lib", ["extra", "browser extra"], indirect=True)
def test_an_edited_pdf_beside_a_deleted_word_file_stays_as_it_is(lib):
    lib.run()
    lib.edit()
    (lib.dest / "Report.docx").unlink()
    for _ in range(2):
        s = lib.run()
        assert lib.files() == {"Report.docx": 1, "Report.pdf": EDIT}
        assert "edited_copies" not in s["attention"]  # nothing new for it, so nothing to say


def same_size(lib):
    """The next version online, of the same size and only a placeholder here. Its contents come with the placeholder's."""
    path = lib.src / lib.rel
    data = path.read_bytes()
    lib.version += 1
    if not lib.google:
        path.write_bytes(data.replace(b"version %d" % (lib.version - 1), b"version %d" % lib.version))
    os.utime(path, (lib.time, lib.time))
    assert path.stat().st_size == len(data)


@pytest.mark.parametrize("missed", [False, True], ids=["", "missed by 0.1.4"])
@every_route
def test_a_new_version_of_the_same_size_is_seen_while_it_is_a_placeholder(lib, missed):
    lib.run()
    status, away_now = lib.row()["status"], [True]
    same_size(lib)
    lib.mp.setattr(inventory, "is_placeholder", lambda st: bool(away_now))
    if missed:  # it compared sizes only, so nothing in its record changed
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(run, "_near", lambda a, b: True)
            assert set(lib.run()["counts"]) == {status}
    for _ in range(2):
        assert lib.run()["counts"] == {"not_on_disk": 1} and lib.res.code == run.EXIT_OK
        assert lib.row()["note"] == run.OLDER and set(lib.files().values()) == {1}
    for why, dot in (("it was read, but is still only a placeholder", "."), ("Google Drive didn't deliver it. Is Drive running and signed in?", "")):
        lib.mp.setattr(placeholders, "fetch_all", lambda todo, **_: [(False, why) for _ in todo])
        lib.run(fetch_placeholders=True)
        assert lib.row()["note"] == f"{why}{dot} {run.OLDER}"
    lib.mp.setattr(placeholders, "fetch_all", lambda todo, **_: [(away_now.clear() or True, "") for _ in todo])
    assert set(lib.run(fetch_placeholders=True)["counts"]) == {status} and run.OLDER not in lib.row()["note"]
    lib.expect(old=2)


def test_a_placeholder_whose_date_did_not_move_is_still_done(lib):
    lib.run()
    os.utime(lib.src / lib.rel, (lib.time + 1, lib.time + 1))  # rounded by a drive
    lib.mp.setattr(inventory, "is_placeholder", lambda st: True)
    assert lib.run()["counts"] == {"copied": 1}


def only_placeholders(lib):
    """Every file is a placeholder until it's asked for, as in a Drive that streams. Returns the names asked for."""
    asked = []
    lib.mp.setattr(inventory, "is_placeholder", lambda st: not asked)
    lib.mp.setattr(placeholders, "fetch_all", lambda todo, **_: [(asked.append(p.name) or True, "") for p, _ in todo])
    return asked


@every_route
def test_a_shortcut_file_that_is_only_a_placeholder_is_fetched_without_being_told(lib):
    asked = only_placeholders(lib)
    s = lib.run()
    if lib.google:
        assert asked == [lib.rel] and set(s["counts"]) == {"converted"}
        lib.expect(old=1)
    else:
        assert not asked and s["counts"] == {"not_on_disk": 1}  # it can be big, so only --fetch-placeholders brings it


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_a_shortcut_file_left_out_by_choice_is_not_fetched(lib):
    asked = only_placeholders(lib)
    assert lib.run(selection=Selection(exclude=["Report*"]))["counts"] == {"skipped": 1} and not asked


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_a_refused_file_is_not_asked_for_again_because_its_shortcut_was_freed(lib):
    refused(lib)
    asked, hits = only_placeholders(lib), len(lib.fake.hits)
    assert lib.run()["counts"] == {"not_found": 1} and not asked and len(lib.fake.hits) == hits
    assert lib.run(recheck=True)["counts"] == {"converted": 1} and asked == [lib.rel]


class Streamed:
    """A Drive that streams: every file it's told to free is a placeholder until gdocout asks for it."""

    def __init__(self, lib, broken=()):
        self.lib, self.broken, self.running, self.away, self.asked = lib, broken, True, set(), []
        self.free()
        lib.mp.setattr(inventory, "is_placeholder", lambda st: st.st_ino in self.away)
        lib.mp.setattr(placeholders, "fetch_one", self.fetch)

    def free(self):
        self.away |= {p.stat().st_ino for p in self.lib.src.rglob("*") if p.is_file()}

    def fetch(self, path, size):
        self.asked.append(path.name)
        if not self.running or path.name in self.broken:
            return False, "Google Drive didn't deliver it. Is Drive running and signed in?"
        self.away.discard(path.stat().st_ino)
        return True, ""


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_files_drive_cannot_deliver_do_not_hold_up_the_others(lib):
    broken = [f"A {i:02}.mov" for i in range(16)]
    for name in (*broken, *(f"B {i:02}.mov" for i in range(30))):
        (lib.src / name).write_bytes(name.encode())
    drive = Streamed(lib, broken)
    s = lib.run(fetch_placeholders=True)
    assert s["counts"] == {"converted": 1, "copied": 30, "not_on_disk": len(broken)} and lib.res.code == run.EXIT_FAILED
    assert drive.asked[0] == lib.rel  # the tiny shortcut files come first
    assert lib.run()["counts"] == s["counts"] and lib.res.code == run.EXIT_OK  # nobody asked for the rest this time


@pytest.mark.parametrize("lib", ["converted", "copied"], indirect=True)
def test_a_drive_that_delivers_nothing_is_not_done(lib, capsys):
    drive = Streamed(lib)
    drive.running = False
    s = lib.run()
    assert s["counts"] == {"not_on_disk": 1}
    cli.print_summary(s)
    first = capsys.readouterr().out.split("\n")[1]
    if lib.google:
        assert lib.res.code == run.EXIT_FAILED and first == (
            "Finished, but Google Drive didn't deliver 1 file. Check that Drive is running and signed in, then run the same command again.")
    else:
        assert lib.res.code == run.EXIT_OK and first == "Done." and not drive.asked
    drive.running = True
    assert set(lib.run(fetch_placeholders=True)["counts"]) == {lib.row()["status"]} and lib.res.code == run.EXIT_OK
    lib.expect(old=1)


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_a_sample_says_that_drive_did_not_deliver(lib, capsys):
    for i in range(3):
        stub(lib.src / f"More {i}.gdoc", f"okdoc{i}bbbbbb")
    Streamed(lib, broken=["More 0.gdoc", "More 1.gdoc"])
    s = lib.run(limit=1)
    says = ("Not finished yet, and Google Drive didn't deliver 2 files. Check that Drive is running and signed in, then run the same "
            "command again to continue.")
    assert s["counts"] == {"converted": 1, "not_on_disk": 2, "pending": 1} and lib.res.code == run.EXIT_FAILED
    cli.print_summary(s)
    assert capsys.readouterr().out.split("\n")[1] == says
    assert cli.main(["report", str(lib.dest)]) == 0  # from what the run saved
    assert f'"failed":"{says}"' in (lib.dest / "gdocout-report.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("broken_too", [False, True], ids=["Drive is off", "only the shortcuts can't come"])
@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_after_shortcuts_that_did_not_come_a_few_others_tell(lib, broken_too):
    shortcuts, others = [f"More {i:02}.gdoc" for i in range(40)], [f"B {i:02}.mov" for i in range(40)]
    for i, name in enumerate(shortcuts):
        stub(lib.src / name, f"okdoc{i:02}bbbbb")
    for name in others:
        (lib.src / name).write_bytes(name.encode())
    drive = Streamed(lib, [lib.rel, *shortcuts])
    drive.running = broken_too
    counts = lib.run(fetch_placeholders=True)["counts"]
    first = [n for n in drive.asked if n not in others]
    assert placeholders.GIVE_UP + placeholders.OTHERS <= len(first) <= 21
    if broken_too:
        assert counts == {"copied": 40, "not_on_disk": 41}
    else:
        assert counts == {"not_on_disk": 81} and len(drive.asked) - len(first) == placeholders.AT_ONCE


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_stop_ends_the_asking_too(lib):
    for i in range(50):
        stub(lib.src / f"More {i}.gdoc", f"okdoc{i}bbbbbb")
    drive, cancel = Streamed(lib), threading.Event()
    fetch_one = drive.fetch
    lib.mp.setattr(placeholders, "fetch_one", lambda path, size: (len(drive.asked) < 5 or cancel.set(), fetch_one(path, size))[1])
    s = lib.run(cancel=cancel)
    assert len(drive.asked) < 12 and s["stopped"] and lib.res.code == run.EXIT_INTERRUPTED and "converted" not in s["counts"]
    assert lib.row("More 49.gdoc")["note"] == inventory.ONLY_A_PLACEHOLDER
    lib.mp.setattr(placeholders, "fetch_one", fetch_one)
    assert lib.run()["counts"] == {"converted": 51}


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_an_ordinary_file_that_is_not_here_yet_keeps_its_name(lib):
    for name in ("Report.docx", "Report.pdf"):
        (lib.src / name).write_bytes(b"the ordinary " + name.encode())
    Streamed(lib)
    assert run.scan(lib.src)["renamed"] == 1
    lib.run()
    assert {p.name for p in lib.dest.glob("Report*")} == {"Report (from Google Docs).docx"}
    lib.run(formats=WORD_AND_PDF)
    lib.run(formats=WORD_AND_PDF, fetch_placeholders=True)
    assert {p.name for p in lib.dest.glob("Report*")} == {
        "Report.docx", "Report.pdf", "Report (from Google Docs).docx", "Report (from Google Docs).pdf"}
    assert (lib.dest / "Report.docx").read_bytes() == b"the ordinary Report.docx"


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_a_new_version_beside_an_edited_one_leaves_that_name_free_too(lib):
    lib.run()
    (lib.src / "Report (2).docx").write_bytes(b"the ordinary one")
    drive = Streamed(lib)
    edited = make_docx("my own words")
    (lib.dest / "Report.docx").write_bytes(edited)
    lib.new_version()
    drive.free()
    lib.run()
    lib.run(fetch_placeholders=True)
    assert {p.name for p in lib.dest.glob("Report*")} == {"Report.docx", "Report (2).docx", "Report (3).docx"}
    assert (lib.dest / "Report (2).docx").read_bytes() == b"the ordinary one" and (lib.dest / "Report.docx").read_bytes() == edited


@pytest.mark.parametrize("lib", ["browser"], indirect=True)
def test_an_extra_format_from_the_browser_leaves_that_name_free_too(lib):
    lib.signed_in = False
    lib.run()  # refused, so it has no name in the copy yet
    (lib.src / "Report.pdf").write_bytes(b"the ordinary one")
    drive = Streamed(lib)
    drive.away.discard((lib.src / lib.rel).stat().st_ino)
    lib.signed_in = True
    lib.run(formats=WORD_AND_PDF)
    lib.run(formats=WORD_AND_PDF, fetch_placeholders=True)
    assert {p.name for p in lib.dest.glob("Report*")} == {"Report.docx", "Report.pdf", "Report (from Google Docs).pdf"}
    assert (lib.dest / "Report.pdf").read_bytes() == b"the ordinary one"


def form_page(lib):
    """A form, its link page, and a Drive that isn't running and has freed the form's shortcut file."""
    form, page = lib.src / "Form.gform", lib.dest / "Form (Google Forms link).html"
    stub(form, "form1aaaaaaa")
    os.utime(form, (lib.time, lib.time))
    lib.run()
    assert b"open?id=form1aaaaaaa" in page.read_bytes()
    drive = Streamed(lib)
    drive.running = False
    return form, page, drive


@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_a_link_page_stays_while_drive_is_off(lib):
    form, page, drive = form_page(lib)
    for _ in range(2):
        assert lib.run()["counts"] == {"converted": 1, "not_on_disk": 1} and page.exists()
    drive.running = True
    assert lib.run()["counts"] == {"converted": 1, "no_offline_format": 1} and page.exists()
    assert len(list(lib.dest.glob("Form*"))) == 1


@pytest.mark.parametrize("new, edited", [("form2aaaaaaa", False), ("form1aaaaaaa", False), ("form2aaaaaaa", True)],
                         ids=["another document", "the same one, changed", "with the user's words on the page"])
@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_no_link_page_points_to_another_document_while_drive_is_off(lib, new, edited):
    """A placeholder's time says that it's another file, but not which one. So the page goes, and comes back with Drive."""
    form, page, drive = form_page(lib)
    if edited:
        lib.edit(page.name, b"<p>who to ask about it</p>")
    stub(form, new)
    os.utime(form, (lib.time + 5000, lib.time + 5000))
    drive.free()
    for _ in range(2):
        assert lib.run()["counts"] == {"converted": 1, "not_on_disk": 1} and page.exists() is edited
    drive.running = True
    for _ in range(2):
        lib.run()
        assert [p.name for p in lib.dest.glob("Form*")] == [page.name]
        assert page.read_bytes() == b"<p>who to ask about it</p>" if edited else f"open?id={new}".encode() in page.read_bytes()
        drive.free()  # nothing new, so the page stays
        drive.running = False


@pytest.mark.parametrize("choice", [{"exclude": ["Form*"]}, {"only": ["pdf"]}, {"skip": ["google"]}, {"files": {"report.gdoc"}}, {"convert": False}],
                         ids=["exclude", "only", "skip", "files-from", "no-convert"])
@pytest.mark.parametrize("readable", [False, True], ids=["a placeholder", "it can be read"])
@pytest.mark.parametrize("lib", ["converted"], indirect=True)
def test_the_link_page_of_a_file_that_is_left_out_stays(lib, choice, readable):
    """It may be about another document by now. That's for a run that includes the file."""
    form, page, drive = form_page(lib)
    before = page.read_bytes()
    stub(form, "form2aaaaaaa")
    os.utime(form, (lib.time + 5000, lib.time + 5000))
    drive.away.clear() if readable else drive.free()
    for _ in range(2):
        s = lib.run(selection=Selection(**choice))
        assert s["counts"]["skipped"] == 1 and page.read_bytes() == before and lib.row("Form.gform")["link_rel"] == page.name
    lib.run()
    assert b"open?id=form2aaaaaaa" in page.read_bytes() if readable else not page.exists()


@pytest.mark.parametrize("lib", ["browser"], indirect=True)
def test_no_link_page_points_to_another_document_before_its_turn(lib):
    """The new document's shortcut can be read, but this run is only a sample."""
    lib.signed_in = False
    lib.run()
    assert b"private1aaaa" in (lib.dest / PAGE).read_bytes()
    run.copy_library(options(lib.src, lib.dest, lib.fake, recheck=True, limit=0))
    assert lib.row()["status"] == "pending" and (lib.dest / PAGE).exists()  # still the same one
    stub(lib.src / lib.rel, "okdoc2aaaaaa")
    run.copy_library(options(lib.src, lib.dest, lib.fake, limit=0))
    assert lib.row()["status"] == "pending" and not (lib.dest / PAGE).exists()


def test_a_google_vids_shortcut_is_fetched_like_the_others(lib):
    stub(lib.src / "Film.gvid", "vid1aaaaaaaa")
    (lib.src / "Mine.gvid").write_bytes(b"something else of that name")
    drive = Streamed(lib)
    drive.away.discard((lib.src / lib.rel).stat().st_ino)
    for _ in range(2):
        drive.running = True
        assert lib.run()["counts"] == {"copied": 2, "no_offline_format": 1}
        assert (lib.dest / "Film (Google file link).html").exists() and (lib.dest / "Mine.gvid").read_bytes() == b"something else of that name"
        assert set(drive.asked) <= {"Film.gvid", "Mine.gvid"}
        drive.free()
        drive.running = False
        assert lib.run()["counts"]["copied"] == 2  # an ordinary file that was copied stays one


@pytest.mark.parametrize("lib", ["copied"], indirect=True)
def test_a_new_version_that_only_differs_in_size_gets_the_note_too(lib):
    lib.run()
    before = lib.time
    lib.new_version()
    os.utime(lib.src / lib.rel, (before, before))
    Streamed(lib)
    assert lib.run()["counts"] == {"not_on_disk": 1} and lib.row()["note"] == run.OLDER


def noted(lib, **kw):
    """Whether the note about an older version is there, while the original is only a placeholder."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(inventory, "is_placeholder", lambda st: st.st_ino == (lib.src / lib.rel).stat().st_ino)
        mp.setattr(placeholders, "fetch_all", lambda todo, **_: [(False, "") for _ in todo])
        assert set(lib.run(**kw)["counts"]) == {"not_on_disk"}
        return run.OLDER in lib.row()["note"]


@pytest.mark.parametrize("before", [0, 1], ids=["the first version", "a later one"])
@every_route
def test_the_older_version_gets_the_note_after_a_killed_run_too(lib, before):
    for _ in range(before):
        lib.run()
        lib.new_version()
    lib.killed()
    if lib.route in ("copied", "converted"):  # what the copy holds is up to date; the others get done from what's known
        assert not noted(lib)
    lib.new_version()
    for _ in range(2):
        assert noted(lib)
    lib.run()
    lib.expect(old=2 + before)


@every_route
def test_a_file_of_the_users_own_is_not_called_the_older_version(lib):
    lib.run()
    lib.edit()
    lib.new_version()
    if lib.extra:
        (lib.dest / "Report.docx").unlink()
    for _ in range(2):
        assert not noted(lib)
    lib.edit(data=(lib.dest / lib.name).read_bytes() + b"!")
    assert not noted(lib)


@every_route
def test_a_file_of_the_users_own_with_the_old_size_is_not_called_the_older_version(lib):
    """Only its contents tell. They're read, and aren't gdocout's."""
    lib.run()
    lib.edit(data=(lib.dest / lib.name).read_bytes()[::-1])
    lib.new_version()
    if lib.extra:
        (lib.dest / "Report.docx").unlink()
    for _ in range(2):
        assert not noted(lib)


@every_route
def test_a_copy_that_is_only_a_placeholder_is_not_downloaded_for_the_note(lib):
    """The copy is in a cloud folder. Its time says it may be another file, but reading it would download it."""
    lib.run()
    lib.new_version()
    if lib.extra:
        (lib.dest / "Report.docx").unlink()
    copy, read, sha256 = lib.dest / lib.name, [], run._sha256
    os.utime(copy, (1_750_000_000, 1_750_000_000))
    lib.mp.setattr(run, "_sha256", lambda p: read.append(p.name) or sha256(p))
    lib.mp.setattr(inventory, "is_placeholder", lambda st: st.st_ino in {p.stat().st_ino for p in (copy, lib.src / lib.rel)})
    lib.mp.setattr(placeholders, "fetch_all", lambda todo, **_: [(False, "") for _ in todo])
    for _ in range(2):
        assert lib.run()["counts"] == {"not_on_disk": 1} and run.OLDER in lib.row()["note"] and read == []


@every_route
def test_a_file_of_the_users_own_is_not_called_the_older_version_after_a_killed_run(lib):
    lib.killed()
    lib.edit()
    lib.new_version()
    if lib.extra:
        (lib.dest / "Report.docx").unlink()
    assert not noted(lib) and lib.files() == {lib.name: EDIT}


def test_the_older_version_beside_an_edited_file_gets_the_note_after_a_killed_run(lib):
    lib.run()
    lib.edit()
    lib.new_version()
    lib.killed()
    assert not noted(lib)
    lib.new_version()
    assert noted(lib) and lib.files() == {"Report.txt": EDIT, "Report (2).txt": 2}


def test_an_old_version_is_no_news_when_the_newest_is_beside_it(lib):
    lib.run()
    first, time = (lib.dest / lib.name).read_bytes(), lib.time
    lib.edit()
    lib.new_version()
    lib.killed()
    lib.edit(data=first, time=time)  # the user takes the edit back
    for _ in range(2):
        assert not noted(lib) and lib.files() == {"Report.txt": 1, "Report (2).txt": 2}
    lib.new_version()
    assert noted(lib)


@pytest.mark.parametrize("lib", ["extra", "browser extra"], indirect=True)
def test_an_old_pdf_whose_word_copy_is_gone_gets_the_note(lib):
    lib.run()
    (lib.dest / "Report.docx").unlink()
    assert not noted(lib)
    lib.new_version()
    for _ in range(2):
        assert noted(lib) and lib.files() == {"Report.pdf": 1}


@every_route
def test_the_copy_is_not_read_on_every_run_for_the_note(lib):
    lib.run()
    lib.new_version()
    read, sha256 = [], run._sha256
    lib.mp.setattr(run, "_sha256", lambda p: read.append(p.name) or sha256(p))
    assert noted(lib) and read == []  # its size and time are those of the last version
    os.utime(lib.dest / lib.name, (1_750_000_000, 1_750_000_000))
    if lib.extra:
        (lib.dest / "Report.docx").unlink()
    assert noted(lib) and read == [lib.name]  # only the time differs, so it may still be the last version


@every_route
def test_a_deleted_copy_of_a_placeholder_is_not_called_done(lib):
    lib.run()
    size, away_now = (lib.src / lib.rel).stat().st_size, [True]
    lib.mp.setattr(inventory, "is_placeholder", lambda st: bool(away_now) and st.st_size == size)
    status = lib.row()["status"]
    assert set(lib.run()["counts"]) == {status}  # the copy is there, so its state stands
    if lib.extra:
        (lib.dest / "Report.docx").unlink()
    (lib.dest / lib.name).unlink()
    s = lib.run()
    assert s["counts"] == {"not_on_disk": 1} and s["finished"]
    lib.mp.setattr(placeholders, "fetch_all", lambda todo, **_: [(away_now.clear() or True, "") for _ in todo])
    s = lib.run(fetch_placeholders=True)
    assert set(s["counts"]) == {status}
    lib.expect(old=1)


@pytest.mark.parametrize("fetched", [False, True], ids=["later-on-disk", "fetched"])
@pytest.mark.parametrize("lib", ["extra"], indirect=True)
def test_a_pdf_is_not_left_behind_when_the_word_file_is_fetched_again(lib, fetched):
    """The Word copy is gone, and the new version is only a placeholder at first."""
    lib.run()
    (lib.dest / "Report.docx").unlink()
    lib.new_version()
    (placeholder_then_fetched if fetched else placeholder)(lib)
    for _ in range(2):
        lib.run()
        lib.expect(old=2)


PASSED_OVER = [("extra", m) for m in (unreadable, placeholder, away, left_out, refused)]
PASSED_OVER += [("browser extra", m) for m in (unreadable, placeholder, away, left_out, never_arrived)]


@pytest.mark.parametrize("lib, mishap", PASSED_OVER, indirect=["lib"], ids=[f"{r}-{m.__name__}" for r, m in PASSED_OVER])
def test_a_pdf_never_stays_older_than_the_word_file_beside_it(lib, mishap):
    """The new version came while the original couldn't be had, and then a run asks for Word only."""
    lib.run()
    lib.new_version()
    mishap(lib)
    for _ in range(2):
        lib.run(formats={"document": ["docx"]}, recheck=True)
        lib.expect(old=2)


@pytest.mark.parametrize("lib", ["converted", "extra"], indirect=True)
def test_a_deleted_word_file_comes_back_only_in_the_formats_asked_for(lib):
    lib.run()
    (lib.dest / "Report.docx").unlink()
    only_pdf = {"document": ["pdf"]}
    for _ in range(2):
        asked = len(lib.fake.hits)
        s = lib.run(formats=only_pdf)
        assert lib.files() == {"Report.pdf": 1} and s["counts"] == {"converted": 1} and s["finished"]
        assert lib.row()["fmt"] == "pdf" and lib.row()["out_rel"] == "Report.pdf" and not lib.row()["extra"]
    assert len(lib.fake.hits) == asked
    lib.new_version()
    lib.run(formats=only_pdf)
    assert lib.files() == {"Report.pdf": 2}
    lib.run(formats={})
    assert lib.files() == {"Report.docx": 2, "Report.pdf": 2}


@pytest.mark.parametrize("lib", ["converted", "extra"], indirect=True)
def test_a_deleted_word_file_of_a_placeholder_is_not_called_done_by_a_pdf_run(lib):
    lib.run()
    (lib.dest / "Report.docx").unlink()
    if lib.extra:
        (lib.dest / "Report.pdf").unlink()
    size = (lib.src / lib.rel).stat().st_size
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(inventory, "is_placeholder", lambda st: st.st_size == size)
        assert lib.run(formats={"document": ["pdf"]})["counts"] == {"not_on_disk": 1}
    lib.run(formats={"document": ["pdf"]})
    assert lib.files() == {"Report.pdf": 1}


@pytest.mark.parametrize("formats, files", [(WORD_AND_PDF, {"Report.docx": 1, "Report.pdf": 1}), ({"document": ["pdf"]}, {"Report.pdf": 1})],
                         ids=["word and pdf", "pdf"])
@pytest.mark.parametrize("lib", ["browser"], indirect=True)
def test_the_first_browser_run_fetches_every_format_it_asks_for(lib, formats, files):
    """An earlier run was refused, and asked for the Word file only."""
    run.copy_library(options(lib.src, lib.dest, lib.fake))
    assert lib.files() == {} and lib.row()["status"] == "not_shared"
    s = lib.run(formats=formats)
    assert lib.files() == files and s["counts"] == {"converted": 1} and s["finished"]


PAGE = "Report (Google Docs link).html"


@pytest.mark.parametrize("of_013", [False, True], ids=["now", "0.1.3"])
@pytest.mark.parametrize("lib", ["browser"], indirect=True)
def test_a_link_page_the_user_edited_stays(lib, of_013):
    lib.signed_in = False
    lib.run()
    if of_013:
        forget_pages(lib)
    lib.edit(PAGE, b"<p>who to ask about it</p>")
    lib.run()
    assert (lib.dest / PAGE).read_bytes() == b"<p>who to ask about it</p>"
    lib.signed_in = True
    lib.run()
    assert (lib.dest / PAGE).read_bytes() == b"<p>who to ask about it</p>" and lib.files() == {"Report.docx": 1}
    assert lib.row()["link_rel"] == ""


@pytest.mark.parametrize("of_013", [False, True], ids=["now", "0.1.3"])
@pytest.mark.parametrize("lib", ["browser"], indirect=True)
def test_a_link_page_nobody_touched_goes_when_the_file_comes(lib, of_013, monkeypatch):
    lib.signed_in = False
    lib.run()
    if of_013:
        forget_pages(lib)
        lib.edit(PAGE, (lib.dest / PAGE).read_bytes().replace(b"gdocout " + run.__version__.encode(), b"gdocout 0.1.3").replace(b"\n", b"\r\n"))
    monkeypatch.setattr(run.time, "strftime", lambda f: "2027-01-01")  # another day, another date in the page
    lib.run()
    assert b"2027-01-01" in (lib.dest / PAGE).read_bytes()
    lib.signed_in = True
    lib.run()
    assert not (lib.dest / PAGE).exists() and lib.files() == {"Report.docx": 1}


@pytest.mark.parametrize("lib", ["browser"], indirect=True)
def test_a_link_page_edited_after_a_killed_run_stays(lib):
    lib.signed_in = False
    lib.killed(after_pages=True)
    page = (lib.dest / PAGE).read_bytes()
    lib.edit(PAGE, page.replace(b"wants a sign-in", b"wants a sign-in. Ask the office"))  # only the words between the tags
    lib.run()
    assert b"Ask the office" in (lib.dest / PAGE).read_bytes()
    assert len(list(lib.dest.glob("*link*.html"))) == 1  # and it's still known as this file's page


def forget_pages(lib):
    """The record as 0.1.3 left it: nothing in it about the page."""
    con = sqlite3.connect(str(lib.dest / ".gdocout/state.db"))
    con.execute("UPDATE files SET facts = '{}'")
    con.commit()
    con.close()


def test_a_whole_deleted_folder_comes_back(library, tmp_path, fake_google):
    dest = tmp_path / "Copy"
    run.copy_library(options(library, dest, fake_google))
    before = {p.relative_to(dest) for p in dest.rglob("*")}
    shutil.rmtree(dest / "Work")
    run.copy_library(options(library, dest, fake_google))
    assert {p.relative_to(dest) for p in dest.rglob("*")} == before


def test_a_renamed_copy_stays_and_the_file_comes_back(lib):
    lib.run()
    (lib.dest / "Report.txt").rename(lib.dest / "Mine.txt")
    lib.run()
    assert lib.files() == {"Mine.txt": 1, "Report.txt": 1}
