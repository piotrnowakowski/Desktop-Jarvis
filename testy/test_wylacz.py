"""Z katalogu repo w PowerShell:
docker run --rm --network none -v "$($PWD.Path)/homeassistant/custom_components:/config/custom_components:ro" -v "$($PWD.Path)/testy:/testy:ro" -e PYTHONPATH=/config --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.3 /testy/test_wylacz.py
"""

import asyncio
import time
from tempfile import TemporaryDirectory

from custom_components.jarvis import wylacz
from homeassistant import bootstrap, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import intent, llm
from homeassistant.setup import async_setup_component


async def test(katalog):
    hass = HomeAssistant(katalog)
    hass.config_entries = ConfigEntries(hass, {})
    loader.async_setup(hass)
    await bootstrap.async_load_base_functionality(hass)
    hass.auth = await auth_manager_from_config(hass, [], [])
    for skladnik in ("homeassistant", "conversation"):
        assert await async_setup_component(hass, skladnik, {})

    def ustaw(ident, stan, **atrybuty):
        hass.states.async_set(ident, stan, {"friendly_name": ident.split(".")[1], **atrybuty})

    async def wylacz_urzadzenie(call):
        ident, = call.data["entity_id"]
        if ident == "humidifier.nawilzacz" and hass.states.is_state(ident, "on"):
            await asyncio.sleep(0.25)
            raise RuntimeError("Device operation timeout")
        if ident == "light.lampa":
            hass.loop.call_later(0.1, ustaw, ident, "off")

    for domena in ("light", "humidifier", "switch"):
        hass.services.async_register(domena, "turn_off", wylacz_urzadzenie)

    async def polecenie(domena, typ="HassTurnOff"):
        ha = next(h for h in intent.async_get(hass) if h.intent_type == typ)
        tool = llm.IntentTool("intent__" + typ, ha)
        wynik = await tool.async_call(
            hass, llm.ToolInput(tool.name, {"domain": [domena]}),
            llm.LLMContext("conversation", Context(), "pl", None, None),
        )
        return wynik.data

    async def niedostepne(oczekiwany):
        for domena in ("light", "humidifier"):
            wynik = await polecenie(domena)
            print(domena, "unavailable", wynik["response_type"], wynik["data"].get("code", "-"))
            assert wynik["response_type"] == oczekiwany, wynik
            if oczekiwany == "error":
                assert "Nie mam dostępu do stanu" in wynik["speech"]["plain"]["speech"]

    ustaw("light.choinka", "unavailable")
    ustaw("humidifier.nawilzacz", "unavailable")
    await niedostepne("action_done")
    await wylacz.async_setup(hass, {"humidifier.zasilany": "switch.choinka"})
    hass.states.async_remove("humidifier.nawilzacz")
    hass.states.async_set("humidifier.nawilzacz", "unavailable", timestamp=time.time() - 61)
    await niedostepne("error")
    ustaw("light.lampa", "on")
    wynik = await polecenie("light")
    assert wynik["response_type"] == "error" and "success" not in wynik["data"]
    opis = wynik["speech"]["plain"]["speech"]
    assert "choinka" in opis and "lampa" not in opis
    ustaw("light.choinka", "off")
    ustaw("light.lampa", "on")
    assert (await polecenie("light"))["response_type"] == "action_done"
    assert hass.states.is_state("light.lampa", "off")
    ustaw("humidifier.nawilzacz", "on")
    assert (await polecenie("humidifier"))["response_type"] == "error"
    for stan in ("on", "unknown", "unavailable"):
        ustaw("switch.gniazdko", stan)
        assert (await polecenie("switch"))["response_type"] == "error"
    ustaw("switch.gniazdko", "off", assumed_state=True)
    assert (await polecenie("switch"))["response_type"] == "error"

    async def wlacz_tv(call):
        await asyncio.sleep(0.3)  # Dłużej niż HA czeka domyślnie na usługę.
        ustaw("media_player.tv", "on")

    async def wlacz_choinke(call):
        hass.loop.call_later(0.1, ustaw, "switch.gniazdko", "on")

    async def bez_zmiany(call):
        pass

    hass.services.async_register("media_player", "turn_on", wlacz_tv)
    hass.services.async_register("switch", "turn_on", wlacz_choinke)
    for ident in ("media_player.tv", "switch.gniazdko"):
        ustaw(ident, "off")
        wynik = await polecenie(ident.split(".")[0], "HassTurnOn")
        assert wynik["response_type"] == "action_done" and hass.states.is_state(ident, "on"), wynik
    hass.services.async_register("media_player", "turn_on", bez_zmiany)
    for stan in ("off", "unavailable", "unknown"):
        ustaw("media_player.tv", stan)
        assert (await polecenie("media_player", "HassTurnOn"))["response_type"] == "error"
    ustaw("media_player.tv", "on", assumed_state=True)
    assert (await polecenie("media_player", "HassTurnOn"))["response_type"] == "error"
    ustaw("media_player.tv", "playing")
    assert (await polecenie("media_player", "HassTurnOn"))["response_type"] == "action_done"
    hass.services.async_register("button", "press", bez_zmiany)
    ustaw("button.dzwonek", "unknown")
    assert (await polecenie("button", "HassTurnOn"))["response_type"] == "action_done"
    print("OK HassTurnOn: TV, gniazdko, brak potwierdzenia, odtwarzanie i przycisk")

    # Nawilżacz wpięty w gniazdko choinki, jak 30.12.2026.
    hass.states.async_remove("humidifier.nawilzacz")
    komendy = []

    async def timeout_xiaomi(call):
        komendy.append(call.service)
        await asyncio.sleep(0.25)
        raise RuntimeError("Device operation timeout")

    async def wlacz_nawilzacz(call):
        if hass.states.is_state("humidifier.zasilany", "unavailable"):
            return
        komendy.append(call.service)
        ustaw("humidifier.zasilany", "on")

    hass.services.async_register("humidifier", "turn_off", timeout_xiaomi)
    hass.services.async_register("humidifier", "turn_on", wlacz_nawilzacz)
    ustaw("switch.choinka", "on")
    ustaw("humidifier.zasilany", "on")
    assert (await polecenie("humidifier"))["response_type"] == "error"  # Prąd jest, więc to prawdziwy błąd.
    hass.loop.call_later(0.1, ustaw, "switch.choinka", "off")
    wynik = await polecenie("humidifier")
    assert wynik["response_type"] == "action_done" and not wynik["data"]["failed"], wynik
    assert hass.states.is_state("humidifier.zasilany", "on")  # HA pokazuje jeszcze stary stan.

    komendy.clear()
    for stan in ("on", "unavailable"):
        ustaw("humidifier.zasilany", stan)
        assert (await polecenie("humidifier"))["response_type"] == "action_done"
        wynik = await polecenie("humidifier", "HassTurnOn")
        assert wynik["response_type"] == "error" and "gniazdko choinka" in wynik["speech"]["plain"]["speech"], wynik
    assert not komendy

    # „Włącz choinkę i nawilżacz”: gniazdko rusza po chwili, nawilżacz wraca do sieci jeszcze później.
    ustaw("humidifier.zasilany", "on")
    hass.loop.call_later(0.5, ustaw, "switch.choinka", "on")
    hass.loop.call_later(1, ustaw, "humidifier.zasilany", "unavailable")
    hass.loop.call_later(2, ustaw, "humidifier.zasilany", "off")
    assert (await polecenie("humidifier", "HassTurnOn"))["response_type"] == "action_done"
    assert komendy == ["turn_on"] and hass.states.is_state("humidifier.zasilany", "on")
    print("OK zasilanie z gniazdka: odcięte w trakcie, wyłączone i dopiero włączone")

    # Chwilowa utrata połączenia z Xiaomi, gdy gniazdko od dawna ma prąd.
    async def wylacz_nawilzacz(call):
        if hass.states.is_state("humidifier.zasilany", "unavailable"):
            return  # HA pomija niedostępne encje.
        komendy.append(call.service)
        ustaw("humidifier.zasilany", "off")

    hass.services.async_register("humidifier", "turn_off", wylacz_nawilzacz)
    dawno = time.time() - 61
    hass.states.async_remove("switch.choinka")
    hass.states.async_set("switch.choinka", "on", timestamp=dawno)
    for typ, usluga, przed, po in (("HassTurnOff", "turn_off", "on", "off"), ("HassTurnOn", "turn_on", "off", "on")):
        komendy.clear()
        ustaw("humidifier.zasilany", "unavailable")
        hass.loop.call_later(1.2, ustaw, "humidifier.zasilany", przed)
        assert (await polecenie("humidifier", typ))["response_type"] == "action_done"
        assert komendy == [usluga] and hass.states.is_state("humidifier.zasilany", po)

    # Długo niedostępny: od razu błąd. Niedawno, ale nie wraca: błąd po 5 s.
    for od, najmniej, najwiecej in ((dawno, 0, 2), (None, 4, 7)):
        komendy.clear()
        hass.states.async_remove("humidifier.zasilany")
        hass.states.async_set("humidifier.zasilany", "unavailable", timestamp=od)
        start = time.monotonic()
        assert (await polecenie("humidifier"))["response_type"] == "error"
        assert najmniej <= time.monotonic() - start <= najwiecej and not komendy
    print("OK utrata połączenia: krótka, długa i bez powrotu")
    await hass.async_stop(force=True)


with TemporaryDirectory() as katalog:
    asyncio.run(test(katalog))
