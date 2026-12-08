"""Unit tests for RIS export, Zotero Connector local API, and Agentero CLI integrations."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from cnki_mcp.integrations import (
    build_zotero_item,
    push_to_agentero,
    push_to_zotero,
    records_to_ris,
)
from cnki_mcp.papers import save_to_library

SAMPLE_JOURNAL_REC = {
    "doc_type": "Journal Article",
    "title": "智能时代的教育技术重构",
    "authors": ["张三", "李四"],
    "source": "教育研究",
    "year": "2025",
    "date": "2025-03-15",
    "volume": "46",
    "issue": "03",
    "pages": "12-25",
    "abstract": "本文探讨智能时代的教育技术重构路径。",
    "keywords": ["教育技术", "人工智能"],
    "issn": "1002-5731",
    "doi": "10.1234/jyyj.2025.03.001",
    "permanent_url": "https://kns.cnki.net/KCMS/detail/detail.aspx?dbcode=CJFQ&dbname=CJFD2025&filename=JYYJ202503001",
}

SAMPLE_THESIS_REC = {
    "doc_type": "博士学位论文",
    "title": "汉字字形拓扑演化研究",
    "authors": ["陈博"],
    "advisor": "林导; 周导",
    "university": "示例大学",
    "degree": "博士",
    "year": "2024",
    "pages": "1-218",
    "keywords": ["汉字", "字形"],
}


def test_records_to_ris_journal_and_thesis() -> None:
    ris = records_to_ris([SAMPLE_JOURNAL_REC, SAMPLE_THESIS_REC])
    assert "TY  - JOUR" in ris
    assert "TI  - 智能时代的教育技术重构" in ris
    assert "AU  - 张三" in ris
    assert "AU  - 李四" in ris
    assert "T2  - 教育研究" in ris
    assert "PY  - 2025" in ris
    assert "VL  - 46" in ris
    assert "IS  - 03" in ris
    assert "SP  - 12" in ris
    assert "EP  - 25" in ris
    assert "SN  - 1002-5731" in ris
    assert "DO  - 10.1234/jyyj.2025.03.001" in ris
    assert "KW  - 教育技术" in ris

    assert "TY  - THES" in ris
    assert "A2  - 林导" in ris
    assert "A2  - 周导" in ris
    assert "PB  - 示例大学" in ris
    assert ris.count("ER  - ") == 2


def test_build_zotero_item_journal_and_thesis() -> None:
    j_item = build_zotero_item(SAMPLE_JOURNAL_REC)
    assert j_item["itemType"] == "journalArticle"
    assert j_item["title"] == "智能时代的教育技术重构"
    assert j_item["publicationTitle"] == "教育研究"
    assert j_item["ISSN"] == "1002-5731"
    assert j_item["DOI"] == "10.1234/jyyj.2025.03.001"
    assert j_item["creators"] == [
        {"name": "张三", "creatorType": "author"},
        {"name": "李四", "creatorType": "author"},
    ]
    assert [t["tag"] for t in j_item["tags"]] == ["教育技术", "人工智能"]

    t_item = build_zotero_item(SAMPLE_THESIS_REC)
    assert t_item["itemType"] == "thesis"
    assert t_item["university"] == "示例大学"
    assert t_item["thesisType"] == "博士"
    assert any(
        c["creatorType"] == "contributor" and c["name"] == "林导" for c in t_item["creators"]
    )


@pytest.mark.asyncio
async def test_push_to_zotero_success_idempotent_and_offline(tmp_path: Path) -> None:
    pdf_file = tmp_path / "paper.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 sample content")

    def _make_resp(status: int, payload: dict | None = None, text: str = "") -> MagicMock:
        r = MagicMock()
        r.status_code = status
        r.text = json.dumps(payload) if payload is not None else text
        r.json.return_value = payload or {}
        return r

    # 1. Fresh save (201) + PDF attachment (201)
    mock_client = AsyncMock()
    mock_client.post.side_effect = [
        _make_resp(200),  # ping
        _make_resp(200, {"name": "教育技术", "filesEditable": True}),  # getSelectedCollection
        _make_resp(201),  # saveItems
        _make_resp(201),  # saveAttachment
    ]
    mock_cm = MagicMock()
    mock_cm.__aenter__ = AsyncMock(return_value=mock_client)
    mock_cm.__aexit__ = AsyncMock(return_value=False)

    with patch("cnki_mcp.integrations.httpx.AsyncClient", return_value=mock_cm):
        res = await push_to_zotero([SAMPLE_JOURNAL_REC], pdf_paths=[str(pdf_file)])

    assert res["success"] is True
    assert res["target"] == "zotero"
    assert res["count"] == 1
    assert res["already_saved"] is False
    assert res["collection"] == "教育技术"
    assert res["attachments"][0]["uploaded"] is True

    # 2. Duplicate save (409) treated as idempotent success
    mock_client2 = AsyncMock()
    mock_client2.post.side_effect = [
        _make_resp(200),
        _make_resp(200, {"name": "教育技术"}),
        _make_resp(409),
    ]
    mock_cm2 = MagicMock()
    mock_cm2.__aenter__ = AsyncMock(return_value=mock_client2)
    mock_cm2.__aexit__ = AsyncMock(return_value=False)

    with patch("cnki_mcp.integrations.httpx.AsyncClient", return_value=mock_cm2):
        res_dup = await push_to_zotero([SAMPLE_JOURNAL_REC])
    assert res_dup["success"] is True
    assert res_dup["already_saved"] is True

    # 3. Zotero not running (ConnectError)
    mock_client3 = AsyncMock()
    mock_client3.post.side_effect = httpx.ConnectError("Connection refused")
    mock_cm3 = MagicMock()
    mock_cm3.__aenter__ = AsyncMock(return_value=mock_client3)
    mock_cm3.__aexit__ = AsyncMock(return_value=False)

    with patch("cnki_mcp.integrations.httpx.AsyncClient", return_value=mock_cm3):
        res_off = await push_to_zotero([SAMPLE_JOURNAL_REC])
    assert res_off["success"] is False
    assert res_off["error"] == "zotero_not_running"


@pytest.mark.asyncio
async def test_push_to_agentero_bib_and_pdf_and_missing_bin(tmp_path: Path) -> None:
    pdf_file = tmp_path / "demo.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 demo")

    # Missing binary
    with (
        patch("cnki_mcp.integrations.shutil.which", return_value=None),
        patch.dict("os.environ", {}, clear=False),
    ):
        res_missing = await push_to_agentero([SAMPLE_JOURNAL_REC], agentero_bin="")
    assert res_missing["success"] is False
    assert res_missing["error"] == "agentero_not_found"

    # Successful bib + pdf import
    fake_run = AsyncMock(
        side_effect=[
            (0, {"items": [{"status": "created", "title": "智能时代的教育技术重构"}]}, ""),
            (0, {"items": [{"status": "created", "path": str(pdf_file)}]}, ""),
        ]
    )
    with patch("cnki_mcp.integrations._run_agentero_cmd", fake_run):
        res = await push_to_agentero(
            [SAMPLE_JOURNAL_REC],
            vault="/tmp/my-vault",
            into="papers/cnki",
            pdf_paths=[str(pdf_file)],
            agentero_bin="/usr/local/bin/agentero",
        )

    assert res["success"] is True
    assert res["target"] == "agentero"
    assert res["count"] == 1
    assert res["vault"] == "/tmp/my-vault"
    assert res["into"] == "papers/cnki"
    assert res["bib_import"]["returncode"] == 0
    assert res["pdf_import"]["returncode"] == 0

    bib_cmd = fake_run.await_args_list[0].args[0]
    assert bib_cmd[:6] == ["/usr/local/bin/agentero", "paper", "import", "bib", "--format", "ris"]
    assert "--vault" in bib_cmd and "/tmp/my-vault" in bib_cmd
    assert b"TY  - JOUR" in fake_run.await_args_list[0].kwargs["stdin_bytes"]

    pdf_cmd = fake_run.await_args_list[1].args[0]
    assert pdf_cmd[:4] == ["/usr/local/bin/agentero", "paper", "import", "pdf"]
    assert str(pdf_file) in pdf_cmd


@pytest.mark.asyncio
async def test_save_to_library_orchestration() -> None:
    mock_browser = MagicMock(name="browser")
    exported_payload = {
        "count": 1,
        "gbt7714": ["[1] 张三.智能时代的教育技术重构[J].教育研究,2025."],
        "endnote": [],
        "ris": "TY  - JOUR\nER  - \n",
        "records": [SAMPLE_JOURNAL_REC],
        "output_path": None,
    }
    with (
        patch("cnki_mcp.papers.export_citations", new=AsyncMock(return_value=exported_payload)),
        patch(
            "cnki_mcp.papers.push_to_agentero",
            new=AsyncMock(return_value={"success": True, "target": "agentero", "count": 1}),
        ) as mock_push,
    ):
        res = await save_to_library(
            mock_browser,
            target="agentero",
            export_ids=["ENC_1"],
            vault="v1",
            into="papers",
        )
    assert res["success"] is True
    assert res["gbt7714"] == exported_payload["gbt7714"]
    mock_push.assert_awaited_once()
