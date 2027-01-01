# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "soundfile", "ziglang", "pyopen-wakeword", "wyoming"]
# ///
"""Czy „Hey Jarvis” i „Stop, Jarvis” przerywają odpowiedź, a filmy, rozmowy i samo „Jarvis” nie budzą go w ciszy.

Nagrania z zegarka -> filtr echa z firmware -> detektor z voice/openwakeword.

    uv run --script testy/przerywanie.py

Potrzebuje prywatnych plików z ~/.t3/jarvis-testy (nigdy w repo):
    nagrania/*_tor.npy   surowy głośnik i mikrofon zegarka, gdy mówi Jarvis (n x 4, 16 kHz)
    hasla/*.wav          „Hey Jarvis” domowników, nagrane zegarkiem
    hasla/hej_jarvis.npy profil z serwera (config/jarvis_wake/)
    glosy/*.wav          głosy syntetyczne z testy/wspolne.py
    komendy/{hey,stop,start,samo_jarvis}/*.wav
                         krótkie zwroty głosów, których nie było w nauce haslo.npz (testy/haslo_ucz.py)
    wybudzenia/prawdziwe/*.wav i wybudzenia/falszywe/*.wav
                         wywołania z serwera (jarvis_nauka/nagrania), hasło najdalej w 10. sekundzie
Uruchom po każdej zmianie progów, profilu, filtra echa, głośności albo ściszania.
"""
import hashlib
import multiprocessing
import os
import pathlib
import subprocess
import sys
import tempfile
import types

import numpy as np
import soundfile

