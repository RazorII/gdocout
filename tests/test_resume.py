"""A big download that breaks off goes on where it stopped, and never mixes two files. Also the speed limit and the proxy."""

import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from conftest import item
from test_shared import ROOT, options

from gdocout import cli, fetch, run
from gdocout.model import Entry

GID, BIG = "bigfile1aaaa", bytes(range(256)) * 1200  # 307,200 bytes
AFTER = "bytes={}-".format  # what a part of that many bytes and one asks for: its last byte is fetched again
FILM = Entry(rel="Film.bin", kind="file", ext=".bin", gid=GID)


@pytest.fixture
def big(fake_google, monkeypatch):
    monkeypatch.setattr(fetch, "WORTH", 10_000)
    fake_google.files[GID] = ("Film.bin", BIG)
    fake_google.folders[ROOT] = ("Films", [item("application/octet-stream", GID, "Film.bin")])
    return fake_google


@pytest.fixture
def part(tmp_path):
    return tmp_path / ("Film.bin" + fetch.PARTIAL)


def test_it_goes_on_where_it_broke_off(big, http, tmp_path, part):
    big.cut[GID] = [100_000, 50_000]
    first = fetch.download(http, FILM, tmp_path / "Film.bin")
    assert first.signal == fetch.TRANSIENT and first.grew and "100000 of 307200 bytes" in first.note
    assert part.read_bytes() == BIG[:100_000] and not (tmp_path / "Film.bin").exists()
    second = fetch.download(http, FILM, tmp_path / "Film.bin")
    assert second.grew and "149999 of 307200 bytes" in second.note and part.read_bytes() == BIG[:149_999]
    assert fetch.download(http, FILM, tmp_path / "Film.bin").status == "copied"
    assert (tmp_path / "Film.bin").read_bytes() == BIG and not part.exists() and big.ranges == ["", AFTER(99_999), AFTER(149_998)]
    assert int(os.stat(tmp_path / "Film.bin").st_mtime) == 1798348848


@pytest.mark.parametrize("why", ["changed", "no ranges", "too long", "another date on it", "no date"])
def test_a_part_that_does_not_fit_is_never_used(big, http, tmp_path, part, why):
    big.cut[GID] = [100_000]
    fetch.download(http, FILM, tmp_path / "Film.bin")
    new = BIG[::-1]
    big.files[GID] = ("Film.bin", new)
    if why == "changed":
        big.dates[GID] = "Sun, 27 Dec 2026 06:00:00 GMT"
    elif why == "no ranges":
        big.no_ranges = True
    elif why == "too long":
        big.files[GID] = ("Film.bin", new[:90_000])
    elif why == "another date on it":  # as after a power cut, before gdocout could mark it
        os.utime(part, (1, 1))
    else:
        big.dates[GID] = ""
    assert fetch.download(http, FILM, tmp_path / "Film.bin").status == "copied"
    assert (tmp_path / "Film.bin").read_bytes() == big.files[GID][1] and big.ranges == ["", AFTER(99_999), ""]


def test_a_small_part_is_not_kept(big, http, tmp_path, part):
    big.cut[GID] = [9_000]
    out = fetch.download(http, FILM, tmp_path / "Film.bin")
    assert out.signal == fetch.TRANSIENT and not out.grew and not part.exists()


@pytest.mark.parametrize("answer, stays", [
    ((200, "text/html", b"<html><title>Google Drive - Quota exceeded</title></html>"), True), ((429, "text/html", b"slow"), True),
    ((503, "text/html", b""), True), ((403, "text/html", b""), True), ((404, "text/html", b""), False), ((401, "text/html", b""), False),
    ((200, "text/html", b"<html><title>Google Drive - Can&#39;t download file</title></html>"), False)])
def test_an_answer_that_isnt_the_file_leaves_the_part_as_it_was(big, http, tmp_path, part, answer, stays):
    big.cut[GID] = [100_000]
    fetch.download(http, FILM, tmp_path / "Film.bin")
    big.files[GID] = answer
    fetch.download(http, FILM, tmp_path / "Film.bin")
    assert part.exists() == stays and (not stays or part.read_bytes() == BIG[:100_000])
    big.files[GID] = ("Film.bin", BIG)
    fetch.download(http, FILM, tmp_path / "Film.bin")
    assert (tmp_path / "Film.bin").read_bytes() == BIG and big.ranges[-1] == (AFTER(99_999) if stays else "")


