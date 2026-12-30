"""Uruchamiane przy budowaniu obrazu: sprawdza dźwięk i ustawienia z llm_config.yaml."""
import asyncio
import re
from unittest.mock import AsyncMock, patch

import numpy as np
from wyoming.audio import AudioChunk, AudioStop
from wyoming.tts import Synthesize, SynthesizeChunk, SynthesizeStart, SynthesizeStop, SynthesizeStopped
from server import Handler, PEAK, RMS, VOICE, level, split, synthesize, tts

pcm = np.frombuffer(synthesize("Gotowe, światło w salonie jest zgaszone.", VOICE), "<i2") / 32767
rms = np.sqrt(np.mean(pcm**2))
assert 1.5 < len(pcm) / 24000 < 6, len(pcm)
assert np.abs(pcm).max() <= PEAK + 1e-3
assert 0.75 * RMS < rms <= 1.05 * RMS, rms
assert level(np.zeros(100)).max() == 0 and level(np.zeros(0)).size == 0
assert split("Tak. Np. kot ma 3.5 roku, od 24. grudnia. Nie") == (["Tak.", "Np. kot ma 3.5 roku, od 24. grudnia."], "Nie")
assert split("Dobrze. ") == ([], "Dobrze. ")  # czeka: ciąg dalszy może być małą literą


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
