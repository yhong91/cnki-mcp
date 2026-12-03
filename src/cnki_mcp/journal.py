"""CNKI journal navigation, exact journal lookup, indexing details, issue TOC, RSS, and OPML export."""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from playwright.async_api import (
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

from ._utils import (
    clean_text as _clean,
    close_page_quietly as _close_page_quietly,
    ensure_no_captcha as _ensure_no_captcha_base,
)
from .browser import CaptchaRequiredError, CNKIBrowser
from .journal_parser import (
    NAVI_SEARCH_URL,
    TOC_LOGIN_REQUIRED_MESSAGE,
    _canonical_issue_token,
    _clean_journal_query,
    _date_label_matches,
    _extract_baseid,
    _find_matching_issue,
    _is_journal_detail_url,
    _match_issue as _match_issue,
    _normalize_detail_url,
    _normalize_year,
    _pick_latest_issue,
    _resolve_search_type,
    build_journal_permanent_url,
    build_journal_rss_url,
    build_opml_xml,
    normalize_issue,
    parse_journal_detail_html,
    parse_journal_search_html,
    parse_journal_toc_html,
)

logger = logging.getLogger(__name__)

__all__ = [
    "build_journal_permanent_url",
    "build_journal_rss_url",
    "build_opml_xml",
    "export_journals_opml",
    "get_journal_detail",
    "get_journal_toc",
    "normalize_issue",
    "parse_journal_detail_html",
    "parse_journal_search_html",
    "parse_journal_toc_html",
    "search_journals",
]


async def _ensure_no_captcha(browser: CNKIBrowser, page: Page) -> None:
    """Check if CNKI triggered a CAPTCHA after an in-page AJAX interaction."""
    await _ensure_no_captcha_base(browser, page, CaptchaRequiredError)


async def search_journals(
    browser: CNKIBrowser,
    query: str,
    search_type: str = "auto",
    exact: bool = False,
    max_results: int = 10,
) -> dict[str, Any]:
    """Search CNKI publication navigation (``navi.cnki.net/knavi``) for journals.

    Ensures ``exact_match=True`` items are ranked first, and when ``exact=True``
    returns only exact matches in ``results`` (with ``candidates`` attached if none match).
    """
    clean_query = _clean_journal_query(query)
    resolved_type = _resolve_search_type(clean_query, search_type=search_type)
    limit = max(1, int(max_results))

    async with browser.page_session() as page:
        await browser.navigate(
            page,
            NAVI_SEARCH_URL,
            wait_selectors=["input.researchbtn", 'input[placeholder*="检索词"]'],
        )

        # Select search field type in dropdown if non-default
        await page.evaluate(
            """({ resolvedType }) => {
                const labelMap = {
                    ISSN: ['ISSN'],
                    CN: ['CN'],
                    sponsor: ['主办单位', '出版单位'],
                    title: ['刊名', '出版物名称', '名称', '刊名(曾用刊名)'],
                };
                const targets = labelMap[resolvedType] || [];
                const select = document.querySelector('select');
                if (select && targets.length > 0) {
                    const opts = Array.from(select.options || []);
                    const matched = opts.find(o => {
                        const v = (o.value || '').trim().toUpperCase();
                        const t = (o.textContent || '').trim();
                        return targets.some(k => v === k.toUpperCase() || t === k || t.includes(k));
                    });
                    if (matched) {
                        select.value = matched.value;
                        select.dispatchEvent(new Event('change', { bubbles: true }));
                    } else if (resolvedType === 'ISSN' || resolvedType === 'CN') {
                        select.value = resolvedType;
                        select.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                }
            }""",
            {"resolvedType": resolved_type},
        )

        # Fill query input and click search button
        input_loc = page.locator('input[placeholder*="检索词"]').first
        if await input_loc.count() > 0:
            await input_loc.fill(clean_query)
        else:
            await page.evaluate(
                """(q) => {
                    const inp = document.querySelector('input[placeholder*="检索词"], input.rekeyword, input#txt_1_value1');
                    if (inp) {
                        inp.value = q;
                        inp.dispatchEvent(new Event('input', { bubbles: true }));
                        inp.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                }""",
                clean_query,
            )

        btn_loc = page.locator("input.researchbtn").first
        if await btn_loc.count() > 0:
            await btn_loc.click()
        else:
            await page.evaluate("() => document.querySelector('input.researchbtn')?.click()")

        # Wait strictly for search result summary text (do NOT check detail links,
        # because knavi homepage already contains recommendation/navbar links before search)
        wait_ms = min(getattr(browser.config, "timeout", 60_000), 20_000)
        try:
            await page.wait_for_function(
                """() => {
                    const text = document.body ? (document.body.innerText || '') : '';
                    return (
                        text.includes('条结果') ||
                        text.includes('找到') ||
                        text.includes('没有找到') ||
                        text.includes('暂无数据') ||
                        text.includes('0条')
                    );
                }""",
                timeout=wait_ms,
            )
        except (PlaywrightTimeoutError, PlaywrightError, TimeoutError):
            await _ensure_no_captcha(browser, page)

        await _ensure_no_captcha(browser, page)

        # Click "期刊" filter tab to exclude books, newspapers, conferences, yearbooks, etc.
        tab_state = await page.evaluate(
            r"""() => {
                const bodyText = document.body ? (document.body.innerText || '') : '';
                const countMatch = bodyText.match(/(?:共|找到)\s*[\d,]+\s*条结果/);
                const prevCount = countMatch ? countMatch[0].replace(/\s+/g, '') : '';
                const links = Array.from(document.querySelectorAll('li a'));
                for (const a of links) {
                    if (a.href && (a.href.includes('knavi/detail') || a.href.includes('knavi/journals/'))) {
                        continue;
                    }
                    const txt = (a.innerText || '').trim();
                    if (/^期刊(?:\s*[（(]\d+[)）])?$/.test(txt)) {
                        const li = a.closest('li');
                        const isActive = li && (li.classList.contains('on') || li.classList.contains('cur') || a.classList.contains('on'));
                        if (!isActive) {
                            a.click();
                            return { clicked: true, prevCount, startTs: Date.now() };
                        }
                        return { clicked: false, prevCount, startTs: Date.now() };
                    }
                }
                return { clicked: false, prevCount, startTs: Date.now() };
            }"""
        )
        clicked_journal_tab = (
            bool(tab_state.get("clicked")) if isinstance(tab_state, dict) else bool(tab_state)
        )
        if clicked_journal_tab:
            prev_count = tab_state.get("prevCount", "") if isinstance(tab_state, dict) else ""
            tab_start_ts = tab_state.get("startTs", 0) if isinstance(tab_state, dict) else 0
            try:
                await page.wait_for_function(
                    r"""({ prevCount, startTs }) => {
                        const text = document.body ? (document.body.innerText || '') : '';
                        if (text.includes('没有找到') || text.includes('暂无数据') || /0\s*条结果/.test(text)) {
                            return true;
                        }
                        const m = text.match(/(?:共|找到)\s*[\d,]+\s*条结果/);
                        const curCount = m ? m[0].replace(/\s+/g, '') : '';
                        const countChanged = Boolean(curCount && prevCount && curCount !== prevCount);

                        const journalLinks = Array.from(
                            document.querySelectorAll('a[href*="knavi/detail"], a[href*="knavi/journals/"]')
                        ).filter(a => {
                            if (a.closest('header, nav')) return false;
                            const h = (a.getAttribute('href') || '').toLowerCase();
                            return !h.includes('/journals/index');
                        });

                        if (journalLinks.length > 0 && (countChanged || !text.includes('ISBN'))) {
                            return true;
                        }
                        if (countChanged && !text.includes('ISBN')) {
                            return true;
                        }
                        const start = (typeof startTs === 'number' && startTs > 0) ? startTs : 0;
                        if (start > 0 && (Date.now() - start) >= 1500 && !text.includes('ISBN') && curCount) {
                            return true;
                        }
                        return false;
                    }""",
                    arg={"prevCount": prev_count, "startTs": tab_start_ts},
                    timeout=wait_ms,
                )
            except (PlaywrightTimeoutError, PlaywrightError, TimeoutError):
                await _ensure_no_captcha(browser, page)
            await page.wait_for_timeout(300)
            await _ensure_no_captcha(browser, page)
        else:
            await page.wait_for_timeout(300)

        html = await page.content()

    all_items = parse_journal_search_html(html, query=clean_query)
    exact_matches = [item for item in all_items if item["exact_match"]]
    exact_match_found = len(exact_matches) > 0

    if exact:
        results = exact_matches[:limit]
        response: dict[str, Any] = {
            "query": query,
            "search_type": resolved_type,
            "count": len(results),
            "exact_match_found": exact_match_found,
            "results": results,
        }
        if not exact_match_found:
            response["candidates"] = all_items[:limit]
        return response

    results = all_items[:limit]
    return {
        "query": query,
        "search_type": resolved_type,
        "count": len(results),
        "exact_match_found": exact_match_found,
        "results": results,
    }


async def _resolve_journal_target(
    browser: CNKIBrowser, journal: str
) -> tuple[str | None, dict[str, Any] | None]:
    """Resolve ``journal`` (URL or exact journal name) to ``(detail_url, error_dict)``.

    Never silently opens a partial/fuzzy match; returns ``journal_not_found_exact``
    with ``candidates`` when there is not a unique exact match.
    """
    if _is_journal_detail_url(journal):
        return _normalize_detail_url(journal), None

    search_data = await search_journals(
        browser, journal, search_type="auto", exact=True, max_results=10
    )
    exact_list: list[dict[str, Any]] = search_data.get("results", [])

    if len(exact_list) == 1:
        return exact_list[0]["url"], None

    if len(exact_list) > 1:
        # Prefer formal journals with ISSN or CN if one is an unnumbered historical entry
        formal = [item for item in exact_list if item.get("issn") or item.get("cn")]
        if len(formal) == 1:
            return formal[0]["url"], None
        return None, {
            "error": "journal_not_found_exact",
            "message": f"找到多本同名期刊“{journal}”，请根据 ISSN/CN 选择具体详情页 URL",
            "query": journal,
            "candidates": exact_list,
        }

    return None, {
        "error": "journal_not_found_exact",
        "message": f"未找到与“{journal}”精确匹配的期刊，拒绝自动串刊；请检查候选列表或传入详情页 URL",
        "query": journal,
        "candidates": search_data.get("candidates", []),
    }


async def _expand_year_groups_if_needed(page: Page, target_year: str | None = None) -> None:
    """Click lazy year-group range tabs if ``target_year`` or folded year groups are unloaded."""
    try:
        clicked = await page.evaluate(
            """({ targetYear }) => {
                // Ensure 刊期浏览 tab is active when selecting specific years/issues
                if (targetYear) {
                    const navLinks = Array.from(document.querySelectorAll('li a, .tab a'));
                    for (const a of navLinks) {
                        if ((a.innerText || '').trim() === '刊期浏览') {
                            const li = a.closest('li');
                            if (li && !li.classList.contains('on') && !li.classList.contains('cur')) {
                                a.click();
                            }
                            break;
                        }
                    }
                }

                // Check if targetYear is already in any dl.s-dataList dt (use textContent for hidden yearissuepage)
                const existingYears = Array.from(
                    document.querySelectorAll('.yearissuepage dl.s-dataList dt, #yearissue0 dl.s-dataList dt, dl.s-dataList dt')
                ).map(dt => (dt.textContent || '').trim().replace(/年$/, '').trim());

                if (targetYear && existingYears.includes(String(targetYear))) {
                    return false;
                }

                // Check year-range tabs like "2000-2009" or "1990-1999"
                const rangeTabs = Array.from(document.querySelectorAll('a, li, span')).filter(el => {
                    const t = (el.innerText || '').trim();
                    return /^\\d{4}\\s*[-~]\\s*\\d{4}$/.test(t);
                });
                if (targetYear && rangeTabs.length > 0) {
                    const y = parseInt(targetYear, 10);
                    for (const tab of rangeTabs) {
                        const m = (tab.innerText || '').trim().match(/^(\\d{4})\\s*[-~]\\s*(\\d{4})$/);
                        if (m) {
                            const a = parseInt(m[1], 10);
                            const b = parseInt(m[2], 10);
                            const lo = Math.min(a, b);
                            const hi = Math.max(a, b);
                            if (y >= lo && y <= hi) {
                                tab.click();
                                return true;
                            }
                        }
                    }
                }
                return false;
            }""",
            {"targetYear": target_year},
        )
        if clicked:
            await page.wait_for_timeout(800)
    except Exception:
        pass


async def get_journal_detail(browser: CNKIBrowser, journal: str) -> dict[str, Any]:
    """Fetch CNKI journal detail metadata, indexing status, impact factors, and available years/issues."""
    detail_url, err = await _resolve_journal_target(browser, journal)
    if err is not None or not detail_url:
        return err or {"error": "journal_not_found_exact", "query": journal, "candidates": []}

    async with browser.page_session() as page:
        await browser.navigate(
            page,
            detail_url,
            wait_selectors=["h3.titbox", "h3.titbox1", "#yearissue0", ".yearissuepage"],
        )

        # Wait briefly for year/issue list DOM if loaded asynchronously
        try:
            await page.wait_for_selector(
                "#yearissue0 dl.s-dataList, .yearissuepage dl.s-dataList",
                timeout=5_000,
            )
        except Exception:
            pass

        # Click safe in-page "更多介绍" toggle if available to reveal detailed indexing
        try:
            expanded = await page.evaluate(
                """() => {
                    const links = Array.from(document.querySelectorAll('a'));
                    const btn = links.find(a => (a.innerText || '').includes('更多介绍'));
                    if (!btn) return false;
                    const href = (btn.getAttribute('href') || '').trim().toLowerCase();
                    if (!href || href === '#' || href.startsWith('javascript:')) {
                        btn.click();
                        return true;
                    }
                    return false;
                }"""
            )
            if expanded:
                await page.wait_for_timeout(400)
        except Exception:
            pass

        await _ensure_no_captcha(browser, page)
        final_url = page.url or detail_url
        html = await page.content()

    parsed = parse_journal_detail_html(html, url=final_url)
    if not parsed.get("baseid"):
        fallback_baseid = _extract_baseid(detail_url)
        if fallback_baseid:
            parsed["baseid"] = fallback_baseid
            if not parsed.get("permanent_url"):
                parsed["permanent_url"] = build_journal_permanent_url(fallback_baseid)
            if not parsed.get("rss_url"):
                parsed["rss_url"] = build_journal_rss_url(fallback_baseid)
    return parsed


async def _wait_for_initial_catalog(browser: CNKIBrowser, page: Page) -> None:
    """Wait for year/issue list and initial first-screen ``#CataLogContent`` AJAX to finish.

    Without waiting for the initial default-issue AJAX to settle first:
    1. Default mode could read ``paper_count=0`` before rows render.
    2. Single/multi-issue clicks could race with the initial default-issue AJAX response
       arriving ~0.5-1s later and overwriting ``#CataLogContent`` back to the default issue.
    """
    try:
        await page.wait_for_selector(
            "#yearissue0 dl.s-dataList, .yearissuepage dl.s-dataList",
            timeout=8_000,
        )
    except (PlaywrightTimeoutError, PlaywrightError, TimeoutError):
        await _ensure_no_captcha(browser, page)

    start_ts = await page.evaluate("() => Date.now()")
    wait_ms = min(getattr(browser.config, "timeout", 60_000), 15_000)
    try:
        await page.wait_for_function(
            """({ startTs }) => {
                const rows = document.querySelectorAll('#CataLogContent dd.row');
                if (rows.length > 0) return true;
                const catEl = document.querySelector('#CataLogContent');
                const catText = catEl ? (catEl.textContent || '').trim() : '';
                if (catText.includes('暂无数据') || catText.includes('暂无目录') || catText.includes('无数据')) {
                    return true;
                }
                if (catText.includes('正在更新中')) {
                    const start = (typeof startTs === 'number' && startTs > 0) ? startTs : 0;
                    if (start > 0 && (Date.now() - start) >= 3500) {
                        return true;
                    }
                }
                return false;
            }""",
            arg={"startTs": start_ts if isinstance(start_ts, (int, float)) else 0},
            timeout=wait_ms,
        )
    except (PlaywrightTimeoutError, PlaywrightError, TimeoutError):
        await _ensure_no_captcha(browser, page)

    await page.wait_for_timeout(800)
    await _ensure_no_captcha(browser, page)


async def _get_catalog_snapshot(page: Page) -> dict[str, Any]:
    """Capture current ``#CataLogContent`` DOM markers to detect fresh issue loads reliably."""
    return await page.evaluate(
        """() => {
            const dateEl = document.querySelector('span.date-list');
            const firstEnc = document.querySelector('#CataLogContent b[name="encrypt"]');
            const firstTitle = document.querySelector('#CataLogContent dd.row span.name a');
            const rows = document.querySelectorAll('#CataLogContent dd.row');
            return {
                dateList: dateEl ? (dateEl.textContent || '').trim() : '',
                firstId: firstEnc ? (firstEnc.id || '') : '',
                firstTitle: firstTitle ? (firstTitle.textContent || '').trim() : '',
                rowCount: rows.length,
                ts: Date.now(),
            };
        }"""
    )


async def _select_issue_and_wait(
    browser: CNKIBrowser,
    page: Page,
    target_year: str,
    matched_issue: str,
) -> bool:
    """Click ``(target_year, matched_issue)`` in ``dl.s-dataList`` and wait until ``#CataLogContent`` updates."""
    prev = await _get_catalog_snapshot(page)

    # If the page is ALREADY displaying this exact year+issue with papers loaded, no stale-DOM risk
    if prev.get("rowCount", 0) > 0 and _date_label_matches(
        prev.get("dateList", ""), target_year, matched_issue
    ):
        return True

    norm_target = normalize_issue(matched_issue)
    canon_target = _canonical_issue_token(matched_issue)
    wait_ms = min(getattr(browser.config, "timeout", 60_000), 20_000)

    for attempt in range(4):
        if attempt > 0:
            prev = await _get_catalog_snapshot(page)

        # Note: Do NOT trigger BindYearClick on <dt> (it auto-fetches latest issue and causes
        # concurrent /papers requests + rate-limiting); unhide <dd> directly and click target <a>.
        clicked = await page.evaluate(
            r"""({ yearStr, rawIssue, normIssue }) => {
                const dls = document.querySelectorAll('.yearissuepage dl.s-dataList, #yearissue0 dl.s-dataList, dl.s-dataList');
                for (const dl of dls) {
                    const dt = dl.querySelector('dt');
                    const y = dt ? (dt.textContent || '').trim().replace(/年$/, '').trim() : '';
                    if (y !== yearStr) continue;

                    const pageBox = dl.closest('.yearissuepage');
                    if (pageBox && window.getComputedStyle(pageBox).display === 'none') {
                        pageBox.style.display = 'block';
                    }

                    const dd = dl.querySelector('dd');
                    if (dd && window.getComputedStyle(dd).display === 'none') {
                        dd.style.display = 'block';
                    }

                    const stripPrefix = s => s.replace(/^no\.?\s*/i, '').replace(/^0+(\d+)$/, '$1').toLowerCase();
                    const links = Array.from(dl.querySelectorAll('dd a'));
                    const target = links.find(a => {
                        const t = (a.textContent || '').replace(/\s+/g, ' ').trim();
                        return (
                            t === rawIssue ||
                            t.toLowerCase() === rawIssue.toLowerCase() ||
                            t.toLowerCase() === normIssue.toLowerCase() ||
                            stripPrefix(t) === stripPrefix(normIssue)
                        );
                    });
                    if (target) {
                        const catEl = document.querySelector('#CataLogContent');
                        if (
                            catEl &&
                            (catEl.querySelector('.error-no-content') || (catEl.textContent || '').includes('请稍后重试'))
                        ) {
                            catEl.innerHTML = '';
                        }
                        target.click();
                        return true;
                    }
                }
                return false;
            }""",
            {"yearStr": target_year, "rawIssue": matched_issue, "normIssue": norm_target},
        )

        if not clicked:
            logger.debug(
                "Issue link not found in DOM for year=%s issue=%s (token=%s)",
                target_year,
                matched_issue,
                canon_target,
            )
            return False

        try:
            await page.wait_for_function(
                """({ prev, yearStr }) => {
                    const dateEl = document.querySelector('span.date-list');
                    const catEl = document.querySelector('#CataLogContent');
                    const firstEnc = document.querySelector('#CataLogContent b[name="encrypt"]');
                    const firstTitle = document.querySelector('#CataLogContent dd.row span.name a');
                    const rows = document.querySelectorAll('#CataLogContent dd.row');

                    const curDate = dateEl ? (dateEl.textContent || '').trim() : '';
                    const curId = firstEnc ? (firstEnc.id || '') : '';
                    const curTitle = firstTitle ? (firstTitle.textContent || '').trim() : '';

                    const dateChanged = Boolean(curDate && curDate !== prev.dateList);
                    const idChanged = Boolean(curId && curId !== prev.firstId);
                    const titleChanged = Boolean(curTitle && curTitle !== prev.firstTitle);

                    // Never pass on dateChanged alone while previous issue's dd.row items remain in DOM
                    if (rows.length > 0) {
                        if (prev.rowCount > 0) {
                            return idChanged || titleChanged;
                        }
                        return !curDate || curDate.includes(yearStr) || dateChanged || idChanged || titleChanged;
                    }

                    const catText = catEl ? (catEl.textContent || '').trim() : '';
                    if (catEl && catEl.querySelector('.error-no-content')) {
                        return true;
                    }
                    if (
                        catText.includes('请稍后重试') ||
                        catText.includes('暂无数据') ||
                        catText.includes('暂无目录') ||
                        catText.includes('无数据')
                    ) {
                        return prev.rowCount === 0 || dateChanged || catText.includes('请稍后重试');
                    }
                    if (catText.includes('正在更新中')) {
                        const start = (prev && typeof prev.ts === 'number' && prev.ts > 0) ? prev.ts : 0;
                        if (start > 0 && (Date.now() - start) >= 3500) {
                            return prev.rowCount === 0 || dateChanged;
                        }
                    }
                    return false;
                }""",
                arg={"prev": prev, "yearStr": target_year},
                timeout=wait_ms,
            )
        except (PlaywrightTimeoutError, PlaywrightError, TimeoutError):
            await _ensure_no_captcha(browser, page)

        # Check if CNKI returned transient rate-limit notice ("检索暂无数据，请稍后重试。")
        rate_limited = await page.evaluate(
            """() => {
                const catEl = document.querySelector('#CataLogContent');
                const rows = document.querySelectorAll('#CataLogContent dd.row');
                if (rows.length > 0 || !catEl) return false;
                if (catEl.querySelector('.error-no-content')) return true;
                return (catEl.textContent || '').includes('请稍后重试');
            }"""
        )
        if rate_limited and attempt < 3:
            await page.wait_for_timeout(2500 * (attempt + 1))
            await _ensure_no_captcha(browser, page)
            continue
        break

    # Brief settle so all dd.row entries and a.btn-preview finish rendering in DOM
    await page.wait_for_timeout(200)
    await _ensure_no_captcha(browser, page)
    return True


async def _get_reader_body_text(reader_page: Page) -> str:
    """Safely extract visible body text from a reader page (with HTML content fallback)."""
    try:
        raw = await reader_page.evaluate(
            "() => document.body ? (document.body.innerText || '') : ''"
        )
        if isinstance(raw, str) and raw.strip():
            return raw
    except Exception:
        pass
    if hasattr(reader_page, "content"):
        try:
            html_content = await reader_page.content()
            if isinstance(html_content, str) and html_content:
                return BeautifulSoup(html_content, "lxml").get_text(" ", strip=True)
        except Exception:
            pass
    return ""


def _is_reader_login_required(reader_page: Page, body_text: str) -> bool:
    """Return True when reader page URL or body text indicates off-campus unauthenticated state."""
    url_lower = (reader_page.url or "").lower()
    if "login" in url_lower or "fsso.cnki.net" in url_lower:
        return True
    return "登录" in body_text or "未登录" in body_text


async def _download_toc_pdf(
    browser: CNKIBrowser,
    page: Page,
    toc_pdf_url: str,
    journal_name: str,
    issue_label: str,
) -> dict[str, Any]:
    """Open the CNKI original TOC reader tab (preserving Referer) and capture TOC file download.

    On campus or with a valid session, silently clicks ``a.btn-preview:not(.btn-back)`` and
    returns the downloaded file directly without invoking ``request_human_auth``.
    Off-campus when ``login_required`` is detected, closes the stale reader page, invokes
    ``browser.request_human_auth("login")``, and retries once reusing ``page.context`` with
    ``referer=page.url`` if authentication succeeded.
    """
    reader_page: Page | None = None
    timeout_ms = getattr(browser.config, "timeout", 60_000)
    target_dir = Path(browser.config.download_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    try:
        tried_silent_ip = False
        tried_human_auth = False
        for attempt in range(3):
            context = page.context
            reader_page = None

            if attempt == 0:
                # Prefer clicking a.btn-preview on the detail page so Chromium sends Referer: https://navi.cnki.net/...
                # (bar.cnki.net rejects blank-page navigation without Referer as "来源应用不正确(01)").
                preview_btn = page.locator("a.btn-preview:not(.btn-back)").first
                if hasattr(context, "expect_page") and await preview_btn.count() > 0:
                    try:
                        async with context.expect_page(timeout=15_000) as pinfo:
                            await preview_btn.click()
                        reader_page = await pinfo.value
                        if hasattr(reader_page, "wait_for_load_state"):
                            await reader_page.wait_for_load_state(
                                "domcontentloaded",
                                timeout=min(timeout_ms, 20_000),
                            )
                    except Exception:
                        await _close_page_quietly(reader_page)
                        reader_page = None

            if reader_page is None:
                reader_page = await context.new_page()
                ref_url = page.url or NAVI_SEARCH_URL
                if hasattr(reader_page, "goto"):
                    await reader_page.goto(
                        toc_pdf_url,
                        referer=ref_url,
                        timeout=timeout_ms,
                        wait_until="domcontentloaded",
                    )
                else:
                    await browser.navigate(reader_page, toc_pdf_url)

            await _ensure_no_captcha(browser, reader_page)

            # Wait for SPA reader (kns.cnki.net/reader/report) toolbar download link to render
            try:
                await reader_page.wait_for_selector(
                    'a[href*="bar/download/order"], [title*="下载"], a:has-text("下载"), #pdfDown',
                    timeout=12_000,
                )
            except (PlaywrightTimeoutError, PlaywrightError, TimeoutError):
                await _ensure_no_captcha(browser, reader_page)

            dl_selectors = [
                'a[href*="bar/download/order"]',
                'a.left-btn-item[href*="download"]',
                '[title*="下载"]',
                'a:has-text("下载")',
                'button:has-text("下载")',
                "#pdfDown",
            ]
            dl_btn = None
            for sel in dl_selectors:
                loc = reader_page.locator(sel).first
                try:
                    if await loc.count() > 0:
                        dl_btn = loc
                        break
                except Exception:
                    continue

            login_needed = False
            if dl_btn is None:
                body_text = await _get_reader_body_text(reader_page)
                if _is_reader_login_required(reader_page, body_text):
                    login_needed = True
                else:
                    return {
                        "success": False,
                        "error": "download_button_not_found",
                        "message": "原版目录阅读页未找到下载按钮",
                        "toc_pdf_url": toc_pdf_url,
                    }
            else:
                try:
                    async with reader_page.expect_download(
                        timeout=min(timeout_ms, 30_000)
                    ) as dl_info:
                        await dl_btn.click()
                    download = await dl_info.value
                except (PlaywrightTimeoutError, TimeoutError) as dl_exc:
                    await _ensure_no_captcha(browser, reader_page)
                    body_text = await _get_reader_body_text(reader_page)
                    if _is_reader_login_required(reader_page, body_text):
                        login_needed = True
                    else:
                        return {
                            "success": False,
                            "error": "download_failed",
                            "message": str(dl_exc),
                            "toc_pdf_url": toc_pdf_url,
                        }

            if login_needed:
                await _close_page_quietly(reader_page)
                reader_page = None
                if not tried_silent_ip:
                    tried_silent_ip = True
                    silent_ip_fn = getattr(browser, "try_silent_ip_login", None)
                    if callable(silent_ip_fn) and await silent_ip_fn(page.url or NAVI_SEARCH_URL):
                        continue
                if not tried_human_auth:
                    tried_human_auth = True
                    request_fn = getattr(browser, "request_human_auth", None)
                    authed = await request_fn("login") if callable(request_fn) else False
                    if authed:
                        continue
                return {
                    "success": False,
                    "error": "login_required",
                    "message": TOC_LOGIN_REQUIRED_MESSAGE,
                    "toc_pdf_url": toc_pdf_url,
                }

            fallback_stem = (
                "_".join(part for part in (journal_name, issue_label, "原版目录") if part) or "toc"
            )
            suggested = download.suggested_filename or f"{fallback_stem}.pdf"
            safe_name = re.sub(r'[\\/:*?"<>|\r\n]+', "_", suggested).strip() or "toc.pdf"
            if not safe_name.lower().endswith((".pdf", ".caj", ".kdh", ".nh")):
                safe_name += ".pdf"

            dest = target_dir / safe_name
            await download.save_as(str(dest))
            size = dest.stat().st_size if dest.exists() else 0
            return {
                "success": True,
                "path": str(dest),
                "filename": safe_name,
                "size": size,
            }

        return {
            "success": False,
            "error": "login_required",
            "message": TOC_LOGIN_REQUIRED_MESSAGE,
            "toc_pdf_url": toc_pdf_url,
        }
    except CaptchaRequiredError:
        raise
    except Exception as exc:
        return {
            "success": False,
            "error": "download_failed",
            "message": str(exc),
            "toc_pdf_url": toc_pdf_url,
        }
    finally:
        await _close_page_quietly(reader_page)


async def get_journal_toc(
    browser: CNKIBrowser,
    journal: str,
    year: int | str | None = None,
    issue: str | None = None,
    issues: list[str] | None = None,
    all_issues_in_year: bool = False,
    download_toc_pdf: bool = False,
) -> dict[str, Any]:
    """Browse CNKI journal table of contents in default, single-issue, or multi-issue batch mode."""
    detail_url, err = await _resolve_journal_target(browser, journal)
    if err is not None or not detail_url:
        return err or {"error": "journal_not_found_exact", "query": journal, "candidates": []}

    norm_year = _normalize_year(year)
    has_multi_issues = bool(issues and len(issues) > 0) or bool(all_issues_in_year)

    async with browser.page_session() as page:
        await browser.navigate(
            page,
            detail_url,
            wait_selectors=["#CataLogContent", "#yearissue0", ".yearissuepage", "h3.titbox"],
        )

        await _wait_for_initial_catalog(browser, page)
        await _expand_year_groups_if_needed(page, target_year=norm_year)
        current_url = page.url or detail_url
        initial_html = await page.content()
        initial_toc = parse_journal_toc_html(initial_html, url=current_url)
        available_years = initial_toc["available_years"]
        journal_name = initial_toc["journal_name"]
        baseid = (
            initial_toc.get("baseid") or _extract_baseid(current_url) or _extract_baseid(detail_url)
        )
        permanent_url = initial_toc.get("permanent_url") or build_journal_permanent_url(baseid)
        rss_url = initial_toc.get("rss_url") or build_journal_rss_url(baseid)

        # ── Mode 1: Default Mode (no year, no issue, no multi-issue batch) ──
        if norm_year is None and issue is None and not has_multi_issues:
            result: dict[str, Any] = {
                "journal_name": journal_name,
                "url": current_url,
                "baseid": baseid,
                "permanent_url": permanent_url,
                "rss_url": rss_url,
                "issue_label": initial_toc["issue_label"],
                "paper_count": initial_toc["paper_count"],
                "toc_pdf_url": initial_toc["toc_pdf_url"],
                "papers": initial_toc["papers"],
                "available_years": available_years,
            }
            if download_toc_pdf and initial_toc["toc_pdf_url"]:
                result["toc_pdf_download"] = await _download_toc_pdf(
                    browser,
                    page,
                    initial_toc["toc_pdf_url"],
                    journal_name=journal_name,
                    issue_label=initial_toc["issue_label"],
                )
            return result

        # Default year to latest available year if user specified issue(s) without year
        target_year = norm_year
        if target_year is None:
            if available_years:
                target_year = available_years[0]["year"]
            else:
                return {
                    "error": "issue_not_found",
                    "journal_name": journal_name,
                    "url": current_url,
                    "requested_year": year,
                    "requested_issue": issue or issues,
                    "available_years": available_years,
                }

        year_entry = next(
            (entry for entry in available_years if entry["year"] == target_year),
            None,
        )
        if year_entry is None:
            return {
                "error": "issue_not_found",
                "journal_name": journal_name,
                "url": current_url,
                "requested_year": target_year,
                "requested_issue": issue if not has_multi_issues else (issues or "all"),
                "available_years": available_years,
            }

        year_issues: list[str] = year_entry.get("issues", [])

        # ── Mode 3: Multi-Issue Batch Mode ──
        if has_multi_issues:
            if all_issues_in_year:
                resolved_issues = list(year_issues)
            else:
                resolved_issues = []
                for req_iss in issues or []:
                    matched = _find_matching_issue(req_iss, year_issues)
                    if matched is None:
                        return {
                            "error": "issue_not_found",
                            "journal_name": journal_name,
                            "url": current_url,
                            "requested_year": target_year,
                            "requested_issue": req_iss,
                            "available_years": available_years,
                        }
                    if matched not in resolved_issues:
                        resolved_issues.append(matched)

            if not resolved_issues:
                return {
                    "error": "issue_not_found",
                    "journal_name": journal_name,
                    "url": current_url,
                    "requested_year": target_year,
                    "requested_issue": issues or "all",
                    "available_years": available_years,
                }

            batch_items: list[dict[str, Any]] = []
            for idx, matched_iss in enumerate(resolved_issues):
                if idx > 0:
                    await page.wait_for_timeout(1500)
                ok = await _select_issue_and_wait(browser, page, target_year, matched_iss)
                if not ok:
                    return {
                        "error": "issue_not_found",
                        "journal_name": journal_name,
                        "url": current_url,
                        "requested_year": target_year,
                        "requested_issue": matched_iss,
                        "available_years": available_years,
                    }
                issue_html = await page.content()
                toc_parsed = parse_journal_toc_html(issue_html, url=current_url)
                item: dict[str, Any] = {
                    "issue": matched_iss,
                    "issue_label": toc_parsed["issue_label"],
                    "paper_count": toc_parsed["paper_count"],
                    "toc_pdf_url": toc_parsed["toc_pdf_url"],
                    "papers": toc_parsed["papers"],
                }
                if download_toc_pdf and toc_parsed["toc_pdf_url"]:
                    item["toc_pdf_download"] = await _download_toc_pdf(
                        browser,
                        page,
                        toc_parsed["toc_pdf_url"],
                        journal_name=journal_name,
                        issue_label=toc_parsed["issue_label"],
                    )
                batch_items.append(item)

            return {
                "journal_name": journal_name,
                "url": current_url,
                "baseid": baseid,
                "permanent_url": permanent_url,
                "rss_url": rss_url,
                "year": str(target_year),
                "issue_count": len(batch_items),
                "total_papers": sum(i["paper_count"] for i in batch_items),
                "issues": batch_items,
                "available_years": available_years,
            }

        # ── Mode 2: Single-Issue Mode ──
        if issue is None or not str(issue).strip():
            matched_single = _pick_latest_issue(year_issues)
        else:
            matched_single = _find_matching_issue(str(issue), year_issues)

        if not matched_single:
            return {
                "error": "issue_not_found",
                "journal_name": journal_name,
                "url": current_url,
                "requested_year": target_year,
                "requested_issue": issue,
                "available_years": available_years,
            }

        ok = await _select_issue_and_wait(browser, page, target_year, matched_single)
        if not ok:
            return {
                "error": "issue_not_found",
                "journal_name": journal_name,
                "url": current_url,
                "requested_year": target_year,
                "requested_issue": issue or matched_single,
                "available_years": available_years,
            }

        single_html = await page.content()
        single_toc = parse_journal_toc_html(single_html, url=current_url)
        single_baseid = single_toc.get("baseid") or baseid
        single_permanent_url = (
            single_toc.get("permanent_url")
            or permanent_url
            or build_journal_permanent_url(single_baseid)
        )
        single_rss_url = (
            single_toc.get("rss_url") or rss_url or build_journal_rss_url(single_baseid)
        )
        single_result: dict[str, Any] = {
            "journal_name": journal_name,
            "url": current_url,
            "baseid": single_baseid,
            "permanent_url": single_permanent_url,
            "rss_url": single_rss_url,
            "year": str(target_year),
            "issue": matched_single,
            "issue_label": single_toc["issue_label"],
            "paper_count": single_toc["paper_count"],
            "toc_pdf_url": single_toc["toc_pdf_url"],
            "papers": single_toc["papers"],
            "available_years": available_years,
        }
        if download_toc_pdf and single_toc["toc_pdf_url"]:
            single_result["toc_pdf_download"] = await _download_toc_pdf(
                browser,
                page,
                single_toc["toc_pdf_url"],
                journal_name=journal_name,
                issue_label=single_toc["issue_label"],
            )
        return single_result


async def export_journals_opml(
    browser: CNKIBrowser,
    journals: list[str],
    title: str = "CNKI 期刊订阅",
    output_path: str | None = None,
) -> dict[str, Any]:
    """Batch-resolve CNKI journals to permanent URLs + official RSS 2.0 feeds and export OPML 2.0."""
    effective_title = title if (isinstance(title, str) and title.strip()) else "CNKI 期刊订阅"
    resolved: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    seen_rss_urls: set[str] = set()

    valid_entries: list[tuple[str, str]] = []
    for entry in journals or []:
        if isinstance(entry, dict):
            raw_q = str(
                entry.get("journal")
                or entry.get("name")
                or entry.get("name_cn")
                or entry.get("query")
                or entry.get("url")
                or ""
            ).strip()
            grp = _clean(str(entry.get("category") or entry.get("group") or ""))
        else:
            raw_q = str(entry or "").strip()
            grp = ""
        if raw_q:
            valid_entries.append((raw_q, grp))

    for idx, (raw_q, grp) in enumerate(valid_entries):
        if idx > 0:
            await asyncio.sleep(0.3)

        try:
            detail = await get_journal_detail(browser, raw_q)
        except CaptchaRequiredError:
            raise
        except Exception as exc:
            unresolved.append(
                {
                    "query": raw_q,
                    "error": "fetch_failed",
                    "message": str(exc),
                    "candidates": [],
                }
            )
            continue

        rss_url = _clean(str(detail.get("rss_url") or ""))
        if detail.get("error") or not rss_url:
            unresolved.append(
                {
                    "query": raw_q,
                    "error": detail.get("error") or "rss_not_found",
                    "message": detail.get("message")
                    or f"未能解析期刊“{raw_q}”的官方 RSS 2.0 订阅源",
                    "candidates": detail.get("candidates", []),
                }
            )
            continue

        if rss_url in seen_rss_urls:
            continue
        seen_rss_urls.add(rss_url)

        item: dict[str, Any] = {
            "name_cn": detail.get("name_cn") or _clean_journal_query(raw_q),
            "baseid": detail.get("baseid", ""),
            "issn": detail.get("issn", ""),
            "cn": detail.get("cn", ""),
            "sponsor": detail.get("sponsor", ""),
            "indexed_in": list(detail.get("indexed_in") or []),
            "cif": detail.get("cif", ""),
            "aif": detail.get("aif", ""),
            "permanent_url": detail.get("permanent_url", ""),
            "rss_url": rss_url,
        }
        if grp:
            item["category"] = grp
        resolved.append(item)

    opml_str = build_opml_xml(resolved, title=effective_title)

    saved_path: str | None = None
    if output_path is not None and str(output_path).strip():
        dest = Path(output_path).expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(opml_str, encoding="utf-8")
        saved_path = str(dest)

    return {
        "title": effective_title,
        "count": len(resolved),
        "items": resolved,
        "unresolved": unresolved,
        "opml": opml_str,
        "output_path": saved_path,
    }
