"""The Claim Reconciliation tab's backend (a Flask blueprint, registered by app.py).
  POST /api/reconcile        import NEW insurer e-mails -> ClaimTrail reads, matches, decides -> results (HMS is NOT changed)
  GET  /api/reconcile/results  the results of earlier runs (so a page refresh does not lose them)
  GET  /api/reconcile/status   is the AI key set? how many claims are waiting to be posted?
  POST /api/reconcile/post   staff press Post: write the checked results into the Claims Register (the ONLY place HMS is changed)
  GET  /letters/<file>       the saved insurer PDF / e-mail a result came from
The AI code is imported lazily, so a missing AI package or key breaks only this tab, never the rest of the HMS.
"""
import json
import math
import os
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

import pandas as pd
from dotenv import find_dotenv, load_dotenv
from flask import Blueprint, jsonify, request, send_from_directory
from pandas.errors import EmptyDataError
from werkzeug.exceptions import HTTPException

import db  # the HMS database helpers

CLAIMTRAIL = Path(__file__).resolve().parents[1] / "claimtrail"
OUT = CLAIMTRAIL / "output"
INBOX, PROCESSED, RESULTS = OUT / "inbox", OUT / "processed.json", OUT / "results.csv"
sys.path.insert(0, str(CLAIMTRAIL))
load_dotenv(find_dotenv(usecwd=True))
os.environ.setdefault("HMS_URL", f"http://localhost:{os.getenv('PORT', '8061')}")

POSTABLE = {"PAID_FULL", "FAIR_CUT", "UNFAIR_CUT"}   # results that can be written to the register
AUTO_STATUS = "AUTO-RECONCILED"                      # claim status after Post (staff-typed ones stay SETTLEMENT ENTERED)
reconcile_api = Blueprint("reconcile", __name__)
_busy = threading.Lock()                             # one import or post at a time (two clicks must not race)


@reconcile_api.errorhandler(Exception)
def handle_error(e):
    if isinstance(e, HTTPException):          # a 404 / 405 is the caller's mistake, not a server error: keep its status
        return jsonify(error=e.description), e.code
    traceback.print_exc()
    return jsonify(error=f"{type(e).__name__}: {e}"), 500


def ai_ready():
    return bool(os.getenv("LLM_API_KEY") or os.getenv("EURI_API_KEY"))


def read_results():
    try:
        return pd.read_csv(RESULTS) if RESULTS.exists() else None
    except EmptyDataError:
        return None


def as_rows(df):
    """Results as a list of dicts (empty cells and NaN/Inf become null), with each claim's LIVE status from the HMS."""
    if df is None or df.empty:
        return []
    live = {r["claim_id"]: r["status"] for r in db.rows("SELECT claim_id, status FROM claims")}
    df = df.assign(status=df.claim_id.map(live).fillna(df.status))
    records = df.astype(object).where(df.notna(), None).to_dict("records")
    for row in records:
        for k, v in row.items():
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                row[k] = None
        row["new"] = bool(row.get("new"))
        row["posted"] = row["status"] == AUTO_STATUS
        row["postable"] = bool(row["status"] == "SUBMITTED" and row.get("letter_file") and row.get("result") in POSTABLE)
    return records


@reconcile_api.get("/api/reconcile/status")
def status():
    rows = as_rows(read_results())
    return jsonify(ai_ready=ai_ready(), has_results=bool(rows), waiting=sum(r["postable"] for r in rows),
                   posted=sum(r["posted"] for r in rows))


@reconcile_api.get("/api/reconcile/results")
def results():
    return jsonify(rows=as_rows(read_results()))


@reconcile_api.post("/api/reconcile")
def reconcile():
    if not ai_ready():
        return jsonify(error="No AI key set. Put LLM_API_KEY in the .env file, then restart: python start_integration.py"), 503
    if not _busy.acquire(blocking=False):
        return jsonify(error="A reconciliation is already running. Wait for it to finish."), 409
    try:
        import connectors  # lazy: imports pandas/pypdf only
        import pipeline    # lazy: imports pydantic-ai / openai
        done = json.loads(PROCESSED.read_text()) if PROCESSED.exists() else {}
        log = []
        try:
            emails = connectors.fetch_emails(INBOX, skip=done, log=log.append)
            df, handled, unmatched = pipeline.run(emails, out=OUT, log=log.append, previous=read_results())
        except OSError as e:
            return jsonify(error=f"Can't reach the billing mailbox or the HMS export ({e}). "
                                 "Start everything with: python start_integration.py"), 503

        already, now = len(done), datetime.now().isoformat(timespec="minutes")
        done.update({e["id"]: {"file": e["file"], "at": now} for e in emails if e["file"] in handled})
        PROCESSED.parent.mkdir(parents=True, exist_ok=True)
        PROCESSED.write_text(json.dumps(done, indent=1))
        return jsonify(log=log, letters=len(emails), already=already, filled=int(df["new"].sum()),
                       pending=len(emails) - len(handled), unmatched=unmatched, rows=as_rows(df))
    finally:
        _busy.release()


@reconcile_api.post("/api/reconcile/post")
def post():
    """Write results into the Claims Register. Body: {"claim_ids": [...]} = exactly those the person ticked.
    Without a list: every result that has no warning. A claim that is no longer SUBMITTED (somebody typed it in
    meanwhile) is never overwritten: the HMS status is checked again here, not trusted from the results file."""
    body = request.get_json(silent=True) or {}
    wanted = body.get("claim_ids")
    df = read_results()
    if df is None or df.empty:
        return jsonify(error="Nothing to post: import the letters first."), 400
    df = df[df.letter_file.notna() & df.result.isin(POSTABLE)]
    df = df[df.claim_id.isin(wanted)] if wanted is not None else df[df["flags"].fillna("") == ""]
    if not _busy.acquire(blocking=False):
        return jsonify(error="A reconciliation is already running. Wait for it to finish."), 409
    try:
        posted, skipped, now = 0, 0, datetime.now().isoformat(timespec="minutes")
        for r in df.to_dict("records"):
            live = db.rows("SELECT status FROM claims WHERE claim_id = ?", r["claim_id"])
            if not live or live[0]["status"] != "SUBMITTED":
                skipped += 1
                continue
            appeal = r.get("appeal_letter")
            db.save_settlement(r["claim_id"], int(round(r["paid"])), int(round(max(r["cut"], 0))),
                               r["reason"] if isinstance(r["reason"], str) else "", "ClaimTrail", now,
                               result=r["result"], letter=r["letter_file"],
                               appeal=appeal if isinstance(appeal, str) and appeal else None, status=AUTO_STATUS)
            posted += 1
        return jsonify(posted=posted, skipped=skipped)
    finally:
        _busy.release()


@reconcile_api.get("/letters/<path:name>")
def letter(name):
    """The saved insurer PDF / e-mail. send_from_directory refuses '../' paths. Insurer-supplied HTML is served with a
    sandbox policy: it is untrusted content and must never run scripts with the HMS's own origin."""
    resp = send_from_directory(INBOX, name)
    if not name.lower().endswith(".pdf"):   # (Chrome's PDF viewer does not work inside a CSP sandbox, and a PDF runs no scripts here)
        resp.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp
