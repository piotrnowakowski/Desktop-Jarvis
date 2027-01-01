"""„Hey Jarvis” i tylko „Hey Jarvis”: drugi test po modelu, „Stop, Jarvis” w trakcie mowy i zmiana czułości bez restartu."""

import argparse
from functools import partial
import logging
from pathlib import Path
import sys
import time

import numpy as np
from wyoming.wake import Detect, Detection
from wyoming_openwakeword import __main__ as serwer

SPOTKANIE = Path("/run/jarvis/spotkanie")
MOWI = "mowi"  # znacznik obok SPOTKANIE: Jarvis właśnie coś odtwarza
# Ślad modelu, bez którego profil nie budzi, i niższy próg profilu na czas mowy Jarvisa. Dobrane w testy/przerywanie.py.
SLAD, SLAD_RAMEK, SLAD_PROFILU = 0.003, 6, -3.0


def wczytaj_profil(plik):
    try:
        profil = np.load(plik, allow_pickle=False)
        if (not isinstance(profil, np.ndarray) or profil.shape != (16 * 96 + 1,)
                or profil.dtype != np.float32 or not np.isfinite(profil).all() or not profil[:-1].any()):
            raise ValueError("Niepoprawny profil hey_jarvis")
        return profil
    except FileNotFoundError:
        return None
    except (OSError, ValueError, EOFError):
        logging.exception("Pomijam profil hasła")
        return None


PROFIL = wczytaj_profil(SPOTKANIE.with_name("hej_jarvis.npy"))
# Model hey_jarvis reaguje też na samo „Jarvis”. Sześć małych sieci na tych samych ramkach rozróżniają, co naprawdę padło.
# Uczone na głosach syntetycznych i publicznych nagraniach (testy/haslo_ucz.py), bez nagrań domowników.
SIEC = dict(np.load(Path(__file__).with_name("haslo.npz"), allow_pickle=False))
HEJ, STOP, START = 1, 2, 3
# Dobrane w testy/przerywanie.py. MOWI: w trakcie mowy Jarvisa; echo zniekształca hasło, więc test tylko odsiewa samo „Jarvis”.
PEWNOSC, PEWNOSC_PROFILU, PEWNOSC_SPOTKANIE, PEWNOSC_STOP = 0.1, 0.02, 0.5, 0.55
PEWNOSC_MOWI, PEWNOSC_MOWI_PROFILU = 0.02, 0.003
CZEKA = 3  # ramek: tyle test bywa spóźniony za modelem


def co_padlo(okno):
    """Średnie prawdopodobieństwa: coś innego, „Hey Jarvis”, „Stop, Jarvis”, „Start, Jarvis”."""
    x = ((okno - SIEC["srednia"]) / SIEC["skala"])[None, None]  # sieć x 1 x cechy
    x = np.maximum(x @ SIEC["w0"] + SIEC["b0"][:, None], 0) @ SIEC["w1"] + SIEC["b1"][:, None]
    x = np.exp(x - x.max(-1, keepdims=True))
    return (x / x.sum(-1, keepdims=True)).mean((0, 1))


