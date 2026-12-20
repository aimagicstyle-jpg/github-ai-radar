"""CLI entrypoint for GitHub Actions and local testing (v3.0)."""

from __future__ import annotations

import argparse
import logging
import sys

from src.config import Settings
from src.delivery.telegram_channel import TelegramChannelDelivery
from src.llm.client import CascadeLLMClient
from src.services.radar_service import RadarService
from src.storage import JsonStorage


def main() -> int:
    parser = argparse.ArgumentParser(description="Personal GitHub AI Radar (Zero-Cost Edition v3.0)")
    parser.add_argument("--mode", choices=["daily", "weekly"], default="daily")
    parser.add_argument("--dry-run", action="store_true", help="Print output instead of sending to Telegram")
    parser.add_argument("--force", action="store_true", help="Ignore daily/weekly idempotency guard")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    settings = Settings.from_env()
    storage = JsonStorage(settings.data_dir)
    llm = CascadeLLMClient(settings.load_llm_cascade())
    delivery = TelegramChannelDelivery(
        bot_token=settings.telegram_bot_token,
        channel_id=settings.telegram_channel_id,
    )
    service = RadarService(settings=settings, storage=storage, llm=llm, delivery=delivery)

    if args.mode == "daily":
        sent = service.run_daily(dry_run=args.dry_run, force=args.force)
    else:
        sent = service.run_weekly(dry_run=args.dry_run, force=args.force)

    logging.info("Completed mode=%s dry_run=%s messages_sent=%d", args.mode, args.dry_run, sent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
