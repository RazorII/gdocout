"""gdocout: turn Google Docs, Sheets and Slides into files you can open offline, without signing in."""

from __future__ import annotations

import argparse
import filecmp
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple, Union

from . import __version__, browser, fetch, google, inventory, report, run, shared, validate
from .inventory import REPORT_NAME, STATE_DIR
from .model import CONVERTED, COPIED, DONE, FAILED, LABELS, LINK, NO_FORMAT, PENDING, RECHECK, SKIPPED, Entry, count
from .pacing import OK, THROTTLE, TRANSIENT
from .selection import Selection, parse_types, read_list
from .state import State

FORMAT_HELP = (
    "formats for one kind of Google file, main one first, e.g. --format document=docx,pdf. "
    "Kinds and formats: "
    + "; ".join(f"{k.name}={'|'.join(k.exports)}" for k in google.KINDS.values() if k.exports)
    + ". Defaults: Word, Excel, PowerPoint, PDF for drawings, KMZ for maps."
)
TYPES_HELP = (
    "comma-separated: a category (documents, spreadsheets, presentations, pdf, images, video, audio, archives, text, "
    "ebooks, mapfiles, other), a Google type (google, google-docs, google-sheets, google-slides, google-drawings, "
    "google-maps, google-forms) or an extension (.heic). Repeatable."
)


class UsageError(Exception):
    pass


def add_choice_options(p: argparse.ArgumentParser) -> None:
    """The options that decide what a copy contains, shared by scan, copy and the GUI."""
    p.add_argument("--flat", action="store_true", help="put every file in one folder instead of keeping the folder structure")
    p.add_argument("--format", action="append", default=[], metavar="KIND=FMT[,FMT]", help=FORMAT_HELP)
    p.add_argument("--pdf", choices=["also", "only"], help="also save a PDF of every Google Doc, Sheet, Slides file and Drawing, or save only PDFs")
    p.add_argument("--only", action="append", default=[], metavar="TYPES", help="copy only these types. " + TYPES_HELP)
    p.add_argument("--skip", action="append", default=[], metavar="TYPES", help="leave these types out. " + TYPES_HELP)
    p.add_argument("--include", action="append", default=[], metavar="PATTERN",
                   help="only files or folders matching this pattern, e.g. 'Work/' or '*budget*' (repeatable)")
    p.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                   help="leave out files or folders matching this pattern, e.g. 'Photos/' or '*.tmp' (repeatable)")
    p.add_argument("--files-from", type=Path, metavar="LIST", help="only the paths in this file, one per line, relative to the source; a folder takes everything in it")
    p.add_argument("--no-copy", "--google-only", dest="no_copy", action="store_true", help="don't copy ordinary files this run")
    p.add_argument("--no-convert", action="store_true", help="don't download Google files this run")
    p.add_argument("--no-shortcuts", action="store_true", help=NO_SHORTCUTS_HELP)


NO_SHORTCUTS_HELP = "with the link of a shared folder: only list the shortcuts in it, instead of copying what they lead to"
SPEED_HELP = "download at most this much a second, all downloads together, e.g. 5MB or 500KB (downloads through your browser aren't slowed)"


def _speed(text: str) -> float:
    m = re.fullmatch(r"(?i)\s*(\d+(?:\.\d+)?)\s*([KMG])i?B?(?:/s)?\s*", text)
    if not m or not float(m[1]):
        raise argparse.ArgumentTypeError(f"{text!r} isn't a speed; say it like 5MB or 500KB")
    return float(m[1]) * 1024 ** (1 + "KMG".index(m[2].upper()))