@pytest.mark.parametrize("kind", ["symlink", "hard link"])
def test_a_link_under_the_name_of_the_part_is_not_written_through(big, http, tmp_path, part, kind):
    theirs = tmp_path / "Theirs.bin"
    theirs.write_bytes(b"theirs" * 10_000)
    try:
        part.symlink_to(theirs) if kind == "symlink" else os.link(theirs, part)
    except OSError:
        pytest.skip("this system doesn't let the test make links")
    os.utime(theirs, (1798348848, 1798348848))
    assert fetch.download(http, FILM, tmp_path / "Film.bin").status == "copied"
    assert theirs.read_bytes() == b"theirs" * 10_000 and (tmp_path / "Film.bin").read_bytes() == BIG and big.ranges == [""]


def test_a_folder_copy_does_not_give_up_while_it_gets_further(big, http, tmp_path):
    big.cut[GID] = [40_000] * 7
    res = run.copy_library(options(http, tmp_path / "Copy"))
    assert res.summary["counts"] == {"copied": 1} and (tmp_path / "Copy/Film.bin").read_bytes() == BIG and len(big.ranges) == 8


def test_a_folder_copy_gives_up_when_it_gets_nowhere_and_the_next_run_goes_on(big, http, tmp_path):
    dest = tmp_path / "Copy"
    big.cut[GID] = [40_000] + [0] * 3
    res = run.copy_library(options(http, dest))
    assert res.summary["counts"] == {"failed": 1} and (dest / ("Film.bin" + fetch.PARTIAL)).stat().st_size == 40_000
    big.ranges.clear()
    res = run.copy_library(options(http, dest))
    assert res.summary["counts"] == {"copied": 1} and (dest / "Film.bin").read_bytes() == BIG and big.ranges == [AFTER(39_999)]


def test_parts_nobody_goes_on_with_are_cleared_away(big, http, tmp_path):
    dest = tmp_path / "Copy"
    big.cut[GID] = [40_000] + [0] * 3
    run.copy_library(options(http, dest))
    other = dest / ("Old.pdf" + fetch.PARTIAL)
    other.write_bytes(b"x")
    big.folders[ROOT] = ("Films", [])  # taken out of the folder meanwhile
    run.copy_library(options(http, dest))
    assert not list(dest.rglob("*" + fetch.PARTIAL))


def test_stopping_leaves_the_part_for_the_next_run(big, http, tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "CHUNK", 20_000)
    dest, stop = tmp_path / "Copy", threading.Event()
    monkeypatch.setattr(http.brake, "took", lambda size: stop.set())
    res = run.copy_library(options(http, dest, cancel=stop))
    [left] = dest.rglob("*" + fetch.PARTIAL)
    assert res.summary["counts"] == {"pending": 1} and left.read_bytes() == BIG[:left.stat().st_size] and 20_000 <= left.stat().st_size < len(BIG)
    monkeypatch.undo()
    monkeypatch.setattr(fetch, "WORTH", 10_000)
    size = left.stat().st_size
    http2 = fetch.Http(timeout=10, rewrite=big.rewrite)
    assert run.copy_library(options(http2, dest)).summary["counts"] == {"copied": 1}
    assert (dest / "Film.bin").read_bytes() == BIG and big.ranges[-1] == AFTER(size - 1)


def test_a_part_that_cannot_be_written_to_starts_afresh(big, http, tmp_path):
    dest = tmp_path / "Copy"
    big.cut[GID] = [40_000] + [0] * 3
    run.copy_library(options(http, dest))
    (dest / ("Film.bin" + fetch.PARTIAL)).chmod(0o444)
    assert run.copy_library(options(http, dest)).summary["counts"] == {"copied": 1} and (dest / "Film.bin").read_bytes() == BIG
    assert big.ranges[-1] == "" or os.name != "nt" and os.geteuid() == 0


