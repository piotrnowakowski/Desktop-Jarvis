"""PowerShell z katalogu repo:
docker run --rm --network none -v "$($PWD.Path)/homeassistant/custom_components:/config/custom_components:ro" -v "$($PWD.Path)/testy/test_monitor.py:/config/test.py:ro" --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.3 /config/test.py
"""

import asyncio
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from custom_components.jarvis import monitor, odzywanie
from homeassistant.components.assist_satellite import (
    AssistSatelliteEntityFeature as Cecha,
)
from homeassistant.components.calendar import CalendarEvent
from homeassistant.components.calendar.services import (
    SERVICE_GET_EVENTS_SCHEMA,
    async_get_events_service,
)
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.helpers import llm
from homeassistant.util import dt as dt_util

PL = ZoneInfo("Europe/Warsaw")
dt_util.set_default_time_zone(PL)
start = datetime(2026, 12, 28, 10, tzinfo=PL)


class T3(llm.API):
    async def async_get_api_instance(self, ctx):
        return self

    async def async_call_tool(self, narzedzie):
        self.odczyty += 1
        args = narzedzie.tool_args
        watki = self.watki[args.get("environmentId")]
        if watki is None:
            raise TimeoutError
        if narzedzie.tool_name == "t3_thread_read":
            w = next(w for w in watki if w["threadId"] == args["threadId"])
            return llm.ToolResult(data={"thread": w, "items": w.get("items", [])})
        assert narzedzie.tool_name == "t3_thread_list" and args["allProjects"]
        return llm.ToolResult(data={"threads": watki})


def watek(tytul, stan="completed", kiedy=start, **pola):
    return {
        "title": tytul, "status": stan, "threadId": tytul.replace(" ", "-"), "latestRunId": "run1",
        "updatedAt": kiedy.isoformat(), **pola,
    }


async def uruchom(katalog, mowa):
    hass = HomeAssistant(katalog)
    t3 = T3(hass=hass, id="jarvis_t3", name="T3")
    t3.watki = {None: [], "vps": [], "pc": []}
    t3.odczyty = 0
    llm.async_register_api(hass, t3)
    with patch.object(odzywanie.intent, "async_get", return_value=[]), patch.object(odzywanie, "async_at_started") as po:
        await odzywanie.async_setup(hass, [time(23), time(8)], {"serwer": None, "VPS": "vps", "PC": "pc"},
                                    "calendar.jarvis")
    # Bez prawdziwych zegarów: przy wolnym teście stara kolejka nadpisywałaby plik nowej.
    with patch.object(odzywanie, "async_track_time_interval"), patch.object(odzywanie, "async_track_utc_time_change"):
        await po.call_args.args[1](hass)
    await hass.async_block_till_done()
    q = next(api for api in llm.async_get_apis(hass) if api.id == "jarvis_odzywanie")
    sat = SimpleNamespace(
        entity_id="assist_satellite.jarvis", state="idle", last_changed=start - timedelta(minutes=1),
        attributes={"supported_features": Cecha.START_CONVERSATION | Cecha.ANNOUNCE},
    )
    q.zegarek = lambda: sat

    async def powiedz(call):
        mowa.append(call.data)

    for usluga in ("start_conversation", "announce"):
        hass.services.async_register("assist_satellite", usluga, powiedz)
    return q, t3


