"""Shared by start_legacy.py and start_integration.py: starts each system as its own process and waits until it
really answers. Every service writes to logs/<name>.log, so when one fails you can see WHY."""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOGS = ROOT / "logs"


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def answers(port):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
        return True
    except Exception:
        return False


def launch(services, extra_checks=()):
    """services = [(name, script, port, what)]. Starts all, prints their state, stops them all on Ctrl+C."""
    if not (ROOT / "database" / "hms.db").exists():
        seed = ROOT / "demo" / "seed.py"
        if not seed.exists():
            sys.exit("No HMS database and demo/seed.py is missing: restore the demo/ folder (seed.py, insurer_desk/).")
        print("No HMS database yet: seeding the demo data first...")
        subprocess.run([sys.executable, str(seed)], check=True)
    for name, script, port, _ in services:
        if not (ROOT / script).exists():
            sys.exit(f"{name}: {script} not found.")
        if not port_free(port):
            sys.exit(f"{name}: port {port} is already in use (is the demo already running?). Stop it first.")
    LOGS.mkdir(exist_ok=True)
    procs = []
    for name, script, port, _ in services:
        log = open(LOGS / f"{name.lower().replace(' ', '_')}.log", "w", encoding="utf-8")
        procs.append(subprocess.Popen([sys.executable, "-u", str(ROOT / script)], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                      env={**os.environ, "PORT": str(port), "PYTHONUNBUFFERED": "1"}))
    for _ in range(20):                                   # wait up to ~10 s for every service to answer
        if all(answers(p) for (_, _, p, _), pr in zip(services, procs) if pr.poll() is None) or any(pr.poll() is not None for pr in procs):
            break
        time.sleep(0.5)
    print("\nAll systems running:\n")
    for (name, _, port, what), p in zip(services, procs):
        state = "OK  " if p.poll() is None and answers(port) else "FAIL"
        print(f"  {state} {name:15} http://localhost:{port}   {what}" + ("" if state == "OK  " else f"   -> see logs/{name.lower().replace(' ', '_')}.log"))
    for check in extra_checks:
        check()
    print("\nPress Ctrl+C to stop everything.")
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(1)
        print("A service stopped unexpectedly: see the files in logs/. Stopping the rest.")
    except KeyboardInterrupt:
        pass
    for p in procs:
        p.terminate()
    for p in procs:
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
