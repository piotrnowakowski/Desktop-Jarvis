"""W obrazie HA, bez urządzeń, głośnika, sieci ani płatnego modelu. PYTHONPATH=/repo/homeassistant."""

import asyncio
import copy
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import wave

from custom_components.jarvis import bufor, mysl, nauka, t3
from homeassistant.core import State
from homeassistant.exceptions import TemplateError
from homeassistant.components import stt, wake_word
from homeassistant.helpers import llm

PROSBA = "Zapisz to, co przed chwilą mówiłem."
WATEK = "Wyślij do wątku Zielony Rower to, co przed chwilą powiedziałam."
SZUM = b"\x10\x00" * 16000
mysl.async_at_started = Mock()  # wczytanie zdań HA wymaga działającego Home Assistanta
mysl.async_call_later = Mock()
GLOS = b"\x11\x12" * 16000
HASLO = b"\x11\x22" * 16000
TEKST = "Odebrać zielony rower z serwisu."


async def przerywanie(hass, host, katalog):
    """„Stop, Jarvis” bez „Hey” ucisza odpowiedź, a „Start, Jarvis” kończy ją od przerwanego zdania."""
    for tekst in ("Start, Jarvis.", "Continue!", "Hey Jarvis, go on.", "Mów dalej", "Keep going, please", "Kontynuuj, Jarvis."):
        assert bufor.wznow(tekst), tekst
    for tekst in ("Start the timer", "Hey Jarvis.", "Dalej w prawo", "Stop, Jarvis", "Continue the song"):
        assert not bufor.wznow(tekst), tekst
    odp = "Pierwsze zdanie ma trochę słów. Drugie jest w połowie. Trzecie czeka."
    assert bufor.reszta(odp, 1) == odp and bufor.reszta(odp, 3.5).startswith("Drugie") and bufor.reszta(odp, 99) == "Trzecie czeka."

    host.device_id, host.start_stage = "zegarek", mysl.run.PipelineStage.WAKE_WORD
    gracz = State("media_player.jarvis", "playing", last_changed=mysl.dt_util.utcnow() - timedelta(seconds=3.5))

    async def rozmowa(uslyszane, gra, po_wybudzeniu="Która godzina?", ms=3000):
        """Jedno wybudzenie: co STT słyszy w miejscu hasła i co po nim. Oddaje odpowiedź i czy czekał na polecenie."""
        hass.states.get = lambda _: gracz if gra else None
        potok = mysl.run._create_pipeline_processor(host)
        dzwieki = []

        async def dzwiek():
            for i in range(300):
                yield SimpleNamespace(audio=bytes([i % 256, 0]) * 160, timestamp_ms=i * 10, speech_probability=0)

        async def wykryj(stream, nazwa):
            if not (ramek := len([x async for x in stream])):
                return None  # detektor słuchał dalej, aż skończył się dźwięk
            assert ramek == 300
            return wake_word.DetectionResult(nazwa, "hey jarvis", ms)

        async def przepisz(dane, stream):
            dzwieki.append(b"".join([x async for x in stream]))
            if isinstance(uslyszane, Exception):
                raise uslyszane
            return stt.SpeechResult(uslyszane, stt.SpeechResultState.SUCCESS)

        potok.wake_word_entity = SimpleNamespace(async_process_audio_stream=wykryj)
        potok.stt_provider = SimpleNamespace(async_process_audio_stream=przepisz, entity_id="stt.cohere")
        with (patch.object(mysl.dp._DefaultPipelineProcessor, "speech_to_text", return_value=po_wybudzeniu) as slucha,
              patch.object(mysl.dp._DefaultPipelineProcessor, "recognize_intent", return_value=(odp, False)) as model):
            if not await potok.wake_word_detection(dzwiek(), []):
                return None
            tekst = await potok.speech_to_text(stt.SpeechMetadata(
                "pl", stt.AudioFormats.WAV, stt.AudioCodecs.PCM, stt.AudioBitRates.BITRATE_16,
                stt.AudioSampleRates.SAMPLERATE_16000, stt.AudioChannels.CHANNEL_MONO), None)
            wynik, _ = await potok.recognize_intent(tekst, "1", None)
        assert all(len(d) == mysl.OGON * 320 for d in dzwieki)
        return wynik, slucha.called, model.called, len(dzwieki)

    assert await rozmowa("Stop, Jarvis.", False) == (odp, True, True, 0), "w ciszy nie ma czego przerywać"
    assert await rozmowa("Hey Jarvis.", True) == (odp, True, True, 1), "„Hey Jarvis” słucha dalej"
    assert mysl.PRZERWANO not in hass.data
    assert await rozmowa("Stop, Jarvis.", True) == ("", False, False, 1) and mysl.PRZERWANO in hass.data
    assert await rozmowa("Start, Jarvis.", False) == ("Drugie jest w połowie. Trzecie czeka.", False, False, 1)
    assert mysl.PRZERWANO not in hass.data
    assert await rozmowa("Hey Jarvis.", True, "Stop.") == ("", True, False, 1) and mysl.PRZERWANO in hass.data
    for spotkanie in (False, True):  # dokończona odpowiedź też zostawia otwarty mikrofon, poza spotkaniem
        hass.data["jarvis.spotkanie"] = spotkanie
        await rozmowa("Stop, Jarvis.", True)
        with patch.object(mysl.Potok, "zdarzenie") as zdarzenie:
            assert await rozmowa("Hey Jarvis.", False, "Go on.") == ("Trzecie czeka.", True, False, 1)
        assert zdarzenie.call_args.kwargs["intent_output"]["continue_conversation"] != spotkanie
    # Detektor oznacza „Stop” i „Start” w czasie wykrycia, więc źle przepisane słowa niczego nie psują.
    assert await rozmowa("Stop, guys.", True, ms=3001) == ("", False, False, 0) and mysl.PRZERWANO in hass.data
    assert await rozmowa("Stop, Jarvis.", False, ms=3001) is None and mysl.PRZERWANO in hass.data, "w ciszy budzi dopiero „Start, Jarvis”"
    assert await rozmowa("Stark Jarvis.", False, ms=3001) == ("Trzecie czeka.", False, False, 1)
    assert await rozmowa("Start, Jarvis.", False, ms=3001) == (odp, True, True, 1), "nie ma czego wznawiać, więc słucha"
    # Po odrzuconym „Stop” w ciszy czas „Hey Jarvis” liczy się od początku dźwięku, a nie od nowa.
    hass.states.get = lambda _: None
    potok, wykryte = mysl.run._create_pipeline_processor(host), iter((1001, 1000))

    async def po_sekundzie(stream, nazwa):
        for _ in range(100):
            await anext(stream)
        return wake_word.DetectionResult(nazwa, "hey jarvis", next(wykryte))

    async def ramki():
        for i in range(300):
            yield SimpleNamespace(audio=bytes(320), timestamp_ms=i * 10, speech_probability=0)

    potok.wake_word_entity = SimpleNamespace(async_process_audio_stream=po_sekundzie)
    async def powoli(_):
        await asyncio.sleep(1.1)  # dłuższa przerwa w ramkach zaczynałaby bufor od nowa
        return "Stop, Jarvis."

    potok.na_tekst = powoli
    hass.data[mysl.PRZED_HASLEM] = True
    assert (await potok.wake_word_detection(ramki(), [])).timestamp == 2000
    assert potok.nagranie[0].od == 0, "transkrypcja odrzuconego „Stop” kasuje dźwięk sprzed hasła"
    hass.data[mysl.PRZED_HASLEM] = False
    # Ucięte „Wysłać?” wraca razem z planem, więc „tak” ma co wysłać. Komendy i cudza mowa nie zmieniają języka zapowiedzi.
    hass.data |= {mysl.CZEKA: ("1", "plan"), mysl.KLUCZ: "pl"}
    await rozmowa("Stop, Jarvis.", True)
    assert mysl.CZEKA not in hass.data
    await rozmowa("Start, Jarvis.", False)
    assert hass.data.pop(mysl.CZEKA) == ("1", "plan") and hass.data[mysl.KLUCZ] == "pl"

    zdarzenia = mysl.Zapis(Mock(hass=hass, start_stage=None), "1")  # „Start” liczy też zapowiedź sprzed narzędzia
    for delta in ({"role": "assistant", "content": "Już sprawdzam."}, {"tool_calls": []}, {"role": "tool_result", "content": "dane"},
                  {"role": "assistant"}, {"content": "W sobotę "}, {"content": "słońce."}):
        zdarzenia.zapamietaj(mysl.dp.PipelineEventType.INTENT_PROGRESS, {"chat_log_delta": delta}, "")
    zdarzenia.odpowiedz = "W sobotę słońce."
    assert zdarzenia.calosc() == "Już sprawdzam. W sobotę słońce."

    await rozmowa("Stop, Jarvis.", True)
    assert await rozmowa("Hey Jarvis.", False) == (odp, True, True, 1) and mysl.PRZERWANO not in hass.data, "nowe pytanie zamyka poprzednie"
    assert await rozmowa("Hey Jarvis.", False, "Go on.") == (odp, True, True, 0)
    assert await rozmowa(RuntimeError("STT"), True) == (odp, True, True, 1), "awaria sprawdzenia nie psuje wywołania"
    hass.states.get = lambda _: None


