from __future__ import annotations

import argparse
import os
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn, TimeRemainingColumn

from retagd import fetch
from retagd.archive import DEFAULT, Archive
from retagd.config import load_config
from retagd.plan import Options, Track, apply, collect, extract_cover, folders_without_cover, group, plan_album, scan, undo

_COMMENT = "https://github.com/luridamerda/retagd"
console = Console(highlight=False)


def _yes(value: str) -> bool:
    return value.strip().lower() in ("true", "yes", "1", "on")


def _progress() -> Progress:
    return Progress(TextColumn("[bold]{task.description}"), BarColumn(), MofNCompleteColumn(), TimeRemainingColumn(), console=console)


def _parallel(title: str, items: list, work, workers: int) -> tuple[list, list[tuple]]:
    done, errors = [], []
    with _progress() as bar, ThreadPoolExecutor(workers) as pool:
        task = bar.add_task(title, total=len(items))
        jobs = {pool.submit(work, item): item for item in items}
        for job in as_completed(jobs):
            try:
                done.append(job.result())
            except Exception as e:
                errors.append((jobs[job], e))
            bar.advance(task)
    return done, errors


def _show(values: list[str] | None) -> str:
    return escape(", ".join(values)) if values else "[dim]none[/]"


def _where(track: Track, library: Path | None) -> str:
    folder = track.path.parent
    return str(folder.relative_to(library) if library and folder.is_relative_to(library) else folder)


def _report(tracks: list[Track], library: Path | None) -> None:
    folder = None
    for track in (t for t in tracks if t.changed):
        if track.path.parent != folder:
            folder = track.path.parent
            console.print(f"\n[bold]{escape(_where(track, library))}[/]")
        console.print(f"  {escape(track.path.name)}")
        if track.name != track.path.name:
            console.print(f"    name: [green]{escape(track.name)}[/]")
        for name in dict.fromkeys([*track.target, *track.current]):
            old, new = track.current.get(name), track.target.get(name)
            if old != new:
                console.print(f"    {name.lower()}: [red]{_show(old)}[/] -> [green]{_show(new)}[/]")
        if track.removed:
            console.print(f"    other tags: [red]{_show(track.removed)}[/] -> removed")
        if track.new_cover != track.cover or track.cover_url:
            console.print("    cover: [green]new[/]")
        if track.conversion:
            console.print(f"    convert to [green]{track.conversion[0][1:]}[/]")


def _doubts(tracks: list[Track]) -> list[Track]:
    return [t for t in tracks if t.choice and t.choice.proposal]


def _review(tracks: list[Track], archive: Archive, library: Path | None) -> None:
    doubts = _doubts(tracks)
    console.print(f"{len(doubts)} to check. [bold]a[/] accept, [bold]k[/] keep, [bold]s[/] skip, [bold]q[/] quit, "
                  "or type the artists separated by ;")
    for n, track in enumerate(doubts, 1):
        console.print(f"\n[dim]{n}/{len(doubts)}[/] [bold]{escape(_where(track, library))}[/] / {escape(track.path.name)}")
        console.print(f"  now:      {_show(track.choice.artists)}\n  proposed: [green]{_show(track.choice.proposal)}[/]")
        console.print(f"  [dim]{escape(track.choice.reason)}[/]")
        try:
            answer = input("  > ").strip()
        except EOFError:
            return
        if answer == "q":
            return
        if answer in ("", "s"):
            continue
        chosen = {"a": track.choice.proposal, "k": track.choice.artists}.get(answer) or [x.strip() for x in answer.split(";") if x.strip()]
        archive.update(track.id, artists=chosen)


