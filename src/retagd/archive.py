from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path

DEFAULT = Path.home() / ".local/share/retagd/archive.db"
_SCHEMA = """
create table if not exists track (
  id integer primary key,
  path text not null unique,
  audio text not null,
  stat text,
  original_name text not null,
  original_raw text not null,
  original_cover text,
  base text not null,
  written text,
  trusted integer not null default 1,
  artists text
);
create index if not exists track_audio on track(audio);
create table if not exists cover (hash text primary key, data blob not null);
create table if not exists lookup (key text primary key, value text, at real not null);
"""


class Archive:
    """Tags as they were before retagd touched them, plus the user's decisions."""

    def __init__(self, path: Path = DEFAULT):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(_SCHEMA)

    def by_path(self, path: Path) -> sqlite3.Row | None:
        return self.db.execute("select * from track where path=?", (str(path),)).fetchone()

    def find(self, path: Path, audio: str) -> sqlite3.Row | None:
        row = self.by_path(path)
        if row and row["audio"] == audio:
            return row
        for moved in self.db.execute("select * from track where audio=?", (audio,)).fetchall():
            if not Path(moved["path"]).exists():
                if row:
                    self.db.execute("delete from track where id=?", (row["id"],))
                self.update(moved["id"], path=str(path))
                return self.by_path(path)
        return None

    def add(self, path: Path, audio: str, raw: dict, cover: bytes | None, base: dict) -> sqlite3.Row:
        self.db.execute(
            "insert or replace into track(path, audio, original_name, original_raw, original_cover, base) values(?,?,?,?,?,?)",
            (str(path), audio, path.name, json.dumps(raw, ensure_ascii=False), self.save_cover(cover),
             json.dumps(base, ensure_ascii=False)))
        return self.by_path(path)

    def update(self, track_id: int, **values) -> None:
        values = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in values.items()}
        self.db.execute(f"update track set {', '.join(f'{k}=?' for k in values)} where id=?", (*values.values(), track_id))

    def save_cover(self, data: bytes | None) -> str | None:
        if not data:
            return None
        digest = hashlib.sha256(data).hexdigest()
        if not self.db.execute("select 1 from cover where hash=?", (digest,)).fetchone():
            self.db.execute("insert into cover values(?,?)", (digest, data))
        return digest

    def cover(self, digest: str | None) -> bytes | None:
        row = self.db.execute("select data from cover where hash=?", (digest,)).fetchone()
        return row["data"] if row else None

    def cached(self, key: str, miss_days: int = 30):
        """(True, value) when the answer is known; an old "not found" is asked again."""
        row = self.db.execute("select * from lookup where key=?", (key,)).fetchone()
        if not row or (row["value"] == "null" and time.time() - row["at"] > miss_days * 86400):
            return False, None
        return True, json.loads(row["value"])

    def cache(self, key: str, value) -> None:
        self.db.execute("insert or replace into lookup values(?,?,?)", (key, json.dumps(value, ensure_ascii=False), time.time()))
