"""Reading a filled RKIK template back into rows: the reverse of clean_export.

This is how arm A enters the study. A human writes a TK in the official Excel template,
and it is parsed into exactly the shape `ManualImport.rows` promises -- a JSON list of
dicts keyed by `ExportRow` field names -- so arm A leaves the app through the same
exporter as arm B and the blinded packet stays uniform.

Two things about a human-filled copy that the clean exporter does not have to care about:

* **The row count is not 32.** The blank template ships rows 24-55, but a filled TK may
  have rows inserted or deleted, so the last data row is found rather than assumed.
* **The letter in column C wins over its colour.** If the author changed a
  classification by letter and not by fill, or the other way round, the two disagree;
  the text is what the document says, and the fill is decoration the exporter rewrites
  anyway.

Nothing here is rejected for being unusual. An unexpected classification or a verification
method that is not in the template's dropdown is recorded as a warning and kept verbatim:
this is research data about what a human actually wrote, so silently correcting it would
destroy the thing being measured.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

from openpyxl import load_workbook

from app.excel.clean_export import (
    APP_COLUMNS,
    FIRST_DATA_ROW,
    HEADER_ROW,
    SHEET_REQUIREMENTS,
)
from app.models import CLASSIFICATIONS, VERIF_METHODS, VERIF_STAGES

# Column letter -> ExportRow field, in the template's own order.
COLUMN_FIELDS = {
    "A": "category",
    "B": "description",
    "C": "classification",
    "D": "verif_with_bid",
    "E": "verif_method",
    "F": "verif_stage",
    "G": "verif_description",
    "H": "comments",
}

# Header strings that identify the real template. A and B are required; a mismatch
# further right is reported but tolerated, because a header is sometimes reworded while
# the column still means the same thing.
REQUIRED_HEADERS = {
    "A": "Nõude kategooria",
    "B": "Kirjeldus (miinimumnõuded)",
}
EXPECTED_HEADERS = {
    "C": "Nõuete klassifikatsioon M/N/I/OP",
    "E": "Verifitseerimis-meetod",
}


class UnsupportedTk(Exception):
    """Not a filled RKIK template. Carries the Estonian message shown to the author."""


@dataclass
class ImportedTk:
    rows: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    last_row: int = 0


def _normalise(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(value).split())


def _check_template(ws, warnings: list[str]) -> None:
    for column, expected in REQUIRED_HEADERS.items():
        found = _normalise(ws[f"{column}{HEADER_ROW}"].value)
        if found.casefold() != expected.casefold():
            raise UnsupportedTk(
                f"Rida {HEADER_ROW} veerus {column} ei vasta RKIK mallile "
                f"(ootasin „{expected}“, leidsin „{found or 'tühi'}“). "
                "Kas see on kindlasti täidetud RKIK TK mall?"
            )
    for column, expected in EXPECTED_HEADERS.items():
        found = _normalise(ws[f"{column}{HEADER_ROW}"].value)
        if found.casefold() != expected.casefold():
            warnings.append(
                f"Veeru {column} päis erineb mallist: „{found or 'tühi'}“. "
                "Veerg loeti ikkagi sisse."
            )


def _check_values(row_number: int, values: dict[str, str], warnings: list[str]) -> None:
    """Report, never repair: this is a record of what a person wrote."""
    classification = values["classification"]
    if classification and classification not in CLASSIFICATIONS:
        warnings.append(
            f"Rida {row_number}: klassifikatsioon „{classification}“ ei ole M/N/I/OP. "
            "Väärtus jäi muutmata."
        )
    elif not classification:
        warnings.append(f"Rida {row_number}: klassifikatsioon puudub.")

    if not values["category"]:
        warnings.append(f"Rida {row_number}: kategooria puudub.")

    method = values["verif_method"]
    if method and method not in VERIF_METHODS:
        warnings.append(
            f"Rida {row_number}: verifitseerimismeetod „{method}“ ei ole malli "
            "rippmenüüs. Väärtus jäi muutmata."
        )

    stage = values["verif_stage"]
    if stage and stage not in VERIF_STAGES:
        warnings.append(
            f"Rida {row_number}: verifitseerimisetapp „{stage}“ ei ole malli "
            "rippmenüüs. Väärtus jäi muutmata."
        )


def parse(data: bytes) -> ImportedTk:
    """Parse a filled RKIK template. Raises UnsupportedTk with an Estonian message."""
    try:
        # data_only: a human copy may carry formulas, and the cached value is what the
        # document shows.
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:  # noqa: BLE001 - a corrupt upload must not 500
        raise UnsupportedTk(
            f"Faili ei õnnestunud lugeda ({type(exc).__name__}). Oodatakse .xlsx faili."
        ) from exc

    if SHEET_REQUIREMENTS not in wb.sheetnames:
        raise UnsupportedTk(
            f"Töövihikus puudub leht „{SHEET_REQUIREMENTS}“. "
            f"Leidsin: {', '.join(wb.sheetnames) or 'ühtegi lehte'}."
        )

    ws = wb[SHEET_REQUIREMENTS]
    result = ImportedTk()
    _check_template(ws, result.warnings)

    for row_number in range(FIRST_DATA_ROW, (ws.max_row or FIRST_DATA_ROW) + 1):
        values = {
            COLUMN_FIELDS[column]: _normalise(ws[f"{column}{row_number}"].value)
            for column in APP_COLUMNS
        }
        if not any(values.values()):
            continue
        if not values["description"]:
            result.warnings.append(
                f"Rida {row_number}: kirjeldus puudub, rida jäeti vahele."
            )
            continue
        _check_values(row_number, values, result.warnings)
        result.rows.append(values)
        result.last_row = row_number

    if not result.rows:
        raise UnsupportedTk(
            f"Failist ei leitud ühtegi nõuderida. Nõuded loetakse alates reast "
            f"{FIRST_DATA_ROW}, kirjeldus veerust B."
        )
    return result
