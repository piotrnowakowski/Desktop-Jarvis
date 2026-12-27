"""Sprawdź efekt włączenia i wyłączenia przed odpowiedzią lokalną i dla modelu."""

import asyncio

from homeassistant.components.intent import OnOffIntentHandler
from homeassistant.core import callback
from homeassistant.helpers import intent
from homeassistant.helpers.event import async_track_state_change_event


class SprawdzStan(OnOffIntentHandler):
    def __init__(self, ha):
        super().__init__(ha.intent_type, ha.domain, ha.service,
                         description=ha.description, device_classes=ha.device_classes)
        self.ha = ha

    def sprawdzalny(self, cel):
        # Przyciski, sceny i skrypty wykonują akcję, nie muszą pozostać włączone.
        return self.intent_type == intent.INTENT_TURN_OFF or cel.domain not in (
            "button", "input_button", "scene", "script",
        )

    async def async_call_service(self, domain, service, intent_obj, state):
        handler = super() if self.sprawdzalny(state) else self.ha
        await handler.async_call_service(domain, service, intent_obj, state)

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

        wlacz = self.intent_type == intent.INTENT_TURN_ON
        oczekiwane = {
            "cover": "open" if wlacz else "closed",
            "valve": "open" if wlacz else "closed",
            "lock": "locked" if wlacz else "unlocked",
        }
        gotowe = asyncio.Event()

        def sprawdz():
            niedostepne, brak, czekamy = [], [], False
            for ident, cel in cele.items():
                stan = hass.states.get(ident)
                if not self.sprawdzalny(cel) and ident not in bledy:
                    continue
                if not stan or stan.state in ("unknown", "unavailable"):
                    niedostepne.append(cel.name)
                elif ident in bledy or stan.attributes.get("assumed_state"):
                    brak.append(cel.name)
                elif wlacz and cel.domain == "media_player" and stan.state in ("playing", "paused", "idle", "buffering"):
                    continue
                elif wlacz and cel.domain == "climate" and stan.state != "off":
                    continue
                elif stan.state != oczekiwane.get(cel.domain, "on" if wlacz else "off"):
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
            wynik.async_set_states([hass.states.get(ident) or cel for ident, cel in cele.items()])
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
    for typ in (intent.INTENT_TURN_OFF, intent.INTENT_TURN_ON):
        ha = next(h for h in intent.async_get(hass) if h.intent_type == typ)
        handler = SprawdzStan(ha)
        intent.async_remove(hass, ha.intent_type)
        intent.async_register(hass, handler)
