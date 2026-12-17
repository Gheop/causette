"""Transcription: Cohere Transcribe 2 Nano (CrispASR), or Vosk as a fallback.

Cohere transcribes 3 to 5 s of speech in 0.2 s on a laptop CPU, punctuated
and more accurate than Whisper small: fast enough to re-transcribe the whole
sentence in progress several times per second and show it live. Vosk, in
streaming mode, stays as a fallback if the Cohere model is missing or fails
to load, provided its model was installed (install.sh --vosk).
"""

import json
import logging
import os
import re
import threading

import numpy as np

from .config import DATA_DIR
from .i18n import _

log = logging.getLogger(__name__)

COHERE_FILE = "cohere-transcribe-2-nano-q8_0.gguf"
_PARTIAL_EVERY_S = 0.4
# On less than 0.8 s, Cohere tends to make up a word ("Oui.", "Cool.").
_FIRST_PARTIAL_S = 0.8
_PREROLL_FRAMES = 16  # 0.5 s kept before the detected start of speech
_WORDS = re.compile(r"\w")


def find_cohere_model(configured: str) -> str | None:
    candidates = [configured, str(DATA_DIR / "models" / COHERE_FILE),
                  # The same file the Minutes app downloads: no need to duplicate it.
                  os.path.expanduser(f"~/.local/share/minutes/models/{COHERE_FILE}")]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


class Stt:
    def __init__(self, cfg):
        self.cfg = cfg
        self.engine = cfg.stt_engine
        self.cohere = None
        self.vosk = None
        self.cohere_lock = threading.Lock()  # a CrispASR session serves one call at a time
        self.live_ready = threading.Event()

    def load(self) -> None:
        try:
            if self.engine == "cohere":
                try:
                    self._load_cohere()
                except Exception as err:
                    # The Vosk model is only installed on request (install.sh --vosk).
                    if not os.path.isdir(self.cfg.vosk_model):
                        raise RuntimeError(_("Cohere is unavailable ({err}) and the Vosk fallback "
                                             "is not installed (run install.sh --vosk)").format(err=err)) from err
                    log.error("Cohere unavailable (%s), falling back to Vosk", err)
                    self.engine = "vosk"
            if self.engine == "vosk":
                if not os.path.isdir(self.cfg.vosk_model):
                    raise FileNotFoundError(_("Vosk model not found: {path} (run install.sh --vosk)")
                                            .format(path=self.cfg.vosk_model))
                from vosk import Model, SetLogLevel

                SetLogLevel(-1)
                self.vosk = Model(self.cfg.vosk_model)
                log.info("Vosk loaded: %s", self.cfg.vosk_model)
        finally:
            self.live_ready.set()

    def _load_cohere(self) -> None:
        from crispasr import Session

        path = find_cohere_model(self.cfg.cohere_model)
        if path is None:
            raise FileNotFoundError(_("{file} not found (run install.sh)").format(file=COHERE_FILE))
        self.cohere = Session(path, n_threads=self.cfg.stt_threads, use_gpu=False)
        # The first call sets up the buffers: might as well pay for it now.
        self.cohere.transcribe(np.zeros(16000, np.float32), language=self.cfg.language)
        log.info("Cohere loaded: %s", path)

    @property
    def ready(self) -> bool:
        return self.cohere is not None or self.vosk is not None

    def recognizer(self):
        if self.cohere is not None:
            return CohereLive(self)
        return VoskLive(self.vosk)

    def transcribe(self, audio: np.ndarray) -> str:
        with self.cohere_lock:
            segments = self.cohere.transcribe(audio, language=self.cfg.language)
        return " ".join(s.text.strip() for s in segments).strip()

    def final(self, audio: np.ndarray, live_text: str) -> str:
        """Final text of a sentence. audio: float32 mono 16 kHz."""
        text = self.transcribe(audio) if self.cohere is not None else _sentence(live_text)
        # Only punctuation: a noise that speech detection let through.
        return text if _WORDS.search(text) else ""


class CohereLive:
    """Re-transcribe the whole sentence in progress every 0.4 s, in a separate thread."""

    def __init__(self, stt: Stt):
        self.stt = stt
        self.frames: list[np.ndarray] = []
        self.start: int | None = None
        self.text = ""
        self._changed = False
        self._busy = False
        self._last = 0
        self._lock = threading.Lock()

    def feed(self, pcm16: bytes, frame: np.ndarray, speech: bool) -> bool:
        self.frames.append(frame)
        if speech and self.start is None:
            self.start = max(0, len(self.frames) - _PREROLL_FRAMES)
        if self.start is not None and not self._busy:
            n = len(self.frames)
            heard = (n - self.start) * len(frame) >= _FIRST_PARTIAL_S * 16000
            if heard and (n - self._last) * len(frame) >= _PARTIAL_EVERY_S * 16000:
                self._last = n
                self._busy = True
                audio = np.concatenate(self.frames[self.start:n])
                threading.Thread(target=self._run, args=(audio,), daemon=True, name="partial").start()
        with self._lock:
            changed, self._changed = self._changed, False
        return changed

    def _run(self, audio: np.ndarray) -> None:
        try:
            text = self.stt.transcribe(audio)
            with self._lock:
                if text != self.text:
                    self.text = text
                    self._changed = True
        except Exception:
            log.exception("partial transcription")
        finally:
            self._busy = False


class VoskLive:
    """Vosk's provisional text, updated on every frame."""

    def __init__(self, model):
        from vosk import KaldiRecognizer

        self.rec = KaldiRecognizer(model, 16000)
        self.done: list[str] = []
        self.partial = ""

    def feed(self, pcm16: bytes, frame: np.ndarray, speech: bool) -> bool:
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
