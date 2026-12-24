import io
import json
import os
import subprocess
import sys
import urllib.error

import mutagen
import pytest

import retagd
from retagd import encode, fetch, tags
from retagd.archive import Archive
from retagd.artists import choose, split

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40
JPG = b"\xff\xd8\xff" + b"\1" * 40


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    root = tmp_path_factory.mktemp("samples")
    for ext, opts in {"flac": [], "opus": ["-c:a", "libopus"], "mp3": ["-b:a", "128k"], "m4a": ["-c:a", "aac"], "wav": [],
                      "ogg": ["-c:a", "libvorbis"]}.items():
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", *opts, root / f"a.{ext}"], check=True)
    return root


class Lib:
    def __init__(self, root, samples, monkeypatch, capsys):
        self.root, self.samples, self.mp, self.out = root / "lib", samples, monkeypatch, capsys
        self.db, self.config = root / "a.db", {"encoded-by": "Me", "comment": ""}
        self.freq = 200
        self.mb, self.dz, self.dz_artists = {}, {}, {}
        self.root.mkdir()
        monkeypatch.setattr(retagd, "load_config", lambda: {**self.config, "library": str(self.root)})
        monkeypatch.setattr(fetch, "musicbrainz_album", lambda a, b, n: self.mb.get(b))
        monkeypatch.setattr(fetch, "deezer_album", lambda a, b, n: self.dz.get(b))
        monkeypatch.setattr(fetch, "deezer_artists", lambda i: self.dz_artists[i])
        monkeypatch.setattr(fetch, "itunes_cover", lambda a, b: "")
        monkeypatch.setattr(fetch, "download", lambda u: pytest.fail("unexpected download"))

    def add(self, path, artist, cover=None, **extra):
        f = self.root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        self.freq += 1  # every file gets different audio
        opts = {"opus": ["-c:a", "libopus"], "m4a": ["-c:a", "aac"], "ogg": ["-c:a", "libvorbis"]}.get(path.rsplit(".")[-1], [])
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={self.freq}:duration=1", *opts, f], check=True)
        audio = tags.load(f)
        number, _, title = f.stem.partition(" - ")
        value = {"ARTIST": [artist] if isinstance(artist, str) else artist, "ALBUM": [f.parent.name], "TITLE": [title],
                 "TRACKNUMBER": [number.lstrip("0")]}
        value.update({k: [v] for k, v in extra.items()})
        if f.suffix != ".wav":
            tags.write(audio, tags.tidy(value))
            if cover:
                tags.write_cover(audio, cover)
            audio.save()
        return f

    def run(self, *args, path=None):
        self.mp.setattr(sys, "argv", ["retagd", *args, "--archive", str(self.db), str(path or self.root)])
        self.out.readouterr()
        try:
            retagd.main()
            code = 0
        except SystemExit as e:
            code = e.code
        return code, self.out.readouterr().out

    def read(self, path):
        return tags.read(tags.load(self.root / path))

    def snapshot(self):
        return {str(p.relative_to(self.root)): (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*") if p.is_file()}


@pytest.fixture
def lib(tmp_path, samples, monkeypatch, capsys):
    return Lib(tmp_path, samples, monkeypatch, capsys)


def album(*tracks, **extra):
    return {"date": "", "label": "", "genre": "", "cover": "", **extra, "tracks": [
        {"id": n, "title": t, "seconds": 1, "track": n, "tracktotal": len(tracks), "disc": 1, "disctotal": 1, "artists": a}
        for n, (t, a) in enumerate(tracks, 1)]}


# choosing artists

@pytest.mark.parametrize("value, known, expected", [
    ("(DANZƏ), Narcolessia & Liltagliagole", "(DANZƏ)", ["(DANZƏ)", "Narcolessia", "Liltagliagole"]),
    ("9DEN • xx.buio • JUCK • EMMA", "9DEN", ["9DEN", "xx.buio", "JUCK", "EMMA"]),
    ("Sega Bodega ft. Arca", "Sega Bodega", ["Sega Bodega", "Arca"]),
    ("Neffa & i Messaggeri della Dopa", "Neffa", ["Neffa & i Messaggeri della Dopa"]),
    ("Tyler, The Creator", "Tyler, The Creator", ["Tyler, The Creator"]),
    ("Simon & Garfunkel", "Simon & Garfunkel", ["Simon & Garfunkel"]),
    ("Earth, Wind & Fire", "Various Artists", ["Earth, Wind & Fire"]),
])
def test_split(value, known, expected):
    assert split([value], known) == expected


def test_online_adds_but_never_drops():
    assert choose(["Leftside"], "Bassi Maestro", "x", False, {"MusicBrainz": ["Bassi Maestro", "Left Side"]}, []).artists == ["Bassi Maestro", "Leftside"]
    c = choose(["Nitro", "DJ Ms"], "Nitro", "x", True, {"MusicBrainz": ["Nitro"]}, [])
    assert c.artists == ["Nitro", "DJ Ms"] and not c.proposal
    c = choose(["Nitro", "DJ Ms"], "Nitro", "x", True, {"MusicBrainz": ["Nitro", "Salmo"]}, [])
    assert c.artists == ["Nitro", "DJ Ms"] and c.proposal == ["Nitro", "Salmo"]


def test_deezer_producers_need_a_decision():
    c = choose(["Al Castellana"], "Neffa", "Non tradire mai", False, {}, ["Neffa", "Al Castellana", "Mattia Bigi"])
    assert c.artists == ["Neffa", "Al Castellana"] and c.proposal == ["Neffa", "Al Castellana", "Mattia Bigi"]
    c = choose(["DJ Ms"], "Nitro", "Dead Body (feat. DJ MS)", False, {}, ["Nitro", "DJ Ms"])
    assert c.artists == ["Nitro", "DJ Ms"] and not c.proposal


def test_lost_artist_is_proposed_only_when_untrusted():
    assert choose(["Chopin"], "Lang Lang", "x", True, {}, []).proposal is None
    c = choose(["Chopin"], "Lang Lang", "x", False, {}, [])
    assert c.artists == ["Chopin"] and c.proposal == ["Lang Lang", "Chopin"]


# whole runs

@pytest.mark.parametrize("ext", ["flac", "opus", "mp3", "m4a", "ogg"])
def test_artists_survive_many_runs(lib, ext):
    f = lib.add(f"(DANZƏ)/(DANZƏ)/01 - LASCIAMI.{ext}", "(DANZƏ) & b.Estye", cover=PNG)
    assert lib.run("--apply")[0] == 0
    first = lib.snapshot()
    got = lib.read(f)
    assert got["ARTIST"] == ["(DANZƏ)", "b.Estye"] and got["ALBUMARTIST"] == ["(DANZƏ)"] and "COMMENT" not in got
    assert tags.read_cover(tags.load(f)) == PNG
    for _ in range(3):
        code, out = lib.run("--apply")
        assert code == 0 and "0 written" in out
    assert lib.snapshot() == first


@pytest.mark.parametrize("ext", ["flac", "opus", "mp3", "m4a"])
def test_several_artist_values_are_all_kept(lib, ext):
    f = lib.add(f"Neffa/107 elementi/04 - Solo fumo.{ext}", ["Neffa", "McMello", "DJ Gruff"])
    lib.run("--apply")
    assert lib.read(f)["ARTIST"] == ["Neffa", "McMello", "DJ Gruff"]


def test_preview_writes_nothing(lib):
    lib.add("Nitro/Danger/01 - x.flac", "Nitro feat. Salmo", JUNK="1")
    before = lib.snapshot()
    code, out = lib.run()
    assert code == 0 and "nothing written" in out and "Salmo" in out
    assert lib.snapshot() == before


def test_album_artist_is_kept_or_filled(lib):
    a = lib.add("Kota/Slytherin/01 - a.flac", "Kota", ALBUMARTIST="Kota & Ninajirachi")
    b = lib.add("Kota/Slytherin/02 - b.flac", "Kota")
    c = lib.add("Nitro/GarbAge/Disc 2/01 - c.flac", "Casadilego", ALBUM="GarbAge - Disc 2")
    d = lib.add("NXFEIT/SoundCloud Drops/aether/01 - d.flac", "Pauk")
    e = lib.add("Various Artists/MUGEN/01 - e.flac", "KRAL & hatena")
    f = lib.add("Neffa/107/01 - f.flac", "DJ Skyzo", ALBUMARTIST="Various Artists")
    g = lib.add("Duo/Live/01 - g.flac", "Uno")
    audio = tags.load(g)
    audio["ALBUMARTIST"] = ["Uno", "Due"]
    audio.save()
    for _ in range(2):
        lib.run("--apply")
        assert [lib.read(x)["ALBUMARTIST"] for x in (a, b, c, d, e, f, g)] == [
            ["Kota & Ninajirachi"], ["Kota & Ninajirachi"], ["Nitro"], ["NXFEIT"], ["Various Artists"], ["Various Artists"], ["Uno", "Due"]]
    assert lib.read(c)["DISCNUMBER"] == ["2"] and lib.read(c)["ALBUM"] == ["GarbAge"]
    assert lib.read(e)["ARTIST"] == ["KRAL & hatena"]


def test_online_fills_only_what_is_missing(lib):
    lib.mb["Harmony"] = album(("Pigshed", ["Brutalismus 3000", "Underworld"]), date="2025-05-01", label="Columbia")
    f = lib.add("Brutalismus 3000/Harmony/01 - Pigshed.flac", "Brutalismus 3000", DATE="2024")
    lib.run("--apply")
    got = lib.read(f)
    assert got["ARTIST"] == ["Brutalismus 3000", "Underworld"] and got["DATE"] == ["2024"] and got["LABEL"] == ["Columbia"]


def test_album_credit_repeated_on_every_track_is_not_trusted(lib):
    everyone = ["Neffa", "Deda", "Al Castellana"]
    lib.mb["107"] = album(*((t, everyone) for t in ("Uno", "Due", "Tre")))
    lib.dz["107"] = album(("Due", []))
    lib.dz_artists[1] = ["Neffa", "DJ Lugi"]
    a = lib.add("Neffa/107/01 - Uno.flac", "Neffa")
    b = lib.add("Neffa/107/02 - Due.flac", "DJ Lugi")
    c = lib.add("Neffa/107/03 - Tre.flac", "Neffa & Al Castellana & Deda")
    code, out = lib.run("--apply")
    assert "1 files have uncertain artists" in out
    assert [lib.read(x)["ARTIST"] for x in (a, b)] == [["Neffa"], ["Neffa", "DJ Lugi"]]
    assert sorted(lib.read(c)["ARTIST"]) == sorted(everyone)


def test_untagged_file(lib):
    f = lib.add("Nitro/Danger/03 - Zero.wav", "")
    lib.config["reencode"] = "true"
    lib.mb["Danger"] = album(("Zero", ["Nitro"]))
    code, out = lib.run("--apply")
    assert code == 0, out
    got = lib.read("Nitro/Danger/03 - Zero.flac")
    assert not f.exists() and got["ARTIST"] == ["Nitro"] and got["ALBUM"] == ["Danger"] and got["TRACKNUMBER"] == ["3"]


def test_down_service_is_not_a_miss(lib):
    def down(*_):
        raise fetch.Unavailable("http 503")
    f = lib.add("Ele A/Pixel/01 - Oceano.flac", "Ele A")
    good = fetch.musicbrainz_album
    lib.mp.setattr(fetch, "musicbrainz_album", down)
    assert "run again later" in lib.run("--apply")[1]
    assert lib.read(f)["ARTIST"] == ["Ele A"]
    lib.mb["Pixel"] = album(("Oceano", ["Ele A", "Nerissima Serpe"]))
    lib.mp.setattr(fetch, "musicbrainz_album", good)
    lib.run("--apply")
    assert lib.read(f)["ARTIST"] == ["Ele A", "Nerissima Serpe"]


def test_review_is_remembered(lib):
    f = lib.add("Ele A/Pixel/01 - Oceano.flac", "Ele A & Sayf")
    lib.mb["Pixel"] = album(("Oceano", ["Ele A", "Guè"]))
    lib.run("--apply")
    assert lib.read(f)["ARTIST"] == ["Ele A", "Sayf"]
    lib.mp.setattr("builtins.input", lambda *_: "Ele A; Guè; Sayf")
    lib.run("--review")
    assert lib.read(f)["ARTIST"] == ["Ele A", "Sayf"]
    lib.run("--apply")
    assert lib.read(f)["ARTIST"] == ["Ele A", "Guè", "Sayf"]
    assert "uncertain" not in lib.run()[1]


def test_edits_made_elsewhere_win(lib):
    f = lib.add("Ele A/Pixel/01 - Oceano.flac", "Ele A")
    lib.mb["Pixel"] = album(("Oceano", ["Ele A", "Guè"]))
    lib.run("--apply")
    audio = tags.load(f)
    audio["ARTIST"], audio["GENRE"] = ["Ele A"], ["Rap"]
    audio.save()
    lib.run("--apply")
    assert lib.read(f)["ARTIST"] == ["Ele A"] and lib.read(f)["GENRE"] == ["Rap"]


@pytest.mark.parametrize("ext", ["flac", "opus", "mp3", "m4a"])
def test_undo(lib, ext):
    f = lib.add(f"Nitro/Danger/1 - a.{ext}", "Nitro & Salmo", cover=PNG)
    audio = tags.load(f)
    extra = {"flac": "MOOD", "opus": "MOOD", "m4a": "\xa9lyr"}.get(ext)
    if extra:
        audio.tags[extra] = ["old", "older"]
    else:
        from mutagen.id3 import TXXX
        audio.tags.add(TXXX(encoding=3, desc="MOOD", text=["old", "older"]))
    audio.save()
    (f.parent / "Cover.JPG").write_bytes(JPG)
    raw = tags.dump(tags.load(f))
    lib.run("--apply")
    new = f.with_name(f"01 - a.{ext}")
    assert new.exists() and tags.read_cover(tags.load(new)) == PNG and tags.dump(tags.load(new)) != raw
    assert lib.run("--undo")[0] == 0
    assert f.exists() and not new.exists()
    back = tags.dump(tags.load(f))
    assert tags.read_cover(tags.load(f)) == PNG
    assert sorted(map(str, back.get("vorbis", back.get("mp4", [back.get("id3")])))) == sorted(map(str, raw.get("vorbis", raw.get("mp4", [raw.get("id3")]))))


def test_convert_keeps_tags_and_cover(lib):
    lib.config["reencode"] = "true"
    f = lib.add("Salmo/CVLT/01 - ANTHEM.mp3", ["Salmo", "Noyz Narcos"], cover=PNG)
    lib.run("--apply")
    new = f.with_suffix(".opus")
    assert not f.exists() and lib.read(new)["ARTIST"] == ["Salmo", "Noyz Narcos"] and tags.read_cover(tags.load(new)) == PNG
    assert "0 written" in lib.run("--apply")[1]


def test_only_listed_tags_stay_unless_asked(lib):
    f = lib.add("Salmo/CVLT/01 - A.flac", "Salmo", COMMENT="from the web")
    audio = tags.load(f)
    audio["ISRC"] = ["IT1"]
    audio.save()
    lib.config["other-tags"] = "keep"
    lib.run("--apply")
    assert tags.load(f)["ISRC"] == ["IT1"]
    assert "0 written" in lib.run("--apply")[1]
    del lib.config["other-tags"]
    assert "other tags: ISRC -> removed" in lib.run()[1]
    lib.run("--apply")
    assert set(k.upper() for k in tags.load(f).keys()) == {"ARTIST", "ALBUMARTIST", "ALBUM", "TITLE", "TRACKNUMBER", "ENCODED-BY"}


@pytest.mark.parametrize("source, target", [("mp3", "opus"), ("m4a", "opus"), ("mp3", "aac"), ("m4a", "mp3")])
def test_convert_can_keep_other_tags(lib, source, target):
    lib.config.update({"reencode": "true", "lossy-target": target, "other-tags": "keep"})
    f = lib.add(f"Salmo/CVLT/01 - A.{source}", "Salmo", cover=PNG)
    audio = tags.load(f)
    if source == "mp3":
        from mutagen.id3 import TSRC, TXXX, UFID
        for frame in (TSRC(encoding=3, text=["IT1"]), TXXX(encoding=3, desc="MusicBrainz Album Id", text=["x-1"]),
                      UFID(owner="http://musicbrainz.org", data=b"r-1")):
            audio.tags.add(frame)
    else:
        for key, value in (("ISRC", b"IT1"), ("MusicBrainz Album Id", b"x-1"), ("MusicBrainz Track Id", b"r-1")):
            audio.tags["----:com.apple.iTunes:" + key] = [value]
    audio.save()
    code, out = lib.run("--apply")
    assert code == 0, out
    new = tags.load(f.with_suffix({"opus": ".opus", "aac": ".m4a", "mp3": ".mp3"}[target]))
    got = tags.others(new)
    assert {k: got[k] for k in ("ISRC", "MUSICBRAINZ_ALBUMID", "MUSICBRAINZ_TRACKID")} == {
        "ISRC": ["IT1"], "MUSICBRAINZ_ALBUMID": ["x-1"], "MUSICBRAINZ_TRACKID": ["r-1"]}
    assert tags.read_cover(new) == PNG and "0 written" in lib.run("--apply")[1]


# covers

@pytest.fixture(scope="session")
def pictures():
    def make(color, codec):
        return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=64x64", "-frames:v", "1", "-c:v", codec,
                               "-f", "image2pipe", "-"], check=True, capture_output=True).stdout
    return make("red", "mjpeg"), make("blue", "mjpeg")


