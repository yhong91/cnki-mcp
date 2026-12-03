"""CNKI 专业检索表达式构建与自然语言查询解析模块。

参考知网专业检索语法规范：
- 基本格式：<字段代码> <匹配运算符> '<检索值>'
- 逻辑运算符：AND, OR, NOT（前后各留空格）
- 复合运算符：* (AND), + (OR), - (NOT)
- 比较运算符：YE BETWEEN (2020, 2025), YE >= 2020, CF >= 10
"""

from __future__ import annotations

import re

FIELDS: dict[str, str] = {
    "SU": "主题",
    "TKA": "篇关摘",
    "KY": "关键词",
    "TI": "篇名",
    "FT": "全文",
    "AU": "作者",
    "FI": "第一作者",
    "RP": "通讯作者",
    "AF": "作者单位",
    "FU": "基金",
    "AB": "摘要",
    "CO": "小标题",
    "RF": "参考文献",
    "CLC": "分类号",
    "LY": "文献来源",
    "DOI": "DOI",
    "CF": "被引频次",
    "YE": "年份",
}

MATCH_OPERATORS: dict[str, str] = {
    "SU": "%=",
    "TKA": "=",
    "KY": "=",
    "TI": "%",
    "FT": "%",
    "AU": "=",
    "FI": "=",
    "RP": "=",
    "AF": "%",
    "FU": "%",
    "AB": "%",
    "CO": "=",
    "RF": "=",
    "CLC": "%=",
    "LY": "%",
    "DOI": "=",
    "CF": "=",
    "YE": "=",
}

