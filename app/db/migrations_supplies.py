"""Supplies & allocation profiles database migrations."""

from sqlalchemy import text
from sqlalchemy.engine import Engine


def _migrate_allocation_profiles_and_supplies(conn) -> None:
    """Δημιουργεί idempotent τους πίνακες προφίλ κατανομής/επιμερισμών και τις νέες στήλες παροχών."""
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS allocation_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            building_id INTEGER NOT NULL REFERENCES buildings(id) ON DELETE CASCADE,
            name VARCHAR(100) NOT NULL,
            description TEXT,
            is_default BOOLEAN NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_allocation_profiles_building_name UNIQUE (building_id, name)
        )
    """))
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS allocation_profile_apartments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER NOT NULL REFERENCES allocation_profiles(id) ON DELETE CASCADE,
            apartment_id INTEGER NOT NULL REFERENCES apartments(id) ON DELETE CASCADE,
            shares INTEGER NOT NULL DEFAULT 0,
            percentage NUMERIC(10, 4) NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 0,
            CONSTRAINT uq_alloc_prof_apt UNIQUE (profile_id, apartment_id)
        )
    """))
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS shared_supply_bill_allocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_id INTEGER NOT NULL REFERENCES shared_supply_bills(id) ON DELETE CASCADE,
            apartment_id INTEGER NOT NULL REFERENCES apartments(id) ON DELETE CASCADE,
            percentage NUMERIC(10, 4) NOT NULL DEFAULT 0,
            amount NUMERIC(10, 2) NOT NULL DEFAULT 0,
            is_paid BOOLEAN NOT NULL DEFAULT 0,
            paid_date VARCHAR(20),
            notes TEXT,
            CONSTRAINT uq_supply_bill_alloc_apt UNIQUE (bill_id, apartment_id)
        )
    """))

    ap_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(allocation_profiles)"))]
    if ap_cols and "closed_owner_pct" not in ap_cols:
        conn.execute(
            text("ALTER TABLE allocation_profiles ADD COLUMN closed_owner_pct NUMERIC(5, 2) NOT NULL DEFAULT 30.00")
        )

    supply_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(shared_supplies)"))]
    if "is_oil" not in supply_cols:
        conn.execute(text("ALTER TABLE shared_supplies ADD COLUMN is_oil BOOLEAN NOT NULL DEFAULT 0"))
    if "allocation_profile_id" not in supply_cols:
        conn.execute(text(
            "ALTER TABLE shared_supplies ADD COLUMN allocation_profile_id INTEGER "
            "REFERENCES allocation_profiles(id) ON DELETE SET NULL"
        ))
    if "allocation_mode" not in supply_cols:
        conn.execute(text(
            "ALTER TABLE shared_supplies ADD COLUMN allocation_mode VARCHAR(30) NOT NULL DEFAULT 'fixed_pct'"
        ))
        conn.execute(text("""
            UPDATE shared_supplies
            SET allocation_mode = COALESCE(
                (SELECT ap.allocation_mode FROM allocation_profiles ap WHERE ap.id = shared_supplies.allocation_profile_id),
                CASE
                    WHEN (SELECT mt.uses_readings FROM meter_types mt WHERE mt.id = shared_supplies.meter_type_id) = 1
                    THEN 'meter_readings'
                    ELSE 'fixed_pct'
                END
            )
        """))
    if "include_in_monthly_sheet" not in supply_cols:
        conn.execute(text(
            "ALTER TABLE shared_supplies ADD COLUMN include_in_monthly_sheet BOOLEAN NOT NULL DEFAULT 0"
        ))
        conn.execute(text("""
            UPDATE shared_supplies
            SET include_in_monthly_sheet = 1
            WHERE allocation_profile_id IS NOT NULL
        """))
    if "is_active" not in supply_cols:
        conn.execute(text("ALTER TABLE shared_supplies ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"))
    if "sort_order" not in supply_cols:
        conn.execute(text("ALTER TABLE shared_supplies ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"))

    bill_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(shared_supply_bills)"))]
    bill_additions = [
        ("billing_year", "INTEGER"),
        ("billing_month", "INTEGER"),
        ("description", "VARCHAR(255)"),
        ("allocation_profile_id", "INTEGER REFERENCES allocation_profiles(id) ON DELETE SET NULL"),
        ("profile_id_snapshot", "INTEGER"),
        ("liters", "NUMERIC(10, 2)"),
        ("price_per_liter", "NUMERIC(10, 4)"),
        ("level_before_cm", "NUMERIC(10, 2)"),
        ("level_after_cm", "NUMERIC(10, 2)"),
        ("sort_order", "INTEGER NOT NULL DEFAULT 0"),
        ("legacy_source", "VARCHAR(30)"),
        ("legacy_id", "INTEGER"),
    ]
    for col_name, col_def in bill_additions:
        if col_name not in bill_cols:
            conn.execute(text(f"ALTER TABLE shared_supply_bills ADD COLUMN {col_name} {col_def}"))

    conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_shared_supply_bills_legacy "
        "ON shared_supply_bills(legacy_source, legacy_id) "
        "WHERE legacy_source IS NOT NULL AND legacy_id IS NOT NULL"
    ))


def _ensure_building_profile(conn, building_id: int, profile_name: str, share_col: str, allocation_mode: str = "closed_30_70") -> int:
    """Δημιουργεί (αν δεν υπάρχει) και επιστρέφει το ID ενός προφίλ κατανομής για το κτήριο."""
    conn.execute(
        text(
            "INSERT OR IGNORE INTO allocation_profiles (building_id, name, allocation_mode) "
            "VALUES (:bid, :name, :mode)"
        ),
        {"bid": building_id, "name": profile_name, "mode": allocation_mode},
    )
    profile_id = conn.execute(
        text("SELECT id FROM allocation_profiles WHERE building_id = :bid AND name = :name"),
        {"bid": building_id, "name": profile_name},
    ).scalar()

    apts = conn.execute(
        text(
            f"SELECT id, COALESCE({share_col}, 0), sort_order "
            "FROM apartments WHERE building_id = :bid ORDER BY sort_order, id"
        ),
        {"bid": building_id},
    ).fetchall()

    for apt_id, shares, sort_order in apts:
        shares_val = float(shares or 0)
        conn.execute(
            text(
                "INSERT OR IGNORE INTO allocation_profile_apartments "
                "(profile_id, apartment_id, share_value, sort_order) "
                "VALUES (:pid, :aid, :share_val, :so)"
            ),
            {"pid": profile_id, "aid": apt_id, "share_val": shares_val, "so": sort_order or 0},
        )
    return profile_id


def _seed_allocation_profiles(conn) -> None:
    """Seed προεπιλεγμένων AllocationProfile ανά κτήριο με includes_utilities=True."""
    buildings = conn.execute(
        text("SELECT id FROM buildings WHERE includes_utilities = 1 ORDER BY id")
    ).fetchall()
    for (b_id,) in buildings:
        _ensure_building_profile(conn, b_id, "Γενικά Κοινόχρηστα 30/70", "general_shares", "closed_30_70")
        _ensure_building_profile(conn, b_id, "Θέρμανση / Πετρέλαιο 30/70", "heating_shares", "closed_30_70")


def _ensure_supply_type(conn, name: str) -> int:
    conn.execute(
        text("INSERT OR IGNORE INTO utility_supply_types (name) VALUES (:name)"),
        {"name": name},
    )
    return conn.execute(
        text("SELECT id FROM utility_supply_types WHERE name = :name"),
        {"name": name},
    ).scalar()


def _migrate_shared_supplies_nullable_fks(target_engine: Engine) -> None:
    """Ασφαλές idempotent table-rebuild του shared_supplies αν supply_type_id ή meter_type_id είναι NOT NULL."""
    with target_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        cols_info = conn.exec_driver_sql("PRAGMA table_info(shared_supplies)").fetchall()
        if not cols_info:
            return
        notnull_map = {row[1]: row[3] for row in cols_info}
        if notnull_map.get("supply_type_id", 0) == 0 and notnull_map.get("meter_type_id", 0) == 0:
            return

        conn.exec_driver_sql("PRAGMA foreign_keys=OFF;")
        try:
            conn.exec_driver_sql("BEGIN;")
            conn.exec_driver_sql(
                """
                CREATE TABLE shared_supplies_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    building_id INTEGER NOT NULL REFERENCES buildings(id) ON DELETE RESTRICT,
                    supply_type_id INTEGER REFERENCES utility_supply_types(id) ON DELETE RESTRICT,
                    meter_type_id INTEGER REFERENCES meter_types(id) ON DELETE RESTRICT,
                    allocation_profile_id INTEGER REFERENCES allocation_profiles(id) ON DELETE SET NULL,
                    name VARCHAR(120) NOT NULL,
                    allocation_mode VARCHAR(30) NOT NULL DEFAULT 'fixed_pct',
                    include_in_monthly_sheet BOOLEAN NOT NULL DEFAULT 0,
                    is_oil BOOLEAN NOT NULL DEFAULT 0,
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    notes TEXT,
                    CONSTRAINT uq_shared_supplies_building_name UNIQUE (building_id, name),
                    CONSTRAINT ck_shared_supplies_mode CHECK (allocation_mode IN ('fixed_pct', 'closed_30_70', 'meter_readings'))
                )
                """
            )
            conn.exec_driver_sql(
                """
                INSERT INTO shared_supplies_new (
                    id, building_id, supply_type_id, meter_type_id, allocation_profile_id,
                    name, allocation_mode, include_in_monthly_sheet, is_oil, is_active, sort_order, notes
                )
                SELECT
                    id, building_id, supply_type_id, meter_type_id, allocation_profile_id,
                    name, allocation_mode, include_in_monthly_sheet, is_oil, is_active, sort_order, notes
                FROM shared_supplies
                """
            )
            conn.exec_driver_sql("DROP TABLE shared_supplies")
            conn.exec_driver_sql("ALTER TABLE shared_supplies_new RENAME TO shared_supplies")
            conn.exec_driver_sql("COMMIT;")
        except Exception:
            conn.exec_driver_sql("ROLLBACK;")
            raise
        finally:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON;")


def _cleanup_dummy_meters(conn) -> None:
    """Μηδενίζει meter_type_id σε παροχές χωρίς μετρητή και διαγράφει τους εικονικούς μετρητές."""
    dummy_names = ("Σταθερή Κατανομή (Χωρίς Μετρητή)", "Χωρίς Μετρητή (Ποσοστό)")
    conn.execute(
        text(
            "UPDATE shared_supplies SET meter_type_id = NULL "
            "WHERE allocation_mode != 'meter_readings' "
            "OR meter_type_id IN ("
            "  SELECT id FROM meter_types WHERE uses_readings = 0 OR name IN (:n1, :n2)"
            ")"
        ),
        {"n1": dummy_names[0], "n2": dummy_names[1]},
    )
    conn.execute(
        text(
            "DELETE FROM meter_types "
            "WHERE name IN (:n1, :n2) "
            "AND id NOT IN (SELECT meter_type_id FROM shared_supplies WHERE meter_type_id IS NOT NULL)"
        ),
        {"n1": dummy_names[0], "n2": dummy_names[1]},
    )


def _ensure_meter_supply_profiles(conn) -> None:
    """Δημιουργεί και συνδέει Προφίλ μετρητή για υπάρχουσες παροχές meter_readings χωρίς allocation_profile_id."""
    rows = conn.execute(
        text(
            "SELECT id, building_id, name FROM shared_supplies "
            "WHERE allocation_mode = 'meter_readings' AND allocation_profile_id IS NULL "
            "ORDER BY id"
        )
    ).fetchall()
    for supply_id, building_id, supply_name in rows:
        profile_name = f"Μετρητής — {supply_name}"
        conn.execute(
            text(
                "INSERT OR IGNORE INTO allocation_profiles (building_id, name, allocation_mode, closed_owner_pct) "
                "VALUES (:bid, :name, 'meter_readings', 30.00)"
            ),
            {"bid": building_id, "name": profile_name},
        )
        profile_id = conn.execute(
            text("SELECT id FROM allocation_profiles WHERE building_id = :bid AND name = :name"),
            {"bid": building_id, "name": profile_name},
        ).scalar()
        if not profile_id:
            continue

        members = conn.execute(
            text(
                "SELECT apartment_id, fixed_percentage, sort_order "
                "FROM shared_supply_apartments WHERE shared_supply_id = :sid ORDER BY sort_order, id"
            ),
            {"sid": supply_id},
        ).fetchall()
        for apt_id, pct, so in members:
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO allocation_profile_apartments "
                    "(profile_id, apartment_id, share_value, sort_order) "
                    "VALUES (:pid, :aid, :sv, :so)"
                ),
                {"pid": profile_id, "aid": apt_id, "sv": float(pct or 0), "so": so or 0},
            )
        conn.execute(
            text("UPDATE shared_supplies SET allocation_profile_id = :pid WHERE id = :sid"),
            {"pid": profile_id, "sid": supply_id},
        )


def _seed_standard_supplies(conn) -> None:
    """Seed στάνταρ παροχών ανά κτήριο με includes_utilities=True (χωρίς supply_type/meter_type)."""
    standard_specs = [
        ("ΔΕΗ", "Γενικά Κοινόχρηστα 30/70", 0, 1),
        ("ΕΥΔΑΠ", "Γενικά Κοινόχρηστα 30/70", 0, 2),
        ("Συντήρηση Ασανσέρ", "Γενικά Κοινόχρηστα 30/70", 0, 3),
        ("Εβδομαδιαίος Καθαρισμός", "Γενικά Κοινόχρηστα 30/70", 0, 4),
        ("Πετρέλαιο", "Θέρμανση / Πετρέλαιο 30/70", 1, 5),
        ("Συντήρηση Καυστήρα", "Θέρμανση / Πετρέλαιο 30/70", 0, 6),
        ("Φυσικό Αέριο", "Θέρμανση / Πετρέλαιο 30/70", 0, 7),
    ]

    buildings = conn.execute(
        text("SELECT id FROM buildings WHERE includes_utilities = 1 ORDER BY id")
    ).fetchall()

    for (b_id,) in buildings:
        profiles = {
            row[1]: row[0]
            for row in conn.execute(
                text("SELECT id, name FROM allocation_profiles WHERE building_id = :bid"),
                {"bid": b_id},
            ).fetchall()
        }
        meter_supply_names = [
            (r[0] or "").lower()
            for r in conn.execute(
                text(
                    "SELECT name FROM shared_supplies "
                    "WHERE building_id = :bid AND allocation_mode = 'meter_readings'"
                ),
                {"bid": b_id},
            ).fetchall()
        ]
        has_gas_meter_supply = any(
            any(k in nm for k in ("αέριο", "αεριο", "gas"))
            for nm in meter_supply_names
        )
        for name, profile_name, is_oil, sort_order in standard_specs:
            if name == "Φυσικό Αέριο" and has_gas_meter_supply:
                continue
            prof_id = profiles.get(profile_name)
            existing = conn.execute(
                text(
                    "SELECT id FROM shared_supplies "
                    "WHERE building_id = :bid AND (name = :name OR (:is_oil = 1 AND is_oil = 1)) "
                    "LIMIT 1"
                ),
                {"bid": b_id, "name": name, "is_oil": is_oil},
            ).fetchone()
            if existing:
                if is_oil:
                    conn.execute(
                        text(
                            "UPDATE shared_supplies SET is_oil = 1, "
                            "allocation_profile_id = COALESCE(allocation_profile_id, :pid) "
                            "WHERE id = :sid"
                        ),
                        {"pid": prof_id, "sid": existing[0]},
                    )
                continue

            conn.execute(
                text(
                    "INSERT INTO shared_supplies "
                    "(building_id, supply_type_id, meter_type_id, name, allocation_mode, "
                    "include_in_monthly_sheet, is_oil, allocation_profile_id, sort_order) "
                    "VALUES (:bid, NULL, NULL, :name, 'closed_30_70', 1, :is_oil, :pid, :so)"
                ),
                {
                    "bid": b_id,
                    "name": name,
                    "is_oil": is_oil,
                    "pid": prof_id,
                    "so": sort_order,
                },
            )


def _match_utility_supply_name(description: str | None) -> str:
    desc = (description or "").strip().lower()
    if any(k in desc for k in ("δεη", "dei", "ρεύμα", "ηλεκτρ")):
        return "ΔΕΗ"
    if any(k in desc for k in ("ευδαπ", "eydap", "νερό", "ύδρευ")):
        return "ΕΥΔΑΠ"
    if any(k in desc for k in ("ασανσέρ", "ανελκυστ", "elevator")):
        return "Συντήρηση Ασανσέρ"
    if any(k in desc for k in ("καθαρ", "clean")):
        return "Εβδομαδιαίος Καθαρισμός"
    if any(k in desc for k in ("καυστήρ", "burner")):
        return "Συντήρηση Καυστήρα"
    if any(k in desc for k in ("πετρέλ", "oil", "θέρμαν")):
        return "Πετρέλαιο"
    if any(k in desc for k in ("αέριο", "gas")):
        return "Φυσικό Αέριο"
    return (description or "").strip() or "Λοιπά Κοινόχρηστα"


def _get_or_create_supply_for_building(
    conn, building_id: int, supply_name: str, is_oil: int = 0
) -> tuple[int, int | None]:
    """Επιστρέφει (shared_supply_id, allocation_profile_id) για το δοσμένο κτήριο και όνομα παροχής."""
    row = conn.execute(
        text(
            "SELECT id, allocation_profile_id FROM shared_supplies "
            "WHERE building_id = :bid AND name = :name LIMIT 1"
        ),
        {"bid": building_id, "name": supply_name},
    ).fetchone()
    if row:
        return row[0], row[1]

    if is_oil:
        row = conn.execute(
            text(
                "SELECT id, allocation_profile_id FROM shared_supplies "
                "WHERE building_id = :bid AND is_oil = 1 LIMIT 1"
            ),
            {"bid": building_id},
        ).fetchone()
        if row:
            return row[0], row[1]

    profile_name = "Θέρμανση / Πετρέλαιο 30/70" if is_oil else "Γενικά Κοινόχρηστα 30/70"
    share_col = "heating_shares" if is_oil else "general_shares"
    prof_id = conn.execute(
        text("SELECT id FROM allocation_profiles WHERE building_id = :bid AND name = :pname"),
        {"bid": building_id, "pname": profile_name},
    ).scalar()
    if not prof_id:
        prof_id = _ensure_building_profile(conn, building_id, profile_name, share_col, "closed_30_70")

    res = conn.execute(
        text(
            "INSERT INTO shared_supplies "
            "(building_id, supply_type_id, meter_type_id, name, allocation_mode, "
            "include_in_monthly_sheet, is_oil, allocation_profile_id) "
            "VALUES (:bid, NULL, NULL, :name, 'closed_30_70', 1, :is_oil, :pid)"
        ),
        {
            "bid": building_id,
            "name": supply_name,
            "is_oil": is_oil,
            "pid": prof_id,
        },
    )
    return res.lastrowid, prof_id


def _migrate_utility_bills_and_oil(conn) -> None:
    """Idempotent migration υπαρχόντων utility_bills και oil_purchases/oil_purchase_allocations."""
    # 1. utility_bills -> shared_supply_bills + shared_supply_bill_allocations
    ub_rows = conn.execute(
        text(
            "SELECT id, building_id, billing_year, billing_month, description, bill_type, bill_date, amount, sort_order "
            "FROM utility_bills ORDER BY billing_year, billing_month, sort_order, id"
        )
    ).fetchall()
    for ub_id, b_id, b_year, b_month, desc, b_type, b_date, amount, sort_order in ub_rows:
        already = conn.execute(
            text(
                "SELECT id FROM shared_supply_bills "
                "WHERE legacy_source = 'utility_bills' AND legacy_id = :lid"
            ),
            {"lid": ub_id},
        ).scalar()
        if already:
            continue

        supply_name = _match_utility_supply_name(desc)
        is_oil = 1 if supply_name == "Πετρέλαιο" else 0
        supply_id, prof_id = _get_or_create_supply_for_building(conn, b_id, supply_name, is_oil=is_oil)
        effective_date = b_date or f"{int(b_year):04d}-{int(b_month):02d}-01"

        res = conn.execute(
            text(
                "INSERT INTO shared_supply_bills "
                "(shared_supply_id, bill_type, bill_date, billing_year, billing_month, description, "
                "allocation_profile_id, amount, sort_order, legacy_source, legacy_id) "
                "VALUES (:sid, :bt, :bd, :by, :bm, :desc, :pid, :amt, :so, 'utility_bills', :lid)"
            ),
            {
                "sid": supply_id,
                "bt": b_type or "Κοινόχρηστα",
                "bd": effective_date,
                "by": b_year,
                "bm": b_month,
                "desc": desc,
                "pid": prof_id,
                "amt": amount,
                "so": sort_order or 0,
                "lid": ub_id,
            },
        )
        new_bill_id = res.lastrowid

        if prof_id:
            allocs = conn.execute(
                text(
                    "SELECT apartment_id, share_value "
                    "FROM allocation_profile_apartments WHERE profile_id = :pid"
                ),
                {"pid": prof_id},
            ).fetchall()
            total_shares = sum(float(sv or 0) for _, sv in allocs)
            total_amt = float(amount or 0)
            for apt_id, sv in allocs:
                sv_val = float(sv or 0)
                pct_val = round((sv_val / total_shares) * 100.0, 4) if total_shares > 0 else 0.0
                apt_amt = round(total_amt * pct_val / 100.0, 2)
                conn.execute(
                    text(
                        "INSERT OR IGNORE INTO shared_supply_bill_allocations "
                        "(bill_id, apartment_id, percentage, amount) "
                        "VALUES (:bid, :aid, :pct, :amt)"
                    ),
                    {"bid": new_bill_id, "aid": apt_id, "pct": pct_val, "amt": apt_amt},
                )

    # 2. oil_purchases + oil_purchase_allocations -> Πετρέλαιο (is_oil=True)
    oil_rows = conn.execute(
        text(
            "SELECT id, building_id, purchase_date, liters, level_before_cm, level_after_cm, "
            "price_per_liter, total_cost FROM oil_purchases ORDER BY purchase_date, id"
        )
    ).fetchall()
    for op_id, b_id, p_date, liters, lvl_before, lvl_after, ppl, total_cost in oil_rows:
        already = conn.execute(
            text(
                "SELECT id FROM shared_supply_bills "
                "WHERE legacy_source = 'oil_purchases' AND legacy_id = :lid"
            ),
            {"lid": op_id},
        ).scalar()
        if already:
            continue

        supply_id, prof_id = _get_or_create_supply_for_building(conn, b_id, "Πετρέλαιο", is_oil=1)
        b_year, b_month = None, None
        if p_date and len(str(p_date)) >= 7:
            parts = str(p_date).split("-")
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                b_year, b_month = int(parts[0]), int(parts[1])

        res = conn.execute(
            text(
                "INSERT INTO shared_supply_bills "
                "(shared_supply_id, bill_type, bill_date, billing_year, billing_month, description, "
                "allocation_profile_id, amount, liters, price_per_liter, level_before_cm, level_after_cm, "
                "legacy_source, legacy_id) "
                "VALUES (:sid, 'Πετρέλαιο', :bd, :by, :bm, :desc, :pid, :amt, :liters, :ppl, :lb, :la, "
                "'oil_purchases', :lid)"
            ),
            {
                "sid": supply_id,
                "bd": p_date,
                "by": b_year,
                "bm": b_month,
                "desc": f"Αγορά Πετρελαίου ({liters} lt)",
                "pid": prof_id,
                "amt": total_cost,
                "liters": liters,
                "ppl": ppl,
                "lb": lvl_before,
                "la": lvl_after,
                "lid": op_id,
            },
        )
        new_bill_id = res.lastrowid

        oil_allocs = conn.execute(
            text(
                "SELECT apartment_id, percentage, amount, notes "
                "FROM oil_purchase_allocations WHERE oil_purchase_id = :opid"
            ),
            {"opid": op_id},
        ).fetchall()
        for apt_id, pct, amt, notes in oil_allocs:
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO shared_supply_bill_allocations "
                    "(bill_id, apartment_id, percentage, amount, notes) "
                    "VALUES (:bid, :aid, :pct, :amt, :notes)"
                ),
                {"bid": new_bill_id, "aid": apt_id, "pct": pct or 0, "amt": amt or 0, "notes": notes},
            )
