"""Telegram Bot API push delivery with 429/timeout retries, safe HTML splitting, and deep links."""

from __future__ import annotations

import html
import logging
import re
import time

import requests

logger = logging.getLogger(__name__)
TELEGRAM_MAX_LEN = 4096
SAFE_CHUNK_LEN = 3850

_A_TAG_RE = re.compile(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
_ANY_TAG_RE = re.compile(r"<[^>]+>")


def esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def html_to_link_preserving_plain(text: str) -> str:
    with_urls = _A_TAG_RE.sub(lambda m: f"{m.group(2)} ({m.group(1)})", text)
    return html.unescape(_ANY_TAG_RE.sub("", with_urls))


def build_channel_post_url(channel_id: str, message_id: int | None) -> str:
    if not channel_id or not message_id:
        return ""
    cid = channel_id.strip()
    if cid.startswith("-100") and cid[4:].isdigit():
        return f"https://t.me/c/{cid[4:]}/{message_id}"
    if cid.startswith("@"):
        return f"https://t.me/{cid[1:]}/{message_id}"
    return ""


def _safe_cut_index(line: str, max_len: int) -> int:
    cut = line.rfind(" ", 0, max_len)
    if cut <= max_len // 2:
        cut = max_len
    last_open = line.rfind("<", 0, cut)
    last_close = line.rfind(">", 0, cut)
    if last_open > last_close:
        cut = last_open
    return max(1, cut)


def split_html_message(text: str, max_len: int = SAFE_CHUNK_LEN) -> list[str]:
    text = text.strip()
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    paragraphs = text.split("\n\n")
    current = ""

    for para in paragraphs:
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= max_len:
            current = candidate
            continue

        if current:
            chunks.append(current)
            current = ""

        if len(para) <= max_len:
            current = para
        else:
            for line in para.splitlines():
                line_cand = f"{current}\n{line}" if current else line
                if len(line_cand) <= max_len:
                    current = line_cand
                else:
                    if current:
                        chunks.append(current)
                    while len(line) > max_len:
                        cut = _safe_cut_index(line, max_len)
                        chunks.append(line[:cut].rstrip())
                        line = line[cut:].lstrip()
                    current = line

    if current:
        chunks.append(current)

    return chunks


class TelegramChannelDelivery:
    def __init__(self, bot_token: str, channel_id: str) -> None:
        self.bot_token = bot_token
        self.channel_id = channel_id

    def send_post(
        self,
        text: str,
        *,
        silent: bool = False,
        dry_run: bool = False,
        reply_markup: dict | None = None,
    ) -> list[int]:
        message_ids: list[int] = []
        chunks = split_html_message(text)
        for idx, chunk in enumerate(chunks):
            chunk_silent = silent or (idx > 0)
            is_last = idx == len(chunks) - 1
            chunk_markup = reply_markup if is_last else None
            if dry_run:
                flag = "SILENT" if chunk_silent else "NOTIFY"
                print("=" * 60 + f" [{flag}]")
                print(chunk)
                if chunk_markup and "inline_keyboard" in chunk_markup:
                    btns = [
                        f"[{b.get('text')} -> {b.get('url')}]"
                        for row in chunk_markup["inline_keyboard"]
                        for b in row
                    ]
                    print("BUTTONS:", " ".join(btns))
                message_ids.append(1000 + len(message_ids))
                continue
            if chunk_markup is not None:
                msg_id = self._send_one(chunk, disable_notification=chunk_silent, reply_markup=chunk_markup)
            else:
                msg_id = self._send_one(chunk, disable_notification=chunk_silent)
            message_ids.append(msg_id)
            time.sleep(0.8)
        return message_ids

    def _post_with_retries(self, url: str, payload: dict, max_attempts: int = 3) -> requests.Response:
        last_exc: Exception | None = None
        for attempt in range(max_attempts):
            try:
                resp = requests.post(url, json=payload, timeout=20)
                if resp.status_code == 429:
                    retry_after = 5
                    try:
                        retry_after = int(resp.json().get("parameters", {}).get("retry_after", 5))
                    except Exception:
                        pass
                    wait = min(30, max(1, retry_after))
                    logger.warning("Telegram 429 rate limit; sleeping %ds (attempt %d)", wait, attempt + 1)
                    time.sleep(wait)
                    continue
                if resp.status_code >= 500 and attempt < max_attempts - 1:
                    time.sleep(2 * (attempt + 1))
                    continue
                return resp
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_exc = exc
                if attempt < max_attempts - 1:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise
        if last_exc:
            raise last_exc
        raise RuntimeError("Telegram sendMessage exhausted retries")

    def _send_one(
        self,
        text: str,
        disable_notification: bool = False,
        reply_markup: dict | None = None,
    ) -> int:
        if not self.bot_token or not self.channel_id:
            raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHANNEL_ID must be set")
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload: dict = {
            "chat_id": self.channel_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": disable_notification,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        resp = self._post_with_retries(url, payload)
        if not resp.ok:
            logger.warning("Telegram HTML rejected (%s), retrying with link-preserving plain text", resp.text[:200])
            plain = html_to_link_preserving_plain(text)
            fallback_payload: dict = {
                "chat_id": self.channel_id,
                "text": plain[:TELEGRAM_MAX_LEN],
                "disable_web_page_preview": True,
                "disable_notification": disable_notification,
            }
            if reply_markup:
                fallback_payload["reply_markup"] = reply_markup
            resp2 = self._post_with_retries(url, fallback_payload)
            resp2.raise_for_status()
            return int(resp2.json().get("result", {}).get("message_id", 0))
        return int(resp.json().get("result", {}).get("message_id", 0))
