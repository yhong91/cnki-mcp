"""Pure offline HTML, citation API, EndNote, and GetExport parsers for CNKI papers."""

from __future__ import annotations

import copy
import html as html_lib
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup, Tag

from ._utils import clean_text as _clean

__all__ = [
    "CNKI_EXPORT_API_URL",
    "CNKI_PRO_SEARCH_URL",
    "CNKI_SIMPLE_SEARCH_URL",
    "DOC_TYPE_CLASSIDS",
    "SORT_BY_CODES",
    "SOURCE_CATEGORY_CODES",
    "VALID_CITATION_TABS",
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
]

CNKI_SIMPLE_SEARCH_URL = "https://kns.cnki.net/kns8s/search"
CNKI_PRO_SEARCH_URL = "https://kns.cnki.net/kns8s/AdvSearch?type=expert"
CNKI_EXPORT_API_URL = "https://kns.cnki.net/dm8/API/GetExport"

_DBCODE_DOC_TYPE_MAP: dict[str, str] = {
    "CJFQ": "期刊论文",
    "CAPJ": "期刊论文",
    "CJFD": "期刊论文",
    "CDFD": "博士学位论文",
    "CMFD": "硕士学位论文",
    "CDMD": "学位论文",
    "CIPD": "会议论文",
    "CPFD": "会议论文",
    "CCND": "报纸",
    "CISD": "标准",
    "SCSF": "标准",
    "SCPD": "专利",
}

VALID_CITATION_TABS = (
    "references",
    "citations",
    "coreferences",
    "secondreferences",
    "secondcitations",
)

SOURCE_CATEGORY_CODES: dict[str, str] = {
    "北大核心": "P01",
    "CSSCI": "P0209",
    "AMI": "P13",
    "CSCD": "P0210",
    "WJCI": "P12",
    "EI": "P0202",
    "SCI": "P0201",
}

_SOURCE_CATEGORY_ALIASES: dict[str, str] = {
    "北大核心": "北大核心",
    "中文核心": "北大核心",
    "核心": "北大核心",
    "hx": "北大核心",
    "pku": "北大核心",
    "pkucore": "北大核心",
    "p01": "北大核心",
    "cssci": "CSSCI",
    "南大核心": "CSSCI",
    "p0209": "CSSCI",
    "cscd": "CSCD",
    "p0210": "CSCD",
    "sci": "SCI",
    "p0201": "SCI",
    "ei": "EI",
    "p0202": "EI",
    "ami": "AMI",
    "p13": "AMI",
    "wjci": "WJCI",
    "p12": "WJCI",
}


def normalize_source_categories(
    categories: list[str] | tuple[str, ...] | str | None,
) -> list[tuple[str, str]]:
    """规范化来源类别参数为 `[(标准名称, LYBSM 编码), ...]`，自动去重并保留顺序。"""
    if not categories:
        return []
    raw_items = re.split(r"[,，;；]+", categories) if isinstance(categories, str) else categories
    normalized: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in raw_items:
        token = str(item or "").strip()
        if not token:
            continue
        canonical = _SOURCE_CATEGORY_ALIASES.get(token.lower()) or _SOURCE_CATEGORY_ALIASES.get(
            token
        )
        if canonical:
            code = SOURCE_CATEGORY_CODES[canonical]
            if canonical not in seen:
                seen.add(canonical)
                normalized.append((canonical, code))
        elif token not in seen:
            seen.add(token)
            normalized.append((token, ""))
    return normalized


SORT_BY_CODES: dict[str, str] = {
    "FFD": "相关度",
    "PT": "发表时间",
    "CF": "被引",
    "DFR": "下载",
    "ZH": "综合",
}

_SORT_BY_ALIASES: dict[str, str] = {
    "ffd": "FFD",
    "relevance": "FFD",
    "相关度": "FFD",
    "pt": "PT",
    "date": "PT",
    "time": "PT",
    "发表时间": "PT",
    "时间": "PT",
    "cf": "CF",
    "citations": "CF",
    "cited": "CF",
    "被引": "CF",
    "被引频次": "CF",
    "dfr": "DFR",
    "downloads": "DFR",
    "下载": "DFR",
    "下载频次": "DFR",
    "zh": "ZH",
    "comprehensive": "ZH",
    "综合": "ZH",
}


def normalize_sort_by(sort_by: str | None) -> str:
    """将排序参数规范化为知网排序栏 ID（`FFD`/`PT`/`CF`/`DFR`/`ZH`）；空值返回 `""`。"""
    raw = (sort_by or "").strip()
    if not raw:
        return ""
    canonical = _SORT_BY_ALIASES.get(raw.lower()) or _SORT_BY_ALIASES.get(raw)
    if canonical:
        return canonical
    valid = ", ".join(SORT_BY_CODES.keys())
    raise ValueError(f"不支持的排序方式 {raw!r}，可选值：{valid}")


DOC_TYPE_CLASSIDS: dict[str, str] = {
    "学术期刊": "YSTT4HG0",
    "学位论文": "LSTPFY1C",
    "博士": "RMJLXHZ3",
    "硕士": "JQIRZIYA",
    "会议": "JUP3MUPD",
    "报纸": "MPMFIG1A",
    "图书": "EMRPGLPA",
    "专利": "VUDIXAIY",
    "标准": "WQ0UVIAA",
    "年鉴": "HHCPM1F8",
}

_DOC_TYPE_ALIASES: dict[str, str] = {
    "学术期刊": "学术期刊",
    "期刊": "学术期刊",
    "期刊论文": "学术期刊",
    "journal": "学术期刊",
    "journals": "学术期刊",
    "cjfq": "学术期刊",
    "cjfd": "学术期刊",
    "学位论文": "学位论文",
    "学位": "学位论文",
    "硕博": "学位论文",
    "硕博论文": "学位论文",
    "thesis": "学位论文",
    "dissertation": "学位论文",
    "cdmd": "学位论文",
    "博士": "博士",
    "博士论文": "博士",
    "博士学位论文": "博士",
    "phd": "博士",
    "doctoral": "博士",
    "cdfd": "博士",
    "硕士": "硕士",
    "硕士论文": "硕士",
    "硕士学位论文": "硕士",
    "master": "硕士",
    "cmfd": "硕士",
    "会议": "会议",
    "会议论文": "会议",
    "conference": "会议",
    "cipd": "会议",
    "cpfd": "会议",
    "报纸": "报纸",
    "newspaper": "报纸",
    "ccnd": "报纸",
    "图书": "图书",
    "book": "图书",
    "专利": "专利",
    "patent": "专利",
    "scpd": "专利",
    "标准": "标准",
    "standard": "标准",
    "cisd": "标准",
    "年鉴": "年鉴",
    "almanac": "年鉴",
}


