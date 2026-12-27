"""What's in a Google Drive folder that is shared "anyone with the link", without signing in.

Google has a plain page of such a folder, made for showing it inside a website. It names every file with its
ID and type, and marks shortcuts. It isn't a documented API, so it's read strictly: an entry gdocout can't make sense
of, or a page that isn't a list, ends the look with an error. A file is never left out without a word.

The page tells neither sizes nor exact dates, so a later run can see what's new or missing in the folder, but not
that a file in it was edited.
"""

from __future__ import annotations

import html
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Callable, Dict, List, Optional, Set, Tuple

from . import fetch, google
from .inventory import RESERVED_ROOT, Inventory, norm, split_ext
from .model import FAILED, LINK, NO_FORMAT, NOT_FOLLOWED, UNREADABLE, Entry, count

PAGE = "https://drive.google.com/embeddedfolderview?id="
MOST = 64 << 20  # bytes of one page; at about 900 a file that's some 70,000 files in one folder
LONGEST = 200  # bytes of a file name, so that " (from Google Slides) (12).pptx" still fits into 255
WAITS = (2.0, 8.0, 30.0)
GOOGLE_TYPE = "application/vnd.google-apps."
TYPE_KINDS = {k: k for k in ("document", "spreadsheet", "presentation", "drawing", "map", "form", "site", "jam", "script")}
STUBS = {kind: ext for ext, kind in google.STUB_EXTENSIONS.items()}
CHANGED = ("Google's page of this folder isn't what gdocout expects, so it can't tell which files are in it. "
           "Google may have changed the page: please check for a newer gdocout.")
OPEN = "https://drive.google.com/open?id="  # leads to a file's own address, and from a shortcut to its target's
SHORTCUT = "a shortcut to a file or folder kept somewhere else; not followed"


class FolderError(Exception):
    def __init__(self, message: str, throttled: bool = False, offline: bool = False):
        super().__init__(message)
        self.throttled, self.offline = throttled, offline


@dataclass
class Item:
    gid: str
    name: str = ""
    href: str = ""
    type: str = ""
    shortcut: bool = False
    named: bool = False


@dataclass
class Found:
    name: str
    inventory: Inventory = field(default_factory=Inventory)
    folders: Dict[str, str] = field(default_factory=dict)  # ID -> path, for the next run
    targets: Dict[str, List[str]] = field(default_factory=dict)  # a shortcut's ID -> its target's address and name


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title, self.is_list, self.items = "", False, []  # type: str, bool, List[Item]
        self._text: Optional[List[str]] = None

    def handle_starttag(self, tag, attrs) -> None:
        a = {k: v or "" for k, v in attrs}
        classes = a.get("class", "").split()
        if tag == "title" and not self.is_list:
            self._text = []
        elif "flip-entries" in classes:
            self.is_list = True
        elif "flip-entry" in classes:
            self.items.append(Item(a.get("id", "").partition("entry-")[2]))
        elif self.items:
            item = self.items[-1]
            if tag == "a" and not item.href:
                item.href = a.get("href", "")
            elif tag == "img" and "/type/" in a.get("src", ""):
                item.type = a["src"].partition("/type/")[2]
            elif "drive-shortcut-icon" in classes:
                item.shortcut = True
            elif "flip-entry-title" in classes and not item.named:
                self._text = []

    def handle_data(self, data) -> None:
        if self._text is not None:
            self._text.append(data)

    def handle_endtag(self, tag) -> None:
        if self._text is None or tag not in ("title", "div"):
            return
        text, self._text = "".join(self._text), None
        if self.items:
            self.items[-1].name, self.items[-1].named = text, True
        else:
            self.title = text


def read(page: str) -> Tuple[str, List[Item]]:
    """The folder's name and what's in it. Raises FolderError rather than guess."""
    p = _Page()
    p.feed(page)
    p.close()
    if not p.is_list or any(not (google.ID_RE.match(i.gid) and i.named and i.href) for i in p.items):
        raise FolderError(CHANGED)
    return p.title, p.items


def breaks(c: str) -> bool:
    """Whether a character ends a line, somewhere, or controls a terminal."""
    return unicodedata.category(c) in ("Cc", "Zl", "Zp")


def ending(name: str) -> str:
    """The ending that tells what a file is, with its dot; empty for "Minutes v1.2" and "Meeting 1.5 notes"."""
    ext = split_ext(name)[1]
    return ext if re.fullmatch(r"\.(?=.*[A-Za-z])[\w+~-]{1,16}", ext) else ""


