"""Storage abstraction and resilient JSON-in-Git implementation (v3.0)."""

from __future__ import annotations

import json
import logging
import os
import shutil
from abc import ABC, abstractmethod
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.models import CandidateDTO

logger = logging.getLogger(__name__)


class StorageBackend(ABC):
    @abstractmethod
    def get_history(self) -> dict[str, dict[str, Any]]:
        ...

    @abstractmethod
    def record_shown(
        self,
        candidates: list[CandidateDTO],
        shown_date: date,
        bucket_map: dict[str, str],
        score_map: dict[str, int],
    ) -> None:
        ...

    @abstractmethod
    def record_snapshots(self, candidates: list[CandidateDTO], snap_date: date) -> None:
        ...

    @abstractmethod
    def prune_all(
        self,
        today: date,
        snapshot_days: int = 60,
        history_days: int = 180,
        digests_days: int = 90,
    ) -> dict[str, int]:
        ...

    @abstractmethod
    def is_digest_sent(self, digest_type: str, digest_date: date) -> bool:
        ...

    @abstractmethod
    def mark_digest_sent(
        self, digest_type: str, digest_date: date, item_names: list[str]
    ) -> None:
        ...

    @abstractmethod
    def get_topics_cache(self) -> dict[str, dict[str, Any]]:
        ...

    @abstractmethod
    def save_topics_cache(self, cache: dict[str, dict[str, Any]]) -> None:
        ...

    @abstractmethod
    def get_watchlist_state(self) -> dict[str, dict[str, Any]]:
        ...

    @abstractmethod
    def save_watchlist_state(self, state: dict[str, dict[str, Any]]) -> None:
        ...

    @abstractmethod
    def get_weekly_candidates(
        self, today: date, max_top: int = 10, max_gems: int = 5
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        ...


class JsonStorage(StorageBackend):
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.history_path = self.data_dir / "history.json"
        self.snapshots_path = self.data_dir / "snapshots.json"
        self.topics_cache_path = self.data_dir / "topics_cache.json"
        self.digests_path = self.data_dir / "digests.json"
        self.watchlist_state_path = self.data_dir / "watchlist_state.json"

    def _read_json(self, path: Path) -> dict[str, Any]:
        if not path.exists():
            return {}
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError as exc:
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup = path.with_suffix(f".corrupt.{ts}.bak")
            shutil.copy2(path, backup)
            logger.error("Corrupted JSON in %s (%s). Backed up to %s.", path.name, exc, backup.name)
            return {}

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, path)

    def get_history(self) -> dict[str, dict[str, Any]]:
        raw = self._read_json(self.history_path)
        return {k.lower(): v for k, v in raw.items()}

    def record_shown(
        self,
        candidates: list[CandidateDTO],
        shown_date: date,
        bucket_map: dict[str, str],
        score_map: dict[str, int],
    ) -> None:
        history = self.get_history()
        date_str = shown_date.isoformat()
        for c in candidates:
            key = c.full_name.lower()
            history[key] = {
                "full_name": c.full_name,
                "url": c.url,
                "last_shown_at": date_str,
                "last_shown_stars": c.stars,
                "last_release_tag": c.latest_release,
                "bucket": bucket_map.get(key, "mainstream"),
                "score": score_map.get(key, 7),
                "description": c.description[:300],
            }
        self._write_json(self.history_path, history)

    def record_snapshots(self, candidates: list[CandidateDTO], snap_date: date) -> None:
        raw = self._read_json(self.snapshots_path)
        snapshots: dict[str, dict[str, Any]] = {k.lower(): v for k, v in raw.items()}
        date_str = snap_date.isoformat()
        for c in candidates:
            key = c.full_name.lower()
            repo_snaps = snapshots.setdefault(key, {})
            existing = repo_snaps.get(date_str, {})
            repo_snaps[date_str] = {
                "full_name": c.full_name,
                "stars": max(c.stars, existing.get("stars", 0)),
                "forks": max(c.forks, existing.get("forks", 0)),
                "open_issues": c.open_issues or existing.get("open_issues", 0),
                "latest_release": c.latest_release or existing.get("latest_release", ""),
                "url": c.url or existing.get("url", ""),
                "description": (c.description or existing.get("description", ""))[:250],
            }
        self._write_json(self.snapshots_path, snapshots)

    def prune_all(
        self,
        today: date,
        snapshot_days: int = 60,
        history_days: int = 180,
        digests_days: int = 90,
    ) -> dict[str, int]:
        counts = {"snapshots": 0, "history": 0, "digests": 0}

        snap_cutoff = (today - timedelta(days=snapshot_days)).isoformat()
        snapshots = self._read_json(self.snapshots_path)
        cleaned_snaps: dict[str, dict[str, Any]] = {}
        for repo, date_map in snapshots.items():
            kept = {d: v for d, v in date_map.items() if d >= snap_cutoff}
            counts["snapshots"] += len(date_map) - len(kept)
            if kept:
                cleaned_snaps[repo.lower()] = kept
        if counts["snapshots"] > 0:
            self._write_json(self.snapshots_path, cleaned_snaps)

        hist_cutoff = (today - timedelta(days=history_days)).isoformat()
        history = self.get_history()
        cleaned_hist = {
            k: v for k, v in history.items() if v.get("last_shown_at", "") >= hist_cutoff
        }
        counts["history"] = len(history) - len(cleaned_hist)
        if counts["history"] > 0:
            self._write_json(self.history_path, cleaned_hist)

        dig_cutoff = (today - timedelta(days=digests_days)).isoformat()
        digests = self._read_json(self.digests_path)
        cleaned_dig = {
            k: v for k, v in digests.items() if v.get("digest_date", "") >= dig_cutoff
        }
        counts["digests"] = len(digests) - len(cleaned_dig)
        if counts["digests"] > 0:
            self._write_json(self.digests_path, cleaned_dig)

        return counts

    def is_digest_sent(self, digest_type: str, digest_date: date) -> bool:
        digests = self._read_json(self.digests_path)
        key = f"{digest_type}:{digest_date.isoformat()}"
        return digests.get(key, {}).get("status") == "sent"

    def mark_digest_sent(
        self, digest_type: str, digest_date: date, item_names: list[str]
    ) -> None:
        digests = self._read_json(self.digests_path)
        key = f"{digest_type}:{digest_date.isoformat()}"
        digests[key] = {
            "digest_type": digest_type,
            "digest_date": digest_date.isoformat(),
            "status": "sent",
            "items": item_names,
            "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self._write_json(self.digests_path, digests)

    def get_topics_cache(self) -> dict[str, dict[str, Any]]:
        return self._read_json(self.topics_cache_path)

    def save_topics_cache(self, cache: dict[str, dict[str, Any]]) -> None:
        self._write_json(self.topics_cache_path, cache)

    def get_watchlist_state(self) -> dict[str, dict[str, Any]]:
        raw = self._read_json(self.watchlist_state_path)
        return {k.lower(): v for k, v in raw.items()}

    def save_watchlist_state(self, state: dict[str, dict[str, Any]]) -> None:
        self._write_json(self.watchlist_state_path, {k.lower(): v for k, v in state.items()})

    def get_weekly_candidates(
        self, today: date, max_top: int = 10, max_gems: int = 5
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        week_start = (today - timedelta(days=7)).isoformat()
        history = self.get_history()
        raw_snaps = self._read_json(self.snapshots_path)
        snapshots = {k.lower(): v for k, v in raw_snaps.items()}

        shown_this_week: set[str] = set()
        top_week: list[dict[str, Any]] = []
        for key, meta in history.items():
            if meta.get("last_shown_at", "") >= week_start:
                shown_this_week.add(key)
                delta = self._calc_7d_baseline(snapshots.get(key, {}), week_start)
                display_name = meta.get("full_name") or delta["full_name"] or key
                baseline_stars = delta["first_stars"] or meta.get("last_shown_stars", 0)
                top_week.append(
                    {
                        "full_name": display_name,
                        "url": meta.get("url", f"https://github.com/{display_name}"),
                        "score": meta.get("score", 7),
                        "baseline_stars": baseline_stars,
                        "current_stars": delta["latest_stars"] or meta.get("last_shown_stars", 0),
                        "stars_delta_7d": delta["stars_delta"],
                        "days_seen": delta["days_seen"],
                        "latest_release": delta["latest_release"] or meta.get("last_release_tag", ""),
                    }
                )

        top_week.sort(key=lambda x: (x["score"], x["stars_delta_7d"]), reverse=True)

        hidden_gems: list[dict[str, Any]] = []
        for key, date_map in snapshots.items():
            if key in shown_this_week:
                continue
            delta = self._calc_7d_baseline(date_map, week_start)
            if delta["days_seen"] >= 2 and delta["stars_delta"] > 0:
                display_name = delta["full_name"] or key
                hidden_gems.append(
                    {
                        "full_name": display_name,
                        "url": delta["url"] or f"https://github.com/{display_name}",
                        "baseline_stars": delta["first_stars"],
                        "current_stars": delta["latest_stars"],
                        "stars_delta_7d": delta["stars_delta"],
                        "days_seen": delta["days_seen"],
                        "latest_release": delta["latest_release"],
                        "description": delta["description"],
                    }
                )

        hidden_gems.sort(key=lambda x: (x["stars_delta_7d"], x["days_seen"]), reverse=True)
        return top_week[:max_top], hidden_gems[:max_gems]

    @staticmethod
    def _calc_7d_baseline(date_map: dict[str, dict[str, Any]], week_start: str) -> dict[str, Any]:
        recent = sorted((d, v) for d, v in date_map.items() if d >= week_start)
        if not recent:
            return {
                "full_name": "",
                "first_stars": 0,
                "stars_delta": 0,
                "latest_stars": 0,
                "days_seen": 0,
                "latest_release": "",
                "url": "",
                "description": "",
            }
        first_stars = recent[0][1].get("stars", 0)
        last = recent[-1][1]
        last_stars = last.get("stars", 0)
        return {
            "full_name": last.get("full_name", ""),
            "first_stars": first_stars,
            "stars_delta": max(0, last_stars - first_stars),
            "latest_stars": last_stars,
            "days_seen": len(recent),
            "latest_release": last.get("latest_release", ""),
            "url": last.get("url", ""),
            "description": last.get("description", ""),
        }
