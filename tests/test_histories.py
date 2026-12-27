"""Random histories of a shared folder: files, folders and shortcuts come and go under the same few names, downloads break
off, Google has trouble, the user stops. Whatever happens, no finished copy is ever changed, lost or given to another file.

GDOCOUT_HISTORIES=500 runs more of them than the usual few.
"""

import os
import random
import threading

import pytest
from conftest import item
from test_shared import ROOT, options

from gdocout import fetch, run, shared
from gdocout.inventory import REPORT_NAME, STATE_DIR
from gdocout.state import State

FILE, PDF = "https://drive.google.com/file/d/{}/view", "application/pdf"
NAMES = ["Plan.pdf", "plan.pdf", "Plan (2).pdf", "Caf\u00e9.pdf", "Cafe\u0301.pdf", "Plan", "Notes.v2", "A", "Plan.pdf" + fetch.PARTIAL]
FILES = {f"file{i}aaaaaaaa": f"file{i}aaaaaaaa".encode() * (5_000 + 2_500 * i) for i in range(6)}
FOLDERS = [ROOT] + [f"folder{i}aaaaaa" for i in range(4)]


@pytest.mark.parametrize("seed", range(int(os.environ.get("GDOCOUT_HISTORIES", "16"))))
def test_no_copy_is_ever_harmed(fake_google, http, tmp_path, monkeypatch, seed):
    monkeypatch.setattr(fetch, "WORTH", 10_000)
    monkeypatch.setattr(fetch, "CHUNK", 4096)
    monkeypatch.setattr(shared, "WAITS", (0,))
    luck, google, dest, drive = random.Random(seed), fake_google, tmp_path / "Copy", fake_google.drive
    flat, inside, shortcuts, before = luck.random() < 0.3, {gid: [] for gid in FOLDERS}, [], {}
    google.files.update({gid: (luck.choice(NAMES), content) for gid, content in FILES.items()})

    def add():
        name, kind, gid, folder = luck.choice(NAMES), luck.choice("fFFdDD"), luck.choice(list(FILES)), luck.choice(FOLDERS)
        if kind in "FD":
            shortcuts.append(f"short{len(shortcuts)}aaaaaaa")
        if kind == "F":
            google.targets[shortcuts[-1]] = (FILE.format(gid), google.files[gid][0])
        inside[luck.choice(FOLDERS)].append(
            item(PDF, gid, name) if kind == "f" else item("shortcut", shortcuts[-1], name) if kind == "F" else
            item("folder", folder, name) if kind == "d" else item("folder", shortcuts[-1], name, target=folder))

    for _ in range(10):
        add()
    for turn in range(8):
        for _ in range(luck.randrange(3)):
            add()
            some = inside[luck.choice(FOLDERS)]
            if some and luck.random() < 0.6:
                some.pop(luck.randrange(len(some)))
        for gid in FOLDERS:
            luck.shuffle(inside[gid])
            google.folders[gid] = ("Club", list(inside[gid]))
        last, stop, trouble = turn == 7, threading.Event(), set()
        google.cut.clear()
        if not last and luck.random() < 0.6:
            google.cut.update({gid: [luck.randrange(len(FILES[gid])) for _ in range(4)] for gid in FILES if luck.random() < 0.6})
        if not last and luck.random() < 0.3:
            trouble = {luck.choice(FOLDERS[1:]), *luck.sample(shortcuts, min(1, len(shortcuts)))}
        google.drive = lambda page, gid: (500, "text/html", b"") if gid in trouble and page != "usercontent" else drive(page, gid)
        timer = threading.Timer(luck.random() * 0.35, stop.set)
        if not last and luck.random() < 0.4:
            timer.start()
        try:
            run.copy_library(options(http, dest, flat=flat, follow=last or luck.random() < 0.8, cancel=stop, recheck=last))
        except run.RunError as err:
            assert trouble or stop.is_set(), err
        timer.cancel()

        now = {p.relative_to(dest).as_posix(): p.read_bytes() for p in dest.rglob("*") if p.is_file() and STATE_DIR not in p.parts
               and p.name != REPORT_NAME and not p.name.endswith(fetch.PARTIAL)}
        assert {name: now.get(name) for name in before} == before, f"turn {turn}: a copy from an earlier run isn't what it was"
        assert set(now.values()) <= set(FILES.values()), f"turn {turn}: a copy is no whole file"
        before = now
        st = State(dest / STATE_DIR / "state.db")
        try:
            entries = list(st.load().values())
        finally:
            st.close()
        assert all(now[e.out_rel] == FILES[e.gid] for e in entries if e.status == "copied"), f"turn {turn}: the report is wrong"
    assert {e.status for e in entries} <= {"copied", "link", "source_gone"} and not list(dest.rglob("*" + fetch.PARTIAL))
