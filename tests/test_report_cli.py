import json

import pytest
from conftest import stub

from gdocout import cli, fetch, report, run
from gdocout.model import Entry


def test_report_cannot_be_broken_by_a_filename(tmp_path):
    nasty = '</script><img src=x onerror="alert(1)">.txt'
    out = report.write(tmp_path / "r.html", [Entry(nasty, "file", ".txt", status="copied", out_rel=nasty)], {"source": "/s"})
    html = out.read_text(encoding="utf-8")
    assert "</script><img" not in html
    data = html.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    assert json.loads(data)["rows"][0]["p"] == nasty


def test_scan_json(tmp_path, capsys):
    stub(tmp_path / "Doc.gdoc", "1abcdefghijk")
    assert cli.main(["scan", str(tmp_path), "--json"]) == 0
    s = json.loads(capsys.readouterr().out)
    assert s["to_export"] == 1 and s["google_by_kind"] == {"document": 1}


@pytest.mark.parametrize("arg,msg", [("document=xlsx", "can't be downloaded as"), ("form=pdf", "unknown kind"), ("docx", "KIND=FMT")])
def test_bad_format_choices(tmp_path, capsys, arg, msg):
    assert cli.main(["scan", str(tmp_path), "--format", arg]) == 2
    assert msg in capsys.readouterr().err


def test_copy_needs_a_destination(tmp_path):
    with pytest.raises(SystemExit) as e:
        cli.main(["copy", str(tmp_path)])
    assert e.value.code == 2


def test_link_command(tmp_path, fake_google, monkeypatch, capsys):
    real_http = fetch.Http
    monkeypatch.setattr(cli.fetch, "Http", lambda **kw: real_http(timeout=10, rewrite=fake_google.rewrite, **kw))
    code = cli.main(["link", "https://docs.google.com/document/d/okdoc9aaaaaa/edit",
                     "https://docs.google.com/document/d/dloff9aaaaaa/edit",
                     "https://drive.google.com/open?id=oksheet9aaaa", "--dest", str(tmp_path), "--json"])
    res = json.loads(capsys.readouterr().out)["results"]
    assert code == 1
    assert res[0]["status"] == "converted" and res[0]["file"].endswith(".docx")
    assert res[1]["status"] == "download_off"
    assert res[2]["status"] == "converted"  # an open?id= link: the first type that works
    assert sorted(p.suffix for p in tmp_path.iterdir()) == [".docx", ".docx"]


def test_output_survives_an_old_windows_encoding(tmp_path, monkeypatch):
    import io

    lib = tmp_path / "Friend's Drive 💾 รายงาน"
    stub(lib / "Doc.gdoc", "1abcdefghijk")

    def run_with_old_style_stdout():
        raw = io.BytesIO()
        monkeypatch.setattr("sys.stdout", io.TextIOWrapper(raw, encoding="cp1252"))  # Windows, output piped
        code = cli.main(["scan", str(lib), "--json"])
        sys.stdout.flush()
        return code, raw.getvalue()

    import sys
    code, out = run_with_old_style_stdout()
    assert code == 0 and json.loads(out.decode("utf-8"))["source"].endswith("Friend's Drive 💾 รายงาน")
    monkeypatch.setattr(cli, "_utf8_output", lambda: None)  # without the fix, the same run crashes
    with pytest.raises(UnicodeEncodeError):
        run_with_old_style_stdout()


SUMMARY = {"finished": True, "stopped": "", "counts": {"copied": 3}, "extra_formats": {}, "attention": {}, "report": "/c/r.html"}


@pytest.mark.parametrize("change, first_line", [
    ({}, "Done."),
    ({"counts": {"copied": 3, "failed": 1}}, "Finished, but 1 file failed. Run the same command again to retry it."),
    ({"counts": {"copied": 3, "not_on_disk": 2}, "not_delivered": 2},
     "Finished, but Google Drive didn't deliver 2 files. Check that Drive is running and signed in, then run the same command again."),
    ({"counts": {"copied": 3, "not_on_disk": 2, "failed": 2}, "not_delivered": 1},
     "Finished, but 2 files failed, and Google Drive didn't deliver 1 file. Check that Drive is running and signed in, then run the same command again."),
    ({"counts": {"copied": 3, "failed": 1}, "extra_formats": {"converted": 4, "failed": 2}},
     "Finished, but 3 files failed. Run the same command again to retry them."),
    ({"finished": False, "counts": {"failed": 1}, "extra_formats": {"pending": 1}},  # a PDF waits for its Word file
     "Finished, but 1 file failed. Run the same command again to retry it."),
    ({"finished": False, "counts": {"failed": 1, "pending": 5}}, "Not finished yet: run the same command again to continue."),
    ({"finished": False, "counts": {"not_on_disk": 1, "pending": 5}, "not_delivered": 1},
     "Not finished yet, and Google Drive didn't deliver 1 file. Check that Drive is running and signed in, then run the same command again to continue."),
    ({"finished": False, "counts": {"failed": 1, "not_on_disk": 3, "pending": 5}, "not_delivered": 3},
     "Not finished yet, and Google Drive didn't deliver 3 files. Check that Drive is running and signed in, then run the same command again to continue."),
    ({"finished": False, "stopped": "No room.", "counts": {"failed": 1}}, "Stopped. No room."),
    ({"finished": False, "stopped": "No room.", "counts": {"not_on_disk": 1, "pending": 5}, "not_delivered": 1}, "Stopped. No room."),
], ids=["done", "a file", "Drive is off", "Drive is off and files failed", "both", "a file and its PDF", "a sample",
        "a sample and Drive is off", "a sample, Drive is off and a file failed", "stopped", "stopped and Drive is off"])