def test_cover_is_extracted_as_real_png(lib, pictures):
    for n in (1, 2):
        lib.add(f"Nitro/GarbAge/Disc {n}/01 - A.flac", "Nitro", cover=pictures[0])
    folder = lib.root / "Nitro/GarbAge"
    assert "1 covers to save" in lib.run()[1] and not (folder / "cover.png").exists()
    lib.run("--apply")
    assert (folder / "cover.png").read_bytes().startswith(b"\x89PNG")
    assert tags.read_cover(tags.load(folder / "Disc 1/01 - A.flac")) == pictures[0]
    before = lib.snapshot()
    assert "cover.png" not in lib.run("--apply")[1] and lib.snapshot() == before


def test_cover_is_extracted_after_converting(lib, pictures):
    lib.config["reencode"] = "true"
    f = lib.add("Salmo/CVLT/1 - A.mp3", "Salmo", cover=pictures[0])
    lib.run("--apply")
    assert sorted(p.name for p in f.parent.iterdir()) == ["01 - A.opus", "cover.png"]


@pytest.mark.parametrize("name", ["Folder.jpg", "cover.webp"])
def test_existing_image_is_left_alone(lib, pictures, name):
    f = lib.add("Salmo/CVLT/01 - A.flac", "Salmo", cover=pictures[0])
    (f.parent / name).write_bytes(pictures[1])
    lib.run("--apply")
    assert not (f.parent / "cover.png").exists() and (f.parent / name).read_bytes() == pictures[1]
    assert tags.read_cover(tags.load(f)) == pictures[0]


