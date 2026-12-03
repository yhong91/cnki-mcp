"""Pure offline HTML, URL, RSS, OPML, and issue parsers for CNKI publication navigation."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse
from xml.sax.saxutils import escape as xml_escape, quoteattr as xml_quoteattr

from bs4 import BeautifulSoup, NavigableString, Tag

from ._utils import clean_text as _clean

__all__ = [
    "KNOWN_INDEX_TAGS",
    "KNS_BASE_URL",
    "NAVI_BASE_URL",
    "NAVI_SEARCH_URL",
    "RSS_BASE_URL",
    "TOC_LOGIN_REQUIRED_MESSAGE",
    "build_journal_permanent_url",
    "build_journal_rss_url",
    "build_opml_xml",
    "normalize_issue",
    "parse_journal_detail_html",
    "parse_journal_search_html",
    "parse_journal_toc_html",
]

NAVI_BASE_URL = "https://navi.cnki.net"
NAVI_SEARCH_URL = "https://navi.cnki.net/knavi"
KNS_BASE_URL = "https://kns.cnki.net"
RSS_BASE_URL = "https://rss.cnki.net"
TOC_LOGIN_REQUIRED_MESSAGE = (
    "当前非校园网环境且未登录知网机构账号，请运行 cnki-mcp --auth --carsi 完成高校 CARSI 登录"
)

_ISSN_RE = re.compile(r"^\d{4}-\d{3}[\dXx]$")
_CN_RE = re.compile(r"^\d{2}-\d{3,4}(?:/[A-Za-z0-9]+)?$")

_BLOCK_TAGS = {
    "p",
    "div",
    "li",
    "ul",
    "ol",
    "dl",
    "dt",
    "dd",
    "tr",
    "td",
    "th",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "br",
    "hr",
    "section",
    "article",
}

KNOWN_INDEX_TAGS: tuple[str, ...] = (
    "北大核心",
    "CSSCI",
    "CSCD",
    "AMI",
    "WJCI",
    "SCI",
    "EI",
    "Scopus",
    "卓越期刊",
    "CAS",
    "JST",
    "网络首发",
)

_ASCII_INDEX_TAGS = {"CSSCI", "CSCD", "AMI", "WJCI", "SCI", "EI", "Scopus", "CAS", "JST"}

_DETAILED_INDEX_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"北大核心|中文核心期刊"), "北大核心"),
    (re.compile(r"中文社会科学引文索引"), "CSSCI"),
    (re.compile(r"中国科学引文数据库"), "CSCD"),
    (re.compile(r"人文社会科学期刊AMI|AMI综合评价"), "AMI"),
    (re.compile(r"世界期刊影响力指数"), "WJCI"),
    (re.compile(r"(?<!社会)科学引文索引|Science Citation Index"), "SCI"),
    (re.compile(r"工程索引|Engineering Index"), "EI"),
    (re.compile(r"(?<![A-Za-z])Scopus(?![A-Za-z])"), "Scopus"),
    (re.compile(r"卓越行动计划|卓越期刊"), "卓越期刊"),
    (re.compile(r"化学文摘"), "CAS"),
    (re.compile(r"日本科学技术振兴机构"), "JST"),
)

_NON_TITLE_LINK_TEXTS = {
    "详情",
    "查看详情",
    "更多",
    "进入",
    "阅读",
    "在线阅读",
    "原版目录浏览",
    "期刊",
    "期刊导航",
    "学术期刊",
    "报纸",
    "会议",
    "年鉴",
    "工具书",
    "博士",
    "硕士",
    "标准",
    "专利",
    "图书",
    "首页",
    "出版物检索",
}


def _clean_journal_query(query: str) -> str:
    """Strip whitespace and surrounding Chinese book title marks 《...》."""
    q = (query or "").strip()
    while len(q) > 2 and q.startswith("《") and q.endswith("》"):
        q = q[1:-1].strip()
    return q


def _normalize_year(year: int | str | None) -> str | None:
    """Normalize year input such as 2025, '2025', or '2025年' to '2025'."""
    if year is None:
        return None
    s = str(year).strip()
    if not s:
        return None
    m = re.match(r"^(\d{4})\s*年?$", s)
    if m:
        return m.group(1)
    return s


def _extract_block_lines(root: Tag | BeautifulSoup) -> list[str]:
    """Extract text lines preserving block element boundaries while keeping inline tags contiguous."""
    chunks: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, NavigableString):
            chunks.append(str(node))
            return
        if not isinstance(node, Tag):
            return
        tag_name = (node.name or "").lower()
        if tag_name in {"script", "style", "noscript"}:
            return
        if tag_name == "br":
            chunks.append("\n")
            return
        is_block = tag_name in _BLOCK_TAGS
        if is_block:
            chunks.append("\n")
        for child in node.children:
            _walk(child)
        if is_block:
            chunks.append("\n")

    _walk(root)
    raw = "".join(chunks)
    lines: list[str] = []
    for line in raw.splitlines():
        cleaned = _clean(line)
        if cleaned:
            lines.append(cleaned)
    return lines


def _extract_block_text(root: Tag | BeautifulSoup) -> str:
    """Join block-separated lines with newlines for reliable regex extraction."""
    return "\n".join(_extract_block_lines(root))


def _to_abs_url(href: str | None, base: str = NAVI_BASE_URL) -> str:
    """Convert relative or protocol-relative CNKI URLs to full https absolute URLs."""
    raw = (href or "").strip()
    if not raw or raw == "#" or raw.lower().startswith("javascript:"):
        return ""
    if raw.startswith("//"):
        return "https:" + raw
    if raw.startswith(("/kcms", "/KXReader")):
        return urljoin(KNS_BASE_URL, raw)
    if raw.startswith(("http://", "https://")):
        return raw
    return urljoin(base or NAVI_BASE_URL, raw)


def _extract_baseid(url: str) -> str:
    """Extract CNKI journal baseid from detail URL query string or ``/knavi/journals/<id>/detail`` path."""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        for key, values in qs.items():
            if key.lower() == "baseid" and values:
                val = values[0].strip()
                if val:
                    return val
        path_match = re.search(
            r"/knavi/journals/(?!index(?:/|$))([A-Za-z0-9_-]+)/detail(?:/|$)",
            parsed.path,
            flags=re.IGNORECASE,
        )
        if path_match:
            return path_match.group(1)
    except Exception:
        pass
    return ""


def build_journal_permanent_url(baseid: str) -> str:
    """Build CNKI permanent journal homepage URL when ``baseid`` is non-empty."""
    code = (baseid or "").strip()
    if not code:
        return ""
    return f"https://navi.cnki.net/knavi/journals/{code}/detail?uniplatform=NZKPT"


def build_journal_rss_url(baseid: str) -> str:
    """Build official login-free CNKI RSS 2.0 feed URL when ``baseid`` is non-empty."""
    code = (baseid or "").strip()
    if not code:
        return ""
    return f"https://rss.cnki.net/knavi/rss/{code}?pcode=CJFD,CCJD"


_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _sanitize_xml_str(value: Any) -> str:
    """Strip XML 1.0 illegal control codepoints prior to standard XML escaping."""
    if value is None:
        return ""
    return _ILLEGAL_XML_CHARS_RE.sub("", str(value))


def _format_rss_outline(item: dict[str, Any], indent: str) -> str | None:
    """Format a single OPML 2.0 RSS ``<outline ... />`` line with XML attribute escaping."""
    baseid = _clean(str(item.get("baseid") or ""))
    rss_url = _clean(str(item.get("rss_url") or item.get("xmlUrl") or ""))
    if not rss_url and baseid:
        rss_url = build_journal_rss_url(baseid)
    if not rss_url:
        return None

    name = (
        _clean(str(item.get("name_cn") or ""))
        or _clean(str(item.get("name") or ""))
        or _clean(str(item.get("journal_name") or ""))
        or _clean(str(item.get("title") or ""))
        or _clean(str(item.get("text") or ""))
        or baseid
        or rss_url
    )
    permanent_url = (
        _clean(str(item.get("permanent_url") or ""))
        or _clean(str(item.get("htmlUrl") or ""))
        or build_journal_permanent_url(baseid)
        or _clean(str(item.get("url") or ""))
    )

    safe_name = xml_quoteattr(_sanitize_xml_str(name))
    safe_xml_url = xml_quoteattr(_sanitize_xml_str(rss_url))
    safe_html_url = xml_quoteattr(_sanitize_xml_str(permanent_url))
    return (
        f'{indent}<outline type="rss" text={safe_name} title={safe_name} '
        f"xmlUrl={safe_xml_url} htmlUrl={safe_html_url} />"
    )


def build_opml_xml(items: list[dict[str, Any]], title: str = "CNKI 期刊订阅") -> str:
    """Generate a valid OPML 2.0 XML document (supporting flat or ``category``/``group`` outlines)."""
    doc_title = _sanitize_xml_str(title if title is not None else "CNKI 期刊订阅")
    escaped_title = xml_escape(doc_title)

    grouped: dict[str, list[dict[str, Any]]] = {}
    group_order: list[str] = []
    ungrouped: list[dict[str, Any]] = []

    for item in items or []:
        if not isinstance(item, dict):
            continue
        grp = _clean(str(item.get("category") or item.get("group") or ""))
        if grp:
            if grp not in grouped:
                grouped[grp] = []
                group_order.append(grp)
            grouped[grp].append(item)
        else:
            ungrouped.append(item)

    body_lines: list[str] = []
    for grp in group_order:
        child_lines = [
            line
            for entry in grouped[grp]
            if (line := _format_rss_outline(entry, "      ")) is not None
        ]
        if not child_lines:
            continue
        safe_grp = xml_quoteattr(_sanitize_xml_str(grp))
        body_lines.append(f"    <outline text={safe_grp} title={safe_grp}>")
        body_lines.extend(child_lines)
        body_lines.append("    </outline>")

    for entry in ungrouped:
        line = _format_rss_outline(entry, "    ")
        if line is not None:
            body_lines.append(line)

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        "  <head>",
        f"    <title>{escaped_title}</title>",
        "  </head>",
        "  <body>",
        *body_lines,
        "  </body>",
        "</opml>",
    ]
    return "\n".join(lines) + "\n"


def _extract_rss_baseid_from_tag(tag: Tag) -> str:
    """Extract journal ``baseid`` from an official CNKI RSS anchor tag if present."""
    href = _clean(tag.get("href"))
    if href:
        m_href = re.search(r"/knavi/rss/([A-Za-z0-9_-]+)", href, flags=re.IGNORECASE)
        if m_href:
            return m_href.group(1)
    name_attr = _clean(tag.get("name"))
    if name_attr.startswith("aRss") and len(name_attr) > 4:
        code = name_attr[4:].strip()
        if re.match(r"^[A-Za-z0-9_-]+$", code):
            return code
    return ""


def _extract_page_baseid(soup: BeautifulSoup, url: str = "") -> str:
    """Extract journal ``baseid`` from URL first, falling back to hidden ``input#pykm`` / ``input#baseid`` or RSS link."""
    baseid = _extract_baseid(url)
    if baseid:
        return baseid
    base_input = soup.select_one(
        'input#pykm, input[name="pykm"], input#baseid, input[name="baseid"]'
    )
    if base_input is not None:
        val = _clean(base_input.get("value"))
        if val:
            return val
    for rss_link in soup.select('a[href*="rss.cnki.net"], a[name^="aRss"]'):
        rss_code = _extract_rss_baseid_from_tag(rss_link)
        if rss_code:
            return rss_code
    return ""


