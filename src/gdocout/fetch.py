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
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.parse import unquote

from . import __version__, google, validate
from .model import CONVERTED, COPIED, DOWNLOAD_OFF, FAILED, NOT_FOUND, NOT_SHARED, Entry
from .pacing import OK, THROTTLE, TRANSIENT

USER_AGENT = f"gdocout/{__version__} (+https://github.com/RazorII/gdocout)"
PARTIAL = ".gdocout-partial"
CHUNK = 1 << 16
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
    error: str = ""  # network failure, when there's no HTTP answer at all
    final: bool = False  # that failure is a certificate problem: trying again can't help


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


class Http:
    def __init__(self, timeout: float = 120, rewrite: Optional[Callable[[str], str]] = None):
        self.timeout = timeout
        self.rewrite = rewrite or (lambda u: u)
        # No HTTPCookieProcessor: nothing is remembered between requests.
        self.tls = _tls_context()
        self.opener = urllib.request.build_opener(NoRedirectToSorry(), urllib.request.HTTPSHandler(context=self.tls))

    def get(self, url: str, headers: Optional[Dict[str, str]] = None, save_to: Optional[Path] = None,
            most: int = 4096) -> Response:
        req = urllib.request.Request(self.rewrite(url), headers={"User-Agent": USER_AGENT, **(headers or {})})
        r = Response()
        try:
            resp = self.opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            r.status, r.final_url = e.code, e.geturl() or url
            r.content_type = (e.headers or {}).get("Content-Type", "") if e.headers else ""
            r.retry_after = _retry_after(e.headers.get("Retry-After") if e.headers else None)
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
            try:
                if save_to is None:
                    r.head = resp.read(most)
                else:
                    with open(save_to, "wb") as f:
                        first, got = True, 0
                        while True:
                            block = resp.read(CHUNK)
                            if not block:
                                break
                            if first:
                                r.head, first = block[:4096], False
                            f.write(block)
                            got += len(block)
                        f.flush()
                        os.fsync(f.fileno())
                    size = resp.headers.get("Content-Length") or ""
                    if size.isdigit() and got != int(size):  # Python doesn't mind an answer that ends early
                        r.error = f"the download broke off ({got} of {size} bytes)"
            except (socket.timeout, TimeoutError, ConnectionError, HTTPException, OSError) as e:
                if getattr(e, "errno", None) in NO_ROOM:  # the disk, not the connection: another try can't help
                    raise
                r.error = f"the download broke off ({str(e)[:120]})"
        return r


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


def export(http: Http, entry: Entry, dest: Path, place: Optional[Callable[[Path], Path]] = None) -> Outcome:
    """Download one Google file to dest, validate it, and say what happened.

    `place` takes the finished, checked file to where it belongs and returns that path; without it, that's dest.
    """
    kind = google.KINDS[entry.kind]
    url = google.export_url(kind, entry.gid, entry.fmt, entry.key)
    headers = google.key_header(entry.gid, entry.key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + PARTIAL)
    try:
        r = http.get(url, headers, save_to=part)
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


def download(http: Http, entry: Entry, dest: Path, place: Optional[Callable[[Path], Path]] = None) -> Outcome:
    """Download an ordinary file (a PDF, a photo) that is shared by link, as it is. Works like export().

    A file comes with a name; every page Google answers instead, also with "200 OK", comes without one.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + PARTIAL)
    try:
        r = http.get(google.download_url(entry.gid, entry.key), {"Accept-Language": "en", **google.key_header(entry.gid, entry.key)},
                     save_to=part)
        if r.error:
            return _network_failure(r)
        if throttled(r):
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
        if r.status != 200 or not r.filename:
            return Outcome(OK, FAILED, note=f"Google answered {r.status} without the file" + (f": {title}" if title else "")
                           + ". This can be a temporary limit on a much-downloaded file; running gdocout again later retries it.")
        size = part.stat().st_size
        if r.modified:
            try:
                os.utime(part, (r.modified, r.modified))
            except OSError:
                pass
        if place:
            dest = place(part)
        else:
            os.replace(part, dest)
        unhide(dest)
        return Outcome(OK, COPIED, out_size=size, filename=r.filename)
    finally:
        if part.exists():
            try:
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