def test_loose_singles_do_not_share_a_cover(lib, pictures):
    a = lib.add("NXFEIT/Drops/01 - A.flac", "NXFEIT", cover=pictures[0])
    lib.add("NXFEIT/Drops/02 - B.flac", "NXFEIT", cover=pictures[1])
    lib.run("--apply")
    lib.run("--apply", path=a)
    assert not (a.parent / "cover.png").exists()


def test_one_run_is_enough_for_a_track_without_cover(lib, pictures):
    lib.add("Salmo/CVLT/01 - A.flac", "Salmo", cover=pictures[0])
    f = lib.add("Salmo/CVLT/02 - B.flac", "Salmo")
    lib.run("--apply")
    assert tags.read_cover(tags.load(f)) == pictures[0] and (f.parent / "cover.png").exists()
    assert "0 written" in lib.run("--apply")[1]


def test_untagged_file_joins_the_album_around_it(lib, pictures):
    lib.config["reencode"] = "true"
    lib.add("Salmo/folder/01 - A.mp3", "Salmo", cover=pictures[0], ALBUM="CVLT", ALBUMARTIST="Salmo & Noyz")
    lib.add("Salmo/folder/02 - B.wav", "")
    lib.run("--apply")
    new = lib.root / "Salmo/folder/02 - B.flac"
    assert lib.read(new)["ARTIST"] == ["Salmo & Noyz"]
    assert lib.read(new)["ALBUM"] == ["CVLT"] and tags.read_cover(tags.load(new)) == pictures[0]
    assert "0 written" in lib.run("--apply")[1]


