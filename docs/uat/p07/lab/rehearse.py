"""One private work folder per rehearsal. No external targets or saved accounts."""

import os
import signal
import socket
import subprocess as sp
import sys
import time
from pathlib import Path

LAB = Path(__file__).resolve().parent
ROOT = LAB.parents[3]


def run():
    os.umask(0o077)
    if os.getenv("MEDARCHIVE_ENVIRONMENT") == "production" or not __debug__:
        raise RuntimeError("Test mode with assertions required")
    d = Path(sys.argv[1]).resolve()
    if d.is_relative_to(ROOT):
        raise ValueError("Use a new private directory outside the checkout")
    d.mkdir(mode=0o700, parents=True, exist_ok=False)
    current = 8088 if os.getenv("P07_ZOOM") == "100" else 8086
    for port in (current, 8087):
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
    cmd = [sys.executable, "-B", "-u", str(LAB / "stand.py")]
    out = d / "out"
    if not os.getenv("P07_ZOOM"):
        sp.run(cmd + ["old", str(out)], cwd=ROOT, check=True)
    service = sp.Popen(cmd + ["current", str(out)], cwd=ROOT)
    try:
        for i in range(240):
            if service.poll() is not None:
                raise RuntimeError("Server exited")
            if (d / "session.json").exists():
                try:
                    with socket.create_connection(("127.0.0.1", current), timeout=1):
                        break
                except OSError:
                    pass
            time.sleep(1)
        else:
            raise TimeoutError()
        sp.run([sys.executable, "-B", "-u", str(LAB / "scenario.py"), str(out)], cwd=ROOT, check=True)
    finally:
        if service.poll() is None:
            service.send_signal(signal.SIGINT)
        service.wait()


if __name__ == "__main__":
    run()
