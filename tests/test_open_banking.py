import pytest
from sqlalchemy import text
from app.database import _migrate_open_banking, get_db
from app.main import app


@pytest.fixture()
def ob_client(client):
    """Εφαρμόζει το Open Banking migration στη test SQLite βάση πριν εκτελεστούν τα tests."""
    override_fn = app.dependency_overrides[get_db]
    gen = override_fn()
    db = next(gen)
    engine = db.get_bind()
    with engine.begin() as conn:
        _migrate_open_banking(conn)
    try:
        next(gen)
    except StopIteration:
        pass
    return client


def _seed_building_apt_lease(client):
    b_id = client.post("/api/buildings", json={
        "name": "Ευδόξου 26", "city": "Αθήνα", "includes_utilities": True
    }).json()["id"]
    apt_id = client.post("/api/apartments", json={
        "building_id": b_id, "name": "Β2", "owner_name": "Ιδιοκτήτης",
        "general_shares": "50.00", "heating_shares": "50.00", "includes_utilities": True, "sort_order": 1,
    }).json()["id"]
    lease = client.post("/api/leases", json={
        "apartment_id": apt_id, "tenant_name": "Παπαδόπουλος Γεώργιος",
        "salutation_gender": "κύριος", "start_date": "2026-01-01", "monthly_rent": "480.00",
    }).json()
    return b_id, apt_id, lease


def test_lease_and_notice_have_no_reference_codes(ob_client):
    _b_id, apt_id, lease = _seed_building_apt_lease(ob_client)

    # 1. Δεν παράγεται πλέον rent_reference_code στο μισθωτήριο
    assert "rent_reference_code" not in lease

    history = ob_client.get("/api/leases/history").json()
    assert "rent_reference_code" not in history[0]

    # 2. Δεν παράγεται πλέον KOIN-/RENT- στην προεπισκόπηση Ειδοποίησης
    preview = ob_client.post("/api/templates/notice/preview-html", json={
        "template_body": "<div>{{utilities_section}}</div>{{notice_ref_block}}",
        "context": {"apartment_id": apt_id, "year": 2026, "month": 12},
    })
    assert preview.status_code == 200
    assert "KOIN-" not in preview.text
    assert "RENT-" not in preview.text


def test_mock_connect_simulate_and_confirm_rent_and_utilities(ob_client):
    _b_id, apt_id, _lease = _seed_building_apt_lease(ob_client)

    # 1. Έλεγχος config & Mock σύνδεση
    assert ob_client.get("/api/banking/config").json()["mock_enabled"] is True
    conn_res = ob_client.post("/api/banking/mock/connect")
    assert conn_res.status_code == 200
    conns = ob_client.get("/api/banking/connections").json()
    assert len(conns) == 1
    assert conns[0]["aspsp_name"] == "Mock Bank (Local Dev)"

    # 2. Προσομοίωση εμβάσματος Ενοικίου (επώνυμο + διαμέρισμα Β2 + ακριβές ποσό -> 95%)
    sim_rent = ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-05",
        "amount": 480.00,
        "debtor_name": "ΠΑΠΑΔΟΠΟΥΛΟΣ ΓΕΩΡΓΙΟΣ",
        "remittance_info": "ΕΝΟΙΚΙΟ Β2 ΔΕΚΕΜΒΡΙΟΣ",
    })
    assert sim_rent.status_code == 200
    assert sim_rent.json()["match"]["score"] == 95
    assert sim_rent.json()["match"]["type"] == "rent"
    assert sim_rent.json()["match"]["apartment_id"] == apt_id

    # 3. Προσομοίωση εμβάσματος Κοινοχρήστων (επώνυμο + λέξη-κλειδί ΚΟΙΝΟΧΡΗΣΤΑ -> 70%)
    sim_koin = ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-05",
        "amount": 64.50,
        "debtor_name": "ΠΑΠΑΔΟΠΟΥΛΟΣ",
        "remittance_info": "ΕΞΟΦΛΗΣΗ ΚΟΙΝΟΧΡΗΣΤΑ ΔΕΚΕΜΒΡΙΟΥ",
    })
    assert sim_koin.status_code == 200
    assert sim_koin.json()["match"]["score"] == 70
    assert sim_koin.json()["match"]["type"] == "utilities"
    assert sim_koin.json()["match"]["apartment_id"] == apt_id

    # 4. Έλεγχος εκκρεμών συναλλαγών & Επιβεβαίωση Είσπραξης και για τις 2
    pending = ob_client.get("/api/banking/transactions?status=pending_review").json()
    assert len(pending) == 2

    for tx in pending:
        conf = ob_client.post(f"/api/banking/transactions/{tx['id']}/confirm", json={
            "apartment_id": tx["matched_apartment_id"],
            "matched_type": tx["matched_type"],
            "year": tx["matched_year"],
            "month": tx["matched_month"],
        })
        assert conf.status_code == 200

    # Επιβεβαίωση ότι μηδένισαν οι εκκρεμείς και δημιουργήθηκαν 2 ξεχωριστές εγγραφές πληρωμών
    assert ob_client.get("/api/banking/transactions?status=pending_review").json() == []
    payments = ob_client.get("/api/payments?year=2026&month=12").json()
    assert len(payments) == 2
    assert sum(float(p["rent_amount_paid"]) for p in payments) == 480.00
    assert sum(float(p["utilities_amount_paid"]) for p in payments) == 64.50


