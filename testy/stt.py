# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "scipy", "pyarrow", "soundfile"]
# ///
"""Porównuje obie usługi mowy na tekst na serwerze: Cohere i zapasowy Fluid.

    uv run --script testy/stt.py [ILE]           # 200 nagrań Speech-MASSIVE; błędy słów
    uv run --script testy/stt.py [ILE] --czas    # w tempie mówienia; czekanie od końca polecenia w HA do tekstu

Polecenia nagrali rodowici Polacy (Speech-MASSIVE, CC BY-NC-SA 4.0); ok. 350 MB pobiera się raz do ~/.t3/jarvis-testy.
Krótkie słowa („tak”, „stop”) czyta Wilga. Klip kończy się jak w HA: 1,5 s po ostatniej mowie.
"""
import base64
import io
import json
import random
import re
import statistics
import subprocess
import sys
import urllib.request

import numpy as np
import pyarrow.parquet as pq
import soundfile as sf
from scipy.signal import resample_poly

from wspolne import SERWER, STAN, tts, wczytaj

ZBIOR = "https://huggingface.co/datasets/FBK-MT/Speech-MASSIVE/resolve/main/pl-PL/validation-00000-of-00002.parquet"
KROTKIE = ["Tak.", "Nie.", "Stop.", "Dzięki.", "Tak, wyślij.", "Powtórz.", "Która godzina?", "Włącz światło.",
           "Zgaś światło w kuchni.", "Zapomnij o tym."]
sys.stdout.reconfigure(encoding="utf-8")
CZAS = "--czas" in sys.argv
ILE = next((int(a) for a in sys.argv[1:] if a.isdigit()), 30 if CZAS else 200)
ZDALNIE = r'''
import asyncio, base64, json, sys, time
import numpy as np
from pymicro_vad import MicroVad
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
F = dict(rate=16000, width=2, channels=1)
def jak_ha(b):
    """Utnij 1,5 s po ostatniej mowie, a brakującą ciszę dopełnij szumem tła nagrania."""
    x = np.frombuffer(b, "<i2"); x = x[:len(x) // 160 * 160]; v = MicroVad()
    r = np.sqrt((x[:len(x) // 1600 * 1600].reshape(-1, 1600).astype(float) ** 2).mean(1)).min() + 1
    x = np.concatenate([x, np.random.default_rng(0).normal(0, r, 32000).astype("<i2")])
    mowa = [i for i in range(len(x) // 160) if v.process_10ms(x[i * 160:(i + 1) * 160].tobytes()) > .5]
    return x[:((mowa[-1] + 151) if mowa else len(x) // 160) * 160].tobytes()
async def zapytaj(host, port, d):
    async with AsyncTcpClient(host, port) as c:
        await c.write_event(Transcribe(language="pl").event()); await c.write_event(AudioStart(**F).event())
        t = time.perf_counter()
        for i in range(0, len(d), 1024):
            await c.write_event(AudioChunk(audio=d[i:i + 1024], **F).event())
            if CZAS: await asyncio.sleep(max(0, t + (i + 1024) / 32000 - time.perf_counter()))
        await c.write_event(AudioStop().event()); t = time.perf_counter()
        while (e := await c.read_event()) is not None:
            if Transcript.is_type(e.type): return Transcript.from_event(e).text, time.perf_counter() - t
    raise SystemExit(f"{host} nie odpowiedział")
async def main():
    for b in json.loads(base64.b64decode(DANE)):
        d = jak_ha(base64.b64decode(b)); w = [("cohere", 10310, d), ("whisper", 10300, d)]
        # W tempie mówienia obie słuchają naraz; Cohere liczy na karcie, zanim Fluid zacznie na procesorze.
        print(json.dumps(await asyncio.gather(*(zapytaj(*k) for k in w)) if CZAS else [await zapytaj(*k) for k in w]), flush=True)
asyncio.run(main())
'''


def nagrania():
    plik = STAN / "speech-massive-pl.parquet"
    if not plik.exists():
        urllib.request.urlretrieve(ZBIOR, plik.with_suffix(".tmp"))
        plik.with_suffix(".tmp").replace(plik)
    wiersze = [w for w in pq.read_table(plik).to_pylist()
               if str(w["is_validated"]) == "True" and w["speaker_first_language"] == "Polish"]
    random.Random(7).shuffle(wiersze)
    osoby = {}
    for w in wiersze:
        x, rate = sf.read(io.BytesIO(w["audio"]["bytes"]))
        if osoby.get(w["speaker_id"], 0) < 6 and 1 <= len(x) / rate <= 12 and np.sqrt((x**2).mean()) >= 1e-3:
            osoby[w["speaker_id"]] = osoby.get(w["speaker_id"], 0) + 1
            yield w["utt"], x, rate


def pcm(x, rate):
    dzielnik = np.gcd(rate, 16000)
    x = resample_poly(x, 16000 // dzielnik, rate // dzielnik)
    return base64.b64encode((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()).decode()


def slowa(tekst):
    return re.sub(r"[^\w\s]", " ", tekst.lower().replace("-", " ")).split()


def bledy(a, b):
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        ukos, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            ukos, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, ukos + (x != y))
    return d[-1]


assert bledy("a b c".split(), "a x c d".split()) == 2
klipy = [k for k, _ in zip(nagrania(), range(ILE))]
krotkie = [] if CZAS else [(t, *wczytaj(p)) for t in KROTKIE for p in tts([(t, "marta"), (t, "tomasz")])]
dane = base64.b64encode(json.dumps([pcm(x, r) for _, x, r in klipy + krotkie]).encode()).decode()
r = subprocess.run(["ssh", "-T", "-o", "BatchMode=yes", SERWER, "docker", "exec", "-i", "wyoming-cohere", "python", "-"],
                   input=f"CZAS = {CZAS}\nDANE = {dane!r}\n{ZDALNIE}".encode(), stdout=subprocess.PIPE, check=True)
wyniki = [json.loads(w) for w in r.stdout.decode().splitlines()]
assert len(wyniki) == len(klipy + krotkie)
if CZAS:
    for i, nazwa in enumerate(("Cohere", "Fluid")):
        c = sorted(w[i][1] for w in wyniki)
        print(f"{nazwa:7} czekanie: mediana {statistics.median(c):.2f} s, p95 {c[int(.95 * len(c))]:.2f} s, najdłużej {c[-1]:.2f} s")
    sys.exit()
for zbior, od, do in (("polecenia", 0, len(klipy)), ("krótkie", len(klipy), None)):
    # Liczby cyframi i słowami to ten sam wynik, więc takie nagrania nie liczą się nikomu.
    pary = [(k[0], w) for k, w in zip((klipy + krotkie)[od:do], wyniki[od:do]) if not re.search(r"\d", w[0][0] + w[1][0])]
    for i, nazwa in enumerate(("Cohere", "Fluid")):
        b = [bledy(slowa(ref), slowa(w[i][0])) for ref, w in pary]
        print(f"{zbior:9} {nazwa:7} n={len(b)} błędne słowa {100 * sum(b) / sum(len(slowa(ref)) for ref, _ in pary):.1f}%, "
              f"bez błędu {100 * b.count(0) / len(b):.0f}%")
for (ref, *_), w in zip(krotkie, wyniki[len(klipy):]):
    if any(slowa(t) != slowa(ref) for t, _ in w):
        print(f"  {ref} -> Cohere: {w[0][0]!r}, Fluid: {w[1][0]!r}")
