from __future__ import annotations

import json
import os
import re
import shutil
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from mutagen.flac import FLAC

from retagd import encode, fetch, tags as tagging
from retagd.archive import Archive
from retagd.artists import Choice, choose, same, split

EXTENSIONS = {".flac", ".mp3", ".ogg", ".opus", ".m4a", ".wav", ".ape", ".wv"}
_COVER_NAMES = ("cover", "album", "folder", "front")
_COVERS = [f"{name}.{ext}" for name in _COVER_NAMES for ext in ("png", "jpg", "jpeg")]
_TRACK = re.compile(r"^(\d+)\s*[-\u2013\u2014.]\s*(.+)$")
_DISC = re.compile(r"^(?:cd|disc|disk)\s*(\d+)$", re.IGNORECASE)
_DISC_SUFFIX = re.compile(r"\s*[-\u2013\u2014]\s*(?:cd|disc|disk)\s*\d+\s*$", re.IGNORECASE)
_IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".bmp"}
_MAX_COVER = 15 * 1024 * 1024


@dataclass
class Options:
    encoded_by: str
    comment: str = ""
    library: Path | None = None
    rename: bool = True
    online: bool = True
    reencode: bool = False
    lossy: str = "opus"
    delete_originals: bool = True
    cover: bytes | None = None
    keep_others: bool = False
    extract_cover: bool = True


@dataclass
class Track:
    path: Path
    id: int
    base: tagging.Tags
    current: tagging.Tags
    seconds: float
    trusted: bool
    decided: list[str] | None
    state: tuple[str, dict]
    cover: str | None
    known: str
    album_dir: Path
    disc: str | None
    conversion: tuple[str, list[str]] | None = None
    target: tagging.Tags = field(default_factory=dict)
    name: str = ""
    new_cover: str | None = None
    shared_cover: str | None = None
    cover_url: str = ""
    choice: Choice | None = None
    changed: bool = False
    pending: bool = False
    removed: list[str] = field(default_factory=list)


def collect(paths: list[Path]) -> list[Path]:
    found = {}
    for root in paths:
        for f in sorted(root.rglob("*")) if root.is_dir() else [root]:
            if f.suffix.lower() in EXTENSIONS and not f.name.startswith(".") and f.is_file():
                found[f.absolute()] = None
    return list(found)


def _audio_id(path: Path, audio) -> str:
    if isinstance(audio, FLAC) and audio.info.md5_signature:
        return f"flac:{audio.info.md5_signature:032x}"
    return encode.audio_md5(path)


def _stat(path: Path) -> str:
    s = path.stat()
    return f"{s.st_size}:{s.st_mtime_ns}"


def album_dir(path: Path) -> Path:
    return path.parent.parent if _DISC.match(path.parent.name) else path.parent


def folder_artist(path: Path, library: Path | None) -> str:
    if library and path.is_relative_to(library):
        parts = path.relative_to(library).parts
        if len(parts) >= 3:
            return parts[0]
    return ""


def scan(path: Path, archive: Archive, lock: threading.Lock, options: Options) -> Track:
    audio = tagging.load(path)
    current = tagging.read(audio)
    cover = tagging.read_cover(audio)
    with lock:
        row, stat = archive.by_path(path), _stat(path)
    if not (row and row["stat"] == stat):
        audio_id = _audio_id(path, audio)
        with lock:
            row = archive.find(path, audio_id)
            if not row:
                row = archive.add(path, audio_id, tagging.dump(audio), cover, current)
                archive.update(row["id"], written=current)
            archive.update(row["id"], stat=stat)
            row = archive.by_path(path)
    base, seen = json.loads(row["base"]), json.loads(row["written"])
    decided = json.loads(row["artists"]) if row["artists"] else None
    edited = {name for name in tagging.ALLOWED if current.get(name) != seen.get(name)}
    if edited:
        for name in edited:
            base.pop(name, None)
            if name in current:
                base[name] = current[name]
        changes: dict = {"base": base, "written": current}
        if "ARTIST" in edited and "ARTIST" in current:
            decided = changes["artists"] = current["ARTIST"]
        with lock:
            archive.update(row["id"], **changes)
    with lock:
        digest = archive.save_cover(cover)
    disc = _DISC.match(path.parent.name)
    return Track(path=path, id=row["id"], base=base, current=current, seconds=audio.info.length, trusted=bool(row["trusted"]),
                 decided=decided, state=tagging.state(audio), cover=digest, known=folder_artist(path, options.library),
                 album_dir=album_dir(path), disc=disc.group(1) if disc else None,
                 conversion=encode.conversion(path, options.lossy) if options.reencode else None)


