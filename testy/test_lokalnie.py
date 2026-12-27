"""Testy Jarvisa na PC bez połączenia z Claude ani z Dockerem."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import lokalnie


# „Tak, [pauza] chcę pokazać klientowi rower”, z mikrofonu zegarka.
assert not lokalnie.koniec_mowy(14, 46)
assert lokalnie.koniec_mowy(14, 65)
assert not lokalnie.koniec_mowy(9, 100)
assert not lokalnie.koniec_mowy(90, 39)
assert lokalnie.koniec_mowy(90, 40)


with TemporaryDirectory() as katalog, patch.object(lokalnie, "REPO", Path(katalog)):
    j = lokalnie.Jarvis.__new__(lokalnie.Jarvis)
    j.nazwa, j.tmp = "jarvis-pc", Path(katalog)
    j.nowa()
    j.wyslij = Mock(return_value={"prompt": "Test"})
    assert lokalnie.klucz_api() is None
    with patch.object(lokalnie.subprocess, "run") as model:
        j.wyslij.side_effect = [
            {"prompt": "Test"}, {"result": {"isError": False, "content": [{"text": "{}"}]}}, {},
            {"prompt": "Test"}, {"result": {"isError": False, "content": [{"text": "{}"}]}}, {},
        ]
        assert j.zapytaj("/watek codex/gpt-6-luna Sprawdź testy").endswith("Wysłać?")
        assert j.czeka and j.wyslij.call_count == 3
        assert j.zapytaj("Tak") == "Zlecone." and not j.czeka
        plan, zgoda = [c.args[1]["params"] for c in j.wyslij.call_args_list if c.args[0] == "mcp"]
        assert plan["name"] == "t3_thread_launch" and plan["arguments"]["scratch"]
        assert plan["arguments"]["modelSelection"] == {"instanceId": "codex", "model": "gpt-6-luna"}
        assert zgoda == {"name": "t3_wykonaj", "arguments": {}}
        model.assert_not_called()
    j.wyslij.reset_mock(side_effect=True)
    klucz = "sk-ant-proba"
    (j.tmp / ".env").write_text(f"INNE=1\nANTHROPIC_API_KEY={klucz}\n", "utf-8")
    with patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "https://example.invalid"}, clear=True), \
            patch.object(lokalnie.subprocess, "run") as run:
        run.return_value = Mock(returncode=1, stderr=klucz)
        odpowiedz = j.zapytaj("Test")
        args, = run.call_args.args
        env = run.call_args.kwargs["env"]
        assert "--bare" in args and env["ANTHROPIC_API_KEY"] == klucz
        assert "ANTHROPIC_BASE_URL" not in env and "ANTHROPIC_API_KEY" not in os.environ
        assert klucz not in str(args) + odpowiedz + str(j.wyslij.call_args_list)
        assert run.call_count == 1 and odpowiedz.startswith("BŁĄD")
print("OK")
