"""The signed-in browser pass and asking Google Drive for placeholders, without a real browser or Drive.

Every address and token here is made up. Time is faked where a test waits for downloads: FakeBrowser and Folder
put files down when the program looks at the clock's next step, not when a real second has passed.
"""

import errno
import json
import os
import random
import plistlib
import re
import subprocess
import sys
import time
import unicodedata
import zipfile

import pytest
from conftest import make_docx, stub

from gdocout import browser, fetch, inventory, placeholders, run
from gdocout.pacing import Pacer


def fast_pacer():
    return Pacer(start=2, maximum=4, ramp_every=2, first_pause=0.05, max_pause=0.2, give_up_after=3, min_gap=0, sleep_cap=0.01)


class Clock:
    """Stands in for time: sleeping moves it on at once, and whatever was planned until then happens."""

    def __init__(self):
        self.now, self.plan = 0.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        due, self.plan = [x for x in self.plan if x[0] <= self.now], [x for x in self.plan if x[0] > self.now]
        for _, what in sorted(due, key=lambda x: x[0]):
            what()

    def after(self, seconds, what):
        self.plan.append((self.now + seconds, what))


@pytest.fixture
def clock(monkeypatch):
    """Every wait for a download runs on this clock."""
    c, real = Clock(), browser.wait_for_download
    monkeypatch.setattr(browser, "wait_for_download", lambda *a, **kw: real(*a, clock=c.monotonic, sleep=c.sleep, **kw))
    return c


ADDRESS_KEY = "only-in-the-address"  # stands for the access token in Google's address


def google_address(gid, fmt="docx"):
    return f"https://doc-00-aa-docstext.googleusercontent.com/export/hash1/hash2/1700000000000/1111/2222/{gid}?format={fmt}&dat={ADDRESS_KEY}"


@pytest.fixture
def marks(monkeypatch):
    """What browsers noted on files, by name, so the same tests run on every system."""
    noted = {}
    monkeypatch.setattr(browser, "_mark", lambda path: noted.get(path.name, []))
    return noted


class FakeBrowser:
    """Signed in to an account that can open some files: those it 'downloads' into the folder, like a browser would.
    `titles` holds the document's title in Google by ID; `noted`, if given, gets the mark a moment after the file."""

    def __init__(self, folder, clock, titles, noted=None, wait=0.2):
        self.folder, self.clock, self.titles, self.noted, self.wait, self.urls = folder, clock, titles, noted, wait, []

    def __call__(self, url, background):
        self.urls.append(url)
        gid = url.split("/d/")[1].split("/")[0]
        if gid not in self.titles:
            return
        fmt = "docx" if "format=docx" in url else "pdf"
        name = f"{self.titles[gid]}.{fmt}"
        body = make_docx("signed in " + gid) if fmt == "docx" else b"%PDF-1.4\n%%EOF\n"
        part = self.folder / (name + ".crdownload")

        def land():  # finished: the browser renames it to its real name
            part.write_bytes(body)
            part.rename(self.folder / name)

        self.clock.after(self.wait, lambda: part.write_bytes(body[:10]))  # still downloading…
        self.clock.after(self.wait + 0.3, land)
        if self.noted is not None:
            self.clock.after(self.wait + 1.3, lambda: self.noted.update({name: [google_address(gid, fmt)]}))


def opts(src, dest, fake_google, fb, dl, **kw):
    return run.Options(source=src, dest=dest, http=fetch.Http(timeout=10, rewrite=fake_google.rewrite), pacer=fast_pacer(),
                       retry_wait=0, say=lambda m: None, browser="default", downloads=dl, browser_timeout=kw.pop("timeout", 60), opener=fb, **kw)


def stub_with_account(path, file_id, account="owner@example.com"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"doc_id": file_id, "resource_key": "", "email": account}))


