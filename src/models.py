"""Core data contracts shared across collectors, momentum scoring, filters, LLM, and delivery."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


class CandidateDTO(BaseModel):
    full_name: str
    url: str
    description: str = ""
    language: str = ""
    license_spdx: str = ""
    stars: int = 0
    stars_today: int = 0
    forks: int = 0
    open_issues: int = 0
    is_archived: bool = False
    is_fork: bool = False
    created_at: str = ""
    pushed_at: str = ""
    topics: list[str] = Field(default_factory=list)
    latest_release: str = ""
    latest_release_date: str = ""
    source: str = "github"
    matched_topic: str = ""
    hn_points: int = 0
    momentum_score: float = 0.0
    stars_per_day: float = 0.0


class ReleaseInfo(BaseModel):
    tag_name: str
    name: str = ""
    published_at: str = ""
    url: str = ""
    description: str = ""


class IssueInfo(BaseModel):
    title: str
    url: str = ""
    comments_count: int = 0
    body_snippet: str = ""


class RepoDetails(BaseModel):
    candidate: CandidateDTO
    readme_text: str = ""
    releases: list[ReleaseInfo] = Field(default_factory=list)
    issues: list[IssueInfo] = Field(default_factory=list)


class TriageSelection(BaseModel):
    full_name: str
    bucket: Literal["mainstream", "personal", "evergreen"]
    score: int = Field(ge=1, le=10)
    maturity_label: Literal["Новинка", "Активный рост", "Крупное обновление", "Золотой фонд"]
    reason: str = ""


class TriageResponse(BaseModel):
    selected: list[TriageSelection] = Field(default_factory=list)


class DossierContent(BaseModel):
    why_useful: str
    setup_and_cost: str
    feedback_from_issues: str
    releases_and_alternatives: str


class AnalyzedProject(BaseModel):
    full_name: str
    essence: str
    benefit: str
    entry_barrier: str
    dossier: DossierContent


class BatchDigestResponse(BaseModel):
    highlights_30s: str = ""
    items: list[AnalyzedProject] = Field(default_factory=list)


class WeeklyProjectReview(BaseModel):
    full_name: str
    status_note: str
    essence: str
    entry_barrier: str
    quick_dossier: str


class WeeklyBatchResponse(BaseModel):
    section_intro: str = ""
    items: list[WeeklyProjectReview] = Field(default_factory=list)
