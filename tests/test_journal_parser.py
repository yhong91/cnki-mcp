"""Comprehensive unit tests for CNKI journal search, detail, and issue TOC module."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

import cnki_mcp.journal as journal_mod
from cnki_mcp.browser import CaptchaRequiredError
from cnki_mcp.journal import (
    _find_matching_issue,
    _match_issue,
    build_journal_permanent_url,
    build_journal_rss_url,
    build_opml_xml,
    export_journals_opml,
    get_journal_detail,
    get_journal_toc,
    normalize_issue,
    parse_journal_detail_html,
    parse_journal_search_html,
    parse_journal_toc_html,
    search_journals,
)

# ── HTML Fixtures ───────────────────────────────────────────────────────────

SEARCH_EDUCATION_HTML = """
<html>
<body>
  <div class="search-summary">共 3 条结果</div>
  <ul class="list_tup">
    <li>
      <a href="/knavi/detail?p=open_edu_token&baseid=KFJY" target="_blank">
        <img src="/cover/kfjy.jpg" />
      </a>
      <div class="detials">
        <h1><a href="/knavi/detail?p=open_edu_token&baseid=KFJY">开放<font color="red">教育研究</font></a></h1>
        <p>主办单位：上海开放大学</p>
        <p>ISSN：1007-2179</p>
        <p>CN：31-1724/G4</p>
        <p>复合影响因子：7.912</p>
        <p>综合影响因子：5.318</p>
        <p>被引次数：45,678</p>
        <p>下载次数：1,234,567</p>
      </div>
    </li>
    <li>
      <a href="/knavi/detail?p=comp_edu_token&baseid=BJJY" target="_blank">
        <div class="detials">
          <h1>比较<font color="red">教育研究</font></h1>
          <p>主办单位：北京师范大学  ISSN：1003-7667  CN：11-2878/G4</p>
          <p>(2025版)复合影响因子：3.850  (2025版)综合影响因子：2.410</p>
        </div>
      </a>
    </li>
    <li>
      <a href="/knavi/detail?p=exact_edu_token&baseid=JYYJ" target="_blank">
        <img src="/cover/jyyj.jpg" />
        <div class="detials">
          <h1><font color="red">教育</font><em>研究</em></h1>
          <p>主办单位：中国教育科学研究院</p>
          <p>ISSN：1002-5731</p>
          <p>CN：11-1281/G4</p>
          <p>复合影响因子：9.654</p>
          <p>综合影响因子：6.789</p>
          <p>被引次数：189,230</p>
          <p>下载次数：5,678,900</p>
        </div>
      </a>
      <a href="/knavi/detail?p=exact_edu_token&baseid=JYYJ">查看详情</a>
    </li>
  </ul>
</body>
</html>
"""

SEARCH_HIGHER_EDU_HTML = """
<html>
<body>
  <div class="list-item">
    <a href="https://navi.cnki.net/knavi/detail?p=mil_he&baseid=JSGJ">军事高等教育研究</a>
    <p>主办单位：国防科技大学  ISSN：2095-3747  CN：43-1518/E</p>
  </div>
  <div class="list-item">
    <a href="/knavi/journals/GDJY/detail?uniplatform=NZKPT">高等教育研究</a>
    <p>主办单位：华中科技大学  ISSN：1000-4203  CN：42-1024/G4</p>
    <p>复合影响因子：6.512  综合影响因子：4.320  被引次数：98,100  下载次数：2,450,000</p>
  </div>
</body>
</html>
"""

SEARCH_ANCIENT_CHINESE_HTML = """
<html>
<body>
  <div class="list-item">
    <a href="/knavi/detail?p=zywx_tok&baseid=ZYWX">中原文学</a>
    <p>主办单位：郑州市文联  ISSN：1008-1234  CN：41-1050/I</p>
  </div>
  <div class="list-item">
    <a href="/knavi/detail?p=ghyj_tok&baseid=GHYJ">古汉语研究</a>
    <p>主办单位：湖南师范大学  ISSN：1001-5442  CN：43-1145/H</p>
    <p>复合影响因子：1.685  综合影响因子：1.102  被引次数：18,900  下载次数：540,000</p>
  </div>
</body>
</html>
"""

JOURNAL_DETAIL_HTML = """
<html>
<body>
  <div class="infobox">
    <h3 class="titbox titbox1">
      教育研究
      <p>Educational Sciences Research in Beijing</p>
    </h3>
    <p class="journalType">
      <span>北大核心</span>
      <span>CSSCI</span>
      <span>AMI</span>
      <span>WJCI</span>
      <span>卓越期刊</span>
    </p>
    <h4 class="tit">该刊被以下数据库收录：<a href="javascript:void(0)">更多介绍</a></h4>
    <ul id="databaseList">
      <li>北大核心期刊(2023年版)</li>
      <li>中文社会科学引文索引(2023-2024)来源期刊</li>
      <li>中国人文社会科学期刊AMI综合评价报告：权威期刊</li>
      <li>世界期刊影响力指数(WJCI)报告(2024科技版/社科版)</li>
    </ul>
    <h4>基本信息</h4>
    <ul id="JournalBaseInfo">
      <li><label>主办单位：</label><span>中国教育科学研究院</span></li>
      <li><label>出版周期：</label><span>月刊</span></li>
      <li><label>ISSN：</label><span>1002-5731</span></li>
      <li><label>CN：</label><span>11-1281/G4</span></li>
    </ul>
    <h4>出版信息</h4>
    <ul>
      <li><label>专辑名称：</label><span>社会科学II</span></li>
      <li><label>出版文献量：</label><span>8945 篇</span></li>
    </ul>
    <h4>评价信息</h4>
    <ul>
      <li><label>(2025版)复合影响因子：</label><span>9.654</span></li>
      <li><label>(2025版)综合影响因子：</label><span>6.789</span></li>
    </ul>
  </div>

  <div id="yearissue0" class="yearissuepage">
    <dl class="s-dataList">
      <dt><em>2025</em></dt>
      <dd>
        <a id="yq202502" href="javascript:void(0)">No.02</a>
        <a id="yq202501" href="javascript:void(0)">No.01</a>
        <a id="yq2025S1" href="javascript:void(0)">S1</a>
      </dd>
    </dl>
    <dl class="s-dataList">
      <dt>2024年</dt>
      <dd>
        <a id="yq202412" href="javascript:void(0)">No.12</a>
        <a id="yq202401" href="javascript:void(0)">No.01</a>
      </dd>
    </dl>
  </div>
  <div id="yearissue1" class="yearissuepage" style="display:none;">
    <dl class="s-dataList">
      <dt>1999</dt>
      <dd>
        <a id="yq199906" href="javascript:void(0)">No.06</a>
        <a id="yq199901" href="javascript:void(0)">No.01</a>
      </dd>
    </dl>
  </div>

  <div class="catalog-header">
    <span class="date-list">2025年02期</span>
    <a class="btn-preview" href="//bar.cnki.net/bar/download/order?id=JYYJ202502">原版目录浏览</a>
    <a class="btn-preview btn-back" href="javascript:void(0)">返回</a>
  </div>
  <div id="CataLogContent">
    <dl>
      <dt>教育基本理论</dt>
      <dd class="row">
        <b name="encrypt" id="JYYJ202502001"></b>
        <span class="name">
          <a href="/kcms2/article/abstract?v=aaa111&filename=JYYJ202502001">
            A CASE Study on SCIENCE Weight and Educational Reform
          </a>
        </span>
        <span class="author">张三;李四;</span>
        <span class="company">4-16</span>
      </dd>
      <dd class="row">
        <b name="encrypt" id="JYYJ202502002"></b>
        <span class="name">
          <a href="https://kns.cnki.net/kcms2/article/abstract?v=bbb222">数字时代的课程哲学重建</a>
        </span>
        <span class="author">王五</span>
        <span class="company">17-29</span>
      </dd>
    </dl>
    <dl>
      <dt>高等教育与教学</dt>
      <dd class="row">
        <b name="encrypt" id="JYYJ202502003"></b>
        <span class="name">
          <a href="//kns.cnki.net/kcms2/article/abstract?v=ccc333">拔尖创新人才培养机制研究</a>
        </span>
        <span class="author">赵六;孙七；</span>
        <span class="company">30-42+58</span>
      </dd>
    </dl>
  </div>