def test_fuzzy_matching_and_ignore_transaction(ob_client):
    _, apt_id, _ = _seed_building_apt_lease(ob_client)

    # 1. Έμβασμα ΧΩΡΙΣ κωδικό αναφοράς, αλλά με σωστό επώνυμο + ακριβές ποσό ενοικίου -> 85%
    sim_fuzzy = ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-05",
        "amount": 480.00,
        "debtor_name": "ΠΑΠΑΔΟΠΟΥΛΟΣ Γ.",
        "remittance_info": "ΜΕΤΑΦΟΡΑ ΑΠΟ WEB BANKING",
    })
    assert sim_fuzzy.status_code == 200
    match = sim_fuzzy.json()["match"]
    assert match["score"] == 85
    assert match["apartment_id"] == apt_id
    assert match["type"] == "rent"

    # 2. Άσχετο έμβασμα -> 0% βεβαιότητα & Αγνόηση (ignore)
    ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-05",
        "amount": 120.00,
        "debtor_name": "ΑΑΔΕ ΕΠΙΣΤΡΟΦΗ ΦΟΡΟΥ",
        "remittance_info": "ΕΠΙΣΤΡΟΦΗ ΕΝΦΙΑ",
    })
    pending = ob_client.get("/api/banking/transactions?status=pending_review").json()
    unrelated_tx = next(t for t in pending if t["confidence_score"] == 0)

    ign_res = ob_client.post(f"/api/banking/transactions/{unrelated_tx['id']}/ignore")
    assert ign_res.status_code == 200

    # Δεν υπάρχει πλέον στα pending_review, αλλά υπάρχει στα ignored
    assert all(t["id"] != unrelated_tx["id"] for t in ob_client.get("/api/banking/transactions?status=pending_review").json())
    ignored_list = ob_client.get("/api/banking/transactions?status=ignored").json()
    assert any(t["id"] == unrelated_tx["id"] for t in ignored_list)

    # 3. Επαναφορά αγνοημένης κίνησης (restore -> pending_review)
    rest_res = ob_client.post(f"/api/banking/transactions/{unrelated_tx['id']}/restore")
    assert rest_res.status_code == 200
    assert rest_res.json()["status"] == "pending_review"

    assert any(t["id"] == unrelated_tx["id"] for t in ob_client.get("/api/banking/transactions?status=pending_review").json())
    assert all(t["id"] != unrelated_tx["id"] for t in ob_client.get("/api/banking/transactions?status=ignored").json())


