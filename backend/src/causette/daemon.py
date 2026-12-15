"""Démon de Causette, piloté par l'extension GNOME en lignes JSON.

Entrée standard, une commande par ligne :
  {"cmd": "toggle"}   bouton micro : écouter, finir la phrase, ou couper Claude
  {"cmd": "listen"}   écouter si rien d'autre ne se passe
  {"cmd": "stop"}     tout arrêter
  {"cmd": "say", "text": "..."}   message tapé au clavier
  {"cmd": "reset"}    nouvelle conversation
  {"cmd": "quit"}

Sortie standard, un événement par ligne :
  {"ev": "state", "state": "loading|idle|listening|transcribing|thinking|speaking"}
  {"ev": "levels", "src": "mic|voice", "bands": [0..1, ...]}
  {"ev": "partial", "text": "..."}   transcription en cours
  {"ev": "user", "text": "..."}      phrase envoyée à Claude
  {"ev": "assistant_start"} / {"ev": "assistant_delta", "text": "..."} / {"ev": "assistant_end", "text": "..."}
  {"ev": "reset"} / {"ev": "error", "message": "..."}
"""

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque

import numpy as np

from . import config, procs
from .claude import ClaudeSession
from .spectrum import BANDS, Spectrum
from .stt import Stt
from .tts import Speaker
from .vad import FRAME, StreamingVad

log = logging.getLogger("causette")
_out_lock = threading.Lock()
_FRAME_S = FRAME / 16000
_SILENT = [0.0] * BANDS


def emit(ev: str, **data) -> None:
    line = json.dumps({"ev": ev, **data}, ensure_ascii=False)
    with _out_lock:
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, ValueError):
            pass


def _read_exact(stream, size: int) -> bytes:
    data = b""
    while len(data) < size:
        part = stream.read(size - len(data))
        if not part:
            return b""
        data += part
    return data


