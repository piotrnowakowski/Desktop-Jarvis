"""Poranny import z T3 na serwerze HA. Na stdin lista wydarzeń z Google Calendar w JSON."""
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from functools import cache
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

PL = ZoneInfo("Europe/Warsaw")


@cache
def token():
    plik = Path.home() / ".config/creds.encrypted.d/jarvis-calendar"
    return subprocess.check_output(
        ["systemd-creds", "decrypt", "--user", plik, "-"], text=True, timeout=15
    ).strip()


def ha(sciezka, dane=None):
    headers = {"Authorization": f"Bearer {token()}", "Content-Type": "application/json"}
    polaczenie = HTTPConnection("127.0.0.1", 8123, timeout=20)
    try:
        polaczenie.request("GET" if dane is None else "POST", "/api/" + sciezka,
                           None if dane is None else json.dumps(dane), headers)
        odpowiedz = polaczenie.getresponse()
        if odpowiedz.status != 200:
            raise RuntimeError(f"Home Assistant zwrócił HTTP {odpowiedz.status}")
        return json.load(odpowiedz)
    finally:
        polaczenie.close()


def tytul(tekst):
    tekst = re.sub(r"https?://\S+|\S+@\S+", "", tekst or "", flags=re.I)
    return " ".join(tekst.split())[:100] or "Spotkanie"


def importuj(wydarzenia, teraz):
    poczatek = teraz.astimezone(PL).replace(hour=0, minute=0, second=0, microsecond=0)
    koniec = poczatek + timedelta(days=1)
    plan = {}
    if not isinstance(wydarzenia, list):
        raise ValueError("Oczekuję listy wydarzeń")
    for w in wydarzenia:
        if (w.get("start_date") or w.get("event_type", "default") not in ("default", "fromGmail")
                or w.get("status") == "cancelled" or w.get("my_response_status") == "declined"):
            continue
        od, do = (datetime.fromisoformat(w[p]) for p in ("start", "end"))
        if not od.tzinfo or not do.tzinfo or do <= od:
            raise ValueError("Niepoprawny czas spotkania lub brak strefy")
        if teraz.timestamp() < od.timestamp() < koniec.timestamp():
            nazwa = tytul(w.get("summary"))
            plan[od.timestamp(), nazwa.casefold()] = {
                "entity_id": "calendar.jarvis", "summary": nazwa,
                "start_date_time": od.astimezone(PL).isoformat(), "end_date_time": do.astimezone(PL).isoformat(),
            }

    def odczytaj():
        zakres = urlencode({"start": poczatek.isoformat(), "end": koniec.isoformat()})
        wpisy = ha("calendars/calendar.jarvis?" + zakres)
        return {(datetime.fromisoformat(w["start"]["dateTime"]).timestamp(), tytul(w["summary"]).casefold())
                for w in wpisy if "dateTime" in w["start"]}

    brak = plan.keys() - odczytaj()
    for klucz in sorted(brak):
        ha("services/calendar/create_event", plan[klucz])
    if brak and plan.keys() - odczytaj():
        raise RuntimeError("Home Assistant nie potwierdził wszystkich spotkań")
    return {"spotkania": len(plan), "dodano": len(brak)}


if __name__ == "__main__":
    print(json.dumps(importuj(json.load(sys.stdin.buffer), datetime.now(PL))))
