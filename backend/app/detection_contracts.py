from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field

from .models import Category, Contract, DetectionCue, VisualBeat

PassageKind = Literal["action", "dialogue", "marker", "unknown"]


@dataclass(frozen=True)
class WindowSegment:
    ref: str
    block_id: str
    page: int
    revision: int
    start: int
    text: str
    scene_heading: str | None = None
    location: str | None = None
    time_cue: str | None = None
    scene_label: str | None = None
    previous_location: str | None = None
    scene_location: str | None = None
    kind: PassageKind = "unknown"

    @property
    def can_anchor_event(self) -> bool:
        return self.kind in {"action", "unknown"}


@dataclass(frozen=True)
class DetectionWindow:
    index: int
    primary: tuple[WindowSegment, ...]
    before: tuple[WindowSegment, ...] = ()
    after: tuple[WindowSegment, ...] = ()
    scene_heading: str | None = None
    location: str | None = None
    time_cue: str | None = None


class WindowEvidence(Contract):
    block_id: Annotated[str, Field(min_length=1, max_length=100)]
    quote: Annotated[str, Field(min_length=1, max_length=600)]


NullableDetail = Annotated[str, Field(min_length=1, max_length=160)] | None


class WindowChange(Contract):
    category: Category
    description: Annotated[str, Field(min_length=1, max_length=300, pattern=r"\S")]
    cue: DetectionCue
    evidence: Annotated[list[WindowEvidence], Field(min_length=1, max_length=4)]
    subject: NullableDetail
    from_location: NullableDetail
    to_location: NullableDetail
    time_cue: NullableDetail
    visual_beat: VisualBeat | None = None


class CompactEvidence(Contract):
    block_id: Annotated[str, Field(min_length=1, max_length=100)]
    quote: Annotated[str, Field(min_length=1, max_length=320)]


class CompactChange(Contract):
    category: Category = Field(alias="type", description="Camera change category")
    description: Annotated[str, Field(min_length=1, max_length=140, pattern=r"\S")] = Field(alias="detail")
    evidence: Annotated[list[CompactEvidence], Field(min_length=1, max_length=3)]
    subject: NullableDetail = Field(None, alias="actor", description="Visible subject or object")
    from_location: NullableDetail = Field(None, alias="from", description="Departure location named by the action")
    to_location: NullableDetail = Field(None, alias="to", description="Destination named by the action")
    time_cue: NullableDetail = Field(None, alias="time", description="Time cue supported by the script")
    visual_beat: VisualBeat | None = Field(None, alias="beat")

    def to_window_change(self) -> WindowChange:
        return WindowChange(
            **self.model_dump(),
            cue="explicit" if self.category in {"scene_heading", "transition"} else "inferred",
        )


class CompactWindowOutput(Contract):
    changes: Annotated[list[CompactChange], Field(max_length=48)]


class ContextOnlyEvidence(ValueError):
    """The model anchored an action suggestion in spoken dialogue."""


@dataclass(frozen=True)
class UsageSample:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None


@dataclass(frozen=True)
class WindowResult:
    changes: list[WindowChange]
    usage: UsageSample
    provider: str | None = None


class ProviderFailure(Exception):
    """A classified, content-free provider failure."""

    def __init__(
        self, code: str, *, retryable: bool = False, abort: bool = False,
        usage: UsageSample | None = None, retry_after: float | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.abort = abort
        self.usage = usage
        self.retry_after = retry_after