async def test(katalog):
    assert bufor.polecenie(PROSBA) == (False, None)
    assert bufor.polecenie(WATEK) == (False, "zielony rower")
    assert bufor.polecenie("Zapisz ostatnie dwie minuty do wątku Rower") == (True, "rower")
    assert bufor.polecenie("Save what I just said.") == (False, None)
    assert bufor.polecenie("Hey Jarvis, send what I was saying to the thread Green Bike") == (False, "green bike")
    assert bufor.polecenie("Note down the last two minutes, please") is None
    assert bufor.polecenie("Note down the last two minutes") == (True, None)
    for tekst in ("Send what I just said to the thread called Green Bike.", "Send what I just said to the Green Bike thread",
                  "Post to the thread named Green Bike what I just said"):
        assert bufor.polecenie(tekst) == (False, "green bike"), tekst
    for zwykle in ["Zapisz, że mam rower", "Send what I just said to the thread", "Co mówiłem?", "Nie zapisuj tego, co mówiłem", "Zapisz to",
                   "Save that I have a bike", "What did I just say?", "Send what I just said"]:
        assert bufor.polecenie(zwykle) is None
    b = bufor.Bufor()
    b.dodaj(HASLO * 3)
    b.dodaj(SZUM + GLOS + SZUM * 110 + GLOS * 2 + SZUM * 5 + HASLO)
    assert len(b.pcm) == 120 * 32000
    a, d = b.fragmenty(None, True)
    assert GLOS in a and GLOS * 2 in d and HASLO[:100] not in a + d
    assert list(b.fragmenty(None, False)) == [d]
    assert not await b.przepisz(None, True, AsyncMock(side_effect=[TEKST, None]))
    zaklocenia = bufor.Bufor()
    zaklocenia.dodaj((GLOS + SZUM * 5) * 3 + HASLO)
    rozpoznaj = AsyncMock(side_effect=[TEKST, "", "W sobotę."])
    assert await zaklocenia.przepisz(None, True, rozpoznaj) == TEKST + " W sobotę."
    b.ostatni -= 2
    b.dodaj(SZUM + HASLO)
    assert not list(b.fragmenty(None, True))
    b = bufor.Bufor()
    b.dodaj(SZUM * 5 + HASLO + HASLO[:12000])
    assert not list(b.fragmenty(None, True))
    b.dodaj((GLOS * 6 + SZUM) * 8 + HASLO)
    assert max(map(len, b.fragmenty(None, True))) <= 25 * 32000
    assert not await b.przepisz(None, True, AsyncMock(side_effect=[TEKST, TimeoutError()]))
    b = bufor.Bufor()
    b.dodaj(SZUM + GLOS + SZUM + HASLO)
    for ogon in ("Hey.", "Hey Jarve.", "Hej, Jarvis!"):
        assert not await b.przepisz(None, False, AsyncMock(return_value=ogon))
        assert await b.przepisz(None, False, AsyncMock(return_value=TEKST + " " + ogon)) == TEKST
    assert bufor.notatka(katalog, "Mój PIN to 7654") == bufor.BRAK
    assert not list(katalog.iterdir())

    (katalog / "jarvis_wake").mkdir()
    hass = SimpleNamespace(data={}, config=SimpleNamespace(path=lambda *a: str(katalog.joinpath(*a))),
                           async_add_executor_job=asyncio.to_thread, states=SimpleNamespace(get=lambda _: None))
    host = Mock(hass=hass, satellite_id="assist_satellite.jarvis", device_id="zegarek",
                wake_word_settings=None, audio_settings=mysl.dp.AudioSettings(is_vad_enabled=False))
    host.pipeline = SimpleNamespace(name="Jarvis", stt_engine="stt.cohere", wake_word_id="hey_jarvis")
    host.start_stage = mysl.run.PipelineStage.WAKE_WORD
    inny = Mock(hass=hass, pipeline=host.pipeline, start_stage=host.start_stage, device_id="inne")
    rozmowa = Mock(hass=hass, pipeline=host.pipeline, start_stage=mysl.run.PipelineStage.STT, device_id="zegarek")
    aktywne = {"jarvis": {"nasłuch": host, "inny": inny, "rozmowa": rozmowa}}
    hass.data[mysl.run.KEY_ASSIST_PIPELINE] = SimpleNamespace(pipeline_runs=SimpleNamespace(_pipeline_runs=aktywne))
    with patch.object(mysl.er, "async_get") as rejestr:
        rejestr.return_value.async_get.return_value.device_id = "zegarek"
        await mysl.async_setup(hass, True)
    host.invalidate.assert_called_once_with()
    inny.invalidate.assert_not_called()
    rozmowa.invalidate.assert_not_called()
    potok = mysl.run._create_pipeline_processor(host)

    async def strumien():
        yield SZUM + GLOS + SZUM + HASLO + GLOS

    async def wykryj(stream, nazwa):
        assert len([x async for x in stream]) == 500
        return wake_word.DetectionResult(nazwa, "hey jarvis", 4000)

    async def przepisz(dane, stream):
        audio = b"".join([x async for x in stream])
        assert GLOS in audio and HASLO[:100] not in audio
        return stt.SpeechResult(TEKST, stt.SpeechResultState.SUCCESS)

    potok.wake_word_entity = SimpleNamespace(async_process_audio_stream=wykryj)
    potok.stt_provider = SimpleNamespace(async_process_audio_stream=AsyncMock(side_effect=przepisz))
    with patch.object(mysl.er, "async_get") as rejestr:
        rejestr.return_value.async_get.return_value.device_id = "zegarek"
        host.device_id = "inne"
        await potok.wake_word_detection(potok.process_volume_only(strumien()), [])
        assert potok.nagranie is None
        assert host.wake_word_settings is None
        host.device_id = "zegarek"
        poczatek = []
        await potok.wake_word_detection(potok.process_volume_only(strumien()), poczatek)
        assert b"".join(k.audio for k in poczatek) == GLOS[-12800:]
        # Krótkie „stop” po odpowiedzi, ale bez reagowania na pojedynczy trzask.
        host.start_stage = mysl.run.PipelineStage.STT
        for klatki, mowa in ((5, False), (25, True)):
            async def dzwiek():
                for i in range(400):
                    yield SimpleNamespace(audio=bytes(320), timestamp_ms=i * 10,
                                          speech_probability=0.1 if i < klatki else 0.01)

            with patch.object(potok, "_async_stt_vad_start") as start:
                ramki = potok._speech_to_text_stream(dzwiek(), mysl.sluch.Sluch())
                assert (len([k async for k in ramki]) < 400) == mowa
                assert start.called == mowa
        host.start_stage = mysl.run.PipelineStage.WAKE_WORD
        potok.stt_provider.async_process_audio_stream.assert_not_called()
        with patch.object(mysl.dp._DefaultPipelineProcessor, "recognize_intent", return_value=("ok", False)):
            assert await potok.recognize_intent("Która godzina?", "1", None) == ("ok", False)
        assert not potok.nagranie
        potok.stt_provider.async_process_audio_stream.assert_not_called()
        await potok.wake_word_detection(potok.process_volume_only(strumien()), [])
        assert (await potok.recognize_intent(PROSBA, "2", None))[0] == "Zapisałem notatkę."
        plik, = (katalog / "jarvis_notatki").iterdir()
        assert plik.read_text("utf-8").strip() == TEKST

        await mysl.async_setup(hass, False)
        host.wake_word_settings = mysl.dp.WakeWordSettings(timeout=12, audio_seconds_to_buffer=0.6)
        potok = mysl.run._create_pipeline_processor(host)
        potok.wake_word_entity = SimpleNamespace(async_process_audio_stream=wykryj)
        with patch.object(mysl.dp._DefaultPipelineProcessor, "recognize_intent", return_value=("ok", False)) as model:
            await potok.wake_word_detection(potok.process_volume_only(strumien()), [])
            assert host.wake_word_settings == mysl.dp.WakeWordSettings(timeout=12, audio_seconds_to_buffer=0.6)
            assert potok.nagranie is None
            hass.data[mysl.CZEKA] = ("1", None)
            for tekst in ("Jarvis, stop! Stop, Jarvis!", "Earlier. Javi stop.", "STOP STOP", "Hej Jarvis, cicho.",
                          "Musisz być cicho. Stop.", "Стоп.", "Jarvis, стоп!", "Ktoś rozmawia! Stop.",
                          "Hey Jarvis, stop talking.", "That's enough, Jarvis.", "Be quiet, please.", "Shut up!"):
                assert await potok.recognize_intent(tekst, "1", None) == ("", False)
            assert mysl.CZEKA not in hass.data
            model.assert_not_called()
            for tekst in (PROSBA, "Stop muzyki", "Ile stopni?", "Jarvis", "Nie mów stop", "Podaj przykład. Nie mów stop.",
                          "Jest późno. Stop muzyki.", "Która godzina? Stop, jeszcze coś.",
                          "Stop the music", "Is that enough?", "Don't stop", "Turn up the volume"):
                assert await potok.recognize_intent(tekst, "1", None) == ("ok", False)
            model.return_value = ("Kończę.", False)
            assert await potok.recognize_intent("Widzicie ekran?", "1", None) == ("", False)
            hass.data[mysl.KLUCZ] = "pl"
            assert await potok.recognize_intent("Did you see the screen?", "1", None) == ("", False)
            assert hass.data[mysl.KLUCZ] == "pl", "angielski film w tle nie zmienia języka"
            model.return_value = ("Kończę za minutę.", False)
            assert await potok.recognize_intent("Kiedy kończysz?", "1", None) == model.return_value
            model.return_value = ("ok", False)
            host.device_id = "inne"
            assert await potok.recognize_intent("Stop", "1", None) == ("ok", False)

        def odpowiedz(*args):
            event = mysl.dp.PipelineEvent(mysl.dp.PipelineEventType.INTENT_END, {
                "intent_output": {"continue_conversation": pyta, "response": {"speech": {"plain": {"speech": tekst}}}},
            })
            host.event_callback(event)
            return tekst, False

        # Zmiana języka w trakcie rozmowy podmienia koniec promptu, a treść zapowiedzi zostaje.
        with patch.object(mysl.dp._DefaultPipelineProcessor, "recognize_intent", return_value=("ok", False)) as model:
            host.device_id = "zegarek"
            mysli = [SimpleNamespace(thinking_signature="p", redacted_thinking="r", message_id="m") for _ in range(2)]
            chat = SimpleNamespace(extra_system_prompt=None, content=[
                mysl.UserContent("Hej"), *(mysl.AssistantContent("conversation.jarvis", "Tak", native=n) for n in (*mysli, None)),
            ])
            hass.data[mysl.DATA_CHAT_LOGS] = {"9": chat}
            for tekst, dodatek, j in (("Yes, please help me", "Spotkanie „Plan”.", "en"), ("Tak, pomóż mi", None, "pl"), ("Okay", None, "pl"),
                                      ("What time is it?", None, "en")):
                await potok.recognize_intent(tekst, "9", dodatek)
                chat.extra_system_prompt = model.call_args.args[2]
                assert chat.extra_system_prompt == "Spotkanie „Plan”.\n" + mysl.MOW[j]
                assert potok._intent_input_language() == j

            assert all(vars(n) == {"thinking_signature": None, "redacted_thinking": None, "message_id": "m"} for n in mysli)
            model.return_value = "Anthropic API error: Error code: 400 - {'type'", False
            potok.zapis = mysl.Zapis(Mock(hass=hass, start_stage=None), "9")
            potok.zapis.odpowiedz, potok.zapis.mowi = model.return_value[0], [model.return_value[0]]  # to zobaczył w INTENT_END
            assert (await potok.recognize_intent("What time is it?", "9", None))[0].startswith("Something went wrong")
            assert hass.data[mysl.ODPOWIEDZ].startswith("Something went wrong"), "„Start, Jarvis” czytałby treść błędu"
            potok.zapis = None
            # Telefon korzysta z tego samego potoku, więc też dostaje język odpowiedzi.
            host.device_id = "inne"
            await potok.recognize_intent("Tell me more about it", "9", None)
            assert model.call_args.args[2].endswith(mysl.MOW["en"])
            await potok.recognize_intent("Powiedz mi więcej", "9", None)
            assert model.call_args.args[2].endswith(mysl.MOW["pl"]) and hass.data[mysl.KLUCZ] == "en", "zegarek dalej po angielsku"
            # Zegarek odezwał się po polsku, gdy telefon czekał na odpowiedź po angielsku.
            async def w_trakcie(*_):
                host.device_id, model.side_effect = "zegarek", None
                await mysl.run._create_pipeline_processor(host).recognize_intent("Która godzina?", "8", None)
                return "ok", False

            model.side_effect = w_trakcie
            await potok.recognize_intent("Tell me more about it", "9", None)
            assert hass.data[mysl.KLUCZ] == "pl", "telefon nie cofa języka nowszej rozmowy z zegarkiem"

        await przerywanie(hass, host, katalog)

        # Gotowe zdanie HA o niedostępnym czujniku pada na szablonie, więc odpowiada Claude. Inny błąd zostaje błędem.
        def padnij(*_):
            if host.pipeline.prefer_local_intents:
                raise mysl.dp.IntentRecognitionError(code="intent-failed", message="") from przyczyna
            return "Czujnik nie odpowiada.", False

        zwykly = host.pipeline
        with (patch.object(mysl.dp._DefaultPipelineProcessor, "recognize_intent", side_effect=padnij) as model,
              patch.object(mysl, "replace", copy.replace)):
            for przyczyna, urzadzenie, prob in ((TemplateError("float"), "zegarek", 2), (TemplateError("float"), "inne", 2),
                                                (TimeoutError(), "zegarek", 1)):
                host.pipeline, host.device_id = SimpleNamespace(**vars(zwykly), prefer_local_intents=True), urzadzenie
                model.reset_mock()
                try:
                    assert (await potok.recognize_intent("Ile jest stopni?", "1", None))[0] == "Czujnik nie odpowiada."
                except mysl.dp.IntentRecognitionError:
                    assert prob == 1
                assert model.call_count == prob
        host.pipeline = zwykly

        wyslij = host.event_callback
        with patch.object(mysl.dp._DefaultPipelineProcessor, "recognize_intent", side_effect=odpowiedz):
            for urzadzenie, spotkanie, pytanie, tekst, pyta, dalej in (
                ("zegarek", False, "Która godzina?", "Druga.", False, True),
                ("zegarek", False, "A w Londynie?", "Pierwsza.", False, True),
                ("zegarek", False, "Dzięki!", "Proszę.", False, False),
                ("zegarek", False, "Dzięki, a jutro?", "Jutro wtorek.", False, True),
                ("zegarek", False, "Okej, to wszystko.", "Do usłyszenia.", True, False),
                ("zegarek", False, "Thanks, Jarvis!", "You're welcome.", False, False),
                ("zegarek", False, "Okay, that's all, thank you.", "Bye.", True, False),
                ("zegarek", False, "Thanks, that's all.", "Bye.", False, False),
                ("zegarek", False, "Dziękuję bardzo, to wszystko.", "Proszę.", False, False),
                ("zegarek", False, "That's all I know, thanks.", "Okay.", False, True),
                ("zegarek", False, "Thanks, and tomorrow?", "Tuesday.", False, True),
                ("zegarek", False, "Widzicie ekran?", "Kończę.", False, False),
                ("zegarek", False, "Cisza", "", False, False),
                ("zegarek", True, "Która godzina?", "Druga.", False, False),
                ("zegarek", True, "Zapisz", "Co zapisać?", True, True),
                ("inne", False, "Która godzina?", "Druga.", False, False),
            ):
                host.device_id = urzadzenie
                hass.data["jarvis.spotkanie"] = spotkanie
                wyslij.reset_mock()
                await potok.recognize_intent(pytanie, "1", None)
                assert host.event_callback is wyslij
                if pytanie == "Cisza":
                    wyslij.assert_not_called()
                else:
                    wyslij.assert_called_once()
                    assert wyslij.call_args.args[0].data["intent_output"]["continue_conversation"] == dalej, pytanie

    wykonaj = t3.Wykonaj()
    watki = [{"threadId": "123", "title": "Zielony rower"}]
    wyslane = []

    class Atrapa(llm.Tool):
        name = "t3_thread_send"

        async def async_call(self, hass, dane, kontekst):
            wyslane.append(dane.tool_args)
            return llm.ToolResult(data={"structuredContent": {"messageId": "ok"}})

    narzedzie = t3.T3Tool(Atrapa(), wykonaj)

    async def wolaj(dane):
        if dane.tool_name == "t3_thread_list":
            return llm.ToolResult(data={"threads": watki})
        if dane.tool_name == "t3_thread_send":
            return wykonaj.przygotuj(narzedzie, dane, "conversation.jarvis")
        assert dane.tool_name == "t3_wykonaj"
        return await wykonaj.async_call(hass, dane, SimpleNamespace(agent_id="conversation.jarvis"))

    with patch.object(llm, "async_get_api", return_value=SimpleNamespace(async_call_tool=wolaj)):
        watki.append(watki[0])
        assert "Nie znalazłem" in await mysl.do_watku(hass, "1", WATEK, TEKST)
        watki.pop()
        for klucz, zgoda in (("2", "Tak"), ("1", "Nie"), ("1", "Tak, ale zmień tytuł")):
            assert (await mysl.do_watku(hass, "1", WATEK, TEKST)).endswith("Wysłać?")
            assert "Nie wysyłam" in await mysl.do_watku(hass, klucz, zgoda)
        assert not wyslane
        assert (await mysl.do_watku(hass, "1", WATEK, TEKST)).endswith("Wysłać?")
        assert "Wysłałem" in await mysl.do_watku(hass, "1", "Tak, wyślij.")
        await mysl.do_watku(hass, "1", "Tak")
        assert len(wyslane) == 1 and wyslane[0]["message"].endswith(TEKST)
        assert wyslane[0]["threadId"] == "123"

        # Po angielsku „no” to odmowa.
        hass.data[mysl.KLUCZ] = "en"
        for odpowiedz, ile in (("No.", 1), ("No, send it", 1), ("Yes, send it.", 2)):
            assert (await mysl.do_watku(hass, "1", "Send what I just said to the thread Zielony rower", TEKST)).endswith("Send it?")
            await mysl.do_watku(hass, "1", odpowiedz)
            assert len(wyslane) == ile, odpowiedz