def test_refused_files_come_through_the_signed_in_browser(tmp_path, fake_google, clock):
    src, dl, dest = tmp_path / "Drive", tmp_path / "Downloads", tmp_path / "Copy"
    dl.mkdir()
    stub_with_account(src / "Mine.gdoc", "private1aaaa")
    stub(src / "Open.gdoc", "okdoc1aaaaaa")
    fb = FakeBrowser(dl, clock, {"private1aaaa": "Mine"})
    res = run.copy_library(opts(src, dest, fake_google, fb, dl, formats={"document": ["docx", "pdf"]}))
    assert res.summary["counts"] == {"converted": 2}
    assert (dest / "Mine.docx").exists() and (dest / "Mine.pdf").exists()
    assert not list(dl.iterdir())  # moved out of the downloads folder, nothing left behind
    assert fb.urls and all("authuser=owner@example.com" in u for u in fb.urls)
    assert not (dest / "Mine (Google Docs link).html").exists()


def test_browser_without_access_stops_early_and_says_why(tmp_path, fake_google, clock):
    src, dl, dest = tmp_path / "Drive", tmp_path / "Downloads", tmp_path / "Copy"
    dl.mkdir()
    for i in range(5):
        stub(src / f"Locked{i}.gdoc", f"private{i}aaaaaaa")
    said = []
    fb = FakeBrowser(dl, clock, {})
    o = opts(src, dest, fake_google, fb, dl)
    o.say = said.append
    res = run.copy_library(o)
    assert res.summary["counts"] == {"not_shared": 5}
    assert len(fb.urls) == 3  # gave up after three in a row, instead of opening five tabs
    assert any("Sign in to Google there" in m for m in said)


class Folder:
    """A downloads folder in which files, and the marks on them, land at given seconds."""

    def __init__(self, path, clock, marks):
        self.path, self.clock, self.marks = path, clock, marks
        (path / "old.docx").write_bytes(b"x")
        self.before = browser.snapshot(path)

    def land(self, name, at=1.0, mark=None, mark_at=None):
        """mark_at: when the browser writes the mark, if that's later than the file."""
        note = lambda: self.marks.update({name: mark})
        self.clock.after(at, lambda: (self.path / name).write_bytes(b"xyz"))
        if mark is not None:
            self.clock.after(at if mark_at is None else mark_at, note)

    def wait(self, title=None, gid="ours1aaaaaaa", timeout=10, **kw):
        d = browser.wait_for_download(self.path, self.before, {".docx"}, timeout=timeout, gid=gid, title=title, **kw)
        return d.path.name if d.path else d.left


@pytest.fixture
def dl(tmp_path, clock, marks):
    return Folder(tmp_path, clock, marks)


def test_wait_for_download_ignores_partial_and_other_files(dl):
    (dl.path / "new.docx.crdownload").write_bytes(b"x")
    (dl.path / "photo.jpg").write_bytes(b"x")
    (dl.path / ".hidden.docx").write_bytes(b"x")
    assert dl.wait() == []
    (dl.path / "Report.docx").write_bytes(b"xyz")
    assert dl.wait() == "Report.docx"


def test_a_strangers_file_first_then_the_right_one(dl):
    dl.land("Letter.docx", at=1)
    dl.land("Budget.docx", at=6)
    assert dl.wait("Budget") == "Budget.docx"
    assert (dl.path / "Letter.docx").exists()


def test_only_a_strangers_file_is_left_alone_and_named(dl):
    dl.land("Letter.docx")
    assert dl.wait("Budget") == ["Letter.docx"]


OUTSIDE = ["https://mail.example.com/attachment/ours1aaaaaaa"]


@pytest.mark.parametrize("mark, taken", [
    ([google_address("ours1aaaaaaa")], {"Other.docx": True, "Budget.docx": True}),
    ([google_address("other1aaaaaa")], {"Other.docx": False, "Budget.docx": False}),
    (OUTSIDE, {"Other.docx": False, "Budget.docx": False}),
    (["about:internet"], {"Other.docx": False, "Budget.docx": True}),
    (["https://docs.google.com/document/u/0/"], {"Other.docx": False, "Budget.docx": True}),
    ([], {"Other.docx": False, "Budget.docx": True}),
], ids=["our ID", "another ID", "another site", "about:internet", "Google without an ID", "none"])
def test_the_mark_decides_and_the_name_where_it_says_nothing(dl, mark, taken):
    for name, yes in taken.items():
        for p in dl.path.glob("[OB]*.docx"):
            p.unlink()
        dl.land(name, mark=mark)
        got = dl.wait("Budget", others={"ours1aaaaaaa", "other1aaaaaa"})
        assert (got == name) == yes, name


