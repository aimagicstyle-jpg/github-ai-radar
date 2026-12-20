"""
Bonus-on-top selector for Personal GitHub AI Radar (v3.2 addon).
Keeps regular Block 1 + Block 2 + Watchlist completely untouched and appends
up to `max_bonus_total` (default: 5) strong finds from `polygraphy`, `1c`, and `ru`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


DEFAULT_SETTINGS_PATH = Path(__file__).resolve().parents[2] / "config" / "v32_settings.json"
PRIORITY_TARGET_ONEC_TAGS = {"polygraphy", "erp", "ka", "unf"}


def load_v32_settings(path: Path | str = DEFAULT_SETTINGS_PATH) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _get(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _priority_rank(item: Any, priority_order: Sequence[str]) -> Tuple[int, int, float, int]:
    track = str(_get(item, "track", "global")).lower()
    try:
        track_idx = list(priority_order).index(track)
    except ValueError:
        track_idx = len(priority_order)

    tags = set(_get(item, "onec_tags", ()) or ())
    # Inside 1c/polygraphy, boost exact target configs (Polygraphy/ERP/KA/UNF) over generic 1C tools
    is_exact_target = 0 if (tags & PRIORITY_TARGET_ONEC_TAGS) else 1
    score = float(_get(item, "score", 0) or 0)
    stars = int(_get(item, "stars", 0) or 0)
    return (track_idx, is_exact_target, -score, -stars)


def select_bonus_items(
    regular_items: Sequence[Any],
    bonus_candidates: Iterable[Any],
    max_bonus_total: int = 5,
    min_score: float = 7.0,
    priority_order: Sequence[str] = ("polygraphy", "1c", "ru"),
) -> List[Any]:
    """
    Returns up to `max_bonus_total` bonus items to append ON TOP of `regular_items`.
    - Deduplicates against `regular_items` and within `bonus_candidates` by `full_name`.
    - Filters strictly by `score >= min_score` (no filler when a day is quiet).
    - Orders by track priority (polygraphy -> 1c -> ru), exact target config, score, stars.
    """
    if max_bonus_total <= 0:
        return []

    seen = {
        str(_get(r, "full_name", "")).strip().lower()
        for r in regular_items
        if _get(r, "full_name")
    }
    eligible: List[Any] = []
    for cand in bonus_candidates:
        name = str(_get(cand, "full_name", "")).strip().lower()
        if not name or name in seen:
            continue
        track = str(_get(cand, "track", "")).strip().lower()
        if track not in {"polygraphy", "1c", "ru"}:
            continue
        score = float(_get(cand, "score", 0) or 0)
        if score < min_score:
            continue
        seen.add(name)
        eligible.append(cand)

    eligible.sort(key=lambda x: _priority_rank(x, priority_order))
    return eligible[:max_bonus_total]


def build_bonus_beacons(bonus_items: Sequence[Any]) -> List[str]:
    """
    Creates concise single-line beacons for the «Главное за 30 секунд» block.
    Returns empty list when no bonus items were found.
    """
    beacons: List[str] = []
    for item in bonus_items:
        track = str(_get(item, "track", "")).lower()
        name = str(_get(item, "full_name", "")).strip()
        tags = [t.upper() for t in (_get(item, "onec_tags", ()) or ()) if t in PRIORITY_TARGET_ONEC_TAGS]
        if track == "polygraphy":
            prefix = "Бонус · Полиграфия"
        elif track == "1c":
            suffix = f" ({'/'.join(tags)})" if tags else ""
            prefix = f"Бонус · 1С{suffix}"
        elif track == "ru":
            prefix = "Бонус · Россия"
        else:
            continue
        beacons.append(f"{prefix}: {name}")
    return beacons


def should_show_bonus_section(bonus_items: Sequence[Any]) -> bool:
    return len(bonus_items) > 0
