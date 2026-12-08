"""RIS 导出与外部文献库集成模块（Zotero Connector 本地 API 与 Agentero CLI）。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_ZOTERO_API_URL = "http://127.0.0.1:23119/connector"

__all__ = [
    "DEFAULT_ZOTERO_API_URL",
    "build_zotero_item",
    "push_to_agentero",
    "push_to_zotero",
    "records_to_ris",
]


def _classify_doc_type(doc_type: str | None) -> str:
    """将知网/EndNote 文献类型文本归类为统一内部类型键。"""
    raw = (doc_type or "").strip().lower()
    if any(k in raw for k in ("thesis", "dissertation", "博士", "硕士", "学位")):
        return "thesis"
    if any(k in raw for k in ("conference", "proceeding", "会议")):
        return "conference"
    if any(k in raw for k in ("newspaper", "报纸")):
        return "newspaper"
    if any(k in raw for k in ("book", "图书", "专著")):
        return "book"
    if any(k in raw for k in ("patent", "专利")):
        return "patent"
    if any(k in raw for k in ("standard", "标准")):
        return "standard"
    return "journal"


_RIS_TYPE_MAP: dict[str, str] = {
    "journal": "JOUR",
    "thesis": "THES",
    "conference": "CONF",
    "newspaper": "NEWS",
    "book": "BOOK",
    "patent": "PAT",
    "standard": "STAND",
}

_ZOTERO_TYPE_MAP: dict[str, str] = {
    "journal": "journalArticle",
    "thesis": "thesis",
    "conference": "conferencePaper",
    "newspaper": "newspaperArticle",
    "book": "book",
    "patent": "patent",
    "standard": "standard",
}


def _extract_year(record: dict[str, Any]) -> str:
    for key in ("year", "date", "publish_date"):
        val = str(record.get(key) or "").strip()
        m = re.search(r"\b(19\d{2}|20\d{2})\b", val)
        if m:
            return m.group(1)
    return ""


def _split_pages(pages: str | None) -> tuple[str, str]:
    raw = (pages or "").strip()
    if not raw:
        return "", ""
    parts = re.split(r"[-–—~]+", raw, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return raw, ""


def records_to_ris(records: list[dict[str, Any]]) -> str:
    """将结构化文献记录列表序列化为标准 UTF-8 RIS 文本（兼容 Zotero / Agentero / EndNote）。"""
    blocks: list[str] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        title = str(rec.get("title") or "").strip()
        if not title:
            continue

        kind = _classify_doc_type(rec.get("doc_type"))
        lines: list[str] = [f"TY  - {_RIS_TYPE_MAP.get(kind, 'JOUR')}"]
        lines.append(f"TI  - {title}")

        authors = rec.get("authors") or []
        if isinstance(authors, str):
            authors = [a.strip() for a in re.split(r"[;；,，]+", authors) if a.strip()]
        for author in authors:
            name = str(author or "").strip()
            if name:
                lines.append(f"AU  - {name}")

        advisor = str(rec.get("advisor") or "").strip()
        if advisor:
            lines.extend(
                f"A2  - {adv.strip()}" for adv in re.split(r"[;；]+", advisor) if adv.strip()
            )

        source = str(rec.get("source") or rec.get("journal") or "").strip()
        if source:
            if kind == "thesis":
                lines.append(f"PB  - {source}")
            else:
                lines.append(f"T2  - {source}")
                lines.append(f"JO  - {source}")

        university = str(rec.get("university") or "").strip()
        if university and university != source:
            lines.append(f"PB  - {university}")

        year = _extract_year(rec)
        if year:
            lines.append(f"PY  - {year}")

        full_date = str(rec.get("date") or rec.get("publish_date") or "").strip()
        if full_date and len(full_date) >= 7:
            lines.append(f"DA  - {full_date.replace('-', '/')}")

        volume = str(rec.get("volume") or "").strip()
        if volume:
            lines.append(f"VL  - {volume}")

        issue = str(rec.get("issue") or "").strip()
        if issue:
            lines.append(f"IS  - {issue}")

        sp, ep = _split_pages(rec.get("pages"))
        if sp:
            lines.append(f"SP  - {sp}")
        if ep:
            lines.append(f"EP  - {ep}")

        abstract = str(rec.get("abstract") or "").strip()
        if abstract:
            clean_abs = re.sub(r"\s+", " ", abstract)
            lines.append(f"AB  - {clean_abs}")

        keywords = rec.get("keywords") or []
        if isinstance(keywords, str):
            keywords = [k.strip() for k in re.split(r"[;；]+", keywords) if k.strip()]
        for kw in keywords:
            k = str(kw or "").strip()
            if k:
                lines.append(f"KW  - {k}")

        issn = str(rec.get("issn") or "").strip()
        if issn:
            lines.append(f"SN  - {issn}")

        doi = str(rec.get("doi") or "").strip()
        if doi:
            lines.append(f"DO  - {doi}")

        url = str(rec.get("permanent_url") or rec.get("url") or "").strip()
        if url:
            lines.append(f"UR  - {url}")

        lines.append("LA  - zh-CN")
        lines.append("DB  - CNKI")
        lines.append("ER  - ")
        blocks.append("\n".join(lines))

    return "\n\n".join(blocks) + ("\n" if blocks else "")


def build_zotero_item(record: dict[str, Any]) -> dict[str, Any]:
    """将结构化知网文献记录转换为 Zotero Connector `saveItems` 所需的 JSON 条目格式。"""
    kind = _classify_doc_type(record.get("doc_type"))
    item_type = _ZOTERO_TYPE_MAP.get(kind, "journalArticle")
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    authors = record.get("authors") or []
    if isinstance(authors, str):
        authors = [a.strip() for a in re.split(r"[;；,，]+", authors) if a.strip()]
    creators: list[dict[str, str]] = [
        {"name": str(a).strip(), "creatorType": "author"} for a in authors if str(a).strip()
    ]

    advisor = str(record.get("advisor") or "").strip()
    if advisor and kind == "thesis":
        creators.extend(
            {"name": adv.strip(), "creatorType": "contributor"}
            for adv in re.split(r"[;；]+", advisor)
            if adv.strip()
        )

    keywords = record.get("keywords") or []
    if isinstance(keywords, str):
        keywords = [k.strip() for k in re.split(r"[;；]+", keywords) if k.strip()]
    tags = [{"tag": str(k).strip(), "type": 1} for k in keywords if str(k).strip()]

    date_val = str(record.get("date") or record.get("publish_date") or "").strip() or _extract_year(
        record
    )
    source = str(record.get("source") or record.get("journal") or "").strip()

    item: dict[str, Any] = {
        "itemType": item_type,
        "title": str(record.get("title") or "").strip(),
        "abstractNote": str(record.get("abstract") or "").strip(),
        "date": date_val,
        "language": "zh-CN",
        "libraryCatalog": "CNKI",
        "accessDate": now,
        "creators": creators,
        "tags": tags,
        "attachments": [],
    }

    if kind == "thesis":
        uni = str(record.get("university") or source).strip()
        if uni:
            item["university"] = uni
        degree = str(record.get("degree") or "").strip()
        if degree:
            item["thesisType"] = degree
        pages = str(record.get("pages") or "").strip()
        if pages:
            item["numPages"] = pages
    else:
        if source:
            if kind == "conference":
                item["proceedingsTitle"] = source
            else:
                item["publicationTitle"] = source
        for src_key, zot_key in (
            ("volume", "volume"),
            ("issue", "issue"),
            ("pages", "pages"),
            ("issn", "ISSN"),
            ("doi", "DOI"),
        ):
            val = str(record.get(src_key) or "").strip()
            if val:
                item[zot_key] = val

    url = str(record.get("permanent_url") or record.get("url") or "").strip()
    if url:
        item["url"] = url

    extra_parts: list[str] = []
    for key, label in (
        ("dbcode", "dbcode"),
        ("dbname", "dbname"),
        ("filename", "filename"),
        ("classification", "CLC"),
        ("fund", "foundation"),
    ):
        val = str(record.get(key) or "").strip()
        if val:
            extra_parts.append(f"{label}: {val}")
    if extra_parts:
        item["extra"] = "\n".join(extra_parts)

    return item


def _make_zotero_session_id(items: list[dict[str, Any]]) -> str:
    """基于条目内容生成确定性 `sessionID`，使重复推送返回 409 并视为幂等成功。"""
    key = "|".join(sorted(str(item.get("title") or "") for item in items))
    return hashlib.md5(key.encode("utf-8", errors="surrogateescape")).hexdigest()[:12]


async def push_to_zotero(
    records: list[dict[str, Any]],
    *,
    api_url: str | None = None,
    pdf_paths: list[str] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """通过 Zotero Connector 本地 HTTP API 批量保存文献条目及可选本地 PDF 附件。"""
    base_url = (api_url or os.environ.get("CNKI_ZOTERO_API_URL") or DEFAULT_ZOTERO_API_URL).rstrip(
        "/"
    )
    items = [build_zotero_item(r) for r in records if isinstance(r, dict) and r.get("title")]
    if not items:
        return {
            "success": False,
            "target": "zotero",
            "error": "no_records",
            "message": "没有可推送到 Zotero 的有效文献记录",
        }

    session_id = _make_zotero_session_id(items)
    for idx, item in enumerate(items):
        item["id"] = f"cnki_{session_id}_{idx}"

    headers = {
        "Content-Type": "application/json",
        "X-Zotero-Connector-API-Version": "3",
    }

    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            ping_resp = await client.post(f"{base_url}/ping", json={}, headers=headers)
            if ping_resp.status_code >= 500:
                return {
                    "success": False,
                    "target": "zotero",
                    "error": "zotero_unavailable",
                    "message": f"Zotero 本地接口响应异常（HTTP {ping_resp.status_code}）",
                }

            collection_name = ""
            files_editable = True
            try:
                col_resp = await client.post(
                    f"{base_url}/getSelectedCollection", json={}, headers=headers
                )
                if col_resp.status_code == 200 and col_resp.text:
                    col_data = col_resp.json()
                    collection_name = str(col_data.get("name") or "")
                    files_editable = bool(col_data.get("filesEditable", True))
            except Exception:
                pass

            uri = str(items[0].get("url") or "https://kns.cnki.net/")
            save_resp = await client.post(
                f"{base_url}/saveItems",
                json={"sessionID": session_id, "uri": uri, "items": items},
                headers=headers,
            )

            already_saved = False
            if save_resp.status_code == 201:
                pass
            elif save_resp.status_code == 409:
                already_saved = True
            else:
                detail = save_resp.text[:300]
                return {
                    "success": False,
                    "target": "zotero",
                    "error": "zotero_save_failed",
                    "status_code": save_resp.status_code,
                    "message": f"Zotero 保存失败（HTTP {save_resp.status_code}）：{detail}",
                }

            attachments_uploaded: list[dict[str, Any]] = []
            if pdf_paths and not already_saved and files_editable:
                for idx, raw_path in enumerate(pdf_paths):
                    p = Path(raw_path).expanduser()
                    if not p.is_file():
                        attachments_uploaded.append(
                            {"path": str(p), "uploaded": False, "error": "file_not_found"}
                        )
                        continue
                    parent_id = items[idx]["id"] if idx < len(items) else items[0]["id"]
                    pdf_bytes = p.read_bytes()
                    meta = json.dumps(
                        {
                            "id": f"{parent_id}_pdf_{idx}",
                            "parentItemID": parent_id,
                            "title": p.name,
                            "url": items[idx].get("url", uri) if idx < len(items) else uri,
                            "contentType": "application/pdf",
                        },
                        ensure_ascii=False,
                    )
                    att_resp = await client.post(
                        f"{base_url}/saveAttachment",
                        params={"sessionID": session_id},
                        content=pdf_bytes,
                        headers={
                            "Content-Type": "application/pdf",
                            "X-Metadata": meta,
                            "X-Zotero-Connector-API-Version": "3",
                        },
                    )
                    attachments_uploaded.append(
                        {
                            "path": str(p),
                            "uploaded": att_resp.status_code == 201,
                            "status_code": att_resp.status_code,
                        }
                    )

            return {
                "success": True,
                "target": "zotero",
                "count": len(items),
                "already_saved": already_saved,
                "session_id": session_id,
                "collection": collection_name,
                "titles": [item["title"] for item in items],
                "attachments": attachments_uploaded,
            }
    except (httpx.ConnectError, httpx.TimeoutException) as exc:
        return {
            "success": False,
            "target": "zotero",
            "error": "zotero_not_running",
            "message": f"无法连接 Zotero 本地接口（{base_url}），请确认 Zotero 桌面端已启动（{type(exc).__name__}）",
        }


async def _run_agentero_cmd(
    args: list[str],
    *,
    stdin_bytes: bytes | None = None,
    timeout: float = 60.0,
) -> tuple[int, Any, str]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(input=stdin_bytes), timeout=timeout
        )
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, None, f"agentero 命令执行超时（>{int(timeout)}s）"

    stdout_text = stdout_b.decode("utf-8", errors="replace").strip()
    stderr_text = stderr_b.decode("utf-8", errors="replace").strip()
    parsed: Any = stdout_text
    if stdout_text:
        try:
            parsed = json.loads(stdout_text)
        except json.JSONDecodeError:
            parsed = stdout_text
    return proc.returncode or 0, parsed, stderr_text


async def push_to_agentero(
    records: list[dict[str, Any]],
    *,
    vault: str | None = None,
    into: str = "papers",
    pdf_paths: list[str] | None = None,
    agentero_bin: str | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """通过 Agentero CLI（`agentero paper import bib/pdf`）将文献题录（RIS）及可选本地 PDF 批量入库。"""
    binary = (
        agentero_bin or os.environ.get("CNKI_AGENTERO_BIN") or shutil.which("agentero") or ""
    ).strip()
    if not binary:
        return {
            "success": False,
            "target": "agentero",
            "error": "agentero_not_found",
            "message": (
                "未找到 agentero CLI。请先安装 Agentero（https://github.com/poco-ai/agentero）"
                "或通过环境变量 CNKI_AGENTERO_BIN 指定可执行文件路径。"
            ),
        }

    target_vault = (vault or os.environ.get("CNKI_AGENTERO_VAULT") or "").strip()
    target_into = (into or "papers").strip() or "papers"

    ris_text = records_to_ris(records) if records else ""
    valid_pdfs = [
        str(Path(p).expanduser()) for p in (pdf_paths or []) if Path(p).expanduser().is_file()
    ]
    missing_pdfs = [
        str(Path(p).expanduser()) for p in (pdf_paths or []) if not Path(p).expanduser().is_file()
    ]

    if not ris_text and not valid_pdfs:
        return {
            "success": False,
            "target": "agentero",
            "error": "no_input",
            "message": "没有可导入到 Agentero 的文献题录或本地 PDF 文件",
            "missing_pdfs": missing_pdfs,
        }

    base_flags: list[str] = ["--json", "--no-input", "--into", target_into]
    if target_vault:
        base_flags.extend(["--vault", target_vault])

    bib_result: dict[str, Any] | None = None
    pdf_result: dict[str, Any] | None = None
    overall_ok = True

    if ris_text:
        cmd = [binary, "paper", "import", "bib", "--format", "ris", *base_flags, "-"]
        rc, out, err = await _run_agentero_cmd(
            cmd, stdin_bytes=ris_text.encode("utf-8"), timeout=timeout
        )
        bib_result = {"returncode": rc, "output": out, "stderr": err}
        if rc != 0:
            overall_ok = False

    if valid_pdfs:
        cmd = [binary, "paper", "import", "pdf", *base_flags, *valid_pdfs]
        rc, out, err = await _run_agentero_cmd(cmd, timeout=timeout)
        pdf_result = {"returncode": rc, "output": out, "stderr": err}
        if rc != 0:
            overall_ok = False

    response: dict[str, Any] = {
        "success": overall_ok,
        "target": "agentero",
        "count": len([r for r in records if isinstance(r, dict) and r.get("title")]),
        "vault": target_vault or "(default)",
        "into": target_into,
    }
    if bib_result is not None:
        response["bib_import"] = bib_result
    if pdf_result is not None:
        response["pdf_import"] = pdf_result
    if missing_pdfs:
        response["missing_pdfs"] = missing_pdfs
    if not overall_ok:
        err_msg = (
            (bib_result or {}).get("stderr")
            or (pdf_result or {}).get("stderr")
            or "agentero 导入命令返回非零退出码（请确认已初始化或通过 vault 指定 Agentero Vault）"
        )
        response["error"] = "agentero_import_failed"
        response["message"] = err_msg
    return response