def test_a_mark_that_comes_a_second_after_the_file(dl):
    dl.land("New title.docx", at=1, mark=[google_address("ours1aaaaaaa")], mark_at=2)
    assert dl.wait("Budget") == "New title.docx"


def test_a_late_mark_from_another_site_beats_a_name_that_fits(dl, monkeypatch):
    monkeypatch.setattr(browser, "MARKED", True)
    dl.land("Budget.docx", at=1, mark=OUTSIDE, mark_at=2)
    assert dl.wait("Budget") == []


def test_a_mark_that_is_ours_beats_a_name_that_fits(dl):
    dl.land("Budget.docx", at=1, mark=["about:internet"])
    dl.land("New title.docx", at=1, mark=[google_address("ours1aaaaaaa")])
    assert dl.wait("Budget") == "New title.docx"


def test_a_file_from_another_site_is_neither_named_nor_counted(dl):
    dl.land("Letter.docx", mark=OUTSIDE, mark_at=2)
    assert dl.wait("Budget") == []
    dl.land("Notes.docx")
    assert dl.wait("Budget") == ["Notes.docx"]


@pytest.mark.parametrize("address, says", [
    (google_address("ours1aaaaaaa"), browser.OURS),
    ("https://docs.google.com/document/d/ours1aaaaaaa/export?format=docx", browser.OURS),
    ("https://docs.google.com/uc?export=download&id=ours1aaaaaaa", browser.OURS),
    ("blob:https://docs.google.com/ours1aaaaaaa", browser.OURS),
    ("http://docs.google.com/document/d/ours1aaaaaaa/export", browser.UNSAID),  # not https
    ("https://docs.google.com/document/d/xours1aaaaaaay/export", browser.OTHER),  # ours is only a part of this ID
    (google_address("stranger1aaaa"), browser.OTHER),  # of a document this run doesn't know
    ("https://docs.google.com/spreadsheets/u/1/d/stranger1aaaa/export", browser.OTHER),
    ("https://docs.google.com/uc?export=download&id=stranger1aaaa", browser.OTHER),
    ("https://drive.usercontent.google.com/download?id=stranger1aaaa&export=download", browser.OTHER),
    ("https://docs.google.com/", browser.UNSAID),
    ("https://docs.google.com/some/new/form?of=address", browser.UNSAID),
    ("https://doc-00-aa-docs.googleusercontent.com/some/new/form", browser.UNSAID),
    ("https://docs.google.com/a/new/form/other1aaaaaa/x", browser.OTHER),
    ("https://www.google.com/maps/d/kml?mid=ours1aaaaaaa", browser.OURS),
    ("https://www.google.com/maps/d/u/0/kml?mid=stranger1aaaa", browser.OTHER),
    ("https://mymaps.usercontent.google.com/some/new/form", browser.UNSAID),
    ("https://www.google.com/some/file.docx", browser.ELSEWHERE),
    ("https://mail.google.com/mail/u/0?view=att&attid=0.1", browser.ELSEWHERE),
    ("https://mail-attachment.googleusercontent.com/attachment/u/0/?view=att&attid=0.1", browser.ELSEWHERE),
    ("https://docs.google.com/d/other1aaaaaa/export?next=/d/ours1aaaaaaa/", browser.OTHER),
    ("https://notgoogle.com/d/ours1aaaaaaa", browser.ELSEWHERE),
    ("https://google.com.example.net/d/ours1aaaaaaa", browser.ELSEWHERE),
    ("https://mail.example.com/1", browser.ELSEWHERE),
    ("about:internet", browser.UNSAID),
    ("https://[broken", browser.UNSAID),
    ("", browser.UNSAID),
])
def test_what_an_address_says(address, says):
    assert browser.origin([address], "ours1aaaaaaa", {"ours1aaaaaaa", "other1aaaaaa"}) == says


