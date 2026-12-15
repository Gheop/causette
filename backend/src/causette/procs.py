"""Processus enfants (parec, pacat, claude) qui meurent avec le démon."""

import ctypes
import fcntl
import os
import queue
import signal
import subprocess
import threading

_PR_SET_PDEATHSIG = 1
_F_SETPIPE_SZ = 1031
_libc = ctypes.CDLL(None, use_errno=True)


def _die_with_parent() -> None:
    # Si gnome-shell tue le démon sans lui laisser le temps de nettoyer,
    # le noyau envoie SIGTERM aux enfants au lieu de les laisser orphelins.
    _libc.prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)


# PR_SET_PDEATHSIG suit le *thread* qui a lancé l'enfant, pas le processus :
# un enfant lancé depuis un thread de courte durée serait tué à la fin de ce
# thread. Tous les lancements passent donc par ce thread, qui vit autant que
# le démon.
_requests: queue.Queue = queue.Queue()


def _spawner() -> None:
    while True:
        args, kwargs, box, done = _requests.get()
        try:
            box.append(subprocess.Popen(args, preexec_fn=_die_with_parent, **kwargs))
        except Exception as err:  # renvoyé à l'appelant
            box.append(err)
        done.set()


threading.Thread(target=_spawner, daemon=True, name="spawner").start()


def spawn(args: list[str], **kwargs) -> subprocess.Popen:
    box: list = []
    done = threading.Event()
    _requests.put((args, kwargs, box, done))
    done.wait()
    if isinstance(box[0], Exception):
        raise box[0]
    return box[0]


def shrink_pipe(stream, size: int = 4096) -> None:
    """Réduit le tampon d'un tube pour que l'écriture suive la lecture du son."""
    try:
        fcntl.fcntl(stream.fileno(), _F_SETPIPE_SZ, size)
    except OSError:
        pass


def stop(proc: subprocess.Popen | None, timeout: float = 1.0) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    # Fermer le tube nous-mêmes : laissé au ramasse-miettes, son vidage vers un
    # processus mort lève un BrokenPipeError dans un thread quelconque.
    for stream in (proc.stdin, proc.stdout):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def clean_env() -> dict[str, str]:
    """Environnement sans les variables d'une session Claude Code parente."""
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("CLAUDE_CODE_") or key in ("CLAUDECODE", "CLAUDE_PID", "AI_AGENT"):
            del env[key]
    return env
