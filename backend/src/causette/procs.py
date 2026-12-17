"""Child processes (parec, pacat, claude) that die with the daemon."""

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
    # If gnome-shell kills the daemon without giving it time to clean up,
    # the kernel sends SIGTERM to the children instead of leaving them orphaned.
    _libc.prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)


# PR_SET_PDEATHSIG follows the *thread* that started the child, not the process:
# a child started from a short-lived thread would be killed when that thread
# ends. So every spawn goes through this thread, which lives as long as the
# daemon.
_requests: queue.Queue = queue.Queue()


def _spawner() -> None:
    while True:
        args, kwargs, box, done = _requests.get()
        try:
            box.append(subprocess.Popen(args, preexec_fn=_die_with_parent, **kwargs))
        except Exception as err:  # passed back to the caller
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
    """Shrink a pipe's buffer so that writing keeps pace with audio playback."""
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
    # Close the pipe ourselves: left to the garbage collector, its flush to a
    # dead process raises a BrokenPipeError in some random thread.
    for stream in (proc.stdin, proc.stdout):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def clean_env() -> dict[str, str]:
    """Environment without the variables of a parent Claude Code session."""
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("CLAUDE_CODE_") or key in ("CLAUDECODE", "CLAUDE_PID", "AI_AGENT"):
            del env[key]
    return env
