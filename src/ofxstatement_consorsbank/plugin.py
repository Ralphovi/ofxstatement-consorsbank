# ofxstatement-consorsbank - Consorsbank PDF statement plugin for ofxstatement
# Copyright (C) 2026  Eduard Ralph
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""
Consorsbank (BNP Paribas Germany) statement parser for ofxstatement.

Supports two input formats:
  PDF  – standard statement PDF exported from the Consorsbank portal
  CSV  – semicolon-separated CSV export from the Consorsbank portal

File format is detected automatically from the file extension.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal, InvalidOperation

import pdfplumber
from ofxstatement.exceptions import ParseError
from ofxstatement.parser import StatementParser
from ofxstatement.plugin import Plugin
from ofxstatement.statement import Statement, StatementLine

from ofxstatement_consorsbank import MEMO_FORMAT_VERSION, plugin_version
from ofxstatement_consorsbank.depot import (
    PERIODIC_DEPOT_RE,
    DepotDocument,
    detect_depot_document,
)

logger = logging.getLogger(__name__)

# ── Regex patterns ─────────────────────────────────────────────────────────────

# Full transaction row: description  DD.MM.  PNNr  DD.MM.  amount(+/-)
# The amount at end-of-line is the reliable anchor; the description can be
# separated from the date by any whitespace (pdfplumber column gap varies).
TXN_ROW_RE = re.compile(
    r"^(.+?)\s+"  # Verwendungszweck (lazy – stops at first date)
    r"(\d{2}\.\d{2}\.)\s+"  # booking date DD.MM.
    r"(\d+)\s+"  # PNNr
    r"(\d{2}\.\d{2}\.)\s+"  # value date (Wert) DD.MM.
    r"([\d.]+,\d{2}[+\-])"  # amount with sign suffix
    r"\s*$"
)

# Balance checkpoint: *** Kontostand zum DD.MM.[YY] *** amount
BALANCE_RE = re.compile(
    r"\*{3}\s*Kontostand\s+zum\s+"
    r"(\d{2}\.\d{2}\.(?:\d{2,4})?)"
    r"\s*\*{3}\s*"
    r"([\d.]+,\d{2}[+\-])"
)

# Header balances: "Buchungssaldo alt/neu" (opening/closing) labels on page 1.
# In older PDFs the label has a space ("Buchungssaldo alt"); in newer PDFs the
# pdfplumber extract concatenates it ("Buchungssaldoalt").  The amount either
# follows on the same line or on the next non-empty line.
BUCHUNGSSALDO_RE = re.compile(
    r"^Buchungssaldo\s*(alt|neu)\s*(?:([\d.]+,\d{2}[+\-]))?\s*$",
    re.IGNORECASE,
)
AMOUNT_ONLY_RE = re.compile(r"^([\d.]+,\d{2}[+\-])\s*$")

# "Kontostand zum DD.MM.YY" line on page 1 carries the statement closing date.
# Distinct from the BALANCE_RE checkpoints which appear inside the body.
HEADER_CLOSING_DATE_RE = re.compile(
    r"Kontostand\s*zum\s*(\d{2})\.(\d{2})\.(\d{4}|\d{2})(?!\d)"
)

# A transaction row's dates carry no year ("DD.MM."); header dates do
YEARLESS_DATE_RE = re.compile(r"\b\d{2}\.\d{2}\.(?!\d)")

# The header's own balance lines, which end like a transaction row
HEADER_BALANCE_LINE_RE = re.compile(
    r"\s*(?:Buchungssaldo|Kontostand\s*zum)", re.IGNORECASE
)

# The labelled statement date ("Datum DD.MM.YY"), preferred over any other
STMT_DATUM_RE = re.compile(r"\bDatum[:\s]+(\d{2})\.(\d{2})\.(\d{4}|\d{2})(?!\d)")


# The account's own IBAN and BIC: only on their labelled header lines. A
# counterparty's IBAN and BIC appear unlabelled in transaction details
# ("<BIC> IBAN"), so an unanchored search would take a counterparty's when the
# header lacks one.
# IBAN (DE + 20 digits, possibly space-separated)
IBAN_RE = re.compile(r"\bIBAN[:\s]+(DE\d{2}(?:\s?\d{4}){4}\s?\d{2})\b")

# BIC (4 letters + DE + 2 alphanum + optional 3 alphanum)
BIC_RE = re.compile(r"\bBIC[:\s]+([A-Z]{4}DE[A-Z0-9]{2}(?:[A-Z0-9]{3})?)\b")

# Kontotyp line
KONTO_TYPE_RE = re.compile(r"Kontotyp[:\s]+(\S+)", re.IGNORECASE)

# Repeating page header – skip these lines
PAGE_HDR_RE = re.compile(r"^Kontoauszug\s+\d+\s+Konto-Nr\.")

# Column-header row – skip these lines
COL_HDR_RE = re.compile(r"Text/Verwendungszweck")

