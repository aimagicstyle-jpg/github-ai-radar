"""Translates all new/changed Russian topics in ONE single batched LLM call and prunes removed ones."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from pydantic import BaseModel, Field

from src.llm.client import CascadeLLMClient
from src.storage import StorageBackend

logger = logging.getLogger(__name__)


class TopicEntry(BaseModel):
    queries: list[str] = Field(default_factory=list)
    stop_words: list[str] = Field(default_factory=list)


class BatchTopicTranslation(BaseModel):
    translations: dict[str, TopicEntry] = Field(default_factory=dict)


def load_active_topics(topics_path: Path) -> list[str]:
    if not topics_path.exists():
        return []
    topics: list[str] = []
    for raw_line in topics_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        topics.append(line)
    return topics


def sync_topics(
    topics_path: Path,
    storage: StorageBackend,
    llm: CascadeLLMClient,
    translator_prompt: str,
    dry_run: bool = False,
) -> tuple[dict[str, list[str]], dict[str, set[str]]]:
    active_topics = load_active_topics(topics_path)
    active_set = set(active_topics)
    cache = storage.get_topics_cache()
    changed = False

    for stale in [k for k in cache if k not in active_set]:
        del cache[stale]
        changed = True

    missing_topics: list[str] = []
    hashes: dict[str, str] = {}
    for topic in active_topics:
        h = hashlib.sha256(topic.encode("utf-8")).hexdigest()[:16]
        hashes[topic] = h
        entry = cache.get(topic)
        if not entry or entry.get("hash") != h:
            missing_topics.append(topic)

    # Translate ALL new/changed topics in 1 single LLM call (saves RPD/RPM quota!)
    if missing_topics:
        logger.info("Batch-translating %d new/updated topics in 1 LLM call", len(missing_topics))
        res = llm.call_json(
            system_prompt=translator_prompt,
            user_payload=json.dumps({"topics": missing_topics}, ensure_ascii=False),
            response_model=BatchTopicTranslation,
            stage="topic_translate_batch",
            tier="triage",
        )
        lower_res = {k.strip().lower(): v for k, v in res.translations.items()}
        for topic in missing_topics:
            entry_obj = res.translations.get(topic) or lower_res.get(topic.strip().lower())
            if entry_obj:
                cache[topic] = {
                    "hash": hashes[topic],
                    "queries": entry_obj.queries[:3],
                    "stop_words": entry_obj.stop_words[:5],
                }
                changed = True

    if changed and not dry_run:
        storage.save_topics_cache(cache)

    translated_map = {t: cache.get(t, {}).get("queries", []) for t in active_topics}
    stop_words_by_topic = {t: set(cache.get(t, {}).get("stop_words", [])) for t in active_topics}
    return translated_map, stop_words_by_topic
