"""Claude's voice: Piper sentence by sentence, played by pacat at the pace of the audio."""

import logging
import queue
import re
import subprocess
import threading
import time
from collections import deque

import numpy as np

from . import procs
from .spectrum import Spectrum

log = logging.getLogger(__name__)

_SENTENCE_END = re.compile(r"(?<=[.!?…:;])\s+|\n+")
_MIN_SENTENCE = 25  # below this, wait for the next sentence and join them
_CHUNK_S = 0.02
_LEAD_CHUNKS = 10  # 200 ms ahead in pacat, against dropouts


def speakable(text: str, link_word: str = "") -> str:
    """Remove what a speech synthesizer would read badly."""
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"https?://\S+", link_word, text)
    text = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_#`>|~]", "", text)
    text = text.replace("—", ", ").replace("–", ", ")
    text = re.sub(r"[\U0001F000-\U0001FFFF☀-➿️]", "", text)
    return re.sub(r"\s+", " ", text).strip()


class Speaker:
    """Receives text as it streams in, speaks it, and publishes the levels of the audio played.

    on_levels(bands): called every 20 ms while audio is playing.
    on_start(): first sound of a turn. on_done(): everything is said after flush().
    """

    def __init__(self, cfg, on_levels, on_start, on_done):
        self.cfg = cfg
        self.on_levels = on_levels
        self.on_start = on_start
        self.on_done = on_done
        self.voice = None
        self.rate = 22050
        self._text = ""
        self._sentences: queue.Queue = queue.Queue()
        self._audio: queue.Queue = queue.Queue()
        self._generation = 0
        self._lock = threading.Lock()
        self._player: subprocess.Popen | None = None
        self.sink = ""  # forced output (the echo cancellation one), otherwise speaker_device
        threading.Thread(target=self._synth_loop, daemon=True, name="synth").start()
        threading.Thread(target=self._play_loop, daemon=True, name="play").start()

    def load(self) -> None:
        from piper_tts import PiperVoice, SynthesisConfig

        self.voice = PiperVoice.load(self.cfg.voice)
        self.rate = self.voice.config.sample_rate
        self.syn_config = SynthesisConfig(length_scale=1.0 / max(self.cfg.voice_speed, 0.3))
        log.info("Voice loaded: %s", self.cfg.voice)

    # Text side (called by Claude's thread)

    def feed(self, delta: str) -> None:
        with self._lock:
            self._text += delta
            parts = _SENTENCE_END.split(self._text)
            ready, self._text = parts[:-1], parts[-1]
            pending = ""
            for part in ready:
                pending = (pending + " " + part).strip()
                if len(pending) >= _MIN_SENTENCE:
                    self._sentences.put((self._generation, pending))
                    pending = ""
            if pending:
                self._text = pending + " " + self._text

    def flush(self) -> None:
        """End of the reply: say the rest, then call on_done."""
        with self._lock:
            rest, self._text = self._text.strip(), ""
            if rest:
                self._sentences.put((self._generation, rest))
            self._sentences.put((self._generation, None))

    def stop(self) -> None:
        """Stop speaking right away and forget what was left to say."""
        with self._lock:
            self._generation += 1
            self._text = ""
            player, self._player = self._player, None
        procs.stop(player, timeout=0.3)

    # Internal threads

    def _synth_loop(self) -> None:
        while True:
            gen, sentence = self._sentences.get()
            if gen != self._generation:
                continue
            if sentence is None:
                self._audio.put((gen, None))
                continue
            text = speakable(sentence, self.cfg.link_word())
            if not text or self.voice is None:
                continue
            try:
                chunks = list(self.voice.synthesize(text, syn_config=self.syn_config))
            except Exception:
                log.exception("Piper could not say: %r", text)
                continue
            if chunks and gen == self._generation:
                pcm = np.concatenate([np.frombuffer(c.audio_int16_bytes, np.int16) for c in chunks])
                # A breath between two sentences, as in speech.
                pcm = np.concatenate([pcm, np.zeros(int(self.rate * 0.18), np.int16)])
                self._audio.put((gen, pcm))

    def _open_player(self) -> subprocess.Popen:
        proc = procs.spawn(
            ["pacat", "--raw", "--format=s16le", f"--rate={self.rate}", "--channels=1",
             "--latency-msec=120", "--client-name=Causette", "--stream-name=Claude",
             *([f"--device={device}"] if (device := self.sink or self.cfg.speaker_device) else [])],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        procs.shrink_pipe(proc.stdin)
        return proc

    def _play_loop(self) -> None:
        """Write audio to pacat 200 ms ahead and publish the levels of each
        20 ms chunk at the moment it comes out of the speaker."""
        spectrum = Spectrum(self.rate)
        step = int(self.rate * _CHUNK_S)
        backlog: deque = deque()  # chunks written, not yet "heard"
        turn_gen = -1
        player = None
        t0 = 0.0
        emitted = 0

        def emit_next() -> None:
            nonlocal emitted
            delay = t0 + emitted * _CHUNK_S - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            chunk = backlog.popleft()
            spectrum.push(chunk.astype(np.float32) / 32768.0)
            self.on_levels(spectrum.levels())
            emitted += 1

        while True:
            if turn_gen != self._generation and player is not None:
                # stop() killed pacat: start from scratch.
                backlog.clear()
                player = None
                spectrum.reset()
            timeout = None
            if backlog:
                timeout = max(0.0, t0 + emitted * _CHUNK_S - time.monotonic())
            try:
                gen, pcm = self._audio.get(timeout=timeout)
            except queue.Empty:
                if turn_gen == self._generation:
                    emit_next()
                else:
                    backlog.clear()
                continue
            if gen != self._generation:
                continue

            if pcm is None:
                while backlog and gen == self._generation:
                    emit_next()
                with self._lock:
                    if self._player is player:
                        self._player = None
                if player is not None:
                    try:
                        player.stdin.close()
                        player.wait(2)
                    except (OSError, subprocess.TimeoutExpired):
                        procs.stop(player)
                player = None
                spectrum.reset()
                self.on_levels([0.0] * len(spectrum.smooth))
                if gen == self._generation:
                    self.on_done()
                continue

            with self._lock:
                if gen != self._generation:
                    continue
                if player is None:
                    player = self._player = self._open_player()
                    turn_gen = gen
                    t0, emitted = time.monotonic(), 0
                    backlog.clear()
                    first = True
                else:
                    first = False
            if first:
                self.on_start()
            now = time.monotonic()
            if not backlog and now > t0 + emitted * _CHUNK_S:
                # Synthesis fell behind and pacat ran dry: realign.
                t0 = now - emitted * _CHUNK_S
            for i in range(0, len(pcm), step):
                if gen != self._generation:
                    break
                chunk = pcm[i:i + step]
                try:
                    player.stdin.write(chunk.tobytes())
                    player.stdin.flush()
                except (OSError, ValueError):
                    break
                backlog.append(chunk)
                while len(backlog) > _LEAD_CHUNKS and gen == self._generation:
                    emit_next()