# ATM cash withdrawal indicators in LASTSCHRIFT continuation lines:
#   BLZ counterparty format  < 760 300 80 >   (digits with spaces, never a BIC)
#   VISA card ATM reference  VISA00000001SB   (SB suffix = Selbstbedienung)
#   ATM terminal number      SB 30 / SB 4     (bank name + SB <terminal-nr>)
ATM_INDICATOR_RE = re.compile(
    r"VISA\d+SB\b"  # VISA card, SB suffix
    r"|<\s*\d{3}\s+\d{3}\s+\d{2}\s*>"  # BLZ counterparty < 760 300 80 >
    r"|\bSB\s+\d+\b"  # ATM terminal: SB 30, SB 4, …
)

# For PNNr 8999 transactions where the payee is a bank (ATM withdrawal),
# not a merchant (POS purchase).  Word-boundary-anchored to avoid false matches
# like "PIGGYBANK".  Only applied when pnnr == "8999".
BANK_PAYEE_RE = re.compile(
    r"\b(BANK|SPARKASSE|RAIFFEISEN|VOLKSBANK|SPARDA|KASSE)\b", re.IGNORECASE
)

# Loose "looks like a transaction row" pattern used only to detect silent
# breakage of TXN_ROW_RE: a line that contains a DD.MM. date and ends with a
# signed German amount.  If many of these exist but TXN_ROW_RE matched none,
# the row layout has drifted and the strict regex needs updating.
CANDIDATE_TXN_RE = re.compile(r"\d{2}\.\d{2}\..*[\d.]+,\d{2}[+\-]\s*$")

# ── OFX transaction type mapping ───────────────────────────────────────────────

# Maps the start of the Verwendungszweck text to an OFX ttype string.
#
# Entries marked ★ are confirmed against real statements (2016–2026).
# Entries marked ○ are best-effort additions for keywords not yet observed
# in the wild — if you encounter a misclassified transaction please open an
# issue at https://github.com/eduralph/ofxstatement-consorsbank/issues
TXN_TYPE_MAP: list[tuple[str, str]] = [
    # ── Direct debits / transfers ──────────────────────────────────────────
    ("LASTSCHRIFT", "DIRECTDEBIT"),  # ★ direct debit / card via LASTSCHRIFT
    ("RUECKLASTSCHRIFT", "DIRECTDEBIT"),  # ○ returned / bounced direct debit
    ("EURO-UEBERW.", "XFER"),  # ★ SEPA credit transfer
    ("ECHTZEITUEBERW.", "XFER"),  # ○ instant payment (SCT Inst)
    ("SEPA-UEBERW.", "XFER"),  # ○ SEPA transfer (alternate label)
    ("ONLINE-UEBERW.", "XFER"),  # ○ online banking transfer (older label)
    ("UEBERWEISUNG", "XFER"),  # ★ wire transfer (older label)
    ("RUECKUEW", "XFER"),  # ★ Rücküberweisung – return of transfer
    # ── Card payments ──────────────────────────────────────────────────────
    ("GIROCARD", "POS"),  # ★ debit card payment
    ("VISA", "POS"),  # ★ VISA card transaction
    # ── Standing orders ────────────────────────────────────────────────────
    ("DAUERAUFTRAG", "REPEATPMT"),  # ★ standing order (debit)
    ("D-LASTSCHRIFT", "REPEATPMT"),  # ★ standing order debit
    ("D-GUTSCHRIFT", "XFER"),  # ★ standing order credit
    # ── Salary / income ────────────────────────────────────────────────────
    ("GEHALT/RENTE", "DIRECTDEP"),  # ★ salary or pension
    ("BEZUEGE", "DIRECTDEP"),  # ★ salary / benefits (older label)
    # ── Fees and charges ───────────────────────────────────────────────────
    ("GEBUEHREN", "SRVCHG"),  # ★ bank fees
    ("ENTGELT", "SRVCHG"),  # ★ charges
    ("DEPOTGEBUEHREN", "SRVCHG"),  # ○ custody / depot fees
    ("PROVISION", "SRVCHG"),  # ○ brokerage commission
    # ── Credits and reversals ──────────────────────────────────────────────
    ("RETOUREN", "CREDIT"),  # ★ returned goods / refund
    ("STORNO", "CREDIT"),  # ★ reversal (direction from amount sign)
    ("GUTSCHRIFT", "CREDIT"),  # ★ general credit
    # ── Cash ───────────────────────────────────────────────────────────────
    ("BARGELDAUSZ.", "ATM"),  # ○ ATM cash withdrawal
    ("BARAUSZAHLUNG", "ATM"),  # ○ ATM cash withdrawal (alternate label)
    ("BAREINZAHLUNG", "DEP"),  # ○ cash deposit at counter
    ("EINZAHLUNG", "DEP"),  # ○ cash deposit (alternate label)
    # ── Internal transfers ─────────────────────────────────────────────────
    ("UMBUCHUNG", "XFER"),  # ★ internal reclassification / transfer
    # ── Interest and dividends ─────────────────────────────────────────────
    ("ABSCHLUSS", "INT"),  # ★ quarterly settlement (interest / Dispo fees on Girokonto)
    ("SOLLZINSEN", "INT"),  # ○ overdraft (Dispo) interest (alternate label)
    ("KONTOKORRENTZINS", "INT"),  # ○ current account interest settlement
    ("ZINS/DIVID.", "DIV"),  # ★ dividend / interest (Verrechnungskonto)
    ("ZINSEN", "INT"),  # ★ interest
    ("KUPON", "INT"),  # ○ bond coupon payment
    # ── Securities (Verrechnungskonto) ─────────────────────────────────────
    ("EFFEKTEN", "DEBIT"),  # ★ securities purchase
    ("WERTPAPIERKAUF", "DEBIT"),  # ○ securities purchase (alternate label)
    ("WERTPAPIERVERKAUF", "CREDIT"),  # ○ securities sale proceeds
    ("TILGUNG", "CREDIT"),  # ○ bond redemption
]


