"""The missing-aspects heuristic: red, grey, and never an accuracy measure.

The prompt forbids inventing anything the MMR does not say, so "the TK has no warranty
requirement" has two different causes and the panel must never conflate them. The MMR
mentioning an aspect the TK does not cover is a candidate omission - red, with the
matching segment stored so the sentence can be read. Neither mentioning it is not a model
error at all - grey, and advice that the MMR itself is incomplete.

It is a substring search over Estonian stems, which is why it is labelled `heuristiline`
wherever it appears and why a reviewer never sees it (SPEC s14, s15).
"""

from __future__ import annotations

import io

import pytest
from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app import aspects, research, settings_store
from app.excel import research_export
from app.excel.research_export import SHEET_ASPECTS
from app.models import Requirement, Segment
from app.routers.settings_routes import aspects_text, parse_aspects
from tests.conftest import make_conversion, make_requirement

STEMS = {
    "Garantii": ["garantii"],
    "Koolitus": ["koolit", "väljaõp"],
    "Varuosad": ["varuosa"],
}


def _segments(*texts: str) -> list[Segment]:
    return [
        Segment(sid=f"S{index}", text=text, segment_type="SENTENCE", order=index)
        for index, text in enumerate(texts, start=1)
    ]


def _rows(*descriptions: str) -> list[Requirement]:
    return [
        Requirement(id=index, description=text, verif_description="", comments="")
        for index, text in enumerate(descriptions, start=1)
    ]


def _by_name(found) -> dict:
    return {aspect.name: aspect for aspect in found}


# --- the three outcomes ----------------------------------------------------------------


def test_an_aspect_the_mmr_mentions_and_the_tk_misses_is_red_with_its_segment_stored():
    found = _by_name(
        aspects.evaluate(
            STEMS,
            _segments("Seadmele peab olema 24-kuuline garantii.", "Kaal kuni 12 kg."),
            _rows("Kaal peab olema kuni 12 kg."),
        )
    )

    garantii = found["Garantii"]
    assert garantii.state == aspects.MISSING_FROM_TK
    assert garantii.missing is True
    assert garantii.mmr_segments == ["S1"]
    assert garantii.mmr_text == "Seadmele peab olema 24-kuuline garantii."
    assert garantii.tk_rows == []


def test_an_aspect_neither_side_mentions_is_grey():
    found = _by_name(aspects.evaluate(STEMS, _segments("Kaal kuni 12 kg."), _rows("Kaal.")))

    assert found["Varuosad"].state == aspects.ABSENT_EVERYWHERE
    assert found["Varuosad"].mmr_segments == []
    assert found["Varuosad"].mmr_text == ""


def test_an_aspect_the_tk_covers_is_neither_red_nor_grey():
    found = _by_name(
        aspects.evaluate(
            STEMS,
            _segments("Tarnija peab pakkuma koolitust."),
            _rows("Tarnija peab läbi viima kasutajate koolituse."),
        )
    )

    assert found["Koolitus"].state == aspects.COVERED
    assert found["Koolitus"].tk_rows == [1]


def test_stems_match_through_estonian_inflection():
    """Exact-word matching would miss `koolitusel` and `väljaõppe`, which is the whole
    reason the setting holds stems rather than words."""
    found = _by_name(
        aspects.evaluate(
            {"Koolitus": ["koolit", "väljaõp"]},
            _segments("Väljaõppe korraldab tarnija."),
            _rows("Operaatorite koolitusel osaleb kuni 10 inimest."),
        )
    )

    assert found["Koolitus"].mmr_segments == ["S1"]
    assert found["Koolitus"].tk_rows == [1]


def test_matching_ignores_case_on_both_sides():
    found = _by_name(
        aspects.evaluate({"Garantii": ["GARANTII"]}, _segments("garantii kestab 24 kuud"), [])
    )
    assert found["Garantii"].state == aspects.MISSING_FROM_TK


def test_a_mention_in_a_comment_or_a_verification_description_counts_as_covered():
    rows = [
        Requirement(
            id=1,
            description="Tarnija kohustused.",
            verif_description="Esitatakse garantiikiri.",
            comments="",
        )
    ]
    found = _by_name(aspects.evaluate({"Garantii": ["garantii"]}, _segments("Garantii 24 kuud."), rows))

    assert found["Garantii"].state == aspects.COVERED


def test_the_category_name_alone_does_not_make_an_aspect_covered():
    """A category is a heading, not a requirement. Counting it would report an aspect as
    covered when no row covers it."""
    rows = [
        Requirement(
            id=1,
            category="Koolitus ja dokumentatsioon",
            description="Kohver peab olema veekindel.",
            verif_description="",
            comments="",
        )
    ]
    found = _by_name(aspects.evaluate({"Koolitus": ["koolit"]}, _segments("Koolitus on vajalik."), rows))

    assert found["Koolitus"].state == aspects.MISSING_FROM_TK


def test_the_order_of_the_setting_is_the_order_of_the_panel():
    found = aspects.evaluate(STEMS, _segments("Midagi muud."), [])
    assert [aspect.name for aspect in found] == list(STEMS)


# --- against the database --------------------------------------------------------------


