"""uv run --with tzdata testy/test_spotkania.py"""
from datetime import datetime
from unittest.mock import patch

from spotkania import PL, importuj

teraz = datetime(2026, 3, 29, 7, tzinfo=PL)
plan = {"start": "2026-03-29T08:00:00Z", "end": "2026-03-29T09:00:00Z",
        "summary": "Przegląd https://example.com", "description": "prywatne"}
wpisy = [{"start": {"date": "2026-03-29"}}]


def kalendarz(url, dane=None):
    if dane is None:
        assert "00%3A00%3A00%2B01%3A00" in url and "00%3A00%3A00%2B02%3A00" in url
        return wpisy
    assert url == "services/calendar/create_event"
    assert dane == {"entity_id": "calendar.jarvis", "summary": "Przegląd",
                    "start_date_time": "2026-03-29T10:00:00+02:00", "end_date_time": "2026-03-29T11:00:00+02:00"}
    wpisy.append({"summary": "Przegląd", "start": {"dateTime": "2026-03-29T10:00:00+02:00"}})


with patch("spotkania.ha", kalendarz):
    inne = plan | {"summary": "Pomiń"}
    dane = [plan, plan | {"start": "2026-03-29T10:00:00+02:00"}, {"start_date": "2026-03-29"},
            inne | {"my_response_status": "declined"}, inne | {"status": "cancelled"},
            inne | {"event_type": "workingLocation"}, inne | {"start": "2026-03-29T04:30:00Z"},
            inne | {"start": "2026-03-29T22:00:00Z", "end": "2026-03-29T23:00:00Z"}]
    assert importuj(dane, teraz) == {"spotkania": 1, "dodano": 1}
    assert importuj(dane, teraz) == {"spotkania": 1, "dodano": 0}
    assert len(wpisy) == 2
print("OK import, strefy, zmiana czasu, filtrowanie i ponowne uruchomienie")
