"""Kiedy kończy się polecenie po haśle.

    docker run --rm --network none -v "${PWD}/homeassistant:/repo/homeassistant:ro" -v "${PWD}/testy:/repo/testy:ro" -e PYTHONPATH=/repo/homeassistant ghcr.io/home-assistant/home-assistant:2026.12.3 python /repo/testy/test_sluch.py
"""

import asyncio
from types import SimpleNamespace

from custom_components.jarvis import sluch
from homeassistant.components.assist_pipeline import default_pipeline


def koniec(*odcinki, po_hasle=True, typ=sluch.Sluch):
    """Po ilu sekundach detektor uzna polecenie za skończone; odcinki to (sekundy, prawdopodobieństwo mowy)."""
    detektor = typ(silence_seconds=0.7)
    if po_hasle:
        detektor.po_hasle = True
    t = 0
    for sekundy, p in (*odcinki, (20, 0.02)):
        for _ in range(round(sekundy * 100)):
            t += 1
            if not detektor.process(0.01, p):
                return t / 100
    return None


HASLO = (0.35, 0.9)
assert koniec(HASLO, (0.9, 0.02), (2, 0.99), typ=default_pipeline.VoiceCommandSegmenter) < 1.3  # błąd w HA: koniec, zanim człowiek zaczął mówić
for przerwa in (0.3, 0.9, 1.5, 2.1, 2.6, 3.0, 3.8, 4.3, 4.7, 5.2):
    for ogon in (0.35, 0.5, 0.9):
        k = koniec((ogon, 0.9), (przerwa, 0.02), (2, 0.99))
        mowa = ogon + przerwa + 2
        if ogon + przerwa < 5:
            assert mowa + 1.49 < k < mowa + 1.52, (przerwa, ogon, k)
        else:
            assert 4.99 < k < 5.02, (przerwa, ogon, k)
assert 2.7 < koniec(HASLO, (0.4, 0.02), (0.5, 0.99)) < 2.8
assert koniec(HASLO, (0.6, 0.02), (0.5, 0.99), (0.2, 0.1), (1, 0.99)) > 3.2  # krótka pauza w poleceniu
assert 4.99 < koniec(HASLO) < 5.02  # samo hasło
zapas = sluch.Sluch()
zapas.po_wybudzeniu(0.4)
for i in range(539):
    assert zapas.process(0.01, 0.9 if i < 120 else 0.02)
assert not (zapas.process(0.01, 0.02) and zapas.process(0.01, 0.02))
assert 4.99 < koniec(HASLO, (0.6, 0.02), (0.1, 0.5), (0.3, 0.02), (0.1, 0.5)) < 5.02  # trzaski
assert 3.39 < koniec((1.9, 0.99)) < 3.42  # polecenie bez przerwy po haśle
assert koniec((0.5, 0.02), (1, 0.99), po_hasle=False) < 3.1
assert 4.8 < koniec((0.4, 0.99), (0.92, 0.02), (2, 0.99), po_hasle=False) < 4.9
assert 1.89 < koniec((0.4, 0.99), po_hasle=False) < 1.92


for po_hasle in (True, False):
    assert 33.49 < koniec((32, 0.95), po_hasle=po_hasle) < 33.52
    assert 60 < koniec((70, 0.95), po_hasle=po_hasle) < 61
    assert 6.69 < koniec((2, 0.95), (1.2, 0.01), (0.4, 0.95), (1.2, 0.01), (0.4, 0.95), po_hasle=po_hasle) < 6.72
    assert koniec((2, 0.95), (1.7, 0.01), (2, 0.95), po_hasle=po_hasle) < 3.52


async def opoznienie(poczatek, trzask=False, pauza=False):
    """microVAD zauważył „wymień” 570 ms po początku dźwięku."""
    async def ramki():
        for i in range(850):
            mowa = poczatek <= i < poczatek + 150
            glosno = mowa and (not trzask or i == poczatek)
            yield SimpleNamespace(audio=(b"\x00\x04" if glosno else b"\x18\x00") * 160)

    detektor = sluch.Sluch()
    detektor.po_hasle = not pauza
    i = 0
    async for _ in detektor.z_poziomem(ramki()):
        mowa = (pauza and i < 100) or (not trzask and poczatek + 57 <= i < poczatek + 150)
        if not detektor.process(0.01, None if not i else 0.9 if mowa else 0.01):
            return (i + 1) / 100
        i += 1


assert 7.6 < asyncio.run(opoznienie(465)) < 7.7
assert 7.9 < asyncio.run(opoznienie(495)) < 8.0
assert 4.99 < asyncio.run(opoznienie(515)) < 5.02
assert 4.99 < asyncio.run(opoznienie(465, trzask=True)) < 5.02
# Wznowienie po pauzie 1,2 s, którą VAD zauważa z opóźnieniem.
assert 5.19 < asyncio.run(opoznienie(220, pauza=True)) < 5.22
assert 2.49 < asyncio.run(opoznienie(260, pauza=True)) < 2.52
assert 2.49 < asyncio.run(opoznienie(220, trzask=True, pauza=True)) < 2.52


async def w_tle(*odcinki):
    """Koniec polecenia, gdy odcinki to (sekundy, głośność); mowę słychać cały czas."""
    glosnosci = [g for sekundy, g in odcinki for _ in range(round(sekundy * 100))]

    async def ramki():
        for g in glosnosci:
            yield SimpleNamespace(audio=g.to_bytes(2, "little") * 160)

    detektor, i = sluch.Sluch(), 0
    async for _ in detektor.z_poziomem(ramki()):
        i += 1
        if not detektor.process(0.01, 0.9):
            return i / 100


assert 4.5 < asyncio.run(w_tle((3, 2000), (20, 100))) < 5.2  # telewizor w tle nie trzyma mikrofonu
assert asyncio.run(w_tle((3, 2000), (4, 600))) is None  # ściszony głos to dalej polecenie
assert asyncio.run(w_tle((2, 100), (3, 2000))) is None  # tło przed poleceniem niczego nie ucina
print("OK")
