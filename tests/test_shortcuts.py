"""Shortcuts in a folder shared by link: what they lead to comes along, each folder once, and what can't be had is named."""

import json
import threading

import pytest
from conftest import folder_page, item
from test_run import fast_pacer
from test_shared import LINK, ROOT, options, rels

from gdocout import cli, run, shared

DOC, FILE = "https://docs.google.com/document/d/{}/edit?usp=drive_open", "https://drive.google.com/file/d/{}/view?usp=drive_open"
FOLDER = "https://drive.google.com/drive/folders/{}"


@pytest.fixture
def club(fake_google):
    """A folder with shortcuts of every kind."""
    f = fake_google
    f.folders[ROOT] = ("Club", [
        item("document", "okdoc1aaaaaa", "Minutes"), item("folder", "older1aaaaaa", "Older"),
        item("shortcut", "short1aaaaaa", "Rules"), item("shortcut", "short2aaaaaa", "Leaflet"), item("shortcut", "short3aaaaaa", "Photo.jpg"),
        item("shortcut", "short4aaaaaa", "Closed"), item("shortcut", "short5aaaaaa", "Deleted"), item("shortcut", "short6aaaaaa", "Web page"),
        item("folder", "short7aaaaaa", "Partners", target="partners1aaa")])
    f.folders["older1aaaaaa"] = ("Older", [item("document", "okdoc2aaaaaa", "Notes")])
    f.folders["partners1aaa"] = ("Partner clubs", [item("document", "okdoc3aaaaaa", "Contract"), item("folder", "inner1aaaaaa", "Inner")])
    f.folders["inner1aaaaaa"] = ("Inner", [item("application/pdf", "pdf2aaaaaaaa", "Map.pdf")])
    f.files.update({"pdf1aaaaaaaa": ("Leaflet 2026.pdf", b"%PDF-1.7 leaflet"), "pdf2aaaaaaaa": ("Map.pdf", b"%PDF-1.7 map"), "photo1aaaaaa": ("IMG_1.jpg", b"\xff\xd8photo")})
    f.targets.update({
        "short1aaaaaa": (DOC.format("okdoc4aaaaaa"), "House rules"), "short2aaaaaa": (FILE.format("pdf1aaaaaaaa"), "Leaflet & more.pdf"),
        "short3aaaaaa": (FILE.format("photo1aaaaaa"), "IMG_1.jpg"), "short4aaaaaa": ("https://accounts.google.com/v3/signin/identifier", "Sign in"),
        "short6aaaaaa": ("https://sites.google.com/view/club", "Site")})
    return f


def asked(fake, what="/drive/open"):
    return [h for h in fake.hits if h.startswith(what)]


def test_what_shortcuts_lead_to_comes_along(club, http, tmp_path):
    dest = tmp_path / "Copy"
    s = run.copy_library(options(http, dest)).summary
    assert s["counts"] == {"converted": 4, "copied": 3, "link": 3}
    assert {"Minutes.docx", "Rules.docx", "Leaflet.pdf", "Photo.jpg", "Partners", "Older"} <= {p.name for p in dest.iterdir()}
    assert (dest / "Leaflet.pdf").read_bytes() == b"%PDF-1.7 leaflet" and (dest / "Partners/Inner/Map.pdf").read_bytes() == b"%PDF-1.7 map"
    assert (dest / "Partners/Contract.docx").exists()


def test_one_that_cannot_be_followed_says_why(club, http):
    notes = {e.rel: (e.status, e.note) for e in shared.look(http, (ROOT, "")).inventory.entries}
    for name, why in (("Closed", "isn't shared with 'anyone with the link'"), ("Deleted", "was deleted"), ("Web page", "something gdocout can't save")):
        assert notes[name][0] == "link" and why in notes[name][1], notes[name]


def test_a_linked_folder_that_is_private_is_named(club, http):
    club.folders[ROOT][1].append(item("folder", "short8aaaaaa", "Board", target="private1aaaa"))
    found = shared.look(http, (ROOT, ""))
    [e] = [e for e in found.inventory.entries if e.rel == "Board"]
    assert e.status == "link" and "can't be opened (it isn't shared" in e.note
    assert "Board" not in found.inventory.dirs and "private1aaaa" not in found.folders


