from __future__ import annotations

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from retagd.config import load_config
from collections import defaultdict

from retagd.tagger import tag_file, extract_cover, read_artist, _primary_artist
from retagd.encode import reencode


EXTENSIONS = frozenset({".flac", ".mp3", ".ogg", ".opus", ".m4a", ".wav", ".ape", ".wv"})

_DEFAULT_COMMENT = "https://github.com/luridamerda/retagd"


def _collect_files(paths: list[Path]) -> list[Path]:
    files = []
    for p in paths:
        if p.is_file() and p.suffix.lower() in EXTENSIONS:
            files.append(p)
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and f.suffix.lower() in EXTENSIONS:
                    files.append(f)
    return files


def main() -> None:
    p = argparse.ArgumentParser(prog="retagd", description="tag, rename and re-encode audio files")
    p.add_argument("paths", nargs="+", type=Path, help="files or directories to process")
    p.add_argument("--no-rename", action="store_true", help="skip renaming")
    p.add_argument("--no-fetch", action="store_true", help="skip online tag lookup")
    p.add_argument("--no-reencode", action="store_true", help="skip re-encoding")
    p.add_argument("--cover", type=Path, help="image to use as cover when no other is found")
    p.add_argument("--workers", type=int, default=os.cpu_count(), help="number of threads")
    args = p.parse_args()

    config = load_config()
    encoded_by = config.get("encoded-by")
    if not encoded_by:
        print("encoded-by is not set, add it to ~/.retagdrc", file=sys.stderr)
        sys.exit(1)

    comment = config.get("comment", _DEFAULT_COMMENT)
    do_reencode = config.get("reencode", "false").lower() in ("true", "yes", "1") and not args.no_reencode
    lossy_target = config.get("lossy-target", "opus")
    delete_originals = config.get("delete-originals", "true").lower() in ("true", "yes", "1")

    fallback_cover = args.cover.read_bytes() if args.cover else None

    files = _collect_files(args.paths)
    if not files:
        print("nothing to do, no audio files found", file=sys.stderr)
        sys.exit(1)

    albums: dict[Path, list[Path]] = defaultdict(list)
    for f in files:
        albums[f.parent].append(f)

    album_artists: dict[Path, str] = {}
    for album_dir, album_files in albums.items():
        primaries = set()
        for f in album_files:
            artist = read_artist(f)
            if artist:
                primaries.add(_primary_artist(artist))
        if len(primaries) == 1:
            album_artists[album_dir] = primaries.pop()
        elif primaries:
            album_artists[album_dir] = "Various Artists"

    def process(f: Path) -> tuple[Path, Path | None, str | None]:
        try:
            original = f
            source_cover = None
            if do_reencode:
                source_cover = extract_cover(f)
                f = reencode(f, lossy_target)
                if f != original and delete_originals:
                    original.unlink()
            aa = album_artists.get(original.parent)
            new = tag_file(f, encoded_by, comment, rename=not args.no_rename, fetch=not args.no_fetch, source_cover=source_cover, fallback_cover=fallback_cover, album_artist=aa)
            return original, new, None
        except Exception as e:
            return f, None, str(e)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(process, f): f for f in files}
        for fut in as_completed(futures):
            orig, new, err = fut.result()
            if err:
                print(f"  failed {orig.name}: {err}", file=sys.stderr)
            elif new is None:
                print(f"  skip {orig.name}")
            else:
                print(f"  done {new.name}")
