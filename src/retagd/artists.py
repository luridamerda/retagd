from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from retagd.fetch import norm, similar

_FEAT = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+|\s*;\s*|\s+•\s+", re.IGNORECASE)
_SOFT = re.compile(r"\s+(?:&|with|w/)\s+|\s*,\s+", re.IGNORECASE)
_BAND = re.compile(r"(?:&|,)\s+(?:the|his|her|i|gli|le|la|il)\s", re.IGNORECASE)
_JOINERS = {"feat", "ft", "featuring", "with", "w", "and", "e", "con", "x", "vs"}


def same(a: str, b: str) -> bool:
    return norm(a) == norm(b) or similar(a, b) >= 0.88


def split(values: list[str], known: str) -> list[str]:
    """Split only what is clearly a list. "Neffa & i Messaggeri" and "Tyler, The Creator" stay whole."""
    out = []
    for value in values:
        for part in _FEAT.split(value):
            pieces = [p.strip() for p in _SOFT.split(part) if p.strip()]
            listed = len(pieces) > 1 and not _BAND.search(part) and not same(part, known) and any(same(p, known) for p in pieces)
            out += pieces if listed else [part.strip()]
    return list(dict.fromkeys(p for p in out if p))


def covers(names: list[str], values: list[str], known: str) -> bool:
    """True when every artist in `values` is also in `names`."""
    if all(any(same(v, n) for n in names) for v in split(values, known)):
        return True
    text = unicodedata.normalize("NFKC", " ; ".join(values)).casefold()
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(unicodedata.normalize("NFKC", name).casefold(), " ")
    return set(re.findall(r"\w+", text)) <= _JOINERS


@dataclass
class Choice:
    artists: list[str]
    proposal: list[str] | None = None
    reason: str = ""


def choose(base: list[str], known: str, title: str, trusted: bool, credited: dict[str, list[str]], deezer: list[str],
           repeated: frozenset[str] = frozenset()) -> Choice:
    """Online artists may add to the original ones. Anything that would drop or replace one is left to the user.
    `repeated` are the services that credit the same artists on every track, which says little about a single one."""
    mine = split(base, known)

    def spelled(names):
        return list(dict.fromkeys(next((m for m in [*mine, known] if m and same(m, n)), n) for n in names))

    if not base:
        found = next((names for source, names in credited.items() if names and source not in repeated), deezer)
        return Choice(spelled(found) or [n for n in [known] if n])
    unsure = None
    for source, names in credited.items():
        if names and covers(names, base, known):
            full = spelled(names)
            if source not in repeated or all(n in mine for n in full):
                return Choice(full)
            unsure = unsure or Choice(mine, full, f"{source} lists the same artists on every track of the album")
    if deezer and covers(deezer, base, known):
        full = spelled(deezer)
        safe = [n for n in full if n in mine or same(n, known) or norm(n) in norm(title) or covers([n], base, known)]
        if len(safe) == len(full):
            return Choice(full)
        return Choice(safe, full, "only Deezer lists the extra names, they may be producers")

    if unsure:
        return unsure
    missing = bool(known) and not any(same(known, m) for m in mine)
    for source, names in {**credited, "Deezer": deezer}.items():
        if names and any(not any(same(n, m) for m in mine) for n in names):
            guess = spelled(names) if trusted else list(dict.fromkeys([*spelled(names), *mine]))
            return Choice(mine, guess, f"{source} says: {', '.join(names)}")
    if missing and not trusted:
        return Choice(mine, [known, *mine], "the main artist was probably lost")
    return Choice(mine)
