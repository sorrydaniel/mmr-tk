"""What Hinda mode shows, and what no setting can make it show.

`hinda_show_hints` (default true) governs one group only: the numbered MMR, the per-row
source-segment links and the `uncertain` highlight with its reason. Those are part of
what Part 2 tests, and turning them off is the second condition of the hints-vs-no-hints
study in the backlog.

Everything else is hidden unconditionally. A reviewer who is told which word triggered
the classification, or which rows the app itself already suspects, has stopped judging
the draft and started checking the app's homework - and a reviewer who can see another
reviewer's flags is no longer an independent rater.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app import settings_store
from app.models import Run
from tests.conftest import make_conversion, make_requirement


def _draft(engine):
    with Session(engine) as session:
        conversion = make_conversion(session)
        make_requirement(
            session,
            conversion,
            order=0,
            description="Kohver peab olema veekindel.",
            uncertain=True,
            sids=("S1",),
        )
        make_requirement(session, conversion, order=1, description="Kaal kuni 12 kg.")
        session.add(
            Run(
                conversion_id=conversion.id,
                mmr_id=conversion.mmr_id,
                model="claude-test-mudel",
                input_tokens=1234,
                output_tokens=5678,
                rows_generated=2,
                schema_valid=True,
                uncertain_rows=1,
                status="done",
                mock=True,
            )
        )
        session.commit()
        return conversion.id


def _hints(engine, value: str) -> None:
    with Session(engine) as session:
        settings_store.set_value(session, settings_store.HINDA_SHOW_HINTS, value)
        session.commit()


def _page(client, conversion_id: int, code: str = "R1") -> str:
    client.post(f"/k/{conversion_id}/hinda/kood", data={"reviewer_code": code})
    return client.get(f"/k/{conversion_id}/hinda").text


def test_the_setting_defaults_to_showing_the_hints(seeded):
    from app import reviewing

    assert reviewing.show_hints(seeded) is True


def test_with_hints_on_the_numbered_mmr_the_sources_and_the_uncertain_reason_are_shown(
    client, engine
):
    conversion_id = _draft(engine)
    _hints(engine, "true")

    page = _page(client, conversion_id)

    assert "Nummerdatud MMR" in page
    assert "Allikas" in page
    assert ">S1<" in page
    assert "Mudel ei olnud kindel." in page
    assert "#EFEBF6" in page


def test_with_hints_off_none_of_the_three_is_shown(client, engine):
    conversion_id = _draft(engine)
    _hints(engine, "false")

    page = _page(client, conversion_id)

    assert "Nummerdatud MMR" not in page
    assert "Allikas" not in page
    assert ">S1<" not in page
    assert "Mudel ei olnud kindel." not in page
    assert "#EFEBF6" not in page


def test_the_rows_themselves_are_unchanged_by_the_setting(client, engine):
    """The hints are an aid, not the data. Both conditions review the same TK."""
    conversion_id = _draft(engine)

    _hints(engine, "true")
    with_hints = _page(client, conversion_id)
    _hints(engine, "false")
    without_hints = _page(client, conversion_id)

    for page in (with_hints, without_hints):
        assert "Kohver peab olema veekindel." in page
        assert "Kaal kuni 12 kg." in page
        assert "– märgistamata –" in page


def test_the_classification_signal_is_hidden_whatever_the_setting_says(client, engine):
    conversion_id = _draft(engine)
    for value in ("true", "false"):
        _hints(engine, value)
        page = _page(client, conversion_id)
        assert "„peab“" not in page


def test_the_category_source_tag_is_hidden_whatever_the_setting_says(client, engine):
    conversion_id = _draft(engine)
    for value in ("true", "false"):
        _hints(engine, value)
        page = _page(client, conversion_id)
        assert "loendist" not in page
        assert ">uus<" not in page


def test_run_metadata_is_hidden_whatever_the_setting_says(client, engine):
    """Which model wrote the draft, how long it took and how many rows it produced are
    the author's numbers. A reviewer who knows them is primed."""
    conversion_id = _draft(engine)
    for value in ("true", "false"):
        _hints(engine, value)
        page = _page(client, conversion_id)
        assert "claude-test-mudel" not in page
        assert "1234" not in page
        assert "Viimane käivitus" not in page
        assert "Mock-režiim" not in page


def test_the_missing_aspects_panel_is_hidden_whatever_the_setting_says(client, engine):
    conversion_id = _draft(engine)
    for value in ("true", "false"):
        _hints(engine, value)
        page = _page(client, conversion_id)
        assert "Puuduvad aspektid" not in page
        assert "heuristiline" not in page


def test_another_reviewers_work_is_hidden_whatever_the_setting_says(client, engine):
    conversion_id = _draft(engine)
    client.post(f"/k/{conversion_id}/hinda/kood", data={"reviewer_code": "R1"})
    client.get(f"/k/{conversion_id}/hinda")
    rows = client.get(f"/k/{conversion_id}/hinda").text
    assert "R1" in rows  # the reviewer sees their own code
    requirement_id = rows.split('id="hinda-row-')[1].split('"')[0]
    client.post(
        f"/rida/{requirement_id}/lipp", data={"lipp": "VALE", "markus": "R1 eksklusiivne märkus."}
    )
    client.post(f"/k/{conversion_id}/puuduv", data={"tekst": "R1 eksklusiivne puudus."})
    client.post(f"/k/{conversion_id}/hinda/vaheta")

    for value in ("true", "false"):
        _hints(engine, value)
        page = _page(client, conversion_id, "R2")
        assert "R1 eksklusiivne märkus." not in page
        assert "R1 eksklusiivne puudus." not in page
        assert "R1" not in page