def test_a_part_that_is_complete_only_needs_its_name(big, http, tmp_path, part):
    """As after a stop in the moment in which the last piece came in."""
    part.write_bytes(BIG)
    os.utime(part, (1798348848, 1798348848))
    assert fetch.download(http, FILM, tmp_path / "Film.bin").status == "copied"
    assert (tmp_path / "Film.bin").read_bytes() == BIG and big.ranges == [AFTER(len(BIG) - 1)]


def test_what_cannot_be_put_in_place_now_is_not_downloaded_again(big, http, tmp_path, part):
    def place(path):
        raise OSError("the run was stopped")
    with pytest.raises(OSError):
        fetch.download(http, FILM, tmp_path / "Film.bin", place)
    assert part.read_bytes() == BIG
    assert fetch.download(http, FILM, tmp_path / "Film.bin").status == "copied" and big.ranges == ["", AFTER(len(BIG) - 1)]


def test_a_stop_after_the_last_piece_stops_nothing(big, http, tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "CHUNK", len(BIG))
    assert fetch.download(http, FILM, tmp_path / "Film.bin", stop=lambda: True).status == "copied"


def test_an_answer_with_less_than_the_rest_is_not_the_whole_file(big, http, tmp_path, part, monkeypatch):
    big.cut[GID] = [100_000]
    fetch.download(http, FILM, tmp_path / "Film.bin")
    real = big.answer
    rest = {"Content-Disposition": 'attachment; filename="Film.bin"', "Last-Modified": "Sun, 27 Dec 2026 05:20:48 GMT", "Content-Range": f"bytes 99999-199999/{len(BIG)}"}
    monkeypatch.setattr(big, "answer", lambda path: (206, "application/octet-stream", BIG[99_999:200_000], rest))
    out = fetch.download(http, FILM, tmp_path / "Film.bin")
    assert out.signal == fetch.TRANSIENT and "200000 of 307200" in out.note and part.read_bytes() == BIG[:200_000]
    monkeypatch.setattr(big, "answer", real)
    assert fetch.download(http, FILM, tmp_path / "Film.bin").status == "copied" and (tmp_path / "Film.bin").read_bytes() == BIG


@pytest.mark.parametrize("name", ["Film.bin.gdocout-partial", "Film.bin.GDOCOUT-Partial"])
def test_a_file_named_like_a_part_is_not_taken_for_one(big, http, tmp_path, name):
    dest, theirs = tmp_path / "Copy", b"theirs" * 10_000
    big.files["theirs1aaaaa"] = (name, theirs)
    big.folders[ROOT] = ("Films", [item("application/octet-stream", "theirs1aaaaa", name), item("application/octet-stream", GID, "Film.bin")])
    for _ in range(2):
        assert run.copy_library(options(http, dest)).summary["counts"] == {"copied": 2}
        assert (dest / "Film.bin").read_bytes() == BIG and (dest / (name + "_")).read_bytes() == theirs and big.ranges == ["", ""]


def test_nor_a_folder_named_like_one(big, http, tmp_path):
    big.folders["theirs1aaaaa"] = ("x", [item("application/octet-stream", GID, "Other.bin")])
    big.folders[ROOT] = ("Films", [item("folder", "theirs1aaaaa", "Film.bin.gdocout-partial"), item("application/octet-stream", GID, "Film.bin")])
    assert run.copy_library(options(http, tmp_path / "Copy")).summary["counts"] == {"copied": 2}
    assert (tmp_path / "Copy/Film.bin").read_bytes() == (tmp_path / "Copy/Film.bin.gdocout-partial_/Other.bin").read_bytes() == BIG


@pytest.mark.parametrize("kind", ["symlink", "hard link"])
def test_a_folder_copy_does_not_empty_the_file_behind_a_link(big, http, tmp_path, kind):
    dest, theirs = tmp_path / "Copy", tmp_path / "Theirs.bin"
    dest.mkdir()
    theirs.write_bytes(b"theirs" * 10_000)
    part = dest / ("Film.bin" + fetch.PARTIAL)
    try:
        part.symlink_to(theirs) if kind == "symlink" else os.link(theirs, part)
    except OSError:
        pytest.skip("this system doesn't let the test make links")
    run._ready(dest / "Film.bin")
    assert theirs.read_bytes() == b"theirs" * 10_000 and not os.path.lexists(part)


