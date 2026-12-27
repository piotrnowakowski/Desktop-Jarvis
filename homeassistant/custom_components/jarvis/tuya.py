"""Po awarii sieci Tuya może nie powtórzyć powiadomienia online."""

import logging
from datetime import timedelta

from homeassistant.helpers.event import async_track_time_interval

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass):
    nastepna = {}

    async def sprawdz(teraz):
        for wpis in hass.config_entries.async_loaded_entries("tuya"):
            klucz = wpis.entry_id
            if klucz in nastepna and teraz < nastepna[klucz]:
                continue
            try:
                manager = wpis.runtime_data.manager
                offline = [k for k, d in manager.device_map.items() if not d.online]
                if not offline:
                    continue
                # Pełne query_devices_by_ids pobrałoby też specyfikacje każdego urządzenia.
                wynik = await hass.async_add_executor_job(
                    manager.customer_api.get, "/v1.0/m/life/ha/devices/detail", {"devIds": ",".join(offline)}
                )
                if not wynik.get("success") or not any(
                    d.get("online") is True and d.get("id") in offline
                    and d["id"] in manager.device_map and not manager.device_map[d["id"]].online
                    for d in wynik["result"]
                ):
                    continue
                if wpis not in hass.config_entries.async_loaded_entries("tuya") or wpis.runtime_data.manager is not manager:
                    continue
                nastepna[klucz] = teraz + timedelta(minutes=10)
                _LOGGER.info("Tuya zgłasza powrót urządzenia, odświeżam integrację")
                if not await hass.config_entries.async_reload(klucz):
                    _LOGGER.warning("Nie udało się przeładować integracji Tuya")
            except Exception as err:
                _LOGGER.debug("Sprawdzenie Tuya nie powiodło się: %s", type(err).__name__)

    async_track_time_interval(hass, sprawdz, timedelta(minutes=2), cancel_on_shutdown=True)
