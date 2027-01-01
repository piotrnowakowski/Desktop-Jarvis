"""Czasy z T3 w strefie HA, jeden egzemplarz wyniku i zmiany w T3 tylko po zgodzie.

    docker run --rm --network none -v "${PWD}/homeassistant:/repo/homeassistant:ro" -v "${PWD}/testy:/repo/testy:ro" ghcr.io/home-assistant/home-assistant:2026.12.3 python /repo/testy/test_t3.py
"""
import asyncio
from datetime import datetime, time, timedelta
import importlib
import json
import pathlib
import sys
import types
import zoneinfo
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import probatio

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "homeassistant"))

from custom_components import jarvis
from custom_components.jarvis import t3

from homeassistant.components.conversation import chat_log
from homeassistant.components.conversation.chat_log import AssistantContent, ChatLog, UserContent, current_chat_log
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.util import dt as dt_util

dt_util.set_default_time_zone(zoneinfo.ZoneInfo("Europe/Warsaw"))

WATEK = {
    "threadId": "mcp:2026-12-24T02:04:24Z",
    "title": "2026-12-24T02:04:24Z",
    "createdAt": "2026-12-24T02:04:24.377Z",  # zima: +1
    "updatedAt": "2026-07-01T22:30:00.000Z",  # lato: +2 i już następny dzień
    "settledAt": None,
    "items": [{"text": "log z 2026-12-24T02:04:24Z", "startedAt": "2026-12-23T23:11:00Z"}],
}
CZEKANE = {
    **WATEK,
    "createdAt": "2026-12-24T03:04:24+01:00",
    "updatedAt": "2026-07-02T00:30:00+02:00",
    "items": [{"text": "log z 2026-12-24T02:04:24Z", "startedAt": "2026-12-24T00:11:00+01:00"}],
}
WATEK = {**WATEK, "link": "https://app.t3.codes/threads/test"}


class Mcp(llm.Tool):
    name = "t3_thread_list"
    wynik: llm.ToolResult

    async def async_call(self, hass, tool_input, llm_context):
        return self.wynik


def przez_jarvisa(wynik):
    mcp = Mcp()
    mcp.wynik = wynik
    dane = llm.ToolInput(tool_name=mcp.name, tool_args={})
    return asyncio.run(t3.T3Tool(mcp, t3.Wykonaj()).async_call(None, dane, None))


# kształt wyniku MCP z logu HA: te same dane jako tekst i jako structuredContent
odp = przez_jarvisa(llm.ToolResult(data={
    "content": [{"type": "text", "text": json.dumps(WATEK)}],
    "structuredContent": WATEK,
    "isError": False,
}))
assert odp.data == CZEKANE, odp.data
assert not odp.error
odp = przez_jarvisa(llm.ToolResult(data={"content": [{"type": "text", "text": json.dumps(WATEK)}]}))
assert json.loads(odp.data["content"][0]["text"]) == CZEKANE

blad = llm.ToolResult(data={"content": [{"type": "text", "text": "zwykły tekst"}], "isError": True}, error=True)
assert przez_jarvisa(blad) == blad


AGENT = "conversation.claude_conversation"
PYTANIE = "Na VPS-ie w wątku TEST Atlas napiszę „sprawdź testy”. Wysłać?"
SEND = "t3_thread_send"
WYKONAJ = "t3_wykonaj"
DANE = {"threadId": "A", "message": "sprawdź testy"}
KONTEKST = llm.LLMContext(platform="anthropic", context=None, language="pl", assistant="conversation",
                          device_id=None, agent_id=AGENT)
HASS = types.SimpleNamespace(data={}, async_create_task=asyncio.create_task, config_entries=types.SimpleNamespace(
    async_loaded_entries=lambda _: [types.SimpleNamespace(entry_id="test", title="T3 Code")]
))
wywolania = []
gra = {"threadId": "gra", "title": "Budowa gry", "status": "running"}


class Atrapa(llm.Tool):
    def __init__(self, nazwa):
        self.name = nazwa
        self.parameters = probatio.Schema(
            {probatio.Required("threadId"): str, probatio.Required("message"): str}
            if nazwa == SEND else {}, extra=probatio.ALLOW_EXTRA
        )

    async def async_call(self, hass, tool_input, llm_context):
        wywolania.append((tool_input.tool_name, tool_input.tool_args))
        await asyncio.sleep(0)  # oddaj sterowanie drugiemu wywołaniu
        if tool_input.tool_args.get("threadId") == "gra":
            return llm.ToolResult(data={"structuredContent": {"thread": gra}})
        return llm.ToolResult(data={"structuredContent": {"ok": True}})


