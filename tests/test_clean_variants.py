"""One clean RKIK form per study arm, in one identical neutral format.

The guarantee that matters most here is that the raw variant is the model's own output
and nothing else. If a row the engineer deleted vanished from it, the arm being measured
for accuracy could be corrected after the fact, and the study would measure the engineer.
"""

from __future__ import annotations

import io

from openpyxl import load_workbook

from app import research
from app.excel.clean_export import (
    FIRST_DATA_ROW,
    HEADER_ROW,
    SHEET_REQUIREMENTS,
    SHEET_START,
)
from app.models import ManualImport
from tests.conftest import make_conversion, make_requirement


def _load(payload: bytes):
    return load_workbook(io.BytesIO(payload))


def _descriptions(payload: bytes) -> list[str]:
    ws = _load(payload)[SHEET_REQUIREMENTS]
    out = []
    for row in range(FIRST_DATA_ROW, ws.max_row + 1):
        value = ws[f"B{row}"].value
        if value:
            out.append(value)
    return out


def _manual_import(session, conversion, rows) -> ManualImport:
    """Arm A as the importer will store it: a JSON list keyed by ExportRow field names."""
    record = ManualImport(
        conversion_id=conversion.id,
        filename="kasitsi_tk.xlsx",
        rows_parsed=len(rows),
        rows=rows,
    )
    session.add(record)
    session.flush()
    return record


def _corrected(session):
    """A conversion where the engineer changed one row, deleted one and added one."""
    conversion = make_conversion(session)
    make_requirement(
        session,
        conversion,
        order=1,
        description="Parandatud nõue.",
        raw_description="Mudeli nõue.",
    )
    make_requirement(session, conversion, order=2, deleted=True, description="Üle genereeritud.")
    make_requirement(session, conversion, order=3, added_by_hand=True, description="Käsitsi lisatud.")
    return conversion


# --- the raw arm -----------------------------------------------------------------------


def test_the_raw_variant_exports_the_snapshot_values_not_the_corrected_ones(seeded):
    session = seeded
    conversion = _corrected(session)

    raw = _descriptions(research.clean_variant_bytes(session, conversion, "toores"))
    assert "Mudeli nõue." in raw
    assert "Parandatud nõue." not in raw


def test_the_raw_variant_still_contains_a_row_the_engineer_deleted(seeded):
    """SPEC s12 counts a deleted row as model over-generation. Dropping it here would
    quietly improve the arm under measurement."""
    session = seeded
    conversion = _corrected(session)

    assert "Üle genereeritud." in _descriptions(
        research.clean_variant_bytes(session, conversion, "toores")
    )


def test_a_hand_added_row_is_absent_from_the_raw_variant(seeded):
    """It is a model miss, and the model never wrote it."""
    session = seeded
    conversion = _corrected(session)

    assert "Käsitsi lisatud." not in _descriptions(
        research.clean_variant_bytes(session, conversion, "toores")
    )


def test_the_raw_variant_answers_404_in_estonian_when_nothing_was_converted(client):
    response = client.get("/k/1/tk/toores.xlsx")
    assert response.status_code == 404
    assert "ei ole veel teisendatud" in response.json()["detail"]


# --- the final arm ---------------------------------------------------------------------


def test_the_final_variant_keeps_the_corrections_and_drops_the_deleted_row(seeded):
    session = seeded
    conversion = _corrected(session)

    final = _descriptions(research.clean_variant_bytes(session, conversion, "loplik"))
    assert "Parandatud nõue." in final
    assert "Käsitsi lisatud." in final
    assert "Üle genereeritud." not in final


def test_the_final_variant_is_byte_identical_to_the_deliverable_export(client):
    """Both go through one builder, so the file the author hands to RKIK and the file the
    reviewer scores can never drift apart."""
    client.post("/k/1/konverteeri")

    deliverable = client.get("/k/1/eksport.xlsx")
    variant = client.get("/k/1/tk/loplik.xlsx")

    assert deliverable.status_code == variant.status_code == 200
    assert deliverable.content == variant.content
    # Only the names differ: the deliverable is dated, the variant is blinded.
    assert deliverable.headers["content-disposition"] != variant.headers["content-disposition"]


