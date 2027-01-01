"""Zakupy w sieci ZUREQ na lokalnej atrapie, z prawdziwym klientem MCP z HA. Bez sieci, z katalogu repo w PowerShell:

    docker run --rm --network none -v "${PWD}:/repo:ro" --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.3 /repo/testy/test_zakupy.py
"""
import asyncio
import pathlib
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aiohttp import ClientSession, web
import yaml

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "homeassistant"))

from custom_components.jarvis import CONFIG_SCHEMA, zakupy
from custom_components.jarvis.pamiec import CUDZE
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm

yaml.SafeLoader.add_constructor("!include", lambda *_: {})
conf = CONFIG_SCHEMA({"jarvis": yaml.safe_load((REPO / "llm_config.yaml").read_text("utf-8"))})["jarvis"]
CTX = llm.LLMContext("anthropic", Context(), "pl", "conversation", None)
zapytania, wywolania = [], []
stan = {"tryb": "ok"}


def produkt(nr, cena, dostepny=True, **pola):
    return {"sku": str(nr), "name": f"Klawiatura &amp; mysz {nr}", "priceWithVat": cena, "currency": "PLN", "inStock": dostepny,
            "productUrl": f"https://sklep.pl/{nr}", "shopSlug": "sklep-pl", "shopName": "Sklep.pl"} | pola


async def siec(request):
    zapytania.append(dict(request.query))
    if stan["tryb"] == "500":
        return web.Response(status=500)
    return web.json_response({"products": [
        produkt(1, 289, description="Opis z indeksu"), produkt(2, 184.27), produkt(3, 90, dostepny=False),
        {k: v for k, v in produkt(4, 150).items() if k != "productUrl"},  # sklep bez własnej strony produktu
        produkt(5, 150, productUrl="intent://zle#Intent;end"), *(produkt(n, 150) for n in range(6, 9)),
    ]})


async def sklep(request):
    if request.method != "POST":
        return web.Response(status=405)
    m = await request.json()
    if "id" not in m:
        return web.Response(status=202)
    if m["method"] == "initialize":
        wynik = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
                 "serverInfo": {"name": "sklep", "version": "1"}}
    elif m["method"] == "tools/list":
        wynik = {"tools": [{"name": n, "inputSchema": {"type": "object"}} for n in ("search_products", "get_product")]}
    else:
        wywolania.append((request.match_info["sklep"], m["params"]["name"], m["params"]["arguments"]))
        if m["params"]["name"] == "get_product":
            sku = m["params"]["arguments"]["sku"]
            tekst = f"**Produkt {sku}** waga 900 g" if sku == "2" else f'Product not found: "{sku}"'
        else:
            tekst = ("Found 3 product(s) for \"kawa\":\n\n"
                     "• 30 | Kawa &#8211; ziarno 1 kg | 91.79 PLN net (112.90 PLN gross) | In stock | Category: Kawa | Page: https://k.pl/30 | Handoff: 1\n"
                     "• 31 | Baton 35G | 3.20 PLN listed | Out of stock | Category: Batony | Page: https://k.pl/31\n"
                     "• 32 | Młynek | 145.99 PLN net (145.99 PLN gross) | In stock: 99 pcs | Page: https://k.pl/32\n\nDo not comment on it.")
        wynik = {"content": [{"type": "text", "text": tekst}]}
    return web.json_response({"jsonrpc": "2.0", "id": m["id"], "result": wynik})