def _source(text: str) -> Union[Path, str]:
    """A folder on this computer, or a link, which must stay as it is: as a path it would lose a slash."""
    return text if "://" in text or google.folder_link(text) else Path(text)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gdocout",
        description="Turn Google Docs, Sheets and Slides into Word, Excel and PowerPoint files without signing in, "
        "and copy everything else. Works on files shared 'anyone with the link': one link at a time, the link of a "
        "whole folder, or a whole Google Drive saved offline.",
    )
    p.add_argument("--version", action="version", version=f"gdocout {__version__}")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")

    s = sub.add_parser("scan", help="look through a folder and say what a copy would do (writes nothing)")
    s.add_argument("source", type=_source, help="the folder, or the link of a Google Drive folder shared 'anyone with the link'")
    add_choice_options(s)
    s.add_argument("--list", action="store_true", help="print one line for each file the copy would take: its link, a tab and its path "
                   "('gdocout link --links-from' reads such a list). With --json: every file, also those it wouldn't take, and why")
    s.add_argument("--json", action="store_true")

    c = sub.add_parser("copy", help="copy a folder, converting every Google file it can; resumable")
    c.add_argument("source", type=_source, help="the offline Google Drive folder, or the link of a Drive folder shared 'anyone with the link'")
    c.add_argument("--dest", type=Path, required=True, help="where the copy goes: an empty folder, or one gdocout copied into before (to continue)")
    add_choice_options(c)
    c.add_argument("--limit", type=int, metavar="N", help="download at most N files from Google this run (a sample, to check sharing first)")
    c.add_argument("--recheck", action="store_true", help="ask Google again about files it refused before (after an owner changed sharing)")
    c.add_argument("--no-links", action="store_true", help="don't leave a link page where a Google file couldn't be saved")
    c.add_argument("--fetch-placeholders", action="store_true", help="also ask Google Drive to download ordinary files that are only placeholders on this computer (Drive must be running and signed in); Google's own shortcut files are always asked for")
    c.add_argument("--browser", nargs="?", const="default", choices=["default", *browser.BROWSERS], help="for files that aren't shared by link: download them through your web browser, signed in to Google with an account that can open them (recommended: the account Google Drive uses). Optionally name the browser")
    c.add_argument("--downloads", type=Path, metavar="DIR", help="where that browser saves downloads (found by itself for Chrome, Edge and Brave; otherwise your system's downloads folder)")
    c.add_argument("--account", metavar="EMAIL", default="", help="with --browser and the link of a shared folder: the Google account in the browser that can open the files")
    c.add_argument("--max-workers", type=int, default=8, metavar="N", help="most downloads at once (default 8; gdocout starts lower and works up)")
    c.add_argument("--speed", type=_speed, metavar="SPEED", help=SPEED_HELP)
    c.add_argument("--json", action="store_true", help="print the summary as JSON")

    r = sub.add_parser("report", help="rebuild the HTML report of an earlier copy")
    r.add_argument("dest", type=Path)
    r.add_argument("--json", action="store_true")

    ln = sub.add_parser("link", help="download Google Drive links as files: a Doc, Sheet or Slides file, any other file, or a whole folder")
    ln.add_argument("urls", nargs="*", metavar="LINK")
    ln.add_argument("--links-from", metavar="LIST", help="also the links in this text file, one per line ('-' reads them from standard input). "
                    "What follows a link on its line is ignored, and so are lines starting with #")
    ln.add_argument("--dest", type=Path, required=True, help="folder to save into")
    ln.add_argument("--name", default="", help="save it under this name; for one link. Without the right ending, that's added")
    ln.add_argument("--if-exists", choices=["rename", "skip", "replace"], default="rename",
                    help="when a file of that name is there from before: save as 'NAME (2)' (the default), don't download, or replace it. "
                    "A whole folder always goes on in its own folder")
    ln.add_argument("--speed", type=_speed, metavar="SPEED", help=SPEED_HELP)
    ln.add_argument("--no-shortcuts", action="store_true", help=NO_SHORTCUTS_HELP)
    ln.add_argument("--format", action="append", default=[], metavar="FMT[,FMT] or KIND=FMT[,FMT]", help="e.g. pdf, docx,pdf or document=pdf")
    ln.add_argument("--pdf", choices=["also", "only"], help="also save a PDF, or only a PDF")
    ln.add_argument("--browser", nargs="?", const="default", choices=["default", *browser.BROWSERS], help="for files that aren't shared by link: download them through your web browser, signed in to Google with an account that can open them (recommended: the account Google Drive uses). Optionally name the browser")
    ln.add_argument("--account", metavar="EMAIL", default="", help="with --browser: the Google account in the browser that can open the files")
    ln.add_argument("--downloads", type=Path, metavar="DIR", help="where that browser saves downloads (found by itself for Chrome, Edge and Brave; otherwise your system's downloads folder)")
    ln.add_argument("--json", action="store_true")

    g = sub.add_parser("gui", help="open a window in your web browser with every option")
    g.add_argument("--port", type=int, default=0, help="local port (default: any free one)")
    g.add_argument("--no-browser", action="store_true", help="print the address instead of opening the browser")
    g.add_argument("--source", type=_source, help="open with this folder, or link of a shared one, already chosen (and looked through)")
    g.add_argument("--dest", type=Path, help="open with this destination already chosen")
    g.add_argument("--no-native-picker", action="store_true", help="choose folders inside the page instead of the system's folder dialog")
    return p


