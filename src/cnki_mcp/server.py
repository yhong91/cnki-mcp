"""CNKI MCP Server 入口、工具 Schema 定义与 CLI 命令封装。

提供 14 个知网（CNKI）学术服务工具：
- 期刊导航、期次目录与 RSS 订阅工具：
  1. cnki_journal_search: 按刊名/ISSN/CN/主办单位检索期刊（支持精确防串刊）
  2. cnki_journal_detail: 获取期刊详情、永久期刊主页（permanent_url）、官方免登录 RSS 2.0 订阅源（rss_url）、核心收录标签、影响因子与全部可用年期列表
  3. cnki_journal_toc: 按期刊详情页 URL 或精确刊名获取最新期/单期/多期/全年论文目录、永久期刊主页、RSS 2.0 订阅源及原版目录 PDF
  4. cnki_journal_opml: 批量获取多本期刊的永久主页与官方免登录 RSS 2.0 订阅源，生成标准 OPML 2.0 订阅文件
- 论文检索与文献获取工具：
  5. cnki_search: 文献检索（支持自然语言修饰、多字段筛选与精确文献来源过滤，返回 export_id）
  6. cnki_professional_search: CNKI 专业检索表达式搜索
  7. cnki_syntax_guide: 获取 CNKI 专业检索语法参考
  8. cnki_get_article: 获取单篇论文详情（支持永久链接、卷期页码、GB/T 7714 引文及硕博论文导师/专业字段）
  9. cnki_search_with_abstracts: 文献检索并批量附带摘要关键词/GB/T 7714 引文或完整引文网络
  10. cnki_get_citations: 获取论文参考文献与引证文献网络
  11. cnki_download: 下载论文全文 PDF
  12. cnki_export_citations: 批量导出文献 GB/T 7714 国标参考文献文本、EndNote、标准 RIS 题录及结构化元数据
  13. cnki_save_to_library: 批量推送知网文献及可选本地 PDF 至 Zotero（本地 Connector API）或 Agentero（CLI）
- 网络与认证状态诊断工具：
  14. cnki_status: 查看知网视角下的当前网络出口、校园网 IP 机构权限与登录会话状态
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from collections.abc import Sequence
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

from . import __version__
from .browser import (
    CARSI_AUTH_URL,
    DEFAULT_AUTH_URL,
    CaptchaRequiredError,
    CNKIBrowser,
    LoginRequiredError,
    close_browser,
    get_browser,
    get_cnki_status,
)
from .config import BrowserConfig
from .journal import (
    export_journals_opml,
    get_journal_detail,
    get_journal_toc,
    search_journals,
)
from .papers import (
    download_article_pdf,
    export_citations,
    get_article_citations,
    get_article_detail,
    save_to_library,
    search_papers,
    search_papers_with_abstracts,
    search_professional,
)
from .query_builder import SYNTAX_GUIDE

logger = logging.getLogger(__name__)

CAPTCHA_HINT = "请在终端运行 cnki-mcp --auth 或设置 CNKI_HEADED=1 完成一次滑块验证"
LOGIN_HINT = "可运行 cnki-mcp --auth --carsi 完成高校校外认证"

app = Server("cnki-mcp", version=__version__)


def _json_text(payload: Any) -> list[TextContent]:
    """Serialize payload as formatted UTF-8 JSON TextContent list."""
    return [
        TextContent(
            type="text",
            text=json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        )
    ]


@app.list_tools()
async def list_tools() -> list[Tool]:
    """Return all 14 registered CNKI MCP tools."""
    return [
        Tool(
            name="cnki_journal_search",
            description=(
                "在知网出版物导航（navi.cnki.net）按刊名、ISSN、CN 号或主办单位检索期刊。"
                "刊名精确匹配项会自动排在最前；设置 exact=True 可仅返回精确匹配结果，防止近似刊名串刊。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "检索词：期刊名称（如'教育研究'）、ISSN（如'1000-8187'）、CN 号（如'11-1281/G4'）或主办单位",
                    },
                    "search_type": {
                        "type": "string",
                        "enum": ["auto", "title", "ISSN", "CN", "sponsor"],
                        "default": "auto",
                        "description": "检索方式：auto（默认，自动识别 ISSN/CN/刊名）、title（刊名）、ISSN、CN、sponsor（主办单位）",
                    },
                    "exact": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否仅返回刊名完全一致（exact_match=True）的期刊，默认 False",
                    },
                    "max_results": {
                        "type": "integer",
                        "default": 10,
                        "description": "最大返回期刊条数，默认 10",
                    },
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="cnki_journal_detail",
            description=(
                "获取知网期刊详情页基本信息、不过期的永久期刊主页（permanent_url）、"
                "免登录官方 RSS 2.0 订阅地址（rss_url）、核心收录数据库（北大核心/CSSCI/CSCD/AMI/WJCI/SCI/EI 等）、"
                "复合/综合影响因子及全部可用年份与期次列表（available_years）。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "journal": {
                        "type": "string",
                        "description": (
                            "期刊详情页 URL（如 navi.cnki.net/knavi/journals/<BASEID>/detail 或 navi.cnki.net/knavi/detail?...）"
                            "或精确期刊名称（如'高等教育研究'）。传入刊名时要求精确匹配，不会静默串到近似刊名。"
                        ),
                    },
                },
                "required": ["journal"],
            },
        ),
        Tool(
            name="cnki_journal_toc",
            description=(
                "按知网期刊详情页 URL 或精确刊名获取期次论文目录（TOC），同时返回不过期的永久期刊主页（permanent_url）"
                "与免登录官方 RSS 2.0 订阅地址（rss_url）。"
                "支持获取最新期/网络首发、指定单期、同一年多期批量提取或全年各期遍历，"
                "返回每篇论文标题、作者、页码、栏目、详情链接及原版目录链接，可选下载原版封面目录 PDF"
                "（校园网内自动静默下载；非校园网未登录时桌面端自动弹出高校 CARSI 登录窗口待命续传，无界面环境可用 cnki-mcp --auth --carsi）。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "journal": {
                        "type": "string",
                        "description": "期刊详情页 URL（navi.cnki.net/knavi/journals/<BASEID>/detail 或 navi.cnki.net/knavi/detail?...）或精确期刊名称（如'古汉语研究'）",
                    },
                    "year": {
                        "type": ["integer", "string"],
                        "description": "目标年份（如 2025 或 '2025'）。不传且未指定期号时默认获取当前最新一期或网络首发目录",
                    },
                    "issue": {
                        "type": "string",
                        "description": "单期期号（如 '1'、'01'、'第1期'、'No.01'、'S1'）。指定 year 但未指定 issue/issues 且 all_issues_in_year=False 时默认取该年最新一期",
                    },
                    "issues": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "同一年内要批量提取的多个期号列表（如 ['01', '02', '03']），需配合 year 使用",
                    },
                    "all_issues_in_year": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否批量遍历指定 year 下的全部可用期次，默认 False",
                    },
                    "download_toc_pdf": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否下载该期原版封面目录 PDF 到下载目录，默认 False",
                    },
                },
                "required": ["journal"],
            },
        ),
        Tool(
            name="cnki_journal_opml",
            description=(
                "批量获取多本知网期刊的永久主页（permanent_url）与官方免登录 RSS 2.0 订阅源（rss_url），"
                "并生成标准 OPML 2.0 订阅文件（可直接导入 Folo / NetNewsWire / Reeder 等阅读器）。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "journals": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "期刊名称（如 ['教育研究', '古汉语研究']）或知网期刊详情页 URL 列表",
                    },
                    "title": {
                        "type": "string",
                        "default": "CNKI 期刊订阅",
                        "description": "OPML 订阅包标题，默认 'CNKI 期刊订阅'",
                    },
                    "output_path": {
                        "type": "string",
                        "description": "可选，OPML 文件保存路径（如 './cnki-journals.opml'）；不传则仅返回 OPML XML 字符串",
                    },
                },
                "required": ["journals"],
            },
        ),
        Tool(
            name="cnki_search",
            description=(
                "检索知网（CNKI）学术论文。支持自然语言修饰词（作者:、关键词:、单位:、基金:、来源:、篇名:、摘要: 及年份区间）"
                "与结构化筛选参数，支持 source + exact_source 精确文献来源过滤以防近似刊名串刊，返回每条结果的元数据与导出标识（export_id）。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "检索词或自然语言描述（如'汉字字形识别'或'作者:张三 关键词:机器学习 2020-2025'）"
                        ),
                    },
                    "author": {
                        "type": "string",
                        "description": "按作者姓名筛选",
                    },
                    "first_author": {
                        "type": "string",
                        "description": "按第一作者筛选（对应 FI 字段）",
                    },
                    "corresponding_author": {
                        "type": "string",
                        "description": "按通讯作者筛选（对应 RP 字段）",
                    },
                    "organization": {
                        "type": "string",
                        "description": "按作者单位/机构筛选",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "按关键词筛选",
                    },
                    "source": {
                        "type": "string",
                        "description": "按文献来源（期刊/会议名称）筛选（对应 LY 字段）",
                    },
                    "exact_source": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否精确匹配文献来源刊名（True 时使用 LY = '刊名' 并核对结果刊名，防止串刊），默认 False",
                    },
                    "year_from": {
                        "type": "integer",
                        "description": "起始发表年份（含）",
                    },
                    "year_to": {
                        "type": "integer",
                        "description": "结束发表年份（含）",
                    },
                    "fund": {
                        "type": "string",
                        "description": "按基金资助项目筛选",
                    },
                    "classification": {
                        "type": "string",
                        "description": "按中图分类号筛选（对应 CLC 字段，如 'G434'、'TP391'）",
                    },
                    "min_citations": {
                        "type": "integer",
                        "description": "最低被引频次筛选（对应 CF >= N）",
                    },
                    "doc_type": {
                        "type": "string",
                        "description": (
                            "按文献类型筛选，可选：学术期刊、学位论文、博士、硕士、会议、报纸、图书、专利、标准、年鉴"
                            "（支持英文别名如 journal/thesis/phd/master/conference）"
                        ),
                    },
                    "source_categories": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "按知网侧边栏“来源类别”筛选（多选为并集），可选：北大核心、CSSCI、CSCD、SCI、EI、AMI、WJCI"
                        ),
                    },
                    "sort_by": {
                        "type": "string",
                        "enum": ["FFD", "PT", "CF", "DFR", "ZH"],
                        "description": "排序方式：FFD（相关度）、PT（发表时间）、CF（被引）、DFR（下载）、ZH（综合）",
                    },
                    "page": {
                        "type": "integer",
                        "default": 1,
                        "description": "起始页码（从 1 开始，每页 20 条），默认 1",
                    },
                    "field": {
                        "type": "string",
                        "default": "SU",
                        "description": (
                            "一框式检索字段代码：SU（主题，默认）、TI（篇名）、KY（关键词）、AB（摘要）、"
                            "FT（全文）、AU（作者）、AF（作者单位）、FU（基金）、LY（文献来源）、TKA（篇关摘）"
                        ),
                    },
                    "max_results": {
                        "type": "integer",
                        "default": 20,
                        "description": "最大返回结果条数，默认 20",
                    },
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="cnki_professional_search",
            description=(
                "使用 CNKI 专业检索语法表达式直接检索学术论文。"
                "格式：<字段代码> <匹配运算符> '<检索值>'（数值型年份字段 YE 使用无引号整数），以 AND / OR / NOT 组合，"
                "例如：SU %= '人工智能' AND LY = '教育研究' AND YE BETWEEN (2020, 2025)。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "CNKI 专业检索表达式",
                    },
                    "doc_type": {
                        "type": "string",
                        "description": (
                            "按文献类型筛选，可选：学术期刊、学位论文、博士、硕士、会议、报纸、图书、专利、标准、年鉴"
                        ),
                    },
                    "source_categories": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "按知网侧边栏“来源类别”筛选（多选为并集），可选：北大核心、CSSCI、CSCD、SCI、EI、AMI、WJCI"
                        ),
                    },
                    "sort_by": {
                        "type": "string",
                        "enum": ["FFD", "PT", "CF", "DFR", "ZH"],
                        "description": "排序方式：FFD（相关度）、PT（发表时间）、CF（被引）、DFR（下载）、ZH（综合）",
                    },
                    "page": {
                        "type": "integer",
                        "default": 1,
                        "description": "起始页码（从 1 开始，每页 20 条），默认 1",
                    },
                    "max_results": {
                        "type": "integer",
                        "default": 20,
                        "description": "最大返回结果条数，默认 20",
                    },
                },
                "required": ["expression"],
            },
        ),
        Tool(
            name="cnki_syntax_guide",
            description=(
                "获取 CNKI 专业检索表达式完整语法参考，包含字段代码、匹配运算符、"
                "比较运算符、逻辑与复合运算符、位置算符及检索示例。"
            ),
            inputSchema={
                "type": "object",
                "properties": {},
            },
        ),
        Tool(
            name="cnki_get_article",
            description=(
                "获取单篇知网论文详情（标题、作者、机构、来源期刊、发表时间、卷期页码、摘要、关键词、基金、DOI、"
                "永久链接、GB/T 7714 引文及博硕士学位论文导师/学科专业字段），"
                "可选设置 include_citations=True 在同一次访问中提取引文统计、参考文献与引证文献。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "知网论文详情页 URL",
                    },
                    "include_citations": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否同时提取参考文献与引证文献信息，默认 False",
                    },
                },
                "required": ["url"],
            },
        ),
        Tool(
            name="cnki_search_with_abstracts",
            description=(
                "检索知网论文并自动批量补全详情：basic 模式（默认）通过知网批量导出接口秒级获取摘要、关键词与 GB/T 7714 引文；"
                "full 模式提取完整引文网络信息（含参考文献与引证文献）。支持与 cnki_search 相同的全部筛选参数。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "检索关键词或自然语言修饰描述",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["basic", "full"],
                        "default": "basic",
                        "description": "提取模式：basic（默认，通过知网批量导出接口秒级获取摘要、关键词与 GB/T 7714 引文）或 full（含参考文献与引证文献）",
                    },
                    "author": {
                        "type": "string",
                        "description": "按作者姓名筛选",
                    },
                    "first_author": {
                        "type": "string",
                        "description": "按第一作者筛选（对应 FI 字段）",
                    },
                    "corresponding_author": {
                        "type": "string",
                        "description": "按通讯作者筛选（对应 RP 字段）",
                    },
                    "organization": {
                        "type": "string",
                        "description": "按作者单位/机构筛选",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "按关键词筛选",
                    },
                    "source": {
                        "type": "string",
                        "description": "按文献来源（期刊/会议名称）筛选",
                    },
                    "exact_source": {
                        "type": "boolean",
                        "default": False,
                        "description": "是否精确匹配文献来源刊名以防串刊，默认 False",
                    },
                    "year_from": {
                        "type": "integer",
                        "description": "起始发表年份（含）",
                    },
                    "year_to": {
                        "type": "integer",
                        "description": "结束发表年份（含）",
                    },
                    "fund": {
                        "type": "string",
                        "description": "按基金资助项目筛选",
                    },
                    "classification": {
                        "type": "string",
                        "description": "按中图分类号筛选（对应 CLC 字段，如 'G434'、'TP391'）",
                    },
                    "min_citations": {
                        "type": "integer",
                        "description": "最低被引频次筛选（对应 CF >= N）",
                    },
                    "doc_type": {
                        "type": "string",
                        "description": (
                            "按文献类型筛选，可选：学术期刊、学位论文、博士、硕士、会议、报纸、图书、专利、标准、年鉴"
                        ),
                    },
                    "source_categories": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "按知网侧边栏“来源类别”筛选（多选为并集），可选：北大核心、CSSCI、CSCD、SCI、EI、AMI、WJCI"
                        ),
                    },
                    "sort_by": {
                        "type": "string",
                        "enum": ["FFD", "PT", "CF", "DFR", "ZH"],
                        "description": "排序方式：FFD（相关度）、PT（发表时间）、CF（被引）、DFR（下载）、ZH（综合）",
                    },
                    "page": {
                        "type": "integer",
                        "default": 1,
                        "description": "起始页码（从 1 开始，每页 20 条），默认 1",
                    },
                    "field": {
                        "type": "string",
                        "default": "SU",
                        "description": "一框式检索字段代码（默认 SU 主题）",
                    },
                    "max_results": {
                        "type": "integer",
                        "default": 10,
                        "description": "最大返回并富化的论文条数，默认 10",
                    },
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="cnki_get_citations",
            description=(
                "获取知网论文的参考文献与引证文献网络。"
                "支持按 tabs 指定提取类型（references、citations、coreferences、secondreferences、secondcitations）。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "知网论文详情页 URL",
                    },
                    "tabs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "要获取的引文类型列表，可选：references（参考文献）、citations（引证文献）、"
                            "coreferences（共引文献）、secondreferences（二级参考文献）、secondcitations（二级引证文献）。"
                            "不传默认返回 ['references', 'citations']"
                        ),
                    },
                },
                "required": ["url"],
            },
        ),
        Tool(
            name="cnki_download",
            description=(
                "下载知网论文全文 PDF 并保存到下载目录。"
                "校园网内自动静默下载；非校园网未登录时桌面端自动弹出高校 CARSI 登录窗口待命续传"
                "（无界面环境可用 cnki-mcp --auth --carsi 完成认证）。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "知网论文详情页 URL",
                    },
                },
                "required": ["url"],
            },
        ),
        Tool(
            name="cnki_export_citations",
            description=(
                "批量导出知网文献的标准引文格式（GB/T 7714 国标参考文献文本、EndNote 题录、标准 RIS 文本及结构化元数据）。"
                "支持传入 cnki_search 返回的 export_ids 列表（极速无需打开详情页）或文章详情页 urls 列表，可选保存为本地 .ris 文件。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "export_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "cnki_search 或 cnki_get_article 返回的加密导出标识列表（export_id），极速批量导出无需打开详情页",
                    },
                    "urls": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "知网论文详情页 URL 列表（未提供 export_ids 时可自动从详情页提取导出标识）",
                    },
                    "output_path": {
                        "type": "string",
                        "description": "可选，将标准 RIS 题录保存为本地文件的路径（如 './cnki.ris'）",
                    },
                },
            },
        ),
        Tool(
            name="cnki_save_to_library",
            description=(
                "将知网文献批量保存到本机文献管理工具：支持 Zotero（通过本地 Connector API 推送至当前选中分类，支持附带本地 PDF）"
                "与 Agentero（通过 agentero CLI 批量导入 RIS 题录及可选本地 PDF 到指定 Vault）。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "enum": ["zotero", "agentero"],
                        "description": "目标文献库：zotero（Zotero 桌面端本地 Connector API）或 agentero（Agentero CLI）",
                    },
                    "export_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "cnki_search 返回的 export_id 列表（极速批量入库，无需逐篇打开详情页）",
                    },
                    "urls": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "知网论文详情页 URL 列表",
                    },
                    "pdf_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选，本机已下载的 PDF 文件路径列表（Zotero 附为附件；Agentero 同步执行 PDF 入库）",
                    },
                    "vault": {
                        "type": "string",
                        "description": "仅 Agentero 适用：目标 Vault ID 或本地根目录（不传则使用默认 Vault 或 CNKI_AGENTERO_VAULT）",
                    },
                    "into": {
                        "type": "string",
                        "default": "papers",
                        "description": "仅 Agentero 适用：目标论文父目录，默认 'papers'",
                    },
                },
                "required": ["target"],
            },
        ),
        Tool(
            name="cnki_status",
            description=(
                "查看知网（CNKI）视角下的当前网络出口与机构认证状态（避免通过第三方测 IP 网站或本机网卡误判代理分流）。"
                "默认 probe=False 仅读取本地/内存会话状态（0 网络请求、不消耗风控配额）；"
                "设置 probe=True 时通过独立无痕会话向知网认证服务实测当前出口是否具备校园网 IP 机构权限，且不会清除已有的校外 CARSI 登录态。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "probe": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "是否主动向知网实测当前网络出口的校园网 IP 机构登录权限。"
                            "默认 False（零网络请求、不启动浏览器）；设为 True 时实时验证校园网授权状态并自动刷新机构信息。"
                        ),
                    },
                },
            },
        ),
    ]


async def _dispatch_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Dispatch an MCP tool call to the corresponding domain handler."""
    if name == "cnki_syntax_guide":
        return SYNTAX_GUIDE

    if name == "cnki_status":
        return await get_cnki_status(probe=bool(args.get("probe", False)))

    if name == "cnki_journal_search":
        query = str(args.get("query") or "").strip()
        if not query:
            return {"error": "invalid_arguments", "tool": name, "message": "参数 query 不能为空"}
        browser = await get_browser()
        return await search_journals(
            browser,
            query=query,
            search_type=str(args.get("search_type") or "auto"),
            exact=bool(args.get("exact", False)),
            max_results=int(args.get("max_results", 10)),
        )

    if name == "cnki_journal_detail":
        journal = str(args.get("journal") or "").strip()
        if not journal:
            return {"error": "invalid_arguments", "tool": name, "message": "参数 journal 不能为空"}
        browser = await get_browser()
        return await get_journal_detail(browser, journal=journal)

    if name == "cnki_journal_toc":
        journal = str(args.get("journal") or "").strip()
        if not journal:
            return {"error": "invalid_arguments", "tool": name, "message": "参数 journal 不能为空"}
        browser = await get_browser()
        return await get_journal_toc(
            browser,
            journal=journal,
            year=args.get("year"),
            issue=args.get("issue"),
            issues=args.get("issues"),
            all_issues_in_year=bool(args.get("all_issues_in_year", False)),
            download_toc_pdf=bool(args.get("download_toc_pdf", False)),
        )

    if name == "cnki_journal_opml":
        raw_journals = args.get("journals")
        if not isinstance(raw_journals, list):
            return {
                "error": "invalid_arguments",
                "tool": name,
                "message": "参数 journals 必须为非空字符串列表",
            }
        journals = [
            str(item).strip() for item in raw_journals if item is not None and str(item).strip()
        ]
        if not journals:
            return {
                "error": "invalid_arguments",
                "tool": name,
                "message": "参数 journals 不能为空",
            }
        raw_title = args.get("title")
        title = (
            str(raw_title).strip()
            if raw_title is not None and str(raw_title).strip()
            else "CNKI 期刊订阅"
        )
        raw_output_path = args.get("output_path")
        output_path = (
            str(raw_output_path).strip()
            if raw_output_path is not None and str(raw_output_path).strip()
            else None
        )
        browser = await get_browser()
        return await export_journals_opml(
            browser,
            journals=journals,
            title=title,
            output_path=output_path,
        )

    if name == "cnki_search":
        browser = await get_browser()
        return await search_papers(
            browser,
            query=str(args.get("query") or ""),
            author=str(args.get("author") or ""),
            first_author=str(args.get("first_author") or ""),
            corresponding_author=str(args.get("corresponding_author") or ""),
            organization=str(args.get("organization") or ""),
            keyword=str(args.get("keyword") or ""),
            source=str(args.get("source") or ""),
            exact_source=bool(args.get("exact_source", False)),
            year_from=args.get("year_from"),
            year_to=args.get("year_to"),
            fund=str(args.get("fund") or ""),
            classification=str(args.get("classification") or ""),
            min_citations=args.get("min_citations"),
            field=str(args.get("field") or "SU"),
            max_results=int(args.get("max_results", 20)),
            doc_type=str(args.get("doc_type") or ""),
            source_categories=args.get("source_categories"),
            sort_by=str(args.get("sort_by") or ""),
            page=int(args.get("page", 1)),
        )

    if name == "cnki_professional_search":
        expression = str(args.get("expression") or "").strip()
        if not expression:
            return {
                "error": "invalid_arguments",
                "tool": name,
                "message": "参数 expression 不能为空",
            }
        browser = await get_browser()
        return await search_professional(
            browser,
            expression=expression,
            max_results=int(args.get("max_results", 20)),
            doc_type=str(args.get("doc_type") or ""),
            source_categories=args.get("source_categories"),
            sort_by=str(args.get("sort_by") or ""),
            page=int(args.get("page", 1)),
        )

    if name == "cnki_get_article":
        url = str(args.get("url") or "").strip()
        if not url:
            return {"error": "invalid_arguments", "tool": name, "message": "参数 url 不能为空"}
        browser = await get_browser()
        return await get_article_detail(
            browser,
            url=url,
            include_citations=bool(args.get("include_citations", False)),
        )

    if name == "cnki_search_with_abstracts":
        browser = await get_browser()
        return await search_papers_with_abstracts(
            browser,
            query=str(args.get("query") or ""),
            mode=str(args.get("mode") or "basic"),
            author=str(args.get("author") or ""),
            first_author=str(args.get("first_author") or ""),
            corresponding_author=str(args.get("corresponding_author") or ""),
            organization=str(args.get("organization") or ""),
            keyword=str(args.get("keyword") or ""),
            source=str(args.get("source") or ""),
            exact_source=bool(args.get("exact_source", False)),
            year_from=args.get("year_from"),
            year_to=args.get("year_to"),
            fund=str(args.get("fund") or ""),
            classification=str(args.get("classification") or ""),
            min_citations=args.get("min_citations"),
            field=str(args.get("field") or "SU"),
            max_results=int(args.get("max_results", 10)),
            doc_type=str(args.get("doc_type") or ""),
            source_categories=args.get("source_categories"),
            sort_by=str(args.get("sort_by") or ""),
            page=int(args.get("page", 1)),
        )

    if name == "cnki_get_citations":
        url = str(args.get("url") or "").strip()
        if not url:
            return {"error": "invalid_arguments", "tool": name, "message": "参数 url 不能为空"}
        browser = await get_browser()
        return await get_article_citations(
            browser,
            url=url,
            tabs=args.get("tabs"),
        )

    if name == "cnki_download":
        url = str(args.get("url") or "").strip()
        if not url:
            return {"error": "invalid_arguments", "tool": name, "message": "参数 url 不能为空"}
        browser = await get_browser()
        return await download_article_pdf(browser, url=url)

    if name == "cnki_export_citations":
        raw_export_ids = args.get("export_ids")
        raw_urls = args.get("urls")
        if raw_export_ids is not None and not isinstance(raw_export_ids, list):
            return {
                "error": "invalid_arguments",
                "tool": name,
                "message": "参数 export_ids 必须为字符串列表",
            }
        if raw_urls is not None and not isinstance(raw_urls, list):
            return {
                "error": "invalid_arguments",
                "tool": name,
                "message": "参数 urls 必须为字符串列表",
            }
        export_ids = [str(item).strip() for item in (raw_export_ids or []) if str(item).strip()]
        urls = [str(item).strip() for item in (raw_urls or []) if str(item).strip()]
        if not export_ids and not urls:
            return {
                "error": "invalid_arguments",
                "tool": name,
                "message": "参数 export_ids 与 urls 至少需提供一个非空列表",
            }
        raw_output_path = args.get("output_path")
        output_path = (
            str(raw_output_path).strip()
            if raw_output_path is not None and str(raw_output_path).strip()
            else None
        )
        browser = await get_browser()
        return await export_citations(
            browser,
            export_ids=export_ids or None,
            urls=urls or None,
            output_path=output_path,
        )

    if name == "cnki_save_to_library":
        target = str(args.get("target") or "").strip().lower()
        if target not in ("zotero", "agentero"):
            return {
                "error": "invalid_arguments",
                "tool": name,
                "message": "参数 target 必须为 'zotero' 或 'agentero'",
            }
        raw_export_ids = args.get("export_ids")
        raw_urls = args.get("urls")
        raw_pdf_paths = args.get("pdf_paths")
        for field_name, val in (
            ("export_ids", raw_export_ids),
            ("urls", raw_urls),
            ("pdf_paths", raw_pdf_paths),
        ):
            if val is not None and not isinstance(val, list):
                return {
                    "error": "invalid_arguments",
                    "tool": name,
                    "message": f"参数 {field_name} 必须为字符串列表",
                }
        export_ids = [str(item).strip() for item in (raw_export_ids or []) if str(item).strip()]
        urls = [str(item).strip() for item in (raw_urls or []) if str(item).strip()]
        pdf_paths = [str(item).strip() for item in (raw_pdf_paths or []) if str(item).strip()]
        if not export_ids and not urls and not pdf_paths:
            return {
                "error": "invalid_arguments",
                "tool": name,
                "message": "参数 export_ids、urls 与 pdf_paths 至少需提供一个非空列表",
            }
        raw_vault = args.get("vault")
        vault = str(raw_vault).strip() if raw_vault is not None and str(raw_vault).strip() else None
        raw_into = args.get("into")
        into = str(raw_into).strip() if raw_into is not None and str(raw_into).strip() else "papers"
        browser = await get_browser() if (export_ids or urls) else None
        return await save_to_library(
            browser,
            target=target,
            export_ids=export_ids or None,
            urls=urls or None,
            pdf_paths=pdf_paths or None,
            vault=vault,
            into=into,
        )

    return {
        "error": "unknown_tool",
        "tool": name,
        "message": f"未知工具: {name}",
    }


