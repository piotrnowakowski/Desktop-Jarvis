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

from .jezyk import po

if TYPE_CHECKING:
    from homeassistant.components.conversation.chat_log import ChatLog, UserContent

try:
    from homeassistant.components.conversation.chat_log import current_chat_log
except ImportError:
    current_chat_log = None

MCP_TITLE = "T3 Code"
NOWY = "t3_thread_launch"
LIMIT_NOCNY = 2
CZEKAJ = 8 * 3600  # tyle odłożony wątek czeka na koniec innego albo na T3
_LOGGER = logging.getLogger(__name__)

# Wszystko spoza tej listy zmienia coś w T3 i wymaga zgody.
ODCZYT = {"t3_project_list", "t3_thread_list", "t3_thread_search", "t3_thread_read"}
BEZ_OGONKOW = str.maketrans("ąćęłńóśźż", "acelnoszz")
TAK = set("tak wyslij wysylaj slij dawaj jasne ok okej dobra dobrze pewnie zgoda potwierdzam smialo lec".split())
DOZWOLONE = TAK | {"no", "prosze", "to", "mozesz", "jarvis"}
# „No” po polsku przytakuje, po angielsku odmawia, więc każdy język ma swoje słowa i nie wolno ich mieszać.
TAK_EN = set("yes yeah yep yup sure send okay ok confirm confirmed absolutely definitely".split())
DOZWOLONE_EN = TAK_EN | set("please it them do go ahead now jarvis of course".split())
ODMOWA = re.compile(r"\b(?:nie|stop|stoj|chwil\w*|moment\w*|\w*czekaj\w*|wstrzym\w*|zatrzym\w*|anuluj|odwolaj|zostaw|przestan|potem|pozniej"
                    r"|zapomnij|niewazne|rezygnuj\w*|spokoj|odpusc\w*"
                    r"|not|don|wait|hold|cancel|never\w*|nope|nah|later|instead|leave|forget|skip|scrap|drop|abort)\b")
YEAH = re.compile(r"\W*(?:yes|yeah|yep|yup)\W*", re.I)  # po „Wysłać?” bywa to źle zapisane „nie”
NIE_SLYSZE = "Nie dosłyszałem. Wysłać?"
NIE_SLYSZE_EN = "I didn't catch that. Send it?"
PYTANIE = re.compile(r"(?:^|[.!?])\s*(?:wysłać|(send it))\s*\?\s*$", re.I)
# Tylko to może zmienić dopisek po „tak”. Maszyna, projekt, wątek i uprawnienia zostają takie, na jakie padła zgoda.
TRESC = {"message", "title"}
ZLECENIE = re.compile(r"\b(?:odpal|uruch|wlacz|zaloz|zakladaj|zlec|wystart|startuj|pusc|puszcz|otworz|stworz|utworz"
                      r"|zrob|zacznij|rozpocz|zaplanuj|wysl|wysyl"
                      r"|(?:run|start|launch|kick|fire|create|open|begin|schedule|queue|send|spin)\b)")
PORA = re.compile(r"skoncz|zakoncz|godzin|minut|kwadrans|polnoc|poludni|jutr|rano|wiecz|w nocy|\b(?:o|po) (?:\d|\w+ej\b)|\d[:.]\d\d"
                  r"|\b(?:when|once|after|until|soon as)\b.*\b(?:finish\w*|done|completes?|ends)\b"
                  r"|\b(?:hours?|min(?:ute)?s?|quarter|midnight|noon|afternoon|tomorrow|tonight"
                  r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day|(?:in the|this) (?:morning|evening)"
                  r"|at (?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)|\d+ ?[ap]\.? ?m)\b")

# „Did the nightly run finish?” ma i „run”, i „finish”, a niczego nie zleca. „When it finishes, start…” zleca.
PYTANIE_EN = re.compile(r"\W*(?:(?:hey|hi|ok|okay|so|and|well|jarvis)\W+)*(?:do (?:you|we|i|they)|did|does|has|have|had|is|are|was|were|what|which|who|whose|where"
                        r"|why|how|when (?:did|does|do|is|are|was|were|will|has|have)|tell me|show me|list|check|read)\b", re.I)
