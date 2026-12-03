"""Shared text normalization and Playwright page safety helpers."""

from __future__ import annotations

import asyncio
import re
from contextlib import suppress
from typing import Any

__all__ = [
    "clean_text",
    "close_page_quietly",
    "ensure_no_captcha",
    "is_page_closed",
]

_WHITESPACE_RE = re.compile(r"\s+")


def clean_text(text: str | None) -> str:
    """Collapse internal whitespace into single spaces and strip ends."""
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", text).strip()


def is_page_closed(page: Any) -> bool:
    """Safely check ``page.is_closed()`` without creating unawaited mock coroutines."""
    fn = getattr(page, "is_closed", None)
    if fn is None or asyncio.iscoroutinefunction(fn):
        return False
    try:
        result = fn()
        if asyncio.iscoroutine(result):
            result.close()
            return False
        return bool(result)
    except Exception:
        return True


async def close_page_quietly(page: Any) -> None:
    """Close a Playwright Page if still open, suppressing cleanup errors."""
    if page is None or is_page_closed(page):
        return
    close_fn = getattr(page, "close", None)
    if callable(close_fn):
        with suppress(Exception):
            await close_fn()


async def ensure_no_captcha(
    browser: Any,
    page: Any,
    captcha_error_cls: type[Exception],
) -> None:
    """Check whether CNKI triggered a CAPTCHA on ``page`` and raise or wait accordingly."""
    if hasattr(browser, "check_captcha") and await browser.check_captcha(page):
        if browser.config.headless:
            raise captcha_error_cls()
        if hasattr(browser, "_wait_for_captcha_resolution"):
            await browser._wait_for_captcha_resolution(page)