class ZProfilem:
    """Decyduje na tych samych 16 ramkach co model hey_jarvis. Oddaje 1.0, gdy Jarvis ma się obudzić."""

    def __init__(self, model):
        self.model = model
        self.aktywny = False  # profil domowników; na spotkaniu wyłączony
        self.mowi = False
        self.prog = 0.45
        self.p = self.wynik = 0.0  # do logu wybudzenia
        self.test = np.zeros(4)
        self.rozkaz = False  # ostatnio obudziło „Stop, Jarvis” albo „Start, Jarvis”, nie „Hey Jarvis”
        self.slad, self.czeka, self.komenda = 0, -1, 0

    def reset(self):
        self.slad, self.czeka, self.komenda = 0, -1, 0
        self.model.reset()

    def process_streaming(self, features):
        for self.p in self.model.process_streaming(features):
            okno = self.model.embeddings[-16:].reshape(-1)
            self.wynik = float(okno @ PROFIL[:-1] - PROFIL[-1]) if PROFIL is not None else -np.inf
            self.test = co_padlo(okno)
            yield float(self.budzi())

    def budzi(self):
        # Po odjęciu echa szczyt profilu bywa do 5 ramek (400 ms) później niż szczyt modelu.
        self.slad = SLAD_RAMEK if self.p > SLAD else max(0, self.slad - 1)
        prog = SLAD_PROFILU if self.mowi and self.slad else 0
        # W ciszy sam profil budził przy filmach i rozmowach, więc model też musi coś usłyszeć.
        domownik = self.aktywny and (self.slad or self.mowi) and self.wynik > prog
        # Jedna ramka bywa przypadkiem, a całe „Stop, Jarvis” to kilka z rzędu.
        # „Stop” i „Start” brzmią w pokoju tak samo. Gdy Jarvis mówi, sens ma „Stop”, a w ciszy HA budzi się dopiero,
        # gdy „Start, Jarvis” jest w transkrypcji.
        komenda = self.aktywny and self.test[STOP] + self.test[START] > PEWNOSC_STOP
        self.komenda = self.komenda + 1 if komenda else 0
        self.czeka = CZEKA if self.p > self.prog else self.czeka - 1
        self.rozkaz = self.komenda == 2
        if self.rozkaz:
            return True
        profilu, modelu = PEWNOSC_PROFILU, PEWNOSC if self.aktywny else PEWNOSC_SPOTKANIE
        if self.mowi:
            profilu, modelu = PEWNOSC_MOWI_PROFILU, PEWNOSC_MOWI
        return domownik and self.test[HEJ] > profilu or self.czeka >= 0 and self.test[HEJ] > modelu


class Detektor(serwer.OpenWakeWordEventHandler):
    def __init__(self, spotkanie, mowi, threshold, *args, **kwargs):
        super().__init__(threshold, *args, **kwargs)
        self.spotkanie = spotkanie
        self.przy_mowie = mowi
        self.zwykly = threshold
        self.sprawdz_po = 0.0
        self.na_spotkaniu = True
        self.mowi = False

    async def handle_event(self, event):
        teraz = time.monotonic()
        if teraz >= self.sprawdz_po:
            self.na_spotkaniu = SPOTKANIE.is_file()
            self.mowi = not self.na_spotkaniu and SPOTKANIE.with_name(MOWI).is_file()
            prog = self.spotkanie if self.na_spotkaniu else self.przy_mowie if self.mowi else self.zwykly
            if prog != self.threshold or not self.sprawdz_po:
                logging.info("Próg hasła: %s", prog)
            self.threshold = prog
            self.sprawdz_po = teraz + 0.25
            self.ustaw()
        wynik = await super().handle_event(event)
        if Detect.is_type(event.type) and (d := self.detectors.get("hey_jarvis")):
            if not isinstance(d.oww_model, ZProfilem) and d.oww_model.input_windows == 16:
                d.oww_model = ZProfilem(d.oww_model)
                self.ustaw()
                logging.info("Drugi test hasła działa%s", "" if PROFIL is None else ", profil domowników też")
        return wynik

    def ustaw(self):
        if (d := self.detectors.get("hey_jarvis")) and isinstance(d.oww_model, ZProfilem):
            d.oww_model.aktywny = not self.na_spotkaniu
            d.oww_model.mowi, d.oww_model.prog = self.mowi, self.threshold

    async def write_event(self, event):
        if Detection.is_type(event.type) and (d := self.detectors.get("hey_jarvis")):
            if isinstance(d.oww_model, ZProfilem):
                if d.oww_model.rozkaz and event.data.get("timestamp") is not None:
                    # HA odrzuca obcą nazwę hasła, a czas ma zawsze pełne 10 ms. Jedynka na końcu znaczy: to „Stop” albo „Start”.
                    event.data["timestamp"] += 1
                logging.info("Wybudzenie: model %.5f (próg %s), profil %+.2f (%s%s), test hey %.2f stop %.2f start %.2f", d.oww_model.p,
                             self.threshold, d.oww_model.wynik, "włączony" if d.oww_model.aktywny else "wyłączony",
                             ", Jarvis mówi" if d.oww_model.mowi else "", *d.oww_model.test[1:])
        await super().write_event(event)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--meeting-threshold", type=float, default=0.47)
    parser.add_argument("--speaking-threshold", type=float, default=0.2)
    opcje, sys.argv[1:] = parser.parse_known_args()
    serwer.OpenWakeWordEventHandler = partial(Detektor, opcje.meeting_threshold, opcje.speaking_threshold)
    serwer.run()
