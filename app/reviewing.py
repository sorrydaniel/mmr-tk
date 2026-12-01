"""Hinda mode: the flag-only review the three Part 2 engineers use.

This is the assembly layer for Part 2, the mirror image of `research.py`: it knows the
database and nothing about bytes. Three guarantees shape every function here.

**Nothing a reviewer does may touch the draft.** The cells are read-only and
`Puuduv nõue` becomes a per-reviewer note, never a row (SPEC s15). Three engineers
editing one draft would overwrite each other and destroy the raw-vs-final diff that
measures review effort.

**A reviewer sees only their own work.** Every read is filtered by the reviewer code held
in the session. Three independent judgements per row give inter-rater agreement; three
contaminated ones give nothing.

**The code is anonymous.** R1 / R2 / R3, never a name - so the stored data cannot
identify who said a row was wrong.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import settings_store, study

from app.models import (
    FLAG_VALUES,
    Conversion,
    MissingNote,
    Requirement,
    RequirementFlag,
    Review,
    Segment,
)

# Uppercase, short, no spaces. Normalising rather than rejecting a lowercase "r1" keeps
# the three reviewers from accidentally creating six reviewer codes between them.
CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,19}$")

CODE_HELP = (
    "Kasuta anonüümset koodi (nt R1, R2, R3) – mitte nime. "
    "Lubatud on tähed A-Z, numbrid, sidekriips ja alakriips, kuni 20 märki."
)


class InvalidReviewerCode(ValueError):
    """Carries the Estonian message the router shows beside the code field."""


def normalise_code(raw: str) -> str:
    """"r1" and " R1 " are the same reviewer; anything else is refused loudly."""
    code = (raw or "").strip().upper()
    if not code:
        raise InvalidReviewerCode("Hindaja kood on kohustuslik.")
    if not CODE_PATTERN.match(code):
        raise InvalidReviewerCode(f"Hindaja kood ei ole lubatud kujul. {CODE_HELP}")
    return code


def visible_requirements(session: Session, conversion: Conversion) -> list[Requirement]:
    """What the reviewer scores: the draft as it stands, soft-deleted rows excluded.

    A row the author deleted is research data (model over-generation) but it is not part
    of the TK under review, so asking three engineers to judge it would measure nothing.
    """
    return list(
        session.scalars(
            select(Requirement)
            .where(Requirement.conversion_id == conversion.id, Requirement.deleted.is_(False))
            .order_by(Requirement.order, Requirement.id)
        )
    )


def segments(session: Session, conversion: Conversion) -> list[Segment]:
    return list(
        session.scalars(
            select(Segment)
            .where(Segment.conversion_id == conversion.id)
            .order_by(Segment.order)
        )
    )


# --- flags -----------------------------------------------------------------------------

# The three states of SPEC s15. "Empty" is the absence of a row rather than a stored
# value: a reviewer who said nothing about a row and a reviewer who cleared a flag are
# the same judgement, and the export has to be able to tell both from a deliberate one.
FLAG_LABELS = {
    "VALE": "vale",
    "VAJAB_MUUTMIST": "vajab muutmist",
}

# "An optional short note" (SPEC s15). Long enough for a sentence of reasoning, short
# enough that it stays a flag annotation rather than a rewrite of the row - which is
# what Paranda mode is for.
MAX_NOTE_CHARS = 500


class InvalidFlag(ValueError):
    """Carries the Estonian message the router returns."""


def normalise_flag(raw: str | None) -> str | None:
    value = (raw or "").strip().upper()
    if not value:
        return None
    if value not in FLAG_VALUES:
        raise InvalidFlag("Tundmatu lipu väärtus.")
    return value


def normalise_note(raw: str | None) -> str | None:
    note = (raw or "").strip()
    if not note:
        return None
    if len(note) > MAX_NOTE_CHARS:
        raise InvalidFlag(
            f"Märkus on liiga pikk ({len(note)} märki). Lubatud kuni {MAX_NOTE_CHARS}."
        )
    return note


def flag_for(session: Session, requirement: Requirement, code: str) -> RequirementFlag | None:
    """This reviewer's flag on this row, or None. Never anyone else's."""
    return session.scalars(
        select(RequirementFlag).where(
            RequirementFlag.requirement_id == requirement.id,
            RequirementFlag.reviewer_code == code,
        )
    ).first()


def flags_for(session: Session, conversion: Conversion, code: str) -> dict[int, RequirementFlag]:
    """requirement id -> this reviewer's flag.

    Filtered by reviewer code in the query itself, not in the template. A page that
    forgets to filter shows nothing rather than everything.
    """
    rows = session.scalars(
        select(RequirementFlag).where(
            RequirementFlag.conversion_id == conversion.id,
            RequirementFlag.reviewer_code == code,
        )
    )
    return {row.requirement_id: row for row in rows}


def set_flag(
    session: Session, requirement: Requirement, code: str, flag: str | None, note: str | None
) -> RequirementFlag | None:
    """Upsert this reviewer's flag on this row; returns None when it ends up empty.

    Keyed `(requirement, reviewer_code)` and backed by a unique constraint, so a second
    reviewer never overwrites the first: the pair is the key, not the row.
    """
    existing = flag_for(session, requirement, code)
    if flag is None and note is None:
        if existing is not None:
            session.delete(existing)
            session.flush()
        return None

    if existing is None:
        existing = RequirementFlag(
            requirement_id=requirement.id,
            conversion_id=requirement.conversion_id,
            reviewer_code=code,
            flag=flag,
            note=note,
        )
        session.add(existing)
    else:
        existing.flag = flag
        existing.note = note
    session.flush()
    return existing


def reviewer_codes(session: Session, conversion: Conversion) -> list[str]:
    """Every code that has left a mark on this conversion, for the author's own views.

    A reviewer who flagged nothing but wrote one "Puuduv nõue" still reviewed the draft,
    and a reviewer who only started the timer still spent the minutes, so all three
    tables are asked. Deliberately not reachable from anything a reviewer renders.
    """
    codes: set[str] = set()
    for column, model in (
        (RequirementFlag.reviewer_code, RequirementFlag),
        (MissingNote.reviewer_code, MissingNote),
        (Review.reviewer_code, Review),
    ):
        codes.update(
            session.scalars(select(column).where(model.conversion_id == conversion.id))
        )
    return sorted(code for code in codes if code)


# --- "Puuduv nõue" ---------------------------------------------------------------------
#
# A reviewer who finds a requirement the TK does not contain writes it down here. It
# becomes a per-reviewer `MissingNote` and never a row in the draft (SPEC s15): a row
# added in flag-only mode would change the artefact the other two engineers are judging,
# and would land in the clean TK as though the model had produced it.

# A missed requirement needs a sentence or two to describe, so this is longer than a
# flag's note - but it is still a note, not a drafted TK row.
MAX_MISSING_CHARS = 1000


class InvalidMissingNote(ValueError):
    """Carries the Estonian message the router returns."""


def normalise_missing_text(raw: str | None) -> str:
    text = " ".join((raw or "").split())
    if not text:
        raise InvalidMissingNote("Kirjuta, milline nõue puudub.")
    if len(text) > MAX_MISSING_CHARS:
        raise InvalidMissingNote(
            f"Märkus on liiga pikk ({len(text)} märki). Lubatud kuni {MAX_MISSING_CHARS}."
        )
    return text


def missing_notes(session: Session, conversion: Conversion, code: str) -> list[MissingNote]:
    """This reviewer's own notes, oldest first. Never anyone else's."""
    return list(
        session.scalars(
            select(MissingNote)
            .where(
                MissingNote.conversion_id == conversion.id,
                MissingNote.reviewer_code == code,
            )
            .order_by(MissingNote.created_at, MissingNote.id)
        )
    )


def add_missing_note(
    session: Session, conversion: Conversion, code: str, raw: str
) -> MissingNote:
    note = MissingNote(
        conversion_id=conversion.id,
        reviewer_code=code,
        text=normalise_missing_text(raw),
    )
    session.add(note)
    session.flush()
    return note


def delete_missing_note(session: Session, note_id: int, code: str) -> MissingNote | None:
    """Only the reviewer who wrote it can remove it, and only their own copy.

    Returns None when there is nothing of theirs under that id, so the router can answer
    404 without revealing that the note exists and belongs to someone else.
    """
    note = session.get(MissingNote, note_id)
    if note is None or note.reviewer_code != code:
        return None
    session.delete(note)
    session.flush()
    return note


def missing_notes_by_reviewer(
    session: Session, conversion: Conversion
) -> dict[str, list[MissingNote]]:
    """Every reviewer's notes, for the author's own views and the research export.

    Deliberately not reachable from anything a reviewer renders.
    """
    out: dict[str, list[MissingNote]] = {}
    rows = session.scalars(
        select(MissingNote)
        .where(MissingNote.conversion_id == conversion.id)
        .order_by(MissingNote.reviewer_code, MissingNote.created_at, MissingNote.id)
    )
    for note in rows:
        out.setdefault(note.reviewer_code, []).append(note)
    return out


# --- the timer -------------------------------------------------------------------------
#
# How long a reviewer spent is study data, not a convenience: review time beside flag
# counts is what says whether the hints made anyone faster (SPEC s15, and the hints-vs-no-
# hints study in the backlog). So it is measured per (conversion, reviewer_code) and
# stored to one decimal of a minute.
#
# `Review` carries one row per pair. Time arrives in segments, because a reviewer closes
# the tab and comes back: `started_at` is the current segment's start, `ended_at` is when
# the last one was stopped, and `minutes` is the accumulated total of the stopped ones.
# Re-opening the page does not restart a running segment, so a refresh costs nothing.

HINDA = "HINDA"

# A tab left open overnight would otherwise record nine hours of "review". A segment
# longer than this is treated as abandoned and closed at the cap: the number stays
# usable, and started_at / ended_at remain in the export for anyone who wants to check.
SEGMENT_CAP_MINUTES = 240.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _segment_minutes(review: Review, now: datetime) -> float:
    """Minutes of the currently open segment, capped. 0.0 when none is open."""
    if review.ended_at is not None:
        return 0.0
    started = study.utc(review.started_at)
    if started is None:
        return 0.0
    elapsed = (now - started).total_seconds() / 60.0
    return min(max(elapsed, 0.0), SEGMENT_CAP_MINUTES)


def elapsed_minutes(review: Review | None, now: datetime | None = None) -> float:
    """Everything spent so far: the stopped segments plus the running one, one decimal."""
    if review is None:
        return 0.0
    total = (review.minutes or 0.0) + _segment_minutes(review, now or _now())
    return round(total, 1)


def review_for(session: Session, conversion: Conversion, code: str) -> Review | None:
    return session.scalars(
        select(Review).where(
            Review.conversion_id == conversion.id,
            Review.reviewer_code == code,
            Review.mode == HINDA,
        )
    ).first()


def open_review(session: Session, conversion: Conversion, code: str) -> Review:
    """Start the clock on the first visit, or carry on an already running one.

    Called every time the page is opened, so it must be idempotent: a reviewer who
    refreshes twice has not started twice and must not lose the minutes already run. A
    review the reviewer *stopped* is left stopped - reloading the page to look something
    up must not quietly start billing them again. Resuming is `resume_review`, which is
    a button they press.
    """
    now = _now()
    review = review_for(session, conversion, code)
    if review is None:
        review = Review(
            conversion_id=conversion.id,
            reviewer_code=code,
            mode=HINDA,
            started_at=now,
        )
        session.add(review)
        session.flush()
        return review

    if review.ended_at is None and _segment_minutes(review, now) >= SEGMENT_CAP_MINUTES:
        # An abandoned segment is banked at the cap rather than left to grow, so a tab
        # forgotten overnight does not become nine hours of review.
        review.minutes = round((review.minutes or 0.0) + SEGMENT_CAP_MINUTES, 1)
        review.started_at = now
        session.flush()
    return review


def resume_review(session: Session, conversion: Conversion, code: str) -> Review:
    """Carry on after a stop: a new segment on top of the banked minutes."""
    review = open_review(session, conversion, code)
    if review.ended_at is not None:
        review.started_at = _now()
        review.ended_at = None
        session.flush()
    return review


def close_review(session: Session, conversion: Conversion, code: str) -> Review | None:
    """Stop the clock and bank the running segment. Idempotent."""
    review = review_for(session, conversion, code)
    if review is None:
        return None
    now = _now()
    if review.ended_at is None:
        review.minutes = round((review.minutes or 0.0) + _segment_minutes(review, now), 1)
        review.ended_at = now
        session.flush()
    return review


def reviews_by_reviewer(session: Session, conversion: Conversion) -> dict[str, Review]:
    """Every reviewer's timer, for the author's own views and the research export."""
    rows = session.scalars(
        select(Review).where(Review.conversion_id == conversion.id, Review.mode == HINDA)
    )
    return {row.reviewer_code: row for row in rows if row.reviewer_code}


# --- what Hinda shows and hides --------------------------------------------------------
#
# Two groups, and only one of them is a setting (SPEC s15).
#
# `hinda_show_hints` (default true) decides whether the reviewer gets the numbered MMR,
# the per-row source-segment links and the `uncertain` highlight with its reason. Those
# are part of what Part 2 tests, and turning them off is the second condition of the
# hints-vs-no-hints study in the backlog.
#
# The rest is hidden unconditionally and no setting can reveal it: `category_source`,
# `classification_signal`, the missing-aspects panel, run metadata, and anything about
# another reviewer. A reviewer told which word triggered the classification, or which
# rows the heuristic already suspects, is no longer judging the draft on its merits -
# they are checking the app's homework.

TRUE_VALUES = ("true", "1", "on", "jah")


def show_hints(session: Session) -> bool:
    return (
        settings_store.get(session, settings_store.HINDA_SHOW_HINTS).strip().lower()
        in TRUE_VALUES
    )


# --- the per-reviewer research export --------------------------------------------------
#
# One line per (requirement, reviewer), which is the shape inter-rater agreement is
# computed from: a reviewer who said nothing about a row is a cell in that matrix, not a
# missing row, so unflagged pairs are written too.
#
# The missing notes ride in the same file as lines of their own rather than in a second
# download, because they are the same reviewer's judgement about the same draft and an
# analysis that has to join two files will eventually join them wrong. `rida_tuup`
# separates them, and the three column names phase 2 reserved in the comparison CSV
# (`lipp`, `lipu_markus`, `hindaja_kood`) are reused here, where one line can finally
# carry one reviewer's verdict.

ROW_REQUIREMENT = "noue"
ROW_MISSING = "puuduv_noue"

# The "flag" of a Puuduv nõue line: the reviewer's verdict is that a requirement is
# absent, so the row it refers to has no id and its text is the note.
MISSING_FLAG = "PUUDUV_NOUE"

REVIEW_CSV_COLUMNS = (
    "rida_tuup",
    "conversion_id",
    "mmr_id",
    "hindaja_kood",
    "requirement_id",
    "rida",
    "kategooria",
    "kirjeldus",
    "klass",
    "ebaselge",
    "kustutatud",
    "lisatud_kasitsi",
    "lipp",
    "lipu_markus",
    "lipu_aeg",
    "hindaja_minutid",
    "hindaja_alustatud",
    "hindaja_lopetatud",
    "hindaja_lippe",
    "hindaja_puuduvaid",
)


@dataclass
class ReviewerRecord:
    """One reviewer's whole contribution to one conversion."""

    code: str
    review: Review | None = None
    flags: dict[int, RequirementFlag] = field(default_factory=dict)
    notes: list[MissingNote] = field(default_factory=list)

    @property
    def flag_count(self) -> int:
        """Deliberate judgements only: a row carrying nothing but a note is not a flag."""
        return sum(1 for entry in self.flags.values() if entry.flag)

    @property
    def minutes(self) -> float:
        return elapsed_minutes(self.review)

    @property
    def running(self) -> bool:
        return self.review is not None and self.review.ended_at is None