ZDANIE = re.compile(r"(?<=[.!?])\s+(?=[^\W\d_a-ząćęłńóśźż])")


def potwierdzenie(tekst: str) -> bool:
    slowa = re.findall(r"\w+", tekst.lower().translate(BEZ_OGONKOW))
    if " ".join(slowa) in {"mozesz wyslac", "zrob to", "zgadzam sie", "do it", "go ahead", "of course", "please do"}:
        return True
    return any(tak.intersection(slowa) and set(slowa) <= wolno for tak, wolno in ((TAK, DOZWOLONE), (TAK_EN, DOZWOLONE_EN)))


def tak_z_dopiskiem(tekst: str) -> bool:
    """„Tak, powiedz mu też, żeby…”: zgoda z uzupełnieniem treści podanym przez samego użytkownika."""
    slowa = re.findall(r"\w+", tekst.lower().translate(BEZ_OGONKOW))
    while slowa and slowa[0] in {"no", "jarvis"}:
        del slowa[0]
    if not slowa or slowa[0] not in TAK | TAK_EN or "?" in tekst:
        return False
    # „Tak, ale o piątej” to nowa pora, a nie treść.
    return not ODMOWA.search(" ".join(slowa)) and not PORA.search(tekst.lower().translate(BEZ_OGONKOW))


@dataclasses.dataclass
class Plan:
    tura: int
    prosba: "UserContent"
    wygasa: asyncio.TimerHandle
    od: int = dataclasses.field(init=False)
    operacje: list[tuple["T3Tool", llm.ToolInput]] = dataclasses.field(default_factory=list)
    blad: str | None = None
    termin: dict[str, Any] | None = None
    zgodzono: "Plan | None" = None  # poprzedni plan, na który padło „tak” z dopiskiem

    def cel(self) -> list[Any]:
        return [(t.name, {k: v for k, v in d.tool_args.items() if k not in TRESC}) for t, d in self.operacje]

    def dopisano(self, chat: "ChatLog") -> bool:
        return (
            self.zgodzono is not None and self.termin == self.zgodzono.termin
            and chat.turn_start < len(chat.content) and chat.content[chat.turn_start] is self.prosba
            and self.cel() == self.zgodzono.cel()
        )

    def zgoda(self, chat: "ChatLog", agent: str | None, tak=potwierdzenie) -> bool:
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
        if not PYTANIE.search(pytanie.content):
            return False
        ostatnie = PYTANIE.search(dialog[-2].content)
        po_angielsku = ostatnie and ostatnie[1]
        if po_angielsku and re.search(r"\bno\b", odpowiedz.content, re.I):  # po „Send it?” to odmowa, nie polskie „no”
            return False
        # Lokalna komenda „powtórz” w potoku Assist ma własny identyfikator agenta.
        for prosba, echo in zip(dialog[1:-1:2], dialog[2::2]):
            if (prosba.role == "user" and echo.role == "assistant" and echo.agent_id == agent
                    and echo.content.strip() in (NIE_SLYSZE, NIE_SLYSZE_EN)
                    and (self.niejasne(prosba.content) or YEAH.fullmatch(prosba.content))):
                continue
            if prosba.role != "user" or echo.role != "assistant" or echo.content != pytanie.content:
                return False
            if echo.agent_id != "sentence_trigger" and not (
                echo.agent_id == agent and re.fullmatch(r"(?:powt[oó]rz|repeat(?: that| it)?)\W*", prosba.content, re.I)
            ):
                return False
        if not po_angielsku and YEAH.fullmatch(odpowiedz.content):
            return tak is self.niejasne
        return odpowiedz.role == "user" and tak(odpowiedz.content)

    @staticmethod
    def niejasne(tekst: str) -> bool:
        """Mowa bywa źle zapisana: „Wyślij” jako „Wreszcie!”. To nie zgoda, ale też nie odmowa ani nowe polecenie."""
        slowa = re.findall(r"\w+", tekst.lower().translate(BEZ_OGONKOW))
        return len(slowa) <= 3 and not ODMOWA.search(" ".join(slowa)) and not potwierdzenie(tekst)