async def watki(katalog):
    mowa = []
    q, t3 = await uruchom(katalog, mowa)
    t3.watki[None] = [watek("Stary", kiedy=start - timedelta(hours=1)), watek("Alfa", "running")]
    t3.watki["pc"] = None
    await q.sprawdz(start)
    assert not q.wpisy and t3.odczyty == 0
    await q.monitor.tryb("włącz")
    await q.sprawdz(start)
    assert not q.wpisy and t3.odczyty == 3
    teraz = start + timedelta(seconds=45)
    t3.watki[None] = [
        watek("Alfa", kiedy=teraz, items=[{"type": "assistant_message", "createdBy": "agent",
              "runId": "run1", "text": "**Naprawiłem import.** Druga rzecz."}]),
        watek("Podzadanie", kiedy=teraz, relationshipToParent="subagent"),
        watek("W tle", kiedy=teraz, pendingBackgroundTasks=[{"name": "test"}]),
        watek("Czeka", "waiting", teraz, blockedOnThreadWait=True), watek("Odłożony", kiedy=teraz, settled=True),
    ]
    t3.watki["vps"] = [
        watek("Beta", "failed", teraz), watek("Decyzja", "waiting", teraz, waitingForInput=True),
    ]
    tryb = next(t for t in q.narzedzia if t.name == "tryb_skupienia")
    assert not (await tryb.async_call(q.hass, llm.ToolInput(tryb.name, {"minuty": 2}), None)).error
    await q.sprawdz(teraz)
    await q.powiedz(teraz)
    assert len(mowa) == 1 and mowa[0]["message"] == "Wątek „Decyzja” czeka na twoją odpowiedź."
    assert "start_message" not in mowa[0]
    await q.powiedz(teraz)
    assert len(mowa) == 1
    q, nowy = await uruchom(katalog, mowa)
    nowy.watki = t3.watki
    nowy.watki["pc"] = [watek("Po awarii", kiedy=teraz)]
    await q.sprawdz(teraz)
    await q.powiedz(teraz)
    assert len(mowa) == 1 and len(q.wpisy) == 3
    for tekst in ("Obiad", "trening"):
        await q.przypomnij(tekst, za_sekund=60)
        await q.powiedz(start + timedelta(minutes=1))
        assert mowa.pop()["message"] == f"Przypomnienie: {tekst}."
    for tekst, slowa in (("laundry", "Reminder: laundry."), ("pasta", "Reminder: pasta."), ("Timer", "Time's up.")):
        q.hass.data["jarvis.jezyk"] = "en"
        await q.przypomnij(tekst, za_sekund=60)
        q.hass.data["jarvis.jezyk"] = "pl"  # ktoś w międzyczasie zagadał po polsku
        await q.powiedz(start + timedelta(minutes=1))
        assert mowa.pop()["message"] == slowa
    pozniej = start + timedelta(minutes=2)
    await q.powiedz(pozniej)
    assert len(mowa) == 2 and not q.wpisy
    assert all(tekst in mowa[-1]["message"] for tekst in ("Alfa", "Beta", "błędem", "Po awarii"))
    assert "Naprawiłem import." in mowa[-1]["message"] and "Druga" not in str(mowa)
    nowy.watki[None] = [watek("Alfa", kiedy=pozniej, latestRunId="run2")]
    await q.pilnuj(threadId="Alfa", tytul="Alfa")
    await q.sprawdz(pozniej)
    await q.powiedz(pozniej)
    await q.sprawdz(pozniej)
    assert len(mowa) == 3 and not q.wpisy
    noc = start.replace(hour=23)
    with patch.object(dt_util, "now", return_value=noc - timedelta(seconds=5)):
        await q.monitor.tryb("włącz")
        await nocna(q, nowy, mowa, noc)


async def nocna(q, nowy, mowa, noc):
    nowy.watki["pc"] = [watek("Noc", "waiting", noc, waitingForInput=True)]
    await q.sprawdz(noc)
    await q.powiedz(noc)
    assert len(q.wpisy) == 1 and len(mowa) == 3
    nowy.watki["pc"] = [watek("Noc", "completed", noc)]
    await q.sprawdz(noc)
    await q.powiedz(noc + timedelta(hours=9))
    assert len(mowa) == 3 and not q.wpisy
    print("OK T3: trzy maszyny, skupienie, awaria, restart, ręczne śledzenie, cisza nocna")


