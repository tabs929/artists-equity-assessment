"""Suggest editorial coverage separately from screenplay evidence."""

import re

from .models import Candidate, CoverageSuggestion


def suggest_coverage(candidate: Candidate, excerpt: str) -> CoverageSuggestion:
    beat = candidate.visual_beat
    if candidate.category == "transition" or candidate.category == "time_shift":
        mode, setup = "transition", "Cut, fade, or matched view"
        timing = "Use the written transition or the first shot of the new time."
        rationale = "Give the change in time or perspective a clear entry point."
    elif beat == "action" or (
        beat is None and re.search(r"\b(?:fight|struggle|collision|chase|dance)(?:s|d|ing)?\b", excerpt, re.I)
    ):
        mode, setup = "tandem", "A · wide master / B · reaction or movement detail"
        timing = "Match both views on the main movement, then return wide when positions change."
        rationale = "Keep everyone’s positions clear while preserving the option of a tighter reaction."
    elif beat == "quiet_dialogue":
        mode, setup = "hold", "Shared two-shot or group frame"
        timing = "Hold across the exchange and the listening beat."
        rationale = "Keep the performance and shared timing intact."
    elif beat == "ensemble":
        mode, setup = "cut", "Wide master, then an active pair or subgroup"
        timing = "Start wide and follow the speaker, entrant, or listener who changes the beat."
        rationale = "Establish where everyone is before narrowing attention."
    elif beat in {"arrival", "departure"} or (
        beat is None and candidate.category == "subject_change"
    ):
        mode, setup = "cut", "Shared medium-wide with the entrance or exit in frame"
        timing = "Widen or reframe as the visible subject enters or leaves."
        rationale = "Let the position change and any immediate reaction read together."
    elif beat in {"reaction", "tone_shift", "reveal"} or candidate.category == "focus_change":
        mode, setup = "cut", "Reaction single or motivated detail"
        timing = "Change the frame when a reveal, look, or sustained pause shifts attention."
        rationale = "Give the viewer time to register what just changed."
    elif candidate.category in {"scene_heading", "location_shift"}:
        mode, setup = "cut", "Establishing master"
        timing = "Show the new space at the threshold or the first action inside it."
        rationale = "Establish the new geography and keep the previous screen direction readable."
    else:
        mode, setup = "cut", "New subject or shared frame"
        timing = "Reframe at the first visible change in the linked passage."
        rationale = "Give the new point of attention a readable frame."
    return CoverageSuggestion(mode=mode, setup=setup, timing=timing, rationale=rationale)
