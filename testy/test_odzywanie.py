"""Z katalogu repo w PowerShell:
docker run --rm --network none -v "$($PWD.Path)/homeassistant/custom_components:/config/custom_components:ro" -v "$($PWD.Path)/testy/test_odzywanie.py:/config/test.py:ro" --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.3 /config/test.py
"""

import asyncio
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from custom_components.jarvis import odzywanie
from custom_components.jarvis.odzywanie import DNI, Kolejka, cisza, nastepny, stan_watku, termin
from homeassistant import bootstrap, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.components.conversation import (
    HOME_ASSISTANT_AGENT,
    ConversationInput,
    async_get_agent,
    async_get_chat_log,
)
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import chat_session, llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

PL = ZoneInfo("Europe/Warsaw")
wiosna = datetime(2026, 3, 29, 1, 55, tzinfo=PL)
jesien = datetime(2026, 10, 25, 2, 55, tzinfo=PL)
noc = datetime(2026, 12, 31, 23, 55, tzinfo=PL)
for teraz, wynik in [(wiosna, "03:05 +0200"), (jesien, "02:05 +0100"), (noc, "00:05 +0100")]:
    assert datetime.fromtimestamp(termin(teraz, 600), PL).strftime("%H:%M %z") == wynik
assert termin(jesien, kiedy="dziś 02:05") == jesien.timestamp() + 600
assert termin(noc, kiedy="jutro 08:00") == termin(noc, kiedy="2027-01-01 08:00")
for zmiana, godzin in [(wiosna, 23), (jesien, 25)]:
    przed = (zmiana - timedelta(days=1)).replace(hour=8, minute=0)
    assert nastepny(przed, DNI, "08:00") == przed.timestamp() + godzin * 3600
assert nastepny(wiosna, DNI, "02:30") == wiosna.replace(hour=3, minute=30).timestamp()
assert nastepny(jesien, DNI, "02:30") == datetime(2026, 10, 26, 2, 30, tzinfo=PL).timestamp()
for sekundy, kiedy in [
    (0, None),
    (-1, None),
    (10**12, None),
    (None, None),
    (1, "jutro 08:00"),
    (None, "dziś 01:54"),
    (None, "dziś 02:10"),
    (None, "jutro 25:00"),
    (None, "jutro 24:00"),
]:
    try:
        termin(wiosna, sekundy, kiedy)
    except ValueError:
        continue
    raise AssertionError((sekundy, kiedy))

godziny = time(23), time(8)
assert cisza(time(23), *godziny) and cisza(time(0), *godziny) and not cisza(time(8), *godziny)
watek = {"threadId": "test", "title": "Plan", "status": "running"}
dane = {"thread": watek, "items": [{"text": "Zakończono"}]}  # tak oddaje to t3.py
assert stan_watku(dane, "test") is None
watek.update(status="waiting", blockedOnThreadWait=True)
assert stan_watku(dane, "test") is None
watek.update(blockedOnThreadWait=False)  # praca w tle, nie pytanie do użytkownika
assert stan_watku(dane, "test") is None
watek.update(pendingRequestCount=1)
assert stan_watku(dane, "test") == ("Plan", "czeka na twoją odpowiedź")
# Skończony wątek ma w T3 settled=false, dopóki użytkownik sam go nie odłoży.
watek.update(status="completed", pendingRequestCount=0, settled=False)
assert stan_watku(dane, "test") == ("Plan", "ma nową odpowiedź")


async def restart():
    with TemporaryDirectory() as katalog:
        hass = HomeAssistant(katalog)
        przed = Kolejka(hass, godziny)
        # Format sprzed dodania cykli.
        await przed.magazyn.async_save([{"numer": "stary", "tekst": "pranie", "czas": noc.timestamp()}])
        po = Kolejka(hass, godziny)
        await po.wczytaj()
        [zapisany] = (await po.lista())["wpisy"]
        numer = zapisany.pop("numer")
        assert numer == "stary" and zapisany["tekst"] == "pranie" and "cykl" not in zapisany
        assert zapisany["termin"] == f"{noc.astimezone(dt_util.DEFAULT_TIME_ZONE):%Y-%m-%d %H:%M}"
        await po.odwolaj(numer)
        assert await przed.magazyn.async_load() == []
        dlugi = "mcp:launch:" + "a1" * 32  # tak T3 nazywa wątki założone przez MCP
        for i in range(5):
            await po.pilnuj(threadId=f"{dlugi}-{i}", tytul=f"Wątek {i}")
        assert "„Wątek 0”" in (await po.pilnuj(threadId=f"{dlugi}-0", tytul="Wątek 0"))["tekst"]
        try:
            await po.pilnuj(threadId="nadmiarowy", tytul="Nadmiarowy")
        except ValueError:
            pass
        else:
            raise AssertionError("Przekroczono limit pilnowania")
        assert len(po.wpisy) == 5
        await po.sprawdz(datetime.now(PL) + timedelta(days=2))
        assert all(w["stan"] == "upłynął limit" for w in po.wpisy)
        po = Kolejka(hass, godziny)
        await po.wczytaj()
        assert len(po.wpisy) == 5


