# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["numpy", "sounddevice", "aioesphomeapi", "wyoming", "webrtcvad-wheels", "pyyaml"]
# ///
"""Jarvis na tym komputerze, bez Home Assistanta. Do prac nad integracjami.

    uv run --script testy/lokalnie.py                    rozmowa tekstem; /nowa zaczyna nową, /koniec kończy
    uv run --script testy/lokalnie.py --glos             mówisz do mikrofonu, odpowiada głośnik
    uv run --script testy/lokalnie.py --zegarek          prawdziwy zegarek zamiast konsoli: „Hey Jarvis, …”
    uv run --script testy/lokalnie.py "pytanie" "..."    same te wypowiedzi, jedna rozmowa
    docker volume rm jarvis-lokalnie                     czyści próbną pamięć i przypomnienia

--glos i --zegarek wymagają usług mowy: uv run --with pyyaml voice/apply.py --lokalnie
Komponent jarvis jest prawdziwy: działa w kontenerze, w którym HA to tylko biblioteka (bez panelu, konta
i urządzeń). Haiku odpowiada przez `claude -p`. Pamięć jest osobna, nie ta z serwera.
"""
import asyncio
import json
import os
import pathlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

REPO = pathlib.Path(__file__).resolve().parents[1]
OBRAZ = "ghcr.io/home-assistant/home-assistant:2026.12.3"
NAZWA, PORT = "jarvis-lokalnie", 8127
AGENT = "conversation.claude_conversation"
BEZ_DOMU = "To próba bez domu: nie masz teraz dostępu do urządzeń, świateł, telewizora ani czujników."