def _extract_page_rss_url(soup: BeautifulSoup, baseid: str = "") -> str:
    """Extract official CNKI RSS 2.0 URL from page DOM, falling back to ``build_journal_rss_url(baseid)``."""
    for rss_link in soup.select('a[href*="rss.cnki.net"], a[name^="aRss"]'):
        abs_href = _to_abs_url(rss_link.get("href"), base=RSS_BASE_URL)
        if abs_href:
            return abs_href
    return build_journal_rss_url(baseid)


def _is_valid_journal_result_url(url: str) -> bool:
    """Return True only for actual journal detail URLs (excluding ``/knavi/journals/index`` nav links)."""
    if not url:
        return False
    parsed = urlparse(url)
    path = parsed.path or ""
    if "/knavi/detail" in path:
        return True
    return bool(
        re.search(
            r"/knavi/journals/(?!index(?:/|$))[A-Za-z0-9_-]+/detail(?:/|$)",
            path,
            flags=re.IGNORECASE,
        )
    )


def _is_journal_detail_url(journal: str) -> bool:
    """Check whether ``journal`` is already a CNKI journal detail URL."""
    s = (journal or "").strip()
    if not s:
        return False
    if s.startswith(("http://", "https://")):
        return True
    return "navi.cnki.net/knavi/" in s or s.startswith("/knavi/")