@app.call_tool()
async def call_tool(name: str, arguments: dict[str, Any] | None = None) -> list[TextContent]:
    """Unified MCP tool invocation entrypoint with structured error handling."""
    args = arguments or {}
    try:
        result = await _dispatch_tool(name, args)
        return _json_text(result)
    except CaptchaRequiredError as e:
        logger.warning("Captcha required while executing tool %s: %s", name, e)
        return _json_text(
            {
                "error": "captcha_required",
                "tool": name,
                "message": str(e),
                "hint": CAPTCHA_HINT,
            }
        )
    except LoginRequiredError as e:
        logger.warning("Login required while executing tool %s: %s", name, e)
        return _json_text(
            {
                "error": "login_required",
                "tool": name,
                "message": str(e),
                "hint": LOGIN_HINT,
            }
        )
    except Exception as e:
        logger.exception("Error while executing tool %s", name)
        return _json_text(
            {
                "error": type(e).__name__,
                "tool": name,
                "message": str(e),
            }
        )


async def serve() -> None:
    """Run MCP stdio server until client disconnects, then close shared browser."""
    try:
        async with stdio_server() as (read_stream, write_stream):
            await app.run(read_stream, write_stream, app.create_initialization_options())
    finally:
        await close_browser()


async def _run_interactive_auth(url: str | None, *, carsi: bool = False) -> dict[str, Any]:
    """Open visible browser window for manual captcha verification or institutional login."""
    browser = CNKIBrowser(BrowserConfig.from_env(headed=True))
    return await browser.interactive_auth(start_url=url, carsi=carsi)