def test_one_cover_among_many_loose_singles_is_not_spread(lib, pictures):
    lib.add("NXFEIT/Drops/01 - A.flac", "NXFEIT", cover=pictures[0])
    others = [lib.add(f"NXFEIT/Drops/0{n} - B{n}.flac", "NXFEIT") for n in (2, 3)]
    lib.run("--apply")
    assert not (others[0].parent / "cover.png").exists() and not any(tags.read_cover(tags.load(f)) for f in others)


def test_spelling_in_the_file_wins_over_the_folder(lib):
    a = lib.add("Leroy/X/01 - a.flac", "leroy", ALBUMARTIST="leroy")
    b = lib.add("En_Gma/Rebus/01 - Gaia.flac", "En?Gma", ALBUMARTIST="En?Gma")
    c = lib.add("En_Gma/Rebus/02 - Oltre.flac", "En?Gma", ALBUMARTIST="En?Gma")
    lib.mb["X"] = album(("a", ["Leroy"]))
    lib.mb["Rebus"] = album(("Gaia", ["En_Gma"]), ("Oltre", ["En?gma", "Noia"]))
    lib.run("--apply")
    assert [lib.read(x)["ARTIST"] for x in (a, b, c)] == [["leroy"], ["En?Gma"], ["En?Gma", "Noia"]]


