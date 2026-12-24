"""Fetches user's GitHub starred repositories for cross-device Android <-> Windows 11 bookmark sync and taste boost."""

from __future__ import annotations

import logging
from typing import Any

import requests

logger = logging.getLogger(__name__)


def fetch_user_starred_repos(
    username: str,
    github_token: str = "",
    per_page: int = 50,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """Returns recently starred public repos for `username`. Never raises on network/rate issues."""
    user = (username or "").strip()
    if not user:
        return []
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "github-ai-radar-v3.4",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    try:
        resp = requests.get(
            f"https://api.github.com/users/{user}/starred",
            headers=headers,
            params={"per_page": per_page, "sort": "created", "direction": "desc"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            logger.warning("GitHub starred fetch returned HTTP %d for user '%s'", resp.status_code, user)
            return []
        raw_list = resp.json()
        if not isinstance(raw_list, list):
            return []
    except Exception as exc:
        logger.warning("GitHub starred fetch failed for '%s': %s", user, exc)
        return []

    results: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict) or not item.get("full_name"):
            continue
        results.append(
            {
                "full_name": item["full_name"],
                "url": item.get("html_url") or f"https://github.com/{item['full_name']}",
                "description": item.get("description") or "",
                "language": item.get("language") or "",
                "stars": int(item.get("stargazers_count", 0)),
                "topics": list(item.get("topics") or []),
                "license": ((item.get("license") or {}).get("spdx_id") or "")
                if isinstance(item.get("license"), dict)
                else "",
            }
        )
    logger.info("Loaded %d starred repos for user '%s'", len(results), user)
    return results


def extract_starred_taste_topics(starred_repos: list[dict[str, Any]]) -> set[str]:
    """Extracts lowercase topics from user's GitHub stars to gently boost similar finds."""
    topics: set[str] = set()
    for r in starred_repos[:30]:
        for t in r.get("topics") or []:
            tl = str(t).strip().lower()
            if len(tl) >= 3:
                topics.add(tl)
    return topics