def reviewer_records(session: Session, conversion: Conversion) -> list[ReviewerRecord]:
    """Every reviewer of this conversion, in code order. The author's view, not a
    reviewer's: nothing that renders for a reviewer may call this."""
    reviews = reviews_by_reviewer(session, conversion)
    notes = missing_notes_by_reviewer(session, conversion)
    return [
        ReviewerRecord(
            code=code,
            review=reviews.get(code),
            flags=flags_for(session, conversion, code),
            notes=notes.get(code, []),
        )
        for code in reviewer_codes(session, conversion)
    ]


def _one_line(value: str) -> str:
    """Same normalisation as the comparison CSV: a scoring file is read by eye as much as
    by script, and prose is reproduced faithfully in the research workbook instead."""
    return " ".join((value or "").split())


def _iso(value: datetime | None) -> str:
    return study.utc(value).isoformat() if value else ""


def _bool(value) -> str:
    return "jah" if value else "ei"


def _export_requirements(
    session: Session, conversion: Conversion, records: list[ReviewerRecord]
) -> list[Requirement]:
    """The rows the matrix is built over: the draft as reviewed, plus any row a reviewer
    flagged that has since been soft-deleted.

    Dropping a flagged-then-deleted row would throw away a judgement that was actually
    made - and it is the most interesting kind, since the author agreed with it.
    """
    rows = {
        requirement.id: requirement
        for requirement in visible_requirements(session, conversion)
    }
    flagged = {flag_id for record in records for flag_id in record.flags}
    for requirement_id in sorted(flagged - rows.keys()):
        requirement = session.get(Requirement, requirement_id)
        if requirement is not None:
            rows[requirement_id] = requirement
    return sorted(rows.values(), key=lambda row: (row.order, row.id))


