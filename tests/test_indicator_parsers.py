import json
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import httpx
from openpyxl import Workbook
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject
import pytest

from app.countries.rental_policy import parse_indicator_source_profiles
from app.countries.registry import CountryRegistry
from app.services.indicator_fetcher import IndicatorDocument, IndicatorFetcher
from app.services.indicator_parsers import IndicatorParseError, parse_indicator_document

REFERENCE = date(2025, 7, 1)
APPLICATION = date(2025, 9, 1)
PUBLISHED = date(2025, 8, 6)
SOURCE = "https://stats.example.org/cpi"
RETRIEVED = datetime(2025, 8, 7, tzinfo=timezone.utc)
HEADER = ("period", "published", "effective", "ΔΤΚ", "rate")
ROW = dict(zip(HEADER, ("2025-M07", "06/08/2025", "09/2025", "122,35", "−3,10 %")))
ELSTAT_PDF = "https://www.statistics.gr/documents/20181/c73e236e-ba88-561e-6803-80790be5fef2"


def _profile(kind: str, *, locale: str = "el-GR", separator: str = ","):
    profile, = parse_indicator_source_profiles([{
        "source_code": "STATISTICS_OFFICE",
        "series_code": "CPI",
        "official_url": SOURCE,
        "allowed_hosts": ["stats.example.org"],
        "schedule": {"publication_month_offset": 1, "poll_interval_hours": 24, "time_zone": "UTC"},
        "discovery": {"kind": "direct"},
        "format": kind,
        "parser": kind,
        "mapping": {
            "locale": locale,
            "decimal_separator": separator,
            "reference_period": "period",
            "published_on": "published",
            "application_period": "effective",
            "metrics": [
                {"series_code": "CPI", "value_kind": "index_level", "unit": "index_points", "source_field": "ΔΤΚ"},
                {"series_code": "RENT", "value_kind": "published_rate", "unit": "percent", "source_field": "rate"},
            ],
        },
    }])
    return profile


def _document(kind: str, content: str | bytes, encoding: str = "utf-8") -> IndicatorDocument:
    media_types = {
        "json": "application/json",
        "csv": "text/csv",
        "html": "text/html",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pdf": "application/pdf",
    }
    return IndicatorDocument(
        content.encode(encoding) if isinstance(content, str) else content,
        SOURCE, media_types[kind], encoding, RETRIEVED,
    )


def _table(header=HEADER, rows=(tuple(ROW.values()),)) -> str:
    def tr(cells, tag):
        return "<tr>" + "".join(f"<{tag}>{value}</{tag}>" for value in cells) + "</tr>"

    return "<table>" + tr(header, "th") + "".join(tr(row, "td") for row in rows) + "</table>"


def _workbook(header=HEADER, rows=(), *, configure=None) -> bytes:
    book = Workbook()
    book.active.append(("Guide", "Monthly values are on the second sheet"))
    sheet = book.create_sheet("Observations")
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    if configure is not None:
        configure(book, sheet)
    buffer = BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()


@pytest.mark.parametrize("kind", ["json", "csv", "html", "xlsx"])
def test_all_formats_return_the_same_mapped_observations_and_provenance(kind):
    if kind == "json":
        content = json.dumps(ROW)
    elif kind == "csv":
        content = "\ufeff" + ";".join(HEADER) + "\r\n" + ";".join(ROW.values()) + "\r\n"
    elif kind == "html":
        content = _table(("about",), (("Overview",),)) + _table().replace(
            "<td>−3,10 %</td>", "<td><strong>&#8722;3,10</strong>&nbsp;%</td>",
        )
    else:
        def percent_format(book, sheet):
            sheet["E2"].number_format = "0.00%;[Red]-0.00%"

        content = _workbook(rows=[(REFERENCE, PUBLISHED, APPLICATION, 122.35, -0.031)], configure=percent_format)
    document = _document(kind, content)

    cpi, rent = parse_indicator_document(_profile(kind), document)

    assert (cpi.series_code, cpi.value_kind, cpi.unit, cpi.value) == (
        "CPI", "index_level", "index_points", Decimal("122.35"),
    )
    assert (rent.series_code, rent.value_kind, rent.unit, rent.value) == (
        "RENT", "published_rate", "percent", Decimal("-3.10"),
    )
    for observation in (cpi, rent):
        assert observation.reference_period == REFERENCE
        assert observation.published_on == PUBLISHED
        assert observation.application_period == APPLICATION
        assert observation.source_url == SOURCE
        assert observation.retrieved_at == RETRIEVED
        assert observation.document_hash == sha256(document.content).hexdigest()
        assert observation.parser_version == f"{kind}:1"