class Daemon:
    def __init__(self, cfg: config.Config):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.state = ""
        self.stt = Stt(cfg)
        self.speaker = Speaker(cfg, on_levels=lambda bands: emit("levels", src="voice", bands=bands),
                               on_start=self._on_speech_start, on_done=self._on_speech_done)
        self.claude = ClaudeSession(cfg, self._on_delta, self._on_reply, self._on_error)
        self.listen_id = 0  # changer ce numéro arrête l'écoute et la transcription en cours
        self.end_now = False
        self.loaded = threading.Event()

    # États

    def set_state(self, state: str) -> None:
        with self.lock:
            if state == self.state:
                return
            self.state = state
        log.info("état : %s", state)
        emit("state", state=state)

    def preload(self) -> None:
        self.set_state("loading")
        try:
            self.speaker.load()
            threading.Thread(target=self._load_stt, daemon=True, name="stt-load").start()
            self.claude.start()
            self.stt.live_ready.wait()
        except Exception as err:
            log.exception("chargement")
            emit("error", message=f"Chargement impossible : {err}")
        self.loaded.set()
        with self.lock:
            if self.state == "loading":
                self.set_state("idle")

    def _load_stt(self) -> None:
        try:
            self.stt.load()
        except Exception as err:
            log.exception("chargement de la transcription")
            emit("error", message=f"Transcription indisponible : {err}")
            self.stt.live_ready.set()

    # Commandes

    def handle(self, msg: dict) -> None:
        cmd = msg.get("cmd")
        if cmd == "toggle":
            state = self.state
            if state in ("idle", "loading"):
                self.start_listening()
            elif state == "listening":
                self.end_now = True
            elif state == "transcribing":
                self.interrupt()
                self.set_state("idle")
            else:  # thinking, speaking : on coupe Claude et on écoute
                self.interrupt()
                self.start_listening()
        elif cmd == "listen":
            if self.state in ("idle", "loading"):
                self.start_listening()
        elif cmd == "stop":
            self.interrupt()
            emit("partial", text="")
            self.set_state("idle")
        elif cmd == "say":
            text = str(msg.get("text", "")).strip()
            if text:
                self.interrupt()
                self.user_turn(text)
        elif cmd == "reset":
            self.interrupt()
            self.set_state("idle")
            emit("reset")
            threading.Thread(target=self.claude.reset, daemon=True).start()
        else:
            log.warning("commande inconnue : %r", msg)

    def interrupt(self) -> None:
        with self.lock:
            self.listen_id += 1
        self.claude.interrupt()
        self.speaker.stop()
        emit("levels", src="voice", bands=_SILENT)

    # Écoute

    def start_listening(self) -> None:
        with self.lock:
            self.listen_id += 1
            lid = self.listen_id
            self.end_now = False
        self.set_state("listening")
        threading.Thread(target=self._listen, args=(lid,), daemon=True, name="listen").start()

    def _listen(self, lid: int) -> None:
        if not self.stt.live_ready.wait(60) or self.stt.vosk is None:
            emit("error", message="La transcription n'est pas prête.")
            self.set_state("idle")
            return
        try:
            mic = procs.spawn(
                ["parec", "--raw", "--format=s16le", "--rate=16000", "--channels=1",
                 "--latency-msec=30", "--client-name=Causette", "--stream-name=Micro",
                 *([f"--device={self.cfg.mic_device}"] if self.cfg.mic_device else [])],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError as err:
            emit("error", message=f"Micro inaccessible : {err}")
            self.set_state("idle")
            return
        vad = StreamingVad()
        live = self.stt.recognizer()
        spectrum = Spectrum(16000)
        preroll: deque = deque(maxlen=int(0.5 / _FRAME_S))
        frames: list[np.ndarray] = []
        speech = False
        voiced_run = 0
        silence = 0.0
        started = time.monotonic()
        try:
            while lid == self.listen_id:
                data = _read_exact(mic.stdout, FRAME * 2)
                if not data:
                    emit("error", message="Le micro s'est arrêté.")
                    break
                x = np.frombuffer(data, np.int16).astype(np.float32) / 32768.0
                spectrum.push(x)
                emit("levels", src="mic", bands=spectrum.levels())
                prob = vad(x)
                if live.feed(data):
                    emit("partial", text=live.text)
                if not speech:
                    preroll.append(x)
                    voiced_run = voiced_run + 1 if prob > 0.5 else 0
                    if voiced_run >= 3:
                        speech = True
                        frames = list(preroll)
                    elif self.end_now or time.monotonic() - started > self.cfg.wait_s:
                        break
                else:
                    frames.append(x)
                    silence = 0.0 if prob > 0.35 else silence + _FRAME_S
                    if (silence * 1000 >= self.cfg.silence_ms or self.end_now
                            or len(frames) * _FRAME_S > self.cfg.max_utterance_s):
                        break
        finally:
            procs.stop(mic, timeout=0.3)
            emit("levels", src="mic", bands=_SILENT)
        if lid != self.listen_id:
            return
        if not speech:
            emit("partial", text="")
            self.set_state("idle")
            return
        self._finish(lid, np.concatenate(frames), live.text)

    def _finish(self, lid: int, audio: np.ndarray, live_text: str) -> None:
        self.set_state("transcribing")
        self.stt.wait_loaded(120)
        t0 = time.monotonic()
        try:
            text = self.stt.final(audio, live_text)
        except Exception:
            log.exception("transcription finale")
            text = live_text
        log.info("transcription en %.2f s (%.1f s d'audio) : %r", time.monotonic() - t0, len(audio) / 16000, text)
        if lid != self.listen_id:
            return
        emit("partial", text="")
        if not text:
            self.set_state("idle")
            return
        self.user_turn(text)

    # Tour de Claude

    def user_turn(self, text: str) -> None:
        emit("user", text=text)
        self.set_state("thinking")
        emit("assistant_start")
        try:
            self.claude.send(text)
        except Exception as err:
            self._on_error(str(err))

    def _on_delta(self, delta: str) -> None:
        emit("assistant_delta", text=delta)
        self.speaker.feed(delta)

    def _on_reply(self, text: str) -> None:
        emit("assistant_end", text=text)
        self.speaker.flush()

    def _on_error(self, message: str) -> None:
        log.error("Claude : %s", message)
        emit("error", message=message)
        self.speaker.stop()
        self.set_state("idle")

    def _on_speech_start(self) -> None:
        self.set_state("speaking")

    def _on_speech_done(self) -> None:
        if self.state not in ("thinking", "speaking"):
            return
        if self.cfg.auto_listen:
            self.start_listening()
        else:
            self.set_state("idle")

    def shutdown(self) -> None:
        with self.lock:
            self.listen_id += 1
        self.speaker.stop()
        self.claude.close()


def main() -> None:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    log_path = config.STATE_DIR / "daemon.log"
    handlers: list[logging.Handler] = [logging.FileHandler(log_path)]
    if sys.stderr.isatty():
        handlers.append(logging.StreamHandler(sys.stderr))
    else:
        # Lancé par gnome-shell : les traces d'erreur et les messages des
        # bibliothèques natives iraient dans le journal système, on les garde ici.
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        os.dup2(fd, 2)
        os.close(fd)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)
    cfg = config.load()
    daemon = Daemon(cfg)
    signal.signal(signal.SIGTERM, lambda *_: (daemon.shutdown(), sys.exit(0)))
    threading.Thread(target=daemon.preload, daemon=True, name="preload").start()
    log.info("Causette démarre (modèle %s, transcription finale %s)", cfg.model, cfg.final_engine)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                log.warning("ligne illisible : %r", line)
                continue
            if msg.get("cmd") == "quit":
                break
            daemon.handle(msg)
    finally:
        daemon.shutdown()
        log.info("Causette s'arrête")


if __name__ == "__main__":
    main()
