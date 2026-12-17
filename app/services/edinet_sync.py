"""Resumable daily EDINET metadata sync with a SQLite lease."""

import asyncio
import logging
import re
from datetime import UTC, date, datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.sqlite import insert

from app import database
from app.clients.edinet_client import DOC_ID, EdinetClient, EdinetError
from app.config import Settings
from app.models.db_models import EdinetDocument, EdinetFiler, EdinetSyncState
from app.timeutil import to_db, utc_iso, utcnow

logger = logging.getLogger(__name__)
_JST = timezone(timedelta(hours=9))
_LEASE = "sync_lease"
_duration = timedelta(minutes=10)
_process_lock = asyncio.Lock()
_TARGET_TYPES = {"220", "230", "240", "250", "260", "270", "280", "290", "300", "350", "360"}


def today_jst() -> date:
    return utcnow().astimezone(_JST).date()


async def _state(db):
    rows = await db.execute(select(EdinetSyncState.key, EdinetSyncState.value).where(EdinetSyncState.key != _LEASE))
    return {key: value for key, value in rows}


class _Lease:
    def __init__(self):
        self.token = uuid4().hex

    def value(self):
        return (to_db() + _duration).isoformat(timespec="microseconds") + self.token

    def owner(self):
        return (EdinetSyncState.key == _LEASE) & (func.substr(EdinetSyncState.value, 27) == self.token)

    async def claim(self):
        now = to_db()
        stmt = insert(EdinetSyncState).values(key=_LEASE, value=self.value())
        claim = stmt.on_conflict_do_update(
            index_elements=["key"],
            set_={"value": stmt.excluded.value},
            where=func.substr(EdinetSyncState.value, 1, 26) <= now.isoformat(timespec="microseconds"),
        ).returning(EdinetSyncState.key)
        async with database.AsyncSessionLocal.begin() as db:
            return await db.scalar(claim) == _LEASE

    async def fence(self, db):
        now = to_db()
        stmt = (
            update(EdinetSyncState)
            .where(self.owner(), func.substr(EdinetSyncState.value, 1, 26) > now.isoformat(timespec="microseconds"))
            .values(value=self.value())
            .returning(EdinetSyncState.key)
        )
        if await db.scalar(stmt) != _LEASE:
            raise EdinetError("EDINET同期ロックの有効期限が切れました")

    async def before_request(self):
        async with database.AsyncSessionLocal.begin() as db:
            await self.fence(db)

    async def release(self):
        async with database.AsyncSessionLocal.begin() as db:
            await db.execute(delete(EdinetSyncState).where(self.owner()))


async def _set(lease: _Lease, values: dict[str, str]):
    async with database.AsyncSessionLocal.begin() as db:
        await lease.fence(db)
        stmt = insert(EdinetSyncState)
        await db.execute(
            stmt.on_conflict_do_update(index_elements=["key"], set_={"value": stmt.excluded.value}),
            [{"key": k, "value": v} for k, v in values.items()],
        )


def _parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=_JST).astimezone(UTC).replace(tzinfo=None)
    except ValueError:
        return None