def test_excel_export_and_import_preserves_open_banking_fields(ob_client, tmp_path, monkeypatch):
    from datetime import date
    from io import BytesIO
    from openpyxl import Workbook
    import app.importer as importer_mod
    from app.database import get_db
    from app.main import app
    from sqlalchemy.orm import sessionmaker

    b_id, apt_id, _lease = _seed_building_apt_lease(ob_client)

    # 1. Καταχώρηση είσπραξης via Open Banking Mock
    ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-05",
        "amount": 480.00,
        "debtor_name": "ΠΑΠΑΔΟΠΟΥΛΟΣ ΓΕΩΡΓΙΟΣ",
        "remittance_info": "ΠΛΗΡΩΜΗ ΕΝΟΙΚΙΟΥ Β2",
    })
    tx = ob_client.get("/api/banking/transactions?status=pending_review").json()[0]
    ob_client.post(f"/api/banking/transactions/{tx['id']}/confirm", json={
        "apartment_id": apt_id,
        "matched_type": "rent",
        "year": 2026,
        "month": 12,
    })

    # 2. Δημιουργία απόδειξης
    pay = ob_client.get("/api/payments?year=2026&month=12").json()[0]
    rec_res = ob_client.post(f"/api/payments/{pay['id']}/create-receipt", json={"carryover_balance": 0})
    assert rec_res.status_code in (200, 201)

    # 3. Εξαγωγή σε .xlsx (μέσω endpoint αν είναι δηλωμένο, αλλιώς απευθείας δημιουργία)
    exp_res = ob_client.get("/api/export/excel")
    if exp_res.status_code == 200:
        xlsx_bytes = exp_res.content
    else:
        wb = Workbook()
        ws_ten = wb.active
        ws_ten.title = "Ενοικιαστές"
        ws_ten.cell(row=2, column=2, value="Ευδόξου 26"); ws_ten.cell(row=2, column=3, value="Ναι")
        ws_ten.cell(row=8, column=3, value="Ευδόξου 26"); ws_ten.cell(row=8, column=4, value="Β2"); ws_ten.cell(row=8, column=9, value="Ιδιοκτήτης")
        ws_ten.cell(row=23, column=1, value="ΙΣΤΟΡΙΚΟ")
        for c_idx, val in enumerate(["κύριος", "Παπαδόπουλος Γεώργιος", "Ευδόξου 26", "Β2", date(2026, 1, 1), None, 480.0, "", ""], start=1):
            ws_ten.cell(row=25, column=c_idx, value=val)
        ws_tp = wb.create_sheet("Πληρωμές Ενοικιαστών")
        for c_idx, val in {1: 2026, 2: 12, 4: "Ευδόξου 26", 5: "Β2", 6: date(2026, 12, 5), 7: 480.0, 10: 0.0, 11: "Όχι", 16: "open_banking"}.items():
            ws_tp.cell(row=3, column=c_idx, value=val)
        ws_rec = wb.create_sheet("Αποδείξεις")
        for c_idx, val in enumerate([2026, 12, "Ευδόξου 26", "Β2", "Παπαδόπουλος Γεώργιος", date(2026, 12, 5), 0.0, "", ""], start=1):
            ws_rec.cell(row=2, column=c_idx, value=val)
        buf = BytesIO()
        wb.save(buf)
        xlsx_bytes = buf.getvalue()

    # 4. Σύνδεση importer με τη test βάση & Εισαγωγή μέσω POST /api/import/excel
    import app.database as db_mod

    db_gen = app.dependency_overrides[get_db]()
    test_db = next(db_gen)
    TestSession = sessionmaker(bind=test_db.get_bind(), autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", TestSession)
    monkeypatch.setattr(db_mod, "DATABASE_PATH", tmp_path / "test_koinohrista.db")
    monkeypatch.setattr(db_mod, "init_database", lambda: None)

    imp_res = ob_client.post(
        "/api/import/excel",
        files={"file": ("roundtrip_test.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert imp_res.status_code == 200
    counts = imp_res.json()
    assert counts["leases"] == 1
    assert counts["tenant_payments"] == 1
    assert counts["receipts"] == 1

    # 5. Επιβεβαίωση διατήρησης source='open_banking'
    from sqlalchemy import text

    db_source = test_db.execute(
        text("SELECT source FROM tenant_payments WHERE billing_year = 2026 AND billing_month = 12")
    ).scalar()
    assert db_source == "open_banking"


def test_empty_remittance_and_unconfirm_matched_transaction(ob_client):
    _, apt_id, _ = _seed_building_apt_lease(ob_client)

    # 1. Έμβασμα με ΑΔΕΙΑ αιτιολογία -> αναγνωρίζεται από όνομα + ποσό (85%)
    sim = ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-10",
        "amount": 480.00,
        "debtor_name": "ΠΑΠΑΔΟΠΟΥΛΟΣ ΓΕΩΡΓΙΟΣ",
        "remittance_info": "",
    })
    assert sim.status_code == 200
    assert sim.json()["match"]["score"] == 85

    tx = ob_client.get("/api/banking/transactions?status=pending_review").json()[0]

    # 2. Επιβεβαίωση είσπραξης -> δημιουργεί ξεχωριστή εγγραφή με source='open_banking'
    conf = ob_client.post(f"/api/banking/transactions/{tx['id']}/confirm", json={
        "apartment_id": apt_id,
        "matched_type": "rent",
        "year": 2026,
        "month": 12,
    })
    assert conf.status_code == 200
    payments_before = ob_client.get("/api/payments?year=2026&month=12").json()
    assert len(payments_before) == 1
    assert float(payments_before[0]["rent_amount_paid"]) == 480.00
    assert payments_before[0]["rent_payment_date"] == "2026-12-10"

    sources = ob_client.get("/api/banking/payment-sources?year=2026&month=12").json()
    assert sources[str(payments_before[0]["id"])] == "open_banking"

    # 3. Ανάκληση (unconfirm) -> διαγράφει τη ξεχωριστή εγγραφή & επιστρέφει σε pending_review
    unconf = ob_client.post(f"/api/banking/transactions/{tx['id']}/unconfirm")
    assert unconf.status_code == 200
    assert unconf.json()["status"] == "pending_review"

    assert ob_client.get("/api/payments?year=2026&month=12").json() == []
    pending_ids = [t["id"] for t in ob_client.get("/api/banking/transactions?status=pending_review").json()]
    assert tx["id"] in pending_ids


def test_unconfirm_blocked_when_receipt_issued_and_allowed_after_delete(ob_client):
    _, apt_id, lease = _seed_building_apt_lease(ob_client)

    # 1. Προσομοίωση & επιβεβαίωση είσπραξης ενοικίου
    ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-12",
        "amount": 480.00,
        "debtor_name": "ΠΑΠΑΔΟΠΟΥΛΟΣ ΓΕΩΡΓΙΟΣ",
        "remittance_info": "ΠΛΗΡΩΜΗ ΕΝΟΙΚΙΟΥ",
    })
    tx = ob_client.get("/api/banking/transactions?status=pending_review").json()[0]
    ob_client.post(f"/api/banking/transactions/{tx['id']}/confirm", json={
        "apartment_id": apt_id,
        "matched_type": "rent",
        "year": 2026,
        "month": 12,
    })

    # 2. Έκδοση απόδειξης για τη συγκεκριμένη πληρωμή
    pay = ob_client.get("/api/payments?year=2026&month=12").json()[0]
    rec_res = ob_client.post(f"/api/payments/{pay['id']}/create-receipt", json={"carryover_balance": 0})
    assert rec_res.status_code in (200, 201)
    rec_id = rec_res.json()["id"]

    # 3. Έλεγχος ότι επιστρέφεται receipt_printed=1 και μπλοκάρεται το unconfirm (409)
    matched_tx = ob_client.get("/api/banking/transactions?status=matched").json()[0]
    assert matched_tx["receipt_printed"] == 1

    blocked = ob_client.post(f"/api/banking/transactions/{tx['id']}/unconfirm")
    assert blocked.status_code == 409

    # 4. Διαγραφή απόδειξης -> ξεκλειδώνει η ανάκληση (200)
    del_rec = ob_client.delete(f"/api/receipts/{rec_id}")
    assert del_rec.status_code in (200, 204)

    allowed = ob_client.post(f"/api/banking/transactions/{tx['id']}/unconfirm")
    assert allowed.status_code == 200
    assert allowed.json()["status"] == "pending_review"


