"""Research exports: the artefacts the study is actually scored from.

Separate from the conversions router because every endpoint here shares variant
resolution, blinding and the "this arm has no data yet" translation, and because the
clean TK the author hands to RKIK and the files the study is scored from should not be
one module's business.
"""

from __future__ import annotations

import io
import random
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app import blinding, research, settings_store, study
from app.blinding import ascii_filename
from app.config import MAX_UPLOAD_BYTES
from app.db import get_db
from app.excel import packet as packet_builder
from app.excel import research_export, tk_import
from app.models import AnswerKey, Conversion, ManualImport
from app.routers.conversions import page_context
from app.web import render

router = APIRouter()

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_MEDIA_TYPE = "text/csv; charset=utf-8"
ZIP_MEDIA_TYPE = "application/zip"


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


# --- the blind-review packet -----------------------------------------------------------


def _sidebar(session: Session) -> list[Conversion]:
    return list(session.scalars(select(Conversion).order_by(desc(Conversion.created_at))))


def _packet_page(request: Request, session: Session, error: str | None = None, status_code: int = 200):
    conversions = _sidebar(session)
    return render(
        request,
        "packet.html",
        {
            "conversions": conversions,
            "selected": None,
            "rows": [
                (conversion, research.variant_reasons(session, conversion))
                for conversion in conversions
            ],
            "variants": research.VARIANTS,
            "variant_labels": research.VARIANT_LABELS,
            "error": error,
        },
        status_code=status_code,
    )


def _parse_selection(values: list[str]) -> list[tuple[int, str]]:
    """`valik` arrives as "<conversion id>:<variant>" so one field name carries the whole
    grid and a test can post a selection without reverse-engineering field names."""
    out: list[tuple[int, str]] = []
    for value in values:
        conversion_id, _, variant = str(value).partition(":")
        if variant not in research.VARIANTS:
            continue
        try:
            out.append((int(conversion_id), variant))
        except ValueError:
            continue
    # Deduplicated, and ordered so the key file reads conversion by conversion.
    return sorted(set(out), key=lambda pair: (pair[0], research.VARIANTS.index(pair[1])))


def _packet_contents(
    session: Session, selection: list[tuple[int, str]], rng: random.Random
) -> tuple[list[packet_builder.PacketFile], list[blinding.KeyEntry]]:
    files: list[packet_builder.PacketFile] = []
    entries: list[blinding.KeyEntry] = []

    for conversion_id, variant in selection:
        conversion = _get_conversion(session, conversion_id)
        try:
            payload = research.clean_variant_bytes(session, conversion, variant)
        except research.VariantUnavailable:
            # Selected but empty: skipped, rather than failing a packet that is otherwise
            # ready. The key file then simply does not mention it.
            continue
        arm, kind = research.VARIANT_ARM_CODE[variant]
        code = blinding.code_for(session, conversion.id, arm, kind, rng=rng)
        name = blinding.blinded_filename(conversion.mmr_id, code)
        files.append(packet_builder.PacketFile(filename=name, payload=payload))
        entries.append(
            blinding.KeyEntry(
                code=code,
                filename=name,
                conversion_id=conversion.id,
                mmr_id=conversion.mmr_id,
                title=conversion.title,
                arm=arm,
                variant=kind,
                created_at=blinding.code_created_at(session, code),
            )
        )
    return files, entries


def _seed(raw: str) -> str:
    """A blank field still gets a seed, so every packet is reproducible and the key
    records how."""
    return (raw or "").strip() or str(random.randrange(1, 10**9))


def _streams(seed: str) -> tuple[random.Random, random.Random]:
    """Two independent streams from one seed: one draws codes, one orders the archive.

    They must not share a generator. Codes are allocated once and reused, so a rebuilt
    packet draws nothing - and a shared stream would then be in a different state at
    shuffle time and order the same files differently, destroying the reproducibility
    the seed exists to give.
    """
    return random.Random(f"{seed}:codes"), random.Random(f"{seed}:order")


@router.get("/pakett")
def packet_page(request: Request, session: Session = Depends(get_db)):
    return _packet_page(request, session)


@router.post("/pakett/zip")
async def packet_zip(request: Request, session: Session = Depends(get_db)):
    form = await request.form()
    selection = _parse_selection(form.getlist("valik"))
    if not selection:
        return _packet_page(request, session, "Vali vähemalt üks fail.", status_code=400)

    seed = _seed(form.get("seeme", ""))
    code_rng, order_rng = _streams(seed)
    files, _ = _packet_contents(session, selection, code_rng)
    if not files:
        return _packet_page(
            request, session, "Valitud variantides ei ole ühtegi nõuderida.", status_code=400
        )

    payload = packet_builder.build_packet(files, rng=order_rng)
    name = f"pimehindamine_{_stamp()}.zip"
    return _download(payload, name, ZIP_MEDIA_TYPE)


