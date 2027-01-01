# /// script
# requires-python = ">=3.11"
# dependencies = ["keyring"]
# ///
"""Dziennik i fakty prawdziwego Jarvisa dla agenta w T3 Code. Opis: SKILL.md obok."""
import argparse
from datetime import datetime
import json
import pathlib
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "testy"))
from wspolne import SERWER, STAN, ha  # noqa: E402


def dziennik(*args):
    r = subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", SERWER,
         "python3 ~/homeassistant/config/custom_components/jarvis/nauka.py czytaj " + shlex.join(args)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    if r.returncode:
        sys.exit(f"Dziennik niedostępny: {r.stderr.strip()}")
    print(r.stdout.strip())


def nagrania(dni, slowa):
    """Wywołania i to, co je wywołało. Wyniki detektora są w logu kontenera tylko od jego ostatniej wymiany."""
    kod = "python3 ~/homeassistant/config/custom_components/jarvis/nauka.py nagrania " + shlex.join(
        ["--dni", str(dni), *(["--slowa", *slowa] if slowa else [])])
    r, log = (subprocess.run(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", SERWER, k],
                             capture_output=True, text=True, encoding="utf-8", timeout=60)
              for k in (kod, "docker logs -t wyoming-openwakeword 2>&1 | grep Wybudzenie"))
    if r.returncode:
        sys.exit(f"Nagrania niedostępne: {r.stderr.strip()}")
    powody = [(datetime.fromisoformat(w[:19] + "+00:00"), w.split("Wybudzenie: ")[1]) for w in log.stdout.splitlines()]
    for n in json.loads(r.stdout):
        czas = datetime.fromisoformat(n["czas"])
        print(f"[{n['id']}] {'po haśle' if n['po_hasle'] else 'ciąg dalszy rozmowy'}{'' if n['wav'] else ', bez dźwięku'}")
        for t, powod in powody:
            if n["po_hasle"] and abs((czas - t).total_seconds()) < 2:
                print(f"  detektor: {powod}")
        print(f"  usłyszał: {n['pytanie']}\n  Jarvis: {n['odpowiedz']}" + (f"\n  błąd: {n['blad']}" if n["blad"] else ""))


def pobierz(nr):
    if not re.fullmatch(r"\d{4}-\d\d-\d\d/\d\d-\d\d-\d\d-\d{3}", nr):
        sys.exit("Zły numer nagrania.")
    cel = STAN / "wywolania" / nr[:10]
    cel.mkdir(parents=True, exist_ok=True)
    subprocess.run(["scp", "-q", "-o", "BatchMode=yes", f"{SERWER}:homeassistant/config/jarvis_nauka/nagrania/{nr}.*", str(cel)], check=True)
    print(*sorted(cel.glob(nr[11:] + ".*")), sep="\n")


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
n = co.add_parser("nagrania")
n.add_argument("dni", type=int, nargs="?", default=1)
n.add_argument("--slowa", nargs="+")
co.add_parser("pobierz").add_argument("nr")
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
    case "nagrania":
        nagrania(a["dni"], a["slowa"])
    case "pobierz":
        pobierz(a["nr"])
    case "fakty":
        usluga("fakty")
    case "zapamietaj":
        usluga("zapamietaj", **{k: v for k, v in a.items() if v is not None})
    case "usun":
        usluga("usun_fakty", **a)
