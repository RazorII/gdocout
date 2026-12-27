"""Copy a whole offline Google Drive folder: inventory, copy, export, report.

Stages
1. Inventory (offline): every file gets a fate and a destination name; the
   selection rules (types, folders, names, a list) leave files out by choice.
2. Copy: ordinary files are streamed to the destination and checked by SHA-256.
3. Export: Google files are downloaded in their offline format(s), paced
   (pacing.py), validated (validate.py), and classified when Google refuses
   (fetch.py). Extra formats (a PDF next to the Word file) follow in a second
   pass, only for files whose main download worked.
4. Report: a self-contained HTML page with every file, plus a short summary.

The state file in DEST/.gdocout makes every stage resumable: a run that stops
(Ctrl-C, a closed laptop, Google saying no for too long, Stop in the GUI)
continues where it left off the next time the same command runs.

What's already in the copy is replaced only when it's provably gdocout's own and
unchanged. A file the user edited, or put there, stays; the new version goes
beside it. A copy that's gone is made again. For this, `facts` holds a few things
besides what a file is like: "last", what gdocout last put under this name (h:
SHA-256, s: size, t: time), kept while a newer version isn't there yet; "next",
the names and hashes of files about to be put in place, saved before that's done,
so a run killed right after it leaves nothing unknown; "beside", the files that
were left alone; "page", the hashes of the link page; "undated", for a page 0.1.3
left where it can't be read yet, the hash of its text without the date; "unsure",
that the page may be about another document than the one that has the name now;
"was", for a link, the record of the file that had its name before; and
"ro", that gdocout made the copy read-only because its original was.
"""

from __future__ import annotations

import errno
import hashlib
import html
import json
import os
import queue
import random
import re
import shutil
import sqlite3
import stat
import sys
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

from . import __version__, browser, fetch, google, inventory, placeholders, report, shared, validate
from .fetch import NO_ROOM
from .inventory import REPORT_NAME, STATE_DIR
from .model import (
    CONVERTED, COPIED, DONE, DOWNLOAD_OFF, EXPLAIN, FAILED, IGNORED, LABELS, LINK, LINKED_FOLDER, NO_FORMAT,
    NOT_ON_DISK, NOT_SHARED, PENDING, RECHECK, SKIPPED, SOURCE_GONE, UNREADABLE, Entry, count,
)
from .pacing import OK, THROTTLE, TRANSIENT, Pacer
from .selection import Selection, census
from .state import State

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_THROTTLED = 5
EXIT_INTERRUPTED = 130

ATTENTION = ["download_off", "not_shared", "not_found", "no_offline_format", "not_on_disk", "unreadable", "link", "failed", "pending",
             "source_gone"]
FOLDER_HERE = "A folder already has this name, so the file is beside it: {}."
FOLDER_MOVED = "The name of a folder was already taken in the copy, so this file is in {}."
LEFT_ALONE = "The file that was here was changed or isn't gdocout's, so it stays as it is. The new version is beside it: {}."
OLDER = "It changed since the last copy, but only a placeholder is on this computer. The copy still holds the older version."
STOPPED_BY_HAND = "Stopped by hand. Everything finished so far is saved; run the same command again to continue."
NOT_ALLOWED = (errno.EACCES, errno.EPERM, errno.EROFS)
TOO_LONG = (errno.ENAMETOOLONG, errno.ENOENT)  # Windows says the second; the names come from a shared folder
LONGEST = 32_000 if os.name == "nt" else 0  # Python itself refuses paths over 32,767 there, and not with an OSError
EXPORTS_PER_MINUTE = 140  # measured 2026-10-24 end to end on 200 files, slow start included (8 at once peaks near 220)


class RunError(Exception):
    """A problem with the request itself (paths, permissions, a mismatched earlier run). Exit code 2."""
    code = EXIT_USAGE


class DiskFull(RunError):
    """Nothing more fits into the destination. What's done counts, so the exit code is 1."""
    code = EXIT_FAILED

    def __init__(self) -> None:
        super().__init__("The destination ran out of space. Free some up, then run the same command again to continue.")


class _Blocked(RunError):
    """gdocout may not write there. Where it's about one file, only that file fails."""


@dataclass
class Options:
    source: Union[Path, str]  # a folder on this computer, or the link of a shared Google Drive folder
    dest: Path
    flat: bool = False
    formats: Dict[str, List[str]] = field(default_factory=dict)  # kind -> formats, main one first
    selection: Selection = field(default_factory=Selection)
    limit: Optional[int] = None  # export at most this many Google files this run
    max_workers: int = 8
    start_workers: int = 2
    recheck: bool = False  # ask Google again about files that were refused before
    links: bool = True  # leave a small .html link page where a Google file couldn't be saved
    fetch_placeholders: bool = False  # ask Google Drive for ordinary files that are only placeholders, too
    browser: Optional[str] = None  # "default", "chrome", …: download refused files through the user's signed-in browser
    account: str = ""  # for a shared folder and `browser`: the Google account that can open the files
    # where that browser saves downloads; unset, it's found by itself for Chrome, Edge and Brave, named above or the
    # default. Otherwise it's the system's downloads folder.
    downloads: Optional[Path] = None
    browser_timeout: float = 60.0  # seconds to wait for each browser download
    opener: Optional[Callable[[str, bool], None]] = None  # opens a URL in the browser; tests replace it
    retries: int = 3
    speed: Optional[float] = None  # bytes a second, for all downloads together; the browser's aren't slowed
    follow: bool = True  # in a shared folder: also what its shortcuts lead to
    retry_wait: float = 1.0  # scales the jittered wait before retrying a network error; tests use 0
    http: Optional[fetch.Http] = None
    pacer: Optional[Pacer] = None
    cancel: Optional[threading.Event] = None  # set it to stop the run cleanly (the GUI's Stop button)
    say: Callable[[str], None] = lambda m: print(m, file=sys.stderr, flush=True)
    progress: Optional[Callable[[Dict[str, object]], None]] = None  # live numbers, for the GUI
    progress_every: float = 0.0  # seconds between progress lines; 0 = 5 s on a terminal, 30 s otherwise


@dataclass
class RunResult:
    code: int
    summary: Dict[str, object]


def permission_help(path: Path) -> str:
    if sys.platform == "darwin":
        where = "Google Drive" if "CloudStorage" in str(path) else "this location"
        return (
            f"macOS isn't letting this app read {path}. In System Settings → Privacy & Security, allow the app that runs "
            f"gdocout (Terminal, Claude, …) to read {where}: under Files and Folders, or with Full Disk Access. "
            "Then quit and reopen that app and try again."
        )
    if os.name == "nt":
        return f"Windows refused access to {path}. Check that your account can open that folder, then try again."
    return f"Permission denied for {path}. Check that your account can read that folder, then try again."


def _readable_dir(path: Path, what: str) -> None:
    try:
        next(os.scandir(path), None)
    except PermissionError:
        raise RunError(permission_help(path)) from None
    except FileNotFoundError:
        raise RunError(f"{path} doesn't exist.") from None
    except NotADirectoryError:
        raise RunError(f"{path} isn't a folder.") from None


VOLUMES = Path("/Volumes")  # where a Mac puts every drive that's connected


def check_drive(dst: Path) -> None:
    """On a Mac, a drive that isn't connected has no folder there, and making one would only hide that."""
    drive = next((p for p in (dst, *dst.parents) if p.parent == VOLUMES), None)
    if sys.platform == "darwin" and drive and not os.path.lexists(drive):
        raise RunError(f"{drive} isn't there. Connect the drive, then run the same command again.")


def check_paths(source: Path, dest: Path) -> Tuple[Path, Path]:
    src = source.expanduser().resolve()
    dst = dest.expanduser().resolve()
    if not src.is_dir():
        raise RunError(f"{source} isn't a folder.")
    _readable_dir(src, "source")
    if dst == src or src in dst.parents:
        raise RunError("The destination can't be inside the folder being copied. Choose a folder somewhere else.")
    if dst in src.parents:
        raise RunError("The destination can't contain the folder being copied. Choose a separate, empty folder.")
    return src, check_dest(dest)


def check_dest(dest: Path) -> Path:
    """The destination, if a copy can go there: a new or empty folder, or one gdocout copied into before."""
    dst = dest.expanduser().resolve()
    if os.path.exists(dst) and not os.path.isdir(dst):
        raise RunError(f"{dest} exists and isn't a folder.")
    check_drive(dst)
    above = next((p for p in dst.parents if os.path.lexists(p)), None)
    if above and not os.path.isdir(above):
        raise RunError(f"{above} exists and isn't a folder.")
    state_db = dst / STATE_DIR / "state.db"
    try:
        os.lstat(state_db)
        continued = True
    except PermissionError as err:
        raise RunError(_closed(state_db.parent, err.strerror)) from None
    except OSError:
        continued = False
    if os.path.exists(dst) and not continued:
        try:
            others = [p.name for p in dst.iterdir() if p.name not in (".DS_Store", "desktop.ini", "Thumbs.db")]
        except PermissionError:
            raise RunError(permission_help(dst)) from None
        if others:
            raise RunError(
                f"{dest} isn't empty. Choose an empty folder (gdocout creates it if it doesn't exist), "
                "or a folder gdocout copied into before, to continue that run."
            )
    return dst


def look_online(http: fetch.Http, link: Tuple[str, str], **kw) -> shared.Found:
    try:
        return shared.look(http, link, **kw)
    except shared.FolderError as err:
        failed = RunError(str(err))
        failed.code = EXIT_THROTTLED if err.throttled else EXIT_FAILED
        raise failed from None


def _apply_selection(entries, sel: Selection) -> None:
    """Leave files out by choice. Runs after names are handed out, so a file left out
    now keeps its name for the run that includes it later."""
    if not sel.active:
        return
    for e in entries:
        if e.status in (IGNORED, SOURCE_GONE) or e.status in DONE:
            continue
        why = sel.why_left_out(e)
        if why:
            e.status, e.note = SKIPPED, why[0].upper() + why[1:] + "."


