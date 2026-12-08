"""论文检索表达式构建、页面离线解析与异步业务流单元测试。"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from cnki_mcp.papers import (
    download_article_pdf,
    export_citations,
    get_article_citations,
    get_article_detail,
    parse_article_detail,
    parse_citation_api_response,
    parse_endnote_refer,
    parse_get_export_response,
    parse_group_html,
    parse_search_results,
    search_papers,
    search_papers_with_abstracts,
    search_professional,
)
from cnki_mcp.query_builder import SYNTAX_GUIDE, build_expression, parse_natural_query

# ─────────────────────────────────────────────────────────────
# 1. query_builder 测试：SYNTAX_GUIDE / parse_natural_query / build_expression
# ─────────────────────────────────────────────────────────────


def test_syntax_guide_structure() -> None:
    assert "format" in SYNTAX_GUIDE
    assert "LY" in SYNTAX_GUIDE["field_codes"]
    assert "SU" in SYNTAX_GUIDE["field_codes"]
    assert "=" in SYNTAX_GUIDE["match_operators"]
    assert "%" in SYNTAX_GUIDE["match_operators"]
    assert "%=" in SYNTAX_GUIDE["match_operators"]
    assert len(SYNTAX_GUIDE["examples"]) >= 3
    assert "YE BETWEEN (2020, 2025)" in SYNTAX_GUIDE["comparison_operators"]["BETWEEN"]
    assert "YE BETWEEN ('" not in json.dumps(SYNTAX_GUIDE, ensure_ascii=False)


def test_parse_natural_query_plain_and_empty() -> None:
    assert parse_natural_query("") == {"query": ""}
    assert parse_natural_query("   ") == {"query": ""}
    assert parse_natural_query("汉字字形识别") == {"query": "汉字字形识别"}


def test_parse_natural_query_structured_modifiers() -> None:
    q = "汉字教学 作者:张三 单位：示例大学 关键词:字形分析 基金:国家社科基金 来源:《古汉语研究》 2020-2025 被引>10"
    parsed = parse_natural_query(q)

    assert parsed["query"] == "汉字教学"
    assert parsed["author"] == "张三"
    assert parsed["organization"] == "示例大学"
    assert parsed["keyword"] == "字形分析"
    assert parsed["fund"] == "国家社科基金"
    assert parsed["source"] == "古汉语研究"
    assert parsed["year_from"] == 2020
    assert parsed["year_to"] == 2025
    assert parsed["min_citations"] == 10


def test_parse_natural_query_modifier_before_free_text_and_english_phrase() -> None:
    parsed1 = parse_natural_query("作者:李四 篇名:甲骨文 摘要:图像分割 2021年到2024年")
    assert parsed1["author"] == "李四"
    assert parsed1["title"] == "甲骨文"
    assert parsed1["abstract"] == "图像分割"
    assert parsed1["year_from"] == 2021
    assert parsed1["year_to"] == 2024
    assert parsed1["query"] == ""

    parsed2 = parse_natural_query("作者:王五 人工智能教育")
    assert parsed2["author"] == "王五"
    assert parsed2["query"] == "人工智能教育"

    parsed3 = parse_natural_query('关键词:deep learning 作者:"John Smith" 精确来源:《教育研究》')
    assert parsed3["keyword"] == "deep learning"
    assert parsed3["author"] == "John Smith"
    assert parsed3["source"] == "教育研究"
    assert parsed3["exact_source"] is True


def test_parse_natural_query_first_author_not_shadowed_by_author() -> None:
    parsed = parse_natural_query("第一作者:陈六 通讯作者:赵七 分类号:G434")
    assert parsed["first_author"] == "陈六"
    assert parsed["corresponding_author"] == "赵七"
    assert parsed["classification"] == "G434"
    assert "author" not in parsed
    assert parsed["query"] == ""


def test_build_expression_source_exact_vs_fuzzy() -> None:
    fuzzy_expr = build_expression(query="课程改革", source="教育研究", exact_source=False)
    assert fuzzy_expr == "SU %= '课程改革' AND LY % '教育研究'"

    exact_expr = build_expression(query="课程改革", source="《教育研究》", exact_source=True)
    assert exact_expr == "SU %= '课程改革' AND LY = '教育研究'"

    ly_field_exact = build_expression(query="高等教育研究", field="LY", exact_source=True)
    assert ly_field_exact == "LY = '高等教育研究'"

    ly_field_fuzzy = build_expression(query="高等教育研究", field="LY", exact_source=False)
    assert ly_field_fuzzy == "LY % '高等教育研究'"


def test_build_expression_full_filters_and_compound_operators() -> None:
    expr = build_expression(
        query="人工智能",
        author="张三",
        organization="清华大学",
        keyword="大模型 + 深度学习",
        source="计算机学报",
        exact_source=True,
        year_from=2020,
        year_to=2025,
        fund="国家自然科学基金",
    )
    assert expr == (
        "SU %= '人工智能' "
        "AND KY = '大模型' + '深度学习' "
        "AND AU = '张三' "
        "AND AF % '清华大学' "
        "AND FU % '国家自然科学基金' "
        "AND LY = '计算机学报' "
        "AND YE BETWEEN (2020, 2025)"
    )

    # 连字符英文词如 GPT-4 不应被误拆为 NOT 运算符，带空格的 ` - ` 才拆为同字段 NOT
    assert build_expression(query="GPT-4") == "SU %= 'GPT-4'"
    assert build_expression(keyword="大数据 - 人工智能") == "KY = '大数据' - '人工智能'"
    assert build_expression(year_from=2022) == "YE >= 2022"
    assert build_expression(year_to=2024) == "YE <= 2024"
    assert build_expression(query="2023", field="YE") == "YE = 2023"
    assert build_expression(query="15", field="CF") == "CF = 15"
    assert build_expression() == ""


# ─────────────────────────────────────────────────────────────
# 2. parse_search_results 测试（含防串刊 exact_source 过滤）
# ─────────────────────────────────────────────────────────────

SAMPLE_SEARCH_HTML = """
<html>
<body>
<table class="result-table-list">
  <tbody>
    <tr>
      <td class="seq">1</td>
      <td class="name">
        <a class="fz14" href="/kcms2/article/abstract?v=111">智能时代的课程论重构 网络首发</a>
        <span class="marktip">网络首发</span>
      </td>
      <td class="author">
        <a class="KnowledgeNetLink">张三</a>
        <a class="KnowledgeNetLink">李四</a>
      </td>
      <td class="source"><a href="https://navi.cnki.net/knavi/detail?p=1">教育研究</a></td>
      <td class="date">2025-02-15</td>
      <td class="data">期刊</td>
      <td class="quote">18</td>
      <td class="download">640</td>
    </tr>
    <tr>
      <td class="seq">2</td>
      <td class="name">
        <a class="fz14" href="https://kns.cnki.net/kcms2/article/abstract?v=222">在线开放学习行为画像研究</a>
      </td>
      <td class="author"><a class="KnowledgeNetLink">王五</a></td>
      <td class="source"><a href="https://navi.cnki.net/knavi/detail?p=2">开放教育研究</a></td>
      <td class="date">2025-01-20</td>
      <td class="data">期刊</td>
      <td class="quote">9</td>
      <td class="download">310</td>
    </tr>
    <tr>
      <td class="seq">3</td>
      <td class="name">
        <a class="fz14" href="/kcms2/article/abstract?v=333">拔尖创新人才培养机制探析</a>
      </td>
      <td class="author">赵六;孙七</td>
      <td class="source"><a>高等教育研究</a></td>
      <td class="date">2024-12-10</td>
      <td class="data">期刊</td>
      <td class="quote">25</td>
      <td class="download">890</td>
    </tr>
    <tr>
      <td class="seq">4</td>
      <td class="name">
        <a class="fz14" href="/kcms2/article/abstract?v=444">院校实战化教学改革思考</a>
      </td>
      <td class="author">周八</td>
      <td class="source"><a>军事高等教育研究</a></td>
      <td class="date">2024-11-05</td>
      <td class="data">期刊</td>
      <td class="quote">3</td>
      <td class="download">120</td>
    </tr>
    <tr>
      <td class="seq">5</td>
      <td class="name">
        <a class="fz14" href="/kcms2/article/abstract?v=555">上古汉语形声字声符演变考</a>
      </td>
      <td class="author"><a class="KnowledgeNetLink">陈九</a></td>
      <td class="source"><a>古汉语研究</a></td>
      <td class="date">2025-01-15</td>
      <td class="data">期刊</td>
      <td class="quote">6</td>
      <td class="download">275</td>
    </tr>
    <tr>
      <td class="seq">6</td>
      <td class="name">
        <a class="fz14" href="/kcms2/article/abstract?v=666">汉字意象与现当代诗歌审美</a>
      </td>
      <td class="author"><a class="KnowledgeNetLink">吴十</a></td>
      <td class="source"><a>中原文学</a></td>
      <td class="date">2024-10-01</td>
      <td class="data">期刊</td>
      <td class="quote">1</td>
      <td class="download">45</td>
    </tr>
  </tbody>