def _match_txn_type(text: str, type_map: list[tuple[str, str]]) -> str:
    """Match transaction text against a type map using case-insensitive prefix matching."""
    upper = text.upper()
    for prefix, ttype in type_map:
        if upper.startswith(prefix.upper()):
            return ttype
    return "OTHER"


# ── Consorsbank account constants ─────────────────────────────────────────────

CONSORSBANK_BLZ = "76030080"
CONSORSBANK_BIC = "CSDBDE71XXX"

# ── CSV transaction type map ───────────────────────────────────────────────────
#
# Maps the Buchungstext column from the CSV export to OFX ttype.
# Labels differ from the PDF keywords (German full text vs. uppercase abbreviations).

CSV_TXN_TYPE_MAP: list[tuple[str, str]] = [
    ("Lastschrift", "DIRECTDEBIT"),  # direct debit / card via Lastschrift
    ("Dauerauftrag", "REPEATPMT"),  # standing order
    ("D-Lastschrift", "REPEATPMT"),  # standing order debit (alternate)
    ("D-Gutschrift", "XFER"),  # standing order credit
    ("ECHTZEIT EURO-UEBERW.", "XFER"),  # instant payment (SCT Inst)
    ("EURO-Überweisung", "XFER"),  # SEPA credit transfer
    ("SEPA-Überweisung", "XFER"),  # SEPA transfer (alternate label)
    ("Überweisung", "XFER"),  # wire transfer
    ("Gutschrift", "CREDIT"),  # general credit
    ("Retouren", "CREDIT"),  # returned goods / refund
    ("Storno", "CREDIT"),  # reversal
    ("Gehalt/Rente", "DIRECTDEP"),  # salary or pension
    ("Bezüge", "DIRECTDEP"),  # salary / benefits (alternate)
    ("Gebühren", "SRVCHG"),  # bank fees
    ("Entgelt", "SRVCHG"),  # charges / fees (alternate)
    ("Abschluss", "INT"),  # quarterly settlement / interest
    ("Zinsen", "INT"),  # interest
    ("Zins/Divid.", "DIV"),  # dividend / interest
    ("Effekten", "DEBIT"),  # securities purchase
    ("Umbuchung", "XFER"),  # internal transfer
    ("Barauszahlung", "ATM"),  # cash withdrawal
    ("Bareinzahlung", "DEP"),  # cash deposit
]


def _parse_german_amount(raw: str) -> Decimal:
    """Normalise a German-locale number string (dot=thousands, comma=decimal).

    Returns the absolute Decimal value — callers handle the sign.
    """
    return Decimal(raw.replace(".", "").replace(",", "."))


# ── Amount / date helpers ──────────────────────────────────────────────────────


def _parse_amount(raw: str) -> Decimal:
    """Parse German-locale amount string, e.g. '1.234,56-' → Decimal('-1234.56')."""
    sign = Decimal(1) if raw.endswith("+") else Decimal(-1)
    return sign * _parse_german_amount(raw[:-1])


def _parse_csv_amount(raw: str) -> Decimal:
    """Parse CSV amount with leading sign, e.g. '-272,50' or '2.838,23'."""
    raw = raw.strip()
    if raw.startswith("-"):
        sign, raw = Decimal(-1), raw[1:]
    else:
        sign = Decimal(1)
    return sign * _parse_german_amount(raw)


def _make_iban(account_number: str) -> str:
    """Compute German IBAN for a Consorsbank account number."""
    ktnr = account_number.strip().zfill(10)
    if not ktnr.isdigit():
        raise ValueError(
            f"Account number must contain only digits, got {account_number!r}"
        )
    bban = CONSORSBANK_BLZ + ktnr  # 18 digits
    # Append country code as digits (DE=1314) with 00 placeholder check digits
    remainder = int(bban + "131400") % 97
    check = 98 - remainder
    return f"DE{check:02d}{bban}"


def _valid_date(m: re.Match[str] | None) -> datetime | None:
    """The DD.MM.YY(YY) date of a match, or None if there is none or it is invalid."""
    if m is None:
        return None
    year = int(m.group(3))
    try:
        return datetime(
            year + 2000 if year < 100 else year, int(m.group(2)), int(m.group(1))
        )
    except ValueError:
        return None


def _statement_date(text: str) -> datetime | None:
    """The statement date: the labelled "Datum", else the "Kontostand zum" date.

    Only these fields date the statement; any other date in the header (a
    contract date, say) does not. "Datum" wins because the closing date may
    lie in the previous year.
    """
    for regex in (STMT_DATUM_RE, HEADER_CLOSING_DATE_RE):
        for m in regex.finditer(text):
            if (date := _valid_date(m)) is not None:
                return date
    return None


