"""Which arm came first, how far apart they were, and every exception recorded.

There is no "right" order here: the design is counterbalanced, so A_FIRST and B_FIRST are
both legitimate and neither is enforced. What the study needs is that the actual order is
visible. So an action that contradicts the assigned order proceeds and is written down,
and arms produced less than a week apart are flagged for whoever reads the numbers.
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app import study
from app.excel import clean_export
from app.excel.clean_export import ExportRow
from app.models import Conversion

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _tk(count: int = 2) -> bytes:
    return clean_export.to_bytes(
        [
            ExportRow(
                category="Üldine",
                description=f"Käsitsi nõue {i}.",
                classification="M",
                verif_method="Test",
                verif_stage="SAT kõik",
            )
            for i in range(count)
        ]
    )


def _import_arm_a(client, name="kasitsi.xlsx"):
    return client.post(
        "/k/1/impordi", files={"upload": (name, _tk(), XLSX)}, follow_redirects=False
    )


def _assign(client, value):
    return client.post("/k/1/jarjekord", data={"assigned_order": value}, follow_redirects=False)


def _conversion(engine) -> Conversion:
    with Session(engine) as session:
        return session.get(Conversion, 1)


# --- the assignment --------------------------------------------------------------------


def test_the_assigned_order_is_stored_per_conversion(client, engine):
    assert _assign(client, "A_FIRST").status_code == 303
    assert _conversion(engine).assigned_order == "A_FIRST"

    _assign(client, "B_FIRST")
    assert _conversion(engine).assigned_order == "B_FIRST"


def test_an_unknown_order_clears_the_assignment_rather_than_storing_junk(client, engine):
    _assign(client, "A_FIRST")
    _assign(client, "C_FIRST")

    assert _conversion(engine).assigned_order is None


def test_with_no_assignment_neither_action_conflicts(seeded):
    conversion = seeded.get(Conversion, 1)
    conversion.assigned_order = None

    assert study.order_conflict(conversion, study.LLM) == ""
    assert study.order_conflict(conversion, study.ARM_A) == ""


# --- running out of order is recorded, never blocked -----------------------------------


def test_a_model_run_before_arm_a_under_a_first_is_allowed_and_recorded(client, engine):
    _assign(client, "A_FIRST")
    response = client.post("/k/1/konverteeri")

    assert response.status_code == 200, "the run must not be blocked"
    conversion = _conversion(engine)
    assert conversion.first_llm_run_at is not None
    assert conversion.order_violation is True

    with Session(engine) as session:
        recorded = study.overrides(session, session.get(Conversion, 1))
    assert len(recorded) == 1
    assert recorded[0]["tegevus"] == "mudeli käivitus"
    assert "A_FIRST" in recorded[0]["pohjus"]


def test_importing_arm_a_before_a_run_under_b_first_is_allowed_and_recorded(client, engine):
    _assign(client, "B_FIRST")
    assert _import_arm_a(client).status_code == 303

    with Session(engine) as session:
        conversion = session.get(Conversion, 1)
        recorded = study.overrides(session, conversion)
        assert conversion.order_violation is True
    assert len(recorded) == 1
    assert recorded[0]["tegevus"] == "arm A import"
    assert "B_FIRST" in recorded[0]["pohjus"]


def test_an_action_that_follows_the_assigned_order_records_nothing(client, engine):
    _assign(client, "A_FIRST")
    _import_arm_a(client)
    client.post("/k/1/konverteeri")

    with Session(engine) as session:
        conversion = session.get(Conversion, 1)
        assert study.overrides(session, conversion) == []


def test_the_page_warns_before_an_out_of_order_run(client):
    _assign(client, "A_FIRST")
    page = client.get("/k/1")

    assert "hx-confirm" in page.text
    assert "Määratud järjekord on A_FIRST" in page.text
    assert "ei ole keelatud" in page.text


def test_the_recorded_override_is_shown_on_the_page(client):
    _assign(client, "A_FIRST")
    client.post("/k/1/konverteeri")
    page = client.get("/k/1")

    assert "Järjekord vajab tulemuste juures lugemist." in page.text
    assert "mudeli käivitus" in page.text


# --- the seven-day gap -----------------------------------------------------------------


def test_arms_less_than_a_week_apart_are_flagged(client, engine):
    client.post("/k/1/konverteeri")
    _import_arm_a(client)

    conversion = _conversion(engine)
    assert conversion.order_gap_days is not None
    assert conversion.order_gap_days < study.MIN_GAP_DAYS
    assert conversion.order_violation is True


def test_arms_more_than_a_week_apart_are_not_flagged(client, engine):
    with Session(engine) as session:
        session.get(Conversion, 1).first_llm_run_at = datetime.now(timezone.utc) - timedelta(
            days=30
        )
        session.commit()

    _import_arm_a(client)

    conversion = _conversion(engine)
    assert conversion.order_gap_days > study.MIN_GAP_DAYS
    assert conversion.order_violation is False


def test_the_gap_is_not_computed_until_both_arms_exist(client, engine):
    client.post("/k/1/konverteeri")

    conversion = _conversion(engine)
    assert conversion.order_gap_days is None
    assert conversion.order_violation is False


def test_the_gap_is_absolute_so_either_arm_may_be_first(seeded):
    conversion = seeded.get(Conversion, 1)
    conversion.arm_a_imported_at = datetime(2026, 11, 1, tzinfo=timezone.utc)
    conversion.first_llm_run_at = datetime(2026, 11, 21, tzinfo=timezone.utc)
    forwards = study.gap_days(conversion)

    conversion.arm_a_imported_at, conversion.first_llm_run_at = (
        conversion.first_llm_run_at,
        conversion.arm_a_imported_at,
    )
    assert study.gap_days(conversion) == forwards == 20.0


def test_a_recorded_override_keeps_the_flag_even_when_the_gap_is_wide(client, engine):
    """Two independent reasons to read the order, one flag. A wide gap must not clear an
    override that was already written down."""
    _assign(client, "A_FIRST")
    client.post("/k/1/konverteeri")
    with Session(engine) as session:
        session.get(Conversion, 1).first_llm_run_at = datetime.now(timezone.utc) - timedelta(
            days=30
        )
        session.commit()

    _import_arm_a(client)

    conversion = _conversion(engine)
    assert conversion.order_gap_days > study.MIN_GAP_DAYS
    assert conversion.order_violation is True


# --- the research record ---------------------------------------------------------------


def test_the_order_fields_reach_the_research_export(client):
    _assign(client, "A_FIRST")
    client.post("/k/1/konverteeri")
    _import_arm_a(client)

    wb = load_workbook(io.BytesIO(client.get("/k/1/uuring.xlsx").content))
    overview = {
        row[0]: row[1]
        for row in wb["Ülevaade"].iter_rows(min_row=2, max_col=2, values_only=True)
        if row[0]
    }

    assert overview["assigned_order"] == "A_FIRST"
    assert overview["arm_a_imporditud"]
    assert overview["esimene_mudeli_kaivitus"]
    assert overview["jarjekorra_rikkumine"] == "jah"
    assert overview["jarjekorra_erandeid"] == "1"
    assert float(str(overview["vahe_paevades"])) >= 0