</body>
</html>
"""

JOURNAL_TOC_ISSUE_01_HTML = """
<html>
<body>
  <h3 class="titbox titbox1">教育研究</h3>
  <div id="yearissue0" class="yearissuepage">
    <dl class="s-dataList">
      <dt>2025</dt>
      <dd>
        <a href="javascript:void(0)">No.02</a>
        <a href="javascript:void(0)">No.01</a>
        <a href="javascript:void(0)">S1</a>
      </dd>
    </dl>
  </div>
  <span class="date-list">2025年01期</span>
  <a class="btn-preview" href="https://bar.cnki.net/bar/download/order?id=JYYJ202501">原版目录浏览</a>
  <dl id="CataLogContent">
    <dt class="tit">特稿</dt>
    <dd class="row">
      <b name="encrypt" id="JYYJ202501001"></b>
      <span class="name"><a href="/kcms2/article/abstract?v=p101">教育强国建设的体系逻辑</a></span>
      <span class="author">陈一;</span>
      <span class="company">1-12</span>
    </dd>
    <dt class="tit">教师教育</dt>
    <dd class="row">
      <b name="encrypt" id="JYYJ202501002"></b>
      <span class="name"><a href="/kcms2/article/abstract?v=p102">人工智能赋能教师专业发展</a></span>
      <span class="author">林二;周三</span>
      <span class="company">13-25</span>
    </dd>
  </dl>
</body>
</html>
"""

JOURNAL_TOC_ONLINE_FIRST_HTML = """
<html>
<body>
  <h3 class="titbox">古汉语研究</h3>
  <span class="date-list">网络首发</span>
  <a class="btn-preview" style="display:none" href="https://bar.cnki.net/bar/download/order?id=hidden">原版目录浏览</a>
  <a class="btn-preview btn-back" href="/knavi">返回</a>
  <div id="CataLogContent">
    <dd class="row">
      <b name="encrypt" id="GHYJ2026001"></b>
      <span class="name"><a href="/kcms2/article/abstract?v=of1">甲骨文字形演变与考释新证</a></span>
      <span class="author">郑八;</span>
      <span class="company">1-9</span>
    </dd>
  </div>
