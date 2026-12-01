"""Hinda mode: a read-only view of the draft, entered under an anonymous code.

Part 2 puts three product engineers in front of the same draft. Two things have to hold
before anything else is worth measuring. The draft must be untouchable from here - three
engineers editing one TK would overwrite each other and destroy the raw-vs-final diff
that measures review effort (SPEC s12) - and the only identity the app stores for them is
a short anonymous code held in the session, never a name.
"""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from app import reviewing
from app.models import Requirement
from tests.conftest import make_conversion, make_requirement


def _draft(engine, rows: int = 2):
    with Session(engine) as session:
        conversion = make_conversion(session)
        for order in range(rows):
            make_requirement(
                session,
                conversion,
                order=order,
                description=f"Nõue {order} peab olema täidetud.",
            )
        session.commit()
        return conversion.id


def _enter(client, conversion_id: int, code: str = "R1"):
    return client.post(
        f"/k/{conversion_id}/hinda/kood",
        data={"reviewer_code": code},
        follow_redirects=False,
    )


# --- the anonymous code ----------------------------------------------------------------


def test_the_reviewer_code_is_normalised_so_one_person_is_one_code(seeded):
    assert reviewing.normalise_code(" r1 ") == "R1"
    assert reviewing.normalise_code("R1") == "R1"


@pytest.mark.parametrize("raw", ["", "   ", "R 1", "Mari Maasikas", "-R1", "R" * 21, "R1!"])
def test_a_code_that_is_not_a_short_anonymous_token_is_refused(seeded, raw):
    with pytest.raises(reviewing.InvalidReviewerCode):
        reviewing.normalise_code(raw)


def test_hinda_asks_for_a_code_before_it_shows_anything(client, engine):
    conversion_id = _draft(engine)

    response = client.get(f"/k/{conversion_id}/hinda")

    assert response.status_code == 200
    assert "Sisesta hindaja kood" in response.text
    assert "Nõue 0 peab olema täidetud." not in response.text


def test_entering_a_code_opens_the_draft_under_that_code(client, engine):
    conversion_id = _draft(engine)

    assert _enter(client, conversion_id).status_code == 303
    page = client.get(f"/k/{conversion_id}/hinda")

    assert page.status_code == 200
    assert "Nõue 0 peab olema täidetud." in page.text
    assert "R1" in page.text


def test_a_rejected_code_is_explained_and_nothing_is_opened(client, engine):
    conversion_id = _draft(engine)

    response = _enter(client, conversion_id, "Mari Maasikas")

    assert response.status_code == 400
    assert "Hindaja kood ei ole lubatud kujul." in response.text
    assert client.get(f"/k/{conversion_id}/hinda").status_code == 200
    assert "Sisesta hindaja kood" in client.get(f"/k/{conversion_id}/hinda").text


def test_changing_reviewer_drops_the_code_and_asks_again(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id)

    assert client.post(f"/k/{conversion_id}/hinda/vaheta", follow_redirects=False).status_code == 303
    assert "Sisesta hindaja kood" in client.get(f"/k/{conversion_id}/hinda").text


# --- read-only -------------------------------------------------------------------------


def test_the_hinda_table_carries_no_editing_controls(client, engine):
    """The guarantee is structural, not a matter of discipline: the only endpoint the
    page posts to is the flag, and Paranda mode's inline-edit routes appear nowhere."""
    conversion_id = _draft(engine)
    _enter(client, conversion_id)

    page = client.get(f"/k/{conversion_id}/hinda").text

    with Session(engine) as session:
        ids = [r.id for r in session.query(Requirement).order_by(Requirement.id)]
    for requirement_id in ids:
        assert f'hx-post="/rida/{requirement_id}"' not in page
        assert f'hx-post="/rida/{requirement_id}/kustuta"' not in page
        assert f'hx-post="/rida/{requirement_id}/liiguta"' not in page
    assert "<textarea" not in page
    assert f"/k/{conversion_id}/rida" not in page
    assert "Lisa rida" not in page
    assert "Kustuta rida" not in page


def test_the_authors_own_tooling_is_absent_from_the_reviewer_page(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id)

    page = client.get(f"/k/{conversion_id}/hinda").text

    assert "Uurimisandmed" not in page
    assert "Seaded" not in page
    assert "Uus konversioon" not in page
    assert "Konverteeri" not in page


def test_a_soft_deleted_row_is_not_put_in_front_of_a_reviewer(client, engine):
    """A deleted row is research data - model over-generation - but it is not part of the
    TK under review, so asking three engineers to judge it would measure nothing."""
    with Session(engine) as session:
        conversion = make_conversion(session)
        make_requirement(session, conversion, order=0, description="Alles jäänud nõue.")
        make_requirement(
            session, conversion, order=1, description="Kustutatud nõue.", deleted=True
        )
        session.commit()
        conversion_id = conversion.id

    _enter(client, conversion_id)
    page = client.get(f"/k/{conversion_id}/hinda").text

    assert "Alles jäänud nõue." in page
    assert "Kustutatud nõue." not in page


def test_opening_hinda_changes_nothing_in_the_draft(client, engine):
    conversion_id = _draft(engine)
    with Session(engine) as session:
        before = [
            (r.id, r.description, r.edited_by_user)
            for r in session.query(Requirement).order_by(Requirement.id)
        ]

    _enter(client, conversion_id)
    client.get(f"/k/{conversion_id}/hinda")

    with Session(engine) as session:
        after = [
            (r.id, r.description, r.edited_by_user)
            for r in session.query(Requirement).order_by(Requirement.id)
        ]
    assert after == before


def test_hinda_on_an_unknown_conversion_is_a_clear_404(client):
    response = client.get("/k/9999/hinda")
    assert response.status_code == 404
    assert "Konversiooni ei leitud" in response.text
