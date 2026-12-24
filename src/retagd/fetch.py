from __future__ import annotations

import base64
import difflib
import json
import re
import time
import unicodedata
import urllib.error
import urllib.request
from urllib.parse import quote

UA = "retagd/0.3"
_FEAT = re.compile(r"[(\[]\s*(?:feat|ft|featuring|with|con|prod)\b.*?[)\]]", re.IGNORECASE)


class Unavailable(Exception):
    """The service did not answer. This is not the same as "not found"."""


def norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def similar(a: str, b: str) -> float:
    a, b = norm(_FEAT.sub("", a)) or norm(a), norm(_FEAT.sub("", b)) or norm(b)
    return 1.0 if a == b else difflib.SequenceMatcher(None, a, b).ratio()


class Service:
    def __init__(self, gap: float, tries: int = 5):
        self.gap, self.tries, self.last, self.failures = gap, tries, 0.0, 0

    def headers(self) -> dict:
        return {"User-Agent": UA}

    def get(self, url: str) -> bytes | None:
        if self.failures >= 3:
            raise Unavailable("too many errors, not asking again in this run")
        error = ""
        for attempt in range(self.tries):
            time.sleep(max(0.0, self.gap - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            wait = 2.0 ** (attempt + 1)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=self.headers()), timeout=20) as r:
                    data = r.read()
                if b'"error"' in data[:200] and b'"code":4' in data[:200]:
                    error = "quota"
                else:
                    self.failures = 0
                    return data
            except urllib.error.HTTPError as e:
                if e.code in (400, 404):
                    self.failures = 0
                    return None
                error = f"http {e.code}"
                if e.code == 429 and b"QUOTA_EXCEEDED" in e.read():
                    self.failures = 3
                    raise Unavailable("quota used up") from None
                if e.code in (401, 403):
                    self.failures = 3
                    raise Unavailable(f"access refused, {error}") from None
                after = e.headers.get("Retry-After", "")
                wait = min(max(float(after), 2.0), 60.0) if after.isdecimal() else min(wait, 30.0)
            except OSError as e:
                error = str(e)
            if attempt + 1 < self.tries:
                time.sleep(wait)
        self.failures += 1
        raise Unavailable(error)

    def json(self, url: str) -> dict:
        data = self.get(url)
        return json.loads(data) if data else {}


class Spotify(Service):
    """Needs the id and secret of an app from developer.spotify.com, set in the config."""

    def __init__(self):
        super().__init__(0.4)
        self.id = self.secret = self.token = ""
        self.expires = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.id and self.secret)

    def headers(self) -> dict:
        if time.monotonic() >= self.expires:
            basic = base64.b64encode(f"{self.id}:{self.secret}".encode()).decode()
            request = urllib.request.Request("https://accounts.spotify.com/api/token", data=b"grant_type=client_credentials",
                                             headers={"Authorization": f"Basic {basic}", "User-Agent": UA})
            try:
                with urllib.request.urlopen(request, timeout=20) as r:
                    answer = json.load(r)
            except urllib.error.HTTPError as e:
                if e.code in (400, 401, 403):
                    self.failures = 3
                    raise Unavailable("wrong spotify-client-id or spotify-client-secret") from None
                raise
            self.token, self.expires = answer["access_token"], time.monotonic() + answer["expires_in"] - 60
        return {"Authorization": f"Bearer {self.token}", "User-Agent": UA}


spotify = Spotify()
musicbrainz = Service(1.2, tries=12)  # often busy, it answers "retry in 1s" to most requests
deezer = Service(0.12)
images = Service(0.1, tries=3)
itunes = Service(3.1, tries=2)


def _escape(text: str) -> str:
    return re.sub(r'["\\]', " ", text)


def _closest(items: list, title: str, count: int, size) -> dict | None:
    good = [i for i in items if similar(i["title"], title) >= 0.85]
    return min(good, key=lambda i: (abs((size(i) or 0) - count), -similar(i["title"], title)), default=None)