</body>
</html>
"""


# ── 1. Issue Normalization & Matching Tests ─────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", "No.01"),
        ("01", "No.01"),
        ("1期", "No.01"),
        ("01期", "No.01"),
        ("第1期", "No.01"),
        ("第 01 期", "No.01"),
        ("No.1", "No.01"),
        ("No.01", "No.01"),
        ("no.1", "No.01"),
        ("NO. 01", "No.01"),
        ("12", "No.12"),
        ("12期", "No.12"),
        ("第12期", "No.12"),
        ("No.12", "No.12"),
        ("2025年01期", "No.01"),
        ("2025年第12期", "No.12"),
        ("S1", "S1"),
        ("s1", "S1"),
        ("S01", "S1"),
        ("No.S1", "S1"),
        ("第S1期", "S1"),
        ("S1期", "S1"),
        ("增刊1", "S1"),
        ("增刊01期", "S1"),
        ("Z1", "Z1"),
        ("z01", "Z1"),
        ("No.Z1", "Z1"),
        ("Z1期", "Z1"),
        ("1-2", "No.01-02"),
        ("第01-02期", "No.01-02"),
        ("", ""),
    ],
)
def test_normalize_issue(raw: str, expected: str) -> None:
    assert normalize_issue(raw) == expected


def test_issue_matching_prevents_missed_and_false_matches() -> None:
    page_issues = ["No.12", "No.10", "No.01", "No.S1", "Z1"]
    assert _find_matching_issue("1", page_issues) == "No.01"
    assert _find_matching_issue("第1期", page_issues) == "No.01"
    assert _find_matching_issue("S1", page_issues) == "No.S1"
    assert _find_matching_issue("s01", page_issues) == "No.S1"
    assert _find_matching_issue("增刊1", page_issues) == "No.S1"
    assert _find_matching_issue("No.Z1", page_issues) == "Z1"
    assert _find_matching_issue("z01", page_issues) == "Z1"

    # Must NEVER confuse issue 1 with issue 10, 12, or S1
    assert not _match_issue("1", "No.10")
    assert not _match_issue("1", "No.12")
    assert not _match_issue("1", "S1")
    assert _find_matching_issue("3", page_issues) is None


# ── 2. Journal Search HTML Parser & Anti-Cross-Journal Tests ────────────────


def test_parse_journal_search_exact_match_sorted_first_for_target_journals() -> None:
    # 1. 《教育研究》 must rank ahead of 《开放教育研究》 and 《比较教育研究》
    edu_results = parse_journal_search_html(SEARCH_EDUCATION_HTML, query="教育研究")
    assert len(edu_results) == 3
    assert edu_results[0]["name"] == "教育研究"
    assert edu_results[0]["exact_match"] is True
    assert edu_results[0]["baseid"] == "JYYJ"
    assert (
        edu_results[0]["url"] == "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    )
    assert edu_results[0]["issn"] == "1002-5731"
    assert edu_results[0]["cn"] == "11-1281/G4"
    assert edu_results[0]["sponsor"] == "中国教育科学研究院"
    assert edu_results[0]["cif"] == "9.654"
    assert edu_results[0]["aif"] == "6.789"
    assert edu_results[0]["citations"] == "189,230"
    assert edu_results[0]["downloads"] == "5,678,900"

    assert [r["name"] for r in edu_results[1:]] == ["开放教育研究", "比较教育研究"]
    assert all(r["exact_match"] is False for r in edu_results[1:])

    # Book guillemets 《教育研究》 also match cleanly
    guillemet_results = parse_journal_search_html(SEARCH_EDUCATION_HTML, query="《教育研究》")
    assert guillemet_results[0]["name"] == "教育研究"
    assert guillemet_results[0]["exact_match"] is True

    # 2. 《高等教育研究》 must rank ahead of 《军事高等教育研究》 and extract path-style baseid
    he_results = parse_journal_search_html(SEARCH_HIGHER_EDU_HTML, query="高等教育研究")
    assert len(he_results) == 2
    assert he_results[0]["name"] == "高等教育研究"
    assert he_results[0]["exact_match"] is True
    assert he_results[0]["baseid"] == "GDJY"
    assert (
        he_results[0]["url"] == "https://navi.cnki.net/knavi/journals/GDJY/detail?uniplatform=NZKPT"
    )
    assert he_results[1]["name"] == "军事高等教育研究"
    assert he_results[1]["exact_match"] is False

    # 3. 《古汉语研究》 must rank ahead of 《中原文学》
    ac_results = parse_journal_search_html(SEARCH_ANCIENT_CHINESE_HTML, query="古汉语研究")
    assert len(ac_results) == 2
    assert ac_results[0]["name"] == "古汉语研究"
    assert ac_results[0]["exact_match"] is True
    assert ac_results[0]["issn"] == "1001-5442"
    assert ac_results[1]["name"] == "中原文学"
    assert ac_results[1]["exact_match"] is False


def test_parse_journal_search_issn_and_empty_inputs() -> None:
    issn_results = parse_journal_search_html(SEARCH_HIGHER_EDU_HTML, query="1000-4203")
    assert issn_results[0]["name"] == "高等教育研究"
    assert issn_results[0]["exact_match"] is True
    assert parse_journal_search_html("") == []


# ── 3. Journal Detail HTML Parser Tests ─────────────────────────────────────


def test_parse_journal_detail_html_extracts_metadata_indexing_and_folded_years() -> None:
    detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    info = parse_journal_detail_html(JOURNAL_DETAIL_HTML, url=detail_url)

    assert info["name_cn"] == "教育研究"
    assert info["name_en"] == "Educational Sciences Research in Beijing"
    assert info["url"] == detail_url
    assert info["baseid"] == "JYYJ"
    assert info["issn"] == "1002-5731"
    assert info["cn"] == "11-1281/G4"
    assert info["sponsor"] == "中国教育科学研究院"
    assert info["frequency"] == "月刊"
    assert info["collection"] == "社会科学II"
    assert info["paper_count"] == "8945 篇"
    assert info["cif"] == "9.654"
    assert info["aif"] == "6.789"

    assert set(info["indexed_in"]) == {"北大核心", "CSSCI", "AMI", "WJCI", "卓越期刊"}
    # Ensure words like "Sciences", "Beijing", "CASE", "SCIENCE" did NOT falsely add SCI/EI/CAS
    assert "SCI" not in info["indexed_in"]
    assert "EI" not in info["indexed_in"]
    assert "CAS" not in info["indexed_in"]

    assert len(info["detailed_indexing"]) == 4
    assert "北大核心期刊(2023年版)" in info["detailed_indexing"]
    assert "更多介绍" not in info["detailed_indexing"]

    # Extracts both #yearissue0 and hidden #yearissue1 groups
    assert info["available_years"] == [
        {"year": "2025", "issues": ["No.02", "No.01", "S1"]},
        {"year": "2024", "issues": ["No.12", "No.01"]},
        {"year": "1999", "issues": ["No.06", "No.01"]},
    ]

    # Chinese-only title followed directly by ASCII badge CSSCI must leave name_en empty
    cn_only_html = """
    <html><body>
      <h3 class="titbox titbox1">古汉语研究</h3>
      <p class="journalType"><span>北大核心</span><span>CSSCI</span></p>
      <ul><li>ISSN：1001-5442</li><li>CN：43-1145/H</li></ul>
    </body></html>
    """
    cn_only = parse_journal_detail_html(
        cn_only_html, url="https://navi.cnki.net/knavi/detail?baseid=GHYJ"
    )
    assert cn_only["name_cn"] == "古汉语研究"
    assert cn_only["name_en"] == ""
    assert cn_only["indexed_in"] == ["北大核心", "CSSCI"]


# ── 4. Journal TOC HTML Parser Tests ────────────────────────────────────────


def test_parse_journal_toc_html_sections_links_and_toc_pdf_button() -> None:
    detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    toc = parse_journal_toc_html(JOURNAL_DETAIL_HTML, url=detail_url)

    assert toc["journal_name"] == "教育研究"
    assert toc["issue_label"] == "2025年02期"
    assert toc["toc_pdf_url"] == "https://bar.cnki.net/bar/download/order?id=JYYJ202502"
    assert toc["paper_count"] == 3

    p1, p2, p3 = toc["papers"]
    assert p1["no"] == 1
    assert p1["title"] == "A CASE Study on SCIENCE Weight and Educational Reform"
    assert (
        p1["url"] == "https://kns.cnki.net/kcms2/article/abstract?v=aaa111&filename=JYYJ202502001"
    )
    assert p1["authors"] == "张三;李四"
    assert p1["pages"] == "4-16"
    assert p1["section"] == "教育基本理论"
    assert p1["paper_id"] == "JYYJ202502001"

    assert p2["no"] == 2
    assert p2["section"] == "教育基本理论"
    assert p2["authors"] == "王五"

    assert p3["no"] == 3
    assert p3["section"] == "高等教育与教学"
    assert p3["authors"] == "赵六;孙七"
    assert p3["pages"] == "30-42+58"
    assert p3["url"] == "https://kns.cnki.net/kcms2/article/abstract?v=ccc333"
    assert p3["paper_id"] == "JYYJ202502003"


def test_parse_journal_toc_single_dl_and_online_first_hidden_preview() -> None:
    # Single <dl id="CataLogContent"> layout
    toc_single_dl = parse_journal_toc_html(
        JOURNAL_TOC_ISSUE_01_HTML,
        url="https://navi.cnki.net/knavi/detail?baseid=JYYJ",
    )
    assert toc_single_dl["issue_label"] == "2025年01期"
    assert toc_single_dl["paper_count"] == 2
    assert toc_single_dl["papers"][0]["section"] == "特稿"
    assert toc_single_dl["papers"][1]["section"] == "教师教育"

    # Online-first layout with hidden btn-preview and .btn-back
    toc_of = parse_journal_toc_html(
        JOURNAL_TOC_ONLINE_FIRST_HTML,
        url="https://navi.cnki.net/knavi/detail?baseid=GHYJ",
    )
    assert toc_of["journal_name"] == "古汉语研究"
    assert toc_of["issue_label"] == "网络首发"
    assert toc_of["toc_pdf_url"] is None
    assert toc_of["paper_count"] == 1
    assert toc_of["papers"][0]["section"] == ""
    assert toc_of["papers"][0]["paper_id"] == "GHYJ2026001"


# ── 5. Async Browser Integration Flow Tests (Mocked CNKIBrowser) ────────────


class _FakeLocator:
    def __init__(self, count_val: int = 1, on_click: Any = None) -> None:
        self._count = count_val
        self._on_click = on_click
        self.filled_value: str | None = None

    @property
    def first(self) -> _FakeLocator:
        return self

    async def count(self) -> int:
        return self._count

    async def fill(self, value: str) -> None:
        self.filled_value = value

    async def click(self) -> None:
        if self._on_click:
            self._on_click()


class _FakeDownload:
    def __init__(self, suggested_filename: str = "教育研究_202501_原版目录.pdf") -> None:
        self.suggested_filename = suggested_filename

    async def save_as(self, path: str) -> None:
        Path(path).write_bytes(b"%PDF-1.4 fake toc pdf content")


class _FakeDownloadContext:
    async def __aenter__(self) -> SimpleNamespace:
        async def _val() -> _FakeDownload:
            return _FakeDownload()

        return SimpleNamespace(value=_val())

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None


class _FakePage:
    """Simulated Playwright Page supporting CNKI search, detail, TOC switching, and PDF download."""

    def __init__(
        self,
        html_map: dict[str, str],
        issue_html_map: dict[tuple[str, str], str | list[str]] | None = None,
        journal_tab_html: str | None = None,
    ) -> None:
        self._html_map = html_map
        self._issue_html_map = issue_html_map or {}
        self._journal_tab_html = journal_tab_html
        self.url: str = ""
        self._current_html: str = ""
        self.clicked_issues: list[tuple[str, str]] = []
        self.evaluate_scripts: list[str] = []
        self.wait_function_calls: list[tuple[str, Any, int]] = []
        self.timeouts: list[int] = []
        self.context = SimpleNamespace(new_page=self._new_reader_page)

    async def _new_reader_page(self) -> _FakePage:
        return _FakePage(self._html_map)

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(count_val=1)

    def expect_download(self, timeout: int = 60_000) -> _FakeDownloadContext:
        return _FakeDownloadContext()

    async def wait_for_selector(self, selector: str, timeout: int = 5_000) -> None:
        return None

    async def wait_for_function(
        self, script: str, *, arg: Any = None, timeout: int = 5_000
    ) -> None:
        self.wait_function_calls.append((script, arg, timeout))
        return None

    async def wait_for_timeout(self, ms: int) -> None:
        self.timeouts.append(ms)
        return None

    async def close(self) -> None:
        return None

    async def content(self) -> str:
        return self._current_html

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        self.evaluate_scripts.append(script)

        # Rate-limit error check in _select_issue_and_wait (arg is None)
        if arg is None and "error-no-content" in script and "prev" not in script:
            return "error-no-content" in self._current_html or "请稍后重试" in self._current_html

        # "期刊" tab click in search_journals
        if "prevCount" in script and "clicked" in script and self._journal_tab_html is not None:
            self._current_html = self._journal_tab_html
            return {"clicked": True, "prevCount": "共143条结果", "startTs": 1000}

        # Snapshot query in _get_catalog_snapshot
        if "firstEnc" in script and "rowCount" in script and "prev" not in script:
            parsed = parse_journal_toc_html(self._current_html, url=self.url)
            first_paper = parsed["papers"][0] if parsed["papers"] else {}
            return {
                "dateList": parsed["issue_label"],
                "firstId": first_paper.get("paper_id", ""),
                "firstTitle": first_paper.get("title", ""),
                "rowCount": parsed["paper_count"],
                "ts": 1000,
            }

        # Issue click in _select_issue_and_wait
        if isinstance(arg, dict) and "yearStr" in arg and "rawIssue" in arg:
            key = (arg["yearStr"], arg["rawIssue"])
            if key in self._issue_html_map:
                self.clicked_issues.append(key)
                mapped = self._issue_html_map[key]
                if isinstance(mapped, list):
                    self._current_html = mapped.pop(0) if len(mapped) > 1 else mapped[0]
                else:
                    self._current_html = mapped
                return True
            return False

        return False


class _FakeBrowser:
    def __init__(
        self,
        html_map: dict[str, str],
        issue_html_map: dict[tuple[str, str], str | list[str]] | None = None,
        download_dir: Path | None = None,
        trigger_captcha: bool = False,
        journal_tab_html: str | None = None,
    ) -> None:
        self.config = SimpleNamespace(
            headless=True,
            timeout=5_000,
            download_dir=download_dir or Path("/tmp/cnki_test_downloads"),
        )
        self._html_map = html_map
        self._issue_html_map = issue_html_map or {}
        self._trigger_captcha = trigger_captcha
        self._journal_tab_html = journal_tab_html
        self.last_page: _FakePage | None = None

    @asynccontextmanager
    async def page_session(self):
        page = _FakePage(
            self._html_map, self._issue_html_map, journal_tab_html=self._journal_tab_html
        )
        self.last_page = page
        yield page

    async def check_captcha(self, page: Any) -> bool:
        return self._trigger_captcha

    async def navigate(
        self, page: _FakePage, url: str, wait_selectors: list[str] | None = None
    ) -> None:
        if self._trigger_captcha:
            raise CaptchaRequiredError()
        page.url = url
        page._current_html = self._html_map.get(url, "")


async def test_search_journals_exact_filtering_and_candidates() -> None:
    browser = _FakeBrowser(
        html_map={"https://navi.cnki.net/knavi": SEARCH_EDUCATION_HTML},
    )

    # exact=True with matching journal
    res_exact = await search_journals(browser, "教育研究", exact=True)
    assert res_exact["exact_match_found"] is True
    assert res_exact["count"] == 1
    assert res_exact["results"][0]["name"] == "教育研究"
    assert "candidates" not in res_exact

    # exact=True when only partial matches exist -> refuses cross-journal & attaches candidates
    res_miss = await search_journals(browser, "未来教育研究", exact=True)
    assert res_miss["exact_match_found"] is False
    assert res_miss["count"] == 0
    assert res_miss["results"] == []
    assert len(res_miss["candidates"]) == 3

    # ISSN auto-detection
    res_issn = await search_journals(browser, "1002-5731")
    assert res_issn["search_type"] == "ISSN"
    assert res_issn["exact_match_found"] is True
    assert res_issn["results"][0]["name"] == "教育研究"


async def test_get_journal_detail_refuses_cross_journal_and_resolves_exact() -> None:
    detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    browser = _FakeBrowser(
        html_map={
            "https://navi.cnki.net/knavi": SEARCH_EDUCATION_HTML,
            detail_url: JOURNAL_DETAIL_HTML,
        }
    )

    # Non-exact name must NOT open 《开放教育研究》
    not_found = await get_journal_detail(browser, "高等师范教育研究")
    assert not_found["error"] == "journal_not_found_exact"
    assert len(not_found["candidates"]) == 3

    # Exact name resolves to detail page and parses full info
    detail = await get_journal_detail(browser, "《教育研究》")
    assert detail["name_cn"] == "教育研究"
    assert detail["issn"] == "1002-5731"
    assert "CSSCI" in detail["indexed_in"]


async def test_get_journal_toc_all_three_modes_and_pdf_download(tmp_path: Path) -> None:
    detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    supp_html = (
        JOURNAL_TOC_ISSUE_01_HTML.replace("2025年01期", "2025年S1期")
        .replace("JYYJ202501001", "JYYJ2025S1001")
        .replace("教育强国建设的体系逻辑", "增刊专稿：教育数字化转型年度综述")
    )

    browser = _FakeBrowser(
        html_map={
            "https://navi.cnki.net/knavi": SEARCH_EDUCATION_HTML,
            detail_url: JOURNAL_DETAIL_HTML,
            "https://bar.cnki.net/bar/download/order?id=JYYJ202501": "<html><body><a>下载</a></body></html>",
        },
        issue_html_map={
            ("2025", "No.01"): JOURNAL_TOC_ISSUE_01_HTML,
            ("2025", "No.02"): JOURNAL_DETAIL_HTML,
            ("2025", "S1"): supp_html,
        },
        download_dir=tmp_path,
    )

    # Mode 1: Default view
    default_toc = await get_journal_toc(browser, detail_url)
    assert default_toc["journal_name"] == "教育研究"
    assert default_toc["issue_label"] == "2025年02期"
    assert default_toc["paper_count"] == 3
    assert len(default_toc["available_years"]) == 3

    # Mode 2: Single issue with normalized issue string + TOC PDF download
    single_toc = await get_journal_toc(
        browser,
        "教育研究",
        year=2025,
        issue="第1期",
        download_toc_pdf=True,
    )
    assert single_toc["year"] == "2025"
    assert single_toc["issue"] == "No.01"
    assert single_toc["issue_label"] == "2025年01期"
    assert single_toc["paper_count"] == 2
    assert single_toc["papers"][0]["title"] == "教育强国建设的体系逻辑"
    assert single_toc["toc_pdf_download"]["success"] is True
    assert Path(single_toc["toc_pdf_download"]["path"]).exists()

    # Mode 3: Multi-issue batch traversal on the SAME open detail page without stale DOM
    multi_toc = await get_journal_toc(
        browser,
        detail_url,
        year=2025,
        issues=["1", "2", "增刊1"],
    )
    assert multi_toc["year"] == "2025"
    assert multi_toc["issue_count"] == 3
    assert multi_toc["total_papers"] == 2 + 3 + 2
    assert [item["issue"] for item in multi_toc["issues"]] == ["No.01", "No.02", "S1"]
    assert [item["issue_label"] for item in multi_toc["issues"]] == [
        "2025年01期",
        "2025年02期",
        "2025年S1期",
    ]
    assert multi_toc["issues"][2]["papers"][0]["paper_id"] == "JYYJ2025S1001"

    # Missing issue returns issue_not_found + available_years
    missing = await get_journal_toc(browser, detail_url, year=2025, issue="99")
    assert missing["error"] == "issue_not_found"
    assert missing["requested_year"] == "2025"
    assert missing["requested_issue"] == "99"
    assert len(missing["available_years"]) == 3


async def test_captcha_error_propagates_cleanly() -> None:
    browser = _FakeBrowser(html_map={}, trigger_captcha=True)
    with pytest.raises(CaptchaRequiredError):
        await search_journals(browser, "教育研究")


def test_search_html_excludes_navbar_journals_index_links() -> None:
    """Ensure top navbar '/knavi/journals/index?language=CHS' ('期刊') never pollutes results."""
    html_with_navbar = """
    <html>
    <body>
      <div class="nav-bar">
        <ul>
          <li><a href="/knavi/journals/index?language=CHS">期刊</a></li>
          <li><a href="https://navi.cnki.net/knavi/journals/index">期刊导航</a></li>
        </ul>
      </div>
      <div class="search-summary">共 1 条结果</div>
      <ul class="list_tup">
        <li>
          <a href="/knavi/detail?p=enc_jyyj">
            <div class="detials">
              <h1>教育研究</h1>
              <p>主办单位：中国教育科学研究院</p>
              <p>ISSN：1002-5731</p>
              <p>CN：11-1281/G4</p>
            </div>
          </a>
        </li>
      </ul>
    </body>
    </html>
    """
    results = parse_journal_search_html(html_with_navbar, query="教育研究")
    assert len(results) == 1
    assert results[0]["name"] == "教育研究"
    assert results[0]["baseid"] == ""
    assert all(r["name"] != "期刊" and r["baseid"] != "index" for r in results)


def test_live_evaluate_info_detailed_indexing_and_pykm_baseid() -> None:
    """Verify real CNKI detail DOM: hidden input#pykm (ignoring #pCode) and ul#evaluateInfo > li.more.hide."""
    live_detail_html = """
    <html>
    <body>
      <input type="hidden" id="pCode" value="CJFD,CCJD" />
      <input type="hidden" id="pykm" value="GHYJ" />
      <h3 class="titbox titbox1">古汉语研究<p>Ancient Chinese Research</p></h3>
      <ul id="evaluateInfo">
        <li>
          <p class="journalType"><span>北大核心</span><span>CSSCI</span><span>AMI</span></p>
          <h4><label>该刊被以下数据库收录</label>：<a id="J_sumBtn-stretch" href="javascript:void(0)">更多介绍</a></h4>
        </li>
        <li class="more hide" style="display:none;">
          <div class="CSSCIShoulu">中文社会科学引文索引(2023-2024)来源期刊</div>
          <p class="hostUnit">北京大学《中文核心期刊要目总览》来源期刊：1992年(第一版),2023年版;</p>
          <p class="database">中国人文社会科学期刊AMI综合评价报告：核心期刊</p>
        </li>
      </ul>
      <ul id="JournalBaseInfo">
        <li><label>主办单位：</label><span>湖南师范大学</span></li>
        <li><label>出版周期：</label><span>季刊</span></li>
        <li><label>ISSN：</label><span>1001-5442</span></li>
        <li><label>CN：</label><span>43-1145/H</span></li>
      </ul>
      <span class="date-list">2025年01期</span>
      <div id="CataLogContent">
        <dd class="row">
          <b name="encrypt" id="GHYJ202501001"></b>
          <span class="name"><a href="/kcms2/article/abstract?v=1">汉字构形系统演进研究</a></span>
          <span class="author">李四;</span>
          <span class="company">2-11</span>
        </dd>
      </div>
    </body>
    </html>
    """
    encrypted_url = "https://navi.cnki.net/knavi/detail?p=encrypted_no_baseid_param"

    detail = parse_journal_detail_html(live_detail_html, url=encrypted_url)
    assert detail["baseid"] == "GHYJ"
    assert detail["name_cn"] == "古汉语研究"
    assert detail["name_en"] == "Ancient Chinese Research"
    assert len(detail["detailed_indexing"]) == 3
    assert "中文社会科学引文索引(2023-2024)来源期刊" in detail["detailed_indexing"]
    assert any("中文核心期刊要目总览" in item for item in detail["detailed_indexing"])
    assert any("AMI综合评价报告" in item for item in detail["detailed_indexing"])

    toc = parse_journal_toc_html(live_detail_html, url=encrypted_url)
    assert toc["baseid"] == "GHYJ"
    assert toc["paper_count"] == 1