def scan(source: Union[Path, str], flat: bool = False, formats: Optional[Dict[str, List[str]]] = None,
         selection: Optional[Selection] = None, http: Optional[fetch.Http] = None, follow: bool = True, files: bool = False) -> Dict[str, object]:
    """What a copy would do. `files`: with a list of every file in it."""
    link = _as_link(source)
    if link:
        src: object = google.folder_url(link[0])
        found = look_online(http or fetch.Http(), link, say=lambda m: print(m, file=sys.stderr, flush=True), follow=follow)
        inv, name = found.inventory, found.name
    else:
        name = ""
        src = Path(source).expanduser().resolve()
        if not src.is_dir():
            raise RunError(f"{source} isn't a folder.")
        _readable_dir(src, "source")
        inv = inventory.walk(src)
    for e in inv.entries:
        inventory.count_as_here(e)
    what_is_there = census(inv.entries)
    inventory.allocate(inv.entries, inv.dirs, flat, formats or {})
    _apply_selection(inv.entries, selection or Selection())
    s = inventory.summary(inv.entries)
    n = s["to_export"] + s["to_download"]
    extra = sum(1 for e in inv.entries if e.status == PENDING for _ in e.extra)
    minutes = (n + extra) / EXPORTS_PER_MINUTE
    s.update(
        version=__version__,
        source=str(src),
        name=name,
        folders=len(inv.dirs),
        layout="one folder" if flat else "folder structure kept",
        selection=(selection or Selection()).as_text(),
        extra_downloads=extra,
        renamed=sum(1 for e in inv.entries if e.renamed and e.status == PENDING),
        estimate_minutes=round(minutes, 1),
        estimate_note=(
            f"About {max(1, round(minutes))} min for {count(n + extra, 'Google download')} at the pace measured "
            "on 2026-10-24 (about 140 a minute including the slow start); longer for big files, "
            "or if Google slows this connection down."
        ) if n + extra else "No Google files to download.",
        attention=_attention(inv.entries, skip=(PENDING,)),
        labels={k: LABELS[k] for k in s["by_status"]},
        census=what_is_there,
    )
    if files:
        s["list"] = [{"path": e.rel, "link": _address(e), "type": e.kind if e.is_google else "file", "status": e.status, "note": e.note}
                     for e in sorted(inv.entries, key=lambda e: e.rel)]
    return s


def _address(e: Entry) -> str:
    """The link to one file, as `gdocout link` takes it; empty for a file that's only on this computer."""
    if not e.gid:
        return ""
    if e.is_google:
        return google.view_url(google.KINDS[e.kind], e.gid, e.key) or google.open_url(e.gid, e.key)
    return google.with_key(f"https://drive.google.com/file/d/{e.gid}/view", e.key)


def _as_link(source: Union[Path, str]) -> Optional[Tuple[str, str]]:
    """The folder's ID and key if the source is a link, None if it's a folder on this computer."""
    link = google.folder_link(source) if isinstance(source, str) else None
    if not link and isinstance(source, str) and "://" in source:
        raise RunError(f"{source} isn't a link to a Google Drive folder. For the link of a single file, use: gdocout link")
    return link


def check(source: Union[Path, str], dest: Path) -> Tuple[Union[Path, str], Path, Optional[Tuple[str, str]]]:
    """(source, destination, the folder's ID and key if the source is a link)"""
    link = _as_link(source)
    if link:
        return google.folder_url(link[0]), check_dest(dest), link
    return (*check_paths(Path(source), dest), None)


def copy_library(opts: Options) -> RunResult:
    src, dst, link = check(opts.source, opts.dest)
    try:
        _ready(dst / REPORT_NAME)  # without the report no run can end well, so this is found out first
    except OSError as err:
        raise DiskFull() if err.errno in NO_ROOM else RunError(f"couldn't create {opts.dest} ({err.strerror or err})") from None
    db, state = dst / STATE_DIR / "state.db", None
    try:
        state = State(db)
        prev_source = state.get("source")
        if prev_source and prev_source != str(src):
            raise RunError(f"{opts.dest} holds a copy of a different folder ({prev_source}). Choose another destination.")
        prev_flat = state.get("flat")
        if prev_flat is not None and (prev_flat == "true") != opts.flat:
            raise RunError(
                f"{opts.dest} was started with {'all files in one folder' if prev_flat == 'true' else 'the folder structure kept'}. "
                "Continue it the same way, or choose a new destination."
            )
        state.set("source", str(src))
        state.set("flat", "true" if opts.flat else "false")
        state.set("version", __version__)
        if not state.get("started"):
            state.set("started", time.strftime("%Y-%m-%d %H:%M:%S"))
        state.commit()  # looking through the folder can take a while, and until then nobody else could write to the record
        return _Run(opts, src, dst, state, link).go()
    except sqlite3.Error as err:
        raise saving_failed(db, err) from None
    except OSError as err:
        if err.errno in NO_ROOM:
            raise DiskFull() from None
        raise
    finally:
        if state:
            state.close()