def test_a_soft_deleted_row_no_longer_covers_an_aspect(seeded):
    """A row the author removed is not in the TK any more, so the aspect it covered is a
    candidate omission again."""
    session = seeded
    conversion = make_conversion(session)
    session.add(
        Segment(
            conversion_id=conversion.id,
            sid="S9",
            text="Tarnija peab andma 24-kuulise garantii.",
            segment_type="SENTENCE",
            order=9,
        )
    )
    row = make_requirement(
        session, conversion, order=0, description="Garantii peab olema 24 kuud."
    )
    session.flush()
    assert _by_name(aspects.for_conversion(session, conversion))["Garantii"].state == (
        aspects.COVERED
    )

    row.deleted = True
    session.flush()

    assert _by_name(aspects.for_conversion(session, conversion))["Garantii"].state == (
        aspects.MISSING_FROM_TK
    )


def test_the_stems_come_from_the_setting_and_fall_back_when_it_is_unusable(seeded):
    session = seeded
    settings_store.set_json(session, settings_store.MISSING_ASPECTS, {"Pakend": ["pakend"]})
    assert aspects.stems_setting(session) == {"Pakend": ["pakend"]}

    settings_store.set_value(session, settings_store.MISSING_ASPECTS, "[]")
    assert aspects.stems_setting(session) == settings_store.DEFAULT_MISSING_ASPECTS


# --- the panel -------------------------------------------------------------------------


def test_the_panel_is_on_the_authors_page_labelled_heuristic(client, engine):
    with Session(engine) as session:
        conversion = make_conversion(session)
        session.add(
            Segment(
                conversion_id=conversion.id,
                sid="S9",
                text="Tarnija peab andma 24-kuulise garantii.",
                segment_type="SENTENCE",
                order=9,
            )
        )
        make_requirement(session, conversion, order=0, description="Kaal kuni 12 kg.")
        session.commit()
        conversion_id = conversion.id

    page = client.get(f"/k/{conversion_id}").text

    assert "Puuduvad aspektid" in page
    assert "heuristiline" in page
    assert "MMR mainib, TK-s ei ole" in page
    assert "Tarnija peab andma 24-kuulise garantii." in page
    assert "Kumbki ei maini" in page


# --- the research record ---------------------------------------------------------------


def test_the_research_export_stores_the_matching_segment_per_aspect(seeded):
    session = seeded
    conversion = make_conversion(session)
    session.add(
        Segment(
            conversion_id=conversion.id,
            sid="S9",
            text="Tarnija peab andma 24-kuulise garantii.",
            segment_type="SENTENCE",
            order=9,
        )
    )
    make_requirement(session, conversion, order=0, description="Kaal kuni 12 kg.")
    session.flush()

    doc = research.research_doc(session, conversion)
    payload = research_export.to_bytes(doc, uncertain_fill="")
    ws = load_workbook(io.BytesIO(payload))[SHEET_ASPECTS]

    headers = [cell.value for cell in ws[1]]
    rows = {row[0]: dict(zip(headers, row)) for row in ws.iter_rows(min_row=2, values_only=True)}
    assert rows["Garantii"]["seisund"] == aspects.MISSING_FROM_TK
    assert rows["Garantii"]["mmr_lõigud"] == "S9"
    assert rows["Garantii"]["mmr_tekst"] == "Tarnija peab andma 24-kuulise garantii."
    assert rows["Garantii"]["tk_katab"] == "ei"


def test_the_overview_counts_the_red_and_grey_aspects(seeded):
    session = seeded
    conversion = make_conversion(session)
    session.add(
        Segment(
            conversion_id=conversion.id,
            sid="S9",
            text="Tarnija peab andma garantii ja korraldama koolituse.",
            segment_type="SENTENCE",
            order=9,
        )
    )
    make_requirement(session, conversion, order=0, description="Koolitus kestab 2 päeva.")
    session.flush()

    doc = research.research_doc(session, conversion)
    overview = dict(doc.overview)

    # Two reds, and the second one is the heuristic showing its teeth: the word
    # "Tarnija" contains the `tarn` stem of the Tarne aspect, although the sentence says
    # nothing about delivery. That is exactly why the count is labelled heuristiline and
    # is never read as an accuracy number (SPEC s14, s23).
    assert [a.name for a in aspects.missing(doc.aspects)] == ["Garantii", "Tarne"]
    assert overview["aspekte_mmr_mainib_tk_ei_kata"] == "2"
    assert int(overview["aspekte_kumbki_ei_maini"]) >= 1
    assert overview["aspekte_kokku"] == str(len(settings_store.DEFAULT_MISSING_ASPECTS))


# --- the setting's editor --------------------------------------------------------------


def test_the_stems_round_trip_through_the_settings_text_format():
    text = aspects_text(STEMS)
    assert "Koolitus: koolit, väljaõp" in text
    assert parse_aspects(text) == STEMS


@pytest.mark.parametrize("raw", ["Garantii", "Garantii:", ": garantii", "  Koolitus  "])
def test_a_malformed_stem_line_is_refused_rather_than_dropped(raw):
    """A stem list that quietly lost "garantii" would make every TK look complete."""
    with pytest.raises(ValueError):
        parse_aspects(raw)


def test_saving_the_stems_from_the_settings_page_changes_what_the_panel_finds(client, engine):
    response = client.post(
        "/seaded", data={"missing_aspects": "Ratas: ratta, rattad"}, follow_redirects=False
    )
    assert response.status_code == 200
    assert "Seaded salvestatud." in response.text

    with Session(engine) as session:
        assert aspects.stems_setting(session) == {"Ratas": ["ratta", "rattad"]}


def test_clearing_the_stem_box_restores_the_seeded_list(client, engine):
    client.post("/seaded", data={"missing_aspects": ""})

    with Session(engine) as session:
        assert aspects.stems_setting(session) == settings_store.DEFAULT_MISSING_ASPECTS
