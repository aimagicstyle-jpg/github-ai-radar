"""Main orchestrator for Dual-Contour Daily (Momentum + Golden Fund) and Weekly Radar (v3.0)."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone

from src.collectors.github_graphql import enrich_candidates_metadata, fetch_details_batch
from src.collectors.github_search import collect_topic_candidates
from src.collectors.github_trending import fetch_trending
from src.collectors.hacker_news import fetch_show_hn_github
from src.config import Settings
from src.delivery.telegram_channel import (
    TelegramChannelDelivery,
    build_channel_post_url,
    esc,
)
from src.filters.anti_hype import (
    filter_candidates,
    is_predominantly_cjk,
    merge_candidates,
    select_balanced_for_triage,
)
from src.filters.momentum import rank_by_momentum
from src.llm.client import CascadeLLMClient
from src.models import (
    AnalyzedProject,
    BatchDigestResponse,
    CandidateDTO,
    RepoDetails,
    TriageResponse,
    TriageSelection,
    WeeklyBatchResponse,
    WeeklyProjectReview,
)
from src.services.topic_service import sync_topics
from src.services.watchlist_service import pick_evergreen_and_releases
from src.storage import StorageBackend

logger = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))

MATURITY_ICONS = {
    "Новинка": "🆕",
    "Активный рост": "📈",
    "Крупное обновление": "🚀",
    "Золотой фонд": "🏆",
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
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.llm = llm
        self.delivery = delivery

    def run_daily(self, dry_run: bool = False, force: bool = False, run_date: date | None = None) -> int:
        today = run_date or today_msk()
        if not force and not dry_run and self.storage.is_digest_sent("daily", today):
            logger.info("Daily digest for %s already sent; skipping", today)
            return 0

        # 1. Batch-translate all new Russian topics in 1 LLM call
        translated_topics, stop_words_by_topic = sync_topics(
            topics_path=self.settings.config_dir / "topics.txt",
            storage=self.storage,
            llm=self.llm,
            translator_prompt=self.settings.load_prompt("topic_translator.md"),
            dry_run=dry_run,
        )

        # 2. Multi-signal discovery: Show HN + GitHub Trending + Two-Window Search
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

        # 3. Filter BEFORE recording snapshots (keeps snapshots.json & Sunday hidden gems 100% clean!)
        history = self.storage.get_history()
        filtered = filter_candidates(
            merged_raw,
            history=history,
            today=today,
            dedup_days=self.settings.dedup_days,
            stop_words_by_topic=stop_words_by_topic,
        )

        if not dry_run and filtered:
            self.storage.record_snapshots(filtered, today)
            self.storage.prune_all(
                today=today,
                snapshot_days=self.settings.snapshot_retention_days,
                history_days=self.settings.history_retention_days,
                digests_days=self.settings.digests_retention_days,
            )

        # 4. Quantitative Momentum pre-ranking -> balanced quota -> Triage LLM (triage tier)
        ranked = rank_by_momentum(filtered, today)
        balanced = select_balanced_for_triage(ranked)

        mainstream_sel: list[TriageSelection] = []
        personal_sel: list[TriageSelection] = []
        cand_by_key = {c.full_name.lower(): c for c in balanced}

        if balanced:
            triage_input = {
                "user_topics": list(translated_topics.keys()),
                "candidates": [
                    {
                        "full_name": c.full_name,
                        "description": c.description[:220],
                        "language": c.language,
                        "stars": c.stars,
                        "stars_today": c.stars_today,
                        "stars_per_day": c.stars_per_day,
                        "momentum_score": c.momentum_score,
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

        # 5. Contour 2: Golden Fund ('База дня' + Watchlist fresh releases)
        evergreen_cands, evergreen_sel = pick_evergreen_and_releases(
            watchlist_path=self.settings.config_dir / "watchlist.txt",
            storage=self.storage,
            github_token=self.settings.github_token,
            today=today,
            rotation_days=self.settings.watchlist_rotation_days,
            dry_run=dry_run,
        )
        for ec in evergreen_cands:
            cand_by_key[ec.full_name.lower()] = ec

        final_sel = mainstream_sel + personal_sel + evergreen_sel
        if not final_sel:
            logger.info("No repos selected for %s", today)
            return 0

        # 6. Chunked GraphQL fetch (README + Releases + Issues + License)
        selected_candidates = [cand_by_key[s.full_name.lower()] for s in final_sel]
        details_map = fetch_details_batch(selected_candidates, github_token=self.settings.github_token)

        # Enforce README >= 300 chars AND reject Chinese-only READMEs (for non-watchlist repos)
        def _readme_ok(sel: TriageSelection) -> bool:
            det = details_map.get(sel.full_name.lower())
            if not det:
                return False
            if sel.bucket == "evergreen":
                return True
            if len(det.readme_text.strip()) < self.settings.min_readme_chars:
                return False
            if is_predominantly_cjk(det.readme_text[:1500], min_cjk=25):
                logger.info("Filtered CJK-only README repo: %s", sel.full_name)
                return False
            return True

        ms_valid = [s for s in mainstream_sel if _readme_ok(s)]
        ps_valid = [s for s in personal_sel if _readme_ok(s)]
        if ms_valid or ps_valid:
            mainstream_sel, personal_sel = ms_valid, ps_valid
        final_sel = mainstream_sel + personal_sel + evergreen_sel

        # 7. Stage 2 LLM: chunked editorial batches with graceful degradation
        batch_prompt = self.settings.load_prompt("batch_digest.md")
        ms_batch, ms_err = self._safe_analyze_bucket("mainstream", mainstream_sel, details_map, batch_prompt)
        ps_batch, ps_err = self._safe_analyze_bucket("personal", personal_sel, details_map, batch_prompt)
        eg_batch, eg_err = self._safe_analyze_bucket("evergreen", evergreen_sel, details_map, batch_prompt)

        if not (ms_batch.items or ps_batch.items or eg_batch.items):
            raise RuntimeError(f"All daily buckets failed: ms={ms_err}; ps={ps_err}; eg={eg_err}")

        # 8. Deliver to private Telegram channel
        sent, delivered_keys = self._deliver_daily_posts(
            today=today,
            mainstream_sel=mainstream_sel,
            personal_sel=personal_sel,
            evergreen_sel=evergreen_sel,
            ms_batch=ms_batch,
            ps_batch=ps_batch,
            eg_batch=eg_batch,
            details_map=details_map,
            dry_run=dry_run,
            bucket_warnings=[w for w in [ms_err, ps_err, eg_err] if w],
        )

        if not dry_run and delivered_keys:
            delivered_sel = [s for s in final_sel if s.full_name.lower() in delivered_keys]
            enriched_cands = [details_map[s.full_name.lower()].candidate for s in delivered_sel]
            bucket_map = {s.full_name.lower(): s.bucket for s in delivered_sel}
            score_map = {s.full_name.lower(): s.score for s in delivered_sel}
            self.storage.record_shown(enriched_cands, today, bucket_map, score_map)
            self.storage.mark_digest_sent("daily", today, [s.full_name for s in delivered_sel])

        return sent

    def run_weekly(self, dry_run: bool = False, force: bool = False, run_date: date | None = None) -> int:
        today = run_date or today_msk()
        if not force and not dry_run and self.storage.is_digest_sent("weekly", today):
            logger.info("Weekly digest for %s already sent; skipping", today)
            return 0

        top_week, hidden_gems = self.storage.get_weekly_candidates(
            today,
            max_top=self.settings.max_weekly_top,
            max_gems=self.settings.max_weekly_gems,
        )

        if len(hidden_gems) < self.settings.max_weekly_gems:
            existing_keys = {x["full_name"].lower() for x in (top_week + hidden_gems)}
            weekly_trending = fetch_trending("weekly", github_token=self.settings.github_token)
            for wt in weekly_trending:
                if wt.full_name.lower() in existing_keys or is_predominantly_cjk(wt.description):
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
            CandidateDTO(full_name=item["full_name"], url=item["url"], stars=item.get("current_stars", 0))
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
        top_intro, top_reviews = self._analyze_weekly_section("top_week", top_week, details_map, weekly_prompt)
        _, gem_reviews = self._analyze_weekly_section("hidden_gems", hidden_gems, details_map, weekly_prompt)

        if not top_reviews and not gem_reviews:
            raise RuntimeError("Weekly digest failed: both sections returned empty")

        sent = self._deliver_weekly_posts(
            today=today,
            week_intro=top_intro,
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
                all_items.extend(res.items)
            return BatchDigestResponse(highlights_30s=" ".join(highlights[:1]), items=all_items), ""
        except Exception as exc:
            logger.error("Bucket '%s' failed during LLM analysis: %s", bucket_name, exc)
            labels = {
                "mainstream": "Радар прорывов",
                "personal": "Под ваши задачи",
                "evergreen": "Золотой фонд",
            }
            return BatchDigestResponse(), f"Блок «{labels.get(bucket_name, bucket_name)}» сегодня не удалось собрать из-за сбоя ИИ."

    def _analyze_weekly_section(
        self,
        section: str,
        items: list[dict],
        details_map: dict[str, RepoDetails],
        prompt: str,
    ) -> tuple[str, list[WeeklyProjectReview]]:
        if not items:
            return "", []
        intros: list[str] = []
        reviews: list[WeeklyProjectReview] = []
        chunk_size = 4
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
                reviews.extend(res.items)
            except Exception as exc:
                logger.error("Weekly chunk %s[%d:] failed: %s", section, start, exc)
        return " ".join(intros[:1]), reviews

    def _deliver_daily_posts(
        self,
        today: date,
        mainstream_sel: list[TriageSelection],
        personal_sel: list[TriageSelection],
        evergreen_sel: list[TriageSelection],
        ms_batch: BatchDigestResponse,
        ps_batch: BatchDigestResponse,
        eg_batch: BatchDigestResponse,
        details_map: dict[str, RepoDetails],
        dry_run: bool,
        bucket_warnings: list[str],
    ) -> tuple[int, set[str]]:
        date_label = today.strftime("%d.%m.%Y")
        ms_by_key = {it.full_name.lower(): it for it in ms_batch.items}
        ps_by_key = {it.full_name.lower(): it for it in ps_batch.items}
        eg_by_key = {it.full_name.lower(): it for it in eg_batch.items}

        ms_pairs = [(s, ms_by_key[s.full_name.lower()]) for s in mainstream_sel if s.full_name.lower() in ms_by_key]
        ps_pairs = [(s, ps_by_key[s.full_name.lower()]) for s in personal_sel if s.full_name.lower() in ps_by_key]
        eg_pairs = [(s, eg_by_key[s.full_name.lower()]) for s in evergreen_sel if s.full_name.lower() in eg_by_key]

        delivered_keys = {s.full_name.lower() for s, _ in (ms_pairs + ps_pairs + eg_pairs)}
        total_sent = 0

        # 1. Silent dossiers first (Personal+Evergreen, then Mainstream)
        ps_dossier_ids: list[int] = []
        if ps_pairs or eg_pairs:
            d_lines = [f"📋 <b>Разборы: Ваши задачи и Золотой фонд · {date_label}</b>"]
            start_idx = len(ms_pairs) + 1
            for idx, (sel, item) in enumerate(ps_pairs + eg_pairs, start=start_idx):
                d_lines.append(self._format_dossier(idx, sel, item, details_map[sel.full_name.lower()]))
            ps_dossier_ids = self.delivery.send_post("\n\n".join(d_lines), silent=True, dry_run=dry_run)
            total_sent += len(ps_dossier_ids)

        ms_dossier_ids: list[int] = []
        if ms_pairs:
            d_lines = [f"📋 <b>Разборы: Радар прорывов · {date_label}</b>"]
            for idx, (sel, item) in enumerate(ms_pairs, start=1):
                d_lines.append(self._format_dossier(idx, sel, item, details_map[sel.full_name.lower()]))
            ms_dossier_ids = self.delivery.send_post("\n\n".join(d_lines), silent=True, dry_run=dry_run)
            total_sent += len(ms_dossier_ids)

        # 2. Block 2: Personal + Golden Fund summary (silent if Block 1 exists)
        ps_summary_id: int | None = None
        if ps_pairs or eg_pairs:
            lines = [f"🎯 <b>Блок 2. Под ваши задачи и Золотой фонд · {date_label}</b>"]
            idx = len(ms_pairs) + 1
            for sel, item in ps_pairs:
                lines.append(self._format_card(idx, sel, item, details_map[sel.full_name.lower()]))
                idx += 1
            if eg_pairs:
                lines.append("🏆 <b>Золотой фонд (проверенные лидеры / свежие релизы):</b>")
                for sel, item in eg_pairs:
                    lines.append(self._format_card(idx, sel, item, details_map[sel.full_name.lower()]))
                    idx += 1
            link_parts = self._format_chunk_links("Разборы Блока 2", ps_dossier_ids)
            if link_parts:
                lines.append("🔎 " + link_parts)
            if not ms_pairs and bucket_warnings:
                lines.append("⚠️ " + " ".join(esc(w) for w in bucket_warnings))
            ids = self.delivery.send_post(
                "\n\n".join(lines),
                silent=bool(ms_pairs),
                dry_run=dry_run,
            )
            total_sent += len(ids)
            ps_summary_id = ids[0] if ids else None

        # 3. Block 1 (LAST & WITH notification): opens right at the bottom of the Telegram channel!
        if ms_pairs:
            lines = [f"☀️ <b>GitHub AI Radar · {date_label}</b>"]
            highlights = " ".join(
                h for h in [ms_batch.highlights_30s.strip(), ps_batch.highlights_30s.strip()] if h
            )
            if highlights:
                lines.append(f"⚡ <b>Главное за 30 секунд:</b> {esc(highlights)}")
            lines.append("🚀 <b>Блок 1. Радар прорывов (Trending + Show HN)</b>")
            for idx, (sel, item) in enumerate(ms_pairs, start=1):
                lines.append(self._format_card(idx, sel, item, details_map[sel.full_name.lower()]))

            nav = []
            ms_links = self._format_chunk_links("Разборы Блока 1", ms_dossier_ids)
            if ms_links:
                nav.append(ms_links)
            ps_sum_url = build_channel_post_url(self.settings.telegram_channel_id, ps_summary_id)
            if ps_sum_url:
                nav.append(f'<a href="{ps_sum_url}">Блок 2 + Золотой фонд ↑</a>')
            if nav:
                lines.append("🧭 " + "  ·  ".join(nav))
            if bucket_warnings:
                lines.append("⚠️ " + " ".join(esc(w) for w in bucket_warnings))

            ids = self.delivery.send_post("\n\n".join(lines), silent=False, dry_run=dry_run)
            total_sent += len(ids)

        return total_sent, delivered_keys

    def _format_chunk_links(self, label: str, msg_ids: list[int]) -> str:
        if not msg_ids:
            return ""
        if len(msg_ids) == 1:
            url = build_channel_post_url(self.settings.telegram_channel_id, msg_ids[0])
            return f'<a href="{url}">{label} ↑</a>' if url else ""
        parts = []
        for i, mid in enumerate(msg_ids, start=1):
            url = build_channel_post_url(self.settings.telegram_channel_id, mid)
            if url:
                parts.append(f'<a href="{url}">{label} (ч.{i}) ↑</a>')
        return " · ".join(parts)

    @staticmethod
    def _format_card(
        idx: int, sel: TriageSelection, item: AnalyzedProject, det: RepoDetails
    ) -> str:
        icon = MATURITY_ICONS.get(sel.maturity_label, "•")
        c = det.candidate
        delta_str = f" (+{c.stars_today}/сут)" if c.stars_today else ""
        hn_str = f" · 🟠 HN {c.hn_points}" if c.hn_points else ""
        lang_str = f" · {esc(c.language)}" if c.language else ""
        # Compact health/trust strip
        health_parts = []
        if c.license_spdx and c.license_spdx != "NOASSERTION":
            health_parts.append(f"⚖️ {esc(c.license_spdx)}")
        if c.pushed_at:
            health_parts.append(f"обн. {esc(c.pushed_at)}")
        if c.open_issues:
            health_parts.append(f"Issues: {c.open_issues}")
        health_line = f"\n<i>{' · '.join(health_parts)}</i>" if health_parts else ""
        return (
            f'<b>{idx}. <a href="{esc(c.url)}">{esc(c.full_name)}</a></b>\n'
            f"{icon} {esc(sel.maturity_label)} · ⭐ {c.stars}{delta_str}{hn_str}{lang_str}{health_line}\n"
            f"<b>Суть:</b> {esc(item.essence)}\n"
            f"<b>Польза:</b> {esc(item.benefit)}\n"
            f"<b>Порог входа:</b> {esc(item.entry_barrier)}"
        )

    @staticmethod
    def _format_dossier(
        idx: int, sel: TriageSelection, item: AnalyzedProject, det: RepoDetails
    ) -> str:
        c = det.candidate
        d = item.dossier
        return (
            f'<b>#{idx} <a href="{esc(c.url)}">{esc(c.full_name)}</a></b> '
            f"({esc(sel.maturity_label)} · ⭐ {c.stars})\n"
            f"<b>Зачем нужно:</b> {esc(d.why_useful)}\n"
            f"<b>Установка и доступ из РФ:</b> {esc(d.setup_and_cost)}\n"
            f"<b>Отзывы и баги (Issues):</b> {esc(d.feedback_from_issues)}\n"
            f"<b>Версии и аналоги:</b> {esc(d.releases_and_alternatives)}"
        )

    def _deliver_weekly_posts(
        self,
        today: date,
        week_intro: str,
        top_reviews: list[WeeklyProjectReview],
        gem_reviews: list[WeeklyProjectReview],
        details_map: dict[str, RepoDetails],
        top_week_meta: list[dict],
        gems_meta: list[dict],
        dry_run: bool,
    ) -> int:
        date_label = today.strftime("%d.%m.%Y")
        meta_by_key = {m["full_name"].lower(): m for m in (top_week_meta + gems_meta)}
        total_sent = 0

        gems_msg_id: int | None = None
        if gem_reviews:
            lines = [f"💎 <b>Скрытые находки недели · {date_label}</b>"]
            for idx, item in enumerate(gem_reviews, start=1):
                key = item.full_name.lower()
                det = details_map.get(key)
                url = det.candidate.url if det else f"https://github.com/{item.full_name}"
                m = meta_by_key.get(key, {})
                delta = m.get("stars_delta_7d", 0)
                stars = m.get("current_stars", 0)
                lines.append(
                    f'<b>{idx}. <a href="{esc(url)}">{esc(item.full_name)}</a></b> '
                    f"(⭐ {stars}, +{delta} за 7д)\n"
                    f"<b>Динамика:</b> {esc(item.status_note)}\n"
                    f"<b>Суть:</b> {esc(item.essence)} ({esc(item.entry_barrier)})\n"
                    f"<b>Разбор:</b> {esc(item.quick_dossier)}"
                )
            ids = self.delivery.send_post(
                "\n\n".join(lines),
                silent=bool(top_reviews),
                dry_run=dry_run,
            )
            total_sent += len(ids)
            gems_msg_id = ids[0] if ids else None

        if top_reviews:
            lines = [f"📊 <b>Итоги недели на GitHub · {date_label}</b>"]
            if week_intro:
                lines.append(esc(week_intro))
            lines.append("<b>Топ-10 недели с живой динамикой:</b>")
            for idx, item in enumerate(top_reviews, start=1):
                key = item.full_name.lower()
                det = details_map.get(key)
                url = det.candidate.url if det else f"https://github.com/{item.full_name}"
                m = meta_by_key.get(key, {})
                delta = m.get("stars_delta_7d", 0)
                stars = m.get("current_stars", 0)
                lines.append(
                    f'<b>{idx}. <a href="{esc(url)}">{esc(item.full_name)}</a></b> '
                    f"(⭐ {stars}, +{delta} за 7д)\n"
                    f"<b>Динамика:</b> {esc(item.status_note)}\n"
                    f"<b>Суть:</b> {esc(item.essence)} ({esc(item.entry_barrier)})\n"
                    f"<b>Разбор:</b> {esc(item.quick_dossier)}"
                )
            gems_link = build_channel_post_url(self.settings.telegram_channel_id, gems_msg_id)
            if gems_link:
                lines.append(f'💎 <a href="{gems_link}">Перейти к 5 скрытым находкам недели ↑</a>')
            ids = self.delivery.send_post("\n\n".join(lines), silent=False, dry_run=dry_run)
            total_sent += len(ids)

        return total_sent
