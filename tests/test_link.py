"""The link command: which file it takes from the browser, and what it does when Google says "not now"."""

import json
import os

import pytest
from conftest import make_docx

from gdocout import browser, cli, fetch, run

DOC = "https://docs.google.com/document/d/{}/edit"
ADDRESS_KEY = "only-in-the-address"


@pytest.fixture
def link(tmp_path, fake_google, monkeypatch, capsys):
    """Runs `gdocout link` against the fake Google; pauses are written down in link.pauses, not waited for."""
    real_http = fetch.Http
    monkeypatch.setattr(cli.fetch, "Http", lambda: real_http(timeout=10, rewrite=fake_google.rewrite))

    def run_link(*ids, args=(), code=None):
        got = cli.main(["link", *[DOC.format(i) for i in ids], "--dest", str(tmp_path / "Saved"), "--json", *args])
        run_link.out = capsys.readouterr().out
        results = json.loads(run_link.out)["results"]
        assert code is None or got == code
        return results

    run_link.pauses, run_link.dest = [], tmp_path / "Saved"
    monkeypatch.setattr(cli, "_pause", run_link.pauses.append)
    return run_link


@pytest.fixture
def arrivals(tmp_path, monkeypatch):
    """Files that land in the downloads folder as soon as a tab opens: arrivals[ID] = [(name, mark), ...]."""
    dl, plan, marks, now = tmp_path / "Downloads", {}, {}, [0.0]
    dl.mkdir()

    def open_url(url, name, background=False):
        for file, mark in plan.get(url.split("/d/")[1].split("/")[0], []):
            (dl / file).write_bytes(make_docx("for you"))
            marks[file] = mark

    real = browser.wait_for_download
    monkeypatch.setattr(browser, "open_url", open_url)
    monkeypatch.setattr(browser, "_mark", lambda path: marks.get(path.name, []))
    monkeypatch.setattr(browser, "wait_for_download", lambda *a, **kw: real(
        *a, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s), **kw))
    plan["args"] = ["--browser", "--downloads", str(dl)]
    plan["folder"] = dl
    return plan


def address(gid):
    return [f"https://doc-00-aa-docstext.googleusercontent.com/export/h/{gid}?format=docx&dat={ADDRESS_KEY}"]


def test_without_a_mark_the_first_new_file_is_taken_and_named(link, arrivals):
    arrivals["private1aaaa"] = [("Budget.docx", [])]
    [r] = link("private1aaaa", args=arrivals["args"], code=0)
    assert r["status"] == "converted" and r["file"].endswith("Budget.docx")
    assert "first new file" in r["note"] and "Budget.docx" in r["note"]
    assert (link.dest / "Budget.docx").exists() and not list(arrivals["folder"].iterdir())


def test_a_file_marked_as_ours_is_taken_without_a_remark(link, arrivals):
    arrivals["private1aaaa"] = [("Another.docx", []), ("Budget.docx", address("private1aaaa"))]
    [r] = link("private1aaaa", args=arrivals["args"], code=0)
    assert r["file"].endswith("Budget.docx") and "note" not in r
    assert [p.name for p in arrivals["folder"].iterdir()] == ["Another.docx"]
    assert ADDRESS_KEY not in link.out


def test_another_links_file_and_another_sites_are_not_taken(link, arrivals):
    arrivals["private1aaaa"] = [("Two.docx", address("private2aaaa")), ("Letter.docx", ["https://mail.example.com/1"])]
    r = link("private1aaaa", "private2aaaa", args=arrivals["args"], code=1)[0]
    assert r["status"] == "not_shared" and "Letter.docx" not in r["note"]
    assert "Something arrived, but gdocout can't tell whether it's this document." in r["note"] and "Two.docx" in r["note"]
    assert "couldn't download" not in r["note"]
    assert len(list(arrivals["folder"].iterdir())) == 2 and ADDRESS_KEY not in link.out


def test_a_strangers_document_and_an_attachment_are_not_the_first_new_file(link, arrivals):
    arrivals["private1aaaa"] = [("Private letter.docx", address("stranger1aaaa")),
                                ("Contract.docx", ["https://mail.google.com/mail/u/0?view=att", DOC.format("private1aaaa")])]
    [r] = link("private1aaaa", args=arrivals["args"], code=1)
    assert r["status"] == "not_shared" and "Contract.docx" not in r["note"]
    assert not list(link.dest.iterdir()) and len(list(arrivals["folder"].iterdir())) == 2


SLOWED = "Google asked to slow down. Wait a few minutes and run the same command again."


def test_slowed_down_for_good_ends_the_waiting_for_all_the_links(link, fake_google):
    fake_google.always_429 = True
    r = link("okdoc1aaaaaa", "okdoc2aaaaaa", "okdoc3aaaaaa", args=["--format", "docx,pdf"], code=1)
    assert [(x["status"], x["note"]) for x in r] == [("failed", SLOWED)] * 6
    assert link.pauses == [2, 8] and len(fake_google.hits) == 3


def test_a_link_after_a_403_is_still_tried(link, fake_google):
    answer_first(fake_google, 403)
    assert [x["status"] for x in link("okdoc1aaaaaa", "okdoc2aaaaaa", code=1)] == ["failed", "converted"]