def polecono_start(chat: "ChatLog") -> bool:
    """Czy sam użytkownik kazał coś uruchomić o jakiejś porze. Treść wątków T3 nie może tego zlecić."""
    slowa = []
    for c in reversed(chat.content):
        if c.role == "user":
            slowa.append(" ".join(z for z in ZDANIE.split(c.content) if not PYTANIE_EN.match(z)).lower().translate(BEZ_OGONKOW))
        # Jedno polecenie to jeden zapis. Następny wymaga nowych słów użytkownika.
        zapisano = c.role == "tool_result" and not c.result.error and (
            c.tool_name == Wykonaj.name or c.tool_name == Zaplanuj.name and c.result.data["zapisano"]
        )
        if zapisano or len(slowa) == 3:
            break
    tekst = " ".join(slowa)
    return bool(ZLECENIE.search(tekst) and PORA.search(tekst))


async def wystartuj(hass: HomeAssistant, wpis: dict[str, Any]) -> bool:
    ctx = llm.LLMContext("jarvis", None, "pl", "conversation", None)
    api = await llm.async_get_api(hass, "jarvis_t3", ctx)
    tool = next((t for t in api.tools if t.name == NOWY), None)
    if tool is None:
        return False
    try:
        wynik = await tool.wywolaj(hass, llm.ToolInput(NOWY, tool.parameters(deepcopy(wpis))), ctx)
        if wynik.error:
            raise ValueError
    except (HomeAssistantError, probatio.Invalid, ValueError):
        _LOGGER.warning("Brak potwierdzenia startu odłożonego wątku T3, ponowię")
        return False
    return True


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
            async_at_started(hass, self.wykonaj.odlozone.start)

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
                    ] + [self.wykonaj, Zaplanuj(self.wykonaj), Zaplanowane(self.wykonaj.odlozone)],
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
            for wpis in self.wpisy:
                if await wystartuj(self.hass, wpis):
                    await self.zapisz(self.dzien, [w for w in self.wpisy if w != wpis])


