"""Deterministic anti-hype filter, case-insensitive merging, CJK detection, and 30-day dedup."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from typing import Any

from src.filters.track_filters import PRIORITY_ECOSYSTEM_PATTERNS, TrackFilterEngine
from src.models import CandidateDTO

_AWESOME_NAME_RE = re.compile(
    r"(^|/)(awesome[-_]|curated[-_]|roadmap)|[-_]awesome([-_]|$)",
    re.IGNORECASE,
)
_NSFW_SPAM_RE = re.compile(r"\bnsfw\b|top-nsfw|uncensored\s+images\s+and\s+videos", re.IGNORECASE)
_AWESOME_TOPICS = {
    "awesome",
    "awesome-list",
    "curated-list",
    "roadmap",
    "resources",
    "reading-list",
    "interview-questions",
    "cheat-sheet",
}
_MAJOR_VER_RE = re.compile(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _extract_major(tag: str) -> int | None:
    if not tag:
        return None
    m = _MAJOR_VER_RE.search(tag)
    return int(m.group(1)) if m else None


def is_predominantly_cjk(text: str, min_cjk: int = 8) -> bool:
    if not text:
        return False
    cjk_count = len(_CJK_RE.findall(text))
    latin_cyr = sum(1 for ch in text if ("a" <= ch.lower() <= "z") or ("а" <= ch.lower() <= "я"))
    return cjk_count >= min_cjk and cjk_count > latin_cyr * 1.5


def merge_candidates(candidates: list[CandidateDTO]) -> list[CandidateDTO]:
    merged: dict[str, CandidateDTO] = {}
    for c in candidates:
        key = c.full_name.lower()
        if key not in merged:
            merged[key] = c
            continue
        prev = merged[key]
        merged[key] = prev.model_copy(
            update={
                "description": prev.description or c.description,
                "language": prev.language or c.language,
                "license_spdx": prev.license_spdx or c.license_spdx,
                "stars": max(prev.stars, c.stars),
                "stars_today": max(prev.stars_today, c.stars_today),
                "forks": max(prev.forks, c.forks),
                "open_issues": max(prev.open_issues, c.open_issues),
                "is_archived": prev.is_archived or c.is_archived,
                "is_fork": prev.is_fork or c.is_fork,
                "created_at": prev.created_at or c.created_at,
                "pushed_at": max(prev.pushed_at, c.pushed_at),
                "topics": list(dict.fromkeys(prev.topics + c.topics)),
                "latest_release": prev.latest_release or c.latest_release,
                "latest_release_date": prev.latest_release_date or c.latest_release_date,
                "matched_topic": prev.matched_topic or c.matched_topic,
                "hn_points": max(prev.hn_points, c.hn_points),
            }
        )
    return list(merged.values())


def is_low_signal(
    candidate: CandidateDTO,
    stop_words_by_topic: dict[str, set[str]] | None = None,
    track_engine: TrackFilterEngine | None = None,
) -> tuple[bool, str]:
    if candidate.is_archived:
        return True, "archived"
    if candidate.is_fork:
        return True, "fork"
    desc = (candidate.description or "").strip()
    if len(desc) < 15:
        return True, "missing_or_short_description"
    if _NSFW_SPAM_RE.search(f"{candidate.full_name} {desc}"):
        return True, "nsfw_spam"
    if (
        candidate.created_at
        and candidate.stars >= 100
        and candidate.forks == 0
        and candidate.open_issues == 0
        and candidate.stars_today == 0
        and candidate.hn_points == 0
    ):
        return True, "suspicious_zero_forks_spam"

    is_kimi = bool(re.search(PRIORITY_ECOSYSTEM_PATTERNS["kimi"], f"{candidate.full_name} {desc}", re.IGNORECASE))
    if not is_kimi and is_predominantly_cjk(desc):
        return True, "cjk_only_description"
    if _AWESOME_NAME_RE.search(candidate.full_name):
        return True, "awesome_list_name"
    repo_topics = {t.lower() for t in candidate.topics}
    if repo_topics & _AWESOME_TOPICS and not candidate.language:
        return True, "curated_list_without_code"

    if track_engine is not None:
        verdict = track_engine.evaluate(candidate, track=candidate.track or "global")
        if not verdict.allowed:
            return True, verdict.reason

    _BROAD_STOP_WORDS_BAN = {"business", "commercial", "enterprise", "company", "office"}
    if (
        stop_words_by_topic
        and candidate.source == "personal_search"
        and candidate.matched_topic in stop_words_by_topic
    ):
        haystack = f"{candidate.full_name} {desc} {' '.join(candidate.topics)}"
        for sw in stop_words_by_topic[candidate.matched_topic]:
            sw_clean = sw.strip().lower()
            if len(sw_clean) < 3 or sw_clean in _BROAD_STOP_WORDS_BAN:
                continue
            if re.search(rf"\b{re.escape(sw_clean)}\b", haystack, re.IGNORECASE):
                return True, f"stop_word:{sw_clean}"

    return False, ""


def is_recently_shown(
    candidate: CandidateDTO,
    history: dict[str, dict[str, Any]],
    today: date,
    dedup_days: int = 30,
) -> tuple[bool, str]:
    record = history.get(candidate.full_name.lower()) or history.get(candidate.full_name)
    if not record:
        return False, ""
    last_shown_raw = record.get("last_shown_at", "")
    if not last_shown_raw:
        return False, ""
    try:
        last_shown = date.fromisoformat(last_shown_raw)
    except ValueError:
        return False, ""

    days_ago = (today - last_shown).days
    if days_ago >= dedup_days:
        return False, ""

    # Hard minimum 10-day cooldown prevents rapid-tag repos (v22 -> v23) from repeating every 48h
    if days_ago < 10:
        return True, f"shown_{days_ago}d_ago_cooldown"

    prev_major = _extract_major(record.get("last_release_tag", ""))
    curr_major = _extract_major(candidate.latest_release)
    if prev_major is not None and curr_major is not None and curr_major > prev_major:
        return False, "major_release_override"

    prev_stars = max(1, int(record.get("last_shown_stars", 0)))
    star_diff = candidate.stars - prev_stars
    if star_diff >= 500 and (star_diff / prev_stars) >= 0.50:
        return False, "star_surge_override"

    return True, f"shown_{days_ago}d_ago"


def filter_candidates(
    candidates: list[CandidateDTO],
    history: dict[str, dict[str, Any]],
    today: date,
    dedup_days: int = 30,
    stop_words_by_topic: dict[str, set[str]] | None = None,
    track_engine: TrackFilterEngine | None = None,
) -> list[CandidateDTO]:
    engine = track_engine or TrackFilterEngine()
    merged = merge_candidates(candidates)
    kept: list[CandidateDTO] = []
    for c in merged:
        low, _ = is_low_signal(c, stop_words_by_topic=stop_words_by_topic, track_engine=engine)
        if low:
            continue
        dup, _ = is_recently_shown(c, history=history, today=today, dedup_days=dedup_days)
        if dup:
            continue
        kept.append(c)
    return kept


def select_balanced_for_triage(
    candidates: list[CandidateDTO],
    max_mainstream: int = 38,
    per_topic_quota: int = 12,
    total_cap: int = 85,
) -> list[CandidateDTO]:
    mainstream: list[CandidateDTO] = []
    by_topic: dict[str, list[CandidateDTO]] = defaultdict(list)

    for c in candidates:
        if c.source == "personal_search" and c.matched_topic:
            by_topic[c.matched_topic].append(c)
        else:
            mainstream.append(c)

    selected: list[CandidateDTO] = mainstream[:max_mainstream]
    topic_names = list(by_topic.keys())
    idx = 0
    while len(selected) < total_cap and topic_names:
        added_this_round = False
        for t in list(topic_names):
            bucket = by_topic[t]
            if idx < min(per_topic_quota, len(bucket)):
                selected.append(bucket[idx])
                added_this_round = True
                if len(selected) >= total_cap:
                    break
        if not added_this_round:
            break
        idx += 1

    return selected
