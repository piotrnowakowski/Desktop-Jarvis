"""Uruchom: python testy/test_jezyk.py. Bez Home Assistanta i bez sieci."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "homeassistant/custom_components/jarvis"))
from jezyk import jezyk  # noqa: E402

for tekst in ("Tak.", "Która godzina?", "Zgaś światło w kuchni", "Dodaj mleko do listy", "Dalej", "Zagraj Taylor Swift",
              "Wątek „Fix login bug” ma nową odpowiedź.", "Buty Brooks Ghost za 649 złotych.", "Dobranoc", "Kończę.",
              "We wtorek.", "A we środę?", "My też", "Zagraj Shape of You", "Puść Me at the zoo z kanału Jawed", "Zgoda",
              "Zatrzymaj go", "Odwołałem go.", "Odpal go, gdy tamten skończy"):
    assert jezyk(tekst, "en") == "pl", tekst
for tekst in ("Yes.", "What time is it?", "Turn off the kitchen light", "Add milk to my list", "Continue", "Play Dawid Podsiadło",
              "The thread “Popraw logowanie” has a new reply.", "Timer’s up.", "Goodnight", "I’ve remembered that.",
              "Ten minute timer", "We are out of milk", "Start a new thread", "On Monday", "Where are my keys?",
              "Send what I just said to the thread Zielony rower", "Play Ona tańczy dla mnie",
              "Go to the next song", "Let it go"):
    assert jezyk(tekst, "pl") == "en", tekst
for tekst in ("Stop, Jarvis!", "Okay.", "No.", "Netflix", "", "Start, Jarvis.", "A on?"):  # w obu językach brzmią tak samo
    assert (jezyk(tekst, "pl"), jezyk(tekst, "en")) == ("pl", "en"), tekst
print("OK język")
