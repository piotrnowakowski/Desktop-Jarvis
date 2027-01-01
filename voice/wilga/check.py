"""Uruchamiane przy budowaniu obrazu: sprawdza dźwięk i ustawienia z llm_config.yaml."""
import asyncio
import re
import time
from unittest.mock import AsyncMock, patch

import numpy as np
from wyoming.audio import AudioChunk, AudioStop
from wyoming.tts import Synthesize, SynthesizeChunk, SynthesizeStart, SynthesizeStop, SynthesizeStopped, SynthesizeVoice
from server import ENGLISH_GAIN, Handler, PEAK, RMS, VOICE, english, level, limit, split, synthesize, synthesize_english, tts, words

pcm = np.frombuffer(synthesize("Gotowe, światło w salonie jest zgaszone.", VOICE), "<i2") / 32767
rms = np.sqrt(np.mean(pcm**2))
assert 1.5 < len(pcm) / 24000 < 6, len(pcm)
assert np.abs(pcm).max() <= PEAK + 1e-3
assert 0.75 * RMS < rms <= 1.05 * RMS, rms
assert level(np.zeros(100)).max() == 0 and level(np.zeros(0)).size == 0
assert split("Tak. Np. kot ma 3.5 roku, od 24. grudnia. Nie") == (["Tak.", "Np. kot ma 3.5 roku, od 24. grudnia."], "Nie")
for text, spoken in (
    ("A low around 1, a high of 20.", "A low around one, a high of twenty."), ("The M600 and A2 cost 268 zł.", "The M six hundred and A two cost two hundred and sixty-eight zloty."),
    ("It's 0.5 at 8:45 on January 1st, 2027.", "It's zero point five at 8:45 on January 1st, 2027."), ("Code 007, 21%.", "Code zero zero seven, twenty-one percent."),
    ("A 4K screen at 7pm.", "A four K screen at seven pm."),
):
    assert words(text) == spoken, words(text)
assert split("Dobrze. ") == ([], "Dobrze. ")  # czeka: ciąg dalszy może być małą literą
assert split("Ask Dr. Smith. Then call Mr. Brown at 5 p.m. today. Ok") == (["Ask Dr. Smith.", "Then call Mr. Brown at 5 p.m. today."], "Ok")


async def strumien(tekst):
    handler = Handler(None, None)
    handler.write_event = AsyncMock()
    fragmenty = [SynthesizeChunk(text=litera) for litera in tekst]
    for zdarzenie in [SynthesizeStart(), *fragmenty, Synthesize(text=tekst), SynthesizeStop()]:
        assert await handler.handle_event(zdarzenie.event()), tekst
    wynik = [call.args[0] for call in handler.write_event.await_args_list]
    assert AudioStop.is_type(wynik[-2].type) and SynthesizeStopped.is_type(wynik[-1].type)
    return b"".join(e.payload for e in wynik if AudioChunk.is_type(e.type))


with patch.object(tts, "speak", wraps=tts.speak) as speak:
    synthesize("Notion, CityCatalyst, Agentic i timeouty.", VOICE)
    speak.assert_called_once_with("Nołszyn, Syti Katelist, Ejdżentik i tajmauty.", voice=VOICE)
    speak.reset_mock()
    assert asyncio.run(strumien("Otwórz YouTube’a. YouTube'a, NOTION i Notionowy. Sydney, Canberra, Clima i City Catalyst."))
    assert [c.args[0] for c in speak.call_args_list] == [
        "Otwórz Jutuba.", "Jutuba, Nołszyn i Notionowy.", "Sydni, Kanbera, Klajma i Syti Katelist.",
    ]


for tekst, zdania in (
    ("… Dziś jest czwartek.", ["Dziś jest czwartek."]),
    ("Poczekaj chwilę. ... Wynik to dwadzieścia pięć. Dalej idziemy do parku.",
     ["Poczekaj chwilę.", "Wynik to dwadzieścia pięć.", "Dalej idziemy do parku."]),
    ("Pierwsze zdanie.\n---\nDrugie zdanie.", ["Pierwsze zdanie.", "Drugie zdanie."]),
    ("Spotkanie o godz. 17.30.", ["Spotkanie o godz. 17.30."]),
):
    calosc = np.frombuffer(synthesize(tekst, VOICE), "<i2")
    glos = np.frombuffer(asyncio.run(strumien(tekst)), "<i2")
    assert abs(len(glos) - len(calosc)) < len(calosc) * 0.1, tekst
    # Separator zmienia długość pauz w całości. Sprawdzamy słowa i przebieg PCM bez separatora.
    assert re.findall(r"\w+", tts.frontend.normalize(tekst)) == re.findall(
        r"\w+", " ".join(tts.frontend.normalize(z) for z in zdania)
    )
    wzor = calosc if len(zdania) == 1 else np.frombuffer(
        b"".join(synthesize(z, VOICE) for z in zdania), "<i2"
    )
    zgodnosc = np.corrcoef(glos, wzor)[0, 1]
    assert zgodnosc > 0.95, (tekst, zgodnosc)
    print(tekst, len(calosc), len(glos), zgodnosc)