def normalize_doc_type(doc_type: str | None) -> tuple[str, str] | None:
    """将文献类型参数规范化为 `(标准中文名, classid)`；空值返回 `None`。"""
    raw = (doc_type or "").strip()
    if not raw:
        return None
    canonical = _DOC_TYPE_ALIASES.get(raw.lower()) or _DOC_TYPE_ALIASES.get(raw)
    if canonical:
        return canonical, DOC_TYPE_CLASSIDS[canonical]
    valid = "、".join(DOC_TYPE_CLASSIDS.keys())
    raise ValueError(f"不支持的文献类型 {raw!r}，可选值：{valid}")


def _parse_cnki_count_text(text: str) -> int | None:
    """将知网计数文本（如 `122,483` 或 `1.41万`）解析为整数。"""
    cleaned = text.replace(",", "").replace("，", "").strip()
    if not cleaned:
        return None
    wan_match = re.search(r"(\d+(?:\.\d+)?)\s*万", cleaned)
    if wan_match:
        return round(float(wan_match.group(1)) * 10_000)
    int_match = re.search(r"\d+", cleaned)
    if int_match:
        return int(int_match.group(0))
    return None


def parse_search_pagination(html: str) -> dict[str, int | None]:
    """解析 CNKI 检索结果页的总命中数（`.pagerTitleCell`）与当前页/总页数（`.countPageMark`）。"""
    result: dict[str, int | None] = {
        "total_hits": None,
        "current_page": None,
        "page_count": None,
    }
    if not html or not html.strip():
        return result

    soup = BeautifulSoup(html, "lxml")

    pager_cell = soup.select_one(".pagerTitleCell")
    if pager_cell:
        em = pager_cell.select_one("em")
        raw_hits = _clean(em.get_text(" ", strip=True)) if em else _clean(pager_cell.get_text(" "))
        result["total_hits"] = _parse_cnki_count_text(raw_hits)

    page_mark = soup.select_one(".countPageMark")
    if page_mark:
        mark_text = _clean(page_mark.get_text(" ", strip=True))
        mark_match = re.search(r"(\d+)\s*/\s*(\d+)", mark_text)
        if mark_match:
            result["current_page"] = int(mark_match.group(1))
            result["page_count"] = int(mark_match.group(2))
        if result["page_count"] is None:
            data_num = (page_mark.get("data-pagenum") or "").strip()
            if data_num.isdigit():
                result["page_count"] = int(data_num)

    return result


_BADGE_RE = re.compile(r"网络首发|免费|增强出版|优先出版|附视频")


def _extract_text(tag: Tag | None, default: str = "") -> str:
    """安全提取 BeautifulSoup 节点的纯文本。"""
    return _clean(tag.get_text(" ", strip=True)) if tag else default


def _normalize_cnki_url(href: str | None) -> str:
    """将相对或协议相对链接规范化为完整 CNKI URL。"""
    if not href:
        return ""
    raw = href.strip()
    if not raw or raw.startswith("javascript:"):
        return ""
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("//"):
        return "https:" + raw
    if raw.startswith("/"):
        return "https://kns.cnki.net" + raw
    return "https://kns.cnki.net/" + raw


def _normalize_source_name(source: str | None) -> str:
    """规范化刊名用于精确比对（去除首尾空白与外层书名号《》）。"""
    if not source:
        return ""
    s = _clean(source)
    if s.startswith("《") and s.endswith("》") and len(s) > 2:
        s = s[1:-1].strip()
    return s


# ─────────────────────────────────────────────────────────────
# 纯离线解析函数（供单元测试与在线抓取共用）
# ─────────────────────────────────────────────────────────────


def parse_search_results(html: str, exact_source: str | None = None) -> list[dict]:
    """解析 CNKI 检索结果 HTML，提取论文列表。

    Args:
        html: 检索结果页面 HTML。
        exact_source: 若传入非空刊名，严格过滤 `source.strip() == exact_source.strip()`，
            防止同名包含导致的串刊（如《教育研究》混入《开放教育研究》）。
    """
    if not html or not html.strip():
        return []

    soup = BeautifulSoup(html, "lxml")
    results: list[dict] = []

    table = soup.select_one("table.result-table-list")
    if table:
        rows = table.select("tbody tr") or table.select("tr")
        for row in rows:
            article = _extract_article_row(row)
            if article:
                results.append(article)

    if not results and not table:
        results = _fallback_parse(soup)

    if exact_source is not None and exact_source.strip():
        target = _normalize_source_name(exact_source)
        results = [
            item for item in results if _normalize_source_name(item.get("source", "")) == target
        ]

    return results


def _extract_article_row(row: Tag) -> dict | None:
    """从 `table.result-table-list` 的单行 `tr` 提取论文信息，兼容语义类名与位置列索引。"""
    cells = row.find_all("td", recursive=False) or row.select("td")
    if len(cells) < 4 and not row.select_one("td.name"):
        return None

    # 题名与链接
    title_cell = row.select_one("td.name") or (cells[1] if len(cells) > 1 else None)
    if not title_cell:
        return None

    link = (
        title_cell.select_one("a.fz14")
        or title_cell.select_one("a[href]")
        or title_cell.select_one("a")
    )
    if not link:
        return None

    raw_title = _clean(link.get_text(" ", strip=True))
    title_clean = _clean(_BADGE_RE.sub("", raw_title))
    if not title_clean or len(title_clean) < 2:
        return None

    href = _normalize_cnki_url(link.get("href", ""))

    # 作者
    author_cell = row.select_one("td.author") or (cells[2] if len(cells) > 2 else None)
    authors: list[str] = []
    if author_cell:
        author_links = author_cell.select("a.KnowledgeNetLink") or author_cell.select("a")
        if author_links:
            for a in author_links:
                name = _clean(_BADGE_RE.sub("", a.get_text(" ", strip=True)))
                if name:
                    authors.append(name)
        else:
            authors_raw = _clean(_BADGE_RE.sub("", author_cell.get_text(" ", strip=True)))
            authors = [a.strip() for a in re.split(r"[;；,，]", authors_raw) if a.strip()]

    # 来源（期刊/会议/学位授予单位）
    source_cell = row.select_one("td.source") or (cells[3] if len(cells) > 3 else None)
    source = ""
    if source_cell:
        source_link = source_cell.select_one("a")
        source = _extract_text(source_link) if source_link else _extract_text(source_cell)

    # 加密导出标识（用于 dm8/API/GetExport 批量极速导出）
    export_input = (
        row.select_one("td.seq input[value]")
        or row.select_one("input.cbItem[value]")
        or row.select_one("td input[type='checkbox'][value]")
        or row.select_one("input[value]")
    )
    export_id = _clean(export_input.get("value", "")) if export_input else ""

    # 发表时间、数据库、被引、下载
    date_cell = row.select_one("td.date") or (cells[4] if len(cells) > 4 else None)
    data_cell = row.select_one("td.data") or (cells[5] if len(cells) > 5 else None)
    quote_cell = row.select_one("td.quote") or (cells[6] if len(cells) > 6 else None)
    dl_cell = row.select_one("td.download") or (cells[7] if len(cells) > 7 else None)

    return {
        "title": title_clean,
        "url": href,
        "authors": authors,
        "source": source,
        "date": _extract_text(date_cell),
        "database": _extract_text(data_cell),
        "citation_count": _extract_text(quote_cell),
        "download_count": _extract_text(dl_cell),
        "export_id": export_id,
    }


