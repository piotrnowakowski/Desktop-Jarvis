"""Bez sieci i telewizora, z katalogu repo w PowerShell:
docker run --rm --network none -v "$($PWD.Path)/homeassistant/custom_components:/config/custom_components:ro" -v "$($PWD.Path)/testy:/testy:ro" -v "$($PWD.Path)/llm_config.yaml:/config/llm_config.yaml:ro" -e PYTHONPATH=/config --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.3 /testy/test_youtube.py
"""

import asyncio
import json
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from custom_components.jarvis import CONFIG_SCHEMA, youtube
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from yt_dlp import YoutubeDL

yaml.SafeLoader.add_constructor("!include", lambda *_: {})
with open("/config/llm_config.yaml", encoding="utf-8") as plik:
    conf = CONFIG_SCHEMA({"jarvis": yaml.safe_load(plik)})["jarvis"]

KANAL = "UC4QobU6STFB0P71PMvOGN5A"
FILM = {"id": "jNQXAC9IVRw", "title": "Me at the zoo", "duration": 19,
        "channel_id": KANAL, "channel": "Jawed", "uploader_id": "@jawed"}

for prosba, autor in (
    ("książula", "KSIĄŻULO"), ("Roberta Makłowicza", "Robert Makłowicz"),
    ("historię bez cenzury", "Historia bez cenzury"), ("Krzysztofa Gąciarza", "Krzysztof Gonciarz"),
    ("Krzysztof Gąciarz", "Krzysztof Gonciarz"), ("naukę, to lubię", "Nauka. To Lubię"),
    ("planetę abstrakcję", "Planeta Abstrakcja"), ("uwaga, naukowy bełkot", "Uwaga! Naukowy Bełkot"),
    ("Mietczyńskiego", "mietczynski"),
):
    assert youtube.dopasowanie({"channel": autor}, prosba), prosba
    assert not youtube.dopasowanie({"channel": autor}, "@" + prosba)

assert not youtube.dopasowanie({"channel": "Krzysztof Gonciarz"}, "Adam Gąciarz")
assert not youtube.dopasowanie({"channel": "Książulo Shorts"}, "Książula i spółka")


def szukaj(url, download):
    assert not download
    if url in ("ytsearch12:OjWojtka", "ytsearch12:Oj Wojtka"):
        return {"entries": [dict(FILM, channel="ojwojtek", uploader_id="@ojwojtek")]}
    if url in ("ytsearch12:Friza", "ytsearch12:Friz", "ytsearch12:@friz"):
        return {"entries": [dict(FILM, channel="Karol Friz Wiśniewski", uploader_id="@frizoluszek")]}
    if url == "ytsearch12:Jacka":
        return {"entries": [dict(FILM, channel="Jacek Nowak", uploader_id="@jnowak"),
                            dict(FILM, channel="Jacek Kowalski", uploader_id="@jkowalski", channel_id="UC" + "2" * 22)]}
    if url == "ytsearch12:Książula":
        return {"entries": [dict(FILM, channel="Książul", uploader_id="@ksiazul"),
                            dict(FILM, channel="Książulo", uploader_id="@ksiazulo", channel_id="UC" + "2" * 22)]}
    if url == f"https://www.youtube.com/channel/{KANAL}/videos":
        return {"channel_id": KANAL, "channel": "Jawed", "entries": [
            dict(FILM, live_status="is_upcoming"), dict(FILM, availability="private"),
            dict(FILM, url="/shorts/abcdefghijk"), dict(FILM, id="12345678901")]}
    assert url.startswith("ytsearch12:")
    return {"entries": [dict(FILM, id="98765432101", title="Me at the zoo 20 years later"),
                        dict(FILM, id="98765432102", title="Me at the zoo 2", uploader_id="@jawed7395",
                             channel_id="UC" + "1" * 22),
                        FILM, dict(FILM, id="abcdefghijk", channel="Inny", uploader_id="@inny",
                                   channel_id="UC" + "0" * 22, title="Tylko u mnie")]}