def _ask(archive: Archive, key: str, question):
    known, value = archive.cached(key)
    if not known:
        value = question()
        archive.cache(key, value)
    return value


def lookup(artist: str, album: str, count: int, archive: Archive, notes: set[str]) -> tuple[dict[str, dict | None], bool]:
    """What each service knows about the album, best source first."""
    services = {"MusicBrainz": fetch.musicbrainz_album, "Deezer": fetch.deezer_album}
    if fetch.spotify.enabled:
        services = {"MusicBrainz": fetch.musicbrainz_album, "Spotify": fetch.spotify_album, "Deezer": fetch.deezer_album}
    found, failed = {}, False
    for name, ask in services.items():
        try:
            found[name] = _ask(archive, f"{name.lower()}:{artist}\n{album}\n{count}", lambda: ask(artist, album, count))
        except fetch.Unavailable as e:
            notes.add(f"{name} did not answer ({e}), run again later to complete")
            failed = True
    return found, failed


def _deezer_artists(hit: dict | None, archive: Archive) -> list[str]:
    if not hit:
        return []
    return _ask(archive, f"deezer-track:{hit['id']}", lambda: fetch.deezer_artists(hit["id"])) or []


def _folder_cover(track: Track) -> bytes | None:
    for folder in dict.fromkeys((track.path.parent, track.album_dir)):
        files = {f.name.lower(): f for f in folder.iterdir() if f.suffix.lower() in (".png", ".jpg", ".jpeg")}
        for name in _COVERS:
            if name in files and files[name].stat().st_size <= _MAX_COVER:
                data = files[name].read_bytes()
                if data.startswith((b"\x89PNG", b"\xff\xd8")):
                    return data
    return None


def file_name(tags: tagging.Tags, suffix: str, fallback: str) -> str:
    title, number = tags.get("TITLE", [""])[0], tags.get("TRACKNUMBER", [""])[0]
    if not title or not number.isdecimal():
        return Path(fallback).stem + suffix
    stem = f"{int(number):02d} - {title}".replace("/", "-").replace("\0", "")
    return stem.encode()[:255 - len(suffix)].decode("utf-8", "ignore") + suffix


def _untagged(track: Track) -> None:
    base = track.base
    if "TITLE" not in base:
        m = _TRACK.match(track.path.stem)
        base["TITLE"] = [m.group(2).strip() if m else track.path.stem]
        if m:
            base.setdefault("TRACKNUMBER", [str(int(m.group(1)))])
    if track.known:
        base.setdefault("ALBUM", [track.album_dir.name])


def _best_known(tracks: list[Track], fallback: str) -> list[str]:
    """Album artist for the tracks that don't have one: the one of the other tracks, or else the folder."""
    found = Counter(tuple(t.base["ALBUMARTIST"]) for t in tracks if "ALBUMARTIST" in t.base)
    return list(found.most_common(1)[0][0]) if found else [fallback] if fallback else []


def group(tracks: list[Track]) -> list[list[Track]]:
    """Tracks by album. Outside the library the album artist has to come from the tags."""
    folders, albums = defaultdict(list), defaultdict(list)
    for track in tracks:
        folders[track.album_dir].append(track)
    for inside in folders.values():
        shared = _common_cover([t.cover for t in inside])
        names = {t.base["ALBUM"][0] for t in inside if "ALBUM" in t.base}
        for track in inside:
            track.shared_cover = shared
            if len(names) == 1:  # a file without tags belongs with the ones around it
                track.base.setdefault("ALBUM", list(names))
    for track in tracks:
        albums[track.album_dir, track.known, track.base.get("ALBUM", [""])[0]].append(track)
    for album in albums.values():
        if not album[0].known:
            names = Counter(t.base["ALBUMARTIST"][0] for t in album if "ALBUMARTIST" in t.base)
            if not names:
                names = Counter(split(t.base["ARTIST"], "")[0] for t in album if "ARTIST" in t.base)
            if names:
                name, times = names.most_common(1)[0]
                for track in album:
                    track.known = name if times * 2 > names.total() else "Various Artists"
    return list(albums.values())


def _same_credit(tracks: list[dict]) -> bool:
    credits = {tuple(t.get("artists") or ()) for t in tracks}
    return len(tracks) >= 3 and len(credits) == 1 and len(next(iter(credits))) > 1


