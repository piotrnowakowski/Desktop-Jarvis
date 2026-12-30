"""Wilga (polski TTS, ONNX na CPU) jako usługa Wyoming dla Home Assistant."""
import asyncio
import logging
import os
import re
from functools import partial

import numpy as np
import wilga
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import Attribution, Describe, Info, TtsProgram, TtsVoice
from wyoming.server import AsyncEventHandler, AsyncServer
from wyoming.tts import (
    Synthesize, SynthesizeChunk, SynthesizeStart, SynthesizeStop, SynthesizeStopped,
)

RATE = 24000
VERSION = os.environ["WILGA_VERSION"]
VOICE = os.environ["WILGA_VOICE"]
RMS = 10 ** (float(os.environ["WILGA_LOUDNESS_DB"]) / 20)
PEAK = 0.97
WINDOW = 241  # 10 ms
FORMAT = {"rate": RATE, "width": 2, "channels": 1}
# Mała litera po kropce to skrót albo data („np. kot”, „24. grudnia”), a nie nowe zdanie.
SENTENCE_END = re.compile(r"[.!?…]+[\"”»)]*\s+(?=[^\sa-ząćęłńóśźż])|\n+(?=\S)")
SKROT = re.compile(r"\b(nr\.?|(?:godz|ul|ok|np|m\.in|tys|proc|r)\.)\s+$", re.IGNORECASE)
WYMOWA = {
    "citycatalyst": "Syti Katelist",
    "city catalyst": "Syti Katelist",
    "notion": "Nołszyn",
    "agentic": "Ejdżentik",
    "clima": "Klajma",
    "youtube'a": "Jutuba",
    "youtube’a": "Jutuba",
    "timeouty": "tajmauty",
    "sydney": "Sydni",
    "canberra": "Kanbera",
}
NAZWA = re.compile(r"\b(?:" + "|".join(map(re.escape, WYMOWA)) + r")\b", re.IGNORECASE)

tts = wilga.load("pl", revision=os.environ["WILGA_REVISION"])
VOICES = wilga.voices()["pl"]
SOURCE = Attribution(name="thelion.ai", url="https://huggingface.co/lion-ai/wilga")


def level(audio):
    """Wyrównuje głośność; limiter z wyprzedzeniem ścisza szczyty zamiast je obcinać."""
    rms = np.sqrt(np.mean(audio**2)) if audio.size else 0
    if rms < 1e-4:
        return audio
    audio = audio * (RMS / rms)
    gain = np.pad(np.minimum(1, PEAK / np.maximum(np.abs(audio), 1e-9)), WINDOW - 1, mode="edge")
    gain = np.lib.stride_tricks.sliding_window_view(gain, WINDOW).min(axis=1)
    return audio * np.convolve(gain, np.full(WINDOW, 1 / WINDOW), "valid")


def synthesize(text, voice):
    text = NAZWA.sub(lambda m: WYMOWA.get(m[0].lower(), m[0]), text)
    audio = np.asarray(tts.speak(text, voice=voice), dtype=np.float32).reshape(-1)
    return (np.clip(level(audio), -1, 1) * 32767).astype("<i2").tobytes()


def split(text):
    """Dzieli na pełne zdania i resztę, która czeka na dalszy tekst."""
    sentences, start = [], 0
    for end in SENTENCE_END.finditer(text):
        if skrot := SKROT.search(text, start, end.end()):
            po = text[end.end()]
            if po.isdigit() or po.islower() or skrot[1].lower() == "ul.":
                continue
        sentences.append(text[start:end.end()].strip())
        start = end.end()
    return sentences, text[start:]


INFO = Info(tts=[TtsProgram(
    name="wilga", description="Wilga", attribution=SOURCE, installed=True, version=VERSION,
    supports_synthesize_streaming=True,
    voices=[TtsVoice(name=v, description=v.capitalize(), attribution=SOURCE, installed=True,
                     version=VERSION, languages=["pl_PL"]) for v in VOICES],
)])


class Handler(AsyncEventHandler):
    text = None  # niewypowiedziana reszta; None poza odpowiedzią czytaną na bieżąco
    voice = VOICE

    async def handle_event(self, event: Event) -> bool:
        try:
            await self.reply(event)
        except ConnectionError:
            return False  # słuchacz przerwał odpowiedź
        except Exception as err:
            logging.exception("synteza nieudana")
            await self.write_event(Error(text=str(err)).event())
            return False
        return True

    async def reply(self, event):
        if Describe.is_type(event.type):
            await self.write_event(INFO.event())
        elif SynthesizeStart.is_type(event.type):
            self.text = ""
            self.choose(SynthesizeStart.from_event(event).voice)
            await self.write_event(AudioStart(**FORMAT).event())
        elif SynthesizeChunk.is_type(event.type) and self.text is not None:
            sentences, self.text = split(self.text + SynthesizeChunk.from_event(event).text)
            for sentence in sentences:
                await self.speak(sentence)
        elif SynthesizeStop.is_type(event.type) and self.text is not None:
            await self.speak(self.text)
            self.text = None
            await self.write_event(AudioStop().event())
            await self.write_event(SynthesizeStopped().event())
        # W trakcie strumienia HA przysyła też całość, dla usług, które strumienia nie znają.
        elif Synthesize.is_type(event.type) and self.text is None:
            request = Synthesize.from_event(event)
            self.choose(request.voice)
            await self.write_event(AudioStart(**FORMAT).event())
            await self.speak(request.text)
            await self.write_event(AudioStop().event())

    def choose(self, voice):
        self.voice = voice.name if voice and voice.name in VOICES else VOICE

    async def speak(self, text):
        try:
            pcm = await asyncio.to_thread(synthesize, text, self.voice) if text.strip() else b""
        except wilga.NothingToPronounce:
            if self.text is None:
                raise
            return
        for i in range(0, len(pcm), 4096):
            await self.write_event(AudioChunk(audio=pcm[i:i + 4096], **FORMAT).event())


async def main():
    synthesize("Rozgrzewka.", VOICE)
    await AsyncServer.from_uri("tcp://0.0.0.0:10210").run(partial(Handler))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
