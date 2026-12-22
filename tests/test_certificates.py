"""Certificates: Apple's list for a Mac's Python that has none, and what's said when checking fails.

Nothing here turns checking off, and nothing leaves this computer.
"""

import http.server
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
    """What python.org's Python for Mac is like before its Install Certificates step."""
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "nothing.pem"))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "nothing"))


@pytest.fixture
def stranger(tmp_path):
    """An https server on this computer whose certificate nobody knows. The key is made for each test run, never kept."""
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    try:
        r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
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


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has its own store, which these two settings don't empty")
def test_no_certificate_at_all_is_said_in_plain_words(tmp_path, stranger, no_certificates, monkeypatch):
    monkeypatch.setattr(fetch, "APPLE_CERTIFICATES", str(tmp_path / "nothing.pem"))
    out = ask(stranger, tmp_path)
    assert (out.signal, out.status, out.note) == (OK, FAILED, APPROVED)


@pytest.mark.skipif(sys.platform != "darwin", reason="only a Mac reaches for Apple's list")
def test_with_apples_list_a_stranger_still_gets_pythons_words(tmp_path, stranger, no_certificates):
    out = ask(stranger, tmp_path)
    assert out.status == FAILED and "CERTIFICATE_VERIFY_FAILED" in out.note and "Install Certificates" not in out.note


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
