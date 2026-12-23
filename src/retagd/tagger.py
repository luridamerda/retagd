from __future__ import annotations

import re
from pathlib import Path

import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.oggopus import OggOpus
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4

from retagd.fetch import lookup, fetch_cover


ALLOWED_TAGS = frozenset({
    "ARTIST", "ALBUMARTIST", "ALBUM", "TITLE", "TRACKNUMBER", "TRACKTOTAL",
    "DISCNUMBER", "DISCTOTAL",
    "DATE", "GENRE", "LABEL", "ENCODED-BY", "COMMENT",
})
_CANONICAL = {k.upper(): k for k in ALLOWED_TAGS}

_EASY_MAP = {
    "ARTIST": "artist", "ALBUMARTIST": "albumartist", "ALBUM": "album",
    "TITLE": "title", "TRACKNUMBER": "tracknumber", "DATE": "date", "GENRE": "genre",
}

_MP4_MAP = {
    "ARTIST": "\xa9ART", "ALBUMARTIST": "aART", "ALBUM": "\xa9alb",
    "TITLE": "\xa9nam", "DATE": "\xa9day", "GENRE": "\xa9gen",
    "COMMENT": "\xa9cmt", "ENCODED-BY": "\xa9too",
}

COVER_NAMES = (
    "cover.png", "cover.jpg", "cover.jpeg",
    "album.png", "album.jpg", "album.jpeg",
    "folder.png", "folder.jpg", "folder.jpeg",
    "front.png", "front.jpg", "front.jpeg",
)

_TRACK_RE = re.compile(r"^(\d+)\s*[-\u2013\u2014.]\s*(.+)$")
_DISC_RE = re.compile(r"^(?:cd|disc|disk)\s*(\d+)$", re.IGNORECASE)
_ALBUM_DISC_SUFFIX = re.compile(r"\s*[\-\u2013\u2014]\s*(?:cd|disc|disk)\s*\d+\s*$", re.IGNORECASE)
_ARTIST_SEP = re.compile(
    r"\s+(?:feat\.?|ft\.?|featuring)\s+|\s+(?:with|w/)\s+|\s*;\s+|\s+&\s+|\s*,\s+",
    re.IGNORECASE,
)


def _split_artists(artist: str) -> list[str]:
    parts = [p.strip() for p in _ARTIST_SEP.split(artist) if p.strip()]
    return parts or [artist]


def _primary_artist(artist: str) -> str:
    return _split_artists(artist)[0]


def _split_number(val: str) -> tuple[str, str | None]:
    if "/" in val:
        num, total = val.split("/", 1)
        return num.strip(), total.strip()
    return val.strip(), None


def _normalize_numbers(tags: dict[str, str]) -> None:
    for num_key, total_key in (("TRACKNUMBER", "TRACKTOTAL"), ("DISCNUMBER", "DISCTOTAL")):
        if num_key in tags:
            num, total = _split_number(tags[num_key])
            tags[num_key] = num
            if total and total_key not in tags:
                tags[total_key] = total


def _detect_disc(filepath: Path) -> tuple[str | None, Path]:
    m = _DISC_RE.match(filepath.parent.name)
    if m:
        return m.group(1), filepath.parent.parent
    return None, filepath.parent


def _find_cover(directory: Path, album_dir: Path | None = None) -> bytes | None:
    for d in (directory, album_dir) if album_dir and album_dir != directory else (directory,):
        for name in COVER_NAMES:
            p = d / name
            if p.exists():
                return p.read_bytes()
    return None


def _parse_filename(filepath: Path, album_dir: Path) -> tuple[str, str, str]:
    stem = filepath.stem
    m = _TRACK_RE.match(stem)
    title = m.group(2).strip() if m else stem
    album = album_dir.name
    artist = album_dir.parent.name
    return artist, title, album


