from __future__ import annotations

from configparser import ConfigParser
from pathlib import Path


def load_config() -> dict:
    rc = Path.home() / ".retagdrc"
    if rc.exists():
        cp = ConfigParser()
        cp.read(rc)
        return dict(cp.defaults())
    return {}