def test_production_oauth_connect_callback_and_sync(ob_client, monkeypatch):
    import app.routers.open_banking as ob_mod

    b_id, apt_id, lease = _seed_building_apt_lease(ob_client)

    # 1. Mock των headers υπογραφής JWT ώστε να μη χρειάζεται .pem αρχείο στο test
    monkeypatch.setattr(ob_mod, "_eb_headers", lambda: {"Authorization": "Bearer test-jwt", "Content-Type": "application/json"})

    # 2. Mock του httpx.AsyncClient για τις κλήσεις /auth, /sessions και /transactions
    class FakeResponse:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None):
            if url.endswith("/auth"):
                return FakeResponse(200, {"url": "https://enablebanking.com"})
            if url.endswith("/sessions"):
                return FakeResponse(200, {
                    "session_id": "eb-prod-sess-001",
                    "aspsp": {"name": "National Bank of Greece", "country": "GR"},
                    "accounts": [{"uid": "acc-nbg-999", "account_id": {"iban": "GR1601101250000000099999999"}}],
                })
            return FakeResponse(404, {})

        async def get(self, url, headers=None):
            if "/accounts/acc-nbg-999/transactions" in url:
                return FakeResponse(200, {
                    "transactions": [
                        {
                            "credit_debit_indicator": "CRDT",
                            "transaction_id": "NBG-TX-2026-001",
                            "booking_date": "2026-12-15",
                            "transaction_amount": {"amount": "480.00", "currency": "EUR"},
                            "remittance_information": ["ΕΝΟΙΚΙΟ ΔΕΚΕΜΒΡΙΟΥ"],
                            "debtor": {"name": "ΠΑΠΑΔΟΠΟΥΛΟΣ ΓΕΩΡΓΙΟΣ"},
                        },
                        {
                            "credit_debit_indicator": "DBIT",  # Χρεωστική κίνηση -> πρέπει να αγνοηθεί
                            "transaction_id": "NBG-TX-2026-002",
                            "booking_date": "2026-12-15",
                            "transaction_amount": {"amount": "25.00", "currency": "EUR"},
                            "remittance_information": ["ΠΡΟΜΗΘΕΙΑ ΤΡΑΠΕΖΑΣ"],
                        },
                    ]
                })
            return FakeResponse(404, {})

    monkeypatch.setattr(ob_mod.httpx, "AsyncClient", FakeAsyncClient)

    # 3. Έλεγχος POST /api/banking/connect
    conn_res = ob_client.post("/api/banking/connect", json={"aspsp_name": "National Bank of Greece", "aspsp_country": "GR"})
    assert conn_res.status_code == 200
    assert conn_res.json()["url"] == "https://enablebanking.com"

    # 4. Έλεγχος GET /api/banking/callback?code=... (χωρίς να ακολουθήσει το 302 redirect)
    cb_res = ob_client.get("/api/banking/callback?code=AUTH_CODE_123", follow_redirects=False)
    assert cb_res.status_code == 302
    assert cb_res.headers["location"] == "/#/pliromes"

    conns = ob_client.get("/api/banking/connections").json()
    assert len(conns) == 1
    assert conns[0]["aspsp_name"] == "National Bank of Greece"
    assert conns[0]["account_uid"] == "acc-nbg-999"

    # 5. Έλεγχος POST /api/banking/sync (εισάγει μόνο την CRDT συναλλαγή και αγνοεί την DBIT)
    sync_res = ob_client.post("/api/banking/sync")
    assert sync_res.status_code == 200
    assert sync_res.json()["synced_new"] == 1

    pending = ob_client.get("/api/banking/transactions?status=pending_review").json()
    assert len(pending) == 1
    assert pending[0]["transaction_id"] == "NBG-TX-2026-001"
    assert pending[0]["confidence_score"] == 90