def test_the_first_line_says_how_it_ended(capsys, change, first_line):
    cli.print_summary({**SUMMARY, **change})
    assert capsys.readouterr().out.split("\n")[1] == first_line


def test_the_report_says_that_something_failed(tmp_path):
    def page(**change):
        return report.write(tmp_path / "r.html", [], {**SUMMARY, **change}).read_text(encoding="utf-8")

    assert '"failed":"Finished, but 1 file failed. Run the same command again to retry it."' in page(counts={"failed": 1})
    assert '"failed":""' in page() and "if (D.failed){ ban.textContent = D.failed; }\nelse if (S.finished)" in page()


def test_a_file_that_could_not_be_downloaded_with_its_pdf(tmp_path, fake_google, monkeypatch, capsys):
    real_http = fetch.Http
    monkeypatch.setattr(run.fetch, "Http", lambda **kw: real_http(timeout=10, rewrite=fake_google.rewrite, **kw))
    stub(tmp_path / "Drive/A.gdoc", "forbid1aaaaaa")
    assert cli.main(["copy", str(tmp_path / "Drive"), "--dest", str(tmp_path / "Copy"), "--pdf", "also"]) == 1
    assert "\nFinished, but 1 file failed. Run the same command again to retry it.\n" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["copy", "link"])
def test_the_help_says_where_downloads_are_expected(command, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "1000")
    with pytest.raises(SystemExit):
        cli.main([command, "--help"])
    assert ("where that browser saves downloads (found by itself for Chrome, Edge and Brave; otherwise your system's downloads "
            "folder)") in capsys.readouterr().out


@pytest.mark.parametrize("named", [False, True], ids=["found", "named by the user"])
def test_link_names_the_folder_it_watches(tmp_path, fake_google, monkeypatch, capsys, named):
    real_http, dl, asked = fetch.Http, tmp_path / "Downloads", []
    dl.mkdir()
    monkeypatch.setattr(cli.fetch, "Http", lambda **kw: real_http(timeout=10, rewrite=fake_google.rewrite, **kw))
    monkeypatch.setattr(cli.browser, "downloads_folder", lambda name, override=None: asked.append(name) or override or dl)
    monkeypatch.setattr(cli.browser, "open_url", lambda *a, **kw: None)
    monkeypatch.setattr(cli.browser, "wait_for_download", lambda *a, **kw: cli.browser.Download(None))
    links = [f"https://docs.google.com/document/d/private{n}aaaa/edit" for n in (1, 2)]
    code = cli.main(["link", *links, "--dest", str(tmp_path / "Saved"), "--json", "--browser", *(["--downloads", str(dl)] if named else [])])
    out = capsys.readouterr()
    assert code == 1 and len(json.loads(out.out)["results"]) == 2 and len(asked) == 1
    said = f"Watching {dl} for the downloads. If your browser saves them elsewhere, stop and pass --downloads FOLDER.\n"
    assert out.err == ("" if named else said)


@pytest.mark.parametrize("command, where", [
    ("copy", (run.inventory, "walk")), ("copy", (run._Run, "_write_links")), ("copy", (report, "write")),
    ("scan", (run.inventory, "walk")), ("link", (cli, "_one_link")), ("report", (report, "write")),
], ids=["copy-looking", "copy-link-pages", "copy-report", "scan", "link", "report"])
def test_ctrl_c_at_any_moment_is_one_line(tmp_path, monkeypatch, capsys, command, where):
    src, dest = tmp_path / "Drive", tmp_path / "Copy"
    src.mkdir()
    (src / "a.txt").write_bytes(b"a")
    args = {"copy": [src, "--dest", dest], "scan": [src], "report": [dest],
            "link": ["https://docs.google.com/document/d/okdoc1aaaaaa/edit", "--dest", dest]}[command]
    if command == "report":
        assert cli.main(["copy", str(src), "--dest", str(dest)]) == 0
        capsys.readouterr()

    def ctrl_c(*a, **kw):
        raise KeyboardInterrupt

    with monkeypatch.context() as mp:
        mp.setattr(*where, ctrl_c)
        assert cli.main([command, *map(str, args)]) == run.EXIT_INTERRUPTED
    out = capsys.readouterr()
    said = ("Stopped by hand. Everything finished so far is saved; run the same command again to continue." if command == "copy"
            else "Stopped by hand.")
    assert out.out == "" and [x for x in out.err.splitlines() if "opped" in x] == [f"gdocout: {said}"] == out.err.splitlines()[-1:]
    if command == "copy":
        assert cli.main(["copy", str(src), "--dest", str(dest)]) == 0 and (dest / "a.txt").read_bytes() == b"a"