def review_rows(session: Session, conversion: Conversion) -> list[dict]:
    """One dict per CSV line, in reviewer order then row order."""
    records = reviewer_records(session, conversion)
    requirements = _export_requirements(session, conversion, records)

    out: list[dict] = []
    for record in records:
        shared = {
            "conversion_id": conversion.id,
            "mmr_id": conversion.mmr_id,
            "hindaja_kood": record.code,
            "hindaja_minutid": f"{record.minutes:.1f}",
            "hindaja_alustatud": _iso(record.review.started_at) if record.review else "",
            "hindaja_lopetatud": _iso(record.review.ended_at) if record.review else "",
            "hindaja_lippe": record.flag_count,
            "hindaja_puuduvaid": len(record.notes),
        }

        for requirement in requirements:
            entry = record.flags.get(requirement.id)
            out.append(
                {
                    **shared,
                    "rida_tuup": ROW_REQUIREMENT,
                    "requirement_id": requirement.id,
                    "rida": requirement.order,
                    "kategooria": _one_line(requirement.category),
                    "kirjeldus": _one_line(requirement.description),
                    "klass": requirement.classification,
                    "ebaselge": _bool(requirement.uncertain),
                    "kustutatud": _bool(requirement.deleted),
                    "lisatud_kasitsi": _bool(requirement.added_by_hand),
                    "lipp": (entry.flag if entry and entry.flag else ""),
                    "lipu_markus": _one_line(entry.note if entry and entry.note else ""),
                    "lipu_aeg": _iso(entry.updated_at) if entry else "",
                }
            )

        for note in record.notes:
            out.append(
                {
                    **shared,
                    "rida_tuup": ROW_MISSING,
                    "requirement_id": "",
                    "rida": "",
                    "kategooria": "",
                    "kirjeldus": "",
                    "klass": "",
                    "ebaselge": "",
                    "kustutatud": "",
                    "lisatud_kasitsi": "",
                    "lipp": MISSING_FLAG,
                    "lipu_markus": _one_line(note.text),
                    "lipu_aeg": _iso(note.created_at),
                }
            )
    return out


def review_csv(rows: list[dict]) -> str:
    """Semicolon-separated with a UTF-8 BOM, like every other CSV the study produces:
    the author opens these in Excel, which guesses the wrong encoding without one."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(REVIEW_CSV_COLUMNS)
    for row in rows:
        writer.writerow([row.get(column, "") for column in REVIEW_CSV_COLUMNS])
    return "\ufeff" + buffer.getvalue()
