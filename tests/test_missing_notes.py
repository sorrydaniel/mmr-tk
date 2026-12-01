"""`Puuduv nõue`: a per-reviewer note, never a TK row.

This is the point of flag-only mode. A reviewer who could add a row would change the
artefact the other two engineers are judging, would show up in the clean TK as though
the model had produced it, and would corrupt the raw-vs-final diff that measures the
author's review effort. So the reviewer writes the missed requirement down, it is stored
against (conversion, reviewer_code), and the draft is untouched.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import MissingNote, Requirement, RequirementSnapshot
from tests.conftest import make_conversion, make_requirement


def _draft(engine, rows: int = 2):
    with Session(engine) as session:
        conversion = make_conversion(session)
        for order in range(rows):
            make_requirement(session, conversion, order=order)
        session.commit()
        return conversion.id


def _enter(client, conversion_id: int, code: str):
    client.post(f"/k/{conversion_id}/hinda/kood", data={"reviewer_code": code})


def _add(client, conversion_id: int, text: str):
    return client.post(f"/k/{conversion_id}/puuduv", data={"tekst": text})


def _counts(engine) -> tuple[int, int]:
    with Session(engine) as session:
        return (
            session.query(Requirement).count(),
            session.query(RequirementSnapshot).count(),
        )


def test_a_missing_requirement_becomes_a_note_and_not_a_row(client, engine):
    conversion_id = _draft(engine)
    before = _counts(engine)
    _enter(client, conversion_id, "R1")

    response = _add(client, conversion_id, "MMR nõuab 24-kuulist garantiid, TK-s seda ei ole.")

    assert response.status_code == 200
    assert "MMR nõuab 24-kuulist garantiid" in response.text
    assert _counts(engine) == before
    with Session(engine) as session:
        notes = session.query(MissingNote).all()
    assert [(n.reviewer_code, n.text) for n in notes] == [
        ("R1", "MMR nõuab 24-kuulist garantiid, TK-s seda ei ole.")
    ]


def test_the_note_never_reaches_the_clean_tk_export(client, engine):
    """The deliverable is built from requirements. A reviewer's note is not one, so the
    export cannot carry it however many notes are written."""
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    _add(client, conversion_id, "Puuduv nõue: pakend peab olema korduvkasutatav.")

    payload = client.get(f"/k/{conversion_id}/eksport.xlsx")

    assert payload.status_code == 200
    assert b"korduvkasutatav" not in payload.content


def test_each_reviewer_sees_only_their_own_notes(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    _add(client, conversion_id, "R1: garantii puudub.")
    client.post(f"/k/{conversion_id}/hinda/vaheta")
    _enter(client, conversion_id, "R2")
    _add(client, conversion_id, "R2: koolitus puudub.")

    page = client.get(f"/k/{conversion_id}/hinda").text

    assert "R2: koolitus puudub." in page
    assert "R1: garantii puudub." not in page


def test_an_empty_note_is_refused_with_a_reason(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")

    response = _add(client, conversion_id, "   ")

    assert "Kirjuta, milline nõue puudub." in response.text
    with Session(engine) as session:
        assert session.query(MissingNote).count() == 0


def test_a_note_longer_than_the_limit_is_refused_rather_than_truncated(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")

    response = _add(client, conversion_id, "x" * 1001)

    assert "Märkus on liiga pikk" in response.text
    with Session(engine) as session:
        assert session.query(MissingNote).count() == 0


def test_a_reviewer_can_remove_their_own_note(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    _add(client, conversion_id, "Kirjavea märkus.")
    with Session(engine) as session:
        note_id = session.query(MissingNote).one().id

    response = client.post(f"/puuduv/{note_id}/kustuta")

    assert response.status_code == 200
    assert "Märkusi veel ei ole." in response.text
    with Session(engine) as session:
        assert session.query(MissingNote).count() == 0


def test_one_reviewer_cannot_remove_another_reviewers_note(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    _add(client, conversion_id, "R1 kirjutas selle.")
    with Session(engine) as session:
        note_id = session.query(MissingNote).one().id

    client.post(f"/k/{conversion_id}/hinda/vaheta")
    _enter(client, conversion_id, "R2")
    response = client.post(f"/puuduv/{note_id}/kustuta")

    assert response.status_code == 404
    assert "Märkust ei leitud" in response.text
    with Session(engine) as session:
        assert session.query(MissingNote).count() == 1


def test_whitespace_in_a_note_is_collapsed_so_one_note_is_one_line(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")

    _add(client, conversion_id, "  Garantii\n\n  puudub   täielikult. ")

    with Session(engine) as session:
        assert session.query(MissingNote).one().text == "Garantii puudub täielikult."


def test_a_note_without_a_reviewer_code_sends_the_browser_to_the_code_page(client, engine):
    conversion_id = _draft(engine)

    response = _add(client, conversion_id, "Garantii puudub.")

    assert response.headers["HX-Redirect"] == f"/k/{conversion_id}/hinda"
    with Session(engine) as session:
        assert session.query(MissingNote).count() == 0
