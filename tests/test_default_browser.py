"""Where downloads land when no browser is named, or one whose settings gdocout can't read.

The three systems are stand-ins here, except in the last tests, which ask the one they run on.
"""

import ctypes
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from gdocout import browser

CHROME = {"darwin": "com.google.Chrome", "linux": "google-chrome.desktop", "win32": r"C:\Program Files\Google\Chrome\Application\chrome.exe"}
SYSTEMS = list(CHROME)


class System:
    """A computer of one kind: what it answers when asked, and what it was asked."""

    def __init__(self, tmp_path, monkeypatch):
        self.home, self.mp, self.asked = tmp_path / "home", monkeypatch, []
        self.downloads = self.home / "Downloads"
        self.downloads.mkdir(parents=True)
        self.browser = self.folder = ""  # an answer, or an exception to raise
        monkeypatch.setattr(Path, "home", lambda: self.home)
        monkeypatch.setattr(subprocess, "run", self.command)
        monkeypatch.setattr(browser, "_https_program_on_windows", lambda: self.say("browser"))
        monkeypatch.setattr(browser, "_downloads_on_windows", lambda: self.say("folder"))
        monkeypatch.setattr(browser.webbrowser, "open", lambda *a, **kw: pytest.fail("opened a browser"))

    def be(self, platform):
        self.mp.setattr(sys, "platform", platform)
        return self

    def say(self, what):
        self.asked.append(what)
        answer = getattr(self, what)
        if isinstance(answer, Exception):
            raise answer
        return str(answer)

    def command(self, command, **kw):
        assert kw["timeout"] == 5 and kw["stdin"] == subprocess.DEVNULL
        what = {"/usr/bin/osascript": "browser", "xdg-settings": "browser", "xdg-user-dir": "folder"}[command[0]]
        return subprocess.CompletedProcess(command, 0, self.say(what).encode() + b"\n", b"")

    def settings(self, name, folder):
        """The two settings files of a Chrome-family browser, which say it saves downloads in this folder."""
        root = self.home / {"chrome": ".config/google-chrome", "edge": ".config/microsoft-edge", "brave": ".config/BraveSoftware/Brave-Browser"}[name]
        (root / "Profile 1").mkdir(parents=True)
        (root / "Local State").write_text(json.dumps({"profile": {"last_used": "Profile 1"}}))
        (root / "Profile 1/Preferences").write_text(json.dumps({"download": {"default_directory": str(folder)}}))
        return root


@pytest.fixture
def system(tmp_path, monkeypatch):
    return System(tmp_path, monkeypatch)


@pytest.fixture
def special(system):
    """Each of the three browsers saves in a folder of its own."""
    folders = {}
    for name in ("chrome", "edge", "brave"):
        folders[name] = system.home / f"from {name}"
        folders[name].mkdir()
        system.settings(name, folders[name])
    return folders