def _fallback_parse(soup: BeautifulSoup) -> list[dict]:
    """兜底解析：当标准表格不存在时，提取页面中的知网文章详情链接。"""
    results: list[dict] = []
    seen_titles: set[str] = set()

    for link in soup.select("a[href]"):
        raw_title = _clean(link.get_text(" ", strip=True))
        title = _clean(_BADGE_RE.sub("", raw_title))
        href = link.get("href", "")
        if not title or len(title) < 4 or title in seen_titles:
            continue

        if any(kw in href for kw in ("/kcms2/article/", "/detail/", "dbcode=", "filename=")):
            seen_titles.add(title)
            results.append(
                {
                    "title": title,
                    "url": _normalize_cnki_url(href),
                    "authors": [],
                    "source": "",
                    "date": "",
                    "database": "",
                    "citation_count": "",
                    "download_count": "",
                    "export_id": "",
                }
            )

    return results


def _clean_author_name(tag: Tag) -> str:
    """提取作者姓名，剥离上标机构编号（如 `张三<sup>1,2</sup>` 或 `张三1`）。"""
    cloned = copy.copy(tag)
    for sup in cloned.select("sup"):
        sup.decompose()
    text = _clean(cloned.get_text(" ", strip=True))
    text = re.sub(r"[\d,，*]+$", "", text).strip()
    return text


def _clean_org_name(text: str) -> str:
    """清理作者单位名称，去掉前置序号如 `1. 北京大学`。"""
    cleaned = _clean(text)
    cleaned = re.sub(r"^\d+\.\s*", "", cleaned).strip()
    return cleaned


def _extract_clean_title(tag: Tag) -> str:
    """提取文章标题，跳过 `#corr-video` 与 `display:none` 隐藏节点，保护 `<sup>`/`<sub>` 公式文本不丢失或断词。"""
    frag = BeautifulSoup(str(tag), "lxml")
    root = frag.find(tag.name) or frag
    for bad in root.select("#corr-video, .icon-shoufa, .marktip, span.btn, script, style"):
        bad.decompose()
    for el in list(root.find_all(True)):
        style = (el.get("style") or "").lower()
        if re.search(r"display\s*:\s*none", style) or el.has_attr("hidden"):
            el.decompose()
        elif el.name == "br":
            el.replace_with(" ")
    title_txt = _clean(root.get_text("", strip=False))
    return re.sub(r"\s*(?:网络首发|附视频|增强出版|优先出版|免费)\s*$", "", title_txt).strip()


def _extract_rowtit_pairs(soup: BeautifulSoup) -> list[tuple[str, str, list[Tag]]]:
    """提取详情页中所有 `span.rowtit` 键值项（兼容同一 `.row` 内并列多个 `span.rowtit` 的布局）。"""
    pairs: list[tuple[str, str, list[Tag]]] = []
    for label_el in soup.select("span.rowtit"):
        label = _clean(label_el.get_text(" ", strip=True))
        if not label:
            continue
        val_parts: list[str] = []
        links: list[Tag] = []
        for sib in label_el.next_siblings:
            if isinstance(sib, Tag):
                if "rowtit" in (sib.get("class") or []):
                    break
                if sib.select_one("span.rowtit"):
                    break
                txt = _clean(sib.get_text(" ", strip=True))
                if txt:
                    val_parts.append(txt)
                if sib.name == "a":
                    links.append(sib)
                else:
                    links.extend(sib.select("a"))
            else:
                txt = _clean(str(sib))
                if txt:
                    val_parts.append(txt)
        pairs.append((label, _clean(" ".join(val_parts)), links))
    return pairs


