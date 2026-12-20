"""Sanitizes README and GitHub Issues text before sending to LLMs (-40..60% tokens)."""

from __future__ import annotations

import re

_BADGE_IMG_RE = re.compile(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)")
_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_BOT_LINE_RE = re.compile(
    r"(?i)^(signed-off-by:|co-authored-by:|<!--.*?-->|this issue has been automatically marked as stale).*$",
    re.MULTILINE,
)


def sanitize_readme(text: str, max_chars: int = 4200) -> str:
    if not text:
        return ""
    cleaned = _BADGE_IMG_RE.sub("", text)
    cleaned = _MD_IMG_RE.sub("", cleaned)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = _BOT_LINE_RE.sub("", cleaned)
    cleaned = _FENCED_CODE_RE.sub(
        lambda m: m.group(0) if len(m.group(0)) <= 400 else "[code block omitted]",
        cleaned,
    )
    cleaned = _MULTI_NEWLINE_RE.sub("\n\n", cleaned)
    cleaned = cleaned.strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rsplit(" ", 1)[0] + "…"
    return cleaned


def sanitize_issue_body(text: str, max_chars: int = 450) -> str:
    if not text:
        return ""
    cleaned = _FENCED_CODE_RE.sub("[log/code omitted]", text)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = _BOT_LINE_RE.sub("", cleaned)
    lines = []
    for line in cleaned.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith(("Traceback (most recent", 'File "', "at Object.", "at Module.")):
            continue
        lines.append(s)
    result = " ".join(lines)
    if len(result) > max_chars:
        result = result[:max_chars].rsplit(" ", 1)[0] + "…"
    return result