EDIT_PAGE = "https://docs.google.com/document/d/ours1aaaaaaa/edit"


@pytest.mark.parametrize("download, referrer, says", [
    (google_address("other1aaaaaa"), EDIT_PAGE, browser.OTHER),
    (google_address("stranger1aaaa"), EDIT_PAGE, browser.OTHER),
    ("https://example.com/x.docx", EDIT_PAGE, browser.ELSEWHERE),
    ("https://mail.google.com/mail/u/0?view=att", EDIT_PAGE, browser.ELSEWHERE),
    (google_address("ours1aaaaaaa"), "https://example.com/links", browser.OURS),
    ("about:internet", EDIT_PAGE, browser.OURS),
    ("https://docs.google.com/some/new/form", EDIT_PAGE, browser.OURS),
    ("https://docs.google.com/some/new/form", "https://example.com/links", browser.ELSEWHERE),
])
def test_the_downloads_own_address_decides_before_the_page_it_came_from(download, referrer, says):
    assert browser.origin([download, referrer], "ours1aaaaaaa", {"ours1aaaaaaa", "other1aaaaaa"}) == says
    zone = f"[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl={referrer}\r\nHostUrl={download}\r\n".encode()
    assert browser.origin(browser._zone_addresses(zone), "ours1aaaaaaa", {"ours1aaaaaaa", "other1aaaaaa"}) == says


@pytest.mark.parametrize("mark", [google_address("stranger1aaaa"), "https://mail.google.com/mail/u/0?view=att"], ids=["a Doc", "an attachment"])
def test_a_strangers_file_with_the_right_name_is_not_taken(dl, mark):
    dl.land("Budget.docx", mark=[mark])
    assert dl.wait("Budget") == ([] if "mail" in mark else ["Budget.docx"])


LONG = "Minutes of the yearly meeting of all the members " * 5  # over 200 characters


@pytest.mark.parametrize("title, name, fits", [
    ("Café résumé", unicodedata.normalize("NFC", "Café résumé.docx"), True),
    ("Café résumé", unicodedata.normalize("NFD", "Café résumé.docx"), True),
    (unicodedata.normalize("NFD", "Café résumé"), unicodedata.normalize("NFC", "Café résumé.docx"), True),
    ("Café", "Cafe.docx", False),
    ("पुस्तक", "पुस्तक.docx", True),  # a script without case, whose vowel signs count
    ("में", "मे.docx", False),
    ("Plan A/B", "Plan A_B.docx", True),
    ("Plan: \"A\"?", "Plan_ _A__.docx", True),
    ("BUDGET", "budget.docx", True),
    ("Report", "Report (1).docx", True),
    ("Report", "Report(1).docx", True),
    ("Report", "Report-1.docx", True),
    ("Report (2)", "Report.docx", True),
    ("Report (2)", "Report (2) (1).docx", True),
    ("Report-1", "Report-1.docx", True),
    ("Report-1", "Report-2.docx", False),
    ("Report-1", "Report-1 (1).docx", True),
    ("Report-1", "Report.docx", False),
    ("Report (1)", "Report.docx", True),  # Google Drive's own number for a second file of this name
    ("Invoice (3)", "Invoice (3).docx", True),
    ("Invoice (3)", "Invoice (5).docx", False),
    ("Invoice (3)", "Invoice-5.docx", False),
    ("Invoice (3)", "Invoice (3) (5).docx", True),
    ("Invoice 3", "Invoice (3).docx", False),
    ("Invoice 3", "Invoice 3 (1).docx", True),
    ("Version 1.2", "Version 12.docx", False),
    ("Version 1.2", "Version 12 (1).docx", False),
    ("Version 1.2", "Version 1.2 (1).docx", True),
    ("Version 1.2 (3)", "Version 12.docx", False),
    ("Minutes 2024", "Minutes 2024-11.docx", False),
    ("Minutes 2024-11", "Minutes 2024.docx", False),
    ("Ready in 2024?", "Ready in 2024_.docx", True),
    ("Ready in 2024?", "Ready in 2024_ (1).docx", True),
    ("Report 2024", "Report 2025.docx", False),
    ("Report (2024)", "Report.docx", False),
    ("Report.docx", "Report.docx", True),
    ("Report.docx", "Report.docx.docx", True),
    ("Report.docx (1)", "Report.docx", True),
    ("Report v1.2", "Report v1.2.docx", True),
    ("Report", "Reports.docx", False),
    ("Report", "My Report.docx", False),
    (LONG[:200], LONG[:120] + ".docx", True),
    (LONG[:200], LONG[:120] + " (1).docx", True),
    (LONG[:200], "Minutes of the yearly meeting.docx", False),  # the beginning, but too short to be sure
    (LONG[:200], "x" + LONG[:120] + ".docx", False),
    ("★ ❤️ !!", "★ ❤️ !!.docx", False),  # nothing to compare
    ("Report", "___.docx", False),
])
def test_names_that_fit_a_title(title, name, fits):
    assert browser.fits(name, title) is fits


