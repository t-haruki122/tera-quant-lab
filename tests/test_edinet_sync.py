import asyncio
from datetime import date, datetime, timedelta

from pydantic import SecretStr
from sqlalchemy import delete, select

from app import database
from app.clients.edinet_client import EdinetAuthError, EdinetError
from app.models.db_models import EdinetDocument, EdinetFiler, EdinetSyncState
from app.services import edinet_sync as sync


def _record(doc_id="S100ABCD", **values):
    row = {
        "seqNumber": 1, "docID": doc_id, "edinetCode": "E11111", "secCode": "130A0",
        "filerName": "Issuer", "docTypeCode": "350", "docDescription": "大量保有報告書",
        "submitDateTime": "2026-12-16 10:00", "opeDateTime": None,
        "issuerEdinetCode": "E11111", "subjectEdinetCode": None, "parentDocID": None,
        "pdfFlag": "1", "legalStatus": "1", "withdrawalStatus": "0",
        "docInfoEditStatus": "0", "disclosureStatus": "0",
    }
    row.update(values)
    return row


def test_withdrawal_parent_is_sticky_in_both_orders(settings, async_db):
    _, sessions = async_db
    day1, day2 = date(2026, 12, 16), date(2026, 12, 17)
    original = _record()
    withdraw = _record("S100WDRW", parentDocID="S100ABCD", withdrawalStatus="1", docTypeCode=None,
                       edinetCode=None, secCode=None, filerName=None, submitDateTime=None)

    async def run():
        await database.upgrade_db()
        lease = sync._Lease()
        assert await lease.claim()
        await sync._save_day(lease, day1, [original], finalized=False)
        await sync._save_day(lease, day2, [withdraw], finalized=False)
        await sync._save_day(lease, day2, [withdraw], finalized=False)
        async with sessions() as db:
            doc = await db.get(EdinetDocument, "S100ABCD")
            assert doc.withdrawn is True
            assert await db.get(EdinetDocument, "S100WDRW") is None
        await lease.release()

    asyncio.run(run())


def test_original_after_withdrawal_keeps_withdrawn(settings, async_db):
    _, sessions = async_db
    day1, day2 = date(2026, 12, 16), date(2026, 12, 17)
    withdrawal = _record("S100WDRW", parentDocID="S100ABCD", withdrawalStatus="1", docTypeCode=None)

    async def run():
        await database.upgrade_db()
        lease = sync._Lease()
        assert await lease.claim()
        await sync._save_day(lease, day2, [withdrawal], finalized=False)
        for original in (
            _record(withdrawalStatus="2", edinetCode=None, secCode=None, filerName=None, docTypeCode=None,
                    submitDateTime=None, pdfFlag=None, legalStatus=None),
            _record(),
        ):
            await sync._save_day(lease, day1, [original], finalized=False)
            async with sessions() as db:
                doc = await db.get(EdinetDocument, "S100ABCD")
                assert doc.withdrawn is True
        await lease.release()

    asyncio.run(run())


def test_correction_latest_content_wins_and_reclassifies(settings, async_db):
    _, sessions = async_db
    d1, d2 = date(2026, 12, 16), date(2026, 12, 17)
    old = _record(issuerEdinetCode="E11111")
    edit = _record(issuerEdinetCode="E22222", docInfoEditStatus="1", opeDateTime="2026-12-17 12:00")

    async def run():
        await database.upgrade_db()
        lease = sync._Lease()
        assert await lease.claim()
        await sync._save_day(lease, d1, [old], finalized=False)
        await sync._save_day(lease, d2, [edit], finalized=False)
        async with sessions() as db:
            doc = await db.get(EdinetDocument, "S100ABCD")
            assert doc.issuer_edinet_code == "E22222"
            assert doc.content_rev_at == datetime(2026, 12, 17, 3, 0)
        await sync._save_day(lease, d2, [_record(docTypeCode="120", docInfoEditStatus="1",
                                                opeDateTime="2026-12-18 12:00")], finalized=False)
        async with sessions() as db:
            assert (await db.get(EdinetDocument, "S100ABCD")).doc_type_code == "120"
        await lease.release()

    asyncio.run(run())


