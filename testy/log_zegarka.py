# /// script
# requires-python = ">=3.11"
# ///
"""Stale dopisuje log zegarka (Wi-Fi) do ~/.t3/jarvis-testy/zegarek.log. Wystarczy jeden na komputer."""
import os
import re
import subprocess
import sys
import threading
import time

from wspolne import ESPHOME, GLOWNE_REPO, LOG, ZEGAREK, ZYJE

env = {k: v for k, v in os.environ.items() if k not in ("MSYSTEM", "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__")}
if ZYJE.exists() and time.time() - ZYJE.stat().st_mtime < 15:
    sys.exit("Log już się zapisuje.")


def bicie():
    while True:
        ZYJE.touch()  # sam log bywa długo cichy
        time.sleep(5)


threading.Thread(target=bicie, daemon=True).start()
with LOG.open("a", encoding="utf-8", buffering=1) as f:
    while True:
        p = subprocess.Popen([*ESPHOME, "logs", "jarvis.yaml", "--device", ZEGAREK], cwd=GLOWNE_REPO / "esphome",
                             env={**env, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for l in p.stdout:
            l = re.sub(r"\x1b\[[0-9;]*m", "", l.decode("utf-8", "replace")).rstrip()
            if not re.search("password|encryption key|ssid", l, re.I):
                f.write(f"{time.time():.2f} {l}\n")
        time.sleep(3)
