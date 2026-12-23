"""Lightweight GitHub Trending HTML collector with automatic Search API fallback."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import requests

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover - allows offline tests without bs4 installed locally
    BeautifulSoup = None  # type: ignore[assignment]

from src.models import CandidateDTO

logger = logging.getLogger(__name__)
_INT_RE = re.compile(r"([\d,]+)")


def _parse_int(text: str) -> int:
    m = _INT_RE.search(text or "")
    if not m:
        return 0
    return int(m.group(1).replace(",", ""))


def fetch_trending(
    since: str = "daily",
    github_token: str = "",
    timeout: int = 20,
) -> list[CandidateDTO]:
    url = f"https://github.com/trending?since={since}"
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; PersonalGitHubAIRadar/3.0)",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        candidates = parse_trending_html(resp.text)
        if candidates:
            logger.info("Trending collector parsed %d repos (%s)", len(candidates), since)
            return candidates
        logger.warning("Trending HTML returned 0 repos — falling back to GitHub Search API")
    except Exception as exc:
        logger.warning("Trending HTML fetch failed (%s) — falling back to Search API", exc)

    return _fallback_search(github_token=github_token, days=7 if since == "daily" else 14)


def parse_trending_html(html: str) -> list[CandidateDTO]:
    if BeautifulSoup is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    results: list[CandidateDTO] = []
    for article in soup.select("article.Box-row"):
        h2_link = article.select_one("h2 a")
        if not h2_link or not h2_link.get("href"):
            continue
        full_name = h2_link["href"].strip("/")
        if "/" not in full_name:
            continue
        desc_el = article.select_one("p")
        description = desc_el.get_text(" ", strip=True) if desc_el else ""
        lang_el = article.select_one('[itemprop="programmingLanguage"]')
        language = lang_el.get_text(strip=True) if lang_el else ""

        star_links = article.select("a.Link--muted")
        stars = _parse_int(star_links[0].get_text()) if len(star_links) > 0 else 0
        forks = _parse_int(star_links[1].get_text()) if len(star_links) > 1 else 0

        today_el = article.select_one("span.d-inline-block.float-sm-right")
        stars_today = _parse_int(today_el.get_text()) if today_el else 0

        results.append(
            CandidateDTO(
                full_name=full_name,
                url=f"https://github.com/{full_name}",
                description=description,
                language=language,
                stars=stars,
                stars_today=stars_today,
                forks=forks,
                source="github_trending",
            )
        )
    return results


def _fallback_search(github_token: str = "", days: int = 7) -> list[CandidateDTO]:
    since_date = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    params = {
        "q": f"created:>={since_date} stars:>=50",
        "sort": "stars",
        "order": "desc",
        "per_page": 25,
    }
    resp = requests.get(
        "https://api.github.com/search/repositories",
        headers=headers,
        params=params,
        timeout=20,
    )
    resp.raise_for_status()
    items = resp.json().get("items", [])
    return [
        CandidateDTO(
            full_name=item["full_name"],
            url=item["html_url"],
            description=item.get("description") or "",
            language=item.get("language") or "",
            stars=item.get("stargazers_count", 0),
            forks=item.get("forks_count", 0),
            open_issues=item.get("open_issues_count", 0),
            is_archived=bool(item.get("archived")),
            is_fork=bool(item.get("fork")),
            created_at=(item.get("created_at") or "")[:10],
            pushed_at=(item.get("pushed_at") or "")[:10],
            topics=item.get("topics") or [],
            source="trending_fallback_search",
        )
        for item in items
    ]
