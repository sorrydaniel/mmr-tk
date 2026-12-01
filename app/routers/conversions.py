from __future__ import annotations

import io
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app import aspects, research, reviewing, runner, study
from app.blinding import ascii_filename as _ascii_filename
from app.config import MAX_SEGMENTS, MAX_UPLOAD_BYTES
from app.db import get_db
from app.models import (
    ASSIGNED_ORDERS,
    CLASSIFICATIONS,
    PROCUREMENT_PROFILES,
    VERIF_METHODS,
    VERIF_STAGES,
    Conversion,
    Requirement,
    Run,
    Segment,
)
from app.pipeline import changed_fields
from app.segmentation import UnsupportedUpload, render_text, segment_text, segment_upload
from app.web import render

router = APIRouter()


def _sidebar(session: Session) -> list[Conversion]:
    return list(session.scalars(select(Conversion).order_by(desc(Conversion.created_at))))


def _get_conversion(session: Session, conversion_id: int) -> Conversion:
    conversion = session.get(Conversion, conversion_id)
    if conversion is None:
        raise HTTPException(status_code=404, detail="Konversiooni ei leitud")
    return conversion


def _active_requirements(session: Session, conversion_id: int) -> list[Requirement]:
    return list(
        session.scalars(
            select(Requirement)
            .where(Requirement.conversion_id == conversion_id, Requirement.deleted.is_(False))
            .order_by(Requirement.order)
        )
    )


def _segments(session: Session, conversion_id: int) -> list[Segment]:
    return list(
        session.scalars(
            select(Segment).where(Segment.conversion_id == conversion_id).order_by(Segment.order)
        )
    )


def _latest_run(session: Session, conversion_id: int) -> Run | None:
    return session.scalars(
        select(Run)
        .where(Run.conversion_id == conversion_id)
        .order_by(desc(Run.created_at))
        .limit(1)
    ).first()




@router.get("/")
def index(request: Request, session: Session = Depends(get_db)):
    conversions = _sidebar(session)
    return render(
        request,
        "index.html",
        {"conversions": conversions, "selected": None},
    )


@router.get("/uus")
def new_form(request: Request, session: Session = Depends(get_db)):
    return render(
        request,
        "new.html",
        {
            "conversions": _sidebar(session),
            "selected": None,
            "profiles": PROCUREMENT_PROFILES,
            "error": None,
        },
    )


@router.post("/uus")
async def create(
    request: Request,
    session: Session = Depends(get_db),
    title: str = Form(""),
    mmr_id: str = Form(""),
    procurement_profile: str = Form("COTS"),
    mmr_text: str = Form(""),
    upload: UploadFile | None = File(None),
):
    error: str | None = None
    text = (mmr_text or "").strip()
    segments = None

    if upload is not None and upload.filename:
        data = await upload.read()
        if len(data) > MAX_UPLOAD_BYTES:
            error = "Fail on suurem kui 5 MB."
        else:
            try:
                # Keep the parsed segments. Flattening to text and re-deriving the
                # structure later threw away everything Word actually told us -
                # heading styles, list membership, table rows - and merged bullets
                # into the sentence above them.
                segments = segment_upload(upload.filename, data)
                text = render_text(segments)
            except UnsupportedUpload as exc:
                error = str(exc)
            except Exception as exc:  # noqa: BLE001 - a corrupt upload must not 500
                error = f"Faili ei õnnestunud lugeda: {type(exc).__name__}"

    if not error:
        if not title.strip():
            error = "Pealkiri on kohustuslik."
        elif not mmr_id.strip():
            error = "MMR ID on kohustuslik."
        elif not text:
            error = "MMR tekst on tühi - kleebi tekst või lae fail üles."

    if error:
        return render(
            request,
            "new.html",
            {
                "conversions": _sidebar(session),
                "selected": None,
                "profiles": PROCUREMENT_PROFILES,
                "error": error,
                "form": {
                    "title": title,
                    "mmr_id": mmr_id,
                    "procurement_profile": procurement_profile,
                    "mmr_text": mmr_text,
                },
            },
            status_code=400,
        )

    profile = procurement_profile if procurement_profile in PROCUREMENT_PROFILES else "COTS"
    conversion = Conversion(
        title=title.strip(),
        mmr_id=mmr_id.strip(),
        mmr_text=text,
        procurement_profile=profile,
        status="draft",
    )
    session.add(conversion)
    session.flush()
    # Store the segmentation now, so an upload's structure is the authoritative split
    # and the run does not have to guess it back out of plain text.
    runner.store_segments(session, conversion, segments or segment_text(text))
    return RedirectResponse(f"/k/{conversion.id}", status_code=303)


