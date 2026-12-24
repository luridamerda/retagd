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

Requires `ffmpeg`.

## Config

Create `~/.retagdrc`:

```ini
[DEFAULT]
encoded-by = Your Name
library = /srv/music
comment = https://github.com/luridamerda/retagd
reencode = true
lossy-target = opus
delete-originals = true
```

| Key                | Default                                 | Description                                           |
|--------------------|-----------------------------------------|-------------------------------------------------------|
| `encoded-by`       | none, required                          | ENCODED-BY tag value                                  |
| `library`          | none                                    | Root of the library, laid out as `artist/album/songs` |
| `comment`          | `https://github.com/luridamerda/retagd` | COMMENT tag value                                     |
| `reencode`         | `false`                                 | Enables the re-encoding feature                       |
| `lossy-target`     | `opus`                                  | Target for lossy re-encoding: `opus`, `aac`, or `mp3` |
| `delete-originals` | `true`                                  | Remove source file after successful conversion         |
| `extract-cover`    | `true`                                  | Save the cover as `cover.png` if the folder has none  |
| `other-tags`       | `remove`                                | `keep` leaves tags retagd doesn't manage, like ISRC   |
| `spotify-client-id` | none                                   | Enables Spotify, together with the secret             |
| `spotify-client-secret` | none                               | Keep it private: `chmod 600 ~/.retagdrc`              |

To use Spotify, create an app on [developer.spotify.com](https://developer.spotify.com/dashboard) and copy its id and secret. The owner of the app needs Spotify Premium.

## Usage

```sh
retagd ~/Music/           # Show what would change, write nothing
retagd --review ~/Music/  # Decide the artists retagd is not sure about
retagd --apply ~/Music/   # Write the changes
retagd --undo ~/Music/    # Put back the tags and names from before retagd
```

Paths can be a track, an album or the whole library. Files that are already fine are skipped, so it can be run again at any time.

### Flags

| Flag             | Description                                          |
|------------------|------------------------------------------------------|
| `--library PATH` | Same as `library` in the config                      |
| `--no-rename`    | Don't rename files to `{track} - {title}.ext`        |
| `--no-fetch`     | Don't look anything up online                        |
| `--no-reencode`  | Don't re-encode even if `reencode = true` in config  |
| `--cover IMAGE`  | Cover to use when no other is found                  |
| `--archive FILE` | Where the original tags are kept                     |
| `--workers N`    | Thread count (default: number of CPUs, 4 at most)    |

## How it works

- **Album artist** is never changed when the file has one. A missing one is taken from the rest of the album, or else from the artist folder.
- **Artists** come from MusicBrainz, then Spotify if configured, then Deezer, then the file. Online results need the same album, title and length, and can only add artists: when they would drop or replace one, the file keeps its own and shows up in `--review`. The same goes for a source that credits the same artists on every track.
- **Title, album, date, genre, label, track and disc numbers** come from the file, online data only fills the missing ones. Any other tag is removed, unless `other-tags = keep`.
- **Cover** is the one in the file, also after a conversion. If there is none it comes from the folder, or else from the web.
- **Original tags** are saved in `~/.local/share/retagd/archive.db` before the first change, and every run starts from them. Tags edited with other programs are picked up and win.
- **Writing** happens on a copy, which replaces the file only after its tags and audio have been checked.

## Re-encoding

When `reencode = true`, re-econding works as follows:

- **Lossless** (ALAC, WAV, APE, WavPack) files are encoded to **FLAC**;
- **Lossy** (MP3, AAC, OGG Vorbis) are encoded to the target format (default: Opus);

> [!NOTE]
> The bitrates are preserved. `--undo` restores tags and names, not the original format

## License

[MIT](LICENSE)