class _Run:
    def __init__(self, opts: Options, src: Union[Path, str], dst: Path, state: State, link: Optional[Tuple[str, str]] = None):
        self.o, self.src, self.dst, self.state = opts, src, dst, state
        self.link = link  # (ID, resource key) of a shared folder; `src` is then its address, not a path
        self.http = opts.http or fetch.Http(speed=opts.speed)
        self.pacer = opts.pacer or Pacer(start=opts.start_workers, maximum=opts.max_workers)
        self.cancel = opts.cancel or threading.Event()
        self.counts: Counter = Counter()
        self.extra_counts: Counter = Counter()
        self.t0 = time.monotonic()
        self.export_seconds = 0.0
        self.exported = 0
        self.stopped = ""
        self.not_delivered = 0  # placeholders gdocout asked Google Drive for in vain
        self.lock = threading.Lock()  # for `names`: downloads run at the same time
        self.names: Set[str] = set()
        # Folder -> where it is in the copy, for those that couldn't have their own name.
        self.moved: Dict[str, str] = state.get_dict("moved")
        # Link pages that have to go, but are in a folder that's closed at the moment, and what's known about them.
        self.old_pages: Dict[str, Dict[str, object]] = state.get_dict("old_pages")
        self.every = opts.progress_every or (5.0 if sys.stderr.isatty() else 30.0)
        self.live: Dict[str, object] = {"stage": "looking", "done": 0, "total": 0}
        self.said: Set[str] = set()

    def _progress(self, **kw) -> None:
        self.live.update(kw)
        self.live["workers"] = self.pacer.allowed
        self.live["paused"] = self.pacer.paused
        if self.o.progress:
            try:
                self.o.progress(dict(self.live))
            except Exception:
                pass

    def _say_once(self, message: str) -> None:
        if message not in self.said:
            self.said.add(message)
            self.o.say(message)

    # -- stages -------------------------------------------------------------
    def go(self) -> RunResult:
        o = self.o
        o.say(f"gdocout {__version__}: looking through {self.src} …")
        self._progress(stage="looking")
        entries = self._inventory()
        self._sweep_partials(entries)
        self._mirror_folders()
        code = EXIT_OK
        try:
            self._copy_stage(entries)
            self._export_stage(entries)
            if o.browser:
                self._browser_stage(entries)
        except KeyboardInterrupt:
            self.pacer.stop("interrupted")
            self.stopped = STOPPED_BY_HAND
            code = EXIT_INTERRUPTED
        except DiskFull as e:
            self.stopped = str(e)
            code = EXIT_FAILED
        finally:
            trouble = self._save_all(entries)
        try:
            if trouble:
                raise trouble
            if self.cancel.is_set() and not self.stopped:
                self.stopped = "Stopped from the window. Everything finished so far is saved; start it again to continue."
                code = EXIT_INTERRUPTED
            if self.pacer.stopped and self.pacer.stop_reason and not self.stopped:
                self.stopped = self.pacer.stop_reason
                code = EXIT_THROTTLED
            summary = self._summary(entries)
            self.state.set("summary", summary)  # first, so that `gdocout report` has it if the report can't be written now
            self.state.commit()
            self._write_report(entries, summary)
        except (RunError, sqlite3.Error) as err:
            err = saving_failed(self.state.path, err)
            if code == EXIT_INTERRUPTED:  # whoever pressed Ctrl-C hears about the trouble, and the exit code still says it
                err.code = code
            raise err from None
        if code == EXIT_OK and (summary["counts"].get(FAILED) or summary["extra_formats"].get(FAILED) or self.not_delivered):
            code = EXIT_FAILED
        self._progress(stage="done", code=code)
        return RunResult(code, summary)

    def _save_all(self, entries: Dict[str, Entry]) -> Optional[RunError]:
        """Save what the run did. What goes wrong here is returned, not raised: that would hide why the run ended."""
        trouble = None
        if self.o.links:
            try:
                self._write_links(entries)
            except (RunError, sqlite3.Error, OSError) as err:
                trouble = saving_failed(self.state.path, err)
        try:
            self.state.save(entries.values())
            self.state.set("finished" if not self.stopped else "stopped", time.strftime("%Y-%m-%d %H:%M:%S"))
            self.state.commit()
        except sqlite3.Error as err:
            trouble = saving_failed(self.state.path, err)
        return trouble

    def _write_report(self, entries: Dict[str, Entry], summary: Dict[str, object]) -> None:
        path = self.dst / REPORT_NAME
        try:
            fetch.unhide(report.write(path, list(entries.values()), summary))
        except OSError as err:
            raise saving_failed(path, err) from None
        _write_manifest(self.dst / STATE_DIR, list(entries.values()), summary)

    def _look_online(self) -> inventory.Inventory:
        folders = self.state.get_dict("folders")  # ID -> every path it had
        known: Dict[str, List[str]] = {gid: list(rels) for gid, rels in folders.items()}
        for e in self.state.load().values():
            gid = e.gid or (e.facts.get("was") or {}).get("gid")  # a shortcut may have the name now, but the copy is still there
            if gid:
                known.setdefault(gid, []).append(e.rel)
        targets = self.state.get_dict("targets")
        try:
            found = look_online(self.http, self.link, say=self.o.say, cancelled=self.cancel.is_set, known=known, follow=self.o.follow,
                                targets=targets, ask_again=self.o.recheck)
        finally:  # what is known by now needn't be asked again, also when Google wants a rest
            self.state.set("targets", targets)
            self.state.commit()
        if self.cancel.is_set():  # the list isn't complete, and what isn't on it would count as gone
            stop = RunError("Stopped before gdocout knew what's in the folder. Start it again to continue.")
            stop.code = EXIT_INTERRUPTED
            raise stop
        if LONGEST and not self.o.flat:
            for rel in (*found.inventory.dirs, *(e.rel for e in found.inventory.entries)):
                if len(str(self.dst / rel)) > LONGEST:
                    raise RunError(f"Folders inside folders make a path here that's too long for Windows: {rel[:80]}… "
                                   "With --flat and a new destination, all files go into one folder.")
        for gid, rel in found.folders.items():
            folders[gid] = [*(r for r in folders.get(gid, ()) if r != rel), rel]
        self.state.set("folders", folders)
        return found.inventory

    def _inventory(self) -> Dict[str, Entry]:
        inv = self._look_online() if self.link else inventory.walk(self.src)
        old = self.state.load()
        new = {e.rel: e for e in inv.entries}
        gone = set(old) - set(new)
        for rel, prev in list(old.items()):
            if "was" in prev.facts and (rel in gone or new[rel].status != LINK):  # a link no longer: the file from before goes on
                old.pop(rel)
                if prev.facts["was"]:
                    old[rel] = Entry(**prev.facts["was"])
        self.dirs = inv.dirs
        self._move_folders([*old.values(), *inv.entries])
        merged: Dict[str, Entry] = {}
        for rel, e in new.items():
            prev = old.get(rel)
            if prev is not None:
                self._take_back(prev)
                self._move(prev)  # from here on it has the names of this run, and only a file under those counts as done
                if prev.link_rel:
                    self._know_page(prev)
            if e.status == LINK:
                e.facts["was"] = {}
                if prev is not None and _names(prev):
                    e.facts["was"] = prev.facts.get("was") or asdict(prev)
                    self._same_page(e, prev)
                merged[rel] = e
                continue
            if prev is not None and e.status in (NOT_ON_DISK, UNREADABLE) and (not e.is_google or e.kind == "unknown" and prev.out_rel):
                e.kind = prev.kind  # it couldn't be looked into, so it still counts as what it was
            if prev is not None and prev.link_rel and not e.gid and (prev.kind != e.kind or _looks_changed(e, prev)):
                prev.facts["unsure"] = True
            if prev is None or not prev.out_rel or prev.kind != e.kind:
                if prev is not None:
                    self._same_page(e, prev)  # a link page left last time stays ours
                merged[rel] = e
                continue
            if e.status == NOT_ON_DISK:  # a placeholder tells its size and its date at most
                changed = _looks_changed(e, prev)
            elif e.status == UNREADABLE and not e.mtime:  # nothing is known about it
                changed = False
            else:
                changed = (prev.size, prev.mtime) != (e.size, e.mtime) or (e.status == PENDING and prev.gid != e.gid)
            if prev.status == SOURCE_GONE and prev.out_size is not None and not changed:  # it was away for a while
                prev.status, prev.note = (CONVERTED if prev.is_google else COPIED), ""
                self._see_extras(prev)
            # Copied before, and only a placeholder or unreadable since: the copy stands, as long as it's there.
            keep = prev.status in DONE and not changed and self._there(prev.out_rel) and e.status in (PENDING, NOT_ON_DISK, UNREADABLE)
            keep = keep or (prev.status in RECHECK and not self.o.recheck and not changed and e.status in (PENDING, NOT_ON_DISK))
            merged[rel] = prev if keep else self._take_over(e, prev, changed)
            if keep:
                self._look_after(prev)
        for rel, prev in old.items():
            if rel not in new and (prev.status != IGNORED or _names(prev)):  # 0.1.5 called links that too, whatever they had been
                if prev.link_rel:
                    self._know_page(prev)
                prev.status, prev.note = SOURCE_GONE, "It was in the folder during an earlier run, but isn't any more."
                self._see_extras(prev)
                merged[rel] = prev
        if self.o.account:
            for e in merged.values():
                e.account = self.o.account
        self._fetch_placeholders(merged)
        self._note_older(merged.values())
        self._allocate(merged.values())
        _apply_selection(merged.values(), self.o.selection)
        self.state.set("moved", self.moved)
        self.state.forget(rel for rel in gone if rel not in merged)  # or `gdocout report` would still list them
        self.state.save(merged.values())
        self.state.commit()
        s = inventory.summary(merged.values())
        extra = sum(1 for e in merged.values() for x in e.extra.values() if x.get("st") in (PENDING, FAILED))
        self.o.say(
            f"{count(s['files'], 'file')}: "
            + (f"{count(s['to_download'], 'ordinary file')} to download, " if self.link else f"{s['to_copy']} to copy ({_size(s['to_copy_bytes'])}), ") +
            f"{count(s['to_export'], 'Google file')} to download" + (f" (+{count(extra, 'extra format')})" if extra else "") + ", "
            f"{sum(v for k, v in s['by_status'].items() if k in DONE)} done in an earlier run, "
            f"{s['by_status'].get(SKIPPED, 0)} left out by choice, "
            f"{sum(v for k, v in s['by_status'].items() if k not in DONE and k not in (PENDING, SKIPPED))} set aside "
            "(system files, shortcuts that aren't followed, types with no offline format, placeholders, unreadable, or refused before)."
        )
        return merged

    def _allocate(self, entries) -> None:
        """Hand out the names that are missing."""
        entries = list(entries)
        taken = []
        own = {inventory.norm(there): d for d, there in self.moved.items()}  # what it's called in the copy -> its own name
        for n in (*self.names, *(n for e in entries for n in _names(e))):
            parent, _, leaf = n.rpartition("/")
            taken.append(f"{own.get(inventory.norm(parent), parent)}/{leaf}")
        inventory.allocate(entries, [*self.dirs, *self.moved.values()], self.o.flat, self.o.formats, taken_before=taken)
        for e in entries:
            if e.status != SOURCE_GONE:
                self._move(e)
        self.names |= {inventory.norm(n) for n in (REPORT_NAME, STATE_DIR, *self.dirs, *self.moved.values())}
        self.names |= {inventory.norm(n) for e in entries for n in _names(e)}
        for e in entries:  # no name given out later in this run is that of an ordinary file that isn't here yet
            if e.status == NOT_ON_DISK and not e.is_google and not e.out_rel:
                folder = "" if self.o.flat else self.moved.get(e.parent, e.parent)
                self.names.add(inventory.norm(f"{folder}/{e.name}" if folder else e.name))

    # -- a folder whose name a file has -------------------------------------
    def _move_folders(self, entries) -> None:
        """Where a file in the copy has the name a folder needs, the folder gets another one, and keeps it. That's also
        while the original isn't a folder: it may be one again, and then its files are still there. If that place was gone
        for a while, or an older version forgot it, the files that are back in it tell."""
        before, here = self.moved, set(self.dirs)
        self.moved = {d: there for d, there in before.items() if d not in here and self._folder_there(there)}
        if self.o.flat:
            return
        used = {inventory.norm(n) for n in (*self.dirs, *before.values(), *(e.rel for e in entries), *(n for e in entries for n in _names(e)))}
        taken = {inventory.norm(n) for n in (*self.dirs, *before.values())}
        found = {d: there for d, there in self._places_of_files(entries).items() if inventory.norm(there) not in taken}
        at_home: Set[str] = set()  # the folders that have a file under their own name
        for name in (n for e in entries for n in _names(e)) if found else ():
            d = name.rpartition("/")[0]
            if d not in at_home and self._there(name):
                while d and d not in at_home:
                    at_home.add(d)
                    d = d.rpartition("/")[0]
        found = {d: there for d, there in found.items() if d not in at_home}
        for d in sorted(self.dirs):
            parent, _, leaf = d.rpartition("/")
            home = f"{self.moved.get(parent, parent)}/{leaf}" if parent else leaf
            there, n = before.get(d) or found.get(d, home), 2
            if there.rpartition("/")[0] != home.rpartition("/")[0]:  # the folder around it has moved since
                there = home
            path = self.dst / there  # one that can't be seen now is no reason to move the folder
            blocked = os.path.lexists(path) and not os.path.isdir(path) or inventory.norm(there) in map(inventory.norm, self.moved.values())
            while blocked:
                there, n = f"{home} ({n})", n + 1
                blocked = os.path.lexists(self.dst / there) or inventory.norm(there) in used
            if there != d:
                self.moved[d] = there
                used.add(inventory.norm(there))

    def _places_of_files(self, entries) -> Dict[str, str]:
        """Folder -> where the names of its files say it is, if it isn't under its own name and one of them is there."""
        found: Dict[str, str] = {}
        for e in entries:
            for name in _names(e):
                d, there = e.parent, name.rpartition("/")[0]
                if d != there and self._there(name):
                    while d != there:  # the folder around it may be the one that has another name
                        found.setdefault(d, there)
                        d, there = d.rpartition("/")[0], there.rpartition("/")[0]
        return found

    def _folder_there(self, rel: str) -> bool:
        path = self.dst / rel
        return os.path.isdir(path) or not os.path.lexists(path) and not _gone(path)  # in a closed folder it can't be seen

    def _move(self, e: Entry) -> None:
        """Bring the names of a file into the folder it has in the copy."""
        if self.o.flat or not e.parent:
            return

        def moved(rel: str) -> str:
            return f"{self.moved.get(e.parent, e.parent)}/{rel.rsplit('/', 1)[-1]}" if rel else rel

        e.out_rel, e.link_rel = moved(e.out_rel), moved(e.link_rel)
        for x in e.extra.values():
            x["o"] = moved(x["o"])

    # -- what an earlier run left -------------------------------------------
    def _there(self, rel: str) -> bool:
        return bool(rel) and not _gone(self.dst / rel) and not os.path.isdir(self.dst / rel)

    def _evidence(self, rel: str, facts: Dict[str, object], size: Optional[int], mtime: float) -> Dict[str, object]:
        """What to remember about the file under a name while its next version isn't there yet."""
        out: Dict[str, object] = {}
        last = facts.get("last")
        if self._there(rel):  # for a file that's gone there's nothing to recognise
            if "sha256" in facts or size is not None:  # 0.1.3 kept no hash of converted files
                last = {"h": facts.get("sha256") or "", "s": size, "t": mtime, **({"ro": True} if facts.get("ro") else {})}
            if last:
                out["last"] = last
        maybe = [x for x in facts.get("next") or [] if self._there(x[0])]
        if maybe:
            out["next"] = maybe
        beside = [r for r in facts.get("beside") or [] if not _gone(self.dst / r)]
        if beside:
            out["beside"] = beside
        return out

    def _take_over(self, e: Entry, prev: Entry, changed: bool) -> Entry:
        """Do a file again, under the names it already had and knowing what's there under them."""
        newer = changed or bool(e.mtime and e.mtime != prev.mtime)  # a placeholder's time tells it too
        e.out_rel, e.fmt, e.renamed = prev.out_rel, prev.fmt, prev.renamed
        e.facts = self._evidence(prev.out_rel, prev.facts, prev.out_size, prev.mtime)
        self._same_page(e, prev)
        if not changed and not e.gid:  # couldn't be read this time
            e.gid, e.key, e.account, e.size = prev.gid, prev.key, prev.account, e.size or prev.size
        e.extra = prev.extra
        for f, x in list(e.extra.items()):
            if newer and self._there(x["o"]):
                e.extra[f] = self._again(x, prev.mtime)
        self._look_after_extras(e, prev.mtime)
        self._only_what_is_asked_for(e)
        return e

    def _only_what_is_asked_for(self, e: Entry) -> None:
        """A main file that's gone is made again only in a format this run asks for. Otherwise another format takes its
        place, first of all one that's there."""
        wanted = inventory.wanted_formats(google.KINDS[e.kind], self.o.formats) if e.is_google else []
        if not wanted or not e.out_rel or e.fmt in wanted or self._there(e.out_rel):
            return
        f = min(e.extra, key=lambda f: (not self._there(e.extra[f]["o"]), wanted.index(f) if f in wanted else len(wanted)), default="")
        x = e.extra.pop(f, {"o": ""})
        before = replace(e)
        e.fmt, e.out_rel, e.facts = f, x["o"], x.get("f") or {}
        self._same_page(e, before)
        self._renamed(e)
        if x.get("st") == CONVERTED:  # it's there, and up to date
            e.status, e.note, e.out_size, e.warnings = CONVERTED, "", x.get("s"), x.get("w") or []

    def _renamed(self, e: Entry) -> None:
        e.renamed = e.out_rel.rsplit("/", 1)[-1] != (f"{inventory.google_base(e)}.{e.fmt}" if e.is_google else e.name)

    def _take_back(self, e: Entry) -> None:
        """Where the user put the new version over the file that was left alone, that name is gdocout's again."""
        for x, rel, facts in ((None, e.out_rel, e.facts), *((x, x["o"], x.get("f") or {}) for x in e.extra.values())):
            hashes = [h for h in (facts.get("sha256") or (facts.get("last") or {}).get("h"),) if h]
            for r in facts.get("beside") or []:
                try:
                    ours = hashes and _is_ours(self.dst / r, hashes)
                except OSError:  # its folder is closed at the moment, so it stays as it was
                    continue
                if ours:
                    facts["beside"] = [b for b in facts["beside"] if b != r]
                    if x is None:
                        e.out_rel = r
                        self._renamed(e)
                    else:
                        x["o"] = r
                    break

    def _same_page(self, e: Entry, prev: Entry) -> None:
        e.link_rel = prev.link_rel
        for k in PAGE_FACTS:
            if k in prev.facts and not (k == "unsure" and e.gid):  # with an ID, the page itself tells
                e.facts[k] = prev.facts[k]

    def _know_page(self, e: Entry) -> None:
        """Note the hashes a file's link page can have if nobody changed it. 0.1.3 noted none: its page has to say what it
        said then, but for the version and the date. As long as its folder is closed, that has to wait."""
        if "page" in e.facts:
            return
        if "undated" not in e.facts:
            e.facts["undated"] = _text_hash(_undated(_link_page(e))) if e.status in LINK_FOR and e.gid else ""
        hashes = self._hashes_of_undated(e.link_rel, e.facts["undated"])
        if hashes is not None:
            e.facts["page"] = hashes
            del e.facts["undated"]

    def _hashes_of_undated(self, rel: str, undated: object) -> Optional[List[str]]:
        """The hash of a page if it says this, but for the version and the date; None if it can't be read at the moment."""
        try:
            data = (self.dst / rel).read_bytes()
        except OSError as err:
            return None if err.errno in NOT_ALLOWED else []
        same = _text_hash(_undated(data.decode("utf-8", "replace"))) == undated
        return [hashlib.sha256(data).hexdigest()] if same else []

    def _again(self, x: Dict[str, object], mtime: float) -> Dict[str, object]:
        return {"o": x["o"], "st": PENDING, "f": self._evidence(x["o"], x.get("f") or {}, x.get("s"), mtime)}

    def _look_after_extras(self, e: Entry, mtime: float) -> None:
        """Extra formats that are gone, or were passed over, come back if this run asks for them."""
        wanted = inventory.wanted_formats(google.KINDS[e.kind], self.o.formats) if e.is_google else []
        for f, x in list(e.extra.items()):
            st = x.get("st")
            there = self._there(x["o"])
            if (st == CONVERTED and there) or (st in (PENDING, FAILED) and (there or f in wanted)):
                continue
            if st in RECHECK and e.status in (CONVERTED, *RECHECK) and not self.o.recheck:
                continue
            if f in wanted or there:  # one that's there was passed over while a newer version was due: it doesn't stay old
                e.extra[f] = self._again(x, mtime)
            elif not there:
                del e.extra[f]

    def _see_extras(self, e: Entry) -> None:
        """While an original is away nothing is done again, so an extra format counts as done only as long as it's there."""
        for x in e.extra.values():
            if x.get("st") in (CONVERTED, SOURCE_GONE) and x.get("s") is not None:
                x["st"] = CONVERTED if self._there(x["o"]) else SOURCE_GONE

    def _look_after(self, e: Entry) -> None:
        """A finished file that stays as it is: its extra formats, and whether what was left alone is still there."""
        self._look_after_extras(e, e.mtime)
        for facts in (e.facts, *(x.get("f") or {} for x in e.extra.values())):
            if facts.get("beside"):
                facts["beside"] = [r for r in facts["beside"] if not _gone(self.dst / r)]
        self._note_missing_hashes(e)
        self._note_left_alone(e)

    def _note_missing_hashes(self, e: Entry) -> None:
        """0.1.3 kept no hash of converted files. The first time one is found with its size and time, it gets one, so
        that from then on an edit that keeps both is seen too."""
        if e.status != CONVERTED:
            return
        for facts, rel, size in ((e.facts, e.out_rel, e.out_size),
                                 *((x.setdefault("f", {}), x["o"], x.get("s")) for x in e.extra.values() if x.get("st") == CONVERTED)):
            if "sha256" in facts or size is None:
                continue
            try:
                st = os.lstat(self.dst / rel)
                if inventory.is_placeholder(st):  # the copy is in a cloud folder; reading it would download it
                    continue
                if stat.S_ISREG(st.st_mode) and st.st_size == size and _near(st.st_mtime, e.mtime):
                    facts["sha256"] = _sha256(self.dst / rel)
            except OSError:
                pass

    def _note_left_alone(self, e: Entry) -> None:
        """Say in the file's note what was left alone, as long as it's there. It's always the last part of the note."""
        for text in (FOLDER_MOVED, FOLDER_HERE, LEFT_ALONE):
            e.note = e.note.split(text.split("{")[0])[0].rstrip()
        if e.status not in DONE:
            return
        if e.parent in self.moved:
            e.note = f"{e.note} {FOLDER_MOVED.format(self.moved[e.parent])}".strip()
        for rel, facts in ((e.out_rel, e.facts), *((x["o"], x.get("f") or {}) for x in e.extra.values())):
            for text in sorted({FOLDER_HERE if os.path.isdir(self.dst / r) else LEFT_ALONE for r in facts.get("beside") or []}):
                e.note = f"{e.note} {text.format(rel.rsplit('/', 1)[-1])}".strip()

    # -- putting a finished file in place -----------------------------------
    def _place(self, e: Entry, fmt: Optional[str], part: Path, digest: str = "", note: Optional[Callable] = None) -> "_Placed":
        """Move a finished, checked file to its name in the copy. Every route ends here.

        What's there already is replaced only if it's provably gdocout's and unchanged. Otherwise it stays, and the
        new file gets a free name beside it. Just before that, `note` has the record remember the name and the hash.
        This runs in worker threads, which can't write to the record themselves.
        """
        rel, facts = (e.out_rel, e.facts) if fmt is None else (e.extra[fmt]["o"], e.extra[fmt].get("f") or {})
        digest = digest or _sha256(part)
        last, left = facts.get("last"), []

        def hashes(rel: str) -> List[str]:
            return [digest, *(h for r, h in facts.get("next") or [] if r == rel)]

        seen = _is_ours(self.dst / rel, [*hashes(rel), *([last["h"]] if last else [])], last)
        while True:
            now = _stamp(self.dst / rel)
            if now and now != seen:  # not ours, or written to while it was being read
                if last and last["h"] == digest and not e.is_google and self._there(rel):
                    # Only the original's date moved, so there's no new version, and what the user made of this one stays.
                    # Google's downloads differ every time, so for them it can't be known.
                    return _Placed(self.dst / rel, rel, digest, kept=True)
                left.append(rel)
                rel, now = self._free_name(e, rel, hashes)
            (note or self._note_next)(e, fmt, rel, digest)
            if _stamp(self.dst / rel) == now:
                try:
                    self._swap(e, part, self.dst / rel, now, last)
                except OSError as err:
                    if err.errno in NOT_ALLOWED and now:
                        if _holds(self.dst / rel, digest):  # only the original's date moved: nothing to replace
                            return _Placed(self.dst / rel, rel, digest, left, kept=True)
                        raise _Blocked(_kept(self.dst / rel, err.strerror)) from None
                    raise
                return _Placed(self.dst / rel, rel, digest, left)
            seen = now

    def _swap(self, e: Entry, part: Path, path: Path, stamp: Tuple[int, ...], last: Optional[Dict[str, object]]) -> None:
        """Put a file in the place of gdocout's own, unchanged one.

        Windows refuses that when the one that's there is read-only. If it got that from its original, it's taken off
        first. If the user made it read-only, it stays.
        """
        try:
            os.replace(part, path)
        except PermissionError:
            if e.is_google or e.is_online or not (last and last.get("ro") or _read_only(self.src / e.rel)) or not _read_only(path):
                raise
            mode = os.stat(path).st_mode
            os.chmod(path, mode | stat.S_IWRITE)
            try:
                if _stamp(path) != stamp:  # written to just now
                    raise
                os.replace(part, path)
            except OSError:
                os.chmod(path, mode)
                raise

    def _note_next(self, e: Entry, fmt: Optional[str], rel: str, digest: str) -> None:
        """Save what's about to be put in place, while the file isn't there yet. For the main thread only."""
        facts = e.facts if fmt is None else e.extra[fmt].setdefault("f", {})
        facts["next"] = [*(x for x in facts.get("next") or [] if x != [rel, digest]), [rel, digest]]
        self.state.save([e])
        self.state.commit()

    def _free_name(self, e: Entry, rel: str, hashes: Callable[[str], List[str]]) -> Tuple[str, Tuple[int, ...]]:
        """A name beside this one that's free, or holds what a killed run put there; and that file's stamp."""
        parent, _, leaf = rel.rpartition("/")
        base, ext = os.path.splitext(leaf)
        own = inventory.google_base(e) if e.is_google else os.path.splitext(e.name)[0]
        m = re.match(re.escape(own) + r"(?: \(from [^()]+\))?(?= \(\d+\)$)", base)
        if m:  # "Report (2)" is followed by "Report (3)"; a title that ends in a number keeps it
            base = m.group(0)
        n = 2
        while True:
            name = f"{base} ({n}){ext}"
            new = f"{parent}/{name}" if parent else name
            with self.lock:
                free = inventory.norm(new) not in self.names
                seen = _is_ours(self.dst / new, hashes(new)) if free else None
                if seen is not None:
                    self.names.add(inventory.norm(new))
                    return new, seen
            n += 1

    def _record(self, e: Entry, fmt: Optional[str], facts: Dict[str, object], placed: Optional["_Placed"]) -> None:
        """Note what a file is like now, and never lose what's known about the one that's there."""
        x = None if fmt is None else e.extra[fmt]
        before = e.facts if x is None else x.get("f") or {}
        facts = {**facts, **{k: before[k] for k in ("last", "next", "beside", *PAGE_FACTS) if k in before}}
        if placed:
            facts.pop("last", None)
            facts.pop("next", None)
            facts["sha256"] = placed.sha256
            if placed.left:
                facts["beside"] = [*facts.get("beside", []), *placed.left]
                e.renamed = e.renamed or x is None
        if x is None:
            e.facts = facts
            e.out_rel = placed.rel if placed else e.out_rel
        else:
            x["f"] = facts
            x["o"] = placed.rel if placed else x["o"]
        self._note_left_alone(e)

    def _mirror_folders(self) -> None:
        if self.o.flat:
            return
        for d in self.dirs:
            folder = self.dst / self.moved.get(d, d)
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as err:
                if err.errno not in NOT_ALLOWED and not (self.link and err.errno in TOO_LONG):
                    raise
                self._say_once(_closed(folder, err.strerror))  # the rest goes on; what belongs in there fails by itself

    def _copy_stage(self, entries: Dict[str, Entry]) -> None:
        todo = sorted((e for e in entries.values() if not e.is_google and not e.is_online and e.status == PENDING), key=lambda e: e.rel)
        if not todo:
            return
        total_bytes = sum(e.size for e in todo)
        self.o.say(f"Copying {count(len(todo), 'file')} ({_size(total_bytes)}) …")
        done_bytes, last, last_save = 0, time.monotonic(), time.monotonic()
        for i, e in enumerate(todo, 1):
            if self.cancel.is_set():
                break
            t = time.monotonic()
            self._copy_one(e)
            e.seconds = round(time.monotonic() - t, 3)
            self.counts[e.status] += 1
            done_bytes += e.size
            now = time.monotonic()
            if now - last_save > 5:
                self.state.save(todo[max(0, i - 500):i])
                self.state.commit()
                last_save = now
            self._progress(stage="copying", done=i, total=len(todo), bytes_done=done_bytes, bytes_total=total_bytes)
            if now - last > self.every:
                self.o.say(f"copied {i}/{count(len(todo), 'file')}, {_size(done_bytes)} of {_size(total_bytes)}")
                last = now
        self.state.save(todo)
        self.state.commit()

    def _copy_one(self, e: Entry) -> None:
        src = self.src / e.rel
        dst = self.dst / e.out_rel
        try:
            st = os.lstat(src)
        except FileNotFoundError:
            e.status, e.note = SOURCE_GONE, "It disappeared from the folder while gdocout was running."
            return
        except OSError as err:
            e.status, e.note = UNREADABLE, f"couldn't read it ({err.strerror})"
            return
        if inventory.is_placeholder(st):
            e.status, e.note = NOT_ON_DISK, inventory.ONLY_A_PLACEHOLDER
            return
        part = dst.with_name(dst.name + fetch.PARTIAL)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            digest = _copy_hashed(src, part)
            if _sha256(part) != digest:
                raise _Mismatch()
            try:
                shutil.copystat(src, part)
            except OSError:
                pass
            _unlock(part)  # the original's lock came along, and a locked file can't be put in place
            placed = self._place(e, None, part, digest)
            if not placed.kept:
                fetch.unhide(placed.path)
            e.status, e.out_size, e.note = COPIED, st.st_size, ""
            self._record(e, None, {"ro": True} if not placed.kept and _read_only(placed.path) else {}, placed)
        except _Mismatch:
            e.status, e.note = FAILED, "the copy's SHA-256 didn't match the original; it was not kept"
        except _Unreadable as err:
            if err.errno in (errno.EACCES, errno.EPERM):
                e.status, e.note = UNREADABLE, f"permission denied ({err.strerror}); " + permission_help(src).split(". ")[0]
            else:
                e.status, e.note = FAILED, f"couldn't copy it ({err.strerror})"
        except _Blocked as err:
            e.status, e.note = FAILED, str(err)
        except OSError as err:  # from here on it's the copy that makes trouble
            if err.errno in NO_ROOM:
                raise DiskFull() from None
            e.status = FAILED
            e.note = _closed(dst.parent, err.strerror) if err.errno in NOT_ALLOWED else f"couldn't copy it ({err.strerror or err})"
        finally:
            _discard(part)

    def _export_stage(self, entries: Dict[str, Entry]) -> None:
        main = sorted((e for e in entries.values() if (e.is_google or e.is_online) and e.status == PENDING), key=lambda e: e.rel)
        if self.o.limit is not None:
            main = main[: self.o.limit]
        if main:
            self.o.say(f"Downloading {count(len(main), 'file' if self.link else 'Google file')}, starting with {self.pacer.allowed} at once …")
            self._download([(e, None) for e in main], "downloading")
        # Extra formats: only where the main download worked; a refusal applies to every format.
        extras: List[Tuple[Entry, str]] = []
        for e in sorted(entries.values(), key=lambda e: e.rel):
            for f, x in e.extra.items():
                if x.get("st") not in (PENDING, FAILED):
                    continue
                if e.status == CONVERTED:
                    why = self.o.selection.why_left_out(e)
                    if why:
                        x["st"], x["n"] = SKIPPED, why
                    else:
                        extras.append((e, f))
                elif e.status in RECHECK or e.status in (NO_FORMAT, SKIPPED):
                    self._refused_too(e)
                elif e.status in (NOT_ON_DISK, UNREADABLE, SOURCE_GONE):  # nothing to do for it now, so it isn't pending
                    x["st"], x["n"] = e.status, ""
        if extras and not self.pacer.stopped and not self.cancel.is_set():
            self.o.say(f"Downloading {count(len(extras), 'extra format')} …")
            self._download(extras, "extra formats")

    def _refused_too(self, e: Entry) -> None:
        for x in e.extra.values():
            if x.get("st") in (PENDING, FAILED):
                x["st"], x["n"] = e.status, "the main download was refused, so this format was too"

    def _download(self, items: List[Tuple[Entry, Optional[str]]], stage: str) -> None:
        work: "queue.Queue[Tuple[Entry, Optional[str]]]" = queue.Queue()
        results: "queue.Queue[tuple]" = queue.Queue()
        for it in items:
            work.put(it)
        finished, full = threading.Event(), threading.Event()

        def stop() -> bool:
            return self.cancel.is_set() or finished.is_set()

        def note(*args) -> None:
            """Have the main thread save something, and wait until it has."""
            saved = threading.Event()
            results.put(lambda: (self._note_next(*args), saved.set()))
            while not saved.wait(0.1):
                if finished.is_set():
                    raise OSError("the run was stopped")

        def worker():
            while not finished.is_set():
                try:
                    e, fmt = work.get(timeout=0.2)
                except queue.Empty:
                    continue
                if finished.is_set():
                    return
                if self.cancel.is_set():
                    self.pacer.stop()
                started = self.pacer.acquire()
                if started is None:
                    work.put((e, fmt))
                    return
                target = e if fmt is None else replace(e, fmt=fmt)
                dest = self.dst / (e.out_rel if fmt is None else e.extra[fmt]["o"])
                t = time.monotonic()
                placed: List[_Placed] = []

                def place(part: Path) -> Path:
                    placed.append(self._place(e, fmt, part, note=note))
                    return placed[0].path

                try:
                    _ready(dest)  # or a closed folder would look like a download that broke off
                    out = (fetch.export(self.http, target, dest, place) if e.is_google
                           else fetch.download(self.http, target, dest, place, stop=stop))
                except _Blocked as err:
                    out = fetch.Outcome(OK, FAILED, note=str(err))
                except OSError as err:
                    if err.errno in NO_ROOM:  # nothing else fits either, so Google isn't asked for the rest
                        full.set()
                        self.pacer.stop()
                        work.put((e, fmt))  # back in line, where the other workers find it and stop as well
                        return
                    out = fetch.Outcome(OK, FAILED, note=f"couldn't save it ({err.strerror or err})")
                except Exception as err:  # never lose a file's record to a surprise
                    out = fetch.Outcome(OK, FAILED, note=f"unexpected error: {err.__class__.__name__}: {err}")
                self.pacer.release(started, out.signal, out.retry_after)
                seconds = round(time.monotonic() - t, 3)
                if out.signal == THROTTLE:
                    work.put((e, fmt))
                    continue
                if out.signal == TRANSIENT and (self.cancel.is_set() or finished.is_set()):
                    work.put((e, fmt))
                    return
                if out.signal == TRANSIENT:
                    e.attempts += 0 if out.grew else 1
                    if e.attempts < self.o.retries:
                        time.sleep(self.o.retry_wait * random.uniform(1, min(30, 2 ** (e.attempts + 1))))
                        work.put((e, fmt))
                        continue
                    out = fetch.Outcome(OK, FAILED, note=f"gave up after {e.attempts} tries: {out.note}")
                results.put((e, fmt, out, seconds, placed[0] if placed else None))

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(self.pacer.maximum)]
        for th in threads:
            th.start()
        handled, last, last_save, t0 = 0, time.monotonic(), time.monotonic(), time.monotonic()
        pending_save: List[Entry] = []
        try:
            while handled < len(items):
                if self.cancel.is_set():
                    self.pacer.stop()
                if self.pacer.stopped and all(not th.is_alive() for th in threads) and results.empty():
                    break
                try:
                    got = results.get(timeout=0.5)
                    if callable(got):
                        got()
                        continue
                    e, fmt, out, seconds, placed = got
                except queue.Empty:
                    out = None
                if out is not None:
                    handled += 1
                    if fmt is None:
                        e.status, e.note, e.seconds = out.status, out.note, seconds
                        e.warnings = out.warnings
                        e.out_size = out.out_size if out.status in DONE else None
                        self.counts[e.status] += 1
                    else:
                        x = e.extra[fmt]
                        x.update(st=out.status, n=out.note, s=out.out_size if out.status == CONVERTED else None)
                        if out.warnings:
                            x["w"] = out.warnings
                        self.extra_counts[out.status] += 1
                    self._record(e, fmt, out.facts, placed if out.status in DONE else None)
                    pending_save.append(e)
                now = time.monotonic()
                if pending_save and (now - last_save > 3 or len(pending_save) >= 50):
                    self.state.save(pending_save)
                    self.state.commit()
                    pending_save, last_save = [], now
                rate = handled / max(1e-9, (now - t0) / 60)
                self._progress(stage=stage, done=handled, total=len(items), rate=round(rate))
                if now - last > self.every:
                    left = len(items) - handled
                    eta = f", about {max(1, round(left / rate))} min left" if rate > 0 and left else ""
                    state = " (paused: Google asked to slow down)" if self.pacer.paused else ""
                    self.o.say(f"{stage}: {handled}/{len(items)} · {rate:.0f} a minute · {self.pacer.allowed} at once{state}{eta}")
                    last = now
        finally:
            finished.set()
            for th in threads:
                th.join(timeout=10)
            if pending_save:
                try:
                    self.state.save(pending_save)
                    self.state.commit()
                except sqlite3.Error:  # raised here it could hide a Ctrl-C; at the end everything is saved again
                    pass
            self.exported += handled
            self.export_seconds += time.monotonic() - t0
        if full.is_set():
            raise DiskFull()

    def _fetch_placeholders(self, merged: Dict[str, Entry]) -> None:
        """Google's shortcut files always: they're tiny, and without them no Google file can be downloaded."""
        todo = [e for e in merged.values() if e.status == NOT_ON_DISK and (e.is_google or self.o.fetch_placeholders)
                and not self.o.selection.why_left_out(e)]
        if not todo:
            return
        self.o.say(f"Asking Google Drive to download {count(len(todo), 'file')} that "
                   f"{'is only a placeholder' if len(todo) == 1 else 'are only placeholders'} on this computer "
                   f"({_size(sum(e.size for e in todo))}) …")
        self._progress(stage="fetching placeholders", done=0, total=len(todo))
        todo.sort(key=lambda e: not e.is_google)  # the tiny ones first, on their own, so that nothing holds them up
        results: List[Tuple[bool, str]] = []
        for google_ones in (True, False):
            in_vain = 0 if any(ok for ok, _ in results) else sum(why not in ("", placeholders.NOT_ASKED) for _, why in results)
            results += placeholders.fetch_all([(self.src / e.rel, e.size) for e in todo if e.is_google == google_ones],
                                              stop=self.cancel.is_set, in_vain=in_vain)
        got = 0
        for e, (ok, why) in zip(todo, results):
            if ok:
                fresh = inventory.classify(self.src / e.rel, e.rel, e.name)
                merged[e.rel] = fresh
                if e.out_rel and fresh.kind == e.kind:
                    self._take_over(fresh, e, changed=False)
                else:
                    self._same_page(fresh, e)
                got += 1
            elif why:
                e.note = why
                self.not_delivered += 1
        self.o.say(f"Google Drive delivered {got} of {len(todo)}.")

    def _note_older(self, entries: Iterable[Entry]) -> None:
        """Say so where a new version is only a placeholder and the copy holds the one before it."""
        for e in entries:
            if e.status == NOT_ON_DISK and any(self._holds_older(e, rel, facts) for rel, facts in (
                    (e.out_rel, e.facts), *((x["o"], x.get("f") or {}) for x in e.extra.values()))):
                e.note = OLDER if e.note == inventory.ONLY_A_PLACEHOLDER else e.note + (" " if e.note.endswith((".", "?")) else ". ") + OLDER

    def _holds_older(self, e: Entry, rel: str, facts: Dict[str, object]) -> bool:
        """Whether gdocout's own file under a name, or beside it, is from another version of the original than the one now."""
        held = [x for x in (self._last(r, facts, r == rel) for r in {rel, *(r for r, _ in facts.get("next") or [])}) if x]
        return bool(held) and all(
            e.mtime and not _near(x["t"], e.mtime) or not e.is_google and x["s"] != e.size for x in held)

    def _last(self, rel: str, facts: Dict[str, object], main: bool) -> Optional[Dict[str, object]]:
        """What gdocout last put under a name, if that's what is there; None for a file of the user's own.

        Size and time settle it nearly always. Only where they don't, the file is read: when the time alone differs, or
        after a run that ended before it could save what it had put there. Then "next" is all that's known.
        """
        last, path = facts.get("last") if main else None, self.dst / rel
        maybe = [h for r, h in facts.get("next") or [] if r == rel]
        if not (last or maybe) or not self._there(rel):
            return None
        try:
            st = os.lstat(path)
            same_size = bool(last) and last["s"] == st.st_size
            if same_size and _near(st.st_mtime, last["t"]):
                return last
            if not stat.S_ISREG(st.st_mode) or not (maybe or same_size and last["h"]):
                return None
            if inventory.is_placeholder(st):  # the copy is in a cloud folder; reading it would download it
                return last if same_size else None
            digest = _sha256(path)
        except OSError:  # it can't be seen or read at the moment, so what's known stands
            return last
        if last and digest == last["h"]:
            return last
        if digest not in maybe:
            return None
        found = {"h": digest, "s": st.st_size, "t": st.st_mtime}  # it has the time of its original
        if main:  # now it's known, so the next run needn't read it again
            facts["last"], facts["next"] = found, [x for x in facts["next"] if x != [rel, digest]]
        return found

    def _browser_stage(self, entries: Dict[str, Entry]) -> None:
        refused = (NOT_SHARED, DOWNLOAD_OFF)
        others = sum(1 for e in entries.values() if e.is_online and e.status in refused)
        if others:
            self.o.say(f"{count(others, 'ordinary file')} Google refused can't come through your browser: gdocout uses it for Google files only.")
        todo = sorted((e for e in entries.values() if e.is_google and e.gid and (
            e.status in refused or (e.status == CONVERTED and any(x.get("st") in refused for x in e.extra.values())
                                    and not self.o.selection.why_left_out(e)))),
                      key=lambda e: e.rel)
        if not todo or self.cancel.is_set() or self.pacer.stopped:
            return
        folder = browser.downloads_folder(self.o.browser or "default", self.o.downloads)
        who = "your web browser" if self.o.browser in (None, "", "default") else browser.BROWSERS.get(self.o.browser, (self.o.browser,))[0]
        aren_t, them = ("isn't", "it") if len(todo) == 1 else ("aren't", "them")
        self.o.say(f"Trying {count(len(todo), 'Google file')} that {aren_t} shared by link through {who}, which should be signed in "
                   f"to Google with an account that can open {them}. Downloads land in {folder} and are moved into the copy …")
        opener = self.o.opener or (lambda url, bg: browser.open_url(url, self.o.browser or "default", bg))
        self.gids = {e.gid for e in entries.values() if e.gid}
        self.late: Set[Tuple[str, str]] = set()  # (title, format) of downloads that may still arrive
        got = streak = unfit = arrived = 0
        for i, e in enumerate(todo, 1):
            if self.cancel.is_set():
                break
            if e.status == CONVERTED:  # only an extra format is missing
                r = self._extras_via_browser(e, folder, opener, background=got > 0)
            else:
                self._only_what_is_asked_for(e)
                refusal, e.status = e.status, PENDING
                self._allocate([e])  # an earlier run may have asked for fewer formats
                e.status = refusal
                r = self._via_browser(e, None, folder, opener, background=got > 0)
                e.note = e.note.split(" Your browser couldn't")[0].split(" " + browser.UNFIT)[0]
                if r.check:
                    e.status, e.warnings, e.out_size = CONVERTED, r.check.warnings, r.size
                    e.note = "Downloaded through your browser" + (f", signed in to Google as {e.account}." if e.account else ".") + r.note
                    self._record(e, None, {**r.check.facts, "via": "browser"}, r.placed)
                    self._extras_via_browser(e, folder, opener, background=True)
                    self.counts["converted (browser)"] += 1
                else:
                    self._refused_too(e)
            if r.check:
                got, streak, unfit = got + 1, 0, 0
            elif r.unfit:  # the browser works; gdocout just can't tell what it brought
                unfit, arrived = unfit + 1, arrived + 1
                if e.status != CONVERTED:
                    e.note = f"{e.note} {r.note}"
            elif r.blocked:  # the browser works here too
                arrived, streak, unfit = arrived + 1, 0, 0
                if e.status != CONVERTED:
                    e.status, e.note = FAILED, r.note
            else:
                streak, unfit = streak + 1, 0
                if e.status != CONVERTED:
                    e.note = f"{e.note} Your browser couldn't download it either: {r.note}"
            self.state.save([e])
            self.state.commit()
            self._progress(stage="through the browser", done=i, total=len(todo))
            if streak >= 3 and got == arrived == 0:
                self.o.say(f"Stopped trying {who}: the first {streak} files didn't download. Sign in to Google there with "
                           "the account Google Drive uses, allow downloads from docs.google.com if it asks, then run again.")
                break
            if streak >= 10:
                self.o.say(f"Stopped trying {who} after {streak} files in a row didn't download.")
                break
            if unfit >= 10:
                self.o.say(f"Stopped using {who}: the last 10 downloads arrived, but gdocout can't tell which document each "
                           f"one is. They're still in {folder}.")
                break
        if got:
            self.o.say(f"{got} of {len(todo)} came through the browser.")

    def _extras_via_browser(self, e: Entry, folder: Path, opener, background: bool) -> "_Fetched":
        """The extra formats that aren't there yet; says what came of the last one."""
        r = _Fetched()
        for f, x in e.extra.items():
            if x.get("st") == CONVERTED:
                continue
            r = self._via_browser(e, f, folder, opener, background)
            x.update(st=CONVERTED if r.check else FAILED, n=r.note.strip(), s=r.size)
            self._record(e, f, r.check.facts if r.check else {}, r.placed)
        return r

    def _via_browser(self, e: Entry, extra: Optional[str], folder: Path, opener, background: bool) -> "_Fetched":
        kind, fmt = google.KINDS[e.kind], extra or e.fmt
        dest = self.dst / (e.extra[extra]["o"] if extra else e.out_rel)
        url = google.as_account(google.export_url(kind, e.gid, fmt, e.key), e.account)
        try:
            _ready(dest)
        except _Blocked as err:
            return _Fetched(str(err), blocked=True)
        except OSError as err:
            if err.errno in NO_ROOM:
                raise DiskFull() from None
            return _Fetched(f"it couldn't be saved ({err.strerror or err})")
        before = browser.snapshot(folder)
        try:
            opener(url, background)
        except browser.BrowserError as err:
            return _Fetched(str(err))
        title = os.path.splitext(e.name)[0]
        d = browser.wait_for_download(folder, before, {"." + fmt}, timeout=self.o.browser_timeout, gid=e.gid, title=title,
                                      others=self.gids, late=[t for t, f in self.late if f == fmt])
        if d.path is None:
            self.late.add((title, fmt))
            if d.left:
                return _Fetched(browser.unfit_note(folder, d.left), unfit=True)
            return _Fetched(f"nothing arrived in {folder} within {int(self.o.browser_timeout)} s; the browser may not be signed in "
                            "with an account that can open it")
        got = d.path
        check = validate.check_file(got, fmt)
        if not check.ok:
            return _Fetched(f"{got.name} isn't a valid .{fmt} ({check.problem}); it was left in {folder}")
        part = dest.with_name(dest.name + fetch.PARTIAL)
        # Only the contents are copied: the browser's note of where it came from stays behind (see browser.py).
        # The download is removed last, so it's never the case that neither place has it.
        try:
            digest = _copy_hashed(got, part)
            if _sha256(part) != digest:
                return _Fetched(f"{got.name} couldn't be copied whole; it was left in {folder}")
            size = part.stat().st_size
            if e.mtime:
                try:
                    os.utime(part, (e.mtime, e.mtime))
                except OSError:
                    pass
            placed = self._place(e, extra, part, digest)
            fetch.unhide(placed.path)
        except _Blocked as err:
            return _Fetched(f"{err} The download is still in {folder}.", blocked=True)
        except OSError as err:
            if err.errno in NO_ROOM:
                raise DiskFull() from None
            return _Fetched(f"{got.name} couldn't be saved ({err.strerror or err}); it was left in {folder}")
        finally:
            if part.exists():
                try:
                    part.unlink()
                except OSError:
                    pass
        try:
            got.unlink()
        except OSError:  # it stays in the downloads folder too, which does no harm
            pass
        note = f" The title has no letters or digits to compare, so gdocout took the only new file: {got.name}." if d.guessed else ""
        return _Fetched(note, check, size, placed)

    def _sweep_partials(self, entries: Dict[str, Entry]) -> None:
        """Remove half-written files a crash left behind; finished files are never named like this. What this run can go on
        with stays."""
        begun = {inventory.norm(e.out_rel + fetch.PARTIAL) for e in entries.values() if e.is_online and not e.is_google and e.out_rel
                 and e.status in (PENDING, SKIPPED)}
        for p in self.dst.rglob("*" + fetch.PARTIAL):
            if inventory.norm(p.relative_to(self.dst).as_posix()) not in begun:
                _discard(p)

    def _write_links(self, entries: Dict[str, Entry]) -> None:
        """Leave a small page, where the copy would have been, for each Google file that couldn't be saved.

        The copied folder then still shows the file, says why it's missing and links to it.
        A file that converts on a later run gets its link page removed.
        """
        self._remove_old_pages({inventory.norm(e.link_rel) for e in entries.values() if e.link_rel})
        taken = {inventory.norm(e.out_rel) for e in entries.values() if e.out_rel}
        taken |= {inventory.norm(e.link_rel) for e in entries.values() if e.link_rel}
        taken |= {inventory.norm(x["o"]) for e in entries.values() for x in e.extra.values()}
        for e in sorted(entries.values(), key=lambda e: e.rel):
            if not e.is_google and not e.is_online:
                continue
            if e.status in DONE and e.link_rel:
                self._remove_page(e)
                continue
            if e.status not in LINK_FOR or not e.gid:
                if e.link_rel and e.status not in (PENDING, FAILED, SKIPPED, NOT_ON_DISK):  # its fate changed; the page would mislead
                    self._remove_page(e)
                elif e.link_rel and e.status != SKIPPED and self._about_another(e):  # left out by choice, it waits for its turn
                    self._remove_page(e, keep_edited=True)
                continue
            first = not e.link_rel
            if first:
                label = _label(e)
                parent = "" if self.o.flat else self.moved.get(e.parent, e.parent)
                base = inventory.google_base(e)
                n, name = 1, f"{base} ({label} link).html"
                while True:
                    rel = f"{parent}/{name}" if parent else name
                    if inventory.norm(rel) not in taken and not os.path.exists(self.dst / rel):
                        break
                    n += 1
                    name = f"{base} ({label} link) ({n}).html"
                taken.add(inventory.norm(rel))
                e.link_rel = rel
            path = self.dst / e.link_rel
            part = path.with_name(path.name + fetch.PARTIAL)
            data = _link_page(e).encode("utf-8")
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                part.write_bytes(data)
                if _is_ours(path, e.facts.get("page") or []) is None:  # the user wrote something on it
                    continue
                e.facts["page"] = [*([_sha256(path)] if path.exists() else []), hashlib.sha256(data).hexdigest()]
                e.facts.pop("unsure", None)
                self.state.save([e])
                self.state.commit()
                os.replace(part, path)
                fetch.unhide(path)
            except OSError as err:
                if err.errno in NO_ROOM:
                    raise DiskFull() from None
                if err.errno in NOT_ALLOWED:
                    self._say_once(str(saving_failed(path, err)))
                if not self._there(e.link_rel) or first and not os.path.exists(path):  # an earlier page is still this file's
                    e.link_rel = ""
            finally:
                _discard(part)

    def _about_another(self, e: Entry) -> bool:
        """Whether a link page points to another document than the one that has its name now, or may do so. The page says
        which one it is, but a placeholder can't be asked: there it's enough that its size or time changed."""
        if not e.gid:
            return bool(e.facts.get("unsure"))
        try:
            m = re.search(rb"open\?id=([\w-]+)", (self.dst / e.link_rel).read_bytes())
        except OSError:  # its folder is closed at the moment, so a later run finds out
            return False
        return bool(m) and m.group(1) != e.gid.encode()

    def _remove_page(self, e: Entry, keep_edited: bool = False) -> None:
        """Take the link page away, unless the user wrote something on it. In a closed folder, a later run does that."""
        page = {k: e.facts[k] for k in ("page", "undated") if k in e.facts}
        gone = self._unlink_page(e.link_rel, page)
        if gone is None:
            self.old_pages[e.link_rel] = page
            self.state.set("old_pages", self.old_pages)
        elif keep_edited and not gone:
            return
        e.link_rel = ""
        for k in PAGE_FACTS:
            e.facts.pop(k, None)

    def _unlink_page(self, rel: str, page: Dict[str, object]) -> Optional[bool]:
        """True: it's gone. False: the user wrote something on it, so it stays. None: it can't be removed at the moment."""
        hashes = page["page"] if "page" in page else self._hashes_of_undated(rel, page.get("undated"))
        if hashes is None:
            return None
        try:
            ours = _is_ours(self.dst / rel, hashes)
            if ours:
                (self.dst / rel).unlink()
        except OSError:
            return None
        return ours is not None

    def _remove_old_pages(self, in_use: Set[str]) -> None:
        """Take away what couldn't be removed in an earlier run. A name that a file's page has again is that page's."""
        left = {rel: page for rel, page in self.old_pages.items()
                if inventory.norm(rel) not in in_use and self._unlink_page(rel, page) is None}
        if left != self.old_pages:
            self.old_pages = left
            self.state.set("old_pages", left)

    # -- summary ------------------------------------------------------------
    def _summary(self, entries: Dict[str, Entry]) -> Dict[str, object]:
        all_entries = list(entries.values())
        counts = Counter(e.status for e in all_entries)
        extras = Counter(x.get("st", PENDING) for e in all_entries for x in e.extra.values())
        st = self.pacer.stats
        rate = self.exported / (self.export_seconds / 60) if self.export_seconds > 1 else None
        return {
            "version": __version__,
            "source": str(self.src),
            "dest": str(self.dst),
            "report": str(self.dst / REPORT_NAME),
            "layout": "one folder" if self.o.flat else "folder structure kept",
            "formats": {k: inventory.wanted_formats(google.KINDS[k], self.o.formats)
                        for k in ("document", "spreadsheet", "presentation", "drawing", "map")},
            "selection": self.o.selection.as_text(),
            "finished": not self.stopped and not counts.get(PENDING) and not extras.get(PENDING),
            "stopped": self.stopped,
            "started": self.state.get("started"),
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "files": len(all_entries),
            "counts": dict(counts),
            "extra_formats": dict(extras),
            "not_delivered": self.not_delivered,
            "labels": {k: LABELS[k] for k in set(counts) | set(extras)},
            "this_run": {
                **{k: v for k, v in self.counts.items()},
                "extra_formats": dict(self.extra_counts),
                "seconds": round(time.monotonic() - self.t0, 1),
                "downloads_per_minute": round(rate) if rate else None,
                "most_at_once": st.peak_workers,
                "pauses": st.pauses,
                "paused_seconds": round(st.paused_seconds),
                "pace_events": st.events[-20:],
            },
            "google_by_kind": dict(Counter(e.kind for e in all_entries if e.is_google)),
            "bytes_written": sum(e.out_size or 0 for e in all_entries)
            + sum(x.get("s") or 0 for e in all_entries for x in e.extra.values()),
            "renamed": sum(1 for e in all_entries if e.renamed),
            "with_warnings": sum(1 for e in all_entries if e.warnings),
            "attention": _attention(all_entries, dst=self.dst),
        }


