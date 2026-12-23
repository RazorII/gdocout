"""Have Google Drive download files that are only placeholders on this computer.

In Drive for desktop's "stream files" mode, a file nobody has opened is a
placeholder: its name and size are there, its contents aren't. Reading it makes
macOS ask Drive for the contents, which works while Drive is running and signed
in. The same read can wait forever when Drive isn't (a lesson from
iCloud, which uses the same macOS machinery), so every read happens in a child
process with a time limit, and a child that runs out of time is killed. The
file then simply stays "not on this computer".

This downloads; it doesn't pin. For a whole Drive, Drive's own "Available
offline" (or "Mirror files") is faster and keeps the files; this is for the
stragglers, or for when the user would rather not change Drive's settings.

Google's shortcut files (.gdoc and so on) are placeholders in that mode too.
They're about 200 bytes each, and run.py always asks for them.
"""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple

from .inventory import is_placeholder

READ_ALL = "import sys\nwith open(sys.argv[1], 'rb') as f:\n    while f.read(1 << 20):\n        pass\n"

GIVE_UP = 5  # failures in a row, after which others are tried, spread over the rest
OTHERS = 13  # that many; if they fail too, Drive isn't asked any more
AT_ONCE = 5  # of those others, before looking whether one came
# Where only some files came, a longer row of failures is nothing unusual: that many times the usual distance between two
# that came, but never more than MOST. When Drive stops in the middle, each of them can take a minute.
PATIENCE, MOST = 5, 40
NOT_ASKED = "Google Drive didn't deliver many others, so gdocout didn't ask for this one. Is Drive running and signed in?"


def time_limit(size: int) -> float:
    """A minute, plus a second per MB; at most an hour."""
    return min(3600.0, 60.0 + size / 1_000_000)


def fetch_one(path: Path, size: int) -> Tuple[bool, str]:
    try:
        subprocess.run([sys.executable, "-c", READ_ALL, str(path)], timeout=time_limit(size),
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    except subprocess.TimeoutExpired:
        return False, f"Google Drive didn't deliver it within {int(time_limit(size))} s. Is Drive running and signed in?"
    except subprocess.CalledProcessError as e:
        err = (e.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        if err and err[-1].startswith("TimeoutError:"):  # the system's answer when Drive isn't running, after a second
            return False, "Google Drive didn't deliver it. Is Drive running and signed in?"
        return False, "reading it failed: " + (err[-1] if err else f"exit {e.returncode}")
    try:
        if is_placeholder(os.lstat(path)):
            return False, "it was read, but is still only a placeholder"
    except OSError as e:
        return False, f"it disappeared ({e.strerror})"
    return True, ""


def fetch_all(items: Iterable[Tuple[Path, int]], workers: int = 4,
              fetch: Optional[Callable[[Path, int], Tuple[bool, str]]] = None,
              stop: Callable[[], bool] = lambda: False, in_vain: int = 0) -> List[Tuple[bool, str]]:
    """Ask for each file. For each, in the same order: whether it came, and why not ("" if stop() came first).

    `in_vain` is how many others were asked for just before, when none of them came: then a few are enough.
    """
    fetch = fetch or fetch_one
    items, out, missed = list(items), {}, []  # missed: the failures since the last one that came
    came: List[int] = []  # for each one that came, how many had been asked for by then

    def ask(i: int) -> None:
        if not stop():
            out[i] = ok, why = fetch(*items[i])
            if ok:
                missed.clear()
                came.append(len(out))
            else:
                missed.append(why)

    def ask_in_turn(i: int) -> None:
        if len(missed) < GIVE_UP:
            ask(i)

    def left() -> List[int]:
        return [i for i in range(len(items)) if i not in out]

    def any_other_comes(ex: ThreadPoolExecutor) -> bool:
        """Is it Drive, or only the files so far? Others tell, spread over the rest, the last one among them."""
        before, tries = len(came), max(AT_ONCE, OTHERS - in_vain)
        if came:
            tries = max(OTHERS, min(MOST, PATIENCE * came[-1] // len(came)))
        while tries > 0 and left() and not stop() and len(came) == before:
            rest, n = left(), min(AT_ONCE, tries)
            list(ex.map(ask, sorted({rest[k * (len(rest) - 1) // max(1, n - 1)] for k in range(n)})))
            tries -= n
        return len(came) > before

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        while left() and not stop():
            if came or in_vain < GIVE_UP:
                list(ex.map(ask_in_turn, left()))
            if not any_other_comes(ex):
                break
            missed.clear()
    return [out.get(i, (False, "" if stop() else NOT_ASKED)) for i in range(len(items))]