def clean(name: str) -> str:
    """A name from Google as one this computer can use. Drive allows any character, slashes too."""
    name = "".join("_" if c in "/\\" or breaks(c) else c for c in name).strip()
    if sys.platform == "win32":
        name = re.sub(r'[<>:"|?*]', "_", name).rstrip(". ")
        if re.match(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\.|$)", name):
            name = "_" + name
    base, ext = split_ext(name)
    if len(ext.encode("utf-8")) > 20:  # a sentence with a full stop in it, not an extension
        base, ext = name, ""
    room = LONGEST - len(ext.encode("utf-8"))
    name = base.encode("utf-8")[:room].decode("utf-8", "ignore").rstrip(". " if sys.platform == "win32" else " ") + ext
    if norm(name).endswith(fetch.PARTIAL):  # or it would be cleared away as half a download, or another's rest added to it
        name += "_"
    return "_" if name in ("", ".", "..") else name


def _get(http: fetch.Http, gid: str, key: str, wait: Callable[[float], None], page: str = PAGE, most: int = MOST,
         tries: Optional[int] = None) -> fetch.Response:
    waits = list(WAITS[:tries])
    while True:
        r = http.get(google.with_key(page + gid, key), {"Accept-Language": "en", **google.key_header(gid, key)}, most=most)
        slow = fetch.throttled(r)
        if not (slow or r.error and not r.final or r.status >= 500):
            return r
        if not waits:
            if slow:
                raise FolderError("Google asked to slow down before gdocout knew what's in the folder. "
                                  "Wait an hour or more and run the same command again.", throttled=True)
            raise FolderError(f"couldn't look into the folder: {r.error or f'Google answered {r.status}'}", offline=bool(r.error))
        pause = waits.pop(0)
        wait(pause if r.retry_after is None else min(60.0, r.retry_after))


def _refusal(r: fetch.Response, what: str = "folder") -> str:
    if r.error:
        return r.error
    if r.status in (401, 403) or "accounts.google." in r.final_url:
        return "it isn't shared with 'anyone with the link'"
    if r.status in (404, 410):
        return f"Google has no {what} with this ID"
    if r.status != 200:
        return f"Google answered {r.status}"
    return ""


def _page(http: fetch.Http, gid: str, key: str, wait: Callable[[float], None], tries: Optional[int] = None) -> Tuple[str, str, List[Item]]:
    """(why it can't be opened, the folder's name, what's in it)"""
    r = _get(http, gid, key, wait, tries=tries)
    why = _refusal(r)
    if why:
        return why, "", []
    if len(r.head) >= MOST:
        raise FolderError("this folder holds more files than gdocout can list")
    return ("", *read(r.head.decode("utf-8", "replace")))


def name_of(http: fetch.Http, link: Tuple[str, str], wait: Callable[[float], None] = time.sleep) -> str:
    why, name, _ = _page(http, *link, wait)
    if why:
        raise FolderError(f"The folder can't be opened: {why}.")
    return clean(name)


def _target(http: fetch.Http, item: Item, wait: Callable[[float], None], tries: Optional[int] = None) -> Tuple[str, List[str]]:
    """(why it can't be followed, [the address of what a shortcut leads to, its name])"""
    _, gid, key = google.parse_link(item.href) or ("", item.gid, "")
    r = _get(http, gid, key, wait, OPEN, 1 << 16, tries)
    why = _refusal(r, "file")
    if why:
        return ("what it leads to was deleted" if r.status in (404, 410) else
                "what it leads to isn't shared with 'anyone with the link'" if why.startswith("it isn't") else why), []
    if not google.folder_link(r.final_url) and (google.parse_link(r.final_url) or ("", gid))[1] == gid:
        return "it leads to something gdocout can't save", []
    name = re.search(r'<meta property="og:title" content="([^"]*)"', r.head.decode("utf-8", "replace"))
    return "", [r.final_url, html.unescape(name[1]) if name else ""]


def _entry(rel: str, item: Item) -> Entry:
    parsed = google.parse_link(item.href)
    kind, gid, key = parsed or ("", item.gid, "")
    if item.type.startswith(GOOGLE_TYPE):
        kind = kind or TYPE_KINDS.get(item.type[len(GOOGLE_TYPE):], "unknown")
    if not kind:
        return Entry(rel, "file", split_ext(rel.rsplit("/", 1)[-1])[1].lower(), gid=gid, key=key)
    e = Entry(rel, kind, STUBS.get(kind, ""), gid=gid, key=key)
    if not google.KINDS[kind].default:
        e.status, e.note = NO_FORMAT, google.KINDS[kind].why_none
    return e


