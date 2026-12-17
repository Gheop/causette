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

from . import aec, config, procs
from .claude import ClaudeSession
from .spectrum import BANDS, Spectrum
from .stt import Stt
from .tts import Speaker
from .vad import FRAME, StreamingVad

log = logging.getLogger("causette")
_out_lock = threading.Lock()
_FRAME_S = FRAME / 16000
_SILENT = [0.0] * BANDS
# Pendant que Claude parle, l'annulation d'écho hache la voix par à-coups : on
# compte la parole sur une fenêtre glissante plutôt que d'affilée. Mesuré sur un
# banc à écho numérique : les restes d'écho montent à 9 trames sur 14 au-dessus
# de 0,5, jamais plus de 6 au-dessus de 0,7 ; une voix 9 dB au-dessus de l'écho
# atteint 9 trames sur 14 au-dessus de 0,7 en 0,3 à 0,5 s.
_BARGE_PROB = 0.7
_BARGE_WINDOW = 1.5  # fenêtre, en multiple de barge_ms
# L'annulation d'écho met environ une seconde à se caler sur la voix de Claude
# après son démarrage : un reste d'écho couperait Claude dès sa première phrase.
_AEC_WARMUP_S = 1.5
# Sortie de l'annulation d'écho bloquée à plein volume pendant une seconde
# (vu deux fois sur un banc de sorties virtuelles, jamais sur le vrai micro).
_SATURATED = 0.25  # moyenne des carrés, soit un RMS de 0,5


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
        self.aec = aec.EchoCancel(cfg)
        self.listen_id = 0  # changer ce numéro arrête l'écoute et la transcription en cours
        self.end_now = False
        # L'écoute en cours guette seulement une voix qui couperait Claude,
        # sans afficher le micro ni compter le délai d'attente.
        self.watching = False
        self.loaded = threading.Event()

    # États

    def set_state(self, state: str) -> None:
        with self.lock:
            if state == self.state:
                return
            self.state = state
        log.info("état : %s", state)
        emit("state", state=state)
        if state == "idle":
            self.aec.stop()
            self.speaker.sink = ""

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
        self._cut_claude()

    def _cut_claude(self) -> None:
        self.claude.interrupt()
        self.speaker.stop()
        emit("levels", src="voice", bands=_SILENT)

    # Écoute

    def start_listening(self) -> None:
        with self.lock:
            self.listen_id += 1
            lid = self.listen_id
            self.end_now = False
            self.watching = False
        self.set_state("listening")
        threading.Thread(target=self._listen, args=(lid,), daemon=True, name="listen").start()

    def _start_watching(self) -> None:
        """Micro ouvert pendant que Claude réfléchit et parle, pour le couper à la voix."""
        with self.lock:
            self.listen_id += 1
            lid = self.listen_id
            self.end_now = False
            self.watching = True
        threading.Thread(target=self._listen, args=(lid,), daemon=True, name="watch").start()

    def _mic_source(self) -> str | None:
        """Source à écouter, None si on ne peut pas guetter la voix sans s'entendre."""
        if self.cfg.barge_in and self.aec.start():
            self.speaker.sink = aec.SINK
            return aec.SOURCE
        return None if self.watching else self.cfg.mic_device

    def _stop_watching(self, lid: int) -> bool:
        """Abandonne le guet en silence ; False si cette écoute ne guettait pas."""
        with self.lock:
            if lid != self.listen_id or not self.watching:
                return False
            self.watching = False
            return True

    def _listen(self, lid: int) -> None:
        if not self.stt.live_ready.wait(60) or not self.stt.ready:
            if self._stop_watching(lid):
                return  # l'erreur viendra à l'écoute qui suit la réponse
            emit("error", message="La transcription n'est pas prête.")
            self.set_state("idle")
            return
        source = self._mic_source()
        if lid != self.listen_id:
            if self.state == "idle":  # arrêté pendant le démarrage de l'annulation d'écho
                self.aec.stop()
            return
        if source is None:
            # Pas d'annulation d'écho : on ne guette pas, et la fin de la
            # réponse ouvrira le micro comme avant.
            self._stop_watching(lid)
            return
        try:
            mic = procs.spawn(
                ["parec", "--raw", "--format=s16le", "--rate=16000", "--channels=1",
                 "--latency-msec=30", "--client-name=Causette", "--stream-name=Micro",
                 *([f"--device={source}"] if source else [])],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError as err:
            if self._stop_watching(lid):
                log.warning("micro inaccessible pendant la réponse : %s", err)
                return
            emit("error", message=f"Micro inaccessible : {err}")
            self.set_state("idle")
            return
        vad = StreamingVad()
        live = self.stt.recognizer()
        spectrum = Spectrum(16000)
        preroll: deque = deque(maxlen=int(0.5 / _FRAME_S))
        # En guet, deux secondes de son : la voix qui coupe Claude a commencé
        # avant que barge_ms de parole soit atteint.
        heard: deque = deque(maxlen=int(2.0 / _FRAME_S))
        barge_frames = max(1, round(self.cfg.barge_ms / 1000 / _FRAME_S))
        voiced: deque = deque(maxlen=round(barge_frames * _BARGE_WINDOW))
        energy: deque = deque(maxlen=int(1.0 / _FRAME_S))
        saturated = False
        frames: list[np.ndarray] = []
        speech = False
        voiced_run = 0
        silence = 0.0
        started = time.monotonic()
        watching = self.watching
        try:
            while lid == self.listen_id:
                data = _read_exact(mic.stdout, FRAME * 2)
                if not data:
                    if lid == self.listen_id and not watching:
                        emit("error", message="Le micro s'est arrêté.")
                    break
                x = np.frombuffer(data, np.int16).astype(np.float32) / 32768.0
                if source == aec.SOURCE:
                    energy.append(float(np.mean(x * x)))
                    if len(energy) == energy.maxlen and np.mean(energy) > _SATURATED:
                        saturated = True
                        break
                prob = vad(x)
                if watching and not self.watching:
                    # Claude a fini de parler : l'écoute normale prend la suite,
                    # avec ce qu'on a commencé à dire pendant la fin de la réponse.
                    watching = False
                    for d, f in list(heard)[-preroll.maxlen:]:
                        preroll.append(f)
                        live.feed(d, f, False)
                    voiced_run = min(voiced_run, 2)
                    started = time.monotonic()
                if watching:
                    heard.append((data, x))
                    voiced.append(prob > _BARGE_PROB)
                    if sum(voiced) < barge_frames or not self.aec.settled(_AEC_WARMUP_S):
                        continue
                    with self.lock:
                        if lid != self.listen_id:
                            break
                        barged = self.watching
                        self.watching = False
                    if barged:
                        log.info("coupé à la voix")
                        self._cut_claude()
                        self.set_state("listening")
                    watching = False
                    speech = True
                    # La phrase part de la première trame voisée de la fenêtre,
                    # plus le pré-roll habituel : avant, c'est la voix de Claude.
                    keep = len(voiced) - list(voiced).index(True) + preroll.maxlen
                    kept = list(heard)[-keep:]
                    frames = [f for _, f in kept]
                    for d, f in kept:
                        live.feed(d, f, True)
                    started = time.monotonic()
                    continue
                spectrum.push(x)
                emit("levels", src="mic", bands=spectrum.levels())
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
                if live.feed(data, x, speech):
                    emit("partial", text=live.text)
        finally:
            procs.stop(mic, timeout=0.3)
            emit("levels", src="mic", bands=_SILENT)
        if lid != self.listen_id:
            return
        if saturated:
            if self._stop_watching(lid):
                # Claude parle dans la sortie de l'annulation d'écho : on ne la
                # retire pas sous lui, l'écoute qui suit la réponse s'en chargera.
                log.warning("sortie de l'annulation d'écho saturée pendant la réponse : guet arrêté")
                return
            if not self.aec.saturated():
                self.speaker.sink = ""
            self._listen(lid)  # même écoute, sur une annulation d'écho neuve ou le micro brut
            return
        if watching:  # le micro s'est arrêté pendant la réponse
            self._stop_watching(lid)
            return
        if not speech:
            emit("partial", text="")
            self.set_state("idle")
            return
        self._finish(lid, np.concatenate(frames), live.text)

    def _finish(self, lid: int, audio: np.ndarray, live_text: str) -> None:
        self.set_state("transcribing")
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
        if self.cfg.barge_in:
            self._start_watching()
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
        with self.lock:
            self.listen_id += 1
        self.speaker.stop()
        self.set_state("idle")

    def _on_speech_start(self) -> None:
        self.aec.far_started()
        self.set_state("speaking")

    def _on_speech_done(self) -> None:
        if self.state not in ("thinking", "speaking"):
            return
        with self.lock:
            watching, self.watching = self.watching, False
            if watching and not self.cfg.auto_listen:
                self.listen_id += 1
        if not self.cfg.auto_listen:
            self.set_state("idle")
        elif watching:
            # Le micro guette déjà : il passe en écoute sans se rouvrir, et
            # garde ce qu'on a commencé à dire pendant la fin de la réponse.
            self.set_state("listening")
        else:
            self.start_listening()

    def shutdown(self) -> None:
        with self.lock:
            self.listen_id += 1
        self.speaker.stop()
        self.claude.close()
        self.aec.stop()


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
    log.info("Causette démarre (modèle %s, transcription %s)", cfg.model, cfg.stt_engine)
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