def parse_article_detail(html: str) -> dict:
    """解析 CNKI 论文详情页 HTML，提取元数据、隐藏域永久链接、期刊卷期页码及博硕士论文导师/专业等字段。"""
    result: dict[str, Any] = {
        "title": "",
        "authors": [],
        "organizations": [],
        "source": "",
        "date": "",
        "abstract": "",
        "keywords": [],
        "fund": "",
        "doi": "",
        "doi_url": "",
        "classification": "",
        "export_id": "",
        "dbcode": "",
        "dbname": "",
        "filename": "",
        "permanent_url": "",
        "doc_type": "",
        "volume": "",
        "issue": "",
        "pages": "",
        "page_count": "",
        "advisor": "",
        "degree": "",
        "university": "",
        "major": "",
    }
    if not html or not html.strip():
        return result

    soup = BeautifulSoup(html, "lxml")

    # 0. 隐藏域提取（export_id / dbcode / dbname / filename）与永久链接构造
    export_el = soup.select_one("input#export-id")
    if export_el and export_el.get("value"):
        result["export_id"] = _clean(export_el.get("value"))
    else:
        ai_link = soup.select_one("li.btn-cnki-ai a[href]")
        if ai_link:
            qs = parse_qs(urlparse(ai_link.get("href", "")).query)
            if qs.get("cid"):
                result["export_id"] = _clean(qs["cid"][0])

    for input_id, field_key in (
        ("paramdbcode", "dbcode"),
        ("paramdbname", "dbname"),
        ("paramfilename", "filename"),
    ):
        inp = soup.select_one(f"input#{input_id}")
        if inp and inp.get("value"):
            result[field_key] = _clean(inp.get("value"))

    if not (result["dbcode"] and result["filename"]):
        note_link = soup.select_one("li.btn-note a[href], a[href*='dbcode='][href*='filename=']")
        if note_link:
            qs = parse_qs(urlparse(note_link.get("href", "")).query)
            if not result["dbcode"] and qs.get("dbcode"):
                result["dbcode"] = _clean(qs["dbcode"][0])
            if not result["dbname"] and (qs.get("dbname") or qs.get("tablename")):
                result["dbname"] = _clean((qs.get("dbname") or qs.get("tablename") or [""])[0])
            if not result["filename"] and qs.get("filename"):
                result["filename"] = _clean(qs["filename"][0])

    if result["dbcode"] and result["filename"]:
        result["permanent_url"] = (
            f"https://kns.cnki.net/KCMS/detail/detail.aspx?"
            f"dbcode={result['dbcode']}&dbname={result['dbname']}&filename={result['filename']}"
        )

    dbcode_upper = result["dbcode"].upper()
    dbname_upper = result["dbname"].upper()
    if dbcode_upper in _DBCODE_DOC_TYPE_MAP:
        result["doc_type"] = _DBCODE_DOC_TYPE_MAP[dbcode_upper]

    # 1. 标题（保护 sup/sub 化学式与数学上下标）
    for sel in (".brief h1", ".wx-tit h1", "h1", ".title", "[class*='title']"):
        tag = soup.select_one(sel)
        if tag:
            title_txt = _extract_clean_title(tag)
            if title_txt:
                result["title"] = title_txt
                break

    # 2. 作者与单位（CNKI 详情页 `.brief` 中通常有两个 `h3.author`：第一个为作者，第二个为单位）
    authors: list[str] = []
    organizations: list[str] = []

    author_h3s = soup.select(".brief h3.author, .wx-tit h3.author")
    if author_h3s:
        for idx, h3 in enumerate(author_h3s):
            links = h3.select("a")
            if links:
                for a in links:
                    href = a.get("href", "")
                    if "organ" in href:
                        org = _clean_org_name(a.get_text(" ", strip=True))
                        if org and org not in organizations:
                            organizations.append(org)
                    elif "author" in href or idx == 0:
                        name = _clean_author_name(a)
                        if name and name not in authors:
                            authors.append(name)
                    else:
                        org = _clean_org_name(a.get_text(" ", strip=True))
                        if org and org not in organizations:
                            organizations.append(org)
            else:
                raw_txt = _clean(h3.get_text(" ", strip=True))
                if idx == 0 and raw_txt:
                    for item in re.split(r"[;；,，]", raw_txt):
                        n = re.sub(r"[\d,，*]+$", "", item.strip()).strip()
                        if n and n not in authors:
                            authors.append(n)
                elif idx >= 1 and raw_txt:
                    for item in re.split(r"[;；]", raw_txt):
                        org = _clean_org_name(item)
                        if org and org not in organizations:
                            organizations.append(org)

    if not authors:
        for sel in (
            "#authorpart a",
            "a[href*='author/detail']",
            "a[href*='author']",
            ".author a",
            "[class*='author'] a",
        ):
            tags = [t for t in soup.select(sel) if "organ" not in (t.get("href") or "")]
            if tags:
                for t in tags:
                    name = _clean_author_name(t)
                    if name and name not in authors:
                        authors.append(name)
                if authors:
                    break
        if not authors:
            author_box = soup.select_one("#authorpart, .author")
            if author_box:
                for item in re.split(r"[;；,，]", _clean(author_box.get_text(" ", strip=True))):
                    n = re.sub(r"^(?:作者[：:]\s*)", "", item).strip()
                    n = re.sub(r"[\d,，*]+$", "", n).strip()
                    if n and n not in authors:
                        authors.append(n)

    if not organizations:
        for sel in (
            "a[href*='organ/detail']",
            "a[href*='organ']",
            ".orgn a",
            "[class*='organization'] a",
            "[class*='affiliation'] a",
            "[class*='org'] a",
        ):
            tags = soup.select(sel)
            if tags:
                for t in tags:
                    org = _clean_org_name(t.get_text(" ", strip=True))
                    if org and org not in organizations:
                        organizations.append(org)
                if organizations:
                    break
        if not organizations:
            org_box = soup.select_one(".orgn, .organization, .affiliation, [class*='affiliation']")
            if org_box:
                raw_org = re.sub(
                    r"^(?:单位|机构|作者单位)[：:]\s*",
                    "",
                    _clean(org_box.get_text(" ", strip=True)),
                )
                for item in re.split(r"[;；]", raw_org):
                    org = _clean_org_name(item)
                    if org and org not in organizations:
                        organizations.append(org)

    result["authors"] = authors
    result["organizations"] = organizations

    # 3. 期刊 / 文献来源及 `.top-tip` 卷期页码提取
    for sel in (
        ".top-tip span a",
        ".top-tip a",
        ".doc-top a",
        "[class*='source'] a",
        "[class*='journal'] a",
        "[class*='source']",
        "[class*='journal']",
    ):
        tag = soup.select_one(sel)
        if tag:
            src_txt = _clean(tag.get_text(" ", strip=True))
            src_txt = re.sub(r"^(?:来源|期刊)[：:]\s*", "", src_txt).rstrip(".。 ").strip()
            if src_txt:
                result["source"] = src_txt
                break

    top_tip_el = soup.select_one(".top-tip")
    top_tip_txt = _clean(top_tip_el.get_text(" ", strip=True)) if top_tip_el else ""
    if top_tip_txt:
        vip_match = re.search(
            r"(?P<year>(?:19|20)\d{2})\s*(?:,\s*(?P<volume>[A-Za-z0-9]+))?\s*"
            r"(?:\(\s*(?P<issue>[A-Za-z0-9\-]+)\s*\))?\s*(?::\s*(?P<pages>[\d,\s\-–~+]+))?",
            top_tip_txt,
        )
        if vip_match:
            if vip_match.group("volume"):
                result["volume"] = vip_match.group("volume").strip()
            if vip_match.group("issue"):
                result["issue"] = vip_match.group("issue").strip()
            if vip_match.group("pages"):
                result["pages"] = re.sub(r"\s+", "", vip_match.group("pages")).strip()
            if not result["date"]:
                result["date"] = vip_match.group("year").strip()
        else:
            cn_vip = re.search(
                r"(?:19|20)\d{2}\s*年\s*(?:第?\s*(?P<volume>\d+)\s*卷\s*)?(?:第?\s*(?P<issue>[A-Za-z0-9\-]+)\s*期)?",
                top_tip_txt,
            )
            if cn_vip:
                if cn_vip.group("volume"):
                    result["volume"] = cn_vip.group("volume").strip()
                if cn_vip.group("issue"):
                    result["issue"] = cn_vip.group("issue").strip()

    # `.total-inform` 页码与总页数提取
    total_inform_el = soup.select_one(".total-inform")
    if total_inform_el:
        inform_txt = _clean(total_inform_el.get_text(" ", strip=True))
        if not result["pages"]:
            pm = re.search(r"页码[：:]\s*([\d,\-+~–A-Za-z]+)", inform_txt)
            if pm:
                result["pages"] = pm.group(1).strip()
        pcm = re.search(r"页数[：:]\s*(\d+)", inform_txt)
        if pcm:
            result["page_count"] = pcm.group(1).strip()

    # 4. 发表时间
    for sel in (
        ".head-time",
        "#publishdate",
        "[class*='pubdate']",
        "[class*='publish-date']",
        ".date",
    ):
        tag = soup.select_one(sel)
        if tag:
            date_txt = _clean(tag.get_text(" ", strip=True))
            date_txt = re.sub(
                r"^(?:发表时间|出版日期|网络首发时间|公开日期)[：:]\s*", "", date_txt
            ).strip()
            if date_txt:
                result["date"] = date_txt
                break

    # 5. 摘要
    for sel in ("#ChDivSummary", ".abstract-text", "#abstract", ".abstract", "[class*='abstract']"):
        tag = soup.select_one(sel)
        if tag:
            abs_txt = _clean(tag.get_text(" ", strip=True))
            abs_txt = re.sub(r"^(?:摘要[：:]\s*|正\s+)", "", abs_txt).strip()
            if abs_txt:
                result["abstract"] = abs_txt
                break

    # 6. 关键词
    kw_tags = soup.select("p.keywords a, .keywords a, [class*='keyword'] a")
    if kw_tags:
        keywords: list[str] = []
        for k in kw_tags:
            kw = _clean(k.get_text(" ", strip=True)).rstrip(";；,，").strip()
            if kw and kw not in keywords:
                keywords.append(kw)
        result["keywords"] = keywords
    else:
        kw_box = soup.select_one("p.keywords, .keywords, [class*='keyword']")
        if kw_box:
            raw_kw = re.sub(r"^关键词[：:]\s*", "", _clean(kw_box.get_text(" ", strip=True)))
            result["keywords"] = [k.strip() for k in re.split(r"[;；,，]", raw_kw) if k.strip()]

    # 7. 基金资助
    for sel in ("p.funds", ".funds", "#fund", "[class*='fund']"):
        tag = soup.select_one(sel)
        if tag:
            fund_txt = _clean(tag.get_text(" ", strip=True))
            fund_txt = (
                re.sub(r"^(?:基金资助|基金项目|基金)[：:]\s*", "", fund_txt).rstrip("。;；").strip()
            )
            if fund_txt:
                result["fund"] = fund_txt
                break

    # 8. 遍历 `span.rowtit` 键值项（精准提取 DOI、分类号、导师、学科专业、学位、授予单位等）
    for label_txt, val, val_links in _extract_rowtit_pairs(soup):
        if not val:
            continue
        if not result["doi"] and "DOI" in label_txt.upper():
            result["doi"] = re.sub(r"^DOI[：:\s]*", "", val, flags=re.IGNORECASE).strip()
        elif not result["classification"] and "分类号" in label_txt:
            result["classification"] = val.rstrip(";； ").strip()
        elif not result["fund"] and "基金" in label_txt:
            result["fund"] = val.rstrip("。;； ").strip()
        elif not result["date"] and any(
            k in label_txt for k in ("发表时间", "出版日期", "公开日期")
        ):
            result["date"] = val.strip()
        elif not result["advisor"] and any(k in label_txt for k in ("导师", "指导教师")):
            if val_links:
                advs = [
                    _clean_author_name(a).rstrip(";；,，")
                    for a in val_links
                    if _clean_author_name(a).rstrip(";；,，")
                ]
                result["advisor"] = "; ".join(dict.fromkeys(advs))
            else:
                advs = [x.strip() for x in re.split(r"[;；,，]", val) if x.strip()]
                result["advisor"] = "; ".join(advs)
        elif not result["major"] and any(k in label_txt for k in ("学科专业", "专业名称", "专业")):
            result["major"] = val.rstrip(";； ").strip()
        elif not result["university"] and any(k in label_txt for k in ("授予单位", "培养单位")):
            result["university"] = _clean_org_name(val)
        elif not result["degree"] and label_txt.rstrip("：:") in ("学位", "学位级别"):
            result["degree"] = val.strip()
        elif not result["pages"] and "页码" in label_txt:
            result["pages"] = val.strip()
        elif not result["page_count"] and "页数" in label_txt:
            result["page_count"] = val.strip()

    # 无 `span.rowtit` 的纯文本行兜底
    for row in soup.select("li.top-space, div.row, p"):
        if row.select_one("span.rowtit"):
            continue
        full_txt = _clean(row.get_text(" ", strip=True))
        if not result["doi"] and full_txt.upper().startswith("DOI"):
            result["doi"] = re.sub(r"^DOI[：:\s]*", "", full_txt, flags=re.IGNORECASE).strip()
        elif not result["classification"] and full_txt.startswith("分类号"):
            result["classification"] = re.sub(r"^分类号[：:\s]*", "", full_txt).strip()

    # 9. DOI 与分类号显式选择器兜底
    if not result["doi"]:
        doi_tag = soup.select_one("a[href*='doi.org'], #doi, [class*='doi']")
        if doi_tag:
            doi_txt = _clean(doi_tag.get_text(" ", strip=True))
            doi_txt = re.sub(r"^DOI[：:\s]*", "", doi_txt, flags=re.IGNORECASE).strip()
            if (not doi_txt or doi_txt.upper() == "DOI") and doi_tag.get("href"):
                href = doi_tag.get("href", "")
                if "doi.org/" in href:
                    doi_txt = href.split("doi.org/", 1)[1].strip()
            if doi_txt.startswith("https://doi.org/"):
                doi_txt = doi_txt.removeprefix("https://doi.org/").strip()
            elif doi_txt.startswith("http://doi.org/"):
                doi_txt = doi_txt.removeprefix("http://doi.org/").strip()
            result["doi"] = doi_txt

    if result["doi"]:
        result["doi_url"] = f"https://link.cnki.net/doi/{result['doi']}"

    if not result["classification"]:
        clc_tag = soup.select_one(".clc-code, [class*='clc']")
        if clc_tag:
            clc_txt = _clean(clc_tag.get_text(" ", strip=True))
            result["classification"] = re.sub(r"^分类号[：:\s]*", "", clc_txt).strip()

    # 10. 博硕士学位论文专有字段与文献类型兜底补全
    doc_top_txt = (
        _clean(soup.select_one(".doc-top").get_text(" ", strip=True))
        if soup.select_one(".doc-top")
        else ""
    )
    header_hint = f"{top_tip_txt} {doc_top_txt}"

    is_thesis = (
        dbcode_upper in ("CDFD", "CMFD", "CDMD")
        or dbname_upper.startswith(("CDFD", "CMFD", "CDMD"))
        or bool(result["advisor"] or result["major"] or result["degree"])
        or "学位论文" in header_hint
    )

    if is_thesis:
        if not result["degree"]:
            if dbcode_upper == "CDFD" or dbname_upper.startswith("CDFD") or "博士" in header_hint:
                result["degree"] = "博士"
            elif dbcode_upper == "CMFD" or dbname_upper.startswith("CMFD") or "硕士" in header_hint:
                result["degree"] = "硕士"

        if not result["university"]:
            knavi_org = soup.select_one(".top-tip a[href*='/knavi/'], .top-tip a")
            if knavi_org:
                uni = _clean(knavi_org.get_text(" ", strip=True)).rstrip(".。 ").strip()
                if uni and not re.fullmatch(r"\d{4}.*", uni):
                    result["university"] = uni
            if not result["university"] and result["organizations"]:
                result["university"] = result["organizations"][0]

        if not result["source"] and result["university"]:
            result["source"] = result["university"]

    if not result["doc_type"]:
        if dbname_upper.startswith("CDFD") or result["degree"] == "博士":
            result["doc_type"] = "博士学位论文"
        elif dbname_upper.startswith("CMFD") or result["degree"] == "硕士":
            result["doc_type"] = "硕士学位论文"
        elif is_thesis:
            result["doc_type"] = "学位论文"
        elif "会议" in header_hint:
            result["doc_type"] = "会议论文"
        elif "报纸" in header_hint:
            result["doc_type"] = "报纸"
        elif "专利" in header_hint:
            result["doc_type"] = "专利"
        elif "标准" in header_hint:
            result["doc_type"] = "标准"
        elif result["volume"] or result["issue"] or result["source"]:
            result["doc_type"] = "期刊论文"

    return result


