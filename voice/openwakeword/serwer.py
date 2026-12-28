"""Zmiana czułości w trwającym nasłuchu bez restartu i utraty bufora."""

import argparse
from functools import partial
import logging
from pathlib import Path
import sys
import time

from wyoming_openwakeword import __main__ as serwer

SPOTKANIE = Path("/run/jarvis/spotkanie")


class Detektor(serwer.OpenWakeWordEventHandler):
    def __init__(self, spotkanie, threshold, *args, **kwargs):
        super().__init__(threshold, *args, **kwargs)
        self.spotkanie = spotkanie
        self.zwykly = threshold
        self.sprawdz_po = 0.0

    async def handle_event(self, event):
        teraz = time.monotonic()
        if teraz >= self.sprawdz_po:
            prog = self.spotkanie if SPOTKANIE.is_file() else self.zwykly
            if prog != self.threshold or not self.sprawdz_po:
                logging.info("Próg hasła: %s", prog)
            self.threshold = prog
            self.sprawdz_po = teraz + 0.25
        return await super().handle_event(event)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--meeting-threshold", type=float, default=0.47)
    opcje, sys.argv[1:] = parser.parse_known_args()
    serwer.OpenWakeWordEventHandler = partial(Detektor, opcje.meeting_threshold)
    serwer.run()