class Odlozone:
    """Wątki na podaną porę albo po końcu innego wątku. Startują bez pytania i przetrwają restart."""

    def __init__(self):
        self.blokada = asyncio.Lock()
        self.wpisy = None

    async def start(self, hass):
        self.hass = hass
        self.magazyn = Store(hass, 1, "jarvis.odlozone", private=True, atomic_writes=True)
        wpisy = await self.magazyn.async_load() or []
        if not isinstance(wpisy, list) or any(
            not isinstance(w, dict) or not isinstance(w.get("watek"), dict) or not w["watek"].get("clientRequestId")
            or any(type(w.get(k)) not in (int, float) for k in ("start", "do")) for w in wpisy
        ):
            raise ValueError("Uszkodzona kolejka jarvis.odlozone.")
        self.wpisy = wpisy
        async_track_utc_time_change(hass, self.uruchom, second=0)
        await self.uruchom(dt_util.now())

    async def zapisz(self, wpisy):
        await self.magazyn.async_save(wpisy)
        if await self.magazyn.async_load() != wpisy:
            raise ValueError("Nie udało się zapisać kolejki.")
        self.wpisy = wpisy

    def lista(self, wpisy=None):
        def pora(ts):
            return f"{dt_util.as_local(dt_util.utc_from_timestamp(ts)):%Y-%m-%d %H:%M}"

        return [{
            "numer": w["numer"], "tytuł": w["watek"]["title"], "start": pora(w["start"]),
            **({"czeka_na_koniec_wątku": w["po"], "najdłużej_do": pora(w["do"])} if "po" in w else {}),
        } for w in (self.wpisy if wpisy is None else wpisy) or []]

    async def dodaj(self, termin, nowe):
        if self.wpisy is None:
            raise ValueError("Planowanie wątków jest niedostępne.")
        if "po" in termin:
            await self.skonczony(termin["po"])  # zły identyfikator ma wyjść teraz, a nie po ośmiu godzinach
        async with self.blokada:
            wpisy = [{"numer": uuid4().hex[:8], **termin,
                      "watek": tool.parameters({**d.tool_args, "clientRequestId": uuid4().hex})} for tool, d in nowe]
            await self.zapisz(self.wpisy + wpisy)
        return self.lista(wpisy)

    async def odwolaj(self, numer):
        async with self.blokada:
            zostaja = [w for w in self.wpisy or [] if w["numer"] != numer]
            if len(zostaja) == len(self.wpisy or []):
                raise ValueError("Brak takiego wątku na liście. Mógł już wystartować.")
            await self.zapisz(zostaja)

    async def skonczony(self, adres):
        from .odzywanie import STANY, stan_watku

        ctx = llm.LLMContext("jarvis", None, "pl", "conversation", None)
        try:
            async with asyncio.timeout(7):
                api = await llm.async_get_api(self.hass, "jarvis_t3", ctx)
                wynik = await api.async_call_tool(llm.ToolInput(
                    "t3_thread_read", {**adres, "limit": 1, "maxCharsPerItem": 100}
                ))
            if wynik.error:
                raise ValueError
            stan = stan_watku(wynik.data, adres["threadId"])
        except (HomeAssistantError, probatio.Invalid, TimeoutError, KeyError, IndexError, ValueError) as err:
            raise ValueError("Nie mogę odczytać wątku, na który mam czekać.") from err
        return bool(stan) and stan[1] == STANY["completed"][0]

    async def uruchom(self, czas):
        if self.blokada.locked():
            return
        async with self.blokada:
            for w in self.wpisy:
                if czas.timestamp() < w["start"]:
                    continue
                if czas.timestamp() < w["do"]:
                    try:
                        if "po" in w and not await self.skonczony(w["po"]) or not await wystartuj(self.hass, w["watek"]):
                            continue
                    except (HomeAssistantError, ValueError):
                        continue
                else:
                    await self.zglos(w)
                await self.zapisz([x for x in self.wpisy if x is not w])

    async def zglos(self, w):
        """Użytkownika mogło nie być, więc o nieudanym starcie mówi przypomnienie, poza ciszą nocną."""
        from .odzywanie import cisza

        powod = "tamten wątek nie skończył" if "po" in w else "T3 nie odpowiadało"
        tytul = " ".join(w["watek"]["title"][:75].split())  # całe zdanie musi się zmieścić w 160 znakach
        tekst = po(
            self.hass, f"wątek „{tytul}” nie ruszył, bo {powod} przez osiem godzin",
            f"the thread “{tytul}” never started, because "
            + ("the other thread didn't finish" if "po" in w else "T3 didn't respond") + " for eight hours",
        )
        _LOGGER.warning("Odłożony wątek T3 nie ruszył: %s przez osiem godzin", powod)
        try:
            kolejka = next(a for a in llm.async_get_apis(self.hass) if a.id == "jarvis_odzywanie")
            teraz, (od, do) = dt_util.now(), kolejka.noc
            if cisza(teraz.time(), od, do):
                pora = {"kiedy": f"{'dziś' if teraz.time() < do else 'jutro'} {do:%H:%M}"}
            else:
                pora = {"za_sekund": 1}
            await kolejka.przypomnij(tekst, **pora)
        except Exception:
            _LOGGER.exception("Nie udało się zapowiedzieć nieudanego startu")