def _page_header(page_lines: list[str]) -> list[str]:
    """The lines of a page above its transaction table.

    The table starts at the first column heading, transaction row or balance
    checkpoint, whichever comes first, so a heading lost in extraction (or a
    memo that quotes one) never moves the boundary below a transaction's
    details. A page with none of them holds no transaction details and is
    header throughout.
    """
    for i, line in enumerate(page_lines):
        heading = COL_HDR_RE.search(line)
        if heading and line[: heading.start()].strip():
            # Header text extracted onto the heading's line stays header.
            return [*page_lines[:i], line[: heading.start()]]
        if (
            heading
            or TXN_ROW_RE.match(line.strip())
            or BALANCE_RE.search(line)
            # A row whose layout drifted from TXN_ROW_RE; the header's own
            # balance lines ("Kontostand zum", "Buchungssaldo") are not rows.
            # Any row, even one whose layout drifted or whose amount wrapped
            # onto the next line, carries a yearless booking date; header
            # dates carry a year.
            or (
                YEARLESS_DATE_RE.search(line) and not HEADER_BALANCE_LINE_RE.match(line)
            )
        ):
            return page_lines[:i]
    return page_lines


def _make_id(date: datetime, amount: Decimal, memo: str, ref: str) -> str:
    """Stable 16-hex-char transaction ID derived from key fields."""
    raw = f"{date.isoformat()}|{amount}|{ref}|{memo}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _parse_date(ddmm: str, stmt_year: int, stmt_month: int) -> datetime:
    """
    Convert 'DD.MM.' to a datetime, inferring the year.

    Transactions with month > stmt_month belong to the previous year
    (e.g. December entries that appear at the top of a January statement).
    """
    parts = ddmm.rstrip(".").split(".")
    day, month = int(parts[0]), int(parts[1])
    year = stmt_year if month <= stmt_month else stmt_year - 1
    return datetime(year, month, day)


# ── Plugin ─────────────────────────────────────────────────────────────────────


class ConsorsPlugin(Plugin):
    """Consorsbank (BNP Paribas) statement plugin — supports PDF and CSV"""

    def get_parser(self, filename: str) -> StatementParser:
        if filename.lower().endswith(".csv"):
            return ConsorsCSVParser(filename)
        return ConsorsParser(filename)


# ── Parser ─────────────────────────────────────────────────────────────────────


