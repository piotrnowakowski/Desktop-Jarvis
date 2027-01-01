"""Sprawdź efekt włączenia i wyłączenia przed odpowiedzią lokalną i dla modelu."""

import asyncio
from datetime import timedelta

from homeassistant.components.intent import OnOffIntentHandler
from homeassistant.core import callback
from homeassistant.helpers import intent
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util


class SprawdzStan(OnOffIntentHandler):
    def __init__(self, ha, zasilanie):
        super().__init__(ha.intent_type, ha.domain, ha.service,
                         description=ha.description, device_classes=ha.device_classes)
        self.ha = ha
        self.zasilanie = zasilanie

    def sprawdzalny(self, cel):
        # Przyciski, sceny i skrypty wykonują akcję, nie muszą pozostać włączone.
        return self.intent_type == intent.INTENT_TURN_OFF or cel.domain not in (
            "button", "input_button", "scene", "script",
        )

    async def async_call_service(self, domain, service, intent_obj, state):
        hass = intent_obj.hass
        try:
            async with asyncio.timeout(20):
                if self.intent_type == intent.INTENT_TURN_ON:
                    await self.czekaj_na_prad(hass, state.entity_id)
                async with asyncio.timeout(5):
                    await self.czekaj_na_powrot(hass, state.entity_id)
        except TimeoutError:
            pass
        if self.bez_pradu(hass, state.entity_id):
            return
        handler = super() if self.sprawdzalny(state) else self.ha
        try:
            await handler.async_call_service(domain, service, intent_obj, state)
        except Exception:
            # „Zgaś choinkę i wyłącz nawilżacz”: gniazdko mogło odciąć prąd w trakcie komendy.
            if not self.bez_pradu(hass, state.entity_id):
                raise

    def bez_pradu(self, hass, ident):
        gniazdko = self.zasilanie.get(ident)
        return gniazdko is not None and hass.states.is_state(gniazdko, "off")

    async def czekaj_na_prad(self, hass, ident):
        """Po włączeniu gniazdka urządzenie wraca do sieci po 11–15 s. Do tego czasu HA pomija komendy."""
        if ident not in self.zasilanie:
            return
        start = dt_util.utcnow()
        while True:
            teraz = dt_util.utcnow()
            gniazdko, stan = hass.states.get(self.zasilanie[ident]), hass.states.get(ident)
            if self.bez_pradu(hass, ident):
                # Gniazdko może właśnie włączać równoległe polecenie.
                if teraz - start > timedelta(seconds=3):
                    return
            elif (
                not gniazdko or gniazdko.state != "on"
                or teraz - gniazdko.last_changed > timedelta(seconds=20)
                # Stan starszy niż włączenie gniazdka pochodzi sprzed odcięcia prądu.
                or stan and stan.state not in ("unknown", "unavailable") and stan.last_reported > gniazdko.last_changed
            ):
                return
            await asyncio.sleep(0.5)

    async def czekaj_na_powrot(self, hass, ident):
        """Nawilżacz gubi połączenie z Xiaomi, zwykle na 1–2 s, a HA pomija wtedy komendy."""
        while (
            ident.startswith("humidifier.") and hass.states.is_state(ident, "unavailable")
            and not self.bez_pradu(hass, ident)
            # Po minucie to już nie jest chwilowa przerwa.
            and dt_util.utcnow() - hass.states.get(ident).last_changed < timedelta(minutes=1)
        ):
            await asyncio.sleep(0.5)

    async def _run_then_background(self, task):
        # HA po 200 ms zwraca sukces, choć np. Xiaomi zgłasza błąd dopiero po kilku sekundach.
        async with asyncio.timeout(10):
            await task

    async def async_handle_states(self, intent_obj, match_result, *args):
        hass = intent_obj.hass
        cele = {s.entity_id: s for s in match_result.states}
        en = (intent_obj.language or "").startswith("en")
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
            odciete, niedostepne, brak, czekamy = [], [], [], False
            for ident, cel in cele.items():
                stan = hass.states.get(ident)
                if not self.sprawdzalny(cel) and ident not in bledy:
                    continue
                if self.bez_pradu(hass, ident):
                    # Bez prądu na pewno jest wyłączone, nawet gdy HA pokazuje jeszcze stary stan.
                    if wlacz:
                        gniazdko = hass.states.get(self.zasilanie[ident])
                        odciete.append(f"{cel.name} ({'plug' if en else 'gniazdko'} {gniazdko.name})")
                elif not stan or stan.state in ("unknown", "unavailable"):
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
            return odciete, niedostepne, brak, czekamy

        @callback
        def zmiana(event):
            *_, czekamy = sprawdz()
            if not czekamy:
                gotowe.set()

        odciete, niedostepne, brak, czekamy = sprawdz()
        if czekamy:
            usun = async_track_state_change_event(hass, list(cele), zmiana)
            try:
                async with asyncio.timeout(3):
                    await gotowe.wait()
            except TimeoutError:
                pass
            finally:
                usun()
            odciete, niedostepne, brak, _ = sprawdz()

        if wynik is not None and cele and not (odciete or niedostepne or brak):
            wynik.async_set_states([hass.states.get(ident) or cel for ident, cel in cele.items()])
            return wynik

        zdania = (
            "I can't confirm that this was done.", " No power, because the plug is off: ",
            " I can't read the state of: ", " Not confirmed: ",
        ) if en else (
            "Nie mogę potwierdzić wykonania polecenia.", " Nie mają prądu, bo ich gniazdko jest wyłączone: ",
            " Nie mam dostępu do stanu urządzeń: ", " Bez potwierdzenia: ",
        )
        komunikat = zdania[0] + "".join(
            wstep + ", ".join(lista) + "." for wstep, lista in zip(zdania[1:], (odciete, niedostepne, brak)) if lista
        )
        blad = intent_obj.create_response()
        blad.async_set_error(intent.IntentResponseErrorCode.FAILED_TO_HANDLE, komunikat)
        return blad


async def async_setup(hass, zasilanie):
    for typ in (intent.INTENT_TURN_OFF, intent.INTENT_TURN_ON):
        ha = next(h for h in intent.async_get(hass) if h.intent_type == typ)
        handler = SprawdzStan(ha, zasilanie)
        intent.async_remove(hass, ha.intent_type)
        intent.async_register(hass, handler)
