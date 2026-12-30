"""Internet przez serwer MCP Exa. Działa tylko z kluczem w config/exa.key (wgrywa go deploy.sh), bez niego Jarvis nie ma internetu."""

import asyncio
import logging
import pathlib
import re

import probatio

from homeassistant.components.mcp.coordinator import mcp_client, static_token_manager
from homeassistant.helpers import llm

URL = "https://mcp.exa.ai/mcp?tools=web_search_exa"
LIMIT = 12  # s; zwykle odpowiada w sekundę, a dłuższej ciszy na głos nikt nie przeczeka
_LOGGER = logging.getLogger(__name__)


def wczytaj_klucz(plik: pathlib.Path) -> str | None:
    if not plik.is_file():
        return None
    klucz = plik.read_text("utf-8-sig", "replace").strip()  # Notatnik dopisuje BOM
    if klucz and not re.fullmatch(r"[A-Za-z0-9_-]+", klucz):
        _LOGGER.error("Plik %s ma zawierać sam klucz Exa. Jarvis nie ma internetu", plik.name)
        return None
    return klucz or None


class Szukaj(llm.Tool):
    integration = "jarvis"
    name = "szukaj_w_internecie"  # po tej nazwie pamiec.py poznaje cudzy tekst
    description = "Szuka w internecie i zwraca fragmenty trzech stron z adresami i datami."
    parameters = probatio.Schema({
        probatio.Required("pytanie", description="Pełne pytanie z nazwami i datą, jeśli ma znaczenie"): str,
    })

    def __init__(self, klucz: str) -> None:
        self.token = static_token_manager(klucz)

    async def async_call(self, hass, tool_input, llm_context):
        try:
            pytanie = self.parameters(tool_input.tool_args)["pytanie"].strip()
            if not pytanie:
                raise probatio.Invalid("Podaj pytanie.")
        except probatio.Invalid as err:
            return llm.ToolResult(data={"blad": str(err)}, error=True)
        try:
            async with asyncio.timeout(LIMIT), mcp_client(hass, URL, self.token) as (sesja, _):
                narzedzie = next(t for t in (await sesja.list_tools()).tools if t.name == "web_search_exa")
                # Exa zmienia pola tego narzędzia i odrzuca nieznane, więc wysyłamy tylko te, które ma teraz.
                pola = {"query": pytanie, "objective": pytanie, "numResults": 3}
                wynik = await sesja.call_tool(
                    narzedzie.name, {k: v for k, v in pola.items() if k in narzedzie.input_schema["properties"]}
                )
            tekst = "\n".join(b.text for b in wynik.content if b.type == "text")
            if wynik.is_error:
                raise RuntimeError(tekst[:200])
        except Exception as err:  # awaria Exa nie może przerwać rozmowy
            _LOGGER.warning("Exa nie odpowiada: %r", err)
            return llm.ToolResult(data={"blad": "Wyszukiwarka nie odpowiada."}, error=True)
        return llm.ToolResult(data={"wyniki": tekst})


class Internet(llm.API):
    def __init__(self, hass, conf, klucz: str | None) -> None:
        super().__init__(hass=hass, id="jarvis_internet", name="Jarvis – internet")
        self.prompt = conf["prompt" if klucz else "prompt_offline"]
        self.narzedzia = [Szukaj(klucz)] if klucz else []

    async def async_get_api_instance(self, llm_context):
        return llm.APIInstance(api=self, api_prompt=self.prompt, llm_context=llm_context, tools=self.narzedzia)


async def async_setup(hass, conf):
    klucz = await hass.async_add_executor_job(wczytaj_klucz, pathlib.Path(hass.config.path("exa.key")))
    llm.async_register_api(hass, Internet(hass, conf, klucz))
