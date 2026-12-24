from __future__ import annotations

from configparser import ConfigParser
from pathlib import Path


def _strip_quotes(val: str) -> str:
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val


def load_config() -> dict:
    rc = Path.home() / ".retagdrc"
    if rc.exists():
        cp = ConfigParser(interpolation=None)
        cp.read(rc)
        return {k: _strip_quotes(v) for k, v in cp.defaults().items()}
    return {}
