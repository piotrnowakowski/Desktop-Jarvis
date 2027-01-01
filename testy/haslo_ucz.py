# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "scipy", "soundfile", "ziglang", "pyopen-wakeword", "wyoming", "scikit-learn", "joblib", "pandas", "pyarrow"]
# ///
"""Uczy voice/openwakeword/haslo.npz: czy padło „Hey Jarvis”, „Stop, Jarvis”, „Start, Jarvis”, czy coś innego.

Model hey_jarvis reaguje też na samo „Jarvis” i rymy. Małe sieci patrzą na te same ramki i odsiewają pomyłki.
Trzy uczą się bez przerw w „Hey … Jarvis”, trzy z przerwami: te drugie same trzy razy częściej przerywały Jarvisowi na rozmowę.

    uv run --script testy/haslo_ucz.py [plik.npz]     # około 25 minut; potem testy/przerywanie.py

Nagrania są w ~/.t3/jarvis-testy/haslo (nigdy w repo), nazwa pliku to głos__NR-fraza__tempo.wav:
    tts_hey_jarvis, tts_near, tts_stop   hasło, podobne frazy i komendy: Kokoro 82M i Piper LibriTTS-R, ok. 200 głosów, numery niżej
    real_jarvis                          samo „Jarvis” 384 osób: github.com/Picovoice/wake-word-benchmark (Apache 2.0)
    talk                                 rozmowy, filmy i książki: AMI, LibriSpeech (CC BY 4.0), filmy z domeny publicznej
    szum.wav                             cisza nagrana mikrofonem zegarka
Oprócz nich: nagrania/*_tor.npy (echo Jarvisa, opis w testy/przerywanie.py) i speech-massive-pl.parquet, który pobiera testy/stt.py (CC BY-NC-SA 4.0).
Co czwarty głos syntetyczny i co drugie nagranie ludzi nie bierze udziału w nauce: służą do oceny.

NR w nazwie pliku decyduje o klasie:
    tts_hey_jarvis  00 Hey Jarvis, 01 Hey Jarvis!, 02 Hey, Jarvis., 03 Hey Jarvis, what's the weather like?
    tts_stop        00 Stop Jarvis, 01 Stop, Jarvis!, 02 Jarvis stop, 03 Jarvis, stop!, 04 Start Jarvis, 05 Start, Jarvis!,
                    06 Jarvis start, 07 Hey Jarvis, stop!, 08 Stop!, 09 Okay Jarvis, that's enough, 10 Jarvis, be quiet
    tts_near        00 Jarvis, 01 Jarvis is great, 02 I asked Jarvis yesterday, 03 Hey Travis, 04 Hey Jervis, 25 hate Jarvis,
                    26 nay Jarvis, a pozostałe to dowolne inne zdania
"""
import io
import multiprocessing
import pathlib
import subprocess
import sys
import tempfile
import zlib

import numpy as np
import soundfile
from scipy.signal import fftconvolve, firwin2

import przerywanie
from przerywanie import DANE, S, poziom, rozsuniete, wczytaj

FRAZY = DANE / "haslo"
CEL = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else przerywanie.REPO / "voice/openwakeword/haslo.npz"
INNE, HEJ, STOP, START = range(4)
KOMENDY = dict(zip(("00", "01", "02", "03", "04", "05", "06", "07", "08", "09", "10"),
                   (STOP, STOP, STOP, STOP, START, START, START, HEJ, INNE, STOP, STOP)))  # kolejność tts_stop z opisu na górze
NIE_DO_ODROZNIENIA = {"04", "25", "26"}  # „hey Jervis”, „hate Jarvis”, „nay Jarvis” brzmią jak hasło
ROZGRZEWKA = 90  # tyle ramek wykrywacz oddaje, zanim usłyszy pierwszą próbkę
KANALY = ("czysty", "daleki", "zegarek")


def nr(tekst):
    return zlib.crc32(tekst.encode())