def test_disclosure_event_creates_hidden_row(settings, async_db):
    _, sessions = async_db
    day = date(2026, 12, 17)

    async def run():
        await database.upgrade_db()
        lease = sync._Lease()
        assert await lease.claim()
        event = _record(disclosureStatus="1", opeDateTime="2026-12-17 12:00", docTypeCode=None,
                        submitDateTime=None, edinetCode=None, secCode=None, filerName=None)
        await sync._save_day(lease, day, [event], finalized=False)
        async with sessions() as db:
            row = await db.get(EdinetDocument, "S100ABCD")
            assert row is not None and row.hidden is True
            assert row.disclosure_rev_at == datetime(2026, 12, 17, 3, 0)
        await lease.release()

    asyncio.run(run())


def test_non_disclosure_start_and_lift_in_any_order(settings, async_db):
    _, sessions = async_db
    original = _record("S100ABCD", submitDateTime="2026-01-05 10:00", disclosureStatus="0")
    start = _record("S100ABCD", disclosureStatus="1", opeDateTime="2026-02-01 10:00")
    lift = _record("S100ABCD", disclosureStatus="3", opeDateTime="2026-03-01 10:00")
    cases = (
        ([original, start], True),
        ([start, _record("S100ABCD", disclosureStatus="2", submitDateTime="2026-01-05 10:00")], True),
        ([lift, start, original], False),
        ([original, start, lift], False),
        ([start, lift, _record("S100ABCD", disclosureStatus="2", submitDateTime="2026-01-05 10:00")], False),
    )

    async def run():
        await database.upgrade_db()
        for rows, hidden in cases:
            lease = sync._Lease()
            assert await lease.claim()
            for row in rows:
                day = date.fromisoformat(row.get("submitDateTime", "2026-01-05 10:00")[:10])
                if row.get("disclosureStatus") in ("1", "3"):
                    day = date.fromisoformat(row["opeDateTime"][:10])
                await sync._save_day(lease, day, [row], finalized=False)
            async with sessions() as db:
                doc = await db.get(EdinetDocument, "S100ABCD")
                assert doc.hidden is hidden
                await db.delete(doc)
                await db.commit()
            await lease.release()

    asyncio.run(run())


