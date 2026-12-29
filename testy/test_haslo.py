"""W obrazie jarvis-openwakeword, PYTHONPATH=/usr/src. Bez sieci i prywatnego nagrania."""

import asyncio
from pathlib import Path
import tempfile
from unittest.mock import patch

import numpy as np
from wyoming.audio import AudioChunk, AudioStart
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
    d = serwer.Detektor(.47, .45, 1, 0., State(), None, None)
    trafienia = []

    async def zapisz(event):
        assert Detection.is_type(event.type)
        trafienia.append(event)

    d.write_event = zapisz
    await d.handle_event(Detect(names=["hey_jarvis"]).event())
    model = d.detectors["hey_jarvis"].oww_model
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
    model.model.process_streaming = lambda features: iter([0.00002, 0.00004, 0.9])
    assert list(model.process_streaming(None)) == [0.00002, 1.0, 1.0]
    serwer.PROFIL[-1] = 1e6
    assert list(model.process_streaming(None)) == [0.00002, 0.00004, 0.9]

    def ramka(p, pasuje=False):
        serwer.PROFIL[-1] = -1e6 if pasuje else 1e6
        model.model.process_streaming = lambda features: iter([p])
        return next(model.process_streaming(None))

    # Pojedyncze hasło zagłuszone przez odpowiedź. Profil pasuje dopiero po 400 ms.
    model.reset()
    assert ramka(0.00478) == 0.00478
    for _ in range(4):
        assert ramka(0.00001) == 0.00001
    assert ramka(0.00001, True) == 1.0
    assert ramka(0.00001, True) == 0.00001
    ramka(0.00478)
    for _ in range(5):
        ramka(0.00001)
    assert ramka(0.00001, True) == 0.00001
    ramka(0.00478)
    model.reset()
    assert ramka(0.00001, True) == 0.00001
    ramka(0.00478)
    model.aktywny = False
    assert ramka(0.02, True) == 0.02
    model.aktywny = True
    assert ramka(0.00001, True) == 0.00001


with tempfile.TemporaryDirectory() as katalog:
    asyncio.run(test(Path(katalog)))
print("OK")
