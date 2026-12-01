# Backlog

Phases, in build order. Full detail for every item is in [SPEC.md](SPEC.md).

All tables for phases 1–3 are created, empty, in the **initial** Alembic migration, so phases 2
and 3 ship as code only and never migrate a database that by then holds real study data.

---

## Phase 1 — course deliverable, must deploy and work

Done when the app is live on its Railway URL, a sample MMR converts end to end in both mock and
LLM mode, and the clean TK downloads in the real template layout.

- [x] Project skeleton: `requirements.txt`, `.python-version`, `.env.example`, `railway.json`
- [x] `DATABASE_URL` rewrite to `postgresql+psycopg://`, engine, session
- [x] All models for phases 1–3 + initial Alembic migration
- [x] Startup seeding: system prompt, category list, verification mapping, classification fills, invented sample MMR
- [x] Login: `APP_PASSWORD` + session cookie, whole app protected when set
- [x] `/health` returns 200
- [x] Friendly Estonian DB-unreachable error page
- [x] Layout: sidebar (conversions, delete with confirm, `Uus konversioon`, `Käivituste logi`, `Seaded`), mobile hamburger
- [x] New conversion: title, `mmr_id`, `procurement_profile`, paste or upload `.docx` / `.pdf` / `.txt`, max 5 MB
- [x] Segmentation: HEADING / BULLET / TABLE_ROW / SENTENCE, Estonian abbreviation list, docx structure, numbered MMR panel
- [x] Background conversion task with HTMX polling, progress states, streaming, ≥16k output
- [x] Orphaned-run recovery on startup + `Proovi uuesti`
- [x] Mock converter + yellow "Mock mode – no API key" banner
- [x] Pydantic validation, one retry with the error message, failed run on second failure
- [x] Immutable `RequirementSnapshot` written at creation
- [x] Classification signal rules, `classification_signal`
- [x] Category resolution (MMR heading → default list → new) with `category_source`
- [x] Verification mapping `(requirement_type, procurement_profile)`, `MMR_EXPLICIT` override
- [x] Row ordering: I block first, then category order, then original order
- [x] Paranda mode: inline edit, immediate save, dropdowns, soft delete, add row, move up/down, uncertain purple, I greyed, source hover
- [x] Clean TK export by filling the committed blank template; row insertion, dropdown re-add, fills cleared then classification fill applied
- [x] Run log page + `Ekspordi CSV`
- [x] Settings: model, temperature, system prompt with `Taasta vaikimisi`, category list, mapping table, classification fills with colour preview
- [x] Tests per SPEC §21
- [ ] Commit, push, **confirm the Railway deploy works**

---

> **Not covered by tests:** the real Anthropic path (`app/converter/anthropic_client.py`).
> Every test runs the mock converter, so streaming, token accounting and the single
> schema retry are verified only by reading the code until the first run with a key.

## Phase 2 — Part 1 research tooling

Done. Phase 3 can start as soon as Part 1 drafts exist.

- [x] Research copy export (segment ids, uncertain, raw vs final, changed fields)
- [x] Comparison CSV: raw, final, changed fields, flag, note, deleted/added
- [x] Clean export for the raw snapshot, the final version and the manual arm, identical format
- [x] Blinded filenames `TK_<mmr_id>_<6-char code>.xlsx`, workbook metadata stripped
- [x] `Pimehindamise pakett`: shuffled zip + separate key CSV
- [x] `Impordi käsitsi TK (.xlsx)` — parse a filled RKIK template, store as arm A, normalise through the same exporter
- [x] Answer-key upload per conversion: locked artefact, own timestamp, flagged if not earlier than both arms
- [x] `assigned_order`, arm timestamps, 7-day gap, `order_violation`, override recording

---

## Phase 3 — Part 2, three engineers

Done. Code only, as planned: no migration and no model change, because the deployment
database holds study data by now.

- [x] Hinda mode: read-only cells, anonymous reviewer code in session
- [x] `RequirementFlag` keyed `(requirement, reviewer_code)`; each reviewer sees only their own
- [x] Flag UI: empty / `vale` / `vajab muutmist` + optional short note
- [x] `Puuduv nõue` → `MissingNote` per reviewer, never a TK row
- [x] Timer per `(conversion, reviewer_code)`, minutes to one decimal
- [x] `hinda_show_hints` (default true): shows numbered MMR, source links, uncertain highlight; hides `category_source`, `classification_signal`, missing-aspects, run metadata, other reviewers
- [x] Missing-aspects panel: red (MMR mentions, TK does not — labelled `heuristiline`, matching segment stored) vs grey (neither)
- [x] Research export: one line per `(requirement, reviewer)` + missing notes + minutes per reviewer, for inter-rater agreement

> **Not covered by tests:** nothing that the browser does. The flag cell, the missing-note
> form and the timer are exercised over HTTP, which is what the endpoints promise, but the
> HTMX wiring itself — that a change event on the select really posts the note beside it —
> is verified only by reading the templates until Part 2 is run with a real reviewer.

---

## Future studies

- **Hints vs no hints** — does the uncertain highlight plus source links actually help a human
  reviewer find errors faster? Flip `hinda_show_hints` to false for a second condition. Not
  feasible with three engineers; needs a larger panel.
- **Classification accuracy as its own question** — column C is a procurement policy decision,
  so measure it separately from comprehension and report it separately.
- **Mapping table vs model choice** — does the deterministic `(requirement_type,
  procurement_profile)` mapping beat letting the model pick method and stage directly?

---

## Deferred / open

- `class_fill_N` and `class_fill_OP` hex values — unknown until a real filled TK is opened.
- Order overrides are recorded in the `setting` table, keyed per conversion, because
  phase 2 may not migrate the `conversion` table. If per-conversion notes are ever needed
  for anything else, that is the point to add a real column.
- Per-user accounts. Nothing hard-codes a single user, so this is a migration plus a login
  change, not a rewrite.
- Whether `MOTS` needs its own verification mapping column (currently copies `COTS`).
- The 240-minute cap on an abandoned review segment is a guess. It is a data-quality
  guard, not a measurement, and `started_at` / `ended_at` are in the export for anyone who
  wants to re-derive the minutes differently.
- A reviewer's own `Puuduv nõue` can be deleted, a flag can be re-set, and neither keeps a
  history. Part 2 measures the judgement a reviewer arrived at, not how they got there; an
  edit trail would need a table, and phase 3 ships without a migration.