SYNTAX_GUIDE: dict = {
    "format": "<字段代码> <匹配运算符> '<检索值>' [<逻辑运算符> <字段代码> <匹配运算符> '<检索值>' ...]",
    "field_codes": {
        "SU": {
            "name": "主题",
            "recommended_op": "%=",
            "description": "主题相关匹配（涵盖篇名、关键词、摘要）",
        },
        "TKA": {
            "name": "篇关摘",
            "recommended_op": "=",
            "description": "篇名、关键词、摘要精确包含",
        },
        "KY": {"name": "关键词", "recommended_op": "=", "description": "关键词精确匹配"},
        "TI": {
            "name": "篇名",
            "recommended_op": "%",
            "description": "论文标题匹配（= 完整包含，% 分词模糊匹配）",
        },
        "FT": {"name": "全文", "recommended_op": "%", "description": "全文内容匹配"},
        "AU": {"name": "作者", "recommended_op": "=", "description": "作者姓名精确匹配"},
        "FI": {"name": "第一作者", "recommended_op": "=", "description": "第一作者姓名精确匹配"},
        "RP": {"name": "通讯作者", "recommended_op": "=", "description": "通讯作者姓名精确匹配"},
        "AF": {"name": "作者单位", "recommended_op": "%", "description": "作者机构/单位匹配"},
        "FU": {"name": "基金", "recommended_op": "%", "description": "基金资助项目名称或编号"},
        "AB": {"name": "摘要", "recommended_op": "%", "description": "摘要内容匹配"},
        "CO": {"name": "小标题", "recommended_op": "=", "description": "正文各级小标题"},
        "RF": {"name": "参考文献", "recommended_op": "=", "description": "参考文献包含词"},
        "CLC": {"name": "分类号", "recommended_op": "%=", "description": "中图分类号"},
        "LY": {
            "name": "文献来源",
            "recommended_op": "=",
            "description": "期刊或会议来源名称（= 精确刊名匹配，% 模糊包含匹配；防串刊请用 = 并配合结果 source 精确核对）",
        },
        "DOI": {"name": "DOI", "recommended_op": "=", "description": "数字对象唯一标识符"},
        "CF": {"name": "被引频次", "recommended_op": ">=", "description": "被引频次数值比较"},
        "YE": {"name": "年份", "recommended_op": "BETWEEN", "description": "发表年份或年份区间"},
    },
    "match_operators": {
        "=": "精确匹配：在 KY/AU/FI/RP/LY 中表示等于检索值；在 TI/AB/FT/RF 中表示完整包含检索值",
        "%": "模糊匹配：包含检索值及其分词（不计顺序和间隔）；在 LY 中表示来源名称模糊包含",
        "%=": "相关匹配：用于 SU（主题）和 CLC（分类号）字段",
    },
    "comparison_operators": {
        "BETWEEN": "YE BETWEEN (2020, 2025) — 发表年份在 2020 到 2025 之间（含边界，YE 为数值型不加引号）",
        ">": "大于，用于 YE 和 CF，如 CF > 10",
        "<": "小于，用于 YE 和 CF",
        ">=": "大于等于，用于 YE 和 CF，如 YE >= 2020、CF >= 5",
        "<=": "小于等于，用于 YE 和 CF，如 YE <= 2025",
    },
    "logical_operators": {
        "AND": "逻辑与（两侧必须留空格）",
        "OR": "逻辑或（两侧必须留空格）",
        "NOT": "逻辑非（两侧必须留空格）",
    },
    "compound_operators": {
        "*": "同字段内 AND，如 KY = '铝合金' * '钛合金'",
        "+": "同字段内 OR，如 KY = '大数据' + '数据挖掘'",
        "-": "同字段内 NOT，如 KY = '大数据' - '人工智能'",
    },
    "position_descriptors": {
        "#": "同一句中包含两个词，如 FT = '人工智能 # 推荐算法'",
        "%": "同一句中前词在后词之前，如 FT = '人工智能 % 推荐算法'",
        "/NEAR N": "同一句中间隔不超过 N 个字词，如 FT = '人工智能 /NEAR 10 推荐算法'",
        "/PREV N": "同一句中前词在前不超过 N 字，如 FT = '人工智能 /PREV 10 推荐算法'",
        "/AFT N": "同一句中前词在后且超过 N 字，如 FT = '人工智能 /AFT 10 推荐算法'",
        "/SEN N": "同一段中句子序号差 <= N，如 FT = '人工智能 /SEN 1 推荐算法'",
        "/PRG N": "间隔不超过 N 段，如 FT = '出版 /PRG 5 法规'",
        "$ N": "检索词至少出现 N 次，如 FT = '大数据 $5'",
    },
    "notes": [
        "文本型检索值需用英文半角单引号括起，如 '人工智能'；数值型字段（YE 年份、CF 被引频次）不加引号，如 YE = 2024、YE BETWEEN (2020, 2025)",
        "逻辑运算符 AND / OR / NOT 前后需各空一个半角空格",
        "优先级控制使用英文半角圆括号 ()",
        "按期刊查论文时，建议用 LY = '期刊名' 并在客户端核对返回结果的 source 字段防止同名包含串刊，或直接使用 cnki_journal_toc 工具",
    ],
    "examples": [
        "SU %= '人工智能' AND YE BETWEEN (2020, 2025)",
        "LY = '教育研究' AND SU %= '课程改革' AND YE BETWEEN (2022, 2025)",
        "AU = '钱伟长' AND (AF % '清华大学' OR AF % '上海大学')",
        "KY = '汉字教学' AND FU % '国家社会科学基金'",
        "TI % '大语言模型' AND CF >= 10",
    ],
}


def _escape_value(value: str) -> str:
    """用单引号包裹检索值并转义内部单引号。"""
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def _clean_source_name(source: str) -> str:
    """去除刊名两侧空白与可选的书名号《》。"""
    s = source.strip()
    if s.startswith("《") and s.endswith("》") and len(s) > 2:
        s = s[1:-1].strip()
    return s


# 字段内复合运算符匹配：
# - `*` 或 `+` 两侧均有非空检索词（避免把 `C++` 末尾 `+` 误判为运算符）
# - `-` 两侧必须有空白（避免把 `GPT-4`、`COVID-19`、`TF-IDF` 中的连字符拆开）
_COMPOUND_SPLIT_RE = re.compile(r"(\s*\*\s*(?=\S)|\s*\+\s*(?=[^\s+])|\s+-\s+(?=\S))")


