"""Zostawia czas na polecenie po „Hey Jarvis”.

Detektor mowy w HA liczy końcówkę hasła jako początek polecenia, więc kto zrobił po haśle
dłuższą przerwę niż ok. 1 s, tego Jarvis nie słyszał. Najczęściej po przerwaniu odpowiedzi.
Cicha rozmowa albo telewizor w tle nie przedłuża polecenia.
"""

import audioop

from homeassistant.components.assist_pipeline.vad import VoiceCommandSegmenter

OGON = 1.1  # najdłuższa końcówka hasła w sekundach; na nagraniach 0,3–0,9
CZEKA = 5.0  # tyle sekund od hasła czeka na początek polecenia
OBOK = 0.25  # głos o 12 dB cichszy od polecenia to telewizor albo rozmowa obok; bez tego Jarvis słuchał ich do 60 s
OPOZNIENIE = 0.65  # na nagraniach microVAD wykrywał pierwszą sylabę nawet 0,6 s po jej początku


class Sluch(VoiceCommandSegmenter):
    """Gdy końcówka hasła ucichnie, zaczyna szukać polecenia od nowa."""

    _czas = 0.0
    po_hasle = False
    _czeka = False
    _koniec = CZEKA
    _poziom = _glos = 0.0  # głośność teraz (średnia z ok. 0,3 s) i najgłośniejsza w tym poleceniu

    def __post_init__(self):
        self.silence_seconds = max(1.5, self.silence_seconds)
        super().__post_init__()

    def po_wybudzeniu(self, zapas):
        self.po_hasle = True
        self._czas = -zapas  # ramki sprzed wykrycia nie skracają czasu na polecenie

    async def z_poziomem(self, ramki):
        """Daj VAD czas na rozpoznanie mowy, jeśli dźwięk zaczął się przed upływem limitu."""
        tlo = czas = 0.0
        wydluzono = False
        async for ramka in ramki:
            glosnosc = audioop.rms(ramka.audio, 2)
            self._poziom += (glosnosc - self._poziom) * 0.03
            if self.in_command and self._silence_seconds_left == self.silence_seconds:
                tlo = czas = 0.0
                wydluzono = False
            elif (self._czeka or self.in_command) and not wydluzono:
                zostalo = CZEKA - self._czas if self._czeka else self._silence_seconds_left
                if zostalo > OPOZNIENIE:
                    tlo += (glosnosc - tlo) * 0.05
                elif glosnosc > max(64, 3 * tlo):
                    czas += len(ramka.audio) / 32000
                    if czas >= 0.03:
                        wydluzono = True
                        if self._czeka:
                            self._koniec += OPOZNIENIE
                        else:
                            self._silence_seconds_left += OPOZNIENIE
                else:
                    czas = 0.0
            yield ramka

    def process(self, chunk_seconds: float, speech_probability: float | None) -> bool:
        w_trakcie = self.in_command
        if not w_trakcie:
            self._glos = 0.0
        elif speech_probability and not self.po_hasle:  # hasło bywa dużo głośniejsze od polecenia
            if speech_probability > self.in_command_speech_threshold:
                self._glos = max(self._glos, self._poziom)
            if self._poziom < self._glos * OBOK:
                speech_probability = min(speech_probability, 0.0)
        trwa = super().process(chunk_seconds, speech_probability)
        if self.in_command and not w_trakcie:
            self._timeout_seconds_left = 60.0
        # HA sumuje krótkie pauzy, dopóki nie usłyszy pełnej sekundy nieprzerwanej mowy.
        if self.in_command and speech_probability is not None and speech_probability > self.in_command_speech_threshold:
            self._silence_seconds_left = self.silence_seconds
        self._czas += chunk_seconds
        cicho = speech_probability is not None and 0 <= speech_probability <= self.before_command_speech_threshold
        if self.po_hasle and self._czas > OGON:
            self.po_hasle = False  # tak długo mówi już człowiek
        elif self.po_hasle and cicho:
            self.po_hasle, self._czeka = False, True
            self.reset()
        elif self._czeka and self.in_command:
            self._czeka = False
        return trwa and not (self._czeka and cicho and self._czas >= self._koniec)