async def _save_day(lease: _Lease, day: date, rows: list[dict], *, finalized: bool):
    fetched = to_db()
    disclosure_day_rev = datetime.combine(day, datetime.min.time(), _JST).astimezone(UTC).replace(tzinfo=None)
    async with database.AsyncSessionLocal.begin() as db:
        await lease.fence(db)
        for row in rows:
            code, sec, name = row.get("edinetCode"), row.get("secCode"), row.get("filerName")
            if isinstance(code, str) and isinstance(sec, str) and len(sec) == 5:
                stmt = insert(EdinetFiler).values(edinet_code=code, sec_code=sec, filer_name=name, last_seen=day)
                await db.execute(stmt.on_conflict_do_update(index_elements=["edinet_code"], set_={
                    "sec_code": case((stmt.excluded.last_seen >= EdinetFiler.last_seen, stmt.excluded.sec_code), else_=EdinetFiler.sec_code),
                    "filer_name": case((stmt.excluded.last_seen >= EdinetFiler.last_seen, func.coalesce(stmt.excluded.filer_name, EdinetFiler.filer_name)), else_=EdinetFiler.filer_name),
                    "last_seen": func.max(EdinetFiler.last_seen, stmt.excluded.last_seen),
                }))
            doc_id = row.get("docID")
            parent = row.get("parentDocID")
            withdrawal = row.get("withdrawalStatus")
            if withdrawal == "1" and isinstance(parent, str) and DOC_ID.fullmatch(parent):
                stmt = insert(EdinetDocument).values(doc_id=parent, withdrawn=True)
                await db.execute(stmt.on_conflict_do_update(index_elements=["doc_id"], set_={"withdrawn": True}))
                continue
            target_ids = []
            if withdrawal == "2" and isinstance(doc_id, str) and DOC_ID.fullmatch(doc_id):
                target_ids.append(doc_id)
            for target_id in target_ids:
                stmt = insert(EdinetDocument).values(doc_id=target_id, withdrawn=True)
                await db.execute(stmt.on_conflict_do_update(index_elements=["doc_id"], set_={"withdrawn": True}))
            if not isinstance(doc_id, str) or not DOC_ID.fullmatch(doc_id):
                continue
            existing = await db.get(EdinetDocument, doc_id)
            edit = row.get("docInfoEditStatus") == "1"
            content_rev = _parse_time(row.get("opeDateTime")) if edit else _parse_time(row.get("submitDateTime"))
            disclosure_status = row.get("disclosureStatus")
            disclosure_event = disclosure_status in ("1", "3")
            disclosure_normal = disclosure_status in ("0", "2") and not edit
            hidden_value = (disclosure_status in ("1", "2")) if disclosure_event or disclosure_normal else None
            disclosure_rev = _parse_time(row.get("opeDateTime")) if disclosure_event else disclosure_day_rev
            has_content = content_rev is not None and (row.get("docTypeCode") in _TARGET_TYPES or existing is not None or disclosure_event)
            if existing is None and (has_content or hidden_value is not None):
                existing = EdinetDocument(doc_id=doc_id, withdrawn=False, hidden=False)
                db.add(existing)
                await db.flush()
            if existing is None:
                continue
            if content_rev is not None and has_content and (existing.content_rev_at is None or content_rev >= existing.content_rev_at):
                existing.file_date = day
                existing.seq_number = row.get("seqNumber")
                existing.edinet_code = code
                existing.sec_code = sec
                existing.filer_name = name
                existing.doc_type_code = row.get("docTypeCode")
                existing.doc_description = row.get("docDescription")
                existing.submitted_at = _parse_time(row.get("submitDateTime"))
                existing.issuer_edinet_code = row.get("issuerEdinetCode")
                existing.subject_edinet_code = row.get("subjectEdinetCode")
                existing.parent_doc_id = parent
                existing.pdf_flag = row.get("pdfFlag") == "1"
                existing.legal_status = row.get("legalStatus")
                existing.fetched_at = fetched
                existing.content_rev_at = content_rev
            if hidden_value is not None and disclosure_rev is not None and (existing.disclosure_rev_at is None or disclosure_rev >= existing.disclosure_rev_at):
                existing.hidden = hidden_value
                existing.disclosure_rev_at = disclosure_rev
            if withdrawal == "2":
                existing.withdrawn = True

        if finalized:
            stmt = insert(EdinetSyncState).values(key=f"done:{day.isoformat()}", value="1")
            await db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": "1"}))
        st = insert(EdinetSyncState)
        await db.execute(st.on_conflict_do_update(index_elements=["key"], set_={"value": st.excluded.value}), [
            {"key": "last_success_at", "value": utc_iso(fetched)}, {"key": "last_synced_date", "value": day.isoformat()},
            {"key": f"fetched:{day.isoformat()}", "value": "1"},
        ])


class SyncResult:
    COMPLETE = "complete"
    BUSY = "busy"
    FAILED = "failed"
    DISABLED = "disabled"