def _build_field_expr(field_code: str, value: str, match_op: str | None = None) -> str:
    """构建单字段专业检索子式，如 `SU %= '人工智能'`。"""
    code = field_code.upper()
    val = value.strip()
    if not val:
        return ""

    if match_op is None:
        match_op = MATCH_OPERATORS.get(code, "=")

    if code in ("YE", "CF") and re.fullmatch(r"\d+", val):
        return f"{code} {match_op} {int(val)}"

    if code not in ("YE", "CF", "DOI", "LY") and _COMPOUND_SPLIT_RE.search(val):
        segments = _COMPOUND_SPLIT_RE.split(val)
        parts: list[str] = []
        for seg in segments:
            seg_stripped = seg.strip()
            if seg_stripped in ("*", "+", "-"):
                parts.append(f" {seg_stripped} ")
            elif seg_stripped:
                parts.append(_escape_value(seg_stripped))
        if parts:
            return f"{code} {match_op} {''.join(parts)}"

    return f"{code} {match_op} {_escape_value(val)}"


def build_expression(
    query: str = "",
    author: str = "",
    organization: str = "",
    keyword: str = "",
    source: str = "",
    exact_source: bool = False,
    year_from: int | None = None,
    year_to: int | None = None,
    fund: str = "",
    field: str = "SU",
    title: str = "",
    abstract: str = "",
    fulltext: str = "",
    first_author: str = "",
    corresponding_author: str = "",
    classification: str = "",
    min_citations: int | None = None,
) -> str:
    """从结构化参数构建 CNKI 专业检索表达式。

    注意文献来源 `source`（字段代码 `LY`）：
    - 当 `exact_source=True` 时生成 `LY = '刊名'`
    - 当 `exact_source=False` 时生成 `LY % '刊名'`
    """
    parts: list[str] = []
    field_upper = (field or "SU").upper()

    if query and query.strip():
        q = query.strip()
        if field_upper == "LY":
            ly_op = "=" if exact_source else "%"
            parts.append(_build_field_expr("LY", _clean_source_name(q), match_op=ly_op))
        else:
            parts.append(_build_field_expr(field_upper, q))

    if keyword and keyword.strip():
        parts.append(_build_field_expr("KY", keyword))
    if title and title.strip():
        parts.append(_build_field_expr("TI", title))
    if abstract and abstract.strip():
        parts.append(_build_field_expr("AB", abstract))
    if fulltext and fulltext.strip():
        parts.append(_build_field_expr("FT", fulltext))
    if first_author and first_author.strip():
        parts.append(_build_field_expr("FI", first_author))
    if corresponding_author and corresponding_author.strip():
        parts.append(_build_field_expr("RP", corresponding_author))
    if author and author.strip():
        parts.append(_build_field_expr("AU", author))
    if organization and organization.strip():
        parts.append(_build_field_expr("AF", organization))
    if fund and fund.strip():
        parts.append(_build_field_expr("FU", fund))
    if source and source.strip():
        ly_op = "=" if exact_source else "%"
        parts.append(_build_field_expr("LY", _clean_source_name(source), match_op=ly_op))
    if classification and classification.strip():
        parts.append(_build_field_expr("CLC", classification))

    if year_from is not None and year_to is not None:
        parts.append(f"YE BETWEEN ({int(year_from)}, {int(year_to)})")
    elif year_from is not None:
        parts.append(f"YE >= {int(year_from)}")
    elif year_to is not None:
        parts.append(f"YE <= {int(year_to)}")

    if min_citations is not None:
        parts.append(f"CF >= {int(min_citations)}")

    parts = [p for p in parts if p]
    return " AND ".join(parts)


# 自然语言字段修饰词标签（长前缀在前，避免“作者”抢匹配“第一作者”）
_ALL_FIELD_LABELS = (
    r"第一作者|通讯作者|精确来源|精确期刊|作者单位|分类号|关键词|"
    r"作者|单位|机构|篇名|标题|摘要|全文|基金|来源|期刊|DOI|"
    r"CLC|FI|RP|AU|AF|KY|TI|AB|FT|FU|LY"
)