class _Names:
    """Gives everything in the folder a path of its own, and the same one on every run.

    Drive lets several files in a folder have one name. If they were simply numbered in the order of a list, one that's
    deleted or added would move the others, and a copy would be replaced by another file's. So what had a path before
    keeps it, by its ID, and nobody else gets it, also not when the file is gone: its copy may be the last one.
    """

    def __init__(self, known: Dict[str, List[str]]):
        self.known = known
        self.used = {""}
        self.given: Set[str] = set()
        self.taken = {norm(name) for name in RESERVED_ROOT} | {norm(rel) for rels in known.values() for rel in rels}

    def before(self, gid: str, parent: str, name: str, ext: str) -> str:
        base, end = (name, ext) if ext else split_ext(name)
        same = re.compile(re.escape(parent + base) + r"(?: \(\d+\))?" + re.escape(end))
        rel = next((r for r in self.known.get(gid, ()) if same.fullmatch(r) and r not in self.used), "")
        self.used.add(rel)
        self.given.add(norm(rel))
        return rel

    def new(self, parent: str, name: str, ext: str) -> str:
        base, end = (name, ext) if ext else split_ext(name)
        n, rel = 1, f"{parent}{base}{end}"
        while norm(rel) in self.taken:
            n += 1
            rel = f"{parent}{base} ({n}){end}"
        self.taken.add(norm(rel))
        self.given.add(norm(rel))
        return rel

    def only_listed(self, parent: str, name: str) -> str:
        """For a shortcut that isn't followed. It gets no file, so it may have the name of one from an earlier run."""
        base, end = split_ext(name)
        n, rel = 1, parent + name
        while norm(rel) in self.given:
            n += 1
            rel = f"{parent}{base} ({n}){end}"
        self.taken.add(norm(rel))
        self.given.add(norm(rel))
        return rel


