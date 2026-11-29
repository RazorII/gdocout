"""Run the skill's own install lines for this system, the way Claude would, and prove what they do.

The skill gives one set of install lines for macOS and Linux (checked with ``shasum``) and one for Windows
(checked with ``certutil``, since Git Bash has no ``shasum``). This takes the uv line of the set for this system,
runs it under bash with uv's tool folders pointed at a temporary folder, and checks that:

* it installs the wheel and the installed command reports that version;
* the same line with a wrong SHA-256 installs nothing, says "gdocout wasn't installed", exits non-zero and leaves no
  download behind.

    python tools/try_install_lines.py                          # the skill's own version and hash (install-smoke)
    python tools/try_install_lines.py --as 0.1.2 <sha256>      # the lines, aimed at an earlier published wheel

``--as`` rewrites the version and hash in the lines, so the lines can be tried before their own release exists
(tests' CI job, against 0.1.2's published wheel). It downloads from GitHub and needs uv and bash. Standard library.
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
SKILL = ROOT / "claude-plugin" / "skills" / "gdocout" / "SKILL.md"
WHEEL = re.compile(r"gdocout-(\d+\.\d+\.\d+)-py3-none-any\.whl")
SHA = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")


def lines(text: str, windows: bool) -> list[str]:
    """The skill's install lines for one system: they name the wheel, and check it with certutil or shasum."""
    tool = "certutil -hashfile" if windows else "shasum -a 256 -c"
    return [ln.strip() for ln in text.splitlines() if WHEEL.search(ln) and tool in ln and "install" in ln
            and not ln.lstrip().startswith(("-", "*", "`"))]


def retarget(line: str, version: str, sha: str) -> str:
    line = WHEEL.sub(f"gdocout-{version}-py3-none-any.whl", line)
    line = re.sub(r"releases/download/v\d+\.\d+\.\d+/", f"releases/download/v{version}/", line)
    return SHA.sub(sha, line)


def bash() -> str:
    found = shutil.which("bash")
    if os.name == "nt":                                  # C:\Windows\System32\bash.exe is WSL's, not Git Bash
        git = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
        found = str(git) if git.exists() else found
    if not found:
        raise SystemExit("try_install_lines: needs bash")
    return found


def run(line: str, tmp: Path) -> tuple[int, str]:
    env = dict(os.environ, UV_TOOL_DIR=str(tmp / "tools"), UV_TOOL_BIN_DIR=str(tmp / "bin"))
    p = subprocess.run([bash(), "-c", line], env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="try_install_lines.py")
    ap.add_argument("--as", dest="as_", nargs=2, metavar=("VERSION", "SHA256"))
    ap.add_argument("--windows", action="store_true", default=os.name == "nt", help="the Windows set (default here: %(default)s)")
    a = ap.parse_args(argv)
    text = SKILL.read_text(encoding="utf-8")
    found = lines(text, a.windows)
    uv = [ln for ln in found if "uv tool install" in ln]
    if len(found) != 3 or len(uv) != 1:
        raise SystemExit(f"try_install_lines: expected 3 {'Windows' if a.windows else 'macOS/Linux'} lines, one with uv; "
                         f"found {len(found)}")
    version, sha = a.as_ or (WHEEL.search(uv[0]).group(1), SHA.search(uv[0]).group(0))
    line = retarget(uv[0], version, sha)
    wheel = Path.home() / ".local" / "bin" / f"gdocout-{version}-py3-none-any.whl"
    with tempfile.TemporaryDirectory(prefix="gdocout-lines-") as t:
        tmp = Path(t)
        rc, out = run(line, tmp)
        exe = tmp / "bin" / ("gdocout.exe" if os.name == "nt" else "gdocout")
        ver = subprocess.run([str(exe), "--version"], capture_output=True, text=True).stdout.strip() if exe.exists() else ""
        ok = rc == 0 and ver == f"gdocout {version}" and not wheel.exists()
        print(f"{'ok  ' if ok else 'FAIL'} the uv line installs gdocout {version} (exit {rc}, says {ver!r})")
        if not ok:
            print(out)
        bad = retarget(uv[0], version, "0" * 64)
        rc2, out2 = run(bad, tmp / "bad")
        refused = rc2 != 0 and "gdocout wasn't installed" in out2 and not (tmp / "bad" / "bin").exists() and not wheel.exists()
        print(f"{'ok  ' if refused else 'FAIL'} a wrong SHA-256 installs nothing (exit {rc2})")
        if not refused:
            print(out2)
    return 0 if ok and refused else 1


if __name__ == "__main__":
    sys.exit(main())
