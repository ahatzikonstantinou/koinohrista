from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


BASE_DIR = Path(__file__).resolve().parent.parent
DATABASE_PATH = BASE_DIR / "koinohrista.db"
DATABASE_URL = f"sqlite:///{DATABASE_PATH.as_posix()}"


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


@event.listens_for(Engine, "connect")
def configure_sqlite(connection, _connection_record) -> None:
    """Configure SQLite foreign keys and WAL-related pragmas for every connection."""
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.close()


def _seed_and_migrate_shared_supplies(conn) -> None:
    """Δημιουργεί προεπιλεγμένους τύπους παροχών/μετρητών και μεταφέρει τα δεδομένα από natural_gas_bills."""
    default_supplies = ["Φυσικό Αέριο", "Ηλεκτρικό Ρεύμα", "Νερό", "Internet / Wi-Fi"]
    for s_name in default_supplies:
        conn.execute(
            text("INSERT OR IGNORE INTO utility_supply_types (name) VALUES (:name)"),
            {"name": s_name},
        )

    default_meters = [
        ("Ωρομετρητής", "ώρες", 1),
        ("Υδρόμετρο", "m³", 1),
        ("Θερμιδομετρητής", "kWh", 1),
        ("Μετρητής Ρεύματος", "kWh", 1),
        ("Σταθερή Κατανομή (Χωρίς Μετρητή)", "%", 0),
    ]
    for m_name, unit, uses_r in default_meters:
        conn.execute(
            text(
                "INSERT OR IGNORE INTO meter_types (name, unit_name, uses_readings) "
                "VALUES (:name, :unit, :uses_r)"
            ),
            {"name": m_name, "unit": unit, "uses_r": uses_r},
        )

    existing_supplies = conn.execute(text("SELECT COUNT(*) FROM shared_supplies")).scalar() or 0
    legacy_rows = conn.execute(
        text(
            "SELECT id, bill_type, bill_date, period_from, period_to, meter_5th, meter_4th, "
            "issue_date, due_date, amount, payment_date FROM natural_gas_bills ORDER BY bill_date, id"
        )
    ).fetchall()
    if existing_supplies > 0 or not legacy_rows:
        return

    building = conn.execute(
        text("SELECT id FROM buildings WHERE name LIKE '%Ευδόξου%' ORDER BY id LIMIT 1")
    ).fetchone() or conn.execute(text("SELECT id FROM buildings ORDER BY id LIMIT 1")).fetchone()
    if not building:
        return
    b_id = building[0]

    apts = conn.execute(
        text("SELECT id, name FROM apartments WHERE building_id = :bid ORDER BY sort_order, id"),
        {"bid": b_id},
    ).fetchall()
    apt_5th = next((a[0] for a in apts if "5" in (a[1] or "")), None)
    apt_4th = next((a[0] for a in apts if "4" in (a[1] or "")), None)
    if not apt_5th or not apt_4th or apt_5th == apt_4th:
        if len(apts) >= 2:
            apt_5th, apt_4th = apts[0][0], apts[1][0]
        else:
            return

    gas_type_id = conn.execute(
        text("SELECT id FROM utility_supply_types WHERE name = 'Φυσικό Αέριο'")
    ).scalar()
    hour_meter_id = conn.execute(
        text("SELECT id FROM meter_types WHERE name = 'Ωρομετρητής'")
    ).scalar()
    if not gas_type_id or not hour_meter_id:
        return

    res = conn.execute(
        text(
            "INSERT INTO shared_supplies (building_id, supply_type_id, meter_type_id, name, notes) "
            "VALUES (:bid, :stid, :mtid, :name, :notes)"
        ),
        {
            "bid": b_id,
            "stid": gas_type_id,
            "mtid": hour_meter_id,
            "name": "Φυσικό Αέριο 4ου–5ου",
            "notes": "Αυτόματη μεταφορά από τον πίνακα Φυσικού Αερίου",
        },
    )
    supply_id = res.lastrowid

    conn.execute(
        text(
            "INSERT INTO shared_supply_apartments (shared_supply_id, apartment_id, fixed_percentage, sort_order) "
            "VALUES (:sid, :aid, 50.0, 1)"
        ),
        {"sid": supply_id, "aid": apt_5th},
    )
    conn.execute(
        text(
            "INSERT INTO shared_supply_apartments (shared_supply_id, apartment_id, fixed_percentage, sort_order) "
            "VALUES (:sid, :aid, 50.0, 2)"
        ),
        {"sid": supply_id, "aid": apt_4th},
    )

    for row in legacy_rows:
        _, b_type, b_date, p_from, p_to, m5, m4, i_date, d_date, amt, pay_date = row
        b_res = conn.execute(
            text(
                "INSERT INTO shared_supply_bills (shared_supply_id, bill_type, bill_date, period_from, period_to, "
                "issue_date, due_date, amount, payment_date) "
                "VALUES (:sid, :bt, :bd, :pf, :pt, :id, :dd, :amt, :pd)"
            ),
            {
                "sid": supply_id, "bt": b_type, "bd": b_date, "pf": p_from, "pt": p_to,
                "id": i_date, "dd": d_date, "amt": amt, "pd": pay_date,
            },
        )
        new_bill_id = b_res.lastrowid
        conn.execute(
            text(
                "INSERT INTO shared_supply_readings (bill_id, apartment_id, meter_reading, paid_date) "
                "VALUES (:bid, :aid, :m, :pd)"
            ),
            {"bid": new_bill_id, "aid": apt_5th, "m": m5, "pd": pay_date},
        )
        conn.execute(
            text(
                "INSERT INTO shared_supply_readings (bill_id, apartment_id, meter_reading, paid_date) "
                "VALUES (:bid, :aid, :m, NULL)"
            ),
            {"bid": new_bill_id, "aid": apt_4th, "m": m4},
        )