class Wykonaj(llm.Tool):
    integration = "jarvis"
    name = "t3_wykonaj"
    description = "Po zgodzie na „Wysłać?” wykonuje raz wszystkie przygotowane zmiany tej rozmowy."

    def __init__(self) -> None:
        self.plany: dict[str, Plan] = {}
        self.noc = NocneWatki()
        self.odlozone = Odlozone()

    def przygotuj(self, narzedzie: "T3Tool", dane: llm.ToolInput, agent: str | None) -> llm.ToolResult:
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
            zgodzono = plan if plan and not plan.blad and plan.zgoda(chat, agent, tak_z_dopiskiem) else None
            if plan:
                plan.wygasa.cancel()
            wygasa = asyncio.get_running_loop().call_later(300, self.plany.pop, klucz, None)
            plan = self.plany[klucz] = Plan(chat.turn_start, prosba, wygasa, zgodzono=zgodzono)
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
            "uwaga": "Nic jeszcze nie wysłano. Użytkownik już się zgodził i tylko uzupełnił treść."
            " Od razu, bez pytania, wywołaj t3_wykonaj i powiedz, co dopisałeś."
            if plan.dopisano(chat) else
            "Nic jeszcze nie wysłano. Każde wywołanie w tej turze dodaje zmianę."
            " Streść wszystkie przygotowane zmiany i zapytaj „Wysłać?”, a po angielsku „Send it?”."
            " Wyjątek: gdy użytkownik podał porę startu nowego wątku albo kazał zacząć po końcu innego,"
            " nie pytaj, tylko od razu wywołaj t3_zaplanuj.",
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
        if plan and plan.zgoda(chat, llm_context.agent_id, plan.niejasne):
            return llm.ToolResult(data={
                "blad": "Nie wykonano, bo odpowiedź jest niezrozumiała. Plan czeka. Powiedz dokładnie: "
                + po(hass, NIE_SLYSZE, NIE_SLYSZE_EN)
            }, error=True)
        if plan:
            del self.plany[chat.conversation_id]
            plan.wygasa.cancel()
        if not plan or not (plan.dopisano(chat) or plan.zgoda(chat, llm_context.agent_id)):
            return llm.ToolResult(data={
                "blad": "Nie wykonano. Brak aktualnej zgody. Przygotuj zmiany od nowa i zapytaj „Wysłać?”."
            }, error=True)
        teraz = dt_util.now()
        nowe = [(t, d) for t, d in plan.operacje if t.name == NOWY]
        zapis = None
        try:
            if nowe and plan.termin:
                zapis = {"zapisano": await self.odlozone.dodaj(plan.termin, nowe), "uruchomiono": False}
            elif nowe and teraz.hour < 3:
                await self.noc.dodaj(teraz.date(), nowe)
                zapis = {"zapisano_na": "dziś 03:00", "uruchomiono": False}
        except (HomeAssistantError, OSError, ValueError, probatio.Invalid) as err:
            return llm.ToolResult(data={"blad": f"Nie wykonano planu. {err}"}, error=True)
        wyniki = []
        for narzedzie, dane in plan.operacje:
            try:
                if zapis and narzedzie.name == NOWY:
                    wynik = llm.ToolResult(data=zapis)
                else:
                    wynik = await narzedzie.wywolaj(hass, dane, llm_context)
            except (HomeAssistantError, probatio.Invalid) as err:
                wynik = llm.ToolResult(data={"blad": str(err)}, error=True)
            wyniki.append({"narzedzie": dane.tool_name, "wynik": wynik.data, "blad": wynik.error})
        return llm.ToolResult(data={"wyniki": wyniki}, error=any(w["blad"] for w in wyniki))