async def test_wait_for_function_keyword_arg_and_strict_wait_predicates() -> None:
    """Ensure wait_for_function uses keyword-only arg, avoids homepage link false-positives, and guards stale DOM."""
    detail_url = "https://navi.cnki.net/knavi/detail?p=enc_only"
    browser = _FakeBrowser(
        html_map={
            "https://navi.cnki.net/knavi": SEARCH_EDUCATION_HTML,
            detail_url: JOURNAL_DETAIL_HTML.replace("baseid=JYYJ", "")
            + '<input type="hidden" id="pykm" value="JYYJ"/>',
        },
        issue_html_map={
            ("2025", "No.01"): JOURNAL_TOC_ISSUE_01_HTML
            + '<input type="hidden" id="pykm" value="JYYJ"/>',
        },
    )

    await search_journals(browser, "教育研究", exact=True)
    assert browser.last_page is not None
    search_wait_script = browser.last_page.wait_function_calls[0][0]
    assert "条结果" in search_wait_script
    assert "knavi/detail" not in search_wait_script

    toc_res = await get_journal_toc(browser, detail_url, year=2025, issue="1")
    assert toc_res["baseid"] == "JYYJ"
    assert browser.last_page is not None
    # Initial catalog wait + issue switch wait both executed with keyword-only arg dicts
    assert len(browser.last_page.wait_function_calls) >= 2
    init_script, init_arg, _ = browser.last_page.wait_function_calls[0]
    assert "#CataLogContent dd.row" in init_script
    assert isinstance(init_arg, dict) and "startTs" in init_arg

    switch_script, switch_arg, _ = browser.last_page.wait_function_calls[1]
    assert "return idChanged || titleChanged;" in switch_script
    assert isinstance(switch_arg, dict) and "prev" in switch_arg and "yearStr" in switch_arg


