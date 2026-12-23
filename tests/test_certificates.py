"""Certificates: Apple's list for a Mac's Python that has none, and what's said when checking fails.

Nothing here turns checking off, and nothing leaves this computer.
"""

import http.server
import json
import os
import ssl
import subprocess
import sys
import threading

import pytest
from conftest import stub

from gdocout import fetch, run
from gdocout.model import FAILED, Entry
from gdocout.pacing import OK, Pacer

APPROVED = (
    "This Python has no certificates, so it can't check that it's really talking to Google. If it came from python.org, "
    'open its folder in Applications and double-click "Install Certificates".'
)


@pytest.fixture
def no_certificates(tmp_path, monkeypatch):
    """What python.org's Python for Mac is like before its Install Certificates step: its usual places are empty."""
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    file, folder = str(tmp_path / "nothing.pem"), str(tmp_path / "nothing")
    monkeypatch.setattr(ssl, "create_default_context", lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: ssl.DefaultVerifyPaths(
        None, None, "SSL_CERT_FILE", file, "SSL_CERT_DIR", folder))


@pytest.fixture
def stranger(tmp_path):
    """An https server on this computer whose certificate nobody knows. The key is made for each test run, never kept."""
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    try:
        r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                            "-addext", "basicConstraints=critical,CA:TRUE",  # Python 3.13 wants it, Apple's openssl leaves it out
                            "-keyout", str(key), "-out", str(cert)], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("needs the openssl command")
    if r.returncode != 0:
        pytest.skip("the openssl command couldn't make a certificate")

    class Server(http.server.ThreadingHTTPServer):
        tries = 0

        def get_request(self):
            Server.tries += 1
            sock, addr = super().get_request()
            sock.settimeout(5)
            try:
                return ctx.wrap_socket(sock, server_side=True), addr
            except OSError:  # the other side hung up on our certificate, as it should
                sock.close()
                raise

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert), str(key))
    server = Server(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    server.rewrite = lambda url: f"https://127.0.0.1:{server.server_address[1]}/"
    yield server
    server.shutdown()
    server.server_close()


def ask(server, dest):
    out = fetch.export(fetch.Http(timeout=5, rewrite=server.rewrite), Entry(rel="a.gdoc", kind="document", ext=".gdoc",
                                                                            gid="okdoc1aaaaaa", fmt="docx"), dest / "a.docx")
    assert not list(dest.glob("a.docx*"))
    return out


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple's own list is on Macs only")
def test_a_mac_python_without_certificates_uses_apples_list(no_certificates):
    assert ssl.create_default_context().cert_store_stats()["x509"] == 0  # the setup does what it says
    tls = fetch.Http().tls
    assert tls.cert_store_stats()["x509"] > 50
    assert tls.verify_mode == ssl.CERT_REQUIRED and tls.check_hostname


@pytest.mark.skipif(sys.platform != "darwin", reason="only a Mac reaches for Apple's list")
def test_certificates_python_has_are_not_mixed_with_apples(tmp_path, stranger, monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "cert.pem"))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "nothing"))
    assert fetch.Http().tls.cert_store_stats()["x509"] == 1


def test_a_certificate_nobody_knows_keeps_pythons_own_words(tmp_path, stranger, monkeypatch):
    if not fetch._holds_certificates(ssl.create_default_context()):
        pytest.skip("this Python has no certificates to begin with")
    out = ask(stranger, tmp_path)
    assert (out.signal, out.status) == (OK, FAILED)
    assert "CERTIFICATE_VERIFY_FAILED" in out.note and "Install Certificates" not in out.note
    assert stranger.tries == 1


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has its own store, which is never empty")
def test_no_certificate_at_all_is_said_in_plain_words(tmp_path, stranger, no_certificates, monkeypatch):
    monkeypatch.setattr(fetch, "APPLE_CERTIFICATES", str(tmp_path / "nothing.pem"))
    out = ask(stranger, tmp_path)
    assert (out.signal, out.status, out.note) == (OK, FAILED, APPROVED)


@pytest.mark.skipif(sys.platform != "darwin", reason="only a Mac reaches for Apple's list")
def test_with_apples_list_a_stranger_still_gets_pythons_words(tmp_path, stranger, no_certificates):
    out = ask(stranger, tmp_path)
    assert out.status == FAILED and "CERTIFICATE_VERIFY_FAILED" in out.note and "Install Certificates" not in out.note