def test_json_numbers_are_lossless_and_independent_of_text_locale():
    content = '{"period":"2025-07","published":"2025-08-06","effective":"2025-09",' \
              '"ΔΤΚ":122.35000000000001,"rate":3.10}'
    cpi, rent = parse_indicator_document(_profile("json"), _document("json", content))
    assert cpi.value == Decimal("122.35000000000001")
    assert rent.value.as_tuple() == Decimal("3.10").as_tuple()


@pytest.mark.parametrize(("delimiter", "encoding"), [(",", "cp1253"), ("\t", "utf-8")])
def test_csv_handles_quotes_and_document_encoding(delimiter, encoding):
    header = delimiter.join(HEADER)
    row = delimiter.join(["2025-07", "2025-08-06", "2025-09", '"122,35"', '"-3,10 %"'])
    document = _document("csv", f"{header}\n{row}\n", encoding)
    assert parse_indicator_document(_profile("csv"), document)[1].value == Decimal("-3.10")


@pytest.mark.parametrize(("kind", "content"), [
    ("json", json.dumps({key: value for key, value in ROW.items() if key != "rate"})),
    ("csv", ";".join(HEADER[:-1]) + "\n" + ";".join(tuple(ROW.values())[:-1])),
    ("html", _table(HEADER[:-1], (tuple(ROW.values())[:-1],))),
    ("xlsx", _workbook(HEADER[:-1], [tuple(ROW.values())[:-1]])),
])
def test_missing_mapped_field_or_column_raises(kind, content):
    with pytest.raises(IndicatorParseError, match="rate|mapped columns"):
        parse_indicator_document(_profile(kind), _document(kind, content))


@pytest.mark.parametrize(("change", "field"), [
    ({"rate": "1.234,56 %"}, "rate"),
    ({"rate": "1,23,4"}, "rate"),
    ({"rate": "3.10"}, "rate"),
    ({"rate": True}, "rate"),
    ({"rate": float("nan")}, "rate"),
    ({"ΔΤΚ": "122,35 %"}, "ΔΤΚ"),
    ({"published": "2025-02-29"}, "published"),
    ({"period": "2025-13"}, "period"),
    ({"effective": "2025-09-02"}, "effective"),
    ({"effective": None}, "effective"),
])
def test_invalid_or_ambiguous_mapped_values_raise(change, field):
    with pytest.raises(IndicatorParseError, match=f"Row 1, field '{field}'"):
        parse_indicator_document(_profile("json"), _document("json", json.dumps(ROW | change)))


def test_publication_date_uses_source_locale_without_guessing_an_ambiguous_date():
    document = _document("json", json.dumps(ROW))
    observations = parse_indicator_document(_profile("json", locale="en-US"), document)
    assert observations[0].published_on == date(2025, 6, 8)
    with pytest.raises(IndicatorParseError, match="unambiguous date"):
        parse_indicator_document(_profile("json", locale="en"), document)


def test_exact_reference_period_filters_rows_without_substituting_a_nearby_month():
    document = _document("json", json.dumps([ROW | {"period": "2025-06"}, ROW]))
    observations = parse_indicator_document(_profile("json"), document, reference_period=REFERENCE)
    assert [row.reference_period for row in observations] == [REFERENCE, REFERENCE]
    with pytest.raises(IndicatorParseError, match="No observations"):
        parse_indicator_document(_profile("json"), document, reference_period=date(2025, 8, 1))


def test_multiple_months_are_supported_but_duplicates_in_one_document_are_ambiguous():
    profile = _profile("json")
    document = _document("json", json.dumps([ROW, ROW | {"period": "2025-06"}]))
    assert len(parse_indicator_document(profile, document)) == 4
    duplicate = _document("json", json.dumps([ROW, ROW | {"period": "07/2025"}]))
    with pytest.raises(IndicatorParseError, match="Duplicate reference month"):
        parse_indicator_document(profile, duplicate)


