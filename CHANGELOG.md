# Changelog

## [Unreleased]

## [0.4.1] - 2026-12-05

### Changed
- All test fixtures and examples use synthetic values. The code is
  unchanged from 0.4.0, whose release was withdrawn.

## [0.4.0] - 2026-12-05

### Added
- `MEMO_FORMAT_VERSION` (currently 1): the payee/memo format is documented
  in the README, logged with the plugin version, and pinned by a golden test,
  so a change to it is always a deliberate, versioned one.

### Changed
- The account identity is never guessed: a PDF statement without its own
  IBAN or BIC, or without a statement date, and a CSV export without a valid
  account number, now fail the conversion instead of writing
  `ACCTID UNKNOWN`, an empty `BANKID`, or transactions dated in the current
  year. Periodic depot statements fail with an error instead of producing an
  empty statement.

### Fixed
- The account's own IBAN and BIC are read only from their labelled header
  lines; before, a statement whose header lacked one took the first
  counterparty IBAN or BIC in the transaction details.

## [0.3.0] - 2026-11-21

### Added
- Depot documents are now converted to OFX investment statements
  (`INVSTMTRS`, account = Depotnummer, securities by ISIN):
  Orderabrechnung KAUF/VERKAUF → `BUYSTOCK`/`SELLSTOCK` (bonds too: the
  OFX writer cannot express debt securities), Ertragsgutschrift → `INCOME`/`DIV`, Zinsgutschrift →
  `INCOME`/`INTEREST`, Vorabpauschale → `INVEXPENSE` when tax was debited.
  Both the 2019/2020 and the current order layout are supported.
- Stable FITIDs: orders use the order number; income and taxed
  Vorabpauschale use ISIN + Schlusstag + canonical Bestand (`143` and
  `143,00000` are equal; payouts for separate custody positions stay
  distinct). An order booked with 0,00 EUR yields no transaction, so its
  later `KAUF - KORREKTUR` is the only one.
- Fail-closed checks: the booked total must equal Kurswert ± Stückzins ± fee
  lines (fees are no longer the remainder, so a deducted tax is rejected
  instead of reported as a fee); booking direction must match KAUF/VERKAUF;
  depot number, Bestand and (income/Vorabpauschale) Schlusstag are
  required; non-EUR documents, income booked zulasten, credited
  Vorabpauschale and units/prices beyond 5 decimals are rejected; units ×
  price must match the Kurswert.

### Security
- Numbers are bounded before `Decimal` arithmetic (at most 12 integer and
  8 decimal digits; real documents use 5 and 6), and `decimal` errors become
  `ParseError`, so a crafted document cannot overflow or exhaust memory.
- Security names and WKNs with XML-illegal control characters are rejected
  instead of crashing the OFX writer.
- An 11-digit depot number is rejected instead of being truncated to 10.
- Payout FITIDs use 128 bits of SHA-256 (32 hex characters) instead of 64.

## [0.2.4] - 2026-05-08

### Developer tooling
- Added `build` and `twine` to `[project.optional-dependencies].dev` so
  contributors can `python -m build --sdist --wheel` and `twine upload`
  without an extra `pip install`.
- Refreshed `Makefile`: typo-free `.PHONY:` declarations (the previous
  file said `PHONY:` without the leading dot, so the directive did
  nothing); added a `ruff` target and a `package` target (`python3 -m
  build --sdist --wheel`); dropped stale references to `bin/pytest`
  and `setup.py` (the latter was deleted in the pyproject.toml
  migration). Mirrors the cleanup the upstream paypal-2 maintainer
  applied to that plugin.

## [0.2.3] - 2026-05-04

### Added
- Both PDF and CSV parsers now log the installed plugin version as
  the first INFO line of `parse()`. Lets a user reading the convert
  output confirm which install actually ran, without having to drop
  out and `pip show ofxstatement-consorsbank`. Resolved at runtime
  via `importlib.metadata.version` with a graceful `"unknown"`
  fallback.

## [0.2.2] - 2026-04-12

### Fixed
- Opening balance for PDF statements now read from the authoritative
  `Buchungssaldo alt` / `Buchungssaldo neu` labels on page 1 instead of
  the first `*** Kontostand zum DD.MM. ***` running-day checkpoint.  The
  checkpoint carries the end-of-day balance after that day's transactions,
  so months with activity on the first day produced a wrong start balance
  and tripped ofxstatement's `start + sum(txns) == end` consistency check.
- Statement closing date now read from `Kontostand zum DD.MM.YY` on page 1.

### Added
- Diagnostic guards for silent format-drift failures:
  - Warn when `TXN_ROW_RE` matches zero rows but the document contains lines
    that *look* like transactions (date + signed German amount); the warning
    includes a sample of unmatched lines to aid diagnosis.
  - Warn when the `Buchungssaldo alt` / `Buchungssaldo neu` header labels are
    absent and the parser falls back to running-day checkpoints for the
    start/end balance.
  - Cross-check `start_balance + Σtxns == end_balance` after parsing and emit
    a warning with the diff, pointing at the likely failure sites (row regex,
    amount parsing, or header balances).

## [0.2.1] - 2026-04-11

### Changed
- Unified `_txn_type` and `_csv_txn_type` into a single
  `_match_txn_type(text, type_map)` helper
- Extracted `_parse_german_amount` for shared German-locale number parsing
  between PDF and CSV parsers
- Replaced generic `ValueError` with ofxstatement's framework `ParseError`
  for format-mismatch errors
- Tightened type annotations (`List[tuple]` → `List[Tuple[str, str]]`)
- Added input validation to `_make_iban` for non-digit account numbers
- Narrowed exception clause in `_apply_balances`

### Documentation
- Added ★/○ confirmation markers to the CSV transaction type table in the
  README; 8 `Buchungstext` entries confirmed against real exports
  (Lastschrift, Dauerauftrag, ECHTZEIT EURO-UEBERW., EURO-Überweisung,
  Retouren, Gehalt/Rente, Gebühren, Abschluss), remaining 14 stay
  best-effort (○)
- Updated Caveats section to reference CSV exports

## [0.2.0] - 2026-04-06

### Added
- CSV import: parse semicolon-separated CSV exports from the Consorsbank portal
  (`Umsätze → Export → CSV`), detected automatically by `.csv` file extension
- `ConsorsCSVParser` with full transaction type mapping (`CSV_TXN_TYPE_MAP`),
  ATM detection, IBAN computation from account number, and end balance parsing
- Format validation: clear error messages when a file does not match the
  expected format for its extension (wrong extension, corrupt file, etc.)
- UTF-8 BOM handling: CSV files exported by the portal include a BOM;
  the parser strips it automatically via `utf-8-sig` encoding

### Fixed
- Stable transaction IDs for duplicate CSV rows (same date/amount/memo):
  row index is now included in the hash input to prevent ID collisions
- Homepage URL in `pyproject.toml` corrected to `eduralph/ofxstatement-consorsbank`

## [0.1.0] - 2026-04-01

### Added
- Initial release: PDF statement parser for Girokonto, Tagesgeldkonto, and
  Verrechnungskonto statements
- Transaction type mapping for all known Consorsbank PDF keywords
- ATM cash withdrawal detection via BLZ format, VISA…SB, SB terminal, and
  bank-name payee heuristics
- Stable transaction IDs (SHA-256 of date/amount/PNNr/memo)
- Balance checkpoint parsing (start/end balance and dates)
- Depot statement detection with clear warning (not supported)
