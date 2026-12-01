"""Assembling the research record: the raw model output beside the corrected row.

The study measures two different things and must never confuse them. **Accuracy** is the
immutable `RequirementSnapshot` -- what the model actually produced. **Review effort** is
the difference between that snapshot and the row the engineer ended up with (SPEC s12).

Both Phase 2 exporters read this one assembly, so the research workbook and the comparison
CSV cannot disagree about what changed.

Soft-deleted rows are kept here on purpose: SPEC s12 counts them as model
over-generation, so dropping them would quietly improve the arm under measurement.
Hand-added rows are kept for the mirror-image reason -- they are model misses -- and they
have no snapshot, so every raw value of theirs is blank.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.models import (
    DIFFABLE_FIELDS,
    Conversion,
    Requirement,
    RequirementSnapshot,
    Run,
    Segment,
)
from app.pipeline import changed_fields

# Row states, in the Estonian the research copy prints.
KEPT = "alles"
DELETED = "kustutatud"
ADDED = "lisatud käsitsi"

# DIFFABLE_FIELDS -> column stem. One source of truth for the raw/final pair naming in
# both exporters: the workbook suffixes these with `_raw` / `_lõplik`, the CSV with
# `_raw` / `_final`. The stems are deliberately ASCII so a CSV header stays typable.
FIELD_LABELS: dict[str, str] = {
    "category": "kategooria",
    "description": "kirjeldus",
    "classification": "klass",
    "verif_with_bid": "verif_pakkumusega",
    "verif_method": "meetod",
    "verif_stage": "etapp",
    "verif_description": "verif_kirjeldus",
    "comments": "kommentaarid",
}

PROVENANCE_FIELDS = (
    "category_source",
    "classification_signal",
    "requirement_type",
    "verif_source",
    "verif_quote",
)


@dataclass
class ResearchRow:
    """One requirement, raw beside final, with the diff already computed."""

    requirement_id: int
    order: int
    state: str
    deleted: bool = False
    added_by_hand: bool = False
    edited_by_user: bool = False
    uncertain: bool = False
    uncertain_reason: str = ""
    source_segments: list[str] = field(default_factory=list)
    source_text: str = ""
    changed: list[str] = field(default_factory=list)
    raw: dict[str, str] = field(default_factory=dict)
    final: dict[str, str] = field(default_factory=dict)
    provenance: dict[str, str] = field(default_factory=dict)


@dataclass
class ResearchSegment:
    """A numbered MMR segment and the requirements that cite it.

    A segment nothing cites is a candidate model miss, which is why `used_by` is carried
    rather than just a boolean.
    """

    sid: str
    segment_type: str
    list_level: int | None
    order: int
    text: str
    used_by: list[int] = field(default_factory=list)


@dataclass
class ResearchDoc:
    overview: list[tuple[str, str]]
    rows: list[ResearchRow]
    segments: list[ResearchSegment]


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return str(value)


def _bool(value) -> str:
    return "jah" if value else "ei"


def _iso(value: datetime | None) -> str:
    return value.isoformat() if value else ""


def _segments(session: Session, conversion_id: int) -> list[Segment]:
    return list(
        session.scalars(
            select(Segment).where(Segment.conversion_id == conversion_id).order_by(Segment.order)
        )
    )


def research_rows(session: Session, conversion: Conversion) -> list[ResearchRow]:
    """Every requirement of this conversion, deleted ones included, in display order."""
    texts = {seg.sid: seg.text for seg in _segments(session, conversion.id)}
    requirements = list(
        session.scalars(
            select(Requirement)
            .where(Requirement.conversion_id == conversion.id)
            .order_by(Requirement.order, Requirement.id)
        )
    )

    out: list[ResearchRow] = []
    for requirement in requirements:
        snapshot = requirement.snapshot
        # uncertain and the cited segments are the model's own claims, so they are read
        # from the snapshot; a hand-added row has none and falls back to the live row.
        source = snapshot or requirement
        sids = [str(sid) for sid in (source.source_segments or [])]

        if requirement.deleted:
            state = DELETED
        elif requirement.added_by_hand:
            state = ADDED
        else:
            state = KEPT

        out.append(
            ResearchRow(
                requirement_id=requirement.id,
                order=requirement.order,
                state=state,
                deleted=bool(requirement.deleted),
                added_by_hand=bool(requirement.added_by_hand),
                edited_by_user=bool(requirement.edited_by_user),
                uncertain=bool(source.uncertain),
                uncertain_reason=_text(source.uncertain_reason),
                source_segments=sids,
                source_text="\n".join(texts[sid] for sid in sids if sid in texts),
                changed=changed_fields(requirement),
                raw=(
                    {name: _text(getattr(snapshot, name)) for name in DIFFABLE_FIELDS}
                    if snapshot is not None
                    else {}
                ),
                final={name: _text(getattr(requirement, name)) for name in DIFFABLE_FIELDS},
                provenance={name: _text(getattr(requirement, name)) for name in PROVENANCE_FIELDS},
            )
        )
    return out


def research_segments(
    session: Session, conversion: Conversion, rows: list[ResearchRow]
) -> list[ResearchSegment]:
    citations: dict[str, list[int]] = {}
    for row in rows:
        for sid in row.source_segments:
            citations.setdefault(sid, []).append(row.requirement_id)

    return [
        ResearchSegment(
            sid=seg.sid,
            segment_type=seg.segment_type,
            list_level=seg.list_level,
            order=seg.order,
            text=seg.text,
            used_by=citations.get(seg.sid, []),
        )
        for seg in _segments(session, conversion.id)
    ]


def _latest_done_run(session: Session, conversion_id: int) -> Run | None:
    return session.scalars(
        select(Run)
        .where(Run.conversion_id == conversion_id, Run.status == "done")
        .order_by(desc(Run.created_at), desc(Run.id))
        .limit(1)
    ).first()


def overview(session: Session, conversion: Conversion, rows: list[ResearchRow]) -> list[tuple[str, str]]:
    """Label/value pairs for the workbook's first sheet.

    The study-order fields of SPEC s17 are listed while still empty: an analysis script
    written against this file today must not break when the second half of Phase 2 starts
    filling them.
    """
    run = _latest_done_run(session, conversion.id)
    snapshots = (
        session.scalar(
            select(func.count())
            .select_from(RequirementSnapshot)
            .where(RequirementSnapshot.conversion_id == conversion.id)
        )
        or 0
    )

    changed_rows = [row for row in rows if row.changed]
    out: list[tuple[str, str]] = [
        ("conversion_id", str(conversion.id)),
        ("mmr_id", conversion.mmr_id),
        ("pealkiri", conversion.title),
        ("hankeprofiil", conversion.procurement_profile),
        ("staatus", conversion.status),
        ("loodud", _iso(conversion.created_at)),
        ("assigned_order", _text(conversion.assigned_order)),
        ("arm_a_imporditud", _iso(conversion.arm_a_imported_at)),
        ("esimene_mudeli_kaivitus", _iso(conversion.first_llm_run_at)),
        ("vahe_paevades", _text(conversion.order_gap_days)),
        ("jarjekorra_rikkumine", _bool(conversion.order_violation)),
    ]

    if run is not None:
        out += [
            ("run_id", str(run.id)),
            ("mudel", run.model),
            ("sisend_tokenid", str(run.input_tokens)),
            ("valjund_tokenid", str(run.output_tokens)),
            ("mudeli_aeg_s", f"{run.processing_seconds:.3f}"),
            ("jarjekorra_aeg_s", f"{run.queue_seconds:.3f}"),
            ("kordus_kasutatud", _bool(run.retry_used)),
            ("mock", _bool(run.mock)),
        ]

    out += [
        ("ridu_tooreses", str(snapshots)),
        ("ridu_loplikus", str(sum(1 for row in rows if not row.deleted))),
        ("kustutatud_ridu", str(sum(1 for row in rows if row.deleted))),
        ("kasitsi_lisatud_ridu", str(sum(1 for row in rows if row.added_by_hand))),
        ("ebaselgeid_ridu", str(sum(1 for row in rows if row.uncertain))),
        ("muudetud_ridu", str(len(changed_rows))),
        ("muudetud_valju", str(sum(len(row.changed) for row in changed_rows))),
    ]
    return out


def research_doc(session: Session, conversion: Conversion) -> ResearchDoc:
    rows = research_rows(session, conversion)
    return ResearchDoc(
        overview=overview(session, conversion, rows),
        rows=rows,
        segments=research_segments(session, conversion, rows),
    )
