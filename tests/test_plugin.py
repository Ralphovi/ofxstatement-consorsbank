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
"""Tests for ofxstatement-consorsbank plugin."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from ofxstatement.exceptions import ParseError

from ofxstatement_consorsbank.plugin import (
    TXN_ROW_RE,
    ConsorsCSVParser,
    ConsorsParser,
    _parse_amount,
    _parse_date,
)

# ── Synthetic statement text ───────────────────────────────────────────────────
#
# Two-page minimal statement covering all supported transaction types.
# Formatted to match the real pdfplumber text extraction layout.

PAGE_1 = """\
Kontonummer 0000099999
Kontotyp Girokonto
Kontoinhaber Test User
Dispokredit 5.000,00
Soll Haben
Buchungssaldo alt 1.500,00+
Buchungssaldo neu 843,42+
Kontostand zum 31.01.26
843,42+
Kontoauszug 1 Konto-Nr. 0000099999 Blatt 1 / 2
Datum 31.01.26 Bankleitzahl 123 456 78 Kontowährung EUR
BIC TESTDE71XXX
IBAN DE00123456780000099999
Text/Verwendungszweck Datum PNNr Wert Soll Haben
EURO-UEBERW. 02.01. 8420 01.01. 25,47+
Counterparty Name
<TESTDE71XXX> DE00111122223333444455
*** Kontostand zum 01.01. *** 1.525,47+
LASTSCHRIFT 02.01. 8421 02.01. 349,91-
Muster Versicherung AG
<TESTDEM1XXX> DE00222233334444555566
Mandate 12345678 Beitrag 01/2026
DE00ZZZ00000000001
12345678MU00001
*** Kontostand zum 02.01. *** 1.175,56+
LASTSCHRIFT 05.01. 8999 05.01. 52,20-
EXAMPLE*CLOUD SERVICE CC G
VISA 00000001 CC EXAMPLE.CO
52,20 EUR 01.01. 10000001
LASTSCHRIFT 06.01. 8999 06.01. 14,99-
EXAMPLE*SUBSCRIPTION ms
VISA 00000001 EXAMPLE.INFO
14,99 EUR 03.01. 10000002
4100000000000001
*** Kontostand zum 06.01. *** 1.108,37+
"""

PAGE_2 = """\
Kontoauszug 1 Konto-Nr. 0000099999 Blatt 2 / 2
Datum 31.01.26 Bankleitzahl 123 456 78 Kontowährung EUR
BIC TESTDE71XXX
IBAN DE00123456780000099999
Text/Verwendungszweck Datum PNNr Wert Soll Haben
GIROCARD 10.01. 8421 10.01. 22,50-
Muster Verlag GmbH
<TESTDEFF370> DE00333344445555666677
BVx000000x0000000001
EURO-UEBERW. NR.0000155 14.01. 8422 14.01. 489,72-
Dentist Practice
<TESTDE81XXX> DE00444455556666777788
X000000001
DAUERAUFTRAG NR.0000009 31.01. 8422 31.01. 450,00-
Landlord Name
<TESTDEB2XXX> DE00555566667777888899
Monthly rent
GEHALT/RENTE 31.01. 8420 31.01. 3.126,41+
Musterkasse Testland
<TESTDEMMXXX> DE00666677778888999900
BEZUEGE F. 00000001/202601
GEBUEHREN 31.01. 8999 31.01. 0,48-
2.1% Auslandseinsatzentgelt
VISA 00000001 EXAMPLE.SHOP
26,39 USD 12.01. 10000003
*** Kontostand zum 31.01. *** 843,42+
"""


def _make_mock_pdf(page_texts):
    """Return a mock pdfplumber PDF context manager."""
    pages = []
    for text in page_texts:
        p = MagicMock()
        p.extract_text.return_value = text
        pages.append(p)
    mock_pdf = MagicMock()
    mock_pdf.pages = pages
    mock_pdf.__enter__ = lambda s: s
    mock_pdf.__exit__ = MagicMock(return_value=False)
    return mock_pdf


@pytest.fixture(scope="module")
def statement():
    with patch("pdfplumber.open", return_value=_make_mock_pdf([PAGE_1, PAGE_2])):
        parser = ConsorsParser("fake.pdf")
        return parser.parse()


def test_pdf_parse_logs_plugin_version_first(caplog):
    """First INFO line records the plugin version, for install diagnostics."""
    with (
        patch("pdfplumber.open", return_value=_make_mock_pdf([PAGE_1])),
        caplog.at_level("INFO", logger="ofxstatement_consorsbank.plugin"),
    ):
        ConsorsParser("fake.pdf").parse()
    assert caplog.records, "no log records captured"
    first = caplog.records[0]
    assert "ofxstatement-consorsbank version" in first.getMessage()


# ── Amount parsing ─────────────────────────────────────────────────────────────


def test_parse_amount_credit():
    assert _parse_amount("25,47+") == Decimal("25.47")


def test_parse_amount_debit():
    assert _parse_amount("349,91-") == Decimal("-349.91")


def test_parse_amount_thousands():
    assert _parse_amount("3.300,23-") == Decimal("-3300.23")


def test_parse_amount_large():
    assert _parse_amount("9.000,00+") == Decimal("9000.00")


# ── Date parsing ───────────────────────────────────────────────────────────────


def test_parse_date_same_month():
    assert _parse_date("02.01.", 2026, 1) == datetime(2026, 1, 2)


def test_parse_date_year_boundary():
    # December transaction in a January statement → previous year
    assert _parse_date("31.12.", 2026, 1) == datetime(2025, 12, 31)


# ── Transaction row regex ──────────────────────────────────────────────────────


def test_txn_row_re_sepa_debit():
    m = TXN_ROW_RE.match("LASTSCHRIFT 02.01. 8421 02.01. 349,91-")
    assert m and m.group(1).strip() == "LASTSCHRIFT"
    assert m.group(2) == "02.01."
    assert m.group(3) == "8421"
    assert m.group(4) == "02.01."
    assert m.group(5) == "349,91-"


def test_txn_row_re_sepa_credit():
    m = TXN_ROW_RE.match("EURO-UEBERW. 02.01. 8420 01.01. 25,47+")
    assert m and m.group(5) == "25,47+"


def test_txn_row_re_with_nr_suffix():
    m = TXN_ROW_RE.match("EURO-UEBERW. NR.0000155 14.01. 8422 14.01. 489,72-")
    assert m and "NR.0000155" in m.group(1)
    m = TXN_ROW_RE.match("DAUERAUFTRAG NR.0000009 30.01. 8422 30.01. 450,00-")
    assert m and "NR.0000009" in m.group(1)


def test_txn_row_re_thousands():
    m = TXN_ROW_RE.match("EURO-UEBERW. 07.01. 8420 07.01. 3.300,23-")
    assert m and m.group(5) == "3.300,23-"


def test_txn_row_re_no_false_positives():
    assert TXN_ROW_RE.match("Muster Versicherung AG") is None
    assert TXN_ROW_RE.match("<TESTDEM1XXX> DE00222233334444555566") is None
    assert TXN_ROW_RE.match("52,20 EUR 01.01. 10000001") is None
    assert TXN_ROW_RE.match("26,39 USD 1,1500000 11.01. 22,95 80000007") is None
    assert TXN_ROW_RE.match("VISA 00000001 EXAMPLE.INFO") is None


# ── Header parsing ─────────────────────────────────────────────────────────────


def test_iban(statement):
    assert statement.account_id == "DE00123456780000099999"


def test_bic(statement):
    assert statement.bank_id == "TESTDE71XXX"


def test_account_type_girokonto(statement):
    assert statement.account_type == "CHECKING"


def test_currency(statement):
    assert statement.currency == "EUR"


# ── Transaction parsing ────────────────────────────────────────────────────────


def test_transaction_count(statement):
    assert len(statement.lines) == 9


def test_euro_ueberw_credit(statement):
    txn = statement.lines[0]
    assert txn.date == datetime(2026, 1, 2)
    assert txn.amount == Decimal("25.47")
    assert txn.trntype == "XFER"
    assert txn.payee == "EURO-UEBERW. – Counterparty Name"


def test_lastschrift_sepa(statement):
    txn = statement.lines[1]
    assert txn.date == datetime(2026, 1, 2)
    assert txn.amount == Decimal("-349.91")
    assert txn.trntype == "DIRECTDEBIT"
    assert txn.payee == "LASTSCHRIFT – Muster Versicherung AG"


def test_visa_card_typed_as_pos(statement):
    # PNNr 8999 LASTSCHRIFT transactions must become POS, not DIRECTDEBIT
    txn = statement.lines[2]
    assert txn.amount == Decimal("-52.20")
    assert txn.trntype == "POS"
    assert txn.payee == "LASTSCHRIFT – EXAMPLE*CLOUD SERVICE CC G"


def test_visa_card_with_card_number_line(statement):
    txn = statement.lines[3]
    assert txn.amount == Decimal("-14.99")
    assert txn.trntype == "POS"
    assert txn.payee == "LASTSCHRIFT – EXAMPLE*SUBSCRIPTION ms"


def test_girocard(statement):
    txn = statement.lines[4]
    assert txn.trntype == "POS"
    assert txn.amount == Decimal("-22.50")


def test_euro_ueberw_with_nr(statement):
    txn = statement.lines[5]
    assert txn.amount == Decimal("-489.72")
    assert txn.trntype == "XFER"
    assert "NR.0000155" in txn.payee


def test_dauerauftrag(statement):
    txn = statement.lines[6]
    assert txn.trntype == "REPEATPMT"
    assert txn.amount == Decimal("-450.00")


def test_gehalt_rente(statement):
    txn = statement.lines[7]
    assert txn.trntype == "DIRECTDEP"
    assert txn.amount == Decimal("3126.41")


def test_gebuehren_fee(statement):
    txn = statement.lines[8]
    assert txn.trntype == "SRVCHG"
    assert txn.amount == Decimal("-0.48")


def test_all_have_unique_ids(statement):
    ids = [sl.id for sl in statement.lines]
    assert len(set(ids)) == len(ids), "Duplicate transaction IDs"


def test_all_have_amounts(statement):
    for sl in statement.lines:
        assert sl.amount is not None


def test_all_dates_in_range(statement):
    for sl in statement.lines:
        assert sl.date.year in (2025, 2026)
        assert 1 <= sl.date.month <= 12


# ── ATM cash withdrawal detection ─────────────────────────────────────────────
#
# Cash withdrawals at another bank's ATM appear as LASTSCHRIFT but use:
#   - BLZ counterparty format  < 760 300 80 >  instead of  <BIC>
#   - VISA card reference with SB suffix (Selbstbedienung = ATM)
# The parser must override DIRECTDEBIT → ATM for these.

PAGE_ATM = """\
Kontonummer 0000099999
Kontotyp Girokonto
Kontoinhaber Test User
Soll Haben
Buchungssaldo alt 1.000,00+
Buchungssaldo neu 950,00+
Kontostand zum 31.07.16
950,00+
Kontoauszug 7 Konto-Nr. 0000099999 Blatt 1 / 1
Datum 31.07.16 Bankleitzahl 123 456 78 Kontowährung EUR
BIC TESTDE71XXX
IBAN DE00123456780000099999
Text/Verwendungszweck Datum PNNr Wert Soll Haben
LASTSCHRIFT 06.07. 8421 06.07. 50,00-
MUSTER SPARKASSE TESTSTADT
< 123 456 78 > 000000001
VISA00000001SB TESTPLATZ
50,00EUR0,0000000000 04.07.
50,00 80000005
*** Kontostand zum 06.07. *** 950,00+
"""


def test_atm_withdrawal_typed_as_atm():
    with patch("pdfplumber.open", return_value=_make_mock_pdf([PAGE_ATM])):
        stmt = ConsorsParser("fake_atm.pdf").parse()
    assert len(stmt.lines) == 1
    txn = stmt.lines[0]
    assert txn.trntype == "ATM"
    assert txn.amount == Decimal("-50.00")
    assert txn.payee == "LASTSCHRIFT – MUSTER SPARKASSE TESTSTADT"


def test_atm_withdrawal_sb_terminal_number():
    # ATM where the only indicator is "SB <n>" in the payee name (no BLZ line, no VISA...SB)
    page = PAGE_ATM.replace(
        "MUSTER SPARKASSE TESTSTADT\n< 123 456 78 > 000000001\nVISA00000001SB TESTPLATZ\n50,00EUR0,0000000000 04.07.\n50,00 80000005",
        "MUSTER VR BANK TESTSTADT SB 30",
    )
    with patch("pdfplumber.open", return_value=_make_mock_pdf([page])):
        stmt = ConsorsParser("fake_atm_sb.pdf").parse()
    assert len(stmt.lines) == 1
    assert stmt.lines[0].trntype == "ATM"


def test_atm_withdrawal_pnnr8999_bank_payee():
    # PNNr 8999 + bank name payee → ATM, not POS
    # "VR BANK A-OAL VRB-A-OAL 276" style: no SB terminal, no BLZ format
    page = PAGE_ATM.replace(
        "LASTSCHRIFT 06.07. 8421 06.07. 50,00-\nMUSTER SPARKASSE TESTSTADT\n< 123 456 78 > 000000001\nVISA00000001SB TESTPLATZ\n50,00EUR0,0000000000 04.07.\n50,00 80000005",
        "LASTSCHRIFT 27.01. 8999 27.01. 100,00-\nTEST VR BANK TESTORT VRB-T-OAL 276\nVISA 00000001 VRB-T-OAL\n100,00 EUR 24.01. 80000005",
    )
    with patch("pdfplumber.open", return_value=_make_mock_pdf([page])):
        stmt = ConsorsParser("fake_atm_bank.pdf").parse()
    assert len(stmt.lines) == 1
    txn = stmt.lines[0]
    assert txn.trntype == "ATM"
    assert txn.amount == Decimal("-100.00")


def test_atm_blz_pattern_not_matched_by_regular_lastschrift(statement):
    # Regular LASTSCHRIFT (direct debit with BIC) must stay DIRECTDEBIT
    txn = statement.lines[1]  # Muster Versicherung — uses <BIC> IBAN format
    assert txn.trntype == "DIRECTDEBIT"


# ── Tagesgeldkonto account type ────────────────────────────────────────────────


def test_account_type_tagesgeldkonto():
    page = PAGE_1.replace("Kontotyp Girokonto", "Kontotyp Tagesgeldkonto")
    with patch("pdfplumber.open", return_value=_make_mock_pdf([page, PAGE_2])):
        parser = ConsorsParser("fake.pdf")
        stmt = parser.parse()
    assert stmt.account_type == "SAVINGS"


# ── Tagesgeldkonto single-page statement (mirrors real PDF layout) ─────────────
#
# D-GUTSCHRIFT is a standing-order credit between own accounts — ttype XFER.
# The real PDF has BIC/IBAN on separate lines below the "Kontoauszug N" header,
# which pdfplumber emits as individual text lines.

PAGE_TAGESGELD = """\
Kontonummer 0000088888
Kontotyp Tagesgeldkonto
Kontoinhaber Test User
Soll Haben
Buchungssaldo alt 28.366,88+
Buchungssaldo neu 28.816,88+
Kontostand zum 31.10.25
28.816,88+
Kontoauszug 10 Konto-Nr. 0000088888 Blatt 1 / 1
Datum 31.10.25 Bankleitzahl 123 456 78 Kontowährung EUR
BIC TESTDE71XXX
IBAN DE00123456780000088888
Text/Verwendungszweck Datum PNNr Wert Soll Haben
D-GUTSCHRIFT NR.0000009 31.10. 8422 31.10. 450,00+
Test User
<TESTDE71XXX> DE00123456780000099999
Ruecklagen jaehrliche Ausgaben
*** Kontostand zum 31.10. *** 28.816,88+
"""


@pytest.fixture(scope="module")
def tagesgeld_statement():
    with patch("pdfplumber.open", return_value=_make_mock_pdf([PAGE_TAGESGELD])):
        parser = ConsorsParser("fake_tagesgeld.pdf")
        return parser.parse()


def test_tagesgeld_account_type(tagesgeld_statement):
    assert tagesgeld_statement.account_type == "SAVINGS"


def test_tagesgeld_iban(tagesgeld_statement):
    assert tagesgeld_statement.account_id == "DE00123456780000088888"


def test_tagesgeld_transaction_count(tagesgeld_statement):
    assert len(tagesgeld_statement.lines) == 1


def test_tagesgeld_d_gutschrift_type(tagesgeld_statement):
    txn = tagesgeld_statement.lines[0]
    assert txn.trntype == "XFER"
    assert txn.amount == Decimal("450.00")
    assert txn.date == datetime(2025, 10, 31)
    assert "NR.0000009" in txn.payee


# ── Verrechnungskonto (securities settlement account) ─────────────────────────
#
# ZINS/DIVID. = dividend/interest credit (ttype DIV)
# EFFEKTEN    = securities purchase debit (ttype DEBIT)
# Kontotyp Verrechnungskonto → account_type MONEYMRKT

PAGE_VERRECHNUNGSKONTO = """\
Kontonummer 0000077777
Kontotyp Verrechnungskonto
Kontoinhaber Test User
Soll Haben
Buchungssaldo alt 0,00+
Buchungssaldo neu 0,00+
Kontostand zum 31.12.25
0,00+
Kontoauszug 11 Konto-Nr. 0000077777 Blatt 1 / 1
Datum 31.12.25 Bankleitzahl 123 456 78 Kontowährung EUR
BIC TESTDE71XXX
IBAN DE00123456780000077777
Text/Verwendungszweck Datum PNNr Wert Soll Haben
ZINS/DIVID. 04.12. 8809 04.12. 42,49+
TEST.INDEX FUND 1D
WKN: TEST01
*** Kontostand zum 04.12. *** 42,49+
EFFEKTEN NR.0000000000001 05.12. 8808 09.12. 42,49-
SPARPLAN 0000000000001
Kauf WKN: TEST01
TEST.INDEX FUND 1D
*** Kontostand zum 09.12. *** 0,00+
"""


@pytest.fixture(scope="module")
def verrechnungskonto_statement():
    with patch(
        "pdfplumber.open", return_value=_make_mock_pdf([PAGE_VERRECHNUNGSKONTO])
    ):
        parser = ConsorsParser("fake_verrechnungskonto.pdf")
        return parser.parse()


def test_verrechnungskonto_account_type(verrechnungskonto_statement):
    assert verrechnungskonto_statement.account_type == "MONEYMRKT"


def test_verrechnungskonto_iban(verrechnungskonto_statement):
    assert verrechnungskonto_statement.account_id == "DE00123456780000077777"


def test_verrechnungskonto_transaction_count(verrechnungskonto_statement):
    assert len(verrechnungskonto_statement.lines) == 2


def test_verrechnungskonto_zins_divid(verrechnungskonto_statement):
    txn = verrechnungskonto_statement.lines[0]
    assert txn.trntype == "DIV"
    assert txn.amount == Decimal("42.49")
    assert txn.date == datetime(2025, 12, 4)


def test_verrechnungskonto_effekten(verrechnungskonto_statement):
    txn = verrechnungskonto_statement.lines[1]
    assert txn.trntype == "DEBIT"
    assert txn.amount == Decimal("-42.49")
    assert txn.date == datetime(2025, 12, 5)
    assert "NR.0000000000001" in txn.payee


# ── CSV parser ─────────────────────────────────────────────────────────────────

CSV_SAMPLE = """\
Konto;Inhaber;Exportdatum
000099999;Test User, Test User 2;01.01.2026, 00:00:00

