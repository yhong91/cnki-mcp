"""Pure session state, cookie persistence, User-Agent alignment, and status helpers."""

from __future__ import annotations

import inspect
import json
import os
import re
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from ._utils import is_page_closed

__all__ = [
    "CARSI_AUTH_URL",
    "DEFAULT_AUTH_URL",
    "DEFAULT_CAPTCHA_MESSAGE",
    "DEFAULT_LOGIN_MESSAGE",
    "DEFAULT_POST_ORIGIN",
    "DEFAULT_POST_REFERER",
    "HTTP_403_CAPTCHA_MESSAGE",
    "IP_LOGIN_URL",
    "LOGIN_COOKIE_NAMES",
    "STALE_LOGIN_COOKIE_NAMES",
    "build_local_storage_init_script",
    "build_user_agent",
    "extract_403_captcha_url",
    "extract_context_state",
    "get_active_popup_page",
    "has_cnki_login_cookie",
    "load_cookie_list",
    "load_valid_storage_state",
    "summarize_cnki_cookies",
    "tilde_path",
    "write_json_0600",
]

DEFAULT_CAPTCHA_MESSAGE = "CNKI 触发安全验证，请运行 cnki-mcp --auth 或设置 CNKI_HEADED=1 完成验证"
HTTP_403_CAPTCHA_MESSAGE = (
    "CNKI 接口触发安全验证 (HTTP 403)，请运行 cnki-mcp --auth 或设置 CNKI_HEADED=1 完成验证"
)
DEFAULT_LOGIN_MESSAGE = (
    "当前非校园网环境且未登录知网机构账号，请运行 cnki-mcp --auth --carsi 完成高校 CARSI 登录"
)
DEFAULT_AUTH_URL = "https://navi.cnki.net/knavi"
CARSI_AUTH_URL = "https://fsso.cnki.net/"
IP_LOGIN_URL = "https://login.cnki.net/login/?platform=kns"
DEFAULT_POST_ORIGIN = "https://kns.cnki.net"
DEFAULT_POST_REFERER = "https://kns.cnki.net/kns8s/defaultresult/index"

LOGIN_COOKIE_NAMES = frozenset({"LID", "Ecp_LoginStuts", "c_m_LinID"})
STALE_LOGIN_COOKIE_NAMES = frozenset(
    {
        "LID",
        "Ecp_LoginStuts",
        "c_m_LinID",
        "c_m_expire",
        "Ecp_session",
        "Ecp_notFirstLogin",
        "Ecp_lout",
    }
)


def build_user_agent(browser: Any, platform_name: str | None = None) -> str | None:
    """Build a platform-consistent Chrome User-Agent matching the launched browser version."""
    raw_version = getattr(browser, "version", None)
    if not isinstance(raw_version, str) or not raw_version.strip():
        return None
    cleaned = raw_version.replace("HeadlessChrome/", "").replace("Chrome/", "").strip()
    match = re.search(r"(\d+)", cleaned)
    if not match:
        return None
    major = match.group(1)

    plat = (platform_name if platform_name is not None else sys.platform).lower()
    if plat == "darwin":
        os_token = "Macintosh; Intel Mac OS X 10_15_7"
    elif plat.startswith("win"):
        os_token = "Windows NT 10.0; Win64; x64"
    else:
        os_token = "X11; Linux x86_64"

    return (
        f"Mozilla/5.0 ({os_token}) "
        f"AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36"
    )


def load_valid_storage_state(path: Path) -> dict[str, Any] | None:
    """Load and validate Playwright storage_state JSON from disk without logging values."""
    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if "cookies" not in data and "origins" not in data:
        return None
    cookies = data.get("cookies", [])
    origins = data.get("origins", [])
    if not isinstance(cookies, list) or not isinstance(origins, list):
        return None
    return {"cookies": cookies, "origins": origins}


def load_cookie_list(path: Path) -> list[dict[str, Any]]:
    """Read legacy cookie JSON list from disk if valid."""
    if not path.exists():
        return []
    with suppress(Exception):
        raw = path.read_text(encoding="utf-8")
        cookies = json.loads(raw)
        if isinstance(cookies, list):
            return [c for c in cookies if isinstance(c, dict)]
    return []


def write_json_0600(path: Path, payload: Any) -> None:
    """Write JSON file with 0o600 permissions without logging sensitive content."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    with suppress(OSError):
        os.chmod(path, 0o600)


def tilde_path(path: Path) -> str:
    """Format paths under the user's home directory as '~/...' to avoid exposing OS username."""
    try:
        rel = path.relative_to(Path.home())
    except ValueError:
        return str(path)
    rel_posix = rel.as_posix()
    return "~" if rel_posix == "." else f"~/{rel_posix}"