assert split("Adres to ul. Długa. Dalej") == (["Adres to ul. Długa."], "Dalej")
for skrot in ("godz.", "nr", "nr.", "ul.", "ok.", "np.", "m.in.", "tys.", "proc.", "r."):
    for po in (" 17.30", " jutro", "\n17.30", "\njutro"):
        zdanie = f"Tekst {skrot}{po}."
        assert split(zdanie + " Dalej") == ([zdanie], "Dalej"), zdanie
print("ok", 20 * np.log10(rms))

# Angielskie zdanie czyta Phonon, w kawałkach: suma jest taka sama jak przy liczeniu naraz, a pierwszy przychodzi od razu.
zdanie = "Done. The kitchen light is off, and your timer for twenty-five minutes is running."
start = time.perf_counter()
kawalki = synthesize_english(zdanie)
assert next(kawalki)
czas = time.perf_counter() - start
kawalki.close()
surowe = list(english.stream(zdanie))
naraz = limit(np.concatenate(surowe) * ENGLISH_GAIN)
with patch("server.english") as model:
    model.stream.return_value.__enter__.return_value = surowe
    strumieniem = np.frombuffer(b"".join(synthesize_english(zdanie)), "<i2") / 32767
assert len(strumieniem) == len(naraz), (len(strumieniem), len(naraz))
assert np.abs(strumieniem - naraz).max() < 1e-3, np.abs(strumieniem - naraz).max()
assert czas < 0.6, czas
rms = np.sqrt(np.mean(strumieniem**2))
assert 0.7 * RMS < rms < 1.4 * RMS and np.abs(strumieniem).max() <= PEAK + 1e-3, rms

with patch.object(tts, "speak", wraps=tts.speak) as speak, patch("server.synthesize_english", wraps=synthesize_english) as speak_en:
    # Każda odpowiedź dostaje swój głos. „Netflix.” zostaje przy języku poprzedniej, a angielski tytuł nie zmienia głosu w połowie.
    for odpowiedz in ("Włączam ci serial, który wczoraj zacząłeś. The Office.", "Netflix.", "Sure, the light is off. Kasia called.", "Netflix.", "Dobranoc."):
        asyncio.run(strumien(odpowiedz))
    assert [c.args[0] for c in speak.call_args_list] == ["Włączam ci serial, który wczoraj zacząłeś.", "The Office.", "Netflix.", "Dobranoc."], speak.call_args_list
    assert [c.args[0] for c in speak_en.call_args_list] == ["Sure, the light is off.", "Kasia called.", "Netflix."], speak_en.call_args_list
    speak.reset_mock(), speak_en.reset_mock()
    # Tytuł w cudzysłowie nie wybiera głosu, a z samej buźki nie ma czego czytać.
    for odpowiedz in ("Wątek „Add search to the home page” ma nową odpowiedź.", "Gram „What Was I Made For”.",
                      "Added „woda mineralna, masło, chleb i ser żółty”.", "Paused. 🎉 ... Done.", "Zanotowane."):
        asyncio.run(strumien(odpowiedz))
    assert len(speak.call_args_list) == 3 and [c.args[0] for c in speak_en.call_args_list] == [
        "Added „woda mineralna, masło, chleb i ser żółty”.", "Paused.", "Done."], (speak.call_args_list, speak_en.call_args_list)
    # Pojedyncza prośba z testów dostaje swój głos, choć ostatnia rozmowa była po angielsku, i niczego w niej nie zmienia.
    asyncio.run(strumien("The light is off."))
    speak.reset_mock()
    handler = Handler(None, None)
    handler.write_event = AsyncMock()
    asyncio.run(handler.handle_event(Synthesize(text="Hey Jarvis!", voice=SynthesizeVoice(name="marta")).event()))
    speak.assert_called_once_with("Hey Jarvis!", voice="marta")
    assert Handler.language == "en"
print("OK")
