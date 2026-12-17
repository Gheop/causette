"""Daemon settings, read from ~/.config/causette/config.toml."""

import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser() / "causette" / "config.toml"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", "~/.local/share")).expanduser() / "causette"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser() / "causette"

SYSTEM_PROMPT = """\
Tu es Claude, l'assistant d'Anthropic. Tu parles avec l'utilisateur à voix haute, \
à travers Causette, une petite extension GNOME. Ce que tu écris est lu par une \
synthèse vocale française ; ce que tu reçois sort d'une transcription automatique \
qui peut contenir des erreurs : devine le sens au lieu de les relever.

Règles :
- Réponds en français parlé, en 1 à 3 phrases courtes, sauf si on te demande plus.
- Pas de markdown, de listes, d'emoji, de blocs de code ni d'adresse web : \
dis les choses comme à l'oral.
- Si la réponse complète serait longue, donne l'essentiel et propose de détailler.
"""


@dataclass
class Config:
    # Claude
    model: str = "sonnet"
    claude_bin: str = ""  # empty: ~/.local/bin/claude, then the PATH
    tools: str = ""  # Claude Code tools ("" = none, "WebSearch", ...)
    system_prompt_extra: str = ""

    # Voice
    voice: str = str(DATA_DIR / "voices" / "fr_FR-siwis-medium.onnx")
    voice_speed: float = 1.0

    # Transcription
    stt_engine: str = "cohere"  # "cohere" (Cohere Transcribe 2 Nano) or "vosk" (fallback)
    cohere_model: str = ""  # empty: Causette's models, then the Minutes app's
    stt_threads: int = 8
    language: str = "fr"
    vosk_model: str = str(DATA_DIR / "models" / "vosk-model-small-fr-0.22")

    # PipeWire/PulseAudio devices ("" = the defaults)
    mic_device: str = ""
    speaker_device: str = ""

    # Speaking turns
    silence_ms: int = 900  # silence that ends a sentence
    wait_s: float = 8.0  # time without speech before listening stops
    max_utterance_s: float = 60.0
    auto_listen: bool = True  # listen again after each reply
    barge_in: bool = True  # cut Claude off by talking over it (PipeWire echo cancellation)
    barge_ms: int = 300  # clear speech needed to cut Claude off

    def system_prompt(self) -> str:
        extra = self.system_prompt_extra.strip()
        return SYSTEM_PROMPT + ("\n" + extra + "\n" if extra else "")


def load() -> Config:
    cfg = Config()
    if CONFIG_PATH.exists():
        with CONFIG_PATH.open("rb") as f:
            data = tomllib.load(f)
        known = {f.name: f.type for f in fields(Config)}
        for key, value in data.items():
            if key in known:
                setattr(cfg, key, value)
    for name in ("voice", "vosk_model", "cohere_model", "claude_bin"):
        value = getattr(cfg, name)
        if value:
            setattr(cfg, name, os.path.expanduser(value))
    return cfg