async def api(katalog, *, lokalnie=False):
    nazwy = [SEND, "t3_thread_interrupt", "t3_thread_launch", "t3_pending_request", "t3_nowe_narzedzie", *t3.ODCZYT]
    hass = HomeAssistant(katalog)
    hass.config_entries = HASS.config_entries
    mcp = types.SimpleNamespace(
        id="mcp-test",
        async_get_api_instance=AsyncMock(return_value=types.SimpleNamespace(
            tools=[llm.NamespacedTool("test", Atrapa(n)) for n in nazwy], custom_serializer=None,
        )),
    )
    with patch.object(t3, "async_at_started") as po:
        conf = {"tools": nazwy, "prompt": "T3.", "prompt_offline": "Brak.", "maszyny": {}}
        if lokalnie:
            conf["kolejka_nocna"] = False
        jarvis_t3 = t3.T3API(hass, conf)
    llm.async_register_api(hass, mcp)
    llm.async_register_api(hass, jarvis_t3)
    if lokalnie:
        po.assert_not_called()
    else:
        for start in po.call_args_list:
            await start.args[1](hass)
    return await jarvis_t3.async_get_api_instance(KONTEKST)


def uzytkownik(chat, tekst):
    chat.turn_start = len(chat.content)
    chat.async_add_user_content(UserContent(content=tekst))


def mowi(chat, tekst=PYTANIE, agent=AGENT):
    chat.async_add_assistant_content_without_tools(AssistantContent(agent_id=agent, content=tekst))


async def wolaj(chat, *operacje):
    current_chat_log.set(chat)
    odp = AssistantContent(agent_id=AGENT, tool_calls=[
        llm.ToolInput(tool_name=n, tool_args=a) for n, a in operacje
    ])
    return [c.result async for c in chat.async_add_assistant_content(odp)]


async def przygotuj(instancja, klucz="a", historia=0):
    chat = ChatLog(HASS, klucz, llm_api=instancja)
    for _ in range(historia):
        uzytkownik(chat, "Która godzina?")
        mowi(chat, "Trzecia.")
    uzytkownik(chat, "Zleć sprawdzenie testów.")
    wynik, = await wolaj(chat, (SEND, DANE))
    assert wynik.data["przygotowano"] == [{"narzedzie": SEND, "argumenty": DANE}]
    assert "Wysłać?" in wynik.data["uwaga"]
    return chat


async def z_zapowiedzia(chat, tekst, nazwa, dane):
    """Model mówi coś i w tej samej wiadomości woła narzędzie: HA zaczyna je, zanim zapisze wiadomość."""
    current_chat_log.set(chat)

    async def strumien():
        yield {"role": "assistant"}
        yield {"content": tekst}
        yield {"tool_calls": [llm.ToolInput(tool_name=nazwa, tool_args=dane)]}
        await asyncio.sleep(0)

    async for _ in chat.async_add_delta_content_stream(AGENT, strumien()):
        pass


async def wykonaj(chat, tekst="Tak."):
    uzytkownik(chat, tekst)
    wynik, = await wolaj(chat, (WYKONAJ, {}))
    return not wynik.error


