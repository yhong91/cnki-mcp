"""Unit tests for CNKI MCP Server tool schemas, dispatching, error handling, and CLI."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.types import CallToolRequest, CallToolRequestParams, ListToolsRequest

from cnki_mcp import __version__, server
from cnki_mcp.browser import CaptchaRequiredError, LoginRequiredError

EXPECTED_TOOLS_WITH_REQUIRED: dict[str, list[str]] = {
    "cnki_journal_search": ["query"],
    "cnki_journal_detail": ["journal"],
    "cnki_journal_toc": ["journal"],
    "cnki_journal_opml": ["journals"],
    "cnki_search": ["query"],
    "cnki_professional_search": ["expression"],
    "cnki_syntax_guide": [],
    "cnki_get_article": ["url"],
    "cnki_search_with_abstracts": ["query"],
    "cnki_get_citations": ["url"],
    "cnki_download": ["url"],
    "cnki_export_citations": [],
    "cnki_save_to_library": ["target"],
    "cnki_status": [],
}


async def test_list_tools_names_and_required_fields() -> None:
    """Verify all 14 tools are registered with exact names, descriptions, and required fields."""
    tools = await server.list_tools()
    assert len(tools) == 14

    tool_map = {t.name: t for t in tools}
    assert list(tool_map.keys()) == list(EXPECTED_TOOLS_WITH_REQUIRED.keys())

    for name, expected_req in EXPECTED_TOOLS_WITH_REQUIRED.items():
        tool = tool_map[name]
        assert tool.description and len(tool.description.strip()) > 10
        schema = tool.inputSchema
        assert schema["type"] == "object"
        assert "properties" in schema
        actual_req = schema.get("required", [])
        assert actual_req == expected_req, f"Mismatch on required fields for {name}"

    # Verify key domain schema details
    toc_props = tool_map["cnki_journal_toc"].inputSchema["properties"]
    assert toc_props["year"]["type"] == ["integer", "string"]
    assert toc_props["issues"]["type"] == "array"
    assert toc_props["all_issues_in_year"]["default"] is False
    assert toc_props["download_toc_pdf"]["default"] is False

    opml_props = tool_map["cnki_journal_opml"].inputSchema["properties"]
    assert opml_props["journals"]["type"] == "array"
    assert opml_props["journals"]["items"] == {"type": "string"}
    assert opml_props["title"]["type"] == "string"
    assert opml_props["title"]["default"] == "CNKI 期刊订阅"
    assert opml_props["output_path"]["type"] == "string"

    search_props = tool_map["cnki_search"].inputSchema["properties"]
    assert "source" in search_props
    assert search_props["exact_source"]["default"] is False
    for key in (
        "first_author",
        "corresponding_author",
        "classification",
        "min_citations",
        "doc_type",
        "source_categories",
        "sort_by",
        "page",
    ):
        assert key in search_props
    assert search_props["sort_by"]["enum"] == ["FFD", "PT", "CF", "DFR", "ZH"]
    assert search_props["page"]["default"] == 1

    pro_props = tool_map["cnki_professional_search"].inputSchema["properties"]
    assert "doc_type" in pro_props
    assert "source_categories" in pro_props
    assert pro_props["sort_by"]["enum"] == ["FFD", "PT", "CF", "DFR", "ZH"]
    assert pro_props["page"]["default"] == 1

    abs_props = tool_map["cnki_search_with_abstracts"].inputSchema["properties"]
    assert abs_props["mode"]["default"] == "basic"
    assert "source" in abs_props
    assert "exact_source" in abs_props
    for key in (
        "first_author",
        "corresponding_author",
        "classification",
        "min_citations",
        "doc_type",
        "source_categories",
        "sort_by",
        "page",
    ):
        assert key in abs_props

    save_props = tool_map["cnki_save_to_library"].inputSchema["properties"]
    assert save_props["target"]["enum"] == ["zotero", "agentero"]
    assert "export_ids" in save_props
    assert "pdf_paths" in save_props
    assert "vault" in save_props

    export_props = tool_map["cnki_export_citations"].inputSchema["properties"]
    assert export_props["export_ids"]["type"] == "array"
    assert export_props["export_ids"]["items"] == {"type": "string"}
    assert export_props["urls"]["type"] == "array"
    assert export_props["urls"]["items"] == {"type": "string"}

    # Verify updated descriptions for journal detail/toc/opml, professional search, article detail, abstracts, and export
    detail_desc = tool_map["cnki_journal_detail"].description
    assert "permanent_url" in detail_desc
    assert "rss_url" in detail_desc
    assert "RSS 2.0" in detail_desc

    opml_desc = tool_map["cnki_journal_opml"].description
    assert "permanent_url" in opml_desc
    assert "rss_url" in opml_desc
    assert "RSS 2.0" in opml_desc
    assert "OPML 2.0" in opml_desc
    assert "Folo" in opml_desc

    pro_desc = tool_map["cnki_professional_search"].description
    assert "YE BETWEEN (2020, 2025)" in pro_desc
    assert "YE BETWEEN ('2020'" not in pro_desc

    art_desc = tool_map["cnki_get_article"].description
    assert "永久链接" in art_desc
    assert "卷期页码" in art_desc
    assert "GB/T 7714" in art_desc
    assert "导师" in art_desc

    abs_desc = tool_map["cnki_search_with_abstracts"].description
    assert "basic" in abs_desc
    assert "GB/T 7714" in abs_desc

    exp_desc = tool_map["cnki_export_citations"].description
    assert "GB/T 7714" in exp_desc
    assert "EndNote" in exp_desc

    toc_desc = tool_map["cnki_journal_toc"].description
    assert "permanent_url" in toc_desc
    assert "rss_url" in toc_desc
    assert "RSS 2.0" in toc_desc
    assert "校园网" in toc_desc
    assert "CARSI" in toc_desc
    assert "cnki-mcp --auth --carsi" in toc_desc

    dl_desc = tool_map["cnki_download"].description
    assert "校园网" in dl_desc
    assert "CARSI" in dl_desc
    assert "cnki-mcp --auth --carsi" in dl_desc

    status_props = tool_map["cnki_status"].inputSchema["properties"]
    assert status_props["probe"]["type"] == "boolean"
    assert status_props["probe"]["default"] is False
    status_desc = tool_map["cnki_status"].description
    assert "校园网" in status_desc
    assert "probe" in status_desc


async def test_dispatch_cnki_journal_search() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {
        "query": "教育研究",
        "count": 1,
        "exact_match_found": True,
        "results": [{"name": "教育研究"}],
    }

    with (
        patch.object(
            server, "get_browser", new=AsyncMock(return_value=mock_browser)
        ) as mock_get_browser,
        patch.object(server, "search_journals", new=AsyncMock(return_value=expected)) as mock_fn,
    ):
        res = await server.call_tool(
            "cnki_journal_search",
            {"query": "教育研究", "search_type": "title", "exact": True, "max_results": 5},
        )

    mock_get_browser.assert_awaited_once()
    mock_fn.assert_awaited_once_with(
        mock_browser,
        query="教育研究",
        search_type="title",
        exact=True,
        max_results=5,
    )
    assert json.loads(res[0].text) == expected


async def test_dispatch_cnki_journal_detail() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {"name_cn": "高等教育研究", "issn": "1000-4203", "indexed_in": ["CSSCI", "北大核心"]}

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(server, "get_journal_detail", new=AsyncMock(return_value=expected)) as mock_fn,
    ):
        res = await server.call_tool("cnki_journal_detail", {"journal": "高等教育研究"})

    mock_fn.assert_awaited_once_with(mock_browser, journal="高等教育研究")
    assert json.loads(res[0].text) == expected


async def test_dispatch_cnki_journal_toc_single_and_multi() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {"journal_name": "古汉语研究", "year": "2025", "issue_count": 2, "total_papers": 24}

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(server, "get_journal_toc", new=AsyncMock(return_value=expected)) as mock_fn,
    ):
        res = await server.call_tool(
            "cnki_journal_toc",
            {
                "journal": "古汉语研究",
                "year": 2025,
                "issues": ["01", "02"],
                "all_issues_in_year": False,
                "download_toc_pdf": True,
            },
        )

    mock_fn.assert_awaited_once_with(
        mock_browser,
        journal="古汉语研究",
        year=2025,
        issue=None,
        issues=["01", "02"],
        all_issues_in_year=False,
        download_toc_pdf=True,
    )
    assert json.loads(res[0].text) == expected


async def test_dispatch_cnki_journal_opml() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {
        "title": "CNKI 期刊订阅",
        "count": 2,
        "items": [
            {
                "name_cn": "教育研究",
                "baseid": "JYYJ",
                "permanent_url": "https://navi.cnki.net/knavi/journals/JYYJ/detail?uniplatform=NZKPT",
                "rss_url": "https://rss.cnki.net/knavi/rss/JYYJ?pcode=CJFD,CCJD",
            },
            {
                "name_cn": "古汉语研究",
                "baseid": "GHYY",
                "permanent_url": "https://navi.cnki.net/knavi/journals/GHYY/detail?uniplatform=NZKPT",
                "rss_url": "https://rss.cnki.net/knavi/rss/GHYY?pcode=CJFD,CCJD",
            },
        ],
        "unresolved": [],
        "opml": '<?xml version="1.0" encoding="UTF-8"?><opml version="2.0"></opml>',
        "output_path": None,
    }

    with (
        patch.object(
            server, "get_browser", new=AsyncMock(return_value=mock_browser)
        ) as mock_get_browser,
        patch.object(
            server, "export_journals_opml", new=AsyncMock(return_value=expected)
        ) as mock_fn,
    ):
        res_default = await server.call_tool(
            "cnki_journal_opml",
            {"journals": [" 教育研究 ", "古汉语研究", "   "]},
        )
        mock_get_browser.assert_awaited_once()
        mock_fn.assert_awaited_once_with(
            mock_browser,
            journals=["教育研究", "古汉语研究"],
            title="CNKI 期刊订阅",
            output_path=None,
        )
        assert json.loads(res_default[0].text) == expected

        mock_fn.reset_mock()
        res_custom = await server.call_tool(
            "cnki_journal_opml",
            {
                "journals": ["教育研究"],
                "title": " 语言学与教育核心刊 ",
                "output_path": " /tmp/cnki-sub.opml ",
            },
        )
        mock_fn.assert_awaited_once_with(
            mock_browser,
            journals=["教育研究"],
            title="语言学与教育核心刊",
            output_path="/tmp/cnki-sub.opml",
        )
        assert json.loads(res_custom[0].text) == expected


async def test_dispatch_cnki_journal_opml_validation_errors() -> None:
    with patch.object(server, "get_browser", new=AsyncMock()) as mock_get_browser:
        missing_res = await server.call_tool("cnki_journal_opml", {})
        empty_res = await server.call_tool("cnki_journal_opml", {"journals": []})
        blank_res = await server.call_tool("cnki_journal_opml", {"journals": ["", "   "]})
        non_list_res = await server.call_tool("cnki_journal_opml", {"journals": "教育研究"})

    mock_get_browser.assert_not_awaited()
    for res in (missing_res, empty_res, blank_res, non_list_res):
        payload = json.loads(res[0].text)
        assert payload["error"] == "invalid_arguments"
        assert payload["tool"] == "cnki_journal_opml"


async def test_dispatch_cnki_search_with_exact_source() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {"expression": "SU %= '汉字' AND LY = '教育研究'", "total_results": 3, "results": []}

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(server, "search_papers", new=AsyncMock(return_value=expected)) as mock_fn,
    ):
        res = await server.call_tool(
            "cnki_search",
            {
                "query": "汉字",
                "author": "张三",
                "first_author": "李一",
                "corresponding_author": "王通",
                "organization": "示例大学",
                "keyword": "字形",
                "source": "教育研究",
                "exact_source": True,
                "year_from": 2020,
                "year_to": 2025,
                "fund": "国家社科基金",
                "classification": "G434",
                "min_citations": 10,
                "field": "SU",
                "max_results": 15,
                "doc_type": "学术期刊",
                "source_categories": ["CSSCI", "北大核心"],
                "sort_by": "CF",
                "page": 2,
            },
        )

    mock_fn.assert_awaited_once_with(
        mock_browser,
        query="汉字",
        author="张三",
        first_author="李一",
        corresponding_author="王通",
        organization="示例大学",
        keyword="字形",
        source="教育研究",
        exact_source=True,
        year_from=2020,
        year_to=2025,
        fund="国家社科基金",
        classification="G434",
        min_citations=10,
        field="SU",
        max_results=15,
        doc_type="学术期刊",
        source_categories=["CSSCI", "北大核心"],
        sort_by="CF",
        page=2,
    )
    assert json.loads(res[0].text) == expected


async def test_dispatch_cnki_professional_search() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {"expression": "LY = '古汉语研究'", "total_results": 10, "results": []}

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(
            server, "search_professional", new=AsyncMock(return_value=expected)
        ) as mock_fn,
    ):
        res = await server.call_tool(
            "cnki_professional_search",
            {
                "expression": "LY = '古汉语研究'",
                "max_results": 10,
                "doc_type": "学位论文",
                "source_categories": ["CSSCI"],
                "sort_by": "DFR",
                "page": 3,
            },
        )

    mock_fn.assert_awaited_once_with(
        mock_browser,
        expression="LY = '古汉语研究'",
        max_results=10,
        doc_type="学位论文",
        source_categories=["CSSCI"],
        sort_by="DFR",
        page=3,
    )
    assert json.loads(res[0].text) == expected


async def test_dispatch_cnki_syntax_guide_no_browser_needed() -> None:
    with patch.object(server, "get_browser", new=AsyncMock()) as mock_get_browser:
        res = await server.call_tool("cnki_syntax_guide", {})

    mock_get_browser.assert_not_awaited()
    data = json.loads(res[0].text)
    assert "field_codes" in data
    assert "LY" in data["field_codes"]


async def test_dispatch_cnki_status_default_and_probe() -> None:
    expected_cached = {
        "probed": False,
        "campus_ip_authorized": None,
        "network_mode": "authenticated_cached",
        "logged_in": True,
        "institution": "示例大学",
    }
    expected_probed = {
        "probed": True,
        "campus_ip_authorized": True,
        "network_mode": "campus_ip",
        "logged_in": True,
        "institution": "示例大学",
    }
    with (
        patch.object(server, "get_browser", new=AsyncMock()) as mock_get_browser,
        patch.object(
            server,
            "get_cnki_status",
            new=AsyncMock(side_effect=[expected_cached, expected_probed]),
        ) as mock_status,
    ):
        res_default = await server.call_tool("cnki_status", {})
        res_probe = await server.call_tool("cnki_status", {"probe": True})

    mock_get_browser.assert_not_awaited()
    assert mock_status.await_args_list[0].kwargs == {"probe": False}
    assert mock_status.await_args_list[1].kwargs == {"probe": True}
    assert json.loads(res_default[0].text) == expected_cached
    assert json.loads(res_probe[0].text) == expected_probed


async def test_dispatch_cnki_get_article() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {"title": "测试论文", "abstract": "摘要内容", "citations": []}
    article_url = "https://kns.cnki.net/kcms2/article/abstract?v=123"

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(server, "get_article_detail", new=AsyncMock(return_value=expected)) as mock_fn,
    ):
        res = await server.call_tool(
            "cnki_get_article",
            {"url": article_url, "include_citations": True},
        )

    mock_fn.assert_awaited_once_with(mock_browser, url=article_url, include_citations=True)
    assert json.loads(res[0].text) == expected


async def test_dispatch_cnki_search_with_abstracts() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {"mode": "basic", "abstracts_fetched": 2, "results": []}

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(
            server, "search_papers_with_abstracts", new=AsyncMock(return_value=expected)
        ) as mock_fn,
    ):
        res = await server.call_tool(
            "cnki_search_with_abstracts",
            {"query": "汉字教学", "source": "教育研究", "exact_source": True},
        )

    mock_fn.assert_awaited_once_with(
        mock_browser,
        query="汉字教学",
        mode="basic",
        author="",
        first_author="",
        corresponding_author="",
        organization="",
        keyword="",
        source="教育研究",
        exact_source=True,
        year_from=None,
        year_to=None,
        fund="",
        classification="",
        min_citations=None,
        field="SU",
        max_results=10,
        doc_type="",
        source_categories=None,
        sort_by="",
        page=1,
    )
    assert json.loads(res[0].text) == expected


async def test_dispatch_cnki_get_citations() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {"references": [{"title": "参考文献1"}], "citations": []}
    article_url = "https://kns.cnki.net/kcms2/article/abstract?v=456"

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(
            server, "get_article_citations", new=AsyncMock(return_value=expected)
        ) as mock_fn,
    ):
        res = await server.call_tool(
            "cnki_get_citations",
            {"url": article_url, "tabs": ["references"]},
        )

    mock_fn.assert_awaited_once_with(mock_browser, url=article_url, tabs=["references"])
    assert json.loads(res[0].text) == expected


async def test_dispatch_cnki_download() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {"success": True, "path": "/tmp/paper.pdf", "filename": "paper.pdf", "size": 102400}
    article_url = "https://kns.cnki.net/kcms2/article/abstract?v=789"

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(
            server, "download_article_pdf", new=AsyncMock(return_value=expected)
        ) as mock_fn,
    ):
        res = await server.call_tool("cnki_download", {"url": article_url})

    mock_fn.assert_awaited_once_with(mock_browser, url=article_url)
    assert json.loads(res[0].text) == expected


async def test_dispatch_cnki_export_citations_export_ids_and_urls() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {
        "count": 2,
        "gbt7714": ["[1] 张华. 论课程核心素养[J]. 教育研究, 2016."],
        "endnote": ["%0 Journal Article\n%T 论课程核心素养"],
        "records": [{"title": "论课程核心素养"}],
    }

    with (
        patch.object(
            server, "get_browser", new=AsyncMock(return_value=mock_browser)
        ) as mock_get_browser,
        patch.object(server, "export_citations", new=AsyncMock(return_value=expected)) as mock_fn,
    ):
        res_ids = await server.call_tool(
            "cnki_export_citations",
            {"export_ids": [" id_1 ", "id_2", "   "]},
        )
        mock_get_browser.assert_awaited_once()
        mock_fn.assert_awaited_once_with(
            mock_browser, export_ids=["id_1", "id_2"], urls=None, output_path=None
        )
        assert json.loads(res_ids[0].text) == expected

        mock_fn.reset_mock()
        res_urls = await server.call_tool(
            "cnki_export_citations",
            {
                "urls": [" https://kns.cnki.net/kcms2/article/abstract?v=abc "],
                "output_path": " /tmp/out.ris ",
            },
        )
        mock_fn.assert_awaited_once_with(
            mock_browser,
            export_ids=None,
            urls=["https://kns.cnki.net/kcms2/article/abstract?v=abc"],
            output_path="/tmp/out.ris",
        )
        assert json.loads(res_urls[0].text) == expected

        mock_fn.reset_mock()
        res_both = await server.call_tool(
            "cnki_export_citations",
            {
                "export_ids": ["id_1"],
                "urls": ["https://kns.cnki.net/kcms2/article/abstract?v=abc"],
            },
        )
        mock_fn.assert_awaited_once_with(
            mock_browser,
            export_ids=["id_1"],
            urls=["https://kns.cnki.net/kcms2/article/abstract?v=abc"],
            output_path=None,
        )
        assert json.loads(res_both[0].text) == expected


async def test_dispatch_cnki_save_to_library() -> None:
    mock_browser = MagicMock(name="browser")
    expected = {"success": True, "target": "agentero", "count": 1}

    with (
        patch.object(
            server, "get_browser", new=AsyncMock(return_value=mock_browser)
        ) as mock_get_browser,
        patch.object(server, "save_to_library", new=AsyncMock(return_value=expected)) as mock_fn,
    ):
        res = await server.call_tool(
            "cnki_save_to_library",
            {
                "target": "agentero",
                "export_ids": ["ENC_1"],
                "vault": "/tmp/vault",
                "into": "papers/cnki",
            },
        )
        mock_get_browser.assert_awaited_once()
        mock_fn.assert_awaited_once_with(
            mock_browser,
            target="agentero",
            export_ids=["ENC_1"],
            urls=None,
            pdf_paths=None,
            vault="/tmp/vault",
            into="papers/cnki",
        )
        assert json.loads(res[0].text) == expected

        # PDF-only Agentero import should not launch browser
        mock_get_browser.reset_mock()
        mock_fn.reset_mock()
        await server.call_tool(
            "cnki_save_to_library",
            {"target": "agentero", "pdf_paths": ["/tmp/a.pdf"]},
        )
        mock_get_browser.assert_not_awaited()
        mock_fn.assert_awaited_once_with(
            None,
            target="agentero",
            export_ids=None,
            urls=None,
            pdf_paths=["/tmp/a.pdf"],
            vault=None,
            into="papers",
        )


async def test_dispatch_cnki_export_citations_validation_errors() -> None:
    with patch.object(server, "get_browser", new=AsyncMock()) as mock_get_browser:
        empty_res = await server.call_tool("cnki_export_citations", {})
        blank_res = await server.call_tool(
            "cnki_export_citations",
            {"export_ids": ["", "   "], "urls": []},
        )
        bad_ids_res = await server.call_tool(
            "cnki_export_citations",
            {"export_ids": "not-a-list"},
        )
        bad_urls_res = await server.call_tool(
            "cnki_export_citations",
            {"urls": "not-a-list"},
        )

    mock_get_browser.assert_not_awaited()
    for res in (empty_res, blank_res, bad_ids_res, bad_urls_res):
        payload = json.loads(res[0].text)
        assert payload["error"] == "invalid_arguments"
        assert payload["tool"] == "cnki_export_citations"


async def test_captcha_required_error_structured_response() -> None:
    """Verify CaptchaRequiredError returns exact structured JSON contract."""
    mock_browser = MagicMock(name="browser")
    captcha_err = CaptchaRequiredError("CNKI 触发安全验证")

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(server, "get_journal_toc", new=AsyncMock(side_effect=captcha_err)),
    ):
        res = await server.call_tool(
            "cnki_journal_toc", {"journal": "教育研究", "year": 2025, "issue": "1"}
        )

    payload = json.loads(res[0].text)
    assert payload == {
        "error": "captcha_required",
        "tool": "cnki_journal_toc",
        "message": "CNKI 触发安全验证",
        "hint": "请在终端运行 cnki-mcp --auth 或设置 CNKI_HEADED=1 完成一次滑块验证",
    }


async def test_login_required_error_structured_response() -> None:
    """Verify LoginRequiredError returns exact structured JSON contract."""
    mock_browser = MagicMock(name="browser")
    login_err = LoginRequiredError("当前非校园网环境且未登录机构账号")

    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(server, "download_article_pdf", new=AsyncMock(side_effect=login_err)),
    ):
        res = await server.call_tool(
            "cnki_download",
            {"url": "https://kns.cnki.net/kcms2/article/abstract?v=123"},
        )

    payload = json.loads(res[0].text)
    assert payload == {
        "error": "login_required",
        "tool": "cnki_download",
        "message": "当前非校园网环境且未登录机构账号",
        "hint": "可运行 cnki-mcp --auth --carsi 完成高校校外认证",
    }


async def test_generic_exception_and_unknown_tool_handling() -> None:
    mock_browser = MagicMock(name="browser")
    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(
            server, "get_journal_detail", new=AsyncMock(side_effect=RuntimeError("network timeout"))
        ),
    ):
        err_res = await server.call_tool("cnki_journal_detail", {"journal": "教育研究"})

    err_payload = json.loads(err_res[0].text)
    assert err_payload["error"] == "RuntimeError"
    assert err_payload["tool"] == "cnki_journal_detail"
    assert "network timeout" in err_payload["message"]

    unknown_res = await server.call_tool("cnki_nonexistent", {})
    unknown_payload = json.loads(unknown_res[0].text)
    assert unknown_payload["error"] == "unknown_tool"
    assert unknown_payload["tool"] == "cnki_nonexistent"


async def test_mcp_protocol_request_handlers_validate_schema() -> None:
    """Verify MCP Server JSON-RPC request handlers accept all 14 tools including cnki_save_to_library and cnki_status."""
    list_handler = server.app.request_handlers[ListToolsRequest]
    list_result = await list_handler(ListToolsRequest(method="tools/list"))
    assert len(list_result.root.tools) == 14

    call_handler = server.app.request_handlers[CallToolRequest]
    mock_browser = MagicMock(name="browser")
    with (
        patch.object(server, "get_browser", new=AsyncMock(return_value=mock_browser)),
        patch.object(server, "get_journal_toc", new=AsyncMock(return_value={"ok": True})),
        patch.object(
            server,
            "export_journals_opml",
            new=AsyncMock(return_value={"count": 1, "opml": "<opml/>"}),
        ),
        patch.object(
            server, "export_citations", new=AsyncMock(return_value={"count": 1, "gbt7714": ["ref"]})
        ),
    ):
        res_int = await call_handler(
            CallToolRequest(
                method="tools/call",
                params=CallToolRequestParams(
                    name="cnki_journal_toc",
                    arguments={"journal": "教育研究", "year": 2025, "issue": "01"},
                ),
            )
        )
        res_str = await call_handler(
            CallToolRequest(
                method="tools/call",
                params=CallToolRequestParams(
                    name="cnki_journal_toc",
                    arguments={"journal": "教育研究", "year": "2025", "issue": "No.01"},
                ),
            )
        )
        res_opml = await call_handler(
            CallToolRequest(
                method="tools/call",
                params=CallToolRequestParams(
                    name="cnki_journal_opml",
                    arguments={"journals": ["教育研究", "古汉语研究"], "title": "测试订阅"},
                ),
            )
        )
        res_export = await call_handler(
            CallToolRequest(
                method="tools/call",
                params=CallToolRequestParams(
                    name="cnki_export_citations",
                    arguments={"export_ids": ["enc_id_1"]},
                ),
            )
        )
    assert res_int.root.isError is False
    assert res_str.root.isError is False
    assert res_opml.root.isError is False
    assert res_export.root.isError is False


def test_cli_version_and_auth(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        server.run(["--version"])
    assert exc_info.value.code == 0
    assert __version__ in capsys.readouterr().out

    mock_auth = AsyncMock(return_value={"success": True, "url": "https://kns.cnki.net"})
    mock_browser_instance = MagicMock()
    mock_browser_instance.interactive_auth = mock_auth

    with patch.object(server, "CNKIBrowser", return_value=mock_browser_instance) as mock_cls:
        server.run(["--auth", "--url", "https://kns.cnki.net"])

    created_cfg = mock_cls.call_args.args[0]
    assert created_cfg.headless is False
    mock_auth.assert_awaited_once_with(start_url="https://kns.cnki.net", carsi=False)
    out = json.loads(capsys.readouterr().out)
    assert out["success"] is True


def test_cli_auth_carsi_forwarding(capsys: pytest.CaptureFixture[str]) -> None:
    mock_auth = AsyncMock(return_value={"success": True, "url": "https://fsso.cnki.net/"})
    mock_browser_instance = MagicMock()
    mock_browser_instance.interactive_auth = mock_auth

    with patch.object(server, "CNKIBrowser", return_value=mock_browser_instance) as mock_cls:
        server.run(["--auth", "--carsi"])

    created_cfg = mock_cls.call_args.args[0]
    assert created_cfg.headless is False
    mock_auth.assert_awaited_once_with(start_url=None, carsi=True)
    out = json.loads(capsys.readouterr().out)
    assert out["success"] is True
    assert out["url"] == "https://fsso.cnki.net/"

    mock_auth.reset_mock()
    with patch.object(server, "CNKIBrowser", return_value=mock_browser_instance):
        server.run(["--auth"])
    mock_auth.assert_awaited_once_with(start_url=None, carsi=False)

    mock_auth.reset_mock()
    with patch.object(server, "CNKIBrowser", return_value=mock_browser_instance):
        server.run(["--auth", "--carsi", "--url", "https://fsso.cnki.net/custom"])
    mock_auth.assert_awaited_once_with(start_url="https://fsso.cnki.net/custom", carsi=True)
    capsys.readouterr()