def test_folder_image_fills_a_missing_cover(lib):
    f = lib.add("Salmo/CVLT/01 - A.flac", "Salmo")
    (f.parent / "cover.jpg").write_bytes(JPG)
    lib.run("--apply")
    assert tags.read_cover(tags.load(f)) == JPG


@pytest.mark.parametrize("where", ["write", "audio_md5", "convert"])
def test_failure_leaves_the_file_alone(lib, where):
    lib.config["reencode"] = "true"
    lib.add(f"Salmo/CVLT/01 - A.{'mp3' if where == 'convert' else 'flac'}", "Salmo & Noyz")
    lib.run()
    before = lib.snapshot()
    if where == "audio_md5":
        lib.mp.setattr(encode, "audio_md5", lambda p: str(p))
    else:
        def broken(*_):
            raise OSError("disk full")
        lib.mp.setattr(tags if where == "write" else encode, where, broken)
    code, out = lib.run("--apply")
    assert code == 1 and "failed" in out and lib.snapshot() == before


def test_never_overwrites_another_file(lib):
    lib.add("Salmo/CVLT/1 - A.flac", "Salmo")
    lib.add("Salmo/CVLT/01 - A.flac", "Salmo")
    before = lib.snapshot()
    code, out = lib.run("--apply")
    assert code == 1 and "more than one file" in out and lib.snapshot() == before


