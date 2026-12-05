"""Rules part: plain code for everything with a clear answer. No AI in this file.
Same input -> same answer, every time, and the finance team can read every rule.
"""
import re
from difflib import SequenceMatcher
from typing import NamedTuple

# A cut of up to Rs. 100 is rounding, not a real cut.
TOLERANCE = 100
# Amounts that differ by up to Rs. 1 are the same amount (rounding on the letter).
AMOUNT_TOLERANCE = 1
# The kinds of cut the policy allows: no appeal needed.
FAIR = {"ROOM_LIMIT", "NOT_COVERED_ITEMS", "PATIENT_SHARE"}
# A cut of this kind must come out of this line of the itemised bill (db.HEADS): it can never be bigger than the line.
BILL_HEAD = {"ROOM_LIMIT": "Room rent", "NOT_COVERED_ITEMS": "Consumables (gloves, masks, syringes)"}
# How alike two names must be to count as the same person.
NAME_MATCH = 0.8
NAME_ONLY_MATCH = 0.92   # stricter when the billed amount does not back the name up


class Match(NamedTuple):
    index: int          # row of the claim in the claims table
    how: str            # 'claim number' | 'name + amount' | 'name only'
    flags: list         # things a person must look at before trusting this match


# The last group of digits of a number. Example: 'HSP-1011' / 'NMH/HSP-1011' / '1011' -> 1011; None -> None.
def number(text):
    found = re.findall(r"\d+", str(text or ""))
    return int(found[-1]) if found else None


def _tokens(name):
    return re.sub(r"[^a-z ]", " ", str(name).lower()).split()


def _token_score(t, u):
    if t == u:
        return 1.0
    if len(t) == 1 or len(u) == 1:                      # an initial: 'P.' ~ 'Pooja'
        return 0.9 if t[0] == u[0] else 0.0
    return SequenceMatcher(None, t, u).ratio()


# Scores from 0 to 1 how alike two names are. Example: 'aanjali sharma' vs 'Anjali Sharma' -> 0.96.
def similar(a, b):
    """0..1. Order-free (surname first is fine: 'MISHRA SANJAY' = 'Sanjay Mishra'), typo-tolerant ('nitin saaxena' ~
    'Nitin Saxena') and initial-aware ('P. Desai' ~ 'Pooja Desai', 'Sunita R.' ~ 'Sunita Rao'). Missing words cost score."""
    x, y = _tokens(a), _tokens(b)
    if not x or not y:
        return 0.0
    if len(x) > len(y):
        x, y = y, x
    left, total = list(y), 0.0
    for t in x:                                         # pair every word of the shorter name with its best partner
        best = max(left, key=lambda u: _token_score(t, u))
        total += _token_score(t, best)
        left.remove(best)
    return total / len(y)


# Does the insurer named in the e-mail look like the claim's insurer? 'Arogya Plus TPA Services' ~ 'Arogya Plus TPA'.
def same_insurer(hms_insurer, letter_insurer):
    first = (_tokens(hms_insurer) or [""])[0]
    return len(first) >= 3 and first in str(letter_insurer).lower()


# Finds which HMS claim a settlement belongs to. Returns a Match, or None when there is no single clear claim.
def find_claim(letter, claims, insurer=None):
    """Which HMS claim is this letter about?
    1st: the claim number, if the letter prints one (compared as a NUMBER, never as 'ends with').
    2nd: the same billed amount + a similar patient name, and only one claim fits.
    3rd: a very similar name alone (the insurer typed a different amount), flagged for a person to check."""
    if claims.empty:
        return None
    score = {i: similar(claims.at[i, "patient_name"], letter.patient_name) for i in claims.index}
    close = lambda i: abs(claims.at[i, "amount_claimed"] - letter.billed) <= AMOUNT_TOLERANCE
    weak = None

    num = number(letter.claim_no)
    if num is not None:
        hit = claims.index[claims.claim_id.map(number) == num]
        if len(hit) == 1:
            i = hit[0]
            if close(i) or score[i] >= 0.6:
                return Match(i, "claim number", [])
            weak = i                                     # the number fits but neither name nor amount: maybe an insurer ref

    def best_of(candidates, minimum):
        """The best-scoring candidate, only if it clearly beats the runner-up (otherwise it is ambiguous)."""
        ranked = sorted(candidates, key=lambda i: (score[i], same_insurer(claims.at[i, "insurer"], insurer)), reverse=True)
        if not ranked or score[ranked[0]] < minimum:
            return None
        if len(ranked) > 1 and score[ranked[0]] - score[ranked[1]] < 0.05:
            return None
        return ranked[0]

    i = best_of([i for i in claims.index if close(i)], NAME_MATCH)
    if i is not None:
        return Match(i, "name + amount", [])
    i = best_of(list(claims.index), NAME_ONLY_MATCH)
    if i is not None:
        return Match(i, "name only", [f"Billed on the letter (Rs. {letter.billed:,.0f}) differs from the HMS "
                                      f"(Rs. {claims.at[i, 'amount_claimed']:,.0f})"])
    if weak is not None:
        return Match(weak, "claim number", ["Claim number matches but the patient name and the billed amount do not: "
                                            "check the letter"])
    return None


# Checks one settlement against the HMS bill. Returns warnings for a person; an empty list means nothing odd.
def check(letter, billed, cut, bill):
    """billed = what the HMS billed; cut = billed - paid; bill = {head: amount} of the itemised bill."""
    flags = []
    if abs(letter.billed - billed) > AMOUNT_TOLERANCE:
        flags.append(f"Billed on the letter (Rs. {letter.billed:,.0f}) differs from the HMS (Rs. {billed:,.0f})")
    if cut < -AMOUNT_TOLERANCE:
        flags.append(f"Paid (Rs. {letter.paid:,.0f}) is MORE than billed (Rs. {billed:,.0f})")
    head = BILL_HEAD.get(letter.category)
    if cut > TOLERANCE and head and head in bill and cut > bill[head]:
        flags.append(f"Cut (Rs. {cut:,.0f}) is bigger than '{head}' on the bill (Rs. {bill[head]:,.0f}): "
                     f"the insurer cut more than it says it cut")
    return flags


# Labels a settlement. Example: cut 78,400 for 'OTHER' -> UNFAIR_CUT; cut 0 -> PAID_FULL.
def decide(cut, category):
    """Paid in full, a fair cut (policy allows it), or an unfair cut (worth an appeal)."""
    if cut <= TOLERANCE:
        return "PAID_FULL"
    return "FAIR_CUT" if category in FAIR else "UNFAIR_CUT"
