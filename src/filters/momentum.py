"""Quantitative Momentum / Breakout Velocity scoring (inspired by git-breakout & OSS Insight)."""

from __future__ import annotations

import math
from datetime import date

from src.models import CandidateDTO


def score_momentum(candidate: CandidateDTO, today: date) -> CandidateDTO:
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

    score = (
        math.log1p(max(0, candidate.stars_today)) * 55.0
        + math.log1p(max(0.0, stars_per_day)) * 28.0
        + math.log1p(max(0, candidate.stars)) * 5.0
        + math.log1p(max(0, candidate.forks)) * 2.0
        + freshness_bonus
        + hn_bonus
    )
    return candidate.model_copy(
        update={
            "momentum_score": round(score, 1),
            "stars_per_day": stars_per_day,
        }
    )


def rank_by_momentum(candidates: list[CandidateDTO], today: date) -> list[CandidateDTO]:
    scored = [score_momentum(c, today) for c in candidates]
    scored.sort(key=lambda c: c.momentum_score, reverse=True)
    return scored
