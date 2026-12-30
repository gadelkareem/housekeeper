#!/usr/bin/env python3
"""
Makes English the default audio track of library videos, when there is one.

Only the "default" flag changes, audio and video are never re-encoded:
- MKV: mkvpropedit edits the header in place (seconds);
- MP4/M4V/MOV: ffmpeg writes a copy, which is checked before it replaces the file;
- other formats cannot store the flag and are left alone.

A file shared with the seeding folder (hardlink) is skipped: any edit would break
the torrent. It is fixed on a later run, once the torrent and its copy are gone.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from typing import Dict, List, Optional

from filelock import FileLock, Timeout

from .audio_state import AudioState
from .config import config
from .logger import Logger
from .threaded import Threaded
from .utils import Utils

MKV_EXT = (".mkv",)
MP4_EXT = (".mp4", ".m4v", ".mov")
ENGLISH_CODES = ("eng", "en", "english")
# Whole words only: "Bengali" also contains "eng"
ENGLISH_TITLE = re.compile(r"\b(english|eng)\b", re.IGNORECASE)
# Tracks nobody wants as the default
EXTRA_TITLE = re.compile(r"comment|descripti|described|isolated|karaoke", re.IGNORECASE)


# Synology keeps ffmpeg outside PATH, under versioned names; newest first
EXTRA_TOOL_GLOBS = {
    "ffprobe": ["/volume*/@appstore/ffmpeg*/bin/ffprobe", "/usr/local/bin/ffprobe*"],
    "ffmpeg": ["/volume*/@appstore/ffmpeg*/bin/ffmpeg", "/usr/local/bin/ffmpeg*"],
    "mkvpropedit": ["/volume*/@appstore/*/bin/mkvpropedit", "/usr/local/bin/mkvpropedit*"],
}


def find_tool(name: str) -> Optional[str]:
    """Path of a tool: PATH first, then env var HOUSEKEEPER_<NAME>, then the Synology locations."""
    override = os.environ.get(f"HOUSEKEEPER_{name.upper()}")
    if override:
        return override if os.access(override, os.X_OK) else None
    found = shutil.which(name)
    if found:
        return found
    for pattern in EXTRA_TOOL_GLOBS.get(name, []):
        # Versioned folders sort as text: ffmpeg8 after ffmpeg7, good enough
        for cand in sorted(glob.glob(pattern), reverse=True):
            if os.path.isfile(cand) and os.access(cand, os.X_OK) and not cand.endswith(".xsd"):
                return cand
    return None


DOCKER_IMAGE = "housekeeper-mkvtoolnix"
DOCKER_NAME = "housekeeper-mkvtoolnix"


class MkvDocker:
    """mkvpropedit inside a throwaway container, for hosts without mkvtoolnix (Synology).
    Started before the run, stopped after it. Directories are mounted at the same
    path, so file paths mean the same inside and outside."""

    def __init__(self, docker: str, dirs: List[str]):
        self.docker = docker
        self.dirs = sorted({os.path.realpath(d) for d in dirs if os.path.isdir(d)})

    def _run(self, args: List[str], **kw):
        return subprocess.run([self.docker] + args, capture_output=True, text=True, **kw)

    def start(self) -> None:
        self._run(["rm", "-f", DOCKER_NAME])  # leftover from a crashed run
        if self._run(["image", "inspect", DOCKER_IMAGE]).returncode != 0:
            try:
                r = self._run(["build", "-t", DOCKER_IMAGE, "-"], timeout=180,
                              input="FROM alpine:3.21\nRUN apk add --no-cache mkvtoolnix\n")
            except subprocess.TimeoutExpired:
                raise RuntimeError(
                    f"docker build timed out. Build or tag the image by hand: {DOCKER_IMAGE}")
            if r.returncode != 0:
                raise RuntimeError(f"docker build failed: {(r.stdout + r.stderr).strip()[-300:]}")
        mounts = [x for d in self.dirs for x in ("-v", f"{d}:{d}")]
        r = self._run(["run", "-d", "--rm", "--name", DOCKER_NAME] + mounts
                      + [DOCKER_IMAGE, "sleep", "infinity"], timeout=120)
        if r.returncode != 0:
            raise RuntimeError(f"docker run failed: {r.stderr.strip()[-300:]}")

    def stop(self) -> None:
        self._run(["stop", "-t", "2", DOCKER_NAME], timeout=60)  # --rm removes it

    def command(self) -> List[str]:
        return [self.docker, "exec", DOCKER_NAME, "mkvpropedit"]


def _lock() -> FileLock:
    """One audio fix at a time, whoever started it."""
    return FileLock(os.path.join(config.root_path, ".audio_fix.lock"), timeout=0)


def start_in_background() -> None:
    """Start `fix-audio` as its own detached process. Does nothing if one is running."""
    log = Logger(__name__)
    if not config.config.get("audio_fix_background", True):
        return
    if config.dry_run:
        log.info("Dry run: would start the audio fix in the background")
        return
    probe = _lock()
    try:
        probe.acquire()
    except Timeout:
        log.info("Audio fix is already running, not starting another")
        return
    probe.release()
    out_path = os.path.join(config.root_path, "audio-fix.log")
    if os.path.exists(out_path) and os.path.getsize(out_path) > 5_000_000:
        os.replace(out_path, out_path + ".1")
    env = dict(os.environ, HOUSEKEEPER_BACKGROUND="1")
    with open(out_path, "a") as out:
        subprocess.Popen(
            [sys.executable, os.path.join(config.root_path, "cli.py"), "fix-audio"],
            cwd=config.root_path, env=env, stdin=subprocess.DEVNULL,
            stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
        )
    log.info(f"Audio fix started in the background, output in {out_path}")


class AudioManager:
    """Manages audio tracks in video files, ensuring English is the default when available."""

    def __init__(self, dirs: List[str], recheck: bool = False):
        self.dirs = dirs
        self.recheck = recheck  # ignore the record of checked files
        self.state = None
        self.already = 0
        self.log = Logger(__name__)
        self.threaded = Threaded(3)
        self.fixed = []
        self.seeding = []
        self.seeding_ids = set()
        self.errors = []
        self.mkv_docker = None

    def scan_and_fix_audio_tracks(self) -> bool:
        """Scan all video files and fix audio tracks where needed."""
        if config.dry_run:
            return self._scan_and_fix()
        try:
            with _lock():
                return self._scan_and_fix()
        except Timeout:
            self.log.info("Another audio fix is already running, nothing started")
            return False

    def _scan_and_fix(self) -> bool:
        needed = ["ffprobe"] if config.dry_run else ["ffprobe", "ffmpeg"]
        self.tools = {t: find_tool(t) for t in needed}
        if not config.dry_run:
            self.tools["mkvpropedit"] = find_tool("mkvpropedit")
            docker = shutil.which("docker") or "/usr/local/bin/docker"
            if not self.tools["mkvpropedit"] and os.access(docker, os.X_OK):
                self.mkv_docker = MkvDocker(docker, self.dirs)
                self.tools["mkvpropedit"] = f"{DOCKER_NAME} container"
        missing = [t for t, path in self.tools.items() if not path]
        if missing:
            self.log.error(f"Nothing done, tools not found: {', '.join(missing)}. "
                           f"Set HOUSEKEEPER_<TOOL> to the full path, e.g. HOUSEKEEPER_MKVPROPEDIT")
            return False
        for t, path in self.tools.items():
            self.log.info(f"Using {t}: {path}")

        if self.mkv_docker:
            try:
                self.mkv_docker.start()
            except Exception as e:
                self.log.error(f"Nothing done, could not start the mkvtoolnix container: {e}")
                return False
        try:
            return self._scan()
        finally:
            if self.mkv_docker:
                self.mkv_docker.stop()

    def _scan(self) -> bool:
        self.state = AudioState(os.path.join(config.root_path, ".audio_state.sqlite"))
        try:
            return self._scan_files()
        finally:
            self.state.close()

    def _scan_files(self) -> bool:
        pruned = self.state.prune()
        if pruned:
            self.log.info(f"Forgot {pruned} files that no longer exist")
        self.seeding_ids = self._load_seeding_ids()
        files = []
        for media_dir in self.dirs:
            if not os.path.exists(media_dir):
                self.log.warning(f"Directory does not exist: {media_dir}")
                continue
            files += [f for f in Utils.walk_files(media_dir) if self._should_process_file(f)]

        self.log.info(f"Found {len(files)} video files to check")
        for f in files:
            self.threaded.run(self._process_video_file, f)
        self.threaded.wait()
        self._report_results()
        return True

    @staticmethod
    def _load_seeding_ids() -> set:
        """Identity of every file in the seeding folder. The link count alone is
        not enough: network shares report 1 for every file."""
        ids = set()

        def stop(error):  # an incomplete list would be unsafe
            raise error

        if config.seeding_dir:
            for root, _, names in os.walk(config.seeding_dir, onerror=stop):
                for name in names:
                    s = os.lstat(os.path.join(root, name))
                    ids.add((s.st_dev, s.st_ino))
        return ids

    def _is_seeding(self, path: str) -> bool:
        s = os.stat(path)
        return s.st_nlink > 1 or (s.st_dev, s.st_ino) in self.seeding_ids

    @staticmethod
    def _should_process_file(path: str) -> bool:
        return (
            path.lower().endswith(MKV_EXT + MP4_EXT)
            and Utils.is_video_file(path)
            and Utils.is_big_file(path)
        )

    def _process_video_file(self, path: str) -> None:
        try:
            st = os.stat(path)
            if not self.recheck and self.state.is_done(path, st):
                self.already += 1
                return
            tracks = self._get_audio_tracks(path)
            target = self._find_target(tracks)
            if target is None:
                self._record(path, st, "ok")
                return
            if self._is_seeding(path):
                self.seeding.append(path)  # not recorded: tried again on a later run
                self.log.info(f"Skipping (shared with the seeding folder): {path}")
                return

            what = f"audio track {target + 1} of {len(tracks)} as default: {path}"
            if config.dry_run:
                self.log.info(f"Dry run: Would set {what}")
            else:
                if path.lower().endswith(MKV_EXT):
                    self._fix_mkv(path, len(tracks), target)
                else:
                    self._fix_mp4(path, len(tracks), target)
                self.log.info(f"Set {what}")
                self._record(path, os.stat(path), "fixed")
            self.fixed.append(path)
        except Exception as e:
            self.log.error(f"Error processing {path}: {e}")
            self.errors.append(path)
            try:
                self._record(path, os.stat(path), "error")
            except OSError:
                pass

    def _record(self, path: str, st: os.stat_result, result: str) -> None:
        if not config.dry_run:
            self.state.mark(path, st, result)

    # ---------- choosing the track ----------

    @staticmethod
    def _get_audio_tracks(path: str) -> List[Dict]:
        """Audio tracks in file order. Their place in this list is the track number."""
        r = subprocess.run(
            [find_tool("ffprobe"), "-v", "error", "-print_format", "json",
             "-show_streams", "-select_streams", "a", path],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode != 0:
            raise RuntimeError(f"ffprobe failed: {r.stderr.strip()[-300:]}")
        return json.loads(r.stdout).get("streams", [])

    @staticmethod
    def _tag(track: Dict, name: str) -> str:
        tags = {k.lower(): v for k, v in (track.get("tags") or {}).items()}
        return str(tags.get(name) or "").strip()

    def _is_english(self, track: Dict) -> bool:
        language = self._tag(track, "language").lower()
        if language and language != "und":
            return language in ENGLISH_CODES or language.startswith("en-")
        # No language set: fall back to the track title
        return bool(ENGLISH_TITLE.search(self._tag(track, "title")))

    def _is_extra(self, track: Dict) -> bool:
        d = track.get("disposition") or {}
        return bool(
            d.get("comment") or d.get("visual_impaired")
            or EXTRA_TITLE.search(self._tag(track, "title"))
        )

    @staticmethod
    def _default_position(tracks: List[Dict]) -> int:
        for i, t in enumerate(tracks):
            if (t.get("disposition") or {}).get("default"):
                return i
        return 0  # players use the first track when none is flagged

    def _find_target(self, tracks: List[Dict]) -> Optional[int]:
        """Position (from 0) of the track to make default, None if nothing to do."""
        if not tracks or self._is_english(tracks[self._default_position(tracks)]):
            return None
        english = [
            i for i, t in enumerate(tracks)
            if self._is_english(t) and not self._is_extra(t)
        ]
        return max(english, key=lambda i: self._score(tracks[i])) if english else None

    @staticmethod
    def _score(track: Dict) -> int:
        """More channels first, then codec, then bit rate."""
        codec = (track.get("codec_name") or "").lower()
        codec_score = {"truehd": 3, "dts": 3, "flac": 3, "eac3": 2, "ac3": 2, "aac": 1}.get(codec, 0)
        rate = str(track.get("bit_rate") or 0)
        rate = min(int(rate) // 1000, 99999) if rate.isdigit() else 0
        return (int(track.get("channels") or 0) * 10 + codec_score) * 100000 + rate

    # ---------- changing the file ----------

    def _verify(self, path: str, count: int, target: int) -> None:
        tracks = self._get_audio_tracks(path)
        flagged = [i for i, t in enumerate(tracks) if (t.get("disposition") or {}).get("default")]
        if len(tracks) != count or flagged != [target]:
            raise RuntimeError(f"check failed: {len(tracks)} tracks, default {flagged}, wanted {[target]}")

    def _fix_mkv(self, path: str, count: int, target: int) -> None:
        # One call for all flags, so the file never ends up without a default.
        # a1 is the first AUDIO track, whatever other streams the file has.
        cmd = (self.mkv_docker.command() if self.mkv_docker else [find_tool("mkvpropedit")]) + [path]
        for i in range(count):
            cmd += ["--edit", f"track:a{i + 1}", "--set", f"flag-default={int(i == target)}"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode not in (0, 1):  # 1 = done, with warnings
            raise RuntimeError(f"mkvpropedit failed: {(r.stdout + r.stderr).strip()[-300:]}")
        self._verify(path, count, target)

    def _fix_mp4(self, path: str, count: int, target: int) -> None:
        # Keep the extension: ffmpeg picks the output format from it
        base, ext = os.path.splitext(path)
        tmp = f"{base}.audiofix{ext}"
        if os.path.exists(tmp):
            raise RuntimeError(f"temporary file already exists: {tmp}")
        cmd = [find_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", path, "-map", "0", "-c", "copy"]
        for i in range(count):
            cmd += [f"-disposition:a:{i}", "default" if i == target else "0"]
        before = os.stat(path)
        try:
            r = subprocess.run(cmd + [tmp], capture_output=True, text=True, timeout=7200)
            if r.returncode != 0:
                raise RuntimeError(f"ffmpeg failed: {r.stderr.strip()[-300:]}")
            self._verify(tmp, count, target)
            if os.path.getsize(tmp) < before.st_size * 0.95:
                raise RuntimeError("the new file is much smaller, original kept")
            now = os.stat(path)
            if (now.st_size, now.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise RuntimeError("file changed while it was being copied, original kept")
            shutil.copystat(path, tmp)
            try:
                os.chown(tmp, before.st_uid, before.st_gid)
            except PermissionError:
                pass  # not root: the file belongs to the current user
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        if config.fix_nas_permissions:
            Utils.fix_permissions(path)

    def _report_results(self) -> None:
        self.log.info("Dry run: nothing changed." if config.dry_run else "Audio fix finished.")
        self.log.info(f"{'To fix' if config.dry_run else 'Fixed'}: {len(self.fixed)}")
        self.log.info(f"Skipped, still seeding: {len(self.seeding)}")
        self.log.info(f"Skipped, already checked: {self.already}")
        self.log.info(f"Errors: {len(self.errors)}")
