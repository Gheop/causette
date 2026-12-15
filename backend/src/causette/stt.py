"""Transcription : Vosk en direct pendant qu'on parle, Whisper pour la phrase finale."""

import json
import logging
import re
import threading

import numpy as np

log = logging.getLogger(__name__)

# Phrases que Whisper invente sur du silence ou du souffle, apprises des
# sous-titres de vidéos : à jeter, pas à envoyer à Claude.
_HALLUCINATIONS = re.compile(
    r"sous-titr|amara\.org|merci d'avoir regardé|abonnez-vous|n'oubliez pas de vous abonner",
    re.IGNORECASE,
)


class Stt:
    def __init__(self, cfg):
        self.cfg = cfg
        self.vosk = None
        self.whisper = None
        self.live_ready = threading.Event()
        self._loaded = threading.Event()

    def load(self) -> None:
        from vosk import Model, SetLogLevel

        SetLogLevel(-1)
        self.vosk = Model(self.cfg.vosk_model)
        log.info("Vosk chargé : %s", self.cfg.vosk_model)
        self.live_ready.set()
        if self.cfg.final_engine == "whisper":
            from faster_whisper import WhisperModel

            self.whisper = WhisperModel(self.cfg.whisper_model, device="cpu", compute_type="int8",
                                        cpu_threads=self.cfg.whisper_threads)
            log.info("Whisper chargé : %s", self.cfg.whisper_model)
        self._loaded.set()

    def wait_loaded(self, timeout: float | None = None) -> bool:
        return self._loaded.wait(timeout)

    def recognizer(self) -> "LiveTranscript":
        return LiveTranscript(self.vosk)

    def final(self, audio: np.ndarray, live_text: str) -> str:
        """Texte définitif d'une phrase. audio : float32 mono 16 kHz."""
        if not live_text.strip():
            # Vosk n'a reconnu aucun mot : bruit, toux, porte. Whisper
            # trouverait quand même une phrase, on préfère ne rien envoyer.
            return ""
        if self.whisper is None:
            return _sentence(live_text)
        segments, _ = self.whisper.transcribe(
            audio, language="fr", beam_size=1, vad_filter=False,
            condition_on_previous_text=False,
            initial_prompt=self.cfg.vocabulary or None,
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        if not text or _HALLUCINATIONS.search(text):
            return _sentence(live_text)
        return text


class LiveTranscript:
    """Texte provisoire, mis à jour à chaque trame de micro."""

    def __init__(self, model):
        from vosk import KaldiRecognizer

        self.rec = KaldiRecognizer(model, 16000)
        self.done: list[str] = []
        self.partial = ""

    def feed(self, pcm16: bytes) -> bool:
        """Ajoute une trame ; vrai si le texte affiché a changé."""
        before = self.text
        if self.rec.AcceptWaveform(pcm16):
            words = json.loads(self.rec.Result()).get("text", "")
            if words:
                self.done.append(words)
            self.partial = ""
        else:
            self.partial = json.loads(self.rec.PartialResult()).get("partial", "")
        return self.text != before

    @property
    def text(self) -> str:
        return " ".join(self.done + ([self.partial] if self.partial else []))


def _sentence(text: str) -> str:
    text = text.strip()
    return text[:1].upper() + text[1:] if text else text
