"""CNKI 论文检索、详情提取、引文网络拦截与全文 PDF 下载模块。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bs4 import BeautifulSoup

from ._utils import (
    ensure_no_captcha as _ensure_no_captcha_base,
    is_page_closed as _is_page_closed_safe,
)
from .browser import CaptchaRequiredError
from .integrations import push_to_agentero, push_to_zotero, records_to_ris
from .papers_parser import (
    _BADGE_RE,
    CNKI_EXPORT_API_URL,
    CNKI_PRO_SEARCH_URL,
    CNKI_SIMPLE_SEARCH_URL,
    DOC_TYPE_CLASSIDS,
    SORT_BY_CODES,
    SOURCE_CATEGORY_CODES,
    VALID_CITATION_TABS,
    _extract_article_row,
    _normalize_source_name,
    normalize_doc_type,
    normalize_sort_by,
    normalize_source_categories,
    parse_article_detail,
    parse_citation_api_response,
    parse_domains,
    parse_endnote_refer,
    parse_get_export_response,
    parse_group_html,
    parse_search_pagination,
    parse_search_results,
    parse_similar_articles,
)
from .query_builder import build_expression, parse_natural_query

if TYPE_CHECKING:
    from playwright.async_api import Page

    from .browser import CNKIBrowser

logger = logging.getLogger(__name__)

__all__ = [
    "CNKI_EXPORT_API_URL",
    "CNKI_PRO_SEARCH_URL",
    "CNKI_SIMPLE_SEARCH_URL",
    "DOC_TYPE_CLASSIDS",
    "SORT_BY_CODES",
    "SOURCE_CATEGORY_CODES",
    "VALID_CITATION_TABS",
    "download_article_pdf",
    "export_citations",
    "get_article_citations",
    "get_article_detail",
    "normalize_doc_type",
    "normalize_sort_by",
    "normalize_source_categories",
    "parse_article_detail",
    "parse_citation_api_response",
    "parse_domains",
    "parse_endnote_refer",
    "parse_get_export_response",
    "parse_group_html",
    "parse_search_pagination",
    "parse_search_results",
    "parse_similar_articles",
    "save_to_library",
    "search_papers",
    "search_papers_with_abstracts",
    "search_professional",
]


async def _ensure_no_captcha(browser: CNKIBrowser, page: Page) -> None:
    """在点击检索或翻页后检查是否动态弹出滑块验证码。"""
    await _ensure_no_captcha_base(browser, page, CaptchaRequiredError)


def _merge_result_html(html_parts: list[str]) -> str:
    """合并多页检索结果 HTML 中的论文行到第一页表格，便于统一解析。"""
    if not html_parts:
        return ""
    if len(html_parts) == 1:
        return html_parts[0]

    base_soup = BeautifulSoup(html_parts[0], "lxml")
    base_table = base_soup.select_one("table.result-table-list")
    if not base_table:
        return html_parts[0]
    target_container = base_table.select_one("tbody") or base_table

    for html in html_parts[1:]:
        soup = BeautifulSoup(html, "lxml")
        table = soup.select_one("table.result-table-list")
        if not table:
            continue
        rows = table.select("tbody tr") or table.select("tr")
        for row in rows:
            if _extract_article_row(row):
                target_container.append(row)

    return str(base_soup)


def _merge_sidebar_groups(raw_html_list: list[str]) -> list[dict]:
    """合并去重多次 `group/result` 响应中的侧边栏分组。"""
    sidebar: list[dict] = []
    seen_names: set[str] = set()
    for fragment in raw_html_list:
        for group in parse_group_html(fragment):
            if group["name"] not in seen_names:
                seen_names.add(group["name"])
                sidebar.append(group)
    return sidebar


async def _wait_for_search_results(browser: CNKIBrowser, page: Page) -> None:
    """等待检索结果表格或无结果提示加载完成，并检查验证码。"""
    wait_ms = getattr(browser.config, "wait_after_search", 3_000)
    await page.wait_for_timeout(wait_ms)
    await _ensure_no_captcha(browser, page)

    result_selectors = (
        "table.result-table-list, .search-result-list, .no-content, div.no-result, .pagerTitleCell"
    )
    try:
        await page.wait_for_selector(result_selectors, timeout=15_000)
    except Exception:
        await _ensure_no_captcha(browser, page)
        await page.wait_for_timeout(2_000)


async def _trigger_sidebar_groups(page: Page) -> None:
    """点击折叠的侧边栏分组标题以触发 `group/result` 异步加载。"""
    try:
        await page.evaluate(
            """() => {
                document.querySelectorAll('dt.tit').forEach(dt => {
                    dt.dispatchEvent(new MouseEvent('click', { bubbles: true }));
                });
            }"""
        )
        await page.wait_for_timeout(1_500)
    except Exception:
        pass


async def _apply_doc_type(
    browser: CNKIBrowser,
    page: Page,
    doc_type: tuple[str, str] | None,
) -> str:
    """点击知网检索结果顶部资源类型栏（`a[name='classify'][classid=...]`）切换文献类型。"""
    if not doc_type:
        return ""

    label, classid = doc_type
    selector = f".search-classify-menu a[name='classify'][classid='{classid}'], a[name='classify'][classid='{classid}']"
    try:
        loc = page.locator(selector).first
        if await loc.count() <= 0:
            logger.debug("Doc type %r (classid=%s) not found on result page", label, classid)
            return ""
        # 博士/硕士等子项位于悬停下拉菜单内，不可见时直接通过 DOM click() 触发切换
        if await loc.is_visible(timeout=1_000):
            await loc.click(timeout=3_000)
        else:
            await loc.evaluate("el => el.click()")
        await _wait_for_search_results(browser, page)
        return label
    except CaptchaRequiredError:
        raise
    except Exception:
        logger.debug("Failed to switch doc_type to %r (%s)", label, classid)
        return ""


async def _ensure_sidebar_group_open(page: Page, group_id: str) -> None:
    """确保指定侧边栏分组（如 `LYBSM`）处于展开且选项已加载完成的状态，避免重复点击导致折叠或过早读取空列表。"""
    item_selector = (
        f"dl[groupid='{group_id}'] dd input[type='checkbox'], dl[groupid='{group_id}'] dd li"
    )
    try:
        items = page.locator(item_selector).first
        if await items.count() > 0 and await items.is_visible(timeout=800):
            return
    except Exception:
        pass

    dd_visible = False
    try:
        dd = page.locator(f"dl[groupid='{group_id}'] dd").first
        dd_visible = await dd.count() > 0 and await dd.is_visible(timeout=800)
    except Exception:
        dd_visible = False

    if not dd_visible:
        try:
            dt = page.locator(f"dl[groupid='{group_id}'] dt.tit").first
            if await dt.count() > 0:
                await dt.click(timeout=3_000)
        except Exception:
            logger.debug("Sidebar group %r could not be expanded", group_id)
            return

    try:
        await page.wait_for_selector(item_selector, state="visible", timeout=5_000)
    except Exception:
        # 若此前已被异步逻辑折叠导致超时，补点一次标题并再次等待选项加载
        try:
            dd = page.locator(f"dl[groupid='{group_id}'] dd").first
            if await dd.count() == 0 or not await dd.is_visible(timeout=500):
                dt = page.locator(f"dl[groupid='{group_id}'] dt.tit").first
                if await dt.count() > 0:
                    await dt.click(timeout=3_000)
                    await page.wait_for_selector(item_selector, state="visible", timeout=4_000)
        except Exception:
            logger.debug("Sidebar group %r items did not become visible in time", group_id)


async def _apply_source_categories(
    browser: CNKIBrowser,
    page: Page,
    categories: list[tuple[str, str]],
) -> list[str]:
    """在检索结果侧边栏 `来源类别 (LYBSM)` 中勾选目标类别，返回实际生效的类别列表。"""
    if not categories:
        return []

    applied: list[str] = []
    for label, code in categories:
        await _ensure_sidebar_group_open(page, "LYBSM")
        selectors: list[str] = []
        if code:
            selectors.append(f"dl[groupid='LYBSM'] input[value='{code}']")
        selectors.extend(
            [
                f"dl[groupid='LYBSM'] input[text='{label}']",
                f"dl[groupid='LYBSM'] input[title*='{label}']",
            ]
        )

        clicked = False
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if await loc.count() <= 0:
                    continue
                if await loc.is_visible(timeout=1_500):
                    with suppress(Exception):
                        await loc.scroll_into_view_if_needed(timeout=2_000)
                    try:
                        await loc.click(timeout=3_000)
                    except CaptchaRequiredError:
                        raise
                    except Exception:
                        await loc.evaluate("el => el.click()")
                else:
                    await loc.evaluate("el => el.click()")
                await _wait_for_search_results(browser, page)
                applied.append(label)
                clicked = True
                break
            except CaptchaRequiredError:
                raise
            except Exception:
                continue

        if not clicked:
            logger.debug("Source category %r (%s) not available in sidebar", label, code)

    return applied


async def _apply_sort_by(
    browser: CNKIBrowser,
    page: Page,
    sort_code: str,
) -> str:
    """点击知网检索结果排序栏（`#orderList li#<CODE>`），返回实际生效的排序代码。"""
    if not sort_code:
        return ""

    loc = page.locator(f"#orderList li#{sort_code}, li#{sort_code}").first
    try:
        if await loc.count() <= 0:
            logger.debug("Sort option %r not found in result page", sort_code)
            return ""
        classes = (await loc.get_attribute("class") or "").split()
        # 若该排序项已处于当前激活态（cur），直接返回以避免重复点击切换为升序
        if "cur" in classes:
            return sort_code
        if await loc.is_visible(timeout=1_500):
            await loc.click(timeout=3_000)
        else:
            await loc.click(force=True, timeout=3_000)
        await _wait_for_search_results(browser, page)
        return sort_code
    except CaptchaRequiredError:
        raise
    except Exception:
        logger.debug("Failed to apply sort option %r", sort_code)
        return ""


async def _navigate_to_page(
    browser: CNKIBrowser,
    page: Page,
    target_page: int,
) -> int:
    """从当前结果页跳转到指定页码（`target_page >= 1`），返回实际到达的页码。"""
    if target_page <= 1:
        return 1

    max_hops = min(target_page + 2, 50)
    current_page = 1
    for _ in range(max_hops):
        pagination = parse_search_pagination(await page.content())
        current_page = pagination.get("current_page") or current_page
        page_count = pagination.get("page_count")
        if page_count is not None and target_page > page_count:
            return current_page
        if current_page == target_page:
            return current_page

        # 优先点击目标页码直达链接
        direct = page.locator(
            f".pages a[data-curpage='{target_page}'], a[data-curpage='{target_page}']"
        ).first
        try:
            if await direct.count() > 0 and await direct.is_visible(timeout=1_500):
                await direct.click(timeout=3_000)
                await _wait_for_search_results(browser, page)
                continue
        except CaptchaRequiredError:
            raise
        except Exception:
            pass

        # 若目标页码未在当前页码栏展开，先跳到最接近目标方向的可见页码
        step_page: int | None = None
        try:
            visible_pages = await page.evaluate(
                """() => Array.from(document.querySelectorAll('.pages a[data-curpage], a[data-curpage]'))
                    .map(a => parseInt(a.getAttribute('data-curpage') || '', 10))
                    .filter(n => Number.isFinite(n) && n > 0)"""
            )
            if isinstance(visible_pages, list):
                if target_page > current_page:
                    candidates = [p for p in visible_pages if current_page < p <= target_page]
                    step_page = max(candidates) if candidates else None
                else:
                    candidates = [p for p in visible_pages if target_page <= p < current_page]
                    step_page = min(candidates) if candidates else None
        except Exception:
            step_page = None

        if step_page is not None:
            try:
                step_loc = page.locator(
                    f".pages a[data-curpage='{step_page}'], a[data-curpage='{step_page}']"
                ).first
                if await step_loc.count() > 0 and await step_loc.is_visible(timeout=1_500):
                    await step_loc.click(timeout=3_000)
                    await _wait_for_search_results(browser, page)
                    continue
            except CaptchaRequiredError:
                raise
            except Exception:
                pass

        if target_page > current_page:
            next_btn = page.locator("#PageNext, a:has-text('下一页')").first
            try:
                if not await next_btn.is_visible(timeout=1_500):
                    break
                btn_class = (await next_btn.get_attribute("class") or "").lower()
                parent_class = (await next_btn.locator("..").get_attribute("class") or "").lower()
                if "disabled" in btn_class or "disabled" in parent_class:
                    break
                await next_btn.click(timeout=3_000)
                await _wait_for_search_results(browser, page)
                current_page += 1
                continue
            except CaptchaRequiredError:
                raise
            except Exception:
                break
        break

    final_pagination = parse_search_pagination(await page.content())
    return final_pagination.get("current_page") or current_page


async def _paginate_results(
    browser: CNKIBrowser,
    page: Page,
    max_results: int,
    exact_source: str | None = None,
    start_page: int = 1,
) -> tuple[str, dict[str, int | None], bool]:
    """从 `start_page` 起收集当前页及后续翻页 HTML，返回 `(merged_html, pagination, truncated)`。"""
    initial_html = await page.content()
    initial_pagination = parse_search_pagination(initial_html)

    if start_page > 1:
        page_count = initial_pagination.get("page_count")
        if page_count is not None and start_page > page_count:
            return (
                "",
                {
                    "total_hits": initial_pagination.get("total_hits"),
                    "current_page": start_page,
                    "page_count": page_count,
                },
                False,
            )
        await _navigate_to_page(browser, page, start_page)
        first_html = await page.content()
        pagination = parse_search_pagination(first_html)
        if pagination.get("total_hits") is None:
            pagination["total_hits"] = initial_pagination.get("total_hits")
        if pagination.get("page_count") is None:
            pagination["page_count"] = initial_pagination.get("page_count")
    else:
        first_html = initial_html
        pagination = initial_pagination

    html_parts = [first_html]
    pages_fetched = 1
    base_pages = max(1, (max_results + 19) // 20)
    max_pages = min(8, base_pages + (2 if exact_source else 0))

    while pages_fetched < max_pages:
        merged_so_far = _merge_result_html(html_parts)
        current_items = parse_search_results(merged_so_far, exact_source=exact_source)
        if len(current_items) >= max_results:
            break

        next_btn = page.locator("#PageNext, a:has-text('下一页')").first
        try:
            if not await next_btn.is_visible(timeout=2_000):
                break
            btn_class = (await next_btn.get_attribute("class") or "").lower()
            parent_class = (await next_btn.locator("..").get_attribute("class") or "").lower()
            if "disabled" in btn_class or "disabled" in parent_class:
                break

            await next_btn.click()
            await _wait_for_search_results(browser, page)
            html_parts.append(await page.content())
            pages_fetched += 1
        except CaptchaRequiredError:
            raise
        except Exception:
            break

    merged_html = _merge_result_html(html_parts)
    final_items = parse_search_results(merged_html, exact_source=exact_source)

    truncated = False
    if len(final_items) < max_results and pages_fetched >= max_pages:
        last_page = (pagination.get("current_page") or start_page) + pages_fetched - 1
        page_count = pagination.get("page_count")
        if page_count is not None and last_page < page_count:
            truncated = True
        else:
            next_btn = page.locator("#PageNext, a:has-text('下一页')").first
            try:
                if await next_btn.is_visible(timeout=1_000):
                    btn_class = (await next_btn.get_attribute("class") or "").lower()
                    parent_class = (
                        await next_btn.locator("..").get_attribute("class") or ""
                    ).lower()
                    if "disabled" not in btn_class and "disabled" not in parent_class:
                        truncated = True
            except Exception:
                pass

    return merged_html, pagination, truncated


async def _select_simple_field(page: Page, field_code: str) -> None:
    """在一框式检索下拉菜单中选择目标字段。"""
    code = (field_code or "SU").upper()
    if code == "SU":
        return

    trigger = page.locator(".sort-default").first
    try:
        if await trigger.is_visible(timeout=2_000):
            await trigger.click()
            await page.wait_for_timeout(300)
        target = page.locator(f".sort-list li[data-val='{code}']").first
        await target.click(force=True, timeout=3_000)
        await page.wait_for_timeout(200)
    except Exception:
        logger.debug("Field %r not selectable in simple search dropdown; keeping default", code)


async def _fill_simple_input(page: Page, query: str) -> None:
    """填写一框式检索输入框。"""
    selectors = (
        "input.search-input",
        "textarea#txt_SearchText",
        "input#txt_SearchText",
        "input#txt_search",
        "textarea.search-input",
        "input[name='txt_SearchText']",
    )
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=2_500):
                await el.click()
                await el.fill(query)
                return
        except Exception:
            continue
    raise RuntimeError("未找到 CNKI 一框式检索输入框")


async def _fill_professional_expression(page: Page, expression: str) -> None:
    """切换到专业检索面板（如未激活）并填写专业检索表达式。"""
    textarea_selectors = (
        "textarea.textarea-major",
        "textarea.majorSearch",
        "textarea[class*='major']",
    )

    for sel in textarea_selectors:
        try:
            ta = page.locator(sel).first
            if await ta.is_visible(timeout=2_000):
                await ta.click()
                await ta.fill(expression)
                return
        except Exception:
            continue

    # 若默认未停留在“专业检索”标签页，主动点击切换
    tab_selectors = (
        "li[data-id='zyjs']",
        "li a:has-text('专业检索')",
        "li:has-text('专业检索')",
        "a:has-text('专业检索')",
    )
    for tab_sel in tab_selectors:
        try:
            tab = page.locator(tab_sel).first
            if await tab.is_visible(timeout=2_000):
                await tab.click()
                await page.wait_for_timeout(600)
                break
        except Exception:
            continue

    for sel in (*textarea_selectors, "textarea:visible"):
        try:
            ta = page.locator(sel).first
            if await ta.is_visible(timeout=4_000):
                await ta.click()
                await ta.fill(expression)
                return
        except Exception:
            continue

    raise RuntimeError("未找到 CNKI 专业检索表达式输入框")


async def _submit_search(page: Page) -> None:
    """点击检索按钮提交搜索。"""
    for sel in (
        "input.btn-search",
        "input.search-btn",
        "input[value='检索']",
        "button:has-text('检索')",
    ):
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=2_000):
                await btn.click()
                return
        except Exception:
            continue
    await page.keyboard.press("Enter")


async def _execute_professional_search(
    browser: CNKIBrowser,
    expression: str,
    max_results: int = 20,
    exact_source: str | None = None,
    doc_type: tuple[str, str] | None = None,
    source_categories: list[tuple[str, str]] | None = None,
    sort_by: str = "",
    page: int = 1,
) -> tuple[str, list[dict], str, list[str], str, dict[str, int | None], bool]:
    """在独立 Page 会话中执行专业检索，捕获侧边栏分组并处理文献类型、来源类别筛选、排序与翻页。"""
    sidebar_fragments: list[str] = []

    async with browser.page_session() as browser_page:

        async def on_response(response: Any) -> None:
            if "group/result" in response.url:
                try:
                    sidebar_fragments.append(await response.text())
                except Exception:
                    pass

        browser_page.on("response", on_response)
        try:
            await browser.navigate(
                browser_page,
                CNKI_PRO_SEARCH_URL,
                wait_selectors=[
                    "textarea.textarea-major",
                    "li[data-id='zyjs']",
                    "input.btn-search",
                ],
            )
            await _fill_professional_expression(browser_page, expression)
            await _submit_search(browser_page)
            await _wait_for_search_results(browser, browser_page)

            applied_doc_type = ""
            if doc_type:
                applied_doc_type = await _apply_doc_type(browser, browser_page, doc_type)
                if applied_doc_type:
                    sidebar_fragments.clear()
                    await browser_page.wait_for_timeout(800)

            await _trigger_sidebar_groups(browser_page)

            applied_categories = (
                await _apply_source_categories(browser, browser_page, source_categories)
                if source_categories
                else []
            )
            applied_sort = await _apply_sort_by(browser, browser_page, sort_by) if sort_by else ""

            merged_html, pagination, truncated = await _paginate_results(
                browser,
                browser_page,
                max_results=max_results,
                exact_source=exact_source,
                start_page=page,
            )
            sidebar = _merge_sidebar_groups(sidebar_fragments)
            return (
                merged_html,
                sidebar,
                applied_doc_type,
                applied_categories,
                applied_sort,
                pagination,
                truncated,
            )
        finally:
            browser_page.remove_listener("response", on_response)


async def _execute_simple_search(
    browser: CNKIBrowser,
    query: str,
    field: str = "SU",
    max_results: int = 20,
    doc_type: tuple[str, str] | None = None,
    source_categories: list[tuple[str, str]] | None = None,
    sort_by: str = "",
    page: int = 1,
) -> tuple[str, list[dict], str, list[str], str, dict[str, int | None], bool]:
    """在独立 Page 会话中执行一框式检索，捕获侧边栏分组并处理文献类型、来源类别筛选、排序与翻页。"""
    sidebar_fragments: list[str] = []

    async with browser.page_session() as browser_page:

        async def on_response(response: Any) -> None:
            if "group/result" in response.url:
                try:
                    sidebar_fragments.append(await response.text())
                except Exception:
                    pass

        browser_page.on("response", on_response)
        try:
            await browser.navigate(
                browser_page,
                CNKI_SIMPLE_SEARCH_URL,
                wait_selectors=["input.search-input", "#txt_SearchText", "#txt_search"],
            )
            await _select_simple_field(browser_page, field)
            await _fill_simple_input(browser_page, query)
            await _submit_search(browser_page)
            await _wait_for_search_results(browser, browser_page)

            applied_doc_type = ""
            if doc_type:
                applied_doc_type = await _apply_doc_type(browser, browser_page, doc_type)
                if applied_doc_type:
                    sidebar_fragments.clear()
                    await browser_page.wait_for_timeout(800)

            await _trigger_sidebar_groups(browser_page)

            applied_categories = (
                await _apply_source_categories(browser, browser_page, source_categories)
                if source_categories
                else []
            )
            applied_sort = await _apply_sort_by(browser, browser_page, sort_by) if sort_by else ""

            merged_html, pagination, truncated = await _paginate_results(
                browser,
                browser_page,
                max_results=max_results,
                start_page=page,
            )
            sidebar = _merge_sidebar_groups(sidebar_fragments)
            return (
                merged_html,
                sidebar,
                applied_doc_type,
                applied_categories,
                applied_sort,
                pagination,
                truncated,
            )
        finally:
            browser_page.remove_listener("response", on_response)


def _deduplicate_citations(items: list[dict]) -> list[dict]:
    """按标题去重引文列表，保持原始顺序。"""
    seen: set[str] = set()
    unique: list[dict] = []
    for item in items:
        key = item.get("title", "") or item.get("url", "")
        if key and key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


_CITATION_ENDPOINT_ALIASES: dict[str, tuple[str, ...]] = {
    "references": ("/literature/references",),
    "citations": ("/literature/citations",),
    "coreferences": ("/literature/coreferences", "/literature/co-references"),
    "secondreferences": ("/literature/secondreferences", "/literature/second-references"),
    "secondcitations": ("/literature/secondcitations", "/literature/second-citations"),
}

_CITATION_TAB_DOM_IDS: dict[str, list[str]] = {
    "references": ["references"],
    "citations": ["citations"],
    "coreferences": ["coreferences", "co-references"],
    "secondreferences": ["secondreferences", "second-references"],
    "secondcitations": ["secondcitations", "second-citations"],
}


async def _fetch_article_with_network(
    browser: CNKIBrowser,
    url: str,
    tabs: list[str],
    capture_extras: bool = False,
) -> dict[str, Any]:
    """单次打开文章详情页，同时抓取 HTML 与 `citation-api` / 推荐接口数据。"""
    captured: dict[str, list[dict]] = {ep: [] for ep in VALID_CITATION_TABS}
    counts: dict[str, Any] = {}
    similar: list[dict] = []
    domains: list[dict] = []

    async with browser.page_session() as page:

        async def on_response(response: Any) -> None:
            resp_url = response.url
            is_citation = "citation-api" in resp_url
            is_extra = capture_extras and (
                "recommend/similar" in resp_url or "starter/domains" in resp_url
            )
            if not is_citation and not is_extra:
                return

            try:
                data = json.loads(await response.text())
            except Exception:
                return

            inner = data.get("data", {}) if isinstance(data, dict) else {}

            if "/quotations/metrics" in resp_url and isinstance(inner, list):
                for entry in inner:
                    if isinstance(entry, dict) and entry.get("name"):
                        counts[str(entry["name"])] = entry.get("value", "")
                return

            for ep, patterns in _CITATION_ENDPOINT_ALIASES.items():
                if any(pat in resp_url for pat in patterns):
                    captured[ep].extend(parse_citation_api_response(data))
                    return

            if capture_extras and "recommend/similar" in resp_url:
                similar.extend(parse_similar_articles(data))
                return

            if capture_extras and "starter/domains" in resp_url:
                domains.extend(parse_domains(data))
                return

        page.on("response", on_response)
        try:
            await browser.navigate(
                page,
                url,
                wait_selectors=[".brief", ".wx-tit", "h1", "#ChDivSummary", ".abstract-text"],
            )
            await page.wait_for_timeout(1_200)

            # 分段渐进滚动并定位引文模块，确保触发视口懒加载监听
            for y in (600, 1200, 1800, 2400, 3200):
                await page.evaluate(f"window.scrollTo(0, {y})")
                await page.wait_for_timeout(450)

            await page.evaluate(
                """() => {
                    const el = document.querySelector('#quoted-references, li[data-id="references"], a#references');
                    if (el) el.scrollIntoView({ block: 'center' });
                }"""
            )
            await page.wait_for_timeout(2_500)

            for tab in tabs:
                if tab == "references":
                    continue
                dom_ids = _CITATION_TAB_DOM_IDS.get(tab, [tab])
                await page.evaluate(
                    """(tabIds) => {
                        for (const id of tabIds) {
                            const el = document.querySelector(`li[data-id="${id}"], a#${id}`);
                            if (el) {
                                el.scrollIntoView({ block: 'center' });
                                el.click();
                                break;
                            }
                        }
                    }""",
                    dom_ids,
                )
                await page.wait_for_timeout(1_800)

            html = await page.content()
            deduped = {ep: _deduplicate_citations(captured[ep]) for ep in VALID_CITATION_TABS}
            return {
                "html": html,
                "counts": counts,
                "tabs": deduped,
                "similar": similar,
                "domains": domains,
            }
        finally:
            page.remove_listener("response", on_response)


# ─────────────────────────────────────────────────────────────
# 异步业务函数（供 server.py 直接调用）
# ─────────────────────────────────────────────────────────────


async def search_papers(
    browser: CNKIBrowser,
    query: str,
    author: str = "",
    first_author: str = "",
    corresponding_author: str = "",
    organization: str = "",
    keyword: str = "",
    source: str = "",
    exact_source: bool = False,
    year_from: int | None = None,
    year_to: int | None = None,
    fund: str = "",
    classification: str = "",
    min_citations: int | None = None,
    field: str = "SU",
    max_results: int = 20,
    doc_type: str = "",
    source_categories: list[str] | str | None = None,
    sort_by: str = "",
    page: int = 1,
) -> dict:
    """检索 CNKI 学术论文。

    若包含结构化筛选条件、`source` 参数、或 `field == "LY"` 且 `exact_source=True`，
    自动构建专业检索表达式执行检索，并在要求精确来源时对结果的 `source` 做严格匹配过滤防串刊；
    支持通过 `doc_type`（如学术期刊、学位论文、博士、硕士、会议、报纸等）筛选文献类型，
    通过 `source_categories` 按侧边栏“来源类别”（如北大核心、CSSCI、CSCD、SCI、EI、AMI、WJCI）筛选，
    以及通过 `sort_by`（`FFD`/`PT`/`CF`/`DFR`/`ZH`）排序与 `page` 指定起始页码。
    """
    raw_query = query or ""
    field_upper = (field or "SU").upper()
    limit = max(1, int(max_results if max_results is not None else 20))
    target_page = max(1, int(page if page is not None else 1))
    norm_categories = normalize_source_categories(source_categories)
    try:
        norm_doc_type = normalize_doc_type(doc_type)
    except ValueError as exc:
        return {
            "error": "invalid_doc_type",
            "message": str(exc),
            "expression": "",
            "count": 0,
            "total_results": 0,
            "total_hits": None,
            "page": target_page,
            "page_count": None,
            "truncated": False,
            "results": [],
            "sidebar": [],
        }
    try:
        norm_sort = normalize_sort_by(sort_by)
    except ValueError as exc:
        return {
            "error": "invalid_sort_by",
            "message": str(exc),
            "expression": "",
            "count": 0,
            "total_results": 0,
            "total_hits": None,
            "page": target_page,
            "page_count": None,
            "truncated": False,
            "results": [],
            "sidebar": [],
        }

    parsed = parse_natural_query(raw_query)

    final_author = (author or "").strip() or parsed.get("author", "")
    final_org = (organization or "").strip() or parsed.get("organization", "")
    final_keyword = (keyword or "").strip() or parsed.get("keyword", "")
    final_source = (source or "").strip() or parsed.get("source", "")
    final_exact_source = bool(exact_source) or bool(parsed.get("exact_source", False))
    final_fund = (fund or "").strip() or parsed.get("fund", "")
    final_year_from = year_from if year_from is not None else parsed.get("year_from")
    final_year_to = year_to if year_to is not None else parsed.get("year_to")
    final_title = parsed.get("title", "")
    final_abstract = parsed.get("abstract", "")
    final_fulltext = parsed.get("fulltext", "")
    final_first_author = (first_author or "").strip() or parsed.get("first_author", "")
    final_corr_author = (corresponding_author or "").strip() or parsed.get(
        "corresponding_author", ""
    )
    final_clc = (classification or "").strip() or parsed.get("classification", "")
    final_min_citations = (
        min_citations if min_citations is not None else parsed.get("min_citations")
    )
    final_query = parsed.get("query", "")

    # 确定是否需要对返回结果做精确刊名过滤
    target_exact_source: str | None = None
    if final_exact_source:
        if final_source:
            target_exact_source = _normalize_source_name(final_source)
        elif field_upper == "LY" and final_query:
            target_exact_source = _normalize_source_name(final_query)

    use_professional = any(
        [
            final_author,
            final_org,
            final_keyword,
            final_source,
            final_fund,
            final_year_from is not None,
            final_year_to is not None,
            final_title,
            final_abstract,
            final_fulltext,
            final_first_author,
            final_corr_author,
            final_clc,
            final_min_citations is not None,
            field_upper == "LY" and final_exact_source,
        ]
    )

    if use_professional:
        expression = build_expression(
            query=final_query,
            author=final_author,
            organization=final_org,
            keyword=final_keyword,
            source=final_source,
            exact_source=final_exact_source,
            year_from=final_year_from,
            year_to=final_year_to,
            fund=final_fund,
            field=field_upper,
            title=final_title,
            abstract=final_abstract,
            fulltext=final_fulltext,
            first_author=final_first_author,
            corresponding_author=final_corr_author,
            classification=final_clc,
            min_citations=final_min_citations,
        )
        if not expression:
            return {
                "error": "empty_query",
                "expression": "",
                "count": 0,
                "total_results": 0,
                "total_hits": None,
                "page": target_page,
                "page_count": None,
                "truncated": False,
                "results": [],
                "sidebar": [],
            }
        (
            html,
            sidebar,
            applied_doc_type,
            applied_categories,
            applied_sort,
            pagination,
            truncated,
        ) = await _execute_professional_search(
            browser,
            expression=expression,
            max_results=limit,
            exact_source=target_exact_source,
            doc_type=norm_doc_type,
            source_categories=norm_categories,
            sort_by=norm_sort,
            page=target_page,
        )
    else:
        search_term = final_query or raw_query.strip()
        if not search_term:
            return {
                "error": "empty_query",
                "expression": "",
                "count": 0,
                "total_results": 0,
                "total_hits": None,
                "page": target_page,
                "page_count": None,
                "truncated": False,
                "results": [],
                "sidebar": [],
            }
        (
            html,
            sidebar,
            applied_doc_type,
            applied_categories,
            applied_sort,
            pagination,
            truncated,
        ) = await _execute_simple_search(
            browser,
            query=search_term,
            field=field_upper,
            max_results=limit,
            doc_type=norm_doc_type,
            source_categories=norm_categories,
            sort_by=norm_sort,
            page=target_page,
        )
        expression = f"一框式检索 [{field_upper}]: {search_term}"

    results = parse_search_results(html, exact_source=target_exact_source)[:limit]

    response: dict[str, Any] = {
        "expression": expression,
        "count": len(results),
        "total_results": len(results),
        "total_hits": pagination.get("total_hits"),
        "page": pagination.get("current_page") or target_page,
        "page_count": pagination.get("page_count"),
        "truncated": truncated,
        "results": results,
        "sidebar": sidebar,
    }
    if target_exact_source:
        response["exact_source"] = target_exact_source
    if applied_doc_type:
        response["doc_type"] = applied_doc_type
    if norm_categories:
        response["source_categories"] = applied_categories
    if applied_sort:
        response["sort_by"] = applied_sort
    return response


async def search_professional(
    browser: CNKIBrowser,
    expression: str,
    max_results: int = 20,
    doc_type: str = "",
    source_categories: list[str] | str | None = None,
    sort_by: str = "",
    page: int = 1,
) -> dict:
    """使用原始 CNKI 专业检索表达式检索文献。"""
    expr = (expression or "").strip()
    target_page = max(1, int(page if page is not None else 1))
    if not expr:
        return {
            "error": "expression is required",
            "expression": "",
            "count": 0,
            "total_results": 0,
            "total_hits": None,
            "page": target_page,
            "page_count": None,
            "truncated": False,
            "results": [],
            "sidebar": [],
        }

    limit = max(1, int(max_results if max_results is not None else 20))
    norm_categories = normalize_source_categories(source_categories)
    try:
        norm_doc_type = normalize_doc_type(doc_type)
    except ValueError as exc:
        return {
            "error": "invalid_doc_type",
            "message": str(exc),
            "expression": expr,
            "count": 0,
            "total_results": 0,
            "total_hits": None,
            "page": target_page,
            "page_count": None,
            "truncated": False,
            "results": [],
            "sidebar": [],
        }
    try:
        norm_sort = normalize_sort_by(sort_by)
    except ValueError as exc:
        return {
            "error": "invalid_sort_by",
            "message": str(exc),
            "expression": expr,
            "count": 0,
            "total_results": 0,
            "total_hits": None,
            "page": target_page,
            "page_count": None,
            "truncated": False,
            "results": [],
            "sidebar": [],
        }

    (
        html,
        sidebar,
        applied_doc_type,
        applied_categories,
        applied_sort,
        pagination,
        truncated,
    ) = await _execute_professional_search(
        browser,
        expr,
        max_results=limit,
        doc_type=norm_doc_type,
        source_categories=norm_categories,
        sort_by=norm_sort,
        page=target_page,
    )
    results = parse_search_results(html)[:limit]

    response: dict[str, Any] = {
        "expression": expr,
        "count": len(results),
        "total_results": len(results),
        "total_hits": pagination.get("total_hits"),
        "page": pagination.get("current_page") or target_page,
        "page_count": pagination.get("page_count"),
        "truncated": truncated,
        "results": results,
        "sidebar": sidebar,
    }
    if applied_doc_type:
        response["doc_type"] = applied_doc_type
    if norm_categories:
        response["source_categories"] = applied_categories
    if applied_sort:
        response["sort_by"] = applied_sort
    return response


def _norm_title_for_match(title: str | None) -> str:
    """规范化标题用于批量导出记录与检索结果行的对齐校验。"""
    if not title:
        return ""
    cleaned = _BADGE_RE.sub("", title).lower()
    return re.sub(r"[\s\W_]+", "", cleaned)


def _titles_match(t1: str | None, t2: str | None) -> bool:
    n1 = _norm_title_for_match(t1)
    n2 = _norm_title_for_match(t2)
    if not n1 or not n2:
        return False
    return n1 == n2 or n1 in n2 or n2 in n1


async def export_citations(
    browser: CNKIBrowser,
    export_ids: list[str] | None = None,
    urls: list[str] | None = None,
    output_path: str | None = None,
) -> dict:
    """通过知网 `dm8/API/GetExport` 接口批量导出 `GB/T 7714` 国标参考文献、EndNote 与标准 RIS 题录。

    支持直接传入检索结果中的 `export_ids`（无需打开详情页，秒级批量返回），
    或传入文章详情页 `urls`（自动解析详情页 `input#export-id` 后导出）；
    传入 `output_path` 时将标准 RIS 文本写入目标文件。
    """
    target_ids: list[str] = [str(eid).strip() for eid in (export_ids or []) if str(eid).strip()]

    for raw_url in urls or []:
        u = str(raw_url).strip()
        if not u:
            continue
        html = await browser.get_page_html(
            u,
            wait_selectors=["#export-id", ".brief", ".wx-tit", "h1"],
        )
        detail = parse_article_detail(html)
        if detail.get("export_id"):
            target_ids.append(detail["export_id"])

    if not target_ids:
        return {
            "count": 0,
            "gbt7714": [],
            "endnote": [],
            "ris": "",
            "records": [],
            "output_path": None,
        }

    all_gbt: list[str] = []
    all_endnote: list[str] = []
    all_records: list[dict] = []
    warmed_up = False

    async def _post_ids(ids_slice: list[str]) -> dict:
        nonlocal warmed_up
        form = {
            "filename": ",".join(ids_slice),
            "uniplatform": "NZKPT",
            "displaymode": "GBTREFER,elearning,EndNote",
        }
        raw = await browser.post_form(CNKI_EXPORT_API_URL, form=form)
        parsed = parse_get_export_response(raw)

        # 若首次冷会话尚未种下 kns.cnki.net Cookie 导致返回空数据，预热一次搜索页后重发
        if not parsed["gbt7714"] and not parsed["records"] and not warmed_up:
            warmed_up = True
            try:
                await browser.get_page_html(
                    CNKI_SIMPLE_SEARCH_URL,
                    wait_selectors=["input.search-input", "#txt_SearchText", "body"],
                )
                raw = await browser.post_form(CNKI_EXPORT_API_URL, form=form)
                parsed = parse_get_export_response(raw)
            except CaptchaRequiredError:
                raise
            except Exception as exc:
                logger.debug(
                    "Session warmup before GetExport retry failed (%s)", type(exc).__name__
                )

        return parsed

    chunk_size = 50
    for start in range(0, len(target_ids), chunk_size):
        chunk = target_ids[start : start + chunk_size]
        parsed_chunk = await _post_ids(chunk)

        # 容错：若传入多条 ID 但服务端只处理了首条，自动逐条补齐剩余 ID
        got_count = max(len(parsed_chunk["gbt7714"]), len(parsed_chunk["records"]))
        if len(chunk) > 1 and got_count == 1:
            for single_id in chunk[1:]:
                extra = await _post_ids([single_id])
                parsed_chunk["gbt7714"].extend(extra["gbt7714"])
                parsed_chunk["endnote"].extend(extra["endnote"])
                parsed_chunk["records"].extend(extra["records"])

        all_gbt.extend(parsed_chunk["gbt7714"])
        all_endnote.extend(parsed_chunk["endnote"])
        all_records.extend(parsed_chunk["records"])

    if len(all_gbt) == len(all_records):
        for rec, gbt in zip(all_records, all_gbt, strict=True):
            rec.setdefault("gbt7714", gbt)

    ris_text = records_to_ris(all_records)
    saved_path: str | None = None
    if output_path and str(output_path).strip():
        out_p = Path(str(output_path).strip()).expanduser()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(ris_text, encoding="utf-8")
        saved_path = str(out_p)

    return {
        "count": max(len(all_gbt), len(all_records)),
        "gbt7714": all_gbt,
        "endnote": all_endnote,
        "ris": ris_text,
        "records": all_records,
        "output_path": saved_path,
    }


async def save_to_library(
    browser: CNKIBrowser | None,
    target: str,
    export_ids: list[str] | None = None,
    urls: list[str] | None = None,
    pdf_paths: list[str] | None = None,
    vault: str | None = None,
    into: str = "papers",
) -> dict:
    """将知网文献批量导入到本机 Zotero（Connector 本地 API）或 Agentero（CLI RIS/PDF 入库）。"""
    dest = (target or "").strip().lower()
    if dest not in ("zotero", "agentero"):
        return {
            "success": False,
            "error": "invalid_target",
            "message": f"不支持的目标文献库 {target!r}，可选值：zotero、agentero",
        }

    records: list[dict[str, Any]] = []
    gbt7714: list[str] = []
    if export_ids or urls:
        if browser is None:
            return {
                "success": False,
                "target": dest,
                "error": "browser_required",
                "message": "导出 export_ids 或 urls 需要活动的浏览器实例",
            }
        exported = await export_citations(browser, export_ids=export_ids, urls=urls)
        records = exported.get("records", [])
        gbt7714 = exported.get("gbt7714", [])

    if dest == "zotero":
        res = await push_to_zotero(records, pdf_paths=pdf_paths)
    else:
        res = await push_to_agentero(records, vault=vault, into=into, pdf_paths=pdf_paths)

    if gbt7714:
        res["gbt7714"] = gbt7714
    return res


async def _enrich_detail_with_export(browser: CNKIBrowser, detail: dict[str, Any]) -> None:
    """当详情页存在 `export_id` 且浏览器支持 `post_form` 时，非阻断补齐 `gbt7714` 及缺失元数据。"""
    export_id = detail.get("export_id", "")
    if not export_id or not hasattr(browser, "post_form"):
        detail.setdefault("gbt7714", "")
        return

    try:
        exported = await export_citations(browser, export_ids=[export_id])
        if exported.get("gbt7714"):
            detail["gbt7714"] = exported["gbt7714"][0]
        else:
            detail.setdefault("gbt7714", "")

        if exported.get("records"):
            rec = exported["records"][0]
            if rec.get("issn") and not detail.get("issn"):
                detail["issn"] = rec["issn"]
            for key in (
                "abstract",
                "volume",
                "issue",
                "pages",
                "page_count",
                "doi",
                "advisor",
                "degree",
                "university",
            ):
                if not detail.get(key) and rec.get(key):
                    detail[key] = rec[key]
            if not detail.get("keywords") and rec.get("keywords"):
                detail["keywords"] = rec["keywords"]
            if not detail.get("organizations") and rec.get("organizations"):
                detail["organizations"] = rec["organizations"]
            if detail.get("doi") and not detail.get("doi_url"):
                detail["doi_url"] = f"https://link.cnki.net/doi/{detail['doi']}"
    except Exception as exc:
        logger.debug("Optional GetExport enrichment on detail skipped (%s)", type(exc).__name__)
        detail.setdefault("gbt7714", "")


async def get_article_detail(
    browser: CNKIBrowser,
    url: str,
    include_citations: bool = False,
) -> dict:
    """获取单篇知网论文详情；当 `include_citations=True` 时在同一次访问中附带引文网络数据。"""
    target_url = (url or "").strip()
    if not target_url:
        return {"error": "url is required"}

    if not include_citations:
        html = await browser.get_page_html(
            target_url,
            wait_selectors=[".brief", ".wx-tit", "h1", "#ChDivSummary", ".abstract-text"],
        )
        detail = parse_article_detail(html)
        detail["url"] = target_url
        await _enrich_detail_with_export(browser, detail)
        return detail

    bundle = await _fetch_article_with_network(
        browser,
        target_url,
        tabs=["references", "citations"],
        capture_extras=True,
    )
    detail = parse_article_detail(bundle["html"])
    detail["url"] = target_url
    await _enrich_detail_with_export(browser, detail)
    detail["references"] = bundle["tabs"]["references"]
    detail["citations"] = bundle["tabs"]["citations"]
    detail["citation_counts"] = bundle["counts"]
    detail["_counts"] = bundle["counts"]
    if bundle["similar"]:
        detail["similar_articles"] = bundle["similar"]
    if bundle["domains"]:
        detail["keyword_domains"] = bundle["domains"]
    return detail


async def get_article_citations(
    browser: CNKIBrowser,
    url: str,
    tabs: list[str] | None = None,
) -> dict:
    """获取论文的引文网络（参考文献、引证文献、共引文献、二级引文等）。"""
    target_url = (url or "").strip()
    if not target_url:
        return {"error": "url is required"}

    selected_tabs: list[str] = []
    if tabs:
        selected_tabs = [t for t in tabs if t in VALID_CITATION_TABS]
    if not selected_tabs:
        selected_tabs = ["references", "citations"]

    bundle = await _fetch_article_with_network(
        browser,
        target_url,
        tabs=selected_tabs,
        capture_extras=False,
    )

    result: dict[str, Any] = {
        "url": target_url,
        "counts": bundle["counts"],
        "_counts": bundle["counts"],
    }
    for tab in selected_tabs:
        result[tab] = bundle["tabs"].get(tab, [])
    return result


async def search_papers_with_abstracts(
    browser: CNKIBrowser,
    query: str,
    mode: str = "basic",
    **search_kwargs: Any,
) -> dict:
    """检索论文并批量补充摘要、关键词与国标引文（`mode='basic'` 走 `GetExport` 批量极速通道，`mode='full'` 含引文网络）。"""
    allowed_keys = {
        "author",
        "first_author",
        "corresponding_author",
        "organization",
        "keyword",
        "source",
        "exact_source",
        "year_from",
        "year_to",
        "fund",
        "classification",
        "min_citations",
        "field",
        "max_results",
        "doc_type",
        "source_categories",
        "sort_by",
        "page",
    }
    filtered_kwargs = {
        k: v for k, v in search_kwargs.items() if k in allowed_keys and v is not None
    }
    filtered_kwargs.setdefault("max_results", 10)

    normalized_mode = (mode or "basic").strip().lower()
    if normalized_mode not in ("basic", "full"):
        normalized_mode = "basic"

    search_result = await search_papers(browser, query=query, **filtered_kwargs)
    results = search_result.get("results", [])
    if not results:
        search_result["abstracts_fetched"] = 0
        search_result["mode"] = normalized_mode
        return search_result

    # ── basic 模式：优先通过 dm8/API/GetExport 一次性批量拉取全部摘要、关键词与 GB/T 7714 引文 ──
    if normalized_mode == "basic":
        indexed_ids = [
            (idx, item["export_id"]) for idx, item in enumerate(results) if item.get("export_id")
        ]
        if indexed_ids and hasattr(browser, "post_form"):
            try:
                exported = await export_citations(
                    browser,
                    export_ids=[eid for _, eid in indexed_ids],
                )
                records = exported.get("records", [])
                gbt_list = exported.get("gbt7714", [])

                matched_map: dict[int, int] = {}
                used_rec_indices: set[int] = set()

                # 第一轮：按请求序号 + 规范化标题双重核对
                for k, (res_idx, _) in enumerate(indexed_ids):
                    if k < len(records) and _titles_match(
                        results[res_idx].get("title"), records[k].get("title")
                    ):
                        matched_map[res_idx] = k
                        used_rec_indices.add(k)

                # 第二轮：对序号偏移的条目按规范化标题全局匹配
                for _, (res_idx, _) in enumerate(indexed_ids):
                    if res_idx in matched_map:
                        continue
                    for rec_idx, rec in enumerate(records):
                        if rec_idx in used_rec_indices:
                            continue
                        if _titles_match(results[res_idx].get("title"), rec.get("title")):
                            matched_map[res_idx] = rec_idx
                            used_rec_indices.add(rec_idx)
                            break

                # 第三轮：若返回条数与请求条数严格一致，对个别特殊符号标题按位置兜底对齐
                if len(records) == len(indexed_ids):
                    for k, (res_idx, _) in enumerate(indexed_ids):
                        if res_idx not in matched_map and k not in used_rec_indices:
                            matched_map[res_idx] = k
                            used_rec_indices.add(k)

                for res_idx, rec_idx in matched_map.items():
                    rec = records[rec_idx]
                    target_item = results[res_idx]
                    target_item["abstract"] = rec.get("abstract", "")
                    target_item["keywords"] = rec.get("keywords", [])
                    target_item["gbt7714"] = (
                        gbt_list[rec_idx] if rec_idx < len(gbt_list) else rec.get("gbt7714", "")
                    )
                    target_item["organization"] = rec.get("organization", "")
                    target_item["organizations"] = rec.get("organizations", [])
                    for meta_key in ("volume", "issue", "pages", "doi", "issn"):
                        if rec.get(meta_key):
                            target_item[meta_key] = rec[meta_key]
            except CaptchaRequiredError:
                raise
            except Exception as exc:
                logger.warning(
                    "Batch GetExport in search_papers_with_abstracts failed (%s); falling back",
                    type(exc).__name__,
                )

        fetched = 0
        for idx, item in enumerate(results):
            if item.get("abstract"):
                fetched += 1
                continue
            article_url = item.get("url", "")
            if not article_url:
                item.setdefault("abstract", "")
                item.setdefault("keywords", [])
                continue
            try:
                detail = await get_article_detail(browser, article_url, include_citations=False)
                item["abstract"] = detail.get("abstract", "")
                item["keywords"] = detail.get("keywords", [])
                item["organizations"] = detail.get("organizations", [])
                item["organization"] = "; ".join(detail.get("organizations", []))
                item["fund"] = detail.get("fund", "")
                item["doi"] = detail.get("doi", "")
                if detail.get("gbt7714") and not item.get("gbt7714"):
                    item["gbt7714"] = detail["gbt7714"]
                for meta_key in ("volume", "issue", "pages", "issn"):
                    if detail.get(meta_key) and not item.get(meta_key):
                        item[meta_key] = detail[meta_key]
                fetched += 1
            except CaptchaRequiredError:
                raise
            except Exception as exc:
                logger.warning(
                    "Fallback detail fetch failed for %r (%s)",
                    item.get("title", "")[:40],
                    type(exc).__name__,
                )
                item.setdefault("abstract", "")
                item.setdefault("keywords", [])
            if idx < len(results) - 1:
                await asyncio.sleep(0.2)

        search_result["abstracts_fetched"] = fetched
        search_result["mode"] = normalized_mode
        return search_result

    # ── full 模式：单页访问同时提取详情与引文网络 ──
    fetched = 0
    for idx, item in enumerate(results):
        article_url = item.get("url", "")
        if not article_url:
            continue

        try:
            bundle = await _fetch_article_with_network(
                browser,
                article_url,
                tabs=["references", "citations"],
                capture_extras=True,
            )
            detail = parse_article_detail(bundle["html"])
            await _enrich_detail_with_export(browser, detail)
            item["abstract"] = detail.get("abstract", "")
            item["keywords"] = detail.get("keywords", [])
            item["organizations"] = detail.get("organizations", [])
            item["fund"] = detail.get("fund", "")
            item["doi"] = detail.get("doi", "")
            if detail.get("gbt7714"):
                item["gbt7714"] = detail["gbt7714"]
            item["references"] = bundle["tabs"]["references"]
            item["citations"] = bundle["tabs"]["citations"]
            item["similar_articles"] = bundle["similar"]
            item["keyword_domains"] = bundle["domains"]
            item["_counts"] = bundle["counts"]
            fetched += 1
        except CaptchaRequiredError:
            raise
        except Exception as exc:
            logger.warning(
                "Failed fetching article detail for %r (%s)",
                item.get("title", "")[:40],
                type(exc).__name__,
            )
            item.setdefault("abstract", "")
            item.setdefault("keywords", [])
            item.setdefault("references", [])
            item.setdefault("citations", [])
            item.setdefault("similar_articles", [])
            item.setdefault("keyword_domains", [])
            item.setdefault("_counts", {})

        if idx < len(results) - 1:
            await asyncio.sleep(0.3)

    search_result["abstracts_fetched"] = fetched
    search_result["mode"] = normalized_mode
    return search_result


_LOGIN_REQUIRED_MESSAGE = (
    "当前非校园网环境或尚未具备机构下载权限，请运行 cnki-mcp --auth --carsi 完成高校 CARSI/机构登录"
)

_PDF_DOWNLOAD_SELECTORS = (
    "#pdfDown",
    "li.btn-dlpdf a",
    ".btn-dlpdf a",
    "a:has-text('PDF下载')",
    "a[href*='pdfdown']",
    "a[name='pdfDown']",
)

_INLINE_LOGIN_SELECTORS = (
    "#Ecp_top_login_layer",
    ".ecp_top-login",
    ".login-box",
    'iframe[src*="login"]',
)

_LOGIN_URL_KEYWORDS = ("login", "fsso", "errormsg")
_LOGIN_TEXT_KEYWORDS = ("登录", "权限", "机构", "账号")


class _LoginInterceptedError(Exception):
    """点击下载后快速识别到未登录弹窗或登录层时，用于立即中断 expect_download 等待。"""


async def _is_locator_visible(page: Page, selector: str) -> bool:
    """检查页面上给定选择器的任意前几个节点是否处于可见状态。"""
    try:
        loc = page.locator(selector)
        count = await loc.count()
        if count <= 0:
            return False
        if count == 1 or not hasattr(loc, "nth"):
            return bool(await loc.first.is_visible())
        for idx in range(min(count, 5)):
            if await loc.nth(idx).is_visible():
                return True
        return False
    except Exception:
        return False


async def _has_login_interception(
    browser: CNKIBrowser,
    page: Page,
    target_url: str,
    popup_pages: list[Page],
    pre_visible_login_selectors: set[str],
    elapsed_sec: float,
) -> bool:
    """检查是否弹出登录/权限新标签页，或当前详情页内弹出了知网登录层。"""
    for popup in list(popup_pages):
        if _is_page_closed_safe(popup):
            continue
        await _ensure_no_captcha(browser, popup)
        popup_url = (getattr(popup, "url", "") or "").lower()
        if any(kw in popup_url for kw in _LOGIN_URL_KEYWORDS):
            return True
        try:
            popup_text = await popup.evaluate(
                "() => {\n"
                "  const title = document.title || '';\n"
                "  const body = document.body ? (document.body.innerText || '').slice(0, 1000) : '';\n"
                "  return `${title}\\n${body}`;\n"
                "}"
            )
            if isinstance(popup_text, str) and any(kw in popup_text for kw in _LOGIN_TEXT_KEYWORDS):
                return True
        except Exception:
            pass

    current_url = (getattr(page, "url", "") or "").lower()
    orig_url_lower = target_url.lower()
    if current_url and any(
        kw in current_url and kw not in orig_url_lower for kw in _LOGIN_URL_KEYWORDS
    ):
        return True

    for sel in _INLINE_LOGIN_SELECTORS:
        if await _is_locator_visible(page, sel):
            if sel not in pre_visible_login_selectors:
                return True
            if elapsed_sec >= 2.0 and sel in ("#Ecp_top_login_layer", 'iframe[src*="login"]'):
                return True

    return False


async def _attempt_pdf_download_once(browser: CNKIBrowser, target_url: str) -> dict:
    """执行单次详情页 PDF 下载尝试（含快速未登录拦截识别）。"""
    async with browser.page_session() as page:
        await browser.navigate(
            page,
            target_url,
            wait_selectors=[".brief", ".wx-tit", "#pdfDown", ".btn-dlpdf"],
        )

        pdf_btn = None
        for sel in _PDF_DOWNLOAD_SELECTORS:
            locator = page.locator(sel).first
            if await locator.count() > 0:
                pdf_btn = locator
                break

        if pdf_btn is None:
            return {
                "success": False,
                "error": "no_pdf_download_link",
                "message": "页面未找到 PDF 下载按钮（该文献可能仅提供 CAJ 或在线阅读）",
                "url": target_url,
            }

        btn_class = (await pdf_btn.get_attribute("class") or "").lower()
        if "notlogged" in btn_class:
            return {
                "success": False,
                "error": "login_required",
                "message": _LOGIN_REQUIRED_MESSAGE,
                "url": target_url,
            }

        pre_visible_login_selectors: set[str] = set()
        for sel in _INLINE_LOGIN_SELECTORS:
            if await _is_locator_visible(page, sel):
                pre_visible_login_selectors.add(sel)

        download_timeout = min(getattr(browser.config, "timeout", 60_000), 60_000)
        popup_pages: list[Page] = []
        popup_event = asyncio.Event()

        def _on_popup(new_page: Page) -> None:
            popup_pages.append(new_page)
            popup_event.set()

        async def _watch_login_interception() -> bool:
            start_ts = asyncio.get_running_loop().time()
            try:
                await asyncio.wait_for(popup_event.wait(), timeout=0.05)
            except TimeoutError:
                pass

            while True:
                elapsed = asyncio.get_running_loop().time() - start_ts
                if await _has_login_interception(
                    browser,
                    page,
                    target_url,
                    popup_pages,
                    pre_visible_login_selectors,
                    elapsed,
                ):
                    return True
                popup_event.clear()
                try:
                    await asyncio.wait_for(popup_event.wait(), timeout=0.2)
                except TimeoutError:
                    pass

        page.on("popup", _on_popup)
        try:
            async with page.expect_download(timeout=download_timeout) as dl_info:
                try:
                    await pdf_btn.click()
                except BaseException:
                    raw_val = getattr(dl_info, "value", None)
                    if asyncio.iscoroutine(raw_val):
                        raw_val.close()
                    raise

                dl_task = asyncio.ensure_future(dl_info.value)
                watch_task = asyncio.create_task(_watch_login_interception())
                try:
                    done, _ = await asyncio.wait(
                        {dl_task, watch_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if dl_task in done:
                        if not watch_task.done():
                            watch_task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await watch_task
                        download = await dl_task
                    else:
                        dl_task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await dl_task
                        if await watch_task:
                            raise _LoginInterceptedError()
                        raise RuntimeError("登录拦截监听意外提前结束")
                finally:
                    if not watch_task.done():
                        watch_task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await watch_task
                    if not dl_task.done():
                        dl_task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await dl_task
        except _LoginInterceptedError:
            return {
                "success": False,
                "error": "login_required",
                "message": _LOGIN_REQUIRED_MESSAGE,
                "url": target_url,
            }
        except CaptchaRequiredError:
            raise
        except Exception as exc:
            for popup in popup_pages:
                if _is_page_closed_safe(popup):
                    continue
                try:
                    if hasattr(popup, "wait_for_load_state"):
                        await popup.wait_for_load_state("domcontentloaded", timeout=3_000)
                except Exception:
                    pass

            try:
                if await _has_login_interception(
                    browser,
                    page,
                    target_url,
                    popup_pages,
                    pre_visible_login_selectors,
                    elapsed_sec=5.0,
                ):
                    return {
                        "success": False,
                        "error": "login_required",
                        "message": _LOGIN_REQUIRED_MESSAGE,
                        "url": target_url,
                    }
            except CaptchaRequiredError:
                raise
            except Exception:
                pass

            await _ensure_no_captcha(browser, page)
            return {
                "success": False,
                "error": "download_failed",
                "message": f"触发 PDF 下载失败或超时（可能需要机构登录权限）: {exc}",
                "url": target_url,
            }
        finally:
            page.remove_listener("popup", _on_popup)
            for popup in popup_pages:
                if not _is_page_closed_safe(popup):
                    with suppress(Exception):
                        await popup.close()

        raw_name = download.suggested_filename or "paper.pdf"
        safe_name = Path(raw_name).name or "paper.pdf"
        if not safe_name.lower().endswith(".pdf"):
            safe_name = f"{safe_name}.pdf"

        download_dir = Path(browser.config.download_dir)
        download_dir.mkdir(parents=True, exist_ok=True)
        dest = download_dir / safe_name

        if hasattr(download, "save_as"):
            await download.save_as(str(dest))
        else:
            tmp_path = await download.path()
            if not tmp_path:
                return {
                    "success": False,
                    "error": "download_empty",
                    "message": "下载临时文件不存在",
                    "url": target_url,
                }
            shutil.copy2(tmp_path, str(dest))

        return {
            "success": True,
            "path": str(dest),
            "filename": safe_name,
            "size": dest.stat().st_size,
        }


async def download_article_pdf(browser: CNKIBrowser, url: str) -> dict:
    """从知网论文详情页触发 PDF 下载并保存到 `browser.config.download_dir`。

    采用三级自适应认证流程：
    1. 已有有效会话或页面首次自动 IP 登录生效：无头静默直通下载，零弹窗；
    2. 命中未登录拦截（例如持久化状态中残留过期的 `LID` / `Ecp_notFirstLogin`）：
       先调用 `browser.try_silent_ip_login` 在无头后台清理过期登录态并静默触发一次知网 IP 登录，
       校园网或回校节点环境下可直接无感续传，不弹任何窗口；
    3. 静默 IP 登录未获机构授权（确认为纯校外环境）：
       自动调用 `browser.request_human_auth("login")` 弹出高校 CARSI / 机构扫码登录并自动续传。
    """
    target_url = (url or "").strip()
    if not target_url:
        return {
            "success": False,
            "error": "invalid_url",
            "message": "文章详情页 URL 不能为空",
        }

    first_result = await _attempt_pdf_download_once(browser, target_url)
    if first_result.get("success") or first_result.get("error") != "login_required":
        return first_result

    silent_ip_fn = getattr(browser, "try_silent_ip_login", None)
    if callable(silent_ip_fn):
        ip_authed = await silent_ip_fn(target_url)
        if ip_authed:
            second_result = await _attempt_pdf_download_once(browser, target_url)
            if second_result.get("success") or second_result.get("error") != "login_required":
                return second_result

    request_fn = getattr(browser, "request_human_auth", None)
    authed = await request_fn("login") if callable(request_fn) else False
    if not authed:
        return {
            "success": False,
            "error": "login_required",
            "message": _LOGIN_REQUIRED_MESSAGE,
            "url": target_url,
        }

    return await _attempt_pdf_download_once(browser, target_url)
