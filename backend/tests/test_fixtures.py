import json
from pathlib import Path

from pydantic import TypeAdapter
from pypdf import PdfReader

from app.models import Category

FIXTURES = Path(__file__).parent / "fixtures" / "synthetic"


def test_screenplay_labels_resolve_to_text_in_source_order():
    catalog = json.loads((FIXTURES / "expected_camera_changes.json").read_text())
    assert set(catalog) == {"screenplay", "prose", "holdout"}
    assert {name for name, item in catalog.items() if item["split"] == "holdout"} == {
        "holdout"
    }
    category = TypeAdapter(Category)

    for name, fixture in catalog.items():
        reader = PdfReader(FIXTURES / f"{name}.pdf")
        assert len(reader.pages) == 2
        assert all(not page.images for page in reader.pages)
        pages = [" ".join(page.extract_text().split()) for page in reader.pages]
        assert all(pages)
        assert fixture["hard_negatives"]
        assert any(len(event["spans"]) > 1 for event in fixture["events"])
        previous = (0, 0)

        for event in fixture["events"]:
            category.validate_python(event["category"])
            for span in event["spans"]:
                start = (span["page"], span["start"])
                assert previous <= start, (name, event)
                assert_span_matches(pages, span)
                previous = (span["page"], span["end"])

        for negative in fixture["hard_negatives"]:
            assert_span_matches(pages, negative["span"])
            for event in fixture["events"]:
                for span in event["spans"]:
                    assert not overlaps(span, negative["span"]), (name, event)


def test_standard_fixture_has_distinct_action_beats_and_explicit_cues():
    catalog = json.loads((FIXTURES / "expected_camera_changes.json").read_text())
    events = catalog["screenplay"]["events"]
    assert sum(event["category"] == "scene_heading" for event in events) == 1
    assert sum(event["category"] == "transition" for event in events) == 1
    action = events[1:4]
    assert [event["category"] for event in action] == [
        "focus_change", "location_shift", "location_shift"
    ]
    assert all(event["spans"][0]["page"] == 1 for event in action)
    assert {span["page"] for span in events[4]["spans"]} == {1, 2}
    assert all(
        event["category"] not in {"scene_heading", "transition"}
        for event in catalog["prose"]["events"]
    )


def assert_span_matches(pages, span):
    assert 1 <= span["page"] <= len(pages)
    text = pages[span["page"] - 1]
    assert 0 <= span["start"] < span["end"] <= len(text)
    assert text[span["start"] : span["end"]] == span["excerpt"]


def overlaps(left, right):
    return left["page"] == right["page"] and (
        max(left["start"], right["start"]) < min(left["end"], right["end"])
    )
