"""TEST DOUBLE for integration/claimtrail/ai.py (and llm.py). It reads the six insurer formats of the demo with regular
expressions so the whole pipeline can be tested offline, for free and deterministically. It is NEVER used in the real
system: there the AI reads the e-mails (that is the whole point of ClaimTrail)."""
import re
from dataclasses import asdict, dataclass

READY = True
NO_KEY = "no key"
calls = {"read": 0, "draft": 0, "fail_next": 0}


@dataclass
class Settlement:
    claim_no: str | None
    patient_name: str
    billed: float
    paid: float
    reason: str
    category: str
    insurer_ref: str | None = None

    def model_dump(self):
        return asdict(self)


@dataclass
class Email:
    insurer: str
    settlements: list


def _n(x):
    return float(x.replace(",", ""))


def _category(reason):
    r = reason.lower()
    if "gloves" in r or "non-payable" in r:
        return "NOT_COVERED_ITEMS"
    return "ROOM_LIMIT" if "room" in r else "PATIENT_SHARE" if "co-pay" in r else "OTHER"


def _s(claim_no, name, billed, paid, reason):
    reason = "" if reason.strip() in ("-", "Nil", "NIL", "") or "full" in reason.lower() else reason.strip()
    return Settlement(claim_no, name.strip(), billed, paid, reason, _category(reason))


def read_email(text):
    calls["read"] += 1
    if calls["fail_next"]:
        calls["fail_next"] -= 1
        raise TimeoutError("fake gateway timeout")
    t = re.sub(r"[ \t]+", " ", text.replace("\r", ""))
    flat = re.sub(r"\s+", " ", t)
    out, insurer = [], re.search(r"From: ([^<\n]+)", t).group(1).strip()
    if "Claim No HSP" in t:                                                              # Suraksha: key/value table
        g = lambda k: re.search(rf"^{k} (.+)$", t, re.M).group(1)
        out.append(_s(g("Claim No"), g("Patient"), _n(g("Amount claimed")), _n(g("Amount approved")), g("Reason")))
    elif "Disallowance:" in flat:                                                         # Arogya: sentence, no claim number
        m = re.search(r"claim of (.+?) \(admitted.*?Bill amount Rs\. ([\d,]+)/- ; approved Rs\. ([\d,]+)/-\. Disallowance: (.*?)\. ", flat)
        out.append(_s(None, m.group(1), _n(m.group(2)), _n(m.group(3)), m.group(4)))
    elif "Amount settled" in t:                                                           # Jeevan: initials only, no claim number
        m = re.search(r"claim of (.+?) \(admitted", flat)
        out.append(_s(None, m.group(1), _n(re.search(r"claimed by hospital : INR ([\d,.]+)", t).group(1)),
                      _n(re.search(r"settled : INR ([\d,.]+)", t).group(1)), re.search(r"Remarks : (.+)", t).group(1)))
    elif "Insured:" in t:                                                                 # Sanjeevani: several patients
        for m in re.finditer(r"Insured: (.+?) \| Hospital bill ref: (HSP-\d+)\n.*?\nRs\. ([\d,]+) Rs\. ([\d,]+) Rs\. ([\d,]+) (.+)", t):
            out.append(_s(m.group(2), m.group(1), _n(m.group(3)), _n(m.group(4)), "" if _n(m.group(5)) == 0 else m.group(6)))
    elif "Short-paid reason" in t:                                                        # Swasthya: table, several patients
        for m in re.finditer(r"^\d+ \| (.+?) \| (HSP/\d+) \| ([\d,]+) \| ([\d,]+) \| (.+)$", t, re.M):
            out.append(_s(m.group(2), m.group(1), _n(m.group(3)), _n(m.group(4)), m.group(5)))
    elif "Hosp. Ref" in t:                                                                # Kavach: remittance rows
        for m in re.finditer(r"^(.+?) (NMH/HSP-\d+) ([\d,]+) ([\d,]+) ([\d,]+) (.+)$", t, re.M):
            out.append(_s(m.group(2), m.group(1), _n(m.group(3)), _n(m.group(5)), m.group(6)))
    return Email(insurer, out)


def draft_appeal(c):
    calls["draft"] += 1
    return f"Dear {c['insurer']}, please reconsider claim {c['claim_id']} ({c['patient_name']}): Rs. {c['cut']:,.0f} short."
