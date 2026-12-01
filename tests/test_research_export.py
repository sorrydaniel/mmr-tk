"""The research copy: what the clean TK is not allowed to say.

This is the file the study is scored from, so the guarantees are about completeness
rather than presentation. A soft-deleted row is model over-generation and a hand-added
row is a model miss (SPEC s12), so both have to survive into the export - and the raw
columns of a hand-added row have to be empty, because the model never wrote it.
"""

from __future__ import annotations

import io
import zipfile

from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app import research, settings_store
from app.excel import research_export
from app.excel.research_export import (
    FINAL_SUFFIX,
    FIRST_DATA_ROW,
    HEADER_ROW,
    RAW_SUFFIX,
    SHEET_OVERVIEW,
    SHEET_ROWS,
    SHEET_SEGMENTS,
    row_headers,
)
from app.models import DIFFABLE_FIELDS, Conversion, Requirement, RequirementSnapshot, Run, Segment
from app.pipeline import _SNAPSHOT_FIELDS
from app.research import FIELD_LABELS

FILL = "FFE4DFEC"

SEGMENTS = (("S1", "Kohver peab olema veekindel."), ("S2", "Kaal kuni 12 kg."), ("S3", "Lisavarustus."))


def _conversion(session) -> Conversion:
    conversion = Conversion(
        title="Uuringu konversioon",
        mmr_id="mmr_uuring",
        mmr_text="\n".join(text for _, text in SEGMENTS),
        procurement_profile="COTS",
        status="converted",
    )
    session.add(conversion)
    session.flush()
    for order, (sid, text) in enumerate(SEGMENTS):
        session.add(
            Segment(
                conversion_id=conversion.id,
                sid=sid,
                text=text,
                segment_type="SENTENCE",
                order=order,
            )
        )
    session.flush()
    return conversion


def _requirement(
    session,
    conversion,
    *,
    order: int,
    description: str = "Nõue peab olema täidetud.",
    raw_description: str | None = None,
    uncertain: bool = False,
    deleted: bool = False,
    added_by_hand: bool = False,
    sids: tuple[str, ...] = ("S1",),
) -> Requirement:
    """A requirement plus its immutable snapshot, built without a model run.

    `raw_description` sets the snapshot's description so a test can decide exactly which
    fields the diff should report. A hand-added row gets no snapshot at all.
    """
    requirement = Requirement(
        conversion_id=conversion.id,
        order=order,
        category="Üldine",
        category_source="DEFAULT_LIST",
        description=description,
        classification="M",
        classification_signal="peab",
        requirement_type="MEASURABLE",
        verif_with_bid="jah, sertifikaat",
        verif_method="Test",
        verif_stage="SAT kõik",
        verif_source="MAPPING",
        verif_description="",
        comments="",
        source_segments=list(sids),
        uncertain=uncertain,
        uncertain_reason="Mudel ei olnud kindel." if uncertain else None,
        edited_by_user=raw_description is not None,
        added_by_hand=added_by_hand,
        deleted=deleted,
    )
    session.add(requirement)
    session.flush()

    if not added_by_hand:
        payload = {name: getattr(requirement, name) for name in _SNAPSHOT_FIELDS}
        payload["source_segments"] = list(payload["source_segments"])
        payload["description"] = raw_description or description
        session.add(
            RequirementSnapshot(
                requirement_id=requirement.id,
                conversion_id=conversion.id,
                order=order,
                **payload,
            )
        )
        session.flush()
    return requirement


def _doc(session, conversion):
    return research.research_doc(session, conversion)


def _bytes(session, conversion, fill: str = FILL) -> bytes:
    return research_export.to_bytes(_doc(session, conversion), uncertain_fill=fill)


def _load(payload: bytes):
    return load_workbook(io.BytesIO(payload))


def _columns(ws) -> dict[str, int]:
    return {cell.value: cell.column for cell in ws[HEADER_ROW] if cell.value}


def _overview(ws) -> dict[str, str]:
    out = {}
    for row in ws.iter_rows(min_row=FIRST_DATA_ROW, max_col=2, values_only=True):
        if row[0]:
            out[row[0]] = row[1] if row[1] is not None else ""
    return out


# --- the sheet of requirements ---------------------------------------------------------