def parse_citation_api_response(data: dict) -> list[dict]:
    """解析 CNKI `citation-api/v1/literature/*` JSON 响应为规范化文献字典列表。"""
    if not isinstance(data, dict):
        return []

    inner = data.get("data", {})
    if isinstance(inner, dict):
        items = inner.get("data", [])
    elif isinstance(inner, list):
        items = inner
    else:
        items = []

    if not isinstance(items, list):
        return []

    results: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue

        meta: dict[str, Any] = {}
        for m in item.get("metadata", []) or []:
            if isinstance(m, dict) and m.get("name"):
                meta[str(m["name"])] = m.get("value", "")

        title = str(meta.get("TI") or meta.get("CTI") or "").strip()
        if not title and isinstance(item.get("source"), dict):
            title = str(item["source"].get("title", "")).strip()

        authors: list[str] = []
        for a in item.get("authors", []) or []:
            if isinstance(a, dict):
                name = str(a.get("name", "")).strip()
                if name:
                    authors.append(name)
        if not authors and meta.get("AU"):
            authors = [n.strip() for n in re.split(r"[;；]", str(meta["AU"])) if n.strip()]

        source_name = str(meta.get("LY") or meta.get("JN") or "").strip()
        if not source_name and isinstance(item.get("source"), dict):
            source_name = str(item["source"].get("title", "")).strip()

        url = ""
        for rel in item.get("relations", []) or []:
            if isinstance(rel, dict) and rel.get("scope") == "ZKABSTRACT":
                url = _normalize_cnki_url(str(rel.get("url", "")))
                break
        if not url:
            fn = str(meta.get("FN", "")).strip()
            product = str(meta.get("product", "")).strip()
            if fn:
                url = f"https://kns.cnki.net/kcms2/article/abstract?filename={fn}&product={product}"

        flag = str(meta.get("FLAG", "")).strip()
        ref_type = str(meta.get("TB", "")).strip()
        resource = str(meta.get("resource", "")).strip()

        download_count = str(meta.get("DFR", ""))
        citation_count = str(meta.get("CF", ""))
        for m in item.get("metrics", []) or []:
            if not isinstance(m, dict):
                continue
            if m.get("name") == "DTC" and m.get("value") is not None:
                download_count = str(m["value"])
            elif m.get("name") == "CTC" and m.get("value") is not None:
                citation_count = str(m["value"])

        results.append(
            {
                "title": title,
                "url": url,
                "authors": authors,
                "source": source_name,
                "year": str(meta.get("YE", "")),
                "date": str(meta.get("PD", "")),
                "type": flag or resource or ref_type,
                "download_count": download_count,
                "citation_count": citation_count,
            }
        )

    return results


