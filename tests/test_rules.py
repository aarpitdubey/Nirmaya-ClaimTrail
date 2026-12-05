"""Rules are plain code: same input, same answer. These tests are the finance team's proof."""
from types import SimpleNamespace as L

import pandas as pd
import pytest

import rules


def claims():
    return pd.DataFrame([
        ("HSP-1011", "Anjali Sharma", "Arogya Plus TPA", 311600), ("HSP-11011", "Rohit Mehta", "Kavach", 90000),
        ("HSP-1003", "Pooja Desai", "Jeevan Raksha", 202000), ("HSP-1004", "Priya Desai", "Jeevan Raksha", 150000),
        ("HSP-1019", "Sanjay Mishra", "Suraksha", 211500)],
        columns=["claim_id", "patient_name", "insurer", "amount_claimed"])


def letter(**kw):
    base = dict(claim_no=None, patient_name="x", billed=0, paid=0, reason="", category="OTHER")
    return L(**{**base, **kw})


@pytest.mark.parametrize("a,b,low,high", [("aanjali sharma", "Anjali Sharma", .9, 1), ("MISHRA SANJAY", "Sanjay Mishra", .99, 1),
                                          ("P. Desai", "Pooja Desai", .9, 1), ("Anjali Sharma", "Rohit Mehta", 0, .3), ("", "A", 0, 0)])
def test_similar(a, b, low, high):
    assert low <= rules.similar(a, b) <= high


def test_claim_number_is_compared_as_a_number_not_as_a_suffix():
    # The old code used str.endswith: '1011' also matched HSP-11011 (a different patient).
    m = rules.find_claim(letter(claim_no="1011", patient_name="Anjali Sharma", billed=311600), claims())
    assert claims().at[m.index, "claim_id"] == "HSP-1011" and m.how == "claim number"
    assert rules.number("NMH/HSP-1011") == rules.number("HSP1011") == 1011


def test_no_claim_number_matches_by_name_and_amount():
    m = rules.find_claim(letter(patient_name="aanjali sharma", billed=311600), claims())
    assert (claims().at[m.index, "claim_id"], m.how) == ("HSP-1011", "name + amount")


def test_initials_are_disambiguated_by_the_amount():
    m = rules.find_claim(letter(patient_name="P. Desai", billed=202000), claims())
    assert claims().at[m.index, "claim_id"] == "HSP-1003"          # not Priya Desai


def test_same_name_different_amount_is_flagged_not_silently_matched():
    m = rules.find_claim(letter(patient_name="Anjali Sharma", billed=300000), claims())
    assert m.how == "name only" and "differs" in m.flags[0]


def test_unknown_patient_is_not_forced_onto_a_claim():
    assert rules.find_claim(letter(patient_name="Zubin Zacharias", billed=5), claims()) is None


def test_wrong_claim_number_with_wrong_name_and_amount_is_flagged():
    # e.g. the AI copied the insurer's own reference instead of the hospital's claim number
    m = rules.find_claim(letter(claim_no="1004", patient_name="Zubin Zacharias", billed=5), claims())
    assert m.flags and "check the letter" in m.flags[0]


@pytest.mark.parametrize("cut,cat,out", [(0, "OTHER", "PAID_FULL"), (100, "OTHER", "PAID_FULL"), (101, "OTHER", "UNFAIR_CUT"),
                                         (78400, "OTHER", "UNFAIR_CUT"), (9300, "NOT_COVERED_ITEMS", "FAIR_CUT"),
                                         (5000, "ROOM_LIMIT", "FAIR_CUT"), (-500, "OTHER", "PAID_FULL")])
def test_decide(cut, cat, out):
    assert rules.decide(cut, cat) == out


def test_check_flags_a_cut_bigger_than_the_bill_line_it_claims_to_come_from():
    s = letter(billed=100000, paid=85700, category="NOT_COVERED_ITEMS")
    assert rules.check(s, 100000, 14300, {"Consumables (gloves, masks, syringes)": 5000})
    assert not rules.check(s, 100000, 14300, {"Consumables (gloves, masks, syringes)": 20000})


def test_check_flags_paid_more_than_billed_and_billed_mismatch():
    flags = rules.check(letter(billed=90000, paid=120000), 100000, -20000, {})
    assert len(flags) == 2
