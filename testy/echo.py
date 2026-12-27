# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "ziglang"]
# ///
"""Sprawdza na komputerze filtr echa z zegarka (esphome/components/echo_cancel/nlms.h i residue.h).

    uv run --script testy/echo.py

Udaje głośnik, którego dźwięk wraca do mikrofonu, i człowieka mówiącego w tym samym czasie.
"""
import pathlib
import subprocess
import sys
import tempfile

import numpy as np

NAGLOWKI = pathlib.Path(__file__).parents[1] / "esphome/components/echo_cancel"
PROGRAM = r"""
#include <cstdio>
#include "nlms.h"
#include "residue.h"
int main(int, char **v) {
  static esphome::echo_cancel::Nlms filtr;
  static esphome::echo_cancel::Residue resztka;
  FILE *we = fopen(v[1], "rb"), *wy = fopen(v[2], "wb");
  float x[2];
  while (fread(x, sizeof(float), 2, we) == 2) {
    const float y = filtr.process(x[1], x[0]), z = resztka.process(y, x[1] - y);
    const float w[2] = {y, z};
    fwrite(w, sizeof w, 1, wy);
  }
  fclose(wy);
}
"""


def filtruj(glosnik, mikrofon):
    with tempfile.TemporaryDirectory() as t:
        t = pathlib.Path(t)
        (t / "p.cpp").write_text(PROGRAM)
        np.column_stack([glosnik, mikrofon]).astype("<f4").tofile(t / "we")
        subprocess.run([sys.executable, "-m", "ziglang", "c++", "-std=c++20", "-O2", "-I", NAGLOWKI, t / "p.cpp", "-o", t / "p.exe"], check=True)
        subprocess.run([t / "p.exe", t / "we", t / "wy"], check=True)
        return np.fromfile(t / "wy", "<f4").reshape(-1, 2).T


def mowa(ziarno, n):
    """Szum o widmie i rytmie podobnym do mowy: mało wysokich tonów, sylaby i przerwy."""
    x = np.random.default_rng(ziarno).normal(size=n)
    for _ in range(2):
        x = np.convolve(x, 0.8 ** np.arange(40), "same")
    return x / x.std() * np.clip(np.sin(np.arange(n) * 2 * np.pi * 3 / 16000 + ziarno), 0, 1)


db = lambda x: 10 * np.log10(np.mean(x**2))
n, s = 16000 * 10, 16000
glosnik = mowa(1, n) * 3000
echo = np.convolve(glosnik, np.random.default_rng(2).normal(size=60) * 0.9 ** np.arange(60) * 0.05)[:n]
czlowiek = np.zeros(n)
czlowiek[6 * s:8 * s] = mowa(3, 2 * s) * echo.std() / 2  # 6 dB ciszej niż echo

wynik, _ = filtruj(glosnik, echo + czlowiek)
usuniete = db(echo[4 * s:6 * s]) - db(wynik[4 * s:6 * s])
blad = db(czlowiek[6 * s:8 * s]) - db((wynik - czlowiek)[6 * s:8 * s])
print(f"echo ciszej o {usuniete:.0f} dB, głos człowieka {blad:.0f} dB nad resztką echa")
assert usuniete > 20, "filtr nie usuwa echa"
assert blad > 6, "głos człowieka ginie albo psuje filtr"
assert np.array_equal(filtruj(np.zeros(n), czlowiek)[0], czlowiek.astype("<f4")), "bez głośnika mikrofon ma zostać bez zmian"

# Głośniczek zniekształca, a tego filtr nie usunie. Resztkę wycisza sieć, ale człowieka ma przepuścić.
glosnik *= 32000 / abs(glosnik).max()
echo = np.convolve(glosnik + 0.5 * abs(glosnik), np.random.default_rng(2).normal(size=60) * 0.9 ** np.arange(60) * 0.05)[:n]
po_filtrze, po_sieci = filtruj(glosnik, echo)
czlowiek *= po_filtrze[6 * s:8 * s].std() / 2 / czlowiek[6 * s:8 * s].std()  # 6 dB ciszej niż resztka, jak przy głośności 0,8
po_sieci = filtruj(glosnik, echo + czlowiek)[1]
wyciszone = db(po_filtrze[3 * s:6 * s]) - db(po_sieci[3 * s:6 * s])
blad = db(czlowiek[6 * s:8 * s]) - db(po_sieci[6 * s + 32:8 * s + 32] - czlowiek[6 * s:8 * s])  # 32: Residue::DELAY
print(f"resztka ciszej o {wyciszone:.0f} dB, głos człowieka {blad:.0f} dB nad tym, co z niej zostało")
assert wyciszone > 15, "sieć nie wycisza resztki echa"
assert blad > 1, "człowiek ginie w głosie Jarvisa"
