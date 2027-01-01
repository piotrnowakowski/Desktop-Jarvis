"""Wprowadza llm_config.yaml do Home Assistant i dodaje Jarvisowi T3 Code."""

import logging

import probatio

from homeassistant.components.assist_pipeline.pipeline import (
    async_get_pipelines,
    async_update_pipeline,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, llm
from homeassistant.helpers.importlib import async_import_module
from homeassistant.helpers.typing import ConfigType

from .jezyk import KLUCZ
from .t3 import T3API

_LOGGER = logging.getLogger(__name__)

DOMAIN = "jarvis"
PIPELINE = "Jarvis"
NO_LIMIT = 10_000_000  # API wymaga liczby; integracja Anthropic przycina ją do maksimum modelu

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Required("claude"): probatio.Schema(
                    {
                        probatio.Required("chat_model"): cv.string,
                        probatio.Required("max_tokens"): probatio.Any(
                            None, cv.positive_int
                        ),
                        probatio.Required("thinking_type"): probatio.In(
                            ["adaptive", "disabled"]
                        ),
                        probatio.Required("effort"): probatio.In(
                            ["low", "medium", "high", "xhigh", "max"]
                        ),
                        probatio.Required("prompt_caching"): probatio.In(
                            ["off", "prompt", "automatic"]
                        ),
                        probatio.Required("web_search"): cv.boolean,
                        probatio.Required("web_fetch"): cv.boolean,
                        probatio.Required("code_execution"): cv.boolean,
                        probatio.Required("llm_hass_api"): [cv.string],
                        probatio.Required("prompt"): cv.string,
                    }
                ),
                probatio.Required("t3"): {
                    probatio.Required("maszyny"): {str: probatio.Any(None, cv.string)},
                    probatio.Required("odprawa"): cv.string,
                    probatio.Required("prognoza"): cv.string,
                    probatio.Required("dzien_dobry"): cv.string,
                    probatio.Required("tools"): [cv.string],
                    probatio.Required("prompt"): cv.string,
                    probatio.Required("prompt_offline"): cv.string,
                },
                probatio.Required("exa"): {
                    probatio.Required("prompt"): cv.string,
                    probatio.Required("prompt_offline"): cv.string,
                },
                probatio.Required("pamiec"): {probatio.Required("prompt"): cv.string},
                probatio.Optional("youtube"): {
                    probatio.Required("tv"): cv.entity_domain("media_player"),
                    probatio.Required("cast"): cv.entity_domain("media_player"),
                },
                probatio.Optional("zakupy"): {
                    probatio.Required("kraj"): cv.string,
                    probatio.Required("lista"): cv.entity_domain("todo"),
                    probatio.Required("prompt"): cv.string,
                },
                probatio.Optional("przed_haslem", default=False): cv.boolean,
                probatio.Optional("zasilanie", default=dict): {cv.entity_id: cv.entity_domain("switch")},
                probatio.Required("cisza_nocna"): probatio.All([cv.time], probatio.Length(2, 2)),
                probatio.Optional("kalendarz"): cv.entity_domain("calendar"),
                probatio.Required("pipeline"): {
                    probatio.Required("conversation_engine"): cv.entity_id,
                    probatio.Required("conversation_language"): cv.string,
                    probatio.Required("language"): cv.string,
                    probatio.Required("prefer_local_intents"): cv.boolean,
                    probatio.Required("stt_engine"): cv.entity_id,
                    probatio.Required("stt_language"): cv.string,
                    probatio.Required("tts_engine"): cv.entity_id,
                    probatio.Required("tts_language"): cv.string,
                    probatio.Required("tts_voice"): cv.string,
                    probatio.Required("wake_word_entity"): cv.entity_id,
                    probatio.Required("wake_word_id"): cv.string,
                },
                # Czyta je voice/apply.py, nie Home Assistant.
                probatio.Required("local_models"): dict,
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Ustaw agenta Claude i asystenta głosowego tak, jak mówi plik."""
    conf = config[DOMAIN]
    hass.data[KLUCZ] = conf["pipeline"]["conversation_language"][:2]  # do pierwszej wypowiedzi
    llm.async_register_api(hass, T3API(hass, conf["t3"]))
    # Dodatki korzystają z wnętrza HA, więc aktualizacja może je zepsuć. Rozmowa ma wtedy działać dalej.
    dodatki = {
        "tuya": (),
        "wylacz": (conf["zasilanie"],),
        "youtube": (conf.get("youtube"),),
        "exa": (conf["exa"],),
        "nauka": (),
        "pamiec": (conf["pamiec"],),
        "odzywanie": (conf["cisza_nocna"], conf["t3"]["maszyny"], conf.get("kalendarz")),
        "odprawa": (conf["t3"], conf.get("kalendarz")),
        "zakupy": (conf.get("zakupy"),),
        "mysl": (conf["przed_haslem"],),
    }
    for nazwa, argumenty in dodatki.items():
        try:
            modul = await async_import_module(hass, f"{__package__}.{nazwa}")
            await modul.async_setup(hass, *argumenty)
        except Exception:
            _LOGGER.exception("Dodatek „%s” nie działa", nazwa)

    znane = {api.id for api in llm.async_get_apis(hass)}
    claude = {
        **conf["claude"],
        "max_tokens": conf["claude"]["max_tokens"] or NO_LIMIT,
        # Jedno nieznane API zatrzymuje każdą rozmowę.
        "llm_hass_api": [i for i in conf["claude"]["llm_hass_api"] if i in znane],
        "recommended": False,
    }
    agents = [
        (entry, sub)
        for entry in hass.config_entries.async_entries("anthropic")
        for sub in entry.subentries.values()
        if sub.subentry_type == "conversation"
    ]
    if len(agents) == 1:
        hass.config_entries.async_update_subentry(*agents[0], data=claude)
    else:
        _LOGGER.error("Oczekiwano jednego agenta Claude, jest %d", len(agents))

    for pipeline in async_get_pipelines(hass):
        if pipeline.name == PIPELINE:
            if conf["pipeline"].items() - pipeline.to_json().items():
                await async_update_pipeline(hass, pipeline, **conf["pipeline"])
            break
    else:
        _LOGGER.error("Nie ma asystenta głosowego „%s”", PIPELINE)
    return True