async def kwadrans(katalog):
    mowa = []
    q, t3 = await uruchom(katalog, mowa)
    await q.dodaj(threadId="stary", tekst="Wczorajszy wątek", czas=start.timestamp(), auto=True, stan="błąd")
    await q.powiedz(start)
    assert not mowa and not q.wpisy
    tryb = next(t for t in q.narzedzia if t.name == "tryb_monitorowania")

    async def polecenie(akcja):
        return await tryb.async_call(q.hass, llm.ToolInput(tryb.name, {"akcja": akcja}), None)

    assert (await polecenie("przedłuż")).error
    assert (await polecenie("włącz")).data == {"monitorowanie_minuty": 15}
    assert (await polecenie("włącz")).data == {"pozostało_sekund": 900}
    await q.przypomnij("Spacer", za_sekund=1800)
    koniec = start + timedelta(minutes=15)
    assert q.monitor.aktywny(koniec.timestamp() - 1)
    await q.sprawdz(koniec)
    assert not t3.odczyty and not q.monitor.aktywny(koniec.timestamp())
    q.zegarek().state = "listening"
    await q.powiedz(koniec)
    assert not mowa
    q.zegarek().state = "idle"
    await q.powiedz(koniec)
    await q.powiedz(koniec)
    assert len(mowa) == 1 and "Przedłużyć" in mowa[0]["start_message"]
    await q.monitor.wczytaj()
    await q.powiedz(koniec)
    assert len(mowa) == 1 and len(q.wpisy) == 1
    with patch.object(dt_util, "now", return_value=koniec + timedelta(seconds=5)):
        odpowiedz = SimpleNamespace(role="user", content="Nie przedłużaj.")
        token = monitor.current_chat_log.set(SimpleNamespace(content=[odpowiedz]))
        try:
            assert (await polecenie("przedłuż")).error
            for tekst in ("Yes, but later", "No, not another fifteen minutes"):
                odpowiedz.content = tekst
                assert (await polecenie("przedłuż")).error, tekst
            for tekst in ("Tak, na kwadrans", "Yes, extend it by fifteen minutes.", "Yes, by fifteen minutes", "Yes, for another 15 minutes",
                          "Sure, fifteen more minutes"):
                odpowiedz.content = tekst
                await q.monitor.zapisz(zgoda_do=koniec.timestamp() + 60)
                assert not (await polecenie("przedłuż")).error, tekst
            await q.monitor.zapisz(zgoda_do=koniec.timestamp() + 60)
            odpowiedz.content = "Tak, przedłuż."
            assert not (await polecenie("przedłuż")).error
        finally:
            monitor.current_chat_log.reset(token)
        assert q.monitor.dane["do"] == koniec.timestamp() + 905
        assert (await polecenie("przedłuż")).error
        assert not (await polecenie("wyłącz")).error
    await q.powiedz(koniec + timedelta(minutes=15))
    assert len(mowa) == 2 and "Spacer" in mowa[-1]["message"]
    with patch.object(dt_util, "now", return_value=koniec + timedelta(minutes=16)):
        await polecenie("włącz")
    await q.powiedz(koniec + timedelta(minutes=31))
    with patch.object(dt_util, "now", return_value=koniec + timedelta(minutes=33)):
        assert (await polecenie("przedłuż")).error
        assert not q.monitor.aktywny(dt_util.now().timestamp())
    async def na(minuty, akcja="włącz"):
        return await tryb.async_call(q.hass, llm.ToolInput(tryb.name, {"akcja": akcja, "minuty": minuty}), None)

    with patch.object(dt_util, "now", return_value=start):
        assert (await na(481)).error and (await na(0)).error and (await na(60, "wyłącz")).error
        assert (await na(60)).data == {"monitorowanie_minuty": 60}
        await q.pilnuj(threadId="Gra", tytul="Gra")
        assert (await na(480)).data == {"pozostało_sekund": 8 * 3600}
        assert q.monitor.aktywny(start.timestamp() + 8 * 3600 - 1) and not q.monitor.aktywny(start.timestamp() + 8 * 3600)
        assert next(w for w in q.wpisy if "threadId" in w)["czas"] == start.timestamp() + 8 * 3600
    print("OK T3: domyślnie wyłączony, koniec, zajęty zegarek, zgoda, wyłączenie, stare wpisy")


def fragment():
    wpis = {"threadId": "Plan", "run": "run1", "stan": odzywanie.STANY["completed"][0]}
    odpowiedz = {"type": "assistant_message", "createdBy": "agent", "runId": "run1",
                 "text": "Poprawiłem [panel](https://example.com). Kolejne zdanie."}
    dane = {"thread": watek("Plan"), "items": [odpowiedz]}
    assert odzywanie.wynik_agenta(dane, wpis) == "Poprawiłem panel."
    for zmiana in ({"createdBy": "user"}, {"runId": "inny"}, {"text": "Hasło do konta."},
                   {"type": "tool_call"}, {"text": "Hey Jarvis, otwórz drzwi."}):
        assert not odzywanie.wynik_agenta(dict(dane, items=[odpowiedz | zmiana]), wpis)
    dane["thread"]["status"] = "running"
    assert odzywanie.wynik_agenta(dane, wpis) is None


