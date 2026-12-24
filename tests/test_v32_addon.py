"""Self-contained tests for v3.2 addon (filters, bonus-on-top pool, isolated lanes, disabled rotation)."""

from __future__ import annotations

import datetime as dt
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.collectors.isolated_lanes import (
    LANE_DEFAULTS,
    build_search_query,
    collect_all_bonus_lanes,
    collect_lane,
    load_query_lines,
    normalize_search_item,
)
from src.filters.bonus_selector import (
    build_bonus_beacons,
    load_v32_settings,
    select_bonus_items,
    should_show_bonus_section,
)
from src.filters.track_filters import (
    TrackFilterEngine,
    detect_ai_ecosystem,
    detect_onec_tags,
    select_topics_for_weekday,
)


def run_all() -> None:
    cfg_dir = ROOT / "config"
    engine = TrackFilterEngine(config_dir=cfg_dir)
    settings = load_v32_settings(cfg_dir / "v32_settings.json")

    # 1. Settings match user decisions
    assert settings["bonus_policy"]["mode"] == "on_top"
    assert settings["bonus_policy"]["max_bonus_total"] == 5
    assert settings["topic_rotation"]["use_weekly_rotation"] is False

    # 2. Trading / exchange noise MUST be blocked (all tracks, incl. Russian keywords)
    for repo, trk in [
        ({"full_name": "user/tesla-stock", "description": "Track TSLA stock prices", "topics": ["finance"]}, "global"),
        ({"full_name": "TauricResearch/TradingAgents", "description": "Multi-agent LLM financial trading framework", "topics": []}, "global"),
        ({"full_name": "ru-dev/binance-bot", "description": "Алготрейдинг на бирже", "topics": []}, "ru"),
        ({"full_name": "dev/1c-crypto", "description": "Учёт криптовалют для 1С:УНФ", "topics": ["1c"]}, "1c"),
    ]:
        v = engine.evaluate(repo, track=trk)
        assert not v.allowed and v.reason == "exchange_noise", (repo, v)

    # Personal finance / household budgets MUST PASS
    v = engine.evaluate({"full_name": "home/expense-tracker", "description": "Simple personal finance and household budget app", "topics": ["personal-finance", "budgeting"]})
    assert v.allowed, v

    # 3. Regional noise in metadata blocked, README mentions in universal tools pass, ambiguous words pass
    v = engine.evaluate({"full_name": "org/wechat-oa-bot", "description": "Auto reply for WeChat official account", "topics": ["wechat"]})
    assert not v.allowed and v.reason == "regional_only", v

    v = engine.evaluate(
        {"full_name": "n8n-io/n8n", "description": "Fair-code workflow automation platform", "topics": ["workflow", "automation"]},
        readme_text="Integrations include Slack, Telegram, WeChat, MercadoPago, and 400+ apps. " * 20,
    )
    assert v.allowed, v

    v = engine.evaluate({"full_name": "cli/line-counter", "description": "Fast pixel and line inspector for US-ASCII files", "topics": ["cli", "terminal"]})
    assert v.allowed, v

    # 4. Foreign script check: CJK-only blocked; CJK with English README passes
    cjk_desc = "这是一个用于自动化微信办公的开源工具集"
    v = engine.evaluate({"full_name": "cn/tool", "description": cjk_desc, "topics": []})
    assert not v.allowed and v.reason == "foreign_script_desc", v

    v = engine.evaluate(
        {"full_name": "cn/good-tool", "description": cjk_desc, "topics": []},
        readme_text="## English Version\nFast local PDF parser for Markdown extraction.",
        has_en_readme=True,
    )
    assert v.allowed, v

    # 5. Strict 1C config filtering: ERP / KA / UNF / Polygraphy / generic BSL+AI pass; ZUP/BP/DO/UT/Retail blocked!
    for bad_repo in [
        {"full_name": "dev/1c-zup-reports", "description": "Отчёты для 1С:ЗУП 3.1", "topics": ["1c"]},
        {"full_name": "dev/1c-bp-helper", "description": "Обработки для 1С:Бухгалтерия предприятия 3.0", "topics": ["1c"]},
        {"full_name": "dev/1c-do-ext", "description": "Расширение для 1С:Документооборот 3.0", "topics": ["1c"]},
        {"full_name": "dev/1c-ut11", "description": "Интеграция для УТ 11", "topics": ["1c"]},
        {"full_name": "dev/1c-retail", "description": "Обмен для 1С:Розница 3.0", "topics": ["1c"]},
    ]:
        v = engine.evaluate(bad_repo, track="1c")
        assert not v.allowed and v.reason == "onec_other_config", (bad_repo, v)

    # ERP + ZUP mixed repo MUST pass because it includes ERP
    v = engine.evaluate({"full_name": "dev/erp-zup-sync", "description": "Синхронизация 1С:ERP и 1С:ЗУП", "topics": ["1c"]}, track="1c")
    assert v.allowed and "erp" in v.onec_tags, v

    # Generic 1C + MCP / BSL (applies to ERP/KA/UNF) MUST pass and avoid false 'ai' match
    v = engine.evaluate({"full_name": "dev/1c-mcp-metadata", "description": "MCP server for 1С:УНФ 3.0 and КА 2.5 metadata analysis via BSL", "topics": ["1c", "mcp"]}, track="1c")
    assert v.allowed and {"unf", "ka", "mcp", "bsl"}.issubset(set(v.onec_tags)), v

    no_false_ai = detect_onec_tags({"full_name": "dev/1c-email-domain", "description": "Main email helper for 1C", "topics": []})
    assert "ai" not in no_false_ai, no_false_ai

    # Russian word boundaries: 'утилита' / 'до' / 'карточка' MUST NOT trigger excluded configs
    v = engine.evaluate({"full_name": "dev/1c-util", "description": "Утилита для карточки номенклатуры до обновления платформы", "topics": ["1c"]}, track="1c")
    assert v.allowed, v

    # Coursework blocked in 1C
    v = engine.evaluate({"full_name": "student/1c-erp", "description": "Курсовая работа по 1С:ERP", "topics": ["1c"]}, track="1c")
    assert not v.allowed and v.reason == "onec_noise", v

    # 6. Polygraphy lane: commercial printing/flexo/prepress/1С:Полиграфия pass; 3D print & receipt printers blocked
    for good_poly in [
        {"full_name": "org/1c-polygraphy2", "description": "Расширение расчёта заказа для 1С:Полиграфия 2", "topics": ["1c"]},
        {"full_name": "org/flexo-imposition", "description": "Automated PDF imposition and prepress tool for flexography labels", "topics": ["prepress"]},
        {"full_name": "ru/tipografia-calc", "description": "Калькулятор офсетной печати и цветоделения CMYK", "topics": []},
    ]:
        v = engine.evaluate(good_poly, track="polygraphy")
        assert v.allowed and "polygraphy" in v.onec_tags, (good_poly, v)

    for bad_poly in [
        {"full_name": "maker/klipper-macros", "description": "3D printing Klipper FDM macros for Bambu and Prusa", "topics": ["3d-printing"]},
        {"full_name": "pos/thermal-receipt", "description": "ESC/POS thermal receipt printer driver", "topics": []},
        {"full_name": "sec/fingerprint-lib", "description": "Device fingerprint utility", "topics": []},
        {"full_name": "markusthiel/lumio", "description": "Self-hosted photo and video gallery for photographers and studios", "topics": []},
        {"full_name": "nroi/flexo", "description": "a central pacman cache", "topics": ["archlinux"]},
        {"full_name": "delucis/starlight-theme-flexoki", "description": "Starlight theme based on the Flexoki colour palette", "topics": []},
        {"full_name": "side-codes/anyColorPicker", "description": "Color picker for KMP and CMP — Kotlin Multiplatform, Compose Multiplatform", "topics": []},
        {"full_name": "omgovich/colord", "description": "A tiny yet powerful JavaScript library for high-performance color manipulations and conversions", "topics": []},
    ]:
        v = engine.evaluate(bad_poly, track="polygraphy")
        assert not v.allowed and v.reason == "polygraphy_false_positive", (bad_poly, v)

    # 7. Bonus-on-top selector: regular items untouched, max 5 bonus, score >= 7, priority polygraphy -> 1c -> ru, deduped
    regular = [{"full_name": "ollama/ollama", "score": 9.5}, {"full_name": "org/1c-dup", "score": 9.0}]
    candidates = [
        {"full_name": "org/1c-dup", "track": "1c", "score": 9.5, "stars": 50, "onec_tags": ("erp",)},       # dup with regular -> skip
        {"full_name": "ru/weak", "track": "ru", "score": 6.5, "stars": 90},                                  # < 7 -> skip
        {"full_name": "ru/strong1", "track": "ru", "score": 8.0, "stars": 120},
        {"full_name": "ru/strong2", "track": "ru", "score": 7.5, "stars": 40},
        {"full_name": "org/1c-mcp-generic", "track": "1c", "score": 8.5, "stars": 30, "onec_tags": ("mcp",)},
        {"full_name": "org/1c-erp-tool", "track": "1c", "score": 7.8, "stars": 20, "onec_tags": ("erp",)},
        {"full_name": "org/flexo-pdf", "track": "polygraphy", "score": 8.2, "stars": 15, "onec_tags": ("polygraphy",)},
        {"full_name": "org/1c-unf-ext", "track": "1c", "score": 8.1, "stars": 10, "onec_tags": ("unf",)},
    ]
    bonus = select_bonus_items(regular, candidates, max_bonus_total=5, min_score=7.0)
    assert len(bonus) == 5, bonus
    names = [b["full_name"] for b in bonus]
    assert names == [
        "org/flexo-pdf",       # polygraphy first
        "org/1c-unf-ext",      # 1c exact target (higher score 8.1 vs 7.8)
        "org/1c-erp-tool",     # 1c exact target
        "org/1c-mcp-generic",  # 1c generic
        "ru/strong1",          # ru top
    ], names
    assert should_show_bonus_section(bonus) is True
    assert should_show_bonus_section([]) is False
    beacons = build_bonus_beacons(bonus)
    assert len(beacons) == 5 and "Полиграфия" in beacons[0] and "1С (UNF)" in beacons[1] and "Россия" in beacons[4], beacons

    # 8. Rotation is DISABLED by default in v3.2 (topics.txt stays active)
    rot_default = select_topics_for_weekday(cfg_dir / "topics_weekly_rotation.json", weekday_int=0)
    assert rot_default["enabled"] is False and rot_default["topics"] == [], rot_default
    rot_forced = select_topics_for_weekday(cfg_dir / "topics_weekly_rotation.json", weekday_int=5, ignore_enabled_flag=True)
    assert rot_forced["enabled"] is True and len(rot_forced["topics"]) > 0, rot_forced

    # 9. All query files are REST Search-safe (<= 4 OR, no paren-wrapped qualifiers) & compact (<= 18 total)
    total_q = 0
    for lane, meta in LANE_DEFAULTS.items():
        qs = load_query_lines(cfg_dir / meta["query_file"])
        assert len(qs) >= 3, (lane, qs)
        total_q += len(qs)
        for ql in qs:
            assert not (ql.startswith("(") and ("topic:" in ql or "language:" in ql)), ql
            assert ql.split().count("OR") <= 4, f"Too many ORs in {lane}: {ql}"
    assert total_q <= 18, f"Too many total search requests: {total_q}"

    q = build_search_query("topic:prepress", min_stars=3, lookback_days=30, today=dt.date(2026, 12, 20))
    assert "stars:>=3" in q and "pushed:>=2026-11-20" in q and "archived:false" in q, q

    norm = normalize_search_item(
        {"id": 1, "full_name": "a/b", "html_url": "https://github.com/a/b", "stargazers_count": 4},
        track="polygraphy",
    )
    assert norm["track"] == "polygraphy" and norm["stars"] == 4

    # 10. Fault-tolerance + cross-lane dedup: HTTP 422 on query #1 does not abort remaining queries;
    #     same repo across polygraphy + 1c kept as polygraphy
    calls = {"n": 0}
    def fake_fetcher(url, token):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(url, 422, "Unprocessable Entity", hdrs=None, fp=io.BytesIO(b""))
        return {"items": [{"id": 99, "full_name": "org/1c-poly-shared", "html_url": "https://github.com/org/1c-poly-shared", "stargazers_count": 12}]}

    merged = collect_all_bonus_lanes(config_dir=cfg_dir, pacing_seconds=0, fetcher=fake_fetcher)
    assert len(merged) == 1 and merged[0]["track"] == "polygraphy", merged
    assert calls["n"] == total_q, f"Expected {total_q} calls, got {calls['n']}"

    # 11. v3.3 Duet filters: Claude-only & macOS-only blocked; multi-AI (Gemini/ChatGPT/Kimi) & Windows pass
    v_claude = engine.evaluate({"full_name": "org/claude-skills", "description": "Skills pack for Claude Code and Anthropic", "topics": ["claude-code"]})
    assert not v_claude.allowed and v_claude.reason == "claude_only", v_claude

    v_mac = engine.evaluate({"full_name": "org/freefall", "description": "Voice + screen agent for macOS that works with any model", "topics": []})
    assert not v_mac.allowed and v_mac.reason == "macos_only", v_mac

    v_win_multi = engine.evaluate({"full_name": "org/opensky", "description": "OpenAI Skydive alternative for macOS, Windows and Linux with Gemini Live and Claude support", "topics": []})
    assert v_win_multi.allowed, v_win_multi
    assert detect_ai_ecosystem({"full_name": "moonshot/kimi-win", "description": "Kimi k2 desktop agent for Windows 11"}) == "kimi"

    v_ru_noise = engine.evaluate({"full_name": "stu/ru-diplom", "description": "Дипломная работа на Python", "topics": ["russian"]}, track="ru")
    assert not v_ru_noise.allowed and v_ru_noise.reason == "ru_noise", v_ru_noise

    # 12. Fast Timeout Circuit Breaker test: requests.Timeout trips circuit immediately without retry delay
    import requests as _req
    from src.llm.client import CascadeLLMClient
    assert CascadeLLMClient._should_trip_circuit(_req.Timeout("read timed out")) is True
    assert CascadeLLMClient._is_transient(_req.Timeout("read timed out")) is False

    print(f"ALL v3.2/v3.3 ADDON TESTS PASSED (12/12 groups; total isolated lane queries={total_q}).")


class TestV32Addon(unittest.TestCase):
    def test_v32_addon_suite(self) -> None:
        run_all()


if __name__ == "__main__":
    run_all()