def _attention(entries: List[Entry], examples: int = 10, skip: tuple = (), dst: Optional[Path] = None) -> Dict[str, object]:
    out: Dict[str, object] = {}
    for status in ATTENTION:
        if status in skip:
            continue
        hits = sorted((e for e in entries if e.status == status), key=lambda e: e.rel)
        if hits:
            out[status] = {
                "label": LABELS[status],
                "count": len(hits),
                "examples": [e.rel for e in hits[:examples]],
            }
            if any(e.note.endswith(LINKED_FOLDER) for e in hits):
                out[status]["hint"] = LINKED_FOLDER
    failed_extra = sorted(f"{e.rel} (.{f})" for e in entries for f, x in e.extra.items() if x.get("st") == FAILED)
    left = sorted(r for e in entries for facts in (e.facts, *(x.get("f") or {} for x in e.extra.values()))
                  for r in facts.get("beside") or [] if not (dst and os.path.isdir(dst / r)))
    if left:
        out["edited_copies"] = {"label": "Left alone: changed or not gdocout's", "count": len(left), "examples": left[:examples]}
    if failed_extra:
        out["extra_failed"] = {"label": "Extra format failed", "count": len(failed_extra), "examples": failed_extra[:examples]}
    return out


def _names(e: Entry) -> List[str]:
    """Every name a file has in the copy."""
    was = _names(Entry(**e.facts["was"])) if e.facts.get("was") else []  # nobody else gets those meanwhile
    return [n for n in (e.out_rel, e.link_rel, *(x["o"] for x in e.extra.values()), *was) if n]