def test_a_folder_that_is_there_anyway_keeps_its_place(club, http):
    """The shortcut comes first in the alphabet, and the real folder lies deeper."""
    club.folders[ROOT][1].insert(0, item("folder", "short8aaaaaa", "A shortcut", target="deep1aaaaaaa"))
    club.folders["older1aaaaaa"][1].append(item("folder", "deep1aaaaaaa", "Deep"))
    club.folders["deep1aaaaaaa"] = ("Deep", [item("document", "okdoc5aaaaaa", "Letter")])
    found = shared.look(http, (ROOT, ""))
    assert "Older/Deep/Letter.gdoc" in rels(found) and "A shortcut/Letter.gdoc" not in rels(found)
    assert next(e for e in found.inventory.entries if e.rel == "A shortcut").note == "the same folder as Older/Deep, where its files are; not copied twice"


def test_circles_end(club, http):
    club.folders["partners1aaa"][1].extend([
        item("folder", "short8aaaaaa", "Back", target=ROOT), item("folder", "short9aaaaaa", "Itself", target="partners1aaa"),
        item("folder", "shortaaaaaaa", "Third", target="third1aaaaaa")])
    club.folders["third1aaaaaa"] = ("Third", [item("folder", "shortbaaaaaa", "Partners again", target="partners1aaa")])
    found = shared.look(http, (ROOT, ""))
    pages = asked(club, "/drive/embeddedfolderview")
    assert len(pages) == len(set(pages)) == 5
    notes = {e.rel: e.note for e in found.inventory.entries}
    assert notes["Partners/Back"].startswith("the same folder as the one being copied")
    assert notes["Partners/Itself"].startswith("the same folder as Partners,") and notes["Partners/Third/Partners again"].startswith("the same folder as Partners,")


def test_two_shortcuts_to_one_folder_copy_it_once(club, http):
    club.folders[ROOT][1].append(item("folder", "short8aaaaaa", "Partners too", target="partners1aaa"))
    found = shared.look(http, (ROOT, ""))
    assert [r for r in rels(found) if r.startswith("Partners")] == ["Partners too", "Partners/Contract.gdoc", "Partners/Inner/Map.pdf"]


def test_a_shortcut_google_does_not_mark_as_a_folder(club, http):
    club.targets["short1aaaaaa"] = (FOLDER.format("partners2aaa"), "Other partners")
    club.folders["partners2aaa"] = ("Other partners", [item("document", "okdoc6aaaaaa", "Plan")])
    assert "Rules/Plan.gdoc" in rels(shared.look(http, (ROOT, "")))


def test_a_marked_one_that_links_to_its_target_is_just_taken(club, http):
    club.folders[ROOT] = ("Club", [item("document", "okdoc1aaaaaa", "Minutes", target="okdoc1aaaaaa"),
                                   item("shortcut", "short1aaaaaa", "Map.pdf", target="pdf2aaaaaaaa")])
    found = shared.look(http, (ROOT, ""))
    assert [(e.rel, e.kind, e.gid) for e in found.inventory.entries] == [("Map.pdf", "file", "pdf2aaaaaaaa"), ("Minutes.gdoc", "document", "okdoc1aaaaaa")]
    assert not asked(club)


def test_a_resource_key_goes_along_and_comes_back(club, http):
    club.folders[ROOT] = ("Club", [item("shortcut", "short2aaaaaa", "Leaflet.pdf", key="0-in")])
    club.targets["short2aaaaaa"] = (FILE.format("pdf1aaaaaaaa") + "&resourcekey=0-out", "Leaflet.pdf")
    [e] = shared.look(http, (ROOT, "")).inventory.entries
    assert "resourcekey=0-in" in asked(club)[0] and (e.gid, e.key) == ("pdf1aaaaaaaa", "0-out")


def test_no_shortcuts_only_lists_them_and_asks_nothing(club, http, tmp_path):
    s = run.copy_library(options(http, tmp_path / "Copy", follow=False)).summary
    assert s["counts"] == {"converted": 2, "link": 7} and not asked(club)
    assert not any("partners1aaa" in h for h in club.hits) and not (tmp_path / "Copy/Partners").exists()


def test_a_second_run_knows_where_they_lead(club, http, tmp_path):
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest))
    club.hits.clear()
    s = run.copy_library(options(http, dest)).summary
    assert s["counts"] == {"converted": 4, "copied": 3, "link": 3}
    assert sorted(h[-12:] for h in asked(club)) == ["short4aaaaaa", "short5aaaaaa", "short6aaaaaa"]  # those it couldn't follow
    assert not asked(club, "/usercontent") and not asked(club, "/docs")


def test_one_that_opens_later_is_copied_then(club, http, tmp_path):
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest))
    club.targets["short4aaaaaa"] = (DOC.format("okdoc7aaaaaa"), "Closed")
    assert run.copy_library(options(http, dest)).summary["counts"] == {"converted": 5, "copied": 3, "link": 2}
    assert (dest / "Closed.docx").exists()


