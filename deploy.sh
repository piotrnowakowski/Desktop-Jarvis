#!/bin/bash
# Wgrywa llm_config.yaml, dane/maszyny.yaml, dane/zasilanie.yaml, pakiet HA i usługi głosowe na serwer, sprawdza je i włącza.
# Home Assistant nie działa przy tym przez około pół minuty.
set -euo pipefail
cd "$(dirname "$0")"
for plik in dane/lokalne.env dane/maszyny.yaml dane/zasilanie.yaml; do
  [ -f "$plik" ] || { echo "Brak $plik. Skopiuj folder dane.example jako dane i wpisz swoje ustawienia."; exit 1; }
done
. dane/lokalne.env
tar cf - --exclude=__pycache__ llm_config.yaml voice -C dane maszyny.yaml zasilanie.yaml -C ../homeassistant jarvis.yaml custom_components/jarvis jarvis_nauka |
  ssh "${JARVIS_SERWER:?ustaw w dane/lokalne.env}" 'set -e; t=$(mktemp -d); trap "rm -rf $t" EXIT; tar xf - --no-same-owner -C "$t"
    mkdir -p ~/voice; cp -r "$t/voice/." ~/voice/; rm -rf "$t/voice"; cp -r "$t/." ~/homeassistant/config/
    python3 ~/voice/apply.py'
