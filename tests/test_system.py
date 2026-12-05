"""End to end: real HMS + real mail API + real PDFs + the rules + posting; only the AI is the test double."""
import asyncio
import json
from types import SimpleNamespace

import pandas as pd

import db
import fake_ai
import reconcile
import server as mail_server


def run(client):
    r = client.post("/api/reconcile", json={})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def row(out, claim_id):
    return next(r for r in out["rows"] if r["claim_id"] == claim_id)


def test_blueprint_is_registered(hms):
    """The integrated app.py was a copy of the legacy one: none of these routes existed."""
    for method, path in (("get", "/api/reconcile/status"), ("get", "/api/reconcile/results"), ("post", "/api/reconcile")):
        assert getattr(hms, method)(path).status_code != 404, path


def test_import_reads_all_six_formats_and_fills_all_30_claims(hms):
    out = run(hms)
    assert (out["letters"], out["filled"], out["pending"], out["unmatched"]) == (21, 30, 0, [])
    anjali = row(out, "HSP-1011")                                   # the README's example
    assert (anjali["name_on_letter"], anjali["matched_by"], anjali["paid"], anjali["cut"], anjali["result"]) == \
           ("aanjali sharma", "name + amount", 233200, 78400, "UNFAIR_CUT")
    assert "Investigation" in anjali["reason"] and anjali["appeal_letter"]
    assert row(out, "HSP-1008")["result"] == "FAIR_CUT"            # Kavach: non-payable gloves and masks
    assert row(out, "HSP-1003")["matched_by"] == "name + amount"   # 'P. Desai' (initials) -> Pooja, not Priya
    assert row(out, "HSP-1019")["matched_by"] == "claim number"    # surname-first 'MISHRA SANJAY'
    assert sum(r["result"] == "UNFAIR_CUT" for r in out["rows"]) == fake_ai.calls["draft"] > 0


def test_cut_bigger_than_its_bill_line_gets_a_warning_and_is_not_posted_by_default(hms):
    out = run(hms)
    nitin = next(r for r in out["rows"] if r["name_on_letter"] == "nitin saaxena")
    assert "bigger than" in nitin["flags"]
    posted = hms.post("/api/reconcile/post", json={}).get_json()
    assert posted["posted"] == 29                                  # all except the flagged one
    assert db.rows("SELECT status FROM claims WHERE claim_id = ?", nitin["claim_id"])[0]["status"] == "SUBMITTED"
    # ...but a person who checked the letter can tick it and post it
    assert hms.post("/api/reconcile/post", json={"claim_ids": [nitin["claim_id"]]}).get_json()["posted"] == 1


def test_second_import_is_incremental_and_free(hms):
    run(hms)
    reads = fake_ai.calls["read"]
    again = run(hms)
    assert (again["letters"], again["already"], again["filled"]) == (0, 21, 0)
    assert fake_ai.calls["read"] == reads                            # no e-mail is read (and paid for) twice
    assert len(again["rows"]) == 30                                  # earlier results are kept


def test_ai_failure_is_retried_next_time_not_lost(hms):
    fake_ai.calls["fail_next"] = 21                                  # the gateway is down for the first run
    first = run(hms)
    assert (first["filled"], first["pending"]) == (0, 21) and any("could not read" in l for l in first["log"])
    second = run(hms)
    assert (second["filled"], second["pending"]) == (30, 0)


def test_unmatched_letter_is_reported_and_not_re_read(hms):
    db.run("UPDATE patients SET name = 'Somebody Else' WHERE uhid = (SELECT uhid FROM claims WHERE claim_id = 'HSP-1011')")
    first = run(hms)
    assert [u["patient_name"] for u in first["unmatched"]] == ["aanjali sharma"] and first["pending"] == 1
    reads = fake_ai.calls["read"]
    run(hms)
    assert fake_ai.calls["read"] == reads                            # the cached reading is reused: no second AI bill


