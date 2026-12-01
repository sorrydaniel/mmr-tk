"""The flag UI: one click, three states, saved immediately.

Hinda mode borrows Paranda mode's bargain - every change is written the moment it is
made - because a reviewer who has to press Save will not get through forty rows, and a
flag lost to a closed tab is a missing data point rather than an inconvenience. What is
pinned here is the round trip: posting a flag stores it, the row that comes back shows
it, and a second reviewer in the same browser sees none of it.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Requirement, RequirementFlag
from tests.conftest import make_conversion, make_requirement


def _draft(engine, rows: int = 2):
    with Session(engine) as session:
        conversion = make_conversion(session)
        for order in range(rows):
            make_requirement(
                session, conversion, order=order, description=f"Nõue {order} peab olema täidetud."
            )
        session.commit()
        return conversion.id, [
            r.id for r in session.query(Requirement).order_by(Requirement.id)
        ]


def _enter(client, conversion_id: int, code: str):
    client.post(f"/k/{conversion_id}/hinda/kood", data={"reviewer_code": code})


def _flag(client, requirement_id: int, lipp: str = "", markus: str = ""):
    return client.post(f"/rida/{requirement_id}/lipp", data={"lipp": lipp, "markus": markus})


def _stored(engine, requirement_id: int, code: str) -> RequirementFlag | None:
    with Session(engine) as session:
        return (
            session.query(RequirementFlag)
            .filter_by(requirement_id=requirement_id, reviewer_code=code)
            .one_or_none()
        )


def test_posting_a_flag_stores_it_and_returns_the_row_showing_it(client, engine):
    conversion_id, ids = _draft(engine)
    _enter(client, conversion_id, "R1")

    response = _flag(client, ids[0], "VALE", "Mõõtühik on vale.")

    assert response.status_code == 200
    assert f'id="hinda-row-{ids[0]}"' in response.text
    assert "Mõõtühik on vale." in response.text
    stored = _stored(engine, ids[0], "R1")
    assert (stored.flag, stored.note) == ("VALE", "Mõõtühik on vale.")


def test_the_three_states_are_the_only_ones_offered(client, engine):
    conversion_id, _ = _draft(engine)
    _enter(client, conversion_id, "R1")

    page = client.get(f"/k/{conversion_id}/hinda").text

    assert "– märgistamata –" in page
    assert ">vale<" in page
    assert ">vajab muutmist<" in page


def test_a_flag_can_be_changed_and_cleared_again(client, engine):
    conversion_id, ids = _draft(engine)
    _enter(client, conversion_id, "R1")

    _flag(client, ids[0], "VALE", "Esimene arvamus.")
    _flag(client, ids[0], "VAJAB_MUUTMIST", "Teine arvamus.")
    assert _stored(engine, ids[0], "R1").flag == "VAJAB_MUUTMIST"

    _flag(client, ids[0], "", "")
    assert _stored(engine, ids[0], "R1") is None


def test_the_note_is_optional_on_either_side(client, engine):
    conversion_id, ids = _draft(engine)
    _enter(client, conversion_id, "R1")

    _flag(client, ids[0], "VALE", "")
    assert _stored(engine, ids[0], "R1").note is None

    _flag(client, ids[1], "", "Ei ole kindel, aga vaadake üle.")
    assert _stored(engine, ids[1], "R1").flag is None
    assert _stored(engine, ids[1], "R1").note == "Ei ole kindel, aga vaadake üle."


def test_a_too_long_note_is_refused_visibly_and_the_stored_flag_is_untouched(client, engine):
    conversion_id, ids = _draft(engine)
    _enter(client, conversion_id, "R1")
    _flag(client, ids[0], "VALE", "Lühike ja õige.")

    response = _flag(client, ids[0], "VALE", "x" * 501)

    assert response.status_code == 200
    assert "Märkus on liiga pikk" in response.text
    assert _stored(engine, ids[0], "R1").note == "Lühike ja õige."


def test_an_unknown_flag_value_is_refused_without_writing_anything(client, engine):
    conversion_id, ids = _draft(engine)
    _enter(client, conversion_id, "R1")

    response = _flag(client, ids[0], "VIGA", "")

    assert response.status_code == 200
    assert "Tundmatu lipu väärtus." in response.text
    assert _stored(engine, ids[0], "R1") is None


def test_the_flag_survives_a_reload_of_the_page(client, engine):
    conversion_id, ids = _draft(engine)
    _enter(client, conversion_id, "R1")
    _flag(client, ids[1], "VAJAB_MUUTMIST", "Sõnastus on lohakas.")

    page = client.get(f"/k/{conversion_id}/hinda").text

    assert "Sõnastus on lohakas." in page
    assert 'value="VAJAB_MUUTMIST" selected' in page


def test_the_next_reviewer_in_the_same_browser_sees_an_empty_sheet(client, engine):
    """The reviewer code is the whole identity, so handing the laptop to the next
    engineer must not hand over the previous one's judgements."""
    conversion_id, ids = _draft(engine)
    _enter(client, conversion_id, "R1")
    _flag(client, ids[0], "VALE", "R1 ütleb, et see on vale.")

    client.post(f"/k/{conversion_id}/hinda/vaheta")
    _enter(client, conversion_id, "R2")
    page = client.get(f"/k/{conversion_id}/hinda").text

    assert "R1 ütleb, et see on vale." not in page
    assert "selected>– märgistamata –" in page or "– märgistamata –" in page
    assert 'value="VALE" selected' not in page