async def test_rate_limit_retry_multi_issue_pacing_and_journal_tab_wait() -> None:
    """Verify no dt.click() double-fire, 1500ms retry on .error-no-content, 1000ms pacing, and 期刊 tab wait."""
    books_only_all_tab_html = """
    <html><body>
      <div>共 143 条结果</div>
      <ul><li>图书 Book ISBN：978-7-100-12345-6 古汉语研究文集</li></ul>
    </body></html>
    """
    search_browser = _FakeBrowser(
        html_map={"https://navi.cnki.net/knavi": books_only_all_tab_html},
        journal_tab_html=SEARCH_ANCIENT_CHINESE_HTML,
    )
    search_res = await search_journals(search_browser, "古汉语研究", exact=True)
    assert search_res["exact_match_found"] is True
    assert search_res["results"][0]["name"] == "古汉语研究"
    assert search_browser.last_page is not None
    # 2 wait_for_function calls: initial search summary wait + 期刊 tab switch wait
    assert len(search_browser.last_page.wait_function_calls) == 2
    tab_wait_script, tab_wait_arg, _ = search_browser.last_page.wait_function_calls[1]
    assert "ISBN" in tab_wait_script
    assert tab_wait_arg["prevCount"] == "共143条结果"

    # Simulate CNKI transient rate-limit on first click of No.02, then recovery on automatic retry
    rate_limit_html = """
    <html><body>
      <h3 class="titbox">教育研究</h3>
      <span class="date-list">2025年02期</span>
      <div id="CataLogContent">
        <div class="errorPage"><p class="error-no-content"> 检索暂无数据，请稍后重试。</p></div>
      </div>
    </body></html>
    """
    detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    initial_2026_html = JOURNAL_DETAIL_HTML.replace("2025年02期", "2026年01期").replace(
        "JYYJ202502001", "JYYJ202601001"
    )
    toc_browser = _FakeBrowser(
        html_map={detail_url: initial_2026_html},
        issue_html_map={
            ("2025", "No.01"): JOURNAL_TOC_ISSUE_01_HTML,
            ("2025", "No.02"): [rate_limit_html, rate_limit_html, JOURNAL_DETAIL_HTML],
        },
    )
    multi = await get_journal_toc(toc_browser, detail_url, year=2025, issues=["1", "2"])
    assert multi["issue_count"] == 2
    assert [i["paper_count"] for i in multi["issues"]] == [2, 3]
    assert toc_browser.last_page is not None
    # Ensure dt.click() is NOT present and stale .error-no-content is cleared before target.click()
    assert all("dt.click()" not in s for s in toc_browser.last_page.evaluate_scripts)
    assert any("catEl.innerHTML = ''" in s for s in toc_browser.last_page.evaluate_scripts)
    # 800ms initial settle + 1500ms polite multi-issue interval + 2500ms/5000ms progressive backoff
    assert 800 in toc_browser.last_page.timeouts
    assert 1500 in toc_browser.last_page.timeouts
    assert 2500 in toc_browser.last_page.timeouts
    assert 5000 in toc_browser.last_page.timeouts
    assert toc_browser.last_page.clicked_issues == [
        ("2025", "No.01"),
        ("2025", "No.02"),
        ("2025", "No.02"),
        ("2025", "No.02"),
    ]


async def test_toc_download_expect_page_referer_fallback_and_caj_extension(tmp_path: Path) -> None:
    """Verify TOC download opens reader via expect_page (or goto with referer) and preserves .caj extension."""
    detail_url = "https://navi.cnki.net/knavi/detail?p=ghyy_tok"

    class _CajDownloadContext:
        async def __aenter__(self) -> SimpleNamespace:
            async def _val() -> _FakeDownload:
                return _FakeDownload(suggested_filename="GHYY202501.caj")

            return SimpleNamespace(value=_val())

        async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
            return None

    class _SpaReaderPage(_FakePage):
        def __init__(self) -> None:
            super().__init__({})
            self.waited_selectors: list[str] = []
            self.goto_calls: list[tuple[str, str | None]] = []

        async def wait_for_load_state(
            self, state: str = "domcontentloaded", timeout: int = 5_000
        ) -> None:
            return None

        async def goto(
            self,
            url: str,
            *,
            referer: str | None = None,
            timeout: int = 60_000,
            wait_until: str = "domcontentloaded",
        ) -> None:
            self.url = url
            self.goto_calls.append((url, referer))

        async def wait_for_selector(self, selector: str, timeout: int = 5_000) -> None:
            self.waited_selectors.append(selector)

        def locator(self, selector: str) -> _FakeLocator:
            # Simulate SPA reader where only empty-text <a class="left-btn-item" href="...bar/download/order..."> exists
            if "bar/download/order" in selector:
                return _FakeLocator(count_val=1)
            return _FakeLocator(count_val=0)

        def expect_download(self, timeout: int = 60_000) -> Any:
            return _CajDownloadContext()

    spawned_reader = _SpaReaderPage()

    class _ExpectPageCtx:
        def __init__(self, should_fail: bool = False) -> None:
            self._should_fail = should_fail

        async def __aenter__(self) -> SimpleNamespace:
            if self._should_fail:
                raise RuntimeError("popup blocked")

            async def _val() -> _SpaReaderPage:
                return spawned_reader

            return SimpleNamespace(value=_val())

        async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
            return None

    # Case 1: Native expect_page click on a.btn-preview + .caj extension preserved (not .caj.pdf)
    browser_popup = _FakeBrowser(
        html_map={detail_url: JOURNAL_TOC_ISSUE_01_HTML},
        download_dir=tmp_path,
    )
    orig_session = browser_popup.page_session

    @asynccontextmanager
    async def _popup_session():
        async with orig_session() as pg:
            pg.context = SimpleNamespace(
                expect_page=lambda timeout=15_000: _ExpectPageCtx(should_fail=False),
                new_page=pg._new_reader_page,
            )
            yield pg

    browser_popup.page_session = _popup_session  # type: ignore[method-assign]
    res_caj = await get_journal_toc(browser_popup, detail_url, download_toc_pdf=True)
    dl_info = res_caj["toc_pdf_download"]
    assert dl_info["success"] is True
    assert dl_info["filename"] == "GHYY202501.caj"
    assert not dl_info["filename"].endswith(".caj.pdf")
    assert Path(dl_info["path"]).exists()
    assert any("bar/download/order" in s for s in spawned_reader.waited_selectors)

    # Case 2: Fallback goto passes referer=detail_url when expect_page fails
    fallback_reader = _SpaReaderPage()
    browser_fallback = _FakeBrowser(
        html_map={detail_url: JOURNAL_TOC_ISSUE_01_HTML},
        download_dir=tmp_path,
    )
    orig_fb_session = browser_fallback.page_session

    @asynccontextmanager
    async def _fallback_session():
        async with orig_fb_session() as pg:

            async def _new_fb_page() -> _SpaReaderPage:
                return fallback_reader

            pg.context = SimpleNamespace(
                expect_page=lambda timeout=15_000: _ExpectPageCtx(should_fail=True),
                new_page=_new_fb_page,
            )
            yield pg

    browser_fallback.page_session = _fallback_session  # type: ignore[method-assign]
    res_fb = await get_journal_toc(browser_fallback, detail_url, download_toc_pdf=True)
    assert res_fb["toc_pdf_download"]["success"] is True
    assert fallback_reader.goto_calls == [
        ("https://bar.cnki.net/bar/download/order?id=JYYJ202501", detail_url)
    ]