@pytest.mark.parametrize("platform, answer, name", [
    ("darwin", "com.google.Chrome", "chrome"),
    ("darwin", "com.google.chrome", "chrome"),
    ("darwin", "com.microsoft.edgemac", "edge"),
    ("darwin", "com.brave.Browser", "brave"),
    ("darwin", "com.apple.Safari", None),
    ("darwin", "org.mozilla.firefox", None),
    ("darwin", "com.google.Chrome.beta", None),
    ("darwin", "com.google.Chrome.canary", None),
    ("darwin", "com.microsoft.edgemac.Dev", None),
    ("darwin", "com.brave.Browser.nightly", None),
    ("darwin", "org.chromium.Chromium", None),
    ("darwin", "com.vivaldi.Vivaldi", None),
    ("win32", CHROME["win32"], "chrome"),
    ("win32", r"C:\Users\Someone\AppData\Local\Google\Chrome\Application\chrome.exe", "chrome"),
    ("win32", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "edge"),
    ("win32", r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe", "brave"),
    ("win32", r"C:\Program Files\Google\Chrome Beta\Application\chrome.exe", None),
    ("win32", r"C:\Users\Someone\AppData\Local\Google\Chrome SxS\Application\chrome.exe", None),
    ("win32", r"C:\Program Files (x86)\Microsoft\Edge Beta\Application\msedge.exe", None),
    ("win32", r"C:\Users\Someone\AppData\Local\Chromium\Application\chrome.exe", None),
    ("win32", r"C:\Users\Someone\AppData\Local\Vivaldi\Application\vivaldi.exe", None),
    ("win32", r"C:\Program Files\Mozilla Firefox\firefox.exe", None),
    ("win32", "chrome.exe", None),
    ("linux", "google-chrome.desktop", "chrome"),
    ("linux", "microsoft-edge.desktop", "edge"),
    ("linux", "brave-browser.desktop", "brave"),
    ("linux", "com.google.Chrome.desktop", "chrome"),
    ("linux", "google-chrome-beta.desktop", None),
    ("linux", "chromium.desktop", None),
    ("linux", "firefox.desktop", None),
    ("linux", "", None),
])
def test_the_default_browsers_own_setting_or_the_systems_folder(system, special, platform, answer, name):
    system.be(platform).browser = answer
    assert browser.downloads_folder() == (special[name] if name else system.downloads)
    assert system.asked.count("browser") == 1


@pytest.mark.parametrize("platform", SYSTEMS)
@pytest.mark.parametrize("trouble", [
    OSError("not there"), FileNotFoundError("no such command"), subprocess.TimeoutExpired("x", 5)], ids=["an error", "no command", "too slow"])
def test_no_answer_means_downloads_in_the_home_folder(system, special, platform, trouble):
    system.be(platform)
    system.browser = system.folder = trouble
    assert browser.downloads_folder() == system.downloads


def test_a_command_that_fails_has_no_answer(system, special):
    system.be("linux").mp.setattr(subprocess, "run", lambda c, **kw: subprocess.CompletedProcess(c, 1, CHROME["linux"].encode(), b""))
    assert browser.downloads_folder() == system.downloads


def test_a_call_into_windows_that_hangs_is_given_up(system, special):
    system.be("win32").mp.setattr(browser, "ANSWER_WAIT", 0.05)
    system.mp.setattr(browser, "_https_program_on_windows", lambda: time.sleep(3) or CHROME["win32"])
    t = time.monotonic()
    assert browser.downloads_folder() == system.downloads and time.monotonic() - t < 2


@pytest.mark.parametrize("platform", ["linux", "win32"])
@pytest.mark.parametrize("named", ["default", "safari", "firefox", "arc"])
def test_a_moved_or_translated_folder_is_the_systems_to_know(system, special, platform, named):
    system.be(platform).folder = system.home / "Téléchargements"
    system.folder.mkdir()
    assert browser.downloads_folder(named) == system.folder
    assert ("browser" in system.asked) == (named == "default")  # a named one isn't asked for


@pytest.mark.parametrize("platform", ["linux", "win32"])
@pytest.mark.parametrize("named", ["default", "chrome", "edge", "brave"])
def test_a_chrome_without_a_folder_of_its_own_uses_the_systems(system, platform, named):
    system.be(platform).browser = CHROME[platform]
    system.folder = system.home / "Elsewhere"
    system.folder.mkdir()
    assert browser.downloads_folder(named) == system.folder


@pytest.mark.parametrize("platform", ["linux", "win32"])
@pytest.mark.parametrize("answer", ["", "gone", "a file", "Downloads"])
def test_an_answer_that_is_no_folder_counts_as_none(system, monkeypatch, platform, answer):
    (system.home / "a file").write_text("x")
    monkeypatch.chdir(system.home)  # "Downloads" alone would be a folder from here
    system.be(platform).folder = system.home / answer if answer in ("gone", "a file") else answer
    assert browser.downloads_folder() == system.home / "Downloads"


@pytest.mark.parametrize("ending", ["", "/"])
def test_linux_naming_the_home_folder_means_none_is_set(system, ending):
    system.be("linux").folder = str(system.home) + ending
    assert browser.downloads_folder() == system.downloads


@pytest.mark.parametrize("platform", SYSTEMS)
def test_a_named_browser_and_downloads_ask_nothing(system, special, platform):
    system.be(platform).browser = CHROME[platform]
    assert browser.downloads_folder("edge") == special["edge"]
    assert browser.downloads_folder("default", system.home / "mine") == system.home / "mine"
    assert system.asked == []


@pytest.mark.parametrize("state, prefs", [
    ("[]", "{}"), ('{"profile": null}', "{}"), ('{"profile": {"last_used": 5}}', "{}"), ("{}", "[]"),
    ("{}", '{"download": null}'), ("{}", '{"download": {"default_directory": ["x"]}}'), ("not JSON", "{}")])
def test_odd_settings_files_count_as_no_setting(system, state, prefs):
    root = system.settings("chrome", "")
    (root / "Default").mkdir()
    (root / "Local State").write_text(state)
    (root / "Default/Preferences").write_text(prefs)
    system.be("linux").browser = CHROME["linux"]
    assert browser.downloads_folder() == system.downloads == browser.downloads_folder("chrome")


class Dll:
    """Windows' three libraries: the two calls check what they're given and answer like the real ones."""

    path, result, freed = "", 0, []

    def __init__(self, name):
        self.name = name

    def __getattr__(self, call):
        assert (self.name, call) in [("shlwapi", "AssocQueryStringW"), ("shell32", "SHGetKnownFolderPath"), ("ole32", "CoTaskMemFree")]

        def f(*args):
            for a, t in zip(args, f.argtypes):
                t.from_param(a)
            assert len(args) == len(f.argtypes)
            return getattr(self, call + "_")(*args)
        return f

    def AssocQueryStringW_(self, flags, what, scheme, verb, answer, size):
        assert (flags, what, scheme, verb) == (0x1000, 2, "https", "open") and size._obj.value == len(answer)
        answer.value = Dll.path
        return Dll.result

    def SHGetKnownFolderPath_(self, folder, flags, user, answer):
        assert uuid.UUID(bytes_le=folder) == uuid.UUID("{374DE290-123F-4565-9164-39C4925E467B}") and not flags and user is None
        Dll.buffer = ctypes.create_unicode_buffer(Dll.path)
        answer._obj.value = ctypes.addressof(Dll.buffer)
        return Dll.result

    def CoTaskMemFree_(self, answer):
        Dll.freed.append(answer.value)


@pytest.mark.parametrize("result, path", [(0, r"D:\Mine\Téléchargements"), (0x80070002 - 2**32, "")])
def test_how_windows_is_asked(monkeypatch, result, path):
    monkeypatch.setattr(ctypes, "WinDLL", Dll, raising=False)
    monkeypatch.setattr(Dll, "path", r"D:\Mine\Téléchargements")
    monkeypatch.setattr(Dll, "result", result)
    monkeypatch.setattr(Dll, "freed", [])
    assert browser._https_program_on_windows() == path
    assert browser._downloads_on_windows() == path
    assert Dll.freed == [ctypes.addressof(Dll.buffer)]  # the memory goes back, whatever the answer


def test_the_real_system_gives_a_path():
    assert browser._default_browser() in (None, "chrome", "edge", "brave")
    assert isinstance(browser.downloads_folder(), Path)


@pytest.mark.skipif(sys.platform != "darwin", reason="asks macOS itself")
def test_macos_names_an_app():
    assert "." in browser._command("/usr/bin/osascript", "-l", "JavaScript", "-e", browser.ASK_MACOS)


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows itself")
def test_windows_names_the_downloads_folder():
    assert Path(browser._downloads_on_windows()).is_absolute()
    assert isinstance(browser._https_program_on_windows(), str)
