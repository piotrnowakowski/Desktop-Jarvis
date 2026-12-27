"""Sprawdź efekt HassTurnOff przed odpowiedzią lokalną i odpowiedzią dla modelu."""

import asyncio

from homeassistant.components.intent import OnOffIntentHandler
from homeassistant.core import callback
from homeassistant.helpers import intent
from homeassistant.helpers.event import async_track_state_change_event


class Wylacz(OnOffIntentHandler):
    async def _run_then_background(self, task):
        # HA po 200 ms zwraca sukces, choć np. Xiaomi zgłasza błąd dopiero po kilku sekundach.
        async with asyncio.timeout(10):
            await task

    async def async_handle_states(self, intent_obj, match_result, *args):
        hass = intent_obj.hass
        cele = {s.entity_id: s for s in match_result.states}
        try:
            wynik = await super().async_handle_states(intent_obj, match_result, *args)
        except intent.IntentHandleError:
            # Gdy zawiodły wszystkie usługi, HA nie zwraca listy wyników.
            wynik = None
            bledy = set(cele)
        else:
            bledy = {cel.id for cel in wynik.failed_results}

        # HassTurnOff obsługuje też zamykanie rolet i zaworów oraz otwieranie zamków.
        oczekiwane = {"cover": "closed", "valve": "closed", "lock": "unlocked"}
        gotowe = asyncio.Event()

        def sprawdz():
            niedostepne, brak, czekamy = [], [], False
            for ident, cel in cele.items():
                stan = hass.states.get(ident)
                if not stan or stan.state in ("unknown", "unavailable"):
                    niedostepne.append(cel.name)
                elif ident in bledy or stan.attributes.get("assumed_state"):
                    brak.append(cel.name)
                elif stan.state != oczekiwane.get(cel.domain, "off"):
                    brak.append(cel.name)
                    czekamy = True
            return niedostepne, brak, czekamy

        @callback
        def zmiana(event):
            _, _, czekamy = sprawdz()
            if not czekamy:
                gotowe.set()

        niedostepne, brak, czekamy = sprawdz()
        if czekamy:
            usun = async_track_state_change_event(hass, list(cele), zmiana)
            try:
                async with asyncio.timeout(3):
                    await gotowe.wait()
            except TimeoutError:
                pass
            finally:
                usun()
            niedostepne, brak, _ = sprawdz()

        if wynik is not None and cele and not (niedostepne or brak):
            wynik.async_set_states([hass.states.get(ident) for ident in cele])
            return wynik

        komunikat = "Nie mogę potwierdzić wykonania polecenia."
        if niedostepne:
            komunikat += " Nie mam dostępu do stanu urządzeń: " + ", ".join(niedostepne) + "."
        if brak:
            komunikat += " Bez potwierdzenia: " + ", ".join(brak) + "."
        blad = intent_obj.create_response()
        blad.async_set_error(intent.IntentResponseErrorCode.FAILED_TO_HANDLE, komunikat)
        return blad


async def async_setup(hass):
    ha = next(h for h in intent.async_get(hass) if h.intent_type == intent.INTENT_TURN_OFF)
    handler = Wylacz(
        ha.intent_type, ha.domain, ha.service,
        description=ha.description, device_classes=ha.device_classes,
    )
    intent.async_remove(hass, ha.intent_type)
    intent.async_register(hass, handler)
