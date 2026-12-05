"""Starts the hospital as it works TODAY (branch main): Nirmaya Mail, the legacy HMS and the Insurer Desk (demo),
each as its own process, like separate servers in real life.
Run: python start_legacy.py      Stop: Ctrl+C       Reset the demo data first with: python demo/seed.py
Each service writes its output to logs/<name>.log.
"""
from _launcher import launch

# The three systems to start: each with its script and port.
SERVICES = [  # (name, script, port, what it is)
    ("Nirmaya Mail", "mail_portal/backend/server.py", 8025, "webmail  (SMTP on port 2525)"),
    ("Nirmaya HMS", "legacy_system/backend/app.py", 8061, "the hospital's HMS (original)"),
    ("Insurer Desk", "demo/insurer_desk/app.py", 8070, "DEMO TOOL: plays the insurers"),
]

# Runs when this file is started directly.
if __name__ == "__main__":
    launch(SERVICES)
