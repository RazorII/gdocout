"""Handing a link to a named browser on Windows: whole, without a command line in between."""

import sys
import time

import pytest

from gdocout import browser

LINK = "https://docs.google.com/document/d/okdoc1aaaaaa/export?format=docx&resourcekey=0-abc&authuser=owner@example.com"


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(browser, "_shell_execute", lambda program, argument: calls.append((program, argument)) or 42)
    return calls


def test_program_and_link_are_separate_arguments(started):
    browser._open_on_windows("Google Chrome", "chrome", LINK)
    assert started == [("chrome", LINK)]


@pytest.mark.parametrize("url", [
    "http://docs.google.com/x", "file:///C:/x", "chrome", "", '--flag "https://docs.google.com/x"',
    'https://docs.google.com/x" --flag', "https://docs.google.com/x'y", "https://docs.google.com/x --flag",
    "https://docs.google.com/x\ty", "https://docs.google.com/x\ny", "https://docs.google.com/x\0y", "https://docs.google.com/x\x7fy",
])
def test_an_odd_link_is_refused(started, url):
    with pytest.raises(browser.BrowserError):
        browser._open_on_windows("Google Chrome", "chrome", url)
    assert started == []


@pytest.mark.parametrize("answer", [0, 2, 31, 32])
def test_windows_saying_no_is_reported(monkeypatch, answer):
    monkeypatch.setattr(browser, "_shell_execute", lambda program, argument: answer)
    with pytest.raises(browser.BrowserError, match="Google Chrome isn't installed or couldn't open"):
        browser._open_on_windows("Google Chrome", "chrome", LINK)


@pytest.mark.skipif(sys.platform != "win32", reason="starts a program through Windows itself")
def test_a_real_program_gets_the_link_whole(tmp_path, monkeypatch):
    """The program is this Python. A sitecustomize.py in its path writes down the command line it was started with."""
    heard = tmp_path / "heard.txt"
    (tmp_path / "sitecustomize.py").write_text(
        "import ctypes, os\n"
        "f = ctypes.windll.kernel32.GetCommandLineW\n"
        "f.restype = ctypes.c_wchar_p\n"
        f"open({str(heard)!r} + '.new', 'w', encoding='utf-8').write(f())\n"
        f"os.replace({str(heard)!r} + '.new', {str(heard)!r})\n"
        "os._exit(0)\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setitem(browser.BROWSERS, "chrome", ("Google Chrome", sys.executable))
    browser.open_url(LINK, "chrome")
    end = time.monotonic() + 20
    while not heard.exists() and time.monotonic() < end:
        time.sleep(0.05)
    assert LINK.count("&") == 2 and heard.read_text(encoding="utf-8").split()[-1] == LINK


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows itself")
def test_a_missing_program_is_reported(monkeypatch):
    monkeypatch.setitem(browser.BROWSERS, "chrome", ("Google Chrome", "gdocout-no-such-program"))
    with pytest.raises(browser.BrowserError, match="isn't installed or couldn't open"):
        browser.open_url(LINK, "chrome")
