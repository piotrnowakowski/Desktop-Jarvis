"""Uruchamiane na serwerze przez deploy.sh: wprowadza llm_config.yaml do kontenerów z modelami i do HA.

Na komputerze, bez HA: uv run --with pyyaml voice/apply.py --lokalnie   (bez zapasowego Pipera)
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
yaml.SafeLoader.add_constructor("!include", lambda *_: None)  # maszyny.yaml czyta tylko HA
lokalnie = "--lokalnie" in sys.argv
plik = HERE.parent / "llm_config.yaml" if lokalnie else Path.home() / "homeassistant/config/llm_config.yaml"
conf = yaml.safe_load(plik.read_text("utf-8"))
models = conf["local_models"]


def args(name):
    return " ".join(f"--{key} {value}" for key, value in models[name].items() if key != "version")


env = {
    "COHERE_VERSION": models["cohere"]["version"],
    "COHERE_REVISION": models["cohere"]["revision"],
    "COHERE_FILE": models["cohere"]["file"],
    "COHERE_LANGID_REVISION": models["cohere"]["langid_revision"],
    "WHISPER_VERSION": models["whisper"]["version"],
    "WHISPER_ARGS": args("whisper"),
    "PIPER_ARGS": args("piper"),
    "OPENWAKEWORD_ARGS": args("openwakeword"),
    "WILGA_VERSION": models["wilga"]["version"],
    "WILGA_REVISION": models["wilga"]["revision"],
    "WILGA_LOUDNESS_DB": models["wilga"]["loudness_db"],
    "WILGA_VOICE": conf["pipeline"]["tts_voice"],
    **{f"PHONON_{key.upper()}": value for key, value in models["phonon"].items()},
}
# Usługa głosu rozpoznaje język tym samym kodem co HA.
shutil.copy(plik.parent / ("homeassistant" if lokalnie else "") / "custom_components/jarvis/jezyk.py", HERE / "wilga")
if lokalnie:
    subprocess.run(["docker", "compose", "up", "-d", "--build", "whisper", "wilga", "openwakeword"], cwd=HERE, check=True,
                   env={**os.environ, **{klucz: str(w) for klucz, w in env.items()}})
    sys.exit()
hass = ["docker", "exec", "homeassistant", "python", "-m", "homeassistant", "--script"]
subprocess.run([*hass, "check_config", "--fail-on-warnings", "-c", "/config"], check=True)
(HERE / ".env").write_text("".join(f"{key}={value}\n" for key, value in env.items()), "utf-8")
subprocess.run(["docker", "compose", "up", "-d", "--build"], cwd=HERE, check=True)
subprocess.run(["docker", "restart", "homeassistant"], check=True)
