"""Automatyczne powiadomienia z T3 i kalendarza, bez wywoływania modelu."""

import asyncio
import hashlib
import logging
import re
from datetime import timedelta
from uuid import uuid4

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .odprawa import lista
from .odzywanie import STANY, bez_adresow, status_watku
from .t3 import current_chat_log

_LOGGER = logging.getLogger(__name__)


class Monitor:
    def __init__(self, kolejka, maszyny, kalendarz):
        self.q = kolejka
        self.maszyny = tuple(dict.fromkeys(maszyny.values()))
        self.kalendarz = kalendarz
        self.magazyn = Store(kolejka.hass, 1, "jarvis.monitor", private=True, atomic_writes=True)
        self.dane = {}
        self.spotkania = []
        self.zajete = []
        self.od = {}

    async def wczytaj(self):
        self.dane = await self.magazyn.async_load() or {"start": 0}
        if (not isinstance(self.dane, dict) or type(self.dane.get("start")) not in (int, float)
                or type(self.dane.get("do", 0)) not in (int, float)
                or type(self.dane.get("zgoda_do", 0)) not in (int, float)
                or type(self.dane.get("skupienie", 0)) not in (int, float)
                or not isinstance(self.dane.get("wyslane", {}), dict)
                or not isinstance(self.dane.get("znane", {}), dict)):
            raise ValueError("Uszkodzony stan automatycznych powiadomień.")

    def aktywny(self, ts):
        return self.dane["start"] <= ts < self.dane.get("do", 0)

    async def tryb(self, akcja, minuty=None):
        if minuty is not None and (akcja != "włącz" or not 1 <= minuty <= 480):
            raise ValueError("Czas podaj tylko przy włączaniu, od jednej minuty do ośmiu godzin (480).")
        async with self.q.blokada:
            ts = dt_util.now().timestamp()
            if akcja == "przedłuż":
                if ts >= self.dane.get("zgoda_do", 0):
                    raise ValueError("Nie czekam na przedłużenie. Możesz włączyć monitorowanie od nowa.")
                chat = current_chat_log.get() if current_chat_log else None
                ostatnia = next((c.content for c in reversed(chat.content) if c.role == "user"), "") if chat else ""
                if not re.fullmatch(r"(?:tak|jasne|dobrze|ok|okej|przedłuż|jeszcze kwadrans|dalej)"
                                    r"(?:[\s,]+(?:przedłuż|proszę|na kwadrans|jeszcze kwadrans))*[.! ]*"
                                    r"|(?:yes|yeah|yep|sure|ok|okay|extend(?: it)?|go ahead|please do|keep going)"
                                    r"(?:[\s,]+(?:please|extend(?: it)?|go ahead|do it|(?:by |for )?(?:another )?(?:fifteen|15)(?: more)? minutes|keep going))*[.! ]*",
                                    ostatnia.strip(), re.I):
                    raise ValueError("Potrzebuję wyraźnej zgody na następny kwadrans.")
            if akcja == "włącz" and self.aktywny(ts):
                if minuty:
                    do = ts + 60 * minuty
                    await self.q.zapisz([
                        {**w, "czas": do} if "threadId" in w and "stan" not in w else w for w in self.q.wpisy
                    ])
                    await self.zapisz(do=do)
                return {"pozostało_sekund": int(self.dane["do"] - ts)}
            await self.zapisz(start=ts, do=0 if akcja == "wyłącz" else ts + 60 * (minuty or 15),
                              zgoda_do=0, znane={})
            self.od.clear()
            await self.usun_watki()
        return {"monitorowanie_minuty": 0 if akcja == "wyłącz" else minuty or 15}

    async def usun_watki(self):
        pozostale = [w for w in self.q.wpisy if "threadId" not in w]
        if pozostale != self.q.wpisy:
            await self.q.zapisz(pozostale)

    async def zapisz(self, **zmiany):
        dane = self.dane | zmiany
        if dane != self.dane:
            await self.magazyn.async_save(dane)
            if await self.magazyn.async_load() != dane:
                raise ValueError("Nie udało się zapisać stanu powiadomień.")
            self.dane = dane

    async def skupienie(self, minuty):
        if type(minuty) is not int or not 0 <= minuty <= 1440:
            raise ValueError("Podaj liczbę minut od 0 do 1440.")
        async with self.q.blokada:
            do = dt_util.now().timestamp() + 60 * minuty if minuty else 0
            await self.zapisz(skupienie=do)
        return {"skupienie_minuty": minuty}

    async def sprawdz(self, teraz):
        ctx = llm.LLMContext("jarvis", None, "pl", "conversation", None)
        ts = teraz.timestamp()
        if not self.aktywny(ts):
            return
        granica = self.dane["start"]
        wyniki = await asyncio.gather(*(
            lista(self.q.hass, ctx, ident, max(granica, self.od.get(ident, granica)))
            for ident in self.maszyny
        ), return_exceptions=True)
        async with self.q.blokada:
            if self.dane["start"] != granica or not self.aktywny(dt_util.now().timestamp()):
                return
            wpisy = self.q.wpisy.copy()
            znane = {k: v for k, v in self.dane.get("znane", {}).items() if v["czas"] >= granica}
            od = self.od.copy()
            for ident, wynik in zip(self.maszyny, wyniki, strict=True):
                if isinstance(wynik, Exception):
                    _LOGGER.debug("T3 niedostępne, ponowię odczyt: %s", type(wynik).__name__)
                    continue
                # Nakładka między odczytami obejmuje także krótkie zadania i zmianę stron listy.
                od[ident] = ts - 90
                for czas, _, w in wynik:
                    if w.get("relationshipToParent") == "subagent" or w.get("delegatedFrom"):
                        continue
                    tid = w["threadId"]
                    if not isinstance(tid, str) or not re.fullmatch(r"[\w:.%-]{1,200}", tid):
                        continue
                    klucz = f"{ident}/{tid}"
                    stan = status_watku(w)
                    if w.get("settled") or w.get("snoozed") or w.get("archived"):
                        stan = "wyciszony"
                    run = w.get("latestRunId")
                    stary = znane.get(klucz, {})
                    if stary.get("run") == run and stary.get("stan") == stan:
                        continue
                    poprzedni = next((
                        p for p in wpisy if p.get("threadId") == tid and p.get("environmentId") == ident
                    ), None)
                    if poprzedni in self.q.mowie:
                        od[ident] = min(od[ident], czas)
                        continue
                    if poprzedni and poprzedni.get("auto"):
                        wpisy.remove(poprzedni)
                    reczny = poprzedni and not poprzedni.get("auto")
                    if czas > self.dane["start"] and stan in STANY and not reczny:
                        if len(wpisy) >= 50:
                            od[ident] = min(od[ident], czas)
                            continue
                        tytul = bez_adresow(w.get("title") or "")[:100] or "bez tytułu"
                        wpis = {
                            "numer": uuid4().hex[:8], "czas": ts, "threadId": tid, "auto": True,
                            "run": run, "tytul": tytul, "stan": STANY[stan][0],
                            "tekst": f"Wątek „{tytul}” {STANY[stan][0]}.",
                        }
                        if ident:
                            wpis["environmentId"] = ident
                        wpisy.append(wpis)
                    znane[klucz] = {"run": run, "stan": stan, "czas": czas}
            if wpisy != self.q.wpisy:
                await self.q.zapisz(wpisy)
            await self.zapisz(znane=znane)
            self.od = od

    def na_spotkaniu(self, ts):
        if not self.kalendarz:
            return False
        # Encja działa już przed pierwszym odczytem. Lista obejmuje też nakładające się spotkania.
        encja = self.q.hass.states.get(self.kalendarz)
        if encja and encja.state == "on" and not encja.attributes.get("all_day"):
            return True
        return any(od <= ts < do for od, do in self.zajete)

    async def terminy(self, teraz):
        """Pobieraj także nakładające się wydarzenia. Nie przechowuj treści zaproszeń."""
        self.spotkania = []
        encja = self.q.hass.states.get(self.kalendarz)
        if not encja or encja.state in ("unavailable", "unknown"):
            return
        try:
            async with asyncio.timeout(10):
                wynik = await self.q.hass.services.async_call(
                    "calendar", "get_events",
                    {"entity_id": self.kalendarz, "start_date_time": teraz.isoformat(),
                     "end_date_time": (dt_util.as_utc(teraz) + timedelta(minutes=15, seconds=1)).isoformat()},
                    blocking=True, return_response=True,
                )
            spotkania = []
            zajete = []
            for s in wynik[self.kalendarz]["events"]:
                if s.get("status") == "cancelled" or s.get("all_day"):
                    continue
                start = dt_util.parse_datetime(s.get("start", ""))
                if not start or not start.tzinfo:
                    continue
                koniec = dt_util.parse_datetime(s.get("end", ""))
                if koniec and koniec.tzinfo:
                    zajete.append((start.timestamp(), koniec.timestamp()))
                if not 0 < start.timestamp() - teraz.timestamp() <= 900:
                    continue
                tytul = bez_adresow(re.sub(r"\S+@\S+", "", s.get("summary") or ""))[:100]
                # calendar.get_events nie zwraca UID. Nie zapisuj tytułu w historii powiadomień.
                klucz = hashlib.sha256(f"{start.timestamp()}/{tytul}".encode()).hexdigest()
                spotkania.append({
                    "spotkanie": klucz, "czas": start.timestamp() - 900,
                    "tekst": f"spotkanie „{tytul}”" if tytul else "spotkanie",
                    "tekst_en": f"a meeting, “{tytul}”" if tytul else "a meeting",
                })
            self.spotkania = spotkania
            self.zajete = zajete
        except (HomeAssistantError, TimeoutError, KeyError, TypeError, ValueError) as err:
            _LOGGER.debug("Kalendarz niedostępny, ponowię odczyt: %s", type(err).__name__)

    async def ogloszono(self, w):
        wyslane = {k: t for k, t in self.dane.get("wyslane", {}).items() if t > dt_util.now().timestamp()}
        wyslane[w["spotkanie"]] = w["czas"] + 900
        await self.zapisz(wyslane=wyslane)