LINK_FOR = {NO_FORMAT, DOWNLOAD_OFF, NOT_SHARED}
PAGE_FACTS = ("page", "undated", "unsure")


def _undated(page: str) -> str:
    return re.sub(r"Left by gdocout \S+ on [\d-]+", "", page.replace("\r\n", "\n"))


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _label(e: Entry) -> str:
    return google.KINDS[e.kind].label if e.is_google else "Google Drive"


def _link_page(e: Entry) -> str:
    url = google.open_url(e.gid, e.key)
    name = html.escape(inventory.google_base(e))
    why = html.escape(e.note or EXPLAIN.get(e.status, ""))
    return (
        "<!doctype html>\n<meta charset=\"utf-8\">\n"
        f"<title>{name} ({html.escape(_label(e))})</title>\n"
        "<style>body{font:16px/1.5 -apple-system,'Segoe UI',Roboto,sans-serif;max-width:38em;margin:3em auto;padding:0 1em}"
        "small{color:#777}</style>\n"
        f"<h1>{name}</h1>\n"
        f"<p>This {html.escape(_label(e))} file couldn't be saved here: <b>{html.escape(LABELS[e.status].lower())}</b>.</p>\n"
        f"<p>{why}</p>\n"
        f"<p><a href=\"{html.escape(url)}\">Open it in Google</a> (needs the internet).</p>\n"
        f"<p><small>Left by gdocout {__version__} on {time.strftime('%Y-%m-%d')}, in place of the original "
        f"{html.escape(e.name)}.</small></p>\n"
    )


