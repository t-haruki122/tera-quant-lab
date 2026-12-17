from datetime import date, datetime

from pydantic import SecretStr

from app import database
from app.clients.edinet_client import EdinetError
from app.models.db_models import EdinetDocument, EdinetFiler
from app.routers import edinet as edinet_router
from app.services import edinet_sync as sync


def test_disclosures_notes_and_target_matching(client, settings):
    disabled = client.get("/stock/7203.T/disclosures").json()
    assert "APIキー" in disabled["note"]
    assert client.get("/stock/AAPL/disclosures").json()["note"]
    settings.edinet_api_key = SecretStr("offline-test-key")

    async def seed():
        async with database.AsyncSessionLocal.begin() as db:
            db.add(
                EdinetFiler(edinet_code="E72030", sec_code="72030", filer_name="Target", last_seen=date(2026, 12, 17))
            )
            db.add_all(
                [
                    EdinetDocument(
                        doc_id="S100ABCD",
                        file_date=date(2026, 12, 17),
                        doc_type_code="350",
                        edinet_code="E11111",
                        issuer_edinet_code="E72030",
                        filer_name="Reporter",
                        pdf_flag=True,
                        legal_status="1",
                        fetched_at=datetime(2026, 12, 17),
                    ),
                    EdinetDocument(
                        doc_id="S100ABCE",
                        file_date=date(2026, 12, 17),
                        doc_type_code="240",
                        edinet_code="E11111",
                        subject_edinet_code="E72030",
                        filer_name="Bidder",
                        pdf_flag=False,
                        legal_status="0",
                        fetched_at=datetime(2026, 12, 17),
                    ),
                ]
            )

    client.portal.call(seed)
    data = client.get("/stock/7203.T/disclosures").json()
    assert {item["category"] for item in data["items"]} == {"大量保有", "TOB"}
    assert data["source"] == "EDINET（金融庁）"
    assert any(item.get("pdf_url", "").startswith("/edinet/") for item in data["items"])


def test_pdf_proxy_auth_unknown_error_and_success(client, settings, users, monkeypatch):
    settings.edinet_api_key = SecretStr("private-api-key")
    url = "/edinet/documents/S100ABCD/pdf"
    assert client.get(url).status_code == 401

    async def seed():
        async with database.AsyncSessionLocal.begin() as db:
            db.add(
                EdinetDocument(
                    doc_id="S100ABCD",
                    file_date=date(2026, 12, 17),
                    doc_type_code="220",
                    pdf_flag=True,
                    legal_status="1",
                    fetched_at=datetime(2026, 12, 17),
                )
            )

    client.portal.call(seed)
    auth = users[0]["headers"]
    assert client.get("/edinet/documents/S100ZZZZ/pdf", headers=auth).status_code == 404

    class ErrorClient:
        def __init__(self, *_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def pdf(self, _):
            raise EdinetError("EDINET error")

    monkeypatch.setattr(edinet_router, "EdinetClient", ErrorClient)
    error = client.get(url, headers=auth)
    assert error.status_code == 502
    assert "private-api-key" not in error.text

    class GoodClient(ErrorClient):
        async def pdf(self, _):
            return b"%PDF-1.7 fixture"

    monkeypatch.setattr(edinet_router, "EdinetClient", GoodClient)
    success = client.get(url, headers=auth)
    assert success.status_code == 200
    assert success.headers["content-type"] == "application/pdf"
    assert success.headers["cache-control"] == "private"
    assert "inline" in success.headers["content-disposition"]


def test_pdf_proxy_hides_withdrawn_hidden_and_non_target_rows(client, settings, users):
    async def seed():
        async with database.AsyncSessionLocal.begin() as db:
            db.add_all([
                EdinetDocument(doc_id="S100ABCD", doc_type_code="220", withdrawn=True, pdf_flag=True, legal_status="1"),
                EdinetDocument(doc_id="S100ABCE", doc_type_code="220", hidden=True, pdf_flag=True, legal_status="1"),
                EdinetDocument(doc_id="S100ABCF", doc_type_code="100", pdf_flag=True, legal_status="1"),
            ])

    client.portal.call(seed)
    auth = users[0]["headers"]
    for doc_id in ("S100ABCD", "S100ABCE", "S100ABCF"):
        assert client.get(f"/edinet/documents/{doc_id}/pdf", headers=auth).status_code == 404


def test_sec_code_reuse_picks_newest_filer(client, settings):
    settings.edinet_api_key = SecretStr("offline-test-key")

    async def seed():
        async with database.AsyncSessionLocal.begin() as db:
            db.add_all([
                EdinetFiler(edinet_code="E00001", sec_code="99990", last_seen=date(2026, 1, 1)),
                EdinetFiler(edinet_code="E00002", sec_code="99990", last_seen=date(2026, 6, 1)),
                EdinetDocument(doc_id="S100ABCD", file_date=date(2026, 1, 1), doc_type_code="220",
                               edinet_code="E00001", pdf_flag=True, legal_status="1"),
                EdinetDocument(doc_id="S100ABCE", file_date=date(2026, 6, 1), doc_type_code="220",
                               edinet_code="E00002", pdf_flag=True, legal_status="1"),
            ])

    client.portal.call(seed)
    result = client.get("/stock/9999.T/disclosures").json()
    assert [item["doc_id"] for item in result["items"]] == ["S100ABCE"]
    assert result["edinet_code"] == "E00002"


def test_withdrawn_doc_is_not_listed_and_pdf_404(client, settings, users):
    settings.edinet_api_key = SecretStr("offline-test-key")

    async def seed():
        await database.upgrade_db()
        owner = sync._Lease()
        assert await owner.claim()
        await sync._save_day(owner, date(2026, 1, 5), [
            {
                "docID": "S100ABCD", "docTypeCode": "350", "edinetCode": "E11111", "secCode": "99990",
                "filerName": "Reporter", "issuerEdinetCode": "E99990", "submitDateTime": "2026-01-05 10:00",
                "pdfFlag": "1", "legalStatus": "1", "disclosureStatus": "0",
            }
        ], finalized=False)
        await sync._save_day(owner, date(2026, 1, 6), [
            {"docID": "S100WDRW", "parentDocID": "S100ABCD", "withdrawalStatus": "1"}
        ], finalized=False)
        await owner.release()
        async with database.AsyncSessionLocal.begin() as db:
            db.add(EdinetFiler(edinet_code="E99990", sec_code="99990", last_seen=date(2026, 1, 5)))

    client.portal.call(seed)
    assert client.get("/stock/9999.T/disclosures").json()["items"] == []
    assert client.get("/edinet/documents/S100ABCD/pdf", headers=users[0]["headers"]).status_code == 404