INNE_SLOWA = [p for p in sorted((FRAZY / "tts_near").glob("*.wav")) if "arvis" not in p.name and "ervis" not in p.name and nr(p.name.split("__")[0]) % 4]


def opis(plik):
    """Klasa frazy, jej kod i czy bierze udział w nauce."""
    if "__" not in plik.name:
        return INNE, "", nr(plik.name) % 2 == 0
    glos, fraza = plik.name.split("__")[:2]
    klasa = HEJ if plik.parent.name == "tts_hey_jarvis" else KOMENDY[fraza[:2]] if plik.parent.name == "tts_stop" else INNE
    return klasa, fraza[:2], nr(glos) % 4 != 0


def ramki(x):
    """Wynik modelu i okno 16 x 96 dla każdej ramki 80 ms dźwięku z zegarka."""
    from pyopen_wakeword import Model, OpenWakeWord, OpenWakeWordFeatures

    cechy, siec = OpenWakeWordFeatures.from_builtin(), OpenWakeWord.from_builtin(Model("hey_jarvis"))
    pcm = np.clip(x * 16, -32768, 32767).astype("<i2").tobytes()
    p, okna = [], []
    for i in range(0, len(pcm) - 2559, 2560):
        for e in cechy.process_streaming(pcm[i:i + 2560]):
            okna.append(e.reshape(-1, 96).copy())
            wynik = list(siec.process_streaming(e))
            p += [0.0] * (len(okna[-1]) - len(wynik)) + wynik
    return np.array(p, "f4"), np.concatenate(okna).astype("f4")