def test_moved_and_replaced_files(lib):
    f = lib.add("Salmo/CVLT/01 - A.flac", "Salmo & Noyz")
    lib.run("--apply")
    moved = lib.root / "Salmo/Other/01 - A.flac"
    moved.parent.mkdir()
    f.rename(moved)
    lib.run("--apply")
    archive = Archive(lib.db)
    assert archive.db.execute("select count(*) from track").fetchone()[0] == 1 and "Salmo & Noyz" in archive.by_path(moved)["original_raw"]
    moved.unlink()
    lib.add("Salmo/Other/01 - A.flac", "Salmo & Marracash")
    lib.run("--apply")
    assert lib.read(moved)["ARTIST"] == ["Salmo", "Marracash"]


def test_mode_is_kept_and_no_leftovers(lib):
    f = lib.add("Salmo/CVLT/01 - A - B.flac", "Salmo", TITLE="A / B")
    f.chmod(0o770)
    group = next((g for g in os.getgroups() if g != f.stat().st_gid), None)
    if group is not None:
        os.chown(f, -1, group)
    lib.run("--apply")
    new = f.with_name("01 - A - B.flac")
    assert new.stat().st_mode & 0o777 == 0o770 and (group is None or new.stat().st_gid == group)
    assert [p.name for p in f.parent.iterdir()] == [new.name]


# lookups

def test_service_retries_then_reports_down(monkeypatch):
    calls = []

    def busy(request, timeout):
        calls.append(request)
        raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, io.BytesIO())
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    monkeypatch.setattr(fetch.urllib.request, "urlopen", busy)
    service = fetch.Service(0, tries=4)
    for _ in range(5):
        with pytest.raises(fetch.Unavailable):
            service.get("https://example.org")
    assert len(calls) == 12


def test_match_needs_title_and_length():
    data = album(("Psycho (feat. Rose Villain)", []))
    assert fetch.match_track(data, "Psycho", 2, "9")
    assert not fetch.match_track(data, "Psycho", 60, "1") and not fetch.match_track(data, "Jam session", 1, "1")


