"""Comprehensive unit & E2E tests for Personal GitHub AI Radar (v3.3 Duet Edition)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.collectors.hacker_news import extract_github_full_name
from src.config import Settings
from src.delivery.telegram_channel import TelegramChannelDelivery
from src.delivery.telegraph_client import TelegraphPublisher
from src.delivery.web_hub import WebHubGenerator
from src.filters.anti_hype import filter_candidates
from src.filters.momentum import rank_by_momentum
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
from src.services.radar_service import RadarService
from src.services.topic_service import BatchTopicTranslation, TopicEntry, sync_topics
from src.services.watchlist_service import pick_evergreen_and_releases
from src.storage import JsonStorage


class TestV33DuetPipeline(unittest.TestCase):
    def test_show_hn_url_extractor(self):
        self.assertEqual(extract_github_full_name("https://github.com/ollama/ollama"), "ollama/ollama")
        self.assertEqual(extract_github_full_name("https://github.com/org/repo.git"), "org/repo")
        self.assertIsNone(extract_github_full_name("https://github.com/topics/ai"))
        self.assertIsNone(extract_github_full_name("https://example.com/blog"))

    def test_momentum_boosts_priority_ecosystems_and_breakouts(self):
        today = date(2026, 12, 20)
        static_giant = CandidateDTO(
            full_name="old/giant",
            url="u",
            stars=40000,
            stars_today=5,
            created_at="2020-01-01",
            pushed_at="2026-12-01",
        )
        breakout_kimi = CandidateDTO(
            full_name="fresh/kimi-agent",
            url="u",
            description="Windows 11 desktop voice agent powered by Kimi k2 and Gemini Live",
            stars=450,
            stars_today=180,
            hn_points=90,
            created_at="2026-12-15",
            pushed_at="2026-12-20",
        )
        ranked = rank_by_momentum([static_giant, breakout_kimi], today)
        self.assertEqual(ranked[0].full_name, "fresh/kimi-agent")
        self.assertIn(ranked[0].ai_ecosystem, {"kimi", "gemini", "multi"})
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

    def test_watchlist_cross_contour_dedup_and_no_next_day_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            today = date(2026, 12, 20)
            tomorrow = date(2026, 12, 21)
            storage = JsonStorage(Path(tmp))
            wl = Path(tmp) / "watchlist.txt"
            wl.write_text("ollama/ollama\nn8n-io/n8n\nlanggenius/dify\n", encoding="utf-8")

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
                    latest_release="v1.80.0",
                    latest_release_date="2026-12-19",
                ),
                CandidateDTO(
                    full_name="langgenius/dify",
                    url="https://github.com/langgenius/dify",
                    stars=90000,
                    latest_release="v1.1.0",
                    latest_release_date="2026-10-01",
                ),
            ]
            with patch("src.services.watchlist_service.enrich_candidates_metadata", return_value=mock_enriched):
                # ollama/ollama already picked in Contour 1 -> must NOT appear in Watchlist!
                cands, sels = pick_evergreen_and_releases(
                    wl, storage, "tok", today, dry_run=False, exclude_keys={"ollama/ollama"}
                )
                picked_names = [s.full_name for s in sels]
                self.assertNotIn("ollama/ollama", picked_names)
                self.assertEqual(sels[0].full_name, "n8n-io/n8n")
                self.assertEqual(sels[0].maturity_label, "Крупное обновление")
                self.assertEqual(sels[1].full_name, "langgenius/dify")
                self.assertEqual(sels[1].maturity_label, "Золотой фонд")

                # Tomorrow: n8n-io/n8n was announced as fresh release today -> must NOT repeat as 'База дня' tomorrow!
                _, sels_day2 = pick_evergreen_and_releases(wl, storage, "tok", tomorrow, dry_run=False)
                day2_names = [s.full_name for s in sels_day2]
                self.assertNotIn("n8n-io/n8n", day2_names)

    def test_anti_hype_blocks_fake_zero_fork_malware_claude_macos_and_trading(self):
        today = date(2026, 12, 22)
        c_fake = CandidateDTO(
            full_name="spam/jmp-pro",
            url="https://github.com/spam/jmp-pro",
            description="Jmp Pro statistical discovery software for Windows data analysis",
            stars=189,
            forks=0,
            open_issues=0,
            created_at="2026-12-10",
        )
        c_claude = CandidateDTO(
            full_name="sec/claude-red",
            url="https://github.com/sec/claude-red",
            description="Offensive security skills built for Claude Code",
            stars=500,
            forks=40,
            created_at="2026-12-15",
        )
        c_macos = CandidateDTO(
            full_name="mac/freefall",
            url="https://github.com/mac/freefall",
            description="Voice and screen agent for macOS that works with any model",
            stars=1200,
            forks=90,
            created_at="2026-12-15",
        )
        c_stock = CandidateDTO(
            full_name="fin/tesla-stock",
            url="https://github.com/fin/tesla-stock",
            description="Open-source Python CLI for TSLA stock price action and RSI",
            stars=110,
            forks=10,
            created_at="2026-12-15",
        )
        c_good = CandidateDTO(
            full_name="win/opensky",
            url="https://github.com/win/opensky",
            description="Open-source alternative to OpenAI Skydive for Windows and Linux with Gemini Live",
            stars=950,
            forks=85,
            created_at="2026-12-15",
        )
        kept = filter_candidates([c_fake, c_claude, c_macos, c_stock, c_good], history={}, today=today)
        self.assertEqual([c.full_name for c in kept], ["win/opensky"])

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

    def test_duet_daily_and_sunday_anti_burnout_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            settings = Settings.from_env(root_dir=tmp_path)
            # Point config & prompts to real workspace dirs while isolating data/docs in temp dir
            real_root = Path(__file__).resolve().parents[1]
            settings.config_dir = real_root / "config"
            settings.prompts_dir = real_root / "prompts"
            settings.data_dir = tmp_path / "data"
            settings.docs_dir = tmp_path / "docs"
            settings.telegram_channel_id = "-100999888777"
            settings.web_hub_url = "https://demo.github.io/radar"
            settings.github_token = "gh-test-token"

            storage = JsonStorage(settings.data_dir)
            telegraph = MagicMock(spec=TelegraphPublisher)
            telegraph.publish_project.return_value = "https://telegra.ph/opensky-12-23"
            telegraph.publish_weekly.return_value = "https://telegra.ph/weekly-12-27"
            web_hub = WebHubGenerator(settings.data_dir, settings.docs_dir, base_url=settings.web_hub_url)

            mock_llm = MagicMock()
            mock_llm.call_json.side_effect = [
                # 1. Batch topic translation
                BatchTopicTranslation(
                    translations={
                        t: TopicEntry(queries=["gemini agent"], stop_words=["homework"])
                        for t in (settings.config_dir / "topics.txt").read_text("utf-8").splitlines()
                        if t.strip() and not t.strip().startswith("#")
                    }
                ),
                # 2. Triage
                TriageResponse(
                    selected=[
                        TriageSelection(full_name="saadkamal/opensky", bucket="mainstream", score=9, maturity_label="Новинка"),
                        TriageSelection(full_name="cn/hidden-cjk", bucket="mainstream", score=8, maturity_label="Новинка"),
                    ]
                ),
                # 3. Bonus LLM Triage approves genuine prepress tool (runs at Stage 6 before Stage 8 editorial)
                TriageResponse(
                    selected=[
                        TriageSelection(
                            full_name="org/flexo-imposition",
                            bucket="bonus",
                            score=9,
                            maturity_label="Активный рост",
                            reason="Настоящий инструмент спуска полос PDF для флексопечати",
                        )
                    ]
                ),
                # 4. Mainstream editorial batch
                BatchDigestResponse(
                    highlights_30s="Главный хит — saadkamal/opensky для управления Windows 11 голосом.",
                    items=[
                        AnalyzedProject(
                            full_name="saadkamal/opensky",
                            one_liner="Управление Windows 11 голосом без мыши (клон OpenAI Skydive)",
                            tech_mechanism="Читает дерево UI Windows и вызывает Gemini Live / ChatGPT без стриминга тяжёлого видео.",
                            windows_support="🪟 Win 10/11",
                            rf_access="🟡 Свой ключ (Gemini/OpenAI)",
                            essence="Экранный голосовой агент.",
                            benefit="Работа без мыши.",
                            entry_barrier="Готовый установщик",
                            dossier=DossierContent(
                                how_it_works_steps=["Голос в микрофон", "Дерево окон Windows", "Gemini Live / GPT", "Клик в приложении"],
                                under_the_hood="Нативный агент с низким потреблением ОЗУ.",
                                practical_scenario="Просите голосом открыть таблицу и заполнить фильтр.",
                                windows_quickstart="winget install opensky",
                                honest_drawbacks="Пока бета для мультимониторных конфигураций.",
                                alternatives_diff="В отличие от Freefall полноценно работает на Windows 11.",
                            ),
                        )
                    ],
                ),
                # 5. Evergreen editorial batch
                BatchDigestResponse(
                    items=[
                        AnalyzedProject(
                            full_name="ollama/ollama",
                            one_liner="Локальный запуск открытых LLM на Windows в 1 клик",
                            tech_mechanism="Обёртка над llama.cpp с автоуправлением памятью видеокарты и OpenAI-совместимым API.",
                            windows_support="🪟 Win 10/11",
                            rf_access="🟢 Локально / 0 ₽",
                        )
                    ]
                ),
                # 6. Bonus lane editorial fails -> tests compact card fallback!
                RuntimeError("429 free tier RPD exhausted on bonus"),
                # 7. Sunday weekly review
                WeeklyBatchResponse(
                    section_intro="Неделя прошла под знаком экранных агентов для Windows 11.",
                    top_takeaways=["saadkamal/opensky набрал +900 ⭐ и выпустил инсталлятор под Win 11"],
                    items=[
                        WeeklyProjectReview(
                            full_name="saadkamal/opensky",
                            verdict_badge="🔥 Уверенный рост",
                            status_note="+900 ⭐ за 7 дней, баги первого релиза закрыты",
                            essence="Голосовое управление Windows без мыши через Gemini Live и ChatGPT.",
                            entry_barrier="🪟 Готовый установщик",
                            quick_dossier="Ставится за 2 минуты на Windows 11.",
                        )
                    ],
                ),
            ]

            c_opensky = CandidateDTO(
                full_name="saadkamal/opensky",
                url="https://github.com/saadkamal/opensky",
                description="Open-source alternative to OpenAI Skydive for Windows and Linux with Gemini Live",
                language="Rust",
                license_spdx="MIT",
                stars=6500,
                stars_today=420,
                forks=300,
                created_at="2026-12-15",
                pushed_at="2026-12-22",
            )
            c_cjk = CandidateDTO(
                full_name="cn/hidden-cjk",
                url="https://github.com/cn/hidden-cjk",
                description="Clean English one-liner description",
                stars=500,
            )
            c_ollama = CandidateDTO(
                full_name="ollama/ollama",
                url="https://github.com/ollama/ollama",
                description="Run local LLMs easily",
                stars=190000,
            )
            eg_sel = [TriageSelection(full_name="ollama/ollama", bucket="evergreen", score=9, maturity_label="Золотой фонд")]

            raw_bonus = [
                {
                    "full_name": "org/flexo-imposition",
                    "url": "https://github.com/org/flexo-imposition",
                    "description": "Automated PDF imposition and CMYK prepress tool for flexography printing",
                    "language": "Python",
                    "stars": 35,
                    "forks": 5,
                    "open_issues": 2,
                    "created_at": "2026-12-01",
                    "pushed_at": "2026-12-22",
                    "topics": ["prepress"],
                    "source": "github_search_polygraphy",
                    "track": "polygraphy",
                }
            ]

            details = {
                "saadkamal/opensky": RepoDetails(candidate=c_opensky, readme_text="Full English docs for Windows 11 " * 25),
                "cn/hidden-cjk": RepoDetails(candidate=c_cjk, readme_text="这是一个专门用于微信和飞书的中文自动化工具" * 20),
                "ollama/ollama": RepoDetails(candidate=c_ollama, readme_text="Ollama Windows docs " * 25),
                "org/flexo-imposition": RepoDetails(
                    candidate=CandidateDTO(
                        full_name="org/flexo-imposition",
                        url="https://github.com/org/flexo-imposition",
                        description="Automated PDF imposition and CMYK prepress tool for flexography printing",
                        stars=35,
                        track="polygraphy",
                    ),
                    readme_text="Prepress CMYK PDF imposition guide " * 20,
                ),
            }

            sent_payloads: list[tuple[str, dict | None]] = []

            def capture_send(text: str, disable_notification: bool = False, reply_markup: dict | None = None) -> int:
                sent_payloads.append((text, reply_markup))
                return 200 + len(sent_payloads)

            delivery = TelegramChannelDelivery("tok", "-100999888777")
            service = RadarService(settings, storage, mock_llm, delivery, telegraph=telegraph, web_hub=web_hub)

            with patch("src.services.radar_service.fetch_show_hn_github", return_value=[c_opensky]), \
                 patch("src.services.radar_service.fetch_trending", return_value=[c_cjk]), \
                 patch("src.services.radar_service.enrich_candidates_metadata", side_effect=lambda x, **kw: x), \
                 patch("src.services.radar_service.collect_topic_candidates", return_value=[]), \
                 patch("src.services.radar_service.pick_evergreen_and_releases", return_value=([c_ollama], eg_sel)), \
                 patch("src.services.radar_service.collect_all_bonus_lanes", return_value=raw_bonus), \
                 patch("src.services.radar_service.fetch_details_batch", return_value=details), \
                 patch.object(TelegramChannelDelivery, "_send_one", side_effect=capture_send):
                sent_daily = service.run_daily(dry_run=False, run_date=date(2026, 12, 23))
                self.assertEqual(sent_daily, 1)  # Exactly ONE crisp daily post (no dossier walls!)

                daily_html, daily_markup = sent_payloads[0]
                self.assertIn("🎯 <b>Если читать сегодня одно:</b>", daily_html)
                self.assertIn("📱 Кратко (1 мин)", daily_html)
                self.assertIn("💻 Подробно", daily_html)
                self.assertNotIn("🪟", daily_html)
                self.assertNotIn("↗", daily_html)
                self.assertIn("https://demo.github.io/radar/#repo=saadkamal--opensky", daily_html)
                self.assertIn("org/flexo-imposition", daily_html)  # Bonus lane compact fallback rendered!
                self.assertNotIn("cn/hidden-cjk", daily_html)
                self.assertIsNotNone(daily_markup)

                # Verify Web Hub static files generated
                self.assertTrue((settings.docs_dir / "index.html").exists())
                self.assertTrue((settings.docs_dir / "catalog.js").exists())

                # Test Sunday Anti-Burnout 5-line invitation card
                sent_weekly = service.run_weekly(dry_run=False, run_date=date(2026, 12, 27))
                self.assertEqual(sent_weekly, 1)
                weekly_html, weekly_markup = sent_payloads[1]
                self.assertIn("Воскресный радар", weekly_html)
                self.assertIn("просто пролистните", weekly_html)
                self.assertIsNotNone(weekly_markup)
                btn_texts = [b["text"] for b in weekly_markup["inline_keyboard"][0]]
                self.assertIn("🖥 Да, открыть Топ-10 на ПК", btn_texts)
                self.assertIn("⚡ Пролистать с телефона", btn_texts)


if __name__ == "__main__":
    unittest.main()
