"""Wyszukiwanie przez MCP Exa: z kluczem działa, bez klucza Jarvis nie ma internetu. Bez sieci, z katalogu repo w PowerShell:

    docker run --rm --network none -v "${PWD}:/repo:ro" --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.3 /repo/testy/test_exa.py

Zamiast Exa odpowiada lokalna atrapa, ale łączy się z nią prawdziwy klient MCP z Home Assistant.
"""
import asyncio
import logging
import pathlib
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aiohttp import web
import yaml

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "homeassistant"))

from custom_components.jarvis import CONFIG_SCHEMA, exa
from custom_components.jarvis.pamiec import CUDZE
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm

yaml.SafeLoader.add_constructor("!include", lambda *_: {})
conf = CONFIG_SCHEMA({"jarvis": yaml.safe_load((REPO / "llm_config.yaml").read_text("utf-8"))})["jarvis"]
KLUCZ = "00000000-test-4000-8000-000000000000"
CTX = llm.LLMContext("anthropic", Context(), "pl", "conversation", None)
logi, zapytania = [], []
stan = {"pola": ["query", "objective", "numResults"], "tryb": "ok"}


async def atrapa(request):
    if request.method != "POST":
        return web.Response(status=405)
    m = await request.json()
    zapytania.append((m["method"], request.headers.get("Authorization"), m.get("params")))
    if "id" not in m:
        return web.Response(status=202)
    if stan["tryb"] == "500":
        return web.Response(status=500)
    if m["method"] == "initialize":
        wynik = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
                 "serverInfo": {"name": "exa-search-server", "version": "1"}}
    elif m["method"] == "tools/list":
        wynik = {"tools": [{"name": "web_search_exa", "inputSchema": {
            "type": "object", "properties": {p: {} for p in stan["pola"]}, "additionalProperties": False}}]}
    else:
        if stan["tryb"] == "wolno":
            await asyncio.sleep(2)
        zly = stan["tryb"] == "zly klucz"
        wynik = {"content": [{"type": "text", "text": "Invalid API key" if zly else "Title: Prevc wygrał TCS"}], "isError": zly}
    return web.json_response({"jsonrpc": "2.0", "id": m["id"], "result": wynik})


async def instancja(katalog, klucz):
    plik = pathlib.Path(katalog, "exa.key")
    plik.unlink(missing_ok=True)
    if klucz is not None:
        plik.write_bytes(klucz)
    hass = HomeAssistant(katalog)
    await exa.async_setup(hass, conf["exa"])
    return hass, await llm.async_get_api(hass, "jarvis_internet", CTX)


async def szukaj(hass, api, pytanie="kto wygrał TCS"):
    zapytania.clear()
    return await api.async_call_tool(llm.ToolInput("szukaj_w_internecie", {"pytanie": pytanie}))


async def main(katalog):
    app = web.Application()
    app.router.add_route("*", "/mcp", atrapa)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8199).start()

    # brak pliku, pusty plik i śmieci zamiast klucza: żadnego narzędzia i żadnego połączenia
    for klucz in (None, b"", b"\xef\xbb\xbf \r\n", b"EXA_API_KEY=abc", "klucz ą".encode()):
        _, api = await instancja(katalog, klucz)
        assert not api.tools and "Nie masz dostępu do internetu" in api.api_prompt, klucz
    assert not zapytania

    hass, api = await instancja(katalog, b"\xef\xbb\xbf" + KLUCZ.encode() + b"\r\n")
    assert [t.name for t in api.tools] == ["szukaj_w_internecie"] and "Masz internet" in api.api_prompt
    wynik = await szukaj(hass, api)
    assert not wynik.error and wynik.data == {"wyniki": "Title: Prevc wygrał TCS"}, wynik
    assert {a for _, a, _ in zapytania} == {f"Bearer {KLUCZ}"}
    argumenty = lambda: next(p["arguments"] for m, _, p in zapytania if m == "tools/call")
    assert argumenty() == {"query": "kto wygrał TCS", "objective": "kto wygrał TCS", "numResults": 3}

    stan["pola"] = ["query"]  # Exa usunęła pola, a nieznane odrzuca
    assert not (await szukaj(hass, api)).error and argumenty() == {"query": "kto wygrał TCS"}

    assert (await szukaj(hass, api, "  ")).error and not zapytania

    with patch.object(exa, "LIMIT", 1):
        for stan["tryb"] in ("500", "zly klucz", "wolno"):
            wynik = await szukaj(hass, api)
            assert wynik.error and wynik.data == {"blad": "Wyszukiwarka nie odpowiada."}, (stan, wynik)
    assert not any(KLUCZ in w for w in logi), "klucz w logach"

    # pamięć traktuje strony jak wątki T3, także z przedrostkiem HA; własnych narzędzi to nie dotyczy
    assert CUDZE.search(exa.Szukaj.name) and CUDZE.search("jarvis__" + exa.Szukaj.name) and CUDZE.search("t3_thread_read")
    assert not CUDZE.search("zapamietaj") and not CUDZE.search("HassTurnOn")
    assert "jarvis_internet" in conf["claude"]["llm_hass_api"] and "internetu" not in conf["claude"]["prompt"]
    await runner.cleanup()


class Zbieraj(logging.Handler):
    def emit(self, rekord):
        logi.append(self.format(rekord))


logging.basicConfig(level=logging.DEBUG, handlers=[Zbieraj()])
with TemporaryDirectory() as katalog, patch.object(exa, "URL", "http://127.0.0.1:8199/mcp"):
    asyncio.run(main(katalog))
assert any("Exa nie odpowiada" in w for w in logi)
print("ok")