def parse_group_html(html: str) -> list[dict]:
    """解析 CNKI 检索侧边栏 `group/result` HTML 响应为分组统计列表。"""
    if not html or not html.strip():
        return []

    soup = BeautifulSoup(html, "lxml")
    groups: list[dict] = []

    for dl in soup.select("dl"):
        dt = dl.select_one("dt.tit") or dl.select_one("dt")
        if not dt:
            continue
        group_name = _clean(dt.get_text(strip=True))
        if not group_name or len(group_name) > 20:
            continue

        items: list[dict] = []
        for li in dl.select("dd li"):
            txt = _clean(li.get_text(strip=True))
            if not txt or len(txt) < 2 or len(txt) > 120:
                continue
            count_match = re.search(r"\(([\d.,]+[万千]?)\)", txt)
            count = count_match.group(1) if count_match else ""
            clean_name = re.sub(r"\([\d.,]+[万千]?\)", "", txt).strip()
            bar = ""
            bar_el = li.select_one('[style*="width"]')
            if bar_el:
                wm = re.search(r"width:\s*([\d.]+)%", bar_el.get("style", ""))
                if wm:
                    bar = wm.group(1) + "%"
            if clean_name:
                items.append({"name": clean_name, "count": count, "bar": bar})

        if items:
            groups.append({"name": group_name, "items": items})

    return groups