def test_leaving_them_out_later_keeps_what_is_there(club, http, tmp_path):
    dest = tmp_path / "Copy"
    run.copy_library(options(http, dest))
    (dest / "Rules.docx").write_bytes(b"edited")
    run.copy_library(options(http, dest, follow=False))
    assert (dest / "Rules.docx").read_bytes() == b"edited" and (dest / "Partners/Contract.docx").exists()
    club.hits.clear()
    s = run.copy_library(options(http, dest)).summary
    assert s["counts"] == {"converted": 4, "copied": 3, "link": 3} and (dest / "Rules.docx").read_bytes() == b"edited"
    assert sorted(p.name for p in dest.glob("Rules*")) == ["Rules.docx"] and not asked(club, "/docs")


def test_when_google_asks_to_slow_down_nothing_is_guessed(club, http, tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "WAITS", ())
    real = club.drive
    monkeypatch.setattr(club, "drive", lambda page, gid: (429, "text/html", b"slow") if page == "open" else real(page, gid))
    with pytest.raises(run.RunError, match="slow down") as err:
        run.copy_library(options(http, tmp_path / "Copy"))
    assert err.value.code == run.EXIT_THROTTLED


def test_stopping_between_two_shortcuts(club, http, tmp_path):
    stop, real = threading.Event(), club.drive

    def drive(page, gid):
        if page == "open":
            stop.set()
        return real(page, gid)
    club.drive = drive
    with pytest.raises(run.RunError, match="Stopped before"):
        run.copy_library(options(http, tmp_path / "Copy", cancel=stop))
    assert len(asked(club)) == 1


# -- a list instead of a download ------------------------------------------
@pytest.fixture
def scan(http, monkeypatch, capsys):
    monkeypatch.setattr(run.fetch, "Http", lambda **kw: http)

    def go(*args):
        assert cli.main(["scan", LINK, *args]) == 0
        return capsys.readouterr()
    return go


def test_a_list_of_the_links(club, scan):
    out, err = scan("--list")
    lines = dict(reversed(line.split("\t")) for line in out.splitlines())
    assert len(lines) == 7 and lines["Minutes.gdoc"] == "https://docs.google.com/document/d/okdoc1aaaaaa/edit"
    assert lines["Leaflet.pdf"] == "https://drive.google.com/file/d/pdf1aaaaaaaa/view" and lines["Partners/Contract.gdoc"].endswith("okdoc3aaaaaa/edit")
    assert "Not in this list: 3 shortcuts, not followed" in err and not asked(club, "/usercontent") and not asked(club, "/docs")


def test_choices_hold_for_the_list(club, scan):
    out, err = scan("--list", "--only", "pdf", "--no-shortcuts")
    assert out == "" and "left out by your choice" in err


def test_the_whole_list_as_json(club, scan):
    got = {f["path"]: f for f in json.loads(scan("--list", "--json").out)["list"]}
    assert len(got) == 10 and got["Closed"]["status"] == "link" and "isn't shared" in got["Closed"]["note"] and got["Closed"]["link"] == ""
    assert got["Photo.jpg"] == {"path": "Photo.jpg", "link": "https://drive.google.com/file/d/photo1aaaaaa/view", "type": "file", "status": "pending", "note": ""}
    assert "list" not in json.loads(scan("--json").out)


def test_a_name_with_a_line_break_stays_on_its_line():
    assert cli._one_line("a\tb\nc") == "a?b?c"


def test_a_folder_on_this_computer_has_files_without_a_link(tmp_path, capsys):
    (tmp_path / "Report.gdoc").write_text(json.dumps({"doc_id": "okdoc1aaaaaa"}), encoding="utf-8")
    (tmp_path / "photo.jpg").write_bytes(b"x")
    assert cli.main(["scan", str(tmp_path), "--list"]) == 0
    assert capsys.readouterr().out.splitlines() == ["https://docs.google.com/document/d/okdoc1aaaaaa/edit\tReport.gdoc", "-\tphoto.jpg"]


def test_a_page_with_only_shortcuts_reads(fake_google):
    assert len(shared.read(folder_page("X", [item("shortcut", "short1aaaaaa", "One")]).decode())[1]) == 1


def test_the_window_can_leave_them_out(club, http, monkeypatch, tmp_path):
    from gdocout import gui
    monkeypatch.setattr(run.fetch, "Http", lambda **kw: http)
    monkeypatch.setattr(run, "Pacer", lambda **kw: fast_pacer())
    form = {"source": LINK, "dest": str(tmp_path / "Copy")}
    assert gui.scan_form(form)["to_export"] == 4 and gui.scan_form({**form, "shortcuts": False})["to_export"] == 2
