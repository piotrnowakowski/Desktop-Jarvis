"""Uruchamiane na serwerze przez deploy.sh: wprowadza llm_config.yaml do kontenerów z modelami i do HA."""
import subprocess
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
yaml.SafeLoader.add_constructor("!include", lambda *_: None)  # maszyny.yaml czyta tylko HA
conf = yaml.safe_load((Path.home() / "homeassistant/config/llm_config.yaml").read_text("utf-8"))
models = conf["local_models"]


def args(name):
    return " ".join(f"--{key} {value}" for key, value in models[name].items() if key != "version")


env = {
    "WHISPER_VERSION": models["whisper"]["version"],
    "WHISPER_ARGS": args("whisper"),
    "PIPER_ARGS": args("piper"),
    "OPENWAKEWORD_ARGS": args("openwakeword"),
    "WILGA_VERSION": models["wilga"]["version"],
    "WILGA_REVISION": models["wilga"]["revision"],
    "WILGA_LOUDNESS_DB": models["wilga"]["loudness_db"],
    "WILGA_VOICE": conf["pipeline"]["tts_voice"],
}
hass = ["docker", "exec", "homeassistant", "python", "-m", "homeassistant", "--script"]
subprocess.run([*hass, "check_config", "--fail-on-warnings", "-c", "/config"], check=True)
(HERE / ".env").write_text("".join(f"{key}={value}\n" for key, value in env.items()), "utf-8")
subprocess.run(["docker", "compose", "up", "-d", "--build"], cwd=HERE, check=True)
subprocess.run(["docker", "restart", "homeassistant"], check=True)
