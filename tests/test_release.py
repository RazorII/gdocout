"""The command, the plugin and the skill must carry one version number.

Claude Code only hands out a new copy of a plugin when its version changes, and
the skill upgrades the command when it's older than the version the skill names.
So all three move together on every release.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

from gdocout import __version__

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "claude-plugin"
SKILL = PLUGIN / "skills" / "gdocout" / "SKILL.md"


def test_plugin_version_matches_package():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["version"] == __version__


def test_skill_names_the_current_version():
    skill = SKILL.read_text(encoding="utf-8")
    named = set(re.findall(r"gdocout (\d+\.\d+\.\d+) or newer", skill)) | set(re.findall(r"older than (\d+\.\d+\.\d+)", skill))
    assert named == {__version__}, named


INSTALL = re.compile(r"\b(?:uv\s+tool\s+install|pipx\s+install|pip3?\s+install)\b")
CHECK = re.compile(r'echo "[0-9a-f]{64}  \$HOME/\.local/bin/(gdocout-[0-9.]+-py3-none-any\.whl)" \| shasum -a 256 -c - && ')
# Windows: Git Bash has no shasum (install-smoke, 2026-11-29), so the check is Windows' own certutil.
WIN_CHECK = re.compile(r'\[ "\$\(certutil -hashfile ~/\.local/bin/(gdocout-[0-9.]+-py3-none-any\.whl) SHA256 \| sed -n 2p \| '
                       r"tr -d ' \\r'\)\" = \"[0-9a-f]{64}\" \] && ")


def test_skill_installs_its_own_release_wheel_checked_by_sha256():
    """The directory refuses an install step that pins a version without a checksum (2026-11-28). Every line of the
    skill that installs gdocout downloads this release's wheel, checks it with shasum before installing it, and
    installs that local file. Whether the hash is the wheel's isn't checked here."""
    skill = SKILL.read_text(encoding="utf-8")
    wheel = f"gdocout-{__version__}-py3-none-any.whl"
    lines = [ln for ln in skill.splitlines() if INSTALL.search(ln)]
    assert len(lines) == 6, lines
    assert sum(1 for ln in lines if CHECK.search(ln)) == 3 and sum(1 for ln in lines if WIN_CHECK.search(ln)) == 3
    for ln in lines:
        assert f"https://github.com/RazorII/gdocout/releases/download/v{__version__}/{wheel}" in ln, ln
        m = CHECK.search(ln) or WIN_CHECK.search(ln)
        assert m and m.group(1) == wheel, ln
        assert m.end() <= INSTALL.search(ln).start(), "the check must come before the install"
        assert f"~/.local/bin/{wheel} && rm" in ln, "it installs the checked local file"
    assert not re.search(r"git\+https://github\.com/RazorII/gdocout", skill), "a git install pins no checksum"
    assert set(re.findall(r"gdocout-(\d+\.\d+\.\d+)-py3-none-any\.whl", skill)) == {__version__}


def test_root_readme_installs_this_release_and_never_carries_the_hash():
    """The root README goes into the wheel's metadata, so a hash there would change the wheel it names."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"releases/download/v{__version__}/gdocout-{__version__}-py3-none-any.whl" in readme
    assert not re.search(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", readme)
    assert not re.search(r"gdocout@v\d", readme)


def test_build_backend_is_pinned_exactly_on_every_supported_python():
    """One commit builds the same wheel byte for byte only with the backend pinned. hatchling 1.28 and later need
    Python 3.10, so 3.9 (still supported) gets its own exact pin: CI's 3.9 jobs failed on 0.1.2's single pin."""
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    block = re.search(r"^requires = \[(.*?)\]$", pyproject, re.M | re.S).group(1)
    reqs = re.findall(r'"([^"]+)"', block)
    assert reqs == ["hatchling==1.33.0; python_version >= '3.10'", "hatchling==1.27.0; python_version < '3.10'"], reqs
    assert re.search(r'^requires-python = ">=3\.9"$', pyproject, re.M), "the 3.9 pin goes when 3.9 does"


def test_the_readmes_install_line_is_read_and_a_wrong_one_is_refused():
    spec = importlib.util.spec_from_file_location("try_install_lines", ROOT / "tools" / "try_install_lines.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    line, version = tool.install_line((ROOT / "README.md").read_text(encoding="utf-8"))
    assert version == __version__ and line.startswith("uv tool install https://")
    with pytest.raises(SystemExit, match="found 0"):
        tool.install_line("uv tool install gdocout\n")
    with pytest.raises(SystemExit, match="found 2"):
        tool.install_line(f"{line}\n{line}\n")
    with pytest.raises(SystemExit, match="gdocout 9.9.9 from the release v"):
        tool.install_line(line.replace(f"gdocout-{version}-", "gdocout-9.9.9-"))