def test_today_and_yesterday_404_are_skipped_without_checkpoint(monkeypatch, settings, async_db):
    _, sessions = async_db
    today = date(2026, 12, 17)
    monkeypatch.setattr(sync, "today_jst", lambda: today)
    settings.edinet_api_key = SecretStr("offline-key")
    settings.edinet_history_days = 4

    class FakeClient:
        def __init__(self, config, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def documents(self, day):
            if day >= today - timedelta(days=1):
                raise EdinetError("not found", status_code=404)
            if day == today - timedelta(days=3) and getattr(self, "fail_older", False):
                raise EdinetError("not found", status_code=404)
            return []

    async def run():
        await database.upgrade_db()
        assert await sync.sync_edinet(settings, client_factory=FakeClient) == sync.SyncResult.COMPLETE
        async with sessions() as db:
            state = await sync._state(db)
            assert all(state.get(f"done:{(today - timedelta(days=n)).isoformat()}") == "1" for n in (2, 3, 4))
            assert f"done:{today.isoformat()}" not in state
            assert f"done:{(today - timedelta(days=1)).isoformat()}" not in state
            await db.execute(
                delete(EdinetSyncState).where(EdinetSyncState.key == f"done:{(today - timedelta(days=3)).isoformat()}")
            )
            await db.commit()
        FakeClient.fail_older = True
        assert await sync.sync_edinet(settings, client_factory=FakeClient) == sync.SyncResult.FAILED
        async with sessions() as db:
            state = await sync._state(db)
            assert state["last_error"] == "not found"

    asyncio.run(run())


def test_backfill_mapping_filtering_withdrawals_and_restart(monkeypatch, settings, async_db):
    engine, sessions = async_db
    today = date(2026, 12, 17)
    monkeypatch.setattr(sync, "today_jst", lambda: today)
    settings.edinet_api_key = SecretStr("offline-key")
    settings.edinet_history_days = 3
    requested = []

    class FakeClient:
        def __init__(self, config, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def documents(self, day):
            requested.append(day)
            if day == today:
                return [
                    {
                        "docID": "S100ABCD",
                        "docTypeCode": "350",
                        "docDescription": "large",
                        "edinetCode": "E11111",
                        "secCode": "130A0",
                        "filerName": "Filer",
                        "issuerEdinetCode": "E99999",
                        "pdfFlag": "1",
                        "legalStatus": "1",
                        "submitDateTime": "2026-12-17 10:30",
                    },
                    {
                        "docID": "S100ABCE",
                        "docTypeCode": "240",
                        "subjectEdinetCode": "E99999",
                        "edinetCode": "E11111",
                        "secCode": "130A0",
                        "filerName": "Filer",
                        "pdfFlag": "0",
                        "legalStatus": "0",
                    },
                    {
                        "docID": "S100ABCF",
                        "docTypeCode": "100",
                        "edinetCode": "E22222",
                        "secCode": "72030",
                        "filerName": "Issuer",
                    },
                    {
                        "docID": "S100ABCG",
                        "docTypeCode": "350",
                        "edinetCode": "E11111",
                        "secCode": "130A0",
                        "withdrawalStatus": "2",
                    },
                    {"docID": "S100ABCH", "docTypeCode": "350", "parentDocID": "S100ABCD", "withdrawalStatus": "1"},
                    {"docID": "S100ABCL", "docTypeCode": "350", "parentDocID": "S100ABCK", "withdrawalStatus": "1"},
                    {
                        "docID": "S100ABCI",
                        "docTypeCode": "350",
                        "edinetCode": "E11111",
                        "secCode": "130A0",
                        "disclosureStatus": "2",
                    },
                ]
                if day == today - timedelta(days=1):
                    return [
                        {
                            "docID": "S100ABCJ",
                            "docTypeCode": "100",
                            "edinetCode": "E11111",
                            "secCode": "72030",
                            "filerName": "Old name",
                        }
                    ]
                if day == today - timedelta(days=3):
                    return [
                        {
                            "docID": "S100ABCK",
                            "docTypeCode": "350",
                            "edinetCode": "E11111",
                            "secCode": "130A0",
                            "filerName": "Filer",
                        }
                    ]
            return []

    async def run():
        await database.upgrade_db()
        assert await sync.sync_edinet(settings, client_factory=FakeClient) == sync.SyncResult.COMPLETE
        assert requested == [today, today - timedelta(days=1), today - timedelta(days=2), today - timedelta(days=3)]
        requested.clear()
        assert await sync.sync_edinet(settings, client_factory=FakeClient) == sync.SyncResult.COMPLETE
        assert requested == [today, today - timedelta(days=1)]
        async with sessions() as db:
            docs = list(await db.scalars(select(EdinetDocument)))
            filers = list(await db.scalars(select(EdinetFiler)))
            assert {doc.doc_id for doc in docs} == {"S100ABCD", "S100ABCG", "S100ABCI", "S100ABCK"}
            assert next(doc for doc in docs if doc.doc_id == "S100ABCD").withdrawn is True
            assert next(doc for doc in docs if doc.doc_id == "S100ABCK").withdrawn is True
            assert next(doc for doc in docs if doc.doc_id == "S100ABCG").withdrawn is True
            latest = next(f for f in filers if f.edinet_code == "E11111")
            assert latest.sec_code == "130A0" and latest.filer_name == "Filer"
            status = await sync.sync_status(db, settings)
            assert status["completed_dates"] == 2

    asyncio.run(run())


def test_auth_error_stops_and_is_reported(monkeypatch, settings, async_db):
    _, sessions = async_db
    today = date(2026, 12, 17)
    monkeypatch.setattr(sync, "today_jst", lambda: today)
    settings.edinet_api_key = SecretStr("secret")
    settings.edinet_history_days = 10
    calls = []

    class Broken:
        def __init__(self, config, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def documents(self, day):
            calls.append(day)
            raise EdinetAuthError("EDINET key rejected")

    async def run():
        await database.upgrade_db()
        assert await sync.sync_edinet(settings, client_factory=Broken) == sync.SyncResult.FAILED
        assert len(calls) == 1
        async with sessions() as db:
            state = await sync._state(db)
            assert "key rejected" in state["last_error"]

    asyncio.run(run())