def plan_album(tracks: list[Track], archive: Archive, options: Options, notes: set[str]) -> None:
    for track in tracks:
        _untagged(track)
    known, album = tracks[0].known, tracks[0].base.get("ALBUM", [""])[0]
    album = _DISC_SUFFIX.sub("", album) if tracks[0].disc else album
    found: dict[str, dict | None] = {}
    failed = False
    album_artist = _best_known(tracks, known)
    # a folder can't always have the real name, "En?Gma" may be in "En_Gma"
    artist = album_artist[0] if album_artist and same(album_artist[0], known) else known
    various = fetch.norm(known) == "variousartists"
    if options.online and known and album:
        found, failed = lookup(known, album, len(collect([tracks[0].album_dir])), archive, notes)
    repeated = frozenset(name for name, data in found.items() if data and _same_credit(data["tracks"]))
    covers: dict[Path, bytes | None] = {}
    web_cover = None

    for track in tracks:
        base, title = track.base, track.base["TITLE"][0]
        number = base.get("TRACKNUMBER", [""])[0]
        hits = {name: fetch.match_track(data, title, track.seconds, number) for name, data in found.items() if data}
        track.pending = failed
        if track.decided:
            track.choice = Choice(track.decided)
        else:
            try:
                more = _deezer_artists(hits.get("Deezer"), archive)
            except fetch.Unavailable as e:
                notes.add(f"deezer did not answer ({e}), run again later to complete")
                more, track.pending = [], True
            main = "" if various else artist if "ARTIST" in base or not album_artist else album_artist[0]
            track.choice = choose(base.get("ARTIST", []), main, title, track.trusted,
                                  {name: hit["artists"] for name, hit in hits.items() if hit and name != "Deezer"}, more, repeated)

        target = dict(base)
        target["ARTIST"] = [a for a in track.choice.artists if a]
        target.setdefault("ALBUMARTIST", album_artist)
        if album:
            target["ALBUM"] = [album]
        if track.disc:
            target.setdefault("DISCNUMBER", [track.disc])
        for service, hit in hits.items():
            if hit:
                source = found[service]
                for name, value in (("DATE", source["date"][:4]), ("LABEL", source["label"]), ("GENRE", source["genre"])):
                    if value:
                        target.setdefault(name, [value])
        for hit in filter(None, hits.values()):
            if hit["track"] and not track.disc:
                target.setdefault("TRACKNUMBER", [str(hit["track"])])
            if target.get("TRACKNUMBER") == [str(hit["track"])] and hit.get("tracktotal"):
                target.setdefault("TRACKTOTAL", [str(hit["tracktotal"])])
        target["ENCODED-BY"], target["COMMENT"] = [options.encoded_by], [options.comment]
        track.target = tagging.tidy(target)

        track.removed = [] if options.keep_others else tagging.unmanaged(track.state, track.target)

        suffix = track.conversion[0] if track.conversion else track.path.suffix
        track.name = file_name(track.target, suffix, track.path.name) if options.rename else track.path.stem + suffix

        folder = track.path.parent
        if folder not in covers:
            covers[folder] = _folder_cover(track)
        track.new_cover = track.cover or archive.save_cover(covers[folder]) or track.shared_cover
        if not track.new_cover:
            if web_cover is None:
                web_cover = next((data["cover"] for data in found.values() if data and data["cover"]), "")
                if not web_cover and options.online and known and album:
                    try:
                        web_cover = _ask(archive, f"itunes:{known}\n{album}", lambda: fetch.itunes_cover(known, album) or None) or ""
                    except fetch.Unavailable:
                        notes.add("itunes did not answer, some covers are still missing")
                if web_cover and archive.cached(f"nocover:{web_cover}")[0]:
                    web_cover = ""
            track.cover_url = web_cover
            if not web_cover and options.cover:
                track.new_cover = archive.save_cover(options.cover)

        track.changed = bool(not tagging.matches(track.state, track.target, options.keep_others) or track.name != track.path.name
                             or track.new_cover != track.cover or track.cover_url or track.conversion)


def apply(track: Track, archive: Archive, lock: threading.Lock, options: Options) -> None:
    source, goal = track.path, track.path.with_name(track.name)
    if goal != source and goal.exists():
        raise ValueError(f"{goal.name} already exists")
    with lock:
        cover = archive.cover(track.new_cover)
    if not cover and track.cover_url:
        try:
            cover = fetch.download(track.cover_url)
            if not cover:
                with lock:
                    archive.cache(f"nocover:{track.cover_url}", None)
        except fetch.Unavailable:
            pass
    others = tagging.others(tagging.load(source)) if track.conversion and options.keep_others else {}

    def change(audio):
        tagging.write(audio, track.target, options.keep_others)
        tagging.add_others(audio, others)
        if tagging.read_cover(audio) != cover:
            tagging.write_cover(audio, cover)

    def check(audio) -> bool:
        return (tagging.matches(tagging.state(audio), track.target, options.keep_others) and tagging.read_cover(audio) == cover
                and others.items() <= tagging.others(audio).items())

    edit(source, goal, track.id, archive, lock, change, check,
         track.conversion[1] if track.conversion else None, keep=not options.delete_originals)


