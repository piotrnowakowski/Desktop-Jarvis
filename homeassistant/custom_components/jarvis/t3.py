"""T3 Code jako dodatkowe narzędzie Jarvisa.

Wpis MCP podpięty wprost blokuje każdą rozmowę, gdy T3 nie działa, i podaje
wszystkie narzędzia, także usuwanie i scalanie. Ta nakładka jest zawsze
dostępna i przepuszcza tylko narzędzia z listy.
"""

import asyncio
from copy import deepcopy
import dataclasses
from datetime import date
import json
import logging
import re
from typing import TYPE_CHECKING, Any, override
from uuid import uuid4

import probatio

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.helpers.event import async_track_utc_time_change
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

if TYPE_CHECKING:
    from homeassistant.components.conversation.chat_log import ChatLog, UserContent

try:
    from homeassistant.components.conversation.chat_log import current_chat_log
except ImportError:
    current_chat_log = None

MCP_TITLE = "T3 Code"
NOWY = "t3_thread_launch"
LIMIT_NOCNY = 2
_LOGGER = logging.getLogger(__name__)

# Wszystko spoza tej listy zmienia coś w T3 i wymaga zgody.
ODCZYT = {"t3_project_list", "t3_thread_list", "t3_thread_search", "t3_thread_read"}
BEZ_OGONKOW = str.maketrans("ąćęłńóśźż", "acelnoszz")
TAK = set("tak wyslij wysylaj slij dawaj jasne ok okej dobra dobrze pewnie zgoda potwierdzam smialo lec".split())
DOZWOLONE = TAK | {"no", "prosze", "to", "mozesz", "jarvis"}


def potwierdzenie(tekst: str) -> bool:
    slowa = re.findall(r"\w+", tekst.lower().translate(BEZ_OGONKOW))
    if " ".join(slowa) in {"mozesz wyslac", "zrob to", "zgadzam sie"}:
        return True
    return bool(TAK.intersection(slowa)) and set(slowa) <= DOZWOLONE


@dataclasses.dataclass
class Plan:
    tura: int
    prosba: "UserContent"
    wygasa: asyncio.TimerHandle
    od: int = dataclasses.field(init=False)
    operacje: list[tuple["T3Tool", llm.ToolInput]] = dataclasses.field(default_factory=list)
    blad: str | None = None

    def zgoda(self, chat: "ChatLog", agent: str | None) -> bool:
        if asyncio.get_running_loop().time() >= self.wygasa.when():
            return False
        if len(chat.content) <= self.tura or chat.content[self.tura] is not self.prosba:
            return False
        dialog = [
            c for c in chat.content[self.od:]
            # „Już przygotowuję.” razem z narzędziem trafia do rozmowy po planie, a to nie pytanie o zgodę.
            if c.role == "user" or (c.role == "assistant" and c.content and not c.tool_calls)
        ]
        if len(dialog) < 2 or len(dialog) % 2:
            return False
        pytanie, odpowiedz = dialog[0], dialog[-1]
        if not agent or not agent.startswith("conversation."):
            return False
        if pytanie.role != "assistant" or pytanie.agent_id != agent or pytanie.tool_calls:
            return False
        if not re.search(r"(?:^|[.!?])\s*wysłać\s*\?\s*$", pytanie.content, re.I):
            return False
        # Lokalna komenda „powtórz” w potoku Assist ma własny identyfikator agenta.
        for prosba, echo in zip(dialog[1:-1:2], dialog[2::2]):
            if prosba.role != "user" or echo.role != "assistant" or echo.content != pytanie.content:
                return False
            if echo.agent_id != "sentence_trigger" and not (
                echo.agent_id == agent and re.fullmatch(r"powt[oó]rz\W*", prosba.content, re.I)
            ):
                return False
        return odpowiedz.role == "user" and potwierdzenie(odpowiedz.content)


