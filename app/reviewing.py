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

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Conversion, Requirement, Segment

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
