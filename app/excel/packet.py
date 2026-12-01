"""The outer archive of the blind-review packet.

Separate from the exporters because it is the only place that writes a non-xlsx archive,
and separate from `app/blinding.py` because it never touches a database session: given
the same files and the same seed it is a pure function, which is what makes the shuffle
testable.

Every member is pinned to a fixed timestamp, exactly as `clean_export` pins the entries
inside each workbook. A packet built from the same selection and seed is byte-identical,
so a corrupted download can be rebuilt rather than re-blinded.
"""

from __future__ import annotations

import io
import random
import zipfile
from dataclasses import dataclass

PACKET_TIMESTAMP = (2000, 1, 1, 0, 0, 0)


@dataclass
class PacketFile:
    filename: str
    payload: bytes


def build_packet(files: list[PacketFile], *, rng: random.Random) -> bytes:
    """Shuffled, so nothing about the order says which arm a file came from.

    Honest limit: zip members are stored in insertion order but most tools list them
    sorted by name, so the shuffle only helps where order is preserved. The blinding that
    actually works is that the names are random draws - a sorted listing tells the scorer
    nothing.
    """
    shuffled = list(files)
    rng.shuffle(shuffled)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in shuffled:
            info = zipfile.ZipInfo(item.filename, date_time=PACKET_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, item.payload)
    return out.getvalue()
