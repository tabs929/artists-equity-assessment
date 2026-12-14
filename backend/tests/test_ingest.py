import socket
import struct
from pathlib import Path

import pytest

from app import ingest
from app.ingest_errors import IngestError

SYNTHETIC = Path(__file__).parent / "fixtures" / "synthetic" / "screenplay.pdf"


def test_complete_pdf_is_sent_to_scanner():
    pdf = SYNTHETIC.read_bytes()
    seen = []

    ingest.validate_and_scan(pdf, seen.append)

    assert seen == [pdf]


@pytest.mark.parametrize(
    "content",
    [b"", b"not a PDF", b"\x89PNG\r\n\x1a\n", b"%PDF-FAKE\n"],
)
def test_invalid_upload_never_reaches_scanner(content):
    seen = []

    with pytest.raises(IngestError) as error:
        ingest.validate_and_scan(content, seen.append)

    assert error.value.code == "PDF_INVALID_SIGNATURE"
    assert seen == []


def test_oversize_upload_never_reaches_scanner(monkeypatch):
    monkeypatch.setattr(ingest, "MAX_PDF_BYTES", 10)
    seen = []

    with pytest.raises(IngestError) as error:
        ingest.validate_and_scan(b"%PDF-1.7\n" + b"abc", seen.append)

    assert error.value.code == "PDF_TOO_LARGE"
    assert seen == []


class FakeClamd:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.sent = []
        self.timeouts = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def sendall(self, data):
        self.sent.append(bytes(data))

    def recv(self, size):
        reply = next(self.replies, b"")
        if isinstance(reply, OSError):
            raise reply
        assert len(reply) <= size
        return reply


def install_clamd(monkeypatch, replies):
    fake = FakeClamd(replies)
    monkeypatch.setattr(ingest, "_connect", lambda host, port, deadline: fake)
    return fake


def test_clamd_receives_framed_stream_and_accepts_exact_clean_response(monkeypatch):
    fake = install_clamd(monkeypatch, [b"stream: ", b"OK\0"])
    monkeypatch.setattr(ingest, "CHUNK_BYTES", 3)

    ingest.scan_with_clamav(b"abcdefgh")

    assert b"".join(fake.sent) == (
        b"zINSTREAM\0" + struct.pack("!I", 3) + b"abc"
        + struct.pack("!I", 3) + b"def" + struct.pack("!I", 2) + b"gh" + bytes(4)
    )
    assert fake.closed


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (b"stream: Example.Signature FOUND\0", "MALWARE_DETECTED"),
        (b"stream: Heuristics.Limits.Exceeded FOUND\0", "SCANNER_UNAVAILABLE"),
        (b"stream: incomplete scan ERROR\0", "SCANNER_UNAVAILABLE"),
        (b"stream: OK", "SCANNER_UNAVAILABLE"),
        (b"stream: OK\0unrelated", "SCANNER_UNAVAILABLE"),
        (b"x" * 1024, "SCANNER_UNAVAILABLE"),
        (b"", "SCANNER_UNAVAILABLE"),
        (socket.timeout(), "SCANNER_UNAVAILABLE"),
    ],
)
def test_scanner_failures_never_look_clean(monkeypatch, reply, code):
    fake = install_clamd(monkeypatch, [reply])

    with pytest.raises(IngestError) as error:
        ingest.scan_with_clamav(b"screenplay")

    assert error.value.code == code
    assert fake.closed


def test_scanner_unreachable_fails_closed(monkeypatch):
    def failed_connection(*_):
        raise ConnectionRefusedError

    monkeypatch.setattr(ingest, "_connect", failed_connection)

    with pytest.raises(IngestError) as error:
        ingest.scan_with_clamav(b"screenplay")

    assert error.value.code == "SCANNER_UNAVAILABLE"


def test_single_deadline_bounds_the_scan_across_multiple_operations(monkeypatch):
    fake = install_clamd(monkeypatch, [b"stream: OK\0"])
    clock = iter([0, 1, 2, 3, 4, 5])
    monkeypatch.setattr(ingest, "monotonic", lambda: next(clock))
    monkeypatch.setattr(ingest, "SCAN_TIMEOUT_SECONDS", 4)

    with pytest.raises(IngestError) as error:
        ingest.scan_with_clamav(b"screenplay")

    assert error.value.code == "SCANNER_UNAVAILABLE"
    assert fake.timeouts == [3, 2, 1]
