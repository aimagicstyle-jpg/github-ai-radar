"""Zero-cost Telegra.ph Instant View publisher for mobile-first deep dives (no secret storage in Git)."""

from __future__ import annotations

import logging
import os
import re
from typing import Any

import requests

from src.models import AnalyzedProject, RepoDetails, TriageSelection, WeeklyProjectReview

logger = logging.getLogger(__name__)
TELEGRAPH_API = "https://api.telegra.ph"


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "project"


def _p(text: str) -> dict[str, Any]:
    return {"tag": "p", "children": [text]}


def _h3(text: str) -> dict[str, Any]:
    return {"tag": "h3", "children": [text]}


def _h4(text: str) -> dict[str, Any]:
    return {"tag": "h4", "children": [text]}


class TelegraphPublisher:
    """Stateless Telegra.ph client: creates an ephemeral session per run and never fails the pipeline."""

    def __init__(self, enabled: bool = True, author_name: str = "GitHub AI Radar") -> None:
        self.enabled = enabled
        self.author_name = author_name
        self._token: str = os.getenv("TELEGRAPH_ACCESS_TOKEN", "").strip()

    def _ensure_token(self) -> str:
        if self._token:
            return self._token
        resp = requests.post(
            f"{TELEGRAPH_API}/createAccount",
            json={
                "short_name": "GitHubAIRadar",
                "author_name": self.author_name,
            },
            timeout=12,
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegra.ph createAccount error: {data}")
        self._token = data["result"]["access_token"]
        return self._token

    def _create_page(self, title: str, nodes: list[dict[str, Any]], dry_run: bool = False) -> str:
        if not self.enabled:
            return ""
        if dry_run:
            return f"https://telegra.ph/{_slugify(title)}-preview"
        try:
            token = self._ensure_token()
            resp = requests.post(
                f"{TELEGRAPH_API}/createPage",
                json={
                    "access_token": token,
                    "title": title[:250],
                    "author_name": self.author_name,
                    "content": nodes,
                    "return_content": False,
                },
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("ok") and data.get("result", {}).get("url"):
                return str(data["result"]["url"])
            logger.warning("Telegra.ph createPage unexpected payload: %s", str(data)[:200])
        except Exception as exc:
            logger.warning("Telegra.ph publish skipped (%s)", exc)
        return ""

    def publish_project(
        self,
        sel: TriageSelection,
        item: AnalyzedProject,
        det: RepoDetails,
        date_label: str,
        web_hub_link: str = "",
        dry_run: bool = False,
    ) -> str:
        c = det.candidate
        d = item.dossier

        hook = (item.one_liner or item.essence or c.description).strip()
        under_hood = (d.under_the_hood or item.tech_mechanism or d.why_useful or item.essence).strip()
        scenario = (d.practical_scenario or item.benefit or d.why_useful).strip()
        quickstart = (d.windows_quickstart or d.setup_and_cost or item.entry_barrier).strip()
        drawbacks = (d.honest_drawbacks or d.feedback_from_issues or "Явных критических жалоб в открытых Issues пока мало.").strip()
        alternatives = (d.alternatives_diff or d.releases_and_alternatives or "Прямые аналоги в README не выделены.").strip()

        meta_bits = [f"⭐ {c.stars:,}".replace(",", " ")]
        if c.stars_today:
            meta_bits.append(f"+{c.stars_today}/сут")
        if c.language:
            meta_bits.append(c.language)
        if c.reality_badge:
            meta_bits.append(c.reality_badge)
        if item.windows_support:
            meta_bits.append(item.windows_support)
        if item.rf_access:
            meta_bits.append(item.rf_access)

        nodes: list[dict[str, Any]] = [
            {"tag": "p", "children": [{"tag": "i", "children": [f"{date_label} · {' · '.join(meta_bits)}"]}]},
            {"tag": "blockquote", "children": [hook]},
        ]

        if d.how_it_works_steps:
            nodes.append(_h3("🔄 Схема работы (за 5 секунд)"))
            chain = "  →  ".join(step.strip() for step in d.how_it_works_steps if step.strip())
            nodes.append({"tag": "pre", "children": [chain]})

        nodes.extend(
            [
                _h3("⚙️ Техническая суть (как устроено внутри)"),
                _p(under_hood),
                _h3("🎯 Практический сценарий (Было → Стало)"),
                _p(scenario),
                _h3("🪟 Запуск на Windows 10/11 и доступ из РФ"),
                {"tag": "pre", "children": [quickstart]},
                _h3("⚖️ Чем отличается от аналогов"),
                _p(alternatives),
                _h3("⚠️ Честный анти-хайп (грабли и Issues)"),
                _p(drawbacks),
                {"tag": "hr"},
            ]
        )

        footer_children: list[Any] = [
            {"tag": "a", "attrs": {"href": c.url}, "children": ["🔗 Открыть репозиторий на GitHub"]},
        ]
        if web_hub_link:
            footer_children.extend(
                [
                    "   ·   ",
                    {"tag": "a", "attrs": {"href": web_hub_link}, "children": ["🖥 Открыть в Веб-хабе (ПК + архив)"]},
                ]
            )
        nodes.append({"tag": "p", "children": footer_children})

        title = f"{c.full_name} — техразбор ({date_label})"
        return self._create_page(title=title, nodes=nodes, dry_run=dry_run)

    def publish_weekly(
        self,
        date_label: str,
        week_intro: str,
        top_reviews: list[WeeklyProjectReview],
        gem_reviews: list[WeeklyProjectReview],
        meta_by_key: dict[str, dict[str, Any]],
        details_map: dict[str, RepoDetails],
        web_hub_link: str = "",
        dry_run: bool = False,
    ) -> str:
        nodes: list[dict[str, Any]] = []
        if week_intro:
            nodes.append({"tag": "blockquote", "children": [week_intro]})

        if top_reviews:
            nodes.append(_h3(f"🔥 Топ-{len(top_reviews)} выживших хитов недели"))
            for idx, item in enumerate(top_reviews, start=1):
                key = item.full_name.lower()
                det = details_map.get(key)
                url = det.candidate.url if det else f"https://github.com/{item.full_name}"
                m = meta_by_key.get(key, {})
                stars = m.get("current_stars", 0)
                delta = m.get("stars_delta_7d", 0)
                badge = f" · {item.verdict_badge}" if item.verdict_badge else ""
                nodes.append(
                    {
                        "tag": "h4",
                        "children": [
                            f"{idx}. ",
                            {"tag": "a", "attrs": {"href": url}, "children": [item.full_name]},
                            f" (⭐ {stars}, +{delta} за 7д{badge})",
                        ],
                    }
                )
                nodes.append(_p(f"Динамика: {item.status_note}"))
                nodes.append(_p(f"Суть: {item.essence}"))
                if item.quick_dossier:
                    nodes.append(_p(item.quick_dossier))

        if gem_reviews:
            nodes.append({"tag": "hr"})
            nodes.append(_h3("💎 Тихие находки недели"))
            for idx, item in enumerate(gem_reviews, start=1):
                key = item.full_name.lower()
                det = details_map.get(key)
                url = det.candidate.url if det else f"https://github.com/{item.full_name}"
                m = meta_by_key.get(key, {})
                stars = m.get("current_stars", 0)
                delta = m.get("stars_delta_7d", 0)
                nodes.append(
                    {
                        "tag": "h4",
                        "children": [
                            f"{idx}. ",
                            {"tag": "a", "attrs": {"href": url}, "children": [item.full_name]},
                            f" (⭐ {stars}, +{delta} за 7д)",
                        ],
                    }
                )
                nodes.append(_p(f"{item.essence} — {item.status_note}"))
                if item.quick_dossier:
                    nodes.append(_p(item.quick_dossier))

        if web_hub_link:
            nodes.append({"tag": "hr"})
            nodes.append(
                {
                    "tag": "p",
                    "children": [
                        {"tag": "a", "attrs": {"href": web_hub_link}, "children": ["🖥 Открыть интерактивную таблицу недели на ПК →"]}
                    ],
                }
            )

        return self._create_page(
            title=f"Итоги недели GitHub AI Radar · {date_label}",
            nodes=nodes,
            dry_run=dry_run,
        )
