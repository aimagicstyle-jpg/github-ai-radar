"""GitHub Search API collector with two-window freshness (45d + 180d) and rate-limit guard."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone

import requests

from src.models import CandidateDTO

logger = logging.getLogger(__name__)

PRIORITY_ECOSYSTEM_QUERIES: list[tuple[str, str, int]] = [
    ("gemini OR gemini-live OR google-genai OR ai-studio", "Gemini Ecosystem", 15),
    ("chatgpt OR openai OR skydive OR realtime-api", "ChatGPT & OpenAI", 15),
    ("kimi OR moonshot-ai OR kimi-k2", "Kimi & Moonshot", 10),
]

DEFAULT_MAINSTREAM_QUERIES = [
    "llm OR ai-agent OR mcp-server",
]

_UNSAFE_QUERY_CHARS_RE = re.compile(r'["\':;\r\n]+')


def sanitize_search_query(raw_query: str) -> str:
    cleaned = _UNSAFE_QUERY_CHARS_RE.sub(" ", raw_query or "")
    return " ".join(cleaned.split())[:120]


def _respect_rate_limit(resp: requests.Response) -> None:
    remaining = resp.headers.get("X-RateLimit-Remaining")
    reset_ts = resp.headers.get("X-RateLimit-Reset")
    if remaining == "0" and reset_ts and reset_ts.isdigit():
        wait = max(1, min(65, int(reset_ts) - int(time.time()) + 2))
        logger.warning("GitHub Search rate limit reached; sleeping %ds until reset", wait)
        time.sleep(wait)


def search_repositories(
    query: str,
    github_token: str = "",
    days_pushed: int = 14,
    days_created: int | None = 45,
    min_stars: int = 25,
    sort: str = "stars",
    per_page: int = 8,
    matched_topic: str = "",
    source: str = "github_search",
) -> list[CandidateDTO]:
    clean_q = sanitize_search_query(query)
    if not clean_q:
        return []
    today_utc = datetime.now(timezone.utc).date()
    pushed_since = (today_utc - timedelta(days=days_pushed)).isoformat()
    parts = [f"({clean_q})", f"pushed:>={pushed_since}", f"stars:>={min_stars}", "archived:false", "fork:false"]
    if days_created is not None:
        created_since = (today_utc - timedelta(days=days_created)).isoformat()
        parts.append(f"created:>={created_since}")

    full_query = " ".join(parts)
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    resp = requests.get(
        "https://api.github.com/search/repositories",
        headers=headers,
        params={"q": full_query, "sort": sort, "order": "desc", "per_page": per_page},
        timeout=20,
    )
    _respect_rate_limit(resp)
    if resp.status_code in (403, 422):
        logger.warning("GitHub Search HTTP %d for query '%s'", resp.status_code, clean_q)
        return []
    resp.raise_for_status()

    items = resp.json().get("items", [])
    return [
        CandidateDTO(
            full_name=item["full_name"],
            url=item["html_url"],
            description=item.get("description") or "",
            language=item.get("language") or "",
            license_spdx=(item.get("license") or {}).get("spdx_id") or "",
            stars=item.get("stargazers_count", 0),
            forks=item.get("forks_count", 0),
            open_issues=item.get("open_issues_count", 0),
            is_archived=bool(item.get("archived")),
            is_fork=bool(item.get("fork")),
            created_at=(item.get("created_at") or "")[:10],
            pushed_at=(item.get("pushed_at") or "")[:10],
            topics=item.get("topics") or [],
            source=source,
            matched_topic=matched_topic,
        )
        for item in items
    ]


def collect_topic_candidates(
    translated_topics: dict[str, list[str]],
    github_token: str = "",
    pacing_seconds: float = 1.4,
) -> list[CandidateDTO]:
    """Two-window search (fresh <=45d + rising <=180d) avoiding stale mega-repos and noisy sort=updated."""
    collected: list[CandidateDTO] = []

    for q, label, stars_floor in PRIORITY_ECOSYSTEM_QUERIES:
        try:
            collected.extend(
                search_repositories(
                    q,
                    github_token=github_token,
                    days_created=45,
                    days_pushed=12,
                    min_stars=stars_floor,
                    per_page=10,
                    matched_topic=label,
                    source="priority_ai_search",
                )
            )
            time.sleep(pacing_seconds)
        except Exception as exc:
            logger.warning("Priority AI search failed for '%s': %s", q, exc)

    for q in DEFAULT_MAINSTREAM_QUERIES:
        try:
            collected.extend(
                search_repositories(
                    q,
                    github_token=github_token,
                    days_created=21,
                    days_pushed=7,
                    min_stars=180,
                    per_page=10,
                    matched_topic="AI Mega-Breakout",
                    source="mainstream_search",
                )
            )
            time.sleep(pacing_seconds)
        except Exception as exc:
            logger.warning("Mainstream search failed for '%s': %s", q, exc)

    for ru_topic, queries in translated_topics.items():
        if not queries:
            continue
        # Window A: fast-rising fresh repos (created in last 45 days)
        try:
            collected.extend(
                search_repositories(
                    queries[0],
                    github_token=github_token,
                    days_created=45,
                    days_pushed=14,
                    min_stars=20,
                    per_page=8,
                    matched_topic=ru_topic,
                    source="personal_search",
                )
            )
            time.sleep(pacing_seconds)
        except Exception as exc:
            logger.warning("Topic fresh search failed for '%s': %s", ru_topic, exc)

        # Window B: rising mid-age tools (created in last 180 days, active in last 10 days)
        q_b = queries[1] if len(queries) > 1 else queries[0]
        try:
            collected.extend(
                search_repositories(
                    q_b,
                    github_token=github_token,
                    days_created=180,
                    days_pushed=10,
                    min_stars=100,
                    per_page=8,
                    matched_topic=ru_topic,
                    source="personal_search",
                )
            )
            time.sleep(pacing_seconds)
        except Exception as exc:
            logger.warning("Topic mid-age search failed for '%s': %s", ru_topic, exc)

    return collected
