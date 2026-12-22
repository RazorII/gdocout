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
import time
import unicodedata
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Collection, Container, Dict, Iterable, List, Optional, Set, Tuple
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
        except (OSError, ValueError):
            continue
        d = prefs.get("download", {}).get("default_directory")
        if d and Path(d).is_dir():
            return Path(d)
    return None


def downloads_folder(browser: str = "default", override: Optional[Path] = None) -> Path:
    if override:
        return override.expanduser()
    special = _chrome_family_dir(browser) if browser in ("chrome", "edge", "brave") else None
    return special or Path.home() / "Downloads"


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
    return re.findall(r"^[ \t]*(?:HostUrl|ReferrerUrl)[ \t]*=[ \t]*(\S+)", text, re.I | re.M)


def origin(addresses: Iterable[str], gid: str, others: Container[str] = ()) -> str:
    """What a download's addresses say about it: our document, another one of this run, another site, or nothing."""
    outside, ids = False, set()
    for address in addresses:
        try:
            u = urlsplit(address[5:] if address.lower().startswith("blob:") else address)
            host = (u.hostname or "").lower()
            if not host:
                continue  # about:internet, which a private window on Windows notes
            if not any(host == g or host.endswith("." + g) for g in ("google.com", "googleusercontent.com")):
                outside = True
            elif u.scheme.lower() == "https":  # an ID counts only whole: one part of the path, or one value
                ids.update(unquote(part) for part in u.path.split("/"))
                ids.update(value for _, value in parse_qsl(u.query))
        except ValueError:
            continue
    if gid and gid in ids:
        return OURS
    if outside:
        return ELSEWHERE
    return OTHER if any(i in others for i in ids if i) else UNSAID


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


def _forms(name: str) -> Tuple[str, str, str]:
    """A title or a file name as letters: as it is, and without its numbering. And that number, if it was a "-1"."""
    def bare(s: str) -> str:
        base, ext = os.path.splitext(s)
        return base if ext.lower() in OFFICE else s

    name = bare(name)
    m = NUMBERED.search(name)
    return _letters(name), _letters(bare(name[: m.start()]) if m else name), (m.group(2) or "") if m else ""


def fits(name: str, title: str) -> bool:
    """Whether a download called this can be the document with this title."""
    got, got_plain, got_n = _forms(os.path.splitext(name)[0])
    want, want_plain, want_n = _forms(title)
    if not want or not got:
        return False
    if got == want or got_plain == want or got == want_plain:
        return True
    if got_plain == want_plain:
        return not (got_n and want_n)  # "Notes 2024-11" isn't "Notes 2024-12"
    return any(_count(g) >= 40 and want.startswith(g) for g in (got, got_plain))  # a long name cut short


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
        unsaid = [n for n in ripe if said.get(n, UNSAID) == UNSAID and not any(fits(n, t) for t in late)]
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
    return (f"{UNFIT} It's still in {folder}: "
            f"{', '.join(names[:3])}.")
