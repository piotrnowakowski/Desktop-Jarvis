"""Zostawia czas na polecenie po „Hey Jarvis”.

Detektor mowy w HA liczy końcówkę hasła jako początek polecenia, więc kto zrobił po haśle
dłuższą przerwę niż ok. 1 s, tego Jarvis nie słyszał. Najczęściej po przerwaniu odpowiedzi.
"""

import audioop

from homeassistant.components.assist_pipeline import default_pipeline
from homeassistant.components.assist_pipeline.vad import VoiceCommandSegmenter
from homeassistant.core import HomeAssistant

OGON = 1.1  # najdłuższa końcówka hasła w sekundach; na nagraniach 0,3–0,9
CZEKA = 3.5  # tyle sekund od hasła czeka na początek polecenia
OPOZNIENIE = 0.65  # na nagraniach microVAD wykrywał pierwszą sylabę nawet 0,6 s po jej początku


class Sluch(VoiceCommandSegmenter):
    """Gdy końcówka hasła ucichnie, zaczyna szukać polecenia od nowa."""

    _czas = 0.0
    _ogon = False
    _czeka = False
    _po_hasle = False
    _mowa = 0.0
    _koniec = CZEKA

    async def z_poziomem(self, ramki):
        """Daj VAD czas na rozpoznanie mowy, jeśli dźwięk zaczął się przed upływem limitu."""
        tlo = czas = 0.0
        async for ramka in ramki:
            if self._czeka and self._czas < CZEKA:
                poziom = audioop.rms(ramka.audio, 2)
                if self._czas < CZEKA - OPOZNIENIE:
                    tlo += (poziom - tlo) * 0.05
                elif poziom > max(64, 3 * tlo):
                    czas += len(ramka.audio) / 32000
                    if czas >= 0.03:
                        self._koniec = CZEKA + OPOZNIENIE
                else:
                    czas = 0.0
            yield ramka

    def process(self, chunk_seconds: float, speech_probability: float | None) -> bool:
        if speech_probability is None:  # tak HA przekazuje dźwięk z chwili wykrycia hasła
            self._po_hasle = True
            self._ogon = True
        w_trakcie = self.in_command
        trwa = super().process(chunk_seconds, speech_probability)
        # Po zapowiedzi „tak” i resztę zdania dzieliła pauza 0,92 s.
        if (not self._po_hasle and self.in_command and self._mowa < 0.6
                and (not w_trakcie or speech_probability > self.in_command_speech_threshold)):
            self._mowa = self._mowa + chunk_seconds if w_trakcie else self.speech_seconds
            self._silence_seconds_left = max(self.silence_seconds, 1.3) if self._mowa < 0.6 else self.silence_seconds
        self._czas += chunk_seconds
        cicho = speech_probability is not None and 0 <= speech_probability <= self.before_command_speech_threshold
        if self._ogon and self._czas > OGON:
            self._ogon = False  # tak długo mówi już człowiek
        elif self._ogon and cicho:
            self._ogon, self._czeka = False, True
            self.reset()
        elif self._czeka and self.in_command:
            self._czeka = False
        return trwa and not (self._czeka and cicho and self._czas >= self._koniec)


async def async_setup(hass: HomeAssistant) -> None:
    default_pipeline.VoiceCommandSegmenter = Sluch
