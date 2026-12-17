"""Which tool requests can be approved by voice, and how to show them.

A misheard word must never run a command or touch what controls the project:
by voice, only edits to ordinary files inside the project are approved.
Everything else (shell commands, web, MCP tools, files outside the project,
git internals, Claude settings, secrets) needs a click in the window.
"""

import json
import os
import re
import unicodedata

_EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
# A hook or a setting changed by voice would run commands later without asking.
_PROTECTED_DIRS = {".git", ".claude", ".husky", ".githooks"}
_PROTECTED_FILES = re.compile(r"^(CLAUDE\.md|\.env.*|\.envrc)$", re.IGNORECASE)


def _target(tool_input: dict) -> str:
    return str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")


def _inside(project: str, path: str) -> str | None:
    """Path relative to the project, or None if it resolves outside it."""
    if not project or not path:
        return None
    root = os.path.realpath(os.path.expanduser(project))
    real = os.path.realpath(path if os.path.isabs(path) else os.path.join(root, path))
    if os.path.commonpath([root, real]) != root or real == root:
        return None
    return os.path.relpath(real, root)


def voice_allowed(tool: str, tool_input: dict, project: str) -> bool:
    if tool not in _EDIT_TOOLS:
        return False
    rel = _inside(project, _target(tool_input))
    if rel is None:
        return False
    parts = rel.split(os.sep)
    if any(part in _PROTECTED_DIRS for part in parts[:-1]):
        return False
    return not _PROTECTED_FILES.match(parts[-1])


def describe(tool: str, tool_input: dict, project: str) -> str:
    """What the request really does, from its input and not from the model's description."""
    if tool == "Bash":
        return str(tool_input.get("command", ""))
    if tool in _EDIT_TOOLS:
        path = _target(tool_input)
        return _inside(project, path) or path
    text = json.dumps(tool_input, ensure_ascii=False)
    return text if len(text) <= 300 else text[:300] + "…"


def spoken_target(tool: str, tool_input: dict, project: str) -> str:
    """The file name alone: a full path read out loud is hard to follow."""
    return os.path.basename(_target(tool_input)) or tool


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"\w+", text))


def is_approval(utterance: str, word: str) -> bool:
    """The whole utterance must be the approval word: "ne valide pas" or a sentence
    from the TV that contains it is a refusal."""
    return bool(word) and _normalize(utterance) == _normalize(word)
