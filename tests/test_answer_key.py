"""The answer key: a locked artefact whose timestamp has to predate both arms.

The author of this tool is also its reviewer and its scorer (SPEC s23). The pre-written
key is the main defence against unconscious hindsight, and a key is only a prediction if
it existed before the thing it predicts - so the app records when it arrived, refuses to
let it be replaced, and flags it when it is not earlier than every arm that already
exists.

The file itself is deliberately not stored. Phase 2 ships as code only, and the key's
content is the author's own artefact; what the study needs is that it existed, when, and
how many rows it had.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app import study
from app.excel import clean_export
from app.excel.clean_export import ExportRow
from app.models import AnswerKey, Conversion

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _key_file(count: int = 4) -> bytes:
    return clean_export.to_bytes(
        [
            ExportRow(
                category="Üldine",
                description=f"Oodatud nõue {i}.",
                classification="M",
                verif_method="Test",
                verif_stage="SAT kõik",
            )
            for i in range(count)
        ]
    )


def _upload(client, name="vastuste_voti.xlsx", payload=None, follow=False):
    return client.post(
        "/k/1/vastusevoti",
        files={"upload": (name, payload or _key_file(), XLSX)},
        follow_redirects=follow,
    )


# --- recorded, not stored --------------------------------------------------------------


def test_an_uploaded_key_is_recorded_with_its_row_count_and_time(client, engine):
    assert _upload(client).status_code == 303

    with Session(engine) as session:
        key = session.query(AnswerKey).one()
        assert key.filename == "vastuste_voti.xlsx"
        assert key.rows_parsed == 4
        assert key.locked is True
        assert key.uploaded_at is not None


def test_the_key_file_itself_is_not_stored(client, engine):
    """Phase 2 adds no column for it, and the content is the author's own artefact."""
    _upload(client)

    with Session(engine) as session:
        key = session.query(AnswerKey).one()
        assert not any(
            isinstance(value, (bytes, bytearray)) for value in vars(key).values()
        )
        assert not hasattr(key, "rows")


def test_a_key_that_is_not_a_filled_template_is_refused_in_estonian(client, engine):
    response = client.post(
        "/k/1/vastusevoti", files={"upload": ("mark.txt", b"ei ole xlsx", XLSX)}
    )

    assert response.status_code == 400
    assert "Faili ei õnnestunud lugeda" in response.text
    assert "sama RKIK mallina" in response.text
    with Session(engine) as session:
        assert session.query(AnswerKey).count() == 0


# --- locked ----------------------------------------------------------------------------


def test_a_key_cannot_be_replaced_once_uploaded(client, engine):
    _upload(client, "esimene.xlsx")
    second = _upload(client, "teine.xlsx")

    assert second.status_code == 400
    assert "lukus" in second.text
    assert "esimene.xlsx" in second.text
    with Session(engine) as session:
        assert session.query(AnswerKey).count() == 1
        assert session.query(AnswerKey).one().filename == "esimene.xlsx"


def test_the_page_stops_offering_the_upload_once_a_key_exists(client):
    assert "Laadi vastuste võti (.xlsx)" in client.get("/k/1").text

    _upload(client)
    page = client.get("/k/1")
    assert "Laadi vastuste võti (.xlsx)" not in page.text
    assert "lukus" in page.text
    assert "vastuste_voti.xlsx" in page.text


# --- the timing rule -------------------------------------------------------------------


def test_a_key_uploaded_before_either_arm_is_not_flagged(client, engine):
    _upload(client)

    with Session(engine) as session:
        assert session.query(AnswerKey).one().timing_violation is False


def test_a_key_uploaded_after_an_arm_already_exists_is_flagged(client, engine):
    """It is no longer a prediction, so the study record has to say so."""
    client.post("/k/1/konverteeri")
    _upload(client)

    with Session(engine) as session:
        assert session.query(AnswerKey).one().timing_violation is True
    assert "ei ole mõlemast harust varasem" in client.get("/k/1").text


def test_an_arm_appearing_later_turns_an_early_key_late(client, engine):
    """Re-evaluated when an arm appears, not only at upload: a key cannot predate an arm
    that was produced before it."""
    with Session(engine) as session:
        conversion = session.get(Conversion, 1)
        conversion.first_llm_run_at = datetime.now(timezone.utc) - timedelta(days=3)
        session.commit()

    _upload(client)
    with Session(engine) as session:
        assert session.query(AnswerKey).one().timing_violation is True


def test_a_key_stays_early_when_a_later_arm_arrives(client, engine):
    _upload(client)
    client.post(
        "/k/1/impordi",
        files={"upload": ("kasitsi.xlsx", _key_file(2), XLSX)},
    )

    with Session(engine) as session:
        assert session.query(AnswerKey).one().timing_violation is False


def test_the_importer_re_evaluates_a_key_that_was_uploaded_too_late(client, engine):
    """Arm A arriving is exactly the moment the flag can change."""
    with Session(engine) as session:
        conversion = session.get(Conversion, 1)
        conversion.arm_a_imported_at = None
        session.commit()

    _upload(client)
    with Session(engine) as session:
        key = session.query(AnswerKey).one()
        # Backdate the arm to before the key, the way a real import order would.
        session.get(Conversion, 1).first_llm_run_at = study.utc(key.uploaded_at) - timedelta(
            days=1
        )
        session.commit()

    client.post("/k/1/impordi", files={"upload": ("kasitsi.xlsx", _key_file(1), XLSX)})
    with Session(engine) as session:
        assert session.query(AnswerKey).one().timing_violation is True


def test_naive_and_aware_timestamps_compare_without_blowing_up(seeded):
    """SQLite returns naive datetimes where PostgreSQL returns aware ones. Comparing them
    directly works in one and raises TypeError in the other."""
    session = seeded
    conversion = session.get(Conversion, 1)
    conversion.first_llm_run_at = datetime(2026, 11, 1, 12, 0)  # naive, as SQLite stores
    key = AnswerKey(
        conversion_id=conversion.id,
        filename="voti.xlsx",
        uploaded_at=datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc),
        rows_parsed=3,
    )
    session.add(key)
    session.flush()

    assert study.key_is_late(key, conversion) is False
    conversion.first_llm_run_at = datetime(2026, 9, 1, 12, 0)
    assert study.key_is_late(key, conversion) is True


# --- the research record ---------------------------------------------------------------


def test_the_key_and_its_flag_reach_the_research_export(client):
    import io

    from openpyxl import load_workbook

    client.post("/k/1/konverteeri")
    _upload(client)

    wb = load_workbook(io.BytesIO(client.get("/k/1/uuring.xlsx").content))
    overview = {
        row[0]: row[1]
        for row in wb["Ülevaade"].iter_rows(min_row=2, max_col=2, values_only=True)
        if row[0]
    }

    assert overview["vastuste_voti"] == "vastuste_voti.xlsx"
    assert overview["voti_ridu"] == "4"
    assert overview["voti_lukus"] == "jah"
    assert overview["voti_ajarikkumine"] == "jah"
    assert overview["voti_uleslaaditud"]
