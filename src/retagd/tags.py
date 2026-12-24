from __future__ import annotations

import base64
import io
import re
from pathlib import Path

import mutagen
from mutagen._vorbis import VComment
from mutagen.apev2 import APEv2
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, COMM, ID3, TALB, TCON, TDRC, TENC, TIT2, TPE1, TPE2, TPOS, TPUB, TRCK, TXXX
from mutagen.mp4 import MP4, AtomDataType, MP4Cover, MP4FreeForm, MP4Tags

Tags = dict[str, list[str]]

ALLOWED = ("ARTIST", "ALBUMARTIST", "ALBUM", "TITLE", "TRACKNUMBER", "TRACKTOTAL", "DISCNUMBER",
           "DISCTOTAL", "DATE", "GENRE", "LABEL", "ENCODED-BY", "COMMENT")
_SINGLE = {"TRACKNUMBER", "TRACKTOTAL", "DISCNUMBER", "DISCTOTAL"}
_ALIASES = {"TOTALTRACKS": "TRACKTOTAL", "TOTALDISCS": "DISCTOTAL", "YEAR": "DATE", "ALBUM ARTIST": "ALBUMARTIST",
            "TRACK": "TRACKNUMBER", "DISC": "DISCNUMBER", "ORGANIZATION": "LABEL", "PUBLISHER": "LABEL"}
_ID3 = {"ARTIST": TPE1, "ALBUMARTIST": TPE2, "ALBUM": TALB, "TITLE": TIT2, "DATE": TDRC, "GENRE": TCON,
        "LABEL": TPUB, "ENCODED-BY": TENC}
_MP4 = {"ARTIST": "\xa9ART", "ALBUMARTIST": "aART", "ALBUM": "\xa9alb", "TITLE": "\xa9nam", "DATE": "\xa9day",
        "GENRE": "\xa9gen", "COMMENT": "\xa9cmt", "ENCODED-BY": "\xa9too"}
_FREE = "----:com.apple.iTunes:"
_MP4_LABEL, _MP4_ARTISTS = _FREE + "LABEL", _FREE + "ARTISTS"
_ID3_OWN = {frame.__name__ for frame in _ID3.values()} | {"TRCK", "TPOS"}
_MP4_OWN = {*_MP4.values(), _MP4_LABEL, _MP4_ARTISTS, "trkn", "disk"}
# names of the other tags when a file is converted to a format that stores them differently
_ID3_OTHER = {"TCOM": "COMPOSER", "TEXT": "LYRICIST", "TPE3": "CONDUCTOR", "TPE4": "REMIXER", "TCOP": "COPYRIGHT", "TBPM": "BPM",
              "TSRC": "ISRC", "TMED": "MEDIA", "TLAN": "LANGUAGE", "TIT1": "GROUPING", "TIT3": "SUBTITLE", "TSST": "DISCSUBTITLE",
              "TDOR": "ORIGINALDATE", "TCMP": "COMPILATION", "TSOP": "ARTISTSORT", "TSO2": "ALBUMARTISTSORT", "TSOA": "ALBUMSORT",
              "TSOT": "TITLESORT", "USLT": "LYRICS"}
_MP4_OTHER = {"\xa9wrt": "COMPOSER", "cprt": "COPYRIGHT", "tmpo": "BPM", "\xa9lyr": "LYRICS", "\xa9grp": "GROUPING",
              "cpil": "COMPILATION", "soar": "ARTISTSORT", "soaa": "ALBUMARTISTSORT", "soal": "ALBUMSORT", "sonm": "TITLESORT"}
_PICARD = {"MUSICBRAINZ ALBUM TYPE": "RELEASETYPE", "MUSICBRAINZ ALBUM STATUS": "RELEASESTATUS",
           "MUSICBRAINZ ALBUM RELEASE COUNTRY": "RELEASECOUNTRY"}
_PICTURE = "METADATA_BLOCK_PICTURE"


def load(path: Path):
    audio = mutagen.File(path)
    if audio is None:
        raise ValueError(f"can't read {path.suffix} files")
    return audio


def writable(audio) -> bool:
    return isinstance(audio, MP4) or isinstance(audio.tags, (VComment, ID3)) or hasattr(audio, "add_tags")