def kanal(x, rodzaj, los):
    """Pokój i mikrofon zegarka: pogłos, mniej wysokich tonów, przesterowanie i jego własny szum. Wynik przed wzmocnieniem x16."""
    x = x / poziom(x) * {"czysty": 205, "daleki": 103, "zegarek": 324}[rodzaj]
    x = np.concatenate([np.zeros(S * 8 // 5), x, np.zeros(S * 4 // 5)])
    if rodzaj == "czysty":
        return x + los.normal(0, 9, len(x))
    t = np.arange(int(0.35 * S)) / S
    echo = los.normal(0, 1, len(t)) * np.exp(-t * 6.9 / los.uniform(0.15, 0.5))
    echo *= los.uniform(0.2, 0.7) / np.sqrt((echo**2).sum())
    echo[0] = 1
    x = fftconvolve(x, echo)[:len(x)]
    if rodzaj == "daleki":
        return x + los.normal(0, 9, len(x))
    pasma = [0, 150, 300, 600, 1200, 2000, 3200, 5000, 8000]
    zysk = [10 ** ((v + los.normal(0, 1.5)) / 20) for v in (-1, -1, -6, 2.5, 3, 2, -1, -9, -10)]
    y = np.convolve(x, firwin2(129, pasma, zysk, fs=S), "same")
    szum = np.roll(wczytaj(FRAZY / "szum.wav"), int(los.integers(0, 40 * S))) / 16
    return y * (poziom(x) / poziom(y)) * 10 ** (los.uniform(-8, 4) / 20) + np.resize(szum, len(x)) * 10 ** (los.uniform(-6, 6) / 20)


def z_przerwa(x, klasa, kod, los):
    """Co drugie hasło mówione z namysłem, a przed co drugim samym „Jarvis” koniec innego słowa, żeby przerwa nie wystarczyła."""
    if los.random() < 0.5:
        return x
    if klasa == HEJ and kod in {"00", "01", "02"}:
        return rozsuniete(x, los.uniform(0.1, 0.8))
    if klasa == INNE and not kod:
        slowo = wczytaj(los.choice(INNE_SLOWA))[-int(los.uniform(0.25, 0.6) * S):]
        return np.concatenate([slowo * poziom(x) / max(poziom(slowo), 1), np.zeros(int(los.uniform(0.1, 0.8) * S)), x])
    return x


def wybrane(p, okna, klasa, kod, od, koniec, los, ile=4):
    """Numery ramek do nauki dla frazy między ramką od i koniec."""
    zakres = np.arange(max(15, od), min(len(p), koniec + 14))
    if klasa == HEJ:
        js = zakres[p[zakres] > 0.05]
        return [(j, HEJ) for j in (js[:4] if kod == "07" else js)]
    if klasa:
        js = [(j, klasa) for j in range(koniec - 1, min(len(p), koniec + 7))]
        # „Okay Jarvis” to nie „Hey Jarvis”, zanim padnie reszta.
        return js + [(j, INNE) for j in zakres if kod == "09" and j < koniec - 2 and p[j] > 0.02]
    return [(j, INNE) for j in {*zakres[p[zakres] > 0.02].tolist(), *los.choice(zakres, min(ile, len(zakres)), False).tolist()}]


def policz(zadanie):
    """Okna do nauki z jednego nagrania: (cechy, klasy)."""
    rodzaj, dane, przerwy, ziarno = zadanie
    los = np.random.default_rng(ziarno)
    if rodzaj in KANALY:
        klasa, kod, _ = opis(dane)
        x = wczytaj(dane)
        if przerwy:
            x = z_przerwa(x, klasa, kod, los)
        p, okna = ramki(kanal(x, rodzaj, los))
        od = ROZGRZEWKA + 20
        dlugosc = 0.55 if klasa == HEJ and kod == "03" else 1  # po haśle jest jeszcze pytanie o pogodę
        js = wybrane(p, okna, klasa, kod, od, od + int(dlugosc * len(x) / S / 0.08), los)
    elif rodzaj == "rozmowa":
        p, okna = ramki(wczytaj(dane) / 16)
        js = [(j, INNE) for j in {*np.flatnonzero(p > 0.02).tolist(), *los.integers(15, len(p), 25).tolist()} if j >= 15]
    else:
        js, p, okna = z_echem(dane, los)
    return np.array([okna[j - 15:j + 1].reshape(-1) for j, _ in js], "f2").reshape(-1, 1536), [k for _, k in js]


def z_echem(dane, los):
    """Frazy na tle odpowiedzi Jarvisa, po filtrze echa z firmware."""
    program, glosnik, mikrofon, klipy = dane
    x, zajete, miejsca, t = mikrofon.copy(), [], [], int(0.6 * S)
    for klip in klipy:
        y, klasa, kod = (wczytaj(klip), *opis(klip)[:2]) if isinstance(klip, pathlib.Path) else (klip, INNE, "")
        y = y[:max(0, len(x) - t - S // 2)]
        if len(y) < S // 4:
            break
        x[t:t + len(y)] += y * 328 * 10 ** (los.uniform(-7, 6) / 20) / poziom(y)
        miejsca.append((klasa, kod, ROZGRZEWKA + int(t / S / 0.08), ROZGRZEWKA + int((t + len(y)) / S / 0.08)))
        t += len(y) + int(los.uniform(0.5, 1.2) * S)
    with tempfile.TemporaryDirectory() as k:
        np.column_stack([glosnik, x]).astype("<f4").tofile(f"{k}/we")
        subprocess.run([program, f"{k}/we", f"{k}/wy"], check=True)
        p, okna = ramki(np.fromfile(f"{k}/wy", "<f4"))
    js = []
    for klasa, kod, od, koniec in miejsca:
        zajete += range(od, koniec + 14)
        js += wybrane(p, okna, klasa, kod, od, koniec, los, 6)
    wolne = np.setdiff1d(np.arange(ROZGRZEWKA + 5, len(p)), zajete)
    return js + [(j, INNE) for j in los.choice(wolne, min(12, len(wolne)), False)], p, okna


def zadania(program):
    pliki = [p for k in ("tts_hey_jarvis", "tts_near", "tts_stop", "real_jarvis") for p in sorted((FRAZY / k).glob("*.wav"))]
    pliki = [p for p in pliki if opis(p)[2] and not (p.parent.name == "tts_near" and opis(p)[1] in NIE_DO_ODROZNIENIA)]
    for kan in KANALY:
        yield from ((kan, p) for p in pliki)
    rozmowy = [p for p in sorted((FRAZY / "talk").glob("*.wav")) if opis(p)[2]]
    yield from (("rozmowa", p) for p in rozmowy)
    los = np.random.default_rng(1)
    import pandas

    polskie = []
    for a in pandas.read_parquet(DANE / "speech-massive-pl.parquet")["audio"][:420]:
        x, r = soundfile.read(io.BytesIO(a["bytes"]))
        polskie.append(np.interp(np.arange(int(len(x) * S / r)) * r / S, np.arange(len(x)), x) * 32768)
    los.shuffle(pliki)
    paczki = [pliki[i:i + 4] for i in range(0, len(pliki), 4)] + [polskie[i:i + 3] for i in range(0, len(polskie), 3)]
    for p in rozmowy:
        x = wczytaj(p)
        paczki += [[x[o:o + 10 * S]] for o in los.integers(0, max(1, len(x) - 10 * S), 6)]
    echo = list(przerywanie.odpowiedzi())[::2]  # druga połowa zostaje dla testy/przerywanie.py
    yield from (("echo", (program, *echo[i % len(echo)], k)) for i, k in enumerate(paczki + [[]] * len(echo)))


def ucz(x, y, ziarno, alfa):
    from sklearn.neural_network import MLPClassifier

    return MLPClassifier((48,), alpha=alfa, early_stopping=True, validation_fraction=0.08, n_iter_no_change=4, max_iter=30,
                         random_state=ziarno, batch_size=512).fit(x, y)


def polacz(a, b):
    """Średnia obu trójek jako jedna szóstka: warstwa wejściowa b przeliczona na normalizację a."""
    przesun = (a["srednia"] - b["srednia"]) / b["skala"]
    b = b | {"w0": b["w0"] * (a["skala"] / b["skala"])[None, :, None], "b0": b["b0"] + np.einsum("i,nik->nk", przesun, b["w0"])}
    return {k: a[k].astype("f4") for k in ("srednia", "skala")} | {
        k: np.concatenate([a[k], b[k]]).astype("f2") for k in ("w0", "b0", "w1", "b1")}


def main():
    with tempfile.TemporaryDirectory() as t:
        (pathlib.Path(t) / "p.cpp").write_text(przerywanie.PROGRAM)
        program = f"{t}/p.exe"
        subprocess.run([sys.executable, "-m", "ziglang", "c++", "-std=c++20", "-O2", "-I",
                        przerywanie.REPO / "esphome/components/echo_cancel", f"{t}/p.cpp", "-o", program], check=True)
        np.savez_compressed(CEL, **polacz(*(naucz(program, przerwy) for przerwy in (False, True))))
    print("zapisane:", CEL, "Teraz testy/przerywanie.py.")


def naucz(program, przerwy):
    from joblib import Parallel, delayed

    with multiprocessing.Pool(10) as pula:
        wyniki = pula.imap_unordered(policz, ((*z, przerwy, i) for i, z in enumerate(zadania(program))), chunksize=4)
        cechy, klasy = zip(*wyniki)
    x, y = np.concatenate(cechy).astype("f4"), np.concatenate(klasy).astype(int)
    print("okna: inne, hey, stop, start:", np.bincount(y), flush=True)
    srednia, skala = x.mean(0), x.std(0) + 1e-3
    x -= srednia
    x /= skala
    sieci = Parallel(3, prefer="threads")(delayed(ucz)(x, y, z, a) for z, a in ((1, 1), (2, 3), (3, 1)))
    return {"srednia": srednia, "skala": skala} | {
        f"{n}{i}": np.stack([getattr(s, pole)[i] for s in sieci]) for n, pole in (("w", "coefs_"), ("b", "intercepts_")) for i in (0, 1)}


if __name__ == "__main__":
    main()