@router.post("/pakett/voti.csv")
async def packet_key(request: Request, session: Session = Depends(get_db)):
    """Downloaded separately from the packet on purpose: one archive holding both would
    destroy the blinding the moment it was opened. The key is reconstructible from the
    stored codes at any time, so losing it costs nothing and opening it early costs the
    study."""
    form = await request.form()
    selection = _parse_selection(form.getlist("valik"))
    if not selection:
        return _packet_page(request, session, "Vali vähemalt üks fail.", status_code=400)

    seed = _seed(form.get("seeme", ""))
    code_rng, _ = _streams(seed)
    _, entries = _packet_contents(session, selection, code_rng)
    payload = blinding.key_csv(entries, seed=seed)
    name = f"VOTI_pimehindamine_{_stamp()}.csv"
    return _download(payload.encode("utf-8"), name, CSV_MEDIA_TYPE)


# --- arm A: the hand-written TK --------------------------------------------------------


async def _uploaded_bytes(upload: UploadFile | None) -> tuple[bytes | None, str | None]:
    if upload is None or not upload.filename:
        return None, "Vali .xlsx fail."
    data = await upload.read()
    if len(data) > MAX_UPLOAD_BYTES:
        return None, "Fail on suurem kui 5 MB."
    if not data:
        return None, "Fail on tühi."
    return data, None


def _page_with_error(request: Request, session: Session, conversion: Conversion, **extra):
    context = page_context(session, conversion)
    context.update(extra)
    return render(request, "conversion.html", context, status_code=400)


@router.post("/k/{conversion_id}/impordi")
async def import_manual_tk(
    request: Request,
    conversion_id: int,
    session: Session = Depends(get_db),
    upload: UploadFile | None = File(None),
):
    """Arm A enters the study here: a TK a human wrote in the official Excel template.

    It is stored as parsed rows rather than as a file, so it leaves through the same
    exporter as arm B - which is what makes every file in the blinded packet carry the
    same fonts, widths and fingerprint.
    """
    conversion = _get_conversion(session, conversion_id)
    data, error = await _uploaded_bytes(upload)
    if error is None:
        try:
            parsed = tk_import.parse(data)
        except tk_import.UnsupportedTk as exc:
            error = str(exc)
    if error:
        return _page_with_error(request, session, conversion, import_error=error)

    # Read before the import stamps arm A, or the conflict would resolve itself.
    conflict = study.order_conflict(conversion, study.ARM_A)

    record = ManualImport(
        conversion_id=conversion.id,
        filename=upload.filename[:300],
        rows_parsed=len(parsed.rows),
        warnings="\n".join(parsed.warnings) or None,
        rows=parsed.rows,
    )
    session.add(record)
    session.flush()

    # The first import is when arm A entered the study; re-importing a corrected file
    # does not move that date, because the 7-day gap and the answer key are measured
    # against when the human work arrived.
    if conversion.arm_a_imported_at is None:
        conversion.arm_a_imported_at = record.imported_at
    session.flush()
    if conflict:
        study.record_override(session, conversion, study.ARM_A, conflict)
    # An arm appearing recomputes the gap and can turn an answer key late, so the
    # bookkeeping is refreshed here rather than only where each artefact is created.
    study.refresh(session, conversion)
    return RedirectResponse(f"/k/{conversion.id}", status_code=303)


# --- the answer key --------------------------------------------------------------------


@router.post("/k/{conversion_id}/vastusevoti")
async def upload_answer_key(
    request: Request,
    conversion_id: int,
    session: Session = Depends(get_db),
    upload: UploadFile | None = File(None),
):
    """The scoring reference, written while sanitising the MMR, before either arm.

    Locked once uploaded, and recorded rather than stored: the key is the author's own
    artefact and its content belongs outside the app, while its existence and its
    timestamp are what the study needs. That also keeps phase 2 free of a migration
    against a database that may already hold study data.
    """
    conversion = _get_conversion(session, conversion_id)
    existing = study.answer_key(session, conversion)
    if existing is not None:
        return _page_with_error(
            request,
            session,
            conversion,
            key_error=(
                "Vastuste võti on lukus ja seda ei saa asendada – see on uuringu ankur. "
                f"Üles laaditud {existing.filename} ({existing.uploaded_at:%d.%m.%Y %H:%M})."
            ),
        )

    data, error = await _uploaded_bytes(upload)
    if error is None:
        try:
            parsed = tk_import.parse(data)
        except tk_import.UnsupportedTk as exc:
            error = (
                f"{exc} Vastuste võti loetakse sisse sama RKIK mallina, "
                "et ridade arv oleks võrreldav."
            )
    if error:
        return _page_with_error(request, session, conversion, key_error=error)

    key = AnswerKey(
        conversion_id=conversion.id,
        filename=upload.filename[:300],
        rows_parsed=len(parsed.rows),
        locked=True,
    )
    session.add(key)
    session.flush()
    key.timing_violation = study.key_is_late(key, conversion)
    session.flush()
    return RedirectResponse(f"/k/{conversion.id}", status_code=303)


@router.post("/k/{conversion_id}/jarjekord")
async def set_assigned_order(
    request: Request, conversion_id: int, session: Session = Depends(get_db)
):
    """Which arm this conversion is supposed to be produced in.

    Counterbalanced across the study, so this is a per-conversion assignment made in
    advance rather than a global rule.
    """
    conversion = _get_conversion(session, conversion_id)
    form = await request.form()
    study.set_assigned_order(session, conversion, str(form.get("assigned_order", "")))
    return RedirectResponse(f"/k/{conversion.id}", status_code=303)