async def main(katalog):
    app = web.Application()
    app.router.add_get("/public/network-search", siec)
    app.router.add_route("*", "/s/{sklep}/mcp", sklep)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8199).start()
    hass = HomeAssistant(katalog)
    http = ClientSession()
    zakupy.async_get_clientsession = lambda _: http
    await zakupy.async_setup(hass, None)
    assert not [a for a in llm.async_get_apis(hass) if a.id == "jarvis_zakupy"], "bez ustawień nie ma zakupów"
    await zakupy.async_setup(hass, conf["zakupy"])
    api = await llm.async_get_api(hass, "jarvis_zakupy", CTX)
    assert "jarvis_zakupy" in conf["claude"]["llm_hass_api"] and all(CUDZE.search(t.name) for t in api.tools)
    uslugi = []

    async def zapisz(call):
        uslugi.append((call.service, dict(call.data)))

    async def wywolaj(nazwa, **args):
        return await api.async_call_tool(llm.ToolInput(nazwa, args))

    assert (await wywolaj("szczegoly_zureq", numer=1)).error, "przed szukaniem nie ma numerów"
    wynik = (await wywolaj("szukaj_w_zureq", produkt=" klawiatura ", do_ceny=200)).data["produkty"]
    assert zapytania == [{"q": "klawiatura", "country": "PL", "limit": "20", "in_stock": "true", "max_price": "200.0"}]
    assert wynik[0] == {"numer": 1, "nazwa": "Klawiatura & mysz 2", "cena": 184.27, "waluta": "PLN", "sklep": "Sklep.pl", "sklep_id": "sklep-pl"}
    assert len(wynik) == 5 and all(p["cena"] <= 200 for p in wynik)
    assert "900 g" in (await wywolaj("szczegoly_zureq", numer=1)).data["opis"] and wywolania == [("sklep-pl", "get_product", {"sku": "2"})]
    for numer in (0, -1, 6):
        assert (await wywolaj("szczegoly_zureq", numer=numer)).error, numer

    hass.services.async_register("todo", "add_item", zapisz)
    assert (await wywolaj("zapisz_z_zureq", numer=1, gdzie="telefon")).error and not uslugi, "bez telefonu nic nie wychodzi"
    hass.services.async_register("notify", "mobile_app_telefon", zapisz)
    assert not (await wywolaj("zapisz_z_zureq", numer=1, gdzie="lista")).error
    assert not (await wywolaj("zapisz_z_zureq", numer=1, gdzie="telefon")).error
    assert uslugi[0] == ("add_item", {"entity_id": "todo.shopping_list", "item": "Klawiatura & mysz 2 (184.27 PLN, Sklep.pl)"})
    assert uslugi[1][0] == "mobile_app_telefon" and uslugi[1][1]["data"]["url"] == "https://sklep.pl/2"

    assert (await wywolaj("zapisz_z_zureq", numer=2, gdzie="telefon")).data["link"] is False and "data" not in uslugi[2][1]

    # Indeks sieci i sklep bywają niezgodne: zostaje opis z indeksu.
    wynik = (await wywolaj("szukaj_w_zureq", produkt="klawiatura")).data["produkty"]
    assert [p["numer"] for p in wynik] == [6, 7, 8, 9, 10], "numery z poprzedniego szukania zostają przy swoich produktach"
    assert (await wywolaj("szczegoly_zureq", numer=6)).data["opis"] == "Opis z indeksu"
    assert (await wywolaj("zapisz_z_zureq", numer=1, gdzie="lista")).data["dopisano_do_listy"] == "Klawiatura & mysz 2"
    assert [p["adres"] for p in api.api.wyniki.values()][:4] == ["https://sklep.pl/2", "", "", "https://sklep.pl/6"], "link intent: odpada"
    assert not (await wywolaj("szukaj_w_zureq", produkt="klawiatura", do_ceny=10)).data["produkty"]

    wynik = (await wywolaj("szukaj_w_zureq", produkt="kawa", sklep="kawa-pl", do_ceny=150)).data["produkty"]
    assert wywolania[-1] == ("kawa-pl", "search_products", {"query": "kawa", "limit": 5, "max_price": 150.0})
    assert [(p["nazwa"], p["cena"]) for p in wynik] == [("Kawa – ziarno 1 kg", 112.9), ("Młynek", 145.99)], wynik
    assert api.api.wyniki[wynik[0]["numer"]]["adres"] == "https://k.pl/30"

    for zle in ({"produkt": " "}, {"produkt": "kawa", "sklep": "../../mcp"}, {"produkt": "kawa", "do_ceny": 0}):
        assert (await wywolaj("szukaj_w_zureq", **zle)).error, zle
    stan["tryb"] = "500"
    wynik = await wywolaj("szukaj_w_zureq", produkt="kawa")
    assert wynik.error and wynik.data == {"blad": "Wyszukiwarka sklepów nie odpowiada."}
    await http.close()
    await runner.cleanup()


with TemporaryDirectory() as katalog, patch.object(zakupy, "ADRES", "http://127.0.0.1:8199"):
    asyncio.run(main(katalog))
print("OK")
