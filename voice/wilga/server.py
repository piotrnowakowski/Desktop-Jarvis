"""Głos Jarvisa jako usługa Wyoming dla Home Assistant: po polsku Wilga, po angielsku Phonon. Język wybiera się sam, z treści odpowiedzi."""
import asyncio
import logging
import os
import re
from functools import partial
from itertools import chain

import numpy as np
import ptts
import wilga
from jezyk import ocena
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
ENGLISH_VOICE = os.environ["PHONON_VOICE"]
RMS = 10 ** (float(os.environ["WILGA_LOUDNESS_DB"]) / 20)
PEAK = 0.97
WINDOW = 241  # 10 ms
FORMAT = {"rate": RATE, "width": 2, "channels": 1}
# Mała litera po kropce to skrót albo data („np. kot”, „24. grudnia”), a nie nowe zdanie.
SENTENCE_END = re.compile(r"[.!?…]+[\"”»)]*\s+(?=[^\sa-ząćęłńóśźż])|\n+(?=\S)")
SKROT = re.compile(r"\b(nr\.?|(?:godz|ul|ok|np|m\.in|tys|proc|r|mr|mrs|ms|dr)\.)\s+$", re.IGNORECASE)
PRZED_NAZWA = {"ul.", "mr.", "mrs.", "ms.", "dr."}  # po nich wielka litera to też nie nowe zdanie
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
    "zureq": "Żurek",
}
ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
        "eighteen nineteen").split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
NUMBER = re.compile(r"(?<![\d.,:/])\d{1,3}(?![\d:/]|[.,]\d|(?:st|nd|rd|th)\b)")
QUOTED = re.compile(r"„[^”]*(?:”|$)|“[^”]*(?:”|$)")
NAZWA = re.compile(r"\b(?:" + "|".join(map(re.escape, WYMOWA)) + r")\b", re.IGNORECASE)

tts = wilga.load("pl", revision=os.environ["WILGA_REVISION"])
VOICES = wilga.voices()["pl"]
SOURCE = Attribution(name="thelion.ai", url="https://huggingface.co/lion-ai/wilga")
english = ptts.TTS(f"hf://gradium/phonon-31m-en@{os.environ['PHONON_REVISION']}", lang="en", quant="q8", voice=ENGLISH_VOICE,
                   voice_catalog=f"hf://gradium/phonon-voices@{os.environ['PHONON_VOICES_REVISION']}")


def loudness(audio):
    return np.sqrt(np.mean(audio**2)) if audio.size else 0


def limit(audio):
    """Limiter z wyprzedzeniem ścisza szczyty zamiast je obcinać. Każda próbka widzi 10 ms przed sobą i za sobą."""
    gain = np.pad(np.minimum(1, PEAK / np.maximum(np.abs(audio), 1e-9)), WINDOW - 1, mode="edge")
    gain = np.lib.stride_tricks.sliding_window_view(gain, WINDOW).min(axis=1)
    return audio * np.convolve(gain, np.full(WINDOW, 1 / WINDOW), "valid")


def level(audio):
    """Wyrównuje głośność całego zdania."""
    rms = loudness(audio)
    return audio if rms < 1e-4 else limit(audio * (RMS / rms))


def pcm16(audio):
    return (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()


def synthesize(text, voice):
    text = NAZWA.sub(lambda m: WYMOWA.get(m[0].lower(), m[0]), text)
    return pcm16(level(np.asarray(tts.speak(text, voice=voice), dtype=np.float32).reshape(-1)))


def number(n):
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10 - 2] + (f"-{ONES[n % 10]}" if n % 10 else "")
    return f"{ONES[n // 100]} hundred" + (f" and {number(n % 100)}" if n % 100 else "")