# 匹配单个字段修饰值：
# 1. 引号或书名号包裹的值："..." / '...' / “...” / ‘...’ / 《...》
# 2. 非引号值：支持纯英文多词短语（如 `deep learning`），但遇到下一个 `标签:`、逗号分号或中英文分词空白时停止
_VALUE_TOKEN_PATTERN = (
    r"(?:"
    r'"([^"]+)"'
    r"|'([^']+)'"
    r"|“([^”]+)”"
    r"|‘([^’]+)’"
    r"|《([^》]+)》"
    rf"|([A-Za-z0-9][A-Za-z0-9._-]*(?:\s+(?!(?:{_ALL_FIELD_LABELS})[：:])[A-Za-z0-9][A-Za-z0-9._-]*)*)"
    r"|([^\s,，;；]+)"
    r")"
)

_FIELD_RULES: list[tuple[re.Pattern[str], str, bool]] = [
    (
        re.compile(rf"(?:第一作者|FI)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE),
        "first_author",
        False,
    ),
    (
        re.compile(rf"(?:通讯作者|RP)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE),
        "corresponding_author",
        False,
    ),
    (
        re.compile(rf"(?<![第通讯A-Za-z])(?:作者|AU)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE),
        "author",
        False,
    ),
    (
        re.compile(rf"(?:作者单位|单位|机构|AF)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE),
        "organization",
        False,
    ),
    (re.compile(rf"(?:关键词|KY)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE), "keyword", False),
    (re.compile(rf"(?:篇名|标题|TI)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE), "title", False),
    (re.compile(rf"(?:摘要|AB)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE), "abstract", False),
    (re.compile(rf"(?:全文|FT)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE), "fulltext", False),
    (re.compile(rf"(?:基金|FU)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE), "fund", False),
    (
        re.compile(rf"(?:精确来源|精确期刊)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE),
        "source",
        True,
    ),
    (
        re.compile(
            rf"(?<![精确A-Za-z])(?:来源|期刊|LY)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE
        ),
        "source",
        False,
    ),
    (
        re.compile(rf"(?:分类号|CLC)[：:]\s*{_VALUE_TOKEN_PATTERN}", re.IGNORECASE),
        "classification",
        False,
    ),
]

_YEAR_RANGE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*年?\s*(?:[-~—–]|到|至)\s*((?:19|20)\d{2})\s*年?(?!\d)"
)
_CITATION_MIN_RE = re.compile(r"(?:被引|引用|CF)\s*(?:>=|>|≥)\s*(\d+)", re.IGNORECASE)


def _extract_matched_value(match: re.Match[str]) -> str:
    """从 `_VALUE_TOKEN_PATTERN` 的捕获组中提取非空文本。"""
    for group in match.groups():
        if group is not None:
            return group.strip()
    return ""


def parse_natural_query(query: str) -> dict:
    """从自然语言查询串中提取结构化检索参数。

    支持修饰词：`作者:`、`关键词:`、`单位:`、`基金:`、`来源:`、`篇名:`、`摘要:`、
    `全文:`、`第一作者:`、`通讯作者:`、`分类号:`、年份区间 `2020-2025` 及 `被引>10`。
    """
    if not query or not query.strip():
        return {"query": ""}

    remaining = query
    params: dict = {}

    # 1. 先提取年份区间与被引阈值，避免年份数字粘连到前序修饰词值中
    year_match = _YEAR_RANGE_RE.search(remaining)
    if year_match:
        y1, y2 = int(year_match.group(1)), int(year_match.group(2))
        params["year_from"] = min(y1, y2)
        params["year_to"] = max(y1, y2)
        remaining = remaining[: year_match.start()] + " , " + remaining[year_match.end() :]

    cite_match = _CITATION_MIN_RE.search(remaining)
    if cite_match:
        params["min_citations"] = int(cite_match.group(1))
        remaining = remaining[: cite_match.start()] + " , " + remaining[cite_match.end() :]

    # 2. 提取各字段修饰词
    for pattern, key, is_exact_src in _FIELD_RULES:
        match = pattern.search(remaining)
        if match:
            val = _extract_matched_value(match)
            if val:
                if key == "source":
                    val = _clean_source_name(val)
                params[key] = val
                if is_exact_src:
                    params["exact_source"] = True
            remaining = remaining[: match.start()] + " " + remaining[match.end() :]

    # 3. 清理剩余自由检索词
    remaining = re.sub(r"\s*[,，;；]\s*", " ", remaining)
    remaining = re.sub(r"\s+", " ", remaining).strip(" ,，;；")
    params["query"] = remaining

    return params