</table>
</body>
</html>
"""


def test_parse_search_results_all_and_exact_source_filtering() -> None:
    all_items = parse_search_results(SAMPLE_SEARCH_HTML)
    assert len(all_items) == 6
    assert all_items[0]["title"] == "智能时代的课程论重构"
    assert all_items[0]["url"] == "https://kns.cnki.net/kcms2/article/abstract?v=111"
    assert all_items[0]["authors"] == ["张三", "李四"]
    assert all_items[0]["source"] == "教育研究"
    assert all_items[0]["date"] == "2025-02-15"
    assert all_items[0]["database"] == "期刊"
    assert all_items[0]["citation_count"] == "18"
    assert all_items[0]["download_count"] == "640"

    # 防串刊验证 1：《教育研究》绝不混入《开放教育研究》《高等教育研究》
    edu_only = parse_search_results(SAMPLE_SEARCH_HTML, exact_source="教育研究")
    assert len(edu_only) == 1
    assert edu_only[0]["source"] == "教育研究"
    assert edu_only[0]["title"] == "智能时代的课程论重构"

    # 防串刊验证 2：《高等教育研究》（支持带书名号传入）绝不混入《军事高等教育研究》
    higher_edu = parse_search_results(SAMPLE_SEARCH_HTML, exact_source="《高等教育研究》")
    assert len(higher_edu) == 1
    assert higher_edu[0]["source"] == "高等教育研究"
    assert higher_edu[0]["authors"] == ["赵六", "孙七"]

    # 防串刊验证 3：《古汉语研究》绝不混入《中原文学》
    ancient_cn = parse_search_results(SAMPLE_SEARCH_HTML, exact_source="古汉语研究")
    assert len(ancient_cn) == 1
    assert ancient_cn[0]["source"] == "古汉语研究"

    # 无精确匹配时应返回空列表而非回退到未过滤链接
    none_matched = parse_search_results(SAMPLE_SEARCH_HTML, exact_source="中国社会科学")
    assert none_matched == []


# ─────────────────────────────────────────────────────────────
# 3. parse_article_detail 测试
# ─────────────────────────────────────────────────────────────

SAMPLE_DETAIL_HTML = """
<html>
<body>
<div class="doc-top"><a href="https://navi.cnki.net/knavi/detail?p=1">古汉语研究</a></div>
<div class="head-time">发表时间：2025-03-01</div>
<div class="brief">
  <h1>基于字形拓扑结构的古文字自动释读研究 <span class="icon-shoufa">网络首发</span></h1>
  <h3 class="author">
    <a href="/kcms2/author/detail?v=1">林一<sup>1,2</sup></a>
    <a href="/kcms2/author/detail?v=2">郑二<sup>1</sup></a>
  </h3>
  <h3 class="author">
    <a href="/kcms2/organ/detail?v=10">1. 示例大学教育学院</a>
    <a href="/kcms2/organ/detail?v=20">2. 北京大学中国语言文学系</a>
  </h3>
</div>
<div class="row">
  <span class="rowtit">摘要：</span>
  <span id="ChDivSummary" class="abstract-text">本文提出一种融合笔画骨架与图神经网络的汉字字形特征表示方法。</span>
</div>
<p class="keywords">
  <a href="/kcms2/keyword/detail?k=1">汉字字形;</a>
  <a href="/kcms2/keyword/detail?k=2">古文字识别；</a>
  <a href="/kcms2/keyword/detail?k=3">图神经网络</a>
</p>
<p class="funds">基金资助：国家社会科学基金一般项目“面向古籍数字化的字形计算研究”(24BYY123)。</p>
<ul>
  <li class="top-space"><span class="rowtit">DOI：</span><p>10.13456/j.cnki.ghyyj.2025.01.008</p></li>
  <li class="top-space"><span class="rowtit">分类号：</span><p class="clc-code">H121;TP391.4</p></li>
