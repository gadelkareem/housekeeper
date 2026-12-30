# housekeeper

Housekeeper is a Python tool that keeps a NAS media library tidy and in sync with the apps that manage it. It sorts and renames downloads, cleans junk, removes duplicates and low-quality copies, and keeps **Radarr** and **Sonarr** in step with what you have already watched in **Jellyfin** (or a compatible server).

It is meant to run unattended on the NAS (for example from a scheduled wrapper script), but every command also works from a Mac against a mounted share.

## What it manages

| Area | What housekeeper does |
|---|---|
| **Library files** | Sorts unsorted downloads into the movies, series, documentaries and arabic folders, flattens nested folders, merges folders that differ only by letter case, deletes empty dirs and tiny files. |
| **Torrent client** | Asks the torrent client (qBittorrent-compatible API, e.g. Hydranos) which downloads are 100 % finished. Unfinished downloads are never touched. If the client cannot be reached, the seeding folder is skipped for that run. |
| **Radarr** | Unmonitors every movie that has been played in Jellyfin so it is not searched or upgraded again. |
| **Sonarr** | Unmonitors every episode that has been played in Jellyfin. |
| **Jellyfin** (or a compatible server) | Reads played movies and episodes (the source of truth for "watched"). Movies you finished and then deleted lose their played flag, so finished titles from the server activity log are matched to Radarr by title as well. Optionally, Jellyfin only: rewrites paths inside `.nfo` files so artwork is found over SMB. |
| **Metadata** | Identifies titles through TMDb, builds `Title (Year)` folder names and writes the info used for sorting. |
| **Quality** | Ranks multiple copies of the same title or episode. The best is kept, the next two go to `extras/`, the rest are deleted. |
| **Trailers** | Moves stray trailer files into a `trailers/` folder next to the media. |
| **Audio** | Sets an English audio track as the default in video files when one is available (`ffprobe`, `mkvpropedit`/`ffmpeg`). |
| **Seeding** | Finished torrents in the seeding folder are **hardlinked** into the library, never moved, so they keep seeding. Each file is linked once (remembered in the cache). `clean` and flattening never touch the seeding or unfinished-downloads folders. |
| **System folders** | `@eaDir`, `#recycle`, `@Recycle`, `@tmp`, `.DS_Store` and `Thumbs.db` are skipped everywhere. `#recycle` can still be the `deleted_media_dir` target. |

## Commands

```
./cli.py [--debug] [--dry-run] <command> [--dry-run]
```

| Command | What it does |
|---|---|
| `sort` | Classify and move files from the unsorted dirs into the library. |
| `clean` | The full housekeeping pass: flatten dirs, delete junk, **unmonitor played media in Radarr and Sonarr**, move trailers, and (Jellyfin only, optional) fix NFO paths. Between 07:00 and 10:59 it also merges case duplicates and deletes low-quality copies. |
| `repair-seeding` | List torrent files that are missing from the seeding folder but exist in the library. With `--apply`, finished files are hardlinked back and unfinished ones are moved back. Run it on the machine that holds the files, then recheck the torrents in the client. |
| `fix-audio` | Make English the default audio track in MKV, MP4, M4V and MOV files. Nothing is re-encoded. Files still shared with the seeding folder (hardlinks) are skipped, because an edit would break the torrent; they are fixed on a later run once the torrent is gone. Add one or more library folders or files to check only those: `fix-audio /path/to/series/Show`. Each file is checked once: size and modification time are kept in `.audio_state.sqlite` (git-ignored), and `--recheck` ignores it. Only one run at a time; `clean` starts it in the background (output in `audio-fix.log`) unless `audio_fix_background: false`. |

`--dry-run` (before or after the command) logs what would change without moving, linking, unmonitoring or deleting. Only one instance runs at a time (lock file).

At start-up every configured directory is checked. If one is missing the run stops with an error and nothing is created, so a typo in `config.yaml` cannot send files to a new folder.

## Torrent downloads

The torrent client should keep unfinished downloads out of the seeding folder, for example by saving each category to `downloading/<category>` and moving it to `seeding/<category>` when complete. housekeeper still checks every file in the seeding folder against the client:

- a file belonging to a torrent below 100 % (`progress` and `amount_left`; `state` is not trusted) is skipped;
- a file belonging to no torrent is skipped unless `torrent_client.unknown_items: allow`;
- a finished file is hardlinked into the library (same volume required; it is never copied or moved);
- `downloading_dir` is never read, and the run refuses to sort it.

## How unmonitoring works

1. Jellyfin (or a compatible server) is queried, 500 items per request, for items marked played, for all users or only those listed under `jellyfin.users`.
2. **Movies** are matched to Radarr by TMDb id, then IMDb id, then title and year. Matches are unmonitored in one batch.
3. **Episodes** are matched to Sonarr series by TVDB, IMDb or TMDb id, then title and year, and matched to episodes by season and number. Played episodes are unmonitored in batches.

Items that are already unmonitored are left alone.

## Setup

1. Create the conda environment (don't use venv): `conda env create -f environment.yml && conda activate housekeeping`
2. Copy `example.config.yaml` to `config.yaml` and fill it in. `config.yaml` is git-ignored because it holds API keys.
3. Put the torrent client secret in `config.yaml` or in `HOUSEKEEPER_TORRENT_PASSWORD`.
4. Run `./cli.py --dry-run --debug sort` and `./cli.py --dry-run --debug clean` and read the log before the first real run.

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
torrent_client:
  url: http://torrent-client:8080
  username: ...
  password: ""        # or HOUSEKEEPER_TORRENT_PASSWORD
nas:
  media_dirs: {series: ..., movies: ..., documentaries: ..., unsorted: ..., arabic: ..., seeding: ...}
  seeding_dir: ...       # finished torrents
  downloading_dir: ...   # unfinished torrents, never read
  unsorted_media_dirs: [...]
  deleted_media_dir: ...
  # optional, Jellyfin only:
  # jellyfin_nfo_fix: {text_replacements: [{replace_text: ..., replace_with_text: ...}]}
```

See `example.config.yaml` for every option.

### Scheduling

Write a small wrapper script that runs `sort` then `clean` and appends the output to a log file, then schedule it from the NAS task scheduler or cron. A `run.sh` in the repository root is git-ignored for this purpose, so it can hold your own paths.

## Requirements

Python 3, the packages in `requirements.txt`, reachable Radarr, Sonarr and Jellyfin servers, and `ffmpeg`/`ffprobe` (plus `mkvtoolnix` for MKV) for the audio fix.

## License

Apache-2.0