def test_a_title_of_symbols_takes_a_single_new_file(dl):
    dl.land("_ _.docx")
    d = browser.wait_for_download(dl.path, dl.before, {".docx"}, timeout=5, gid="ours1aaaaaaa", title="★ ❤️")
    assert d.path.name == "_ _.docx" and d.guessed


def test_a_title_of_symbols_takes_none_of_two(dl):
    dl.land("_ _.docx")
    dl.land("Letter.docx")
    assert sorted(dl.wait("★ ❤️")) == ["Letter.docx", "_ _.docx"]


def test_a_title_that_timed_out_is_never_taken_by_name(dl):
    dl.land("Report.docx")
    late = ["Report"]
    assert dl.wait("Report", late=late) == ["Report.docx"]
    assert dl.wait("Report (1)", late=late) == ["Report.docx"]
    assert dl.wait("Report", late=["Report (3)"]) == ["Report.docx"]
    assert dl.wait("★ ❤️", late=late) == ["Report.docx"]
    assert dl.wait("Report") == "Report.docx"  # nothing was late: it's taken
    dl.marks["Report.docx"] = [google_address("ours1aaaaaaa")]
    assert dl.wait("Report", late=late) == "Report.docx"


def test_a_second_title_of_symbols_after_a_late_one_takes_nothing(dl):
    dl.land("_ _.docx")
    assert dl.wait("★ ❤️", late=["☆☆"]) == ["_ _.docx"]


@pytest.mark.parametrize("count, named", [
    (1, "a.docx"), (2, "a.docx, b.docx"), (3, "a.docx, b.docx, c.docx"),
    (4, "a.docx, b.docx, c.docx and 1 more"), (5, "a.docx, b.docx, c.docx and 2 more")])
def test_the_note_names_three_files_and_counts_the_rest(tmp_path, count, named):
    note = browser.unfit_note(tmp_path, [f"{c}.docx" for c in "abcde"[:count]])
    assert note == f"Something arrived, but gdocout can't tell whether it's this document. It's still in {tmp_path}: {named}."


def refused(tmp_path, titles):
    """A Drive with one unshared Doc per title; gives the source, and its IDs in order."""
    src = tmp_path / "Drive"
    ids = [f"private{i:02d}aaaaaa" for i in range(len(titles))]
    for gid, title in zip(ids, titles):
        stub_with_account(src / f"{title}.gdoc", gid)
    (tmp_path / "Downloads").mkdir()
    return src, ids


