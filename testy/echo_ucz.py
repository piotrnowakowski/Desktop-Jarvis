# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["numba", "numpy", "scipy", "soundfile", "torch"]
#
# [tool.uv.sources]
# torch = { index = "pytorch" }
#
# [[tool.uv.index]]
# name = "pytorch"
# url = "https://download.pytorch.org/whl/cu128"
# explicit = true
# ///
"""Uczy sieć, która wycisza resztkę głosu Jarvisa w mikrofonie zegarka (echo_cancel/residue.h).

    uv run --script testy/echo_ucz.py FOLDER_Z_MOWA NAGRANIE_tor.npy...

Powtórzyć po zmianie głośnika, obudowy albo głosu Jarvisa. Kilka minut na karcie NVIDIA.
FOLDER_Z_MOWA: ludzie w plikach .flac, np. LibriSpeech dev-clean-2 (openslr.org/31, CC BY 4.0).
NAGRANIE_tor.npy: Jarvis mówi sam, tablica (próbki, 4) w skali int16, 16 kHz: głośnik, mikrofon, wynik filtra, podany głos
(zera, jeśli żadnego nie podano). Wymaga firmware wysyłającego te próbki z zegarka; nie ma go w tym repo.
Jedno nagranie zostaw poza nauką i sprawdź na nim, czy „Hey Jarvis” w trakcie mowy nadal działa.
"""
import hashlib
import pathlib
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import soundfile
from numba import njit
from scipy.signal import butter, sosfilt
from wspolne import GLOSY, probkuj, wczytaj

WAGI = pathlib.Path(__file__).parents[1] / "esphome/components/echo_cancel/residue_weights.h"
# To samo co w residue.h.
OKNO, KROK = 512, 128
PASMA = np.array([1, 3, 5, 7, 9, 11, 14, 17, 20, 24, 28, 33, 39, 46, 54, 63, 74, 87, 102, 120, 141, 165, 192, 224, 256])
WEJSCIE, STAN = 32, 48
DLUGOSC, PRZYKLADY, MINUTY, RAMEK = 46 * 16000, 800, 2.5, 400
SZUM = 13000.0  # moc pasma przy szumie mikrofonu; ciszej nie ma znaczenia


@njit(cache=True, fastmath=True)
def filtr_echa(glosnik, mikrofon):
    """nlms.h w Pythonie. Zwraca (mikrofon bez echa, usunięte echo)."""
    n, taps = len(glosnik), 96
    uzywany, uczony, x = np.zeros(taps), np.zeros(taps), np.zeros(n + taps)
    wynik, usuniete = np.zeros(n), np.zeros(n)
    g0 = m0 = echo = blad_uzywany = blad_uczony = 0.0
    for i in range(n):
        p = n - 1 - i
        x[p] = glosnik[i] - 0.95 * g0
        bialy = mikrofon[i] - 0.95 * m0
        g0, m0 = glosnik[i], mikrofon[i]
        a = b = energia = 0.0
        for k in range(taps):
            a += uzywany[k] * x[p + k]
            b += uczony[k] * x[p + k]
            energia += x[p + k] * x[p + k]
        krok = 0.03 * (bialy - b) / (energia + taps * 200.0**2)
        for k in range(taps):
            uczony[k] += krok * x[p + k]
        blad_uzywany += (bialy - a) ** 2
        blad_uczony += (bialy - b) ** 2
        if i % 1024 == 1023:
            if blad_uczony < 0.9 * blad_uzywany:
                uzywany[:] = uczony
            elif blad_uczony > 1.5 * blad_uzywany:
                uczony[:] = uzywany
            blad_uzywany = blad_uczony = 0.0
        echo = a + 0.95 * echo
        wynik[i], usuniete[i] = mikrofon[i] - echo, echo
    return wynik, usuniete


