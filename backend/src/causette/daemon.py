"""Causette daemon, driven by the GNOME extension through JSON lines.

Standard input, one command per line:
  {"cmd": "toggle"}   microphone button: listen, end the sentence, or cut Claude off
  {"cmd": "listen"}   listen if nothing else is going on
  {"cmd": "stop"}     stop everything
  {"cmd": "say", "text": "..."}   message typed on the keyboard
  {"cmd": "reset"}    new conversation
  {"cmd": "permission", "id": "...", "allow": true|false}   answer to a permission request
  {"cmd": "quit"}

Standard output, one event per line:
  {"ev": "state", "state": "loading|idle|listening|transcribing|thinking|speaking"}
  {"ev": "levels", "src": "mic|voice", "bands": [0..1, ...]}
  {"ev": "partial", "text": "..."}   transcription in progress
  {"ev": "user", "text": "..."}      sentence sent to Claude
  {"ev": "assistant_start"} / {"ev": "assistant_delta", "text": "..."} / {"ev": "assistant_end", "text": "..."}
  {"ev": "reset"} / {"ev": "error", "message": "..."}
  {"ev": "permission", "id": "...", "tool": "...", "detail": "...", "voice": true|false, "word": "..."}
      project mode: a tool waits for approval (voice: it can be approved out loud)
  {"ev": "permission_done", "id": "...", "allow": true|false, "by": "voice|click|cancel", "heard": "..."}
States also include "permission": Claude waits for an answer.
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
from dataclasses import replace

import numpy as np

from . import aec, config, permissions, procs, projects
from .claude import ClaudeSession
from .i18n import _
from .spectrum import BANDS, Spectrum
from .stt import Stt
from .tts import Speaker
from .vad import FRAME, StreamingVad

log = logging.getLogger("causette")
_out_lock = threading.Lock()
_FRAME_S = FRAME / 16000
_SILENT = [0.0] * BANDS
# While Claude speaks, echo cancellation chops the voice into bursts: speech is
# counted over a sliding window rather than in a row. Measured on a digital echo
# test bench: echo leftovers reach 9 frames out of 14 above 0.5, never more than
# 6 above 0.7; a voice 9 dB above the echo reaches 9 frames out of 14 above 0.7
# in 0.3 to 0.5 s.
_BARGE_PROB = 0.7
_BARGE_WINDOW = 1.5  # window, as a multiple of barge_ms
# Echo cancellation takes about one second to settle on Claude's voice after
# it starts: leftover echo would cut Claude off from its first sentence.
_AEC_WARMUP_S = 1.5
# Echo cancellation output stuck at full volume for one second
# (seen twice on a virtual output test bench, never on the real microphone).
_SATURATED = 0.25  # mean of squares, i.e. an RMS of 0.5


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
        # One Claude per project, started the first time it is addressed; without
        # projects, a single plain conversation (name "").
        self.projects = projects.parse(cfg.projects, cfg.project, cfg.project_session)
        self.sessions: dict[str, ClaudeSession] = {}
        self.current = self.projects[0].name if self.projects else ""
        self.aec = aec.EchoCancel(cfg)
        self.listen_id = 0  # changing this number stops the listening and transcription in progress
        self.end_now = False
        # The current listening only watches for a voice that would cut Claude off,
        # without showing the microphone or counting the wait time.
        self.watching = False
        self.loaded = threading.Event()
        # Project mode: permission requests waiting, oldest first. Only the first one
        # is asked out loud; the window can answer any of them.
        self.requests: deque = deque()
        self.asking = False  # the voice is saying a permission question
        self.answering: str | None = None  # request whose spoken answer the microphone awaits
        self.turn_open = False  # Claude has not finished its reply yet

    # States

    def set_state(self, state: str) -> None:
        with self.lock:
            if state == self.state:
                return
            self.state = state
        log.info("state: %s", state)
        emit("state", state=state)
        if state == "idle":
            self.aec.stop()
            self.speaker.sink = ""

    def preload(self) -> None:
        self.set_state("loading")
        try:
            self.speaker.load()
            threading.Thread(target=self._load_stt, daemon=True, name="stt-load").start()
            emit("project", name=self.current, names=[p.name for p in self.projects])
            self.claude.start()
            self.stt.live_ready.wait()
        except Exception as err:
            log.exception("loading")
            emit("error", message=_("Loading failed: {err}").format(err=err))
        self.loaded.set()
        with self.lock:
            if self.state == "loading":
                self.set_state("idle")

    def _load_stt(self) -> None:
        try:
            self.stt.load()
        except Exception as err:
            log.exception("loading transcription")
            emit("error", message=_("Transcription unavailable: {err}").format(err=err))
            self.stt.live_ready.set()

    # Commands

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
            else:  # thinking, speaking: cut Claude off and listen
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
        elif cmd == "permission":
            self._decide(str(msg.get("id", "")), bool(msg.get("allow")), "click")
        elif cmd == "reset":
            self.interrupt()
            self.set_state("idle")
            emit("reset")
            threading.Thread(target=self._reset_sessions, daemon=True).start()
        else:
            log.warning("unknown command: %r", msg)

    def interrupt(self) -> None:
        with self.lock:
            self.listen_id += 1
        self._refuse_all()
        self._cut_claude()

    def _cut_claude(self) -> None:
        for session in list(self.sessions.values()):
            session.interrupt()
        self.speaker.stop()
        emit("levels", src="voice", bands=_SILENT)

    # Listening

    def start_listening(self) -> None:
        with self.lock:
            self.listen_id += 1
            lid = self.listen_id
            self.end_now = False
            self.watching = False
        self.set_state("listening")
        threading.Thread(target=self._listen, args=(lid,), daemon=True, name="listen").start()

    def _start_watching(self) -> None:
        """Microphone open while Claude thinks and speaks, to cut it off by voice."""
        with self.lock:
            self.listen_id += 1
            lid = self.listen_id
            self.end_now = False
            self.watching = True
        threading.Thread(target=self._listen, args=(lid,), daemon=True, name="watch").start()

    def _mic_source(self) -> str | None:
        """Source to listen to, None if we cannot watch for a voice without hearing ourselves."""
        if self.cfg.barge_in and self.aec.start():
            self.speaker.sink = aec.SINK
            return aec.SOURCE
        return None if self.watching else self.cfg.mic_device

    def _stop_watching(self, lid: int) -> bool:
        """Quietly stop watching; False if this listening was not watching."""
        with self.lock:
            if lid != self.listen_id or not self.watching:
                return False
            self.watching = False
            return True

    def _listen(self, lid: int) -> None:
        if not self.stt.live_ready.wait(60) or not self.stt.ready:
            if self._stop_watching(lid):
                return  # the error will come at the listening that follows the reply
            emit("error", message=_("Transcription is not ready."))
            self.set_state("idle")
            return
        source = self._mic_source()
        if lid != self.listen_id:
            if self.state == "idle":  # stopped while echo cancellation was starting
                self.aec.stop()
            return
        if source is None:
            # No echo cancellation: do not watch, and the end of the
            # reply will open the microphone as before.
            self._stop_watching(lid)
            return
        try:
            mic = procs.spawn(
                ["parec", "--raw", "--format=s16le", "--rate=16000", "--channels=1",
                 "--latency-msec=30", "--client-name=Causette", "--stream-name=Microphone",
                 *([f"--device={source}"] if source else [])],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError as err:
            if self._stop_watching(lid):
                log.warning("microphone unavailable during the reply: %s", err)
                return
            emit("error", message=_("Microphone unavailable: {err}").format(err=err))
            self.set_state("idle")
            return
        vad = StreamingVad()
        live = self.stt.recognizer()
        spectrum = Spectrum(16000)
        preroll: deque = deque(maxlen=int(0.5 / _FRAME_S))
        # While watching, two seconds of audio: the voice that cuts Claude off
        # started before barge_ms of speech was reached.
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
                        emit("error", message=_("The microphone stopped."))
                    break
                x = np.frombuffer(data, np.int16).astype(np.float32) / 32768.0
                if source == aec.SOURCE:
                    energy.append(float(np.mean(x * x)))
                    if len(energy) == energy.maxlen and np.mean(energy) > _SATURATED:
                        saturated = True
                        break
                prob = vad(x)
                if watching and not self.watching:
                    # Claude has finished speaking: normal listening takes over,
                    # with what we started saying during the end of the reply.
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
                        log.info("barge-in: cut off by voice")
                        self._cut_claude()
                        self.set_state("listening")
                    watching = False
                    speech = True
                    # The sentence starts at the first voiced frame of the window,
                    # plus the usual pre-roll: before that, it is Claude's voice.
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
                # Claude is speaking into the echo cancellation output: do not pull it
                # out from under it, the listening after the reply will handle it.
                log.warning("echo cancellation output saturated during the reply: watching stopped")
                return
            if not self.aec.saturated():
                self.speaker.sink = ""
            self._listen(lid)  # same listening, on a fresh echo cancellation or the raw microphone
            return
        if watching:  # the microphone stopped during the reply
            self._stop_watching(lid)
            return
        if not speech:
            emit("partial", text="")
            if not self._answer_heard(""):
                self.set_state("idle")
            return
        self._finish(lid, np.concatenate(frames), live.text)

    def _finish(self, lid: int, audio: np.ndarray, live_text: str) -> None:
        self.set_state("transcribing")
        t0 = time.monotonic()
        try:
            text = self.stt.final(audio, live_text)
        except Exception:
            log.exception("final transcription")
            text = live_text
        log.info("transcription in %.2f s (%.1f s of audio): %r", time.monotonic() - t0, len(audio) / 16000, text)
        if lid != self.listen_id:
            return
        emit("partial", text="")
        if self._answer_heard(text):
            return
        if not text:
            self.set_state("idle")
            return
        self.user_turn(text)

    # Claude's turn

    def user_turn(self, text: str) -> None:
        addressed = projects.route(text, self.projects) if len(self.projects) > 1 else None
        with self.lock:
            self.turn_open = True
            switched = addressed is not None and addressed.name != self.current
            if switched:
                self.current = addressed.name
        if switched:
            log.info("project: %s", self.current)
            emit("project", name=self.current, names=[p.name for p in self.projects])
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
        with self.lock:
            self.turn_open = False
        emit("assistant_end", text=text)
        self.speaker.flush()

    def _on_error(self, message: str) -> None:
        log.error("Claude: %s", message)
        emit("error", message=message)
        with self.lock:
            self.listen_id += 1
            self.turn_open = False
        self._refuse_all()
        self.speaker.stop()
        self.set_state("idle")

    def _on_speech_start(self) -> None:
        self.aec.far_started()
        if not self.asking:
            self.set_state("speaking")

    def _on_speech_done(self) -> None:
        with self.lock:
            asking, self.asking = self.asking, False
            head = self.requests[0] if self.requests else None
            turn_open = self.turn_open
        if asking and head is not None:
            if head["voice"]:
                self._listen_for_answer(head["id"])
            return  # otherwise the window answers
        if head is not None:
            self._ask(head)
            return
        if turn_open and self.state in ("permission", "thinking", "speaking"):
            # Claude carries on after a permission: back to its turn.
            self.set_state("thinking")
            if self.cfg.barge_in:
                self._start_watching()
            return
        if self.state not in ("thinking", "speaking"):
            return
        with self.lock:
            watching, self.watching = self.watching, False
            if watching and not self.cfg.auto_listen:
                self.listen_id += 1
        if not self.cfg.auto_listen:
            self.set_state("idle")
        elif watching:
            # The microphone is already watching: it switches to listening without
            # reopening, and keeps what we started saying during the end of the reply.
            self.set_state("listening")
        else:
            self.start_listening()

    # Claude sessions

    @property
    def claude(self) -> ClaudeSession:
        """The session of the project addressed last (the only one without projects)."""
        return self._session(self.current)

    def _project(self, name: str) -> projects.Project:
        return next(p for p in self.projects if p.name == name)

    def _session(self, name: str) -> ClaudeSession:
        with self.lock:
            session = self.sessions.get(name)
            if session is None:
                cfg = self.cfg
                if name:
                    project = self._project(name)
                    cfg = replace(self.cfg, project=project.path, project_session=project.session)
                session = ClaudeSession(
                    cfg, self._on_delta, self._on_reply, self._on_error,
                    lambda request_id, tool, tool_input: self._on_permission(name, request_id, tool, tool_input))
                self.sessions[name] = session
            return session

    def _reset_sessions(self) -> None:
        """New conversation: every project starts over from a fresh copy of its latest session."""
        with self.lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
        for session in sessions:
            session.close()
        self.claude.start()

    # Permissions (project mode)

    def _on_permission(self, name: str, request_id: str, tool: str, tool_input: dict) -> None:
        """Called by Claude's thread: must not wait for the answer."""
        project = self._project(name).path
        request = {"id": request_id, "tool": tool, "input": tool_input, "project": name,
                   "session": self.sessions[name], "voice": permissions.voice_allowed(tool, tool_input, project)}
        with self.lock:
            self.requests.append(request)
            first = len(self.requests) == 1
            # Claude is waiting: nothing to cut off by voice until it is answered.
            self.listen_id += 1
            self.watching = False
        log.info("permission asked: %s %r (voice: %s)", tool, permissions.describe(tool, tool_input, project),
                 request["voice"])
        emit("permission", id=request_id, tool=tool, detail=permissions.describe(tool, tool_input, project),
             voice=request["voice"], word=self.cfg.voice_text("approve_word"),
             project=name if len(self.projects) > 1 else "")
        if first:
            # Say what Claude wrote so far; the end of that speech asks the question.
            self.speaker.flush()

    def _ask(self, request: dict) -> None:
        cfg, tool, tool_input = self.cfg, request["tool"], request["input"]
        target = permissions.spoken_target(tool, tool_input, self._project(request["project"]).path)
        # With several projects, say which one asks.
        who = request["project"] if len(self.projects) > 1 else "Claude"
        if request["voice"]:
            text = cfg.voice_text("ask_voice", who=who, target=target)
        else:
            if tool == "Bash":
                action = cfg.voice_text("run")
            elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                action = cfg.voice_text("edit", target=target)
            else:
                action = cfg.voice_text("use", target=tool)
            text = cfg.voice_text("ask_click", who=who, action=action)
        with self.lock:
            self.asking = True
        self.set_state("permission")
        self.speaker.feed(text)
        self.speaker.flush()

    def _listen_for_answer(self, request_id: str) -> None:
        """A listening of its own, opened once the question is said: the question's echo
        and the end of Claude's reply never count as the answer."""
        with self.lock:
            if not self.requests or self.requests[0]["id"] != request_id:
                return
            self.listen_id += 1
            lid = self.listen_id
            self.end_now = False
            self.watching = False
            self.answering = request_id
        threading.Thread(target=self._listen, args=(lid,), daemon=True, name="answer").start()

    def _answer_heard(self, text: str) -> bool:
        """Settle the request awaiting a spoken answer; False if none was."""
        with self.lock:
            request_id, self.answering = self.answering, None
        if request_id is None:
            return False
        allow = permissions.is_approval(text, self.cfg.voice_text("approve_word"))
        log.info("permission %s by voice: %r", "approved" if allow else "refused", text)
        self._decide(request_id, allow, "voice", heard=text)
        return True

    def _decide(self, request_id: str, allow: bool, by: str, heard: str = "") -> None:
        with self.lock:
            request = next((r for r in self.requests if r["id"] == request_id), None)
            if request is None:
                return
            was_first = request is self.requests[0]
            self.requests.remove(request)
            if self.answering == request_id:
                self.answering = None
                self.listen_id += 1  # the window answered while the microphone waited
            if was_first:
                self.asking = False
        request["session"].answer_permission(request_id, allow, request["input"])
        emit("permission_done", id=request_id, allow=allow, by=by, heard=heard)
        if was_first and by != "cancel":
            self.speaker.stop()  # a click can come while the question is still being said
            self.set_state("thinking")
            self.speaker.feed(self.cfg.voice_text("approved" if allow else "refused"))
            self.speaker.flush()  # its end asks the next request or goes back to Claude's turn

    def _refuse_all(self) -> None:
        """Interrupting, starting over or an error refuses whatever is still waiting."""
        with self.lock:
            waiting = [r["id"] for r in self.requests]
        for request_id in waiting:
            self._decide(request_id, False, "cancel")
        with self.lock:
            self.asking = False
            self.answering = None

    def shutdown(self) -> None:
        with self.lock:
            self.listen_id += 1
        self.speaker.stop()
        for session in list(self.sessions.values()):
            session.close()
        self.aec.stop()


def main() -> None:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    log_path = config.STATE_DIR / "daemon.log"
    handlers: list[logging.Handler] = [logging.FileHandler(log_path)]
    if sys.stderr.isatty():
        handlers.append(logging.StreamHandler(sys.stderr))
    else:
        # Started by gnome-shell: tracebacks and messages from native
        # libraries would go to the system journal, keep them here instead.
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        os.dup2(fd, 2)
        os.close(fd)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)
    cfg = config.load()
    daemon = Daemon(cfg)
    signal.signal(signal.SIGTERM, lambda *_: (daemon.shutdown(), sys.exit(0)))
    threading.Thread(target=daemon.preload, daemon=True, name="preload").start()
    log.info("Causette starting (model %s, transcription %s)", cfg.model, cfg.stt_engine)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                log.warning("unreadable line: %r", line)
                continue
            if msg.get("cmd") == "quit":
                break
            daemon.handle(msg)
    finally:
        daemon.shutdown()
        log.info("Causette stopping")


if __name__ == "__main__":
    main()
