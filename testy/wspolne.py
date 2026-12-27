"""Wspólne dla testów Jarvisa: głos przez usługi na serwerze, API Home Assistant, blokada urządzenia i budżet.

Adresy i nazwy sprzętu są w dane/lokalne.env (wzór: dane.example/).
Stan wspólny dla wszystkich worktree leży w ~/.t3/jarvis-testy, poza repo.
"""
import base64
import contextlib
import hashlib
import json
import os
import pathlib
import re
import shlex
import subprocess
import time
import wave

STAN = pathlib.Path.home() / ".t3/jarvis-testy"
NAGRANIA = STAN / "nagrania"
GLOSY = STAN / "glosy"
LOG = STAN / "zegarek.log"  # pisze go testy/log_zegarka.py
ZYJE = STAN / "zegarek.zyje"
BLOKADA = STAN / "blokada.json"
KOSZTY = STAN / "koszty.jsonl"
GLOWNE_REPO = pathlib.Path(subprocess.run(  # z niego worktree biorą pliki spoza gita
    ["git", "-C", pathlib.Path(__file__).parent, "rev-parse", "--path-format=absolute", "--git-common-dir"],
    capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()).parent
LOKALNE = dict(w.split("=", 1) for w in shlex.split((GLOWNE_REPO / "dane/lokalne.env").read_text("utf-8"), comments=True))
SERWER = LOKALNE["JARVIS_SERWER"]
ZEGAREK = LOKALNE["JARVIS_ZEGAREK"]
ESPHOME = ["uvx", "--python", "3.12", "esphome@2026.12.2"]
AGENT = "conversation.claude_conversation"
BUDZET = 10.0  # USD na wszystkie testy razem
for katalog in (NAGRANIA, GLOSY):
    katalog.mkdir(parents=True, exist_ok=True)


# --- Jarvis jest jeden: wgrywanie i testy na żywo tylko z blokadą ---

def kto_blokuje():
    try:
        b = json.loads(BLOKADA.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return b if b["do"] > time.time() else None


@contextlib.contextmanager
def _po_kolei():
    """mkdir jest niepodzielny, więc blokadę sprawdza i zmienia naraz tylko jeden proces."""
    m = STAN / "blokada.mutex"
    for _ in range(100):
        try:
            m.mkdir()
            break
        except (FileExistsError, PermissionError):
            with contextlib.suppress(OSError):
                if time.time() - m.stat().st_mtime > 10:  # właściciel padł w trakcie
                    m.rmdir()
            time.sleep(0.1)
    else:
        raise SystemExit("Nie mogę sprawdzić blokady Jarvisa.")
    try:
        yield
    finally:
        m.rmdir()


def zajmij(kto, minuty=20):
    """Zajmuje Jarvisa albo rzuca SystemExit. Ten sam właściciel przedłuża swoją blokadę."""
    with _po_kolei():
        b = kto_blokuje()
        if b and b["kto"] != kto:
            raise SystemExit(f"Jarvis zajęty przez „{b['kto']}” jeszcze {(b['do'] - time.time()) / 60:.0f} min. Nie wgrywaj i nie testuj na żywo.")
        do = max(time.time() + minuty * 60, b["do"] if b else 0)
        BLOKADA.write_text(json.dumps({"kto": kto, "do": do}, ensure_ascii=False), "utf-8")


def zwolnij(kto):
    with _po_kolei():
        b = kto_blokuje()
        if b and b["kto"] != kto:
            raise SystemExit(f"To nie twoja blokada, tylko „{b['kto']}”.")
        BLOKADA.unlink(missing_ok=True)


# --- Budżet ---

def wydano():
    if not KOSZTY.exists():
        return 0.0
    return sum(json.loads(w)["usd"] for w in KOSZTY.read_text("utf-8").splitlines() if w.strip())


def dolicz(kto, usd, opis):
    with KOSZTY.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"czas": time.strftime("%F %T"), "kto": kto, "usd": usd, "opis": opis[:80]}, ensure_ascii=False) + "\n")


def sprawdz_budzet():
    if wydano() >= BUDZET:
        raise SystemExit(f"Budżet {BUDZET} USD na testy wyczerpany.")


# --- Home Assistant: token z systemowego magazynu haseł, wywołania przez SSH ---

def ha(sciezka, dane=None, limit=100):
    import keyring

    token = keyring.get_password(LOKALNE["JARVIS_TOKEN_HA"], "agents")
    if not token or not re.fullmatch(r"[A-Za-z0-9._-]+", token):
        raise SystemExit("Brak tokenu Home Assistant w systemowym magazynie haseł.")
    conf = f'header = "Authorization: Bearer {token}"\n'
    if dane is not None:
        conf += 'header = "Content-Type: application/json"\ndata = ' + json.dumps(json.dumps(dane)) + "\n"
    r = subprocess.run(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", SERWER,
                        f"curl -fsS --max-time {limit} -K - http://127.0.0.1:8123/api/{sciezka}"],
                       input=conf.encode(), stdout=subprocess.PIPE, timeout=limit + 10)
    if r.returncode:
        raise RuntimeError(f"HA nie odpowiedział na {sciezka}")
    return json.loads(r.stdout)


# --- Głos ---

