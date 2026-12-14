"""Private length-framed bridge from the API to the isolated PDF parser."""

import json
import os
import resource
import signal
import socket
import stat
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryFile
from time import monotonic
from typing import Annotated

from pydantic import Field, TypeAdapter

from app.ingest_errors import MAX_PDF_BYTES, IngestError
from app.models import Contract, PageNumber, SourceBlock

DEFAULT_SOCKET = "/run/pdf-parser/parser.sock"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
IO_SECONDS = 3
WORKER_SECONDS = 12
CLIENT_SECONDS = IO_SECONDS * 2 + WORKER_SECONDS


class _WorkerError(Contract):
    code: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]
    message: Annotated[str, Field(min_length=1, max_length=300)]
    page: PageNumber | None = None


class _Failure(Contract):
    error: _WorkerError


class _Success(Contract):
    blocks: list[SourceBlock] = Field(min_length=1)


_RESPONSE = TypeAdapter(_Failure | _Success)


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("PDF parser transfer timed out")
    return remaining


def _receive_exact(connection: socket.socket, length: int, deadline: float) -> bytes:
    data = bytearray(length)
    view = memoryview(data)
    while view:
        connection.settimeout(_remaining(deadline))
        count = connection.recv_into(view)
        if not count:
            raise OSError("incomplete PDF parser frame")
        view = view[count:]
    return bytes(data)


def _receive_frame(connection: socket.socket, limit: int, deadline: float) -> bytes:
    length = int.from_bytes(_receive_exact(connection, 4, deadline), "big")
    if not 0 < length <= limit:
        raise ValueError("invalid PDF parser frame length")
    return _receive_exact(connection, length, deadline)


def _send_frame(connection: socket.socket, data: bytes, deadline: float) -> None:
    connection.settimeout(_remaining(deadline))
    connection.sendall(len(data).to_bytes(4, "big"))
    connection.settimeout(_remaining(deadline))
    connection.sendall(data)


def _decode_result(data: bytes) -> list[SourceBlock]:
    result = _RESPONSE.validate_json(data)
    if isinstance(result, _Failure):
        error = result.error
        raise IngestError(error.code, error.message, page=error.page)
    return result.blocks


def parse_pdf(pdf: bytes) -> list[SourceBlock]:
    """Submit already-scanned bytes to the private worker and validate its reply."""
    if not pdf:
        raise IngestError("PDF_INVALID", "The PDF is empty.")
    if len(pdf) > MAX_PDF_BYTES:
        raise IngestError("PDF_TOO_LARGE", "The PDF exceeds the upload limit.")

    deadline = monotonic() + CLIENT_SECONDS
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(IO_SECONDS)
            connection.connect(os.getenv("PDF_PARSER_SOCKET", DEFAULT_SOCKET))
            _send_frame(connection, pdf, deadline)
            data = _receive_frame(connection, MAX_RESPONSE_BYTES, deadline)
        return _decode_result(data)
    except IngestError:
        raise
    except (OSError, ValueError) as exc:
        raise IngestError(
            "PARSER_UNAVAILABLE", "The PDF processor could not complete. Please try again."
        ) from exc


def _failure(code: str, message: str, page: int | None = None) -> bytes:
    response = _Failure(error=_WorkerError(code=code, message=message, page=page))
    return response.model_dump_json().encode()


def _run_worker(pdf: bytes) -> bytes:
    # An unnamed file on the parser's tmpfs caps output even if extraction fails.
    # The PDF input itself stays in memory and is passed over stdin.
    with TemporaryFile() as output:
        try:
            subprocess.run(
                [sys.executable, "-m", "app.parser_transport", "--extract"],
                input=pdf,
                stdout=output,
                stderr=subprocess.DEVNULL,
                env={"PYTHONDONTWRITEBYTECODE": "1"},
                timeout=WORKER_SECONDS,
                check=True,
            )
        except subprocess.TimeoutExpired:
            return _failure("PDF_LIMIT_EXCEEDED", "The PDF exceeded the processing time limit.")
        except subprocess.CalledProcessError as exc:
            if exc.returncode in (-signal.SIGXCPU, -signal.SIGXFSZ):
                return _failure("PDF_LIMIT_EXCEEDED", "The PDF exceeded a processing limit.")
            return _failure(
                "PDF_PROCESSING_FAILED",
                "The PDF could not be processed. Export a fresh text PDF and retry.",
            )

        output.seek(0)
        data = output.read(MAX_RESPONSE_BYTES + 1)
        if not 0 < len(data) <= MAX_RESPONSE_BYTES:
            return _failure("PDF_LIMIT_EXCEEDED", "The extracted script exceeded the output limit.")
        return data


def _extract() -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (8, 9))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_RESPONSE_BYTES, MAX_RESPONSE_BYTES))
    if sys.platform == "linux":
        memory = 384 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))

    from app.pdf_worker import extract_blocks

    pdf = sys.stdin.buffer.read(MAX_PDF_BYTES + 1)
    if not 0 < len(pdf) <= MAX_PDF_BYTES:
        sys.stdout.buffer.write(
            _failure("PDF_LIMIT_EXCEEDED", "The PDF exceeded the processing input limit.")
        )
        return
    try:
        blocks = extract_blocks(pdf)
    except IngestError as exc:
        data = _failure(exc.code, exc.message, exc.page)
    except MemoryError:
        data = _failure("PDF_LIMIT_EXCEEDED", "The PDF exceeded the processing memory limit.")
    else:
        data = json.dumps(
            {"blocks": [block.model_dump(mode="json") for block in blocks]},
            ensure_ascii=False,
        ).encode()
    if len(data) > MAX_RESPONSE_BYTES:
        data = _failure("PDF_LIMIT_EXCEEDED", "The extracted script exceeded the output limit.")
    sys.stdout.buffer.write(data)


def _handle_connection(connection: socket.socket) -> None:
    pdf = _receive_frame(connection, MAX_PDF_BYTES, monotonic() + IO_SECONDS)
    result = _run_worker(pdf)
    _send_frame(connection, result, monotonic() + IO_SECONDS)


def _serve() -> None:
    path = Path(os.getenv("PDF_PARSER_SOCKET", DEFAULT_SOCKET))
    try:
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise RuntimeError("The PDF parser socket path is occupied by a non-socket file")
    except FileNotFoundError:
        pass
    else:
        path.unlink()

    os.umask(0o077)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        listener.listen(4)
        while True:
            connection, _ = listener.accept()
            with connection:
                try:
                    _handle_connection(connection)
                except (OSError, ValueError):
                    # Disconnects and invalid or incomplete frames belong to this request.
                    continue


if __name__ == "__main__":
    if sys.argv[1:] == ["--extract"]:
        _extract()
    else:
        _serve()
