"""Cohere Transcribe 2.0 (transcribe.cpp) jako usługa Wyoming dla Home Assistant, po polsku i po angielsku.

Liczy na karcie graficznej przez Vulkan, a bez niej na procesorze. HA kończy polecenie dopiero po 1,5 s ciszy,
więc transkrypcja rusza już po pół sekundzie i zwykle jest gotowa, zanim HA o nią poprosi.
"""
import asyncio
import logging
import os
import re

import numpy as np
import transcribe_cpp
from pymicro_vad import MicroVad
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import AsrModel, AsrProgram, Attribution, Describe, Info
from wyoming.server import AsyncEventHandler, AsyncServer

RAMKA = 320  # 10 ms: 16 kHz, mono, PCM16
CISZA = 50  # ramek ciszy do wcześniejszego startu; przy 20 model przekręcał ostatnie słowa
GLOSNO = 3  # tyle głośnych ramek po starcie unieważnia wynik, bo microVAD zauważa mowę z opóźnieniem
CUDZYSLOW = re.compile(r'[„“"]([^„“”"]*)[”“"]')

model = transcribe_cpp.Model("model.gguf")
sesja = model.session(n_threads=6)
# Bez podanego języka „Nie” bywa „Yeah”, a „Wyślij” „We should”, więc najpierw osobny model słucha, w jakim języku ktoś mówi.
JEZYKI = ["pl", "en"]
PEWNY = 0.9  # poniżej decyduje język rozmowy, który podaje HA: pomyłki modelu mają prawie zawsze niższą pewność
rozpoznawanie = transcribe_cpp.Model("jezyk.gguf").langid_session(n_threads=6)
KOLEJKA = asyncio.Lock()  # sesja liczy jedno nagranie naraz

ZRODLO = Attribution(name="Cohere Labs", url="https://huggingface.co/CohereLabs/cohere-transcribe-2.0")
WSPOLNE = {"attribution": ZRODLO, "installed": True, "version": os.environ["COHERE_VERSION"]}
INFO = Info(asr=[AsrProgram(name="cohere", description="Cohere Transcribe", **WSPOLNE, models=[
    AsrModel(name="cohere-transcribe-2.0", description="Cohere Transcribe 2.0", languages=JEZYKI, **WSPOLNE)])])


def czysty(tekst):
    """Model czasem bierze całą wypowiedź w cudzysłów."""
    tekst = tekst.strip()
    return m[1].strip() if (m := CUDZYSLOW.fullmatch(tekst)) else tekst


def jezyk(dzwiek, rozmowy):
    kandydaci = {k.code: k.p for k in rozpoznawanie.run(dzwiek, allowed=JEZYKI).candidates}
    wynik = next((k for k, p in kandydaci.items() if p >= PEWNY), rozmowy)
    logging.info("Język: %s %s", wynik, {k: round(p, 2) for k, p in kandydaci.items()})
    return wynik


def przepisz(pcm, rozmowy=JEZYKI[0]):
    if len(pcm) < 10 * RAMKA:
        return ""
    dzwiek = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
    try:
        wynik = sesja.run(dzwiek, language=jezyk(dzwiek, rozmowy) if len(dzwiek) >= 8000 else rozmowy)  # język słychać od pół sekundy
    except transcribe_cpp.errors.OutputTruncated as err:
        wynik = err.partial_result
    return czysty(wynik.text or "") if wynik else ""


class Handler(AsyncEventHandler):
    rozmowy = JEZYKI[0]

    def __init__(self, *args):
        super().__init__(*args)
        self.zacznij()

    def zacznij(self):
        self.pcm, self.zbadane, self.vad = bytearray(), 0, MicroVad()
        self.slyszal, self.wczesny = False, None
        self.cisza = self.glosno = self.tlo = 0

    async def handle_event(self, event: Event) -> bool:
        if Describe.is_type(event.type):
            await self.write_event(INFO.event())
        elif Transcribe.is_type(event.type):
            podany = Transcribe.from_event(event).language
            self.rozmowy = podany if podany in JEZYKI else JEZYKI[0]
        elif AudioStart.is_type(event.type):
            self.zacznij()
        elif AudioChunk.is_type(event.type):
            self.pcm += AudioChunk.from_event(event).audio
            self.sluchaj()
        elif AudioStop.is_type(event.type):
            try:
                tekst = await (self.wczesny or self.calosc())
            except Exception as err:
                logging.exception("transkrypcja nieudana, uruchamiam usługę od nowa")
                await self.write_event(Error(text=str(err)).event())
                os._exit(1)  # po awarii karty model trzeba wczytać jeszcze raz; Docker wznowi usługę
            await self.write_event(Transcript(text=tekst).event())
            return False
        return True

    def sluchaj(self):
        while len(self.pcm) - self.zbadane >= RAMKA:
            ramka = bytes(self.pcm[self.zbadane:self.zbadane + RAMKA])
            self.zbadane += RAMKA
            poziom = np.sqrt(np.mean(np.frombuffer(ramka, "<i2").astype(np.float32) ** 2))
            if self.vad.process_10ms(ramka) > 0.5 or self.glosno == GLOSNO:
                self.slyszal, self.wczesny = True, None
                self.cisza = self.glosno = self.tlo = 0
            elif self.slyszal and self.cisza < CISZA:
                self.cisza += 1
                self.tlo += poziom / CISZA
                if self.cisza == CISZA:
                    self.wczesny = asyncio.create_task(self.wczesniej(self.zbadane))
            elif self.slyszal:
                self.glosno = self.glosno + 1 if poziom > max(64, 3 * self.tlo) else 0

    async def wczesniej(self, ile):
        async with KOLEJKA:
            if self.wczesny is asyncio.current_task():  # człowiek nie zaczął znów mówić
                return await asyncio.to_thread(przepisz, bytes(self.pcm[:ile]), self.rozmowy)

    async def calosc(self):
        async with KOLEJKA:
            return await asyncio.to_thread(przepisz, bytes(self.pcm), self.rozmowy)


async def main():
    logging.info("Liczy: %s", model.backend)
    for sekundy in (2, 4, 8):  # karta kompiluje program przy pierwszym użyciu
        przepisz(np.random.default_rng(0).normal(0, 300, sekundy * 16000).astype("<i2").tobytes())
    await AsyncServer.from_uri("tcp://0.0.0.0:10310").run(Handler)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