class _AuthControlledReaderPage(_FakePage):
    """Reader page stub supporting unlogged body/URL, download timeout, or authenticated download."""

    def __init__(
        self,
        *,
        has_download_btn: bool = True,
        body_text: str = "",
        initial_url: str = "",
        timeout_on_download: bool = False,
        suggested_filename: str = "教育研究_202501_原版目录.pdf",
    ) -> None:
        super().__init__({})
        self._has_download_btn = has_download_btn
        self._body_text = body_text
        self.url = initial_url
        self._timeout_on_download = timeout_on_download
        self._suggested_filename = suggested_filename
        self.closed = False
        self.goto_calls: list[tuple[str, str | None]] = []

    async def wait_for_load_state(
        self, state: str = "domcontentloaded", timeout: int = 5_000
    ) -> None:
        return None

    async def goto(
        self,
        url: str,
        *,
        referer: str | None = None,
        timeout: int = 60_000,
        wait_until: str = "domcontentloaded",
    ) -> None:
        if not self.url:
            self.url = url
        self.goto_calls.append((url, referer))

    async def close(self) -> None:
        self.closed = True

    def locator(self, selector: str) -> _FakeLocator:
        if self._has_download_btn and ("bar/download/order" in selector or "#pdfDown" in selector):
            return _FakeLocator(count_val=1)
        return _FakeLocator(count_val=0)

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if "document.body" in script and "innerText" in script:
            return self._body_text
        return await super().evaluate(script, arg)

    def expect_download(self, timeout: int = 60_000) -> Any:
        should_timeout = self._timeout_on_download
        filename = self._suggested_filename

        class _ControlledDownloadCtx:
            async def __aenter__(self) -> SimpleNamespace:
                if should_timeout:
                    return SimpleNamespace(value=None)

                async def _val() -> _FakeDownload:
                    return _FakeDownload(suggested_filename=filename)

                return SimpleNamespace(value=_val())

            async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
                if exc_type is None and should_timeout:
                    raise PlaywrightTimeoutError("Timeout 30000ms exceeded waiting for download")
                return None

        return _ControlledDownloadCtx()


class _PopupExpectPageCtx:
    def __init__(self, reader: _AuthControlledReaderPage) -> None:
        self._reader = reader

    async def __aenter__(self) -> SimpleNamespace:
        reader = self._reader

        async def _val() -> _AuthControlledReaderPage:
            return reader

        return SimpleNamespace(value=_val())

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None


async def test_toc_download_campus_silent_passthrough_never_calls_request_human_auth(
    tmp_path: Path,
) -> None:
    """① On campus / valid session, first download succeeds silently and never calls request_human_auth."""
    detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    campus_reader = _AuthControlledReaderPage(
        has_download_btn=True,
        body_text="欢迎访问中国知网 | 个人登录",
    )
    auth_calls: list[tuple[str, str | None]] = []

    browser = _FakeBrowser(
        html_map={detail_url: JOURNAL_TOC_ISSUE_01_HTML},
        download_dir=tmp_path,
    )

    async def _mock_request_human_auth(
        reason: str = "login", target_url: str | None = None
    ) -> bool:
        auth_calls.append((reason, target_url))
        return True

    browser.request_human_auth = _mock_request_human_auth  # type: ignore[attr-defined]
    orig_session = browser.page_session

    @asynccontextmanager
    async def _campus_session():
        async with orig_session() as pg:
            pg.context = SimpleNamespace(
                expect_page=lambda timeout=15_000: _PopupExpectPageCtx(campus_reader),
                new_page=pg._new_reader_page,
            )
            yield pg

    browser.page_session = _campus_session  # type: ignore[method-assign]

    res = await get_journal_toc(browser, detail_url, download_toc_pdf=True)
    dl = res["toc_pdf_download"]
    assert dl["success"] is True
    assert Path(dl["path"]).exists()
    assert dl["size"] > 0
    assert campus_reader.closed is True
    assert auth_calls == []


async def test_toc_download_off_campus_carsi_login_retries_once_and_succeeds(
    tmp_path: Path,
) -> None:
    """② First attempt hits unlogged state -> closes stale reader -> calls request_human_auth('login') -> reopens with referer and succeeds."""
    detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    toc_url = "https://bar.cnki.net/bar/download/order?id=JYYJ202501"

    unlogged_reader = _AuthControlledReaderPage(
        has_download_btn=False,
        body_text="当前用户未登录，请登录知网机构账号后继续阅读",
        initial_url="https://login.cnki.net/login/? platform=kns",
    )
    authed_reader = _AuthControlledReaderPage(
        has_download_btn=True,
        suggested_filename="教育研究_202501_原版目录.pdf",
    )

    auth_calls: list[tuple[str, str | None]] = []
    closed_before_auth: list[bool] = []

    browser = _FakeBrowser(
        html_map={detail_url: JOURNAL_TOC_ISSUE_01_HTML},
        download_dir=tmp_path,
    )

    async def _mock_request_human_auth(
        reason: str = "login", target_url: str | None = None
    ) -> bool:
        auth_calls.append((reason, target_url))
        closed_before_auth.append(unlogged_reader.closed)
        return True

    browser.request_human_auth = _mock_request_human_auth  # type: ignore[attr-defined]
    orig_session = browser.page_session

    @asynccontextmanager
    async def _off_campus_session():
        async with orig_session() as pg:

            async def _new_authed_reader() -> _AuthControlledReaderPage:
                return authed_reader

            pg.context = SimpleNamespace(
                expect_page=lambda timeout=15_000: _PopupExpectPageCtx(unlogged_reader),
                new_page=_new_authed_reader,
            )
            yield pg

    browser.page_session = _off_campus_session  # type: ignore[method-assign]

    res = await get_journal_toc(browser, detail_url, download_toc_pdf=True)
    dl = res["toc_pdf_download"]
    assert dl["success"] is True
    assert dl["filename"] == "教育研究_202501_原版目录.pdf"
    assert Path(dl["path"]).exists()
    assert dl["size"] > 0

    assert auth_calls == [("login", None)]
    assert closed_before_auth == [True]
    assert authed_reader.goto_calls == [(toc_url, detail_url)]
    assert authed_reader.closed is True


