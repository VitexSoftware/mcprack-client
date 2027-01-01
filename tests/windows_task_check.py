"""CI on Windows: the periodic sync task can really be created, started and removed."""

import io
import subprocess
import sys

from mcprack_client.timer import SCHTASKS, offer_timer

PROG = "mcprack-sync-ci-check"

sys.stdin = io.StringIO("y\n")
offer_timer(PROG)
try:
    for action in ("/Query", "/Run"):
        subprocess.run([SCHTASKS, action, "/TN", PROG], check=True)
finally:
    subprocess.run([SCHTASKS, "/Delete", "/TN", PROG, "/F"], check=True)
