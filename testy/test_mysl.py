"""W obrazie HA, bez urządzeń, głośnika, sieci ani płatnego modelu. PYTHONPATH=/repo/homeassistant."""

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from custom_components.jarvis import bufor, mysl, t3
from homeassistant.components import stt, wake_word
from homeassistant.helpers import llm

PROSBA = "Zapisz to, co przed chwilą mówiłem."
WATEK = "Wyślij do wątku Zielony Rower to, co przed chwilą powiedziałam."
SZUM = b"\x10\x00" * 16000
GLOS = b"\x11\x12" * 16000
HASLO = b"\x11\x22" * 16000
TEKST = "Odebrać zielony rower z serwisu."


async def test(katalog):
    assert bufor.polecenie(PROSBA) == (False, None)
    assert bufor.polecenie(WATEK) == (False, "zielony rower")
    assert bufor.polecenie("Zapisz ostatnie dwie minuty do wątku Rower") == (True, "rower")
    for zwykle in ["Zapisz, że mam rower", "Co mówiłem?", "Nie zapisuj tego, co mówiłem", "Zapisz to"]:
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

    hass = SimpleNamespace(data={}, config=SimpleNamespace(path=lambda _: str(katalog)),
                           async_add_executor_job=asyncio.to_thread)
    host = Mock(hass=hass, satellite_id="assist_satellite.jarvis", device_id="zegarek",
                wake_word_settings=None, audio_settings=mysl.dp.AudioSettings(is_vad_enabled=False))
    host.pipeline = SimpleNamespace(name="Jarvis", stt_engine="stt.faster_whisper", wake_word_id="hey_jarvis")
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
        plik, = katalog.iterdir()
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
                          "Musisz być cicho. Stop.", "Стоп.", "Jarvis, стоп!", "Ktoś rozmawia! Stop."):
                assert await potok.recognize_intent(tekst, "1", None) == ("", False)
            assert mysl.CZEKA not in hass.data
            model.assert_not_called()
            for tekst in (PROSBA, "Stop muzyki", "Ile stopni?", "Jarvis", "Nie mów stop", "Podaj przykład. Nie mów stop.",
                          "Jest późno. Stop muzyki.", "Która godzina? Stop, jeszcze coś."):
                assert await potok.recognize_intent(tekst, "1", None) == ("ok", False)
            model.return_value = ("Kończę.", False)
            assert await potok.recognize_intent("Widzicie ekran?", "1", None) == ("", False)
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

        wyslij = host.event_callback
        with patch.object(mysl.dp._DefaultPipelineProcessor, "recognize_intent", side_effect=odpowiedz):
            for urzadzenie, spotkanie, pytanie, tekst, pyta, dalej in (
                ("zegarek", False, "Która godzina?", "Druga.", False, True),
                ("zegarek", False, "A w Londynie?", "Pierwsza.", False, True),
                ("zegarek", False, "Dzięki!", "Proszę.", False, False),
                ("zegarek", False, "Dzięki, a jutro?", "Jutro wtorek.", False, True),
                ("zegarek", False, "Okej, to wszystko.", "Do usłyszenia.", True, False),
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
            return wykonaj.przygotuj(narzedzie, dane)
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


with tempfile.TemporaryDirectory() as katalog:
    asyncio.run(test(Path(katalog)))
print("OK")
