"""Check PDF uploads and require a clean verdict from the private ClamAV scanner."""

import os
import re
import socket
import struct
from collections.abc import Callable
from time import monotonic

from app.ingest_errors import MAX_PDF_BYTES, IngestError

CHUNK_BYTES = 64 * 1024
SCAN_TIMEOUT_SECONDS = 15
MAX_REPLY_BYTES = 1024
PDF_HEADER = re.compile(rb"%PDF-(?:1\.[0-7]|2\.0)[\r\n]")
FOUND_REPLY = re.compile(rb"stream: ([^\x00-\x1f\x7f]+) FOUND\x00")


def validate_pdf_upload(pdf: bytes) -> None:
    if len(pdf) > MAX_PDF_BYTES:
        raise IngestError("PDF_TOO_LARGE", "Choose a PDF no larger than 10 MiB.")
    if PDF_HEADER.match(pdf) is None:
        raise IngestError("PDF_INVALID_SIGNATURE", "Choose a valid text PDF.")


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _connect(host: str, port: int, deadline: float) -> socket.socket:
    for family, kind, protocol, _, address in socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    ):
        connection = socket.socket(family, kind, protocol)
        try:
            connection.settimeout(_remaining(deadline))
            connection.connect(address)
        except OSError:
            connection.close()
        else:
            return connection
    raise ConnectionError


def _send(connection: socket.socket, data: bytes, deadline: float) -> None:
    connection.settimeout(_remaining(deadline))
    connection.sendall(data)


def _scan_stream(connection: socket.socket, pdf: bytes, deadline: float) -> bytes:
    _send(connection, b"zINSTREAM\0", deadline)
    for offset in range(0, len(pdf), CHUNK_BYTES):
        chunk = pdf[offset : offset + CHUNK_BYTES]
        _send(connection, struct.pack("!I", len(chunk)) + chunk, deadline)
    _send(connection, bytes(4), deadline)
    reply = bytearray()
    # INSTREAM is a one-shot command. Require EOF so extra records cannot
    # turn an otherwise malformed reply into a clean verdict.
    while len(reply) <= MAX_REPLY_BYTES:
        connection.settimeout(_remaining(deadline))
        received = connection.recv(MAX_REPLY_BYTES + 1 - len(reply))
        if not received:
            return bytes(reply)
        reply.extend(received)
    raise ValueError("Scanner reply exceeded its limit")


def scan_with_clamav(pdf: bytes) -> None:
    deadline = monotonic() + SCAN_TIMEOUT_SECONDS
    try:
        host = os.environ.get("CLAMD_HOST", "clamav")
        port = int(os.environ.get("CLAMD_PORT", "3310"))
        if not host or not 1 <= port <= 65535:
            raise ValueError("Invalid scanner address")
        with _connect(host, port, deadline) as connection:
            reply = _scan_stream(connection, pdf, deadline)
    except (OSError, ValueError):
        raise _scanner_unavailable() from None

    if reply == b"stream: OK\0":
        return
    match = FOUND_REPLY.fullmatch(reply)
    if match and not match[1].startswith(b"Heuristics.Limits.Exceeded"):
        raise IngestError("MALWARE_DETECTED", "The security scan rejected this PDF.")
    raise _scanner_unavailable()


def _scanner_unavailable() -> IngestError:
    return IngestError(
        "SCANNER_UNAVAILABLE", "The security scan could not complete. Try again later."
    )


def validate_and_scan(
    pdf: bytes, scanner: Callable[[bytes], None] = scan_with_clamav
) -> None:
    validate_pdf_upload(pdf)
    scanner(pdf)
