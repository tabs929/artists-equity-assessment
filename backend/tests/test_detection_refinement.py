"""Offline screenplay cases for passage roles, room context, and compact output."""

import asyncio
import json

from app.detection import resolve_evidence
from app.detection_contracts import WindowChange, WindowEvidence
from app.detection_windows import build_windows, detect_explicit, ground_change
from app.live_detection import LiveDetector
from app.models import SourceBlock
from app.openrouter import OpenRouterClient, QWEN4_MODEL, QWEN4_PROVIDER


# Short original examples with manually assigned categories. Each beat also
# appears verbatim in speech, to check that an exact quote alone is insufficient.
LABELED_BEATS = (
    ("subject_change", "The waitress joins the table with a tray."),
    ("subject_change", "A porter comes through the lobby door."),
    ("subject_change", "The librarian appears at the returns desk."),
    ("subject_change", "A cyclist comes into view behind Nora."),
    ("subject_change", "A nurse enters the waiting room."),
    ("subject_change", "A dog trots into the empty aisle."),
    ("subject_change", "A violinist steps onto the platform."),
    ("subject_change", "Three hotel guests gather around the desk."),
    ("subject_change", "A gardener emerges through the gate."),
    ("subject_change", "An usher leads the group into view."),
    ("subject_change", "The cook joins the others at the window."),
    ("subject_change", "A technician comes in carrying a lantern."),
    ("subject_change", "The conductor appears at the foot of the steps."),
    ("subject_change", "The gallery owner enters through the curtain."),
    ("subject_change", "A second team walks into the rehearsal room."),
    ("location_shift", "Nora crosses into the kitchen."),
    ("location_shift", "Mara moves into the back office."),
    ("location_shift", "Ali steps through the door into the hall."),
    ("location_shift", "Rita climbs inside the stopped trolley."),
    ("location_shift", "Leo walks through the arch into the garden."),
    ("location_shift", "Maya leaves the lift and enters the lobby."),
    ("location_shift", "Dev steps from the terrace into the bedroom."),
    ("location_shift", "They pass from the stage into the wings."),
    ("location_shift", "Ava follows the porter into the laundry."),
    ("location_shift", "The group enters the workshop from the yard."),
    ("location_shift", "Nora crosses from the kitchen into the dining room."),
    ("location_shift", "Mara opens the office door and steps outside."),
    ("location_shift", "The scene returns to the empty living room."),
    ("location_shift", "Rita passes through the service door into the alley."),
    ("location_shift", "The pair step out of the car into the garage."),
    ("focus_change", "A reflection reveals an envelope under the desk."),
    ("focus_change", "Rita holds up the missing name tag."),
    ("focus_change", "Nora stops smiling as the room goes quiet."),
    ("focus_change", "The letter falls open to a blank page."),
    ("focus_change", "The crowd turns toward the silent pianist."),
    ("focus_change", "Maya notices a lit lamp in the dark window."),
    ("focus_change", "The monitor changes from a clock to a live feed."),
    ("focus_change", "Ava lowers the curtain, revealing the finished set."),
    ("focus_change", "Leo steps aside to reveal the empty display case."),
    ("focus_change", "Mara's attention shifts to a blue crate."),
    ("focus_change", "The elevator doors open on a silent corridor."),
    ("focus_change", "Rita's hand pauses above the ringing phone."),
    ("focus_change", "The applause stops as the projector goes dark."),
    ("focus_change", "Nora stares at the empty seat beside her."),
    ("focus_change", "A glint from the shelf draws Dev's gaze."),
    ("time_shift", "Later that night, the same kitchen stands empty."),
    ("time_shift", "At dawn, the lights come on in the same hall."),
    ("time_shift", "Three hours later, Nora is back at her desk."),
    ("time_shift", "The following morning, the gate is wide open."),
    ("time_shift", "On Friday afternoon, the same platform is deserted."),
)


def block(order, text):
    return SourceBlock(block_id=f"b{order}", order=order, page=1, original_text=text)