def _number(value) -> str:
    value = str(value).strip()
    return str(int(value)) if value.isdecimal() else value


def read(audio) -> Tags:
    raw: Tags = {}
    tags = audio.tags
    if isinstance(tags, VComment):
        for key, value in tags:
            raw.setdefault(key.upper(), []).append(value)
    elif isinstance(tags, ID3):
        for name, frame in _ID3.items():
            if found := tags.getall(frame.__name__):
                values = found[0].genres if name == "GENRE" else found[0].text
                raw[name] = [str(v) for v in values]
        for name, key in (("TRACKNUMBER", "TRCK"), ("DISCNUMBER", "TPOS")):
            if key in tags:
                raw[name] = [str(tags[key].text[0])]
        raw["ARTISTS"] = [str(v) for f in tags.getall("TXXX") if f.desc.upper() == "ARTISTS" for v in f.text]
        if comments := [c for c in tags.getall("COMM") if not c.desc]:
            raw["COMMENT"] = [str(t) for t in comments[0].text]
    elif isinstance(tags, MP4Tags):
        for name, key in _MP4.items():
            raw[name] = [str(v) for v in tags.get(key, [])]
        raw["LABEL"] = [bytes(v).decode("utf-8", "replace") for v in tags.get(_MP4_LABEL, [])]
        raw["ARTISTS"] = [bytes(v).decode("utf-8", "replace") for v in tags.get(_MP4_ARTISTS, [])]
        for name, key in (("TRACK", "trkn"), ("DISC", "disk")):
            if pair := tags.get(key):
                raw[f"{name}NUMBER"], raw[f"{name}TOTAL"] = ([str(n)] if n else [] for n in pair[0])
    elif isinstance(tags, APEv2):
        for key, value in tags.items():
            if value.kind == 0:
                raw[key.upper()] = list(value)

    for alias, name in _ALIASES.items():
        if raw.get(alias) and not raw.get(name):
            raw[name] = raw[alias]
    if len(raw.get("ARTISTS", [])) > len(raw.get("ARTIST", [])):
        raw["ARTIST"] = raw["ARTISTS"]
    return tidy(raw)


def tidy(raw: Tags) -> Tags:
    out: Tags = {}
    for name in ALLOWED:
        values = list(dict.fromkeys(v.strip() for v in raw.get(name, []) if v and v.strip()))
        if values:
            out[name] = values[:1] if name in _SINGLE else values
    for number, total in (("TRACKNUMBER", "TRACKTOTAL"), ("DISCNUMBER", "DISCTOTAL")):
        if number in out:
            first, _, rest = out[number][0].partition("/")
            out[number] = [_number(first)]
            if rest.strip() and total not in out:
                out[total] = [rest]
        if total in out:
            out[total] = [_number(out[total][0])]
    return out


def _pair(tags: Tags, name: str) -> tuple[int, int]:
    def num(key):
        value = tags.get(key, ["0"])[0]
        return int(value) if value.isdecimal() else 0
    return num(f"{name}NUMBER"), num(f"{name}TOTAL")


def _render_id3(tags: Tags) -> list:
    frames = [frame(encoding=3, text=tags[name]) for name, frame in _ID3.items() if name in tags]
    for name, frame in (("TRACK", TRCK), ("DISC", TPOS)):
        number, total = _pair(tags, name)
        if number:
            frames.append(frame(encoding=3, text=[f"{number}/{total}" if total else str(number)]))
    if "COMMENT" in tags:
        frames.append(COMM(encoding=3, lang="und", desc="", text=tags["COMMENT"]))
    return frames


def _render_mp4(tags: Tags) -> dict:
    out = {key: tags[name] for name, key in _MP4.items() if name in tags}
    if "LABEL" in tags:
        out[_MP4_LABEL] = [MP4FreeForm(v.encode(), AtomDataType.UTF8) for v in tags["LABEL"]]
    for name, key in (("TRACK", "trkn"), ("DISC", "disk")):
        if any(_pair(tags, name)):
            out[key] = [_pair(tags, name)]
    return out