</ul>
</body>
</html>
"""


def test_parse_article_detail_complete_fields() -> None:
    detail = parse_article_detail(SAMPLE_DETAIL_HTML)

    assert detail["title"] == "基于字形拓扑结构的古文字自动释读研究"
    assert detail["authors"] == ["林一", "郑二"]
    assert detail["organizations"] == ["示例大学教育学院", "北京大学中国语言文学系"]
    assert detail["source"] == "古汉语研究"
    assert detail["date"] == "2025-03-01"
    assert detail["abstract"] == "本文提出一种融合笔画骨架与图神经网络的汉字字形特征表示方法。"
    assert detail["keywords"] == ["汉字字形", "古文字识别", "图神经网络"]
    assert "国家社会科学基金一般项目" in detail["fund"]
    assert detail["doi"] == "10.13456/j.cnki.ghyyj.2025.01.008"
    assert detail["classification"] == "H121;TP391.4"

    # 真机回归：.top-tip span a 末尾附带 " ." 时应清理干净
    top_tip_html = '<div class="top-tip"><span><a>教育研究 .</a></span></div><div class="brief"><h1>测试标题</h1></div>'
    top_tip_detail = parse_article_detail(top_tip_html)
    assert top_tip_detail["source"] == "教育研究"


# ─────────────────────────────────────────────────────────────
# 4. parse_citation_api_response 与 parse_group_html 测试
# ─────────────────────────────────────────────────────────────


def test_parse_citation_api_response_normal_and_fallback() -> None:
    payload = {
        "code": 200,
        "data": {
            "total": 2,
            "data": [
                {
                    "metadata": [
                        {"name": "TI", "value": "汉字构形学导论"},
                        {"name": "LY", "value": "中国语文"},
                        {"name": "YE", "value": "2022"},
                        {"name": "PD", "value": "2022-05-10"},
                        {"name": "FLAG", "value": "期刊"},
                        {"name": "DFR", "value": "100"},
                        {"name": "CF", "value": "12"},
                    ],
                    "authors": [{"name": "王宁"}, {"name": "李运富"}],
                    "relations": [
                        {
                            "scope": "ZKABSTRACT",
                            "url": "/kcms2/article/abstract?filename=ZGYW202205001&product=CJFD",
                        }
                    ],
                    "metrics": [
                        {"name": "DTC", "value": 520},
                        {"name": "CTC", "value": 46},
                    ],
                },
                {
                    "metadata": [
                        {"name": "TI", "value": "计算语言学视角下的字形相似度"},
                        {"name": "AU", "value": "陈小;张大"},
                        {"name": "LY", "value": "中文信息学报"},
                        {"name": "YE", "value": "2023"},
                        {"name": "FN", "value": "MESS202302006"},
                        {"name": "product", "value": "CJFD"},
                        {"name": "TB", "value": "CJFQ"},
                    ],
                    "authors": [],
                    "relations": [],
                    "metrics": [],
                },
            ],
        },
    }

    citations = parse_citation_api_response(payload)
    assert len(citations) == 2

    first = citations[0]
    assert first["title"] == "汉字构形学导论"
    assert first["authors"] == ["王宁", "李运富"]
    assert first["source"] == "中国语文"
    assert first["year"] == "2022"
    assert first["date"] == "2022-05-10"
    assert first["type"] == "期刊"
    assert (
        first["url"]
        == "https://kns.cnki.net/kcms2/article/abstract?filename=ZGYW202205001&product=CJFD"
    )
    assert first["download_count"] == "520"
    assert first["citation_count"] == "46"

    second = citations[1]
    assert second["authors"] == ["陈小", "张大"]
    assert (
        second["url"]
        == "https://kns.cnki.net/kcms2/article/abstract?filename=MESS202302006&product=CJFD"
    )
    assert second["type"] == "CJFQ"


def test_parse_group_html() -> None:
    sidebar_html = """
    <div>
      <dl>
        <dt class="tit">学科</dt>
        <dd>
          <ul>
            <li><a>高等教育(1,240)</a><span style="width: 65.5%"></span></li>
            <li><a>汉语言文字学(320)</a><span style="width: 18%"></span></li>
          </ul>
        </dd>
      </dl>
    </div>
    """
    groups = parse_group_html(sidebar_html)
    assert len(groups) == 1
    assert groups[0]["name"] == "学科"
    assert groups[0]["items"] == [
        {"name": "高等教育", "count": "1,240", "bar": "65.5%"},
        {"name": "汉语言文字学", "count": "320", "bar": "18%"},
    ]


# ─────────────────────────────────────────────────────────────
# 5. 异步业务函数契约测试（Mock CNKIBrowser，验证监听器清理、防串刊与 PDF 下载）
# ─────────────────────────────────────────────────────────────


class _FakeLocator:
    def __init__(self, visible: bool = False, count: int = 0, attr_class: str = "") -> None:
        self._visible = visible
        self._count = count
        self._attr_class = attr_class

    @property
    def first(self) -> _FakeLocator:
        return self

    def locator(self, _sel: str) -> _FakeLocator:
        return _FakeLocator()

    async def is_visible(self, timeout: int = 0) -> bool:
        return self._visible

    async def count(self) -> int:
        return self._count

    async def get_attribute(self, name: str) -> str | None:
        if name == "class":
            return self._attr_class
        return None

    async def click(self, **_kwargs: Any) -> None:
        return None

    async def fill(self, value: str) -> None:
        self.filled_value = value


class _FakeResponse:
    def __init__(self, url: str, body: str) -> None:
        self.url = url
        self._body = body

    async def text(self) -> str:
        return self._body


class _FakeDownload:
    def __init__(self, suggested_filename: str, payload: bytes) -> None:
        self.suggested_filename = suggested_filename
        self._payload = payload

    async def save_as(self, path: str) -> None:
        Path(path).write_bytes(self._payload)


class _FakeDownloadContext:
    def __init__(self, download: _FakeDownload) -> None:
        self._download = download

    async def __aenter__(self) -> SimpleNamespace:
        async def _val() -> _FakeDownload:
            return self._download

        return SimpleNamespace(value=_val())

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return False


class _FakePage:
    def __init__(self, html: str, responses_to_emit: list[_FakeResponse] | None = None) -> None:
        self._html = html
        self._responses = responses_to_emit or []
        self.listeners: dict[str, list[Any]] = {}
        self.filled_inputs: list[str] = []
        self.evaluated_scripts: list[str] = []
        self.pdf_locator = _FakeLocator(visible=True, count=1, attr_class="downloadlink")
        self.input_locator = _FakeLocator(visible=True, count=1)

    def on(self, event: str, handler: Any) -> None:
        self.listeners.setdefault(event, []).append(handler)

    def remove_listener(self, event: str, handler: Any) -> None:
        if event in self.listeners and handler in self.listeners[event]:
            self.listeners[event].remove(handler)

    def locator(self, sel: str) -> _FakeLocator:
        if "PageNext" in sel or "下一页" in sel:
            return _FakeLocator(visible=False, count=0)
        if "pdfDown" in sel or "dlpdf" in sel:
            return self.pdf_locator
        if "textarea" in sel or "search-input" in sel or "btn-search" in sel:
            return self.input_locator
        return _FakeLocator(visible=False, count=0)

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def wait_for_selector(self, _sel: str, timeout: int = 0) -> None:
        return None

    async def evaluate(self, _script: str, *_args: Any) -> Any:
        self.evaluated_scripts.append(_script)
        if "scrollIntoView" in _script and not _args:
            for handler in list(self.listeners.get("response", [])):
                for resp in self._responses:
                    await handler(resp)
        return None

    async def content(self) -> str:
        return self._html

    def expect_download(self, timeout: int = 60_000) -> _FakeDownloadContext:
        return _FakeDownloadContext(_FakeDownload("sample_paper.pdf", b"%PDF-1.4 mock content"))


class _FakeBrowser:
    def __init__(self, page: _FakePage, download_dir: Path) -> None:
        self._page = page
        self.config = SimpleNamespace(
            headless=True,
            timeout=5_000,
            wait_after_search=10,
            download_dir=download_dir,
        )
        self.navigated_urls: list[str] = []

    @asynccontextmanager
    async def page_session(self):
        yield self._page

    async def check_captcha(self, _page: Any) -> bool:
        return False

    async def navigate(self, _page: Any, url: str, wait_selectors: list[str] | None = None) -> None:
        self.navigated_urls.append(url)

    async def get_page_html(self, url: str, wait_selectors: list[str] | None = None) -> str:
        self.navigated_urls.append(url)
        return self._page._html


@pytest.mark.asyncio
async def test_search_papers_exact_source_routes_to_pro_search_and_cleans_listeners(
    tmp_path: Path,
) -> None:
    page = _FakePage(SAMPLE_SEARCH_HTML)
    browser = _FakeBrowser(page, download_dir=tmp_path)

    res = await search_papers(
        browser,  # type: ignore[arg-type]
        query="课程",
        source="教育研究",
        exact_source=True,
        max_results=10,
    )

    assert res["expression"] == "SU %= '课程' AND LY = '教育研究'"
    assert res["count"] == 1
    assert res["results"][0]["source"] == "教育研究"
    assert "AdvSearch?type=expert" in browser.navigated_urls[0]
    assert page.listeners.get("response", []) == []


@pytest.mark.asyncio
async def test_get_article_detail_with_citations_and_citations_tool(tmp_path: Path) -> None:
    metrics_resp = _FakeResponse(
        "https://kns.cnki.net/restapi/citation-api/v1/quotations/metrics",
        json.dumps({"data": [{"name": "CKWX", "value": "15"}, {"name": "YZWX", "value": "8"}]}),
    )
    ref_resp = _FakeResponse(
        "https://kns.cnki.net/restapi/citation-api/v1/literature/references",
        json.dumps(
            {
                "data": {
                    "data": [
                        {
                            "metadata": [
                                {"name": "TI", "value": "参考文献A"},
                                {"name": "LY", "value": "语言研究"},
                            ],
                            "authors": [{"name": "甲"}],
                        }
                    ]
                }
            }
        ),
    )
    page = _FakePage(SAMPLE_DETAIL_HTML, responses_to_emit=[metrics_resp, ref_resp])
    browser = _FakeBrowser(page, download_dir=tmp_path)

    detail = await get_article_detail(
        browser,  # type: ignore[arg-type]
        "https://kns.cnki.net/kcms2/article/abstract?v=test",
        include_citations=True,
    )
    assert detail["title"] == "基于字形拓扑结构的古文字自动释读研究"
    assert len(detail["references"]) == 1
    assert detail["references"][0]["title"] == "参考文献A"
    assert detail["citation_counts"] == {"CKWX": "15", "YZWX": "8"}
    assert page.listeners.get("response", []) == []

    cites = await get_article_citations(
        browser,  # type: ignore[arg-type]
        "https://kns.cnki.net/kcms2/article/abstract?v=test",
        tabs=["references", "coreferences", "secondreferences", "secondcitations"],
    )
    assert len(cites["references"]) == 1
    assert any("window.scrollTo(0, 600)" in s for s in page.evaluated_scripts)
    assert any("scrollIntoView" in s for s in page.evaluated_scripts)
    assert page.listeners.get("response", []) == []

    # 真机回归：验证连字符引文接口别名 (/literature/co-references 等) 正确归并
    hyphen_resps = [
        _FakeResponse(
            "https://kns.cnki.net/restapi/citation-api/v1/literature/co-references",
            json.dumps({"data": {"data": [{"metadata": [{"name": "TI", "value": "共引文献1"}]}]}}),
        ),
        _FakeResponse(
            "https://kns.cnki.net/restapi/citation-api/v1/literature/second-references",
            json.dumps(
                {"data": {"data": [{"metadata": [{"name": "TI", "value": "二级参考文献1"}]}]}}
            ),
        ),
        _FakeResponse(
            "https://kns.cnki.net/restapi/citation-api/v1/literature/second-citations",
            json.dumps(
                {"data": {"data": [{"metadata": [{"name": "TI", "value": "二级引证文献1"}]}]}}
            ),
        ),
    ]
    hyphen_page = _FakePage(SAMPLE_DETAIL_HTML, responses_to_emit=hyphen_resps)
    hyphen_browser = _FakeBrowser(hyphen_page, download_dir=tmp_path)
    hyphen_cites = await get_article_citations(
        hyphen_browser,  # type: ignore[arg-type]
        "https://kns.cnki.net/kcms2/article/abstract?v=hyphen",
        tabs=["coreferences", "secondreferences", "secondcitations"],
    )
    assert hyphen_cites["coreferences"][0]["title"] == "共引文献1"
    assert hyphen_cites["secondreferences"][0]["title"] == "二级参考文献1"
    assert hyphen_cites["secondcitations"][0]["title"] == "二级引证文献1"


@pytest.mark.asyncio
async def test_search_professional_and_with_abstracts_and_download(tmp_path: Path) -> None:
    page = _FakePage(SAMPLE_SEARCH_HTML)
    browser = _FakeBrowser(page, download_dir=tmp_path)

    pro_res = await search_professional(
        browser,  # type: ignore[arg-type]
        "LY = '古汉语研究'",
        max_results=2,
    )
    assert pro_res["count"] == 2

    # 测试 PDF 下载保存
    dl_res = await download_article_pdf(
        browser,  # type: ignore[arg-type]
        "https://kns.cnki.net/kcms2/article/abstract?v=pdf",
    )
    assert dl_res["success"] is True
    assert dl_res["filename"] == "sample_paper.pdf"
    assert dl_res["size"] > 0
    assert Path(dl_res["path"]).exists()
    assert page.listeners.get("popup", []) == []

    # 测试未登录状态检测（无 request_human_auth 时优雅返回 login_required）
    page.pdf_locator = _FakeLocator(visible=True, count=1, attr_class="downloadlink icon-notlogged")
    not_logged = await download_article_pdf(
        browser,  # type: ignore[arg-type]
        "https://kns.cnki.net/kcms2/article/abstract?v=pdf",
    )
    assert not_logged["success"] is False
    assert not_logged["error"] == "login_required"
    assert "cnki-mcp --auth --carsi" in not_logged["message"]

    # 测试 search_papers_with_abstracts basic 模式
    detail_page = _FakePage(SAMPLE_SEARCH_HTML)
    detail_browser = _FakeBrowser(detail_page, download_dir=tmp_path)

    async def _fake_get_html(_url: str, wait_selectors: list[str] | None = None) -> str:
        return SAMPLE_DETAIL_HTML

    detail_browser.get_page_html = _fake_get_html  # type: ignore[method-assign]
    enriched = await search_papers_with_abstracts(
        detail_browser,  # type: ignore[arg-type]
        query="汉字",
        source="古汉语研究",
        exact_source=True,
        mode="basic",
    )
    assert enriched["count"] == 1
    assert enriched["abstracts_fetched"] == 1
    assert enriched["results"][0]["abstract"].startswith("本文提出一种融合笔画骨架")
    assert enriched["results"][0]["keywords"] == ["汉字字形", "古文字识别", "图神经网络"]


# ─────────────────────────────────────────────────────────────
# 6. Jasminum 增强特性测试：export_id、永久链接/卷期页码/硕博导师字段与 GetExport 极速导出
# ─────────────────────────────────────────────────────────────


def test_parse_search_results_extracts_export_id() -> None:
    html = """
    <table class="result-table-list">
      <tbody>
        <tr>
          <td class="seq"><input type="checkbox" class="cbItem" value="ENC_ID_001!" />1</td>
          <td class="name"><a class="fz14" href="/kcms2/article/abstract?v=1">第一篇测试论文</a></td>
          <td class="author"><a class="KnowledgeNetLink">张三</a></td>
          <td class="source"><a>教育研究</a></td>
          <td class="date">2025-01-10</td>
          <td class="data">期刊</td>
          <td class="quote">5</td>
          <td class="download">100</td>
        </tr>
        <tr>
          <td class="seq">2</td>
          <td class="name"><a class="fz14" href="/kcms2/article/abstract?v=2">无导出ID论文</a></td>
          <td class="author">李四</td>
          <td class="source"><a>古汉语研究</a></td>
          <td class="date">2025-01-12</td>
          <td class="data">期刊</td>
          <td class="quote">0</td>
          <td class="download">10</td>
        </tr>
      </tbody>
    </table>
    """
    items = parse_search_results(html)
    assert len(items) == 2
    assert items[0]["export_id"] == "ENC_ID_001!"
    assert items[1]["export_id"] == ""


def test_parse_article_detail_permanent_url_vip_and_chem_formula() -> None:
    journal_html = """
    <html><body>
      <input type="hidden" id="export-id" value="EXP_JOURNAL_99!" />
      <input type="hidden" id="paramdbcode" value="CJFQ" />
      <input type="hidden" id="paramdbname" value="CJFDLAST2025" />
      <input type="hidden" id="paramfilename" value="JYYJ202502003" />
      <div class="top-tip">
        <span><a href="https://navi.cnki.net/knavi/detail?p=1">教育研究 .</a> <a>2025 ,45 (02) :12-25</a></span>
      </div>
      <div class="brief">
        <h1>
          基于Ca<sup>2+</sup>与H<sub>3</sub>PO<sub>4</sub>的实验教学研究
          <span id="corr-video">视频解读</span>
          <span style="display:none">隐藏干扰文本</span>
          <span class="icon-shoufa">网络首发</span>
        </h1>
        <h3 class="author"><a href="/kcms2/author/detail?v=1">王明<sup>1</sup></a></h3>
        <h3 class="author"><a href="/kcms2/organ/detail?v=2">1. 北京师范大学教育学部</a></h3>
      </div>
      <div class="total-inform"><span>页数：14</span></div>
      <ul>
        <li class="top-space"><span class="rowtit">DOI：</span><p>10.9999/j.jyyj.2025.02.003</p></li>
      </ul>
    </body></html>
    """
    detail = parse_article_detail(journal_html)
    assert detail["export_id"] == "EXP_JOURNAL_99!"
    assert detail["dbcode"] == "CJFQ"
    assert detail["dbname"] == "CJFDLAST2025"
    assert detail["filename"] == "JYYJ202502003"
    assert detail["permanent_url"] == (
        "https://kns.cnki.net/KCMS/detail/detail.aspx?dbcode=CJFQ&dbname=CJFDLAST2025&filename=JYYJ202502003"
    )
    assert detail["doi"] == "10.9999/j.jyyj.2025.02.003"
    assert detail["doi_url"] == "https://link.cnki.net/doi/10.9999/j.jyyj.2025.02.003"
    assert detail["doc_type"] == "期刊论文"
    assert detail["volume"] == "45"
    assert detail["issue"] == "02"
    assert detail["pages"] == "12-25"
    assert detail["page_count"] == "14"
    assert detail["title"] == "基于Ca2+与H3PO4的实验教学研究"


def test_parse_article_detail_thesis_fields_and_total_inform_pages_fallback() -> None:
    thesis_html = """
    <html><body>
      <input type="hidden" id="export-id" value="EXP_THESIS_01!" />
      <input type="hidden" id="paramdbcode" value="CDFD" />
      <input type="hidden" id="paramdbname" value="CDFDLAST2024" />
      <input type="hidden" id="paramfilename" value="1024000123.nh" />
      <div class="top-tip">
        <span><a href="https://navi.cnki.net/knavi/detail?p=uni">示例大学</a> 博士学位论文 2024年</span>
      </div>
      <div class="brief">
        <h1>汉字字形拓扑演化与识字教学研究</h1>
        <h3 class="author"><a href="/kcms2/author/detail?v=1">陈博</a></h3>
      </div>
      <div class="row">
        <span class="rowtit">导师：</span><p><a href="/kcms2/author/detail?v=2">林导;</a><a href="/kcms2/author/detail?v=3">周导</a></p>
        <span class="rowtit">学科专业：</span><p>汉语言文字学</p>
      </div>
      <div class="total-inform">
        <span>页码：1-218</span>
        <span>页数：218</span>
      </div>
    </body></html>
    """
    detail = parse_article_detail(thesis_html)
    assert detail["doc_type"] == "博士学位论文"
    assert detail["degree"] == "博士"
    assert detail["university"] == "示例大学"
    assert detail["advisor"] == "林导; 周导"
    assert detail["major"] == "汉语言文字学"
    assert detail["pages"] == "1-218"
    assert detail["page_count"] == "218"
    assert detail["permanent_url"] == (
        "https://kns.cnki.net/KCMS/detail/detail.aspx?dbcode=CDFD&dbname=CDFDLAST2024&filename=1024000123.nh"
    )


def test_parse_endnote_refer_and_get_export_response() -> None:
    endnote_raw = (
        "%0 Journal Article<br>"
        "%A 张三<br>"
        "%A 李四<br>"
        "%+ 示例大学教育学院;华东师范大学课程所<br>"
        "%T 智能时代的课程论重构<br>"
        "%J 教育研究<br>"
        "%D 2025<br>"
        "%V 46<br>"
        "%N 01<br>"
        "%P 4-15<br>"
        "%K 课程论;人工智能;教学改革<br>"
        "%X 本文系统探讨了智能时代的课程论重构路径。<br>"
        "%@ 1002-5731<br>"
        "%R 10.1234/jyyj.2025.01.001<br>"
        "<br>"
        "%0 Thesis<br>"
        "%A 陈博<br>"
        "%+ 示例大学<br>"
        "%T 汉字字形教学策略研究<br>"
        "%J 示例大学<br>"
        "%Y 林导<br>"
        "%9 博士<br>"
        "%D 2024<br>"
        "%K 汉字教学;字形结构<br>"
        "%X 针对字形教学展开实证分析。<br>"
    )

    records = parse_endnote_refer(endnote_raw)
    assert len(records) == 2
    assert records[0]["doc_type"] == "Journal Article"
    assert records[0]["authors"] == ["张三", "李四"]
    assert records[0]["organizations"] == ["示例大学教育学院", "华东师范大学课程所"]
    assert records[0]["volume"] == "46"
    assert records[0]["issue"] == "01"
    assert records[0]["pages"] == "4-15"
    assert records[0]["issn"] == "1002-5731"
    assert records[0]["doi"] == "10.1234/jyyj.2025.01.001"
    assert records[1]["advisor"] == "林导"
    assert records[1]["degree"] == "博士"

    api_payload = {
        "code": 1,
        "data": [
            {
                "key": "GBTREFER",
                "value": [
                    (
                        "[1] 张三,李四.智能时代的课程论重构[J].教育研究,2025,46(01):4-15.<br>"
                        "[2] 陈博.汉字字形教学策略研究[D].示例大学,2024."
                    )
                ],
            },
            {
                "mode": "ENDNOTE",
                "value": [endnote_raw],
            },
        ],
    }
    parsed = parse_get_export_response(json.dumps(api_payload, ensure_ascii=False))
    assert len(parsed["gbt7714"]) == 2
    assert len(parsed["endnote"]) == 2
    assert len(parsed["records"]) == 2
    assert parsed["records"][0]["gbt7714"].startswith("[1] 张三,李四")
    assert parse_get_export_response({"code": 0, "msg": "empty"}) == {
        "gbt7714": [],
        "endnote": [],
        "records": [],
    }


@pytest.mark.asyncio
async def test_export_citations_and_fast_basic_search_with_abstracts(tmp_path: Path) -> None:
    search_html_with_ids = """
    <table class="result-table-list">
      <tbody>
        <tr>
          <td class="seq"><input type="checkbox" class="cbItem" value="ID_PAPER_1!" />1</td>
          <td class="name"><a class="fz14" href="/kcms2/article/abstract?v=p1">智能时代的课程论重构</a></td>
          <td class="author"><a class="KnowledgeNetLink">张三</a></td>
          <td class="source"><a>教育研究</a></td>
          <td class="date">2025-02-15</td>
          <td class="data">期刊</td>
          <td class="quote">18</td>
          <td class="download">640</td>
        </tr>
        <tr>
          <td class="seq"><input type="checkbox" class="cbItem" value="ID_PAPER_2!" />2</td>
          <td class="name"><a class="fz14" href="/kcms2/article/abstract?v=p2">论教育数字化转型路径</a></td>
          <td class="author"><a class="KnowledgeNetLink">李四</a></td>
          <td class="source"><a>教育研究</a></td>
          <td class="date">2025-01-20</td>
          <td class="data">期刊</td>
          <td class="quote">9</td>
          <td class="download">310</td>
        </tr>
      </tbody>
    </table>
    """
    page = _FakePage(search_html_with_ids)
    browser = _FakeBrowser(page, download_dir=tmp_path)

    post_calls: list[tuple[str, dict[str, str]]] = []
    detail_page_calls: list[str] = []

    # 故意颠倒返回顺序，验证序号 + 规范化标题双重对齐不会错位
    mock_export_json = json.dumps(
        {
            "code": 1,
            "data": [
                {
                    "key": "GBTREFER",
                    "value": [
                        "[1] 李四.论教育数字化转型路径[J].教育研究,2025(01):20-30.",
                        "[2] 张三.智能时代的课程论重构[J].教育研究,2025,46(02):4-15.",
                    ],
                },
                {
                    "key": "EndNote",
                    "value": [
                        "%0 Journal Article\n%A 李四\n%+ 清华大学\n%T 论教育数字化转型路径\n%J 教育研究\n%D 2025\n%N 01\n%P 20-30\n%K 数字化;教育转型\n%X 第二篇论文的完整未截断摘要。\n%@ 1002-5731",
                        "%0 Journal Article\n%A 张三\n%+ 示例大学\n%T 智能时代的课程论重构\n%J 教育研究\n%D 2025\n%V 46\n%N 02\n%P 4-15\n%K 课程论;人工智能\n%X 第一篇论文的完整未截断摘要。\n%@ 1002-5731\n%R 10.1234/p1",
                    ],
                },
            ],
        },
        ensure_ascii=False,
    )

    async def _fake_post_form(
        url: str, form: dict[str, str], headers: dict[str, str] | None = None
    ) -> str:
        post_calls.append((url, form))
        return mock_export_json

    async def _fake_get_page_html(url: str, wait_selectors: list[str] | None = None) -> str:
        detail_page_calls.append(url)
        return '<input type="hidden" id="export-id" value="ID_FROM_URL!" /><div class="brief"><h1>单页标题</h1></div>'

    browser.post_form = _fake_post_form  # type: ignore[attr-defined]
    browser.get_page_html = _fake_get_page_html  # type: ignore[method-assign]

    # 1. 测试 basic 模式走 GetExport 一次批量请求完成，0 次详情页访问，且标题错序时精准对齐
    res = await search_papers_with_abstracts(
        browser,  # type: ignore[arg-type]
        query="课程",
        source="教育研究",
        exact_source=True,
        mode="basic",
        max_results=5,
    )
    assert res["count"] == 2
    assert res["abstracts_fetched"] == 2
    assert len(post_calls) == 1
    assert post_calls[0][1] == {
        "filename": "ID_PAPER_1!,ID_PAPER_2!",
        "uniplatform": "NZKPT",
        "displaymode": "GBTREFER,elearning,EndNote",
    }
    assert detail_page_calls == []
    assert res["results"][0]["abstract"] == "第一篇论文的完整未截断摘要。"
    assert res["results"][0]["keywords"] == ["课程论", "人工智能"]
    assert res["results"][0]["gbt7714"].startswith("[2] 张三")
    assert res["results"][0]["doi"] == "10.1234/p1"
    assert res["results"][1]["abstract"] == "第二篇论文的完整未截断摘要。"
    assert res["results"][1]["gbt7714"].startswith("[1] 李四")

    # 2. 测试 export_citations 支持 urls 自动提取 #export-id
    url_export = await export_citations(
        browser,  # type: ignore[arg-type]
        urls=["https://kns.cnki.net/kcms2/article/abstract?v=u1"],
    )
    assert url_export["count"] == 2
    assert len(detail_page_calls) == 1
    assert post_calls[-1][1]["filename"] == "ID_FROM_URL!"


@pytest.mark.asyncio
async def test_live_get_export_packet_mode_priority_and_thesis_backfill(tmp_path: Path) -> None:
    """真机实包回归：同时含中文展示名 key 与枚举码 mode，且含 <正> 前缀、%I 授予学校与 ELEARNING 页数。"""
    live_payload = {
        "code": 1,
        "data": [
            {
                "key": "GB/T 7714-2025 格式引文",
                "mode": "GBTREFER",
                "value": [
                    "[1]洪春梅.全国教育大会背景下课程建设探析[J].教育研究,2025,46(01):4-15.<br>",
                    "[2]陈博.汉字字形教学策略研究[D].南昌:江西师范大学,2024.<br>",
                ],
            },
            {
                "key": "知网研学（原E-Study）",
                "mode": "ELEARNING",
                "value": [
                    "SrcDatabase-来源库: 期刊<br>Title-题名: 全国教育大会背景下课程建设探析<br>PageCount-页数: 12<br>",
                    "SrcDatabase-来源库: 博士<br>Title-题名: 汉字字形教学策略研究<br>Organ-大学: 江西师范大学<br>PageCount-页数: 134<br>",
                ],
            },
            {
                "key": "EndNote",
                "mode": "ENDNOTE",
                "value": [
                    "%0 Journal Article<br>%A 洪春梅<br>%T 全国教育大会背景下课程建设探析<br>%J 教育研究<br>%X <正>全国教育大会明确提出课程改革新要求。<br>",
                    "%0 Thesis<br>%A 陈博<br>%T 汉字字形教学策略研究<br>%I 江西师范大学<br>%Y 王导师<br>%9 博士<br>%X <正>本研究围绕小学汉字字形教学展开。<br>",
                ],
            },
        ],
    }

    parsed = parse_get_export_response(live_payload)
    assert len(parsed["gbt7714"]) == 2
    assert (
        parsed["gbt7714"][0]
        == "[1]洪春梅.全国教育大会背景下课程建设探析[J].教育研究,2025,46(01):4-15."
    )
    assert parsed["gbt7714"][1] == "[2]陈博.汉字字形教学策略研究[D].南昌:江西师范大学,2024."

    rec0, rec1 = parsed["records"]
    assert rec0["abstract"] == "全国教育大会明确提出课程改革新要求。"
    assert rec0["page_count"] == "12"
    assert rec0["gbt7714"].startswith("[1]洪春梅")

    assert rec1["abstract"] == "本研究围绕小学汉字字形教学展开。"
    assert rec1["source"] == "江西师范大学"
    assert rec1["university"] == "江西师范大学"
    assert rec1["organizations"] == ["江西师范大学"]
    assert rec1["page_count"] == "134"
    assert rec1["gbt7714"].startswith("[2]陈博")

    # 验证 get_article_detail 通过 GetExport 顺带补齐 gbt7714 与缺失的 page_count/university
    minimal_thesis_html = """
    <html><body>
      <input type="hidden" id="export-id" value="THESIS_LIVE_ID!" />
      <input type="hidden" id="paramdbcode" value="CDFD" />
      <input type="hidden" id="paramdbname" value="CDFDLAST2024" />
      <input type="hidden" id="paramfilename" value="10414001.nh" />
      <div class="brief"><h1>汉字字形教学策略研究</h1></div>
    </body></html>
    """
    page = _FakePage(minimal_thesis_html)
    browser = _FakeBrowser(page, download_dir=tmp_path)

    single_thesis_export = json.dumps(
        {
            "code": 1,
            "data": [
                {
                    "key": "GB/T 7714-2025 格式引文",
                    "mode": "GBTREFER",
                    "value": [live_payload["data"][0]["value"][1]],
                },
                {
                    "key": "知网研学（原E-Study）",
                    "mode": "ELEARNING",
                    "value": [live_payload["data"][1]["value"][1]],
                },
                {
                    "key": "EndNote",
                    "mode": "ENDNOTE",
                    "value": [live_payload["data"][2]["value"][1]],
                },
            ],
        },
        ensure_ascii=False,
    )

    async def _fake_post(
        url: str, form: dict[str, str], headers: dict[str, str] | None = None
    ) -> str:
        return single_thesis_export

    browser.post_form = _fake_post  # type: ignore[attr-defined]
    detail = await get_article_detail(browser, "https://kns.cnki.net/kcms2/article/abstract?v=t1")  # type: ignore[arg-type]
    assert detail["gbt7714"] == "[2]陈博.汉字字形教学策略研究[D].南昌:江西师范大学,2024."
    assert detail["page_count"] == "134"
    assert detail["university"] == "江西师范大学"
    assert detail["advisor"] == "王导师"


# ─────────────────────────────────────────────────────────────
# 7. 全文 PDF 下载自适应认证测试：校园网静默直通 vs 校外快速识别 + CARSI 自动登录续传
# ─────────────────────────────────────────────────────────────


class _HangingDownloadContext:
    """模拟未登录点击下载按钮后无下载流返回（若不中断将挂起等待 60s）。"""

    async def __aenter__(self) -> SimpleNamespace:
        async def _hang() -> _FakeDownload:
            await asyncio.sleep(60)
            return _FakeDownload("never.pdf", b"")

        return SimpleNamespace(value=_hang())

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return False


class _FakePopupPage:
    def __init__(self, url: str, body_text: str = "") -> None:
        self.url = url
        self._body_text = body_text
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed

    async def wait_for_load_state(self, _state: str, timeout: int = 0) -> None:
        return None

    async def evaluate(self, _script: str) -> str:
        return self._body_text

    async def close(self) -> None:
        self.closed = True


class _SequenceBrowser(_FakeBrowser):
    """按顺序每次 page_session 产出不同 Page，用于验证登录后自动新开会话重刷详情页。"""

    def __init__(
        self, pages: list[_FakePage], download_dir: Path, auth_result: bool = True
    ) -> None:
        super().__init__(pages[0], download_dir=download_dir)
        self._pages = list(pages)
        self._session_idx = 0
        self.request_human_auth = AsyncMock(return_value=auth_result)

    @asynccontextmanager
    async def page_session(self):
        idx = min(self._session_idx, len(self._pages) - 1)
        self._session_idx += 1
        yield self._pages[idx]


@pytest.mark.asyncio
async def test_download_pdf_campus_direct_silent_zero_auth_calls(tmp_path: Path) -> None:
    """场景 1：校园网内或已有有效会话时，首次直接无头下载成功，request_human_auth 调用次数为 0。"""
    campus_page = _FakePage(SAMPLE_DETAIL_HTML)
    browser = _SequenceBrowser([campus_page], download_dir=tmp_path, auth_result=True)
    article_url = "https://kns.cnki.net/kcms2/article/abstract?v=campus_ok"

    res = await download_article_pdf(browser, article_url)  # type: ignore[arg-type]

    assert res["success"] is True
    assert res["filename"] == "sample_paper.pdf"
    assert res["size"] == len(b"%PDF-1.4 mock content")
    assert Path(res["path"]).read_bytes() == b"%PDF-1.4 mock content"
    assert browser.request_human_auth.await_count == 0
    assert browser.navigated_urls == [article_url]
    assert campus_page.listeners.get("popup", []) == []


@pytest.mark.asyncio
async def test_download_pdf_off_campus_notlogged_and_popup_auto_carsi_resume(
    tmp_path: Path,
) -> None:
    """场景 2：校外未登录（notlogged 类名 / 登录新标签页 / 详情页登录层）+ 桌面自动 CARSI 登录成功后自动重刷续传。"""
    article_url = "https://kns.cnki.net/kcms2/article/abstract?v=off_campus_resume"

    # 2A. 按钮含 notlogged -> 调 request_human_auth("login") 返回 True -> 新开会话刷新页面去掉 notlogged 并下载成功
    first_notlogged_page = _FakePage(SAMPLE_DETAIL_HTML)
    first_notlogged_page.pdf_locator = _FakeLocator(
        visible=True, count=1, attr_class="btn-dlpdf icon-notlogged"
    )
    second_authed_page = _FakePage(SAMPLE_DETAIL_HTML)
    second_authed_page.pdf_locator = _FakeLocator(visible=True, count=1, attr_class="btn-dlpdf")

    browser_a = _SequenceBrowser(
        [first_notlogged_page, second_authed_page],
        download_dir=tmp_path / "case_a",
        auth_result=True,
    )
    res_a = await download_article_pdf(browser_a, article_url)  # type: ignore[arg-type]

    assert res_a["success"] is True
    assert Path(res_a["path"]).exists()
    browser_a.request_human_auth.assert_awaited_once_with("login")
    assert browser_a.navigated_urls == [article_url, article_url]

    # 2B-1. 点击下载后弹出 CARSI/登录新标签页（expect_download 原会傻等 60s）-> 毫秒级中断 + 登录续传成功
    popup_intercept_page = _FakePage(SAMPLE_DETAIL_HTML)
    login_popup = _FakePopupPage(
        url="https://fsso.cnki.net/login?target=kns",
        body_text="高校/机构外部访问系统 请选择机构登录",
    )

    async def _click_triggers_popup(**_kwargs: Any) -> None:
        for handler in list(popup_intercept_page.listeners.get("popup", [])):
            handler(login_popup)

    popup_intercept_page.pdf_locator.click = _click_triggers_popup  # type: ignore[method-assign]
    popup_intercept_page.expect_download = lambda timeout=60_000: _HangingDownloadContext()  # type: ignore[method-assign]

    resumed_page_b1 = _FakePage(SAMPLE_DETAIL_HTML)
    browser_b1 = _SequenceBrowser(
        [popup_intercept_page, resumed_page_b1],
        download_dir=tmp_path / "case_b1",
        auth_result=True,
    )

    t0 = time.monotonic()
    res_b1 = await download_article_pdf(browser_b1, article_url)  # type: ignore[arg-type]
    elapsed_b1 = time.monotonic() - t0

    assert elapsed_b1 < 2.0
    assert res_b1["success"] is True
    assert login_popup.closed is True
    assert popup_intercept_page.listeners.get("popup", []) == []
    browser_b1.request_human_auth.assert_awaited_once_with("login")
    assert browser_b1.navigated_urls == [article_url, article_url]

    # 2B-2. 点击下载后当前详情页内弹出 #Ecp_top_login_layer 登录层 -> 快速中断 60s 等待 + 登录续传成功
    modal_intercept_page = _FakePage(SAMPLE_DETAIL_HTML)
    login_layer_loc = _FakeLocator(visible=False, count=1)

    orig_locator = modal_intercept_page.locator

    def _locator_with_login_modal(sel: str) -> _FakeLocator:
        if "#Ecp_top_login_layer" in sel:
            return login_layer_loc
        return orig_locator(sel)

    async def _click_shows_login_layer(**_kwargs: Any) -> None:
        login_layer_loc._visible = True

    modal_intercept_page.locator = _locator_with_login_modal  # type: ignore[method-assign]
    modal_intercept_page.pdf_locator.click = _click_shows_login_layer  # type: ignore[method-assign]
    modal_intercept_page.expect_download = lambda timeout=60_000: _HangingDownloadContext()  # type: ignore[method-assign]

    resumed_page_b2 = _FakePage(SAMPLE_DETAIL_HTML)
    browser_b2 = _SequenceBrowser(
        [modal_intercept_page, resumed_page_b2],
        download_dir=tmp_path / "case_b2",
        auth_result=True,
    )

    t1 = time.monotonic()
    res_b2 = await download_article_pdf(browser_b2, article_url)  # type: ignore[arg-type]
    elapsed_b2 = time.monotonic() - t1

    assert elapsed_b2 < 2.0
    assert res_b2["success"] is True
    browser_b2.request_human_auth.assert_awaited_once_with("login")
    assert browser_b2.navigated_urls == [article_url, article_url]


@pytest.mark.asyncio
async def test_download_pdf_remote_headless_or_timeout_returns_login_required(
    tmp_path: Path,
) -> None:
    """场景 3：远程无桌面环境或弹窗等待超时（request_human_auth 返回 False），优雅返回 login_required。"""
    article_url = "https://kns.cnki.net/kcms2/article/abstract?v=remote_headless"

    # 3A. notlogged 按钮 + request_human_auth("login") -> False
    notlogged_page = _FakePage(SAMPLE_DETAIL_HTML)
    notlogged_page.pdf_locator = _FakeLocator(
        visible=True, count=1, attr_class="downloadlink notlogged"
    )
    browser_remote = _SequenceBrowser([notlogged_page], download_dir=tmp_path, auth_result=False)

    res = await download_article_pdf(browser_remote, article_url)  # type: ignore[arg-type]

    assert res == {
        "success": False,
        "error": "login_required",
        "message": "当前非校园网环境或尚未具备机构下载权限，请运行 cnki-mcp --auth --carsi 完成高校 CARSI/机构登录",
        "url": article_url,
    }
    browser_remote.request_human_auth.assert_awaited_once_with("login")
    assert browser_remote.navigated_urls == [article_url]

    # 3B. 登录弹窗拦截 + request_human_auth("login") -> False
    popup_page_host = _FakePage(SAMPLE_DETAIL_HTML)
    denied_popup = _FakePopupPage(
        url="https://kns.cnki.net/kcms2/errormsg?code=401",
        body_text="当前账号无下载权限，请使用机构账号登录",
    )

    async def _click_denied_popup(**_kwargs: Any) -> None:
        for handler in list(popup_page_host.listeners.get("popup", [])):
            handler(denied_popup)

    popup_page_host.pdf_locator.click = _click_denied_popup  # type: ignore[method-assign]
    popup_page_host.expect_download = lambda timeout=60_000: _HangingDownloadContext()  # type: ignore[method-assign]

    browser_timeout = _SequenceBrowser([popup_page_host], download_dir=tmp_path, auth_result=False)
    res_popup = await download_article_pdf(browser_timeout, article_url)  # type: ignore[arg-type]

    assert res_popup["success"] is False
    assert res_popup["error"] == "login_required"
    assert res_popup["url"] == article_url
    assert denied_popup.closed is True
    browser_timeout.request_human_auth.assert_awaited_once_with("login")
    assert browser_timeout.navigated_urls == [article_url]


@pytest.mark.asyncio
async def test_download_pdf_silent_ip_login_before_human_popup(tmp_path: Path) -> None:
    """场景 4：校园网过期会话先走无头静默 IP 登录（零弹窗），纯校外静默失败后才升级到 CARSI 扫码弹窗。"""
    article_url = "https://kns.cnki.net/kcms2/article/abstract?v=three_stage_auth"

    # 4A. 校园网/回校节点：首次因过期 Cookie 命中 notlogged -> try_silent_ip_login 返回 True -> 静默重下成功，0 次弹窗
    stale_page = _FakePage(SAMPLE_DETAIL_HTML)
    stale_page.pdf_locator = _FakeLocator(
        visible=True, count=1, attr_class="btn-dlpdf icon-notlogged"
    )
    campus_fresh_page = _FakePage(SAMPLE_DETAIL_HTML)
    campus_fresh_page.pdf_locator = _FakeLocator(visible=True, count=1, attr_class="btn-dlpdf")

    browser_campus = _SequenceBrowser(
        [stale_page, campus_fresh_page],
        download_dir=tmp_path / "campus_ip",
        auth_result=True,
    )
    browser_campus.try_silent_ip_login = AsyncMock(return_value=True)  # type: ignore[attr-defined]

    res_campus = await download_article_pdf(browser_campus, article_url)  # type: ignore[arg-type]
    assert res_campus["success"] is True
    browser_campus.try_silent_ip_login.assert_awaited_once_with(article_url)  # type: ignore[attr-defined]
    assert browser_campus.request_human_auth.await_count == 0
    assert browser_campus.navigated_urls == [article_url, article_url]

    # 4B. 纯校外网络：首次 notlogged -> try_silent_ip_login 返回 False -> 自动唤起 request_human_auth("login") 扫码续传
    off_stale_page = _FakePage(SAMPLE_DETAIL_HTML)
    off_stale_page.pdf_locator = _FakeLocator(
        visible=True, count=1, attr_class="btn-dlpdf icon-notlogged"
    )
    off_authed_page = _FakePage(SAMPLE_DETAIL_HTML)
    off_authed_page.pdf_locator = _FakeLocator(visible=True, count=1, attr_class="btn-dlpdf")

    browser_off = _SequenceBrowser(
        [off_stale_page, off_authed_page],
        download_dir=tmp_path / "off_campus_qr",
        auth_result=True,
    )
    browser_off.try_silent_ip_login = AsyncMock(return_value=False)  # type: ignore[attr-defined]

    res_off = await download_article_pdf(browser_off, article_url)  # type: ignore[arg-type]
    assert res_off["success"] is True
    browser_off.try_silent_ip_login.assert_awaited_once_with(article_url)  # type: ignore[attr-defined]
    browser_off.request_human_auth.assert_awaited_once_with("login")
    assert browser_off.navigated_urls == [article_url, article_url]


# ─────────────────────────────────────────────────────────────
# 7. 来源类别筛选、排序、显式分页与缺失检索字段测试
# ─────────────────────────────────────────────────────────────


def test_normalize_source_categories() -> None:
    from cnki_mcp.papers import normalize_source_categories

    assert normalize_source_categories(None) == []
    assert normalize_source_categories([]) == []
    assert normalize_source_categories(["cssci", "北大核心", "南大核心", "CSCD", "P01"]) == [
        ("CSSCI", "P0209"),
        ("北大核心", "P01"),
        ("CSCD", "P0210"),
    ]
    assert normalize_source_categories("中文核心, sci; EI，WJCI；AMI") == [
        ("北大核心", "P01"),
        ("SCI", "P0201"),
        ("EI", "P0202"),
        ("WJCI", "P12"),
        ("AMI", "P13"),
    ]
    # 未知自定义标签透传且 code 为空
    assert normalize_source_categories(["自定义类别", "自定义类别"]) == [("自定义类别", "")]


def test_normalize_doc_type() -> None:
    from cnki_mcp.papers import normalize_doc_type

    assert normalize_doc_type("") is None
    assert normalize_doc_type(None) is None
    assert normalize_doc_type("journal") == ("学术期刊", "YSTT4HG0")
    assert normalize_doc_type("期刊") == ("学术期刊", "YSTT4HG0")
    assert normalize_doc_type("学位论文") == ("学位论文", "LSTPFY1C")
    assert normalize_doc_type("phd") == ("博士", "RMJLXHZ3")
    assert normalize_doc_type("硕士论文") == ("硕士", "JQIRZIYA")
    assert normalize_doc_type("conference") == ("会议", "JUP3MUPD")

    with pytest.raises(ValueError, match="不支持的文献类型"):
        normalize_doc_type("INVALID_DOC")


def test_normalize_sort_by() -> None:
    from cnki_mcp.papers import normalize_sort_by

    assert normalize_sort_by("") == ""
    assert normalize_sort_by(None) == ""
    assert normalize_sort_by("cf") == "CF"
    assert normalize_sort_by("被引") == "CF"
    assert normalize_sort_by("citations") == "CF"
    assert normalize_sort_by("发表时间") == "PT"
    assert normalize_sort_by("downloads") == "DFR"
    assert normalize_sort_by("相关度") == "FFD"
    assert normalize_sort_by("综合") == "ZH"

    with pytest.raises(ValueError, match="不支持的排序方式"):
        normalize_sort_by("INVALID")


def test_parse_search_pagination() -> None:
    from cnki_mcp.papers import parse_search_pagination

    html = """
    <div>
      <span class="pagerTitleCell"><span>共找到</span><em>122,483</em><span>条结果</span></span>
      <span class="countPageMark" data-pagenum="300">3/300</span>
    </div>
    """
    assert parse_search_pagination(html) == {
        "total_hits": 122483,
        "current_page": 3,
        "page_count": 300,
    }

    wan_html = """
    <div>
      <span class="pagerTitleCell">共找到 1.41万 条结果</span>
      <span class="countPageMark" data-pagenum="50"></span>
    </div>
    """
    assert parse_search_pagination(wan_html) == {
        "total_hits": 14100,
        "current_page": None,
        "page_count": 50,
    }

    assert parse_search_pagination("") == {
        "total_hits": None,
        "current_page": None,
        "page_count": None,
    }


@pytest.mark.asyncio
async def test_search_papers_explicit_fields_categories_sort_and_pagination() -> None:
    from unittest.mock import MagicMock, patch

    import cnki_mcp.papers as papers_mod

    mock_browser = MagicMock(name="browser")
    html_with_pager = (
        '<span class="pagerTitleCell"><span>共找到</span><em>8,857</em><span>条结果</span></span>'
        '<span class="countPageMark" data-pagenum="300">2/300</span>' + SAMPLE_SEARCH_HTML
    )
    fake_exec = AsyncMock(
        return_value=(
            html_with_pager,
            [],
            "学术期刊",
            ["CSSCI", "北大核心"],
            "CF",
            {"total_hits": 8857, "current_page": 2, "page_count": 300},
            False,
        )
    )

    with patch.object(papers_mod, "_execute_professional_search", fake_exec):
        res = await search_papers(
            mock_browser,
            query="人工智能",
            first_author="张三",
            corresponding_author="李四",
            classification="G434",
            min_citations=20,
            doc_type="journal",
            source_categories=["CSSCI", "北大核心"],
            sort_by="被引",
            page=2,
            max_results=10,
        )

    assert "FI = '张三'" in res["expression"]
    assert "RP = '李四'" in res["expression"]
    assert "CLC %= 'G434'" in res["expression"]
    assert "CF >= 20" in res["expression"]
    assert res["doc_type"] == "学术期刊"
    assert res["source_categories"] == ["CSSCI", "北大核心"]
    assert res["sort_by"] == "CF"
    assert res["total_hits"] == 8857
    assert res["page"] == 2
    assert res["page_count"] == 300
    assert res["truncated"] is False
    assert res["total_results"] == res["count"] == 6

    _, kwargs = fake_exec.await_args
    assert kwargs["doc_type"] == ("学术期刊", "YSTT4HG0")
    assert kwargs["source_categories"] == [("CSSCI", "P0209"), ("北大核心", "P01")]
    assert kwargs["sort_by"] == "CF"
    assert kwargs["page"] == 2

    # 非法文献类型与排序值应返回结构化错误且不触发浏览器检索
    bad_doc = await search_papers(mock_browser, query="人工智能", doc_type="UNKNOWN")
    assert bad_doc["error"] == "invalid_doc_type"
    assert bad_doc["count"] == 0

    bad_sort = await search_papers(mock_browser, query="人工智能", sort_by="WRONG")
    assert bad_sort["error"] == "invalid_sort_by"
    assert bad_sort["count"] == 0

    bad_pro = await search_professional(mock_browser, expression="SU %= 'AI'", sort_by="WRONG")
    assert bad_pro["error"] == "invalid_sort_by"
    assert bad_pro["count"] == 0


@pytest.mark.asyncio
async def test_apply_sort_by_skips_click_when_already_active(tmp_path: Path) -> None:
    from cnki_mcp.papers import _apply_sort_by

    active_loc = _FakeLocator(visible=True, count=1, attr_class="DESC cur")
    active_loc.click = AsyncMock()  # type: ignore[method-assign]
    inactive_loc = _FakeLocator(visible=True, count=1, attr_class="DESC")
    inactive_loc.click = AsyncMock()  # type: ignore[method-assign]

    class _SortPage(_FakePage):
        def __init__(self, loc: _FakeLocator) -> None:
            super().__init__(SAMPLE_SEARCH_HTML)
            self._sort_loc = loc

        def locator(self, selector: str) -> _FakeLocator:
            if "#orderList" in selector:
                return self._sort_loc
            return super().locator(selector)

    active_page = _SortPage(active_loc)
    browser = _FakeBrowser(active_page, download_dir=tmp_path)
    assert await _apply_sort_by(browser, active_page, "PT") == "PT"  # type: ignore[arg-type]
    active_loc.click.assert_not_awaited()

    inactive_page = _SortPage(inactive_loc)
    browser2 = _FakeBrowser(inactive_page, download_dir=tmp_path)
    assert await _apply_sort_by(browser2, inactive_page, "CF") == "CF"  # type: ignore[arg-type]
    inactive_loc.click.assert_awaited_once()


@pytest.mark.asyncio
async def test_paginate_results_out_of_range_page_and_truncation(tmp_path: Path) -> None:
    from cnki_mcp.papers import _paginate_results

    two_page_html = (
        '<span class="pagerTitleCell"><em>35</em></span>'
        '<span class="countPageMark" data-pagenum="2">1/2</span>' + SAMPLE_SEARCH_HTML
    )
    page_oor = _FakePage(two_page_html)
    browser_oor = _FakeBrowser(page_oor, download_dir=tmp_path)
    html_oor, pag_oor, trunc_oor = await _paginate_results(
        browser_oor,  # type: ignore[arg-type]
        page_oor,  # type: ignore[arg-type]
        max_results=20,
        start_page=5,
    )
    assert html_oor == ""
    assert pag_oor == {"total_hits": 35, "current_page": 5, "page_count": 2}
    assert trunc_oor is False

    # 当请求条数大于单页返回且已达 max_pages 上限（且还有后续页）时 truncated=True
    many_page_html = (
        '<span class="pagerTitleCell"><em>500</em></span>'
        '<span class="countPageMark" data-pagenum="25">1/25</span>' + SAMPLE_SEARCH_HTML
    )
    page_trunc = _FakePage(many_page_html)
    browser_trunc = _FakeBrowser(page_trunc, download_dir=tmp_path)
    # SAMPLE_SEARCH_HTML 仅有 2 条，请求 max_results=20 => base_pages=1, max_pages=1；
    # 1 < 25 且 len(final_items)=2 < 20 => truncated=True
    _, pag_trunc, trunc_flag = await _paginate_results(
        browser_trunc,  # type: ignore[arg-type]
        page_trunc,  # type: ignore[arg-type]
        max_results=20,
        start_page=1,
    )
    assert pag_trunc == {"total_hits": 500, "current_page": 1, "page_count": 25}
    assert trunc_flag is True
