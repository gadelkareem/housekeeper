# housekeeper

Housekeeper is a Python tool that keeps a NAS media library tidy and in sync with the apps that manage it. It sorts and renames downloads, cleans junk, removes duplicates and low-quality copies, and keeps **Radarr** and **Sonarr** in step with what you have already watched in **Jellyfin**.

It is meant to run unattended on the NAS (for example from a scheduled wrapper script), but every command also works from a Mac against a mounted share.

## What it manages

| Area | What housekeeper does |
|---|---|
| **Library files** | Sorts unsorted downloads into the movies, series, documentaries and arabic folders, flattens nested folders, merges folders that differ only by letter case, deletes empty dirs and tiny files. |
| **Radarr** | Unmonitors every movie that has been played in Jellyfin so it is not searched or upgraded again. |
| **Sonarr** | Unmonitors every episode that has been played in Jellyfin. |
| **Jellyfin** | Reads played movies and episodes (the source of truth for "watched"), and rewrites paths inside `.nfo` files so Jellyfin finds artwork over SMB. |
| **Metadata** | Identifies titles through TMDb and IMDb, builds `Title (Year)` folder names and writes the info used for sorting. |
| **Quality** | Ranks multiple copies of the same title or episode. The best is kept, the next two go to `extras/`, the rest are deleted. |
| **Trailers** | Moves stray trailer files into a `trailers/` folder next to the media. |
| **Audio** | Sets an English audio track as the default in video files when one is available (`ffprobe`, `mkvpropedit`/`ffmpeg`). |
| **Seeding** | Moves finished downloads from a pre-seeding folder to the seeding folder once the transfer is complete. |
| **Trakt** (legacy) | Optional watched-history source via `TraktClient`. Unmonitoring now uses Jellyfin instead. |

## Commands

```
./cli.py [--debug] [--dry-run] <command>
```

| Command | What it does |
|---|---|
| `sort` | Classify and move files from the unsorted dirs into the library. |
| `clean` | The full housekeeping pass: move pre-seeded downloads, flatten dirs, delete junk, **unmonitor played media in Radarr and Sonarr**, move trailers, fix Jellyfin NFO paths. Between 07:00 and 10:59 it also merges case duplicates and deletes low-quality copies. |
| `fix_audio` | Make English the default audio track. |
| `move` | Move watched media (currently disabled in the code). |
| `test` | Run only the Jellyfin to Radarr/Sonarr unmonitor step. |

`--dry-run` logs what would change without unmonitoring or deleting. Only one instance runs at a time (lock file).

## How unmonitoring works

1. Jellyfin is queried for items marked played, for all users or only those listed under `jellyfin.users`.
2. **Movies** are matched to Radarr by TMDb id, then IMDb id, then title and year. Matches are unmonitored in one batch.
3. **Episodes** are matched to Sonarr series by TVDB, IMDb or TMDb id, then title and year, and matched to episodes by season and number. Played episodes are unmonitored in batches.

Items that are already unmonitored are left alone.

## Setup

1. Create the conda environment (don't use venv): `conda env create -f environment.yml && conda activate housekeeping`
2. Copy `example.config.yaml` to `config.yaml` and fill it in. `config.yaml` is git-ignored because it holds API keys.
3. Run `./cli.py --dry-run --debug clean` and read the log before the first real run.

### Configuration

Top-level settings apply everywhere. The `mac` and `nas` sections override them, chosen by the `ENV` variable (default `nas`).

```yaml
tmdb_api_key: ...
dry_run: false
jellyfin:
  url: http://jellyfin:8096
  api_key: ...        # Jellyfin Dashboard > API Keys
  users: [alice]      # optional, default: all users
radarr:
  url: http://radarr:7878
  api_key: ...
sonarr:
  url: http://sonarr:8989
  api_key: ...
nas:
  media_dirs: {series: ..., movies: ..., documentaries: ..., unsorted: ..., arabic: ..., seeding: ...}
  unsorted_media_dirs: [...]
  deleted_media_dir: ...
  jellyfin_nfo_fix: {text_replacements: [{replace_text: ..., replace_with_text: ...}]}
```

See `example.config.yaml` for every option, including the optional `trakt`, `plex` and `imdb` sections.

### Scheduling

Write a small wrapper script that runs `sort` then `clean` and appends the output to a log file, then schedule it from the NAS task scheduler or cron. A `run.sh` in the repository root is git-ignored for this purpose, so it can hold your own paths.

## Requirements

Python 3, the packages in `requirements.txt`, reachable Radarr, Sonarr and Jellyfin servers, and `ffmpeg`/`ffprobe` (plus `mkvtoolnix` for MKV) for the audio fix.

## License

Apache-2.0
