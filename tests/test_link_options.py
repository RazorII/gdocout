"""The link command: a list of links, a name of one's own, and what happens to a file that's there already."""

import io
import json
import os
import random

import pytest
from conftest import item
from test_run import fast_pacer
from test_shared import LINK, ROOT

from gdocout import browser, cli, run

DOC, FILE = "https://docs.google.com/document/d/{}/edit", "https://drive.google.com/file/d/{}/view"


@pytest.fixture
def link(tmp_path, fake_google, http, monkeypatch, capsys):
    f = fake_google
    f.files.update({"pdf1aaaaaaaa": ("Plan.pdf", b"%PDF-1.7 one"), "pdf2aaaaaaaa": ("Plan.pdf", b"%PDF-1.7 two"), "plain1aaaaaa": ("README", b"text"),
                    "sentence1aaa": ("Meeting 1.5 notes", b"text")})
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
    assert (r["status"], r["file"]) == ("skipped", str(link.dest / "Plan.pdf")) and "but of another size or date" in r["note"]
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


def test_a_file_whose_link_fails_keeps_its_copy(link, fake_google):
    """The next file of that name must not replace it: it may be the last copy there is."""
    both = [FILE.format("pdf1aaaaaaaa"), FILE.format("pdf2aaaaaaaa")]
    link(*both)
    before, fake_google.files["pdf1aaaaaaaa"] = link.there(), (403, "text/html", b"")
    for _ in range(2):
        link(*both, "--if-exists", "replace", code=1)
        assert link.there() == before == {"Plan.pdf": b"%PDF-1.7 one", "Plan (2).pdf": b"%PDF-1.7 two"}


def test_also_when_the_second_one_is_new(link, fake_google):
    link(FILE.format("pdf1aaaaaaaa"))
    fake_google.files["pdf1aaaaaaaa"] = (403, "text/html", b"")
    fake_google.files["pdf2aaaaaaaa"] = ("Plan.pdf", b"%PDF-1.7 number two")
    for _ in range(2):
        got = link(FILE.format("pdf1aaaaaaaa"), FILE.format("pdf2aaaaaaaa"), "--if-exists", "replace", code=1)
        assert link.there() == {"Plan.pdf": b"%PDF-1.7 one", "Plan (2).pdf": b"%PDF-1.7 number two"}
    fake_google.files["pdf2aaaaaaaa"] = ("Plan.pdf", b"%PDF-1.7 number two, edited")
    got = link(FILE.format("pdf1aaaaaaaa"), FILE.format("pdf2aaaaaaaa"), "--if-exists", "replace", code=1)
    assert got[1]["note"] == "saved beside Plan.pdf, which may be the last copy of a link here that failed"
    assert link.there() == {"Plan.pdf": b"%PDF-1.7 one", "Plan (2).pdf": b"%PDF-1.7 number two", "Plan (3).pdf": b"%PDF-1.7 number two, edited"}


@pytest.mark.parametrize("first, beside", [
    (DOC.format("private1aaaa"), True), (FILE.format("private1aaaa"), True), ("https://docs.google.com/spreadsheets/d/private1aaaa/edit", False),
    ("https://docs.google.com/forms/d/okform1aaaaa/edit", False), ("https://example.com/", False)])
def test_google_files_after_a_link_that_failed(link, first, beside):
    """Only a link that can have led to a Word file counts."""
    link(DOC.format("okdoc1aaaaaa"))
    [name] = link.there()
    (link.dest / name).write_bytes(b"older")
    for urls in ([first, DOC.format("okdoc1aaaaaa")], [DOC.format("okdoc1aaaaaa"), first]):
        (link.dest / name).write_bytes(b"older")
        link(*urls, "--if-exists", "replace", code=1)
        assert (link.there()[name] == b"older") == beside
    assert len(link.there()) == (3 if beside else 1)


def test_a_link_that_fails_counts_with_all_its_formats(link, fake_google, monkeypatch):
    """A refusal is only asked for once, so the PDF is never tried."""
    asked = []

    def export(http, entry, dest, **kw):
        asked.append(entry.gid)
        if entry.gid == "private1aaaa":
            return cli.fetch.Outcome("ok", "not_shared", note="no")
        dest.write_bytes(b"new")
        return cli.fetch.Outcome("ok", "converted", filename="Plan." + entry.fmt)
    monkeypatch.setattr(cli.fetch, "export", export)
    for name in ("Plan.docx", "Plan.pdf"):
        (link.dest / name).write_bytes(b"the last copy")
    link(DOC.format("private1aaaa"), DOC.format("okdoc1aaaaaa"), "--format", "docx,pdf", "--if-exists", "replace", code=1)
    assert asked.count("private1aaaa") == 1 and link.there()["Plan.docx"] == link.there()["Plan.pdf"] == b"the last copy" and len(link.there()) == 4