def words(text):
    """Phonon dokłada do cyfr dźwięki: „around 1.” czytał jak „one bus”. Godziny, lata i „1st” czyta dobrze, więc zostają."""
    def spoken(m):
        read = " ".join(ONES[int(c)] for c in m[0]) if m[0][0] == "0" else number(int(m[0]))
        return " " * m.string[:m.start()][-1:].isalpha() + read + " " * m.string[m.end():][:1].isalpha()  # „M600”, „4K”

    text = re.sub(r"(?<=\d)\s?%", " percent", ptts.normalize(text, lang="en"))
    return NUMBER.sub(spoken, re.sub(r"\b(?:zł|PLN)\b", "zloty", text))


def synthesize_english(text):
    """Oddaje dźwięk w trakcie liczenia: pierwszy kawałek po ok. 50 ms zamiast po całym zdaniu."""
    text = words(re.sub(r"\bzureq\b", "Zhurek", text, flags=re.IGNORECASE))
    edge = np.zeros(WINDOW - 1, dtype=np.float32)
    buffer = edge
    with english.stream(text) as chunks:
        for chunk in chain(chunks, [edge]):
            buffer = np.concatenate([buffer, chunk * ENGLISH_GAIN])
            if len(buffer) > 2 * len(edge):
                yield pcm16(limit(buffer)[len(edge):-len(edge)])
                buffer = buffer[-2 * len(edge):]


# Głośność każdego głosu jest trochę inna, więc zdanie próbne mówi, o ile go podgłośnić.
ENGLISH_GAIN = RMS / loudness(english.synth("The living room is at twenty-one degrees, and the kitchen light is off."))


def split(text):
    """Dzieli na pełne zdania i resztę, która czeka na dalszy tekst."""
    sentences, start = [], 0
    for end in SENTENCE_END.finditer(text):
        if skrot := SKROT.search(text, start, end.end()):
            po = text[end.end()]
            if po.isdigit() or po.islower() or skrot[1].lower() in PRZED_NAZWA:
                continue
        sentences.append(text[start:end.end()].strip())
        start = end.end()
    return sentences, text[start:]


INFO = Info(tts=[TtsProgram(
    name="wilga", description="Wilga", attribution=SOURCE, installed=True, version=VERSION,
    supports_synthesize_streaming=True,
    voices=[TtsVoice(name=v, description=v.capitalize(), attribution=SOURCE, installed=True,
                     version=VERSION, languages=["pl_PL", "en_US"]) for v in VOICES],
)])


class Handler(AsyncEventHandler):
    text = None  # niewypowiedziana reszta; None poza odpowiedzią czytaną na bieżąco
    voice = VOICE
    said = ""  # od początku odpowiedzi: jedno zdanie z angielskimi nazwami nie zmienia głosu w połowie
    language = "pl"  # poprzedniej odpowiedzi, bo „Netflix.” czy „OK.” samo go nie zdradza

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
            self.language = "pl"  # tak pytają tylko testy, a HA zawsze strumieniem: rozmowa ich nie obchodzi i odwrotnie
            await self.speak(request.text)
            await self.write_event(AudioStop().event())

    def choose(self, voice):
        self.voice = voice.name if voice and voice.name in VOICES else VOICE

    async def speak(self, text):
        if not re.search(r"\w", text):
            return
        self.said += text + " "
        score = ocena(QUOTED.sub(" ", self.said)) or ocena(self.said)  # an English title doesn't make the reply English
        if abs(score) > 1:
            self.language = "pl" if score > 0 else "en"
            if self.text is not None:
                Handler.language = self.language
        if self.language == "en":
            sound = synthesize_english(text)
            while pcm := await asyncio.to_thread(next, sound, b""):
                await self.send(pcm)
            return
        try:
            await self.send(await asyncio.to_thread(synthesize, text, self.voice))
        except wilga.NothingToPronounce:
            if self.text is None:
                raise

    async def send(self, pcm):
        for i in range(0, len(pcm), 4096):
            await self.write_event(AudioChunk(audio=pcm[i:i + 4096], **FORMAT).event())


async def main():
    synthesize("Rozgrzewka.", VOICE)
    await AsyncServer.from_uri("tcp://0.0.0.0:10210").run(partial(Handler))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