def _write_manifest(state_dir: Path, entries: List[Entry], summary: Dict[str, object]) -> None:
    """Machine-readable copies of the report: one JSON line per file, and the summary."""
    lines = []
    for e in sorted(entries, key=lambda e: e.rel):
        row = asdict(e)
        if e.gid:
            row["google_link"] = google.open_url(e.gid, e.key)
        lines.append(json.dumps(row, ensure_ascii=False) + "\n")
    for name, text in (("files.jsonl", "".join(lines)), ("summary.json", json.dumps(summary, indent=2, ensure_ascii=False))):
        try:
            report.save(state_dir / name, text)
        except OSError as err:
            raise saving_failed(state_dir / name, err) from None


@dataclass
class _Placed:
    """Where a finished file ended up."""
    path: Path
    rel: str
    sha256: str
    left: List[str] = field(default_factory=list)  # what was there under the names it would have had, and stayed
    kept: bool = False  # there was nothing new, so what was there is still there: the user's own version, or a locked copy


@dataclass
class _Fetched:
    """What came of one download through the browser. No check: nothing was saved, and the note says why."""
    note: str = ""
    check: Optional[validate.Check] = None
    size: Optional[int] = None
    placed: Optional[_Placed] = None
    unfit: bool = False  # something arrived, but it may be another document
    blocked: bool = False  # the copy can't be written to there


