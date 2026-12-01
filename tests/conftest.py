"""Test setup.

Every test runs against SQLite in memory with the mock converter: no real database, no
API key, no network. That is a requirement, not a convenience -- the deployment database
holds study data and the API key costs money.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app import db as db_module
from app.config import reload_config
from app.models import Base


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    reload_config()
    yield
    reload_config()


@pytest.fixture(autouse=True)
def fast_mock(monkeypatch):
    """The 1.5 s mock delay exists for the UI, not for the test suite.

    Runs are also forced inline, so a test can assert on the result immediately. The
    backgrounding itself is covered separately, in test_background_runs.py.
    """
    from app import runner
    from app.converter import mock

    monkeypatch.setattr(mock, "MOCK_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(runner, "INLINE", True)
    yield


@pytest.fixture
def engine():
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(eng)
    db_module.set_engine(eng)
    yield eng
    db_module.reset_engine()
    eng.dispose()


@pytest.fixture
def session(engine):
    sess = db_module.session_scope()
    try:
        yield sess
    finally:
        sess.close()


@pytest.fixture
def seeded(session):
    from app.seed import seed_all

    seed_all(session)
    return session


def build_app():
    """Rebuild the application against the current environment.

    SessionMiddleware captures its secret key and cookie flags when it is added, which
    happens at import time, so a test that changes APP_PASSWORD or SESSION_HTTPS_ONLY
    has to re-import the module to see the effect.
    """
    import importlib

    import app.main

    return importlib.reload(app.main).app


@pytest.fixture
def client(engine):
    from fastapi.testclient import TestClient

    with TestClient(build_app()) as test_client:
        yield test_client


# --- study data builders ---------------------------------------------------------------
#
# A conversion with snapshots, a corrected row, a soft-deleted row and a hand-added one
# is what every phase 2 export test needs. Built by hand rather than by running the mock,
# so a test decides exactly which fields the diff should report.

RESEARCH_SEGMENTS = (
    ("S1", "Kohver peab olema veekindel."),
    ("S2", "Kaal kuni 12 kg."),
    ("S3", "Lisavarustus."),
)


def make_conversion(session, *, mmr_id="mmr_uuring", title="Uuringu konversioon"):
    from app.models import Conversion, Segment

    conversion = Conversion(
        title=title,
        mmr_id=mmr_id,
        mmr_text="\n".join(text for _, text in RESEARCH_SEGMENTS),
        procurement_profile="COTS",
        status="converted",
    )
    session.add(conversion)
    session.flush()
    for order, (sid, body) in enumerate(RESEARCH_SEGMENTS):
        session.add(
            Segment(
                conversion_id=conversion.id,
                sid=sid,
                text=body,
                segment_type="SENTENCE",
                order=order,
            )
        )
    session.flush()
    return conversion


def make_requirement(
    session,
    conversion,
    *,
    order,
    description="Nõue peab olema täidetud.",
    raw_description=None,
    category="Üldine",
    classification="M",
    uncertain=False,
    deleted=False,
    added_by_hand=False,
    sids=("S1",),
):
    """A requirement plus its immutable snapshot.

    `raw_description` sets the snapshot's wording, so the diff reports exactly one
    changed field. A hand-added row gets no snapshot at all, which is what makes its raw
    columns empty everywhere downstream.
    """
    from app.models import Requirement, RequirementSnapshot
    from app.pipeline import _SNAPSHOT_FIELDS

    requirement = Requirement(
        conversion_id=conversion.id,
        order=order,
        category=category,
        category_source="DEFAULT_LIST",
        description=description,
        classification=classification,
        classification_signal="peab",
        requirement_type="MEASURABLE",
        verif_with_bid="jah, sertifikaat",
        verif_method="Test",
        verif_stage="SAT kõik",
        verif_source="MAPPING",
        verif_description="",
        comments="",
        source_segments=list(sids),
        uncertain=uncertain,
        uncertain_reason="Mudel ei olnud kindel." if uncertain else None,
        edited_by_user=raw_description is not None,
        added_by_hand=added_by_hand,
        deleted=deleted,
    )
    session.add(requirement)
    session.flush()

    if not added_by_hand:
        payload = {name: getattr(requirement, name) for name in _SNAPSHOT_FIELDS}
        payload["source_segments"] = list(payload["source_segments"])
        payload["description"] = raw_description or description
        session.add(
            RequirementSnapshot(
                requirement_id=requirement.id,
                conversion_id=conversion.id,
                order=order,
                **payload,
            )
        )
        session.flush()
    return requirement