def moc_pasm(x):
    x = np.concatenate([np.zeros(OKNO - KROK), x])
    ramki = np.arange(OKNO)[None] + KROK * np.arange((len(x) - OKNO) // KROK + 1)[:, None]
    widmo = abs(np.fft.rfft(x[ramki] * np.hanning(OKNO + 1)[:OKNO])) ** 2
    return np.add.reduceat(widmo[:, : PASMA[-1]], PASMA[:-1], axis=1).astype(np.float32)


def przyklad(zadanie):
    """Prawdziwe echo z zegarka i ludzie mówiący na jego tle: moc pasm (po filtrze, echo, sam człowiek)."""
    ziarno, nagrania, ludzie = zadanie
    los = np.random.default_rng(ziarno)
    n = np.load(nagrania[los.integers(len(nagrania))]).astype(float)
    gra = np.flatnonzero(abs(n[:, 0]) > 300)
    n = n[gra[0] : gra[-1]]
    podany = np.where(abs(n[:, 3]) < 32000, n[:, 3], 0)  # wyżej są znaczniki gestów
    glosnik, echo = n[:, 0], n[:, 1] - podany
    start = los.integers(len(n))
    ile = DLUGOSC // len(n) + 1
    glosnik, echo = (np.tile(np.roll(x, start), ile)[:DLUGOSC] for x in (glosnik, echo - echo.mean()))
    # Trochę inna barwa i głośność, żeby sieć nie nauczyła się tych kilku minut na pamięć.
    if los.random() < 0.6:
        barwa = np.interp(np.fft.rfftfreq(256, 1 / 16000), np.linspace(0, 8000, 8), los.uniform(-4, 4, 8))
        echo = np.convolve(echo, np.fft.fftshift(np.fft.irfft(10 ** (barwa / 20))) * np.hanning(256))[128 : 128 + DLUGOSC]
    if los.random() < 0.35:
        echo = echo * 10 ** (los.uniform(-26, 3) / 20)
    if los.random() < 0.25:  # Jarvis przycisza się, gdy usłyszy człowieka
        for _ in range(12):
            od = los.integers(DLUGOSC)
            fragment = slice(od, od + int(los.uniform(0.5, 2) * 16000))
            sciszenie = 10 ** (los.uniform(-30, -10) / 20)
            echo[fragment] *= sciszenie
            glosnik[fragment] *= sciszenie
    czlowiek, p = np.zeros(DLUGOSC), int(los.uniform(0, 3) * 16000)
    while p < DLUGOSC - 16000:
        plik = ludzie[los.integers(len(ludzie))]
        x = soundfile.read(plik)[0] if plik.suffix == ".flac" else probkuj(*wczytaj(plik), 16000)
        t = int(los.uniform(0.3, 3) * 16000)
        od = los.integers(max(1, len(x) - t))
        x = x[od : od + t].copy()
        if len(x) < 1600 or abs(x).max() < 1e-3:
            continue
        x[:400] *= np.linspace(0, 1, 400)
        x[-400:] *= np.linspace(1, 0, 400)
        x *= 32768 * 10 ** (los.uniform(-56, -36) / 20) / np.sqrt(np.mean(x[abs(x) > 0.05 * abs(x).max()] ** 2))
        if los.random() < 0.5:
            x = sosfilt(butter(1, [los.uniform(60, 250), los.uniform(3000, 7500)], "band", fs=16000, output="sos"), x)
        x = x[: DLUGOSC - p]
        czlowiek[p : p + len(x)] += x
        p += len(x) + int(los.uniform(0.2, 5) * 16000)
    wynik, usuniete = filtr_echa(glosnik, echo + czlowiek + los.normal(size=DLUGOSC) * 3)
    return np.stack([moc_pasm(wynik), moc_pasm(usuniete), moc_pasm(czlowiek)])


def ucz(dane):
    import time

    import torch

    gdzie = "cuda" if torch.cuda.is_available() else "cpu"
    n = dane.shape[2] // RAMEK * RAMEK
    dane = torch.from_numpy(dane[:, :, :n]).to(gdzie).unflatten(2, (-1, RAMEK)).transpose(1, 2).flatten(0, 1)

    class Siec(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.a = torch.nn.Linear(2 * 24, WEJSCIE)
            self.g = torch.nn.GRU(WEJSCIE, STAN, batch_first=True)
            self.o = torch.nn.Linear(STAN, 24)
            self.d = torch.nn.Dropout(0.05)

        def forward(self, x):
            return torch.sigmoid(self.o(self.d(self.g(self.d(torch.tanh(self.a(x))))[0])))

    siec = Siec().to(gdzie)
    opt = torch.optim.AdamW(siec.parameters(), 3e-3, weight_decay=1e-2)
    start = time.time()
    while (czesc := (time.time() - start) / 60 / MINUTY) < 1:
        for nr in torch.randperm(len(dane)).split(128):
            opt.param_groups[0]["lr"] = 3e-3 * max(0.02, (1 + np.cos(np.pi * min(1, (time.time() - start) / 60 / MINUTY))) / 2)
            po_filtrze, echo, czlowiek = dane[nr].unbind(1)
            maska = siec((torch.log10(torch.cat([po_filtrze, echo], -1) + 1e3) - 6) / 2)
            # Różnica w decybelach, bo tak słyszy model hasła. Zgubiony człowiek kosztuje więcej niż resztka echa.
            blad = (torch.log(maska**2 * po_filtrze + SZUM) - torch.log(czlowiek + SZUM)).abs()
            strata = (blad * (1 + 4 * (czlowiek > 2 * SZUM))).mean()
            opt.zero_grad()
            strata.backward()
            torch.nn.utils.clip_grad_norm_(siec.parameters(), 1.0)
            opt.step()
        print(f"{czesc:4.0%} strata {strata.item():.3f}", flush=True)
    return {k: v.cpu().numpy() for k, v in siec.state_dict().items()}


def zapisz(w):
    wiersz = lambda x: "{" + ", ".join(map(str, x)) + "}"
    t = ["// Wygenerowane przez testy/echo_ucz.py, nie zmieniać ręcznie.", "#pragma once", "#include <cstdint>", "",
         "namespace esphome::echo_cancel::weights {", "", f"static constexpr int INPUT = {WEJSCIE}, STATE = {STAN};"]
    for nazwa, wagi, stale in (("A", "a.weight", "a.bias"), ("W", "g.weight_ih_l0", "g.bias_ih_l0"),
                               ("U", "g.weight_hh_l0", "g.bias_hh_l0"), ("O", "o.weight", "o.bias")):
        wagi, stale = w[wagi], w[stale]
        skala = abs(wagi).max() / 127
        t.append(f"static constexpr float {nazwa}_SCALE = {float(skala)!r}f;")
        t.append(f"static constexpr int8_t {nazwa}[{len(wagi)}][{wagi.shape[1]}] = {{")
        t += [f"    {wiersz(r)}," for r in np.round(wagi / skala).astype(int)]
        t.append("};")
        t.append(f"static constexpr float {nazwa}0[{len(stale)}] = {wiersz(f'{x:.6e}f' for x in stale)};")
    t += ["", "}  // namespace esphome::echo_cancel::weights", ""]
    WAGI.write_text("\n".join(t), "utf-8", newline="\n")


def main():
    nagrania = sys.argv[2:]
    # Trzy razy obcy ludzie na jeden raz głosy testowe, bo tych jest tylko siedem.
    # „Hey Jarvis!” zostaje poza nauką, bo na nim sprawdza się wynik.
    haslo = hashlib.md5("Hey Jarvis!".encode()).hexdigest()[:8]
    obcy = sorted(pathlib.Path(sys.argv[1]).rglob("*.flac"))
    testowe = sorted(p for p in GLOSY.glob("*.wav") if haslo not in p.stem)
    if not nagrania or not obcy:
        raise SystemExit(__doc__)
    ludzie = obcy + testowe * (len(obcy) // (3 * len(testowe)) if testowe else 0)
    with ProcessPoolExecutor(12) as ex:
        dane = np.stack(list(ex.map(przyklad, [(i, nagrania, ludzie) for i in range(PRZYKLADY)], chunksize=8)))
    zapisz(ucz(dane))
    print("Zapisane:", WAGI)


if __name__ == "__main__":
    main()
