"""Unit tests for BrowserConfig, storage_state, dynamic UA, and lazy human auth."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import cnki_mcp.browser as browser_module
from cnki_mcp.browser import (
    _CAPTCHA_CHECK_JS,
    CARSI_AUTH_URL,
    DEFAULT_AUTH_URL,
    DEFAULT_CAPTCHA_MESSAGE,
    DEFAULT_POST_ORIGIN,
    DEFAULT_POST_REFERER,
    HTTP_403_CAPTCHA_MESSAGE,
    CaptchaRequiredError,
    CNKIBrowser,
    LoginRequiredError,
    _build_user_agent,
    _extract_403_captcha_url,
    close_browser,
    get_browser,
)
from cnki_mcp.config import BrowserConfig, has_gui_display


class TestBrowserConfig:
    """Tests for BrowserConfig defaults, GUI detection, and environment variable loading."""

    def test_defaults(self) -> None:
        cfg = BrowserConfig()
        assert cfg.headless is True
        assert cfg.timeout == 60_000
        assert cfg.wait_after_search == 3_000
        assert cfg.captcha_timeout == 120_000
        assert cfg.auth_timeout == 110_000
        assert cfg.auth_cooldown == 120
        assert cfg.auto_auth is True
        assert cfg.carsi_institution == ""
        assert cfg.browser_channel == "chrome"
        assert cfg.cookie_file == Path.home() / ".cnki_cookies.json"
        assert cfg.state_file == Path.home() / ".cnki_state.json"
        assert cfg.download_dir == Path.cwd() / "downloads"

    def test_str_path_coercion_and_expanduser(self) -> None:
        cfg = BrowserConfig(
            cookie_file="~/custom_cookies.json",  # type: ignore[arg-type]
            state_file="~/custom_state.json",  # type: ignore[arg-type]
            download_dir="~/custom_downloads",  # type: ignore[arg-type]
        )
        assert isinstance(cfg.cookie_file, Path)
        assert isinstance(cfg.state_file, Path)
        assert isinstance(cfg.download_dir, Path)
        assert cfg.cookie_file == Path.home() / "custom_cookies.json"
        assert cfg.state_file == Path.home() / "custom_state.json"
        assert cfg.download_dir == Path.home() / "custom_downloads"

    def test_from_env_defaults(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for var in (
            "CNKI_HEADED",
            "CNKI_BROWSER_CHANNEL",
            "CNKI_COOKIE_FILE",
            "CNKI_STATE_FILE",
            "CNKI_AUTO_AUTH",
            "CNKI_AUTH_TIMEOUT",
            "CNKI_AUTH_COOLDOWN",
            "CNKI_CARSI_ORG",
            "CNKI_DOWNLOAD_DIR",
        ):
            monkeypatch.delenv(var, raising=False)

        cfg = BrowserConfig.from_env()
        assert cfg.headless is True
        assert cfg.auto_auth is True
        assert cfg.auth_timeout == 110_000
        assert cfg.auth_cooldown == 120
        assert cfg.carsi_institution == ""
        assert cfg.browser_channel == "chrome"
        assert cfg.cookie_file == Path.home() / ".cnki_cookies.json"
        assert cfg.state_file == Path.home() / ".cnki_state.json"
        assert cfg.download_dir == Path.cwd() / "downloads"

    @pytest.mark.parametrize("val", ["1", "true", "TRUE", "yes", "on", " 1 "])
    def test_from_env_headed_truthy(self, monkeypatch: pytest.MonkeyPatch, val: str) -> None:
        monkeypatch.setenv("CNKI_HEADED", val)
        cfg = BrowserConfig.from_env()
        assert cfg.headless is False

    @pytest.mark.parametrize("val", ["0", "false", "FALSE", "no", "off", ""])
    def test_from_env_headed_falsy(self, monkeypatch: pytest.MonkeyPatch, val: str) -> None:
        monkeypatch.setenv("CNKI_HEADED", val)
        cfg = BrowserConfig.from_env()
        assert cfg.headless is True

    @pytest.mark.parametrize("val", ["0", "false", "FALSE", "no", "off"])
    def test_from_env_auto_auth_disabled(self, monkeypatch: pytest.MonkeyPatch, val: str) -> None:
        monkeypatch.setenv("CNKI_AUTO_AUTH", val)
        cfg = BrowserConfig.from_env()
        assert cfg.auto_auth is False

    def test_from_env_explicit_headed_overrides_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CNKI_HEADED", "0")
        assert BrowserConfig.from_env(headed=True).headless is False

        monkeypatch.setenv("CNKI_HEADED", "1")
        assert BrowserConfig.from_env(headed=False).headless is True

    def test_from_env_custom_paths_timeout_and_channel(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        cookie_path = tmp_path / "test_cookie_store.json"
        state_path = tmp_path / "test_state_store.json"
        dl_path = tmp_path / "pdfs"
        monkeypatch.setenv("CNKI_BROWSER_CHANNEL", "msedge")
        monkeypatch.setenv("CNKI_COOKIE_FILE", str(cookie_path))
        monkeypatch.setenv("CNKI_STATE_FILE", str(state_path))
        monkeypatch.setenv("CNKI_AUTH_TIMEOUT", "95000")
        monkeypatch.setenv("CNKI_AUTH_COOLDOWN", "0")
        monkeypatch.setenv("CNKI_CARSI_ORG", "  示例大学  ")
        monkeypatch.setenv("CNKI_DOWNLOAD_DIR", str(dl_path))

        cfg = BrowserConfig.from_env()
        assert cfg.browser_channel == "msedge"
        assert cfg.cookie_file == cookie_path
        assert cfg.state_file == state_path
        assert cfg.auth_timeout == 95_000
        assert cfg.auth_cooldown == 0
        assert cfg.carsi_institution == "示例大学"
        assert cfg.download_dir == dl_path

    def test_has_gui_display_cross_platform(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("cnki_mcp.config.sys.platform", "darwin")
        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        assert has_gui_display() is True
        assert BrowserConfig.has_gui_display() is True

        monkeypatch.setattr("cnki_mcp.config.sys.platform", "win32")
        assert BrowserConfig.has_gui_display() is True

        monkeypatch.setattr("cnki_mcp.config.sys.platform", "linux")
        assert BrowserConfig.has_gui_display() is False

        monkeypatch.setenv("DISPLAY", ":0")
        assert BrowserConfig.has_gui_display() is True

        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        assert BrowserConfig.has_gui_display() is True


def _make_mock_playwright(
    *,
    fail_channel: bool = False,
    cookies: list[dict] | None = None,
    origins: list[dict] | None = None,
    browser_version: str = "136.0.7103.92",
) -> tuple[MagicMock, MagicMock, MagicMock, MagicMock]:
    """Build mock playwright, browser, context, and page objects."""
    resolved_cookies = (
        cookies
        if cookies is not None
        else [{"name": "SID", "value": "mock_sid", "domain": ".cnki.net", "path": "/"}]
    )
    resolved_origins = origins if origins is not None else []

    mock_page = MagicMock()
    mock_page.url = "https://navi.cnki.net/knavi"
    mock_page.is_closed = MagicMock(return_value=False)
    mock_page.goto = AsyncMock()
    mock_page.wait_for_timeout = AsyncMock()
    mock_page.wait_for_selector = AsyncMock()
    mock_page.wait_for_load_state = AsyncMock()
    mock_page.evaluate = AsyncMock(return_value=False)
    mock_page.content = AsyncMock(return_value="<html><body>OK</body></html>")
    mock_page.close = AsyncMock()

    mock_context = MagicMock()
    mock_context.pages = [mock_page]
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.add_init_script = AsyncMock()
    mock_context.cookies = AsyncMock(return_value=resolved_cookies)
    mock_context.storage_state = AsyncMock(
        return_value={"cookies": resolved_cookies, "origins": resolved_origins}
    )
    mock_context.add_cookies = AsyncMock()
    mock_context.close = AsyncMock()

    mock_browser = MagicMock()
    mock_browser.version = browser_version
    mock_browser.is_connected = MagicMock(return_value=True)
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock()

    mock_pw = MagicMock()
    if fail_channel:
        mock_pw.chromium.launch = AsyncMock(
            side_effect=[RuntimeError("Channel not found"), mock_browser]
        )
    else:
        mock_pw.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_pw.stop = AsyncMock()

    return mock_pw, mock_browser, mock_context, mock_page


class TestDynamicUserAgent:
    """Tests for dynamic real User-Agent generation without HeadlessChrome or 125.0."""

    def test_build_user_agent_across_platforms(self) -> None:
        mock_browser = MagicMock()
        mock_browser.version = "HeadlessChrome/141.0.7390.54"

        ua_mac = _build_user_agent(mock_browser, platform_name="darwin")
        assert ua_mac is not None
        assert "HeadlessChrome" not in ua_mac
        assert "125.0" not in ua_mac
        assert "Macintosh; Intel Mac OS X 10_15_7" in ua_mac
        assert "Chrome/141.0.0.0" in ua_mac

        ua_linux = _build_user_agent(mock_browser, platform_name="linux")
        assert ua_linux is not None
        assert "HeadlessChrome" not in ua_linux
        assert "X11; Linux x86_64" in ua_linux
        assert "Chrome/141.0.0.0" in ua_linux

        ua_win = _build_user_agent(mock_browser, platform_name="win32")
        assert ua_win is not None
        assert "Windows NT 10.0; Win64; x64" in ua_win
        assert "Chrome/141.0.0.0" in ua_win

    async def test_real_browser_user_agent_matches_real_chrome_without_headless_or_125(
        self, tmp_path: Path
    ) -> None:
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                cookie_file=tmp_path / "ua_cookies.json",
                state_file=tmp_path / "ua_state.json",
            )
        )
        await browser.start()
        try:
            assert browser._browser is not None
            real_major = browser._browser.version.split(".")[0]
            async with browser.page_session() as page:
                ua = await page.evaluate("() => navigator.userAgent")
                assert "HeadlessChrome" not in ua
                assert "125.0" not in ua
                assert f"Chrome/{real_major}." in ua
        finally:
            await browser.stop()


class TestCNKIBrowserCookiesAndLifecycle:
    """Tests for storage_state persistence, legacy cookie migration, reload_session_state, and lifecycle."""

    async def test_save_and_load_cookies_and_storage_state(self, tmp_path: Path) -> None:
        cookie_file = tmp_path / "nested" / "cnki_test_cookies.json"
        state_file = tmp_path / "nested" / "cnki_test_state.json"
        cfg = BrowserConfig(cookie_file=cookie_file, state_file=state_file)
        browser = CNKIBrowser(cfg)

        sample_cookies = [
            {"name": "Ecp_ClientId", "value": "test123", "domain": ".cnki.net", "path": "/"}
        ]
        sample_origins = [
            {
                "origin": "https://kns.cnki.net",
                "localStorage": [{"name": "cnki_token", "value": "mock_ls_val"}],
            }
        ]
        _, _, mock_context, _ = _make_mock_playwright(
            cookies=sample_cookies,
            origins=sample_origins,
        )
        browser._context = mock_context

        await browser.save_cookies()
        assert cookie_file.exists()
        assert state_file.exists()
        assert stat.S_IMODE(cookie_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(state_file.stat().st_mode) == 0o600

        saved_cookies = json.loads(cookie_file.read_text(encoding="utf-8"))
        assert len(saved_cookies) == 1
        assert saved_cookies[0]["name"] == "Ecp_ClientId"

        saved_state = json.loads(state_file.read_text(encoding="utf-8"))
        assert saved_state["cookies"] == sample_cookies
        assert saved_state["origins"] == sample_origins

        # Verify load_cookies reads back into context
        fresh_context = MagicMock()
        fresh_context.add_cookies = AsyncMock()
        browser._context = fresh_context
        await browser.load_cookies()
        fresh_context.add_cookies.assert_awaited_once_with(saved_cookies)

    async def test_start_restores_storage_state_when_state_file_exists(
        self, tmp_path: Path
    ) -> None:
        cookie_file = tmp_path / "cookies.json"
        state_file = tmp_path / "state.json"
        state_payload = {
            "cookies": [{"name": "LID", "value": "mock_lid", "domain": ".cnki.net", "path": "/"}],
            "origins": [
                {
                    "origin": "https://kns.cnki.net",
                    "localStorage": [{"name": "k1", "value": "v1"}],
                }
            ],
        }
        state_file.write_text(json.dumps(state_payload), encoding="utf-8")

        browser = CNKIBrowser(BrowserConfig(cookie_file=cookie_file, state_file=state_file))
        mock_pw, mock_browser, mock_context, _ = _make_mock_playwright()
        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=mock_pw)

        with patch("cnki_mcp.browser.async_playwright", return_value=mock_cm):
            await browser.start()

        ctx_kwargs = mock_browser.new_context.await_args.kwargs
        assert ctx_kwargs["storage_state"] == state_payload
        mock_context.add_cookies.assert_not_awaited()
        await browser.stop()

    async def test_start_migrates_legacy_cookie_file_when_state_file_missing(
        self, tmp_path: Path
    ) -> None:
        cookie_file = tmp_path / "legacy_cookies.json"
        state_file = tmp_path / "migrated_state.json"
        legacy_cookies = [
            {"name": "SID_kns", "value": "legacy_v", "domain": ".cnki.net", "path": "/"}
        ]
        cookie_file.write_text(json.dumps(legacy_cookies), encoding="utf-8")

        browser = CNKIBrowser(BrowserConfig(cookie_file=cookie_file, state_file=state_file))
        mock_pw, mock_browser, mock_context, _ = _make_mock_playwright(cookies=legacy_cookies)
        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=mock_pw)

        with patch("cnki_mcp.browser.async_playwright", return_value=mock_cm):
            await browser.start()

        ctx_kwargs = mock_browser.new_context.await_args.kwargs
        assert "storage_state" not in ctx_kwargs
        mock_context.add_cookies.assert_awaited_once_with(legacy_cookies)
        assert state_file.exists()
        assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
        migrated_data = json.loads(state_file.read_text(encoding="utf-8"))
        assert migrated_data == {"cookies": legacy_cookies, "origins": []}
        await browser.stop()

    async def test_reload_session_state_hot_injects_cookies_and_local_storage(
        self, tmp_path: Path
    ) -> None:
        cookie_file = tmp_path / "hot_cookies.json"
        state_file = tmp_path / "hot_state.json"
        new_cookies = [
            {"name": "LID", "value": "fresh_session", "domain": ".cnki.net", "path": "/"}
        ]
        new_origins = [
            {
                "origin": "https://kns.cnki.net",
                "localStorage": [{"name": "auth_flag", "value": "1"}],
            }
        ]
        state_file.write_text(
            json.dumps({"cookies": new_cookies, "origins": new_origins}),
            encoding="utf-8",
        )

        browser = CNKIBrowser(BrowserConfig(cookie_file=cookie_file, state_file=state_file))
        _, _, mock_context, _ = _make_mock_playwright()
        browser._context = mock_context

        await browser.reload_session_state()

        mock_context.add_cookies.assert_awaited_once_with(new_cookies)
        mock_context.add_init_script.assert_awaited_once()
        injected_js = mock_context.add_init_script.await_args.args[0]
        assert "window.localStorage.setItem" in injected_js
        assert "https://kns.cnki.net" in injected_js
        assert "auth_flag" in injected_js

    async def test_load_cookies_handles_corrupt_file(self, tmp_path: Path) -> None:
        cookie_file = tmp_path / "corrupt.json"
        cookie_file.write_text("{not valid json", encoding="utf-8")
        browser = CNKIBrowser(
            BrowserConfig(cookie_file=cookie_file, state_file=tmp_path / "corrupt_state.json")
        )
        mock_context = MagicMock()
        mock_context.add_cookies = AsyncMock()
        browser._context = mock_context

        await browser.load_cookies()
        mock_context.add_cookies.assert_not_awaited()

    async def test_start_falls_back_to_chromium_when_channel_missing(self, tmp_path: Path) -> None:
        cfg = BrowserConfig(
            browser_channel="chrome",
            cookie_file=tmp_path / "cookies.json",
            state_file=tmp_path / "state.json",
        )
        browser = CNKIBrowser(cfg)
        mock_pw, mock_browser, mock_context, _ = _make_mock_playwright(fail_channel=True)

        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=mock_pw)

        with patch("cnki_mcp.browser.async_playwright", return_value=mock_cm):
            await browser.start()

        assert browser.is_connected() is True
        assert mock_pw.chromium.launch.await_count == 2
        first_kwargs = mock_pw.chromium.launch.await_args_list[0].kwargs
        second_kwargs = mock_pw.chromium.launch.await_args_list[1].kwargs
        assert first_kwargs["channel"] == "chrome"
        assert "channel" not in second_kwargs

        ctx_kwargs = mock_browser.new_context.await_args.kwargs
        assert ctx_kwargs["accept_downloads"] is True
        assert ctx_kwargs["locale"] == "zh-CN"
        assert "HeadlessChrome" not in ctx_kwargs["user_agent"]
        assert "125.0" not in ctx_kwargs["user_agent"]
        mock_context.add_init_script.assert_awaited_once()

        await browser.stop()
        assert browser.is_connected() is False

    async def test_page_session_closes_page_and_saves_cookies_on_error(
        self, tmp_path: Path
    ) -> None:
        cookie_file = tmp_path / "session_cookies.json"
        state_file = tmp_path / "session_state.json"
        browser = CNKIBrowser(BrowserConfig(cookie_file=cookie_file, state_file=state_file))
        mock_pw, _, _, mock_page = _make_mock_playwright()
        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=mock_pw)

        with (
            patch("cnki_mcp.browser.async_playwright", return_value=mock_cm),
            pytest.raises(ValueError, match="boom"),
        ):
            async with browser.page_session() as page:
                assert page is mock_page
                raise ValueError("boom")

        mock_page.close.assert_awaited_once()
        assert cookie_file.exists()
        assert state_file.exists()
        await browser.stop()

    async def test_singleton_get_browser_and_reconnect(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("CNKI_COOKIE_FILE", str(tmp_path / "singleton_cookies.json"))
        monkeypatch.setenv("CNKI_STATE_FILE", str(tmp_path / "singleton_state.json"))
        await close_browser()

        mock_pw1, mock_browser1, _, _ = _make_mock_playwright()
        mock_pw2, mock_browser2, _, _ = _make_mock_playwright()
        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(side_effect=[mock_pw1, mock_pw2])

        with patch("cnki_mcp.browser.async_playwright", return_value=mock_cm):
            b1 = await get_browser()
            b2 = await get_browser()
            assert b1 is b2
            assert mock_cm.start.await_count == 1

            # Simulate browser crash / disconnect
            mock_browser1.is_connected.return_value = False
            b3 = await get_browser()
            assert b3 is not b1
            assert b3._browser is mock_browser2
            assert mock_cm.start.await_count == 2

            await close_browser()
            assert browser_module._browser is None


class TestLazyHumanAuthPopup:
    """Tests for can_auto_popup and request_human_auth (login + captcha)."""

    def test_can_auto_popup_respects_config_and_gui(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        b_enabled = CNKIBrowser(BrowserConfig(auto_auth=True, cookie_file=tmp_path / "c1.json"))
        b_disabled = CNKIBrowser(BrowserConfig(auto_auth=False, cookie_file=tmp_path / "c2.json"))

        monkeypatch.setattr("cnki_mcp.config.sys.platform", "darwin")
        assert b_enabled.can_auto_popup() is True
        assert b_disabled.can_auto_popup() is False

        monkeypatch.setattr("cnki_mcp.config.sys.platform", "linux")
        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        assert b_enabled.can_auto_popup() is False

        monkeypatch.setenv("DISPLAY", ":1")
        assert b_enabled.can_auto_popup() is True

    async def test_request_human_auth_returns_false_immediately_when_no_gui_or_disabled(
        self, tmp_path: Path
    ) -> None:
        browser = CNKIBrowser(BrowserConfig(auto_auth=False, cookie_file=tmp_path / "c.json"))
        with patch("cnki_mcp.browser.async_playwright") as mock_apw:
            res = await browser.request_human_auth("login")
        assert res is False
        mock_apw.assert_not_called()

    async def test_request_human_auth_captcha_success_saves_and_hot_reloads(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr("cnki_mcp.config.sys.platform", "darwin")
        cookie_file = tmp_path / "popup_captcha_cookies.json"
        state_file = tmp_path / "popup_captcha_state.json"
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                auto_auth=True,
                auth_timeout=5_000,
                cookie_file=cookie_file,
                state_file=state_file,
            )
        )
        _, headless_browser, headless_ctx, _ = _make_mock_playwright(cookies=[])
        browser._browser = headless_browser
        browser._context = headless_ctx

        cleared_cookies = [
            {"name": "SID_kns", "value": "cleared_tok", "domain": ".cnki.net", "path": "/"}
        ]
        popup_pw, popup_browser, _popup_ctx, popup_page = _make_mock_playwright(
            cookies=cleared_cookies,
            origins=[
                {
                    "origin": "https://kns.cnki.net",
                    "localStorage": [{"name": "verify_pass", "value": "ok"}],
                }
            ],
        )
        popup_page.url = "https://kns.cnki.net/kns8s/search"
        # Poll 1: still captcha (True); Poll 2: False; Poll 3: False (2 consecutive confirms)
        popup_page.evaluate = AsyncMock(side_effect=[True, False, False])

        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=popup_pw)

        with (
            patch("cnki_mcp.browser.async_playwright", return_value=mock_cm),
            patch.object(browser, "_send_desktop_notification", new=AsyncMock()),
        ):
            ok = await browser.request_human_auth(
                "captcha", target_url="https://kns.cnki.net/verify/home?rid=1"
            )

        assert ok is True
        assert popup_pw.chromium.launch.await_args.kwargs["headless"] is False
        popup_page.goto.assert_awaited_once_with(
            "https://kns.cnki.net/verify/home?rid=1",
            timeout=60_000,
            wait_until="domcontentloaded",
        )
        popup_browser.close.assert_awaited_once()
        headless_ctx.add_cookies.assert_awaited_once_with(cleared_cookies)
        headless_ctx.add_init_script.assert_awaited_once()
        assert state_file.exists()
        assert cookie_file.exists()

    async def test_request_human_auth_login_carsi_waits_for_cookie_and_redirect(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr("cnki_mcp.config.sys.platform", "darwin")
        cookie_file = tmp_path / "carsi_cookies.json"
        state_file = tmp_path / "carsi_state.json"
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                auto_auth=True,
                auth_timeout=5_000,
                cookie_file=cookie_file,
                state_file=state_file,
            )
        )
        _, headless_browser, headless_ctx, _ = _make_mock_playwright(cookies=[])
        browser._browser = headless_browser
        browser._context = headless_ctx

        login_cookies = [
            {"name": "LID", "value": "carsi_session_1", "domain": ".cnki.net", "path": "/"}
        ]
        popup_pw, popup_browser, popup_ctx, popup_page = _make_mock_playwright(
            cookies=login_cookies
        )

        # Simulate CARSI progression across 3 polls:
        # Poll 1: initial fsso.cnki.net page (even if cookie checked, not redirected yet)
        # Poll 2: university IdP page (idp.example.edu.cn)
        # Poll 3: redirected back to kns.cnki.net with LID cookie
        urls = [
            "https://fsso.cnki.net/",
            "https://idp.pku.edu.cn/idp/profile/SAML2/Redirect/SSO",
            "https://kns.cnki.net/kns8s/defaultresult/index",
        ]
        poll_idx = {"i": 0}

        async def fake_wait_timeout(ms: int) -> None:
            if ms == 1000 and poll_idx["i"] < len(urls):
                popup_page.url = urls[poll_idx["i"]]
                poll_idx["i"] += 1

        popup_page.wait_for_timeout = AsyncMock(side_effect=fake_wait_timeout)
        popup_page.evaluate = AsyncMock(return_value=False)
        popup_ctx.storage_state = AsyncMock(return_value={"cookies": login_cookies, "origins": []})

        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=popup_pw)

        with (
            patch("cnki_mcp.browser.async_playwright", return_value=mock_cm),
            patch.object(browser, "_send_desktop_notification", new=AsyncMock()),
        ):
            ok = await browser.request_human_auth("login")

        assert ok is True
        popup_page.goto.assert_awaited_once_with(
            CARSI_AUTH_URL,
            timeout=60_000,
            wait_until="domcontentloaded",
        )
        # Verify 1200ms settle wait was awaited after login detection
        wait_calls = [c.args[0] for c in popup_page.wait_for_timeout.await_args_list]
        assert 1200 in wait_calls
        popup_browser.close.assert_awaited_once()
        headless_ctx.add_cookies.assert_awaited_once_with(login_cookies)

    async def test_request_human_auth_returns_false_when_window_closed_early(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr("cnki_mcp.config.sys.platform", "darwin")
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                auto_auth=True,
                auth_timeout=2_000,
                cookie_file=tmp_path / "closed_c.json",
                state_file=tmp_path / "closed_s.json",
            )
        )
        popup_pw, popup_browser, _, popup_page = _make_mock_playwright(cookies=[])
        popup_page.is_closed = MagicMock(return_value=True)
        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=popup_pw)

        with (
            patch("cnki_mcp.browser.async_playwright", return_value=mock_cm),
            patch.object(browser, "_send_desktop_notification", new=AsyncMock()),
        ):
            ok = await browser.request_human_auth("login")

        assert ok is False
        popup_browser.close.assert_awaited_once()

    async def test_request_human_auth_dismissal_cooldown_prevents_batch_popup_spam(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr("cnki_mcp.config.sys.platform", "darwin")
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                auto_auth=True,
                auth_timeout=2_000,
                auth_cooldown=120,
                cookie_file=tmp_path / "cd_c.json",
                state_file=tmp_path / "cd_s.json",
            )
        )
        popup_pw, _, _, popup_page = _make_mock_playwright(cookies=[])
        popup_page.is_closed = MagicMock(return_value=True)
        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=popup_pw)

        with (
            patch("cnki_mcp.browser.async_playwright", return_value=mock_cm),
            patch.object(browser, "_send_desktop_notification", new=AsyncMock()),
        ):
            first = await browser.request_human_auth("login")
            second = await browser.request_human_auth("login")
            third = await browser.request_human_auth("login")

        assert first is False
        assert second is False
        assert third is False
        # Only the first call launched a popup window; follow-up calls skipped during cooldown
        assert mock_cm.start.await_count == 1

    async def test_request_human_auth_auto_selects_configured_carsi_institution(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr("cnki_mcp.config.sys.platform", "darwin")
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                auto_auth=True,
                auth_timeout=5_000,
                carsi_institution="示例大学",
                cookie_file=tmp_path / "org_c.json",
                state_file=tmp_path / "org_s.json",
            )
        )
        _, headless_browser, headless_ctx, _ = _make_mock_playwright(cookies=[])
        browser._browser = headless_browser
        browser._context = headless_ctx

        login_cookies = [
            {"name": "LID", "value": "org_session", "domain": ".cnki.net", "path": "/"}
        ]
        popup_pw, _, popup_ctx, popup_page = _make_mock_playwright(cookies=login_cookies)
        org_sso_url = (
            "https://fsso.cnki.net/Shibboleth.sso/Login?"
            "entityID=https://idp.example.edu.cn/idp/shibboleth"
        )
        popup_page.url = CARSI_AUTH_URL

        async def fake_eval(script: str, *args: object) -> object:
            if args and args[0] == "示例大学":
                return org_sso_url
            return False

        async def fake_goto(url: str, **_kwargs: object) -> None:
            popup_page.url = url

        async def fake_wait_timeout(ms: int) -> None:
            if ms == 1000:
                popup_page.url = "https://kns.cnki.net/kns8s/defaultresult/index"

        popup_page.evaluate = AsyncMock(side_effect=fake_eval)
        popup_page.goto = AsyncMock(side_effect=fake_goto)
        popup_page.wait_for_timeout = AsyncMock(side_effect=fake_wait_timeout)
        popup_ctx.storage_state = AsyncMock(return_value={"cookies": login_cookies, "origins": []})

        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=popup_pw)

        with (
            patch("cnki_mcp.browser.async_playwright", return_value=mock_cm),
            patch.object(browser, "_send_desktop_notification", new=AsyncMock()),
        ):
            ok = await browser.request_human_auth("login")

        assert ok is True
        goto_urls = [c.args[0] for c in popup_page.goto.await_args_list]
        assert goto_urls == [CARSI_AUTH_URL, org_sso_url]

    async def test_try_silent_ip_login_campus_vs_off_campus(self, tmp_path: Path) -> None:
        cookie_file = tmp_path / "ip_c.json"
        state_file = tmp_path / "ip_s.json"
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                cookie_file=cookie_file,
                state_file=state_file,
            )
        )
        stale_cookies = [
            {"name": "SID_kns", "value": "keep_me", "domain": ".cnki.net", "path": "/"},
            {"name": "Ecp_notFirstLogin", "value": "true", "domain": ".cnki.net", "path": "/"},
            {"name": "LID", "value": "stale_lid", "domain": ".cnki.net", "path": "/"},
        ]
        fresh_campus_cookies = [
            {"name": "SID_kns", "value": "keep_me", "domain": ".cnki.net", "path": "/"},
            {"name": "LID", "value": "campus_ip_lid", "domain": ".cnki.net", "path": "/"},
        ]
        _, mock_browser, mock_ctx, probe_page = _make_mock_playwright(cookies=stale_cookies)
        mock_ctx.clear_cookies = AsyncMock()
        # 1st cookies() read: stale_cookies; 2nd (after goto): no LID; 3rd (after ecp_IPLogin click): fresh_campus_cookies
        mock_ctx.cookies = AsyncMock(
            side_effect=[
                stale_cookies,
                [{"name": "SID_kns", "value": "keep_me", "domain": ".cnki.net", "path": "/"}],
                fresh_campus_cookies,
            ]
        )
        mock_ctx.storage_state = AsyncMock(
            return_value={"cookies": fresh_campus_cookies, "origins": []}
        )
        # check_captcha -> False, _IP_LOGIN_CLICK_JS -> True
        probe_page.evaluate = AsyncMock(side_effect=[False, True])
        browser._browser = mock_browser
        browser._context = mock_ctx
        browser._login_dismissed_until = 999999.0

        campus_ok = await browser.try_silent_ip_login(
            "https://kns.cnki.net/kcms2/article/abstract?v=1"
        )
        assert campus_ok is True
        assert browser._login_dismissed_until == 0.0
        mock_ctx.clear_cookies.assert_awaited_once()
        mock_ctx.add_cookies.assert_awaited_once_with(
            [{"name": "SID_kns", "value": "keep_me", "domain": ".cnki.net", "path": "/"}]
        )
        probe_page.close.assert_awaited_once()

        # Off-campus: neither auto IP login nor ecp_IPLogin click yields LID cookie -> False
        no_lid = [{"name": "SID_kns", "value": "keep_me", "domain": ".cnki.net", "path": "/"}]
        mock_ctx.cookies = AsyncMock(side_effect=[no_lid, no_lid, no_lid])
        probe_page.evaluate = AsyncMock(side_effect=[False, True])
        off_campus_ok = await browser.try_silent_ip_login(
            "https://kns.cnki.net/kcms2/article/abstract?v=1"
        )
        assert off_campus_ok is False

    async def test_get_status_local_zero_request_and_isolated_probe_preserves_carsi(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        state_file = tmp_path / "status_state.json"
        cookie_file = tmp_path / "status_cookies.json"
        carsi_cookies = [
            {"name": "Ecp_ClientIp", "value": "192.0.2.10", "domain": ".cnki.net", "path": "/"},
            {
                "name": "LID",
                "value": "secret_carsi_token_never_leak",
                "domain": ".cnki.net",
                "path": "/",
            },
            {
                "name": "Ecp_LoginStuts",
                "value": '{"IsAutoLogin":false,"ShowName":"示例大学","BShowName":"","UserType":"bk"}',
                "domain": ".cnki.net",
                "path": "/",
            },
        ]
        state_file.write_text(
            json.dumps({"cookies": carsi_cookies, "origins": []}, ensure_ascii=False),
            encoding="utf-8",
        )

        monkeypatch.setenv("CNKI_STATE_FILE", str(state_file))
        monkeypatch.setenv("CNKI_COOKIE_FILE", str(cookie_file))
        monkeypatch.setenv("CNKI_CARSI_ORG", "示例大学")
        await close_browser()

        # 1. probe=False without active browser -> 0 Chromium launches, reads disk safely, never leaks LID token
        with patch("cnki_mcp.browser.async_playwright") as mock_apw:
            local_status = await browser_module.get_cnki_status(probe=False)
        mock_apw.assert_not_called()
        assert local_status["probed"] is False
        assert local_status["campus_ip_authorized"] is None
        assert local_status["network_mode"] == "authenticated_cached"
        assert local_status["logged_in"] is True
        assert local_status["institution"] == "示例大学"
        assert local_status["user_type"] == "bk"
        assert local_status["cnki_client_ip"] == "192.0.2.10"
        assert local_status["browser_running"] is False
        assert local_status["carsi_institution"] == "示例大学"
        assert "secret_carsi_token_never_leak" not in json.dumps(local_status)

        # Home-directory paths must mask OS username using '~/' prefix
        home_browser = CNKIBrowser(
            BrowserConfig(
                cookie_file=Path.home() / ".cnki_cookies.json",
                state_file=Path.home() / ".cnki_state.json",
            )
        )
        home_status = await home_browser.get_status(probe=False)
        assert home_status["state_file"] == "~/.cnki_state.json"
        assert Path.home().name not in home_status["state_file"]

        # 2. probe=True off-campus -> isolated probe context gets NO LID, main CARSI session stays intact!
        browser = CNKIBrowser(BrowserConfig.from_env())
        _, mock_browser, main_ctx, _ = _make_mock_playwright(cookies=carsi_cookies)
        main_ctx.clear_cookies = AsyncMock()
        _, _, probe_ctx, probe_page = _make_mock_playwright(cookies=[])
        probe_page.evaluate = AsyncMock(return_value=True)
        mock_browser.new_context = AsyncMock(return_value=probe_ctx)
        browser._browser = mock_browser
        browser._context = main_ctx

        off_status = await browser.get_status(probe=True)
        assert off_status["probed"] is True
        assert off_status["campus_ip_authorized"] is False
        assert off_status["logged_in"] is True
        assert off_status["network_mode"] == "off_campus_authenticated"
        assert off_status["institution"] == "示例大学"
        main_ctx.clear_cookies.assert_not_awaited()
        probe_ctx.close.assert_awaited_once()

        # 3. probe=True on campus -> isolated probe gets fresh campus cookies and syncs into main context
        campus_probe_cookies = [
            {"name": "LID", "value": "fresh_campus_lid", "domain": ".cnki.net", "path": "/"},
            {
                "name": "Ecp_LoginStuts",
                "value": '{"ShowName":"示例大学","UserType":"bk"}',
                "domain": ".cnki.net",
                "path": "/",
            },
        ]
        _, _, probe_ctx_ok, _ = _make_mock_playwright(cookies=campus_probe_cookies)
        mock_browser.new_context = AsyncMock(return_value=probe_ctx_ok)
        browser._login_dismissed_until = 999999.0

        campus_status = await browser.get_status(probe=True)
        assert campus_status["probed"] is True
        assert campus_status["campus_ip_authorized"] is True
        assert campus_status["network_mode"] == "campus_ip"
        assert campus_status["logged_in"] is True
        assert campus_status["institution"] == "示例大学"
        assert campus_status["login_cooldown_remaining_sec"] == 0
        main_ctx.clear_cookies.assert_awaited_once()
        probe_ctx_ok.close.assert_awaited_once()


class TestCaptchaAndNavigation:
    """Tests for check_captcha, CaptchaRequiredError, navigate auto-recovery, and interactive_auth."""

    def test_exported_constants_and_login_required_error(self) -> None:
        assert CARSI_AUTH_URL == "https://fsso.cnki.net/"
        assert DEFAULT_AUTH_URL == "https://navi.cnki.net/knavi"
        err = LoginRequiredError()
        assert isinstance(err, RuntimeError)
        assert "carsi" in str(err).lower()

    async def test_check_captcha_by_url(self, tmp_path: Path) -> None:
        browser = CNKIBrowser(BrowserConfig(cookie_file=tmp_path / "c.json"))
        page = MagicMock()
        page.evaluate = AsyncMock(return_value=False)

        page.url = "https://kns.cnki.net/verify/home?rid=123"
        assert await browser.check_captcha(page) is True
        page.evaluate.assert_not_awaited()

        page.url = "https://navi.cnki.net/Captcha/Challenge"
        assert await browser.check_captcha(page) is True

    async def test_check_captcha_by_dom_evaluate(self, tmp_path: Path) -> None:
        browser = CNKIBrowser(BrowserConfig(cookie_file=tmp_path / "c.json"))
        page = MagicMock()
        page.url = "https://navi.cnki.net/knavi"

        page.evaluate = AsyncMock(return_value=False)
        assert await browser.check_captcha(page) is False

        page.evaluate = AsyncMock(return_value=True)
        assert await browser.check_captcha(page) is True

    async def test_navigate_headless_raises_captcha_required_error_when_popup_unavailable(
        self, tmp_path: Path
    ) -> None:
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                auto_auth=False,
                cookie_file=tmp_path / "c.json",
            )
        )
        _, _, _, mock_page = _make_mock_playwright()
        mock_page.url = "https://kns.cnki.net/verify/slider"

        with pytest.raises(CaptchaRequiredError) as exc_info:
            await browser.navigate(mock_page, "https://navi.cnki.net/knavi")

        assert str(exc_info.value) == DEFAULT_CAPTCHA_MESSAGE
        assert "--auth" in str(exc_info.value)
        assert "CNKI_HEADED=1" in str(exc_info.value)

    async def test_navigate_headless_calls_request_human_auth_and_resumes(
        self, tmp_path: Path
    ) -> None:
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                auto_auth=True,
                cookie_file=tmp_path / "resume_c.json",
            )
        )
        _, _, _, mock_page = _make_mock_playwright()
        mock_page.url = "https://kns.cnki.net/verify/slider?rid=42"

        async def fake_request_auth(reason: str = "login", target_url: str | None = None) -> bool:
            assert reason == "captcha"
            assert target_url == "https://kns.cnki.net/verify/slider?rid=42"
            mock_page.url = "https://navi.cnki.net/knavi"
            return True

        with patch.object(browser, "request_human_auth", side_effect=fake_request_auth) as mock_req:
            await browser.navigate(
                mock_page,
                "https://navi.cnki.net/knavi",
                wait_selectors=["#CataLogContent"],
            )

        mock_req.assert_awaited_once_with(
            "captcha", target_url="https://kns.cnki.net/verify/slider?rid=42"
        )
        assert mock_page.goto.await_count == 2
        mock_page.wait_for_selector.assert_awaited_once_with("#CataLogContent", timeout=15_000)

    async def test_navigate_headed_waits_for_resolution_and_saves_cookies(
        self, tmp_path: Path
    ) -> None:
        cookie_file = tmp_path / "headed_cookies.json"
        browser = CNKIBrowser(
            BrowserConfig(headless=False, cookie_file=cookie_file, captcha_timeout=10_000)
        )
        _, _, mock_context, mock_page = _make_mock_playwright()
        browser._context = mock_context
        mock_page.url = "https://navi.cnki.net/knavi"
        mock_page.evaluate = AsyncMock(side_effect=[True, False, False])

        await browser.navigate(
            mock_page,
            "https://navi.cnki.net/knavi",
            wait_selectors=["input.researchbtn", "#CataLogContent"],
        )

        mock_page.goto.assert_awaited_once_with(
            "https://navi.cnki.net/knavi",
            timeout=60_000,
            wait_until="domcontentloaded",
        )
        mock_page.wait_for_selector.assert_awaited_once_with(
            "input.researchbtn, #CataLogContent",
            timeout=15_000,
        )
        assert cookie_file.exists()

    async def test_get_page_html_returns_content(self, tmp_path: Path) -> None:
        browser = CNKIBrowser(BrowserConfig(cookie_file=tmp_path / "html_cookies.json"))
        mock_pw, _, _, mock_page = _make_mock_playwright()
        mock_page.content = AsyncMock(return_value="<html><h1>教育研究</h1></html>")
        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=mock_pw)

        with patch("cnki_mcp.browser.async_playwright", return_value=mock_cm):
            html = await browser.get_page_html(
                "https://navi.cnki.net/knavi/detail?p=test",
                wait_selectors=["#CataLogContent"],
            )

        assert "教育研究" in html
        await browser.stop()

    async def test_interactive_auth_persists_cookies_and_supports_carsi(
        self, tmp_path: Path
    ) -> None:
        cookie_file = tmp_path / "auth_cookies.json"
        state_file = tmp_path / "auth_state.json"
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                cookie_file=cookie_file,
                state_file=state_file,
                captcha_timeout=10_000,
            )
        )
        mock_pw, _, _, mock_page = _make_mock_playwright(
            cookies=[
                {"name": "SID_navi", "value": "v1", "domain": ".cnki.net", "path": "/"},
                {"name": "LID", "value": "v2", "domain": ".cnki.net", "path": "/"},
            ]
        )
        mock_page.url = CARSI_AUTH_URL
        mock_page.evaluate = AsyncMock(return_value=False)
        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=mock_pw)

        with patch("cnki_mcp.browser.async_playwright", return_value=mock_cm):
            result = await browser.interactive_auth(carsi=True, wait_for_close=False)

        mock_page.goto.assert_awaited_once_with(
            CARSI_AUTH_URL,
            timeout=60_000,
            wait_until="domcontentloaded",
        )
        assert result["success"] is True
        assert result["carsi"] is True
        assert result["cookie_file"] == str(cookie_file)
        assert result["state_file"] == str(state_file)
        assert result["cookie_count"] == 2
        assert cookie_file.exists()
        assert state_file.exists()

    def test_captcha_check_js_contains_timeout_verification_checks(self) -> None:
        assert "document.title" in _CAPTCHA_CHECK_JS
        assert "知网节超时验证" in _CAPTCHA_CHECK_JS
        assert "请依次单击" in _CAPTCHA_CHECK_JS
        assert "#tcaptcha_transform_dy" in _CAPTCHA_CHECK_JS
        assert "拖动下方拼图完成验证" in _CAPTCHA_CHECK_JS

    async def test_check_captcha_real_dom_timeout_title_and_body(self, tmp_path: Path) -> None:
        browser = CNKIBrowser(
            BrowserConfig(headless=True, cookie_file=tmp_path / "dom_cookies.json")
        )
        await browser.start()
        try:
            async with browser.page_session() as page:
                await page.set_content(
                    "<html><head><title>普通论文详情 - 中国知网</title></head>"
                    "<body><div id='tcaptcha_transform_dy' style='position:fixed;top:-1000000px'>sdk</div>"
                    "<p>正常正文</p></body></html>"
                )
                assert await browser.check_captcha(page) is False

                await page.set_content(
                    "<html><head><title>知网节超时验证</title></head><body></body></html>"
                )
                assert await browser.check_captcha(page) is True

                await page.set_content(
                    "<html><head><title>中国知网</title></head>"
                    "<body><div>知网节超时验证，请稍候重试</div></body></html>"
                )
                assert await browser.check_captcha(page) is True

                await page.set_content(
                    "<html><head><title>captcha</title></head><body></body></html>"
                )
                assert await browser.check_captcha(page) is True
        finally:
            await browser.stop()


class TestPostFormAPI:
    """Tests for CNKIBrowser.post_form and HTTP 403 risk-control handling."""

    def test_extract_403_captcha_url(self) -> None:
        assert (
            _extract_403_captcha_url('{"message": "https://kns.cnki.net/verify/home?rid=1"}')
            == "https://kns.cnki.net/verify/home?rid=1"
        )
        assert (
            _extract_403_captcha_url('{"message": "/verify/home?rid=2"}')
            == "https://kns.cnki.net/verify/home?rid=2"
        )
        assert (
            _extract_403_captcha_url('{"message": "//kns.cnki.net/verify/home"}')
            == "https://kns.cnki.net/verify/home"
        )
        assert _extract_403_captcha_url("not-json") == ""
        assert _extract_403_captcha_url('{"code": 0}') == ""

    async def test_post_form_success_and_default_headers(self, tmp_path: Path) -> None:
        cookie_file = tmp_path / "post_cookies.json"
        browser = CNKIBrowser(BrowserConfig(headless=True, cookie_file=cookie_file))
        mock_pw, _, mock_context, _ = _make_mock_playwright()

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.text = AsyncMock(return_value='{"code": 1, "data": []}')
        mock_context.request = MagicMock()
        mock_context.request.post = AsyncMock(return_value=mock_resp)

        mock_cm = MagicMock()
        mock_cm.start = AsyncMock(return_value=mock_pw)

        form_data = {
            "filename": "EXPORT_ID_1",
            "uniplatform": "NZKPT",
            "displaymode": "GBTREFER,elearning,EndNote",
        }
        with patch("cnki_mcp.browser.async_playwright", return_value=mock_cm):
            body = await browser.post_form(
                "https://kns.cnki.net/dm8/API/GetExport",
                form=form_data,
            )

        assert body == '{"code": 1, "data": []}'
        mock_context.request.post.assert_awaited_once_with(
            "https://kns.cnki.net/dm8/API/GetExport",
            form=form_data,
            headers={
                "Origin": DEFAULT_POST_ORIGIN,
                "Referer": DEFAULT_POST_REFERER,
            },
            timeout=60_000,
        )
        assert cookie_file.exists()
        await browser.stop()

    async def test_post_form_custom_headers_override_case_insensitively(
        self, tmp_path: Path
    ) -> None:
        browser = CNKIBrowser(BrowserConfig(headless=True, cookie_file=tmp_path / "c.json"))
        _, mock_browser, mock_context, _ = _make_mock_playwright()
        browser._browser = mock_browser
        browser._context = mock_context

        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.text = AsyncMock(return_value="ok")
        mock_context.request = MagicMock()
        mock_context.request.post = AsyncMock(return_value=mock_resp)

        res = await browser.post_form(
            "https://kns.cnki.net/dm8/API/GetExport",
            form={"filename": "X"},
            headers={"referer": "https://kns.cnki.net/custom", "X-Test": "1"},
        )
        assert res == "ok"
        sent_headers = mock_context.request.post.await_args.kwargs["headers"]
        assert "Referer" not in sent_headers
        assert sent_headers["referer"] == "https://kns.cnki.net/custom"
        assert sent_headers["Origin"] == DEFAULT_POST_ORIGIN
        assert sent_headers["X-Test"] == "1"

    async def test_post_form_headless_403_raises_captcha_required_error_when_popup_unavailable(
        self, tmp_path: Path
    ) -> None:
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                auto_auth=False,
                cookie_file=tmp_path / "403_cookies.json",
            )
        )
        _, mock_browser, mock_context, _ = _make_mock_playwright()
        browser._browser = mock_browser
        browser._context = mock_context

        mock_resp = MagicMock()
        mock_resp.status = 403
        mock_resp.text = AsyncMock(
            return_value='{"message": "https://kns.cnki.net/verify/home?rid=abc"}'
        )
        mock_context.request = MagicMock()
        mock_context.request.post = AsyncMock(return_value=mock_resp)

        with pytest.raises(CaptchaRequiredError) as exc_info:
            await browser.post_form(
                "https://kns.cnki.net/dm8/API/GetExport",
                form={"filename": "ID1"},
            )

        assert str(exc_info.value) == HTTP_403_CAPTCHA_MESSAGE
        assert "HTTP 403" in str(exc_info.value)

    async def test_post_form_headless_403_calls_request_human_auth_and_retries(
        self, tmp_path: Path
    ) -> None:
        browser = CNKIBrowser(
            BrowserConfig(
                headless=True,
                auto_auth=True,
                cookie_file=tmp_path / "403_auto_cookies.json",
            )
        )
        _, mock_browser, mock_context, _ = _make_mock_playwright()
        browser._browser = mock_browser
        browser._context = mock_context

        captcha_url = "https://kns.cnki.net/verify/home?rid=headless403"
        resp_403 = MagicMock()
        resp_403.status = 403
        resp_403.text = AsyncMock(return_value=json.dumps({"message": captcha_url}))

        resp_200 = MagicMock()
        resp_200.status = 200
        resp_200.text = AsyncMock(return_value='{"code": 1, "data": ["ok"]}')

        mock_context.request = MagicMock()
        mock_context.request.post = AsyncMock(side_effect=[resp_403, resp_200])

        with patch.object(
            browser, "request_human_auth", new=AsyncMock(return_value=True)
        ) as mock_req:
            text = await browser.post_form(
                "https://kns.cnki.net/dm8/API/GetExport",
                form={"filename": "ID1"},
            )

        assert text == '{"code": 1, "data": ["ok"]}'
        mock_req.assert_awaited_once_with("captcha", target_url=captcha_url)
        assert mock_context.request.post.await_count == 2
        retry_headers = mock_context.request.post.await_args_list[1].kwargs["headers"]
        assert retry_headers["Referer"] == captcha_url

    async def test_post_form_headed_403_passes_captcha_and_retries_with_referer(
        self, tmp_path: Path
    ) -> None:
        cookie_file = tmp_path / "headed_403.json"
        browser = CNKIBrowser(
            BrowserConfig(headless=False, cookie_file=cookie_file, captcha_timeout=10_000)
        )
        _, mock_browser, mock_context, mock_page = _make_mock_playwright()
        browser._browser = mock_browser
        browser._context = mock_context

        captcha_url = "https://kns.cnki.net/verify/home?rid=xyz"
        resp_403 = MagicMock()
        resp_403.status = 403
        resp_403.text = AsyncMock(return_value=json.dumps({"message": captcha_url}))

        resp_200 = MagicMock()
        resp_200.status = 200
        resp_200.text = AsyncMock(
            return_value='{"code": 1, "data": [{"key": "GBTREFER", "value": ["ref1"]}]}'
        )

        mock_context.request = MagicMock()
        mock_context.request.post = AsyncMock(side_effect=[resp_403, resp_200])

        mock_page.url = "https://kns.cnki.net/kns8s/defaultresult/index"
        mock_page.evaluate = AsyncMock(side_effect=[True, False, False])

        text = await browser.post_form(
            "https://kns.cnki.net/dm8/API/GetExport",
            form={"filename": "ID1"},
        )

        assert '"code": 1' in text
        mock_page.goto.assert_awaited_once_with(
            captcha_url,
            timeout=60_000,
            wait_until="domcontentloaded",
        )
        assert mock_context.request.post.await_count == 2
        retry_kwargs = mock_context.request.post.await_args_list[1].kwargs
        assert retry_kwargs["headers"]["Referer"] == captcha_url
        assert cookie_file.exists()

    async def test_post_form_http_500_raises_runtime_error(self, tmp_path: Path) -> None:
        browser = CNKIBrowser(BrowserConfig(headless=True, cookie_file=tmp_path / "500.json"))
        _, mock_browser, mock_context, _ = _make_mock_playwright()
        browser._browser = mock_browser
        browser._context = mock_context

        mock_resp = MagicMock()
        mock_resp.status = 500
        mock_resp.text = AsyncMock(return_value="Internal Server Error")
        mock_context.request = MagicMock()
        mock_context.request.post = AsyncMock(return_value=mock_resp)

        with pytest.raises(RuntimeError, match="HTTP 500"):
            await browser.post_form(
                "https://kns.cnki.net/dm8/API/GetExport",
                form={"filename": "ID1"},
            )
