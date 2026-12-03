from decimal import Decimal

from app.database import SessionLocal, init_database
from app.models.models import Apartment, Building, DocumentTemplate


def seed_database() -> bool:
    """Seed the default buildings, apartments and document templates once."""
    init_database()

    with SessionLocal() as session:
        is_empty = (
            session.query(Building).count() == 0
            and session.query(Apartment).count() == 0
            and session.query(DocumentTemplate).count() == 0
        )
        if not is_empty:
            return False

        building_1 = Building(
            name="Ευδόξου 26",
            city="Αθήνα",
            includes_utilities=True,
        )
        building_2 = Building(
            name="Ποσειδώνος 65",
            city="Αθήνα",
            includes_utilities=False,
        )

        building_1_apartments = [
            ("Ισόγειο", "Χατζηκωνσταντίνου Αντώνης", "8.0", "10.0", "calendar_month"),
            ("Γκαράζ 1", "Χατζηκωνσταντίνου Αντώνης", "4.5", "0.0", "calendar_month"),
            ("Γκαράζ 2", "Χατζηκωνσταντίνου Αντώνης", "4.5", "0.0", "calendar_month"),
            ("1ος εξωτερικό", "Χατζηκωνσταντίνου Αχιλλέας", "9.0", "14.0", "calendar_month"),
            ("1ος εσωτερικό", "Χατζηκωνσταντίνου Αχιλλέας", "9.0", "14.0", "calendar_month"),
            ("2ος εξωτερικό", "Χατζηκωνσταντίνου Αχιλλέας", "9.0", "14.0", "calendar_month"),
            ("2ος εσωτερικό", "Χατζηκωνσταντίνου Αχιλλέας", "9.0", "14.0", "calendar_month"),
            ("3ος εξωτερικό", "Χατζηκωνσταντίνου Αντώνης", "11.0", "17.0", "calendar_month"),
            ("3ος εσωτερικό", "Χατζηκωνσταντίνου Αντώνης", "11.0", "17.0", "calendar_month"),
            ("4ος", "Χατζηκωνσταντίνου Αντώνης", "18.0", "0.0", "calendar_month"),
            ("Γκαρσονιέρα", "Χατζηκωνσταντίνου Αντώνης", "7.0", "0.0", "calendar_month"),
        ]


        for sort_order, (name, owner_name, general, heating, rent_period_type) in enumerate(building_1_apartments, start=1):
            building_1.apartments.append(
                Apartment(
                    name=name,
                    sort_order=sort_order,
                    owner_name=owner_name,
                    general_shares=Decimal(general),
                    heating_shares=Decimal(heating),
                    rent_period_type=rent_period_type,
                    includes_utilities=True,
                )
            )

        building_2.apartments.append(
            Apartment(
                name="2ος εσωτερικό",
                sort_order=1,
                owner_name="Χατζηκωνσταντίνου Αντώνης",
                general_shares=Decimal("0.0"),
                heating_shares=Decimal("0.0"),
                rent_period_type="mid_month_15",
                includes_utilities=False,
            )
        )

        receipt_body = """<!DOCTYPE html>
<html lang="el">
<head>
  <meta charset="utf-8">
  <title>Απόδειξη Είσπραξης</title>
</head>
<body>
  <h1>Απόδειξη Είσπραξης</h1>
  <p>Κτήριο: {{building_name}}</p>
  <p>Διαμέρισμα: {{apartment_name}}</p>
  <p>Ένοικος: {{tenant_name}}</p>
  <p>Περίοδος: {{month}}/{{year}}</p>
  <p>Ενοίκιο: {{rent_amount}} €</p>
  {% if includes_utilities %}
  <p>Κοινόχρηστα: {{utilities_amount}} €</p>
  {% endif %}
  <p>Σύνολο: {{total_amount}} €</p>
  <p>Ημερομηνία έκδοσης: {{issue_date}}</p>
  <p>{{notes}}</p>
</body>
</html>"""

        notice_body = """<!DOCTYPE html>
<html lang="el">
<head>
  <meta charset="utf-8">
  <title>Ειδοποίηση Κοινοχρήστων</title>
</head>
<body>
  <h1>Ειδοποίηση Κοινοχρήστων</h1>
  <p>Κτήριο: {{building_name}}</p>
  <p>Διαμέρισμα: {{apartment_name}}</p>
  <p>Ενοικιαστής/Ιδιοκτήτης: {{tenant_name}}</p>
  <p>Περίοδος: {{month}}/{{year}}</p>
  {% if includes_utilities %}
  <p>Γενικά: {{general_amount}} €</p>
  <p>Πετρέλαιο: {{heating_amount}} €</p>
  {% endif %}
  <p>Σύνολο: {{total_amount}} €</p>
  <p>Δυνατότητα πληρωμής μέχρι: {{due_date}}</p>
  <p>{{notes}}</p>
</body>
</html>"""

        session.add_all([
            building_1,
            building_2,
            DocumentTemplate(
                doc_type="receipt",
                title="Απόδειξη Είσπραξης",
                template_body=receipt_body,
                default_body=receipt_body,
            ),
            DocumentTemplate(
                doc_type="notice",
                title="Ειδοποίηση Κοινοχρήστων",
                template_body=notice_body,
                default_body=notice_body,
            ),
        ])
        session.commit()
        return True


if __name__ == "__main__":
    if seed_database():
        print("Η αρχική βάση δεδομένων εισήχθη επιτυχώς.")
    else:
        print("Η βάση δεν είναι κενή· δεν πραγματοποιήθηκε εισαγωγή.")
