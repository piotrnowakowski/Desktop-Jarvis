"""Kiedy kończy się polecenie po haśle.

    docker run --rm --network none -v "${PWD}/homeassistant:/repo/homeassistant:ro" -v "${PWD}/testy:/repo/testy:ro" -e PYTHONPATH=/repo/homeassistant ghcr.io/home-assistant/home-assistant:2026.12.3 python /repo/testy/test_sluch.py
"""

import asyncio
from types import SimpleNamespace

from custom_components.jarvis import sluch
from homeassistant.components.assist_pipeline import default_pipeline


def koniec(*odcinki, po_hasle=True):
    """Po ilu sekundach detektor uzna polecenie za skończone; odcinki to (sekundy, prawdopodobieństwo mowy)."""
    detektor = default_pipeline.VoiceCommandSegmenter(silence_seconds=0.7)
    if po_hasle:
        detektor.process(0.01, None)
    t = 0
    for sekundy, p in (*odcinki, (20, 0.02)):
        for _ in range(round(sekundy * 100)):
            t += 1
            if not detektor.process(0.01, p):
                return t / 100
    return None


HASLO = (0.35, 0.9)
assert koniec(HASLO, (0.9, 0.02), (2, 0.99)) < 1.3  # błąd w HA: koniec, zanim człowiek zaczął mówić
asyncio.run(sluch.async_setup(None))
for przerwa in (0.3, 0.9, 1.5, 2.1, 2.6, 3.0):
    for ogon in (0.35, 0.5, 0.9):
        k = koniec((ogon, 0.9), (przerwa, 0.02), (2, 0.99))
        mowa = ogon + przerwa + 2
        if ogon + przerwa < 3.5:
            assert mowa + 0.6 < k < mowa + 0.9, (przerwa, ogon, k)
        else:
            assert 3.49 < k < 3.52, (przerwa, ogon, k)
assert 1.7 < koniec(HASLO, (0.4, 0.02), (0.5, 0.99)) < 2.1  # „stop” po krótkiej przerwie nie czeka dłużej
assert koniec(HASLO, (0.6, 0.02), (0.5, 0.99), (0.2, 0.1), (1, 0.99)) > 3.2  # krótka pauza w poleceniu
assert 3.49 < koniec(HASLO) < 3.52  # samo hasło
assert 3.49 < koniec(HASLO, (0.6, 0.02), (0.1, 0.5), (0.3, 0.02), (0.1, 0.5)) < 3.52  # trzaski
assert 2.5 < koniec((1.9, 0.99)) < 2.8  # polecenie bez przerwy po haśle
assert koniec((0.5, 0.02), (1, 0.99), po_hasle=False) < 2.4  # dalsza rozmowa bez hasła: jak w HA
assert 3.9 < koniec((0.4, 0.99), (0.92, 0.02), (2, 0.99), po_hasle=False) < 4.2
assert 1.6 < koniec((0.4, 0.99), po_hasle=False) < 1.8


async def opoznienie(poczatek, trzask=False):
    """microVAD zauważył „wymień” 570 ms po początku dźwięku."""
    async def ramki():
        for i in range(650):
            mowa = poczatek <= i < poczatek + 150
            glosno = mowa and (not trzask or i == poczatek)
            yield SimpleNamespace(audio=(b"\x00\x04" if glosno else b"\x18\x00") * 160)

    detektor = sluch.Sluch()
    i = 0
    async for _ in detektor.z_poziomem(ramki()):
        mowa = not trzask and poczatek + 57 <= i < poczatek + 150
        if not detektor.process(0.01, None if not i else 0.9 if mowa else 0.01):
            return (i + 1) / 100
        i += 1


assert 5.3 < asyncio.run(opoznienie(315)) < 5.5
assert 5.6 < asyncio.run(opoznienie(345)) < 5.8
assert 3.49 < asyncio.run(opoznienie(365)) < 3.52
assert 3.49 < asyncio.run(opoznienie(315, trzask=True)) < 3.52
print("OK")