def test_renamed_documents_do_not_get_each_others_files(tmp_path, fake_google, clock, marks):
    """Six Docs, the first three renamed in Google since the shortcuts were made; the browser leaves no marks."""
    src, ids = refused(tmp_path, [f"Doc {i}" for i in range(6)])
    dl, dest, said = tmp_path / "Downloads", tmp_path / "Copy", []
    fb = FakeBrowser(dl, clock, {g: f"New {i}" if i < 3 else f"Doc {i}" for i, g in enumerate(ids)})
    o = opts(src, dest, fake_google, fb, dl)
    o.say = said.append
    res = run.copy_library(o)
    assert res.summary["counts"] == {"not_shared": 3, "converted": 3}
    for i in (3, 4, 5):
        assert text_of(dest / f"Doc {i}.docx") == "signed in " + ids[i]
    assert sorted(p.name for p in dl.iterdir()) == ["New 0.docx", "New 1.docx", "New 2.docx"]
    note = entries(dest)["Doc 0.gdoc"]["note"]
    assert note.endswith(f" Something arrived, but gdocout can't tell whether it's this document. It's still in {dl}: New 0.docx.")
    assert "couldn't download it" not in note and not any("Stopped" in m for m in said)
    for p in dl.iterdir():
        p.unlink()  # a second run says it once, not twice
    run.copy_library(o)
    assert entries(dest)["Doc 0.gdoc"]["note"].count("Something arrived") == 1


def test_two_documents_with_one_title_and_the_first_one_late(tmp_path, fake_google, clock, marks):
    src, ids = refused(tmp_path, ["A/Report", "B/Report"])
    dl, dest = tmp_path / "Downloads", tmp_path / "Copy"
    late, fast = FakeBrowser(dl, clock, {ids[0]: "Report"}, wait=70), FakeBrowser(dl, clock, {})
    run.copy_library(opts(src, dest, fake_google, lambda url, bg: (late if ids[0] in url else fast)(url, bg), dl))
    assert not (dest / "A/Report.docx").exists() and not (dest / "B/Report.docx").exists()
    assert "Something arrived" in entries(dest)["B/Report.gdoc"]["note"]
    assert text_of(dl / "Report.docx") == "signed in " + ids[0]


def test_ten_unfit_arrivals_in_a_row_end_the_route(tmp_path, fake_google, clock, marks):
    src, ids = refused(tmp_path, [f"Doc {i:02d}" for i in range(13)])
    dl, said = tmp_path / "Downloads", []
    fb = FakeBrowser(dl, clock, {g: f"New {i}" if i != 1 else "Doc 01" for i, g in enumerate(ids)})
    o = opts(src, tmp_path / "Copy", fake_google, fb, dl)
    o.say = said.append
    res = run.copy_library(o)
    assert res.summary["counts"] == {"not_shared": 12, "converted": 1}
    assert len(fb.urls) == 12  # one unfit, one that fits, ten unfit in a row; the 13th isn't tried
    assert ("Stopped using your web browser: the last 10 downloads arrived, but gdocout can't tell which document each one is. "
            f"They're still in {dl}.") in said


def test_a_symbols_title_names_the_file_it_took(tmp_path, fake_google, clock, marks):
    src, ids = refused(tmp_path, ["★ ❤️"])
    dl, dest = tmp_path / "Downloads", tmp_path / "Copy"
    run.copy_library(opts(src, dest, fake_google, FakeBrowser(dl, clock, {ids[0]: "_ _"}), dl))
    assert entries(dest)["★ ❤️.gdoc"]["status"] == "converted" and "_ _.docx" in entries(dest)["★ ❤️.gdoc"]["note"]


def text_of(path):
    """The one paragraph make_docx put in (whole files differ by the time inside the zip)."""
    return re.search(r"<w:t>(.*?)</w:t>", zipfile.ZipFile(path).read("word/document.xml").decode()).group(1)


def entries(dest):
    rows = [json.loads(line) for line in (dest / ".gdocout/files.jsonl").read_text(encoding="utf-8").splitlines()]
    return {r["rel"]: r for r in rows}


def write_mark(path, address):
    """The mark a real browser leaves, on the systems that have one."""
    if sys.platform == "darwin":
        blob = plistlib.dumps([address, "https://docs.google.com/"], fmt=plistlib.FMT_BINARY).hex()
        subprocess.run(["/usr/bin/xattr", "-wx", "com.apple.metadata:kMDItemWhereFroms", blob, str(path)], check=True)
    elif os.name == "nt":
        with open(f"{path}:Zone.Identifier", "w", encoding="utf-8") as f:
            f.write(f"[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl=https://docs.google.com/\r\nHostUrl={address}\r\n")