ZDALNIE = r'''
import asyncio, base64, json
from wyoming.client import AsyncTcpClient
from wyoming.audio import AudioStart, AudioChunk, AudioStop
from wyoming.tts import Synthesize, SynthesizeVoice
from wyoming.asr import Transcribe, Transcript
from wyoming.wake import Detect, Detection
async def slij(c, d, pauza):
    await c.write_event(AudioStart(16000, 2, 1).event())
    for i in range(0, len(d), 2560):
        await c.write_event(AudioChunk(16000, 2, 1, d[i:i + 2560], timestamp=i // 32).event())
        if pauza: await asyncio.sleep(pauza)
    await c.write_event(AudioStop().event())
async def zrob(z):
    if z['co'] == 'tts':
        async with AsyncTcpClient('wilga', 10210) as c:
            await c.write_event(Synthesize(text=z['tekst'], voice=SynthesizeVoice(name=z['glos'])).event())
            b, rate = b'', 24000
            while (e := await c.read_event()) is not None:
                if AudioChunk.is_type(e.type): k = AudioChunk.from_event(e); b += k.audio; rate = k.rate
                elif AudioStop.is_type(e.type) or e.type == 'error': break
        return {'rate': rate, 'pcm': base64.b64encode(b).decode()}
    d = base64.b64decode(z['pcm'])
    if z['co'] == 'stt':
        async with AsyncTcpClient('whisper', 10300) as c:
            await c.write_event(Transcribe(language='pl').event()); await slij(c, d, 0)
            while (e := await c.read_event()) is not None:
                if Transcript.is_type(e.type): return Transcript.from_event(e).text
    async with AsyncTcpClient('openwakeword', 10400) as c:
        await c.write_event(Detect(names=['hey_jarvis']).event()); await slij(c, d, .004); out = []
        try:
            while (e := await asyncio.wait_for(c.read_event(), 3)) is not None:
                if Detection.is_type(e.type): out.append(Detection.from_event(e).timestamp)
        except asyncio.TimeoutError: pass
        return out
async def main(): print(json.dumps([await zrob(z) for z in ZADANIA]))
ZADANIA = json.loads(base64.b64decode(DANE)); asyncio.run(main())
'''


def _zdalnie(zadania):
    src = f"DANE={base64.b64encode(json.dumps(zadania).encode()).decode()!r}\n" + ZDALNIE
    gdzie = [] if os.environ.get("JARVIS_GLOS") == "lokalnie" else ["ssh", "-T", "-o", "BatchMode=yes", SERWER]
    r = subprocess.run([*gdzie, "docker", "exec", "-i", "wyoming-wilga", "python", "-"],
                       input=src.encode(), stdout=subprocess.PIPE, check=True, timeout=90)
    return json.loads(r.stdout)


def probkuj(x, a, b):
    import numpy as np

    if a == b:
        return x
    n = int(len(x) * b / a)
    return np.interp(np.arange(n) * a / b, np.arange(len(x)), x)


def zapisz(sciezka, x, rate):
    import numpy as np

    with wave.open(str(sciezka), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def wczytaj(sciezka):
    import numpy as np

    with wave.open(str(sciezka)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, w.getnchannels()).mean(1) / 32767, w.getframerate()


def glosnik():
    """Głośnik JARVIS_GLOSNIK z dane/lokalne.env albo domyślny. Ten w ekranie HDMI znika, gdy ekran śpi, więc najpierw go budzi (tylko Windows)."""
    import ctypes

    import sounddevice as sd

    ctypes.windll.kernel32.SetThreadExecutionState(0x80000003)  # nie zasypiaj, dopóki działa ten wątek
    for krok in (1, -1):
        ctypes.windll.user32.mouse_event(1, krok, 0, 0, 0)
    time.sleep(4)  # tyle Windows potrzebuje, żeby głośnik wrócił i znów był domyślny
    sd._terminate()  # sounddevice pamięta listę urządzeń ze startu
    sd._initialize()
    nr, api = next((i, h) for i, h in enumerate(sd.query_hostapis()) if "WASAPI" in h["name"])
    if not (nazwa := LOKALNE.get("JARVIS_GLOSNIK")):
        return api["default_output_device"]
    for i, d in enumerate(sd.query_devices()):
        if d["hostapi"] == nr and d["max_output_channels"] and nazwa in d["name"]:
            return i
    raise SystemExit(f"Nie widzę głośnika „{nazwa}”. Czy ekran jest włączony?")


def tts(pary):
    """[(tekst, głos)] -> [plik wav]. Głosy: tomasz, jerzy, kuba, marta, dorota, zosia, nela."""
    import numpy as np

    pliki = [GLOSY / f"{g}_{hashlib.md5(t.encode()).hexdigest()[:8]}.wav" for t, g in pary]
    brak = {p: (t, g) for (t, g), p in zip(pary, pliki) if not p.exists()}
    if brak:
        for p, r in zip(brak, _zdalnie([{"co": "tts", "tekst": t, "glos": g} for t, g in brak.values()])):
            zapisz(p, np.frombuffer(base64.b64decode(r["pcm"]), "<i2") / 32767, r["rate"])
    return pliki


def _pcm16k(x, rate):
    import numpy as np

    return base64.b64encode((np.clip(probkuj(x, rate, 16000), -1, 1) * 32767).astype("<i2").tobytes()).decode()


def stt(*nagrania):
    """(x, rate)... -> [tekst]"""
    return _zdalnie([{"co": "stt", "pcm": _pcm16k(x, r)} for x, r in nagrania])


def haslo(*nagrania):
    """(x, rate)... -> [[czas wykrycia w ms]], z sekundą ciszy przed i po"""
    import numpy as np

    return _zdalnie([{"co": "haslo", "pcm": _pcm16k(np.concatenate([np.zeros(r), x, np.zeros(r)]), r)} for x, r in nagrania])


@contextlib.contextmanager
def jarvis_cicho(poziom):
    """Na czas testu ścisza głos Jarvisa, a potem wraca do poprzedniej głośności."""
    bylo = ha("states/media_player.jarvis")["attributes"].get("volume_level", 0.8)
    ustaw = lambda x: ha("services/media_player/volume_set", {"entity_id": "media_player.jarvis", "volume_level": x})
    try:
        ustaw(poziom)
        yield
    finally:
        ustaw(bylo)
