"""CI on Windows: the periodic sync task can really be created, started and removed."""

import io
import subprocess
import sys

from mcprack_client.timer import offer_timer

PROG = "mcprack-sync-ci-check"

sys.stdin = io.StringIO("y\\n")
offer_timer(PROG)
try:
    for action in ("/Query", "/Run"):
        subprocess.run(["schtasks", action, "/TN", PROG], check=True)
finally:
    subprocess.run(["schtasks", "/Delete", "/TN", PROG, "/F"], check=True)
