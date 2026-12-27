"""The link command: a list of links, a name of one's own, and what happens to a file that's there already."""

import io
import json

import pytest
from conftest import item
from test_run import fast_pacer
from test_shared import LINK, ROOT

from gdocout import browser, cli, run

DOC, FILE = "https://docs.google.com/document/d/{}/edit", "https://drive.google.com/file/d/{}/view"


@pytest.fixture
def link(tmp_path, fake_google, http, monkeypatch, capsys):
    f = fake_google
    f.files.update({"pdf1aaaaaaaa": ("Plan.pdf", b"%PDF-1.7 one"), "pdf2aaaaaaaa": ("Plan.pdf", b"%PDF-1.7 two"), "plain1aaaaaa": ("README", b"text")})
    f.folders[ROOT] = ("Club", [item("application/pdf", "pdf1aaaaaaaa", "Plan.pdf")])
    monkeypatch.setattr(cli.fetch, "Http", lambda **kw: http)
    monkeypatch.setattr(cli, "_pause", lambda s: None)
    monkeypatch.setattr(run, "Pacer", lambda **kw: fast_pacer())

    def go(*args, code=0):
        got = cli.main(["link", *args, "--dest", str(tmp_path / "Saved"), "--json"])
        go.said = capsys.readouterr()
        assert got == code, go.said
        return json.loads(go.said.out)["results"] if go.said.out else []
    go.dest = tmp_path / "Saved"
    go.dest.mkdir()
    go.there = lambda: {p.name: p.read_bytes() for p in go.dest.iterdir() if p.is_file()}
    return go


# -- when it's there already -----------------------------------------------
def test_as_before_nothing_is_touched_and_the_new_one_gets_a_number(link):
    (link.dest / "Plan.pdf").write_bytes(b"mine")
    link(FILE.format("pdf1aaaaaaaa"))
    assert link.there() == {"Plan.pdf": b"mine", "Plan (2).pdf": b"%PDF-1.7 one"}


def test_skip_leaves_it_and_downloads_nothing(link, fake_google):
    (link.dest / "Plan.pdf").write_bytes(b"mine")
    [r] = link(FILE.format("pdf1aaaaaaaa"), "--if-exists", "skip")
    assert (r["status"], r["note"], r["file"]) == ("skipped", "it was there already", str(link.dest / "Plan.pdf"))
    assert link.there() == {"Plan.pdf": b"mine"}


def test_replace_replaces(link):
    (link.dest / "Plan.pdf").write_bytes(b"mine")
    link(FILE.format("pdf1aaaaaaaa"), "--if-exists", "replace")
    assert link.there() == {"Plan.pdf": b"%PDF-1.7 one"}


def test_replace_keeps_the_old_one_when_the_download_fails(link, fake_google):
    (link.dest / "Plan.pdf").write_bytes(b"mine")
    fake_google.cut["pdf1aaaaaaaa"] = [3, 3, 3]
    link(FILE.format("pdf1aaaaaaaa"), "--if-exists", "replace", code=1)
    assert link.there() == {"Plan.pdf": b"mine"}


@pytest.mark.parametrize("how", ["skip", "replace"])
def test_two_files_of_one_name_both_arrive_whatever_the_choice(link, how):
    both = [FILE.format("pdf1aaaaaaaa"), FILE.format("pdf2aaaaaaaa")]
    want = {"Plan.pdf": b"%PDF-1.7 one", "Plan (2).pdf": b"%PDF-1.7 two"}
    link(*both, "--if-exists", how)
    assert link.there() == want
    got = link(*both, "--if-exists", how)  # and again, with both there
    assert link.there() == want and [r["status"] for r in got] == [{"skip": "skipped", "replace": "copied"}[how]] * 2


@pytest.mark.parametrize("how, want", [("skip", {"skipped"}), ("replace", {"converted"}), ("rename", {"converted"})])
def test_google_files_and_their_formats(link, how, want):
    link(DOC.format("okdoc1aaaaaa"))
    [name] = link.there()
    (link.dest / name).write_bytes(b"mine")
    got = link(DOC.format("okdoc1aaaaaa"), "--if-exists", how)
    assert {r["status"] for r in got} == want and len(link.there()) == (2 if how == "rename" else 1)
    assert (link.there()[name] == b"mine") == (how != "replace")


def test_a_skipped_file_is_said_in_words(link, tmp_path, capsys):
    (link.dest / "Plan.pdf").write_bytes(b"mine")
    assert cli.main(["link", FILE.format("pdf1aaaaaaaa"), "--dest", str(link.dest), "--if-exists", "skip"]) == 0
    assert capsys.readouterr().out.startswith("Left alone: ")