class ConsorsParser(StatementParser[str]):
    """Parse Consorsbank PDF bank statements into OFX."""

    fin: str
    iban: str
    bic: str
    account_type: str  # 'CHECKING' | 'SAVINGS'
    stmt_year: int
    stmt_month: int

    def __init__(self, filename: str) -> None:
        super().__init__()
        self.fin = filename
        self.iban = ""
        self.bic = ""
        self.account_type = "CHECKING"
        self.stmt_year = 0
        self.stmt_month = 0

    # ── Public API ─────────────────────────────────────────────────────────────

    def parse(self) -> Statement:
        # Version line first so the user reading the convert output can
        # confirm which install of the plugin actually ran (helps when
        # several checkouts / pip / pipx installs coexist).
        logger.info(
            "ofxstatement-consorsbank version %s (memo format %d)",
            plugin_version(),
            MEMO_FORMAT_VERSION,
        )
        logger.info("Parsing %s", self.fin)
        all_lines: list[str] = []
        # Each page's header: its lines above the column header. The account's
        # identity and the statement date are read only from these, never
        # from transaction details.
        page_headers: list[str] = []
        try:
            pdf_cm = pdfplumber.open(self.fin)
        except Exception as exc:
            raise ParseError(
                0,
                f"{self.fin!r} could not be opened as a PDF. "
                "If this is a CSV export, rename it to .csv.",
            ) from exc
        with pdf_cm as pdf:
            n_pages = len(pdf.pages)
            for i, page in enumerate(pdf.pages, 1):
                text = page.extract_text() or ""
                page_lines = text.splitlines()
                logger.debug("  Page %d/%d: %d lines", i, n_pages, len(page_lines))
                all_lines.extend(page_lines)
                # The first page carries the full header; later pages may open
                # with wrapped transaction details, so they are not read.
                if i == 1:
                    page_headers.append("\n".join(_page_header(page_lines)))
        logger.info("PDF: %d page(s), %d lines total", n_pages, len(all_lines))

        depot_kind = detect_depot_document(all_lines)
        if depot_kind:
            logger.info("Detected depot document: %s", depot_kind)
            stmt = DepotDocument(all_lines, self.fin).parse(depot_kind)
            self.statement = stmt
            logger.info("Done: %d investment transaction(s)", len(stmt.invest_lines))
            return stmt

        self._parse_header(page_headers)

        stmt = Statement(
            account_id=self.iban,
            bank_id=self.bic,
            currency="EUR",
            account_type=self.account_type,
        )
        self.statement = stmt

        for sl in self._parse_transactions(all_lines):
            stmt.lines.append(sl)

        self._apply_balances(stmt, all_lines)
        self._sanity_check(stmt)

        logger.info(
            "Done: %d transaction(s), account_type=%s, statement=%02d/%d",
            len(stmt.lines),
            self.account_type,
            self.stmt_month,
            self.stmt_year,
        )
        return stmt

    # ── Post-parse sanity checks ───────────────────────────────────────────────

    def _sanity_check(self, stmt: Statement) -> None:
        """Emit warnings for the two silent-failure modes we care about:
        transaction-row regex drift and balance inconsistency."""
        # 1. Row-regex drift: no transactions parsed but lines looked like rows.
        candidates = getattr(self, "_unmatched_candidates", [])
        if not stmt.lines and candidates:
            sample = candidates[:3]
            logger.warning(
                "Parsed 0 transactions but found %d line(s) that look like "
                "transaction rows — TXN_ROW_RE may be out of date. "
                "Sample unmatched line(s): %s",
                len(candidates),
                " | ".join(repr(s[:100]) for s in sample),
            )

        # 2. Consistency: start + sum(amounts) should equal end.  ofxstatement
        # itself raises on this, but surfacing it ourselves gives the user a
        # clearer hint about which piece of the parser to suspect.
        if stmt.start_balance is not None and stmt.end_balance is not None:
            total = sum(
                (line.amount for line in stmt.lines if line.amount is not None),
                Decimal(0),
            )
            expected_end = stmt.start_balance + total
            diff = stmt.end_balance - expected_end
            if abs(diff) > Decimal("0.005"):
                logger.warning(
                    "Balance check failed: start=%s + sum(%d txns)=%s = %s, "
                    "but parsed end=%s (diff=%s). Likely causes: a missing "
                    "transaction (TXN_ROW_RE), a misread amount, or a wrong "
                    "start/end balance (BUCHUNGSSALDO_RE).",
                    stmt.start_balance,
                    len(stmt.lines),
                    total,
                    expected_end,
                    stmt.end_balance,
                    diff,
                )

    # Required by base class; not used because we override parse() entirely.
    def split_records(self) -> Iterator[str]:
        return iter([])

    def parse_record(self, _: str) -> StatementLine | None:  # required by base class
        return None

    # ── Balance population ─────────────────────────────────────────────────────

    def _apply_balances(self, stmt: Statement, lines: list[str]) -> None:
        """Set start/end balance and dates on the statement.

        Prefers the authoritative "Buchungssaldo alt/neu" labels on page 1 for
        the opening and closing balances.  Falls back to "*** Kontostand zum ***"
        running-day checkpoints only when the header labels are absent — those
        checkpoints carry end-of-day balances, not the true opening balance.
        """
        # Header balances: find "Buchungssaldo alt/neu" with amount on the same
        # line or on the next non-empty line.
        header_balances: dict = {}
        for i, line in enumerate(lines):
            m = BUCHUNGSSALDO_RE.match(line.strip())
            if not m:
                continue
            key = m.group(1).lower()
            amount_str: str | None = m.group(2)
            if not amount_str:
                for j in range(i + 1, min(i + 4, len(lines))):
                    am = AMOUNT_ONLY_RE.match(lines[j].strip())
                    if am:
                        amount_str = am.group(1)
                        break
            if amount_str:
                try:
                    header_balances[key] = _parse_amount(amount_str)
                except InvalidOperation:
                    pass

        # Closing date: "Kontostand zum DD.MM.YY" on page 1.
        closing_date = None
        for line in lines:
            m = HEADER_CLOSING_DATE_RE.search(line)
            if m:
                try:
                    closing_date = _parse_date(
                        f"{m.group(1)}.{m.group(2)}.{m.group(3)}",
                        self.stmt_year,
                        self.stmt_month,
                    )
                    break
                except ValueError:
                    pass

        # Running-day checkpoints as fallback / opening-date inference.
        checkpoints = []
        for line in lines:
            m = BALANCE_RE.search(line)
            if m:
                try:
                    date = _parse_date(m.group(1), self.stmt_year, self.stmt_month)
                    amount = _parse_amount(m.group(2))
                    checkpoints.append((date, amount))
                except (ValueError, InvalidOperation):
                    pass
        checkpoints.sort(key=lambda x: x[0])

        if "alt" in header_balances:
            stmt.start_balance = header_balances["alt"]
        elif checkpoints:
            stmt.start_balance = checkpoints[0][1]
            logger.warning(
                "Opening balance 'Buchungssaldo alt' not found on page 1 — "
                "falling back to first '*** Kontostand zum ***' checkpoint "
                "(%s). This is the end-of-day balance after day-1 transactions, "
                "not the statement opening balance, and will likely trip the "
                "start+sum==end consistency check. If this statement format is "
                "new, BUCHUNGSSALDO_RE needs updating.",
                stmt.start_balance,
            )

        if "neu" in header_balances:
            stmt.end_balance = header_balances["neu"]
        elif checkpoints:
            stmt.end_balance = checkpoints[-1][1]
            logger.warning(
                "Closing balance 'Buchungssaldo neu' not found on page 1 — "
                "falling back to last '*** Kontostand zum ***' checkpoint."
            )

        if checkpoints:
            stmt.start_date = checkpoints[0][0]
        stmt.end_date = closing_date or (checkpoints[-1][0] if checkpoints else None)

        if stmt.start_date and stmt.end_date:
            logger.debug(
                "Balances: start=%s end=%s",
                stmt.start_date.strftime("%d.%m.%Y"),
                stmt.end_date.strftime("%d.%m.%Y"),
            )

    # ── Header parsing ─────────────────────────────────────────────────────────

    def _parse_header(self, pages: list[str]) -> None:
        """Read IBAN, BIC, account type and statement date from the header.

        ``pages`` are the page headers only (``_page_header``), never
        transaction details, so a counterparty's labelled IBAN or BIC, or a
        date in a memo, cannot be taken for the account's. Each page's header
        is searched as one text, so a label and its value split across lines
        still match, but no match spans two pages.
        """

        def first(regex: re.Pattern[str]) -> re.Match[str] | None:
            return next((m for page in pages if (m := regex.search(page))), None)

        text = "\n".join(pages)

        # The account identity and the statement date are never guessed: a
        # statement without them would be written under a made-up account or
        # with transactions in the wrong year.
        # The title, not a mention: a header line that begins with it.
        if any(
            PERIODIC_DEPOT_RE.match(re.sub(r"\s+", "", line).upper())
            for line in text.splitlines()
        ):
            raise ParseError(
                0,
                f"{self.fin!r} appears to be a periodic depot statement "
                "(Quartalsdepotauszug / Jahresdepotauszug), which this plugin "
                "does not support. Only Konto statements (Girokonto, "
                "Tagesgeldkonto, Verrechnungskonto) and depot transaction "
                "documents are converted.",
            )

        m = first(IBAN_RE)
        if not m:
            raise ParseError(
                0, f"{self.fin!r}: the account's IBAN was not found ('IBAN ...' line)."
            )
        self.iban = re.sub(r"\s+", "", m.group(1))
        logger.debug("IBAN found: %s…%s", self.iban[:4], self.iban[-4:])

        m = first(BIC_RE)
        if not m:
            raise ParseError(
                0, f"{self.fin!r}: the account's BIC was not found ('BIC ...' line)."
            )
        self.bic = m.group(1)
        logger.debug("BIC found: %s", self.bic)

        date = next((d for page in pages if (d := _statement_date(page))), None)
        if date is None:
            raise ParseError(
                0, f"{self.fin!r}: the statement date was not found in the header."
            )
        self.stmt_year, self.stmt_month = date.year, date.month
        logger.debug("Statement date: month=%02d year=%d", date.month, date.year)

        m = first(KONTO_TYPE_RE)
        if m:
            kt = m.group(1).lower()
            if "tagesgeld" in kt:
                self.account_type = "SAVINGS"
            elif "verrechnungskonto" in kt:
                self.account_type = "MONEYMRKT"
            else:
                self.account_type = "CHECKING"
            logger.debug("Kontotyp: %r → %s", m.group(1), self.account_type)

    # ── Transaction parsing ────────────────────────────────────────────────────

    def _parse_transactions(self, lines: list[str]) -> Iterator[StatementLine]:
        """
        Walk all lines using a simple state machine.

        A *transaction block* starts on a line that matches TXN_ROW_RE and
        continues until the next such line, a page-header, or a balance
        checkpoint.  The block is then handed to _emit() for conversion.
        """
        current_block: list[str] = []
        txn_count = 0
        self._unmatched_candidates: list[str] = []

        for line_num, raw_line in enumerate(lines, 1):
            line = raw_line.rstrip()

            # ── Lines to discard ──────────────────────────────────────────────
            if not line:
                continue
            if PAGE_HDR_RE.match(line):
                yield from self._flush(current_block)
                current_block = []
                logger.debug("Line %d: page header — flushed block", line_num)
                continue
            if COL_HDR_RE.search(line):
                yield from self._flush(current_block)
                current_block = []
                logger.debug("Line %d: column header — flushed block", line_num)
                continue

            # ── Balance checkpoint ────────────────────────────────────────────
            m = BALANCE_RE.search(line)
            if m:
                yield from self._flush(current_block)
                current_block = []
                logger.debug("Line %d: balance checkpoint %s", line_num, m.group(1))
                continue

            # ── New transaction row? ──────────────────────────────────────────
            m_txn = TXN_ROW_RE.match(line)
            if m_txn:
                yield from self._flush(current_block)
                txn_count += 1
                current_block = [line]
                keyword = m_txn.group(1).split()[0]
                sign = "+" if m_txn.group(5).endswith("+") else "-"
                logger.debug(
                    "Line %d: txn #%d — keyword=%r date=%s PNNr=%s sign=%s",
                    line_num,
                    txn_count,
                    keyword,
                    m_txn.group(2),
                    m_txn.group(3),
                    sign,
                )
            elif current_block:
                # Continuation line belonging to the current transaction
                current_block.append(line)
                logger.debug(
                    "Line %d: continuation (block now %d lines)",
                    line_num,
                    len(current_block),
                )
            else:
                # Preamble / header material before the first transaction.
                # If the line looks like a transaction row (date + signed amount)
                # but wasn't matched by TXN_ROW_RE, remember it — if we end with
                # txn_count == 0, this is evidence the strict regex has drifted.
                if CANDIDATE_TXN_RE.search(line):
                    self._unmatched_candidates.append(line)
                logger.debug(
                    "Line %d: skipped (pre-transaction, len=%d)", line_num, len(line)
                )

        yield from self._flush(current_block)

    def _flush(self, block: list[str]) -> Iterator[StatementLine]:
        if block:
            sl = self._emit(block)
            if sl is not None:
                yield sl

    def _emit(self, block: list[str]) -> StatementLine | None:
        """Convert a raw transaction block to a StatementLine."""
        if not block:
            return None

        m = TXN_ROW_RE.match(block[0])
        if not m:
            # Should not happen: the block was opened because TXN_ROW_RE matched.
            # If it fires, the regex or the block-assembly logic has a bug.
            logger.warning(
                "Unexpected: block first line no longer matches TXN_ROW_RE "
                "(block_lines=%d, first_line_len=%d) — transaction skipped",
                len(block),
                len(block[0]),
            )
            return None

        desc_text = m.group(1).strip()
        booking_str = m.group(2)  # DD.MM.
        pnnr = m.group(3)
        wert_str = m.group(4)  # DD.MM. (value date)
        amount_str = m.group(5)

        try:
            amount = _parse_amount(amount_str)
        except InvalidOperation:
            # Mask all digits so no amount value is exposed.
            masked = re.sub(r"\d", "X", amount_str)
            logger.warning(
                "Amount parse failed: masked_raw=%r len=%d — "
                "expected German-locale format e.g. X.XXX,XX+ — transaction skipped",
                masked,
                len(amount_str),
            )
            return None

        try:
            date = _parse_date(booking_str, self.stmt_year, self.stmt_month)
            date_user = _parse_date(wert_str, self.stmt_year, self.stmt_month)
        except ValueError as exc:
            # booking_str / wert_str are DD.MM. — safe to log (no personal data).
            logger.warning(
                "Date parse failed: booking=%r value=%r inferred_year=%d — %s "
                "— transaction skipped",
                booking_str,
                wert_str,
                self.stmt_year,
                exc,
            )
            return None

        ttype = _match_txn_type(desc_text, TXN_TYPE_MAP)
        keyword = desc_text.split()[0]

        # PNNr 8999 = VISA card transaction processed as LASTSCHRIFT
        # Override the generic DIRECTDEBIT type to POS for card purchases.
        if pnnr == "8999" and ttype == "DIRECTDEBIT":
            ttype = "POS"
            logger.debug("PNNr 8999 on %s: DIRECTDEBIT → POS", date.strftime("%d.%m"))

        if ttype == "OTHER":
            logger.warning(
                "Unknown transaction type: keyword=%r date=%s — add to TXN_TYPE_MAP?",
                keyword,
                date.strftime("%d.%m.%Y"),
            )
        else:
            logger.debug(
                "Type: keyword=%r → %s (date=%s)",
                keyword,
                ttype,
                date.strftime("%d.%m"),
            )

        if date != date_user:
            logger.debug(
                "Value date differs: booked=%s valued=%s",
                date.strftime("%d.%m"),
                date_user.strftime("%d.%m"),
            )

        # ── Build memo and payee from all lines ───────────────────────────────
        cont_lines = [ln.strip() for ln in block[1:] if ln.strip()]
        logger.debug(
            "Block %s: %d continuation line(s)", date.strftime("%d.%m"), len(cont_lines)
        )

        # ATM cash withdrawal detection.  Two flavours:
        #
        # 1. LASTSCHRIFT (non-8999): BLZ counterparty / VISA...SB / SB terminal
        #    → ttype is still DIRECTDEBIT at this point.
        # 2. LASTSCHRIFT PNNr 8999 (already flipped to POS): bank-name payee
        #    (VR BANK …, SPARKASSE …) rather than a merchant.
        #
        # Both are checked here, after cont_lines is available.
        if ttype in ("DIRECTDEBIT", "POS"):
            atm = any(ATM_INDICATOR_RE.search(ln) for ln in cont_lines)
            if not atm and ttype == "POS" and cont_lines:
                atm = bool(BANK_PAYEE_RE.search(cont_lines[0]))
            if atm:
                prev = ttype
                ttype = "ATM"
                logger.debug(
                    "ATM detected on %s: %s → ATM", date.strftime("%d.%m"), prev
                )

        # Payee: "KEYWORD – Counterparty name" so each row is uniquely
        # identifiable in GnuCash's single-line register view even when
        # multiple transactions share the same counterparty on the same date.
        counterparty = cont_lines[0] if cont_lines else ""
        payee = f"{desc_text} – {counterparty}" if counterparty else desc_text

        memo_parts = cont_lines[1:]
        memo = " | ".join(memo_parts)

        sl = StatementLine(
            id=None,
            date=date,
            memo=memo,
            amount=amount,
        )
        sl.date_user = date_user
        sl.trntype = ttype
        sl.payee = payee
        sl.id = _make_id(date, amount, memo, pnnr)

        return sl