async def test(katalog):
    hass = HomeAssistant(katalog)
    assert "jarvis_youtube" in conf["claude"]["llm_hass_api"]
    await youtube.async_setup(hass, conf["youtube"])
    ctx = llm.LLMContext("anthropic", Context(), "pl", "conversation", None)
    assert not (await llm.async_get_api(hass, "jarvis_youtube", ctx)).tools
    tv, cast = conf["youtube"]["tv"], conf["youtube"]["cast"]
    hass.states.async_set(tv, "off")
    hass.states.async_set(cast, "off")
    api = await llm.async_get_api(hass, "jarvis_youtube", ctx)
    polecenia = []

    async def steruj(call):
        assert call.context == ctx.context
        polecenia.append(call.data)
        if call.service == "turn_on":
            hass.states.async_set(tv, "on")
        elif call.data["entity_id"] == tv:
            assert call.data["media_content_type"] == "url"
            hass.states.async_set(tv, "on", {"app_id": "com.google.android.youtube.tv"})
        else:
            assert call.data["media_content_type"] == "cast" and call.data["entity_id"] == cast
            dane = json.loads(call.data["media_content_id"])
            assert dane["app_name"] == "youtube"
            hass.states.async_set(cast, "playing", {"media_content_id": "inny-film01"})
            if potwierdz:
                hass.loop.call_later(.01, hass.states.async_set, cast, "playing", {"media_content_id": dane["media_id"]})

    for usluga in ("turn_on", "play_media"):
        hass.services.async_register("media_player", usluga, steruj)

    async def wolaj(akcja="odtworz", **args):
        polecenia.clear()
        wynik = await api.async_call_tool(llm.ToolInput("youtube", {"akcja": akcja, **args}))
        print(args, wynik.data, polecenia)
        return wynik

    potwierdz = True
    with patch.object(youtube, "async_should_expose", return_value=True) as dostep, \
            patch.object(YoutubeDL, "extract_info", side_effect=szukaj):
        assert (await wolaj("aplikacja")).data == {"otwarto": "YouTube"}
        assert polecenia[0]["media_content_id"] == "https://www.youtube.com"
        assert "uwaga" in (await wolaj("kanal", kanal="@jawed")).data
        assert polecenia[0]["media_content_id"].endswith("/channel/" + KANAL)
        hass.states.async_set(tv, "off")
        assert (await wolaj(kanal="Jawed")).data["kanał"] == "Jawed"
        assert len(polecenia) == 2 and "12345678901" in polecenia[1]["media_content_id"]
        for kanal in ("OjWojtka", "Oj Wojtka", "Friz", "Friza"):
            hass.states.async_set(cast, "off")
            assert "gra" in (await wolaj(kanal=kanal)).data
            assert "12345678901" in polecenia[0]["media_content_id"]
        assert (await wolaj(kanal="Jawed", film="Me at the zoo")).data == {"gra": FILM["title"], "kanał": "Jawed"}
        assert FILM["id"] in polecenia[0]["media_content_id"]
        assert "gra" in (await wolaj(film="https://youtu.be/jNQXAC9IVRw?t=5")).data and not polecenia
        for args in ({"kanal": "Jacka"}, {"kanal": "Książula"}, {"kanal": "@friz"},
                     {"kanal": "Jawed", "film": "Tylko u mnie"}, {"kanal": "Nieznany"}, {"film": ""},
                     {"film": "https://example.org/watch?v=jNQXAC9IVRw"}, {"akcja": "kanal"}, {}):
            assert (await wolaj(**args)).error and not polecenia
        dostep.return_value = False
        assert (await wolaj(film="Me at the zoo")).error and not polecenia
        dostep.return_value = True
        potwierdz = False
        hass.states.async_set(cast, "paused", {"media_content_id": FILM["id"]})
        timeout = asyncio.timeout
        with patch("asyncio.timeout", side_effect=lambda s: timeout(.05 if s == 20 else s)):
            wynik = await wolaj(film="Me at the zoo")
            assert wynik.error and "gra" not in wynik.data and len(polecenia) == 1
            assert FILM["id"] in polecenia[0]["media_content_id"]
    await hass.async_stop(force=True)


with TemporaryDirectory() as katalog:
    asyncio.run(test(katalog))
