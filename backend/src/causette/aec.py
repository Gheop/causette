"""Echo cancellation: a child PipeWire that loads libpipewire-module-echo-cancel.

It creates an output "causette-aec-sink", where Piper plays, and an input
"causette-aec-source", the microphone stripped of that voice. This is what
keeps the microphone open while Claude speaks without Claude cutting itself
off.

The module keeps the physical microphone active as long as it runs, even with
nobody listening to it: GNOME would light its microphone indicator. So it only
runs during a conversation, and it starts in ~15 ms.
"""

import logging
import shutil
import subprocess
import threading
import time

from . import procs
from .config import STATE_DIR

log = logging.getLogger(__name__)

SOURCE = "causette-aec-source"
SINK = "causette-aec-sink"

# WebRTC processes 10 ms blocks (480 samples at 48 kHz). With PipeWire's default quantum,
# rounded to a power of 2 (512, 1024), the voice sent to the output drops a block about
# every 150 ms and crackles. Forcing 480 for the conversation removes these gaps.
_CONF = """\
context.properties = {{ log.level = 0 }}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
    {{ name = libpipewire-module-rt flags = [ ifexists nofail ] }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-echo-cancel
      args = {{
        audio.rate = 48000
        audio.channels = 1
        audio.position = [ MONO ]
        capture.props  = {{ node.name = "causette-aec-capture" node.force-quantum = 480{mic} }}
        source.props   = {{ node.name = "{source}" node.force-quantum = 480 node.description = "Causette, echo-free microphone" }}
        sink.props     = {{ node.name = "{sink}" node.force-quantum = 480 node.description = "Causette, Claude's voice" }}
        playback.props = {{ node.name = "causette-aec-playback" node.force-quantum = 480{speaker} }}
      }}
    }}
]
"""


def _target(device: str) -> str:
    return f' target.object = "{device}"' if device else ""


def _source_exists() -> bool:
    try:
        out = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True, timeout=2, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(line.split("\t")[1:2] == [SOURCE] for line in out.splitlines())


class EchoCancel:
    def __init__(self, cfg):
        self.cfg = cfg
        self.proc: subprocess.Popen | None = None
        self.failed = False  # one failure holds for the daemon's whole life
        self._far_since: float | None = None  # Claude's first sound since start
        self._saturations = 0
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> bool:
        """Start echo cancellation if needed; False if it is unavailable."""
        with self._lock:
            if self.running:
                return True
            if self.failed:
                return False
            self._far_since = None
            binary = shutil.which("pipewire")
            if not binary:
                log.warning("pipewire not found: no barge-in")
                self.failed = True
                return False
            conf = STATE_DIR / "aec.conf"
            conf.write_text(_CONF.format(source=SOURCE, sink=SINK, mic=_target(self.cfg.mic_device),
                                         speaker=_target(self.cfg.speaker_device)))
            t0 = time.monotonic()
            try:
                self.proc = procs.spawn([binary, "-c", str(conf)], stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
            except OSError as err:
                log.warning("echo cancellation failed: %s", err)
                self.failed = True
                return False
            while time.monotonic() - t0 < 2.0:
                if self.proc.poll() is not None:
                    break
                if _source_exists():
                    log.info("echo cancellation ready in %.0f ms", (time.monotonic() - t0) * 1000)
                    return True
                time.sleep(0.02)
            log.warning("echo cancellation does not start (code %s): no barge-in",
                        self.proc.poll())
            procs.stop(self.proc, timeout=0.3)
            self.proc = None
            self.failed = True
            return False

    def far_started(self) -> None:
        if self.running and self._far_since is None:
            self._far_since = time.monotonic()

    def settled(self, warmup: float) -> bool:
        """True once the cancellation has heard Claude long enough to settle.
        Before Claude speaks, there is no echo to fear."""
        since = self._far_since
        return since is None or time.monotonic() - since >= warmup

    def saturated(self) -> bool:
        """Output stuck at full volume: stop, to restart once.
        Returns False when giving up for the daemon's whole life."""
        self._saturations += 1
        log.warning("echo cancellation output saturated (%d times)", self._saturations)
        if self._saturations >= 2:
            self.failed = True
        self.stop()
        return not self.failed

    def stop(self) -> None:
        with self._lock:
            proc, self.proc = self.proc, None
        if proc is not None:
            procs.stop(proc, timeout=0.5)
            log.info("echo cancellation stopped")
