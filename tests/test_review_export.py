"""The per-reviewer export: one line per (requirement, reviewer).

Part 2's whole output is agreement between three independent judgements, and that is
computed from a matrix of (requirement x reviewer). So a reviewer who said nothing about
a row is an empty cell in this file, not a missing line - otherwise "R2 saw it and was
content" and "R2 never looked" are the same absence.

The missing notes and the minutes ride in the same file. They are the same reviewer's
judgement about the same draft, and an analysis that has to join two files will
eventually join them wrong.
"""

from __future__ import annotations

import csv
import io

from sqlalchemy.orm import Session

from app import reviewing
from app.models import Requirement
from tests.conftest import make_conversion, make_requirement


def _draft(engine, rows: int = 3):
    with Session(engine) as session:
        conversion = make_conversion(session)
        for order in range(rows):
            make_requirement(
                session, conversion, order=order, description=f"Nõue {order} peab olema täidetud."
            )
        session.commit()
        return conversion.id, [
            r.id for r in session.query(Requirement).order_by(Requirement.order)
        ]


def _enter(client, conversion_id: int, code: str):
    client.post(f"/k/{conversion_id}/hinda/vaheta")
    client.post(f"/k/{conversion_id}/hinda/kood", data={"reviewer_code": code})
    client.get(f"/k/{conversion_id}/hinda")


def _download(client, conversion_id: int) -> str:
    response = client.get(f"/k/{conversion_id}/hinnangud.csv")
    assert response.status_code == 200
    return response.text


def _parse(text: str) -> list[dict]:
    assert text.startswith("﻿")
    return list(csv.DictReader(io.StringIO(text[1:]), delimiter=";"))


def _requirement_lines(rows: list[dict], code: str) -> list[dict]:
    return [
        row
        for row in rows
        if row["hindaja_kood"] == code and row["rida_tuup"] == reviewing.ROW_REQUIREMENT
    ]


def test_the_header_is_fixed_and_reuses_the_columns_phase_two_reserved(client, engine):
    conversion_id, _ = _draft(engine)
    _enter(client, conversion_id, "R1")

    header = _download(client, conversion_id)[1:].splitlines()[0]

    assert header == ";".join(reviewing.REVIEW_CSV_COLUMNS)
    for name in ("lipp", "lipu_markus", "hindaja_kood"):
        assert name in reviewing.REVIEW_CSV_COLUMNS


def test_every_requirement_reviewer_pair_gets_a_line_even_when_nothing_was_flagged(
    client, engine
):
    conversion_id, ids = _draft(engine, rows=3)
    for code in ("R1", "R2", "R3"):
        _enter(client, conversion_id, code)
    _enter(client, conversion_id, "R1")
    client.post(f"/rida/{ids[0]}/lipp", data={"lipp": "VALE", "markus": "Vale ühik."})

    rows = _parse(_download(client, conversion_id))

    for code in ("R1", "R2", "R3"):
        lines = _requirement_lines(rows, code)
        assert [line["requirement_id"] for line in lines] == [str(i) for i in ids]
    flagged = [line for line in _requirement_lines(rows, "R1") if line["lipp"]]
    assert [(line["requirement_id"], line["lipp"], line["lipu_markus"]) for line in flagged] == [
        (str(ids[0]), "VALE", "Vale ühik.")
    ]
    assert all(line["lipp"] == "" for line in _requirement_lines(rows, "R2"))


def test_three_reviewers_of_one_row_are_three_comparable_lines(client, engine):
    conversion_id, ids = _draft(engine, rows=1)
    for code, flag in (("R1", "VALE"), ("R2", "VALE"), ("R3", "VAJAB_MUUTMIST")):
        _enter(client, conversion_id, code)
        client.post(f"/rida/{ids[0]}/lipp", data={"lipp": flag, "markus": ""})

    rows = _parse(_download(client, conversion_id))

    verdicts = {
        row["hindaja_kood"]: row["lipp"]
        for row in rows
        if row["rida_tuup"] == reviewing.ROW_REQUIREMENT
    }
    assert verdicts == {"R1": "VALE", "R2": "VALE", "R3": "VAJAB_MUUTMIST"}


def test_the_missing_notes_are_lines_of_their_own_with_no_requirement_id(client, engine):
    conversion_id, _ = _draft(engine, rows=1)
    _enter(client, conversion_id, "R1")
    client.post(f"/k/{conversion_id}/puuduv", data={"tekst": "Garantiinõue puudub täielikult."})

    rows = _parse(_download(client, conversion_id))

    missing = [row for row in rows if row["rida_tuup"] == reviewing.ROW_MISSING]
    assert len(missing) == 1
    assert missing[0]["requirement_id"] == ""
    assert missing[0]["lipp"] == reviewing.MISSING_FLAG
    assert missing[0]["lipu_markus"] == "Garantiinõue puudub täielikult."
    assert missing[0]["hindaja_kood"] == "R1"
    assert missing[0]["lipu_aeg"] != ""