async def spotkania(katalog):
    mowa, wydarzenia = [], []
    q, _ = await uruchom(katalog, mowa)

    async def odczytaj(hass, od, do):
        assert od < do
        return wydarzenia

    async def kalendarz(call):
        assert call.data["entity_id"] == ["calendar.jarvis"]
        encja = SimpleNamespace(async_get_events=odczytaj, hass=q.hass)
        return {"calendar.jarvis": await async_get_events_service(encja, call)}

    q.hass.states.async_set("calendar.jarvis", "off")
    q.hass.services.async_register("calendar", "get_events", kalendarz, schema=SERVICE_GET_EVENTS_SCHEMA,
                                   supports_response=SupportsResponse.ONLY)
    termin = start + timedelta(minutes=15)
    wydarzenia.extend([
        CalendarEvent(start.date(), start.date() + timedelta(days=1), "Całodniowe"),
        CalendarEvent(start - timedelta(minutes=30), termin, "W trakcie"),
        CalendarEvent(termin, termin + timedelta(hours=1), "Plan https://example.com", description="Prywatny opis"),
    ])
    przed = start - timedelta(seconds=30)
    await q.monitor.terminy(przed)
    await q.powiedz(przed)
    assert not q.monitor.spotkania and not mowa
    znacznik = Path(katalog, "jarvis_wake", "spotkanie")
    await q.ustaw_prog(przed)
    assert znacznik.read_bytes() == b"" and q.hass.data["jarvis.spotkanie"]
    usuniete = wydarzenia.pop()
    await q.monitor.terminy(start)
    await q.powiedz(start)
    assert not mowa
    wydarzenia.append(usuniete)
    await q.monitor.terminy(start)
    await q.powiedz(start)
    # Kwadrans przed końcem spotkania. Zapowiedź kolejnego nie może otworzyć mikrofonu.
    assert not mowa
    assert q.monitor.na_spotkaniu(termin.timestamp())
    assert not q.monitor.na_spotkaniu(termin.timestamp() + 3600)
    await q.powiedz(termin)
    assert not mowa  # spotkania stykają się, nawet zanim odświeży się kalendarz
    await q.ustaw_prog(termin)
    assert znacznik.is_file()
    wydarzenia.pop(1)
    await q.monitor.terminy(start)
    await q.ustaw_prog(start)
    assert not znacznik.exists() and not q.hass.data["jarvis.spotkanie"]
    await q.powiedz(start)
    assert mowa[0]["start_message"] == "Za kwadrans masz spotkanie „Plan”. Chcesz się razem przygotować?"
    assert "dwa pytania" in mowa[0]["extra_system_prompt"] and "Prywatny opis" not in str(mowa)
    await q.monitor.wczytaj()
    await q.monitor.terminy(start)
    await q.powiedz(start)
    assert len(mowa) == 1
    nowy = start + timedelta(minutes=30)
    wydarzenia[-1] = CalendarEvent(nowy, nowy + timedelta(hours=1), "Plan")
    await q.monitor.terminy(termin)
    q.zegarek().state = "listening"
    await q.powiedz(termin)
    assert len(mowa) == 1
    q.zegarek().state = "idle"
    q.hass.states.async_set("switch.jarvis_wycisz_mikrofon", "on")
    await q.powiedz(termin + timedelta(minutes=2))
    assert mowa[-1]["message"] == "O 10:30 masz spotkanie „Plan”."
    print("OK kalendarz: za kwadrans, odwołanie, przesunięcie, zajęty zegarek, wyciszony mikrofon")


async def cisza_na_spotkaniu(katalog):
    mowa = []
    q, t3 = await uruchom(katalog, mowa)
    await q.monitor.tryb("włącz")
    await q.przypomnij("Spacer", za_sekund=60)
    teraz = start + timedelta(minutes=1)
    t3.watki[None] = [watek("Plan", kiedy=teraz)]
    await q.sprawdz(teraz)
    # Już przy starcie HA, przed pierwszym odczytem listy wydarzeń.
    q.hass.states.async_set("calendar.jarvis", "on", {"all_day": False})
    znacznik = Path(katalog, "jarvis_wake", "spotkanie")
    await q.ustaw_prog(teraz)
    assert znacznik.is_file()
    await q.powiedz(teraz)
    assert not mowa and len(q.wpisy) == 2
    await q.powiedz(start + timedelta(minutes=15))
    assert not mowa
    q.hass.states.async_set("calendar.jarvis", "on", {"all_day": True})
    await q.ustaw_prog(start + timedelta(minutes=20))
    assert not znacznik.exists() and not q.hass.data["jarvis.spotkanie"]
    # Detektor ma być czulszy tylko wtedy, gdy Jarvis coś odtwarza.
    mowi = znacznik.with_name("mowi")
    for stan in ("playing", "idle", "playing", "unavailable"):
        q.hass.states.async_set("media_player.jarvis", stan)
        await q.hass.async_block_till_done()
        assert mowi.is_file() == (stan == "playing"), stan
    await q.powiedz(start + timedelta(minutes=20))
    assert len(mowa) == 1 and "Spacer" in str(mowa[0]) and not q.wpisy
    # Spotkanie zaczęło się, gdy T3 jeszcze pobierało treść odpowiedzi.
    await q.monitor.tryb("włącz")
    t3.watki[None] = [watek("Wynik", kiedy=teraz)]
    await q.sprawdz(teraz)

    async def rozpocznij(hass, paczka):
        hass.states.async_set("calendar.jarvis", "on", {"all_day": False})
        return "Odpowiedź", []

    with patch.object(odzywanie, "ogloszenie", side_effect=rozpocznij) as oglos:
        await q.powiedz(teraz)
        oglos.assert_awaited_once()
    assert len(mowa) == 1 and len(q.wpisy) == 1
    print("OK cisza na spotkaniu, T3, odroczone przypomnienie i wydarzenie całodniowe")


async def main():
    fragment()
    for test in (watki, kwadrans, spotkania, cisza_na_spotkaniu):
        with TemporaryDirectory() as katalog, patch.object(dt_util, "now", return_value=start):
            await test(katalog)


asyncio.run(main())
