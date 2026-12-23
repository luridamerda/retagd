from __future__ import annotations

import json
import subprocess
from pathlib import Path


LOSSLESS_CODECS = frozenset({"alac", "ape", "wavpack", "wav", "pcm_s16le", "pcm_s24le", "pcm_s32le", "tta", "dsd_lsbf", "dsd_msbf"})
LOSSY_CODECS = frozenset({"mp3", "aac", "vorbis", "opus"})

_TARGET_MAP = {
    "opus": ("libopus", ".opus"),
    "aac": ("aac", ".m4a"),
    "mp3": ("libmp3lame", ".mp3"),
}

_CODEC_TO_TARGET = {
    "mp3": "mp3",
    "aac": "aac",
    "vorbis": "opus",
    "opus": "opus",
}


def _probe(filepath: Path) -> dict | None:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-select_streams", "a:0", str(filepath)],
            capture_output=True, text=True, timeout=30,
        )
        data = json.loads(r.stdout)
        streams = data.get("streams", [])
        return streams[0] if streams else None
    except Exception:
        return None


def reencode(filepath: Path, lossy_target: str = "opus") -> Path:
    info = _probe(filepath)
    if not info:
        return filepath

    codec = info.get("codec_name", "")
    bitrate = int(info.get("bit_rate", 0) or 0)

    if codec == "flac":
        return filepath

    if codec in LOSSLESS_CODECS:
        return _to_flac(filepath)

    if codec in LOSSY_CODECS:
        source_target = _CODEC_TO_TARGET.get(codec, "")
        if source_target == lossy_target:
            return filepath
        return _to_lossy(filepath, lossy_target, bitrate)

    return filepath


def _to_flac(filepath: Path) -> Path:
    out = filepath.with_suffix(".flac")
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(filepath), "-c:a", "flac", "-loglevel", "error", str(out)],
        check=True, timeout=600,
    )
    return out


def _to_lossy(filepath: Path, target: str, bitrate: int) -> Path:
    encoder, ext = _TARGET_MAP[target]
    out = filepath.with_suffix(ext)
    bitrate = max(bitrate, 64000)
    cmd = ["ffmpeg", "-y", "-i", str(filepath), "-c:a", encoder, "-b:a", str(bitrate), "-loglevel", "error"]
    if target == "opus":
        cmd += ["-vbr", "on"]
    cmd.append(str(out))
    subprocess.run(cmd, check=True, timeout=600)
    return out
