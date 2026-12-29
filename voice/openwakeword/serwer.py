"""Zmiana czułości w trwającym nasłuchu bez restartu i utraty bufora."""

import argparse
from functools import partial
import logging
from pathlib import Path
import sys
import time

import numpy as np
from wyoming.wake import Detect
from wyoming_openwakeword import __main__ as serwer

SPOTKANIE = Path("/run/jarvis/spotkanie")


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


class ZProfilem:
    """Dodatkowy test na tych samych 16 ramkach co model hey_jarvis."""

    def __init__(self, model):
        self.model = model
        self.aktywny = False

    def reset(self):
        self.model.reset()

    def process_streaming(self, features):
        for p in self.model.process_streaming(features):
            # Po usunięciu echa w trakcie odpowiedzi nawet pełne hasło miewa wynik 0,00004.
            if self.aktywny and p > 0.00002:
                x = self.model.embeddings[-16:].reshape(-1)
                if x @ PROFIL[:-1] > PROFIL[-1]:
                    p = 1.0
            yield p


class Detektor(serwer.OpenWakeWordEventHandler):
    def __init__(self, spotkanie, threshold, *args, **kwargs):
        super().__init__(threshold, *args, **kwargs)
        self.spotkanie = spotkanie
        self.zwykly = threshold
        self.sprawdz_po = 0.0
        self.na_spotkaniu = True

    async def handle_event(self, event):
        teraz = time.monotonic()
        if teraz >= self.sprawdz_po:
            self.na_spotkaniu = SPOTKANIE.is_file()
            prog = self.spotkanie if self.na_spotkaniu else self.zwykly
            if (d := self.detectors.get("hey_jarvis")) and isinstance(d.oww_model, ZProfilem):
                d.oww_model.aktywny = not self.na_spotkaniu
            if prog != self.threshold or not self.sprawdz_po:
                logging.info("Próg hasła: %s", prog)
            self.threshold = prog
            self.sprawdz_po = teraz + 0.25
        wynik = await super().handle_event(event)
        if PROFIL is not None and Detect.is_type(event.type) and (d := self.detectors.get("hey_jarvis")):
            if not isinstance(d.oww_model, ZProfilem) and d.oww_model.input_windows == 16:
                d.oww_model = ZProfilem(d.oww_model)
                d.oww_model.aktywny = not self.na_spotkaniu
                logging.info("Załadowano dodatkowy profil hey_jarvis")
        return wynik


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--meeting-threshold", type=float, default=0.47)
    opcje, sys.argv[1:] = parser.parse_known_args()
    serwer.OpenWakeWordEventHandler = partial(Detektor, opcje.meeting_threshold)
    serwer.run()
