"""Conversation avec Claude : un seul processus `claude -p` en stream-json, gardé ouvert.

Le CLI de Claude Code passe par l'abonnement de l'utilisateur, sans clé API.
Lancé sans outils, sans réglages ni CLAUDE.md (--setting-sources ""), il sert
de simple interlocuteur, avec un prompt système écrit pour l'oral.
"""

import json
import logging
import os
import shutil
import subprocess
import threading
import uuid
from collections import deque

from . import procs
from .config import STATE_DIR

log = logging.getLogger(__name__)


def find_claude(configured: str) -> str:
    candidates = [configured, os.path.expanduser("~/.local/bin/claude"), shutil.which("claude") or ""]
    for path in candidates:
        if path and os.access(path, os.X_OK):
            return path
    raise FileNotFoundError("CLI claude introuvable : renseigner claude_bin dans ~/.config/causette/config.toml")


class ClaudeSession:
    """on_delta(text) au fil de la réponse, on_done(text) à la fin d'un tour,
    on_error(message) si un tour échoue ou si le processus meurt."""

    def __init__(self, cfg, on_delta, on_done, on_error):
        self.cfg = cfg
        self.on_delta = on_delta
        self.on_done = on_done
        self.on_error = on_error
        self.proc: subprocess.Popen | None = None
        self._turns: deque = deque()  # tours envoyés, le plus ancien en tête
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return
            work = STATE_DIR / "work"
            work.mkdir(parents=True, exist_ok=True)
            args = [
                find_claude(self.cfg.claude_bin), "-p",
                "--input-format", "stream-json", "--output-format", "stream-json",
                "--include-partial-messages", "--verbose",
                "--model", self.cfg.model,
                "--tools", self.cfg.tools,
                "--setting-sources", "",
                "--strict-mcp-config",
                "--no-session-persistence",
                "--system-prompt", self.cfg.system_prompt(),
            ]
            errlog = open(STATE_DIR / "claude.log", "ab")
            self.proc = procs.spawn(args, cwd=work, env=procs.clean_env(), stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=errlog, text=True, bufsize=1)
            errlog.close()
            self._turns.clear()
            threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="claude").start()
            log.info("claude lancé (modèle %s, pid %d)", self.cfg.model, self.proc.pid)

    def send(self, text: str) -> None:
        self.start()
        turn = {"ignored": False, "text": ""}
        with self._lock:
            self._turns.append(turn)
            self._write({"type": "user", "message": {"role": "user", "content": text}})

    def interrupt(self) -> None:
        """Abandonne les tours en cours : plus rien n'en sera transmis."""
        with self._lock:
            if not self._turns:
                return
            for turn in self._turns:
                turn["ignored"] = True
            self._write({"type": "control_request", "request_id": f"int-{uuid.uuid4().hex[:8]}",
                         "request": {"subtype": "interrupt"}})

    def reset(self) -> None:
        """Nouvelle conversation : on repart d'un processus neuf."""
        self.close()
        self.start()

    def close(self) -> None:
        with self._lock:
            proc, self.proc = self.proc, None
            self._turns.clear()
        if proc is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
            procs.stop(proc, timeout=2)

    def _write(self, message: dict) -> None:
        try:
            self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except (OSError, AttributeError, ValueError) as err:
            log.error("écriture vers claude impossible : %s", err)

    def _read(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = event.get("type")
            if kind == "stream_event":
                inner = event.get("event", {})
                if inner.get("type") == "content_block_delta" and inner.get("delta", {}).get("type") == "text_delta":
                    turn = self._turns[0] if self._turns else None
                    if turn is not None and not turn["ignored"]:
                        delta = inner["delta"]["text"]
                        turn["text"] += delta
                        self.on_delta(delta)
            elif kind == "result":
                with self._lock:
                    turn = self._turns.popleft() if self._turns else None
                if turn is None or turn["ignored"]:
                    continue
                if event.get("is_error"):
                    self.on_error(str(event.get("result") or event.get("subtype") or "erreur de Claude"))
                else:
                    self.on_done(turn["text"])
        # Fin du flux : le processus est mort (ou close() l'a arrêté).
        code = proc.wait()
        with self._lock:
            current = self.proc is proc
            if current:
                self.proc = None
                pending = any(not t["ignored"] for t in self._turns)
                self._turns.clear()
        if current:
            log.error("claude s'est arrêté (code %s)", code)
            if pending:
                self.on_error(f"Claude s'est arrêté (code {code}), voir ~/.local/state/causette/claude.log")