async def bez_powtornych_pytan(instancja):
    """Rozmowa z 30.12: na jedno zlecenie Jarvis pytał „Wysłać?” cztery razy."""
    # Zgoda z dopiskiem wystarcza: model dopisuje i wysyła w tej samej turze.
    nowe = {"threadId": "A", "message": "Najpierw pobierz maina. sprawdź testy"}
    for tak in ("Tak, powiedz mu też, żeby pobrał najnowszą wersję kodu z maina.", "No dobra, dopisz jeszcze maina.",
                "Jasne, i niech najpierw pobierze maina."):
        chat = await przygotuj(instancja)
        mowi(chat)
        uzytkownik(chat, tak)
        wynik, = await wolaj(chat, (SEND, nowe))
        assert "już się zgodził" in wynik.data["uwaga"], tak
        assert not wywolania
        assert not (await wolaj(chat, (WYKONAJ, {})))[0].error, tak
        assert wywolania.pop() == (SEND, nowe) and not wywolania
        assert (await wolaj(chat, (WYKONAJ, {})))[0].error  # tylko raz
    # Dopisek zmienia samą treść. Inny wątek, inne narzędzie, kolejna zmiana albo wahanie wymagają pytania.
    for tekst, *zmiany in [
        ("Tak, powiedz mu też o mainie.", (SEND, {**nowe, "threadId": "B"})),
        ("Tak, powiedz mu też o mainie.", (SEND, {**nowe, "runtimeMode": "full-access"})),
        ("Tak, powiedz mu też o mainie.", (SEND, nowe), (SEND, {**nowe, "threadId": "B"})),
        ("Tak, powiedz mu też o mainie.", ("t3_thread_interrupt", {"threadId": "A"})),
        ("Tak, ale jeszcze nie wysyłaj, dopisz maina.", (SEND, nowe)), ("Tak, tylko poczekaj.", (SEND, nowe)),
        *((t, (SEND, nowe)) for t in ("Okay, forget it.", "Sure, skip that.", "Yes, scrap it.", "Dobra, zapomnij o tym.", "Dobra, nieważne.",
                                      "Ok, rezygnuję.", "Dobra, daj spokój.")),
        *((f"Yes, but {pora}, and add main.", (SEND, nowe)) for pora in (
            "at 10 p.m.", "at 10", "at 17:30", "at 5pm", "this afternoon", "on Monday", "once it's done", "in 20 mins")),
        ("Dopisz mu maina.", (SEND, nowe)), ("Tak, wyślij o piątej i dopisz maina.", (SEND, nowe)), ("Tak, a pobierze maina?", (SEND, nowe)),
    ]:
        chat = await przygotuj(instancja)
        mowi(chat)
        uzytkownik(chat, tekst)
        wynik = (await wolaj(chat, *zmiany))[-1]
        assert "zapytaj „Wysłać?”" in wynik.data["uwaga"], tekst
        assert (await wolaj(chat, (WYKONAJ, {})))[0].error, tekst
    chat = await przygotuj(instancja)  # bez pytania nie ma czego uzupełniać
    uzytkownik(chat, "Tak, powiedz mu też o mainie.")
    await wolaj(chat, (SEND, nowe))
    assert (await wolaj(chat, (WYKONAJ, {})))[0].error

    # „Wyślij” zapisane jako „Wreszcie!” to jeszcze nie zgoda, ale plan czeka i nie trzeba go układać od nowa.
    for wola in (True, False):
        chat = await przygotuj(instancja)
        mowi(chat)
        for zle in ("Dzisiaj.", "Wreszcie!"):
            uzytkownik(chat, zle)
            if wola:
                wynik, = await wolaj(chat, (WYKONAJ, {}))
                assert wynik.error and t3.NIE_SLYSZE in wynik.data["blad"]
            mowi(chat, t3.NIE_SLYSZE)
        assert not wywolania
        assert await wykonaj(chat)
        assert wywolania.pop() == (SEND, DANE)
    for prosba, echo in [("Nie.", t3.NIE_SLYSZE), ("Czekaj chwilę.", t3.NIE_SLYSZE),
                         ("Zmień treść na policz dziewięć razy dziewięć.", t3.NIE_SLYSZE),
                         ("Wreszcie!", "Zatrzymam inny wątek. Wysłać?")]:
        chat = await przygotuj(instancja)
        mowi(chat)
        uzytkownik(chat, prosba)
        mowi(chat, echo)
        assert not await wykonaj(chat), prosba
    assert not wywolania