Saldo;Währung für Saldo;Datum;max. Verfügungsrahmen;Währung für max. Verfügungsrahmen
1.500,00;EUR;31.01.2026;5.000,00;EUR
Buchung ;Valuta;Sender / Empfänger;IBAN;BIC;Buchungstext;Verwendungszweck;Betrag;Währung
31.01.2026;31.01.2026;Musterfirma GmbH;DE00111122223333444455;TESTDE71XXX;Lastschrift (Einzugsermächtigung);Beitrag 01/2026;-49,00;EUR
31.01.2026;01.02.2026;Landlord Name;DE00222233334444555566;TESTDEB2XXX;Dauerauftrag;Miete 01/2026;-800,00;EUR
31.01.2026;31.01.2026;Musterkasse;DE00333344445555666677;TESTDEMMXXX;Gehalt/Rente;BEZUEGE F. 00000001/202601;3.000,00;EUR
31.01.2026;31.01.2026;;;; Gebühren;Kontoführungsentgelt;-3,90;EUR
31.01.2026;31.01.2026;;;;Abschluss;Quartalszinsen;-1,50;EUR
28.01.2026;28.01.2026;Test Shop;DE00444455556666777788;TESTDE81XXX;EURO-Überweisung;Rechnung 2026-001;-120,00;EUR
"""


@pytest.fixture(scope="module")
def csv_statement(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("csv")
    f = tmp / "test.csv"
    f.write_text(CSV_SAMPLE, encoding="utf-8")
    return ConsorsCSVParser(str(f)).parse()


def test_csv_parse_logs_plugin_version_first(tmp_path, caplog):
    """First INFO line records the plugin version, for install diagnostics."""
    f = tmp_path / "test.csv"
    f.write_text(CSV_SAMPLE, encoding="utf-8")
    with caplog.at_level("INFO", logger="ofxstatement_consorsbank.plugin"):
        ConsorsCSVParser(str(f)).parse()
    assert caplog.records, "no log records captured"
    first = caplog.records[0]
    assert "ofxstatement-consorsbank version" in first.getMessage()


def test_csv_account_id(csv_statement):
    # IBAN computed from account number 000099999 + Consorsbank BLZ
    assert csv_statement.account_id.startswith("DE")
    assert csv_statement.account_id.endswith("000099999")


def test_csv_bank_id(csv_statement):
    assert csv_statement.bank_id == "CSDBDE71XXX"


def test_csv_end_balance(csv_statement):
    assert csv_statement.end_balance == Decimal("1500.00")
    assert csv_statement.end_date == datetime(2026, 1, 31)


def test_csv_transaction_count(csv_statement):
    assert len(csv_statement.lines) == 6


def test_csv_lastschrift(csv_statement):
    txn = csv_statement.lines[0]
    assert txn.trntype == "DIRECTDEBIT"
    assert txn.amount == Decimal("-49.00")
    assert txn.date == datetime(2026, 1, 31)
    assert "Musterfirma GmbH" in txn.payee
    assert txn.memo == "Beitrag 01/2026"


def test_csv_dauerauftrag(csv_statement):
    txn = csv_statement.lines[1]
    assert txn.trntype == "REPEATPMT"
    assert txn.amount == Decimal("-800.00")
    assert txn.date_user == datetime(2026, 2, 1)


def test_csv_gehalt(csv_statement):
    txn = csv_statement.lines[2]
    assert txn.trntype == "DIRECTDEP"
    assert txn.amount == Decimal("3000.00")


def test_csv_gebuehren(csv_statement):
    txn = csv_statement.lines[3]
    assert txn.trntype == "SRVCHG"
    assert txn.amount == Decimal("-3.90")


def test_csv_abschluss(csv_statement):
    txn = csv_statement.lines[4]
    assert txn.trntype == "INT"
    assert txn.amount == Decimal("-1.50")


def test_csv_euro_ueberweisung(csv_statement):
    txn = csv_statement.lines[5]
    assert txn.trntype == "XFER"
    assert txn.amount == Decimal("-120.00")
    assert txn.date == datetime(2026, 1, 28)


def test_csv_unique_ids(csv_statement):
    ids = [sl.id for sl in csv_statement.lines]
    assert len(set(ids)) == len(ids)


def test_csv_plugin_dispatches_csv(tmp_path):
    f = tmp_path / "test.csv"
    f.write_text(CSV_SAMPLE, encoding="utf-8")
    from ofxstatement_consorsbank.plugin import ConsorsPlugin

    parser = ConsorsPlugin(None, {}).get_parser(str(f))
    assert isinstance(parser, ConsorsCSVParser)


def test_csv_plugin_dispatches_pdf():
    from ofxstatement_consorsbank.plugin import ConsorsPlugin

    parser = ConsorsPlugin(None, {}).get_parser("statement.pdf")
    assert isinstance(parser, ConsorsParser)


# ── Format mismatch error handling ────────────────────────────────────────────


def test_csv_parser_rejects_non_csv(tmp_path):
    f = tmp_path / "statement.csv"
    f.write_text("Not a Consorsbank CSV file\nsome random content\n", encoding="utf-8")
    with pytest.raises(ParseError, match="does not look like a Consorsbank CSV"):
        ConsorsCSVParser(str(f)).parse()


def test_pdf_parser_rejects_non_pdf(tmp_path):
    f = tmp_path / "statement.pdf"
    f.write_text(CSV_SAMPLE, encoding="utf-8")
    with pytest.raises(ParseError, match="could not be opened as a PDF"):
        ConsorsParser(str(f)).parse()


# ── Header balance parsing (Buchungssaldo alt/neu) ─────────────────────────────
#
# The true opening balance is labelled "Buchungssaldo alt" on page 1 and must
# be preferred over the running-day "*** Kontostand zum ***" checkpoints inside
# the transaction body — those carry end-of-day balances, not the opening
# balance.  Reproduces the 2025-05-30 Girokonto bug where start_balance was
# wrongly reported as the 02.05. end-of-day checkpoint instead of 5.159,06.

BALANCE_HEADER_SPLIT = """\
Kontonummer 0000099999
Kontotyp Girokonto
Soll Haben
Buchungssaldoalt
5.159,06+
Buchungssaldoneu
6.290,84+
Kontostandzum30.05.25
6.290,84+
Kontoauszug 5 Konto-Nr. 0000099999 Blatt 1 / 1
Datum 30.05.25 Bankleitzahl 123 456 78 Kontowährung EUR
BIC TESTDE71XXX
IBAN DE00123456780000099999
Text/Verwendungszweck Datum PNNr Wert Soll Haben
LASTSCHRIFT 02.05. 8421 02.05. 311,22-
Counterparty
*** Kontostand zum 02.05. *** 4.847,84+
"""


@pytest.fixture(scope="module")
def split_balance_statement():
    with patch("pdfplumber.open", return_value=_make_mock_pdf([BALANCE_HEADER_SPLIT])):
        return ConsorsParser("fake.pdf").parse()


def test_header_start_balance_from_buchungssaldo_alt(split_balance_statement):
    # Must come from "Buchungssaldo alt", not the 02.05. running checkpoint.
    assert split_balance_statement.start_balance == Decimal("5159.06")


def test_header_end_balance_from_buchungssaldo_neu(split_balance_statement):
    assert split_balance_statement.end_balance == Decimal("6290.84")


def test_header_end_date_from_kontostand_zum(split_balance_statement):
    assert split_balance_statement.end_date == datetime(2025, 5, 30)


BALANCE_HEADER_INLINE = """\
Kontonummer 0000099999
Kontotyp Girokonto
Buchungssaldo alt 1.808,08+
Buchungssaldo neu 5.013,84+
Kontostand zum 29.01.16
5.013,84+
Kontoauszug 1 Konto-Nr. 0000099999 Blatt 1 / 1
Datum 29.01.16 Bankleitzahl 123 456 78 Kontowährung EUR
BIC TESTDE71XXX
IBAN DE00123456780000099999
Text/Verwendungszweck Datum PNNr Wert Soll Haben
"""


def test_header_balance_inline_format():
    # Older PDFs keep label and amount on the same line.
    with patch("pdfplumber.open", return_value=_make_mock_pdf([BALANCE_HEADER_INLINE])):
        stmt = ConsorsParser("fake.pdf").parse()
    assert stmt.start_balance == Decimal("1808.08")
    assert stmt.end_balance == Decimal("5013.84")


# ── Silent-failure guards ──────────────────────────────────────────────────────
#
# These tests lock in the diagnostic warnings emitted when the parser's
# assumptions about the PDF format no longer hold.

DRIFTED_TXN_ROW = """\
Kontonummer 0000099999
Kontotyp Girokonto
Buchungssaldo alt 1.000,00+
Buchungssaldo neu 900,00+
Kontostand zum 31.01.26
900,00+
IBAN DE00123456780000099999
BIC TESTDE71XXX
Datum 31.01.26 Bankleitzahl 123 456 78 Kontowährung EUR
Text/Verwendungszweck Datum PNNr Wert Soll Haben
LASTSCHRIFT 02.01. 8421 XX 02.01. 50,00-
LASTSCHRIFT 03.01. 8421 XX 03.01. 50,00-
LASTSCHRIFT 04.01. 8421 XX 04.01. 50,00-
"""


def test_warn_when_txn_regex_drifts(caplog):
    """If the row layout changes so TXN_ROW_RE matches nothing but the lines
    still *look* like transactions, emit a warning pointing at TXN_ROW_RE."""
    with (
        caplog.at_level("WARNING"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([DRIFTED_TXN_ROW])),
    ):
        stmt = ConsorsParser("fake.pdf").parse()
    assert len(stmt.lines) == 0
    assert any("TXN_ROW_RE may be out of date" in r.message for r in caplog.records)


NO_BUCHUNGSSALDO = """\
Kontonummer 0000099999
Kontotyp Girokonto
IBAN DE00123456780000099999
BIC TESTDE71XXX
Datum 31.01.26 Bankleitzahl 123 456 78 Kontowährung EUR
Text/Verwendungszweck Datum PNNr Wert Soll Haben
LASTSCHRIFT 02.01. 8421 02.01. 50,00-
*** Kontostand zum 02.01. *** 950,00+
*** Kontostand zum 31.01. *** 900,00+
"""


def test_warn_on_buchungssaldo_fallback(caplog):
    """When the authoritative header labels are absent, a warning must flag
    the silent fallback to running-day checkpoints."""
    with (
        caplog.at_level("WARNING"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([NO_BUCHUNGSSALDO])),
    ):
        ConsorsParser("fake.pdf").parse()
    assert any("'Buchungssaldo alt' not found" in r.message for r in caplog.records)


INCONSISTENT_BALANCES = """\
Kontonummer 0000099999
Kontotyp Girokonto
Buchungssaldo alt 1.000,00+
Buchungssaldo neu 500,00+
Kontostand zum 31.01.26
500,00+
IBAN DE00123456780000099999
BIC TESTDE71XXX
Datum 31.01.26 Bankleitzahl 123 456 78 Kontowährung EUR
Text/Verwendungszweck Datum PNNr Wert Soll Haben
LASTSCHRIFT 02.01. 8421 02.01. 100,00-
"""


def test_warn_on_balance_inconsistency(caplog):
    """If start + sum(txns) != end, emit a warning with the diff so the user
    has a clue which layer to suspect."""
    with (
        caplog.at_level("WARNING"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([INCONSISTENT_BALANCES])),
    ):
        ConsorsParser("fake.pdf").parse()
    assert any("Balance check failed" in r.message for r in caplog.records)


# ── Memo format is pinned (#30) ────────────────────────────────────────────────
#
# A change to how payee or memo are built changes what a consumer sees for an
# already-imported line (and, through the memo, every FITID). If one of these
# tests fails, the change is deliberate only with MEMO_FORMAT_VERSION bumped,
# the README section updated and the expected values below replaced.


def test_memo_format_version():
    from ofxstatement_consorsbank import MEMO_FORMAT_VERSION

    assert MEMO_FORMAT_VERSION == 1


def test_pdf_memo_format_is_pinned(statement):
    assert [(sl.payee, sl.memo, sl.id) for sl in statement.lines[:3]] == [
        (
            "EURO-UEBERW. – Counterparty Name",
            "<TESTDE71XXX> DE00111122223333444455",
            "7b7c1dd3ab37afb8",
        ),
        (
            "LASTSCHRIFT – Muster Versicherung AG",
            (
                "<TESTDEM1XXX> DE00222233334444555566 | Mandate 12345678 Beitrag 01/2026"
                " | DE00ZZZ00000000001 | 12345678MU00001"
            ),
            "27f9fb65eb8ec94a",
        ),
        (
            "LASTSCHRIFT – EXAMPLE*CLOUD SERVICE CC G",
            "VISA 00000001 CC EXAMPLE.CO | 52,20 EUR 01.01. 10000001",
            "8bda24d6902b9268",
        ),
    ]


def test_csv_memo_format_without_counterparty_is_pinned(csv_statement):
    fee = next(sl for sl in csv_statement.lines if sl.memo == "Kontoführungsentgelt")
    assert fee.payee == "Gebühren"


def test_csv_memo_format_is_pinned(csv_statement):
    assert [(sl.payee, sl.memo, sl.id) for sl in csv_statement.lines[:2]] == [
        (
            "Lastschrift (Einzugsermächtigung) – Musterfirma GmbH",
            "Beitrag 01/2026",
            "6f16f3b88fe7e377",
        ),
        ("Dauerauftrag – Landlord Name", "Miete 01/2026", "2b2c626d6b3f3b87"),
    ]


def test_version_log_names_the_memo_format(caplog):
    import logging

    with (
        patch("pdfplumber.open", return_value=_make_mock_pdf([PAGE_1, PAGE_2])),
        caplog.at_level(logging.INFO, logger="ofxstatement_consorsbank.plugin"),
    ):
        ConsorsParser("fake.pdf").parse()
    assert "(memo format 1)" in caplog.records[0].getMessage()


def test_csv_skipped_lines_count_toward_the_id(tmp_path):
    # A blank line after the column header shifts the row index, and with it
    # the FITID (6f16f3b88fe7e377 without it).
    lines = CSV_SAMPLE.split("\n")
    header = next(i for i, line in enumerate(lines) if line.startswith("Buchung ;"))
    f = tmp_path / "skipped.csv"
    f.write_text(
        "\n".join([*lines[: header + 1], "", *lines[header + 1 :]]), encoding="utf-8"
    )
    sl = ConsorsCSVParser(str(f)).parse().lines[0]
    assert (sl.payee, sl.memo, sl.id) == (
        "Lastschrift (Einzugsermächtigung) – Musterfirma GmbH",
        "Beitrag 01/2026",
        "98def66720eaed74",
    )


def test_pdf_row_without_continuation_lines_is_pinned():
    page_1 = PAGE_1.replace(
        "Counterparty Name\n<TESTDE71XXX> DE00111122223333444455\n", ""
    )
    with patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, PAGE_2])):
        sl = ConsorsParser("fake.pdf").parse().lines[0]
    assert (sl.payee, sl.memo, sl.id) == ("EURO-UEBERW.", "", "f39d52edbccd1369")


# ── Account identity is never guessed (#29) ────────────────────────────────────


def _parse_pdf(page_1: str):
    with patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, PAGE_2])):
        return ConsorsParser("fake.pdf").parse()


def test_missing_iban_fails():
    page = PAGE_1.replace("IBAN DE00123456780000099999\n", "")
    with pytest.raises(ParseError, match="IBAN was not found"):
        _parse_pdf(page)


def test_counterparty_iban_is_not_taken_as_the_account():
    # Without its own IBAN line, the first IBAN in the text is a counterparty's
    # ("<BIC> IBAN" in the transaction details): it must not become ACCTID.
    page = PAGE_1.replace("IBAN DE00123456780000099999\n", "")
    assert "DE00111122223333444455" in page + PAGE_2
    with pytest.raises(ParseError, match="IBAN was not found"):
        _parse_pdf(page)


def test_missing_bic_fails():
    page = PAGE_1.replace("BIC TESTDE71XXX\n", "")
    with pytest.raises(ParseError, match="BIC was not found"):
        _parse_pdf(page)


def test_counterparty_bic_is_not_taken_as_the_bank():
    page = PAGE_1.replace("BIC TESTDE71XXX\n", "")
    assert "<TESTDEM1XXX>" in page + PAGE_2
    with pytest.raises(ParseError, match="BIC was not found"):
        _parse_pdf(page)


@pytest.mark.parametrize(
    "title", ["QUARTALSDEPOTAUSZUG", "Jahresdepotauszug", "Quartals depot auszug"]
)
def test_periodic_depot_statement_fails(title):
    page = f"{title}\nper 31.03.2026\n"
    with (
        pytest.raises(ParseError, match="periodic depot statement"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_missing_iban_with_wertpapier_in_details_is_not_a_depot_statement():
    page = PAGE_1.replace("IBAN DE00123456780000099999\n", "").replace(
        "Mandate 12345678 Beitrag 01/2026", "Wertpapier-Sparplan 01/2026"
    )
    with pytest.raises(ParseError, match="IBAN was not found"):
        _parse_pdf(page)


def test_header_is_read_without_the_column_heading():
    # Extraction may lose the column heading; the header above the first
    # transaction row still identifies the account.
    page_1 = PAGE_1.replace("Text/Verwendungszweck Datum PNNr Wert Soll Haben\n", "")
    page_2 = "\n".join(
        line for line in PAGE_2.splitlines() if "Text/Verwendungszweck" not in line
    )
    with patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, page_2])):
        stmt = ConsorsParser("fake.pdf").parse()
    assert stmt.account_id == "DE00123456780000099999"
    assert stmt.bank_id == "TESTDE71XXX"


def test_missing_statement_date_fails():
    # Strip every DD.MM.YY(YY) date: the year can then not be established.
    import re

    page_1 = re.sub(r"\b\d{2}\.\d{2}\.\d{2,4}\b", "", PAGE_1)
    page_2 = re.sub(r"\b\d{2}\.\d{2}\.\d{2,4}\b", "", PAGE_2)
    with (
        pytest.raises(ParseError, match="statement date was not found"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, page_2])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_csv_without_account_number_fails(tmp_path):
    f = tmp_path / "no-account.csv"
    f.write_text(
        CSV_SAMPLE.replace("000099999;Test User", ";Test User", 1), encoding="utf-8"
    )
    with pytest.raises(ParseError, match="no account number"):
        ConsorsCSVParser(str(f)).parse()


def test_csv_with_invalid_account_number_fails(tmp_path):
    f = tmp_path / "bad-account.csv"
    f.write_text(
        CSV_SAMPLE.replace("000099999;Test User", "0000X9999;Test User", 1),
        encoding="utf-8",
    )
    with pytest.raises(ParseError, match="1 to 10 digits"):
        ConsorsCSVParser(str(f)).parse()


def test_csv_with_overlong_account_number_fails(tmp_path):
    f = tmp_path / "long-account.csv"
    f.write_text(
        CSV_SAMPLE.replace("000099999;Test User", "12345678901;Test User", 1),
        encoding="utf-8",
    )
    with pytest.raises(ParseError, match="1 to 10 digits"):
        ConsorsCSVParser(str(f)).parse()


def test_labelled_counterparty_identifiers_in_details_are_ignored():
    # A memo may carry "IBAN ..." / "BIC ..." labels; only the page header
    # identifies the account.
    page_1 = PAGE_1.replace("IBAN DE00123456780000099999\n", "").replace(
        "BIC TESTDE71XXX\n", ""
    )
    page_1 = page_1.replace(
        "Mandate 12345678 Beitrag 01/2026",
        "Mandate 12345678 IBAN DE00999988887777666655 BIC OTHRDE33XXX",
    )
    with pytest.raises(ParseError, match="IBAN was not found"):
        _parse_pdf(page_1)


def test_date_in_transaction_details_is_not_the_statement_date():
    import re

    strip = lambda t: re.sub(r"\b\d{2}\.\d{2}\.\d{2,4}\b", "", t)
    page_1 = (
        strip(PAGE_1.split("Text/Verwendungszweck")[0])
        + "Text/Verwendungszweck"
        + (
            PAGE_1.split("Text/Verwendungszweck")[1].replace(
                "Mandate 12345678 Beitrag 01/2026", "Rechnung vom 15.12.2024"
            )
        )
    )
    page_2 = (
        strip(PAGE_2.split("Text/Verwendungszweck")[0])
        + "Text/Verwendungszweck"
        + (PAGE_2.split("Text/Verwendungszweck")[1])
    )
    with (
        pytest.raises(ParseError, match="statement date was not found"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, page_2])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_quoted_column_heading_in_a_memo_does_not_extend_the_header():
    # Heading lost in extraction; a later memo quotes it. The header still
    # ends at the first transaction row, so the memo's IBAN is not taken.
    page_1 = PAGE_1.replace("Text/Verwendungszweck Datum PNNr Wert Soll Haben\n", "")
    page_1 = page_1.replace("IBAN DE00123456780000099999\n", "").replace(
        "Mandate 12345678 Beitrag 01/2026",
        "IBAN DE00999988887777666655 Text/Verwendungszweck",
    )
    page_2 = "\n".join(
        line
        for line in PAGE_2.splitlines()
        if "Text/Verwendungszweck" not in line and not line.startswith("IBAN ")
    )
    with (
        pytest.raises(ParseError, match="IBAN was not found"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, page_2])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_statement_without_transactions_or_column_heading_keeps_its_header():
    page = BALANCE_HEADER_INLINE.replace(
        "Text/Verwendungszweck Datum PNNr Wert Soll Haben\n", ""
    )
    with patch("pdfplumber.open", return_value=_make_mock_pdf([page])):
        stmt = ConsorsParser("fake.pdf").parse()
    assert stmt.account_id == "DE00123456780000099999"


def test_compact_closing_date_label_gives_the_statement_date():
    page = "\n".join(
        line
        for line in BALANCE_HEADER_SPLIT.splitlines()
        if not line.startswith("Datum ")
    )
    with patch("pdfplumber.open", return_value=_make_mock_pdf([page])):
        stmt = ConsorsParser("fake.pdf").parse()
    assert stmt.account_id == "DE00123456780000099999"


def test_compact_closing_date_with_a_four_digit_year():
    page = "\n".join(
        line
        for line in BALANCE_HEADER_SPLIT.splitlines()
        if not line.startswith("Datum ")
    ).replace("Kontostandzum30.05.25", "Kontostandzum30.05.2025")
    with patch("pdfplumber.open", return_value=_make_mock_pdf([page])):
        stmt = ConsorsParser("fake.pdf").parse()
    assert stmt.lines, "fixture must have transactions"
    assert all(line.date.year == 2025 for line in stmt.lines)


def test_drifted_first_row_ends_the_header():
    # Heading lost, first row without PNNr (TXN_ROW_RE misses it): its
    # details must not be read as header.
    page_1 = PAGE_1.replace("Text/Verwendungszweck Datum PNNr Wert Soll Haben\n", "")
    page_1 = page_1.replace("IBAN DE00123456780000099999\n", "")
    page_1 = page_1.replace(
        "EURO-UEBERW. 02.01. 8420 01.01. 25,47+\nCounterparty Name\n",
        "EURO-UEBERW. 02.01. 01.01. 25,47+\nIBAN DE00999988887777666655\n",
    )
    page_2 = "\n".join(
        line
        for line in PAGE_2.splitlines()
        if "Text/Verwendungszweck" not in line and not line.startswith("IBAN ")
    )
    with (
        pytest.raises(ParseError, match="IBAN was not found"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, page_2])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_one_line_closing_balance_does_not_end_the_header():
    page_1 = PAGE_1.replace(
        "Kontostand zum 31.01.26\n843,42+\n", "Kontostand zum 31.01.26 843,42+\n"
    )
    stmt = _parse_pdf(page_1)
    assert stmt.account_id == "DE00123456780000099999"


def test_drifted_row_mentioning_saldo_still_ends_the_header():
    page_1 = PAGE_1.replace("Text/Verwendungszweck Datum PNNr Wert Soll Haben\n", "")
    page_1 = page_1.replace("IBAN DE00123456780000099999\n", "")
    page_1 = page_1.replace(
        "EURO-UEBERW. 02.01. 8420 01.01. 25,47+\nCounterparty Name\n",
        "SALDO-UEBERTRAG 02.01. 01.01. 25,47+\nIBAN DE00999988887777666655\n",
    )
    page_2 = "\n".join(
        line
        for line in PAGE_2.splitlines()
        if "Text/Verwendungszweck" not in line and not line.startswith("IBAN ")
    )
    with (
        pytest.raises(ParseError, match="IBAN was not found"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, page_2])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_labelled_statement_date_wins_over_an_earlier_closing_date():
    # A January statement whose header shows the previous year's closing date
    # first: the year comes from "Datum".
    page_1 = PAGE_1.replace("Kontostand zum 31.01.26\n", "Kontostand zum 31.12.25\n")
    stmt = _parse_pdf(page_1)
    assert all(line.date.year == 2026 for line in stmt.lines)


def test_periodic_depot_statement_with_an_iban_fails():
    page = "QUARTALSDEPOTAUSZUG\nDatum 31.03.26\nBIC TESTDE71XXX\nIBAN DE00123456780000099999\n"
    with (
        pytest.raises(ParseError, match="periodic depot statement"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_invalid_labelled_date_falls_back_to_a_valid_one():
    page_1 = PAGE_1.replace("Datum 31.01.26 ", "Datum 00.00.26 ")
    stmt = _parse_pdf(page_1)
    assert all(line.date.year == 2026 for line in stmt.lines)


def test_periodic_depot_title_in_a_memo_is_not_the_document():
    page_1 = PAGE_1.replace(
        "Mandate 12345678 Beitrag 01/2026", "Gebuehr Jahresdepotauszug 2025"
    )
    stmt = _parse_pdf(page_1)
    assert stmt.account_id == "DE00123456780000099999"


def test_identifiers_split_from_their_labels():
    page_1 = PAGE_1.replace("BIC TESTDE71XXX\n", "BIC\nTESTDE71XXX\n").replace(
        "IBAN DE00123456780000099999\n", "IBAN\nDE00123456780000099999\n"
    )
    stmt = _parse_pdf(page_1)
    assert stmt.account_id == "DE00123456780000099999"
    assert stmt.bank_id == "TESTDE71XXX"


def test_continuation_page_without_its_header_gives_no_identity():
    # Page 2 lost its repeated header and opens with wrapped details that
    # carry a labelled IBAN; page 1 lacks its own IBAN.
    page_1 = PAGE_1.replace("IBAN DE00123456780000099999\n", "")
    page_2 = "IBAN DE00999988887777666655\n" + "\n".join(
        line
        for line in PAGE_2.splitlines()
        if not line.startswith(("IBAN ", "Kontoauszug "))
    )
    with (
        pytest.raises(ParseError, match="IBAN was not found"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, page_2])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_inline_dated_closing_balance_after_another_column():
    page_1 = PAGE_1.replace("Soll Haben\n", "", 1).replace(
        "Kontostand zum 31.01.26\n843,42+\n",
        "Soll Haben Kontostand zum 31.01.26 843,42+\n",
    )
    stmt = _parse_pdf(page_1)
    assert stmt.account_id == "DE00123456780000099999"


def test_other_header_date_is_not_the_statement_date():
    import re

    page_1 = re.sub(
        r"\b\d{2}\.\d{2}\.\d{2}\b", "", PAGE_1.split("Text/Verwendungszweck")[0]
    )
    page_1 = (
        "Vertrag vom 31.01.20\n"
        + page_1
        + "Text/Verwendungszweck"
        + (PAGE_1.split("Text/Verwendungszweck")[1])
    )
    page_2 = re.sub(r"\b\d{2}\.\d{2}\.\d{2}\b", "", PAGE_2)
    with (
        pytest.raises(ParseError, match="statement date was not found"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, page_2])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_wrapped_first_row_amount_ends_the_header():
    page_1 = PAGE_1.replace("Text/Verwendungszweck Datum PNNr Wert Soll Haben\n", "")
    page_1 = page_1.replace("IBAN DE00123456780000099999\n", "")
    page_1 = page_1.replace(
        "EURO-UEBERW. 02.01. 8420 01.01. 25,47+\nCounterparty Name\n",
        "EURO-UEBERW. 02.01. 8420 01.01.\n25,47+\nIBAN DE00999988887777666655\n",
    )
    page_2 = "\n".join(
        line
        for line in PAGE_2.splitlines()
        if "Text/Verwendungszweck" not in line and not line.startswith("IBAN ")
    )
    with (
        pytest.raises(ParseError, match="IBAN was not found"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, page_2])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_periodic_depot_title_with_depot_columns_names_the_file():
    page = "Jahresdepotauszug\nWertpapierbezeichnung Stück Kurs\n"
    with (
        pytest.raises(ParseError, match="periodic depot statement"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_datum_label_with_a_colon():
    page_1 = PAGE_1.replace("Datum 31.01.26 ", "Datum: 31.12.26 ").replace(
        "Kontostand zum 31.01.26\n", "Kontostand zum 31.12.25\n"
    )
    stmt = _parse_pdf(page_1)
    # "Datum: 31.12.26" wins over the 2025 closing date
    assert all(line.date.year == 2026 for line in stmt.lines)


def test_only_the_first_page_header_identifies_the_statement():
    page_1 = PAGE_1.replace("IBAN DE00123456780000099999\n", "")
    with (
        pytest.raises(ParseError, match="IBAN was not found"),
        patch("pdfplumber.open", return_value=_make_mock_pdf([page_1, PAGE_2])),
    ):
        ConsorsParser("fake.pdf").parse()


def test_account_fields_on_the_column_heading_line():
    page_1 = PAGE_1.replace(
        "IBAN DE00123456780000099999\nText/Verwendungszweck",
        "IBAN DE00123456780000099999 Text/Verwendungszweck",
    )
    stmt = _parse_pdf(page_1)
    assert stmt.account_id == "DE00123456780000099999"


def test_mention_of_a_periodic_depot_statement_is_not_its_title():
    page_1 = PAGE_1.replace(
        "Kontotyp Girokonto\n",
        "Kontotyp Girokonto\nIhren Jahresdepotauszug finden Sie im OnlineArchiv.\n",
    )
    stmt = _parse_pdf(page_1)
    assert stmt.account_id == "DE00123456780000099999"