def test_ffmpeg_does_not_eat_stdin(samples):
    code = f"import sys; from pathlib import Path; from retagd.encode import audio_md5; audio_md5(Path({str(samples / 'a.opus')!r})); print(sys.stdin.read())"
    assert subprocess.run([sys.executable, "-c", code], input="answer", capture_output=True, text=True).stdout.strip() == "answer"


# spotify

class Web:
    """Answers like Spotify does: a token, a search, an album with a second page of tracks."""

    def __init__(self, monkeypatch, status=200, body=b""):
        self.requests, self.status, self.body = [], status, body
        monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
        monkeypatch.setattr(fetch.urllib.request, "urlopen", self)
        self.client = fetch.Spotify()
        self.client.id, self.client.secret = "my-id", "my-secret"
        monkeypatch.setattr(fetch, "spotify", self.client)

    def __call__(self, request, timeout):
        url = request.full_url
        self.requests.append(url)
        if self.status != 200 and (self.status == 400) == ("api/token" in url):
            raise urllib.error.HTTPError(url, self.status, "", {}, io.BytesIO(self.body))

        def track(n, title, *names):
            return {"name": title, "duration_ms": 1000, "track_number": n, "disc_number": 1, "artists": [{"name": x} for x in names]}
        if "api/token" in url:
            answer = {"access_token": "t0k", "expires_in": 3600}
        else:
            assert request.get_header("Authorization") == "Bearer t0k"
            if "/search" in url:
                answer = {"albums": {"items": [None, {"id": "no", "name": "CVLT", "total_tracks": 2, "artists": [{"name": "Other"}]},
                                               {"id": "yes", "name": "CVLT", "total_tracks": 2, "artists": [{"name": "Salmo"}, {"name": "Noyz Narcos"}]}]}}
            elif "/tracks" in url:
                answer = {"items": [track(2, "CRINGE", "Salmo", "Noyz Narcos")], "next": None}
            else:
                answer = {"id": "yes", "release_date": "2023-11-03", "images": [{"url": "big", "width": 640}, {"url": "small", "width": 64}],
                          "tracks": {"items": [track(1, "ANTHEM", "Salmo", "Noyz Narcos")], "next": "more"}}
        return io.BytesIO(json.dumps(answer).encode())


def test_spotify_album(monkeypatch):
    web = Web(monkeypatch)
    got = fetch.spotify_album("Salmo", "CVLT", 2)
    assert [t["artists"] for t in got["tracks"]] == [["Salmo", "Noyz Narcos"]] * 2
    assert got["cover"] == "big" and got["tracks"][0]["tracktotal"] == 2 and got["date"] == "2023-11-03"
    assert sum("api/token" in u for u in web.requests) == 1 and not any("my-secret" in u for u in web.requests)


@pytest.mark.parametrize("status, body, message", [
    (400, b"", "wrong spotify-client-id"), (403, b"", "access refused"), (429, b'{"error":{"reason":"QUOTA_EXCEEDED"}}', "quota used up")])
def test_spotify_refusals_stop_at_once(monkeypatch, status, body, message):
    web = Web(monkeypatch, status, body)
    with pytest.raises(fetch.Unavailable, match=message):
        fetch.spotify_album("Salmo", "CVLT", 2)
    asked = len(web.requests)
    with pytest.raises(fetch.Unavailable):
        fetch.spotify_album("Salmo", "Flop", 2)
    assert asked <= 2 and len(web.requests) <= asked + 1


def test_spotify_is_used_only_with_access(lib):
    f = lib.add("Salmo/CVLT/01 - ANTHEM.flac", "Noyz Narcos")
    asked = []
    lib.mp.setattr(fetch, "spotify_album", lambda *a: asked.append(a) or album(("ANTHEM", ["Salmo", "Noyz Narcos"])))
    lib.mp.setattr(fetch, "spotify", fetch.Spotify())
    lib.run("--apply")
    assert not asked and lib.read(f)["ARTIST"] == ["Noyz Narcos"]
    lib.config.update({"spotify-client-id": "a", "spotify-client-secret": "b"})
    code, out = lib.run("--apply")
    assert asked and lib.read(f)["ARTIST"] == ["Salmo", "Noyz Narcos"]
    archive = Archive(lib.db)
    assert "b" not in [r["key"] for r in archive.db.execute("select key from lookup")]