def parse_similar_articles(data: dict) -> list[dict]:
    """解析 CNKI `recommend/similar/articles` 接口返回的相似文献列表。"""
    if not isinstance(data, dict):
        return []
    items = data.get("data", [])
    if not isinstance(items, list):
        return []

    results: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        meta = {
            str(m.get("name", "")): m.get("value", "")
            for m in (item.get("metadata") or [])
            if isinstance(m, dict)
        }
        title = str(meta.get("TI") or meta.get("CTI") or "").strip()
        authors_str = str(meta.get("AU") or meta.get("CAU") or "")
        authors = [a.strip() for a in re.split(r"[;；]", authors_str) if a.strip()]
        source = str(meta.get("LY") or meta.get("JN") or "").strip()
        fn = str(meta.get("FN", "")).strip()
        product = str(meta.get("product", "")).strip()
        url = ""
        for rel in item.get("relations") or []:
            if isinstance(rel, dict) and rel.get("scope") == "ZKABSTRACT":
                url = _normalize_cnki_url(str(rel.get("url", "")))
                break
        if not url and fn:
            url = f"https://kns.cnki.net/kcms2/article/abstract?filename={fn}&product={product}"
        results.append(
            {
                "title": title,
                "url": url,
                "authors": authors,
                "source": source,
                "year": str(meta.get("YE", "")),
                "download_count": str(meta.get("DFR", "") or meta.get("DTC", "")),
                "citation_count": str(meta.get("CF", "") or meta.get("CTC", "")),
            }
        )
    return results


def parse_domains(data: dict) -> list[dict]:
    """解析 CNKI `starter/domains` 接口返回的关键词权重列表。"""
    if not isinstance(data, dict):
        return []
    items = data.get("data", [])
    if not isinstance(items, list):
        return []

    results: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        keyword = str(item.get("item", "")).strip()
        if not keyword:
            continue
        weight = ""
        for m in item.get("metrics") or []:
            if isinstance(m, dict) and m.get("name") == "PUC":
                weight = str(m.get("value", ""))
                break
        url = ""
        for rel in item.get("relations") or []:
            if isinstance(rel, dict) and rel.get("url"):
                url = _normalize_cnki_url(str(rel["url"]))
                break
        results.append({"keyword": keyword, "weight": weight, "url": url})
    return results


def _normalize_export_lines(raw_text: str) -> str:
    """将知网导出接口中的 `<br>` 换行与 HTML 实体还原为纯文本换行。"""
    if not raw_text:
        return ""
    txt = re.sub(r"<br\s*/?>", "\n", raw_text, flags=re.IGNORECASE)
    txt = html_lib.unescape(txt).replace("\r\n", "\n").replace("\r", "\n")
    return txt


def parse_endnote_refer(text: str) -> list[dict]:
    """解析知网 EndNote Refer 导出文本块为结构化文献字典列表。

    支持字段：`%0` 文献类型、`%A` 作者、`%+` 机构、`%T` 标题、`%J` 刊名/学校、
    `%Y` 导师、`%9` 学位、`%D` 年份、`%V` 卷、`%N` 期、`%P` 页码、
    `%K` 关键词、`%X` 完整摘要、`%@` ISSN、`%R` DOI。
    """
    normalized = _normalize_export_lines(text).strip()
    if not normalized:
        return []

    if re.search(r"(?m)^%0\s", normalized):
        blocks = [b.strip() for b in re.split(r"(?m)(?=^%0\s)", normalized) if b.strip()]
    elif re.search(r"(?m)^%[A-Za-z0-9+@]\s", normalized):
        blocks = [normalized]
    else:
        return []

    records: list[dict] = []
    tag_re = re.compile(r"^%([0-9A-Za-z+@])\s*(.*)$")

    for block in blocks:
        fields: dict[str, list[str]] = {}
        current_tag: str | None = None

        for raw_line in block.split("\n"):
            line = raw_line.strip()
            if not line:
                continue
            m = tag_re.match(line)
            if m:
                current_tag = m.group(1)
                val = m.group(2).strip()
                fields.setdefault(current_tag, []).append(val)
            elif current_tag in ("X", "T", "+") and fields.get(current_tag):
                fields[current_tag][-1] = f"{fields[current_tag][-1]} {line}".strip()

        if not fields:
            continue

        def _first(tag_key: str, _fields: dict[str, list[str]] = fields) -> str:
            vals = [v for v in _fields.get(tag_key, []) if v]
            return vals[0].strip() if vals else ""

        authors: list[str] = []
        for raw_au in fields.get("A", []):
            for part in re.split(r"[;；]", raw_au):
                clean_au = re.sub(r"[\d,，*]+$", "", part.strip()).strip()
                if clean_au and clean_au not in authors:
                    authors.append(clean_au)

        orgs: list[str] = []
        for raw_org in fields.get("+", []):
            for part in re.split(r"[;；]", raw_org):
                clean_o = _clean_org_name(part)
                if clean_o and clean_o not in orgs:
                    orgs.append(clean_o)

        inst_val = _clean_org_name(_first("I"))
        if not orgs and inst_val:
            orgs.append(inst_val)

        keywords: list[str] = []
        for raw_kw in fields.get("K", []):
            parts = (
                re.split(r"[;；,，]+", raw_kw)
                if re.search(r"[;；,，]", raw_kw)
                else re.split(r"\s{2,}|\s+", raw_kw)
            )
            for kw in parts:
                k_clean = kw.strip().rstrip(";；,，")
                if k_clean and k_clean not in keywords:
                    keywords.append(k_clean)

        advisors: list[str] = []
        for raw_adv in fields.get("Y", []):
            for part in re.split(r"[;；,，]", raw_adv):
                adv_clean = re.sub(r"[\d,，*]+$", "", part.strip()).strip()
                if adv_clean and adv_clean not in advisors:
                    advisors.append(adv_clean)

        issn_val = re.sub(r"^ISSN[：:\s]*", "", _first("@"), flags=re.IGNORECASE).strip()
        doi_val = re.sub(r"^DOI[：:\s]*", "", _first("R"), flags=re.IGNORECASE).strip()
        abs_val = _clean(" ".join(v for v in fields.get("X", []) if v))
        abs_val = re.sub(r"^(?:<正>|＜正＞)\s*", "", abs_val).strip()

        rec_dict: dict[str, Any] = {
            "doc_type": _first("0"),
            "title": _first("T"),
            "authors": authors,
            "organization": "; ".join(orgs),
            "organizations": orgs,
            "source": _first("J") or inst_val or _first("B"),
            "advisor": "; ".join(advisors),
            "degree": _first("9"),
            "year": _first("D"),
            "volume": _first("V"),
            "issue": _first("N"),
            "pages": _first("P"),
            "keywords": keywords,
            "abstract": abs_val,
            "issn": issn_val,
            "doi": doi_val,
        }
        if inst_val:
            rec_dict["university"] = inst_val
        records.append(rec_dict)

    return records


