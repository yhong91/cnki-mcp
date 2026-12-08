# cnki-mcp

[![CI](https://github.com/yhong91/cnki-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/yhong91/cnki-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)

[English](README.md) | **简体中文**

中国知网（CNKI）MCP Server，基于 Playwright 浏览器自动化与知网原生接口构建。

在完整支持论文检索、专业检索式搜索、文献详情、引文网络、国标引文批量导出与全文 PDF 下载的基础上，提供 **知网出版物导航（`navi.cnki.net`）精确期刊检索、不过期永久期刊主页（`permanent_url`）、官方免登录 RSS 2.0 订阅源（`rss_url`）、OPML 2.0 批量导出、期刊收录详情查询、以及按年份/期次遍历整期目录（含原版目录下载）** 能力，从根本上解决一框式文献来源（`LY`）模糊检索导致的同名/近似刊名串刊问题（如《教育研究》《高等教育研究》《古汉语研究》等）。

同时内置 **校园网零配置静默直通（含过期会话后台静默 IP 重签）+ 校外按需自动唤起高校 CARSI 登录（支持默认高校直达）+ 滑块/点选验证自动弹窗待命 + 完整 `storage_state`（含 `localStorage`）持久化 + 动态真实 Chrome UA 对齐 + 知网视角网络诊断工具 `cnki_status`**。

## 功能一览（14 个 MCP 工具）

### 期刊导航、期次目录与 RSS / OPML 订阅

| 工具名 | 说明 |
| --- | --- |
| `cnki_journal_search` | 在知网出版物导航按刊名 / ISSN / CN / 主办单位检索期刊，支持精确刊名匹配置顶与防串刊过滤（已知刊代码时同步返回 `permanent_url` 与 `rss_url`） |
| `cnki_journal_detail` | 获取期刊详情（不过期的永久期刊主页 `permanent_url`、免登录官方 RSS 2.0 订阅地址 `rss_url`、ISSN、CN、主办单位、复合/综合影响因子、北大核心/CSSCI/CSCD/AMI 等收录标签及全部可用年份期次） |
| `cnki_journal_toc` | 按年份与期次获取期刊论文目录（返回 `permanent_url` 与 `rss_url`；支持最新期/网络首发、指定单期、同一年多期或全年批量遍历，可选下载原版封面目录文件） |
| `cnki_journal_opml` | 批量获取多本知网期刊的永久主页（`permanent_url`）与官方免登录 RSS 2.0 订阅源（`rss_url`），生成并可选保存标准 OPML 2.0 订阅文件（可直接导入 Folo / NetNewsWire / Reeder 等阅读器） |

### 论文检索、题录导出与文献获取

| 工具名 | 说明 |
| --- | --- |
| `cnki_search` | 学术文献检索（支持自然语言与结构化筛选：`author`、`first_author`、`corresponding_author`、`organization`、`keyword`、`source` + `exact_source` 精确刊名、`fund`、`classification` 中图分类号、`min_citations` 最低被引，以及文献类型 `doc_type`、侧边栏 `source_categories` 来源类别、排序 `sort_by`、显式翻页 `page` 与完整分页元数据 `total_hits`/`page_count`/`truncated` 和 `export_id`） |
| `cnki_professional_search` | 使用知网专业检索语法表达式检索文献（年份使用无引号数值，如 `YE BETWEEN (2020, 2025)`），同样支持 `doc_type`、`source_categories`、`sort_by`、`page` 及分页元数据返回 |
| `cnki_syntax_guide` | 查看知网专业检索字段代码与布尔语法参考（纯本地返回，无需启动浏览器） |
| `cnki_get_article` | 获取单篇文献详情（含不过期知网永久链接 `permanent_url`、卷期页码、`GB/T 7714` 国标引文，以及博硕士学位论文的导师 `advisor`、学位、授予学校与学科专业 `major` 等字段；可选同页提取引文） |
| `cnki_search_with_abstracts` | 批量检索并补全文献摘要与关键词（支持与 `cnki_search` 相同的全部筛选、文献类型、来源类别、排序与分页参数；`mode="basic"` 通过知网 `GetExport` 批量导出接口秒级补全完整摘要、关键词与 `GB/T 7714` 引文；`mode="full"` 进一步提取引文网络） |
| `cnki_export_citations` | 批量导出 `GB/T 7714` 国标参考文献文本、EndNote、标准 RIS（可选 `output_path` 保存 `.ris` 文件）及结构化文献元数据（支持直接传入 `export_ids` 或详情页 `urls`） |
| `cnki_save_to_library` | 将知网文献及可选本地 PDF 批量入库至 **Zotero**（本地 Connector API）或 **Agentero**（`agentero paper import bib/pdf` CLI） |
| `cnki_get_citations` | 获取论文参考文献、引证文献、共引文献网络及统计计数 |
| `cnki_download` | 下载论文全文 PDF（校园网内静默直通，校外未登录时桌面端自动唤起高校 CARSI 登录并续传） |

### 网络与认证状态诊断

| 工具名 | 说明 |
| --- | --- |
| `cnki_status` | 查看知网视角下的当前网络出口（`cnki_client_ip`）、校园网 IP 机构权限与登录状态（避免通过第三方测 IP 网站误判代理分流）。默认 `probe=False` 零网络请求；`probe=True` 通过独立无痕上下文实测校园网授权且不破坏已有的校外 CARSI 扫码会话 |

## 永久期刊主页与免登录 RSS 2.0 / OPML 批量订阅

- **不过期的永久期刊主页（`permanent_url`）**：基于知网期刊唯一刊代码（`baseid`，如 `JYYJ`、`GHYY`、`YWZG`）构造标准直达链接 `https://navi.cnki.net/knavi/journals/<BASEID>/detail?uniplatform=NZKPT`，彻底告别带时效加密参数 `?p=...` 的临时检索链接。
- **官方免登录 RSS 2.0 订阅源（`rss_url`）**：自动提取或构造 `https://rss.cnki.net/knavi/rss/<BASEID>?pcode=CJFD,CCJD`。该接口无需知网 Cookie 或校园网 IP 即可直接返回标准 RSS 2.0 XML（含最新刊期论文标题、作者、摘要与详情链接）。
- **OPML 2.0 一键批量订阅（`cnki_journal_opml`）**：传入一组期刊名称（如 `["教育研究", "古汉语研究", "中国语文"]`）或详情页 URL，即可一次性核验期刊元数据并导出标准 OPML 2.0 文件，直接导入 **Folo**、**NetNewsWire**、**Reeder**、**Inoreader** 等任意 RSS 阅读器追踪最新刊期。

## 安装与准备

环境要求：Python `>= 3.11`、本机已安装 Google Chrome（或通过 Playwright 安装 Chromium）。

```bash
# 克隆仓库并同步虚拟环境依赖
git clone https://github.com/yhong91/cnki-mcp.git
cd cnki-mcp
uv sync

# 若本机未安装 Chrome，可安装 Playwright 默认 Chromium
uv run playwright install chromium
```

安装全局 CLI 工具：

```bash
# 从 GitHub 直接安装
uv tool install git+https://github.com/yhong91/cnki-mcp

# 或在本地克隆目录以 editable 模式安装
uv tool install --editable .
```

## 自适应认证与命令行用法

### 1. 三级自适应认证（校内静默 vs 校外自动 CARSI 登录）

1. **校园网 / 有效会话静默直通**：具备有效会话或校园网 IP 授权时，检索、原版目录下载与全文 PDF 下载均在后台无头模式下静默完成，零弹窗打扰。
2. **过期会话后台静默 IP 重签**：即使 `~/.cnki_state.json` 中残留过期的 CARSI `LID` 或 `Ecp_notFirstLogin` 标记，下载被拦截时会先在无头后台清理过期登录 Cookie 并静默触发知网「IP登录」；在校园网或回校代理节点下 2 秒内自动续签并下载，**零弹窗**。
3. **纯校外自动唤起 CARSI 登录（支持默认高校直达扫码）**：仅当无头静默 IP 登录确认未获机构授权且具备桌面图形环境（`CNKI_AUTO_AUTH=1`）时，自动弹出 `https://fsso.cnki.net/`；若配置了 `CNKI_CARSI_ORG`（如 `北京大学`），将自动跳转至对应高校统一身份认证页。登录成功后自动热注入会话并续传；若主动关闭窗口，冷却期内（`CNKI_AUTH_COOLDOWN`，默认 `120` 秒）不会在批量任务中连环重弹。

- **遇安全验证自动弹窗自愈**：无头模式下若遇滑块/点选验证、“知网节超时验证”或接口 HTTP 403 风控，桌面环境会自动弹出可见验证窗口待命，人工通过后自动热同步放行票据并继续原请求。
- **会话状态持久化与迁移**：完整 `storage_state`（含跨子域 Cookie 与全站 `localStorage`）以 `0600` 权限保存至 `~/.cnki_state.json`，同时同步写入 `~/.cnki_cookies.json` 保持向后兼容。
- **远程无桌面服务器环境**：Linux 无 `DISPLAY` / `WAYLAND_DISPLAY`（或显式设置 `CNKI_AUTO_AUTH=0`）时不会盲目起有头窗口，而是直接返回结构化 `login_required` / `captcha_required` 提示。

### 2. CLI 命令

```bash
# 查看版本
cnki-mcp --version

# 校外手动打开知网高校 CARSI / 机构外部认证入口（https://fsso.cnki.net/）完成登录并持久化会话
cnki-mcp --auth --carsi

# 打开默认出版物导航页完成常规安全验证或个人/机构登录
cnki-mcp --auth

# 指定自定义入口 URL 进行验证/登录
cnki-mcp --auth --url "https://kns.cnki.net/kns8s/search"

# 启动 MCP stdio 服务
cnki-mcp
```

## 环境变量

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `CNKI_HEADED` | `0` | 设为 `1` / `true` 时全程以有头（可见窗口）模式运行浏览器 |
| `CNKI_BROWSER_CHANNEL` | `chrome` | 优先使用的浏览器通道，不可用时自动回退默认 Chromium |
| `CNKI_STATE_FILE` | `~/.cnki_state.json` | 完整会话状态（Cookie + `localStorage`）持久化路径（权限 `600`，切勿提交至版本库） |
| `CNKI_COOKIE_FILE` | `~/.cnki_cookies.json` | 兼容 Cookie 列表持久化文件路径（权限 `600`，切勿提交至版本库） |
| `CNKI_AUTO_AUTH` | `1` | 桌面环境下遇未登录或滑块验证时是否自动弹窗待命（设为 `0` / `false` 关闭） |
| `CNKI_AUTH_TIMEOUT` | `110000` | 单次自动弹窗认证/过验证等待上限（毫秒） |
| `CNKI_AUTH_COOLDOWN` | `120` | 用户主动关闭/取消登录弹窗后的防连环重弹冷却秒数（`0` 表示禁用） |
| `CNKI_CARSI_ORG` | 空 | 可选，校外打开 `fsso.cnki.net` 时自动匹配的高校名称（如 `北京大学`） |
| `CNKI_DOWNLOAD_DIR` | `./downloads` | 论文全文与期刊原版目录文件下载保存目录（桌面客户端建议显式设为固定目录，如 `~/Downloads/cnki`） |
| `CNKI_ZOTERO_API_URL` | `http://127.0.0.1:23119/connector` | `cnki_save_to_library(target="zotero")` 使用的 Zotero 本地 Connector API 地址 |
| `CNKI_AGENTERO_BIN` | `agentero`（PATH） | 可选，`cnki_save_to_library(target="agentero")` 使用的 `agentero` CLI 路径 |
| `CNKI_AGENTERO_VAULT` | *(默认 Vault)* | 可选，Agentero 默认目标 Vault ID 或本地根目录 |

## MCP 客户端配置示例

适用于 Claude Desktop、Cursor、Claude Code、Windsurf 等支持 stdio MCP 的客户端。

### 方式一：已通过 `uv tool install` 全局安装（推荐）

```json
{
  "mcpServers": {
    "cnki-mcp": {
      "command": "cnki-mcp",
      "env": {
        "CNKI_BROWSER_CHANNEL": "chrome",
        "CNKI_HEADED": "false",
        "CNKI_CARSI_ORG": "你的高校名称",
        "CNKI_DOWNLOAD_DIR": "~/Downloads/cnki"
      }
    }
  }
}
```

### 方式二：直接从本地源码目录运行

```json
{
  "mcpServers": {
    "cnki-mcp": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/cnki-mcp",
        "run",
        "cnki-mcp"
      ],
      "env": {
        "CNKI_DOWNLOAD_DIR": "~/Downloads/cnki"
      }
    }
  }
}
```

> **提示**：如客户端或 MCP 网关支持配置单次工具调用超时，建议将 `cnki-mcp` 的调用超时调整至 **`180` 秒**，以便校外首次弹出高校认证窗口扫码及下载大体积学位论文 PDF 时不被中途截断。

## 项目架构

```text
src/cnki_mcp/
├── __init__.py          # 包版本信息
├── _utils.py            # 共享文本规范化与 Playwright 页面安全辅助函数
├── config.py            # BrowserConfig 配置类与环境变量解析
├── session.py           # 会话状态持久化（0600）、UA 对齐与状态摘要解析
├── browser.py           # CNKIBrowser 生命周期、隐身配置、验证码与三级自适应认证
├── query_builder.py     # 自然语言检索解析与 CNKI 专业检索式构建
├── journal_parser.py    # 纯离线 navi.cnki.net HTML、永久主页/RSS 与 OPML 解析器
├── journal.py           # Playwright 期刊检索、详情、整期 TOC 遍历与 OPML 导出
├── papers_parser.py     # 纯离线 kns.cnki.net HTML、引文接口与 GetExport 解析器
├── papers.py            # Playwright 论文检索、详情、引文、批量导出与全文 PDF 下载
└── server.py            # MCP Server 工具 Schema、分发入口与 CLI 命令行
```

## 开发测试

```bash
uv sync --frozen --dev
uv run ruff check src/ tests/
uv run ruff format --check src/ tests/
uv run pytest -v -W error
```

## 致谢

本项目在功能设计与知网页面/接口解析过程中参考了以下优秀开源项目的思路与实践经验，特此致谢：

- [weileyao2005/cnki-deepsearch](https://github.com/weileyao2005/cnki-deepsearch) — 参考了知网论文检索、专业检索语法构建及 MCP 工具形态设计；
- [cookjohn/cnki-skills](https://github.com/cookjohn/cnki-skills) — 参考了知网出版物导航（`navi.cnki.net`）期刊检索、核心收录与期次目录提取、原版目录阅读页及 `GetExport` 批量引文导出接口经验；
- [l0o0/jasminum](https://github.com/l0o0/jasminum)（Zotero 茉莉花插件）— 参考了知网博硕士学位论文元数据字段、`KCMS` 永久链接及页面结构解析的社区经验。

同时感谢底层开源项目 [Model Context Protocol Python SDK](https://github.com/modelcontextprotocol/python-sdk)、[Playwright](https://playwright.dev/python/) 与 [BeautifulSoup4](https://www.crummy.com/software/BeautifulSoup/)。

## 合规与免责声明

- 本项目仅作为个人学术检索、期刊目录整理与文献管理的辅助工具，依赖用户自身合法持有的高校校园网 / CARSI / 个人知网访问权限。
- 本项目**不包含**任何绕过付费墙、破解访问控制或自动化破解验证码的机制；遇到安全验证或机构登录要求时，均交由用户在可见浏览器窗口中人工完成。
- 请遵守中国知网（CNKI）服务条款及相关法律法规，合理控制调用频率，切勿用于大规模商业抓取或侵权传播。

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