async def serwer():
    """W kontenerze: komponent jarvis i jego narzędzia jako serwer MCP."""
    from types import SimpleNamespace
    from unittest.mock import patch

    import probatio
    import yaml
    from aiohttp import web

    sys.path.insert(0, "/config")
    from custom_components import jarvis
    from homeassistant import bootstrap, loader
    from homeassistant.auth import auth_manager_from_config
    from homeassistant.components.assist_pipeline.pipeline import KEY_ASSIST_PIPELINE
    from homeassistant.components.assist_satellite import AssistSatelliteEntityFeature
    from homeassistant.components.conversation import ConversationInput, async_get_chat_log
    from homeassistant.components.conversation.chat_log import AssistantContent
    from homeassistant.config_entries import ConfigEntries
    from homeassistant.core import Context, HomeAssistant
    from homeassistant.helpers import chat_session, llm
    from homeassistant.setup import async_setup_component

    hass = HomeAssistant("/config")
    hass.config.language = "pl"
    await hass.config.async_set_time_zone("Europe/Warsaw")
    hass.config_entries = ConfigEntries(hass, {})
    loader.async_setup(hass)
    await bootstrap.async_load_base_functionality(hass)
    hass.auth = await auth_manager_from_config(hass, [], [])
    for skladnik in ("homeassistant", "conversation"):
        assert await async_setup_component(hass, skladnik, {}), skladnik
    hass.data[KEY_ASSIST_PIPELINE] = SimpleNamespace(pipeline_debug={})

    # Zamiast zegarka: przypomnienia trafiają do konsoli.
    ogloszenia = asyncio.Queue()
    hass.states.async_set("assist_satellite.jarvis", "idle",
                          {"supported_features": AssistSatelliteEntityFeature.START_CONVERSATION})

    async def powiedz(call):
        # shortcut: ogłoszenie nie zaczyna rozmowy („odłóż o 5 minut” nie wie, co), dopisać przy pracy nad nimi
        await ogloszenia.put(call.data["start_message"])

    hass.services.async_register("assist_satellite", "start_conversation", powiedz)
    yaml.SafeLoader.add_constructor("!include", lambda *_: {})  # bez maszyn T3
    conf = jarvis.CONFIG_SCHEMA({"jarvis": yaml.safe_load(pathlib.Path("/config/llm_config.yaml").read_text("utf-8"))})
    with patch.object(jarvis, "async_get_pipelines", return_value=[]):
        await jarvis.async_setup(hass, conf)
    await hass.async_start()
    znane = {api.id for api in llm.async_get_apis(hass)} - {"assist"}
    apis = [i for i in conf["jarvis"]["claude"]["llm_hass_api"] if i in znane]

    tura = SimpleNamespace(kolejka=None, log=None, zadanie=None)

    async def prowadz(tekst, rozmowa, gotowe):
        """Jedna tura w prawdziwym chat_log: od wypowiedzi, przez narzędzia, do odpowiedzi."""
        wejscie = ConversationInput(text=tekst, context=Context(), conversation_id=rozmowa, device_id=None,
                                    satellite_id=None, language="pl", agent_id=AGENT)
        try:
            with (chat_session.async_get_chat_session(hass, rozmowa, context=wejscie.context) as sesja,
                  async_get_chat_log(hass, sesja, wejscie) as log):
                await log.async_provide_llm_data(wejscie.as_llm_context("anthropic"), apis,
                                                 conf["jarvis"]["claude"]["prompt"], BEZ_DOMU)
                tura.log = log
                gotowe.set_result(log.content[0].content)
                while True:
                    co, dane, wynik = await asyncio.wait_for(tura.kolejka.get(), 200)
                    if co == "koniec":
                        log.async_add_assistant_content_without_tools(AssistantContent(agent_id=AGENT, content=dane))
                        hass.bus.async_fire("esphome.jarvis_turn", {"pytanie": tekst, "odpowiedz": dane})
                        return
                    if co == "blad":
                        raise RuntimeError(dane)
                    async for r in log.async_add_assistant_content(AssistantContent(agent_id=AGENT, content=None, tool_calls=[dane])):
                        wynik.set_result(r.result)
        except Exception as err:
            if not gotowe.done():
                gotowe.set_exception(err)
            elif not isinstance(err, RuntimeError):
                raise

    async def zacznij(request):
        d = await request.json()
        tura.kolejka, gotowe = asyncio.Queue(), hass.loop.create_future()
        tura.zadanie = hass.async_create_task(prowadz(d["tekst"], d["rozmowa"], gotowe))
        return web.json_response({"prompt": await gotowe})

    async def zakoncz(request):
        d = await request.json()
        await tura.kolejka.put((d["co"], d["tekst"], None))
        await tura.zadanie
        await hass.async_block_till_done()
        return web.json_response({})

    async def ogloszenie(request):
        try:
            return web.json_response({"tekst": await asyncio.wait_for(ogloszenia.get(), 20)})
        except TimeoutError:
            return web.json_response({})

    async def mysl(request):
        from custom_components.jarvis.mysl import do_watku

        d = await request.json()
        return web.json_response(await do_watku(hass, d["rozmowa"], d["tekst"], d.get("tresc")))

    async def mcp(request):
        m = await request.json()
        if "id" not in m:
            return web.Response(status=202)
        wynik = {}
        if m["method"] == "initialize":
            wynik = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
                     "serverInfo": {"name": "jarvis", "version": "1"}}
        elif m["method"] == "tools/list":
            wynik = {"tools": [{"name": n.name, "description": n.description,
                                "inputSchema": probatio.to_openapi(n.parameters, openapi_version="3.1.0")}
                               for n in tura.log.llm_api.tools]}
        elif m["method"] == "tools/call":
            przyszly = hass.loop.create_future()
            wejscie = llm.ToolInput(tool_name=m["params"]["name"], tool_args=m["params"].get("arguments") or {})
            await tura.kolejka.put(("narzedzie", wejscie, przyszly))
            r = await przyszly
            print("narzędzie", wejscie.tool_name, "BŁĄD" if r.error else "ok", flush=True)
            wynik = {"content": [{"type": "text", "text": json.dumps(r.data, ensure_ascii=False, default=str)}],
                     "isError": bool(r.error)}
        return web.json_response({"jsonrpc": "2.0", "id": m["id"], "result": wynik})

    # Token w adresie: inaczej dowolna strona w przeglądarce mogłaby pisać do tego portu.
    t = "/" + os.environ["TOKEN"]
    app = web.Application()
    app.add_routes([web.post(t + "/tura", zacznij), web.post(t + "/koniec", zakoncz),
                    web.post(t + "/ogloszenie", ogloszenie), web.post(t + "/mcp", mcp),
                    web.post(t + "/mysl", mysl)])
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    await asyncio.Event().wait()