async def cykle():
    dt_util.set_default_time_zone(PL)
    wtorek = datetime(2026, 12, 22, 12, tzinfo=PL)
    with TemporaryDirectory() as katalog, patch.object(dt_util, "now", return_value=wtorek) as teraz:
        hass = HomeAssistant(katalog)
        q = Kolejka(hass, godziny)
        narzedzia = {t.name: t for t in q.narzedzia}

        async def wywolaj(nazwa, **args):
            return await narzedzia[nazwa].async_call(hass, llm.ToolInput(nazwa, args), None)

        for args in [
            {"dni": []}, {"dni": ["co drugi wtorek"]}, {"godzina": "24:00"},
            {"za_sekund": 60}, {"kiedy": "jutro 12:00"}, {"do": "2027-01-01"}, {"co": 2},
        ]:
            dane = {"tekst": "test", "dni": ["środa"], "godzina": "10:00", **args}
            assert (await wywolaj("przypomnij", **dane)).error, args
        assert not q.wpisy
        wynik = await wywolaj("przypomnij", tekst="podlewanie", dni=["środa"], godzina="10:00")
        assert wynik.data == {
            "tekst": "podlewanie", "cykl": "w środy o 10:00",
            "termin": "2026-12-23 10:00", "dzień terminu": "jutro",
        }
        [wpis] = (await q.lista())["wpisy"]
        numer = wpis.pop("numer")
        assert wpis == wynik.data
        assert (await wywolaj("odwolaj", numer=numer)).error
        assert (await wywolaj("zmien_godzine", numer=numer, godzina="09:00")).error
        zmiana = await wywolaj("zmien_godzine", numer=numer, godzina="09:00", zakres="cały cykl")
        assert zmiana.data["termin"] == "2026-12-23 09:00"
        assert [w["numer"] for w in await q.magazyn.async_load()] == [numer]
        raz = await wywolaj("zmien_godzine", numer=numer, godzina="11:00", zakres="najbliższe")
        assert raz.data["termin"] == "2026-12-23 11:00"
        assert raz.data["cykl"] == "w środy o 09:00"
        await q.wczytaj()
        assert (await q.lista())["wpisy"] == [{"numer": numer, **raz.data}]
        pomin = await wywolaj("odwolaj", numer=numer, zakres="najbliższe")
        assert pomin.data["następne"]["termin"] == "2026-12-30 09:00"
        assert pomin.data["następne"]["dzień terminu"] == "środa, za 8 dni"
        with patch.object(q.magazyn, "async_save", return_value=None):
            assert (await wywolaj("zmien_godzine", numer=numer, godzina="08:00", zakres="cały cykl")).error
        assert q.wpisy == await q.magazyn.async_load()
        assert (await q.zmien_godzine(numer, "08:00", "cały cykl"))["termin"] == "2026-12-30 08:00"
        await q.odwolaj(numer, "cały cykl")
        assert not await q.magazyn.async_load()

        for dni, godzina, cykl, data in [
            (DNI[:5], "07:30", "w dni robocze", "2026-12-23"),
            (["czwartek", "poniedziałek"], "18:00", "w poniedziałki i czwartki", "2026-12-24"),
            (DNI, "08:00", "codziennie", "2026-12-23"),
        ]:
            wynik = await q.przypomnij("tabletki", dni=dni, godzina=godzina)
            assert wynik["cykl"] == f"{cykl} o {godzina}"
            assert wynik["termin"] == f"{data} {godzina}"
            if dni != DNI:
                await q.odwolaj(q.wpisy[0]["numer"], "cały cykl")

        ogloszenia = []

        async def oglos(call):
            ogloszenia.append(call.data["start_message"])
            assert "przypomnij" in call.data["extra_system_prompt"]

        hass.services.async_register("assist_satellite", "start_conversation", oglos)

        async def uruchom(czas):
            teraz.return_value = czas
            po = Kolejka(hass, godziny)
            await po.wczytaj()
            po.zegarek = lambda: SimpleNamespace(
                entity_id="assist_satellite.jarvis", state="idle", last_changed=czas - timedelta(minutes=1),
                attributes={"supported_features": odzywanie.AssistSatelliteEntityFeature.START_CONVERSATION},
            )
            return po

        sobota = wtorek.replace(hour=8) + timedelta(days=4)  # trzy doby po terminie
        [cykl] = q.wpisy
        await q.magazyn.async_save([
            {"tekst": "bez czasu", "numer": "0"}, None, dict(cykl, dni=[]),
            dict(cykl, godzina="25:00"), dict(cykl, czas="jutro"), cykl,
        ])
        plik = Path(q.magazyn.path)
        oryginal = plik.read_bytes()
        with patch.object(odzywanie._LOGGER, "warning") as ostrzez:
            po = await uruchom(sobota)
        assert ostrzez.called and len((await po.lista())["wpisy"]) == 1
        assert po.wpisy == q.wpisy
        await po.powiedz(sobota)
        await po.powiedz(sobota)
        assert ogloszenia == ["Przepraszam za spóźnienie. Przypomnienie: tabletki."]
        assert any(p.read_bytes() == oryginal for p in plik.parent.glob("jarvis.odzywanie.*"))
        po = await uruchom(sobota)
        [cykl] = po.wpisy
        assert cykl["numer"] == q.wpisy[0]["numer"]
        assert cykl["czas"] == sobota.replace(day=27, hour=8).timestamp()
        await po.przypomnij("tabletki", za_sekund=300)
        zostal, odlozone = po.wpisy
        assert zostal == cykl and "dni" not in odlozone
        assert odlozone["czas"] == sobota.timestamp() + 300
        teraz.return_value = sobota + timedelta(minutes=5)
        await po.powiedz(teraz.return_value)
        assert po.wpisy == [cykl] and len(ogloszenia) == 2

        # Awaria po wypowiedzeniu, przed utrwaleniem nowego terminu.
        niedziela = datetime.fromtimestamp(cykl["czas"], PL)
        teraz.return_value = niedziela
        with (
            patch.object(po.magazyn, "async_save", return_value=None),
            patch.object(odzywanie._LOGGER, "warning") as ostrzez,
        ):
            await po.powiedz(niedziela)
            ostrzez.assert_called_once()
        assert po.wpisy == [cykl] and len(ogloszenia) == 3
        po = await uruchom(niedziela)
        await po.powiedz(niedziela)
        [w] = await po.magazyn.async_load()
        assert len(ogloszenia) == 4 and w["czas"] == (niedziela + timedelta(days=1)).timestamp()
        q.wpisy = [{"numer": str(i), "tekst": "test", "czas": w["czas"]} for i in range(49)]
        wyniki = await asyncio.gather(*(
            wywolaj("przypomnij", tekst=tekst, dni=DNI, godzina="12:00")
            for tekst in ("obiad", "spacer")
        ))
        assert sum(bool(wynik.error) for wynik in wyniki) == 1
        assert len(await q.magazyn.async_load()) == 50


