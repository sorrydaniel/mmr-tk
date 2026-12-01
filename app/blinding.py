"""Filenames and, from the blinded-export commit on, the blind codes themselves.

`ascii_filename` lives here rather than in a router because two routers and the packet
builder all need it, and because an Estonian character in a `mmr_id` reaching a
Content-Disposition header is the exact bug it exists to prevent.
"""

from __future__ import annotations

import unicodedata


def ascii_filename(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in folded) or "tk"
