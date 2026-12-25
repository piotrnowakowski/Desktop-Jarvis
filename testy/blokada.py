# /// script
# requires-python = ">=3.11"
# ///
"""Jarvis jest jeden, więc wgrywa i testuje na żywo tylko ten, kto ma blokadę.

    uv run --script testy/blokada.py stan
    uv run --script testy/blokada.py zajmij KTO [minuty]
    uv run --script testy/blokada.py zwolnij KTO
    uv run --script testy/blokada.py wgraj-firmware KTO   # kompiluje esphome/ z bieżącego worktree i wgrywa przez Wi-Fi
    uv run --script testy/blokada.py wgraj-serwer KTO     # ./deploy.sh z bieżącego worktree, restartuje Home Assistant
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

from wspolne import ESPHOME, GLOWNE_REPO, STAN, ZEGAREK, kto_blokuje, zajmij, zwolnij

REPO = pathlib.Path(__file__).resolve().parent.parent
CO, *reszta = sys.argv[1:] or ["stan"]
WGRANE = STAN / "wgrane.jsonl"


def zanotuj(co, kto):
    git = lambda *a: subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True, encoding="utf-8").stdout.strip()
    wpis = {"czas": time.strftime("%F %T"), "co": co, "kto": kto, "galaz": git("branch", "--show-current"),
            "commit": git("rev-parse", "--short", "HEAD"), "niezapisane": bool(git("status", "--short"))}
    with WGRANE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(wpis, ensure_ascii=False) + "\n")
    print("Wgrane:", wpis)


if CO == "stan":
    print(kto_blokuje() or "Jarvis wolny")
    if WGRANE.exists():
        print("Ostatnio wgrane:", *WGRANE.read_text("utf-8").splitlines()[-3:], sep="\n  ")
elif CO == "zajmij":
    zajmij(reszta[0], float(reszta[1]) if len(reszta) > 1 else 20)
    print("Masz Jarvisa.")
elif CO == "zwolnij":
    zwolnij(reszta[0])
    print("Zwolniony.")
elif CO == "wgraj-firmware":
    zajmij(reszta[0], 30)
    env = {k: v for k, v in os.environ.items() if k not in ("MSYSTEM", "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__")}
    env["PYTHONUTF8"] = "1"
    if REPO != GLOWNE_REPO:
        shutil.copytree(GLOWNE_REPO / "dane", REPO / "dane", dirs_exist_ok=True)  # poza gitem
    for krok in (["compile", "jarvis.yaml"], ["upload", "jarvis.yaml", "--device", ZEGAREK]):
        r = subprocess.run([*ESPHOME, *krok], cwd=REPO / "esphome", env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        wyjscie = r.stdout.decode("utf-8", "replace").splitlines()
        print("\n".join(l for l in wyjscie if any(s in l for s in ("error:", "Error", "ERROR", "RAM:", "Flash:", "SUCCESS", "FAILED", "successful"))))
        if r.returncode:
            sys.exit("\n".join(wyjscie[-25:]))
    zanotuj("firmware", reszta[0])
elif CO == "wgraj-serwer":
    zajmij(reszta[0], 30)
    if REPO != GLOWNE_REPO:
        shutil.copytree(GLOWNE_REPO / "dane", REPO / "dane", dirs_exist_ok=True)  # poza gitem
    # Samo „bash” na Windows trafia do WSL, a deploy.sh potrzebuje Git Bash z kluczami ssh użytkownika.
    bash = r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else "bash"
    subprocess.run([bash, str(REPO / "deploy.sh")], check=True)
    zanotuj("serwer", reszta[0])
else:
    sys.exit(__doc__)
