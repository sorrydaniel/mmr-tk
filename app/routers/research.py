"""Research exports: the artefacts the study is actually scored from.

Separate from the conversions router because every endpoint here shares variant
resolution, blinding and the "this arm has no data yet" translation, and because the
clean TK the author hands to RKIK and the files the study is scored from should not be
one module's business.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app import blinding, research, settings_store
from app.blinding import ascii_filename
from app.db import get_db
from app.excel import research_export
from app.models import Conversion

router = APIRouter()

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_MEDIA_TYPE = "text/csv; charset=utf-8"


def _get_conversion(session: Session, conversion_id: int) -> Conversion:
    conversion = session.get(Conversion, conversion_id)
    if conversion is None:
        raise HTTPException(status_code=404, detail="Konversiooni ei leitud")
    return conversion


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def _download(payload: bytes, name: str, media_type: str) -> StreamingResponse:
    return StreamingResponse(
        io.BytesIO(payload),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/k/{conversion_id}/uuring.xlsx")
def research_copy(conversion_id: int, session: Session = Depends(get_db)):
    conversion = _get_conversion(session, conversion_id)
    doc = research.research_doc(session, conversion)
    payload = research_export.to_bytes(
        doc,
        uncertain_fill=settings_store.get(session, settings_store.UNCERTAIN_FILL),
    )
    name = f"uuring_TK_{ascii_filename(conversion.mmr_id)}_{_stamp()}.xlsx"
    return _download(payload, name, XLSX_MEDIA_TYPE)


@router.get("/k/{conversion_id}/vordlus.csv")
def comparison(conversion_id: int, session: Session = Depends(get_db)):
    """One line per requirement: what the model wrote, what the engineer kept."""
    conversion = _get_conversion(session, conversion_id)
    rows = research.research_rows(session, conversion)
    payload = research.comparison_csv(conversion, rows)
    name = f"vordlus_{ascii_filename(conversion.mmr_id)}.csv"
    return _download(payload.encode("utf-8"), name, CSV_MEDIA_TYPE)


@router.get("/k/{conversion_id}/tk/{variant}.xlsx")
def clean_variant(conversion_id: int, variant: str, session: Session = Depends(get_db)):
    """One route for all three arms: three handlers would invite exactly the drift that
    "identical neutral format" forbids."""
    conversion = _get_conversion(session, conversion_id)
    try:
        payload = research.clean_variant_bytes(session, conversion, variant)
    except research.VariantUnavailable as exc:
        # The resource genuinely does not exist yet, and the message says which arm.
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    arm, kind = research.VARIANT_ARM_CODE[variant]
    # Get-or-create, so re-downloading a file never renames it under a half-filled
    # scoring sheet. The code is never printed in the UI: that would let the author
    # rebuild the key by reading the screen.
    code = blinding.code_for(session, conversion.id, arm, kind)
    name = blinding.blinded_filename(conversion.mmr_id, code)
    return _download(payload, name, XLSX_MEDIA_TYPE)