def build_arg_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for cnki-mcp."""
    parser = argparse.ArgumentParser(
        prog="cnki-mcp",
        description="中国知网 (CNKI) MCP Server：支持期刊精确导航、免登录 RSS/OPML 批量订阅、整期目录提取、文献检索、引文批量导出与全文下载",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--auth",
        action="store_true",
        help="打开可见浏览器窗口完成知网滑块验证或机构登录，并持久化保存会话状态与 Cookie",
    )
    parser.add_argument(
        "--carsi",
        action="store_true",
        help=f"配合 --auth 使用，直接打开高校/机构校外外部认证页（{CARSI_AUTH_URL}）",
    )
    parser.add_argument(
        "--url",
        type=str,
        default=None,
        help=(
            f"配合 --auth 使用的起始页面 URL（默认：{DEFAULT_AUTH_URL}；"
            f"配合 --carsi 时默认：{CARSI_AUTH_URL}）"
        ),
    )
    return parser


def run(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint registered in [project.scripts] as `cnki-mcp`."""
    parser = build_arg_parser()
    parsed = parser.parse_args(argv)

    if parsed.auth or parsed.carsi:
        result = asyncio.run(_run_interactive_auth(parsed.url, carsi=parsed.carsi))
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return

    asyncio.run(serve())


if __name__ == "__main__":
    run()