def _normalize_detail_url(journal: str) -> str:
    """Normalize a detail URL string to a full https URL."""
    s = journal.strip()
    if s.startswith(("http://", "https://")):
        return s
    if s.startswith("//"):
        return "https:" + s
    if s.startswith("navi.cnki.net/"):
        return "https://" + s
    return urljoin(NAVI_BASE_URL, s)


# ── Issue Normalization & Matching ──────────────────────────────────────────


def normalize_issue(issue: str) -> str:
    """Normalize CNKI issue strings to standard ``No.XX`` or supplement format.

    Examples:
        ``"1"``, ``"01"``, ``"1期"``, ``"01期"``, ``"第1期"``, ``"No.1"``, ``"No.01"`` -> ``"No.01"``
        ``"12"``, ``"第12期"`` -> ``"No.12"``
        ``"S1"``, ``"s01"``, ``"No.S1"``, ``"第S1期"``, ``"增刊1"`` -> ``"S1"``
        ``"Z1"``, ``"z01"``, ``"No.Z1"`` -> ``"Z1"``
    """
    if issue is None:
        return ""
    s = str(issue).strip()
    if not s:
        return ""

    # Strip optional leading year like "2025年01期" or "2025年第1期"
    s = re.sub(r"^\d{4}\s*年\s*", "", s).strip()

    # Handle explicit Chinese supplement notation like "增刊1", "增刊01", "增1期"
    m_supp_cn = re.match(r"^第?\s*增刊?\s*0*(\d+)\s*期?$", s)
    if m_supp_cn:
        return f"S{int(m_supp_cn.group(1))}"

    # Strip surrounding "第 ... 期" or trailing "期"
    s = re.sub(r"^第\s*", "", s)
    s = re.sub(r"\s*期$", "", s).strip()

    # Strip leading "No." / "no." / "No" prefix
    s = re.sub(r"^[Nn][Oo]\.?\s*", "", s).strip()

    # Pure numeric issue -> "No.01", "No.12", etc.
    if re.match(r"^\d+$", s):
        return f"No.{int(s):02d}"

    # Combined numeric range like "1-2" or "01-02" -> "No.01-02"
    m_range = re.match(r"^0*(\d+)\s*[-~—–/]\s*0*(\d+)$", s)
    if m_range:
        return f"No.{int(m_range.group(1)):02d}-{int(m_range.group(2)):02d}"

    # Alphanumeric supplement / combined code like "S1", "s01", "Z1", "z02", "A1"
    m_alpha = re.match(r"^([A-Za-z]+)\s*0*(\d+)$", s)
    if m_alpha:
        return f"{m_alpha.group(1).upper()}{int(m_alpha.group(2))}"

    return s


