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
    seen: set[str] = set()
    for raw in watchlist_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "/" not in line:
            continue
        key = line.lower()
        if key not in seen:
            seen.add(key)
            repos.append(line)
    return repos


def pick_evergreen_and_releases(
    watchlist_path: Path,
    storage: StorageBackend,
    github_token: str,
    today: date,
    rotation_days: int = 180,
    dry_run: bool = False,
    exclude_keys: set[str] | None = None,
    persist_state: bool = True,
    out_state: dict[str, dict] | None = None,
) -> tuple[list[CandidateDTO], list[TriageSelection]]:
    """Returns up to 1 fresh release from watchlist + 1 unshown 'База дня' proven leader."""
    repo_names = load_watchlist(watchlist_path)
    if not repo_names:
        return [], []

    blocked = {k.lower() for k in (exclude_keys or set())}
    stubs = [
        CandidateDTO(full_name=name, url=f"https://github.com/{name}", source="watchlist")
        for name in repo_names
    ]
    enriched = enrich_candidates_metadata(stubs, github_token=github_token)
    state = storage.get_watchlist_state()

    cutoff_48h = (today - timedelta(days=2)).isoformat()
    selected_cands: list[CandidateDTO] = []
    selected_meta: list[TriageSelection] = []

    # 1. Fresh release detector (released in last 48h, not yet announced, and not already in Contour 1)
    for c in enriched:
        key = c.full_name.lower()
        if key in blocked:
            continue
        c_fixed = c.model_copy(update={"url": f"https://github.com/{c.full_name}"})
        prev_tag = state.get(key, {}).get("last_announced_release", "")
        if c_fixed.latest_release and c_fixed.latest_release != prev_tag and c_fixed.latest_release_date >= cutoff_48h:
            selected_cands.append(c_fixed)
            selected_meta.append(
                TriageSelection(
                    full_name=c_fixed.full_name,
                    bucket="evergreen",
                    score=9,
                    maturity_label="Крупное обновление",
                    reason=f"Новый релиз {c_fixed.latest_release} проверенного инструмента из Золотого фонда",
                )
            )
            entry = state.setdefault(key, {})
            entry["last_announced_release"] = c_fixed.latest_release
            entry["last_spotlight_at"] = today.isoformat()
            break  # Max 1 watchlist release per morning to keep digest crisp

    # 2. Rotating 'База дня' (1 proven leader not spotlighted in last rotation_days & not in Contour 1)
    already_picked = blocked | {c.full_name.lower() for c in selected_cands}
    rot_cutoff = (today - timedelta(days=rotation_days)).isoformat()
    for c in enriched:
        key = c.full_name.lower()
        if key in already_picked:
            continue
        c_fixed = c.model_copy(update={"url": f"https://github.com/{c.full_name}"})
        last_spotlight = state.get(key, {}).get("last_spotlight_at", "")
        if not last_spotlight or last_spotlight < rot_cutoff:
            selected_cands.append(c_fixed)
            selected_meta.append(
                TriageSelection(
                    full_name=c_fixed.full_name,
                    bucket="evergreen",
                    score=9,
                    maturity_label="Золотой фонд",
                    reason="Проверенный лидер из Золотого фонда (рубрика «База дня»)",
                )
            )
            state.setdefault(key, {})["last_spotlight_at"] = today.isoformat()
            if c_fixed.latest_release:
                state[key].setdefault("last_announced_release", c_fixed.latest_release)
            break

    if out_state is not None:
        out_state.clear()
        out_state.update(state)

    if persist_state and not dry_run and selected_cands:
        storage.save_watchlist_state(state)

    return selected_cands, selected_meta
