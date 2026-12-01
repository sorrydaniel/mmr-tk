"""Importing arm A: a TK a human wrote in the official Excel template.

The round trip is the core guarantee - what the clean exporter writes, this reads back -
because arm A has to leave the app through the same exporter as arm B or the blinded
packet stops being uniform.

The second guarantee is that nothing is silently repaired. An unexpected classification
or a verification method missing from the template's dropdown is research data about what
a person actually wrote, so it is kept verbatim and reported as a warning.
"""

from __future__ import annotations

import io
import zipfile

from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app.excel import clean_export, tk_import
from app.excel.clean_export import FIRST_DATA_ROW, HEADER_ROW, SHEET_REQUIREMENTS, ExportRow
from app.models import Conversion, ManualImport
from app.excel.tk_import import UnsupportedTk

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _filled(count: int = 3, **overrides) -> bytes:
    rows = [
        ExportRow(
            category="Üldine",
            description=f"Käsitsi kirjutatud nõue {i}.",
            classification="M",
            verif_with_bid="jah, sertifikaat",
            verif_method="Test",
            verif_stage="SAT kõik",
            verif_description="Katsearuanne.",
            comments="",
        )
        for i in range(count)
    ]
    for key, value in overrides.items():
        setattr(rows[0], key, value)
    return clean_export.to_bytes(rows)


def _edited(payload: bytes, **cells) -> bytes:
    """Rewrite single cells of a template export, the way a person editing it would."""
    wb = load_workbook(io.BytesIO(payload))
    ws = wb[SHEET_REQUIREMENTS]
    for ref, value in cells.items():
        ws[ref] = value
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


# --- the round trip --------------------------------------------------------------------


def test_what_the_exporter_writes_the_importer_reads_back():
    parsed = tk_import.parse(_filled())

    assert len(parsed.rows) == 3
    assert parsed.rows[0] == {
        "category": "Üldine",
        "description": "Käsitsi kirjutatud nõue 0.",
        "classification": "M",
        "verif_with_bid": "jah, sertifikaat",
        "verif_method": "Test",
        "verif_stage": "SAT kõik",
        "verif_description": "Katsearuanne.",
        "comments": "",
    }
    assert parsed.warnings == []


def test_the_parsed_keys_are_exactly_what_the_exporter_consumes():
    """ManualImport.rows promises ExportRow field names, and manual_rows relies on it."""
    import dataclasses

    parsed = tk_import.parse(_filled(1))
    assert set(parsed.rows[0]) <= {f.name for f in dataclasses.fields(ExportRow)}


def test_a_tk_longer_than_the_blank_template_is_read_in_full():
    """The blank template ships 32 rows; a real TK is whatever length it is, so the last
    data row is found rather than assumed."""
    parsed = tk_import.parse(_filled(40))

    assert len(parsed.rows) == 40
    assert parsed.last_row == FIRST_DATA_ROW + 39


def test_rows_below_the_last_requirement_are_not_invented():
    parsed = tk_import.parse(_filled(2))
    assert len(parsed.rows) == 2


# --- what counts as a row --------------------------------------------------------------


def test_a_row_with_no_description_is_skipped_and_reported():
    payload = _edited(_filled(3), **{f"B{FIRST_DATA_ROW + 1}": None})
    parsed = tk_import.parse(payload)

    assert len(parsed.rows) == 2
    assert any("kirjeldus puudub" in w for w in parsed.warnings)


def test_a_gap_in_the_middle_does_not_stop_the_parse():
    """A person leaves a blank row between sections; the requirements after it still
    count."""
    payload = _edited(
        _filled(4),
        **{
            f"A{FIRST_DATA_ROW + 1}": None,
            f"B{FIRST_DATA_ROW + 1}": None,
            f"C{FIRST_DATA_ROW + 1}": None,
            f"D{FIRST_DATA_ROW + 1}": None,
            f"E{FIRST_DATA_ROW + 1}": None,
            f"F{FIRST_DATA_ROW + 1}": None,
            f"G{FIRST_DATA_ROW + 1}": None,
        },
    )
    parsed = tk_import.parse(payload)

    assert len(parsed.rows) == 3
    assert "Käsitsi kirjutatud nõue 3." in [row["description"] for row in parsed.rows]


