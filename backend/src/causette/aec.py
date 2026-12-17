"""Annulation d'écho : un PipeWire enfant qui charge libpipewire-module-echo-cancel.

Il crée une sortie « causette-aec-sink », où Piper joue, et une entrée
« causette-aec-source », le micro débarrassé de cette voix. C'est ce qui
permet de garder le micro ouvert pendant que Claude parle sans qu'il se
coupe lui-même.

Le module garde le micro physique actif tant qu'il tourne, même sans
personne pour l'écouter : GNOME allumerait son indicateur de micro. On ne le
lance donc que pendant une conversation, et il démarre en ~15 ms.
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

# WebRTC traite des blocs de 10 ms (480 échantillons à 48 kHz). Avec le quantum par défaut de
# PipeWire, arrondi à une puissance de 2 (512, 1024), la voix envoyée à la sortie perd un bloc
# toutes les 150 ms environ et grésille. Forcer 480 le temps de la conversation supprime ces trous.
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
        source.props   = {{ node.name = "{source}" node.force-quantum = 480 node.description = "Causette, micro sans écho" }}
        sink.props     = {{ node.name = "{sink}" node.force-quantum = 480 node.description = "Causette, voix de Claude" }}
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
        self.failed = False  # un échec vaut pour toute la vie du démon
        self._far_since: float | None = None  # premier son de Claude depuis le démarrage
        self._saturations = 0
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> bool:
        """Lance l'annulation d'écho si besoin ; False si elle est indisponible."""
        with self._lock:
            if self.running:
                return True
            if self.failed:
                return False
            self._far_since = None
            binary = shutil.which("pipewire")
            if not binary:
                log.warning("pipewire introuvable : pas de coupure à la voix")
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
                log.warning("annulation d'écho impossible : %s", err)
                self.failed = True
                return False
            while time.monotonic() - t0 < 2.0:
                if self.proc.poll() is not None:
                    break
                if _source_exists():
                    log.info("annulation d'écho prête en %.0f ms", (time.monotonic() - t0) * 1000)
                    return True
                time.sleep(0.02)
            log.warning("l'annulation d'écho ne démarre pas (code %s) : pas de coupure à la voix",
                        self.proc.poll())
            procs.stop(self.proc, timeout=0.3)
            self.proc = None
            self.failed = True
            return False

    def far_started(self) -> None:
        if self.running and self._far_since is None:
            self._far_since = time.monotonic()

    def settled(self, warmup: float) -> bool:
        """Vrai quand l'annulation a entendu Claude assez longtemps pour se caler.
        Avant que Claude parle, il n'y a pas d'écho à craindre."""
        since = self._far_since
        return since is None or time.monotonic() - since >= warmup

    def saturated(self) -> bool:
        """Sortie bloquée à plein volume : on arrête, pour relancer une fois.
        Renvoie False quand on y renonce pour la vie du démon."""
        self._saturations += 1
        log.warning("sortie de l'annulation d'écho saturée (%d fois)", self._saturations)
        if self._saturations >= 2:
            self.failed = True
        self.stop()
        return not self.failed

    def stop(self) -> None:
        with self._lock:
            proc, self.proc = self.proc, None
        if proc is not None:
            procs.stop(proc, timeout=0.5)
            log.info("annulation d'écho arrêtée")