def test_duplicate_json_keys_are_rejected():
    document = _document("json", json.dumps(ROW).replace('{"period"', '{"rate":"2,0","period"'))
    with pytest.raises(IndicatorParseError, match="Duplicate JSON field 'rate'"):
        parse_indicator_document(_profile("json"), document)


def test_duplicate_csv_columns_and_ambiguous_html_tables_are_rejected():
    csv = _document("csv", ";".join((*HEADER, "rate")))
    with pytest.raises(IndicatorParseError, match="Duplicate mapped column"):
        parse_indicator_document(_profile("csv"), csv)
    html = _document("html", _table() * 2)
    with pytest.raises(IndicatorParseError, match="one HTML table"):
        parse_indicator_document(_profile("html"), html)


def test_html_rejects_spanning_cells_in_the_mapped_table():
    html = _document("html", _table().replace("<td>", '<td colspan="2">', 1))
    with pytest.raises(IndicatorParseError, match="merged cells"):
        parse_indicator_document(_profile("html"), html)


def test_xlsx_rejects_multiple_matching_sheets():
    def add_duplicate(book, sheet):
        book.create_sheet("Copy").append(HEADER)

    document = _document("xlsx", _workbook(configure=add_duplicate))
    with pytest.raises(IndicatorParseError, match="one XLSX sheet"):
        parse_indicator_document(_profile("xlsx"), document)


def test_xlsx_rejects_formulas_in_mapped_fields():
    document = _document("xlsx", _workbook(rows=[(*tuple(ROW.values())[:-1], "=1+2")]))
    with pytest.raises(IndicatorParseError, match="field 'rate'.*formula"):
        parse_indicator_document(_profile("xlsx"), document)


def test_xlsx_rejects_a_percentage_format_on_an_index_level():
    def conflicting_format(book, sheet):
        sheet["D2"].number_format = "0.0%"

    document = _document("xlsx", _workbook(
        rows=[(REFERENCE, PUBLISHED, APPLICATION, 1.2235, -3.1)], configure=conflicting_format,
    ))
    with pytest.raises(IndicatorParseError, match="field 'ΔΤΚ'.*incompatible"):
        parse_indicator_document(_profile("xlsx"), document)


@pytest.mark.parametrize(("kind", "payload"), [("json", b"\xff"), ("html", "<table>"), ("xlsx", b"PK")])
def test_corrupt_documents_raise_the_common_parse_error(kind, payload):
    with pytest.raises(IndicatorParseError):
        parse_indicator_document(_profile(kind), _document(kind, payload))


def test_zip_with_xlsx_manifest_but_no_workbook_raises_the_common_parse_error():
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
    with pytest.raises(IndicatorParseError, match="Invalid XLSX"):
        parse_indicator_document(_profile("xlsx"), _document("xlsx", buffer.getvalue()))


def test_incompatible_profile_formats_raise_the_common_parse_error():
    profile = _profile("json")
    with pytest.raises(IndicatorParseError, match="Unsupported"):
        parse_indicator_document(replace(profile, parser="pdf_text"), _document("json", "{}"))


@pytest.fixture
def elstat_document():
    profile, = CountryRegistry.load("GR").indicator_source_profiles
    # Original DKT87 July 2025 announcement, published by ELSTAT (www.statistics.gr).
    path = Path(__file__).with_name("fixtures") / "elstat_dkt87_2025_m07.pdf"
    document = replace(
        _document("pdf", path.read_bytes()),
        source_url=ELSTAT_PDF,
        retrieved_at=datetime(2025, 8, 9, tzinfo=timezone.utc),
    )
    return profile, document