class Jarvis:
    def __init__(self, tmp):
        self.tmp, token = pathlib.Path(tmp), secrets.token_hex(16)
        self.url = f"http://127.0.0.1:{PORT}/{token}"
        subprocess.run(["docker", "rm", "-f", NAZWA], capture_output=True)
        subprocess.run(
            ["docker", "run", "-d", "--name", NAZWA, "-p", f"127.0.0.1:{PORT}:{PORT}", "-e", "TOKEN",
             "-e", "PYTHONDONTWRITEBYTECODE=1", "-v", f"{NAZWA}:/config",
             *(a for z, do in (("homeassistant/custom_components", "/config/custom_components"),
                               ("llm_config.yaml", "/config/llm_config.yaml"), ("testy/lokalnie.py", "/repo/testy/lokalnie.py"))
               for a in ("-v", f"{REPO / z}:{do}:ro")),
             "--entrypoint", "python", OBRAZ, "/repo/testy/lokalnie.py", "--serwer"],
            check=True, stdout=subprocess.DEVNULL, env={**os.environ, "TOKEN": token})
        (self.tmp / "mcp.json").write_text(json.dumps(
            {"mcpServers": {"jarvis": {"type": "http", "url": self.url + "/mcp"}}}), "utf-8")
        self.nowa()

    def posprzataj(self):
        subprocess.run(["docker", "rm", "-f", NAZWA], capture_output=True)
        # Claude Code zapisuje tam przebieg rozmów, a „zapomnij” do nich nie sięga.
        slad = re.sub(r"[^A-Za-z0-9]", "-", str(self.tmp))
        shutil.rmtree(pathlib.Path.home() / ".claude/projects" / slad, ignore_errors=True)

    def nowa(self):
        self.rozmowa, self.trwa = str(uuid.uuid4()), False

    def wyslij(self, co, dane, proby=1):
        zadanie = urllib.request.Request(f"{self.url}/{co}", json.dumps(dane).encode())
        for i in range(proby):
            try:
                with urllib.request.urlopen(zadanie, timeout=230) as r:
                    return json.load(r)
            except (urllib.error.URLError, ConnectionError):
                stan = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", NAZWA], capture_output=True, text=True)
                if i == proby - 1 or stan.stdout.strip() != "true":
                    log = subprocess.run(["docker", "logs", "--tail", "15", NAZWA], capture_output=True, text=True, encoding="utf-8")
                    raise SystemExit(f"Lokalny Jarvis nie odpowiada.\n{log.stdout}{log.stderr}") from None
                time.sleep(0.5)

    def zapytaj(self, tekst):
        (self.tmp / "prompt.txt").write_text(self.wyslij("tura", {"tekst": tekst, "rozmowa": self.rozmowa}, 60)["prompt"], "utf-8")
        r = subprocess.run(
            ["claude", "-p", "--model", "claude-haiku-5-5", "--effort", "low", "--system-prompt-file", "prompt.txt",
             "--setting-sources", "", "--strict-mcp-config", "--mcp-config", "mcp.json", "--tools", "",
             "--allowedTools", "mcp__jarvis", "--output-format", "json",
             "--resume" if self.trwa else "--session-id", self.rozmowa],
            input=tekst, capture_output=True, text=True, encoding="utf-8", cwd=self.tmp, timeout=180,
            env={**os.environ, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"})
        if r.returncode:
            self.wyslij("koniec", {"co": "blad", "tekst": "claude -p"})
            return f"BŁĄD: {(r.stdout + r.stderr)[-400:]}"
        self.trwa, odpowiedz = True, json.loads(r.stdout)["result"]
        self.wyslij("koniec", {"co": "koniec", "tekst": odpowiedz})
        return odpowiedz


def nagraj():
    import numpy as np
    import sounddevice as sd

    kawalki = []
    with sd.InputStream(samplerate=16000, channels=1, callback=lambda d, *_: kawalki.append(d[:, 0].copy())):
        input("Słucham… Enter kończy. ")
    return np.concatenate(kawalki), 16000


async def zegarek(j, tmp, mikrofon=lambda d: d, zapisz=print):
    """Robi dla zegarka to, co integracja ESPHome w HA: hasło, mowa, odpowiedź, przypomnienia. Firmware bez zmian."""
    import functools
    import http.server
    import socket

    import webrtcvad
    import yaml
    from aioesphomeapi import APIClient, VoiceAssistantCommandFlag, VoiceAssistantEventType as E
    from wspolne import GLOWNE_REPO, ZEGAREK, tts
    from wyoming.asr import Transcribe, Transcript
    from wyoming.audio import AudioChunk, AudioStart, AudioStop
    from wyoming.client import AsyncTcpClient
    from wyoming.wake import Detect, Detection

    sys.path.insert(0, str(REPO / "homeassistant/custom_components/jarvis"))
    import bufor

    yaml.SafeLoader.add_constructor("!include", lambda *_: {})
    pamietaj = yaml.safe_load((REPO / "llm_config.yaml").read_text("utf-8")).get("przed_haslem") is True
    czeka_na_zgode = False

    glosy = pathlib.Path(tmp) / "glos"
    glosy.mkdir()

    class Pliki(http.server.SimpleHTTPRequestHandler):
        def list_directory(self, path):  # nazwy plików są losowe, listy nikt w sieci nie dostanie
            self.send_error(404)

        def log_message(self, *_):
            pass

    www = http.server.ThreadingHTTPServer(("0.0.0.0", 0), functools.partial(Pliki, directory=glosy))
    threading.Thread(target=www.serve_forever, daemon=True).start()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((ZEGAREK, 6053))
        adres = f"http://{s.getsockname()[0]}:{www.server_port}"

    def nagranie(tekst):
        """Głos Jarvisa w formacie, którego chce odtwarzacz zegarka; oddaje adres pliku."""
        wav, = tts([(tekst, "kuba")])
        nazwa = f"{secrets.token_hex(16)}.flac"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(wav), "-ar", "48000", "-ac", "1", str(glosy / nazwa)], check=True)
        wav.unlink()
        return f"{adres}/{nazwa}"

    klucz = yaml.safe_load((GLOWNE_REPO / "dane/secrets.yaml").read_text("utf-8"))["api_key"]
    api = APIClient(ZEGAREK, 6053, None, noise_psk=klucz, client_info="jarvis-lokalnie")
    dzwiek, przebieg, wolny = asyncio.Queue(), None, asyncio.Event()
    kawalek = lambda d: AudioChunk(16000, 2, 1, d).event()

    async def czekaj_na_haslo(historia):
        async with AsyncTcpClient("127.0.0.1", 10400) as c:
            await c.write_event(Detect(names=["hey_jarvis"]).event())
            await c.write_event(AudioStart(16000, 2, 1).event())

            async def slij():
                while True:
                    dane = await dzwiek.get()
                    if historia:
                        historia.dodaj(dane)
                    await c.write_event(kawalek(dane))

            wysylka = asyncio.create_task(slij())
            try:
                while (e := await c.read_event()) is not None:
                    if Detection.is_type(e.type):
                        return Detection.from_event(e).timestamp
                raise ConnectionError("openWakeWord się rozłączył")
            finally:
                wysylka.cancel()

    async def sluchaj():
        """Do 0,8 s ciszy po mowie. Pusty wynik: nikt się nie odezwał."""
        vad, bufor, caly = webrtcvad.Vad(3), b"", b""
        mowa = cisza = 0
        while len(caly) < 32000 * 20:
            bufor += await dzwiek.get()
            while len(bufor) >= 640:  # 20 ms
                ramka, bufor = bufor[:640], bufor[640:]
                caly += ramka
                if vad.is_speech(ramka, 16000):
                    mowa, cisza = mowa + 1, 0
                    if mowa == 10:
                        api.send_voice_assistant_event(E.VOICE_ASSISTANT_STT_VAD_START, None)
                else:
                    cisza += 1
            if mowa >= 10 and cisza >= 40:
                api.send_voice_assistant_event(E.VOICE_ASSISTANT_STT_VAD_END, None)
                return caly
            if mowa < 10 and cisza > 400:
                return b""
        return caly

    async def na_tekst(pcm):
        async with AsyncTcpClient("127.0.0.1", 10300) as c:
            await c.write_event(Transcribe(language="pl").event())
            await c.write_event(AudioStart(16000, 2, 1).event())
            for i in range(0, len(pcm), 32000):
                await c.write_event(kawalek(pcm[i:i + 32000]))
            await c.write_event(AudioStop().event())
            while (e := await c.read_event()) is not None:
                if Transcript.is_type(e.type):
                    return Transcript.from_event(e).text.strip()
        raise ConnectionError("rozpoznawanie mowy się rozłączyło")

    async def tura(rozmowa, z_haslem):
        nonlocal czeka_na_zgode
        wyslij = lambda typ, **d: api.send_voice_assistant_event(getattr(E, "VOICE_ASSISTANT_" + typ), d or None)
        try:
            wyslij("RUN_START")
            historia = bufor.Bufor() if z_haslem and pamietaj else None
            if z_haslem:
                wolny.set()
                ms = await czekaj_na_haslo(historia)
                wolny.clear()
                zapisz("(Hey Jarvis)")
                wyslij("WAKE_WORD_END")
            wyslij("STT_START")
            zapisz("(słucham)")
            pcm = await sluchaj()
            tekst = await na_tekst(pcm) if pcm else ""
            if not tekst:
                wyslij("ERROR", code="stt-no-text-recognized", message="Nic nie słychać")
                return
            zapisz(f"Ty: {tekst}")
            wyslij("STT_END", text=tekst)
            wyslij("INTENT_START")
            if rozmowa != j.rozmowa:
                j.nowa()
                czeka_na_zgode = False
            prosba = bufor.polecenie(tekst)
            if prosba:
                czeka_na_zgode = False
                tresc = await historia.przepisz(ms, prosba[0], na_tekst) if historia else ""
                if not pamietaj:
                    odpowiedz = "Pamięć sprzed hasła jest wyłączona."
                elif not tresc or bufor.SEKRET.search(tresc):
                    odpowiedz = bufor.BRAK
                elif prosba[1]:
                    odpowiedz = await asyncio.to_thread(j.wyslij, "mysl", {
                        "rozmowa": j.rozmowa, "tekst": tekst, "tresc": tresc,
                    })
                    czeka_na_zgode = odpowiedz.endswith("Wysłać?")
                else:
                    odpowiedz = await asyncio.to_thread(bufor.notatka, pathlib.Path.home() / ".t3/jarvis-notatki", tresc)
            elif czeka_na_zgode:
                czeka_na_zgode = False
                odpowiedz = await asyncio.to_thread(j.wyslij, "mysl", {"rozmowa": j.rozmowa, "tekst": tekst})
            else:
                historia = None
                odpowiedz = await asyncio.to_thread(j.zapytaj, tekst)
            historia = None
            wyslij("INTENT_END", conversation_id=j.rozmowa, continue_conversation=str(int(czeka_na_zgode)))
            zapisz(f"Jarvis: {odpowiedz}")
            wyslij("TTS_START", text=odpowiedz)
            wyslij("TTS_END", url=await asyncio.to_thread(nagranie, odpowiedz))
        except asyncio.CancelledError:
            pass
        except Exception as err:
            zapisz(f"BŁĄD: {err!r}")
            wyslij("ERROR", code="lokalnie", message="Błąd na komputerze")
        finally:
            wolny.clear()
            wyslij("RUN_END")

    async def start(rozmowa, flagi, *_):
        nonlocal przebieg
        if przebieg:
            przebieg.cancel()
            await asyncio.wait([przebieg])
        while not dzwiek.empty():
            dzwiek.get_nowait()
        przebieg = asyncio.create_task(tura(rozmowa, bool(flagi & VoiceAssistantCommandFlag.USE_WAKE_WORD)))
        return 0  # dźwięk idzie tym samym połączeniem

    async def stop(przerwane):
        if przerwane and przebieg:
            przebieg.cancel()

    async def slychac(dane, _=None):
        dzwiek.put_nowait(mikrofon(dane))

    rozlaczony = asyncio.Event()

    async def koniec(_):
        rozlaczony.set()

    async def ogloszenia():
        while True:
            if tekst := (await asyncio.to_thread(j.wyslij, "ogloszenie", {}, 60)).get("tekst"):
                plik = await asyncio.to_thread(nagranie, tekst)
                await wolny.wait()  # jak w HA: nie wchodzi w trwającą rozmowę
                przebieg.cancel()
                await asyncio.wait([przebieg])
                zapisz(f"Jarvis sam: {tekst}")
                await api.send_voice_assistant_announcement_await_response(
                    plik, 60, tekst, start_conversation=True)

    await api.connect(on_stop=koniec, login=True)
    api.subscribe_voice_assistant(handle_start=start, handle_stop=stop, handle_audio=slychac)
    zapisz("Zegarek połączony. Powiedz „Hey Jarvis”. Ctrl+C kończy.")
    zapisz("Przed hasłem: do 120 s w RAM." if pamietaj else "Pamięć sprzed hasła wyłączona.")
    zadanie = asyncio.create_task(ogloszenia())
    try:
        await rozlaczony.wait()
        zapisz("Zegarek się rozłączył.")
    finally:
        zadanie.cancel()
        if przebieg:
            przebieg.cancel()
            await asyncio.gather(przebieg, return_exceptions=True)
        www.shutdown()
        await api.disconnect()


