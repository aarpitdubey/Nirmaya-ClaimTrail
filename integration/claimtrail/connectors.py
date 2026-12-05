"""How ClaimTrail connects to the hospital's systems. READ-ONLY: it never changes HMS or the mailbox
(writing results into HMS happens only in integration/backend/reconcile.py, when staff press Post).
  1. HMS export (CSV over HTTP)    -> what the hospital billed: one row per claim, and each claim's itemised bill
  2. Mailbox API (JSON over HTTP)  -> the insurers' e-mails: body text and PDF attachments
In real life: (1) an HMS report export or a read-only database view; (2) the Gmail API, Microsoft Graph or IMAP.
"""
import hashlib
import html
import io
import json
import os
import re
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

import pandas as pd
from pypdf import PdfReader

# Where the HMS and the mail server are running.
HMS_URL = os.getenv("HMS_URL", "http://localhost:8061")
MAIL_URL = os.getenv("MAIL_URL", "http://localhost:8025")
TIMEOUT = 20   # seconds: a stuck server must not hang the HMS page forever


# Downloads a web address and returns the raw bytes.
def get(url):
    with urlopen(url, timeout=TIMEOUT) as res:
        return res.read()


# Gets every claim from the HMS export (what the hospital billed).
def fetch_claims():
    """All claims from the HMS export: claim_id, patient_name, insurer, admission_date, amount_claimed, status."""
    return pd.read_csv(io.BytesIO(get(f"{HMS_URL}/export/claims.csv")))


# Gets every claim's itemised bill from the HMS export.
def fetch_bills():
    """{claim_id: {head: amount}}: the itemised bill the hospital sent with each claim (used to sanity-check cuts)."""
    df = pd.read_csv(io.BytesIO(get(f"{HMS_URL}/export/bill_items.csv")))
    bills = {}
    for r in df.itertuples():
        bills.setdefault(r.claim_id, {}).setdefault(r.head, 0)
        bills[r.claim_id][r.head] += int(r.amount)
    return bills


# Gets the list of e-mails in the billing mailbox, newest first.
def list_messages():
    """The e-mails in the billing mailbox (sender, subject, date, attachment names), newest first."""
    return json.loads(get(f"{MAIL_URL}/api/messages"))["messages"]


# Pulls the text out of a PDF. Example: arogya_letter.pdf -> 'We have processed the claim of aanjali sharma ...'.
def pdf_text(path):
    """The text inside a PDF (plain code, no AI: the AI then makes sense of it). '' if it has no text layer."""
    pages = PdfReader(path).pages
    return "\n".join((page.extract_text() or "") for page in pages).strip()


# Turns an HTML e-mail into plain text for the AI.
def html_text(markup):
    return html.unescape(re.sub(r"(?s)<(script|style).*?</\1>|<[^>]+>", " ", markup or "")).strip()


# A file name that is safe to create inside `folder`, whatever the sender called the attachment.
def safe_name(msg_id, name):
    """'../../x.pdf' -> 'x.pdf'. A short hash of the e-mail id keeps two attachments with the same name apart."""
    base = re.sub(r"[^A-Za-z0-9._-]", "_", Path(str(name).replace("\\", "/")).name) or "attachment"
    return f"{hashlib.sha1(msg_id.encode()).hexdigest()[:6]}_{base}"


# Downloads the e-mails not processed yet, as text for the AI plus a saved copy to open.
def fetch_emails(folder, skip=(), log=print):
    """Every e-mail NOT in `skip` (ids already processed), as {id, file, text}:
    text = what the AI reads (subject + body + the text of each PDF attachment);
    file = a copy saved in `folder` for people to open (the PDF, or the e-mail body as .html if there is no PDF).
    One broken e-mail is logged and skipped: it never stops the others.
    (Real-world equivalent: an IMAP search for new mail, or Gmail history.)"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    emails = []
    for m in reversed(list_messages()):                 # oldest first: if a claim is settled twice, the newest e-mail wins
        if m["id"] in skip:
            continue
        try:
            api = f"{MAIL_URL}/api/messages/{quote(m['id'])}"
            msg = json.loads(get(api + "?peek=1"))     # peek: don't mark it as read for the billing staff
            body = msg["body"] or html_text(msg["html"])
            text, file = f"From: {msg['from']}\nSubject: {msg['subject']}\nDate: {msg['date']}\n\n{body}", None
            for name in msg["attachments"]:
                if name.lower().endswith(".pdf"):
                    saved = safe_name(m["id"], name)
                    (folder / saved).write_bytes(get(f"{api}/attachments/{quote(name)}"))
                    text += f"\n\n--- Attached PDF: {name} ---\n{pdf_text(folder / saved) or '(no text in this PDF: scanned image?)'}"
                    file = file or saved
            if file is None:                            # the settlement is in the e-mail body itself
                file = f"email_{re.sub(r'[^A-Za-z0-9]', '', m['id'])[:20]}.html"
                (folder / file).write_text(msg["html"] or f"<pre>{html.escape(msg['body'])}</pre>", encoding="utf-8")
            emails.append({"id": m["id"], "file": file, "text": text})
        except Exception as e:                          # a bad PDF or a mailbox hiccup on ONE e-mail
            log(f"  e-mail '{m.get('subject', m['id'])}': could not be fetched ({type(e).__name__}: {str(e)[:80]}), will retry next run")
    return emails
