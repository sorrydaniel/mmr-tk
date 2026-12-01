"""`RequirementFlag`, keyed (requirement, reviewer_code).

Part 2's whole value is three *independent* judgements per row: inter-rater agreement is
meaningless if the second engineer can see what the first one wrote, and worse than
meaningless if one overwrites the other. So the key is the pair, the uniqueness is
enforced in the database, and every read is filtered by reviewer code in the query.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import reviewing
from app.models import RequirementFlag
from tests.conftest import make_conversion, make_requirement


def _two_rows(session):
    conversion = make_conversion(session)
    first = make_requirement(session, conversion, order=0, description="Esimene nõue.")
    second = make_requirement(session, conversion, order=1, description="Teine nõue.")
    return conversion, first, second


def test_the_same_row_holds_one_flag_per_reviewer(seeded):
    session = seeded
    conversion, first, _ = _two_rows(session)

    reviewing.set_flag(session, first, "R1", "VALE", "Mõõtühik on vale.")
    reviewing.set_flag(session, first, "R2", "VAJAB_MUUTMIST", "Sõnastus on lohakas.")
    reviewing.set_flag(session, first, "R3", None, None)

    assert len(session.query(RequirementFlag).all()) == 2
    assert reviewing.flag_for(session, first, "R1").flag == "VALE"
    assert reviewing.flag_for(session, first, "R2").flag == "VAJAB_MUUTMIST"
    assert reviewing.flag_for(session, first, "R3") is None


def test_a_reviewer_reads_only_their_own_flags(seeded):
    session = seeded
    conversion, first, second = _two_rows(session)

    reviewing.set_flag(session, first, "R1", "VALE", "R1 märkus.")
    reviewing.set_flag(session, second, "R2", "VALE", "R2 märkus.")

    r1 = reviewing.flags_for(session, conversion, "R1")
    r2 = reviewing.flags_for(session, conversion, "R2")

    assert list(r1) == [first.id]
    assert r1[first.id].note == "R1 märkus."
    assert list(r2) == [second.id]
    assert r2[second.id].note == "R2 märkus."
    assert reviewing.flags_for(session, conversion, "R3") == {}


def test_setting_a_flag_again_updates_that_reviewers_row_and_no_one_elses(seeded):
    session = seeded
    conversion, first, _ = _two_rows(session)
    reviewing.set_flag(session, first, "R1", "VALE", "Esimene arvamus.")
    reviewing.set_flag(session, first, "R2", "VALE", "Teise arvamus.")

    reviewing.set_flag(session, first, "R1", "VAJAB_MUUTMIST", "Parandatud arvamus.")

    assert len(session.query(RequirementFlag).all()) == 2
    assert reviewing.flag_for(session, first, "R1").flag == "VAJAB_MUUTMIST"
    assert reviewing.flag_for(session, first, "R1").note == "Parandatud arvamus."
    assert reviewing.flag_for(session, first, "R2").note == "Teise arvamus."


def test_clearing_both_the_flag_and_the_note_removes_the_row(seeded):
    """"Empty" is the absence of a judgement, not a stored one. The export has to be able
    to tell "said nothing" from "looked and said it was fine"."""
    session = seeded
    conversion, first, _ = _two_rows(session)
    reviewing.set_flag(session, first, "R1", "VALE", "Esialgne.")

    assert reviewing.set_flag(session, first, "R1", None, None) is None
    assert session.query(RequirementFlag).all() == []


def test_a_note_without_a_flag_is_kept(seeded):
    session = seeded
    conversion, first, _ = _two_rows(session)

    stored = reviewing.set_flag(session, first, "R1", None, "Ei ole kindel, aga vaadake üle.")

    assert stored.flag is None
    assert stored.note == "Ei ole kindel, aga vaadake üle."


def test_the_database_itself_refuses_a_second_flag_for_one_pair(seeded):
    """The uniqueness is a constraint, not a convention: the table shipped with it in the
    initial migration, so no phase 3 code path can produce two judgements for one pair."""
    session = seeded
    conversion, first, _ = _two_rows(session)
    session.add(
        RequirementFlag(
            requirement_id=first.id,
            conversion_id=conversion.id,
            reviewer_code="R1",
            flag="VALE",
        )
    )
    session.add(
        RequirementFlag(
            requirement_id=first.id,
            conversion_id=conversion.id,
            reviewer_code="R1",
            flag="VAJAB_MUUTMIST",
        )
    )

    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


@pytest.mark.parametrize("raw", ["VIGA", "wrong", "0", "VALE2", "VAJAB MUUTMIST"])
def test_an_unknown_flag_value_is_refused(seeded, raw):
    with pytest.raises(reviewing.InvalidFlag):
        reviewing.normalise_flag(raw)


def test_the_flag_values_are_normalised_like_the_reviewer_code(seeded):
    assert reviewing.normalise_flag(" vale ") == "VALE"
    assert reviewing.normalise_flag("vajab_muutmist") == "VAJAB_MUUTMIST"
    assert reviewing.normalise_flag("") is None
    assert reviewing.normalise_flag(None) is None


def test_a_note_longer_than_the_limit_is_refused_rather_than_truncated(seeded):
    with pytest.raises(reviewing.InvalidFlag):
        reviewing.normalise_note("x" * (reviewing.MAX_NOTE_CHARS + 1))

    assert reviewing.normalise_note("  " ) is None
    assert reviewing.normalise_note(" lühike ") == "lühike"


def test_the_reviewer_codes_of_a_conversion_are_listed_for_the_author(seeded):
    session = seeded
    conversion, first, second = _two_rows(session)
    reviewing.set_flag(session, first, "R2", "VALE", None)
    reviewing.set_flag(session, second, "R1", "VALE", None)

    assert reviewing.reviewer_codes(session, conversion) == ["R1", "R2"]


def test_the_page_context_carries_only_the_session_reviewers_flags(seeded):
    """Belt and braces for the one leak that would invalidate Part 2: the dict handed to
    the template never contains another reviewer's work, so no template can print it."""
    from app.routers.reviews import hinda_context

    session = seeded
    conversion, first, second = _two_rows(session)
    reviewing.set_flag(session, first, "R1", "VALE", "R1 ütleb vale.")
    reviewing.set_flag(session, second, "R2", "VALE", "R2 ütleb vale.")

    context = hinda_context(session, conversion, "R1")

    assert list(context["flags"]) == [first.id]
    assert "R2" not in repr(context["flags"])