def main() -> None:
    p = argparse.ArgumentParser(prog="retagd", description="tag, rename and re-encode audio files. shows the changes, writes only with --apply")
    p.add_argument("paths", nargs="+", type=Path, help="files or directories")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write the changes")
    mode.add_argument("--review", action="store_true", help="decide the artists retagd is not sure about")
    mode.add_argument("--undo", action="store_true", help="put back the tags and names from before retagd")
    p.add_argument("--library", type=Path, help="root of the library, laid out as artist/album/songs")
    p.add_argument("--no-rename", action="store_true", help="don't rename files")
    p.add_argument("--no-fetch", action="store_true", help="don't look anything up online")
    p.add_argument("--no-reencode", action="store_true", help="don't re-encode")
    p.add_argument("--cover", type=Path, help="image to use when no other cover is found")
    p.add_argument("--archive", type=Path, default=DEFAULT, help="where the original tags are kept")
    p.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1), help="number of threads")
    args = p.parse_args()

    config = load_config()
    library = args.library or (Path(config["library"]) if config.get("library") else None)
    library = library.expanduser().absolute() if library else None
    options = Options(
        encoded_by=config.get("encoded-by", ""), comment=config.get("comment", _COMMENT), library=library,
        rename=not args.no_rename, online=not args.no_fetch,
        reencode=_yes(config.get("reencode", "false")) and not args.no_reencode, lossy=config.get("lossy-target", "opus"),
        delete_originals=_yes(config.get("delete-originals", "true")), cover=args.cover.read_bytes() if args.cover else None,
        keep_others=config.get("other-tags", "remove") != "remove", extract_cover=_yes(config.get("extract-cover", "true")))
    if not options.encoded_by:
        sys.exit("encoded-by is not set, add it to ~/.retagdrc")
    if options.lossy not in ("opus", "aac", "mp3"):
        sys.exit("lossy-target must be opus, aac or mp3")
    if config.get("other-tags", "remove") not in ("keep", "remove"):
        sys.exit("other-tags must be keep or remove")
    fetch.spotify.id, fetch.spotify.secret = config.get("spotify-client-id", ""), config.get("spotify-client-secret", "")
    if library and not library.is_dir():
        sys.exit(f"library {library} is not a directory")

    files = collect(args.paths)
    if not files:
        sys.exit("nothing to do, no audio files found")
    archive, lock = Archive(args.archive.expanduser()), threading.Lock()

    if args.undo:
        done, errors = _parallel("restoring", files, lambda f: undo(f, archive, lock), args.workers)
        for path, error in errors:
            console.print(f"[red]failed[/] {escape(str(path))}: {escape(str(error))}")
        console.print(f"{sum(done)} restored, {len(done) - sum(done)} never touched, {len(errors)} failed")
        sys.exit(bool(errors))

    if not library:
        console.print("[yellow]library is not set, so album artists come from the tags and not from the folders[/]")
    tracks, errors = _parallel("reading", files, lambda f: scan(f, archive, lock, options), args.workers)
    tracks.sort(key=lambda t: t.path)
    notes: set[str] = set()
    with _progress() as bar:
        for album in bar.track(group(tracks), description="looking up"):
            plan_album(album, archive, options, notes)

    goals = Counter(t.path.with_name(t.name) for t in tracks)
    clash = [t for t in tracks if goals[t.path.with_name(t.name)] > 1]
    for track in clash:
        errors.append((track.path, ValueError(f"more than one file would be called {track.name}")))
    todo = [t for t in tracks if t.changed and t not in clash]

    if args.review:
        _review(tracks, archive, library)
        return
    bare = folders_without_cover(tracks) if options.extract_cover else {}
    saved = 0
    if args.apply:
        done, failed = _parallel("writing", todo, lambda t: apply(t, archive, lock, options), args.workers)
        errors += [(track.path, error) for track, error in failed]
        for folder, inside in bare.items():
            try:
                saved += extract_cover(folder, inside)
            except Exception as e:
                errors.append((folder / "cover.png", e))
    else:
        _report([t for t in tracks if t not in clash], library)
        for folder in bare:
            console.print(f"\n[bold]{escape(str(folder))}[/]\n  save the cover as [green]cover.png[/]")

    for path, error in errors:
        console.print(f"[red]failed[/] {escape(str(path))}: {escape(str(error))}")
    for note in sorted(notes):
        console.print(f"[yellow]{escape(note)}[/]")
    doubts = len(_doubts(tracks))
    if doubts:
        console.print(f"[yellow]{doubts} files have uncertain artists, decide with --review[/]")
    verb = f"{len(done)} written" if args.apply else f"{len(todo)} to change, nothing written"
    console.print(f"[bold]{verb}[/], {len(tracks) - len(todo) - len(clash)} already fine, {len(errors)} failed")
    if bare:
        console.print(f"{saved} covers saved as cover.png" if args.apply else f"{len(bare)} covers to save as cover.png")
    if (todo or bare) and not args.apply:
        console.print("run again with --apply to write")
    sys.exit(bool(errors))
