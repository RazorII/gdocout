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


@pytest.mark.skipif(not os.environ.get("GDOCOUT_TEST_FOLDER"), reason="set GDOCOUT_TEST_FOLDER to the link of a small shared folder of your own")
def test_a_shared_folder_arrives_whole(tmp_path):
    """Google can change its page of a folder any day; this is how to notice."""
    link = os.environ["GDOCOUT_TEST_FOLDER"]
    listed = shared.look(fetch.Http(timeout=60), google.folder_link(link)).inventory.entries
    s = run.copy_library(run.Options(source=link, dest=tmp_path / "Copy")).summary
    assert listed and s["files"] == len(listed) and s["finished"] and not s["counts"].get("failed")