def _utf8_output() -> None:
    """Write UTF-8 even where the system default is older (Windows sends piped output as cp1252),
    so a file name in a non-Latin script or with an emoji can't crash a run whose output goes to Claude or a log."""
    for stream in (sys.stdout, sys.stderr):
        enc = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if enc != "utf8" and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: Optional[List[str]] = None) -> int:
    _utf8_output()
    p = build_parser()
    args = p.parse_args(argv)
    if not args.cmd:
        p.print_help()
        return run.EXIT_USAGE
    try:
        if args.cmd == "scan":
            return _scan(args)
        if args.cmd == "copy":
            return _copy(args)
        if args.cmd == "report":
            return _report(args)
        if args.cmd == "link":
            return _link(args)
        if args.cmd == "gui":
            from . import gui

            return gui.serve(port=args.port, open_browser=not args.no_browser, source=args.source, dest=args.dest,
                             native_picker=not args.no_native_picker)
    except (run.RunError, UsageError) as e:
        print(f"gdocout: {e}", file=sys.stderr)
        return getattr(e, "code", run.EXIT_USAGE)
    except KeyboardInterrupt:  # anywhere a run doesn't expect it: while looking through the folder, or writing the report
        print("gdocout: " + (run.STOPPED_BY_HAND if args.cmd == "copy" else "Stopped by hand."),
              file=sys.stderr)
        return run.EXIT_INTERRUPTED
    return run.EXIT_USAGE


KIND_ALIASES = {"docs": "document", "doc": "document", "sheets": "spreadsheet", "slides": "presentation",
                "drawings": "drawing", "maps": "map"}


def parse_formats(values: List[str], pdf: Optional[str] = None, allow_bare: bool = False) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for v in values:
        if "=" not in v:
            if not allow_bare:
                raise UsageError(f"--format wants KIND=FMT, e.g. document=pdf (got {v!r})")
            fmts = [f.strip().lower() for f in v.split(",") if f.strip()]
            matched = False
            for k in google.KINDS.values():
                mine = [f for f in fmts if f in k.exports]
                if mine:
                    out[k.name] = mine
                    matched = True
            if not matched:
                raise UsageError(f"no Google file type downloads as {v!r}")
            continue
        kind, fmts_s = (x.strip().lower() for x in v.split("=", 1))
        kind = KIND_ALIASES.get(kind, kind)
        k = google.KINDS.get(kind)
        if not k or not k.exports:
            raise UsageError(f"unknown kind {kind!r}; use one of {', '.join(n for n, x in google.KINDS.items() if x.exports)}")
        fmts = [f.strip().lower().lstrip(".") for f in fmts_s.split(",") if f.strip()]
        bad = [f for f in fmts if f not in k.exports]
        if bad or not fmts:
            raise UsageError(f"{k.label} can't be downloaded as {', '.join(bad) or 'nothing'}; choose from {', '.join(k.exports)}")
        out[kind] = fmts
    return inventory.apply_pdf(out, pdf) if pdf else out


def selection_from_args(args) -> Selection:
    try:
        sel = Selection(
            only=parse_types(args.only), skip=parse_types(args.skip),
            include=[x for x in args.include if x.strip()], exclude=[x for x in args.exclude if x.strip()],
            copy=not args.no_copy, convert=not args.no_convert,
        )
    except ValueError as e:
        raise UsageError(str(e)) from None
    if args.files_from:
        try:
            sel.files = read_list(args.files_from)
        except OSError as e:
            raise UsageError(f"couldn't read {args.files_from}: {e.strerror}") from None
    return sel


def options_from_args(args) -> run.Options:
    if args.account and isinstance(args.source, Path):
        raise UsageError("--account is for the link of a shared folder; in a folder on this computer, Google Drive's shortcut files name the account")
    return run.Options(
        source=args.source, dest=args.dest, flat=args.flat,
        formats=parse_formats(args.format, args.pdf), selection=selection_from_args(args),
        limit=args.limit, recheck=args.recheck, links=not args.no_links,
        fetch_placeholders=args.fetch_placeholders, browser=args.browser, downloads=args.downloads, account=args.account,
        max_workers=max(1, min(args.max_workers, 16)), speed=args.speed, follow=not args.no_shortcuts,
    )