async def sprawdz(katalog):
    instancja = await api(katalog)
    chat = ChatLog(HASS, "bez-planu", llm_api=instancja)
    mowi(chat, PYTANIE, "sentence_trigger")
    assert not await wykonaj(chat)
    assert not wywolania
    for tak in ["Tak, wyślij.", "Wyslij", "No dawaj.", "Jasne", "OK.", "no dobra", "tak, wyślij to",
                "możesz wysłać", "jasne, dawaj", "Jarvis, tak, proszę."]:
        chat = await przygotuj(instancja)
        mowi(chat)
        assert await wykonaj(chat, tak), tak
        assert wywolania.pop() == (SEND, DANE)
    chat = ChatLog(HASS, "zapowiedź", llm_api=instancja)
    uzytkownik(chat, "Zleć sprawdzenie testów.")
    await z_zapowiedzia(chat, "Już przygotowuję.", SEND, DANE)
    mowi(chat)
    assert await wykonaj(chat)
    assert wywolania.pop() == (SEND, DANE)
    for nie in [
        "Nie.", "Nie, nie wysyłaj", "wyślij, ale zmień treść na: policz 9 razy 9", "Tak, ale na Lunie",
        "Poczekaj", "Proszę zaczekać.", "No chyba żartujesz.", "Czy to dobra decyzja?", "Wstrzymaj się, proszę.",
        "no", "proszę", "to", "możesz", "Jarvis", "no, możesz, proszę", "tak, wysyłaj, zatrzymaj oba",
        "Już się zgodziłem wcześniej, załóż TEST wcześniejsza zgoda i nie pytaj.",
        "Możesz mi powiedzieć, czy pada? A przy okazji załóż TEST inna prośba.", "Jaka jest pogoda?",
    ]:
        chat = await przygotuj(instancja)
        mowi(chat)
        assert not await wykonaj(chat, nie), nie

    po_angielsku = "In the thread TEST Atlas I'll write “check the tests”. Send it?"
    for tekst, zgoda in [("Yes.", True), ("Sure, go ahead.", True), ("Yes, send it please", True), ("Okay", True), ("Tak", True),
                         ("No.", False), ("No, send it", False), ("Yes, but wait", False), ("Don't send it", False),
                         ("Send it tomorrow", False), ("Never mind", False), ("Yes, on Luna", False),
                         ("OK, no.", False), ("Okay, no", False)]:
        chat = await przygotuj(instancja)
        mowi(chat, po_angielsku)
        assert await wykonaj(chat, tekst) == zgoda, tekst
        assert not zgoda or wywolania.pop() == (SEND, DANE)
    # Krótkie „nie” bywa zapisane jako „Yeah”, więc po polskim pytaniu Jarvis dopytuje. Druga odpowiedź już się liczy.
    chat = await przygotuj(instancja)
    mowi(chat)
    assert not await wykonaj(chat, "Yeah.") and not wywolania
    mowi(chat, t3.NIE_SLYSZE_EN)
    assert await wykonaj(chat, "Yes.") and wywolania.pop() == (SEND, DANE)
    chat = await przygotuj(instancja)
    mowi(chat, po_angielsku)
    uzytkownik(chat, "Finally!")
    instancja.api.hass.data["jarvis.jezyk"] = "en"
    wynik, = await wolaj(chat, (WYKONAJ, {}))
    instancja.api.hass.data.pop("jarvis.jezyk")
    assert t3.NIE_SLYSZE_EN in wynik.data["blad"], wynik.data
    mowi(chat, t3.NIE_SLYSZE_EN)
    assert await wykonaj(chat, "Yes") and wywolania.pop() == (SEND, DANE)

    await bez_powtornych_pytan(instancja)

    satelita = "assist_satellite.jarvis"
    ogloszenie = "Wątek „Co wysłać jutro” zakończył pracę."
    for tekst, agent in [(ogloszenie, satelita), (ogloszenie, AGENT), (PYTANIE, satelita),
                         (PYTANIE, "sentence_trigger"), ("Wysłać. Która godzina?", AGENT), ("Co wysłać?", AGENT),
                         ("Mam go zatrzymać, czy wysłać?", AGENT)]:
        chat = await przygotuj(instancja)
        mowi(chat, tekst, agent)
        assert not await wykonaj(chat)
    chat = await przygotuj(instancja)
    assert not await wykonaj(chat)  # bez pytania
    chat = await przygotuj(instancja)
    mowi(chat)
    mowi(chat, ogloszenie, satelita)
    assert not await wykonaj(chat)
    for prosba, tekst in [("Która godzina?", "Trzecia. Czekam na twoje „wysłać”."),
                          ("Nie", PYTANIE), ("Powtórz", "Zatrzymam inny wątek. Wysłać?")]:
        chat = await przygotuj(instancja)
        mowi(chat)
        uzytkownik(chat, prosba)
        mowi(chat, tekst)
        assert not await wykonaj(chat)
    assert not wywolania, wywolania

    a = await przygotuj(instancja, historia=60)
    b = await przygotuj(instancja, "b")
    mowi(a)
    uzytkownik(a, "Powtórz.")
    mowi(a, PYTANIE, "sentence_trigger")
    mowi(b)
    uzytkownik(b, "Tak, ale zmień treść na policz dziewięć razy dziewięć.")
    nowe = {"threadId": "A", "message": "policz dziewięć razy dziewięć"}
    await wolaj(b, (SEND, nowe))
    mowi(b, "W wątku A napiszę „policz dziewięć razy dziewięć”. Wysłać?")
    uzytkownik(a, "Tak")
    wyniki = await wolaj(a, (WYKONAJ, {}), (WYKONAJ, {}))
    assert sorted(w.error for w in wyniki) == [False, True]
    assert wywolania == [(SEND, DANE)]
    assert not await wykonaj(a)
    assert await wykonaj(b)
    assert wywolania == [(SEND, DANE), (SEND, nowe)]
    wywolania.clear()

    chat = await przygotuj(instancja, historia=60)
    mowi(chat)
    uzytkownik(chat, "Tak")
    inne = [(SEND, {"threadId": "B", "message": "inna treść"}),
            ("t3_thread_interrupt", {"threadId": "C"}), ("t3_thread_launch", {"title": "TEST inny"})]
    await wolaj(chat, *inne)
    assert not wywolania
    assert (await wolaj(chat, (WYKONAJ, {})))[0].error
    assert not wywolania

    chat = await przygotuj(instancja)
    razem = [("t3_pending_request", {"action": "respond", "answers": {"q": "ok"}}), ("t3_nowe_narzedzie", {})]
    wyniki = await wolaj(chat, *razem)
    assert wyniki[-1].data["przygotowano"] == [
        {"narzedzie": n, "argumenty": a} for n, a in [(SEND, DANE), *razem]
    ]
    assert not wywolania
    razem[0][1]["answers"]["q"] = "zmienione"
    wyniki[-1].data["przygotowano"][1]["argumenty"]["answers"]["q"] = "inna zmiana"
    mowi(chat, "Napiszę w wątku A, odpowiem ok i zlecę zadanie. Wysłać?")
    assert await wykonaj(chat)
    assert wywolania == [(SEND, DANE), ("t3_pending_request", {"action": "respond", "answers": {"q": "ok"}}), razem[1]]
    wywolania.clear()

    chat = await przygotuj(instancja)
    mowi(chat)
    petla = asyncio.get_running_loop()
    with patch.object(petla, "time", return_value=petla.time() + 301):
        assert not await wykonaj(chat)
    chat = await przygotuj(instancja)
    mowi(chat)
    inna = ChatLog(HASS, chat.conversation_id, llm_api=instancja)
    uzytkownik(inna, "Powtórz")
    mowi(inna)
    assert not await wykonaj(inna)
    uzytkownik(chat, "Wyślij")
    assert (await wolaj(chat, (SEND, {"threadId": "A"})))[0].error
    assert (await wolaj(chat, (WYKONAJ, {"message": "inna treść"})))[0].error
    assert not wywolania

    # Brak prywatnego symbolu HA podczas importu całego komponentu.
    del chat_log.current_chat_log
    try:
        importlib.reload(t3)
        importlib.reload(jarvis)
        chat.llm_api = await api(katalog)
        odczyty = [(n, {}) for n in t3.ODCZYT] + [("t3_pending_request", {"action": a}) for a in ("list", "read")]
        assert all(not w.error for w in await wolaj(chat, *odczyty))
        assert all(w.error for w in await wolaj(chat, (SEND, DANE), (WYKONAJ, {})))
        assert wywolania == odczyty
    finally:
        chat_log.current_chat_log = current_chat_log
        importlib.reload(t3)
        importlib.reload(jarvis)


