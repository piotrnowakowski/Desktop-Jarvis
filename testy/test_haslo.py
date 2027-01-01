"""W obrazie jarvis-openwakeword, PYTHONPATH=/usr/src. Bez sieci i prywatnego nagrania.

Co sieć haslo.npz rozumie z prawdziwego dźwięku, mierzy testy/przerywanie.py. Tu wynik sieci jest podstawiony, a sprawdzana jest decyzja.
"""

import asyncio
from pathlib import Path
import tempfile
from unittest.mock import patch

import numpy as np
from wyoming.audio import AudioChunk, AudioStart
from wyoming.server import AsyncEventHandler
from wyoming.wake import Detect, Detection
from wyoming_openwakeword.state import State

import serwer


async def test(katalog):
    serwer.SPOTKANIE = katalog / "spotkanie"
    plik = katalog / "profil.npy"
    assert serwer.wczytaj_profil(plik) is None
    np.save(plik, np.zeros(3))
    with patch.object(serwer.logging, "exception") as blad:
        assert serwer.wczytaj_profil(plik) is None
        blad.assert_called_once()
    # Profil testowy akceptuje każde sprawdzane okno.
    np.save(plik, np.array([1.] * 1536 + [-1e6], dtype=np.float32))
    serwer.PROFIL = serwer.wczytaj_profil(plik)
    d = serwer.Detektor(.47, .2, .45, 1, 0., State(), None, None)
    trafienia = []

    async def zapisz(event):
        assert Detection.is_type(event.type)
        trafienia.append(event)

    d.write_event = zapisz
    await d.handle_event(Detect(names=["hey_jarvis"]).event())
    model = d.detectors["hey_jarvis"].oww_model
    prawdziwa = serwer.co_padlo
    assert abs(prawdziwa(np.zeros(1536, dtype=np.float32)).sum() - 1) < 1e-5
    padlo = {"co": serwer.HEJ}  # co „słyszy” drugi test
    serwer.co_padlo = lambda okno: np.eye(4)[padlo["co"]]
    model.model.process_streaming = lambda features: iter([0.02])
    for spotkanie in (False, True, False):
        if spotkanie:
            serwer.SPOTKANIE.touch()
        else:
            serwer.SPOTKANIE.unlink(missing_ok=True)
        d.sprawdz_po = 0
        trafienia.clear()
        await d.handle_event(AudioStart(16000, 2, 1).event())
        await d.handle_event(AudioChunk(16000, 2, 1, bytes(2560)).event())
        assert bool(trafienia) == (not spotkanie)
        assert d.threshold == (.47 if spotkanie else .45)
    model.model.process_streaming = lambda features: iter([0.00002, 0.9])
    model.reset()
    for serwer.PROFIL[-1], model.aktywny in (-1e6, True), (1e6, True), (-1e6, False):
        model.reset()
        assert list(model.process_streaming(None)) == [0, 1]

    # Model jest pewny, ale padło co innego. „Stop” i „Start” zgłasza z oznaczeniem, żeby HA sprawdził transkrypcję, a na spotkaniu wcale.
    for model.aktywny in (True, False):
        for padlo["co"] in (0, serwer.STOP, serwer.START):
            model.reset()
            assert list(model.process_streaming(None)) == [0, model.rozkaz] and model.rozkaz == (model.aktywny and padlo["co"] != 0), padlo
    padlo["co"] = serwer.HEJ
    # Drugi test bywa spóźniony za modelem o kilka ramek, ale nie dłużej.
    for spoznienie, budzi in (serwer.CZEKA, True), (serwer.CZEKA + 1, False):
        model.reset()
        serwer.PROFIL[-1] = 1e6
        padlo["co"] = 0
        model.model.process_streaming = lambda features: iter([0.9] + [0.0] * (spoznienie - 1))
        assert not any(model.process_streaming(None))
        padlo["co"] = serwer.HEJ
        model.model.process_streaming = lambda features: iter([0.0])
        assert list(model.process_streaming(None)) == [budzi]
    model.model.process_streaming = lambda features: iter([0.00002, 0.9])
    list(model.process_streaming(None))

    # Log mówi, co obudziło Jarvisa.
    with patch.object(AsyncEventHandler, "write_event"), patch.object(serwer.logging, "info") as log:
        await serwer.Detektor.write_event(d, Detection(name="hey_jarvis").event())
        assert log.call_args.args[1] == 0.9 and log.call_args.args[6:] == (1, 0, 0), log.call_args.args
        for model.rozkaz, ms in (False, 500), (True, 501):  # po tej jedynce HA poznaje „Stop” i „Start”
            zdarzenie = Detection(name="hey_jarvis", timestamp=500).event()
            await serwer.Detektor.write_event(d, zdarzenie)
            assert zdarzenie.data["timestamp"] == ms

    # Regresja 30.12: „Hey Jarvis” zagłuszone odpowiedzią Jarvisa ma ją przerwać, ale w ciszy taki słaby ślad nie budzi.
    model.aktywny = True

    async def slychac(wyniki, profil):
        serwer.PROFIL[-1] = 0
        serwer.PROFIL[:-1] = 0
        model.model.embeddings = np.zeros((16, 96), dtype=np.float32)
        serwer.PROFIL[-1] = -profil
        d.sprawdz_po = 0
        trafienia.clear()
        model.model.process_streaming = lambda features: iter(wyniki)
        await d.handle_event(AudioStart(16000, 2, 1).event())
        await d.handle_event(AudioChunk(16000, 2, 1, bytes(2560)).event())
        return bool(trafienia)

    # Regresja 30.12: sam profil budził przy filmach i rozmowach, choć model nic nie słyszał.
    for wynik, budzi in (.00016, False), (.02, True):
        model.reset()
        assert await slychac([wynik], 3) == budzi

    mowi = serwer.SPOTKANIE.with_name(serwer.MOWI)
    zagluszone = ([.3], -9), ([.005, .0001, .0001, .0001, .0001, .0001], -2)
    for haslo in zagluszone:
        assert not await slychac(*haslo), "słaby ślad budzi w ciszy"
    mowi.touch()
    for haslo in zagluszone:
        assert await slychac(*haslo), "nie da się przerwać Jarvisowi"
    for tlo in (([.1], -9), ([.0001], -2), ([.005], -4)):
        model.reset()
        assert not await slychac(*tlo), "przerywa mu sama rozmowa w tle"

    # „Stop, Jarvis” i „Start, Jarvis” zgłasza zawsze. Sieć myli je ze sobą (31.12 w pokoju
    # „Stop” wyglądało na „Start” i nie uciszało), więc liczy się każde z nich, a które padło, mówi transkrypcja. Jedna ramka to za mało.
    for padlo["co"], mowil in (serwer.STOP, True), (serwer.STOP, False), (serwer.START, True), (serwer.START, False):
        mowi.touch() if mowil else mowi.unlink()
        await slychac([], -9)  # detektor czyta znacznik
        model.reset()
        model.model.process_streaming = lambda features: iter([.0001, .0001])
        assert list(model.process_streaming(None)) == [0, 1] and model.rozkaz, (padlo, mowil)
    padlo["co"] = serwer.HEJ
    mowi.touch()
    serwer.SPOTKANIE.touch()
    for haslo in zagluszone:
        model.reset()
        assert not await slychac(*haslo), "na spotkaniu decyduje próg spotkania"
    serwer.SPOTKANIE.unlink()
    mowi.unlink()
    assert not await slychac(*zagluszone[0])
    assert d.threshold == .45


with tempfile.TemporaryDirectory() as katalog:
    asyncio.run(test(Path(katalog)))
print("OK")
