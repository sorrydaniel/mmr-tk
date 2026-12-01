"""The timer per (conversion, reviewer_code), in minutes to one decimal.

How long a reviewer spent is study data: review time beside flag counts is what could
ever say whether the hints made anyone faster. So it is per reviewer, it survives a page
refresh, it does not run again just because someone reopened the page to look something
up, and a tab left open overnight is banked at a cap rather than recorded as nine hours
of review.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app import reviewing
from app.models import Review
from tests.conftest import make_conversion, make_requirement


def _draft(engine):
    with Session(engine) as session:
        conversion = make_conversion(session)
        make_requirement(session, conversion, order=0)
        session.commit()
        return conversion.id


def _enter(client, conversion_id: int, code: str):
    client.post(f"/k/{conversion_id}/hinda/kood", data={"reviewer_code": code})


def _review(engine, code: str) -> Review | None:
    with Session(engine) as session:
        return session.query(Review).filter_by(reviewer_code=code).one_or_none()


def _back_date(engine, code: str, minutes: float) -> None:
    """Pretend the open segment started `minutes` ago."""
    with Session(engine) as session:
        review = session.query(Review).filter_by(reviewer_code=code).one()
        review.started_at = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        session.commit()


def test_opening_hinda_starts_a_timer_for_that_reviewer_and_that_conversion(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")

    client.get(f"/k/{conversion_id}/hinda")

    review = _review(engine, "R1")
    assert review is not None
    assert (review.conversion_id, review.mode) == (conversion_id, "HINDA")
    assert review.ended_at is None


def test_refreshing_the_page_neither_restarts_nor_duplicates_the_timer(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    client.get(f"/k/{conversion_id}/hinda")
    started = _review(engine, "R1").started_at

    client.get(f"/k/{conversion_id}/hinda")
    client.get(f"/k/{conversion_id}/hinda")

    with Session(engine) as session:
        assert session.query(Review).count() == 1
    assert _review(engine, "R1").started_at == started


def test_stopping_banks_the_minutes_to_one_decimal(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    client.get(f"/k/{conversion_id}/hinda")
    _back_date(engine, "R1", 12.34)

    response = client.post(f"/k/{conversion_id}/hinda/lopeta")

    assert response.status_code == 200
    review = _review(engine, "R1")
    assert review.ended_at is not None
    assert review.minutes == 12.3
    assert "12,3 min" in response.text
    assert "lõpetatud" in response.text


def test_a_stopped_timer_stays_stopped_when_the_page_is_reopened(client, engine):
    """Reloading the page to look something up must not quietly start billing again.
    Carrying on is a button the reviewer presses."""
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    client.get(f"/k/{conversion_id}/hinda")
    _back_date(engine, "R1", 5.0)
    client.post(f"/k/{conversion_id}/hinda/lopeta")

    client.get(f"/k/{conversion_id}/hinda")

    review = _review(engine, "R1")
    assert review.ended_at is not None
    assert review.minutes == 5.0


def test_continuing_adds_a_second_segment_on_top_of_the_banked_minutes(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    client.get(f"/k/{conversion_id}/hinda")
    _back_date(engine, "R1", 4.0)
    client.post(f"/k/{conversion_id}/hinda/lopeta")

    client.post(f"/k/{conversion_id}/hinda/jatka")
    assert _review(engine, "R1").ended_at is None
    _back_date(engine, "R1", 3.0)
    client.post(f"/k/{conversion_id}/hinda/lopeta")

    assert _review(engine, "R1").minutes == 7.0


def test_stopping_twice_does_not_add_time_again(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    client.get(f"/k/{conversion_id}/hinda")
    _back_date(engine, "R1", 6.0)

    client.post(f"/k/{conversion_id}/hinda/lopeta")
    client.post(f"/k/{conversion_id}/hinda/lopeta")

    assert _review(engine, "R1").minutes == 6.0


def test_a_segment_left_open_too_long_is_banked_at_the_cap(client, engine):
    """A tab forgotten overnight would otherwise record nine hours of "review". The
    number stays usable and the timestamps stay in the export for anyone checking."""
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    client.get(f"/k/{conversion_id}/hinda")
    _back_date(engine, "R1", 60 * 14)

    client.get(f"/k/{conversion_id}/hinda")

    review = _review(engine, "R1")
    assert review.minutes == reviewing.SEGMENT_CAP_MINUTES
    assert reviewing.elapsed_minutes(review) < reviewing.SEGMENT_CAP_MINUTES + 1


def test_each_reviewer_has_their_own_clock(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    client.get(f"/k/{conversion_id}/hinda")
    _back_date(engine, "R1", 10.0)
    client.post(f"/k/{conversion_id}/hinda/lopeta")

    client.post(f"/k/{conversion_id}/hinda/vaheta")
    _enter(client, conversion_id, "R2")
    client.get(f"/k/{conversion_id}/hinda")
    _back_date(engine, "R2", 2.0)
    client.post(f"/k/{conversion_id}/hinda/lopeta")

    assert _review(engine, "R1").minutes == 10.0
    assert _review(engine, "R2").minutes == 2.0


def test_a_reviewer_is_not_shown_another_reviewers_time(client, engine):
    conversion_id = _draft(engine)
    _enter(client, conversion_id, "R1")
    client.get(f"/k/{conversion_id}/hinda")
    _back_date(engine, "R1", 44.0)
    client.post(f"/k/{conversion_id}/hinda/lopeta")

    client.post(f"/k/{conversion_id}/hinda/vaheta")
    _enter(client, conversion_id, "R2")
    page = client.get(f"/k/{conversion_id}/hinda").text

    assert "44,0 min" not in page
    assert "0,0 min" in page


def test_the_same_reviewer_times_two_conversions_separately(client, engine):
    first = _draft(engine)
    with Session(engine) as session:
        second_conversion = make_conversion(session, mmr_id="mmr_teine", title="Teine")
        make_requirement(session, second_conversion, order=0)
        session.commit()
        second = second_conversion.id

    _enter(client, first, "R1")
    client.get(f"/k/{first}/hinda")
    client.get(f"/k/{second}/hinda")

    with Session(engine) as session:
        rows = session.query(Review).filter_by(reviewer_code="R1").all()
    assert sorted(r.conversion_id for r in rows) == sorted([first, second])


def test_the_elapsed_total_is_rounded_to_one_decimal(seeded):
    session = seeded
    conversion = make_conversion(session)
    review = reviewing.open_review(session, conversion, "R1")
    review.started_at = datetime.now(timezone.utc) - timedelta(seconds=99)

    assert reviewing.elapsed_minutes(review) == 1.7


def test_elapsed_minutes_of_a_reviewer_who_never_opened_the_page_is_zero(seeded):
    assert reviewing.elapsed_minutes(None) == 0.0