def _scan(args) -> int:
    s = run.scan(args.source, args.flat, parse_formats(args.format, args.pdf), selection_from_args(args),
                 follow=not args.no_shortcuts, files=args.list)
    if args.json:
        print(json.dumps(s, indent=2, ensure_ascii=False))
        return 0
    if args.list:
        taken = [f for f in s["list"] if f["status"] == PENDING]
        for f in taken:
            print(f"{f['link'] or '-'}\t{_one_line(f['path'])}")
        rest = Counter(f["status"] for f in s["list"] if f["status"] != PENDING)
        if rest:
            print("Not in this list: " + ", ".join(f"{n} {_label(st, n)}" for st, n in rest.items()) + ". --json names them.", file=sys.stderr)
        return 0
    print(f"{s['source']}: {count(s['files'], 'file')} in {count(s['folders'], 'folder')} ({s['layout']}; {s['selection']})")
    if s["to_download"]:
        print(f"  {count(s['to_download'], 'ordinary file')} to download (Google's list of a shared folder doesn't tell sizes)")
    else:
        print(f"  {count(s['to_copy'], 'ordinary file')} to copy ({run._size(s['to_copy_bytes'])})")
    kinds = ", ".join(f"{n} {google.KINDS[k].label}" for k, n in sorted(s["google_by_kind"].items()))
    print(f"  {count(s['to_export'], 'Google file')} to download"
          + (f" (+{count(s['extra_downloads'], 'extra format')})" if s["extra_downloads"] else "")
          + (f" (all Google files: {kinds})" if kinds else ""))
    if s["by_status"].get("skipped"):
        print(f"  {s['by_status']['skipped']} left out by the rules chosen")
    print(f"  {s['estimate_note']}")
    for st, a in s["attention"].items():
        print(f"  {a['count']} {_label(st, a['count'])}: " + ", ".join(a["examples"][:3]) + (" …" if a["count"] > 3 else ""))
        if a.get("hint"):
            print(f"  {a['hint']}")
    if s["renamed"]:
        print(f"  {s['renamed']} would be renamed to avoid a clash")
    return 0


def _one_line(path: str) -> str:
    return "".join("?" if shared.breaks(c) else c for c in path)


def _label(status: str, n: int) -> str:
    return "shortcuts, not followed" if status == LINK and n > 1 else LABELS[status].lower()


def _copy(args) -> int:
    res = run.copy_library(options_from_args(args))
    s = res.summary
    if args.json:
        print(json.dumps(s, indent=2, ensure_ascii=False))
    else:
        print_summary(s)
    return res.code


def print_summary(s: Dict[str, object]) -> None:
    counts = s["counts"]
    print()
    print(report.failed_note(s) or ("Done." if s["finished"] else "Stopped. " + s["stopped"] if s["stopped"]
                                 else "Not finished yet: run the same command again to continue."))
    for st, label in LABELS.items():
        if counts.get(st):
            print(f"  {counts[st]:>6}  {label}")
    extra = s.get("extra_formats") or {}
    if extra:
        print("  extra formats: " + ", ".join(f"{n} {LABELS.get(k, k).lower()}" for k, n in extra.items()))
    for st, a in s["attention"].items():
        print(f"\n{a['label']} ({a['count']}):")
        for p in a["examples"]:
            print(f"  {p}")
        if a["count"] > len(a["examples"]):
            print(f"  … and {a['count'] - len(a['examples'])} more in the report")
        if a.get("hint"):
            print(a["hint"])
    print(f"\nReport: {s['report']}")


def _report(args) -> int:
    dest = args.dest.expanduser().resolve()
    db = dest / STATE_DIR / "state.db"
    if not os.path.exists(db):
        raise run.RunError(f"{args.dest} has no gdocout run in it.")
    try:
        st = State(db)
        try:
            entries = list(st.load().values())
            summary = st.get_dict("summary")
        finally:
            st.close()
    except sqlite3.Error as err:
        raise run.saving_failed(db, err) from None
    try:
        out = report.write(dest / REPORT_NAME, entries, summary)
    except OSError as err:
        raise run.saving_failed(dest / REPORT_NAME, err) from None
    print(json.dumps({"report": str(out), "files": len(entries)}) if args.json else f"Report: {out}")
    return 0


_Like = Optional[Tuple[Optional[int], Optional[float]]]


def read_links(source: str) -> List[str]:
    """One link per line, whatever follows it. A list of `scan --list` has a "-" for a file without one."""
    try:
        data = sys.stdin.buffer.read() if source == "-" else Path(source).expanduser().read_bytes()
        wide = data.startswith((b"\xff\xfe", b"\xfe\xff"))  # how Windows PowerShell saves what a command prints
        lines = re.split(r"\r\n|\r|\n", data.decode("utf-16" if wide else "utf-8-sig"))  # only these: a name can hold others
    except OSError as e:
        raise UsageError(f"couldn't read {source}: {e.strerror}") from None
    except UnicodeDecodeError:
        raise UsageError(f"{'the list' if source == '-' else source} isn't a text file") from None
    firsts = [line.split()[0] for line in lines if line.strip()]
    return [w for w in firsts if w != "-" and not w.startswith("#")]


