"""Write the human-readable report: one self-contained HTML page with every file.

The page carries its data as JSON and needs nothing else (no internet, no
server), so it can be opened from the destination folder on any computer or
phone. Every filename is inserted as text, never as HTML.
"""

from __future__ import annotations

import json
import os
from importlib import resources
from pathlib import Path
from typing import Dict, List

from . import google
from .model import EXPLAIN, FAILED, LABELS, PENDING, Entry, count


def failed_note(summary: Dict[str, object]) -> str:
    """How a run ended in which everything had its turn, but something failed, or in which Google Drive didn't deliver
    what it was asked for; "" for any other end."""
    counts = summary.get("counts") or {}
    n = counts.get(FAILED, 0) + (summary.get("extra_formats") or {}).get(FAILED, 0)
    away = summary.get("not_delivered") or 0
    missing = f"Google Drive didn't deliver {count(away, 'file')}"
    if not (n or away) or summary.get("stopped"):
        return ""
    if counts.get(PENDING):  # a sample of the Google files
        return (f"Not finished yet, and {missing}. Check that Drive is running and signed in, then run the same command "
                "again to continue.") if away else ""
    what, them = count(n, "file"), "it" if n == 1 else "them"
    if away:
        return (f"Finished, but {what} failed, and {missing}" if n else f"Finished, but {missing}") + (
            ". Check that Drive is running and signed in, then run the same command again.")
    return f"Finished, but {what} failed. Run the same command again to retry {them}."


NOT_SHOWN = {"sha256", "last", "next", "beside", "page", "undated", "unsure", "ro", "was"}  # all but the first are run.py's own


def rows(entries: List[Entry]) -> List[Dict[str, object]]:
    out = []
    for e in sorted(entries, key=lambda e: e.rel.casefold()):
        row: Dict[str, object] = {"p": e.rel, "k": e.kind, "x": e.ext, "s": (e.out_size or 0) if e.is_online else e.size, "st": e.status}
        if e.out_rel:
            row["o"] = e.out_rel
        if e.link_rel:
            row["l"] = e.link_rel
        if e.extra:
            row["x2"] = [{"fm": f, "o": x.get("o"), "st": x.get("st"), "n": x.get("n"), "os": x.get("s")}
                         for f, x in e.extra.items()]
        if e.out_size is not None:
            row["os"] = e.out_size
        if e.renamed:
            row["r"] = 1
        if e.note:
            row["n"] = e.note
        if e.facts:
            row["f"] = {k: v for k, v in e.facts.items() if k not in NOT_SHOWN}
            if "sha256" in e.facts:
                row["h"] = e.facts["sha256"]
        if e.warnings:
            row["w"] = e.warnings
        if e.gid:
            row["u"] = google.open_url(e.gid, e.key)
        if e.fmt:
            row["fm"] = e.fmt
        if e.mtime:
            row["m"] = int(e.mtime)
        out.append(row)
    return out


def write(path: Path, entries: List[Entry], summary: Dict[str, object]) -> Path:
    data = {
        "summary": summary,
        "failed": failed_note(summary),
        "labels": LABELS,
        "explain": EXPLAIN,
        "kinds": {k.name: k.label for k in google.KINDS.values()},
        "rows": rows(entries),
    }
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    template = resources.files("gdocout").joinpath("report_template.html").read_text(encoding="utf-8")
    return save(path, template.replace("/*__GDOCOUT_DATA__*/{}", blob))


def save(path: Path, text: str) -> Path:
    """Write a file whole or not at all: what was there stays until the new one is finished."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return path
