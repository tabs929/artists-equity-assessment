import json
import socket
from time import monotonic

import pytest

from app.ingest_errors import MAX_PDF_BYTES, IngestError
from app.parser_transport import (
    _decode_result,
    _receive_frame,
    _send_frame,
    parse_pdf,
)


def test_frame_round_trip():
    sender, receiver = socket.socketpair()
    with sender, receiver:
        _send_frame(sender, b"contents", monotonic() + 1)
        assert _receive_frame(receiver, 8, monotonic() + 1) == b"contents"


@pytest.mark.parametrize("size", [0, 17])
def test_frame_length_is_rejected_before_reading_body(size):
    sender, receiver = socket.socketpair()
    with sender, receiver:
        sender.sendall(size.to_bytes(4, "big"))
        with pytest.raises(ValueError, match="frame length"):
            _receive_frame(receiver, 16, monotonic() + 1)


def test_frame_truncated_by_peer_fails_closed():
    sender, receiver = socket.socketpair()
    with receiver:
        with sender:
            sender.sendall(b"\x00\x00\x00\x08short")
        with pytest.raises(OSError, match="incomplete"):
            _receive_frame(receiver, 16, monotonic() + 1)


def test_read_timeout_has_an_overall_deadline():
    sender, receiver = socket.socketpair()
    with sender, receiver:
        sender.sendall(b"\x00\x00\x00\x01")
        with pytest.raises(TimeoutError):
            _receive_frame(receiver, 16, monotonic() + 0.03)


def test_result_decodes_typed_source_blocks():
    result = _decode_result(
        b'{"blocks":[{"block_id":"p1-b1","page":1,"order":0,"original_text":"Hall."}]}'
    )
    assert result[0].original_text == "Hall."
    assert result[0].page == 1


def test_worker_error_preserves_pdf_code_and_page():
    document = {"error": {"code": "PDF_CONTAINS_IMAGES", "message": "Images on page 2.", "page": 2}}
    with pytest.raises(IngestError) as error:
        _decode_result(json.dumps(document).encode())
    assert error.value.code == "PDF_CONTAINS_IMAGES"
    assert error.value.page == 2


@pytest.mark.parametrize("data", [b'{"blocks":[]}', b'{"error":{},"blocks":[]}', b'{}'])
def test_malformed_worker_result_fails_closed(data):
    with pytest.raises(ValueError):
        _decode_result(data)


def test_client_rejects_oversized_input_without_a_server(tmp_path, monkeypatch):
    monkeypatch.setenv("PDF_PARSER_SOCKET", str(tmp_path / "missing.sock"))
    with pytest.raises(IngestError) as error:
        parse_pdf(b"x" * (MAX_PDF_BYTES + 1))
    assert error.value.code == "PDF_TOO_LARGE"


def test_missing_worker_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("PDF_PARSER_SOCKET", str(tmp_path / "missing.sock"))
    with pytest.raises(IngestError) as error:
        parse_pdf(b"%PDF-")
    assert error.value.code == "PARSER_UNAVAILABLE"