def czas_lokalny(dane: Any, klucz: str = "") -> Any:
    """Lokalizuje czasy T3 i pomija adresy wątków, które model czytał na głos."""
    if isinstance(dane, dict):
        return {
            k: czas_lokalny(v, k) for k, v in dane.items()
            if not (k == "link" and "threadId" in dane)
        }
    if isinstance(dane, list):
        return [czas_lokalny(v) for v in dane]
    # tylko pola czasu (createdAt, snoozedUntil): treść wiadomości zostaje, jak była
    if isinstance(dane, str) and klucz.endswith(("At", "Until")):
        if (czas := dt_util.parse_datetime(dane)) and czas.tzinfo:
            return dt_util.as_local(czas).isoformat(timespec="seconds")
    return dane


def _tekst_lokalny(blok: dict[str, Any]) -> dict[str, Any]:
    """Wynik bez structuredContent niesie dane jako JSON w tekście."""
    try:
        dane = json.loads(blok["text"])
    except (KeyError, ValueError):
        return blok
    tekst = json.dumps(czas_lokalny(dane), ensure_ascii=False, separators=(",", ":"))
    return {**blok, "text": tekst}


class T3API(llm.API):
    """Narzędzia T3 z wpisu MCP albo sama informacja, że T3 nie działa."""

    def __init__(self, hass: HomeAssistant, conf: dict[str, Any]) -> None:
        super().__init__(hass=hass, id="jarvis_t3", name=MCP_TITLE)
        self.conf = conf
        maszyny = ", ".join(
            f"{nazwa} „{ident}”" if ident else f"{nazwa} bez environmentId"
            for nazwa, ident in conf["maszyny"].items()
        )
        self.prompt = conf["prompt"].replace("{maszyny}", maszyny)
        self.wykonaj = Wykonaj()
        if NOWY in conf["tools"] and conf.get("kolejka_nocna", True):
            async_at_started(hass, self.wykonaj.noc.start)

    @override
    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        ids = {
            f"mcp-{entry.entry_id}"
            for entry in self.hass.config_entries.async_loaded_entries("mcp")
            if entry.title == MCP_TITLE
        }
        for api in llm.async_get_apis(self.hass):
            if api.id in ids:
                mcp = await api.async_get_api_instance(llm_context)
                return llm.APIInstance(
                    api=self,
                    api_prompt=self.prompt,
                    llm_context=llm_context,
                    # MCP dodaje do nazw przedrostek serwera, .tool to oryginał
                    tools=[
                        T3Tool(t.tool, self.wykonaj)
                        for t in mcp.tools
                        if t.tool.name in self.conf["tools"] and t.tool.name != self.wykonaj.name
                    ] + [self.wykonaj],
                    custom_serializer=mcp.custom_serializer,
                )
        return llm.APIInstance(
            api=self,
            api_prompt=self.conf["prompt_offline"],
            llm_context=llm_context,
            tools=[],
        )