# ── CSV Parser ─────────────────────────────────────────────────────────────────


class ConsorsCSVParser(StatementParser[str]):
    """Parse Consorsbank CSV export (semicolon-separated) into OFX.

    CSV column layout (row 6+):
        Buchung ; Valuta ; Sender/Empfänger ; IBAN ; BIC ;
        Buchungstext ; Verwendungszweck ; Betrag ; Währung
    """

    fin: str

    def __init__(self, filename: str) -> None:
        super().__init__()
        self.fin = filename

    def parse(self) -> Statement:
        # Version line first so the user reading the convert output can
        # confirm which install of the plugin actually ran (helps when
        # several checkouts / pip / pipx installs coexist).
        logger.info(
            "ofxstatement-consorsbank version %s (memo format %d)",
            plugin_version(),
            MEMO_FORMAT_VERSION,
        )
        logger.info("Parsing CSV %s", self.fin)
        # utf-8-sig strips the UTF-8 BOM that Consorsbank prepends to CSV exports
        with open(self.fin, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()

        if not lines or not lines[0].startswith("Konto;"):
            raise ParseError(
                0,
                f"{self.fin!r} does not look like a Consorsbank CSV export "
                "(expected first line to start with 'Konto;'). "
                "If this is a PDF, rename it to .pdf.",
            )

        # Row 1: account number ; holder ; export date
        account_number = lines[1].split(";")[0].strip() if len(lines) > 1 else ""
        if not account_number:
            raise ParseError(
                0, f"{self.fin!r}: no account number in the second line of the export."
            )
        if not re.fullmatch(r"[0-9]{1,10}", account_number):
            raise ParseError(
                0,
                f"{self.fin!r}: the account number must be 1 to 10 digits, "
                f"got {len(account_number)} character(s).",
            )
        iban = _make_iban(account_number)
        masked = iban[:4] + "…" + iban[-4:] if len(iban) > 8 else iban
        logger.debug("CSV: IBAN %s", masked)

        # Row 4: balance ; currency ; date ; ...
        end_balance: Decimal | None = None
        end_date: datetime | None = None
        if len(lines) > 4:
            parts = lines[4].split(";")
            try:
                end_balance = _parse_csv_amount(parts[0])
                end_date = datetime.strptime(parts[2].strip(), "%d.%m.%Y")
            except (ValueError, InvalidOperation):
                pass

        stmt = Statement(
            account_id=iban,
            bank_id=CONSORSBANK_BIC,
            currency="EUR",
            account_type="CHECKING",
        )
        stmt.end_balance = end_balance
        stmt.end_date = end_date

        # Rows 6+: transactions (row index passed to break ID ties for duplicate rows)
        for row_idx, raw_line in enumerate(lines[6:]):
            sl = self._parse_row(raw_line, row_idx)
            if sl is not None:
                stmt.lines.append(sl)

        logger.info("CSV done: %d transaction(s)", len(stmt.lines))
        return stmt

    def _parse_row(self, raw_line: str, row_idx: int = 0) -> StatementLine | None:
        parts = raw_line.split(";")
        if len(parts) < 9:
            return None
        booking_str = parts[0].strip()
        valuta_str = parts[1].strip()
        counterparty = parts[2].strip()
        buchungstext = parts[5].strip()
        verwendungszweck = parts[6].strip()
        betrag_str = parts[7].strip()

        if not booking_str or not betrag_str:
            return None

        try:
            date = datetime.strptime(booking_str, "%d.%m.%Y")
            date_user = (
                datetime.strptime(valuta_str, "%d.%m.%Y") if valuta_str else date
            )
            amount = _parse_csv_amount(betrag_str)
        except (ValueError, InvalidOperation):
            logger.warning(
                "CSV row parse failed: booking=%r betrag=%r — skipped",
                booking_str,
                betrag_str,
            )
            return None

        ttype = _match_txn_type(buchungstext, CSV_TXN_TYPE_MAP)

        # ATM detection: same VISA…SB / BLZ / SB-terminal heuristics as PDF
        if ttype == "DIRECTDEBIT" and (
            ATM_INDICATOR_RE.search(verwendungszweck)
            or ATM_INDICATOR_RE.search(counterparty)
        ):
            ttype = "ATM"
            logger.debug("ATM detected (CSV) on %s", date.strftime("%d.%m"))

        if ttype == "OTHER":
            logger.warning(
                "Unknown CSV Buchungstext: %r on %s — add to CSV_TXN_TYPE_MAP?",
                buchungstext,
                date.strftime("%d.%m.%Y"),
            )

        payee = f"{buchungstext} – {counterparty}" if counterparty else buchungstext
        memo = verwendungszweck

        sl = StatementLine(id=None, date=date, memo=memo, amount=amount)
        sl.date_user = date_user
        sl.trntype = ttype
        sl.payee = payee
        sl.id = _make_id(date, amount, memo, f"{buchungstext}:{row_idx}")
        return sl

    def split_records(self) -> Iterator[str]:
        return iter([])

    def parse_record(self, _: str) -> StatementLine | None:  # required by base class
        return None
