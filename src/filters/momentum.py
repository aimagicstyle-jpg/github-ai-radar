"""Quantitative Momentum / Breakout Velocity scoring (inspired by git-breakout & OSS Insight)."""

from __future__ import annotations

import math
import re
from datetime import date

from src.filters.track_filters import detect_ai_ecosystem
from src.models import CandidateDTO

_HANDS_FREE_CLUSTER_RE = re.compile(
    r"\bskydive\b|without\s+a?\s*mouse|voice.*desktop|desktop.*voice|computer[-\s]use|control\s+your\s+(?:desktop|computer)|screen\s+agent",
    re.IGNORECASE,
)
_DOCS_CLUSTER_RE = re.compile(
    r"\bocr\b|\bpdf\b|\bspreadsheet\b|\bexcel\b|document\s+pars|\btable\b",
    re.IGNORECASE,
)


def infer_reality_badge(candidate: CandidateDTO) -> str:
    text = f"{candidate.full_name} {candidate.description}".lower()
    if any(tok in text for tok in (".exe", "installer", "windows app", "desktop app", "tauri", "winget")):
        return "📦 Десктоп / Инсталлятор"
    if candidate.latest_release:
        return f"📦 Релиз {candidate.latest_release}"
    if candidate.language:
        return f"🐍 Код ({candidate.language})"
    return "📄 Доки / Промпты"


def infer_trend_cluster(candidate: CandidateDTO, ai_eco: str) -> str:
    hay = f"{candidate.full_name} {candidate.description} {' '.join(candidate.topics)}"
    if _HANDS_FREE_CLUSTER_RE.search(hay):
        return "Управление ПК без мыши"
    if ai_eco == "kimi":
        return "Экосистема Kimi"
    if ai_eco == "gemini":
        return "Экосистема Gemini"
    if ai_eco == "chatgpt":
        return "Экосистема ChatGPT"
    if _DOCS_CLUSTER_RE.search(hay):
        return "Документы и таблицы"
    return ""


def score_momentum(
    candidate: CandidateDTO,
    today: date,
    starred_topics: set[str] | None = None,
) -> CandidateDTO:
    age_days = 365
    if candidate.created_at:
        try:
            created = date.fromisoformat(candidate.created_at[:10])
            age_days = max(1, (today - created).days)
        except ValueError:
            pass

    push_age_days = 14
    if candidate.pushed_at:
        try:
            pushed = date.fromisoformat(candidate.pushed_at[:10])
            push_age_days = max(0, (today - pushed).days)
        except ValueError:
            pass

    stars_per_day = round(candidate.stars / age_days, 2)
    freshness_bonus = max(0, 14 - push_age_days)
    hn_bonus = math.log1p(candidate.hn_points) * 18.0 if candidate.hn_points > 0 else 0.0

    ai_eco = detect_ai_ecosystem(candidate)
    eco_bonus = 38.0 if ai_eco in {"gemini", "chatgpt", "kimi", "multi"} else 0.0
    win_bonus = 12.0 if "windows" in f"{candidate.description} {' '.join(candidate.topics)}".lower() else 0.0

    taste_bonus = 0.0
    if starred_topics:
        repo_topics = {t.lower() for t in candidate.topics}
        if repo_topics & starred_topics:
            taste_bonus = 16.0

    score = (
        math.log1p(max(0, candidate.stars_today)) * 55.0
        + math.log1p(max(0.0, stars_per_day)) * 28.0
        + math.log1p(max(0, candidate.stars)) * 5.0
        + math.log1p(max(0, candidate.forks)) * 2.0
        + freshness_bonus
        + hn_bonus
        + eco_bonus
        + win_bonus
        + taste_bonus
    )
    return candidate.model_copy(
        update={
            "momentum_score": round(score, 1),
            "stars_per_day": stars_per_day,
            "ai_ecosystem": ai_eco,
            "reality_badge": infer_reality_badge(candidate),
            "trend_cluster": infer_trend_cluster(candidate, ai_eco),
        }
    )


def rank_by_momentum(
    candidates: list[CandidateDTO],
    today: date,
    starred_topics: set[str] | None = None,
) -> list[CandidateDTO]:
    scored = [score_momentum(c, today, starred_topics=starred_topics) for c in candidates]
    scored.sort(key=lambda c: c.momentum_score, reverse=True)
    return scored
