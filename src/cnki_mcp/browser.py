"""Playwright browser manager, storage_state persistence, and lazy human auth for CNKI."""

from __future__ import annotations

import asyncio
import inspect
import logging
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    async_playwright,
)

from .config import BrowserConfig
from .session import (
    CARSI_AUTH_URL,
    DEFAULT_AUTH_URL,
    DEFAULT_CAPTCHA_MESSAGE,
    DEFAULT_LOGIN_MESSAGE,
    DEFAULT_POST_ORIGIN,
    DEFAULT_POST_REFERER,
    HTTP_403_CAPTCHA_MESSAGE,
    IP_LOGIN_URL,
    STALE_LOGIN_COOKIE_NAMES as _STALE_LOGIN_COOKIE_NAMES,
    build_local_storage_init_script as _build_local_storage_init_script,
    build_user_agent as _build_user_agent,
    extract_403_captcha_url as _extract_403_captcha_url,
    extract_context_state as _extract_context_state,
    get_active_popup_page as _get_active_popup_page,
    has_cnki_login_cookie as _has_cnki_login_cookie,
    load_cookie_list as _load_cookie_list,
    load_valid_storage_state as _load_valid_storage_state,
    summarize_cnki_cookies as _summarize_cnki_cookies,
    tilde_path as _tilde_path,
    write_json_0600 as _write_json_0600,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CARSI_AUTH_URL",
    "DEFAULT_AUTH_URL",
    "IP_LOGIN_URL",
    "CNKIBrowser",
    "CaptchaRequiredError",
    "LoginRequiredError",
    "close_browser",
    "get_browser",
    "get_cnki_status",
]

_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-dev-shm-usage",
]

_STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => false });
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en'] });
if (navigator.userAgent && navigator.userAgent.includes('HeadlessChrome/')) {
  const cleanUA = navigator.userAgent.replace('HeadlessChrome/', 'Chrome/');
  Object.defineProperty(navigator, 'userAgent', { get: () => cleanUA });
}
window.chrome = window.chrome || { runtime: {} };
delete window.__playwright;
delete window.__pw_manual;
"""

_CAPTCHA_CHECK_JS = """
() => {
  const title = (document.title || '').trim();
  if (title.includes('知网节超时验证') || title.toLowerCase() === 'captcha') {
    return true;
  }
  const tcaptcha = document.querySelector('#tcaptcha_transform_dy');
  if (tcaptcha) {
    const style = window.getComputedStyle(tcaptcha);
    const rect = tcaptcha.getBoundingClientRect();
    if (style.display !== 'none' && style.visibility !== 'hidden' && rect.top >= 0) {
      return true;
    }
  }
  const bodyText = document.body ? (document.body.innerText || '') : '';
  if (bodyText.includes('知网节超时验证') || bodyText.includes('请依次单击')) {
    return true;
  }
  if (bodyText.includes('拖动下方拼图完成验证')) {
    if (tcaptcha && tcaptcha.getBoundingClientRect().top < 0) {
      const visibleText = bodyText.replace(tcaptcha.innerText || '', '');
      return visibleText.includes('拖动下方拼图完成验证');
    }
    return true;
  }
  return false;
}
"""

_LOGIN_DOM_CHECK_JS = """
() => {
  const selectors = [
    '#Ecp_loginShowName',
    '#Ecp_loginShowName1',
    '.login-user',
    '.ecp_login-user',
    '#Ecp_loginOut',
    'a[id*="loginOut"]',
    'a[href*="logout"]'
  ];
  for (const sel of selectors) {
    const el = document.querySelector(sel);
    if (el && (el.innerText || el.textContent || '').trim()) {
      return true;
    }
  }
  const bodyText = document.body ? (document.body.innerText || '') : '';
  if (
    bodyText.includes('退出登录') ||
    bodyText.includes('安全退出') ||
    bodyText.includes('退出账号')
  ) {
    return true;
  }
  return false;
}
"""

_IP_LOGIN_CLICK_JS = """
() => {
  const btn = document.querySelector(
    'button.ecp_IPLogin, .ecp_IPLogin, #Ecp_Button2, #Button2, input[value*="IP登录"], a[id*="IPLogin"], [onclick*="IPLogin"]'
  );
  if (btn) {
    btn.click();
    return true;
  }
  return false;
}
"""

_SELECT_CARSI_ORG_JS = """
(orgName) => {
  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
  const target = norm(orgName);
  if (!target) return '';
  const links = Array.from(
    document.querySelectorAll('a[href*="Shibboleth.sso/Login"], a[href*="entityID="]')
  );
  const exact = links.find((a) => norm(a.innerText || a.textContent) === target);
  const matched = exact || links.find((a) => norm(a.innerText || a.textContent).includes(target));
  if (matched && matched.href) {
    return matched.href;
  }
  const input = document.querySelector('input#o, input[placeholder*="汉字"]');
  if (input) {
    input.value = orgName;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('keyup', { bubbles: true }));
  }
  return '';
}
"""


class CaptchaRequiredError(RuntimeError):
    """Raised when CNKI triggers a security / slider CAPTCHA in headless mode."""

    def __init__(self, message: str = DEFAULT_CAPTCHA_MESSAGE) -> None:
        super().__init__(message)


class LoginRequiredError(RuntimeError):
    """Raised when CNKI requires institutional / CARSI login."""

    def __init__(self, message: str = DEFAULT_LOGIN_MESSAGE) -> None:
        super().__init__(message)


class CNKIBrowser:
    """Manages Playwright browser lifecycle, storage_state, and lazy human auth for CNKI."""

    def __init__(self, config: BrowserConfig | None = None) -> None:
        self.config: BrowserConfig = config if config is not None else BrowserConfig.from_env()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._headed: bool = not self.config.headless
        self._lock = asyncio.Lock()
        self._auth_lock = asyncio.Lock()
        self._login_dismissed_until: float = 0.0

    def is_connected(self) -> bool:
        """Return True if the underlying browser and context are active."""
        if self._browser is None or self._context is None:
            return False
        try:
            return bool(self._browser.is_connected())
        except Exception:
            return False

    def can_auto_popup(self) -> bool:
        """当 config.auto_auth 为 True 且当前机器存在桌面图形界面时返回 True。"""
        return bool(self.config.auto_auth and self.config.has_gui_display())

    async def _launch_chromium(self, pw: Playwright, *, headless: bool) -> Browser:
        """Launch Chromium preferring configured browser_channel with default fallback."""
        channel = (self.config.browser_channel or "").strip()
        if channel:
            try:
                return await pw.chromium.launch(
                    headless=headless,
                    channel=channel,
                    args=_LAUNCH_ARGS,
                )
            except Exception as exc:
                logger.warning(
                    "Browser channel %r unavailable (%s); falling back to default chromium",
                    channel,
                    type(exc).__name__,
                )
        return await pw.chromium.launch(
            headless=headless,
            args=_LAUNCH_ARGS,
        )

    async def start(self, headed: bool | None = None) -> None:
        """Launch the Playwright browser, configure stealth context, and restore session state."""
        use_headed = headed if headed is not None else (not self.config.headless)

        if self.is_connected():
            if use_headed == self._headed:
                return
            await self.stop()
        elif self._playwright is not None or self._browser is not None or self._context is not None:
            await self._cleanup_resources()

        self._headed = use_headed
        self.config.headless = not use_headed

        self._playwright = await async_playwright().start()
        try:
            self._browser = await self._launch_chromium(
                self._playwright,
                headless=not use_headed,
            )

            state_data = _load_valid_storage_state(self.config.state_file)
            context_kwargs: dict[str, Any] = {
                "viewport": {"width": 1280, "height": 800},
                "locale": "zh-CN",
                "accept_downloads": True,
            }
            user_agent = _build_user_agent(self._browser)
            if user_agent:
                context_kwargs["user_agent"] = user_agent
            if state_data is not None:
                context_kwargs["storage_state"] = state_data

            self._context = await self._browser.new_context(**context_kwargs)
            await self._context.add_init_script(_STEALTH_INIT_SCRIPT)
            if state_data is None:
                await self.load_cookies()
                if not self.config.state_file.exists():
                    migrated_cookies = _load_cookie_list(self.config.cookie_file)
                    if migrated_cookies:
                        try:
                            _write_json_0600(
                                self.config.state_file,
                                {"cookies": migrated_cookies, "origins": []},
                            )
                        except Exception:
                            pass
        except Exception:
            await self._cleanup_resources()
            raise

    async def _cleanup_resources(self) -> None:
        """Close context, browser, and playwright driver without raising."""
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None

        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None

        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    async def stop(self) -> None:
        """Persist session state and shut down the browser and Playwright instance."""
        await self.save_cookies()
        await self._cleanup_resources()

    @asynccontextmanager
    async def page_session(self) -> AsyncIterator[Page]:
        """Ensure browser is running, yield a fresh Page, and close + save state on exit."""
        if not self.is_connected():
            async with self._lock:
                if not self.is_connected():
                    await self.start()

        if self._context is None:
            raise RuntimeError("Browser context failed to initialize")

        page = await self._context.new_page()
        try:
            yield page
        finally:
            try:
                await page.close()
            except Exception:
                pass
            await self.save_cookies()

    async def check_captcha(self, page: Page) -> bool:
        """Detect whether CNKI security verification / slider CAPTCHA is active.

        Checks:
        1. URL contains ``verify`` or ``captcha`` (case-insensitive).
        2. Document ``<title>`` or visible text contains ``"知网节超时验证"`` (or title ``"captcha"``).
        3. ``#tcaptcha_transform_dy`` is visible on screen (``getBoundingClientRect().top >= 0``;
           note Tencent SDK preloads it off-screen at ``top: -1000000px``).
        4. Visible page text contains ``"拖动下方拼图完成验证"``.
        """
        url_lower = (page.url or "").lower()
        if "verify" in url_lower or "captcha" in url_lower:
            return True

        try:
            detected = await page.evaluate(_CAPTCHA_CHECK_JS)
            return bool(detected)
        except Exception:
            return False

    async def _check_login_succeeded(
        self,
        popup_context: BrowserContext,
        active_page: Page,
    ) -> bool:
        """Verify institutional / personal CNKI login completion in popup browser."""
        try:
            cookies = await popup_context.cookies()
        except Exception:
            return False

        if not isinstance(cookies, list) or not _has_cnki_login_cookie(cookies):
            return False

        current_url = str(getattr(active_page, "url", "") or "").strip()
        if not current_url:
            return False

        parsed = urlparse(current_url)
        host = (parsed.hostname or "").lower()
        if not (host == "cnki.net" or host.endswith(".cnki.net")):
            return False
        if host.startswith("idp.") or ".idp." in host:
            return False

        dom_logged_in = False
        try:
            dom_logged_in = bool(await active_page.evaluate(_LOGIN_DOM_CHECK_JS))
        except Exception:
            dom_logged_in = False

        if dom_logged_in:
            return True

        # Exclude unredirected fsso.cnki.net landing page or login form page unless DOM confirms login
        return host not in ("fsso.cnki.net", "login.cnki.net")

    async def _send_desktop_notification(self, message: str) -> None:
        """Send non-blocking desktop notification on macOS, ignoring any errors."""
        if sys.platform != "darwin":
            return
        safe_msg = message.replace("\\", "\\\\").replace('"', '\\"')
        apple_script = f'display notification "{safe_msg}" with title "cnki-mcp"'
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "osascript",
                "-e",
                apple_script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except Exception:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass

    async def _auto_select_carsi_institution(self, page: Page) -> None:
        """Auto-navigate to configured CARSI institution IdP page when on fsso.cnki.net."""
        org_name = (getattr(self.config, "carsi_institution", "") or "").strip()
        if not org_name:
            return
        current_url = str(getattr(page, "url", "") or "").strip()
        host = (urlparse(current_url).hostname or "").lower()
        if host and host != "fsso.cnki.net":
            return
        try:
            sso_href = await page.evaluate(_SELECT_CARSI_ORG_JS, org_name)
            if isinstance(sso_href, str) and sso_href.strip():
                await page.goto(
                    sso_href.strip(),
                    timeout=self.config.timeout,
                    wait_until="domcontentloaded",
                )
        except Exception as exc:
            logger.debug(
                "Could not auto-select CARSI institution %r (%s)",
                org_name,
                type(exc).__name__,
            )

    async def try_silent_ip_login(self, target_url: str | None = None) -> bool:
        """Attempt silent headless CNKI IP-login after clearing stale login/gate cookies.

        CNKI skips automatic IP authentication when ``Ecp_notFirstLogin`` or an expired
        ``LID`` cookie remains in ``storage_state``. Clearing those stale cookies and
        triggering ``ecp_IPLogin`` allows campus / campus-VPN sessions to silently obtain
        fresh institutional cookies without popping up a CARSI window, while genuinely
        off-campus networks cleanly return ``False``.
        """
        if not self.is_connected():
            async with self._lock:
                if not self.is_connected():
                    await self.start()

        if self._context is None:
            return False

        probe_url = (target_url or "").strip() or IP_LOGIN_URL

        async with self._auth_lock:
            if self._context is None:
                return False

            try:
                existing_cookies = await self._context.cookies()
                if isinstance(existing_cookies, list):
                    kept_cookies = [
                        c
                        for c in existing_cookies
                        if isinstance(c, dict)
                        and str(c.get("name") or "") not in _STALE_LOGIN_COOKIE_NAMES
                    ]
                    clear_fn = getattr(self._context, "clear_cookies", None)
                    if callable(clear_fn):
                        maybe_clear = clear_fn()
                        if inspect.isawaitable(maybe_clear):
                            await maybe_clear
                        if kept_cookies:
                            await self._context.add_cookies(kept_cookies)
            except Exception as exc:
                logger.debug(
                    "Could not purge stale login cookies before IP login (%s)",
                    type(exc).__name__,
                )

            probe_page: Page | None = None
            try:
                probe_page = await self._context.new_page()
                await probe_page.goto(
                    probe_url,
                    timeout=min(self.config.timeout, 30_000),
                    wait_until="domcontentloaded",
                )
                await probe_page.wait_for_timeout(1200)

                if await self.check_captcha(probe_page):
                    await self._resolve_captcha_on_page(probe_page, probe_url)
                    await probe_page.wait_for_timeout(800)

                cookies = await self._context.cookies()
                if not (isinstance(cookies, list) and _has_cnki_login_cookie(cookies)):
                    clicked = False
                    try:
                        clicked = bool(await probe_page.evaluate(_IP_LOGIN_CLICK_JS))
                    except Exception:
                        clicked = False
                    if clicked:
                        await probe_page.wait_for_timeout(2000)
                        cookies = await self._context.cookies()

                succeeded = isinstance(cookies, list) and _has_cnki_login_cookie(cookies)
                if succeeded:
                    self._login_dismissed_until = 0.0
                await self.save_cookies()
                return succeeded
            except CaptchaRequiredError:
                raise
            except Exception as exc:
                logger.debug(
                    "Silent headless IP login probe failed (%s)",
                    type(exc).__name__,
                )
                return False
            finally:
                if probe_page is not None:
                    try:
                        await probe_page.close()
                    except Exception:
                        pass

    async def get_status(self, *, probe: bool = False) -> dict[str, Any]:
        """Inspect CNKI network & authentication status safely without exposing secret cookie values.

        - ``probe=False`` (default): zero network requests; reads in-memory BrowserContext cookies
          if running, otherwise reads persisted ``state_file`` / ``cookie_file``.
        - ``probe=True``: opens an isolated clean ``BrowserContext`` against ``IP_LOGIN_URL`` to
          verify whether CNKI authorizes the current egress IP as a campus/institutional network,
          syncing fresh institutional cookies on success while preserving any existing off-campus
          CARSI session on failure.
        """
        cooldown_rem = max(0, round(self._login_dismissed_until - time.monotonic()))

        if not probe:
            cookies: list[dict[str, Any]] = []
            if self.is_connected() and self._context is not None:
                try:
                    raw_cookies = await self._context.cookies()
                    if isinstance(raw_cookies, list):
                        cookies = [c for c in raw_cookies if isinstance(c, dict)]
                except Exception:
                    cookies = []
            else:
                state_data = _load_valid_storage_state(self.config.state_file)
                if state_data is not None:
                    cookies = [c for c in state_data.get("cookies", []) if isinstance(c, dict)]
                else:
                    cookies = _load_cookie_list(self.config.cookie_file)

            summary = _summarize_cnki_cookies(cookies)
            return {
                "probed": False,
                "campus_ip_authorized": None,
                "network_mode": (
                    "authenticated_cached" if summary["logged_in"] else "unknown_not_probed"
                ),
                "logged_in": summary["logged_in"],
                "institution": summary["institution"],
                "user_type": summary["user_type"],
                "cnki_client_ip": summary["cnki_client_ip"],
                "browser_running": self.is_connected(),
                "state_file": _tilde_path(self.config.state_file),
                "state_file_exists": self.config.state_file.exists(),
                "cookie_count": len(cookies),
                "auto_auth": bool(self.config.auto_auth),
                "carsi_institution": (self.config.carsi_institution or "").strip(),
                "login_cooldown_remaining_sec": cooldown_rem,
            }

        if not self.is_connected():
            async with self._lock:
                if not self.is_connected():
                    await self.start()

        if self._browser is None or self._context is None:
            raise RuntimeError("Browser failed to initialize for CNKI status probe")

        campus_ip_authorized = False
        probe_cookies: list[dict[str, Any]] = []
        probe_ctx: BrowserContext | None = None
        probe_page: Page | None = None

        async with self._auth_lock:
            try:
                ctx_kwargs: dict[str, Any] = {
                    "viewport": {"width": 1280, "height": 800},
                    "locale": "zh-CN",
                }
                ua = _build_user_agent(self._browser)
                if ua:
                    ctx_kwargs["user_agent"] = ua
                probe_ctx = await self._browser.new_context(**ctx_kwargs)
                await probe_ctx.add_init_script(_STEALTH_INIT_SCRIPT)
                probe_page = await probe_ctx.new_page()
                await probe_page.goto(
                    IP_LOGIN_URL,
                    timeout=min(self.config.timeout, 30_000),
                    wait_until="domcontentloaded",
                )
                await probe_page.wait_for_timeout(1200)

                raw_probe_cookies = await probe_ctx.cookies()
                if isinstance(raw_probe_cookies, list):
                    probe_cookies = [c for c in raw_probe_cookies if isinstance(c, dict)]

                if not _has_cnki_login_cookie(probe_cookies):
                    clicked = False
                    try:
                        clicked = bool(await probe_page.evaluate(_IP_LOGIN_CLICK_JS))
                    except Exception:
                        clicked = False
                    if clicked:
                        await probe_page.wait_for_timeout(2000)
                        raw_probe_cookies = await probe_ctx.cookies()
                        if isinstance(raw_probe_cookies, list):
                            probe_cookies = [c for c in raw_probe_cookies if isinstance(c, dict)]

                campus_ip_authorized = _has_cnki_login_cookie(probe_cookies)
                if campus_ip_authorized and self._context is not None:
                    self._login_dismissed_until = 0.0
                    try:
                        existing = await self._context.cookies()
                        if isinstance(existing, list):
                            kept = [
                                c
                                for c in existing
                                if isinstance(c, dict)
                                and str(c.get("name") or "") not in _STALE_LOGIN_COOKIE_NAMES
                            ]
                            clear_fn = getattr(self._context, "clear_cookies", None)
                            if callable(clear_fn):
                                maybe_clear = clear_fn()
                                if inspect.isawaitable(maybe_clear):
                                    await maybe_clear
                                if kept:
                                    await self._context.add_cookies(kept)
                        await self._context.add_cookies(probe_cookies)
                        await self.save_cookies()
                    except Exception as exc:
                        logger.debug(
                            "Could not sync campus probe cookies into main context (%s)",
                            type(exc).__name__,
                        )
            except Exception as exc:
                logger.debug("CNKI live status probe failed (%s)", type(exc).__name__)
            finally:
                if probe_page is not None:
                    try:
                        await probe_page.close()
                    except Exception:
                        pass
                if probe_ctx is not None:
                    try:
                        await probe_ctx.close()
                    except Exception:
                        pass

        active_cookies: list[dict[str, Any]] = []
        if self._context is not None:
            try:
                raw_active = await self._context.cookies()
                if isinstance(raw_active, list):
                    active_cookies = [c for c in raw_active if isinstance(c, dict)]
            except Exception:
                active_cookies = []

        summary = _summarize_cnki_cookies(active_cookies)
        probe_summary = _summarize_cnki_cookies(probe_cookies)
        cooldown_after = max(0, round(self._login_dismissed_until - time.monotonic()))

        if campus_ip_authorized:
            network_mode = "campus_ip"
        elif summary["logged_in"]:
            network_mode = "off_campus_authenticated"
        else:
            network_mode = "off_campus_unauthenticated"

        return {
            "probed": True,
            "campus_ip_authorized": campus_ip_authorized,
            "network_mode": network_mode,
            "logged_in": summary["logged_in"],
            "institution": summary["institution"] or probe_summary["institution"],
            "user_type": summary["user_type"] or probe_summary["user_type"],
            "cnki_client_ip": summary["cnki_client_ip"] or probe_summary["cnki_client_ip"],
            "browser_running": self.is_connected(),
            "state_file": _tilde_path(self.config.state_file),
            "state_file_exists": self.config.state_file.exists(),
            "cookie_count": len(active_cookies),
            "auto_auth": bool(self.config.auto_auth),
            "carsi_institution": (self.config.carsi_institution or "").strip(),
            "login_cooldown_remaining_sec": cooldown_after,
        }

    async def request_human_auth(
        self,
        reason: str = "login",
        target_url: str | None = None,
    ) -> bool:
        """Open a temporary visible browser window for human login or slider CAPTCHA."""
        if not self.can_auto_popup():
            return False

        norm_reason = "captcha" if reason == "captcha" else "login"
        cooldown_sec = getattr(self.config, "auth_cooldown", 0)
        if (
            norm_reason == "login"
            and cooldown_sec > 0
            and time.monotonic() < self._login_dismissed_until
        ):
            return False

        async with self._auth_lock:
            if not self.can_auto_popup():
                return False
            if (
                norm_reason == "login"
                and cooldown_sec > 0
                and time.monotonic() < self._login_dismissed_until
            ):
                return False

            if norm_reason == "captcha":
                open_url = (target_url or "").strip() or DEFAULT_AUTH_URL
                desktop_msg = "知网触发滑块安全验证，请在弹出的浏览器窗口中完成验证"
                stderr_msg = (
                    f"CNKI 触发安全验证，已在弹出窗口打开：{open_url}\n"
                    "请在窗口中完成滑块验证，验证通过后将自动继续..."
                )
            else:
                open_url = (target_url or "").strip() or CARSI_AUTH_URL
                org_label = (getattr(self.config, "carsi_institution", "") or "").strip()
                if org_label:
                    desktop_msg = f"非校园网环境，请在弹出窗口完成{org_label}扫码/统一认证登录"
                    stderr_msg = (
                        f"检测到非校园网环境（静默 IP 登录未授权），正在打开 {org_label} CARSI 认证：{open_url}\n"
                        "请在弹出窗口中扫码或登录，认证成功后将自动续传..."
                    )
                else:
                    desktop_msg = "请在弹出的浏览器窗口中完成高校 CARSI 或知网机构账号登录"
                    stderr_msg = (
                        f"检测到非校园网或未登录知网机构账号，已打开认证入口：{open_url}\n"
                        "请在弹出窗口中完成高校 CARSI / 机构账号登录，登录成功后将自动续传..."
                    )

            self._notify(stderr_msg)
            await self._send_desktop_notification(desktop_msg)

            if self._context is not None:
                await self.save_cookies()

            popup_pw: Playwright | None = None
            popup_browser: Browser | None = None
            popup_context: BrowserContext | None = None
            authenticated = False

            try:
                popup_pw = await async_playwright().start()
                popup_browser = await self._launch_chromium(popup_pw, headless=False)

                state_data = _load_valid_storage_state(self.config.state_file)
                ctx_kwargs: dict[str, Any] = {
                    "viewport": {"width": 1280, "height": 800},
                    "locale": "zh-CN",
                    "accept_downloads": True,
                }
                ua = _build_user_agent(popup_browser)
                if ua:
                    ctx_kwargs["user_agent"] = ua
                if state_data is not None:
                    ctx_kwargs["storage_state"] = state_data

                popup_context = await popup_browser.new_context(**ctx_kwargs)
                await popup_context.add_init_script(_STEALTH_INIT_SCRIPT)
                if state_data is None:
                    legacy_cookies = _load_cookie_list(self.config.cookie_file)
                    if legacy_cookies:
                        try:
                            await popup_context.add_cookies(legacy_cookies)
                        except Exception:
                            pass

                popup_page = await popup_context.new_page()
                try:
                    await popup_page.goto(
                        open_url,
                        timeout=self.config.timeout,
                        wait_until="domcontentloaded",
                    )
                    if norm_reason == "login" and not (target_url or "").strip():
                        await self._auto_select_carsi_institution(popup_page)
                except Exception:
                    if (
                        not popup_browser.is_connected()
                        or _get_active_popup_page(popup_context, popup_page) is None
                    ):
                        if norm_reason == "login" and cooldown_sec > 0:
                            self._login_dismissed_until = time.monotonic() + float(cooldown_sec)
                        return False

                deadline = time.monotonic() + (self.config.auth_timeout / 1000.0)
                captcha_clear_streak = 0

                while time.monotonic() < deadline:
                    if not popup_browser.is_connected():
                        break
                    active_page = _get_active_popup_page(popup_context, popup_page)
                    if active_page is None:
                        break

                    t0 = time.monotonic()
                    try:
                        await active_page.wait_for_timeout(1000)
                    except Exception:
                        pass
                    elapsed = time.monotonic() - t0
                    if elapsed < 0.005:
                        remaining = deadline - time.monotonic()
                        if remaining > 0:
                            await asyncio.sleep(min(0.02, remaining))

                    if not popup_browser.is_connected():
                        break
                    active_page = _get_active_popup_page(popup_context, popup_page)
                    if active_page is None:
                        break

                    if norm_reason == "captcha":
                        page_url = str(getattr(active_page, "url", "") or "").strip()
                        if not page_url or page_url == "about:blank":
                            captcha_clear_streak = 0
                            continue
                        try:
                            await active_page.wait_for_load_state("domcontentloaded", timeout=3_000)
                        except Exception:
                            pass
                        try:
                            still_captcha = await self.check_captcha(active_page)
                        except Exception:
                            captcha_clear_streak = 0
                            continue

                        if not still_captcha:
                            captcha_clear_streak += 1
                            if captcha_clear_streak >= 2:
                                authenticated = True
                                break
                        else:
                            captcha_clear_streak = 0
                    else:
                        if await self._check_login_succeeded(popup_context, active_page):
                            try:
                                await active_page.wait_for_timeout(1200)
                            except Exception:
                                pass
                            authenticated = True
                            break

                if authenticated and popup_context is not None:
                    await self._persist_context_state(popup_context)
                    self._notify("CNKI 认证已完成，会话状态已保存并热同步。")
            except Exception as exc:
                logger.warning(
                    "Temporary headed auth window failed (%s)",
                    type(exc).__name__,
                )
                authenticated = False
            finally:
                if popup_context is not None:
                    try:
                        await popup_context.close()
                    except Exception:
                        pass
                if popup_browser is not None:
                    try:
                        await popup_browser.close()
                    except Exception:
                        pass
                if popup_pw is not None:
                    try:
                        await popup_pw.stop()
                    except Exception:
                        pass

            if authenticated:
                if norm_reason == "login":
                    self._login_dismissed_until = 0.0
                await self.reload_session_state()
                return True
            if norm_reason == "login" and cooldown_sec > 0:
                self._login_dismissed_until = time.monotonic() + float(cooldown_sec)
            return False

    async def _wait_for_captcha_resolution(self, page: Page) -> None:
        """Wait for the user to solve the CAPTCHA in headed mode and save state."""
        self._notify("CNKI 触发安全验证，请在浏览器窗口中完成验证...")
        deadline = time.monotonic() + (self.config.captcha_timeout / 1000.0)

        while time.monotonic() < deadline:
            await page.wait_for_timeout(1000)
            try:
                still_captcha = await self.check_captcha(page)
            except Exception:
                continue

            if not still_captcha:
                await page.wait_for_timeout(800)
                if not await self.check_captcha(page):
                    try:
                        await page.wait_for_load_state("domcontentloaded", timeout=10_000)
                    except Exception:
                        pass
                    await self.save_cookies()
                    self._notify("CNKI 安全验证已完成，会话状态已保存。")
                    return

        raise CaptchaRequiredError(
            f"CNKI 安全验证等待超时（{self.config.captcha_timeout // 1000}秒），请重试"
        )

    async def _resolve_captcha_on_page(self, page: Page, target_url: str) -> None:
        """Handle CAPTCHA either via lazy popup in headless mode or inline wait in headed mode."""
        if self.config.headless:
            captcha_target = str(getattr(page, "url", "") or "").strip() or target_url
            if await self.request_human_auth("captcha", target_url=captcha_target):
                await page.goto(
                    target_url,
                    timeout=self.config.timeout,
                    wait_until="domcontentloaded",
                )
                await page.wait_for_timeout(500)
                if await self.check_captcha(page):
                    raise CaptchaRequiredError(DEFAULT_CAPTCHA_MESSAGE)
                return
            raise CaptchaRequiredError(DEFAULT_CAPTCHA_MESSAGE)

        await self._wait_for_captcha_resolution(page)

    async def navigate(
        self,
        page: Page,
        url: str,
        wait_selectors: list[str] | None = None,
    ) -> None:
        """Navigate to ``url``, handle CAPTCHA detection/recovery, and optionally wait for selectors."""
        await page.goto(url, timeout=self.config.timeout, wait_until="domcontentloaded")
        await page.wait_for_timeout(500)

        if await self.check_captcha(page):
            await self._resolve_captcha_on_page(page, url)

        if wait_selectors:
            combined = ", ".join(s.strip() for s in wait_selectors if s and s.strip())
            if combined:
                selector_timeout = min(self.config.timeout, 15_000)
                try:
                    await page.wait_for_selector(combined, timeout=selector_timeout)
                except Exception:
                    if await self.check_captcha(page):
                        await self._resolve_captcha_on_page(page, url)
                        try:
                            await page.wait_for_selector(combined, timeout=selector_timeout)
                        except Exception:
                            logger.debug(
                                "Selectors %r not found after CAPTCHA on %s",
                                wait_selectors,
                                url,
                            )
                    else:
                        logger.debug(
                            "Timed out waiting for selectors %r on %s",
                            wait_selectors,
                            url,
                        )

    async def get_page_html(
        self,
        url: str,
        wait_selectors: list[str] | None = None,
    ) -> str:
        """Open a temporary page, navigate to ``url``, and return full HTML content."""
        async with self.page_session() as page:
            await self.navigate(page, url, wait_selectors=wait_selectors)
            return await page.content()

    async def post_form(
        self,
        url: str,
        form: dict[str, str],
        headers: dict[str, str] | None = None,
    ) -> str:
        """Send form-urlencoded POST request reusing BrowserContext cookies and handling 403 risk control."""
        if not self.is_connected():
            async with self._lock:
                if not self.is_connected():
                    await self.start()

        if self._context is None:
            raise RuntimeError("Browser context failed to initialize")

        merged_headers: dict[str, str] = {
            "Origin": DEFAULT_POST_ORIGIN,
            "Referer": DEFAULT_POST_REFERER,
        }
        if headers:
            existing_lower = {k.lower(): k for k in merged_headers}
            for key, value in headers.items():
                orig_key = existing_lower.get(key.lower())
                if orig_key is not None and orig_key != key:
                    del merged_headers[orig_key]
                merged_headers[key] = value
                existing_lower[key.lower()] = key

        resp = await self._context.request.post(
            url,
            form=form,
            headers=merged_headers,
            timeout=self.config.timeout,
        )

        if resp.status == 403:
            body_text = await resp.text()
            captcha_url = _extract_403_captcha_url(body_text)
            if not captcha_url:
                raise CaptchaRequiredError(HTTP_403_CAPTCHA_MESSAGE)

            if self.config.headless:
                if not await self.request_human_auth("captcha", target_url=captcha_url):
                    raise CaptchaRequiredError(HTTP_403_CAPTCHA_MESSAGE)
            else:
                async with self.page_session() as page:
                    await self.navigate(page, captcha_url)

            retry_headers = dict(merged_headers)
            for key in list(retry_headers.keys()):
                if key.lower() == "referer":
                    del retry_headers[key]
            retry_headers["Referer"] = captcha_url
            resp = await self._context.request.post(
                url,
                form=form,
                headers=retry_headers,
                timeout=self.config.timeout,
            )
            if resp.status == 403:
                raise CaptchaRequiredError(HTTP_403_CAPTCHA_MESSAGE)

        if resp.status >= 400:
            err_preview = (await resp.text())[:200]
            raise RuntimeError(f"CNKI 接口请求失败 (HTTP {resp.status}) url={url}: {err_preview}")

        text = await resp.text()
        await self.save_cookies()
        return text

    async def _persist_context_state(self, context: BrowserContext) -> None:
        """Persist storage_state to state_file and cookies array to cookie_file (0o600)."""
        try:
            state_dict, cookies = await _extract_context_state(context)
            _write_json_0600(self.config.state_file, state_dict)
            _write_json_0600(self.config.cookie_file, cookies)
        except Exception as exc:
            logger.debug(
                "Could not save session state to %s / %s (%s)",
                self.config.state_file,
                self.config.cookie_file,
                type(exc).__name__,
            )

    async def save_cookies(self) -> None:
        """Save storage_state to ``state_file`` and cookies to ``cookie_file`` without logging values."""
        if self._context is None:
            return
        await self._persist_context_state(self._context)

    async def load_cookies(self) -> None:
        """Load cookies from ``self.config.cookie_file`` (or ``state_file``) into browser context."""
        if self._context is None:
            return
        try:
            cookies = _load_cookie_list(self.config.cookie_file)
            if not cookies:
                state_data = _load_valid_storage_state(self.config.state_file)
                if state_data is not None:
                    cookies = state_data["cookies"]
            if cookies:
                await self._context.add_cookies(cookies)
        except Exception as exc:
            logger.debug(
                "Could not load cookies from %s (%s)",
                self.config.cookie_file,
                type(exc).__name__,
            )

    async def reload_session_state(self) -> None:
        """Hot-reload latest state_file / cookie_file into the active headless BrowserContext."""
        if self._context is None:
            return
        try:
            state_data = _load_valid_storage_state(self.config.state_file)
            if state_data is not None:
                cookies = state_data["cookies"]
                origins = state_data["origins"]
            else:
                cookies = _load_cookie_list(self.config.cookie_file)
                origins = []

            if cookies:
                await self._context.add_cookies(cookies)

            if origins:
                ls_script = _build_local_storage_init_script(origins)
                if ls_script:
                    await self._context.add_init_script(ls_script)
        except Exception as exc:
            logger.debug(
                "Could not hot-reload session state from %s (%s)",
                self.config.state_file,
                type(exc).__name__,
            )

    async def interactive_auth(
        self,
        start_url: str | None = None,
        carsi: bool = False,
        *,
        wait_for_close: bool | None = None,
    ) -> dict[str, Any]:
        """Launch headed browser for manual slider verification or CARSI / institutional login."""
        cleaned_url = (start_url or "").strip()
        target_url = cleaned_url or (CARSI_AUTH_URL if carsi else DEFAULT_AUTH_URL)

        interactive_tty = wait_for_close if wait_for_close is not None else sys.stdin.isatty()

        await self.start(headed=True)
        if self._context is None:
            raise RuntimeError("Browser context failed to initialize")

        page = await self._context.new_page()
        final_url = target_url
        try:
            await page.goto(target_url, timeout=self.config.timeout, wait_until="domcontentloaded")
            if carsi and not cleaned_url:
                await self._auto_select_carsi_institution(page)
            await page.wait_for_timeout(800)

            saw_captcha = await self.check_captcha(page)
            if saw_captcha and not interactive_tty:
                await self._wait_for_captcha_resolution(page)
            elif interactive_tty:
                mode_hint = "高校 CARSI / 机构账号登录" if carsi else "滑块验证或机构登录"
                self._notify(
                    f"已打开 CNKI 验证/登录窗口：{target_url}\n"
                    f"请在浏览器中完成{mode_hint}；完成后可在终端按回车键或直接关闭浏览器窗口。"
                )
                enter_task = asyncio.create_task(asyncio.to_thread(sys.stdin.readline))
                deadline = time.monotonic() + (self.config.captcha_timeout / 1000.0)
                try:
                    while time.monotonic() < deadline:
                        if enter_task.done():
                            break
                        if not self.is_connected():
                            break
                        active_page = _get_active_popup_page(self._context, page)
                        if active_page is None:
                            break

                        active_captcha = await self.check_captcha(active_page)
                        if active_captcha:
                            saw_captcha = True
                        else:
                            await self.save_cookies()
                            if saw_captcha:
                                await active_page.wait_for_timeout(1000)
                                await self.save_cookies()
                                break
                            if carsi and await self._check_login_succeeded(
                                self._context, active_page
                            ):
                                await active_page.wait_for_timeout(1200)
                                await self.save_cookies()
                                break

                        await asyncio.sleep(1.0)
                finally:
                    if not enter_task.done():
                        enter_task.cancel()

            active_end_page = _get_active_popup_page(self._context, page)
            if active_end_page is not None:
                try:
                    if isinstance(active_end_page.url, str) and active_end_page.url:
                        final_url = active_end_page.url
                except Exception:
                    pass

            await self.save_cookies()
            cookie_count = len(_load_cookie_list(self.config.cookie_file))

            return {
                "success": True,
                "url": final_url,
                "cookie_file": _tilde_path(self.config.cookie_file),
                "state_file": _tilde_path(self.config.state_file),
                "cookie_count": cookie_count,
                "carsi": carsi,
                "message": "已完成验证/登录并保存会话状态",
            }
        finally:
            try:
                await page.close()
            except Exception:
                pass
            await self.stop()

    @staticmethod
    def _notify(msg: str) -> None:
        """Write user-facing notice to stderr (keeping stdout clean for MCP stdio)."""
        print(msg, file=sys.stderr, flush=True)


_browser: CNKIBrowser | None = None
_browser_lock = asyncio.Lock()


async def get_browser() -> CNKIBrowser:
    """Return shared CNKIBrowser singleton, automatically reconnecting if disconnected."""
    global _browser
    async with _browser_lock:
        if _browser is not None and _browser.is_connected():
            return _browser

        if _browser is not None:
            logger.warning("CNKI browser connection lost; restarting singleton...")
            try:
                await _browser.stop()
            except Exception:
                pass
            _browser = None

        _browser = CNKIBrowser(BrowserConfig.from_env())
        await _browser.start()
        return _browser


async def get_cnki_status(*, probe: bool = False) -> dict[str, Any]:
    """Return CNKI network & auth status without starting Chromium when ``probe=False``."""
    if not probe:
        async with _browser_lock:
            active = _browser if (_browser is not None and _browser.is_connected()) else None
        if active is not None:
            return await active.get_status(probe=False)
        temp_browser = CNKIBrowser(BrowserConfig.from_env())
        return await temp_browser.get_status(probe=False)

    browser = await get_browser()
    return await browser.get_status(probe=True)


async def close_browser() -> None:
    """Stop and clear the shared CNKIBrowser singleton."""
    global _browser
    async with _browser_lock:
        if _browser is not None:
            try:
                await _browser.stop()
            finally:
                _browser = None
