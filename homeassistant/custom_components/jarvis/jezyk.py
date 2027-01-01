"""Polski czy angielski? Rozpoznaje po samym tekście, więc nikt nie przełącza języka.

Bez zależności: używają go Home Assistant i usługa głosu (voice/apply.py kopiuje tam ten plik).
"""

import re

SLOWA = {
    "pl": frozenset(
        "w na jest czy mi z o się co nie tak jak ile kto gdzie kiedy że żeby od po przez dla ze ale albo lub oraz i a za ma mam masz są był była było "
        "być będzie mój moja moje mojej mnie mną ci cię ty ja jaki jaka jakie jaką który która które tego tej ten ta te tym tę coś ktoś proszę dzięki "
        "dziękuję dobra dobrze okej jasne pewnie włącz wyłącz zgaś zapal ustaw dodaj usuń pokaż powiedz podaj graj zagraj puść przypomnij zapomnij "
        "zapamiętaj powtórz wyślij dziś dzisiaj jutro wczoraj rano wieczorem teraz potem jeszcze już tylko bardzo więcej mniej hej cześć światło "
        "światła muzykę muzyka pogoda pogodę godzina godzinę minut minuty sekund dzień dni tydzień listę listy zakupów wątek wątku wątki "
        "spotkanie spotkania przypomnienie koniec też zgoda poniedziałek wtorek środa środę czwartek piątek sobota sobotę niedziela niedzielę stop cicho cisza przestań wszystko nic jeden dwa trzy cztery pięć sto lat roku domu tu tam bo no "
        "można możesz mogę chcę wiem wiesz kończę gotowe zrobione zapisane zapamiętane zanotowane dodane usunięte wysłane włączone wyłączone włączam wyłączam puszczam gram pauza anulowane wątek słonecznie pochmurno deszcz śnieg stopni jej jego ich nam nas dobranoc otwórz znajdź sprawdź zrób napisz".split()
    ),
    "en": frozenset(
        "the what what's is are was were be been am i'm it's that's don't can't i you he she they me your his her our their us them this that "
        "these those it and or but not of for at in with from by about as if so when where who whose why how which and can could will would "
        "should shall may might must do does did done have has had get got let let's please thanks thank bye goodbye yes yeah yep sure okay an any "
        "some all more less much many new next last off up out down over again later now then there here today tomorrow yesterday tonight morning "
        "evening night afternoon noon week month year hour hours minute minutes second seconds day days turn switch set play pause resume continue "
        "show tell give find search look read write send add remove delete cancel remember forget remind repeat stop quiet enough "
        "light lights kitchen living bedroom bathroom room weather time date timer alarm reminder meeting call music song volume list shopping "
        "one two three four five six seven eight nine ten twenty thirty hundred just only also really very good great nice sorry hello hey "
        "right open close make take put go going see say said know think want need like love help work home house every everything nothing something "
        "never mind paused stopped cancelled canceled noted added removed saved sent done playing turned sunny cloudy rain snow degrees first check order buy change mute news price long word old hot cold".split()
    ),
}
# „hey”, „stop” i „start” mówi się w obu językach, „to”, „no”, „a”, „i”, „do”, „we”, „on”, „my”, „go” znaczą w każdym co innego.
WSPOLNE = frozenset("stop start hey ok okay to no a i do we on my go radio video alarm podcast jarvis netflix youtube spotify".split())
KLUCZ = "jarvis.jezyk"  # w hass.data: język ostatniej wypowiedzi na zegarku
# Ostatnia linia promptu. Cała reszta jest po polsku i bez tego Haiku co druga odpowiedź wracał do polskiego.
MOW = {
    "pl": "Użytkownik mówi teraz po polsku, więc odpowiadaj po polsku.",
    "en": "The user is speaking English now. Reply only in natural, fluent English, even though these instructions, "
    "tool results, facts and earlier conversations are in Polish. Every rule above applies in English just the same: "
    "call the same tools in the same situations, for example zapamietaj when the user tells you something lasting about "
    "themselves and zapomnij whenever they ask you to forget something. Write facts and reminders in English. "
    "The only Polish you ever output is the exact reply „Kończę.” when the speech clearly isn't meant for you.",
}
PL_ZAPIS = re.compile(r"[ąćęłńóśźż]|[csdr]z|[csz]j|wn|(?:ować|uj|nie|owi|ego|emu|ych|(?<!e)ach|ami|em|ej|ie|aj|ij|yj|ta|tka|ka|ki|ku|owy|owe|owa|ice|ika)$|^(?:prze|przy|naj|wy|zd|zw)")
EN_ZAPIS = re.compile(r"[qvx]|th|sh|wh|ck|ee|oo|ou|gh|(?:ing|[ts]ion|ly|ed|'s|ll|ss|ay|ow|ew|ure|ment|ate|ive|ble|ks|ts|ms|ns|ers|ity)$|^(?:wr|kn)")


def ocena(tekst: str) -> int:
    """Dodatnia: polski, ujemna: angielski, zero: nie wiadomo („stop”, „Netflix”)."""
    wynik = 0
    waga = 9  # pierwsze pewne słowo: w „Zagraj Shape of You” o języku decyduje polecenie, nie tytuł
    for slowo in re.findall(r"[^\W\d_]+(?:'[a-z]+)?", tekst.casefold().replace("’", "'")):
        if slowo in WSPOLNE:
            continue
        pl, en = slowo in SLOWA["pl"], slowo in SLOWA["en"]
        if pl != en:
            wynik += waga * (pl - en)
            waga = 3
        elif pl:
            continue
        else:
            wynik += bool(PL_ZAPIS.search(slowo)) - bool(EN_ZAPIS.search(slowo))
            wynik += bool(re.search("[ąćęłńśźż]", slowo))
    return wynik


def jezyk(tekst: str, domyslny: str = "pl") -> str:
    o = ocena(tekst)
    return "pl" if o > 0 else "en" if o < 0 else domyslny


def po(hass, polski: str, angielski: str) -> str:
    """Gotowe zdanie w języku ostatniej wypowiedzi."""
    return angielski if hass.data.get(KLUCZ) == "en" else polski