def test_guardrail_distinguishes_fifty_visible_beats_from_identical_spoken_lines():
    blocks = [block(0, "INT. HOTEL - NIGHT")]
    expected = {}
    categories = {}
    for number, (category, quote) in enumerate(LABELED_BEATS, start=1):
        spoken = block(number * 2 - 1, f"                           NORA\n              {quote}")
        action = block(number * 2, quote)
        blocks.extend((spoken, action))
        expected[action.block_id] = (category, quote)
        categories[quote] = category
    payload_sizes = []

    def synthetic_transport(body, _):
        payload = json.loads(json.loads(body)["messages"][1]["content"])
        changes = []
        for segment in payload["primary"]:
            quote = next((phrase for phrase in categories if phrase in segment["text"]), None)
            if quote is None:
                continue
            assert segment["kind"] == ("action" if segment["block_id"] in expected else "dialogue")
            changes.append({
                "type": categories[quote],
                "detail": quote,
                "evidence": [{"block_id": segment["block_id"], "quote": quote}],
                "actor": None,
                "from": None,
                "to": None,
                "time": None,
                "beat": None,
            })
        compact = json.dumps({"changes": changes}, separators=(",", ":"))
        legacy = json.dumps(
            {"changes": [{
                "category": change["type"],
                "description": change["detail"],
                "evidence": change["evidence"],
                "cue": "inferred",
                "subject": change["actor"],
                "from_location": change["from"],
                "to_location": change["to"],
                "time_cue": change["time"],
                "visual_beat": change["beat"],
            } for change in changes]},
            separators=(",", ":"),
        )
        payload_sizes.append((len(compact), len(legacy)))
        response = {"choices": [{"finish_reason": "stop", "message": {"content": compact}}]}
        return 200, json.dumps(response).encode()

    client = OpenRouterClient(
        api_key="test-key", model=QWEN4_MODEL, provider=QWEN4_PROVIDER, transport=synthetic_transport,
    )
    run = asyncio.run(LiveDetector(call=client.detect_window, pack_windows=True).detect(blocks))
    actual = {
        row.original_spans[0].block_id: (row.category, row.original_excerpt)
        for row in resolve_evidence(run.candidates, blocks) if row.cue == "inferred"
    }
    assert actual == expected
    assert len(actual) == len(LABELED_BEATS) == run.summary.dialogue_predictions_filtered == 50
    assert run.error_code is None and run.summary.failed_windows == 0
    assert sum(a for a, _ in payload_sizes) < sum(b for _, b in payload_sizes) * 0.9


def test_visible_parenthetical_is_eligible_but_dialogue_continuation_cannot_set_room():
    blocks = [
        block(0, "INT. HOUSE - NIGHT"),
        block(1, "                         NORA\n                        (quietly)\n           I can hear the song"),
        block(2, "           KITCHEN\n           from here."),
        block(3, "                         NORA\n                        (crosses into the hall)\n           Come on."),
        block(4, "KITCHEN\nAva opens the door."),
    ]
    windows = build_windows(blocks, pack_short_scenes=True)
    primary = [segment for window in windows for segment in window.primary]
    assert [(seg.kind, seg.location) for seg in primary if seg.block_id == "b2"] == [("dialogue", "HOUSE")]
    assert [seg.kind for seg in primary if seg.block_id == "b3"] == ["dialogue", "action", "dialogue"]
    last = primary[-1]
    assert (last.kind, last.scene_location, last.previous_location, last.location) == (
        "action", "HOUSE", "HOUSE", "KITCHEN",
    )
    assert [change.to_location for change in detect_explicit(blocks)] == ["HOUSE", "KITCHEN"]


def test_indented_camera_direction_is_eligible_but_spoken_reference_is_not():
    blocks = [
        block(0, "          ANGLE ON\n    The swing's broken chain."),
        block(1, "                           NORA\n              Angle on the left looks better."),
    ]
    [window] = build_windows(blocks, pack_short_scenes=True)
    direction, speech = window.primary

    assert direction.can_anchor_event
    assert not speech.can_anchor_event
    change = WindowChange(
        category="focus_change", description="Focus on the broken chain.", cue="inferred",
        evidence=[WindowEvidence(block_id=direction.ref, quote="ANGLE ON")],
        subject=None, to_location=None, from_location=None, time_cue=None,
    )
    candidate = ground_change(change, window)
    assert candidate.cue == "explicit"
    assert candidate.source_spans[0].start == 10


def test_grounding_uses_active_room_and_rejects_destinations_mentioned_only_in_speech():
    blocks = [
        block(0, "INT. HOUSE - NIGHT"),
        block(1, "KITCHEN"),
        block(2, "                         NORA\n           We could go to the marina."),
        block(3, "Nora crosses into the laundry."),
    ]
    [window] = build_windows(blocks, pack_short_scenes=True)
    anchor = window.primary[-1]
    change = WindowChange(
        category="location_shift", description="Nora enters the laundry.", cue="inferred",
        evidence=[WindowEvidence(block_id=anchor.ref, quote="Nora crosses into the laundry.")],
        subject="Nora", to_location="laundry", from_location=None, time_cue=None,
    )
    candidate = ground_change(change, window)
    assert (candidate.from_location, candidate.to_location) == ("KITCHEN", "laundry")
    assert ground_change(change.model_copy(update={"to_location": "marina"}), window).to_location is None


def test_window_with_only_a_heading_and_dialogue_needs_no_provider_call():
    def unexpected_call(_):
        raise AssertionError("Dialogue and known headings have no implicit changes to extract.")

    run = asyncio.run(LiveDetector(call=unexpected_call).detect([
        block(0, "INT. HOUSE - NIGHT"),
        block(1, "                         NORA\n           Yesterday I crossed into the laundry."),
    ]))
    assert run.error_code is None and run.summary.total_windows == 0
    assert [candidate.category for candidate in run.candidates] == ["scene_heading"]