def extract_cover(filepath: Path) -> bytes | None:
    audio = mutagen.File(filepath)
    if audio is None:
        return None
    if isinstance(audio, FLAC):
        pics = audio.pictures
        if pics:
            return pics[0].data
    elif isinstance(audio, OggOpus):
        import base64
        raw = audio.get("metadata_block_picture")
        if raw:
            pic = Picture(base64.b64decode(raw[0]))
            return pic.data
    elif isinstance(audio, MP3):
        from mutagen.id3 import APIC
        for tag in audio.tags.values() if audio.tags else ():
            if isinstance(tag, APIC):
                return tag.data
    elif isinstance(audio, MP4):
        covr = audio.tags.get("covr") if audio.tags else None
        if covr:
            return bytes(covr[0])
    return None


def _guess_mime(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:2] == b"\xff\xd8":
        return "image/jpeg"
    return "image/png"


def _read_vorbis_tags(audio) -> dict[str, str]:
    existing = {}
    if not audio.tags:
        return existing
    artists = []
    for k, v in audio.tags:
        canon = _CANONICAL.get(k.upper())
        if not canon:
            continue
        val = v[0] if isinstance(v, list) else v
        if canon == "ARTIST":
            artists.append(val)
        else:
            existing[canon] = val
    if artists:
        existing["ARTIST"] = " & ".join(artists)
    return existing


def _read_existing_tags(audio) -> dict[str, str]:
    existing = {}
    if isinstance(audio, (FLAC, OggOpus)):
        return _read_vorbis_tags(audio)
    elif isinstance(audio, MP3):
        easy = mutagen.File(audio.filename, easy=True)
        if easy and easy.tags:
            for ek, canon in _EASY_MAP.items():
                val = easy.tags.get(canon)
                if val:
                    existing[ek] = val[0]
    elif isinstance(audio, MP4):
        if audio.tags:
            for tag_key, mp4_key in _MP4_MAP.items():
                val = audio.tags.get(mp4_key)
                if val:
                    existing[tag_key] = val[0]
            trkn = audio.tags.get("trkn")
            if trkn:
                existing["TRACKNUMBER"] = str(trkn[0][0])
                if trkn[0][1]:
                    existing["TRACKTOTAL"] = str(trkn[0][1])
            disk = audio.tags.get("disk")
            if disk:
                existing["DISCNUMBER"] = str(disk[0][0])
                if disk[0][1]:
                    existing["DISCTOTAL"] = str(disk[0][1])
    return existing


def _write_tags(audio, tags: dict[str, str]) -> None:
    if isinstance(audio, (FLAC, OggOpus)):
        audio.delete()
        for key, value in tags.items():
            if key == "ARTIST":
                audio[key] = _split_artists(value)
            else:
                audio[key] = value
    elif isinstance(audio, MP3):
        easy = mutagen.File(audio.filename, easy=True)
        if easy is not None:
            easy.delete()
            for tag_key, easy_key in _EASY_MAP.items():
                if tag_key in tags:
                    val = tags[tag_key]
                    if tag_key == "ARTIST":
                        val = "; ".join(_split_artists(val))
                    easy[easy_key] = val
            easy.save()
    elif isinstance(audio, MP4):
        audio.delete()
        for tag_key, mp4_key in _MP4_MAP.items():
            if tag_key in tags:
                val = tags[tag_key]
                if tag_key == "ARTIST":
                    val = "; ".join(_split_artists(val))
                audio.tags[mp4_key] = [val]
        if "TRACKNUMBER" in tags:
            trkn = (int(tags["TRACKNUMBER"]), int(tags.get("TRACKTOTAL", 0)))
            audio.tags["trkn"] = [trkn]
        if "DISCNUMBER" in tags:
            disk = (int(tags["DISCNUMBER"]), int(tags.get("DISCTOTAL", 0)))
            audio.tags["disk"] = [disk]