class _Taker:
    """Decides under which name a file is saved. Two different files of one name in one command both stay, whatever the
    choice: what this run saved itself never counts as being there from before.

    `like` is an ordinary file's size and date. By those its own copy is known among several of one name. Google makes an
    Office file anew each time, so for those there's only the name.
    """

    def __init__(self, dest: Path, name: str = "", if_exists: str = "rename"):
        self.dest, self.name, self.if_exists = dest, shared.clean(name) if name else "", if_exists
        self.used: Set[str] = set()  # the paths of this run's files
        self.sure: Set[str] = set()  # of those, the ones that certainly hold them
        self.link = 0  # which one of the command it is
        self.new: List[Tuple[Path, str, str, int]] = []  # with "replace": what waits beside an older file, and its link
        self.lost: List[Tuple[int, Optional[Set[str]]]] = []  # links that failed, and the formats they had led to; None: any
        self.note = ""  # what there is to say about the last answer
        self.left = dest  # the file wants() left alone

    def __call__(self, name: str, fmt: str, came: Optional[Path] = None) -> Optional[Path]:
        """The path to save to, or None when it's there already and should stay. `came`: an ordinary file, downloaded."""
        st = came.stat() if came else None
        like = (st.st_size, st.st_mtime) if st else None
        if not self.wants(name, fmt, like):
            return None
        path, same = self._find(name, fmt, like, came)
        if self.if_exists == "replace" and not same:
            path = _free_name(self.dest, self.name or name, fmt)
            self.new.append((path, name, fmt, self.link))
        self._claim(path, True)
        return path

    def replace(self, results: List[Dict[str, object]]) -> None:
        """With "replace": put the new files in the place of the older ones. That waits until all links are done, because
        nothing tells whose copy an older file is: it may be the last one of a link that failed this time."""
        for new, name, fmt, link in self.new:
            there, _ = self._there(name, fmt)
            old = next((p for p in there if inventory.norm(str(p)) not in self.sure), None)
            to, note = old, ""
            if not old:  # the first number that's free by now
                to = _free_name(self.dest, self.name or name, fmt, lambda p: p != new and os.path.lexists(p))
            elif any(other != link and (formats is None or fmt.lower() in formats) for other, formats in self.lost):
                to, note = new, f"saved beside {old.name}, which may be the last copy of a link here that failed"
            if to != new:
                try:
                    os.replace(new, to)
                    self._claim(to, True)
                except OSError as err:
                    to, note = new, f"couldn't replace {to.name} ({err.strerror or err}); saved beside it"
            for r in results:
                if r.get("file") == str(new):
                    r["file"] = str(to)
                    if note:
                        r["note"] = f"{r['note']}; {note}" if r.get("note") else note

    def wants(self, name: str, fmt: str, like: _Like = None) -> bool:
        self.note = ""
        if self.if_exists != "skip":
            return True
        path, same = self._find(name, fmt, like)
        if not os.path.lexists(path):
            return True
        self._claim(path, same)
        self.left = path
        self.note = ("it was there already" if same else "a file of this name was there already" if not like else
                     "a file of this name was there already, but of another size or date: an older one, or a different file. "
                     "'--if-exists rename' saves this one beside it")
        return False

    def _claim(self, path: Path, same: bool) -> None:
        self.used.add(inventory.norm(str(path)))
        if same:
            self.sure.add(inventory.norm(str(path)))

    def _find(self, name: str, fmt: str, like: _Like, came: Optional[Path] = None) -> Tuple[Path, bool]:
        """(its path, whether its own copy is there already)"""
        if self.if_exists == "rename":
            return _free_name(self.dest, self.name or name, fmt), False
        there, free = self._there(name, fmt)
        filecmp.clear_cache()  # it goes by path, size and date, and another file can have come to have all three
        own = next((p for p in there if inventory.norm(str(p)) not in self.sure and _is_like(p, like)
                    and (not came or filecmp.cmp(p, came, shallow=False))), None)
        if own:
            return own, True
        return next((p for p in there if inventory.norm(str(p)) not in self.used), free), False

    def _there(self, name: str, fmt: str) -> Tuple[List[Path], Path]:
        """The files that have this name, with or without a number, and the first one that's free."""
        there: List[Path] = []
        free = _free_name(self.dest, self.name or name, fmt, lambda p: os.path.lexists(p) and (os.path.isdir(p) or not there.append(p)))
        return there, free