def test_nothing_of_the_address_is_kept_anywhere(tmp_path, fake_google, clock, capfd):
    """Google's address holds an access token. Real marks here, not the fixture's."""
    src, ids = refused(tmp_path, ["Mine", "Other", "Broken"])
    dl, dest, said = tmp_path / "Downloads", tmp_path / "Copy", []

    def opener(url, background):
        gid = url.split("/d/")[1].split("/")[0]
        i = ids.index(gid)
        path = dl / ["New title.docx", "Unknown.docx", "Broken.docx"][i]
        path.write_bytes(b"not a Word file" if i == 2 else make_docx("signed in"))
        write_mark(path, google_address(["", ids[0], ids[2]][i] or gid))

    o = opts(src, dest, fake_google, opener, dl)
    o.say = said.append
    run.copy_library(o)
    marked = sys.platform == "darwin" or os.name == "nt"
    assert (dest / "Mine.docx").exists() == marked  # taken for its mark alone, where there is one
    assert "Something arrived" in entries(dest)["Other.gdoc"]["note"]
    traces = (ADDRESS_KEY, "googleusercontent", "docstext", "hash1")
    everything = "\n".join(said) + "".join(capfd.readouterr())
    for p in dest.rglob("*"):
        everything += p.name
        if p.is_file():
            everything += p.read_bytes().decode("latin-1")
            assert browser._mark(p) == [], p.name
    assert not [t for t in traces if t in everything]


@pytest.mark.skipif(sys.platform != "darwin" and os.name != "nt", reason="browsers leave no mark on this system")
def test_a_real_mark_is_read(tmp_path):
    p = tmp_path / "a file.docx"
    p.write_bytes(b"x")
    assert browser._mark(p) == []
    write_mark(p, google_address("ours1aaaaaaa"))
    assert google_address("ours1aaaaaaa") in browser._mark(p)


@pytest.mark.skipif(sys.platform != "darwin", reason="writes a Mac's attribute")
def test_a_broken_mark_counts_as_none(tmp_path):
    p = tmp_path / "a.docx"
    p.write_bytes(b"x")
    subprocess.run(["/usr/bin/xattr", "-w", "com.apple.metadata:kMDItemWhereFroms", "not a list", str(p)], check=True)
    assert browser._mark(p) == []


@pytest.mark.parametrize("encoding", ["cp1252", "utf-8", "utf-8-sig", "utf-16", "utf-16-le"])
def test_a_windows_mark_in_any_encoding(encoding):
    text = "[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl=https://example.com/caf\u00e9\r\nHostUrl=https://docs.google.com/a?b=c\r\n"
    found = browser._zone_addresses(text.encode(encoding))
    assert found == ["https://docs.google.com/a?b=c", "https://example.com/caf\u00e9"]  # the download's own address first


def test_unknown_browser_is_refused():
    with pytest.raises(browser.BrowserError, match="unknown browser"):
        browser.open_url("https://x", "netscape")


