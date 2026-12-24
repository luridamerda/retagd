from __future__ import annotations

import json
import subprocess
from pathlib import Path

LOSSLESS = {"alac", "ape", "wavpack", "tta", "dsd_lsbf", "dsd_msbf"}
_TARGETS = {"opus": ("libopus", ".opus"), "aac": ("aac", ".m4a"), "mp3": ("libmp3lame", ".mp3")}


def _run(*args: str, timeout: int = 900) -> str:
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise ValueError(f"{args[0]}: {result.stderr.strip()[-200:] or 'failed'}")
    return result.stdout


def audio_md5(path: Path) -> str:
    """Hash of the audio stream alone, so it doesn't change when tags do."""
    return _run("ffmpeg", "-v", "error", "-i", f"file:{path}", "-map", "0:a:0", "-c", "copy", "-f", "md5", "-").strip()


def conversion(path: Path, lossy: str) -> tuple[str, list[str]] | None:
    """(new suffix, ffmpeg options), or None when the file is fine as it is."""
    if path.suffix.lower() == ".flac":
        return None
    info = json.loads(_run("ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
                           "-select_streams", "a:0", f"file:{path}", timeout=60))
    if not info.get("streams"):
        raise ValueError("no audio stream")
    stream = info["streams"][0]
    codec = stream.get("codec_name", "")
    if codec in LOSSLESS or codec.startswith("pcm_"):
        return ".flac", ["-c:a", "flac"]
    if codec not in ("mp3", "aac", "vorbis", "opus") or codec == lossy:
        return None
    encoder, suffix = _TARGETS[lossy]
    rate = int(stream.get("bit_rate") or info["format"].get("bit_rate") or 192000)
    limit = {"opus": 510000, "aac": 512000, "mp3": 320000}[lossy]
    return suffix, ["-c:a", encoder, "-b:a", str(min(max(rate, 64000), limit))]


def convert(source: Path, target: Path, options: list[str]) -> None:
    _run("ffmpeg", "-y", "-v", "error", "-i", f"file:{source}", "-map", "0:a:0", "-map_metadata", "-1", *options, f"file:{target}")


def png(image: bytes) -> bytes:
    if image.startswith(b"\x89PNG"):
        return image
    result = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"],
                            input=image, capture_output=True, timeout=60)
    if result.returncode or not result.stdout.startswith(b"\x89PNG"):
        raise ValueError("the cover can't be converted to png")
    return result.stdout
