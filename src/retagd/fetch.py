from __future__ import annotations

import json
import threading
import time
import urllib.request
import urllib.parse


_mb_lock = threading.Lock()
_mb_last = 0.0

_UA = "retagd/0.1 (https://github.com/user/retagd)"


def _mb_throttle():
    global _mb_last
    with _mb_lock:
        now = time.monotonic()
        wait = 1.0 - (now - _mb_last)
        if wait > 0:
            time.sleep(wait)
        _mb_last = time.monotonic()


def _get_json(url: str) -> dict | list | None:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())
    except Exception:
        return None


def _search_musicbrainz(artist: str, title: str, album: str) -> dict[str, str] | None:
    parts = []
    if artist:
        parts.append(f'artist:"{artist}"')
    if title:
        parts.append(f'recording:"{title}"')
    if album:
        parts.append(f'release:"{album}"')
    if not parts:
        return None

    query = " AND ".join(parts)
    url = f"https://musicbrainz.org/ws/2/recording?query={urllib.parse.quote(query)}&fmt=json&limit=1"
    _mb_throttle()
    data = _get_json(url)
    if not data or not data.get("recordings"):
        return None

    rec = data["recordings"][0]
    if rec.get("score", 0) < 70:
        return None

    tags: dict[str, str] = {}
    tags["TITLE"] = rec.get("title", title)
    if rec.get("artist-credit"):
        tags["ARTIST"] = rec["artist-credit"][0].get("name", "")

    releases = rec.get("releases", [])
    if releases:
        rel = releases[0]
        tags["ALBUM"] = rel.get("title", "")
        tags["DATE"] = rel.get("date", "")[:4]
        if rel.get("track-count"):
            tags["TRACKTOTAL"] = str(rel["track-count"])
        media = rel.get("media", [])
        for i, m in enumerate(media, 1):
            for t in m.get("tracks", []):
                if t.get("title", "").lower() == rec.get("title", "").lower():
                    tags["TRACKNUMBER"] = str(t.get("position", ""))
                    if len(media) > 1:
                        tags["DISCNUMBER"] = str(i)
                        tags["DISCTOTAL"] = str(len(media))
                    break

    return tags if tags.get("TITLE") else None


def _search_deezer(artist: str, title: str, album: str) -> dict[str, str] | None:
    q_parts = []
    if artist:
        q_parts.append(f'artist:"{artist}"')
    if title:
        q_parts.append(f'track:"{title}"')
    if album:
        q_parts.append(f'album:"{album}"')
    if not q_parts:
        return None

    q = " ".join(q_parts)
    url = f"https://api.deezer.com/search/track?q={urllib.parse.quote(q)}&limit=1"
    data = _get_json(url)
    if not data or not data.get("data"):
        return None

    hit = data["data"][0]
    tags: dict[str, str] = {}
    tags["TITLE"] = hit.get("title", title)
    if hit.get("artist"):
        tags["ARTIST"] = hit["artist"].get("name", "")
    if hit.get("album"):
        tags["ALBUM"] = hit["album"].get("title", "")
        album_id = hit["album"].get("id")
        if album_id:
            album_data = _get_json(f"https://api.deezer.com/album/{album_id}")
            if album_data:
                tags["DATE"] = str(album_data.get("release_date", ""))[:4]
                tags["TRACKTOTAL"] = str(album_data.get("nb_tracks", ""))
                if album_data.get("genres", {}).get("data"):
                    tags["GENRE"] = album_data["genres"]["data"][0].get("name", "")
    tags["TRACKNUMBER"] = str(hit.get("track_position", ""))
    disk_num = hit.get("disk_number")
    if disk_num and disk_num > 1:
        tags["DISCNUMBER"] = str(disk_num)

    return tags if tags.get("TITLE") else None


def _download(url: str) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read()
    except Exception:
        return None


def _cover_deezer(artist: str, album: str) -> bytes | None:
    q_parts = []
    if artist:
        q_parts.append(f'artist:"{artist}"')
    if album:
        q_parts.append(f'album:"{album}"')
    if not q_parts:
        return None
    q = " ".join(q_parts)
    url = f"https://api.deezer.com/search/album?q={urllib.parse.quote(q)}&limit=1"
    data = _get_json(url)
    if not data or not data.get("data"):
        return None
    cover_url = data["data"][0].get("cover_xl") or data["data"][0].get("cover_big")
    if cover_url:
        return _download(cover_url)
    return None


def _cover_caa(artist: str, album: str) -> bytes | None:
    parts = []
    if artist:
        parts.append(f'artist:"{artist}"')
    if album:
        parts.append(f'release:"{album}"')
    if not parts:
        return None
    query = " AND ".join(parts)
    url = f"https://musicbrainz.org/ws/2/release?query={urllib.parse.quote(query)}&fmt=json&limit=1"
    _mb_throttle()
    data = _get_json(url)
    if not data or not data.get("releases"):
        return None
    mbid = data["releases"][0].get("id")
    if not mbid:
        return None
    return _download(f"https://coverartarchive.org/release/{mbid}/front")


def _cover_itunes(artist: str, album: str) -> bytes | None:
    terms = " ".join(filter(None, [artist, album]))
    if not terms:
        return None
    url = f"https://itunes.apple.com/search?term={urllib.parse.quote(terms)}&entity=album&limit=1"
    data = _get_json(url)
    if not data or not data.get("results"):
        return None
    art_url = data["results"][0].get("artworkUrl100", "")
    if art_url:
        art_url = art_url.replace("100x100bb", "1200x1200bb")
        return _download(art_url)
    return None


def fetch_cover(artist: str = "", album: str = "") -> bytes | None:
    return _cover_deezer(artist, album) or _cover_itunes(artist, album) or _cover_caa(artist, album)


def lookup(artist: str = "", title: str = "", album: str = "") -> dict[str, str]:
    return _search_musicbrainz(artist, title, album) or _search_deezer(artist, title, album) or {}