def test_a_failed_format_does_not_hold_up_the_others_of_its_own_link(link, monkeypatch):
    def export(http, entry, dest, **kw):
        if entry.fmt == "pdf":
            return cli.fetch.Outcome("ok", "failed", note="no")
        dest.write_bytes(b"new")
        return cli.fetch.Outcome("ok", "converted", filename="Plan." + entry.fmt)
    monkeypatch.setattr(cli.fetch, "export", export)
    (link.dest / "Plan.docx").write_bytes(b"older")
    link(DOC.format("okdoc1aaaaaa"), "--format", "docx,pdf", "--if-exists", "replace", code=1)
    assert link.there() == {"Plan.docx": b"new"}


def test_new_files_take_the_numbers_that_are_free(link, fake_google):
    fake_google.files["pdf2aaaaaaaa"] = ("Plan.pdf", b"%PDF-1.7 number two")
    (link.dest / "Plan.pdf").write_bytes(b"older")
    got = link(FILE.format("pdf1aaaaaaaa"), FILE.format("pdf2aaaaaaaa"), "--if-exists", "replace")
    assert link.there() == {"Plan.pdf": b"%PDF-1.7 one", "Plan (2).pdf": b"%PDF-1.7 number two"}
    assert [r["file"] for r in got] == [str(link.dest / "Plan.pdf"), str(link.dest / "Plan (2).pdf")]


def test_when_the_old_file_cannot_be_replaced_the_new_one_stays_beside_it(link, monkeypatch):
    def refuse(a, b):
        raise PermissionError(13, "Permission denied")
    (link.dest / "Plan.pdf").write_bytes(b"open in another program")
    monkeypatch.setattr(cli.os, "replace", lambda a, b: refuse(a, b) if str(b).endswith("Plan.pdf") else os.rename(a, b))
    [r] = link(FILE.format("pdf1aaaaaaaa"), "--if-exists", "replace")
    assert r["file"].endswith("Plan (2).pdf") and "couldn't replace Plan.pdf (Permission denied); saved beside it" == r["note"]
    assert link.there() == {"Plan.pdf": b"open in another program", "Plan (2).pdf": b"%PDF-1.7 one"}


def test_a_comparison_is_never_remembered(link, fake_google):
    """Two files of one size and date take turns under one name, all in one process."""
    fake_google.files["pdf2aaaaaaaa"] = ("Plan.pdf", b"%PDF-1.7 two")
    for gid in ("pdf1aaaaaaaa", "pdf1aaaaaaaa", "pdf2aaaaaaaa"):
        link(FILE.format(gid), "--if-exists", "replace")
        assert link.there() == {"Plan.pdf": fake_google.files[gid][1]}
    fake_google.files["pdf2aaaaaaaa"] = (403, "text/html", b"")
    link(FILE.format("pdf1aaaaaaaa"), FILE.format("pdf2aaaaaaaa"), "--if-exists", "replace", code=1)
    assert link.there() == {"Plan.pdf": b"%PDF-1.7 two", "Plan (2).pdf": b"%PDF-1.7 one"}


@pytest.mark.parametrize("seed", range(int(os.environ.get("GDOCOUT_HISTORIES", "8"))))
def test_replace_never_costs_a_last_copy(link, fake_google, seed):
    """Two to five links to files of one name, in any order; some fail, some files change."""
    luck, last = random.Random(seed), {}
    gids = [f"plan{i}aaaaaaa" for i in range(5)]
    for turn in range(8):
        now, before = luck.sample(gids, luck.randrange(2, 6)), set(link.there().values())
        for gid in now:
            fake_google.files[gid] = (403, "text/html", b"") if luck.random() < 0.35 else ("Plan.pdf", f"{gid} version {turn // luck.randrange(1, 4)}".encode())
        got = link(*map(FILE.format, now), "--if-exists", "replace", code=int(any(len(fake_google.files[g]) == 3 for g in now)))
        for gid, r in zip(now, got):
            if r["status"] == "copied":
                last[gid] = fake_google.files[gid][1]
                assert (link.dest / r["file"]).read_bytes() == last[gid], (turn, r)
        kept = set(link.there().values())  # a link that isn't in the command can lose its copy to one of the same name
        assert all(last[gid] in kept for gid in now if last.get(gid) in before | {fake_google.files[gid][1]}), (turn, last, kept)


