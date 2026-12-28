# /// script
# requires-python = ">=3.11"
# dependencies = ["ziglang"]
# ///
"""Sprawdza na komputerze obróbkę tekstu z zegarka (esphome/text.h): uv run --script testy/test_tekst.py"""
import pathlib
import subprocess
import sys
import tempfile

PROGRAM = r"""
#undef NDEBUG
#include <cassert>
#include "text.h"
int main() {
  for (const char *t : {"Stop.", "stop", "Hej Jarvis, stop!", "Cicho.", "Jarvis! Przestań.",
                        "Jarvis, stop! Stop, Jarvis!", "STOP, STOP!", "Stop Jarvis", "Jarwis stop.",
                        "Hey Jarvis. Stop! Proszę, przestań.", "Javi stop.", "Darby Stop.",
                        "what we just discussed earlier. Javi stop.", "Musisz być cicho. Stop.",
                        "Стоп.", "Jarvis, стоп!", "Ktoś rozmawia! Stop."}) assert(only_quiet(t));
  for (const char *t : {"", "Jarvis", "Hej Jarvis!", "Stop, a która godzina?", "Ile stopni?",
                        "Jarvis, powiedz coś", "Stopni", "Nie mów stop", "Stop muzyki", "Podaj przykład. Nie mów stop.",
                        "Jest późno. Stop muzyki.", "Która godzina? Stop, jeszcze coś."}) assert(!only_quiet(t));
  // Tak ucina ESPHome: 497 bajtów i trzy kropki, tu w środku „ą” i „…”.
  auto cut = [](std::string t) { t.resize(497); return t + "..."; };
  const std::string a(496, 'a'), b(495, 'a');
  assert(whole_letters(cut(a + "ąb")) == a + "...");
  assert(whole_letters(cut(b + "…b")) == b + "...");
  assert(whole_letters(cut(b + "ąb")) == b + "ą...");
  assert(whole_letters(cut(a + "bb")) == a + "b...");
  assert(whole_letters("krótki ą") == "krótki ą");
}
"""
with tempfile.TemporaryDirectory() as t:
    t = pathlib.Path(t)
    (t / "p.cpp").write_text(PROGRAM, "utf-8")
    subprocess.run([sys.executable, "-m", "ziglang", "c++", "-I", pathlib.Path(__file__).parents[1] / "esphome", t / "p.cpp", "-o", t / "p.exe"], check=True)
    subprocess.run([t / "p.exe"], check=True)
print("OK")
