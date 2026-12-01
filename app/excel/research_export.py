"""The research copy: everything the clean TK deliberately leaves out.

This is not built from the RKIK template. The template is a bidder-facing document, and
segment ids, uncertainty colouring and a raw-versus-final comparison have no place in it
(SPEC s16). So this is a plain workbook, built for the person scoring the study.

Four sheets: `Ülevaade` (one conversion, its latest finished run, the counts), `Nõuded`
(one row per requirement, every diffable field as an adjacent raw/final pair), `Lõigud`
(the numbered MMR, resolving the segment ids the requirement rows cite) and `Aspektid`
(the missing-aspect heuristic of SPEC s14, with the segment each red aspect was read
from).

Marking is a reading aid; the `seisund` and `muudetud_väljad` columns are the truth.
Uncertainty is a row fill, and a changed final value is **bold rather than filled** --
fills do not compose, so an amber "changed" fill over a purple uncertain row would erase
the signal that matters more.
"""

from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.excel.clean_export import normalise_archive, strip_metadata
from app.models import DIFFABLE_FIELDS
from app.research import FIELD_LABELS, ResearchDoc

SHEET_OVERVIEW = "Ülevaade"
SHEET_ROWS = "Nõuded"
SHEET_SEGMENTS = "Lõigud"
SHEET_ASPECTS = "Aspektid"

HEADER_ROW = 1
FIRST_DATA_ROW = 2

RAW_SUFFIX = "_raw"
FINAL_SUFFIX = "_lõplik"

LEADING_COLUMNS = (
    "rida",
    "nõude_id",
    "seisund",
    "lõigud",
    "lõigu_tekst",
    "ebaselge",
    "ebaselguse_põhjus",
    "muudetud_väljad",
    "muudetud_väljade_arv",
)

PROVENANCE_COLUMNS = (
    ("category_source", "kategooria_allikas"),
    ("classification_signal", "klassi_signaal"),
    ("requirement_type", "nõude_tüüp"),
    ("verif_source", "verif_allikas"),
    ("verif_quote", "verif_tsitaat"),
)

# Reserved in phase 2 and deliberately still empty. This sheet is one line per
# requirement, and Part 2 produces *three* judgements per requirement (SPEC s15), which
# cannot be written onto one line without picking a reviewer. The per-reviewer export
# carries them instead, under these same column names.
PHASE_THREE_COLUMNS = ("lipp", "lipu_märkus", "hindaja_kood")

ASPECT_COLUMNS = (
    "aspekt",
    "tüved",
    "seisund",
    "mmr_mainib",
    "tk_katab",
    "mmr_lõigud",
    "mmr_tekst",
    "tk_ridu",
)

SEGMENT_COLUMNS = (
    "sid",
    "tüüp",
    "tase",
    "järjekord",
    "tekst",
    "kasutatud",
    "kasutatud_ridades",
)

WRAPPED_COLUMNS = {"lõigu_tekst", "kirjeldus" + RAW_SUFFIX, "kirjeldus" + FINAL_SUFFIX}

COLUMN_WIDTHS = {
    "rida": 6,
    "nõude_id": 9,
    "seisund": 14,
    "lõigud": 12,
    "lõigu_tekst": 50,
    "ebaselge": 9,
    "ebaselguse_põhjus": 30,
    "muudetud_väljad": 26,
    "muudetud_väljade_arv": 8,
    "kirjeldus" + RAW_SUFFIX: 50,
    "kirjeldus" + FINAL_SUFFIX: 50,
}


def row_headers() -> list[str]:
    """Columns of the `Nõuded` sheet, in order.

    Pairs are adjacent, not raw-block-then-final-block: the file exists for human
    comparison during scoring, and a reader checking row 7 should not have to count
    sixteen columns to find the counterpart.
    """
    headers = list(LEADING_COLUMNS)
    for name in DIFFABLE_FIELDS:
        stem = FIELD_LABELS[name]
        headers += [stem + RAW_SUFFIX, stem + FINAL_SUFFIX]
    headers += [label for _, label in PROVENANCE_COLUMNS]
    headers.append("muudetud_kasutaja_poolt")
    headers += list(PHASE_THREE_COLUMNS)
    return headers


def segment_headers() -> list[str]:
    return list(SEGMENT_COLUMNS)


def _write_header(ws, headers: list[str]) -> None:
    ws.append(headers)
    for cell in ws[HEADER_ROW]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(vertical="top", wrap_text=True)


def _widths(ws, headers: list[str]) -> None:
    for index, header in enumerate(headers, start=1):
        width = COLUMN_WIDTHS.get(header)
        if width:
            ws.column_dimensions[get_column_letter(index)].width = width


def _overview_sheet(wb: Workbook, doc: ResearchDoc) -> None:
    ws = wb.active
    ws.title = SHEET_OVERVIEW
    _write_header(ws, ["väli", "väärtus"])
    for label, value in doc.overview:
        ws.append([label, value])
    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 56