def page_context(session: Session, conversion: Conversion) -> dict:
    """Everything conversion.html needs.

    Extracted so the research router can re-render this page with an upload error,
    rather than inventing a second way to report one.
    """
    conversion_id = conversion.id
    requirements = _active_requirements(session, conversion_id)
    segments = _segments(session, conversion_id)
    if not segments:
        # Not yet converted: show the split the model would be given.
        segments = [
            Segment(
                conversion_id=conversion_id,
                sid=seg.sid,
                text=seg.text,
                segment_type=seg.segment_type,
                list_level=seg.list_level,
                order=seg.order,
            )
            for seg in segment_text(conversion.mmr_text or "")
        ]
    segment_text_by_sid = {seg.sid: seg.text for seg in segments}
    diffs = {req.id: changed_fields(req) for req in requirements}

    return {
        "conversions": _sidebar(session),
        "selected": conversion,
        "conversion": conversion,
        "requirements": requirements,
        "segments": segments,
        "segment_text": segment_text_by_sid,
        "diffs": diffs,
        "run": _latest_run(session, conversion_id),
        "too_long": len(segments) > MAX_SEGMENTS,
        "max_segments": MAX_SEGMENTS,
        "methods": VERIF_METHODS,
        "stages": VERIF_STAGES,
        "classifications": CLASSIFICATIONS,
        "variants": research.VARIANTS,
        "variant_labels": research.VARIANT_LABELS,
        "variant_reasons": research.variant_reasons(session, conversion),
        "manual_import": research.latest_manual_import(session, conversion),
    "answer_key": study.answer_key(session, conversion),
    "assigned_orders": ASSIGNED_ORDERS,
    "order_conflict_llm": study.order_conflict(conversion, study.LLM),
    "order_conflict_arm_a": study.order_conflict(conversion, study.ARM_A),
    "order_overrides": study.overrides(session, conversion),
    "min_gap_days": study.MIN_GAP_DAYS,
        # Phase 3, and the author's own view only: a reviewer told which aspects the
        # app already suspects is no longer judging the draft on its merits (SPEC s15).
        "aspects": aspects.for_conversion(session, conversion),
        # Part 2's own record, for the author only. Reviewers are identified by code and
        # counted, never quoted at each other.
        "reviewer_records": reviewing.reviewer_records(session, conversion),
        "aspect_states": aspects.STATE_LABELS,
        "aspect_missing_state": aspects.MISSING_FROM_TK,
        "aspect_absent_state": aspects.ABSENT_EVERYWHERE,
    }


@router.get("/k/{conversion_id}")
def show(request: Request, conversion_id: int, session: Session = Depends(get_db)):
    conversion = _get_conversion(session, conversion_id)
    return render(request, "conversion.html", page_context(session, conversion))


@router.post("/k/{conversion_id}/kustuta")
def delete(conversion_id: int, session: Session = Depends(get_db)):
    conversion = _get_conversion(session, conversion_id)
    session.delete(conversion)
    return RedirectResponse("/", status_code=303)


@router.post("/k/{conversion_id}/konverteeri")
def convert(request: Request, conversion_id: int, session: Session = Depends(get_db)):
    conversion = _get_conversion(session, conversion_id)
    # Checked before queue_run, which stamps first_llm_run_at and would make the
    # conflict disappear before it could be recorded. The run is never blocked: the
    # design is counterbalanced, so running this arm first is a decision, not an error.
    conflict = study.order_conflict(conversion, study.LLM)
    run = runner.queue_run(session, conversion)
    if conflict:
        study.record_override(session, conversion, study.LLM, conflict)
    study.refresh(session, conversion)
    session.commit()
    runner.spawn(run.id)
    return render(
        request,
        "partials/status.html",
        {"conversion": conversion, "run": run, "polling": True},
    )


@router.get("/k/{conversion_id}/staatus")
def status(request: Request, conversion_id: int, session: Session = Depends(get_db)):
    conversion = _get_conversion(session, conversion_id)
    run = _latest_run(session, conversion_id)
    if run is not None and run.status == "done":
        # Reload the page once, so the finished table and the export button appear.
        return Response(status_code=200, headers={"HX-Refresh": "true"})
    finished = run is None or run.status == "failed"
    return render(
        request,
        "partials/status.html",
        {"conversion": conversion, "run": run, "polling": not finished},
    )


@router.get("/k/{conversion_id}/eksport.xlsx")
def export_clean(conversion_id: int, session: Session = Depends(get_db)):
    """The deliverable: the final, corrected TK under a dated, unblinded name.

    The bytes come from the one builder every arm goes through, so this file and the
    blinded `loplik` variant can never drift apart.
    """
    conversion = _get_conversion(session, conversion_id)
    payload = research.clean_variant_bytes(session, conversion, "loplik")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    name = f"TK_{_ascii_filename(conversion.mmr_id)}_{stamp}.xlsx"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
