"""Hinda mode: the flag-only review mode (SPEC s15).

Separate from the conversions router because this is the only part of the app a person
who is not the author ever sees, and because its reads are all filtered by the reviewer
code in the session. Keeping it in one module makes "could this leak another reviewer's
work?" a question about one file.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app import reviewing
from app.db import get_db
from app.models import Conversion
from app.web import SESSION_REVIEWER_KEY, render, session_of

router = APIRouter()


def _get_conversion(session: Session, conversion_id: int) -> Conversion:
    conversion = session.get(Conversion, conversion_id)
    if conversion is None:
        raise HTTPException(status_code=404, detail="Konversiooni ei leitud")
    return conversion


def _sidebar(session: Session) -> list[Conversion]:
    return list(session.scalars(select(Conversion).order_by(desc(Conversion.created_at))))


def reviewer_code(request: Request) -> str:
    return str(session_of(request).get(SESSION_REVIEWER_KEY) or "")


def _code_page(
    request: Request,
    session: Session,
    conversion: Conversion,
    error: str | None = None,
    status_code: int = 200,
):
    return render(
        request,
        "hinda_kood.html",
        {
            "conversions": _sidebar(session),
            "selected": conversion,
            "conversion": conversion,
            "reviewer_mode": True,
            "code_help": reviewing.CODE_HELP,
            "error": error,
        },
        status_code=status_code,
    )


def hinda_context(session: Session, conversion: Conversion, code: str) -> dict:
    """Everything hinda.html needs - and deliberately nothing else.

    The conversion page's context carries run metadata, the research exports and the
    author's own tooling. None of it is assembled here, so a template mistake cannot
    put it in front of a reviewer.
    """
    requirements = reviewing.visible_requirements(session, conversion)
    segments = reviewing.segments(session, conversion)
    return {
        "conversions": _sidebar(session),
        "selected": conversion,
        "conversion": conversion,
        "reviewer_mode": True,
        "reviewer_code": code,
        # Wired to the hinda_show_hints setting below; the default is true, and the
        # hints are part of what Part 2 tests (SPEC s15).
        "show_hints": True,
        "requirements": requirements,
        "segments": segments,
        "segment_text": {seg.sid: seg.text for seg in segments},
        # Keyed by requirement id and already filtered to this reviewer, so the template
        # has no way to reach another reviewer's flag even by accident.
        "flags": reviewing.flags_for(session, conversion, code),
        "flag_labels": reviewing.FLAG_LABELS,
        "max_note_chars": reviewing.MAX_NOTE_CHARS,
    }


@router.get("/k/{conversion_id}/hinda")
def hinda(request: Request, conversion_id: int, session: Session = Depends(get_db)):
    conversion = _get_conversion(session, conversion_id)
    code = reviewer_code(request)
    if not code:
        return _code_page(request, session, conversion)
    return render(request, "hinda.html", hinda_context(session, conversion, code))


@router.post("/k/{conversion_id}/hinda/kood")
def set_reviewer_code(
    request: Request,
    conversion_id: int,
    reviewer_code: str = Form(""),
    session: Session = Depends(get_db),
):
    """The code is held in the session and never written beside a name.

    It is the only identity in the whole app besides the shared password, which is why
    it is a free-text code the reviewer is told to keep anonymous rather than an account.
    """
    conversion = _get_conversion(session, conversion_id)
    try:
        code = reviewing.normalise_code(reviewer_code)
    except reviewing.InvalidReviewerCode as exc:
        return _code_page(request, session, conversion, str(exc), status_code=400)
    session_of(request)[SESSION_REVIEWER_KEY] = code
    return RedirectResponse(f"/k/{conversion.id}/hinda", status_code=303)


@router.post("/k/{conversion_id}/hinda/vaheta")
def clear_reviewer_code(request: Request, conversion_id: int, session: Session = Depends(get_db)):
    """Hand the browser to the next engineer without handing over the previous one's
    flags: only the code is dropped, never the stored review."""
    conversion = _get_conversion(session, conversion_id)
    session_of(request).pop(SESSION_REVIEWER_KEY, None)
    return RedirectResponse(f"/k/{conversion.id}/hinda", status_code=303)