def test_three_reviewers_flag_the_same_row_without_touching_each_other(client, engine):
    conversion_id, ids = _draft(engine)
    for code, flag in (("R1", "VALE"), ("R2", "VAJAB_MUUTMIST"), ("R3", "VALE")):
        client.post(f"/k/{conversion_id}/hinda/vaheta")
        _enter(client, conversion_id, code)
        _flag(client, ids[0], flag, f"{code} märkus.")

    with Session(engine) as session:
        rows = (
            session.query(RequirementFlag)
            .filter_by(requirement_id=ids[0])
            .order_by(RequirementFlag.reviewer_code)
            .all()
        )
    assert [(r.reviewer_code, r.flag, r.note) for r in rows] == [
        ("R1", "VALE", "R1 märkus."),
        ("R2", "VAJAB_MUUTMIST", "R2 märkus."),
        ("R3", "VALE", "R3 märkus."),
    ]


def test_flagging_does_not_mark_the_row_edited_or_change_its_text(client, engine):
    """The raw-vs-final diff measures the author's review effort. A reviewer's flag is
    not an edit, and must not look like one."""
    conversion_id, ids = _draft(engine)
    _enter(client, conversion_id, "R1")

    _flag(client, ids[0], "VALE", "Vale ühik.")

    with Session(engine) as session:
        row = session.get(Requirement, ids[0])
        assert row.edited_by_user is False
        assert row.description == "Nõue 0 peab olema täidetud."


def test_flagging_without_a_reviewer_code_sends_the_browser_back_to_the_code_page(
    client, engine
):
    conversion_id, ids = _draft(engine)

    response = _flag(client, ids[0], "VALE", "")

    assert response.headers["HX-Redirect"] == f"/k/{conversion_id}/hinda"
    assert _stored(engine, ids[0], "R1") is None


def test_flagging_a_soft_deleted_row_is_a_404(client, engine):
    with Session(engine) as session:
        conversion = make_conversion(session)
        row = make_requirement(session, conversion, order=0, deleted=True)
        session.commit()
        conversion_id, requirement_id = conversion.id, row.id

    _enter(client, conversion_id, "R1")
    response = _flag(client, requirement_id, "VALE", "")

    assert response.status_code == 404
    assert "Rida ei leitud" in response.text
