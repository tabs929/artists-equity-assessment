from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

NonEmptyText = Annotated[str, Field(min_length=1)]
NonNegativeInt = Annotated[int, Field(ge=0)]
PageNumber = Annotated[int, Field(ge=1)]

Category = Literal[
    "scene_heading",
    "transition",
    "location_shift",
    "time_shift",
    "subject_change",
    "focus_change",
    "other",
]
DetectionCue = Literal["explicit", "inferred"]
ReviewStatus = Literal["needs_review", "confirmed"]
VisualBeat = Literal["arrival", "departure", "reveal", "reaction", "tone_shift", "ensemble", "action", "quiet_dialogue"]
CoverageMode = Literal["cut", "hold", "move", "tandem", "transition"]
ReviewText = Annotated[str, Field(max_length=4000)]
JobStatus = Literal[
    "queued", "scanning", "extracting", "detecting", "completed", "partial", "failed"
]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceBlock(Contract):
    block_id: NonEmptyText
    order: NonNegativeInt
    page: PageNumber
    original_text: NonEmptyText
    corrected_text: str | None = None
    revision: NonNegativeInt = 0


class SourceSpan(Contract):
    """A half-open Unicode code point range in a block's named text revision."""

    block_id: NonEmptyText
    text_revision: NonNegativeInt
    start: NonNegativeInt
    end: NonNegativeInt

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be greater than start")
        return self


class ChangeFields(Contract):
    category: Category
    description: NonEmptyText
    scene_label: str | None = None
    scene_heading: str | None = None
    subject: str | None = None
    from_location: str | None = None
    to_location: str | None = None
    time_cue: str | None = None


class Candidate(ChangeFields):
    cue: DetectionCue
    source_spans: list[SourceSpan] = Field(min_length=1)
    visual_beat: VisualBeat | None = None


class CoverageSuggestion(Contract):
    mode: CoverageMode | None = None
    setup: ReviewText | None = None
    timing: ReviewText | None = None
    rationale: ReviewText | None = None


class CameraChange(ChangeFields):
    row_id: NonEmptyText
    cue: DetectionCue | Literal["manual"]
    primary_span: SourceSpan | None = None
    original_spans: list[SourceSpan] = Field(default_factory=list)
    original_excerpt: str | None = None
    reviewed_spans: list[SourceSpan] = Field(default_factory=list)
    reviewed_primary_span: SourceSpan | None = None
    reviewed_excerpt: str | None = None
    review_status: ReviewStatus = "needs_review"
    reviewer_notes: str | None = None
    visual_beat: VisualBeat | None = None
    coverage: CoverageSuggestion | None = None

    @model_validator(mode="after")
    def check_detected_evidence(self) -> Self:
        if self.primary_span is not None and self.primary_span not in self.original_spans:
            raise ValueError("primary evidence must be one of the original spans")
        if self.reviewed_primary_span is not None and self.reviewed_primary_span not in self.reviewed_spans:
            raise ValueError("primary reviewed evidence must be one of the reviewed spans")
        if self.cue == "manual":
            return self
        if not self.original_spans or not (self.original_excerpt or "").strip():
            raise ValueError("detected rows require original evidence")
        return self

    @property
    def reviewed_anchor(self) -> SourceSpan | None:
        return (
            self.reviewed_primary_span or self.primary_span
            or next(iter(self.reviewed_spans), None) or next(iter(self.original_spans), None)
        )


class DetectionSummary(Contract):
    model: str
    provider: str
    total_windows: NonNegativeInt = 0
    completed_windows: NonNegativeInt = 0
    failed_windows: NonNegativeInt = 0
    skipped_windows: NonNegativeInt = 0
    unreviewed_pages: list[PageNumber] = Field(default_factory=list)
    rejected_changes: NonNegativeInt = 0
    dialogue_predictions_filtered: NonNegativeInt = 0
    duplicate_changes: NonNegativeInt = 0
    input_tokens: NonNegativeInt | None = None
    output_tokens: NonNegativeInt | None = None
    reported_cost_usd: Decimal | None = None
    accounted_cost_usd: Decimal | None = None
    run_limit_usd: Decimal | None = None
    daily_limit_usd: Decimal | None = None
    estimated_input_cost_usd: Decimal | None = None
    estimated_output_cost_usd: Decimal | None = None
    unreported_attempts: NonNegativeInt = 0
    retries: NonNegativeInt = 0
    recovery_attempts: NonNegativeInt = 0
    recovered_changes: NonNegativeInt = 0
    elapsed_ms: NonNegativeInt = 0
    first_implicit_result_ms: NonNegativeInt | None = None


class WorkspaceJob(Contract):
    """Public snapshot. The session owner belongs to the server-side store."""

    job_id: NonEmptyText
    revision: NonNegativeInt = 0
    status: JobStatus
    total: NonNegativeInt = 0
    completed: NonNegativeInt = 0
    failed: NonNegativeInt = 0
    blocks: list[SourceBlock] = Field(default_factory=list)
    rows: list[CameraChange] = Field(default_factory=list)
    error_summary: str | None = None
    error_code: str | None = None
    error_page: PageNumber | None = None
    detection_source: Literal["sample", "local", "unavailable", "openrouter"] | None = None
    detection_summary: DetectionSummary | None = None

    @model_validator(mode="after")
    def check_progress(self) -> Self:
        if self.completed + self.failed > self.total:
            raise ValueError("completed and failed counts must fit within total")
        return self


class ReviewRevision(Contract):
    expected_revision: Annotated[int, Field(ge=0, strict=True)]


class ReviewFields(ReviewRevision):
    description: Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]
    reviewed_excerpt: ReviewText
    category: Category | None = None
    scene_label: ReviewText | None = None
    scene_heading: ReviewText | None = None
    subject: ReviewText | None = None
    from_location: ReviewText | None = None
    to_location: ReviewText | None = None
    time_cue: ReviewText | None = None
    reviewer_notes: ReviewText | None = None
    review_status: ReviewStatus | None = None
    visual_beat: VisualBeat | None = None
    coverage: CoverageSuggestion | None = None

    @model_validator(mode="after")
    def require_nonnullable_fields(self) -> Self:
        if any(
            name in self.model_fields_set and getattr(self, name) is None
            for name in ("category", "review_status")
        ):
            raise ValueError("Category and review status must have values when supplied.")
        return self


class ReviewEdit(ReviewFields):
    reviewed_anchor: SourceSpan | None = None


class ReviewAdd(ReviewFields):
    category: Category
    source_block_id: Annotated[str, Field(min_length=1, max_length=100)] | None = None


class ReviewBlockEdit(ReviewRevision):
    corrected_text: Annotated[str, Field(max_length=16_000)] | None
