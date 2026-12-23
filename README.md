<pre style="font-family:'Courier New',Courier,monospace;font-size:12px;line-height:1.17;white-space:pre;background-color:#000;color:#fff;padding:8px;margin:0;">
  <span style="color:#AAAAAA">▄▄▄▄▄▄▄▄▄▄    ▄▄▄▄▄▄▄▄▄▄  ▄▄▄▄▄▄▄▄▄▄  ▄▄▄▄▄▄▄▄▄    ▄▄▄▄▄▄▄▄▄▄  ▄▄▄▄▄▄▄▄▄▄  </span>
  <span style="color:#AAAAAA">███▓┌─ ███▓┐ ███▓┌─ ███▓│    ███▓┌── ███▓┌─ ███▓┐ ███▓┌──────┘ ███▓┌─ ███▓┐</span>
  <span style="color:#AAAAAA">████▄▄▄██▀┌┘ ████▄▄  ───┘ ░░ ███▓│░░ ███▓│▄▄████│ ███▓│▓█████│ ███▓│  ████│</span>
  <span style="color:#AAAAAA">███▓┌─ ███▄┐ ███▓┌─┘▄▄▄▄  ▒▒ ███▓│▒▒ ███▓├─ ████│ ███▓├─ ████│ ███▓│  ███▓│</span>
  <span style="color:#AAAAAA">▓███│  ███▓│ ▀███▄▄▄███▓│ ▀▀ ███▓│▀▀ ▓██▓│  ▓██▓│ ▀███▄▄▄███▓│ ▓███▄▄▄█▓┌─┘</span>
  <span style="color:#AAAAAA"> ───┘   ───┘    ────────┘     ───┘    ───┘   ───┘   ─────────┘  ────────┘  </span>
</pre>

## Install

```
uv tool install .
```

Requires `ffmpeg` for re-encoding.

## Config

Create `~/.retagdrc`:

```ini
[DEFAULT]
encoded-by = Your Name
comment = https://github.com/luridamerda/retagd
reencode = true
lossy-target = opus
delete-originals = true
```

| Key                | Default                                 | Description                                           |
|--------------------|-----------------------------------------|-------------------------------------------------------|
| `encoded-by`       | `luridamerda`                           | ENCODED-BY tag value                                  |
| `comment`          | `https://github.com/luridamerda/retagd` | COMMENT tag value                                     |
| `reencode`         | `false`                                 | Enables the re-encoding feature                       |
| `lossy-target`     | `opus`                                  | Target for lossy re-encoding: `opus`, `aac`, or `mp3` |
| `delete-originals` | `true`                                  | Remove source file after successful conversion         |

## Usage

The command works as follow:

```sh
retagd <path>...
```

Some examples can be:

```sh
retagd ~/Music/Artist/Album/ # Target an album
retagd track.flac             # Target a track
retagd ~/Music/              # Target the whole library
```

### Flags

| Flag            | Description                                        |
|-----------------|----------------------------------------------------|
| `--no-rename`   | Don't rename files to `{track} - {title}.ext`       |
| `--no-fetch`    | Don't look up missing tags from MusicBrainz/Deezer |
| `--no-reencode` | Don't re-encode even if `reencode = true` in config |
| `--workers N`   | Thread count (default: number of CPUs)             |

## Re-encoding

When `reencode = true`, re-econding works as follows:

- **Lossless** (ALAC, WAV, APE, WavPack) files are encoded to **FLAC**;
- **Lossy** (MP3, AAC, OGG Vorbis) are encoded to the target format (default: Opus);

> [!NOTE]
> The bitrates are preserved

## License

[MIT](LICENSE)