def _canonical_issue_token(issue: str) -> str:
    """Return a prefix-stripped canonical key so ``No.01``/``01``/``1`` and ``No.S1``/``S01``/``S1`` match."""
    norm = normalize_issue(issue)
    if not norm:
        return ""
    core = re.sub(r"^[Nn][Oo]\.?\s*", "", norm).strip()
    if re.match(r"^\d+$", core):
        return f"NUM:{int(core)}"
    m_range = re.match(r"^0*(\d+)-0*(\d+)$", core)
    if m_range:
        return f"RANGE:{int(m_range.group(1))}-{int(m_range.group(2))}"
    m_alpha = re.match(r"^([A-Za-z]+)0*(\d+)$", core)
    if m_alpha:
        return f"ALPHA:{m_alpha.group(1).upper()}:{int(m_alpha.group(2))}"
    return f"RAW:{core.upper()}"


def _match_issue(requested: str, candidate: str) -> bool:
    """Check whether ``candidate`` link text on the page matches ``requested`` issue."""
    req_raw = (requested or "").strip()
    cand_raw = (candidate or "").strip()
    if not req_raw or not cand_raw:
        return False
    if req_raw.lower() == cand_raw.lower():
        return True
    if normalize_issue(req_raw).lower() == normalize_issue(cand_raw).lower():
        return True
    req_tok = _canonical_issue_token(req_raw)
    cand_tok = _canonical_issue_token(cand_raw)
    return bool(req_tok and req_tok == cand_tok)


def _find_matching_issue(requested: str, available_issues: list[str]) -> str | None:
    """Find the actual page issue label matching ``requested`` from ``available_issues``."""
    for cand in available_issues:
        if _match_issue(requested, cand):
            return cand
    return None


def _pick_latest_issue(available_issues: list[str]) -> str | None:
    """Pick the latest issue of a year from ``available_issues``."""
    if not available_issues:
        return None

    best_regular: tuple[int, str] | None = None
    for item in available_issues:
        tok = _canonical_issue_token(item)
        if tok.startswith("NUM:"):
            num = int(tok.split(":", 1)[1])
            if best_regular is None or num > best_regular[0]:
                best_regular = (num, item)
        elif tok.startswith("RANGE:"):
            hi = int(tok.split("-", 1)[1])
            if best_regular is None or hi > best_regular[0]:
                best_regular = (hi, item)

    if best_regular is not None:
        return best_regular[1]
    return available_issues[0]


def _date_label_matches(date_label: str, year: str, issue: str) -> bool:
    """Check whether ``span.date-list`` (e.g. ``'2025年01期'``) already matches ``(year, issue)``."""
    label = _clean(date_label)
    if not label or not year or not issue:
        return False
    m = re.match(r"^(\d{4})\s*年\s*(.+)$", label)
    if not m:
        return False
    label_year, label_issue = m.group(1), m.group(2).strip()
    if label_year != str(year).strip():
        return False
    return _match_issue(issue, label_issue)


# ── Pure BeautifulSoup Parsers ──────────────────────────────────────────────


def _extract_link_title(link: Tag) -> str:
    """Extract clean journal title from a detail link without merging block metadata."""
    heading = link.select_one("h1, h2, h3, h4, .tit, .title, .name")
    if heading is not None:
        return _clean(heading.get_text())
    lines = _extract_block_lines(link)
    if lines:
        return lines[0]
    return _clean(link.get_text())


def _match_field(pattern: str, text: str) -> str:
    """Return group(1) of regex ``pattern`` in ``text`` stripped, or empty string."""
    m = re.search(pattern, text, flags=re.MULTILINE)
    return _clean(m.group(1)) if m else ""