def test_whitespace_and_numbers_are_normalised_to_text():
    payload = _edited(
        _filled(1),
        **{f"B{FIRST_DATA_ROW}": "Mitme   reaga\nkirjeldus.", f"H{FIRST_DATA_ROW}": 12},
    )
    parsed = tk_import.parse(payload)

    assert parsed.rows[0]["description"] == "Mitme reaga kirjeldus."
    assert parsed.rows[0]["comments"] == "12"


# --- reported, never repaired ----------------------------------------------------------


def test_a_classification_outside_m_n_i_op_is_kept_and_reported():
    payload = _edited(_filled(1), **{f"C{FIRST_DATA_ROW}": "X"})
    parsed = tk_import.parse(payload)

    assert parsed.rows[0]["classification"] == "X"
    assert any("ei ole M/N/I/OP" in w for w in parsed.warnings)


def test_a_verification_method_outside_the_dropdown_is_kept_and_reported():
    payload = _edited(_filled(1), **{f"E{FIRST_DATA_ROW}": "Silmaga vaatamine"})
    parsed = tk_import.parse(payload)

    assert parsed.rows[0]["verif_method"] == "Silmaga vaatamine"
    assert any("rippmenüüs" in w for w in parsed.warnings)


def test_a_missing_category_or_classification_is_reported():
    payload = _edited(_filled(1), **{f"A{FIRST_DATA_ROW}": None, f"C{FIRST_DATA_ROW}": None})
    parsed = tk_import.parse(payload)

    assert any("kategooria puudub" in w for w in parsed.warnings)
    assert any("klassifikatsioon puudub" in w for w in parsed.warnings)


def test_the_letter_in_column_c_decides_not_its_colour():
    """If the author changed the letter but not the fill, the text is what the document
    says - and the exporter repaints from the letter anyway."""
    payload = _edited(_filled(1), **{f"C{FIRST_DATA_ROW}": "I"})
    parsed = tk_import.parse(payload)

    assert parsed.rows[0]["classification"] == "I"


# --- what is not a TK ------------------------------------------------------------------


def test_a_file_that_is_not_a_workbook_is_refused_in_estonian():
    try:
        tk_import.parse(b"ei ole xlsx")
    except UnsupportedTk as exc:
        assert ".xlsx" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("juhuslik fail võeti vastu")


def test_a_workbook_without_the_requirements_sheet_is_refused():
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.title = "Muu"
    buffer = io.BytesIO()
    wb.save(buffer)

    try:
        tk_import.parse(buffer.getvalue())
    except UnsupportedTk as exc:
        assert SHEET_REQUIREMENTS in str(exc)
    else:  # pragma: no cover
        raise AssertionError("vale töövihik võeti vastu")


def test_a_wrong_header_row_is_refused_and_says_what_it_expected():
    payload = _edited(_filled(1), **{f"A{HEADER_ROW}": "Midagi muud"})

    try:
        tk_import.parse(payload)
    except UnsupportedTk as exc:
        assert "Nõude kategooria" in str(exc)
        assert str(HEADER_ROW) in str(exc)
    else:  # pragma: no cover
        raise AssertionError("vale päis võeti vastu")


def test_a_reworded_header_further_right_is_tolerated_but_reported():
    payload = _edited(_filled(1), **{f"E{HEADER_ROW}": "Meetod"})
    parsed = tk_import.parse(payload)

    assert len(parsed.rows) == 1
    assert any("päis erineb mallist" in w for w in parsed.warnings)


def test_an_empty_template_is_refused_rather_than_stored_as_an_empty_arm():
    empty = clean_export.to_bytes([])

    try:
        tk_import.parse(empty)
    except UnsupportedTk as exc:
        assert str(FIRST_DATA_ROW) in str(exc)
    else:  # pragma: no cover
        raise AssertionError("tühi mall võeti vastu")


# --- over HTTP -------------------------------------------------------------------------


