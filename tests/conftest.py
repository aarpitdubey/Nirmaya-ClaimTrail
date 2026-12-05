"""Test setup: the REAL HMS and the REAL mail API run as HTTP servers on free ports (so connectors, PDF reading, rules,
pipeline and posting are all exercised for real); only the AI is replaced by tests/fake_ai.py."""
import io
import os
import shutil
import socket
import sys
import tempfile
import threading
from pathlib import Path

import logging

import pytest

logging.getLogger("werkzeug").setLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="claimtrail_tests_"))


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


HMS_PORT, MAIL_PORT = _free_port(), _free_port()
os.environ.update(HMS_DB=str(TMP / "hms.db"), HMS_URL=f"http://127.0.0.1:{HMS_PORT}", MAIL_URL=f"http://127.0.0.1:{MAIL_PORT}",
                  LLM_API_KEY="test-key")
for sub in ("tests", "mail_portal/backend", "integration/backend", "integration/claimtrail"):
    sys.path.insert(0, str(ROOT / sub))

import fake_ai  # noqa: E402
sys.modules["ai"] = fake_ai      # the pipeline does `import ai` / `import llm`: give it the test double
sys.modules["llm"] = fake_ai

import connectors  # noqa: E402
import db  # noqa: E402
import pipeline  # noqa: E402
import reconcile  # noqa: E402
import server as mail_server  # noqa: E402
import store  # noqa: E402
from app import make_app  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
from pypdf import PdfReader  # noqa: E402

# Names as the HMS holds them (the letters misspell or abbreviate them). Test data only.
CANONICAL = {"aanjali sharma": "Anjali Sharma", "nehaa kapoor": "Neha Kapoor", "nitin saaxena": "Nitin Saxena",
             "mohaammed irfan": "Mohammed Irfan", "maanoj tiwari": "Manoj Tiwari", "P. Desai": "Pooja Desai",
             "R. Gupta": "Rahul Gupta", "A. Jain": "Amit Jain", "A. Verma": "Anil Verma", "R. Chauhan": "Rohit Chauhan",
             "Sunita R.": "Sunita Rao", "Meena I.": "Meena Iyer", "Arjun M.": "Arjun Mehta", "Geeta P.": "Geeta Patil",
             "Swati K.": "Swati Kulkarni"}
INSURER = {"Suraksha": "Suraksha Health Insurance Ltd.", "Arogya": "Arogya Plus TPA", "Jeevan": "Jeevan Raksha Insurance Co.",
           "Kavach": "Kavach General Insurance", "Swasthya": "Swasthya Bharat TPA", "Sanjeevani": "Sanjeevani General Insurance Ltd."}
# Claim numbers of the letters that print none (Arogya, Jeevan). Anjali Sharma is HSP-1011, as in the README.
FREE_IDS = {"Arogya": [1005, 1017, 1023, 1029], "Jeevan": [1003, 1009, 1015, 1021, 1027]}
LOW_CONSUMABLES = "nitin saaxena"   # this claim's bill has FEWER consumables than the insurer cut: ClaimTrail must warn


def mailbox_texts():
    """(file-name-like key, the text ClaimTrail gives the AI) for every fixture e-mail, oldest first."""
    for m in reversed(store.list_messages()):
        f = store.get(m["id"], mark_read=False)
        text = f"From: {f['from']}\nSubject: {f['subject']}\nDate: {f['date']}\n\n{f['body']}"
        for a in m["attachments"]:
            text += "\n\n--- Attached PDF ---\n" + "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(store.attachment(m["id"], a))).pages)
        yield text


def seed_hms():
    """30 patients with claims that match the fixture e-mails (letters misspell the names, the HMS has the right ones)."""
    db.DB.unlink(missing_ok=True)
    free = {k: iter(v) for k, v in FREE_IDS.items()}
    n = 0
    for text in mailbox_texts():
        got = fake_ai.read_email(text)
        key = next(k for k in INSURER if k in got.insurer)
        for s in got.settlements:
            claim_no = 1011 if s.patient_name == "aanjali sharma" else \
                int(s.claim_no.split("-")[-1].split("/")[-1].replace("HSP", "")) if s.claim_no else next(free[key])
            name = CANONICAL.get(s.patient_name) or (" ".join(reversed(s.patient_name.title().split())) if key == "Suraksha" else s.patient_name)
            n += 1
            consumables = 5000 if s.patient_name == LOW_CONSUMABLES else 25000
            bill = [{"head": "Doctor & surgeon fees", "amount": int(s.billed) - consumables - 20000},
                    {"head": "Room rent", "qty": 4, "rate": 5000, "amount": 20000},
                    {"head": "Consumables (gloves, masks, syringes)", "amount": consumables}]
            db.register_patient((f"NMH{260100 + n}", name, 40, "9000000000", "General Medicine", "Dr. P. Joshi", "x", "2026-09-01",
                                 "2026-09-05", INSURER[key], f"POL{n}"),
                                (f"HSP-{claim_no}", INSURER[key], int(s.billed), "2026-09-06"), bill)
    assert n == 30


@pytest.fixture(scope="session", autouse=True)
def servers():
    shutil.copytree(ROOT / "tests" / "fixtures" / "maildir", TMP / "maildir")
    store.MAILDIR = TMP / "maildir"
    started = []
    for port, flask_app in ((HMS_PORT, make_app(ROOT / "integration" / "frontend")), (MAIL_PORT, mail_server.app)):
        srv = make_server("127.0.0.1", port, flask_app, threaded=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append(srv)
    yield
    for srv in started:
        srv.shutdown()


@pytest.fixture()
def hms(monkeypatch):
    """A fresh HMS (30 claims, all SUBMITTED), no earlier ClaimTrail output, AI counters at zero."""
    seed_hms()
    out = TMP / "output"
    shutil.rmtree(out, ignore_errors=True)
    monkeypatch.setattr(reconcile, "OUT", out)
    monkeypatch.setattr(reconcile, "INBOX", out / "inbox")
    monkeypatch.setattr(reconcile, "PROCESSED", out / "processed.json")
    monkeypatch.setattr(reconcile, "RESULTS", out / "results.csv")
    fake_ai.calls.update(read=0, draft=0, fail_next=0)
    return make_app(ROOT / "integration" / "frontend").test_client()