def test_skip_tells_a_file_from_another_of_its_name(link, fake_google):
    """The first link failed, so the second one's file got the plain name. Later the first one works."""
    fake_google.files["pdf2aaaaaaaa"], works = ("Plan.pdf", b"%PDF-1.7 number two"), fake_google.files["pdf1aaaaaaaa"]
    both = [FILE.format("pdf1aaaaaaaa"), FILE.format("pdf2aaaaaaaa")]
    fake_google.files["pdf1aaaaaaaa"] = (403, "text/html", b"")
    link(*both, code=1)
    fake_google.files["pdf1aaaaaaaa"] = works
    first, second = link(*both, "--if-exists", "skip")
    assert "but of another size or date" in first["note"] and second["note"] == "it was there already"
    assert link.there() == {"Plan.pdf": b"%PDF-1.7 number two"}
    link(both[0])
    assert [r["note"] for r in link(*both, "--if-exists", "skip")] == ["it was there already"] * 2 and len(link.there()) == 2


def test_a_folder_of_that_name_is_not_the_file(link):
    (link.dest / "Plan.pdf").mkdir()
    assert link(FILE.format("pdf1aaaaaaaa"), "--if-exists", "skip")[0]["status"] == "copied"
    assert link(FILE.format("pdf1aaaaaaaa"), "--if-exists", "replace")[0]["file"].endswith("Plan (2).pdf") and len(link.there()) == 1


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
    monkeypatch.setattr(browser, "_mark", lambda path: [DOC.format("private1aaaa")])
    monkeypatch.setattr(browser, "open_url", lambda url, name, background=False: (downloads / "Secret.docx").write_bytes(make_docx()))
    (link.dest / "Secret.docx").write_bytes(b"mine")
    [r] = link(DOC.format("private1aaaa"), "--browser", "chrome", "--downloads", str(downloads), "--if-exists", how)
    assert r["status"] == ("skipped" if how == "skip" else "converted") and not list(downloads.iterdir())
    assert (link.there()["Secret.docx"] == b"mine") == (how != "replace") and len(link.there()) == (2 if how == "rename" else 1)


def test_skip_leaves_a_download_that_may_be_the_users_own(link, tmp_path, monkeypatch):
    from conftest import make_docx
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    monkeypatch.setattr(browser, "_mark", lambda path: [])  # as on Linux and in a private window
    monkeypatch.setattr(browser, "POLL", 0.05)
    monkeypatch.setattr(browser, "MARK_WAIT", 0.1)
    monkeypatch.setattr(browser, "open_url", lambda url, name, background=False: (downloads / "Contract.docx").write_bytes(make_docx()))
    (link.dest / "Contract.docx").write_bytes(b"mine")
    [r] = link(DOC.format("private1aaaa"), "--browser", "chrome", "--downloads", str(downloads), "--if-exists", "skip")
    assert r["status"] == "skipped" and "Contract.docx, was left in" in r["note"]
    assert [p.name for p in downloads.iterdir()] == ["Contract.docx"] and link.there() == {"Contract.docx": b"mine"}


# -- a name of one's own ---------------------------------------------------
@pytest.mark.parametrize("url, name, want", [
    (FILE.format("pdf1aaaaaaaa"), "My plan", "My plan.pdf"), (FILE.format("pdf1aaaaaaaa"), "My plan.PDF", "My plan.PDF"),
    (FILE.format("plain1aaaaaa"), "Notes", "Notes"), (FILE.format("sentence1aaa"), "Notes", "Notes"), (FILE.format("pdf1aaaaaaaa"), "../out/side", ".._out_side.pdf"),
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


def test_a_name_cannot_add_a_line(link, tmp_path):
    names = ["Plan" + chr(c) + FILE.format("pdf2aaaaaaaa") for c in (0x0B, 0x0C, 0x1C, 0x85, 0x2028, 0x2029)]
    (tmp_path / "list.txt").write_text("\n".join(f"{FILE.format('pdf1aaaaaaaa')}\t{name}" for name in names), encoding="utf-8")
    assert {r["url"] for r in link("--links-from", str(tmp_path / "list.txt"))} == {FILE.format("pdf1aaaaaaaa")}
    assert all(len(cli._one_line(name).splitlines()) == 1 for name in names)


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