class _Mismatch(Exception):
    pass


class _Unreadable(OSError):
    """Reading the original failed, not writing the copy."""


def _closed(folder: Path, why: object) -> str:
    while not os.path.exists(folder) and folder != folder.parent:  # it couldn't be made: the one around it is closed
        folder = folder.parent
    return f"gdocout can't write into {folder} ({why}). Check its permissions, then run the same command again."


def _kept(path: Path, why: object) -> str:
    return f"couldn't replace {path.name} in the copy ({why}). If it's locked, unlock it, then run the same command again."


def _ready(path: Path) -> None:
    """Make the folder a file goes into, and find out whether gdocout may write there."""
    part = path.with_name(path.name + fetch.PARTIAL)
    if fetch._begun(part)[0] and os.access(part, os.W_OK) and os.access(part.parent, os.W_OK):
        return  # a download to go on with
    _discard(part)  # it may be a link, and opening it would empty the file it leads to
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        open(part, "wb").close()
    except OSError as err:
        if err.errno in NOT_ALLOWED:
            raise _Blocked(_closed(path.parent, err.strerror)) from None
        raise
    finally:
        _discard(part)


def saving_failed(path: Path, err: Exception) -> RunError:
    """The error to raise when gdocout couldn't save a file of its own: the report, a link page, the record."""
    if isinstance(err, RunError):
        return err
    if isinstance(err, sqlite3.Error):
        return _record_failed(path, str(err))
    if err.errno in NO_ROOM:
        return DiskFull()
    if err.errno not in NOT_ALLOWED:
        return RunError(f"couldn't save {path} ({err.strerror or err})")
    try:
        _ready(path)
    except _Blocked as closed:
        return closed
    except OSError:
        pass
    return RunError(_kept(path, err.strerror))