@dataclass
class Prosba:
    stt_stream: object
    session: object


async def test_nagrania(katalog):
    """Każde wywołanie zostawia dźwięk od 10 s przed hasłem i pełny przebieg."""
    T, zadania = mysl.dp.PipelineEventType, []
    hass = SimpleNamespace(data={nauka.ROZMOWY: {}, mysl.PRZED_HASLEM: True}, async_add_executor_job=asyncio.to_thread,
                           async_create_task=lambda k: zadania.append(asyncio.ensure_future(k)))
    wyslane = []

    async def przebieg(etap, zdarzenia, blad=None, satelita="assist_satellite.jarvis"):
        host = Mock(hass=hass, satellite_id=satelita, start_stage=etap, event_callback=wyslane.append,
                    audio_settings=mysl.dp.AudioSettings(is_vad_enabled=False))
        host.pipeline = SimpleNamespace(name="Jarvis")
        host.process_event = lambda e: host.event_callback(e)
        wyslij = host.event_callback

        async def dzwiek():
            for n in (*[SZUM] * 25, HASLO, GLOS):
                yield n

        async def ha(potok, prosba):
            async for ramka in prosba.stt_stream:
                if ramka == HASLO:
                    for typ, dane in zdarzenia:
                        host.process_event(mysl.dp.PipelineEvent(typ, dane))
            if blad:
                raise blad

        with patch.object(mysl.dp._DefaultPipelineProcessor, "async_execute", ha):
            try:
                await mysl.Potok(host).async_execute(Prosba(dzwiek(), SimpleNamespace(conversation_id="r1")))
            except type(blad) if blad else ():
                pass
        assert host.event_callback == wyslij
        await asyncio.gather(*zadania)
        zadania.clear()
        return nauka.nagrania(katalog, 99999)

    haslo = (T.WAKE_WORD_END, {"wake_word_output": {"wake_word_id": "hey_jarvis", "timestamp": 1}})
    mowa = lambda t: (T.STT_END, {"stt_output": {"text": t}})
    odp = lambda t: (T.INTENT_END, {"intent_output": {"response": {"speech": {"plain": {"speech": t}}}}})
    WAKE, STT = mysl.run.PipelineStage.WAKE_WORD, mysl.run.PipelineStage.STT
    with patch.object(nauka, "NAUKA", katalog), patch.object(mysl.er, "async_get") as rejestr:
        rejestr.return_value.async_get.return_value = None
        assert await przebieg(WAKE, []) == []  # sam nasłuch
        assert await przebieg(WAKE, [haslo], satelita="assist_satellite.inny") == []
        r, = await przebieg(WAKE, [
            haslo, mowa("Włącz lampę."),
            (T.INTENT_PROGRESS, {"chat_log_delta": {"role": "assistant", "content": "Już. "}}),
            (T.INTENT_PROGRESS, {"chat_log_delta": {"tool_calls": [llm.ToolInput("wlacz", {"a": 1})]}}),
            (T.INTENT_PROGRESS, {"chat_log_delta": {"role": "tool_result", "tool_result": {"ok": True}, "content": "x"}}),
            (T.INTENT_PROGRESS, {"chat_log_delta": {"role": "assistant", "content": "Lampa świeci."}}),
            odp("Lampa świeci."), (T.TTS_END, {"tts_output": {"token": "abc"}}),
        ])
        assert (r["pytanie"], r["odpowiedz"], r["po_hasle"], r["blad"]) == ("Włącz lampę.", "Już. Lampa świeci.", True, None)
        assert "wlacz" in str(r["zdarzenia"]) and "abc" not in str(r["zdarzenia"])
        with wave.open(str(katalog / "nagrania" / (r["id"] + ".wav"))) as w:
            assert w.readframes(w.getnframes()) == SZUM * 9 + HASLO + GLOS
        hass.data[mysl.PRZED_HASLEM] = False  # wyłączony bufor: w nagraniu nie ma nic sprzed hasła
        nowe = {x["id"] for x in await przebieg(WAKE, [haslo, mowa("Bez bufora.")])} - {r["id"]}
        with wave.open(str(katalog / "nagrania" / (nowe.pop() + ".wav"))) as w:
            assert w.readframes(w.getnframes()) == GLOS
        hass.data[mysl.PRZED_HASLEM] = True
        hass.data[nauka.ROZMOWY]["r1"] = "zapomniana"
        assert len(await przebieg(STT, [mowa("Tajne")])) == 2
        hass.data[nauka.ROZMOWY].clear()
        blad = mysl.dp.SpeechToTextError(code="stt-no-text-recognized", message="")
        assert [x["blad"] for x in await przebieg(STT, [], blad)] == [None, None, "stt-no-text-recognized"]
        assert "CancelledError" in [x["blad"] for x in await przebieg(WAKE, [haslo], asyncio.CancelledError())]
        with patch.object(nauka, "zapisz_nagranie", side_effect=OSError), patch.object(mysl._LOGGER, "exception") as log:
            await przebieg(STT, [])  # pełny dysk nie psuje rozmowy
            log.assert_called_once()
    assert len(wyslane) == 13  # zapis niczego nie zatrzymuje po drodze


with tempfile.TemporaryDirectory() as katalog:
    asyncio.run(test(Path(katalog)))
with tempfile.TemporaryDirectory() as katalog:
    asyncio.run(test_nagrania(Path(katalog)))
print("OK")
