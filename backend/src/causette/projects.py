"""Project mode with several projects: which one a sentence is addressed to.

The user starts a sentence with a project's name ("Mantan, où en sont les
tests ?"). Transcription often garbles names ("Mentant", "Ses box"), so the
first words are compared to the name and its aliases with some tolerance.
A sentence without a name goes to the project addressed last.
"""

import logging
import os
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

log = logging.getLogger(__name__)

# Words that can come before the name: "Dis Mantan, ...", "OK sbox, ...".
_FILLERS = {"dis", "dit", "hey", "he", "eh", "ok", "okay", "alors", "bon", "et", "salut", "allo", "so", "and"}
# Below this length, a fuzzy match is too likely to catch an ordinary word.
_FUZZY_MIN_LEN = 4
_FUZZY_RATIO = 0.75


@dataclass
class Project:
    name: str
    path: str
    session: str = ""
    aliases: list[str] = field(default_factory=list)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def normalize(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", _fold(text)))


def _tokens(text: str) -> tuple[list[str], set[int]]:
    """Words, and the positions of those followed by punctuation."""
    words, pause = [], set()
    for token in re.findall(r"[a-z0-9]+|[,;:!?.]", _fold(text)):
        if token[0].isalnum():
            words.append(token)
        elif words:
            pause.add(len(words) - 1)
    return words, pause


def parse(projects: dict, single: str = "", single_session: str = "") -> list[Project]:
    """Read [projects] from the config. A value is a folder, or a table with path,
    aliases and session. The older single `project` setting still works."""
    result = []
    for name, value in (projects or {}).items():
        if isinstance(value, str):
            value = {"path": value}
        if not isinstance(value, dict) or not value.get("path"):
            log.warning("project %r ignored: give a folder, or a table with path", name)
            continue
        path = os.path.expanduser(str(value["path"]))
        aliases = value.get("aliases", [])
        aliases = [str(a) for a in ([aliases] if isinstance(aliases, str) else aliases)]
        result.append(Project(name=str(name), path=path, session=str(value.get("session", "")),
                              aliases=aliases))
    if not result and single:
        path = os.path.expanduser(single)
        result.append(Project(name=os.path.basename(os.path.normpath(path)), path=path, session=single_session))
    return result


def _variants(alias: str) -> set[str]:
    """The alias normalized, with "&" also read as spoken ("S&box" is heard "S et box")."""
    return {normalize(alias.replace("&", f" {word} ")) for word in ("", "et", "and")} - {""}


def _score(words: list[str], pause: set[int], alias: str) -> float:
    target = alias.split()
    if not target or len(words) < len(target):
        return 0.0
    head = " ".join(words[:len(target)])
    if head == alias:
        return 1.0
    joined_alias = alias.replace(" ", "")
    # A name split differently by the transcription ("s box", "sbox") still counts.
    for size in range(1, len(target) + 2):
        if " ".join(words[:size]).replace(" ", "") == joined_alias:
            return 0.99
    if len(joined_alias) < _FUZZY_MIN_LEN:
        return 0.0
    best = 0.0
    # The transcription can add or merge a word: "S&box" heard "S et boxe".
    for size in range(max(1, len(target) - 1), len(target) + 2):
        heard = words[:size]
        # A name only close to the one heard must be followed by a pause, as when calling
        # someone ("Mentant, ..."): "Cassette audio" or "Montant total" are not names.
        if len(heard) < size or size - 1 not in pause:
            continue
        # "Le jeudi" is not "le jeu": word for word, the last one must be about as long.
        if size == len(target) and abs(len(heard[-1]) - len(target[-1])) > 1:
            continue
        ratio = SequenceMatcher(None, "".join(heard), joined_alias).ratio()
        if ratio >= _FUZZY_RATIO:
            best = max(best, ratio)
    return best


def route(text: str, projects: list[Project]) -> Project | None:
    """The project the sentence starts with, or None if it names none."""
    words, pause = _tokens(text)
    # On a tie the longer name wins: "mcdview site" is not "mcdview".
    best, best_key = None, (0.0, 0)
    for start in (0, 1):
        if start == 1 and (not words or words[0] not in _FILLERS):
            break
        shifted = {i - start for i in pause if i >= start}
        for project in projects:
            for alias in {v for a in [project.name, *project.aliases] for v in _variants(a)}:
                key = (_score(words[start:], shifted, alias), len(alias))
                if key[0] > 0 and key > best_key:
                    best, best_key = project, key
    return best
