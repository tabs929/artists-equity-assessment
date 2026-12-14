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


class CameraChange(ChangeFields):
    row_id: NonEmptyText
    cue: DetectionCue | Literal["manual"]
    original_spans: list[SourceSpan] = Field(default_factory=list)
    original_excerpt: str | None = None
    reviewed_spans: list[SourceSpan] = Field(default_factory=list)
    reviewed_excerpt: str | None = None
    review_status: ReviewStatus = "needs_review"
    reviewer_notes: str | None = None

    @model_validator(mode="after")
    def check_detected_evidence(self) -> Self:
        if self.cue == "manual":
            return self
        if not self.original_spans or not (self.original_excerpt or "").strip():
            raise ValueError("detected rows require original evidence")
        return self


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
    detection_source: Literal["sample", "unavailable"] | None = None

    @model_validator(mode="after")
    def check_progress(self) -> Self:
        if self.completed + self.failed > self.total:
            raise ValueError("completed and failed counts must fit within total")
        return self


class ReviewEdit(Contract):
    expected_revision: Annotated[int, Field(ge=0, strict=True)]
    description: Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]
    reviewed_excerpt: Annotated[str, Field(max_length=4000)]
