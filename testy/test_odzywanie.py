"""Z katalogu repo w PowerShell:
docker run --rm --network none -v "$($PWD.Path)/homeassistant/custom_components:/config/custom_components:ro" -v "$($PWD.Path)/testy/test_odzywanie.py:/config/test.py:ro" --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.3 /config/test.py
"""

import asyncio
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType, SimpleNamespace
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
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import chat_session, device_registry as dr, entity_registry as er, llm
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
        await po.odwolaj(numer, "cały cykl")  # model bywa nadgorliwy, a jednorazowy wpis i tak znika cały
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


async def w_domu():
    """„Daj znać, gdy pralka skończy”, „tell me when it gets below 20”."""
    dt_util.set_default_time_zone(PL)
    start = datetime(2026, 12, 22, 12, tzinfo=PL)
    with TemporaryDirectory() as katalog, patch.object(dt_util, "now", return_value=start) as teraz:
        hass = HomeAssistant(katalog)
        hass.config_entries = ConfigEntries(hass, {})
        loader.async_setup(hass)
        await bootstrap.async_load_base_functionality(hass)
        hass.auth = await auth_manager_from_config(hass, [], [])
        for skladnik in ("homeassistant", "conversation"):
            assert await async_setup_component(hass, skladnik, {}), skladnik
        wpis = ConfigEntry(
            data={}, discovery_keys=MappingProxyType({}), domain="x", minor_version=1, options={}, source="user",
            subentries_data=None, title="x", unique_id=None, version=1,
        )
        hass.config_entries._entries[wpis.entry_id] = wpis
        urzadzenie = dr.async_get(hass).async_get_or_create(config_entry_id=wpis.entry_id, identifiers={("x", "1")})
        rejestr = er.async_get(hass)
        rejestr.async_get_or_create("switch", "x", "g", suggested_object_id="pralka", device_id=urzadzenie.id)
        rejestr.async_update_entity("switch.pralka", aliases=["Pralka", "washing machine"])
        rejestr.async_get_or_create("sensor", "x", "w", suggested_object_id="moc", device_id=urzadzenie.id,
                                    original_device_class="power")

        def stan(encja, wartosc, **atrybuty):
            hass.states.async_set(encja, wartosc, {"friendly_name": {
                "switch.pralka": "Pralka", "climate.salon": "Klimatyzacja", "media_player.tv": "TV"}.get(encja, encja), **atrybuty})

        stan("switch.pralka", "on")
        stan("sensor.moc", "2")
        stan("climate.salon", "off", current_temperature=22.5, hvac_modes=["off", "cool", "heat"])
        stan("media_player.tv", "playing")
        for encja in ("switch.pralka", "climate.salon", "media_player.tv"):
            async_expose_entity(hass, "conversation", encja, True)
        q = Kolejka(hass, godziny)
        narzedzie = next(t for t in q.narzedzia if t.name == "powiedz_gdy")

        async def ustaw(**args):
            return await narzedzie.async_call(hass, llm.ToolInput("powiedz_gdy", {"tekst": "Gotowe.", **args}), None)

        for args in [
            {"nazwa": "Zmywarka", "cecha": "stan", "wartosc": "off"},
            {"nazwa": "sensor.moc", "cecha": "stan", "wartosc": "5"},  # nie wystawiona
            {"nazwa": "Pralka", "cecha": "koniec pracy"},  # jeszcze nie pracuje
            {"nazwa": "TV", "cecha": "koniec pracy"},
            {"nazwa": "TV", "cecha": "stan"},
            {"nazwa": "TV", "cecha": "stan", "wartosc": "playing"},  # już się stało
            {"nazwa": "TV", "cecha": "stan", "wartosc": "on"},  # gra, czyli jest włączony
            {"nazwa": "TV", "cecha": "stan", "wartosc": "unavailable"},
            {"nazwa": "Klimatyzacja", "cecha": "stan", "wartosc": "heating"},  # takiego trybu nie ma
            {"nazwa": "TV", "cecha": "temperatura", "ponizej": 20},
            {"nazwa": "Klimatyzacja", "cecha": "temperatura"},
            {"nazwa": "Klimatyzacja", "cecha": "temperatura", "ponizej": 25},
        ]:
            assert (await ustaw(**args)).error, args
        assert not q.wpisy

        stan("sensor.moc", "430")
        wynik = await ustaw(nazwa="pralka", cecha="koniec pracy", tekst="The laundry is done.")
        assert not wynik.error and wynik.data["pilnuję_do"] == "2026-12-23 12:00", wynik.data
        assert not (await ustaw(nazwa="Klimatyzacja", cecha="temperatura", ponizej=20, godziny=2)).error
        assert not (await ustaw(nazwa="TV", cecha="stan", wartosc="Off", tekst="Film się skończył.")).error
        assert len((await q.lista())["wpisy"]) == 3

        powiedziane = []

        async def oglos(call):
            powiedziane.append(call.data["message"])

        hass.services.async_register("assist_satellite", "announce", oglos)
        q = Kolejka(hass, godziny)  # restart HA w trakcie prania
        await q.wczytaj()
        q.zegarek = lambda: SimpleNamespace(
            entity_id="assist_satellite.jarvis", state="idle", last_changed=start - timedelta(minutes=1),
            attributes={"supported_features": odzywanie.AssistSatelliteEntityFeature.ANNOUNCE})

        async def minelo(sekund):
            teraz.return_value = start + timedelta(seconds=sekund)
            await q.sprawdz_dom(teraz.return_value)
            await q.powiedz(teraz.return_value)

        await minelo(10)
        stan("sensor.moc", "unavailable")
        await minelo(20)
        stan("sensor.moc", "1")
        await minelo(30)
        stan("sensor.moc", "200")  # przerwa między etapami programu
        await minelo(200)
        stan("sensor.moc", "1")
        await minelo(210)
        await minelo(380)
        assert not powiedziane
        await minelo(391)
        assert powiedziane == ["The laundry is done."]
        stan("media_player.tv", "off")
        await minelo(400)
        assert powiedziane[1:] == ["Film się skończył."] and len(q.wpisy) == 1
        klima = {"encja": "climate.salon", "cecha": "stan"}
        for tryb, wlaczona in (("off", False), ("cool", True), ("heat", True)):  # HA nigdy nie podaje „on”
            stan("climate.salon", tryb, current_temperature=22.5)
            assert odzywanie.zaszlo(hass, klima | {"wartosc": "on"}) == wlaczona != odzywanie.zaszlo(hass, klima | {"wartosc": "off"})
        hass.states.async_set("sensor.osoba", "Praca")
        assert odzywanie.zaszlo(hass, {"encja": "sensor.osoba", "cecha": "stan", "wartosc": "praca"}), "nazwy stref mają wielkie litery"
        hass.data[odzywanie.KLUCZ] = "en"  # spóźnione przeprosiny też mają być po angielsku
        assert not (await ustaw(nazwa="TV", cecha="stan", wartosc="on", godziny=1)).error
        assert (await q.magazyn.async_load())[-1]["jezyk"] == "en"
        await minelo(2 * 3600 + 1)  # temperatura nie spadła, więc po czasie wpis znika bez słowa
        assert not q.wpisy and not await q.magazyn.async_load() and len(powiedziane) == 2
        await hass.async_stop(force=True)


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
        # HA usuwa z listy tylko po dokładnej nazwie. Gdy jej nie znajdzie, szuka Claude.
        class Lista(odzywanie.intent.IntentHandler):
            intent_type = "HassListRemoveItem"

            async def async_handle(self, intent_obj):
                if intent_obj.slots["item"]["value"] != "mleko":
                    raise odzywanie.intent.IntentHandleError("nie ma")
                return intent_obj.create_response()

        hass.states.async_set("todo.zakupy", "1", {"friendly_name": "Zakupów"})
        async_expose_entity(hass, "conversation", "todo.zakupy", True)
        odzywanie.intent.async_register(hass, Lista())
        odzywanie.przejmij(hass, odzywanie.LISTY)
        assert await lokalnie("usuń mleko z listy zakupów") is not None
        assert await lokalnie("usuń myszkę z listy zakupów") is None

        odp = await lokalnie("która jest godzina")
        assert odp is not None and odp.error_code is None
        odp = await lokalnie("która jest godzina za 5 minut")
        print("odłożone polecenie HA:", odp and odp.speech)
        await hass.async_stop(force=True)


asyncio.run(restart())
asyncio.run(cykle())
asyncio.run(w_domu())
asyncio.run(minutniki())
print("OK")
