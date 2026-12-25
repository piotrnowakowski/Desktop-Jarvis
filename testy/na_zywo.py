# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "sounddevice", "keyring"]
# ///
"""Rozmowa na żywo: mówi do zegarka z domyślnego głośnika komputera, nagrywa kamerę, mikrofon i log.

    uv run --script testy/na_zywo.py KTO NAZWA SEKUNDY "kiedy:głos:tekst" ...

kiedy: liczba  = sekunda od startu
       w       = gdy Jarvis skończy odpowiedź i znów słucha
       m1.5    = 1,5 s po tym, jak Jarvis zacznie mówić (przerywanie)
Tylko Windows. Głośność głośnika ustaw w systemie, a kamerę w dane/lokalne.env (JARVIS_KAMERA).
Wymaga blokady (testy/blokada.py) i działającego testy/log_zegarka.py. Wynik w ~/.t3/jarvis-testy/nagrania.
Zmienna CICHO ustawia głos Jarvisa na czas testu (domyślnie 0.8, tak jak na co dzień; w nocy np. 0.35).
"""
import os
import re
import subprocess
import sys
import time

import numpy as np
import sounddevice as sd
from wspolne import LOG, LOKALNE, NAGRANIA, ZYJE, dolicz, jarvis_cicho, probkuj, sprawdz_budzet, stt, tts, wczytaj, zajmij

kto, nazwa, ile = sys.argv[1], sys.argv[2], float(sys.argv[3])
kwestie = [a.split(":", 2) for a in sys.argv[4:]]
zajmij(kto)
sprawdz_budzet()
pliki = tts([(t, g) for _, g, t in kwestie])
if not ZYJE.exists() or time.time() - ZYJE.stat().st_mtime > 15:
    raise SystemExit("Log zegarka stoi. Uruchom w tle: uv run --script testy/log_zegarka.py")

KAMERA = LOKALNE["JARVIS_KAMERA"]
glosnik = next(h["default_output_device"] for h in sd.query_hostapis() if "WASAPI" in h["name"])
start = znak = LOG.stat().st_size
zdarzenia = []
cel = NAGRANIA / nazwa


def od(poz):
    return LOG.read_bytes()[poz:].decode("utf-8", "replace")


def czekaj(warunek, limit, opis):
    koniec = time.time() + limit
    while time.time() < koniec:
        if warunek():
            return
        time.sleep(0.05)
    zdarzenia.append((time.time(), f"!!! nie doczekałem się: {opis}"))


def znow_slucha():
    k = od(znak)
    return "STT started" in k.rpartition("State changed from IDLE to START_MICROPHONE")[2] and not mowi(k)


def mowi(k):
    return k.rfind("i2s_audio.speaker:095]: Starting") > k.rfind("i2s_audio.speaker:120]: Stopped")


with jarvis_cicho(float(os.environ.get("CICHO", "0.8"))):
    kamera = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "dshow", "-rtbufsize", "200M", "-video_size", "1280x720",
         "-framerate", "30", "-i", f"video={KAMERA}:audio=Mikrofon ({KAMERA})", "-t", str(ile + 2),
         "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", f"{cel}.mp4"])
    time.sleep(2)
    t0 = time.time()
    for (kiedy, glos, tekst), plik in zip(kwestie, pliki):
        if kiedy.startswith("w"):
            czekaj(znow_slucha, 90, "koniec odpowiedzi")
            time.sleep(0.4)
        elif kiedy.startswith("m"):
            czekaj(lambda: mowi(od(znak)), 25, "początek odpowiedzi")
            time.sleep(float(kiedy[1:] or 1))
        else:
            time.sleep(max(0, t0 + float(kiedy) - time.time()))
        znak = LOG.stat().st_size
        x, r = wczytaj(plik)
        x = x / max(abs(x).max(), 1e-6) * 0.9
        x = np.clip(probkuj(x, r, 48000), -1, 1)
        zdarzenia.append((time.time(), f">>> {glos}: {tekst}"))
        sd.play(np.column_stack([x, x]).astype("float32"), 48000, device=glosnik, blocking=True)
        dolicz(kto, 0.004, tekst)
    time.sleep(max(0, t0 + ile - time.time()))
    kamera.wait(20)

for wiersz in od(start).splitlines():
    czas, _, tresc = wiersz.partition(" ")
    if czas.replace(".", "").isdigit():
        zdarzenia.append((float(czas), tresc))
zdarzenia.sort(key=lambda z: z[0])
cel.with_suffix(".log").write_text("".join(f"{t - t0:7.2f} {l}\n" for t, l in zdarzenia), "utf-8")
wazne = re.compile(r">>>|!!!|to STREAMING_MICROPHONE|Wake word d|Speech recog|Response:|Przerwane|\[E\]|\[W\]|speaker:(095|120)|jarvis")
for t, l in zdarzenia:
    if t > t0 - 0.5 and wazne.search(l):
        print(f"{t - t0:7.2f}", re.sub(r"^\[[\d:.]+\]", "", l)[:220])
ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", f"{cel}.mp4"]
subprocess.run([*ff, "-ac", "1", "-ar", "16000", f"{cel}.wav"], check=True)
subprocess.run([*ff, "-vf", f"fps={12 / (ile + 2)},scale=320:-1,tile=4x3", "-frames:v", "1", f"{cel}.jpg"], check=True)
x, r = wczytaj(f"{cel}.wav")
print("Mikrofon kamery usłyszał:", stt((x / max(abs(x).max(), 1e-6) * 0.9, r))[0])
print(f"Nagranie: {cel}.mp4, klatki: {cel}.jpg, pełny log: {cel}.log")
