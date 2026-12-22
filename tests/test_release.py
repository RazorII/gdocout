"""The command, the plugin and the skill must carry one version number.

Claude Code only hands out a new copy of a plugin when its version changes, and
the skill stops when the command is older than the version the skill names. So
all three move together on every release.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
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


INSTALL = re.compile(r"\b(?:uv\s+tool\s+(?:install|upgrade)|uvx|pipx\s+(?:install|upgrade|run)|pip3?\s+install|curl|wget)\b"
                     r"|\.whl\b|(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")


def install_problems(plugin: Path) -> list[str]:
    """What in the plugin folder installs gdocout or carries it. The directory takes neither from an organization that
    isn't Verified (its Validate, 2026-12-22), nor a `network` field in plugin.json."""
    problems = []
    for p in sorted(x for x in plugin.rglob("*") if x.is_file()):
        rel = p.relative_to(plugin).as_posix()
        if p.suffix not in {".md", ".json", ".png"}:
            problems.append(f"{rel}: the plugin carries no code")
        elif p.suffix != ".png":
            problems += [f"{rel}: installs or downloads something: {ln.strip()[:80]}"
                         for ln in p.read_text(encoding="utf-8").splitlines() if INSTALL.search(ln)]
    if "network" in json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")):
        problems.append(".claude-plugin/plugin.json: has a `network` field")
    return problems


def test_the_plugin_installs_nothing_and_points_to_the_readme():
    assert install_problems(PLUGIN) == []
    for doc in (SKILL, PLUGIN / "README.md"):
        assert "https://github.com/RazorII/gdocout#install" in doc.read_text(encoding="utf-8"), doc.name
    assert "\n## Install\n" in (ROOT / "README.md").read_text(encoding="utf-8"), "the README has no Install section"


@pytest.mark.parametrize("name, text", [
    ("skills/gdocout/scripts/run.py", "print(1)\n"), ("bin/gdocout", "#!/bin/sh\n"),
    ("skills/gdocout/SKILL.md", "uv tool install https://example.com/gdocout.whl\n"),
    ("README.md", "a" * 64 + "\n"), ("README.md", "https://example.com/gdocout-0.1.4-py3-none-any.whl\n"),
    ("README.md", "python3 -m pip install --user gdocout\n"), ("README.md", "curl -fsSL https://example.com/x\n"),
    (".claude-plugin/plugin.json", '{"network": {"hosts": ["docs.google.com"]}}\n')])
def test_an_install_step_code_or_the_network_field_is_caught(tmp_path: Path, name: str, text: str):
    plugin = tmp_path / "claude-plugin"
    shutil.copytree(PLUGIN, plugin)
    (plugin / name).parent.mkdir(parents=True, exist_ok=True)
    (plugin / name).write_text(text, encoding="utf-8")
    assert [x.split(":")[0] for x in install_problems(plugin)] == [name]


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
