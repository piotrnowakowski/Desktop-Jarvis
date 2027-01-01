"""Szukanie produktów w sklepach sieci ZUREQ. Jarvis porównuje i zapisuje, ale niczego nie kupuje.

Wyszukiwarka całej sieci jest publiczna, a szczegóły i pełną ofertę jednego sklepu podaje jego własny serwer MCP.
"""

import asyncio
import html
import logging
import re

import probatio

from homeassistant.components.mcp.coordinator import mcp_client
from homeassistant.helpers import llm
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .odzywanie import Narzedzie

ADRES = "https://api.zureq.io"
LIMIT = 12  # s; wyszukiwarka całej sieci odpowiada w dwie do trzech sekund
ILE = 5
_LOGGER = logging.getLogger(__name__)


class Zakupy(llm.API):
    def __init__(self, hass, conf):
        super().__init__(hass=hass, id="jarvis_zakupy", name="Jarvis – zakupy")
        self.conf = conf
        self.wyniki = {}  # numer -> produkt; numery rosną, bo model szuka kilku rzeczy naraz
        self.numer = 0
        # Końcówka _zureq włącza ochronę pamięci przed poleceniami z cudzych opisów (pamiec.CUDZE).
        self.narzedzia = [
            Narzedzie(
                "szukaj_w_zureq",
                "Szuka produktów z cenami w sklepach sieci ZUREQ. Pytanie to sam produkt i jego cechy, najlepiej po polsku, "
                "np. „klawiatura mechaniczna bezprzewodowa”. Cenę podaj osobno w do_ceny. "
                "sklep: tylko gdy chodzi o jeden sklep z poprzednich wyników, podaj jego sklep_id.",
                {
                    probatio.Required("produkt"): str,
                    probatio.Optional("do_ceny"): probatio.All(probatio.Coerce(float), probatio.Range(min=0, min_included=False)),
                    probatio.Optional("sklep"): probatio.Match(r"^[a-z0-9-]{1,80}$"),
                },
                self.szukaj,
            ),
            Narzedzie(
                "szczegoly_zureq",
                "Opis produktu o numerze z wyników szukania: parametry, skład, wymiary.",
                {probatio.Required("numer"): int},
                self.szczegoly,
            ),
            Narzedzie(
                "zapisz_z_zureq",
                "Na prośbę użytkownika zapisz produkt o numerze z wyników szukania: „lista” dopisuje go "
                "do listy zakupów, „telefon” wysyła link na telefon. To nie jest zakup.",
                {probatio.Required("numer"): int, probatio.Required("gdzie"): probatio.In(["lista", "telefon"])},
                self.zapisz,
            ),
        ]

    async def async_get_api_instance(self, llm_context):
        return llm.APIInstance(api=self, api_prompt=self.conf["prompt"], llm_context=llm_context, tools=self.narzedzia)

    async def mcp(self, sklep, narzedzie, argumenty):
        async with mcp_client(self.hass, f"{ADRES}/s/{sklep}/mcp") as (sesja, _):
            wynik = await sesja.call_tool(narzedzie, argumenty)
        tekst = "\n".join(b.text for b in wynik.content if b.type == "text")
        if wynik.is_error:
            raise RuntimeError(tekst[:200])
        return tekst

    async def szukaj(self, produkt, do_ceny=None, sklep=None):
        if not (produkt := produkt.strip()):
            raise ValueError("Podaj produkt.")
        try:
            async with asyncio.timeout(LIMIT):
                if sklep:
                    znalezione = z_tekstu(await self.mcp(sklep, "search_products", {
                        "query": produkt, "limit": ILE, **({"max_price": do_ceny} if do_ceny else {}),
                    }), sklep)
                else:
                    async with async_get_clientsession(self.hass).get(
                        f"{ADRES}/public/network-search", params={
                            "q": produkt, "country": self.conf["kraj"], "limit": "20", "in_stock": "true",
                            **({"max_price": str(do_ceny)} if do_ceny else {}),
                        },
                    ) as odp:
                        odp.raise_for_status()
                        znalezione = [{
                            "nazwa": html.unescape(p["name"]), "cena": p["priceWithVat"], "waluta": p["currency"], "sklep": p["shopName"],
                            "sklep_id": p["shopSlug"], "sku": p["sku"], "adres": p.get("productUrl") or "",
                            "dostępny": p["inStock"], "opis": p.get("description") or "",
                        } for p in (await odp.json())["products"]]
        except Exception as err:  # awaria sklepu nie może przerwać rozmowy
            _LOGGER.warning("ZUREQ nie odpowiada: %r", err)
            raise ValueError("Wyszukiwarka sklepów nie odpowiada.") from None
        produkty = []
        for p in [p for p in znalezione if p["dostępny"] and (not do_ceny or p["cena"] <= do_ceny)][:ILE]:
            if not p["adres"].startswith(("https://", "http://")):  # link pisze sklep, a telefon otworzyłby też intent: i app:
                p["adres"] = ""
            self.numer += 1
            self.wyniki[self.numer] = p
            produkty.append({"numer": self.numer, **{k: p[k] for k in ("nazwa", "cena", "waluta", "sklep", "sklep_id")}})
        self.wyniki = dict(list(self.wyniki.items())[-50:])
        return {"produkty": produkty} if produkty else {"produkty": [], "uwaga": "Nic dostępnego na te warunki."}

    def wybrany(self, numer):
        if numer not in self.wyniki:
            raise ValueError("Nie ma takiego numeru w ostatnich wynikach. Poszukaj jeszcze raz.")
        return self.wyniki[numer]

    async def szczegoly(self, numer):
        p = self.wybrany(numer)
        opis = ""
        try:
            async with asyncio.timeout(4 if p["opis"] else LIMIT):  # powolny sklep zastępuje opis z indeksu
                opis = await self.mcp(p["sklep_id"], "get_product", {"sku": p["sku"]})
        except Exception as err:
            _LOGGER.info("Sklep %s bez szczegółów: %r", p["sklep_id"], err)
        if not opis or opis.startswith("Product not found"):  # sklep bywa niezgodny z indeksem całej sieci
            opis = p["opis"]
        return {"nazwa": p["nazwa"], "cena": p["cena"], "opis": opis[:1500] or "Sklep nie podaje opisu."}

    async def zapisz(self, numer, gdzie):
        p = self.wybrany(numer)
        cena = f"{p['cena']:g} {p['waluta']}"
        if gdzie == "lista":
            await self.hass.services.async_call("todo", "add_item", {
                "entity_id": self.conf["lista"], "item": f"{p['nazwa'][:120]} ({cena}, {p['sklep']})",
            }, blocking=True)
            return {"dopisano_do_listy": p["nazwa"]}
        telefon = next((s for s in self.hass.services.async_services_for_domain("notify") if s.startswith("mobile_app_")), None)
        if not telefon:
            raise ValueError("Nie mam połączonego telefonu.")
        await self.hass.services.async_call("notify", telefon, {
            "title": f"{cena}, {p['sklep']}", "message": p["nazwa"],
            **({"data": {"url": p["adres"], "clickAction": p["adres"]}} if p["adres"] else {}),
        }, blocking=True)
        return {"wysłano_na_telefon": p["nazwa"], "link": bool(p["adres"])}


def z_tekstu(tekst, sklep):
    """search_products sklepu oddaje listę do czytania, jeden produkt w linii."""
    produkty = []
    for linia in tekst.splitlines():
        m = re.match(r"• (\S+) \| (.+?) \| [^|]*?([\d.]+) ([A-Z]{3}) (?:gross|listed)", linia)
        if m:
            adres = re.search(r"Page: (https?://\S+)", linia)
            produkty.append({
                "sku": m[1], "nazwa": html.unescape(m[2]), "cena": float(m[3]), "waluta": m[4], "sklep": sklep, "sklep_id": sklep,
                "adres": adres[1] if adres else "", "dostępny": "out of stock" not in linia.lower(), "opis": "",
            })
    return produkty


async def async_setup(hass, conf):
    if conf:
        llm.async_register_api(hass, Zakupy(hass, conf))