def test_after_a_folder_a_big_file_still_comes_in_one_piece(big, http, tmp_path, monkeypatch):
    monkeypatch.setattr(cli.fetch, "Http", lambda **kw: http)
    monkeypatch.setattr(cli, "_pause", lambda s: None)
    links = [f"https://drive.google.com/drive/folders/{ROOT}", f"https://drive.google.com/file/d/{GID}/view"]
    assert cli.main(["link", *links, "--dest", str(tmp_path / "Saved")]) == 0
    assert (tmp_path / "Saved/Film.bin").read_bytes() == BIG and big.ranges == ["", ""]


def test_the_link_command_goes_on_too(big, http, tmp_path, monkeypatch):
    monkeypatch.setattr(cli.fetch, "Http", lambda **kw: http)
    monkeypatch.setattr(cli, "_pause", lambda s: None)
    args = ["link", f"https://drive.google.com/file/d/{GID}/view", "--dest", str(tmp_path / "Saved")]
    big.cut[GID] = [40_000] * 2 + [0] * 3
    assert cli.main(args) == 1
    [left] = (tmp_path / "Saved").iterdir()
    assert left.stat().st_size == 79_999
    assert cli.main(args) == 0 and [p.name for p in (tmp_path / "Saved").iterdir()] == ["Film.bin"]
    assert (tmp_path / "Saved/Film.bin").read_bytes() == BIG


# -- the speed limit -------------------------------------------------------
@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(fetch.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(fetch.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    return now


def test_the_limit_holds_over_time(clock):
    brake = fetch._Brake(1000)
    for _ in range(100):
        brake.took(500)
    assert 49 <= clock[0] - 100 <= 50


def test_a_slow_moment_is_made_up_for_but_not_a_slow_minute(clock):
    brake = fetch._Brake(1000)
    for _ in range(10):  # data comes in bursts: nothing for half a second, then a second's worth in two blocks
        clock[0] += 0.5
        brake.took(500)
        brake.took(500)
    assert 9 <= clock[0] - 100 <= 10.1
    clock[0] += 60
    before = clock[0]
    for _ in range(10):
        brake.took(1000)
    assert clock[0] - before >= 9


def test_no_limit_never_waits(clock):
    fetch._Brake(None).took(1 << 40)
    assert clock[0] == 100


@pytest.mark.parametrize("text, want", [("5MB", 5 << 20), ("500KB", 500 << 10), ("1.5 mb/s", 1.5 * (1 << 20)), ("2G", 2 << 30), ("10MiB", 10 << 20)])
def test_how_a_speed_is_said(text, want):
    assert cli._speed(text) == want


@pytest.mark.parametrize("text", ["5", "0MB", "fast", "-1MB", "", "5MBit"])
def test_what_isnt_a_speed(text, capsys):
    with pytest.raises(SystemExit):
        cli.main(["copy", "x", "--dest", "y", f"--speed={text}"])
    assert "say it like 5MB" in capsys.readouterr().err


def test_the_limit_reaches_the_downloads(tmp_path):
    args = cli.build_parser().parse_args(["copy", "https://drive.google.com/drive/folders/" + ROOT, "--dest", str(tmp_path), "--speed", "5MB"])
    assert cli.options_from_args(args).speed == 5 << 20 and fetch.Http(speed=5).brake.speed == 5


# -- a proxy ---------------------------------------------------------------
def test_a_proxy_from_the_settings_is_used(monkeypatch):
    seen = []

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"through the proxy")

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for name in ("NO_PROXY", "no_proxy", "HTTP_PROXY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{server.server_address[1]}")
        assert fetch.Http(timeout=10).get("http://drive.example/file").head == b"through the proxy"
    finally:
        server.shutdown()
        server.server_close()
    assert seen == ["http://drive.example/file"]