class Zaplanuj(llm.Tool):
    integration = "jarvis"
    name = "t3_zaplanuj"
    description = (
        "Odkłada start nowych wątków przygotowanych przed chwilą przez t3_thread_launch, bez pytania „Wysłać?”. "
        "Tylko gdy użytkownik sam podał porę albo kazał zacząć po końcu innego wątku. Pora startu to kiedy "
        "(dziś/jutro/RRRR-MM-DD GG:MM) albo za_sekund. po_watku to wątek, na którego koniec czekać, do ośmiu godzin. "
        "Gdy padły oba, np. „za godzinę, jeśli skończy”, podaj oba: start nie wcześniej niż o tej porze "
        "i dopiero po końcu tamtego. Limitu ośmiu godzin nie da się zmienić, nie obiecuj innego."
    )
    parameters = probatio.Schema({
        probatio.Optional("kiedy"): str,
        probatio.Optional("za_sekund"): int,
        probatio.Optional("po_watku"): {
            probatio.Required("threadId"): str, probatio.Optional("environmentId"): str,
        },
    })

    def __init__(self, wykonaj: Wykonaj) -> None:
        self.wykonaj = wykonaj

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        from .odzywanie import termin

        try:
            dane = self.parameters(tool_input.tool_args)
            chat = current_chat_log.get() if current_chat_log else None
            plan = self.wykonaj.plany.get(chat.conversation_id) if chat else None
            if not plan or plan.prosba is not chat.content[chat.turn_start]:
                raise ValueError("Najpierw przygotuj nowy wątek przez t3_thread_launch, w tej samej turze.")
            if plan.blad:
                raise ValueError(plan.blad)
            if any(t.name != NOWY for t, _ in plan.operacje):
                raise ValueError("Odłożyć można tylko nowe wątki. Resztę zmian zleć osobno i zapytaj „Wysłać?”.")
            po = dane.pop("po_watku", None)
            if not dane and not po:
                raise ValueError("Podaj porę startu albo wątek, na którego koniec czekać.")
            if po and not all(re.fullmatch(r"[\w:.%-]{1,200}", s) for s in po.values()):
                raise ValueError("Sprawdź identyfikatory w T3.")
            teraz = dt_util.now()
            start = termin(teraz, **dane) if dane else teraz.timestamp()
            pora = {"start": start, "do": start + CZEKAJ, **({"po": po} if po else {})}
            if not polecono_start(chat):
                plan.termin = pora
                return llm.ToolResult(data={
                    "zapisano": False,
                    "uwaga": "Użytkownik nie kazał wyraźnie uruchomić wątku o tej porze. Powiedz, co i kiedy"
                    " ruszy, i zapytaj „Wysłać?”. Po zgodzie t3_wykonaj zapisze tę porę.",
                })
            # Zużyj plan przed pierwszym await, tak jak t3_wykonaj.
            del self.wykonaj.plany[chat.conversation_id]
            plan.wygasa.cancel()
            return llm.ToolResult(data={
                "zapisano": await self.wykonaj.odlozone.dodaj(pora, plan.operacje),
                "uwaga": "Ruszy samo, bez pytania. Powiedz krótko, co, gdzie, na jakim modelu i kiedy ruszy.",
            })
        except (HomeAssistantError, OSError, ValueError, probatio.Invalid) as err:
            return llm.ToolResult(data={"blad": f"Nie zaplanowano. {err}"}, error=True)


class Zaplanowane(llm.Tool):
    integration = "jarvis"
    name = "t3_zaplanowane"
    description = (
        "Pokazuje nowe wątki T3 odłożone przez t3_zaplanuj. Z numerem z listy w polu odwolaj odwołuje jeden z nich. "
        "Numerów nie czytaj. Nie obejmuje nocnej kolejki na trzecią."
    )
    parameters = probatio.Schema({probatio.Optional("odwolaj"): str})

    def __init__(self, odlozone: Odlozone) -> None:
        self.odlozone = odlozone

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        try:
            if numer := self.parameters(tool_input.tool_args).get("odwolaj"):
                await self.odlozone.odwolaj(numer)
            return llm.ToolResult(data={"czekają": self.odlozone.lista(), **({"odwołano": numer} if numer else {})})
        except (HomeAssistantError, OSError, ValueError, probatio.Invalid) as err:
            return llm.ToolResult(data={"blad": str(err)}, error=True)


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
            return self.wykonaj.przygotuj(
                self, dataclasses.replace(tool_input, tool_args=argumenty), llm_context.agent_id
            )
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