def _is_like(path: Path, like: _Like) -> bool:
    if not like or None in like:
        return False
    try:
        st = os.stat(path)
    except OSError:
        return False
    return st.st_size == like[0] and abs(st.st_mtime - like[1]) <= 2  # some disks keep only every second second


def _there(url: str, take: _Taker) -> Dict[str, object]:
    return {"url": url, "status": SKIPPED, "file": str(take.left), "note": take.note}


def _link(args) -> int:
    args.urls = [*args.urls, *(read_links(args.links_from) if args.links_from else [])]
    if not args.urls:
        raise UsageError("the list holds no links" if args.links_from else "which link? Give one or more, or a list with --links-from")
    if args.name and len(args.urls) > 1:
        raise UsageError(f"--name is for one link, and there are {len(args.urls)}")
    formats = parse_formats(args.format, args.pdf, allow_bare=True)
    dest = args.dest.expanduser().resolve()
    run.check_drive(dest)
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except FileExistsError as e:  # Windows says this about a file further up the path too, and names that file
        in_the_way = args.dest if dest.exists() else e.filename or args.dest
        raise run.RunError(f"{in_the_way} exists and isn't a folder.") from None
    except OSError as e:
        raise run.RunError(f"couldn't create {args.dest} ({e.strerror or e})") from None
    http = fetch.Http(speed=args.speed)
    args.take = _Taker(dest, args.name, args.if_exists)
    results, code = [], 0
    slowed: List[bool] = []  # not empty once Google has slowed one download down for good; the rest needn't wait again
    ids = {parsed[1] for parsed in map(google.parse_link, args.urls) if parsed}
    for args.take.link, url in enumerate(args.urls):
        if google.folder_link(url):
            res = _one_folder(http, url, dest, formats, args) if not slowed else {
                "url": url, "status": FAILED, "note": SLOWED, "code": run.EXIT_THROTTLED}
            results.append(res)
            ended = res.pop("code")
            code = max(code, ended)
            if ended == run.EXIT_INTERRUPTED:
                args.take.lost.append((-1, None))  # the links after it
                break
            if ended == run.EXIT_THROTTLED:
                slowed.append(True)
            continue
        for res in _one_link(http, url, dest, formats, args, ids, slowed):
            results.append(res)
            if res["status"] not in (*DONE, SKIPPED):
                code = max(code, 1)
                parsed = google.parse_link(url)
                if parsed and res["status"] != NO_FORMAT:
                    args.take.lost.append((args.take.link, set(inventory.wanted_formats(google.KINDS[parsed[0]], formats)) if parsed[0] else None))
    args.take.replace(results)
    if args.json:
        print(json.dumps({"results": results}, indent=2, ensure_ascii=False))
    else:
        for r in results:
            print(f"{'Left alone' if r['status'] == SKIPPED else LABELS.get(r['status'], r['status'])}: {r['url']}" + (f" → {r['file']}" if r.get("file") else "") + (f"  ({r['note']})" if r.get("note") else ""))
    return code


SLOWED = "Google asked to slow down. Wait a few minutes and run the same command again."