def parse_journal_search_html(html: str, query: str = "") -> list[dict[str, Any]]:
    """Parse CNKI ``navi.cnki.net/knavi`` journal search results HTML.

    Sorts ``exact_match=True`` entries to the front while preserving relative order
    to prevent cross-journal mismatches (e.g. 《教育研究》 vs 《开放教育研究》).
    """
    if not html:
        return []

    soup = BeautifulSoup(html, "lxml")
    clean_q = _clean_journal_query(query)
    is_issn_q = bool(clean_q and _ISSN_RE.match(clean_q))
    is_cn_q = bool(clean_q and _CN_RE.match(clean_q))

    results: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    links = soup.select('a[href*="knavi/detail"], a[href*="knavi/journals/"]')
    for link in links:
        if link.find_parent(["header", "nav"]) is not None:
            continue

        name = _extract_link_title(link)
        if not name or len(name) < 2 or name in _NON_TITLE_LINK_TEXTS:
            continue

        abs_url = _to_abs_url(link.get("href"), base=NAVI_BASE_URL)
        if not abs_url or not _is_valid_journal_result_url(abs_url):
            continue

        baseid = _extract_baseid(abs_url)
        dedup_key = f"baseid:{baseid.upper()}" if baseid else f"url:{abs_url}"
        if dedup_key in seen_keys:
            continue

        container = (
            link.find_parent(["li", "tr", "dl"])
            or link.find_parent(
                class_=re.compile(r"list-item|result-item|journal-item|item", re.IGNORECASE)
            )
            or (link.parent.parent if link.parent and link.parent.parent else link.parent)
        )
        card_text = _extract_block_text(container) if container else ""

        issn = _match_field(
            r"ISSN[：:]\s*([0-9]{4}-[0-9]{3}[0-9Xx]|\S+?)(?=\s*(?:CN[：:]|主办|出版|复合|综合|被引|下载|$))",
            card_text,
        )
        cn = _match_field(
            r"CN[：:]\s*([0-9]{2}-[0-9]{3,4}(?:/[A-Za-z0-9]+)?|\S+?)(?=\s*(?:ISSN[：:]|主办|出版|复合|综合|被引|下载|$))",
            card_text,
        )
        sponsor = _match_field(
            r"(?:主办单位|出版单位|主办)[：:]\s*(.+?)(?=\s*(?:ISSN[：:]|CN[：:]|复合影响因子|综合影响因子|总?被引|总?下载|出版地|出版周期|语种|$))",
            card_text,
        )
        cif = _match_field(r"复合影响因子[^：:\n]*[：:]\s*([\d.]+)", card_text)
        aif = _match_field(r"综合影响因子[^：:\n]*[：:]\s*([\d.]+)", card_text)
        citations = _match_field(
            r"(?:总?被引(?:次数|频次)?)[：:]\s*([\d,，.万]+)",
            card_text,
        )
        downloads = _match_field(
            r"(?:总?下载(?:次数|频次|量)?)[：:]\s*([\d,，.万]+)",
            card_text,
        )

        exact_match = bool(
            clean_q
            and (
                name.strip() == clean_q
                or (is_issn_q and issn and issn.strip().upper() == clean_q.upper())
                or (is_cn_q and cn and cn.strip().upper() == clean_q.upper())
            )
        )

        seen_keys.add(dedup_key)
        results.append(
            {
                "name": name.strip(),
                "url": abs_url,
                "baseid": baseid,
                "permanent_url": build_journal_permanent_url(baseid),
                "rss_url": build_journal_rss_url(baseid),
                "issn": issn,
                "cn": cn,
                "sponsor": sponsor,
                "cif": cif,
                "aif": aif,
                "citations": citations,
                "downloads": downloads,
                "exact_match": exact_match,
            }
        )

    results.sort(key=lambda item: 0 if item["exact_match"] else 1)
    return results