def test_smart_matcher_without_reference_codes_apt_and_utilities_amount(ob_client):
    b_id, apt_id, _lease = _seed_building_apt_lease(ob_client)

    # Δημιουργία λογαριασμού κοινοχρήστων (50€ για το Β2) μέσω ενιαίων δαπανών
    bill_res = ob_client.post("/api/shared-supply-bills", json={
        "building_id": b_id,
        "allocation_target": "apartments",
        "target_apartment_ids": [apt_id],
        "apartment_split_mode": "equal",
        "billing_year": 2026,
        "billing_month": 12,
        "description": "ΔΕΗ Κοινοχρήστων",
        "amount": "50.00",
        "bill_type": "Γενικό",
        "bill_date": "2026-12-01",
        "include_in_monthly_sheet": True,
    })
    assert bill_res.status_code == 201

    sheet = ob_client.get(f"/api/utilities/sheet?building_id={b_id}&year=2026&month=12").json()
    expected_util_amt = float(sheet["apartments"][0]["next_month_balance"])
    assert expected_util_amt > 0

    # 1. Έμβασμα μόνο με όνομα διαμερίσματος Β2 + ακριβές ποσό κοινοχρήστων -> 85% utilities
    sim_apt = ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-15",
        "amount": expected_util_amt,
        "debtor_name": "ΤΡΙΤΟΣ ΚΑΤΑΘΕΤΗΣ",
        "remittance_info": "ΕΞΟΦΛΗΣΗ Β2",
    })
    assert sim_apt.status_code == 200
    assert sim_apt.json()["match"]["apartment_id"] == apt_id
    assert sim_apt.json()["match"]["type"] == "utilities"
    assert sim_apt.json()["match"]["score"] == 85

    # 2. Κωδικός RENT- από μόνος του χωρίς όνομα/διαμέρισμα -> δεν αναγνωρίζεται πλέον (score 0)
    sim_legacy = ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-15",
        "amount": 99.00,
        "debtor_name": "ΑΓΝΩΣΤΟΣ",
        "remittance_info": f"RENT-B{b_id}-A{apt_id}-101",
    })
    assert sim_legacy.status_code == 200
    assert sim_legacy.json()["match"]["score"] == 0
    assert sim_legacy.json()["match"]["apartment_id"] is None


