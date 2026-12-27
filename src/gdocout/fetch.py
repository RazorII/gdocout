"""Download a Google file without signing in, and work out what Google's answer means.

What Google answers, measured 2026-10-24 on files shared "anyone with the link":

| Export link        | Its view page | Meaning                                |
|--------------------|---------------|----------------------------------------|
| 200 and the file   | -             | downloaded                             |
| 401                | 200           | viewable, but the owner turned download off |
| 401                | 401           | not shared by link                     |
| 404                | 404           | deleted, or a wrong ID                 |

So a 401 on its own can't tell "download turned off" from "private"; one extra
request to the view page settles it. No cookies are kept or sent, ever.

Every connection checks Google's certificate. python.org's Python for Mac comes
without any certificates until its "Install Certificates" step has run; then
Apple's own list is used instead, unless SSL_CERT_FILE or SSL_CERT_DIR names
another one. Checking is never turned off.
"""

from __future__ import annotations

import errno
import html
import os
import re
import socket
import ssl
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote

from . import __version__, google, validate
from .model import CONVERTED, COPIED, DOWNLOAD_OFF, FAILED, NOT_FOUND, NOT_SHARED, SKIPPED, Entry
from .pacing import OK, THROTTLE, TRANSIENT

USER_AGENT = f"gdocout/{__version__} (+https://github.com/RazorII/gdocout)"
PARTIAL = ".gdocout-partial"
CHUNK = 1 << 16
WORTH = 1 << 20  # a part of a download is kept to go on from later if it has at least this many bytes
NO_ROOM = (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))  # a full disk, or a quota that's used up
APPLE_CERTIFICATES = "/etc/ssl/cert.pem"  # every Mac has this list
NO_CERTIFICATES = (
    "This Python has no certificates, so it can't check that it's really talking to Google. If it came from python.org, "
    "open its folder in Applications and double-click \"Install Certificates\"."
)


@dataclass
class Response:
    status: int = 0
    content_type: str = ""
    final_url: str = ""
    retry_after: Optional[float] = None
    head: bytes = b""  # first bytes of the body
    filename: str = ""  # from Content-Disposition
    modified: Optional[float] = None  # from Last-Modified
    size: Optional[int] = None  # of the whole file, also when only the rest of it comes
    error: str = ""  # network failure, when there's no HTTP answer at all
    final: bool = False  # that failure is a certificate problem: trying again can't help
    stale: bool = False  # what was there to go on from isn't a part of this file (any more)
    unwanted: bool = False  # the caller didn't want a file of that name, so it wasn't downloaded


@dataclass
class Outcome:
    signal: str  # OK, THROTTLE or TRANSIENT, for the pacer
    status: str = ""  # an Entry status, when the file's fate is decided
    note: str = ""
    retry_after: Optional[float] = None
    facts: Dict[str, object] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    out_size: Optional[int] = None
    filename: str = ""
    grew: bool = False  # a try that broke off, but got further than the one before


def _holds_certificates(ctx: ssl.SSLContext) -> bool:
    if ctx.cert_store_stats()["x509"]:
        return True
    # A folder of certificates (common on Linux) is read only when one is needed, so it doesn't count above.
    folders = os.environ.get("SSL_CERT_DIR", ssl.get_default_verify_paths().openssl_capath)
    for folder in folders.split(os.pathsep):  # the setting can name several
        try:
            if any(re.fullmatch(r"[0-9a-f]{8}\.\d+", name) for name in os.listdir(folder)):
                return True
        except OSError:
            pass
    return False


def _useless_setting() -> str:
    """Which setting left Python without certificates; empty when neither is there. An empty value counts as one:
    with SSL_CERT_FILE="" Python looks for a file without a name, and not for its usual one."""
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        value = os.environ.get(name)
        if value is not None:
            what = f"points to {value}, which isn't there, can't be read or holds no certificates Python can use" if value else "is set but empty"
            return f"{name} {what}. Correct or remove that setting, then run the same command again."
    return ""


def _tls_context() -> ssl.SSLContext:
    """Python's own checking context; on a Mac whose Python holds no certificate, with Apple's list loaded.
    Not if a setting names another list: a mistyped one must be said, not replaced in silence."""
    ctx = ssl.create_default_context()
    if sys.platform == "darwin" and not _holds_certificates(ctx) and not _useless_setting():
        try:
            ctx.load_verify_locations(cafile=APPLE_CERTIFICATES)
        except OSError:  # ssl.SSLError is one too
            pass
    return ctx


