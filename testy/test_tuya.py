"""Uruchamiaj w tym samym kontenerze HA co test_monitor.py, bez sieci."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from custom_components.jarvis import tuya


async def test():
    teraz = datetime.now(timezone.utc)
    kuchnia = SimpleNamespace(online=True)
    api = Mock()
    manager = SimpleNamespace(device_map={"kuchnia": kuchnia}, customer_api=api)
    wpis = SimpleNamespace(entry_id="test", runtime_data=SimpleNamespace(manager=manager))
    wpisy = SimpleNamespace(async_loaded_entries=lambda domena: [wpis] if domena == "tuya" else [],
                            async_reload=AsyncMock(return_value=True))
    hass = SimpleNamespace(config_entries=wpisy, async_add_executor_job=asyncio.to_thread)
    with patch.object(tuya, "async_track_time_interval") as timer:
        await tuya.async_setup(hass)
    _, sprawdz, okres = timer.call_args.args
    await sprawdz(teraz)
    api.get.assert_not_called()
    kuchnia.online = False
    api.get.side_effect = TimeoutError
    await sprawdz(teraz)
    api.get.side_effect = None
    api.get.return_value = {"success": True, "result": [{"id": "kuchnia", "online": False}]}
    await sprawdz(teraz + okres)
    wpisy.async_reload.assert_not_called()
    api.get.return_value["result"][0]["online"] = True
    await sprawdz(teraz + 2 * okres)
    await sprawdz(teraz + 3 * okres)
    wpisy.async_reload.assert_awaited_once_with("test")
    kuchnia.online = True
    await sprawdz(teraz + timedelta(minutes=20))
    assert api.get.call_count == 3
    print("OK Tuya: awaria sieci, urządzenie offline, powrót w chmurze, pojedyncze przeładowanie")


asyncio.run(test())
