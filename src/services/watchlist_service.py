"""Contour 2 ('Золотой фонд'): tracks fresh releases on proven leaders + 1 rotating 'База дня'."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path

from src.collectors.github_graphql import enrich_candidates_metadata
from src.models import CandidateDTO, TriageSelection
from src.storage import StorageBackend

logger = logging.getLogger(__name__)


def load_watchlist(watchlist_path: Path) -> list[str]:
    if not watchlist_path.exists():
        return []
    repos: list[str] = []
    for raw in watchlist_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "/" not in line:
            continue
        repos.append(line)
    return repos


def pick_evergreen_and_releases(
    watchlist_path: Path,
    storage: StorageBackend,
    github_token: str,
    today: date,
    rotation_days: int = 180,
    dry_run: bool = False,
) -> tuple[list[CandidateDTO], list[TriageSelection]]:
    """Returns up to 1 fresh release from watchlist + 1 unshown 'База дня' proven leader."""
    repo_names = load_watchlist(watchlist_path)
    if not repo_names:
        return [], []

    stubs = [
        CandidateDTO(full_name=name, url=f"https://github.com/{name}", source="watchlist")
        for name in repo_names
    ]
    enriched = enrich_candidates_metadata(stubs, github_token=github_token)
    state = storage.get_watchlist_state()

    cutoff_48h = (today - timedelta(days=2)).isoformat()
    selected_cands: list[CandidateDTO] = []
    selected_meta: list[TriageSelection] = []

    # 1. Fresh release detector (released in last 48h and not yet announced)
    for c in enriched:
        key = c.full_name.lower()
        prev_tag = state.get(key, {}).get("last_announced_release", "")
        if c.latest_release and c.latest_release != prev_tag and c.latest_release_date >= cutoff_48h:
            selected_cands.append(c)
            selected_meta.append(
                TriageSelection(
                    full_name=c.full_name,
                    bucket="evergreen",
                    score=9,
                    maturity_label="Крупное обновление",
                    reason=f"Новый релиз {c.latest_release} проверенного инструмента из Золотого фонда",
                )
            )
            state.setdefault(key, {})["last_announced_release"] = c.latest_release
            break  # Max 1 watchlist release per morning to keep digest crisp

    # 2. Rotating 'База дня' (1 proven leader not spotlighted in last rotation_days)
    already_picked = {c.full_name.lower() for c in selected_cands}
    rot_cutoff = (today - timedelta(days=rotation_days)).isoformat()
    for c in enriched:
        key = c.full_name.lower()
        if key in already_picked:
            continue
        last_spotlight = state.get(key, {}).get("last_spotlight_at", "")
        if not last_spotlight or last_spotlight < rot_cutoff:
            selected_cands.append(c)
            selected_meta.append(
                TriageSelection(
                    full_name=c.full_name,
                    bucket="evergreen",
                    score=9,
                    maturity_label="Золотой фонд",
                    reason="Проверенный лидер из Золотого фонда (рубрика «База дня»)",
                )
            )
            state.setdefault(key, {})["last_spotlight_at"] = today.isoformat()
            if c.latest_release:
                state[key].setdefault("last_announced_release", c.latest_release)
            break

    if not dry_run and selected_cands:
        storage.save_watchlist_state(state)

    return selected_cands, selected_meta
