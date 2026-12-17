"""Daemon settings, read from ~/.config/causette/config.toml."""

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser() / "causette" / "config.toml"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", "~/.local/share")).expanduser() / "causette"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser() / "causette"

SYSTEM_PROMPT = """\
You are Claude, Anthropic's assistant. You are talking with the user out loud, \
through Causette, a small GNOME extension. What you write is read by a speech \
synthesizer; what you receive comes from automatic transcription, which can \
contain mistakes: guess the meaning instead of pointing them out.

Rules:
- Answer in spoken {language}, in 1 to 3 short sentences, unless asked for more.
- No markdown, lists, emoji, code blocks or web addresses: say things the way \
you would out loud.
- If the full answer would be long, give the gist and offer to go into detail.
"""

# Added to the project's own system prompt in project mode, where Claude Code keeps
# its tools, its default prompt and the project's CLAUDE.md.
PROJECT_PROMPT = """\
The user is talking to you out loud through Causette, a GNOME voice extension. \
What you write is read by a speech synthesizer; what you receive comes from \
automatic transcription, which can contain mistakes: guess the meaning, and ask \
before acting on a request that seems garbled.

When you write to the user:
- Use spoken {language}, short sentences, no markdown, lists, emoji or code blocks.
- Never read code, diffs, paths or command output out loud: summarize what you \
found or changed in a sentence or two.
- Say briefly what you are about to do before using tools that change things.
"""

# Language names for the system prompt, and the words the voice says instead of a URL.
LANGUAGES = {
    "de": ("German", "ein Link"),
    "en": ("English", "a link"),
    "es": ("Spanish", "un enlace"),
    "fr": ("French", "un lien"),
    "it": ("Italian", "un link"),
    "nl": ("Dutch", "een link"),
    "pt": ("Portuguese", "um link"),
}

# What the voice says around a permission request. The question must not contain the
# approval word: its echo would answer it. Other languages fall back to English.
VOICE_TEXTS = {
    "en": {
        "approve_word": "approve",
        "ask_voice": "{who} wants to edit {target}. I'm listening.",
        "ask_click": "{who} wants to {action}. Please answer in the window.",
        "run": "run a command",
        "edit": "edit {target}",
        "use": "use {target}",
        "approved": "Accepted.",
        "refused": "Refused.",
    },
    "fr": {
        "approve_word": "valide",
        "ask_voice": "{who} veut modifier {target}. Je t'écoute.",
        "ask_click": "{who} veut {action}. Ça se décide dans la fenêtre.",
        "run": "lancer une commande",
        "edit": "modifier {target}",
        "use": "utiliser {target}",
        "approved": "Accepté.",
        "refused": "Refusé.",
    },
}


@dataclass
class Config:
    # Claude
    model: str = "sonnet"
    claude_bin: str = ""  # empty: ~/.local/bin/claude, then the PATH
    tools: str = ""  # Claude Code tools ("" = none, "WebSearch", ...)
    system_prompt_extra: str = ""
    # Project mode: talk to Claude Code in a project folder, with its tools and its
    # CLAUDE.md, in a copy of its latest session. [projects] lists several, each a
    # folder or a table {path, aliases, session}; project is the single-project form.
    projects: dict = field(default_factory=dict)
    project: str = ""
    project_session: str = ""
    approve_word: str = ""  # empty: "valide" in French, "approve" in English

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
        language = LANGUAGES.get(self.language, (self.language,))[0]
        extra = self.system_prompt_extra.strip()
        return SYSTEM_PROMPT.format(language=language) + ("\n" + extra + "\n" if extra else "")

    def project_prompt(self) -> str:
        language = LANGUAGES.get(self.language, (self.language,))[0]
        extra = self.system_prompt_extra.strip()
        return PROJECT_PROMPT.format(language=language) + ("\n" + extra + "\n" if extra else "")

    def voice_text(self, key: str, **values) -> str:
        texts = VOICE_TEXTS.get(self.language, VOICE_TEXTS["en"])
        if key == "approve_word" and self.approve_word:
            return self.approve_word
        return texts[key].format(**values)

    def link_word(self) -> str:
        """What the voice says instead of a URL; nothing for a language not listed."""
        return LANGUAGES.get(self.language, ("", ""))[1]


def load() -> Config:
    cfg = Config()
    if CONFIG_PATH.exists():
        with CONFIG_PATH.open("rb") as f:
            data = tomllib.load(f)
        known = {f.name: f.type for f in fields(Config)}
        for key, value in data.items():
            if key in known:
                setattr(cfg, key, value)
    for name in ("voice", "vosk_model", "cohere_model", "claude_bin", "project"):
        value = getattr(cfg, name)
        if value:
            setattr(cfg, name, os.path.expanduser(value))
    return cfg