def _rows_sheet(wb: Workbook, doc: ResearchDoc, uncertain_fill: str) -> None:
    ws = wb.create_sheet(SHEET_ROWS)
    headers = row_headers()
    _write_header(ws, headers)
    _widths(ws, headers)

    final_columns = {
        FIELD_LABELS[name] + FINAL_SUFFIX: headers.index(FIELD_LABELS[name] + FINAL_SUFFIX) + 1
        for name in DIFFABLE_FIELDS
    }
    fill = (
        PatternFill(fill_type="solid", start_color=uncertain_fill, end_color=uncertain_fill)
        if uncertain_fill
        else None
    )

    for offset, row in enumerate(doc.rows):
        target = FIRST_DATA_ROW + offset
        values = [
            row.order,
            row.requirement_id,
            row.state,
            ", ".join(row.source_segments),
            row.source_text,
            "jah" if row.uncertain else "ei",
            row.uncertain_reason,
            ", ".join(row.changed),
            len(row.changed),
        ]
        for name in DIFFABLE_FIELDS:
            values += [row.raw.get(name, ""), row.final.get(name, "")]
        values += [row.provenance.get(name, "") for name, _ in PROVENANCE_COLUMNS]
        values.append("jah" if row.edited_by_user else "ei")
        values += ["" for _ in PHASE_THREE_COLUMNS]

        for index, value in enumerate(values, start=1):
            cell = ws.cell(row=target, column=index, value=value if value != "" else None)
            if headers[index - 1] in WRAPPED_COLUMNS:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
            if fill is not None and row.uncertain:
                cell.fill = fill

        for name in row.changed:
            stem = FIELD_LABELS.get(name)
            if stem is None:
                continue
            ws.cell(row=target, column=final_columns[stem + FINAL_SUFFIX]).font = Font(bold=True)

        if row.deleted or row.added_by_hand:
            style = Font(strike=True) if row.deleted else Font(italic=True)
            for column in final_columns.values():
                cell = ws.cell(row=target, column=column)
                # Bold already marks a changed field; keep both signals.
                cell.font = Font(
                    bold=cell.font.bold, strike=style.strike, italic=style.italic
                )

    last_row = max(FIRST_DATA_ROW - 1 + len(doc.rows), HEADER_ROW)
    ws.auto_filter.ref = f"A{HEADER_ROW}:{get_column_letter(len(headers))}{last_row}"
    # Keeps rida / nõude_id / seisund in view while scrolling the pairs.
    ws.freeze_panes = f"D{FIRST_DATA_ROW}"


def _segments_sheet(wb: Workbook, doc: ResearchDoc) -> None:
    ws = wb.create_sheet(SHEET_SEGMENTS)
    headers = segment_headers()
    _write_header(ws, headers)
    ws.column_dimensions["E"].width = 70
    for segment in doc.segments:
        ws.append(
            [
                segment.sid,
                segment.segment_type,
                segment.list_level,
                segment.order,
                segment.text,
                "jah" if segment.used_by else "ei",
                ", ".join(str(rid) for rid in segment.used_by),
            ]
        )
    for row in ws.iter_rows(min_row=FIRST_DATA_ROW, min_col=5, max_col=5):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def _aspects_sheet(wb: Workbook, doc: ResearchDoc) -> None:
    """The missing-aspect heuristic, with the segment each red aspect was read from.

    A separate sheet rather than a count on the overview, because SPEC s14 asks for the
    matching segment to be stored: a red aspect is only worth reading if the sentence it
    came from is there beside it. `seisund` carries the outcome in full, so a script
    never has to infer it from the two booleans.
    """
    ws = wb.create_sheet(SHEET_ASPECTS)
    headers = list(ASPECT_COLUMNS)
    _write_header(ws, headers)
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 26
    ws.column_dimensions["C"].width = 14
    ws.column_dimensions["G"].width = 70

    for aspect in doc.aspects:
        ws.append(
            [
                aspect.name,
                ", ".join(aspect.stems),
                aspect.state,
                "jah" if aspect.in_mmr else "ei",
                "jah" if aspect.in_tk else "ei",
                ", ".join(aspect.mmr_segments),
                aspect.mmr_text,
                ", ".join(str(row_id) for row_id in aspect.tk_rows),
            ]
        )
    for row in ws.iter_rows(min_row=FIRST_DATA_ROW, min_col=7, max_col=7):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def build_workbook(doc: ResearchDoc, *, uncertain_fill: str) -> Workbook:
    """`uncertain_fill` is required on purpose: the colour is a setting, not a constant,
    and a default here would drift from Settings without anyone noticing."""
    wb = Workbook()
    _overview_sheet(wb, doc)
    _rows_sheet(wb, doc, (uncertain_fill or "").strip())
    _segments_sheet(wb, doc)
    _aspects_sheet(wb, doc)
    return wb


def to_bytes(doc: ResearchDoc, *, uncertain_fill: str) -> bytes:
    wb = build_workbook(doc, uncertain_fill=uncertain_fill)
    buffer = io.BytesIO()
    # This file is not blinded -- it is the key side of the study -- but its identity
    # lives in the Ülevaade sheet's cells, so stripped properties lose nothing and the
    # output stays byte-stable.
    strip_metadata(wb)
    wb.save(buffer)
    return normalise_archive(buffer.getvalue())