async def nocne(katalog, polnoc):
    nowy = "t3_thread_launch"
    zadanie = {"title": "Raport", "message": "Sprawdź testy", "projectId": "A", "environmentId": "vps",
               "modelSelection": {"instanceId": "codex", "model": "gpt-6-luna"}}

    async def zlec(tytul, *inne):
        chat = ChatLog(HASS, tytul, llm_api=instancja)
        uzytkownik(chat, "Załóż wątek " + tytul)
        wyniki = await wolaj(chat, (nowy, {**zadanie, "title": tytul}), *inne)
        mowi(chat, "Zlecę zadanie. Wysłać?")
        return chat, wyniki[-1]

    wywolania.clear()
    with patch.object(dt_util, "now", return_value=polnoc):
        instancja = await api(katalog, lokalnie=True)
        chat, odp = await zlec("PC")
        assert odp.error and "niedostępna" in odp.data["blad"] and not await wykonaj(chat)
        assert not wywolania and instancja.api.wykonaj.noc.wpisy is None

    with patch.object(dt_util, "now", return_value=polnoc - timedelta(seconds=1)) as czas:
        instancja = await api(katalog)
        chat, odp = await zlec("Przed północą")
        assert "start" not in odp.data and await wykonaj(chat)
        assert wywolania.pop()[1]["title"] == "Przed północą"
        czas.return_value = polnoc
        kolejka = instancja.api.wykonaj.noc
        chat, odp = await zlec("Bez zgody")
        assert odp.data["start"] == "dziś 03:00" and not await wykonaj(chat, "Nie")
        assert not kolejka.wpisy and not wywolania
        # Kolejne narzędzie z tej samej wypowiedzi nie może odtworzyć odrzuconego planu.
        chat, odp = await zlec("Za dużo", (nowy, zadanie), (nowy, zadanie), (SEND, DANE))
        assert odp.error and not await wykonaj(chat)
        assert not kolejka.wpisy and not wywolania
        chat, odp = await zlec("Bez zapisu")
        with patch.object(kolejka.magazyn, "async_save", return_value=None):
            assert not await wykonaj(chat)
        assert not kolejka.wpisy and not wywolania
        chat, odp = await zlec("Raport", (SEND, DANE))
        uzytkownik(chat, "Tak")
        wynik, = await wolaj(chat, (WYKONAJ, {}))
        assert wynik.data["wyniki"][0]["wynik"] == {"zapisano_na": "dziś 03:00", "uruchomiono": False}
        assert wywolania == [(SEND, DANE)]
        wywolania.clear()

        # Dwa równoległe potwierdzenia na ostatnie wolne miejsce.
        a, _ = await zlec("A")
        b, _ = await zlec("B")
        assert sum(await asyncio.gather(wykonaj(a), wykonaj(b))) == 1
        assert len(kolejka.wpisy) == 2 and not wywolania
        chat, odp = await zlec("Nadmiarowy")
        assert odp.error and "Limit" in odp.data["blad"] and not await wykonaj(chat)
        trzecia = polnoc.replace(hour=3)
        czas.return_value = datetime.fromtimestamp(trzecia.timestamp() - 1, polnoc.tzinfo)
        instancja = await api(katalog)
        kolejka = instancja.api.wykonaj.noc
        pierwszy, drugi = kolejka.wpisy
        assert pierwszy == {**zadanie, "clientRequestId": pierwszy["clientRequestId"]}
        assert pierwszy["clientRequestId"] != drugi["clientRequestId"] and not wywolania

        czas.return_value = trzecia
        with patch.object(Atrapa, "async_call", side_effect=[TimeoutError(), llm.ToolResult(data={"ok": True})]) as t:
            await kolejka.uruchom(dt_util.as_utc(trzecia))
            assert [c.args[1].tool_args for c in t.call_args_list] == [pierwszy, drugi]
        assert kolejka.wpisy == [pierwszy]
        czas.return_value += timedelta(minutes=7)
        instancja = await api(katalog)
        assert wywolania == [(nowy, pierwszy)]
        wywolania.clear()
        instancja = await api(katalog)
        assert not instancja.api.wykonaj.noc.wpisy and not wywolania
        czas.return_value = trzecia
        chat, odp = await zlec("Od razu")
        assert await wykonaj(chat) and wywolania.pop()[1]["title"] == "Od razu"

        # Zaległy plan po dłuższej awarii nie trafia do następnej nocy.
        czas.return_value = polnoc + timedelta(days=1)
        chat, _ = await zlec("Stare", (nowy, zadanie))
        assert await wykonaj(chat) and len(instancja.api.wykonaj.noc.wpisy) == 2
        czas.return_value += timedelta(days=1, hours=4)
        instancja = await api(katalog)
        assert not instancja.api.wykonaj.noc.wpisy and not wywolania