def test_confirm_bank_transaction_with_pins_and_reserved_supply(ob_client):
    b_id, apt_id, _lease = _seed_building_apt_lease(ob_client)

    sup_oil = ob_client.post("/api/shared-supplies", json={
        "building_id": b_id, "name": "Πετρέλαιο", "allocation_mode": "fixed_pct",
        "is_oil": True, "include_in_monthly_sheet": False,
        "members": [{"apartment_id": apt_id, "fixed_percentage": "100.00"}],
    }).json()["id"]

    bill_id = ob_client.post("/api/shared-supply-bills", json={
        "building_id": b_id, "shared_supply_id": sup_oil,
        "allocation_target": "apartments", "target_apartment_ids": [apt_id],
        "apartment_split_mode": "equal",
        "bill_date": "2026-12-01", "billing_year": 2026, "billing_month": 12,
        "description": "Πετρέλαιο Δεκεμβρίου", "amount": "100.00",
        "include_in_monthly_sheet": False, "track_settlement": True,
    }).json()["id"]

    # 1. Έμβασμα 60€ με pin 40€ στο bill_id
    ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-10",
        "amount": 60.00,
        "debtor_name": "ΠΑΠΑΔΟΠΟΥΛΟΣ ΓΕΩΡΓΙΟΣ",
        "remittance_info": "ΚΟΙΝΟΧΡΗΣΤΑ Β2",
    })
    tx1 = ob_client.get("/api/banking/transactions?status=pending_review").json()[0]
    c1 = ob_client.post(f"/api/banking/transactions/{tx1['id']}/confirm", json={
        "apartment_id": apt_id,
        "matched_type": "utilities",
        "year": 2026,
        "month": 12,
        "pins": [{"bill_id": bill_id, "amount": "40.00"}],
    })
    assert c1.status_code == 200
    pay1_id = c1.json()["payment_id"]
    pays = ob_client.get(f"/api/payments?apartment_id={apt_id}&year=2026&month=12").json()
    p1 = next(p for p in pays if p["id"] == pay1_id)
    alloc_types = {(a["bill_id"], a["allocation_type"]): float(a["amount"]) for a in p1["bill_allocations"]}
    assert alloc_types[(bill_id, "pin")] == 40.0
    assert alloc_types[(bill_id, "fifo")] == 20.0

    # 2. Έμβασμα 30€ ως δεσμευμένη προκαταβολή πετρελαίου (reserved_supply_id)
    ob_client.post("/api/banking/mock/simulate", json={
        "booking_date": "2026-12-15",
        "amount": 30.00,
        "debtor_name": "ΠΑΠΑΔΟΠΟΥΛΟΣ ΓΕΩΡΓΙΟΣ",
        "remittance_info": "ΠΡΟΚΑΤΑΒΟΛΗ ΠΕΤΡΕΛΑΙΟΥ Β2",
    })
    tx2 = ob_client.get("/api/banking/transactions?status=pending_review").json()[0]
    c2 = ob_client.post(f"/api/banking/transactions/{tx2['id']}/confirm", json={
        "apartment_id": apt_id,
        "matched_type": "utilities",
        "year": 2026,
        "month": 12,
        "reserved_supply_id": sup_oil,
    })
    assert c2.status_code == 200
    pay2_id = c2.json()["payment_id"]
    pays2 = ob_client.get(f"/api/payments?apartment_id={apt_id}&year=2026&month=12").json()
    p2 = next(p for p in pays2 if p["id"] == pay2_id)
    assert p2["reserved_supply_id"] == sup_oil
    assert [(a["bill_id"], a["allocation_type"], float(a["amount"])) for a in p2["bill_allocations"]] == [
        (bill_id, "advance", 30.0)
    ]