def _record_failed(db: Path, why: str) -> RunError:
    """SQLite tells its troubles apart only in words, before Python 3.11."""
    if "is full" in why:
        return DiskFull()
    if "I/O error" in why or "unable to open" in why:  # it says so too when its helper files don't fit any more
        try:
            if shutil.disk_usage(db.parent).free < 1 << 16:
                return DiskFull()
        except OSError:
            pass
    if "readonly" in why or "unable to open" in why:
        return RunError(_closed(db.parent, why))
    if "locked" in why:
        return RunError(f"{db} is in use ({why}). If gdocout is already working on this copy, let it finish, "
                        "then run the same command again.")
    return RunError(f"gdocout can't use its record of this copy, {db} ({why}). If running the same command again doesn't "
                    "help, choose a new destination.")


def _copy_hashed(src: Path, dst: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()

    def reading(what: Callable):
        try:
            return what()
        except OSError as err:
            raise _Unreadable(err.errno, err.strerror or str(err)) from None

    with reading(lambda: open(src, "rb")) as fi, open(dst, "wb") as fo:
        for block in iter(lambda: reading(lambda: fi.read(chunk)), b""):
            h.update(block)
            fo.write(block)
        fo.flush()
        os.fsync(fo.fileno())
    return h.hexdigest()


# Finder's "Locked", and the lock that only lets a file grow; the system's own two are there when gdocout runs as root.
LOCKS = stat.UF_IMMUTABLE | stat.UF_APPEND | stat.SF_IMMUTABLE | stat.SF_APPEND


def _unlock(path: Path) -> None:
    """Take a lock off a temporary file of gdocout's own. Never for a file that's in the copy: that lock is the user's."""
    flags = getattr(os.lstat(path), "st_flags", 0)
    if flags & LOCKS:
        os.chflags(path, flags & ~LOCKS, follow_symlinks=False)


def _discard(part: Path) -> None:
    """Remove a temporary file of gdocout's own, if it's there, even a locked one."""
    try:
        if stat.S_ISDIR(os.lstat(part).st_mode):
            return
        try:
            part.unlink()
        except OSError:
            _unlock(part)
            if os.name == "nt":  # there a read-only file can't be removed
                os.chmod(part, stat.S_IWRITE)
            part.unlink()
    except OSError:
        pass


def _gone(path: Path) -> bool:
    """Whether there's nothing under this name. In a folder that's closed at the moment nothing can be seen, but that
    doesn't mean it's gone."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass
    return False


def _stamp(path: Path) -> Tuple[int, ...]:
    """Tells whether a file was written to: () when there's none. Where that can't be seen, it raises the error."""
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return ()
    return st.st_size, st.st_mtime_ns


def _read_only(path: Path) -> bool:
    try:
        return not os.stat(path).st_mode & stat.S_IWRITE
    except OSError:
        return False


def _near(a: float, b: float) -> bool:
    return bool(a) and bool(b) and abs(a - b) <= 2.0  # some drives round times to 2 seconds


def _looks_changed(e: Entry, prev: Entry) -> bool:
    """For an original that can't be read: a placeholder tells its size and its date at most."""
    return bool(e.size) and prev.size != e.size or bool(e.mtime) and not _near(prev.mtime, e.mtime)


def _is_ours(path: Path, hashes: List[str], last: Optional[Dict[str, object]] = None) -> Optional[Tuple[int, ...]]:
    """None if there's a file that isn't provably gdocout's, or that was changed. Otherwise its stamp, () for no file.

    The contents decide: they have to be something gdocout put there. A time proves nothing, because some programs save
    changes without touching it. Only for a file 0.1.3 converted there's no hash. It counts as unchanged when it still
    has the time and the size 0.1.3 gave it, so an edit that kept both can't be seen.
    """
    stamp = _stamp(path)
    if not stamp:
        return ()
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            return None
        if _sha256(path) in hashes:
            return stamp
        if last and not last["h"] and last["s"] == st.st_size and _near(st.st_mtime, last["t"]):
            return stamp
    except OSError:
        pass
    return None


def _holds(path: Path, digest: str) -> bool:
    try:
        return _sha256(path) == digest
    except OSError:
        return False


def _sha256(path: Path) -> str:
    from .validate import sha256

    return sha256(path)


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"
