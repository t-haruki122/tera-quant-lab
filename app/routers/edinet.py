"""Read-only EDINET status, issuer disclosures and authenticated PDF proxy."""

import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_read_user
from app.clients.edinet_client import DOC_ID, EdinetClient, EdinetError
from app.config import get_settings
from app.database import get_db
from app.models.db_models import EdinetDocument, EdinetFiler
from app.routers.dependencies import limit_read_data_requests
from app.services.edinet_sync import sync_status
from app.timeutil import utc_iso
from app.validation import Symbol

router = APIRouter(tags=["EDINET"], dependencies=[Depends(limit_read_data_requests)])
_NAMES = {
    "220": "自己株券買付状況報告書",
    "230": "訂正自己株券買付状況報告書",
    "240": "公開買付届出書",
    "250": "訂正公開買付届出書",
    "260": "公開買付撤回届出書",
    "270": "公開買付報告書",
    "280": "訂正公開買付報告書",
    "290": "意見表明報告書",
    "300": "訂正意見表明報告書",
    "350": "大量保有報告書",
    "360": "訂正大量保有報告書",
}


@router.get("/edinet/status")
async def get_status(db: AsyncSession = Depends(get_db)):
    return await sync_status(db, get_settings())


@router.get("/stock/{symbol}/disclosures")
async def disclosures(symbol: Symbol, limit: int = Query(default=50, ge=1, le=200), db: AsyncSession = Depends(get_db)):
    settings = get_settings()
    result = {
        "symbol": symbol,
        "source": "EDINET（金融庁）",
        "edinet_code": None,
        "coverage": None,
        "items": [],
        "note": None,
    }
    if not settings.edinet_enabled:
        result["note"] = "EDINET連携は無効です。"
        return result
    if not settings.edinet_api_key:
        result["note"] = "EDINET APIキーが設定されていません。"
        return result
    if not re.fullmatch(r"[A-Z0-9]{4}\.T", symbol):
        result["note"] = "EDINETは日本株（.T）のみ対象です。"
        return result
    sec5 = symbol[:4] + "0"
    filer = await db.scalar(select(EdinetFiler).where(EdinetFiler.sec_code == sec5).order_by(EdinetFiler.last_seen.desc(), EdinetFiler.edinet_code.desc()).limit(1))
    codes = [filer.edinet_code] if filer else []
    result["edinet_code"] = codes[0] if codes else None
    state = await sync_status(db, settings, counts=False)
    if state["oldest_date"] and state["newest_date"]:
        result["coverage"] = {"oldest": state["oldest_date"], "newest": state["newest_date"]}
    if not codes:
        result["note"] = "企業コードを確認中です。EDINET同期の完了後に表示されます。"
        return result
    where = or_(
        (EdinetDocument.doc_type_code.in_(("220", "230", "290", "300")) & EdinetDocument.edinet_code.in_(codes)),
        (EdinetDocument.doc_type_code.in_(("350", "360")) & EdinetDocument.issuer_edinet_code.in_(codes)),
        (
            EdinetDocument.doc_type_code.in_(("240", "250", "260", "270", "280"))
            & EdinetDocument.subject_edinet_code.in_(codes)
        ),
    )
    rows = list(
        await db.scalars(
            select(EdinetDocument)
            .where(where, EdinetDocument.withdrawn.is_(False), EdinetDocument.hidden.is_(False))
            .order_by(EdinetDocument.submitted_at.desc(), EdinetDocument.doc_id.desc())
            .limit(limit)
        )
    )
    result["items"] = [
        {
            "doc_id": row.doc_id,
            "doc_type_code": row.doc_type_code,
            "type_name": _NAMES.get(row.doc_type_code or "", row.doc_description or "書類"),
            "category": "大量保有"
            if row.doc_type_code in ("350", "360")
            else "自社株買い"
            if row.doc_type_code in ("220", "230")
            else "TOB",
            "filer_name": row.filer_name,
            "submitted_at": utc_iso(row.submitted_at) if row.submitted_at else None,
            "description": row.doc_description,
            "pdf_available": bool(row.pdf_flag and row.legal_status in ("1", "2")),
            **(
                {"pdf_url": f"/edinet/documents/{row.doc_id}/pdf"}
                if row.pdf_flag and row.legal_status in ("1", "2")
                else {}
            ),
        }
        for row in rows
    ]
    if not rows:
        result["note"] = "同期済み期間に該当する開示はありません。"
    return result


@router.get("/edinet/documents/{doc_id}/pdf", dependencies=[Depends(get_read_user)])
async def disclosure_pdf(doc_id: str, db: AsyncSession = Depends(get_db)):
    if not DOC_ID.fullmatch(doc_id):
        raise HTTPException(404, "書類が見つかりません。")
    row = await db.get(EdinetDocument, doc_id)
    if row is None or row.withdrawn or row.hidden or row.doc_type_code not in _NAMES:
        raise HTTPException(404, "書類が見つかりません。")
    if not row.pdf_flag or row.legal_status not in ("1", "2"):
        raise HTTPException(404, "PDFを閲覧できません。")
    try:
        async with EdinetClient(get_settings()) as client:
            content = await client.pdf(doc_id)
    except EdinetError:
        raise HTTPException(502, "EDINETからPDFを取得できませんでした。") from None
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{doc_id}.pdf"', "Cache-Control": "private"},
    )
