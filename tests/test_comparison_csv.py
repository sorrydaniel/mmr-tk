"""The comparison CSV: the file the change rate is computed from.

Its column layout is a contract. The author's scoring sheet and whatever analysis script
reads it are written against this header, so the order is pinned and phase 3's columns
ship present and empty rather than arriving later and shifting everything right.
"""

from __future__ import annotations

import csv
import io

from app.research import COMPARISON_COLUMNS, comparison_csv, research_rows
from tests.conftest import make_conversion, make_requirement


def _rows(session, conversion) -> list[dict[str, str]]:
    text = comparison_csv(conversion, research_rows(session, conversion))
    assert text.startswith("﻿")
    return list(csv.DictReader(io.StringIO(text[1:]), delimiter=";"))


def test_the_column_order_is_fixed_and_ends_with_the_empty_phase_three_columns(seeded):
    session = seeded
    conversion = make_conversion(session)
    make_requirement(session, conversion, order=1)

    text = comparison_csv(conversion, research_rows(session, conversion))
    header = text[1:].splitlines()[0]
    assert header == ";".join(COMPARISON_COLUMNS)
    assert COMPARISON_COLUMNS[-3:] == ("lipp", "lipu_markus", "hindaja_kood")

    row = _rows(session, conversion)[0]
    assert [row[name] for name in ("lipp", "lipu_markus", "hindaja_kood")] == ["", "", ""]


def test_the_file_is_semicolon_separated_with_a_byte_order_mark(seeded):
    """Excel guesses the wrong encoding without the BOM, and the author opens this in
    Excel. It is a property of the artefact, not of the route that serves it."""
    session = seeded
    conversion = make_conversion(session, mmr_id="mmr_ümlaut")
    make_requirement(session, conversion, order=1, description="Nõue ä, ö, ü.")

    text = comparison_csv(conversion, research_rows(session, conversion))
    assert text.startswith("﻿")
    assert ";" in text.splitlines()[0]
    assert "Nõue ä, ö, ü." in text


def test_there_is_one_line_per_requirement_even_with_a_multiline_description(seeded):
    session = seeded
    conversion = make_conversion(session)
    make_requirement(session, conversion, order=1, description="Esimene rida.\nTeine rida.")
    make_requirement(session, conversion, order=2)

    text = comparison_csv(conversion, research_rows(session, conversion))
    lines = [line for line in text[1:].split("\n") if line]
    assert len(lines) == 3  # header plus two requirements
    assert "Esimene rida. Teine rida." in text


def test_deleted_and_hand_added_rows_are_both_present_and_flagged(seeded):
    """Deleted rows are model over-generation and hand-added rows are misses, so neither
    may be filtered out of the record the change rate is computed from."""
    session = seeded
    conversion = make_conversion(session)
    make_requirement(session, conversion, order=1)
    make_requirement(session, conversion, order=2, deleted=True)
    make_requirement(session, conversion, order=3, added_by_hand=True)

    rows = _rows(session, conversion)
    assert [row["kustutatud"] for row in rows] == ["ei", "jah", "ei"]
    assert [row["lisatud_kasitsi"] for row in rows] == ["ei", "ei", "jah"]


def test_a_hand_added_row_has_no_raw_values_at_all(seeded):
    session = seeded
    conversion = make_conversion(session)
    make_requirement(session, conversion, order=1, added_by_hand=True, description="Käsitsi.")

    row = _rows(session, conversion)[0]
    assert row["kirjeldus_raw"] == ""
    assert row["kategooria_raw"] == ""
    assert row["kirjeldus_final"] == "Käsitsi."


def test_the_changed_fields_column_names_the_model_s_own_field(seeded):
    session = seeded
    conversion = make_conversion(session)
    make_requirement(
        session,
        conversion,
        order=1,
        description="Parandatud sõnastus.",
        raw_description="Mudeli sõnastus.",
    )

    row = _rows(session, conversion)[0]
    assert row["muudetud_valjad"] == "description"
    assert row["muudetud_valjade_arv"] == "1"
    assert row["kirjeldus_raw"] == "Mudeli sõnastus."
    assert row["kirjeldus_final"] == "Parandatud sõnastus."
    assert row["muudetud_kasutaja_poolt"] == "jah"


def test_a_whitespace_only_edit_is_not_counted_as_a_change(seeded):
    session = seeded
    conversion = make_conversion(session)
    make_requirement(
        session, conversion, order=1, description="Sama   tekst.", raw_description="Sama tekst."
    )

    row = _rows(session, conversion)[0]
    assert row["muudetud_valjad"] == ""
    assert row["muudetud_valjade_arv"] == "0"


def test_the_cited_segment_ids_and_the_provenance_travel_with_the_row(seeded):
    session = seeded
    conversion = make_conversion(session)
    make_requirement(session, conversion, order=1, uncertain=True, sids=("S1", "S2"))

    row = _rows(session, conversion)[0]
    assert row["loigud"] == "S1, S2"
    assert row["ebaselge"] == "jah"
    assert row["ebaselguse_pohjus"] == "Mudel ei olnud kindel."
    assert row["kategooria_allikas"] == "DEFAULT_LIST"
    assert row["verif_allikas"] == "MAPPING"
    assert row["mmr_id"] == "mmr_uuring"


def test_the_comparison_csv_downloads_with_an_ascii_filename(client):
    client.post("/k/1/konverteeri")
    response = client.get("/k/1/vordlus.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert 'filename="vordlus_mmr_naidis_01.csv"' in response.headers["content-disposition"]
    assert response.text.startswith("﻿")