def test_every_diffable_field_appears_as_an_adjacent_raw_and_final_pair():
    headers = row_headers()
    for name in DIFFABLE_FIELDS:
        stem = FIELD_LABELS[name]
        raw = headers.index(stem + RAW_SUFFIX)
        assert headers[raw + 1] == stem + FINAL_SUFFIX, stem


def test_soft_deleted_rows_stay_in_the_research_copy_marked_as_deleted(seeded):
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1)
    _requirement(session, conversion, order=2, deleted=True, description="Üle genereeritud rida.")

    ws = _load(_bytes(session, conversion))[SHEET_ROWS]
    columns = _columns(ws)
    states = [
        ws.cell(row=row, column=columns["seisund"]).value
        for row in range(FIRST_DATA_ROW, FIRST_DATA_ROW + 2)
    ]
    assert states == [research.KEPT, research.DELETED]


def test_hand_added_rows_have_empty_raw_columns_and_are_marked_as_added(seeded):
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1, added_by_hand=True, description="Käsitsi lisatud.")

    ws = _load(_bytes(session, conversion))[SHEET_ROWS]
    columns = _columns(ws)
    assert ws.cell(row=FIRST_DATA_ROW, column=columns["seisund"]).value == research.ADDED
    for name in DIFFABLE_FIELDS:
        stem = FIELD_LABELS[name]
        assert ws.cell(row=FIRST_DATA_ROW, column=columns[stem + RAW_SUFFIX]).value is None, stem
    # The final side is still fully populated.
    assert ws.cell(row=FIRST_DATA_ROW, column=columns["kirjeldus" + FINAL_SUFFIX]).value == (
        "Käsitsi lisatud."
    )


def test_uncertain_rows_are_filled_with_the_colour_it_is_given(seeded):
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1, uncertain=True)
    _requirement(session, conversion, order=2)

    ws = _load(_bytes(session, conversion))[SHEET_ROWS]
    columns = _columns(ws)
    assert ws.cell(row=FIRST_DATA_ROW, column=columns["seisund"]).fill.start_color.rgb == FILL
    assert ws.cell(row=FIRST_DATA_ROW + 1, column=columns["seisund"]).fill.fill_type in (
        None,
        "none",
    )


def test_a_changed_final_cell_is_bold_and_does_not_erase_the_row_fill(seeded):
    """Fills do not compose, so the change marker is a font. The uncertainty colour is
    the signal that must survive."""
    session = seeded
    conversion = _conversion(session)
    _requirement(
        session,
        conversion,
        order=1,
        uncertain=True,
        description="Parandatud sõnastus.",
        raw_description="Mudeli sõnastus.",
    )

    ws = _load(_bytes(session, conversion))[SHEET_ROWS]
    columns = _columns(ws)
    changed = ws.cell(row=FIRST_DATA_ROW, column=columns["kirjeldus" + FINAL_SUFFIX])
    untouched = ws.cell(row=FIRST_DATA_ROW, column=columns["meetod" + FINAL_SUFFIX])

    assert changed.value == "Parandatud sõnastus."
    assert changed.font.bold is True
    assert changed.fill.start_color.rgb == FILL
    assert not untouched.font.bold
    assert ws.cell(row=FIRST_DATA_ROW, column=columns["muudetud_väljad"]).value == "description"
    assert ws.cell(row=FIRST_DATA_ROW, column=columns["muudetud_väljade_arv"]).value == 1


def test_a_whitespace_only_edit_is_not_reported_as_a_change(seeded):
    session = seeded
    conversion = _conversion(session)
    _requirement(
        session,
        conversion,
        order=1,
        description="Sama   tekst.",
        raw_description="Sama tekst.",
    )

    ws = _load(_bytes(session, conversion))[SHEET_ROWS]
    columns = _columns(ws)
    assert ws.cell(row=FIRST_DATA_ROW, column=columns["muudetud_väljad"]).value is None


def test_phase_three_columns_are_present_and_empty(seeded):
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1)

    ws = _load(_bytes(session, conversion))[SHEET_ROWS]
    columns = _columns(ws)
    for name in research_export.PHASE_THREE_COLUMNS:
        assert name in columns
        assert ws.cell(row=FIRST_DATA_ROW, column=columns[name]).value is None


# --- the overview ----------------------------------------------------------------------


