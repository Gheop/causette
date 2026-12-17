"""Conversation with Claude: a single `claude -p` process in stream-json, kept open.

The Claude Code CLI goes through the user's subscription, without an API key.
Started without tools, settings or CLAUDE.md (--setting-sources ""), it acts
as a plain conversation partner, with a system prompt written for speech.

In project mode, it runs in the project folder with its tools and the project's
CLAUDE.md, in a copy of the latest session (--continue --fork-session), so it
never writes into a session open elsewhere. Settings stay off: the user's
default mode or the project's allow rules would approve tools on their own.
In the default permission mode, every request that Claude Code does not
consider read-only comes to the daemon (--permission-prompt-tool stdio).
"""

import json
import logging
import os
import shutil
import subprocess
import threading
import uuid
from collections import deque
from pathlib import Path

from . import procs
from .config import STATE_DIR
from .i18n import _

log = logging.getLogger(__name__)


def find_claude(configured: str) -> str:
    candidates = [configured, os.path.expanduser("~/.local/bin/claude"), shutil.which("claude") or ""]
    for path in candidates:
        if path and os.access(path, os.X_OK):
            return path
    raise FileNotFoundError(_("claude CLI not found: set claude_bin in ~/.config/causette/config.toml"))


class ClaudeSession:
    """on_delta(text) as the reply streams in, on_done(text) at the end of a turn,
    on_error(message) if a turn fails or the process dies, and in project mode
    on_permission(request_id, tool, input) when a tool needs approval: answer
    it with answer_permission(), from any thread."""

    def __init__(self, cfg, on_delta, on_done, on_error, on_permission=None):
        self.cfg = cfg
        self.on_delta = on_delta
        self.on_done = on_done
        self.on_error = on_error
        self.on_permission = on_permission
        self.proc: subprocess.Popen | None = None
        self._turns: deque = deque()  # turns sent, oldest first
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return
            args = [
                find_claude(self.cfg.claude_bin), "-p",
                "--input-format", "stream-json", "--output-format", "stream-json",
                "--include-partial-messages", "--verbose",
                "--model", self.cfg.model,
                "--setting-sources", "",
                "--strict-mcp-config",
            ]
            if self.cfg.project:
                work = Path(self.cfg.project)
                if not work.is_dir():
                    raise FileNotFoundError(_("Project folder not found: {path}").format(path=self.cfg.project))
                resume = ["--resume", self.cfg.project_session] if self.cfg.project_session else ["--continue"]
                args += [*resume, "--fork-session",
                         "--permission-mode", "default", "--permission-prompt-tool", "stdio",
                         "--append-system-prompt", self.cfg.project_prompt()]
            else:
                work = STATE_DIR / "work"
                work.mkdir(parents=True, exist_ok=True)
                args += ["--tools", self.cfg.tools, "--no-session-persistence",
                         "--system-prompt", self.cfg.system_prompt()]
            errlog = open(STATE_DIR / "claude.log", "ab")
            self.proc = procs.spawn(args, cwd=work, env=procs.clean_env(), stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=errlog, text=True, bufsize=1)
            errlog.close()
            self._turns.clear()
            threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="claude").start()
            log.info("claude started (model %s, pid %d, %s)", self.cfg.model, self.proc.pid,
                     f"project {work}" if self.cfg.project else "conversation")

    def send(self, text: str) -> None:
        self.start()
        turn = {"ignored": False, "text": ""}
        with self._lock:
            self._turns.append(turn)
            self._write({"type": "user", "message": {"role": "user", "content": text}})

    def interrupt(self) -> None:
        """Drop the turns in progress: nothing more from them is passed on."""
        with self._lock:
            if not self._turns:
                return
            for turn in self._turns:
                turn["ignored"] = True
            self._write({"type": "control_request", "request_id": f"int-{uuid.uuid4().hex[:8]}",
                         "request": {"subtype": "interrupt"}})

    def answer_permission(self, request_id: str, allow: bool, tool_input: dict | None = None) -> None:
        """Never returns Claude Code's permission suggestions: approving once must not
        turn into a rule or a mode for the rest of the session."""
        if allow:
            response = {"behavior": "allow", "updatedInput": tool_input or {}}
        else:
            response = {"behavior": "deny", "message": "The user refused this action."}
        with self._lock:
            if self.proc is None:
                return
            self._write({"type": "control_response", "response": {
                "subtype": "success", "request_id": request_id, "response": response}})

    def reset(self) -> None:
        """New conversation: start over with a fresh process."""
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
            log.error("cannot write to claude: %s", err)

    def _read(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = event.get("type")
            if kind == "control_request":
                request = event.get("request", {})
                if request.get("subtype") == "can_use_tool":
                    if self.on_permission is None:
                        self.answer_permission(event.get("request_id", ""), False)
                    else:
                        self.on_permission(event.get("request_id", ""), request.get("tool_name", ""),
                                           request.get("input") or {})
            elif kind == "stream_event":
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
                    self.on_error(str(event.get("result") or event.get("subtype") or _("Claude error")))
                else:
                    self.on_done(turn["text"])
        # End of stream: the process died (or close() stopped it).
        code = proc.wait()
        with self._lock:
            current = self.proc is proc
            if current:
                self.proc = None
                pending = any(not t["ignored"] for t in self._turns)
                self._turns.clear()
        if current:
            log.error("claude stopped (code %s)", code)
            if pending:
                self.on_error(_("Claude stopped (code {code}), see ~/.local/state/causette/claude.log").format(code=code))