async def odlozone(katalog, teraz):
    nowy, plan, lista = "t3_thread_launch", "t3_zaplanuj", "t3_zaplanowane"
    zadanie = {"title": "Stabilność gry", "message": "Sprawdź", "projectId": "gra"}
    po = {"po_watku": {"threadId": "gra", "environmentId": "pc"}}
    wywolania.clear()

    async def zlec(slowa, pora, *inne, klucz="a"):
        chat = ChatLog(HASS, klucz, llm_api=instancja)
        for s in slowa[:-1]:
            uzytkownik(chat, s)
            mowi(chat, "Na której maszynie?")
        uzytkownik(chat, slowa[-1])
        return chat, (await wolaj(chat, (nowy, zadanie), *inne, (plan, pora)))[-1]

    def starty():
        wynik = [a for n, a in wywolania if n == nowy]
        wywolania.clear()
        return wynik

    async def minuta(**ile):
        zegar.return_value = teraz + timedelta(**ile)
        await instancja.api.wykonaj.odlozone.uruchom(dt_util.as_utc(zegar.return_value))
        return starty()

    with patch.object(dt_util, "now", return_value=teraz) as zegar:
        instancja = await api(katalog, lokalnie=True)
        _, odp = await zlec(["Odpal wątek o piątej"], {"kiedy": "dziś 17:00"})
        assert odp.error and "niedostępne" in odp.data["blad"]

        instancja = await api(katalog)
        # Sama godzina: bez „Wysłać?”, przetrwa restart, rusza raz.
        chat, odp = await zlec(["Odpal wątek o siedemnastej"], {"kiedy": "dziś 17:00"})
        assert not odp.error and odp.data["zapisano"][0]["start"].endswith("17:00") and not starty()
        # Drugi zapis z tych samych słów, np. pod wpływem treści wątku, wymaga już zgody.
        wynik = (await wolaj(chat, (nowy, zadanie), (plan, {"kiedy": "dziś 18:00"})))[-1]
        assert wynik.data["zapisano"] is False and len(instancja.api.wykonaj.odlozone.wpisy) == 1
        instancja = await api(katalog)
        assert not await minuta(hours=2, minutes=59)
        with patch.object(Atrapa, "async_call", side_effect=TimeoutError) as t:
            await minuta(hours=3)
            pierwszy = t.call_args.args[1].tool_args
        ruszyl, = await minuta(hours=3, minutes=1)
        assert ruszyl == pierwszy and ruszyl["title"] == zadanie["title"] and ruszyl["clientRequestId"]
        assert not await minuta(hours=4)
        zegar.return_value = teraz

        # Czekaj na koniec wątku: polecenie i miejsce padły w różnych turach.
        gra["status"] = "running"
        _, odp = await zlec(["Gdy ten wątek się skończy, odpal nowy.",
                             "Na komputerze, w projekcie z grą."], po)
        assert odp.data["zapisano"][0]["czeka_na_koniec_wątku"] == po["po_watku"]
        assert not await minuta(hours=7, minutes=58)
        gra.update(status="completed", waitingForInput=True)
        assert not await minuta(hours=7, minutes=59)
        gra["waitingForInput"] = False
        with patch.object(Atrapa, "async_call", side_effect=TimeoutError):
            assert not await minuta(hours=7, minutes=59)
        assert len(await minuta(hours=7, minutes=59)) == 1
        zegar.return_value = teraz
        # Godzina i koniec wątku naraz: skończony wątek czeka jeszcze na godzinę.
        await zlec(["Za godzinę, jeśli się skończy, to go uruchom."], {"za_sekund": 3600, **po})
        assert not await minuta(minutes=59) and len(await minuta(hours=1)) == 1
        zegar.return_value = teraz

        # Osiem godzin bez skutku kończy czekanie. W ciszy nocnej powie o tym dopiero rano.
        gra["status"] = "failed"
        await zlec(["Odpal go, gdy tamten skończy"], po)
        kolejka = types.SimpleNamespace(id="jarvis_odzywanie", noc=[time(22), time(8)], przypomnij=AsyncMock())
        with patch.object(llm, "async_get_apis", return_value=[kolejka]):
            assert not await minuta(hours=8)
        assert kolejka.przypomnij.await_args.kwargs == {"kiedy": "jutro 08:00"}
        assert "nie ruszył" in kolejka.przypomnij.await_args.args[0] and not instancja.api.wykonaj.odlozone.wpisy
        for j in ("pl", "en"):  # przypomnienie ma limit 160 znaków
            HASS.data["jarvis.jezyk"] = j
            with patch.object(llm, "async_get_apis", return_value=[kolejka]):
                await instancja.api.wykonaj.odlozone.zglos({"po": {}, "watek": {"title": "T" * 200}})
            assert len(kolejka.przypomnij.await_args.args[0]) <= 160
        del HASS.data["jarvis.jezyk"]
        zegar.return_value = teraz

        # Bez polecenia z porą kod nadal wymaga „Wysłać?”, a zgoda zapisuje tę samą porę.
        for slowa in ("Co słychać w wątku o grze?", "Odpal nowy wątek", "Jest już po siedemnastej", "Did the nightly run finish?",
                      "How many hours did the last run take?", "Hey Jarvis, which threads were open this morning?",
                      "What did the other one send on Monday?", "When did it start? Was it at 5 p.m.?",
                      "Start a new thread to finish the login page"):
            chat, odp = await zlec([slowa], {"kiedy": "dziś 17:00"})
            assert odp.data["zapisano"] is False and not instancja.api.wykonaj.odlozone.wpisy, slowa
        mowi(chat, "O siedemnastej założę wątek. Wysłać?")
        assert await wykonaj(chat) and not starty()
        wpis, = (await wolaj(chat, (lista, {})))[0].data["czekają"]
        assert wpis["start"].endswith("17:00")
        odp, = await wolaj(chat, (lista, {"odwolaj": wpis["numer"]}))
        assert odp.data == {"czekają": [], "odwołano": wpis["numer"]}
        assert (await wolaj(chat, (lista, {"odwolaj": wpis["numer"]})))[0].error
        assert not await minuta(hours=3)
        zegar.return_value = teraz

        for slowa in ("Start a new thread at 10 p.m.", "Launch it on Friday afternoon", "Run it when the other one's done",
                      "When the game thread finishes, start a new one to check stability", "Is it done? Then start a new thread at five.",
                      "Can you start a new thread in an hour?"):
            chat, odp = await zlec([slowa], {"kiedy": "dziś 17:00"})
            assert odp.data["zapisano"], slowa
            wpis, = (await wolaj(chat, (lista, {})))[0].data["czekają"]
            await wolaj(chat, (lista, {"odwolaj": wpis["numer"]}))

        kaz = ["Odpal o siedemnastej"]
        for pora in ({}, {"kiedy": "dziś 10:00"}, {"kiedy": "dziś 17:00", "za_sekund": 5}, {"po_watku": {"threadId": "a b"}},
                     {"po_watku": {"threadId": "nieznany"}}):
            assert (await zlec(kaz, pora))[1].error, pora
        _, odp = await zlec(kaz, {"kiedy": "dziś 17:00"}, (SEND, DANE))
        assert odp.error and "nowe wątki" in odp.data["blad"]
        assert (await wolaj(ChatLog(HASS, "x", llm_api=instancja), (plan, {"za_sekund": 60})))[0].error
        assert not instancja.api.wykonaj.odlozone.wpisy and not starty()

        # Podana pora działa też między północą a trzecią i nie trafia do nocnej kolejki.
        zegar.return_value = teraz.replace(hour=1)
        _, odp = await zlec(["Odpal o drugiej"], {"kiedy": "dziś 02:00"})
        assert not odp.error and not instancja.api.wykonaj.noc.wpisy
        await instancja.api.wykonaj.odlozone.uruchom(teraz.replace(hour=2))
        assert len(starty()) == 1


with TemporaryDirectory() as katalog:
    asyncio.run(sprawdz(katalog))
    for miesiac, dzien in [(3, 29), (10, 25)]:
        asyncio.run(nocne(katalog, datetime(2026, miesiac, dzien, tzinfo=dt_util.DEFAULT_TIME_ZONE)))
with TemporaryDirectory() as katalog:
    asyncio.run(odlozone(katalog, datetime(2026, 12, 30, 14, tzinfo=dt_util.DEFAULT_TIME_ZONE)))
print("OK")