def test_overview_names_the_conversion_and_its_latest_finished_run(seeded):
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1)
    session.add(
        Run(
            conversion_id=conversion.id,
            mmr_id=conversion.mmr_id,
            model="mock",
            status="done",
            input_tokens=11,
            output_tokens=22,
            rows_generated=1,
            mock=True,
        )
    )
    session.flush()

    overview = _overview(_load(_bytes(session, conversion))[SHEET_OVERVIEW])
    assert overview["mmr_id"] == "mmr_uuring"
    assert overview["pealkiri"] == "Uuringu konversioon"
    assert overview["mudel"] == "mock"
    assert overview["sisend_tokenid"] == "11"
    assert overview["ridu_loplikus"] == "1"


def test_study_order_fields_are_listed_while_still_empty(seeded):
    """The second half of phase 2 fills these. A script written against this file today
    must not break when it does."""
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1)

    overview = _overview(_load(_bytes(session, conversion))[SHEET_OVERVIEW])
    for name in ("assigned_order", "arm_a_imporditud", "esimene_mudeli_kaivitus", "vahe_paevades"):
        assert name in overview
        assert overview[name] == ""
    assert overview["jarjekorra_rikkumine"] == "ei"


def test_the_counts_separate_over_generation_from_misses(seeded):
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1)
    _requirement(session, conversion, order=2, deleted=True)
    _requirement(session, conversion, order=3, added_by_hand=True)

    overview = _overview(_load(_bytes(session, conversion))[SHEET_OVERVIEW])
    assert overview["ridu_tooreses"] == "2"
    assert overview["kustutatud_ridu"] == "1"
    assert overview["kasitsi_lisatud_ridu"] == "1"


# --- the segments ----------------------------------------------------------------------


def test_the_segment_sheet_resolves_every_cited_sid_to_its_text(seeded):
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1, sids=("S1", "S2"))

    wb = _load(_bytes(session, conversion))
    rows_ws, segments_ws = wb[SHEET_ROWS], wb[SHEET_SEGMENTS]
    columns = _columns(rows_ws)

    assert rows_ws.cell(row=FIRST_DATA_ROW, column=columns["lõigud"]).value == "S1, S2"
    cited = rows_ws.cell(row=FIRST_DATA_ROW, column=columns["lõigu_tekst"]).value
    assert "Kohver peab olema veekindel." in cited
    assert "Kaal kuni 12 kg." in cited

    by_sid = {row[0]: row for row in segments_ws.iter_rows(min_row=FIRST_DATA_ROW, values_only=True)}
    assert by_sid["S1"][4] == "Kohver peab olema veekindel."
    assert by_sid["S1"][5] == "jah"


def test_a_segment_no_requirement_cites_is_listed_as_unused(seeded):
    """An uncited segment is a candidate model miss, so it has to be visible."""
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1, sids=("S1",))

    ws = _load(_bytes(session, conversion))[SHEET_SEGMENTS]
    by_sid = {row[0]: row for row in ws.iter_rows(min_row=FIRST_DATA_ROW, values_only=True)}
    assert by_sid["S3"][5] == "ei"
    assert by_sid["S3"][6] is None


# --- the file itself -------------------------------------------------------------------


def test_the_research_copy_is_byte_stable_and_carries_no_document_properties(seeded):
    session = seeded
    conversion = _conversion(session)
    _requirement(session, conversion, order=1)

    first = _bytes(session, conversion)
    assert first == _bytes(session, conversion)

    core = zipfile.ZipFile(io.BytesIO(first)).read("docProps/core.xml").decode("utf-8")
    assert "openpyxl" not in core
    assert "2000-01-01" in core


def test_the_research_copy_downloads_as_an_xlsx(client):
    client.post("/k/1/konverteeri")
    response = client.get("/k/1/uuring.xlsx")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument"
    )
    assert "uuring_TK_mmr_naidis_01" in response.headers["content-disposition"]
    assert response.content[:2] == b"PK"


def test_the_download_uses_the_uncertainty_colour_from_settings(client, engine):
    """The colour is a setting with a preview in Seaded, not a constant in the exporter."""
    with Session(engine) as session:
        settings_store.set_value(session, settings_store.UNCERTAIN_FILL, "FFAABBCC")
        session.commit()

    client.post("/k/1/konverteeri")
    ws = _load(client.get("/k/1/uuring.xlsx").content)[SHEET_ROWS]
    columns = _columns(ws)
    # Every mock row is flagged uncertain, so the first data row must be painted.
    assert ws.cell(row=FIRST_DATA_ROW, column=columns["seisund"]).fill.start_color.rgb == "FFAABBCC"
