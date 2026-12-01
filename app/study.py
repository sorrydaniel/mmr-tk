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

from datetime import datetime, timezone

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.models import AnswerKey, Conversion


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