def _migrate_document_templates_lang(conn) -> None:
    """Προσθέτει τη στήλη lang στον πίνακα document_templates και ενημερώνει το unique constraint σε (doc_type, lang)."""
    cols = [r[1] for r in conn.execute(text("PRAGMA table_info(document_templates)"))]
    if "lang" in cols:
        return

    conn.execute(text("ALTER TABLE document_templates RENAME TO _document_templates_old"))
    conn.execute(
        text(
            """
            CREATE TABLE document_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_type VARCHAR(30) NOT NULL,
                lang VARCHAR(15) NOT NULL DEFAULT 'el',
                title VARCHAR(100) NOT NULL,
                template_body TEXT NOT NULL,
                default_body TEXT NOT NULL,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT uq_doc_templates_type_lang UNIQUE (doc_type, lang)
            )
            """
        )
    )
    conn.execute(
        text(
            """
            INSERT INTO document_templates (id, doc_type, lang, title, template_body, default_body, updated_at)
            SELECT id, doc_type, 'el', title, template_body, default_body, updated_at
            FROM _document_templates_old
            """
        )
    )
    conn.execute(text("DROP TABLE _document_templates_old"))


def _migrate_open_banking(conn) -> None:
    """Δημιουργεί τους πίνακες Open Banking και τα πεδία κωδικών αναφοράς πληρωμών."""
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS bank_connections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id VARCHAR(120) UNIQUE NOT NULL,
            account_uid VARCHAR(120) NOT NULL,
            iban VARCHAR(50),
            aspsp_name VARCHAR(100) NOT NULL,
            aspsp_country VARCHAR(5) NOT NULL DEFAULT 'GR',
            consent_expires_at DATETIME NOT NULL,
            last_synced_at DATETIME,
            is_active BOOLEAN NOT NULL DEFAULT 1,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """))
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS bank_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            connection_id INTEGER NOT NULL REFERENCES bank_connections(id) ON DELETE CASCADE,
            transaction_id VARCHAR(150) UNIQUE NOT NULL,
            booking_date VARCHAR(20) NOT NULL,
            amount NUMERIC(10, 2) NOT NULL,
            currency VARCHAR(10) NOT NULL DEFAULT 'EUR',
            remittance_info TEXT,
            debtor_name VARCHAR(150),
            matched_type VARCHAR(20),
            matched_apartment_id INTEGER,
            matched_year INTEGER,
            matched_month INTEGER,
            confidence_score INTEGER NOT NULL DEFAULT 0,
            status VARCHAR(25) NOT NULL DEFAULT 'pending_review',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """))

    pay_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(tenant_payments)"))]
    if "bank_transaction_id" not in pay_cols:
        conn.execute(text("ALTER TABLE tenant_payments ADD COLUMN bank_transaction_id INTEGER"))



def init_database() -> None:
    """Create all model tables. Safe to call repeatedly."""
    # Importing the models registers every table with SQLAlchemy Base metadata.
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        cols = [r[1] for r in conn.execute(text("PRAGMA table_info(tenant_payments)"))]
        if "utilities_initial_amount" not in cols:
            conn.execute(text("ALTER TABLE tenant_payments ADD COLUMN utilities_initial_amount NUMERIC(10, 2)"))

        cols = [row[1] for row in conn.exec_driver_sql("PRAGMA table_info(apartments)").fetchall()]
        if "includes_utilities" not in cols:
            conn.exec_driver_sql(
                "ALTER TABLE apartments ADD COLUMN includes_utilities BOOLEAN NOT NULL DEFAULT 1"
            )
            conn.exec_driver_sql(
                """
                UPDATE apartments
                SET includes_utilities = (
                    SELECT buildings.includes_utilities
                    FROM buildings
                    WHERE buildings.id = apartments.building_id
                )
                """
            )

        pay_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(tenant_payments)"))]
        if "source" not in pay_cols:
            conn.execute(text("ALTER TABLE tenant_payments ADD COLUMN source VARCHAR(20) NOT NULL DEFAULT 'manual'"))

        lease_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(leases)"))]
        if lease_cols and "rent_reference_code" not in lease_cols:
            conn.execute(text("ALTER TABLE leases ADD COLUMN rent_reference_code VARCHAR(40)"))
            conn.execute(text("""
                UPDATE leases
                SET rent_reference_code = 'RENT-B' || COALESCE((SELECT building_id FROM apartments WHERE id = leases.apartment_id), 0)
                    || '-A' || apartment_id || '-' || (100 + id)
                WHERE rent_reference_code IS NULL
            """))

        rec_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(receipts)"))]
        if rec_cols and "notice_reference_code" not in rec_cols:
            conn.execute(text("ALTER TABLE receipts ADD COLUMN notice_reference_code VARCHAR(40)"))


        _seed_and_migrate_shared_supplies(conn)
        _migrate_document_templates_lang(conn)
        _migrate_open_banking(conn)

        conn.execute(
            text("INSERT OR IGNORE INTO system_settings (key, value) VALUES ('currency', 'EUR')")
        )


def get_db() -> Iterator[Session]:
    """FastAPI database-session dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
