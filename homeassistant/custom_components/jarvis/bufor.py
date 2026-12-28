"""Dźwięk jednej sesji oczekiwania na „Hey Jarvis”. Wspólny dla HA i zegarka na PC."""

import asyncio
from datetime import datetime
from pathlib import Path
import re
import time

import numpy as np

if __package__:
    from .nauka import SEKRET
else:  # lokalnie.py działa na PC bez biblioteki HA
    from nauka import SEKRET

SEKUNDA = 32_000  # 16 kHz, mono, PCM16
LIMIT = 120 * SEKUNDA
BRAK = "Nie mam wyraźnej wypowiedzi sprzed hasła. Nic nie zapisałem ani nie wysłałem."
OGON = re.compile(r"(?:^|\s+)(?:(?:(?:hej|hey|ej)[, ]*)?(?:jarv|jarw|dżarw)\w*|hej|hey)[.!?,]*$", re.I)


def ucisz(tekst):
    """Przechwyć polecenie przed wysłaniem do modelu, zanim dotrze przerwanie z zegarka."""
    # Whisper potrafi dopisać zdanie z tła przed „Stop.” albo zapisać je cyrylicą.
    if re.search(r"[.!?]\s*(?:stop|стоп)[.!?]*\s*$", tekst, re.I):
        return True
    stop = inne = False
    for slowo in re.findall(r"\w+", tekst.casefold()):
        if slowo in {"stop", "стоп", "cicho", "cisza", "przestań", "przerwij", "zamilcz"}:
            stop = True
        elif slowo in {"jarvis", "jarwis", "dżarwis", "javi", "darby"}:
            if inne:
                stop = False
            inne = False
        elif slowo not in {"hej", "hey", "proszę"}:
            inne = True
    return stop and not inne


def notatka(katalog: Path, tekst: str):
    if not tekst.strip() or SEKRET.search(tekst):
        return BRAK
    try:
        katalog.mkdir(mode=0o700, exist_ok=True)
        plik = katalog / datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f.txt")
        with plik.open("x", encoding="utf-8") as f:
            f.write(tekst + "\n")
    except OSError:
        return "Nie udało mi się zapisać notatki na dysku."
    return "Zapisałem notatkę."


def polecenie(tekst):
    """Zwraca (całe okno, tytuł wątku) albo None. Nie wystarczy samo „zapisz”."""
    tekst = " ".join(re.findall(r"\w+", tekst.lower()))
    fragment = (
        r"(?P<calosc>ostatnie (?:dwie|2) minuty|ostatnie (?:sto dwadzieścia|120) sekund)"
        r"|(?:to )?co (?:(?:przed chwilą|właśnie|przed hasłem) )?(?:mówił[ae]m|powiedział[ae]m)"
        r"|(?:moją |ostatnią )?myśl sprzed hasła"
    )
    poczatek = r"(?:(?:hej |hey )?(?:jarvis|dżarwis) )?(?:proszę )?"
    for wzor in (
        rf"(?P<co>zapisz|zanotuj|zrób notatkę z tego|wyślij|wrzuć) (?:{fragment})"
        r"(?: jako notatkę| w notatce| (?:do wątku|w wątku) (?P<tytul>.+))?",
        rf"(?P<co>zapisz|wyślij|wrzuć) (?:do wątku|w wątku) (?P<tytul>.+?) (?:{fragment})",
    ):
        if m := re.fullmatch(poczatek + wzor, tekst):
            if m["co"] in ("wyślij", "wrzuć") and not m["tytul"]:
                return None
            return bool(m["calosc"]), m["tytul"]
    return None


class Bufor:
    def __init__(self):
        self.pcm = bytearray(LIMIT)
        self.ile = self.od = 0
        self.ostatni = time.monotonic()

    def dodaj(self, dane):
        teraz = time.monotonic()
        if teraz - self.ostatni > 1:
            self.od = self.ile  # znacznik detektora nadal liczy od początku strumienia
            self.pcm = bytearray(LIMIT)
        self.ostatni = teraz
        self.ile += len(dane)
        dane = memoryview(dane)[-LIMIT:]
        start = (self.ile - len(dane)) % LIMIT
        n = min(len(dane), LIMIT - start)
        self.pcm[start:start + n] = dane[:n]
        if n < len(dane):
            self.pcm[:len(dane) - n] = dane[n:]

    def fragmenty(self, wykrycie_ms, calosc):
        """Tylko na żądanie. Wytnij hasło, podziel długą mowę w przerwach."""
        koniec = self.ile if wykrycie_ms is None else min(self.ile, wykrycie_ms * 32)
        n = (koniec - max(self.od, self.ile - LIMIT)) // 320  # ramki po 10 ms
        if n < 160:
            return
        start = (koniec - n * 320) % LIMIT
        widok = memoryview(self.pcm)
        pcm = widok[start:start + n * 320]
        if len(pcm) < n * 320:
            pcm = memoryview(b"".join((pcm, widok[:n * 320 - len(pcm)])))
        # Detektor podaje chwilę rozpoznania, nie początek hasła. Szukamy ciszy przed „Hey”.
        probki = np.frombuffer(pcm, "<i2").reshape(-1, 160)
        poziom = np.maximum(probki.max(axis=1), -probki.min(axis=1).astype(int))
        prog = max(120, np.percentile(poziom, 10) * 2.4)
        glos = poziom > prog
        if glos[:-150].sum() < 15:  # samo „Hey Jarvis” potrafi trwać ponad sekundę
            return
        do = n - 75
        for i in range(n - 48, max(10, n - 170), -1):
            if not glos[i - 10:i].any():
                do = i - 5
                break
        mowa = np.flatnonzero(glos[:do])
        if len(mowa) < 15:
            return
        # Po czterech sekundach ciszy zaczyna się nowa myśl.
        grupy = np.split(mowa, np.flatnonzero(np.diff(mowa) > 400) + 1)
        for grupa in (grupy if calosc else grupy[-1:]):
            if len(grupa) < 15:
                continue
            od = max(0, grupa[0] - 15)
            koniec = min(do, grupa[-1] + 20)
            while koniec - od > 2500:
                cisza = np.convolve(poziom[od + 1800:od + 2500], np.ones(14), "valid")
                granica = od + 1807 + int(cisza.argmin())
                yield bytes(pcm[od * 320:granica * 320])
                od = granica
            yield bytes(pcm[od * 320:koniec * 320])

    async def przepisz(self, wykrycie_ms, calosc, na_tekst):
        teksty = []
        try:
            async with asyncio.timeout(35):
                for pcm in self.fragmenty(wykrycie_ms, calosc):
                    tekst = await na_tekst(pcm)
                    if tekst is None:  # awaria STT, w odróżnieniu od szumu bez słów
                        return ""
                    if tekst.strip():
                        teksty.append(tekst.strip())
        except Exception:
            return ""
        return OGON.sub("", " ".join(teksty)).strip()