class NocneWatki:
    """Tylko potwierdzone uruchomienia. Zgoda na pozostałe zmiany nie trafia na dysk."""

    def __init__(self):
        self.blokada = asyncio.Lock()
        self.wpisy = None

    async def start(self, hass):
        self.hass = hass
        self.magazyn = Store(hass, 1, "jarvis.noc", private=True, atomic_writes=True)
        dane = await self.magazyn.async_load()
        if dane is None:
            dane = {"dzien": dt_util.now().date().isoformat(), "wpisy": []}
        self.dzien = date.fromisoformat(dane["dzien"])
        wpisy = dane["wpisy"]
        if (not isinstance(wpisy, list) or len(wpisy) > LIMIT_NOCNY
                or any(not isinstance(w, dict) or not isinstance(w.get("clientRequestId"), str)
                       or not re.fullmatch("[0-9a-f]{32}", w["clientRequestId"]) for w in wpisy)):
            raise ValueError("Uszkodzona kolejka jarvis.noc.")
        self.wpisy = wpisy
        async_track_utc_time_change(hass, self.uruchom, minute=list(range(0, 60, 5)), second=0)
        await self.uruchom(dt_util.now())

    async def zapisz(self, dzien, wpisy):
        dane = {"dzien": dzien.isoformat(), "wpisy": wpisy}
        await self.magazyn.async_save(dane)
        if await self.magazyn.async_load() != dane:
            raise ValueError("Nie udało się zapisać kolejki.")
        self.dzien, self.wpisy = dzien, wpisy

    def sprawdz(self, dzien, liczba):
        if self.wpisy is None:
            raise ValueError("Kolejka nocna jest niedostępna.")
        dzis = self.wpisy if self.dzien == dzien else []
        if len(dzis) + liczba > LIMIT_NOCNY:
            raise ValueError(f"Limit to dwa nowe wątki na noc. Pozostało miejsc: {LIMIT_NOCNY - len(dzis)}.")
        return dzis

    async def dodaj(self, dzien, nowe):
        async with self.blokada:
            dzis = self.sprawdz(dzien, len(nowe))
            # Po utracie odpowiedzi T3 rozpoznaje ponowienie po tym samym identyfikatorze.
            wpisy = [tool.parameters({**d.tool_args, "clientRequestId": uuid4().hex}) for tool, d in nowe]
            await self.zapisz(dzien, dzis + wpisy)

    async def uruchom(self, czas):
        async with self.blokada:
            teraz = dt_util.as_local(czas)
            if not self.wpisy:
                return
            if self.dzien != teraz.date():
                _LOGGER.warning("Minął dzień startu %d nocnych wątków T3", len(self.wpisy))
                await self.zapisz(teraz.date(), [])
                return
            if teraz.hour < 3:
                return
            ctx = llm.LLMContext("jarvis", None, "pl", "conversation", None)
            api = await llm.async_get_api(self.hass, "jarvis_t3", ctx)
            tool = next((t for t in api.tools if t.name == NOWY), None)
            if tool is None:
                return
            for wpis in self.wpisy:
                try:
                    dane = llm.ToolInput(NOWY, tool.parameters(deepcopy(wpis)))
                    wynik = await tool.wywolaj(self.hass, dane, ctx)
                    if wynik.error:
                        raise ValueError
                except (HomeAssistantError, probatio.Invalid, ValueError):
                    _LOGGER.warning("Brak potwierdzenia startu nocnego wątku T3, ponowię za 5 minut")
                    continue
                await self.zapisz(self.dzien, [w for w in self.wpisy if w != wpis])


