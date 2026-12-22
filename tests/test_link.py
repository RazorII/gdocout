"""The link command: which file it takes from the browser, and what it does when Google says "not now"."""

import json

import pytest
from conftest import make_docx

from gdocout import browser, cli, fetch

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
    monkeypatch.setattr(cli, "_pause", run_link.pauses.append, raising=False)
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