def _parse_available_years(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """Extract all year/issue lists from ``#yearissue0`` and ``.yearissuepage`` ``dl.s-dataList``."""
    dls = soup.select(".yearissuepage dl.s-dataList, #yearissue0 dl.s-dataList, dl.s-dataList")
    years: list[dict[str, Any]] = []
    seen_years: dict[str, list[str]] = {}

    for dl in dls:
        dt = dl.select_one("dt")
        if dt is None:
            continue
        raw_year = _clean(dt.get_text())
        year_norm = _normalize_year(raw_year)
        if not year_norm or not re.match(r"^\d{4}$", year_norm):
            continue

        issue_links = dl.select("dd a")
        issues: list[str] = []
        for a in issue_links:
            txt = _clean(a.get_text())
            if txt and txt not in issues:
                issues.append(txt)

        if year_norm not in seen_years:
            seen_years[year_norm] = issues
            years.append({"year": year_norm, "issues": issues})
        else:
            existing = seen_years[year_norm]
            for iss in issues:
                if iss not in existing:
                    existing.append(iss)

    return years


def _extract_journal_titles_from_detail(soup: BeautifulSoup) -> tuple[str, str]:
    """Extract ``(name_cn, name_en)`` from journal detail page header.

    Note: CNKI HTML often nests ``<p>English Title</p>`` inside ``<h3 class="titbox">``,
    which HTML parsers like ``lxml`` implicitly close into an adjacent sibling ``<p>``.
    """
    title_el = soup.select_one("h3.titbox, h3.titbox1, .journal-title h3, h3.tit")
    if title_el is None:
        return "", ""

    lines = _extract_block_lines(title_el)
    filtered = [ln for ln in lines if ln not in KNOWN_INDEX_TAGS and ln != "更多介绍"]
    if not filtered:
        return "", ""

    name_cn = filtered[0]
    name_en = ""
    if len(filtered) > 1:
        candidate_en = filtered[1]
        if candidate_en != name_cn and candidate_en not in KNOWN_INDEX_TAGS:
            name_en = candidate_en

    if not name_en:
        sib = title_el.find_next_sibling()
        if isinstance(sib, Tag) and (sib.name or "").lower() in {"p", "span", "div"}:
            sib_classes = " ".join(sib.get("class") or []).lower()
            if not any(k in sib_classes for k in ("journaltype", "journal-type", "host", "tag")):
                sib_text = _clean(sib.get_text())
                if (
                    sib_text
                    and sib_text != name_cn
                    and sib_text not in KNOWN_INDEX_TAGS
                    and "：" not in sib_text
                    and "被以下数据库收录" not in sib_text
                    and re.search(r"[A-Za-z]{2,}", sib_text)
                ):
                    name_en = sib_text

    return name_cn, name_en


def _contains_index_tag(tag: str, text: str) -> bool:
    """Match indexing tag without false-positive substring matches inside English words."""
    if not text:
        return False
    if tag in _ASCII_INDEX_TAGS:
        pattern = rf"(?<![A-Za-z]){re.escape(tag)}(?![A-Za-z])"
        return bool(re.search(pattern, text))
    return tag in text


def _extract_indexing_info(
    soup: BeautifulSoup, name_cn: str, name_en: str
) -> tuple[list[str], list[str], str]:
    """Extract ``(indexed_in, detailed_indexing, meta_text)`` from journal detail DOM."""
    # Clone or exclude catalog/issue trees so paper titles never pollute journal indexing tags
    badge_texts: list[str] = []
    for sel in (
        ".journalType span",
        ".journal-type span",
        "p.journalType span",
        ".titbox ~ p.journalType span",
        "[class*='journalType'] span",
        ".tag-list span",
    ):
        for span in soup.select(sel):
            t = _clean(span.get_text())
            if t and t not in badge_texts:
                badge_texts.append(t)

    detailed_indexing: list[str] = []

    # Locate innermost heading/label containing "该刊被以下数据库收录" (skip outer wrapper divs/lis)
    _stop_section_kws = (
        "基本信息",
        "出版信息",
        "评价信息",
        "主办单位：",
        "主办单位:",
        "出版周期：",
        "出版周期:",
        "专辑名称：",
        "专辑名称:",
        "复合影响因子",
        "综合影响因子",
    )
    for heading in soup.find_all(["h4", "h5", "dt", "p", "div", "li", "label", "span"]):
        htext = _clean(heading.get_text())
        if "被以下数据库收录" not in htext and htext not in {"数据库收录", "数据库收录："}:
            continue
        if any(
            "被以下数据库收录" in _clean(child.get_text())
            for child in heading.find_all(
                ["h4", "h5", "dt", "p", "div", "ul", "dl", "li", "label", "span"],
                recursive=False,
            )
        ):
            continue

        # Check inline content on heading (or its immediate heading wrapper like <h4><label>...</label>：...</h4>)
        inline_holder = (
            heading.parent
            if isinstance(heading.parent, Tag)
            and (heading.parent.name or "").lower() in {"h4", "h5", "p", "dt"}
            else heading
        )
        inline_raw = _clean(inline_holder.get_text())
        if "：" in inline_raw or ":" in inline_raw:
            heading_clone = BeautifulSoup(str(inline_holder), "lxml")
            for a_more in heading_clone.find_all("a"):
                if "更多介绍" in _clean(a_more.get_text()):
                    a_more.decompose()
            htext_clean = _clean(heading_clone.get_text())
            if "：" in htext_clean or ":" in htext_clean:
                after = re.split(r"[：:]", htext_clean, maxsplit=1)[1].strip()
                if after:
                    for part in re.split(r"[;；\n]+", after):
                        p_clean = _clean(part)
                        if p_clean and p_clean != "更多介绍" and p_clean not in detailed_indexing:
                            detailed_indexing.append(p_clean)

        # Inspect following sibling(s); if heading is nested inside <h4> / <li> (e.g. ul#evaluateInfo),
        # walk up through label/span/h4/li ancestors to inspect parent <li>'s following siblings
        anchor: Tag | None = heading
        for _ in range(3):
            if anchor is None or not isinstance(anchor, Tag):
                break
            anc_name = (anchor.name or "").lower()
            if anc_name not in {"label", "span", "h4", "h5", "h6", "dt", "p", "li"}:
                break

            sib = anchor.find_next_sibling()
            steps = 0
            while sib is not None and steps < 6:
                steps += 1
                sib_name = (sib.name or "").lower()
                sib_text = _clean(sib.get_text())
                if sib_name in {"h3", "h4"} and "被以下数据库收录" not in sib_text:
                    break
                if any(kw in sib_text for kw in ("基本信息", "出版信息", "评价信息")):
                    # Stop if the entire sibling is the next section; if mixed, filter line by line below
                    lines_preview = _extract_block_lines(sib)
                    if lines_preview and any(kw in lines_preview[0] for kw in _stop_section_kws):
                        break

                hit_stop = False
                for line in _extract_block_lines(sib):
                    if any(kw in line for kw in _stop_section_kws):
                        hit_stop = True
                        break
                    if (
                        line
                        and line not in {"更多介绍", "收起", "收起介绍"}
                        and "被以下数据库收录" not in line
                        and line not in detailed_indexing
                    ):
                        detailed_indexing.append(line)
                if hit_stop or detailed_indexing:
                    break
                sib = sib.find_next_sibling()

            if detailed_indexing:
                break
            anchor = anchor.parent if isinstance(anchor.parent, Tag) else None

        if detailed_indexing:
            break

    # Remove #CataLogContent and year/issue selectors in-place on header_soup
    for noisy in soup.select("#CataLogContent, #yearissue0, .yearissuepage, script, style"):
        noisy.decompose()
    meta_text = _extract_block_text(soup)
    # Remove English title string from meta_text before scanning short ASCII tags
    meta_for_tags = meta_text
    if name_en:
        meta_for_tags = meta_for_tags.replace(name_en, " ")

    combined_tag_sources = "\n".join(badge_texts + detailed_indexing + [meta_for_tags])

    indexed_in: list[str] = []
    for tag in KNOWN_INDEX_TAGS:
        if (
            tag in badge_texts or _contains_index_tag(tag, combined_tag_sources)
        ) and tag not in indexed_in:
            indexed_in.append(tag)

    detail_joined = "\n".join(detailed_indexing)
    for pattern, canonical in _DETAILED_INDEX_PATTERNS:
        if pattern.search(detail_joined) and canonical not in indexed_in:
            indexed_in.append(canonical)

    for b in badge_texts:
        if b not in indexed_in and b not in {"更多介绍", name_cn, name_en} and len(b) <= 16:
            indexed_in.append(b)

    return indexed_in, detailed_indexing, meta_text


def parse_journal_detail_html(html: str, url: str = "") -> dict[str, Any]:
    """Parse CNKI journal detail page HTML into structured metadata, indexing, RSS, and issues."""
    if not html:
        empty_baseid = _extract_baseid(url)
        return {
            "name_cn": "",
            "name_en": "",
            "url": url,
            "baseid": empty_baseid,
            "permanent_url": build_journal_permanent_url(empty_baseid),
            "rss_url": build_journal_rss_url(empty_baseid),
            "issn": "",
            "cn": "",
            "sponsor": "",
            "frequency": "",
            "collection": "",
            "paper_count": "",
            "cif": "",
            "aif": "",
            "indexed_in": [],
            "detailed_indexing": [],
            "available_years": [],
        }

    soup = BeautifulSoup(html, "lxml")
    name_cn, name_en = _extract_journal_titles_from_detail(soup)
    available_years = _parse_available_years(soup)
    baseid = _extract_page_baseid(soup, url)
    permanent_url = build_journal_permanent_url(baseid)
    rss_url = _extract_page_rss_url(soup, baseid)

    indexed_in, detailed_indexing, meta_text = _extract_indexing_info(soup, name_cn, name_en)

    sponsor = _match_field(
        r"主办单位[：:]\s*(.+?)(?=\s*(?:出版周期|ISSN[：:]|CN[：:]|出版地|语种|开本|邮发代号|创刊|$))",
        meta_text,
    )
    frequency = _match_field(
        r"出版周期[：:]\s*(\S+?)(?=\s*(?:ISSN[：:]|CN[：:]|出版地|主办单位|语种|开本|$))",
        meta_text,
    )
    issn = _match_field(
        r"ISSN[：:]\s*([0-9]{4}-[0-9]{3}[0-9Xx]|\S+?)(?=\s*(?:CN[：:]|出版周期|出版地|主办|语种|开本|$))",
        meta_text,
    )
    cn = _match_field(
        r"CN[：:]\s*([0-9]{2}-[0-9]{3,4}(?:/[A-Za-z0-9]+)?|\S+?)(?=\s*(?:ISSN[：:]|出版周期|出版地|语种|开本|邮发代号|$))",
        meta_text,
    )
    collection = _match_field(
        r"专辑名称[：:]\s*(.+?)(?=\s*(?:专题名称|出版文献量|总下载次数|总被引次数|$))",
        meta_text,
    )
    paper_count = _match_field(
        r"出版文献量[：:]\s*(.+?)(?=\s*(?:总下载次数|总被引次数|评价信息|$))",
        meta_text,
    )
    cif = _match_field(r"复合影响因子[^：:\n]*[：:]\s*([\d.]+)", meta_text)
    aif = _match_field(r"综合影响因子[^：:\n]*[：:]\s*([\d.]+)", meta_text)

    return {
        "name_cn": name_cn,
        "name_en": name_en,
        "url": url,
        "baseid": baseid,
        "permanent_url": permanent_url,
        "rss_url": rss_url,
        "issn": issn,
        "cn": cn,
        "sponsor": sponsor,
        "frequency": frequency,
        "collection": collection,
        "paper_count": paper_count,
        "cif": cif,
        "aif": aif,
        "indexed_in": indexed_in,
        "detailed_indexing": detailed_indexing,
        "available_years": available_years,
    }


def _extract_toc_pdf_url(soup: BeautifulSoup, page_url: str) -> str | None:
    """Extract original TOC preview/download URL from ``a.btn-preview:not(.btn-back)``."""
    for btn in soup.select("a.btn-preview"):
        classes = btn.get("class") or []
        if "btn-back" in classes:
            continue
        style = (btn.get("style") or "").lower()
        if re.search(r"display\s*:\s*none", style):
            continue
        abs_href = _to_abs_url(btn.get("href"), base=page_url or NAVI_BASE_URL)
        if abs_href:
            return abs_href
    return None


def _extract_paper_from_dd(dd: Tag, no: int, section: str, page_url: str) -> dict[str, Any] | None:
    """Extract single paper entry from a ``#CataLogContent dd.row`` element."""
    title_link = dd.select_one("span.name a") or dd.select_one("a")
    if title_link is None:
        title_span = dd.select_one("span.name")
        if title_span is None:
            return None
        title = _clean(title_span.get_text())
        paper_url = ""
    else:
        title = _clean(title_link.get_text())
        paper_url = _to_abs_url(title_link.get("href"), base=page_url or NAVI_BASE_URL)

    if not title:
        return None

    author_el = dd.select_one("span.author")
    authors = _clean(author_el.get_text()) if author_el else ""
    authors = re.sub(r"[;；]+$", "", authors).strip()

    pages_el = dd.select_one("span.company")
    pages = _clean(pages_el.get_text()) if pages_el else ""

    encrypt_el = dd.select_one('b[name="encrypt"]')
    paper_id = _clean(encrypt_el.get("id")) if encrypt_el else ""
    if not paper_id and paper_url:
        try:
            qs = parse_qs(urlparse(paper_url).query)
            if qs.get("filename"):
                paper_id = qs["filename"][0].strip()
        except Exception:
            pass

    return {
        "no": no,
        "title": title,
        "url": paper_url,
        "authors": authors,
        "pages": pages,
        "section": section,
        "paper_id": paper_id,
    }


def parse_journal_toc_html(html: str, url: str = "") -> dict[str, Any]:
    """Parse CNKI journal TOC HTML (``#CataLogContent`` + issue header + available years)."""
    if not html:
        empty_baseid = _extract_baseid(url)
        return {
            "journal_name": "",
            "url": url,
            "baseid": empty_baseid,
            "permanent_url": build_journal_permanent_url(empty_baseid),
            "rss_url": build_journal_rss_url(empty_baseid),
            "issue_label": "",
            "paper_count": 0,
            "toc_pdf_url": None,
            "papers": [],
            "available_years": [],
        }

    soup = BeautifulSoup(html, "lxml")
    name_cn, _ = _extract_journal_titles_from_detail(soup)
    baseid = _extract_page_baseid(soup, url)
    permanent_url = build_journal_permanent_url(baseid)
    rss_url = _extract_page_rss_url(soup, baseid)

    date_el = soup.select_one("span.date-list")
    issue_label = _clean(date_el.get_text()) if date_el else ""

    toc_pdf_url = _extract_toc_pdf_url(soup, page_url=url)
    available_years = _parse_available_years(soup)

    catalog = soup.select_one("#CataLogContent") or soup
    papers: list[dict[str, Any]] = []

    inner_dls = (
        [dl for dl in catalog.find_all("dl") if "s-dataList" not in (dl.get("class") or [])]
        if isinstance(catalog, Tag) and (catalog.name or "").lower() != "dl"
        else []
    )
    if inner_dls:
        for dl in inner_dls:
            current_section = ""
            for node in dl.find_all(["dt", "dd"]):
                if node.name == "dt":
                    current_section = _clean(node.get_text())
                elif node.name == "dd" and "row" in (node.get("class") or []):
                    paper = _extract_paper_from_dd(
                        node, no=len(papers) + 1, section=current_section, page_url=url
                    )
                    if paper:
                        papers.append(paper)

    if not papers:
        current_section = ""
        for node in catalog.find_all(["dt", "dd"]):
            # Ignore year-selector dt/dd when catalog fell back to full soup
            if node.find_parent(class_="s-dataList") is not None:
                continue
            if node.name == "dt":
                current_section = _clean(node.get_text())
            elif node.name == "dd" and "row" in (node.get("class") or []):
                paper = _extract_paper_from_dd(
                    node, no=len(papers) + 1, section=current_section, page_url=url
                )
                if paper:
                    papers.append(paper)

    return {
        "journal_name": name_cn,
        "url": url,
        "baseid": baseid,
        "permanent_url": permanent_url,
        "rss_url": rss_url,
        "issue_label": issue_label,
        "paper_count": len(papers),
        "toc_pdf_url": toc_pdf_url,
        "papers": papers,
        "available_years": available_years,
    }


def _resolve_search_type(query: str, search_type: str = "auto") -> str:
    """Resolve effective CNKI journal search type: ``ISSN``, ``CN``, ``sponsor``, or ``title``."""
    raw_type = (search_type or "auto").strip()
    lower = raw_type.lower()
    if lower in {"", "auto"}:
        if _ISSN_RE.match(query):
            return "ISSN"
        if _CN_RE.match(query) or re.match(r"^\d{2}-\d{4}", query):
            return "CN"
        return "title"
    if lower == "issn":
        return "ISSN"
    if lower == "cn":
        return "CN"
    if lower in {"sponsor", "主办单位"}:
        return "sponsor"
    return "title"
