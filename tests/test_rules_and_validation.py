from __future__ import annotations

import pytest
from conftest import make

from rcm import extract_rules
from rcm.extract_rules import _id, _proc, digits, parse_date
from rcm.synth import KNOWN_LAYOUTS, render_pdf
from rcm.textract import pdf_text
from rcm.validate import npi_is_valid, validate


@pytest.mark.parametrize("layout", KNOWN_LAYOUTS)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_rules_read_every_field_of_a_digital_eob(layout, seed):
    eob = make(layout, seed)
    page = pdf_text(render_pdf(eob, layout))
    assert page.source == "text_layer"
    got_layout, got = extract_rules.extract(page.text)
    assert got_layout == layout
    assert got.model_dump() == eob.model_dump()
    assert validate(got) == []


def test_unknown_layout_has_no_rules():
    eob = make("harbor")
    assert extract_rules.extract(pdf_text(render_pdf(eob, "harbor")).text) == (None, None)


def test_ocr_letter_for_digit_swaps_are_undone_only_in_numbers():
    assert digits("I2O.5l") == "120.51"
    assert parse_date("O3/l4/2026").isoformat() == "2026-03-14"
    assert parse_date("October 26, 2026").isoformat() == "2026-10-26"


def test_modifier_and_quantity_run_together_by_ocr():
    assert _proc("99214") == ("99214", None, None)
    assert _proc("99214-25") == ("99214", "25", None)
    assert _proc("99213-251") == ("99213", "25", 1)
    assert _proc("G0439") == ("G0439", None, None)


def test_an_id_split_in_two_by_ocr_is_joined():
    assert _id(r"Member #:", "Member #: BPM9681 12954\nClaim ID: 1") == "BPM968112954"
    assert _id(r"Claim #:", "Patient Account #: CPT-15999 Claim #: 2026051 168805") == "2026051168805"
    assert _id(r"Member ID:", "Member ID: NWH123456789") == "NWH123456789"


def test_npi_check_digit():
    assert npi_is_valid("1234567893")  # the CMS example NPI
    assert not npi_is_valid("1234567890")
    assert not npi_is_valid("123456789")


def rules_of(eob):
    return {i.rule for i in validate(eob)}


def test_business_rules_catch_misread_amounts():
    eob = make("northwind", 3)
    eob.lines[0].paid += 10
    assert "line_balance" in rules_of(eob)
    assert "totals_match" not in rules_of(make("northwind", 3))


def test_business_rules_catch_a_wrong_total():
    eob = make("bluepeak", 4)
    eob.total_billed += 1
    assert rules_of(eob) == {"totals_match"}


def test_em_visit_with_more_than_one_unit_is_flagged():
    eob = make("cedar", 5)
    eob.lines[0].cpt, eob.lines[0].units = "99214", 11
    assert "em_units" in rules_of(eob)


def test_member_id_in_the_wrong_format_is_flagged():
    eob = make("bluepeak", 6)
    eob.member_id = eob.member_id[:7]
    assert rules_of(eob) == {"member_id_format"}


def test_unknown_reason_code_is_flagged():
    eob = make("northwind", 8)
    eob.lines[0].adjustment_codes = [*eob.lines[0].adjustment_codes, "CO-999"]
    assert rules_of(eob) == {"carc_unknown"}


def test_a_reduction_needs_a_contractual_code():
    eob = make("northwind", 8)
    ln = next(ln for ln in eob.lines if ln.billed > ln.allowed)
    ln.adjustment_codes = [c for c in ln.adjustment_codes if c.startswith("PR-")]
    assert rules_of(eob) == {"adjustment_explained"}
