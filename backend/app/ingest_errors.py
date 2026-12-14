MAX_PDF_BYTES = 10 * 1024 * 1024


class IngestError(Exception):
    """A safe, client-facing ingestion error."""

    def __init__(self, code: str, message: str, *, page: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.page = page