POINTS = "{} points to {}, which isn't there, can't be read or holds no certificates Python can use. Correct or remove that setting, then run the same command again."
EMPTY = "{} is set but empty. Correct or remove that setting, then run the same command again."


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has its own store, which is never empty")
@pytest.mark.parametrize("name", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
@pytest.mark.parametrize("value", ["gone", "useless", ""])
def test_a_setting_that_points_to_nothing_is_named(tmp_path, stranger, no_certificates, monkeypatch, name, value):
    (tmp_path / "useless").mkdir()
    if name == "SSL_CERT_FILE":
        (tmp_path / "useless/list.pem").write_text("not a certificate")
    path = str(tmp_path / value / "list.pem" if name == "SSL_CERT_FILE" else tmp_path / value) if value else ""
    monkeypatch.setenv(name, path)
    out = ask(stranger, tmp_path)
    assert (out.signal, out.status, out.note) == (OK, FAILED, POINTS.format(name, path) if value else EMPTY.format(name))
    assert stranger.tries == 1


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has its own store, which these two settings don't empty")
@pytest.mark.parametrize("value", ["", "/nowhere/company.pem"])
def test_python_itself_takes_a_useless_setting_at_its_word(tmp_path, stranger, monkeypatch, value):
    """No stand-in: this Python, with both settings useless. An empty one counts as set for Python too."""
    monkeypatch.setenv("SSL_CERT_FILE", value)
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "nothing"))
    assert ssl.create_default_context().cert_store_stats()["x509"] == 0
    http = fetch.Http(timeout=5, rewrite=stranger.rewrite)
    assert http.tls.cert_store_stats()["x509"] == 0  # not Apple's list in its place
    assert http.tls.verify_mode == ssl.CERT_REQUIRED and http.tls.check_hostname
    assert ask(stranger, tmp_path).note == (POINTS.format("SSL_CERT_FILE", value) if value else EMPTY.format("SSL_CERT_FILE"))


def test_a_useless_setting_beside_one_that_works_is_no_trouble(tmp_path, stranger, monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "cert.pem"))
    monkeypatch.setenv("SSL_CERT_DIR", "")
    stranger.rewrite = lambda url, was=stranger.rewrite: was(url).replace("127.0.0.1", "localhost")
    r = fetch.Http(timeout=5, rewrite=stranger.rewrite).get("https://docs.google.com/")
    assert r.status == 501 and not r.error  # it knows this server now, which can't answer anything


def test_a_copy_names_the_setting_and_does_not_retry(tmp_path, stranger, no_certificates, monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "gone.pem"))
    stub(tmp_path / "Drive/a.gdoc", "okdoc1aaaaaa")
    res = run.copy_library(run.Options(
        source=tmp_path / "Drive", dest=tmp_path / "Copy", http=fetch.Http(timeout=5, rewrite=stranger.rewrite), retry_wait=0,
        pacer=Pacer(start=1, maximum=1, min_gap=0, sleep_cap=0.01), say=lambda m: None))
    assert res.code == run.EXIT_FAILED and res.summary["counts"] == {"failed": 1}
    row = json.loads((tmp_path / "Copy/.gdocout/files.jsonl").read_text(encoding="utf-8"))
    assert row["note"] == POINTS.format("SSL_CERT_FILE", tmp_path / "gone.pem") and stranger.tries == 1


def test_several_folders_of_certificates_count(tmp_path, monkeypatch):
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("SSL_CERT_DIR", os.pathsep.join([str(tmp_path / "one"), str(tmp_path / "two")]))
    empty = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    assert not fetch._holds_certificates(empty)
    (tmp_path / "two/0a1b2c3d.0").write_text("a certificate")
    assert fetch._holds_certificates(empty)


def test_a_folder_of_certificates_counts(tmp_path, monkeypatch):
    """Many Linux systems keep certificates in a folder that Python reads only when it needs one."""
    folder = tmp_path / "certs"
    folder.mkdir()
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "nothing.pem"))
    monkeypatch.setenv("SSL_CERT_DIR", str(folder))
    empty = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    assert not fetch._holds_certificates(empty)
    (folder / "0a1b2c3d.0").write_text("a certificate")
    assert fetch._holds_certificates(empty)


def test_a_copy_does_not_retry_a_certificate_error(tmp_path, stranger):
    src = tmp_path / "Drive"
    stub(src / "a.gdoc", "okdoc1aaaaaa")
    res = run.copy_library(run.Options(
        source=src, dest=tmp_path / "Copy", http=fetch.Http(timeout=5, rewrite=stranger.rewrite), retry_wait=0,
        pacer=Pacer(start=1, maximum=1, min_gap=0, sleep_cap=0.01), say=lambda m: None))
    assert res.code == run.EXIT_FAILED and res.summary["counts"] == {"failed": 1}
    assert stranger.tries == 1