def look(http: fetch.Http, link: Tuple[str, str], say: Callable[[str], None] = lambda m: None,
         wait: Callable[[float], None] = time.sleep, cancelled: Callable[[], bool] = lambda: False,
         known: Optional[Dict[str, List[str]]] = None, follow: bool = True, targets: Optional[Dict[str, List[str]]] = None,
         ask_again: bool = False) -> Found:
    """Everything in the folder and the folders inside it, as the copy engine wants it. `known`: ID -> its paths so far.

    `follow`: also what its shortcuts lead to. Folders behind them come last, so that one which is in the folder anyway
    keeps its own place, and none is looked into twice, so that a shortcut back to where it came from ends there.
    `targets`: what is known about shortcuts from earlier runs; what this one learns is added at once. Where a shortcut
    leads never changes, but the key in its target's address can: `ask_again`.
    A shortcut Google has trouble with doesn't hold up the rest, unless what it leads to was copied before: then it would
    look as if that had gone.
    """
    known = known or {}
    found, last, names = Found("", targets={} if targets is None else targets), time.monotonic(), _Names(known)
    inv, seen, trouble = found.inventory, {link[0]: ""}, []  # type: Inventory, Dict[str, str], List[str]
    todo = [(link[0], link[1], "")]
    later: List[Tuple[str, str, str]] = []  # folders behind shortcuts

    def not_twice(gid: str, rel: str) -> None:
        inv.entries.append(Entry(rel, "file", "", status=LINK, note="the same folder as " + (
            f"{seen[gid]}, where its files are" if seen[gid] else "the one being copied") + "; not copied twice"))

    def tries() -> Optional[int]:
        return 1 if trouble else None  # when Google has trouble with many, they aren't all waited for

    def failed(rel: str, err: FolderError) -> Entry:
        if err.throttled or err.offline:
            raise err
        trouble.append(rel)
        why = str(err).replace("couldn't look into the folder: ", "").rstrip(".")
        return Entry(rel, "file", "", status=FAILED, facts={"was": {}},
                     note=f"a shortcut that couldn't be followed this time: {why}. Run gdocout again to try once more.")

    def leads_to(item: Item) -> str:
        """Find out where a shortcut leads, or return why that can't be known."""
        before = found.targets.get(item.gid)
        if before is None or ask_again:
            try:
                why, target = _target(http, item, wait, tries())
            except FolderError as err:
                if before is None or err.throttled or err.offline:
                    raise
                why, target = str(err), []
            if why and before is None:
                return why
            found.targets[item.gid] = before if why else target
        return ""

    def nearest() -> int:
        """Which of the folders behind shortcuts is next: with several shortcuts to one, that where its files are already."""
        def rank(i: int) -> int:
            gid, _, rel = later[i]
            return 0 if gid in seen or gid not in known or rel == known[gid][-1] else 1 if rel in known[gid] else 2
        return min(range(len(later)), key=rank)

    def report() -> None:
        nonlocal last
        if inv.entries and time.monotonic() - last > 5:
            say(f"found {count(len(inv.entries), 'file')} so far, {count(len(todo) + len(later), 'folder')} still to look into")
            last = time.monotonic()

    while (todo or later) and not cancelled():
        linked = not todo
        gid, key, folder = later.pop(nearest()) if linked else todo.pop(0)
        if linked and gid in seen:
            not_twice(gid, folder)
            continue
        try:
            why, title, items = _page(http, gid, key, wait, tries() if linked and gid not in known else None)
        except FolderError as err:
            if not linked:
                raise
            if gid in known:
                raise FolderError(f"{str(err).rstrip('.')}. It's the folder behind the shortcut {folder}.", err.throttled, err.offline) from None
            inv.entries.append(failed(folder, err))
            continue
        if linked and why:
            inv.entries.append(Entry(folder, "file", "", status=LINK, note=f"{SHORTCUT}: the folder can't be opened ({why})"))
            continue
        if linked:
            seen[gid] = folder
            inv.dirs.append(folder)
            found.folders[gid] = folder
        if not folder:
            if why:
                raise FolderError(f"The folder can't be opened: {why}.")
            found.name = clean(title)
        elif why:
            inv.entries.append(Entry(folder, "file", "", status=UNREADABLE, note=f"couldn't open this folder ({why})"))
        parent = folder + "/" if folder else ""
        listed: List[Tuple[Entry, str]] = []
        there = []  # (item, its ID, the folder it is, its entry otherwise, its name, the ending gdocout adds)
        for item in sorted(items, key=lambda i: (i.name, i.gid)):
            if cancelled():
                break
            report()
            name, inside = clean(item.name), google.folder_link(item.href)
            if item.type == GOOGLE_TYPE + "shortcut":
                item.shortcut = True
            if item.shortcut and not follow:
                inv.entries.append(Entry("", "file", "", status=LINK, note=f"{SHORTCUT}. {NOT_FOLLOWED}"))
                listed.append((inv.entries[-1], name))
                continue
            to = google.parse_link(item.href)
            if item.shortcut and not inside and to and (to[0] or to[1] != item.gid):
                item.type = ""  # the link is the target's already, as it always is for a folder
            elif item.shortcut and not inside:
                try:
                    why = leads_to(item)
                except FolderError as err:
                    there.append((item, "", None, failed(name, err), name, ""))
                    continue
                if why:
                    there.append((item, "", None, Entry("", "file", "", status=LINK, note=f"{SHORTCUT}: {why}"), name, ""))
                    continue
                item.href, real = found.targets[item.gid]
                item.type, inside = "", google.folder_link(item.href)
                end = ending(clean(real))
                if not inside and not google.parse_link(item.href)[0] and not name.lower().endswith(end.lower()):
                    name += end  # Drive lets a shortcut have any name, also one that doesn't say what it is
            if inside:
                there.append((item, inside[0], inside, None, name, ""))
            elif item.type == GOOGLE_TYPE + "folder":  # one with a link that can't be read; what's in it would be missing
                raise FolderError(CHANGED)
            else:
                e = _entry(parent + name, item)
                there.append((item, e.gid, None, e, name, e.ext if e.is_google else ""))
        paths = [names.before(gid, parent, name, ext) for _, gid, _, _, name, ext in there]
        for (item, gid, inside, e, name, ext), rel in zip(there, paths):
            rel = rel or names.new(parent, name, ext)
            if e:
                e.rel = rel
                inv.entries.append(e)
            elif item.shortcut:
                later.append((*inside, rel))
            elif gid in seen:
                not_twice(gid, rel)
            else:
                seen[gid] = rel
                inv.dirs.append(rel)
                found.folders[gid] = rel
                todo.append((*inside, rel))
        for e, name in listed:
            e.rel = names.only_listed(parent, name)
    return found
