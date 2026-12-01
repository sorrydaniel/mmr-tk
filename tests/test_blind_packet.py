"""The blind-review packet and the key that resolves it.

Two properties carry the study. The packet must be reproducible - same selection, same
seed, same bytes - so a corrupted download can be rebuilt rather than re-blinded under a
scoring sheet already in use. And the key must never travel with it: one archive holding
both would undo the blinding the moment it was opened.
"""

from __future__ import annotations

import csv
import io
import random
import zipfile

from sqlalchemy.orm import Session

from app.blinding import KEY_COLUMNS
from app.excel.packet import PACKET_TIMESTAMP, PacketFile, build_packet
from app.models import BlindCode, ManualImport
from tests.conftest import make_conversion, make_requirement


def _files(count: int = 4) -> list[PacketFile]:
    return [PacketFile(filename=f"TK_mmr_{i}_AAAAA{i}.xlsx", payload=f"fail {i}".encode()) for i in range(count)]


def _names(payload: bytes) -> list[str]:
    return zipfile.ZipFile(io.BytesIO(payload)).namelist()


def _key_rows(text: str) -> list[dict[str, str]]:
    assert text.startswith("﻿")
    return list(csv.DictReader(io.StringIO(text[1:]), delimiter=";"))


def _converted(session, *, mmr_id="mmr_uuring", title="Uuringu konversioon"):
    conversion = make_conversion(session, mmr_id=mmr_id, title=title)
    make_requirement(session, conversion, order=1)
    return conversion


# --- the archive itself ----------------------------------------------------------------


def test_the_order_of_files_depends_only_on_the_seed():
    one = _names(build_packet(_files(), rng=random.Random("seed-a")))
    again = _names(build_packet(_files(), rng=random.Random("seed-a")))
    other = _names(build_packet(_files(), rng=random.Random("seed-b")))

    assert one == again
    assert sorted(one) == sorted(other)
    assert one != other, "two seeds produced the same order; the shuffle is not seeded"


def test_the_same_files_and_seed_produce_a_byte_identical_packet():
    first = build_packet(_files(), rng=random.Random("42"))
    second = build_packet(_files(), rng=random.Random("42"))

    assert first == second


def test_every_member_carries_the_pinned_timestamp():
    """A build date in a zip entry says when a file was produced, which is noise in a
    blinded packet."""
    archive = zipfile.ZipFile(io.BytesIO(build_packet(_files(), rng=random.Random(1))))

    for info in archive.infolist():
        assert info.date_time == PACKET_TIMESTAMP


# --- over HTTP -------------------------------------------------------------------------


def test_the_page_disables_a_variant_that_has_no_data(client):
    page = client.get("/pakett")

    assert page.status_code == 200
    assert "Pimehindamise pakett" in page.text
    assert 'value="1:toores"' not in page.text  # nothing converted yet
    assert "cursor-not-allowed" in page.text
    assert "Arm A import (.xlsx) lisandub 2. faasi teises osas." in page.text


def test_the_page_offers_the_arms_that_do_have_data(client):
    client.post("/k/1/konverteeri")
    page = client.get("/pakett")

    assert 'value="1:toores"' in page.text
    assert 'value="1:loplik"' in page.text
    assert 'value="1:kasitsi"' not in page.text


def test_the_packet_holds_one_file_per_selected_conversion_and_variant(client):
    client.post("/k/1/konverteeri")
    response = client.post(
        "/pakett/zip", data={"valik": ["1:toores", "1:loplik"], "seeme": "7"}
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    assert "pimehindamine_" in response.headers["content-disposition"]
    names = _names(response.content)
    assert len(names) == 2
    assert all(name.startswith("TK_mmr_naidis_01_") for name in names)


def test_a_selected_variant_with_no_data_is_skipped_rather_than_failing_the_packet(client):
    client.post("/k/1/konverteeri")
    response = client.post(
        "/pakett/zip", data={"valik": ["1:toores", "1:kasitsi"], "seeme": "7"}
    )

    assert response.status_code == 200
    assert len(_names(response.content)) == 1


def test_an_empty_selection_is_refused_in_estonian(client):
    response = client.post("/pakett/zip", data={"seeme": "7"})

    assert response.status_code == 400
    assert "Vali vähemalt üks fail." in response.text


def test_the_packet_contains_no_key_csv(client):
    """The key is a separate download. In the same archive it would undo the blinding the
    moment the zip was opened."""
    client.post("/k/1/konverteeri")
    response = client.post("/pakett/zip", data={"valik": ["1:toores", "1:loplik"]})

    for name in _names(response.content):
        assert name.endswith(".xlsx")
        assert "voti" not in name.lower()
        assert "key" not in name.lower()


def test_the_key_resolves_every_filename_in_the_packet(client):
    client.post("/k/1/konverteeri")
    selection = {"valik": ["1:toores", "1:loplik"], "seeme": "7"}

    packet = client.post("/pakett/zip", data=selection)
    key = client.post("/pakett/voti.csv", data=selection)

    assert key.headers["content-type"].startswith("text/csv")
    assert "VOTI_pimehindamine_" in key.headers["content-disposition"]
    rows = _key_rows(key.text)
    assert list(rows[0]) == list(KEY_COLUMNS)
    assert {row["failinimi"] for row in rows} == set(_names(packet.content))
    assert {(row["arm"], row["variant"]) for row in rows} == {("B", "raw"), ("B", "final")}
    assert all(row["pakett_seeme"] == "7" for row in rows)


def test_a_blank_seed_is_chosen_and_recorded_so_the_packet_stays_reproducible(client):
    client.post("/k/1/konverteeri")
    key = client.post("/pakett/voti.csv", data={"valik": ["1:toores"]})

    seed = _key_rows(key.text)[0]["pakett_seeme"]
    assert seed and seed.isdigit()


def test_rebuilding_a_packet_reuses_the_codes_it_issued_before(client, engine):
    """A rebuilt file must still resolve against a key the author is already scoring
    from, so codes are never re-drawn."""
    client.post("/k/1/konverteeri")
    selection = {"valik": ["1:toores", "1:loplik"], "seeme": "7"}

    first = client.post("/pakett/zip", data=selection)
    second = client.post("/pakett/zip", data=selection)

    assert _names(first.content) == _names(second.content)
    assert first.content == second.content
    with Session(engine) as session:
        assert session.query(BlindCode).count() == 2


def test_the_manual_arm_joins_the_packet_once_it_is_imported(client, engine):
    """Arm A is re-exported through the same template, so the packet stays uniform."""
    client.post("/k/1/konverteeri")
    with Session(engine) as session:
        session.add(
            ManualImport(
                conversion_id=1,
                filename="kasitsi.xlsx",
                rows_parsed=1,
                rows=[{"category": "Üldine", "description": "Käsitsi kirjutatud nõue."}],
            )
        )
        session.commit()

    page = client.get("/pakett")
    assert 'value="1:kasitsi"' in page.text

    response = client.post("/pakett/zip", data={"valik": ["1:kasitsi"], "seeme": "7"})
    assert len(_names(response.content)) == 1

    key = _key_rows(client.post("/pakett/voti.csv", data={"valik": ["1:kasitsi"]}).text)
    assert key[0]["arm"] == "A"
    assert key[0]["variant"] == "final"


def test_a_nonsense_selection_value_is_ignored(client):
    client.post("/k/1/konverteeri")
    response = client.post(
        "/pakett/zip", data={"valik": ["1:kolmas", "kakskümmend:toores", "1:toores"]}
    )

    assert response.status_code == 200
    assert len(_names(response.content)) == 1