async def sync_edinet(settings: Settings, *, client_factory=EdinetClient):
    if not settings.edinet_active:
        return SyncResult.DISABLED
    if _process_lock.locked():
        return SyncResult.BUSY
    async with _process_lock:
        lease = _Lease()
        acquired = False
        try:
            acquired = await lease.claim()
            if not acquired:
                return SyncResult.BUSY
            today = today_jst()
            start = today - timedelta(days=settings.edinet_history_days)
            await _set(lease, {"window_start": start.isoformat(), "window_end": today.isoformat()})
            async with database.AsyncSessionLocal() as db:
                state = await _state(db)
            async with client_factory(settings, before_request=lease.before_request) as client:
                for offset in range(settings.edinet_history_days + 1):
                    day = today - timedelta(days=offset)
                    if day <= today - timedelta(days=2) and state.get(f"done:{day.isoformat()}") == "1":
                        continue
                    try:
                        rows = await client.documents(day)
                    except EdinetError as exc:
                        if getattr(exc, "status_code", None) == 404 and day >= today - timedelta(days=1):
                            continue
                        raise
                    await _save_day(lease, day, rows, finalized=day <= today - timedelta(days=2))
            await _set(lease, {"last_error": "", "last_run_finished_at": utc_iso()})
            return SyncResult.COMPLETE
        except Exception as exc:
            message = str(exc) if isinstance(exc, EdinetError) else "EDINET同期中に予期しないエラーが発生しました"
            logger.warning("%s", message)
            if acquired:
                try:
                    await _set(lease, {"last_error": message, "last_run_finished_at": utc_iso()})
                except Exception:
                    logger.warning("EDINET同期エラーを保存できませんでした")
            return SyncResult.FAILED
        finally:
            if acquired:
                try:
                    await lease.release()
                except Exception:
                    logger.warning("EDINET同期ロックを解放できませんでした")


async def sync_edinet_periodically(settings: Settings):
    while True:
        await sync_edinet(settings)
        await asyncio.sleep(settings.edinet_sync_interval_minutes * 60)


async def sync_status(db, settings: Settings, *, counts: bool = True):
    state = await _state(db) if settings.edinet_active else {}
    today = today_jst()
    start = today - timedelta(days=settings.edinet_history_days)
    completed = (
        sum(
            state.get(f"done:{(today - timedelta(days=offset)).isoformat()}") == "1"
            for offset in range(settings.edinet_history_days + 1)
        )
        if settings.edinet_active
        else 0
    )
    covered = sorted(
        key.removeprefix("fetched:")
        for key, value in state.items()
        if key.startswith("fetched:")
        and value == "1"
        and start.isoformat() <= key.removeprefix("fetched:") <= today.isoformat()
    )
    safe_error = state.get("last_error") or None
    if safe_error and settings.edinet_api_key:
        safe_error = safe_error.replace(settings.edinet_api_key.get_secret_value(), "[非表示]")
    if safe_error:
        safe_error = re.sub(r"(?i)(Subscription-Key=)[^&\s]+", r"\1[非表示]", safe_error)
    result = {
        "enabled": settings.edinet_enabled,
        "active": settings.edinet_active,
        "configured": bool(settings.edinet_api_key),
        "completed_dates": completed or 0,
        "planned_dates": settings.edinet_history_days + 1,
        "oldest_date": covered[0] if covered else None,
        "newest_date": covered[-1] if covered else None,
        "last_success_at": state.get("last_success_at"),
        "last_error": safe_error,
        "next_run": utc_iso(
            datetime.fromisoformat(state["last_run_finished_at"].removesuffix("Z"))
            + timedelta(minutes=settings.edinet_sync_interval_minutes)
        )
        if settings.edinet_active and state.get("last_run_finished_at")
        else None,
        "documents_count": 0,
        "filers_count": 0,
    }
    if counts and settings.edinet_active:
        result["documents_count"] = await db.scalar(select(func.count()).select_from(EdinetDocument).where(
            EdinetDocument.withdrawn.is_(False), EdinetDocument.hidden.is_(False),
            EdinetDocument.doc_type_code.in_(_TARGET_TYPES),
        )) or 0
        result["filers_count"] = await db.scalar(select(func.count()).select_from(EdinetFiler)) or 0
    return result
