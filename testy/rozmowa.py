# /// script
# requires-python = ">=3.11"
# dependencies = ["keyring"]
# ///
"""Rozmowa z prawdziwym Jarvisem tekstem, bez zegarka i bez dźwięku.

    uv run --script testy/rozmowa.py KTO "pierwsza wypowiedź" "druga" ...
    uv run --script testy/rozmowa.py KTO --dalej "kolejna wypowiedź"   # ta sama rozmowa
    --pamiec   zapisuje wymiany w pamięci Jarvisa tak jak zegarek

KTO to nazwa wątku lub persony; pod nią odkłada się zapis i koszt.
"""
import json
import sys
import time

from wspolne import AGENT, STAN, dolicz, ha, sprawdz_budzet, wydano

args = sys.argv[1:]
pamiec, dalej = "--pamiec" in args, "--dalej" in args
kto, *wypowiedzi = [a for a in args if not a.startswith("--")]
zapis = STAN / "rozmowy" / f"{kto}.jsonl"
zapis.parent.mkdir(exist_ok=True)
id_plik = zapis.with_suffix(".id")
cid = id_plik.read_text("utf-8") if dalej and id_plik.exists() else None

for tekst in wypowiedzi:
    sprawdz_budzet()
    start = time.time()
    r = ha("conversation/process", {"text": tekst, "language": "pl", "agent_id": AGENT, **({"conversation_id": cid} if cid else {})})
    trwalo = round(time.time() - start, 1)
    cid = r["conversation_id"]
    odp = r["response"]["speech"].get("plain", {}).get("speech", "")
    typ = r["response"]["response_type"]
    # Ostrożny szacunek: API HA nie podaje zużycia. Wymiana zmierzona w logu to ok. 13 tys. tokenów
    # wejścia, przegląd wątków T3 kosztował ok. 2 centy i trwał 22 s.
    dolicz(kto, 0.004 if trwalo < 6 else 0.02, tekst)
    with zapis.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"czas": time.strftime("%F %T"), "id": cid, "pytanie": tekst, "odpowiedz": odp, "s": trwalo, "typ": typ}, ensure_ascii=False) + "\n")
    if pamiec and not odp.startswith("Kończę"):
        ha("events/esphome.jarvis_turn", {"pytanie": tekst, "odpowiedz": odp})
    print(f"[{trwalo}s]{' BŁĄD' if typ == 'error' else ''} {tekst}\n   -> {odp}", flush=True)
id_plik.write_text(cid or "", "utf-8")
print(f"(wydano łącznie ok. {wydano():.2f} USD z 10)")
