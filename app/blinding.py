"""Blind codes, blinded filenames and the key that resolves them.

The blinding protects against the author's own recognition while scoring, not against an
adversary: this person wrote the tool, the answer key and both arms (SPEC s23). So the
file name must not say which arm produced it, while the content still identifies the MMR -
the paired design needs the scorer to know two files describe the same document.

A code is allocated **once per (conversion, arm, variant) and reused**. Minting a fresh
one per download would give one TK two identities, and would invalidate a half-filled
scoring sheet the moment the author re-downloaded a file.

Phase 2 ships as code only, so there is no unique constraint on
(conversion_id, arm, variant). A raced double allocation would leave two codes for one
triple; the lowest id is treated as canonical, so the consequence is one unused row rather
than an ambiguous key. With one user this is a non-event.
"""

from __future__ import annotations

import csv
import io
import random
import unicodedata
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import BlindCode

# No 0/O/1/I/L: the code is read off a filename and typed into a scoring sheet.
# Uppercase only, because a Windows folder is case-insensitive and two codes differing
# only in case would collide in the directory the author scores from.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 6
MAX_ATTEMPTS = 20


def ascii_filename(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in folded) or "tk"


def blinded_filename(mmr_id: str, code: str) -> str:
    """`TK_<mmr_id>_<code>.xlsx`, per SPEC s16.

    The MMR id stays in the name on purpose: the study is paired, so the scorer must be
    able to tell that two files describe the same document. The code is what hides which
    arm wrote it and whether it is the raw or the corrected version.
    """
    return f"TK_{ascii_filename(mmr_id)}_{code}.xlsx"


def draw_code(rng: random.Random) -> str:
    return "".join(rng.choice(ALPHABET) for _ in range(CODE_LENGTH))


def existing_code(session: Session, conversion_id: int, arm: str, variant: str) -> str | None:
    row = session.scalars(
        select(BlindCode)
        .where(
            BlindCode.conversion_id == conversion_id,
            BlindCode.arm == arm,
            BlindCode.variant == variant,
        )
        .order_by(BlindCode.id)
        .limit(1)
    ).first()
    return row.code if row is not None else None


def code_for(
    session: Session,
    conversion_id: int,
    arm: str,
    variant: str,
    *,
    rng: random.Random | None = None,
) -> str:
    """Get or create the blind code for one (conversion, arm, variant)."""
    found = existing_code(session, conversion_id, arm, variant)
    if found is not None:
        return found

    rng = rng or random.Random()
    for _ in range(MAX_ATTEMPTS):
        code = draw_code(rng)
        try:
            # A savepoint, not decoration: on PostgreSQL a failed flush aborts the whole
            # transaction, and get_db commits on clean return, so one collision would
            # otherwise poison every other write in the request. The unique index is the
            # authority here - a SELECT-then-INSERT check is a race.
            with session.begin_nested():
                session.add(
                    BlindCode(
                        code=code, conversion_id=conversion_id, arm=arm, variant=variant
                    )
                )
                session.flush()
            return code
        except IntegrityError:
            continue
    raise RuntimeError("Pimekoodi ei õnnestunud luua: liiga palju kokkulangevusi.")


KEY_COLUMNS = (
    "kood",
    "failinimi",
    "conversion_id",
    "mmr_id",
    "pealkiri",
    "arm",
    "variant",
    "koodi_loodud",
    "pakett_seeme",
)


@dataclass
class KeyEntry:
    code: str
    filename: str
    conversion_id: int
    mmr_id: str
    title: str
    arm: str
    variant: str
    created_at: datetime | None = None


def key_csv(entries: list[KeyEntry], *, seed: str = "") -> str:
    """The only thing that resolves a blinded filename back to an arm.

    Downloaded separately from the packet on purpose: one archive holding both would
    destroy the blinding the moment it was opened. The seed travels with it so a packet
    can be rebuilt identically.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(KEY_COLUMNS)
    for entry in entries:
        writer.writerow(
            [
                entry.code,
                entry.filename,
                entry.conversion_id,
                entry.mmr_id,
                entry.title,
                entry.arm,
                entry.variant,
                entry.created_at.isoformat() if entry.created_at else "",
                seed,
            ]
        )
    return "\ufeff" + buffer.getvalue()


def code_created_at(session: Session, code: str) -> datetime | None:
    row = session.scalars(select(BlindCode).where(BlindCode.code == code)).first()
    return row.created_at if row is not None else None