def state(audio) -> tuple[str, dict]:
    """All the tags in the file, cover aside. Small enough to keep one per track of a whole library."""
    current = audio.tags
    if isinstance(current, VComment):
        found: Tags = {}
        for key, value in current:
            if key.upper() != _PICTURE:
                found.setdefault(key.upper(), []).append(value)
        return "vorbis", found
    if isinstance(current, ID3):
        return "id3", {f.HashKey: [str(t) for t in getattr(f, "text", [f.FrameID])] for f in current.values() if f.FrameID != "APIC"}
    if isinstance(current, MP4Tags):
        return "mp4", {k: list(v) if isinstance(v, list) else v for k, v in current.items() if k != "covr"}
    return "", {}


def _other(kind: str, key: str, values, tags: Tags) -> bool:
    """True for tags retagd doesn't manage, like ISRC or MusicBrainz ids. They are removed unless told otherwise."""
    if kind == "vorbis":
        repeated = key in _ALIASES and set(values) <= set(tags.get(_ALIASES[key], []))
        return key not in ALLOWED and key != "ARTISTS" and not repeated
    if kind == "id3":
        return key[:4] not in _ID3_OWN and not key.startswith("COMM::") and key.upper() != "TXXX:ARTISTS"
    return key not in _MP4_OWN


def unmanaged(found: tuple[str, dict], tags: Tags) -> list[str]:
    kind, current = found
    return [k.removeprefix(_FREE).removeprefix("TXXX:") for k, v in current.items() if _other(kind, k, v, tags)]


def matches(found: tuple[str, dict], tags: Tags, keep: bool = False) -> bool:
    """True when the file holds exactly these tags. With `keep` it may also hold tags retagd doesn't manage."""
    kind, current = found
    if keep:
        current = {k: v for k, v in current.items() if not _other(kind, k, v, tags)}
    if kind == "vorbis":
        return current == tags
    if kind == "id3":
        return current == {f.HashKey: [str(t) for t in f.text] for f in _render_id3(tags)}
    return kind == "mp4" and current == _render_mp4(tags)


def write(audio, tags: Tags, keep: bool = False) -> None:
    if audio.tags is None:
        audio.add_tags()
    current = audio.tags
    kind, found = state(audio)
    if not kind:
        raise ValueError("can't write tags in this format, enable reencode")
    for key, values in found.items():
        if not (keep and _other(kind, key, values, tags)):
            del current[key]
    if kind == "vorbis":
        for name, values in tags.items():
            current[name] = values
    elif kind == "id3":
        for frame in _render_id3(tags):
            current.add(frame)
    else:
        current.update(_render_mp4(tags))


def _common_name(name: str) -> str:
    name = name.upper()
    if name in _PICARD:
        return _PICARD[name]
    m = re.fullmatch(r"MUSICBRAINZ (.+) ID", name)
    return "MUSICBRAINZ_" + m.group(1).replace(" ", "") + "ID" if m else name


def others(audio) -> Tags:
    """The tags retagd doesn't manage, by the name they have in Vorbis comments."""
    tags, out = audio.tags, {}
    known = read(audio)
    if isinstance(tags, VComment):
        out = {k: v for k, v in state(audio)[1].items() if _other("vorbis", k, v, known)}
    elif isinstance(tags, ID3):
        for key, frame in tags.items():
            if key == "UFID:http://musicbrainz.org":
                out["MUSICBRAINZ_TRACKID"] = [frame.data.decode("ascii", "ignore")]
            elif frame.FrameID == "TXXX" and _other("id3", key, [], known):
                out[_common_name(frame.desc)] = [str(t) for t in frame.text]
            elif frame.FrameID in _ID3_OTHER:
                text = frame.text if isinstance(frame.text, list) else [frame.text]
                out[_ID3_OTHER[frame.FrameID]] = [str(t) for t in text]
    elif isinstance(tags, MP4Tags):
        for key, value in tags.items():
            if key in _MP4_OTHER:
                out[_MP4_OTHER[key]] = [str(int(v) if isinstance(v, bool) else v) for v in (value if isinstance(value, list) else [value])]
            elif key.startswith(_FREE) and key not in _MP4_OWN and not key[len(_FREE):].startswith("iTun"):
                out[_common_name(key[len(_FREE):])] = [bytes(v).decode("utf-8", "replace") for v in value]
    elif isinstance(tags, APEv2):
        out = {k.upper(): list(v) for k, v in tags.items() if v.kind == 0 and _other("vorbis", k.upper(), list(v), known)}
    return {k: v for k, v in out.items() if k and any(v) and all(" " <= c <= "}" and c != "=" for c in k)}


