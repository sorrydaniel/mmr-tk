"""Study bookkeeping: the answer key and, next, the order the two arms were produced in.

Nothing here changes what the app produces. It records *when* each artefact appeared,
because the design's credibility rests on it: the author is tool author, reviewer and
scorer (SPEC s23), so the only defence against unconscious hindsight is a pre-written
answer key whose timestamp predates both arms, and a recorded gap between them.

Timestamps are normalised to UTC before any comparison. SQLite hands back naive datetimes
where PostgreSQL hands back aware ones, so comparing them directly works in production
and raises TypeError in the tests - or the other way round, which is worse.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app import settings_store
from app.models import ASSIGNED_ORDERS, AnswerKey, Conversion


def utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def arm_timestamps(conversion: Conversion) -> list[datetime]:
    """When each arm appeared: arm A's import and the first model run."""
    stamps = [utc(conversion.arm_a_imported_at), utc(conversion.first_llm_run_at)]
    return [stamp for stamp in stamps if stamp is not None]


def answer_key(session: Session, conversion: Conversion) -> AnswerKey | None:
    return session.scalars(
        select(AnswerKey)
        .where(AnswerKey.conversion_id == conversion.id)
        .order_by(desc(AnswerKey.uploaded_at), desc(AnswerKey.id))
        .limit(1)
    ).first()


def key_is_late(key: AnswerKey, conversion: Conversion) -> bool:
    """True when the key is not strictly earlier than every arm that already exists.

    A key uploaded after an arm was produced is no longer a prediction, so it is flagged
    rather than silently accepted. An arm that does not exist yet cannot make it late.
    """
    uploaded = utc(key.uploaded_at)
    if uploaded is None:
        return False
    return any(uploaded >= stamp for stamp in arm_timestamps(conversion))


def refresh_key_flag(session: Session, conversion: Conversion) -> None:
    """Re-evaluated whenever an arm appears, not only at upload.

    A key that was early when it was uploaded stays early; one uploaded into a study
    whose first arm already existed is late, and must still read as late afterwards.
    """
    key = answer_key(session, conversion)
    if key is None:
        return
    late = key_is_late(key, conversion)
    if key.timing_violation != late:
        key.timing_violation = late
        session.flush()


# --- the order the two arms were produced in -------------------------------------------

# SPEC s17: the second arm starting less than a week after the first is recorded, not
# blocked. The design is counterbalanced, so there is no "right" arm to go first.
MIN_GAP_DAYS = 7.0

LLM = "llm"
ARM_A = "arm_a"

ACTION_LABELS = {LLM: "mudeli käivitus", ARM_A: "arm A import"}


def _overrides_key(conversion: Conversion) -> str:
    return f"order_overrides_{conversion.id}"


def overrides(session: Session, conversion: Conversion) -> list[dict]:
    """Recorded order overrides, oldest first.

    Kept in the settings table rather than in a column on `conversion`, because phase 2
    ships as code only: the conversion table already holds real study data, and SPEC s2
    forbids migrating it. The flag itself lives in `order_violation`, which is a real
    column; this is the human-readable detail behind it.
    """
    raw = settings_store.get(session, _overrides_key(conversion))
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return value if isinstance(value, list) else []


def order_conflict(conversion: Conversion, action: str) -> str:
    """"" when this action fits the assigned order, otherwise why it does not.

    `A_FIRST` means the human writes the TK before seeing the model's; `B_FIRST` means
    the reverse. Running the second arm first does not invalidate the pair, it just has
    to be visible in the record, so this returns a warning rather than a refusal.
    """
    assigned = conversion.assigned_order
    if assigned not in ASSIGNED_ORDERS:
        return ""
    if action == LLM and assigned == "A_FIRST" and conversion.arm_a_imported_at is None:
        return (
            "Määratud järjekord on A_FIRST: käsitsi koostatud TK peaks olema imporditud "
            "enne mudeli käivitamist."
        )
    if action == ARM_A and assigned == "B_FIRST" and conversion.first_llm_run_at is None:
        return (
            "Määratud järjekord on B_FIRST: mudel peaks olema käivitatud enne käsitsi "
            "koostatud TK importimist."
        )
    return ""


def record_override(session: Session, conversion: Conversion, action: str, reason: str) -> None:
    """Write the override down and flag the conversion. Never blocks the action."""
    entry = {
        "aeg": datetime.now(timezone.utc).isoformat(),
        "tegevus": ACTION_LABELS.get(action, action),
        "pohjus": reason,
    }
    settings_store.set_json(session, _overrides_key(conversion), overrides(session, conversion) + [entry])
    conversion.order_violation = True
    session.flush()


def gap_days(conversion: Conversion) -> float | None:
    stamps = arm_timestamps(conversion)
    if len(stamps) < 2:
        return None
    return abs((stamps[0] - stamps[1]).total_seconds()) / 86400.0


def refresh(session: Session, conversion: Conversion) -> None:
    """Recompute the gap and the flag, and re-check the answer key.

    Called whenever an arm appears. `order_violation` means "something about the order of
    this conversion needs reading before trusting its numbers": either the arms were less
    than a week apart, or an override was recorded.
    """
    gap = gap_days(conversion)
    conversion.order_gap_days = gap
    too_close = gap is not None and gap < MIN_GAP_DAYS
    conversion.order_violation = bool(too_close or overrides(session, conversion))
    session.flush()
    refresh_key_flag(session, conversion)


def set_assigned_order(session: Session, conversion: Conversion, value: str) -> None:
    conversion.assigned_order = value if value in ASSIGNED_ORDERS else None
    session.flush()
    refresh(session, conversion)
