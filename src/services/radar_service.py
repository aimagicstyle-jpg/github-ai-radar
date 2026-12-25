"""Main orchestrator for Crisp Single-Post Duet Daily (Telegra.ph + Desktop Web Hub + v3.2 Bonus Lanes) and Anti-Burnout Weekly Radar."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from src.collectors.github_graphql import enrich_candidates_metadata, fetch_details_batch
from src.collectors.github_search import collect_topic_candidates
from src.collectors.github_stars import extract_starred_taste_topics, fetch_user_starred_repos
from src.collectors.github_trending import fetch_trending
from src.collectors.hacker_news import fetch_show_hn_github
from src.collectors.isolated_lanes import collect_all_bonus_lanes
from src.config import Settings
from src.delivery.telegram_channel import TelegramChannelDelivery, esc
from src.delivery.telegraph_client import TelegraphPublisher
from src.delivery.web_hub import WebHubGenerator
from src.filters.anti_hype import (
    filter_candidates,
    is_predominantly_cjk,
    is_recently_shown,
    merge_candidates,
    select_balanced_for_triage,
)
from src.filters.bonus_selector import (
    PRIORITY_TARGET_ONEC_TAGS,
    build_bonus_beacons,
    load_v32_settings,
    select_bonus_items,
    should_show_bonus_section,
)
from src.filters.momentum import infer_reality_badge, rank_by_momentum
from src.filters.track_filters import (
    TrackFilterEngine,
    has_english_readme_signal,
    select_topics_for_weekday,
)
from src.llm.client import CascadeLLMClient
from src.models import (
    AnalyzedProject,
    BatchDigestResponse,
    CandidateDTO,
    DossierContent,
    RepoDetails,
    TriageResponse,
    TriageSelection,
    WeeklyBatchResponse,
    WeeklyProjectReview,
)
from src.services.topic_service import sync_topics
from src.services.watchlist_service import load_watchlist, pick_evergreen_and_releases
from src.storage import StorageBackend

logger = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))

ECOSYSTEM_BADGES = {
    "gemini": "✨ Gemini",
    "chatgpt": "🟢 ChatGPT",
    "kimi": "🌙 Kimi",
    "multi": "⚡ Gemini/GPT/Kimi",
}

TRACK_BADGES = {
    "polygraphy": "🖨 Полиграфия",
    "1c": "🏢 1С",
    "ru": "🇷🇺 Россия",
}


def today_msk() -> date:
    return datetime.now(MSK).date()


class RadarService:
    def __init__(
        self,
        settings: Settings,
        storage: StorageBackend,
        llm: CascadeLLMClient,
        delivery: TelegramChannelDelivery,
        telegraph: TelegraphPublisher | None = None,
        web_hub: WebHubGenerator | None = None,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.llm = llm
        self.delivery = delivery
        self.telegraph = telegraph or TelegraphPublisher(enabled=settings.enable_telegraph)
        self.web_hub = web_hub or WebHubGenerator(
            data_dir=settings.data_dir,
            docs_dir=settings.docs_dir,
            base_url=settings.web_hub_url,
        )

    def _resolve_active_topics(
        self, today: date, dry_run: bool
    ) -> tuple[dict[str, list[str]], dict[str, set[str]], str]:
        translated_map, stop_words = sync_topics(
            topics_path=self.settings.config_dir / "topics.txt",
            storage=self.storage,
            llm=self.llm,
            translator_prompt=self.settings.load_prompt("topic_translator.md"),
            dry_run=dry_run,
        )
        day_theme = ""
        rot_path = self.settings.config_dir / "topics_weekly_rotation.json"
        if rot_path.exists() and today.weekday() <= 5:
            try:
                rot = select_topics_for_weekday(rot_path, weekday_int=today.weekday())
                if rot.get("enabled") and rot.get("topics"):
                    day_theme = str(rot.get("label") or "Тема дня")
                    rot_queries = list(rot["topics"])
                    if len(rot_queries) <= 2:
                        translated_map[day_theme] = rot_queries
                    else:
                        # collect_topic_candidates uses queries[0..1] per key, so split into pairs
                        for idx in range(0, len(rot_queries), 2):
                            chunk = rot_queries[idx : idx + 2]
                            key = day_theme if idx == 0 else f"{day_theme} (#{idx // 2 + 1})"
                            translated_map[key] = chunk
            except Exception as exc:
                logger.warning("Weekly topic rotation check failed (%s); using topics.txt only", exc)
        return translated_map, stop_words, day_theme

    def run_daily(self, dry_run: bool = False, force: bool = False, run_date: date | None = None) -> int:
        today = run_date or today_msk()
        if not force and not dry_run and self.storage.is_digest_sent("daily", today):
            logger.info("Daily digest for %s already sent; skipping", today)
            return 0

        track_engine = TrackFilterEngine(config_dir=self.settings.config_dir)

        # 1. Batch-translate Russian topics + append weekday bonus category (Mon-Sat)
        translated_topics, stop_words_by_topic, day_theme = self._resolve_active_topics(today, dry_run=dry_run)

        # 1b. Sync user's GitHub Stars (shared Android <-> Windows 11 shelf & taste signal)
        starred_repos = (
            fetch_user_starred_repos(self.settings.github_username, github_token=self.settings.github_token)
            if self.settings.github_username
            else []
        )
        starred_topics = extract_starred_taste_topics(starred_repos)

        # 2. Multi-signal discovery: Show HN + GitHub Trending + Priority Gemini/ChatGPT/Kimi Search
        show_hn = fetch_show_hn_github()
        trending = fetch_trending("daily", github_token=self.settings.github_token)
        enriched_early = enrich_candidates_metadata(
            merge_candidates(show_hn + trending),
            github_token=self.settings.github_token,
        )
        topic_cands = collect_topic_candidates(
            translated_topics, github_token=self.settings.github_token
        )
        merged_raw = merge_candidates(enriched_early + topic_cands)

        # 3. Deterministic anti-hype + Claude-only/macOS-only/exchange/fake-star filter BEFORE snapshots
        history = self.storage.get_history()
        filtered = filter_candidates(
            merged_raw,
            history=history,
            today=today,
            dedup_days=self.settings.dedup_days,
            stop_words_by_topic=stop_words_by_topic,
            track_engine=track_engine,
        )

        if not dry_run and filtered:
            self.storage.record_snapshots(filtered, today)
            self.storage.prune_all(
                today=today,
                snapshot_days=self.settings.snapshot_retention_days,
                history_days=self.settings.history_retention_days,
                digests_days=self.settings.digests_retention_days,
            )

        # 4. Momentum pre-ranking (with Gemini/ChatGPT/Kimi, Windows & GitHub Stars taste boost) -> Triage LLM
        ranked = rank_by_momentum(filtered, today, starred_topics=starred_topics)
        balanced = select_balanced_for_triage(ranked)

        mainstream_sel: list[TriageSelection] = []
        personal_sel: list[TriageSelection] = []
        cand_by_key = {c.full_name.lower(): c for c in balanced}

        if balanced:
            triage_input = {
                "user_topics": list(translated_topics.keys()),
                "priority_ecosystems": ["Gemini", "ChatGPT / OpenAI", "Kimi / Moonshot AI"],
                "excluded": ["Claude-only", "macOS-only", "Trading/Crypto"],
                "candidates": [
                    {
                        "full_name": c.full_name,
                        "description": c.description[:220],
                        "language": c.language,
                        "stars": c.stars,
                        "stars_today": c.stars_today,
                        "stars_per_day": c.stars_per_day,
                        "momentum_score": c.momentum_score,
                        "ai_ecosystem": c.ai_ecosystem,
                        "trend_cluster": c.trend_cluster,
                        "hn_points": c.hn_points,
                        "created_at": c.created_at,
                        "latest_release": c.latest_release,
                        "topics": c.topics[:8],
                        "source": c.source,
                        "matched_topic": c.matched_topic,
                    }
                    for c in balanced
                ],
            }
            triage = self.llm.call_json(
                system_prompt=self.settings.load_prompt("triage.md"),
                user_payload=json.dumps(triage_input, ensure_ascii=False),
                response_model=TriageResponse,
                stage="triage",
                tier="triage",
            )
            seen_keys: set[str] = set()
            for s in triage.selected:
                key = s.full_name.lower()
                if s.score < self.settings.min_quality_score or key not in cand_by_key or key in seen_keys:
                    continue
                seen_keys.add(key)
                canon = s.model_copy(update={"full_name": cand_by_key[key].full_name})
                if canon.bucket == "mainstream" and len(mainstream_sel) < self.settings.max_mainstream:
                    mainstream_sel.append(canon)
                elif canon.bucket == "personal" and len(personal_sel) < self.settings.max_personal:
                    personal_sel.append(canon)

        # 5. Contour 2: Golden Fund & Watchlist (strictly deduplicated against Contour 1 & recent history!)
        recent_cutoff = (today - timedelta(days=min(14, self.settings.dedup_days))).isoformat()
        recent_history_keys = {
            k.lower() for k, meta in history.items() if meta.get("last_shown_at", "") >= recent_cutoff
        }
        contour1_keys = {s.full_name.lower() for s in (mainstream_sel + personal_sel)}
        exclude_for_watchlist = contour1_keys | recent_history_keys

        pending_wl_state: dict[str, dict] = {}
        wl_kwargs: dict[str, Any] = {
            "watchlist_path": self.settings.config_dir / "watchlist.txt",
            "storage": self.storage,
            "github_token": self.settings.github_token,
            "today": today,
            "rotation_days": self.settings.watchlist_rotation_days,
            "dry_run": dry_run,
            "exclude_keys": exclude_for_watchlist,
            "persist_state": False,
            "out_state": pending_wl_state,
        }
        try:
            evergreen_cands, evergreen_sel = pick_evergreen_and_releases(**wl_kwargs)
        except TypeError:
            # Compatibility fallback if a test mocks pick_evergreen_and_releases with v3.0 signature
            for extra_k in ("exclude_keys", "persist_state", "out_state"):
                wl_kwargs.pop(extra_k, None)
            evergreen_cands, evergreen_sel = pick_evergreen_and_releases(**wl_kwargs)
            evergreen_sel = [s for s in evergreen_sel if s.full_name.lower() not in contour1_keys]
            evergreen_cands = [c for c in evergreen_cands if c.full_name.lower() not in contour1_keys]

        for ec in evergreen_cands:
            cand_by_key[ec.full_name.lower()] = score_or_keep(ec, today)

        # 6. Contour 3: v3.2 Isolated Bonus Lanes (polygraphy -> 1c -> ru, on top of regular digest)
        regular_sel_so_far = mainstream_sel + personal_sel + evergreen_sel
        bonus_cands, bonus_sel, v32_cfg = self._collect_and_select_bonus(
            today=today,
            history=history,
            regular_sel=regular_sel_so_far,
            track_engine=track_engine,
        )
        for bc in bonus_cands:
            cand_by_key[bc.full_name.lower()] = bc

        final_sel = mainstream_sel + personal_sel + evergreen_sel + bonus_sel
        if not final_sel:
            logger.info("No repos selected for %s", today)
            return 0

        # 7. Chunked GraphQL fetch (README + Releases + Issues + License)
        selected_candidates = [cand_by_key[s.full_name.lower()] for s in final_sel]
        details_map = fetch_details_batch(selected_candidates, github_token=self.settings.github_token)

        # Refresh reality badges using enriched release info
        for det in details_map.values():
            det.candidate = det.candidate.model_copy(
                update={"reality_badge": infer_reality_badge(det.candidate)}
            )

        # Strictly enforce README quality & block CJK-only READMEs (bugfixed: never bypasses when all fail!)
        def _readme_ok(sel: TriageSelection) -> bool:
            det = details_map.get(sel.full_name.lower())
            if not det:
                return False
            if sel.bucket == "evergreen":
                return True
            text = det.readme_text.strip()
            min_len = 160 if sel.bucket == "bonus" else self.settings.min_readme_chars
            if len(text) < min_len:
                return False
            if det.candidate.ai_ecosystem == "kimi" and has_english_readme_signal(text):
                return True
            if is_predominantly_cjk(text[:1500], min_cjk=25):
                logger.info("Filtered CJK-only README repo: %s", sel.full_name)
                return False
            return True

        mainstream_sel = [s for s in mainstream_sel if _readme_ok(s)]
        personal_sel = [s for s in personal_sel if _readme_ok(s)]
        bonus_sel = [s for s in bonus_sel if _readme_ok(s)]
        final_sel = mainstream_sel + personal_sel + evergreen_sel + bonus_sel
        if not final_sel:
            logger.info("No repos passed README verification for %s", today)
            return 0

        # 8. Stage 2 LLM: chunked editorial batches + graceful fallback for bonus lane limits
        batch_prompt = self.settings.load_prompt("batch_digest.md")
        ms_batch, ms_err = self._safe_analyze_bucket("mainstream", mainstream_sel, details_map, batch_prompt)
        ps_batch, ps_err = self._safe_analyze_bucket("personal", personal_sel, details_map, batch_prompt)
        eg_batch, eg_err = self._safe_analyze_bucket("evergreen", evergreen_sel, details_map, batch_prompt)

        bn_batch, bn_err = self._analyze_bonus_bucket(
            bonus_sel=bonus_sel,
            details_map=details_map,
            base_prompt=batch_prompt,
            fallback_on_limit=bool(
                v32_cfg.get("bonus_policy", {}).get("fallback_to_compact_card_on_llm_limit", True)
            ),
        )

        if not (ms_batch.items or ps_batch.items or eg_batch.items or bn_batch.items):
            raise RuntimeError(f"All daily buckets failed: ms={ms_err}; ps={ps_err}; eg={eg_err}; bn={bn_err}")

        # 9. Publish Duet deep-dives (Telegra.ph + Desktop Web Hub) & deliver ONE crisp Telegram post
        sent, delivered_keys = self._deliver_daily_posts(
            today=today,
            mainstream_sel=mainstream_sel,
            personal_sel=personal_sel,
            evergreen_sel=evergreen_sel,
            bonus_sel=bonus_sel,
            ms_batch=ms_batch,
            ps_batch=ps_batch,
            eg_batch=eg_batch,
            bn_batch=bn_batch,
            details_map=details_map,
            v32_cfg=v32_cfg,
            dry_run=dry_run,
            bucket_warnings=[w for w in [ms_err, ps_err, eg_err, bn_err] if w],
            day_theme=day_theme,
            starred_repos=starred_repos,
        )

        if not dry_run and delivered_keys:
            delivered_sel = [s for s in final_sel if s.full_name.lower() in delivered_keys]
            enriched_cands = [details_map[s.full_name.lower()].candidate for s in delivered_sel]
            bucket_map = {s.full_name.lower(): s.bucket for s in delivered_sel}
            score_map = {s.full_name.lower(): s.score for s in delivered_sel}
            self.storage.record_shown(enriched_cands, today, bucket_map, score_map)
            if pending_wl_state and any(s.bucket == "evergreen" for s in delivered_sel):
                self.storage.save_watchlist_state(pending_wl_state)
            self.storage.mark_digest_sent("daily", today, [s.full_name for s in delivered_sel])

        return sent

    def _collect_and_select_bonus(
        self,
        today: date,
        history: dict[str, dict[str, Any]],
        regular_sel: list[TriageSelection],
        track_engine: TrackFilterEngine,
    ) -> tuple[list[CandidateDTO], list[TriageSelection], dict[str, Any]]:
        v32_path = self.settings.config_dir / "v32_settings.json"
        v32_cfg = load_v32_settings(v32_path) if v32_path.exists() else {}
        policy = v32_cfg.get("bonus_policy", {})
        max_bonus = int(policy.get("max_bonus_total", 5))
        min_score = float(policy.get("bonus_min_score", 7))
        priority_order = tuple(policy.get("priority_order", ("polygraphy", "1c", "ru")))

        if max_bonus <= 0 or not self.settings.github_token:
            return [], [], v32_cfg

        try:
            raw_items = collect_all_bonus_lanes(
                config_dir=self.settings.config_dir,
                token=self.settings.github_token,
                today=today,
            )
        except Exception as exc:
            logger.warning("Bonus lanes collection failed (%s); continuing without bonus block", exc)
            return [], [], v32_cfg

        # Optional 1c_watchlist.txt support
        onec_wl = load_watchlist(self.settings.config_dir / "1c_watchlist.txt")
        if onec_wl:
            stubs = [
                CandidateDTO(full_name=n, url=f"https://github.com/{n}", source="1c_watchlist", track="1c")
                for n in onec_wl
            ]
            for ec in enrich_candidates_metadata(stubs, github_token=self.settings.github_token):
                raw_items.append(
                    {
                        "full_name": ec.full_name,
                        "url": ec.url,
                        "description": ec.description,
                        "language": ec.language,
                        "license_spdx": ec.license_spdx,
                        "topics": ec.topics,
                        "stars": ec.stars,
                        "forks": ec.forks,
                        "open_issues": ec.open_issues,
                        "created_at": ec.created_at,
                        "pushed_at": ec.pushed_at,
                        "source": "1c_watchlist",
                        "track": "1c",
                    }
                )

        scored_pool: list[dict[str, Any]] = []
        dto_by_key: dict[str, CandidateDTO] = {}
        for item in raw_items:
            desc = (item.get("description") or "").strip()
            if len(desc) < 20:
                continue
            cand = CandidateDTO(
                full_name=item["full_name"],
                url=item["url"],
                description=desc,
                language=item.get("language") or "",
                license_spdx=item.get("license_spdx") or "",
                stars=int(item.get("stars", 0)),
                forks=int(item.get("forks", 0)),
                open_issues=int(item.get("open_issues", 0)),
                created_at=item.get("created_at") or "",
                pushed_at=item.get("pushed_at") or "",
                topics=list(item.get("topics") or []),
                source=item.get("source") or "bonus_lane",
                track=item.get("track") or "ru",
            )
            verdict = track_engine.evaluate(cand, track=cand.track)
            if not verdict.allowed:
                continue
            dup, _ = is_recently_shown(cand, history=history, today=today, dedup_days=self.settings.dedup_days)
            if dup:
                continue

            tags = tuple(verdict.onec_tags)
            score = 7.0
            if set(tags) & PRIORITY_TARGET_ONEC_TAGS:
                score += 1.1
            if "mcp" in tags or "ai" in tags:
                score += 0.6
            if cand.stars >= 25:
                score += 0.5
            if cand.forks >= 3:
                score += 0.3
            score = min(9.8, round(score, 1))

            cand = score_or_keep(cand.model_copy(update={"onec_tags": list(tags)}), today)
            dto_by_key[cand.full_name.lower()] = cand
            scored_pool.append(
                {
                    "full_name": cand.full_name,
                    "track": cand.track,
                    "score": score,
                    "stars": cand.stars,
                    "onec_tags": tags,
                }
            )

        # Optional AI triage on bonus pool to eliminate homonyms & generic web color pickers
        if scored_pool:
            try:
                bt_payload = {
                    "candidates": [
                        {
                            "full_name": p["full_name"],
                            "track": p["track"],
                            "onec_tags": list(p["onec_tags"]),
                            "stars": p["stars"],
                            "language": dto_by_key[p["full_name"].lower()].language,
                            "topics": dto_by_key[p["full_name"].lower()].topics[:6],
                            "description": dto_by_key[p["full_name"].lower()].description[:240],
                        }
                        for p in scored_pool[:24]
                    ]
                }
                bt_res = self.llm.call_json(
                    system_prompt=self.settings.load_prompt("bonus_triage.md"),
                    user_payload=json.dumps(bt_payload, ensure_ascii=False),
                    response_model=TriageResponse,
                    stage="bonus_triage",
                    tier="triage",
                )
                ai_scores = {
                    s.full_name.lower(): s.score
                    for s in bt_res.selected
                    if s.score >= min_score
                }
                scored_pool = [
                    {**p, "score": float(ai_scores[p["full_name"].lower()])}
                    for p in scored_pool
                    if p["full_name"].lower() in ai_scores
                ]
            except Exception as exc:
                logger.warning("Bonus LLM triage skipped (%s); falling back to strict target tags only", exc)
                scored_pool = [
                    p
                    for p in scored_pool
                    if (set(p["onec_tags"]) & PRIORITY_TARGET_ONEC_TAGS) or p["stars"] >= 40
                ]

        chosen = select_bonus_items(
            regular_items=regular_sel,
            bonus_candidates=scored_pool,
            max_bonus_total=max_bonus,
            min_score=min_score,
            priority_order=priority_order,
        )
        out_cands: list[CandidateDTO] = []
        out_sels: list[TriageSelection] = []
        for ch in chosen:
            key = ch["full_name"].lower()
            dto = dto_by_key[key]
            out_cands.append(dto)
            out_sels.append(
                TriageSelection(
                    full_name=dto.full_name,
                    bucket="bonus",
                    score=max(7, min(10, int(round(ch["score"])))),
                    maturity_label="Активный рост" if dto.stars >= 30 else "Новинка",
                    reason=f"Профильная находка ({ch['track']})",
                    track=ch["track"],
                    onec_tags=list(ch.get("onec_tags") or ()),
                )
            )
        return out_cands, out_sels, v32_cfg

    def _analyze_bonus_bucket(
        self,
        bonus_sel: list[TriageSelection],
        details_map: dict[str, RepoDetails],
        base_prompt: str,
        fallback_on_limit: bool = True,
    ) -> tuple[BatchDigestResponse, str]:
        if not bonus_sel:
            return BatchDigestResponse(), ""
        # Use clean JSON-schema base_prompt (already includes 1c & polygraphy field instructions)
        # without appending legacy plain-Markdown dossier_*.md templates that broke JSON output.
        res, err = self._safe_analyze_bucket("bonus", bonus_sel, details_map, base_prompt)
        if res.items or not fallback_on_limit:
            return res, err

        # Graceful compact-card fallback on free-tier LLM limit
        fallback_items: list[AnalyzedProject] = []
        for s in bonus_sel:
            det = details_map.get(s.full_name.lower())
            if not det:
                continue
            c = det.candidate
            fallback_items.append(
                AnalyzedProject(
                    full_name=c.full_name,
                    one_liner=c.description[:140],
                    tech_mechanism=f"Профильный инструмент ({TRACK_BADGES.get(s.track, s.track)}); подробности в README.",
                    essence=c.description[:160],
                    benefit="Отобран автоматическим фильтром бонусной полосы.",
                    entry_barrier="См. README",
                    windows_support="🪟 Проверьте README",
                    rf_access="🟢 Открытый код",
                    dossier=DossierContent(
                        under_the_hood=det.readme_text[:900] or c.description,
                        windows_quickstart="Откройте README репозитория на GitHub для инструкций по установке.",
                    ),
                )
            )
        return BatchDigestResponse(items=fallback_items), ""

    def run_weekly(self, dry_run: bool = False, force: bool = False, run_date: date | None = None) -> int:
        today = run_date or today_msk()
        if not force and not dry_run and self.storage.is_digest_sent("weekly", today):
            logger.info("Weekly digest for %s already sent; skipping", today)
            return 0

        track_engine = TrackFilterEngine(config_dir=self.settings.config_dir)
        top_week, hidden_gems = self.storage.get_weekly_candidates(
            today,
            max_top=self.settings.max_weekly_top,
            max_gems=self.settings.max_weekly_gems,
        )

        # Clean weekly pools through TrackFilterEngine (cuts exchange/Claude-only/macOS-only legacy entries)
        top_week = [x for x in top_week if track_engine.evaluate(x, track="global").allowed]
        hidden_gems = [x for x in hidden_gems if track_engine.evaluate(x, track="global").allowed]

        if len(hidden_gems) < self.settings.max_weekly_gems:
            existing_keys = {x["full_name"].lower() for x in (top_week + hidden_gems)}
            weekly_trending = fetch_trending("weekly", github_token=self.settings.github_token)
            for wt in weekly_trending:
                if wt.full_name.lower() in existing_keys or is_predominantly_cjk(wt.description):
                    continue
                if not track_engine.evaluate(wt, track="global").allowed:
                    continue
                hidden_gems.append(
                    {
                        "full_name": wt.full_name,
                        "url": wt.url,
                        "baseline_stars": max(0, wt.stars - wt.stars_today),
                        "current_stars": wt.stars,
                        "stars_delta_7d": wt.stars_today,
                        "days_seen": 1,
                        "latest_release": wt.latest_release,
                        "description": wt.description[:250],
                    }
                )
                existing_keys.add(wt.full_name.lower())
                if len(hidden_gems) >= self.settings.max_weekly_gems:
                    break

        if not top_week and not hidden_gems:
            logger.warning("Not enough data for weekly digest on %s", today)
            return 0

        all_stubs = [
            score_or_keep(
                CandidateDTO(
                    full_name=item["full_name"],
                    url=item["url"],
                    description=item.get("description", ""),
                    stars=item.get("current_stars", 0),
                ),
                today,
            )
            for item in (top_week + hidden_gems)
        ]
        details_map = fetch_details_batch(all_stubs, github_token=self.settings.github_token)

        for item in top_week + hidden_gems:
            det = details_map.get(item["full_name"].lower())
            if det and det.candidate.stars > 0:
                live_stars = det.candidate.stars
                baseline = item.get("baseline_stars") or live_stars
                item["current_stars"] = live_stars
                item["stars_delta_7d"] = max(item.get("stars_delta_7d", 0), live_stars - baseline)

        weekly_prompt = self.settings.load_prompt("weekly_digest.md")
        top_intro, takeaways, top_reviews = self._analyze_weekly_section("top_week", top_week, details_map, weekly_prompt)
        _, _, gem_reviews = self._analyze_weekly_section("hidden_gems", hidden_gems, details_map, weekly_prompt)

        if not top_reviews and not gem_reviews:
            raise RuntimeError("Weekly digest failed: both sections returned empty")

        sent = self._deliver_weekly_posts(
            today=today,
            week_intro=top_intro,
            takeaways=takeaways,
            top_reviews=top_reviews,
            gem_reviews=gem_reviews,
            details_map=details_map,
            top_week_meta=top_week,
            gems_meta=hidden_gems,
            dry_run=dry_run,
        )

        if not dry_run:
            item_names = [x.full_name for x in (top_reviews + gem_reviews)]
            self.storage.mark_digest_sent("weekly", today, item_names)
        return sent

    def _safe_analyze_bucket(
        self,
        bucket_name: str,
        selections: list[TriageSelection],
        details_map: dict[str, RepoDetails],
        prompt: str,
    ) -> tuple[BatchDigestResponse, str]:
        if not selections:
            return BatchDigestResponse(), ""
        try:
            all_items: list[AnalyzedProject] = []
            highlights: list[str] = []
            battles: list[str] = []
            chunk_size = max(1, self.settings.llm_batch_size)
            for start in range(0, len(selections), chunk_size):
                sub = selections[start : start + chunk_size]
                payload = []
                for s in sub:
                    det = details_map[s.full_name.lower()]
                    payload.append(
                        {
                            "full_name": s.full_name,
                            "url": det.candidate.url,
                            "track": s.track or det.candidate.track,
                            "onec_tags": s.onec_tags or det.candidate.onec_tags,
                            "ai_ecosystem": det.candidate.ai_ecosystem,
                            "trend_cluster": det.candidate.trend_cluster,
                            "stars": det.candidate.stars,
                            "stars_today": det.candidate.stars_today,
                            "language": det.candidate.language,
                            "license": det.candidate.license_spdx,
                            "maturity_label": s.maturity_label,
                            "readme": det.readme_text,
                            "releases": [r.model_dump() for r in det.releases[:5]],
                            "issues": [i.model_dump() for i in det.issues[:8]],
                        }
                    )
                res = self.llm.call_json(
                    system_prompt=prompt,
                    user_payload=json.dumps({"bucket": bucket_name, "projects": payload}, ensure_ascii=False),
                    response_model=BatchDigestResponse,
                    stage=f"batch_{bucket_name}_{start // chunk_size + 1}",
                    tier="editorial",
                )
                if res.highlights_30s.strip():
                    highlights.append(res.highlights_30s.strip())
                if res.trend_battle.strip():
                    battles.append(res.trend_battle.strip())
                all_items.extend(res.items)
            return (
                BatchDigestResponse(
                    highlights_30s=" ".join(highlights[:1]),
                    trend_battle=" ".join(battles[:1]),
                    items=all_items,
                ),
                "",
            )
        except Exception as exc:
            logger.error("Bucket '%s' failed during LLM analysis: %s", bucket_name, exc)
            labels = {
                "mainstream": "Прорывы дня",
                "personal": "Под ваши задачи",
                "evergreen": "Золотой фонд",
                "bonus": "Бонусные полосы",
            }
            return BatchDigestResponse(), f"Блок «{labels.get(bucket_name, bucket_name)}» пропущен из-за лимита ИИ."

    def _analyze_weekly_section(
        self,
        section: str,
        items: list[dict],
        details_map: dict[str, RepoDetails],
        prompt: str,
    ) -> tuple[str, list[str], list[WeeklyProjectReview]]:
        if not items:
            return "", [], []
        intros: list[str] = []
        takeaways: list[str] = []
        reviews: list[WeeklyProjectReview] = []
        chunk_size = 5
        for start in range(0, len(items), chunk_size):
            sub = items[start : start + chunk_size]
            packed = []
            for it in sub:
                det = details_map.get(it["full_name"].lower())
                packed.append(
                    {
                        **it,
                        "live_stars": it["current_stars"],
                        "readme_excerpt": det.readme_text[:1500] if det else "",
                        "latest_releases": [r.model_dump() for r in (det.releases[:3] if det else [])],
                        "top_issues": [i.title for i in (det.issues[:5] if det else [])],
                    }
                )
            try:
                res = self.llm.call_json(
                    system_prompt=prompt,
                    user_payload=json.dumps({"section": section, "projects": packed}, ensure_ascii=False),
                    response_model=WeeklyBatchResponse,
                    stage=f"weekly_{section}_{start // chunk_size + 1}",
                    tier="editorial",
                )
                if res.section_intro.strip():
                    intros.append(res.section_intro.strip())
                for tw in res.top_takeaways:
                    if tw.strip() and len(takeaways) < 3:
                        takeaways.append(tw.strip())
                reviews.extend(res.items)
            except Exception as exc:
                logger.error("Weekly chunk %s[%d:] failed: %s", section, start, exc)
        return " ".join(intros[:1]), takeaways, reviews

    def _deliver_daily_posts(
        self,
        today: date,
        mainstream_sel: list[TriageSelection],
        personal_sel: list[TriageSelection],
        evergreen_sel: list[TriageSelection],
        bonus_sel: list[TriageSelection],
        ms_batch: BatchDigestResponse,
        ps_batch: BatchDigestResponse,
        eg_batch: BatchDigestResponse,
        bn_batch: BatchDigestResponse,
        details_map: dict[str, RepoDetails],
        v32_cfg: dict[str, Any],
        dry_run: bool,
        bucket_warnings: list[str],
        day_theme: str = "",
        starred_repos: list[dict[str, Any]] | None = None,
    ) -> tuple[int, set[str]]:
        date_label = today.strftime("%d.%m.%Y")
        ms_by_key = {it.full_name.lower(): it for it in ms_batch.items}
        ps_by_key = {it.full_name.lower(): it for it in ps_batch.items}
        eg_by_key = {it.full_name.lower(): it for it in eg_batch.items}
        bn_by_key = {it.full_name.lower(): it for it in bn_batch.items}

        ms_pairs = [(s, ms_by_key[s.full_name.lower()]) for s in mainstream_sel if s.full_name.lower() in ms_by_key]
        ps_pairs = [(s, ps_by_key[s.full_name.lower()]) for s in personal_sel if s.full_name.lower() in ps_by_key]
        eg_pairs = [(s, eg_by_key[s.full_name.lower()]) for s in evergreen_sel if s.full_name.lower() in eg_by_key]
        bn_pairs = [(s, bn_by_key[s.full_name.lower()]) for s in bonus_sel if s.full_name.lower() in bn_by_key]

        all_pairs = ms_pairs + ps_pairs + eg_pairs + bn_pairs
        delivered_keys = {s.full_name.lower() for s, _ in all_pairs}
        if not all_pairs:
            return 0, set()

        # 1. Publish deep-dives for every card (Telegra.ph + Web Hub anchor)
        links_by_key: dict[str, tuple[str, str]] = {}
        hub_entries: list[tuple[TriageSelection, AnalyzedProject, RepoDetails, str]] = []
        for sel, item in all_pairs:
            key = sel.full_name.lower()
            det = details_map[key]
            web_link = self.web_hub.project_link(det.candidate.full_name)
            tg_link = self.telegraph.publish_project(
                sel=sel,
                item=item,
                det=det,
                date_label=date_label,
                web_hub_link=web_link,
                dry_run=dry_run,
            )
            links_by_key[key] = (tg_link, web_link)
            hub_entries.append((sel, item, det, tg_link))

        self.web_hub.upsert_daily_items(
            today=today,
            entries=hub_entries,
            starred_repos=starred_repos,
            dry_run=dry_run,
        )

        # 2. Compose ONE crisp, metro-friendly Telegram post
        lines: list[str] = [f"☀️ <b>GitHub AI Radar · {date_label}</b>"]

        # "If you read only ONE thing today" spotlight
        primary_pool = ms_pairs + ps_pairs
        if primary_pool:
            top_sel, top_item = max(
                primary_pool,
                key=lambda pair: (pair[0].score, details_map[pair[0].full_name.lower()].candidate.momentum_score),
            )
            top_key = top_sel.full_name.lower()
            top_tg, top_web = links_by_key[top_key]
            top_link = top_tg or top_web or details_map[top_key].candidate.url
            top_hook = (top_item.one_liner or top_item.essence).strip()
            lines.append(
                f'🎯 <b>Если читать сегодня одно:</b> <a href="{esc(top_link)}">{esc(top_sel.full_name)}</a> '
                f"({top_sel.score}/10) — {esc(top_hook)}"
            )

        summary_parts = [h for h in [ms_batch.highlights_30s.strip(), ps_batch.highlights_30s.strip()] if h]
        if v32_cfg.get("bonus_policy", {}).get("add_beacons_to_30s_summary", True) and bn_pairs:
            beacons = build_bonus_beacons([s for s, _ in bn_pairs])
            if beacons:
                summary_parts.append(" · ".join(beacons[:2]))
        if summary_parts:
            lines.append(f"⚡ <b>За 15 сек:</b> {esc(' '.join(summary_parts[:2]))}")

        trend_notes = [b for b in [ms_batch.trend_battle.strip(), ps_batch.trend_battle.strip()] if b]
        if trend_notes:
            lines.append(f"⚔️ <b>Сравнение тренда:</b> {esc(trend_notes[0])}")

        idx = 1
        if ms_pairs:
            lines.append("🚀 <b>Прорывы (Gemini · ChatGPT · Kimi · Топ)</b>")
            for sel, item in ms_pairs:
                key = sel.full_name.lower()
                tg_url, web_url = links_by_key[key]
                lines.append(self._format_card(idx, sel, item, details_map[key], tg_url, web_url))
                idx += 1

        if ps_pairs:
            theme_note = f" + {day_theme.split('—', 1)[-1].strip()}" if "—" in day_theme else ""
            lines.append(f"🎯 <b>Под ваши задачи{esc(theme_note)}</b>")
            for sel, item in ps_pairs:
                key = sel.full_name.lower()
                tg_url, web_url = links_by_key[key]
                lines.append(self._format_card(idx, sel, item, details_map[key], tg_url, web_url))
                idx += 1

        if eg_pairs:
            lines.append("🏆 <b>Золотой фонд (коротко)</b>")
            for sel, item in eg_pairs:
                key = sel.full_name.lower()
                tg_url, web_url = links_by_key[key]
                lines.append(self._format_compact_card(idx, sel, item, details_map[key], tg_url, web_url))
                idx += 1

        if should_show_bonus_section(bn_pairs):
            lines.append("🧩 <b>Бонус: Полиграфия · 1С · РФ</b>")
            for sel, item in bn_pairs:
                key = sel.full_name.lower()
                tg_url, web_url = links_by_key[key]
                lines.append(self._format_compact_card(idx, sel, item, details_map[key], tg_url, web_url))
                idx += 1

        if bucket_warnings:
            lines.append("⚠️ <i>" + " ".join(esc(w) for w in bucket_warnings) + "</i>")

        reply_markup = None
        if self.web_hub.base_url:
            reply_markup = {
                "inline_keyboard": [
                    [
                        {"text": "💻 Веб-хаб и Архив", "url": f"{self.web_hub.base_url}/"},
                        {"text": "⭐ Мои звёзды", "url": f"{self.web_hub.base_url}/#stars"},
                    ]
                ]
            }

        ids = self.delivery.send_post(
            "\n\n".join(lines),
            silent=False,
            dry_run=dry_run,
            reply_markup=reply_markup,
        )
        return len(ids), delivered_keys

    @staticmethod
    def _clean_badges_text(text: str) -> str:
        return (text or "").replace("🪟", "").replace("↗", "").strip()

    @classmethod
    def _format_card(
        cls,
        idx: int,
        sel: TriageSelection,
        item: AnalyzedProject,
        det: RepoDetails,
        telegraph_url: str = "",
        web_hub_url: str = "",
    ) -> str:
        c = det.candidate
        hook = cls._clean_badges_text(item.one_liner or item.essence or c.description)
        tech = cls._clean_badges_text(item.tech_mechanism or item.benefit or item.essence)
        verdict = item.verdict_tag or ("Попробовать" if sel.score >= 9 else "В копилку")

        meta_parts: list[str] = [f"{verdict} ({sel.score}/10)"]
        if c.stars_today:
            meta_parts.append(f"+{c.stars_today} ⭐/сут ({c.stars:,} ⭐)".replace(",", " "))
        else:
            meta_parts.append(f"⭐ {c.stars:,}".replace(",", " "))

        if c.ai_ecosystem in ECOSYSTEM_BADGES:
            meta_parts.append(ECOSYSTEM_BADGES[c.ai_ecosystem])

        win_str = cls._clean_badges_text(item.windows_support)
        if win_str:
            meta_parts.append(win_str)
        if item.pc_requirements:
            meta_parts.append(cls._clean_badges_text(item.pc_requirements))
        if item.rf_access:
            meta_parts.append(cls._clean_badges_text(item.rf_access))

        action_links: list[str] = []
        if telegraph_url:
            action_links.append(f'<a href="{esc(telegraph_url)}">📱 Кратко (1 мин)</a>')
        if web_hub_url:
            action_links.append(f'<a href="{esc(web_hub_url)}">💻 Подробно</a>')
        action_links.append(f'<a href="{esc(c.url)}">GitHub</a>')

        line1 = f'<b>{idx}. <a href="{esc(c.url)}">{esc(c.full_name)}</a></b> — {esc(hook)}'
        line2 = " · ".join(meta_parts)
        line3 = f"⚙️ {esc(tech)}"
        if item.main_con:
            line3 += f"\n👎 <i>Минус: {esc(cls._clean_badges_text(item.main_con))}</i>"
        line4 = " · ".join(action_links)
        return f"{line1}\n<i>{line2}</i>\n{line3}\n{line4}"

    @classmethod
    def _format_compact_card(
        cls,
        idx: int,
        sel: TriageSelection,
        item: AnalyzedProject,
        det: RepoDetails,
        telegraph_url: str = "",
        web_hub_url: str = "",
    ) -> str:
        c = det.candidate
        hook = cls._clean_badges_text(item.one_liner or item.essence or c.description)
        badge = TRACK_BADGES.get(sel.track, "🏆 База дня") if sel.bucket == "bonus" else (
            f"🚀 {c.latest_release}" if sel.maturity_label == "Крупное обновление" and c.latest_release else "🏆 База дня"
        )
        action_links: list[str] = []
        if telegraph_url:
            action_links.append(f'<a href="{esc(telegraph_url)}">📱 Кратко</a>')
        if web_hub_url:
            action_links.append(f'<a href="{esc(web_hub_url)}">💻 Подробно</a>')
        action_links.append(f'<a href="{esc(c.url)}">GitHub</a>')
        return (
            f'<b>{idx}. <a href="{esc(c.url)}">{esc(c.full_name)}</a></b> — {esc(hook)} '
            f'<i>(⭐ {c.stars:,} · {esc(badge)})</i>\n'.replace(",", " ")
            + " · ".join(action_links)
        )

    def _deliver_weekly_posts(
        self,
        today: date,
        week_intro: str,
        takeaways: list[str],
        top_reviews: list[WeeklyProjectReview],
        gem_reviews: list[WeeklyProjectReview],
        details_map: dict[str, RepoDetails],
        top_week_meta: list[dict],
        gems_meta: list[dict],
        dry_run: bool,
    ) -> int:
        """Anti-burnout Sunday delivery: publishes full digest to Duet and sends a calm 5-line opt-in teaser card."""
        date_label = today.strftime("%d.%m.%Y")
        meta_by_key = {m["full_name"].lower(): m for m in (top_week_meta + gems_meta)}

        web_link = self.web_hub.weekly_link(today)
        telegraph_url = self.telegraph.publish_weekly(
            date_label=date_label,
            week_intro=week_intro,
            top_reviews=top_reviews,
            gem_reviews=gem_reviews,
            meta_by_key=meta_by_key,
            details_map=details_map,
            web_hub_link=web_link,
            dry_run=dry_run,
        )
        self.web_hub.upsert_weekly_digest(
            today=today,
            week_intro=week_intro,
            top_reviews=top_reviews,
            gem_reviews=gem_reviews,
            meta_by_key=meta_by_key,
            details_map=details_map,
            telegraph_url=telegraph_url,
            dry_run=dry_run,
        )

        # Build calm 5-line Sunday invitation card ("Want to read Top-10? Tap Yes; busy? Just scroll past")
        lines = [
            f"☕ <b>Воскресный радар · Итоги недели ({date_label})</b>",
            f"Собрал <b>Топ-{len(top_reviews)} выживших хитов недели</b>"
            + (f" и <b>{len(gem_reviews)} тихих находок</b>" if gem_reviews else "")
            + " — проверил реальный прирост звёзд за 7 дней и отсеял однодневный хайп.",
        ]

        bullets = takeaways[:3] or [
            f"{r.full_name} — {r.essence}" for r in top_reviews[:2]
        ]
        if bullets:
            lines.append("\n".join(f"• {esc(b)}" for b in bullets))

        buttons_row: list[dict[str, str]] = []
        if web_link:
            buttons_row.append({"text": "🖥 Да, открыть Топ-10 на ПК", "url": web_link})
        if telegraph_url:
            buttons_row.append({"text": "⚡ Пролистать с телефона", "url": telegraph_url})

        if buttons_row:
            lines.append(
                "<i>Была тяжёлая неделя и нет сил — просто пролистните, лента останется чистой 👌\n"
                "Хотите посмотреть лучшие технологии недели — нажмите кнопку ниже:</i>"
            )
            reply_markup = {"inline_keyboard": [buttons_row]}
        else:
            # Offline fallback if both Telegraph and Web Hub URL are disabled
            for idx, r in enumerate(top_reviews[:10], start=1):
                m = meta_by_key.get(r.full_name.lower(), {})
                lines.append(
                    f'<b>{idx}. <a href="https://github.com/{esc(r.full_name)}">{esc(r.full_name)}</a></b> '
                    f"(⭐ {m.get('current_stars', 0)}, +{m.get('stars_delta_7d', 0)}/7д) — {esc(r.essence)}"
                )
            reply_markup = None

        ids = self.delivery.send_post(
            "\n\n".join(lines),
            silent=False,
            dry_run=dry_run,
            reply_markup=reply_markup,
        )
        return len(ids)


def score_or_keep(cand: CandidateDTO, today: date) -> CandidateDTO:
    if cand.momentum_score > 0 and cand.reality_badge:
        return cand
    ranked = rank_by_momentum([cand], today)
    return ranked[0] if ranked else cand