def test_discovers_and_parses_elstat_announcement_offline(elstat_document):
    profile, sample = elstat_document
    month_page = profile.official_url + "/2025-M07"
    # The ELSTAT page supplies an explicit HTTPS port and a query-based download.
    download = "https://www.statistics.gr/el/statistics?documentID=568890"
    requests = []

    def respond(request):
        requests.append(str(request.url))
        if str(request.url) == month_page:
            page = (
                '<a href="/press-release.pdf">Δελτίο Τύπου</a>'
                '<a href="https://www.statistics.gr:443/el/statistics?documentID=568890">'
                f"<span>{profile.discovery.link_text}</span></a>"
            )
            return httpx.Response(200, headers={"content-type": "text/html;charset=UTF-8"}, text=page)
        assert str(request.url) == download
        return httpx.Response(200, headers={"content-type": "application/pdf;charset=UTF-8"}, content=sample.content)

    fetcher = IndicatorFetcher(transport=httpx.MockTransport(respond))
    document = fetcher.fetch(profile, reference_period=REFERENCE)
    cpi, rent = parse_indicator_document(profile, document, reference_period=REFERENCE)

    assert requests == [month_page, download]
    assert (cpi.series_code, cpi.value_kind, cpi.unit, cpi.value) == (
        "ELSTAT_DKT87", "index_change", "percent", Decimal("3.1"),
    )
    assert (rent.series_code, rent.value_kind, rent.unit, rent.value) == (
        "ELSTAT_DKT87_PUBLISHED_RATE", "published_rate", "percent", Decimal("2.3"),
    )
    for row in (cpi, rent):
        assert row.reference_period == REFERENCE
        assert row.published_on == date(2025, 8, 8)
        assert row.application_period == date(2025, 8, 1)
        assert row.source_url == download
        assert row.retrieved_at == document.retrieved_at
        assert row.document_hash == sha256(sample.content).hexdigest()
        assert row.parser_version == "pdf_text:1"


def test_elstat_pdf_does_not_substitute_a_different_reference_month(elstat_document):
    profile, document = elstat_document
    with pytest.raises(IndicatorParseError, match="requested reference period"):
        parse_indicator_document(profile, document, reference_period=date(2025, 8, 1))


@pytest.mark.parametrize(("old", "new", "error"), [
    ("3,1%", "", "one PDF field"),
    ("2,3%", "2.3%", "one PDF field"),
    ("2,3%", "2,3", "one PDF field"),
    ("στο 75%", "στο 80%", "one PDF field"),
    ("Αυγούστου 2024", "Ιουλίου 2024", "twelve-month"),
    ("Αύγουστο 2025", "Σεπτέμβριο 2025", "differs from the application month"),
    ("8 Αυγούστου 2025", "32 Αυγούστου 2025", "Invalid PDF"),
])
def test_elstat_pdf_altered_fields_require_review(elstat_document, monkeypatch, old, new, error):
    profile, document = elstat_document
    original = PdfReader(BytesIO(document.content)).pages[0].extract_text()
    assert old in original
    monkeypatch.setattr(PageObject, "extract_text", lambda self: original.replace(old, new))
    with pytest.raises(IndicatorParseError, match=error):
        parse_indicator_document(profile, document)


def test_elstat_pdf_duplicate_metric_is_ambiguous(elstat_document, monkeypatch):
    profile, document = elstat_document
    original = PdfReader(BytesIO(document.content)).pages[0].extract_text()
    field = "παρουσίασε αύξηση (απλή δωδεκάμηνη μεταβολή) κατά 3,2%"
    monkeypatch.setattr(PageObject, "extract_text", lambda self: original + "\n" + field)
    with pytest.raises(IndicatorParseError, match="one PDF field"):
        parse_indicator_document(profile, document)


def test_elstat_pdf_with_image_only_requires_review(elstat_document):
    profile, document = elstat_document
    writer = PdfWriter()
    page = writer.add_blank_page(72, 72)
    image = DecodedStreamObject()
    image.set_data(b"q 50 0 0 50 10 10 cm BI /W 1 /H 1 /BPC 8 /CS /G ID \xff\nEI Q")
    page.replace_contents(image)
    buffer = BytesIO()
    writer.write(buffer)
    with pytest.raises(IndicatorParseError, match="no extractable text"):
        parse_indicator_document(profile, replace(document, content=buffer.getvalue()))


def test_elstat_pdf_truncation_requires_review(elstat_document):
    profile, document = elstat_document
    with pytest.raises(IndicatorParseError, match="Invalid PDF"):
        parse_indicator_document(profile, replace(document, content=document.content[:-60]))
