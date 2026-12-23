"""Download through the user's own web browser, for files that aren't shared by link.

When the browser is signed in to Google with an account that can open the file
(usually the same account Google Drive for desktop syncs), Google hands it the
file like any download. gdocout opens Google's download link there, waits for the
file to land in the browser's download folder, checks it, and moves it into the
copy. gdocout never sees a password or a cookie: the browser does what it always
does when you click Download.

Measured 2026-10-24 with Chrome signed in: a private Doc downloaded in about 6 s,
named after its title, and Chrome closed the tab by itself. An account without
access gets Google's "Access Denied" page in a tab that stays open, and nothing
downloads; so gdocout stops after a few failures in a row instead of opening
hundreds of such tabs.

Anything else can arrive in that folder meanwhile, so gdocout looks at where a new
download came from (browsers note it on the file) and at its name before it takes one.
Measured 2026-12-22 with Chrome on macOS: that address holds the document's ID.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Collection, Container, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit

# name -> (macOS app name, Windows / Linux command)
BROWSERS = {
    "chrome": ("Google Chrome", "chrome"),
    "safari": ("Safari", None),
    "edge": ("Microsoft Edge", "msedge"),
    "brave": ("Brave Browser", "brave"),
    "firefox": ("Firefox", "firefox"),
    "arc": ("Arc", None),
}
PARTIAL = (".crdownload", ".download", ".part", ".partial", ".tmp", ".opdownload", ".gdocout-partial")


class BrowserError(Exception):
    pass


def open_url(url: str, browser: str = "default", background: bool = False) -> None:
    """Open a link in the user's browser: their default one, or the one named."""
    if browser in ("", "default", None):
        if sys.platform == "darwin" and background:
            subprocess.run(["open", "-g", url], check=False)
        elif not webbrowser.open(url, new=2):
            raise BrowserError("couldn't open the web browser")
        return
    if browser not in BROWSERS:
        raise BrowserError(f"unknown browser {browser!r}; use one of default, {', '.join(BROWSERS)}")
    app, cmd = BROWSERS[browser]
    if sys.platform == "darwin":
        r = subprocess.run(["open"] + (["-g"] if background else []) + ["-a", app, url], capture_output=True, text=True)
        if r.returncode != 0:
            raise BrowserError(f"{app} isn't installed or couldn't open")
    elif os.name == "nt":
        if not cmd:
            raise BrowserError(f"{browser} isn't available on Windows")
        _open_on_windows(app, cmd, url)
    else:
        if not cmd:
            raise BrowserError(f"{browser} isn't available here")
        subprocess.Popen([cmd, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _open_on_windows(app: str, program: str, url: str) -> None:
    """Give a link to a program on Windows, without a command line in between (cmd ends a command at "&")."""
    if not url.lower().startswith("https://") or any(c in "\"'" or c.isspace() or not c.isprintable() for c in url):
        raise BrowserError("this link can't be handed to a browser safely")
    if _shell_execute(program, url) <= 32:  # Windows' own way to say it didn't work
        raise BrowserError(f"{app} isn't installed or couldn't open")


def _shell_execute(program: str, argument: str) -> int:
    """Windows' ShellExecuteW: finds an installed program by its short name and starts it with one argument."""
    import ctypes
    from ctypes import wintypes

    call = ctypes.WinDLL("shell32").ShellExecuteW
    call.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    call.restype = ctypes.c_void_p  # a handle by name, a number in fact
    return call(None, "open", program, argument, None, 1) or 0  # 1: an ordinary window


def _chrome_family_dir(browser: str) -> Optional[Path]:
    """Where a Chrome-family browser's last-used profile saves downloads, if it's set somewhere special."""
    home = Path.home()
    roots = {
        "chrome": [home / "Library/Application Support/Google/Chrome", home / "AppData/Local/Google/Chrome/User Data", home / ".config/google-chrome"],
        "edge": [home / "Library/Application Support/Microsoft Edge", home / "AppData/Local/Microsoft/Edge/User Data", home / ".config/microsoft-edge"],
        "brave": [home / "Library/Application Support/BraveSoftware/Brave-Browser", home / "AppData/Local/BraveSoftware/Brave-Browser/User Data", home / ".config/BraveSoftware/Brave-Browser"],
    }.get(browser, [])
    for root in roots:
        try:
            profile = json.loads((root / "Local State").read_text(encoding="utf-8")).get("profile", {}).get("last_used") or "Default"
            prefs = json.loads((root / profile / "Preferences").read_text(encoding="utf-8"))
            d = prefs.get("download", {}).get("default_directory")
            if d and os.path.isdir(d):
                return Path(d)
        except (OSError, ValueError, AttributeError, TypeError):  # the last two: a file built differently than expected
            continue
    return None


# How each system names the three browsers whose settings gdocout can read. Whole names only: a beta or another
# channel has a name of its own, and keeps its settings somewhere else.
ON_MACOS = {"com.google.chrome": "chrome", "com.microsoft.edgemac": "edge", "com.brave.browser": "brave"}
ON_WINDOWS = {  # the end of the program's path; Chromium and Chrome's other channels are a chrome.exe too
    ("google", "chrome", "application", "chrome.exe"): "chrome",
    ("microsoft", "edge", "application", "msedge.exe"): "edge",
    ("bravesoftware", "brave-browser", "application", "brave.exe"): "brave",
}
ON_LINUX = {
    "google-chrome.desktop": "chrome", "com.google.chrome.desktop": "chrome",
    "microsoft-edge.desktop": "edge", "com.microsoft.edge.desktop": "edge",
    "brave-browser.desktop": "brave", "com.brave.browser.desktop": "brave",
}
ASK_MACOS = """ObjC.import("AppKit");
const app = $.NSWorkspace.sharedWorkspace.URLForApplicationToOpenURL($.NSURL.URLWithString("https://example.com/"));
$.NSBundle.bundleWithURL(app).bundleIdentifier.js"""
ANSWER_WAIT = 5  # seconds the system gets for each question


def _default_browser() -> Optional[str]:
    """The system's default browser, if it's Chrome, Edge or Brave. It's only asked: nothing is opened or read."""
    if sys.platform == "darwin":
        return ON_MACOS.get(_command("/usr/bin/osascript", "-l", "JavaScript", "-e", ASK_MACOS).lower())
    if sys.platform == "win32":
        return ON_WINDOWS.get(tuple(_in_time(_https_program_on_windows).lower().split("\\")[-4:]))
    return ON_LINUX.get(_command("xdg-settings", "get", "default-web-browser").lower())


def _system_downloads() -> Path:
    """The system's own downloads folder, also where it was moved or has a translated name."""
    home = Path.home()
    found = ""
    if sys.platform == "win32":
        found = _in_time(_downloads_on_windows)
    elif sys.platform != "darwin":
        found = _command("xdg-user-dir", "DOWNLOAD")
        if os.path.realpath(found) == os.path.realpath(home):  # its way to say that none is set
            found = ""
    return Path(found) if os.path.isabs(found) and os.path.isdir(found) else home / "Downloads"


def _command(*command: str) -> str:
    """What a command of the system answers; empty when it fails, isn't there or takes too long."""
    try:
        r = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=ANSWER_WAIT)
    except (OSError, subprocess.SubprocessError):
        return ""
    return os.fsdecode(r.stdout).strip("\r\n") if r.returncode == 0 else ""


def _in_time(ask: Callable[[], str]) -> str:
    """The same for a call into Windows, which has no time limit of its own."""
    answers: List[str] = []

    def run() -> None:
        try:
            answers.append(ask())
        except Exception:  # no answer is an answer here
            pass

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(ANSWER_WAIT)
    return answers[0] if answers else ""


def _https_program_on_windows() -> str:
    """Windows' AssocQueryStringW: the program that opens https links."""
    import ctypes
    from ctypes import wintypes

    call = ctypes.WinDLL("shlwapi").AssocQueryStringW
    call.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    call.restype = ctypes.c_long
    size = wintypes.DWORD(1024)
    answer = ctypes.create_unicode_buffer(size.value)
    # 0x1000: "https" is a protocol, not a file ending. 2: the program, not its whole command line.
    return answer.value if call(0x1000, 2, "https", "open", answer, ctypes.byref(size)) == 0 else ""


def _downloads_on_windows() -> str:
    """Windows' SHGetKnownFolderPath: where the user's Downloads folder is now."""
    import ctypes
    from ctypes import wintypes

    call = ctypes.WinDLL("shell32").SHGetKnownFolderPath
    call.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    call.restype = ctypes.c_long
    free = ctypes.WinDLL("ole32").CoTaskMemFree
    free.argtypes, free.restype = [ctypes.c_void_p], None
    downloads = uuid.UUID("374de290-123f-4565-9164-39c4925e467b").bytes_le  # FOLDERID_Downloads
    answer = ctypes.c_void_p()
    try:
        return ctypes.wstring_at(answer.value) if call(downloads, 0, None, ctypes.byref(answer)) == 0 and answer.value else ""
    finally:
        free(answer)


def downloads_folder(browser: str = "default", override: Optional[Path] = None) -> Path:
    """Where the browser saves downloads, as far as that can be known without opening it."""
    if override:
        return override.expanduser()
    if browser in ("chrome", "edge", "brave"):
        return _chrome_family_dir(browser) or Path.home() / "Downloads"
    default = _default_browser() if browser in ("", "default", None) else None
    return (_chrome_family_dir(default) if default else None) or _system_downloads()


def snapshot(folder: Path) -> Set[str]:
    try:
        return set(os.listdir(folder))
    except OSError:
        return set()


# -- which download is ours ---------------------------------------------------
# A browser writes on a finished download where it came from, and Google's address
# holds the document's ID. That address can also carry an access token, so no part
# of it is ever shown, logged, stored or put into an error.
OURS, OTHER, ELSEWHERE, UNSAID = "ours", "another document", "another site", "says nothing"


def _mark(path: Path) -> List[str]:
    """The addresses a browser noted on a download; none where there's no mark, or no way to read one."""
    try:
        if sys.platform == "darwin":
            return _mark_on_macos(path)
        if os.name == "nt":
            with open(f"{path}:Zone.Identifier", "rb") as f:
                return _zone_addresses(f.read(1 << 16))
    except Exception:  # no mark, or an odd one: the name decides. Never pass the error on, it could quote the mark
        pass
    return []


def _mark_on_macos(path: Path) -> List[str]:
    r = subprocess.run(["/usr/bin/xattr", "-px", "com.apple.metadata:kMDItemWhereFroms", str(path)], capture_output=True, timeout=10)
    if r.returncode != 0:
        return []
    found = plistlib.loads(bytes.fromhex(r.stdout.decode("ascii")))
    return [x for x in (found if isinstance(found, list) else [found]) if isinstance(x, str)]


def _zone_addresses(data: bytes) -> List[str]:
    """The addresses in a Windows Zone.Identifier, whichever encoding its writer used."""
    if b"\0" in data:
        text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-16-le", "replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")
    found = re.findall(r"^[ \t]*(HostUrl|ReferrerUrl)[ \t]*=[ \t]*(\S+)", text, re.I | re.M)
    return [address for _, address in sorted(found, key=lambda x: x[0].lower() != "hosturl")]


def origin(addresses: Iterable[str], gid: str, others: Container[str] = ()) -> str:
    """What a download's addresses say about it: our document, another one, another site, or nothing.

    The first is the download's own and decides. The next is the page it was started from, which can be about something
    else altogether, so it counts only where the first says nothing.
    """
    return next((said for said in (_says(a, gid, others) for a in addresses) if said != UNSAID), UNSAID)


def _says(address: str, gid: str, others: Container[str]) -> str:
    try:
        u = urlsplit(address[5:] if address.lower().startswith("blob:") else address)
        host = (u.hostname or "").lower()
        if not host:
            return UNSAID  # about:internet, which a private window on Windows notes
        if not any(host == g or host.endswith("." + g) for g in ("google.com", "googleusercontent.com")):
            return ELSEWHERE
        known = re.search(r"(?:^|[.-])(?:docs?|drive|(?:my)?maps)[.-]", host) or u.path.startswith("/maps/")
        if not known:  # an attachment in Gmail, for one
            return ELSEWHERE
        if u.scheme.lower() != "https":
            return UNSAID
        parts, values = [unquote(p) for p in u.path.split("/") if p], parse_qsl(u.query)
    except ValueError:
        return UNSAID
    ids = {*parts, *(v for _, v in values)}  # an ID counts only whole: one part of the path, or one value
    # Where Google puts the document's ID today: /export/…/ID (every real download), /d/ID, id=ID, and mid=ID for a map.
    its_own = [parts[-1]] if parts[:1] == ["export"] else [
        *(b for a, b in zip(parts, parts[1:]) if a == "d"), *(v for k, v in values if k in ("id", "mid"))]
    its_own = [i for i in its_own if re.fullmatch(r"[\w-]{10,}", i)]
    if gid and gid in (its_own or ids):
        return OURS
    if its_own or any(i in others for i in ids):
        return OTHER
    return UNSAID  # a form gdocout doesn't know, so a change at Google's end doesn't make every download fail


OFFICE = {".docx", ".doc", ".odt", ".rtf", ".xlsx", ".xls", ".ods", ".pptx", ".ppt", ".odp", ".pdf"}
NUMBERED = re.compile(r"(?:\s*\((\d{1,2})\)|-(\d{1,2}))$")  # "(1)" and "-1", but never a year


def _letters(text: str) -> str:
    """Letters and digits only, in one Unicode form and without case; empty when there are none.
    Signs that belong to a letter stay with it, the invisible ones that style an emoji don't."""
    text = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", text).casefold())
    kept = "".join(c for c in text if unicodedata.category(c)[0] in "LN" or
                   (unicodedata.category(c) in ("Mn", "Mc") and not unicodedata.name(c, "").startswith("VARIATION SELECTOR")))
    return kept if _count(kept) else ""


def _count(text: str) -> int:
    return sum(unicodedata.category(c)[0] in "LN" for c in text)


def _bare(name: str) -> str:
    base, ext = os.path.splitext(name)
    return base if ext.lower() in OFFICE else name


def _ending(text: str) -> Tuple[str, str]:
    """The number a name ends in, and whether it's in brackets: "Version 1.2" isn't "Version 12"."""
    m = re.search(r"(\(?)(\d+)\)?[\W_]*$", unicodedata.normalize("NFKC", text))
    return (m.group(1), m.group(2)) if m else ("", "")


def _endings(title: str) -> Set[Tuple[str, str]]:
    """The numbers a download of this title can end in. Browsers replace "/" and ":" in a name or drop them, and dropping
    joins the numbers around them: "Offer 10/2026" arrives as "Offer 10_2026" or as "Offer 102026"."""
    return {_ending(re.sub(dropped, "", title)) for dropped in ("(?!)", "/", ":", "[/:]")}  # the first drops nothing


def fits(name: str, title: str, any_number: bool = False) -> bool:
    """Whether a download called this can be the document with this title. A browser adds a number to a name that's
    taken, and so does Google Drive to a second file of one name: "Report (1)". With any_number, those don't count."""
    got, want = _bare(os.path.splitext(name)[0]), _bare(title)
    got_n, want_n = NUMBERED.search(got), NUMBERED.search(want)
    got_plain, want_plain = _bare(got[: got_n.start()]) if got_n else got, _bare(want[: want_n.start()]) if want_n else want

    def same(a: str, b: str) -> bool:  # a: from the download's name, b: from the title
        return bool(_letters(a)) and _letters(a) == _letters(b) and (any_number or _ending(a) in _endings(b))

    if same(got, want):
        return True
    if same(got_plain, want) and (any_number or not (got_n and got_n.group(2) and _ending(want)[1])):
        return True  # but "Minutes 2024-11" isn't "Minutes 2024"
    if same(got, want_plain) and (any_number or not (want_n and want_n.group(2))):
        return True  # Google Drive's own number is a "(1)", never a "-1"
    if any_number and same(got_plain, want_plain):
        return True
    return any(_count(_letters(g)) >= 40 and _letters(want).startswith(_letters(g)) for g in (got, got_plain))  # cut short


@dataclass
class Download:
    path: Optional[Path] = None  # the file, when one is ours
    guessed: bool = False  # taken only because it was the first or the only one
    left: List[str] = field(default_factory=list)  # what arrived too, but may be another document


POLL = 0.5
MARKED = sys.platform == "darwin" or os.name == "nt"  # browsers leave marks here
MARK_WAIT = 1.5  # seconds a finished file without a mark waits for one: a browser adds it a moment after the name


def wait_for_download(folder: Path, before: Set[str], exts: Iterable[str], timeout: float, gid: str = "",
                      title: Optional[str] = None, others: Container[str] = (), late: Collection[str] = (),
                      poll: Optional[float] = None, clock=time.monotonic, sleep=time.sleep) -> Download:
    """Wait for the download of one document to appear in the folder, finished, with one of these extensions.

    The mark a browser leaves decides, where it says something. Everything else goes by the name: it has to fit the
    title. With no title to compare (None), the first new file is taken; with a title of symbols only, a single
    new one. The titles in `late` timed out earlier in this run, so their downloads may still arrive: a file that
    fits one of those is never taken without a mark. What doesn't fit stays where it is and is looked at again each time.
    """
    exts = {x.lower() for x in exts}
    deadline = clock() + timeout
    sizes: Dict[str, int] = {}
    said: Dict[str, str] = {}  # name -> what its mark says, once it says something
    since: Dict[str, float] = {}  # name -> when it was first seen finished, in that order
    while True:
        last_look = clock() >= deadline
        for name in sorted(snapshot(folder) - before):
            if name.startswith(".") or name.lower().endswith(PARTIAL):
                continue
            if os.path.splitext(name)[1].lower() not in exts:
                continue
            path = folder / name
            try:
                if not path.is_file():
                    continue
                size = path.stat().st_size
            except OSError:
                continue
            if size > 0 and sizes.get(name) == size:  # unchanged since the last look: the download is done
                since.setdefault(name, clock())
            sizes[name] = size
        ripe = []
        for name in list(since):
            if not (folder / name).exists():
                del since[name]
                continue
            if said.get(name, UNSAID) == UNSAID:
                addresses = _mark(folder / name)
                if addresses:
                    said[name] = origin(addresses, gid, others)
            if said.get(name) == OURS:
                return Download(folder / name)
            if name in said or not MARKED or clock() - since[name] >= MARK_WAIT:
                ripe.append(name)
        unsaid = [n for n in ripe if said.get(n, UNSAID) == UNSAID and not any(fits(n, t, any_number=True) for t in late)]
        if title is None:
            if unsaid:
                return Download(folder / unsaid[0], guessed=True)
        elif not _letters(title):
            if len(unsaid) == 1 and len(since) == len(ripe) and all(map(_letters, late)):
                return Download(folder / unsaid[0], guessed=True)
        else:
            for name in unsaid:
                if fits(name, title):
                    return Download(folder / name)
        if last_look and (len(ripe) == len(since) or clock() >= deadline + MARK_WAIT):
            return Download(left=[n for n in since if said.get(n) != ELSEWHERE])
        sleep(POLL if poll is None else poll)


UNFIT = "Something arrived, but gdocout can't tell whether it's this document."


def unfit_note(folder: Path, names: List[str]) -> str:
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return (f"{UNFIT} It's still in {folder}: "
            f"{', '.join(names[:3])}{more}.")
