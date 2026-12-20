"""Early-signal collector: discovers fresh GitHub tools posted on Show HN (2-5 days before Trending)."""

from __future__ import annotations

import logging
import re
import time

import requests

from src.models import CandidateDTO

logger = logging.getLogger(__name__)
_GH_REPO_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")


def extract_github_full_name(url: str) -> str | None:
    if not url:
        return None
    m = _GH_REPO_RE.search(url)
    if not m:
        return None
    full_name = m.group(1).rstrip("/")
    if full_name.endswith(".git"):
        full_name = full_name[:-4]
    parts = full_name.split("/")
    if len(parts) != 2 or parts[0].lower() in {"topics", "search", "trending", "orgs", "marketplace"}:
        return None
    return full_name


def fetch_show_hn_github(
    hours_back: int = 48,
    min_points: int = 15,
    hits_per_page: int = 35,
    timeout: int = 15,
) -> list[CandidateDTO]:
    since_ts = int(time.time()) - hours_back * 3600
    params = {
        "tags": "show_hn",
        "numericFilters": f"created_at_i>{since_ts},points>={min_points}",
        "hitsPerPage": hits_per_page,
    }
    try:
        resp = requests.get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params=params,
            timeout=timeout,
        )
        resp.raise_for_status()
        hits = resp.json().get("hits") or []
    except Exception as exc:
        logger.warning("Show HN fetch failed (%s); continuing without HN signals", exc)
        return []

    seen: set[str] = set()
    results: list[CandidateDTO] = []
    for hit in hits:
        full_name = extract_github_full_name(hit.get("url") or "")
        if not full_name:
            continue
        key = full_name.lower()
        if key in seen:
            continue
        seen.add(key)
        title = (hit.get("title") or "").replace("Show HN:", "").strip()
        points = int(hit.get("points") or 0)
        results.append(
            CandidateDTO(
                full_name=full_name,
                url=f"https://github.com/{full_name}",
                description=title,
                hn_points=points,
                source="show_hn",
            )
        )
    logger.info("Show HN collector found %d GitHub repos (points>=%d)", len(results), min_points)
    return results