def test_post_writes_the_register_and_never_overwrites_a_hand_entry(hms):
    run(hms)
    # a clerk types HSP-1011 by hand between Import and Post
    assert hms.post("/api/claims/HSP-1011/settlement", json={"paid": "233200", "reason": "typed"}).status_code == 200
    res = hms.post("/api/reconcile/post", json={}).get_json()
    assert res["skipped"] == 1 and res["posted"] >= 28
    c = hms.get("/api/claims/HSP-1011").get_json()["claim"]
    assert (c["status"], c["reason"], c["entered_by"]) == ("SETTLEMENT ENTERED", "typed", "BILLING02")
    c = hms.get("/api/claims/HSP-1008").get_json()["claim"]
    assert (c["status"], c["entered_by"], c["result"], c["deduction"]) == ("AUTO-RECONCILED", "ClaimTrail", "FAIR_CUT", 9300)
    assert hms.post("/api/reconcile/post", json={}).get_json()["posted"] == 0   # posting twice changes nothing


def test_posted_rows_survive_a_refresh_and_are_no_longer_postable(hms):
    run(hms)
    hms.post("/api/reconcile/post", json={})
    rows = hms.get("/api/reconcile/results").get_json()["rows"]
    assert any(r["posted"] for r in rows) and not any(r["posted"] and r["postable"] for r in rows)


def test_letters_are_served_but_never_outside_the_inbox(hms):
    out = run(hms)
    pdf = row(out, "HSP-1019")["letter_file"]
    assert hms.get(f"/letters/{pdf}").status_code == 200
    assert hms.get("/letters/../results.csv").status_code == 404
    html = row(out, "HSP-1004")["letter_file"]                       # Swasthya: the settlement is in the e-mail body
    assert "sandbox" in hms.get(f"/letters/{html}").headers["Content-Security-Policy"]


def test_settlement_endpoint_validates_instead_of_corrupting_the_register(hms):
    assert hms.post("/api/claims/HSP-9999/settlement", json={"paid": 1}).status_code == 404     # was: ghost settlement
    assert hms.post("/api/claims/HSP-1001/settlement", json={"paid": "abc"}).status_code == 400
    assert hms.post("/api/claims/HSP-1001/settlement", json={"paid": 99999999}).status_code == 400
    ok = hms.post("/api/claims/HSP-1001/settlement", json={"paid": 100000}).get_json()
    assert ok["deduction"] == db.rows("SELECT billed FROM claims WHERE claim_id='HSP-1001'")[0]["billed"] - 100000


def test_new_patient_and_claim_are_saved_together_or_not_at_all(hms):
    bad = hms.post("/api/patients", json={"name": "A B", "insurer": "Arogya Plus TPA", "bill": []})
    assert bad.status_code == 400 and not db.rows("SELECT * FROM patients WHERE name = 'A B'")
    good = hms.post("/api/patients", json={"name": "A B", "insurer": "Arogya Plus TPA", "bill": [{"head": "Room rent", "amount": 5000}]})
    assert good.get_json()["claim_id"] == "HSP-1031"


def test_mail_server_accepts_the_insurers_address():
    """The mail server used to accept only @nirmaya-hospital.com, so every insurer e-mail (.example) was refused."""
    inbox, env = mail_server.Inbox(), SimpleNamespace(rcpt_tos=[])
    ok = asyncio.run(inbox.handle_RCPT(None, None, env, "Billing@Nirmaya-Hospital.example", []))
    no = asyncio.run(inbox.handle_RCPT(None, None, env, "someone@else.example", []))
    assert ok.startswith("250") and no.startswith("550")


def test_ai_not_configured_gives_a_clear_error_not_a_crash(hms, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY")
    r = hms.post("/api/reconcile", json={})
    assert r.status_code == 503 and "LLM_API_KEY" in r.get_json()["error"]
    assert hms.get("/api/patients").status_code == 200               # the rest of the HMS is untouched
