"""Run the README's own install line, as written, and prove what it installs.

The README gives one uv line that installs gdocout from the wheel attached to its GitHub release. This runs that line
under bash with uv's tool folders pointed at a temporary folder, and checks that the installed command reports the
version the line names.

    python tools/try_install_lines.py               # the line as written (install-smoke, at a release's tag)
    python tools/try_install_lines.py --as 0.1.3    # the line, aimed at an earlier published wheel

``--as`` rewrites the version in the line, so the line can be tried before its own release exists (the install-lines
job in test.yml). It downloads from GitHub and needs uv and bash. Standard library.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
LINE = re.compile(r"^uv tool install https://github\.com/RazorII/gdocout/releases/download/v(\d+\.\d+\.\d+)/"
                  r"gdocout-(\d+\.\d+\.\d+)-py3-none-any\.whl$", re.M)


def install_line(text: str) -> tuple[str, str]:
    """The README's one uv line and the version it installs."""
    found = list(LINE.finditer(text))
    if len(found) != 1:
        raise SystemExit(f"try_install_lines: expected one uv install line in the README, found {len(found)}")
    release, wheel = found[0].groups()
    if release != wheel:
        raise SystemExit(f"try_install_lines: the README takes gdocout {wheel} from the release v{release}")
    return found[0].group(0), wheel


def bash() -> str:
    found = shutil.which("bash")
    if os.name == "nt":                                  # C:\Windows\System32\bash.exe is WSL's, not Git Bash
        git = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
        found = str(git) if git.exists() else found
    if not found:
        raise SystemExit("try_install_lines: needs bash")
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="try_install_lines.py", description="Run the README's install line and check "
                                 "the version it installs.")
    ap.add_argument("--as", dest="as_", metavar="VERSION", help="aim the line at this published version")
    a = ap.parse_args(argv)
    line, version = install_line(README.read_text(encoding="utf-8"))
    if a.as_:
        line, version = line.replace(version, a.as_), a.as_
    with tempfile.TemporaryDirectory(prefix="gdocout-lines-") as t:
        tmp = Path(t)
        env = dict(os.environ, UV_TOOL_DIR=str(tmp / "tools"), UV_TOOL_BIN_DIR=str(tmp / "bin"))
        p = subprocess.run([bash(), "-c", line], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           encoding="utf-8", errors="replace")
        exe = tmp / "bin" / ("gdocout.exe" if os.name == "nt" else "gdocout")
        says = subprocess.run([str(exe), "--version"], capture_output=True, text=True).stdout.strip() if exe.exists() else ""
        ok = p.returncode == 0 and says == f"gdocout {version}"
        print(f"{'ok  ' if ok else 'FAIL'} {line} (exit {p.returncode}, the command says {says!r})")
        if not ok:
            print(p.stdout)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
