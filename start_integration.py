"""Starts the hospital AFTER the FDE (branch fde-solution): Nirmaya Mail, the HMS with the Claim Reconciliation tab
and the Insurer Desk (demo), each as its own process, like separate servers in real life.
Run: python start_integration.py      Stop: Ctrl+C       Reset the demo data first with: python demo/seed.py
The AI key (LLM_API_KEY, see .env.example) goes in the .env file in this folder; ClaimTrail reads it itself.
Each service writes its output to logs/<name>.log.
"""
import os

from dotenv import find_dotenv, load_dotenv

from _launcher import launch

# The three systems to start: each with its script and port.
SERVICES = [  # (name, script, port, what it is)
    ("Nirmaya Mail", "mail_portal/backend/server.py", 8025, "webmail  (SMTP on port 2525)"),
    ("Nirmaya HMS", "integration/backend/app.py", 8061, "the hospital's HMS + Claim Reconciliation tab"),
    ("Insurer Desk", "demo/insurer_desk/app.py", 8070, "DEMO TOOL: plays the insurers"),
]


def warn_if_no_key():
    if not (os.getenv("LLM_API_KEY") or os.getenv("EURI_API_KEY")):
        print("\n  WARNING: no AI key. The HMS works, but the Claim Reconciliation tab cannot read letters.\n"
              "           Copy .env.example to .env, set LLM_API_KEY, and start again.")


# Runs when this file is started directly.
if __name__ == "__main__":
    load_dotenv(find_dotenv(usecwd=True))
    launch(SERVICES, extra_checks=[warn_if_no_key])