def build_local_storage_init_script(origins: list[dict[str, Any]]) -> str:
    """Build an init script that restores origin-scoped localStorage entries."""
    origin_map: dict[str, list[dict[str, str]]] = {}
    for entry in origins:
        if not isinstance(entry, dict):
            continue
        origin = entry.get("origin")
        ls_items = entry.get("localStorage")
        if isinstance(origin, str) and origin and isinstance(ls_items, list) and ls_items:
            valid_items = [
                {"name": str(item["name"]), "value": str(item["value"])}
                for item in ls_items
                if isinstance(item, dict) and "name" in item and "value" in item
            ]
            if valid_items:
                origin_map[origin] = valid_items

    if not origin_map:
        return ""

    serialized = json.dumps(origin_map, ensure_ascii=False)
    return (
        "(() => {\n"
        f"  const data = {serialized};\n"
        "  const items = data[window.location.origin];\n"
        "  if (Array.isArray(items)) {\n"
        "    try {\n"
        "      for (const item of items) {\n"
        "        window.localStorage.setItem(item.name, item.value);\n"
        "      }\n"
        "    } catch (e) {}\n"
        "  }\n"
        "})();"
    )


async def extract_context_state(
    context: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Extract storage_state dict and cookies list from a real or mocked BrowserContext."""
    storage_state_fn = getattr(context, "storage_state", None)
    if callable(storage_state_fn):
        with suppress(Exception):
            maybe_coro = storage_state_fn()
            raw_state = await maybe_coro if inspect.isawaitable(maybe_coro) else maybe_coro
            if isinstance(raw_state, dict) and ("cookies" in raw_state or "origins" in raw_state):
                raw_cookies = raw_state.get("cookies", [])
                raw_origins = raw_state.get("origins", [])
                cookies = raw_cookies if isinstance(raw_cookies, list) else []
                origins = raw_origins if isinstance(raw_origins, list) else []
                return {"cookies": cookies, "origins": origins}, cookies

    cookies_fn = getattr(context, "cookies", None)
    if callable(cookies_fn):
        maybe_cookies = cookies_fn()
        raw_cookies = await maybe_cookies if inspect.isawaitable(maybe_cookies) else maybe_cookies
        if isinstance(raw_cookies, list):
            return {"cookies": raw_cookies, "origins": []}, raw_cookies

    return {"cookies": [], "origins": []}, []


def extract_403_captcha_url(body_text: str) -> str:
    """Extract verification redirect URL from CNKI HTTP 403 JSON response if present."""
    if not body_text:
        return ""
    try:
        data = json.loads(body_text)
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    msg = data.get("message")
    if not isinstance(msg, str):
        return ""
    url = msg.strip()
    if not url:
        return ""
    if url.startswith("//"):
        return f"https:{url}"
    if url.startswith("/"):
        return f"https://kns.cnki.net{url}"
    return url


def get_active_popup_page(context: Any, initial_page: Any) -> Any | None:
    """Return the latest open page in popup context, or None if all pages were closed."""
    pages = getattr(context, "pages", None)
    if isinstance(pages, list):
        open_pages = [p for p in pages if not is_page_closed(p)]
        return open_pages[-1] if open_pages else None
    return None if is_page_closed(initial_page) else initial_page


def has_cnki_login_cookie(cookies: list[dict[str, Any]]) -> bool:
    """Check whether cookies contain a non-empty CNKI login cookie on cnki.net domains."""
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "")
        if name not in LOGIN_COOKIE_NAMES:
            continue
        value = str(cookie.get("value") or "").strip()
        if not value:
            continue
        domain = str(cookie.get("domain") or "").lower().lstrip(".")
        if domain == "cnki.net" or domain.endswith(".cnki.net"):
            return True
    return False


def summarize_cnki_cookies(cookies: list[dict[str, Any]]) -> dict[str, Any]:
    """Extract non-sensitive CNKI login & client-IP metadata from cookies."""
    logged_in = has_cnki_login_cookie(cookies)
    cnki_client_ip = ""
    institution = ""
    user_type = ""

    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        domain = str(cookie.get("domain") or "").lower().lstrip(".")
        if not (domain == "cnki.net" or domain.endswith(".cnki.net")):
            continue
        name = str(cookie.get("name") or "")
        raw_val = str(cookie.get("value") or "").strip()
        if not raw_val:
            continue
        if name == "Ecp_ClientIp" and not cnki_client_ip:
            cnki_client_ip = raw_val
        elif name == "Ecp_LoginStuts" and not institution:
            decoded = unquote(raw_val).strip()
            if decoded.startswith("{"):
                with suppress(Exception):
                    parsed = json.loads(decoded)
                    if isinstance(parsed, dict):
                        user_type = str(parsed.get("UserType") or "").strip()
                        b_name = str(parsed.get("BShowName") or "").strip()
                        s_name = str(parsed.get("ShowName") or "").strip()
                        if b_name:
                            institution = b_name
                        elif s_name and user_type == "bk":
                            institution = s_name

    return {
        "logged_in": logged_in,
        "institution": institution,
        "user_type": user_type,
        "cnki_client_ip": cnki_client_ip,
    }