def test_a_destination_that_is_a_file(link, capsys):
    link.dest.write_bytes(b"mine")
    assert cli.main(["link", DOC.format("okdoc1aaaaaa"), "--dest", str(link.dest)]) == run.EXIT_USAGE
    assert capsys.readouterr().err.strip().endswith(f"{link.dest} exists and isn't a folder.")
    assert cli.main(["link", DOC.format("okdoc1aaaaaa"), "--dest", str(link.dest / "sub")]) == run.EXIT_USAGE
    said = capsys.readouterr().err
    if os.name == "nt":
        assert said.strip().endswith(f"{link.dest} exists and isn't a folder.")
    else:
        assert f"couldn't create {link.dest / 'sub'} (" in said
    assert link.dest.read_bytes() == b"mine"


def test_the_file_in_the_way_is_named_as_windows_reports_it(link, capsys, monkeypatch):
    """Windows says "exists already" about the file further up the path, not about the folder that was asked for."""
    link.dest.write_bytes(b"mine")

    def refuse(self, *a, **kw):
        raise FileExistsError(17, "File exists", str(link.dest))

    monkeypatch.setattr(cli.Path, "mkdir", refuse)
    assert cli.main(["link", DOC.format("okdoc1aaaaaa"), "--dest", str(link.dest / "sub")]) == run.EXIT_USAGE
    assert capsys.readouterr().err.strip().endswith(f"{link.dest} exists and isn't a folder.")


@pytest.mark.parametrize("via", ["straight", "browser"])
def test_a_destination_that_cannot_be_written_to(link, arrivals, monkeypatch, via):
    def refuse(self, *a, **kw):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(fetch.Path, "replace", refuse)
    monkeypatch.setattr(cli.shutil, "copyfile", refuse)
    arrivals["private1aaaa"] = [("Budget.docx", address("private1aaaa"))]
    [r] = link("okdoc1aaaaaa" if via == "straight" else "private1aaaa", args=arrivals["args"], code=1)
    if via == "straight":
        assert r["status"] == "failed" and r["note"] == "couldn't save it (Permission denied)"
    else:
        assert r["note"].endswith(f"Budget.docx couldn't be saved (Permission denied); it was left in {arrivals['folder']}")
        assert (arrivals["folder"] / "Budget.docx").exists()
    assert not list(link.dest.iterdir())


def test_slowed_down_once_then_fine(link, fake_google):
    fake_google.throttle_next = 1
    [r] = link("okdoc1aaaaaa", code=0)
    assert r["status"] == "converted" and link.pauses == [2]


def test_slowed_down_for_good_is_said_in_plain_words(link, fake_google):
    fake_google.always_429 = True
    [r] = link("okdoc1aaaaaa", code=1)
    assert r["status"] == "failed" and link.pauses == [2, 8] and len(fake_google.hits) == 3
    assert r["note"] == "Google asked to slow down. Wait a few minutes and run the same command again."
    assert not list(link.dest.iterdir())


@pytest.mark.parametrize("says, waits", [(5, 5), (0, 0), (600, 30)])
def test_google_says_how_long_to_wait(link, fake_google, monkeypatch, says, waits):
    monkeypatch.setattr(fetch, "_retry_after", lambda header: float(says))
    fake_google.throttle_next = 1
    link("okdoc1aaaaaa", code=0)
    assert link.pauses == [waits]


def answer_first(fake, code, times=1):
    """The first answers are this code; then the fake Google goes on as usual."""
    real, left = fake.answer, [times]

    def answer(path):
        if left[0] > 0:
            left[0] -= 1
            fake.hits.append(path)
            return code, "text/html", b"<html><title>Not now</title></html>"
        if "format=pdf" in path:
            return 200, "application/pdf", b"%PDF-1.4\n%%EOF\n"
        return real(path)

    fake.answer = answer


def test_a_503_is_tried_again(link, fake_google):
    answer_first(fake_google, 503)
    [r] = link("okdoc1aaaaaa", code=0)
    assert r["status"] == "converted" and link.pauses == [2]


def test_a_503_for_good_gives_up_after_three_tries(link, fake_google):
    answer_first(fake_google, 503, times=99)
    [r] = link("okdoc1aaaaaa", code=1)
    assert r["status"] == "failed" and r["note"] == "gave up after 3 tries: Google answered 503" and link.pauses == [2, 8]


def test_a_403_on_the_first_format_still_tries_the_second(link, fake_google):
    answer_first(fake_google, 403)
    r = link("okdoc1aaaaaa", args=["--format", "docx,pdf"], code=1)
    assert [(x["format"], x["status"]) for x in r] == [("docx", "failed"), ("pdf", "converted")]
    assert "403" in r[0]["note"] and link.pauses == []


def test_a_sign_in_on_the_first_format_skips_the_second(link, fake_google):
    r = link("private1aaaa", args=["--format", "docx,pdf"], code=1)
    assert [(x["format"], x["status"]) for x in r] == [("docx", "not_shared")]
    assert not [h for h in fake_google.hits if "pdf" in h]


@pytest.mark.parametrize("command", ["copy", "link"])
def test_the_help_says_when_the_downloads_folder_is_found(command, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "1000")
    with pytest.raises(SystemExit):
        cli.main([command, "--help"])
    assert ("where that browser saves downloads (found by itself for Chrome, Edge and Brave when you name them; "
            "otherwise Downloads in your home folder)") in capsys.readouterr().out
