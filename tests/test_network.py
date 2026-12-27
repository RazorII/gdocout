"""Against the real Google, on Google's own public sample files. Off unless GDOCOUT_NETWORK_TESTS=1.

These are the sample files Google's developer quickstarts use, shared "anyone
with the link". If Google ever takes one down, the test says which.
"""

import os

import pytest

from gdocout import fetch, google, run, shared
from gdocout.model import CONVERTED, NOT_FOUND, Entry

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(os.environ.get("GDOCOUT_NETWORK_TESTS") != "1", reason="set GDOCOUT_NETWORK_TESTS=1 to talk to Google"),
]

SAMPLES = [
    ("document", "195j9eDD3ccgjQRttHhJPymLJUCOUjs-jmwTrekvdjFE", "docx", "words"),
    ("document", "195j9eDD3ccgjQRttHhJPymLJUCOUjs-jmwTrekvdjFE", "pdf", None),
    ("spreadsheet", "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms", "xlsx", "sheets"),
    ("presentation", "1EAYk18WDjIG-zp_0vLm3CsfQh_i8eXc67Jo2O9C6Vuc", "pptx", "slides"),
]


@pytest.mark.parametrize("kind,gid,fmt,fact", SAMPLES)
def test_public_samples_download(tmp_path, kind, gid, fmt, fact):
    e = Entry(f"x.{fmt}", kind, "", gid=gid, fmt=fmt)
    out = fetch.export(fetch.Http(timeout=60), e, tmp_path / f"x.{fmt}")
    assert out.status == CONVERTED, out.note
    if fact:
        assert out.facts.get(fact)


def test_made_up_id_is_not_found(tmp_path):
    e = Entry("x.docx", "document", "", gid="1zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz", fmt="docx")
    out = fetch.export(fetch.Http(timeout=60), e, tmp_path / "x.docx")
    assert out.status == NOT_FOUND


def test_made_up_folder_is_not_found():
    with pytest.raises(shared.FolderError, match="no folder with this ID"):
        shared.look(fetch.Http(timeout=60), ("1zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz", ""))


own_folder = pytest.mark.skipif(not os.environ.get("GDOCOUT_TEST_FOLDER"), reason="set GDOCOUT_TEST_FOLDER to the link of a small shared "
                                "folder of your own, with an ordinary file, a shortcut to a shared file and one to a private file in it")


@own_folder
def test_a_shared_folder_arrives_whole(tmp_path):
    """Google can change its page of a folder any day; this is how to notice."""
    link = os.environ["GDOCOUT_TEST_FOLDER"]
    listed = shared.look(fetch.Http(timeout=60), google.folder_link(link)).inventory.entries
    s = run.copy_library(run.Options(source=link, dest=tmp_path / "Copy")).summary
    assert listed and s["files"] == len(listed) and s["finished"] and not s["counts"].get("failed")


@own_folder
def test_shortcuts_lead_to_their_files():
    found = shared.look(fetch.Http(timeout=60), google.folder_link(os.environ["GDOCOUT_TEST_FOLDER"]))
    followed = [e for e in found.inventory.entries if any(e.gid and e.gid in address for address, _ in found.targets.values())]
    assert followed and not {e.gid for e in followed} & set(found.targets)
    assert any("isn't shared with 'anyone with the link'" in e.note for e in found.inventory.entries)


@own_folder
@pytest.mark.parametrize("there", [0.5, 1])
def test_a_broken_off_download_goes_on(tmp_path, monkeypatch, there):
    monkeypatch.setattr(fetch, "WORTH", 1)
    found = shared.look(fetch.Http(timeout=60), google.folder_link(os.environ["GDOCOUT_TEST_FOLDER"]))
    e = next(e for e in found.inventory.entries if e.is_online)
    http, asked = fetch.Http(timeout=60), []
    assert fetch.download(http, e, tmp_path / "whole").status == "copied"
    whole, date = (tmp_path / "whole").read_bytes(), (tmp_path / "whole").stat().st_mtime
    part = tmp_path / ("again" + fetch.PARTIAL)
    size = int(len(whole) * there)
    part.write_bytes(whole[:size])
    os.utime(part, (date, date))
    real = http.opener.open
    monkeypatch.setattr(http.opener, "open", lambda req, **kw: (asked.append(req.get_header("Range")), real(req, **kw))[1])
    assert fetch.download(http, e, tmp_path / "again").status == "copied"
    assert asked == [f"bytes={size - 1}-"] and (tmp_path / "again").read_bytes() == whole
