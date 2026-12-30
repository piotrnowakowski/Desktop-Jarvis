"""Z katalogu repo w PowerShell:
docker run --rm --network none -v "$($PWD.Path)/homeassistant/custom_components:/config/custom_components:ro" -v "$($PWD.Path)/llm_config.yaml:/config/llm_config.yaml:ro" -v "$($PWD.Path)/testy/test_odprawa.py:/config/test.py:ro" --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.3 /config/test.py
"""

import asyncio
from datetime import datetime, time, timedelta
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import yaml
from custom_components.jarvis import CONFIG_SCHEMA, odprawa
from custom_components.jarvis.odzywanie import Kolejka
from custom_components.jarvis.t3 import T3API
from homeassistant.components.assist_satellite import AssistSatelliteEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.util import dt as dt_util

PL = ZoneInfo("Europe/Warsaw")
dt_util.set_default_time_zone(PL)
rano = datetime(2026, 12, 24, 8, tzinfo=PL)
noc = rano - timedelta(hours=5)
dlugi = "mcp:launch:" + "ab" * 40
vps, desktop = "11111111-aaaa", "22222222-bbbb"
yaml.SafeLoader.add_constructor("!include", lambda _, plik: {"VPS": vps, "desktop": desktop, "serwer": None} if plik.value == "maszyny.yaml" else {})
with open("/config/llm_config.yaml") as plik:
    conf = CONFIG_SCHEMA({"jarvis": yaml.safe_load(plik)})["jarvis"]["t3"]


def watek(tytul, status="completed", kiedy=noc, **pola):
    return dict(title=tytul, threadId=tytul, status=status, updatedAt=kiedy.isoformat(),
                createdBy="user", settled=False) | pola


class T3(llm.API):
    awaria = True
    odczyty = []

    async def async_get_api_instance(self, ctx):
        return self

    async def async_call_tool(self, narzedzie):
        args = narzedzie.tool_args
        maszyna = args.get("environmentId")
        if narzedzie.tool_name == "t3_thread_list":
            assert args["allProjects"]
            if maszyna == desktop:
                if self.awaria:
                    await asyncio.Event().wait()
                watki = [watek("Zaległy")]
            elif maszyna == vps:
                if "cursor" not in args:
                    return llm.ToolResult(data={"threads": [watek("Plan")], "nextCursor": 1})
                watki = [watek("Import", "failed", threadId=dlugi), watek("Agent", createdBy="agent"),
                         watek("Wczoraj", kiedy=rano - timedelta(hours=13))]
            else:
                assert "environmentId" not in args
                watki = [watek("Migracja", "waiting", waitingForInput=True),
                         watek("W tle", "waiting"), watek("Testy", "running", createdBy="agent")]
            return llm.ToolResult(data={"threads": watki})
        assert narzedzie.tool_name == "t3_thread_read" and args["limit"] == 1
        self.odczyty.append((maszyna, args["threadId"]))
        return llm.ToolResult(data={"thread": watek(args["threadId"]), "items": [{"text": "Wynik /tmp/test"}]})


async def test(hass):
    assert vps in T3API(hass, conf).prompt
    t3 = T3(hass=hass, id="jarvis_t3", name="T3")
    llm.async_register_api(hass, t3)
    kolejka = Kolejka(hass, [time(23), time(8)])
    llm.async_register_api(hass, kolejka)
    await kolejka.przypomnij("Poczta", za_sekund=3600)
    await kolejka.przypomnij("Jutro", za_sekund=86400)
    await kolejka.przypomnij("Minutnik", za_sekund=60)
    await odprawa.async_setup(hass, conf)
    ctx = llm.LLMContext("jarvis", None, "pl", "conversation", None)
    api = await llm.async_get_api(hass, "jarvis_odprawa", ctx)
    start = monotonic()
    wynik = await api.async_call_tool(llm.ToolInput("t3_co_mnie_ominelo", {}))
    print(f"Odprawa z zawieszoną maszyną: {monotonic() - start:.2f} s")
    assert monotonic() - start < 8
    dane = wynik.data
    assert [w["tytuł"] for w in dane["wątki"]] == ["Import", "Migracja", "Plan"], dane
    assert dane["wątki"][0]["wiadomość"] == "Wynik" and dane["wątki"][0]["threadId"] == dlugi
    assert t3.odczyty == [(vps, dlugi), (None, "Migracja"), (vps, "Plan")]
    assert dane["nadal_pracuje"] == 2 and dane["pozostałe_liczby_według_stanu"] == {"ma nową odpowiedź": 1}
    assert dane["niedostępne_maszyny"] == ["desktop"]
    assert dane["przypomnienia_na_dziś"] == [{"o": "09:00", "temat": "Poczta"}]
    t3.awaria = False
    po = odprawa.Odprawa(hass, conf)
    assert [w["tytuł"] for w in (await po.zbierz())["wątki"]] == ["Zaległy"]
    assert not (await po.zbierz())["wątki"]
    znacznik = await po.magazyn.async_load()
    assert (await po.zbierz("wczoraj"))["pozostałe_liczby_według_stanu"] == {"ma nową odpowiedź": 2}
    assert (await po.zbierz("20:00"))["pozostałe_liczby_według_stanu"] == {"ma nową odpowiedź": 1}
    stary = {n: noc.timestamp() - 7 * 86400 for n in znacznik}
    await po.magazyn.async_save(dict(stary))
    await po.zbierz("20:00")
    assert await po.magazyn.async_load() == stary, "odprawa od godziny nie może ukryć wcześniejszych wątków"
    await po.magazyn.async_save(znacznik)
    assert (await api.async_call_tool(llm.ToolInput("t3_co_mnie_ominelo", {"od": "25:00"}))).error

    ogloszenia = []
    kolejka.zegarek = lambda: SimpleNamespace(
        state="idle", last_changed=noc - timedelta(minutes=5), entity_id="assist_satellite.test",
        attributes={"supported_features": AssistSatelliteEntityFeature.START_CONVERSATION},
    )

    async def powiedz(call):
        ogloszenia.append(call.data["start_message"])

    hass.services.async_register("assist_satellite", "start_conversation", powiedz)
    for tytul in ("Plan", "Testy"):
        await kolejka.pilnuj(threadId=tytul, tytul=tytul)
    await kolejka.sprawdz(noc)
    await kolejka.dodaj(tekst="Spacer", czas=rano.timestamp())
    await kolejka.powiedz(noc)
    assert not ogloszenia
    await kolejka.powiedz(rano)
    await kolejka.powiedz(rano)
    await kolejka.powiedz(rano)
    assert ogloszenia == ["Wątki „Plan” i „Testy” mają nowe odpowiedzi.", "Przypomnienie: Spacer."], ogloszenia
    await kolejka.pilnuj(threadId="Solo", tytul="Solo")
    await kolejka.sprawdz(rano)
    await kolejka.powiedz(rano)
    assert ogloszenia[-1] == "Wątek „Solo” ma nową odpowiedź."


async def main():
    with TemporaryDirectory() as katalog, patch.object(dt_util, "now", return_value=rano):
        await test(HomeAssistant(katalog))


asyncio.run(main())
print("OK")