def test_an_imported_tk_becomes_arm_a_and_stamps_the_conversion(client, engine):
    response = client.post(
        "/k/1/impordi",
        files={"upload": ("kasitsi_tk.xlsx", _filled(3), XLSX)},
        follow_redirects=False,
    )
    assert response.status_code == 303

    with Session(engine) as session:
        record = session.query(ManualImport).one()
        conversion = session.get(Conversion, 1)
        assert record.rows_parsed == 3
        assert record.filename == "kasitsi_tk.xlsx"
        assert conversion.arm_a_imported_at is not None
        assert conversion.arm_a_imported_at == record.imported_at


def test_the_imported_rows_feed_the_manual_variant_export(client):
    client.post("/k/1/impordi", files={"upload": ("kasitsi.xlsx", _filled(2), XLSX)})

    export = client.get("/k/1/tk/kasitsi.xlsx")
    assert export.status_code == 200
    ws = load_workbook(io.BytesIO(export.content))[SHEET_REQUIREMENTS]
    assert ws[f"B{FIRST_DATA_ROW}"].value == "Käsitsi kirjutatud nõue 0."


def test_re_importing_does_not_move_the_date_arm_a_arrived(client, engine):
    """The 7-day gap and the answer key are measured against when the human work
    arrived, not against the last correction to the file."""
    client.post("/k/1/impordi", files={"upload": ("esimene.xlsx", _filled(1), XLSX)})
    with Session(engine) as session:
        first_stamp = session.get(Conversion, 1).arm_a_imported_at

    client.post("/k/1/impordi", files={"upload": ("teine.xlsx", _filled(2), XLSX)})
    with Session(engine) as session:
        assert session.get(Conversion, 1).arm_a_imported_at == first_stamp
        assert session.query(ManualImport).count() == 2


def test_the_newest_import_is_the_one_the_page_and_the_export_use(client):
    client.post("/k/1/impordi", files={"upload": ("esimene.xlsx", _filled(1), XLSX)})
    client.post("/k/1/impordi", files={"upload": ("teine.xlsx", _filled(2), XLSX)})

    page = client.get("/k/1")
    assert "teine.xlsx" in page.text
    ws = load_workbook(io.BytesIO(client.get("/k/1/tk/kasitsi.xlsx").content))[SHEET_REQUIREMENTS]
    assert ws[f"B{FIRST_DATA_ROW + 1}"].value == "Käsitsi kirjutatud nõue 1."


def test_a_rejected_upload_re_renders_the_page_with_the_reason(client, engine):
    response = client.post(
        "/k/1/impordi", files={"upload": ("vale.xlsx", b"ei ole xlsx", XLSX)}
    )

    assert response.status_code == 400
    assert "Faili ei õnnestunud lugeda" in response.text
    # Still the conversion page, not a bare error.
    assert "Käsitsi koostatud TK (arm A)" in response.text
    with Session(engine) as session:
        assert session.query(ManualImport).count() == 0


def test_an_upload_over_five_megabytes_is_refused(client):
    response = client.post(
        "/k/1/impordi", files={"upload": ("suur.xlsx", b"x" * (5 * 1024 * 1024 + 1), XLSX)}
    )

    assert response.status_code == 400
    assert "5 MB" in response.text


def test_the_warnings_are_stored_and_shown_on_the_page(client, engine):
    payload = _edited(_filled(2), **{f"C{FIRST_DATA_ROW}": "X"})
    client.post("/k/1/impordi", files={"upload": ("hoiatustega.xlsx", payload, XLSX)})

    with Session(engine) as session:
        assert "ei ole M/N/I/OP" in session.query(ManualImport).one().warnings
    assert "Hoiatused" in client.get("/k/1").text


def test_an_imported_file_is_not_kept_as_a_file(client, engine):
    """Only the parsed rows are stored: a real TK must not live in the repo or in a blob
    column, and the rows are what the exporter needs."""
    client.post("/k/1/impordi", files={"upload": ("kasitsi.xlsx", _filled(1), XLSX)})

    with Session(engine) as session:
        record = session.query(ManualImport).one()
        assert isinstance(record.rows, list)
        assert not any(isinstance(value, (bytes, bytearray)) for value in vars(record).values())
        assert not zipfile.is_zipfile(io.BytesIO(str(record.rows).encode()))