def musicbrainz_album(artist: str, album: str, count: int) -> dict | None:
    query = quote(f'release:"{_escape(album)}" AND artist:"{_escape(artist)}"')
    found = musicbrainz.json(f"https://musicbrainz.org/ws/2/release?fmt=json&limit=10&query={query}").get("releases", [])
    best = _closest(found, album, count, lambda r: r.get("track-count"))
    if not best:
        return None
    data = musicbrainz.json(f"https://musicbrainz.org/ws/2/release/{best['id']}?fmt=json&inc=recordings+artist-credits+labels")
    media = data.get("media", [])
    tracks = [{"title": t["title"], "seconds": (t.get("length") or 0) / 1000, "track": t.get("position"),
               "tracktotal": m.get("track-count"), "disc": m.get("position"), "disctotal": len(media),
               "artists": [a["name"] for a in t.get("artist-credit", [])]}
              for m in media for t in m.get("tracks", [])]
    labels = [i["label"]["name"] for i in data.get("label-info", []) if i.get("label")]
    front = data.get("cover-art-archive", {}).get("front")
    return {"date": data.get("date", ""), "label": labels[0] if labels else "", "genre": "", "tracks": tracks,
            "cover": f"https://coverartarchive.org/release/{best['id']}/front-1200" if front else ""}


def spotify_album(artist: str, album: str, count: int) -> dict | None:
    best = None
    for query in (f'album:"{_escape(album)}" artist:"{_escape(artist)}"', f"{artist} {album}"):
        found = spotify.json(f"https://api.spotify.com/v1/search?type=album&limit=10&q={quote(query)}").get("albums", {}).get("items", [])
        items = [{**a, "title": a["name"]} for a in found if a and any(similar(x["name"], artist) >= 0.85 for x in a["artists"])]
        best = _closest(items, album, count, lambda a: a.get("total_tracks"))
        if best:
            break
    if not best:
        return None
    data = spotify.json(f"https://api.spotify.com/v1/albums/{best['id']}")
    page = data.get("tracks", {})
    listed = list(page.get("items", []))
    while page.get("next") and page.get("items"):
        page = spotify.json(f"https://api.spotify.com/v1/albums/{best['id']}/tracks?limit=50&offset={len(listed)}")
        listed += page.get("items", [])
    images_ = sorted(data.get("images", []), key=lambda i: i.get("width") or 0)
    discs = [t.get("disc_number") for t in listed]
    return {"date": data.get("release_date", ""), "label": data.get("label", ""), "genre": "",
            "cover": images_[-1]["url"] if images_ else "",
            "tracks": [{"title": t["name"], "seconds": t["duration_ms"] / 1000, "track": t.get("track_number"),
                        "tracktotal": discs.count(t.get("disc_number")), "disc": t.get("disc_number"),
                        "artists": [a["name"] for a in t["artists"]]} for t in listed]}


def deezer_album(artist: str, album: str, count: int) -> dict | None:
    best = None
    for query in (f'artist:"{_escape(artist)}" album:"{_escape(album)}"', f"{artist} {album}"):
        found = deezer.json(f"https://api.deezer.com/search/album?limit=15&q={quote(query)}").get("data", [])
        best = _closest([a for a in found if similar(a["artist"]["name"], artist) >= 0.85], album, count, lambda a: a.get("nb_tracks"))
        if best:
            break
    if not best:
        return None
    data = deezer.json(f"https://api.deezer.com/album/{best['id']}")
    listed = deezer.json(f"https://api.deezer.com/album/{best['id']}/tracks?limit=500").get("data", [])
    genres = data.get("genres", {}).get("data", [])
    return {"date": data.get("release_date", ""), "label": data.get("label", ""), "genre": genres[0]["name"] if genres else "",
            "cover": data.get("cover_xl", ""),
            "tracks": [{"id": t["id"], "title": t["title"], "seconds": t["duration"], "track": t.get("track_position"),
                        "disc": t.get("disk_number")} for t in listed]}


def deezer_artists(track_id: int) -> list[str]:
    found = deezer.json(f"https://api.deezer.com/track/{track_id}").get("contributors", [])
    return list(dict.fromkeys(c["name"] for c in found))


def match_track(album: dict, title: str, seconds: float, number: str) -> dict | None:
    good = [t for t in album["tracks"] if similar(t["title"], title) >= 0.85
            and (not t["seconds"] or abs(t["seconds"] - seconds) <= 4)]
    return max(good, key=lambda t: (similar(t["title"], title), str(t["track"]) == number), default=None)


def itunes_cover(artist: str, album: str) -> str:
    data = itunes.json(f"https://itunes.apple.com/search?entity=album&limit=5&term={quote(f'{artist} {album}')}")
    for hit in data.get("results", []):
        if similar(hit.get("collectionName", ""), album) >= 0.85 and similar(hit.get("artistName", ""), artist) >= 0.85:
            return hit.get("artworkUrl100", "").replace("100x100bb", "1200x1200bb")
    return ""


def download(url: str) -> bytes | None:
    data = images.get(url)
    return data if data and data.startswith((b"\x89PNG", b"\xff\xd8")) else None