async def minutniki():
    """Prawdziwe polskie zdania HA: co zostaje w HA, a co idzie do Claude'a."""
    with TemporaryDirectory() as katalog:
        hass = HomeAssistant(katalog)
        hass.config.language = "pl"
        hass.config_entries = ConfigEntries(hass, {})
        loader.async_setup(hass)
        await bootstrap.async_load_base_functionality(hass)
        hass.auth = await auth_manager_from_config(hass, [], [])
        for skladnik in ("homeassistant", "conversation"):
            assert await async_setup_component(hass, skladnik, {}), skladnik
        await odzywanie.async_setup(hass, [time(23), time(8)])
        await hass.async_block_till_done()
        agent = async_get_agent(hass, HOME_ASSISTANT_AGENT)

        async def lokalnie(tekst):
            wejscie = ConversationInput(
                text=tekst, context=Context(), conversation_id=None, device_id="zegarek",
                satellite_id=None, language="pl", agent_id="conversation.claude_conversation",
            )
            with (
                chat_session.async_get_chat_session(hass, context=wejscie.context) as sesja,
                async_get_chat_log(hass, sesja, wejscie) as log,
            ):
                return await agent.async_handle_intents(wejscie, log)

        for tekst in [
            "ustaw minutnik na pięć minut",
            "przypomnij mi o praniu za 20 minut",
            "przypomnij mi o praniu za dwadzieścia sekund",
            "anuluj minutnik",
            "anuluj wszystkie minutniki",
            "ile zostało na minutniku",
            "dodaj pięć minut do minutnika",
            "przypominaj mi w każdą środę o dziesiątej o podlaniu kwiatów",
            "przypomnij mi codziennie o ósmej o tabletkach",
            "przypominaj w dni robocze o siódmej trzydzieści o śniadaniu",
            "przypominaj w poniedziałki i czwartki o osiemnastej o basenie",
            "w tę środę nie przypominaj",
            "pomiń najbliższe",
            "odłóż o pięć minut",
        ]:
            rozpoznane = await agent.async_recognize_intents(
                ConversationInput(tekst, Context(), None, "zegarek", None, "pl", HOME_ASSISTANT_AGENT)
            )
            odp = await lokalnie(tekst)
            print(f"{[r.intent.name for r in rozpoznane] or '-'} {tekst} -> {'Claude' if odp is None else odp.speech}")
            assert odp is None, tekst
        odp = await lokalnie("która jest godzina")
        assert odp is not None and odp.error_code is None
        odp = await lokalnie("która jest godzina za 5 minut")
        print("odłożone polecenie HA:", odp and odp.speech)
        await hass.async_stop(force=True)


asyncio.run(restart())
asyncio.run(cykle())
asyncio.run(minutniki())
print("OK")