def main(argumenty):
    glos = "--glos" in argumenty
    wypowiedzi = [a for a in argumenty if not a.startswith("--")]
    os.environ["JARVIS_GLOS"] = "lokalnie"
    if glos:
        import sounddevice as sd
        from wspolne import stt, tts, wczytaj

    def mow(tekst):
        print(f"Jarvis: {tekst}", flush=True)
        if glos and not tekst.startswith("BŁĄD"):
            plik, = tts([(tekst, "kuba")])
            sd.play(*wczytaj(plik), blocking=True)
            plik.unlink()

    def pilnuj_ogloszen():
        while True:
            if tekst := j.wyslij("ogloszenie", {}, 60).get("tekst"):
                print()
                mow(tekst)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        j = Jarvis(tmp)
        try:
            if "--zegarek" in argumenty:
                return asyncio.run(zegarek(j, tmp))
            threading.Thread(target=pilnuj_ogloszen, daemon=True).start()
            for tekst in wypowiedzi:
                start = time.time()
                print(f"Ty: {tekst}", flush=True)
                mow(j.zapytaj(tekst))
                print(f"  ({time.time() - start:.1f} s)")
            while not wypowiedzi:
                tekst = input("\nEnter i mów, albo pisz: " if glos else "\nTy: ").strip()
                if glos and not tekst:
                    tekst, = stt(nagraj())
                    print(f"Ty: {tekst}")
                if tekst == "/koniec":
                    break
                if tekst == "/nowa":
                    j.nowa()
                elif tekst:
                    mow(j.zapytaj(tekst))
        except (KeyboardInterrupt, EOFError):
            pass
        finally:
            j.posprzataj()


if __name__ == "__main__":
    if sys.argv[1:] == ["--serwer"]:
        asyncio.run(serwer())
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        main(sys.argv[1:])
