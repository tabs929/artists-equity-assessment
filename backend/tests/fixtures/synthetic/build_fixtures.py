"""Render original screenplay text and locate hand-authored labels within it."""

import json
from pathlib import Path
from textwrap import wrap

from reportlab.pdfgen.canvas import Canvas

DIRECTORY = Path(__file__).resolve().parent


def event(category, *evidence, **metadata):
    return category, evidence, metadata


SCRIPTS = {
    "screenplay": {
        "split": "tuning",
        "width": 61,
        "pages": [
            """INT. PARKED VAN - MORNING

Nora steps out of the van, crosses the lobby, and enters the service elevator. She holds the elevator doors while""",
            """a courier squeezes inside carrying a blue crate.

                                               CUT TO:

RECEIVING BAY

Nora rolls the crate onto the receiving bay floor.

                         NORA
                 My sister was at the marina yesterday.""",
        ],
        "events": [
            event("scene_heading", (1, "INT. PARKED VAN - MORNING"), to_location="parked van"),
            event("focus_change", (1, "Nora steps out of the van"), subject="Nora"),
            event("location_shift", (1, "crosses the lobby"), from_location="parked van", to_location="lobby"),
            event("location_shift", (1, "enters the service elevator"), from_location="lobby", to_location="service elevator"),
            event("subject_change", (1, "She holds the elevator doors while"), (2, "a courier squeezes inside carrying a blue crate."), subject="courier"),
            event("transition", (2, "CUT TO:")),
            event("location_shift", (2, "RECEIVING BAY Nora rolls the crate onto the receiving bay floor."), to_location="receiving bay"),
        ],
        "negative": (2, "My sister was at the marina yesterday."),
    },
    "prose": {
        "split": "tuning",
        "width": 68,
        "pages": [
            """Morning light fills the parked van.

Nora climbs down from the van, walks across the lobby, and boards the service elevator. She holds the doors open as""",
            """a courier slips into the elevator with a blue crate.

The delivery continues in the receiving bay where Nora rolls the crate onto the floor.

"My sister spent yesterday at the marina," Nora says.""",
        ],
        "events": [
            event("focus_change", (1, "Nora climbs down from the van"), subject="Nora"),
            event("location_shift", (1, "walks across the lobby"), from_location="parked van", to_location="lobby"),
            event("location_shift", (1, "boards the service elevator"), from_location="lobby", to_location="service elevator"),
            event("subject_change", (1, "She holds the doors open as"), (2, "a courier slips into the elevator with a blue crate."), subject="courier"),
            event("location_shift", (2, "The delivery continues in the receiving bay"), to_location="receiving bay"),
        ],
        "negative": (2, "My sister spent yesterday at the marina,"),
    },
    "holdout": {
        "split": "holdout",
        "width": 49,
        "pages": [
            """Daylight spills over the dashboard of a parked van.

Nora puts both feet on the pavement outside. She strides through the lobby and reaches for""",
            """the service lift doors, then steps inside. A courier joins her, a blue crate wedged under his arm.

By the time Nora sets the crate down, they are on the receiving bay floor.

"Yesterday my sister went down to the marina," Nora says.""",
        ],
        "events": [
            event("focus_change", (1, "Nora puts both feet on the pavement outside."), subject="Nora"),
            event("location_shift", (1, "She strides through the lobby"), from_location="parked van", to_location="lobby"),
            event("location_shift", (1, "and reaches for"), (2, "the service lift doors, then steps inside."), from_location="lobby", to_location="service elevator"),
            event("subject_change", (2, "A courier joins her, a blue crate wedged under his arm."), subject="courier"),
            event("location_shift", (2, "they are on the receiving bay floor."), to_location="receiving bay"),
        ],
        "negative": (2, "Yesterday my sister went down to the marina,"),
    },
}


def evidence_span(pages, page, excerpt):
    text = " ".join(pages[page - 1].split())
    if text.count(excerpt) != 1:
        raise ValueError(f"Page {page} must contain this excerpt once: {excerpt!r}")
    start = text.index(excerpt)
    return {"page": page, "start": start, "end": start + len(excerpt), "excerpt": excerpt}


def write_pdf(name, pages, width):
    canvas = Canvas(str(DIRECTORY / f"{name}.pdf"), pagesize=(612, 792), invariant=True)
    canvas.setTitle(f"Synthetic screenplay - {name}")
    for page in pages:
        text = canvas.beginText(80, 710)
        text.setFont("Courier", 12, leading=16)
        for line in page.splitlines():
            if len(line) <= width:
                text.textLine(line)
                continue
            for wrapped_line in wrap(line, width=width):
                text.textLine(wrapped_line)
        canvas.drawText(text)
        canvas.showPage()
    canvas.save()


def main():
    catalog = {}
    for name, script in SCRIPTS.items():
        pages = script["pages"]
        catalog[name] = {
            "split": script["split"],
            "events": [
                {
                    "category": category,
                    "spans": [evidence_span(pages, *span) for span in evidence],
                    **metadata,
                }
                for category, evidence, metadata in script["events"]
            ],
            "hard_negatives": [
                {
                    "reason": "Dialogue describes an off-screen visit.",
                    "span": evidence_span(pages, *script["negative"]),
                }
            ],
        }
        write_pdf(name, pages, script["width"])

    (DIRECTORY / "expected_camera_changes.json").write_text(
        json.dumps(catalog, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
