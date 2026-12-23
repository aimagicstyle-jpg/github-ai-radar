"""
Isolated GitHub Search collector helpers for RU, 1C, and Polygraphy tracks (v3.2 addon).
Uses GitHub REST Search-safe queries (<= 4 OR per query line) with polite pacing (~2.6s)
and never crashes the whole run if one query returns HTTP 422/403/429 or times out.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


logger = logging.getLogger(__name__)
DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

LANE_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "ru": {"query_file": "ru_queries.txt", "min_stars": 12, "lookback_days": 21, "per_page": 10},
    "1c": {"query_file": "1c_queries.txt", "min_stars": 5, "lookback_days": 30, "per_page": 10},
    "polygraphy": {"query_file": "polygraphy_queries.txt", "min_stars": 3, "lookback_days": 30, "per_page": 10},
}



def _load_lane_settings(config_dir: Path) -> Dict[str, Any]:
    settings_file = config_dir / "v32_settings.json"
    if not settings_file.exists():
        return {}
    try:
        return json.loads(settings_file.read_text(encoding="utf-8")).get("lanes", {})
    except Exception:
        return {}


def load_query_lines(path: Path) -> List[str]:
    if not path.exists():
        return []
    lines: List[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            lines.append(line)
    return lines


def build_search_query(raw_query: str, min_stars: int, lookback_days: int, today: Optional[dt.date] = None) -> str:
    ref_day = today or dt.date.today()
    since = (ref_day - dt.timedelta(days=lookback_days)).isoformat()
    return f"{raw_query} stars:>={min_stars} pushed:>={since} archived:false fork:false"


def normalize_search_item(item: Dict[str, Any], track: str) -> Dict[str, Any]:
    return {
        "github_id": item.get("id"),
        "full_name": item.get("full_name", ""),
        "url": item.get("html_url", ""),
        "description": item.get("description") or "",
        "language": item.get("language") or "",
        "license_spdx": ((item.get("license") or {}).get("spdx_id") or "") if isinstance(item.get("license"), dict) else "",
        "topics": item.get("topics") or [],
        "stars": int(item.get("stargazers_count", 0)),
        "forks": int(item.get("forks_count", 0)),
        "open_issues": int(item.get("open_issues_count", 0)),
        "created_at": (item.get("created_at") or "")[:10],
        "pushed_at": (item.get("pushed_at") or "")[:10],
        "source": f"github_search_{track}",
        "track": track,
    }


def _github_get_json(url: str, token: Optional[str] = None, timeout: int = 20) -> Dict[str, Any]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "github-ai-radar-v3.2",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def collect_lane(
    track: str,
    config_dir: Path | str = DEFAULT_CONFIG_DIR,
    token: Optional[str] = None,
    min_stars: Optional[int] = None,
    lookback_days: Optional[int] = None,
    per_page: Optional[int] = None,
    pacing_seconds: float = 2.6,
    fetcher: Optional[Callable[[str, Optional[str]], Dict[str, Any]]] = None,
    today: Optional[dt.date] = None,
) -> List[Dict[str, Any]]:
    """
    Collects deduplicated candidates for track in {"ru", "1c", "polygraphy"}.
    Gracefully skips a failing query (HTTP 422 / transient timeout) and stops cleanly on 403/429.
    """
    if track not in LANE_DEFAULTS:
        raise ValueError(f"Unsupported isolated track: {track}")
    defaults = LANE_DEFAULTS[track]
    cfg = Path(config_dir)
    lane_cfg = _load_lane_settings(cfg).get(track, {})
    if lane_cfg.get("enabled") is False:
        return []
    qfile = cfg / defaults["query_file"]
    stars_floor = lane_cfg.get("min_stars", defaults["min_stars"]) if min_stars is None else min_stars
    days_back = lane_cfg.get("lookback_days", defaults["lookback_days"]) if lookback_days is None else lookback_days
    limit = lane_cfg.get("per_page", defaults["per_page"]) if per_page is None else per_page
    gh_token = token or os.environ.get("GITHUB_TOKEN")
    fetch_fn = fetcher or _github_get_json

    queries = load_query_lines(qfile)
    seen: Dict[str, Dict[str, Any]] = {}
    for idx, raw_q in enumerate(queries):
        if idx > 0 and pacing_seconds > 0:
            time.sleep(pacing_seconds)
        full_q = build_search_query(raw_q, min_stars=stars_floor, lookback_days=days_back, today=today)
        params = urllib.parse.urlencode({"q": full_q, "sort": "updated", "order": "desc", "per_page": limit})
        url = f"https://api.github.com/search/repositories?{params}"
        try:
            payload = fetch_fn(url, gh_token)
        except urllib.error.HTTPError as exc:
            logger.warning("Lane '%s' query failed (HTTP %s): %s", track, exc.code, raw_q)
            if exc.code in (403, 429):
                reset_hdr = exc.headers.get("X-RateLimit-Reset") if exc.headers else None
                if reset_hdr and str(reset_hdr).isdigit() and pacing_seconds > 0:
                    wait = max(1, min(65, int(reset_hdr) - int(time.time()) + 2))
                    logger.warning("Rate limit on lane '%s'; sleeping %ds until reset", track, wait)
                    time.sleep(wait)
                else:
                    logger.warning("Rate limit reached for lane '%s', stopping further queries.", track)
                    break
            continue
        except Exception as exc:
            logger.warning("Lane '%s' query failed (%s): %s", track, exc, raw_q)
            continue

        for item in payload.get("items", []):
            norm = normalize_search_item(item, track=track)
            name = norm["full_name"].lower()
            if name and name not in seen:
                seen[name] = norm
    return list(seen.values())


def collect_all_bonus_lanes(
    config_dir: Path | str = DEFAULT_CONFIG_DIR,
    token: Optional[str] = None,
    pacing_seconds: Optional[float] = None,
    fetcher: Optional[Callable[[str, Optional[str]], Dict[str, Any]]] = None,
    today: Optional[dt.date] = None,
) -> List[Dict[str, Any]]:
    """
    Convenience wrapper collecting polygraphy -> 1c -> ru with cross-lane deduplication
    (if a 1C:Polygraphy repo appears in both `polygraphy` and `1c`, keeps `polygraphy`).
    """
    cfg_lanes = _load_lane_settings(Path(config_dir))
    pace = float(cfg_lanes.get("search_pacing_seconds", 2.6)) if pacing_seconds is None else pacing_seconds
    merged: Dict[str, Dict[str, Any]] = {}
    for idx, lane in enumerate(("polygraphy", "1c", "ru")):
        if cfg_lanes.get(lane, {}).get("enabled") is False:
            continue
        if idx > 0 and pace > 0:
            time.sleep(pace)
        items = collect_lane(
            lane,
            config_dir=config_dir,
            token=token,
            pacing_seconds=pace,
            fetcher=fetcher,
            today=today,
        )
        for item in items:
            key = item["full_name"].lower()
            if key and key not in merged:
                merged[key] = item
    return list(merged.values())