def _common_cover(covers: list[str | None]) -> str | None:
    """The only cover of an album, if at least half of the tracks have it."""
    found = [c for c in covers if c]
    return found[0] if len(set(found)) == 1 and len(found) * 2 >= len(covers) else None


def folders_without_cover(tracks: list[Track]) -> dict[Path, list[Track]]:
    """Album folders with no image, whose tracks all have the same cover. Folders of loose singles are left alone."""
    folders = defaultdict(list)
    for track in tracks:
        folders[track.album_dir].append(track)
    out = {}
    for folder, inside in folders.items():
        if any(f.stem.lower() in _COVER_NAMES and f.suffix.lower() in _IMAGES for f in folder.iterdir()):
            continue
        if _common_cover([t.new_cover or t.cover_url for t in inside]) and len(inside) == sum(album_dir(f) == folder for f in collect([folder])):
            out[folder] = inside
    return out


def extract_cover(folder: Path, tracks: list[Track]) -> bool:
    for track in tracks:
        path = next((p for p in (track.path.with_name(track.name), track.path) if p.exists()), None)
        cover = tagging.read_cover(tagging.load(path)) if path else None
        if cover:
            temp, info = folder / f".retagd-{os.getpid()}.png", path.stat()
            try:
                temp.write_bytes(encode.png(cover))
                os.chmod(temp, info.st_mode & 0o666)
                if temp.stat().st_gid != info.st_gid:
                    os.chown(temp, -1, info.st_gid)
                os.link(temp, folder / "cover.png")  # fails instead of replacing an existing file
            finally:
                temp.unlink(missing_ok=True)
            return True
    return False


def edit(source: Path, goal: Path, track_id: int, archive: Archive, lock: threading.Lock, change, check,
         encoder: list[str] | None = None, keep: bool = False) -> None:
    """Work on a copy and swap it in only after reading it back. The original is never half written."""
    temp = source.with_name(f".retagd-{os.getpid()}-{track_id}{goal.suffix}")
    info = source.stat()
    try:
        if encoder:
            encode.convert(source, temp, encoder)
        else:
            shutil.copy2(source, temp)
        audio = tagging.load(temp)
        change(audio)
        audio.save()

        written = tagging.load(temp)
        if not check(written):
            raise ValueError("tags did not read back as written, file left alone")
        if encoder:
            if abs(written.info.length - tagging.load(source).info.length) > 1:
                raise ValueError("converted file has a different length, file left alone")
        elif encode.audio_md5(temp) != encode.audio_md5(source):
            raise ValueError("audio changed while tagging, file left alone")
        os.chmod(temp, info.st_mode & 0o777)
        if temp.stat().st_gid != info.st_gid:
            os.chown(temp, -1, info.st_gid)
        with open(temp, "rb") as f:
            os.fsync(f.fileno())

        values = {"path": str(goal), "written": tagging.read(written)}
        if encoder:
            values["audio"] = _audio_id(temp, written)
        os.replace(temp, goal)
        values["stat"] = _stat(goal)
        if goal != source and not (encoder and keep):
            source.unlink()
        with lock:
            archive.db.execute("delete from track where path=? and id<>?", (str(goal), track_id))
            archive.update(track_id, **values)
    finally:
        temp.unlink(missing_ok=True)


def undo(path: Path, archive: Archive, lock: threading.Lock) -> bool:
    with lock:
        row = archive.by_path(path)
        cover = archive.cover(row["original_cover"]) if row else None
    if not row:
        return False
    raw = json.loads(row["original_raw"])

    def change(audio):
        if not tagging.restore(audio, raw):
            tagging.write(audio, json.loads(row["base"]))
        if tagging.read_cover(audio) != cover:
            tagging.write_cover(audio, cover)

    goal = path.with_name(Path(row["original_name"]).stem + path.suffix)
    if goal != path and goal.exists():
        raise ValueError(f"{goal.name} already exists")
    edit(path, goal, row["id"], archive, lock, change, lambda audio: tagging.read_cover(audio) == cover)
    return True