def test_a_folder_always_goes_on_in_its_own(link):
    link(LINK, "--if-exists", "skip")
    link(LINK, "--if-exists", "replace")
    assert [p.name for p in link.dest.iterdir()] == ["Club"]


@pytest.mark.parametrize("how", ["skip", "replace", "rename"])
def test_what_comes_through_the_browser_follows_it_too(link, tmp_path, monkeypatch, how):
    from conftest import make_docx
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    monkeypatch.setattr(browser, "open_url", lambda url, name, background=False: (downloads / "Secret.docx").write_bytes(make_docx()))
    (link.dest / "Secret.docx").write_bytes(b"mine")
    [r] = link(DOC.format("private1aaaa"), "--browser", "chrome", "--downloads", str(downloads), "--if-exists", how)
    assert r["status"] == ("skipped" if how == "skip" else "converted") and not list(downloads.iterdir())
    assert (link.there()["Secret.docx"] == b"mine") == (how != "replace") and len(link.there()) == (2 if how == "rename" else 1)


# -- a name of one's own ---------------------------------------------------
@pytest.mark.parametrize("url, name, want", [
    (FILE.format("pdf1aaaaaaaa"), "My plan", "My plan.pdf"), (FILE.format("pdf1aaaaaaaa"), "My plan.PDF", "My plan.PDF"),
    (FILE.format("plain1aaaaaa"), "Notes", "Notes"), (FILE.format("pdf1aaaaaaaa"), "../out/side", ".._out_side.pdf"),
    (DOC.format("okdoc1aaaaaa"), "Letter v1.2", "Letter v1.2.docx")])
def test_a_name(link, url, name, want):
    link(url, "--name", name)
    assert list(link.there()) == [want]


def test_a_name_for_every_format(link):
    link(DOC.format("okdoc1aaaaaa"), "--name", "Letter", "--if-exists", "skip")
    link(DOC.format("okdoc1aaaaaa"), "--name", "Letter", "--if-exists", "skip")
    assert list(link.there()) == ["Letter.docx"]


def test_a_name_for_a_folder(link):
    link(LINK, "--name", "Our club")
    assert (link.dest / "Our club/Plan.pdf").exists()


def test_one_name_is_for_one_link(link):
    link(FILE.format("pdf1aaaaaaaa"), FILE.format("pdf2aaaaaaaa"), "--name", "x", code=2)
    assert "--name is for one link, and there are 2" in link.said.err and not link.there()


# -- a list ----------------------------------------------------------------
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_links_from_a_file(link, tmp_path, encoding):
    text = f"# my list\r\n\r\n{FILE.format('pdf1aaaaaaaa')}\tClub/\u00e9t\u00e9.pdf\r\n-\tphoto.jpg\r\n  {FILE.format('plain1aaaaaa')}  \r\n"
    (tmp_path / "list.txt").write_bytes(text.encode(encoding))
    assert len(link("--links-from", str(tmp_path / "list.txt"))) == 2 and set(link.there()) == {"Plan.pdf", "README"}


def test_links_from_a_pipe_and_from_the_command_line(link, monkeypatch):
    monkeypatch.setattr(cli.sys, "stdin", io.TextIOWrapper(io.BytesIO(FILE.format("plain1aaaaaa").encode())))
    link(FILE.format("pdf1aaaaaaaa"), "--links-from", "-")
    assert set(link.there()) == {"Plan.pdf", "README"}


@pytest.mark.parametrize("args, why", [
    ([], "which link?"), (["--links-from", "{}/empty.txt"], "the list holds no links"), (["--links-from", "{}/none.txt"], "couldn't read"),
    (["--links-from", "{}/photo.jpg"], "isn't a text file")])
def test_a_list_that_cannot_be_used(link, tmp_path, args, why):
    (tmp_path / "empty.txt").write_text("# nothing\n", encoding="utf-8")
    (tmp_path / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe0\x00")
    link(*(a.format(tmp_path) for a in args), code=2)
    assert why in link.said.err


def test_a_scan_list_can_be_downloaded_as_it_is(link, tmp_path, capsys):
    assert cli.main(["scan", LINK, "--list"]) == 0
    (tmp_path / "list.txt").write_text(capsys.readouterr().out, encoding="utf-8")
    link("--links-from", str(tmp_path / "list.txt"))
    assert link.there() == {"Plan.pdf": b"%PDF-1.7 one"}
