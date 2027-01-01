"""Krótka odprawa z T3 i dzisiejszych przypomnień oraz „dzień dobry”, tylko na pytanie."""

import asyncio
from collections import Counter
from datetime import datetime, timedelta
import logging

import probatio
from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.helpers import llm
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .odzywanie import Narzedzie, STANY, bez_adresow, status_watku

_LOGGER = logging.getLogger(__name__)
KOLEJNOSC = ("failed", "pytanie", "interrupted", "cancelled", "rolled_back", "completed")


def poczatek(od, teraz):
    if od in ("wczoraj", "yesterday"):
        return (teraz - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        if " " in od:
            czas = datetime.strptime(od, "%Y-%m-%d %H:%M").replace(tzinfo=teraz.tzinfo)
        else:
            godzina = datetime.strptime(od, "%H:%M").time()
            czas = datetime.combine(teraz.date(), godzina, teraz.tzinfo)
            if czas > teraz:
                czas -= timedelta(days=1)
    except ValueError:
        raise ValueError("Podaj wczoraj, GG:MM albo RRRR-MM-DD GG:MM.") from None
    if czas > teraz or datetime.fromtimestamp(czas.timestamp(), teraz.tzinfo) != czas:
        raise ValueError("Podaj istniejącą godzinę z przeszłości.")
    return czas


async def lista(hass, ctx, ident, od):
    async with asyncio.timeout(7):  # pierwszy odczyt zdalnej maszyny po dłuższej ciszy trwał 3,6 s, kolejne 2 s
        api = await llm.async_get_api(hass, "jarvis_t3", ctx)
        args = {"allProjects": True, "limit": 50}
        if ident:
            args["environmentId"] = ident
        watki = {}
        while True:
            wynik = await api.async_call_tool(llm.ToolInput("t3_thread_list", args.copy()))
            if wynik.error:
                raise ValueError("Brak listy T3")
            strona = wynik.data["threads"]
            starsze = False
            for w in strona:
                czas = datetime.fromisoformat(w["updatedAt"]).timestamp()
                if czas < od:
                    starsze = True
                else:
                    watki[w["threadId"]] = (czas, ident, w)
            dalej = wynik.data.get("nextCursor")
            if starsze or not strona or dalej is None:
                return watki.values()
            if dalej <= args.get("cursor", 0):
                raise ValueError("Błędny kursor T3")
            args["cursor"] = dalej


async def ostatnia(hass, ctx, watek):
    adres = {k: watek[k] for k in ("threadId", "environmentId") if k in watek}
    try:
        async with asyncio.timeout(1):
            api = await llm.async_get_api(hass, "jarvis_t3", ctx)
            wynik = await api.async_call_tool(llm.ToolInput(
                "t3_thread_read", {**adres, "limit": 1, "maxCharsPerItem": 240}
            ))
            if wynik.error or wynik.data["thread"]["threadId"] != adres["threadId"]:
                return
            if wynik.data["items"]:
                wpis = wynik.data["items"][0]
                if wpis.get("createdBy") != "user" and wpis.get("text"):
                    watek["wiadomość"] = bez_adresow(wpis["text"])[:240]
    except Exception:
        _LOGGER.debug("Odprawa bez treści wątku", exc_info=True)


def podsumuj(watki):
    wybrane, pozostale, pracuja = [], Counter(), 0
    for czas, ident, w in watki:
        stan = status_watku(w)
        if stan not in KOLEJNOSC:
            if stan != "idle" or w.get("pendingBackgroundTasks"):
                pracuja += 1
        elif w["createdBy"] != "user":
            pozostale[STANY[stan][0]] += 1
        else:
            wpis = {
                "tytuł": bez_adresow(w["title"])[:100] or "bez tytułu",
                "stan": STANY[stan][0],
                "threadId": w["threadId"],
            }
            if ident:
                wpis["environmentId"] = ident
            wybrane.append(((KOLEJNOSC.index(stan), -czas), wpis))
    wybrane.sort(key=lambda x: x[0])
    for _, wpis in wybrane[4:]:
        pozostale[wpis["stan"]] += 1
    return {
        "wątki": [w for _, w in wybrane[:4]],
        "pozostałe_liczby_według_stanu": dict(pozostale),
        "nadal_pracuje": pracuja,
    }


async def prognoza(hass, rodzaj):
    """Stan i kolejne dni (daily) albo godziny (hourly) z pierwszego udostępnionego serwisu pogody."""
    encje = [e for e in hass.states.async_entity_ids("weather") if async_should_expose(hass, "conversation", e)]
    if not encje:
        raise ValueError("Brak serwisu pogody.")
    wynik = await hass.services.async_call("weather", "get_forecasts", {"entity_id": encje[0], "type": rodzaj},
                                           blocking=True, return_response=True)
    dzis = dt_util.now().date()

    def kiedy(p):
        # Z samą datą Haiku podał dzisiejszą pogodę jako jutrzejszą.
        czas = dt_util.as_local(datetime.fromisoformat(p["datetime"]))
        return {0: "dziś, ", 1: "jutro, "}.get((czas.date() - dzis).days, "") + czas.strftime(
            "%A %Y-%m-%d" + " %H:%M" * (rodzaj == "hourly"))

    return hass.states.get(encje[0]), [{"kiedy": kiedy(p)} | {pl: p[en] for pl, en in (
        ("pogoda", "condition"), ("temperatura" if rodzaj == "hourly" else "najwyżej", "temperature"), ("najniżej", "templow"),
        ("opady_mm", "precipitation"), ("szansa_opadów_proc", "precipitation_probability"),
        ("wiatr_km_h", "wind_speed"),
    ) if p.get(en) is not None} for p in wynik[encje[0]]["forecast"]]


async def pogoda(hass):
    stan, dni = await prognoza(hass, "daily")
    return {"teraz": stan.state, "temperatura": stan.attributes.get("temperature"), "dziś": next(iter(dni), {})}


async def kalendarz(hass, teraz, wybrany):
    """Spotkania, które się dziś jeszcze nie skończyły, i wpisy na cały dzień: z kalendarza zapowiedzi i z udostępnionych Jarvisowi."""
    encje = [e for e in hass.states.async_entity_ids("calendar") if e == wybrany or async_should_expose(hass, "conversation", e)]
    if not encje:
        return {}
    jutro = (teraz + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    wynik = await hass.services.async_call("calendar", "get_events", {
        "entity_id": encje, "start_date_time": teraz.isoformat(), "end_date_time": jutro.isoformat(),
    }, blocking=True, return_response=True)
    wydarzenia = [(w["start"], bez_adresow(w["summary"])[:100]) for k in wynik.values() for w in k["events"]]
    calodniowe = sorted(w for w in wydarzenia if "T" not in w[0])
    # Google podaje godzinę w strefie spotkania, nie domu.
    spotkania = sorted((dt_util.as_local(datetime.fromisoformat(start)), co) for start, co in wydarzenia if "T" in start)
    return {
        "ile_spotkań": len(spotkania),
        "spotkania": [{"o": f"{start:%H:%M}", "co": co} for start, co in spotkania[:6]],
        "cały_dzień": [co for _, co in calodniowe[:3]],
    }


class Odprawa(llm.API):
    def __init__(self, hass, conf, kalendarz=None):
        super().__init__(hass=hass, id="jarvis_odprawa", name="Jarvis – odprawa")
        self.maszyny, self.kalendarz = conf["maszyny"], kalendarz
        self.magazyn = Store(hass, 1, "jarvis.odprawa", private=True, atomic_writes=True)
        # Prefiks t3_ włącza ochronę pamięci przed poleceniami z cudzych wiadomości.
        self.narzedzie = Narzedzie(
            "t3_co_mnie_ominelo", conf["odprawa"], {probatio.Optional("od"): str}, self.zbierz
        )
        self.poranek = Narzedzie("t3_dzien_dobry", conf["dzien_dobry"], {}, self.dzien_dobry)
        self.przyszlosc = Narzedzie("prognoza_pogody", conf["prognoza"], {
            probatio.Required("rodzaj"): probatio.In(["dni", "godziny"]),
        }, self.na_pozniej)

    async def async_get_api_instance(self, llm_context):
        return llm.APIInstance(api=self, llm_context=llm_context, tools=[self.narzedzie, self.poranek, self.przyszlosc], api_prompt="")

    async def na_pozniej(self, rodzaj):
        async with asyncio.timeout(9):
            _, kolejne = await prognoza(self.hass, "daily" if rodzaj == "dni" else "hourly")
        return {"prognoza": kolejne[:7 if rodzaj == "dni" else 24]}

    async def zbierz(self, od=None):
        teraz = dt_util.now()
        start = poczatek(od, teraz).timestamp() if od is not None else None
        poprzednie = await self.magazyn.async_load() or {}
        od_kiedy = {
            nazwa: start if start is not None else poprzednie.get(nazwa, teraz.timestamp() - 12 * 3600)
            for nazwa in self.maszyny
        }
        ctx = llm.LLMContext("jarvis", None, "pl", "conversation", None)
        wyniki = await asyncio.gather(*(
            lista(self.hass, ctx, ident, od_kiedy[nazwa]) for nazwa, ident in self.maszyny.items()
        ), return_exceptions=True)
        watki, niedostepne = [], []
        for nazwa, wynik in zip(self.maszyny, wyniki):
            if isinstance(wynik, Exception):
                _LOGGER.warning("Odprawa bez maszyny %s: %r", nazwa, wynik)
                niedostepne.append(nazwa)
                poprzednie.setdefault(nazwa, od_kiedy[nazwa])
            else:
                watki.extend(wynik)
                # „Od czternastej” nie może ukryć w następnej odprawie tego, co było wcześniej.
                if start is None or start <= poprzednie.get(nazwa, start):
                    poprzednie[nazwa] = teraz.timestamp()

        dane = podsumuj(watki)
        await asyncio.gather(*(ostatnia(self.hass, ctx, w) for w in dane["wątki"]))
        dane["niedostępne_maszyny"] = niedostepne
        try:
            api = await llm.async_get_api(self.hass, "jarvis_odzywanie", ctx)
            wynik = await api.async_call_tool(llm.ToolInput("lista_przypomnien", {}))
            dane["przypomnienia_na_dziś"] = [
                {"o": w["termin"][11:16], "temat": w["tekst"]}
                for w in wynik.data["wpisy"]
                if w.get("termin", "").startswith(teraz.date().isoformat())
                and w["tekst"].casefold() not in ("minutnik", "timer")
            ]
        except Exception:
            dane["przypomnienia_na_dziś"] = "Nie udało się sprawdzić."
        await self.magazyn.async_save(poprzednie)
        return dane

    async def dzien_dobry(self):
        zrodla = {"pogoda": pogoda(self.hass), "kalendarz_na_dziś": kalendarz(self.hass, dt_util.now(), self.kalendarz), "t3": self.zbierz()}
        wyniki = await asyncio.gather(*(asyncio.wait_for(z, 9) for z in zrodla.values()), return_exceptions=True)
        dane = {}
        for nazwa, wynik in zip(zrodla, wyniki):
            if isinstance(wynik, Exception):
                _LOGGER.warning("Dzień dobry bez źródła %s: %r", nazwa, wynik)
                wynik = "Nie udało się sprawdzić."
            dane[nazwa] = wynik
        return dane


async def async_setup(hass, conf, kalendarz=None):
    llm.async_register_api(hass, Odprawa(hass, conf, kalendarz))
