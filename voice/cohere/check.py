"""Uruchamiane przy budowaniu obrazu: czy model działa i czy wcześniejszy start nie gubi końca wypowiedzi."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop

import server

assert server.przepisz(b"") == "" and server.przepisz(bytes(32000)) == ""
server.przepisz(bytes(9600))  # 0,3 s: za krótko na rozpoznanie języka, a wyjątek wyłącza usługę
assert server.czysty(" „Przyciemnij światła.” ") == "Przyciemnij światła."
assert server.czysty("Włącz „Thriller”") == "Włącz „Thriller”"
assert server.czysty("„Tak” czy „nie”") == "„Tak” czy „nie”"

# Pewny wynik wygrywa z językiem rozmowy, niepewny nie.
sluchacz = server.rozpoznawanie
for wynik, rozmowy, oczekiwany in ((dict(en=0.97, pl=0.03), "pl", "en"), (dict(pl=0.7, en=0.3), "en", "en"), (dict(pl=0.95, en=0.05), "en", "pl"),
                                   (dict(en=0.88, pl=0.12), "pl", "pl"), ({}, "en", "en")):
    server.rozpoznawanie = SimpleNamespace(run=lambda dzwiek, allowed: SimpleNamespace(
        candidates=[SimpleNamespace(code=k, p=p) for k, p in wynik.items()]))
    assert server.jezyk(None, rozmowy) == oczekiwany, wynik
server.rozpoznawanie = sluchacz

ramki = lambda poziom, ile: np.full(160 * ile, poziom, "<i2").tobytes()
MOWA, CICHA_MOWA, CISZA = 10000, 1000, 10
liczone, jezyki = [], []


class Vad:
    def process_10ms(self, ramka):
        return float(np.frombuffer(ramka, "<i2")[0] == MOWA)


def przepisz(pcm, rozmowy):
    liczone.append(len(pcm) // server.RAMKA)
    jezyki.append(rozmowy)
    return str(liczone[-1])


async def polecenie(*kawalki, naraz=False, jezyk=None):
    liczone.clear()
    handler = server.Handler(None, None)
    handler.write_event = AsyncMock()
    await handler.handle_event(Transcribe(language=jezyk).event())
    await handler.handle_event(AudioStart(16000, 2, 1).event())
    pcm = b"".join(ramki(*k) for k in kawalki)
    krok = len(pcm) if naraz else 1000  # nie dzieli się na pełne ramki
    for i in range(0, len(pcm), krok):
        assert await handler.handle_event(AudioChunk(16000, 2, 1, pcm[i:i + krok]).event())
        await asyncio.sleep(0.001)
    assert not await handler.handle_event(AudioStop().event())
    return int(Transcript.from_event(handler.write_event.await_args.args[0]).text), list(liczone)


async def main():
    server.MicroVad, server.przepisz = Vad, przepisz
    # Cisza po poleceniu: jeden przebieg, bez ogona ciszy.
    assert await polecenie((MOWA, 100), (CISZA, 150)) == (150, [150])
    # Za krótka cisza albo brak mowy: całość dopiero na koniec.
    assert await polecenie((MOWA, 100), (CISZA, 20)) == (120, [120])
    assert await polecenie((CISZA, 100)) == (100, [100])
    # Pauza w środku: pierwszy wynik przepada.
    assert await polecenie((MOWA, 100), (CISZA, 60), (MOWA, 50), (CISZA, 150)) == (260, [150, 260])
    # Mowa, której detektor nie zauważył, też unieważnia wynik.
    assert (await polecenie((MOWA, 100), (CISZA, 60), (CICHA_MOWA, 10), (CISZA, 20)))[0] == 190
    # Nagranie sprzed hasła przychodzi naraz: nie liczy każdej pauzy osobno.
    assert await polecenie(*[(MOWA, 100), (CISZA, 60)] * 5, naraz=True) == (790, [790])
    jezyki.clear()
    for podany in ("en", "pl", "de", None):
        await polecenie((MOWA, 100), (CISZA, 150), jezyk=podany)
    assert jezyki == ["en", "pl", "pl", "pl"]


asyncio.run(main())
print("ok")