REPO = pathlib.Path(__file__).resolve().parents[1]
DANE = pathlib.Path.home() / ".t3/jarvis-testy"
S = 16000
OKNO = 12 * S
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
    fwrite(&z, sizeof z, 1, wy);
  }
  fclose(wy);
}
"""
# serwer.py działa w obrazie z openWakeWord, a tu potrzebna jest z niego sama ocena ramek.
sys.modules["wyoming_openwakeword"] = types.SimpleNamespace(
    __main__=types.SimpleNamespace(OpenWakeWordEventHandler=object))
sys.path.insert(0, str(REPO / "voice/openwakeword"))
import serwer  # noqa: E402

WOLANIE = {"0f5059de", "30404f39", "4a94b195", "5903f40d", "6defc80f"}  # zdania z glosy/, w których pada „Hej Jarvis”
CICHO, MOWI = 0.45, 0.2  # jak threshold i speaking-threshold w llm_config.yaml


def wczytaj(plik):
    x, r = soundfile.read(plik)
    return np.interp(np.arange(int(len(x) * S / r)) * r / S, np.arange(len(x)), x) * 32768


def poziom(x):
    return np.sqrt(np.mean(x[abs(x) > 0.05 * abs(x).max()] ** 2))


def rozsuniete(x, przerwa):
    """„Hey … Jarvis” z przerwą (w sekundach) w najcichszym miejscu między słowami."""
    od, do = np.flatnonzero(abs(x) > 0.05 * abs(x).max())[[0, -1]]
    glosnosc = np.convolve(x**2, np.ones(320), "same")
    a, b = od + int(0.18 * (do - od)), od + int(0.55 * (do - od))
    i, brzeg = a + int(glosnosc[a:b].argmin()), np.linspace(0, 1, 80)
    lewa, prawa = x[:i].copy(), x[i:].copy()
    lewa[-80:] *= brzeg[::-1]
    prawa[:80] *= brzeg
    return np.concatenate([lewa, np.zeros(int(przerwa * S)), prawa])


def odpowiedzi():
    """Kawałki po 12 s, w których Jarvis mówi prawie bez przerwy."""
    for plik in sorted((DANE / "nagrania").glob("*_tor.npy")):
        glosnik, mikrofon, _, obcy = np.load(plik).astype(float).T
        i = 0
        while i + OKNO < len(glosnik):
            g, m = glosnik[i:i + OKNO], mikrofon[i:i + OKNO]
            if (abs(g) > 300).reshape(-1, 1600).any(1).mean() > 0.85 and not obcy[i:i + OKNO].any() and m.std() > 184:
                yield g, m - m.mean()
                i += OKNO
            else:
                i += S // 2


class Ramki:
    """Policzone już ramki w miejscu modelu, który opakowuje ZProfilem."""

    def process_streaming(self, ramka):
        p, self.embeddings = ramka
        yield p


def detektor(x, od, do, komenda=False):
    """[wykryte w ciszy, wykryte, gdy Jarvis mówi, i to jako „Stop”], z ramek między od i do (w sekundach).

    W ciszy „Stop” i „Start” sprawdza jeszcze transkrypcja w HA, więc tu liczą się tylko przy komenda=True."""
    from pyopen_wakeword import Model, OpenWakeWord, OpenWakeWordFeatures

    cechy = OpenWakeWordFeatures.from_builtin()
    siec = OpenWakeWord.from_builtin(Model("hey_jarvis"))
    pcm = np.clip(x * 16, -32768, 32767).astype("<i2").tobytes()  # tyle wzmacnia zegarek przed wysłaniem
    okna, ramki = [], []
    for i in range(0, len(pcm), 2560):
        for e in cechy.process_streaming(pcm[i:i + 2560]):
            okna.append(e.reshape(-1, 96).copy())
            for p in siec.process_streaming(e):
                ramki.append((i / 2 / S, (p, np.concatenate(okna[-16:]))))
    wyniki = []
    for mowi, prog in ((False, CICHO), (True, MOWI)):
        z = serwer.ZProfilem(Ramki())
        z.aktywny, z.mowi, z.prog = True, mowi, prog
        rozkaz = next((z.rozkaz for t, r in ramki if len(r[1]) == 16 for p in z.process_streaming(r)
                       if p and od < t < do and (mowi or z.rozkaz == komenda)), None)
        wyniki.append(rozkaz is not None)
    return wyniki + [bool(rozkaz)]


def proba(zadanie):
    rodzaj, program, glosnik, mikrofon, glos, start = zadanie
    if program is None:  # cisza: nagranie po filtrze z zegarka
        return rodzaj, detektor(mikrofon, 0, 10.5, "start" in rodzaj)
    x = mikrofon.copy()
    if glos is not None:
        glos = glos[:len(x) - start]
        x[start:start + len(glos)] += glos
    with tempfile.TemporaryDirectory() as t:
        np.column_stack([glosnik, x]).astype("<f4").tofile(f"{t}/we")
        subprocess.run([program, f"{t}/we", f"{t}/wy"], check=True)
        x = np.fromfile(f"{t}/wy", "<f4")
    if rodzaj.startswith(("hasło", "stop")):
        return rodzaj, detektor(x, start / S + 0.35, (start + len(glos)) / S + 1.3)
    return rodzaj, detektor(x, 3, 99)


def profil():
    serwer.PROFIL = serwer.wczytaj_profil(DANE / "hasla/hej_jarvis.npy")


def main():
    profil()
    moje = [wczytaj(p) / 16 for p in sorted((DANE / "hasla").glob("*.wav"))]
    kawalki = list(odpowiedzi())[1::2]  # na pierwszej połowie uczy testy/haslo_ucz.py
    if serwer.PROFIL is None or not moje or not kawalki or not list((DANE / "wybudzenia").glob("*/*.wav")):
        sys.exit(f"Brak prywatnych nagrań w {DANE}. Opis na górze pliku.")
    hej = {hashlib.md5(t.encode()).hexdigest()[:8] for t in ("Hey Jarvis!", "Hey Jarvis", "Hej Jarvis", "Hej Jarvis!", "Hey Jarvis.")}
    pliki = sorted((DANE / "glosy").glob("*.wav"))
    obce = [wczytaj(p) for p in pliki if p.stem[-8:] in hej]
    gadanie = np.concatenate([y / poziom(y) for p in pliki if p.stem[-8:] not in hej | WOLANIE and p.stem.startswith("tomasz") for y in [wczytaj(p)]])
    with tempfile.TemporaryDirectory() as t:
        (pathlib.Path(t) / "p.cpp").write_text(PROGRAM)
        program = os.path.join(t, "p.exe")
        subprocess.run([sys.executable, "-m", "ziglang", "c++", "-std=c++20", "-O2", "-I",
                        REPO / "esphome/components/echo_cancel", f"{t}/p.cpp", "-o", program], check=True)
        zadania = []
        komendy = {k: [wczytaj(p) for p in sorted((DANE / "komendy" / k).glob("*.wav"))] for k in ("hey", "stop", "start", "samo_jarvis")}
        okej = [wczytaj(p) for p in sorted((DANE / "komendy/stop").glob("*okay*.wav"))]
        cicho = [wczytaj(p) for p in sorted((DANE / "komendy/stop").glob("*.wav")) if "okay" not in p.name]
        # „Hey … Jarvis” z namysłem, a dla równowagi inne słowo, przerwa i samo „Jarvis”.
        z_namyslem = [rozsuniete(y, 0.5) for y in komendy["hey"]]
        po_slowie = [np.concatenate([gadanie[i * S:i * S + S // 2] * poziom(y), np.zeros(S // 2), y]) for i, y in enumerate(komendy["samo_jarvis"])]
        for nazwa, klipy in (("cisza, hey", komendy["hey"]), ("cisza, hey … Jarvis", z_namyslem), ("cisza, słowo … Jarvis", po_slowie), ("cisza, stop", cicho), ("cisza, okay Jarvis", okej),
                             ("cisza, start", komendy["start"]), ("cisza, samo Jarvis", komendy["samo_jarvis"])):
            for y in klipy:  # po 1,6 s ciszy, żeby detektor miał pełne okno, i z szumem mikrofonu zegarka
                y = np.concatenate([np.zeros(S * 8 // 5), y * 205 / poziom(y), np.zeros(S)])
                zadania.append((nazwa, None, None, y + np.random.default_rng(0).normal(0, 6, len(y)), None, 0))
        for i, (g, m) in enumerate(kawalki):
            zadania += [("hasło, domownicy", program, g, m, y, (4 + j) * S) for j, y in enumerate(moje)]
            for j in range(3):
                y = obce[(3 * i + j) % len(obce)]
                zadania.append(("hasło, inne głosy", program, g, m, y * 328 / poziom(y), (5 + j) * S))  # -40 dBFS
                y = komendy["stop"][(7 * i + j) % len(komendy["stop"])]
                zadania.append(("stop, inne głosy", program, g, m, y * 328 / poziom(y), (5 + j) * S))
            zadania.append(("sam Jarvis", program, g, m, None, 0))
            for j in range(2):
                od = (2 * i + j) * OKNO % (len(gadanie) - OKNO)
                zadania.append(("rozmowa w tle", program, g, m, gadanie[od:od + OKNO] * 328, 0))
        for rodzaj in ("prawdziwe", "falszywe"):
            for p in sorted((DANE / "wybudzenia" / rodzaj).glob("*.wav")):
                x = wczytaj(p) / 16
                # Wynik modelu zależy od tego, jak hasło trafi w ramki po 80 ms.
                zadania += [(f"cisza, {rodzaj}", None, None, x[od:11 * S], None, 0) for od in range(0, 1280, 320)]
        with multiprocessing.Pool(12, profil) as pula:
            wyniki = pula.map(proba, zadania, chunksize=4)
    udzial = {}
    for rodzaj in dict.fromkeys(r for r, _ in wyniki):
        te = np.array([w for r, w in wyniki if r == rodzaj])
        udzial[rodzaj] = te.mean(0)
        print(f"{rodzaj:20} {len(te):4} prób   w ciszy {te[:, 0].mean():4.0%}   gdy Jarvis mówi {te[:, 1].mean():4.0%}, jako „Stop” {te[:, 2].mean():4.0%}")
    assert udzial["hasło, domownicy"][1] >= 0.70, "Jarvisowi nie da się przerwać"
    assert udzial["hasło, inne głosy"][1] >= 0.85, "Jarvisowi nie da się przerwać"
    assert udzial["stop, inne głosy"][1] >= 0.75, "„Stop, Jarvis” go nie ucisza"
    assert udzial["stop, inne głosy"][2] >= 0.60, "„Stop, Jarvis” liczy się jak „Hey Jarvis”"
    assert udzial["hasło, domownicy"][2] <= 0.06, "„Hey Jarvis” ucisza zamiast słuchać"
    assert udzial["cisza, hey"][0] >= 0.92, "nie słyszy „Hey Jarvis” obcych głosów"
    assert udzial["cisza, hey … Jarvis"][0] >= 0.80, "nie słyszy „Hey … Jarvis” z przerwą"
    assert udzial["cisza, samo Jarvis"][0] <= 0.03, "budzi go samo „Jarvis”"
    assert udzial["cisza, słowo … Jarvis"][0] <= 0.06, "budzi go „Jarvis” po innym słowie"
    # „Okay Jarvis” brzmi prawie jak „Hey Jarvis” i dalej budzi go mniej więcej co trzeci raz.
    assert udzial["cisza, stop"][0] <= 0.03, "„Stop, Jarvis” budzi go w ciszy"
    assert udzial["cisza, start"][0] >= 0.90, "nie słyszy „Start, Jarvis”"
    assert udzial["sam Jarvis"][1] <= 0.03, "Jarvis przerywa sam sobie"
    assert udzial["rozmowa w tle"][1] <= 0.05, "przerywa mu rozmowa w tle"
    assert udzial["cisza, prawdziwe"][0] >= 0.85, "nie słyszy „Hey Jarvis” w ciszy"
    assert udzial["cisza, falszywe"][0] <= 0.10, "budzą go filmy i rozmowy"
    print("OK")


if __name__ == "__main__":
    main()