class NoRedirectToSorry(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but stop at Google's "unusual traffic" page so it reads as a throttle."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if "/sorry/" in newurl:
            raise urllib.error.HTTPError(newurl, 429, "Google rate limit page", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _Brake:
    """Keeps all downloads together under so many bytes a second."""

    def __init__(self, speed: Optional[float]):
        self.speed, self.free, self.lock = speed, 0.0, threading.Lock()

    def took(self, size: int) -> None:
        if not self.speed:
            return
        with self.lock:
            now = time.monotonic()
            self.free = max(self.free, now - 1) + size / self.speed  # a second it had to wait for data can be made up for
            pause = self.free - now
        if pause > 0:
            time.sleep(pause)


class Http:
    def __init__(self, timeout: float = 120, rewrite: Optional[Callable[[str], str]] = None, speed: Optional[float] = None):
        self.timeout = timeout
        self.brake = _Brake(speed)
        self.rewrite = rewrite or (lambda u: u)
        # No HTTPCookieProcessor: nothing is remembered between requests.
        self.tls = _tls_context()
        self.opener = urllib.request.build_opener(NoRedirectToSorry(), urllib.request.HTTPSHandler(context=self.tls))

    def get(self, url: str, headers: Optional[Dict[str, str]] = None, save_to: Optional[Path] = None,
            most: int = 4096, resume: bool = False, want: Optional[Callable[[Response], bool]] = None,
            stop: Callable[[], bool] = lambda: False) -> Response:
        """`resume`: go on from what's in `save_to`, and leave there what came if it breaks off.
        `want` is asked once the file's name, size and date are known, before its content is downloaded.
        `stop` is asked while the content comes in: for a file that can be continued later."""
        start, since = _begun(save_to) if resume and save_to else (0, 0.0)
        at = max(0, start - 1)  # its last byte once more: past the end there's no answer, and the part may be complete
        req = urllib.request.Request(self.rewrite(url), headers={
            "User-Agent": USER_AGENT, **(headers or {}), **({"Range": f"bytes={at}-"} if start else {})})
        r = Response()
        try:
            resp = self.opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            r.status, r.final_url = e.code, e.geturl() or url
            r.content_type = (e.headers or {}).get("Content-Type", "") if e.headers else ""
            r.retry_after = _retry_after(e.headers.get("Retry-After") if e.headers else None)
            r.stale = bool(start) and e.code == 416
            try:
                r.head = e.read(4096)
            except Exception:
                pass
            return r
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, HTTPException, OSError) as e:
            why = getattr(e, "reason", e)
            r.error = str(why)[:200]
            if isinstance(why, ssl.SSLCertVerificationError):
                r.final = True
                if not _holds_certificates(self.tls):
                    r.error = _useless_setting() or NO_CERTIFICATES
            return r
        with resp:
            r.status = resp.status
            r.final_url = resp.geturl()
            r.content_type = resp.headers.get("Content-Type", "")
            r.filename = _filename(resp.headers.get("Content-Disposition", ""))
            r.modified = _date(resp.headers.get("Last-Modified"))
            length, part_of = resp.headers.get("Content-Length") or "", resp.headers.get("Content-Range") or ""
            whole = part_of.rpartition("/")[2] if r.status == 206 else ""
            r.size = int(whole) if whole.isdigit() else (at if r.status == 206 else 0) + int(length) if length.isdigit() else None
            if want and r.status in (200, 206) and r.filename and not want(r):
                r.unwanted = True
                return r
            page = False
            if start:
                same = r.modified is not None and abs(r.modified - since) <= 2  # some disks keep only every second second
                on = part_of.startswith(f"bytes {at}-")
                r.stale = r.status == 206 and not (same and on) or r.status == 200 and bool(r.filename)
                if r.stale:
                    return r
                page = r.status != 206  # not the file: what's there stays as it is
            try:
                if save_to is None or page:
                    r.head = resp.read(most)
                else:
                    with open(save_to, "ab" if start else "wb") as f:
                        first, here = True, at
                        while True:
                            block = resp.read(CHUNK)
                            if not block:
                                break
                            if first and not start:
                                r.head = block[:4096]
                            f.write(block[1:] if first and start else block)
                            first, here = False, here + len(block)
                            self.brake.took(len(block))
                            if here != r.size and stop():
                                r.error = "stopped"
                                break
                        f.flush()
                        os.fsync(f.fileno())
                    if r.size is not None and here != r.size and not r.error:  # Python doesn't mind an answer that ends early
                        r.error = f"the download broke off ({max(here, start)} of {r.size} bytes)"
            except (socket.timeout, TimeoutError, ConnectionError, HTTPException, OSError) as e:
                if getattr(e, "errno", None) in NO_ROOM:  # the disk, not the connection: another try can't help
                    raise
                r.error = f"the download broke off ({str(e)[:120]})"
            finally:
                if resume and save_to and r.modified and not page:  # the mark by which a later try knows its part
                    _set_date(save_to, r.modified)
        return r


def _begun(part: Path) -> Tuple[int, float]:
    """How much of a download is there already, and the date Google gave that file. Only a plain file counts: through a
    link, a download would go on in a file somewhere else."""
    try:
        st = os.lstat(part)
    except OSError:
        return 0, 0.0
    return (st.st_size, st.st_mtime) if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 else (0, 0.0)


def _set_date(path: Path, date: float) -> None:
    try:
        os.utime(path, (date, date))
    except OSError:
        pass


def unhide(path: Path) -> None:
    """Clear macOS's hidden flag on a file gdocout wrote.

    iCloud Drive's file provider has been seen to flag freshly renamed files hidden,
    which makes them vanish from Finder. A copy that can't be seen is no copy.
    """
    flags = getattr(os.stat(path), "st_flags", 0)
    if flags & getattr(stat, "UF_HIDDEN", 0):
        try:
            os.chflags(path, flags & ~stat.UF_HIDDEN)
        except OSError:
            pass


def _retry_after(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError):
            return None


def _date(value: Optional[str]) -> Optional[float]:
    try:
        return parsedate_to_datetime(value).timestamp() if value else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _filename(disposition: str) -> str:
    # attachment; filename="x.docx"; filename*=UTF-8''x%20y.docx
    star = disposition.split("filename*=")
    if len(star) > 1:
        value = star[1].split(";")[0].strip()
        if "''" in value:
            return unquote(value.split("''", 1)[1])
    quoted = re.search(r'filename="((?:[^"\\]|\\.)*)"', disposition)
    if quoted:  # a name may hold a semicolon
        return re.sub(r"\\(.)", r"\1", quoted.group(1))
    plain = disposition.split("filename=")
    if len(plain) > 1:
        return plain[1].split(";")[0].strip().strip('"')
    return ""


def throttled(r: Response) -> bool:
    if r.status == 429 or "/sorry/" in r.final_url:
        return True
    head = r.head.lower()
    return r.status in (403, 503) and (b"unusual traffic" in head or b"automated queries" in head)


def page_title(head: bytes) -> str:
    """The <title> of an HTML answer, to quote Google's own words in the report."""
    m = re.search(rb"<title[^>]*>(.*?)</title>", head, re.I | re.S)
    if not m:
        return ""
    return " ".join(html.unescape(m.group(1).decode("utf-8", "replace")).split())[:120]


def export(http: Http, entry: Entry, dest: Path, place: Optional[Callable[[Path], Path]] = None,
           want: Optional[Callable[[Response], bool]] = None) -> Outcome:
    """Download one Google file to dest, validate it, and say what happened.

    `place` takes the finished, checked file to where it belongs and returns that path; without it, that's dest.
    """
    kind = google.KINDS[entry.kind]
    url = google.export_url(kind, entry.gid, entry.fmt, entry.key)
    headers = google.key_header(entry.gid, entry.key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + PARTIAL)
    try:
        r = http.get(url, headers, save_to=part, want=want)
        if r.unwanted:
            return Outcome(OK, SKIPPED, filename=r.filename)
        if r.error:
            return _network_failure(r)
        if throttled(r):
            return Outcome(THROTTLE, retry_after=r.retry_after)
        if r.status >= 500:
            return Outcome(TRANSIENT, note=f"Google answered {r.status}")
        if r.status == 200 and "accounts.google." not in r.final_url:
            check = validate.check_file(part, entry.fmt)
            if not check.ok:
                title = page_title(r.head)
                note = check.problem or "the download isn't a valid file"
                return Outcome(OK, FAILED, note=note + (f" (the page said: {title})" if title else ""))
            size = part.stat().st_size
            if entry.mtime:  # before it's put in place: this time is how a later run knows the file as gdocout's
                try:
                    os.utime(part, (entry.mtime, entry.mtime))
                except OSError:
                    pass
            if place:
                dest = place(part)
            else:
                os.replace(part, dest)
            unhide(dest)
            return Outcome(OK, CONVERTED, facts=check.facts, warnings=check.warnings, out_size=size, filename=r.filename)
        if r.status == 401 or "accounts.google." in r.final_url:
            return _why_refused(http, kind, entry)
        if r.status == 403:
            # Not the "download turned off" answer (that is a 401, measured). A 403
            # can be a temporary download limit on a busy file, so it stays retryable.
            title = page_title(r.head)
            return Outcome(OK, FAILED, note="Google refused the download (403). This can be a temporary limit "
                           "on a much-downloaded file; running gdocout again later retries it."
                           + (f" The page said: {title}" if title else ""))
        if r.status in (404, 410):
            note = "Google has no file with this ID: it was deleted, or the shortcut is wrong."
            if entry.key:
                note += " (It carries a resource key, which was sent; the owner may have reset the link.)"
            return Outcome(OK, NOT_FOUND, note=note)
        title = page_title(r.head)
        return Outcome(OK, FAILED, note=f"Google answered {r.status}" + (f": {title}" if title else ""))
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass


def download(http: Http, entry: Entry, dest: Path, place: Optional[Callable[[Path], Path]] = None,
             want: Optional[Callable[[Response], bool]] = None, stop: Callable[[], bool] = lambda: False) -> Outcome:
    """Download an ordinary file (a PDF, a photo) that is shared by link, as it is. Works like export().

    A file comes with a name; every page Google answers instead, also with "200 OK", comes without one.
    What came before a download broke off stays beside `dest`, and the next call goes on from there.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + PARTIAL)
    later, before = False, _begun(part)[0]
    if not before and os.path.lexists(part):
        os.unlink(part)
    try:
        while True:
            r = http.get(google.download_url(entry.gid, entry.key), {"Accept-Language": "en", **google.key_header(entry.gid, entry.key)},
                         save_to=part, resume=True, want=want, stop=stop)
            if not r.stale:
                break
            part.unlink()  # it changed on Google Drive since: from the beginning
        if r.unwanted:
            return Outcome(OK, SKIPPED, filename=r.filename)
        later = bool(r.error) or r.status == 429 or r.status >= 500 or r.status == 403
        if r.error:
            out = _network_failure(r)
            out.grew = _begun(part)[0] >= before + WORTH
            return out
        if throttled(r):
            later = True
            return Outcome(THROTTLE, retry_after=r.retry_after)
        if r.status >= 500:
            return Outcome(TRANSIENT, note=f"Google answered {r.status}")
        if r.status in (404, 410):
            return Outcome(OK, NOT_FOUND, note="Google has no file with this ID: it was deleted, or the link is wrong.")
        if r.status == 401 or "accounts.google." in r.final_url:
            return Outcome(OK, NOT_SHARED, note="Not shared with 'anyone with the link'; Google wants a sign-in.")
        title = page_title(r.head)
        if r.status == 200 and not r.filename and "can't download" in title.lower().replace("\u2019", "'"):
            return Outcome(OK, DOWNLOAD_OFF, note="Google doesn't let it be downloaded: its owner turned that off, or the link "
                           "is to a shortcut.")
        if r.status not in (200, 206) or not r.filename:
            later = True
            return Outcome(OK, FAILED, note=f"Google answered {r.status} without the file" + (f": {title}" if title else "")
                           + ". This can be a temporary limit on a much-downloaded file; running gdocout again later retries it.")
        size, later = part.stat().st_size, True  # if it can't be put in place now, the next try needn't download it again
        if place:
            dest = place(part)
        else:
            os.replace(part, dest)
        unhide(dest)
        return Outcome(OK, COPIED, out_size=size, filename=r.filename)
    except KeyboardInterrupt:
        later = True
        raise
    finally:
        try:
            if not later or part.stat().st_size < WORTH:
                part.unlink()
        except OSError:
            pass


def _network_failure(r: Response) -> Outcome:
    return Outcome(OK, FAILED, note=r.error) if r.final else Outcome(TRANSIENT, note=r.error)


def _why_refused(http: Http, kind: google.Kind, entry: Entry) -> Outcome:
    url = google.view_url(kind, entry.gid, entry.key)
    if not url:
        return Outcome(OK, NOT_SHARED, note="Google wants a sign-in for this file.")
    v = http.get(url, google.key_header(entry.gid, entry.key))
    if v.error:
        return _network_failure(v)
    if throttled(v):
        return Outcome(THROTTLE, retry_after=v.retry_after)
    if v.status == 200 and "accounts.google." not in v.final_url:
        return Outcome(
            OK, DOWNLOAD_OFF,
            note="Anyone with the link can view it, but its owner turned off downloading for viewers.",
        )
    if v.status in (401, 403) or "accounts.google." in v.final_url:
        return Outcome(OK, NOT_SHARED, note="Not shared with 'anyone with the link'; Google wants a sign-in.")
    if v.status >= 500:
        return Outcome(TRANSIENT, note=f"Google answered {v.status}")
    return Outcome(OK, NOT_SHARED, note=f"Google refused the download (401) and the view page answered {v.status}.")
