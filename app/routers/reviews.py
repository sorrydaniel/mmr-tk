"""Hinda mode: the flag-only review mode (SPEC s15).

Separate from the conversions router because this is the only part of the app a person
who is not the author ever sees, and because its reads are all filtered by the reviewer
code in the session. Keeping it in one module makes "could this leak another reviewer's
work?" a question about one file.
"""

from __future__ import annotations

import io

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app import reviewing
from app.blinding import ascii_filename
from app.db import get_db
from app.models import Conversion, MissingNote, Requirement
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
    review = reviewing.open_review(session, conversion, code)
    return {
        "conversions": _sidebar(session),
        "selected": conversion,
        "conversion": conversion,
        "reviewer_mode": True,
        "reviewer_code": code,
        "show_hints": reviewing.show_hints(session),
        "requirements": requirements,
        "segments": segments,
        "segment_text": {seg.sid: seg.text for seg in segments},
        # Keyed by requirement id and already filtered to this reviewer, so the template
        # has no way to reach another reviewer's flag even by accident.
        "flags": reviewing.flags_for(session, conversion, code),
        "flag_labels": reviewing.FLAG_LABELS,
        "max_note_chars": reviewing.MAX_NOTE_CHARS,
        "missing_notes": reviewing.missing_notes(session, conversion, code),
        "max_missing_chars": reviewing.MAX_MISSING_CHARS,
        "missing_error": None,
        "review": review,
        "minutes": reviewing.elapsed_minutes(review),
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


# --- the flag --------------------------------------------------------------------------


def _visible_requirement(session: Session, requirement_id: int) -> Requirement:
    """A row a reviewer can act on: it exists and it is part of the draft.

    A soft-deleted row is invisible in Hinda mode, so flagging one is a 404 rather than a
    silent write: it would record a judgement about a row nobody was shown.
    """
    requirement = session.get(Requirement, requirement_id)
    if requirement is None or requirement.deleted:
        raise HTTPException(status_code=404, detail="Rida ei leitud")
    return requirement


def _row_response(
    request: Request,
    session: Session,
    requirement: Requirement,
    code: str,
    flag,
    error: str | None = None,
):
    segments = reviewing.segments(session, requirement.conversion)
    return render(
        request,
        "partials/hinda_row.html",
        {
            "r": requirement,
            "conversion": requirement.conversion,
            "reviewer_mode": True,
            "reviewer_code": code,
            "show_hints": reviewing.show_hints(session),
            "segment_text": {seg.sid: seg.text for seg in segments},
            # A one-entry map, same shape the table builds, so the partial has one way
            # of finding a flag whether it is rendered alone or in the table.
            "flags": {requirement.id: flag} if flag is not None else {},
            "flag_labels": reviewing.FLAG_LABELS,
            "max_note_chars": reviewing.MAX_NOTE_CHARS,
            "flag_error": error,
        },
    )


@router.post("/rida/{requirement_id}/lipp")
def set_flag(
    request: Request,
    requirement_id: int,
    lipp: str = Form(""),
    markus: str = Form(""),
    session: Session = Depends(get_db),
):
    """One click, saved immediately - the same bargain Paranda mode makes.

    A reviewer who has to press Save will not flag forty rows, and a flag lost to a
    closed tab is a missing data point rather than an inconvenience.
    """
    requirement = _visible_requirement(session, requirement_id)
    code = reviewer_code(request)
    if not code:
        # The session expired. Sending the browser to the code page is the only useful
        # answer: a 400 would leave the reviewer clicking a control that does nothing.
        return Response(
            status_code=200,
            headers={"HX-Redirect": f"/k/{requirement.conversion_id}/hinda"},
        )

    try:
        flag = reviewing.normalise_flag(lipp)
        note = reviewing.normalise_note(markus)
    except reviewing.InvalidFlag as exc:
        # The row is re-rendered with the stored value and the reason, so a refused note
        # is visible rather than quietly dropped.
        return _row_response(
            request,
            session,
            requirement,
            code,
            reviewing.flag_for(session, requirement, code),
            error=str(exc),
        )

    stored = reviewing.set_flag(session, requirement, code, flag, note)
    return _row_response(request, session, requirement, code, stored)


# --- "Puuduv nõue" ---------------------------------------------------------------------


def _missing_response(
    request: Request,
    session: Session,
    conversion: Conversion,
    code: str,
    error: str | None = None,
    status_code: int = 200,
):
    return render(
        request,
        "partials/hinda_missing.html",
        {
            "conversion": conversion,
            "reviewer_mode": True,
            "reviewer_code": code,
            "missing_notes": reviewing.missing_notes(session, conversion, code),
            "max_missing_chars": reviewing.MAX_MISSING_CHARS,
            "missing_error": error,
        },
        status_code=status_code,
    )


@router.post("/k/{conversion_id}/puuduv")
def add_missing_note(
    request: Request,
    conversion_id: int,
    tekst: str = Form(""),
    session: Session = Depends(get_db),
):
    """A requirement the reviewer says the TK is missing.

    It becomes a note against (conversion, reviewer_code) and never a TK row - that is
    the whole point of flag-only mode. A row added here would change the artefact the
    other two engineers are judging and would travel into the clean TK as though the
    model had written it.
    """
    conversion = _get_conversion(session, conversion_id)
    code = reviewer_code(request)
    if not code:
        return Response(
            status_code=200, headers={"HX-Redirect": f"/k/{conversion.id}/hinda"}
        )
    try:
        reviewing.add_missing_note(session, conversion, code, tekst)
    except reviewing.InvalidMissingNote as exc:
        return _missing_response(request, session, conversion, code, str(exc))
    return _missing_response(request, session, conversion, code)


@router.post("/puuduv/{note_id}/kustuta")
def delete_missing_note(request: Request, note_id: int, session: Session = Depends(get_db)):
    """Removing one's own note, for the typo. Another reviewer's note is a 404: the
    answer must not reveal that it exists and belongs to someone else."""
    code = reviewer_code(request)
    note = session.get(MissingNote, note_id)
    conversion_id = note.conversion_id if note is not None else None
    if not code or reviewing.delete_missing_note(session, note_id, code) is None:
        raise HTTPException(status_code=404, detail="Märkust ei leitud")
    conversion = _get_conversion(session, conversion_id)
    return _missing_response(request, session, conversion, code)


# --- the timer -------------------------------------------------------------------------


def _timer_response(request: Request, session: Session, conversion: Conversion, code: str):
    review = reviewing.review_for(session, conversion, code)
    return render(
        request,
        "partials/hinda_timer.html",
        {
            "conversion": conversion,
            "reviewer_mode": True,
            "reviewer_code": code,
            "review": review,
            "minutes": reviewing.elapsed_minutes(review),
        },
    )


def _timer_endpoint(request: Request, session: Session, conversion_id: int, action):
    conversion = _get_conversion(session, conversion_id)
    code = reviewer_code(request)
    if not code:
        return Response(
            status_code=200, headers={"HX-Redirect": f"/k/{conversion.id}/hinda"}
        )
    if action is not None:
        action(session, conversion, code)
    return _timer_response(request, session, conversion, code)


@router.get("/k/{conversion_id}/hinda/aeg")
def review_time(request: Request, conversion_id: int, session: Session = Depends(get_db)):
    """Polled by the page so a running timer is visible without any custom JavaScript -
    the same idiom the conversion status block already uses."""
    return _timer_endpoint(request, session, conversion_id, None)


@router.post("/k/{conversion_id}/hinda/lopeta")
def end_review(request: Request, conversion_id: int, session: Session = Depends(get_db)):
    return _timer_endpoint(request, session, conversion_id, reviewing.close_review)


@router.post("/k/{conversion_id}/hinda/jatka")
def continue_review(request: Request, conversion_id: int, session: Session = Depends(get_db)):
    return _timer_endpoint(request, session, conversion_id, reviewing.resume_review)


# --- the per-reviewer research export --------------------------------------------------


@router.get("/k/{conversion_id}/hinnangud.csv")
def review_csv(conversion_id: int, session: Session = Depends(get_db)):
    """One line per (requirement, reviewer), plus each reviewer's missing notes and
    minutes: the shape inter-rater agreement is computed from.

    The author's artefact, so it is linked from the conversion page and from nowhere a
    reviewer can see.
    """
    conversion = _get_conversion(session, conversion_id)
    payload = reviewing.review_csv(reviewing.review_rows(session, conversion))
    name = f"hinnangud_{ascii_filename(conversion.mmr_id)}.csv"
    return StreamingResponse(
        io.BytesIO(payload.encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
