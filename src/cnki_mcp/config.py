"""Configuration for CNKI MCP browser automation."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

_TRUTHY_VALUES = {"1", "true", "yes", "on"}
_FALSY_VALUES = {"0", "false", "no", "off"}
_UNSET_STATE_FILE = Path("__cnki_default_state_sentinel__")


def _parse_bool_env(value: str | None, default: bool = False) -> bool:
    """Parse boolean environment variable string."""
    if value is None:
        return default
    normalized = value.strip().lower()
    if not normalized:
        return default
    if normalized in _TRUTHY_VALUES:
        return True
    if normalized in _FALSY_VALUES:
        return False
    return default


def _parse_int_env(value: str | None, default: int) -> int:
    """Parse positive integer environment variable string with fallback."""
    if value is None:
        return default
    stripped = value.strip()
    if not stripped:
        return default
    try:
        parsed = int(stripped)
        return parsed if parsed > 0 else default
    except ValueError:
        return default


def _parse_nonneg_int_env(value: str | None, default: int) -> int:
    """Parse non-negative integer environment variable string with fallback."""
    if value is None:
        return default
    stripped = value.strip()
    if not stripped:
        return default
    try:
        parsed = int(stripped)
        return parsed if parsed >= 0 else default
    except ValueError:
        return default


def has_gui_display() -> bool:
    """Return True if the current OS / environment provides a desktop GUI display."""
    if sys.platform in ("darwin", "win32"):
        return True
    return bool(
        (os.environ.get("DISPLAY") or "").strip()
        or (os.environ.get("WAYLAND_DISPLAY") or "").strip()
    )


@dataclass
class BrowserConfig:
    """Configuration options for CNKIBrowser."""

    headless: bool = True
    timeout: int = 60_000
    wait_after_search: int = 3_000
    captcha_timeout: int = 120_000
    auth_timeout: int = 110_000
    auth_cooldown: int = 120
    auto_auth: bool = True
    carsi_institution: str = ""
    browser_channel: str = "chrome"
    cookie_file: Path = field(default_factory=lambda: Path.home() / ".cnki_cookies.json")
    state_file: Path = field(default_factory=lambda: _UNSET_STATE_FILE)
    download_dir: Path = field(default_factory=lambda: Path.cwd() / "downloads")

    def __post_init__(self) -> None:
        if not isinstance(self.cookie_file, Path):
            self.cookie_file = Path(self.cookie_file)
        self.cookie_file = self.cookie_file.expanduser()

        default_cookie = Path.home() / ".cnki_cookies.json"
        if self.state_file == _UNSET_STATE_FILE:
            if self.cookie_file == default_cookie:
                self.state_file = Path.home() / ".cnki_state.json"
            else:
                suffix = self.cookie_file.suffix or ".json"
                self.state_file = self.cookie_file.with_name(
                    f"{self.cookie_file.stem}_state{suffix}"
                )
        else:
            if not isinstance(self.state_file, Path):
                self.state_file = Path(self.state_file)
            self.state_file = self.state_file.expanduser()

        if not isinstance(self.download_dir, Path):
            self.download_dir = Path(self.download_dir)
        self.download_dir = self.download_dir.expanduser()

    @staticmethod
    def has_gui_display() -> bool:
        """Return True if the current OS / environment provides a desktop GUI display."""
        return has_gui_display()

    @classmethod
    def from_env(cls, headed: bool | None = None) -> BrowserConfig:
        """Create BrowserConfig from environment variables.

        Environment variables read:
        - CNKI_HEADED: When truthy (1/true/yes/on), sets headless=False unless overridden by ``headed``.
        - CNKI_BROWSER_CHANNEL: Browser channel (default: "chrome").
        - CNKI_COOKIE_FILE: Cookie persistence file path (default: ~/.cnki_cookies.json).
        - CNKI_STATE_FILE: Full storage_state persistence path (default: ~/.cnki_state.json).
        - CNKI_AUTO_AUTH: Enable automatic GUI popup on login/captcha (default: True).
        - CNKI_AUTH_TIMEOUT: Single popup wait timeout in ms (default: 110000).
        - CNKI_AUTH_COOLDOWN: Cooldown in seconds after user dismisses login popup (default: 120, 0 disables).
        - CNKI_CARSI_ORG: Optional institution name on fsso.cnki.net to auto-select (e.g. "示例大学").
        - CNKI_DOWNLOAD_DIR: PDF download directory path (default: ./downloads).
        """
        if headed is not None:
            headless = not headed
        else:
            is_headed = _parse_bool_env(os.environ.get("CNKI_HEADED"), default=False)
            headless = not is_headed

        channel_env = os.environ.get("CNKI_BROWSER_CHANNEL", "").strip()
        browser_channel = channel_env if channel_env else "chrome"

        cookie_env = os.environ.get("CNKI_COOKIE_FILE", "").strip()
        cookie_file = (
            Path(cookie_env).expanduser() if cookie_env else Path.home() / ".cnki_cookies.json"
        )

        state_env = os.environ.get("CNKI_STATE_FILE", "").strip()
        state_file: Path = Path(state_env).expanduser() if state_env else _UNSET_STATE_FILE

        auto_auth = _parse_bool_env(os.environ.get("CNKI_AUTO_AUTH"), default=True)
        auth_timeout = _parse_int_env(os.environ.get("CNKI_AUTH_TIMEOUT"), default=110_000)
        auth_cooldown = _parse_nonneg_int_env(os.environ.get("CNKI_AUTH_COOLDOWN"), default=120)
        carsi_institution = os.environ.get("CNKI_CARSI_ORG", "").strip()

        download_env = os.environ.get("CNKI_DOWNLOAD_DIR", "").strip()
        download_dir = Path(download_env).expanduser() if download_env else Path.cwd() / "downloads"

        return cls(
            headless=headless,
            auth_timeout=auth_timeout,
            auth_cooldown=auth_cooldown,
            auto_auth=auto_auth,
            carsi_institution=carsi_institution,
            browser_channel=browser_channel,
            cookie_file=cookie_file,
            state_file=state_file,
            download_dir=download_dir,
        )
