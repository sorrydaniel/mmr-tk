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

import csv
import io
from dataclasses import dataclass, field, fields as dataclass_fields
from datetime import datetime

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app import aspects as aspects_module
from app import settings_store, study
from app.excel.clean_export import (
    ExportRow,
    rows_from_requirements,
    to_bytes as clean_to_bytes,
)
from app.models import (
    DIFFABLE_FIELDS,
    Conversion,
    ManualImport,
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
    # SPEC s14: a red aspect is counted here, with the segment it was read from, so the
    # heuristic leaves a record rather than only a colour on a screen.
    aspects: list = field(default_factory=list)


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


def overview(
    session: Session,
    conversion: Conversion,
    rows: list[ResearchRow],
    found_aspects: list | None = None,
) -> list[tuple[str, str]]:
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
        (
            "vahe_paevades",
            f"{conversion.order_gap_days:.3f}" if conversion.order_gap_days is not None else "",
        ),
        ("jarjekorra_rikkumine", _bool(conversion.order_violation)),
        ("jarjekorra_erandeid", str(len(study.overrides(session, conversion)))),
    ]

    key = study.answer_key(session, conversion)
    out += [
        ("vastuste_voti", key.filename if key else ""),
        ("voti_uleslaaditud", _iso(key.uploaded_at) if key else ""),
        ("voti_ridu", str(key.rows_parsed) if key else ""),
        ("voti_lukus", _bool(key.locked) if key else "ei"),
        ("voti_ajarikkumine", _bool(key.timing_violation) if key else "ei"),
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

    # Heuristic, and labelled as such wherever it is read: a stem can match a context
    # sentence, so this counts candidates for reading, never accuracy (SPEC s14).
    found_aspects = found_aspects or []
    out += [
        ("aspekte_kokku", str(len(found_aspects))),
        (
            "aspekte_mmr_mainib_tk_ei_kata",
            str(len(aspects_module.missing(found_aspects))),
        ),
        (
            "aspekte_kumbki_ei_maini",
            str(
                sum(
                    1
                    for aspect in found_aspects
                    if aspect.state == aspects_module.ABSENT_EVERYWHERE
                )
            ),
        ),
    ]
    return out


def research_doc(session: Session, conversion: Conversion) -> ResearchDoc:
    rows = research_rows(session, conversion)
    found = aspects_module.for_conversion(session, conversion)
    return ResearchDoc(
        overview=overview(session, conversion, rows, found),
        rows=rows,
        segments=research_segments(session, conversion, rows),
        aspects=found,
    )


# --- the comparison CSV ----------------------------------------------------------------

# Machine-readable names, like the run log's CSV: ASCII, no diacritics, no spaces. The
# Estonian labels live in the research workbook, which is the human-facing artefact.
CSV_PROVENANCE_LABELS = {
    "category_source": "kategooria_allikas",
    "classification_signal": "klassi_signaal",
    "requirement_type": "noude_tuup",
    "verif_source": "verif_allikas",
}

# Reserved in phase 2 and deliberately still empty here. This file is one line per
# requirement and Part 2 produces three judgements per requirement, so the per-reviewer
# export carries them under these same column names instead.
CSV_PHASE_THREE_COLUMNS = ("lipp", "lipu_markus", "hindaja_kood")


def _comparison_columns() -> tuple[str, ...]:
    columns = [
        "conversion_id",
        "mmr_id",
        "requirement_id",
        "rida",
        "loigud",
        "ebaselge",
        "ebaselguse_pohjus",
        "kustutatud",
        "lisatud_kasitsi",
        "muudetud_kasutaja_poolt",
        "muudetud_valjad",
        "muudetud_valjade_arv",
    ]
    for name in DIFFABLE_FIELDS:
        stem = FIELD_LABELS[name]
        columns += [f"{stem}_raw", f"{stem}_final"]
    columns += list(CSV_PROVENANCE_LABELS.values())
    columns += list(CSV_PHASE_THREE_COLUMNS)
    return tuple(columns)


COMPARISON_COLUMNS = _comparison_columns()


def _one_line(value: str) -> str:
    """One line per requirement, as the backlog asks.

    csv.writer would quote an embedded newline correctly, but a scoring sheet is read by
    eye as much as by script. Collapsing whitespace also matches how the diff itself
    normalises text, so the CSV cannot show a difference the changed-fields column
    denies. Prose is reproduced faithfully in the research workbook instead.
    """
    return " ".join(value.split())


def comparison_csv(conversion: Conversion, rows: list[ResearchRow]) -> str:
    """Raw beside final, one line per requirement, deleted and hand-added included.

    Returns text with a UTF-8 BOM: the author opens this in Excel, which guesses the
    wrong encoding without one, and that is worth being a property of the artefact
    rather than of the route that serves it.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(COMPARISON_COLUMNS)

    for row in rows:
        values = [
            conversion.id,
            conversion.mmr_id,
            row.requirement_id,
            row.order,
            ", ".join(row.source_segments),
            _bool(row.uncertain),
            _one_line(row.uncertain_reason),
            _bool(row.deleted),
            _bool(row.added_by_hand),
            _bool(row.edited_by_user),
            # The model's own field names, so the record joins to the schema.
            ",".join(row.changed),
            len(row.changed),
        ]
        for name in DIFFABLE_FIELDS:
            values += [_one_line(row.raw.get(name, "")), _one_line(row.final.get(name, ""))]
        values += [_one_line(row.provenance.get(name, "")) for name in CSV_PROVENANCE_LABELS]
        values += ["" for _ in CSV_PHASE_THREE_COLUMNS]
        writer.writerow(values)

    return "\ufeff" + buffer.getvalue()


# --- the three study arms --------------------------------------------------------------
#
# Arm A is the TK a human wrote in Excel; arm B is this app's. Arm B has a raw and a
# final version, because the snapshot is kept; a hand-written TK is final by
# construction, so arm A has only one.

VARIANTS = ("toores", "loplik", "kasitsi")

VARIANT_LABELS = {
    "toores": "Toores (mudeli väljund)",
    "loplik": "Lõplik (parandatud)",
    "kasitsi": "Käsitsi (arm A)",
}

VARIANT_ARM_CODE = {
    "toores": ("B", "raw"),
    "loplik": ("B", "final"),
    "kasitsi": ("A", "final"),
}

_EXPORT_FIELDS = {f.name for f in dataclass_fields(ExportRow)}


class VariantUnavailable(Exception):
    """This arm has no data yet. Carries the Estonian message the router serves."""


def _snapshot_rows(session: Session, conversion: Conversion) -> list[ExportRow]:
    """The model's own output, including rows the engineer later deleted.

    Not filtered on `deleted`, and that is the point: a deleted row was still produced by
    the model (SPEC s12 counts it as over-generation), so leaving it out would let the
    engineer silently correct the very arm being measured for accuracy. Hand-added rows
    have no snapshot, so they are absent without any filtering - which is also correct,
    since they are model misses.
    """
    snapshots = list(
        session.scalars(
            select(RequirementSnapshot)
            .where(RequirementSnapshot.conversion_id == conversion.id)
            .order_by(RequirementSnapshot.order, RequirementSnapshot.id)
        )
    )
    if not snapshots:
        raise VariantUnavailable(
            "Toorest mudeli väljundit ei ole: konversioon ei ole veel teisendatud."
        )
    # A snapshot carries every payload field and no `deleted` attribute, so the clean
    # exporter maps it unchanged.
    return rows_from_requirements(snapshots)


def _final_rows(session: Session, conversion: Conversion) -> list[ExportRow]:
    requirements = session.scalars(
        select(Requirement)
        .where(Requirement.conversion_id == conversion.id, Requirement.deleted.is_(False))
        .order_by(Requirement.order)
    )
    # Deliberately permissive: an unconverted conversion still yields the blank template,
    # exactly as the phase 1 deliverable route always did.
    return rows_from_requirements(requirements)


def latest_manual_import(session: Session, conversion: Conversion) -> ManualImport | None:
    return session.scalars(
        select(ManualImport)
        .where(ManualImport.conversion_id == conversion.id)
        .order_by(desc(ManualImport.imported_at), desc(ManualImport.id))
        .limit(1)
    ).first()


def manual_rows(session: Session, conversion: Conversion) -> list[ExportRow]:
    """Arm A, re-exported through the same template as arm B.

    The importer that lands in the second half of phase 2 only has to produce
    `ManualImport.rows` as a JSON list of dicts keyed by `ExportRow` field names. Unknown
    keys are ignored and missing keys take the dataclass defaults, so a parser that learns
    to read one more column does not need a migration or a change here.

    Normalising arm A through this exporter is what makes the blinded packet uniform:
    every file in it carries the same fonts, widths and openpyxl fingerprint precisely
    because every file is written by the same code.
    """
    record = latest_manual_import(session, conversion)
    if record is None:
        raise VariantUnavailable(
            "Käsitsi koostatud TK-d ei ole imporditud. "
            "Arm A import (.xlsx) lisandub 2. faasi teises osas."
        )
    rows = []
    for entry in record.rows or []:
        if not isinstance(entry, dict):
            continue
        rows.append(ExportRow(**{k: v for k, v in entry.items() if k in _EXPORT_FIELDS}))
    if not rows:
        raise VariantUnavailable("Imporditud käsitsi TK ei sisalda ühtegi nõuderida.")
    return rows


def variant_rows(session: Session, conversion: Conversion, variant: str) -> list[ExportRow]:
    if variant == "toores":
        return _snapshot_rows(session, conversion)
    if variant == "loplik":
        return _final_rows(session, conversion)
    if variant == "kasitsi":
        return manual_rows(session, conversion)
    raise VariantUnavailable(f"Tundmatu variant: {variant}")


def variant_reasons(session: Session, conversion: Conversion) -> dict[str, str]:
    """variant -> "" when it has rows, otherwise the Estonian reason it has none.

    The page greys an unavailable arm and shows this as its tooltip: the author should
    see *why* arm A cannot be exported, not just find the button missing.
    """
    out = {}
    for variant in VARIANTS:
        try:
            rows = variant_rows(session, conversion, variant)
            out[variant] = "" if rows else "Selles variandis ei ole ühtegi nõuderida."
        except VariantUnavailable as exc:
            out[variant] = str(exc)
    return out


def variant_availability(session: Session, conversion: Conversion) -> dict[str, bool]:
    return {
        variant: not reason
        for variant, reason in variant_reasons(session, conversion).items()
    }


def clean_variant_bytes(session: Session, conversion: Conversion, variant: str) -> bytes:
    """The single path to a clean TK, whichever arm it comes from.

    "Identical neutral format" (SPEC s16) is structural rather than a thing to remember:
    the deliverable route calls this too, so there is exactly one place that decides
    fonts, widths, fills and the group label.
    """
    rows = variant_rows(session, conversion, variant)
    fills = {cls: settings_store.class_fill(session, cls) for cls in ("M", "N", "I", "OP")}
    label = settings_store.get(session, settings_store.GROUP_ROW_LABEL).strip()
    if not label and rows:
        label = rows[0].category
    return clean_to_bytes(rows, class_fills=fills, group_label=label or None)
