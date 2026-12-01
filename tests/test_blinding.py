"""Blind codes, blinded filenames and the key that resolves them.

The threat model is the author's own recognition while scoring, not an adversary: the
same person wrote the tool, the answer key and both arms (SPEC s23). So the guarantees
are that a file's name never says which arm produced it, that a code is stable once
issued - a renamed file would invalidate a half-filled scoring sheet - and that nothing
inside the file leaks the code or the conversion it came from.
"""

from __future__ import annotations

import csv
import io
import random
import zipfile

from app import blinding, research
from app.blinding import ALPHABET, CODE_LENGTH, KEY_COLUMNS, KeyEntry, blinded_filename, code_for
from app.models import BlindCode
from tests.conftest import make_conversion, make_requirement


class _ScriptedRng:
    """Hands out the characters of each scripted code in turn, so a collision is a test
    case rather than a one-in-887-million event."""

    def __init__(self, *codes: str):
        self.chars = list("".join(codes))

    def choice(self, alphabet):
        return self.chars.pop(0)


def _converted(session, *, mmr_id="mmr_uuring"):
    conversion = make_conversion(session, mmr_id=mmr_id)
    make_requirement(session, conversion, order=1)
    return conversion


# --- the codes -------------------------------------------------------------------------


def test_a_code_is_six_characters_from_an_unambiguous_alphabet(seeded):
    code = code_for(seeded, 1, "B", "raw", rng=random.Random(7))

    assert len(code) == CODE_LENGTH
    assert set(code) <= set(ALPHABET)
    # A code is read off a filename and typed back in, so these must not be in play.
    assert not set("01IOL") & set(ALPHABET)
    assert code == code.upper()


def test_the_same_conversion_arm_and_variant_always_get_the_same_code(seeded):
    """Re-downloading a file must not rename it under a scoring sheet already in use."""
    session = seeded
    first = code_for(session, 1, "B", "final", rng=random.Random(1))
    second = code_for(session, 1, "B", "final", rng=random.Random(99))

    assert first == second
    assert session.query(BlindCode).count() == 1


def test_the_two_variants_of_one_arm_get_different_codes(seeded):
    session = seeded
    raw = code_for(session, 1, "B", "raw", rng=random.Random(1))
    final = code_for(session, 1, "B", "final", rng=random.Random(2))

    assert raw != final


def test_a_colliding_draw_is_retried_until_the_code_is_unique(seeded):
    session = seeded
    rng = _ScriptedRng("AAAAAA", "AAAAAA", "BBBBBB")

    assert code_for(session, 1, "B", "raw", rng=rng) == "AAAAAA"
    # The second conversion draws the same code first and must not take it.
    assert code_for(session, 2, "B", "raw", rng=rng) == "BBBBBB"


def test_a_collision_retry_leaves_the_surrounding_transaction_usable(seeded):
    """The retry runs in a savepoint. Without one, the failed flush would abort the whole
    transaction on PostgreSQL and poison every other write in the request."""
    session = seeded
    rng = _ScriptedRng("AAAAAA", "AAAAAA", "BBBBBB")
    code_for(session, 1, "B", "raw", rng=rng)
    code_for(session, 2, "B", "raw", rng=rng)

    session.add(BlindCode(code="ZZZZZZ", conversion_id=1, arm="A", variant="final"))
    session.flush()
    assert session.query(BlindCode).count() == 3


# --- the filenames ---------------------------------------------------------------------


def test_the_blinded_filename_folds_estonian_characters_in_the_mmr_id(seeded):
    """An unfolded character in a Content-Disposition header is the bug this exists for."""
    assert blinded_filename("mmr_näidis_01", "K7PQ3M") == "TK_mmr_naidis_01_K7PQ3M.xlsx"
    # The accent is dropped, the base letter kept; the slash and space become "_".
    assert blinded_filename("mmr/01 õ", "K7PQ3M") == "TK_mmr_01_o_K7PQ3M.xlsx"


def test_the_blinded_filename_says_nothing_about_the_arm_or_the_variant(seeded):
    session = seeded
    conversion = _converted(session)
    names = []
    for variant in ("toores", "loplik"):
        arm, kind = research.VARIANT_ARM_CODE[variant]
        names.append(blinded_filename(conversion.mmr_id, code_for(session, conversion.id, arm, kind)))

    joined = " ".join(names).lower()
    for leak in ("toores", "loplik", "raw", "final", "arm"):
        assert leak not in joined
    # The MMR id stays, because the study is paired: the scorer must see that two files
    # describe the same document.
    assert all("mmr_uuring" in name for name in names)


def test_the_blinded_file_mentions_neither_its_code_nor_the_conversion_it_came_from(seeded):
    session = seeded
    conversion = _converted(session)
    code = code_for(session, conversion.id, "B", "raw", rng=random.Random(3))
    payload = research.clean_variant_bytes(session, conversion, "toores")

    archive = zipfile.ZipFile(io.BytesIO(payload))
    for name in archive.namelist():
        body = archive.read(name)
        assert code.encode() not in body, name
        assert b"mmr_uuring" not in body, name
        assert "Uuringu konversioon".encode("utf-8") not in body, name


# --- the key ---------------------------------------------------------------------------


def test_the_key_csv_resolves_a_code_to_its_arm_and_variant(seeded):
    entries = [
        KeyEntry(
            code="AAAAAA",
            filename="TK_mmr_uuring_AAAAAA.xlsx",
            conversion_id=1,
            mmr_id="mmr_uuring",
            title="Uuringu konversioon",
            arm="B",
            variant="raw",
        )
    ]

    text = blinding.key_csv(entries, seed="42")
    assert text.startswith("﻿")
    rows = list(csv.DictReader(io.StringIO(text[1:]), delimiter=";"))

    assert list(rows[0]) == list(KEY_COLUMNS)
    assert rows[0]["kood"] == "AAAAAA"
    assert rows[0]["arm"] == "B"
    assert rows[0]["variant"] == "raw"
    assert rows[0]["failinimi"] == "TK_mmr_uuring_AAAAAA.xlsx"
    # The seed travels with the key, so a packet can be rebuilt identically.
    assert rows[0]["pakett_seeme"] == "42"


# --- over HTTP -------------------------------------------------------------------------


def test_a_variant_download_is_named_with_its_blind_code(client, engine):
    from sqlalchemy.orm import Session

    client.post("/k/1/konverteeri")
    disposition = client.get("/k/1/tk/toores.xlsx").headers["content-disposition"]

    with Session(engine) as session:
        code = session.query(BlindCode).one().code
    assert f"TK_mmr_naidis_01_{code}.xlsx" in disposition
    assert "toores" not in disposition


def test_downloading_a_variant_twice_does_not_rename_it(client, engine):
    from sqlalchemy.orm import Session

    client.post("/k/1/konverteeri")
    first = client.get("/k/1/tk/toores.xlsx").headers["content-disposition"]
    second = client.get("/k/1/tk/toores.xlsx").headers["content-disposition"]

    assert first == second
    with Session(engine) as session:
        assert session.query(BlindCode).count() == 1


def test_the_page_never_prints_a_blind_code(client, engine):
    """Printing it next to the button would let the author rebuild the key by reading
    the screen, which is the one thing the key file exists to gate."""
    from sqlalchemy.orm import Session

    client.post("/k/1/konverteeri")
    client.get("/k/1/tk/toores.xlsx")
    with Session(engine) as session:
        code = session.query(BlindCode).one().code

    assert code not in client.get("/k/1").text