async def test_toc_download_timeout_login_prompt_and_auth_false_returns_login_required(
    tmp_path: Path,
) -> None:
    """③ Verify expect_download timeout login detection and request_human_auth returning False -> error='login_required'."""
    detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    toc_url = "https://bar.cnki.net/bar/download/order?id=JYYJ202501"
    expected_msg = (
        "当前非校园网环境且未登录知网机构账号，请运行 cnki-mcp --auth --carsi 完成高校 CARSI 登录"
    )

    # Case A: request_human_auth("login") returns False (e.g. headless remote server / user cancelled)
    unlogged_reader = _AuthControlledReaderPage(
        has_download_btn=False,
        body_text="请先登录机构账号",
    )
    auth_calls_false: list[tuple[str, str | None]] = []
    browser_false = _FakeBrowser(
        html_map={detail_url: JOURNAL_TOC_ISSUE_01_HTML},
        download_dir=tmp_path,
    )

    async def _auth_false(reason: str = "login", target_url: str | None = None) -> bool:
        auth_calls_false.append((reason, target_url))
        return False

    browser_false.request_human_auth = _auth_false  # type: ignore[attr-defined]
    orig_false_session = browser_false.page_session

    @asynccontextmanager
    async def _false_session():
        async with orig_false_session() as pg:
            pg.context = SimpleNamespace(
                expect_page=lambda timeout=15_000: _PopupExpectPageCtx(unlogged_reader),
                new_page=pg._new_reader_page,
            )
            yield pg

    browser_false.page_session = _false_session  # type: ignore[method-assign]

    res_false = await get_journal_toc(browser_false, detail_url, download_toc_pdf=True)
    dl_false = res_false["toc_pdf_download"]
    assert auth_calls_false == [("login", None)]
    assert unlogged_reader.closed is True
    assert dl_false == {
        "success": False,
        "error": "login_required",
        "message": expected_msg,
        "toc_pdf_url": toc_url,
    }

    # Case B: Download click times out with login prompt -> auth returns True -> retry succeeds
    timeout_login_reader = _AuthControlledReaderPage(
        has_download_btn=True,
        body_text="提示：未登录状态下无法下载原版目录，请登录",
        timeout_on_download=True,
    )
    retry_ok_reader = _AuthControlledReaderPage(
        has_download_btn=True,
        suggested_filename="JYYJ202501_toc.pdf",
    )
    auth_calls_timeout: list[str] = []
    browser_timeout = _FakeBrowser(
        html_map={detail_url: JOURNAL_TOC_ISSUE_01_HTML},
        download_dir=tmp_path,
    )

    async def _auth_true(reason: str = "login", target_url: str | None = None) -> bool:
        auth_calls_timeout.append(reason)
        return True

    browser_timeout.request_human_auth = _auth_true  # type: ignore[attr-defined]
    orig_timeout_session = browser_timeout.page_session

    @asynccontextmanager
    async def _timeout_session():
        async with orig_timeout_session() as pg:

            async def _new_retry_page() -> _AuthControlledReaderPage:
                return retry_ok_reader

            pg.context = SimpleNamespace(
                expect_page=lambda timeout=15_000: _PopupExpectPageCtx(timeout_login_reader),
                new_page=_new_retry_page,
            )
            yield pg

    browser_timeout.page_session = _timeout_session  # type: ignore[method-assign]

    res_timeout_retry = await get_journal_toc(browser_timeout, detail_url, download_toc_pdf=True)
    dl_timeout_retry = res_timeout_retry["toc_pdf_download"]
    assert auth_calls_timeout == ["login"]
    assert timeout_login_reader.closed is True
    assert retry_ok_reader.goto_calls == [(toc_url, detail_url)]
    assert dl_timeout_retry["success"] is True
    assert dl_timeout_retry["filename"] == "JYYJ202501_toc.pdf"

    # Case C: Stale session on campus -> try_silent_ip_login succeeds -> never calls request_human_auth
    stale_toc_reader = _AuthControlledReaderPage(
        has_download_btn=False,
        body_text="请先登录机构账号",
    )
    campus_ip_reader = _AuthControlledReaderPage(
        has_download_btn=True,
        suggested_filename="JYYJ202501_campus_ip.pdf",
    )
    silent_ip_calls: list[str | None] = []
    human_popup_calls: list[str] = []
    browser_ip = _FakeBrowser(
        html_map={detail_url: JOURNAL_TOC_ISSUE_01_HTML},
        download_dir=tmp_path / "toc_ip",
    )

    async def _silent_ip_ok(target_url: str | None = None) -> bool:
        silent_ip_calls.append(target_url)
        return True

    async def _unexpected_human_auth(reason: str = "login", target_url: str | None = None) -> bool:
        human_popup_calls.append(reason)
        return True

    browser_ip.try_silent_ip_login = _silent_ip_ok  # type: ignore[attr-defined]
    browser_ip.request_human_auth = _unexpected_human_auth  # type: ignore[attr-defined]
    orig_ip_session = browser_ip.page_session

    @asynccontextmanager
    async def _ip_session():
        async with orig_ip_session() as pg:

            async def _new_ip_page() -> _AuthControlledReaderPage:
                return campus_ip_reader

            pg.context = SimpleNamespace(
                expect_page=lambda timeout=15_000: _PopupExpectPageCtx(stale_toc_reader),
                new_page=_new_ip_page,
            )
            yield pg

    browser_ip.page_session = _ip_session  # type: ignore[method-assign]

    res_ip = await get_journal_toc(browser_ip, detail_url, download_toc_pdf=True)
    assert res_ip["toc_pdf_download"]["success"] is True
    assert res_ip["toc_pdf_download"]["filename"] == "JYYJ202501_campus_ip.pdf"
    assert silent_ip_calls == [detail_url]
    assert human_popup_calls == []


# ── 6. Permanent URL, Official RSS 2.0, and OPML 2.0 Export Tests ───────────


def test_build_permanent_and_rss_urls() -> None:
    assert (
        build_journal_permanent_url("YWZG")
        == "https://navi.cnki.net/knavi/journals/YWZG/detail?uniplatform=NZKPT"
    )
    assert (
        build_journal_permanent_url("  JYYJ  ")
        == "https://navi.cnki.net/knavi/journals/JYYJ/detail?uniplatform=NZKPT"
    )
    assert build_journal_permanent_url("") == ""
    assert build_journal_permanent_url("   ") == ""

    assert build_journal_rss_url("YWZG") == "https://rss.cnki.net/knavi/rss/YWZG?pcode=CJFD,CCJD"
    assert build_journal_rss_url("  GHYY ") == "https://rss.cnki.net/knavi/rss/GHYY?pcode=CJFD,CCJD"
    assert build_journal_rss_url("") == ""
    assert build_journal_rss_url("  ") == ""


def test_parsers_extract_permanent_url_and_dom_or_fallback_rss_url() -> None:
    # 1. Search parser: populates permanent_url & rss_url when baseid is present; "" when encrypted ?p=...
    edu_search = parse_journal_search_html(SEARCH_EDUCATION_HTML, query="教育研究")
    assert edu_search[0]["baseid"] == "JYYJ"
    assert (
        edu_search[0]["permanent_url"]
        == "https://navi.cnki.net/knavi/journals/JYYJ/detail?uniplatform=NZKPT"
    )
    assert edu_search[0]["rss_url"] == "https://rss.cnki.net/knavi/rss/JYYJ?pcode=CJFD,CCJD"

    encrypted_search_html = """
    <html><body>
      <ul class="list_tup">
        <li>
          <a href="/knavi/detail?p=enc_token_without_baseid"><h1>中国语文</h1></a>
          <p>ISSN：0578-1949  CN：11-1053/H</p>
        </li>
      </ul>
    </body></html>
    """
    enc_search = parse_journal_search_html(encrypted_search_html, query="中国语文")
    assert len(enc_search) == 1
    assert enc_search[0]["baseid"] == ""
    assert enc_search[0]["permanent_url"] == ""
    assert enc_search[0]["rss_url"] == ""

    # 2. Detail parser: DOM RSS link takes priority over fallback AND recovers baseid on encrypted URLs
    dom_rss_html = """
    <html><body>
      <h3 class="titbox titbox1">中国语文<p>Studies of the Chinese Language</p></h3>
      <div class="share-box">
        <a class="shares" href="https://rss.cnki.net/knavi/rss/YWZG?pcode=CJFD" name="aRssYWZG" target="_blank" title="RSS2.0">RSS订阅</a>
      </div>
      <ul id="JournalBaseInfo">
        <li><label>主办单位：</label><span>中国社会科学院语言研究所</span></li>
        <li><label>ISSN：</label><span>0578-1949</span></li>
        <li><label>CN：</label><span>11-1053/H</span></li>
      </ul>
    </body></html>
    """
    dom_detail = parse_journal_detail_html(
        dom_rss_html,
        url="https://navi.cnki.net/knavi/detail?p=enc_ywzg",
    )
    assert dom_detail["baseid"] == "YWZG"
    assert (
        dom_detail["permanent_url"]
        == "https://navi.cnki.net/knavi/journals/YWZG/detail?uniplatform=NZKPT"
    )
    # Must preserve exact DOM href (?pcode=CJFD) rather than overwriting with fallback
    assert dom_detail["rss_url"] == "https://rss.cnki.net/knavi/rss/YWZG?pcode=CJFD"

    # Relative a[name^="aRss"] selector also resolves cleanly to https://rss.cnki.net/...
    rel_name_rss_html = """
    <html><body>
      <h3 class="titbox">古汉语研究</h3>
      <a name="aRssGHYY" href="/knavi/rss/GHYY?pcode=CJFD,CCJD">RSS订阅</a>
    </body></html>
    """
    rel_detail = parse_journal_detail_html(
        rel_name_rss_html, url="https://navi.cnki.net/knavi/detail?p=enc"
    )
    assert rel_detail["baseid"] == "GHYY"
    assert rel_detail["rss_url"] == "https://rss.cnki.net/knavi/rss/GHYY?pcode=CJFD,CCJD"

    # 3. Detail & TOC parser fallback when DOM has no RSS anchor
    fallback_detail = parse_journal_detail_html(
        JOURNAL_DETAIL_HTML,
        url="https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ",
    )
    assert (
        fallback_detail["permanent_url"]
        == "https://navi.cnki.net/knavi/journals/JYYJ/detail?uniplatform=NZKPT"
    )
    assert fallback_detail["rss_url"] == "https://rss.cnki.net/knavi/rss/JYYJ?pcode=CJFD,CCJD"

    fallback_toc = parse_journal_toc_html(
        JOURNAL_DETAIL_HTML,
        url="https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ",
    )
    assert fallback_toc["baseid"] == "JYYJ"
    assert (
        fallback_toc["permanent_url"]
        == "https://navi.cnki.net/knavi/journals/JYYJ/detail?uniplatform=NZKPT"
    )
    assert fallback_toc["rss_url"] == "https://rss.cnki.net/knavi/rss/JYYJ?pcode=CJFD,CCJD"