def test_placeholders_are_fetched_then_copied(tmp_path, fake_google, monkeypatch):
    src, dest = tmp_path / "Drive", tmp_path / "Copy"
    src.mkdir()
    (src / "far.pdf").write_bytes(b"P" * 777)  # 777 bytes = a placeholder, for this test
    stub(src / "Doc.gdoc", "okdoc1aaaaaa")
    marked = {str(src / "far.pdf")}
    real_lstat = os.lstat

    def is_ph(st):
        return st.st_size == 777 and bool(marked)

    monkeypatch.setattr(inventory, "is_placeholder", is_ph)
    monkeypatch.setattr(placeholders, "fetch_one", lambda path, size: (marked.discard(str(path)) or True, ""))
    o = run.Options(source=src, dest=dest, http=fetch.Http(timeout=10, rewrite=fake_google.rewrite), pacer=fast_pacer(),
                    retry_wait=0, say=lambda m: None)
    assert run.copy_library(o).summary["counts"]["not_on_disk"] == 1
    marked.add(str(src / "far.pdf"))
    o.fetch_placeholders = True
    res = run.copy_library(o)
    assert res.summary["counts"] == {"converted": 1, "copied": 1}
    assert (dest / "far.pdf").read_bytes() == b"P" * 777
    del real_lstat


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_read_that_never_returns_is_killed(tmp_path, monkeypatch):
    pipe = tmp_path / "stuck"
    os.mkfifo(pipe)  # opening it for reading blocks forever, like a placeholder nobody delivers
    monkeypatch.setattr(placeholders, "time_limit", lambda size: 1.0)
    t = time.monotonic()
    ok, why = placeholders.fetch_one(pipe, 0)
    assert not ok and "didn't deliver it" in why and time.monotonic() - t < 10


def test_a_drive_that_delivers_nothing_is_not_asked_a_thousand_times():
    asked = []
    out = placeholders.fetch_all([(n, 0) for n in range(1000)], fetch=lambda path, size: (asked.append(path) or False, "no"))
    assert len(out) == 1000 and not any(ok for ok, _ in out)
    enough = placeholders.GIVE_UP + placeholders.OTHERS
    assert enough <= len(asked) <= enough + 3 and enough < 20  # three may have started already
    assert out[100][1] == placeholders.NOT_ASKED


def test_a_drive_that_stops_is_not_asked_a_thousand_times_either():
    """After a stretch in which one in ten came, a long row of failures says little; but there's an end to it."""
    asked = []
    placeholders.fetch_all([(n, 0) for n in range(1000)], fetch=lambda path, size: (asked.append(path) or len(asked) < 100 and path % 10 == 0, "no"))
    assert 100 < len(asked) <= 110 + placeholders.GIVE_UP + 3 + placeholders.MOST


def test_good_files_among_many_that_cannot_come_are_seldom_given_up():
    lost = 0
    for case in range(300):
        r = random.Random(case)
        good = {n for n in range(200) if r.random() < 0.2}
        out = placeholders.fetch_all([(n, 0) for n in range(200)], workers=1, fetch=lambda path, size: (path in good, "no"))
        lost += any(not out[n][0] for n in good)
    assert lost < 40  # 265 with 0.1.5


@pytest.mark.parametrize("bad", [range(8), range(50, 90), range(92, 100), range(0, 100, 2)], ids=["first", "middle", "last", "every other"])
@pytest.mark.parametrize("workers", [1, 4])
def test_only_the_files_that_cannot_come_are_missing(bad, workers):
    out = placeholders.fetch_all([(n, 0) for n in range(100)], workers=workers, fetch=lambda path, size: (path not in bad, "no"))
    assert [n for n, (ok, _) in enumerate(out) if not ok] == list(bad)


def test_single_misses_do_not_end_the_asking():
    asked = []
    out = placeholders.fetch_all([(n, 0) for n in range(100)], workers=1,
                                 fetch=lambda path, size: (asked.append(path) or path % placeholders.GIVE_UP == 0, ""))
    assert len(asked) == 100 and sum(ok for ok, _ in out) == 100 // placeholders.GIVE_UP


@pytest.mark.parametrize("error, says", [
    ("ETIMEDOUT, 'Operation timed out'", "Google Drive didn't deliver it. Is Drive running and signed in?"),
    ("EACCES, 'Permission denied'", f"reading it failed: PermissionError: [Errno {errno.EACCES}] Permission denied"),
], ids=["drive-is-not-running", "other"])
def test_a_read_that_fails(tmp_path, monkeypatch, error, says):
    monkeypatch.setattr(placeholders, "READ_ALL", f"import errno\nraise OSError(errno.{error})\n")
    assert placeholders.fetch_one(tmp_path / "far.pdf", 0) == (False, says)


def test_time_limits_grow_with_size():
    assert placeholders.time_limit(0) == 60 and placeholders.time_limit(10**12) == 3600
