"""Time the local analysis pipeline on a long PDF without contacting a model."""

import asyncio
import json
from io import BytesIO
from threading import Lock
from time import perf_counter

from .live_detection import LiveDetector
from .openrouter import PROMPT_VERSION, OpenRouterClient
from .pdf_worker import extract_blocks

_PAGES = 126
_ANCHOR_PREFIX = "A porter enters through the east door of studio "


def _synthetic_pdf() -> bytes:
    from reportlab.pdfgen.canvas import Canvas

    stream = BytesIO()
    pdf = Canvas(stream, pagesize=(612, 792), invariant=True)
    for page in range(1, _PAGES + 1):
        pdf.drawString(72, 740, f"INT. STUDIO {page} - DAY")
        for paragraph in range(15):
            pdf.drawString(72, 704 - 36 * paragraph, (
                f"At station {paragraph + 1}, a folded cloth rests on the worktable."
            ))
        pdf.drawString(72, 148, f"{_ANCHOR_PREFIX}{page}.")
        pdf.showPage()
    pdf.save()
    return stream.getvalue()


async def benchmark() -> dict:
    pdf = _synthetic_pdf()
    requests = 0
    count_lock = Lock()

    def synthetic_transport(body: bytes, _key: str) -> tuple[int, bytes]:
        nonlocal requests
        with count_lock:
            requests += 1
        payload = json.loads(json.loads(body)["messages"][-1]["content"])
        changes = [
            {
                "type": "subject_change", "detail": "A porter enters the studio.",
                "evidence": [{"block_id": block["block_id"], "quote": block["text"].strip()}],
            }
            for block in payload["primary"] if block["text"].strip().startswith(_ANCHOR_PREFIX)
        ]
        return 200, json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"changes": changes})}}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cost": 0},
        }).encode()

    client = OpenRouterClient(api_key="offline-benchmark", transport=synthetic_transport)
    started = perf_counter()
    blocks = extract_blocks(pdf)
    analysis_started = perf_counter()
    detector = LiveDetector(call=client.detect_window, concurrency=4, pack_windows=True)
    result = await detector.detect(blocks)
    implicit = [candidate for candidate in result.candidates if candidate.cue == "inferred"]
    page_by_block = {block.block_id: block.page for block in blocks}
    detected_pages = [page_by_block[candidate.source_spans[0].block_id] for candidate in implicit]
    if result.error_code or sorted(detected_pages) != list(range(1, _PAGES + 1)):
        raise RuntimeError("The offline benchmark did not resolve every expected page.")

    extraction_ms = round((analysis_started - started) * 1000)
    first = result.summary.first_implicit_result_ms
    return {
        "provider": "local_stub", "prompt_version": PROMPT_VERSION,
        "pdf_pages": _PAGES, "source_blocks": len(blocks), "requests": requests,
        "implicit_results": len(implicit), "extraction_ms": extraction_ms,
        "first_implicit_result_ms": None if first is None else extraction_ms + first,
        "analysis_ms": result.summary.elapsed_ms,
        "total_ms": extraction_ms + result.summary.elapsed_ms,
        "provider_latency_measured": False,
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(benchmark()), indent=2))
