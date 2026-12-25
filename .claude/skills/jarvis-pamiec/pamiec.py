# /// script
# requires-python = ">=3.11"
# dependencies = ["keyring"]
# ///
"""Dziennik i fakty prawdziwego Jarvisa dla agenta w T3 Code. Opis: SKILL.md obok."""
import argparse
import json
import pathlib
import shlex
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "testy"))
from wspolne import SERWER, ha  # noqa: E402


def dziennik(*args):
    r = subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", SERWER,
         "python3 ~/homeassistant/config/custom_components/jarvis/nauka.py czytaj " + shlex.join(args)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    if r.returncode:
        sys.exit(f"Dziennik niedostępny: {r.stderr.strip()}")
    print(r.stdout.strip())


def usluga(nazwa, **dane):
    wynik = ha(f"services/jarvis/{nazwa}?return_response", dane)["service_response"]
    if "blad" in wynik:
        sys.exit(f"Odmowa: {wynik['blad']}")
    print(json.dumps(wynik, ensure_ascii=False, indent=1))


sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
p = argparse.ArgumentParser(description=__doc__)
co = p.add_subparsers(dest="co", required=True)
co.add_parser("szukaj").add_argument("slowa", nargs="+")
co.add_parser("dziennik").add_argument("dni", type=int, nargs="?", default=7)
co.add_parser("fakty")
z = co.add_parser("zapamietaj")
z.add_argument("fakt")
z.add_argument("--temat", required=True)
z.add_argument("--do")
z.add_argument("--zastepuje", type=int)
co.add_parser("usun").add_argument("numery", type=int, nargs="+")
a = vars(p.parse_args())

match a.pop("co"):
    case "szukaj":
        dziennik("--dni", "31", "--slowa", *a["slowa"])
    case "dziennik":
        dziennik("--dni", str(a["dni"]))
    case "fakty":
        usluga("fakty")
    case "zapamietaj":
        usluga("zapamietaj", **{k: v for k, v in a.items() if v is not None})
    case "usun":
        usluga("usun_fakty", **a)