def _parse_elearning_entries(raw_values: list[str]) -> list[dict]:
    """解析 `elearning` 格式导出块，用于为 EndNote 记录补充可能缺失的摘要/机构/总页数字段。"""
    entries: list[dict] = []
    for raw in raw_values:
        norm = _normalize_export_lines(raw)
        norm = re.sub(r"(?:<正>|＜正＞)\s*", "", norm)
        norm = re.sub(r"<[^>]+>", "", norm).strip()
        if not norm:
            continue
        if re.search(r"(?m)^SrcDatabase-", norm):
            blocks = [b.strip() for b in re.split(r"(?m)(?=^SrcDatabase-)", norm) if b.strip()]
        elif "Title-题名" in norm:
            blocks = [b.strip() for b in re.split(r"(?m)(?=^Title-题名[：:])", norm) if b.strip()]
        else:
            blocks = [norm]
        for blk in blocks:

            def _get_el(label: str, _blk: str = blk) -> str:
                m = re.search(
                    rf"{re.escape(label)}[：:]\s*(.+?)(?=\n[A-Za-z]+-|$)", _blk, flags=re.DOTALL
                )
                return _clean(m.group(1)) if m else ""

            raw_org_str = _get_el("Organ-机构") or _get_el("Organ-大学")
            uni_str = _clean_org_name(_get_el("Organ-大学"))
            orgs = [
                _clean_org_name(o) for o in re.split(r"[;；]", raw_org_str) if _clean_org_name(o)
            ]
            kws = [
                k.strip() for k in re.split(r"[;；,，]+", _get_el("Keyword-关键词")) if k.strip()
            ]
            entry_dict: dict[str, Any] = {
                "title": _get_el("Title-题名"),
                "abstract": _get_el("Summary-摘要"),
                "keywords": kws,
                "organizations": orgs,
                "organization": "; ".join(orgs),
                "volume": _get_el("Roll-卷"),
                "issue": _get_el("Period-期"),
                "pages": _get_el("Page-页码"),
                "page_count": _get_el("PageCount-页数"),
            }
            if uni_str:
                entry_dict["university"] = uni_str
            entries.append(entry_dict)
    return entries


def parse_get_export_response(raw_json_or_dict: str | dict) -> dict:
    """解析知网 `dm8/API/GetExport` 响应，返回 `{"gbt7714": [...], "endnote": [...], "records": [...]}`。"""
    empty: dict[str, list[Any]] = {"gbt7714": [], "endnote": [], "records": []}
    if not raw_json_or_dict:
        return empty

    if isinstance(raw_json_or_dict, str):
        try:
            payload = json.loads(raw_json_or_dict)
        except Exception:
            return empty
    elif isinstance(raw_json_or_dict, dict):
        payload = raw_json_or_dict
    else:
        return empty

    if not isinstance(payload, dict):
        return empty

    code = payload.get("code")
    if code is not None and str(code) != "1":
        return empty

    data_items = payload.get("data", [])
    if not isinstance(data_items, list):
        return empty

    gbt7714: list[str] = []
    endnote_blocks: list[str] = []
    records: list[dict] = []
    elearning_raw: list[str] = []

    for entry in data_items:
        if not isinstance(entry, dict):
            continue
        mode_name = str(entry.get("mode") or entry.get("key") or "").strip().upper()
        key_upper = str(entry.get("key") or "").strip().upper()
        raw_val = entry.get("value", [])
        if isinstance(raw_val, str):
            val_list = [raw_val]
        elif isinstance(raw_val, list):
            val_list = [str(v) for v in raw_val if v is not None]
        else:
            val_list = []

        if (
            mode_name in ("GBTREFER", "GB/T 7714", "GBT7714")
            or "GB/T 7714" in key_upper
            or "GBTREFER" in key_upper
        ):
            if len(val_list) == 1:
                cleaned = re.sub(r"<[^>]+>", "", _normalize_export_lines(val_list[0])).strip()
                if cleaned:
                    # 兼容单条字符串内拼接多条 [1]...[2]... 与单篇纯文本两种形态
                    parts = (
                        re.split(r"\n+(?=\[\d+\])", cleaned)
                        if re.search(r"\n+\[\d+\]", cleaned)
                        else [cleaned]
                    )
                    for part in parts:
                        p_clean = _clean(part)
                        if p_clean:
                            gbt7714.append(p_clean)
            else:
                for v in val_list:
                    cleaned = _clean(re.sub(r"<[^>]+>", "", _normalize_export_lines(v)))
                    if cleaned:
                        gbt7714.append(cleaned)

        elif mode_name == "ENDNOTE" or key_upper == "ENDNOTE":
            for v in val_list:
                norm = _normalize_export_lines(v).strip()
                if not norm:
                    continue
                split_blocks = (
                    [b.strip() for b in re.split(r"(?m)(?=^%0\s)", norm) if b.strip()]
                    if re.search(r"(?m)^%0\s", norm)
                    else [norm]
                )
                for blk in split_blocks:
                    endnote_blocks.append(blk)
                    records.extend(parse_endnote_refer(blk))

        elif (
            mode_name == "ELEARNING"
            or "E-STUDY" in key_upper
            or "知网研学" in key_upper
            or "ELEARNING" in key_upper
        ):
            elearning_raw.extend(val_list)

    # 若同时返回了 ELEARNING，补齐 EndNote 可能缺失的摘要/关键词/机构/总页数（或当 EndNote 为空时兜底构建 records）
    if elearning_raw:
        el_entries = _parse_elearning_entries(elearning_raw)
        if not records and el_entries:
            records = el_entries
        elif len(el_entries) == len(records):
            for rec, el in zip(records, el_entries, strict=True):
                for key in (
                    "abstract",
                    "keywords",
                    "organizations",
                    "organization",
                    "volume",
                    "issue",
                    "pages",
                    "page_count",
                    "university",
                ):
                    if not rec.get(key) and el.get(key):
                        rec[key] = el[key]

    if len(gbt7714) == len(records):
        for rec, gbt in zip(records, gbt7714, strict=True):
            rec["gbt7714"] = gbt

    return {
        "gbt7714": gbt7714,
        "endnote": endnote_blocks,
        "records": records,
    }