def add_others(audio, extra: Tags) -> None:
    """Carry those tags over to a file converted from another format."""
    for name, values in extra.items():
        if isinstance(audio.tags, VComment):
            audio.tags[name] = values
        elif isinstance(audio.tags, ID3):
            audio.tags.add(TXXX(encoding=3, desc=name, text=values))
        elif isinstance(audio.tags, MP4Tags):
            audio.tags[_FREE + name] = [MP4FreeForm(v.encode(), AtomDataType.UTF8) for v in values]


def read_cover(audio) -> bytes | None:
    tags = audio.tags
    if isinstance(audio, FLAC) and audio.pictures:
        return audio.pictures[0].data
    if isinstance(tags, VComment) and tags.get(_PICTURE):
        return Picture(base64.b64decode(tags[_PICTURE][0])).data
    if isinstance(tags, ID3) and tags.getall("APIC"):
        return tags.getall("APIC")[0].data
    if isinstance(tags, MP4Tags) and tags.get("covr"):
        return bytes(tags["covr"][0])
    return None


def write_cover(audio, data: bytes | None) -> None:
    png = bool(data) and data.startswith(b"\x89PNG")
    mime = "image/png" if png else "image/jpeg"
    picture = Picture()
    picture.type, picture.mime, picture.data = 3, mime, data or b""
    if isinstance(audio, FLAC):
        audio.clear_pictures()
        if _PICTURE in (audio.tags or {}):
            del audio.tags[_PICTURE]
        if data:
            audio.add_picture(picture)
    elif isinstance(audio.tags, VComment):
        audio.tags[_PICTURE] = [base64.b64encode(picture.write()).decode()] if data else []
    elif isinstance(audio.tags, ID3):
        audio.tags.delall("APIC")
        if data:
            audio.tags.add(APIC(encoding=3, mime=mime, type=3, desc="", data=data))
    elif isinstance(audio.tags, MP4Tags):
        audio.tags.pop("covr", None)
        if data:
            audio.tags["covr"] = [MP4Cover(data, MP4Cover.FORMAT_PNG if png else MP4Cover.FORMAT_JPEG)]


def dump(audio) -> dict:
    """Every tag in the file, cover aside, in a form `restore` can put back."""
    tags = audio.tags
    if isinstance(tags, VComment):
        return {"vorbis": [[k, v] for k, v in tags if k.upper() != _PICTURE]}
    if isinstance(tags, ID3):
        copy, buffer = ID3(), io.BytesIO()
        for frame in tags.values():
            if frame.FrameID != "APIC":
                copy.add(frame)
        copy.save(buffer)
        return {"id3": base64.b64encode(buffer.getvalue()).decode()}
    if isinstance(tags, MP4Tags):
        def encode(v):
            if isinstance(v, bytes):
                return {"bytes": base64.b64encode(v).decode(), "format": int(getattr(v, "dataformat", 1))}
            return v
        return {"mp4": {k: [encode(x) for x in v] if isinstance(v, list) else v for k, v in tags.items() if k != "covr"}}
    return {}


def restore(audio, raw: dict) -> bool:
    if audio.tags is None:
        audio.add_tags()
    tags = audio.tags
    if "vorbis" in raw and isinstance(tags, VComment):
        write(audio, {})
        tags.extend((k, v) for k, v in raw["vorbis"])
    elif "id3" in raw and isinstance(tags, ID3):
        write(audio, {})
        for frame in ID3(io.BytesIO(base64.b64decode(raw["id3"]))).values():
            tags.add(frame)
    elif "mp4" in raw and isinstance(tags, MP4Tags):
        def decode(v):
            if isinstance(v, dict):
                return MP4FreeForm(base64.b64decode(v["bytes"]), v["format"])
            return tuple(v) if isinstance(v, list) else v
        write(audio, {})
        for key, value in raw["mp4"].items():
            tags[key] = [decode(x) for x in value] if isinstance(value, list) else value
    else:
        return False
    return True
