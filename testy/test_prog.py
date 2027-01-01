"""PowerShell z katalogu repo:
docker build -t jarvis-wake-test voice/openwakeword
docker run --rm --network none -v "$($PWD.Path)/testy:/testy:ro" -e PYTHONPATH=/usr/src --entrypoint /usr/src/.venv/bin/python jarvis-wake-test /testy/test_prog.py
"""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import serwer
from wyoming.audio import AudioChunk
from wyoming.wake import Detect
from wyoming_openwakeword.state import State


async def test(katalog):
    serwer.SPOTKANIE = Path(katalog, "spotkanie")
    d = serwer.Detektor(0.47, 0.2, 0.45, 1, 2, State(), None, None)
    await d.handle_event(Detect(names=["hey_jarvis"]).event())
    model = d.detectors["hey_jarvis"]
    ramka = AudioChunk(rate=16000, width=2, channels=1, audio=bytes(2560)).event()
    with patch.object(serwer, "time") as czas:
        for i, prog in enumerate((0.45, 0.47, 0.45)):
            czas.monotonic.return_value = d.sprawdz_po
            if i == 1:
                serwer.SPOTKANIE.touch()
            elif i == 2:
                serwer.SPOTKANIE.unlink()
            assert await d.handle_event(ramka)
            assert d.threshold == prog and d.detectors["hey_jarvis"] is model
            assert d.audio_timestamp == (i + 1) * 80


with TemporaryDirectory() as katalog:
    asyncio.run(test(katalog))
print("OK zmiana progu w trwającym nasłuchu")