def test_each_line_carries_that_reviewers_minutes_and_counts(client, engine):
    conversion_id, ids = _draft(engine, rows=2)
    _enter(client, conversion_id, "R1")
    client.post(f"/rida/{ids[0]}/lipp", data={"lipp": "VALE", "markus": ""})
    client.post(f"/k/{conversion_id}/puuduv", data={"tekst": "Koolitusnõue puudub."})
    with Session(engine) as session:
        from datetime import datetime, timedelta, timezone

        from app.models import Review

        review = session.query(Review).filter_by(reviewer_code="R1").one()
        review.started_at = datetime.now(timezone.utc) - timedelta(minutes=9)
        session.commit()
    client.post(f"/k/{conversion_id}/hinda/lopeta")

    rows = _parse(_download(client, conversion_id))

    for row in rows:
        assert row["hindaja_minutid"] == "9.0"
        assert row["hindaja_lippe"] == "1"
        assert row["hindaja_puuduvaid"] == "1"
        assert row["hindaja_alustatud"] != ""
        assert row["hindaja_lopetatud"] != ""


def test_a_note_without_a_flag_is_not_counted_as_a_flag(client, engine):
    """A reviewer who wrote "not sure, please look" has not called the row wrong."""
    conversion_id, ids = _draft(engine, rows=1)
    _enter(client, conversion_id, "R1")
    client.post(f"/rida/{ids[0]}/lipp", data={"lipp": "", "markus": "Ei ole kindel."})

    rows = _parse(_download(client, conversion_id))

    assert rows[0]["lipp"] == ""
    assert rows[0]["lipu_markus"] == "Ei ole kindel."
    assert rows[0]["hindaja_lippe"] == "0"


def test_a_row_deleted_after_it_was_flagged_keeps_its_judgement(client, engine):
    """The most interesting flag of all - the author agreed and removed the row - must
    not vanish from the record because the row did."""
    conversion_id, ids = _draft(engine, rows=2)
    _enter(client, conversion_id, "R1")
    client.post(f"/rida/{ids[1]}/lipp", data={"lipp": "VALE", "markus": "Seda MMR ei ütle."})
    client.post(f"/rida/{ids[1]}/kustuta")

    rows = _parse(_download(client, conversion_id))

    line = next(row for row in rows if row["requirement_id"] == str(ids[1]))
    assert line["lipp"] == "VALE"
    assert line["lipu_markus"] == "Seda MMR ei ütle."
    assert line["kustutatud"] == "jah"


def test_a_row_nobody_flagged_and_the_author_deleted_is_left_out(client, engine):
    conversion_id, ids = _draft(engine, rows=2)
    _enter(client, conversion_id, "R1")
    client.post(f"/rida/{ids[1]}/kustuta")

    rows = _parse(_download(client, conversion_id))

    assert [row["requirement_id"] for row in rows] == [str(ids[0])]


def test_with_no_reviewers_the_file_is_a_header_and_nothing_else(client, engine):
    conversion_id, _ = _draft(engine)

    text = _download(client, conversion_id)

    assert len(text[1:].splitlines()) == 1


def test_the_file_is_semicolon_separated_with_a_byte_order_mark_like_the_others(
    client, engine
):
    conversion_id, _ = _draft(engine, rows=1)
    _enter(client, conversion_id, "R1")

    text = _download(client, conversion_id)

    assert text.startswith("﻿")
    assert ";" in text.splitlines()[0]
    assert "\r" not in text


def test_the_filename_is_ascii_even_when_the_mmr_id_is_not(client, engine):
    with Session(engine) as session:
        conversion = make_conversion(session, mmr_id="MMR-Õhutõrje 2026")
        make_requirement(session, conversion, order=0)
        session.commit()
        conversion_id = conversion.id

    response = client.get(f"/k/{conversion_id}/hinnangud.csv")

    disposition = response.headers["Content-Disposition"]
    assert disposition == 'attachment; filename="hinnangud_MMR-Ohutorje_2026.csv"'


def test_a_note_spanning_lines_stays_one_csv_line(client, engine):
    conversion_id, ids = _draft(engine, rows=1)
    _enter(client, conversion_id, "R1")
    client.post(
        f"/rida/{ids[0]}/lipp", data={"lipp": "VALE", "markus": "Esimene rida.\nTeine rida."}
    )

    text = _download(client, conversion_id)

    assert "Esimene rida. Teine rida." in text
    assert len(text[1:].splitlines()) == 2


def test_the_author_panel_counts_reviewers_without_quoting_them(client, engine):
    """The conversion page is where the author finds the export. It shows how much each
    reviewer did and not a word of what they wrote, so the page cannot be used to read
    one reviewer's opinion out to another."""
    conversion_id, ids = _draft(engine, rows=1)
    _enter(client, conversion_id, "R1")
    client.post(f"/rida/{ids[0]}/lipp", data={"lipp": "VALE", "markus": "R1 salajane märkus."})
    client.post(f"/k/{conversion_id}/puuduv", data={"tekst": "R1 salajane puudus."})

    page = client.get(f"/k/{conversion_id}").text

    assert "Hindamine (3. faas)" in page
    assert "R1" in page
    assert "Hinnangud (.csv)" in page
    assert "R1 salajane märkus." not in page
    assert "R1 salajane puudus." not in page


def test_the_reviewer_page_does_not_link_the_export(client, engine):
    conversion_id, _ = _draft(engine, rows=1)
    _enter(client, conversion_id, "R1")

    page = client.get(f"/k/{conversion_id}/hinda").text

    assert "hinnangud.csv" not in page
