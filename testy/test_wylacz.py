"""Z katalogu repo w PowerShell:
docker run --rm --network none -v "$($PWD.Path)/homeassistant/custom_components:/config/custom_components:ro" -v "$($PWD.Path)/testy:/testy:ro" -e PYTHONPATH=/config --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.3 /testy/test_wylacz.py
"""

import asyncio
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
    await wylacz.async_setup(hass)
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
    await hass.async_stop(force=True)


with TemporaryDirectory() as katalog:
    asyncio.run(test(katalog))