def _one_link(http: fetch.Http, url: str, dest: Path, formats: Dict[str, List[str]], args=None, ids=frozenset(),
              slowed: Optional[List[bool]] = None) -> List[Dict[str, object]]:
    slowed = [] if slowed is None else slowed
    take = getattr(args, "take", None) or _Taker(dest)
    parsed = google.parse_link(url)
    if not parsed:
        return [{"url": url, "status": "failed", "note": "not a link to a Google file or a Google Drive folder"}]
    kind_name, gid, key = parsed
    kinds = [kind_name] if kind_name else ["document", "spreadsheet", "presentation"]
    last: List[Dict[str, object]] = []
    refused: List[Dict[str, object]] = []
    if not kind_name:  # an ordinary file, or a Google file whose link doesn't say so: then Drive has no file to hand out
        got = _ordinary_file(http, url, gid, key, dest, slowed, take)
        if got["status"] in ("not_shared", "download_off"):  # it's one or the other, and a Google file has more ways out
            refused = [got]
        elif got["status"] != "not_found":
            return [got]
    for kn in kinds:
        kind = google.KINDS[kn]
        if not kind.exports:
            return [{"url": url, "status": "no_offline_format", "note": kind.why_none}]
        out_list: List[Dict[str, object]] = []
        for fmt in inventory.wanted_formats(kind, formats):
            tmp_name = f"{gid}.{fmt}"
            e = Entry(rel=tmp_name, kind=kn, ext="", gid=gid, key=key, fmt=fmt)
            tmp = dest / (tmp_name + ".download")
            try:
                out = fetch.Outcome(THROTTLE, FAILED, note=SLOWED) if slowed else _patiently(
                    lambda: fetch.export(http, e, tmp, want=lambda r: take.wants(r.filename, fmt)))
                if out.status == SKIPPED:
                    out_list.append({**_there(url, take), "kind": kind.label, "format": fmt})
                    continue
                if out.status == CONVERTED:
                    final = take(out.filename or tmp_name, fmt)
                    if not final:  # it came without a name, or a file of that name appeared meanwhile
                        _remove(tmp)
                        out_list.append({**_there(url, take), "kind": kind.label, "format": fmt})
                        continue
                    tmp.replace(final)
            except OSError as err:
                out = fetch.Outcome(OK, FAILED, note=f"couldn't save it ({err.strerror or err})")
                _remove(tmp)
            if out.signal == THROTTLE:
                slowed.append(True)
            if out.status == CONVERTED:
                out_list.append({"url": url, "status": CONVERTED, "kind": kind.label, "format": fmt, "file": str(final),
                                 "facts": out.facts, "warnings": out.warnings})
                continue
            if args is not None and getattr(args, "browser", None) and out.status in ("not_shared", "download_off"):
                got = _link_via_browser(kind, gid, key, fmt, dest, args, ids)
                if got.get("status") in (CONVERTED, SKIPPED):
                    out_list.append({"url": url, "kind": kind.label, "format": fmt, **got})
                    continue
                why = str(got.get("note"))
                out.note += f" {why}" if why.startswith(browser.UNFIT) else f" Your browser couldn't download it either: {why}"
            out_list.append({"url": url, "status": out.status or "failed", "format": fmt, "note": out.note})
            if out.status in RECHECK:
                break  # a refusal applies to every format; anything else may not
        if refused and out_list and out_list[0]["status"] in ("not_shared", "download_off"):
            break  # what it is can't be known, so nothing is said about a document
        if out_list and (kind_name or out_list[0]["status"] != "not_found"):
            return out_list
        last = out_list
    if refused and getattr(args, "browser", None):
        refused[0]["note"] += (" Your browser couldn't get it as a Google Doc. If it's another kind of file, such as a PDF, "
                               "download it in the browser yourself: gdocout uses the browser for Google files only.")
    return refused or last


def _ordinary_file(http: fetch.Http, url: str, gid: str, key: str, dest: Path, slowed: List[bool], take: _Taker) -> Dict[str, object]:
    tmp = dest / (gid + ".download")

    def want(r: fetch.Response) -> bool:
        name = shared.clean(r.filename)
        return take.wants(name, shared.ending(name)[1:], (r.size, r.modified))

    try:
        out = fetch.Outcome(THROTTLE, FAILED, note=SLOWED) if slowed else _patiently(
            lambda: fetch.download(http, Entry(rel=gid, kind="file", ext="", gid=gid, key=key), tmp, want=want))
        name = shared.clean(out.filename)
        if out.status == SKIPPED:
            return _there(url, take)
        if out.status == COPIED:
            final = take(name, shared.ending(name)[1:], tmp)
            if not final:
                _remove(tmp)
                return _there(url, take)
            tmp.replace(final)
            return {"url": url, "status": COPIED, "file": str(final)}
    except OSError as err:
        out = fetch.Outcome(OK, FAILED, note=f"couldn't save it ({err.strerror or err})")
        _remove(tmp)
    if out.signal == THROTTLE:
        slowed.append(True)
    return {"url": url, "status": out.status or FAILED, "note": out.note}