def _embed_cover(audio, cover: bytes) -> None:
    mime = _guess_mime(cover)
    if isinstance(audio, FLAC):
        audio.clear_pictures()
        pic = Picture()
        pic.type = 3
        pic.mime = mime
        pic.data = cover
        audio.add_picture(pic)
    elif isinstance(audio, OggOpus):
        import base64
        pic = Picture()
        pic.type = 3
        pic.mime = mime
        pic.data = cover
        audio["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]


def read_artist(filepath: Path) -> str | None:
    audio = mutagen.File(filepath)
    if audio is None:
        return None
    tags = _read_existing_tags(audio)
    return tags.get("ARTIST")


def _safe_filename(name: str) -> str:
    return name.replace("/", "-")


def _expected_name(tags: dict[str, str], suffix: str) -> str | None:
    if "TITLE" in tags and "TRACKNUMBER" in tags:
        return f"{int(tags['TRACKNUMBER']):02d} - {_safe_filename(tags['TITLE'])}{suffix}"
    return None


def _tags_match(existing: dict[str, str], encoded_by: str, comment: str, album_artist: str | None = None) -> bool:
    if existing.get("ENCODED-BY") != encoded_by:
        return False
    if comment and existing.get("COMMENT") != comment:
        return False
    if not comment and "COMMENT" in existing:
        return False
    if "ARTIST" in existing and "ALBUMARTIST" not in existing:
        return False
    if album_artist and existing.get("ALBUMARTIST") != album_artist:
        return False
    tag_keys = {k for k in existing if k in ALLOWED_TAGS}
    expected = {k for k in existing} | {"ENCODED-BY"}
    if comment:
        expected.add("COMMENT")
    return tag_keys == expected


def tag_file(
    filepath: Path,
    encoded_by: str,
    comment: str = "",
    *,
    rename: bool = True,
    fetch: bool = True,
    source_cover: bytes | None = None,
    fallback_cover: bytes | None = None,
    album_artist: str | None = None,
) -> Path | None:
    audio = mutagen.File(filepath)
    if audio is None:
        raise ValueError(f"can't read {filepath.suffix} files")

    disc_num, album_dir = _detect_disc(filepath)
    existing = _read_existing_tags(audio)
    _normalize_numbers(existing)

    if existing:
        tags = dict(existing)
    elif fetch:
        artist, title, album = _parse_filename(filepath, album_dir)
        tags = lookup(artist, title, album)
    else:
        tags = {}

    _normalize_numbers(tags)

    if disc_num:
        tags.setdefault("DISCNUMBER", disc_num)
        if "ALBUM" in tags:
            tags["ALBUM"] = _ALBUM_DISC_SUFFIX.sub("", tags["ALBUM"])

    if album_artist and "ARTIST" in tags:
        existing_aa = existing.get("ALBUMARTIST", "")
        if not existing_aa or existing_aa == existing.get("ARTIST", ""):
            tags["ALBUMARTIST"] = album_artist
        else:
            tags["ALBUMARTIST"] = existing_aa

    tags["ENCODED-BY"] = encoded_by
    if comment:
        tags["COMMENT"] = comment
    else:
        tags.pop("COMMENT", None)

    name_ok = not rename or _expected_name(tags, filepath.suffix) == filepath.name
    tags_ok = existing and _tags_match(existing, encoded_by, comment, album_artist)
    if name_ok and tags_ok:
        return None

    _write_tags(audio, tags)

    cover = (_find_cover(filepath.parent, album_dir if disc_num else None)
             or source_cover
             or (fetch and fetch_cover(tags.get("ARTIST", ""), tags.get("ALBUM", "")))
             or fallback_cover)
    if cover:
        _embed_cover(audio, cover)

    audio.save()

    if rename and "TITLE" in tags and "TRACKNUMBER" in tags:
        track_num = int(tags["TRACKNUMBER"])
        new_name = f"{track_num:02d} - {_safe_filename(tags['TITLE'])}{filepath.suffix}"
        new_path = filepath.parent / new_name
        if new_path != filepath:
            filepath.rename(new_path)
        return new_path

    return filepath
