"""
Standalone, zero-dependency filter module for Personal GitHub AI Radar (v3.2 addon).
Handles:
  1. Anti-exchange / trading / crypto filtering (preserves personal-finance / expense-tracker)
  2. Regional irrelevance filtering (Unicode script ratio + metadata-only contextual stoplist)
  3. Strict 1C target filtering: keeps ERP / KA / UNF / Polygraphy + generic 1C/BSL/AI/MCP,
     blocks coursework and explicitly blocks other 1C configs (ZUP, BP, DO, UT, Retail, UPP, etc.)
  4. Polygraphy & printing filtering: allows 1C:Polygraphy and standalone prepress/flexo/offset/PDF tools,
     blocks false positives (3D printing, thermal receipt printers, fingerprint, pretty-print)
  5. Optional weekday topic rotation loader (disabled by default in config/v32_settings.json)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

ONEC_NOISE_SUBSTRINGS = (
    "курсовая",
    "курсовой",
    "лабораторная",
    "лабораторный",
    "дипломная",
    "дипломный",
    "диплом ",
    "учебный проект",
    "учебная база",
    "test-task",
    "test task",
    "тестовое задание",
    "hello-world",
    "hello world",
)

# Target 1C configs explicitly wanted by the user
ONEC_TARGET_CONFIG_TAGS = ("erp", "ka", "unf", "polygraphy")

ONEC_TAG_PATTERNS: Dict[str, Tuple[str, ...]] = {
    "erp": (r"1[cс][:_\-\s]?erp\b", r"\berp\b"),
    "ka": (r"комплексн\w*\s+автоматизац", r"1[cс][:_\-\s]?ka\b", r"1[cс][:_\-\s]?ка\b", r"\bка\s*2\.?5\b"),
    "unf": (r"1[cс][:_\-\s]?unf\b", r"1[cс][:_\-\s]?унф\b", r"\bунф\s*3\.?0\b", r"управление\s+нашей\s+фирмой"),
    "polygraphy": (
        r"1[cс][:_\-\s]?полиграф",
        r"1[cс][:_\-\s]?polygraph",
        r"полиграф\w*",
        r"типограф\w*",
        r"флексопечать|флексограф|(?<![a-z])flexograph\w*|(?<![a-z])flexo(?![a-z])",
        r"prepress|допечатн\w*\s+подготовк",
        r"\bimposition\b|спуск\w*\s+полос",
        r"\bpreflight\b.*pdf|pdf.*\bpreflight\b",
        r"\bcmyk\b|\bpantone\b|цветоделен\w*|color[-\s]separation",
        r"offset[-\s]print\w*|офсетн\w*\s+печат",
        r"web[-\s]to[-\s]print",
    ),
    "mcp": (r"\bmcp\b", r"model-context-protocol"),
    "ai": (
        r"\bllm\b",
        r"\bclaude\b",
        r"\bgemini\b",
        r"\bcursor\b",
        r"\bagent\b",
        r"\bskill\b",
        r"\brag\b",
        r"(?<![a-z])ai(?![a-z])",
    ),
    "bsl": (r"\bbsl\b", r"1c[-\s]enterprise"),
    "onescript": (r"onescript", r"oscript"),
}

# Non-target 1C configs to reject when NONE of ERP / KA / UNF / Polygraphy are present
ONEC_EXCLUDED_CONFIG_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("zup", r"1[cс][:_\-\s]?зуп\b|1[cс][:_\-\s]?zup\b|\bзуп\s*3\b|\bзуп\s*2\b|зарплата\s+и\s+управление\s+персоналом"),
    ("bp", r"1[cс][:_\-\s]?бп\b|1[cс][:_\-\s]?bp\b|\bбп\s*3\.?0\b|\bбп\s*2\.?0\b|1[cс][:_\-\s]?бухгалтер|бухгалтерия\s+предприятия|1c[:_\-\s]?accounting"),
    ("do", r"1[cс][:_\-\s]?до\b|1[cс][:_\-\s]?документооборот|1c[:_\-\s]?document[-\s]management|\bдо\s*3\.?0\b|\bдо\s*2\.?1\b"),
    ("ut", r"1[cс][:_\-\s]?ут\b|\bут\s*11\b|\bут\s*10\.?3\b|управление\s+торговлей|1c[:_\-\s]?trade"),
    ("retail", r"1[cс][:_\-\s]?розница\b|1c[:_\-\s]?retail\b|\bрозница\s*3\.?0\b|\bрозница\s*2\.?3\b"),
    ("upp", r"1[cс][:_\-\s]?упп\b|1c[:_\-\s]?upp\b|управление\s+производственным\s+предприятием"),
    ("uh", r"1[cс][:_\-\s]?ух\b|управление\s+холдингом"),
    ("med", r"1[cс][:_\-\s]?медицина|1[cс][:_\-\s]?больница|1[cс][:_\-\s]?поликлиника"),
    ("gov", r"1[cс][:_\-\s]?бгу\b|1[cс][:_\-\s]?зкгу\b|бухгалтерия\s+государственного\s+учреждения"),
    ("gkh", r"1[cс][:_\-\s]?жкх\b|альфа[-\s]?авто"),
)

# False positives for polygraphy/printing searches (unless genuine commercial polygraphy tags are present)
POLYGRAPHY_FALSE_POSITIVE_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("3d-print", r"\b3d[-\s]?print\w*|\bfdm\b|\bklipper\b|\bmarlin\b|\bbambu\b|\bprusa\b|\bgcode\b|\bstl\b"),
    ("receipt-printer", r"thermal[-\s]?print\w*|receipt[-\s]?print\w*|esc/?pos|pos[-\s]?print\w*|термопринтер|чеков\w*\s+принтер"),
    ("code-print", r"pretty[-\s]?print\w*|print[-\s]?statement|fingerprint|blueprint"),
    ("photo-diy", r"3d[-\s]?model|octoprint|slicer|photo(?:\s+and\s+video)?\s+gallery|for\s+photographers"),
    (
        "web-ui-color",
        r"color[-\s]?picker|colour\s+palette|color\s+palette|starlight[-\s]?theme|flexoki|pacman\s+cache|"
        r"jetpack\s+compose|kotlin\s+multiplatform|manipulate\s+various\s+color|color\s+manipulations\s+and\s+conversions",
    ),
)

GENUINE_PRINT_PRODUCTION_RE = re.compile(
    r"1[cс][:_\-\s]?полиграф|1[cс][:_\-\s]?polygraph|полиграф|типограф|флексопечать|флексограф|flexograph|"
    r"flexo[-\s]?print|prepress|допечатн|\bimposition\b|спуск\w*\s+полос|\bpreflight\b|цветоделен|"
    r"color[-\s]separation|offset[-\s]print|офсетн|web[-\s]to[-\s]print|icc[-\s]?profile|pantone|"
    r"print\s+(?:production|workflow|shop|house)|печатн\w+\s+производств",
    re.IGNORECASE,
)

# Priority AI ecosystems (user focus: Gemini, ChatGPT/OpenAI, Kimi/Moonshot)
PRIORITY_ECOSYSTEM_PATTERNS: Dict[str, str] = {
    "gemini": r"\bgemini\b|google[-\s]?genai|ai[-\s]?studio",
    "chatgpt": r"\bchatgpt\b|\bopenai\b|\bskydive\b|realtime[-\s]?api|\bcodex\b",
    "kimi": r"\bkimi\b|\bmoonshot\b|kimi[-\s]?k2",
}

CLAUDE_ONLY_RE = re.compile(r"\bclaude\b|\banthropic\b|claude[-\s]?code", re.IGNORECASE)
CLAUDE_COEXIST_ALLOW_RE = re.compile(
    r"\bgemini\b|\bchatgpt\b|\bopenai\b|\bcodex\b|\bkimi\b|\bmoonshot\b|\bollama\b|\bopenrouter\b|multi[-\s]?model|any\s+model",
    re.IGNORECASE,
)

MACOS_ONLY_RE = re.compile(
    r"\bfor\s+macos\b|\bmacos[-\s]only\b|\bmacos\s+menu\s*bar\b|meta's\s+macos|\bapple\s+silicon\s+only\b|\bios[-\s]only\b|\bfor\s+ios\b",
    re.IGNORECASE,
)
WINDOWS_OR_CROSS_RE = re.compile(
    r"\bwindows\b|\bwin10\b|\bwin11\b|\bcross[-\s]platform\b|\bmulti[-\s]platform\b|\blinux\b|\bandroid\b",
    re.IGNORECASE,
)

WESTERN_HARDWARE_NOISE_RE = re.compile(
    r"\becho\s+show\b|\bamazon\s+echo\b|\bps5\b.*\bjailbreak\b|\bjailbreak\b.*\bps5\b|\b50\+\s+us/uk/au\b",
    re.IGNORECASE,
)

# Unicode ranges considered "foreign non-Latin / non-Cyrillic scripts"
FOREIGN_SCRIPT_RANGES = (
    (0x4E00, 0x9FFF),  # CJK Unified Ideographs
    (0x3400, 0x4DBF),  # CJK Extension A
    (0x3040, 0x309F),  # Hiragana
    (0x30A0, 0x30FF),  # Katakana
    (0xAC00, 0xD7AF),  # Hangul Syllables
    (0x0600, 0x06FF),  # Arabic
    (0x0900, 0x097F),  # Devanagari
    (0x0E00, 0x0E7F),  # Thai
    (0x0590, 0x05FF),  # Hebrew
)


@dataclass(frozen=True)
class FilterVerdict:
    allowed: bool
    reason: str = "ok"
    matched_term: Optional[str] = None
    onec_tags: Tuple[str, ...] = ()


def load_stoplist(path: Path) -> List[str]:
    """Load lowercase terms from a plain text file, ignoring blanks and # comments."""
    if not path.exists():
        return []
    terms: List[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for chunk in line.split(","):
            term = chunk.strip().lower()
            if term:
                terms.append(term)
    return list(dict.fromkeys(terms))


def _get_field(repo: Any, key: str, default: Any = "") -> Any:
    if isinstance(repo, dict):
        return repo.get(key, default)
    return getattr(repo, key, default)


def _extract_metadata_text(repo: Any) -> Tuple[str, List[str]]:
    name = str(_get_field(repo, "full_name") or _get_field(repo, "name") or "")
    description = str(_get_field(repo, "description") or "")
    raw_topics = _get_field(repo, "topics", []) or []
    topics = [str(t).strip().lower() for t in raw_topics if str(t).strip()]
    meta_text = f"{name} {description} {' '.join(topics)}".lower()
    return meta_text, topics


def _compile_term_pattern(term: str) -> re.Pattern[str]:
    escaped = re.escape(term)
    return re.compile(rf"(?<![a-z0-9а-яё]){escaped}(?![a-z0-9а-яё])", re.IGNORECASE)


def _match_any_term(text: str, topics: Sequence[str], terms: Sequence[str]) -> Optional[str]:
    topic_set = {t.lower() for t in topics}
    for term in terms:
        if term in topic_set:
            return term
        if _compile_term_pattern(term).search(text):
            return term
    return None


def _foreign_script_ratio(text: str) -> float:
    if not text:
        return 0.0
    total_alpha = 0
    foreign_alpha = 0
    for ch in text:
        if not ch.isalpha():
            continue
        code = ord(ch)
        total_alpha += 1
        for start, end in FOREIGN_SCRIPT_RANGES:
            if start <= code <= end:
                foreign_alpha += 1
                break
    return 0.0 if total_alpha == 0 else foreign_alpha / total_alpha


def has_english_readme_signal(readme_text: str) -> bool:
    if not readme_text:
        return False
    lower = readme_text[:4000].lower()
    markers = ("readme_en", "readme.en", "english version", "[english]", "## english", "in english")
    if any(m in lower for m in markers):
        return True
    ascii_letters = sum(1 for ch in readme_text[:2000] if "a" <= ch.lower() <= "z")
    return ascii_letters >= 400 and _foreign_script_ratio(readme_text[:2000]) < 0.25


def detect_onec_tags(repo: Any, readme_text: str = "") -> Tuple[str, ...]:
    meta_text, _ = _extract_metadata_text(repo)
    sample = f"{meta_text} {readme_text[:1500].lower()}"
    tags: List[str] = []
    for tag, patterns in ONEC_TAG_PATTERNS.items():
        if any(re.search(pat, sample, re.IGNORECASE) for pat in patterns):
            tags.append(tag)
    return tuple(tags)


def detect_ai_ecosystem(repo: Any, readme_text: str = "") -> str:
    meta_text, _ = _extract_metadata_text(repo)
    sample = f"{meta_text} {readme_text[:1200].lower()}"
    matched = [
        eco for eco, pat in PRIORITY_ECOSYSTEM_PATTERNS.items() if re.search(pat, sample, re.IGNORECASE)
    ]
    if len(matched) > 1:
        return "multi"
    return matched[0] if matched else ""


def _has_strong_polygraphy_signal(meta_text: str, readme_head: str = "") -> bool:
    sample = f"{meta_text} {readme_head[:1000].lower()}"
    return any(re.search(pat, sample, re.IGNORECASE) for pat in ONEC_TAG_PATTERNS["polygraphy"])


class TrackFilterEngine:
    """Reusable filter engine reading plain text stoplists from config/."""

    def __init__(
        self,
        config_dir: Path | str = DEFAULT_CONFIG_DIR,
        foreign_ratio_threshold: float = 0.28,
    ) -> None:
        self.config_dir = Path(config_dir)
        self.foreign_ratio_threshold = foreign_ratio_threshold
        self.exchange_terms = load_stoplist(self.config_dir / "exchange_stoplist.txt")
        self.regional_terms = load_stoplist(self.config_dir / "regional_stoplist.txt")

    def _check_foreign_and_regional(
        self,
        repo: Any,
        meta_text: str,
        topics: Sequence[str],
        readme_text: str,
        has_en_readme: bool,
    ) -> Optional[FilterVerdict]:
        matched_regional = _match_any_term(meta_text, topics, self.regional_terms)
        if matched_regional:
            return FilterVerdict(allowed=False, reason="regional_only", matched_term=matched_regional)

        en_available = has_en_readme or has_english_readme_signal(readme_text)
        if not en_available:
            desc = str(_get_field(repo, "description") or "")
            desc_ratio = _foreign_script_ratio(desc)
            if len(desc.strip()) >= 8 and desc_ratio >= self.foreign_ratio_threshold:
                return FilterVerdict(allowed=False, reason="foreign_script_desc", matched_term=f"{desc_ratio:.2f}")
            readme_head = readme_text[:2000]
            if len(readme_head.strip()) >= 120:
                rd_ratio = _foreign_script_ratio(readme_head)
                if rd_ratio >= self.foreign_ratio_threshold:
                    return FilterVerdict(allowed=False, reason="foreign_script_readme", matched_term=f"{rd_ratio:.2f}")
        return None

    def evaluate(
        self,
        repo: Any,
        readme_text: str = "",
        has_en_readme: bool = False,
        track: str = "global",
    ) -> FilterVerdict:
        meta_text, topics = _extract_metadata_text(repo)

        # 1. Exchange / trading / crypto ban (applies to ALL tracks)
        matched_exchange = _match_any_term(meta_text, topics, self.exchange_terms)
        if matched_exchange:
            return FilterVerdict(allowed=False, reason="exchange_noise", matched_term=matched_exchange)

        # 2. Strict 1C lane: ERP / KA / UNF / Polygraphy + generic 1C/BSL/AI/MCP only
        if track == "1c":
            for marker in ONEC_NOISE_SUBSTRINGS:
                if marker in meta_text:
                    return FilterVerdict(allowed=False, reason="onec_noise", matched_term=marker.strip())
            tags = detect_onec_tags(repo, readme_text)
            has_target = any(t in ONEC_TARGET_CONFIG_TAGS for t in tags)
            if not has_target:
                for cfg_code, cfg_pat in ONEC_EXCLUDED_CONFIG_PATTERNS:
                    if re.search(cfg_pat, meta_text, re.IGNORECASE):
                        return FilterVerdict(
                            allowed=False,
                            reason="onec_other_config",
                            matched_term=cfg_code,
                            onec_tags=tags,
                        )
            return FilterVerdict(allowed=True, reason="ok", onec_tags=tags)

        # 3. Polygraphy lane: allow 1C:Polygraphy and standalone commercial printing/prepress tools
        if track == "polygraphy":
            for marker in ONEC_NOISE_SUBSTRINGS:
                if marker in meta_text:
                    return FilterVerdict(allowed=False, reason="polygraphy_noise", matched_term=marker.strip())
            reg_verdict = self._check_foreign_and_regional(repo, meta_text, topics, readme_text, has_en_readme)
            if reg_verdict is not None:
                return reg_verdict
            tags = detect_onec_tags(repo, readme_text)
            combined_sample = f"{meta_text} {readme_text[:1000].lower()}"
            has_genuine_print = bool(GENUINE_PRINT_PRODUCTION_RE.search(combined_sample))

            for fp_label, fp_pat in POLYGRAPHY_FALSE_POSITIVE_PATTERNS:
                if re.search(fp_pat, meta_text, re.IGNORECASE) and not has_genuine_print:
                    return FilterVerdict(
                        allowed=False,
                        reason="polygraphy_false_positive",
                        matched_term=fp_label,
                        onec_tags=tags,
                    )

            # Reject homonyms (e.g. 'nroi/flexo' pacman cache) that have zero commercial printing context in description/topics/readme
            desc_and_topics = f"{str(_get_field(repo, 'description') or '')} {' '.join(topics)} {readme_text[:1000]}".lower()
            if not has_genuine_print and not re.search(r"\bcmyk\b|печат|print", desc_and_topics, re.IGNORECASE):
                return FilterVerdict(
                    allowed=False,
                    reason="polygraphy_false_positive",
                    matched_term="no_print_context",
                    onec_tags=tags,
                )

            if "polygraphy" not in tags:
                tags = ("polygraphy",) + tags
            return FilterVerdict(allowed=True, reason="ok", onec_tags=tags)

        # 4. Russian lane: cut coursework/test-tasks + foreign script spam tagged 'russian'
        if track == "ru":
            for marker in ONEC_NOISE_SUBSTRINGS:
                if marker in meta_text:
                    return FilterVerdict(allowed=False, reason="ru_noise", matched_term=marker.strip())
            if MACOS_ONLY_RE.search(meta_text) and not WINDOWS_OR_CROSS_RE.search(meta_text):
                return FilterVerdict(allowed=False, reason="macos_only")
            reg_verdict = self._check_foreign_and_regional(repo, meta_text, topics, readme_text, has_en_readme)
            if reg_verdict is not None:
                return reg_verdict

        # 5. Global lane: regional stoplist + foreign script (with Kimi grace) + no Claude-only / macOS-only / Western hardware
        if track == "global":
            is_kimi = bool(re.search(PRIORITY_ECOSYSTEM_PATTERNS["kimi"], meta_text, re.IGNORECASE))
            if CLAUDE_ONLY_RE.search(meta_text) and not CLAUDE_COEXIST_ALLOW_RE.search(meta_text):
                return FilterVerdict(allowed=False, reason="claude_only")
            if MACOS_ONLY_RE.search(meta_text) and not WINDOWS_OR_CROSS_RE.search(meta_text):
                return FilterVerdict(allowed=False, reason="macos_only")
            if WESTERN_HARDWARE_NOISE_RE.search(meta_text):
                return FilterVerdict(allowed=False, reason="western_hardware")
            if is_kimi:
                matched_regional = _match_any_term(meta_text, topics, self.regional_terms)
                if matched_regional:
                    return FilterVerdict(allowed=False, reason="regional_only", matched_term=matched_regional)
            else:
                reg_verdict = self._check_foreign_and_regional(repo, meta_text, topics, readme_text, has_en_readme)
                if reg_verdict is not None:
                    return reg_verdict

        return FilterVerdict(allowed=True, reason="ok", onec_tags=detect_onec_tags(repo, readme_text))


def select_topics_for_weekday(
    rotation_path: Path | str = DEFAULT_CONFIG_DIR / "topics_weekly_rotation.json",
    weekday_int: int = 0,
    ignore_enabled_flag: bool = False,
) -> Dict[str, Any]:
    """
    Returns rotation dict for weekday_int (0=Mon .. 5=Sat).
    Respects meta.enabled and v32_settings.json -> topic_rotation.use_weekly_rotation.
    """
    rot_file = Path(rotation_path)
    data = json.loads(rot_file.read_text(encoding="utf-8"))
    meta = data.get("meta", {})
    enabled = bool(meta.get("enabled", False))
    v32_path = rot_file.parent / "v32_settings.json"
    if not enabled and v32_path.exists():
        try:
            v32_data = json.loads(v32_path.read_text(encoding="utf-8"))
            enabled = bool(v32_data.get("topic_rotation", {}).get("use_weekly_rotation", False))
        except Exception:
            pass
    if not enabled and not ignore_enabled_flag:
        return {
            "enabled": False,
            "label": "Ротация отключена (активен config/topics.txt)",
            "topics": [],
            "fallback_to_global_if_empty": bool(meta.get("fallback_to_global_if_empty", True)),
            "daily_total_dossier_cap": int(meta.get("daily_total_dossier_cap", 14)),
        }
    day_cfg = data.get("days", {}).get(str(weekday_int))
    if not day_cfg:
        return {
            "enabled": True,
            "label": "Воскресенье — недельный дайджест",
            "topics": [],
            "fallback_to_global_if_empty": bool(meta.get("fallback_to_global_if_empty", True)),
            "daily_total_dossier_cap": int(meta.get("daily_total_dossier_cap", 14)),
        }
    return {
        "enabled": True,
        "label": day_cfg["label"],
        "topics": list(day_cfg["topics"]),
        "fallback_to_global_if_empty": bool(meta.get("fallback_to_global_if_empty", True)),
        "daily_total_dossier_cap": int(meta.get("daily_total_dossier_cap", 14)),
    }
