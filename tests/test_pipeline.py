"""Comprehensive unit & E2E tests for Personal GitHub AI Radar (Zero-Cost Edition v3.0)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.collectors.github_graphql import enrich_candidates_metadata, fetch_details_batch
from src.collectors.hacker_news import extract_github_full_name
from src.config import Settings
from src.delivery.telegram_channel import TelegramChannelDelivery
from src.filters.anti_hype import filter_candidates, is_predominantly_cjk
from src.filters.momentum import rank_by_momentum
from src.llm.client import CascadeLLMClient
from src.models import (
    AnalyzedProject,
    BatchDigestResponse,
    CandidateDTO,
    DossierContent,
    RepoDetails,
    TriageResponse,
    TriageSelection,
)
from src.services.radar_service import RadarService
from src.services.topic_service import BatchTopicTranslation, TopicEntry, sync_topics
from src.services.watchlist_service import pick_evergreen_and_releases
from src.storage import JsonStorage


class TestV3Upgrades(unittest.TestCase):
    def test_show_hn_url_extractor(self):
        self.assertEqual(extract_github_full_name("https://github.com/ollama/ollama"), "ollama/ollama")
        self.assertEqual(extract_github_full_name("https://github.com/org/repo.git"), "org/repo")
        self.assertIsNone(extract_github_full_name("https://github.com/topics/ai"))
        self.assertIsNone(extract_github_full_name("https://example.com/blog"))

    def test_momentum_ranks_breakout_over_static_giant(self):
        today = date(2026, 12, 20)
        static_giant = CandidateDTO(
            full_name="old/giant",
            url="u",
            stars=40000,
            stars_today=5,
            created_at="2020-01-01",
            pushed_at="2026-12-01",
        )
        breakout_new = CandidateDTO(
            full_name="fresh/rocket",
            url="u",
            stars=900,
            stars_today=310,
            hn_points=180,
            created_at="2026-12-12",
            pushed_at="2026-12-20",
        )
        ranked = rank_by_momentum([static_giant, breakout_new], today)
        self.assertEqual(ranked[0].full_name, "fresh/rocket")
        self.assertGreater(ranked[0].momentum_score, ranked[1].momentum_score)

    def test_batch_topic_translation_uses_single_llm_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = JsonStorage(Path(tmp))
            topics_file = Path(tmp) / "topics.txt"
            topics_file.write_text("Автоматизация\nЗдоровье\n", encoding="utf-8")

            mock_llm = MagicMock()
            mock_llm.call_json.return_value = BatchTopicTranslation(
                translations={
                    "Автоматизация": TopicEntry(queries=["automation cli"], stop_words=["toy"]),
                    "Здоровье": TopicEntry(queries=["sleep wearable"], stop_words=["clinical"]),
                }
            )
            tmap, sw = sync_topics(topics_file, storage, mock_llm, "prompt", dry_run=False)
            self.assertEqual(mock_llm.call_json.call_count, 1)
            self.assertEqual(tmap["Здоровье"], ["sleep wearable"])
            self.assertIn("clinical", sw["Здоровье"])

    def test_watchlist_release_and_evergreen_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            today = date(2026, 12, 20)
            storage = JsonStorage(Path(tmp))
            wl = Path(tmp) / "watchlist.txt"
            wl.write_text("ollama/ollama\nn8n-io/n8n\n", encoding="utf-8")

            mock_enriched = [
                CandidateDTO(
                    full_name="ollama/ollama",
                    url="https://github.com/ollama/ollama",
                    stars=120000,
                    latest_release="v0.9.0",
                    latest_release_date="2026-12-19",
                ),
                CandidateDTO(
                    full_name="n8n-io/n8n",
                    url="https://github.com/n8n-io/n8n",
                    stars=80000,
                    latest_release="v1.50.0",
                    latest_release_date="2026-11-01",
                ),
            ]
            with patch("src.services.watchlist_service.enrich_candidates_metadata", return_value=mock_enriched):
                cands, sels = pick_evergreen_and_releases(wl, storage, "tok", today, dry_run=False)
                self.assertEqual(len(cands), 2)
                self.assertEqual(sels[0].full_name, "ollama/ollama")
                self.assertEqual(sels[0].maturity_label, "Крупное обновление")
                self.assertEqual(sels[1].full_name, "n8n-io/n8n")
                self.assertEqual(sels[1].maturity_label, "Золотой фонд")

    def test_telegram_429_retry(self):
        delivery = TelegramChannelDelivery("tok", "-100123")
        resp_429 = MagicMock(status_code=429, ok=False)
        resp_429.json.return_value = {"parameters": {"retry_after": 1}}
        resp_ok = MagicMock(status_code=200, ok=True)
        resp_ok.json.return_value = {"result": {"message_id": 77}}

        with patch("src.delivery.telegram_channel.requests.post", side_effect=[resp_429, resp_ok]), \
             patch("src.delivery.telegram_channel.time.sleep"):
            mid = delivery._send_one("<b>Hello</b>")
            self.assertEqual(mid, 77)

    def test_v3_end_to_end_filters_snapshots_cjk_readme_and_renders_dual_contour(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings.from_env()
            settings.data_dir = Path(tmp) / "data"
            settings.telegram_channel_id = "-100999888777"
            storage = JsonStorage(settings.data_dir)

            mock_llm = MagicMock()
            mock_llm.call_json.side_effect = [
                # 1 single batch topic translation call
                BatchTopicTranslation(
                    translations={
                        "Автоматизация рутины и личные сценарии продуктивности": TopicEntry(queries=["automation"], stop_words=[]),
                        "Аналитика данных, работа с документами и таблицами": TopicEntry(queries=["analytics"], stop_words=[]),
                        "Личное использование ИИ, агенты и расширения для Gemini, ChatGPT, Claude": TopicEntry(queries=["ai-agent"], stop_words=[]),
                        "Здоровье, сон, трекинг нагрузок и биометрия": TopicEntry(queries=["health"], stop_words=[]),
                    }
                ),
                # Triage
                TriageResponse(
                    selected=[
                        TriageSelection(full_name="fresh/rocket", bucket="mainstream", score=9, maturity_label="Новинка"),
                        TriageSelection(full_name="cn/hidden-cjk", bucket="mainstream", score=8, maturity_label="Новинка"),
                    ]
                ),
                # Mainstream editorial batch
                BatchDigestResponse(
                    highlights_30s="Главный прорыв дня — fresh/rocket с Show HN.",
                    items=[
                        AnalyzedProject(
                            full_name="fresh/rocket",
                            essence="Локальный ИИ-агент для автоматизации.",
                            benefit="Работает без облачных ключей.",
                            entry_barrier="Python / скрипт (5–10 мин)",
                            dossier=DossierContent(
                                why_useful="Ускоряет ежедневную рутину.",
                                setup_and_cost="Работает локально через Ollama без VPN.",
                                feedback_from_issues="Первые отзывы хвалят скорость.",
                                releases_and_alternatives="v0.2.0; аналог — Fabric.",
                            ),
                        )
                    ],
                ),
                # Evergreen editorial batch
                BatchDigestResponse(
                    highlights_30s="",
                    items=[
                        AnalyzedProject(
                            full_name="ollama/ollama",
                            essence="Стандарт локального запуска LLM.",
                            benefit="Запуск сильных моделей на своём ПК за 2 минуты.",
                            entry_barrier="Готовый установщик",
                            dossier=DossierContent(
                                why_useful="Базовый инструмент для приватного ИИ.",
                                setup_and_cost="Полностью бесплатно, работает локально в РФ.",
                                feedback_from_issues="Стабильная сборка, редкие жалобы на драйверы GPU.",
                                releases_and_alternatives="Вышел v0.9.0; аналог — LM Studio.",
                            ),
                        )
                    ],
                ),
            ]

            c_rocket = CandidateDTO(
                full_name="fresh/rocket",
                url="https://github.com/fresh/rocket",
                description="Fast local AI automation CLI",
                language="Python",
                license_spdx="MIT",
                stars=900,
                stars_today=310,
                hn_points=140,
                open_issues=12,
                created_at="2026-12-14",
                pushed_at="2026-12-20",
            )
            c_cjk_readme = CandidateDTO(
                full_name="cn/hidden-cjk",
                url="https://github.com/cn/hidden-cjk",
                description="Awesome English one-liner description",
                stars=800,
            )
            c_junk = CandidateDTO(
                full_name="spam/awesome-links",
                url="https://github.com/spam/awesome-links",
                description="Curated list of links",
                stars=5000,
            )
            c_ollama = CandidateDTO(
                full_name="ollama/ollama",
                url="https://github.com/ollama/ollama",
                description="Get up and running with local LLMs",
                language="Go",
                license_spdx="MIT",
                stars=120000,
                pushed_at="2026-12-19",
            )
            eg_sel = [
                TriageSelection(
                    full_name="ollama/ollama",
                    bucket="evergreen",
                    score=9,
                    maturity_label="Золотой фонд",
                )
            ]

            details = {
                "fresh/rocket": RepoDetails(candidate=c_rocket, readme_text="Full English docs " * 30),
                "cn/hidden-cjk": RepoDetails(candidate=c_cjk_readme, readme_text="这是一个专门用于微信和飞书的中文自动化工具" * 20),
                "ollama/ollama": RepoDetails(candidate=c_ollama, readme_text="Ollama official docs " * 30),
            }

            service = RadarService(settings, storage, mock_llm, TelegramChannelDelivery("", "-100999888777"))
            with patch("src.services.radar_service.fetch_show_hn_github", return_value=[c_rocket]), \
                 patch("src.services.radar_service.fetch_trending", return_value=[c_cjk_readme, c_junk]), \
                 patch("src.services.radar_service.enrich_candidates_metadata", side_effect=lambda x, **kw: x), \
                 patch("src.services.radar_service.collect_topic_candidates", return_value=[]), \
                 patch("src.services.radar_service.pick_evergreen_and_releases", return_value=([c_ollama], eg_sel)), \
                 patch("src.services.radar_service.fetch_details_batch", return_value=details),                  patch.object(TelegramChannelDelivery, "_send_one", side_effect=[101, 102, 103, 104]):
                sent = service.run_daily(dry_run=False, run_date=date(2026, 12, 20))
                # Expect 4 posts: Block2 dossiers, Block1 dossiers, Block2 summary (with Golden Fund), Block1 summary
                self.assertEqual(sent, 4)

            # Verify snapshots.json does NOT contain filtered-out awesome-links junk!
            snaps = storage._read_json(storage.snapshots_path)
            self.assertNotIn("spam/awesome-links", snaps)
            self.assertIn("fresh/rocket", snaps)


if __name__ == "__main__":
    unittest.main()
