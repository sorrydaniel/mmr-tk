"""Missing aspects: a keyword heuristic over the MMR and the TK beside it (SPEC s14).

The prompt forbids inventing anything the MMR does not say, so "the TK has no warranty
requirement" has two completely different causes and the panel must not confuse them:

- **red** - the MMR mentions the aspect and the TK does not. A genuine omission, counted
  in the research export with the matching segment stored.
- **grey** - neither mentions it. Not a model error at all; it is advice to the engineer
  that the MMR is incomplete and a row may be worth adding by hand.

It is labelled `heuristiline` everywhere it is shown, because that is what it is: a stem
can match a context sentence that was never meant to produce a row, and a requirement can
cover an aspect in words that contain none of the stems. It is a reading aid for the
author and a count in the research record - never an accuracy measure, and never shown to
a reviewer (SPEC s15).

Estonian is heavily inflected, so the aspects are matched as **stems**, as substrings:
`koolit` finds `koolitus`, `koolitust`, `koolitusel`. The stems are a Setting, not a
constant, because which aspects matter is procurement practice.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import settings_store
from app.models import Conversion, Requirement, Segment

# Red: the MMR says it, the TK does not.
MISSING_FROM_TK = "TK_PUUDUB"
# Grey: neither says it.
ABSENT_EVERYWHERE = "KUMBKI"
# Neither of the two outcomes the spec asks for: the aspect is covered.
COVERED = "KAETUD"

STATE_LABELS = {
    MISSING_FROM_TK: "MMR mainib, TK-s ei ole",
    ABSENT_EVERYWHERE: "kumbki ei maini",
    COVERED: "kaetud",
}

# The requirement fields a mention can live in. `category` is deliberately not one of
# them: a category called "Koolitus ja dokumentatsioon" is a heading, not a requirement,
# and counting it would report an aspect as covered when no row covers it.
TK_FIELDS = ("description", "verif_description", "comments")


@dataclass
class Aspect:
    """One aspect, its evidence on both sides, and which of the three outcomes it is."""

    name: str
    stems: list[str]
    state: str
    mmr_segments: list[str] = field(default_factory=list)
    mmr_text: str = ""
    tk_rows: list[int] = field(default_factory=list)

    @property
    def in_mmr(self) -> bool:
        return bool(self.mmr_segments)

    @property
    def in_tk(self) -> bool:
        return bool(self.tk_rows)

    @property
    def missing(self) -> bool:
        return self.state == MISSING_FROM_TK


def _matches(haystack: str, stems: Iterable[str]) -> bool:
    folded = (haystack or "").casefold()
    return any(stem and stem.casefold() in folded for stem in stems)


def stems_setting(session: Session) -> dict[str, list[str]]:
    """The editable aspect list, falling back to the seeded default if it is unusable."""
    stored = settings_store.get_json(session, settings_store.MISSING_ASPECTS)
    if not isinstance(stored, dict) or not stored:
        return dict(settings_store.DEFAULT_MISSING_ASPECTS)
    out: dict[str, list[str]] = {}
    for name, stems in stored.items():
        if isinstance(stems, str):
            stems = [stems]
        if not isinstance(stems, (list, tuple)):
            continue
        cleaned = [str(stem).strip() for stem in stems if str(stem).strip()]
        if cleaned:
            out[str(name)] = cleaned
    return out or dict(settings_store.DEFAULT_MISSING_ASPECTS)


def evaluate(
    aspects: dict[str, list[str]],
    segments: Iterable[Segment],
    requirements: Iterable[Requirement],
) -> list[Aspect]:
    """Pure: no session, no settings, no templates. The order of `aspects` is kept.

    `requirements` is the TK as it stands - soft-deleted rows excluded by the caller,
    since a row the author removed does not cover anything any more.
    """
    segments = list(segments)
    requirements = list(requirements)

    out: list[Aspect] = []
    for name, stems in aspects.items():
        hit_segments = [seg for seg in segments if _matches(seg.text, stems)]
        hit_rows = [
            requirement
            for requirement in requirements
            if any(_matches(getattr(requirement, field_name, ""), stems) for field_name in TK_FIELDS)
        ]
        if hit_rows:
            state = COVERED
        elif hit_segments:
            state = MISSING_FROM_TK
        else:
            state = ABSENT_EVERYWHERE

        out.append(
            Aspect(
                name=name,
                stems=list(stems),
                state=state,
                mmr_segments=[seg.sid for seg in hit_segments],
                # The matching segment is stored, not just counted: a red aspect is only
                # worth reading if you can see the sentence it was read from (SPEC s14).
                mmr_text="\n".join(seg.text for seg in hit_segments),
                tk_rows=[requirement.id for requirement in hit_rows],
            )
        )
    return out


def for_conversion(session: Session, conversion: Conversion) -> list[Aspect]:
    segments = list(
        session.scalars(
            select(Segment)
            .where(Segment.conversion_id == conversion.id)
            .order_by(Segment.order)
        )
    )
    requirements = list(
        session.scalars(
            select(Requirement)
            .where(Requirement.conversion_id == conversion.id, Requirement.deleted.is_(False))
            .order_by(Requirement.order)
        )
    )
    return evaluate(stems_setting(session), segments, requirements)


def missing(aspects: Iterable[Aspect]) -> list[Aspect]:
    return [aspect for aspect in aspects if aspect.state == MISSING_FROM_TK]