# --- the manual arm -------------------------------------------------------------------


def test_the_manual_variant_explains_in_estonian_that_no_manual_tk_exists(client):
    client.post("/k/1/konverteeri")
    response = client.get("/k/1/tk/kasitsi.xlsx")

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "Käsitsi koostatud TK-d ei ole imporditud" in detail
    assert "teises osas" in detail


def test_the_manual_variant_reads_the_rows_of_the_newest_import(seeded):
    session = seeded
    conversion = make_conversion(session)
    _manual_import(session, conversion, [{"category": "Üldine", "description": "Vana import."}])
    _manual_import(session, conversion, [{"category": "Üldine", "description": "Uus import."}])

    assert _descriptions(research.clean_variant_bytes(session, conversion, "kasitsi")) == [
        "Uus import."
    ]


def test_unknown_keys_in_an_imported_row_are_ignored(seeded):
    """The importer may learn to read one more column without needing a change here."""
    session = seeded
    conversion = make_conversion(session)
    _manual_import(
        session,
        conversion,
        [
            {
                "category": "Üldine",
                "description": "Käsitsi kirjutatud nõue.",
                "classification": "M",
                "bidder_column_i": "FC",
                "row_number": 24,
            }
        ],
    )

    payload = research.clean_variant_bytes(session, conversion, "kasitsi")
    assert _descriptions(payload) == ["Käsitsi kirjutatud nõue."]


def test_an_empty_manual_import_is_reported_rather_than_exported_blank(seeded):
    session = seeded
    conversion = make_conversion(session)
    _manual_import(session, conversion, [])

    try:
        research.clean_variant_bytes(session, conversion, "kasitsi")
    except research.VariantUnavailable as exc:
        assert "ühtegi nõuderida" in str(exc)
    else:  # pragma: no cover - the export must not succeed
        raise AssertionError("tühi import eksporditi vaikides")


# --- one format across all three -------------------------------------------------------


def test_the_three_variants_share_the_template_structure(seeded):
    """"Identical neutral format" is not byte-identity - the content differs by
    definition - so what is pinned is the structure a scorer would notice."""
    session = seeded
    conversion = _corrected(session)
    _manual_import(session, conversion, [{"category": "Üldine", "description": "Käsitsi."}])

    sheets, headers, widths = set(), set(), set()
    for variant in research.VARIANTS:
        wb = _load(research.clean_variant_bytes(session, conversion, variant))
        ws = wb[SHEET_REQUIREMENTS]
        sheets.add(tuple(wb.sheetnames))
        headers.add(tuple(ws[f"{col}{HEADER_ROW}"].value for col in "ABCDEFGH"))
        widths.add(tuple(ws.column_dimensions[col].width for col in "ABCDEFGH"))

    assert len(sheets) == len(headers) == len(widths) == 1
    assert next(iter(sheets))[0] == SHEET_START


def test_an_unknown_variant_is_a_404(client):
    assert client.get("/k/1/tk/kolmas.xlsx").status_code == 404


def test_the_page_greys_an_arm_that_has_no_data_and_says_why(client):
    client.post("/k/1/konverteeri")
    page = client.get("/k/1")

    assert page.status_code == 200
    assert "Käsitsi (arm A)" in page.text
    assert "cursor-not-allowed" in page.text
    assert "Arm A import (.xlsx) lisandub 2. faasi teises osas." in page.text
    # The arms that do have data are real links.
    assert "/k/1/tk/toores.xlsx" in page.text
    assert "/k/1/tk/loplik.xlsx" in page.text
    assert "/k/1/tk/kasitsi.xlsx" not in page.text