def _one_folder(http: fetch.Http, url: str, dest: Path, formats: Dict[str, List[str]], args) -> Dict[str, object]:
    """A whole folder goes into one of its own, named after it. The same command later continues there."""
    try:
        into = dest / (args.take.name or shared.name_of(http, google.folder_link(url), _pause))
        res = run.copy_library(run.Options(source=url, dest=into, formats=formats, http=http,
                                           browser=args.browser, downloads=args.downloads, account=args.account,
                                           follow=not args.no_shortcuts))
    except shared.FolderError as err:
        return {"url": url, "status": FAILED, "note": str(err), "code": run.EXIT_THROTTLED if err.throttled else run.EXIT_FAILED}
    except run.RunError as err:
        return {"url": url, "status": FAILED, "note": str(err), "code": getattr(err, "code", run.EXIT_USAGE)}
    s = res.summary
    done = sum(n for st, n in s["counts"].items() if st in DONE)
    rest = ", ".join(f"{n} {_label(st, n)}" for st, n in s["counts"].items() if st not in DONE)
    code = res.code or (run.EXIT_FAILED if s["files"] and not done else run.EXIT_OK)
    return {"url": url, "status": COPIED if code == run.EXIT_OK else FAILED, "file": str(into), "counts": s["counts"], "report": s["report"],
            "note": f"{done} of {count(s['files'], 'file')} saved" + (f"; {rest}" if rest else "") + f". Report: {s['report']}", "code": code}


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _patiently(ask: Callable[[], fetch.Outcome]) -> fetch.Outcome:
    """Up to three tries when Google asks to slow down or an answer doesn't come through. One that got a good part of
    a big file further doesn't count."""
    waits = [2.0, 8.0]
    while True:
        out = ask()
        if out.signal not in (THROTTLE, TRANSIENT):
            return out
        if not waits and not out.grew:
            break
        wait = 2.0 if out.grew else waits.pop(0)
        _pause(wait if out.retry_after is None else min(30.0, out.retry_after))
    if out.signal == THROTTLE:
        return fetch.Outcome(out.signal, FAILED, note=SLOWED)
    return fetch.Outcome(out.signal, FAILED, note=f"gave up after 3 tries: {out.note}")


def _watched_folder(args) -> Path:
    """Where the browser's downloads are expected. Found once, and said once if it wasn't the user who named it."""
    if getattr(args, "watched", None) is None:
        args.watched = browser.downloads_folder(args.browser, args.downloads)
        if not args.downloads:
            print(f"Watching {args.watched} for the downloads. If your browser saves them elsewhere, stop and pass --downloads FOLDER.",
                  file=sys.stderr, flush=True)
    return args.watched


def _link_via_browser(kind, gid: str, key: str, fmt: str, dest: Path, args, ids=frozenset()) -> Dict[str, object]:
    folder = _watched_folder(args)
    url = google.as_account(google.export_url(kind, gid, fmt, key), args.account)
    before = browser.snapshot(folder)
    try:
        browser.open_url(url, args.browser)
    except browser.BrowserError as e:
        return {"status": "failed", "note": str(e)}
    d = browser.wait_for_download(folder, before, {"." + fmt}, timeout=60, gid=gid, others=ids)
    got = d.path
    if got is None:
        if d.left:
            return {"status": "failed", "note": browser.unfit_note(folder, d.left)}
        return {"status": "failed", "note": f"nothing arrived in {folder} within 60 s"}
    check = validate.check_file(got, fmt)
    if not check.ok:
        return {"status": "failed", "note": f"{got.name} isn't a valid .{fmt} ({check.problem})"}
    # Only the contents are copied, never the browser's note of where it came from; the download goes last.
    take = getattr(args, "take", None) or _Taker(dest)
    if not take.wants(got.name, fmt):
        if d.guessed:  # it may be another download of the user's, and here it would be gone
            take.note += f". The download, {got.name}, was left in {folder}"
        else:
            _remove(got)
        return {k: v for k, v in _there(url, take).items() if k != "url"}
    final = take(got.name, fmt)
    part = final.with_name(final.name + fetch.PARTIAL)
    try:
        shutil.copyfile(got, part)
        if validate.sha256(part) != validate.sha256(got):
            return {"status": "failed", "note": f"{got.name} couldn't be copied whole; it was left in {folder}"}
        os.replace(part, final)
    except OSError as err:
        return {"status": "failed", "note": f"{got.name} couldn't be saved ({err.strerror or err}); it was left in {folder}"}
    finally:
        _remove(part)
    fetch.unhide(final)
    _remove(got)  # if that fails, it stays in the downloads folder too, which does no harm
    out: Dict[str, object] = {"status": CONVERTED, "file": str(final), "facts": check.facts, "warnings": check.warnings, "via": "browser"}
    if d.guessed:
        out["note"] = f"took the first new file that arrived in {folder}: {got.name}"
    return out


def _free_name(dest: Path, name: str, fmt: str, taken: Callable[[Path], bool] = os.path.exists) -> Path:
    name = name.replace("/", "_").replace("\\", "_").strip() or f"download.{fmt}"
    if fmt and not name.lower().endswith("." + fmt.lower()):
        name += "." + fmt
    base, ext = (name[: -len(fmt) - 1], name[-len(fmt) - 1:]) if fmt else (name, "")
    cand, n = dest / name, 2
    while taken(cand):
        cand, n = dest / f"{base} ({n}){ext}", n + 1
    return cand


if __name__ == "__main__":
    sys.exit(main())