async def test_get_journal_detail_and_toc_modes_return_permanent_and_rss_urls() -> None:
    detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    browser = _FakeBrowser(
        html_map={
            "https://navi.cnki.net/knavi": SEARCH_EDUCATION_HTML,
            detail_url: JOURNAL_DETAIL_HTML,
        },
        issue_html_map={
            ("2025", "No.01"): JOURNAL_TOC_ISSUE_01_HTML,
            ("2025", "No.02"): JOURNAL_DETAIL_HTML,
        },
    )

    expected_perm = "https://navi.cnki.net/knavi/journals/JYYJ/detail?uniplatform=NZKPT"
    expected_rss = "https://rss.cnki.net/knavi/rss/JYYJ?pcode=CJFD,CCJD"

    detail = await get_journal_detail(browser, "教育研究")
    assert detail["permanent_url"] == expected_perm
    assert detail["rss_url"] == expected_rss

    toc_default = await get_journal_toc(browser, detail_url)
    assert toc_default["baseid"] == "JYYJ"
    assert toc_default["permanent_url"] == expected_perm
    assert toc_default["rss_url"] == expected_rss

    toc_single = await get_journal_toc(browser, detail_url, year=2025, issue="1")
    assert toc_single["baseid"] == "JYYJ"
    assert toc_single["permanent_url"] == expected_perm
    assert toc_single["rss_url"] == expected_rss

    toc_multi = await get_journal_toc(browser, detail_url, year=2025, issues=["1", "2"])
    assert toc_multi["baseid"] == "JYYJ"
    assert toc_multi["permanent_url"] == expected_perm
    assert toc_multi["rss_url"] == expected_rss


def test_build_opml_xml_flat_grouped_and_special_char_escaping() -> None:
    # 1. Flat mode + XML special characters (&, <, >, ", ')
    special_title = "CNKI \"A & B\" <精选> '订阅'"
    flat_items = [
        {
            "name_cn": "语言 & 文字 <研究> \"特辑\" 'A'",
            "baseid": "YWZG",
            "permanent_url": "https://navi.cnki.net/knavi/journals/YWZG/detail?uniplatform=NZKPT&x=1",
            "rss_url": "https://rss.cnki.net/knavi/rss/YWZG?pcode=CJFD,CCJD&lang=zh",
        },
        {
            "name": "教育研究",
            "baseid": "JYYJ",
        },
    ]
    flat_xml = build_opml_xml(flat_items, title=special_title)
    root = ET.fromstring(flat_xml)
    assert root.tag == "opml"
    assert root.attrib["version"] == "2.0"
    assert root.findtext("head/title") == special_title

    outlines = root.findall("body/outline")
    assert len(outlines) == 2
    assert outlines[0].attrib == {
        "type": "rss",
        "text": "语言 & 文字 <研究> \"特辑\" 'A'",
        "title": "语言 & 文字 <研究> \"特辑\" 'A'",
        "xmlUrl": "https://rss.cnki.net/knavi/rss/YWZG?pcode=CJFD,CCJD&lang=zh",
        "htmlUrl": "https://navi.cnki.net/knavi/journals/YWZG/detail?uniplatform=NZKPT&x=1",
    }
    assert outlines[1].attrib["xmlUrl"] == "https://rss.cnki.net/knavi/rss/JYYJ?pcode=CJFD,CCJD"
    assert (
        outlines[1].attrib["htmlUrl"]
        == "https://navi.cnki.net/knavi/journals/JYYJ/detail?uniplatform=NZKPT"
    )

    # 2. Category / group outline mode
    grouped_items = [
        {"name_cn": "中国语文", "baseid": "YWZG", "category": "A 类 & 权威"},
        {"name_cn": "教育研究", "baseid": "JYYJ", "category": "A 类 & 权威"},
        {"name_cn": "古汉语研究", "baseid": "GHYY", "group": "B 类"},
    ]
    grouped_xml = build_opml_xml(grouped_items, title="学科分级期刊订阅")
    g_root = ET.fromstring(grouped_xml)
    folders = g_root.findall("body/outline")
    assert len(folders) == 2
    assert folders[0].attrib["text"] == "A 类 & 权威"
    assert len(folders[0].findall("outline[@type='rss']")) == 2
    assert folders[1].attrib["text"] == "B 类"
    assert folders[1].findall("outline[@type='rss']")[0].attrib["text"] == "古汉语研究"


async def test_export_journals_opml_batch_disk_write_and_unresolved_tolerance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    edu_detail_url = "https://navi.cnki.net/knavi/detail?p=exact_edu_token&baseid=JYYJ"
    gh_detail_url = "https://navi.cnki.net/knavi/journals/GHYY/detail?uniplatform=NZKPT"
    gh_detail_html = """
    <html><body>
      <h3 class="titbox titbox1">古汉语研究</h3>
      <p class="journalType"><span>北大核心</span><span>CSSCI</span></p>
      <a class="shares" href="https://rss.cnki.net/knavi/rss/GHYY?pcode=CJFD,CCJD" name="aRssGHYY">RSS订阅</a>
      <ul id="JournalBaseInfo">
        <li><label>主办单位：</label><span>湖南师范大学</span></li>
        <li><label>ISSN：</label><span>1001-5442</span></li>
        <li><label>CN：</label><span>43-1145/H</span></li>
      </ul>
      <ul>
        <li><label>复合影响因子：</label><span>1.685</span></li>
        <li><label>综合影响因子：</label><span>1.102</span></li>
      </ul>
    </body></html>
    """

    browser = _FakeBrowser(
        html_map={
            "https://navi.cnki.net/knavi": SEARCH_EDUCATION_HTML,
            edu_detail_url: JOURNAL_DETAIL_HTML,
            gh_detail_url: gh_detail_html,
        }
    )

    sleep_delays: list[float] = []

    async def _fast_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    monkeypatch.setattr(journal_mod.asyncio, "sleep", _fast_sleep)

    out_file = tmp_path / "nested" / "opml" / "cnki_feeds.opml"
    result = await export_journals_opml(
        browser,
        journals=["《教育研究》", "不存在的虚构学刊", gh_detail_url],
        title="教育与语言学期刊订阅",
        output_path=str(out_file),
    )

    assert sleep_delays == [0.3, 0.3]
    assert result["title"] == "教育与语言学期刊订阅"
    assert result["count"] == 2
    assert result["output_path"] == str(out_file)
    assert out_file.exists()

    # Check resolved items schema
    assert [it["name_cn"] for it in result["items"]] == ["教育研究", "古汉语研究"]
    assert [it["baseid"] for it in result["items"]] == ["JYYJ", "GHYY"]
    expected_keys = {
        "name_cn",
        "baseid",
        "issn",
        "cn",
        "sponsor",
        "indexed_in",
        "cif",
        "aif",
        "permanent_url",
        "rss_url",
    }
    assert set(result["items"][0].keys()) == expected_keys
    assert (
        result["items"][0]["permanent_url"]
        == "https://navi.cnki.net/knavi/journals/JYYJ/detail?uniplatform=NZKPT"
    )
    assert result["items"][0]["rss_url"] == "https://rss.cnki.net/knavi/rss/JYYJ?pcode=CJFD,CCJD"
    assert result["items"][1]["issn"] == "1001-5442"
    assert result["items"][1]["cn"] == "43-1145/H"

    # Check unresolved tolerance
    assert len(result["unresolved"]) == 1
    assert result["unresolved"][0]["query"] == "不存在的虚构学刊"
    assert result["unresolved"][0]["error"] == "journal_not_found_exact"

    # Check written UTF-8 OPML XML validity
    disk_xml = out_file.read_text(encoding="utf-8")
    assert disk_xml == result["opml"]
    parsed_xml = ET.fromstring(disk_xml)
    rss_nodes = parsed_xml.findall(".//outline[@type='rss']")
    assert len(rss_nodes) == 2
    assert [n.attrib["text"] for n in rss_nodes] == ["教育研究", "古汉语研究"]

    # Without output_path -> output_path is None
    mem_only = await export_journals_opml(browser, journals=[gh_detail_url])
    assert mem_only["output_path"] is None
    assert mem_only["count"] == 1
