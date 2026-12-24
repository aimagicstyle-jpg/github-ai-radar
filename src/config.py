"""Application configuration loaded from environment variables and config files."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


ROOT_DIR = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    root_dir: Path = ROOT_DIR
    data_dir: Path = field(default_factory=lambda: ROOT_DIR / "data")
    config_dir: Path = field(default_factory=lambda: ROOT_DIR / "config")
    prompts_dir: Path = field(default_factory=lambda: ROOT_DIR / "prompts")
    docs_dir: Path = field(default_factory=lambda: ROOT_DIR / "docs")

    telegram_bot_token: str = ""
    telegram_channel_id: str = ""
    github_token: str = ""
    gemini_api_key: str = ""
    openrouter_api_key: str = ""
    web_hub_url: str = ""
    enable_telegraph: bool = True

    min_quality_score: int = 7
    dedup_days: int = 30
    watchlist_rotation_days: int = 180
    min_readme_chars: int = 300
    snapshot_retention_days: int = 60
    history_retention_days: int = 180
    digests_retention_days: int = 90
    max_mainstream: int = 3
    max_personal: int = 3
    max_weekly_top: int = 10
    max_weekly_gems: int = 5
    llm_batch_size: int = 2
    github_username: str = ""

    @staticmethod
    def _infer_github_username() -> str:
        explicit = os.getenv("GITHUB_USERNAME", "").strip()
        if explicit:
            return explicit
        gh_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
        if "/" in gh_repo:
            return gh_repo.split("/", 1)[0].strip()
        return ""

    @staticmethod
    def _infer_github_pages_url() -> str:
        explicit = os.getenv("RADAR_WEB_URL", "").strip().rstrip("/")
        if explicit:
            return explicit
        gh_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
        if "/" in gh_repo:
            owner, repo = gh_repo.split("/", 1)
            owner_l = owner.lower()
            if repo.lower() == f"{owner_l}.github.io":
                return f"https://{owner_l}.github.io"
            return f"https://{owner_l}.github.io/{repo}"
        return ""

    @classmethod
    def from_env(cls, root_dir: Path | None = None) -> "Settings":
        base = root_dir or ROOT_DIR
        tg_flag = os.getenv("ENABLE_TELEGRAPH", "true").strip().lower() not in {"0", "false", "no"}
        return cls(
            root_dir=base,
            data_dir=base / "data",
            config_dir=base / "config",
            prompts_dir=base / "prompts",
            docs_dir=base / "docs",
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_channel_id=os.getenv("TELEGRAM_CHANNEL_ID", "").strip(),
            github_token=os.getenv("GITHUB_TOKEN", "").strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            openrouter_api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
            web_hub_url=cls._infer_github_pages_url(),
            github_username=cls._infer_github_username(),
            enable_telegraph=tg_flag,
            min_quality_score=int(os.getenv("MIN_QUALITY_SCORE", "7")),
            dedup_days=int(os.getenv("DEDUP_DAYS", "30")),
            min_readme_chars=int(os.getenv("MIN_README_CHARS", "300")),
            snapshot_retention_days=int(os.getenv("SNAPSHOT_RETENTION_DAYS", "60")),
        )

    def load_llm_cascade(self) -> dict[str, Any]:
        cascade_path = self.config_dir / "llm_cascade.json"
        return json.loads(cascade_path.read_text(encoding="utf-8"))

    def load_prompt(self, name: str) -> str:
        prompt_path = self.prompts_dir / name
        return prompt_path.read_text(encoding="utf-8").strip()
