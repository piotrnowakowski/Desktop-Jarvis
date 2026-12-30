#!/bin/bash
# Wgrywa llm_config.yaml, dane/maszyny.yaml, dane/zasilanie.yaml, pakiet HA i usługi głosowe na serwer, sprawdza je i włącza.
# Home Assistant nie działa przy tym przez około pół minuty.
set -euo pipefail
cd "$(dirname "$0")"
for plik in dane/lokalne.env dane/maszyny.yaml dane/zasilanie.yaml; do
  [ -f "$plik" ] || { echo "Brak $plik. Skopiuj folder dane.example jako dane i wpisz swoje ustawienia."; exit 1; }
done
. dane/lokalne.env
# Opcjonalny klucz do internetu. Worktree bierze go z głównego repo, a bez wpisu klucz znika też z serwera.
env="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)/../.env"
[ -f "$env" ] || env=.env
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
(umask 077; if [ -f "$env" ]; then sed -n 's/^EXA_API_KEY=//p' "$env" | tail -n 1 | tr -d "\"' \r\n"; fi > "$tmp/exa.key")
tar cf - --exclude=__pycache__ llm_config.yaml voice -C dane maszyny.yaml zasilanie.yaml -C ../homeassistant jarvis.yaml custom_components/jarvis jarvis_nauka -C "$tmp" exa.key |
  ssh "${JARVIS_SERWER:?ustaw w dane/lokalne.env}" 'set -e; t=$(mktemp -d); trap "rm -rf $t" EXIT; tar xf - --no-same-owner -C "$t"
    mkdir -p ~/voice; cp -r "$t/voice/." ~/voice/; rm -rf "$t/voice"
    rm -f ~/homeassistant/config/exa.key; if [ -s "$t/exa.key" ]; then chmod 600 "$t/exa.key"; else rm "$t/exa.key"; fi; cp -r "$t/." ~/homeassistant/config/
    python3 ~/voice/apply.py'