class Wykonaj(llm.Tool):
    integration = "jarvis"
    name = "t3_wykonaj"
    description = "Po zgodzie na „Wysłać?” wykonuje raz wszystkie przygotowane zmiany tej rozmowy."

    def __init__(self) -> None:
        self.plany: dict[str, Plan] = {}
        self.noc = NocneWatki()

    def przygotuj(self, narzedzie: "T3Tool", dane: llm.ToolInput) -> llm.ToolResult:
        chat = current_chat_log.get() if current_chat_log else None
        if not (
            chat and chat.conversation_id and chat.turn_start < len(chat.content)
            and chat.content[chat.turn_start].role == "user"
        ):
            return llm.ToolResult(data={"blad": "Brak historii rozmowy. Zmiany w T3 niedostępne."}, error=True)
        klucz = chat.conversation_id
        prosba = chat.content[chat.turn_start]
        plan = self.plany.get(klucz)
        if not plan or plan.prosba is not prosba:
            if plan:
                plan.wygasa.cancel()
            wygasa = asyncio.get_running_loop().call_later(300, self.plany.pop, klucz, None)
            plan = self.plany[klucz] = Plan(chat.turn_start, prosba, wygasa)
        if plan.blad:
            return llm.ToolResult(data={"blad": plan.blad}, error=True)
        plan.od = len(chat.content)
        plan.operacje.append((narzedzie, deepcopy(dane)))
        termin = {}
        teraz = dt_util.now()
        nowe = sum(t.name == NOWY for t, _ in plan.operacje)
        if nowe and teraz.hour < 3:
            try:
                self.noc.sprawdz(teraz.date(), nowe)
            except ValueError as err:
                plan.operacje.clear()
                plan.blad = f"Anulowano cały plan. {err}"
                return llm.ToolResult(data={"blad": plan.blad}, error=True)
            termin = {"start": "dziś 03:00"}
        return llm.ToolResult(data={
            **termin,
            "przygotowano": [
                {"narzedzie": d.tool_name, "argumenty": deepcopy(d.tool_args)} for _, d in plan.operacje
            ],
            "uwaga": "Nic jeszcze nie wysłano. Każde wywołanie w tej turze dodaje zmianę."
            " Streść wszystkie przygotowane zmiany i zapytaj „Wysłać?”.",
        })

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        self.parameters(tool_input.tool_args)
        chat = current_chat_log.get() if current_chat_log else None
        # HA wywołuje narzędzia równolegle. Zużyj plan przed pierwszym await.
        plan = self.plany.get(chat.conversation_id) if chat else None
        if plan and plan.blad:
            return llm.ToolResult(data={"blad": plan.blad}, error=True)
        if plan:
            del self.plany[chat.conversation_id]
            plan.wygasa.cancel()
        if not plan or not plan.zgoda(chat, llm_context.agent_id):
            return llm.ToolResult(data={
                "blad": "Nie wykonano. Brak aktualnej zgody. Przygotuj zmiany od nowa i zapytaj „Wysłać?”."
            }, error=True)
        teraz = dt_util.now()
        nocne = [(t, d) for t, d in plan.operacje if t.name == NOWY and teraz.hour < 3]
        if nocne:
            try:
                await self.noc.dodaj(teraz.date(), nocne)
            except (HomeAssistantError, OSError, ValueError, probatio.Invalid) as err:
                return llm.ToolResult(data={"blad": f"Nie wykonano planu. {err}"}, error=True)
        wyniki = []
        for narzedzie, dane in plan.operacje:
            try:
                if nocne and narzedzie.name == NOWY:
                    wynik = llm.ToolResult(data={"zapisano_na": "dziś 03:00", "uruchomiono": False})
                else:
                    wynik = await narzedzie.wywolaj(hass, dane, llm_context)
            except (HomeAssistantError, probatio.Invalid) as err:
                wynik = llm.ToolResult(data={"blad": str(err)}, error=True)
            wyniki.append({"narzedzie": dane.tool_name, "wynik": wynik.data, "blad": wynik.error})
        return llm.ToolResult(data={"wyniki": wyniki}, error=any(w["blad"] for w in wyniki))


class T3Tool(llm.Tool):
    """Narzędzie MCP, którego awaria nie przerywa rozmowy."""

    integration = "jarvis"

    def __init__(self, tool: llm.Tool, wykonaj: Wykonaj) -> None:
        self._tool = tool
        self.wykonaj = wykonaj
        self.name = tool.name
        self.title = tool.title
        self.description = tool.description
        self.parameters = tool.parameters
        self.annotations = tool.annotations

    @override
    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        odczyt = self.name in ODCZYT or (
            self.name == "t3_pending_request" and tool_input.tool_args.get("action") in ("list", "read")
        )
        if not odczyt:
            argumenty = self.parameters(tool_input.tool_args)
            return self.wykonaj.przygotuj(self, dataclasses.replace(tool_input, tool_args=argumenty))
        return await self.wywolaj(hass, tool_input, llm_context)

    async def wywolaj(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        try:
            wynik = await self._tool.async_call(hass, tool_input, llm_context)
        except (HomeAssistantError, probatio.Invalid):
            raise
        except Exception as err:  # np. KeyError po wygaśnięciu logowania
            raise HomeAssistantError(f"T3 Code nie odpowiada: {err!r}") from err
        # MCP podaje ten sam wynik dwa razy, a model płaci za każdy znak.
        dane = czas_lokalny(wynik.data.get("structuredContent") or wynik.data)
        if "structuredContent" not in wynik.data and "content" in dane:
            dane["content"] = [_tekst_lokalny(blok) for blok in dane["content"]]
        return dataclasses.replace(wynik, data=dane)
